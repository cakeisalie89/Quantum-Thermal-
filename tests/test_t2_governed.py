"""Governed-task writers decide against the history they append onto.

D-2026-156, the governed half. Two writers of the task runner were not
decided under the writer lock:

* THE EXECUTION RECORD. The tool runs outside any lock, for as long as it
  takes, and the task can move meanwhile: a supervisor that took the worker
  for dead returns it to the queue, a submitter cancels it. The record was
  appended unchecked when the tool returned. Measured at b9b2187: the stale
  worker's record was written, its own COMPLETED move then failed, and the
  history no longer replayed for anybody ("an execution record for ...
  while it is QUEUED").
* THE COMPENSATION. A person answering COMPENSATE authorizes one undo of an
  external effect. Nothing consumed the answer. Measured at b9b2187:
  compensate() called twice with one answer ran the external undo twice,
  and two supervisors each holding the answer would both have run it.

The execution record is now decided by the replay's own rule against the
head it is written onto. A compensation is now PREPARED -- an authorization
record decided under the lock, which consumes the answer -- then RUN outside
any lock, then COMMITTED by a record that cites the authorization. A crash
between the two leaves an authorization with no outcome: whether the undo ran
is not known, and it is not run again without a new decision.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import test_agent_compensation as C  # noqa: E402
from agent_substrate import reconstruct as rc  # noqa: E402
from agent_substrate.agents import AgentError  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.governed_tasks import (  # noqa: E402
    ACT_COMPENSATION, ACT_COMPENSATION_AUTHORIZE, CAPTURER, GovernedTasks,
)
from agent_substrate.scheduler import FailureClass  # noqa: E402
from agent_substrate.tasks import (Lease, TaskRole, TaskState,  # noqa: E402
                                   TaskTransitionError)

WS = "verification/stage10/_pytest_t2_governed"
A_DIGEST = "ab" * 32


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


def _second(gov, *, undo: bool = False) -> GovernedTasks:
    """Another supervisor on the same log, holding its own view of it."""
    other = GovernedTasks(root=ROOT, log=EventLog(gov.log.path),
                          evidence=gov.evidence)
    other.out_rel = gov.out_rel
    if undo:
        C._external_with_undo(other)
    return other


def _actions(gov, action):
    report, events = gov.log.read_verified()
    report.raise_if_bad()
    return [e for e in events if e.action == action]


def _task_id(gov) -> str:
    (create,) = _actions(gov, "task.create")
    return create.payload["task_id"]


def _let(job, **over) -> Lease:
    """The lease that a worker takes a task under, as the queue has it."""
    return Lease(**{"lease_id": job.lease_id, "holder": job.lease_holder,
                    "granted_seq": job.updated_seq,
                    "expires_after_seq": job.lease_expires_after_seq, **over})


# ---- whose the work is, and until when, is the queue's to say (AUD-326) -----

def _stopped(gov, monkeypatch, before: str):
    """A run that ended ``before`` its job was handed out, or before its task
    was taken: the task, and its job as the queue has it."""
    real = GovernedTasks._move

    def died(self, task, dst, *a, **kw):
        if dst is TaskState.LEASED:
            raise SystemExit("the worker died")
        return real(self, task, dst, *a, **kw)

    with monkeypatch.context() as m:
        if before == "taken":
            m.setattr(GovernedTasks, "_move", died)
        else:
            m.setattr(type(gov.scheduler), "dispatch",
                      lambda self, **kw: died(gov, None, TaskState.LEASED))
        with pytest.raises(SystemExit):
            gov.run(tool_id="stage10.emit_artifact", inputs=C._inputs(gov))
    (job,) = gov.scheduler.catch_up().all_jobs().values()
    return gov.projection().get(_task_id(gov)), job


def _takes(gov, task, lease: Lease) -> None:
    """The record that ``lease``'s holder takes the task, as it writes it."""
    gov.log.append(actor=lease.holder, action="task.transition",
                   target=task.task_id, payload={
                       "task_id": task.task_id, "src": "QUEUED",
                       "dst": "LEASED", "role": "WORKER", "note": "",
                       "lease": lease.to_record()})


def _refused_by_each(gov, words: str) -> None:
    with pytest.raises(TaskTransitionError, match=words):
        _second(gov).projection()
    said = rc.reconstruct_tasks(gov.log)
    (why,) = [u for u in said.unauthorized if "the queue's to say" in u]
    assert "-> LEASED by" in why
    assert said.tasks[_task_id(gov)]["state"] == "QUEUED"


