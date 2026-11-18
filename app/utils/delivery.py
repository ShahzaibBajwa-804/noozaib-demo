"""
Server-side free-delivery threshold. Shared by cart, checkout, and order
creation so the rule is calculated in exactly one place and can never be
bypassed from the browser.
"""

FREE_DELIVERY_THRESHOLD = 3000.0

# The delivery charge applied when the merchandise subtotal is below the
# free-delivery threshold. There is no other configured delivery fee
# elsewhere in the project (delivery was previously always free), so this
# is the single source of truth for the "existing applicable delivery
# charge" referenced at checkout.
STANDARD_DELIVERY_FEE = 200.0


def calculate_delivery_fee(merchandise_subtotal: float) -> float:
    """
    merchandise_subtotal must be the RAW cart/order subtotal — before any
    coupon or first-order discount — so a discount can never push an
    order under the threshold and strip away free delivery it already
    qualified for.
    """
    if float(merchandise_subtotal) >= FREE_DELIVERY_THRESHOLD:
        return 0.0
    return STANDARD_DELIVERY_FEE


def amount_to_unlock_free_delivery(merchandise_subtotal: float) -> float:
    remaining = FREE_DELIVERY_THRESHOLD - float(merchandise_subtotal)
    return max(0.0, remaining)
