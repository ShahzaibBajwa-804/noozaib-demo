"""
F12 (JSON / CSV cache headers) and F18 (cancelling an order returns its units to stock) tests.
"""

import re

import pytest

from app.extensions import db
from app.models.order import Order
from app.models.product import Product
from app.utils.order_stock import change_status

from .conftest import add_to_cart, checkout, login, login_admin

XHR = {"X-Requested-With": "XMLHttpRequest"}


# =============================================================== F12: cache headers
def assert_not_cacheable(resp):
    cc = resp.headers.get("Cache-Control", "")
    assert "no-store" in cc, f"{resp.mimetype} response may be cached: Cache-Control={cc!r}"


def test_cart_json_is_never_cached(app, data):
    c = app.test_client()
    add_to_cart(c, data["alpha"])
    assert_not_cacheable(c.get("/cart/mini"))
    assert_not_cacheable(c.post("/cart/add", data={"product_id": data["alpha"], "quantity": 1}, headers=XHR))


def test_checkout_discount_json_is_never_cached(app, data):
    c = app.test_client()
    add_to_cart(c, data["alpha"])
    r = c.get("/checkout/discount-preview")
    assert r.mimetype == "application/json"
    assert_not_cacheable(r)


def test_search_suggestions_and_wishlist_json_are_never_cached(app, data):
    c = login(app.test_client(), "alice")
    assert_not_cacheable(c.get("/search-suggestions?q=alp"))
    assert_not_cacheable(c.get("/search-suggestions"))
    r = c.post("/account/wishlist/add", data={"product_id": data["alpha"]}, headers=XHR)
    assert r.mimetype == "application/json"
    assert_not_cacheable(r)


def test_json_errors_are_never_cached(app, data):
    c = app.test_client()
    r = c.post("/cart/add", data={"product_id": "abc", "quantity": 1}, headers=XHR)
    assert r.mimetype == "application/json" and r.status_code == 400
    assert_not_cacheable(r)


def test_push_json_is_never_cached(app, data):
    r = app.test_client().post("/push/subscribe", data="{}", content_type="application/json")
    assert r.mimetype == "application/json"
    assert_not_cacheable(r)


def test_admin_customer_csv_export_is_never_cached(app, data):
    a = login_admin(app.test_client())
    r = a.get("/admin/orders/export.csv")
    assert r.mimetype == "text/csv" and r.status_code == 200
    assert_not_cacheable(r)


def test_healthz_keeps_its_own_policy(app):
    assert app.test_client().get("/healthz").headers["Cache-Control"] == "no-store"


def test_html_policy_unchanged(app, data):
    cc = app.test_client().get("/").headers["Cache-Control"]
    assert cc == "no-cache, no-store, must-revalidate"


def test_public_and_static_responses_are_left_alone(app, data):
    c = app.test_client()
    assert "no-store" not in c.get("/static/css/style.css").headers.get("Cache-Control", "")
    assert "no-store" not in c.get("/sitemap.xml").headers.get("Cache-Control", "")
    assert "no-store" not in c.get("/robots.txt").headers.get("Cache-Control", "")
    assert c.get("/sw.js").headers["Cache-Control"] == "no-cache"


# =============================================================== F18: stock on cancel
def stock(app, pid):
    with app.app_context():
        return db.session.get(Product, pid).stock


def order_state(app, oid):
    with app.app_context():
        o = db.session.get(Order, oid)
        return o.status, o.stock_restored, float(o.total_amount), o.items.count()


def place(app, data, lines, phone="03001112233"):
    """Place a real guest order through checkout (which deducts stock). lines = [(key, qty)]."""
    c = app.test_client()
    for key, qty in lines:
        add_to_cart(c, data[key], qty)
    r = checkout(c, phone=phone, whatsapp_number=phone)
    assert r.status_code == 302, "checkout failed"
    with app.app_context():
        return Order.query.order_by(Order.id.desc()).first().id


