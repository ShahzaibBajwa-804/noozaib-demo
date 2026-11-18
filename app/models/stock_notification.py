from datetime import datetime

from app.extensions import db


class StockNotification(db.Model):
    """
    A customer's request to be told when an out-of-stock product is back.

    This project has no email/SMS provider configured, so nothing here is
    sent automatically — requests are simply recorded for the admin to see
    (per product, in the admin product editor) and follow up with manually
    (e.g. via WhatsApp or email). `notified` lets an admin mark a request as
    handled once they've reached out, so the same person isn't re-contacted.
    """

    __tablename__ = "stock_notifications"
    __table_args__ = (
        db.UniqueConstraint("product_id", "email", name="uq_notify_product_email"),
    )

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(
        db.Integer, db.ForeignKey("products.id", ondelete="CASCADE"), nullable=False
    )
    email = db.Column(db.String(150), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    notified = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    product = db.relationship(
        "Product",
        backref=db.backref(
            "stock_notifications", lazy="dynamic", cascade="all, delete-orphan"
        ),
    )

    def __repr__(self):
        return f"<StockNotification {self.email} for product #{self.product_id}>"
