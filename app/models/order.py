from datetime import datetime

from app.extensions import db

# Simple, explicit lifecycle. Kept as plain strings (rather than
# a DB enum) so new statuses can be added later without a migration.
ORDER_STATUSES = ["pending", "confirmed", "processing", "shipped", "delivered", "cancelled"]
PAYMENT_METHODS = ["Cash on Delivery"]


class Order(db.Model):
    __tablename__ = "orders"

    id = db.Column(db.Integer, primary_key=True)

    # Optional link to a registered customer account. Nullable because
    # checkout remains guest-friendly — a logged-in customer's orders are
    # simply tagged so they can view their own order history.
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    customer_name = db.Column(db.String(150), nullable=False)
    email = db.Column(db.String(150), nullable=True)
    phone = db.Column(db.String(30), nullable=False)
    # Digits-only form of `phone`, indexed: the welcome offer looks a number up here instead of
    # scanning and normalising every order's phone on each cart / checkout view.
    phone_digits = db.Column(db.String(30), nullable=True, index=True)
    # Required at the checkout-form/route level (see checkout.py) — the
    # business needs a working WhatsApp number to confirm every order.
    # Nullable here only so historical orders placed before this field
    # existed don't need a backfill value.
    whatsapp_number = db.Column(db.String(30), nullable=True)
    address = db.Column(db.String(255), nullable=False)
    city = db.Column(db.String(100), nullable=False)
    postal_code = db.Column(db.String(20), nullable=True)
    notes = db.Column(db.Text, nullable=True)

    total_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    subtotal_amount = db.Column(db.Numeric(10, 2), nullable=True)  # pre-discount amount
    discount_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    delivery_fee = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    coupon_code = db.Column(db.String(40), nullable=True)
    payment_method = db.Column(db.String(50), nullable=False, default="Cash on Delivery")
    status = db.Column(db.String(20), nullable=False, default="pending")
    # True once a CANCELLED order's units were returned to stock (see app/utils/order_stock.py).
    stock_restored = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())

    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(
        db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    items = db.relationship(
        "OrderItem", backref="order", lazy="dynamic", cascade="all, delete-orphan"
    )

    def __repr__(self):
        return f"<Order #{self.id} - {self.customer_name}>"

    def recalculate_total(self):
        # item.subtotal can be a float (just assigned in checkout) or a
        # Decimal (re-read from the DB); mixing them in sum() raises
        # TypeError on multi-product orders, so normalise to float first.
        self.subtotal_amount = sum(float(item.subtotal) for item in self.items) or 0
        discounted = max(0, float(self.subtotal_amount) - float(self.discount_amount or 0))
        self.total_amount = discounted + float(self.delivery_fee or 0)
        return self.total_amount


class OrderItem(db.Model):
    __tablename__ = "order_items"

    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(
        db.Integer, db.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False
    )
    product_id = db.Column(
        db.Integer, db.ForeignKey("products.id", ondelete="SET NULL"), nullable=True
    )

    # Snapshot fields: kept even if the product is later edited/deleted, so
    # historical orders always display accurately.
    product_name = db.Column(db.String(150), nullable=False)
    quantity = db.Column(db.Integer, nullable=False, default=1)
    unit_price = db.Column(db.Numeric(10, 2), nullable=False)
    subtotal = db.Column(db.Numeric(10, 2), nullable=False)

    def __repr__(self):
        return f"<OrderItem {self.product_name} x{self.quantity}>"
