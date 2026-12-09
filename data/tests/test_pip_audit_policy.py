"""The accepted-advisory list for data/ cannot hide anything it should not, and cannot go stale."""
import sys
from datetime import date
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import check_pip_audit as policy  # noqa: E402

TODAY = date(2026, 12, 9)
GOOD = "PYSEC-1 | pillow | review-by 2027-03-09 | not reachable: the dashboard opens no images at all\n"


def run(ignore, deps, backend_pkgs=frozenset({"fastapi"}), backend_ids=frozenset(), today=TODAY):
    entries, errors = policy.parse_entries(ignore)
    problems, _ = policy.evaluate(deps, entries, set(backend_pkgs), set(backend_ids), today)
    return errors + problems


def dep(name, *ids, version="1.0"):
    return {"name": name, "version": version, "vulns": [{"id": i, "aliases": [], "fix_versions": ["2.0"]} for i in ids]}


def test_a_documented_entry_accepts_its_advisory_and_nothing_else():
    assert run(GOOD, [dep("Pillow", "PYSEC-1")]) == []
    assert any("PYSEC-2" in p for p in run(GOOD, [dep("pillow", "PYSEC-1", "PYSEC-2")]))


def test_an_entry_is_scoped_to_its_package():
    problems = run(GOOD, [dep("pillow", "PYSEC-1"), dep("streamlit", "PYSEC-1")])
    assert len(problems) == 1 and "streamlit" in problems[0]


@pytest.mark.parametrize("line", [
    "PYSEC-1 | pillow | 2027-03-09 | not reachable: the dashboard opens no images at all",   # no 'review-by'
    "PYSEC-1 | pillow | review-by 2027-13-40 | not reachable: the dashboard opens no images at all",
    "PYSEC-1 | pillow | review-by 2027-03-09 | later",                                       # no real reason
    "PYSEC-1 | pillow",
])
def test_malformed_entries_fail(line):
    assert run(line + "\n", [dep("pillow", "PYSEC-1")])


def test_an_entry_expires_on_its_review_date():
    assert run(GOOD, [dep("pillow", "PYSEC-1")], today=date(2027, 3, 9)) == []
    assert any("due for review" in p for p in run(GOOD, [dep("pillow", "PYSEC-1")], today=date(2027, 3, 10)))


def test_an_entry_that_matches_nothing_is_stale():
    assert any("remove it" in p for p in run(GOOD, [dep("pillow")]))


def test_this_list_cannot_hide_a_backend_requirement():
    ignore = "PYSEC-9 | fastapi | review-by 2027-03-09 | pretend this is accepted, for no good reason\n"
    problems = run(ignore, [dep("fastapi", "PYSEC-9")])
    assert any("backend requires" in p for p in problems) and any("not accepted in backend" in p for p in problems)
    assert run("", [dep("fastapi", "PYSEC-9")], backend_ids={"PYSEC-9"}) == []        # the backend's own list still works


def test_the_real_list_parses_and_names_no_backend_package():
    root = TOOLS.parents[1]
    entries, errors = policy.parse_entries((root / "data" / ".pip-audit-ignore").read_text(encoding="utf-8"))
    assert errors == [] and entries
    owned = policy.requirement_names(*(p.read_text(encoding="utf-8") for p in
                                       (root / "backend" / "requirements.txt", root / "backend" / "requirements-dev.txt")))
    assert not {e.package for e in entries} & owned
