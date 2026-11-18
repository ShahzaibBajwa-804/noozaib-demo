import logging
import secrets

from flask import Flask, abort, g, request

from app.config import get_config
from app.extensions import csrf, db, limiter, login_manager, migrate


def _configure_logging(app: Flask) -> None:
    """
    Basic production-safe logging: errors and warnings go to stderr (which
    every host/container platform captures), at INFO level in production
    and DEBUG locally. Only ever logs messages/exception info — route code
    is responsible for never passing passwords, tokens, or full card/PII
    values into a log call.
    """
    level = logging.DEBUG if app.config.get("DEBUG") else logging.INFO
    app.logger.setLevel(level)
    if not app.logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter(
            "[%(asctime)s] %(levelname)s in %(module)s: %(message)s"
        ))
        app.logger.addHandler(handler)


def create_app(config_name: str | None = None) -> Flask:
    """Application factory."""
    app = Flask(__name__, instance_relative_config=True)
    config_class = get_config(config_name)
    app.config.from_object(config_class)
    _configure_logging(app)

    # Fail closed: a production app never starts with a missing/invalid
    # canonical origin, even if it is created without going through wsgi.py.
    from app.config import ProductionConfig, normalize_public_base_url, parse_allowed_hosts

    is_production = config_class is ProductionConfig
    if is_production:
        ProductionConfig.validate()
    if app.config.get("PUBLIC_BASE_URL"):
        try:
            app.config["PUBLIC_BASE_URL"] = normalize_public_base_url(
                app.config["PUBLIC_BASE_URL"], production=is_production
            )
        except ValueError as exc:
            raise RuntimeError(f"Invalid PUBLIC_BASE_URL: {exc}.") from None

    # Trusted-host allowlist (Flask 3.0.x has no TRUSTED_HOSTS setting, so it is
    # done here): only enforced when a public origin is configured.
    allowed = []
    if app.config.get("PUBLIC_BASE_URL"):
        from urllib.parse import urlsplit

        allowed = [urlsplit(app.config["PUBLIC_BASE_URL"]).hostname]
        allowed += parse_allowed_hosts(app.config.get("ALLOWED_HOSTS_EXTRA", ""))
    app.config["ALLOWED_HOSTS"] = [h for h in allowed if h]

    if app.config.get("TRUST_PROXY"):
        from werkzeug.middleware.proxy_fix import ProxyFix

        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    @app.before_request
    def _reject_unknown_host():
        allowed = app.config.get("ALLOWED_HOSTS")
        if not allowed or request.path == "/healthz":  # probes use internal host names; body is constant
            return None
        raw_host = request.host
        host = raw_host.strip("[]").lower() if raw_host.endswith("]") else raw_host.rsplit(":", 1)[0].lower()
        if host not in allowed:
            abort(400)  # never echo the offending Host back
        return None

    # --- Extensions -------------------------------------------------
    db.init_app(app)
    csrf.init_app(app)
    login_manager.init_app(app)
    limiter.init_app(app)
    if is_production and str(app.config.get("RATELIMIT_STORAGE_URI", "")).startswith("memory://"):
        app.logger.warning("Rate limits use in-memory storage: counters are per worker process and reset on restart. "
                           "Set RATELIMIT_STORAGE_URI to a shared store if you run more than one process or instance.")
    migrate.init_app(app, db)

    # --- Models (import so SQLAlchemy metadata is registered) -------
    from app import models  # noqa: F401

    # --- Blueprints ---------------------------------------------------
    from app.routes.account import account_bp
    from app.routes.admin import admin_bp
    from app.routes.cart import cart_bp
    from app.routes.checkout import checkout_bp
    from app.routes.main import main_bp
    from app.routes.orders import orders_bp
    from app.routes.products import products_bp
    from app.routes.push import push_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(products_bp)
    app.register_blueprint(cart_bp)
    app.register_blueprint(checkout_bp)
    app.register_blueprint(orders_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(account_bp)
    app.register_blueprint(push_bp)

    # --- CLI commands ---------------------------------------------------
    from app.commands import register_commands

    register_commands(app)

    # --- Context processors (make cart count / site info available in all templates)
    from datetime import datetime

    from app.utils import cart as cart_utils
    from app.utils import delivery as delivery_utils
    from app.utils import i18n

    app.jinja_env.globals["t"] = i18n.t

    @app.context_processor
    def inject_globals():
        from flask_login import current_user
        from sqlalchemy.exc import OperationalError, ProgrammingError

        from app.models.coupon import Coupon
        from app.models.wishlist import WishlistItem

        try:
            public_coupon = Coupon.get_public_promo()
        except (OperationalError, ProgrammingError):
            db.session.rollback()
            public_coupon = None

        # Wishlist product ids for the current customer, so any template
        # (product cards on shop/category/home, PDP) can render a filled vs
        # outline heart without each route having to remember to pass it.
        # Never populated for guests or admins — mirrors cart_count's
        # always-safe, always-available pattern above.
        wishlist_product_ids = set()
        if current_user.is_authenticated and not current_user.is_admin:
            try:
                wishlist_product_ids = {
                    row.product_id
                    for row in WishlistItem.query.filter_by(user_id=current_user.id).with_entities(
                        WishlistItem.product_id
                    )
                }
            except (OperationalError, ProgrammingError):
                db.session.rollback()

        return {
            "site_name": app.config["SITE_NAME"],
            "site_tagline": app.config["SITE_TAGLINE"],
            "currency_symbol": app.config["CURRENCY_SYMBOL"],
            "cart_count": cart_utils.get_cart_count(),
            "now_year": datetime.utcnow().year,
            "whatsapp_number": app.config["WHATSAPP_NUMBER"],
            "public_coupon": public_coupon,
            "wishlist_product_ids": wishlist_product_ids,
            "wishlist_count": len(wishlist_product_ids),
            "free_delivery_threshold": delivery_utils.FREE_DELIVERY_THRESHOLD,
            "locale": i18n.get_locale(),
            "vapid_public_key": app.config.get("VAPID_PUBLIC_KEY", ""),
            "text_dir": i18n.text_direction(),
        }

    # --- Prevent stale auth-dependent pages from the browser cache -------
    # Every page's navbar (Login vs Account link, cart count, etc.) depends
    # on the current session, but Flask sends no cache headers by default.
    # Browsers may then serve a page from disk/back-forward cache after a
    # login/logout redirect, showing the PREVIOUS auth state in the header
    # until a manual hard refresh forces a real request — this is the root
    # cause of the "header only updates after refresh" symptom. Static
    # assets (css/js/images) are left cacheable as normal; only dynamic
    # HTML responses are marked non-cacheable.
    _NEVER_CACHED_TYPES = {"application/json", "text/csv"}

    @app.after_request
    def _disable_html_caching(response):
        if response.mimetype == "text/html":
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        elif response.mimetype in _NEVER_CACHED_TYPES or response.mimetype.endswith("+json"):
            # Dynamic / per-visitor data (cart, wishlist, discount preview, push, search, admin CSV
            # export of customer details...): no browser or shared cache may keep or replay it.
            # A route that already chose its own policy (e.g. /healthz) keeps it.
            response.headers.setdefault("Cache-Control", "no-store")
            response.headers.setdefault("Pragma", "no-cache")
        return response

    # --- Error handlers -------------------------------------------------
    from flask import render_template
    from sqlalchemy.exc import DataError, StatementError

    @app.errorhandler(404)
    def not_found(e):
        return render_template("errors/404.html", page_title="Page Not Found"), 404

    def _bad_value_response(kind):
        # A value that does not fit its column / integer range (too long, out of range...) is
        # the client's mistake, not a server fault: roll back and answer 400 with a generic
        # page - never the SQL, parameters or a stack trace.
        db.session.rollback()
        app.logger.warning("Rejected out-of-range input on %s %s (%s)", request.method, request.path, kind)
        return render_template("errors/400.html", page_title="Bad Request"), 400

    @app.errorhandler(DataError)
    def bad_value(e):
        return _bad_value_response(type(e.orig).__name__)

    @app.errorhandler(OverflowError)
    def bad_number(e):
        return _bad_value_response("OverflowError")

    @app.errorhandler(StatementError)
    def bad_statement(e):
        # SQLAlchemy wraps e.g. "Python int too large to convert to SQLite INTEGER".
        if isinstance(e.orig, OverflowError):
            return _bad_value_response("OverflowError")
        raise e

    @app.errorhandler(403)
    def forbidden(e):
        return render_template("errors/403.html", page_title="Access Denied"), 403

    @app.errorhandler(500)
    def server_error(e):
        app.logger.exception("Unhandled exception on %s %s", request.method, request.path)
        db.session.rollback()
        return render_template("errors/500.html", page_title="Server Error"), 500

    # --- Security headers ---------------------------------------------------
    # The templates contain no inline event handlers any more (they use data-*
    # attributes handled in main.js), and the few inline <script>/<style> blocks carry
    # a per-request nonce, so a real Content-Security-Policy can be enforced.
    @app.before_request
    def _csp_nonce():
        g.csp_nonce = secrets.token_urlsafe(16)

    app.jinja_env.globals["csp_nonce"] = lambda: getattr(g, "csp_nonce", "")
    from app.utils.assets import static_image_exists

    app.jinja_env.globals["static_image_exists"] = static_image_exists

    def _content_security_policy(nonce: str) -> str:
        # Scripts: first-party or this request's nonce. Inline style="" attributes stay allowed
        # (style-src-attr) because they cannot run script. Google Fonts is the only third-party
        # host. Google sign-in is a plain link/redirect (no popup, no form post), so it is unaffected.
        directives = [
            "default-src 'self'",
            f"script-src 'self' 'nonce-{nonce}'",
            f"style-src 'self' 'nonce-{nonce}' https://fonts.googleapis.com",
            "style-src-attr 'unsafe-inline'",
            "font-src 'self' https://fonts.gstatic.com",
            "img-src 'self' data:",
            "connect-src 'self'",
            "worker-src 'self'",
            "manifest-src 'self'",
            "form-action 'self'",
            "frame-ancestors 'none'",
            "base-uri 'self'",
            "object-src 'none'",
        ]
        if app.config.get("SESSION_COOKIE_SECURE"):
            directives.append("upgrade-insecure-requests")
        return "; ".join(directives)

    @app.after_request
    def _security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Content-Security-Policy"] = _content_security_policy(getattr(g, "csp_nonce", ""))
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=(), usb=(), interest-cohort=()"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        if app.config.get("SESSION_COOKIE_SECURE"):
            # Only sent once the app is actually configured for HTTPS
            # (ProductionConfig) — sending this over plain HTTP in dev
            # would be actively misleading.
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    # --- Ensure instance folder + DB exist on first run ------------------
    with app.app_context():
        # SQLite (local development) keeps its convenient auto-create. Any
        # other database (PostgreSQL in production) gets its schema ONLY from
        # Alembic migrations (`flask db upgrade`), so the two can never
        # disagree about who created the tables.
        if db.engine.dialect.name == "sqlite":
            db.create_all()

        # Ensure the NOOZAIB10 welcome coupon exists, using the existing
        # Coupon model exactly as admin-created coupons work — never
        # hardcoded into checkout. Idempotent: only creates if missing,
        # never overwrites an admin's existing NOOZAIB10 configuration.
        #
        # Defensive: on an existing database upgraded from before the
        # `is_public` column existed, this query will fail until
        # `flask upgrade-db` has been run. We skip silently rather than
        # crash app startup — the coupon itself still works at checkout
        # either way; only the public promo widget needs this column.
        from sqlalchemy.exc import OperationalError, ProgrammingError

        from app.models.coupon import Coupon

        try:
            if not Coupon.query.filter_by(code="NOOZAIB10").first():
                db.session.add(
                    Coupon(
                        code="NOOZAIB10",
                        discount_type="percent",
                        discount_value=10,
                        is_active=True,
                        is_public=True,
                    )
                )
                db.session.commit()
        except (OperationalError, ProgrammingError):
            # Table not there yet (fresh PostgreSQL before `flask db upgrade`).
            db.session.rollback()

    return app
