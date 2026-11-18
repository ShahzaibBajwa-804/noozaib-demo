"""
Email-ownership and password-reset link handling (customer accounts only).

Security model (why accounts cannot be pre-hijacked):
  * Registering with an email does NOT prove ownership of it. Anyone can type
    someone else's address and choose a password they know.
  * So an unverified account is never trusted with that email. Ownership is
    only established when the *mailbox owner* uses a link we emailed.
  * Every ownership proof FORCES the owner to choose a new password and bumps
    `auth_version`, which kills every older session. A password the attacker
    chose at registration therefore stops working the moment the real owner
    proves the mailbox, and an attacker who was already logged in is signed out.
  * Google sign-in never links to an unverified local account silently: it
    emails a claim link instead (same flow as above).

Links:
  * Built ONLY from the configured canonical origin (PUBLIC_BASE_URL), never from
    the request's Host / X-Forwarded-Host, so a forged Host header cannot make us
    email a victim a link that points at an attacker's server.
  * Random (256-bit), only the SHA-256 hash is stored, single use (consumed with one
    atomic UPDATE), expiring (reset 30 min, verify 24 h), purpose-bound.
  * Raw tokens, links and email addresses are never written to logs.

Throttling (recovery must never be blockable by a stranger):
  * COOLDOWN: at most one link per account and purpose every COOLDOWN_SECONDS
    (no new mail inside the window; the owner simply retries a minute later).
  * SUPERSEDE: at most MAX_VALID_LINKS unused links stay valid per account and
    purpose - issuing a new one retires the oldest, so a stranger needs
    several minutes of requests to invalidate a link the owner already holds.
  * LOCK: on PostgreSQL the check-and-issue runs under a per-account advisory
    lock, so simultaneous requests cannot each slip a link through.
  * A link whose email could not be sent is deleted at once, so a failed send
    never starts a cooldown or leaves a dead link behind.
  * IP limits (see the routes) bound how many accounts one source can poke.
"""

import hashlib
import secrets
from datetime import datetime, timedelta

from flask import current_app, url_for
from sqlalchemy import update

from app.extensions import db
from app.models.password_reset_token import PURPOSE_RESET, PasswordResetToken
from app.utils import email as email_utils

COOLDOWN_SECONDS = 60
MAX_VALID_LINKS = 3

SENT = "sent"
COOLDOWN = "cooldown"
FAILED = "failed"


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode()).hexdigest()


def public_url(endpoint: str, **values) -> str:
    """Absolute URL on the CONFIGURED public origin (falls back to the request
    host only when no PUBLIC_BASE_URL is set, i.e. local development)."""
    base = current_app.config.get("PUBLIC_BASE_URL")
    if base:
        return base + url_for(endpoint, _external=False, **values)
    return url_for(endpoint, _external=True, **values)


def _lock_account(user, purpose: str) -> None:
    if db.engine.dialect.name != "postgresql":
        return
    db.session.execute(
        db.text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
        {"k": f"link:{user.id}:{purpose}"},
    )


def issue_token(user, purpose: str):
    """Creates a link token (does not commit) and returns the raw value, or None
    while the account is inside its cooldown window."""
    _lock_account(user, purpose)
    now = datetime.utcnow()
    recent = PasswordResetToken.query.filter(
        PasswordResetToken.user_id == user.id,
        PasswordResetToken.purpose == purpose,
        PasswordResetToken.created_at > now - timedelta(seconds=COOLDOWN_SECONDS),
    ).count()
    if recent:
        return None
    raw = secrets.token_urlsafe(32)
    db.session.add(
        PasswordResetToken(
            user_id=user.id,
            token_hash=hash_token(raw),
            purpose=purpose,
            created_at=now,
            expires_at=PasswordResetToken.new_expiry(purpose),
        )
    )
    db.session.flush()
    # Retire the oldest unused links beyond MAX_VALID_LINKS (the newest stay valid).
    live = (
        PasswordResetToken.query.filter(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.purpose == purpose,
            PasswordResetToken.used_at.is_(None),
            PasswordResetToken.expires_at > now,
        )
        .order_by(PasswordResetToken.created_at.desc(), PasswordResetToken.id.desc())
        .all()
    )
    for old in live[MAX_VALID_LINKS:]:
        old.used_at = now
    return raw


