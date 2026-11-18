from datetime import datetime, timedelta

from app.extensions import db

# A login session is honoured for at most this long (the signed cookie itself has no
# server-enforced expiry, so without this a copied cookie would work forever).
AUTH_SESSION_MAX_AGE = timedelta(days=30)


class AuthSession(db.Model):
    """
    One row per login. The session cookie carries the row's random id ("sid"); the
    user loader only accepts a cookie whose row exists, belongs to that user, is
    not revoked and is not too old. Logging out revokes THIS row only (other
    devices stay signed in); a password / ownership change instead bumps
    users.auth_version, which ends every session of that account at once.
    """

    __tablename__ = "auth_sessions"

    id = db.Column(db.String(32), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    revoked_at = db.Column(db.DateTime, nullable=True)

    @staticmethod
    def is_active_for(sid, user_id: int) -> bool:
        if not isinstance(sid, str) or len(sid) != 32:
            return False
        row = db.session.get(AuthSession, sid)
        return bool(
            row
            and row.user_id == user_id
            and row.revoked_at is None
            and row.created_at > datetime.utcnow() - AUTH_SESSION_MAX_AGE
        )
