"""
Customer-facing account routes.

Deliberately separate from app/routes/admin.py:
- Uses the SAME User model and the SAME Flask-Login session, but never
  relies on Flask-Login's global `login_view` (which points at the admin
  login page). Instead, `customer_login_required` below redirects
  unauthenticated visitors to the customer login page.
- Registration always creates `is_admin=False` accounts. There is no
  self-service path to an admin account.
- A customer can only ever see their own orders (filtered by `user_id`);
  admins manage all orders separately in /admin/orders.
"""

import re
import secrets
from datetime import datetime
from functools import wraps

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user, login_user, logout_user

from app.extensions import db, limiter
from app.models.order import Order
from app.models.password_reset_token import PURPOSE_RESET, PURPOSE_VERIFY
from app.models.product import Product
from app.models.user import User
from app.models.wishlist import WishlistItem
from app.utils import account_security
from app.utils import email as email_utils
from app.utils import oauth as oauth_utils
from app.utils import validation as V
from app.utils.logsafe import fingerprint
from app.utils.ratelimit import identifier_key
from app.utils.auth_sessions import revoke_current_session
from app.utils.ajax import safe_redirect_target, wants_json_response
from app.utils.i18n import t

account_bp = Blueprint("account", __name__, url_prefix="/account")



def customer_login_required(view_func):
    """Like @login_required, but redirects to the customer login page
    (not the admin one) and never grants access to admin-only accounts
    through this path."""

    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not current_user.is_authenticated:
            return redirect(url_for("account.login", next=request.path))
        return view_func(*args, **kwargs)

    return wrapped


def _valid_phone(raw: str) -> bool:
    digits = re.sub(r"\D", "", raw or "")
    return 7 <= len(digits) <= 15


@account_bp.route("/register", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("account.dashboard"))

    if request.method == "POST":
        form = request.form
        username = form.get("username", "").strip()
        email_raw = form.get("email", "").strip()
        email = V.normalize_email(email_raw) or "" if email_raw else ""
        phone = form.get("phone", "").strip()
        whatsapp_number = form.get("whatsapp_number", "").strip()
        password = form.get("password", "")
        confirm = form.get("confirm_password", "")

        # Email is optional; phone and WhatsApp are required (the same
        # number is explicitly allowed in both — no cross-field check).
        errors = []
        if len(username) < 3:
            errors.append(t("Username must be at least 3 characters."))
        limits = V.column_limits(User, "username", "email", "phone", "whatsapp_number")
        if (len(username) > limits["username"] or len(email_raw) > limits["email"]
                or len(phone) > limits["phone"] or len(whatsapp_number) > limits["whatsapp_number"]):
            errors.append(t("One of the fields is too long."))
        if email_raw and not email:
            errors.append(t("Please enter a valid email address."))
        if not phone or not _valid_phone(phone):
            errors.append(t("Please enter a valid phone number."))
        if not whatsapp_number or not _valid_phone(whatsapp_number):
            errors.append(t("Please enter a valid WhatsApp number."))
        if len(password) < V.MIN_PASSWORD_LENGTH:
            errors.append(t("Password must be at least 8 characters."))
        if len(password) > V.MAX_PASSWORD_LENGTH:
            errors.append(t("Password is too long."))
        if password != confirm:
            errors.append(t("Passwords do not match."))
        # One combined message (and case-insensitive usernames): the form no longer says
        # WHICH of the two is taken, so it cannot be used to probe for registered emails.
        if User.username_taken(username) or (email and User.query.filter_by(email=email).first()):
            errors.append(t("That username or email is already in use."))

        if errors:
            for error in errors:
                flash(error, "error")
            return render_template(
                "account/register.html",
                form=form,
                page_title="Create Account | NOOZAIB FRAGRANCES",
            )

        # Email is optional for the account holder, but the `email` column
        # is a real, historical NOT NULL+UNIQUE login field — rather than a
        # risky live-database schema change to relax that constraint, a
        # left-blank email gets an internal, never-displayed placeholder so
        # the account still works normally (login by username, WhatsApp
        # used for order contact). Password reset simply isn't available
        # for these accounts until they add a real email from their profile.
        stored_email = email or f"no-email-{secrets.token_hex(8)}@noozaibfragrances.internal"

        user = User(
            username=username,
            email=stored_email,
            phone=phone,
            whatsapp_number=whatsapp_number,
            is_admin=False,
        )
        user.set_password(password)
        db.session.add(user)
        db.session.flush()

        # Typing an address proves nothing about owning it, so the account
        # starts UNVERIFIED and the address gets an ownership link (see
        # app/utils/account_security.py). The account still works with its
        # password meanwhile; nothing can link to it without that proof.
        link_status = None
        if email:
            link_status = account_security.request_link(user, PURPOSE_VERIFY)  # commits
        else:
            db.session.commit()

        login_user(user)
        flash(t("Welcome to NOOZAIB FRAGRANCES."), "success")
        # The visitor owns the account they just created, so telling them the
        # truth about the email reveals nothing about anyone else's address.
        if link_status == account_security.SENT:
            flash(t("We emailed you a link to confirm your email address."), "info")
        elif link_status == account_security.FAILED:
            flash(t("Your account was created, but we couldn't send the confirmation email right now. "
                    "You can request it again from your dashboard."), "info")
        return redirect(url_for("account.dashboard"))

    return render_template(
        "account/register.html", form={}, page_title="Create Account | NOOZAIB FRAGRANCES"
    )


