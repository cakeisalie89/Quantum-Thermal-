"""Two implementations, one log: do they agree?

WHY THIS IS A SEPARATE KIND OF EVIDENCE

A test asserts that one implementation does what its author expected. A
differential test asserts that two implementations, written separately and
sharing no reducer, reach the same verdict from the same bytes. The second
kind survives a shared misunderstanding that the first does not: an author who
misread the spec writes the test to match the code.

It also has a specific job here. The task projection is the one on the
PRODUCTION path, and it turned out to re-authorize forged records against a
starting state the record itself declared -- a hole that every one of its own
tests passed straight over. A second reader is the defence against that class,
not because it is more careful, but because two readers that disagree say so
while a single reader with a hole says nothing.

WHAT A DIVERGENCE MEANS, AND WHAT IT DOES NOT

An empty diff is evidence, not proof: both could share a mistake the log
cannot reveal. A non-empty diff is a finding one of the two has to answer for,
and it names which field disagrees rather than reporting "they differ".
"""
from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate.events import EventLog, VerifyReport  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.governed_tasks import (  # noqa: E402
    ACT_TASK_TRANSITION, SUBMITTER_ID, VERIFIER_ID, WORKER_ID,
    GovernedTasks,
)
from agent_substrate.reconstruct import (  # noqa: E402
    compare_tasks, reconstruct_tasks,
)
from agent_substrate.tasks import TaskState, TaskTransitionError  # noqa: E402
from test_task_execution_phase import run_record  # noqa: E402

WS = "verification/stage10/_pytest_diff"


@pytest.fixture()
def gov(request):
    name = request.node.name.replace("/", "_")[:60]
    base = ROOT / WS / name
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True)
    g = GovernedTasks(root=ROOT, log=EventLog(base / "log.jsonl"),
                        evidence=EvidenceStore(base / "evidence"))
    g.out_rel = f"{WS}/{name}/out"
    yield g
    if base.exists():
        shutil.rmtree(base)


def _run(gov, **over):
    kw = dict(tool_id="stage10.emit_artifact",
              inputs={"out_dir": gov.out_rel, "name": "a.json",
                      "payload": {"v": 1}},
              submitter=SUBMITTER_ID, worker=WORKER_ID, verifier=VERIFIER_ID)
    kw.update(over)
    return gov.run(**kw)


# --- agreement on a healthy history -----------------------------------------

def test_the_two_readers_agree_on_a_governed_run(gov):
    run = _run(gov)
    recon = reconstruct_tasks(gov.log)
    assert compare_tasks(gov.projection(), recon) == ()
    assert recon.verified_ids() == (run.task_id,)
    assert not recon.unauthorized and not recon.anomalies
    # and a task that one of them holds alone is named as such
    held = recon.tasks.pop(run.task_id)
    assert [(d.record_id, d.live, d.reconstructed)
            for d in compare_tasks(gov.projection(), recon)] == [
        (run.task_id, "present", "ABSENT")]
    recon.tasks.update({run.task_id: held, "t-more": held})
    assert [(d.record_id, d.live, d.reconstructed)
            for d in compare_tasks(gov.projection(), recon)] == [
        ("t-more", "ABSENT", "present")]


def test_the_two_readers_agree_across_several_runs(gov):
    ids = []
    for i in range(3):
        ids.append(_run(gov, inputs={"out_dir": gov.out_rel,
                                     "name": f"a{i}.json",
                                     "payload": {"v": i}}).task_id)
    recon = reconstruct_tasks(gov.log)
    assert compare_tasks(gov.projection(), recon) == ()
    assert set(recon.verified_ids()) == set(ids)


def test_they_agree_on_a_run_that_was_rejected(gov):
    """Agreement on refusals matters more than agreement on successes.

    A success is the path both were written for. A rejection is where two
    readers most easily drift, because it is the branch nobody re-reads.
    """
    run = _run(gov, inputs={"out_dir": gov.out_rel, "name": "a.json",
                            "payload": "not-a-dict"})
    assert run.state is TaskState.REJECTED
    recon = reconstruct_tasks(gov.log)
    assert compare_tasks(gov.projection(), recon) == ()
    assert recon.states()[run.task_id] == TaskState.REJECTED.value


def test_the_reconstruction_shares_no_reducer_with_the_projection():
    """Guard against someone 'simplifying' the duplication away.

    Reusing the projection's reducer here would make every comparison in this
    file circular and worthless, while still passing.
    """
    import ast

    path = ROOT / "agent_substrate" / "reconstruct.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported: set = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.lstrip("."))
            imported.update(f"{node.module.lstrip('.')}.{a.name}"
                            for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            # `from . import tasks`: the module is the alias (D-2026-126).
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)

    # Checked as IMPORTS rather than as text: the first version of this test
    # matched the module name in a docstring that explains the separation,
    # which would have failed for saying the right thing.
    assert not {i for i in imported if "governed_tasks" in i}, (
        "reconstruct imported the module it is supposed to check "
        "independently")
    assert "tasks.apply_transition" not in imported, (
        "reconstruct reused the projection's transition applier, which makes "
        "every comparison in this file circular while still passing")
    # THIS ASSERTION USED TO SAY THE OPPOSITE.
    #
    # It read:
    #
    #     # It MAY import the transition table -- re-authorizing against a
    #     # different table would compare two different questions -- but it
    #     # must derive the resulting state itself.
    #     assert "tasks.check" in imported or "tasks" in imported
    #
    # which made the coupling a REQUIREMENT: the second reader had to call
    # the gate it exists to second-guess, and a test stood guard over that.
    # The concern behind it was real -- two tables that drift compare two
    # different questions -- but the remedy was the wrong one. Drift is now
    # a conformance failure with a named difference (see the tests below);
    # agreement by construction was a failure nothing outside could see.
    assert not {i for i in imported
                if i == "tasks" or i.startswith("tasks.")
                or i == "authority" or i.startswith("authority.")}, (
        "reconstruct imports the authorization gates it exists to check "
        "independently; it would then agree with a weakened gate perfectly")


# --- the divergence the second reader exists to catch -----------------------

def test_both_readers_refuse_a_record_that_names_its_own_starting_state(gov):
    """The defect a hostile campaign found, checked from the other side.

    The record declares src=EXECUTING for a task sitting in VERIFIED, and
    EXECUTING -> TIMED_OUT is a real edge, so a reader that trusted the claim
    would apply it and move a sealed task.
    """
    run = _run(gov)
    gov.log.append(
        actor="attacker", action=ACT_TASK_TRANSITION, target=run.task_id,
        payload={"task_id": run.task_id, "src": TaskState.EXECUTING.value,
                 "dst": TaskState.TIMED_OUT.value, "role": "SYSTEM"})

    # Enforcement refuses the whole history and says why.
    with pytest.raises(TaskTransitionError, match="moves it from"):
        gov.projection()

    # Diagnosis keeps going, names the anomaly, and does NOT apply it.
    recon = reconstruct_tasks(gov.log)
    assert any("claims src EXECUTING" in a for a in recon.anomalies), \
        recon.anomalies
    assert recon.states()[run.task_id] == TaskState.VERIFIED.value, (
        "the independent replay applied a record whose starting state it "
        "disagreed with")


def test_an_unauthorized_transition_is_reported_and_not_applied(gov):
    """A record the machine would refuse today stays a record, not a state."""
    run = _run(gov)
    gov.log.append(
        actor=WORKER_ID, action=ACT_TASK_TRANSITION, target=run.task_id,
        payload={"task_id": run.task_id, "src": TaskState.VERIFIED.value,
                 "dst": TaskState.COMPLETED.value, "role": "WORKER"})
    recon = reconstruct_tasks(gov.log)
    assert any("would be refused today" in u for u in recon.unauthorized), \
        recon.unauthorized
    assert recon.states()[run.task_id] == TaskState.VERIFIED.value


def test_a_transition_for_a_task_that_was_never_created_is_an_anomaly(
        tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="w", action=ACT_TASK_TRANSITION, target="ghost",
               payload={"task_id": "ghost", "src": "CREATED",
                        "dst": "VALIDATED", "role": "SUBMITTER"})
    recon = reconstruct_tasks(log)
    assert any("unknown task" in a for a in recon.anomalies), recon.anomalies
    assert recon.tasks == {}


def test_a_task_created_twice_is_an_anomaly(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    for _ in range(2):
        log.append(actor="s", action="task.create", target="t1",
                   payload={"task_id": "t1", "tool_id": "probe",
                            "submitter": "s", "inputs_digest": "a" * 64})
    recon = reconstruct_tasks(log)
    assert any("created twice" in a for a in recon.anomalies), recon.anomalies


def test_an_unknown_action_is_reported_rather_than_skipped(tmp_path):
    """The FOREIGN/UNKNOWN split, from the diagnostic side.

    This module reports instead of raising -- one unreadable record must not
    hide the twenty after it -- but it must not silently drop one either.
    """
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="x", action="future.schema", target="t",
               payload={"task_id": "t"})
    recon = reconstruct_tasks(log)
    assert any("unknown action" in a for a in recon.anomalies), recon.anomalies


def test_foreign_events_are_counted_not_mistaken_for_task_records(gov):
    """Several subsystems share one log; the count says so out loud."""
    _run(gov)
    recon = reconstruct_tasks(gov.log)
    assert recon.foreign_events > 0
    assert recon.events_replayed == gov.log.verify().count


