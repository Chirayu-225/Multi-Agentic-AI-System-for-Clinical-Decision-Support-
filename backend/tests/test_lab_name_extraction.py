"""Report line -> extractor (regex path and GLiNER path) -> flag_lab_values. Synthetic lines only."""
import pytest

from src.flagging.risk_flagging import REFERENCE_RANGES, flag_lab_values, normalize_severity
from src.ner import medical_ner


class _PrintedSpanModel:
    """Stands in for GLiNER: tags the test name exactly as printed on each line."""

    def predict_entities(self, text, labels, threshold=0.4):
        return [{"label": "lab test", "text": line.split(":")[0].strip(), "score": 0.9}
                for line in text.split("\n") if ":" in line]


@pytest.fixture(params=["regex", "gliner"])
def run(request, monkeypatch):
    monkeypatch.setattr(medical_ner, "_get_model", lambda: _PrintedSpanModel())

    def _run(line):
        if request.param == "regex":
            labs = medical_ner._extract_lab_values_regex(line)
        else:
            labs = medical_ner.extract_entities(line)["lab_values"]
        flags = flag_lab_values(labs)
        assert len(flags) == 1, f"expected exactly one result for {line!r}, got {flags}"
        return flags[0]
    return _run


def _sev(flag):
    return normalize_severity(flag["severity"]).value


@pytest.mark.parametrize("line", ["Hb A1c: 6.5 %", "Glycosylated Hb: 6.5 %"])
def test_hba1c_lines_are_never_hemoglobin(run, line):
    flag = run(line)
    assert flag["canonical"] == "hba1c" and _sev(flag) != "CRITICAL"


@pytest.mark.parametrize("line, forbidden", [
    ("Urine Sodium: 40 mEq/L", "sodium"),
    ("Direct Bilirubin: 0.2 mg/dL", "total_bilirubin"),
    ("Random Blood Glucose: 350", "glucose_fasting"),
    ("Urine Glucose: 350", "glucose_fasting"),
])
def test_qualified_lines_are_not_graded_as_the_base_test(run, line, forbidden):
    flag = run(line)                      # still reported, never silently dropped
    assert flag["canonical"] != forbidden and flag["canonical"] not in REFERENCE_RANGES
    assert flag["unmapped"] is True and _sev(flag) == "NORMAL"


def test_total_platelet_count_is_flagged_low(run):
    flag = run("Total Platelet Count: 90000")
    assert flag["canonical"] == "platelets" and flag["direction"] == "low" and _sev(flag) != "NORMAL"


@pytest.mark.parametrize("line", [
    "Blood Glucose: 350 mg/dL", "Plasma Glucose: 350", "Serum Glucose: 350", "Glucose Level: 350",
])
def test_bare_glucose_is_graded_as_fasting_and_says_so(run, line):
    flag = run(line)
    assert flag["canonical"] == "glucose_fasting" and flag["direction"] == "high" and _sev(flag) != "NORMAL"
    assert "sample type not stated" in flag["range_basis"] and "graded as fasting" in flag["range_basis"]


def test_stated_fasting_glucose_has_no_sample_type_note(run):
    assert "not stated — graded" not in (run("Fasting Glucose: 350 mg/dL")["range_basis"] or "")
    assert "sample type" not in run("Fasting Glucose: 350 mg/dL")["range_basis"]


def test_unmapped_value_outside_the_printed_range_is_moderate(run):
    flag = run("Some New Test: 90 (Ref 100-200)")
    assert flag["unmapped"] is True and _sev(flag) == "MODERATE"
    assert "could not be graded against ICMR" in flag["message"]
    assert "outside the lab's printed range" in flag["message"]
    assert flag["direction"] == "unknown"           # so no serum drug-lab rule can fire on it
    assert flag["lab_direction"] == "low"


@pytest.mark.parametrize("line", ["Some New Test: 150 (Ref 100-200)", "Some New Test: 90 mg/dL"])
def test_unmapped_value_inside_or_without_a_range_is_unchanged(run, line):
    flag = run(line)
    assert flag["unmapped"] is True and _sev(flag) == "NORMAL"
    assert "no ICMR reference range available" in flag["message"]


@pytest.mark.parametrize("line, canonical", [
    ("Total Leucocyte Count: 7000", "wbc"), ("TSH (CLIA): 2.1 mIU/L", "tsh"),
    ("Sodium (Direct ISE): 140 mEq/L", "sodium"), ("Blood Sugar (PP): 130 mg/dL", "glucose_postprandial"),
    ("HbA1c %: 5.4", "hba1c"), ("Serum Creatinine: 1.0 mg/dL", "creatinine"),
    ("Sr. Creatinine: 1.0 mg/dL", "creatinine"), ("Total Hemoglobin: 13 g/dL", "hemoglobin"),
    ("Leucocyte Count: 7000", "wbc"), ("Glycosylated Haemoglobin (HbA1c): 5.4 %", "hba1c"),
])
def test_ordinary_report_spellings_still_map_end_to_end(run, line, canonical):
    assert run(line)["canonical"] == canonical


