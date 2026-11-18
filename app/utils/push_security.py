"""
SSRF defence for Web Push endpoints.

A push subscription is a URL supplied by an anonymous visitor, and the server later
POSTs to it (pywebpush) when an admin sends an announcement. Without checks a visitor
could make the server call loopback / private / cloud-metadata addresses.

Two independent layers, both enforced when a subscription is stored AND again just
before every send (the send-time check covers old rows and DNS changes):

  1. HOST ALLOWLIST - only the push services real browsers use (Google FCM, Mozilla
     autopush, Microsoft WNS, Apple). An attacker cannot put an address they control
     (or a DNS name they can re-point for rebinding) on that list.
  2. PUBLIC-ADDRESS CHECK - the name must resolve, and EVERY address it resolves to
     (IPv4 and IPv6, including IPv4-mapped IPv6) must be globally routable; loopback,
     private, link-local (incl. 169.254.169.254), CGNAT, multicast, reserved and
     unspecified ranges are refused. IP-literal hosts and odd numeric spellings
     (decimal / hex / octal) are rejected outright.

The URL itself must be https, have no credentials, use the default port and be short.
"""

import ipaddress
import socket
from urllib.parse import urlsplit

# Exact host or "*.suffix" entries.
ALLOWED_PUSH_HOSTS = (
    "fcm.googleapis.com",                 # Chrome, Edge (Chromium), Brave, Opera, Samsung Internet
    "*.push.services.mozilla.com",        # Firefox (autopush, e.g. updates.push.services.mozilla.com)
    "*.notify.windows.com",               # Windows Notification Service (legacy Edge)
    "web.push.apple.com",                 # Safari / iOS web push
    "*.push.apple.com",
)
MAX_ENDPOINT_LENGTH = 2000


def _host_allowed(host: str) -> bool:
    for entry in ALLOWED_PUSH_HOSTS:
        if entry.startswith("*."):
            if host.endswith(entry[1:]) and len(host) > len(entry) - 1:
                return True
        elif host == entry:
            return True
    return False


def _is_public(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    # is_global is False for private, loopback, link-local, CGNAT (100.64/10), reserved,
    # multicast, unspecified and documentation ranges.
    return ip.is_global and not (ip.is_multicast or ip.is_loopback or ip.is_link_local or ip.is_private
                                 or ip.is_reserved or ip.is_unspecified)


def resolves_only_to_public_addresses(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError):
        return False
    addrs = {info[4][0] for info in infos}
    return bool(addrs) and all(_is_public(a) for a in addrs)


def is_safe_push_endpoint(endpoint) -> bool:
    """True only for a well-formed https URL on an allowed push host that resolves
    exclusively to public addresses. Never raises."""
    try:
        if not isinstance(endpoint, str) or not endpoint or len(endpoint) > MAX_ENDPOINT_LENGTH:
            return False
        if endpoint != endpoint.strip() or any(ord(c) < 33 or ord(c) > 126 for c in endpoint):
            return False                      # whitespace, control or non-ASCII characters
        parts = urlsplit(endpoint)
        if parts.scheme != "https" or parts.username is not None or parts.password is not None:
            return False
        if "@" in parts.netloc or "\\" in endpoint:
            return False
        try:
            port = parts.port
        except ValueError:
            return False
        if port not in (None, 443):
            return False
        host = (parts.hostname or "").lower()
        if not host or host.endswith(".") or host.startswith(".") or ".." in host:
            return False
        try:
            ipaddress.ip_address(host)
            return False                      # IP literal (v4 / v6)
        except ValueError:
            pass
        if not all(c.isalnum() or c in ".-" for c in host) or host.replace(".", "").isdigit():
            return False                      # also catches 2130706433, 0x7f000001 style hosts
        if not _host_allowed(host):
            return False
        return resolves_only_to_public_addresses(host)
    except Exception:
        return False
