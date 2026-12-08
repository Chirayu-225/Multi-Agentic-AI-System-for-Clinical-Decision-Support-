"""Seeded synthetic data for the data platform. No real patient data, ever.

Writes patients, reports, upload jobs, agent runs, model-call rows and review decisions into an
app database (a throw-away SQLite file by default) THROUGH the backend's own models and its
analytics-event emitters, so the generated outbox events are exactly what production would emit.
Then `medlake.consumer` drains them into the lake like it would in production.

    python -m synthetic.generator --patients 120 --seed 7            (from data/)

Same seed -> same patients, values and decisions (ids and event_ids aside).
"""
import argparse
import json
import math
import os
import random
from datetime import date, datetime, timedelta
from pathlib import Path

from medlake.backend import use_backend
from medlake.config import lake_dir

SYNTHETIC_KEY = "synthetic-demo-pseudonym-key-not-for-production"

# canonical -> (name spellings, base unit, (mean, sd) for a typical adult, alternative units)
# alternative unit: (unit, convert(value_in_base_unit) -> value printed in that unit, probability)
TESTS = {
    "hemoglobin": (["Hemoglobin", "Haemoglobin (Hb)", "HB"], "g/dL", (13.2, 1.6),
                   [("g/L", lambda v: v * 10, 0.05)]),
    "glucose_fasting": (["Fasting Blood Sugar", "Glucose Fasting", "FBS", "Fasting Plasma Glucose"], "mg/dL",
                        (98, 18), [("mmol/L", lambda v: v / 18.016, 0.15)]),
    "glucose_postprandial": (["PPBS", "Post Prandial Blood Sugar"], "mg/dL", (132, 30),
                             [("mmol/L", lambda v: v / 18.016, 0.10)]),
    "creatinine": (["Serum Creatinine", "Creatinine"], "mg/dL", (0.95, 0.2),
                   [("µmol/L", lambda v: v * 88.42, 0.10)]),
    "wbc": (["Total Leucocyte Count (TLC)", "WBC Count"], "cells/mcL", (7500, 1800),
            [("cells/cumm", lambda v: v, 0.30), ("10^3/µL", lambda v: v / 1000, 0.15)]),
    "platelets": (["Platelet Count", "Platelets"], "cells/mcL", (260000, 60000),
                  [("lakhs/cumm", lambda v: v / 100000, 0.20)]),
    "sodium": (["Serum Sodium", "Sodium"], "mEq/L", (139, 3), [("mmol/L", lambda v: v, 0.4)]),
    "potassium": (["Serum Potassium", "Potassium"], "mEq/L", (4.3, 0.4), [("mmol/L", lambda v: v, 0.4)]),
    "total_bilirubin": (["Total Bilirubin", "Serum Bilirubin (Total)"], "mg/dL", (0.8, 0.3),
                        [("µmol/L", lambda v: v * 17.1, 0.10)]),
    "alt": (["SGPT (ALT)", "ALT"], "U/L", (30, 12), [("IU/L", lambda v: v, 0.3)]),
    "ast": (["SGOT (AST)", "AST"], "U/L", (28, 10), [("IU/L", lambda v: v, 0.3)]),
    "tsh": (["TSH", "Thyroid Stimulating Hormone"], "mIU/L", (2.3, 1.1), [("µIU/mL", lambda v: v, 0.4)]),
    "hba1c": (["HbA1c", "Glycated Haemoglobin (HbA1c)"], "%", (5.6, 0.5),
              [("mmol/mol", lambda v: (v - 2.15) * 10.929, 0.10)]),
    # LOINC-mapped tests without an ICMR range in the app
    "vitamin d": (["Vitamin D (25-OH)", "25-OH Vitamin D"], "ng/mL", (24, 9), []),
    "ferritin": (["Serum Ferritin", "Ferritin"], "ng/mL", (90, 50), []),
    "total cholesterol": (["Total Cholesterol"], "mg/dL", (185, 35), [("mmol/L", lambda v: v / 38.67, 0.1)]),
    "triglycerides": (["Triglycerides"], "mg/dL", (140, 50), []),
    "hdl cholesterol": (["HDL Cholesterol"], "mg/dL", (48, 10), []),
}
UNMAPPED = [("Serum Zylophase", "U/L", (40, 10)), ("Anti-XYZ Index", "ratio", (1.1, 0.4)),
            ("Blood Urea", "mg/dL", (28, 8))]
