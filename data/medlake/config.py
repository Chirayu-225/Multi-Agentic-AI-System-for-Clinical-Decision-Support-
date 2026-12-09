"""Paths and settings. Everything is overridable by environment variables; nothing is read from
backend/.env (never opened by this package)."""
import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO / "backend"
DATA_DIR = REPO / "data"
DBT_DIR = DATA_DIR / "dbt"
ICMR_JSON = BACKEND_DIR / "src" / "flagging" / "icmr_reference_ranges.json"
APP_DB = (BACKEND_DIR / "medsight.db").resolve()

# Gold marts the dashboard may read. Aggregates only: no patient, report or clinician ids.
DASHBOARD_MARTS = (
    "mart_ai_quality_by_prompt", "mart_llm_cost_daily", "mart_cost_per_report",
    "mart_product_speed", "mart_job_health", "mart_data_health", "mart_unmapped_tests",
    "mart_flag_changes", "mart_dbt_tests",
)


def lake_dir() -> Path:
    p = Path(os.getenv("DATA_LAKE_DIR", str(DATA_DIR / ".lake"))).resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def duckdb_path() -> Path:
    return lake_dir() / "medlake.duckdb"


def gold_dir() -> Path:
    p = lake_dir() / "gold"
    p.mkdir(parents=True, exist_ok=True)
    return p


def freshness_hours() -> float:
    return float(os.getenv("MEDLAKE_FRESHNESS_HOURS", "26"))
