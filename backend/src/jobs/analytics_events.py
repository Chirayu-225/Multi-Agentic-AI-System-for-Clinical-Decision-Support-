"""
src/jobs/analytics_events.py

Analytics events for the data platform (see docs/DATA_PLATFORM_DESIGN.md and data/).

Each event is staged in the transactional outbox in the SAME transaction as the data it describes,
so an event exists if and only if that data committed. A separate consumer (data/medlake) claims
these kinds and appends them to the lake; the history-store relay never sees them.

OFF by default (ENABLE_ANALYTICS_EVENTS). With no consumer running, pending events would only pile
up. When enabled, ANALYTICS_PSEUDONYM_KEY must also be set: payloads carry keyed pseudonyms
(HMAC-SHA256) instead of patient and report ids, and without the key nothing is emitted - there is
no fallback key.

Payloads hold no names, filenames, report text or raw ids. Text read from a report is never copied:
test names and units are sent only if they are on the fixed lists below (KNOWN_TESTS, KNOWN_UNITS),
otherwise as the literal "UNMAPPED". They do hold report dates, coarse age, sex and the values of
known tests (pseudonymous, not anonymous): the lake is an internal store.

Emission never fails the caller: building a payload is wrapped, and a problem is logged and the
event skipped.
"""
import hashlib
import hmac
import logging
import os
import re
import uuid
from datetime import date, datetime, timezone

from sqlalchemy.orm import Session

from src.jobs import outbox

logger = logging.getLogger("medsight.analytics")

REPORT_ANALYSED = "report.analysed"
REVIEW_DECIDED = "review.decided"
LLM_CALL = "llm.call"
JOB_FINISHED = "job.finished"
PATIENT_ERASED = "patient.erased"
KINDS = (REPORT_ANALYSED, REVIEW_DECIDED, LLM_CALL, JOB_FINISHED, PATIENT_ERASED)
SCHEMA_VERSION = 1

_warned_no_key = False

UNMAPPED = "UNMAPPED"

# Test names that may be sent: the ICMR-graded keys plus the other tests the data platform maps to
# LOINC (data/dbt/seeds/loinc_map.csv; a data test keeps the two in step).
KNOWN_TESTS = frozenset({
    "hemoglobin", "hba1c", "glucose_fasting", "glucose_postprandial", "creatinine", "wbc", "platelets",
    "sodium", "potassium", "total_bilirubin", "alt", "ast", "tsh",
    "vitamin d 25 oh", "25 oh vitamin d", "serum ferritin", "ferritin", "total cholesterol",
    "triglycerides", "hdl cholesterol",
})

# Unit spellings that may be sent, matched ignoring case and spaces.
KNOWN_UNITS = (
    "g/dL", "gm/dL", "g/L", "mg/dL", "µg/dL", "ug/dL", "ng/mL", "pg/mL", "mmol/L", "µmol/L", "umol/L",
    "mmol/mol", "mEq/L", "U/L", "IU/L", "mIU/L", "µIU/mL", "uIU/mL", "%", "ratio", "fL", "pg",
    "cells/mcL", "cells/µL", "cells/uL", "cells/cumm", "cells/mm3", "/cumm", "/µL", "/uL",
    "10^3/µL", "10^3/uL", "x10^3/µL", "x10^3/uL", "thou/µL", "thou/uL", "thou/cumm",
    "lakh/µL", "lakh/uL", "lakh/cumm", "lakhs/µL", "lakhs/uL", "lakhs/cumm",
)


def _unit_lookup(unit: str) -> str:
    return "".join(unit.split()).lower().replace("\u03bc", "\u00b5")      # Greek mu -> micro sign


_UNITS = {_unit_lookup(u): u for u in KNOWN_UNITS}


def _known_unit(unit) -> str:
    """The listed spelling of a unit, "" when there is none, otherwise UNMAPPED."""
    text = str(unit or "").strip()
    return _UNITS.get(_unit_lookup(text), UNMAPPED) if text else ""


