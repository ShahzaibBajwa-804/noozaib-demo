"""
F3 regression tests: order-export CSV cells that start with = + - @ (or a control
character) are neutralised so a spreadsheet shows them as text; normal data, including
phone numbers like "+92 300 1234567", is exported unchanged.
"""

import csv
import io
from decimal import Decimal

import pytest

from app.extensions import db
from app.models.order import Order, OrderItem
from app.utils.csv_safe import csv_safe

from .conftest import login_admin

TRIGGERS = ("=", "+", "-", "@", "\t", "\r", "\n")


# ---------------------------------------------------------------- the helper
@pytest.mark.parametrize("value", [
    '=HYPERLINK("http://evil.example","click")', "=1+1", "=cmd|' /C calc'!A0", "@SUM(1+1)", "+1+1", "-1+1", "+cmd|' /C calc'!A0",
    "-2+3", "=", "@", "+", "-", "\t=1+1", "\r=1+1", "\n=1+1", " =1+1", "  @SUM(A1)", "=A1&\"x\"", "+SUM(A1)", "-SUM(A1)", "=1;2", "+1|2", "+92 300 1234567+1",
    "=\u0000", "@‮", "-1-1+cmd",
])
def test_formula_like_cells_are_neutralised(value):
    out = csv_safe(value)
    assert out.startswith("'"), f"{value!r} -> {out!r}"
    assert out[1:] == value, "only a leading apostrophe is added; the text is otherwise untouched"


@pytest.mark.parametrize("value", [
    "Ali Khan", "House 12, Street 4, Lahore", "Lahore", "54000", "ali@example.com", "Rs. 500", "O'Brien", "12 Main St - Block B",
    "AUDIT Alpha x2; AUDIT Beta x1", "", "x=1", "a+b", "pending", "Cash on Delivery", "NOOZAIB10",
    "+92 300 1234567", "+923001234567", "0300-1234567", "(042) 111-222-333", "-15.50", "-15", "+1 (555) 123-4567",
])
def test_normal_values_are_left_alone(value):
    assert csv_safe(value) == value


@pytest.mark.parametrize("value", [0, 12, 3.5, None, Decimal("5.5")])
def test_non_strings_pass_through(value):
    assert csv_safe(value) == value


# ---------------------------------------------------------------- the real export
def make_order(app, **over):
    with app.app_context():
        o = Order(customer_name="Ali Khan", phone="+92 300 1234567", whatsapp_number="03001234567", address="House 1, Street 2",
                  city="Lahore", status="pending", payment_method="Cash on Delivery", total_amount=Decimal("1000"), subtotal_amount=Decimal("1000"),
                  discount_amount=Decimal("0"), delivery_fee=Decimal("0"))
        for k, v in over.items():
            setattr(o, k, v)
        db.session.add(o); db.session.flush()
        db.session.add(OrderItem(order_id=o.id, product_name=over.get("_item", "Alpha"), quantity=1, unit_price=Decimal("1000"), subtotal=Decimal("1000")))
        db.session.commit()
        return o.id


def export_rows(app):
    r = login_admin(app.test_client()).get("/admin/orders/export.csv")
    assert r.status_code == 200 and r.mimetype == "text/csv"
    return list(csv.reader(io.StringIO(r.get_data(as_text=True))))


def test_export_neutralises_every_customer_controlled_column(app, data):
    make_order(app, customer_name='=HYPERLINK("http://evil.example","x")', email="=cmd@evil.example", address="@SUM(1+1)", city="+1+1",
               postal_code="-2+3", coupon_code="=EVIL")
    rows = export_rows(app)
    header, body = rows[0], rows[1]
    cells = dict(zip(header, body))
    for col in ("Customer", "Email", "Address", "City", "Postal Code", "Coupon"):
        assert cells[col].startswith("'"), f"{col} not neutralised: {cells[col]!r}"
    for cell in body:
        assert not cell.startswith(TRIGGERS) or cell.startswith("+92") or cell.lstrip("-").replace(".", "").isdigit()


def test_export_neutralises_formulas_hidden_in_the_items_column(app, data):
    make_order(app, _item="=1+1")
    cells = dict(zip(*export_rows(app)[:2]))
    assert cells["Items"].startswith("'=1+1") or not cells["Items"].startswith("=")


def test_export_keeps_ordinary_data_and_phone_numbers_intact(app, data):
    make_order(app)
    cells = dict(zip(*export_rows(app)[:2]))
    assert cells["Customer"] == "Ali Khan" and cells["Address"] == "House 1, Street 2" and cells["City"] == "Lahore"
    assert cells["Phone"] == "+92 300 1234567", "a normal international phone number is not altered"
    assert cells["Total"] == "1000.00" and cells["Status"] == "pending" and cells["Payment Method"] == "Cash on Delivery"


def test_export_survives_commas_quotes_and_newlines(app, data):
    make_order(app, address='Flat 3, "Block A"\nNear mosque')
    cells = dict(zip(*export_rows(app)[:2]))
    assert cells["Address"] == 'Flat 3, "Block A"\nNear mosque'


def test_every_export_cell_in_a_mixed_batch_is_safe(app, data):
    for payload in ('=1+1', '+1+1', '-1+1', '@x', '\t=1', 'Normal Name'):
        make_order(app, address=payload + " addr" if payload == 'Normal Name' else payload)
    rows = export_rows(app)
    for row in rows[1:]:
        for cell in row:
            first = cell.lstrip(" ")[:1]
            if first in ("=", "@", "\t", "\r"):
                pytest.fail(f"unsafe cell in export: {cell!r}")
            if first in ("+", "-"):
                assert cell.startswith("+92") or cell.replace(".", "").replace("-", "").isdigit(), f"unsafe cell: {cell!r}"