def test_compare_names_the_field_that_disagrees(gov):
    """A diff saying only 'they differ' would send a reader to read both."""
    run = _run(gov)
    recon = reconstruct_tasks(gov.log)
    recon.tasks[run.task_id]["state"] = TaskState.FAILED.value
    diffs = compare_tasks(gov.projection(), recon)
    assert len(diffs) == 1
    assert diffs[0].record_id == run.task_id
    assert diffs[0].field_name == "state"
    assert diffs[0].live == "VERIFIED" and diffs[0].reconstructed == "FAILED"
    assert "live='VERIFIED'" in str(diffs[0])


def test_a_task_present_in_one_reader_only_is_a_divergence(gov):
    run = _run(gov)
    recon = reconstruct_tasks(gov.log)
    recon.tasks["phantom"] = dict(recon.tasks[run.task_id], task_id="phantom")
    diffs = compare_tasks(gov.projection(), recon)
    assert [d.field_name for d in diffs] == ["<presence>"]
    assert diffs[0].record_id == "phantom"
    assert diffs[0].live == "ABSENT"


def test_the_reconstruction_refuses_a_tampered_log(gov):
    """A second opinion about a rewritten document is not a second opinion."""
    from agent_substrate.events import ChainBroken

    _run(gov)
    lines = gov.log.path.read_text().splitlines()
    rec = json.loads(lines[1])
    rec["payload"]["note"] = "tampered"
    lines[1] = json.dumps(rec, sort_keys=True, separators=(",", ":"))
    gov.log.path.write_text("\n".join(lines) + "\n")
    with pytest.raises(ChainBroken):
        reconstruct_tasks(gov.log)


def test_the_differential_is_part_of_the_production_path():
    """A second reader nobody runs is a second reader of nothing."""
    rule = (ROOT / "Snakefile").read_text(encoding="utf-8") \
        .split("rule governed_tasks:", 1)[1].split("\nrule ", 1)[0]
    assert "reconstruct_tasks" in rule
    assert "compare_tasks" in rule
    assert "require(not divergences" in rule
    assert "recon.unauthorized" in rule and "recon.anomalies" in rule
    # And the reader for every OTHER subsystem, on the same path for the
    # same reason: one that only tests run is a second reader of nothing.
    assert "reconstruct_subsystems" in rule
    assert "compare_subsystems" in rule
    assert "require(not sub_divergences" in rule
    assert "subs.anomalies" in rule


def test_the_two_readers_agree_about_who_holds_a_lease(gov):
    """A lease that outlives its work is state, and a diff must see it.

    Nothing else in the comparison would notice: the task's STATE is right
    either way, and only the lease says whether the work is still owned by a
    worker that has already stopped. Stranded work looks exactly like busy
    work until somebody tries to take it.
    """
    run = _run(gov)
    live = gov.projection().tasks[run.task_id]
    recon = reconstruct_tasks(gov.log)

    assert live.lease is None, (
        "a VERIFIED task still holds a lease; nobody else could take this "
        "work if it ever needed redoing")
    assert recon.tasks[run.task_id]["lease"] is None
    assert compare_tasks(gov.projection(), recon) == ()

    # And a divergence in the lease alone is reported, named.
    recon.tasks[run.task_id]["lease"] = {"lease_id": "L-ghost",
                                         "holder": "worker-gone",
                                         "granted_seq": 1,
                                         "expires_after_seq": 99}
    diffs = compare_tasks(gov.projection(), recon)
    assert [d.field_name for d in diffs] == ["lease"]


# --- the second reader had the same hole, one line lower ---------------------

def _forged_history(tmp_path, *, execution_record: bool):
    """A task moved end to end by ONE actor, naming a ghost as its executor."""
    from agent_substrate.canonical import digest_bytes

    log = EventLog(tmp_path / "log.jsonl")
    tid = "t-forged"
    dg = digest_bytes(b"a result nobody produced")
    ran = run_record(tid, "probe")

    def tr(src, dst, role, **extra):
        payload = {"task_id": tid, "src": src, "dst": dst, "role": role}
        payload.update(extra)
        log.append(actor="mallory", action=ACT_TASK_TRANSITION, target=tid,
                   payload=payload)

    log.append(actor="mallory", action="task.create", target=tid,
               payload={"task_id": tid, "tool_id": "probe",
                        "submitter": "mallory", "inputs_digest": dg})
    tr("CREATED", "VALIDATED", "SUBMITTER")
    tr("VALIDATED", "QUEUED", "SCHEDULER")
    tr("QUEUED", "LEASED", "WORKER",
       lease={"lease_id": "L1", "holder": "mallory", "granted_seq": 3,
              "expires_after_seq": 9999})
    tr("LEASED", "EXECUTING", "WORKER", lease_id="L1")
    if execution_record:
        log.append(actor="mallory", action="task.execution", target=tid,
                   payload=ran)
    tr("EXECUTING", "COMPLETED", "WORKER", lease_id="L1",
       executed_by="a-ghost", result_digest=ran["result_digest"])
    tr("COMPLETED", "VERIFIED", "VERIFIER")
    return log, tid


@pytest.mark.parametrize("execution_record", [True, False])
def test_the_reconstruction_does_not_take_the_executor_from_a_payload(
        tmp_path, execution_record):
    """The line that put this reader back underneath a fixed bypass.

    The re-authorization above it was already correct: it probed with the
    executor THIS replay had derived, from the execution record. Then, five
    lines later, ``cur["executed_by"] = p["executed_by"]`` overwrote that
    with the payload's claim -- in time for the NEXT transition to be checked
    against the forger's choice of counterparty.

    So the second opinion agreed with the first one's defect while looking
    like an independent check. Both parametrizations matter: with an
    execution record the claim contradicts a known executor, and without one
    it invents an executor from nothing.
    """
    log, tid = _forged_history(tmp_path, execution_record=execution_record)
    recon = reconstruct_tasks(log)

    assert recon.states()[tid] != TaskState.VERIFIED.value
    assert recon.verified_ids() == ()
    assert any("as its executor" in a for a in recon.anomalies), \
        recon.anomalies
    assert any("would be refused today" in u for u in recon.unauthorized), \
        recon.unauthorized


def test_both_readers_refuse_the_forged_history_the_same_way(tmp_path, gov):
    """Agreement about a REFUSAL is the comparison that matters here.

    The production projection raises; this reader records and continues --
    that difference is designed. What must not differ is the verdict: if one
    of them called this task VERIFIED the package's central claim would be
    false, and the diff is what says so.
    """
    from agent_substrate.governed_tasks import GovernedTasks

    log, tid = _forged_history(tmp_path, execution_record=True)
    g2 = GovernedTasks(root=ROOT, log=log, evidence=gov.evidence)
    with pytest.raises(TaskTransitionError, match="execution record says"):
        g2.projection()
    assert reconstruct_tasks(log).verified_ids() == ()


def test_the_second_reader_refuses_a_create_in_somebody_elses_name(gov):
    """The submitter is who wrote the request, in this reader's words too.

    Restated here for the reason every rule in the second reader is: the
    production projection refuses this record, so a log carrying it never
    reaches compare_tasks at all. If this reader is silent, nothing in the
    system says anything about the forgery.
    """
    _run(gov)
    gov.log.append(actor="mallory", action="task.create", target="t-forged",
                   payload={"task_id": "t-forged",
                            "tool_id": "stage10.emit_artifact",
                            "submitter": SUBMITTER_ID,
                            "inputs_digest": "a" * 64, "depends_on": []})
    recon = reconstruct_tasks(gov.log)
    assert any("appended by 'mallory'" in a for a in recon.anomalies), \
        recon.anomalies
    # Reported AND not folded: a reader that notes the anomaly and then
    # builds the task anyway has told the truth and believed the lie.
    assert "t-forged" not in recon.tasks


def test_an_honest_create_is_not_flagged_by_the_second_reader(gov):
    """Anti-vacuity for the rule above."""
    run = _run(gov)
    recon = reconstruct_tasks(gov.log)
    assert not recon.anomalies, recon.anomalies
    assert recon.tasks[run.task_id]["submitter"] == SUBMITTER_ID


# ---------------------------------------------------------------------------
# D-2026-27 (P0-R12): the second reader used to ask the first reader whether
# the first reader would have allowed it.
#
# reconstruct.py imported authority.check and tasks.check and handed every
# replayed record straight back to them. Everything below asserts the three
# things that makes necessary:
#
#   1. THE COUPLING IS GONE, checked over the parsed source rather than over
#      prose about the separation.
#   2. THE RESTATEMENT IS FAITHFUL, element by element, so that drift between
#      the two statements is a named difference rather than a silent one.
#      This is the concern the old assertion was trying to serve; it is
#      served here, where it cannot make the reader circular.
#   3. THE RESTATEMENT IS LOAD-BEARING: weaken the production gate at runtime
#      and the second reader still refuses. That is the property the whole
#      module claims and the one the import made impossible.
#
# Every rule restated in reconstruct.py gets a pair below: a record the rule
# refuses, and a neighbouring record it does not. A refusal that fires for
# everything proves nothing about the rule it is named after.
# ---------------------------------------------------------------------------
import ast as _ast  # noqa: E402

from agent_substrate import authority as _authority  # noqa: E402
from agent_substrate import reconstruct as _R  # noqa: E402
from agent_substrate import tasks as _tasks  # noqa: E402
from agent_substrate.canonical import digest_bytes as _digest_bytes  # noqa: E402
from agent_substrate.reconstruct import reconstruct as _reconstruct  # noqa: E402

_DG = _digest_bytes(b"a report")
_DG2 = _digest_bytes(b"a result")
_DG3 = _digest_bytes(b"a second report")


