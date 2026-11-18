"""Race-condition tests. They need PostgreSQL (real concurrent connections)."""

import threading

from app.extensions import db
from app.models.coupon import Coupon
from app.models.order import Order
from app.models.product import Product

from .conftest import add_to_cart, checkout, requires_postgres

pytestmark = requires_postgres


def _run_parallel(app, n, worker):
    barrier = threading.Barrier(n)
    results = [None] * n

    def target(i):
        client = app.test_client()
        try:
            results[i] = worker(i, client, barrier)
        except Exception as exc:  # surfaced by the assertions below
            results[i] = exc

    threads = [threading.Thread(target=target, args=(i,)) for i in range(n)]
    [t.start() for t in threads]
    [t.join(timeout=60) for t in threads]
    return results


def test_concurrent_orders_never_oversell_stock(app, data):
    """8 shoppers race for a product that has only 3 units."""

    def worker(i, client, barrier):
        add_to_cart(client, data["charlie"], 1)
        barrier.wait()
        # distinct phones so every buyer is a first order (isolates stock from coupon logic)
        return checkout(client, phone=f"0300555{i:04d}").status_code

    results = _run_parallel(app, 8, worker)
    assert not any(isinstance(r, Exception) for r in results), results
    with app.app_context():
        db.session.expire_all()
        stock = db.session.get(Product, data["charlie"]).stock
        orders = Order.query.count()
        sold = sum(oi.quantity for o in Order.query.all() for oi in o.items)
    assert stock >= 0, "stock went negative"
    assert orders == 3, f"expected exactly 3 successful orders, got {orders}"
    assert sold == 3 and stock == 0


def test_concurrent_checkout_respects_coupon_usage_limit(app, data):
    """A coupon limited to 2 uses must produce at most 2 discounted orders."""
    with app.app_context():
        db.session.add(Coupon(code="TWICE", discount_type="percent", discount_value=10, max_uses=2, is_active=True, is_public=False))
        db.session.commit()

    def worker(i, client, barrier):
        add_to_cart(client, data["bravo"], 1)
        client.post("/checkout/apply-coupon", data={"coupon_code": "TWICE"})
        barrier.wait()
        return checkout(client, phone=f"0300666{i:04d}").status_code

    results = _run_parallel(app, 6, worker)
    assert not any(isinstance(r, Exception) for r in results), results
    with app.app_context():
        db.session.expire_all()
        coupon = Coupon.query.filter_by(code="TWICE").one()
        with_coupon = Order.query.filter_by(coupon_code="TWICE").count()
    assert coupon.used_count <= 2, f"coupon used {coupon.used_count} times (limit 2)"
    assert with_coupon <= 2 and with_coupon == coupon.used_count

