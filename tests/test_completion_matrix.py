"""The completion matrix must not drift into fiction.

A self-assessment nobody checks becomes optimistic one edit at a time. This
runs the validator, so every mechanically checkable claim in
``docs/completion_matrix.json`` is checked on every test run: paths exist,
mutation specs actually mutate the row's own implementation, production
callers really reference what they claim, and a row cannot be classified above
its evidence.
"""
from __future__ import annotations

import ast
import pathlib
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

sys.path.insert(0, str(ROOT / "tools"))
import completion_matrix as CM  # noqa: E402


def test_the_matrix_is_self_consistent():
    problems = CM.validate(CM.load())
    assert not problems, "completion matrix is invalid:\n  " + "\n  ".join(
        problems)


#: Rows retired with the hardware programme, each recorded with its reason.
RETIRED = {"R57", "R59", "R67"}


def test_every_requirement_row_is_present_or_recorded_as_retired():
    """R21-R72, no gaps. A missing row is a requirement quietly dropped;
    a retired one is recorded with the requirement it retires and why."""
    doc = CM.load()
    ids = {r["id"] for r in doc["rows"]}
    retired = {r["id"] for r in doc["retired_rows"]}
    expected = {f"R{n}" for n in range(21, 73)}
    assert retired == RETIRED, retired
    assert ids | retired == expected and not ids & retired, (
        f"missing {sorted(expected - ids - retired)}, "
        f"unexpected {sorted((ids | retired) - expected)}")


@pytest.mark.parametrize("key", ["rows", "retired_rows"])
def test_a_row_taken_out_is_noticed_by_the_tool(key, monkeypatch, capsys):
    """By the tool, and not by a test of today's matrix alone."""
    import copy
    doc = copy.deepcopy(CM.load())
    assert CM.lost_rows(doc) == []
    gone = doc[key].pop(1)["id"]
    assert CM.lost_rows(doc) == [f"{gone}: neither a row nor a retired one"]
    monkeypatch.setattr(CM, "load", lambda: doc)
    monkeypatch.setattr(sys, "argv", ["completion_matrix.py"])
    assert CM.main() != 0
    assert f"{gone}: neither a row nor a retired one" in capsys.readouterr().out
    doc[key].append({"id": "R73"})
    assert "R73: a row for no requirement this matrix has" in \
        CM.lost_rows(doc)


@pytest.mark.parametrize("field, there", [
    ("fuzzing", "escalation"), ("differential", "agent.claim")])
def test_a_row_that_says_none_of_what_there_is_is_noticed(
        field, there, monkeypatch, capsys):
    """The matrix is the account of what is done, and thirty-eight of its
    fields said none of what had been done since. This rule finds 29 of them;
    the rest name files of another package."""
    import copy
    doc = copy.deepcopy(CM.load())
    assert CM.silent_rows(doc) == []
    (row,) = [r for r in doc["rows"] if r["id"] == "R27"]
    row[field] = "none"
    said = f"R27: {field} says none, and there is {there!r} for a file it names"
    assert CM.silent_rows(doc) == [said]
    monkeypatch.setattr(CM, "load", lambda: doc)
    monkeypatch.setattr(sys, "argv", ["completion_matrix.py"])
    assert CM.main() != 0 and said in capsys.readouterr().out


@pytest.mark.parametrize("edit, needle", [
    (lambda d: d["retired_rows"][0].update(why="gone"), "no reason"),
    (lambda d: d["retired_rows"][0].update(last_present_at="HEAD"),
     "not a commit"),
    (lambda d: d["retired_rows"].append(dict(d["retired_rows"][0])),
     "listed twice"),
    (lambda d: d["retired_rows"].append({"id": "R21", "requirement": "x",
                                         "last_present_at": "134b4cc",
                                         "why": "a live row retired at "
                                                "the same time, said "
                                                "twice"}), "also a live row"),
])
def test_a_retirement_must_be_recorded_whole(edit, needle):
    import copy
    doc = copy.deepcopy(CM.load())
    edit(doc)
    problems = CM.retired_problems(doc)
    assert any(needle in p for p in problems), problems


def test_no_row_claims_completion_without_mutation_coverage():
    """Restated as its own test because it is the claim most worth pinning.

    'Complete' is the only classification that closes a row, so it is the one
    an optimistic edit would reach for first.
    """
    for row in CM.load()["rows"]:
        if row["classification"] == CM.COMPLETE:
            assert row["mutation_tests"], f"{row['id']}: complete, no mutations"
            assert not row["residual_gaps"], f"{row['id']}: complete with gaps"


def test_blocked_rows_name_what_would_unblock_them():
    """A blocker without an exit is an excuse."""
    for row in CM.load()["rows"]:
        if row["classification"] in CM.BLOCKED:
            b = row["blocker"]
            assert b and b.get("unblocked_by"), \
                f"{row['id']}: blocked with no stated route out"
            assert b.get("missing_input"), \
                f"{row['id']}: blocked without naming the missing input"


def test_the_matrix_does_not_claim_scientific_authority():
    doc = CM.load()
    blob = " ".join(str(v) for v in (doc["label"], doc["does_not_mean"],
                                     doc["rule"])).lower()
    assert "says nothing about scientific validity" in blob
    assert "software_completion_only" in blob and "model_only" in blob


#: Rows that must be COMPLETE for this file to pass, and the count that must
#: hold. Written down so that changing it is an edit somebody makes on
#: purpose, in the commit that changes it, rather than a number that drifts.
#:
#: 39 -> 38 on D-2026-35. R41 (Checkpointing) is now
#: DEEPLY_IMPLEMENTED_WITH_RESIDUAL_GAPS: `latest_usable` decided "describes
#: this log" from the log's SIZE, and the row said the same sentence the code
#: did. The defect is fixed; what moved the row is the gap the fix exposed
#: and did not close -- `CheckpointStore.audit()` answers a parse question
#: and is named like a health question, so a store holding checkpoints for a
#: log nobody has audits ok.
#:
#: 38 -> 37 on D-2026-37. R49 (performance regression guards) claimed "a
#: guard fails on shape, not on wall time, so a slow machine cannot fail
#: it". A hosted runner failed one at 4.74 against a 4.0 ceiling while the
#: property it guards was intact. That guard now counts re-hashed records;
#: the row moves because seven others still assert on a wall-clock ratio and
#: the argument for their robustness is a judgement, not a measurement.
#:
#: The direction of these edits is the point. The number is an output of the
#: rows, not a target to hold: a finding that shows a row is not complete
#: moves the row, and this line follows it down as readily as up.
#:
#: 37 -> 38 with the harness programme: R60's one software gap (hardware-
#: era vocabulary in active generic files) is closed and enforced, and the
#: rest of what it lacked -- training at scale, model research, distributed
#: hardware, an owner's admission policy -- is research_frontier, each item
#: naming the harness contract's outside item that puts it there.
#:
#: 38 -> 42 with R61, R66, R68 and R70 added complete. R62-R65, R67 and R69
#: are added DEEPLY_IMPLEMENTED: each needs a hosted execution its
#: acceptance names, and none is recorded yet.
#:
#: 42 -> 50 with the hosted evidence at 5ab44a7. R62-R65, R67 and R69 had
#: one gap each, a hosted execution not yet recorded; the runs at 5ab44a7
#: record it (fenicsx, fmi, the container, supply-chain, ro-crate,
#: rust-kernels, end-to-end), every job green. R41's gap was a hosted run
#: plus a production caller that gates on the audit; AuthorityStore.recover
#: is that caller, driven by the demonstration, and the runs cover it. R49's
#: last item was that no CI job published the guards' numbers;
#: performance-telemetry does, and the one guard timed by design is a
#: stated boundary.
#:
#: 50 -> 49 with the removal of the hardware programme: R57, R59 and R67
#: described only that programme and are recorded under retired_rows; R71
#: (the content audit and the applied inventory) and R72 (the generic
#: integrations) are added complete.
EXPECTED_COMPLETE = 49

