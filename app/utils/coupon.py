"""
Session-based coupon application, mirroring app/utils/cart.py's pattern.

The coupon CODE is kept in the session; the actual discount amount is
always recomputed server-side from the live Coupon record and the current
cart total at every point it's needed (view_cart, checkout GET, checkout
POST) — never trusted from the client and never cached stale in the
session itself.
"""

from flask import session

from app.models.coupon import Coupon

COUPON_SESSION_KEY = "coupon_code"


def set_coupon_code(code: str) -> None:
    session[COUPON_SESSION_KEY] = code.strip().upper()


def clear_coupon() -> None:
    session.pop(COUPON_SESSION_KEY, None)


def get_coupon_code() -> str | None:
    return session.get(COUPON_SESSION_KEY)


def get_active_coupon_and_discount(order_total: float, cart_product_ids=None):
    """
    Returns (coupon_or_None, discount_amount, error_message_or_None) for
    whatever coupon code (if any) is currently in the session, validated
    against the given order_total.

    cart_product_ids (optional): the product IDs currently in the cart.
    A coupon assigned to specific product(s) in Admin only ever applies
    when at least one of those products is actually in the cart — a
    product-specific coupon can never silently discount an unrelated
    order just because the code happens to be known. A global coupon
    (no products assigned) is unaffected by this check, exactly as
    before.
    """
    code = get_coupon_code()
    if not code:
        return None, 0.0, None

    coupon = Coupon.query.filter_by(code=code).first()
    if not coupon:
        clear_coupon()
        from app.utils.i18n import t
        return None, 0.0, t("That coupon code no longer exists.")

    is_valid, error = coupon.is_valid_for(order_total)
    if not is_valid:
        return None, 0.0, error

    if not coupon.is_global:
        from app.utils.i18n import t
        coupon_product_ids = {p.id for p in coupon.products}
        if not coupon_product_ids.intersection(cart_product_ids or []):
            return None, 0.0, t("This coupon only applies to specific products that aren't in your cart.")

    return coupon, coupon.calculate_discount(order_total), None
