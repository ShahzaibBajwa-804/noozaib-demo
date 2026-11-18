"""Deployment files: the access log must never contain request paths (they carry one-time tokens)."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# gunicorn access-log atoms that expose the request line, path, query string or referer
LEAKY = {"r", "U", "q", "f", "{referer}i"}
KNOWN = {"h", "l", "u", "t", "r", "m", "U", "q", "H", "s", "B", "b", "f", "a", "T", "D", "L", "p"}


def _procfile():
    return (ROOT / "Procfile").read_text()


def test_procfile_access_log_format_contains_no_path_or_query():
    text = _procfile()
    m = re.search(r'--access-logformat\s+"([^"]+)"', text)
    assert m, "the access log must use an explicit path-free --access-logformat"
    atoms = set(re.findall(r"%\((\w+)\)s", m.group(1)))
    assert atoms <= KNOWN, f"unknown gunicorn atoms: {atoms - KNOWN}"
    assert not (atoms & LEAKY), f"access log would expose paths/tokens via: {atoms & LEAKY}"
    assert "%({" not in m.group(1), "header atoms such as the referer are not allowed either"


def test_procfile_never_logs_access_without_that_format():
    text = _procfile()
    if "--access-logfile" in text:
        assert "--access-logformat" in text


def test_procfile_starts_the_production_entry_point():
    assert "wsgi:app" in _procfile()


def test_env_example_documents_the_public_origin():
    env = (ROOT / ".env.example").read_text()
    assert "PUBLIC_BASE_URL" in env and "ALLOWED_HOSTS" in env
