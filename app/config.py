"""
Application configuration.

Reads sensitive values from environment variables (loaded from a local
.env file via python-dotenv). Nothing sensitive is hardcoded here.
"""

import ipaddress
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
INSTANCE_DIR = BASE_DIR / "instance"

# Load variables from a .env file if present (does nothing in production
# environments where real environment variables are already set).
load_dotenv(BASE_DIR / ".env")


def _default_sqlite_uri() -> str:
    INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
    db_path = INSTANCE_DIR / "noozaib.db"
    return f"sqlite:///{db_path}"


def _database_uri() -> str:
    """DATABASE_URL from the environment, normalised for SQLAlchemy 2.x.
    Many hosts (Render, Heroku-style) hand out `postgres://...`, which
    SQLAlchemy 2 rejects; it needs `postgresql://`. Falls back to the
    local SQLite file when unset (development only — production
    validation requires DATABASE_URL)."""
    url = os.environ.get("DATABASE_URL")
    if not url:
        return _default_sqlite_uri()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    # Name the driver explicitly: SQLAlchemy 2.1+ changed the default driver
    # for plain "postgresql://" to psycopg (v3), which is not installed here.
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg2://" + url[len("postgresql://"):]
    return url


_DB_URI = _database_uri()
_ENGINE_OPTIONS = {} if _DB_URI.startswith("sqlite") else {
    # Drop dead connections instead of erroring after the managed DB
    # restarts/idles, and recycle before typical server-side timeouts.
    "pool_pre_ping": True,
    "pool_recycle": 280,
}

_HOST_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


def normalize_public_base_url(raw: str, *, production: bool) -> str:
    """
    Validates the canonical public ORIGIN of the site (e.g. https://shop.example.com)
    that every emailed link is built from, and returns it normalised
    (lower-case host, no trailing slash, default port removed).

    Raises ValueError (never echoing the value) if it is not a bare origin.
    Production rules: https only; a real DNS name with a TLD (no localhost, no
    IP address); no credentials, path, query or fragment; port 1-65535.
    Non-production additionally allows http and localhost/IPs for local work.
    """
    value = (raw or "").strip()
    if not value:
        raise ValueError("PUBLIC_BASE_URL is empty")
    if any(ord(c) < 33 or ord(c) > 126 for c in value):
        raise ValueError("PUBLIC_BASE_URL must be plain ASCII without spaces")
    parts = urlsplit(value)
    scheme = parts.scheme.lower()
    if scheme not in ("https", "http"):
        raise ValueError("PUBLIC_BASE_URL must start with https://")
    if production and scheme != "https":
        raise ValueError("PUBLIC_BASE_URL must use https:// in production")
    if parts.username or parts.password or "@" in parts.netloc:
        raise ValueError("PUBLIC_BASE_URL must not contain credentials")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("PUBLIC_BASE_URL must be an origin only (no path, query or fragment)")
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        raise ValueError("PUBLIC_BASE_URL has an invalid port") from None
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("PUBLIC_BASE_URL has an invalid port")
    if not host:
        raise ValueError("PUBLIC_BASE_URL has no host")
    is_ip = False
    try:
        ipaddress.ip_address(host)
        is_ip = True
    except ValueError:
        pass
    labels = host.split(".")
    if production:
        if (is_ip or host == "localhost" or len(labels) < 2
                or not all(_HOST_LABEL.match(label) for label in labels)
                or not re.fullmatch(r"[a-z]{2,63}", labels[-1])):
            raise ValueError("PUBLIC_BASE_URL must be a public DNS name such as shop.example.com")
    elif not is_ip and host != "localhost" and not all(_HOST_LABEL.match(label) for label in labels):
        raise ValueError("PUBLIC_BASE_URL has an invalid host")
    default_port = 443 if scheme == "https" else 80
    shown_host = f"[{host}]" if is_ip and ":" in host else host
    netloc = shown_host if port in (None, default_port) else f"{shown_host}:{port}"
    return f"{scheme}://{netloc}"


