from flask import Blueprint, abort, render_template, session
from flask_login import current_user

from app.models.order import Order

orders_bp = Blueprint("orders", __name__, url_prefix="/order")


def _can_view_order(order: Order) -> bool:
    """
    An order is visible to: the admin, the logged-in customer who owns it,
    or the guest browser session that just placed it (tracked in
    session['guest_order_ids'] at checkout — see checkout.py). Without
    this check, a guest order's sequential id alone would let anyone view
    another customer's name, phone, address and order contents.
    """
    if current_user.is_authenticated:
        if current_user.is_admin:
            return True
        if order.user_id == current_user.id:
            return True
    if order.user_id is None and order.id in session.get("guest_order_ids", []):
        return True
    return False


@orders_bp.route("/success/<int:order_id>")
def order_success(order_id):
    order = Order.query.get_or_404(order_id)
    if not _can_view_order(order):
        abort(404)      # same answer as a non-existent order: ids cannot be probed
    return render_template(
        "order_success.html",
        order=order,
        page_title="Order Confirmed | NOOZAIB FRAGRANCES",
        meta_description="Your NOOZAIB FRAGRANCES order has been placed successfully.",
    )


@orders_bp.route("/<int:order_id>/invoice")
def invoice(order_id):
    order = Order.query.get_or_404(order_id)
    if not _can_view_order(order):
        abort(404)
    return render_template(
        "invoice.html",
        order=order,
        page_title=f"Invoice #{order.id} | NOOZAIB FRAGRANCES",
    )