@pytest.mark.parametrize("over", [
    {"lease_id": "lease-mine"}, {"holder": "stage10-worker-2"},
    {"expires_after_seq": 1_000_000}, {"expires_after_seq": 60}],
    ids=["another", "of-another-worker", "for-longer", "for-less"])
def test_work_is_taken_under_the_lease_it_was_handed_out_under(
        gov, monkeypatch, over):
    """The task's record of its lease is its worker's to write. It could be
    under any, for as long as the worker liked: a late report was in time,
    and nobody was let free the work."""
    task, job = _stopped(gov, monkeypatch, "taken")
    before = gov.log.path.read_bytes()
    lease = _let(job, **over)
    with pytest.raises(TaskTransitionError, match="the queue has it out un"):
        gov._move(task, TaskState.LEASED, lease.holder, TaskRole.WORKER,
                  lease=lease)
    assert gov.log.path.read_bytes() == before
    _takes(gov, task, lease)
    _refused_by_each(gov, "the queue has it out under")


@pytest.mark.parametrize("again", [False, True], ids=["", "renewed"])
def test_control_the_queue_s_lease_is_the_task_s(gov, monkeypatch, again):
    task, job = _stopped(gov, monkeypatch, "taken")
    if again:
        first = _let(job)
        job = gov.scheduler.renew_lease(
            job_id=job.job_id, worker=job.lease_holder,
            lease_id=job.lease_id, lease_seqs=900)
        assert job.lease_expires_after_seq > first.expires_after_seq
        with pytest.raises(TaskTransitionError, match="has it out under"):
            gov._move(task, TaskState.LEASED, first.holder, TaskRole.WORKER,
                      lease=first)
    _takes(gov, task, _let(job))
    assert _second(gov).projection().get(task.task_id).lease == _let(job)
    said = rc.reconstruct_tasks(gov.log)
    assert not said.unauthorized and not said.anomalies
    assert said.tasks[task.task_id]["state"] == "LEASED"


def test_work_that_was_not_handed_out_is_nobody_s_to_take(gov, monkeypatch):
    task, job = _stopped(gov, monkeypatch, "handed out")
    assert job.state.value == "READY"
    _takes(gov, task, Lease(lease_id="lease-mine", holder="stage10-worker",
                            granted_seq=1, expires_after_seq=500))
    _refused_by_each(gov, "has not handed it out")


def test_work_that_went_back_to_the_queue_is_not_taken_under_its_old_lease(
        gov, monkeypatch):
    task, job = _stopped(gov, monkeypatch, "taken")
    gov.scheduler.report(job_id=job.job_id, worker=job.lease_holder,
                         failure=FailureClass.TIMEOUT)
    _takes(gov, task, _let(job))
    _refused_by_each(gov, "has not handed it out")


@pytest.mark.parametrize("over", [
    {"submitter": "stage10-worker"}, {"work_digest": "0" * 64}],
    ids=["another-s", "of-other-work"])
def test_a_job_is_the_task_s_when_its_submitter_queued_it_for_its_work(
        gov, monkeypatch, over):
    """Anybody may queue a job for any task. Taken for the task's, one of a
    worker's own handed it the work before what its submitter said the task
    waits for."""
    task, job = _stopped(gov, monkeypatch, "handed out")
    gov.scheduler.enqueue(**{
        "job_id": "job-mine", "submitter": task.submitter,
        "work_digest": task.inputs_digest, "task_id": task.task_id,
        "resources": {"slots": 1}, **over})
    gov.scheduler.reconcile(resolve=gov.evidence.contains)
    mine = gov.scheduler.dispatch(
        job_id="job-mine", worker="stage10-worker", lease_id="lease-mine",
        lease_seqs=500, resolve=gov.evidence.contains)
    assert mine.task_id == task.task_id
    _takes(gov, task, _let(mine))
    _refused_by_each(gov, "has not handed it out")


def test_a_second_job_under_its_id_does_not_take_the_work_back(
        gov, monkeypatch):
    """The queue refuses the record, and holds the first."""
    task, job = _stopped(gov, monkeypatch, "taken")
    (first,) = _actions(gov, "scheduler.enqueue")
    gov.log.append(actor=first.actor, action=first.action,
                   target=first.target, payload=dict(first.payload))
    _takes(gov, task, _let(job))
    assert gov.projection().get(task.task_id).state is TaskState.LEASED
    said = rc.reconstruct_tasks(gov.log)
    assert not said.unauthorized
    assert said.tasks[task.task_id]["state"] == "LEASED"


