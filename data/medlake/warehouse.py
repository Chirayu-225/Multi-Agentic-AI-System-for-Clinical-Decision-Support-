"""Bronze (Iceberg) -> DuckDB raw tables -> `dbt build` (silver, gold) -> gold Parquet for the dashboard.

    python -m medlake.warehouse build            load + dbt build + export
    python -m medlake.warehouse export           re-export gold only

Readers never open the DuckDB file: the dashboard reads gold/*.parquet, written to a temp name and
swapped in, so a build never blocks (or half-updates) a reader.
"""
import argparse
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from medlake.config import DASHBOARD_MARTS, DBT_DIR, duckdb_path, gold_dir, lake_dir
from medlake.lake import EVENTS, FLAG_CHANGES, QUARANTINE, RANGES, SUPPRESSED, Lake


class BuildFailed(RuntimeError):
    def __init__(self, msg: str, results: list[dict]):
        super().__init__(msg)
        self.results = results


def load_raw(lake: Lake, db_path: Path | None = None) -> dict:
    """Replace raw.* in DuckDB with the current Iceberg snapshots."""
    from medlake import ranges
    ranges.ensure_initial(lake)
    tables = {
        "events": lake.read(EVENTS),
        "quarantine": lake.read(QUARANTINE, fields=("ingested_at", "kind", "reason")),
        "icmr_ranges": lake.read(RANGES),
        "flag_changes": lake.read(FLAG_CHANGES),
        "erased_patients": lake.read(SUPPRESSED),
    }
    con = duckdb.connect(str(db_path or duckdb_path()))
    try:
        con.execute("create schema if not exists raw")
        for name, arrow in tables.items():
            con.register("_src", arrow)
            con.execute(f"create or replace table raw.{name} as select * from _src")   # nosec B608 - fixed table names
            con.unregister("_src")
    finally:
        con.close()
    return {k: v.num_rows for k, v in tables.items()}


def run_dbt(args: list[str], db_path: Path | None = None) -> list[dict]:
    """Run dbt in-process. Returns one dict per node result; raises BuildFailed on any error/failure."""
    from dbt.cli.main import dbtRunner

    os.environ["MEDLAKE_DUCKDB_PATH"] = str(db_path or duckdb_path())
    os.environ.setdefault("DBT_SEND_ANONYMOUS_USAGE_STATS", "false")
    target, logs = lake_dir() / "dbt_target", lake_dir() / "dbt_logs"
    try:
        res = dbtRunner().invoke([*args, "--project-dir", str(DBT_DIR), "--profiles-dir", str(DBT_DIR),
                                  "--target-path", str(target), "--log-path", str(logs), "--quiet"])
    finally:
        # dbt-duckdb keeps its DuckDB handle open in-process; release the file (Windows locks it).
        from dbt.adapters.duckdb.connections import DuckDBConnectionManager
        DuckDBConnectionManager.close_all_connections()
    results = []
    for r in (getattr(res.result, "results", None) or []):
        node = r.node
        results.append({"unique_id": node.unique_id, "name": node.name, "resource_type": str(node.resource_type),
                        "status": str(r.status), "failures": r.failures or 0,
                        "message": (r.message or "")[:300]})
    if not res.success:
        bad = [r for r in results if r["status"] in ("error", "fail", "runtime error")]
        raise BuildFailed(f"dbt {' '.join(args)} failed: " + "; ".join(
            f"{r['name']}: {r['status']} {r['message']}" for r in bad[:5]) + (f" {res.exception}" if res.exception else ""),
            results)
    return results


