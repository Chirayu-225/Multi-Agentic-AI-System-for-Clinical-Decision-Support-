"""Feature 2: SCD2 reference ranges, grading by report date, re-runnable backfill."""
import copy
import hashlib
import json
from datetime import date

import pytest

from helpers import build_pipeline, sql
from medlake import ranges
from medlake.config import ICMR_JSON


def _doc():
    return json.loads(ICMR_JSON.read_text(encoding="utf-8"))


def test_json_flattens_to_one_row_per_test_and_range_key():
    rows = ranges.rows_from_json(_doc())
    assert len(rows) == sum(len(v["ranges"]) for v in _doc().values())
    assert len({(r["canonical"], r["range_key"]) for r in rows}) == len(rows)


def test_scd2_merge_closes_changed_rows_only():
    first = ranges.scd2_merge([], ranges.rows_from_json(_doc()), ranges.GENESIS)
    assert all(r["valid_to"] == ranges.OPEN_END and r["is_current"] for r in first)
    assert ranges.scd2_merge(first, ranges.rows_from_json(_doc()), date(2026, 1, 1)) == first   # no-op
    doc = _doc()
    doc["hemoglobin"]["ranges"]["adult_female"]["min"] = 12.5
    d = date(2025, 6, 1)
    after = ranges.scd2_merge(first, ranges.rows_from_json(doc), d)
    hb = sorted((r for r in after if r["canonical"] == "hemoglobin" and r["range_key"] == "adult_female"),
                key=lambda r: r["valid_from"])
    assert [(r["valid_from"], r["valid_to"], r["range_min"]) for r in hb] == [
        (ranges.GENESIS, d, 12.0), (d, ranges.OPEN_END, 12.5)]
    assert len(after) == len(first) + 1
    with pytest.raises(ValueError):
        ranges.scd2_merge(after, ranges.rows_from_json(_doc()), date(2025, 1, 1))     # out of order


def test_backfill_reflags_only_results_after_the_change(tmp_path):
    app_json_hash = hashlib.sha256(ICMR_JSON.read_bytes()).hexdigest()
    p = build_pipeline(tmp_path / "lake", patients=25, seed=9)
    root, lake = p["root"], p["lake"]
    before = {r["result_id"]: r for r in sql(root, "select * from silver.fct_lab_flags")}
    effective = sorted(r["grading_date"] for r in before.values())[len(before) // 2]

    doc = copy.deepcopy(_doc())
    doc["glucose_fasting"]["ranges"]["normal"]["max"] = 90          # stricter: more fasting glucose flagged
    res = ranges.apply_change(lake, doc, effective)
    assert res == {"rows_added": 1, "rows_closed": 1}
    bf = ranges.backfill(lake)
    assert bf["changed"] > 0 and not bf["already_recorded"]

    after = {r["result_id"]: r for r in sql(root, "select * from silver.fct_lab_flags")}
    changed = {k for k in after if after[k]["severity"] != before[k]["severity"]}
    assert len(changed) == bf["changed"]
    for k in changed:                                               # only glucose, only from the effective date
        assert after[k]["canonical"] == "glucose_fasting" and after[k]["grading_date"] >= effective
        assert after[k]["range_valid_from"] == effective
    old_rows = [r for r in after.values() if r["canonical"] == "glucose_fasting" and r["grading_date"] < effective]
    assert old_rows and all(r["range_valid_from"] == date(1900, 1, 1) for r in old_rows)

    marts = sql(root, "select sum(results) n from gold.mart_flag_changes")      # rebuilt during backfill? no:
    assert marts[0]["n"] in (None, 0)                                           # flag_changes load at next build
    from medlake import warehouse
    warehouse.build(lake)
    assert sql(root, "select sum(results) n from gold.mart_flag_changes")[0]["n"] == bf["changed"]

    again = ranges.backfill(lake)                                   # re-runnable: nothing recorded twice
    assert again["already_recorded"] and again["changed"] == 0
    assert hashlib.sha256(ICMR_JSON.read_bytes()).hexdigest() == app_json_hash   # app JSON untouched
