"""An execution record is accepted only where the lifecycle has a place for it.

The record is what establishes WHO RAN a task, and the executor is what
verification must differ from. Every reader folded it wherever it appeared:
appended after the verdict it renamed the executor of work already judged,
and the production projection and the independent reconstruction agreed with
each other about the renamed one -- a shared defect, which a differential
comparison cannot see. The auditor had it too, in its separation-of-duties
check.

The governed runner writes the record at exactly one point: in EXECUTING, by
the worker holding the lease, between the tool's run and its outcome. So the
rule each reader states is that, and nothing wider: the production projection
refuses (``tasks.check_execution``), the reconstruction restates it and
records the refusal, the auditor reports it as a gap and judges the executor
as of the verdict.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate.agents import (  # noqa: E402
    BOOTSTRAP, AgentDirectory, AgentRole, PrincipalKind, identity,
)
from agent_substrate.audit import AuditIndex  # noqa: E402
from agent_substrate.canonical import digest, digest_bytes  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.governed_tasks import (  # noqa: E402
    ACT_EXECUTION, ACT_TASK_TRANSITION, SUBMITTER_ID, VERIFIER_ID, WORKER_ID,
    GovernedTasks,
)
from agent_substrate.reconstruct import (  # noqa: E402
    compare_tasks, reconstruct_tasks,
)
from agent_substrate.tasks import TaskTransitionError  # noqa: E402

WS = "verification/stage10/_pytest_execution_phase"
TOOL = "probe"


def run_record(task_id: str, tool_id: str, outcome: str = "COMPLETED",
               **said) -> dict:
    """What a worker records of a run, as far as any reader asks of it: the
    tool, how it ended, and the digest of all of that."""
    body = {"tool_id": tool_id, "outcome": outcome,
            "exit_status": 0 if outcome == "COMPLETED" else 1, **said}
    return {"task_id": task_id, "result_digest": digest(body), **body}


@pytest.fixture
def gov(request):
    name = request.node.name.replace("/", "_").replace("[", "_")[:60]
    name = name.replace("]", "")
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
    if (ROOT / WS).exists() and not any((ROOT / WS).iterdir()):
        (ROOT / WS).rmdir()


def _run(gov):
    return gov.run(tool_id="stage10.emit_artifact",
                   inputs={"out_dir": gov.out_rel, "name": "a.json",
                           "payload": {"v": 1}},
                   submitter=SUBMITTER_ID, worker=WORKER_ID,
                   verifier=VERIFIER_ID)


def _execution(gov, task_id: str):
    (ev,) = [e for e in gov.log.read_verified()[1]
             if e.action == ACT_EXECUTION and e.payload["task_id"] == task_id]
    return ev


# ---- the control: where the governed runner writes it ----------------------

def test_the_governed_runner_writes_it_in_executing_by_the_lease_holder(gov):
    run = _run(gov)
    events = gov.log.read_verified()[1]
    ex = _execution(gov, run.task_id)
    moves = [e for e in events if e.action == ACT_TASK_TRANSITION
             and e.payload["task_id"] == run.task_id]
    before = [e for e in moves if e.seq < ex.seq][-1]
    after = [e for e in moves if e.seq > ex.seq][0]
    assert before.payload["dst"] == "EXECUTING"
    assert after.payload["src"] == "EXECUTING"
    assert ex.actor == WORKER_ID == before.actor
    recon = reconstruct_tasks(gov.log)
    assert not recon.unauthorized and not recon.anomalies
    assert compare_tasks(gov.projection(), recon) == ()
    gaps = AuditIndex.from_log(gov.log).explain_task(run.task_id).gaps
    assert not any("execution record by" in g for g in gaps), gaps


# ---- after the verdict ------------------------------------------------------

@pytest.mark.parametrize("actor", [VERIFIER_ID, "mallory", WORKER_ID])
def test_an_execution_record_after_the_verdict_is_refused(gov, actor):
    """The forgery the rule exists for. By the verifier it would make the
    verdict look self-verified after the fact; by a stranger it names an
    executor nobody leased the work to; by the real worker it is a second
    run of work already judged. Refused by every reader, and the executor
    stays who ran it."""
    run = _run(gov)
    genuine = _execution(gov, run.task_id)
    gov.log.append(actor=actor, action=ACT_EXECUTION, target=run.task_id,
                   payload=dict(genuine.payload))

    with pytest.raises(TaskTransitionError, match="while it is VERIFIED"):
        gov.projection()

    recon = reconstruct_tasks(gov.log)
    assert any("execution record while VERIFIED" in u
               for u in recon.unauthorized), recon.unauthorized
    task = recon.tasks[run.task_id]
    assert task["executed_by"] == WORKER_ID
    assert task["executions"] == [(genuine.seq, WORKER_ID)]
    assert task["state"] == "VERIFIED"

    gaps = AuditIndex.from_log(gov.log).explain_task(run.task_id).gaps
    assert any(f"execution record by {actor!r}" in g and "'VERIFIED'" in g
               for g in gaps), gaps


# ---- hand-built lifecycles: the other phases, and the holder ---------------

def _lifecycle(tmp_path, *, execution_at: str, executor: str = "w",
               verifier: str = "v", late: str | None = None):
    """A task walked through the governed lifecycle by hand, with the
    execution record placed at ``execution_at`` (the state the task is in
    when it is appended) and written by ``executor``; ``late`` appends a
    second one, after the verdict, by that actor."""
    log = EventLog(tmp_path / "log.jsonl")
    tid, dg = "t-phase", digest_bytes(b"r")
    ran = run_record(tid, TOOL)

    def tr(src, dst, role, actor, **extra):
        payload = {"task_id": tid, "src": src, "dst": dst, "role": role}
        payload.update(extra)
        log.append(actor=actor, action=ACT_TASK_TRANSITION, target=tid,
                   payload=payload)

    def execution(actor):
        log.append(actor=actor, action=ACT_EXECUTION, target=tid,
                   payload=ran)

    log.append(actor="alice", action="task.create", target=tid,
               payload={"task_id": tid, "tool_id": TOOL,
                        "submitter": "alice", "inputs_digest": dg})
    tr("CREATED", "VALIDATED", "SUBMITTER", "alice")
    tr("VALIDATED", "QUEUED", "SCHEDULER", "sched")
    if execution_at == "QUEUED":
        execution(executor)
    tr("QUEUED", "LEASED", "WORKER", "w",
       lease={"lease_id": "L1", "holder": "w", "granted_seq": 3,
              "expires_after_seq": 9999})
    if execution_at == "LEASED":
        execution(executor)
    tr("LEASED", "EXECUTING", "WORKER", "w", lease_id="L1")
    if execution_at in ("EXECUTING", "COMPLETED"):
        # with none recorded here there is nothing to complete (AUD-321), and
        # one recorded after is a second
        execution(executor)
    tr("EXECUTING", "COMPLETED", "WORKER", "w", lease_id="L1",
       result_digest=ran["result_digest"])
    if execution_at == "COMPLETED":
        execution(executor)
    tr("COMPLETED", "VERIFIED", "VERIFIER", verifier)
    if late is not None:
        execution(late)
    return log, tid


def _projection(tmp_path, log):
    return GovernedTasks(root=ROOT, log=log,
                           evidence=EvidenceStore(tmp_path / "evidence")
                           ).projection()


def test_by_the_holder_in_executing_both_readers_accept(tmp_path):
    """The hand-built control: the same builder the refusals use, with the
    record where the runner puts it."""
    log, tid = _lifecycle(tmp_path, execution_at="EXECUTING")
    live = _projection(tmp_path, log)
    recon = reconstruct_tasks(log)
    assert live.get(tid).executed_by == "w"
    assert live.get(tid).state.value == "VERIFIED"
    assert not recon.unauthorized and not recon.anomalies
    assert compare_tasks(live, recon) == ()


def test_after_the_completion_every_reader_refuses_the_holder(tmp_path):
    """Once its outcome is recorded there is nothing left to run, and the
    executor and the result stay the first record's."""
    log, tid = _lifecycle(tmp_path, execution_at="COMPLETED")
    with pytest.raises(TaskTransitionError, match="while it is COMPLETED"):
        _projection(tmp_path, log)
    recon = reconstruct_tasks(log)
    assert any("execution record while COMPLETED" in u
               for u in recon.unauthorized), recon.unauthorized
    assert len(recon.tasks[tid]["executions"]) == 1
    gaps = AuditIndex.from_log(log).explain_task(tid).gaps
    assert any(f"execution record by 'w' while {tid} was 'COMPLETED'" in g
               for g in gaps), gaps


