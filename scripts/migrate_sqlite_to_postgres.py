"""
One-way, NON-DESTRUCTIVE copy of the SQLite database into an EMPTY PostgreSQL
database whose schema was already created by `flask db upgrade`.

    python scripts/migrate_sqlite_to_postgres.py "<TARGET_DATABASE_URL>"            # dry run
    python scripts/migrate_sqlite_to_postgres.py "<TARGET_DATABASE_URL>" --execute  # copy + verify

Safety properties:
  * The SQLite source is opened read-only and never modified or deleted.
  * Dry run by default (prints counts only).
  * Refuses to run unless the target schema exists (alembic_version present)
    and EVERY application table in the target is empty.
  * Rows are read through the SQLAlchemy models' column types, so booleans,
    datetimes and numerics arrive as proper Python values (not SQLite strings).
  * The whole copy is one transaction: any error rolls everything back.
  * Primary keys are preserved; serial sequences are re-synced afterwards.
  * After copying, every table is compared row-by-row against the source.
    Any difference exits non-zero and nothing is "fixed" automatically.
  * The target URL is read from the command line / TARGET_DATABASE_URL only
    and is never printed.

Source defaults to instance/noozaib.db (override with SOURCE_SQLITE_PATH).
"""

import os
import sys
from decimal import Decimal
from pathlib import Path

from sqlalchemy import create_engine, func, select, text

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.extensions import db  # noqa: E402
import app.models  # noqa: E402,F401  (registers all tables on db.metadata)


def _norm(value):
    if isinstance(value, Decimal):
        return round(float(value), 2)
    if isinstance(value, float):
        return round(value, 2)
    return value


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    execute = "--execute" in sys.argv
    target_url = args[0] if args else os.environ.get("TARGET_DATABASE_URL", "")
    if not target_url:
        print("Usage: migrate_sqlite_to_postgres.py <TARGET_DATABASE_URL> [--execute]")
        return 2
    if target_url.startswith("postgres://"):
        target_url = "postgresql://" + target_url[len("postgres://"):]
    if target_url.startswith("postgresql://"):
        target_url = "postgresql+psycopg2://" + target_url[len("postgresql://"):]
    if target_url.startswith("sqlite"):
        print("Target must be PostgreSQL, not SQLite.")
        return 2

    src_path = Path(os.environ.get("SOURCE_SQLITE_PATH", ROOT / "instance" / "noozaib.db"))
    if not src_path.exists():
        print(f"Source SQLite file not found: {src_path}")
        return 2

    src_engine = create_engine(f"sqlite:///file:{src_path.as_posix()}?mode=ro&uri=true")
    dst_engine = create_engine(target_url)
    tables = list(db.metadata.sorted_tables)  # parents before children

    print(f"Mode: {'EXECUTE' if execute else 'DRY RUN'}")
    with src_engine.connect() as src, dst_engine.connect() as dst:
        have_version = dst.execute(text("select to_regclass('public.alembic_version')")).scalar()
        if not have_version:
            print("ABORT: target has no alembic_version table. Run `flask db upgrade` first.")
            return 1
        missing = [t.name for t in tables if not dst.execute(text("select to_regclass(:n)"), {"n": f"public.{t.name}"}).scalar()]
        if missing:
            print(f"ABORT: target is missing tables: {', '.join(missing)}")
            return 1
        non_empty = [t.name for t in tables if dst.execute(select(func.count()).select_from(t)).scalar()]
        if non_empty:
            print(f"ABORT: target already has data in: {', '.join(non_empty)}")
            return 1

        plan = []
        for t in tables:
            exists = src.execute(text("select 1 from sqlite_master where type='table' and name=:n"), {"n": t.name}).scalar()
            rows = [dict(r._mapping) for r in src.execute(select(t))] if exists else []
            plan.append((t, rows))
            print(f"  {t.name}: {len(rows)} row(s)")

        if not execute:
            print("Dry run complete. Re-run with --execute to copy.")
            return 0

        dst.rollback()  # end the read-only autobegun transaction before the real one
        trans = dst.begin()
        try:
            for t, rows in plan:
                if rows:
                    dst.execute(t.insert(), rows)
            for t, rows in plan:
                pk = list(t.primary_key.columns)
                if rows and len(pk) == 1 and pk[0].type.python_type is int:
                    dst.execute(text(
                        f"SELECT setval(pg_get_serial_sequence('{t.name}', '{pk[0].name}'), "
                        f"(SELECT MAX({pk[0].name}) FROM {t.name}))"
                    ))
            trans.commit()
        except Exception:
            trans.rollback()
            print("FAILED: target rolled back; nothing was written.")
            raise

        # ---- verification: row-by-row comparison, per table ----
        problems = 0
        print("\nVerification (source vs target):")
        for t, rows in plan:
            pk_cols = [c.name for c in t.primary_key.columns]
            order = [t.c[c] for c in pk_cols]
            got = [dict(r._mapping) for r in dst.execute(select(t).order_by(*order))]
            want = sorted(rows, key=lambda r: tuple(r[c] for c in pk_cols))
            same_count = len(got) == len(want)
            diffs = 0
            if same_count:
                for a, b in zip(want, got):
                    if {k: _norm(v) for k, v in a.items()} != {k: _norm(v) for k, v in b.items()}:
                        diffs += 1
            ok = same_count and diffs == 0
            problems += 0 if ok else 1
            print(f"  {t.name:24} source={len(want):3} target={len(got):3} identical_rows={'ALL' if ok else f'MISMATCH ({diffs} differ)'}")
        if problems:
            print("\nDISCREPANCY FOUND - stop and investigate; the SQLite source is untouched.")
            return 1
    print("\nCopy complete and verified. The SQLite source file was not modified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