#: And how many rows there ARE, which is a different number and was not
#: treated as one. The assertion below used to read
#: ``len(rows) == EXPECTED_COMPLETE``, which is true only while every row is
#: complete -- an equality that held by circumstance, written down as a rule.
#: It fired the moment a row moved, saying "one of the two numbers is wrong"
#: about two numbers that were both right.
#:
#: 39 -> 40 on D-2026-103 (NF-1T). R60 is the learned-model substrate, added
#: DEEPLY_IMPLEMENTED_WITH_RESIDUAL_GAPS: the ~1T configuration is counted
#: and meta-validated, never allocated or trained, and no admission policy
#: for learned models exists. EXPECTED_COMPLETE does not move.
#:
#: 40 -> 50 with the harness completion programme: R61-R70 are the
#: subsystems docs/harness_contract.json requires -- the generic layer and
#: its HDF5, FEniCSx, FMI, the container, release provenance, proposal
#: ingress, selective Rust, equivalence and ranking, the generic workflow,
#: the active type scope.
#:
#: 50 -> 49 with the removal of the hardware programme: three rows retired
#: with their reasons, two added.
EXPECTED_ROWS = 49


def test_the_matrix_is_not_completed_silently():
    """The last row closing is the easiest thing in the tree to do quietly.

    Every earlier version of this guard watched a NAMED open row and fired
    when it closed -- R21, then R55, then R59 -- so closing one always
    required editing this file. With nothing left open there is no row to
    name, and a guard with an empty parametrize list passes over nothing,
    which is the vacuous shape this repository has shipped once.

    So the guard changes shape rather than disappearing: the number of
    complete rows is written down here. Reclassifying a row, or adding a
    fortieth, fails until somebody edits this line.
    """
    rows = CM.load()["rows"]
    complete = [r for r in rows if r["classification"] == CM.COMPLETE]
    assert len(complete) == EXPECTED_COMPLETE, (
        f"{len(complete)} rows are complete and this test expects "
        f"{EXPECTED_COMPLETE}. If that is right, say so here in the same "
        "change; if it is not, the matrix moved without anybody deciding to")
    assert len(rows) == EXPECTED_ROWS, (
        f"{len(rows)} rows against an expected {EXPECTED_ROWS}; a row was "
        "added or removed, which is a decision that belongs in this file too")
    assert EXPECTED_COMPLETE <= EXPECTED_ROWS, (
        "more complete rows expected than rows exist")

    # AND COMPLETE MEANS WHAT IT SAYS. A row cannot reach it by having
    # nothing written in it.
    for row in complete:
        assert row["boundaries"], (
            f"{row['id']}: complete to a 'technically defensible limit' that "
            "states no limit")
        assert not row["residual_gaps"], f"{row['id']}: complete with gaps"
        assert row["mutation_tests"], f"{row['id']}: complete, no mutations"


@pytest.mark.parametrize("row_id", ["R21", "R55"])
def test_a_row_closed_from_the_watchlist_carries_what_closing_it_needed(
        row_id):
    """A row that graduated must still show its work, forever.

    Moving a row off the watchlist is a one-line edit. Requiring it to keep
    naming a production caller, mutation coverage and a stated boundary means
    that edit cannot be all that happened -- and that a later change quietly
    hollowing the row out fails here rather than nowhere.
    """
    row = next(r for r in CM.load()["rows"] if r["id"] == row_id)
    assert row["classification"] == CM.COMPLETE, (
        f"{row_id} left the watchlist and is not complete; put it back")
    assert row["production_caller"], f"{row_id}: complete with no caller"
    assert row["mutation_tests"], f"{row_id}: complete with no mutations"
    assert row["boundaries"], (
        f"{row_id}: complete to a 'technically defensible limit' that states "
        "no limit")
    assert not row["residual_gaps"]


# --- the validator's own guards, provoked ----------------------------------
#
# A validator that would pass a bad matrix is worse than none: it converts
# "nobody checked" into "checked and fine". Each guard below is given the
# exact shape it exists to refuse.

def _row(**over):
    """A minimal well-formed row, so each test provokes exactly one guard."""
    base = {f: "" for f in CM.REQUIRED}
    base.update({
        "id": "RX", "requirement": "a requirement",
        "classification": "DEEPLY_IMPLEMENTED_WITH_RESIDUAL_GAPS",
        "implementation": ["agent_substrate/scheduler.py"],
        "callers": [], "production_caller": "",
        "tests": ["tests/test_agent_scheduler.py"],
        "property_tests": [], "mutation_tests": [], "fuzzing": "none",
        "differential": "none", "hosted_ci": "n/a",
        # The evidence axis (D-2026-44). A well-formed row has to SAY what a
        # hosted runner has checked, and "nothing yet" is a legitimate thing
        # to say -- it is saying nothing that the schema now refuses.
        "hosted_evidence": {"runs": [], "commit": None,
                            "implementation_sha256": None},
        "residual_gaps": ["a real remaining gap, stated"],
        # A list, not the "" that `{f: "" for f in REQUIRED}` supplies.
        # The validator refuses a non-list, correctly, and this helper is
        # meant to produce a WELL-FORMED row so each test provokes exactly
        # one guard rather than that one.
        "boundaries": [], "blocker": None,
    })
    base.update(over)
    return base


def _problems(**over):
    return CM.validate({"rows": [_row(**over)]})


def test_the_package_says_what_the_matrix_does_of_its_subsystems():
    """AUD-304. The package said of seven of its subsystems that they are not
    on the governed path, and named this matrix as the authority for it; six
    of the seven have had a production caller here since they were wired in,
    and one that has none was not named. Its text is read, and it is not
    imported: nothing outside the package does that."""
    package = ast.parse((ROOT / "agent_substrate" / "__init__.py").read_text(
        encoding="utf-8"))
    said = re.search(r"have no production caller: (.*?)\. See",
                     " ".join(ast.get_docstring(package).split()))
    (names,) = [ast.literal_eval(n.value) for n in package.body
                if isinstance(n, ast.Assign) and n.targets[0].id == "__all__"]
    rows = CM.load()["rows"]
    off = []
    for name in names:
        own = [r["production_caller"] for r in rows
               if r["implementation"][0] == f"agent_substrate/{name}.py"]
        if own and not any(own):
            off.append(name)
    assert off and [f"``{n}``" for n in off] == said[1].split(", ")


def test_the_validator_refuses_a_gap_that_describes_a_built_subsystem():
    """THE staleness guard.

    Twelve rows were found at once still saying "the scheduler does not exist
    yet" long after it did. Documentation that has stopped being true is not
    a smaller problem than code that has stopped working -- it is the same
    problem, read by someone deciding what to trust.
    """
    problems = _problems(residual_gaps=["the scheduler does not exist yet"])
    assert any("stopped being true" in p for p in problems), problems


