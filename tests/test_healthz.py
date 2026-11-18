"""
/healthz liveness probe: constant, cheap, discloses nothing, works behind a
proxy and with the Host allowlist active.
"""

import json

from sqlalchemy import event

from app.extensions import db


def test_healthz_returns_ok_json(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.mimetype == "application/json"
    assert json.loads(r.get_data(as_text=True)) == {"status": "ok"}
    assert r.headers["Cache-Control"] == "no-store"


def test_healthz_supports_head_and_rejects_writes(client):
    assert client.head("/healthz").status_code == 200
    assert client.post("/healthz").status_code == 405


def test_healthz_does_not_touch_the_database_or_session(app, client):
    queries = []

    def count(conn, cursor, statement, *args):
        queries.append(statement)

    with app.app_context():
        event.listen(db.engine, "before_cursor_execute", count)
    try:
        r = client.get("/healthz")
    finally:
        with app.app_context():
            event.remove(db.engine, "before_cursor_execute", count)
    assert r.status_code == 200
    assert queries == []
    assert "Set-Cookie" not in r.headers


def test_healthz_body_is_constant_and_leaks_nothing(app, client):
    body = client.get("/healthz").get_data(as_text=True)
    assert json.loads(body) == {"status": "ok"}      # (whitespace differs between debug and production)
    secret = app.config.get("SECRET_KEY") or ""
    db_uri = str(app.config.get("SQLALCHEMY_DATABASE_URI") or "")
    assert (not secret or secret not in body) and db_uri not in body


def test_healthz_is_reachable_with_any_host_while_the_allowlist_is_active(app, client, monkeypatch):
    monkeypatch.setitem(app.config, "ALLOWED_HOSTS", ["shop.example.com"])
    # the allowlist still protects every other page ...
    assert client.get("/robots.txt", headers={"Host": "evil.example"}).status_code == 400
    # ... but probes that use internal host names or addresses get their 200
    for host in ("evil.example", "10.0.0.7:10000", "localhost"):
        r = client.get("/healthz", headers={"Host": host})
        assert r.status_code == 200 and json.loads(r.get_data(as_text=True)) == {"status": "ok"}


def test_healthz_behind_a_proxy_ignores_forwarded_headers(app, client):
    r = client.get("/healthz", headers={"X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "https",
                                        "X-Forwarded-For": "203.0.113.9"})
    assert r.status_code == 200
    assert "evil.example" not in r.get_data(as_text=True)
    assert "evil.example" not in "".join(r.headers.values())


def test_healthz_is_exempt_from_the_rate_limit(app, client):
    from app.extensions import limiter

    limiter.enabled = True
    try:
        codes = {client.get("/healthz").status_code for _ in range(250)}   # default limit is 200/minute
    finally:
        limiter.enabled = False
    assert codes == {200}
