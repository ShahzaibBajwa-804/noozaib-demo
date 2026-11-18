"""
Production WSGI entry point for NOOZAIB FRAGRANCES.

Never uses Flask's development server. Always loads ProductionConfig
(DEBUG is hard-set False there — never inherited from FLASK_ENV), and
refuses to start if required secrets/config are missing, so debug mode or
a broken config can never reach production silently.

Run with a production WSGI server, e.g.:

    waitress-serve --host=0.0.0.0 --port=8000 wsgi:app

or, from Python directly:

    python wsgi.py

(gunicorn also works on Linux hosts: `gunicorn -w 4 -b 0.0.0.0:8000 wsgi:app`)
"""

from app import create_app
from app.config import ProductionConfig

ProductionConfig.validate()

app = create_app("production")

if __name__ == "__main__":
    import os

    from waitress import serve

    options = {}
    if os.environ.get("TRUST_PROXY") == "1":
        # waitress discards X-Forwarded-* headers from peers it does not
        # trust, which would leave https URLs (sitemap, canonical, Google
        # OAuth redirect) as http:// behind a TLS-terminating proxy. Only set
        # TRUST_PROXY=1 when the app is reachable ONLY through that proxy.
        options = {
            "trusted_proxy": "*",
            "trusted_proxy_headers": {"x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-forwarded-port"},
            "clear_untrusted_proxy_headers": True,
        }
    serve(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), **options)
