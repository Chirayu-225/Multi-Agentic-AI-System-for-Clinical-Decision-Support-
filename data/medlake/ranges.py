"""Versioned ICMR reference ranges (SCD2) and the re-flagging backfill.

The app keeps grading against backend/src/flagging/icmr_reference_ranges.json, unchanged. The lake
keeps every VERSION of that file as rows with [valid_from, valid_to) dates, so each historical
result is graded against the range that was valid on its report date.

    python -m medlake.ranges show
    python -m medlake.ranges apply --json new_ranges.json --effective 2026-07-01   # + backfill

One row per (test, range key): canonical, range_key (adult_male, child, normal, ...), unit,
range_min/max, critical_low/high, source. `apply` closes every row whose content changed (or that
disappeared) at the effective date and opens a new row from that date. Applying the same file
again is a no-op (content hashes match).

backfill(): rebuilds the warehouse, diffs every result's flag against the previous build and
appends the differences to audit.flag_changes under a backfill id (hash of the range table), so
re-running the same backfill records nothing twice.
"""
import argparse
import hashlib
import json
from datetime import date
from pathlib import Path

import pyarrow as pa

from medlake.config import ICMR_JSON
from medlake.lake import FLAG_CHANGES, RANGES, Lake, utcnow

GENESIS = date(1900, 1, 1)
OPEN_END = date(9999, 12, 31)


def _f(v):
    return None if v is None else float(v)


def rows_from_json(doc: dict) -> list[dict]:
    """Flatten the app's JSON: one row per (canonical, range_key)."""
    out = []
    for canonical, spec in sorted(doc.items()):
        for key, rng in sorted(spec.get("ranges", {}).items()):
            row = {"canonical": canonical, "range_key": key, "unit": spec.get("unit"),
                   "range_min": _f(rng.get("min")), "range_max": _f(rng.get("max")),
                   "critical_low": _f(spec.get("critical_low")), "critical_high": _f(spec.get("critical_high")),
                   "source": spec.get("source")}
            row["content_hash"] = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()[:16]
            out.append(row)
    return out


def scd2_merge(existing: list[dict], new_rows: list[dict], effective: date) -> list[dict]:
    """Return the full SCD2 table after applying `new_rows` from `effective` on."""
    version_id = f"{effective.isoformat()}#" + hashlib.sha256(
        "".join(r["content_hash"] for r in new_rows).encode()).hexdigest()[:8]
    table = [dict(r) for r in existing]
    open_rows = {(r["canonical"], r["range_key"]): r for r in table if r["valid_to"] == OPEN_END}
    latest = max((r["valid_from"] for r in open_rows.values()), default=GENESIS)
    if effective < latest:
        raise ValueError(f"effective date {effective} is before the latest version ({latest}); "
                         "out-of-order corrections are not supported")
    incoming = {(r["canonical"], r["range_key"]): r for r in new_rows}
    for key, cur in open_rows.items():
        new = incoming.get(key)
        if new is None or new["content_hash"] != cur["content_hash"]:
            cur["valid_to"], cur["is_current"] = effective, False
    for key, new in incoming.items():
        cur = open_rows.get(key)
        if cur is not None and cur["content_hash"] == new["content_hash"]:
            continue
        table.append({**new, "range_id": f"{new['canonical']}:{new['range_key']}:{effective.isoformat()}",
                      "version_id": version_id, "valid_from": effective, "valid_to": OPEN_END, "is_current": True})
    return table


def current_table(lake: Lake) -> list[dict]:
    return lake.read(RANGES).to_pylist()


def _write(lake: Lake, rows: list[dict]) -> None:
    t = lake.table(RANGES)
    t.overwrite(pa.Table.from_pylist(rows, schema=t.schema().as_arrow()))   # one snapshot per version


def ensure_initial(lake: Lake, json_path: Path = ICMR_JSON) -> bool:
    """Load the app's JSON as the first version (valid since GENESIS) if the table is empty."""
    if current_table(lake):
        return False
    doc = json.loads(Path(json_path).read_text(encoding="utf-8"))
    _write(lake, scd2_merge([], rows_from_json(doc), GENESIS))
    return True


def apply_change(lake: Lake, doc: dict, effective: date) -> dict:
    ensure_initial(lake)
    before = current_table(lake)
    after = scd2_merge(before, rows_from_json(doc), effective)
    changed = len(after) - len(before)
    if changed:
        _write(lake, after)
    return {"rows_added": changed, "rows_closed": sum(1 for a in after if a["valid_to"] == effective)}


def backfill_id(lake: Lake) -> str:
    rows = sorted(current_table(lake), key=lambda r: r["range_id"])
    return "bf_" + hashlib.sha256(json.dumps(
        [(r["range_id"], r["content_hash"], str(r["valid_to"])) for r in rows]).encode()).hexdigest()[:12]


def record_flag_changes(lake: Lake, before: list[dict], after: list[dict]) -> dict:
    """Diff two snapshots of fct_lab_flags rows (result_id, severity, range_id, ...) and append the
    changes under the current backfill id. Re-running with the same ranges records nothing new."""
    bid = backfill_id(lake)
    done = lake.read(FLAG_CHANGES, fields=("backfill_id",)).column(0).to_pylist()
    if bid in set(done):
        return {"backfill_id": bid, "changed": 0, "already_recorded": True}
    old = {r["result_id"]: r for r in before}
    changes, now = [], utcnow()
    for r in after:
        o = old.get(r["result_id"])
        if o is None:
            continue
        if o["severity"] != r["severity"]:                     # a flag change, not just a new range id
            changes.append({"backfill_id": bid, "run_at": now, "result_id": r["result_id"],
                            "pseudo_patient_id": r["pseudo_patient_id"], "canonical": r["canonical"],
                            "report_date": r["report_date"], "old_severity": o["severity"],
                            "new_severity": r["severity"], "old_range_id": o["range_id"],
                            "new_range_id": r["range_id"]})
    if changes:
        t = lake.table(FLAG_CHANGES)
        t.append(pa.Table.from_pylist(changes, schema=t.schema().as_arrow()))
    return {"backfill_id": bid, "changed": len(changes), "already_recorded": False}


def backfill(lake: Lake) -> dict:
    """Re-flag history with the current range versions and record what changed."""
    from medlake import warehouse
    before = warehouse.read_flags()
    warehouse.build(lake)
    return record_flag_changes(lake, before, warehouse.read_flags())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Versioned ICMR reference ranges.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show")
    a = sub.add_parser("apply")
    a.add_argument("--json", type=Path, required=True)
    a.add_argument("--effective", type=date.fromisoformat, required=True)
    a.add_argument("--no-backfill", action="store_true")
    args = ap.parse_args(argv)
    lake = Lake()
    ensure_initial(lake)
    if args.cmd == "show":
        for r in sorted(current_table(lake), key=lambda r: (r["canonical"], r["range_key"], r["valid_from"])):
            print(r["canonical"], r["range_key"], r["range_min"], r["range_max"], r["valid_from"], r["valid_to"])
        return 0
    res = apply_change(lake, json.loads(args.json.read_text(encoding="utf-8")), args.effective)
    if not args.no_backfill:
        res["backfill"] = backfill(lake)
    print(json.dumps(res, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
