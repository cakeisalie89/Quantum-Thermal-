"""The PR #17 audit ledger: a disposition is bound to the content examined.

Each rule of ``tools/audit_ledger.py`` is held here against a ledger built
for the purpose:

- a changed file the ledger does not name;
- a disposition whose file has moved on;
- an unexplained NOT_REVIEWED;
- a finding the register does not hold;
- a generated file claimed without a generator;
- an audit artefact outside the audit's paths.

``derive`` must demote a stale disposition rather than keep it. Then the
committed ledger is checked against git itself. That half needs the merge
base fetched, and it skips without it, unless ``HARNESS_HISTORY_REQUIRED=1``
(the full-suite CI job) makes the skip a failure.
"""
from __future__ import annotations

import collections
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

import audit_ledger as A  # noqa: E402


def _fact(path, blob="b" * 40, change="ADDED"):
    return {"path": path, "change": change,
            "old_blob": blob if change == "DELETED" else None,
            "new_blob": None if change == "DELETED" else blob,
            "mode": "100644", "size": 3, "sha256": "0" * 64,
            "binary": False, "kind": A.kind_of(path)}


def _entry(path, status="REVIEWED_IN_FULL", blob="b" * 40, **kw):
    e = {**_fact(path, blob), "status": status,
         "reviewed_blob": blob if status in A.BOUND else None,
         "method": "read", "findings": [], "note": ""}
    e.update(kw)
    return e


@pytest.fixture
def register(tmp_path, monkeypatch):
    f = tmp_path / "findings.json"
    f.write_text(json.dumps({"findings": [{"id": "AUD-900"}]}))
    monkeypatch.setattr(A, "FINDINGS", f)
    return f


def _doc(*entries):
    return {"base": "x", "entries": list(entries)}


def test_a_clean_ledger_has_no_problem(register):
    doc = _doc(_entry("agent_substrate/events.py", findings=["AUD-900"]))
    assert A.problems(doc, [_fact("agent_substrate/events.py")]) == []


def test_a_changed_file_the_ledger_does_not_name_is_a_problem(register):
    got = A.problems(_doc(), [_fact("tools/x.py")])
    assert any("missing" in p for p in got)


def test_a_disposition_on_a_file_since_changed_is_stale(register):
    doc = _doc(_entry("tools/x.py", blob="a" * 40))
    got = A.problems(doc, [_fact("tools/x.py", blob="a" * 40)])
    assert got == []
    doc["entries"][0]["new_blob"] = "c" * 40
    got = A.problems(doc, [_fact("tools/x.py", blob="c" * 40)])
    assert any("STALE" in p for p in got)


def test_not_reviewed_says_why(register):
    doc = _doc(_entry("tools/x.py", status="NOT_REVIEWED", method=""))
    assert any("without a reason" in p
               for p in A.problems(doc, [_fact("tools/x.py")]))


def test_a_finding_the_register_lacks_is_a_problem(register):
    doc = _doc(_entry("tools/x.py", findings=["AUD-404"]))
    assert any("AUD-404" in p
               for p in A.problems(doc, [_fact("tools/x.py")]))


def test_generated_and_audit_statuses_are_held_to_their_paths(register):
    doc = _doc(_entry("tools/x.py", status="CHECKED_GENERATED"),
               _entry("tools/y.py", status="AUDIT_ARTIFACT"))
    got = A.problems(doc, [_fact("tools/x.py"), _fact("tools/y.py")])
    assert any("no generator" in p for p in got)
    assert any("outside the audit" in p for p in got)


def test_a_regenerated_file_cannot_take_a_status_bound_to_content(register):
    """It has no content facts here, so a bound status would compare
    nothing with nothing and pass."""
    e = {**_entry("final_manifest.json"), "new_blob": None,
         "reviewed_blob": None, "size": None, "sha256": None}
    fact = {**_fact("final_manifest.json"), "new_blob": None, "size": None,
            "sha256": None}
    assert any("cannot bind" in p for p in A.problems(_doc(e), [fact]))


def test_every_file_taken_as_regenerated_is_one_the_tree_tracks():
    """AUD-141. DERIVED named docs/neural/evidence/current_status.json,
    which no commit has held, where tools/neural.py status writes
    docs/neural/current_status.json: the status's JSON was taken for a file
    a disposition could bind, and the entry named nothing."""
    tracked = set(subprocess.run(
        ["git", "-C", str(ROOT), "ls-files"], capture_output=True,
        text=True, check=True).stdout.splitlines())
    assert sorted(set(A.DERIVED) - tracked) == []


def test_a_bound_status_says_how(register):
    doc = _doc(_entry("tools/x.py", method=""))
    assert any("says nothing of how" in p
               for p in A.problems(doc, [_fact("tools/x.py")]))


