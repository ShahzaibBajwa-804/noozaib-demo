"""
Custom Flask CLI commands.

Usage (from the project root, with the virtual environment active):

    flask init-db          # create all tables
    flask seed-db           # insert sample categories & products
    flask create-admin      # create the initial admin account from .env
    flask reset-db          # drop + recreate tables (destructive, dev only)
"""

import os

import click
from flask import current_app
from flask.cli import with_appcontext

from app.extensions import db


@click.command("init-db")
@with_appcontext
def init_db_command():
    """Create database tables if they do not already exist."""
    db.create_all()
    click.echo("Database tables created (or already existed).")


LOCAL_DB_HOSTS = {"", "localhost", "127.0.0.1", "::1"}


def destructive_db_refusal():
    """Why `reset-db` must NOT run here, or None when it is safe. Every condition must hold:

      * a development/testing configuration (never ProductionConfig / FLASK_ENV=production);
      * no PUBLIC_BASE_URL (that setting only exists on deployed sites);
      * the database is SQLite, or PostgreSQL on this very machine, and (for PostgreSQL) its name
        ends in _dev, _test or _audit - a database called `noozaib` is never reset;
      * the operator opted in explicitly with ALLOW_DB_RESET=1.
    """
    from sqlalchemy.engine import make_url

    cfg = current_app.config
    reasons = []
    if os.environ.get("FLASK_ENV", "").strip().lower() == "production" or not (cfg.get("DEBUG") or cfg.get("TESTING")):
        reasons.append("this is not a development/testing configuration")
    if cfg.get("PUBLIC_BASE_URL"):
        reasons.append("PUBLIC_BASE_URL is set (this looks like a deployed site)")
    url = make_url(str(cfg.get("SQLALCHEMY_DATABASE_URI", "")))
    if url.get_backend_name() != "sqlite":
        if (url.host or "") not in LOCAL_DB_HOSTS:
            reasons.append("the database is not on this machine")
        name = (url.database or "").lower()
        if not name.endswith(("_dev", "_test", "_audit")):
            reasons.append("the database name does not end in _dev, _test or _audit")
    if os.environ.get("ALLOW_DB_RESET") != "1":
        reasons.append("ALLOW_DB_RESET=1 is not set")
    return "; ".join(reasons) if reasons else None


@click.command("reset-db")
@with_appcontext
def reset_db_command():
    """Drop and recreate all tables. Destructive - development/test databases only (guarded)."""
    refusal = destructive_db_refusal()
    if refusal:
        click.echo("REFUSED: reset-db would DELETE ALL DATA and is blocked here: " + refusal + ".", err=True)
        raise SystemExit(1)
    if not click.confirm("This will DELETE all data in the development database. Continue?"):
        click.echo("Cancelled.")
        return
    db.drop_all()
    db.create_all()
    click.echo("Database reset complete.")


@click.command("seed-db")
@with_appcontext
def seed_db_command():
    """Insert sample categories and products for NOOZAIB FRAGRANCES."""
    from app.seed_data import run_seed

    run_seed()
    click.echo("Sample data seeded successfully.")


@click.command("create-admin")
@with_appcontext
def create_admin_command():
    """Create the initial admin account using ADMIN_* values from .env."""
    from app.models.user import User

    username = current_app.config["ADMIN_USERNAME"]
    email = current_app.config["ADMIN_EMAIL"]
    password = current_app.config["ADMIN_PASSWORD"]

    if not password:
        click.echo(
            "ERROR: ADMIN_PASSWORD is not set. Add it to your .env file first."
        )
        return

    existing = User.query.filter(
        (User.username == username) | (User.email == email)
    ).first()
    if existing:
        click.echo(f"Admin account already exists: {existing.username} ({existing.email})")
        return

    admin = User(username=username, email=email, is_admin=True)
    admin.set_password(password)
    db.session.add(admin)
    db.session.commit()
    click.echo(f"Admin account created: {username} / {email}")


