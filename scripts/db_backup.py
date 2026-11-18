"""
PostgreSQL backup / verify / restore-test tooling for NOOZAIB FRAGRANCES.

    python scripts/db_backup.py backup                  # pg_dump -> BACKUP_DIR
    python scripts/db_backup.py verify  <dumpfile>      # checksum + pg_restore --list
    python scripts/db_backup.py restore-test <dumpfile> # restore into a scratch DB and compare row counts
    python scripts/db_backup.py uploads                 # zip app/static/images/products -> BACKUP_DIR
    python scripts/db_backup.py prune --keep 14         # delete old dumps beyond the newest N

Rules this script enforces:
  * DATABASE_URL comes from the environment only. The password is handed to
    pg_dump/pg_restore through the PGPASSWORD environment variable - never on
    a command line, never printed, never logged.
  * BACKUP_DIR defaults to ~/noozaib-db-backups, which is OUTSIDE the project
    (so a backup can never be committed). It refuses a BACKUP_DIR inside the
    repository.
  * restore-test only ever writes to a scratch database whose name contains
    "restore" and refuses anything else. It never restores over a live
    database; a real restore is a manual, approved step (see the runbook).
Find the PostgreSQL client tools with PG_BIN (a directory) or PATH.
"""

import hashlib
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent


def _fail(msg, code=1):
    print(f"ERROR: {msg}")
    sys.exit(code)


def _parse_url(url: str) -> dict:
    url = url.replace("postgresql+psycopg2://", "postgresql://").replace("postgres://", "postgresql://")
    u = urlparse(url)
    if u.scheme != "postgresql":
        _fail("DATABASE_URL must be a PostgreSQL URL.")
    return {"host": u.hostname or "localhost", "port": str(u.port or 5432), "user": unquote(u.username or ""),
            "password": unquote(u.password or ""), "dbname": u.path.lstrip("/")}


def _db() -> dict:
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        _fail("Set DATABASE_URL in the environment first.")
    return _parse_url(url)


def _tool(name: str) -> str:
    exe = name + (".exe" if os.name == "nt" else "")
    pg_bin = os.environ.get("PG_BIN")
    if pg_bin and (Path(pg_bin) / exe).exists():
        return str(Path(pg_bin) / exe)
    found = shutil.which(name)
    if not found:
        _fail(f"{name} not found. Install the PostgreSQL client tools or set PG_BIN.")
    return found


def _backup_dir() -> Path:
    d = Path(os.environ.get("BACKUP_DIR") or (Path.home() / "noozaib-db-backups")).expanduser().resolve()
    try:
        d.relative_to(ROOT)
        _fail("BACKUP_DIR must be outside the project folder (backups hold customer data).")
    except ValueError:
        pass
    d.mkdir(parents=True, exist_ok=True)
    return d


def _env(cfg: dict) -> dict:
    env = dict(os.environ)
    env["PGPASSWORD"] = cfg["password"]
    return env


def _conn_args(cfg: dict) -> list:
    return ["-h", cfg["host"], "-p", cfg["port"], "-U", cfg["user"]]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def cmd_backup():
    cfg = _db()
    out = _backup_dir() / f"noozaib-{time.strftime('%Y%m%d-%H%M%S')}.dump"
    subprocess.run([_tool("pg_dump"), *_conn_args(cfg), "-d", cfg["dbname"], "-Fc", "--no-owner", "--no-privileges", "-f", str(out)],
                   env=_env(cfg), check=True)
    out.with_suffix(".dump.sha256").write_text(_sha256(out))
    print(f"Backup written: {out}  ({out.stat().st_size:,} bytes)")
    cmd_verify(str(out))
    return out


def cmd_verify(path: str):
    dump = Path(path)
    if not dump.exists():
        _fail(f"{dump} not found.")
    sha_file = dump.with_suffix(".dump.sha256")
    if sha_file.exists() and sha_file.read_text().strip() != _sha256(dump):
        _fail("CHECKSUM MISMATCH - the backup file was modified or corrupted.")
    listing = subprocess.run([_tool("pg_restore"), "--list", str(dump)], capture_output=True, text=True, check=True).stdout
    tables = [ln for ln in listing.splitlines() if " TABLE DATA " in ln]
    print(f"Verified: checksum OK, archive readable, {len(tables)} table(s) of data.")


def _counts(cfg: dict, dbname: str) -> dict:
    import psycopg2

    conn = psycopg2.connect(host=cfg["host"], port=cfg["port"], user=cfg["user"], password=cfg["password"], dbname=dbname)
    cur = conn.cursor()
    cur.execute("select table_name from information_schema.tables where table_schema='public' and table_type='BASE TABLE' order by 1")
    out = {}
    for (t,) in cur.fetchall():
        cur.execute(f'select count(*) from "{t}"')
        out[t] = cur.fetchone()[0]
    conn.close()
    return out


def cmd_restore_test(path: str):
    cfg = _db()
    scratch = os.environ.get("RESTORE_TEST_DB", "noozaib_restore_test")
    if "restore" not in scratch.lower() or scratch == cfg["dbname"]:
        _fail("RESTORE_TEST_DB must contain 'restore' and differ from the live database.")
    cmd_verify(path)
    env, conn = _env(cfg), _conn_args(cfg)
    subprocess.run([_tool("dropdb"), *conn, "--if-exists", scratch], env=env, check=True)
    subprocess.run([_tool("createdb"), *conn, scratch], env=env, check=True)
    try:
        subprocess.run([_tool("pg_restore"), *conn, "-d", scratch, "--no-owner", "--no-privileges", "--exit-on-error", path], env=env, check=True)
        live, restored = _counts(cfg, cfg["dbname"]), _counts(cfg, scratch)
        bad = {t: (live.get(t), restored.get(t)) for t in set(live) | set(restored) if live.get(t) != restored.get(t)}
        print("Row counts (live -> restored):", {t: (live[t], restored.get(t)) for t in sorted(live)})
        if bad:
            _fail(f"RESTORE MISMATCH: {bad}")
        print("RESTORE TEST PASSED: every table has the same row count as the live database.")
    finally:
        subprocess.run([_tool("dropdb"), *conn, "--if-exists", scratch], env=env)
        print(f"Scratch database '{scratch}' removed.")


def cmd_uploads():
    src = ROOT / "app" / "static" / "images" / "products"
    out = _backup_dir() / f"noozaib-uploads-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    n = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in src.rglob("*"):
            if f.is_file() and f.name != ".gitkeep":
                z.write(f, f.relative_to(src))
                n += 1
    print(f"Uploads archive: {out} ({n} file(s))")


def cmd_prune(keep: int):
    dumps = sorted(_backup_dir().glob("noozaib-*.dump"), reverse=True)
    for old in dumps[keep:]:
        old.unlink()
        old.with_suffix(".dump.sha256").unlink(missing_ok=True)
        print(f"pruned {old.name}")
    print(f"Kept {min(len(dumps), keep)} newest dump(s).")


def main():
    a = sys.argv[1:]
    if not a:
        print(__doc__)
        return
    if a[0] == "backup":
        cmd_backup()
    elif a[0] == "verify" and len(a) == 2:
        cmd_verify(a[1])
    elif a[0] == "restore-test" and len(a) == 2:
        cmd_restore_test(a[1])
    elif a[0] == "uploads":
        cmd_uploads()
    elif a[0] == "prune":
        cmd_prune(int(a[a.index("--keep") + 1]) if "--keep" in a else 14)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
