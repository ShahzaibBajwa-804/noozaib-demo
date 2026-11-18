from datetime import datetime

from app.extensions import db


class Category(db.Model):
    """
    Product category (e.g. Perfumes, Attar, Body Sprays).

    Designed to scale: adding a new category later (e.g. Oud, Gift Sets)
    only requires a new row, no schema change.
    """

    __tablename__ = "categories"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False, unique=True)
    slug = db.Column(db.String(120), nullable=False, unique=True, index=True)
    description = db.Column(db.Text, nullable=True)
    description_ur = db.Column(db.Text, nullable=True)
    image = db.Column(db.String(255), nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False)

    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(
        db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    products = db.relationship(
        "Product", backref="category", lazy="dynamic", cascade="all, delete-orphan"
    )

    def __repr__(self):
        return f"<Category {self.name}>"

    @property
    def display_description(self):
        from app.utils.i18n import get_locale

        if get_locale() == "ur" and self.description_ur and self.description_ur.strip():
            return self.description_ur
        return self.description

    @property
    def description_is_urdu(self):
        from app.utils.i18n import get_locale

        return get_locale() == "ur" and bool(self.description_ur and self.description_ur.strip())

    def active_products(self):
        return self.products.filter_by(is_active=True)