def test_the_staleness_guard_does_not_fire_on_an_honest_gap():
    """It must refuse stale prose, not any sentence containing a module name.

    A guard that flagged every mention of "scheduler" would be turned off
    within a week, and then it would be protecting nothing.
    """
    assert not _problems(residual_gaps=[
        "the scheduler enqueues one job per governed run, so dependency "
        "graphs are exercised only in tests"])


def test_the_validator_refuses_a_row_with_no_gaps_and_no_completion_claim():
    problems = _problems(residual_gaps=[])
    assert any("no residual gaps listed" in p for p in problems), problems


def test_the_validator_refuses_borrowed_mutation_coverage():
    """A row may not cite a spec that mutates somebody else's code."""
    problems = _problems(
        implementation=["agent_substrate/memory.py"],
        mutation_tests=["tools/mutations/agent_scheduler.json"])
    assert any("none of this row's implementation" in p for p in problems), \
        problems


def test_the_validator_refuses_a_production_caller_that_calls_nothing():
    problems = _problems(implementation=["agent_substrate/memory.py"],
                         production_caller="README.md")
    assert any("in a form that would import" in p for p in problems), (
        "a README that merely contains the word 'memory' passed as a"
        " production caller; a guard that cannot fail is not a guard")


def test_the_validator_refuses_a_path_that_does_not_exist():
    problems = _problems(implementation=["agent_substrate/does_not_exist.py"])
    assert any("does not exist" in p for p in problems), problems
    # AUD-327: a caller that is not there, and a suite that is not, which
    # was taken for a sentence
    assert any("callers path does not exist: tools/gone.py" in p
               for p in _problems(callers=["tools/gone.py"]))
    for field in ("property_tests", "fuzzing"):
        for said in ("tests/test_gone.py", "tests/test_gone.py: 40 targets"):
            assert any(f"{field} names tests/test_gone.py, which is no file"
                       in p for p in _problems(**{field: [said]})), said
    assert not any("no file" in p for p in _problems(
        fuzzing="its rules are the ones fuzzed in the store's target"))


def test_the_validator_refuses_property_test_claims_over_files_without_any():
    """A row claiming property testing must name a file that has some."""
    problems = _problems(property_tests=["tests/test_agent_evidence.py"])
    assert any("contains no property-based testing" in p
               for p in problems), problems


def test_a_mention_of_hypothesis_is_not_property_test_coverage(tmp_path):
    """USAGE, not a word.

    The check matched the bare string "hypothesis" anywhere in the file, so
    a docstring sentence -- "the rule Hypothesis found" -- satisfied a
    property-testing claim. It happened by accident: that sentence was
    written into a suite with no property tests in it, and the negative
    example in this file started passing for the wrong reason.

    A marker a comment can supply is not evidence of coverage.
    """
    mention = tmp_path / "test_mentions_only.py"
    mention.write_text('"""Found by Hypothesis, tested by hand."""\n'
                       "def test_x():\n    assert True\n")

    def said():
        # ROOT / an absolute path is that path: the validator reads this file
        return [p for p in _problems(property_tests=[str(mention)])
                if "contains no property-based testing" in p]
    assert said()
    mention.write_text("from hypothesis import given\n")
    assert not said(), "and the import is what it looks for"


def test_the_property_claim_guard_still_accepts_real_usage():
    """And the tightened marker set must not refuse a genuine suite."""
    assert not _problems(
        property_tests=["tests/test_agent_machine_properties.py"])


# --- the two ways a row has actually been tempted to overstate itself ------

def test_the_validator_refuses_a_test_as_the_production_caller():
    """The defect this project hit twice, in two different subsystems.

    check_egress_composition was correct, thoroughly tested and reachable
    only from its own test file. ExecutionResult.output_digests existed and
    nothing populated it. In both cases a test was the only caller -- and a
    test is the easiest thing in the tree to point a row at.
    """
    row = _row(production_caller="tests/test_completion_matrix.py",
               implementation=["tools/completion_matrix.py"])
    problems = CM.validate({"rows": [row]})
    assert any("is a test" in p for p in problems), problems


def test_a_real_production_caller_is_still_accepted():
    """The guard must name a real condition, not refuse every row."""
    row = _row(production_caller="tools/completion_matrix.py",
               implementation=["tools/completion_matrix.py"])
    assert not [p for p in CM.validate({"rows": [row]})
                if "is a test" in p]


def test_a_row_with_no_run_may_not_name_one_in_its_prose():
    """The defect the OLD rule was defeated by, kept as its replacement.

    The old rule was "hosted_ci must contain a run id, not a mood", and the
    regex that enforced it accepted

        pending: added after run 33939090740

    -- a sentence whose meaning is that NO hosted run covers this row,
    passing a check about citing runs because it names one while denying
    it. Fourteen rows were classified COMPLETE on that string (D-2026-44).

    So the prose is no longer where the claim lives. What remains checkable
    about prose is the contradiction: recording no run, and naming one.
    """
    row = _row(hosted_ci="pending: added after run 33939090740",
               hosted_evidence={"runs": [], "commit": None,
                                "implementation_sha256": None})
    problems = CM.validate({"rows": [row]})
    assert any("records NO run, and hosted_ci still names one" in p
               for p in problems), problems


def test_a_run_cited_without_a_commit_is_refused():
    """A run not tied to a commit cannot be checked against any code.

    This is the whole finding in one rule: 21 rows cited two runs, and the
    commit those runs were for was never written down anywhere in the row.
    """
    row = _row(hosted_evidence={"runs": ["34015444218"], "commit": None,
                                "implementation_sha256": None})
    assert any("no commit" in p for p in CM.validate({"rows": [row]})), \
        CM.validate({"rows": [row]})


def test_a_commit_cited_without_a_digest_is_refused():
    row = _row(hosted_evidence={"runs": ["34015444218"], "commit": "abc1234",
                                "implementation_sha256": None})
    assert any("nothing can be recomputed" in p
               for p in CM.validate({"rows": [row]}))


def test_a_well_formed_evidence_record_is_accepted():
    """The control: the guards above must name a condition, not refuse all."""
    row = _row(hosted_evidence={"runs": ["34015444218"], "commit": "abc1234",
                                "implementation_sha256": "a" * 64})
    assert not [p for p in CM.validate({"rows": [row]})
                if "hosted_evidence" in p or "run id" in p]


# --- the digest is what makes the evidence axis measurable ----------------

def test_absence_is_part_of_the_implementation_digest():
    """A file that did not exist then must not hash as though it did.

    Not hypothetical: 33 of the 39 rows name at least one implementation
    file that postdates the run they cited. R22 cited two runs as its
    evidence while naming five files that were not in the tree when those
    runs went green.
    """
    paths = ["a.py", "b.py"]
    both = CM.implementation_digest(
        paths, lambda p: b"x", lambda p: [])
    one = CM.implementation_digest(
        paths, lambda p: (b"x" if p == "a.py" else None), lambda p: [])
    assert both != one, (
        "a row whose implementation file was absent at the cited commit "
        "hashes the same as one where it was present")