def _write_test_marts(results: list[dict], db_path: Path) -> None:
    run_at = datetime.now(timezone.utc).replace(tzinfo=None)
    tests = [{"run_at": run_at, "test_name": r["name"], "status": r["status"], "failures": int(r["failures"])}
             for r in results if r["resource_type"].endswith("test")]
    passed = sum(1 for t in tests if t["status"] == "pass")
    summary = [{"run_at": run_at, "tests": len(tests), "passed": passed,
                "warned": sum(1 for t in tests if t["status"] == "warn"),
                "failed": sum(1 for t in tests if t["status"] in ("fail", "error")),
                "pass_rate": round(passed / len(tests), 4) if tests else None,
                "models_built": sum(1 for r in results if r["resource_type"].endswith("model"))}]
    con = duckdb.connect(str(db_path))
    try:
        con.execute("create schema if not exists gold")
        for name, rows, schema in (
            ("mart_dbt_tests", tests, pa.schema([("run_at", pa.timestamp("us")), ("test_name", pa.string()),
                                                 ("status", pa.string()), ("failures", pa.int64())])),
            ("mart_dbt_test_summary", summary, None),
        ):
            con.register("_src", pa.Table.from_pylist(rows, schema=schema))
            con.execute(f"create or replace table gold.{name} as select * from _src")   # nosec B608 - fixed table names
            con.unregister("_src")
    finally:
        con.close()


def _replace(tmp: Path, dest: Path, attempts: int = 20) -> None:
    for i in range(attempts):            # Windows: a reader may hold the old file open for a moment
        try:
            os.replace(tmp, dest)
            return
        except PermissionError:
            time.sleep(0.05 * (i + 1))
    os.replace(tmp, dest)


def export_gold(db_path: Path | None = None, out: Path | None = None) -> list[str]:
    """Write the allow-listed aggregate marts to gold/<name>.parquet (atomic swap per file)."""
    out = out or gold_dir()
    names = [*DASHBOARD_MARTS, "mart_dbt_test_summary"]
    con = duckdb.connect(str(db_path or duckdb_path()), read_only=True)
    written = []
    try:
        for name in names:
            arrow = con.execute(f"select * from gold.{name}").to_arrow_table()   # nosec B608 - allow-listed names
            tmp = out / f".{name}.parquet.tmp"
            pq.write_table(arrow, tmp)
            _replace(tmp, out / f"{name}.parquet")
            written.append(name)
    finally:
        con.close()
    (out / "_manifest.json").write_text(json.dumps(
        {"exported_at": datetime.now(timezone.utc).isoformat(), "tables": written}), encoding="utf-8")
    return written


def build(lake: Lake | None = None, *, export: bool = True, select: str | None = None) -> dict:
    """Load raw, dbt build (seeds, models, tests), record test results, export gold.
    `select` (dbt selector) builds a subset - used by tests; a subset build never exports."""
    lake = lake or Lake()
    db = duckdb_path()
    loaded = load_raw(lake, db)
    try:
        results = run_dbt(["build", *(["--select", select, "--indirect-selection", "cautious"] if select else [])], db)
    except BuildFailed as e:
        _write_test_marts(e.results, db)
        raise
    _write_test_marts(results, db)
    exported = export_gold(db) if export and not select else []
    tests = [r for r in results if r["resource_type"].endswith("test")]
    return {"loaded": loaded, "models": sum(1 for r in results if r["resource_type"].endswith("model")),
            "tests": len(tests), "tests_passed": sum(1 for r in tests if r["status"] == "pass"),
            "exported": exported}


def read_flags() -> list[dict]:
    """Current fct_lab_flags rows the backfill diffs on ([] before the first build)."""
    db = duckdb_path()
    if not db.exists():
        return []
    con = duckdb.connect(str(db), read_only=True)
    try:
        exists = con.execute("select count(*) from information_schema.tables "
                             "where table_schema = 'silver' and table_name = 'fct_lab_flags'").fetchone()[0]
        if not exists:
            return []
        cur = con.execute("select result_id, pseudo_patient_id, canonical, grading_date as report_date, "
                          "severity, range_id from silver.fct_lab_flags")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        con.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build the warehouse (dbt) and export gold.")
    ap.add_argument("action", choices=["build", "export"])
    args = ap.parse_args(argv)
    print(json.dumps(build() if args.action == "build" else {"exported": export_gold()}, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
