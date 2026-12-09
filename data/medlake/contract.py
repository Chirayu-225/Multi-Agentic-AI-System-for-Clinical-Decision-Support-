"""The event contract (docs/DATA_PLATFORM_DESIGN.md section b).

Every analytics event is an envelope with a per-kind `data` object. `validate()` returns the list
of problems (empty = valid); the consumer quarantines anything invalid instead of guessing.
Versioning: `schema_version` is per kind. Additive optional fields keep the version; anything else
bumps it and a new schema is added here (old versions stay valid for replay)."""
from jsonschema import Draft202012Validator

_TS = {"type": ["string", "null"], "pattern": r"^\d{4}-\d{2}-\d{2}T"}
_NUM = {"type": ["number", "null"]}
_INT = {"type": ["integer", "null"]}
_STR = {"type": ["string", "null"]}

ENVELOPE = {
    "type": "object",
    "required": ["schema", "schema_version", "event_id", "idempotency_key", "occurred_at", "data"],
    "properties": {
        "schema": {"type": "string"},
        "schema_version": {"type": "integer", "minimum": 1},
        "event_id": {"type": "string", "minLength": 8},
        "idempotency_key": {"type": "string", "minLength": 3},
        "occurred_at": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}T"},
        "pseudo_patient_id": {"type": ["string", "null"], "pattern": r"^p_[0-9a-f]{20}$"},
        "pseudo_report_id": {"type": ["string", "null"], "pattern": r"^r_[0-9a-f]{20}$"},
        "data": {"type": "object"},
    },
}

_RESULT = {
    "type": "object", "required": ["test", "value", "unit"],
    "properties": {"test": {"type": "string"}, "canonical": _STR, "value": _NUM, "unit": _STR,
                   "ref_low": _NUM, "ref_high": _NUM, "app_severity": _STR, "app_direction": _STR},
}

DATA_SCHEMAS = {
    ("report.analysed", 1): {
        "type": "object", "required": ["report_date", "results", "patient", "verification"],
        "properties": {
            "report_date": {"type": ["string", "null"]},
            "uploaded_at": _TS, "analysed_at": _TS,
            "has_critical": {"type": "boolean"},
            "patient": {"type": "object", "properties": {
                "sex": {"enum": ["male", "female", None]},
                "age_years": {"type": ["integer", "null"], "minimum": 0, "maximum": 90}}},
            "verification": {"type": "object"},
            "run": {"type": ["object", "null"]},
            "results": {"type": "array", "items": _RESULT},
        },
    },
    ("review.decided", 1): {
        "type": "object", "required": ["decision", "new_status", "decided_at"],
        "properties": {"decision": {"enum": ["approve", "reject"]},
                       "new_status": {"enum": ["approved", "rejected"]},
                       "previous_status": _STR, "decided_at": _TS, "report_created_at": _TS,
                       "reviewer": {"type": "string", "pattern": r"^c_[0-9a-f]{20}$"},
                       "edited": {"type": "boolean"}, "edit_ratio": _NUM, "edit_words_changed": _INT},
    },
    ("llm.call", 1): {
        "type": "object", "required": ["purpose", "status"],
        "properties": {"purpose": {"type": "string"}, "model": _STR, "prompt_version": _STR,
                       "attempt": _INT, "status": {"type": "string"}, "latency_ms": _INT,
                       "input_tokens": _INT, "output_tokens": _INT, "cost_usd": _NUM},
    },
    ("job.finished", 1): {
        "type": "object", "required": ["status", "attempts"],
        "properties": {"status": {"enum": ["complete", "failed"]}, "attempts": {"type": "integer"},
                       "max_attempts": _INT, "created_at": _TS, "finished_at": _TS},
    },
    ("patient.erased", 1): {"type": "object"},
}

KINDS = sorted({k for k, _ in DATA_SCHEMAS})
_ENV_V = Draft202012Validator(ENVELOPE)
_DATA_V = {k: Draft202012Validator(s) for k, s in DATA_SCHEMAS.items()}


def _msg(where: str, e) -> str:
    """Where and which rule failed, never the offending VALUE (it could be a raw identifier, and
    reasons are kept in the quarantine table)."""
    path = "/".join(str(p) for p in e.absolute_path) or "(root)"
    return f"{where}: {path} fails {e.validator}"


def validate(envelope) -> list[str]:
    if not isinstance(envelope, dict):
        return ["payload is not an object"]
    errors = [_msg("envelope", e) for e in _ENV_V.iter_errors(envelope)]
    if errors:
        return errors
    v = _DATA_V.get((envelope["schema"], envelope["schema_version"]))
    if v is None:
        return [f"unknown schema {envelope['schema']} v{envelope['schema_version']}"]
    return [_msg("data", e) for e in v.iter_errors(envelope["data"])]