def test_the_absent_marker_is_a_DELIMITER_and_not_only_a_flag():
    """The test above is weaker than its name, and the harness said so.

    C15 removes the ``ABSENT`` marker and writes nothing for a missing
    file. The test above still passes over that mutation: the PATH is
    hashed either way, so present-vs-absent still changes the digest, and
    the assertion never notices what was lost.

    What the marker actually provides is a DELIMITER. Without it, the
    digest input for a list of absent files is their names concatenated,
    and concatenation is ambiguous -- reproduced rather than argued:

        implementation ['ab']     and ['a', 'b']
        both absent, no marker -> fb8e20fc2e4c3f24...  (identical)
        both absent, marker    -> 42c13e28... / 4f2a96d0...  (distinct)

    Two different implementation lists hashing the same is a digest that
    cannot say which row's evidence it is. Kept as its own test because
    the first one reads as though it covers this and does not.
    """
    absent = lambda p: None                                    # noqa: E731
    nodirs = lambda p: []                                      # noqa: E731
    assert CM.implementation_digest(["ab"], absent, nodirs) != \
        CM.implementation_digest(["a", "b"], absent, nodirs), (
            "two different implementation lists hash identically, so the "
            "digest cannot identify the code a run covered")


def test_a_file_added_to_a_named_directory_changes_the_digest():
    """Rows name directories, and a spec ADDED to one is coverage the run
    did not have."""
    before = CM.implementation_digest(
        ["d"], lambda p: b"x", lambda p: ["d/one.json"])
    after = CM.implementation_digest(
        ["d"], lambda p: b"x", lambda p: ["d/one.json", "d/two.json"])
    assert before != after


def test_evidence_that_still_covers_the_code_is_reported_as_covering():
    """ANTI-VACUITY. Every row in the live matrix derives PREDATES or worse,
    so a derivation that always said PREDATES would look identical.
    """
    row = _row(implementation=["a.py"])
    read, listdir = (lambda p: b"unchanged"), (lambda p: [])
    row["hosted_evidence"] = {
        "runs": ["34015444218"], "commit": "abc1234",
        "implementation_sha256": CM.implementation_digest(
            ["a.py"], read, listdir)}
    assert CM.evidence_state(row, read, listdir) == CM.EV_COVERS
    # and one byte later it does not
    assert CM.evidence_state(row, lambda p: b"changed", listdir) == \
        CM.EV_PREDATES


def test_a_cited_run_with_no_recorded_commit_is_not_called_stale():
    """"I cannot tell" is not "I checked and it is old".

    Four rows cite real runs whose commit was never recorded. Reporting
    them as PREDATES would claim a measurement nobody made.
    """
    row = _row(hosted_evidence={"runs": ["34015444218"],
                                "commit": "UNRECORDED",
                                "implementation_sha256": None})
    assert CM.evidence_state(row, lambda p: b"x", lambda p: []) == \
        CM.EV_UNRESOLVABLE


# --- AUD-124: the recorded digest is the cited commit's --------------------

def _rd(p):
    q = ROOT / p
    return q.read_bytes() if q.is_file() else None


def _ls(p):
    q = ROOT / p
    return (sorted(x.relative_to(ROOT).as_posix() for x in q.rglob("*")
                   if x.is_file()) if q.is_dir() else [])


def _need_cited_commits(doc):
    import subprocess
    cited = sorted({r["hosted_evidence"]["commit"] for r in doc["rows"]
                    if (r.get("hosted_evidence") or {}).get("runs")})
    missing = [c for c in cited if subprocess.run(
        ["git", "cat-file", "-e", f"{c}^{{commit}}"], cwd=ROOT,
        capture_output=True).returncode != 0]
    if missing:
        pytest.skip(f"cited commit(s) {missing} are not in this clone; CI's "
                    "full-suite job checks out the whole history")


def test_every_recorded_digest_is_its_commits():
    """CONTROL for AUD-124: the evidence tool wrote every record from its
    commit's own tree, and each still reads as that commit's; at 961077d
    as here."""
    doc = CM.load()
    _need_cited_commits(doc)
    assert not [p for p in CM.validate(doc)
                if "is not its implementation's digest" in p]


def _one_commit_repo(root, files):
    """A repository of one commit holding ``files``: its full id."""
    import subprocess
    env = {"PATH": "/usr/bin:/bin", "HOME": str(root),
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    for rel, text in files.items():
        (root / rel).write_text(text)
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "r"]):
        subprocess.run(["git", *args], cwd=root, env=env, check=True,
                       capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, env=env,
                          check=True, capture_output=True,
                          text=True).stdout.strip()


def test_a_digest_re_pinned_to_the_working_tree_is_refused(tmp_path,
                                                           monkeypatch):
    """AUD-124. The verdict compares a row's recorded digest with the
    working tree, and nothing held the recorded digest to the commit it
    names. A row whose code changed after its run, given the working
    tree's digest beside the same commit and runs, read as covering it --
    re-pinned -- and at 961077d validate() said nothing.

    Built in a repository of its own, whose commit the validator is
    pointed at, so it runs in a checkout of one commit. Its first form
    used the shipped rows and skipped without their cited commits, and
    CI's mutation shards check out one commit: C19 and C20 survived there
    (7807fdc)."""
    commit = _one_commit_repo(tmp_path, {"impl.py": "RULE = 1\n"})
    (tmp_path / "impl.py").write_text("RULE = 2\n")

    def rd(q):
        f = tmp_path / q
        return f.read_bytes() if f.is_file() else None

    def ls(q):
        return []
    reader = getattr(CM, "commit_reader", None)
    if reader is not None:
        monkeypatch.setattr(CM, "commit_reader",
                            lambda c, root=None: reader(c, tmp_path))
    row = _row(implementation=["impl.py"], hosted_evidence={
        "runs": ["34015444218"], "commit": commit,
        "implementation_sha256": CM.implementation_digest(["impl.py"], rd,
                                                          ls)})
    assert CM.evidence_state(row, rd, ls) == CM.EV_COVERS
    found = [p for p in CM.validate({"rows": [row]})
             if "is not its implementation's digest" in p]
    assert found and found[0].startswith(row["id"] + ":"), found


def test_a_shipped_row_re_pinned_is_refused():
    """AUD-124, on the shipped rows: one whose evidence predates its code,
    given the working tree's digest, is refused. It needs the commits the
    rows cite, so it runs where the history is, as in CI's full-suite job,
    and skips in a checkout of one commit."""
    import copy
    doc = CM.load()
    _need_cited_commits(doc)
    row = next(r for r in doc["rows"]
               if CM.evidence_state(r, _rd, _ls) == CM.EV_PREDATES)
    forged = copy.deepcopy(row)
    forged["hosted_evidence"]["implementation_sha256"] = \
        CM.implementation_digest(forged["implementation"], _rd, _ls)
    assert CM.evidence_state(forged, _rd, _ls) == CM.EV_COVERS
    found = [p for p in CM.validate({"rows": [forged]})
             if "is not its implementation's digest" in p]
    assert found and found[0].startswith(row["id"] + ":"), found


def test_a_commit_this_clone_lacks_is_not_called_re_pinned():
    """CONTROL: a shallow checkout cannot say what a commit held, and a
    digest recorded for a commit it lacks is not refused there."""
    row = _row(hosted_evidence={"runs": ["34015444218"], "commit": "f" * 40,
                                "implementation_sha256": "a" * 64})
    assert not [p for p in CM.validate({"rows": [row]})
                if "is not its implementation's digest" in p]


def test_none_is_an_honest_hosted_answer():
    """A row with no hosted coverage should say so, not be forced to invent."""
    for value in ("none", "n/a", ""):
        assert _problems(hosted_ci=value) == []