def test_a_second_job_under_its_id_does_not_keep_the_work_out(
        gov, monkeypatch):
    """What the queue says of the job after it is said of the first: work
    that went back is nobody's to take under the lease it was out under."""
    task, job = _stopped(gov, monkeypatch, "taken")
    (first,) = _actions(gov, "scheduler.enqueue")
    gov.log.append(actor=first.actor, action=first.action,
                   target=first.target, payload=dict(first.payload))
    gov.log.append(actor=job.lease_holder, action="scheduler.transition",
                   target=job.job_id, payload={
                       "job_id": job.job_id, "src": "DISPATCHED",
                       "dst": "READY"})
    _takes(gov, task, _let(job))
    with pytest.raises(TaskTransitionError, match="has not handed it out"):
        gov.projection()
    said = rc.reconstruct_tasks(gov.log)
    assert [u for u in said.unauthorized if "the queue's to say" in u]
    assert said.tasks[task.task_id]["state"] == "QUEUED"


def test_whose_the_work_is_is_kept_between_two_folds(gov, monkeypatch):
    """The writer folds its record onto the projection it decided against."""
    task, job = _stopped(gov, monkeypatch, "taken")
    now = gov.projection()
    lease = _let(job)
    assert now.jobs == {job.job_id: (
        task.task_id, task.submitter, task.inputs_digest,
        (lease.lease_id, lease.holder, lease.expires_after_seq))}
    assert now.queued == {task.task_id: (job.job_id,)}
    after = gov._project([], start=now)
    assert (after.jobs, after.queued) == (now.jobs, now.queued)


# ---- the execution record ---------------------------------------------------

def _moved_while_running(gov, monkeypatch, move):
    real_run = type(gov.executor).run

    def run_then_move(self, **kw):
        result = real_run(self, **kw)
        other = _second(gov)
        move(other, other.projection().get(kw["task_id"]), kw["actor"])
        return result

    monkeypatch.setattr(type(gov.executor), "run", run_then_move)


def _recover(other, task, worker):
    other._move(task, TaskState.QUEUED, "system", TaskRole.SYSTEM,
                note="its worker looked dead from here")


def test_an_execution_record_for_a_task_recovered_meanwhile_is_refused(
        gov, monkeypatch):
    _moved_while_running(gov, monkeypatch, _recover)
    with pytest.raises(TaskTransitionError, match="moved while its tool ran"):
        gov.run(tool_id="stage10.emit_artifact", inputs=C._inputs(gov))
    monkeypatch.undo()
    # The history replays, the task is where the recovery put it, and no
    # record names the stale worker as its executor.
    assert _second(gov).projection().get(_task_id(gov)).state \
        is TaskState.QUEUED
    assert not _actions(gov, "task.execution")
    assert not rc.reconstruct_tasks(gov.log, reauthorize=False).anomalies


def test_an_execution_record_under_a_lease_since_replaced_is_refused(
        gov, monkeypatch):
    """The same worker identity, holding the task again under a NEW lease.

    The replay's rule asks only that the record's actor holds the lease, so
    it would accept this record -- and attribute the first attempt's result
    to the second. The writer asks which lease it ran under."""
    def requeue_and_relet(other, task, worker):
        _recover(other, task, worker)
        task = other.projection().get(task.task_id)
        (job,) = other.scheduler.catch_up().all_jobs().values()
        job = other.scheduler.report(job_id=job.job_id, worker=worker,
                                     failure=FailureClass.TIMEOUT)
        while (head := other.log.verify().head_seq) < job.backoff_until_seq:
            C._human(other, f"bystander-{head}")
        other.scheduler.reconcile(resolve=other.evidence.contains)
        job = other.scheduler.dispatch(
            job_id=job.job_id, worker=worker, lease_id="lease-relet",
            lease_seqs=500, resolve=other.evidence.contains)
        lease = _let(job)
        task = other._move(task, TaskState.LEASED, worker, TaskRole.WORKER,
                           lease=lease)
        other._move(task, TaskState.EXECUTING, worker, TaskRole.WORKER,
                    lease_id=lease.lease_id)

    _moved_while_running(gov, monkeypatch, requeue_and_relet)
    with pytest.raises(TaskTransitionError, match="moved while its tool ran"):
        gov.run(tool_id="stage10.emit_artifact", inputs=C._inputs(gov))
    monkeypatch.undo()
    assert not _actions(gov, "task.execution")
    task = _second(gov).projection().get(_task_id(gov))
    assert (task.state, task.lease.lease_id) == (TaskState.EXECUTING,
                                                 "lease-relet")


