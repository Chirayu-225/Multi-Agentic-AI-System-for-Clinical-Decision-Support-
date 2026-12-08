"""Every query the dashboard runs. Reads ONLY the allow-listed gold Parquet files; no business
logic (every metric is computed and tested in dbt). Aggregates only: no identifiers exist there."""
import os
from pathlib import Path

import duckdb
import pandas as pd

GOLD_TABLES = (
    "mart_ai_quality_by_prompt", "mart_llm_cost_daily", "mart_cost_per_report", "mart_product_speed",
    "mart_job_health", "mart_data_health", "mart_unmapped_tests", "mart_flag_changes", "mart_dbt_tests",
    "mart_dbt_test_summary",
)


def gold_dir() -> Path:
    if os.getenv("GOLD_DIR"):
        return Path(os.environ["GOLD_DIR"])
    return Path(os.getenv("DATA_LAKE_DIR", Path(__file__).resolve().parents[1] / ".lake")) / "gold"


def available() -> bool:
    return (gold_dir() / "mart_data_health.parquet").exists()


def table(name: str, order_by: str | None = None) -> pd.DataFrame:
    if name not in GOLD_TABLES:
        raise ValueError(f"{name} is not a dashboard table")
    path = gold_dir() / f"{name}.parquet"
    if not path.exists():
        return pd.DataFrame()
    con = duckdb.connect()            # in-memory; the Parquet file is opened read-only per query
    try:
        q = f"select * from read_parquet(?)" + (f" order by {order_by}" if order_by else "")  # nosec B608 - name checked against GOLD_TABLES above
        return con.execute(q, [str(path)]).df()
    finally:
        con.close()


# ── page 1: AI quality and cost ────────────────────────────────────────────
def ai_quality() -> pd.DataFrame:
    return table("mart_ai_quality_by_prompt", "first_seen, model")


def cost_per_report() -> pd.DataFrame:
    return table("mart_cost_per_report", "month, prompt_version")


def llm_cost_daily() -> pd.DataFrame:
    return table("mart_llm_cost_daily", "day, purpose")


# ── page 2: product speed ──────────────────────────────────────────────────
def speed_weekly() -> pd.DataFrame:
    df = table("mart_product_speed", "period_start")
    return df[df["grain"] == "week"] if not df.empty else df


def speed_overall() -> pd.DataFrame:
    df = table("mart_product_speed")
    return df[df["grain"] == "all"] if not df.empty else df


def job_health() -> pd.DataFrame:
    return table("mart_job_health", "day")


# ── page 3: data health ────────────────────────────────────────────────────
def data_health() -> pd.DataFrame:
    return table("mart_data_health")


def dbt_summary() -> pd.DataFrame:
    return table("mart_dbt_test_summary")


def dbt_tests() -> pd.DataFrame:
    return table("mart_dbt_tests", "status, test_name")


def unmapped_tests() -> pd.DataFrame:
    return table("mart_unmapped_tests", "results desc")


def flag_changes() -> pd.DataFrame:
    return table("mart_flag_changes", "run_at, canonical")