def test_derive_demotes_a_stale_disposition(tmp_path, monkeypatch):
    ledger = tmp_path / "ledger.json"
    monkeypatch.setattr(A, "LEDGER", ledger)
    monkeypatch.setattr(A, "_git", lambda *a: "HEAD\n")
    old = _entry("tools/x.py", blob="a" * 40, method="read it")
    ledger.write_text(json.dumps({"base": "x", "entries": [old]}))
    monkeypatch.setattr(A, "changes",
                        lambda base: [_fact("tools/x.py", blob="c" * 40)])
    doc = A.derive()
    (e,) = doc["entries"]
    assert e["status"] == "NOT_REVIEWED" and "STALE" in e["note"]
    monkeypatch.setattr(A, "changes",
                        lambda base: [_fact("tools/x.py", blob="a" * 40)])
    ledger.write_text(json.dumps({"base": "x", "entries": [old]}))
    (e,) = A.derive()["entries"]
    assert e["status"] == "REVIEWED_IN_FULL"


@pytest.fixture
def remarked(tmp_path, monkeypatch):
    """A ledger of one file, reviewed with a remark and changed since: called
    with the command line that reviews it again, what the ledger then says."""
    monkeypatch.setattr(A, "LEDGER", tmp_path / "ledger.json")
    monkeypatch.setattr(A, "_git", lambda *a: "HEAD\n")
    monkeypatch.setattr(A, "changes",
                        lambda base: [_fact("tools/x.py", blob="c" * 40)])
    monkeypatch.setattr(A, "_current_blob", lambda e: e["new_blob"])

    def reviewed(note, *more, derived=1):
        A.save({"base": "x", "entries": [
            _entry("tools/x.py", blob="a" * 40, note=note)]})
        for _ in range(derived):
            (e,) = A.derive()["entries"]
        assert e["status"] == "NOT_REVIEWED" and e["note"].endswith(note)
        assert A.main(["set", "--status", "REVIEWED_IN_FULL", "--method",
                       "the change read", *more, "tools/x.py"]) == 0
        (e,) = A.load()["entries"]
        assert (e["status"], e["method"]) == (
            "REVIEWED_IN_FULL", "the change read")
        return e["note"]
    return reviewed


def test_a_remark_stands_when_its_file_is_reviewed_again(remarked):
    """AUD-376. What a review had seen in a file and left was gone from the
    ledger as soon as the file changed: thirty-nine had gone so, and no
    reader of the ledger could tell."""
    assert remarked("P3: a name is read twice") == "P3: a name is read twice"
    # an entry that nobody reviews between two changes keeps it as well
    assert remarked("P3: a name is read twice", derived=3) == \
        "P3: a name is read twice"
    # one that had none is given none: not why it had to be read again
    assert remarked("") == ""


def test_a_remark_goes_when_somebody_says_what_became_of_it(remarked):
    said = "P3: a name is read twice"
    assert remarked(said, "--note", "") == ""
    assert remarked(said, "--note", "read once now") == "read once now"


def test_why_nobody_has_reviewed_a_file_is_no_remark_on_it(remarked):
    A.save({"base": "x", "entries": [_entry(
        "tools/x.py", "NOT_REVIEWED", note="not yet examined", method="")]})
    assert A.main(["set", "--status", "REVIEWED_IN_FULL", "--method",
                   "read whole", "tools/x.py"]) == 0
    assert A.load()["entries"][0]["note"] == ""


def test_crosscheck_finds_what_the_api_disagrees_with(register):
    doc = _doc(_entry("tools/x.py", blob="a" * 40))
    api = [{"filename": "tools/x.py", "status": "modified",
            "sha": "a" * 40},
           {"filename": "tools/z.py", "status": "added", "sha": "d" * 40}]
    got = A.crosscheck(doc, api)
    assert any("modified in the API" in p for p in got)
    assert any("tools/z.py" in p for p in got)


def test_the_committed_ledger_agrees_with_git():
    doc = A.load()
    r = subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e",
                        f"{doc['base']}^{{commit}}"], capture_output=True)
    if r.returncode != 0:
        if os.environ.get("HARNESS_HISTORY_REQUIRED") == "1":
            pytest.fail(f"merge base {doc['base']} is not in this "
                        "checkout, and HARNESS_HISTORY_REQUIRED=1")
        pytest.skip(f"merge base {doc['base']} not fetched (shallow)")
    assert A.problems(doc) == []


REPORT = ROOT / "docs" / "audit" / "AUDIT_REPORT.md"
_MODULE = re.compile(r"agent_substrate/[^/]+\.py")