def test_an_execution_record_for_a_task_finished_under_its_lease_is_refused(
        gov, monkeypatch):
    """The lease alone does not say the task is still running.

    A non-terminal outcome keeps the lease: another process holding this
    worker's identity reports the task FAILED under the same lease while
    the tool runs. The lease matches; the replay's own rule -- an execution
    record only in EXECUTING -- is what refuses the record."""
    def reported_failed(other, task, worker):
        other._move(task, TaskState.FAILED, worker, TaskRole.WORKER,
                    lease_id=task.lease.lease_id,
                    note="another process holding this identity reported it")

    _moved_while_running(gov, monkeypatch, reported_failed)
    with pytest.raises(TaskTransitionError, match="moved while its tool ran"):
        gov.run(tool_id="stage10.emit_artifact", inputs=C._inputs(gov))
    monkeypatch.undo()
    assert not _actions(gov, "task.execution")
    assert _second(gov).projection().get(_task_id(gov)).state \
        is TaskState.FAILED


def test_control_an_execution_nobody_moved_meanwhile_is_recorded(gov):
    run = gov.run(tool_id="stage10.emit_artifact", inputs=C._inputs(gov))
    assert run.state is TaskState.VERIFIED, run.reason
    (ex,) = _actions(gov, "task.execution")
    assert ex.payload["task_id"] == run.task_id
    assert not rc.reconstruct_tasks(gov.log, reauthorize=False).anomalies


# ---- the compensation -------------------------------------------------------

def _answered(gov, monkeypatch, *, eid=None):
    run = C._timed_out_run(gov, monkeypatch)
    who = C._human(gov)
    gov.agents.answer(escalation_id=run.escalation_id, answered_by=who,
                      answer="COMPENSATE", reason="the record was published")
    return run


def _counting_undos(monkeypatch, gov):
    ran = []
    real_run = type(gov.executor).run

    def counted(self, **kw):
        ran.append(kw["tool_id"])
        return real_run(self, **kw)

    monkeypatch.setattr(type(gov.executor), "run", counted)
    return ran


def test_one_answer_runs_one_undo(gov, monkeypatch):
    run = _answered(gov, monkeypatch)
    ran = _counting_undos(monkeypatch, gov)
    gov.compensate(task_id=run.task_id, escalation_id=run.escalation_id)
    with pytest.raises(AgentError, match="already authorized"):
        gov.compensate(task_id=run.task_id, escalation_id=run.escalation_id)
    assert ran == ["stage10.revoke_artifact"]
    (auth,) = _actions(gov, ACT_COMPENSATION_AUTHORIZE)
    (done,) = _actions(gov, ACT_COMPENSATION)
    assert done.payload["authorization_seq"] == auth.seq


def test_a_second_supervisor_holding_the_answer_does_not_run_it_again(
        gov, monkeypatch):
    run = _answered(gov, monkeypatch)
    other = _second(gov, undo=True)
    assert other.agents.escalation(run.escalation_id).answer == "COMPENSATE"
    ran = _counting_undos(monkeypatch, gov)
    gov.compensate(task_id=run.task_id, escalation_id=run.escalation_id)
    with pytest.raises(AgentError, match="already authorized"):
        other.compensate(task_id=run.task_id,
                         escalation_id=run.escalation_id)
    assert ran == ["stage10.revoke_artifact"]
    _second(gov).projection()


def test_an_answer_given_after_this_view_was_loaded_authorizes(
        gov, monkeypatch):
    """Decided against the history, not the view: a supervisor that loaded
    before the person answered acts on the answer rather than refusing it
    as unanswered."""
    run = C._timed_out_run(gov, monkeypatch)
    other = _second(gov, undo=True)
    who = C._human(gov)
    gov.agents.answer(escalation_id=run.escalation_id, answered_by=who,
                      answer="COMPENSATE", reason="the record was published")
    out = other.compensate(task_id=run.task_id,
                           escalation_id=run.escalation_id)
    assert out["answered_by"] == who


def test_an_undo_interrupted_after_its_authorization_is_not_run_again(
        gov, monkeypatch):
    run = _answered(gov, monkeypatch)

    def died(self, **kw):
        raise SystemExit("the supervisor died while the undo ran")

    with monkeypatch.context() as m:
        m.setattr(type(gov.executor), "run", died)
        with pytest.raises(SystemExit):
            gov.compensate(task_id=run.task_id,
                           escalation_id=run.escalation_id)
    with pytest.raises(AgentError, match="already authorized"):
        _second(gov, undo=True).compensate(task_id=run.task_id,
                                           escalation_id=run.escalation_id)
    (auth,) = _actions(gov, ACT_COMPENSATION_AUTHORIZE)
    assert not _actions(gov, ACT_COMPENSATION)
    sub = rc.reconstruct_subsystems(gov.log)
    assert sub.compensation_authorizations[run.escalation_id][
        "ran_seq"] is None, "an authorization with no outcome is UNCERTAIN"
    assert not sub.anomalies


