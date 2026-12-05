"""A lab name must only be graded against a range when the WHOLE name means that test.
Synthetic values only."""
import pytest

from src.flagging.risk_flagging import REFERENCE_RANGES, Severity, _canonical_name, flag_lab_values


def _flag(test, value=1.0, unit=""):
    return flag_lab_values([{"test": test, "value": value, "unit": unit}])[0]


@pytest.mark.parametrize("name", ["Hb A1c", "HbA1c", "Glycated Hemoglobin", "Glycosylated Hb"])
def test_hba1c_names_are_never_hemoglobin(name):
    assert _canonical_name(name) == "hba1c"
    flag = _flag(name, 6.5, "%")
    assert flag["canonical"] == "hba1c"
    assert flag["severity"] != Severity.CRITICAL      # 6.5 g/dL hemoglobin would be CRITICAL


@pytest.mark.parametrize("name, forbidden", [
    ("Direct Bilirubin", "total_bilirubin"),
    ("Indirect Bilirubin", "total_bilirubin"),
    ("Random Blood Glucose", "glucose_fasting"),
    ("Glucose (Post meal)", "glucose_fasting"),
    ("Urine Glucose", "glucose_fasting"),
    ("Glucose Random", "glucose_fasting"),
    ("Creatinine Clearance", "creatinine"),
    ("eGFR (creatinine based)", "creatinine"),
    ("Urine Potassium", "potassium"),
    ("Urine Sodium", "sodium"),
])
def test_qualified_names_are_not_graded_as_the_base_test(name, forbidden):
    assert _canonical_name(name) != forbidden
    flag = _flag(name, 500.0)
    assert flag["canonical"] not in REFERENCE_RANGES
    assert flag["normal_range"] is None and flag["unmapped"] is True
    assert flag["severity"] == Severity.NORMAL        # unchanged behaviour for now


@pytest.mark.parametrize("name, canonical", [
    ("PPBS", "glucose_postprandial"), ("Post Prandial Glucose", "glucose_postprandial"),
    ("FBS", "glucose_fasting"), ("Fasting Blood Sugar", "glucose_fasting"),
])
def test_fasting_and_post_prandial_names(name, canonical):
    assert _canonical_name(name) == canonical


GOOD = [
    ("Hemoglobin", "hemoglobin"), ("Hb", "hemoglobin"), ("Haemoglobin", "hemoglobin"),
    ("Serum Creatinine", "creatinine"), ("SGPT", "alt"), ("Total Bilirubin", "total_bilirubin"),
    ("TSH", "tsh"), ("Platelet Count", "platelets"), ("WBC", "wbc"),
]


@pytest.mark.parametrize("name, canonical", GOOD)
def test_good_names_survive_formatting_noise(name, canonical):
    for variant in (name, name.upper(), name.lower(), f"  {name.replace(' ', '   ')}  ",
                    name.replace(" ", "_"), f"{name} (g/dL)", f"{name}*", f"{name} (g/dL) *"):
        assert _canonical_name(variant) == canonical, repr(variant)
        assert "unmapped" not in _flag(variant) or _flag(variant)["unmapped"] is False


@pytest.mark.parametrize("canonical", sorted(REFERENCE_RANGES))
def test_canonical_keys_map_to_themselves(canonical):
    assert _canonical_name(canonical) == canonical


# Ordinary report spellings that the old word-level fallback caught. Whole-name matching must still
# know them, or an abnormal value would silently stop being flagged.
@pytest.mark.parametrize("name, canonical", [
    ("Hemoglobin (Hb)", "hemoglobin"), ("Haemoglobin Level", "hemoglobin"),
    ("S. Creatinine", "creatinine"), ("SGPT (ALT)", "alt"), ("ALT (SGPT)", "alt"),
    ("SGOT (AST)", "ast"), ("Serum Bilirubin", "total_bilirubin"), ("Bilirubin, Total", "total_bilirubin"),
    ("Serum Bilirubin (Total)", "total_bilirubin"), ("Fasting Plasma Glucose", "glucose_fasting"),
    ("Glucose - Fasting", "glucose_fasting"), ("Blood Sugar (Fasting)", "glucose_fasting"),
    ("Serum Sodium", "sodium"), ("Serum Potassium", "potassium"), ("Total WBC Count", "wbc"),
    ("TLC", "wbc"), ("Platelets Count", "platelets"), ("Serum TSH", "tsh"),
    ("Glycated Haemoglobin (HbA1c)", "hba1c"), ("Post-Prandial Blood Sugar", "glucose_postprandial"),
    ("Serum Total Bilirubin", "total_bilirubin"), ("Serum ALT", "alt"), ("S. Sodium", "sodium"),
    ("Creatinine (Serum)", "creatinine"), ("Creatinine Level", "creatinine"), ("Platelet", "platelets"),
])
def test_common_report_spellings_still_map(name, canonical):
    assert _canonical_name(name) == canonical


@pytest.mark.parametrize("name", [
    "Urine Creatinine", "Serum Direct Bilirubin", "Mean Corpuscular Hemoglobin",
    "Urine Sodium (mmol/L)", "Glucose (Fasting/Random)",
])
def test_other_tests_sharing_a_word_stay_unmapped(name):
    assert _canonical_name(name) not in REFERENCE_RANGES