CRITICAL = {"hemoglobin": [6.2], "glucose_fasting": [42, 540], "potassium": [2.3, 6.9], "sodium": [117, 162],
            "platelets": [38000], "wbc": [1600, 34000], "creatinine": [11.5]}
CORE_PANEL = ["hemoglobin", "glucose_fasting", "creatinine", "wbc", "platelets"]

PROMPTS = [  # (from date, summarizer version, edit probability, verifier-failure probability)
    (date(2000, 1, 1), "summarizer@1a2b3c4d5e", 0.42, 0.07),
    (date(2025, 9, 1), "summarizer@6f7a8b9c0d", 0.22, 0.03),
]
MODELS = [(date(2000, 1, 1), "gemini-3.6-flash"), (date(2025, 11, 1), "gemini-3.8-flash")]
FALLBACK = "gemini-3.6-flash"


def _pick_dated(table, d):
    return [row for row in table if row[0] <= d][-1]


def _cost(tin, tout):
    return round((tin * 0.30 + tout * 2.50) / 1_000_000, 8)


class Gen:
    def __init__(self, seed: int):
        self.r = random.Random(seed)

    def patient(self, i: int) -> dict:
        r = self.r
        sex = r.choice(["Male", "Female", "M", "F"]) if r.random() > 0.05 else None
        age = r.choice([r.randint(8, 17), r.randint(18, 64), r.randint(18, 64), r.randint(65, 88)])
        traits = {"diabetic": r.random() < 0.25, "anaemic": r.random() < 0.2,
                  "renal": r.random() < 0.08, "thyroid": r.random() < 0.1}
        offsets = {k: r.gauss(0, 0.5) for k in TESTS}
        return {"id": f"SYN{i:04d}", "sex": sex, "age": age, "traits": traits, "offsets": offsets}

    def value(self, p: dict, canonical: str, visit_idx: int) -> float:
        r = self.r
        mean, sd = TESTS[canonical][2]
        v = mean + sd * p["offsets"][canonical]
        t = p["traits"]
        female = (p["sex"] or "").lower().startswith("f")
        if canonical == "hemoglobin":
            v -= 1.2 if female else 0
            v -= 2.5 if t["anaemic"] else 0
        if canonical in ("glucose_fasting", "glucose_postprandial") and t["diabetic"]:
            v *= 1.45 + 0.04 * visit_idx
        if canonical == "hba1c" and t["diabetic"]:
            v += 1.8 + 0.1 * visit_idx
        if canonical == "creatinine" and t["renal"]:
            v *= 1.9 + 0.15 * visit_idx
        if canonical == "tsh" and t["thyroid"]:
            v *= 3.2
        v += r.gauss(0, sd * 0.35)
        if r.random() < 0.006 and canonical in CRITICAL:    # rare, but clinically realistic, critical value
            v = r.choice(CRITICAL[canonical]) * r.uniform(0.97, 1.03)
        return max(v, 0.01)

    def lab(self, p: dict, canonical: str, visit_idx: int) -> dict:
        r = self.r
        names, unit, _, alts = TESTS[canonical]
        v = self.value(p, canonical, visit_idx)
        for alt_unit, conv, prob in alts:
            if r.random() < prob:
                unit, v = alt_unit, conv(v)
                break
        digits = 0 if v >= 1000 else (1 if v >= 10 else 2)
        return {"test": r.choice(names), "value": round(v, digits), "unit": unit}


