"""Feature 5: patient baseline features use PAST visits only.

Proof by perturbation: build features, then change every value of the same visit day (another
report on the same date) and of every later visit, rebuild, and check that the baseline features
of earlier visits did not move. A second build with an earlier visit changed shows the features
DO react to past data (so the first check is not vacuous)."""
import pytest

from helpers import report_event, sql, write_jsonl
from medlake import replay, warehouse
from medlake.lake import Lake

BASELINE = ("baseline_visits", "baseline_mean", "baseline_std", "baseline_min", "baseline_max",
            "last_prior_visit_date", "last_prior_value")
VISITS = ["2025-01-10", "2025-03-10", "2025-05-10", "2025-07-10", "2025-07-10", "2025-09-10"]


def _events(values):
    return [report_event("1", f"{i}", day, [{"test": "Hemoglobin", "canonical": "hemoglobin",
                                            "value": v, "unit": "g/dL"}])
            for i, (day, v) in enumerate(zip(VISITS, values))]


def _features(tmp_path, monkeypatch, name, values):
    root = tmp_path / name
    monkeypatch.setenv("DATA_LAKE_DIR", str(root))
    lake = Lake(root)
    replay.load(lake, write_jsonl(tmp_path / f"{name}.jsonl", _events(values)))
    warehouse.build(lake, select="+patient_features")
    rows = sql(root, "select * from gold.patient_features order by visit_date, pseudo_report_id")
    return {r["pseudo_report_id"]: r for r in rows}


def test_features_never_use_the_same_or_a_later_visit(tmp_path, monkeypatch):
    base = [13.0, 12.6, 12.2, 11.8, 11.9, 11.0]
    a = _features(tmp_path, monkeypatch, "a", base)
    r = lambda i: f"r_{str(i):0>20}"  # noqa: E731
    v3 = a[r(3)]                                           # 4th visit, 3 strictly earlier visits
    assert v3["baseline_visits"] == 3 and v3["baseline_mean"] == pytest.approx((13.0 + 12.6 + 12.2) / 3, abs=1e-4)
    assert str(v3["last_prior_visit_date"]) == "2025-05-10" and v3["last_prior_value"] == 12.2
    assert a[r(4)]["baseline_visits"] == 3                 # same-day report is not "history" for its twin
    assert a[r(0)]["baseline_visits"] == 0 and a[r(0)]["deviation_z"] is None

    # perturb the same-day twin and the later visit: earlier rows' baselines must not move
    b = _features(tmp_path, monkeypatch, "b", base[:4] + [99.0, 1.0])
    for i in range(4):
        assert {k: b[r(i)][k] for k in BASELINE} == {k: a[r(i)][k] for k in BASELINE}, f"visit {i} leaked"

    # control: changing a PAST visit does change later baselines
    c = _features(tmp_path, monkeypatch, "c", [20.0] + base[1:])
    assert c[r(3)]["baseline_mean"] != a[r(3)]["baseline_mean"]


def test_rejected_reports_are_not_history(tmp_path, monkeypatch):
    import uuid
    events = _events([13.0, 12.0, 11.0, 10.0, 10.0, 9.0])
    events.append({"schema": "review.decided", "schema_version": 1, "event_id": str(uuid.uuid4()),
                   "idempotency_key": "review.decided:r_" + "0" * 20 + ":rejected",
                   "occurred_at": "2025-01-11T10:00:00Z", "pseudo_patient_id": "p_" + "1".zfill(20),
                   "pseudo_report_id": "r_" + "0".zfill(20),
                   "data": {"decision": "reject", "new_status": "rejected", "decided_at": "2025-01-11T10:00:00Z"}})
    root = tmp_path / "rej"
    monkeypatch.setenv("DATA_LAKE_DIR", str(root))
    lake = Lake(root)
    replay.load(lake, write_jsonl(tmp_path / "rej.jsonl", events))
    warehouse.build(lake, select="+patient_features")
    row = sql(root, "select * from gold.patient_features where pseudo_report_id = ?", ["r_" + "3".zfill(20)])[0]
    assert row["baseline_visits"] == 2                    # visit 0 was rejected


def test_dbt_leakage_test_ran_and_passed(use_built):
    t = sql(use_built["root"], "select status from gold.mart_dbt_tests where test_name = 'assert_features_no_leakage'")
    assert t == [{"status": "pass"}]
