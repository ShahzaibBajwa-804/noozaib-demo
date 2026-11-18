"""
Email-ownership / account pre-hijacking tests. SMTP is replaced by an in-memory
outbox: nothing is ever sent.
"""

import logging
import threading
from datetime import datetime, timedelta

from app.extensions import db
from app.models.password_reset_token import PURPOSE_VERIFY, PasswordResetToken
from app.models.user import User

from .conftest import age_tokens, google, logged_in, register, requires_postgres, token_from  # noqa: F401

VICTIM = "victim@example.com"


def user(app, email):
    with app.app_context():
        u = User.query.filter_by(email=email).one()
        db.session.expunge(u)
        return u


# ------------------------------------------------------------ registration
def test_registration_with_email_is_unverified_and_sends_one_link(app, outbox):
    c = app.test_client()
    assert register(c, "attacker", VICTIM).status_code == 302
    assert user(app, VICTIM).email_verified is False
    assert len(outbox) == 1 and outbox[0]["to"] == VICTIM
    assert "verify-email" in outbox[0]["body"]
    assert logged_in(c)                                   # compatibility: the account still works


def test_registration_without_email_sends_nothing_and_still_works(app, outbox):
    c = app.test_client()
    assert register(c, "noemail", "").status_code == 302
    assert outbox == [] and logged_in(c)


def test_token_is_stored_hashed_not_raw(app, outbox):
    register(app.test_client(), "attacker", VICTIM)
    raw = token_from(outbox[0], "verify-email")
    with app.app_context():
        t = PasswordResetToken.query.one()
        assert t.token_hash != raw and raw not in t.token_hash and len(t.token_hash) == 64
        assert t.purpose == PURPOSE_VERIFY and t.expires_at > datetime.utcnow() + timedelta(hours=23)


# ------------------------------------------- the pre-hijacking attack itself
def test_pre_hijack_is_defeated_when_the_real_owner_claims_the_account(app, monkeypatch, outbox):
    attacker = app.test_client()
    register(attacker, "attacker", VICTIM, password="attackerpw1")
    assert logged_in(attacker)
    outbox.clear()
    age_tokens(app)                       # the attacker registered a while ago (past the cooldown)

    # 1. The real owner signs in with Google (verified by Google). They are NOT logged into the attacker's
    #    account and nothing is linked silently; they are asked to prove the mailbox instead.
    victim, r = google(app, monkeypatch, VICTIM)
    assert r.status_code == 302 and not logged_in(victim)
    assert user(app, VICTIM).email_verified is False
    assert len(outbox) == 1 and outbox[0]["to"] == VICTIM and "verify-email" in outbox[0]["body"]
    raw = token_from(outbox[0], "verify-email")

    # 2. Owner opens the mailbox link and chooses THEIR password.
    r = victim.post(f"/account/verify-email/{raw}", data={"password": "ownerpassword1", "confirm_password": "ownerpassword1"})
    assert r.status_code == 302
    assert user(app, VICTIM).email_verified is True

    # 3. The attacker's password no longer works and their already-open session is dead.
    assert not logged_in(attacker)
    fresh_attacker = app.test_client()
    assert fresh_attacker.post("/account/login", data={"identifier": VICTIM, "password": "attackerpw1"}).status_code == 200
    assert not logged_in(fresh_attacker)

    # 4. The owner's new password works, and Google sign-in now logs straight into the verified account.
    owner = app.test_client()
    assert owner.post("/account/login", data={"identifier": VICTIM, "password": "ownerpassword1"}).status_code == 302
    assert logged_in(owner)
    g, r = google(app, monkeypatch, VICTIM)
    assert logged_in(g)


def test_google_sign_in_never_links_an_unverified_local_account_silently(app, monkeypatch, outbox):
    register(app.test_client(), "legacy", VICTIM)
    outbox.clear()
    age_tokens(app)
    g, r = google(app, monkeypatch, VICTIM)
    assert not logged_in(g)


def test_google_email_verified_false_is_refused_and_creates_nothing(app, monkeypatch, outbox):
    g, r = google(app, monkeypatch, "new@example.com", verified=False)
    assert not logged_in(g) and outbox == []
    with app.app_context():
        assert User.query.filter_by(email="new@example.com").first() is None


