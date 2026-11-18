from datetime import datetime

from app.extensions import db


class WishlistItem(db.Model):
    """
    A product a registered customer has saved for later.

    Deliberately account-only (no guest/session wishlist) to avoid the
    complexity of merging a session-based list into an account at login —
    guests are simply prompted to log in when they try to save a product.
    """

    __tablename__ = "wishlist_items"
    __table_args__ = (
        db.UniqueConstraint("user_id", "product_id", name="uq_wishlist_user_product"),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    product_id = db.Column(
        db.Integer, db.ForeignKey("products.id", ondelete="CASCADE"), nullable=False
    )
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    user = db.relationship(
        "User", backref=db.backref("wishlist_items", lazy="dynamic", cascade="all, delete-orphan")
    )
    product = db.relationship("Product")

    def __repr__(self):
        return f"<WishlistItem user={self.user_id} product={self.product_id}>"
