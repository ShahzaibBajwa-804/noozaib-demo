"""
F8 / F9 / F10 / F11 / F12 / F13 / F17 regression tests: query counts, privacy of the discount preview,
deterministic coupon pricing, scoped coupons, security headers and CSP-safe templates, placeholder
assets, and the reset-db guard.
"""

import re
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import event

from app.extensions import db
from app.models.coupon import Coupon
from app.models.order import Order
from app.models.product import Product
from app.models.product_image import ProductImage

from .conftest import add_to_cart, checkout, login, login_admin

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "app" / "templates"


def count_queries(app, fn):
    n = [0]

    def counter(conn, cursor, statement, params, context, executemany):
        n[0] += 1

    with app.app_context():
        event.listen(db.engine, "before_cursor_execute", counter)
        try:
            result = fn()
        finally:
            event.remove(db.engine, "before_cursor_execute", counter)
    return n[0], result


# ================================================================ F8: N+1
@pytest.fixture
def many_products(app, data):
    with app.app_context():
        cat = db.session.get(Product, data["alpha"]).category
        for i in range(12):
            p = Product(name=f"Bulk {i:02d}", slug=f"bulk-{i:02d}", price=Decimal("1500"), stock=5, category_id=cat.id, gender="Men", is_active=True,
                        image=f"products/bulk{i}.png")
            db.session.add(p); db.session.flush()
            db.session.add(ProductImage(product_id=p.id, image=f"products/bulk{i}-b.png", sort_order=1))
            if i % 3 == 0:
                c = Coupon(code=f"PROMO{i}", discount_type="percent", discount_value=10, is_active=True, is_public=True)
                c.products.append(p); db.session.add(c)
        db.session.commit()


def test_shop_page_query_count_does_not_grow_with_the_number_of_products(app, many_products):
    c = app.test_client()
    n, r = count_queries(app, lambda: c.get("/shop"))
    assert r.status_code == 200 and r.get_data(as_text=True).count("product-card__name") >= 12
    assert n <= 12, f"/shop ran {n} queries (it used to run ~2.4 per product card)"


def test_shop_query_count_is_flat_between_few_and_many_products(app, data):
    c = app.test_client()
    few, _ = count_queries(app, lambda: c.get("/shop"))
    with app.app_context():
        cat_id = db.session.get(Product, data["alpha"]).category_id
        for i in range(10):
            db.session.add(Product(name=f"More {i}", slug=f"more-{i}", price=Decimal("900"), stock=3, category_id=cat_id, gender="Men", is_active=True))
        db.session.commit()
    many, _ = count_queries(app, lambda: c.get("/shop"))
    assert many <= few + 1, (few, many)


def test_category_and_home_pages_are_flat_too(app, many_products):
    c = app.test_client()
    n, r = count_queries(app, lambda: c.get("/category/perfumes"))
    assert r.status_code == 200 and n <= 12, n
    with app.app_context():
        for p in Product.query.limit(8).all():
            p.is_featured = True; p.is_new = True
        db.session.commit()
    n, r = count_queries(app, lambda: c.get("/"))
    assert r.status_code == 200 and n <= 30, n


def test_page_content_is_unchanged_by_the_eager_loading(app, many_products):
    html = app.test_client().get("/shop").get_data(as_text=True)
    assert html.count("badge--coupon") == 4                         # PROMO0/3/6/9 badges still shown
    assert "products/bulk3-b.png" in html                           # hover image from the gallery still rendered
    assert "Perfumes" in html                                        # category name on the cards