# --- the boundary vocabulary must not become a completion loophole ---------
#
# A residual gap keeps a row out of COMPLETE. A boundary does not. So the
# cheapest way to finish this matrix without finishing the system is to move
# sentences from one field to the other, and the tests below are the ones
# that have to fail if anybody -- including a future session of mine -- does
# that. Each attempts the smuggle for real, one boundary category at a time.

_SMUGGLE_DETAIL = (
    "a detail long enough to satisfy the substantive-argument rule, so that "
    "the test provokes the guard it is aiming at rather than the length one")


def _boundary(reason, limit, detail=_SMUGGLE_DETAIL):
    return _problems(boundaries=[
        {"limit": limit, "reason": reason, "detail": detail}])


@pytest.mark.parametrize("reason", sorted(CM.BOUNDARY_REASONS))
def test_no_boundary_category_accepts_a_sentence_that_names_work(reason):
    """Unfinished work is refused under EVERY reason, not most of them.

    Parametrized over the vocabulary itself rather than over a hand-written
    list, so a reason added later without a negative test fails here on the
    day it is added.
    """
    problems = _boundary(
        reason,
        "the compensating write path is not implemented, so a failed "
        "external effect is reported and left in place")
    assert any("residual gap, not a limit" in p for p in problems), (
        reason, problems)


@pytest.mark.parametrize("reason", sorted(
    CM.BOUNDARY_REASONS - CM._TESTABILITY_REASONS))
def test_absent_testing_is_refused_under_a_reason_that_cannot_explain_it(
        reason):
    """"It is intended this way" explains a missing behaviour, not a missing test.

    The subtler smuggle, and the one that does not look like cheating while
    you are doing it: the behaviour really is architectural, so the reason
    reads as true, and the sentence attached to it is about a test somebody
    simply did not write.
    """
    problems = _boundary(
        reason,
        "the optimistic-concurrency path has no test across two processes, "
        "so a lost update between them would go unnoticed")
    assert any("does not explain why the test cannot be written" in p
               for p in problems), (reason, problems)


@pytest.mark.parametrize("reason", sorted(CM._TESTABILITY_REASONS))
def test_absent_testing_is_allowed_where_the_reason_explains_it(reason):
    """And it must not refuse the honest ones.

    A two-writer test on a network filesystem cannot be written on a host
    with one filesystem. A guard that refused that sentence too would push
    real limits into evasive phrasing, which is worse than not having it.
    """
    assert not _boundary(
        reason,
        "two writers on a network filesystem are not covered, because "
        "flock semantics there differ from the ones available here"), reason


@pytest.mark.parametrize("bad_detail", ["", "   ", "too short to argue"])
def test_a_boundary_with_no_argument_behind_it_is_refused(bad_detail):
    problems = _boundary(
        "architectural_by_design",
        "the substrate mediates rather than contains, so a subprocess that "
        "opens its own socket is not stopped",
        detail=bad_detail)
    assert any("why no engineering in this repository closes" in p
               for p in problems), problems


def test_a_missing_detail_key_is_refused():
    problems = _problems(boundaries=[{
        "limit": "the substrate mediates rather than contains, so a "
                 "subprocess that opens its own socket is not stopped",
        "reason": "architectural_by_design"}])
    assert any("why no engineering in this repository closes" in p
               for p in problems), problems


def test_a_detail_that_restates_the_limit_is_not_an_argument():
    limit = ("the substrate mediates rather than contains, so a subprocess "
             "that opens its own socket is not stopped by the egress guard")
    problems = _boundary("architectural_by_design", limit, detail=limit)
    assert any("restates" in p for p in problems), problems


@pytest.mark.parametrize("limit", [None, 7, ["a list"], ""])
def test_a_limit_that_is_not_a_sentence_is_a_finding_not_a_crash(limit):
    """D-2026-108: a boundary whose 'limit' was not a string reached the
    restatement check, which did ``detail in limit`` and raised TypeError --
    the validator crashed on exactly the malformed input it exists to
    report. Found by the active-scope type check, not by a test."""
    problems = _boundary("architectural_by_design", limit)
    assert any("'limit' must be a substantive sentence" in p
               for p in problems), problems
    assert not any("restates" in p for p in problems), problems


def test_a_reason_outside_the_vocabulary_is_refused():
    problems = _boundary(
        "out_of_scope",
        "the substrate mediates rather than contains, so a subprocess that "
        "opens its own socket is not stopped")
    assert any("is not one of" in p for p in problems), problems


def test_a_boundary_that_is_a_bare_sentence_is_refused():
    problems = _problems(boundaries=["we did not get to this one"])
    assert any("must be an object" in p for p in problems), problems


def test_an_honest_boundary_still_passes_every_guard():
    """The control. Each guard above must be refusing the smuggle and not
    the category, or the vocabulary becomes unusable and the next person
    writes residual gaps as prose in some other field."""
    assert not _boundary(
        "language_runtime",
        "zeroing a bytearray does not guarantee that no copy of the "
        "plaintext remains: str is immutable and the interpreter may have "
        "interned or copied it",
        detail="CPython exposes no primitive for erasing a value it has "
               "already copied, and no way to observe whether it did; what "
               "this repository can do -- bytearray storage, a load path "
               "that never builds a str, an explicit wipe -- it does")


# --- the guards that decide what COMPLETE means ---------------------------
#
# Added because tools/mutations/completion_matrix.json found them naked: the
# three checks that stand between "39 rows" and "39 finished rows" had no
# negative test at all, so deleting any of them changed nothing anybody
# would notice. That is the exact shape of defect this repository exists to
# refuse, occurring in the file that does the refusing.

def _complete(**over):
    over.setdefault("residual_gaps", [])
    over.setdefault("mutation_tests", ["tools/mutations/agent_scheduler.json"])
    over.setdefault("boundaries", [{
        "limit": "leases are checked against the log's position rather than "
                 "against a clock, so a host whose clock is wrong is refused "
                 "rather than trusted",
        "reason": "architectural_by_design",
        "detail": "a wall clock is a thing each host decides for itself, and "
                  "an authority that trusted one would be delegating its "
                  "verdict to whichever machine happened to run the job"}])
    return _problems(classification=CM.COMPLETE, **over)


def test_complete_may_not_be_claimed_while_gaps_are_still_listed():
    """The one arithmetic relation the whole matrix rests on.

    If COMPLETE can coexist with an open gap list, "39/39 complete, 0
    residual gaps" stops being a statement about the system and becomes a
    statement about how the rows were filled in.
    """
    problems = _complete(residual_gaps=["the compensation path is a stub"])
    assert any("claimed with residual" in p for p in problems), problems


def test_complete_may_not_be_claimed_without_mutation_coverage():
    problems = _complete(mutation_tests=[])
    assert any("no mutation coverage" in p for p in problems), problems


def test_complete_may_not_be_claimed_without_stating_a_limit():
    """The classification ends in "to current technically defensible LIMIT".

    A row that names no limit has not finished the sentence, and silence is
    the cheapest way to overstate a system: nobody reads an absent field.
    """
    problems = _complete(boundaries=[])
    assert any("no boundaries stated" in p for p in problems), problems


def test_an_otherwise_sound_complete_row_passes():
    """The control for the three above."""
    assert not _complete()


