"""
Google sign-in integration (customer accounts only).

Stays entirely inert (button visible, but the route flashes a clear
message and returns the visitor to the login page) until real credentials
are present in .env. Nothing here ever hardcodes a client secret;
everything comes from current_app.config, which itself only reads from
environment variables (see app/config.py).

A genuine, working OAuth 2.0 authorization-code flow using only the
standard library (urllib) — no extra dependency required.
"""

import json
import secrets
import urllib.error
import urllib.parse
import urllib.request

from flask import current_app, session

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"


def google_enabled() -> bool:
    return bool(current_app.config.get("GOOGLE_CLIENT_ID") and current_app.config.get("GOOGLE_CLIENT_SECRET"))


def build_google_auth_url(redirect_uri: str) -> str:
    state = secrets.token_urlsafe(24)
    session["oauth_state"] = state
    params = {
        "client_id": current_app.config["GOOGLE_CLIENT_ID"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "prompt": "select_account",
    }
    return f"{GOOGLE_AUTH_URL}?{urllib.parse.urlencode(params)}"


def exchange_google_code(code: str, redirect_uri: str) -> dict | None:
    """Exchanges an authorization code for the user's Google profile
    (email, name). Returns None on any failure — callers fall back to
    flashing a generic error rather than ever trusting a partial result."""
    data = urllib.parse.urlencode({
        "code": code,
        "client_id": current_app.config["GOOGLE_CLIENT_ID"],
        "client_secret": current_app.config["GOOGLE_CLIENT_SECRET"],
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }).encode()

    try:
        req = urllib.request.Request(GOOGLE_TOKEN_URL, data=data, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            token_data = json.loads(resp.read().decode())

        access_token = token_data.get("access_token")
        if not access_token:
            return None

        userinfo_req = urllib.request.Request(
            GOOGLE_USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"}
        )
        with urllib.request.urlopen(userinfo_req, timeout=10) as resp:
            profile = json.loads(resp.read().decode())

        if not profile.get("email"):
            return None
        # Google reports whether it has verified the address. Callers MUST
        # check this before trusting the email (it may otherwise be used to
        # sign in to, or take over, an account that owns that address).
        verified = profile.get("email_verified") in (True, "true", "True")
        return {
            "email": profile["email"].lower(),
            "name": profile.get("name") or profile["email"].split("@")[0],
            "email_verified": verified,
        }
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError, KeyError):
        return None
