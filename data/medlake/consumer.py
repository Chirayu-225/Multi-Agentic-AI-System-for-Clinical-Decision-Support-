"""Outbox -> bronze. Claims ONLY analytics event kinds (the history relay claims history.index),
appends each claimed batch to bronze in one Iceberg commit, then marks the events done.

At-least-once becomes exactly-once results because the append drops idempotency keys already in
bronze (and silver deduplicates again). A crash after the append but before mark_done means the
batch is claimed again after the lease and written as duplicates -> dropped.

patient.erased tombstones are applied (pseudonym added to the suppression list, rows deleted,
history purged) before the batch is appended, and are not stored. Each is applied on its own: a
failing one raises an "erasure" alert and is retried for ever, without holding up the batch, and one
found marked dead is revived.

A failed lake write is never given up on: the events stay pending with a growing backoff (an event
the lake cannot accept at all is quarantined, not failed). `unfinished` in the result counts events
that were attempted and are still not written, including from earlier runs.

    python -m medlake.consumer --database-url sqlite:///path/to/app.db
"""
import argparse
import json
import logging

from medlake import alerts
from medlake.backend import use_backend
from medlake.lake import Lake

logger = logging.getLogger("medlake.consumer")

NEVER_DEAD = 2**31 - 1


def unfinished(db) -> int:
    """Analytics events that were claimed at least once and are not in the lake yet."""
    from sqlalchemy import or_
    from src.db.models import OutboxEvent
    from src.jobs import analytics_events as ae, outbox
    return db.query(OutboxEvent).filter(
        OutboxEvent.kind.in_(ae.KINDS),
        or_(OutboxEvent.status == outbox.DEAD,
            (OutboxEvent.status == outbox.PENDING) & (OutboxEvent.attempts > 0))).count()


def revive_tombstones(db) -> int:
    """An erasure is never abandoned: put dead tombstones back in the queue."""
    from sqlalchemy import update
    from src.db.models import OutboxEvent
    from src.jobs import analytics_events as ae, outbox
    n = db.execute(update(OutboxEvent)
                   .where(OutboxEvent.kind == ae.PATIENT_ERASED, OutboxEvent.status == outbox.DEAD)
                   .values(status=outbox.PENDING, done_at=None, next_attempt_at=outbox.utcnow())).rowcount
    db.commit()
    return n


def _apply_tombstones(db, lake: Lake, events: list[dict], totals: dict, base_seconds: float) -> None:
    from src.jobs import outbox
    failed = 0
    for e in events:
        try:
            lake.suppress(e["patient_id"])
            totals["erased_rows"] += lake.delete_patient(e["patient_id"])
            outbox.mark_done(db, e["id"])
        except Exception as exc:  # noqa: BLE001 - keep it pending; the others still apply
            db.rollback()
            failed += 1
            outbox.mark_failed(db, e["id"], f"{type(exc).__name__}: {exc}", attempts=e["attempts"],
                               max_attempts=NEVER_DEAD, base_seconds=base_seconds)
            logger.error("erasure not applied to the lake (outbox event %s): %s", e["id"], type(exc).__name__)
    if failed:
        totals["failed"] += failed
        alerts.write(job="medlake_consumer", step="erasure", error="ErasureNotApplied",
                     detail=f"{failed} erasure(s) not yet applied to the lake")


def consume(session_factory, lake: Lake, *, batch_size: int = 500, lease_seconds: float = 120.0,
            base_seconds: float = 30.0, max_batches: int = 1000,
            _fail_after_append: bool = False) -> dict:
    from src.jobs import analytics_events as ae, outbox

    totals = {"claimed": 0, "written": 0, "duplicates": 0, "quarantined": 0, "erased_rows": 0, "suppressed": 0,
              "failed": 0}
    db = session_factory()
    try:
        revive_tombstones(db)
    finally:
        db.close()
    for _ in range(max_batches):
        db = session_factory()
        try:
            events = outbox.claim_due(db, lease_seconds=lease_seconds, limit=batch_size, kinds=ae.KINDS)
            if not events:
                break
            totals["claimed"] += len(events)
            _apply_tombstones(db, lake, [e for e in events if e["kind"] == ae.PATIENT_ERASED], totals,
                              base_seconds)
            events = [e for e in events if e["kind"] != ae.PATIENT_ERASED]
            try:
                records = [{"payload": e["payload"], "source_outbox_id": e["id"], "kind": e["kind"]}
                           for e in events]
                res = lake.append_events(records)
                if _fail_after_append:                       # test hook: crash before mark_done
                    raise RuntimeError("injected crash after append")
                for k in ("written", "duplicates", "quarantined", "suppressed"):
                    totals[k] += res[k]
                for e in events:
                    outbox.mark_done(db, e["id"])
            except Exception as exc:  # noqa: BLE001 - back off the whole batch, keep the error short
                db.rollback()
                totals["failed"] += len(events)
                for e in events:
                    outbox.mark_failed(db, e["id"], f"{type(exc).__name__}: {exc}", attempts=e["attempts"],
                                       max_attempts=NEVER_DEAD, base_seconds=base_seconds)
                logger.warning("lake batch failed (%d events): %s", len(events), type(exc).__name__)
                if _fail_after_append:
                    raise
                break
        finally:
            db.close()
    db = session_factory()
    try:
        totals["unfinished"] = unfinished(db)
    finally:
        db.close()
    return totals


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Drain analytics events from the app outbox into the lake.")
    ap.add_argument("--database-url", help="the app database (default: $DATABASE_URL)")
    ap.add_argument("--batch-size", type=int, default=500)
    args = ap.parse_args(argv)
    use_backend(args.database_url)
    from src.db.session import SessionLocal
    print(json.dumps(consume(SessionLocal, Lake(), batch_size=args.batch_size)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
