"""Erase one patient from every store: app database, ChromaDB history store, and the lake
(Iceberg tables + their old snapshots and files, the DuckDB warehouse, the gold exports).

    python -m medlake.privacy erase --patient-id P001 --actor admin.name --database-url ...

Order (fails safe, like the app's own erasure in backend/src/privacy/erasure.py, which this calls):
  1. ChromaDB      - failure: nothing deleted anywhere else
  2. the lake      - failure: nothing deleted in the database (the eraser below runs here)
  3. audit entry   - the existing hash chain, critical: no audit, no erasure
  4. database rows, then a second lake sweep in case the consumer ingested an event for the
     patient between steps 2 and 4, then a warehouse rebuild so aggregates no longer count them.

The lake only holds the keyed pseudonym, so this needs ANALYTICS_PSEUDONYM_KEY to find the rows
(the same key the app used: a different one finds nothing). The pseudonym goes on the lake's
suppression list, so nothing for it is ingested or replayed again - also if the same patient id is
registered anew.

Lake-only erasure: a patient already gone from the app database but still in the lake is erased
from the lake (and audited). NothingToErase means neither holds anything.
What is NOT erased, by design: the audit log (append-only, ids and counts only; editing it would
break the chain) and free pages inside database files (run VACUUM on SQLite/Postgres for that).
"""
import argparse
import json
import os
import sys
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
        n = 0
        for schema, table in _patient_tables(con):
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


class NothingToErase(Exception):
    """Neither the app database nor the lake holds anything for this patient id."""


def warehouse_rows(pseudo: str, db: Path | None = None) -> int:
    db = Path(db or duckdb_path())
    if not db.exists():
        return 0
    con = duckdb.connect(str(db), read_only=True)
    try:
        return sum(con.execute(f'select count(*) from "{s}"."{t}" where pseudo_patient_id = ?',   # nosec B608
                               [pseudo]).fetchone()[0] for s, t in _patient_tables(con))
    finally:
        con.close()


def _patient_tables(con) -> list[tuple[str, str]]:
    return con.execute(
        "select c.table_schema, c.table_name from information_schema.columns c "
        "join information_schema.tables t using (table_schema, table_name) "
        "where c.column_name = 'pseudo_patient_id' and t.table_type = 'BASE TABLE'").fetchall()


def lake_eraser(lake: Lake):
    def erase(patient_id: str) -> int:
        p = pseudonym("p", patient_id)
        lake.suppress(p)
        return lake.delete_patient(p) + purge_warehouse(p)
    return erase


def erase_patient_everywhere(patient_id: str, *, actor: str, role: str = "admin", lake: Lake | None = None,
                             rebuild: bool = True) -> dict:
    """Requires use_backend() first. Returns the per-store counts recorded in the audit entry."""
    from src.db.models import Patient
    from src.db.session import SessionLocal

    if not os.getenv("ANALYTICS_PSEUDONYM_KEY"):
        raise RuntimeError("ANALYTICS_PSEUDONYM_KEY is not set: the lake rows cannot be found. Nothing was deleted.")
    lake = lake or Lake()
    db = SessionLocal()
    try:
        if db.get(Patient, patient_id) is None:
            detail = _erase_lake_only(patient_id, actor=actor, role=role, lake=lake)
        else:
            from src.privacy.erasure import erase_patient     # needs ChromaDB, unlike the lake-only path
            detail = erase_patient(db, patient_id, actor=actor, role=role,
                                   extra_erasers={"lake_rows_deleted": lake_eraser(lake)})
            detail["lake_rows_deleted_after_commit"] = _sweep(lake, patient_id, detail, actor=actor, role=role)
    finally:
        db.close()
    if rebuild:
        from medlake import warehouse
        try:
            warehouse.build(lake)
            detail["warehouse_rebuilt"] = True
        except Exception as exc:  # noqa: BLE001 - the erasure itself is complete; say the rebuild is not
            detail["warehouse_rebuilt"] = f"failed: {type(exc).__name__}"
    return detail


def _sweep(lake: Lake, patient_id: str, cleared: dict, *, actor: str, role: str) -> int:
    """A lake deletion outside erase_patient's own steps: audit it if it fails."""
    try:
        return lake_eraser(lake)(patient_id)
    except Exception:
        from src.security import audit
        audit.record(actor=actor, role=role, action="patient.delete", resource=f"patient:{patient_id}",
                     outcome="failure", detail={**cleared, "failed_store": "lake"})
        raise


def _erase_lake_only(patient_id: str, *, actor: str, role: str, lake: Lake) -> dict:
    """The app no longer has this patient (it clears ChromaDB before its own rows), the lake does."""
    from src.security import audit

    p = pseudonym("p", patient_id)
    if not lake.count_patient(p) + warehouse_rows(p):
        raise NothingToErase(patient_id)
    detail = {"lake_only": True}
    detail["lake_rows_deleted"] = _sweep(lake, patient_id, detail, actor=actor, role=role)
    audit.record(actor=actor, role=role, action="patient.delete", resource=f"patient:{patient_id}",
                 critical=True, detail=detail)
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
    try:
        detail = erase_patient_everywhere(args.patient_id, actor=args.actor, rebuild=not args.no_rebuild)
    except NothingToErase:
        print("Nothing to erase: neither the app database nor the lake holds this patient id.", file=sys.stderr)
        return 1
    except ImportError as exc:       # e.g. the pipeline container, which has no ChromaDB
        print(f"This environment cannot erase from the app's stores ({exc.name} is not installed). Nothing was "
              "deleted. Use DELETE /patient/{id} in the app; the pipeline then erases the lake.", file=sys.stderr)
        return 1
    print(json.dumps(detail, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
