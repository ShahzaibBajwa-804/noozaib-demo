"""
F2 regression tests: a push subscription can never make the server contact loopback,
private, link-local, metadata or otherwise non-public addresses - not by IP literal,
odd numeric spelling, look-alike hostname, credentials, port, or DNS answer.
DNS is always mocked: no real name server and no internal host is ever contacted.
"""

import json
import socket

import pytest

from app.extensions import db
from app.models.push_subscription import PushSubscription
from app.utils import push_security as ps

PUBLIC_V4 = "142.250.80.74"
PUBLIC_V6 = "2607:f8b0:4004:c07::5f"
KEYS = {"p256dh": "BPaudit" + "x" * 40, "auth": "authkey123"}


def fake_dns(mapping):
    def getaddrinfo(host, port, *a, **k):
        if host not in mapping:
            raise socket.gaierror("no such host")
        out = []
        for addr in mapping[host]:
            fam = socket.AF_INET6 if ":" in addr else socket.AF_INET
            out.append((fam, socket.SOCK_STREAM, 6, "", (addr, 443)))
        return out
    return getaddrinfo


@pytest.fixture
def dns(monkeypatch):
    mapping = {
        "fcm.googleapis.com": [PUBLIC_V4],
        "updates.push.services.mozilla.com": [PUBLIC_V4, PUBLIC_V6],
        "wns2-par02p.notify.windows.com": [PUBLIC_V4],
        "web.push.apple.com": [PUBLIC_V4],
    }
    monkeypatch.setattr(ps.socket, "getaddrinfo", fake_dns(mapping))
    return mapping


# ---------------------------------------------------------------- legitimate endpoints keep working
@pytest.mark.parametrize("endpoint", [
    "https://fcm.googleapis.com/fcm/send/abc:APA91bExample",
    "https://updates.push.services.mozilla.com/wpush/v2/gAAAA",
    "https://wns2-par02p.notify.windows.com/w/?token=BQYAAAB",
    "https://web.push.apple.com/QGh1Zg",
    "https://FCM.GoogleAPIs.com/fcm/send/upper-case-host",
])
def test_real_push_services_are_accepted(dns, endpoint):
    assert ps.is_safe_push_endpoint(endpoint) is True


# ---------------------------------------------------------------- refused: addresses
@pytest.mark.parametrize("endpoint", [
    "https://localhost/x", "https://localhost:8000/x", "https://127.0.0.1/x", "https://127.1/x", "https://0.0.0.0/x",
    "https://[::1]/x", "https://[::]/x", "https://[::ffff:127.0.0.1]/x", "https://[::ffff:7f00:1]/x", "https://[0:0:0:0:0:ffff:7f00:1]/x",
    "https://169.254.169.254/latest/meta-data/", "https://[fd00:ec2::254]/latest/meta-data/", "https://metadata.google.internal/computeMetadata/v1/",
    "https://10.0.0.5/x", "https://172.16.3.4/x", "https://172.31.255.255/x", "https://192.168.1.1/x", "https://100.64.0.1/x",
    "https://[fe80::1]/x", "https://[fc00::1]/x", "https://224.0.0.1/x", "https://255.255.255.255/x", "https://192.0.2.1/x",
    "https://8.8.8.8/x", "https://142.250.80.74/x",                      # even a PUBLIC ip literal is refused (names only)
])
def test_ip_literals_and_internal_hosts_are_refused(dns, endpoint):
    assert ps.is_safe_push_endpoint(endpoint) is False


@pytest.mark.parametrize("endpoint", [
    "https://2130706433/x",          # 127.0.0.1 as one decimal number
    "https://0x7f000001/x",          # hex
    "https://0177.0.0.1/x",          # octal
    "https://0x7f.0.0.1/x",          # mixed
    "https://017700000001/x",
    "https://127.0.0.1.nip.io/x",    # resolver-based aliases of loopback
    "https://localtest.me/x",
    "https://internal.invalid/x",
])
def test_numeric_spellings_and_alias_names_are_refused(dns, endpoint):
    assert ps.is_safe_push_endpoint(endpoint) is False