def test_control_a_new_decision_authorizes_a_new_undo(gov, monkeypatch):
    run = _answered(gov, monkeypatch)
    gov.compensate(task_id=run.task_id, escalation_id=run.escalation_id)
    raised_by = gov.agents.escalation(run.escalation_id).raised_by
    gov.agents.escalate(escalation_id="esc-again", task_id=run.task_id,
                        question="the undo reported success and the record "
                                 "is still public. Run it again?",
                        raised_by=raised_by,
                        options=("COMPENSATE", "ACCEPT_AS_DONE"))
    gov.agents.answer(escalation_id="esc-again", answered_by="operator-1",
                      answer="COMPENSATE", reason="still public")
    gov.compensate(task_id=run.task_id, escalation_id="esc-again")
    assert len(_actions(gov, ACT_COMPENSATION)) == 2
    _second(gov).projection()
    assert not rc.reconstruct_subsystems(gov.log).anomalies


def test_an_authorization_of_an_answer_to_leave_it_is_refused_by_both(
        gov, monkeypatch):
    """The answer is the authority. A person who answered ACCEPT_AS_DONE
    authorized no undo, and a record claiming otherwise -- written outside
    compensate(), which refuses it -- is refused on replay by the primary
    and reported by the second reader."""
    run = C._timed_out_run(gov, monkeypatch)
    who = C._human(gov)
    gov.agents.answer(escalation_id=run.escalation_id, answered_by=who,
                      answer="ACCEPT_AS_DONE", reason="it is fine as it is")
    with pytest.raises(AgentError, match="not 'COMPENSATE'"):
        gov.compensate(task_id=run.task_id, escalation_id=run.escalation_id)
    gov.log.append(
        actor="system", action=ACT_COMPENSATION_AUTHORIZE, target=run.task_id,
        payload={"task_id": run.task_id,
                 "authorized_by_escalation": run.escalation_id,
                 "answered_by": who,
                 "compensated_tool": "stage10.emit_artifact",
                 "compensating_tool": "stage10.revoke_artifact"})
    with pytest.raises(TaskTransitionError, match="COMPENSATE"):
        _second(gov, undo=True).projection()
    assert any("answered COMPENSATE" in a
               for a in rc.reconstruct_subsystems(gov.log).anomalies)


def test_a_second_authorization_of_one_answer_is_refused_on_replay(
        gov, monkeypatch):
    run = _answered(gov, monkeypatch)
    gov.compensate(task_id=run.task_id, escalation_id=run.escalation_id)
    (auth,) = _actions(gov, ACT_COMPENSATION_AUTHORIZE)
    gov.log.append(actor=auth.actor, action=ACT_COMPENSATION_AUTHORIZE,
                   target=auth.target, payload=auth.payload)
    with pytest.raises(TaskTransitionError, match="already authorized"):
        _second(gov).projection()
    assert any("already authorized" in a
               for a in rc.reconstruct_subsystems(gov.log).anomalies)


def test_an_undo_recorded_without_its_authorization_is_refused_on_replay(
        gov, monkeypatch):
    run = _answered(gov, monkeypatch)
    gov.compensate(task_id=run.task_id, escalation_id=run.escalation_id)
    (done,) = _actions(gov, ACT_COMPENSATION)
    forged = {k: v for k, v in done.payload.items()
              if k != "authorization_seq"}
    gov.log.append(actor=done.actor, action=ACT_COMPENSATION,
                   target=done.target, payload=forged)
    with pytest.raises(TaskTransitionError, match="authorization"):
        _second(gov).projection()
    assert any("authorization" in a
               for a in rc.reconstruct_subsystems(gov.log).anomalies)


def test_a_second_outcome_for_one_authorization_is_refused_on_replay(
        gov, monkeypatch):
    run = _answered(gov, monkeypatch)
    gov.compensate(task_id=run.task_id, escalation_id=run.escalation_id)
    (done,) = _actions(gov, ACT_COMPENSATION)
    gov.log.append(actor=done.actor, action=ACT_COMPENSATION,
                   target=done.target, payload=done.payload)
    with pytest.raises(TaskTransitionError, match="already recorded"):
        _second(gov).projection()
    assert any("already recorded" in a
               for a in rc.reconstruct_subsystems(gov.log).anomalies)


# ---- an undo is recorded as what was authorized (AUD-322) -------------------