def admin_status(app, admin, oid, status):
    return admin.post(f"/admin/orders/{oid}/status", data={"status": status})


@pytest.fixture
def admin(app, data):
    return login_admin(app.test_client())


def test_cancelling_a_pending_order_restores_stock(app, data, admin):
    oid = place(app, data, [("alpha", 3)])
    assert stock(app, data["alpha"]) == 7
    admin_status(app, admin, oid, "cancelled")
    assert stock(app, data["alpha"]) == 10
    assert order_state(app, oid)[:2] == ("cancelled", True)


@pytest.mark.parametrize("start", ["confirmed", "processing"])
def test_cancelling_confirmed_or_processing_orders_restores_stock(app, data, admin, start):
    oid = place(app, data, [("bravo", 2)])
    admin_status(app, admin, oid, start)
    assert stock(app, data["bravo"]) == 8
    admin_status(app, admin, oid, "cancelled")
    assert stock(app, data["bravo"]) == 10


def test_cancelling_twice_restores_only_once(app, data, admin):
    oid = place(app, data, [("alpha", 3)])
    admin_status(app, admin, oid, "cancelled")
    admin_status(app, admin, oid, "cancelled")
    admin_status(app, admin, oid, "cancelled")
    assert stock(app, data["alpha"]) == 10


def test_cancel_reopen_cancel_never_inflates_stock(app, data, admin):
    oid = place(app, data, [("alpha", 3)])
    admin_status(app, admin, oid, "cancelled")           # 10
    admin_status(app, admin, oid, "pending")              # re-claimed -> 7
    assert stock(app, data["alpha"]) == 7
    admin_status(app, admin, oid, "cancelled")            # 10 again, not 13
    assert stock(app, data["alpha"]) == 10
    assert order_state(app, oid)[:2] == ("cancelled", True)


def test_reopening_is_refused_when_the_stock_was_sold_meanwhile(app, data, admin):
    oid = place(app, data, [("charlie", 3)])              # charlie stock 3 -> 0
    admin_status(app, admin, oid, "cancelled")            # 3
    place(app, data, [("charlie", 3)], phone="03009998877")   # someone else buys all 3
    assert stock(app, data["charlie"]) == 0
    r = admin_status(app, admin, oid, "pending")
    assert order_state(app, oid)[:2] == ("cancelled", True), "refused: still cancelled"
    assert stock(app, data["charlie"]) == 0
    assert r.status_code == 302


def test_deleting_an_order_does_not_restore_stock(app, data, admin):
    oid = place(app, data, [("alpha", 3)])
    assert admin.post(f"/admin/orders/{oid}/delete").status_code == 302
    assert stock(app, data["alpha"]) == 7
    with app.app_context():
        assert db.session.get(Order, oid) is None


def test_deleting_a_cancelled_order_does_not_restore_a_second_time(app, data, admin):
    oid = place(app, data, [("alpha", 3)])
    admin_status(app, admin, oid, "cancelled")
    admin.post(f"/admin/orders/{oid}/delete")
    assert stock(app, data["alpha"]) == 10


@pytest.mark.parametrize("final", ["shipped", "delivered"])
def test_cancelling_a_shipped_or_delivered_order_does_not_restore(app, data, admin, final):
    oid = place(app, data, [("alpha", 3)])
    admin_status(app, admin, oid, final)
    admin_status(app, admin, oid, "cancelled")
    assert stock(app, data["alpha"]) == 7, "goods already left the shop"
    assert order_state(app, oid)[:2] == ("cancelled", False)
    admin_status(app, admin, oid, "pending")              # reopening must not take stock again
    assert stock(app, data["alpha"]) == 7


def test_non_cancel_transitions_never_touch_stock(app, data, admin):
    oid = place(app, data, [("alpha", 2)])
    for s in ["confirmed", "processing", "shipped", "delivered", "pending"]:
        admin_status(app, admin, oid, s)
        assert stock(app, data["alpha"]) == 8


