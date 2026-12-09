"""pip-audit for data/requirements.txt, with a documented list of accepted advisories.

    python data/tools/check_pip_audit.py [--today YYYY-MM-DD] [--audit-args "..."]

data/.pip-audit-ignore holds one accepted advisory per line:

    ID | package | review-by YYYY-MM-DD | reason

Rules (each makes the run fail):
  * an entry needs an ID, a package, a valid review date and a reason of at least 20 characters;
  * an entry whose review date has passed is expired: look at it again, then renew or remove it;
  * an entry applies to ITS package only: the same ID on another package is still reported;
  * an entry may not name a package that backend/requirements.txt or requirements-dev.txt lists. Those
    advisories can only be accepted in backend/.pip-audit-ignore, so this list cannot hide them;
  * an entry that matches no advisory any more is stale: remove it.
Any advisory not covered by a valid entry fails the run. Standard library only.
"""
import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MIN_REASON = 20


def canon(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass(frozen=True)
class Entry:
    vuln_id: str
    package: str
    review_by: date
    reason: str
    line: int


def parse_entries(text: str) -> tuple[list[Entry], list[str]]:
    entries, errors = [], []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|", 3)]
        if len(parts) != 4 or not all(parts):
            errors.append(f"line {n}: expected 'ID | package | review-by YYYY-MM-DD | reason'")
            continue
        vuln_id, package, review, reason = parts
        m = re.fullmatch(r"review-by (\d{4}-\d{2}-\d{2})", review)
        try:
            review_by = date.fromisoformat(m.group(1)) if m else None
        except ValueError:
            review_by = None
        if review_by is None:
            errors.append(f"line {n} ({vuln_id}): review date must read 'review-by YYYY-MM-DD'")
            continue
        if len(reason) < MIN_REASON:
            errors.append(f"line {n} ({vuln_id}): the reason is too short to explain anything")
            continue
        entries.append(Entry(vuln_id, canon(package), review_by, reason, n))
    return entries, errors


def requirement_names(*texts: str) -> set[str]:
    names = set()
    for text in texts:
        for line in text.splitlines():
            m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", line)
            if m and not line.lstrip().startswith(("#", "-")):
                names.add(canon(m.group(1)))
    return names


def backend_ignored_ids(text: str) -> set[str]:
    return {line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")}


def evaluate(deps: list[dict], entries: list[Entry], backend_packages: set[str], backend_ids: set[str],
             today: date) -> tuple[list[str], list[str]]:
    """Returns (problems, notes). No problems = pass."""
    problems, notes = [], []
    for e in entries:
        if e.package in backend_packages:
            problems.append(f"line {e.line}: {e.vuln_id} names '{e.package}', which the backend requires; "
                            "accept it in backend/.pip-audit-ignore instead")
        if e.review_by < today:
            problems.append(f"line {e.line}: {e.vuln_id} ({e.package}) was due for review on {e.review_by}")
    usable = {(e.vuln_id, e.package) for e in entries if e.package not in backend_packages}
    used = set()
    for dep in deps:
        package = canon(dep["name"])
        for vuln in dep.get("vulns") or []:
            ids = {vuln["id"], *vuln.get("aliases", [])}
            if package in backend_packages:
                if not ids & backend_ids:
                    problems.append(f"{package} {dep['version']}: {vuln['id']} (backend requirement, not accepted "
                                    "in backend/.pip-audit-ignore)")
                continue
            hit = next(((i, package) for i in sorted(ids) if (i, package) in usable), None)
            if hit:
                used.add(hit)
            else:
                fixes = ", ".join(vuln.get("fix_versions") or []) or "none known"
                problems.append(f"{package} {dep['version']}: {vuln['id']} (fixed in {fixes})")
    for e in entries:
        if e.package not in backend_packages and (e.vuln_id, e.package) not in used:
            problems.append(f"line {e.line}: {e.vuln_id} ({e.package}) matches no advisory now; remove it")
    if entries:
        soonest = min(entries, key=lambda e: e.review_by)
        notes.append(f"{len(used)} accepted advisories in use; next review: {soonest.review_by} ({soonest.package})")
    return problems, notes


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--today", type=date.fromisoformat, default=date.today())
    ap.add_argument("--audit-args", default="", help="extra pip-audit arguments (tests use --no-deps --disable-pip)")
    ap.add_argument("--requirements", default=str(REPO / "data" / "requirements.txt"))
    args = ap.parse_args(argv)

    ignore = (REPO / "data" / ".pip-audit-ignore").read_text(encoding="utf-8")
    entries, errors = parse_entries(ignore)
    backend = [REPO / "backend" / "requirements.txt", REPO / "backend" / "requirements-dev.txt"]
    packages = requirement_names(*(p.read_text(encoding="utf-8") for p in backend))
    ids = backend_ignored_ids((REPO / "backend" / ".pip-audit-ignore").read_text(encoding="utf-8"))
    cmd = ["pip-audit", "-r", args.requirements, "-f", "json", *args.audit_args.split()]
    run = subprocess.run(cmd, capture_output=True, text=True)             # nosec B603 B607 - fixed command
    try:
        deps = json.loads(run.stdout)["dependencies"]
    except (ValueError, KeyError):
        print("pip-audit produced no result:\n" + run.stderr[-800:], file=sys.stderr)
        return 2
    problems, notes = evaluate(deps, entries, packages, ids, args.today)
    problems = errors + problems
    for note in notes:
        print(note)
    for p in problems:
        print("FAIL:", p, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