def _undone_as(gov, monkeypatch, over: dict, by: str | None = None):
    """An undo authorized and run, whose record says ``over`` and is ``by``
    another: the supervisor that ran it died before it wrote its own."""
    run = _answered(gov, monkeypatch)
    seen: list = []
    real = EventLog.append

    def died(self, *, action, payload, **kw):
        if action == ACT_COMPENSATION:
            seen.append((kw, payload))
            raise SystemExit("the supervisor died before it recorded it")
        return real(self, action=action, payload=payload, **kw)

    with monkeypatch.context() as m:
        m.setattr(EventLog, "append", died)
        with pytest.raises(SystemExit):
            gov.compensate(task_id=run.task_id,
                           escalation_id=run.escalation_id)
    (kw, payload), = seen
    gov.log.append(action=ACT_COMPENSATION, target=kw["target"],
                   actor=by or kw["actor"], payload={**payload, **over})
    return run


@pytest.mark.parametrize("over, by, field", [
    ({"compensated_tool": "stage10.other"}, None, "compensated_tool"),
    ({"compensating_tool": "stage10.other"}, None, "compensating_tool"),
    ({"contract_digest": "0" * 64}, None, "contract_digest"),
    ({"outcome": "SUCCEEDED"}, None, "outcome"),
    ({"outcome": None}, None, "outcome"),
    ({"outcome": ["COMPLETED"]}, None, "outcome"),
    ({}, "stage10-worker", "actor"),
    # AUD-391: one that failed, told as done
    ({"outcome": "COMPLETED", "exit_status": 1}, None, "exit_status"),
    ({"outcome": "COMPLETED", "exit_status": None}, None, "exit_status"),
    ({"outcome": "COMPLETED", "exit_status": False}, None, "exit_status"),
], ids=["of-another-tool", "by-another-tool", "of-another-contract",
        "ended-as-nothing-does", "with-no-ending", "with-a-list",
        "written-by-another", "completed-and-exited-1",
        "completed-and-did-not-exit", "completed-and-exited-no"])
def test_an_undo_is_recorded_as_what_was_authorized(
        gov, monkeypatch, over, by, field):
    """A person's answer is consumed by an authorization that names what is
    undone and with what. The record of what was then run could name other
    tools, end as no run does, and be written by anybody."""
    _undone_as(gov, monkeypatch, over, by)
    with pytest.raises(TaskTransitionError,
                       match=f"recorded with a {field} that the author"):
        _second(gov).projection()
    (why,) = rc.reconstruct_subsystems(gov.log).anomalies
    assert f"is recorded with another {field} than it was authorized" in why


@pytest.mark.parametrize("ended", [
    {}, {"outcome": "COMPLETED", "exit_status": 0},
    {"outcome": "FAILED", "exit_status": 1},
    {"outcome": "TIMED_OUT", "exit_status": None}],
    ids=["as-it-did", "completed", "failed", "timed-out"])
def test_control_an_undo_recorded_as_authorized_is_taken_by_both(
        gov, monkeypatch, ended):
    run = _undone_as(gov, monkeypatch, ended)
    done = _second(gov).projection().compensations[run.escalation_id]
    sub = rc.reconstruct_subsystems(gov.log)
    assert not sub.anomalies
    assert sub.compensation_authorizations[run.escalation_id] == done
    assert done["ran_seq"] == gov.log.verify().head_seq


@pytest.mark.parametrize("over", [
    {"compensated_tool": "stage10.other"}, {"compensated_tool": None},
    {"compensating_tool": ""}, {"compensating_tool": None},
    {"compensating_tool": 7}, {"contract_digest": None},
    {"contract_digest": "the usual one"}],
    ids=["another-task-s-tool", "of-no-tool", "by-no-tool", "by-none",
         "by-a-number", "under-no-contract", "under-prose"])
def test_an_undo_is_authorized_of_the_task_s_tool_by_a_named_one(
        gov, monkeypatch, over):
    run = _answered(gov, monkeypatch)
    payload = {"task_id": run.task_id,
               "authorized_by_escalation": run.escalation_id,
               "answered_by": "operator-1",
               "compensated_tool": "stage10.emit_artifact",
               "compensating_tool": "stage10.revoke_artifact",
               "contract_digest": "0" * 64}
    gov.log.append(actor="system", action=ACT_COMPENSATION_AUTHORIZE,
                   target=run.task_id, payload={**payload, **over})
    with pytest.raises(TaskTransitionError,
                       match="names the task's tool and, by its contract"):
        _second(gov).projection()
    (why,) = rc.reconstruct_subsystems(gov.log).anomalies
    assert "names the task's tool and, by its contract" in why


