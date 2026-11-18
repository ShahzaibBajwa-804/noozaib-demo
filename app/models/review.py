from datetime import datetime

from app.extensions import db


class Review(db.Model):
    """
    A customer product review.

    Restricted to "verified purchase" reviews: a customer may only review a
    product they have an actual delivered/placed order for (enforced in the
    route, not here). One review per customer per product.
    """

    __tablename__ = "reviews"
    __table_args__ = (db.UniqueConstraint("product_id", "user_id", name="uq_review_product_user"),)

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="CASCADE"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)

    # Snapshot of the reviewer's name at time of posting, so it still reads
    # sensibly even if the account is later renamed or removed.
    customer_name = db.Column(db.String(150), nullable=False)

    rating = db.Column(db.Integer, nullable=False)  # 1-5
    comment = db.Column(db.Text, nullable=True)

    is_approved = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    product = db.relationship("Product", backref=db.backref("reviews", lazy="dynamic", cascade="all, delete-orphan"))

    def __repr__(self):
        return f"<Review {self.rating}\u2605 on product #{self.product_id}>"
