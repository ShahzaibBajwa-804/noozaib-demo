"""
Server-side input validation helpers.

Browser-side checks (type="number", maxlength) are only conveniences; every
value below is checked again here. Two rules apply to all numeric input:

  * NaN and +/-Infinity are never accepted (Python's float() happily parses
    "nan", "inf", "-Infinity" and "1e999", and PostgreSQL NUMERIC stores NaN,
    which silently turned prices and discounts into nonsense - see
    docs/PRODUCTION_AUDIT.md);
  * every value must fit its column, so an oversized value is a clean
    validation error and never a database error (HTTP 500).
"""

import math
from decimal import Decimal, InvalidOperation

# Business limits, all well inside the NUMERIC(10, 2) / INTEGER columns.
MAX_MONEY = 10_000_000          # Rs. 10,000,000 per price / discount / minimum order
MAX_COUNT = 1_000_000           # stock units / coupon uses
MAX_PASSWORD_LENGTH = 128       # keeps password hashing cheap for hostile input
MIN_PASSWORD_LENGTH = 8         # one rule for registration, reset, verification and admin forms
MAX_EMAIL_LENGTH = 150          # users.email / orders.email column size


def parse_finite_decimal(raw):
    """Returns a finite Decimal, or None if `raw` is blank or not a finite number.
    (Separate from "is it in range": see in_range.)"""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or len(text) > 40:
        return None
    try:
        value = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if not value.is_finite():
        return None
    return value


def parse_money(raw, *, minimum=Decimal("0"), allow_zero=False, maximum=MAX_MONEY):
    """Finite, in-range money amount as a float, or None when invalid.
    Rejects NaN/Infinity, scientific overflow (1e308), more than 2 decimals' worth
    of garbage, and anything outside [minimum, maximum]."""
    value = parse_finite_decimal(raw)
    if value is None:
        return None
    if value < minimum or value > Decimal(maximum):
        return None
    if value == 0 and not allow_zero:
        return None
    return float(round(value, 2))


def parse_count(raw, *, minimum=0, maximum=MAX_COUNT):
    """Whole number within [minimum, maximum], or None. Rejects "1.5", "1e3",
    "nan", "inf", digits-only strings that overflow, and anything else."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or len(text) > 12 or not text.lstrip("+-").isdigit():
        return None
    value = int(text)
    if value < minimum or value > maximum:
        return None
    return value


def normalize_email(raw):
    """Lower-cased, syntax-checked email address, or None when it is not a real address.
    Uses the email-validator package (already a dependency) WITHOUT any DNS lookup, so a
    request never waits on the network. Rejects things the old "anything@anything.x"
    pattern let through: HTML such as <b>x</b>@example.com, quoted/odd local parts,
    missing or special-use domains (localhost, .invalid, ...), whitespace, over-long values."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or len(text) > MAX_EMAIL_LENGTH or any(c in text for c in "<>\"'`\t\r\n "):
        return None
    try:
        from email_validator import EmailNotValidError, validate_email

        result = validate_email(text, check_deliverability=False, allow_quoted_local=False, allow_domain_literal=False)
    except (EmailNotValidError, ValueError):
        return None
    email = result.normalized.lower()
    return email if len(email) <= MAX_EMAIL_LENGTH else None


def is_finite_number(value) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def column_limits(model, *names):
    """{field: max length} read from the model's String columns, so the form checks
    can never drift from the schema."""
    limits = {}
    for name in names:
        length = getattr(getattr(model, name).type, "length", None)
        if length:
            limits[name] = length
    return limits


def too_long(form, limits, labels=None):
    """Names of the form fields whose value exceeds its limit."""
    labels = labels or {}
    return [labels.get(f, f.replace("_", " ")) for f, n in limits.items() if len(form.get(f, "") or "") > n]
