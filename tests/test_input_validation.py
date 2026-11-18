"""
F1 / F5 regression tests: non-finite and oversized numeric input, over-long text, and
malformed JSON must be refused at the server (a clean 4xx / validation message), never
stored, never reach an order total, and never produce a 500.
"""

import math
from decimal import Decimal

import pytest

from app.extensions import db
from app.models.coupon import Coupon
from app.models.order import Order
from app.models.product import Product
from app.models.user import User
from app.utils import validation as V

from .conftest import add_to_cart, checkout, login_admin, requires_postgres

NON_FINITE = ["nan", "NaN", "+nan", "inf", "+inf", "-inf", "Infinity", "-Infinity", "1e999", "-1e999", "1e308", "1E+400"]


# ---------------------------------------------------------------- the helpers themselves
@pytest.mark.parametrize("raw", NON_FINITE + ["", "  ", None, "abc", "1,5", "0", "-1", "10000000.01", "1" * 41])
def test_parse_money_rejects_bad_values(raw):
    assert V.parse_money(raw) is None


@pytest.mark.parametrize("raw,expected", [("1", 1.0), ("0.01", 0.01), ("1499.50", 1499.5), (" 2000 ", 2000.0), ("10000000", 10000000.0)])
def test_parse_money_accepts_normal_values(raw, expected):
    assert V.parse_money(raw) == expected


def test_parse_money_allow_zero_and_minimum():
    assert V.parse_money("0", allow_zero=True) == 0.0
    assert V.parse_money("-0.5", allow_zero=True) is None


@pytest.mark.parametrize("raw", NON_FINITE + ["1.5", "1e3", "", None, "x", "-1", "1000001", "99999999999999999999"])
def test_parse_count_rejects_bad_values(raw):
    assert V.parse_count(raw) is None


@pytest.mark.parametrize("raw,expected", [("0", 0), ("7", 7), (" 12 ", 12), ("1000000", 1000000)])
def test_parse_count_accepts_whole_numbers(raw, expected):
    assert V.parse_count(raw) == expected


def test_is_finite_number():
    assert V.is_finite_number(Decimal("3.5")) and V.is_finite_number(0) and V.is_finite_number("12")
    assert not V.is_finite_number(float("nan")) and not V.is_finite_number(float("inf"))
    assert not V.is_finite_number(Decimal("NaN")) and not V.is_finite_number(None) and not V.is_finite_number("x")


# ---------------------------------------------------------------- admin product form (F1 / F5)
def product_form(data, **over):
    d = {"name": "Probe", "price": "1000", "stock": "5", "category_id": str(data["category"]), "gender": "Men", "is_active": "on"}
    d.update(over)
    return d


def count_products(app, name="Probe"):
    with app.app_context():
        return Product.query.filter_by(name=name).count()


@pytest.mark.parametrize("bad", NON_FINITE + ["0", "-5", "abc", "", "10000000.01"])
def test_new_product_rejects_bad_price(app, data, bad):
    a = login_admin(app.test_client())
    r = a.post("/admin/products/new", data=product_form(data, price=bad))
    assert r.status_code == 200, "validation error page, not a redirect and never a 500"
    assert count_products(app) == 0


@pytest.mark.parametrize("bad", NON_FINITE + ["-1", "x", "1.5", "99999999999999999999", "1000001"])
def test_new_product_rejects_bad_stock(app, data, bad):
    a = login_admin(app.test_client())
    r = a.post("/admin/products/new", data=product_form(data, stock=bad))
    assert r.status_code == 200 and count_products(app) == 0


@pytest.mark.parametrize("bad", NON_FINITE + ["x", "10000000.01", "500"])
def test_new_product_rejects_bad_compare_price(app, data, bad):
    a = login_admin(app.test_client())
    r = a.post("/admin/products/new", data=product_form(data, price="1000", compare_price=bad))
    assert r.status_code == 200 and count_products(app) == 0


def test_new_product_accepts_a_normal_form(app, data):
    a = login_admin(app.test_client())
    r = a.post("/admin/products/new", data=product_form(data, price="1250.50", compare_price="1500", stock="0"))
    assert r.status_code == 302 and count_products(app) == 1
    with app.app_context():
        p = Product.query.filter_by(name="Probe").one()
        assert p.price == Decimal("1250.50") and p.stock == 0 and math.isfinite(float(p.price))


def test_product_text_too_long_is_a_validation_error_not_a_500(app, data):
    a = login_admin(app.test_client())
    r = a.post("/admin/products/new", data=product_form(data, name="N" * 500))
    assert r.status_code == 200 and count_products(app, "N" * 500) == 0
    r = a.post("/admin/products/new", data=product_form(data, sku="S" * 100, name="Probe2"))
    assert r.status_code == 200 and count_products(app, "Probe2") == 0


