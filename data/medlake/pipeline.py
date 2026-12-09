"""The whole pipeline as one command (Dagster runs the same steps on a schedule).

    python -m medlake.pipeline run  --database-url postgresql://...   outbox -> lake -> dbt -> gold
    python -m medlake.pipeline demo                                    synthetic data, then run
    python -m medlake.pipeline schedule [--once]                       run every PIPELINE_INTERVAL_SECONDS

A run fails (exit code 1, plus an alert) if a step fails or if any event whose lake write failed is
still waiting to be written.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

import pyarrow.parquet as pq

from medlake import alerts
from medlake.config import freshness_hours, gold_dir


class Stale(RuntimeError):
    pass


class IngestIncomplete(RuntimeError):
    """Some events could not be written to the lake; they stay pending for a later run."""


def ingest(database_url: str | None = None) -> dict:
    from medlake.backend import use_backend
    from medlake.consumer import consume
    from medlake.lake import Lake
    use_backend(database_url)
    from src.db.session import SessionLocal
    res = consume(SessionLocal, Lake())
    if res["failed"] or res["unfinished"]:
        raise IngestIncomplete(f"{res['unfinished']} events are still waiting after a failed lake write")
    return res


def build() -> dict:
    from medlake import warehouse
    return warehouse.build()


def check_freshness(max_hours: float | None = None, now: datetime | None = None) -> dict:
    """Fail if the newest ingested event is older than MEDLAKE_FRESHNESS_HOURS (default 26)."""
    max_hours = freshness_hours() if max_hours is None else max_hours
    path = gold_dir() / "mart_data_health.parquet"
    if not path.exists():
        raise Stale("no gold data has been exported yet")
    last = pq.ParquetFile(path).read().column("last_ingested_at").to_pylist()[0]
    if last is None:                    # a new install: nothing has been ingested yet
        return {"last_ingested_at": None, "age_hours": None, "limit_hours": max_hours}
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    age = (now - last).total_seconds() / 3600
    if age > max_hours:
        raise Stale(f"newest event was ingested {age:.1f} h ago (limit {max_hours} h)")
    return {"last_ingested_at": str(last), "age_hours": round(age, 2), "limit_hours": max_hours}


def run(database_url: str | None = None) -> dict:
    out, step = {}, ""
    try:
        for step, name, fn in (("ingest_outbox", "ingest", lambda: ingest(database_url)),
                               ("build_warehouse", "build", build),
                               ("check_freshness", "freshness", check_freshness)):
            out[name] = fn()
    except Exception as exc:
        # Only our own messages are count-only; anything else is reported by class name.
        detail = str(exc) if isinstance(exc, (Stale, IngestIncomplete)) else None
        alerts.write(job="medlake_cli", step=step, error=type(exc).__name__, detail=detail)
        raise
    return out


def schedule(database_url: str | None = None, *, every: float | None = None, once: bool = False) -> int:
    """Run now and then every `every` seconds. A failed run has already alerted; try again sooner."""
    every = float(os.getenv("PIPELINE_INTERVAL_SECONDS", "3600")) if every is None else every
    while True:
        try:
            print(json.dumps(run(database_url), default=str), flush=True)
            code = 0
        except Exception as exc:  # noqa: BLE001 - the loop must survive a failed run
            print(f"pipeline failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            code = 1
        if once:
            return code
        time.sleep(every if code == 0 else min(every, 300))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("action", choices=["run", "demo", "schedule"])
    ap.add_argument("--once", action="store_true", help="schedule: one run, then exit")
    ap.add_argument("--database-url")
    ap.add_argument("--patients", type=int, default=120)
    args = ap.parse_args(argv)
    url = args.database_url
    if args.action == "schedule":
        return schedule(url, once=args.once)
    if args.action == "demo":
        from pathlib import Path
        from synthetic.generator import default_db_url, generate
        url = default_db_url()
        Path(url.split("sqlite:///", 1)[1]).unlink(missing_ok=True)
        print(json.dumps({"generated": generate(url, patients=args.patients)}))
    try:
        print(json.dumps(run(url), default=str))
    except Exception as exc:  # noqa: BLE001 - already alerted; report it and exit non-zero
        print(f"pipeline failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
