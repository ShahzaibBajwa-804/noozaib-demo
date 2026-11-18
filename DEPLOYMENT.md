# NOOZAIB FRAGRANCES — Deployment Guide (Phase 2)

## Architecture (chosen for current scale)
One web service (gunicorn running `wsgi:app`) + one PostgreSQL database +
one small persistent disk for uploaded product images. Render, Railway or a
small VPS all fit; the steps below use Render terms.

Why: single admin, Cash-on-Delivery, low concurrent writes. Nothing else
(Redis, queues, CDN, workers) is required yet.

## Services you create
1. Web Service from this repo (Python). Build: `pip install -r requirements.txt`.
   Start: the `Procfile` command (`gunicorn wsgi:app --workers 1 --threads 8 ...`).
   Keep ONE worker: rate-limit counters are in-memory per process.
2. PostgreSQL database (copy its *internal* connection URL).
3. Persistent disk mounted at `app/static/images/products` (product uploads).
   Without it every redeploy deletes uploaded product images.

## Environment variables (set in the host dashboard; never commit)
Required: `SECRET_KEY`, `DATABASE_URL`, `PUBLIC_BASE_URL` (https origin, see below), `FLASK_ENV=production`, `TRUST_PROXY=1`,
`ADMIN_USERNAME`, `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `WHATSAPP_NUMBER`.
Optional: `ALLOWED_HOSTS` (extra host names such as the platform's own name or a health-check host). Optional features: `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `SMTP_HOST`,
`SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_USE_TLS`, `SMTP_FROM_EMAIL`.
Generate SECRET_KEY: `python -c "import secrets; print(secrets.token_hex(32))"`.
`wsgi.py` refuses to start if SECRET_KEY or DATABASE_URL is missing; DEBUG is
always off there.

## First deploy (empty PostgreSQL)
1. Deploy. On first boot the app creates all tables (`db.create_all()`) and the
   NOOZAIB10 coupon.
2. In the host shell: `flask --app run.py create-admin` (uses ADMIN_* variables).

## Moving existing local data (SQLite -> PostgreSQL)
First run `flask db upgrade` on the (empty) PostgreSQL database, then:
Local `instance/noozaib.db` is never modified or deleted by this process.
1. Back up: copy `instance/noozaib.db` somewhere safe.
2. Dry run (shows row counts, writes nothing):
   `python scripts/migrate_sqlite_to_postgres.py "<EXTERNAL_DATABASE_URL>"`
3. If counts look right, run again with `--execute`. It aborts if the target
   already has data, copies in one transaction (rolls back on error), fixes id
   sequences and verifies counts per table.
4. Copy local `app/static/images/products/*` to the persistent disk.
   Skip step 2-3 and just `create-admin` if you prefer a fresh store.

Alternative with zero migration: keep SQLite on a persistent disk
(`DATABASE_URL=sqlite:////absolute/path/on/disk/noozaib.db`). Acceptable at
current scale, but you must back the file up yourself.

## Google OAuth (do when the domain exists)
Google Cloud Console -> Credentials -> your Web client:
- Authorized redirect URI: `https://<your-domain>/account/login/google/callback`
- Authorized JavaScript origin: `https://<your-domain>`
Keep the existing localhost entries for local development. The app builds the
callback with `url_for(_external=True)`, so `TRUST_PROXY=1` + HTTPS makes it
automatically use the production domain; nothing is hardcoded.

## Local development (unchanged)
`python run.py` — dev server, debug on, SQLite, no proxy handling.
Production-style check locally: `python wsgi.py` (waitress).

## Schema changes (migrations)
Flask-Migrate/Alembic manages the PostgreSQL schema (`migrations/`).

| Revision | What it does | Reversible |
|---|---|---|
| `137c41bc909d` | Baseline: all 14 tables | yes (drops them) |
| `d67b4f0e7c67` | `users.email_verified` (default false), `users.email_verified_at`, `users.auth_version` (default 0), `password_reset_tokens.purpose` (default `reset`) | yes (drops the 4 columns) |

- Apply on any PostgreSQL database: `flask db upgrade`; check: `flask db current`, `flask db check`.
- After changing a model: `flask db migrate -m "what changed"`, review the file in
  `migrations/versions/`, then `flask db upgrade`.
