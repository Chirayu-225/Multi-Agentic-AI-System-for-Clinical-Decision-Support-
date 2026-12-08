"""Feature 3: AI quality and cost marts, each cross-checked against an independent computation
from the silver layer (or the generator's own counts)."""
import numpy as np
import pytest

from helpers import sql


def test_edit_rate_rejection_and_verifier_failure_by_prompt_and_model(use_built):
    root = use_built["root"]
    mart = {(r["prompt_version"], r["model"]): r for r in sql(root, "select * from gold.mart_ai_quality_by_prompt")}
    reports = sql(root, "select summarizer_prompt_version pv, model, first_decision, edited, verifier_failed "
                        "from silver.fct_reports")
    assert len(mart) >= 2, "two prompt versions in the synthetic data"
    for (pv, model), m in mart.items():
        rows = [r for r in reports if (r["pv"], r["model"]) == (pv, model)]
        approved = [r for r in rows if r["first_decision"] == "approve"]
        reviewed = [r for r in rows if r["first_decision"]]
        assert m["reports"] == len(rows)
        if approved:
            assert m["clinician_edit_rate"] == pytest.approx(sum(r["edited"] for r in approved) / len(approved), abs=1e-4)
        if reviewed:
            assert m["rejection_rate"] == pytest.approx(
                sum(r["first_decision"] == "reject" for r in reviewed) / len(reviewed), abs=1e-4)
        assert m["verifier_failure_rate"] == pytest.approx(sum(r["verifier_failed"] for r in rows) / len(rows), abs=1e-4)
    # the synthetic generator made the newer prompt better: the mart must show it
    by_pv = {}
    for (pv, _), m in mart.items():
        e, a = by_pv.get(pv, (0, 0))
        by_pv[pv] = (e + m["edited"], a + m["approved"])
    assert by_pv["summarizer@6f7a8b9c0d"][0] / by_pv["summarizer@6f7a8b9c0d"][1] < \
        by_pv["summarizer@1a2b3c4d5e"][0] / by_pv["summarizer@1a2b3c4d5e"][1]


def test_cost_and_tokens_per_report(use_built):
    root = use_built["root"]
    total_calls = sql(root, "select sum(cost_usd) c, sum(input_tokens + output_tokens) t from silver.stg_llm_calls")[0]
    total_reports = sql(root, "select sum(cost_usd) c, sum(input_tokens + output_tokens) t from silver.fct_reports")[0]
    assert total_reports["c"] == pytest.approx(total_calls["c"]) and total_reports["t"] == total_calls["t"]
    daily = sql(root, "select sum(cost_usd) c, sum(calls) n from gold.mart_llm_cost_daily")[0]
    assert daily["c"] == pytest.approx(total_calls["c"], rel=1e-6)
    assert daily["n"] == use_built["gen"]["llm_calls"]
    per = sql(root, "select sum(reports * avg_cost_usd) c, sum(reports) n from gold.mart_cost_per_report")[0]
    assert per["n"] == use_built["gen"]["reports"] and per["c"] == pytest.approx(total_calls["c"], rel=1e-3)


def test_upload_to_approval_median_and_p95(use_built):
    root = use_built["root"]
    hours = [r["h"] for r in sql(root, "select upload_to_approval_hours h from silver.fct_reports "
                                       "where upload_to_approval_hours is not null")]
    m = sql(root, "select * from gold.mart_product_speed where grain = 'all'")[0]
    assert m["approvals"] == len(hours)
    assert m["approval_hours_p50"] == pytest.approx(np.quantile(hours, 0.5), abs=1e-3)
    assert m["approval_hours_p95"] == pytest.approx(np.quantile(hours, 0.95), abs=1e-3)
    assert m["approval_hours_p95"] >= m["approval_hours_p50"] > 0


def test_job_retries_and_dead_jobs(use_built):
    j = sql(use_built["root"], "select sum(jobs_finished) n, sum(dead_jobs) dead, sum(retried_jobs) retried "
                               "from gold.mart_job_health")[0]
    g = use_built["gen"]
    assert j["n"] == g["reports"] + g["failed_jobs"] and j["dead"] == g["failed_jobs"]
    assert 0 < j["retried"] < j["n"]


def test_dashboard_marts_carry_no_identifiers(use_built):
    from medlake.config import DASHBOARD_MARTS
    for name in DASHBOARD_MARTS:
        cols = [r["column_name"] for r in sql(use_built["root"],
                "select column_name from information_schema.columns where table_schema='gold' and table_name=?", [name])]
        assert cols, name
        assert not [c for c in cols if "patient" in c or "report_id" in c or "result_id" in c or "reviewer" in c], name
