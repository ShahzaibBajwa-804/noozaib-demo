from datetime import datetime

from app.extensions import db


class ProductImage(db.Model):
    """
    An additional gallery image for a product, beyond its primary `image`.

    Product.image remains the primary/cover image used in listings, cart
    rows, and admin tables — completely untouched by this table. Rows here
    are purely additive extra angles/detail shots shown in the product page
    gallery, ordered by `sort_order`. A product with zero rows here still
    renders correctly (gallery falls back to just the primary image).
    """

    __tablename__ = "product_images"

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(
        db.Integer, db.ForeignKey("products.id", ondelete="CASCADE"), nullable=False
    )
    image = db.Column(db.String(255), nullable=False)
    sort_order = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    product = db.relationship(
        "Product",
        backref=db.backref(
            "gallery_images",
            order_by="ProductImage.sort_order",
            cascade="all, delete-orphan",
        ),
    )

    def __repr__(self):
        return f"<ProductImage {self.image} for product #{self.product_id}>"