def _known_date(value) -> str | None:
    """report_date is free text from the upload form: send it only if it is a real YYYY-MM-DD."""
    text = str(value or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def enabled() -> bool:
    """True only when switched on AND a pseudonym key is configured."""
    global _warned_no_key
    if os.getenv("ENABLE_ANALYTICS_EVENTS", "false").strip().lower() not in ("1", "true", "yes", "on"):
        return False
    if not os.getenv("ANALYTICS_PSEUDONYM_KEY"):
        if not _warned_no_key:
            logger.warning("ENABLE_ANALYTICS_EVENTS is on but ANALYTICS_PSEUDONYM_KEY is not set; "
                           "no analytics events will be emitted")
            _warned_no_key = True
        return False
    return True


def pseudonym(kind: str, raw_id: str) -> str:
    """Stable keyed pseudonym: 'p_' for patients, 'r_' for reports, 'c_' for clinicians.
    Same input + key -> same output, so the lake can join and erasure can find rows."""
    key = os.environ["ANALYTICS_PSEUDONYM_KEY"].encode()
    digest = hmac.new(key, f"{kind}:{raw_id}".encode(), hashlib.sha256).hexdigest()[:20]
    return f"{kind}_{digest}"


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _envelope(kind: str, key: str, occurred_at: datetime, patient_pseudo: str | None,
              report_pseudo: str | None, data: dict) -> dict:
    return {"schema": kind, "schema_version": SCHEMA_VERSION, "event_id": str(uuid.uuid4()),
            "idempotency_key": key, "occurred_at": _iso(occurred_at),
            "pseudo_patient_id": patient_pseudo, "pseudo_report_id": report_pseudo, "data": data}


def _stage(db: Session, kind: str, *, report_id: str, patient_id: str, build) -> None:
    if not enabled():
        return
    try:
        payload = build()
    except Exception:  # noqa: BLE001 - analytics must never break the clinical path
        logger.exception("could not build analytics event %s", kind)
        return
    outbox.add(db, kind=kind, report_id=report_id, patient_id=patient_id, payload=payload)


def _num(v):
    try:
        return float(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


# ── Producers ──────────────────────────────────────────────────────────────────

def report_analysed(db: Session, *, report, run=None, uploaded_at: datetime | None = None) -> None:
    """One per analysed report. `run` is its AgentRun (model, prompt versions, tokens)."""
    def build():
        from src.flagging.demographics import normalize_age, normalize_sex
        from src.flagging.risk_flagging import _canonical_name, flag_lab_values, normalize_severity

        entities = report.entities or {}
        pat = entities.get("patient", {}) or {}
        gender, age_raw = pat.get("gender"), pat.get("age")
        age = normalize_age(age_raw)
        results = []
        for lab in report.lab_values or []:
            flags = flag_lab_values([lab], gender, age_raw)
            f = flags[0] if flags else {}
            sev = normalize_severity(f.get("severity")) if f else None
            canonical = _canonical_name(str(lab.get("test", "")))
            known = canonical in KNOWN_TESTS
            name = canonical if known else UNMAPPED
            results.append({
                "test": name,
                "canonical": name,
                # An unknown "test" may be any line of the report (a phone number, say): no numbers.
                "value": _num(lab.get("value")) if known else None,
                "unit": _known_unit(lab.get("unit")),
                "ref_low": _num(lab.get("ref_low")) if known else None,
                "ref_high": _num(lab.get("ref_high")) if known else None,
                "app_severity": sev.value if sev else None,
                "app_direction": f.get("direction"),
                "unmapped": bool(f.get("unmapped", False)) if f else None,
            })
        ver = report.verification or {}
        return _envelope(REPORT_ANALYSED, f"{REPORT_ANALYSED}:{pseudonym('r', report.id)}", report.created_at or datetime.utcnow(),
                         pseudonym("p", report.patient_id), pseudonym("r", report.id), {
            "report_date": _known_date(report.report_date),
            "uploaded_at": _iso(uploaded_at),
            "analysed_at": _iso(datetime.utcnow()),
            "source_type": report.source_type,
            "pages": report.pages,
            "analysis_status": report.analysis_status,
            "initial_review_status": report.review_status,
            "has_critical": bool(report.has_critical),
            "patient": {"sex": normalize_sex(gender), "age_years": None if age is None else min(int(age), 90)},
            "verification": {
                "clinical_unverified": bool(ver.get("clinical_unverified")),
                "patient_unverified": bool(ver.get("patient_unverified")),
                "clinical_corrected": bool(ver.get("clinical_corrected")),
                "patient_corrected": bool(ver.get("patient_corrected")),
                "missing_critical": len(ver.get("clinical_missing_critical") or []),
            },
            "grounding_warnings": len(report.grounding_warnings or []),
            "security_warnings": len(report.security_warnings or []),
            "run": None if run is None else {
                "model": run.model, "prompt_versions": run.prompt_versions or {},
                "duration_ms": run.duration_ms, "llm_calls": run.llm_calls,
                "input_tokens": run.input_tokens or 0, "output_tokens": run.output_tokens or 0,
                "was_corrected": str(run.was_corrected).lower() == "true"},
            "results": results,
        })
    _stage(db, REPORT_ANALYSED, report_id=report.id, patient_id=report.patient_id, build=build)


def review_decided(db: Session, *, report, decision: str, previous_status: str, new_status: str,
                   reviewer: str, edited_fields: list, warnings_count: int) -> None:
    def build():
        return _envelope(REVIEW_DECIDED, f"{REVIEW_DECIDED}:{pseudonym('r', report.id)}:{new_status}",
                         report.reviewed_at or datetime.utcnow(),
                         pseudonym("p", report.patient_id), pseudonym("r", report.id), {
            "decision": decision, "previous_status": previous_status, "new_status": new_status,
            "decided_at": _iso(report.reviewed_at or datetime.utcnow()),
            "report_created_at": _iso(report.created_at),
            "reviewer": pseudonym("c", reviewer),
            "edited": bool(edited_fields), "edited_fields": sorted(edited_fields),
            "edit_ratio": report.edit_ratio if edited_fields else 0.0,
            "edit_words_changed": report.edit_words_changed if edited_fields else 0,
            "warnings_count": warnings_count,
            "warnings_acknowledged": bool(report.warnings_acknowledged),
        })
    _stage(db, REVIEW_DECIDED, report_id=report.id, patient_id=report.patient_id, build=build)


def llm_calls(db: Session, *, rows: list, patient_id: str) -> None:
    """One event per llm_calls row. Call after flush, so each row has its id (the idempotency key)."""
    for row in rows:
        def build(row=row):
            return _envelope(LLM_CALL, f"{LLM_CALL}:{row.id}", row.created_at or datetime.utcnow(),
                             pseudonym("p", patient_id), pseudonym("r", row.report_id), {
                "purpose": row.purpose, "model": row.model, "prompt_version": row.prompt_version,
                "attempt": row.attempt, "status": row.status, "error_class": row.error_class,
                "latency_ms": row.latency_ms, "input_tokens": row.input_tokens or 0,
                "output_tokens": row.output_tokens or 0, "cost_usd": row.cost_usd or 0.0,
            })
        _stage(db, LLM_CALL, report_id=row.report_id, patient_id=patient_id, build=build)


def job_finished(db: Session, *, job_id: str, status: str) -> None:
    """Call after the terminal UPDATE and before commit."""
    if not enabled():
        return
    from src.db.models import UploadJob
    row = db.get(UploadJob, job_id)
    if row is None:
        return
    db.refresh(row)

    def build():
        return _envelope(JOB_FINISHED, f"{JOB_FINISHED}:{pseudonym('r', job_id)}:{status}", row.finished_at or datetime.utcnow(),
                         pseudonym("p", row.patient_id), pseudonym("r", job_id), {
            "status": status, "attempts": row.attempts, "max_attempts": row.max_attempts,
            "created_at": _iso(row.created_at), "started_at": _iso(row.started_at),
            "finished_at": _iso(row.finished_at), "stage": row.stage,
        })
    _stage(db, JOB_FINISHED, report_id=job_id, patient_id=row.patient_id, build=build)


def patient_erased(db: Session, *, patient_id: str) -> None:
    """Tombstone, so the lake deletes the patient too. Written whenever a pseudonym key exists, even
    with events switched off: the lake may hold rows from when they were on. Stored under the
    PSEUDONYM: the outbox row outlives the patient's other rows until it is consumed and pruned."""
    if not os.getenv("ANALYTICS_PSEUDONYM_KEY"):
        return
    p = pseudonym("p", patient_id)
    outbox.add(db, kind=PATIENT_ERASED, report_id="erasure", patient_id=p,
               payload=_envelope(PATIENT_ERASED, f"{PATIENT_ERASED}:{p}", datetime.utcnow(), p, None,
                                 {"erased_at": _iso(datetime.utcnow())}))