# ---- the governed read ------------------------------------------------------

def test_a_read_whose_grant_is_revoked_while_it_reads_is_refused(
        gov, monkeypatch):
    """Measured at b9b2187: the verifier's read was recorded ALLOWED under a
    grant another process revoked while the bytes were being read ("an
    allowed read cites capability ..., which was revoked at seq 20"). The
    run was rejected only afterwards, by the separate-process check reading
    that record back; the history itself states an allowed read that was
    not. Now the record is decided against the head: refused, and no
    reader finds anything to flag."""
    import agent_substrate.readpath as RP
    from agent_substrate.capability import CapabilityLedger

    real = RP.ReadRoot.read
    revoked: list = []

    def revoked_meanwhile(self, resource, **kw):
        if not revoked:
            led = CapabilityLedger(EventLog(gov.log.path)).load()
            (cid,) = [c for c in led.issued_ids()
                      if c.startswith("cap-read-")]
            led.revoke(cid, actor="scheduler",
                       reason="withdrawn while it read")
            revoked.append(cid)
        return real(self, resource, **kw)

    monkeypatch.setattr(RP.ReadRoot, "read", revoked_meanwhile)
    run = gov.run(tool_id="stage10.emit_artifact", inputs=C._inputs(gov))
    monkeypatch.undo()
    assert run.state is TaskState.REJECTED, run.reason
    assert "withdrawn while the read ran" in run.reason
    reads = [e for e in _actions(gov, "file.read")
             if e.payload["capability_id"] == revoked[0]]
    assert reads and not any(r.payload["allowed"] for r in reads)
    assert not rc.reconstruct_subsystems(gov.log).anomalies


def test_control_a_read_nobody_revoked_is_recorded_allowed(gov):
    run = gov.run(tool_id="stage10.emit_artifact", inputs=C._inputs(gov))
    assert run.state is TaskState.VERIFIED, run.reason
    reads = _actions(gov, "file.read")
    assert reads and all(r.payload["allowed"] for r in reads)
    assert not rc.reconstruct_subsystems(gov.log).anomalies


# ---- what a run is shown of memory (AUD-092) --------------------------------

def _memory_shown(gov) -> list:
    """The memory items the latest run's context record names."""
    ctx = _actions(gov, "context.build")[-1]
    return [i["item_id"] for i in ctx.payload["manifest"]["items"]
            if i["item_id"].startswith("memory-")]


def test_a_note_retracted_elsewhere_is_not_shown_to_a_run_as_current(gov):
    """AUD-092, as reproduced: a second supervisor's view of memory was
    loaded once and folded only when it wrote, so a note its author
    retracted in another process was put in front of the second
    supervisor's next run as current memory, and that run's context record
    named it."""
    first = gov.run(tool_id="stage10.emit_artifact", inputs=C._inputs(gov))
    other = _second(gov)
    note = gov.memory.get(first.memory_id)
    gov.memory.retract(note.memory_id, actor=note.author, reason="withdrawn")
    assert other.memory.get(note.memory_id).is_current, (
        "premise: the second supervisor's view still holds the note current")
    other.run(tool_id="stage10.emit_artifact",
              inputs=C._inputs(gov, name="second.json"))
    assert f"memory-{note.memory_id}" not in _memory_shown(gov)


def test_control_a_note_still_current_is_shown_to_the_next_run(gov):
    first = gov.run(tool_id="stage10.emit_artifact", inputs=C._inputs(gov))
    other = _second(gov)
    other.run(tool_id="stage10.emit_artifact",
              inputs=C._inputs(gov, name="second.json"))
    assert f"memory-{first.memory_id}" in _memory_shown(gov)


def test_a_run_is_shown_no_note_of_one_whose_verdict_was_withdrawn(gov):
    """AUD-392, as reproduced: the verdict was withdrawn and the writer
    stopped there, so the notes of the run are current in the store. The next
    run was shown them. Of what rests on it an agent's note goes too, and a
    summary; one on anything else stays."""
    first = gov.run(tool_id="stage10.emit_artifact", inputs=C._inputs(gov))
    (left,) = first.artifacts.values()
    # the one that stands is the oldest: a run is shown three notes, of
    # those that it may be shown
    for mid, over in (("a-note-on-nothing", {}),
                      ("on-the-bytes", {"derived_from": (left,)}),
                      ("the-summary", {"summarizes": (first.memory_id,)}),
                      ("on-a-note", {"derived_from": ("on-the-bytes",)})):
        gov.memory.remember(memory_id=mid, text=mid, author="agent-1", **over)
    gov.invalidate(first.task_id, reason="its input was wrong")
    again = _second(gov)
    again.run(tool_id="stage10.emit_artifact",
              inputs=C._inputs(gov, name="another.json"))
    assert _memory_shown(gov) == ["memory-a-note-on-nothing"]
    assert again.memory.get("on-the-bytes").is_current


