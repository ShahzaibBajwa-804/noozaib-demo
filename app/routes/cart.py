from flask import Blueprint, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user

from app.models.product import Product
from app.utils import cart as cart_utils
from app.utils import delivery as delivery_utils
from app.utils import promotions as promo_utils
from app.utils.ajax import wants_json_response
from app.utils.i18n import t
from app.utils.validation import is_finite_number

cart_bp = Blueprint("cart", __name__, url_prefix="/cart")


def _serialize_cart() -> dict:
    """
    JSON-friendly snapshot of the current cart, shared by the mini-cart
    drawer and the AJAX add/update/remove responses. Prices are always
    recomputed here from the live Product records via
    get_cart_items_validated() — never trusted from the client.
    """
    items, adjustments = cart_utils.get_cart_items_validated()
    currency = current_app.config["CURRENCY_SYMBOL"]

    serialized_items = []
    for item in items:
        product = item["product"]
        serialized_items.append(
            {
                "product_id": product.id,
                "name": product.name,
                "slug": product.slug,
                "size": product.size,
                "image_url": (
                    url_for("static", filename="images/" + product.display_image) if product.display_image else None
                ),
                "quantity": item["quantity"],
                "unit_price_display": f"{currency} {float(product.price):,.0f}",
                "subtotal_display": f"{currency} {item['subtotal']:,.0f}",
            }
        )

    subtotal = sum(item["subtotal"] for item in items)
    delivery_fee = delivery_utils.calculate_delivery_fee(subtotal) if serialized_items else 0.0
    free_delivery_unlocked = delivery_fee == 0 and bool(serialized_items)
    remaining = delivery_utils.amount_to_unlock_free_delivery(subtotal)
    total = subtotal + delivery_fee

    return {
        "items": serialized_items,
        "cart_count": cart_utils.get_cart_count(),
        "subtotal_display": f"{currency} {subtotal:,.0f}",
        "total_display": f"{currency} {total:,.0f}",
        "delivery_fee": delivery_fee,
        "delivery_display": t("FREE") if free_delivery_unlocked else f"{currency} {delivery_fee:,.0f}",
        "free_delivery_unlocked": free_delivery_unlocked,
        "free_delivery_remaining_display": f"{currency} {remaining:,.0f}",
        "is_empty": len(serialized_items) == 0,
        "adjustments": adjustments,
    }


@cart_bp.route("/")
def view_cart():
    items, adjustments = cart_utils.get_cart_items_validated()
    for note in adjustments:
        flash(note, "info")

    subtotal = sum(item["subtotal"] for item in items)
    delivery_fee = delivery_utils.calculate_delivery_fee(subtotal) if items else 0.0
    free_delivery_unlocked = bool(items) and delivery_fee == 0
    free_delivery_remaining = delivery_utils.amount_to_unlock_free_delivery(subtotal)
    total = subtotal + delivery_fee
    # No phone known yet at this stage (guests haven't reached checkout),
    # so this only ever confirms eligibility for logged-in customers with
    # order history; guests see the same optimistic teaser either way —
    # the real, final eligibility check happens server-side at checkout.
    welcome_eligible = bool(items) and promo_utils.is_first_order_eligible(current_user, "")
    return render_template(
        "cart.html",
        items=items,
        subtotal=subtotal,
        delivery_fee=delivery_fee,
        free_delivery_unlocked=free_delivery_unlocked,
        free_delivery_remaining=free_delivery_remaining,
        free_delivery_threshold=delivery_utils.FREE_DELIVERY_THRESHOLD,
        total=total,
        welcome_eligible=welcome_eligible,
        page_title="Your Cart | NOOZAIB FRAGRANCES",
        meta_description="Review the items in your NOOZAIB FRAGRANCES shopping cart.",
    )


@cart_bp.route("/mini")
def mini_cart():
    """JSON snapshot of the cart, used to populate the drawer when it's
    opened without an add-to-cart action having just happened (e.g. clicking
    the navbar cart icon)."""
    return jsonify(_serialize_cart())


@cart_bp.route("/add", methods=["POST"])
def add_to_cart():
    product_id = request.form.get("product_id", type=int)
    quantity = request.form.get("quantity", default=1, type=int) or 1
    buy_now = request.form.get("buy_now") == "1"
    wants_json = wants_json_response()

    def fail(message):
        if wants_json:
            return jsonify({"success": False, "message": message}), 400
        flash(message, "error")
        return redirect(request.referrer or url_for("products.shop"))

    if not product_id or quantity < 1:
        return fail(t("Invalid product or quantity."))

    product = Product.query.get_or_404(product_id)
    if not product.is_active or not product.in_stock or not is_finite_number(product.price):
        return fail(t("{name} is currently out of stock.").format(name=product.name))

    already_in_cart = cart_utils.get_quantity_in_cart(product_id)
    available = max(0, product.stock - already_in_cart)

    if available <= 0:
        return fail(t("You already have the maximum available stock of {name} in your cart.").format(name=product.name))

    added_quantity = min(quantity, available)
    cart_utils.add_to_cart(product_id, added_quantity)

    adjusted_note = None
    if added_quantity < quantity:
        adjusted_note = t("Only {stock} unit(s) of {name} are in stock — adjusted your quantity.").format(
            stock=product.stock, name=product.name
        )

    if buy_now:
        if wants_json:
            return jsonify({"success": True, "redirect": url_for("checkout.checkout")})
        return redirect(url_for("checkout.checkout"))

    if wants_json:
        payload = _serialize_cart()
        payload["success"] = True
        payload["message"] = adjusted_note or t("{name} added to your bag.").format(name=product.name)
        return jsonify(payload)

    if adjusted_note:
        flash(adjusted_note, "info")
    flash(t("{name} added to cart.").format(name=product.name), "success")
    return redirect(request.referrer or url_for("cart.view_cart"))


@cart_bp.route("/update", methods=["POST"])
def update_cart():
    product_id = request.form.get("product_id", type=int)
    quantity = request.form.get("quantity", type=int)
    wants_json = wants_json_response()

    if product_id is None or quantity is None:
        if wants_json:
            return jsonify({"success": False, "message": t("Invalid request.")}), 400
        return redirect(url_for("cart.view_cart"))

    note = None
    if quantity <= 0:
        cart_utils.remove_from_cart(product_id)
        note = t("Item removed from cart.")
    else:
        product = Product.query.get(product_id)
        if product:
            clamped = min(quantity, product.stock) if product.stock >= 0 else quantity
            if clamped < quantity:
                note = t("Only {stock} unit(s) of {name} are available.").format(stock=product.stock, name=product.name)
            cart_utils.update_quantity(product_id, max(1, clamped))
        else:
            cart_utils.remove_from_cart(product_id)

    if wants_json:
        payload = _serialize_cart()
        payload["success"] = True
        if note:
            payload["message"] = note
        return jsonify(payload)

    if note:
        flash(note, "info")
    return redirect(url_for("cart.view_cart"))


@cart_bp.route("/remove", methods=["POST"])
def remove_from_cart():
    product_id = request.form.get("product_id", type=int)
    wants_json = wants_json_response()

    if product_id is not None:
        cart_utils.remove_from_cart(product_id)

    if wants_json:
        payload = _serialize_cart()
        payload["success"] = True
        return jsonify(payload)

    flash(t("Item removed from cart."), "info")
    return redirect(url_for("cart.view_cart"))