def test_promo_cache_matches_the_per_product_rule(app, data):
    with app.app_context():
        p = db.session.get(Product, data["alpha"]); q = db.session.get(Product, data["bravo"])
        old = Coupon(code="OLD", discount_type="percent", discount_value=5, is_active=True, is_public=True, created_at=datetime.utcnow() - timedelta(days=2))
        new = Coupon(code="NEW", discount_type="percent", discount_value=15, is_active=True, is_public=True)
        expired = Coupon(code="EXP", discount_type="percent", discount_value=50, is_active=True, is_public=True, expires_at=datetime.utcnow() - timedelta(days=1))
        private = Coupon(code="PRIV", discount_type="percent", discount_value=40, is_active=True, is_public=False)
        for c in (old, new, expired, private):
            c.products.append(p); db.session.add(c)
        db.session.commit()
        expected = {x.id: Coupon.get_promo_for_product(x) for x in (p, q)}
        fresh = [db.session.get(Product, data["alpha"]), db.session.get(Product, data["bravo"])]
        Coupon.preload_promos(fresh)
        got = {x.id: x.active_coupon for x in fresh}
        assert got[p.id].code == expected[p.id].code == "NEW" and got[q.id] is None and expected[q.id] is None


def test_welcome_lookup_uses_the_indexed_column_not_a_scan(app, data):
    from app.utils import promotions as promo

    with app.app_context():
        for i in range(60):
            db.session.add(Order(customer_name="x", phone=f"0300-000{i:04d}", phone_digits=f"0300000{i:04d}", address="a", city="c", total_amount=1, status="pending"))
        db.session.commit()
        n, eligible = count_queries(app, lambda: promo.is_first_order_eligible(None, "0301 9999999"))
        assert eligible is True and n == 2, n                        # one indexed lookup + the (empty) legacy-NULL scan
        n, eligible = count_queries(app, lambda: promo.is_first_order_eligible(None, "0300-0000005"))
        assert eligible is False and n == 1


def test_legacy_orders_without_the_column_still_block_the_welcome_offer(app, data):
    from app.utils import promotions as promo

    with app.app_context():
        db.session.add(Order(customer_name="x", phone="+92 300 1112233", phone_digits=None, address="a", city="c", total_amount=1, status="pending"))
        db.session.commit()
        assert promo.is_first_order_eligible(None, "92-300-1112233") is False
        assert promo.is_first_order_eligible(None, "03001112233") is True


def test_checkout_stores_the_digits_only_phone(app, data):
    c = app.test_client(); add_to_cart(c, data["alpha"])
    assert checkout(c, phone="+92 (300) 111-2233").status_code == 302
    with app.app_context():
        assert Order.query.one().phone_digits == "923001112233"


# ================================================================ F9: preview does not look at phone numbers
def test_discount_preview_gives_the_same_answer_for_every_phone(app, data):
    c = app.test_client(); add_to_cart(c, data["alpha"])
    c2 = app.test_client(); add_to_cart(c2, data["alpha"])
    assert checkout(c2, phone="03005550001").status_code == 302         # this phone has now ordered
    c3 = app.test_client(); add_to_cart(c3, data["alpha"])
    used = c3.get("/checkout/discount-preview", query_string={"phone": "03005550001"}).get_json()
    fresh = c3.get("/checkout/discount-preview", query_string={"phone": "03009998887"}).get_json()
    none = c3.get("/checkout/discount-preview").get_json()
    assert used == fresh == none, "the preview must not reveal whether a phone number has ordered before"


def test_the_phone_is_still_enforced_when_the_order_is_placed(app, data):
    c = app.test_client(); add_to_cart(c, data["alpha"]); assert checkout(c, phone="03005550002").status_code == 302
    d = app.test_client(); add_to_cart(d, data["alpha"])
    assert b'name="welcome_shown"' in d.get("/checkout/").data, "the page promised the welcome offer"
    r = checkout(d, phone="03005550002", welcome_shown="1")
    assert r.status_code == 200 and b"already used" in r.data, "no silent price change: the customer is told first"
    with app.app_context():
        assert Order.query.count() == 1
    r2 = checkout(d, phone="03005550002", welcome_shown="1")             # confirmed by placing the order again
    assert r2.status_code == 302
    with app.app_context():
        second = Order.query.order_by(Order.id.desc()).first()
        assert second.coupon_code is None and float(second.discount_amount) == 0.0


def test_scripted_checkouts_without_the_page_marker_keep_the_plain_behaviour(app, data):
    c = app.test_client(); add_to_cart(c, data["alpha"]); assert checkout(c, phone="03005550003").status_code == 302
    d = app.test_client(); add_to_cart(d, data["alpha"])
    assert checkout(d, phone="03005550003").status_code == 302


