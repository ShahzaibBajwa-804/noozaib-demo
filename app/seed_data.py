"""
Sample data for NOOZAIB FRAGRANCES.

Run with:  flask seed-db

This is idempotent-ish: it will not create duplicate categories/products if
they already exist (matched by slug), so it's safe to re-run.
"""

from app.extensions import db
from app.models.category import Category
from app.models.product import Product

CATEGORIES = [
    {
        "name": "Perfumes",
        "slug": "perfumes",
        "description": "Long-lasting eau de parfum blends crafted for everyday elegance and special occasions.",
    },
    {
        "name": "Attar",
        "slug": "attar",
        "description": "Alcohol-free, concentrated traditional attars with rich, deep character.",
    },
    {
        "name": "Body Sprays",
        "slug": "body-sprays",
        "description": "Light, fresh, everyday body sprays for all-day confidence.",
    },
]

PERFUMES = [
    dict(
        name="NOOZAIB Noir",
        short_description="A bold, dark woody-oriental scent for evening wear.",
        description=(
            "NOOZAIB Noir is a commanding woody-oriental fragrance built around "
            "smoky oud and warm amber. Designed for evenings and formal occasions, "
            "it leaves a confident, long-lasting trail."
        ),
        price=4499, compare_price=5499, stock=40, size="100ml",
        fragrance_type="Woody Oriental",
        top_notes="Bergamot, Black Pepper",
        middle_notes="Oud, Rose",
        base_notes="Amber, Musk, Sandalwood",
        is_featured=True, is_new=False,
    ),
    dict(
        name="NOOZAIB Royal",
        short_description="A refined, luxurious blend fit for a modern king.",
        description=(
            "NOOZAIB Royal opens with citrus freshness before settling into a "
            "regal heart of saffron and leather, finished with a smooth vanilla-musk base."
        ),
        price=4999, compare_price=None, stock=35, size="100ml",
        fragrance_type="Oriental Spicy",
        top_notes="Saffron, Bergamot",
        middle_notes="Leather, Cardamom",
        base_notes="Vanilla, Musk",
        is_featured=True, is_new=False,
    ),
    dict(
        name="NOOZAIB Sultan",
        short_description="A rich, spicy signature scent with old-world grandeur.",
        description=(
            "Inspired by the grandeur of royal courts, NOOZAIB Sultan combines "
            "warm spices with deep woods for a truly majestic character."
        ),
        price=4799, compare_price=5299, stock=30, size="100ml",
        fragrance_type="Spicy Woody",
        top_notes="Cinnamon, Orange Zest",
        middle_notes="Cedarwood, Clove",
        base_notes="Oud, Tonka Bean",
        is_featured=True, is_new=True,
    ),
    dict(
        name="NOOZAIB Black Musk",
        short_description="A dark, sensual musk fragrance with lasting power.",
        description=(
            "NOOZAIB Black Musk is an intense, skin-hugging musk fragrance with "
            "deep base notes that develop beautifully over the day."
        ),
        price=3999, compare_price=None, stock=50, size="100ml",
        fragrance_type="Musk",
        top_notes="Lavender, Bergamot",
        middle_notes="Black Musk, Iris",
        base_notes="Sandalwood, Amber",
        is_featured=False, is_new=True,
    ),
    dict(
        name="NOOZAIB Sahara",
        short_description="A warm, sun-kissed amber-vanilla fragrance.",
        description=(
            "NOOZAIB Sahara captures the warmth of desert evenings with amber, "
            "vanilla, and a touch of smoky incense."
        ),
        price=4299, compare_price=None, stock=45, size="100ml",
        fragrance_type="Amber Vanilla",
        top_notes="Cardamom, Pink Pepper",
        middle_notes="Incense, Cedarwood",
        base_notes="Amber, Vanilla",
        is_featured=False, is_new=False,
    ),
    dict(
        name="NOOZAIB Steel",
        short_description="A crisp, modern aromatic-fresh scent for daily wear.",
        description=(
            "NOOZAIB Steel is built for the modern professional — a clean, "
            "aromatic-fresh fragrance that feels sharp and put-together all day."
        ),
        price=3799, compare_price=4299, stock=60, size="100ml",
        fragrance_type="Aromatic Fresh",
        top_notes="Mint, Bergamot",
        middle_notes="Geranium, Sea Notes",
        base_notes="Vetiver, Musk",
        is_featured=False, is_new=False,
    ),
]