@pytest.mark.parametrize("bad", ["nan", "inf", "-inf", "1e308", "1e999", "99999999999999999999"])
def test_edit_product_rejects_bad_numbers(app, data, bad):
    a = login_admin(app.test_client())
    for field in ("price", "stock"):
        form = product_form(data, name="Alpha")
        form[field] = bad
        r = a.post(f"/admin/products/{data['alpha']}/edit", data=form)
        assert r.status_code == 200
    with app.app_context():
        p = db.session.get(Product, data["alpha"])
        assert p.price == Decimal("4000") and p.stock == 10


# ---------------------------------------------------------------- admin coupon form (F1 / F5)
def coupon_form(**over):
    d = {"code": "PROBE", "discount_type": "percent", "discount_value": "10", "is_active": "on"}
    d.update(over)
    return d


def coupon_count(app, code="PROBE"):
    with app.app_context():
        return Coupon.query.filter_by(code=code).count()


@pytest.mark.parametrize("bad", NON_FINITE + ["0", "-5", "x", "", "101", "10000001"])
def test_new_percent_coupon_rejects_bad_value(app, data, bad):
    a = login_admin(app.test_client())
    r = a.post("/admin/coupons/new", data=coupon_form(discount_value=bad))
    assert r.status_code == 200 and coupon_count(app) == 0


@pytest.mark.parametrize("bad", NON_FINITE + ["0", "-5", "x", "10000001"])
def test_new_fixed_coupon_rejects_bad_value(app, data, bad):
    a = login_admin(app.test_client())
    r = a.post("/admin/coupons/new", data=coupon_form(discount_type="fixed", discount_value=bad))
    assert r.status_code == 200 and coupon_count(app) == 0


@pytest.mark.parametrize("field,bad", [("min_order_amount", "nan"), ("min_order_amount", "inf"), ("min_order_amount", "-1"), ("min_order_amount", "1e308"),
                                       ("max_uses", "99999999999999999999"), ("max_uses", "-3"), ("max_uses", "1.5"), ("max_uses", "inf"), ("max_uses", "1000001"),
                                       ("expires_at", "not-a-date"), ("expires_at", "2026-13-45"), ("code", "C" * 100)])
def test_new_coupon_rejects_bad_optional_fields(app, data, field, bad):
    a = login_admin(app.test_client())
    r = a.post("/admin/coupons/new", data=coupon_form(**{field: bad}))
    assert r.status_code == 200
    assert coupon_count(app) == 0 and coupon_count(app, "C" * 100) == 0


def test_new_coupon_accepts_a_normal_form(app, data):
    a = login_admin(app.test_client())
    r = a.post("/admin/coupons/new", data=coupon_form(discount_type="fixed", discount_value="250", min_order_amount="1000", max_uses="5", expires_at="2099-01-31"))
    assert r.status_code == 302 and coupon_count(app) == 1


def test_edit_coupon_rejects_nan(app, data):
    with app.app_context():
        c = Coupon(code="EDITME", discount_type="percent", discount_value=10, is_active=True)
        db.session.add(c); db.session.commit(); cid = c.id
    a = login_admin(app.test_client())
    r = a.post(f"/admin/coupons/{cid}/edit", data=coupon_form(code="EDITME", discount_value="nan"))
    assert r.status_code == 200
    with app.app_context():
        assert db.session.get(Coupon, cid).discount_value == Decimal("10")


# ---------------------------------------------------------------- downstream defence in depth (rows that already hold NaN)
# PostgreSQL NUMERIC can hold NaN (that is how the staging audit produced free orders); SQLite cannot, so these run on PostgreSQL only.
@requires_postgres
def test_a_product_that_already_has_a_nan_price_cannot_be_bought(app, data):
    with app.app_context():
        p = Product(name="Legacy NaN", slug="legacy-nan", price=Decimal("NaN"), stock=5, category_id=data["category"], gender="Men", is_active=True)
        db.session.add(p); db.session.commit(); pid = p.id
    c = app.test_client()
    r = c.post("/cart/add", data={"product_id": pid, "quantity": 1}, headers={"X-Requested-With": "XMLHttpRequest"})
    assert r.status_code == 400
    assert c.get("/cart/mini").get_json()["is_empty"] is True


@requires_postgres
def test_a_nan_price_already_in_a_cart_is_dropped_at_checkout(app, data):
    c = app.test_client()
    add_to_cart(c, data["bravo"])
    with app.app_context():
        db.session.get(Product, data["bravo"]).price = Decimal("NaN"); db.session.commit()
    r = c.get("/checkout/", follow_redirects=False)
    assert r.status_code == 302                       # cart emptied -> back to the shop
    assert c.get("/cart/mini").get_json()["is_empty"] is True
    with app.app_context():
        assert Order.query.count() == 0