def test_the_testability_reasons_are_a_strict_subset_of_the_vocabulary():
    """Guarding the guard, because widening a set reads as tidying up.

    test_absent_testing_is_refused_under_a_reason_that_cannot_explain_it
    parametrizes over the COMPLEMENT of this set. Widen the set to the whole
    vocabulary and that test is parametrized zero times -- it passes by
    running nothing, which is the vacuous-success defect wearing a green
    tick. So the complement is asserted to be non-empty and to contain, by
    name, the reasons that explain an absent BEHAVIOUR and can never explain
    an absent TEST.
    """
    cannot_excuse = CM.BOUNDARY_REASONS - CM._TESTABILITY_REASONS
    assert cannot_excuse >= {
        "architectural_by_design",
        "language_runtime",
        "requires_external_identity_authority",
    }, cannot_excuse


def test_the_fuzz_staleness_guard_names_the_target_it_found():
    """The second staleness species, which had no test either.

    Three rows were once found saying "no fuzzing of X" while a target for X
    was already registered -- an understated row is drift too, and it keeps
    finished work out of COMPLETE while looking rigorous.
    """
    problems = _problems(residual_gaps=[
        "no fuzzing of the policy decision records"])
    assert any("registers target" in p for p in problems), problems


def test_the_fuzz_staleness_guard_leaves_an_honest_claim_alone():
    assert not _problems(residual_gaps=[
        "no fuzzing of the FEniCSx solver, which lives outside this "
        "package"])


# --- what the SHIPPED matrix says on the evidence axis ---------------------