ATTARS = [
    dict(
        name="NOOZAIB Oudh Al Shams",
        short_description="A pure, concentrated oud attar with deep smokiness.",
        description=(
            "A traditional, alcohol-free oud attar with an intensely rich and "
            "smoky character. A little goes a long way."
        ),
        price=2999, compare_price=None, stock=25, size="12ml Attar",
        fragrance_type="Pure Oud",
        top_notes="Smoky Oud",
        middle_notes="Rose",
        base_notes="Deep Oud, Amber",
        is_featured=True, is_new=False,
    ),
    dict(
        name="NOOZAIB Musk-e-Sultan",
        short_description="A creamy white musk attar, soft and long-lasting.",
        description=(
            "Musk-e-Sultan is a smooth, creamy white musk attar with excellent "
            "longevity and a clean, comforting character."
        ),
        price=2499, compare_price=2899, stock=35, size="12ml Attar",
        fragrance_type="White Musk",
        top_notes="White Musk",
        middle_notes="Vanilla",
        base_notes="Sandalwood",
        is_featured=False, is_new=True,
    ),
    dict(
        name="NOOZAIB Zafraan Gold",
        short_description="A rich saffron-rose attar with royal character.",
        description=(
            "Zafraan Gold blends precious saffron with Taif rose for a warm, "
            "regal attar suitable for special occasions."
        ),
        price=2799, compare_price=None, stock=20, size="12ml Attar",
        fragrance_type="Saffron Floral",
        top_notes="Saffron",
        middle_notes="Taif Rose",
        base_notes="Amber",
        is_featured=False, is_new=False,
    ),
    dict(
        name="NOOZAIB Amber Nights",
        short_description="A deep amber-oud attar for cold evenings.",
        description=(
            "Amber Nights is a warm, resinous attar combining rich amber with "
            "a soft oud undertone, perfect for winter evenings."
        ),
        price=2699, compare_price=None, stock=30, size="12ml Attar",
        fragrance_type="Amber Oud",
        top_notes="Spice",
        middle_notes="Amber",
        base_notes="Oud, Benzoin",
        is_featured=False, is_new=False,
    ),
]

BODY_SPRAYS = [
    dict(
        name="NOOZAIB Fresh Active",
        short_description="A light citrus-aquatic spray for daily freshness.",
        description=(
            "NOOZAIB Fresh Active is a crisp, energizing body spray with citrus "
            "and aquatic notes — perfect for gym bags and daily refreshers."
        ),
        price=899, compare_price=1099, stock=100, size="150ml",
        fragrance_type="Citrus Aquatic",
        top_notes="Lemon, Sea Breeze",
        middle_notes="Mint",
        base_notes="Light Musk",
        is_featured=False, is_new=True,
    ),
    dict(
        name="NOOZAIB Urban Edge",
        short_description="A sharp, modern spray with a woody-spicy finish.",
        description=(
            "NOOZAIB Urban Edge is designed for everyday confidence, blending "
            "sharp spice with a smooth woody dry-down."
        ),
        price=949, compare_price=None, stock=90, size="150ml",
        fragrance_type="Woody Spicy",
        top_notes="Black Pepper",
        middle_notes="Lavender",
        base_notes="Cedarwood",
        is_featured=True, is_new=False,
    ),
    dict(
        name="NOOZAIB Ice Storm",
        short_description="A cool, icy-mint body spray for an instant refresh.",
        description=(
            "NOOZAIB Ice Storm delivers an intensely cool, minty burst that's "
            "ideal for hot days and post-workout freshness."
        ),
        price=849, compare_price=None, stock=110, size="150ml",
        fragrance_type="Fresh Aromatic",
        top_notes="Menthol, Eucalyptus",
        middle_notes="Green Notes",
        base_notes="Musk",
        is_featured=False, is_new=False,
    ),
    dict(
        name="NOOZAIB Midnight Rush",
        short_description="A bold, long-lasting spray for evenings out.",
        description=(
            "NOOZAIB Midnight Rush brings a bolder, longer-lasting character "
            "to the body spray format — great for evenings and nights out."
        ),
        price=999, compare_price=1199, stock=80, size="150ml",
        fragrance_type="Oriental Fresh",
        top_notes="Bergamot",
        middle_notes="Spice",
        base_notes="Amber, Musk",
        is_featured=False, is_new=True,
    ),
]


def _slugify(name: str) -> str:
    return name.lower().replace("&", "and").replace("'", "").replace(" ", "-")


def _get_or_create_category(data: dict) -> Category:
    category = Category.query.filter_by(slug=data["slug"]).first()
    if category:
        return category
    category = Category(**data, is_active=True)
    db.session.add(category)
    db.session.flush()
    return category


def _get_or_create_product(data: dict, category: Category) -> None:
    slug = _slugify(data["name"])
    existing = Product.query.filter_by(slug=slug).first()
    if existing:
        return

    product = Product(
        slug=slug,
        category_id=category.id,
        gender="Men",
        image="default-product.jpg",
        is_active=True,
        **data,
    )
    db.session.add(product)


def run_seed():
    category_objs = {}
    for cat_data in CATEGORIES:
        category_objs[cat_data["slug"]] = _get_or_create_category(cat_data)

    for product_data in PERFUMES:
        _get_or_create_product(product_data, category_objs["perfumes"])

    for product_data in ATTARS:
        _get_or_create_product(product_data, category_objs["attar"])

    for product_data in BODY_SPRAYS:
        _get_or_create_product(product_data, category_objs["body-sprays"])

    db.session.commit()
