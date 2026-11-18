"""
F6 / F7 / F14 / F15 / F16 regression tests: usernames, failed-login logging, email and password
validation, information disclosure, per-account rate limits.
"""

import logging

import pytest

from app.extensions import db, limiter
from app.models.user import User
from app.utils import validation as V

from .conftest import add_to_cart, login, login_admin


@pytest.fixture
def applog(caplog):
    """caplog that still works after another test created a production app (which stops the shared
    "app" logger from propagating to the root logger)."""
    lg = logging.getLogger("app")
    was_disabled = lg.disabled
    lg.disabled = False                      # Alembic's fileConfig() (PostgreSQL migrations) disables existing loggers
    lg.addHandler(caplog.handler)
    caplog.set_level(logging.WARNING, logger="app")
    yield caplog
    lg.removeHandler(caplog.handler)
    lg.disabled = was_disabled


def reg(client, username, email, password="Passw0rd!", **over):
    form = {"username": username, "email": email, "phone": "03001234567", "whatsapp_number": "03001234567",
            "password": password, "confirm_password": password}
    form.update(over)
    return client.post("/account/register", data=form)


def user_count(app):
    with app.app_context():
        return User.query.count()


def flash_text(client, path="/account/register"):
    return client.get(path).get_data(as_text=True)


# ---------------------------------------------------------------- F6: usernames are case-insensitive
def test_register_rejects_a_username_that_differs_only_by_case(app, data):
    assert reg(app.test_client(), "SamJones", "sam1@example.com").status_code == 302
    before = user_count(app)
    r = reg(app.test_client(), "samjones", "sam2@example.com")
    assert r.status_code == 200 and user_count(app) == before
    assert reg(app.test_client(), "SAMJONES", "sam3@example.com").status_code == 200
    assert user_count(app) == before


def test_registration_is_still_possible_for_a_different_name(app, data):
    assert reg(app.test_client(), "SamJones", "sam1@example.com").status_code == 302
    assert reg(app.test_client(), "SamJones2", "sam2@example.com").status_code == 302


def test_admin_creation_also_refuses_case_variants(app, data):
    a = login_admin(app.test_client())
    r = a.post("/admin/users/new", data={"username": "ALICE", "email": "alice2@example.com", "password": "LongEnough#1", "confirm_password": "LongEnough#1"})
    assert r.status_code == 200
    with app.app_context():
        assert User.query.filter_by(email="alice2@example.com").count() == 0


def test_username_taken_helper_ignores_case_and_can_exclude_self(app, data):
    with app.app_context():
        assert User.username_taken("ALICE") and User.username_taken("alice") and not User.username_taken("nobody")
        alice = User.query.filter_by(username="alice").one()
        assert not User.username_taken("ALICE", exclude_id=alice.id)


def test_google_signup_never_creates_a_case_variant_of_an_existing_name(app, data, monkeypatch):
    from .conftest import google

    with app.app_context():
        u = User(username="Real_Owner", email="other@example.com", is_admin=False); u.set_password("x" * 10); db.session.add(u); db.session.commit()
    cl, r = google(app, monkeypatch, "fresh@example.com", name="real owner")
    assert r.status_code == 302
    with app.app_context():
        names = [x.username for x in User.query.all()]
        assert len({n.lower() for n in names}) == len(names), names


def test_login_accepts_any_letter_case_of_the_username(app, data):
    c = app.test_client()
    assert c.post("/account/login", data={"identifier": "ALICE", "password": "pass12345"}).status_code == 302
    assert app.test_client().post("/account/login", data={"identifier": "Alice@Example.COM", "password": "pass12345"}).status_code == 302


def test_login_with_legacy_case_duplicates_is_deterministic(app, data):
    with app.app_context():
        for name, pw in (("Sam", "SamUpperPw1"), ("sam", "samLowerPw1")):
            u = User(username=name, email=f"{name}-legacy@example.com", is_admin=False, is_active=True); u.set_password(pw); db.session.add(u)
        db.session.commit()
    assert app.test_client().post("/account/login", data={"identifier": "sam", "password": "samLowerPw1"}).status_code == 302
    assert app.test_client().post("/account/login", data={"identifier": "Sam", "password": "SamUpperPw1"}).status_code == 302
    assert app.test_client().post("/account/login", data={"identifier": "sam", "password": "SamUpperPw1"}).status_code == 200
    assert app.test_client().post("/account/login", data={"identifier": "SAM", "password": "samLowerPw1"}).status_code == 200, "ambiguous spelling is refused"


# ---------------------------------------------------------------- F7: failed logins do not log what was typed
def test_failed_customer_login_logs_a_fingerprint_not_the_identifier(app, data, applog):
    secret_text = "victim@example.com"
    with applog.at_level(logging.WARNING):
        app.test_client().post("/account/login", data={"identifier": secret_text, "password": "wrong"})
    text = applog.text
    assert "Failed customer login attempt" in text and "fingerprint" in text
    assert secret_text not in text and "victim" not in text


