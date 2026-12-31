"""The scheduler's replay holds what its writer holds (AUD-068 to AUD-071).

Each rule here was the writer's alone. ``enqueue`` refused a resource need
that is not a whole, non-negative number and a citation that is not a
digest; ``dispatch`` and ``renew_lease`` bounded how many times a lease is
extended and nothing about how far one reaches; ``set_priority`` refused a
priority that is not an int. A record the writer refuses, appended to the
log directly, became state on replay, and the second reader read it clean.

Each test appends one such record and asks both readers about it, beside a
control showing that the genuine form still replays in both.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate import reconstruct as rc  # noqa: E402
from agent_substrate.actions import about  # noqa: E402
from agent_substrate.canonical import digest  # noqa: E402
from agent_substrate.capability import (  # noqa: E402
    Action, CapabilitySet, issue,
)
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.policy import PolicyStore  # noqa: E402
from agent_substrate.scheduler import (  # noqa: E402
    MAX_DEPENDENCIES, MAX_LEASE_SEQS, MAX_PRIORITY, CapacityError,
    FailureClass, Job, JobState, JobTransitionError, Scheduler,
    SchedulerError, backoff_for, default_policy,
)


def _fresh(log: EventLog, capacity: int = 2) -> Scheduler:
    return Scheduler(log, policy=PolicyStore(log).load(),
                     policy_id="scheduler.default",
                     capacity={"slots": capacity})


def _world(tmp_path, capacity: int = 2):
    log = EventLog(tmp_path / "log.jsonl")
    PolicyStore(log).load().publish(default_policy(), actor="owner")
    return log, _fresh(log, capacity).load()


def _enqueue_record(log: EventLog, name: str, actor: str = "mallory",
                    **fields) -> None:
    """An enqueue appended directly, as no writer here would write it.
    ``fields`` overrides the record, its job_id included."""
    rec = Job(job_id=name, work_digest=digest({"w": name}),
              submitter=actor).to_record()
    rec.update(fields)
    log.append(actor=actor, action="scheduler.enqueue", target=name,
               payload={"job": rec})


def _second(log: EventLog):
    return rc.reconstruct_subsystems(EventLog(log.path))


def _ready(s: Scheduler, job_id: str, task_id: str | None = None) -> None:
    s.enqueue(job_id=job_id, work_digest=digest({"w": job_id}),
              submitter="owner", task_id=task_id)
    s.reconcile()
    assert s.get(job_id).state is JobState.READY


# ---- AUD-068: what enqueue() refuses -------------------------------------
@pytest.mark.parametrize("fields, words", [
    ({"resources": {"slots": "many"}}, "needs 'many' of 'slots'"),
    ({"resources": {"slots": -5}}, "needs -5 of 'slots'"),
    ({"resources": {"slots": True}}, "needs True of 'slots'"),
    ({"resources": {"": 1}}, "needs resource ''"),
    ({"requires_evidence": [7]}, "cites 7"),
    ({"requires_evidence": ["not-a-digest"]}, "cites 'not-a-digest'"),
])
def test_an_enqueue_its_writer_refuses_is_refused_on_replay(tmp_path, fields,
                                                            words):
    log, s = _world(tmp_path)
    with pytest.raises(SchedulerError):
        s.enqueue(job_id="w", work_digest=digest({"w": "w"}),
                  submitter="mallory",
                  resources=fields.get("resources"),
                  requires_evidence=tuple(fields.get("requires_evidence",
                                                     ())))
    _enqueue_record(log, "forged", **fields)
    with pytest.raises(SchedulerError, match=re.escape(words)):
        _fresh(log).load()
    sub = _second(log)
    assert "forged" not in sub.jobs
    assert [a for a in sub.anomalies if "'forged'" in a], sub.anomalies


def test_a_negative_need_no_longer_hands_out_more_than_the_capacity(tmp_path):
    """The defect's consequence, measured before the fix: capacity 2, and a
    forged job needing -5 slots let five jobs be dispatched at once."""
    log, s = _world(tmp_path, capacity=2)
    _enqueue_record(log, "neg", resources={"slots": -5})
    with pytest.raises(SchedulerError, match="needs -5 of 'slots'"):
        _fresh(log).load().dispatch(job_id="neg", worker="w0",
                                    lease_id="L0", lease_seqs=50)


def test_a_genuine_need_and_citation_replay_on_a_smaller_executor(tmp_path):
    """Control. Capacity is the replaying executor's, not the history's, so
    a job sized for a bigger machine still loads on a smaller one."""
    log, s = _world(tmp_path, capacity=4)
    s.enqueue(job_id="big", work_digest=digest({"w": 1}), submitter="owner",
              resources={"slots": 3}, requires_evidence=(digest({"e": 1}),))
    small = _fresh(log, capacity=1).load()
    assert small.get("big").resources == {"slots": 3}
    sub = _second(log)
    assert sub.jobs["big"]["state"] == "WAITING" and not sub.anomalies


# ---- AUD-068: an enqueue's lease and what it waits on, in both readers ----
def _waiting_and_cancelled(s: Scheduler) -> None:
    s.enqueue(job_id="live", work_digest=digest({"w": "live"}),
              submitter="owner")
    s.enqueue(job_id="gone", work_digest=digest({"w": "gone"}),
              submitter="owner")
    s.cancel(job_id="gone", actor="owner", reason="not wanted")


@pytest.mark.parametrize("fields, primary, second", [
    ({"lease_expires_after_seq": 7}, "is enqueued already leased",
     "is enqueued with a lease running to 7"),
    ({"lease_expires_after_seq": "x"}, "is enqueued with lease end 'x'",
     "is enqueued with a lease running to 'x'"),
    ({"depends_on": ["nope"]}, "dependency 'nope' does not exist",
     "depends on 'nope', which no enqueue before it introduced"),
    ({"depends_on": ["gone"]}, "dependency 'gone' is CANCELLED",
     "depends on 'gone', which is CANCELLED and can never succeed"),
    ({"depends_on": {"live": True}}, "depends_on is dict",
     "depends on {'live': True}; dependencies are a list"),
    ({"depends_on": "live"}, "depends_on is str",
     "depends on 'live'; dependencies are a list"),
    ({"resources": [["slots", 1]]}, "resources is list",
     "declares the need [['slots', 1]]"),
    ({"requires_evidence": {digest({"e": 1}): 1}},
     "requires_evidence is dict", "cites {"),
])
def test_an_enqueue_the_primary_refuses_is_refused_by_both_readers(
        tmp_path, fields, primary, second):
    """Each was read clean by one reader and refused by the other, or
    raised out of the primary's fold: a lease end that is not a whole
    number raised TypeError, a dependency list written as a string named
    each of its letters, and a map's keys or a list of pairs were taken
    for the list or the map the writer writes."""
    log, s = _world(tmp_path)
    _waiting_and_cancelled(s)
    _enqueue_record(log, "forged", **fields)
    with pytest.raises(SchedulerError, match=re.escape(primary)):
        _fresh(log).load()
    sub = _second(log)
    assert "forged" not in sub.jobs
    assert [a for a in sub.anomalies if "'forged'" in a and second in a], \
        sub.anomalies


def test_both_readers_bound_how_many_jobs_one_waits_on(tmp_path):
    log, s = _world(tmp_path)
    names = [f"d{i}" for i in range(MAX_DEPENDENCIES + 1)]
    for name in names:
        s.enqueue(job_id=name, work_digest=digest({"w": name}),
                  submitter="owner")
    _enqueue_record(log, "forged", depends_on=names)
    with pytest.raises(SchedulerError,
                       match=f"{MAX_DEPENDENCIES + 1} dependencies exceeds"):
        _fresh(log).load()
    sub = _second(log)
    assert "forged" not in sub.jobs
    assert [a for a in sub.anomalies if "'forged' depends on" in a]


def test_an_enqueue_waiting_on_a_genuine_job_replays_in_both_readers(
        tmp_path):
    """Control: a dependency the writer accepts, on a job still able to
    succeed, written as the writer writes it."""
    log, s = _world(tmp_path)
    _waiting_and_cancelled(s)
    s.enqueue(job_id="after", work_digest=digest({"w": "after"}),
              submitter="owner", depends_on=("live",))
    assert _fresh(log).load().get("after").depends_on == ("live",)
    sub = _second(log)
    assert sub.jobs["after"]["state"] == "WAITING" and not sub.anomalies


# ---- AUD-071: a job's ids are strs ---------------------------------------
@pytest.mark.parametrize("fields, words", [
    ({"job_id": ["q"]}, "names job_id ['q']"),
    ({"depends_on": [[1]]}, "names dependency [1]"),
    ({"depends_on": [""]}, "names dependency ''"),
    ({"idempotency_key": [1]}, "idempotency_key [1]"),
    ({"requires_capability": 5}, "requires_capability 5"),
    ({"task_id": {"t": 1}}, "task_id {'t': 1}"),
])
def test_an_enqueue_naming_something_by_a_non_id_is_refused(tmp_path, fields,
                                                            words):
    log, _ = _world(tmp_path)
    _enqueue_record(log, "forged", **fields)
    with pytest.raises(SchedulerError, match=re.escape(words)):
        _fresh(log).load()


@pytest.mark.parametrize("field", ["lease_id", "lease_holder", "task_id",
                                   "last_failure", "reason"])
@pytest.mark.parametrize("value", [["t"], 7, {"t": 1}])
def test_a_transition_s_ids_and_reasons_are_text_in_both_readers(
        tmp_path, field, value):
    """AUD-232. A job handed out under a task id that is a list was taken by
    both, and the auditor, which keys its answers by task, raised on it."""
    log, s = _world(tmp_path)
    _ready(s, "j", "t")
    s.dispatch(job_id="j", worker="w", lease_id="L", lease_seqs=5,
               task_id="t")
    assert not _second(log).anomalies                              # control
    log.append(actor="w", action="scheduler.transition", target="j",
               payload={"job_id": "j", "src": "DISPATCHED",
                        "dst": "SUCCEEDED", "reason": "done", field: value})
    words = f"records {field} {value!r}; an id or a reason is text"
    with pytest.raises(SchedulerError, match=re.escape(words)):
        _fresh(log).load()
    sub = _second(log)
    assert [a for a in sub.anomalies if words in a], sub.anomalies
    assert sub.jobs["j"]["state"] == "DISPATCHED"


def test_a_job_is_not_handed_out_under_a_task_that_is_a_list(tmp_path):
    """The writer's side of it: refused before anything is written."""
    log, s = _world(tmp_path)
    _ready(s, "j")
    before = log.path.read_bytes()
    with pytest.raises(SchedulerError, match="an id or a reason is text"):
        s.dispatch(job_id="j", worker="w", lease_id="L", lease_seqs=5,
                   task_id=["t"])
    assert log.path.read_bytes() == before