def _report_coverage(text: str) -> dict:
    """What the report's coverage ledger says: the files and dispositions,
    and the changed agent_substrate modules read in full and in part."""
    sec = text.split("## 1. Coverage ledger", 1)[1].split("\n## ", 1)[0]
    files = re.search(r"The pull request changes (\d+) files", sec)
    mods = re.search(r"Of the (\d+) changed `agent_substrate` modules, "
                     r"(\d+) have been read", sec)

    def listed(kind):
        m = re.search(rf"^- {kind}: (.*)$", sec, re.M)
        return set(re.findall(r"`([^`]+)`", m.group(1))) if m else None

    return {"files": int(files.group(1)) if files else None,
            "table": {m.group(1): int(m.group(2)) for m in re.finditer(
                r"^\| ([A-Z_]+) \| (\d+) \|", sec, re.M)},
            "modules": (int(mods.group(1)), int(mods.group(2)))
            if mods else None,
            "in full": listed("in full"), "in part": listed("in part")}


def _ledger_coverage(doc: dict) -> dict:
    mods = [e for e in doc["entries"]
            if _MODULE.fullmatch(e["path"]) and e["change"] != "DELETED"]

    def read(status):
        return {Path(e["path"]).stem for e in mods if e["status"] == status}

    return {"files": len(doc["entries"]),
            # stated when it is none as well: a row left out says nothing
            "table": {"NOT_REVIEWED": 0, **collections.Counter(
                e["status"] for e in doc["entries"])},
            "modules": (len(mods), len(read("REVIEWED_IN_FULL"))
                        + len(read("REVIEWED_IN_PART"))),
            "in full": read("REVIEWED_IN_FULL"),
            "in part": read("REVIEWED_IN_PART")}


def test_the_report_states_the_coverage_the_ledger_holds():
    """D-2026-193. The report's coverage ledger is where a reader learns
    the audit's reach, and nothing held it to the ledger: it said 60 files
    read in full and 874 not reviewed while the ledger held 65 and 867, and
    left a module read in full off its list. It is held count by count and
    module by module."""
    assert _report_coverage(REPORT.read_text(encoding="utf-8")) == \
        _ledger_coverage(A.load())


def test_a_report_count_the_ledger_does_not_hold_is_found():
    """CONTROL for the test above: the comparison reads every part it
    holds, so one count or one module moved is a difference."""
    text = REPORT.read_text(encoding="utf-8")
    now = _report_coverage(text)
    n = now["table"]["NOT_REVIEWED"]
    moved = text.replace(f"| NOT_REVIEWED | {n} |",
                         f"| NOT_REVIEWED | {n + 1} |", 1)
    assert _report_coverage(moved)["table"] != now["table"]
    dropped = text.replace("`research`, ", "", 1)
    assert _report_coverage(dropped)["in full"] == now["in full"] - {
        "research"}


FINDINGS = ROOT / "docs" / "audit" / "findings.json"
_ROW = re.compile(r"^\| (AUD-\d{3}) \| (P\d) \| ([A-Z_]+) \| ([A-Z_]+) \|",
                  re.M)


def _report_register(text: str) -> dict:
    """What the report's findings register says: how many findings it
    holds, and each row's id, severity, establishment and resolution."""
    sec = text.split("## 2. Findings register", 1)[1].split("\n## ", 1)[0]
    count = re.search(r"The register holds (\d+) findings\.", sec)
    return {"count": int(count.group(1)) if count else None,
            "rows": [m.groups() for m in _ROW.finditer(sec)]}


def _findings_register() -> dict:
    found = json.loads(FINDINGS.read_text(encoding="utf-8"))["findings"]
    return {"count": len(found),
            "rows": sorted((f["id"], f["severity"], f["verification"],
                            f["resolution"]) for f in found)}


def test_the_report_states_the_register_the_findings_hold():
    """D-2026-201. The report's register opens by counting its findings,
    and nothing held the count to them: at 7b06655 it said one hundred and
    thirteen while it listed, and findings.json held, 115. It is held as a
    figure, with every row's severity, establishment and resolution."""
    assert _report_register(REPORT.read_text(encoding="utf-8")) == \
        _findings_register()


def test_a_register_count_or_row_the_findings_do_not_hold_is_found():
    """CONTROL for the test above: the comparison reads the count and every
    row, so a count moved, a row changed or a row dropped is a difference."""
    text = REPORT.read_text(encoding="utf-8")
    now = _report_register(text)
    n = now["count"]
    moved = text.replace(f"The register holds {n} findings.",
                         f"The register holds {n + 1} findings.", 1)
    assert _report_register(moved)["count"] == n + 1
    changed = text.replace("| AUD-001 | P3 |", "| AUD-001 | P2 |", 1)
    assert _report_register(changed)["rows"] != now["rows"]
    dropped = re.sub(r"^\| AUD-002 \|.*\n", "", text, count=1, flags=re.M)
    assert len(_report_register(dropped)["rows"]) == len(now["rows"]) - 1
