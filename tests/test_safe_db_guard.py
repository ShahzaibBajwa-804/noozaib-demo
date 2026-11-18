"""The test-database safety guard (tests/safe_db.py): no test may ever run on a real database."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from .safe_db import UnsafeTestDatabase, assert_safe_test_database

ROOT = Path(__file__).resolve().parent.parent
PW = "S3cretPassw0rd"


def pg(db, host="127.0.0.1", query=""):
    return f"postgresql://noozaib:{PW}@{host}:5433/{db}{query}"


ALLOWED = [
    pg("noozaib_test"), pg("noozaib_audit"), pg("shop_test"), pg("a_audit"),
    pg("noozaib_test", query="?sslmode=disable"), pg("noozaib_test", query="?connect_timeout=5&application_name=pytest"),
    pg("noozaib_test", host="localhost"),
    "postgresql+psycopg2://u:p@127.0.0.1/noozaib_test",
    "sqlite://", "sqlite:///:memory:",
    "sqlite:///" + os.path.join(tempfile.gettempdir(), "anything.db").replace("\\", "/"),
    "sqlite:///some_test.db", "sqlite:///some_audit.db",
]

REFUSED = [
    # production-style database names, with and without parsing tricks
    pg("noozaib"),
    pg("noozaib", query="?sslrootcert=/certs/test"),                  # the old "text after the last slash" bypass
    pg("noozaib", query="?options=-c%20search_path=/x/audit"),
    pg("noozaib_test", query="?dbname=noozaib"),                       # libpq parameter override
    pg("noozaib_test", query="?host=prod.example.com"),
    pg("noozaib_test", query="?service=production"),
    # misleading names
    pg("latest_orders"), pg("contest"), pg("protest_db"), pg("test_noozaib"), pg("audit_noozaib"),
    pg("noozaib_test_prod"), pg("noozaib_testing"), pg("test"), pg("audit"), pg("_test"), pg("1_test"),
    pg("NOOZAIB_TEST"), pg("Noozaib_Audit"), pg("noozaib-test"), pg("noozaib test"),
    # missing / empty name
    f"postgresql://u:{PW}@127.0.0.1:5433/", f"postgresql://u:{PW}@127.0.0.1:5433", "postgresql://",
    # remote targets
    pg("noozaib_test", host="db.example.com"), pg("noozaib_test", host="10.0.0.5"),
    # other engines / garbage
    "mysql://u:p@127.0.0.1/noozaib_test", "oracle://u:p@h/x_test", "not a url", "://", "",
    # real SQLite files
    "sqlite:///instance/noozaib.db", "sqlite:///C:/data/noozaib.db", "sqlite:///noozaib.db",
]


@pytest.mark.parametrize("url", ALLOWED)
def test_valid_test_and_audit_targets_are_allowed(url):
    assert_safe_test_database(url)


@pytest.mark.parametrize("url", REFUSED)
def test_unsafe_or_ambiguous_targets_are_refused(url):
    with pytest.raises(UnsafeTestDatabase) as e:
        assert_safe_test_database(url)
    assert PW not in str(e.value), "the error must never contain the password"
    assert "noozaib:" not in str(e.value), "the error must never contain credentials"


def test_remote_target_needs_an_explicit_opt_in():
    remote = pg("noozaib_test", host="db.example.com")
    with pytest.raises(UnsafeTestDatabase):
        assert_safe_test_database(remote)
    assert_safe_test_database(remote, allow_remote=True)
    with pytest.raises(UnsafeTestDatabase):                            # the name rule still applies
        assert_safe_test_database(pg("noozaib", host="db.example.com"), allow_remote=True)


def test_the_applications_own_database_is_refused_even_if_the_name_looks_safe():
    own = pg("noozaib_test")
    with pytest.raises(UnsafeTestDatabase):
        assert_safe_test_database(own, application_urls=[own])
    with pytest.raises(UnsafeTestDatabase):                            # same server+database spelled with the driver suffix
        assert_safe_test_database(own, application_urls=[own.replace("postgresql://", "postgresql+psycopg2://")])
    assert_safe_test_database(own, application_urls=[pg("noozaib"), None, ""])   # a different database is fine
    with pytest.raises(UnsafeTestDatabase):
        assert_safe_test_database("sqlite:///some_test.db", application_urls=["sqlite:///some_test.db"])


def test_errors_name_the_database_but_never_the_url():
    with pytest.raises(UnsafeTestDatabase) as e:
        assert_safe_test_database(pg("noozaib"))
    assert "noozaib" in str(e.value) and "127.0.0.1" not in str(e.value) and "5433" not in str(e.value)


def test_conftest_refuses_a_production_style_target_before_touching_anything():
    """End to end: importing the suite's conftest with such a URL must raise at once."""
    env = {k: v for k, v in os.environ.items() if k not in ("DATABASE_URL",)}
    env["TEST_DATABASE_URL"] = pg("noozaib", query="?sslrootcert=/certs/test")
    code = "import sys; sys.path.insert(0, %r); import tests.conftest" % str(ROOT)
    out = subprocess.run([sys.executable, "-W", "ignore", "-c", code], env=env, capture_output=True, text=True, timeout=120, cwd=ROOT)
    assert out.returncode != 0
    assert "UnsafeTestDatabase" in out.stderr
    assert PW not in out.stderr and PW not in out.stdout