#: Rows whose hosted evidence covers the implementation they describe, in the
#: matrix as committed. It is zero, and zero is the finding (D-2026-44): 21
#: rows cite two runs from a commit 99 behind head, 4 cite runs whose commit
#: was never recorded, and 14 have never had a hosted run at all.
#:
#: 0 -> 1 with the NF-1T report. R60 cites agent-substrate runs 37574169210
#: and 37574174428 at 0a0d43e, every job green, and its implementation digest
#: at that commit; the report commit changes none of R60's files, so the
#: validator derives COVERS_CURRENT_IMPLEMENTATION. The next change to any of
#: them turns it back into PREDATES, and this number has to follow.
#:
#: 1 -> 0 with the NF-1T closure. It changes R60's implementation (claims.py,
#: documents.py, tools/neural.py; status.py and pass_semantics_audit.py
#: added), so the runs at 0a0d43e cover an earlier implementation and the
#: validator derives PREDATES. The closure commit's own runs are recorded in
#: its report; they become R60's hosted evidence only in a commit that cites
#: them with that commit's implementation digest.
#:
#: 0 -> 1 with C5, the commit after the closure. R60 cites agent-substrate
#: runs 37823848084 and 37823855560 at b7807bb, every job green, and its
#: implementation digest at that commit; C5 changes none of R60's files, so
#: the validator derives COVERS_CURRENT_IMPLEMENTATION again.
#:
#: 1 -> 0 with the harness programme's first commit. Bringing the learned
#: substrate under the active type check changes R60's files (annotations
#: and narrowing; no computed value), so the runs at b7807bb cover an
#: earlier implementation and R60 derives PREDATES until a later commit
#: cites runs at this one.
#:
#: 0 -> 50 with the commit after d59c3c6. Every row cites the
#: agent-substrate workflow's runs at 5ab44a7 (push and pull_request, every job
#: green, all 95 mutation specs); the integration rows also cite the
#: harness-integrations, supply-chain, container-verify and stack-verify
#: runs at that commit. d59c3c6 and this commit change no row's
#: implementation files, so the digests at 5ab44a7 are the digests now.
#:
#: 50 -> 47 with the commit that makes the demonstration report its scope.
#: tools/harness_demo.py is in R51's, R58's and R69's implementation, so the
#: runs at 5ab44a7 cover an earlier demonstration and those three rows
#: derive PREDATES until a later commit cites runs at this one.
#:
#: 47 -> 43 with the hostile review's repairs (D-2026-126 to D-2026-129),
#: in the same commit as them: tools/independent_verify.py is in R38's
#: implementation, tools/fuzz_substrate.py in R50's, scientific/
#: fmi_boundary.py in R63's and tools/supply_chain.py in R65's, so those
#: four derive PREDATES beside R51, R58 and R69 until a later commit cites
#: runs at this one.
#:
#: 43 -> 50 with the commit after 0788d17. Every row cites the hosted runs at
#: efaf08a -- the agent-substrate workflow's push and pull_request on every row, and
#: harness-integrations, stack-verify, container-verify and supply-chain on
#: the rows whose evidence they are -- every job green. Neither 0788d17
#: (tests and the ledger) nor the commit that attaches them changes a path
#: any row's implementation digest covers, so the digests at efaf08a are
#: the digests now.
#:
#: 50 -> 3 with the namespace rename (to agent_substrate): every
#: implementation path a row names moved or had its imports rewritten, so
#: 47 rows derive PREDATES until a later commit cites runs on the new tree.
#:
#: 3 -> 0 with the removal of the hardware programme: the commit that
#: removes it changes every remaining row's implementation or the rows'
#: hosted-evidence prose is restated, and the two new rows have never run,
#: so nothing covers until a later commit cites runs on this tree.
#:
#: 0 -> 49 with hosted evidence at 0756314 attached to every row, in the
#: commit that attaches it: the agent-substrate workflow's push and
#: pull_request on every row, and harness-integrations, stack-verify,
#: container-verify and supply-chain on the rows whose evidence they are --
#: 42 check runs, every one green. That commit changes no path any row's
#: implementation digest covers (the matrix, this test, the ledger and
#: derived documents only), so the digests at 0756314 are the digests now.
#:
#: 49 -> 40 with D-2026-147, in the same commit as it: the agent directory
#: and the memory store now decide under the writer lock, so R27, R28, R36,
#: R37 and R48 (agents.py or memory.py in their implementation) and R51 and
#: R58 (a new mutation specification and the shard matrix) derive PREDATES
#: beside R70 and R71 until a later commit cites runs at this one.
#:
#: 40 -> 39 with D-2026-143/144/145, in the same commit as them: R65's
#: verifier moved into tools/offline_verify.py, so its hosted evidence
#: predates its implementation until a later commit cites runs at this one.
#:
#: 39 -> 21 with D-2026-148, in the same commit as it: promotions are bound
#: to a policy in force, which changes the authority store, the policy
#: store, the second reader and the governed path -- the implementation of
#: eighteen more rows, whose hosted evidence predates them until a later
#: commit cites runs at this one.
#:
#: 21 -> 19 with D-2026-149, in the same commit as it: tools now run in
#: their own namespaces where the host allows, which changes
#: agent_substrate/execution.py and the workflow that measures it -- two
#: more rows whose hosted evidence predates them.
#:
#: 19 -> 18 with D-2026-150, in the same commit as it: the end-to-end
#: demonstration now builds and verifies a release candidate and refuses
#: hostile inputs, so its row's hosted evidence predates it.
#:
#: 18 -> 49 with hosted evidence at 40440ce attached to every row, in the
#: commit that attaches it. The agent-substrate workflow's push and
#: pull_request runs are on every row, and harness-integrations,
#: stack-verify, container-verify and supply-chain on the rows whose
#: evidence they are: 44 check runs, every one green. D-2026-151 to
#: D-2026-154 lie between 18 and this commit and moved no count. The
#: attaching commit changes no path that any row's implementation digest
#: covers, so the digests at 40440ce are the digests now.
#:
#: 49 -> 45 with D-2026-155, in the same commit as it: deployment evidence
#: adds a mutation specification and a workflow step, so R51 and R58 (the
#: specifications and the shard matrix), R70 and R71 have hosted evidence
#: that predates their implementation until a later commit cites runs at
#: this one.
#:
#: 45 -> 19 with D-2026-156, in the same commit as it: every authority
#: writer now decides under the writer lock against the history it appends
#: onto, and no projection resumes past a record it refused. That changes
#: the event log, the capability ledger, the egress and secret authorities,
#: the agent directory, memory, policy, scheduler, store, idempotency and
#: proposal folds, the governed task runner, the read path and the second
#: reader -- the implementation of 26 more rows (R22-R33, R36-R40, R42,
#: R46-R49, R52-R55, R66). Their hosted evidence predates them until a
#: later commit cites runs at this one.
#:
#: 19 -> 17 with D-2026-157, in the same commit as it: the executor and its
#: namespace init now confine a tool's filesystem, which is the
#: implementation of R21 and R23. Their hosted evidence predates them until
#: a later commit cites runs at this one.
#:
#: 17 -> 49 in the evidence commit after 1586322: every one of the 44 hosted
#: check runs at 1586322 succeeded, and the 32 rows above cite the runs of
#: the workflows they cited before, now at the commit whose implementation
#: they cover. No implementation file changes in that commit.
#:
#: 49 -> 47 with Tranche H Gate A (D-2026-161): its audit and validator are
#: new tracked files, which move the derived inventories that R70 (the
#: typed-file count) and R71 (the content audit) name as implementation.
#: Their hosted evidence predates them until a later commit cites runs at
#: the Gate A commit.
#:
#: 47 -> 49 in the evidence commit after 7b6cfba: all 44 hosted check runs
#: at 7b6cfba succeeded, and R70 and R71 cite the runs of the workflows
#: they cited before, now at the commit whose inventories they cover.
#: 49 -> 45 in the commit that repaired the memory confidence test and
#: added the evidence vocabulary (D-2026-162): a new module and a new
#: mutation specification move the typing scope (R51), the mutation
#: workflow (R58) and the derived inventories (R70, R71), so those rows'
#: hosted evidence predates them until the evidence commit after it.
#: 45 -> 37 in the Gate B commit (D-2026-163): the inference gateway
#: changes the proposal ingress, the second reader, the policy store, the
#: workflow and the inventories, so R29, R30, R38, R42, R47, R48, R53 and
#: R66 join R51, R58, R70 and R71 in predating their implementation until
#: the evidence commit after hosted CI.
#: 37 -> 36 in the Gate C commit (D-2026-164): the authenticated-history
#: coverage table (principals.py) gains the gateway and the research
#: ledger, so R27 predates its implementation too.
#: 36 -> 32 in the D-2026-168 repair: an expiry is judged at the time the
#: history reached, in the event log, the policy and authority stores and
#: the second reader, so R39, R40, R46 and R49 predate their
#: implementation until the evidence commit after hosted CI.
#: 32 -> 30 in the causal assurance graph commit (D-2026-171): the
#: governed path now carries a withdrawal to memory, so R43 and R61 predate
#: their implementation until the evidence commit after hosted CI.
#: 30 -> 28 in the isolation contract commit (D-2026-176): run_bounded's
#: docstring no longer says nothing in it denies network access, so R21
#: and R23, which cite agent_substrate/execution.py, predate it until the
#: evidence commit after hosted CI. The change is to a docstring only; the
#: evidence axis is by content, and says so.
#: 28 -> 23 in the concurrency repairs (D-2026-184, D-2026-185): the
#: governed path holds a tool's scope over the verifier's re-execution, so
#: R24, R26, R28, R54 and R55, which cite agent_substrate/governed_tasks.py,
#: predate it until the evidence commit after hosted CI.
#: 23 -> 49 in the evidence commit at 927b69c: every hosted run there (8
#: workflow runs, 44 jobs) succeeded, and the 26 rows whose evidence
#: predated their implementation now cite runs of the code they describe.
#: 49 -> 47 in the PR #17 audit's first commit: the audit's ledger tool
#: joins the typing scope (docs/typing_scope.json, cited by R70), and the
#: content audit gains an allowance for the audit's own records, which
#: name deleted files by their baseline paths (tools/repo_content_audit.py
#: and its report, cited by R71). Both predate their hosted evidence until
#: the evidence commit after hosted CI.
#: 47 -> 23 in the audit's event-log repair (AUD-002, AUD-003, AUD-005): a
#: record is its canonical bytes and its newline in every reader, a verified
#: read returns the anchor it verified, and the projections and
#: checkpoint.create() take that anchor rather than reading the log again.
#: That changes agent_substrate/events.py, checkpoint.py, store.py,
#: scheduler.py and the other projections, and four mutation specs, so R22,
#: R24-R30, R32, R33, R36, R37, R39-R41, R46-R49, R51, R52, R54, R55 and
#: R66 predate their implementation until the evidence commit after hosted
#: CI.
#: 23 -> 20 in the audit's second repair (AUD-006, AUD-007): the second
#: reader refuses a dependency record that names no dependency, so R38, R42
#: and R53, which cite agent_substrate/reconstruct.py, predate it until the
#: evidence commit after hosted CI.
#: 20 -> 19 in the audit's fifth cluster (AUD-014, AUD-015): six new
#: mutations moved specs between CI shards, and the shard matrix in
#: .github/workflows/agent-substrate.yml was regenerated with
#: tools/mutation_shards.py --emit, so R58, which cites that workflow,
#: predates it until the evidence commit after hosted CI.
#: 19 -> 17 in the continuation's Stage 3 commit (AUD-024): the catalog
#: admits the RC network's RK4 check (scientific/catalog.py, cited by
#: R61), and the network's model computes its eigen-quantities without
#: cancellation and states the resolution it achieves
#: (scientific/models/thermal_rc2.py, cited by R63), so both predate
#: their implementation until the evidence commit after hosted CI.
#: 17 -> 15 in the continuation's Stage 5 commit: a process record
#: names its machine, and a boot id other than ours reads as GONE only
#: for this machine (AUD-030, agent_substrate/hostid.py, cited by
#: R23); and a document a caller names is indexed only if the
#: allowlist names it (AUD-031, agent_substrate/rag_index.py, cited by
#: R35). Both predate their implementation until the evidence commit
#: after hosted CI.
#: 15 -> 12 in the Stage 5 second pass: the audit reads a create record
#: as the store does (AUD-033, agent_substrate/audit.py, cited by R44
#: and R45), and the FEniCSx check refuses an answer it cannot compare
#: (AUD-032, scientific/checks/fenicsx_slab.py, cited by R62). All three
#: predate their implementation until the evidence commit after hosted
#: CI.
#: 12 -> 11 when the container job's timeout went from 60 to 90 minutes:
#: the in-container verification needed about 65 minutes on the runners
#: 549e9a4 and 3ddce54 drew, and 60 cut both off at 91%.
#: .github/workflows/container-verify.yml is cited by R64, which predates
#: it until the evidence commit after hosted CI.
#: 11 -> 10 when an observation came to claim no more than its check
#: verified (AUD-025): reuse re-derives a decision under the policy that
#: admitted it (agent_substrate/governed_model.py, cited by R43), which
#: predates it until the evidence commit after hosted CI.
#: 10 -> 9 in the Stage 5 third pass: an evidence sidecar's first-seen
#: time that no float holds is ignored, as a malformed field is, instead
#: of raising OverflowError (AUD-039, agent_substrate/evidence.py, cited by
#: R31), which predates it until the evidence commit after hosted CI.
#: 9 -> 8 when the confinement came to grant the loader's query wherever
#: the interpreter lives (D-2026-194, agent_substrate/execution.py, cited
#: by R21), which predates it until the evidence commit after hosted CI.
#: 8 -> 7 when the fuzzer was seeded with nesting at the log's three file
#: boundaries (AUD-050, tools/fuzz_substrate.py, cited by R50), which
#: predates it until the evidence commit after hosted CI.
#: 7 -> 6 when the learned-model ledger came to refuse a document that is
#: not a JSON object (AUD-055, agent_substrate/learned_lifecycle.py, cited
#: by R60), which predates it until the evidence commit after hosted CI.
#: 6 -> 5 when the crate's validator came to check every size the crate
#: states, to keep the checksum exemption to the manifest pair and the
#: data entities to the tree, and to refuse a crate it cannot read in
#: its own words (AUD-076 to AUD-078, ro_crate_tools.py, cited by R65),
#: which predates it until the evidence commit after hosted CI.
#: 5 -> 4 when the context builder came to refuse text with no UTF-8 bytes
#: and a source that is not a name, and its reader a manifest in a form
#: its builder never writes (AUD-084 and AUD-085, agent_substrate/context.py,
#: cited by R34), which predates it until the evidence commit after hosted
#: CI.
#: 4 -> 3 when the VTK and USD exporters came to refuse a unit the
#: dimensions layer does not read, and the OpenMDAO exploration a
#: response the model does not report before it runs (AUD-156 and
#: AUD-157, scientific/integrations/vtk_export.py, usd_export.py and
#: openmdao_doe.py, cited by R72), which predates them until the
#: evidence commit after hosted CI.
#: 3 -> 2 when the demonstration's crate came to use a context that
#: defines the digest term it keys each file by, and to be checked as
#: written (AUD-164, tools/harness_demo.py, cited by R69), which
#: predates it until the evidence commit after hosted CI.
#: 2 -> 1 when two equivalence contracts came to say that the models
#: they are for left this repository (AUD-214,
#: docs/equivalence_contracts.json, cited by R68), which predates it
#: until the evidence commit after hosted CI.
EXPECTED_EVIDENCE_COVERS = 1


