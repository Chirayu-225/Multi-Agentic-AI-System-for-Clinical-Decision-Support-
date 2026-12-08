"""Shared builders for data tests."""
import json
import os
import uuid
from pathlib import Path

import duckdb


def build_pipeline(root: Path, patients: int = 30, seed: int = 5) -> dict:
    """reset app DB -> synthetic data -> outbox -> bronze -> dbt build -> gold. DATA_LAKE_DIR=root."""
    from conftest import reset_app_db
    from medlake import warehouse
    from medlake.consumer import consume
    from medlake.lake import Lake
    from synthetic.generator import generate
    from src.db.session import SessionLocal

    os.environ["DATA_LAKE_DIR"] = str(root)
    reset_app_db()
    gen = generate(os.environ["DATABASE_URL"], seed=seed, patients=patients, days=480)
    lake = Lake(root)
    ingest = consume(SessionLocal, lake)
    built = warehouse.build(lake)
    return {"gen": gen, "ingest": ingest, "built": built, "lake": lake, "root": root}


def sql(root: Path, query: str, params=None):
    con = duckdb.connect(str(Path(root) / "medlake.duckdb"), read_only=True)
    try:
        cur = con.execute(query, params or [])
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        con.close()


def report_event(patient: str, report: str, day: str, results: list[dict], sex="female", age=40) -> dict:
    """A hand-made report.analysed envelope (contract v1). patient/report are pseudonym suffixes."""
    p, r = f"p_{patient:0>20}", f"r_{report:0>20}"
    return {"schema": "report.analysed", "schema_version": 1, "event_id": str(uuid.uuid4()),
            "idempotency_key": f"report.analysed:{r}", "occurred_at": f"{day}T10:00:00Z",
            "pseudo_patient_id": p, "pseudo_report_id": r,
            "data": {"report_date": day, "uploaded_at": f"{day}T09:59:00Z", "has_critical": False,
                     "patient": {"sex": sex, "age_years": age}, "verification": {}, "run": None,
                     "results": [{"test": x["test"], "canonical": x["canonical"], "value": x["value"],
                                  "unit": x.get("unit", ""), "app_severity": None} for x in results]}}


def write_jsonl(path: Path, events: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    return path
