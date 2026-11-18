"""
Stock bookkeeping for order status changes.

Checkout deducts stock when an order is placed (see routes/checkout.py), whatever its status.
Business rule: CANCELLING an order that has not shipped returns its units to stock, exactly once;
deleting an order never touches stock. `Order.stock_restored` records that the units were returned.

Both directions are guarded by a single conditional UPDATE on the order row (compare-and-set), so
two concurrent cancels (or a retry) cannot both restore, and the item updates run in the same
transaction as the status change: the caller commits once, or rolls back everything.
"""

from datetime import datetime

from sqlalchemy import update

from app.extensions import db
from app.models.order import Order
from app.models.product import Product

# Units are only returned while the goods are still with the shop.
RESTORABLE_FROM = ("pending", "confirmed", "processing")


def _quantities(order):
    """{product_id: units} for items whose product still exists (deleted products are skipped)."""
    totals = {}
    for item in order.items:
        if item.product_id is not None and item.quantity:
            totals[item.product_id] = totals.get(item.product_id, 0) + int(item.quantity)
    return totals


def change_status(order, new_status):
    """
    Move `order` to `new_status`, keeping stock consistent. Does NOT commit.
    Returns (ok, error_message). On ok=False nothing was changed (the caller should roll back).
    """
    old_status = order.status
    if new_status == old_status:
        return True, None

    now = datetime.utcnow()
    if new_status == "cancelled":
        if old_status in RESTORABLE_FROM:
            gate = db.session.execute(
                update(Order)
                .where(Order.id == order.id, Order.status == old_status, Order.stock_restored.is_(False))
                .values(status="cancelled", stock_restored=True, updated_at=now)
            ).rowcount
            if gate != 1:                      # somebody else changed this order first: do nothing twice
                return False, "This order was just changed by someone else. Reload and try again."
            for product_id, qty in sorted(_quantities(order).items()):
                db.session.execute(update(Product).where(Product.id == product_id).values(stock=Product.stock + qty))
        else:                                  # shipped / delivered: goods left the shop, nothing to return
            db.session.execute(update(Order).where(Order.id == order.id).values(status="cancelled", updated_at=now))
    elif old_status == "cancelled" and order.stock_restored:
        # Re-opening an order whose units went back to stock: take them out again (or refuse).
        gate = db.session.execute(
            update(Order)
            .where(Order.id == order.id, Order.status == "cancelled", Order.stock_restored.is_(True))
            .values(status=new_status, stock_restored=False, updated_at=now)
        ).rowcount
        if gate != 1:
            return False, "This order was just changed by someone else. Reload and try again."
        for product_id, qty in sorted(_quantities(order).items()):
            claimed = db.session.execute(
                update(Product).where(Product.id == product_id, Product.stock >= qty).values(stock=Product.stock - qty)
            ).rowcount
            if claimed != 1:
                return False, "Not enough stock to re-open this order."
    else:
        db.session.execute(update(Order).where(Order.id == order.id).values(status=new_status, updated_at=now))

    db.session.expire(order)
    return True, None
