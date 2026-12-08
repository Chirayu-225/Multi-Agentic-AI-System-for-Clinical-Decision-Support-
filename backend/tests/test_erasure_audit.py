"""An erasure that stops part-way leaves an audit entry saying what was and was not cleared."""
import pytest

from src.db.models import AuditEvent, Patient
from src.db.session import SessionLocal
from src.privacy import erasure
from src.security.audit import verify_chain

from tests.patching import patch_used
from tests.test_api_flow import CLIN, client, fresh_state, login, upload  # noqa: F401


@pytest.fixture()
def patient(client, monkeypatch):  # noqa: F811
    patch_used(monkeypatch, "chroma_store", lambda **k: None)
    patch_used(monkeypatch, "delete_patient_history", lambda *a, **k: True)
    upload(client, login(client, CLIN), report_id="er-1", patient_id="P001")
    return "P001"


def _last():
    with SessionLocal() as db:
        assert verify_chain(db)["ok"]
        return db.query(AuditEvent).filter(AuditEvent.action == "patient.delete").order_by(AuditEvent.id.desc()).first()


def _erase(patient_id, **kw):
    with SessionLocal() as db:
        erasure.erase_patient(db, patient_id, actor="dr.rao", role="clinician", **kw)


def test_a_later_store_failing_is_audited_with_what_was_already_cleared(patient):
    def broken(pid):
        raise OSError("disk gone")
    with pytest.raises(erasure.ErasureFailed):
        _erase(patient, extra_erasers={"lake_rows_deleted": broken})
    ev = _last()
    assert ev.outcome == "failure" and ev.resource == f"patient:{patient}"
    assert ev.detail["failed_store"] == "lake_rows_deleted" and ev.detail["history_store_cleared"] is True
    with SessionLocal() as db:
        assert db.query(Patient).filter(Patient.id == patient).count() == 1


def test_a_database_failure_after_the_audit_entry_is_audited_too(patient, monkeypatch):
    def broken(db, patient_id):
        raise RuntimeError("database gone")
    monkeypatch.setattr(erasure.outbox, "delete_for_patient", broken)
    with pytest.raises(RuntimeError):
        _erase(patient)
    ev = _last()
    assert ev.outcome == "failure" and ev.detail["failed_store"] == "database"
    with SessionLocal() as db:
        assert db.query(Patient).filter(Patient.id == patient).count() == 1
