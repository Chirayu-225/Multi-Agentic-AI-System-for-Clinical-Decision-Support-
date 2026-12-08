"""Erasure must reach the lake: with events switched off, when only the lake still holds the patient,
and against a replay of an export taken before the erasure."""
import pytest

from conftest import generate_small, reset_app_db
from helpers import sql
from test_privacy import chroma  # noqa: F401 - isolated ChromaDB fixture

VICTIM, OTHER = "SYN0002", "SYN0003"


@pytest.fixture()
def ingested(tmp_path, monkeypatch, chroma):  # noqa: F811
    from medlake.consumer import consume
    from medlake.lake import Lake
    from src.db.session import SessionLocal
    monkeypatch.setenv("DATA_LAKE_DIR", str(tmp_path / "lake"))
    reset_app_db()
    generate_small(patients=6, seed=4)
    lake = Lake(tmp_path / "lake")
    consume(SessionLocal, lake)
    return lake


def _pseudo(pid):
    from medlake.backend import pseudonym
    return pseudonym("p", pid)


def _rows(lake, pid):
    from medlake.lake import EVENTS
    return lake.read(EVENTS, fields=("pseudo_patient_id",)).column(0).to_pylist().count(_pseudo(pid))


def _app_delete(pid):
    """What DELETE /patient/{id} runs."""
    from src.db.session import SessionLocal
    from src.privacy.erasure import erase_patient
    with SessionLocal() as db:
        erase_patient(db, pid, actor="dr.test", role="clinician")


def test_erasure_with_events_off_still_reaches_the_lake(ingested, monkeypatch):
    from medlake.consumer import consume
    from src.db.session import SessionLocal
    assert _rows(ingested, VICTIM)
    monkeypatch.setenv("ENABLE_ANALYTICS_EVENTS", "false")
    _app_delete(VICTIM)
    consume(SessionLocal, ingested)
    assert _rows(ingested, VICTIM) == 0 and _rows(ingested, OTHER)


def test_lake_only_erasure(ingested, monkeypatch):
    from medlake.privacy import NothingToErase, erase_patient_everywhere
    from src.db.models import AuditEvent
    from src.db.session import SessionLocal
    with monkeypatch.context() as mp:                    # deleted earlier without a key: no tombstone
        mp.delenv("ANALYTICS_PSEUDONYM_KEY")
        _app_delete(VICTIM)
    assert _rows(ingested, VICTIM)

    detail = erase_patient_everywhere(VICTIM, actor="privacy.officer", lake=ingested, rebuild=False)
    assert detail["lake_only"] is True and detail["lake_rows_deleted"] > 0
    assert _rows(ingested, VICTIM) == 0 and _rows(ingested, OTHER)
    with SessionLocal() as db:
        ev = db.query(AuditEvent).order_by(AuditEvent.id.desc()).first()
        assert ev.action == "patient.delete" and ev.resource == f"patient:{VICTIM}" and ev.detail["lake_only"]
    with pytest.raises(NothingToErase):
        erase_patient_everywhere("NOBODY", actor="privacy.officer", lake=ingested, rebuild=False)


def test_replaying_an_old_export_does_not_restore_an_erased_patient(ingested, tmp_path):
    from medlake import replay
    from medlake.privacy import erase_patient_everywhere
    old = tmp_path / "old.jsonl"
    replay.export(ingested, old)
    others = _rows(ingested, OTHER)
    erase_patient_everywhere(VICTIM, actor="privacy.officer", lake=ingested, rebuild=False)

    for action in (replay.load, replay.rebuild):
        assert action(ingested, old)["suppressed"] > 0
        assert _rows(ingested, VICTIM) == 0 and _rows(ingested, OTHER) == others


def test_dbt_models_exclude_erased_patients_even_if_bronze_holds_them(ingested):
    import pyarrow as pa
    from medlake import warehouse
    from medlake.lake import EVENTS

    table = ingested.table(EVENTS)
    stale = ingested.read(EVENTS).to_pylist()
    stale = [r for r in stale if r["pseudo_patient_id"] == _pseudo(VICTIM)]
    ingested.suppress(_pseudo(VICTIM))
    ingested.delete_patient(_pseudo(VICTIM))
    table = ingested.table(EVENTS)
    table.append(pa.Table.from_pylist(stale, schema=table.schema().as_arrow()))   # bypasses the ingest filter
    warehouse.build(ingested)
    for name in ("silver.stg_events", "silver.fct_reports", "silver.fct_lab_results", "gold.patient_features"):
        n = sql(ingested.root, f"select count(*) n from {name} where pseudo_patient_id = ?", [_pseudo(VICTIM)])
        assert n[0]["n"] == 0, name
    health = sql(ingested.root, "select duplicate_events_dropped d from gold.mart_data_health")
    assert health[0]["d"] == 0


def test_a_failed_lake_only_erasure_is_audited(ingested, monkeypatch):
    from medlake import privacy
    from src.db.models import AuditEvent
    from src.db.session import SessionLocal
    with monkeypatch.context() as mp:
        mp.delenv("ANALYTICS_PSEUDONYM_KEY")
        _app_delete(VICTIM)

    def broken(lake):
        def erase(pid):
            raise OSError("disk gone")
        return erase
    monkeypatch.setattr(privacy, "lake_eraser", broken)
    with pytest.raises(OSError):
        privacy.erase_patient_everywhere(VICTIM, actor="privacy.officer", lake=ingested, rebuild=False)
    with SessionLocal() as db:
        ev = db.query(AuditEvent).order_by(AuditEvent.id.desc()).first()
        assert ev.outcome == "failure" and ev.detail["failed_store"] == "lake"