def parse_allowed_hosts(raw: str) -> list:
    """ALLOWED_HOSTS: comma-separated bare host names (no scheme, port or path)."""
    hosts = []
    for item in (raw or "").split(","):
        item = item.strip().lower()
        if not item:
            continue
        if not re.fullmatch(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?", item) or ".." in item:
            raise ValueError("ALLOWED_HOSTS must be a comma-separated list of bare host names")
        hosts.append(item)
    return hosts


class Config:
    """Base configuration shared by all environments."""

    # No insecure fallback: ProductionConfig.validate() below refuses to
    # start if this is still empty. DevelopmentConfig/TestingConfig supply
    # their own safe local-only default so `python run.py` keeps working
    # without a .env file.
    SECRET_KEY = os.environ.get("SECRET_KEY", "")

    SQLALCHEMY_DATABASE_URI = _DB_URI
    SQLALCHEMY_ENGINE_OPTIONS = _ENGINE_OPTIONS
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Set TRUST_PROXY=1 when running behind a reverse proxy / platform load
    # balancer (Render, Nginx, Cloudflare...) so Flask sees the real
    # scheme/host from X-Forwarded-* headers. Required for correct https
    # URLs in url_for(_external=True): the Google OAuth redirect URI,
    # sitemap.xml, canonical and og: tags. Off by default so local
    # development and direct access are unaffected.
    TRUST_PROXY = os.environ.get("TRUST_PROXY", "0") == "1"

    # Canonical public origin of the site. EVERY emailed link (email
    # verification, password reset) and the Google redirect URI is built from
    # this value - never from the request's Host / X-Forwarded-Host, which a
    # client controls. Required (and validated) in production; optional in
    # local development, where links fall back to the request host.
    PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").strip()
    # Extra host names the app may be reached under in production (platform
    # health checks, the platform's own *.onrender.com name, ...). Requests
    # whose Host is neither the PUBLIC_BASE_URL host nor listed here get HTTP 400.
    ALLOWED_HOSTS_EXTRA = os.environ.get("ALLOWED_HOSTS", "").strip()
    PREFERRED_URL_SCHEME = "http"

    # Session / cookie security
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    REMEMBER_COOKIE_HTTPONLY = True

    # CSRF (Flask-WTF)
    WTF_CSRF_ENABLED = True

    # Rate limiting. The default storage is IN MEMORY: counters live inside one worker process and
    # reset when it restarts, so with several workers/instances each one counts separately and the
    # real limit is (limit x processes). That is fine for ONE gunicorn/waitress process (the current
    # Procfile); behind more than one, point this at a shared store (for example
    # RATELIMIT_STORAGE_URI=redis://...; the `redis` package is in requirements.txt) - see DEPLOYMENT.md.
    RATELIMIT_STORAGE_URI = os.environ.get("RATELIMIT_STORAGE_URI", "memory://")
    RATELIMIT_HEADERS_ENABLED = True       # Retry-After / X-RateLimit-* on 429 and normal responses
    # If the shared store (Redis) is unreachable, keep limiting with per-process in-memory counters
    # instead of failing open (no limits) or turning every request into a 500. Harmless with memory://.
    RATELIMIT_IN_MEMORY_FALLBACK_ENABLED = True

    # Largest request body accepted (a product image is capped at 2 MB; a gallery upload
    # carries a handful of them). Bigger bodies get HTTP 413 before they are read.
    MAX_CONTENT_LENGTH = 20 * 1024 * 1024

    # Store first-party admin bootstrap credentials (used only by the
    # `flask create-admin` CLI command, never exposed to the frontend).
    ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
    ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "admin@noozaibperfumes.com")
    ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")

    SITE_NAME = "NOOZAIB FRAGRANCES"
    SITE_TAGLINE = "Premium Fragrances, Crafted for the Modern Pakistani Man"
    CURRENCY_SYMBOL = "Rs."

    # WhatsApp contact number used by the floating WhatsApp button and the
    # "Ask about this fragrance" link on product pages. Digits only, with
    # country code, no leading "+" or spaces (e.g. "923001234567" for a
    # Pakistani mobile number). Change this in .env — never hardcode it
    # in templates.
    WHATSAPP_NUMBER = os.environ.get("WHATSAPP_NUMBER", "923001234567")

    # --- OAuth (Google) sign-in ------------------------------------------
    # Unset by default: the site works normally with username/password
    # only, and the login page simply shows Google sign-in as unavailable
    # until real credentials are added to .env. Never hardcode secrets
    # here (documented again next to where these are consumed in
    # app/routes/account.py / app/utils/oauth.py).
    GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")
    GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "")

    # --- Web Push (browser notifications) ---------------------------------
    # VAPID keypair identifying this site to browser push services. The
    # PUBLIC key is sent to browsers; the PRIVATE key stays on the server
    # (env only, never in templates/JS). When unset, the notification
    # prompt is simply not shown and the admin send page explains why.
    VAPID_PUBLIC_KEY = os.environ.get("VAPID_PUBLIC_KEY", "")
    VAPID_PRIVATE_KEY = os.environ.get("VAPID_PRIVATE_KEY", "")
    VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT", "mailto:admin@noozaibfragrances.com")

    # --- Outbound email (password reset) --------------------------------
    # Unset by default: standard SMTP settings, e.g. an app password for
    # Gmail/SendGrid/Mailgun's SMTP relay. When unset, password-reset
    # emails aren't actually sent — see app/utils/email.py, which logs the
    # reset link server-side instead of silently pretending to succeed.
    SMTP_HOST = os.environ.get("SMTP_HOST", "")
    SMTP_PORT = int(os.environ.get("SMTP_PORT", "587") or 587)
    SMTP_USERNAME = os.environ.get("SMTP_USERNAME", "")
    SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
    SMTP_USE_TLS = os.environ.get("SMTP_USE_TLS", "true").lower() != "false"
    SMTP_FROM_EMAIL = os.environ.get("SMTP_FROM_EMAIL", "no-reply@noozaibfragrances.com")