@pytest.mark.parametrize("queued, named", [
    ("t", "another"), ("t", None), ("t", ""), (None, "t")],
    ids=["another-s", "nobody-s", "nobody-s-by-a-blank", "one-it-had-not"])
def test_a_job_is_handed_out_for_the_task_it_was_queued_for(
        tmp_path, queued, named):
    """AUD-326. A job is closed on its task's verdict: handed out for another,
    it was closed on that one's."""
    log, s = _world(tmp_path / "a")
    _ready(s, "j", queued)
    s.dispatch(job_id="j", worker="w", lease_id="L", lease_seqs=5)
    ev = log.read()[-1]
    assert ev.payload.get("task_id") == queued           # who queued it said
    assert not _second(log).anomalies                              # control
    log, s = _world(tmp_path / "b")
    _ready(s, "j", queued)
    before = log.path.read_bytes()
    if named:
        with pytest.raises(JobTransitionError, match="was queued for task"):
            s.dispatch(job_id="j", worker="w", lease_id="L", lease_seqs=5,
                       task_id=named)
    assert log.path.read_bytes() == before
    log.append(actor=ev.actor, action=ev.action, target=ev.target,
               payload={**ev.payload, "task_id": named})
    with pytest.raises(JobTransitionError, match="was queued for task"):
        _fresh(log).load()
    sub = _second(log)
    (why,) = sub.anomalies
    assert f"is handed out for task {named!r}, and was queued for" in why
    assert sub.jobs["j"]["state"] == "READY"


