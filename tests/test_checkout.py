from app.extensions import db
from app.models.order import Order, OrderItem
from app.models.product import Product

from .conftest import add_to_cart, checkout, login


def _stock(app, pid):
    with app.app_context():
        db.session.expire_all()
        return db.session.get(Product, pid).stock


def test_empty_cart_redirects_to_shop(client):
    r = client.get("/checkout/")
    assert r.status_code == 302 and "/shop" in r.headers["Location"]


def test_guest_order_totals_stock_and_ownership(app, client, data):
    add_to_cart(client, data["bravo"], 2)  # subtotal 2000 -> delivery 200; first-order 10% = 200
    r = checkout(client)
    assert r.status_code == 302 and "/order/success/" in r.headers["Location"]
    with app.app_context():
        o = Order.query.one()
        assert o.user_id is None and o.status == "pending" and o.payment_method == "Cash on Delivery"
        assert float(o.subtotal_amount) == 2000.0
        assert float(o.discount_amount) == 200.0          # automatic first-order 10%
        assert float(o.delivery_fee) == 200.0              # below Rs. 3,000
        assert float(o.total_amount) == 2000.0 - 200.0 + 200.0
        assert OrderItem.query.filter_by(order_id=o.id).count() == 1
    assert _stock(app, data["bravo"]) == 8


def test_free_delivery_threshold_boundaries(app, client, data):
    from app.utils.delivery import calculate_delivery_fee
    assert calculate_delivery_fee(2999) == 200
    assert calculate_delivery_fee(3000) == 0
    assert calculate_delivery_fee(4000) == 0
    add_to_cart(client, data["alpha"], 1)  # 4000
    checkout(client)
    with app.app_context():
        assert float(Order.query.one().delivery_fee) == 0.0


def test_client_cannot_set_price_or_discount(app, client, data):
    add_to_cart(client, data["bravo"], 1)
    r = checkout(client, price="1", unit_price="1", total_amount="1", discount_amount="999", delivery_fee="0")
    assert r.status_code == 302
    with app.app_context():
        o = Order.query.one()
        assert float(o.subtotal_amount) == 1000.0
        assert float(o.discount_amount) == 100.0           # only the server-computed 10%
        assert float(o.delivery_fee) == 200.0


def test_stock_is_deducted_and_oversell_is_refused(app, client, data):
    add_to_cart(client, data["charlie"], 3)                 # exactly the stock
    assert checkout(client).status_code == 302
    assert _stock(app, data["charlie"]) == 0
    other = app.test_client()
    other.post("/cart/add", data={"product_id": data["charlie"], "quantity": 1}, headers={"X-Requested-With": "XMLHttpRequest"})
    checkout(other)
    with app.app_context():
        assert Order.query.count() == 1, "no second order may be created for an out-of-stock product"
    assert _stock(app, data["charlie"]) == 0


def test_stock_changed_between_cart_and_submit_is_clamped_never_oversold(app, client, data):
    add_to_cart(client, data["charlie"], 3)
    with app.app_context():
        db.session.get(Product, data["charlie"]).stock = 1
        db.session.commit()
    checkout(client)  # the cart is clamped to the 1 unit left (app behaviour), never oversold
    with app.app_context():
        sold = sum(oi.quantity for oi in OrderItem.query.all())
    assert sold <= 1
    assert _stock(app, data["charlie"]) == 1 - sold


def test_validation_errors_do_not_create_orders(app, client, data):
    add_to_cart(client, data["bravo"], 1)
    r = checkout(client, phone="12", customer_name="")
    assert r.status_code == 200
    with app.app_context():
        assert Order.query.count() == 0


def test_logged_in_customer_order_is_linked_and_second_order_has_no_welcome_discount(app, client, data):
    login(client, "alice")
    add_to_cart(client, data["bravo"], 1)
    checkout(client)
    add_to_cart(client, data["bravo"], 1)
    checkout(client)
    with app.app_context():
        orders = Order.query.order_by(Order.id).all()
        assert [o.user_id for o in orders] == [data["alice"], data["alice"]]
        assert float(orders[0].discount_amount) == 100.0
        assert float(orders[1].discount_amount) == 0.0
