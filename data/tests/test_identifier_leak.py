"""No free text from a lab report may leave the app: events carry allow-listed test names and units
only. The "identifiers" here are made-up words placed where a misread report could put a name."""
import json
import sys
from pathlib import Path

from conftest import generate_small, reset_app_db
from helpers import sql

DATA = Path(__file__).resolve().parents[1]
MARKERS = ("zorblat", "fakename", "quillfeather", "mockson")
NAME, UNIT = "Zorblat Fakename", "Quillfeather Mockson"


def _clean(blob: str, where: str):
    low = blob.lower()
    assert not [m for m in MARKERS if m in low], where


def test_name_like_text_reaches_no_event_lake_table_or_dashboard(tmp_path, monkeypatch):
    from medlake import warehouse
    from medlake.consumer import consume
    from medlake.lake import Lake
    from src.db.models import OutboxEvent, Patient, Report
    from src.db.session import SessionLocal
    from src.jobs import analytics_events as ae

    root = tmp_path / "lake"
    monkeypatch.setenv("DATA_LAKE_DIR", str(root))
    reset_app_db()
    generate_small(patients=6)
    labs = [{"test": NAME, "value": 5, "unit": "mg/dL"},
            {"test": NAME, "value": 6, "unit": UNIT},
            {"test": "Hemoglobin", "value": 12.1, "unit": UNIT},
            {"test": f"Hemoglobin ({NAME})", "value": 12.4, "unit": "g/dL"}]
    with SessionLocal() as db:
        db.add(Patient(id="LEAK01"))
        for n in (1, 2):                      # twice: the old mart showed names seen at least twice
            report = Report(id=f"leak-{n}", patient_id="LEAK01", report_date=NAME, lab_values=labs,
                            entities={"patient": {"gender": NAME, "age": UNIT}})
            db.add(report)
            db.flush()
            ae.report_analysed(db, report=report)
        db.commit()
        payloads = [e.payload for e in db.query(OutboxEvent).filter(OutboxEvent.patient_id == "LEAK01")]
    assert len(payloads) == 2
    _clean(json.dumps(payloads), "event payload")
    assert {r["test"] for r in payloads[0]["data"]["results"]} == {"UNMAPPED", "hemoglobin"}
    assert "UNMAPPED" in {r["unit"] for r in payloads[0]["data"]["results"]}

    lake = Lake(root)
    consume(SessionLocal, lake)
    warehouse.build(lake)
    for name in ("bronze.events", "bronze.quarantine"):
        _clean(json.dumps(lake.read(name).to_pylist(), default=str), name)
    tables = sql(root, "select table_schema s, table_name t from information_schema.tables")
    assert len(tables) > 10
    for t in tables:
        _clean(json.dumps(sql(root, f'select * from "{t["s"]}"."{t["t"]}"'), default=str), f'{t["s"]}.{t["t"]}')

    monkeypatch.delenv("GOLD_DIR", raising=False)
    monkeypatch.syspath_prepend(str(DATA / "dashboard"))
    sys.modules.pop("queries", None)
    import queries
    for table in queries.GOLD_TABLES:
        _clean(queries.table(table).to_csv(), table)
    summary = queries.unmapped_tests()
    assert list(summary.columns) == ["results", "unmapped_results", "unmapped_share", "reports_with_unmapped"]
    assert len(summary) == 1 and summary.iloc[0]["unmapped_results"] >= 4


def test_allow_list_covers_the_loinc_map_and_unit_conversions():
    """Anything dbt can map or convert must be sendable, or the lake would silently lose it."""
    import csv

    from src.jobs import analytics_events as ae

    seeds = DATA / "dbt" / "seeds"
    loinc = list(csv.DictReader((seeds / "loinc_map.csv").open(encoding="utf-8")))
    conv = list(csv.DictReader((seeds / "unit_conversions.csv").open(encoding="utf-8")))
    assert {r["canonical"] for r in loinc} <= ae.KNOWN_TESTS

    def key(unit):                                   # the dbt unit_key macro
        u = unit.replace(" ", "").lower()
        for old, new in (("µ", "u"), ("μ", "u"), ("mcl", "ul"), ("cumm", "ul"), ("mm3", "ul"), ("cu.mm", "ul")):
            u = u.replace(old, new)
        return u

    sendable = {key(u) for u in ae.KNOWN_UNITS}
    assert {r["canonical_unit"] for r in loinc} | {r["from_unit"] for r in conv} <= sendable
