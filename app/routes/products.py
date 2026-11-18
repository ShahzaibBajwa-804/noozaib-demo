import math

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user

from app.extensions import db
from app.models.category import Category
from app.models.coupon import Coupon
from app.models.order import Order, OrderItem
from app.models.product import PRODUCT_GENDERS, WOMENS_DISALLOWED_CATEGORY_SLUGS, Product
from app.models.review import Review
from app.models.stock_notification import StockNotification
from app.routes.account import customer_login_required
from app.utils import validation as V
from app.utils.ajax import wants_json_response
from app.utils.i18n import t

products_bp = Blueprint("products", __name__)

PER_PAGE = 12

SORT_OPTIONS = {
    "newest": (Product.created_at.desc(), "Newest"),
    "price_asc": (Product.price.asc(), "Price: Low to High"),
    "price_desc": (Product.price.desc(), "Price: High to Low"),
    "name_asc": (Product.name.asc(), "Name: A to Z"),
}
DEFAULT_SORT = "newest"


def _finite_or_none(value):
    """price_min / price_max come from the query string; float() accepts nan / inf, which must not reach a SQL comparison."""
    return value if value is not None and math.isfinite(value) else None


def _normalize_search_term(raw: str) -> str:
    """Trims the term and collapses any run of internal whitespace (tabs,
    double spaces, etc.) down to single spaces, so a query like
    "royal   oud" behaves the same as "royal oud"."""
    return " ".join((raw or "").split())


def _apply_search(query, search_term):
    """Case-insensitive, partial-match, multi-word AND search across the
    Product/Category database — the single source of truth used by both
    the full /shop search and the live autocomplete suggestions endpoint,
    so the two are always consistent and both automatically pick up any
    product added later through the admin panel (nothing here is
    hardcoded to today's catalog). Each word in the query must match at
    least one searchable field (name, descriptions, notes, category), so
    a multi-word query like "royal oud" matches a product whose fields
    contain both words, even if not adjacent."""
    term = _normalize_search_term(search_term)
    if not term:
        return query
    query = query.join(Category)
    for word in term.split(" "):
        like = f"%{word}%"
        query = query.filter(
            db.or_(
                Product.name.ilike(like),
                Product.short_description.ilike(like),
                Product.description.ilike(like),
                Product.fragrance_type.ilike(like),
                Product.top_notes.ilike(like),
                Product.middle_notes.ilike(like),
                Product.base_notes.ilike(like),
                Category.name.ilike(like),
            )
        )
    return query


def _apply_filters(query, price_min, price_max, in_stock_only):
    if price_min is not None:
        query = query.filter(Product.price >= price_min)
    if price_max is not None:
        query = query.filter(Product.price <= price_max)
    if in_stock_only:
        query = query.filter(Product.stock > 0)
    return query


def _normalize_gender(raw: str | None) -> str | None:
    """Case-insensitive gender param -> canonical "Men"/"Women", or None
    for anything else (including "all"/blank/unrecognised)."""
    if not raw:
        return None
    value = raw.strip().title()
    return value if value in ("Men", "Women") else None


def _apply_gender(query, gender: str | None):
    if gender:
        query = query.filter(Product.gender == gender)
    return query


def categories_for_gender(all_categories, gender: str | None):
    """The categories a customer may browse for the given gender — Women
    never includes Attar. Driven entirely by WOMENS_DISALLOWED_CATEGORY_SLUGS
    (the same constant the admin form validation uses), so this list stays
    correct automatically if that rule is ever revisited, and needs no
    hardcoded category names."""
    if gender == "Women":
        return [c for c in all_categories if c.slug not in WOMENS_DISALLOWED_CATEGORY_SLUGS]
    return all_categories


def _apply_sort(query, sort_key):
    order_clause, _ = SORT_OPTIONS.get(sort_key, SORT_OPTIONS[DEFAULT_SORT])
    return query.order_by(order_clause)


@products_bp.route("/search-suggestions")
def search_suggestions():
    """
    JSON endpoint backing the live autocomplete dropdown in the navbar
    search (desktop) and the mobile Cart-row search flyout. Reuses
    _apply_search — the exact same query used by the full /shop search —
    so suggestions and full search results are always consistent, and any
    product added later through the admin panel becomes suggestable
    automatically with zero code changes.
    """
    term = _normalize_search_term(request.args.get("q", ""))
    if not term:
        return jsonify({"results": []})

    currency = current_app.config["CURRENCY_SYMBOL"]
    query = _apply_search(Product.query.filter_by(is_active=True), term)
    products = query.order_by(Product.name.asc()).limit(8).all()

    results = [
        {
            "name": product.name,
            "category": product.category.name,
            "gender": product.gender,
            "url": url_for("products.product_detail", slug=product.slug),
            "price_display": f"{currency} {float(product.price):,.0f}",
            "image_url": (
                url_for("static", filename="images/" + product.display_image) if product.display_image else None
            ),
        }
        for product in products
    ]
    return jsonify({"results": results})