@pytest.mark.parametrize("phase", ["QUEUED", "LEASED"])
def test_outside_executing_every_reader_refuses_the_holder(tmp_path, phase):
    """Before the task is running there is nothing to have run. Recorded by
    the lease's holder, even: LEASED is where the holder rule has nothing to
    say. One record, so the auditor's count of them has nothing either."""
    log, tid = _lifecycle(tmp_path, execution_at=phase)
    with pytest.raises(TaskTransitionError, match=f"while it is {phase}"):
        _projection(tmp_path, log)
    recon = reconstruct_tasks(log)
    assert any(f"execution record while {phase}" in u
               for u in recon.unauthorized), recon.unauthorized
    # Refused, so nothing records who ran it, and the verdict that needed an
    # executor to differ from is refused for that honest reason.
    assert recon.tasks[tid]["executed_by"] is None
    assert recon.verified_ids() == ()
    gaps = AuditIndex.from_log(log).explain_task(tid).gaps
    assert any(f"execution record by 'w' while {tid} was {phase!r}" in g
               for g in gaps), gaps


def test_by_anyone_but_the_holder_both_readers_refuse(tmp_path):
    """In EXECUTING, but not by the worker holding the lease: the record
    names its writer as the executor of work another actor was given."""
    log, tid = _lifecycle(tmp_path, execution_at="EXECUTING",
                          executor="mallory")
    with pytest.raises(TaskTransitionError, match="lease is held by 'w'"):
        _projection(tmp_path, log)
    recon = reconstruct_tasks(log)
    assert any("the lease is held by 'w'" in u for u in recon.unauthorized)
    assert recon.tasks[tid]["executed_by"] is None