@pytest.mark.parametrize("line", ["Collected: 10-12-2026", "Visit: 2 (Ref 1-3)", "Some Note: 5 - 10 days"])
def test_non_lab_lines_are_still_ignored(line):
    assert medical_ner._extract_lab_values_regex(line) == []


def test_percentage_and_absolute_rows_are_both_kept():
    labs = medical_ner._extract_lab_values_regex("Neutrophils %: 60 (Ref 40-75)\nNeutrophils: 4200 cells/mcL")
    assert [lab["value"] for lab in labs] == [60, 4200]


@pytest.mark.parametrize("name", ["TSH Ultrasensitive", "Ultrasensitive TSH", "Ultra Sensitive TSH", "TSH (Ultrasensitive)"])
def test_ultrasensitive_tsh_is_tsh(run, name):
    assert run(f"{name}: 2.1 mIU/L")["canonical"] == "tsh"


@pytest.mark.parametrize("line, canonical", [
    ("Creatinine, Serum: 1.9 mg/dL", "creatinine"), ("Creatinine - Serum: 1.9 mg/dL", "creatinine"),
    ("Glucose, Fasting: 150 mg/dL", "glucose_fasting"), ("Sodium, Serum: 140 mEq/L", "sodium"),
    ("2 Hr Post Prandial Glucose: 210 mg/dL", "glucose_postprandial"),
    ("2 Hour PP Glucose: 210", "glucose_postprandial"),
    ("Glucose, Post Prandial: 210 mg/dL", "glucose_postprandial"),
    ("2 Hr Post Prandial Glucose        210    mg/dL    70 - 140", "glucose_postprandial"),
    ("Total WBC Count: 7000", "wbc"), ("Total Leucocyte Count (TLC): 7000", "wbc"),
])
def test_reordered_and_timed_names_are_read(run, line, canonical):
    # the stub model tags text before ":", so a table row reaches the GLiNER path through the parser
    assert run(line)["canonical"] == canonical


@pytest.mark.parametrize("line", ["Bilirubin, Direct: 0.2 mg/dL", "Glucose, Urine: 90 mg/dL",
                                  "Sodium - Urine: 40 mEq/L"])
def test_reordering_keeps_the_qualifier(run, line):
    assert run(line)["canonical"] not in REFERENCE_RANGES


UNREADABLE = """Patient Name: Test Person
Age/Sex: 45 / Male
Report Date: 10-12-2026
Hemoglobin: 13.5 g/dL
ESR        35    mm/hr    0 - 15
MCV        72    fL       80 - 100
Some Other Test    90    100 - 200
Medication: Metformin 500 mg
"""
READABLE = """Patient Name: Test Person
Age/Sex: 45 / Male
MRN: 1234567890   Phone: 9876543210
Report Date: 10-12-2026
Test                        Result    Unit      Reference Range
Hemoglobin                  13.5      g/dL      13.0 - 17.0
Serum Creatinine: 1.0 mg/dL
Some New Test: 150 (Ref 100-200)
Medication: Metformin 500 mg
Page 1 of 2
"""


def test_unread_result_lines_are_counted():
    assert medical_ner.count_unread_result_lines(UNREADABLE) == 3
    assert medical_ner.count_unread_result_lines(READABLE) == 0


@pytest.mark.parametrize("text, expected", [(UNREADABLE, 3), (READABLE, 0)])
def test_report_warns_when_result_lines_were_not_read(monkeypatch, text, expected):
    import asyncio

    import src.agents.orchestrator as orch

    async def fake_execute(name, args):
        if name == "extract_entities":
            return {"patient": {}, "clinical": {}, "medications": [],
                    "lab_values": medical_ner._extract_lab_values_regex(args["text"])}
        return {}

    def no_client():
        raise RuntimeError("no model in tests")

    monkeypatch.setattr(orch, "_execute_tool", fake_execute)
    monkeypatch.setattr(orch, "get_client", no_client)
    out = asyncio.run(orch.run_orchestrator(text, "P001", "2026-10-01"))
    warnings = [w for w in out["ingestion_warnings"] if "not read" in w]
    if expected:
        assert len(warnings) == 1 and warnings[0].startswith(f"{expected} line")
        assert "check the original" in warnings[0].lower()
    else:
        assert warnings == []


@pytest.mark.parametrize("line, canonical", [
    ("Total Count: 7000", "wbc"), ("Fasting Sugar: 150 mg/dL", "glucose_fasting"),
    ("Fasting Blood Sugar: 150", "glucose_fasting"),
])
def test_total_count_and_fasting_sugar(run, line, canonical):
    flag = run(line)
    assert flag["canonical"] == canonical
    assert "sample type" not in (flag["range_basis"] or "")
