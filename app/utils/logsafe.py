"""
Log-safe identifiers.

A failed login used to log the raw text the visitor typed. That text is attacker
controlled (log injection with newlines / fake log lines) and often personal data
(an email address) or even a password typed into the wrong box. We now log a short
keyed fingerprint instead: stable enough to see that the SAME identifier is being
hammered, useless for recovering the value, and impossible to use for injection.
"""

import hashlib
import hmac

from flask import current_app


def fingerprint(value) -> str:
    key = str(current_app.config.get("SECRET_KEY") or "").encode()
    text = str(value or "").strip().lower().encode("utf-8", "replace")
    return hmac.new(key, text, hashlib.sha256).hexdigest()[:10]
