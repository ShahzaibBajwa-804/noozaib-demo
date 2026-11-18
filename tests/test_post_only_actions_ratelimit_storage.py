"""
F15 / F16 follow-up regression tests.

F15: logout (customer + admin) and /set-language change session state, so they are POST + CSRF only.
F16: the shared rate-limit store (Redis) is usable by several workers and degrades safely.
"""

import re

import pytest
from flask import Flask
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

from .conftest import login, login_admin, logged_in


def csrf_token(client):
    html = client.get("/").get_data(as_text=True)
    return re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)


@pytest.fixture
def csrf_on(app, monkeypatch):
    """CSRF protection switched back on (the test config disables it)."""
    monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", True)
    return app


# ------------------------------------------------------------------ F15: GET is inert
@pytest.mark.parametrize("path", ["/account/logout", "/admin/logout", "/set-language/ur"])
def test_get_is_not_allowed_on_state_changing_routes(app, data, path):
    c = login_admin(app.test_client()) if path.startswith("/admin") else login(app.test_client(), "alice")
    assert c.get(path).status_code == 405


def test_get_logout_does_not_log_the_customer_out(app, data):
    c = login(app.test_client(), "alice")
    c.get("/account/logout")
    assert logged_in(c)


def test_get_logout_does_not_log_the_admin_out(app, data):
    a = login_admin(app.test_client())
    a.get("/admin/logout")
    assert a.get("/admin/").status_code == 200


def test_get_set_language_does_not_change_the_language(app, data):
    c = app.test_client()
    c.get("/set-language/ur")
    assert '<html lang="ur"' not in c.get("/").get_data(as_text=True)


# ------------------------------------------------------------------ F15: POST works
def test_post_logout_logs_the_customer_out_and_revokes_the_session(app, data):
    c = login(app.test_client(), "alice")
    r = c.post("/account/logout")
    assert r.status_code == 302 and not logged_in(c)


def test_post_logout_logs_the_admin_out(app, data):
    a = login_admin(app.test_client())
    r = a.post("/admin/logout")
    assert r.status_code == 302 and "/admin/login" in r.headers["Location"]
    assert a.get("/admin/", follow_redirects=False).status_code in (302, 401, 403)