@requires_postgres
def test_a_coupon_that_already_has_a_nan_value_gives_no_discount(app, data):
    with app.app_context():
        db.session.add(Coupon(code="LEGACYNAN", discount_type="percent", discount_value=Decimal("NaN"), is_active=True))
        db.session.commit()
    c = app.test_client()
    add_to_cart(c, data["bravo"], 2)
    c.post("/checkout/apply-coupon", data={"coupon_code": "LEGACYNAN"})
    preview = c.get("/checkout/discount-preview", query_string={"phone": "0300000000"}).get_json()
    assert preview["kind"] != "coupon" and math.isfinite(preview["discount"]) and math.isfinite(preview["total"])
    checkout(c, phone="03001239999")
    with app.app_context():
        for o in Order.query.all():
            assert math.isfinite(float(o.total_amount)) and math.isfinite(float(o.discount_amount))
            assert o.coupon_code != "LEGACYNAN"


def test_shop_price_filters_ignore_nan_and_infinity(app, data):
    c = app.test_client()
    for qs in ("price_min=nan", "price_max=inf", "price_min=-inf&price_max=nan", "price_min=1e999"):
        assert c.get("/shop?" + qs).status_code == 200


# ---------------------------------------------------------------- F5: other inputs that used to be 500s
def test_over_long_username_is_a_validation_error(app, data):
    c = app.test_client()
    r = c.post("/account/register", data={"username": "u" * 200, "email": "long@example.com", "phone": "03001234567", "whatsapp_number": "03001234567",
                                           "password": "Passw0rd!", "confirm_password": "Passw0rd!"})
    assert r.status_code == 200
    with app.app_context():
        assert User.query.filter_by(email="long@example.com").count() == 0


@pytest.mark.parametrize("field,value", [("email", "e" * 200 + "@example.com"), ("phone", "1" * 40), ("whatsapp_number", "1" * 40)])
def test_other_over_long_registration_fields(app, data, field, value):
    form = {"username": "shortname", "email": "ok@example.com", "phone": "03001234567", "whatsapp_number": "03001234567", "password": "Passw0rd!", "confirm_password": "Passw0rd!"}
    form[field] = value
    r = app.test_client().post("/account/register", data=form)
    assert r.status_code == 200
    with app.app_context():
        assert User.query.filter_by(username="shortname").count() == 0


def test_over_long_password_is_rejected_without_hashing_it(app, data):
    pw = "p" * 5000
    r = app.test_client().post("/account/register", data={"username": "pwuser", "email": "pw@example.com", "phone": "03001234567", "whatsapp_number": "03001234567",
                                                          "password": pw, "confirm_password": pw})
    assert r.status_code == 200
    with app.app_context():
        assert User.query.filter_by(username="pwuser").count() == 0


def test_admin_user_form_rejects_over_long_values(app, data):
    a = login_admin(app.test_client())
    r = a.post("/admin/users/new", data={"username": "x" * 200, "email": "adm@example.com", "password": "LongEnough#1", "confirm_password": "LongEnough#1"})
    assert r.status_code == 200
    with app.app_context():
        assert User.query.filter_by(email="adm@example.com").count() == 0


def test_category_name_too_long(app, data):
    a = login_admin(app.test_client())
    assert a.post("/admin/categories/new", data={"name": "C" * 300}).status_code == 200


def test_values_that_overflow_a_database_column_become_400_not_500(app, data):
    """Safety net for any input the explicit checks miss: DataError -> generic 400 page."""
    c = app.test_client()
    r = c.post("/cart/add", data={"product_id": "9" * 40, "quantity": 1}, headers={"X-Requested-With": "XMLHttpRequest"})
    assert r.status_code in (400, 404)
    assert b"Traceback" not in r.data and b"psycopg2" not in r.data and b"sqlalchemy" not in r.data.lower()


def test_data_error_handler_returns_generic_400(app, data, monkeypatch):
    from sqlalchemy.exc import DataError

    def boom():
        raise DataError("SELECT secret FROM t", {"p": 1}, Exception("boom"))

    monkeypatch.setattr("app.routes.cart.cart_utils.get_cart_items_validated", boom)
    r = app.test_client().get("/cart/")
    assert r.status_code == 400
    assert b"SELECT" not in r.data and b"secret" not in r.data and b"Traceback" not in r.data


def test_oversized_request_body_is_413(app, data):
    big = b"x" * (21 * 1024 * 1024)
    r = app.test_client().post("/cart/add", data=big, content_type="application/octet-stream")
    assert r.status_code == 413


@pytest.mark.parametrize("path", ["/push/subscribe", "/push/unsubscribe"])
def test_deeply_nested_json_is_a_400_not_a_500(app, data, path):
    body = "[" * 100000 + "]" * 100000
    r = app.test_client().post(path, data=body, content_type="application/json")
    assert r.status_code in (200, 400)               # unsubscribe always answers {"success": true}
    assert b"Traceback" not in r.data and b"Recursion" not in r.data
    if path == "/push/subscribe":
        assert r.status_code == 400


@pytest.mark.parametrize("body", ["{not json", "null", "[1,2,3]", '"string"', "123", '{"endpoint": 5, "keys": 7}', '{"endpoint": "https://x", "keys": []}'])
def test_malformed_push_bodies_are_400(app, data, body):
    r = app.test_client().post("/push/subscribe", data=body, content_type="application/json")
    assert r.status_code == 400
