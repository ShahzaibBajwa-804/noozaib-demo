"""
Minimal outbound email via SMTP (stdlib smtplib — no extra dependency).

Configured entirely through SMTP_* environment variables (see
app/config.py). When they're not set, `send_email()` does not pretend to
succeed: it logs only that a message was not sent (never the address, body
or any link), and the HTTP response to the visitor never reveals whether
sending worked or whether the target address exists.
"""

import smtplib
from email.message import EmailMessage

from flask import current_app


def email_configured() -> bool:
    cfg = current_app.config
    return bool(cfg.get("SMTP_HOST") and cfg.get("SMTP_USERNAME") and cfg.get("SMTP_PASSWORD"))


def send_email(to: str, subject: str, body: str) -> bool:
    """Returns True if an email was actually handed to an SMTP server,
    False if it was only logged (no credentials configured) or sending
    failed. Callers must not let this return value change what they show
    the visitor — see the account-enumeration note in account.py."""
    if not email_configured():
        # Never log the recipient or the body: bodies carry one-time login/
        # verification links, which must not end up in log files.
        current_app.logger.info("[email not configured] message not sent. Subject: %s", subject)
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = current_app.config["SMTP_FROM_EMAIL"]
    msg["To"] = to
    msg.set_content(body)

    try:
        with smtplib.SMTP(current_app.config["SMTP_HOST"], current_app.config["SMTP_PORT"], timeout=10) as server:
            if current_app.config["SMTP_USE_TLS"]:
                server.starttls()
            server.login(current_app.config["SMTP_USERNAME"], current_app.config["SMTP_PASSWORD"])
            server.send_message(msg)
        return True
    except (smtplib.SMTPException, OSError) as exc:
        current_app.logger.warning("Failed to send email (%s). Subject: %s", type(exc).__name__, subject)
        return False
