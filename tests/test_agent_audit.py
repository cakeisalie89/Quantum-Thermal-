"""Audit queries: the log has to answer questions, not just hold them."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate.audit import (  # noqa: E402
    REDACTED, REQUIRED_RECORDS, AuditIndex, redact,
)
from agent_substrate.events import ChainBroken, EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.governed_tasks import (  # noqa: E402
    SUBMITTER_ID, VERIFIER_ID, WORKER_ID, GovernedTasks,
)

WS = "verification/stage10/_pytest_audit"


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
              submitter=SUBMITTER_ID, worker=WORKER_ID,
              verifier=VERIFIER_ID)
    kw.update(over)
    return gov.run(**kw)


# --- reconstructing a chain -------------------------------------------------

def test_a_governed_run_explains_itself_end_to_end(gov):
    run = _run(gov)
    exp = AuditIndex.from_log(gov.log).explain_task(run.task_id)

    assert exp.outcome == "VERIFIED"
    assert exp.complete, f"unexpected provenance gaps: {exp.gaps}"
    actions = [s.action for s in exp.steps]
    for required in REQUIRED_RECORDS["VERIFIED"]:
        assert required in actions, f"{required} missing from the chain"
    assert set(exp.actors) >= {SUBMITTER_ID, WORKER_ID, VERIFIER_ID}


def test_the_chain_names_the_tool_version_and_the_authority(gov):
    """A chain that does not say WHICH tool ran is not provenance."""
    run = _run(gov)
    exp = AuditIndex.from_log(gov.log).explain_task(run.task_id)
    ex = next(s for s in exp.steps if s.action == "task.execution")
    assert ex.detail["tool_id"] == "stage10.emit_artifact"
    assert ex.detail["tool_version"] == "1.0.0"
    assert ex.detail["tool_digest"]
    cap = next(s for s in exp.steps if s.action == "capability.issue")
    assert cap.detail["tool_id"] == "stage10.emit_artifact"
    assert cap.detail["scope"] == ["verification/stage10"]


def test_the_rendered_chain_is_readable(gov):
    run = _run(gov)
    text = AuditIndex.from_log(gov.log).explain_task(run.task_id).render()
    assert "VERIFIED" in text
    assert "COMPLETED -> VERIFIED" in text
    assert "PROVENANCE GAPS" not in text


def test_an_unknown_subject_is_reported_not_invented(gov):
    _run(gov)
    exp = AuditIndex.from_log(gov.log).explain_task("task-does-not-exist")
    assert exp.outcome == "UNKNOWN" and not exp.complete
    assert exp.steps == ()


# --- the question enforcement cannot ask ------------------------------------

def test_a_verified_task_missing_its_evidence_record_is_a_gap(gov, tmp_path):
    """THE point of this module.

    The state machine only sees the transition in front of it. Only a reader
    of the whole history can notice that a VERIFIED task has nothing showing
    what it produced -- and a hole in provenance is indistinguishable from a
    fabrication nobody happened to notice.
    """
    run = _run(gov)
    kept = [json.loads(line) for line in
            gov.log.path.read_text().splitlines()]
    trimmed = [r for r in kept if r["action"] != "task.evidence"]
    # Rebuild a well-formed chain WITHOUT the evidence record, so the log
    # itself verifies and only the provenance is short.
    rebuilt = tmp_path / "trimmed.jsonl"
    log2 = EventLog(rebuilt)
    for r in trimmed:
        log2.append(actor=r["actor"], action=r["action"], target=r["target"],
                    payload=r["payload"])
    exp = AuditIndex.from_log(log2).explain_task(run.task_id)
    assert exp.outcome == "VERIFIED"
    assert not exp.complete
    assert any("task.evidence" in g for g in exp.gaps), exp.gaps


def test_a_log_showing_self_verification_is_flagged(gov, tmp_path):
    """Unreachable through the gate, and checked anyway.

    This reads the LOG, so it catches a history written by something that did
    not go through the state machine at all -- which is the only way such a
    record could exist, and exactly the case where nobody is watching.
    """
    log2 = EventLog(tmp_path / "forged.jsonl")
    tid = "task-forged"
    log2.append(actor=WORKER_ID, action="task.create", target=tid,
                payload={"task_id": tid, "tool_id": "t", "submitter": WORKER_ID,
                         "inputs_digest": "a" * 64})
    log2.append(actor="s", action="capability.issue", target=tid,
                payload={"task_id": tid, "tool_id": "t"})
    log2.append(actor=WORKER_ID, action="task.execution", target=tid,
                payload={"task_id": tid, "tool_id": "t"})
    log2.append(actor=WORKER_ID, action="task.evidence", target=tid,
                payload={"task_id": tid, "artifacts": {}})
    log2.append(actor=WORKER_ID, action="task.transition", target=tid,
                payload={"task_id": tid, "src": "EXECUTING",
                         "dst": "COMPLETED", "role": "WORKER",
                         "executed_by": WORKER_ID})
    log2.append(actor=WORKER_ID, action="task.transition", target=tid,
                payload={"task_id": tid, "src": "COMPLETED",
                         "dst": "VERIFIED", "role": "VERIFIER"})
    exp = AuditIndex.from_log(log2).explain_task(tid)
    assert not exp.complete
    assert any("executor and verifier are both" in g for g in exp.gaps), exp.gaps


def test_audit_all_puts_the_incomplete_chains_first(gov):
    """An auditor should not have to sort the findings themselves. The
    incomplete one is the later in the log and by name: with one chain
    alone, any order was the right one."""
    run = _run(gov)
    gov.log.append(actor="w", action="task.create", target="zz-task",
                   payload={"task_id": "zz-task", "tool_id": "t",
                            "submitter": "w", "inputs_digest": "a" * 64})
    gov.log.append(actor="w", action="task.transition", target="zz-task",
                   payload={"task_id": "zz-task", "src": "EXECUTING",
                            "dst": "VERIFIED", "role": "VERIFIER"})
    assert run.task_id < "zz-task"
    assert [(e.subject, e.complete) for e in
            AuditIndex.from_log(gov.log).audit_all()] == [
        ("zz-task", False), (run.task_id, True)]


# --- whoever ran the tool was let run it (AUD-323) --------------------------

@pytest.fixture(scope="module")
def told():
    """What the log of one governed run says, and the task it is of."""
    base = ROOT / WS / "told"
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True)
    g = GovernedTasks(root=ROOT, log=EventLog(base / "log.jsonl"),
                      evidence=EvidenceStore(base / "evidence"))
    g.out_rel = f"{WS}/told/out"
    try:
        run = _run(g)
        yield run.task_id, tuple(
            (e.actor, e.action, e.target, e.payload) for e in g.log.read())
    finally:
        shutil.rmtree(base)


def _to_run_it(action: str, payload: dict) -> bool:
    """Whether a record is the runner's grant to run the tool. Its verifier
    is given one as well, to run it again."""
    return action == "capability.issue" and (
        payload["subject"], payload["action"]) == (WORKER_ID, "EXECUTE_TOOL")


def _with_grant(told, tmp_path, over: dict, *, before=(), after=()):
    """The run's explanation where its tool's grant says ``over``, with
    ``before`` recorded just before the work began and ``after`` just
    after."""
    task_id, records = told
    log = EventLog(tmp_path / "log.jsonl")
    for actor, action, target, p in records:
        began = action == "task.transition" and p["dst"] == "EXECUTING"
        for b in before if began else ():
            log.append(**b)
        if _to_run_it(action, p):
            p = {**p, "capability_id": "cap-run", **over}
        log.append(actor=actor, action=action, target=target, payload=p)
        for a in after if began else ():
            log.append(**a)
    return AuditIndex.from_log(log).explain_task(task_id)


def _revoked(cap="cap-run"):
    return dict(actor="scheduler", action="capability.revoke", target=cap,
                payload={"capability_id": cap, "reason": "withdrawn"})


def _parent(told, **over):
    (p,) = [p for _a, action, _t, p in told[1] if _to_run_it(action, p)]
    return dict(actor="scheduler", action="capability.issue",
                target=told[0], payload={**p, "capability_id": "cap-parent",
                                         "subject": "s", **over})


@pytest.mark.parametrize("over, before", [
    ({"subject": VERIFIER_ID}, ()),
    ({"tool_id": "stage10.other"}, ()),
    ({"action": "READ_PATHS"}, ()),
    ({"task_id": "another-task"}, ()),
    ({"expires_after_seq": 3}, ()),
    ({"expires_after_seq": None}, ()),
    ({}, [_revoked()]),
    ({"parent_id": "cap-nobody-issued"}, ()),
    ({"parent_id": "cap-run"}, ()),
], ids=["another-s", "for-another-tool", "to-read", "for-another-task",
        "that-had-ended", "with-no-end-to-read", "that-was-revoked",
        "from-one-never-issued", "from-itself"])
def test_a_tool_was_run_by_somebody_let_run_it(told, tmp_path, over, before):
    """Any grant that named the task was the grant it ran under, and the one
    that its verifier reads under names every task."""
    exp = _with_grant(told, tmp_path, over, before=before)
    assert exp.outcome == "VERIFIED"
    (gap,) = [g for g in exp.gaps if "no grant to run it" in g]
    assert repr(WORKER_ID) in gap and "'stage10.emit_artifact'" in gap


def test_a_grant_recorded_once_the_work_had_begun_let_nobody_begin_it(
        told, tmp_path):
    exp = _with_grant(told, tmp_path, {"subject": "s"}, after=[
        _parent(told, subject=WORKER_ID)])
    assert any("no grant to run it" in g for g in exp.gaps), exp.gaps


def test_a_grant_delegated_from_a_revoked_one_let_nobody_run(told, tmp_path):
    parent = _parent(told)
    over = {"parent_id": "cap-parent", "subject": "s"}
    lent = _parent(told, capability_id="cap-lent", subject=WORKER_ID,
                   parent_id="cap-parent")
    held = _with_grant(told, tmp_path / "held", over, before=[parent, lent])
    assert held.complete, held.gaps
    withdrawn = _with_grant(told, tmp_path / "withdrawn", over, before=[
        parent, lent, _revoked("cap-parent")])
    assert any("no grant to run it" in g for g in withdrawn.gaps)


@pytest.mark.parametrize("over, after", [
    ({}, ()), ({"expires_after_seq": -1}, ()), ({}, [_revoked()])],
    ids=["as-it-was", "with-no-end", "revoked-once-it-had-begun"])
def test_control_the_grant_that_let_it_run_explains_the_run(
        told, tmp_path, over, after):
    exp = _with_grant(told, tmp_path, over, after=after)
    assert exp.complete, exp.gaps
    (step,) = [s for s in exp.steps if _to_run_it(s.action, s.detail)]
    assert f"granted {WORKER_ID!r} EXECUTE_TOOL" in step.summary


def test_a_run_that_was_denied_was_under_no_grant(gov, monkeypatch):
    """And a grant withdrawn before the work began is no grant to begin it:
    the runner read what was in force before that was recorded, and the tool
    ran."""
    import agent_substrate.governed_tasks as G
    real = G.record_context

    def withdrawn_meanwhile(log, manifest, *, actor):
        out = real(log, manifest, actor=actor)
        (cap,) = [e.payload["capability_id"] for e in log.read()
                  if _to_run_it(e.action, e.payload)]
        gov.capabilities.revoke(cap, actor="scheduler", reason="withdrawn")
        return out

    monkeypatch.setattr(G, "record_context", withdrawn_meanwhile)
    run = _run(gov)
    assert run.state.value == "FAILED" and "was revoked" in run.reason
    exp = AuditIndex.from_log(gov.log).explain_task(run.task_id)
    (ran,) = [s for s in exp.steps if s.action == "task.execution"]
    assert ran.detail["outcome"] == "DENIED"
    assert exp.outcome == "FAILED" and exp.complete, exp.gaps


# --- what a verdict stands on (AUD-371) -------------------------------------

SEPARATE, AGAIN = "task.separate_verification", "task.reexecution"


def _judged(told, tmp_path, change):
    """The run's explanation where ``change`` says what stands in the place
    of each of its records: given the actor, the action and what is said, a
    list of the same three. Where it hands back none a record stands that is
    about nothing, for what comes after cites where it is."""
    log = EventLog(tmp_path / "judged.jsonl")
    for actor, action, target, p in told[1]:
        there = change(actor, action, p)
        for who, what, says in there or [("somebody", "agent.message", {})]:
            log.append(actor=who, action=what, payload=says,
                       target=target if there else "nothing")
    return AuditIndex.from_log(log).explain_task(told[0])


def _instead(which, *there):
    """``there`` in the place of each record that is ``which``: an action, or
    a question asked of the three."""
    def change(actor, action, p):
        asked = which(actor, action, p) if callable(which) \
            else action == which
        return [(who or actor, what or action, {**p, **says})
                for who, what, says in there] if asked \
            else [(actor, action, p)]
    return change


def _completes(_actor, action, p) -> bool:
    return action == "task.transition" and p["dst"] == "COMPLETED"


def _to_run_again(_actor, action, p) -> bool:
    return action == "capability.issue" and (
        p["subject"], p["action"]) == (VERIFIER_ID, "EXECUTE_TOOL")


FOUND = {"ok": False, "findings": ["seq 3: something"]}
READ, ANOTHER = "file.read", "sha256 of something else"


def _read_as(*there):
    """``there`` in the place of the verifier's read: each names its reader,
    and what its record says is laid over the record's own parts."""
    def change(actor, action, p):
        if action != READ:
            return [(actor, action, p)]
        return [(who or actor, action, {
            **p, **{k: {**p[k], **v} if isinstance(v, dict) else v
                    for k, v in says.items()}}) for who, says in there]
    return change