- **Always take a backup right before `flask db upgrade` in production** (`docs/BACKUP_RESTORE_RUNBOOK.md`).
- **Rollback**: `flask db downgrade` (one step) is safe for `d67b4f0e7c67` and loses only
  the verification state (every account becomes "unverified" again, sessions keep working
  because `av` is then missing = 0). If anything else is wrong, restore the pre-upgrade
  backup into a NEW database instead of repairing in place.
- Tested on a copy of the real data: upgrade -> 2 existing users unverified, auth_version 0,
  14 products intact; downgrade -> back to the baseline, data intact; re-upgrade OK.
- **SQLite development databases are not Alembic-managed.** An existing
  `instance/noozaib.db` created before this revision must be upgraded once with
  `flask upgrade-db` (additive, safe to re-run) or login/registration answer 500
  (verified on a copy: pages that do not touch users still load, `POST /account/login` fails).
  The original rollback copy of the SQLite file was deliberately NOT touched by this work.
  Prefer a local PostgreSQL so development and production share one migration path.

## Email ownership and account linking (current behaviour)
Why: registering with an address proves nothing about owning it, so an attacker could
register `victim@example.com` with a password they know and wait for the real owner to
appear (for example through Google sign-in). Rules now enforced (and tested):

1. A new account with an email starts **unverified** and the address is sent a link
   (`/account/verify-email/<token>`). The account still works with its password
   (nobody is locked out; emailless registration is unchanged).
2. **Only the mailbox owner can verify.** The link asks them to choose a NEW password;
   that replaces any earlier password, marks the email verified and bumps
   `users.auth_version`, which signs out every older session (including an attacker
   already logged in). A password reset link does the same (it also proves the mailbox).
3. **Google sign-in**: unverified Google email -> refused. Verified Google email:
   no local account -> account created already verified; local account **verified** ->
   signs in; local account **unverified** -> NOT linked and NOT logged in; a claim link
   goes to the mailbox and the owner sets a new password, then Google sign-in works.
   Admin emails and deactivated accounts are refused.
4. Links: random, only the SHA-256 hash stored, single use (consumed with one atomic
   UPDATE, so simultaneous submissions cannot both win), expiring (verify 24 h, reset
   30 min), a link of one kind never works for the other. Responses never reveal
   whether an email exists. **Throttling is a cooldown, not a hard cap:** at most one
   link per account and kind every 60 s (extra requests inside the window send nothing
   but look identical to the visitor), at most the 3 newest unused links stay valid
   (older ones are retired), the check-and-issue runs under a PostgreSQL advisory lock
   per account (simultaneous requests issue exactly one), and a link whose email could
   not be sent is deleted at once (a failed send never starts a cooldown). A stranger
   therefore cannot keep the owner out of recovery: after at most one minute the owner
   gets a fresh link. Worst-case mail volume per account is 1 per minute; per-IP limits
   (forgot-password 5/min and 20/h, login/register/reset 10/min, resend 3/h) bound one
   source. A stricter per-account budget would bring back the lock-out risk, so none is set.
5. Raw tokens, links and email addresses are never written to the app's logs. With SMTP
   unset the app logs only "message not sent" (so local testing needs SMTP or a test mailbox).
6. What the visitor is told: the anonymous *forgot password* form always answers the same
   generic sentence (sent, skipped by cooldown, failed and unknown address look identical,
   so it cannot be used to discover accounts). The one exception is a uniform "email sending
   isn't available on this server" notice shown to everybody when SMTP is not configured at all.
   Flows where the visitor owns the account (right after registering, the dashboard
   "Send confirmation link" button, and the Google-verified claim) are truthful: sent /
   "a link was sent a moment ago" / "we couldn't send the email right now" - never a false "we emailed you".

Compatibility notes: every existing account is "unverified" after the migration. Password
login keeps working. Their first Google sign-in asks for one email confirmation. Logged-in
unverified customers see a "Send confirmation link" notice on the dashboard.
Not covered: changing an email address (the app has no such feature).

**Legacy Google-created accounts.** The `users` table has no sign-up source or Google
identifier (verified in the model and migrations), so accounts created earlier through Google
cannot be told apart from password accounts, and none is marked verified by guesswork
(a missing phone number is only a weak hint: very old registrations lack it too). Their next
Google sign-in therefore goes through the one-time claim link and a new password. Options if
that is unacceptable once real customers exist (decide with the owner; not done): (a) accept
the one-time confirmation; (b) have a person review the few accounts and mark chosen ones
verified with a reviewed SQL statement; (c) add an `auth_provider` column now so every
account created from here on is recorded reliably.