def test_the_acknowledgement_is_per_phone_number(app, data):
    c = app.test_client(); add_to_cart(c, data["alpha"]); assert checkout(c, phone="03005550004").status_code == 302
    d = app.test_client(); add_to_cart(d, data["alpha"])
    assert checkout(d, phone="03005550004", welcome_shown="1").status_code == 200
    assert checkout(d, phone="03005550004", welcome_shown="1").status_code == 302
    e = app.test_client(); add_to_cart(e, data["alpha"])
    assert checkout(e, phone="03005550004", welcome_shown="1").status_code == 200, "a new browser session must be told again"


def test_signed_in_customers_still_see_their_own_eligibility(app, data):
    c = login(app.test_client(), "alice"); add_to_cart(c, data["alpha"])
    assert c.get("/checkout/discount-preview").get_json()["kind"] == "welcome"
    assert checkout(c).status_code == 302
    add_to_cart(c, data["alpha"])
    assert c.get("/checkout/discount-preview").get_json()["kind"] == "none"


# ================================================================ F10: deterministic coupon pricing
def make_coupon(app, **over):
    with app.app_context():
        d = dict(code="SAVE20", discount_type="percent", discount_value=20, is_active=True)
        d.update(over)
        c = Coupon(**d); db.session.add(c); db.session.commit(); return c.id


def totals(app):
    with app.app_context():
        return [(o.coupon_code, float(o.discount_amount), float(o.total_amount)) for o in Order.query.order_by(Order.id).all()]


@pytest.mark.parametrize("breaker", ["exhausted", "deactivated", "expired", "deleted"])
def test_a_coupon_that_stops_working_never_falls_back_to_another_discount(app, data, breaker):
    cid = make_coupon(app, max_uses=1)
    c = app.test_client(); add_to_cart(c, data["bravo"], 2)
    c.post("/checkout/apply-coupon", data={"coupon_code": "SAVE20"})
    assert c.get("/checkout/discount-preview").get_json()["kind"] == "coupon"
    with app.app_context():
        coupon = db.session.get(Coupon, cid)
        if breaker == "exhausted":
            coupon.used_count = 1
        elif breaker == "deactivated":
            coupon.is_active = False
        elif breaker == "expired":
            coupon.expires_at = datetime.utcnow() - timedelta(days=1)
        else:
            db.session.delete(coupon)
        db.session.commit()
    r = checkout(c, phone="03007770001")
    assert r.status_code == 200, "no order is placed with a different price than the customer saw"
    assert totals(app) == []
    html = r.get_data(as_text=True)
    assert "please review it and place the order again" in html
    # the coupon was dropped, so the page now shows the real, current total ...
    assert c.get("/checkout/discount-preview").get_json()["kind"] != "coupon"
    # ... and placing the order again succeeds deterministically (welcome offer applies as a normal first order)
    r2 = checkout(c, phone="03007770001")
    assert r2.status_code == 302
    assert totals(app)[0][0] == "WELCOME10"


def test_a_valid_coupon_still_prices_the_order_exactly(app, data):
    make_coupon(app)
    c = app.test_client(); add_to_cart(c, data["bravo"], 2)
    c.post("/checkout/apply-coupon", data={"coupon_code": "save20"})
    assert checkout(c, phone="03007770002").status_code == 302
    (code, discount, total), = totals(app)
    assert code == "SAVE20" and discount == 400.0 and total == 1600.0 + 200.0


def test_checkout_page_view_explains_a_dead_coupon_instead_of_swapping_discounts(app, data):
    cid = make_coupon(app, max_uses=1)
    c = app.test_client(); add_to_cart(c, data["bravo"])
    c.post("/checkout/apply-coupon", data={"coupon_code": "SAVE20"})
    with app.app_context():
        db.session.get(Coupon, cid).used_count = 1; db.session.commit()
    page = c.get("/checkout/").get_data(as_text=True)
    assert "usage limit" in page.lower()
    assert c.get("/checkout/discount-preview").get_json()["kind"] == "welcome"       # explicit, after the message
    assert "usage limit" not in c.get("/checkout/").get_data(as_text=True).lower(), "the message is shown once, then the coupon is gone"