def test_the_auditor_judges_the_executor_as_of_the_verdict(tmp_path):
    """The third reader. A history where one actor ran and verified its own
    work is a finding; a record appended afterwards naming somebody else
    used to silence it, because the auditor took the LAST execution record
    as the executor."""
    log, tid = _lifecycle(tmp_path, execution_at="EXECUTING", verifier="w",
                          late="someone-else")
    gaps = AuditIndex.from_log(log).explain_task(tid).gaps
    assert any("executor and verifier are both 'w'" in g for g in gaps), gaps
    assert any("execution record by 'someone-else'" in g for g in gaps), gaps


def test_the_auditor_does_not_invent_self_verification_either(tmp_path):
    """The other direction: an honest verdict, then a record by the
    verifier. Taking the last record as the executor would report the
    verifier as having verified its own work."""
    log, tid = _lifecycle(tmp_path, execution_at="EXECUTING", late="v")
    gaps = AuditIndex.from_log(log).explain_task(tid).gaps
    assert not any("executor and verifier" in g for g in gaps), gaps
    assert any("execution record by 'v'" in g for g in gaps), gaps


# ---- of a run that completed, of its own attempt (AUD-321, AUD-329) ---------

def _walked(tmp_path, *steps):
    """A task taken up by worker ``w`` and what each step says: ``("ran",
    record)``, a run recorded; ``("again",)``, its supervisor gone, the task
    put back and taken up once more; ``("completed", digest)``, completed on
    that result and verified."""
    log, tid, lease = EventLog(tmp_path / "log.jsonl"), "t-run", 0

    def tr(src, dst, role, actor, **extra):
        log.append(actor=actor, action=ACT_TASK_TRANSITION, target=tid,
                   payload={"task_id": tid, "src": src, "dst": dst,
                            "role": role, **extra})

    def taken():
        tr("QUEUED", "LEASED", "WORKER", "w",
           lease={"lease_id": f"L{lease}", "holder": "w", "granted_seq": 3,
                  "expires_after_seq": 9999})
        tr("LEASED", "EXECUTING", "WORKER", "w", lease_id=f"L{lease}")

    log.append(actor="alice", action="task.create", target=tid,
               payload={"task_id": tid, "tool_id": TOOL, "submitter": "alice",
                        "inputs_digest": digest_bytes(b"i")})
    tr("CREATED", "VALIDATED", "SUBMITTER", "alice")
    tr("VALIDATED", "QUEUED", "SCHEDULER", "sched")
    taken()
    for what, *said in steps:
        if what == "ran":
            log.append(actor="w", action=ACT_EXECUTION, target=tid,
                       payload=said[0])
        elif what == "again":
            tr("EXECUTING", "QUEUED", "SYSTEM", "scheduler")
            lease += 1
            taken()
        else:
            tr("EXECUTING", "COMPLETED", "WORKER", "w",
               lease_id=f"L{lease}", result_digest=said[0])
            tr("COMPLETED", "VERIFIED", "VERIFIER", "v")
    return log, tid


