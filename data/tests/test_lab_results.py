"""Feature 1: one row per test per report, LOINC mapping with an unmapped bucket, unit
normalisation, real report dates."""
import json

import pytest

from helpers import sql
from medlake.lake import EVENTS


def test_one_row_per_test_per_report(use_built):
    root, lake = use_built["root"], use_built["lake"]
    events = [json.loads(p) for p in lake.read(EVENTS).column("payload").to_pylist()]
    expected = sum(len(e["data"]["results"]) for e in events if e["schema"] == "report.analysed")
    got = sql(root, "select count(*) n, count(distinct result_id) d from silver.fct_lab_results")[0]
    assert got["n"] == got["d"] == expected


def test_loinc_mapping_and_unmapped_bucket(use_built):
    root = use_built["root"]
    codes = {r["canonical"]: r["loinc_code"] for r in sql(
        root, "select distinct canonical, loinc_code from silver.fct_lab_results where is_mapped")}
    assert codes["hemoglobin"] == "718-7" and codes["glucose_fasting"] == "1558-6" and codes["hba1c"] == "4548-4"
    unmapped = sql(root, "select distinct canonical from silver.fct_lab_results where not is_mapped")
    assert unmapped and all(r["canonical"] in {"serum zylophase", "anti xyz index", "blood urea"} for r in unmapped)
    h = sql(root, "select * from gold.mart_data_health")[0]
    assert h["loinc_mapped_pct"] == pytest.approx(h["mapped_results"] / h["results"], abs=1e-4)
    assert h["unmapped_results"] == len(sql(root, "select 1 from silver.fct_lab_results where not is_mapped"))


@pytest.mark.parametrize("canonical,unit,factor,offset", [
    ("glucose_fasting", "mmol/L", 18.016, 0.0),
    ("creatinine", "µmol/L", 1 / 88.42, 0.0),
    ("platelets", "lakhs/cumm", 100000, 0.0),
    ("hemoglobin", "g/L", 0.1, 0.0),
    ("hba1c", "mmol/mol", 1 / 10.929, 2.15),
])
def test_unit_conversion(use_built, canonical, unit, factor, offset):
    rows = sql(use_built["root"], "select value_raw, value_std, unit_std, unit_status from silver.fct_lab_results "
                                  "where canonical = ? and unit_raw = ?", [canonical, unit])
    if not rows:
        pytest.skip(f"seed produced no {canonical} in {unit}")
    for r in rows:
        assert r["unit_status"] == "converted"
        assert r["value_std"] == pytest.approx(r["value_raw"] * factor + offset, rel=1e-3)


def test_equivalent_unit_spellings_are_native(use_built):
    rows = sql(use_built["root"], "select distinct unit_raw, unit_status from silver.fct_lab_results "
                                  "where canonical = 'wbc' and unit_raw in ('cells/mcL', 'cells/cumm')")
    assert rows and {r["unit_status"] for r in rows} == {"native"}
    assert {r["unit_std"] for r in sql(use_built["root"], "select distinct unit_std from silver.fct_lab_results "
                                                          "where canonical = 'glucose_fasting'")} == {"mg/dL"}


def test_report_date_is_a_real_date(use_built):
    t = sql(use_built["root"], "select data_type from information_schema.columns where table_schema='silver' "
                               "and table_name='fct_lab_results' and column_name='report_date'")
    assert t[0]["data_type"] == "DATE"
    # ~1% of synthetic reports have no date: graded on their analysis date instead, never dropped
    assert sql(use_built["root"], "select count(*) n from silver.fct_lab_results where grading_date is null")[0]["n"] == 0


def test_dbt_build_passed_every_test(use_built):
    s = sql(use_built["root"], "select * from gold.mart_dbt_test_summary")[0]
    assert s["failed"] == 0 and s["tests"] >= 100 and s["models_built"] >= 19