def test_multiple_products_and_quantities_restore_correctly(app, data, admin):
    oid = place(app, data, [("alpha", 3), ("bravo", 2), ("charlie", 1)])
    assert (stock(app, data["alpha"]), stock(app, data["bravo"]), stock(app, data["charlie"])) == (7, 8, 2)
    admin_status(app, admin, oid, "cancelled")
    assert (stock(app, data["alpha"]), stock(app, data["bravo"]), stock(app, data["charlie"])) == (10, 10, 3)


def test_missing_deleted_product_is_skipped_safely(app, data, admin):
    oid = place(app, data, [("alpha", 3), ("bravo", 2)])
    admin.post(f"/admin/products/{data['bravo']}/delete")
    with app.app_context():
        assert db.session.get(Product, data["bravo"]) is None
    r = admin_status(app, admin, oid, "cancelled")
    assert r.status_code == 302
    assert stock(app, data["alpha"]) == 10
    assert order_state(app, oid)[:2] == ("cancelled", True)


def test_cancel_preserves_totals_items_and_history(app, data, admin):
    oid = place(app, data, [("alpha", 1), ("bravo", 1)])
    before = order_state(app, oid)
    admin_status(app, admin, oid, "cancelled")
    after = order_state(app, oid)
    assert after[2:] == before[2:], "total and item rows unchanged"
    with app.app_context():
        o = db.session.get(Order, oid)
        assert [(i.product_name, i.quantity) for i in o.items] == [("Alpha", 1), ("Bravo", 1)]


def test_failure_midway_leaves_no_partial_restore(app, data, admin, monkeypatch):
    oid = place(app, data, [("alpha", 3), ("bravo", 2)])
    with app.app_context():
        order = db.session.get(Order, oid)
        real_execute = db.session.execute
        calls = {"products": 0}

        def flaky(stmt, *a, **k):
            if "products" in str(stmt):
                calls["products"] += 1
                if calls["products"] == 2:               # second product update blows up
                    raise RuntimeError("boom")
            return real_execute(stmt, *a, **k)

        monkeypatch.setattr(db.session, "execute", flaky)
        with pytest.raises(RuntimeError):
            change_status(order, "cancelled")
        monkeypatch.undo()
        db.session.rollback()
    assert (stock(app, data["alpha"]), stock(app, data["bravo"])) == (7, 8), "nothing restored"
    assert order_state(app, oid)[:2] == ("pending", False), "status unchanged"
    admin_status(app, admin, oid, "cancelled")           # and a clean retry works exactly once
    assert (stock(app, data["alpha"]), stock(app, data["bravo"])) == (10, 10)


def test_refused_reopen_is_rolled_back_completely(app, data, admin):
    oid = place(app, data, [("alpha", 3), ("charlie", 3)])   # alpha 7, charlie 0
    admin_status(app, admin, oid, "cancelled")                # 10 / 3
    place(app, data, [("charlie", 3)], phone="03007776655")   # charlie -> 0
    admin_status(app, admin, oid, "pending")                  # alpha claim ok, charlie fails -> all rolled back
    assert stock(app, data["alpha"]) == 10, "alpha claim must have been rolled back with the failed reopen"
    assert order_state(app, oid)[:2] == ("cancelled", True)


def test_invalid_status_is_still_rejected(app, data, admin):
    oid = place(app, data, [("alpha", 1)])
    admin_status(app, admin, oid, "exploded")
    assert order_state(app, oid)[0] == "pending"


def test_migration_adds_a_reversible_column():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "migrations/versions/a8d5e3c1b6f2_orders_stock_restored.py").read_text(encoding="utf-8")
    assert "down_revision = 'f7c3d2a91b04'" in src
    assert "add_column" in src and "drop_column" in src and re.search(r"server_default=sa\.false\(\)", src)