def test_the_writer_refuses_an_idempotency_key_that_is_not_a_str(tmp_path):
    _, s = _world(tmp_path)
    with pytest.raises(SchedulerError, match="idempotency_key must be a str"):
        s.enqueue(job_id="k", work_digest=digest({"w": "k"}),
                  submitter="owner", idempotency_key=["k"])


#: One malformed record each. Every one raised KeyError, ValueError or
#: TypeError out of load() before AUD-071, or was taken by conversion.
MALFORMED = {
    "an enqueue without a job": ("scheduler.enqueue", {}),
    "a transition naming no job": (
        "scheduler.transition", {"src": "WAITING", "dst": "READY"}),
    "a transition for a job never enqueued": (
        "scheduler.transition",
        {"job_id": "nope", "src": "WAITING", "dst": "READY"}),
    "a transition naming its job by a list": (
        "scheduler.transition",
        {"job_id": ["q"], "src": "WAITING", "dst": "READY"}),
    "a transition with no source": (
        "scheduler.transition", {"job_id": "q", "dst": "READY"}),
    "a transition from no state": (
        "scheduler.transition",
        {"job_id": "q", "src": "NOPE", "dst": "READY"}),
    "a transition to a list": (
        "scheduler.transition",
        {"job_id": "q", "src": "WAITING", "dst": ["READY"]}),
    "attempts that are not a number": (
        "scheduler.transition",
        {"job_id": "q", "src": "WAITING", "dst": "READY", "attempts": "x"}),
    "a backoff that is not a number": (
        "scheduler.transition",
        {"job_id": "q", "src": "WAITING", "dst": "READY",
         "backoff_until_seq": "x"}),
    "a lease end written as a string": (
        "scheduler.transition",
        {"job_id": "q", "src": "WAITING", "dst": "READY",
         "lease_expires_after_seq": "7"}),
    "a renewal count that is a bool": (
        "scheduler.transition",
        {"job_id": "q", "src": "WAITING", "dst": "READY",
         "lease_renewals": True}),
    "a priority for a job never enqueued": (
        "scheduler.priority", {"job_id": "nope", "priority": 1,
                               "reason": "r"}),
    "a renewal naming its job by a list": (
        "scheduler.lease_renew",
        {"job_id": ["q"], "lease_id": "L", "lease_seqs": 5}),
}


