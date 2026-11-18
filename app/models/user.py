from datetime import datetime

from flask import session
from flask_login import UserMixin, user_logged_in
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db, login_manager


class User(UserMixin, db.Model):
    """
    Registered account.

    A single table serves both roles: staff accounts (is_admin=True, created
    via `flask create-admin`) and customer accounts (is_admin=False, created
    via self-service registration at /account/register). Admin routes are
    additionally gated by the `is_admin` flag, never by which blueprint
    issued the login.
    """

    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), nullable=False, unique=True)
    email = db.Column(db.String(150), nullable=False, unique=True)
    phone = db.Column(db.String(30), nullable=True)
    # Required at the registration-form/route level for new accounts (see
    # account.register); nullable here only so existing rows (created
    # before this field existed) don't need a backfill value.
    whatsapp_number = db.Column(db.String(30), nullable=True)
    password_hash = db.Column(db.String(255), nullable=False)
    # Defaults to False: every account-creation call site in this codebase
    # (registration, Google sign-in, `flask create-admin`/`update-admin`)
    # already passes is_admin explicitly, so this default is only a
    # safety net against a future call site that forgets to.
    is_admin = db.Column(db.Boolean, default=False, nullable=False)
    # Lets an admin disable another admin's login without deleting the
    # account (audit trail, order history, etc. stay intact). Defaults to
    # True for every existing row via the migration, so nobody currently
    # able to log in is locked out by this column's introduction.
    is_active = db.Column(db.Boolean, default=True, nullable=False)

    # Email ownership. False until the address is proven (verification link,
    # password-reset link, or a Google-verified sign-up). Unverified accounts
    # still work with their password (so nobody is locked out), but they can
    # never be linked to a Google sign-in without a fresh proof of ownership.
    email_verified = db.Column(db.Boolean, default=False, nullable=False, server_default=db.false())
    email_verified_at = db.Column(db.DateTime, nullable=True)
    # Bumped whenever credentials are (re)claimed by the email owner. Every
    # login session records the value it started with, so bumping it signs out
    # all older sessions (e.g. an attacker who pre-registered the address).
    auth_version = db.Column(db.Integer, default=0, nullable=False, server_default="0")

    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    orders = db.relationship("Order", backref="customer_account", lazy="dynamic")

    @staticmethod
    def username_taken(username: str, exclude_id=None) -> bool:
        """True if another account already has this username, ignoring letter case
        ("Ali" and "ali" are the same name)."""
        query = User.query.filter(db.func.lower(User.username) == (username or "").strip().lower())
        if exclude_id:
            query = query.filter(User.id != exclude_id)
        return query.first() is not None

    @staticmethod
    def find_for_login(identifier: str):
        """Account for a login identifier: exact username, else email (case-insensitive),
        else username ignoring case when that matches exactly one account. Deterministic even
        if two legacy accounts differ only by case (the exact spelling always wins)."""
        identifier = (identifier or "").strip()
        if not identifier:
            return None
        user = User.query.filter(User.username == identifier).first()
        if user:
            return user
        user = User.query.filter(User.email == identifier.lower()).first()
        if user:
            return user
        matches = User.query.filter(db.func.lower(User.username) == identifier.lower()).limit(2).all()
        return matches[0] if len(matches) == 1 else None

    def set_password(self, raw_password: str) -> None:
        self.password_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password: str) -> bool:
        return check_password_hash(self.password_hash, raw_password)

    def __repr__(self):
        return f"<User {self.username}>"

    @property
    def has_real_email(self) -> bool:
        return not self.email.endswith("@noozaibfragrances.internal")

    @property
    def display_email(self):
        """The account's real email, or None if it never provided one.
        Registration leaves email optional (see account.register) but the
        `email` column itself is a required, unique login field — a
        left-blank email gets an internal placeholder there so the account
        still works. That placeholder must never be shown to the customer
        or an admin as if it were a real address; every template shows
        this property instead of `user.email` directly."""
        return self.email if self.has_real_email else None


@user_logged_in.connect
def _start_tracked_session(sender, user):
    from app.utils.auth_sessions import start_session

    start_session(user)


@login_manager.user_loader
def load_user(user_id: str):
    from app.models.auth_session import AuthSession

    user = db.session.get(User, int(user_id))
    if user is None:
        return None
    # Sessions created before the credentials were last changed are dead ...
    if session.get("av", 0) != user.auth_version:
        return None
    # ... and so is any session that was logged out, never registered, or is too old.
    if not AuthSession.is_active_for(session.get("sid"), user.id):
        return None
    return user
