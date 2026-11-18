"""Server-side tracking of login sessions (see app/models/auth_session.py)."""

import secrets
from datetime import datetime, timedelta

from flask import session

from app.extensions import db
from app.models.auth_session import AUTH_SESSION_MAX_AGE, AuthSession


def start_session(user) -> None:
    """Called on every successful login: remembers the account's credential version
    and registers this login as its own revocable session."""
    cutoff = datetime.utcnow()
    AuthSession.query.filter(
        db.or_(AuthSession.created_at < cutoff - AUTH_SESSION_MAX_AGE,
               AuthSession.revoked_at < cutoff - timedelta(days=1))
    ).delete(synchronize_session=False)
    sid = secrets.token_hex(16)
    db.session.add(AuthSession(id=sid, user_id=user.id))
    db.session.commit()
    session["av"] = user.auth_version
    session["sid"] = sid


def revoke_current_session() -> None:
    """Logout: ends THIS login only. A copied cookie of it stops working immediately."""
    sid = session.pop("sid", None)
    session.pop("av", None)
    if isinstance(sid, str):
        row = db.session.get(AuthSession, sid)
        if row and row.revoked_at is None:
            row.revoked_at = datetime.utcnow()
            db.session.commit()