@pytest.mark.parametrize("change", [
    _read_as(), _read_as(("another", {})),
    _read_as((None, {"result": {"digest": ANOTHER}})),
    _read_as((None, {}), (None, {"result": {"digest": ANOTHER}})),
    _read_as((None, {"request": {"resource": "elsewhere"}})),
    _read_as((None, {"request": {"root_id": "evidence"}})),
    _read_as((None, {"allowed": False})), _read_as((None, {"result": None})),
], ids=["never-made", "by-another", "that-found-something-else",
        "that-found-something-else-at-last", "of-another-file",
        "in-another-place", "that-was-refused", "that-says-nothing"])
def test_a_verdict_is_explained_by_what_its_giver_read(told, tmp_path,
                                                       change):
    """The explanation of a VERIFIED task was complete where whoever gave the
    verdict had read none of what the run left, or something else (AUD-380)."""
    exp = _judged(told, tmp_path, change)
    assert exp.outcome == "VERIFIED" and not exp.complete
    (at,) = {rel for _a, action, _t, p in told[1] if action == "task.evidence"
             for rel in p["artifacts"]}
    assert [f"VERIFIED by {VERIFIER_ID!r}, and no read of theirs found what "
            f"was captured at {[at]}" in gap for gap in exp.gaps] == [True]


def test_a_read_made_before_the_work_was_done_explains_no_verdict(told,
                                                                  tmp_path):
    (read,) = [(a, x, p) for a, x, _t, p in told[1] if x == READ]

    def early(actor, action, p):
        if action == READ:
            return []
        return [*([read] if _completes(actor, action, p) else []),
                (actor, action, p)]
    (gap,) = _judged(told, tmp_path, early).gaps
    assert "no read of theirs found what was captured" in gap


def test_a_verdict_answers_for_what_the_last_attempt_left(told, tmp_path):
    """A task that was tried twice: its verifier has nothing to read of what
    the first attempt had left. The grants last for the records more."""
    def twice(actor, action, p):
        if action == "capability.issue":
            p = {**p, "expires_after_seq": 1000}
        if action != "task.transition" or p["dst"] != "EXECUTING":
            return [(actor, action, p)]
        return [(actor, action, p),
                ("system", "task.evidence",
                 {"task_id": told[0], "artifacts": {"out/first": "a" * 64}}),
                (actor, action, {**p, "src": "EXECUTING", "dst": "LEASED"}),
                (actor, action, p)]
    exp = _judged(told, tmp_path, twice)
    assert [s.action for s in exp.steps].count("task.evidence") == 2
    assert exp.outcome == "VERIFIED" and exp.complete, exp.gaps


def test_a_verdict_on_a_run_that_left_nothing_is_not_explained(told,
                                                               tmp_path):
    """The runner records what it captured where that is nothing as well."""
    def nothing(actor, action, p):
        if action == "task.evidence":
            p = {**p, "artifacts": {}}
        return [] if action == READ else [(actor, action, p)]
    (gap,) = _judged(told, tmp_path, nothing).gaps
    assert f"VERIFIED by {VERIFIER_ID!r}, and nothing that the run of " \
           f"{told[0]} left was captured" in gap


@pytest.mark.parametrize("change, why", [
    (_instead(SEPARATE, (None, None, FOUND)), "it found ['seq 3: something']"),
    (_instead(SEPARATE, (None, None, {}), (None, None, FOUND)),
     "it found ['seq 3: something']"),
    (_instead(SEPARATE, (None, None, {"ok": "yes"})), "says so"),
    (_instead(SEPARATE), "in a process of its own is recorded"),
    (_instead(SEPARATE, ("another", None, {})),
     "in a process of its own is recorded"),
    (_instead(AGAIN), "no second run of"),
    (_instead(AGAIN, ("another", None, {})), "no second run of"),
], ids=["that-refused-it", "that-refused-it-at-last", "that-says-neither",
        "never-made", "by-another", "never-run-again", "run-again-by-another"])
def test_a_verdict_is_explained_by_the_checks_of_whoever_gave_it(
        told, tmp_path, change, why):
    """The explanation of a VERIFIED task whose verifier's own check had
    refused it was complete, and so was one of a task nobody had checked."""
    exp = _judged(told, tmp_path, change)
    assert exp.outcome == "VERIFIED" and not exp.complete
    (gap,) = exp.gaps
    assert f"VERIFIED by {VERIFIER_ID!r}" in gap and why in gap


@pytest.mark.parametrize("action, why", [
    (SEPARATE, "in a process of its own is recorded"),
    (AGAIN, "no second run of")])
def test_a_check_made_before_the_work_was_done_explains_no_verdict(
        told, tmp_path, action, why):
    (check,) = [(a, x, p) for a, x, _t, p in told[1] if x == action]

    def early(actor, what, p):
        if what == action:
            return []
        return [*([check] if _completes(actor, what, p) else []),
                (actor, what, p)]
    exp = _judged(told, tmp_path, early)
    (gap,) = exp.gaps
    assert why in gap


@pytest.mark.parametrize("change", [
    _instead("no such action"),
    _instead(SEPARATE, ("another", None, FOUND), (None, None, {})),
    _instead(SEPARATE, (None, None, FOUND), (None, None, {})),
    _read_as((None, {"result": {"digest": ANOTHER}}), (None, {})),
    _read_as((None, {}), ("another", {"result": {"digest": ANOTHER}})),
    _read_as((None, {}), (None, {"request": {"root_id": "evidence"},
                                 "result": {"digest": ANOTHER}})),
], ids=["as-it-was", "after-one-who-stopped", "asked-again", "read-again",
        "read-by-another-too", "and-read-elsewhere"])
def test_control_a_verdict_that_its_checks_explain(told, tmp_path, change):
    exp = _judged(told, tmp_path, change)
    assert exp.outcome == "VERIFIED" and exp.complete, exp.gaps


def test_a_tool_that_promises_less_is_not_run_again(told, tmp_path):
    def change(actor, action, p):
        if action == "task.execution":
            return [(actor, action, {**p, "determinism": "NONDETERMINISTIC"})]
        return [] if action == AGAIN else [(actor, action, p)]
    exp = _judged(told, tmp_path, change)
    assert exp.complete, exp.gaps


@pytest.mark.parametrize("there", [
    (), ((None, None, {"subject": "another"}),),
    ((None, None, {"action": "READ_PATHS"}),),
    ((None, None, {"tool_id": "stage10.other"}),),
    ((None, None, {"expires_after_seq": 3}),),
], ids=["none", "another-s", "to-read", "for-another-tool", "that-had-ended"])
def test_a_second_run_is_let_by_a_grant_as_the_first_was(told, tmp_path,
                                                         there):
    """Whoever verifies runs the tool under a grant of their own."""
    exp = _judged(told, tmp_path, _instead(_to_run_again, *there))
    (gap,) = exp.gaps
    assert "ran 'stage10.emit_artifact' again" in gap
    assert "no grant to run it was theirs" in gap


def test_a_grant_given_once_the_tool_had_run_again_let_nobody_run_it(
        told, tmp_path):
    grant = next((a, x, p) for a, x, _t, p in told[1]
                 if _to_run_again(a, x, p))

    def late(actor, action, p):
        if _to_run_again(actor, action, p):
            return []
        return [(actor, action, p), *([grant] if action == AGAIN else [])]
    exp = _judged(told, tmp_path, late)
    assert ["again" in g and "no grant" in g for g in exp.gaps] == [True]


# --- an audit over an unverified log is worse than none ---------------------

def test_an_audit_refuses_a_tampered_log(gov):
    """A confident answer with no basis is worse than a refusal."""
    _run(gov)
    lines = gov.log.path.read_text().splitlines()
    rec = json.loads(lines[1])
    rec["payload"]["note"] = "tampered"
    lines[1] = json.dumps(rec, sort_keys=True, separators=(",", ":"))
    gov.log.path.write_text("\n".join(lines) + "\n")
    with pytest.raises(ChainBroken):
        AuditIndex.from_log(gov.log)


# --- tracing bytes ----------------------------------------------------------

def test_an_artifact_is_traced_by_content_not_by_name(gov):
    run = _run(gov)
    idx = AuditIndex.from_log(gov.log)
    dg = next(iter(run.artifacts.values()))
    hits = idx.trace_artifact(dg)
    assert len(hits) == 1
    task_id, rel, seq = hits[0]
    assert task_id == run.task_id and rel.endswith("a.json")


