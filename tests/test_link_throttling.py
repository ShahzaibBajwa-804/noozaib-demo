"""
Reset / verification link throttling: cooldown + supersede (no hard hourly cap), so a
stranger can never keep the real owner out of recovery; generic responses preserved.
"""

import html as _html
import re
import threading
from datetime import datetime, timedelta

import pytest

from app.models.password_reset_token import PURPOSE_RESET, PURPOSE_VERIFY, PasswordResetToken
from app.utils import account_security

from .conftest import age_tokens, google, logged_in, register, requires_postgres, token_from  # noqa: F401

VICTIM = "victim@example.com"


def resets(outbox):
    return [m for m in outbox if "reset-password" in m["body"]]


def forgot(app, email=VICTIM, client=None):
    c = client or app.test_client()
    return c.post("/account/forgot-password", data={"email": email}, follow_redirects=True)


def token_count(app, purpose=None):
    with app.app_context():
        q = PasswordResetToken.query
        return (q.filter_by(purpose=purpose) if purpose else q).count()


def flashes(response):
    """The visible flash messages of a page (HTML-unescaped, so apostrophes compare normally)."""
    page = response.get_data(as_text=True)
    return " | ".join(_html.unescape(m.strip()) for m in re.findall(r'<div class="flash[^"]*">(.*?)</div>', page, re.S))


@pytest.fixture
def victim(app, outbox):
    register(app.test_client(), "victimuser", VICTIM)
    outbox.clear()
    age_tokens(app)
    return VICTIM


# ------------------------------------------------------------------ cooldown
def test_second_request_inside_the_cooldown_sends_nothing_but_looks_identical(app, victim, outbox):
    first = forgot(app)
    second = forgot(app)
    assert len(resets(outbox)) == 1
    msg = b"If an account exists for that email"
    assert msg in first.data and msg in second.data


def test_after_the_cooldown_a_new_link_is_sent_and_the_older_one_still_works(app, victim, outbox):
    forgot(app)
    age_tokens(app)
    forgot(app)
    assert len(resets(outbox)) == 2
    old, new = token_from(resets(outbox)[0], "reset-password"), token_from(resets(outbox)[1], "reset-password")
    for raw in (new,):
        assert app.test_client().get(f"/account/reset-password/{raw}").status_code == 200
    ok = {"password": "ownerpassword1", "confirm_password": "ownerpassword1"}
    assert app.test_client().post(f"/account/reset-password/{old}", data=ok).status_code == 302   # still valid


def test_a_stranger_cannot_lock_the_owner_out_of_recovery(app, victim, outbox):
    """The stranger hammers the form; the owner still gets a working link within one cooldown."""
    for _ in range(4):
        forgot(app, client=app.test_client())                  # stranger, many requests
    assert len(resets(outbox)) == 1                             # only one mail, no flood
    age_tokens(app, seconds=61)                                 # one minute later the owner asks
    forgot(app)
    assert len(resets(outbox)) == 2
    raw = token_from(resets(outbox)[-1], "reset-password")
    ok = {"password": "ownerpassword1", "confirm_password": "ownerpassword1"}
    assert app.test_client().post(f"/account/reset-password/{raw}", data=ok).status_code == 302
    assert app.test_client().post("/account/login", data={"identifier": VICTIM, "password": "ownerpassword1"}).status_code == 302


def test_the_owner_asking_inside_the_cooldown_already_holds_a_working_link(app, victim, outbox):
    forgot(app)                                                 # e.g. the stranger's request landed first
    forgot(app)                                                 # the owner's request is skipped...
    raw = token_from(resets(outbox)[0], "reset-password")      # ...but the mail in the owner's inbox works
    ok = {"password": "ownerpassword1", "confirm_password": "ownerpassword1"}
    assert app.test_client().post(f"/account/reset-password/{raw}", data=ok).status_code == 302


# ----------------------------------------------------------------- supersede
def test_only_the_newest_links_stay_valid(app, victim, outbox):
    for _ in range(5):
        forgot(app)
        age_tokens(app)
    raws = [token_from(m, "reset-password") for m in resets(outbox)]
    assert len(raws) == 5
    c = app.test_client()
    valid = [c.get(f"/account/reset-password/{r}").data.count(b"invalid or has expired") == 0 for r in raws]
    assert valid == [False, False, True, True, True]            # MAX_VALID_LINKS = 3 newest


def test_using_one_link_burns_all_the_others(app, victim, outbox):
    forgot(app)
    age_tokens(app)
    forgot(app)
    a, b = (token_from(m, "reset-password") for m in resets(outbox))
    ok = {"password": "ownerpassword1", "confirm_password": "ownerpassword1"}
    assert app.test_client().post(f"/account/reset-password/{a}", data=ok).status_code == 302
    assert b"invalid or has expired" in app.test_client().get(f"/account/reset-password/{b}").data


def test_reset_and_verify_links_are_throttled_independently(app, victim, outbox):
    forgot(app)
    c = app.test_client()
    c.post("/account/login", data={"identifier": VICTIM, "password": "attackerpw1"})
    c.post("/account/resend-verification")
    assert len(resets(outbox)) == 1 and len([m for m in outbox if "verify-email" in m["body"]]) == 1


# ------------------------------------------------------------ send failures
def test_failed_send_leaves_no_link_and_no_cooldown(app, victim, outbox, monkeypatch):
    monkeypatch.setattr("app.utils.email.send_email", lambda to, subject, body: False)
    r = forgot(app)
    assert b"If an account exists for that email" in r.data     # generic: no enumeration
    assert token_count(app, PURPOSE_RESET) == 0
    monkeypatch.setattr("app.utils.email.send_email", lambda to, subject, body: outbox.append({"to": to, "subject": subject, "body": body}) or True)
    forgot(app)                                                  # immediately works: the failure started no cooldown
    assert len(resets(outbox)) == 1 and token_count(app, PURPOSE_RESET) == 1