## Public origin, trusted hosts and proxies
- `PUBLIC_BASE_URL` (required in production): the canonical origin, e.g. `https://shop.example.com`.
  Every emailed link and the Google redirect URI are built from it, never from the request's
  `Host` / `X-Forwarded-Host` (which a client can forge to make us email a victim a link to an
  attacker's server). Rules: https only, a public DNS name with a TLD (no localhost, no IP),
  no credentials, path, query or fragment, port 1-65535; the value is normalised
  (lower-case, trailing slash and `:443` removed). A missing or invalid value stops the app
  from starting (both in `wsgi.py` and in `create_app("production")`); the error message never
  echoes the value. In local development it is optional and links fall back to the request host.
- Trusted-host allowlist: with `PUBLIC_BASE_URL` set, any request whose Host is not that host
  or listed in `ALLOWED_HOSTS` is answered with HTTP 400 (the offending Host is not echoed).
  Flask 3.0.x (pinned) has no `TRUSTED_HOSTS` setting, so this is implemented in the app factory.
  Add the platform's own host name (e.g. `*.onrender.com` name) and any health-check host to
  `ALLOWED_HOSTS` or the platform's health checks will get 400 - **check this on staging**.
- `TRUST_PROXY=1` makes the app trust `X-Forwarded-*` (ProxyFix x_for/x_proto/x_host = 1, and
  waitress `trusted_proxy="*"`). Only set it when the app port is reachable solely through the
  proxy; otherwise clients can forge those headers (the Host allowlist and canonical links
  already neutralise forged hosts, but a forged `X-Forwarded-For` would still defeat per-IP rate limits).

## Logs and one-time tokens
The links carry a one-time token in the URL path. `Procfile` therefore uses a path-free
gunicorn access log: `--access-logformat "%(h)s %(m)s %(s)s %(b)s %(L)s"` (client, method,
status, bytes, seconds - no request line, path, query or referer). A test fails if a path
atom is ever added. **Not verifiable from code:** the hosting platform's edge/proxy/CDN request
logs, which usually record full paths. On the provider set the shortest log retention, restrict
who can read request logs, and prefer a plan/option that does not log URL paths; tokens are
single-use and expire (reset 30 min, verify 24 h), which limits but does not remove the risk.

## Browser notifications (Web Push)
Implemented: service worker (`/sw.js`), subscribe/unsubscribe endpoints, a
consent banner (~10s after load), subscription storage (`push_subscriptions`
table) and an admin page (Admin -> Notify) to send announcements.
Generate a VAPID keypair once and set it as environment variables:

    python -c "import base64; from py_vapid import Vapid; from cryptography.hazmat.primitives import serialization as s; v=Vapid(); v.generate_keys(); print('VAPID_PUBLIC_KEY='+base64.urlsafe_b64encode(v.public_key.public_bytes(s.Encoding.X962, s.PublicFormat.UncompressedPoint)).rstrip(b'=').decode()); print('VAPID_PRIVATE_KEY='+base64.urlsafe_b64encode(v.private_key.private_numbers().private_value.to_bytes(32,'big')).rstrip(b'=').decode())"

Set `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY` (secret) and `VAPID_SUBJECT`
(`mailto:you@yourdomain`) in the host dashboard. Browsers only allow push on
HTTPS (or localhost), so real delivery needs the production domain with HTTPS
(Phase 3). Sending runs inside the web request, which is fine for hundreds of
subscribers; thousands would need a background worker. Never change the keys
after people subscribe: existing subscriptions stop working.

## Testing from a phone on your Wi-Fi (Google Login)
Google rejects OAuth redirects to private IPs. For `http://<LAN-IP>:5000` it
returns: `invalid_request: device_id and device_name are required for private
IP`. This is a Google policy for web clients; there is no app-side fix.
Working options:
1. USB + Chrome remote debugging: run `adb reverse tcp:5000 tcp:5000`, then open
   `http://localhost:5000` ON THE PHONE. `localhost` is an allowed redirect.
2. Use a hostname with a public domain that points at your PC's LAN IP (for
   example a free wildcard DNS name or a hosts-file entry on a real domain you
   own), add `http://<that-host>:5000/account/login/google/callback` to the
   OAuth client's redirect URIs, and browse via that name.