@account_bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
@limiter.limit("20 per 15 minutes", methods=["POST"], key_func=identifier_key("identifier"))
def login():
    if current_user.is_authenticated:
        return redirect(url_for("account.dashboard"))

    if request.method == "POST":
        identifier = request.form.get("identifier", "").strip()
        password = request.form.get("password", "")

        user = User.find_for_login(identifier)

        if user and not user.is_admin and user.is_active and user.check_password(password):
            login_user(user)
            flash(t("Welcome back."), "success")
            return redirect(safe_redirect_target(request.args.get("next"), "account.dashboard"))

        # Never log what was typed (personal data, passwords typed in the wrong box, log injection):
        # a keyed fingerprint still shows that one identifier is being hammered.
        current_app.logger.warning("Failed customer login attempt (identifier fingerprint %s)", fingerprint(identifier))
        flash(t("Invalid email/username or password."), "error")

    return render_template(
        "account/login.html",
        page_title="Login | NOOZAIB FRAGRANCES",
        google_enabled=oauth_utils.google_enabled(),
    )


@account_bp.route("/forgot-password", methods=["GET", "POST"])
@limiter.limit("5 per minute", methods=["POST"])
@limiter.limit("20 per hour", methods=["POST"])
def forgot_password():
    if current_user.is_authenticated:
        return redirect(url_for("account.dashboard"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()

        # Always the same response whether or not the email matches a
        # real (non-admin) account, and whether or not sending the email
        # actually succeeds — this is what prevents an attacker from using
        # this form to discover which addresses have accounts.
        if not email_utils.email_configured():
            # True for EVERY visitor alike, so it says nothing about any account.
            flash(t("Email sending isn't available on this server right now, so reset links can't be sent. "
                    "Please contact us on WhatsApp."), "error")
            return redirect(url_for("account.login"))

        user = User.query.filter_by(email=email).first() if email else None
        if user and not user.is_admin and user.is_active:
            # Cooldown + supersede (see account_security): a stranger cannot lock the
            # owner out of recovery, and the response below stays identical whether
            # a link was sent, skipped (cooldown) or failed - no enumeration.
            account_security.request_link(user, PURPOSE_RESET)

        flash(
            t("If an account exists for that email, we've sent a password reset link. It will expire in 30 minutes."),
            "info",
        )
        return redirect(url_for("account.login"))

    return render_template("account/forgot_password.html", page_title="Forgot Password | NOOZAIB FRAGRANCES")


@account_bp.route("/reset-password/<token>", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def reset_password(token):
    if current_user.is_authenticated:
        return redirect(url_for("account.dashboard"))

    reset = account_security.find_valid_token(token, PURPOSE_RESET)
    token_valid = reset is not None

    if request.method == "POST":
        if not token_valid:
            flash(t("This password reset link is invalid or has expired. Please request a new one."), "error")
            return redirect(url_for("account.forgot_password"))

        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        errors = []
        if len(password) < 8:
            errors.append(t("Password must be at least 8 characters."))
        if len(password) > V.MAX_PASSWORD_LENGTH:
            errors.append(t("Password is too long."))
        if password != confirm_password:
            errors.append(t("Passwords do not match."))

        if errors:
            for error in errors:
                flash(error, "error")
            return render_template(
                "account/reset_password.html",
                page_title="Reset Password | NOOZAIB FRAGRANCES",
                token=token,
                token_valid=token_valid,
            )

        # The link reached the mailbox, so this also proves ownership of the
        # address; it signs out every older session and burns other links.
        if not account_security.prove_email_ownership(reset.user, reset, password):
            flash(t("This password reset link is invalid or has expired. Please request a new one."), "error")
            return redirect(url_for("account.forgot_password"))
        db.session.commit()
        flash(t("Your password has been reset. Please log in."), "success")
        return redirect(url_for("account.login"))

    return render_template(
        "account/reset_password.html",
        page_title="Reset Password | NOOZAIB FRAGRANCES",
        token=token,
        token_valid=token_valid,
    )


@account_bp.route("/verify-email/<token>", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def verify_email(token):
    """Emailed ownership link. The mailbox owner confirms the address AND picks
    a new password, so a password chosen by whoever registered the address
    first (possibly an attacker) is replaced and can never be used again."""
    link = account_security.find_valid_token(token, PURPOSE_VERIFY)
    token_valid = link is not None

    if request.method == "POST":
        if not token_valid:
            flash(t("This confirmation link is invalid or has expired."), "error")
            return redirect(url_for("account.login"))

        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        errors = []
        if len(password) < 8:
            errors.append(t("Password must be at least 8 characters."))
        if len(password) > V.MAX_PASSWORD_LENGTH:
            errors.append(t("Password is too long."))
        if password != confirm_password:
            errors.append(t("Passwords do not match."))
        if errors:
            for error in errors:
                flash(error, "error")
            return render_template(
                "account/verify_email.html",
                page_title="Confirm Email | NOOZAIB FRAGRANCES",
                token=token,
                token_valid=True,
            )

        if not account_security.prove_email_ownership(link.user, link, password):
            flash(t("This confirmation link is invalid or has expired."), "error")
            return redirect(url_for("account.login"))
        db.session.commit()
        revoke_current_session()
        logout_user()
        flash(t("Your email is confirmed and your new password is set. Please log in."), "success")
        return redirect(url_for("account.login"))

    return render_template(
        "account/verify_email.html",
        page_title="Confirm Email | NOOZAIB FRAGRANCES",
        token=token,
        token_valid=token_valid,
    )


@account_bp.route("/resend-verification", methods=["POST"])
@limiter.limit("3 per hour", methods=["POST"])
@customer_login_required
def resend_verification():
    if current_user.is_admin or current_user.email_verified or not current_user.has_real_email:
        return redirect(url_for("account.dashboard"))
    status = account_security.request_link(current_user, PURPOSE_VERIFY)
    if status == account_security.SENT:
        flash(t("We've emailed you a new confirmation link."), "info")
    elif status == account_security.COOLDOWN:
        flash(t("A link was sent a moment ago. Please check your inbox and wait a minute before asking again."), "info")
    else:
        flash(t("We couldn't send the email right now. Please try again in a few minutes."), "error")
    return redirect(url_for("account.dashboard"))


@account_bp.route("/login/google")
def login_google():
    if not oauth_utils.google_enabled():
        flash(t("Google sign-in isn't configured yet — please use your email and password."), "info")
        return redirect(url_for("account.login"))
    redirect_uri = account_security.public_url("account.login_google_callback")
    return redirect(oauth_utils.build_google_auth_url(redirect_uri))


@account_bp.route("/login/google/callback")
def login_google_callback():
    if not oauth_utils.google_enabled():
        return redirect(url_for("account.login"))

    state = request.args.get("state")
    if not state or state != session.pop("oauth_state", None):
        flash(t("Google sign-in failed (invalid session). Please try again."), "error")
        return redirect(url_for("account.login"))

    code = request.args.get("code")
    if not code:
        flash(t("Google sign-in was cancelled."), "info")
        return redirect(url_for("account.login"))

    redirect_uri = account_security.public_url("account.login_google_callback")
    profile = oauth_utils.exchange_google_code(code, redirect_uri)
    if not profile:
        flash(t("Google sign-in failed. Please try again or use your email and password."), "error")
        return redirect(url_for("account.login"))

    if not profile.get("email_verified"):
        current_app.logger.warning("Google sign-in refused: email not verified by Google")
        flash(t("Google could not verify this email address, so we can't sign you in with it."), "error")
        return redirect(url_for("account.login"))

    user = User.query.filter_by(email=profile["email"]).first()
    if user and user.is_admin:
        flash(t("This email belongs to an admin account and can't sign in here."), "error")
        return redirect(url_for("account.login"))

    if user and not user.is_active:
        flash(t("This account has been deactivated."), "error")
        return redirect(url_for("account.login"))

    if user and not user.email_verified:
        # An account already claims this address but never proved it. Whoever
        # holds its password may not be the mailbox owner, so Google sign-in
        # must NOT link to it or log into it. Ask the mailbox for proof; the
        # owner then sets a new password (which also ends any older session).
        status = account_security.request_link(user, PURPOSE_VERIFY, claim=True)
        # Only a visitor whose Google account Google itself verified for THIS address gets
        # here, so being truthful about that address's account reveals nothing about others.
        if status == account_security.SENT:
            msg = ("An account with this email exists but was never confirmed. We emailed a link to confirm it; "
                   "use it, then sign in with Google again.")
        elif status == account_security.COOLDOWN:
            msg = ("An account with this email exists but was never confirmed. A confirmation link was sent a "
                   "moment ago; check your inbox, or try again in a minute.")
        else:
            msg = ("An account with this email exists but was never confirmed, and we couldn't send the "
                   "confirmation email right now. Please try again in a few minutes.")
        flash(t(msg), "error" if status == account_security.FAILED else "info")
        return redirect(url_for("account.login"))

    if not user:
        base_username = re.sub(r"[^a-zA-Z0-9_]", "", profile["name"].replace(" ", "_")) or "customer"
        username = base_username
        suffix = 1
        while User.username_taken(username):
            suffix += 1
            username = f"{base_username}{suffix}"
        user = User(username=username, email=profile["email"], is_admin=False,
                    email_verified=True, email_verified_at=datetime.utcnow())
        user.set_password(secrets.token_urlsafe(32))  # OAuth-only account; never used to log in with a password
        db.session.add(user)
        db.session.commit()

    login_user(user)
    flash(t("Welcome back."), "success")
    return redirect(url_for("account.dashboard"))


@account_bp.route("/logout", methods=["POST"])   # state-changing: POST + CSRF only
@customer_login_required
def logout():
    revoke_current_session()
    logout_user()
    flash(t("You have been logged out."), "info")
    return redirect(url_for("main.home"))


@account_bp.route("/")
@customer_login_required
def dashboard():
    if current_user.is_admin:
        abort(403)

    orders_query = Order.query.filter_by(user_id=current_user.id)
    active_statuses = ["pending", "confirmed", "processing", "shipped"]
    recent_orders = orders_query.order_by(Order.created_at.desc()).limit(5).all()
    total_order_count = orders_query.count()
    active_order_count = orders_query.filter(Order.status.in_(active_statuses)).count()
    wishlist_count = current_user.wishlist_items.count()

    return render_template(
        "account/dashboard.html",
        recent_orders=recent_orders,
        total_order_count=total_order_count,
        active_order_count=active_order_count,
        wishlist_count=wishlist_count,
        page_title="My Account | NOOZAIB FRAGRANCES",
    )


@account_bp.route("/orders")
@customer_login_required
def orders():
    if current_user.is_admin:
        abort(403)

    my_orders = (
        Order.query.filter_by(user_id=current_user.id)
        .order_by(Order.created_at.desc())
        .all()
    )
    return render_template(
        "account/orders.html",
        orders=my_orders,
        page_title="My Orders | NOOZAIB FRAGRANCES",
    )


@account_bp.route("/orders/<int:order_id>")
@customer_login_required
def order_detail(order_id):
    if current_user.is_admin:
        abort(403)

    # A customer may only ever view their own order; someone else's order answers exactly like a
    # non-existent one (404), so order numbers cannot be probed.
    order = Order.query.filter_by(id=order_id, user_id=current_user.id).first_or_404()

    return render_template(
        "account/order_detail.html",
        order=order,
        page_title=f"Order #{order.id} | NOOZAIB FRAGRANCES",
    )


# ---------------------------------------------------------------------------
# Wishlist — account-only (no session-based guest wishlist, by design: it
# would need a merge-on-login step for little real benefit on a small
# catalog). Guests are redirected to log in and land back where they were.
# ---------------------------------------------------------------------------

@account_bp.route("/wishlist")
@customer_login_required
def wishlist():
    if current_user.is_admin:
        abort(403)

    items = (
        WishlistItem.query.filter_by(user_id=current_user.id)
        .order_by(WishlistItem.created_at.desc())
        .all()
    )
    return render_template(
        "account/wishlist.html",
        items=items,
        page_title="My Wishlist | NOOZAIB FRAGRANCES",
    )


@account_bp.route("/wishlist/add", methods=["POST"])
def wishlist_add():
    product_id = request.form.get("product_id", type=int)
    next_url = safe_redirect_target(request.form.get("next") or request.referrer, "products.shop")
    wants_json = wants_json_response()

    if not current_user.is_authenticated or current_user.is_admin:
        login_url = url_for("account.login", next=next_url)
        if wants_json:
            return jsonify({"success": False, "requires_login": True, "login_url": login_url}), 401
        flash(t("Please log in to save fragrances to your wishlist."), "info")
        return redirect(login_url)

    if not product_id:
        if wants_json:
            return jsonify({"success": False, "message": t("Invalid product.")}), 400
        flash(t("Invalid product."), "error")
        return redirect(next_url)

    product = Product.query.get_or_404(product_id)

    exists = WishlistItem.query.filter_by(user_id=current_user.id, product_id=product.id).first()
    if not exists:
        db.session.add(WishlistItem(user_id=current_user.id, product_id=product.id))
        db.session.commit()

    if wants_json:
        return jsonify({"success": True, "in_wishlist": True, "wishlist_count": current_user.wishlist_items.count()})
    flash(t("{name} saved to your wishlist.").format(name=product.name), "success")
    return redirect(next_url)


@account_bp.route("/wishlist/remove", methods=["POST"])
def wishlist_remove():
    product_id = request.form.get("product_id", type=int)
    next_url = safe_redirect_target(request.form.get("next") or request.referrer, "account.wishlist")
    wants_json = wants_json_response()

    if not current_user.is_authenticated or current_user.is_admin:
        login_url = url_for("account.login", next=next_url)
        if wants_json:
            return jsonify({"success": False, "requires_login": True, "login_url": login_url}), 401
        return redirect(login_url)

    item = WishlistItem.query.filter_by(user_id=current_user.id, product_id=product_id).first()
    product_name = item.product.name if item and item.product else t("Item")
    if item:
        db.session.delete(item)
        db.session.commit()

    if wants_json:
        return jsonify({"success": True, "in_wishlist": False, "wishlist_count": current_user.wishlist_items.count()})
    flash(t("{name} removed from your wishlist.").format(name=product_name), "info")
    return redirect(next_url)