def test_failed_send_response_is_identical_to_a_successful_one_and_to_an_unknown_email(app, victim, outbox, monkeypatch):
    ok_page = flashes(forgot(app, VICTIM))
    age_tokens(app)
    monkeypatch.setattr("app.utils.email.send_email", lambda to, subject, body: False)
    failed_page = flashes(forgot(app, VICTIM))
    unknown_page = flashes(forgot(app, "nobody@example.com"))
    cooldown_page = flashes(forgot(app, VICTIM))
    assert "If an account exists for that email" in ok_page
    assert ok_page == failed_page == unknown_page == cooldown_page


def test_when_email_is_unavailable_everyone_gets_the_same_notice(app, monkeypatch):
    monkeypatch.setattr("app.utils.email.email_configured", lambda: False)
    register(app.test_client(), "someone", VICTIM)
    existing = forgot(app, VICTIM).get_data(as_text=True)
    unknown = forgot(app, "nobody@example.com").get_data(as_text=True)
    assert "Email sending isn" in existing and "Email sending isn" in unknown
    assert token_count(app) == 0          # nothing was issued or left behind


def test_resend_tells_the_account_owner_the_truth(app, outbox, monkeypatch):
    c = app.test_client()
    register(c, "owneruser", VICTIM)
    age_tokens(app)
    outbox.clear()
    assert "emailed you a new confirmation link" in flashes(c.post("/account/resend-verification", follow_redirects=True))
    assert "sent a moment ago" in flashes(c.post("/account/resend-verification", follow_redirects=True))
    age_tokens(app)
    monkeypatch.setattr("app.utils.email.send_email", lambda to, subject, body: False)
    page = flashes(c.post("/account/resend-verification", follow_redirects=True))
    assert "couldn't send the email right now" in page and "emailed you a new" not in page


def test_registration_never_claims_an_email_was_sent_when_it_failed(app, monkeypatch):
    monkeypatch.setattr("app.utils.email.send_email", lambda to, subject, body: False)
    c = app.test_client()
    register(c, "owneruser", VICTIM)
    page = flashes(c.get("/account/"))
    assert "couldn't send the confirmation email" in page and "We emailed you a link" not in page
    assert token_count(app, PURPOSE_VERIFY) == 0


def test_google_claim_messages_are_truthful_for_sent_cooldown_and_failure(app, outbox, monkeypatch):
    register(app.test_client(), "legacyuser", VICTIM)
    age_tokens(app)
    outbox.clear()
    g, r = google(app, monkeypatch, VICTIM)
    assert "We emailed a link" in flashes(g.get("/account/login")) and len(outbox) == 1
    g2, r2 = google(app, monkeypatch, VICTIM)                    # inside the cooldown
    assert "sent a moment ago" in flashes(g2.get("/account/login")) and len(outbox) == 1
    age_tokens(app)
    monkeypatch.setattr("app.utils.email.send_email", lambda to, subject, body: False)
    g3, r3 = google(app, monkeypatch, VICTIM)
    page = flashes(g3.get("/account/login"))
    assert "couldn't send the confirmation email" in page and "We emailed a link" not in page
    assert not logged_in(g3)


# ---------------------------------------------------------------- IP limits
def test_forgot_password_is_ip_rate_limited(app, victim, outbox):
    from app.extensions import limiter

    limiter.enabled = True
    try:
        c = app.test_client()
        codes = [c.post("/account/forgot-password", data={"email": VICTIM}).status_code for _ in range(8)]
    finally:
        limiter.enabled = False
        limiter.reset()
    assert 429 in codes


# -------------------------------------------------------------- concurrency
@requires_postgres
def test_simultaneous_requests_for_one_account_issue_exactly_one_link(app, victim, outbox, monkeypatch):
    # Widen the check-then-insert window (the token is generated right after the cooldown
    # check) so that WITHOUT the per-account advisory lock every request slips through.
    import time

    real = account_security.secrets.token_urlsafe

    def slow_token(*a, **k):
        time.sleep(0.2)
        return real(*a, **k)

    monkeypatch.setattr(account_security.secrets, "token_urlsafe", slow_token)
    n = 8
    barrier = threading.Barrier(n)
    errors = []

    def worker():
        try:
            c = app.test_client()
            barrier.wait()
            c.post("/account/forgot-password", data={"email": VICTIM})
        except Exception as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(n)]
    [t.start() for t in threads]
    [t.join(timeout=60) for t in threads]
    assert not errors, errors
    assert len(resets(outbox)) == 1
    assert token_count(app, PURPOSE_RESET) == 1


@requires_postgres
def test_simultaneous_requests_never_leave_more_than_the_allowed_valid_links(app, victim, outbox):
    for _ in range(4):
        forgot(app)
        age_tokens(app)
    barrier = threading.Barrier(5)

    def worker():
        c = app.test_client()
        barrier.wait()
        c.post("/account/forgot-password", data={"email": VICTIM})

    threads = [threading.Thread(target=worker) for _ in range(5)]
    [t.start() for t in threads]
    [t.join(timeout=60) for t in threads]
    with app.app_context():
        live = PasswordResetToken.query.filter(
            PasswordResetToken.purpose == PURPOSE_RESET, PasswordResetToken.used_at.is_(None),
            PasswordResetToken.expires_at > datetime.utcnow() - timedelta(seconds=1),
        ).count()
    assert live <= account_security.MAX_VALID_LINKS