def _said_by_each(tmp_path, log, tid) -> tuple:
    """What the projection raised, or None; what the second reader refused;
    what the auditor found missing."""
    try:
        _projection(tmp_path, log)
        raised = None
    except TaskTransitionError as exc:
        raised = str(exc)
    return (raised, reconstruct_tasks(log).unauthorized,
            AuditIndex.from_log(log).explain_task(tid).gaps)


FINE = run_record("t-run", TOOL)


@pytest.mark.parametrize("ended", ["FAILED", "TIMED_OUT", "CANCELLED",
                                   "DENIED"])
def test_a_run_that_did_not_complete_completes_no_task(tmp_path, ended):
    """The lifecycle asked for the digest of a result and not what the result
    was: a run recorded as failed was COMPLETED on and VERIFIED, and the two
    readers agreed."""
    ran = run_record("t-run", TOOL, ended)
    log, tid = _walked(tmp_path, ("ran", ran),
                       ("completed", ran["result_digest"]))
    raised, refused, gaps = _said_by_each(tmp_path, log, tid)
    assert raised and f"is recorded as {ended}" in raised, raised
    assert any(f"is recorded as '{ended}'" in u for u in refused), refused
    assert reconstruct_tasks(log).verified_ids() == ()
    assert any(f"completed on a run recorded as '{ended}'" in g
               for g in gaps), gaps


AGAIN = run_record("t-run", TOOL, duration_s=2)


@pytest.mark.parametrize("steps, raises, refuses, finds", [
    # the run of the attempt before, which ended with its supervisor
    ((("ran", FINE), ("again",), ("completed", FINE["result_digest"])),
     "this attempt has no execution record", "no execution record",
     "has no execution record"),
    # a result that is not its run's
    ((("ran", FINE), ("completed", "f" * 64)),
     "is completed on result ffffffffffff", "it cites result 'ffffffffffff'"
     .replace("'", ""), "where it cites ffffffffffff"),
    # two runs of one attempt, the second as the task would have it
    ((("ran", run_record("t-run", TOOL, "FAILED")), ("ran", FINE),
      ("completed", FINE["result_digest"])),
     "a second execution record for this attempt",
     "is this attempt's second: its run is recorded already, as FAILED",
     "a second execution record for one attempt"),
    ((("ran", FINE), ("ran", AGAIN), ("completed", AGAIN["result_digest"])),
     "whose run is recorded as COMPLETED", "recorded already, as COMPLETED",
     "a second execution record for one attempt"),
], ids=["another attempt's", "another result", "two, one failed",
        "two that completed"])
