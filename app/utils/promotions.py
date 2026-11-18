"""
First-order welcome discount — independent business logic, not a Coupon
row. 10% off automatically applies to a genuinely first-time customer's
order with no code required.

Eligibility is always recomputed server-side from real Order history at
the moment it matters (checkout render, and again at order submission) —
never trusted from the client, never dependent on a cookie/localStorage
flag a customer could simply clear to reuse the offer.

Storage: the applied discount is recorded on the Order using the existing
`discount_amount` / `coupon_code` columns (coupon_code is a plain display
string, not a foreign key — see Coupon model), tagged with
WELCOME_OFFER_LABEL, so invoices/admin/order history all show it correctly
with zero template changes and no new schema.
"""

import re

from app.extensions import db
from app.models.order import Order

WELCOME_DISCOUNT_PERCENT = 10
WELCOME_OFFER_LABEL = "WELCOME10"
WELCOME_OFFER_MESSAGE = "Welcome offer — 10% off your first order."


def _normalize_phone(phone: str) -> str:
    return re.sub(r"\D", "", phone or "")


def is_first_order_eligible(user, phone: str = "") -> bool:
    """
    True only if neither the logged-in account nor the given phone number
    has ever placed an order before. Checking phone (not just user_id)
    catches the common repeat-abuse case of a guest simply checking out
    again, or a returning guest who registers an account later — without
    any invasive identity verification.
    """
    if user is not None and getattr(user, "is_authenticated", False):
        if getattr(user, "is_admin", False):
            return False
        if Order.query.filter_by(user_id=user.id).first() is not None:
            return False

    digits = _normalize_phone(phone)
    if not digits:
        # No phone to check yet (e.g. initial checkout page load, before
        # a guest has typed anything). Optimistic pending confirmation at
        # submission time, when the phone is known — see checkout.py.
        return True

    # Indexed lookup on the digits-only column ...
    if db.session.query(Order.id).filter(Order.phone_digits == digits).first() is not None:
        return False
    # ... plus a scan ONLY of rows that predate the column (phone_digits IS NULL); after the
    # migration's backfill this set is empty, so the cost no longer grows with the order count.
    for (existing_phone,) in db.session.query(Order.phone).filter(Order.phone_digits.is_(None)):
        if _normalize_phone(existing_phone) == digits:
            return False
    return True


def acquire_first_order_locks(user, phone: str) -> None:
    """
    Serialises first-order claims for the same account and the same
    (digits-only normalised) phone number until the surrounding transaction
    ends. Without it, two simultaneous checkouts both pass
    is_first_order_eligible() before either order exists and both get the
    discount. With it, the second checkout waits for the first to commit (or
    roll back), then re-checks eligibility and sees the first order.

    The lock is transaction-scoped (pg_advisory_xact_lock): it is released
    automatically on commit AND on rollback, so a failed/rolled-back order
    never consumes the offer. Keys are taken in sorted order to avoid
    deadlocks. Only PostgreSQL provides this; SQLite (local development
    only) skips it - see docs/PRODUCTION_AUDIT.md.
    """
    if db.engine.dialect.name != "postgresql":
        return
    keys = []
    digits = _normalize_phone(phone)
    if digits:
        keys.append(f"welcome:phone:{digits}")
    if user is not None and getattr(user, "is_authenticated", False) and not getattr(user, "is_admin", False):
        keys.append(f"welcome:user:{user.id}")
    for key in sorted(keys):
        db.session.execute(db.text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": key})


def normalize_phone(phone: str) -> str:
    """Public name for the digits-only normalisation (stored in orders.phone_digits)."""
    return _normalize_phone(phone)


def calculate_welcome_discount(order_total: float) -> float:
    return round(float(order_total) * (WELCOME_DISCOUNT_PERCENT / 100), 2)
