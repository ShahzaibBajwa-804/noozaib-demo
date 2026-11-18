import pytest

from app.extensions import db
from app.models.user import User



# ---------------------------------------------------------------- CSRF
def test_csrf_is_enforced_when_enabled(app, data):
    app.config["WTF_CSRF_ENABLED"] = True
    try:
        c = app.test_client()
        assert c.post("/account/login", data={"identifier": "alice", "password": "pass12345"}).status_code == 400
        assert c.post("/cart/add", data={"product_id": data["alpha"], "quantity": 1}).status_code == 400
        assert c.post("/checkout/", data={}).status_code == 400
        assert c.post("/admin/login", data={"username": "admin", "password": "adminpass123"}).status_code == 400
        assert c.post("/push/subscribe", json={}).status_code == 400
    finally:
        app.config["WTF_CSRF_ENABLED"] = False


def test_csrf_token_in_form_allows_login(app, data):
    import re

    app.config["WTF_CSRF_ENABLED"] = True
    try:
        c = app.test_client()
        html = c.get("/account/login").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        r = c.post("/account/login", data={"identifier": "alice", "password": "pass12345", "csrf_token": token})
        assert r.status_code == 302
    finally:
        app.config["WTF_CSRF_ENABLED"] = False


# ------------------------------------------------------ login / redirects
def test_wrong_password_and_unknown_user_are_rejected(client, data):
    assert client.post("/account/login", data={"identifier": "alice", "password": "nope"}).status_code == 200
    assert client.post("/account/login", data={"identifier": "ghost", "password": "x"}).status_code == 200


@pytest.mark.parametrize("target", ["//evil.example", "https://evil.example", "/\\evil.example"])
def test_login_redirect_is_always_same_site(client, data, target):
    r = client.post("/account/login?next=" + target, data={"identifier": "alice", "password": "pass12345"})
    assert r.status_code == 302
    assert "evil.example" not in r.headers["Location"]


def test_inactive_customer_cannot_log_in(app, client, data):
    with app.app_context():
        db.session.get(User, data["alice"]).is_active = False
        db.session.commit()
    assert client.post("/account/login", data={"identifier": "alice", "password": "pass12345"}).status_code == 200


def test_registration_creates_non_admin_and_rejects_duplicates(app, client, data):
    form = {"username": "newuser", "email": "new@example.com", "phone": "03001234567", "whatsapp_number": "03001234567",
            "password": "secret123", "confirm_password": "secret123"}
    assert client.post("/account/register", data=form).status_code == 302
    with app.app_context():
        u = User.query.filter_by(username="newuser").one()
        assert u.is_admin is False and u.password_hash != "secret123"
    assert app.test_client().post("/account/register", data=form).status_code == 200  # duplicate refused


# ------------------------------------------------------- Google OAuth
def _google_callback(app, monkeypatch, profile):
    from app.utils import oauth

    monkeypatch.setattr(oauth, "exchange_google_code", lambda code, redirect_uri: profile)
    c = app.test_client()
    with c.session_transaction() as s:
        s["oauth_state"] = "abc"
    return c, c.get("/account/login/google/callback?state=abc&code=xyz")


def test_google_unverified_email_is_rejected_and_creates_no_account(app, monkeypatch, data):
    c, r = _google_callback(app, monkeypatch, {"email": "victim@example.com", "name": "V", "email_verified": False})
    assert r.status_code == 302
    with app.app_context():
        assert User.query.filter_by(email="victim@example.com").first() is None
    assert c.get("/account/").status_code in (302, 401, 403)  # not logged in


def test_google_unverified_email_cannot_take_over_existing_account(app, monkeypatch, data):
    c, r = _google_callback(app, monkeypatch, {"email": "alice@example.com", "name": "Alice", "email_verified": False})
    assert c.get("/account/").status_code in (302, 401, 403), "unverified Google email logged into an existing account"


def test_google_verified_email_creates_customer_and_logs_in(app, monkeypatch, data):
    c, r = _google_callback(app, monkeypatch, {"email": "fresh@example.com", "name": "Fresh Person", "email_verified": True})
    assert r.status_code == 302
    with app.app_context():
        u = User.query.filter_by(email="fresh@example.com").one()
        assert u.is_admin is False
    assert c.get("/account/").status_code == 200


def test_google_verified_email_of_admin_is_refused(app, monkeypatch, data):
    c, r = _google_callback(app, monkeypatch, {"email": "admin@example.com", "name": "Admin", "email_verified": True})
    assert c.get("/admin/").status_code in (302, 403)
    assert c.get("/account/").status_code in (302, 401, 403)


def test_google_bad_state_is_refused(app, monkeypatch, data):
    from app.utils import oauth

    monkeypatch.setattr(oauth, "exchange_google_code", lambda *a: {"email": "x@example.com", "name": "x", "email_verified": True})
    c = app.test_client()
    with c.session_transaction() as s:
        s["oauth_state"] = "right"
    c.get("/account/login/google/callback?state=wrong&code=xyz")
    with app.app_context():
        assert User.query.filter_by(email="x@example.com").first() is None


# ------------------------------------------------------------- config
def test_production_config_refuses_missing_secrets(monkeypatch):
    from app.config import ProductionConfig

    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError):
        ProductionConfig.validate()


def test_database_url_normalisation(monkeypatch):
    from app.config import _database_uri

    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@h:5432/d")
    assert _database_uri().startswith("postgresql+psycopg2://")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h:5432/d")
    assert _database_uri().startswith("postgresql+psycopg2://")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///x.db")
    assert _database_uri() == "sqlite:///x.db"


def test_production_flags_and_security_headers():
    from app.config import ProductionConfig

    assert ProductionConfig.DEBUG is False and ProductionConfig.SESSION_COOKIE_SECURE is True
    assert ProductionConfig.SESSION_COOKIE_HTTPONLY and ProductionConfig.SESSION_COOKIE_SAMESITE == "Lax"


def test_security_headers_present(client, data):
    r = client.get("/")
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "no-store" in r.headers["Cache-Control"]