@pytest.mark.parametrize("bad", ["a.json", "", "A" * 64, "z" * 64, None, 42])
def test_tracing_requires_a_digest(gov, bad):
    _run(gov)
    idx = AuditIndex.from_log(gov.log)
    with pytest.raises(ValueError, match="not a sha256 digest"):
        idx.trace_artifact(bad)


def test_an_untracked_digest_traces_to_nothing_rather_than_guessing(gov):
    _run(gov)
    assert AuditIndex.from_log(gov.log).trace_artifact("b" * 64) == ()


# --- who did what -----------------------------------------------------------

def test_every_action_is_attributable_to_an_actor(gov):
    run = _run(gov)
    idx = AuditIndex.from_log(gov.log)
    assert set(idx.actors()) >= {
        "owner", "scheduler", WORKER_ID, VERIFIER_ID, "system"}
    assert idx.actions_by("nobody") == ()
    assert run.task_id in idx.subjects()

    # The verifier does more than one thing now -- it also reports the
    # outcome to the scheduler and files the run's note. What must remain
    # true is narrower and more important than "exactly one action": the
    # verifier performed the VERIFIED transition, and did NOT perform any of
    # the executor's.
    by_verifier = idx.actions_by(VERIFIER_ID)
    transitions = [e for e in by_verifier
                   if e.action == "task.transition"]
    assert [e.payload["dst"] for e in transitions] == ["VERIFIED"]
    assert not [e for e in by_verifier
                if e.action in ("task.execution", "task.evidence")], (
        "the verifier executed or captured evidence for the work it was "
        "verifying")
    by_worker = idx.actions_by(WORKER_ID)
    assert not [e for e in by_worker if e.action == "task.transition"
                and e.payload.get("dst") == "VERIFIED"]


def test_the_timeline_covers_every_record(gov):
    _run(gov)
    idx = AuditIndex.from_log(gov.log)
    assert len(idx.timeline()) == gov.log.verify().count


# --- redaction --------------------------------------------------------------

@pytest.mark.parametrize("key", [
    "token", "api_key", "API-KEY", "password", "secret", "Authorization",
    "bearer_token", "private_key", "credential",
])
def test_credential_shaped_keys_are_redacted(key):
    assert redact({key: "hunter2"})[key] == REDACTED
    assert redact({"outer": [{key: "hunter2"}]})["outer"][0][key] == REDACTED


def test_redaction_matches_keys_not_values(gov):
    """Digests must survive; guessing whether a 64-char string is a token
    would blank the provenance this module exists to show."""
    dg = "a" * 64
    assert redact({"result_digest": dg})["result_digest"] == dg
    assert redact({"scope": ["verification/stage10"]})["scope"] == \
        ["verification/stage10"]


def test_an_explanation_redacts_on_the_way_out(tmp_path):
    """A record of this task holds a key shaped like a credential's, and the
    explanation shows the record without what the key says. This looked for
    a value that no record of its run held."""
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="w", action="task.create", target="t1",
               payload={"task_id": "t1", "tool_id": "x", "submitter": "w",
                        "inputs_digest": "a" * 64})
    log.append(actor="w", action="context.build", target="t1",
               payload={"task_id": "t1", "manifest_digest": "b" * 64,
                        "client_secret": "hunter2"})
    rec = AuditIndex.from_log(log).explain_task("t1").to_record()
    assert "hunter2" not in json.dumps(rec)
    (step,) = [s for s in rec["steps"] if s["action"] == "context.build"]
    assert step["detail"]["client_secret"] == REDACTED
    # And the digests are still there to be read.
    assert step["detail"]["manifest_digest"] == "b" * 64


def test_the_audit_is_part_of_the_production_path():
    """A provenance gap must fail the build, not be discovered later.

    An auditor that only runs when someone remembers to run it audits nothing
    in the cases that matter. The governed rule requires completeness and
    embeds the chain in its report, so the provenance travels with the
    artifact rather than living only in a log somebody has to find.
    """
    rule = (ROOT / "Snakefile").read_text(encoding="utf-8") \
        .split("rule governed_tasks:", 1)[1].split("\nrule ", 1)[0]
    assert "AuditIndex" in rule
    assert "require(explanation.complete" in rule
    assert "explanation.to_record()" in rule
    # The policy join and the record audit are on the path too. A decision
    # that names a digest nobody published is an assertion that a policy
    # allowed the run, which is what an unauthorized run would also produce.
    assert "require(decision.complete" in rule
    assert "index.denials()" in rule
    assert "index.audit_records()" in rule


# --- authority records: the twin of the task chain ---------------------------

def _authority_world(tmp_path):
    """A store with an evidence-backed record, built the ordinary way."""
    from agent_substrate.authority import Role, State
    from agent_substrate.store import AuthorityStore

    log = EventLog(tmp_path / "auth.jsonl")
    ev = EvidenceStore(tmp_path / "ev")
    store = AuthorityStore(log, evidence=ev).load()
    return log, ev, store, Role, State


def _promote(store, ev, Role, State, rid, *, proposer="alice",
             verifier="bob", promoter="carol", depends_on=()):
    report = ev.put(f"report for {rid}".encode())
    store.create(record_id=rid, kind="claim", proposer=proposer,
                 depends_on=tuple(depends_on))
    store.transition(record_id=rid, dst=State.UNDER_REVIEW, actor=verifier,
                     role=Role.VERIFIER)
    store.transition(record_id=rid, dst=State.VERIFIED, actor=verifier,
                     role=Role.VERIFIER,
                     evidence={"verification_report": report})
    store.transition(record_id=rid, dst=State.PROMOTED, actor=promoter,
                     role=Role.PROMOTER, policy_id="p1",
                     evidence={"verification_report": report,
                               "policy_id": "p1"})
    return report


def _revoke(store, ev, Role, State, rid, *, actor="carol"):
    reason = ev.put(f"revocation of {rid}".encode())
    return store.transition(record_id=rid, dst=State.REVOKED, actor=actor,
                            role=Role.PROMOTER,
                            evidence={"revocation_reason": reason})


def test_an_authority_record_explains_itself(tmp_path):
    log, ev, store, Role, State = _authority_world(tmp_path)
    _promote(store, ev, Role, State, "r1")

    exp = AuditIndex.from_log(log).explain_record("r1")
    assert exp.outcome == "PROMOTED"
    assert exp.complete, f"unexpected gaps: {exp.gaps}"
    assert [s.detail.get("dst") for s in exp.steps
            if s.action == "record.transition"] == [
        "UNDER_REVIEW", "VERIFIED", "PROMOTED"]
    assert set(exp.actors) == {"alice", "bob", "carol"}
    assert "PROVENANCE GAPS" not in exp.render()


def test_an_unknown_record_is_reported_not_invented(tmp_path):
    log, ev, store, Role, State = _authority_world(tmp_path)
    _promote(store, ev, Role, State, "r1")
    exp = AuditIndex.from_log(log).explain_record("nope")
    assert exp.outcome == "UNKNOWN" and not exp.complete and exp.steps == ()


def test_a_task_id_is_not_an_authority_record(gov):
    """The two explains must not answer each other's questions."""
    run = _run(gov)
    idx = AuditIndex.from_log(gov.log)
    assert idx.explain_record(run.task_id).outcome == "UNKNOWN"
    assert idx.records() == ()


def test_a_discontinuous_history_is_a_gap(tmp_path):
    """THE point of explain_record.

    ``AuthorityStore`` reads current state before appending, so it cannot
    write a transition whose src is not the previous dst. A log containing
    one was written around the store -- and every individual record in it
    still looks well-formed.
    """
    log = EventLog(tmp_path / "forged.jsonl")
    log.append(actor="alice", action="record.create", target="r1",
               payload={"record_id": "r1", "kind": "claim",
                        "proposer": "alice", "state": "PROPOSED",
                        "evidence": {}, "depends_on": [], "policy_id": None})
    # PROPOSED -> UNDER_REVIEW never happened; the history jumps.
    log.append(actor="bob", action="record.transition", target="r1",
               payload={"record_id": "r1", "src": "UNDER_REVIEW",
                        "dst": "VERIFIED", "role": "VERIFIER",
                        "evidence": {"verification_report": "a" * 64},
                        "policy_id": None})
    exp = AuditIndex.from_log(log).explain_record("r1")
    assert not exp.complete
    assert any("was not written through it" in g for g in exp.gaps), exp.gaps


def test_an_impossible_edge_is_a_gap(tmp_path):
    log = EventLog(tmp_path / "forged.jsonl")
    log.append(actor="alice", action="record.create", target="r1",
               payload={"record_id": "r1", "kind": "claim",
                        "proposer": "alice", "state": "PROPOSED",
                        "evidence": {}, "depends_on": [], "policy_id": None})
    log.append(actor="carol", action="record.transition", target="r1",
               payload={"record_id": "r1", "src": "PROPOSED",
                        "dst": "PROMOTED", "role": "PROMOTER",
                        "evidence": {}, "policy_id": "p1"})
    exp = AuditIndex.from_log(log).explain_record("r1")
    assert not exp.complete
    assert any("not an edge of the authority state machine" in g
               for g in exp.gaps), exp.gaps


def test_self_promotion_in_a_log_is_flagged(tmp_path):
    """Unreachable through check(); checked anyway, for the same reason."""
    log = EventLog(tmp_path / "forged.jsonl")
    log.append(actor="alice", action="record.create", target="r1",
               payload={"record_id": "r1", "kind": "claim",
                        "proposer": "alice", "state": "PROPOSED",
                        "evidence": {}, "depends_on": [], "policy_id": None})
    log.append(actor="alice", action="record.transition", target="r1",
               payload={"record_id": "r1", "src": "PROPOSED",
                        "dst": "UNDER_REVIEW", "role": "VERIFIER",
                        "evidence": {}, "policy_id": None})
    log.append(actor="alice", action="record.transition", target="r1",
               payload={"record_id": "r1", "src": "UNDER_REVIEW",
                        "dst": "VERIFIED", "role": "VERIFIER",
                        "evidence": {"verification_report": "a" * 64},
                        "policy_id": None})
    exp = AuditIndex.from_log(log).explain_record("r1")
    assert not exp.complete
    assert any("requires a distinct actor (I4)" in g for g in exp.gaps), \
        exp.gaps


#: Every step from PROPOSED to PROMOTED: src, dst, role, actor.
TO_PROMOTED = (("PROPOSED", "UNDER_REVIEW", "VERIFIER", "bob"),
               ("UNDER_REVIEW", "VERIFIED", "VERIFIER", "bob"),
               ("VERIFIED", "PROMOTED", "PROMOTER", "carol"))


def _cited(dst) -> dict:
    """The report, from the step that is decided on it."""
    return {} if dst == "UNDER_REVIEW" else {"verification_report": "a" * 64}