# ---------------------------------------------------------------- refused: DNS answers (rebinding)
@pytest.mark.parametrize("answers", [
    ["127.0.0.1"], ["10.1.2.3"], ["169.254.169.254"], ["::1"], ["fe80::1"], ["::ffff:10.0.0.1"], ["100.64.1.1"], ["0.0.0.0"],
    [PUBLIC_V4, "127.0.0.1"],                      # one bad address among good ones is enough to refuse
    ["127.0.0.1", PUBLIC_V4],
    [PUBLIC_V6, "::1"],
    [],
])
def test_an_allowed_name_that_resolves_to_a_non_public_address_is_refused(monkeypatch, answers):
    monkeypatch.setattr(ps.socket, "getaddrinfo", fake_dns({"fcm.googleapis.com": answers}))
    assert ps.is_safe_push_endpoint("https://fcm.googleapis.com/fcm/send/x") is False


def test_a_name_that_does_not_resolve_is_refused(monkeypatch):
    monkeypatch.setattr(ps.socket, "getaddrinfo", fake_dns({}))
    assert ps.is_safe_push_endpoint("https://fcm.googleapis.com/x") is False


def test_dns_rebinding_is_caught_at_send_time(app, dns, monkeypatch):
    """Stored while the name was public; later the name points at an internal address."""
    from app.routes import push as push_routes

    with app.app_context():
        db.session.add(PushSubscription(endpoint="https://fcm.googleapis.com/fcm/send/rebind", p256dh="k", auth="a", locale="en"))
        db.session.commit()
    calls = []
    monkeypatch.setattr("pywebpush.webpush", lambda **kw: calls.append(kw))
    monkeypatch.setattr(ps.socket, "getaddrinfo", fake_dns({"fcm.googleapis.com": ["169.254.169.254"]}))
    app.config.update(VAPID_PRIVATE_KEY="k", VAPID_PUBLIC_KEY="p")
    with app.app_context():
        sent, failed = push_routes.send_announcement("t", "b", None)
        assert calls == [] and sent == 0 and failed == 1
        assert PushSubscription.query.count() == 0, "the unsafe row is removed"


def test_legacy_rows_with_internal_endpoints_are_never_contacted(app, dns, monkeypatch):
    from app.routes import push as push_routes

    with app.app_context():
        for ep in ("https://127.0.0.1/x", "https://169.254.169.254/latest", "https://localhost:8000/x", "https://10.0.0.7/x", "http://fcm.googleapis.com/x"):
            db.session.add(PushSubscription(endpoint=ep, p256dh="k", auth="a", locale="en"))
        db.session.add(PushSubscription(endpoint="https://fcm.googleapis.com/fcm/send/good", p256dh="k", auth="a", locale="en"))
        db.session.commit()
    seen = []
    monkeypatch.setattr("pywebpush.webpush", lambda subscription_info, **kw: seen.append(subscription_info["endpoint"]))
    app.config.update(VAPID_PRIVATE_KEY="k", VAPID_PUBLIC_KEY="p")
    with app.app_context():
        push_routes.send_announcement("t", "b", None)
    assert seen == ["https://fcm.googleapis.com/fcm/send/good"]


# ---------------------------------------------------------------- refused: malformed / tricky URLs
@pytest.mark.parametrize("endpoint", [
    "http://fcm.googleapis.com/x",                                  # not https
    "ftp://fcm.googleapis.com/x", "file:///etc/passwd", "gopher://fcm.googleapis.com/", "javascript:alert(1)", "//fcm.googleapis.com/x", "fcm.googleapis.com/x", "",
    "https://user:pw@fcm.googleapis.com/x",                         # credentials
    "https://fcm.googleapis.com@127.0.0.1/x", "https://127.0.0.1@fcm.googleapis.com/x", "https://fcm.googleapis.com:pw@evil.example/x",
    "https://fcm.googleapis.com:8443/x", "https://fcm.googleapis.com:80/x", "https://fcm.googleapis.com:99999/x", "https://fcm.googleapis.com:abc/x",
    "https://fcm.googleapis.com.evil.example/x",                    # suffix confusion
    "https://evilfcm.googleapis.com.evil.example/x", "https://notfcm.googleapis.com/x", "https://fcm.googleapis.com.attacker.io/x",
    "https://evil.example/fcm.googleapis.com", "https://evil.example/?u=https://fcm.googleapis.com/",
    "https://fcm.googleapis.com./x", "https://.fcm.googleapis.com/x", "https://fcm..googleapis.com/x",
    "https://push.services.mozilla.com.evil.example/x", "https://mozilla.com/x", "https://x.notify.windows.com.evil.example/x",
    "https://fcm.googleapis.com\\@127.0.0.1/x", "https://fcm.googleapis.com\\.evil.example/x",
    " https://fcm.googleapis.com/x", "https://fcm.googleapis.com/x ", "https://fcm.googleapis.com/x\n", "https://fcm.googleapis.com/\x00x",
    "https://fcm.googleapis.com/a b", "https://fcm.googleapis.com/é",
    "https://fсm.googleapis.com/x",                            # Cyrillic look-alike
    "https://xn--fcm-9ve.googleapis.com/x",
    "https://" + "a" * 300 + ".example/x", "https://fcm.googleapis.com/" + "a" * 2100,
])
def test_malformed_or_tricky_urls_are_refused(dns, endpoint):
    assert ps.is_safe_push_endpoint(endpoint) is False


