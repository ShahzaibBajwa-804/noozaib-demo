"""
Per-account rate-limit keys.

The IP-based limits (see app/extensions.py and the route decorators) stop one source from
hammering the site, but a distributed attacker with many IPs can still guess ONE account's
password slowly. The keys below add a second, independent budget per login identifier.
Trade-off (deliberate): someone can burn a victim's budget for a few minutes by failing logins
for that name - the victim's recovery links (password reset) are NOT affected, only the
password form, and only briefly.
"""

from flask import request

from app.utils.logsafe import fingerprint


def identifier_key(field: str):
    def key():
        return f"acct:{request.endpoint}:{fingerprint(request.form.get(field, ''))}"

    return key
