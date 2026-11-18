"""
Session-based shopping cart.

The cart is stored entirely in the Flask session as a dict of
{ "<product_id>": quantity }. No server-side cart table is needed for a
guest-checkout COD store, and nothing here depends on a logged-in user.
"""

from flask import session

from app.extensions import db
from app.models.product import Product
from app.utils.validation import is_finite_number

CART_SESSION_KEY = "cart"


def _get_raw_cart() -> dict:
    return session.get(CART_SESSION_KEY, {})


def _save_raw_cart(cart: dict) -> None:
    session[CART_SESSION_KEY] = cart
    session.modified = True


def add_to_cart(product_id: int, quantity: int = 1) -> None:
    cart = _get_raw_cart()
    key = str(product_id)
    cart[key] = cart.get(key, 0) + max(1, quantity)
    _save_raw_cart(cart)


def update_quantity(product_id: int, quantity: int) -> None:
    cart = _get_raw_cart()
    key = str(product_id)
    if quantity <= 0:
        cart.pop(key, None)
    else:
        cart[key] = quantity
    _save_raw_cart(cart)


def remove_from_cart(product_id: int) -> None:
    cart = _get_raw_cart()
    cart.pop(str(product_id), None)
    _save_raw_cart(cart)


def clear_cart() -> None:
    session.pop(CART_SESSION_KEY, None)


def get_quantity_in_cart(product_id: int) -> int:
    return _get_raw_cart().get(str(product_id), 0)


def get_cart_items() -> list[dict]:
    """Return a list of {product, quantity, subtotal} for template rendering."""
    cart = _get_raw_cart()
    if not cart:
        return []

    product_ids = [int(pid) for pid in cart.keys()]
    products = db.session.query(Product).filter(Product.id.in_(product_ids)).all()
    products_by_id = {p.id: p for p in products}

    items = []
    for pid_str, qty in cart.items():
        product = products_by_id.get(int(pid_str))
        if not product or not product.is_active or not is_finite_number(product.price):
            continue
        subtotal = float(product.price) * qty
        items.append({"product": product, "quantity": qty, "subtotal": subtotal})
    return items


def get_cart_items_validated() -> tuple[list[dict], list[str]]:
    """
    Like get_cart_items(), but also silently clamps any line whose quantity
    now exceeds current stock (e.g. an admin reduced stock, or another
    customer bought the last units, after this item was added to the
    cart). Returns (items, human_readable_adjustment_notes) — the session
    is updated in place so the correction sticks.
    """
    cart = _get_raw_cart()
    if not cart:
        return [], []

    product_ids = [int(pid) for pid in cart.keys()]
    products = db.session.query(Product).filter(Product.id.in_(product_ids)).all()
    products_by_id = {p.id: p for p in products}

    items = []
    notes = []
    changed = False
    new_cart = {}

    for pid_str, qty in cart.items():
        product = products_by_id.get(int(pid_str))
        if not product or not product.is_active or not is_finite_number(product.price):
            changed = True
            continue

        if product.stock <= 0:
            notes.append(f"{product.name} is now out of stock and was removed from your cart.")
            changed = True
            continue

        effective_qty = qty
        if qty > product.stock:
            effective_qty = product.stock
            notes.append(f"Only {product.stock} unit(s) of {product.name} are available — quantity adjusted.")
            changed = True

        new_cart[pid_str] = effective_qty
        subtotal = float(product.price) * effective_qty
        items.append({"product": product, "quantity": effective_qty, "subtotal": subtotal})

    if changed:
        _save_raw_cart(new_cart)

    return items, notes


def get_cart_count() -> int:
    return sum(_get_raw_cart().values())


def get_cart_total() -> float:
    return sum(item["subtotal"] for item in get_cart_items())
