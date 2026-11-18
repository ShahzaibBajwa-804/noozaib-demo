import csv
import io
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required, login_user, logout_user
from werkzeug.utils import secure_filename

from app.extensions import db, limiter
from app.models.category import Category
from app.models.coupon import Coupon, DISCOUNT_TYPES
from app.models.order import ORDER_STATUSES, Order
from app.models.product import PRODUCT_GENDERS, WOMENS_DISALLOWED_CATEGORY_SLUGS, Product
from app.models.product_image import ProductImage
from app.models.review import Review
from app.models.stock_notification import StockNotification
from app.models.user import User
from app.utils import validation as V
from app.utils.logsafe import fingerprint
from app.utils.ratelimit import identifier_key
from app.utils.auth_sessions import revoke_current_session
from app.utils.csv_safe import csv_safe
from app.utils.order_stock import change_status
from app.utils.ajax import safe_redirect_target

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")

ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}
MAX_IMAGE_BYTES = 2 * 1024 * 1024  # 2 MB
LOW_STOCK_THRESHOLD = 5


def admin_required(view_func):
    """Extra guard beyond @login_required: the account must be flagged
    is_admin and currently active. Checked on every request (not just at
    login) so deactivating an admin takes effect immediately even if that
    admin already has a live session."""

    @wraps(view_func)
    @login_required
    def wrapped(*args, **kwargs):
        if not current_user.is_admin or not current_user.is_active:
            abort(403)
        return view_func(*args, **kwargs)

    return wrapped


