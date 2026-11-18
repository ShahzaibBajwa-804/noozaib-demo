"""Small helpers for static images that may not exist yet (real photos are added over time)."""

import os

from flask import current_app

DEFAULT_PRODUCT_IMAGE = "default-product.jpg"


def static_image_exists(name: str) -> bool:
    """True if app/static/images/<name> is a real file. Used so templates only ask the browser
    for an image that exists (no 404 for every card) and otherwise show the monogram placeholder
    that the design already has for products without photos."""
    if not name or ".." in name or name.startswith(("/", "\\")):
        return False
    return os.path.isfile(os.path.join(current_app.static_folder, "images", name))
