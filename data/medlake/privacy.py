"""Erase one patient from every store: app database, ChromaDB history store, and the lake
(Iceberg tables + their old snapshots and files, the DuckDB warehouse, the gold exports).

    python -m medlake.privacy erase --patient-id P001 --actor admin.name --database-url ...

Order (fails safe, like the app's own erasure in backend/src/privacy/erasure.py, which this calls):
  1. ChromaDB      - failure: nothing deleted anywhere else
  2. the lake      - failure: nothing deleted in the database (the eraser below runs here)
  3. audit entry   - the existing hash chain, critical: no audit, no erasure
  4. database rows, then a second lake sweep in case the consumer ingested an event for the
     patient between steps 2 and 4, then a warehouse rebuild so aggregates no longer count them.

The lake only holds the keyed pseudonym, so this needs ANALYTICS_PSEUDONYM_KEY to find the rows.
What is NOT erased, by design: the audit log (append-only, ids and counts only; editing it would
break the chain) and free pages inside database files (run VACUUM on SQLite/Postgres for that).
"""
import argparse
import json
import os
from pathlib import Path

import duckdb

from medlake.backend import pseudonym, use_backend
from medlake.config import duckdb_path
from medlake.lake import Lake


def purge_warehouse(pseudo: str, db: Path | None = None) -> int:
    """Delete the pseudonym's rows from every DuckDB table that has the column, then rewrite the
    file so deleted rows do not survive in free blocks."""
    db = Path(db or duckdb_path())
    if not db.exists():
        return 0
    con = duckdb.connect(str(db))
    try:
        tables = con.execute(
            "select c.table_schema, c.table_name from information_schema.columns c "
            "join information_schema.tables t using (table_schema, table_name) "
            "where c.column_name = 'pseudo_patient_id' and t.table_type = 'BASE TABLE'").fetchall()
        n = 0
        for schema, table in tables:
            sql = f'delete from "{schema}"."{table}" where pseudo_patient_id = ?'   # nosec B608 - names from information_schema
            n += con.execute(sql,
                             [pseudo]).fetchone()[0]
        con.execute("checkpoint")
    finally:
        con.close()
    tmp = db.with_name(db.stem + ".rewrite.duckdb")
    tmp.unlink(missing_ok=True)
    con = duckdb.connect()
    try:
        con.execute(f"attach '{db.as_posix()}' as old_db (read_only)")
        con.execute(f"attach '{tmp.as_posix()}' as new_db")
        con.execute("copy from database old_db to new_db")
        con.execute("detach old_db")
        con.execute("detach new_db")
    finally:
        con.close()
    os.replace(tmp, db)
    for wal in (db.with_name(db.name + ".wal"),):
        wal.unlink(missing_ok=True)
    return n


def lake_eraser(lake: Lake):
    def erase(patient_id: str) -> int:
        p = pseudonym("p", patient_id)
        return lake.delete_patient(p) + purge_warehouse(p)
    return erase


def erase_patient_everywhere(patient_id: str, *, actor: str, role: str = "admin", lake: Lake | None = None,
                             rebuild: bool = True) -> dict:
    """Requires use_backend() first. Returns the per-store counts recorded in the audit entry."""
    from src.db.session import SessionLocal
    from src.privacy.erasure import erase_patient

    lake = lake or Lake()
    db = SessionLocal()
    try:
        detail = erase_patient(db, patient_id, actor=actor, role=role,
                               extra_erasers={"lake_rows_deleted": lake_eraser(lake)})
    finally:
        db.close()
    detail["lake_rows_deleted_after_commit"] = lake_eraser(lake)(patient_id)
    if rebuild:
        from medlake import warehouse
        try:
            warehouse.build(lake)
            detail["warehouse_rebuilt"] = True
        except Exception as exc:  # noqa: BLE001 - the erasure itself is complete; say the rebuild is not
            detail["warehouse_rebuilt"] = f"failed: {type(exc).__name__}"
    return detail


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Erase a patient from the app DB, ChromaDB and the lake.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("erase")
    e.add_argument("--patient-id", required=True)
    e.add_argument("--actor", required=True, help="who is erasing (recorded in the audit log)")
    e.add_argument("--database-url")
    e.add_argument("--no-rebuild", action="store_true")
    args = ap.parse_args(argv)
    use_backend(args.database_url)
    print(json.dumps(erase_patient_everywhere(args.patient_id, actor=args.actor, rebuild=not args.no_rebuild),
                     default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