@click.command("upgrade-db")
@with_appcontext
def upgrade_db_command():
    """
    Lightweight, additive schema upgrade for SQLite (no full migration
    framework in this project). Adds any newly introduced nullable columns
    to existing tables without touching existing data. Safe to re-run.
    """
    engine = db.engine

    if engine.dialect.name != "sqlite":
        # The additive ALTERs below use SQLite PRAGMAs. A fresh PostgreSQL
        # database gets the complete current schema from db.create_all().
        db.create_all()
        click.echo("Non-SQLite database: schema created via create_all(); no column upgrades needed.")
        return

    def column_exists(table, column):
        with engine.connect() as conn:
            rows = conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
            return any(row[1] == column for row in rows)

    additions = [
        ("orders", "user_id", "INTEGER REFERENCES users(id)"),
        ("users", "phone", "VARCHAR(30)"),
        ("orders", "subtotal_amount", "NUMERIC(10, 2)"),
        ("orders", "discount_amount", "NUMERIC(10, 2) DEFAULT 0"),
        ("orders", "coupon_code", "VARCHAR(40)"),
        ("coupons", "is_public", "BOOLEAN DEFAULT 0"),
        # Phase 6 — premium storefront: optional fragrance-profile fields.
        ("products", "longevity", "VARCHAR(100)"),
        ("products", "projection", "VARCHAR(100)"),
        ("products", "occasion", "VARCHAR(150)"),
        # Phase 7 — optional merchandising SKU and size-variant linking.
        # Both nullable; NULL for every existing product until an admin sets
        # them, so adding these columns changes nothing about how any
        # current product displays. Note: SQLite's ALTER TABLE ADD COLUMN
        # can't attach a UNIQUE constraint retroactively, so on a database
        # upgraded via this command `sku` is only unique in practice because
        # the admin form checks for duplicates before saving (same pattern
        # as product slugs and coupon codes elsewhere in this file/admin.py)
        # — a brand-new database created fresh via `flask init-db` gets the
        # real DB-level constraint from the model.
        ("products", "sku", "VARCHAR(60)"),
        ("products", "variant_group", "VARCHAR(120)"),
        # Phase 9 — admin user management. DEFAULT 1 so every existing
        # account (including whoever is currently able to log in) comes
        # back active; nobody is locked out by this column appearing.
        ("users", "is_active", "BOOLEAN DEFAULT 1"),
        # Phase 12 — free-delivery threshold (now Rs. 3,000; see utils/delivery.py). DEFAULT 0 so every
        # historical order (placed back when delivery was always free)
        # keeps showing Rs. 0 delivery, which is exactly what it charged.
        ("orders", "delivery_fee", "NUMERIC(10, 2) DEFAULT 0"),
        # Phase 14 — WhatsApp is required going forward (order confirmation
        # / customer contact); nullable columns so existing rows need no
        # backfill and remain valid as-is.
        ("orders", "whatsapp_number", "VARCHAR(30)"),
        ("users", "whatsapp_number", "VARCHAR(30)"),
        # Bilingual product/category text (Urdu); NULL falls back to English.
        ("products", "description_ur", "TEXT"),
        ("products", "short_description_ur", "VARCHAR(400)"),
        ("categories", "description_ur", "TEXT"),
        # Email-ownership proof + session revocation. DEFAULT 0 = every
        # existing account starts unverified (it keeps working with its
        # password; see docs/PRODUCTION_AUDIT.md for the account-linking rule).
        ("users", "email_verified", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("users", "email_verified_at", "DATETIME"),
        ("users", "auth_version", "INTEGER DEFAULT 0 NOT NULL"),
        ("password_reset_tokens", "purpose", "VARCHAR(16) DEFAULT 'reset' NOT NULL"),
    ]

    is_public_was_missing = not column_exists("coupons", "is_public")

    with engine.begin() as conn:
        for table, column, coltype in additions:
            if not column_exists(table, column):
                conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {coltype}")
                click.echo(f"Added column {table}.{column}")
            else:
                click.echo(f"Column {table}.{column} already exists — skipped.")

    # One-time backfill: if a NOOZAIB10 coupon was already created (by an
    # earlier version of this app, before `is_public` existed), the new
    # column will default it to non-public. Since that default is an
    # artifact of the schema change (not a deliberate admin choice — the
    # setting didn't exist yet), flag it public exactly once here. This
    # never runs again once the column already exists, so it will never
    # override an admin's later decision to un-publish it.
    if is_public_was_missing:
        from app.models.coupon import Coupon

        noozaib10 = Coupon.query.filter_by(code="NOOZAIB10").first()
        if noozaib10 and not noozaib10.is_public:
            noozaib10.is_public = True
            db.session.commit()
            click.echo("Flagged existing NOOZAIB10 coupon as publicly promotable.")

    # Also creates any brand-new tables (e.g. if a future model is added).
    db.create_all()
    click.echo("Database upgrade complete.")


@click.command("update-admin")
@with_appcontext
def update_admin_command():
    """
    Safely update the admin account's username/password (or create it if
    none exists yet) using ADMIN_USERNAME / ADMIN_PASSWORD from .env.

    Never touches products, categories, orders, or any other data. The
    password is always hashed via User.set_password (Werkzeug) — never
    stored in plain text.
    """
    from app.models.user import User

    username = current_app.config["ADMIN_USERNAME"]
    email = current_app.config["ADMIN_EMAIL"]
    password = current_app.config["ADMIN_PASSWORD"]

    if not password:
        click.echo("ERROR: ADMIN_PASSWORD is not set. Add it to your .env file first.")
        return

    # Prefer an existing admin matching the configured username; otherwise
    # fall back to whichever admin account already exists (there should
    # only ever be one in this project), so we update rather than
    # duplicate. Only creates a brand-new row if no admin exists at all.
    admin = User.query.filter_by(username=username, is_admin=True).first()
    if not admin:
        admin = User.query.filter_by(is_admin=True).first()

    if admin:
        admin.username = username
        admin.set_password(password)
        db.session.commit()
        click.echo(f"Admin credentials updated for: {admin.username}")
    else:
        admin = User(username=username, email=email, is_admin=True)
        admin.set_password(password)
        db.session.add(admin)
        db.session.commit()
        click.echo(f"Admin account created: {username} ({email})")


@click.command("apply-urdu-translations")
@with_appcontext
def apply_urdu_translations_command():
    """
    Fill the Urdu description fields of the existing catalog from
    app/seed_urdu.py. Only EMPTY Urdu fields are written (never overwrites
    an admin's text), English text is untouched, and it is safe to re-run.
    Also repairs the corrupted dash character found in three seeded English
    descriptions.
    """
    from app.models.category import Category
    from app.models.product import Product
    from app.seed_urdu import CATEGORIES_UR, PRODUCTS_UR

    changed = 0
    for product in Product.query.all():
        if product.description and "�" in product.description:
            product.description = product.description.replace(" � ", " — ").replace("�", "—")
            changed += 1
        pair = PRODUCTS_UR.get(product.slug)
        if not pair:
            continue
        short_ur, desc_ur = pair
        if not (product.short_description_ur or "").strip():
            product.short_description_ur = short_ur
            changed += 1
        if not (product.description_ur or "").strip():
            product.description_ur = desc_ur
            changed += 1
    for category in Category.query.all():
        text = CATEGORIES_UR.get(category.slug)
        if text and not (category.description_ur or "").strip():
            category.description_ur = text
            changed += 1
    db.session.commit()
    click.echo(f"Urdu translations applied ({changed} field(s) written).")


def register_commands(app):
    app.cli.add_command(apply_urdu_translations_command)
    app.cli.add_command(init_db_command)
    app.cli.add_command(reset_db_command)
    app.cli.add_command(seed_db_command)
    app.cli.add_command(create_admin_command)
    app.cli.add_command(upgrade_db_command)
    app.cli.add_command(update_admin_command)