def test_a_coupon_used_up_during_the_order_itself_still_blocks_the_order(app, data):
    make_coupon(app, max_uses=1)
    a = app.test_client(); add_to_cart(a, data["bravo"], 2); a.post("/checkout/apply-coupon", data={"coupon_code": "SAVE20"})
    b = app.test_client(); add_to_cart(b, data["bravo"], 2); b.post("/checkout/apply-coupon", data={"coupon_code": "SAVE20"})
    assert checkout(a, phone="03007770003").status_code == 302
    assert checkout(b, phone="03007770004").status_code == 200
    assert [t[0] for t in totals(app)] == ["SAVE20"]


# ================================================================ F11: scoped coupons never become global
def test_deleting_the_only_product_of_a_scoped_coupon_deactivates_it(app, data):
    with app.app_context():
        cpn = Coupon(code="ONLYALPHA", discount_type="percent", discount_value=30, is_active=True, is_public=True)
        cpn.products.append(db.session.get(Product, data["alpha"])); db.session.add(cpn); db.session.commit(); cid = cpn.id
    a = login_admin(app.test_client())
    r = a.post(f"/admin/products/{data['alpha']}/delete", follow_redirects=True)
    assert r.status_code == 200 and b"ONLYALPHA" in r.data
    with app.app_context():
        cpn = db.session.get(Coupon, cid)
        assert cpn.is_active is False and cpn.is_global is True          # empty list, but switched OFF: not usable
    c = app.test_client(); add_to_cart(c, data["bravo"], 2)
    c.post("/checkout/apply-coupon", data={"coupon_code": "ONLYALPHA"})
    assert c.get("/checkout/discount-preview").get_json()["kind"] != "coupon", "it must not discount an unrelated order"


def test_a_scoped_coupon_with_other_products_keeps_working(app, data):
    with app.app_context():
        cpn = Coupon(code="TWO", discount_type="percent", discount_value=10, is_active=True)
        cpn.products.extend([db.session.get(Product, data["alpha"]), db.session.get(Product, data["bravo"])]); db.session.add(cpn); db.session.commit(); cid = cpn.id
    a = login_admin(app.test_client())
    a.post(f"/admin/products/{data['alpha']}/delete")
    with app.app_context():
        cpn = db.session.get(Coupon, cid)
        assert cpn.is_active is True and [p.name for p in cpn.products] == ["Bravo"]


def test_global_coupons_are_not_touched_by_product_deletion(app, data):
    cid = make_coupon(app, code="GLOBAL")
    login_admin(app.test_client()).post(f"/admin/products/{data['alpha']}/delete")
    with app.app_context():
        assert db.session.get(Coupon, cid).is_active is True


def test_deactivated_stranded_coupon_never_appears_as_the_public_promo(app, data):
    with app.app_context():
        cpn = Coupon(code="PUBSCOPED", discount_type="percent", discount_value=30, is_active=True, is_public=True)
        cpn.products.append(db.session.get(Product, data["alpha"])); db.session.add(cpn); db.session.commit()
    login_admin(app.test_client()).post(f"/admin/products/{data['alpha']}/delete")
    with app.app_context():
        assert Coupon.get_public_promo() is None


# ================================================================ F12: headers + CSP-safe templates
def csp_directives(response):
    return {part.strip().split(" ", 1)[0]: part.strip().split(" ", 1)[1] if " " in part.strip() else "" for part in response.headers["Content-Security-Policy"].split(";") if part.strip()}