@pytest.mark.parametrize("label", sorted(MALFORMED))
def test_a_malformed_record_is_refused_in_the_reducers_words(tmp_path,
                                                             label):
    action, payload = MALFORMED[label]
    log, s = _world(tmp_path)
    s.enqueue(job_id="q", work_digest=digest({"w": "q"}), submitter="owner")
    log.append(actor="owner", action=action, payload=payload,
               target=about(action, payload) or "q")
    with pytest.raises(SchedulerError, match=r"^seq \d+: "):
        _fresh(log).load()


# ---- AUD-069: how far one grant of possession reaches ---------------------
def test_dispatch_hands_out_no_lease_past_the_bound(tmp_path):
    log, s = _world(tmp_path)
    _ready(s, "j")
    head = s.at_seq()
    with pytest.raises(SchedulerError, match="bound on one grant"):
        s.dispatch(job_id="j", worker="w", lease_id="L",
                   lease_seqs=MAX_LEASE_SEQS + 1)
    assert s.at_seq() == head            # nothing was written
    job = s.dispatch(job_id="j", worker="w", lease_id="L",
                     lease_seqs=MAX_LEASE_SEQS)
    assert job.lease_expires_after_seq - job.updated_seq == MAX_LEASE_SEQS
    assert _fresh(log).load().get("j").state is JobState.DISPATCHED
    assert not _second(log).anomalies


def test_a_renewal_reaches_no_farther_than_the_bound(tmp_path):
    log, s = _world(tmp_path)
    _ready(s, "j")
    s.dispatch(job_id="j", worker="w", lease_id="L", lease_seqs=5)
    head = s.at_seq()
    with pytest.raises(SchedulerError, match="bound on one grant"):
        s.renew_lease(job_id="j", worker="w", lease_id="L",
                      lease_seqs=MAX_LEASE_SEQS + 1)
    assert s.at_seq() == head            # refused before it was durable
    end = s.get("j").lease_expires_after_seq
    log.append(actor="w", action="scheduler.lease_renew", target="j",
               payload={"job_id": "j", "lease_id": "L",
                        "lease_seqs": MAX_LEASE_SEQS + 1})
    with pytest.raises(SchedulerError, match="bound on one grant"):
        _fresh(log).load()
    sub = _second(log)
    assert sub.jobs["j"]["lease_expires_after_seq"] == end
    assert [a for a in sub.anomalies if "'j'" in a], sub.anomalies


def test_a_renewal_at_the_bound_replays_in_both_readers(tmp_path):
    log, s = _world(tmp_path)
    _ready(s, "j")
    s.dispatch(job_id="j", worker="w", lease_id="L", lease_seqs=5)
    job = s.renew_lease(job_id="j", worker="w", lease_id="L",
                        lease_seqs=MAX_LEASE_SEQS)
    assert job.lease_expires_after_seq == job.updated_seq + MAX_LEASE_SEQS
    assert _fresh(log).load().get("j").lease_renewals == 1
    sub = _second(log)
    assert sub.jobs["j"]["lease_expires_after_seq"] == \
        job.lease_expires_after_seq and not sub.anomalies


def _dispatch_record(log: EventLog, *, end) -> None:
    log.append(actor="mallory", action="scheduler.transition", target="d",
               payload={"job_id": "d", "src": "READY", "dst": "DISPATCHED",
                        "reason": "mine", "lease_id": "Lm",
                        "lease_holder": "mallory", "task_id": None,
                        "lease_expires_after_seq": end,
                        "lease_renewals": 0, "attempts": 1})


def test_a_dispatch_record_naming_its_own_end_is_refused(tmp_path):
    """Measured before the fix: the record below held job d to seq 2**62,
    and reconcile never reclaimed it; the second reader noted nothing."""
    log, s = _world(tmp_path)
    _ready(s, "d")
    _dispatch_record(log, end=2 ** 62)
    with pytest.raises(JobTransitionError, match="past the 1000000"):
        _fresh(log).load()
    sub = _second(log)
    assert sub.jobs["d"]["state"] == "READY"
    assert [a for a in sub.anomalies if "'d'" in a], sub.anomalies


def test_a_dispatch_record_with_an_end_the_writer_could_write_replays(
        tmp_path):
    """Control: the same record, with the end its position allows."""
    log, s = _world(tmp_path)
    _ready(s, "d")
    _dispatch_record(log, end=s.at_seq() + 1 + 50)
    assert _fresh(log).load().get("d").lease_holder == "mallory"
    sub = _second(log)
    assert sub.jobs["d"]["state"] == "DISPATCHED" and not sub.anomalies


# ---- AUD-375: whose a hand-out is, and a lease that is new -----------------
def _handed_out(log: EventLog, **changed) -> None:
    """The record of a hand-out of job "h" as dispatch() writes it, but for
    ``changed``; ``None`` leaves a field out."""
    p = {"job_id": "h", "src": "READY", "dst": "DISPATCHED", "attempts": 1,
         "lease_id": "L1", "lease_holder": "wes", "lease_renewals": 0,
         "lease_expires_after_seq": len(log.read()) + 50,
         "reason": "leased to wes", **changed}
    log.append(actor="sched", action="scheduler.transition", target="h",
               payload={k: v for k, v in p.items() if v is not None})