def test_log_injection_in_the_identifier_cannot_forge_log_lines(app, data, applog):
    evil = "x\nWARNING:app:Admin login succeeded for root\r\nINFO forged"
    with applog.at_level(logging.WARNING):
        app.test_client().post("/account/login", data={"identifier": evil, "password": "wrong"})
    assert "Admin login succeeded" not in applog.text and "forged" not in applog.text and "\n" not in applog.records[-1].getMessage()


def test_failed_admin_login_logs_a_fingerprint_not_the_username(app, data, applog):
    with applog.at_level(logging.WARNING):
        app.test_client().post("/admin/login", data={"username": "typed-by-mistake-hunter2", "password": "x"})
    assert "Failed admin login attempt" in applog.text and "hunter2" not in applog.text and "typed-by-mistake" not in applog.text


def test_fingerprint_is_stable_keyed_and_case_insensitive(app, data):
    from app.utils.logsafe import fingerprint

    with app.app_context():
        a = fingerprint("Alice@Example.com")
        assert a == fingerprint(" alice@example.com ") and len(a) == 10 and a != fingerprint("bob@example.com")
        assert "alice" not in a
        app.config["SECRET_KEY"], old = "another-key", app.config["SECRET_KEY"]
        try:
            assert fingerprint("alice@example.com") != a, "keyed: a different secret gives different fingerprints"
        finally:
            app.config["SECRET_KEY"] = old


# ---------------------------------------------------------------- F14: email + password rules
@pytest.mark.parametrize("raw,expected", [
    ("Ali@Example.com", "ali@example.com"), (" ali@example.com ", "ali@example.com"), ("a.b+tag@sub.example.co.uk", "a.b+tag@sub.example.co.uk"),
    ("user_name@example.org", "user_name@example.org"),
])
def test_normalize_email_accepts_real_addresses(raw, expected):
    assert V.normalize_email(raw) == expected


@pytest.mark.parametrize("raw", [
    "", None, 5, "plain", "a@b", "a@localhost", "@example.com", "a@", "a b@example.com", "a@exam ple.com", "<b>x</b>@example.com", "a@example..com",
    '"quoted local"@example.com', "a@[127.0.0.1]", "a@example.invalid", "a@example.test", "x" * 200 + "@example.com", "a\n@example.com", "a'b@example.com\"", "a@-example.com",
    "javascript:alert(1)@example.com",
])
def test_normalize_email_rejects_garbage(raw):
    assert V.normalize_email(raw) is None


def test_register_rejects_a_html_email(app, data):
    before = user_count(app)
    assert reg(app.test_client(), "htmluser", "<b>x</b>@example.com").status_code == 200
    assert user_count(app) == before


def test_register_normalises_the_email_before_storing(app, data):
    assert reg(app.test_client(), "caseuser", " CaseUser@Example.COM ").status_code == 302
    with app.app_context():
        assert User.query.filter_by(username="caseuser").one().email == "caseuser@example.com"


@pytest.mark.parametrize("pw,ok", [("short", False), ("1234567", False), ("12345678", True), ("a" * 128, True), ("a" * 129, False)])
def test_registration_password_rule_matches_the_other_forms(app, data, pw, ok):
    r = reg(app.test_client(), "pwrule", "pwrule@example.com", password=pw)
    assert (r.status_code == 302) is ok
    assert V.MIN_PASSWORD_LENGTH == 8


def test_all_password_forms_share_the_same_minimum(app, data, outbox):
    from .conftest import token_from

    anon = app.test_client()
    anon.post("/account/forgot-password", data={"email": "alice@example.com"})
    tok = token_from(outbox[-1], "reset-password")
    assert anon.post(f"/account/reset-password/{tok}", data={"password": "1234567", "confirm_password": "1234567"}).status_code == 200
    a = login_admin(app.test_client())
    assert a.post("/admin/users/new", data={"username": "adm2", "email": "adm2@example.com", "password": "1234567", "confirm_password": "1234567"}).status_code == 200


def test_checkout_and_notify_me_use_the_same_email_check(app, data):
    c = app.test_client(); add_to_cart(c, data["alpha"])
    form = {"customer_name": "Test Buyer", "phone": "03001112233", "whatsapp_number": "03001112233", "address": "House 1", "city": "Lahore", "email": "<b>x</b>@example.com"}
    assert c.post("/checkout/", data=form).status_code == 200
    r = app.test_client().post("/product/charlie/notify-me", data={"email": "<b>x</b>@example.com"}, headers={"X-Requested-With": "XMLHttpRequest"})
    assert r.status_code in (400, 404)