@pytest.mark.parametrize("named, gaps", [({"policy_id": ""}, 1), ({}, 2)])
def test_promotion_without_a_policy_is_a_gap(tmp_path, named, gaps):
    """The evidence check reads which keys a transition carries, so it sees
    a promotion with no ``policy_id`` too, and one whose ``policy_id`` is
    blank only this rule sees."""
    log = EventLog(tmp_path / "forged.jsonl")
    log.append(actor="alice", action="record.create", target="r1",
               payload={"record_id": "r1", "kind": "claim",
                        "proposer": "alice", "state": "PROPOSED",
                        "evidence": {}, "depends_on": [], "policy_id": None})
    for src, dst, role, actor in TO_PROMOTED:
        log.append(actor=actor, action="record.transition", target="r1",
                   payload={"record_id": "r1", "src": src, "dst": dst,
                            "role": role, "policy_id": None,
                            "evidence": {**_cited(dst), **named}})
    exp = AuditIndex.from_log(log).explain_record("r1")
    assert any("names no policy (I5)" in g for g in exp.gaps), exp.gaps
    assert len(exp.gaps) == gaps, exp.gaps


def test_a_transition_missing_its_required_evidence_is_a_gap(tmp_path):
    log = EventLog(tmp_path / "forged.jsonl")
    log.append(actor="alice", action="record.create", target="r1",
               payload={"record_id": "r1", "kind": "claim",
                        "proposer": "alice", "state": "PROPOSED",
                        "evidence": {}, "depends_on": [], "policy_id": None})
    log.append(actor="bob", action="record.transition", target="r1",
               payload={"record_id": "r1", "src": "PROPOSED",
                        "dst": "UNDER_REVIEW", "role": "VERIFIER",
                        "evidence": {}, "policy_id": None})
    log.append(actor="bob", action="record.transition", target="r1",
               payload={"record_id": "r1", "src": "UNDER_REVIEW",
                        "dst": "VERIFIED", "role": "VERIFIER",
                        "evidence": {}, "policy_id": None})
    exp = AuditIndex.from_log(log).explain_record("r1")
    assert any("requires evidence ['verification_report']" in g
               for g in exp.gaps), exp.gaps


def test_canonical_authority_resting_on_a_withdrawn_dependency_is_a_gap(
        tmp_path):
    """The cross-record hole, and the reason this is not redundant.

    ``store.py`` applies one event at a time and never looks at dependents.
    :mod:`agent_substrate.invalidation` cascades ONLY when a caller runs it. So a
    cascade nobody ran leaves a PROMOTED record resting on a REVOKED one,
    every individual transition legal, and nothing in the enforcement path
    able to notice.
    """
    log, ev, store, Role, State = _authority_world(tmp_path)
    _promote(store, ev, Role, State, "base")
    _promote(store, ev, Role, State, "derived", depends_on=("base",))

    idx = AuditIndex.from_log(log)
    assert idx.explain_record("derived").complete, \
        idx.explain_record("derived").gaps

    # Withdraw the foundation, and deliberately do NOT run the cascade.
    _revoke(store, ev, Role, State, "base")

    idx = AuditIndex.from_log(log)
    assert idx.explain_record("base").complete, idx.explain_record("base").gaps
    exp = idx.explain_record("derived")
    assert not exp.complete
    assert any("withdrawn foundations" in g for g in exp.gaps), exp.gaps


def test_running_the_cascade_closes_that_gap(tmp_path):
    """The gap must describe a real omission, not merely a shape it dislikes.

    If the auditor flagged the dependency regardless of whether the cascade
    ran, it would be reporting the design rather than a defect.
    """
    from agent_substrate.invalidation import apply_invalidation

    log, ev, store, Role, State = _authority_world(tmp_path)
    _promote(store, ev, Role, State, "base")
    _promote(store, ev, Role, State, "derived", depends_on=("base",))
    _revoke(store, ev, Role, State, "base")
    apply_invalidation(store, "base", reason="dependency revoked")

    exp = AuditIndex.from_log(log).explain_record("derived")
    assert exp.outcome == "STALE"
    assert exp.complete, exp.gaps


def test_a_dependency_on_something_unrecorded_is_a_gap(tmp_path):
    """The record reached PROMOTED by every step there is, so what it rests
    on is the only thing wrong."""
    log = EventLog(tmp_path / "forged.jsonl")
    log.append(actor="alice", action="record.create", target="r1",
               payload={"record_id": "r1", "kind": "claim",
                        "proposer": "alice", "state": "PROPOSED",
                        "evidence": {}, "depends_on": ["ghost"],
                        "policy_id": "p1"})
    for src, dst, role, actor in TO_PROMOTED:
        log.append(actor=actor, action="record.transition", target="r1",
                   payload={"record_id": "r1", "src": src, "dst": dst,
                            "role": role, "policy_id": "p1",
                            "evidence": {**_cited(dst),
                                         "policy_id": "p1"}})
    exp = AuditIndex.from_log(log).explain_record("r1")
    assert exp.outcome == "PROMOTED" and not exp.complete
    (gap,) = exp.gaps
    assert "never created" in gap


def test_transitions_without_a_creation_record_are_a_gap(tmp_path):
    log = EventLog(tmp_path / "forged.jsonl")
    log.append(actor="bob", action="record.transition", target="r1",
               payload={"record_id": "r1", "src": "PROPOSED",
                        "dst": "UNDER_REVIEW", "role": "VERIFIER",
                        "evidence": {}, "policy_id": None})
    exp = AuditIndex.from_log(log).explain_record("r1")
    assert any("no record.create record" in g for g in exp.gaps), exp.gaps


def _create(log, actor, proposer, state, rid="r1"):
    log.append(actor=actor, action="record.create", target=rid,
               payload={"record_id": rid, "kind": "claim",
                        "proposer": proposer, "state": state,
                        "evidence": {}, "depends_on": [], "policy_id": None})


def _move(log, actor, src, dst, evidence, rid="r1"):
    log.append(actor=actor, action="record.transition", target=rid,
               payload={"record_id": rid, "src": src, "dst": dst,
                        "role": "VERIFIER", "evidence": evidence,
                        "policy_id": None})


def _store_refuses(log) -> str:
    from agent_substrate.store import AuthorityStore, StoreError
    with pytest.raises(StoreError) as info:
        AuthorityStore(log).load()
    return str(info.value)


def test_a_record_created_past_proposed_is_a_gap(tmp_path):
    """AUD-033. The store refuses a create in any state but PROPOSED. The
    audit took the state as claimed and explained a record created straight
    into VERIFIED as VERIFIED, complete."""
    log = EventLog(tmp_path / "forged.jsonl")
    _create(log, "mallory", "mallory", "VERIFIED")
    assert "created directly in VERIFIED" in _store_refuses(log)
    exp = AuditIndex.from_log(log).explain_record("r1")
    assert not exp.complete
    assert any("created directly in VERIFIED" in g for g in exp.gaps), \
        exp.gaps


def test_the_proposer_is_who_appended_the_create(tmp_path):
    """AUD-033. Separation of duties is judged against the proposer. A
    create naming someone else let its writer verify its own record, and
    the audit, judging against the named proposer, found nothing."""
    log = EventLog(tmp_path / "forged.jsonl")
    _create(log, "mallory", "alice", "PROPOSED")
    _move(log, "mallory", "PROPOSED", "UNDER_REVIEW", {})
    _move(log, "mallory", "UNDER_REVIEW", "VERIFIED",
          {"verification_report": "0" * 64})
    assert "names 'alice' as its proposer" in _store_refuses(log)
    exp = AuditIndex.from_log(log).explain_record("r1")
    assert not exp.complete
    assert any("appended by 'mallory'" in g for g in exp.gaps), exp.gaps
    # and the self-verification is then seen for what it is
    assert any("requires a distinct actor" in g for g in exp.gaps), exp.gaps


def test_an_honest_create_is_no_gap(tmp_path):
    """Control for the two above: the same history written honestly by
    two actors explains as complete."""
    log = EventLog(tmp_path / "honest.jsonl")
    _create(log, "alice", "alice", "PROPOSED")
    _move(log, "bob", "PROPOSED", "UNDER_REVIEW", {})
    _move(log, "bob", "UNDER_REVIEW", "VERIFIED",
          {"verification_report": "0" * 64})
    exp = AuditIndex.from_log(log).explain_record("r1")
    assert exp.outcome == "VERIFIED"
    assert exp.complete, exp.gaps


def test_a_record_created_twice_is_a_gap(tmp_path):
    """AUD-033. A second create would replace the first's proposer, state
    and evidence; the store refuses it, and the audit says so."""
    log = EventLog(tmp_path / "forged.jsonl")
    _create(log, "alice", "alice", "PROPOSED")
    _create(log, "alice", "alice", "PROPOSED")
    assert "creates it again" in _store_refuses(log)
    exp = AuditIndex.from_log(log).explain_record("r1")
    assert any("created a second time" in g for g in exp.gaps), exp.gaps


# ---- filed under another name (AUD-286) -------------------------------------

def test_a_move_filed_under_another_task_is_in_its_own_s_explanation(gov):
    """The ledgers folded a record for the task that its payload names, and an
    explanation went by its target. The task was INVALIDATED, and its
    explanation ended at VERIFIED and called itself complete. They refuse a
    history that holds one (AUD-390), and whoever explains it says of each
    task what its records do."""
    a = _run(gov).task_id
    b = _run(gov, inputs={"out_dir": gov.out_rel + "-b", "name": "b.json",
                          "payload": {"v": 2}}).task_id
    seq = gov.log.append(
        actor="system", action="task.transition", target=b,
        payload={"task_id": a, "src": "VERIFIED", "dst": "INVALIDATED",
                 "role": "SYSTEM", "note": "withdrawn"}).seq
    from agent_substrate.tasks import TaskTransitionError
    with pytest.raises(TaskTransitionError, match=f"{a!r} is filed under"):
        gov.projection()
    idx = AuditIndex.from_log(gov.log)
    of_a, of_b = idx.explain_task(a), idx.explain_task(b)
    assert of_a.outcome == "INVALIDATED" and of_a.steps[-1].seq == seq
    assert of_b.outcome == "VERIFIED"
    assert seq not in [s.seq for s in of_b.steps]
    for exp in (of_a, of_b):
        (gap,) = exp.gaps
        assert f"is about {a!r}" in gap and f"filed under {b!r}" in gap
    assert not [e for e in idx.audit_all() if e.complete]
    assert not [g for g in idx.explain_record(b).gaps if "filed" in g]


def test_a_move_filed_under_another_record_is_in_its_own_s_explanation(
        tmp_path):
    log, ev, store, Role, State = _authority_world(tmp_path)
    _promote(store, ev, Role, State, "a")
    _promote(store, ev, Role, State, "b")
    seq = log.append(
        actor="carol", action="record.transition", target="b", payload={
            "record_id": "a", "src": "PROMOTED", "dst": "REVOKED",
            "role": "PROMOTER", "policy_id": "p1", "evidence": {
                "revocation_reason": ev.put(b"withdrawn")}}).seq
    from agent_substrate.store import StoreError
    with pytest.raises(StoreError, match="'a' is filed under 'b'"):
        store.catch_up()
    idx = AuditIndex.from_log(log)
    of_a, of_b = idx.explain_record("a"), idx.explain_record("b")
    assert of_a.outcome == "REVOKED" and of_a.steps[-1].seq == seq
    assert of_b.outcome == "PROMOTED"
    for exp in (of_a, of_b):
        assert [g for g in exp.gaps if "is about 'a'" in g
                and "filed under 'b'" in g] == list(exp.gaps), exp.gaps
    assert not [g for g in idx.explain_task("b").gaps if "filed" in g]