@pytest.mark.parametrize("changed, words", [
    ({"lease_holder": None}, "names no lease_holder"),
    ({"lease_holder": ""}, "names no lease_holder"),
    ({"lease_id": None}, "names no lease_id"),
    ({"lease_id": ""}, "names no lease_id"),
    ({"lease_id": "", "lease_holder": ""},
     "names no lease_holder and no lease_id"),
    ({"lease_renewals": -1}, "was renewed -1 times"),
    ({"lease_renewals": -1000}, "was renewed -1000 times"),
    ({"lease_renewals": 1}, "was renewed 1 times"),
], ids=str)
def test_a_hand_out_names_its_holder_and_a_new_lease(tmp_path, changed,
                                                     words):
    """One to nobody was folded by both readers. So was one whose lease had
    been renewed -1000 times, and 16 is what bounds how often it may be."""
    log, s = _world(tmp_path)
    _ready(s, "h")
    _handed_out(log, **changed)
    with pytest.raises(JobTransitionError, match=re.escape(words)):
        _fresh(log).load()
    sub = _second(log)
    assert sub.jobs["h"]["state"] == "READY"
    assert len(sub.anomalies) == 1, sub.anomalies
    assert "nobody has renewed a new lease" in sub.anomalies[0]


@pytest.mark.parametrize("changed", [{}, {"lease_renewals": None}], ids=str)
def test_a_hand_out_as_its_writer_writes_it_is_taken(tmp_path, changed):
    """The control, and one that leaves the count out: the job's own, which
    is none since it was queued."""
    log, s = _world(tmp_path)
    _ready(s, "h")
    _handed_out(log, **changed)
    job = _fresh(log).load().get("h")
    assert (job.lease_holder, job.lease_id, job.lease_renewals) == (
        "wes", "L1", 0)
    sub = _second(log)
    assert sub.jobs["h"]["state"] == "DISPATCHED" and not sub.anomalies


@pytest.mark.parametrize("worker, lease_id", [("", "L1"), ("wes", "")])
def test_the_queue_hands_nothing_out_to_nobody(tmp_path, worker, lease_id):
    log, s = _world(tmp_path)
    _ready(s, "h")
    before = len(log.read())
    with pytest.raises(JobTransitionError, match="is handed out and the"):
        s.dispatch(job_id="h", worker=worker, lease_id=lease_id,
                   lease_seqs=50)
    assert len(log.read()) == before
    assert _fresh(log).load().get("h").state is JobState.READY


# ---- AUD-070: a priority as set_priority writes it ------------------------
def _priority_record(log: EventLog, value) -> None:
    log.append(actor="sched", action="scheduler.priority", target="p",
               payload={"job_id": "p", "priority": value,
                        "role": "SCHEDULER", "reason": "urgent"})


@pytest.mark.parametrize("bad", ["0", 0.7, True, None, "abc"])
def test_a_priority_the_writer_refuses_is_refused_on_replay(tmp_path, bad):
    log, s = _world(tmp_path)
    s.enqueue(job_id="p", work_digest=digest({"w": "p"}), submitter="owner")
    with pytest.raises(SchedulerError, match="priority must be an int"):
        s.set_priority(job_id="p", priority=bad, actor="sched",
                       role="SCHEDULER", reason="urgent")
    _priority_record(log, bad)
    with pytest.raises(SchedulerError, match="priority must be an int"):
        _fresh(log).load()


@pytest.mark.parametrize("bad", [99, -1, "0", 0.7, True])
def test_the_second_reader_refuses_a_priority_the_primary_refuses(tmp_path,
                                                                  bad):
    log, s = _world(tmp_path)
    s.enqueue(job_id="p", work_digest=digest({"w": "p"}), submitter="owner")
    _priority_record(log, bad)
    with pytest.raises(SchedulerError):
        _fresh(log).load()
    sub = _second(log)
    assert sub.jobs["p"]["priority"] == MAX_PRIORITY
    assert [a for a in sub.anomalies if "'p'" in a], sub.anomalies


@pytest.mark.parametrize("bad", [99, "0"])
def test_the_second_reader_refuses_an_enqueue_at_a_priority_out_of_range(
        tmp_path, bad):
    log, _ = _world(tmp_path)
    _enqueue_record(log, "forged", priority=bad)
    with pytest.raises(SchedulerError):
        _fresh(log).load()
    sub = _second(log)
    assert "forged" not in sub.jobs and sub.anomalies


@pytest.mark.parametrize("reason", ["", None, 7, ["urgent"]],
                         ids=["empty", "null", "a number", "a list"])
