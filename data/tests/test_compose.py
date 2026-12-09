"""Docker Compose wiring for analytics events. This parses the files: it does not run Docker."""
import os
import re
import sys
from pathlib import Path

import pytest
import yaml
from streamlit.testing.v1 import AppTest

from conftest import reset_app_db

DATA = Path(__file__).resolve().parents[1]
REPO = DATA.parent


@pytest.fixture(scope="module")
def compose():
    return yaml.safe_load((REPO / "docker-compose.yml").read_text(encoding="utf-8"))


def _env(service) -> dict:
    return dict(item.split("=", 1) for item in service["environment"])


def test_backend_gets_both_settings_from_the_environment(compose):
    env = _env(compose["services"]["backend"])
    assert env["ENABLE_ANALYTICS_EVENTS"] == "${ENABLE_ANALYTICS_EVENTS:-false}"      # off by default
    assert env["ANALYTICS_PSEUDONYM_KEY"] == "${ANALYTICS_PSEUDONYM_KEY:-}"           # no default key
    example = (REPO / "backend" / ".env.example").read_text(encoding="utf-8")
    assert re.search(r"^ENABLE_ANALYTICS_EVENTS=false\s*$", example, re.M)
    assert re.search(r"^ANALYTICS_PSEUDONYM_KEY=\s*$", example, re.M)                 # no real value


def test_pipeline_service_feeds_the_dashboard(compose):
    services = compose["services"]
    pipe, dash = services["pipeline"], services["dashboard"]
    assert pipe["profiles"] == dash["profiles"] == ["data"]
    assert pipe["depends_on"]["db"]["condition"] == "service_healthy"
    env = _env(pipe)
    assert env["DATABASE_URL"] == _env(services["backend"])["DATABASE_URL"]
    assert env["ANALYTICS_PSEUDONYM_KEY"] == _env(services["backend"])["ANALYTICS_PSEUDONYM_KEY"]
    assert "ports" not in pipe
    assert dash["depends_on"]["pipeline"]["condition"] == "service_healthy"
    assert "/lake/gold/_manifest.json" in " ".join(pipe["healthcheck"]["test"])
    mounts = {v.split(":")[1]: v.split(":")[0] for v in pipe["volumes"]}
    assert dash["volumes"] == [f"{mounts['/lake/gold']}:/gold:ro"]     # the dashboard sees gold only
    assert {mounts["/lake"], mounts["/lake/gold"]} <= set(compose["volumes"])


def test_pipeline_image_files_and_pins_exist(compose):
    build = compose["services"]["pipeline"]["build"]
    dockerfile = (REPO / build["context"] / build["dockerfile"]).read_text(encoding="utf-8")
    sources = [m for line in re.findall(r"^COPY (.+)$", dockerfile, re.M) for m in line.split()[:-1]]
    assert sources and all((REPO / s).exists() for s in sources)
    assert '"medlake.pipeline", "schedule"' in dockerfile

    def pins(path):
        return dict(re.findall(r"^([A-Za-z0-9_\-\[\],]+)==(\S+)", (REPO / path).read_text(encoding="utf-8"), re.M))

    known = {**pins("backend/requirements.txt"), **pins("data/requirements.txt")}
    mine = pins("data/requirements-pipeline.txt")
    assert mine and all(known.get(name) == version for name, version in mine.items()), mine


def test_scheduled_run_on_a_new_install_gives_the_dashboard_something_to_read(tmp_path, monkeypatch):
    from medlake import pipeline
    monkeypatch.setenv("DATA_LAKE_DIR", str(tmp_path / "lake"))
    reset_app_db()                                              # tables, no events yet
    assert pipeline.main(["schedule", "--once", "--database-url", os.environ["DATABASE_URL"]]) == 0
    assert (tmp_path / "lake" / "gold" / "_manifest.json").exists()
    monkeypatch.delenv("GOLD_DIR", raising=False)
    monkeypatch.syspath_prepend(str(DATA / "dashboard"))
    sys.modules.pop("queries", None)
    for page in ("Home.py", "pages/1_AI_quality_and_cost.py", "pages/2_Product_speed.py",
                 "pages/3_Data_health.py"):
        at = AppTest.from_file(str(DATA / "dashboard" / page), default_timeout=60).run()
        assert not at.exception, (page, [e.value for e in at.exception])
