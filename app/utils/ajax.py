"""
Shared helper for routes that serve both a classic form-POST/redirect flow
and a JSON response for fetch()-driven progressive enhancement (mini-cart
drawer, wishlist heart, notify-me form).

Every fetch() call made from static/js/main.js explicitly sends the
X-Requested-With header, so checking for it is a reliable, zero-dependency
way to tell the two kinds of request apart — no user-agent sniffing, no new
package required.
"""

from flask import request, url_for


def wants_json_response() -> bool:
    return request.headers.get("X-Requested-With") == "XMLHttpRequest"


def safe_redirect_target(raw_url, default_endpoint: str) -> str:
    """
    Only ever redirect to a same-site, path-relative URL (e.g. '/shop').
    Rejects anything else — including the '//evil.com' and '/\\evil.com'
    scheme-relative tricks that a naive `startswith('/')` check would let
    through — so a `next=` query/form value can never send a login (or any
    other redirect) off-site.
    """
    if (
        raw_url
        and raw_url.startswith("/")
        and not raw_url.startswith("//")
        and not raw_url.startswith("/\\")
    ):
        return raw_url
    return url_for(default_endpoint)
