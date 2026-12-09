"""Analytics events for the data platform (src/jobs/analytics_events.py): staged in the outbox in the
same transaction as their data, off by default, pseudonymous, and never claimed by the history relay."""
import json
from datetime import timedelta

import pytest

from tests.patching import patch_used
from src.db.models import LlmCall, OutboxEvent
from src.db.session import SessionLocal
from src.jobs import analytics_events as ae, outbox
from src.pipeline import upload as upload_mod

from tests.test_api_flow import (  # noqa: F401
    APPROVE, CLIN, client, fresh_state, login, upload,
)

KEY = "test-pseudonym-key-0123456789"


@pytest.fixture()
def analytics_on(monkeypatch):
    monkeypatch.setenv("ENABLE_ANALYTICS_EVENTS", "true")
    monkeypatch.setenv("ANALYTICS_PSEUDONYM_KEY", KEY)
    patch_used(monkeypatch, "chroma_store", lambda **k: None)


def _events(kinds=ae.KINDS):
    with SessionLocal() as db:
        return [(e.kind, e.status, e.report_id, e.patient_id, e.payload)
                for e in db.query(OutboxEvent).filter(OutboxEvent.kind.in_(kinds)).order_by(OutboxEvent.id)]


def test_off_by_default(client, monkeypatch):
    monkeypatch.delenv("ENABLE_ANALYTICS_EVENTS", raising=False)
    patch_used(monkeypatch, "chroma_store", lambda **k: None)
    upload(client, login(client, CLIN), report_id="a-0")
    assert _events() == []


def test_enabled_without_key_emits_nothing(client, monkeypatch):
    monkeypatch.setenv("ENABLE_ANALYTICS_EVENTS", "true")
    monkeypatch.delenv("ANALYTICS_PSEUDONYM_KEY", raising=False)
    patch_used(monkeypatch, "chroma_store", lambda **k: None)
    upload(client, login(client, CLIN), report_id="a-1")
    assert _events() == []


def test_upload_emits_report_and_job_events_with_pseudonyms_only(client, analytics_on):
    rid = "rawid-zz2"          # not hex: it cannot appear by chance inside a random event_id
    upload(client, login(client, CLIN), report_id=rid, patient_id="P001")
    evs = _events()
    kinds = [k for k, *_ in evs]
    assert "report.analysed" in kinds and "job.finished" in kinds
    rep = next(p for k, _, _, _, p in evs if k == "report.analysed")
    assert rep["schema_version"] == 1 and rep["idempotency_key"] == "report.analysed:" + ae.pseudonym("r", rid)
    assert rep["pseudo_patient_id"] == ae.pseudonym("p", "P001") != "P001"
    assert rep["pseudo_report_id"].startswith("r_")
    assert rep["data"]["results"], "lab results are carried"
    assert {"test", "canonical", "value", "unit", "app_severity"} <= set(rep["data"]["results"][0])
    assert rep["data"]["run"]["prompt_versions"]
    blob = json.dumps([p for *_, p in evs])
    for raw in ("P001", rid, "r.pdf", "Priya", "9876543210"):       # no raw ids, filename or PHI
        assert raw not in blob


def test_history_relay_never_claims_analytics_events(client, analytics_on):
    upload(client, login(client, CLIN), report_id="a-3")
    with SessionLocal() as db:                                     # make everything due, drain like the relay
        db.query(OutboxEvent).update({"next_attempt_at": outbox.utcnow() - timedelta(seconds=1)})
        db.commit()
    outbox.drain(SessionLocal, lambda ev: pytest.fail(f"relay got {ev['kind']}"), kinds=(outbox.HISTORY_INDEX,))
    assert {s for k, s, *_ in _events()} == {"pending"}
    with SessionLocal() as db:
        assert db.query(OutboxEvent).filter(OutboxEvent.kind == outbox.HISTORY_INDEX).one().status == "done"


