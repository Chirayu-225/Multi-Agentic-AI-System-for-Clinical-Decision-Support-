"""
src/privacy/erasure.py

Erase one patient from every store the backend owns, in the order that fails safe:

  1. the vector store (ChromaDB) - if this fails, NOTHING is deleted and the caller gets an error;
  2. any extra stores the caller passes (the data platform passes the lake, see data/medlake/privacy.py),
     same rule: a failure stops the erasure before the database is touched;
  3. the audit entry (critical: an erasure that cannot be audited does not happen);
  4. database rows: agent runs, model-call trace, finished upload jobs (they keep the patient id and
     the original filename until pruned), outbox events, reports, the patient;
     plus a `patient.erased` tombstone event whenever ANALYTICS_PSEUDONYM_KEY is set.

An erasure that stops part-way is audited too (outcome "failure": which store failed and what had
already been cleared).

Used by DELETE /patient/{id}.
"""
import logging
from typing import Callable

from sqlalchemy.orm import Session

from src.db.models import AgentRun, LlmCall, Patient, UploadJob
from src.jobs import analytics_events, outbox
from src.security import audit
from src.tools.history_store import delete_patient_history

logger = logging.getLogger("medsight")


class PatientNotFound(Exception):
    pass


class ErasureFailed(Exception):
    """A store could not be cleared; nothing was deleted from the database."""
    def __init__(self, store: str):
        super().__init__(store)
        self.store = store


def audit_failure(patient_id: str, failed_store: str, cleared: dict, *, actor: str, role: str | None,
                  ip: str | None = None) -> None:
    """Not critical: a second failure here must not hide the first."""
    audit.record(actor=actor, role=role, action="patient.delete", resource=f"patient:{patient_id}", ip=ip,
                 outcome="failure", detail={**cleared, "failed_store": failed_store})


def erase_patient(db: Session, patient_id: str, *, actor: str, role: str | None, ip: str | None = None,
                  extra_erasers: dict[str, Callable[[str], int]] | None = None) -> dict:
    """Returns {"reports_deleted", "history_store_cleared", <extra store>: count, ...}."""
    patient = db.query(Patient).filter(Patient.id == patient_id).first()
    if not patient:
        raise PatientNotFound(patient_id)
    n_reports = len(patient.reports)
    try:
        vectors_cleared = delete_patient_history(patient_id)
    except Exception:
        logger.exception("Erasure failed in history store for patient_id=%s", patient_id)
        audit_failure(patient_id, "history store", {}, actor=actor, role=role, ip=ip)
        raise ErasureFailed("history store")
    detail = {"reports_deleted": n_reports, "history_store_cleared": vectors_cleared}
    for name, eraser in (extra_erasers or {}).items():
        try:
            detail[name] = eraser(patient_id)
        except Exception:
            logger.exception("Erasure failed in %s for patient_id=%s", name, patient_id)
            audit_failure(patient_id, name, detail, actor=actor, role=role, ip=ip)
            raise ErasureFailed(name)
    audit.record(actor=actor, role=role, action="patient.delete", resource=f"patient:{patient_id}",
                 ip=ip, critical=True, detail=detail)
    try:
        # agent_runs reference reports by foreign key: they must go first or PostgreSQL refuses the
        # delete (SQLite does not enforce the key, which is how this went unnoticed).
        report_ids = [r.id for r in patient.reports]
        if report_ids:
            db.query(AgentRun).filter(AgentRun.report_id.in_(report_ids)).delete(synchronize_session=False)
            db.query(LlmCall).filter(LlmCall.report_id.in_(report_ids)).delete(synchronize_session=False)
        # Queued/running jobs are left alone: deleting one under a worker would not stop it, and the
        # same race (an upload finishing after the erasure) already exists for reports.
        detail_jobs = db.query(UploadJob).filter(UploadJob.patient_id == patient_id,
                                                 UploadJob.status.in_(("complete", "failed"))
                                                 ).delete(synchronize_session=False)
        outbox.delete_for_patient(db, patient_id)
        analytics_events.patient_erased(db, patient_id=patient_id)
        db.delete(patient)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Erasure failed in the database for patient_id=%s", patient_id)
        audit_failure(patient_id, "database", detail, actor=actor, role=role, ip=ip)
        raise
    detail["upload_jobs_deleted"] = detail_jobs
    logger.warning("Patient record deleted: patient_id=%s by=%s", patient_id, actor)
    return detail
