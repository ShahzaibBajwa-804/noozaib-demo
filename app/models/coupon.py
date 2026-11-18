from datetime import datetime

from app.extensions import db
from app.utils.validation import is_finite_number

DISCOUNT_TYPES = ["percent", "fixed"]

# Many-to-many: which specific product(s) a coupon is promoted on. A
# coupon with NO rows here is a site-wide/global coupon (its public promo,
# if any, shows in the cart/checkout widget — see get_public_promo). A
# coupon with one or more rows here is a product-specific promotion and is
# only ever surfaced on those exact products (see get_promo_for_product) —
# never as the generic site-wide banner, and never on any other product.
coupon_products = db.Table(
    "coupon_products",
    db.Column("coupon_id", db.Integer, db.ForeignKey("coupons.id", ondelete="CASCADE"), primary_key=True),
    db.Column("product_id", db.Integer, db.ForeignKey("products.id", ondelete="CASCADE"), primary_key=True),
)


class Coupon(db.Model):
    """A discount code, redeemable at checkout."""

    __tablename__ = "coupons"

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(40), nullable=False, unique=True, index=True)

    discount_type = db.Column(db.String(10), nullable=False, default="percent")  # percent | fixed
    discount_value = db.Column(db.Numeric(10, 2), nullable=False)

    min_order_amount = db.Column(db.Numeric(10, 2), nullable=True)
    max_uses = db.Column(db.Integer, nullable=True)  # None = unlimited
    used_count = db.Column(db.Integer, nullable=False, default=0)

    expires_at = db.Column(db.DateTime, nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False)

    # Controls whether this coupon may be shown in the public storefront
    # promotion widget (announcement bar / cart / checkout). Defaults to
    # False so admin-created coupons are private (e.g. customer-specific
    # or WhatsApp-shared codes) unless explicitly opted into promotion.
    is_public = db.Column(db.Boolean, default=False, nullable=False)

    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    # Empty list = global coupon (applies/promotes site-wide, subject to
    # is_public). One or more products = a product-specific promotion,
    # shown only on those products — see get_promo_for_product.
    products = db.relationship(
        "Product", secondary=coupon_products, backref=db.backref("coupons", lazy="dynamic")
    )

    def __repr__(self):
        return f"<Coupon {self.code}>"

    @property
    def is_global(self) -> bool:
        return len(self.products) == 0

    @property
    def is_expired(self) -> bool:
        return bool(self.expires_at and self.expires_at < datetime.utcnow())

    @property
    def is_exhausted(self) -> bool:
        return bool(self.max_uses is not None and self.used_count >= self.max_uses)

    def is_valid_for(self, order_total: float) -> tuple:
        """Returns (is_valid: bool, error_message: str|None)."""
        from app.utils.i18n import t

        if not self.is_active:
            return False, t("This coupon is no longer active.")
        if not is_finite_number(self.discount_value):
            return False, t("This coupon is not valid.")
        if self.is_expired:
            return False, t("This coupon has expired.")
        if self.is_exhausted:
            return False, t("This coupon has reached its usage limit.")
        if self.min_order_amount and order_total < float(self.min_order_amount):
            return False, t("This coupon requires a minimum order of Rs. {amount}.").format(
                amount=f"{float(self.min_order_amount):,.0f}"
            )
        return True, None

    def calculate_discount(self, order_total: float) -> float:
        if not is_finite_number(self.discount_value) or not is_finite_number(order_total):
            return 0.0
        if self.discount_type == "percent":
            discount = order_total * (float(self.discount_value) / 100)
        else:
            discount = float(self.discount_value)
        return round(min(discount, order_total), 2)

    @classmethod
    def get_public_promo(cls):
        """
        Returns the single best coupon eligible for the GENERIC/site-wide
        storefront promotion (announcement bar, cart/checkout promo
        widget), or None. Never returns an inactive, expired, exhausted,
        or non-public coupon — and, critically, never returns a coupon
        that has been assigned to specific product(s): once a coupon is
        tied to product(s) it is a product-specific promotion, only ever
        shown on those products (see get_promo_for_product), never as the
        generic banner implying every product/customer qualifies.
        """
        candidates = cls.query.filter_by(is_public=True, is_active=True).order_by(cls.created_at.desc()).all()
        for coupon in candidates:
            if coupon.is_global and not coupon.is_expired and not coupon.is_exhausted:
                return coupon
        return None

    @classmethod
    def preload_promos(cls, products):
        """One query for the product-specific promo badge of EVERY product on a page.
        Same rule as get_promo_for_product (newest public, active, unexpired, not exhausted)."""
        products = list(products)
        for p in products:
            p.__dict__["_promo_cache"] = None
        ids = [p.id for p in products]
        if not ids:
            return
        rows = (
            db.session.query(coupon_products.c.product_id, cls)
            .join(cls, cls.id == coupon_products.c.coupon_id)
            .filter(coupon_products.c.product_id.in_(ids), cls.is_public.is_(True), cls.is_active.is_(True))
            .order_by(cls.created_at.desc())
            .all()
        )
        by_id = {p.id: p for p in products}
        for product_id, coupon in rows:
            product = by_id[product_id]
            if product.__dict__["_promo_cache"] is None and not coupon.is_expired and not coupon.is_exhausted:
                product.__dict__["_promo_cache"] = coupon

    @classmethod
    def get_promo_for_product(cls, product):
        """
        Returns the best active, public, product-specific coupon assigned
        to this exact product, or None. A product with no coupon assigned
        always returns None here — no generic/global coupon ever leaks
        onto a product's card or detail page through this method, and a
        coupon assigned to a different product never appears either.
        Database-driven: any coupon an admin assigns to a product (now or
        for any future product) is picked up automatically.
        """
        candidates = (
            product.coupons.filter_by(is_public=True, is_active=True)
            .order_by(cls.created_at.desc())
            .all()
        )
        for coupon in candidates:
            if not coupon.is_expired and not coupon.is_exhausted:
                return coupon
        return None