class DevelopmentConfig(Config):
    DEBUG = True
    SESSION_COOKIE_SECURE = False
    # Local-only convenience default so `python run.py` works out of the
    # box without a .env file. Never used in ProductionConfig.
    SECRET_KEY = os.environ.get("SECRET_KEY") or "dev-only-insecure-key-change-me"


class ProductionConfig(Config):
    DEBUG = False
    SESSION_COOKIE_SECURE = True  # requires HTTPS in production
    PREFERRED_URL_SCHEME = "https"

    @staticmethod
    def validate():
        """
        Refuses to start the app in production if required secrets are
        missing, instead of silently falling back to an insecure default
        or running with a broken configuration. Called once from
        wsgi.py before the app object is handed to the production server.
        """
        missing = []
        if not os.environ.get("SECRET_KEY"):
            missing.append("SECRET_KEY")
        if not os.environ.get("DATABASE_URL"):
            missing.append("DATABASE_URL")
        if not os.environ.get("PUBLIC_BASE_URL"):
            missing.append("PUBLIC_BASE_URL")
        if missing:
            raise RuntimeError(
                "Refusing to start in production: missing required environment "
                f"variable(s): {', '.join(missing)}. Set them (e.g. in the "
                "hosting platform's environment settings) before starting the "
                "production server."
            )
        try:
            normalize_public_base_url(os.environ.get("PUBLIC_BASE_URL", ""), production=True)
            parse_allowed_hosts(os.environ.get("ALLOWED_HOSTS", ""))
        except ValueError as exc:
            raise RuntimeError(f"Refusing to start in production: invalid configuration - {exc}.") from None


class TestingConfig(Config):
    TESTING = True
    SECRET_KEY = os.environ.get("SECRET_KEY") or "testing-only-key"
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    WTF_CSRF_ENABLED = False


config_by_name = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
    "default": DevelopmentConfig,
}


def get_config(name: str | None = None):
    name = name or os.environ.get("FLASK_ENV", "development")
    return config_by_name.get(name, DevelopmentConfig)