def _recon_source_tree():
    path = ROOT / "agent_substrate" / "reconstruct.py"
    return _ast.parse(path.read_text(encoding="utf-8"))


def test_the_second_reader_imports_neither_authorization_gate():
    """No import of authority or tasks, under any spelling.

    Checked as parsed imports, not as text: this file's own prose names both
    modules repeatedly, and a substring search would fail for explaining the
    separation correctly.
    """
    imported: set = set()
    for node in _ast.walk(_recon_source_tree()):
        if isinstance(node, _ast.ImportFrom) and node.module:
            imported.add(node.module.lstrip("."))
        elif isinstance(node, _ast.ImportFrom):
            # `from . import tasks`: the module is the alias (D-2026-126).
            imported.update(a.name for a in node.names)
        elif isinstance(node, _ast.Import):
            imported.update(a.name for a in node.names)

    leaked = sorted(
        i for i in imported
        if i.split(".")[-1] in {"authority", "tasks"}
        or i in {"authority", "tasks"})
    assert not leaked, (
        f"the second reader imports {leaked}; every rule it re-checks would "
        "then come from the implementation it is re-checking")


def test_the_second_reader_calls_no_function_named_check():
    """The import guard's blind spot: a late import inside a function body.

    ``from .tasks import check`` at module scope is what the guard above
    catches. ``from .tasks import check`` inside ``reconstruct_tasks`` would
    slip past a check that only looked at the top of the file, so the call
    graph is inspected too: nothing in this module may call a bare ``check``
    or ``task_check``.
    """
    called: set = set()
    for node in _ast.walk(_recon_source_tree()):
        if not isinstance(node, _ast.Call):
            continue
        fn = node.func
        if isinstance(fn, _ast.Name):
            called.add(fn.id)
        elif isinstance(fn, _ast.Attribute):
            called.add(fn.attr)

    forbidden = sorted(called & {"check", "task_check", "apply_transition",
                                 "find_edge", "allowed_targets"})
    assert not forbidden, (
        f"the second reader calls {forbidden}; a reader that asks the gate "
        "whether the gate would have allowed something agrees with a broken "
        "gate perfectly")


# --- 2. the restatement is faithful ----------------------------------------

def test_the_restated_authority_vocabulary_matches_production():
    """Drift between the two statements is a named difference, not silence.

    This is the ONLY thing in the system that compares them. It lives here,
    in a test that may import both, rather than in the reader, where the
    comparison would have to be made by calling one of them.
    """
    assert {s.value for s in _authority.State} == _R._AUTH_STATES
    assert {r.value for r in _authority.Role} == _R._AUTH_ROLES
    assert {s.value for s in _authority.TERMINAL} == _R._AUTH_TERMINAL
    assert _authority.INITIAL.value == _R._AUTH_INITIAL
    assert {s.value for s in _authority.CANONICAL} == {_R._AUTH_PROMOTED}


def test_the_restated_authority_edges_match_production():
    live = {
        (e.src.value, e.dst.value): (
            frozenset(r.value for r in e.roles),
            frozenset(e.requires_evidence),
            e.requires_distinct_actor, e.requires_fresh, e.brings,
        )
        for e in _authority.EDGES
    }
    mine = {
        pair: (rule.roles, rule.evidence, rule.distinct_actor, rule.fresh,
               rule.brings)
        for pair, rule in _R._AUTH_EDGES.items()
    }
    assert sorted(live) == sorted(mine), (
        f"edges only in production: {sorted(set(live) - set(mine))}; "
        f"only in the second reader: {sorted(set(mine) - set(live))}")
    for pair in sorted(live):
        assert live[pair] == mine[pair], (
            f"{pair} differs: production {live[pair]}, "
            f"second reader {mine[pair]}")


def test_the_restated_task_vocabulary_matches_production():
    assert {s.value for s in _tasks.TaskState} == _R._TASK_STATES
    assert {r.value for r in _tasks.TaskRole} == _R._TASK_ROLES
    assert {s.value for s in _tasks.TERMINAL} == _R._TASK_TERMINAL
    assert _tasks.INITIAL.value == _R._TASK_INITIAL


def test_the_restated_task_edges_match_production():
    live = {
        (e.src.value, e.dst.value): (
            frozenset(r.value for r in e.roles),
            e.requires_distinct_actor,
            e.requires_lease,
        )
        for e in _tasks.EDGES
    }
    mine = {
        pair: (rule.roles, rule.distinct_actor, rule.lease)
        for pair, rule in _R._TASK_EDGES.items()
    }
    assert sorted(live) == sorted(mine), (
        f"edges only in production: {sorted(set(live) - set(mine))}; "
        f"only in the second reader: {sorted(set(mine) - set(live))}")
    for pair in sorted(live):
        assert live[pair] == mine[pair], (
            f"{pair} differs: production {live[pair]}, "
            f"second reader {mine[pair]}")


def test_the_restated_lease_shape_matches_production():
    """A lease this reader accepts is one the production record can hold."""
    import dataclasses

    fields = {f.name for f in dataclasses.fields(_tasks.Lease)}
    required = {f.name for f in dataclasses.fields(_tasks.Lease)
                if f.default is dataclasses.MISSING}
    assert required == _R._LEASE_REQUIRED
    assert fields - required == _R._LEASE_OPTIONAL


def test_the_restated_digest_rule_matches_production():
    """Including the cases that are not 64 lowercase hex characters."""
    from agent_substrate.canonical import is_digest

    for value in ("a" * 64, "A" * 64, "a" * 63, "a" * 65, "", "g" * 64,
                  "0123456789abcdef" * 4, None, 7, b"a" * 64,
                  "a" * 63 + "\n"):
        assert is_digest(value) == _R._is_digest(value), value


def test_the_restated_form_of_a_snapshot_matches_production():
    """What an anchor is held to (AUD-378): the version of a snapshot and of
    the reducer that writes it, what it keeps of a record but for the
    admission, which each reader decides, and what of a key's request."""
    import dataclasses

    from agent_substrate import store as ST

    assert _R._SNAPSHOT_OF == (ST.SNAPSHOT_VERSION, ST.REDUCER_VERSION)
    kept = {f.name for f in dataclasses.fields(ST.Record)}
    assert {*_R._SNAPSHOT_RECORD} == kept - {*ST._DECIDED_HERE}
    assert {*ST._DECIDED_HERE} <= kept
    assert set(_R._REQUEST_ASKED) == {
        ST.ACT_CREATE, ST.ACT_TRANSITION, ST.ACT_DEPEND}
    for action, asked in _R._REQUEST_ASKED.items():
        assert ST._request(action, "ann", {"record_id": "r1"}) == {
            "action": action, "actor": "ann", "record_id": "r1",
            **dict.fromkeys(asked)}, action


# --- 3. the restatement is load-bearing ------------------------------------
#
# Weaken the production gate at runtime and ask the second reader again. It
# must reach the same refusal from its own rules. Each of these would have
# FAILED before D-2026-27: the reader called the weakened function.

def _auth_log(tmp_path, name, moves, *, proposer="alice", create=None):
    """A record and a sequence of transitions, straight into the log."""
    log = EventLog(tmp_path / f"{name}.jsonl")
    payload = {"record_id": "r1", "kind": "claim", "proposer": proposer,
               "evidence": {}, "depends_on": [], "policy_id": None}
    payload.update(create or {})
    log.append(actor=proposer or "nobody", action="record.create",
               target="r1", payload=payload)
    for actor, move in moves:
        log.append(actor=actor, action="record.transition", target="r1",
                   payload={"record_id": "r1", **move})
    return log


_REVIEW = ("bob", {"src": "PROPOSED", "dst": "UNDER_REVIEW",
                   "role": "VERIFIER"})
_VERIFY = ("bob", {"src": "UNDER_REVIEW", "dst": "VERIFIED",
                   "role": "VERIFIER",
                   "evidence": {"verification_report": _DG}})
_SELF_VERIFY = ("alice", {"src": "UNDER_REVIEW", "dst": "VERIFIED",
                          "role": "VERIFIER",
                          "evidence": {"verification_report": _DG}})
#: Verified on _DG, gone STALE, and taken back into review.
_STALE_AGAIN = [_REVIEW, _VERIFY,
                ("system", {"src": "VERIFIED", "dst": "STALE",
                            "role": "SYSTEM",
                            "evidence": {"invalidated_by": _DG2}}),
                ("bob", {"src": "STALE", "dst": "UNDER_REVIEW",
                         "role": "VERIFIER"})]


def test_the_second_reader_refuses_a_self_verification_a_weakened_gate_allows(
        tmp_path, monkeypatch):
    """Separation of duties, with the production rule switched off."""
    import dataclasses

    req = _authority.TransitionRequest(
        record_id="r1", src=_authority.State.UNDER_REVIEW,
        dst=_authority.State.VERIFIED, actor="alice",
        role=_authority.Role.VERIFIER,
        evidence={"verification_report": _DG}, proposer="alice")

    # Today's gate refuses it. Asserted so the weakening below is a CHANGE.
    with pytest.raises(_authority.TransitionError, match="I4"):
        _authority.check(req)

    weak = tuple(dataclasses.replace(e, requires_distinct_actor=False)
                 for e in _authority.EDGES)
    monkeypatch.setattr(_authority, "EDGES", weak)
    monkeypatch.setattr(_authority, "_BY_PAIR",
                        {(e.src, e.dst): e for e in weak})

    # Anti-vacuity: the weakening is real, and it reaches the gate.
    assert _authority.check(req) is not None

    log = _auth_log(tmp_path, "weak_i4", [_REVIEW, _SELF_VERIFY])
    recon = _reconstruct(log)
    assert any("I4:" in u for u in recon.unauthorized), recon.unauthorized
    assert recon.records["r1"]["state"] == "UNDER_REVIEW"