# ---------------------------------------------------------------- F15: no which-one-is-taken oracle
def test_duplicate_username_and_duplicate_email_look_identical(app, data):
    reg(app.test_client(), "FirstUser", "first@example.com")
    dup_name = reg(app.test_client(), "firstuser", "other1@example.com")
    dup_email = reg(app.test_client(), "otheruser", "first@example.com")
    assert dup_name.status_code == dup_email.status_code == 200
    def msgs(r):
        import re, html
        return sorted(html.unescape(m.strip()) for m in re.findall(r'<div class="flash[^"]*">(.*?)</div>', r.get_data(as_text=True), re.S))
    assert msgs(dup_name) == msgs(dup_email) and msgs(dup_name)
    assert "already in use" in msgs(dup_name)[0]
    body = dup_name.get_data(as_text=True).lower() + dup_email.get_data(as_text=True).lower()
    assert "username is already taken" not in body and "account with that email" not in body


def test_foreign_and_missing_orders_are_indistinguishable(app, data):
    from .test_authorization import _make_order

    oid = _make_order(app, data["alice"])
    bob = login(app.test_client(), "bob")
    bob.get("/shop")                                   # consume the one-off "welcome back" flash message
    foreign = [bob.get(p.format(oid)) for p in ("/account/orders/{}", "/order/success/{}", "/order/{}/invoice")]
    missing = [bob.get(p.format(99999)) for p in ("/account/orders/{}", "/order/success/{}", "/order/{}/invoice")]
    for f, m in zip(foreign, missing):
        assert f.status_code == m.status_code == 404
        def norm(b):
            import re
            b = re.sub(rb'nonce="[^"]*"', b"", b)                 # per-request CSP nonce
            b = re.sub(rb'(content|value)="[A-Za-z0-9_.\-]{20,}"', b"", b)    # CSRF tokens
            return re.sub(rb"\d+", b"N", b)                       # the page echoes the requested path (canonical link)
        assert norm(f.get_data()) == norm(m.get_data())


# ---------------------------------------------------------------- F16: rate limits
@pytest.fixture
def limits_on(app):
    limiter.enabled = True
    limiter.reset()
    yield
    limiter.reset()
    limiter.enabled = False


def test_config_defaults_and_headers(app):
    assert app.config["RATELIMIT_STORAGE_URI"].startswith(("memory://", "redis", "memcached", "mongodb"))
    assert app.config["RATELIMIT_HEADERS_ENABLED"] is True


def test_storage_uri_comes_from_the_environment():
    import os, subprocess, sys
    from pathlib import Path

    env = dict(os.environ, RATELIMIT_STORAGE_URI="redis://shared.internal:6379/1")
    out = subprocess.run([sys.executable, "-c", "from app.config import Config; print(Config.RATELIMIT_STORAGE_URI)"],
                         cwd=str(Path(__file__).resolve().parents[1]), env=env, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip().splitlines()[-1] == "redis://shared.internal:6379/1", out.stderr[-300:]


def test_per_account_limit_stops_a_distributed_guesser(app, data, limits_on):
    codes = []
    for i in range(25):
        r = app.test_client().post("/account/login", data={"identifier": "alice", "password": f"wrong{i}"}, environ_overrides={"REMOTE_ADDR": f"10.1.{i // 200}.{i % 200 + 1}"})
        codes.append(r.status_code)
    assert 429 in codes and codes.index(429) <= 20, codes
    assert app.test_client().post("/account/login", data={"identifier": "bob", "password": "pass12345"}, environ_overrides={"REMOTE_ADDR": "10.9.9.9"}).status_code == 302, "other accounts are unaffected"


def test_per_account_limit_applies_to_admin_login_too(app, data, limits_on):
    codes = [app.test_client().post("/admin/login", data={"username": "admin", "password": f"x{i}"}, environ_overrides={"REMOTE_ADDR": f"10.2.0.{i + 1}"}).status_code for i in range(25)]
    assert 429 in codes


def test_the_ip_limit_still_applies(app, data, limits_on):
    codes = [app.test_client().post("/account/login", data={"identifier": f"user{i}", "password": "x"}).status_code for i in range(13)]
    assert 429 in codes and codes.index(429) == 10


def test_429_carries_retry_after(app, data, limits_on):
    r = None
    for i in range(14):
        r = app.test_client().post("/account/login", data={"identifier": f"u{i}", "password": "x"})
    assert r.status_code == 429 and r.headers.get("Retry-After")


def test_a_successful_login_is_not_blocked_after_a_few_failures(app, data, limits_on):
    c = app.test_client()
    for i in range(3):
        c.post("/account/login", data={"identifier": "alice", "password": "bad"})
    assert c.post("/account/login", data={"identifier": "alice", "password": "pass12345"}).status_code == 302