@products_bp.route("/shop")
def shop():
    page = request.args.get("page", 1, type=int)
    category_slug = request.args.get("category")
    gender = _normalize_gender(request.args.get("gender"))
    search_term = _normalize_search_term(request.args.get("q", ""))
    sort_key = request.args.get("sort", DEFAULT_SORT)
    if sort_key not in SORT_OPTIONS:
        sort_key = DEFAULT_SORT
    price_min = _finite_or_none(request.args.get("price_min", type=float))
    price_max = _finite_or_none(request.args.get("price_max", type=float))
    in_stock_only = request.args.get("in_stock") == "1"

    query = Product.query.filter_by(is_active=True).options(*Product.card_load_options())

    active_category = None
    if category_slug:
        active_category = Category.query.filter_by(slug=category_slug, is_active=True).first()
        if not active_category:
            abort(404)
        query = query.filter_by(category_id=active_category.id)

    query = _apply_gender(query, gender)
    query = _apply_search(query, search_term)
    query = _apply_filters(query, price_min, price_max, in_stock_only)
    query = _apply_sort(query, sort_key)

    pagination = query.paginate(page=page, per_page=PER_PAGE, error_out=False)
    Coupon.preload_promos(pagination.items)
    all_categories = Category.query.filter_by(is_active=True).all()
    categories = categories_for_gender(all_categories, gender)

    return render_template(
        "shop.html",
        products=pagination.items,
        pagination=pagination,
        categories=categories,
        active_category=active_category,
        active_gender=gender,
        womens_disallowed_category_slugs=WOMENS_DISALLOWED_CATEGORY_SLUGS,
        search_term=search_term,
        sort_key=sort_key,
        sort_options=SORT_OPTIONS,
        price_min=price_min,
        price_max=price_max,
        in_stock_only=in_stock_only,
        page_title=(
            f"Shop {active_category.name} | NOOZAIB FRAGRANCES"
            if active_category
            else "Shop All Fragrances | NOOZAIB FRAGRANCES"
        ),
        meta_description="Browse the full NOOZAIB FRAGRANCES collection: perfumes, attar, and body sprays. Cash on Delivery across Pakistan.",
    )


@products_bp.route("/category/<slug>")
def category_detail(slug):
    category = Category.query.filter_by(slug=slug, is_active=True).first_or_404()
    page = request.args.get("page", 1, type=int)
    gender = _normalize_gender(request.args.get("gender"))
    sort_key = request.args.get("sort", DEFAULT_SORT)
    if sort_key not in SORT_OPTIONS:
        sort_key = DEFAULT_SORT
    price_min = _finite_or_none(request.args.get("price_min", type=float))
    price_max = _finite_or_none(request.args.get("price_max", type=float))
    in_stock_only = request.args.get("in_stock") == "1"

    # Women + Attar is never a valid combination (see PRODUCT_GENDERS /
    # WOMENS_DISALLOWED_CATEGORY_SLUGS) — rather than silently rendering an
    # always-empty listing, send the customer to the real Women's
    # collection instead of a dead end.
    if gender == "Women" and category.slug in WOMENS_DISALLOWED_CATEGORY_SLUGS:
        return redirect(url_for("products.shop", gender="Women"))

    query = Product.query.filter_by(category_id=category.id, is_active=True).options(*Product.card_load_options())
    query = _apply_gender(query, gender)
    query = _apply_filters(query, price_min, price_max, in_stock_only)
    query = _apply_sort(query, sort_key)
    pagination = query.paginate(page=page, per_page=PER_PAGE, error_out=False)
    Coupon.preload_promos(pagination.items)
    all_categories = Category.query.filter_by(is_active=True).all()
    categories = categories_for_gender(all_categories, gender)

    return render_template(
        "category.html",
        category=category,
        products=pagination.items,
        pagination=pagination,
        categories=categories,
        active_gender=gender,
        womens_disallowed_category_slugs=WOMENS_DISALLOWED_CATEGORY_SLUGS,
        sort_key=sort_key,
        sort_options=SORT_OPTIONS,
        price_min=price_min,
        price_max=price_max,
        in_stock_only=in_stock_only,
        page_title=f"{category.name} | NOOZAIB FRAGRANCES",
        meta_description=category.description
        or f"Shop {category.name} from NOOZAIB FRAGRANCES. Cash on Delivery across Pakistan.",
    )