def test_a_raise_that_says_no_why_is_refused_by_both_readers(tmp_path, reason):
    """AUD-374. The second reader said nothing of a raise with no reason, and
    the first took a number for one. To lower a job's urgency needs none."""
    log, s = _world(tmp_path)
    s.enqueue(job_id="p", work_digest=digest({"w": "p"}), submitter="owner",
              priority=5)
    for priority in (6, 4):
        log.append(actor="sched", action="scheduler.priority", target="p",
                   payload={"job_id": "p", "priority": priority,
                            "role": "SCHEDULER", "reason": reason})
        if priority == 6:
            assert _fresh(log).load().get("p").priority == 6
            assert not _second(log).anomalies
    with pytest.raises(SchedulerError, match="with no reason"):
        _fresh(log).load()
    sub = _second(log)
    assert sub.jobs["p"]["priority"] == 6
    assert len(sub.anomalies) == 1, sub.anomalies
    assert "is raised to priority 4 for the reason" in sub.anomalies[0]


def test_a_raise_the_policy_allows_replays_in_both_readers(tmp_path):
    """Control: the scheduler raising a job, with a reason, as it may."""
    log, s = _world(tmp_path)
    s.enqueue(job_id="p", work_digest=digest({"w": "p"}), submitter="owner")
    s.set_priority(job_id="p", priority=0, actor="sched", role="SCHEDULER",
                   reason="urgent")
    assert _fresh(log).load().get("p").priority == 0
    sub = _second(log)
    assert sub.jobs["p"]["priority"] == 0 and not sub.anomalies


# ---- AUD-265: what dispatch() and report() refuse, and what a move carries -
def _move_record(log: EventLog, job: str, src: str, dst: str, *,
                 actor: str = "sched", **more) -> None:
    log.append(actor=actor, action="scheduler.transition", target=job,
               payload={"job_id": job, "src": src, "dst": dst,
                        "reason": "r", **more})


def _head(log: EventLog) -> int:
    return log.head().seq


def _refused_by_both(log: EventLog, job: str, state: str, first: str,
                     second: str) -> None:
    """``job`` is still in ``state`` for the second reader, and the first
    does not load the history."""
    with pytest.raises(SchedulerError, match=re.escape(first)):
        _fresh(log).load()
    sub = _second(log)
    assert sub.jobs[job]["state"] == state
    (said,) = sub.anomalies
    assert f"job {job!r}" in said and second in said, said


def _hand_out(log: EventLog, job: str, **more) -> None:
    _move_record(log, job, "READY", "DISPATCHED", lease_id="L",
                 lease_holder="w", task_id=None, lease_renewals=0,
                 lease_expires_after_seq=_head(log) + 50, **more)


@pytest.mark.parametrize("field, value", [
    ("attempts", True), ("attempts", 1.0), ("attempts", "1"),
    ("lease_renewals", False), ("lease_renewals", 0.0),
    ("lease_renewals", "0"), ("lease_expires_after_seq", 40.0),
    ("lease_expires_after_seq", "40")])
def test_a_hand_out_counts_in_whole_numbers(tmp_path, field, value):
    """AUD-071, on the move that writes these. A record of another move is
    refused for carrying them at all (AUD-265), and so says nothing of what
    they may be. Each of these is a number the record may hold, in a form its
    writer never gives it."""
    log, s = _world(tmp_path)
    _ready(s, "j")
    hand = {"lease_id": "L", "lease_holder": "w", "task_id": None,
            "lease_renewals": 0, "lease_expires_after_seq": 40,
            "attempts": 1}
    before = log.path.read_bytes()
    _move_record(log, "j", "READY", "DISPATCHED", **{**hand, field: value})
    with pytest.raises(SchedulerError, match=f"records {field} "):
        _fresh(log).load()
    asked = EventLog(tmp_path / "as-its-writer-gives-it.jsonl")
    asked.path.write_bytes(before)
    _move_record(asked, "j", "READY", "DISPATCHED", **hand)
    assert _fresh(asked).load().get("j").attempts == 1


def test_no_job_is_handed_out_before_what_it_waits_on(tmp_path):
    log, s = _world(tmp_path)
    s.enqueue(job_id="a", work_digest=digest({"w": "a"}), submitter="owner")
    s.enqueue(job_id="b", work_digest=digest({"w": "b"}), submitter="owner",
              depends_on=("a",))
    s.mark_ready("b")
    with pytest.raises(JobTransitionError, match="waiting on a"):
        s.dispatch(job_id="b", worker="w", lease_id="L", lease_seqs=50)
    _hand_out(log, "b", attempts=1)
    _refused_by_both(log, "b", "READY", "is handed out before ['a']",
                     "['a'] not done")


def _retrying(tmp_path, attempts: int = 3):
    log, s = _world(tmp_path)
    s.enqueue(job_id="j", work_digest=digest({"w": "j"}), submitter="owner",
              max_attempts=attempts)
    s.reconcile()
    s.dispatch(job_id="j", worker="w", lease_id="L", lease_seqs=500)
    return log, s