def discard_token(raw_token: str) -> None:
    """Deletes a link that never reached the mailbox (the send failed)."""
    PasswordResetToken.query.filter_by(token_hash=hash_token(raw_token)).delete(synchronize_session=False)
    db.session.commit()


def request_link(user, purpose: str, *, claim: bool = False) -> str:
    """Issues and emails a link. Commits. Returns SENT, COOLDOWN or FAILED.

    The caller decides how much of this to tell the visitor: routes where the
    visitor is the account owner (registration, dashboard resend, the
    Google-verified claim) can be truthful; the anonymous forgot-password
    form must stay generic (account enumeration)."""
    raw = issue_token(user, purpose)
    db.session.commit()
    if raw is None:
        return COOLDOWN
    if purpose == PURPOSE_RESET:
        ok = send_reset_link(user, raw)
    else:
        ok = send_verification_link(user, raw, claim=claim)
    if not ok:
        discard_token(raw)
        return FAILED
    return SENT


def find_valid_token(raw_token: str, purpose: str):
    token = PasswordResetToken.query.filter_by(token_hash=hash_token(raw_token), purpose=purpose).first()
    if token and token.is_valid and token.user and not token.user.is_admin and token.user.is_active:
        return token
    return None


def prove_email_ownership(user, token, new_password: str) -> bool:
    """The mailbox owner chose a new password through an emailed link: verify the
    address, replace the password, sign out every older session, and burn all
    outstanding links for the account. Caller commits.

    The link is consumed with ONE atomic UPDATE ... WHERE used_at IS NULL, so
    two simultaneous submissions of the same link cannot both succeed; the loser
    gets False and must change nothing."""
    now = datetime.utcnow()
    claimed = db.session.execute(
        update(PasswordResetToken)
        .where(PasswordResetToken.id == token.id, PasswordResetToken.used_at.is_(None),
               PasswordResetToken.expires_at > now)
        .values(used_at=now)
    ).rowcount
    if claimed != 1:
        db.session.rollback()
        return False
    user.set_password(new_password)
    user.email_verified = True
    user.email_verified_at = now
    user.auth_version = (user.auth_version or 0) + 1
    PasswordResetToken.query.filter(
        PasswordResetToken.user_id == user.id, PasswordResetToken.used_at.is_(None)
    ).update({"used_at": now}, synchronize_session=False)
    return True


def send_verification_link(user, raw_token: str, *, claim: bool = False) -> bool:
    url = public_url("account.verify_email", token=raw_token)
    if claim:
        subject = "Confirm your email to use Google sign-in - NOOZAIB FRAGRANCES"
        intro = (
            "Someone tried to sign in to NOOZAIB FRAGRANCES with Google using this email address, "
            "but an account for it already exists and its email was never confirmed."
        )
    else:
        subject = "Confirm your email - NOOZAIB FRAGRANCES"
        intro = "Please confirm that this email address belongs to you."
    body = (
        f"Hi {user.username},\n\n{intro}\n\n"
        "Open the link below and choose a new password. This proves the address is yours and "
        "replaces any earlier password on the account. The link works once and expires in 24 hours:\n\n"
        f"{url}\n\n"
        "If this was not you, ignore this email - nothing changes until the link is used."
    )
    return email_utils.send_email(to=user.email, subject=subject, body=body)


def send_reset_link(user, raw_token: str) -> bool:
    from app.models.password_reset_token import TOKEN_LIFETIME_MINUTES

    url = public_url("account.reset_password", token=raw_token)
    body = (
        f"Hi {user.username},\n\n"
        "We received a request to reset your NOOZAIB FRAGRANCES password.\n"
        f"This link is valid for {TOKEN_LIFETIME_MINUTES} minutes and can only be used once:\n\n{url}\n\n"
        "If you didn't request this, you can safely ignore this email."
    )
    return email_utils.send_email(to=user.email, subject="Reset your NOOZAIB FRAGRANCES password", body=body)
