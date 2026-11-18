"""
Safety guard for the test suite's database.

The suite creates orders and EMPTIES every table before each test, so it must
only ever run against a throw-away database. Documented rule (exact):

  PostgreSQL:
    * the database NAME (parsed by SQLAlchemy, never by string slicing) must match
      ^[a-z][a-z0-9_]*_(test|audit)$      e.g. noozaib_test, noozaib_audit, shop_audit
      (lower-case, ends in _test or _audit; 'noozaib', 'latest_orders', 'contest',
      a bare 'test' and an empty/missing name are all refused);
    * the URL query may only use sslmode / connect_timeout / application_name
      (so '?dbname=...', '?host=...', '?service=...' cannot redirect the connection);
    * the host must be local (localhost, 127.0.0.1, ::1, or a unix socket) unless
      ALLOW_REMOTE_TEST_DB=1 is set explicitly;
    * it must not be the same server/database as the application's own DATABASE_URL.
  SQLite: ':memory:', a file inside the OS temp directory, or a file named
    *_test.db / *_audit.db that is not the application's own database file.
  Any other database type is refused.

Error messages never contain the URL, user name or password.
"""

import re
import tempfile
from pathlib import Path

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

NAME_RULE = re.compile(r"^[a-z][a-z0-9_]*_(test|audit)$")
SQLITE_NAME_RULE = re.compile(r"^[a-z0-9][a-z0-9_.-]*_(test|audit)\.(db|sqlite|sqlite3)$")
ALLOWED_QUERY_KEYS = {"sslmode", "connect_timeout", "application_name"}
LOCAL_HOSTS = {None, "", "localhost", "127.0.0.1", "::1"}


class UnsafeTestDatabase(RuntimeError):
    pass


def _target(url):
    """Comparable identity of a database (backend, host, port, database/file)."""
    backend = url.get_backend_name()
    if backend == "sqlite":
        return ("sqlite", str(Path(url.database).resolve()) if url.database and url.database != ":memory:" else ":memory:")
    return (backend, (url.host or "").lower(), url.port or 5432, url.database)


def assert_safe_test_database(raw_url: str, *, application_urls=(), allow_remote: bool = False) -> None:
    try:
        url = make_url(raw_url)
    except (ArgumentError, ValueError):
        raise UnsafeTestDatabase("TEST_DATABASE_URL is not a valid database URL.") from None

    backend = url.get_backend_name()
    if backend not in ("postgresql", "sqlite"):
        raise UnsafeTestDatabase("Tests may only run on PostgreSQL or SQLite.")

    own = []
    for other in application_urls:
        if other:
            try:
                own.append(_target(make_url(other)))
            except (ArgumentError, ValueError):
                pass
    if own and _target(url) in own:
        raise UnsafeTestDatabase("TEST_DATABASE_URL points at the application's own database; refusing.")

    if backend == "sqlite":
        db = url.database
        if not db or db == ":memory:":
            return
        path = Path(db).resolve()
        in_temp = Path(tempfile.gettempdir()).resolve() in path.parents
        if in_temp or SQLITE_NAME_RULE.match(path.name):
            return
        raise UnsafeTestDatabase("SQLite test database must live in the temp directory or be named *_test.db / *_audit.db.")

    name = url.database
    if not name:
        raise UnsafeTestDatabase("TEST_DATABASE_URL has no database name; refusing.")
    if not NAME_RULE.match(name):
        raise UnsafeTestDatabase(
            f"Refusing database '{name}': a test database name must match ^[a-z][a-z0-9_]*_(test|audit)$."
        )
    bad_keys = sorted(set(url.query) - ALLOWED_QUERY_KEYS)
    if bad_keys:
        raise UnsafeTestDatabase(f"TEST_DATABASE_URL query parameter(s) not allowed: {', '.join(bad_keys)}.")
    if (url.host or "").lower() not in LOCAL_HOSTS and not allow_remote:
        raise UnsafeTestDatabase("Remote test databases are blocked; set ALLOW_REMOTE_TEST_DB=1 to allow one explicitly.")