@pytest.mark.parametrize("who, said, kept", [
    (CAPTURER, {"out/a": A_DIGEST}, {"out/a": A_DIGEST}),
    ("agent-1", {"out/a": A_DIGEST}, None),
    (CAPTURER, {"out/a": A_DIGEST, "out/b": "none", "out/c": [A_DIGEST]},
     {"out/a": A_DIGEST}),
    (CAPTURER, None, {}), (CAPTURER, [A_DIGEST], {}), (CAPTURER, "out/a", {}),
], ids=["by-the-runner", "by-another", "what-is-no-digest", "nothing",
        "a-list", "a-text"])
def test_what_a_run_left_is_what_its_runner_captured(
        gov, monkeypatch, who, said, kept):
    """Which notes rest on a withdrawn run, and what a duplicate is answered
    with, is asked of it. A record that holds no capture ends neither."""
    seen: list = []

    def captured(other, task, _worker):
        if seen:
            return                      # the verifier's own run of the tool
        other.log.append(actor=who, action="task.evidence",
                         target=task.task_id, payload={
                             "task_id": task.task_id, "artifacts": said})
        seen.append(other.projection().left.get(task.task_id))

    _moved_while_running(gov, monkeypatch, captured)
    gov.run(tool_id="stage10.emit_artifact", inputs=C._inputs(gov))
    assert seen == [kept]


def test_only_a_capture_says_what_a_run_left(gov, monkeypatch):
    """Not another record of the runner's that is filed under the task."""
    seen: list = []

    def captured(other, task, _worker):
        if seen:
            return                      # the verifier's own run of the tool
        tid = task.task_id
        for action, said in (
                ("task.evidence", {"task_id": tid,
                                   "artifacts": {"out/a": A_DIGEST}}),
                ("task.reexecution", {"task_id": tid, "tool_id": "none"})):
            other.log.append(actor=CAPTURER, action=action, target=tid,
                             payload=said)
        seen.append(other.projection().left.get(tid))

    _moved_while_running(gov, monkeypatch, captured)
    gov.run(tool_id="stage10.emit_artifact", inputs=C._inputs(gov))
    assert seen == [{"out/a": A_DIGEST}]


def test_what_each_task_left_is_kept_between_two_folds(gov):
    """And a record made once the work was done, or of a task that nobody
    knows, is not of what a run left."""
    runs = [gov.run(tool_id="stage10.emit_artifact",
                    inputs=C._inputs(gov, name=n)) for n in ("a.json", "b.json")]
    now = gov.projection()
    assert now.left == {r.task_id: r.artifacts for r in runs}
    assert all(now.left.values()), "premise: each run left something"
    assert gov._project([], start=now).left == now.left
    for tid in (runs[0].task_id, "task-unknown"):
        gov.log.append(actor=CAPTURER, action="task.evidence", target=tid,
                       payload={"task_id": tid,
                                "artifacts": {"out/z": A_DIGEST}})
    assert gov.projection().left == now.left


def test_a_run_is_shown_the_notes_that_were_written_last(gov):
    """AUD-393, as reproduced: a note named to sort last was in front of
    every later run, however many had been written since."""
    for mid in ("zz-first", "b", "zz-third", "a", "c"):
        gov.memory.remember(memory_id=mid, text=mid, author="agent-1")
    gov.run(tool_id="stage10.emit_artifact", inputs=C._inputs(gov))
    assert _memory_shown(gov) == ["memory-a", "memory-c", "memory-zz-third"]


def test_control_a_note_on_bytes_that_a_standing_run_left_is_shown(gov):
    """As a result that rests on them is kept: another run stands that left
    the same."""
    first = gov.run(tool_id="stage10.emit_artifact", inputs=C._inputs(gov))
    same = gov.run(tool_id="stage10.emit_artifact", inputs=C._inputs(gov))
    assert set(same.artifacts.values()) == set(first.artifacts.values())
    gov.invalidate(first.task_id, reason="its input was wrong")
    gov.run(tool_id="stage10.emit_artifact",
            inputs=C._inputs(gov, name="another.json"))
    assert set(_memory_shown(gov)) == {f"memory-{r.memory_id}"
                                       for r in (first, same)}