def test_a_completion_is_of_its_own_attempts_one_run(
        tmp_path, steps, raises, refuses, finds):
    log, tid = _walked(tmp_path, *steps)
    raised, refused, gaps = _said_by_each(tmp_path, log, tid)
    assert raised and raises in raised, raised
    assert any(refuses in u for u in refused), refused
    assert any(finds in g for g in gaps), gaps
    assert reconstruct_tasks(log).verified_ids() == ()


@pytest.mark.parametrize("ran, why", [
    (run_record("t-run", "another"), "is of tool 'another'"),
    (run_record("t-run", TOOL, "FINISHED"), "ended as 'FINISHED'"),
    (run_record("t-run", TOOL, outcome=None), "ended as None"),
    (run_record("t-run", TOOL, exit_status=1), "completed, and exited 1"),
    (run_record("t-run", TOOL, signal_number=9), "on signal 9"),
    ({**FINE, "stdout_bytes": 7}, "is not the digest of what it says"),
], ids=["another tool's", "an end no run has", "no end", "it exited 1",
        "a signal ended it", "another result"])
def test_a_record_that_is_no_run_of_the_tool_is_none(tmp_path, ran, why):
    log, tid = _walked(tmp_path, ("ran", ran),
                       ("completed", ran["result_digest"]))
    raised, refused, _gaps = _said_by_each(tmp_path, log, tid)
    assert raised and "is given a run that" in raised and why in raised, raised
    assert any("is given a run that" in u and why in u
               for u in refused), refused
    assert reconstruct_tasks(log).verified_ids() == ()


def test_a_second_attempt_is_completed_on_its_own_run(tmp_path):
    """CONTROL: the first ended with its supervisor, its run recorded."""
    log, tid = _walked(tmp_path, ("ran", FINE), ("again",), ("ran", AGAIN),
                       ("completed", AGAIN["result_digest"]))
    raised, refused, gaps = _said_by_each(tmp_path, log, tid)
    assert raised is None and refused == []
    assert not any("run" in g and "attempt" in g for g in gaps), gaps
    live, recon = _projection(tmp_path, log), reconstruct_tasks(log)
    assert compare_tasks(live, recon) == ()
    assert live.get(tid).outcome == recon.tasks[tid]["outcome"] == "COMPLETED"
    assert recon.verified_ids() == (tid,)


# ---- who each party of a task is (AUD-331, AUD-336) -------------------------

#: A name, the agent it is a run of, and what it is registered to do.
PARTIES = {"alice": ("asks", AgentRole.PROPOSER),
           "w": ("runs", AgentRole.EXECUTOR),
           "v": ("checks", AgentRole.VERIFIER)}


def _tell(log, parties: dict) -> None:
    directory = AgentDirectory(log).load()
    for name, (agent, role) in parties.items():
        directory.register(identity(
            agent_id=agent, instance_id=name, kind=PrincipalKind.AGENT,
            roles={role}), by=BOOTSTRAP)


