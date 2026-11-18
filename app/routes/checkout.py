import re

from flask import Blueprint, flash, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user
from sqlalchemy import or_, update

from app.extensions import db, limiter
from app.models.coupon import Coupon
from app.models.order import Order, OrderItem
from app.models.product import Product
from app.utils import cart as cart_utils
from app.utils import coupon as coupon_utils
from app.utils import delivery as delivery_utils
from app.utils import promotions as promo_utils
from app.utils.i18n import t
from app.utils import validation as V
from app.utils.validation import is_finite_number

checkout_bp = Blueprint("checkout", __name__, url_prefix="/checkout")

REQUIRED_FIELDS = ["customer_name", "phone", "whatsapp_number", "address", "city"]

FIELD_LABELS = {
    "customer_name": "Full Name",
    "phone": "Phone / SIM Number",
    "whatsapp_number": "WhatsApp Number",
    "address": "Delivery Address",
    "city": "City",
}


def _resolve_discount(subtotal, phone, user, cart_product_ids=None):
    """
    Returns a dict describing whichever discount (if any) currently
    applies: an entered coupon takes priority; otherwise a genuinely
    first-time customer gets the automatic welcome offer. Never both at
    once, and never trusted from anything the client sent — the coupon is
    re-validated against the live Coupon row every time, and welcome
    eligibility is recomputed from real Order history every time.
    """
    coupon, discount, coupon_error = coupon_utils.get_active_coupon_and_discount(subtotal, cart_product_ids)
    if coupon:
        return {"kind": "coupon", "coupon": coupon, "discount": discount, "message": None, "error": None, "coupon_error": None}

    if promo_utils.is_first_order_eligible(user, phone):
        discount = promo_utils.calculate_welcome_discount(subtotal)
        return {
            "kind": "welcome",
            "coupon": None,
            "discount": discount,
            "message": promo_utils.WELCOME_OFFER_MESSAGE,
            "error": None,
            "coupon_error": coupon_error,
        }

    return {"kind": "none", "coupon": None, "discount": 0.0, "message": None, "error": coupon_error, "coupon_error": coupon_error}

# Keep these aligned with the Order model's column sizes so a too-long
# value fails validation here rather than raising a DB error later.
MAX_LENGTHS = {
    "customer_name": 150,
    "email": 150,
    "phone": 30,
    "whatsapp_number": 30,
    "address": 255,
    "city": 100,
    "postal_code": 20,
}


def _validate_checkout_form(form) -> list:
    errors = []

    for field in REQUIRED_FIELDS:
        if not form.get(field, "").strip():
            label = t(FIELD_LABELS.get(field, field.replace('_', ' ').title()))
            errors.append(t("{field} is required.").format(field=label))

    for field, max_len in MAX_LENGTHS.items():
        value = form.get(field, "")
        if len(value) > max_len:
            label = t(FIELD_LABELS.get(field, field.replace('_', ' ').title()))
            errors.append(t("{field} is too long.").format(field=label))

    name = form.get("customer_name", "").strip()
    if name and not re.match(r"^[A-Za-z\u0600-\u06FF\s.'-]{2,}$", name):
        errors.append(t("Please enter a valid full name."))

    phone = form.get("phone", "").strip()
    digits = re.sub(r"\D", "", phone)
    if phone and (len(digits) < 7 or len(digits) > 15):
        errors.append(t("Please enter a valid phone number."))

    # WhatsApp is required (independently of phone) because the business
    # confirms every order over WhatsApp — the same number as `phone` is
    # explicitly allowed, so there is no cross-field "must differ" check.
    whatsapp = form.get("whatsapp_number", "").strip()
    whatsapp_digits = re.sub(r"\D", "", whatsapp)
    if whatsapp and (len(whatsapp_digits) < 7 or len(whatsapp_digits) > 15):
        errors.append(t("Please enter a valid WhatsApp number."))

    email = form.get("email", "").strip()
    if email and not V.normalize_email(email):
        errors.append(t("Please enter a valid email address."))

    return errors


def _render_checkout(items, subtotal, form, extra_errors=None):
    for error in extra_errors or []:
        flash(error, "error")

    cart_product_ids = [item["product"].id for item in items]
    resolved = _resolve_discount(subtotal, form.get("phone", ""), current_user, cart_product_ids)
    if resolved["error"]:
        flash(resolved["error"], "info")
    elif resolved["coupon_error"] and coupon_utils.get_coupon_code():
        # The applied coupon is no longer usable and another offer would apply: say so and drop
        # the coupon instead of quietly showing a different discount.
        flash(resolved["coupon_error"], "info")
        coupon_utils.clear_coupon()

    # The free-delivery threshold is always evaluated against the RAW
    # merchandise subtotal — never the post-discount amount — so the
    # automatic first-order 10% discount can never strip away free
    # delivery a customer already qualified for.
    delivery_fee = delivery_utils.calculate_delivery_fee(subtotal)
    total = max(0, subtotal - resolved["discount"]) + delivery_fee

    return render_template(
        "checkout.html",
        items=items,
        subtotal=subtotal,
        discount=resolved["discount"],
        discount_kind=resolved["kind"],
        coupon=resolved["coupon"],
        welcome_message=resolved["message"],
        delivery_fee=delivery_fee,
        free_delivery_threshold=delivery_utils.FREE_DELIVERY_THRESHOLD,
        total=total,
        form=form,
        page_title="Checkout | NOOZAIB FRAGRANCES",
        meta_description="Complete your NOOZAIB FRAGRANCES order with Cash on Delivery.",
    )


