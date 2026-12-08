"""The whole pipeline as one command (Dagster runs the same steps on a schedule).

    python -m medlake.pipeline run  --database-url postgresql://...   outbox -> lake -> dbt -> gold
    python -m medlake.pipeline demo                                    synthetic data, then run
"""
import argparse
import json
from datetime import datetime, timezone

import pyarrow.parquet as pq

from medlake.config import freshness_hours, gold_dir


class Stale(RuntimeError):
    pass


def ingest(database_url: str | None = None) -> dict:
    from medlake.backend import use_backend
    from medlake.consumer import consume
    from medlake.lake import Lake
    use_backend(database_url)
    from src.db.session import SessionLocal
    return consume(SessionLocal, Lake())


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
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    age = (now - last).total_seconds() / 3600
    if age > max_hours:
        raise Stale(f"newest event was ingested {age:.1f} h ago (limit {max_hours} h)")
    return {"last_ingested_at": str(last), "age_hours": round(age, 2), "limit_hours": max_hours}


def run(database_url: str | None = None) -> dict:
    return {"ingest": ingest(database_url), "build": build(), "freshness": check_freshness()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("action", choices=["run", "demo"])
    ap.add_argument("--database-url")
    ap.add_argument("--patients", type=int, default=120)
    args = ap.parse_args(argv)
    url = args.database_url
    if args.action == "demo":
        from pathlib import Path
        from synthetic.generator import default_db_url, generate
        url = default_db_url()
        Path(url.split("sqlite:///", 1)[1]).unlink(missing_ok=True)
        print(json.dumps({"generated": generate(url, patients=args.patients)}))
    print(json.dumps(run(url), default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