def test_google_verified_new_user_is_created_verified_and_logged_in(app, monkeypatch, outbox):
    g, r = google(app, monkeypatch, "brandnew@example.com")
    assert logged_in(g) and outbox == []
    assert user(app, "brandnew@example.com").email_verified is True


def test_google_deactivated_account_is_refused(app, monkeypatch, outbox):
    c = app.test_client()
    register(c, "verified_user", "v@example.com")
    with app.app_context():
        u = User.query.filter_by(email="v@example.com").one()
        u.email_verified, u.is_active = True, False
        db.session.commit()
    g, r = google(app, monkeypatch, "v@example.com")
    assert not logged_in(g)


# ------------------------------------------------------------- token rules
def _issue(app, outbox, email=VICTIM):
    register(app.test_client(), "user1", email)
    return token_from(outbox[-1], "verify-email")


def test_valid_token_works_exactly_once(app, outbox):
    raw = _issue(app, outbox)
    c = app.test_client()
    data = {"password": "newpassword1", "confirm_password": "newpassword1"}
    assert c.post(f"/account/verify-email/{raw}", data=data).status_code == 302
    assert user(app, VICTIM).email_verified is True
    again = c.post(f"/account/verify-email/{raw}", data={"password": "otherpassword1", "confirm_password": "otherpassword1"})
    assert again.status_code == 302
    assert app.test_client().post("/account/login", data={"identifier": VICTIM, "password": "otherpassword1"}).status_code == 200
    assert app.test_client().post("/account/login", data={"identifier": VICTIM, "password": "newpassword1"}).status_code == 302


def test_expired_token_is_rejected(app, outbox):
    raw = _issue(app, outbox)
    with app.app_context():
        PasswordResetToken.query.update({"expires_at": datetime.utcnow() - timedelta(minutes=1)})
        db.session.commit()
    c = app.test_client()
    assert b"invalid or has expired" in c.get(f"/account/verify-email/{raw}").data
    c.post(f"/account/verify-email/{raw}", data={"password": "newpassword1", "confirm_password": "newpassword1"})
    assert user(app, VICTIM).email_verified is False


def test_garbage_and_wrong_purpose_tokens_are_rejected(app, outbox):
    raw = _issue(app, outbox)
    c = app.test_client()
    assert b"invalid or has expired" in c.get("/account/verify-email/not-a-real-token").data
    # a verification token must not work on the password-reset page, and vice versa
    assert b"invalid or has expired" in c.get(f"/account/reset-password/{raw}").data
    c.post("/account/forgot-password", data={"email": VICTIM})
    reset_raw = token_from(outbox[-1], "reset-password")
    assert b"invalid or has expired" in c.get(f"/account/verify-email/{reset_raw}").data
    assert user(app, VICTIM).email_verified is False


def test_short_password_is_refused_and_token_survives(app, outbox):
    raw = _issue(app, outbox)
    c = app.test_client()
    c.post(f"/account/verify-email/{raw}", data={"password": "short", "confirm_password": "short"})
    assert user(app, VICTIM).email_verified is False
    assert c.post(f"/account/verify-email/{raw}", data={"password": "longenough1", "confirm_password": "longenough1"}).status_code == 302
    assert user(app, VICTIM).email_verified is True


def test_forgot_password_response_does_not_reveal_whether_the_email_exists(app, outbox):
    register(app.test_client(), "user1", VICTIM)
    a = app.test_client().post("/account/forgot-password", data={"email": VICTIM}, follow_redirects=True).data
    b = app.test_client().post("/account/forgot-password", data={"email": "nobody@example.com"}, follow_redirects=True).data
    msg = b"If an account exists for that email"
    assert msg in a and msg in b


def test_resend_verification_is_rate_limited(app, outbox):
    from app.extensions import limiter

    c = app.test_client()
    register(c, "user1", VICTIM)
    outbox.clear()
    limiter.enabled = True
    try:
        codes = [c.post("/account/resend-verification").status_code for _ in range(5)]
    finally:
        limiter.enabled = False
        limiter.reset()
    assert 429 in codes and len(outbox) <= 3


