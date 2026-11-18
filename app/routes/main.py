from urllib.parse import urlparse

from flask import Blueprint, Response, jsonify, redirect, render_template, request, url_for

from app.extensions import db, limiter
from app.models.category import Category
from app.models.coupon import Coupon
from app.models.product import Product
from app.models.review import Review
from app.utils import i18n
from app.utils.ajax import safe_redirect_target

main_bp = Blueprint("main", __name__)


@main_bp.route("/set-language/<locale>", methods=["POST"])   # changes session state: POST + CSRF only
def set_language(locale):
    """
    Persists the visitor's language choice for the rest of their session
    (see app.utils.i18n) and sends them back where they came from. Never
    trusts the `next`/referrer value blindly — reuses the same
    safe_redirect_target() open-redirect guard as login/wishlist.
    """
    i18n.set_locale(locale)
    target = request.form.get("next") or request.args.get("next") or request.referrer
    if target and target.startswith(request.host_url.rstrip("/")):
        target = urlparse(target).path or "/"
    return redirect(safe_redirect_target(target, "main.home"))


@main_bp.route("/")
def home():
    card_opts = Product.card_load_options()
    featured_products = (
        Product.query.filter_by(is_active=True, is_featured=True).options(*card_opts).limit(8).all()
    )
    new_products = Product.query.filter_by(is_active=True, is_new=True).options(*card_opts).limit(8).all()
    Coupon.preload_promos(featured_products + new_products)
    categories = Category.query.filter_by(is_active=True).order_by(Category.id.asc()).all()

    # "Discover by Fragrance Family" — built entirely from whatever
    # fragrance_type values active products actually have; a family with no
    # products never appears, and nothing here is invented.
    family_rows = (
        db.session.query(Product.fragrance_type, db.func.count(Product.id))
        .filter(Product.is_active.is_(True), Product.fragrance_type.isnot(None))
        .group_by(Product.fragrance_type)
        .order_by(db.func.count(Product.id).desc())
        .limit(8)
        .all()
    )
    fragrance_families = [{"name": name, "count": count} for name, count in family_rows if name]

    # Only surface an occasion-based discovery block once an admin has
    # actually filled in at least one product's occasion field.
    has_occasion_data = (
        Product.query.filter(Product.is_active.is_(True), Product.occasion.isnot(None)).first()
        is not None
    )

    # Real, approved reviews only — highest rated first. Renders nothing on
    # the homepage if none exist yet (see index.html).
    featured_reviews = (
        Review.query.join(Product)
        .filter(Review.is_approved.is_(True), Product.is_active.is_(True))
        .order_by(Review.rating.desc(), Review.created_at.desc())
        .limit(6)
        .all()
    )

    # Men's/Women's collection teaser on the homepage — driven entirely by
    # whether active Women's products actually exist yet, so no fake/empty
    # product grid is ever shown; a graceful "coming soon" renders instead
    # until the first real Women's product is added through admin.
    men_product_count = Product.query.filter_by(is_active=True, gender="Men").count()
    women_product_count = Product.query.filter_by(is_active=True, gender="Women").count()

    return render_template(
        "index.html",
        featured_products=featured_products,
        new_products=new_products,
        categories=categories,
        fragrance_families=fragrance_families,
        has_occasion_data=has_occasion_data,
        featured_reviews=featured_reviews,
        men_product_count=men_product_count,
        women_product_count=women_product_count,
        page_title="NOOZAIB FRAGRANCES | Premium Men's Fragrances in Pakistan",
        meta_description=(
            "NOOZAIB FRAGRANCES — premium perfumes, attar, and body sprays crafted "
            "for the modern Pakistani man. Long-lasting, elegant, and affordable luxury."
        ),
    )


@main_bp.route("/about")
def about():
    return render_template(
        "about.html",
        page_title="About | NOOZAIB FRAGRANCES",
        meta_description=(
            "NOOZAIB FRAGRANCES creates long-lasting perfumes, attar, and body "
            "sprays for men who want to leave a memorable impression."
        ),
    )


@main_bp.route("/contact")
def contact():
    return render_template(
        "contact.html",
        page_title="Contact | NOOZAIB FRAGRANCES",
        meta_description="Get in touch with NOOZAIB FRAGRANCES via WhatsApp for questions about our fragrances.",
    )


@main_bp.route("/shipping")
def shipping():
    return render_template(
        "shipping.html",
        page_title="Shipping | NOOZAIB FRAGRANCES",
        meta_description="Shipping information for NOOZAIB FRAGRANCES orders across Pakistan.",
    )


@main_bp.route("/returns")
def returns():
    return render_template(
        "returns.html",
        page_title="Returns | NOOZAIB FRAGRANCES",
        meta_description="Return and exchange policy for NOOZAIB FRAGRANCES fragrances.",
    )


@main_bp.route("/privacy-policy")
def privacy_policy():
    return render_template(
        "privacy_policy.html",
        page_title="Privacy Policy | NOOZAIB FRAGRANCES",
        meta_description="How NOOZAIB FRAGRANCES collects and uses your information.",
    )


@main_bp.route("/terms-conditions")
def terms():
    return render_template(
        "terms.html",
        page_title="Terms & Conditions | NOOZAIB FRAGRANCES",
        meta_description="Terms and conditions for shopping with NOOZAIB FRAGRANCES.",
    )


@main_bp.route("/sitemap.xml")
def sitemap():
    static_pages = [
        ("main.home", {}),
        ("products.shop", {}),
        ("main.about", {}),
        ("main.contact", {}),
        ("main.shipping", {}),
        ("main.returns", {}),
        ("main.privacy_policy", {}),
        ("main.terms", {}),
    ]

    urls = [url_for(endpoint, _external=True, **kwargs) for endpoint, kwargs in static_pages]

    for category in Category.query.filter_by(is_active=True).all():
        urls.append(url_for("products.category_detail", slug=category.slug, _external=True))

    for product in Product.query.filter_by(is_active=True).all():
        urls.append(url_for("products.product_detail", slug=product.slug, _external=True))

    xml_items = "\n".join(f"  <url><loc>{u}</loc></url>" for u in urls)
    xml = f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{xml_items}\n</urlset>'

    return Response(xml, mimetype="application/xml")


@main_bp.route("/healthz")
@limiter.exempt
def healthz():
    """
    Liveness probe for load balancers / hosting health checks: answers 200 while
    the Flask process can serve requests. Deliberately does NOT touch the database,
    the session, configuration or environment, and returns a constant body, so it
    is cheap and discloses nothing. (It is also exempt from the Host allowlist -
    see create_app - because platform probes use internal host names.)
    """
    response = jsonify(status="ok")
    response.headers["Cache-Control"] = "no-store"
    return response


@main_bp.route("/robots.txt")
def robots():
    lines = [
        "User-agent: *",
        "Allow: /",
        "Disallow: /admin/",
        "Disallow: /account/",
        "Disallow: /cart",
        "Disallow: /checkout",
        f"Sitemap: {url_for('main.sitemap', _external=True)}",
    ]
    return Response("\n".join(lines), mimetype="text/plain")