@checkout_bp.route("/", methods=["GET", "POST"])
@limiter.limit("15 per minute", methods=["POST"])
def checkout():
    items, adjustments = cart_utils.get_cart_items_validated()
    for note in adjustments:
        flash(note, "info")

    if not items:
        flash(t("Your cart is empty."), "info")
        return redirect(url_for("products.shop"))

    subtotal = sum(item["subtotal"] for item in items)

    if request.method == "POST":
        form = request.form
        errors = _validate_checkout_form(form)

        # Re-validate stock at the moment of submission — never trust
        # anything the browser sent about price or availability.
        for item in items:
            product = Product.query.get(item["product"].id)
            if not product or not product.is_active:
                errors.append(t("{name} is no longer available.").format(name=item['product'].name))
            elif product.stock < item["quantity"]:
                errors.append(t("Only {stock} unit(s) of {name} are in stock.").format(stock=product.stock, name=product.name))

        phone = form.get("phone", "").strip()
        cart_product_ids = [item["product"].id for item in items]
        applied_code = coupon_utils.get_coupon_code()
        resolved = _resolve_discount(subtotal, phone, current_user, cart_product_ids)
        # The page promised the welcome offer (the preview no longer looks at the phone number), but
        # THIS phone number / account has ordered before. Do not quietly charge more than the customer
        # saw: say so once, show the real total, and let them confirm by placing the order again.
        phone_digits = promo_utils.normalize_phone(phone)
        if (form.get("welcome_shown") == "1" and resolved["kind"] == "none" and not applied_code
                and session.get("welcome_ack") != phone_digits):
            session["welcome_ack"] = phone_digits
            errors.append(t(
                "The welcome offer was already used for this phone number or account. "
                "Your total has been updated; please review it and place the order again."
            ))
        if applied_code and resolved["kind"] != "coupon":
            # DETERMINISTIC PRICING: the customer saw this coupon applied. If it stopped being valid
            # (used up, expired, deactivated, removed) the order is NOT placed with a different
            # discount: the coupon is dropped, the page shows the new total, and the customer
            # confirms by placing the order again.
            coupon_utils.clear_coupon()
            errors.append(resolved["coupon_error"] or t("Your coupon is no longer available."))
            errors.append(t("Your total has been updated; please review it and place the order again."))

        # Defence in depth: every amount that reaches an order must be a finite number.
        if not all(is_finite_number(x) for x in (subtotal, resolved["discount"])):
            errors.append(t("Something is wrong with the prices in your cart. Please review it and try again."))

        if errors:
            return _render_checkout(items, subtotal, form, errors)

        if resolved["kind"] == "welcome":
            # Claim the one-time offer atomically: wait for any in-flight
            # checkout of the same phone/account, then re-check eligibility
            # against the orders that have really been committed.
            promo_utils.acquire_first_order_locks(current_user, phone)
            if not promo_utils.is_first_order_eligible(current_user, phone):
                db.session.rollback()  # releases the lock
                return _render_checkout(items, subtotal, form, [t(
                    "The welcome offer was already used for this phone number or account. "
                    "Your total has been updated; please review it and place the order again."
                )])

        coupon = resolved["coupon"]
        discount = resolved["discount"]
        order_coupon_label = coupon.code if coupon else (
            promo_utils.WELCOME_OFFER_LABEL if resolved["kind"] == "welcome" else None
        )
        # Recomputed from the server-side `subtotal` at the moment of
        # order creation — never from any delivery value the client sent.
        delivery_fee = delivery_utils.calculate_delivery_fee(subtotal)

        order = Order(
            user_id=current_user.id if current_user.is_authenticated and not current_user.is_admin else None,
            customer_name=form.get("customer_name").strip(),
            email=form.get("email", "").strip() or None,
            phone=phone,
            phone_digits=promo_utils.normalize_phone(phone) or None,
            whatsapp_number=form.get("whatsapp_number", "").strip(),
            address=form.get("address").strip(),
            city=form.get("city").strip(),
            postal_code=form.get("postal_code", "").strip() or None,
            notes=form.get("notes", "").strip()[:1000] or None,
            payment_method="Cash on Delivery",
            status="pending",
            discount_amount=discount,
            delivery_fee=delivery_fee,
            coupon_code=order_coupon_label,
        )
        db.session.add(order)
        db.session.flush()  # assigns order.id before we attach items

        # Prices/subtotals here come from the server-side `items` computed
        # above (from the DB), never from client-submitted form values.
        #
        # Stock and coupon usage are claimed with single atomic UPDATE
        # statements whose WHERE clause carries the limit
        # (`stock >= qty`, `used_count < max_uses`). The database applies
        # them one at a time, so concurrent checkouts can never oversell a
        # product or exceed a coupon's usage limit - unlike the earlier
        # read-modify-write, where two requests read the same value and
        # both wrote back. Products are claimed in id order to avoid
        # deadlocks between orders containing the same products.
        failure = None
        for item in sorted(items, key=lambda i: i["product"].id):
            qty = item["quantity"]
            claimed = db.session.execute(
                update(Product)
                .where(Product.id == item["product"].id, Product.is_active.is_(True), Product.stock >= qty)
                .values(stock=Product.stock - qty)
            ).rowcount
            if claimed != 1:
                failure = t("{name} just sold out or has too few units left. Please review your cart.").format(name=item["product"].name)
                break

        if failure is None and coupon:
            claimed = db.session.execute(
                update(Coupon)
                .where(Coupon.id == coupon.id, Coupon.is_active.is_(True),
                       or_(Coupon.max_uses.is_(None), Coupon.used_count < Coupon.max_uses))
                .values(used_count=Coupon.used_count + 1)
            ).rowcount
            if claimed != 1:
                failure = t("This coupon has reached its usage limit.")

        if failure is not None:
            db.session.rollback()  # releases every claim above together with the order
            return _render_checkout(items, subtotal, form, [failure])

        for item in items:
            product = Product.query.get(item["product"].id)
            db.session.add(OrderItem(
                order_id=order.id,
                product_id=product.id,
                product_name=product.name,
                quantity=item["quantity"],
                unit_price=product.price,
                subtotal=item["subtotal"],
            ))

        order.recalculate_total()
        db.session.commit()

        # Lets this browser session view its own guest order's success page
        # and invoice without an account — see orders.py, which checks this
        # list rather than letting any visitor view any order by guessing
        # its (sequential) id.
        guest_order_ids = session.get("guest_order_ids", [])
        guest_order_ids.append(order.id)
        session["guest_order_ids"] = guest_order_ids

        cart_utils.clear_cart()
        coupon_utils.clear_coupon()
        return redirect(url_for("orders.order_success", order_id=order.id))

    prefill = {}
    if current_user.is_authenticated and not current_user.is_admin:
        prefill = {
            "customer_name": current_user.username,
            "phone": current_user.phone or "",
            "whatsapp_number": current_user.whatsapp_number or "",
            "email": current_user.display_email or "",
        }
    return _render_checkout(items, subtotal, prefill)


