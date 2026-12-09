"""Feature 4: the dashboard starts, every page renders without errors against a freshly built
synthetic lake, every page's queries return rows, and it can only read allow-listed gold files."""
import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

DASH = Path(__file__).resolve().parents[1] / "dashboard"
PAGES = ["Home.py", "pages/1_AI_quality_and_cost.py", "pages/2_Product_speed.py", "pages/3_Data_health.py"]


@pytest.fixture()
def dash(use_built, monkeypatch):
    monkeypatch.setenv("DATA_LAKE_DIR", str(use_built["root"]))
    monkeypatch.delenv("GOLD_DIR", raising=False)
    monkeypatch.syspath_prepend(str(DASH))
    sys.modules.pop("queries", None)
    import queries
    return queries


@pytest.mark.parametrize("page", PAGES)
def test_page_renders_without_exceptions(dash, page):
    at = AppTest.from_file(str(DASH / page), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.title and not at.warning, "page shows data, not the empty-state warning"
    if page != "Home.py":
        assert at.metric or at.dataframe


def test_every_page_query_returns_rows(dash):
    for fn in (dash.ai_quality, dash.cost_per_report, dash.llm_cost_daily, dash.speed_weekly, dash.speed_overall,
               dash.job_health, dash.data_health, dash.dbt_summary, dash.dbt_tests, dash.unmapped_tests):
        assert len(fn()) > 0, fn.__name__


def test_reads_only_allow_listed_gold_tables(dash):
    from medlake.config import DASHBOARD_MARTS
    assert set(dash.GOLD_TABLES) == set(DASHBOARD_MARTS) | {"mart_dbt_test_summary"}
    with pytest.raises(ValueError):
        dash.table("patient_features")
    gold = sorted(p.stem for p in dash.gold_dir().glob("*.parquet"))
    assert gold == sorted(dash.GOLD_TABLES)            # nothing else was exported


def test_empty_lake_shows_guidance_not_a_crash(tmp_path, monkeypatch):
    monkeypatch.setenv("GOLD_DIR", str(tmp_path))
    monkeypatch.syspath_prepend(str(DASH))
    sys.modules.pop("queries", None)
    for page in PAGES:
        at = AppTest.from_file(str(DASH / page), default_timeout=60).run()
        assert not at.exception and (at.warning or at.info)