def test_post_set_language_switches_and_returns_to_next(app, data):
    c = app.test_client()
    r = c.post("/set-language/ur", data={"next": "/shop"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/shop")
    assert '<html lang="ur"' in c.get("/").get_data(as_text=True)
    c.post("/set-language/en")
    assert '<html lang="ur"' not in c.get("/").get_data(as_text=True)


def test_set_language_next_still_refuses_open_redirects(app):
    r = app.test_client().post("/set-language/ur", data={"next": "https://evil.example/x"})
    assert "evil.example" not in r.headers["Location"]


def test_logout_post_by_anonymous_visitor_is_a_harmless_redirect(app, data):
    assert app.test_client().post("/account/logout").status_code == 302


# ------------------------------------------------------------------ F15: CSRF
@pytest.mark.parametrize("path,who", [("/account/logout", "alice"), ("/admin/logout", "admin"), ("/set-language/ur", None)])
def test_post_without_csrf_token_is_rejected(app, data, csrf_on, path, who):
    c = app.test_client()
    if who == "admin":
        monkey_off = app.config["WTF_CSRF_ENABLED"]
        app.config["WTF_CSRF_ENABLED"] = False
        login_admin(c)
        app.config["WTF_CSRF_ENABLED"] = monkey_off
    elif who:
        app.config["WTF_CSRF_ENABLED"] = False
        login(c, who)
        app.config["WTF_CSRF_ENABLED"] = True
    assert c.post(path).status_code == 400
    if who == "alice":
        assert logged_in(c), "a forged cross-site logout must not log the user out"
    if who is None:
        assert '<html lang="ur"' not in c.get("/").get_data(as_text=True)


def test_post_with_a_valid_csrf_token_succeeds(app, data, csrf_on):
    c = app.test_client()
    app.config["WTF_CSRF_ENABLED"] = False
    login(c, "alice")
    app.config["WTF_CSRF_ENABLED"] = True
    r = c.post("/account/logout", data={"csrf_token": csrf_token(c)})
    assert r.status_code == 302 and not logged_in(c)
    r = c.post("/set-language/ur", data={"csrf_token": csrf_token(c)})
    assert r.status_code == 302


# ------------------------------------------------------------------ F15: callers were all updated
def test_pages_render_logout_and_language_as_post_forms_not_links(app, data):
    c = login(app.test_client(), "alice")
    for page in ("/account/", "/account/orders"):
        html = c.get(page).get_data(as_text=True)
        assert 'href="/account/logout"' not in html
        assert re.search(r'<form method="POST" action="/account/logout"[^>]*>\s*<input type="hidden" name="csrf_token"', html)
    a = login_admin(app.test_client())
    html = a.get("/admin/").get_data(as_text=True)
    assert 'href="/admin/logout"' not in html
    assert html.count('action="/admin/logout"') == 2          # desktop bar + mobile panel
    assert 'href="/set-language' not in c.get("/").get_data(as_text=True)


def test_language_switcher_javascript_posts_with_the_csrf_token():
    from pathlib import Path

    js = (Path(__file__).resolve().parents[1] / "app/static/js/main.js").read_text(encoding="utf-8")
    assert '"?next="' not in js and "window.location.href =\n        \"/set-language" not in js
    block = js[js.index("data-language-option"):js.index("Urdu text direction")]
    assert 'form.method = "POST"' in block and "csrf-token" in block and "form.submit()" in block


# ------------------------------------------------------------------ F16: shared storage
def test_redis_client_library_is_installed_for_shared_storage():
    import redis  # noqa: F401
    from limits.storage import storage_from_string

    assert type(storage_from_string("redis://127.0.0.1:6379/0")).__name__ == "RedisStorage"


def test_app_enables_the_in_memory_fallback_and_headers(app):
    assert app.config["RATELIMIT_IN_MEMORY_FALLBACK_ENABLED"] is True
    assert app.config["RATELIMIT_HEADERS_ENABLED"] is True


def _limited_app(uri, **extra):
    flask_app = Flask(__name__)
    flask_app.config.update(RATELIMIT_STORAGE_URI=uri, RATELIMIT_HEADERS_ENABLED=True, **extra)
    lim = Limiter(get_remote_address, app=flask_app, default_limits=[])

    @flask_app.route("/x")
    @lim.limit("2 per minute")
    def x():
        return "ok"

    return flask_app


def test_unreachable_redis_falls_back_to_per_process_limits_not_500_and_not_unlimited():
    flask_app = _limited_app("redis://127.0.0.1:1/0", RATELIMIT_IN_MEMORY_FALLBACK_ENABLED=True)
    c = flask_app.test_client()
    codes = [c.get("/x").status_code for _ in range(4)]
    assert codes[:2] == [200, 200] and codes[2:] == [429, 429]
    assert c.get("/x").headers.get("Retry-After")


def test_unsupported_storage_scheme_stops_startup_with_a_clear_error():
    with pytest.raises(Exception) as exc:
        _limited_app("nosuchstore://127.0.0.1")
    assert "nosuchstore" in str(exc.value).lower() or "storage" in str(exc.value).lower()


def test_existing_limits_are_unchanged():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "app"
    checkout = (root / "routes/checkout.py").read_text(encoding="utf-8")
    assert '"15 per minute"' in checkout and '"60 per minute"' in checkout
    assert "200 per minute" in (root / "extensions.py").read_text(encoding="utf-8")


# ------------------------------------------------------------------ F16: REAL Redis (opt-in)
# Runs only when TEST_REDIS_URL points at a throw-away Redis (e.g. redis://127.0.0.1:6390/15); skipped otherwise.
import os  # noqa: E402

REAL_REDIS = os.environ.get("TEST_REDIS_URL", "").strip()


@pytest.mark.skipif(not REAL_REDIS, reason="set TEST_REDIS_URL to a throw-away local Redis to run")
def test_two_workers_share_one_budget_through_a_real_redis():
    import uuid

    import redis

    prefix = "f16test-" + uuid.uuid4().hex[:8]
    # Two independent apps + limiters == two separate worker processes sharing one store.
    worker_a = _limited_app(REAL_REDIS, RATELIMIT_KEY_PREFIX=prefix)
    worker_b = _limited_app(REAL_REDIS, RATELIMIT_KEY_PREFIX=prefix)
    a, b = worker_a.test_client(), worker_b.test_client()
    try:
        assert [a.get("/x").status_code, b.get("/x").status_code] == [200, 200]       # budget of 2 used up across both
        r = a.get("/x")
        assert r.status_code == 429 and r.headers.get("Retry-After")
        assert b.get("/x").status_code == 429, "worker B must see worker A's usage"
        client = redis.Redis.from_url(REAL_REDIS)
        assert any(prefix.encode() in k for k in client.scan_iter("*")), "counters live in Redis"
    finally:
        client = redis.Redis.from_url(REAL_REDIS)
        for k in list(client.scan_iter(f"*{prefix}*")):
            client.delete(k)