@products_bp.route("/product/<slug>")
def product_detail(slug):
    product = Product.query.filter_by(slug=slug, is_active=True).first_or_404()
    related_products = (
        Product.query.filter(
            Product.category_id == product.category_id,
            Product.id != product.id,
            Product.is_active.is_(True),
        )
        .options(*Product.card_load_options())
        .limit(4)
        .all()
    )
    Coupon.preload_promos(related_products)

    reviews = product.approved_reviews.all()

    can_review = False
    already_reviewed = False
    if current_user.is_authenticated and not current_user.is_admin:
        already_reviewed = Review.query.filter_by(
            product_id=product.id, user_id=current_user.id
        ).first() is not None

        has_purchased = (
            db.session.query(OrderItem)
            .join(Order, OrderItem.order_id == Order.id)
            .filter(Order.user_id == current_user.id, OrderItem.product_id == product.id)
            .first()
            is not None
        )
        can_review = has_purchased and not already_reviewed

    return render_template(
        "product_detail.html",
        product=product,
        related_products=related_products,
        reviews=reviews,
        can_review=can_review,
        already_reviewed=already_reviewed,
        page_title=f"{product.name} | {product.category.name} | NOOZAIB FRAGRANCES",
        meta_description=product.short_description
        or f"{product.name} — {product.fragrance_type or 'premium fragrance'} from NOOZAIB FRAGRANCES.",
    )


@products_bp.route("/product/<slug>/review", methods=["POST"])
@customer_login_required
def submit_review(slug):
    product = Product.query.filter_by(slug=slug, is_active=True).first_or_404()

    if current_user.is_admin:
        abort(403)

    already_reviewed = Review.query.filter_by(product_id=product.id, user_id=current_user.id).first()
    if already_reviewed:
        flash(t("You have already reviewed this product."), "info")
        return redirect(url_for("products.product_detail", slug=slug))

    has_purchased = (
        db.session.query(OrderItem)
        .join(Order, OrderItem.order_id == Order.id)
        .filter(Order.user_id == current_user.id, OrderItem.product_id == product.id)
        .first()
        is not None
    )
    if not has_purchased:
        flash(t("Only customers who have purchased this fragrance can review it."), "error")
        return redirect(url_for("products.product_detail", slug=slug))

    rating = request.form.get("rating", type=int)
    comment = request.form.get("comment", "").strip()[:2000]

    if not rating or rating < 1 or rating > 5:
        flash(t("Please select a rating between 1 and 5 stars."), "error")
        return redirect(url_for("products.product_detail", slug=slug))

    review = Review(
        product_id=product.id,
        user_id=current_user.id,
        customer_name=current_user.username,
        rating=rating,
        comment=comment or None,
    )
    db.session.add(review)
    db.session.commit()
    flash(t("Thank you for your review!"), "success")
    return redirect(url_for("products.product_detail", slug=slug))


@products_bp.route("/product/<slug>/notify-me", methods=["POST"])
def notify_me(slug):
    """
    Records a request to be told when an out-of-stock product is back.

    No email/SMS is actually sent — this project has no mail or SMS
    provider configured. The request is simply stored so an admin can see
    it (on the product's edit page) and reach out manually. The response
    copy is worded to reflect that honestly rather than implying an
    automated notification will be sent.
    """
    product = Product.query.filter_by(slug=slug, is_active=True).first_or_404()
    wants_json = wants_json_response()

    if product.in_stock:
        message = t("{name} is already back in stock — no need to wait!").format(name=product.name)
        if wants_json:
            return jsonify({"success": False, "message": message}), 400
        flash(message, "info")
        return redirect(url_for("products.product_detail", slug=slug))

    email = V.normalize_email(request.form.get("email", "")) or ""
    if not email and current_user.is_authenticated and not current_user.is_admin:
        email = current_user.email

    if not email or not V.normalize_email(email):
        message = t("Please enter a valid email address.")
        if wants_json:
            return jsonify({"success": False, "message": message}), 400
        flash(message, "error")
        return redirect(url_for("products.product_detail", slug=slug))

    existing = StockNotification.query.filter_by(product_id=product.id, email=email).first()
    if not existing:
        db.session.add(
            StockNotification(
                product_id=product.id,
                email=email,
                user_id=current_user.id
                if current_user.is_authenticated and not current_user.is_admin
                else None,
            )
        )
        db.session.commit()

    message = t("Thanks — we've saved your request and will reach out as soon as it's back in stock.")
    if wants_json:
        return jsonify({"success": True, "message": message})
    flash(message, "success")
    return redirect(url_for("products.product_detail", slug=slug))
