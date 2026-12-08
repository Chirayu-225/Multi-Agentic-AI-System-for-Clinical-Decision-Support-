"""Replay tool: move events between the lake and JSONL files, idempotently.

    python -m medlake.replay export events.jsonl      bronze -> JSONL (ordered by occurred_at)
    python -m medlake.replay load events.jsonl        JSONL -> bronze (keys already present are skipped)
    python -m medlake.replay rebuild events.jsonl     drop bronze, then load (recover / re-ingest)

A JSONL line is one event envelope (the contract in medlake/contract.py). Loading the same file
twice changes nothing: bronze deduplicates on idempotency_key. Events of erased patients are dropped
(the lake's suppression list), so an export taken before an erasure cannot bring them back.
"""
import argparse
import json
from pathlib import Path

from medlake.lake import EVENTS, Lake


def export(lake: Lake, path: Path) -> int:
    t = lake.read(EVENTS, fields=("occurred_at", "idempotency_key", "payload")).sort_by(
        [("occurred_at", "ascending"), ("idempotency_key", "ascending")])
    with open(path, "w", encoding="utf-8") as f:
        for p in t.column("payload").to_pylist():
            f.write(p + "\n")
    return t.num_rows


def load(lake: Lake, path: Path, batch: int = 1000) -> dict:
    totals = {"written": 0, "duplicates": 0, "quarantined": 0, "suppressed": 0}
    buf: list[dict] = []

    def flush():
        res = lake.append_events(buf)
        for k in totals:
            totals[k] += res[k]
        buf.clear()

    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    payload = {"unparseable": line[:200]}
                buf.append({"payload": payload, "source_outbox_id": None, "kind": None})
                if len(buf) >= batch:
                    flush()
    if buf:
        flush()
    return totals


def rebuild(lake: Lake, path: Path) -> dict:
    lake.catalog.purge_table(EVENTS)          # drop + delete its files
    return load(lake, path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("action", choices=["export", "load", "rebuild"])
    ap.add_argument("path", type=Path)
    args = ap.parse_args(argv)
    lake = Lake()
    out = {"export": lambda: {"exported": export(lake, args.path)},
           "load": lambda: load(lake, args.path), "rebuild": lambda: rebuild(lake, args.path)}[args.action]()
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
