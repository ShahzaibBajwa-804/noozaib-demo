"""Web Push: service worker, subscribe/unsubscribe endpoints, and sending."""

import json

from flask import Blueprint, current_app, jsonify, make_response, request, send_from_directory

from app.extensions import db, limiter
from app.models.push_subscription import PushSubscription
from app.utils.push_security import is_safe_push_endpoint

push_bp = Blueprint("push", __name__)

MAX_FIELD = 1000


@push_bp.route("/sw.js")
def service_worker():
    # Must be served from the site root so its scope covers every page.
    resp = make_response(send_from_directory(current_app.static_folder + "/js", "sw.js", mimetype="application/javascript"))
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp


def _json_body():
    """The request's JSON object, or None. Malformed, non-JSON and absurdly nested bodies
    (which raise RecursionError inside the JSON parser) all become None -> HTTP 400."""
    try:
        return request.get_json(silent=True)
    except (RecursionError, ValueError, UnicodeError):
        return None


def _valid_subscription(data) -> bool:
    if not isinstance(data, dict):
        return False
    keys = data.get("keys") or {}
    if not isinstance(keys, dict):
        return False
    endpoint = data.get("endpoint")
    return (
        # SSRF defence: only real push services, only public addresses (see push_security)
        is_safe_push_endpoint(endpoint)
        and isinstance(keys.get("p256dh"), str)
        and isinstance(keys.get("auth"), str)
        and len(keys["p256dh"]) <= 200
        and len(keys["auth"]) <= 100
    )


@push_bp.route("/push/subscribe", methods=["POST"])
@limiter.limit("20 per minute")
def subscribe():
    data = _json_body()
    if not _valid_subscription(data):
        return jsonify({"success": False}), 400

    from flask_login import current_user
    from app.utils.i18n import get_locale

    sub = PushSubscription.query.filter_by(endpoint=data["endpoint"]).first()
    if not sub:
        sub = PushSubscription(endpoint=data["endpoint"])
        db.session.add(sub)
    sub.p256dh = data["keys"]["p256dh"]
    sub.auth = data["keys"]["auth"]
    sub.locale = get_locale()
    if current_user.is_authenticated and not current_user.is_admin:
        sub.user_id = current_user.id
    db.session.commit()
    return jsonify({"success": True})


@push_bp.route("/push/unsubscribe", methods=["POST"])
@limiter.limit("20 per minute")
def unsubscribe():
    data = _json_body()
    endpoint = data.get("endpoint") if isinstance(data, dict) else None
    if isinstance(endpoint, str):
        PushSubscription.query.filter_by(endpoint=endpoint).delete()
        db.session.commit()
    return jsonify({"success": True})


def push_configured() -> bool:
    cfg = current_app.config
    return bool(cfg.get("VAPID_PUBLIC_KEY") and cfg.get("VAPID_PRIVATE_KEY"))


def send_announcement(title: str, body: str, url: str | None):
    """Send to every subscription. Returns (sent, failed). Subscriptions the
    push service reports as gone (404/410) are deleted."""
    from pywebpush import WebPushException, webpush

    payload = json.dumps({"title": title, "body": body, "url": url or "/"})
    sent = failed = 0
    for sub in PushSubscription.query.all():
        # Re-check right before sending: covers rows stored before this check existed and any
        # change in what the name resolves to. Never contact a non-public / non-push host.
        if not is_safe_push_endpoint(sub.endpoint):
            failed += 1
            db.session.delete(sub)
            current_app.logger.warning("Dropped a push subscription with a disallowed endpoint")
            continue
        try:
            webpush(
                subscription_info=sub.as_webpush_info(),
                data=payload,
                vapid_private_key=current_app.config["VAPID_PRIVATE_KEY"],
                vapid_claims={"sub": current_app.config["VAPID_SUBJECT"]},
                ttl=86400,
            )
            sent += 1
        except WebPushException as exc:
            failed += 1
            status = getattr(exc.response, "status_code", None)
            if status in (404, 410):
                db.session.delete(sub)
            else:
                current_app.logger.warning("Web push failed (status %s)", status)
        except Exception:  # network/library errors must not abort the batch
            failed += 1
            current_app.logger.warning("Web push error", exc_info=True)
    db.session.commit()
    return sent, failed