def test_a_job_marked_ready_still_waits_out_its_backoff(tmp_path):
    """mark_ready() moved it, and dispatch() asked the backoff of a job in
    RETRY_WAIT alone, so it was handed out at once."""
    log, s = _retrying(tmp_path)
    s.report(job_id="j", worker="w", failure=FailureClass.TIMEOUT)
    end = s.get("j").backoff_until_seq
    assert end == s.at_seq() - 1 + backoff_for(1)
    s.mark_ready("j")
    with pytest.raises(JobTransitionError, match=f"backing off until seq "
                                                 f"{end}"):
        s.dispatch(job_id="j", worker="w", lease_id="M", lease_seqs=50)
    # taken back until it may run, as any job whose precondition fails is
    (moved,) = s.reconcile()
    assert moved.state is JobState.WAITING
    s.mark_ready("j")
    assert _head(log) == end                       # so the next lands past it
    assert s.dispatch(job_id="j", worker="w", lease_id="M",
                      lease_seqs=50).attempts == 2
    assert _fresh(log).load().get("j").attempts == 2
    assert not _second(log).anomalies


def test_a_hand_out_inside_the_backoff_is_refused_by_both_readers(tmp_path):
    log, s = _retrying(tmp_path)
    s.report(job_id="j", worker="w", failure=FailureClass.TIMEOUT)
    end = s.get("j").backoff_until_seq
    s.mark_ready("j")
    _hand_out(log, "j", attempts=2)
    assert _head(log) - 1 < end
    _refused_by_both(log, "j", "READY", f"before its backoff ends at seq "
                                        f"{end}", f"a wait until seq {end}")


def test_a_hand_out_that_counts_no_attempt_is_refused(tmp_path):
    """The count a record names is held to one more than the last. One that
    named none was folded, so a budget of one was never spent."""
    log, s = _world(tmp_path)
    _ready(s, "j")
    _hand_out(log, "j")
    _refused_by_both(log, "j", "READY", "the record counts no attempt",
                     "with no attempt counted")


@pytest.mark.parametrize("failure, ends, attempts, first, second", [
    ("VERIFICATION_FAILED: rejected", 0, 3, "after 'VERIFICATION_FAILED: "
     "rejected'; only", "after 'VERIFICATION_FAILED: rejected'"),
    ("POLICY_DENIED", 0, 3, "after 'POLICY_DENIED'; only",
     "after 'POLICY_DENIED'"),
    (None, 0, 3, "after None; only", "after None"),
    ("TIMEOUT", 0, 1, "with 1 attempts spent of 1", "with 0 attempts left"),
    ("TIMEOUT", 1, 3, "waits for its retry until seq", "until seq"),
    ("TIMEOUT", -1, 3, "waits for its retry until seq", "until seq"),
    ("TIMEOUT", 10 ** 15, 3, "waits for its retry until seq", "until seq"),
], ids=["a failed verification", "a policy refusal", "no failure named",
        "no attempt left", "a position late", "a position early", "never"])
def test_a_retry_report_does_not_write_is_refused_by_both_readers(
        tmp_path, failure, ends, attempts, first, second):
    """A failed verification put back for another try is how a pass is
    eventually obtained, and a retry's wait was whatever its record said."""
    log, _ = _retrying(tmp_path, attempts)
    _move_record(log, "j", "DISPATCHED", "RETRY_WAIT", actor="w",
                 last_failure=failure, lease_id="", lease_holder="",
                 lease_expires_after_seq=-1,
                 backoff_until_seq=_head(log) + backoff_for(1) + ends)
    _refused_by_both(log, "j", "DISPATCHED", first, second)


@pytest.mark.parametrize("failure", [FailureClass.TIMEOUT,
                                     FailureClass.TRANSIENT,
                                     FailureClass.RESOURCE_EXHAUSTED])
def test_a_retry_report_writes_replays_in_both_readers(tmp_path, failure):
    """The control, with a record of another party's landing between the read
    report() decides on and its write: the wait ends where the record says it
    does, counted from the record."""
    log, s = _retrying(tmp_path)
    real = s._append_decided

    def late(decide):
        log.append(actor="other", action="record.create", target="r",
                   payload={})
        return real(decide)
    s._append_decided = late
    job = s.report(job_id="j", worker="w", failure=failure, detail="slow")
    assert job.backoff_until_seq == job.updated_seq - 1 + backoff_for(1)
    assert _fresh(log).load().get("j").state is JobState.RETRY_WAIT
    assert not _second(log).anomalies


def test_both_readers_know_the_same_wait():
    assert [rc._job_wait(n) for n in range(24)] == \
        [backoff_for(n) for n in range(24)]