@pytest.mark.parametrize("action", ["record.create", "record.transition",
                                    "record.depend"])
def test_every_kind_written_for_a_record_is_read_for_the_one_it_names(
        tmp_path, action):
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="x", action=action, target="b",
               payload={"record_id": "a"})
    idx = AuditIndex.from_log(log)
    assert [s.action for s in idx.explain_record("a").steps] == [action]
    of_b = idx.explain_record("b")
    assert of_b.steps == () and any("no authority records" in g
                                    for g in of_b.gaps)
    for name in ("a", "b"):
        assert [g for g in idx.explain_record(name).gaps
                if "filed under 'b'" in g], name


@pytest.mark.parametrize("action", [
    "task.create", "task.transition", "task.execution", "task.evidence",
    "task.reexecution", "task.separate_verification", "task.compensation",
    "task.compensation.authorize", "capability.issue", "idempotency.bind",
    "agent.claim", "network.request"])
def test_every_kind_written_for_a_task_is_read_for_the_one_it_names(
        tmp_path, action):
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="x", action=action, target="b", payload={"task_id": "a"})
    idx = AuditIndex.from_log(log)
    assert idx.subjects() == ("a", "b")
    assert [s.action for s in idx.explain_task("a").steps] == [action]
    of_b = idx.explain_task("b")
    assert of_b.steps == () and "no records for 'b'" in of_b.gaps
    for name in ("a", "b"):
        assert [g for g in idx.explain_task(name).gaps
                if "filed under 'b'" in g], name


def test_no_kind_of_a_task_s_records_is_left_out():
    from agent_substrate.actions import OWNERS
    from agent_substrate.audit import _TASK_ACTIONS
    assert {a for a in OWNERS if a.startswith("task.")} == {
        a for a in _TASK_ACTIONS if a.startswith("task.")}
    assert _TASK_ACTIONS <= set(OWNERS)


def test_a_job_s_record_is_filed_under_the_job(tmp_path):
    """It names the task it is for, and is the queue's."""
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="scheduler", action="scheduler.transition",
               target="job-1", payload={"job_id": "job-1", "task_id": "a"})
    idx = AuditIndex.from_log(log)
    assert idx.subjects() == ("job-1",)
    assert not [g for g in idx.explain_task("job-1").gaps if "filed" in g]


# ---- a record that names nothing (AUD-367) ----------------------------------

#: What a name may be that is none.
NAMELESS = {"not-there": {}, "null": {"NAME": None}, "empty": {"NAME": ""}}


def _without(payload, name, instead) -> dict:
    return {**{k: v for k, v in payload.items() if k != name},
            **{name: v for v in instead.values()}}


@pytest.mark.parametrize("instead", NAMELESS.values(), ids=list(NAMELESS))
def test_records_that_name_no_task_make_no_complete_task(told, tmp_path,
                                                         instead):
    """The task ledger folds none of them, and both explained the task that
    they were filed under as a complete one and left it out of the sweep."""
    from agent_substrate.audit import _TASK_ACTIONS
    from agent_substrate.reconstruct import reconstruct_tasks
    task_id, records = told
    log = EventLog(tmp_path / "log.jsonl")
    nameless = 0
    for actor, action, target, p in records:
        if action in _TASK_ACTIONS:
            p, nameless = _without(p, "task_id", instead), nameless + 1
        log.append(actor=actor, action=action, target=target, payload=p)
    assert reconstruct_tasks(log).verified_ids() == ()
    idx = AuditIndex.from_log(log)
    exp = idx.explain_task(task_id)
    said = [g for g in exp.gaps if "its task_id names nothing" in g]
    assert len(said) == nameless > 10 and not exp.complete
    assert task_id in [e.subject for e in idx.audit_all()]


@pytest.mark.parametrize("instead", NAMELESS.values(), ids=list(NAMELESS))
def test_the_sweep_finds_a_task_that_no_record_names(tmp_path, instead):
    """The grant and the job of the task above name it as well. Of this one
    there is a record that does not, and no other."""
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="w", action="task.transition", target="t9",
               payload=_without({"task_id": "t9", "src": "LEASED",
                                 "dst": "EXECUTING"}, "task_id", instead))
    (exp,) = AuditIndex.from_log(log).audit_all()
    assert exp.subject == "t9" and not exp.complete


@pytest.mark.parametrize("instead", NAMELESS.values(), ids=list(NAMELESS))
def test_records_that_name_no_record_make_no_complete_one(tmp_path, instead):
    log, ev, store, Role, State = _authority_world(tmp_path)
    _promote(store, ev, Role, State, "r1")
    other = EventLog(tmp_path / "nameless.jsonl")
    for e in log.read():
        p = e.payload if not e.action.startswith("record.") else \
            _without(e.payload, "record_id", instead)
        other.append(actor=e.actor, action=e.action, target=e.target,
                     payload=p)
    assert AuditIndex.from_log(log).explain_record("r1").complete
    exp = AuditIndex.from_log(other).explain_record("r1")
    assert exp.outcome == "PROMOTED" and not exp.complete
    assert sum("its record_id names nothing" in g for g in exp.gaps) == 4


def test_a_name_of_another_kind_is_told_of_once(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="x", action="task.create", target="t",
               payload={"task_id": ["t"]})
    log.append(actor="x", action="policy.withdraw", target="p", payload={})
    idx = AuditIndex.from_log(log)
    assert list(idx.misread) == [0]
    (left,) = idx.misread[0]
    assert "is not text" in left


def test_control_a_claim_about_no_task_names_the_nothing_it_is_filed_under(
        tmp_path):
    from agent_substrate.agents import AgentDirectory, AgentRole, identity
    from agent_substrate.agents import PrincipalKind
    log = EventLog(tmp_path / "log.jsonl")
    d = AgentDirectory(log).load()
    d.register(identity(agent_id="a", instance_id="a",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.REVIEWER}), by="a")
    d.claim(claim_id="c", task_id="", subject="s", value_digest="a" * 64,
            by_instance="a", role=AgentRole.REVIEWER)
    assert log.read()[-1].target == ""
    assert AuditIndex.from_log(log).misread == {}


def test_audit_records_puts_the_holes_first(tmp_path):
    log, ev, store, Role, State = _authority_world(tmp_path)
    _promote(store, ev, Role, State, "a-clean")
    _promote(store, ev, Role, State, "z-broken", depends_on=("a-clean",))
    _revoke(store, ev, Role, State, "a-clean")

    results = AuditIndex.from_log(log).audit_records()
    assert [e.subject for e in results] == ["z-broken", "a-clean"]
    assert not results[0].complete and results[1].complete


def test_an_added_dependency_is_seen_too(tmp_path):
    """add_dependency writes a separate record; the audit must join it."""
    log, ev, store, Role, State = _authority_world(tmp_path)
    _promote(store, ev, Role, State, "base")
    _promote(store, ev, Role, State, "derived")
    store.add_dependency(record_id="derived", depends_on=("base",))
    _revoke(store, ev, Role, State, "base")
    exp = AuditIndex.from_log(log).explain_record("derived")
    assert any("withdrawn foundations" in g for g in exp.gaps), exp.gaps


# --- policy decisions: a query, not a chain ---------------------------------

def _policy_world(tmp_path):
    from agent_substrate.policy import (
        ANY, Effect, PolicyDocument, PolicyRequest, PolicyStore, Rule,
    )

    log = EventLog(tmp_path / "pol.jsonl")
    store = PolicyStore(log).load()
    doc = PolicyDocument(
        policy_id="p1", version=1, description="test",
        rules=(Rule(rule_id="deny-danger", effect=Effect.DENY,
                    actions=("delete",), subjects=(ANY,), roles=(ANY,),
                    resources=(ANY,), reason="deletion is never permitted"),
               Rule(rule_id="allow-read", effect=Effect.ALLOW,
                    actions=("read",), subjects=("alice",), roles=(ANY,),
                    resources=(ANY,), reason="alice may read")))
    store.publish(doc, actor="owner")
    return log, store, doc, PolicyRequest


def test_decisions_are_queryable_and_denials_are_recorded(tmp_path):
    """decide_and_record logs denials so this question has an answer.

    A control plane that records only what it permitted cannot answer 'what
    did this agent try', which is where an incident starts.
    """
    log, store, doc, PolicyRequest = _policy_world(tmp_path)
    store.decide_and_record(
        "p1", PolicyRequest(action="read", subject="alice", role="WORKER",
                            resource="doc-1"), actor="alice")
    store.decide_and_record(
        "p1", PolicyRequest(action="delete", subject="alice", role="WORKER",
                            resource="doc-1"), actor="alice")
    store.decide_and_record(
        "p1", PolicyRequest(action="read", subject="mallory", role="WORKER",
                            resource="doc-1"), actor="mallory")

    idx = AuditIndex.from_log(log)
    assert len(idx.decisions()) == 3
    denied = idx.denials()
    assert len(denied) == 2
    assert {d.detail["request"]["subject"] for d in denied} == \
        {"alice", "mallory"}
    assert any("deletion is never permitted" in d.summary for d in denied)
    assert any("no rule matched; the default is deny" in d.summary
               for d in denied)


def test_decision_filters_are_exact_and_conjunctive(tmp_path):
    log, store, doc, PolicyRequest = _policy_world(tmp_path)
    for subject in ("alice", "alicia"):
        store.decide_and_record(
            "p1", PolicyRequest(action="read", subject=subject, role="WORKER",
                                resource="doc-1"), actor=subject)

    idx = AuditIndex.from_log(log)
    # 'alice' must not match 'alicia': an auditor who half-matches a subject
    # gets a confident answer about the wrong principal.
    assert len(idx.decisions(subject="alice")) == 1
    assert idx.decisions(subject="alice")[0].detail["allowed"] is True
    assert len(idx.decisions(subject="alic")) == 0
    # Conjunctive: both must hold.
    assert len(idx.decisions(subject="alice", action="delete")) == 0
    assert len(idx.decisions(action="read")) == 2
    assert len(idx.decisions(policy_id="p1", allowed=False)) == 1
    assert len(idx.decisions(resource="doc-1")) == 2
    assert len(idx.decisions(resource="doc-2")) == 0


def test_denials_cannot_be_asked_for_allowed_decisions(tmp_path):
    """denials(allowed=True) must not quietly return permissions."""
    log, store, doc, PolicyRequest = _policy_world(tmp_path)
    store.decide_and_record(
        "p1", PolicyRequest(action="read", subject="alice", role="WORKER",
                            resource="doc-1"), actor="alice")
    idx = AuditIndex.from_log(log)
    assert idx.denials(allowed=True) == ()