def _done(tmp_path, parties: dict, gone: tuple = (None, None),
          verdict: str = "VERIFIED"):
    """A task's life by hand, once the directory was told who is who.
    ``gone``: who has left, and the step it had left before."""
    log, tid = EventLog(tmp_path / "log.jsonl"), "t-run"
    _tell(log, parties)

    def moved(src, dst, role, actor, **extra):
        return (dst, actor, ACT_TASK_TRANSITION, {
            "task_id": tid, "src": src, "dst": dst, "role": role, **extra})
    for step, actor, action, payload in (
            ("asked", "alice", "task.create", {
                "task_id": tid, "tool_id": TOOL, "submitter": "alice",
                "inputs_digest": digest_bytes(b"i")}),
            moved("CREATED", "VALIDATED", "SUBMITTER", "alice"),
            moved("VALIDATED", "QUEUED", "SCHEDULER", "sched"),
            moved("QUEUED", "LEASED", "WORKER", "w", lease={
                "lease_id": "L", "holder": "w", "granted_seq": 3,
                "expires_after_seq": 9999}),
            moved("LEASED", "EXECUTING", "WORKER", "w", lease_id="L"),
            ("ran", "w", ACT_EXECUTION, FINE),
            moved("EXECUTING", "COMPLETED", "WORKER", "w", lease_id="L",
                  result_digest=FINE["result_digest"]),
            moved("COMPLETED", verdict, "VERIFIER", "v"),
            ("over", None, None, None)):
        if gone[1] == step:
            AgentDirectory(log).load().retire(gone[0], by=BOOTSTRAP,
                                              reason="gone")
        if actor is not None:
            log.append(actor=actor, action=action, target=tid,
                       payload=payload)
    return log, tid


@pytest.mark.parametrize("told", [
    {}, {"w": PARTIES["w"]}, PARTIES,
], ids=["nobody", "the runner alone", "three agents"])
def test_three_parties_do_the_work(tmp_path, told):
    """CONTROL. A name that nobody registered is taken for itself, and what
    the directory is told once the work is done says nothing of it: that they
    are runs of one agent, that they do something else, or have left."""
    log, tid = _done(tmp_path, told)
    _tell(log, {name: ("runs", AgentRole.AUDITOR)
                for name in PARTIES if name not in told})
    for name in PARTIES:
        AgentDirectory(log).load().retire(name, by=BOOTSTRAP, reason="x")
    raised, refused, gaps = _said_by_each(tmp_path, log, tid)
    assert raised is None and refused == []
    assert not [g for g in gaps if "the gate asks the directory" in g], gaps
    assert reconstruct_tasks(log).verified_ids() == (tid,)


@pytest.mark.parametrize("verdict", ["VERIFIED", "REJECTED"])
def test_a_verdict_is_another_agents(tmp_path, verdict):
    """AUD-331. The gate asks the directory for a verifier that is no run of
    the agent that does the work. The replays compared two names: an agent
    registered twice gave its own work the verdict, both readers took it, and
    the auditor explained it."""
    log, tid = _done(tmp_path, {**PARTIES, "v": ("runs", AgentRole.VERIFIER)},
                     verdict=verdict)
    raised, refused, gaps = _said_by_each(tmp_path, log, tid)
    assert raised and "is judged by 'v'" in raised and \
        "another run of agent 'runs'" in raised, raised
    assert any("by 'v' as VERIFIER, a run of agent 'runs'" in u
               for u in refused), refused
    assert reconstruct_tasks(log).tasks[tid]["state"] == "COMPLETED"
    if verdict == "VERIFIED":
        assert any("verified by 'v', a run of agent 'runs'" in g
                   for g in gaps), gaps


def test_a_name_that_is_an_agents_is_that_agent(tmp_path):
    """Whoever is registered nowhere is taken for itself, and the agent of
    that name is no other party."""
    log, tid = _done(tmp_path, {"w": ("v", AgentRole.EXECUTOR)})
    raised, refused, gaps = _said_by_each(tmp_path, log, tid)
    assert raised and "another run of agent 'v'" in raised, raised
    assert any("a run of agent 'v'" in u for u in refused), refused
    assert any("a run of agent 'v'" in g for g in gaps), gaps


