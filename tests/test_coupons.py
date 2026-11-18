from datetime import datetime, timedelta

from app.extensions import db
from app.models.coupon import Coupon
from app.models.order import Order
from app.models.product import Product

from .conftest import add_to_cart, checkout, login


def _coupon(app, **kw):
    base = dict(discount_type="percent", discount_value=20, is_active=True, is_public=False)
    base.update(kw)
    with app.app_context():
        c = Coupon(**base)
        db.session.add(c)
        db.session.commit()
        return c.id


def _used_up_customer(client, data):
    """Log in alice and burn her one-time first-order discount so coupons are the only discount."""
    login(client, "alice")
    add_to_cart(client, data["bravo"], 1)
    checkout(client)


def _apply(client, code):
    return client.post("/checkout/apply-coupon", data={"coupon_code": code})


def _preview(client, phone="03001112233"):
    return client.get(f"/checkout/discount-preview?phone={phone}").get_json()


def test_valid_coupon_is_applied_and_counted(app, client, data):
    cid = _coupon(app, code="SAVE20")
    _used_up_customer(client, data)
    add_to_cart(client, data["alpha"], 1)
    _apply(client, "save20")  # case-insensitive
    assert _preview(client)["kind"] == "coupon"
    checkout(client)
    with app.app_context():
        assert db.session.get(Coupon, cid).used_count == 1
        assert Order.query.order_by(Order.id.desc()).first().coupon_code == "SAVE20"


def test_expired_inactive_and_minimum_order_coupons_are_rejected(app, client, data):
    _coupon(app, code="OLD", expires_at=datetime.utcnow() - timedelta(days=1))
    _coupon(app, code="OFF", is_active=False)
    _coupon(app, code="BIG", min_order_amount=10000)
    _used_up_customer(client, data)
    add_to_cart(client, data["bravo"], 1)
    for code in ("OLD", "OFF", "BIG", "NOSUCH"):
        _apply(client, code)
        assert _preview(client)["kind"] != "coupon", code


def test_usage_limit_blocks_third_use(app, client, data):
    cid = _coupon(app, code="TWO", max_uses=2)
    for i in range(3):
        c = app.test_client()
        add_to_cart(c, data["bravo"], 1)
        _apply(c, "TWO")
        checkout(c, phone=f"0300777{i:04d}")
    with app.app_context():
        assert db.session.get(Coupon, cid).used_count == 2
        assert Order.query.filter_by(coupon_code="TWO").count() == 2


def test_product_specific_coupon_only_applies_to_its_products(app, client, data):
    with app.app_context():
        c = Coupon(code="ALPHAONLY", discount_type="percent", discount_value=50, is_active=True)
        c.products.append(db.session.get(Product, data["alpha"]))
        db.session.add(c)
        db.session.commit()
    _used_up_customer(client, data)
    add_to_cart(client, data["bravo"], 1)
    _apply(client, "ALPHAONLY")
    assert _preview(client)["kind"] != "coupon"
    add_to_cart(client, data["alpha"], 1)
    _apply(client, "ALPHAONLY")
    assert _preview(client)["kind"] == "coupon"
