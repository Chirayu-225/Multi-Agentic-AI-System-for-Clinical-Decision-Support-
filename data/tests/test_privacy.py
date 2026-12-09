"""Feature 6: one call erases a patient from the app database, ChromaDB and every part of the lake,
writes an audit entry through the existing hash chain, and nothing of the patient remains."""
import json

import pyarrow.parquet as pq
import pytest

from helpers import build_pipeline, sql

VICTIM, OTHER = "SYN0002", "SYN0003"


class _Vec:
    def tolist(self):
        return [0.1, 0.2, 0.3]


class FakeEmbedder:
    def encode(self, text):
        return _Vec()


class FakeCollection:
    def __init__(self):
        self.rows = {}

    def upsert(self, ids, embeddings, documents, metadatas):
        self.rows.update({i: (d, m) for i, d, m in zip(ids, documents, metadatas)})

    def get(self, include=None):
        return {"ids": list(self.rows)}


class FakeChroma:
    def __init__(self):
        self.cols = {}

    def get_or_create_collection(self, name, metadata=None):
        return self.cols.setdefault(name, FakeCollection())

    def list_collections(self):
        return list(self.cols)

    def delete_collection(self, name):
        del self.cols[name]


@pytest.fixture()
def chroma(tmp_path, monkeypatch):
    """The real ChromaDB (local persistent store) when installed; a faithful fake in CI, where the
    backend's light requirements do not include it."""
    from src.tools import history_store
    try:
        import chromadb
        if getattr(chromadb, "__file__", None) is None:      # the backend tests' stub module, not the real package
            raise ImportError("chromadb is stubbed")
        from chromadb.config import Settings
        client = chromadb.PersistentClient(path=str(tmp_path / "chroma"), settings=Settings(anonymized_telemetry=False))
        real = True
    except Exception:  # noqa: BLE001 - stubbed module
        client, real = FakeChroma(), False
    monkeypatch.setattr(history_store, "_client", client)
    monkeypatch.setattr(history_store, "_get_embedder", lambda: FakeEmbedder())
    return client, real


def _names(client):
    return {getattr(c, "name", c) for c in client.list_collections()}


def test_erase_patient_everywhere(tmp_path, chroma, monkeypatch):
    from medlake.backend import pseudonym
    from medlake.lake import EVENTS, FLAG_CHANGES, QUARANTINE
    from medlake.privacy import erase_patient_everywhere
    from src.db.models import AgentRun, AuditEvent, LlmCall, OutboxEvent, Patient, Report, UploadJob
    from src.db.session import SessionLocal
    from src.security.audit import verify_chain
    from src.tools.history_store import store_report

    client, _ = chroma
    p = build_pipeline(tmp_path / "lake", patients=12, seed=4)
    root, lake = p["root"], p["lake"]
    for pid in (VICTIM, OTHER):
        store_report(pid, "redacted synthetic text", [], "2025-03-01", report_id=f"{pid}-r")
    pv, po = pseudonym("p", VICTIM), pseudonym("p", OTHER)
    with SessionLocal() as db:
        victim_reports = [r.id for r in db.query(Report).filter(Report.patient_id == VICTIM)]
    assert victim_reports and sql(root, "select count(*) n from silver.fct_reports where pseudo_patient_id=?", [pv])[0]["n"]

    detail = erase_patient_everywhere(VICTIM, actor="privacy.officer", lake=lake)
    assert detail["lake_rows_deleted"] > 0 and detail["history_store_cleared"] is True
    assert detail["warehouse_rebuilt"] is True

    # 1. app database
    with SessionLocal() as db:
        assert db.query(Patient).filter(Patient.id == VICTIM).count() == 0
        assert db.query(Report).filter(Report.patient_id == VICTIM).count() == 0
        assert db.query(UploadJob).filter(UploadJob.patient_id == VICTIM).count() == 0
        assert db.query(OutboxEvent).filter(OutboxEvent.patient_id == VICTIM).count() == 0
        assert db.query(AgentRun).filter(AgentRun.report_id.in_(victim_reports)).count() == 0
        assert db.query(LlmCall).filter(LlmCall.report_id.in_(victim_reports)).count() == 0
        assert db.query(Patient).filter(Patient.id == OTHER).count() == 1       # nobody else touched
    # 2. ChromaDB
    assert "patient-" + VICTIM not in _names(client) and "patient-" + OTHER in _names(client)
    # 3. lake: Iceberg tables, every Parquet file on disk (incl. any orphan), every DuckDB table
    for t in (EVENTS, QUARANTINE, FLAG_CHANGES):
        assert pv not in set(lake.read(t, fields=("pseudo_patient_id",)).column(0).to_pylist())
    assert po in set(lake.read(EVENTS, fields=("pseudo_patient_id",)).column(0).to_pylist())
    for f in root.rglob("*.parquet"):
        assert pv not in json.dumps(pq.ParquetFile(f).read().to_pylist(), default=str), f
    cols = sql(root, "select table_schema s, table_name t, column_name c from information_schema.columns "
                     "where data_type = 'VARCHAR' or data_type = 'JSON'")
    for c in cols:
        hits = sql(root, f'select count(*) n from "{c["s"]}"."{c["t"]}" where "{c["c"]}"::varchar like ?', [f"%{pv}%"])
        assert hits[0]["n"] == 0, c
    # raw bytes of every lake file: neither the raw id nor the pseudonym (catches metadata, logs, stats)
    for f in (x for x in root.rglob("*") if x.is_file()):
        data = f.read_bytes()
        assert pv.encode() not in data and VICTIM.encode() not in data, f
    # 4. audit: one critical entry through the existing chain, with per-store counts
    with SessionLocal() as db:
        ev = db.query(AuditEvent).filter(AuditEvent.action == "patient.delete").order_by(AuditEvent.id.desc()).first()
        assert ev.resource == f"patient:{VICTIM}" and ev.actor == "privacy.officer"
        assert ev.detail["lake_rows_deleted"] == detail["lake_rows_deleted"]
        assert verify_chain(db)["ok"]


def test_lake_failure_stops_the_erasure_before_the_database(tmp_path, chroma, monkeypatch):
    from medlake import privacy
    from src.db.models import Patient
    from src.db.session import SessionLocal
    from src.privacy.erasure import ErasureFailed

    from conftest import generate_small, reset_app_db
    from medlake.lake import Lake
    reset_app_db()
    generate_small(patients=4, seed=4)                    # no lake build needed: the eraser fails first
    p = {"lake": Lake(tmp_path / "lake")}

    def broken(lake):
        def erase(pid):
            raise OSError("disk gone")
        return erase
    monkeypatch.setattr(privacy, "lake_eraser", broken)
    with pytest.raises(ErasureFailed) as e:
        privacy.erase_patient_everywhere("SYN0001", actor="x", lake=p["lake"], rebuild=False)
    assert e.value.store == "lake_rows_deleted"
    with SessionLocal() as db:
        assert db.query(Patient).filter(Patient.id == "SYN0001").count() == 1
