"""WSGI entry point for the public demo.

Wraps the production app from wsgi.py and asks search engines not to index the
demo site. Nothing else is changed.
"""

import os

from wsgi import app


@app.after_request
def _demo_headers(response):
    if os.environ.get("DEMO_NOINDEX") == "1":
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response