def test_a_decision_is_joined_to_the_document_that_made_it(tmp_path):
    log, store, doc, PolicyRequest = _policy_world(tmp_path)
    d = store.decide_and_record(
        "p1", PolicyRequest(action="delete", subject="alice", role="WORKER",
                            resource="doc-1"), actor="alice")

    exp = AuditIndex.from_log(log).explain_decision(d.at_seq)
    assert exp.outcome == "DENY"
    assert exp.complete, exp.gaps
    assert [s.action for s in exp.steps] == ["policy.publish", "policy.decision"]
    assert doc.digest()[:12] in exp.steps[0].summary


def test_a_decision_citing_an_unpublished_policy_digest_is_a_gap(tmp_path):
    """Two documents with one id and version but different content.

    That is a tampering signature, and only the digest distinguishes them:
    the decision's own digest is stated over what the record now says.
    """
    from agent_substrate.canonical import digest

    log, store, doc, PolicyRequest = _policy_world(tmp_path)
    d = store.decide_and_record(
        "p1", PolicyRequest(action="delete", subject="alice", role="WORKER",
                            resource="doc-1"), actor="alice")
    # Rewrite the decision's cited digest, then rebuild a well-formed chain
    # so the LOG verifies and only the join is wrong.
    kept = [json.loads(line) for line in log.path.read_text().splitlines()]
    for rec in kept:
        if rec["action"] == "policy.decision":
            made = rec["payload"]["decision"]
            made["policy_digest"] = "f" * 64
            rec["payload"]["decision_digest"] = digest(
                {k: v for k, v in made.items() if k != "at_seq"})
    forged = EventLog(log.path.parent / "forged.jsonl")
    for rec in kept:
        forged.append(actor=rec["actor"], action=rec["action"],
                      target=rec["target"], payload=rec["payload"])

    exp = AuditIndex.from_log(forged).explain_decision(d.at_seq)
    assert not exp.complete
    (gap,) = exp.gaps
    assert "tampering signature" in gap


def test_a_decision_under_a_policy_this_log_never_published_is_a_gap(tmp_path):
    from agent_substrate.canonical import digest

    log = EventLog(tmp_path / "orphan.jsonl")
    made = {"allowed": True, "policy_id": "ghost", "version": 1,
            "policy_digest": "a" * 64, "rule_id": "r", "effect": "ALLOW",
            "request": {"subject": "a", "action": "read",
                        "resource": "doc-1"},
            "reason": "because"}
    ev = log.append(actor="a", action="policy.decision", target="doc-1",
                    payload={"decision": made, "decision_digest":
                             digest(made)})
    exp = AuditIndex.from_log(log).explain_decision(ev.seq)
    assert not exp.complete
    (gap,) = exp.gaps
    assert "never published" in gap


# ---- a decision is of the document in force, and what it gives (AUD-366) ----

def _ruled(tmp_path):
    """A policy with two versions, and a request that each decides."""
    from agent_substrate.policy import (Effect, PolicyRequest, document,
                                        rule)
    rules = [rule(rule_id="read-it", effect=Effect.ALLOW, actions=["read"],
                  subjects=["ann"], roles=["*"], resources=["x"],
                  obligations=["record_evidence"])]
    one = document(policy_id="p", version=1, rules=rules, not_after=200.0)
    two = document(policy_id="p", version=2, rules=[rule(
        rule_id="nobody", effect=Effect.DENY, actions=["*"], subjects=["*"],
        roles=["*"], resources=["*"])])

    def ask(subject="ann", resource="x"):
        return PolicyRequest(action="read", subject=subject, role="A",
                             resource=resource)
    return EventLog(tmp_path / "log.jsonl"), one, two, ask


def _published(log, doc, at=1.0):
    log.append(actor="owner", action="policy.publish", target=doc.policy_id,
               payload={"document": doc.body(), "policy_digest":
                        doc.digest()}, wall_time=at)


def _decided(log, doc, req, at=2.0, **over) -> int:
    from agent_substrate.canonical import digest
    made = {**doc.evaluate(req).to_record(), **over}
    return log.append(
        actor="gate", action="policy.decision", target="p", wall_time=at,
        payload={"decision": made, "decision_digest": digest(
            {k: v for k, v in made.items() if k != "at_seq"})}).seq


def _an_allow_no_rule_gives(log, one, two, ask):
    _published(log, one)
    return _decided(log, one, ask("mallory", "everything"), allowed=True,
                    effect="ALLOW", rule_id="read-it")


def _an_allow_with_no_condition(log, one, two, ask):
    _published(log, one)
    return _decided(log, one, ask(), obligations=[])


def _words_that_the_rule_has_not(log, one, two, ask):
    _published(log, one)
    return _decided(log, one, ask(), reason="the owner said so")


def _under_the_version_before(log, one, two, ask):
    _published(log, one)
    _published(log, two)
    return _decided(log, one, ask())


def _under_one_published_afterwards(log, one, two, ask):
    seq = _decided(log, one, ask())
    _published(log, one)
    return seq


def _under_one_that_had_ended(log, one, two, ask):
    _published(log, one)
    return _decided(log, one, ask(), at=201.0)


def _under_one_that_skips_a_version(log, one, two, ask):
    _published(log, two)
    return _decided(log, two, ask())


@pytest.mark.parametrize("forge, why", [
    (_an_allow_no_rule_gives, "the rules give (False, 'DENY', None, [])"),
    (_an_allow_with_no_condition, "the rules give (True, 'ALLOW', "
                                  "'read-it', ['record_evidence'])"),
    (_words_that_the_rule_has_not, "says in ['reason'] what the rules do "
                                   "not"),
    (_under_the_version_before, "other than the version in force"),
    (_under_one_published_afterwards, "which nothing published"),
    (_under_one_that_had_ended, "expired at 200.0"),
    (_under_one_that_skips_a_version, "its versions run from 1"),
], ids=["no-rule-gives-it", "without-its-condition", "in-other-words",
        "of-the-version-before", "of-one-published-afterwards",
        "of-one-that-had-ended", "of-one-that-skips-a-version"])
def test_a_decision_is_what_the_document_in_force_gives(tmp_path, forge, why):
    """Each of these was explained as complete: the document that it cites is
    published in the log, and both digests are right. The policy store
    refuses every one of these histories."""
    from agent_substrate.policy import PolicyError, PolicyStore
    log, one, two, ask = _ruled(tmp_path)
    seq = forge(log, one, two, ask)
    with pytest.raises(PolicyError):
        PolicyStore(log).load()
    exp = AuditIndex.from_log(log).explain_decision(seq)
    assert not exp.complete
    assert all(g.startswith("the second reader: seq ") for g in exp.gaps)
    assert why in " ".join(exp.gaps)


def test_control_a_decision_under_the_version_in_force_then_is_complete(
        tmp_path):
    """Before the next version, after it, and at the last moment of one."""
    from agent_substrate.policy import PolicyStore
    log, one, two, ask = _ruled(tmp_path)
    _published(log, one)
    first = [_decided(log, one, ask(), at=200.0),
             _decided(log, one, ask("mallory"), at=200.0)]
    _published(log, two, at=200.0)
    then = _decided(log, two, ask(), at=201.0)
    PolicyStore(log).load()
    idx = AuditIndex.from_log(log)
    assert [idx.explain_decision(s).outcome for s in (*first, then)] == [
        "ALLOW", "DENY", "DENY"]
    for seq in (*first, then):
        exp = idx.explain_decision(seq)
        assert exp.complete and len(exp.steps) == 2, exp.gaps


def test_a_decision_that_the_second_reader_did_not_come_to(tmp_path,
                                                          monkeypatch):
    """It stops at a history of records it cannot read, and has then found
    nothing wrong with what comes after."""
    import agent_substrate.reconstruct as rc
    monkeypatch.setattr(rc, "_UNREADABLE_LIMIT", 0)
    log, one, _two, ask = _ruled(tmp_path)
    _published(log, one)
    seen = _decided(log, one, ask())
    log.append(actor="x", action="agent.retire", target="a", wall_time=2.0,
               payload={"instance_id": ["a"]})
    unseen = _decided(log, one, ask())
    idx = AuditIndex.from_log(log)
    assert idx.explain_decision(seen).complete
    assert idx.explain_decision(unseen).gaps == (
        f"the second reader: seq {unseen}: this decision was not come to",)


def test_a_part_of_a_history_is_not_given_to_the_second_reader(tmp_path):
    """It holds a version to have come after the one before, which a window
    left out. That it is a window is what the explanation says."""
    log, one, two, ask = _ruled(tmp_path)
    _published(log, one)
    _published(log, two)
    seq = _decided(log, two, ask())
    exp = AuditIndex.from_log(log, since_seq=1).explain_decision(seq)
    (gap,) = exp.gaps
    assert "this index covers seq 1..end only" in gap


def test_an_absent_decision_is_reported_not_invented(tmp_path):
    log, store, doc, PolicyRequest = _policy_world(tmp_path)
    for seq in (9999, 0):               # nowhere, and at the publication
        exp = AuditIndex.from_log(log).explain_decision(seq)
        assert exp.outcome == "UNKNOWN" and not exp.complete
        assert exp.steps == ()
        assert exp.gaps == (f"no policy decision at seq {seq}",)


def test_a_withdrawal_says_nothing_of_a_decision_it_does_not_reach(tmp_path):
    """AUD-410. A policy withdrawn afterwards had decided, and another
    policy's withdrawal is not this one's."""
    from dataclasses import replace
    log, store, doc, PolicyRequest = _policy_world(tmp_path)
    store.publish(replace(doc, policy_id="p2"), actor="owner")
    store.withdraw("p2", actor="owner", reason="never used")
    store.decide_and_record(
        "p1", PolicyRequest(action="read", subject="alice", role="WORKER",
                            resource="doc-1"), actor="alice")
    store.withdraw("p1", actor="owner", reason="replaced")
    idx = AuditIndex.from_log(log)
    (made,) = idx.decisions()
    exp = idx.explain_decision(made.seq)
    assert exp.outcome == "ALLOW" and exp.complete, exp.gaps


def test_policy_versions_are_read_from_the_log_not_the_projection(tmp_path):
    """The auditor must not depend on the code whose decision is in question."""
    from agent_substrate.policy import ANY, Effect, PolicyDocument, Rule

    log, store, doc, PolicyRequest = _policy_world(tmp_path)
    v2 = PolicyDocument(
        policy_id="p1", version=2, description="tightened",
        rules=(Rule(rule_id="deny-all", effect=Effect.DENY, actions=(ANY,),
                    subjects=(ANY,), roles=(ANY,), resources=(ANY,)),))
    store.publish(v2, actor="owner")

    versions = AuditIndex.from_log(log).policy_versions("p1")
    assert [v for _, v, _ in versions] == [1, 2]
    assert [dg for _, _, dg in versions] == [doc.digest(), v2.digest()]
    assert AuditIndex.from_log(log).policy_versions("other") == ()


def test_the_governed_run_records_the_decision_that_permitted_it(gov):
    """The query must work on the production history, not only a fixture."""
    run = _run(gov)
    idx = AuditIndex.from_log(gov.log)
    allowed = idx.decisions(allowed=True)
    assert allowed, "the governed run recorded no permitting decision"
    assert any(d.detail["policy_digest"] == run.policy_digest
               for d in allowed), (
        "no recorded decision matches the policy digest the run reports")
    seq = next(d.seq for d in allowed
               if d.detail["policy_digest"] == run.policy_digest)
    exp = idx.explain_decision(seq)
    assert exp.outcome == "ALLOW" and exp.complete, exp.gaps