def test_a_job_with_no_attempt_left_does_not_go_back_to_the_queue(tmp_path):
    """No move leads from READY to FAILED, so it stood in the queue for good:
    dispatch() refuses it, and reconcile() could not give it up."""
    log, s = _world(tmp_path)
    s.enqueue(job_id="j", work_digest=digest({"w": "j"}), submitter="owner",
              max_attempts=1)
    s.reconcile()
    s.dispatch(job_id="j", worker="w", lease_id="L", lease_seqs=1)
    for i in range(3):
        log.append(actor="other", action="record.create", target=f"r{i}",
                   payload={})
    before = log.path.read_bytes()
    with pytest.raises(JobTransitionError, match="with none left has failed"):
        s.transition(job_id="j", dst=JobState.READY, actor="sched")
    assert log.path.read_bytes() == before
    copy = EventLog(tmp_path / "copy.jsonl")
    copy.path.write_bytes(before)
    _move_record(copy, "j", "DISPATCHED", "READY")
    _refused_by_both(copy, "j", "DISPATCHED", "with none left has failed",
                     "with no attempt left")
    (gave_up,) = s.reconcile()
    assert gave_up.state is JobState.FAILED


@pytest.mark.parametrize("dst, more", [
    ("READY", {"task_id": "another"}), ("READY", {"last_failure": "x"}),
    ("READY", {"backoff_until_seq": 10 ** 9}),
    ("READY", {"lease_expires_after_seq": 9}),
    ("READY", {"lease_renewals": 0}), ("READY", {"closed_by": "v"}),
    ("CANCELLED", {"attempts": 0}), ("BLOCKED", {"closed_by": "v"}),
    ("BLOCKED", {"approved": True})])
def test_a_move_carries_only_what_its_writer_writes(tmp_path, dst, more):
    """Each field was folded from whichever record had it: a move to READY
    could rename the task a job ran, or set a backoff that never ends."""
    log, s = _world(tmp_path)
    s.enqueue(job_id="j", work_digest=digest({"w": "j"}), submitter="owner")
    _move_record(log, "j", "WAITING", dst, **more)
    (named,) = more
    _refused_by_both(log, "j", "WAITING",
                     f"WAITING -> {dst} carries {[named]}",
                     f"carries {[named]}")


@pytest.mark.parametrize("field, value", [
    ("backoff_until_seq", 10 ** 9), ("backoff_until_seq", "x"),
    ("lease_renewals", 16), ("last_failure", "TIMEOUT"),
    ("enqueued_seq", 0), ("updated_seq", 0), ("reason", "the owner's")])
def test_an_enqueue_sets_nothing_that_only_a_move_sets(tmp_path, field,
                                                       value):
    log, _ = _world(tmp_path)
    _enqueue_record(log, "forged", **{field: value})
    with pytest.raises(SchedulerError,
                       match=re.escape(f"is enqueued with {[field]} set")):
        _fresh(log).load()
    sub = _second(log)
    assert "forged" not in sub.jobs
    assert [a for a in sub.anomalies if f"with {[field]} set" in a]


def test_a_job_does_not_run_on_a_grant_whose_source_is_revoked(tmp_path):
    """readiness() asked whether the grant itself was revoked. The check the
    run then makes asks every grant it stands on, so the attempt was spent."""
    log, s = _world(tmp_path)
    s.enqueue(job_id="j", work_digest=digest({"w": "j"}), submitter="owner",
              requires_capability="leaf")
    kw = dict(action=Action.WRITE_PATHS, task_id="t", scope=("d",))
    grants = {"root": issue(capability_id="root", subject="a", issued_seq=0,
                            **kw),
              "leaf": issue(capability_id="leaf", subject="b", issued_seq=1,
                            parent_id="root", **kw)}
    at = s.at_seq()

    def asked(at_seq=at, **more):
        return s.readiness(s.get("j"), at_seq=at_seq, capabilities=(
            CapabilitySet(issued=grants, at_seq=at, **more)))
    assert asked().ready
    lost = asked(revoked=frozenset({"root"}))
    assert lost.fatal and "derives from 'root', which was revoked" in \
        lost.reason
    early = asked(at_seq=0)
    assert early.fatal and "issued at seq 1" in early.reason


# ---- AUD-266: capacity is asked where the record is written ---------------
def test_two_schedulers_hand_out_the_last_slot_once(tmp_path):
    """Each found it free and each handed out a job for it."""
    log, a = _world(tmp_path, capacity=1)
    for name in ("one", "two"):
        a.enqueue(job_id=name, work_digest=digest({"w": name}),
                  submitter="owner", resources={"slots": 1})
    a.reconcile()
    b = _fresh(log, capacity=1).load()
    real = a._append_decided

    def late(decide):
        a._append_decided = real
        b.dispatch(job_id="two", worker="wb", lease_id="Lb", lease_seqs=50)
        return real(decide)
    a._append_decided = late
    with pytest.raises(CapacityError, match="above capacity {'slots': 1}"):
        a.dispatch(job_id="one", worker="wa", lease_id="La", lease_seqs=50)
    now = _fresh(log, capacity=1).load()
    assert now.in_flight_resources() == {"slots": 1}
    assert now.get("one").state is JobState.READY