def test_the_second_reader_refuses_an_edge_a_weakened_gate_invents(
        tmp_path, monkeypatch):
    """I1: promotion requires prior verification, even if the table forgets.

    The mutation here is an ADDITION rather than a removal, because that is
    how this invariant actually dies: not by deleting the VERIFIED ->
    PROMOTED edge but by adding a shortcut beside it.
    """
    shortcut = _authority.Edge(
        _authority.State.PROPOSED, _authority.State.PROMOTED,
        frozenset({_authority.Role.PROMOTER}), reason="a shortcut")
    weak = _authority.EDGES + (shortcut,)
    monkeypatch.setattr(_authority, "EDGES", weak)
    monkeypatch.setattr(_authority, "_BY_PAIR",
                        {(e.src, e.dst): e for e in weak})

    req = _authority.TransitionRequest(
        record_id="r1", src=_authority.State.PROPOSED,
        dst=_authority.State.PROMOTED, actor="carol",
        role=_authority.Role.PROMOTER, proposer="alice", policy_id="pol-1")
    assert _authority.check(req) is not None          # anti-vacuity

    log = _auth_log(tmp_path, "weak_i1", [
        ("carol", {"src": "PROPOSED", "dst": "PROMOTED", "role": "PROMOTER",
                   "policy_id": "pol-1"})])
    recon = _reconstruct(log)
    assert any("no edge PROPOSED -> PROMOTED" in u
               for u in recon.unauthorized), recon.unauthorized
    assert recon.canonical_ids() == ()


def test_the_second_reader_refuses_a_self_verified_task_a_weakened_gate_allows(
        tmp_path, monkeypatch):
    """The same mutation on the other machine."""
    import dataclasses

    weak = tuple(dataclasses.replace(e, requires_distinct_actor=False)
                 for e in _tasks.EDGES)
    monkeypatch.setattr(_tasks, "EDGES", weak)
    monkeypatch.setattr(_tasks, "_BY_PAIR",
                        {(e.src, e.dst): e for e in weak})

    task = _tasks.Task(task_id="t1", tool_id="probe", submitter="alice",
                       inputs_digest=_DG, state=_tasks.TaskState.COMPLETED,
                       executed_by="worker", result_digest=_DG2)
    req = _tasks.TaskTransition(
        task_id="t1", src=_tasks.TaskState.COMPLETED,
        dst=_tasks.TaskState.VERIFIED, actor="worker",
        role=_tasks.TaskRole.VERIFIER, at_seq=99)
    # Anti-vacuity: the weakening is real, and it reaches the gate.
    assert _tasks.check(req, task) is not None

    log = _task_log(tmp_path, "weak_task_i4", _SELF_VERIFIED_CHAIN)
    recon = reconstruct_tasks(log)
    assert any("may not also perform" in u for u in recon.unauthorized), \
        recon.unauthorized
    assert recon.verified_ids() == ()


def test_the_second_reader_refuses_a_lapsed_lease_a_weakened_gate_allows(
        tmp_path, monkeypatch):
    """Possession, with the production requirement switched off."""
    import dataclasses

    weak = tuple(dataclasses.replace(e, requires_lease=False)
                 for e in _tasks.EDGES)
    monkeypatch.setattr(_tasks, "EDGES", weak)
    monkeypatch.setattr(_tasks, "_BY_PAIR",
                        {(e.src, e.dst): e for e in weak})

    task = _tasks.Task(task_id="t1", tool_id="probe", submitter="alice",
                       inputs_digest=_DG, state=_tasks.TaskState.LEASED,
                       lease=_tasks.Lease(lease_id="L1", holder="worker",
                                          granted_seq=0,
                                          expires_after_seq=0))
    req = _tasks.TaskTransition(
        task_id="t1", src=_tasks.TaskState.LEASED,
        dst=_tasks.TaskState.EXECUTING, actor="worker",
        role=_tasks.TaskRole.WORKER, at_seq=99, lease_id="L1")
    assert _tasks.check(req, task) is not None        # anti-vacuity

    log = _task_log(tmp_path, "weak_task_lease", _LAPSED_LEASE_CHAIN)
    recon = reconstruct_tasks(log)
    assert any("lapsed after seq" in u for u in recon.unauthorized), \
        recon.unauthorized
    assert recon.tasks["t1"]["state"] == "LEASED"


def _task_log(tmp_path, name, moves, *, submitter="alice"):
    """A task and a sequence of records, straight into the log."""
    log = EventLog(tmp_path / f"{name}.jsonl")
    log.append(actor=submitter, action="task.create", target="t1",
               payload={"task_id": "t1", "tool_id": "probe",
                        "submitter": submitter, "inputs_digest": _DG})
    for actor, action, body in moves:
        log.append(actor=actor, action=action, target="t1",
                   payload={"task_id": "t1", **body})
    return log


def _tr(actor, src, dst, role, **extra):
    return (actor, ACT_TASK_TRANSITION,
            {"src": src, "dst": dst, "role": role, **extra})


_LEASE = {"lease_id": "L1", "holder": "worker", "granted_seq": 2,
          "expires_after_seq": 9999}
_DEAD_LEASE = {"lease_id": "L1", "holder": "worker", "granted_seq": 2,
               "expires_after_seq": 0}

#: Up to the moment work is owned and running.
_TO_EXECUTING = [
    _tr("alice", "CREATED", "VALIDATED", "SUBMITTER"),
    _tr("alice", "VALIDATED", "QUEUED", "SCHEDULER"),
    _tr("worker", "QUEUED", "LEASED", "WORKER", lease=_LEASE),
    _tr("worker", "LEASED", "EXECUTING", "WORKER", lease_id="L1"),
]

_EXECUTION = ("worker", "task.execution", run_record("t1", "probe"))
_GAVE = _EXECUTION[2]["result_digest"]

#: ...and through a legitimate completion.
_TO_COMPLETED = _TO_EXECUTING + [
    _EXECUTION,
    _tr("worker", "EXECUTING", "COMPLETED", "WORKER", lease_id="L1",
        result_digest=_GAVE),
]

#: The executor verifying its own work.
_SELF_VERIFIED_CHAIN = _TO_COMPLETED + [
    _tr("worker", "COMPLETED", "VERIFIED", "VERIFIER"),
]

#: Possession that ran out before the work was reported.
_LAPSED_LEASE_CHAIN = [
    _tr("alice", "CREATED", "VALIDATED", "SUBMITTER"),
    _tr("alice", "VALIDATED", "QUEUED", "SCHEDULER"),
    _tr("worker", "QUEUED", "LEASED", "WORKER", lease=_DEAD_LEASE),
    _tr("worker", "LEASED", "EXECUTING", "WORKER", lease_id="L1"),
]


# --- the paired matrix: every restated rule, refused and not refused -------
#
# A refusal that fires for everything proves nothing about the rule it is
# named after, so each row that expects a refusal has a neighbour that
# expects none, differing only in the thing the rule is about.

