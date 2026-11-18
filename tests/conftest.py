"""
Test infrastructure.

Database selection (safety first):
  * TEST_DATABASE_URL (PostgreSQL) if set, else a throw-away SQLite file.
  * The run is REFUSED unless the database name contains "test" or "audit"
    (or it is SQLite), so these tests - which create orders and wipe tables -
    can never touch the real `noozaib` database.
  * Tables are emptied before every test; schema comes from Alembic on
    PostgreSQL (`flask db upgrade`) or create_all() on SQLite.

Run:
    TEST_DATABASE_URL=postgresql://user:pass@127.0.0.1:5433/noozaib_audit pytest -q
    pytest -q                      # SQLite only; concurrency tests are skipped
"""

import os
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TEST_URL = os.environ.get("TEST_DATABASE_URL", "").strip()
_SQLITE_FILE = None
if _TEST_URL:
    from dotenv import dotenv_values

    from .safe_db import assert_safe_test_database

    # The application's own database URLs (environment and .env) are read only to
    # make sure the test target is NOT one of them; they are never printed.
    assert_safe_test_database(
        _TEST_URL,
        application_urls=[os.environ.get("DATABASE_URL"), dotenv_values(ROOT / ".env").get("DATABASE_URL")],
        allow_remote=os.environ.get("ALLOW_REMOTE_TEST_DB") == "1",
    )
    os.environ["DATABASE_URL"] = _TEST_URL
else:
    _SQLITE_FILE = os.path.join(tempfile.gettempdir(), "noozaib_pytest.db")
    if os.path.exists(_SQLITE_FILE):
        os.remove(_SQLITE_FILE)
    os.environ["DATABASE_URL"] = "sqlite:///" + _SQLITE_FILE.replace("\\", "/")

os.environ.setdefault("SECRET_KEY", "pytest-only-secret-key")
os.environ["FLASK_ENV"] = "development"
# Never let a developer's real .env switch the suite onto real services.
os.environ["GOOGLE_CLIENT_ID"] = "test-client-id"
os.environ["GOOGLE_CLIENT_SECRET"] = "test-client-secret"
os.environ["SMTP_HOST"] = ""

from app import create_app  # noqa: E402
from app.extensions import db, limiter  # noqa: E402

IS_POSTGRES = os.environ["DATABASE_URL"].startswith("postgres")


@pytest.fixture(scope="session")
def app():
    application = create_app("development")
    application.config.update(TESTING=True, WTF_CSRF_ENABLED=False, SERVER_NAME=None)
    limiter.enabled = False
    with application.app_context():
        if IS_POSTGRES:
            from flask_migrate import upgrade

            upgrade(directory=str(ROOT / "migrations"))
        else:
            db.create_all()
    return application


@pytest.fixture(autouse=True)
def clean_db(app):
    """Empty every table (and reset id counters on PostgreSQL) before each test."""
    with app.app_context():
        db.session.remove()
        tables = [t.name for t in reversed(db.metadata.sorted_tables)]
        if IS_POSTGRES:
            db.session.execute(db.text("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE"))
        else:
            for name in tables:
                db.session.execute(db.text(f"DELETE FROM {name}"))
        db.session.commit()
    yield
    with app.app_context():
        db.session.remove()


@pytest.fixture
def data(app):
    """A small catalogue: one category, three products, admin + two customers."""
    from app.models.category import Category
    from app.models.user import User
    from app.models.product import Product

    with app.app_context():
        cat = Category(name="Perfumes", slug="perfumes")
        db.session.add(cat)
        db.session.flush()

        def product(name, slug, price, stock):
            p = Product(name=name, slug=slug, price=Decimal(price), stock=stock, category_id=cat.id, gender="Men", is_active=True)
            db.session.add(p)
            return p

        a = product("Alpha", "alpha", "4000", 10)      # >= 3000 -> free delivery
        b = product("Bravo", "bravo", "1000", 10)      # < 3000 -> Rs. 200 delivery
        c = product("Charlie", "charlie", "2000", 3)   # scarce stock for race tests

        def user(username, email, admin=False, password="pass12345"):
            u = User(username=username, email=email, is_admin=admin, is_active=True, phone="03001230000", whatsapp_number="03001230000")
            u.set_password(password)
            db.session.add(u)
            return u

        admin = user("admin", "admin@example.com", admin=True, password="adminpass123")
        c1 = user("alice", "alice@example.com")
        c2 = user("bob", "bob@example.com")
        db.session.commit()
        return {
            "alpha": a.id, "bravo": b.id, "charlie": c.id,
            "admin": admin.id, "alice": c1.id, "bob": c2.id,
            "category": cat.id,
        }


