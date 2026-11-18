from datetime import datetime

from app.extensions import db

# Single source of truth for the gender/collection rule, shared by the
# admin form validation and the customer-facing shop/category filters.
# Women's Attar is not a valid combination for this catalog; enforced
# server-side wherever a product is created/edited or a collection is
# filtered — never only hidden in the UI.
PRODUCT_GENDERS = ("Men", "Women", "Unisex")
WOMENS_DISALLOWED_CATEGORY_SLUGS = {"attar"}


class Product(db.Model):
    """A single fragrance product."""

    __tablename__ = "products"

    id = db.Column(db.Integer, primary_key=True)

    name = db.Column(db.String(150), nullable=False)
    slug = db.Column(db.String(180), nullable=False, unique=True, index=True)

    description = db.Column(db.Text, nullable=True)
    short_description = db.Column(db.String(300), nullable=True)
    # Optional Urdu versions of the customer-facing text. NULL/blank falls
    # back to the English text (see the display_* properties below), so
    # products without a translation keep rendering exactly as before.
    description_ur = db.Column(db.Text, nullable=True)
    short_description_ur = db.Column(db.String(400), nullable=True)
    sku = db.Column(db.String(60), nullable=True, unique=True)

    price = db.Column(db.Numeric(10, 2), nullable=False)
    compare_price = db.Column(db.Numeric(10, 2), nullable=True)  # "was" price for discounts

    category_id = db.Column(
        db.Integer, db.ForeignKey("categories.id", ondelete="CASCADE"), nullable=False
    )

    stock = db.Column(db.Integer, default=0, nullable=False)
    size = db.Column(db.String(50), nullable=True)  # e.g. "50ml", "100ml", "12ml Attar"
    gender = db.Column(db.String(20), default="Men", nullable=False)  # Men / Women / Unisex

    fragrance_type = db.Column(db.String(50), nullable=True)  # e.g. Woody, Oriental, Fresh
    top_notes = db.Column(db.String(255), nullable=True)
    middle_notes = db.Column(db.String(255), nullable=True)
    base_notes = db.Column(db.String(255), nullable=True)

    # Optional fragrance-profile fields for the premium product page. Admin-
    # managed free text; left blank until an admin fills them in — templates
    # never invent a value when these are empty (see product_detail.html).
    longevity = db.Column(db.String(100), nullable=True)  # e.g. "8-10 hours"
    projection = db.Column(db.String(100), nullable=True)  # e.g. "Moderate to Strong"
    occasion = db.Column(db.String(150), nullable=True)  # comma-separated, e.g. "Evening, Formal"

    # Phase 7 — lightweight size-variant linking. Deliberately NOT a parent/child
    # FK: two or more products that are the same fragrance at different sizes
    # simply share the same variant_group string (admin-set, e.g. "noozaib-noir").
    # NULL for every product until an admin opts a product into a group, so this
    # is a no-op for all existing data — nothing is linked, merged, or migrated.
    # See Product.size_variants below for how the product page uses this.
    variant_group = db.Column(db.String(120), nullable=True, index=True)

    image = db.Column(db.String(255), nullable=True)

    is_featured = db.Column(db.Boolean, default=False, nullable=False)
    is_new = db.Column(db.Boolean, default=False, nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False)

    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(
        db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    order_items = db.relationship("OrderItem", backref="product", lazy="dynamic")

    def __repr__(self):
        return f"<Product {self.name}>"

    @staticmethod
    def card_load_options():
        """Loader options for any query that renders product cards: the category and the
        gallery are fetched with the list (2 extra queries in total) instead of 1-2 queries
        PER card (the N+1 behind /shop's 29 queries for 12 products)."""
        from sqlalchemy.orm import joinedload, selectinload

        return (joinedload(Product.category), selectinload(Product.gallery_images))

    @staticmethod
    def _localized(english, urdu):
        from app.utils.i18n import get_locale

        if get_locale() == "ur" and urdu and urdu.strip():
            return urdu
        return english

    @property
    def display_description(self):
        return self._localized(self.description, self.description_ur)

    @property
    def display_short_description(self):
        return self._localized(self.short_description, self.short_description_ur)

    @property
    def description_is_urdu(self):
        from app.utils.i18n import get_locale

        return get_locale() == "ur" and bool(self.description_ur and self.description_ur.strip())

    @property
    def short_description_is_urdu(self):
        from app.utils.i18n import get_locale

        return get_locale() == "ur" and bool(self.short_description_ur and self.short_description_ur.strip())

    @property
    def in_stock(self):
        return self.stock > 0

    @property
    def is_low_stock(self):
        return 0 < self.stock <= 5

    @property
    def active_coupon(self):
        """The best active, public, product-specific coupon assigned to
        this product, or None if none is assigned — see
        Coupon.get_promo_for_product. Never returns a global/site-wide
        coupon; those are surfaced separately (see Coupon.get_public_promo)
        and never implied to apply to a specific product's card/detail
        page unless actually assigned to it."""
        from app.models.coupon import Coupon

        if "_promo_cache" in self.__dict__:          # filled for a whole page by Coupon.preload_promos()
            return self.__dict__["_promo_cache"]
        return Coupon.get_promo_for_product(self)

    @property
    def is_on_sale(self):
        return bool(self.compare_price and self.compare_price > self.price)

    @property
    def discount_percent(self):
        if not self.is_on_sale:
            return 0
        return round((1 - (float(self.price) / float(self.compare_price))) * 100)

    @property
    def display_image(self):
        """The cover image to ask the browser for, or None to show the monogram placeholder.
        New products are saved with the placeholder name "default-product.jpg"; when that file
        does not exist there is nothing to load (no 404 per card)."""
        from app.utils.assets import DEFAULT_PRODUCT_IMAGE, static_image_exists

        if not self.image:
            return None
        if self.image == DEFAULT_PRODUCT_IMAGE and not static_image_exists(self.image):
            return None
        return self.image

    @property
    def gallery(self):
        """Primary image first, then any additional gallery images, as a
        list of relative static/images paths. Never empty-list — falls back
        to [None] so templates can still render the monogram placeholder."""
        cover = self.display_image
        images = [cover] if cover else []
        images.extend(img.image for img in self.gallery_images)
        return images or [None]

    @property
    def occasion_tags(self):
        if not self.occasion:
            return []
        return [tag.strip() for tag in self.occasion.split(",") if tag.strip()]

    # Store identity vs. packaging identity: the storefront brand is
    # "NOOZAIB FRAGRANCES", but each product line is packaged/labeled with
    # its own category-specific name — this maps a product to that label
    # for use anywhere packaging-level branding is shown (e.g. structured
    # data), without ever renaming the store itself.
    PACKAGING_BRAND_NAMES = {
        "Perfumes": "NOOZAIB PERFUMES",
        "Attar": "NOOZAIB ATTARS",
        "Body Sprays": "NOOZAIB BODY SPRAY",
    }

    @property
    def packaging_brand_name(self):
        category_name = self.category.name if self.category else None
        return self.PACKAGING_BRAND_NAMES.get(category_name, "NOOZAIB FRAGRANCES")

    @property
    def size_variants(self):
        """Other active, in-stock-or-not products sharing this product's
        variant_group (including itself), ordered by price. Empty list when
        variant_group is unset — which is every product until an admin
        explicitly links two or more as the same fragrance at different
        sizes. Never inferred automatically from name/size alone."""
        if not self.variant_group:
            return []
        return (
            Product.query.filter(
                Product.variant_group == self.variant_group,
                Product.is_active.is_(True),
            )
            .order_by(Product.price.asc())
            .all()
        )

    @property
    def approved_reviews(self):
        return self.reviews.filter_by(is_approved=True).order_by(db.desc("created_at"))

    @property
    def review_count(self):
        return self.approved_reviews.count()

    @property
    def average_rating(self):
        reviews = self.approved_reviews.all()
        if not reviews:
            return 0
        return round(sum(r.rating for r in reviews) / len(reviews), 1)