def generate(database_url: str, *, seed: int = 7, patients: int = 120, start: date = date(2025, 1, 6),
             days: int = 540, bad_events: int = 2, pseudonym_key: str | None = None) -> dict:
    os.environ["ENABLE_ANALYTICS_EVENTS"] = "true"
    os.environ.setdefault("ANALYTICS_PSEUDONYM_KEY", pseudonym_key or SYNTHETIC_KEY)
    use_backend(database_url)
    from src.db.models import AgentRun, LlmCall, Patient, Report, UploadJob
    from src.db.session import SessionLocal, create_tables
    from src.jobs import analytics_events as ae, outbox

    create_tables()
    g, r = Gen(seed), random.Random(seed + 1)
    counts = {"patients": 0, "reports": 0, "failed_jobs": 0, "llm_calls": 0, "reviews": 0, "bad_events": 0}
    db = SessionLocal()
    try:
        for i in range(patients):
            p = g.patient(i)
            db.add(Patient(id=p["id"], created_at=datetime.combine(start, datetime.min.time())))
            counts["patients"] += 1
            n_visits = r.choice([1, 2, 3, 3, 4, 5, 6, 7])
            first = start + timedelta(days=r.randint(0, days // 2))
            visit_days = sorted({first + timedelta(days=int(k * r.uniform(40, 110))) for k in range(n_visits)})
            for vi, vday in enumerate(d for d in visit_days if d <= start + timedelta(days=days)):
                uploaded = datetime.combine(vday, datetime.min.time()) + timedelta(
                    hours=r.uniform(3.5, 12), minutes=r.uniform(0, 59))       # 09:00-17:30 IST in UTC
                report_id = f"syn-{seed}-{i:04d}-{vi}"
                # ~2% of uploads fail for good: a dead job, no report
                if r.random() < 0.02:
                    db.add(UploadJob(id=report_id, owner="dr.synthetic", patient_id=p["id"], filename="x.pdf",
                                     ext=".pdf", report_date=vday.isoformat(), spool_path="-", status="failed",
                                     stage="failed", attempts=3, max_attempts=3, next_attempt_at=uploaded,
                                     created_at=uploaded, started_at=uploaded,
                                     finished_at=uploaded + timedelta(minutes=r.uniform(2, 30))))
                    db.flush()
                    ae.job_finished(db, job_id=report_id, status="failed")
                    counts["failed_jobs"] += 1
                    continue
                d0 = vday
                _, sum_version, p_edit, p_verifier_fail = _pick_dated(PROMPTS, d0)
                model = _pick_dated(MODELS, d0)[1]
                panel = list(CORE_PANEL) + r.sample([t for t in TESTS if t not in CORE_PANEL], r.randint(1, 6))
                labs = [g.lab(p, c, vi) for c in panel]
                if r.random() < 0.06:
                    name, unit, (m, sd) = r.choice(UNMAPPED)
                    labs.append({"test": name, "value": round(max(r.gauss(m, sd), 0.01), 2), "unit": unit})
                attempts = 1 if r.random() < 0.9 else r.choice([2, 2, 3])
                duration_ms = int(r.lognormvariate(math.log(38000), 0.35))
                analysed = uploaded + timedelta(milliseconds=duration_ms + (attempts - 1) * 20000)
                unverified = r.random() < p_verifier_fail
                report = Report(
                    id=report_id, patient_id=p["id"], filename="synthetic.pdf",
                    report_date=d0.isoformat() if r.random() > 0.01 else "", source_type=r.choice(["digital", "scanned"]),
                    pages=r.randint(1, 3), created_at=analysed, analysis_status="complete",
                    entities={"patient": {"gender": p["sex"], "age": f"{p['age']} Years"}},
                    lab_values=labs, rule_flags=[], review_status="pending_review",
                    verification={"clinical_unverified": unverified, "patient_unverified": False,
                                  "clinical_corrected": r.random() < 0.1, "patient_corrected": False,
                                  "clinical_missing_critical": []},
                    grounding_warnings=["n"] if r.random() < 0.04 else [], security_warnings=[],
                    clinical_summary="synthetic", patient_summary="synthetic", uploaded_by="dr.synthetic",
                )
                db.add(report)
                db.add(UploadJob(id=report_id, owner="dr.synthetic", patient_id=p["id"], filename="x.pdf", ext=".pdf",
                                 report_date=d0.isoformat(), spool_path="-", status="complete",
                                 stage="pipeline_complete", percent=100, attempts=attempts, max_attempts=3,
                                 next_attempt_at=uploaded, created_at=uploaded, started_at=uploaded,
                                 finished_at=analysed))
                db.flush()
                # model calls: orchestrator, summarizer (+ rate-limited retries), verifier, sometimes translator
                calls, tin_total, tout_total = [], 0, 0
                plan = [("orchestrator", "orchestrator@0c1d2e3f4a")] * r.choice([1, 1, 2]) + \
                       [("summarizer", sum_version), ("verifier", "verifier@aa11bb22cc")] + \
                       ([("translator", "translator@77ee88ff99")] if r.random() < 0.2 else [])
                t = uploaded
                for purpose, pv in plan:
                    retries = 1 if r.random() < 0.08 else 0
                    for attempt in range(1, retries + 2):
                        ok = attempt == retries + 1
                        tin = int(r.gauss(3200 if purpose == "summarizer" else 1800, 400)) if ok else 0
                        tout = int(r.gauss(700 if purpose == "summarizer" else 250, 80)) if ok else 0
                        used = model if ok or r.random() < 0.9 else FALLBACK
                        lat = int(r.lognormvariate(math.log(4200 if purpose == "summarizer" else 2000), 0.4))
                        t = t + timedelta(milliseconds=lat)
                        calls.append(LlmCall(report_id=report_id, created_at=t, purpose=purpose, model=used,
                                             prompt_version=pv, attempt=attempt,
                                             status="ok" if ok else "rate_limited",
                                             error_class=None if ok else "RateLimited", latency_ms=lat,
                                             input_tokens=tin, output_tokens=tout, cost_usd=_cost(tin, tout)))
                        tin_total += tin
                        tout_total += tout
                db.add_all(calls)
                db.flush()
                run = AgentRun(report_id=report_id, agent_name="orchestrator+summarizer+verifier", tool_calls=[],
                               was_corrected=str(report.verification["clinical_corrected"]),
                               duration_ms=duration_ms, llm_calls=len(calls), model=model,
                               prompt_versions={"summarizer": sum_version, "verifier": "verifier@aa11bb22cc"},
                               input_tokens=tin_total, output_tokens=tout_total, created_at=analysed)
                db.add(run)
                ae.report_analysed(db, report=report, run=run, uploaded_at=uploaded)
                ae.llm_calls(db, rows=calls, patient_id=p["id"])
                ae.job_finished(db, job_id=report_id, status="complete")
                counts["reports"] += 1
                counts["llm_calls"] += len(calls)
                # review: most recent ones may still be pending
                recent = (start + timedelta(days=days) - d0).days < 10
                if recent and r.random() < 0.6:
                    continue
                report.reviewed_at = analysed + timedelta(hours=r.lognormvariate(math.log(3.0), 0.9))
                report.reviewed_by = "dr.synthetic"
                if r.random() < 0.06:
                    decision, status, edited = "reject", "rejected", []
                else:
                    decision, status = "approve", "approved"
                    edited = ["clinical_summary"] if r.random() < p_edit else []
                    if edited:
                        report.ai_clinical_summary = "synthetic"
                        report.edit_ratio = round(min(0.9, r.lognormvariate(math.log(0.12), 0.6)), 4)
                        report.edit_words_changed = int(report.edit_ratio * 180)
                report.review_status = status
                report.review_edited = bool(edited) if decision == "approve" else None
                report.warnings_acknowledged = bool(report.grounding_warnings) and decision == "approve"
                ae.review_decided(db, report=report, decision=decision, previous_status="pending_review",
                                  new_status=status, reviewer="dr.synthetic", edited_fields=edited,
                                  warnings_count=len(report.grounding_warnings or []))
                counts["reviews"] += 1
                if status == "approved" and r.random() < 0.01:          # a release retracted later
                    report.reviewed_at = report.reviewed_at + timedelta(days=1)
                    report.review_status = "rejected"
                    ae.review_decided(db, report=report, decision="reject", previous_status="approved",
                                      new_status="rejected", reviewer="dr.synthetic", edited_fields=[],
                                      warnings_count=0)
                    counts["reviews"] += 1
            db.commit()
        for k in range(bad_events):                    # contract violations, to exercise quarantine
            outbox.add(db, kind="report.analysed", report_id=f"bad-{k}", patient_id="SYNBAD",
                       payload={"schema": "report.analysed", "schema_version": 1, "event_id": f"bad-event-{k}",
                                "idempotency_key": f"bad:{k}", "occurred_at": "not-a-time", "data": {}})
            counts["bad_events"] += 1
        db.commit()
    finally:
        db.close()
    return counts


def default_db_url() -> str:
    return "sqlite:///" + (lake_dir() / "synthetic_app.db").as_posix()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Generate synthetic app data + outbox events (seeded).")
    ap.add_argument("--database-url", default=None, help="default: a throw-away SQLite file in the lake dir")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--patients", type=int, default=120)
    ap.add_argument("--days", type=int, default=540)
    ap.add_argument("--fresh", action="store_true", help="delete the default synthetic DB first")
    args = ap.parse_args(argv)
    url = args.database_url or default_db_url()
    if args.fresh and args.database_url is None:
        Path(url.split("sqlite:///", 1)[1]).unlink(missing_ok=True)
    print(json.dumps(generate(url, seed=args.seed, patients=args.patients, days=args.days)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