@pytest.fixture
def client(app):
    return app.test_client()


def login(client, username, password="pass12345"):
    r = client.post("/account/login", data={"identifier": username, "password": password})
    assert r.status_code == 302, "customer login failed"
    return client


def login_admin(client, username="admin", password="adminpass123"):
    r = client.post("/admin/login", data={"username": username, "password": password})
    assert r.status_code == 302, "admin login failed"
    return client


SHIPPING = {
    "customer_name": "Test Buyer",
    "phone": "03001112233",
    "whatsapp_number": "03001112233",
    "address": "House 1, Street 2",
    "city": "Lahore",
}


def add_to_cart(client, product_id, qty=1):
    r = client.post("/cart/add", data={"product_id": product_id, "quantity": qty}, headers={"X-Requested-With": "XMLHttpRequest"})
    assert r.status_code == 200
    return r


def checkout(client, **overrides):
    form = dict(SHIPPING)
    form.update(overrides)
    return client.post("/checkout/", data=form)


requires_postgres = pytest.mark.skipif(not IS_POSTGRES, reason="needs PostgreSQL (set TEST_DATABASE_URL)")


# ----------------------------------------------------------------------------
# Shared helpers for account / email tests. SMTP is replaced by an in-memory
# outbox, so nothing is ever sent.
# ----------------------------------------------------------------------------
import re as _re  # noqa: E402
from datetime import datetime as _dt, timedelta as _td  # noqa: E402

LINK = _re.compile(r"(https?://[^\s/]+)?/account/(verify-email|reset-password)/([A-Za-z0-9_\-]+)")


@pytest.fixture
def outbox(app, monkeypatch):
    sent = []

    def fake_send(to, subject, body):
        sent.append({"to": to, "subject": subject, "body": body})
        return True

    monkeypatch.setattr("app.utils.email.send_email", fake_send)
    # The anonymous forgot-password form reports "email unavailable" when SMTP is not
    # configured at all; pretend it is configured while the outbox is active.
    monkeypatch.setattr("app.utils.email.email_configured", lambda: True)
    return sent


def token_from(mail, kind):
    m = LINK.search(mail["body"])
    assert m and m.group(2) == kind, "no %s link in the email" % kind
    return m.group(3)


def link_origin(mail):
    return LINK.search(mail["body"]).group(1)


def register(client, username, email, password="attackerpw1", **headers):
    return client.post("/account/register", data={
        "username": username, "email": email, "phone": "03001234567", "whatsapp_number": "03001234567",
        "password": password, "confirm_password": password}, headers=headers or None)


def google(app, monkeypatch, email, verified=True, name="Real Owner", **headers):
    from app.utils import oauth

    monkeypatch.setattr(oauth, "exchange_google_code",
                        lambda code, uri: {"email": email, "name": name, "email_verified": verified})
    cl = app.test_client()
    with cl.session_transaction() as s:
        s["oauth_state"] = "s"
    return cl, cl.get("/account/login/google/callback?state=s&code=c", headers=headers or None)


def logged_in(client):
    return client.get("/account/").status_code == 200


def age_tokens(app, seconds=120):
    """Pretend every existing link was issued `seconds` ago (to step past the cooldown)."""
    from app.extensions import db
    from app.models.password_reset_token import PasswordResetToken

    with app.app_context():
        for t in PasswordResetToken.query.all():
            t.created_at = _dt.utcnow() - _td(seconds=seconds)
        db.session.commit()
