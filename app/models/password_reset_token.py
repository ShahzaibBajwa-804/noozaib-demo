from datetime import datetime, timedelta

from app.extensions import db

# Kept short and rotated frequently by design — a reset link is only ever
# meant to be used within minutes of being requested.
TOKEN_LIFETIME_MINUTES = 30

# One table serves two single-use, hashed, expiring link types. A password reset
# stays short-lived; an email-ownership link may sit in an inbox for a day.
PURPOSE_RESET = "reset"
PURPOSE_VERIFY = "verify"
LIFETIME_MINUTES = {PURPOSE_RESET: TOKEN_LIFETIME_MINUTES, PURPOSE_VERIFY: 24 * 60}


class PasswordResetToken(db.Model):
    """
    A single-use, time-limited customer password-reset token.

    Only the SHA-256 hash of the actual token is stored — the raw token
    exists only in the emailed link and briefly in memory when issued, so
    a database leak alone can never be used to reset an account's
    password. Admin accounts never receive one of these (see
    app/routes/account.py, which only issues resets for non-admin users).
    """

    __tablename__ = "password_reset_tokens"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token_hash = db.Column(db.String(64), nullable=False, unique=True, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    used_at = db.Column(db.DateTime, nullable=True)
    purpose = db.Column(db.String(16), nullable=False, default=PURPOSE_RESET, server_default=PURPOSE_RESET)

    user = db.relationship("User")

    @staticmethod
    def new_expiry(purpose: str = PURPOSE_RESET) -> datetime:
        return datetime.utcnow() + timedelta(minutes=LIFETIME_MINUTES.get(purpose, TOKEN_LIFETIME_MINUTES))

    @property
    def is_valid(self) -> bool:
        return self.used_at is None and self.expires_at > datetime.utcnow()