# --- the audit's own executor question --------------------------------------
#
# _gaps checks that the executor and the verifier are not the same actor. The
# state machine forbids it, so this check exists for exactly one case: a log
# that did NOT go through the gate. It read the executor from
# ``detail["executed_by"]`` -- the forger's own field -- so the check asked
# the attacker whether the attack happened, and was told no.

def _self_verified_log(tmp_path, *, executed_by=None):
    """One actor executes and verifies. Optionally naming someone else."""
    from agent_substrate.canonical import digest_bytes

    log = EventLog(tmp_path / "log.jsonl")
    tid, dg = "t-self", digest_bytes(b"r")
    log.append(actor="mallory", action="task.create", target=tid,
               payload={"task_id": tid, "tool_id": "probe",
                        "submitter": "mallory", "inputs_digest": dg})
    log.append(actor="mallory", action="task.execution", target=tid,
               payload={"task_id": tid, "result_digest": dg,
                        "outcome": "COMPLETED", "tool_id": "probe"})
    completed = {"task_id": tid, "src": "EXECUTING", "dst": "COMPLETED",
                 "role": "WORKER", "result_digest": dg}
    if executed_by is not None:
        completed["executed_by"] = executed_by
    log.append(actor="mallory", action="task.transition", target=tid,
               payload=completed)
    log.append(actor="mallory", action="task.transition", target=tid,
               payload={"task_id": tid, "src": "COMPLETED",
                        "dst": "VERIFIED", "role": "VERIFIER"})
    return log, tid


def test_the_audit_reports_self_verification_it_can_see(tmp_path):
    """The baseline: no claim in the payload, and the gap is reported."""
    log, tid = _self_verified_log(tmp_path)
    gaps = AuditIndex.from_log(log).explain_task(tid).gaps
    assert any("executor and verifier are both 'mallory'" in g
               for g in gaps), gaps


def test_a_payload_naming_a_ghost_does_not_silence_that_report(tmp_path):
    """THE DEFECT. Same history, one extra string, and the gap disappeared.

    An auditor reading this output would have seen a clean separation of
    duties over a log in which one actor did both jobs. That is worse than
    no audit: it converts "nobody checked" into "checked and fine".
    """
    log, tid = _self_verified_log(tmp_path, executed_by="a-ghost")
    gaps = AuditIndex.from_log(log).explain_task(tid).gaps
    assert any("executor and verifier are both 'mallory'" in g
               for g in gaps), gaps
    assert any("renames one is choosing its own verifier" in g
               for g in gaps), gaps


def test_the_audit_takes_the_executor_from_the_execution_record(tmp_path):
    """Stated as the property, so it survives a rewrite of the check above."""
    from agent_substrate.canonical import digest_bytes

    log = EventLog(tmp_path / "log.jsonl")
    tid, dg = "t-two", digest_bytes(b"r")
    log.append(actor="alice", action="task.create", target=tid,
               payload={"task_id": tid, "tool_id": "probe",
                        "submitter": "alice", "inputs_digest": dg})
    log.append(actor="worker-a", action="task.execution", target=tid,
               payload={"task_id": tid, "result_digest": dg,
                        "outcome": "COMPLETED", "tool_id": "probe"})
    log.append(actor="worker-a", action="task.transition", target=tid,
               payload={"task_id": tid, "src": "EXECUTING",
                        "dst": "COMPLETED", "role": "WORKER",
                        "executed_by": "worker-a", "result_digest": dg})
    log.append(actor="verifier-b", action="task.transition", target=tid,
               payload={"task_id": tid, "src": "COMPLETED",
                        "dst": "VERIFIED", "role": "VERIFIER"})
    gaps = AuditIndex.from_log(log).explain_task(tid).gaps
    assert not any("executor and verifier" in g for g in gaps), gaps
    assert not any("choosing its own verifier" in g for g in gaps), gaps