Everything except Google Login works on the plain LAN address.

## Notification prompt on a phone
Browsers only enable service workers / Web Push on secure origins (HTTPS or
`localhost`). Opening `http://<LAN-IP>:5000` on a phone is NOT secure, so the
browser hides `navigator.serviceWorker` and the prompt is intentionally not
shown (the console says why). To test on a phone, use
`adb reverse tcp:5000 tcp:5000` and open `http://localhost:5000` on the phone,
or test on the HTTPS production domain. iPhone Safari additionally supports Web
Push only for sites added to the Home Screen (iOS 16.4+).

## Rate limits, headers and destructive commands (second hardening pass)
- **Rate limits are per process by default.** Flask-Limiter keeps its counters in memory
  (`RATELIMIT_STORAGE_URI=memory://`): they live inside ONE worker process and reset on restart. With
  one process (the current `Procfile`: 1 worker, 8 threads) that is exact. With several workers or
  instances each one counts separately, so the effective limit is (limit x processes) and a restart
  clears it. In that case set `RATELIMIT_STORAGE_URI` to a shared store (for example
  `redis://...`; the `redis` package is already in `requirements.txt`) - which store to use is a
  deployment decision. If Redis is unreachable at run time the app falls back to per-process counters
  (`RATELIMIT_IN_MEMORY_FALLBACK_ENABLED`) rather than failing open; a malformed or unsupported
  `RATELIMIT_STORAGE_URI` stops the app at startup with a clear error. The app logs a warning at startup when it runs
  in production with in-memory limits. On top of the per-IP limits, login has a per-account budget
  (20 attempts / 15 min per username or email, customer and admin): it slows a distributed guesser at the
  price of letting someone briefly burn a victim's *password-form* budget (password reset is unaffected).
  `Retry-After` and `X-RateLimit-*` headers are sent. The shared-store path was verified against a real Redis 8.0.5
  (local, no password, WSL2): two worker processes share one budget, the fallback takes over during an outage and the
  shared store resumes afterwards. A TLS/password URL (`rediss://:password@host:port/db`) and a managed Redis have NOT been
  tested - try one on staging first. Without Redis, several workers multiply the effective limit.
- **State-changing actions are POST + CSRF only**: `/account/logout`, `/admin/logout` and `/set-language/<locale>` answer 405
  to GET (old bookmarks to the logout URLs will show that).
- **Cache headers**: HTML, JSON and CSV responses are `no-store`; static files, `sitemap.xml` and `robots.txt` stay cacheable.
- **Stock and cancellation**: placing an order deducts stock; setting a pending/confirmed/processing order to *cancelled* returns
  it once (`orders.stock_restored`); deleting an order never touches stock; re-opening a cancelled order takes the units out again
  or is refused if stock is short. Orders cancelled before migration `a8d5e3c1b6f2` are not backfilled - correct those by hand.
- **Security headers** (every response): a Content-Security-Policy (scripts only from this site or
  carrying the per-request nonce; Google Fonts is the only third-party host; no framing; forms post to this
  site only), `Permissions-Policy` (camera, microphone, geolocation, payment, usb off), and
  `Cross-Origin-Opener-Policy: same-origin`. The templates contain no inline event handlers; new inline
  `<script>`/`<style>` blocks need `nonce="{{ csp_nonce() }}"`. Adding a new third-party script, style or image host
  means extending the policy in `create_app` (`_content_security_policy`).
- **`flask reset-db` is guarded.** It refuses unless ALL of these hold: a development/testing configuration,
  no `PUBLIC_BASE_URL`, SQLite or a PostgreSQL database on this machine whose name ends in `_dev`, `_test` or
  `_audit`, and `ALLOW_DB_RESET=1` in the environment. It never prints the connection string. Never set
  `ALLOW_DB_RESET` on a deployed host.
- **Login sessions are tracked server-side** (`auth_sessions` table): logout revokes that browser only; a password
  change signs out every device. Migration `e4a1b9c07d52`; existing browser sessions are ended once at deploy.
- **Migration `f7c3d2a91b04`** adds `orders.phone_digits` (indexed, backfilled) for the welcome-offer lookup. Back up before
  running it on a live database (see docs/BACKUP_RESTORE_RUNBOOK.md); `flask db downgrade` drops the column.
- **Order deletion does not restore stock** (business decision pending, see docs/PRODUCTION_AUDIT.md).