def _allowed_image(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_IMAGE_EXTENSIONS


def _save_product_image(file_storage):
    """
    Validate and persist an uploaded product image.

    Returns the stored relative path (e.g. "products/<uuid>.jpg") on
    success, or None if no valid file was supplied. Raises ValueError with
    a user-facing message if validation fails.
    """
    if not file_storage or not file_storage.filename:
        return None

    filename = secure_filename(file_storage.filename)
    if not _allowed_image(filename):
        raise ValueError("Image must be a PNG, JPG, JPEG, or WEBP file.")

    file_storage.stream.seek(0, os.SEEK_END)
    size = file_storage.stream.tell()
    file_storage.stream.seek(0)
    if size > MAX_IMAGE_BYTES:
        raise ValueError("Image must be smaller than 2 MB.")
    if size == 0:
        raise ValueError("The uploaded image is empty.")

    ext = filename.rsplit(".", 1)[1].lower()
    stored_name = f"{uuid.uuid4().hex}.{ext}"

    images_dir = os.path.join(current_app.root_path, "static", "images", "products")
    os.makedirs(images_dir, exist_ok=True)
    file_storage.save(os.path.join(images_dir, stored_name))

    return f"products/{stored_name}"


def _slugify(name: str) -> str:
    slug = name.lower().strip()
    for ch in [" ", "&", "'", "/", "."]:
        slug = slug.replace(ch, "-" if ch == " " else "")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug.strip("-")


def _unique_slug(name: str, exclude_id=None) -> str:
    base = _slugify(name) or "product"
    slug = base
    counter = 2
    query = Product.query.filter_by(slug=slug)
    if exclude_id:
        query = query.filter(Product.id != exclude_id)
    while query.first() is not None:
        slug = f"{base}-{counter}"
        counter += 1
        query = Product.query.filter_by(slug=slug)
        if exclude_id:
            query = query.filter(Product.id != exclude_id)
    return slug


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

@admin_bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
@limiter.limit("20 per 15 minutes", methods=["POST"], key_func=identifier_key("username"))
def login():
    if current_user.is_authenticated and current_user.is_admin:
        return redirect(url_for("admin.dashboard"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        user = User.query.filter_by(username=username, is_admin=True).first()

        if user and not user.is_active:
            current_app.logger.warning("Admin login blocked (deactivated account, fingerprint %s)", fingerprint(username))
            flash("This admin account has been deactivated.", "error")
        elif user and user.check_password(password):
            login_user(user)
            flash("Welcome back.", "success")
            return redirect(safe_redirect_target(request.args.get("next"), "admin.dashboard"))
        else:
            current_app.logger.warning("Failed admin login attempt (username fingerprint %s)", fingerprint(username))
            flash("Invalid username or password.", "error")

    return render_template("admin/login.html", page_title="Admin Login | NOOZAIB FRAGRANCES")


@admin_bp.route("/logout", methods=["POST"])   # state-changing: POST + CSRF only
@login_required
def logout():
    revoke_current_session()
    logout_user()
    flash("You have been logged out.", "info")
    return redirect(url_for("admin.login"))


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

DASHBOARD_RANGES = {
    # label, timedelta-or-None (None = all time)
    "today": ("Today", "today"),
    "7d": ("Last 7 Days", timedelta(days=7)),
    "30d": ("Last 30 Days", timedelta(days=30)),
    "90d": ("Last 90 Days", timedelta(days=90)),
    "all": ("All Time", None),
}
DEFAULT_DASHBOARD_RANGE = "30d"

# Pakistan Standard Time is a fixed UTC+5 year-round — the country has not
# observed daylight saving since 2009 — so a plain fixed-offset timezone is
# accurate here without needing the `tzdata` package (not bundled with
# Python on Windows) or any other new dependency.
PAKISTAN_TZ = timezone(timedelta(hours=5))


def _pk_date_to_utc_naive(date_str: str) -> datetime:
    """Parses a 'YYYY-MM-DD' date (as typed into an admin date filter,
    meaning a Pakistan-local calendar day) into the UTC-naive datetime for
    that day's Pakistan-local midnight, for comparison against
    Order.created_at. Raises ValueError on a malformed date, same as
    datetime.strptime, so existing callers' except-ValueError still work."""
    naive_date = datetime.strptime(date_str, "%Y-%m-%d")
    local_midnight = naive_date.replace(tzinfo=PAKISTAN_TZ)
    return local_midnight.astimezone(timezone.utc).replace(tzinfo=None)


def _dashboard_range_start(range_key: str):
    """
    Returns the UTC-naive cutoff datetime for a dashboard range key (to
    compare directly against Order.created_at, which is stored as naive
    UTC), or None for 'all time'.

    'Today' in particular must mean the Pakistan-local calendar day, not
    the UTC one — otherwise, since Pakistan is UTC+5, the boundary flips
    up to 5 hours off from actual local midnight and can mis-bucket orders
    placed late in the Pakistani evening. 7/30/90-day windows use the same
    Pakistan-local "now" as their reference point for consistency, though
    the boundary matters less the wider the window is.
    """
    _, delta = DASHBOARD_RANGES.get(range_key, DASHBOARD_RANGES[DEFAULT_DASHBOARD_RANGE])
    if delta is None:
        return None

    now_pk = datetime.now(PAKISTAN_TZ)
    if delta == "today":
        start_pk = now_pk.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        start_pk = now_pk - delta

    return start_pk.astimezone(timezone.utc).replace(tzinfo=None)


@admin_bp.route("/")
@admin_required
def dashboard():
    range_key = request.args.get("range", DEFAULT_DASHBOARD_RANGE)
    if range_key not in DASHBOARD_RANGES:
        range_key = DEFAULT_DASHBOARD_RANGE
    range_start = _dashboard_range_start(range_key)

    ranged_orders = Order.query
    if range_start is not None:
        ranged_orders = ranged_orders.filter(Order.created_at >= range_start)

    # "Revenue" here means the value of orders placed in the selected range,
    # excluding cancelled ones — since this store is Cash on Delivery only,
    # this is order value, not confirmed-collected cash, and the dashboard
    # label says so. Computed purely from real Order rows, never estimated.
    revenue = (
        ranged_orders.filter(Order.status != "cancelled")
        .with_entities(db.func.coalesce(db.func.sum(Order.total_amount), 0))
        .scalar()
    )
    orders_in_range = ranged_orders.count()
    non_cancelled_in_range = ranged_orders.filter(Order.status != "cancelled").count()
    average_order_value = (float(revenue) / non_cancelled_in_range) if non_cancelled_in_range else 0

    # Order-status breakdown for the selected range, reused for both the
    # numeric stat cards and the CSS-only bar chart below — one query,
    # one source of truth, so the two can never disagree.
    status_counts = {status: 0 for status in ORDER_STATUSES}
    for status, count in (
        ranged_orders.with_entities(Order.status, db.func.count(Order.id)).group_by(Order.status).all()
    ):
        status_counts[status] = count
    max_status_count = max(status_counts.values()) if any(status_counts.values()) else 0

    stats = {
        "total_orders": Order.query.count(),
        "total_categories": Category.query.count(),
        "pending_orders": status_counts.get("pending", 0),
        "confirmed_orders": status_counts.get("confirmed", 0),
        "processing_orders": status_counts.get("processing", 0),
        "shipped_orders": status_counts.get("shipped", 0),
        "delivered_orders": status_counts.get("delivered", 0),
        "cancelled_orders": status_counts.get("cancelled", 0),
        "total_products": Product.query.count(),
        "low_stock_products": Product.query.filter(
            Product.stock > 0, Product.stock <= LOW_STOCK_THRESHOLD
        ).count(),
        "out_of_stock_products": Product.query.filter(Product.stock == 0).count(),
        "customers": User.query.filter_by(is_admin=False).count(),
        # "Pending" here means currently hidden from the storefront (a
        # customer review auto-publishes on submission — see Review model —
        # so this counts reviews an admin has since hidden and may want to
        # revisit), not an unmoderated queue.
        "pending_reviews": Review.query.filter_by(is_approved=False).count(),
        "restock_requests": StockNotification.query.filter_by(notified=False).count(),
    }

    recent_orders = Order.query.order_by(Order.created_at.desc()).limit(5).all()
    low_stock_products = (
        Product.query.filter(Product.stock > 0, Product.stock <= LOW_STOCK_THRESHOLD)
        .order_by(Product.stock.asc())
        .limit(8)
        .all()
    )
    restock_requests = (
        StockNotification.query.filter_by(notified=False)
        .order_by(StockNotification.created_at.desc())
        .limit(8)
        .all()
    )

    return render_template(
        "admin/dashboard.html",
        stats=stats,
        revenue=revenue,
        average_order_value=average_order_value,
        orders_in_range=orders_in_range,
        status_counts=status_counts,
        max_status_count=max_status_count,
        order_statuses=ORDER_STATUSES,
        range_key=range_key,
        dashboard_ranges=DASHBOARD_RANGES,
        recent_orders=recent_orders,
        low_stock_products=low_stock_products,
        restock_requests=restock_requests,
        page_title="Admin Dashboard | NOOZAIB FRAGRANCES",
    )


# ---------------------------------------------------------------------------
# Products — list / create / edit / delete / quick toggles
# ---------------------------------------------------------------------------

STOCK_FILTERS = {
    "in_stock": "In Stock",
    "low_stock": "Low Stock",
    "out_of_stock": "Out of Stock",
}


@admin_bp.route("/products")
@admin_required
def products():
    search_term = request.args.get("q", "").strip()
    category_id = request.args.get("category", type=int)
    stock_filter = request.args.get("stock", "")
    if stock_filter not in STOCK_FILTERS:
        stock_filter = ""

    query = Product.query
    if search_term:
        like = f"%{search_term}%"
        query = query.filter(
            db.or_(Product.name.ilike(like), Product.sku.ilike(like))
        )
    if category_id:
        query = query.filter(Product.category_id == category_id)
    if stock_filter == "in_stock":
        query = query.filter(Product.stock > LOW_STOCK_THRESHOLD)
    elif stock_filter == "low_stock":
        query = query.filter(Product.stock > 0, Product.stock <= LOW_STOCK_THRESHOLD)
    elif stock_filter == "out_of_stock":
        query = query.filter(Product.stock == 0)

    all_products = query.order_by(Product.created_at.desc()).all()
    categories = Category.query.order_by(Category.name).all()

    return render_template(
        "admin/products.html",
        products=all_products,
        categories=categories,
        search_term=search_term,
        category_id=category_id,
        stock_filter=stock_filter,
        stock_filters=STOCK_FILTERS,
        low_stock_threshold=LOW_STOCK_THRESHOLD,
        page_title="Manage Products | Admin",
    )


def _product_form_context(product=None, form=None):
    pending_notifications = []
    if product:
        pending_notifications = (
            product.stock_notifications.filter_by(notified=False)
            .order_by(StockNotification.created_at.desc())
            .all()
        )
    return {
        "product": product,
        "form": form or {},
        "categories": Category.query.filter_by(is_active=True).order_by(Category.name).all(),
        "pending_notifications": pending_notifications,
        "page_title": ("Edit Product" if product else "Add Product") + " | Admin",
    }


@admin_bp.route("/products/new", methods=["GET", "POST"])
@admin_required
def new_product():
    if request.method == "POST":
        form = request.form
        errors = _validate_product_form(form)

        image_path = None
        image_file = request.files.get("image_file")
        try:
            image_path = _save_product_image(image_file)
        except ValueError as exc:
            errors.append(str(exc))

        if errors:
            for error in errors:
                flash(error, "error")
            return render_template("admin/product_form.html", **_product_form_context(form=form))

        name = form.get("name").strip()
        product = Product(
            name=name,
            slug=_unique_slug(name),
            sku=form.get("sku", "").strip() or None,
            variant_group=form.get("variant_group", "").strip() or None,
            short_description=form.get("short_description", "").strip() or None,
            description=form.get("description", "").strip() or None,
            short_description_ur=form.get("short_description_ur", "").strip()[:400] or None,
            description_ur=form.get("description_ur", "").strip() or None,
            price=form.get("price", type=float),
            compare_price=form.get("compare_price", type=float) or None,
            category_id=form.get("category_id", type=int),
            stock=form.get("stock", type=int) or 0,
            size=form.get("size", "").strip() or None,
            gender=form.get("gender", "Men").strip() or "Men",
            fragrance_type=form.get("fragrance_type", "").strip() or None,
            top_notes=form.get("top_notes", "").strip() or None,
            middle_notes=form.get("middle_notes", "").strip() or None,
            base_notes=form.get("base_notes", "").strip() or None,
            longevity=form.get("longevity", "").strip() or None,
            projection=form.get("projection", "").strip() or None,
            occasion=form.get("occasion", "").strip() or None,
            image=image_path or "default-product.jpg",
            is_featured=form.get("is_featured") == "on",
            is_new=form.get("is_new") == "on",
            is_active=form.get("is_active") == "on",
        )
        db.session.add(product)
        db.session.commit()
        flash(f"{product.name} created.", "success")
        return redirect(url_for("admin.products"))

    return render_template("admin/product_form.html", **_product_form_context())


@admin_bp.route("/products/<int:product_id>/edit", methods=["GET", "POST"])
@admin_required
def edit_product(product_id):
    product = Product.query.get_or_404(product_id)

    if request.method == "POST":
        form = request.form
        errors = _validate_product_form(form, exclude_id=product.id)

        image_path = None
        image_file = request.files.get("image_file")
        try:
            image_path = _save_product_image(image_file)
        except ValueError as exc:
            errors.append(str(exc))

        if errors:
            for error in errors:
                flash(error, "error")
            return render_template(
                "admin/product_form.html", **_product_form_context(product=product, form=form)
            )

        name = form.get("name").strip()
        if name != product.name:
            product.slug = _unique_slug(name, exclude_id=product.id)
        product.name = name
        product.sku = form.get("sku", "").strip() or None
        product.variant_group = form.get("variant_group", "").strip() or None
        product.short_description = form.get("short_description", "").strip() or None
        product.description = form.get("description", "").strip() or None
        product.short_description_ur = form.get("short_description_ur", "").strip()[:400] or None
        product.description_ur = form.get("description_ur", "").strip() or None
        product.price = form.get("price", type=float)
        product.compare_price = form.get("compare_price", type=float) or None
        product.category_id = form.get("category_id", type=int)
        product.stock = form.get("stock", type=int) or 0
        product.size = form.get("size", "").strip() or None
        product.gender = form.get("gender", "Men").strip() or "Men"
        product.fragrance_type = form.get("fragrance_type", "").strip() or None
        product.top_notes = form.get("top_notes", "").strip() or None
        product.middle_notes = form.get("middle_notes", "").strip() or None
        product.base_notes = form.get("base_notes", "").strip() or None
        product.longevity = form.get("longevity", "").strip() or None
        product.projection = form.get("projection", "").strip() or None
        product.occasion = form.get("occasion", "").strip() or None
        product.is_featured = form.get("is_featured") == "on"
        product.is_new = form.get("is_new") == "on"
        product.is_active = form.get("is_active") == "on"
        if image_path:
            product.image = image_path

        db.session.commit()
        flash(f"{product.name} updated.", "success")
        return redirect(url_for("admin.products"))

    return render_template("admin/product_form.html", **_product_form_context(product=product))


def _validate_product_form(form, exclude_id=None) -> list:
    errors = []
    name = form.get("name", "").strip()
    if not name:
        errors.append("Product name is required.")

    sku = form.get("sku", "").strip()
    if sku:
        existing_sku = Product.query.filter_by(sku=sku)
        if exclude_id:
            existing_sku = existing_sku.filter(Product.id != exclude_id)
        if existing_sku.first():
            errors.append(f'SKU "{sku}" is already used by another product.')

    # Server-side numeric checks: finite, positive and within the column range.
    # NaN / Infinity / 1e308 never reach the database or an order total.
    price = V.parse_money(form.get("price"))
    if price is None:
        errors.append(f"Price must be a number between 0.01 and {V.MAX_MONEY:,}.")

    compare_raw = (form.get("compare_price") or "").strip()
    if compare_raw:
        compare_price = V.parse_money(compare_raw)
        if compare_price is None:
            errors.append(f"Compare-at price must be a number up to {V.MAX_MONEY:,}.")
        elif price is not None and compare_price <= price:
            errors.append("Compare-at price must be greater than the price.")

    long_fields = V.too_long(form, V.column_limits(
        Product, "name", "sku", "variant_group", "short_description", "short_description_ur", "size",
        "fragrance_type", "top_notes", "middle_notes", "base_notes", "longevity", "projection", "occasion"))
    if long_fields:
        errors.append("These fields are too long: " + ", ".join(long_fields) + ".")

    category_id = form.get("category_id", type=int)
    category = Category.query.get(category_id) if category_id else None
    if not category:
        errors.append("Please select a valid category.")

    gender = (form.get("gender", "Men") or "Men").strip()
    if gender not in PRODUCT_GENDERS:
        errors.append("Please select a valid gender.")

    # Women's Attar is not a valid combination for this catalog — enforced
    # here server-side (never only in the admin form's UI), so no code
    # path can create or save invalid data regardless of how the request
    # was made.
    if category and gender == "Women" and category.slug in WOMENS_DISALLOWED_CATEGORY_SLUGS:
        errors.append(f'Women\'s "{category.name}" is not available — Women is only offered in Perfumes and Body Sprays.')

    if V.parse_count(form.get("stock")) is None:
        errors.append(f"Stock must be a whole number from 0 to {V.MAX_COUNT:,}.")

    return errors


@admin_bp.route("/products/<int:product_id>/delete", methods=["POST"])
@admin_required
def delete_product(product_id):
    product = Product.query.get_or_404(product_id)
    name = product.name
    # A coupon that was limited to this product (and nothing else) would become a GLOBAL coupon
    # (empty product list = site-wide) the moment the product disappears. Switch it off instead.
    stranded = [c for c in product.coupons.all() if len(c.products) == 1 and c.is_active]
    for coupon in stranded:
        coupon.is_active = False
    db.session.delete(product)
    db.session.commit()
    flash(f"{name} was deleted. Past orders referencing it are unaffected.", "info")
    if stranded:
        flash("Deactivated coupon(s) that applied only to this product: " + ", ".join(c.code for c in stranded) + ".", "info")
    return redirect(url_for("admin.products"))


@admin_bp.route("/products/<int:product_id>/toggle-active", methods=["POST"])
@admin_required
def toggle_product_active(product_id):
    product = Product.query.get_or_404(product_id)
    product.is_active = not product.is_active
    db.session.commit()
    flash(f"{product.name} is now {'active' if product.is_active else 'inactive'}.", "success")
    return redirect(url_for("admin.products"))


@admin_bp.route("/products/<int:product_id>/toggle-featured", methods=["POST"])
@admin_required
def toggle_product_featured(product_id):
    product = Product.query.get_or_404(product_id)
    product.is_featured = not product.is_featured
    db.session.commit()
    return redirect(url_for("admin.products"))


@admin_bp.route("/products/<int:product_id>/toggle-new", methods=["POST"])
@admin_required
def toggle_product_new(product_id):
    product = Product.query.get_or_404(product_id)
    product.is_new = not product.is_new
    db.session.commit()
    return redirect(url_for("admin.products"))


# ---------------------------------------------------------------------------
# Product gallery images — additive extra shots beyond the primary image.
# Only available once a product exists (edit page), so a brand-new product
# is always saved first, same as the primary image upload already works.
# ---------------------------------------------------------------------------

@admin_bp.route("/products/<int:product_id>/images", methods=["POST"])
@admin_required
def upload_product_images(product_id):
    product = Product.query.get_or_404(product_id)
    files = [f for f in request.files.getlist("gallery_images") if f and f.filename]

    if not files:
        flash("Choose at least one image to upload.", "error")
        return redirect(url_for("admin.edit_product", product_id=product.id))

    next_sort = (
        db.session.query(db.func.coalesce(db.func.max(ProductImage.sort_order), 0))
        .filter(ProductImage.product_id == product.id)
        .scalar()
    )

    added = 0
    for file_storage in files:
        try:
            path = _save_product_image(file_storage)
        except ValueError as exc:
            flash(str(exc), "error")
            continue
        if path:
            next_sort += 1
            db.session.add(ProductImage(product_id=product.id, image=path, sort_order=next_sort))
            added += 1

    if added:
        db.session.commit()
        flash(f"Added {added} gallery image{'s' if added != 1 else ''}.", "success")
    return redirect(url_for("admin.edit_product", product_id=product.id))


@admin_bp.route("/products/<int:product_id>/images/<int:image_id>/delete", methods=["POST"])
@admin_required
def delete_product_image(product_id, image_id):
    image = ProductImage.query.filter_by(id=image_id, product_id=product_id).first_or_404()
    db.session.delete(image)
    db.session.commit()
    flash("Gallery image removed.", "info")
    return redirect(url_for("admin.edit_product", product_id=product_id))


@admin_bp.route("/products/<int:product_id>/notifications/clear", methods=["POST"])
@admin_required
def clear_product_notifications(product_id):
    product = Product.query.get_or_404(product_id)
    product.stock_notifications.filter_by(notified=False).update({"notified": True})
    db.session.commit()
    flash("Restock interest list cleared.", "info")
    return redirect(url_for("admin.edit_product", product_id=product.id))


# ---------------------------------------------------------------------------
# Restock requests — single view across all products. No email/SMS is ever
# sent from here; this is purely a record of who to follow up with.
# ---------------------------------------------------------------------------

@admin_bp.route("/restock-requests")
@admin_required
def restock_requests():
    status_filter = request.args.get("status", "pending")
    query = StockNotification.query.join(Product)
    if status_filter == "pending":
        query = query.filter(StockNotification.notified.is_(False))
    elif status_filter == "contacted":
        query = query.filter(StockNotification.notified.is_(True))
    requests_list = query.order_by(StockNotification.created_at.desc()).all()
    return render_template(
        "admin/restock_requests.html",
        requests=requests_list,
        status_filter=status_filter,
        page_title="Restock Requests | Admin",
    )


@admin_bp.route("/restock-requests/<int:request_id>/toggle-contacted", methods=["POST"])
@admin_required
def toggle_restock_contacted(request_id):
    notify_request = StockNotification.query.get_or_404(request_id)
    notify_request.notified = not notify_request.notified
    db.session.commit()
    return redirect(url_for("admin.restock_requests", status=request.form.get("return_to", "pending")))


# ---------------------------------------------------------------------------
# Orders — list / detail / status update
# ---------------------------------------------------------------------------

@admin_bp.route("/orders")
@admin_required
def orders():
    status_filter = request.args.get("status", "")
    search_term = request.args.get("q", "").strip()
    date_from = request.args.get("date_from", "").strip()
    date_to = request.args.get("date_to", "").strip()

    query = Order.query
    if status_filter in ORDER_STATUSES:
        query = query.filter_by(status=status_filter)

    if search_term:
        like = f"%{search_term}%"
        filters = [Order.customer_name.ilike(like), Order.phone.ilike(like), Order.email.ilike(like)]
        if search_term.isdigit():
            filters.append(Order.id == int(search_term))
        query = query.filter(db.or_(*filters))

    if date_from:
        try:
            query = query.filter(Order.created_at >= _pk_date_to_utc_naive(date_from))
        except ValueError:
            date_from = ""
    if date_to:
        try:
            # Inclusive of the whole Pakistan-local "to" day.
            query = query.filter(
                Order.created_at < _pk_date_to_utc_naive(date_to) + timedelta(days=1)
            )
        except ValueError:
            date_to = ""

    all_orders = query.order_by(Order.created_at.desc()).all()
    return render_template(
        "admin/orders.html",
        orders=all_orders,
        statuses=ORDER_STATUSES,
        status_filter=status_filter,
        search_term=search_term,
        date_from=date_from,
        date_to=date_to,
        page_title="Manage Orders | Admin",
    )


def _whatsapp_digits(phone: str) -> str:
    """Best-effort normalize a locally-entered Pakistani number (e.g.
    '0300-1234567') into the digits-only, country-code-prefixed form
    wa.me requires. Leaves already-international numbers untouched."""
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("0"):
        digits = "92" + digits[1:]
    return digits


@admin_bp.route("/orders/<int:order_id>")
@admin_required
def order_detail(order_id):
    order = Order.query.get_or_404(order_id)
    return render_template(
        "admin/order_detail.html",
        order=order,
        statuses=ORDER_STATUSES,
        whatsapp_digits=_whatsapp_digits(order.phone),
        page_title=f"Order #{order.id} | Admin",
    )


@admin_bp.route("/orders/<int:order_id>/status", methods=["POST"])
@admin_required
def update_order_status(order_id):
    order = Order.query.get_or_404(order_id)
    new_status = request.form.get("status")
    if new_status in ORDER_STATUSES:
        # Status change and stock return/re-claim happen in ONE transaction (see utils/order_stock).
        ok, error = change_status(order, new_status)
        if ok:
            db.session.commit()
            flash(f"Order #{order.id} marked as {new_status}.", "success")
        else:
            db.session.rollback()
            flash(error, "error")
    else:
        flash("Invalid status.", "error")
    return redirect(url_for("admin.order_detail", order_id=order.id))


@admin_bp.route("/orders/<int:order_id>/delete", methods=["POST"])
@admin_required
def delete_order(order_id):
    """
    Permanently delete a single order and its OrderItems only.

    Does NOT touch the associated customer/user account, products, or
    categories. `Order.items` is defined with cascade="all, delete-orphan",
    so deleting the Order row also removes its OrderItem rows — nothing
    else is affected. CSRF is enforced globally via Flask-WTF's
    CSRFProtect (see app/extensions.py), same as every other admin
    POST action (e.g. delete_coupon above).
    """
    order = Order.query.get_or_404(order_id)
    order_number = order.id
    db.session.delete(order)
    db.session.commit()
    flash(f"Order #{order_number} deleted.", "info")

    # Send the admin back to wherever they deleted from (dashboard or
    # the full orders list) rather than always redirecting to one place.
    return redirect(safe_redirect_target(request.form.get("next"), "admin.orders"))


# ---------------------------------------------------------------------------
# Categories — full CRUD (Phase 7). Deletion is blocked whenever any product
# still references the category, so a category can never be removed out
# from under its products — see delete_category below.
# ---------------------------------------------------------------------------

@admin_bp.route("/categories")
@admin_required
def categories():
    all_categories = Category.query.order_by(Category.name.asc()).all()
    return render_template(
        "admin/categories.html", categories=all_categories, page_title="Manage Categories | Admin"
    )


def _unique_category_slug(name: str, exclude_id=None) -> str:
    base = _slugify(name) or "category"
    slug = base
    counter = 2
    query = Category.query.filter_by(slug=slug)
    if exclude_id:
        query = query.filter(Category.id != exclude_id)
    while query.first() is not None:
        slug = f"{base}-{counter}"
        counter += 1
        query = Category.query.filter_by(slug=slug)
        if exclude_id:
            query = query.filter(Category.id != exclude_id)
    return slug


def _validate_category_form(form, exclude_id=None) -> list:
    errors = []
    name = form.get("name", "").strip()
    if not name:
        errors.append("Category name is required.")
    elif len(name) > V.column_limits(Category, "name")["name"]:
        errors.append("Category name is too long.")
    else:
        existing = Category.query.filter(db.func.lower(Category.name) == name.lower())
        if exclude_id:
            existing = existing.filter(Category.id != exclude_id)
        if existing.first():
            errors.append(f'A category named "{name}" already exists.')
    return errors


@admin_bp.route("/categories/new", methods=["GET", "POST"])
@admin_required
def new_category():
    if request.method == "POST":
        form = request.form
        errors = _validate_category_form(form)
        if errors:
            for error in errors:
                flash(error, "error")
            return render_template(
                "admin/category_form.html", category=None, form=form, page_title="Add Category | Admin"
            )

        name = form.get("name").strip()
        category = Category(
            name=name,
            slug=_unique_category_slug(name),
            description=form.get("description", "").strip() or None,
            description_ur=form.get("description_ur", "").strip() or None,
            is_active=form.get("is_active") == "on",
        )
        db.session.add(category)
        db.session.commit()
        flash(f"{category.name} created.", "success")
        return redirect(url_for("admin.categories"))

    return render_template(
        "admin/category_form.html", category=None, form={}, page_title="Add Category | Admin"
    )


@admin_bp.route("/categories/<int:category_id>/edit", methods=["GET", "POST"])
@admin_required
def edit_category(category_id):
    category = Category.query.get_or_404(category_id)

    if request.method == "POST":
        form = request.form
        errors = _validate_category_form(form, exclude_id=category.id)
        if errors:
            for error in errors:
                flash(error, "error")
            return render_template(
                "admin/category_form.html", category=category, form=form, page_title="Edit Category | Admin"
            )

        name = form.get("name").strip()
        requested_slug = form.get("slug", "").strip()
        if requested_slug:
            slug = _slugify(requested_slug)
            # Fall back to auto-generating if the admin clears the slug down
            # to nothing, or types one already used by another category.
            taken = Category.query.filter(Category.slug == slug, Category.id != category.id).first()
            if not slug or taken:
                slug = _unique_category_slug(name, exclude_id=category.id)
        elif name != category.name:
            slug = _unique_category_slug(name, exclude_id=category.id)
        else:
            slug = category.slug

        category.name = name
        category.slug = slug
        category.description = form.get("description", "").strip() or None
        category.description_ur = form.get("description_ur", "").strip() or None
        category.is_active = form.get("is_active") == "on"
        db.session.commit()
        flash(f"{category.name} updated.", "success")
        return redirect(url_for("admin.categories"))

    return render_template(
        "admin/category_form.html", category=category, form={}, page_title="Edit Category | Admin"
    )


@admin_bp.route("/categories/<int:category_id>/delete", methods=["POST"])
@admin_required
def delete_category(category_id):
    category = Category.query.get_or_404(category_id)
    product_count = category.products.count()
    if product_count:
        flash(
            f'"{category.name}" can\'t be deleted — {product_count} product'
            f'{"s" if product_count != 1 else ""} still use it. Move or delete those products first, '
            "or deactivate the category instead.",
            "error",
        )
        return redirect(url_for("admin.categories"))

    name = category.name
    db.session.delete(category)
    db.session.commit()
    flash(f"{name} deleted.", "info")
    return redirect(url_for("admin.categories"))


# ---------------------------------------------------------------------------
# Orders — CSV export
# ---------------------------------------------------------------------------

@admin_bp.route("/orders/export.csv")
@admin_required
def export_orders_csv():
    status_filter = request.args.get("status", "")
    query = Order.query
    if status_filter in ORDER_STATUSES:
        query = query.filter_by(status=status_filter)
    all_orders = query.order_by(Order.created_at.desc()).all()

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([
        "Order #", "Date", "Customer", "Phone", "Email", "Address", "City", "Postal Code",
        "Items", "Subtotal", "Discount", "Coupon", "Total", "Payment Method", "Status",
    ])
    for order in all_orders:
        items_summary = "; ".join(f"{item.product_name} x{item.quantity}" for item in order.items)
        # Every text cell goes through csv_safe(): customer-controlled values that start
        # with = + - @ would otherwise be executed as formulas when the file is opened
        # in Excel / Sheets / LibreOffice.
        writer.writerow([csv_safe(v) for v in (
            order.id,
            order.created_at.strftime("%Y-%m-%d %H:%M"),
            order.customer_name,
            order.phone,
            order.email or "",
            order.address,
            order.city,
            order.postal_code or "",
            items_summary,
            f"{float(order.subtotal_amount or order.total_amount):.2f}",
            f"{float(order.discount_amount or 0):.2f}",
            order.coupon_code or "",
            f"{float(order.total_amount):.2f}",
            order.payment_method,
            order.status,
        )])

    filename = f"noozaib-orders-{datetime.utcnow().strftime('%Y%m%d')}.csv"
    return Response(
        buffer.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ---------------------------------------------------------------------------
# Coupons
# ---------------------------------------------------------------------------

@admin_bp.route("/coupons")
@admin_required
def coupons():
    all_coupons = Coupon.query.order_by(Coupon.created_at.desc()).all()
    return render_template("admin/coupons.html", coupons=all_coupons, page_title="Manage Coupons | Admin")


def _validate_coupon_form(form, exclude_id=None) -> list:
    errors = []
    code = form.get("code", "").strip().upper()
    if not code:
        errors.append("Coupon code is required.")
    elif len(code) > V.column_limits(Coupon, "code")["code"]:
        errors.append("Coupon code is too long.")
    else:
        existing = Coupon.query.filter_by(code=code)
        if exclude_id:
            existing = existing.filter(Coupon.id != exclude_id)
        if existing.first():
            errors.append("A coupon with that code already exists.")

    discount_type = form.get("discount_type")
    if discount_type not in DISCOUNT_TYPES:
        errors.append("Please select a valid discount type.")

    discount_value = V.parse_money(form.get("discount_value"))
    if discount_value is None:
        errors.append(f"Discount value must be a positive number up to {V.MAX_MONEY:,}.")
    elif discount_type == "percent" and discount_value > 100:
        errors.append("Percentage discount cannot exceed 100.")

    min_raw = (form.get("min_order_amount") or "").strip()
    if min_raw and V.parse_money(min_raw, allow_zero=True) is None:
        errors.append(f"Minimum order amount must be a number from 0 to {V.MAX_MONEY:,}.")

    uses_raw = (form.get("max_uses") or "").strip()
    if uses_raw and V.parse_count(uses_raw, minimum=0) is None:
        errors.append(f"Maximum uses must be a whole number from 0 to {V.MAX_COUNT:,} (0 or blank = unlimited).")

    expires_raw = (form.get("expires_at") or "").strip()
    if expires_raw:
        try:
            datetime.strptime(expires_raw, "%Y-%m-%d")
        except ValueError:
            errors.append("Expiry date must look like YYYY-MM-DD.")
    return errors


def _resolve_coupon_products(form):
    """
    "all" (or anything else) -> [] (global coupon, no product rows).
    "specific" -> the Product rows for whichever product_ids were
    checked, silently ignoring any id that doesn't exist. An empty
    checkbox selection under "specific" also yields [] — the coupon
    simply behaves as global until at least one product is checked.
    """
    if form.get("applies_to") != "specific":
        return []
    ids = [int(v) for v in form.getlist("product_ids") if v.isdigit()]
    if not ids:
        return []
    return Product.query.filter(Product.id.in_(ids)).all()


@admin_bp.route("/coupons/new", methods=["GET", "POST"])
@admin_required
def new_coupon():
    all_products = Product.query.order_by(Product.name).all()

    if request.method == "POST":
        form = request.form
        errors = _validate_coupon_form(form)
        if errors:
            for error in errors:
                flash(error, "error")
            return render_template(
                "admin/coupon_form.html", coupon=None, form=form, all_products=all_products,
                page_title="Add Coupon | Admin",
            )

        expires_at = None
        if form.get("expires_at"):
            try:
                expires_at = datetime.strptime(form.get("expires_at"), "%Y-%m-%d")
            except ValueError:
                pass

        coupon = Coupon(
            code=form.get("code").strip().upper(),
            discount_type=form.get("discount_type"),
            discount_value=form.get("discount_value", type=float),
            min_order_amount=form.get("min_order_amount", type=float) or None,
            max_uses=form.get("max_uses", type=int) or None,
            expires_at=expires_at,
            is_active=form.get("is_active") == "on",
            is_public=form.get("is_public") == "on",
            products=_resolve_coupon_products(form),
        )
        db.session.add(coupon)
        db.session.commit()
        flash(f"Coupon {coupon.code} created.", "success")
        return redirect(url_for("admin.coupons"))

    return render_template(
        "admin/coupon_form.html", coupon=None, form={}, all_products=all_products,
        page_title="Add Coupon | Admin",
    )


@admin_bp.route("/coupons/<int:coupon_id>/edit", methods=["GET", "POST"])
@admin_required
def edit_coupon(coupon_id):
    coupon = Coupon.query.get_or_404(coupon_id)
    all_products = Product.query.order_by(Product.name).all()

    if request.method == "POST":
        form = request.form
        errors = _validate_coupon_form(form, exclude_id=coupon.id)
        if errors:
            for error in errors:
                flash(error, "error")
            return render_template(
                "admin/coupon_form.html", coupon=coupon, form=form, all_products=all_products,
                page_title="Edit Coupon | Admin",
            )

        expires_at = None
        if form.get("expires_at"):
            try:
                expires_at = datetime.strptime(form.get("expires_at"), "%Y-%m-%d")
            except ValueError:
                pass

        coupon.code = form.get("code").strip().upper()
        coupon.discount_type = form.get("discount_type")
        coupon.discount_value = form.get("discount_value", type=float)
        coupon.min_order_amount = form.get("min_order_amount", type=float) or None
        coupon.max_uses = form.get("max_uses", type=int) or None
        coupon.expires_at = expires_at
        coupon.is_active = form.get("is_active") == "on"
        coupon.is_public = form.get("is_public") == "on"
        coupon.products = _resolve_coupon_products(form)
        db.session.commit()
        flash(f"Coupon {coupon.code} updated.", "success")
        return redirect(url_for("admin.coupons"))

    return render_template(
        "admin/coupon_form.html", coupon=coupon, form={}, all_products=all_products,
        page_title="Edit Coupon | Admin",
    )


@admin_bp.route("/coupons/<int:coupon_id>/delete", methods=["POST"])
@admin_required
def delete_coupon(coupon_id):
    coupon = Coupon.query.get_or_404(coupon_id)
    code = coupon.code
    db.session.delete(coupon)
    db.session.commit()
    flash(f"Coupon {code} deleted.", "info")
    return redirect(url_for("admin.coupons"))


@admin_bp.route("/coupons/<int:coupon_id>/toggle-active", methods=["POST"])
@admin_required
def toggle_coupon_active(coupon_id):
    coupon = Coupon.query.get_or_404(coupon_id)
    coupon.is_active = not coupon.is_active
    db.session.commit()
    return redirect(url_for("admin.coupons"))


# ---------------------------------------------------------------------------
# Reviews — moderation
# ---------------------------------------------------------------------------

@admin_bp.route("/reviews")
@admin_required
def reviews():
    all_reviews = Review.query.order_by(Review.created_at.desc()).all()
    return render_template("admin/reviews.html", reviews=all_reviews, page_title="Manage Reviews | Admin")


@admin_bp.route("/reviews/<int:review_id>/toggle-approved", methods=["POST"])
@admin_required
def toggle_review_approved(review_id):
    review = Review.query.get_or_404(review_id)
    review.is_approved = not review.is_approved
    db.session.commit()
    return redirect(url_for("admin.reviews"))


@admin_bp.route("/reviews/<int:review_id>/delete", methods=["POST"])
@admin_required
def delete_review(review_id):
    review = Review.query.get_or_404(review_id)
    db.session.delete(review)
    db.session.commit()
    flash("Review deleted.", "info")
    return redirect(url_for("admin.reviews"))


# ---------------------------------------------------------------------------
# Admin users — smallest-safe management. No delete route: deactivating
# preserves the account (and its audit trail / attribution on past actions)
# rather than removing it outright.
# ---------------------------------------------------------------------------

def _active_admin_count(exclude_id=None) -> int:
    query = User.query.filter_by(is_admin=True, is_active=True)
    if exclude_id:
        query = query.filter(User.id != exclude_id)
    return query.count()


@admin_bp.route("/customers")
@admin_required
def customers():
    """
    Real customer list (is_admin=False accounts) — the dashboard's
    "Customers" stat card previously had nowhere to go. Order count is
    computed per user via a subquery rather than N+1 queries.
    """
    search = request.args.get("q", "").strip()
    query = User.query.filter_by(is_admin=False)
    if search:
        like = f"%{search}%"
        query = query.filter(
            db.or_(User.username.ilike(like), User.phone.ilike(like), User.whatsapp_number.ilike(like), User.email.ilike(like))
        )
    all_customers = query.order_by(User.created_at.desc()).all()

    order_counts = dict(
        db.session.query(Order.user_id, db.func.count(Order.id))
        .filter(Order.user_id.isnot(None))
        .group_by(Order.user_id)
        .all()
    )

    customer_rows = []
    for u in all_customers:
        customer_rows.append({
            "user": u,
            "order_count": order_counts.get(u.id, 0),
            # The registration placeholder email (see account.register) is
            # an internal implementation detail — never shown to admins.
            "display_email": u.display_email,
        })

    return render_template(
        "admin/customers.html",
        customers=customer_rows,
        search=search,
        page_title="Customers | Admin",
    )


@admin_bp.route("/customers/<int:user_id>")
@admin_required
def customer_detail(user_id):
    customer = User.query.filter_by(id=user_id, is_admin=False).first_or_404()
    customer_orders = Order.query.filter_by(user_id=customer.id).order_by(Order.created_at.desc()).all()
    display_email = customer.display_email
    return render_template(
        "admin/customer_detail.html",
        customer=customer,
        display_email=display_email,
        orders=customer_orders,
        page_title=f"{customer.username} | Customers | Admin",
    )


@admin_bp.route("/users")
@admin_required
def admin_users():
    all_admins = User.query.filter_by(is_admin=True).order_by(User.username).all()
    return render_template("admin/users.html", admins=all_admins, page_title="Admin Users | Admin")


@admin_bp.route("/users/new", methods=["GET", "POST"])
@admin_required
def new_admin_user():
    if request.method == "POST":
        form = request.form
        username = form.get("username", "").strip()
        email_raw = form.get("email", "").strip()
        email = V.normalize_email(email_raw) or ""
        password = form.get("password", "")
        confirm = form.get("confirm_password", "")

        errors = []
        if len(username) < 3:
            errors.append("Username must be at least 3 characters.")
        if len(username) > V.column_limits(User, "username")["username"] or len(email_raw) > V.column_limits(User, "email")["email"]:
            errors.append("Username or email is too long.")
        if not email:
            errors.append("Please enter a valid email address.")
        if len(password) < V.MIN_PASSWORD_LENGTH:
            errors.append(f"Password must be at least {V.MIN_PASSWORD_LENGTH} characters.")
        if len(password) > V.MAX_PASSWORD_LENGTH:
            errors.append(f"Password must be at most {V.MAX_PASSWORD_LENGTH} characters.")
        if password != confirm:
            errors.append("Passwords do not match.")
        if User.username_taken(username):
            errors.append("That username is already taken (names are not case-sensitive).")
        if email and User.query.filter_by(email=email).first():
            errors.append("An account with that email already exists.")

        if errors:
            for error in errors:
                flash(error, "error")
            return render_template("admin/user_form.html", form=form, page_title="Add Admin | Admin")

        # is_admin/is_active are set explicitly here — never derived from
        # client input — so this route can never be tricked into creating
        # or promoting anything other than a plain, active admin account.
        new_admin = User(username=username, email=email, is_admin=True, is_active=True)
        new_admin.set_password(password)
        db.session.add(new_admin)
        db.session.commit()
        flash(f"Admin account {username} created.", "success")
        return redirect(url_for("admin.admin_users"))

    return render_template("admin/user_form.html", form={}, page_title="Add Admin | Admin")


@admin_bp.route("/users/<int:user_id>/reset-password", methods=["GET", "POST"])
@admin_required
def reset_admin_password(user_id):
    admin_user = User.query.filter_by(id=user_id, is_admin=True).first_or_404()

    if request.method == "POST":
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        errors = []
        if len(password) < 8:
            errors.append("Password must be at least 8 characters.")
        if len(password) > V.MAX_PASSWORD_LENGTH:
            errors.append(f"Password must be at most {V.MAX_PASSWORD_LENGTH} characters.")
        if password != confirm:
            errors.append("Passwords do not match.")

        if errors:
            for error in errors:
                flash(error, "error")
            return render_template(
                "admin/user_password_form.html", admin_user=admin_user, page_title="Reset Password | Admin"
            )

        admin_user.set_password(password)
        # A credential change ends every session the account already has.
        admin_user.auth_version = (admin_user.auth_version or 0) + 1
        db.session.commit()
        flash(f"Password updated for {admin_user.username}. Their existing sessions were signed out.", "success")
        return redirect(url_for("admin.admin_users"))

    return render_template(
        "admin/user_password_form.html", admin_user=admin_user, page_title="Reset Password | Admin"
    )


@admin_bp.route("/users/<int:user_id>/toggle-active", methods=["POST"])
@admin_required
def toggle_admin_active(user_id):
    admin_user = User.query.filter_by(id=user_id, is_admin=True).first_or_404()

    if admin_user.is_active and _active_admin_count(exclude_id=admin_user.id) == 0:
        flash("Can't deactivate the last active admin account.", "error")
        return redirect(url_for("admin.admin_users"))

    admin_user.is_active = not admin_user.is_active
    db.session.commit()
    flash(
        f"{admin_user.username} is now {'active' if admin_user.is_active else 'deactivated'}.",
        "success",
    )
    return redirect(url_for("admin.admin_users"))


# ---------------------------------------------------------------------------
# Push notification announcements
# ---------------------------------------------------------------------------

@admin_bp.route("/notifications", methods=["GET", "POST"])
@admin_required
def notifications():
    from app.models.push_message import PushMessage
    from app.models.push_subscription import PushSubscription
    from app.routes.push import push_configured, send_announcement

    form = request.form if request.method == "POST" else {}
    if request.method == "POST":
        title = form.get("title", "").strip()
        body = form.get("body", "").strip()
        url = form.get("url", "").strip()
        error = None
        if not push_configured():
            error = "Web Push is not configured (VAPID keys are missing on the server)."
        elif not title or not body:
            error = "Title and message are required."
        elif len(title) > 120 or len(body) > 300:
            error = "Title must be 120 characters or fewer and the message 300 or fewer."
        elif url and not (url.startswith("/") and not url.startswith("//")) and not url.startswith("https://"):
            error = "The link must be a site path like /shop or a full https:// address."
        if error:
            flash(error, "error")
        else:
            sent, failed = send_announcement(title, body, url or None)
            db.session.add(PushMessage(title=title, body=body, url=url or None, sent_count=sent, failed_count=failed))
            db.session.commit()
            flash(f"Announcement sent to {sent} subscriber(s); {failed} failed.", "success")
            return redirect(url_for("admin.notifications"))

    return render_template(
        "admin/notifications.html",
        form=form,
        configured=push_configured(),
        subscriber_count=PushSubscription.query.count(),
        history=PushMessage.query.order_by(PushMessage.created_at.desc()).limit(20).all(),
        page_title="Notifications | NOOZAIB Admin",
    )