def test_the_execution_step_detail_never_carries_an_executor_claim():
    """WHY the line above it is safe, pinned rather than assumed.

    ``_gaps`` takes the executor from the task.execution step's ACTOR. A
    mutation that made it prefer ``s.detail.get("executed_by")`` survived
    every test in this file -- not because nothing checks the property, but
    because that step's ``detail`` is built from a fixed key list which does
    not contain "executed_by", so the mutated expression could not differ.

    That is a fragile reason to be safe: it holds only while nobody adds the
    key. If somebody does, the payload becomes readable at exactly the point
    the audit must not read one, and no test would have noticed. So the key
    list is the thing asserted.
    """
    import ast

    src = (ROOT / "agent_substrate" / "audit.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "explain_task")

    # The dict comprehension guarded by `ev.action == "task.execution"`.
    keys = None
    for node in ast.walk(fn):
        if not isinstance(node, ast.Compare):
            continue
        if not (isinstance(node.left, ast.Attribute)
                and node.left.attr == "action"):
            continue
        cmp = node.comparators[0]
        if not (isinstance(cmp, ast.Constant) and cmp.value == "task.execution"):
            continue
        branch = next(n for n in ast.walk(fn)
                      if isinstance(n, ast.If) and n.test is node)
        for sub in ast.walk(branch):
            if isinstance(sub, ast.Tuple) and all(
                    isinstance(e, ast.Constant) for e in sub.elts):
                cand = [e.value for e in sub.elts]
                if "tool_id" in cand:
                    keys = cand
    assert keys is not None, "could not find the execution step's key list"
    assert "executed_by" not in keys, (
        "the execution step's detail now carries an executed_by claim; the "
        "audit reads the executor from the record's ACTOR and a payload "
        "field beside it is exactly what that check must not consult")


# ==========================================================================
# RANGE, CROSS-TASK AND WINDOWED QUERIES; METRICS AND A STRUCTURED SINK
#
# THE GAPS THESE CLOSE, stated as they were found:
#
#     "no time-range queries; the index is position-ordered"
#     "no cross-task queries beyond trace_artifact"
#     "the index is built in memory from the whole log; there is no
#      incremental or windowed mode"
#     "no structured emission to an external sink; the log is the only sink"
#     "no metrics and no sampling"
# ==========================================================================

def _busy_log(tmp_path, n=9):
    log = EventLog(tmp_path / "busy.jsonl")
    for i in range(n):
        log.append(actor=f"a{i % 3}", action="record.create", target=f"r{i}",
                   payload={"record_id": f"r{i}", "state": "DRAFT",
                            "title": "x", "kind": "note",
                            "task_id": f"t{i % 2}", "tool_id": f"tool-{i % 2}"})
    return log


def test_a_position_range_returns_exactly_that_range(tmp_path):
    idx = AuditIndex.from_log(_busy_log(tmp_path))
    assert [s.seq for s in idx.between_seq(2, 5)] == [2, 3, 4, 5]
    assert idx.between_seq(4, 4) and len(idx.between_seq(4, 4)) == 1


def test_a_backwards_range_is_refused(tmp_path):
    idx = AuditIndex.from_log(_busy_log(tmp_path))
    with pytest.raises(ValueError):
        idx.between_seq(5, 2)
    with pytest.raises(ValueError):
        idx.between_wall(500.0, 100.0)


def test_a_wall_clock_range_finds_a_region(tmp_path):
    """Both ends included, and nothing outside them."""
    log = EventLog(tmp_path / "timed.jsonl")
    for i in range(9):
        log.append(actor="a", action="record.create", target=f"r{i}",
                   payload={"record_id": f"r{i}"}, wall_time=100.0 + i)
    idx = AuditIndex.from_log(log)
    assert [s.seq for s in idx.between_wall(102.0, 105.0)] == [2, 3, 4, 5]
    assert len(idx.between_wall(100.0, 108.0)) == 9
    assert idx.between_wall(0.0, 1.0) == ()


def test_a_windowed_index_holds_only_the_window(tmp_path):
    log = _busy_log(tmp_path)
    win = AuditIndex.from_log(log, since_seq=3, until_seq=6)
    assert [ev.seq for ev in win.events] == [3, 4, 5, 6]
    assert win.window == (3, 6)


def test_a_windowed_index_says_that_it_is_one(tmp_path):
    """An audit that quietly answers about a slice is worse than one that
    refuses, because the reader cannot tell."""
    log = _busy_log(tmp_path)
    assert AuditIndex.from_log(log).window_note() == ""
    note = AuditIndex.from_log(log, since_seq=2).window_note()
    assert "covers seq 2" in note
    assert "were not read" in note


def test_an_explanation_from_a_window_is_not_complete(gov, tmp_path):
    """Of a task, a record and a decision, and of one the window does not
    hold: what lies outside was not read, so nothing says that no link is
    missing (AUD-287). A withdrawal after the window was one of those."""
    records, ev, store, Role, State = _authority_world(tmp_path)
    _promote(store, ev, Role, State, "r1")
    decisions, store, _, PolicyRequest = _policy_world(tmp_path)
    made = store.decide_and_record(
        "p1", PolicyRequest(action="read", subject="alice", role="WORKER",
                            resource="doc-1"), actor="alice")
    for log, how, subject in (
            (gov.log, "explain_task", _run(gov).task_id),
            (records, "explain_record", "r1"),
            (decisions, "explain_decision", made.at_seq)):
        head = log.read()[-1].seq
        whole = getattr(AuditIndex.from_log(log), how)(subject)
        assert whole.complete, whole.gaps
        for since, until in ((0, head), (0, None), (None, head)):
            said = getattr(AuditIndex.from_log(
                log, since_seq=since, until_seq=until), how)(subject)
            assert said.steps == whole.steps and not said.complete
            (gap,) = said.gaps
            assert "were not read" in gap
        absent = getattr(AuditIndex.from_log(log, since_seq=head + 1), how)(
            subject)
        assert absent.outcome == "UNKNOWN" and len(absent.gaps) == 2
        assert "were not read" in absent.gaps[-1]


def test_a_window_still_verifies_the_whole_chain(tmp_path):
    """A window narrows what the index HOLDS, never what is checked.

    Skipping verification to save time would make the window a way to audit
    a rewritten history cheaply, which is the opposite of the point.
    """
    log = _busy_log(tmp_path)
    raw = log.path.read_text(encoding="utf-8").splitlines()
    raw[0] = raw[0].replace('"r0"', '"TAMPERED"')
    log.path.write_text("\n".join(raw) + "\n", encoding="utf-8")

    with pytest.raises(ChainBroken, match="seq 0: .*record was altered"):
        AuditIndex.from_log(log, since_seq=5)


def test_an_empty_window_is_refused(tmp_path):
    log = _busy_log(tmp_path)
    with pytest.raises(ValueError) as exc:
        AuditIndex.from_log(log, since_seq=6, until_seq=2)
    assert "nothing happened" in str(exc.value)


def test_cross_task_queries_answer_without_the_caller_assembling_them(
        tmp_path):
    idx = AuditIndex.from_log(_busy_log(tmp_path))

    touched = dict(idx.tasks_touched_by("a0"))
    assert set(touched) == {"t0", "t1"}
    assert touched["t0"] == ("record.create",)
    # and none of these records says that a tool was run
    assert idx.tool_uses("tool-1") == ()


# ---- what was done, and not what was only provided for (AUD-368) -------------

TOOL = "stage10.emit_artifact"


def _again(told, tmp_path, *, over=lambda action, p: p, before=(), after=()):
    """The governed run's history again, each record as ``over`` has it, with
    ``before`` just before its work began and ``after`` at the end."""
    log = EventLog(tmp_path / "again.jsonl")
    for actor, action, target, p in told[1]:
        for b in before if (action, p.get("dst")) == (
                "task.transition", "EXECUTING") else ():
            log.append(**b)
        if _to_run_it(action, p):
            p = {**p, "capability_id": "cap-run"}
        log.append(actor=actor, action=action, target=target,
                   payload=over(action, p))
    for a in after:
        log.append(**a)
    return AuditIndex.from_log(log)


def _at(idx, action) -> tuple:
    return tuple(e.seq for e in idx.events if e.action == action)


def _granted_to(idx, who, action) -> str:
    (cap,) = [e.payload["capability_id"] for e in idx.events
              if e.action == "capability.issue"
              and (e.payload["subject"], e.payload["action"]) == (who, action)]
    return cap


def test_a_grant_was_used_for_what_was_done_under_it(told, tmp_path):
    """Each query was answered with the grant's own record: the run that the
    first let happen was not there, and a grant nobody used was used for
    the task that it names."""
    unused = _parent(told, capability_id="cap-unused", tool_id="another")
    idx = _again(told, tmp_path, before=[unused], after=[_revoked()])
    task = told[0]
    assert idx.tasks_using_capability("cap-run") == (
        (task, _at(idx, "task.execution")),)
    assert idx.tasks_using_capability(_granted_to(
        idx, VERIFIER_ID, "EXECUTE_TOOL")) == (
            (task, _at(idx, "task.reexecution")),)
    reads = _at(idx, "file.read")
    assert reads and idx.tasks_using_capability(_granted_to(
        idx, VERIFIER_ID, "READ_PATHS")) == ((task, reads),)
    assert idx.tasks_using_capability("cap-unused") == ()
    assert idx.tasks_using_capability("cap-nobody-issued") == ()


def test_a_read_of_no_task_is_told_by_what_it_is_filed_under(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="v", action="file.read", target="docs/x.md", payload={
        "capability_id": "c", "allowed": True, "request": {"task_id": ""}})
    assert AuditIndex.from_log(log).tasks_using_capability("c") == (
        ("docs/x.md", (0,)),)


def test_a_run_is_under_the_last_grant_its_runner_had_for_it(told, tmp_path):
    def later(**over):
        return _parent(told, capability_id="cap-later",
                       **{"subject": WORKER_ID, **over})
    idx = _again(told, tmp_path / "later", before=[later()])
    assert idx.tasks_using_capability("cap-run") == ()
    assert idx.tasks_using_capability("cap-later") == (
        (told[0], _at(idx, "task.execution")),)
    for n, over in enumerate(({"subject": "s"}, {"tool_id": "another"},
                              {"task_id": "another"},
                              {"action": "READ_PATHS"})):
        idx = _again(told, tmp_path / str(n), before=[later(**over)])
        assert idx.tasks_using_capability("cap-later") == (), over
        assert idx.tasks_using_capability("cap-run") == (
            (told[0], _at(idx, "task.execution")),), over


@pytest.mark.parametrize("action, over", [
    ("task.execution", {"outcome": "DENIED"}),
    ("file.read", {"allowed": False})], ids=["a-run", "a-read"])
def test_what_a_grant_did_not_let_happen_is_no_use_of_it(told, tmp_path,
                                                         action, over):
    idx = _again(told, tmp_path, over=lambda a, p: {
        **p, **over} if a == action else p)
    cap = "cap-run" if action == "task.execution" else _granted_to(
        idx, VERIFIER_ID, "READ_PATHS")
    assert idx.tasks_using_capability(cap) == ()


def test_an_undo_is_a_run_of_the_tool_that_undoes(told, tmp_path):
    undo = dict(actor=WORKER_ID, action="task.compensation", target=told[0],
                payload={"task_id": told[0], "compensated_tool": TOOL,
                         "compensating_tool": "undo", "outcome": "FAILED"})
    grant = _parent(told, capability_id="cap-undo", subject=WORKER_ID,
                    tool_id="undo")
    idx = _again(told, tmp_path, after=[grant, undo])
    assert idx.tasks_using_capability("cap-undo") == (
        (told[0], _at(idx, "task.compensation")),)
    (step,) = idx.tool_uses("undo")
    assert (step.seq,) == _at(idx, "task.compensation")
    assert step.summary == f"task.compensation of undo on {told[0]} -> FAILED"
    assert "task.compensation" not in [s.action for s in idx.tool_uses(TOOL)]


def test_the_executions_of_a_tool_are_its_executions(told, tmp_path):
    """The task made for it, the grant to run it and the key bound to it
    were three more."""
    idx = _again(told, tmp_path)
    uses = idx.tool_uses(TOOL)
    assert [s.action for s in uses] == ["task.execution", "task.reexecution"]
    assert [s.summary for s in uses] == [
        f"task.execution of {TOOL} on {told[0]} -> COMPLETED",
        f"task.reexecution of {TOOL} on {told[0]}"]
    assert idx.tool_uses("no-such-tool") == ()


def test_an_actor_touched_tasks_and_nothing_else_that_a_record_is_of(
        told, tmp_path):
    """A policy, a party and the history itself were listed as tasks. A read
    names its task in its request, and a job in the job."""
    idx = _again(told, tmp_path, after=[
        dict(actor="q", action="scheduler.enqueue", target="job-1",
             payload={"job": {"job_id": "job-1", "task_id": told[0]}}),
        dict(actor="q", action="scheduler.enqueue", target="job-2",
             payload={"job": {"job_id": "job-2", "task_id": ["t"]}}),
        dict(actor="q", action="scheduler.enqueue", target="job-3",
             payload={"job": {"job_id": "job-3", "task_id": ""}})])
    assert {t for a in idx.actors() for t, _ in idx.tasks_touched_by(a)} == {
        told[0]}
    assert "file.read" in dict(idx.tasks_touched_by(VERIFIER_ID))[told[0]]
    (gate,) = {e.actor for e in idx.events if e.action == "policy.decision"}
    assert "policy.decision" in dict(idx.tasks_touched_by(gate))[told[0]]
    assert dict(idx.tasks_touched_by("q")) == {
        told[0]: ("scheduler.enqueue",)}
    by = {e.actor for e in idx.events if e.action == "policy.publish"}
    assert by and all("policy.publish" not in acts for a in by
                      for _t, acts in idx.tasks_touched_by(a))


def test_a_record_of_a_task_that_names_none_touched_what_it_is_filed_under(
        tmp_path):
    """As its explanation has it, which calls it a hole."""
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="q", action="task.create", target="t", payload={})
    assert AuditIndex.from_log(log).tasks_touched_by("q") == (
        ("t", ("task.create",)),)


def test_what_was_refused_is_counted_wherever_a_record_says_so(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    for action, payload in (
            ("policy.decision", {"decision": {"allowed": False}}),
            ("policy.decision", {"decision": {"allowed": True}}),
            ("network.request", {"task_id": "t", "allowed": False,
                                 "decision": {"allowed": False}}),
            ("file.read", {"allowed": False}),
            ("file.read", {"allowed": True}),
            ("task.separate_verification", {"task_id": "t", "ok": False}),
            ("task.separate_verification", {"task_id": "t", "ok": True})):
        log.append(actor="x", action=action, target="t", payload=payload)
    m = AuditIndex.from_log(log).metrics()
    assert (m["policy_denials"], m["recorded_refusals"]) == (1, 3)


def test_metrics_are_derived_from_the_log_not_counted_alongside_it(tmp_path):
    """A counter kept beside the log drifts on a crash and disagrees with
    the history without anything noticing."""
    log = _busy_log(tmp_path)
    idx = AuditIndex.from_log(log)
    m = idx.metrics()

    assert m["events"] == 9
    assert m["distinct_actors"] == 3
    assert m["actions"]["record.create"] == 9
    assert m["window"] is None

    # Same bytes, second reading: a metric and an explanation cannot tell
    # different stories, because both are folds of the same events.
    assert AuditIndex.from_log(log).metrics() == m


def test_metrics_over_a_window_say_so(tmp_path):
    win = AuditIndex.from_log(_busy_log(tmp_path), since_seq=4)
    assert win.metrics()["window"] == [4, None]


def test_the_sink_receives_every_event(tmp_path):
    import io
    idx = AuditIndex.from_log(_busy_log(tmp_path))
    buf = io.StringIO()
    assert idx.emit(buf) == 9
    lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
    assert len(lines) == 9
    assert json.loads(lines[0])["seq"] == 0


def test_the_sink_redacts_on_the_way_out(tmp_path):
    """The second line of defence, and the one that costs least to keep."""
    import io
    log = EventLog(tmp_path / "s.jsonl")
    log.append(actor="a", action="record.create", target="r",
               payload={"record_id": "r", "state": "DRAFT", "title": "x",
                        "kind": "note", "api_token": "hunter2-and-then-some"})
    buf = io.StringIO()
    AuditIndex.from_log(log).emit(buf)
    assert "hunter2-and-then-some" not in buf.getvalue()
    assert "[REDACTED]" in buf.getvalue()


def test_a_sink_is_given_no_value_the_redactor_knows(tmp_path):
    """In whatever part of a record it is: the payload alone was asked. And
    the net of key names is still there, for what no redactor knows."""
    import io

    from agent_substrate.secrets import Redactor
    value = "a-value-nobody-named"
    log = EventLog(tmp_path / "s.jsonl")
    log.append(actor=f"key={value}", action="file.read", target=f"in/{value}",
               payload={"path": f"in/{value}", "api_token": "hunter2"})
    buf = io.StringIO()
    AuditIndex.from_log(log).emit(buf, redactor=Redactor({"k": value}))
    out = json.loads(buf.getvalue())
    assert value not in buf.getvalue() and "hunter2" not in buf.getvalue()
    assert out["target"] == "in/<redacted:k>" == out["payload"]["path"]
    assert out["actor"] == "key=<redacted:k>" and out["seq"] == 0


def test_a_sink_that_cannot_be_written_to_is_refused(tmp_path):
    idx = AuditIndex.from_log(_busy_log(tmp_path))
    with pytest.raises(TypeError) as exc:
        idx.emit(object())
    assert "write() method" in str(exc.value)


def test_emitting_appends_nothing_to_the_log(tmp_path):
    """Querying must not mutate authority state."""
    import io
    log = _busy_log(tmp_path)
    before = log.verify().head_seq
    AuditIndex.from_log(log).emit(io.StringIO())
    AuditIndex.from_log(log).metrics()
    assert log.verify().head_seq == before