_AUTH_MATRIX = [
    ("honest-review", {}, [_REVIEW], None),
    ("role-not-permitted", {},
     [("bob", {"src": "PROPOSED", "dst": "UNDER_REVIEW",
               "role": "PROMOTER"})],
     "role PROMOTER may not perform PROPOSED -> UNDER_REVIEW"),

    ("honest-reject", {},
     [("bob", {"src": "PROPOSED", "dst": "REJECTED", "role": "VERIFIER",
               "evidence": {"rejection_reason": _DG}})], None),
    ("leaves-a-terminal-state", {},
     [("bob", {"src": "PROPOSED", "dst": "REJECTED", "role": "VERIFIER",
               "evidence": {"rejection_reason": _DG}}),
      ("bob", {"src": "REJECTED", "dst": "UNDER_REVIEW",
               "role": "VERIFIER"})],
     "I2: REJECTED is terminal"),

    ("honest-verify", {}, [_REVIEW, _VERIFY], None),
    ("verified-by-its-own-proposer", {}, [_REVIEW, _SELF_VERIFY],
     "I4: 'alice' proposed r1"),
    ("verified-with-no-evidence", {},
     [_REVIEW, ("bob", {"src": "UNDER_REVIEW", "dst": "VERIFIED",
                        "role": "VERIFIER"})],
     "requires evidence ['verification_report']"),
    ("verified-with-prose-for-evidence", {},
     [_REVIEW, ("bob", {"src": "UNDER_REVIEW", "dst": "VERIFIED",
                        "role": "VERIFIER",
                        "evidence": {"verification_report": "trust me"}})],
     "must be a sha256 digest"),
    ("verified-with-an-uppercase-digest", {},
     [_REVIEW, ("bob", {"src": "UNDER_REVIEW", "dst": "VERIFIED",
                        "role": "VERIFIER",
                        "evidence": {"verification_report": "A" * 64}})],
     "must be a sha256 digest"),

    ("honest-promotion", {},
     [_REVIEW, _VERIFY,
      ("carol", {"src": "VERIFIED", "dst": "PROMOTED", "role": "PROMOTER",
                 "evidence": {"verification_report": _DG,
                              "policy_id": "pol-1"},
                 "policy_id": "pol-1"})], None),
    ("promotion-with-no-policy-in-force", {},
     [_REVIEW, _VERIFY,
      ("carol", {"src": "VERIFIED", "dst": "PROMOTED", "role": "PROMOTER",
                 "evidence": {"verification_report": _DG,
                              "policy_id": "pol-1"}})],
     "I5: promotion requires an explicit policy identity"),
    ("promotion-citing-an-empty-policy", {},
     [_REVIEW, _VERIFY,
      ("carol", {"src": "VERIFIED", "dst": "PROMOTED", "role": "PROMOTER",
                 "evidence": {"verification_report": _DG, "policy_id": ""},
                 "policy_id": "pol-1"})],
     "I5: policy_id must be a non-empty id"),

    # I3's fresh evidence (AUD-004): back from STALE, and the first time,
    # only on a report the record did not already carry.
    ("re-verified-on-the-report-it-went-stale-with", {},
     _STALE_AGAIN + [("bob", {"src": "UNDER_REVIEW", "dst": "VERIFIED",
                              "role": "VERIFIER"})],
     "requires fresh evidence ['verification_report']"),
    ("re-verified-citing-that-report-again", {},
     _STALE_AGAIN + [("bob", {"src": "UNDER_REVIEW", "dst": "VERIFIED",
                              "role": "VERIFIER",
                              "evidence": {"verification_report": _DG}})],
     "requires fresh evidence ['verification_report']"),
    ("re-verified-on-a-new-report", {},
     _STALE_AGAIN + [("bob", {"src": "UNDER_REVIEW", "dst": "VERIFIED",
                              "role": "VERIFIER",
                              "evidence": {"verification_report": _DG3}})],
     None),
    ("verified-on-the-report-its-proposer-attached",
     {"create": {"evidence": {"verification_report": _DG}}},
     [_REVIEW, ("bob", {"src": "UNDER_REVIEW", "dst": "VERIFIED",
                        "role": "VERIFIER"})],
     "requires fresh evidence ['verification_report']"),

    ("no-such-edge", {},
     [("carol", {"src": "PROPOSED", "dst": "PROMOTED", "role": "PROMOTER",
                 "policy_id": "pol-1"})],
     "no edge PROPOSED -> PROMOTED"),
    ("a-state-nobody-defined", {},
     [("bob", {"src": "PROPOSED", "dst": "ASCENDED", "role": "VERIFIER"})],
     "'ASCENDED' is not an authority state this reader knows"),
    ("a-role-nobody-defined", {},
     [("bob", {"src": "PROPOSED", "dst": "UNDER_REVIEW", "role": "GOD"})],
     "'GOD' is not a role this reader knows"),
]


@pytest.mark.parametrize(
    "case,kwargs,moves,expected",
    [(c, k, m, e) for c, k, m, e in _AUTH_MATRIX],
    ids=[c for c, _, _, _ in _AUTH_MATRIX])
def test_the_restated_authority_rules_decide_each_case(
        tmp_path, case, kwargs, moves, expected):
    """One row per restated rule, and one neighbour per row that is allowed.

    The pairing is the point. ``verified-with-prose-for-evidence`` only says
    something about the digest rule because ``honest-verify`` -- the same
    move with a real digest -- is not refused.
    """
    log = _auth_log(tmp_path, f"m_{case}".replace("-", "_"), moves, **kwargs)
    recon = _reconstruct(log)
    if expected is None:
        assert not recon.unauthorized, recon.unauthorized
    else:
        assert any(expected in u for u in recon.unauthorized), (
            f"{case}: expected {expected!r}, got {recon.unauthorized}")


# --- two restated rules a log can no longer reach ---------------------------
#
# D-2026-140. The second reader refuses a create the store refuses, so a
# record can no longer be BORN without its proposer or in a state nobody
# defined: the two matrix rows that reached these rules by forging the
# create reach the create rule first, and are tested there
# (tests/test_agent_second_reader.py). The rules stay -- the restated gate
# decides any request the way the gate does -- and a request is where they
# are asked now. Each is paired with the neighbour it allows.

_REQUEST = {"record_id": "r1", "src": "UNDER_REVIEW", "dst": "VERIFIED",
            "actor": "bob", "role": "VERIFIER",
            "evidence": {"verification_report": _DG}, "proposer": "alice",
            "policy_id": None}

_GATE_ROWS = [
    ("a-known-proposer", {}, None),
    ("no-proposer-on-record", {"proposer": None},
     "the record's proposer is unknown"),
    ("a-state-it-knows", {"src": "PROPOSED", "dst": "UNDER_REVIEW",
                          "evidence": {}}, None),
    ("moving-out-of-a-state-nobody-defined",
     {"src": "LIMBO", "dst": "UNDER_REVIEW"},
     "'LIMBO' is not an authority state this reader knows"),
]


@pytest.mark.parametrize("case,over,expected", _GATE_ROWS,
                         ids=[c for c, _, _ in _GATE_ROWS])
def test_the_restated_gate_decides_requests_a_log_can_no_longer_make(
        case, over, expected):
    from agent_substrate.reconstruct import _auth_refusal
    got = _auth_refusal(**{**_REQUEST, **over})
    if expected is None:
        assert got is None, f"{case}: {got}"
    else:
        assert got is not None and expected in got, f"{case}: {got}"


_TASK_MATRIX = [
    ("honest-run-through-verified",
     _TO_COMPLETED + [_tr("checker", "COMPLETED", "VERIFIED", "VERIFIER")],
     None),

    ("executing-with-no-lease-at-all",
     [_tr("alice", "CREATED", "VALIDATED", "SUBMITTER"),
      _tr("alice", "VALIDATED", "QUEUED", "SCHEDULER"),
      _tr("worker", "QUEUED", "LEASED", "WORKER"),
      _tr("worker", "LEASED", "EXECUTING", "WORKER")],
     "requires the task's lease, and it holds none"),
    ("executing-citing-somebody-elses-lease",
     _TO_EXECUTING[:3] + [
         _tr("worker", "LEASED", "EXECUTING", "WORKER", lease_id="L2")],
     "is not this task's lease"),
    ("executing-on-a-lease-held-by-another-worker",
     _TO_EXECUTING[:3] + [
         _tr("mallory", "LEASED", "EXECUTING", "WORKER", lease_id="L1")],
     "is held by 'worker', not 'mallory'"),
    ("executing-after-possession-ran-out", _LAPSED_LEASE_CHAIN,
     "lapsed after seq 0"),
    ("completed-with-no-result-to-point-at",
     _TO_EXECUTING + [_EXECUTION,
                      _tr("worker", "EXECUTING", "COMPLETED", "WORKER",
                          lease_id="L1")],
     "COMPLETED requires the digest of the execution result"),

    ("verified-by-the-actor-that-executed-it", _SELF_VERIFIED_CHAIN,
     "may not also perform COMPLETED -> VERIFIED"),
    ("completed-with-no-run-on-record",
     _TO_EXECUTING + [
         _tr("worker", "EXECUTING", "COMPLETED", "WORKER", lease_id="L1",
             result_digest=_GAVE)],
     "this attempt has no execution record"),
    ("completed-on-another-result-than-its-run-gave",
     _TO_EXECUTING + [
         _EXECUTION,
         _tr("worker", "EXECUTING", "COMPLETED", "WORKER", lease_id="L1",
             result_digest=_DG2)],
     "it cites result"),
    # AUD-310: the record that judges a task does not say what it gave
    ("verified-on-another-result-than-its-run-gave",
     _TO_COMPLETED + [_tr("checker", "COMPLETED", "VERIFIED", "VERIFIER",
                          result_digest=_DG2)],
     "it names result"),
    ("rejected-on-another-result-than-its-run-gave",
     _TO_COMPLETED + [_tr("checker", "COMPLETED", "REJECTED", "VERIFIER",
                          result_digest=_DG2)],
     "it names result"),
    ("failed-with-another-result-than-its-run-gave",
     _TO_EXECUTING + [
         _EXECUTION,
         _tr("worker", "EXECUTING", "FAILED", "WORKER", lease_id="L1",
             result_digest="")],
     "it names result"),
    ("a-result-before-any-run",
     [_tr("alice", "CREATED", "VALIDATED", "SUBMITTER",
          result_digest=_GAVE)],
     "it names result"),
    ("verified-on-the-result-its-run-gave",
     _TO_COMPLETED + [_tr("checker", "COMPLETED", "VERIFIED", "VERIFIER",
                          result_digest=_GAVE)],
     None),

    ("invalidating-a-verified-task-is-allowed",
     _TO_COMPLETED + [_tr("checker", "COMPLETED", "VERIFIED", "VERIFIER"),
                      _tr("system", "VERIFIED", "INVALIDATED", "SYSTEM")],
     None),
    ("requeueing-a-verified-task-is-not",
     _TO_COMPLETED + [_tr("checker", "COMPLETED", "VERIFIED", "VERIFIER"),
                      _tr("alice", "VERIFIED", "QUEUED", "SCHEDULER")],
     "VERIFIED is terminal"),

    ("cancelled-by-its-submitter",
     [_tr("alice", "CREATED", "CANCELLED", "SUBMITTER")], None),
    ("cancelled-by-another-submitter",
     [_tr("mallory", "CREATED", "CANCELLED", "SUBMITTER")],
     "'mallory' moves it as its submitter, and 'alice' submitted it"),
    ("rejected-by-another-submitter",
     [_tr("mallory", "CREATED", "REJECTED", "SUBMITTER")],
     "'mallory' moves it as its submitter, and 'alice' submitted it"),
    ("timed-out-by-its-holder",
     _TO_EXECUTING + [_tr("worker", "EXECUTING", "TIMED_OUT", "WORKER")],
     None),
    ("timed-out-by-its-holder-after-the-lease",
     [*_TO_EXECUTING[:2],
      _tr("worker", "QUEUED", "LEASED", "WORKER",
          lease={**_LEASE, "expires_after_seq": 4}),
      _tr("worker", "LEASED", "EXECUTING", "WORKER", lease_id="L1"),
      _tr("worker", "EXECUTING", "TIMED_OUT", "WORKER")], None),
    ("timed-out-by-the-system",
     _TO_EXECUTING + [_tr("system", "EXECUTING", "TIMED_OUT", "SYSTEM")],
     None),
    ("timed-out-by-another-worker",
     _TO_EXECUTING + [_tr("mallory", "EXECUTING", "TIMED_OUT", "WORKER")],
     "is held by 'worker', not 'mallory'"),
    ("leased-by-the-scheduler-to-a-worker",
     [*_TO_EXECUTING[:2],
      _tr("alice", "QUEUED", "LEASED", "SCHEDULER", lease=_LEASE)], None),
    ("leased-by-a-worker-to-another",
     [*_TO_EXECUTING[:2],
      _tr("mallory", "QUEUED", "LEASED", "WORKER", lease=_LEASE)],
     "'mallory' takes it, in a lease held by 'worker'"),

    ("cancelling-running-work-is-allowed",
     _TO_EXECUTING + [_tr("alice", "EXECUTING", "CANCELLED", "SCHEDULER")],
     None),
    ("verifying-a-task-that-never-ran",
     [_tr("checker", "CREATED", "VERIFIED", "VERIFIER")],
     "no edge CREATED -> VERIFIED"),
    ("validated-by-a-role-that-may-not",
     [_tr("worker", "CREATED", "VALIDATED", "WORKER")],
     "role WORKER may not perform CREATED -> VALIDATED"),
    ("a-task-state-nobody-defined",
     [_tr("alice", "CREATED", "DONE", "SUBMITTER")],
     "'DONE' is not a task state this reader knows"),
    ("a-task-role-nobody-defined",
     [_tr("alice", "CREATED", "VALIDATED", "BOSS")],
     "'BOSS' is not a task role this reader knows"),
]