# ------------------------------------------------------ existing behaviour
def test_password_reset_still_works_and_also_proves_ownership_and_kills_old_sessions(app, outbox):
    old = app.test_client()
    register(old, "user1", VICTIM, password="attackerpw1")
    assert logged_in(old)
    outbox.clear()
    c = app.test_client()
    c.post("/account/forgot-password", data={"email": VICTIM})
    raw = token_from(outbox[-1], "reset-password")
    assert c.post(f"/account/reset-password/{raw}", data={"password": "freshpassword1", "confirm_password": "freshpassword1"}).status_code == 302
    assert user(app, VICTIM).email_verified is True
    assert not logged_in(old)
    n = app.test_client()
    assert n.post("/account/login", data={"identifier": VICTIM, "password": "freshpassword1"}).status_code == 302


def test_reset_token_cannot_be_reused(app, outbox):
    register(app.test_client(), "user1", VICTIM)
    outbox.clear()
    c = app.test_client()
    c.post("/account/forgot-password", data={"email": VICTIM})
    raw = token_from(outbox[-1], "reset-password")
    ok = {"password": "freshpassword1", "confirm_password": "freshpassword1"}
    c.post(f"/account/reset-password/{raw}", data=ok)
    c.post(f"/account/reset-password/{raw}", data={"password": "attacker-again1", "confirm_password": "attacker-again1"})
    assert app.test_client().post("/account/login", data={"identifier": VICTIM, "password": "attacker-again1"}).status_code == 200


def test_existing_verified_account_login_and_google_still_work(app, monkeypatch, outbox):
    c = app.test_client()
    register(c, "user1", VICTIM, password="mypassword1")
    with app.app_context():
        u = User.query.filter_by(email=VICTIM).one()
        u.email_verified = True
        db.session.commit()
    n = app.test_client()
    assert n.post("/account/login", data={"identifier": "user1", "password": "mypassword1"}).status_code == 302 and logged_in(n)
    g, r = google(app, monkeypatch, VICTIM)
    assert logged_in(g)


def test_unverified_legacy_account_can_still_log_in_with_its_password(app, outbox):
    register(app.test_client(), "legacy", VICTIM, password="legacypass1")
    n = app.test_client()
    assert n.post("/account/login", data={"identifier": "legacy", "password": "legacypass1"}).status_code == 302
    assert logged_in(n)


def test_sessions_that_predate_the_auth_version_feature_stay_valid(app, outbox):
    c = app.test_client()
    register(c, "user1", VICTIM)
    with c.session_transaction() as s:
        s.pop("av", None)                                  # a session created before this feature existed
    assert logged_in(c)


# --------------------------------------------------------------- privacy
def test_no_raw_token_or_email_address_is_written_to_logs(app, caplog):
    with app.app_context(), app.test_request_context():
        u = User(username="logtest", email="logtest@example.com", is_admin=False)
        u.set_password("pw-for-log-test")
        db.session.add(u)
        db.session.flush()
        from app.utils import account_security

        raw = account_security.issue_token(u, PURPOSE_VERIFY)
        caplog.set_level(logging.DEBUG)
        app.logger.addHandler(caplog.handler)
        account_security.send_verification_link(u, raw)    # SMTP is not configured in tests -> "not sent" branch
        db.session.rollback()
    text = caplog.text
    assert raw not in text and "logtest@example.com" not in text and "verify-email" not in text


# ---------------------------------------------------------- concurrency
@requires_postgres
def test_simultaneous_submissions_of_one_link_only_one_wins(app, outbox):
    raw = _issue(app, outbox)
    n = 6
    barrier = threading.Barrier(n)
    results = [None] * n

    def worker(i):
        c = app.test_client()
        barrier.wait()
        pw = f"candidate-pass-{i}"
        c.post(f"/account/verify-email/{raw}", data={"password": pw, "confirm_password": pw})
        probe = app.test_client()
        results[i] = probe.post("/account/login", data={"identifier": VICTIM, "password": pw}).status_code == 302

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    [t.start() for t in threads]
    [t.join(timeout=60) for t in threads]
    assert sum(1 for r in results if r) == 1, f"{sum(1 for r in results if r)} passwords were accepted from one single-use link"
