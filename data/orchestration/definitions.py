"""Dagster: the medlake pipeline as a job with an hourly schedule, a freshness check and a
failure-alert hook.

    dagster dev -m orchestration.definitions          (from data/, with DATABASE_URL set)

Alerts: see medlake/alerts.py (no data in them).
"""
import os

from dagster import (Definitions, Failure, HookContext, In, Nothing, OpExecutionContext,
                     ScheduleDefinition, failure_hook, job, op)

from medlake import alerts, pipeline


# No step retry: a retry would run while the failed events are still backing off, claim nothing and
# report success. The next scheduled run retries them.
@op
def ingest_outbox(context: OpExecutionContext) -> dict:
    try:
        res = pipeline.ingest(os.getenv("DATABASE_URL"))
    except pipeline.IngestIncomplete as e:
        raise Failure(str(e)) from None
    context.log.info(f"ingested: {res}")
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
    alerts.write(job=context.job_name, step=context.op.name, run_id=context.run_id,
                 error=type(err).__name__ if err else "unknown",
                 detail=err.description if isinstance(err, Failure) else None)


@job(hooks={alert_on_failure}, description="outbox -> Iceberg bronze -> dbt build -> gold -> freshness")
def medlake_pipeline():
    check_freshness(build_warehouse(after=ingest_outbox()))


hourly = ScheduleDefinition(job=medlake_pipeline, cron_schedule="15 * * * *", execution_timezone="Asia/Kolkata")

defs = Definitions(jobs=[medlake_pipeline], schedules=[hourly])