def test_review_decision_emits_event_and_rejection_keeps_analytics(client, analytics_on, monkeypatch):
    patch_used(monkeypatch, "delete_report_history", lambda *a, **k: None)
    h = login(client, CLIN)
    upload(client, h, report_id="a-4")
    upload(client, h, report_id="a-5")
    assert client.post("/report/a-4/review", headers=h, json=APPROVE).status_code == 200
    assert client.post("/report/a-5/review", headers=h, json={"decision": "reject", "note": "bad scan"}).status_code == 200
    decided = {p["idempotency_key"]: p for k, _, _, _, p in _events(("review.decided",))}
    r4, r5 = ae.pseudonym("r", "a-4"), ae.pseudonym("r", "a-5")
    assert set(decided) == {f"review.decided:{r4}:approved", f"review.decided:{r5}:rejected"}
    d = decided[f"review.decided:{r4}:approved"]["data"]
    assert d["decision"] == "approve" and d["reviewer"].startswith("c_") and "dr.rao" not in json.dumps(d)
    # rejection cancels the history write but not the report's analytics event
    assert [s for k, s, rid, *_ in _events(("report.analysed",)) if rid == "a-5"] == ["pending"]


def test_llm_call_rows_and_events_commit_together(analytics_on):
    calls = [{"purpose": "summarizer", "model": "m1", "attempt": 1, "status": "ok", "error_class": None,
              "latency_ms": 900, "input_tokens": 1000, "output_tokens": 200}]
    upload_mod._persist_llm_calls("a-6", calls, "P001")
    with SessionLocal() as db:
        row = db.query(LlmCall).filter(LlmCall.report_id == "a-6").one()
    evs = _events(("llm.call",))
    assert len(evs) == 1 and evs[0][4]["idempotency_key"] == f"llm.call:{row.id}"
    assert evs[0][4]["data"]["cost_usd"] == pytest.approx(row.cost_usd)


def test_event_and_data_roll_back_together(analytics_on):
    from src.db.models import Patient, Report
    with SessionLocal() as db:
        db.add(Patient(id="P777"))
        r = Report(id="a-7", patient_id="P777", lab_values=[], report_date="2026-01-01")
        db.add(r)
        db.flush()
        ae.report_analysed(db, report=r)
        db.rollback()
    assert _events() == []


def test_erasure_leaves_only_a_pseudonymous_tombstone(client, analytics_on):
    h = login(client, CLIN)
    upload(client, h, report_id="a-8", patient_id="P001")
    assert client.delete("/patient/P001", headers=h).status_code == 200
    evs = _events()
    assert [k for k, *_ in evs] == ["patient.erased"]
    assert evs[0][3] == ae.pseudonym("p", "P001") and "P001" not in json.dumps(evs[0][4])


def test_erasure_removes_finished_upload_jobs(client, monkeypatch):
    from src.db.models import UploadJob
    patch_used(monkeypatch, "chroma_store", lambda **k: None)
    h = login(client, CLIN)
    upload(client, h, report_id="a-9", patient_id="P001")
    with SessionLocal() as db:
        assert db.query(UploadJob).filter(UploadJob.patient_id == "P001").count() == 1
    assert client.delete("/patient/P001", headers=h).status_code == 200
    with SessionLocal() as db:
        assert db.query(UploadJob).filter(UploadJob.patient_id == "P001").count() == 0


def test_erasure_writes_the_tombstone_even_with_events_switched_off(client, monkeypatch):
    monkeypatch.setenv("ENABLE_ANALYTICS_EVENTS", "false")
    monkeypatch.setenv("ANALYTICS_PSEUDONYM_KEY", KEY)
    patch_used(monkeypatch, "chroma_store", lambda **k: None)
    h = login(client, CLIN)
    upload(client, h, report_id="a-10", patient_id="P001")
    assert _events() == []
    assert client.delete("/patient/P001", headers=h).status_code == 200
    assert [(k, pid) for k, _, _, pid, _ in _events()] == [("patient.erased", ae.pseudonym("p", "P001"))]
