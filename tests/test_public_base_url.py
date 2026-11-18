"""
Emailed links must come from the configured canonical origin, never from the
request's Host / X-Forwarded-Host (Host-header poisoning), and production must
refuse to start without a valid origin.
"""

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from werkzeug.middleware.proxy_fix import ProxyFix

from app.config import ProductionConfig, normalize_public_base_url, parse_allowed_hosts

from .conftest import age_tokens, google, link_origin, register, token_from  # noqa: F401

CANON = "https://shop.example.com"
VICTIM = "victim@example.com"
EVIL = {"Host": "evil.example", "X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "http"}
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def canonical(app, monkeypatch):
    monkeypatch.setitem(app.config, "PUBLIC_BASE_URL", CANON)
    monkeypatch.setitem(app.config, "ALLOWED_HOSTS", [])        # origin only; the allowlist has its own tests
    return CANON


# ------------------------------------------------------------ validation
@pytest.mark.parametrize("raw,expected", [
    ("https://shop.example.com", "https://shop.example.com"),
    ("https://shop.example.com/", "https://shop.example.com"),
    ("HTTPS://Shop.Example.COM", "https://shop.example.com"),
    ("https://shop.example.com:443", "https://shop.example.com"),
    ("https://shop.example.com:8443", "https://shop.example.com:8443"),
    ("https://a-b.shop.example.co.uk", "https://a-b.shop.example.co.uk"),
])
def test_valid_production_origins(raw, expected):
    assert normalize_public_base_url(raw, production=True) == expected


@pytest.mark.parametrize("raw", [
    "", "   ", "shop.example.com", "http://shop.example.com", "ftp://shop.example.com",
    "https://localhost", "https://127.0.0.1", "https://[::1]", "https://192.168.1.10",
    "https://shop", "https://shop.example.com/path", "https://shop.example.com/?x=1", "https://shop.example.com#frag",
    "https://user:pw@shop.example.com", "https://shop.example.com@evil.example", "https://shop.example.com:0",
    "https://shop.example.com:99999", "https://shop.example.com:abc", "https://sho p.example.com",
    "https://-bad.example.com", "https://bad-.example.com", "https://exa_mple.com", "https://shop.example.123",
    "https://shöp.example.com", "https://", "https:///x",
])
def test_invalid_production_origins_are_rejected(raw):
    with pytest.raises(ValueError):
        normalize_public_base_url(raw, production=True)


def test_error_text_never_echoes_the_value():
    with pytest.raises(ValueError) as e:
        normalize_public_base_url("https://user:SuperSecret@shop.example.com", production=True)
    assert "SuperSecret" not in str(e.value)


def test_local_development_may_use_http_and_localhost():
    assert normalize_public_base_url("http://localhost:5000", production=False) == "http://localhost:5000"
    assert normalize_public_base_url("http://127.0.0.1:5000/", production=False) == "http://127.0.0.1:5000"


@pytest.mark.parametrize("raw,ok", [("", True), ("shop.example.com,health.internal", True), (" a.com , b.com ", True),
                                    ("https://a.com", False), ("a.com:8000", False), ("a.com/path", False), ("a..com", False)])
def test_allowed_hosts_parsing(raw, ok):
    if ok:
        assert all(h == h.lower() for h in parse_allowed_hosts(raw))
    else:
        with pytest.raises(ValueError):
            parse_allowed_hosts(raw)


# --------------------------------------------------- fail closed in production
def _prod_env(monkeypatch, **extra):
    monkeypatch.setenv("SECRET_KEY", "x" * 40)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db.internal/prod")
    for k in ("PUBLIC_BASE_URL", "ALLOWED_HOSTS"):
        monkeypatch.delenv(k, raising=False)
    for k, v in extra.items():
        monkeypatch.setenv(k, v)


def test_production_validate_requires_public_base_url(monkeypatch):
    _prod_env(monkeypatch)
    with pytest.raises(RuntimeError, match="PUBLIC_BASE_URL"):
        ProductionConfig.validate()


@pytest.mark.parametrize("bad", ["http://shop.example.com", "https://localhost", "https://shop.example.com/x"])
def test_production_validate_rejects_invalid_origin(monkeypatch, bad):
    _prod_env(monkeypatch, PUBLIC_BASE_URL=bad)
    with pytest.raises(RuntimeError) as e:
        ProductionConfig.validate()
    assert bad not in str(e.value)


def test_production_validate_accepts_a_good_configuration(monkeypatch):
    _prod_env(monkeypatch, PUBLIC_BASE_URL=CANON, ALLOWED_HOSTS="health.internal")
    ProductionConfig.validate()


def test_create_app_in_production_fails_closed_without_origin(monkeypatch):
    from app import create_app

    _prod_env(monkeypatch)
    with pytest.raises(RuntimeError, match="PUBLIC_BASE_URL"):
        create_app("production")


def test_app_factory_derives_the_host_allowlist():
    env = {k: v for k, v in os.environ.items() if k not in ("TEST_DATABASE_URL", "DATABASE_URL")}
    env.update(FLASK_ENV="development", PUBLIC_BASE_URL="https://Shop.Example.com/", ALLOWED_HOSTS="health.internal, x.onrender.com",
               DATABASE_URL="sqlite:///:memory:")
    code = ("import sys; sys.path.insert(0, %r); from app import create_app; a = create_app('development'); "
            "print(a.config['PUBLIC_BASE_URL'], a.config['ALLOWED_HOSTS'])" % str(ROOT))
    out = subprocess.run([sys.executable, "-W", "ignore", "-c", code], env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-400:]
    assert out.stdout.strip() == "https://shop.example.com ['shop.example.com', 'health.internal', 'x.onrender.com']"


# ------------------------------------------------ links ignore attacker headers
def copy_session_cookie_to(client, host):
    cookie = client.get_cookie("session")
    client.set_cookie("session", cookie.value, domain=host)


def test_registration_verification_link_uses_the_canonical_origin(app, canonical, outbox):
    register(app.test_client(), "victimreg", VICTIM, **EVIL)
    assert link_origin(outbox[-1]) == CANON
    assert "evil.example" not in outbox[-1]["body"]


def test_password_reset_link_uses_the_canonical_origin(app, canonical, outbox):
    register(app.test_client(), "victimreg", VICTIM)
    app.test_client().post("/account/forgot-password", data={"email": VICTIM}, headers=EVIL)
    reset = [m for m in outbox if "reset-password" in m["body"]][-1]
    assert link_origin(reset) == CANON and "evil.example" not in reset["body"]


def test_resend_link_uses_the_canonical_origin(app, canonical, outbox):
    c = app.test_client()
    register(c, "victimreg", VICTIM)
    age_tokens(app)
    outbox.clear()
    copy_session_cookie_to(c, "evil.example")
    c.post("/account/resend-verification", headers=EVIL)
    assert outbox, "the forged-Host request must still reach the handler"
    assert link_origin(outbox[-1]) == CANON and "evil.example" not in outbox[-1]["body"]


def test_google_claim_link_uses_the_canonical_origin(app, canonical, outbox, monkeypatch):
    from app.utils import oauth

    register(app.test_client(), "victimreg", VICTIM)
    age_tokens(app)
    outbox.clear()
    monkeypatch.setattr(oauth, "exchange_google_code",
                        lambda code, uri: {"email": VICTIM, "name": "Owner", "email_verified": True})
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["oauth_state"] = "s"
    copy_session_cookie_to(c, "evil.example")
    c.get("/account/login/google/callback?state=s&code=c", headers=EVIL)
    assert outbox, "the forged-Host request must still reach the handler"
    assert link_origin(outbox[-1]) == CANON and "evil.example" not in outbox[-1]["body"]


def test_links_stay_canonical_even_when_proxyfix_trusts_forwarded_host(app, canonical, outbox, monkeypatch):
    """The TRUST_PROXY=1 deployment: ProxyFix(x_host=1) turns X-Forwarded-Host into request.host."""
    monkeypatch.setattr(app, "wsgi_app", ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1))
    with app.test_request_context("/", headers={"X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "http"}):
        pass
    c = app.test_client()
    register(c, "victimreg", VICTIM, **{"X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "http"})
    assert link_origin(outbox[-1]) == CANON


def test_google_redirect_uri_uses_the_canonical_origin(app, canonical):
    r = app.test_client().get("/account/login/google", headers=EVIL)
    redirect_uri = parse_qs(urlsplit(r.headers["Location"]).query)["redirect_uri"][0]
    assert redirect_uri == CANON + "/account/login/google/callback"


def test_without_a_public_origin_local_development_falls_back_to_the_request_host(app, outbox, monkeypatch):
    """Documented dev-only fallback: production can never be in this state (startup refuses)."""
    monkeypatch.setitem(app.config, "PUBLIC_BASE_URL", "")
    register(app.test_client(), "devuser", VICTIM, Host="localhost:5000")
    assert link_origin(outbox[-1]) == "http://localhost:5000"


# ------------------------------------------------------ trusted-host allowlist
@pytest.fixture
def allowlist(app, monkeypatch):
    monkeypatch.setitem(app.config, "ALLOWED_HOSTS", ["shop.example.com", "health.internal"])


def test_unknown_host_is_rejected_without_echo(app, allowlist):
    r = app.test_client().get("/", headers={"Host": "evil.example"})
    assert r.status_code == 400 and b"evil.example" not in r.data


@pytest.mark.parametrize("host", ["shop.example.com", "SHOP.example.com", "shop.example.com:443", "health.internal"])
def test_allowed_hosts_pass(app, allowlist, host):
    assert app.test_client().get("/", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("host", ["shop.example.com.evil.example", "evilshop.example.com", "example.com", "evil.example"])
def test_lookalike_hosts_are_rejected(app, allowlist, host):
    assert app.test_client().get("/", headers={"Host": host}).status_code == 400


def test_forged_x_forwarded_host_is_rejected_when_proxyfix_trusts_it(app, allowlist, monkeypatch):
    monkeypatch.setattr(app, "wsgi_app", ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1))
    r = app.test_client().get("/", headers={"Host": "shop.example.com", "X-Forwarded-Host": "evil.example"})
    assert r.status_code == 400
    r = app.test_client().get("/", headers={"Host": "internal.platform", "X-Forwarded-Host": "shop.example.com"})
    assert r.status_code == 200


def test_allowlist_is_off_when_not_configured(app, monkeypatch):
    monkeypatch.setitem(app.config, "ALLOWED_HOSTS", [])
    assert app.test_client().get("/", headers={"Host": "anything.example"}).status_code == 200
