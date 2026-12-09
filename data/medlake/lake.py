"""The lake: Iceberg tables in a PyIceberg SQLite catalog under DATA_LAKE_DIR.

  bronze.events          raw event envelopes (one row per idempotency key)
  bronze.quarantine      envelopes that failed the contract, with the reason
  reference.icmr_ranges  SCD2 versions of the ICMR reference ranges (see ranges.py)
  audit.flag_changes     what each range backfill changed (see ranges.py)
  audit.erased_patients  suppression list: a hash of every erased pseudonym; nothing for them is
                         ingested again, whether it comes from the outbox or a replayed export

Appends are atomic Iceberg commits. Erasure = row delete + expiring every older snapshot + removing
every file no longer referenced by the current snapshot, so deleted rows do not survive in old
data files or manifests (Iceberg keeps them for time travel otherwise).
"""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
from pyiceberg.catalog.sql import SqlCatalog
from pyiceberg.exceptions import NoSuchTableError
from pyiceberg.expressions import EqualTo, In
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.transforms import IdentityTransform, MonthTransform
from pyiceberg.types import (BooleanType, DateType, DoubleType, IntegerType, LongType, NestedField,
                             StringType, TimestampType)

from medlake import contract
from medlake.config import lake_dir

EVENTS, QUARANTINE, RANGES, FLAG_CHANGES = ("bronze.events", "bronze.quarantine",
                                            "reference.icmr_ranges", "audit.flag_changes")
SUPPRESSED = "audit.erased_patients"

EVENTS_SCHEMA = Schema(
    NestedField(1, "event_id", StringType(), required=True),
    NestedField(2, "idempotency_key", StringType(), required=True),
    NestedField(3, "event_type", StringType(), required=True),
    NestedField(4, "schema_version", IntegerType(), required=True),
    NestedField(5, "occurred_at", TimestampType(), required=True),
    NestedField(6, "ingested_at", TimestampType(), required=True),
    NestedField(7, "pseudo_patient_id", StringType(), required=False),
    NestedField(8, "pseudo_report_id", StringType(), required=False),
    NestedField(9, "source_outbox_id", LongType(), required=False),
    NestedField(10, "payload", StringType(), required=True),
)
EVENTS_SPEC = PartitionSpec(PartitionField(3, 1000, IdentityTransform(), "event_type"),
                            PartitionField(5, 1001, MonthTransform(), "occurred_month"))

QUARANTINE_SCHEMA = Schema(
    NestedField(1, "ingested_at", TimestampType(), required=True),
    NestedField(2, "source_outbox_id", LongType(), required=False),
    NestedField(3, "kind", StringType(), required=False),
    NestedField(4, "pseudo_patient_id", StringType(), required=False),
    NestedField(5, "reason", StringType(), required=True),
    NestedField(6, "payload", StringType(), required=False),
)

RANGES_SCHEMA = Schema(
    NestedField(1, "range_id", StringType(), required=True),
    NestedField(2, "canonical", StringType(), required=True),
    NestedField(3, "range_key", StringType(), required=True),
    NestedField(4, "unit", StringType(), required=False),
    NestedField(5, "range_min", DoubleType(), required=False),
    NestedField(6, "range_max", DoubleType(), required=False),
    NestedField(7, "critical_low", DoubleType(), required=False),
    NestedField(8, "critical_high", DoubleType(), required=False),
    NestedField(9, "source", StringType(), required=False),
    NestedField(10, "content_hash", StringType(), required=True),
    NestedField(11, "version_id", StringType(), required=True),
    NestedField(12, "valid_from", DateType(), required=True),
    NestedField(13, "valid_to", DateType(), required=True),
    NestedField(14, "is_current", BooleanType(), required=True),
)

