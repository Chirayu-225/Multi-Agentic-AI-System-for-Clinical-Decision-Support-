"""A failed lake write must never look like success: the run fails, an alert is written, and the
events stay pending and retryable until they are really in the lake."""
import json
import os
from datetime import timedelta

import pytest

from conftest import generate_small, reset_app_db


@pytest.fixture()
def lake_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_LAKE_DIR", str(tmp_path / "lake"))
    monkeypatch.delenv("ALERT_WEBHOOK_URL", raising=False)
    reset_app_db()
    generate_small(patients=6)
    return tmp_path / "lake"


def _break_lake(mp):
    from medlake.lake import Lake

    def fail(self, records, ingested_at=None):
        raise OSError("injected lake write failure")
    mp.setattr(Lake, "append_events", fail)


def _rows():
    from src.db.models import OutboxEvent
    from src.db.session import SessionLocal
    from src.jobs import analytics_events as ae
    with SessionLocal() as db:
        return [(e.status, e.attempts, e.payload is not None)
                for e in db.query(OutboxEvent).filter(OutboxEvent.kind.in_(ae.KINDS))]


def _make_due(**values):
    from src.db.models import OutboxEvent
    from src.db.session import SessionLocal
    from src.jobs import outbox
    with SessionLocal() as db:
        db.query(OutboxEvent).update({"next_attempt_at": outbox.utcnow() - timedelta(seconds=1), **values})
        db.commit()


def _alerts(root):
    path = root / "alerts.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _run():
    from orchestration.definitions import medlake_pipeline
    return medlake_pipeline.execute_in_process(raise_on_error=False)


def test_failed_lake_write_fails_the_run_until_the_events_are_written(lake_env, monkeypatch):
    total = len(_rows())
    with monkeypatch.context() as mp:
        _break_lake(mp)
        assert not _run().success
    assert _alerts(lake_env)[-1]["step"] == "ingest_outbox"
    rows = _rows()
    assert len(rows) == total and {(s, p) for s, _, p in rows} == {("pending", True)}    # nothing lost or done

    # The lake is back but the events are still backing off: still not a success.
    before = len(_alerts(lake_env))
    assert not _run().success
    assert len(_alerts(lake_env)) == before + 1
    assert _alerts(lake_env)[-1]["step"] == "ingest_outbox"      # the ingest itself, not a later step
    assert {s for s, *_ in _rows()} == {"pending"}

    _make_due()
    assert _run().success
    assert {s for s, *_ in _rows()} == {"done"}


def test_events_are_never_given_up_on(lake_env, monkeypatch):
    _break_lake(monkeypatch)
    _make_due(attempts=5000)                       # an outage of many runs
    assert not _run().success
    assert {s for s, *_ in _rows()} == {"pending"}


def test_command_line_run_fails_and_alerts(lake_env, monkeypatch):
    from medlake import pipeline
    _break_lake(monkeypatch)
    assert pipeline.main(["run", "--database-url", os.environ["DATABASE_URL"]]) == 1
    assert _alerts(lake_env)[-1]["step"] == "ingest_outbox"
    assert "SYN" not in json.dumps(_alerts(lake_env))