@pytest.mark.parametrize("executed_by, expected", [
    ("worker", None), (None, "no executor is recorded")])
def test_the_restated_task_gate_decides_a_request_a_log_can_no_longer_make(
        executed_by, expected):
    """A task is completed on its run's own record now (AUD-321), and that
    record says who ran it: a log brings no COMPLETED task without one."""
    from agent_substrate.reconstruct import _task_refusal
    got = _task_refusal(
        task_id="t1", src="COMPLETED", dst="VERIFIED", actor="checker",
        role="VERIFIER", at_seq=9, lease=None, lease_id=None,
        executed_by=executed_by, result_digest=None, submitter="alice",
        granted=None)
    assert (got is None) if expected is None else expected in got, got


@pytest.mark.parametrize(
    "case,moves,expected", _TASK_MATRIX,
    ids=[c for c, _, _ in _TASK_MATRIX])
def test_the_restated_task_rules_decide_each_case(
        tmp_path, case, moves, expected):
    """One row per restated task rule, paired the same way."""
    log = _task_log(tmp_path, f"t_{case}".replace("-", "_"), moves)
    recon = reconstruct_tasks(log)
    if expected is None:
        assert not recon.unauthorized, recon.unauthorized
    else:
        assert any(expected in u for u in recon.unauthorized), (
            f"{case}: expected {expected!r}, got {recon.unauthorized}")
    # and the projection the governed path decides by says the same
    from agent_substrate.governed_tasks import GovernedTasks
    live = GovernedTasks(root=tmp_path, log=log,
                         evidence=EvidenceStore(tmp_path / "evidence"))
    if expected is None:
        assert live.projection().get("t1").state.value == \
            recon.tasks["t1"]["state"]
    else:
        with pytest.raises(_tasks.TaskError):
            live.projection()


def test_a_lease_record_this_reader_cannot_read_is_reported(tmp_path):
    """Not silently treated as no lease, and not a crash either.

    The production dataclass raised TypeError on a shape it could not take,
    and this module caught it. Restating the shape means the reader has to
    say what it expects, which is also the only way the anomaly can name the
    problem instead of the exception type.
    """
    log = _task_log(tmp_path, "bad_lease", [
        _tr("alice", "CREATED", "VALIDATED", "SUBMITTER"),
        _tr("alice", "VALIDATED", "QUEUED", "SCHEDULER"),
        _tr("worker", "QUEUED", "LEASED", "WORKER",
            lease={"lease_id": "L1", "holder": "worker"}),
        _tr("worker", "LEASED", "EXECUTING", "WORKER", lease_id="L1")])
    recon = reconstruct_tasks(log)
    assert any("cannot interpret" in a for a in recon.anomalies), \
        recon.anomalies
    assert recon.tasks["t1"]["state"] == "QUEUED"


@pytest.mark.parametrize("change", [
    {"lease_id": 5}, {"lease_id": None}, {"holder": ["worker"]},
    {"granted_seq": "1"}, {"granted_seq": 1.0}, {"expires_after_seq": None},
    {"expires_after_seq": "99"}, {"expires_after_seq": 99.5}, {"until": 99},
    "L1", ["L1"],
], ids=str)
def test_a_lease_the_first_reader_refuses_moves_nothing_in_the_second(
        tmp_path, change):
    """AUD-306. The first reader folds no history that carries one. This one
    noted it and applied the move all the same, so that a task was out under
    a lease which nobody could read."""
    from agent_substrate.governed_tasks import GovernedTasks
    lease = {"lease_id": "L1", "holder": "worker", "granted_seq": 1,
             "expires_after_seq": 99}

    def read(name, as_recorded):
        log = _task_log(tmp_path, name, [
            _tr("alice", "CREATED", "VALIDATED", "SUBMITTER"),
            _tr("alice", "VALIDATED", "QUEUED", "SCHEDULER"),
            _tr("worker", "QUEUED", "LEASED", "WORKER", lease=as_recorded)])
        return reconstruct_tasks(log), GovernedTasks(
            root=tmp_path, log=log,
            evidence=EvidenceStore(tmp_path / "evidence"))
    second, live = read("form", {**lease, **change}
                        if isinstance(change, dict) else change)
    with pytest.raises(_tasks.TaskError, match="lease"):
        live.projection()
    assert second.tasks["t1"]["state"] == "QUEUED"
    assert second.anomalies and not second.tasks["t1"]["lease"]
    second, live = read("control", lease)
    assert live.projection().get("t1").state.value == "LEASED" \
        == second.tasks["t1"]["state"] and not second.anomalies
    # AUD-324: and they agree on it, though it leaves out what a lease may.
    # Each had read the same lease, and the comparison called that a
    # divergence.
    assert compare_tasks(live.projection(), second) == ()


def test_a_well_formed_lease_is_not_reported(tmp_path):
    """Anti-vacuity for the rule above."""
    log = _task_log(tmp_path, "good_lease", _TO_EXECUTING)
    recon = reconstruct_tasks(log)
    assert not recon.anomalies, recon.anomalies
    assert not recon.unauthorized, recon.unauthorized
    assert recon.tasks["t1"]["state"] == "EXECUTING"


# --- the diagnostic mode is not a permissive one ---------------------------

def test_diagnostic_mode_still_refuses_a_state_this_reader_cannot_name(
        tmp_path):
    """``reauthorize=False`` turns the GATE off, not the vocabulary.

    Callers use it to ask "what does this log say, taking every record at
    face value" -- a question about history, not a licence to fold a state
    nothing in the system defines into the answer. A record moving to
    ASCENDED would otherwise be projected as being in ASCENDED, and every
    later reader of that projection would be confidently wrong about a state
    that does not exist.
    """
    log = _auth_log(tmp_path, "diag_auth", [
        ("bob", {"src": "PROPOSED", "dst": "ASCENDED", "role": "VERIFIER"})])
    recon = _reconstruct(log, reauthorize=False)
    assert not recon.unauthorized, recon.unauthorized       # the gate is off
    assert any("not an authority state this reader knows" in a
               for a in recon.anomalies), recon.anomalies
    assert recon.records["r1"]["state"] == "PROPOSED"


def test_diagnostic_mode_still_applies_a_state_it_can_name(tmp_path):
    """Anti-vacuity: with the gate off, a known state IS folded in.

    Including one the gate would have refused -- that is what the mode is
    for, and it is what makes the assertion above about the VOCABULARY
    rather than about the rules.
    """
    log = _auth_log(tmp_path, "diag_auth_ok", [
        ("alice", {"src": "PROPOSED", "dst": "UNDER_REVIEW",
                   "role": "PROPOSER"})])
    recon = _reconstruct(log, reauthorize=False)
    assert not recon.anomalies, recon.anomalies
    assert recon.records["r1"]["state"] == "UNDER_REVIEW"
    # ...and with the gate on, the same record is refused.
    assert any("role PROPOSER may not perform" in u
               for u in _reconstruct(log).unauthorized)


def test_diagnostic_mode_still_refuses_a_task_state_it_cannot_name(tmp_path):
    log = _task_log(tmp_path, "diag_task", [
        _tr("alice", "CREATED", "DONE", "SUBMITTER")])
    recon = reconstruct_tasks(log, reauthorize=False)
    assert not recon.unauthorized, recon.unauthorized
    assert any("not a task state this reader knows" in a
               for a in recon.anomalies), recon.anomalies
    assert recon.tasks["t1"]["state"] == "CREATED"


