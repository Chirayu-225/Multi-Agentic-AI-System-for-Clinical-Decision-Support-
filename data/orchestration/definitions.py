"""Dagster: the medlake pipeline as a job with an hourly schedule, a freshness check and a
failure-alert hook.

    dagster dev -m orchestration.definitions          (from data/, with DATABASE_URL set)

Alerts never carry data: job, step, run id and the error class only. They are appended to
<lake>/alerts.jsonl and, if ALERT_WEBHOOK_URL is set, POSTed there as JSON.
"""
import json
import os
import urllib.request
from datetime import datetime, timezone

from dagster import (Definitions, Failure, HookContext, In, Nothing, OpExecutionContext, RetryPolicy,
                     ScheduleDefinition, failure_hook, job, op)

from medlake import pipeline
from medlake.config import lake_dir


@op(retry_policy=RetryPolicy(max_retries=2, delay=30))
def ingest_outbox(context: OpExecutionContext) -> dict:
    res = pipeline.ingest(os.getenv("DATABASE_URL"))
    context.log.info(f"ingested: {res}")
    if res["failed"]:
        raise Failure(f"{res['failed']} events could not be written to the lake")
    return res


@op(ins={"after": In(Nothing)})
def build_warehouse(context: OpExecutionContext) -> dict:
    res = pipeline.build()
    context.log.info(f"dbt: {res['models']} models, {res['tests_passed']}/{res['tests']} tests passed")
    return res


@op
def check_freshness(context: OpExecutionContext, built: dict) -> dict:
    try:
        res = pipeline.check_freshness()
    except pipeline.Stale as e:
        raise Failure(str(e)) from None
    context.log.info(f"fresh: {res}")
    return res


@failure_hook
def alert_on_failure(context: HookContext) -> None:
    err = context.op_exception
    alert = {"at": datetime.now(timezone.utc).isoformat(), "job": context.job_name, "step": context.op.name,
             "run_id": context.run_id, "error": type(err).__name__ if err else "unknown"}
    if isinstance(err, Failure):
        alert["detail"] = (err.description or "")[:300]
    with open(lake_dir() / "alerts.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(alert) + "\n")
    url = os.getenv("ALERT_WEBHOOK_URL")
    if url and url.startswith("https://"):
        req = urllib.request.Request(url, data=json.dumps(alert).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=10).close()     # nosec B310 - https only (checked above)
        except OSError as exc:
            context.log.warning(f"alert webhook failed: {type(exc).__name__}")


@job(hooks={alert_on_failure}, description="outbox -> Iceberg bronze -> dbt build -> gold -> freshness")
def medlake_pipeline():
    check_freshness(build_warehouse(after=ingest_outbox()))


hourly = ScheduleDefinition(job=medlake_pipeline, cron_schedule="15 * * * *", execution_timezone="Asia/Kolkata")

defs = Definitions(jobs=[medlake_pipeline], schedules=[hourly])