@pytest.mark.parametrize("path", ["/", "/shop", "/cart/", "/account/login", "/admin/login", "/about", "/checkout/", "/healthz", "/robots.txt", "/static/css/style.css", "/nope-404"])
def test_every_response_carries_the_hardening_headers(app, data, path):
    r = app.test_client().get(path)
    d = csp_directives(r)
    assert "'unsafe-inline'" not in d["script-src"] and "'unsafe-eval'" not in d["script-src"] and "'nonce-" in d["script-src"]
    assert d["default-src"] == "'self'" and d["object-src"] == "'none'" and d["frame-ancestors"] == "'none'" and d["base-uri"] == "'self'" and d["form-action"] == "'self'"
    assert "https://fonts.googleapis.com" in d["style-src"] and "https://fonts.gstatic.com" in d["font-src"]
    assert d["img-src"] == "'self' data:" and d["connect-src"] == "'self'" and d["worker-src"] == "'self'"
    assert "camera=()" in r.headers["Permissions-Policy"] and "geolocation=()" in r.headers["Permissions-Policy"]
    assert r.headers["Cross-Origin-Opener-Policy"] == "same-origin"
    assert r.headers["X-Content-Type-Options"] == "nosniff" and r.headers["X-Frame-Options"] == "DENY" and r.headers["Referrer-Policy"]


def test_the_csp_nonce_is_fresh_for_every_request_and_matches_the_inline_blocks(app, data):
    c = app.test_client()
    r1, r2 = c.get("/"), c.get("/")
    n1 = re.search(r"'nonce-([^']+)'", r1.headers["Content-Security-Policy"]).group(1)
    n2 = re.search(r"'nonce-([^']+)'", r2.headers["Content-Security-Policy"]).group(1)
    assert n1 != n2 and len(n1) >= 16
    html = r1.get_data(as_text=True)
    inline = re.findall(r"<script(?![^>]*\bsrc=)([^>]*)>", html)
    for attrs in inline:
        assert "application/ld+json" in attrs or f'nonce="{n1}"' in attrs, f"inline script without the nonce: {attrs}"
    assert f'nonce="{n1}"' in html


def test_upgrade_insecure_requests_only_when_https_is_configured(app, data, monkeypatch):
    monkeypatch.setitem(app.config, "SESSION_COOKIE_SECURE", False)
    assert "upgrade-insecure-requests" not in app.test_client().get("/").headers["Content-Security-Policy"]
    monkeypatch.setitem(app.config, "SESSION_COOKIE_SECURE", True)
    assert "upgrade-insecure-requests" in app.test_client().get("/").headers["Content-Security-Policy"]


def test_no_template_contains_an_inline_event_handler():
    offenders = []
    for path in TEMPLATES.rglob("*.html"):
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r"<[a-zA-Z][^<>]*?\son[a-z]+\s*=", text):
            offenders.append(f"{path.relative_to(TEMPLATES)}: {m.group(0)[:60]}")
    assert not offenders, offenders


def test_every_inline_script_and_style_in_the_templates_carries_the_nonce():
    bad = []
    for path in TEMPLATES.rglob("*.html"):
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r"<(script|style)\b([^>]*)>", text):
            tag, attrs = m.group(1), m.group(2)
            if tag == "script" and "src=" in attrs:
                continue
            if "application/ld+json" in attrs or "csp_nonce()" in attrs:
                continue
            bad.append(f"{path.relative_to(TEMPLATES)}: <{tag}{attrs}>")
    assert not bad, bad


def test_the_page_handlers_replaced_by_main_js_exist():
    js = (ROOT / "app" / "static" / "js" / "main.js").read_text(encoding="utf-8")
    for needle in ("data-onerror", "dataset.confirm", "[data-print]", "hide-show-next-flex", "hide-hero", "\"error\""):
        assert needle in js, needle
    for f in ("admin/categories.html", "admin/coupons.html", "admin/users.html", "admin/reviews.html", "admin/products.html"):
        assert "data-confirm=" in (TEMPLATES / f).read_text(encoding="utf-8"), f
    assert "data-print" in (TEMPLATES / "invoice.html").read_text(encoding="utf-8")


def test_confirm_messages_are_html_escaped(app, data):
    with app.app_context():
        from app.models.category import Category
        db.session.add(Category(name='Evil" onmouseover="alert(1)', slug="evil", is_active=True)); db.session.commit()
    html = login_admin(app.test_client()).get("/admin/categories").get_data(as_text=True)
    assert 'data-confirm="Delete category Evil&#34; onmouseover=&#34;alert(1)?"' in html
    assert '" onmouseover="alert(1)' not in html