@pytest.mark.parametrize("value", [None, 5, 1.5, True, [], {}, ["https://fcm.googleapis.com/x"], b"https://fcm.googleapis.com/x", object()])
def test_non_string_endpoints_are_refused(dns, value):
    assert ps.is_safe_push_endpoint(value) is False


def test_the_validator_never_raises(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("resolver exploded")
    monkeypatch.setattr(ps.socket, "getaddrinfo", broken)
    assert ps.is_safe_push_endpoint("https://fcm.googleapis.com/x") is False


# ---------------------------------------------------------------- the HTTP route
def post_json(client, path, body):
    return client.post(path, data=json.dumps(body), content_type="application/json")


@pytest.mark.parametrize("endpoint", ["https://127.0.0.1/ssrf", "https://169.254.169.254/latest/meta-data/", "https://localhost:8000/x",
                                      "https://[::1]/x", "https://internal.invalid/x", "https://2130706433/x", "https://10.0.0.1/x"])
def test_subscribe_refuses_internal_targets(app, dns, endpoint):
    r = post_json(app.test_client(), "/push/subscribe", {"endpoint": endpoint, "keys": KEYS})
    assert r.status_code == 400
    with app.app_context():
        assert PushSubscription.query.count() == 0


def test_subscribe_accepts_a_real_push_service_and_is_idempotent(app, dns):
    c = app.test_client()
    body = {"endpoint": "https://fcm.googleapis.com/fcm/send/real-1", "keys": KEYS}
    assert post_json(c, "/push/subscribe", body).status_code == 200
    assert post_json(c, "/push/subscribe", body).status_code == 200
    with app.app_context():
        assert PushSubscription.query.count() == 1


def test_subscribe_still_validates_the_keys(app, dns):
    c = app.test_client()
    ep = "https://fcm.googleapis.com/fcm/send/keys"
    for keys in ({}, {"p256dh": "x"}, {"p256dh": "x" * 300, "auth": "a"}, {"p256dh": "x", "auth": "a" * 200}, [], "str", None):
        assert post_json(c, "/push/subscribe", {"endpoint": ep, "keys": keys}).status_code == 400


def test_unsubscribe_ignores_unsafe_input_safely(app, dns):
    assert post_json(app.test_client(), "/push/unsubscribe", {"endpoint": "https://127.0.0.1/x"}).status_code == 200


# ---------------------------------------------------------------- layer 1 on its own: the host allowlist
@pytest.mark.parametrize("host", ["attacker.example", "evil.com", "push.example.org", "fcm.googleapis.com.attacker.example", "googleapis.com", "mozilla.com", "windows.com"])
def test_a_public_name_that_is_not_a_known_push_service_is_refused(monkeypatch, host):
    """Resolves to a perfectly public address - still refused: only real push services are allowed,
    so an attacker-controlled name (and therefore DNS rebinding) can never be used."""
    monkeypatch.setattr(ps.socket, "getaddrinfo", fake_dns({host: [PUBLIC_V4]}))
    assert ps.is_safe_push_endpoint(f"https://{host}/x") is False


def test_rebinding_attacker_name_is_refused_even_when_its_first_answer_is_public(monkeypatch):
    answers = iter([[PUBLIC_V4], ["127.0.0.1"], ["169.254.169.254"]])

    def flipping(host, port, *a, **k):
        addr = next(answers)[0]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, 443))]

    monkeypatch.setattr(ps.socket, "getaddrinfo", flipping)
    assert ps.is_safe_push_endpoint("https://rebind.attacker.example/x") is False
