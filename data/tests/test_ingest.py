"""Phase 1: contract, outbox -> bronze, idempotency under redelivery, replay, tombstones."""
import json
from datetime import timedelta

import pytest

from conftest import generate_small
from medlake import contract, replay
from medlake.consumer import consume
from medlake.lake import EVENTS, QUARANTINE


def _outbox(SessionLocal, kinds=None):
    from src.db.models import OutboxEvent
    with SessionLocal() as db:
        q = db.query(OutboxEvent)
        if kinds:
            q = q.filter(OutboxEvent.kind.in_(kinds))
        return [(e.kind, e.status) for e in q]


def _make_due(SessionLocal):
    from src.db.models import OutboxEvent
    from src.jobs import outbox
    with SessionLocal() as db:
        db.query(OutboxEvent).update({"next_attempt_at": outbox.utcnow() - timedelta(seconds=1)})
        db.commit()


def test_contract_accepts_generated_events_and_rejects_bad_ones(app_db):
    generate_small(patients=3)
    from src.db.models import OutboxEvent
    with app_db() as db:
        payloads = [e.payload for e in db.query(OutboxEvent) if not str(e.report_id).startswith("bad-")]
    assert payloads and all(contract.validate(p) == [] for p in payloads)
    good = payloads[0]
    assert contract.validate({**good, "schema_version": 99})[0].startswith("unknown schema")
    assert contract.validate({k: v for k, v in good.items() if k != "idempotency_key"})
    assert contract.validate({**good, "pseudo_patient_id": "P001"})       # raw ids are refused
    assert contract.validate("nope") == ["payload is not an object"]


def test_generator_is_deterministic(app_db):
    from src.db.models import Report
    generate_small(patients=5, seed=3)
    with app_db() as db:
        a = sorted((r.id, json.dumps(r.lab_values)) for r in db.query(Report))
    from conftest import reset_app_db
    reset_app_db()
    generate_small(patients=5, seed=3)
    with app_db() as db:
        b = sorted((r.id, json.dumps(r.lab_values)) for r in db.query(Report))
    assert a == b and len(a) > 5


def test_outbox_to_bronze_exactly_once(app_db, lake):
    counts = generate_small()
    n_analytics = len(_outbox(app_db, ("report.analysed", "review.decided", "llm.call", "job.finished")))
    res = consume(app_db, lake, batch_size=100)
    assert res["written"] == n_analytics - counts["bad_events"] and res["quarantined"] == counts["bad_events"]
    assert lake.read(EVENTS).num_rows == res["written"]
    assert lake.read(QUARANTINE).num_rows == 2
    assert {s for _, s in _outbox(app_db)} == {"done"}
    assert consume(app_db, lake)["claimed"] == 0                     # nothing left to claim


def test_redelivery_after_crash_is_deduplicated(app_db, lake):
    generate_small(patients=5)
    with pytest.raises(RuntimeError):
        consume(app_db, lake, batch_size=10_000, _fail_after_append=True)   # crash after the append
    written_once = lake.read(EVENTS).num_rows
    assert written_once > 0 and {s for _, s in _outbox(app_db)} == {"pending"}
    _make_due(app_db)
    res = consume(app_db, lake, batch_size=10_000)
    assert res["written"] == 0 and res["duplicates"] == written_once      # all redelivered, none re-written
    assert lake.read(EVENTS).num_rows == written_once


def test_same_batch_twice_and_duplicates_inside_a_batch(lake, app_db):
    generate_small(patients=2)
    from src.db.models import OutboxEvent
    with app_db() as db:
        recs = [{"payload": e.payload, "source_outbox_id": e.id, "kind": e.kind}
                for e in db.query(OutboxEvent) if not e.report_id.startswith("bad-")]
    first = lake.append_events(recs + recs[:3])
    assert first["written"] == len(recs) and first["duplicates"] == 3
    assert lake.append_events(recs)["written"] == 0
    assert len(lake.table(EVENTS).metadata.snapshots) == 1                 # nothing new was committed


def test_replay_round_trip_is_idempotent(app_db, lake, tmp_path):
    generate_small(patients=4)
    consume(app_db, lake)
    path = tmp_path / "events.jsonl"
    n = replay.export(lake, path)
    from medlake.lake import Lake
    other = Lake(tmp_path / "other")
    assert replay.load(other, path)["written"] == n
    assert replay.load(other, path)["written"] == 0
    assert replay.rebuild(other, path)["written"] == n
    keys = lambda L: sorted(L.read(EVENTS, fields=("idempotency_key",)).column(0).to_pylist())  # noqa: E731
    assert keys(other) == keys(lake)


def test_tombstone_deletes_patient_and_purges_history(app_db, lake):
    from medlake.backend import pseudonym
    from src.privacy.erasure import erase_patient
    generate_small(patients=4)
    consume(app_db, lake)
    victim = pseudonym("p", "SYN0001")
    assert lake.read(EVENTS).filter(__import__("pyarrow").compute.equal(
        lake.read(EVENTS).column("pseudo_patient_id"), victim)).num_rows > 0
    with app_db() as db:
        erase_patient(db, "SYN0001", actor="test", role="clinician")
    assert ("patient.erased", "pending") in _outbox(app_db)
    res = consume(app_db, lake)
    assert res["erased_rows"] > 0
    ids = set(lake.read(EVENTS, fields=("pseudo_patient_id",)).column(0).to_pylist())
    assert victim not in ids
    t = lake.table(EVENTS)
    assert len(t.metadata.snapshots) == 1                                  # older snapshots expired
    referenced = {f.replace("\\", "/") for f in t.inspect.files().column("file_path").to_pylist()}
    on_disk = {p.as_posix() for p in (lake.root / "warehouse" / "bronze" / "events" / "data").rglob("*.parquet")}
    assert on_disk == referenced                                           # no orphaned data files left
