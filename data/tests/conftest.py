"""Data-platform tests. Offline, synthetic data only, never the app's real database or .env.

The backend reads DATABASE_URL once, at first import, so it is hard-set here to a throw-away
SQLite file before anything imports it (same rule as backend/tests/conftest.py)."""
import importlib.util
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

DATA = Path(__file__).resolve().parents[1]
BACKEND = DATA.parent / "backend"
for p in (str(DATA), str(BACKEND)):
    if p not in sys.path:
        sys.path.insert(0, p)

_TMP = tempfile.mkdtemp(prefix="medlake-test-")
os.environ["MEDSIGHT_SKIP_DOTENV"] = "1"
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_TMP, "app.db").replace("\\", "/")
os.environ["DATA_LAKE_DIR"] = os.path.join(_TMP, "lake-default")
os.environ["ENABLE_ANALYTICS_EVENTS"] = "true"
os.environ["ANALYTICS_PSEUDONYM_KEY"] = "data-tests-pseudonym-key-0123456789"
os.environ["AUDIT_ENABLED"] = "true"
os.environ["DBT_SEND_ANONYMOUS_USAGE_STATS"] = "false"
os.environ["DO_NOT_TRACK"] = "1"
os.environ["ANONYMIZED_TELEMETRY"] = "False"          # ChromaDB: no telemetry from tests
os.environ.setdefault("JWT_SECRET", "test-jwt-secret-not-for-production-0123456789")

# Heavy optional backend deps (ChromaDB, sentence-transformers, ...) are stubbed when absent,
# exactly as the backend suite does.
_spec = importlib.util.spec_from_file_location("_backend_stubs", BACKEND / "tests" / "stubs.py")
_stubs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_stubs)
_stubs.install_stubs()


def pytest_sessionstart(session):
    from src.db.session import engine
    db_path = os.path.abspath(engine.url.database or "")
    if not db_path.startswith(os.path.abspath(_TMP) + os.sep):
        raise RuntimeError(f"data tests must use the temporary database, got {engine.url!s}")


def pytest_sessionfinish(session, exitstatus):
    from src.db.session import engine
    engine.dispose()
    shutil.rmtree(_TMP, ignore_errors=True)


def reset_app_db():
    from src.db.models import Base
    from src.db.session import engine, create_tables
    Base.metadata.drop_all(bind=engine)
    create_tables()


@pytest.fixture()
def app_db():
    reset_app_db()
    from src.db.session import SessionLocal
    return SessionLocal


@pytest.fixture()
def lake(tmp_path, monkeypatch):
    from medlake.lake import Lake
    monkeypatch.setenv("DATA_LAKE_DIR", str(tmp_path / "lake"))
    return Lake(tmp_path / "lake")


def generate_small(patients=15, seed=11):
    from synthetic.generator import generate
    return generate(os.environ["DATABASE_URL"], seed=seed, patients=patients, days=400)


@pytest.fixture(scope="session")
def built(tmp_path_factory):
    """One full synthetic pipeline run shared by read-only tests (do not mutate it)."""
    from helpers import build_pipeline
    root = tmp_path_factory.mktemp("built-lake")
    out = build_pipeline(root)
    return out


@pytest.fixture()
def use_built(built, monkeypatch):
    monkeypatch.setenv("DATA_LAKE_DIR", str(built["root"]))
    return built
