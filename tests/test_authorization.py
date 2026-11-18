import pytest

from app.extensions import db
from app.models.order import Order, OrderItem

from .conftest import add_to_cart, checkout, login, login_admin

ADMIN_GET = ["/admin/", "/admin/products", "/admin/products/new", "/admin/orders", "/admin/orders/export.csv",
             "/admin/customers", "/admin/users", "/admin/users/new", "/admin/categories", "/admin/coupons",
             "/admin/reviews", "/admin/restock-requests", "/admin/notifications"]
ADMIN_POST = ["/admin/products/1/delete", "/admin/products/1/toggle-active", "/admin/orders/1/status",
              "/admin/orders/1/delete", "/admin/coupons/1/delete", "/admin/categories/1/delete",
              "/admin/reviews/1/delete", "/admin/users/2/toggle-active", "/admin/notifications"]


@pytest.mark.parametrize("path", ADMIN_GET)
def test_admin_pages_reject_anonymous_and_customers(app, data, path):
    anon = app.test_client().get(path)
    assert anon.status_code in (302, 401, 403)
    if anon.status_code == 302:
        assert "/admin/login" in anon.headers["Location"]
    cust = login(app.test_client(), "alice")
    assert cust.get(path).status_code == 403


@pytest.mark.parametrize("path", ADMIN_POST)
def test_admin_actions_reject_anonymous_and_customers(app, data, path):
    assert app.test_client().post(path, data={}).status_code in (302, 401, 403)
    cust = login(app.test_client(), "alice")
    assert cust.post(path, data={}).status_code == 403


def test_admin_can_open_admin_pages(client, data):
    login_admin(client)
    for path in ADMIN_GET:
        assert client.get(path).status_code == 200, path


def test_customer_login_form_does_not_accept_admin_and_vice_versa(client, data):
    r = client.post("/account/login", data={"identifier": "admin", "password": "adminpass123"})
    assert r.status_code == 200  # rejected, form re-shown
    r = client.post("/admin/login", data={"username": "alice", "password": "pass12345"})
    assert r.status_code == 200


def test_deactivated_admin_is_locked_out_immediately(app, client, data):
    from app.models.user import User

    login_admin(client)
    assert client.get("/admin/").status_code == 200
    with app.app_context():
        db.session.get(User, data["admin"]).is_active = False
        db.session.commit()
    # Flask-Login treats an inactive user as unauthenticated: redirected to login (or 403).
    r = client.get("/admin/")
    assert r.status_code in (302, 403)
    if r.status_code == 302:
        assert "/admin/login" in r.headers["Location"]


def test_admin_login_is_rate_limited(app, data):
    from app.extensions import limiter

    limiter.enabled = True
    try:
        c = app.test_client()
        codes = [c.post("/admin/login", data={"username": "admin", "password": "wrong"}).status_code for _ in range(12)]
        assert 429 in codes
    finally:
        limiter.enabled = False
        limiter.reset()


def _make_order(app, user_id, name="Owner"):
    with app.app_context():
        o = Order(user_id=user_id, customer_name=name, phone="03000000000", address="Secret street 9", city="Lahore",
                  total_amount=1000, payment_method="Cash on Delivery", status="pending")
        db.session.add(o)
        db.session.flush()
        db.session.add(OrderItem(order_id=o.id, product_name="Bravo", quantity=1, unit_price=1000, subtotal=1000))
        db.session.commit()
        return o.id


def test_order_ownership_customers_cannot_read_each_others_orders(app, data):
    oid = _make_order(app, data["alice"])
    paths = [f"/account/orders/{oid}", f"/order/success/{oid}", f"/order/{oid}/invoice"]
    owner = login(app.test_client(), "alice")
    assert all(owner.get(p).status_code == 200 for p in paths)
    other = login(app.test_client(), "bob")
    assert all(other.get(p).status_code == 404 for p in paths), "someone else's order looks exactly like a missing one"
    assert b"Secret street" not in other.get(paths[0]).data
    anon = app.test_client()
    assert all(anon.get(p).status_code in (302, 404) for p in paths)
    admin = login_admin(app.test_client())
    assert admin.get(paths[1]).status_code == 200  # admin may view any order


def test_guest_can_only_view_the_order_they_just_placed(app, data):
    guest = app.test_client()
    add_to_cart(guest, data["bravo"], 1)
    r = checkout(guest)
    mine = int(r.headers["Location"].rstrip("/").split("/")[-1])
    stranger = _make_order(app, data["alice"])
    assert guest.get(f"/order/success/{mine}").status_code == 200
    assert guest.get(f"/order/{mine}/invoice").status_code == 200
    assert guest.get(f"/order/success/{stranger}").status_code == 404
    assert guest.get(f"/order/{stranger}/invoice").status_code == 404
    assert app.test_client().get(f"/order/success/{mine}").status_code == 404  # a different browser