def test_oauth_redirect_and_forms_are_not_blocked_by_the_policy(app, data, monkeypatch):
    monkeypatch.setitem(app.config, "GOOGLE_CLIENT_ID", "id"); monkeypatch.setitem(app.config, "GOOGLE_CLIENT_SECRET", "secret")
    r = app.test_client().get("/account/login/google")
    assert r.status_code == 302 and r.headers["Location"].startswith("https://accounts.google.com/")
    # navigation to Google is a redirect/link, which CSP form-action / connect-src do not govern
    assert "accounts.google.com" not in r.headers["Content-Security-Policy"]
    assert "/account/login/google" in app.test_client().get("/account/login").get_data(as_text=True)


# ================================================================ F13: missing assets
def test_a_product_with_the_default_placeholder_name_requests_no_image(app, data):
    with app.app_context():
        db.session.get(Product, data["alpha"]).image = "default-product.jpg"; db.session.commit()
    html = app.test_client().get("/shop").get_data(as_text=True)
    assert "default-product.jpg" not in html
    assert 'class="product-card__image-fallback" style="display:flex;"' in html      # the monogram placeholder is shown instead
    mini = app.test_client()
    mini.post("/cart/add", data={"product_id": data["alpha"], "quantity": 1}, headers={"X-Requested-With": "XMLHttpRequest"})
    assert mini.get("/cart/mini").get_json()["items"][0]["image_url"] is None


def test_a_real_product_photo_is_still_used(app, data):
    with app.app_context():
        db.session.get(Product, data["alpha"]).image = "products/photo.jpg"; db.session.commit()
    assert "images/products/photo.jpg" in app.test_client().get("/shop").get_data(as_text=True)


def test_the_default_placeholder_is_used_if_the_file_is_ever_added(app, data, monkeypatch):
    with app.app_context():
        db.session.get(Product, data["alpha"]).image = "default-product.jpg"; db.session.commit()
    monkeypatch.setattr("app.utils.assets.static_image_exists", lambda name: True)
    assert "images/default-product.jpg" in app.test_client().get("/shop").get_data(as_text=True)


def test_homepage_does_not_request_missing_category_and_story_images(app, data):
    html = app.test_client().get("/").get_data(as_text=True)
    assert "category-perfumes.jpg" not in html and "brand-story.jpg" not in html
    assert 'class="brand-story__monogram">N' in html, "the monogram placeholder takes the place of the story photo"


def test_homepage_uses_those_images_as_soon_as_they_exist(app, data, monkeypatch):
    monkeypatch.setitem(app.jinja_env.globals, "static_image_exists", lambda name: True)
    html = app.test_client().get("/").get_data(as_text=True)
    assert "images/category-perfumes.jpg" in html and "images/brand-story.jpg" in html and 'data-onerror="hide-show-next-block"' in html


def test_static_image_exists_is_safe_against_path_tricks(app):
    from app.utils.assets import static_image_exists

    with app.app_context():
        for bad in ["", "../app/config.py", "..\\app\\config.py", "/etc/passwd", "a/../../x", None]:
            assert static_image_exists(bad) is False
        assert static_image_exists("favicon.ico") is True


# ================================================================ F17: reset-db guard
@pytest.fixture
def reset_spy(app, monkeypatch):
    calls = []
    monkeypatch.setattr(db, "drop_all", lambda *a, **k: calls.append("drop"))
    monkeypatch.setattr(db, "create_all", lambda *a, **k: calls.append("create"))
    return calls


def run_reset(app, confirm="y\n"):
    from app.commands import reset_db_command

    return app.test_cli_runner().invoke(reset_db_command, input=confirm)


def test_reset_db_refuses_without_the_explicit_opt_in(app, reset_spy, monkeypatch):
    monkeypatch.delenv("ALLOW_DB_RESET", raising=False)
    r = run_reset(app)
    assert r.exit_code == 1 and "ALLOW_DB_RESET=1" in r.output and reset_spy == []