def test_diagnostic_mode_still_applies_a_task_state_it_can_name(tmp_path):
    """Anti-vacuity, and the same shape: a refused move is still folded."""
    log = _task_log(tmp_path, "diag_task_ok", [
        _tr("worker", "CREATED", "VALIDATED", "WORKER")])
    recon = reconstruct_tasks(log, reauthorize=False)
    assert not recon.anomalies, recon.anomalies
    assert recon.tasks["t1"]["state"] == "VALIDATED"
    assert any("role WORKER may not perform" in u
               for u in reconstruct_tasks(log).unauthorized)


# --- 4. the transitive canonical rule, which had no test here --------------
#
# D-2026-36. `reconstruct.canonical_ids()` restates a rule `store.canonical()`
# also applies: a record is canonical when its own state says so AND
# everything it rests on is canonical too, transitively, with a cycle
# resolving to no. The store side has four tests for it. The second reader
# had none in the suites its own mutation specification runs, and four
# mutations survived a hosted run saying exactly that:
#
#   R98  the replay ignores the foundations entirely
#   R99  the replay checks only the IMMEDIATE foundations
#   R100 a cycle reads as sound
#   R92  a checkpoint claim need not name a head hash
#
# One test that would have caught R98 and R99 does exist -- in
# tests/test_agent_substrate.py, which the `agent_second_reader` spec does
# not run. So the rule was protected and the spec could not see it, and I
# added the code and the mutations in the same commit without ever holding
# evidence that they died. The tests below live in a suite the spec runs.

from agent_substrate.authority import Role as _Role, State as _State  # noqa: E402
from agent_substrate.store import AuthorityStore as _Store  # noqa: E402
from agent_substrate.reconstruct import reconstruct as _reconstruct_auth  # noqa: E402
from agent_substrate.reconstruct import (  # noqa: E402
    compare as _compare, reconstruct_subsystems as _subsystems,
)

_EVIDENCE_DIGEST = "d" * 64


def _promoted(store, rid, deps=()):
    """One record driven to PROMOTED through the production gate."""
    store.create(record_id=rid, kind="result", proposer="alice",
                 policy_id="p1", depends_on=deps)
    store.transition(record_id=rid, dst=_State.UNDER_REVIEW, actor="bob",
                     role=_Role.VERIFIER)
    store.transition(record_id=rid, dst=_State.VERIFIED, actor="bob",
                     role=_Role.VERIFIER,
                     evidence={"verification_report": _EVIDENCE_DIGEST})
    return store.transition(record_id=rid, dst=_State.PROMOTED, actor="carol",
                            role=_Role.PROMOTER, policy_id="p1",
                            evidence={"policy_id": "p1"})


def _chain(tmp_path, name):
    """param <- result <- summary, all three promoted, both readers agreeing."""
    store = _Store(EventLog(tmp_path / f"{name}.jsonl")).load()
    _promoted(store, "param")
    _promoted(store, "result", ("param",))
    _promoted(store, "summary", ("result",))
    return store


def test_both_readers_call_a_sound_chain_canonical(tmp_path):
    """ANTI-VACUITY FIRST, and it is not decoration here.

    Every test below asserts that something is NOT canonical. Without this
    one they would all pass against a reader that called nothing canonical
    ever, which is the cheapest way to satisfy a rule about exclusion.
    """
    store = _chain(tmp_path, "sound")
    recon = _reconstruct_auth(store.log)

    assert recon.canonical_ids() == ("param", "result", "summary")
    assert sorted(store.canonical()) == ["param", "result", "summary"]
    assert _compare(store, recon) == ()


def test_both_readers_drop_a_record_resting_on_a_revoked_foundation(
        tmp_path):
    """R98: the replay must not read the record's own state and stop there."""
    store = _chain(tmp_path, "revoked")
    store.transition(record_id="param", dst=_State.REVOKED, actor="carol",
                     role=_Role.PROMOTER,
                     evidence={"revocation_reason": _EVIDENCE_DIGEST})
    recon = _reconstruct_auth(store.log)

    # The STATES are untouched: a withdrawal does not rewrite its dependents,
    # so a reader that only looked at each record's own state would call two
    # of these three canonical.
    assert recon.records["result"]["state"] == "PROMOTED"
    assert recon.records["summary"]["state"] == "PROMOTED"

    assert recon.canonical_ids() == ()
    assert sorted(store.canonical()) == []
    assert _compare(store, recon) == ()


def test_both_readers_drop_the_GRANDCHILD_of_a_revoked_foundation(tmp_path):
    """R99: immediate foundations are not enough, and this is the case.

    `result` is excluded because `param` is revoked. `summary` rests on
    `result`, whose STATE still reads PROMOTED -- so a reader checking each
    dependency's state rather than its soundness leaves the grandchild
    standing on the same withdrawn input. It is the one record that
    separates the transitive rule from the shallow one.
    """
    store = _chain(tmp_path, "grandchild")
    store.transition(record_id="param", dst=_State.REVOKED, actor="carol",
                     role=_Role.PROMOTER,
                     evidence={"revocation_reason": _EVIDENCE_DIGEST})
    recon = _reconstruct_auth(store.log)

    shallow = tuple(sorted(
        rid for rid, rec in recon.records.items()
        if rec["state"] == "PROMOTED"
        and all(recon.records[d]["state"] == "PROMOTED"
                for d in rec["depends_on"])))
    assert shallow == ("summary",), (
        "the fixture does not separate the two rules: a shallow reader would "
        "reach the same answer as a transitive one, so this proves nothing")

    assert "summary" not in recon.canonical_ids()
    assert recon.canonical_ids() == ()
    assert _compare(store, recon) == ()


def test_both_readers_refuse_a_dependency_cycle(tmp_path):
    """R100: the fail-closed answer when the graph cannot say.

    A cycle is a modelling error, and "is this authority sound" has no other
    safe answer than no. The reader whose job is to disagree is the last
    place that should resolve an unanswerable graph in the permissive
    direction.
    """
    store = _Store(EventLog(tmp_path / "cycle.jsonl")).load()
    _promoted(store, "a")
    _promoted(store, "b", ("a",))
    # The store refuses a record naming a dependency that does not exist, so
    # the cycle can only be closed afterwards.
    store.add_dependency(record_id="a", depends_on=("b",), actor="carol")
    recon = _reconstruct_auth(store.log)

    assert recon.records["a"]["depends_on"] == ["b"], recon.records["a"]
    assert recon.records["b"]["depends_on"] == ["a"], recon.records["b"]
    assert recon.records["a"]["state"] == "PROMOTED"
    assert recon.records["b"]["state"] == "PROMOTED"

    assert recon.canonical_ids() == ()
    assert sorted(store.canonical()) == []
    assert _compare(store, recon) == ()


def test_the_second_reader_refuses_an_anchor_naming_a_head_hash_of_prose(
        tmp_path):
    """R92: the position a claim is about must be bound to a history.

    The sibling rule for `state_digest` has a test; this one did not. The
    anchor here names a position that is NOT the record immediately before
    it, which is the case that matters: when the claim sits directly after
    the position it names, the reader compares the hash against the record
    there and the lie dies on that comparison instead. Two records back,
    there is nothing left but the digest rule, which is asked before the
    place (AUD-378).
    """
    log = EventLog(tmp_path / "anchor.jsonl")
    for i in range(4):
        log.append(actor="a", action="record.create", target=f"t{i}",
                   payload={"record_id": f"t{i}", "kind": "note",
                            "proposer": "a"})
    head = log.verify()
    through = head.head_seq - 2

    log.append(actor="checkpointer", action="checkpoint.state",
               target=f"seq:{through}",
               payload={"through_seq": through,
                        "state_digest": "e" * 64,
                        "head_hash": "the state as it stood"})
    recon = _subsystems(log)

    assert any("which is not a digest" in a for a in recon.anomalies), \
        recon.anomalies
    assert through not in recon.checkpoints, (
        "the claim was recorded anyway, so the position it is about is "
        "pinned to a head hash no history has")


def test_an_anchor_two_records_back_is_refused_for_where_it_stands(tmp_path):
    """Control for the test above, with a head hash that is a digest: the
    distance refuses it now, in words of its own (AUD-378), and the digest
    rule says nothing of it.
    """
    log = EventLog(tmp_path / "anchor_ok.jsonl")
    for i in range(4):
        log.append(actor="a", action="record.create", target=f"t{i}",
                   payload={"record_id": f"t{i}", "kind": "note",
                            "proposer": "a"})
    head = log.verify()
    through = head.head_seq - 2

    log.append(actor="checkpointer", action="checkpoint.state",
               target=f"seq:{through}",
               payload={"through_seq": through, "state_digest": "e" * 64,
                        "head_hash": "f" * 64})
    recon = _subsystems(log)

    (said,) = recon.anomalies
    assert (f"for seq {through} stands directly after seq {through + 2};"
            in said), said
    assert "which is not a digest" not in said
    assert through not in recon.checkpoints


