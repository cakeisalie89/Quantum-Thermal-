"""The Tranche H Gate A capability matrix is held to the tree.

``docs/tranche_h/capability_matrix.json`` says, row by row, what exists, how
it is evidenced and what is missing. A row is a claim, and these tests
refuse each way one goes stale or vacuous:

* a state outside the vocabulary;
* a cited module, test or mutation specification that does not exist;
* an IMPLEMENTED row with no code or no test;
* an ABSENT row that cites code (then it is not absent);
* an owner decision that is not defined;
* an EXTERNALLY_BLOCKED row that names no one who could unblock it;
* a reproduced gap the audit does not show;
* a summary table that no longer counts what the matrix says;
* a ``progress`` record -- what a later gate changed, beside the Gate A
  state it does not overwrite -- held to the same rules as the state;
* a row of a gate the directive's report lists as completed, which Gate A
  did not find IMPLEMENTED, with no record of what the gate left it as
  (AUD-198).
"""
from __future__ import annotations

import collections
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MATRIX = ROOT / "docs" / "tranche_h" / "capability_matrix.json"
AUDIT = ROOT / "docs" / "tranche_h" / "GATE_A_AUDIT.md"
REPORT = ROOT / "docs" / "tranche_h" / "FINAL_REPORT.md"


def _doc() -> dict:
    return json.loads(MATRIX.read_text(encoding="utf-8"))


def test_every_row_has_a_known_state_and_a_unique_id():
    doc = _doc()
    ids = [r["id"] for r in doc["rows"]]
    assert len(ids) == len(set(ids)), "a row id is used twice"
    for r in doc["rows"]:
        assert r["state"] in doc["states"], (r["id"], r["state"])
        for key in ("section", "component", "responsibility"):
            assert r[key], f"{r['id']}: {key} is empty"


def test_every_cited_path_exists():
    for r in _doc()["rows"]:
        cited = (r["modules"] + r["evidence"]["tests"]
                 + r["evidence"]["mutation_specs"])
        missing = [p for p in cited if not (ROOT / p).exists()]
        assert not missing, f"{r['id']} cites {missing}"


def test_an_implemented_row_names_its_code_and_its_tests():
    for r in _doc()["rows"]:
        if r["state"] == "IMPLEMENTED":
            assert r["modules"], f"{r['id']} is IMPLEMENTED and names no code"
            assert r["evidence"]["tests"], (
                f"{r['id']} is IMPLEMENTED and names no test")


def test_an_absent_row_cites_no_code():
    for r in _doc()["rows"]:
        if r["state"] == "ABSENT":
            assert not r["modules"], (
                f"{r['id']} is ABSENT and cites {r['modules']}: either the "
                "code exists and the row is PARTIAL, or it does not")


def test_every_owner_decision_is_defined():
    doc = _doc()
    for r in doc["rows"]:
        od = r["owner_decision"]
        assert od is None or od in doc["owner_decisions"], (r["id"], od)


def test_a_blocked_row_names_who_can_unblock_it():
    for r in _doc()["rows"]:
        if r["state"] == "EXTERNALLY_BLOCKED":
            assert r["owner_decision"] or any(
                re.search(r"\bO-\d", m) for m in r["missing_integration"]), (
                f"{r['id']} is blocked and names no owner decision or action")


def test_every_reproduced_gap_is_shown_in_the_audit():
    audit = AUDIT.read_text(encoding="utf-8")
    for r in _doc()["rows"]:
        for gap in re.findall(r"R\d+", r["reproduced_gap"] or ""):
            assert re.search(rf"^\| {gap} \|", audit, re.MULTILINE), (
                f"{r['id']} cites {gap}, which the audit does not show")


def test_the_audit_counts_what_the_matrix_says():
    counts = collections.Counter(r["state"] for r in _doc()["rows"])
    audit = AUDIT.read_text(encoding="utf-8")
    for state, n in counts.items():
        assert re.search(rf"^\| {state} \| {n} \|", audit, re.MULTILINE), (
            f"the audit does not say {n} rows are {state}")
    assert f"{sum(counts.values())} rows" in audit


def test_progress_is_held_to_the_same_rules_as_the_audit():
    """A row a later gate moved keeps its Gate A ``state`` (the audit counts
    it) and records the move in ``progress``, with the code, tests and
    mutation specifications that justify it."""
    doc = _doc()
    for r in doc["rows"]:
        pr = r.get("progress")
        if pr is None:
            continue
        assert pr["state"] in doc["states"], (r["id"], pr["state"])
        od = pr.get("owner_decision")
        assert od is None or od in doc["owner_decisions"], (r["id"], od)
        if pr["state"] == "ABSENT":
            assert not pr["modules"], (
                f"{r['id']} is ABSENT in progress and cites {pr['modules']}")
        if pr["state"] == "EXTERNALLY_BLOCKED":
            assert od or re.search(r"\bO-\d", pr["note"]), (
                f"{r['id']} is blocked in progress and names no owner "
                "decision or action")
        cited = pr["modules"] + pr["tests"] + pr["mutation_specs"]
        missing = [p for p in cited if not (ROOT / p).exists()]
        assert not missing, f"{r['id']} progress cites {missing}"
        if pr["state"] == "IMPLEMENTED":
            assert pr["modules"] and pr["tests"] and pr["mutation_specs"], (
                f"{r['id']} is IMPLEMENTED in progress and names no code, "
                "test or mutation specification")
        assert len(pr.get("note", "")) >= 40, f"{r['id']}: progress says why"


def _completed_gates() -> set:
    """The gates the directive's report lists among the capabilities it
    completed."""
    return set(re.findall(r"^\| Gate ([A-H]): ",
                          REPORT.read_text(encoding="utf-8"), re.MULTILINE))


def test_every_row_of_a_completed_gate_records_what_the_gate_left():
    """A gate that ran leaves a progress record on each of its rows that
    Gate A did not find IMPLEMENTED: what it built, or that the row stays
    as it was, and why (AUD-198)."""
    gates = _completed_gates()
    assert {"B", "C", "D", "E", "F", "G"} <= gates, gates
    missing = [r["id"] for r in _doc()["rows"]
               if r["gate"] in gates and r["state"] != "IMPLEMENTED"
               and r.get("progress") is None]
    assert not missing, (
        f"rows of a completed gate with no record of what it left: "
        f"{missing}")
