"""Dagster job runs end to end in-process; a stale lake fails the freshness check and fires the
alert hook; the schedule is defined. No network: the webhook is not configured."""
import json
import os
from datetime import datetime, timedelta

import pytest

from conftest import generate_small, reset_app_db
from medlake import pipeline


@pytest.fixture()
def lake_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_LAKE_DIR", str(tmp_path / "lake"))
    monkeypatch.delenv("ALERT_WEBHOOK_URL", raising=False)
    reset_app_db()
    generate_small(patients=6)
    return tmp_path / "lake"


def test_job_runs_end_to_end(lake_env):
    from orchestration.definitions import medlake_pipeline
    res = medlake_pipeline.execute_in_process()
    assert res.success
    assert res.output_for_node("ingest_outbox")["written"] > 0
    assert res.output_for_node("check_freshness")["age_hours"] >= 0
    assert (lake_env / "gold" / "mart_data_health.parquet").exists()
    assert not (lake_env / "alerts.jsonl").exists()


def test_stale_lake_fails_and_alerts(lake_env, monkeypatch):
    from orchestration.definitions import medlake_pipeline
    monkeypatch.setenv("MEDLAKE_FRESHNESS_HOURS", "0.0000001")
    res = medlake_pipeline.execute_in_process(raise_on_error=False)
    assert not res.success
    alerts = [json.loads(line) for line in (lake_env / "alerts.jsonl").read_text().splitlines()]
    assert alerts[-1]["step"] == "check_freshness" and alerts[-1]["error"] == "Failure"
    assert "SYN" not in json.dumps(alerts)                     # alerts carry no identifiers


def test_freshness_check_limits(lake_env):
    pipeline.run()
    ok = pipeline.check_freshness(max_hours=1)
    assert ok["age_hours"] < 1
    with pytest.raises(pipeline.Stale):
        pipeline.check_freshness(max_hours=1, now=datetime.utcnow() + timedelta(hours=2))


def test_definitions_load_with_hourly_schedule():
    from dagster import Definitions
    from orchestration.definitions import defs
    Definitions.validate_loadable(defs)
    sched = defs.get_schedule_def("medlake_pipeline_schedule")
    assert sched.cron_schedule == "15 * * * *" and sched.job_name == "medlake_pipeline"