def test_reset_db_refuses_a_production_configuration(app, reset_spy, monkeypatch):
    monkeypatch.setenv("ALLOW_DB_RESET", "1"); monkeypatch.setenv("FLASK_DEBUG", "0")   # the Flask CLI re-reads FLASK_DEBUG
    monkeypatch.setitem(app.config, "DEBUG", False); monkeypatch.setitem(app.config, "TESTING", False)
    r = run_reset(app)
    assert r.exit_code == 1 and "not a development/testing configuration" in r.output and reset_spy == []


def test_reset_db_refuses_when_flask_env_says_production(app, reset_spy, monkeypatch):
    monkeypatch.setenv("ALLOW_DB_RESET", "1"); monkeypatch.setenv("FLASK_ENV", "production")
    r = run_reset(app)
    assert r.exit_code == 1 and reset_spy == []


def test_reset_db_refuses_when_public_base_url_is_set(app, reset_spy, monkeypatch):
    monkeypatch.setenv("ALLOW_DB_RESET", "1"); monkeypatch.setitem(app.config, "PUBLIC_BASE_URL", "https://shop.example.com")
    r = run_reset(app)
    assert r.exit_code == 1 and "PUBLIC_BASE_URL" in r.output and reset_spy == []


@pytest.mark.parametrize("uri,reason", [
    ("postgresql+psycopg2://u:p@db.internal:5432/noozaib_test", "not on this machine"),
    ("postgresql+psycopg2://u:p@ep-x.neon.tech/noozaib_dev", "not on this machine"),
    ("postgresql+psycopg2://u:p@127.0.0.1:5432/noozaib", "does not end in"),
    ("postgresql+psycopg2://u:p@localhost/production", "does not end in"),
    ("postgresql+psycopg2://u:p@127.0.0.1/noozaib_test_backup", "does not end in"),
])
def test_reset_db_refuses_remote_or_production_looking_databases(app, reset_spy, monkeypatch, uri, reason):
    monkeypatch.setenv("ALLOW_DB_RESET", "1"); monkeypatch.setitem(app.config, "SQLALCHEMY_DATABASE_URI", uri)
    r = run_reset(app)
    assert r.exit_code == 1 and reason in r.output and reset_spy == []
    assert "u:p" not in r.output and "db.internal" not in r.output, "the refusal never prints the connection string"


@pytest.mark.parametrize("uri", ["sqlite:///dev.db", "sqlite:///:memory:", "postgresql+psycopg2://u:p@127.0.0.1:5433/noozaib_test", "postgresql+psycopg2://u:p@localhost/shop_dev", "postgresql+psycopg2://u:p@127.0.0.1/x_audit"])
def test_reset_db_runs_only_for_local_dev_and_test_databases(app, reset_spy, monkeypatch, uri):
    monkeypatch.setenv("ALLOW_DB_RESET", "1"); monkeypatch.setitem(app.config, "SQLALCHEMY_DATABASE_URI", uri)
    r = run_reset(app)
    assert r.exit_code == 0 and "Database reset complete" in r.output and reset_spy == ["drop", "create"]


def test_reset_db_still_asks_for_confirmation(app, reset_spy, monkeypatch):
    monkeypatch.setenv("ALLOW_DB_RESET", "1"); monkeypatch.setitem(app.config, "SQLALCHEMY_DATABASE_URI", "sqlite:///dev.db")
    r = run_reset(app, confirm="n\n")
    assert r.exit_code == 0 and "Cancelled" in r.output and reset_spy == []


def test_refusal_lists_every_reason_at_once(app, monkeypatch):
    from app.commands import destructive_db_refusal

    monkeypatch.delenv("ALLOW_DB_RESET", raising=False); monkeypatch.setitem(app.config, "DEBUG", False); monkeypatch.setitem(app.config, "TESTING", False)
    monkeypatch.setitem(app.config, "PUBLIC_BASE_URL", "https://x.example.com"); monkeypatch.setitem(app.config, "SQLALCHEMY_DATABASE_URI", "postgresql://u:p@db.example.com/noozaib")
    with app.app_context():
        text = destructive_db_refusal()
    for part in ("development/testing", "PUBLIC_BASE_URL", "not on this machine", "does not end in", "ALLOW_DB_RESET"):
        assert part in text
