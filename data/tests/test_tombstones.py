"""An erasure tombstone is never given up on: it stays pending, raises its own alert, does not wait
for the rest of its batch, and one already marked dead is picked up again."""
import json
from datetime import timedelta

import pytest

from conftest import generate_small, reset_app_db


@pytest.fixture()
def env(tmp_path, monkeypatch):
    from medlake.lake import Lake
    monkeypatch.setenv("DATA_LAKE_DIR", str(tmp_path / "lake"))
    monkeypatch.delenv("ALERT_WEBHOOK_URL", raising=False)
    reset_app_db()
    generate_small(patients=3)
    return Lake(tmp_path / "lake")


def _tombstone(**values):
    from src.db.models import OutboxEvent
    from src.db.session import SessionLocal
    from src.jobs import analytics_events as ae, outbox
    with SessionLocal() as db:
        ae.patient_erased(db, patient_id="SYN0001")
        db.commit()
        row = db.query(OutboxEvent).filter(OutboxEvent.kind == ae.PATIENT_ERASED).one()
        for k, v in values.items():
            setattr(row, k, v)
        row.next_attempt_at = outbox.utcnow() - timedelta(seconds=1)
        db.commit()


def _statuses():
    from src.db.models import OutboxEvent
    from src.db.session import SessionLocal
    from src.jobs import analytics_events as ae
    with SessionLocal() as db:
        rows = db.query(OutboxEvent).filter(OutboxEvent.kind.in_(ae.KINDS)).all()
        return ({r.status for r in rows if r.kind == ae.PATIENT_ERASED},
                {r.status for r in rows if r.kind != ae.PATIENT_ERASED and r.payload != None})  # noqa: E711


def test_failing_tombstone_stays_pending_alerts_and_does_not_block_other_events(env, monkeypatch):
    from medlake.consumer import consume
    from medlake.lake import Lake
    from src.db.session import SessionLocal

    def broken(self, pseudo):
        raise OSError("injected")
    monkeypatch.setattr(Lake, "delete_patient", broken)
    _tombstone(attempts=100)
    res = consume(SessionLocal, env)
    assert res["failed"] == 1 and res["written"] > 0 and res["unfinished"] == 1
    tomb, others = _statuses()
    assert tomb == {"pending"} and "pending" not in others
    alerts = [json.loads(line) for line in (env.root / "alerts.jsonl").read_text().splitlines()]
    assert alerts[-1]["step"] == "erasure" and "SYN0001" not in json.dumps(alerts)


def test_a_dead_tombstone_is_picked_up_again(env):
    from medlake.consumer import consume
    from src.db.session import SessionLocal
    _tombstone(status="dead", attempts=8)
    consume(SessionLocal, env)
    assert _statuses()[0] == {"done"}
    assert env.suppressed()
