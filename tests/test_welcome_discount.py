"""
First-order (welcome) 10% discount.

Existing business rules these tests pin down (taken from app/utils/promotions.py):
  * eligible only if neither the account NOR the phone has any earlier order;
    ANY earlier order counts, including a cancelled one;
  * phones are compared by digits only (every non-digit removed). "+92300..." and
    "0300..." are therefore different numbers - the shop has no country-code rule
    and none was invented;
  * a coupon and the welcome discount never combine (coupon wins);
  * the discount is recorded on the order as coupon_code == "WELCOME10".
The concurrency tests need PostgreSQL (advisory locks).
"""

import threading

import pytest

from app.extensions import db
from app.models.coupon import Coupon
from app.models.order import Order

from .conftest import add_to_cart, checkout, login, requires_postgres

PHONE = "03001112233"


def _orders(app):
    with app.app_context():
        return Order.query.order_by(Order.id).all()


def _welcome_orders(app):
    with app.app_context():
        return Order.query.filter(Order.coupon_code == "WELCOME10").count()


def _buy(app, data, phone, client=None):
    c = client or app.test_client()
    add_to_cart(c, data["bravo"], 1)
    return c, checkout(c, phone=phone, whatsapp_number=phone)


def test_normal_first_order_gets_the_discount(app, data):
    _, r = _buy(app, data, PHONE)
    assert r.status_code == 302
    o = _orders(app)[0]
    assert o.coupon_code == "WELCOME10" and float(o.discount_amount) == 100.0


@pytest.mark.parametrize("variant", ["0300-111 2233", "0300 1112233", "(0300) 111-2233", "03001112233 "])
def test_phone_format_variations_are_the_same_phone(app, data, variant):
    _buy(app, data, PHONE)
    _, r = _buy(app, data, variant)
    assert _welcome_orders(app) == 1, f"'{variant}' must not get a second welcome discount"


def test_plus92_form_is_a_different_number_under_the_documented_digits_only_rule(app, data):
    """Documents existing behaviour: only digits are compared, no country-code folding."""
    _buy(app, data, PHONE)
    _, r = _buy(app, data, "+923001112233")
    assert _welcome_orders(app) == 2


def test_earlier_order_by_same_phone_means_no_discount(app, data):
    _buy(app, data, PHONE)
    c, r = _buy(app, data, PHONE)
    orders = _orders(app)
    assert len(orders) == 2 and float(orders[1].discount_amount) == 0.0


def test_earlier_order_on_the_account_means_no_discount_even_with_a_new_phone(app, data):
    c = login(app.test_client(), "alice")
    _buy(app, data, "03004445566", client=c)
    _, r = _buy(app, data, "03007778899", client=c)
    orders = _orders(app)
    assert float(orders[0].discount_amount) == 100.0 and float(orders[1].discount_amount) == 0.0


def test_cancelled_earlier_order_still_counts_as_history(app, data):
    _buy(app, data, PHONE)
    with app.app_context():
        Order.query.one().status = "cancelled"
        db.session.commit()
    _, r = _buy(app, data, PHONE)
    assert _welcome_orders(app) == 1


def test_welcome_discount_never_combines_with_a_coupon(app, data):
    with app.app_context():
        db.session.add(Coupon(code="SAVE20", discount_type="percent", discount_value=20, is_active=True))
        db.session.commit()
    c = app.test_client()
    add_to_cart(c, data["bravo"], 1)
    c.post("/checkout/apply-coupon", data={"coupon_code": "SAVE20"})
    checkout(c, phone=PHONE, whatsapp_number=PHONE)
    o = _orders(app)[0]
    assert o.coupon_code == "SAVE20" and float(o.discount_amount) == 200.0   # 20% only, not 20% + 10%


def test_failed_order_does_not_consume_the_welcome_offer(app, data, monkeypatch):
    import app.routes.checkout as checkout_module

    def boom(*a, **k):
        raise RuntimeError("simulated failure after the discount was resolved")

    real = checkout_module.OrderItem
    monkeypatch.setattr(checkout_module, "OrderItem", boom)
    c = app.test_client()
    add_to_cart(c, data["bravo"], 1)
    with pytest.raises(RuntimeError):
        checkout(c, phone=PHONE, whatsapp_number=PHONE)
    with app.app_context():
        db.session.rollback()
        assert Order.query.count() == 0, "a failed order must leave nothing behind"
    monkeypatch.setattr(checkout_module, "OrderItem", real)
    r = checkout(c, phone=PHONE, whatsapp_number=PHONE)           # the retry still gets the discount
    assert r.status_code == 302 and _welcome_orders(app) == 1


def _race(app, data, phones, same_account=None, rounds=1):
    n = len(phones)
    barrier = threading.Barrier(n)
    statuses = [None] * n

    def worker(i):
        c = app.test_client()
        try:
            if same_account:
                login(c, same_account)
            add_to_cart(c, data["bravo"], 1)
            barrier.wait()
            statuses[i] = checkout(c, phone=phones[i], whatsapp_number=phones[i]).status_code
        except Exception as exc:
            statuses[i] = exc

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    [t.start() for t in threads]
    [t.join(timeout=60) for t in threads]
    assert not any(isinstance(s, Exception) for s in statuses), statuses
    return statuses


@requires_postgres
def test_simultaneous_orders_same_phone_at_most_one_discount(app, data):
    statuses = _race(app, data, [PHONE] * 6)
    assert _welcome_orders(app) == 1
    # Every other request either re-saw the checkout with the offer withdrawn (200) or - if it started after
    # the first order committed - was placed at full price (302). Nobody else got a discount.
    orders = _orders(app)
    assert len(orders) == statuses.count(302)
    assert sorted(float(o.discount_amount) for o in orders)[-1] == 100.0
    assert sum(1 for o in orders if float(o.discount_amount) > 0) == 1


@requires_postgres
def test_simultaneous_orders_different_phone_formats_at_most_one_discount(app, data):
    _race(app, data, ["03001112233", "0300-1112233", "0300 111 2233", "(0300)1112233"])
    assert _welcome_orders(app) == 1


@requires_postgres
def test_simultaneous_orders_same_account_different_phones_at_most_one_discount(app, data):
    _race(app, data, ["03001110001", "03001110002", "03001110003", "03001110004"], same_account="alice")
    assert _welcome_orders(app) == 1


@requires_postgres
def test_different_phones_each_get_their_own_first_order_discount(app, data):
    _race(app, data, ["03002220001", "03002220002", "03002220003"])
    assert _welcome_orders(app) == 3