#: who, the first of its acts, and how each reader says that it was refused
ACTS = [
    ("alice", "asked", "is submitted by 'alice'", "is submitted by 'alice'"),
    ("alice", "VALIDATED", "-> VALIDATED by 'alice' as SUBMITTER", None),
    ("w", "LEASED", "-> LEASED by 'w' as WORKER", None),
    ("w", "EXECUTING", "-> EXECUTING by 'w' as WORKER", None),
    ("w", "ran", "was executed by 'w'", "is executed by 'w'"),
    ("w", "COMPLETED", "-> COMPLETED by 'w' as WORKER", None),
    ("v", "VERIFIED", "is judged by 'v'", "-> VERIFIED by 'v' as VERIFIER")]
#: Whoever has left is refused from there on, and whoever is registered for
#: something else at the first of its acts.
REFUSED = [("left", *a) for a in ACTS] + [
    ("registered otherwise", *a) for a in ACTS
    if a[1] in ("asked", "LEASED", "VERIFIED")]


@pytest.mark.parametrize("how, who, step, raises, refuses", REFUSED,
                         ids=[f"{a[1]} {a[0]}: {a[2]}" for a in REFUSED])
def test_each_part_of_a_task_is_done_by_who_may(tmp_path, how, who, step,
                                                raises, refuses):
    """AUD-336. The gate asks the directory for whoever submits, runs and
    verifies: registered to, and still here. No replay asked it of a record,
    so one that never went through the gate did a task for a party that had
    left, or that was registered for something else."""
    if how == "left":
        log, tid = _done(tmp_path, PARTIES, (who, step))
        why = "who had left at seq"
    else:
        log, tid = _done(tmp_path, {**PARTIES, who: (
            "another", AgentRole.AUDITOR)})
        why = "who is registered as ['AUDITOR'], not to"
    raised, refused, gaps = _said_by_each(tmp_path, log, tid)
    assert raised and raises in raised and why in raised, raised
    assert any((refuses or raises) in u and why in u for u in refused), refused
    assert reconstruct_tasks(log).verified_ids() == ()
    assert any(f"by {who!r}, who " in g and "the gate asks the directory" in g
               for g in gaps), gaps


@pytest.mark.parametrize("who, when", [
    (SUBMITTER_ID, "asked"), (WORKER_ID, "run"), (VERIFIER_ID, "run")])
def test_a_party_that_leaves_during_a_run_writes_nothing_more(
        gov, monkeypatch, who, when):
    """The gate asks before the run begins, and another process may retire a
    party while it goes on. What it would write next is refused with nothing
    written: a record that the replay refuses is one that nobody can read
    past."""
    gov.agents.load()

    def then_leaves(call):
        def done(*args, **kw):
            result = call(*args, **kw)
            other = AgentDirectory(EventLog(gov.log.path)).load()
            if other.get(who).retired_seq < 0:
                other.retire(who, by=BOOTSTRAP, reason="gone")
            return result
        return done
    at = (gov.policy, "decide_and_record") if when == "asked" else \
        (gov.executor, "run")
    monkeypatch.setattr(*at, then_leaves(getattr(*at)))
    with pytest.raises(TaskTransitionError, match="who had left at seq"):
        _run(gov)
    states = {t.state.value for t in gov.projection().tasks.values()}
    assert states == ({"COMPLETED"} if who == VERIFIER_ID else
                      {"EXECUTING"} if who == WORKER_ID else set())
    said = reconstruct_tasks(EventLog(gov.log.path))
    assert said.unauthorized == [] and said.anomalies == []


def test_who_each_party_is_is_kept_between_two_folds(gov):
    """The writer folds the record it is about to write onto the projection it
    decided against, and asks there who gives the verdict."""
    gov.agents.retire(VERIFIER_ID, by=BOOTSTRAP, reason="gone")
    now = gov.projection()
    assert now.parties[WORKER_ID][:2] == (WORKER_ID, ("EXECUTOR",))
    assert now.parties[VERIFIER_ID].left == gov.log.verify().head_seq
    assert gov._project([], start=now).parties == now.parties