def test_the_shipped_matrix_reports_its_evidence_axis_honestly():
    """The number that has to be read next to "37/39 complete".

    "37/39 complete" is a statement about what is BUILT, and it was the only
    number this matrix printed. A reader takes it for a statement about what
    has been CHECKED. Those are different axes and the gap between them is
    total: every row is complete on the first and none is covered on the
    second.

    Pinned here so that improving it is a deliberate act somebody has to
    come and change this constant for, rather than something that drifts in
    either direction unnoticed -- which is exactly how 21 rows came to cite
    runs 33905260267 and 33909571694 long after the code moved away from
    them.
    """
    rows = CM.load()["rows"]

    def _rd(p):
        q = pathlib.Path(p)
        return q.read_bytes() if q.is_file() else None

    def _ls(p):
        q = pathlib.Path(p)
        return (sorted(str(x) for x in q.rglob("*") if x.is_file())
                if q.is_dir() else [])

    states = [CM.evidence_state(r, _rd, _ls) for r in rows]
    covers = [s for s in states if s == CM.EV_COVERS]
    assert len(covers) == EXPECTED_EVIDENCE_COVERS, (
        f"{len(covers)} rows now have hosted evidence covering their "
        f"implementation, not {EXPECTED_EVIDENCE_COVERS}. If a hosted run "
        "has genuinely caught up with the code, say so here in the same "
        "commit that records it")
    assert len(states) == len(rows), "every row must derive a state"
    # And the derivation must be reaching every row, not defaulting.
    assert set(states) <= {CM.EV_COVERS, CM.EV_PREDATES,
                           CM.EV_UNRESOLVABLE, CM.EV_NEVER_RUN}


# --- counts the matrix asserts about artifacts it can be checked against ---

def test_the_spec_count_the_matrix_claims_is_the_count_that_runs():
    """R51 said "34 committed specs run in CI" while 39 ran (D-2026-47).

    Nothing was missing -- all 39 specs exist and all 39 are invoked. The
    number simply stopped tracking its subject as specs were added, in the
    row whose whole job is to say how much mutation coverage there is.

    A count in prose is a claim with no owner. This gives it one.

    WORTH RECORDING ABOUT THE MEASUREMENT ITSELF: the first attempt to check
    this used `tools/mutations/[a-z_]*\\.json` and reported that
    governed_tasks_authority.json was never invoked -- because the character class
    has no digits and could not match its name. A scan that silently drops
    part of its subject reads exactly like a finding about that part. The
    pattern below takes digits, and the two-way comparison means a spec that
    is invoked but absent is caught as well as one present but never run.
    """
    root = pathlib.Path(__file__).resolve().parent.parent
    on_disk = {p.name for p in (root / "tools" / "mutations").glob("*.json")}
    invoked = set()
    for wf in (root / ".github" / "workflows").glob("*.yml"):
        invoked |= {m.split("/")[-1] for m in re.findall(
            r"tools/mutations/[A-Za-z0-9_]+\.json",
            wf.read_text(encoding="utf-8"))}

    assert on_disk == invoked, (
        f"specs on disk but never invoked: {sorted(on_disk - invoked)}; "
        f"invoked but absent: {sorted(invoked - on_disk)}")

    row = next(r for r in CM.load()["rows"] if r["id"] == "R51")
    claimed = re.search(r"(\d+) committed specs run in CI", row["evidence"])
    assert claimed, (
        "R51 no longer states how many specs run in CI; that sentence is "
        "the coverage claim this row exists to make")
    assert int(claimed.group(1)) == len(on_disk), (
        f"R51 claims {claimed.group(1)} committed specs run in CI; "
        f"{len(on_disk)} do. Update the row in the commit that adds or "
        "removes a spec, so the change is reviewed rather than absorbed")


# --- the research frontier -------------------------------------------------

_FRONTIER = ("the development model's epistemic uncertainty is not assessed: "
             "one trained model gives no spread over models")


def test_a_frontier_item_naming_a_contract_outside_item_passes():
    assert not _problems(research_frontier=[
        {"item": _FRONTIER, "outside": "development-model-science"}])


@pytest.mark.parametrize("entry, why", [
    ({"item": _FRONTIER, "outside": "something-convenient"},
     "not an item of the harness contract"),
    ({"item": _FRONTIER}, "not an item of the harness contract"),
    ({"item": "short", "outside": "development-model-science"},
     "says, in a sentence"),
    ("a bare sentence about research", "says, in a sentence"),
    ({"item": _FRONTIER + "; a fuzz target is not yet written",
      "outside": "development-model-science"}, "describes work"),
])
def test_the_frontier_cannot_park_software_work(entry, why):
    problems = _problems(research_frontier=[entry])
    assert any(why in p for p in problems), problems


def test_the_frontier_must_be_a_list():
    assert any("must be a list" in p
               for p in _problems(research_frontier="everything"))


def test_the_outside_items_are_read_from_the_contract():
    items = CM._outside_items()
    assert items["flagship-allocation-and-training"] == "PAID_COMPUTE"
    assert items["learned-model-admission"] == "OWNER_DECISION"