FLAG_CHANGES_SCHEMA = Schema(
    NestedField(1, "backfill_id", StringType(), required=True),
    NestedField(2, "run_at", TimestampType(), required=True),
    NestedField(3, "result_id", StringType(), required=True),
    NestedField(4, "pseudo_patient_id", StringType(), required=False),
    NestedField(5, "canonical", StringType(), required=False),
    NestedField(6, "report_date", DateType(), required=False),
    NestedField(7, "old_severity", StringType(), required=False),
    NestedField(8, "new_severity", StringType(), required=False),
    NestedField(9, "old_range_id", StringType(), required=False),
    NestedField(10, "new_range_id", StringType(), required=False),
)

# The hash, not the pseudonym: after erasure the lake holds nothing that links to the old rows.
SUPPRESSED_SCHEMA = Schema(
    NestedField(1, "pseudo_hash", StringType(), required=True),
    NestedField(2, "erased_at", TimestampType(), required=True),
)


def pseudo_hash(pseudo_patient_id: str) -> str:
    return hashlib.sha256(pseudo_patient_id.encode()).hexdigest()


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _ts(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)


class Lake:
    def __init__(self, root: Path | None = None):
        self.root = Path(root or lake_dir()).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        # A POSIX path, not a file:// URI: PyIceberg's PyArrow IO mangles file URIs on Windows.
        self.catalog = SqlCatalog("medlake", uri=f"sqlite:///{self.root.as_posix()}/catalog.db",
                                  warehouse=f"{self.root.as_posix()}/warehouse")
        for ns in ("bronze", "reference", "audit"):
            self.catalog.create_namespace_if_not_exists(ns)
        self._specs = {EVENTS: (EVENTS_SCHEMA, EVENTS_SPEC), QUARANTINE: (QUARANTINE_SCHEMA, None),
                       RANGES: (RANGES_SCHEMA, None), FLAG_CHANGES: (FLAG_CHANGES_SCHEMA, None),
                       SUPPRESSED: (SUPPRESSED_SCHEMA, None)}

    def table(self, name: str):
        schema, spec = self._specs[name]
        kw = {"partition_spec": spec} if spec else {}
        return self.catalog.create_table_if_not_exists(name, schema=schema, **kw)

    def read(self, name: str, row_filter=None, fields: tuple = ("*",)) -> pa.Table:
        t = self.table(name)
        if t.metadata.current_snapshot_id is None:
            return t.schema().as_arrow().empty_table()
        kw = {"row_filter": row_filter} if row_filter is not None else {}
        return t.scan(selected_fields=fields, **kw).to_arrow()

    # ── suppression list ───────────────────────────────────────────────────────
    def suppressed(self) -> set[str]:
        return set(self.read(SUPPRESSED, fields=("pseudo_hash",)).column(0).to_pylist())

    def suppress(self, pseudo_patient_id: str) -> None:
        h = pseudo_hash(pseudo_patient_id)
        if h not in self.suppressed():
            t = self.table(SUPPRESSED)
            t.append(pa.Table.from_pylist([{"pseudo_hash": h, "erased_at": utcnow()}], schema=t.schema().as_arrow()))

    # ── bronze ─────────────────────────────────────────────────────────────────
    def existing_keys(self, keys: set[str]) -> set[str]:
        if not keys:
            return set()
        got = self.read(EVENTS, In("idempotency_key", keys), ("idempotency_key",))
        return set(got.column("idempotency_key").to_pylist())

    def append_events(self, records: list[dict], ingested_at: datetime | None = None) -> dict:
        """records: [{"payload": envelope, "source_outbox_id": int|None, "kind": str|None}].
        Idempotent: keys already in bronze (or repeated in the batch) are dropped. One commit."""
        ingested_at = ingested_at or utcnow()
        good, bad, seen = [], [], set()
        erased, suppressed = self.suppressed(), 0
        for rec in records:
            env = rec.get("payload")
            pid = env.get("pseudo_patient_id") if isinstance(env, dict) else None
            if erased and isinstance(pid, str) and pseudo_hash(pid) in erased:
                suppressed += 1
                continue
            problems = contract.validate(env)
            if not problems and rec.get("kind") and rec["kind"] != env["schema"]:
                problems = [f"outbox kind {rec['kind']} != envelope schema {env['schema']}"]
            if problems:
                bad.append({"ingested_at": ingested_at, "source_outbox_id": rec.get("source_outbox_id"),
                            "kind": rec.get("kind"),
                            # only a well-formed pseudonym is kept as a column (erasure deletes by it)
                            "pseudo_patient_id": (env.get("pseudo_patient_id") if isinstance(env, dict)
                                                  and str(env.get("pseudo_patient_id", "")).startswith("p_") else None),
                            "reason": "; ".join(problems)[:1000], "payload": json.dumps(env, default=str)})
                continue
            if env["idempotency_key"] in seen:
                continue
            seen.add(env["idempotency_key"])
            good.append((rec, env))
        dupes = self.existing_keys(seen)
        rows = [{
            "event_id": env["event_id"], "idempotency_key": env["idempotency_key"],
            "event_type": env["schema"], "schema_version": env["schema_version"],
            "occurred_at": _ts(env["occurred_at"]), "ingested_at": ingested_at,
            "pseudo_patient_id": env.get("pseudo_patient_id"), "pseudo_report_id": env.get("pseudo_report_id"),
            "source_outbox_id": rec.get("source_outbox_id"),
            "payload": json.dumps(env, sort_keys=True, separators=(",", ":")),
        } for rec, env in good if env["idempotency_key"] not in dupes]
        if rows:
            t = self.table(EVENTS)
            t.append(pa.Table.from_pylist(rows, schema=t.schema().as_arrow()))
        if bad:
            q = self.table(QUARANTINE)
            q.append(pa.Table.from_pylist(bad, schema=q.schema().as_arrow()))
        return {"written": len(rows), "duplicates": len(records) - len(rows) - len(bad) - suppressed,
                "quarantined": len(bad), "suppressed": suppressed}

    # ── erasure ────────────────────────────────────────────────────────────────
    def count_patient(self, pseudo_patient_id: str) -> int:
        return sum(self.read(name, EqualTo("pseudo_patient_id", pseudo_patient_id), ("pseudo_patient_id",)).num_rows
                   for name in (EVENTS, QUARANTINE, FLAG_CHANGES))

    def delete_patient(self, pseudo_patient_id: str) -> int:
        """Delete every row for this pseudonym in every table, then purge old snapshots and files.
        Returns the number of rows deleted."""
        deleted = 0
        for name in (EVENTS, QUARANTINE, FLAG_CHANGES):
            t = self.table(name)
            if t.metadata.current_snapshot_id is None:
                continue
            n = self.read(name, EqualTo("pseudo_patient_id", pseudo_patient_id), ("pseudo_patient_id",)).num_rows
            if n:
                t.delete(EqualTo("pseudo_patient_id", pseudo_patient_id))
                deleted += n
            self.purge_history(name)
        return deleted

    def purge_history(self, name: str) -> int:
        """Expire every snapshot but the current one, then delete files no longer referenced
        (data files, manifests, manifest lists, old metadata.json). Returns files removed."""
        t = self.table(name)
        current = t.metadata.current_snapshot_id
        old = [s.snapshot_id for s in t.metadata.snapshots if s.snapshot_id != current]
        if old:
            t.maintenance.expire_snapshots().by_ids(old).commit()
        t = self.catalog.load_table(name)
        keep = {Path(t.metadata_location.replace("file://", "")).resolve()}
        if t.metadata.current_snapshot_id is not None:
            snap = t.current_snapshot()
            keep.add(Path(snap.manifest_list).resolve())
            for m in snap.manifests(t.io):
                keep.add(Path(m.manifest_path).resolve())
            for f in t.inspect.files().column("file_path").to_pylist():
                keep.add(Path(f).resolve())
        table_dir = Path(t.metadata.location.replace("file://", "")).resolve()
        removed = 0
        for f in table_dir.rglob("*"):
            if f.is_file() and f.resolve() not in keep:
                f.unlink()
                removed += 1
        return removed

    def files(self) -> list[Path]:
        return [p for p in self.root.rglob("*") if p.is_file()]