@checkout_bp.route("/discount-preview")
@limiter.limit("60 per minute")
def discount_preview():
    """
    Read-only endpoint the checkout page polls (debounced) as the phone
    field changes, so the on-screen discount reflects real eligibility
    (e.g. "this phone already ordered") before the customer submits,
    instead of only being corrected after Place Order. Never mutates
    anything — safe as a GET, no CSRF needed.
    """
    items, _ = cart_utils.get_cart_items_validated()
    if not items:
        return jsonify({"kind": "none", "discount": 0, "subtotal": 0, "total": 0, "delivery_fee": 0, "message": None})

    subtotal = sum(item["subtotal"] for item in items)
    # PRIVACY: this GET used to take ?phone= and answer "welcome offer" / "not eligible",
    # which let anyone test whether a phone number had ordered before. It no longer looks at any
    # phone number (only at the signed-in account); the number is checked when the order is placed.
    cart_product_ids = [item["product"].id for item in items]
    resolved = _resolve_discount(subtotal, "", current_user, cart_product_ids)
    delivery_fee = delivery_utils.calculate_delivery_fee(subtotal)
    total = max(0, subtotal - resolved["discount"]) + delivery_fee

    return jsonify({
        "kind": resolved["kind"],
        "discount": resolved["discount"],
        "subtotal": subtotal,
        "total": total,
        "delivery_fee": delivery_fee,
        "message": resolved["message"],
    })


@checkout_bp.route("/apply-coupon", methods=["POST"])
def apply_coupon():
    code = request.form.get("coupon_code", "").strip()
    if not code:
        flash(t("Please enter a coupon code."), "error")
        return redirect(url_for("checkout.checkout"))

    coupon_utils.set_coupon_code(code)

    items, _ = cart_utils.get_cart_items_validated()
    subtotal = sum(item["subtotal"] for item in items)
    cart_product_ids = [item["product"].id for item in items]
    coupon, discount, error = coupon_utils.get_active_coupon_and_discount(subtotal, cart_product_ids)

    if error:
        flash(error, "error")
        coupon_utils.clear_coupon()
    else:
        flash(t('Coupon "{code}" applied — you saved Rs. {amount}.').format(code=coupon.code, amount=f"{discount:,.0f}"), "success")

    return redirect(url_for("checkout.checkout"))


@checkout_bp.route("/remove-coupon", methods=["POST"])
def remove_coupon():
    coupon_utils.clear_coupon()
    flash(t("Coupon removed."), "info")
    return redirect(url_for("checkout.checkout"))