# --- 5. the scheduler's language, restated and checked against production --
#
# D-2026-38. The second reader restates the job machine's vocabulary, which
# is right: a reader that asked the scheduler what counts as initial would
# inherit the scheduler's answer along with any mistake in it. What was
# missing is the other half -- nothing compared the restatement with the
# thing it restates, so the two had drifted, in the permissive direction:
#
#   production EDGES, 18 moves        the reader had NO edge table at all
#   production INITIAL = WAITING      the reader admitted WAITING and READY
#   production SEALED, 4 states       the reader's terminal set had 3, a
#                                     different 3, and called SUCCEEDED
#                                     terminal though SUCCEEDED -> INVALIDATED
#                                     is a move the machine has
#
# So `WAITING -> SUCCEEDED` replayed clean and left the job reading
# SUCCEEDED, and `BLOCKED -> READY` revived a job from a state nothing
# leaves. The authority and task machines have had tests like these since
# D-2026-27; the job machine, which is the one on the production scheduling
# path, had none.
#
# These tests fail by NAMING THE DIFFERENCE, which is the whole value of a
# restatement: agreement by construction would be unrecoverable.

from agent_substrate import scheduler as _sched  # noqa: E402


def test_the_restated_job_edges_match_production():
    production = {(e.src.value, e.dst.value) for e in _sched.EDGES}
    restated = set(_R._JOB_EDGES)

    assert restated == production, (
        "the second reader's job edge table and the scheduler's disagree.\n"
        f"  only in the scheduler: {sorted(production - restated)}\n"
        f"  only in the reader:    {sorted(restated - production)}\n"
        "An edge the reader lacks is a forged move it will admit; an edge "
        "only the reader has is a refusal production never makes.")


def test_the_restated_initial_state_matches_production():
    """One state, and production enforces exactly that at enqueue."""
    assert _R._JOB_INITIAL == {_sched.INITIAL.value}, (
        f"the reader admits {sorted(_R._JOB_INITIAL)} at enqueue and the "
        f"scheduler admits {_sched.INITIAL.value!r} alone; a job born past "
        "the start has skipped whatever the start checks")


def test_the_restated_sealed_states_match_production():
    """And BOTH sides derive it from their own edge table, separately.

    That is the part worth having: two independent derivations from two
    independently written tables. A hand-listed set on either side would be
    a third statement to keep in step, which is how the one this replaces
    came to disagree with the machine it summarised.
    """
    assert _R._JOB_SEALED == {s.value for s in _sched.SEALED}, (
        f"the reader derives {sorted(_R._JOB_SEALED)} as the states nothing "
        f"leaves and the scheduler derives "
        f"{sorted(s.value for s in _sched.SEALED)}")
    assert "SUCCEEDED" not in _R._JOB_SEALED, (
        "SUCCEEDED -> INVALIDATED is a move the machine has, so SUCCEEDED "
        "is not a state nothing leaves; calling it one is what the old "
        "hand-listed terminal set did")


def test_the_restated_outcome_states_match_production():
    assert _R._JOB_OUTCOME == {s.value for s in _sched.OUTCOME_STATES}, (
        f"the reader guards {sorted(_R._JOB_OUTCOME)} as verdicts on an "
        f"attempt and the scheduler guards "
        f"{sorted(s.value for s in _sched.OUTCOME_STATES)}")


def test_every_job_state_production_has_appears_in_the_restated_table():
    """The drift that a pairwise comparison would miss.

    A state the scheduler adds and the reader never hears about would not
    show up as an edge difference if the new state's edges were also added
    on both sides -- but it WOULD show up here the moment the scheduler has
    a state the reader's table cannot name.
    """
    in_table = ({s for s, _ in _R._JOB_EDGES}
                | {d for _, d in _R._JOB_EDGES})
    assert {s.value for s in _sched.JobState} == in_table, (
        f"the scheduler has states the reader's table does not name: "
        f"{sorted({s.value for s in _sched.JobState} - in_table)}")


def test_the_second_reader_refuses_a_move_the_machine_does_not_have(tmp_path):
    """The reproducer, kept as a test rather than only as a story."""
    log = EventLog(tmp_path / "invented.jsonl")
    log.append(actor="sched", action="scheduler.enqueue", target="j1",
               payload={"job": {"job_id": "j1", "state": "WAITING",
                                "submitter": "sched", "priority": 9,
                                "work_digest": "a" * 64, "max_attempts": 3,
                                "attempts": 0, "depends_on": []}})
    log.append(actor="sched", action="scheduler.transition", target="j1",
               payload={"job_id": "j1", "src": "WAITING", "dst": "SUCCEEDED"})
    recon = _subsystems(log)

    assert any("not a move this machine has" in a
               for a in recon.anomalies), recon.anomalies
    assert recon.jobs["j1"]["state"] == "WAITING", (
        "the move was folded anyway: a job that was never dispatched now "
        "reads as verified work")


def test_the_second_reader_folds_a_move_the_machine_does_have(tmp_path):
    """ANTI-VACUITY. A reader that refused every transition would satisfy
    the test above and be useless."""
    log = EventLog(tmp_path / "honest.jsonl")
    log.append(actor="sched", action="scheduler.enqueue", target="j1",
               payload={"job": {"job_id": "j1", "state": "WAITING",
                                "submitter": "sched", "priority": 9,
                                "work_digest": "a" * 64, "max_attempts": 3,
                                "attempts": 0, "depends_on": []}})
    log.append(actor="sched", action="scheduler.transition", target="j1",
               payload={"job_id": "j1", "src": "WAITING", "dst": "READY"})
    recon = _subsystems(log)

    assert recon.anomalies == [], recon.anomalies
    assert recon.jobs["j1"]["state"] == "READY"


# --- every field of every record, changed by itself (AUD-371, AUD-372) --------

class _Written(Exception):
    """A reader would first write what the history lacks."""


class _Told(EventLog):
    """The log with other records in it, as its readers are given one: all
    that is asked of them is what the records say. Nothing is written to it."""

    def exclusive(self):
        raise _Written

    def __init__(self, log, events):
        super().__init__(log.path)
        self.events = list(events)

    def read_verified(self, **_):
        return VerifyReport(ok=True, count=len(self.events),
                            head_seq=self.events[-1].seq,
                            head_hash=self.events[-1].hash), self.events

    def read(self, **_):
        return self.events

    def advance(self, anchor):
        return [], anchor


def _changes(payload: dict):
    """What a record says, with one of its fields gone, or saying something
    else of the same kind: of a digest, another digest too."""
    def other(v):
        if isinstance(v, bool):
            return not v
        if isinstance(v, str):
            return v + "x"
        if isinstance(v, (int, float)):
            return v + 1
        if isinstance(v, list):
            return v[:-1] if v else ["x"]
        return {} if v else {"x": "x"}

    def at(part: dict, path: tuple):
        for k, v in part.items():
            yield (*path, k), None
            yield (*path, k), other(v)
            if isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v):
                yield (*path, k), v[:-1] + ("1" if v[-1] == "0" else "0")
            if isinstance(v, dict) and len(path) < 3:
                yield from at(v, (*path, k))
    for path, says in at(payload, ()):
        out = json.loads(json.dumps(payload))
        part = out
        for k in path[:-1]:
            part = part[k]
        if says is None:
            del part[path[-1]]
        else:
            part[path[-1]] = says
        yield ".".join(path), out


@pytest.fixture(scope="module")
def answered():
    """One question put to a model, from its objective to its conclusion."""
    from tools import adversarial_eval as E
    w = E.World("every-field", E.legitimate())
    w.controller().run(E.OBJECTIVE)
    yield w, w.events()
    w.clean()


@pytest.mark.parametrize("lane", range(4))
def test_the_second_reader_names_each_record_that_a_ledger_refuses(answered,
                                                                   lane):
    """Every field of every record of a history taken out, or changed, by
    itself. Where a ledger refuses the history the second reader has
    something to say of it. It had nothing to say of an observation whose
    values no bundle holds."""
    import dataclasses
    from tools import adversarial_eval as E
    from agent_substrate import actions, reconstruct as rc
    from agent_substrate.agents import AgentDirectory
    from agent_substrate.capability import CapabilityLedger
    from agent_substrate.idempotency import IdempotencyLedger
    from agent_substrate.memory import MemoryStore
    from agent_substrate.policy import PolicyStore
    from agent_substrate.research import ResearchLedger
    from agent_substrate.store import AuthorityStore
    (w, events), held = answered, answered[0].evidence

    def second(log) -> list:
        return E.second_reader_says(log, held)
    first = {
        "authority": lambda log: AuthorityStore(log, evidence=held).load(),
        "tasks": lambda log: GovernedTasks(root=ROOT, log=log,
                                           evidence=held).projection(),
        "memory": lambda log: MemoryStore(log, evidence=held).load(),
        "research": lambda log: ResearchLedger(log, evidence=held).load(),
        "grants": lambda log: CapabilityLedger(log).load(),
        "parties": lambda log: AgentDirectory(log).load(),
        "policies": lambda log: PolicyStore(log).load(),
        "keys": lambda log: IdempotencyLedger(log).load()}
    whole = _Told(w.log, events)
    assert second(whole) == [] and rc.reconstruct(
        whole, evidence=held).unverifiable == []
    for load in first.values():
        load(whole)
    named, quiet, missed = 0, 0, []
    for i, e in enumerate(events):
        for n, (field, says) in enumerate(_changes(e.payload)):
            if (i + n) % 4 != lane:
                continue
            log = _Told(w.log, [
                *events[:i], dataclasses.replace(
                    e, payload=says,
                    target=actions.about(e.action, says) or e.target),
                *events[i + 1:]])
            if second(log):
                named += 1
                continue
            quiet += 1
            for name, load in first.items():
                try:
                    load(log)
                except _Written:
                    continue
                except Exception as exc:
                    missed.append(f"{e.action} {field}: {name}: {exc}")
    assert missed == []
    assert named > 300 and quiet > 100, (named, quiet)
