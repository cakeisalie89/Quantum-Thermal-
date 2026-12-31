"""Durable scheduling: work that is chosen, not merely started.

WHAT A QUEUE IS NOT

An in-memory list of callables is a queue only while the process lives. When
it dies, the work does not fail -- it disappears, along with any record that
it was ever wanted. Nothing detects the loss, because the thing that would
have detected it was in the list too.

A job here is a record in the same hash-chained log as everything else. Its
position in the queue, its dependencies, its attempts, its owner and its reason
for being where it is are all projections of that log, so a restarted process
recovers the queue rather than starting an empty one.

READINESS IS A DECISION, NOT AN ARRIVAL

A job does not run because it exists. :meth:`Scheduler.readiness` asks, in
order: are the dependencies satisfied; is any of them cancelled, failed or
invalidated; has the backoff elapsed; has the cited evidence resolved; is the
required capability in force; could this executor ever hold the job; does the
policy in force permit this dispatch. A dispatch asks once more whether there
is capacity now. A job moved for one of these answers has it in its record,
and ``readiness`` gives it for any other.

What of that the log can answer is asked again of every dispatch it holds,
before the record is written and at every replay: the dependencies, the
backoff, the attempts spent, the policy (AUD-265). What a digest resolves to,
and an executor's capacity, are not in the log.

Crucially, a dependency that FAILED does not leave its dependents waiting
forever. They move to :attr:`JobState.BLOCKED`, which is a state an operator
can query, rather than sitting in WAITING looking like they are about to start.

TWO STATE MACHINES, ON PURPOSE

:mod:`agent_substrate.tasks` owns execution lifecycle: leased, executing,
completed, verified. This module owns queue lifecycle: waiting, ready,
dispatched, retrying. They are separate because they answer different questions
and fail in different ways -- a task can be EXECUTING while its job is being
cancelled, and collapsing the two would make that race unrepresentable rather
than handled.

EVERY CLOCK IS THE LOG

Backoff, lease expiry and aging are all measured in sequence numbers, for the
same reason as in :mod:`agent_substrate.capability`: two readers of the same
log must reach the same verdict, and they do not share a clock. The one wall
time consulted is a policy's own expiry, judged at the time a record carries.

RETRY IS CLASSIFIED, NOT AUTOMATIC

:class:`FailureClass` distinguishes what may be retried from what may not. A
policy denial, a failed verification and a fabricated-evidence failure are
never retried: retrying a refusal converts it into a rate-limited refusal, and
retrying a failed verification is how a flaky pass is eventually obtained.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, FrozenSet

from . import actions
from .canonical import digest, is_digest
from .capability import CapabilityError
from .events import (
    EventLogError, judged_at, projection_fold, projection_load,
    require_extends,
)
from .policy import (Decision, Effect, PolicyDocument, PolicyRequest,
                     document, rule)

ACT_ENQUEUE = "scheduler.enqueue"
ACT_JOB_TRANSITION = "scheduler.transition"
ACT_PRIORITY = "scheduler.priority"
#: Extending a live lease. NOT a state transition: the job stays DISPATCHED
#: and only the lease's end moves, so a DISPATCHED -> DISPATCHED self-loop in
#: the machine -- which would also permit a silent re-dispatch -- is avoided.
ACT_LEASE_RENEW = "scheduler.lease_renew"

#: How many times one lease may be extended before the work has to be
#: reconsidered. A bound, not a policy: without one, a worker that keeps
#: renewing holds the job forever and the lease stops being a deadline at
#: all -- which is the failure renewal is most likely to introduce.
MAX_LEASE_RENEWALS = 16

#: The farthest one grant of possession may reach, in sequence numbers: the
#: lease a dispatch hands out, or one renewal's extension. MAX_LEASE_RENEWALS
#: bounds how many times a lease is extended; this bounds how far each grant
#: reaches. Without it the count bounded nothing: one renewal of any length,
#: or one dispatch record naming its own end, held the job past every
#: reconcile (AUD-069). With it, no attempt holds a job for more than
#: (1 + MAX_LEASE_RENEWALS) * MAX_LEASE_SEQS positions past its dispatch.
MAX_LEASE_SEQS = 1_000_000

#: Priorities are bounded and small. 0 is most urgent. An unbounded priority
#: is a denial-of-service on every other job, and a float one makes ordering
#: depend on representation.
MIN_PRIORITY = 0
MAX_PRIORITY = 9

#: A job's effective priority improves by one step for every this many
#: sequence numbers it has waited. Bounded aging is the whole starvation
#: defence: without it a stream of priority-0 work starves priority-9 work
#: forever, and with unbounded aging priority stops meaning anything.
AGING_INTERVAL = 100

#: Backoff doubles per attempt, in sequence numbers, capped here.
BACKOFF_BASE_SEQS = 4
BACKOFF_MAX_SEQS = 1024

#: Attempts allowed before a retryable failure becomes permanent.
DEFAULT_MAX_ATTEMPTS = 3

#: Refused above this. A dependency list nobody can read is not a dependency
#: list, and an unbounded one makes readiness evaluation unbounded too.
MAX_DEPENDENCIES = 64


class SchedulerError(Exception):
    """Base class. Every failure here is fail-closed."""


class JobTransitionError(SchedulerError):
    """The queue state machine forbids this move."""


class UnknownJob(SchedulerError):
    """No such job in the projection."""


class DuplicateJob(SchedulerError):
    """This job, or this idempotency key, is already present."""


class CapacityError(SchedulerError):
    """The declared resource need can never be met by this executor."""


class JobState(str, Enum):
    """Where a unit of work sits in the queue."""

    #: Enqueued; at least one dependency is not yet satisfied.
    WAITING = "WAITING"
    #: Every precondition holds; eligible for dispatch.
    READY = "READY"
    #: Handed to a worker under a lease.
    DISPATCHED = "DISPATCHED"
    #: A retryable failure; waiting for backoff to elapse.
    RETRY_WAIT = "RETRY_WAIT"
    #: The underlying work was verified.
    SUCCEEDED = "SUCCEEDED"
    #: Permanently failed, or the retry budget is spent.
    FAILED = "FAILED"
    #: An upstream dependency failed, was cancelled, or was invalidated.
    #: A distinct state from FAILED because this job never ran, and an
    #: operator's next action differs completely.
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"
    #: Succeeded once, then an input it depended on changed.
    INVALIDATED = "INVALIDATED"


#: The work is finished: no further PROGRESS is possible. Not the same as
#: sealed -- a SUCCEEDED job can still have a fact recorded about it, namely
#: that one of its inputs later changed. Collapsing the two distinctions is
#: what made the task machine's equivalent edge unreachable while the table
#: still declared it.
TERMINAL: FrozenSet[JobState] = frozenset({
    JobState.SUCCEEDED, JobState.FAILED, JobState.BLOCKED,
    JobState.CANCELLED, JobState.INVALIDATED,
})

#: States in which a job is neither finished nor running: it is the
#: scheduler's outstanding work.
PENDING: FrozenSet[JobState] = frozenset({
    JobState.WAITING, JobState.READY, JobState.RETRY_WAIT,
})


class FailureClass(str, Enum):
    """Why an attempt did not succeed. Decides whether it may be retried."""

    #: Deterministic. The same inputs will fail the same way.
    PERMANENT = "PERMANENT"
    #: Infrastructure: a disk, a socket, a runner that went away.
    TRANSIENT = "TRANSIENT"
    TIMEOUT = "TIMEOUT"
    RESOURCE_EXHAUSTED = "RESOURCE_EXHAUSTED"
    CANCELLED = "CANCELLED"
    #: The policy in force refused it.
    POLICY_DENIED = "POLICY_DENIED"
    #: A cited digest did not resolve, or artifacts did not re-derive.
    EVIDENCE_FAILED = "EVIDENCE_FAILED"
    #: An independent verifier rejected the result.
    VERIFICATION_FAILED = "VERIFICATION_FAILED"
    #: The attempt may have changed state this system does not own, so it
    #: must not be repeated. Distinct from PERMANENT, which says the same
    #: inputs will fail the same way: this one may well succeed on a retry,
    #: and that is exactly the problem -- it would perform the external
    #: action a second time. A compensating action is a human's to run.
    UNSAFE_TO_RETRY = "UNSAFE_TO_RETRY"


#: The only classes a retry may follow. Everything else is permanent, and the
#: three security-relevant ones are permanent deliberately: retrying a
#: refusal turns it into a slower refusal, and retrying a failed verification
#: is a way of eventually obtaining a pass.
RETRYABLE: FrozenSet[FailureClass] = frozenset({
    FailureClass.TRANSIENT, FailureClass.TIMEOUT,
    FailureClass.RESOURCE_EXHAUSTED,
})


@dataclass(frozen=True)
class JobEdge:
    src: JobState
    dst: JobState
    reason: str


def _edges() -> tuple:
    E = JobEdge
    pre_terminal = (JobState.WAITING, JobState.READY, JobState.DISPATCHED,
                    JobState.RETRY_WAIT)
    return (
        E(JobState.WAITING, JobState.READY, "every precondition holds"),
        E(JobState.WAITING, JobState.BLOCKED,
          "a dependency will never satisfy"),
        E(JobState.READY, JobState.DISPATCHED, "a worker took ownership"),
        E(JobState.READY, JobState.BLOCKED,
          "a dependency stopped satisfying before dispatch"),
        E(JobState.READY, JobState.WAITING,
          "a precondition stopped holding before dispatch"),
        E(JobState.DISPATCHED, JobState.SUCCEEDED, "the work was verified"),
        E(JobState.DISPATCHED, JobState.RETRY_WAIT,
          "a retryable failure, with attempts remaining"),
        E(JobState.DISPATCHED, JobState.FAILED,
          "a permanent failure, or the retry budget is spent"),
        E(JobState.DISPATCHED, JobState.READY,
          "the lease lapsed; the work is available again"),
        E(JobState.DISPATCHED, JobState.BLOCKED,
          "a dependency was invalidated while this was running"),
        E(JobState.RETRY_WAIT, JobState.READY, "the backoff elapsed"),
        E(JobState.RETRY_WAIT, JobState.FAILED,
          "the retry budget was withdrawn"),
        E(JobState.RETRY_WAIT, JobState.BLOCKED,
          "a dependency stopped satisfying while waiting to retry"),
        # An input changed after the work was accepted.
        E(JobState.SUCCEEDED, JobState.INVALIDATED,
          "an input this job depended on changed"),
        *[E(s, JobState.CANCELLED, "cancelled before it could finish")
          for s in pre_terminal],
    )


EDGES: tuple = _edges()
_BY_PAIR = {(e.src, e.dst): e for e in EDGES}
INITIAL: JobState = JobState.WAITING

#: Leaving DISPATCHED with a verdict about the attempt. These are the moves
#: :meth:`Scheduler.report` guards, and the ones replay has to guard too --
#: see :func:`reauthorize_job_edge`.
OUTCOME_STATES: FrozenSet[JobState] = frozenset({
    JobState.SUCCEEDED, JobState.RETRY_WAIT, JobState.FAILED,
})

#: States with no outgoing edge at all. DERIVED from the table, so the guard
#: and the table cannot disagree.
SEALED: FrozenSet[JobState] = frozenset(
    s for s in JobState if not any(e.src is s for e in EDGES))


def _can_still_succeed() -> FrozenSet[JobState]:
    """States from which SUCCEEDED is still reachable, by backward search.

    Derived from the edge table for the same reason :data:`SEALED` is: a
    hand-written list beside the table is a second place to forget, and the
    two would drift the first time an edge changed.
    """
    reachable = {JobState.SUCCEEDED}
    changed = True
    while changed:
        changed = False
        for e in EDGES:
            if e.dst in reachable and e.src not in reachable:
                reachable.add(e.src)
                changed = True
    return frozenset(reachable)


#: A dependency in any state OUTSIDE this set can never succeed, so anything
#: depending on it can never become ready.
CAN_STILL_SUCCEED: FrozenSet[JobState] = _can_still_succeed()


def find_edge(src: JobState, dst: JobState) -> JobEdge | None:
    return _BY_PAIR.get((src, dst))


def allowed_targets(src: JobState) -> FrozenSet[JobState]:
    return frozenset(e.dst for e in EDGES if e.src == src)


@dataclass(frozen=True)
class Job:
    """One scheduled unit of work. Identity is stable across everything."""

    job_id: str
    #: What the job is FOR, as a content digest. Two enqueues of the same work
    #: under one idempotency key must describe the same thing, and this is
    #: what makes that checkable rather than assumed.
    work_digest: str
    submitter: str
    priority: int = MAX_PRIORITY
    state: JobState = INITIAL
    revision: int = 0
    #: job_ids that must succeed first.
    depends_on: tuple = ()
    #: Evidence digests that must resolve before this may be dispatched.
    requires_evidence: tuple = ()
    #: A capability that must be live at dispatch, or None.
    requires_capability: str | None = None
    #: Declared resource need, e.g. ``{"slots": 1}``.
    resources: dict = field(default_factory=dict)
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    attempts: int = 0
    #: Log position before which a retry may not be dispatched.
    backoff_until_seq: int = -1
    idempotency_key: str | None = None
    #: The execution-side task this job dispatched, once there is one.
    task_id: str | None = None
    lease_id: str | None = None
    lease_holder: str | None = None
    lease_expires_after_seq: int = -1
    #: How many times the current lease has been extended. Reset on every
    #: dispatch, because a new lease is a new lease.
    lease_renewals: int = 0
    last_failure: str | None = None
    enqueued_seq: int = -1
    updated_seq: int = -1
    reason: str = ""

    def to_record(self) -> dict:
        return {
            "job_id": self.job_id, "work_digest": self.work_digest,
            "submitter": self.submitter, "priority": self.priority,
            "state": self.state.value, "revision": self.revision,
            "depends_on": list(self.depends_on),
            "requires_evidence": list(self.requires_evidence),
            "requires_capability": self.requires_capability,
            "resources": dict(sorted(self.resources.items())),
            "max_attempts": self.max_attempts, "attempts": self.attempts,
            "backoff_until_seq": self.backoff_until_seq,
            "idempotency_key": self.idempotency_key,
            "task_id": self.task_id, "lease_id": self.lease_id,
            "lease_holder": self.lease_holder,
            "lease_expires_after_seq": self.lease_expires_after_seq,
            "lease_renewals": self.lease_renewals,
            "last_failure": self.last_failure,
            "enqueued_seq": self.enqueued_seq,
            "updated_seq": self.updated_seq, "reason": self.reason,
        }

    def lease_is_live(self, at_seq: int) -> bool:
        return (self.lease_id is not None
                and at_seq <= self.lease_expires_after_seq)

    def effective_priority(self, at_seq: int) -> int:
        """Priority improved by waiting. Deterministic in the log position.

        A pure function of ``(priority, enqueued_seq, at_seq)``, so two
        readers of the same log compute the same order -- which is the
        property that makes the queue reproducible after a restart.
        """
        if self.enqueued_seq < 0:
            return self.priority
        waited = max(0, at_seq - self.enqueued_seq)
        return max(MIN_PRIORITY, self.priority - waited // AGING_INTERVAL)


@dataclass(frozen=True)
class Readiness:
    """Why a job may or may not be dispatched right now."""

    ready: bool
    #: Set when the job can never become ready and must be BLOCKED.
    fatal: bool = False
    reason: str = ""
    blocked_by: tuple = ()

    def to_record(self) -> dict:
        return {"ready": self.ready, "fatal": self.fatal,
                "reason": self.reason, "blocked_by": list(self.blocked_by)}


def backoff_for(attempt: int) -> int:
    """Sequence numbers to wait before attempt ``attempt`` may be retried."""
    if attempt < 1:
        return 0
    return min(BACKOFF_MAX_SEQS, BACKOFF_BASE_SEQS * (2 ** (attempt - 1)))


def default_policy(policy_id: str = "scheduler.default") -> PolicyDocument:
    """A minimal, explicit scheduling policy.

    Offered as a starting point, not as a default that applies when nobody
    published one: :class:`Scheduler` requires a policy store and refuses to
    dispatch under a policy that was never published. A scheduler with an
    implicit policy has no policy.
    """
    return document(
        policy_id=policy_id, version=1,
        description=("Baseline scheduling policy: anyone may enqueue and "
                     "dispatch; only the SCHEDULER role may raise priority."),
        rules=(
            rule(rule_id="deny-priority-escalation-by-workers",
                 effect=Effect.DENY, actions=("scheduler.raise_priority",),
                 subjects=("*",), roles=("WORKER", "SUBMITTER"),
                 resources=("*",),
                 reason=("only the scheduler may make work more urgent; "
                         "otherwise every submitter is priority 0")),
            rule(rule_id="allow-scheduling", effect=Effect.ALLOW,
                 actions=("scheduler.enqueue", "scheduler.dispatch",
                          "scheduler.raise_priority", "scheduler.cancel"),
                 subjects=("*",), roles=("*",), resources=("*",),
                 reason="baseline: scheduling operations are permitted"),
        ))


@dataclass(frozen=True)
class _ProbeEvent:
    """An event that has not been written, for :meth:`Scheduler._dry_run`.

    Carries exactly the four fields a reducer reads. Deliberately not an
    ``Event``: an Event has a hash and a prev_hash and belongs to a chain,
    and building one here would produce something that looks durable and is
    not.
    """

    seq: int
    actor: str
    action: str
    target: str
    payload: dict
    #: The clock reading the record will carry, and its gate is judged at
    #: (AUD-099): a dry run judges a policy's expiry as the replay of the
    #: written record will.
    wall_time: float


class _KeyBound(Exception):
    """Under the writer lock: the key an enqueue carries was bound since the
    enqueue checked it (AUD-097)."""


class Scheduler:
    """The durable queue. Every decision is a projection of the log."""

    def __init__(self, log, *, policy, policy_id: str,
                 capacity: dict | None = None):
        self.log = log
        #: A :class:`~agent_substrate.policy.PolicyStore`. Mandatory: a
        #: scheduler whose policy is optional is a scheduler with no policy in
        #: the one deployment where it matters.
        self.policy = policy
        self.policy_id = policy_id
        #: Resource ceilings this executor can actually satisfy.
        self.capacity = dict(capacity or {"slots": 1})
        self._jobs: dict = {}
        self._keys: dict = {}
        self._loaded_through = -1
        #: The seq of the last event READ from the log, this reducer's or
        #: anybody's. Distinct from ``_loaded_through``, which advances only
        #: on scheduler events: the conditional append compares against the
        #: LOG's head, and a policy record between two job records moves that
        #: head without moving this projection.
        self._seen_through = -1
        #: The hash of the record at ``_seen_through``: what a catch-up holds
        #: the log to (events.require_extends).
        self._seen_hash: str | None = None
        #: An anchor at ``_seen_through``, so catching up costs O(new) rather
        #: than O(history). None means "no cheap position": the next
        #: catch-up does a full verified read and establishes one.
        self._anchor = None
        #: The latest wall time the history folded so far has reached. A
        #: policy's expiry is judged at a record's own time or this, whichever
        #: is later (events.judged_at, D-2026-168), so a clock set back
        #: revives nothing (AUD-099).
        self._latest_wall: float | None = None

    # ---- projection ----------------------------------------------------
    @projection_load
    def load(self) -> "Scheduler":
        """Rebuild the queue from the verified log. Fail closed."""
        report, events = self.log.read_verified()
        report.raise_if_bad()
        self._jobs = {}
        self._keys = {}
        self._loaded_through = -1
        self._seen_through = -1
        self._seen_hash = None
        self._anchor = None
        self._latest_wall = None
        for ev in events:
            self.apply(ev)
        self._reanchor(report)
        return self

    def _reanchor(self, report) -> None:
        """Take an anchor at the position this projection has reached: the
        head of the verified read it just folded, from that read's bytes."""
        self._anchor = report.verified_anchor

    @projection_fold
    def catch_up(self, *, force: bool = False) -> "Scheduler":
        """Fold in everything appended since this projection last read.

        WHY A PROJECTION HAS TO DO THIS BEFORE IT DECIDES

        Two processes each loaded this queue, each saw a job READY, and each
        appended a transition out of READY. Both appends were correct on
        their own terms -- the lock was held, the chain verified -- and the
        log was then permanently unreplayable, because the second record
        moves a job from a state the replay has already left. Four workers
        reproduced it on the first attempt.

        ``force`` skips the cheap early-out. The witness file can legitimately
        lag the log (a crash between the append and the witness update), and
        a caller that has just been told the head moved must not consult it.
        """
        if not force:
            witness = None
            try:
                witness = self.log.head()
            except Exception:            # noqa: BLE001 - unreadable: do the work
                witness = None
            if witness is not None and witness.seq <= self._seen_through:
                return self
        self._fold_new()
        return self

    @projection_fold
    def _fold_new(self) -> None:
        """Fold everything this projection has not seen, in O(new).

        Anchored. A full read here made every governed operation cost the
        whole history, which is the quadratic defect this package has
        already recorded twice -- and it is exactly the shape that hides,
        because nothing is wrong with any single operation.

        Falls back to a full verified read when there is no anchor, or when
        the anchor no longer describes the bytes at its offset. The fallback
        is strictly stronger, and it re-establishes a position -- provided
        the log still holds the record this projection last saw; a history
        rewritten below it is refused, not folded onto (AUD-006).
        """
        if self._anchor is not None:
            try:
                events, moved = self.log.advance(self._anchor)
            except EventLogError:
                # The log was rewritten, rotated or truncated under us. A
                # full pass will either succeed or refuse, and either answer
                # is better than continuing from an anchor into bytes that
                # are no longer the ones it described.
                self._anchor = None
            else:
                require_extends(events, self._seen_through, self._seen_hash,
                                after=moved)
                self._anchor = moved
                for ev in events:
                    # The anchor can legitimately lag this projection by the
                    # records it appended itself, so the tail is filtered by
                    # seq rather than assumed to be new. Folding a record
                    # twice is not a slow path, it is a wrong one.
                    if ev.seq > self._seen_through:
                        self.apply(ev)
                return
        report, events = self.log.read_verified()
        report.raise_if_bad()
        require_extends(events, self._seen_through, self._seen_hash)
        for ev in events:
            if ev.seq > self._seen_through:
                self.apply(ev)
        self._reanchor(report)

    @actions.asks_filing("scheduler", SchedulerError)
    def apply(self, ev) -> bool:
        """Fold one event in. True when it was a scheduler event."""
        p = ev.payload
        # The time a policy's expiry is judged at for this record: its own
        # reading, or the latest the history had reached before it.
        at = judged_at(self._latest_wall, ev.wall_time)
        if ev.action == ACT_ENQUEUE:
            try:
                job = job_from_record(p.get("job"))
            except SchedulerError as exc:
                # Named by position, like every other refusal of the fold.
                raise SchedulerError(f"seq {ev.seq}: {exc}") from exc
            if job.job_id in self._jobs:
                raise DuplicateJob(
                    f"seq {ev.seq}: job {job.job_id!r} enqueued twice; a "
                    "second enqueue would silently replace the first one's "
                    "attempts and lease")
            self._reauthorize_enqueue(job, ev, at)
            job = replace(job, enqueued_seq=ev.seq, updated_seq=ev.seq,
                          revision=1)
            self._jobs[job.job_id] = job
            if job.idempotency_key:
                self._keys[job.idempotency_key] = (job.job_id,
                                                   job.work_digest)
        elif ev.action == ACT_JOB_TRANSITION:
            cur = self._named_job(ev, p)
            src = _job_state(p.get("src"), ev.seq, "src")
            dst = _job_state(p.get("dst"), ev.seq, "dst")
            if cur.state is not src:
                raise JobTransitionError(
                    f"seq {ev.seq}: {cur.job_id!r} is {cur.state.value}, but "
                    f"the record moves it from {src.value}")
            # Re-authorize on replay: a transition the machine forbids today
            # is not applied, so a forged record cannot become state merely by
            # appearing in the file.
            edge = check_edge(src, dst, cur.job_id)
            reauthorize_job_edge(cur, dst, p, actor=ev.actor, seq=ev.seq)
            if dst is JobState.DISPATCHED:
                self._reauthorize_dispatch(cur, ev, at)
            elif dst is JobState.CANCELLED:
                self._reauthorize_cancel(cur, ev, at)
            self._jobs[cur.job_id] = _apply_edge(cur, edge, p, seq=ev.seq)
        elif ev.action == ACT_LEASE_RENEW:
            self._apply_renewal(ev, p)
        elif ev.action == ACT_PRIORITY:
            cur = self._named_job(ev, p)
            # As set_priority writes it: an int in bounds, never a value
            # converted into one. Read through int(), "0", 0.7 and True were
            # priorities the writer refuses, and "abc" raised ValueError out
            # of the fold (AUD-070).
            new = p.get("priority")
            _require_priority(new)
            self._reauthorize_priority(cur, new, ev, at)
            self._jobs[cur.job_id] = replace(
                cur, priority=new, revision=cur.revision + 1,
                updated_seq=ev.seq,
                reason=p.get("reason", "priority changed"))
        else:
            # Another subsystem's record. Not folded, still SEEN: the
            # conditional append compares against the log's head, and a
            # projection that only tracked its own records would think the
            # head was where it left it and be refused on every write.
            why = actions.unknown_refusal(ev)
            if why is not None:
                raise SchedulerError(why)
            self._saw(ev)
            return False
        self._loaded_through = ev.seq
        self._saw(ev)
        return True

    def _saw(self, ev) -> None:
        # A dry run's _ProbeEvent has no hash: it was never written, and the
        # probe projection that folds it is thrown away.
        if ev.seq > self._seen_through:
            self._seen_through = ev.seq
            self._seen_hash = getattr(ev, "hash", None)
            self._latest_wall = judged_at(self._latest_wall, ev.wall_time)

    def _named_job(self, ev, p: dict) -> Job:
        """The job a record names, or the refusal that it names none.

        A record naming no job, or one no enqueue introduced, raised the
        dictionary's KeyError out of the fold, where every refusal this
        reducer makes is a SchedulerError (AUD-071; AUD-058's class).
        """
        jid = p.get("job_id")
        if not isinstance(jid, str) or jid not in self._jobs:
            raise UnknownJob(
                f"seq {ev.seq}: {ev.action} names job {jid!r}, which no "
                "enqueue introduced")
        return self._jobs[jid]

    def _apply_renewal(self, ev, p: dict) -> None:
        """Extend a live lease, deciding every term from the replay's state.

        WHY RENEWAL NEEDED A RULE OF ITS OWN

        Without renewal, a lease has to be sized for the worst case: a worker
        with an hour of work takes an hour-long lease, and a worker that dies
        in the first minute holds the job for fifty-nine more. Renewal lets
        the lease be sized for the COMMON case, which is what makes lapse a
        useful signal rather than a formality.

        It also introduces the one way a lease can stop meaning anything, so
        each of these is a refusal rather than a validation:

        * a lease that has LAPSED may not be renewed. By then
          :meth:`reconcile` may already have returned the work to READY and
          dispatched it elsewhere, and a renewal would restore ownership the
          scheduler had taken away. Renewal extends possession; it never
          re-acquires it.
        * the renewal must come from the holder, and cite the CURRENT
          ``lease_id``. A worker back from the dead holds an old id, and that
          is precisely how it is told apart from the live one.
        * the new end is computed HERE, from ``ev.seq``, and never read from
          the record. A record that named its own expiry could name any, so
          the payload carries a REQUEST (``lease_seqs``) and the replay
          decides what that means from where it is standing.
        * renewals are counted and bounded. Otherwise a worker holds the job
          forever by asking often enough, which is the same as no lease.
        * and each renewal is bounded in length, by MAX_LEASE_SEQS. Otherwise
          asking once is enough (AUD-069).
        """
        named = p.get("job_id")
        cur = self._jobs.get(named) if isinstance(named, str) else None
        if cur is None:
            raise SchedulerError(
                f"seq {ev.seq}: lease renewal names unknown job "
                f"{p.get('job_id')!r}")
        if cur.state is not JobState.DISPATCHED:
            raise JobTransitionError(
                f"seq {ev.seq}: {cur.job_id!r} is {cur.state.value}; only a "
                "DISPATCHED job holds a lease that could be renewed")
        if cur.lease_holder != ev.actor:
            raise JobTransitionError(
                f"seq {ev.seq}: {ev.actor!r} renewed a lease held by "
                f"{cur.lease_holder!r}. Ownership is not something the "
                "record gets to assert about itself")
        if p.get("lease_id") != cur.lease_id:
            raise JobTransitionError(
                f"seq {ev.seq}: renewal cites lease {p.get('lease_id')!r} and "
                f"{cur.job_id!r} holds {cur.lease_id!r}. A worker returning "
                "from the dead carries the old id, and that is how it is "
                "told apart from the live holder")
        if not cur.lease_is_live(ev.seq):
            raise JobTransitionError(
                f"seq {ev.seq}: lease {cur.lease_id!r} lapsed after seq "
                f"{cur.lease_expires_after_seq}. A lapsed lease is not "
                "renewed, it is lost: the work may already be somebody "
                "else's, and renewal would take it back without saying so")
        if cur.lease_renewals >= MAX_LEASE_RENEWALS:
            raise JobTransitionError(
                f"seq {ev.seq}: lease {cur.lease_id!r} has been renewed "
                f"{cur.lease_renewals} times, at the {MAX_LEASE_RENEWALS} "
                "bound. Work that cannot finish inside that many extensions "
                "needs to be reconsidered rather than held")
        seqs = p.get("lease_seqs")
        if not isinstance(seqs, int) or isinstance(seqs, bool) or seqs < 1:
            raise SchedulerError(
                f"seq {ev.seq}: lease_seqs must be an int >= 1, got {seqs!r}")
        if seqs > MAX_LEASE_SEQS:
            raise SchedulerError(
                f"seq {ev.seq}: a renewal of {seqs} positions reaches past "
                f"the {MAX_LEASE_SEQS} bound on one grant; the renewal count "
                "bounds possession only while each renewal is bounded too")
        new_end = ev.seq + seqs
        if new_end <= cur.lease_expires_after_seq:
            raise SchedulerError(
                f"seq {ev.seq}: renewing to {new_end} would not extend a "
                f"lease that already runs to {cur.lease_expires_after_seq}; "
                "a renewal that shortens is a caller misunderstanding what "
                "it asked for")
        self._jobs[cur.job_id] = replace(
            cur, lease_expires_after_seq=new_end,
            lease_renewals=cur.lease_renewals + 1,
            revision=cur.revision + 1, updated_seq=ev.seq,
            reason=f"lease extended to seq {new_end}")

    def _reauthorize_enqueue(self, job: Job, ev, at: float) -> None:
        """An enqueue record introduces WORK. It does not assert a lifecycle.

        job_from_record validates the shape of a job and nothing else, so a
        forged enqueue could name any field of one. Three of those were worth
        a demonstration each:

          * ``state: SUCCEEDED`` -- a job born finished, never leased, never
            run, never verified.
          * ``state: DISPATCHED`` with a ``lease_holder`` -- a lease nobody
            granted, which then satisfies the ownership check on the outcome
            edges and reopens that fix from underneath. A guard that can be
            supplied its own precondition is not a guard.
          * a live ``idempotency_key`` rebound to different work -- exactly
            what enqueue() refuses because it "would suppress a real request
            as if it were a retry". Replay OVERWROTE the binding, so the real
            request is the one that gets refused afterwards.

        So the lifecycle fields are pinned to what enqueue() actually
        constructs, and the rules it enforces are enforced here as well.

        Capacity is deliberately NOT re-checked: it is a property of the
        executor doing the replaying, not of the history, and a machine with
        less capacity than the one that wrote the log must still be able to
        read it.
        """
        if job.submitter != ev.actor:
            raise SchedulerError(
                f"seq {ev.seq}: job {job.job_id!r} names {job.submitter!r} as "
                f"its submitter but was appended by {ev.actor!r}; who asked "
                "for work is the log's to say")
        if job.state is not INITIAL:
            raise SchedulerError(
                f"seq {ev.seq}: job {job.job_id!r} is enqueued already in "
                f"{job.state.value}. An enqueue introduces work; every state "
                f"after {INITIAL.value} is reached by a transition that is "
                "authorized on its own terms.")
        if (job.attempts or not _whole(job.attempts)
                or job.revision or not _whole(job.revision)):
            # None, '' and [] are no count either. Each was taken for none,
            # and the first hand-out, which adds one to it, ended the replay
            # in TypeError (AUD-374).
            raise SchedulerError(
                f"seq {ev.seq}: job {job.job_id!r} is enqueued with "
                f"{job.attempts!r} attempts and revision {job.revision!r}; "
                "work that has not run has neither")
        if not _whole(job.lease_expires_after_seq):
            # A POSITION IS A WHOLE NUMBER, at enqueue as on every edge
            # (AUD-071). Compared below as one, 'x' raised TypeError out of
            # the fold.
            raise SchedulerError(
                f"seq {ev.seq}: job {job.job_id!r} is enqueued with lease "
                f"end {job.lease_expires_after_seq!r}; a position is an int")
        if (job.lease_id or job.lease_holder
                or job.lease_expires_after_seq >= 0):
            raise SchedulerError(
                f"seq {ev.seq}: job {job.job_id!r} is enqueued already "
                f"leased to {job.lease_holder!r}. Ownership is taken at "
                "dispatch; a record that arrives holding one has granted "
                "itself the thing the outcome edges check against.")
        odd = [f for f, v in _UNMOVED.items()
               if type(getattr(job, f)) is not type(v)
               or getattr(job, f) != v]
        if odd:
            raise SchedulerError(
                f"seq {ev.seq}: job {job.job_id!r} is enqueued with {odd} "
                "set, which only its moves set (AUD-265)")
        if not is_digest(job.work_digest):
            raise SchedulerError(
                f"seq {ev.seq}: job {job.job_id!r} has no work digest; "
                "without it two enqueues under one key cannot be compared")
        _require_priority(job.priority)
        if (not isinstance(job.max_attempts, int)
                or isinstance(job.max_attempts, bool)
                or job.max_attempts < 1):
            raise SchedulerError(
                f"seq {ev.seq}: job {job.job_id!r} has max_attempts "
                f"{job.max_attempts!r}; the retry budget must be an int >= 1")
        if len(job.depends_on) > MAX_DEPENDENCIES:
            raise SchedulerError(
                f"seq {ev.seq}: {len(job.depends_on)} dependencies exceeds "
                f"the {MAX_DEPENDENCIES} bound")
        # WHAT enqueue() REFUSES, REFUSED HERE AS WELL (AUD-068). The writer
        # holds every cited digest to being one and every resource need to a
        # whole, non-negative number of a named resource; replay took both as
        # given. A need that was not a number made readiness -- which is
        # total -- raise for every caller of ready_queue and reconcile, and a
        # negative one cancelled other jobs' use of the capacity it was
        # counted against. Capacity itself is still not re-checked: as above,
        # it belongs to the executor replaying, not to the history.
        for cited in job.requires_evidence:
            if not is_digest(cited):
                raise SchedulerError(
                    f"seq {ev.seq}: job {job.job_id!r} cites {cited!r}, which "
                    "is not a sha256 digest")
        for name, need in job.resources.items():
            if not isinstance(name, str) or not name:
                raise SchedulerError(
                    f"seq {ev.seq}: job {job.job_id!r} needs resource "
                    f"{name!r}; a resource is named by a non-empty str")
            if isinstance(need, bool) or not isinstance(need, int) \
                    or need < 0:
                raise SchedulerError(
                    f"seq {ev.seq}: job {job.job_id!r} needs {need!r} of "
                    f"{name!r}; a need is a whole, non-negative number")
        for field_name in ("requires_capability", "idempotency_key",
                           "task_id"):
            value = getattr(job, field_name)
            if value is not None and not isinstance(value, str):
                raise SchedulerError(
                    f"seq {ev.seq}: job {job.job_id!r} has {field_name} "
                    f"{value!r}; it is a str or nothing")
        for dep in job.depends_on:
            if not isinstance(dep, str) or not dep:
                raise SchedulerError(
                    f"seq {ev.seq}: {job.job_id!r} names dependency {dep!r}; "
                    "a dependency is a job id (AUD-071)")
            if dep == job.job_id:
                raise SchedulerError(
                    f"seq {ev.seq}: {job.job_id!r} cannot depend on itself")
            if dep not in self._jobs:
                raise SchedulerError(
                    f"seq {ev.seq}: dependency {dep!r} does not exist; a job "
                    "may not depend on something unrecorded, because nothing "
                    "would ever satisfy it")
            if self._jobs[dep].state not in CAN_STILL_SUCCEED:
                raise SchedulerError(
                    f"seq {ev.seq}: dependency {dep!r} is "
                    f"{self._jobs[dep].state.value}, from which SUCCEEDED is "
                    "unreachable; this job could never become ready and "
                    "waiting forever looks exactly like slow")
        if job.idempotency_key:
            prior = self._keys.get(job.idempotency_key)
            if prior is not None and prior[1] != job.work_digest:
                raise SchedulerError(
                    f"seq {ev.seq}: idempotency key "
                    f"{job.idempotency_key!r} already enqueued {prior[0]!r} "
                    f"for work {prior[1][:12]}; rebinding it to "
                    f"{job.work_digest[:12]} would suppress a real request "
                    "as if it were a retry")
        decision = self.policy.evaluate(
            self.policy_id,
            PolicyRequest(action="scheduler.enqueue", subject=ev.actor,
                          role="SUBMITTER", resource=job.job_id,
                          task_id=job.task_id or ""),
            at_seq=ev.seq, at_time=at)
        if not decision.allowed:
            raise SchedulerError(
                f"seq {ev.seq}: {decision.identity} refuses to enqueue "
                f"{job.job_id!r} for {ev.actor!r}: {decision.reason}")

    def _reauthorize_priority(self, job: Job, new: int, ev,
                              at: float) -> None:
        """Re-run the policy gate a RAISE went through. Or raise.

        set_priority refuses a raise the policy denies -- "raising it is a
        policy decision, not a setter". That refusal lived on the write path
        alone, so a job could be lifted to the front of the queue by
        appending the record ``set_priority`` had just rejected. Starvation
        is not a state machine violation, so nothing else here would notice.

        Evaluated against the document in force AT THIS POSITION, not
        today's, for the same reason a recorded decision is: the rules that
        governed the change are the ones that were published when it
        happened.

        The subject is the event's actor. The role is the record's claim --
        see the residual gap recorded on R26: nothing binds a scheduler
        record's declared role to the agent directory, so a policy that
        distinguishes roles is only as strong as that claim.
        """
        if new >= job.priority:
            return                       # lowering urgency needs no gate
        if not p_reason(ev.payload):
            raise SchedulerError(
                f"seq {ev.seq}: {job.job_id!r} was raised to priority {new} "
                "with no reason; 'why is this urgent' is the question an "
                "operator asks first")
        decision = self.policy.evaluate(
            self.policy_id,
            PolicyRequest(action="scheduler.raise_priority",
                          subject=ev.actor,
                          role=str(ev.payload.get("role", "")),
                          resource=job.job_id,
                          task_id=job.task_id or ""),
            at_seq=ev.seq, at_time=at)
        if not decision.allowed:
            raise SchedulerError(
                f"seq {ev.seq}: {job.job_id!r} was raised from "
                f"{job.priority} to {new} by {ev.actor!r}, and "
                f"{decision.identity} refuses it: {decision.reason}. A "
                "priority the policy denies does not become the queue's "
                "order by being written down.")

    # ---- reads ---------------------------------------------------------
    def _probe_copy(self) -> "Scheduler":
        """A throwaway projection with this one's state, for a dry run.

        The job records are frozen dataclasses and every reducer replaces
        rather than mutates, so copying the two dicts is enough: nothing the
        probe folds can reach back into this projection.
        """
        probe = Scheduler(self.log, policy=self.policy,
                          policy_id=self.policy_id,
                          capacity=dict(self.capacity))
        probe._jobs = dict(self._jobs)
        probe._keys = dict(self._keys)
        probe._loaded_through = self._loaded_through
        probe._seen_through = self._seen_through
        probe._seen_hash = self._seen_hash
        probe._latest_wall = self._latest_wall
        return probe

    def _reauthorize_dispatch(self, job: Job, ev, at: float) -> None:
        """A dispatch hands work out; the policy in force at its position
        must permit it, as readiness asks before it is written (AUD-100).

        readiness() asks whether the policy in force permits this dispatch,
        and nothing asked it again under the lock or on replay: a scheduler
        whose policy store had not read a version suspending dispatch
        handed the job out, and every load of the log held it dispatched.
        The request is readiness's own, so a dispatch the write path makes
        is one replay accepts; and the dry run under the writer lock runs
        this too, so a version published between readiness and the write
        refuses it there, with nothing written.

        And what it waited for must have come (AUD-265). dispatch() refuses a
        job whose dependencies have not succeeded, or whose backoff runs, and
        a record of the same dispatch was folded: work ran before the work it
        rests on, in a history nobody found anything wrong with.
        """
        behind = sorted(d for d in job.depends_on
                        if self._jobs[d].state is not JobState.SUCCEEDED)
        if behind:
            raise SchedulerError(
                f"seq {ev.seq}: {job.job_id!r} is handed out before {behind}, "
                "which it depends on, succeeded")
        if ev.seq - 1 < job.backoff_until_seq:
            raise SchedulerError(
                f"seq {ev.seq}: {job.job_id!r} is handed out before its "
                f"backoff ends at seq {job.backoff_until_seq}")
        decision = self.policy.evaluate(
            self.policy_id,
            PolicyRequest(action="scheduler.dispatch", subject=job.submitter,
                          role="SCHEDULER", resource=job.job_id,
                          task_id=job.task_id or ""),
            at_seq=ev.seq, at_time=at)
        if not decision.allowed:
            raise SchedulerError(
                f"seq {ev.seq}: {decision.identity} refuses to dispatch "
                f"{job.job_id!r}: {decision.reason}")

    def _cancels(self, job: Job, actor: str, *, at_seq: int,
                 at_time: float) -> Decision:
        """What the policy in force at that position says of ``actor``
        cancelling ``job``. The request is :meth:`cancel`'s own."""
        return self.policy.evaluate(
            self.policy_id,
            PolicyRequest(action="scheduler.cancel", subject=actor,
                          role="SUBMITTER", resource=job.job_id,
                          task_id=job.task_id or ""),
            at_seq=at_seq, at_time=at_time)

    def _reauthorize_cancel(self, job: Job, ev, at: float) -> None:
        """A cancel ends work somebody asked for; the policy in force at its
        position must permit it, as :meth:`cancel` asks before it is written
        (AUD-260).

        The refusal lived on the write path alone. The record it had refused,
        written to the log all the same, was folded by every later load: an
        enqueue, a raised priority and a dispatch are asked about again on
        replay, and this was not.
        """
        decision = self._cancels(job, ev.actor, at_seq=ev.seq, at_time=at)
        if not decision.allowed:
            raise SchedulerError(
                f"seq {ev.seq}: {decision.identity} refuses to let "
                f"{ev.actor!r} cancel {job.job_id!r}: {decision.reason}")

    def _dry_run(self, *, actor: str, action: str, target: str,
                 payload: dict, wall_time: float) -> None:
        """Would the reducer accept this record, from where we stand now?

        THE ORDERING THIS FIXES. The reducer-authorized writes -- lease
        renewal above all -- appended FIRST and folded second, so a refusal
        (a lapsed lease, a stale lease id, a renewal past the bound) was
        raised only after the record was durable. The caller saw exactly the
        right exception, and the log was left unreplayable: every later
        load() hit the same refusal, now with nothing to catch it and no way
        to remove the record.

        A dry run against a throwaway copy answers the question without
        writing anything. It is NOT a substitute for the reducer's own check
        -- that is the authority, and it still runs on every replay against
        every record, including ones this writer never saw. It is what stops
        this writer producing a record the authority will reject.
        """
        self._probe_copy().apply(
            _ProbeEvent(seq=self._seen_through + 1, actor=actor,
                        action=action, target=target, payload=payload,
                        wall_time=wall_time))

    def _append_decided(self, decide):
        """Re-read, decide and write, all under the log's writer lock.

        ``decide`` is called with this projection already caught up to the
        log, and returns the append keywords. Whatever it raises propagates
        with nothing written -- that is the loser of a race refusing, which
        is the outcome the single-process tests always described and the
        multi-process reality did not deliver until this existed.
        """
        def under_lock(head_seq):
            # The chain was verified by append_decided immediately above.
            self._fold_new()
            return decide()

        ev = self.log.append_decided(under_lock)
        self.apply(ev)
        return ev

    def _gate(self, req, *, actor: str) -> Decision:
        """Evaluate a policy request and RECORD IT IF IT WAS REFUSED.

        A control plane that logs only what it permitted cannot answer "what
        did this agent try", which is the question an incident starts with.
        Recording every ALLOW as well would double the log for no new
        information -- the permitted operation writes its own record a
        moment later -- so what is durable here is exactly the thing that
        otherwise leaves no trace: the attempt that was turned away, and the
        policy version that turned it away.

        Evaluated twice on the refusal path, deliberately: the second call
        goes through decide_and_record, which is the one place a decision
        becomes an event, and duplicating that here would be a second
        recording discipline to keep in step with the first.

        Asked of the store at the head (AUD-096): a store that had not read
        a version published since answered with the one before it, so a
        scheduler behind its policy let through, unrecorded, what the policy
        in force refuses, and only the dry run under the lock stopped it.
        """
        decision = self.policy.at_head().evaluate(self.policy_id, req)
        if not decision.allowed:
            decision = self.policy.decide_and_record(
                self.policy_id, req, actor=actor, target=req.resource)
        return decision

    def _append_reducer_authorized(self, *, actor: str, action: str,
                                   target: str, payload: dict):
        """For records whose rules live in the reducer rather than here.

        An enqueue, a priority change, a lease renewal. What they depend on
        is that the reducer will accept them from the state the log is in,
        and that state is not this projection's to assume -- so the dry run
        happens inside the lock, against the log as it stands.
        """
        def decide():
            # Judged at the reading the record will carry, so its replay
            # judges it at the same one (AUD-099, as D-2026-168 for a policy
            # decision).
            now = time.time()
            self._dry_run(actor=actor, action=action, target=target,
                          payload=payload, wall_time=now)
            return dict(actor=actor, action=action, target=target,
                        payload=payload, wall_time=now)

        return self._append_decided(decide)

    def get(self, job_id: str) -> Job:
        try:
            return self._jobs[job_id]
        except KeyError:
            raise UnknownJob(f"no job {job_id!r}") from None

    def all_jobs(self) -> dict:
        return dict(self._jobs)

    def in_state(self, state: JobState) -> tuple:
        return tuple(sorted((j for j in self._jobs.values()
                             if j.state is state),
                            key=lambda j: j.job_id))

    def dependents(self, job_id: str) -> tuple:
        """Jobs that directly depend on ``job_id``."""
        return tuple(sorted((j for j in self._jobs.values()
                             if job_id in j.depends_on),
                            key=lambda j: j.job_id))

    def transitive_dependents(self, job_id: str) -> tuple:
        """Every job reachable downstream. Cycle-safe by construction."""
        seen: set = set()
        frontier = [job_id]
        while frontier:
            cur = frontier.pop()
            for j in self.dependents(cur):
                if j.job_id not in seen:
                    seen.add(j.job_id)
                    frontier.append(j.job_id)
        return tuple(sorted(seen))

    def at_seq(self) -> int:
        """The log position decisions are being made at.

        Caught up first, then answered from the projection. This read
        self.log.verify().head_seq, so asking "where are we?" cost a full
        verified read of the history -- and dispatch, report and readiness
        all ask it, several times per operation.
        """
        self.catch_up()
        return self._seen_through

    # ---- readiness -----------------------------------------------------
    def readiness(self, job: Job, *, at_seq: int, resolve=None,
                  capabilities=None) -> Readiness:
        """Why this job may or may not be dispatched. Total; never raises.

        ``resolve`` is a predicate over an evidence digest and
        ``capabilities`` a :class:`~agent_substrate.capability.CapabilitySet`.
        Both are optional ARGUMENTS rather than attributes so the scheduler
        cannot hold authority it was not handed; a caller that omits them gets
        a readiness answer that says so rather than one that silently skipped
        the check.
        """
        if job.state in TERMINAL:
            return Readiness(False, reason=f"job is {job.state.value}")

        fatal: list = []
        waiting: list = []
        for dep_id in job.depends_on:
            dep = self._jobs.get(dep_id)
            if dep is None:
                fatal.append(dep_id)
                continue
            if dep.state is JobState.SUCCEEDED:
                continue
            if dep.state in TERMINAL:
                # FAILED, BLOCKED, CANCELLED or INVALIDATED: this job will
                # never become ready, and leaving it in WAITING would make it
                # look like it were about to start.
                fatal.append(dep_id)
            else:
                waiting.append(dep_id)
        if fatal:
            return Readiness(
                False, fatal=True, blocked_by=tuple(sorted(fatal)),
                reason=("dependencies that will never satisfy: "
                        + ", ".join(sorted(fatal))))
        if waiting:
            return Readiness(
                False, blocked_by=tuple(sorted(waiting)),
                reason="waiting on " + ", ".join(sorted(waiting)))

        # Whatever state it is in: one marked READY was handed out at once
        # (AUD-265).
        if at_seq < job.backoff_until_seq:
            return Readiness(
                False, reason=(f"backing off until seq "
                               f"{job.backoff_until_seq}; log is at {at_seq}"))

        if job.requires_evidence:
            if resolve is None:
                return Readiness(
                    False, reason=("this job cites evidence, and no resolver "
                                   "was supplied; refusing to treat an "
                                   "unchecked citation as satisfied"))
            missing = [d for d in job.requires_evidence if not resolve(d)]
            if missing:
                return Readiness(
                    False, fatal=False,
                    reason=("cited evidence does not resolve: "
                            + ", ".join(sorted(d[:12] for d in missing))))

        if job.requires_capability is not None:
            if capabilities is None:
                return Readiness(
                    False, reason=("this job requires capability "
                                   f"{job.requires_capability!r} and no "
                                   "capability set was supplied"))
            # As its own check has it, the grants it stands on among them: one
            # whose parent was revoked read as live here (AUD-265).
            try:
                replace(capabilities, at_seq=at_seq).grant_in_force(
                    job.requires_capability)
            except CapabilityError as exc:
                return Readiness(False, fatal=True, reason=str(exc))

        over = _exceeds(job.resources, self.capacity)
        if over:
            return Readiness(
                False, fatal=True,
                reason=(f"declared resource need {over} exceeds this "
                        "executor's capacity "
                        f"{dict(sorted(self.capacity.items()))}"))

        decision = self.policy.evaluate(
            self.policy_id,
            PolicyRequest(action="scheduler.dispatch", subject=job.submitter,
                          role="SCHEDULER", resource=job.job_id,
                          task_id=job.task_id or ""))
        if not decision.allowed:
            return Readiness(False, fatal=True,
                             reason=f"policy {decision.identity}: "
                                    f"{decision.reason}")
        return Readiness(True, reason="every precondition holds")

    def ready_queue(self, *, at_seq: int | None = None, resolve=None,
                    capabilities=None) -> tuple:
        """Dispatchable jobs, in the order they should be dispatched.

        Ordered by ``(effective_priority, enqueued_seq, job_id)``. The last
        term is not decoration: without a total order, two jobs enqueued in
        the same append batch would be dispatched in dictionary order, which
        is stable within a process and not across a restart -- the exact
        difference that makes a recovered queue diverge from the one it
        replaced.
        """
        seq = self.at_seq() if at_seq is None else at_seq
        out = []
        for job in self._jobs.values():
            if job.state not in (JobState.READY, JobState.WAITING,
                                 JobState.RETRY_WAIT):
                continue
            if not self.readiness(job, at_seq=seq, resolve=resolve,
                                  capabilities=capabilities).ready:
                continue
            out.append(job)
        return tuple(sorted(
            out, key=lambda j: (j.effective_priority(seq), j.enqueued_seq,
                                j.job_id)))

    def in_flight_resources(self) -> dict:
        """Resources currently held by dispatched jobs."""
        total: dict = {}
        for job in self._jobs.values():
            if job.state is JobState.DISPATCHED:
                for k, v in job.resources.items():
                    total[k] = total.get(k, 0) + v
        return total

    def expired_leases(self, *, at_seq: int | None = None) -> tuple:
        """Dispatched jobs whose lease has lapsed. The requeue input."""
        seq = self.at_seq() if at_seq is None else at_seq
        return tuple(sorted(
            (j for j in self._jobs.values()
             if j.state is JobState.DISPATCHED and not j.lease_is_live(seq)),
            key=lambda j: j.job_id))

    # ---- writes --------------------------------------------------------
    def enqueue(self, *, job_id: str, work_digest: str, submitter: str,
                priority: int = MAX_PRIORITY, depends_on: tuple = (),
                requires_evidence: tuple = (),
                requires_capability: str | None = None,
                resources: dict | None = None,
                max_attempts: int = DEFAULT_MAX_ATTEMPTS,
                idempotency_key: str | None = None,
                task_id: str | None = None) -> Job:
        """Add a job. Idempotent under a key; refuses impossible work.

        Against the log as it is (AUD-097). A scheduler behind it answered
        the key, the job id and the dependencies from its projection as it
        last folded: it enqueued a second job for a request another writer
        had enqueued under the same key, which replay accepts when the work
        is the same, and refused work depending on a job enqueued since. It
        catches up first, and asks the key again under the writer lock.
        """
        self.catch_up()
        if idempotency_key is not None and not isinstance(idempotency_key,
                                                          str):
            raise SchedulerError("idempotency_key must be a str")
        if idempotency_key:
            prior = self._keys.get(idempotency_key)
            if prior is not None:
                existing_id, existing_digest = prior
                if existing_digest != work_digest:
                    raise DuplicateJob(
                        f"idempotency key {idempotency_key!r} already "
                        f"enqueued {existing_id!r} for work "
                        f"{existing_digest[:12]}; reusing it for different "
                        f"work ({work_digest[:12]}) would suppress a real "
                        "request as if it were a retry")
                return self.get(existing_id)
        if job_id in self._jobs:
            raise DuplicateJob(f"job {job_id!r} already exists")
        if not is_digest(work_digest):
            raise SchedulerError(
                "work_digest must be a sha256 digest; without it, two "
                "enqueues under one key cannot be compared")
        _require_priority(priority)
        if (not isinstance(max_attempts, int)
                or isinstance(max_attempts, bool) or max_attempts < 1):
            raise SchedulerError("max_attempts must be an int >= 1")
        depends_on = tuple(dict.fromkeys(depends_on))
        if len(depends_on) > MAX_DEPENDENCIES:
            raise SchedulerError(
                f"{len(depends_on)} dependencies exceeds the "
                f"{MAX_DEPENDENCIES} bound")
        for dep in depends_on:
            if dep == job_id:
                raise SchedulerError(f"{job_id!r} cannot depend on itself")
            if dep not in self._jobs:
                raise SchedulerError(
                    f"dependency {dep!r} does not exist; a job may not depend "
                    "on something unrecorded, because nothing would ever "
                    "satisfy it")
            dep_state = self._jobs[dep].state
            if dep_state not in CAN_STILL_SUCCEED:
                # The same refusal as the two above, for the same reason. A
                # dependency that is already CANCELLED, FAILED, BLOCKED or
                # INVALIDATED is SEALED: no edge leads from it to SUCCEEDED,
                # so this job could never become ready. Accepting it would
                # leave a job WAITING on work nobody will ever do, and
                # waiting forever looks exactly like slow. reconcile() would
                # eventually move it to BLOCKED, which is a worse answer than
                # this one: it arrives later, to nobody in particular, and
                # the submitter has already gone.
                raise SchedulerError(
                    f"dependency {dep!r} is {dep_state.value}, from which "
                    f"SUCCEEDED is unreachable; {job_id!r} could never become "
                    "ready. Refusing to enqueue work that would wait forever")
        for dg in requires_evidence:
            if not is_digest(dg):
                raise SchedulerError(
                    f"requires_evidence entry {dg!r} is not a sha256 digest")
        resources = dict(resources or {})
        for k, v in resources.items():
            if not isinstance(k, str) or not k:
                raise SchedulerError(f"resource name {k!r} must be a str")
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                raise SchedulerError(
                    f"resource {k!r} must be a non-negative int, got {v!r}")
        over = _exceeds(resources, self.capacity)
        if over:
            raise CapacityError(
                f"job {job_id!r} declares {over}, which this executor's "
                f"capacity {dict(sorted(self.capacity.items()))} can never "
                "satisfy; refusing to enqueue work that would wait forever")

        decision = self._gate(
            PolicyRequest(action="scheduler.enqueue", subject=submitter,
                          role="SUBMITTER", resource=job_id,
                          task_id=task_id or ""),
            actor=submitter)
        decision.raise_if_denied()

        job = Job(job_id=job_id, work_digest=work_digest, submitter=submitter,
                  priority=priority, depends_on=depends_on,
                  requires_evidence=tuple(requires_evidence),
                  requires_capability=requires_capability,
                  resources=resources, max_attempts=max_attempts,
                  idempotency_key=idempotency_key, task_id=task_id)
        payload = {"job": job.to_record()}

        def decide():
            # A writer that landed between the check above and this lock may
            # have enqueued this request under its key (AUD-097).
            if idempotency_key and idempotency_key in self._keys:
                raise _KeyBound()
            now = time.time()
            self._dry_run(actor=submitter, action=ACT_ENQUEUE,
                          target=job_id, payload=payload, wall_time=now)
            return dict(actor=submitter, action=ACT_ENQUEUE, target=job_id,
                        payload=payload, wall_time=now)

        try:
            self._append_decided(decide)
        except _KeyBound:
            # Somebody else enqueued it first: answered as a retry is.
            return self.enqueue(
                job_id=job_id, work_digest=work_digest, submitter=submitter,
                priority=priority, depends_on=depends_on,
                requires_evidence=requires_evidence,
                requires_capability=requires_capability, resources=resources,
                max_attempts=max_attempts, idempotency_key=idempotency_key,
                task_id=task_id)
        return self.get(job_id)

    def set_priority(self, *, job_id: str, priority: int, actor: str,
                     role: str, reason: str) -> Job:
        """Change urgency. Raising it is a policy decision, not a setter.

        Against the log as it is, as enqueue() is (AUD-097)."""
        self.catch_up()
        job = self.get(job_id)
        _require_priority(priority)
        if not reason:
            raise SchedulerError(
                "a priority change requires a reason; 'why is this urgent' is "
                "the question an operator asks first")
        if priority < job.priority:
            decision = self._gate(
                PolicyRequest(action="scheduler.raise_priority", subject=actor,
                              role=role, resource=job_id,
                              task_id=job.task_id or ""),
                actor=actor)
            decision.raise_if_denied()
        self._append_reducer_authorized(
            actor=actor, action=ACT_PRIORITY, target=job_id,
            payload={"job_id": job_id, "priority": priority, "role": role,
                     "reason": reason})
        return self.get(job_id)

    def transition(self, *, job_id: str, dst: JobState, actor: str,
                   reason: str = "", expected_revision: int | None = None,
                   holds=None, **fields) -> Job:
        """Authorize and commit one queue transition.

        Every decision here is made against the log as it stands at the
        instant of the write, under the writer lock: the state is re-read,
        the edge re-checked and the payload built there. A transition
        recorded from a stale ``src`` is the one failure that leaves a
        perfectly valid chain nobody can replay.
        """
        def decide():
            job = self.get(job_id)
            if (expected_revision is not None
                    and job.revision != expected_revision):
                raise SchedulerError(
                    f"{job_id}: expected revision {expected_revision}, found "
                    f"{job.revision}; the job changed since it was read")
            if holds is not None:
                # The caller's reason for the move, asked again of the job
                # as the log now holds it (AUD-100: reconcile's block).
                holds(job)
            edge = check_edge(job.state, dst, job_id)
            payload = {"job_id": job_id, "src": job.state.value,
                       "dst": dst.value, "reason": reason or edge.reason}
            payload.update({k: v() if callable(v) else v
                            for k, v in fields.items() if v is not None})
            # THE WRITER'S CHECKS ARE NOT THE REDUCER'S CHECKS.
            #
            # check_edge above asks whether the state machine permits this
            # edge. The reducer asks more: whether the actor may make this
            # move, whether a requeue is reclaiming a lease that is still
            # live, whether the attempt count moves the way the record says.
            # Writing a record that satisfies the first and not the second
            # leaves a log nobody can replay -- which is what reconcile did
            # the moment another process re-leased a job between the scan
            # and the write.
            now = time.time()
            self._dry_run(actor=actor, action=ACT_JOB_TRANSITION,
                          target=job_id, payload=payload, wall_time=now)
            return dict(actor=actor, action=ACT_JOB_TRANSITION,
                        target=job_id, payload=payload, wall_time=now)

        self._append_decided(decide)
        return self.get(job_id)

    def mark_ready(self, job_id: str, *, actor: str = "scheduler") -> Job:
        return self.transition(job_id=job_id, dst=JobState.READY, actor=actor)

    def dispatch(self, *, job_id: str, worker: str, lease_id: str,
                 lease_seqs: int, actor: str = "scheduler",
                 task_id: str | None = None, resolve=None,
                 capabilities=None) -> Job:
        """Hand a job to a worker under a lease. Re-checks readiness first.

        The re-check is not redundant with :meth:`ready_queue`: a caller may
        have taken the queue, done something slow, and come back. A dispatch
        that skipped it would be dispatching against a snapshot.

        The catch-up first is what makes the re-check mean anything across
        processes. Without it the snapshot being re-checked is this
        projection's own, which another worker's dispatch has already made
        historical -- and the loser of the race would then be refused by the
        state machine's generic "no edge DISPATCHED -> DISPATCHED" instead
        of by the sentence that says what actually happened.
        """
        self.catch_up()
        # readiness asks whether the policy in force permits this dispatch;
        # a store behind a version published since answered with the one
        # before it (AUD-100).
        self.policy.at_head()
        job = self.get(job_id)
        at = self.at_seq()
        if job.state is not JobState.READY:
            raise JobTransitionError(
                f"{job_id!r} is {job.state.value}; only a READY job may be "
                "dispatched")
        r = self.readiness(job, at_seq=at, resolve=resolve,
                           capabilities=capabilities)
        if not r.ready:
            raise JobTransitionError(
                f"refusing to dispatch {job_id!r}: {r.reason}")

        def room(job):
            """Capacity for this job beside what is in flight. Asked here,
            and again under the writer lock: two schedulers that each found
            the last slot free both handed out work for it (AUD-266)."""
            held = self.in_flight_resources()
            combined = {k: held.get(k, 0) + v
                        for k, v in job.resources.items()}
            over = _exceeds(combined, self.capacity)
            if over:
                raise CapacityError(
                    f"dispatching {job_id!r} would put in-flight usage at "
                    f"{over}, above capacity "
                    f"{dict(sorted(self.capacity.items()))}")

        room(job)
        if not isinstance(lease_seqs, int) or isinstance(lease_seqs, bool) \
                or lease_seqs < 1:
            raise SchedulerError("lease_seqs must be an int >= 1")
        if lease_seqs > MAX_LEASE_SEQS:
            raise SchedulerError(
                f"lease_seqs {lease_seqs} reaches past the {MAX_LEASE_SEQS} "
                "bound on one grant of possession (AUD-069)")
        # THE BUDGET, WHERE THE ATTEMPT IS SPENT.
        #
        # It used to be consulted only on the RETURN edges -- report() and
        # reconcile() deciding whether to requeue -- so "attempts never
        # exceeds max_attempts" held only as long as nothing could reach
        # READY with the budget already gone. A stale reconcile decision did
        # exactly that. An invariant that depends on every other path being
        # right is not an invariant; this is the one place that can state it
        # locally, because this is the line that increments the count.
        if job.attempts >= job.max_attempts:
            raise JobTransitionError(
                f"refusing to dispatch {job_id!r}: {job.attempts} attempt(s) "
                f"already spent against a budget of {job.max_attempts}. A job "
                "that reaches READY with its budget gone is a defect "
                "upstream, and handing it out again would hide it")
        return self.transition(
            job_id=job_id, dst=JobState.DISPATCHED, actor=actor,
            # The revision this dispatch decided against. Between the
            # readiness check above and the write below another process can
            # take the same job, and without this the loser is refused by
            # the state machine's generic "no edge DISPATCHED -> DISPATCHED"
            # -- true, and not what happened. What happened is that the job
            # moved after it was read, and that is what it should be told.
            expected_revision=job.revision, holds=room,
            reason=f"leased to {worker}", lease_id=lease_id,
            lease_holder=worker,
            task_id=job.task_id if task_id is None else task_id,
            lease_expires_after_seq=at + 1 + lease_seqs,
            # A new lease starts a new budget. Carrying the count across
            # dispatches would make a job that has been retried a few times
            # unrenewable for reasons belonging to a previous worker.
            lease_renewals=0,
            attempts=job.attempts + 1)

    def renew_lease(self, *, job_id: str, worker: str, lease_id: str,
                    lease_seqs: int) -> Job:
        """Extend a live lease the caller holds. Every rule is in the replay.

        This method appends and folds; it does not decide. The checks live in
        :meth:`_apply_renewal` so that a record written by anything else --
        a worker appending directly, a hand-edited log -- meets the same
        refusals. A guard on the write path only stops callers who were not
        attacking.
        """
        self._append_reducer_authorized(
            actor=worker, action=ACT_LEASE_RENEW, target=job_id,
            payload={"job_id": job_id, "lease_id": lease_id,
                     "lease_seqs": lease_seqs})
        return self.get(job_id)

    def report(self, *, job_id: str, worker: str,
               failure: FailureClass | None = None, detail: str = "",
               actor: str | None = None) -> Job:
        """Record the outcome of a dispatched attempt.

        Refuses a report from anyone but the lease holder, and refuses one
        from a holder whose lease has lapsed. A worker back from the dead
        reporting success is reporting on work someone else may already have
        redone -- and, worse, may have redone differently.
        """
        self.catch_up()
        job = self.get(job_id)
        at = self.at_seq()
        if job.state is not JobState.DISPATCHED:
            raise JobTransitionError(
                f"{job_id!r} is {job.state.value}; only a DISPATCHED job "
                "takes an outcome report")
        if job.lease_holder != worker:
            raise JobTransitionError(
                f"{job_id!r} is leased to {job.lease_holder!r}, not "
                f"{worker!r}")
        if not job.lease_is_live(at):
            raise JobTransitionError(
                f"lease {job.lease_id!r} lapsed after seq "
                f"{job.lease_expires_after_seq}; the log is at {at}. A late "
                "report does not get to decide the outcome.")
        # The EVENT is written as the lease holder, because the replay now
        # re-checks ownership from the record's own actor and the holder is
        # who the write path just checked. A different judging actor (the
        # verifier, on the governed path) is carried as a payload field: it
        # is a fact about the decision, not the authority for the move. The
        # second reader holds it to the verdict it copies (AUD-203).
        who = actor or worker
        if failure is None:
            return self.transition(job_id=job_id, dst=JobState.SUCCEEDED,
                                   actor=worker, closed_by=who,
                                   reason=detail or "verified",
                                   lease_id="", lease_holder="",
                                   lease_expires_after_seq=-1)
        if not isinstance(failure, FailureClass):
            raise SchedulerError(
                f"failure must be a FailureClass, got {failure!r}")
        note = f"{failure.value}: {detail}" if detail else failure.value
        if failure in RETRYABLE and job.attempts < job.max_attempts:
            return self.transition(
                job_id=job_id, dst=JobState.RETRY_WAIT, actor=worker,
                closed_by=who,
                reason=note, last_failure=note, lease_id="", lease_holder="",
                lease_expires_after_seq=-1,
                # from where the record lands, which is known under the lock
                backoff_until_seq=lambda: (self._seen_through
                                           + backoff_for(job.attempts)))
        failed = self.transition(
            job_id=job_id, dst=JobState.FAILED, actor=worker, closed_by=who,
            reason=note, last_failure=note, lease_id="", lease_holder="",
            lease_expires_after_seq=-1)
        self._block_dependents_of(job_id, actor=who, why=note)
        return failed

    def _block_dependents_of(self, job_id: str, *, actor: str,
                             why: str) -> tuple:
        """Everything downstream of work that can no longer succeed.

        FOUND BY THE STATEFUL PROPERTY TEST, as an asymmetry rather than a
        crash. :meth:`cancel` cascades and says why -- "the alternative is a
        dependent that waits on work nobody will ever do" -- and
        :meth:`invalidate` cascades for the same reason. A terminal FAILURE
        has exactly that consequence for a dependent and did not cascade: the
        dependent stayed WAITING until somebody happened to run
        :meth:`reconcile`.

        Leaving it to reconcile is a real difference, not a timing detail. A
        job WAITING on a dead parent is indistinguishable from a job waiting
        on a slow one, so nothing alerts and nobody looks; and if the process
        dies before the next tick, the queue on disk describes work that is
        still pending when it is not.

        BLOCKED rather than CANCELLED, following :meth:`invalidate`: the
        premise is gone, but nobody decided to stop this job, and an operator
        responds to the two differently.
        """
        moves = []
        for dep_id in self.transitive_dependents(job_id):
            dep = self.get(dep_id)
            if dep.state in TERMINAL:
                continue
            moves.append(self.transition(
                job_id=dep_id, dst=JobState.BLOCKED, actor=actor,
                reason=f"upstream {job_id} can no longer succeed: {why}",
                blocked_by=[job_id]))
        return tuple(moves)

    def cancel(self, *, job_id: str, actor: str, reason: str,
               cascade: bool = True) -> tuple:
        """Cancel a job and, by default, everything downstream of it.

        Cascading is the default because the alternative is a dependent that
        waits on work nobody will ever do. Cancelled dependents are recorded
        as CANCELLED rather than BLOCKED: the cause was a decision, not a
        failure, and an operator responds to the two differently. Against
        the log as it is, as enqueue() is (AUD-097).
        """
        self.catch_up()
        job = self.get(job_id)
        if job.state in TERMINAL:
            raise JobTransitionError(
                f"{job_id!r} is already {job.state.value}; cancelling a "
                "finished job would rewrite how it finished")
        decision = self._gate(
            PolicyRequest(action="scheduler.cancel", subject=actor,
                          role="SUBMITTER", resource=job_id,
                          task_id=job.task_id or ""),
            actor=actor)
        decision.raise_if_denied()
        # EACH JOB IT WOULD TAKE DOWN IS ASKED ABOUT, before the first is
        # (AUD-260). The policy was asked about the one named, and the rest
        # went with it, a job among them that the policy keeps from this
        # actor. Refused in the middle, half a graph would be cancelled.
        downstream = [d for d in map(self.get, self.transitive_dependents(
            job_id)) if d.state not in TERMINAL] if cascade else []
        for dep in downstream:
            self._cancels(dep, actor, at_seq=self.at_seq(),
                          at_time=time.time()).raise_if_denied()
        cancelled = [self.transition(job_id=job_id, dst=JobState.CANCELLED,
                                     actor=actor, reason=reason)]
        if cascade:
            for dep_id in self.transitive_dependents(job_id):
                dep = self.get(dep_id)
                if dep.state in TERMINAL:
                    continue
                cancelled.append(self.transition(
                    job_id=dep_id, dst=JobState.CANCELLED, actor=actor,
                    reason=f"upstream {job_id} was cancelled: {reason}"))
        return tuple(cancelled)

    def reconcile(self, *, actor: str = "scheduler", resolve=None,
                  capabilities=None) -> tuple:
        """Bring the queue into agreement with the facts. Idempotent.

        This is the operation a restarted process runs, and the one a
        supervisor runs on a tick. It requeues lapsed leases, blocks jobs
        whose dependencies will never satisfy, and promotes jobs whose
        preconditions now hold. Every move it makes is an event, so an
        operator can see what the scheduler decided while nobody was looking.
        """
        # readiness decides each block on the policy in force; a store behind
        # a version lifting a suspension blocked, for good, work that version
        # lets run (AUD-100).
        self.policy.at_head()
        moves: list = []

        def still_fatal(job):
            """Under the writer lock: is the block still what readiness
            answers? BLOCKED is terminal, so a block decided on a scan the
            world has moved past -- a version lifting a suspension published
            since -- is not written (AUD-100)."""
            self.policy.at_head()
            now = self.readiness(job, at_seq=self.at_seq(), resolve=resolve,
                                 capabilities=capabilities)
            if not now.fatal:
                raise JobTransitionError(
                    f"{job.job_id!r} is no longer blocked: {now.reason}")

        def move(**kw):
            """One convergence step, tolerant of the world moving under it.

            reconcile scans, then writes, and between the two another
            process can dispatch the job it was about to requeue or block
            the job it was about to ready. That is not an error and it is
            not this call's to resolve: the record it wanted is no longer
            correct, the state it would have moved from is gone, and the
            next reconcile sees the world as it now is. Skipping is what
            makes this operation idempotent under concurrency instead of
            merely idempotent when run alone.
            """
            try:
                return self.transition(**kw)
            except (JobTransitionError, SchedulerError):
                return None

        def move_decided(job, **kw):
            """A convergence step BOUND TO THE STATE IT WAS DECIDED AGAINST.

            The scan above reads every expired lease, and the give-up vs
            requeue choice below is made from what it read. The write happens
            later. Between the two, another process can dispatch the job --
            spending an attempt -- and let that lease lapse too, and then
            this call requeues a job whose budget is now gone. It becomes
            READY at attempts == max_attempts, the next dispatch makes it
            max+1, and the retry budget bounded nothing.

            Found by the hosted long campaign at 250 rounds, which this
            container never reproduced: six worker processes give the scan
            and the write enough room to be interleaved, and fewer cores do
            not.

            The revision is what makes the decision and the write one
            statement. A job that moved is refused, and the NEXT reconcile
            decides against the world as it now is -- which is what this
            method's docstring already promised.
            """
            return move(expected_revision=job.revision, **kw)

        for job in self.expired_leases():
            lapsed = (f"lease {job.lease_id!r} lapsed after seq "
                      f"{job.lease_expires_after_seq}")
            if job.attempts >= job.max_attempts:
                # THE RETRY BUDGET HAS TO COUNT LAPSES TOO.
                #
                # max_attempts was consulted only where a worker REPORTED a
                # retryable failure. A worker that dies reports nothing, its
                # lease lapses, the job returns to READY, and the next
                # worker picks it up -- forever. So the budget bounded
                # nothing in the failure mode it exists for, and the
                # cross-process campaign found it as a job dispatched four
                # times against a budget of three.
                #
                # Found here rather than reasoned about: the assertion that
                # caught it was written expecting the budget to hold.
                note = (f"{lapsed}, and the retry budget of "
                        f"{job.max_attempts} attempt(s) is spent")
                gave_up = move_decided(
                    job, job_id=job.job_id, dst=JobState.FAILED, actor=actor,
                    reason=note, last_failure=note, lease_id="",
                    lease_holder="", lease_expires_after_seq=-1)
                if gave_up is not None:
                    moves.append(gave_up)
                    self._block_dependents_of(job.job_id, actor=actor,
                                              why=note)
                continue
            requeued = move_decided(
                job, job_id=job.job_id, dst=JobState.READY, actor=actor,
                reason=lapsed,
                lease_id="", lease_holder="", lease_expires_after_seq=-1)
            if requeued is not None:
                moves.append(requeued)
        # Snapshot the ids first: transitions mutate the projection, and
        # iterating it while it changes would silently skip jobs.
        for job_id in sorted(self._jobs):
            job = self.get(job_id)
            if job.state not in PENDING:
                continue
            at = self.at_seq()
            # A PENDING JOB WITH ITS BUDGET GONE IS STUCK, NOT WAITING.
            #
            # The give-up branch above only sees jobs with an expired LEASE,
            # so it reaches a job that died mid-attempt. It never reaches one
            # sitting in READY with the count already spent -- and dispatch
            # now refuses those, so nothing would ever run it and nothing
            # would ever fail it. The queue would carry it forever.
            #
            # That state is reachable from a budget-unaware writer, from an
            # older implementation's record, and (before this) from the
            # dispatch guard itself. Found by the long campaign's
            # anti-vacuity assertion: adding the dispatch guard stopped the
            # campaign ever recording a FAILED transition, and the test that
            # exists to refuse a run where nothing interesting happened said
            # so immediately.
            if (isinstance(job.max_attempts, int)
                    and job.attempts >= job.max_attempts):
                note = (f"{job.attempts} of {job.max_attempts} attempt(s) "
                        "spent and the job is still pending; there is no "
                        "attempt left to hand out")
                moved = move_decided(job, job_id=job_id, dst=JobState.FAILED,
                                     actor=actor, reason=note,
                                     last_failure=note, lease_id="",
                                     lease_holder="",
                                     lease_expires_after_seq=-1)
                if moved is not None:
                    moves.append(moved)
                    self._block_dependents_of(job_id, actor=actor, why=note)
                continue
            r = self.readiness(job, at_seq=at, resolve=resolve,
                               capabilities=capabilities)
            if r.fatal and job.state is not JobState.BLOCKED:
                moved = move(job_id=job_id, dst=JobState.BLOCKED, actor=actor,
                             reason=r.reason, blocked_by=list(r.blocked_by),
                             holds=still_fatal)
            elif r.ready and job.state is not JobState.READY:
                moved = move(job_id=job_id, dst=JobState.READY, actor=actor,
                             reason=r.reason)
            elif (not r.ready and not r.fatal
                  and job.state is JobState.READY):
                moved = move(job_id=job_id, dst=JobState.WAITING, actor=actor,
                             reason=r.reason)
            else:
                moved = None
            if moved is not None:
                moves.append(moved)
        return tuple(moves)

    def invalidate(self, *, job_id: str, actor: str, reason: str) -> tuple:
        """A succeeded job's input changed. Mark it and everything downstream.

        Downstream jobs that already succeeded are INVALIDATED; ones still
        pending become BLOCKED, because their premise is gone. Neither is
        rewritten: the history keeps saying they succeeded, and a new lineage
        is what re-doing the work produces. Against the log as it is, as
        enqueue() is (AUD-097).
        """
        self.catch_up()
        job = self.get(job_id)
        if job.state is not JobState.SUCCEEDED:
            raise JobTransitionError(
                f"{job_id!r} is {job.state.value}; only a SUCCEEDED job can "
                "be invalidated -- nothing else was ever treated as current")
        moved = [self.transition(job_id=job_id, dst=JobState.INVALIDATED,
                                 actor=actor, reason=reason)]
        for dep_id in self.transitive_dependents(job_id):
            dep = self.get(dep_id)
            if dep.state is JobState.SUCCEEDED:
                moved.append(self.transition(
                    job_id=dep_id, dst=JobState.INVALIDATED, actor=actor,
                    reason=f"upstream {job_id} was invalidated: {reason}"))
            elif dep.state in PENDING:
                moved.append(self.transition(
                    job_id=dep_id, dst=JobState.BLOCKED, actor=actor,
                    reason=f"upstream {job_id} was invalidated: {reason}",
                    blocked_by=[job_id]))
            elif dep.state is JobState.DISPATCHED:
                moved.append(self.transition(
                    job_id=dep_id, dst=JobState.BLOCKED, actor=actor,
                    reason=(f"upstream {job_id} was invalidated while this "
                            f"was running: {reason}"),
                    blocked_by=[job_id]))
        return tuple(moved)

    # ---- snapshot ------------------------------------------------------
    def snapshot(self) -> dict:
        return {"snapshot_version": 1,
                "loaded_through": self._loaded_through,
                "jobs": {jid: j.to_record()
                         for jid, j in sorted(self._jobs.items())},
                "idempotency": {k: list(v)
                                for k, v in sorted(self._keys.items())}}

    def snapshot_digest(self) -> str:
        return digest(self.snapshot())


# ---- module-level helpers ----------------------------------------------
def check_edge(src: JobState, dst: JobState, job_id: str) -> JobEdge:
    """Authorize a queue transition, or raise. This is the whole gate."""
    edge = find_edge(src, dst)
    if edge is None:
        if src in TERMINAL:
            raise JobTransitionError(
                f"{src.value} is terminal; job {job_id!r} cannot leave it. "
                "Re-doing the work is a NEW job, which leaves a trail.")
        raise JobTransitionError(
            f"no edge {src.value} -> {dst.value} for {job_id!r}; permitted "
            f"targets are {sorted(s.value for s in allowed_targets(src))}")
    return edge


def reauthorize_job_edge(job: Job, dst: JobState, payload: dict, *,
                         actor: str, seq: int) -> None:
    """Re-run the OWNERSHIP half of the gate, from replayed state. Or raise.

    :func:`check_edge` asks whether the pair exists in the table. That is the
    whole of what replay used to ask, and it is not the whole of what
    :meth:`Scheduler.report` asks. ``report`` refuses an outcome from anyone
    but the lease holder, and refuses one from a holder whose lease has
    lapsed -- and those two refusals lived ONLY on the write path.

    So they were not refusals, they were a suggestion. A worker whose report
    was rejected ("j1 is leased to 'worker-a', not 'mallory'") could append
    the identical record to the log itself, and the next process to load the
    queue folded it in and called the job SUCCEEDED. Found by asking, of each
    field the payload gets to name, "and what re-derives this on replay?"

    Everything here is decided from ``job`` -- the state this replay reached
    -- and from ``actor``/``seq``, which are the event's own header. The
    payload is only ever the thing being checked.

    What this does NOT establish: the log's ``actor`` field is an assertion
    by whoever wrote the record. Checking it raises the bar from "any string
    in a payload" to "the lease holder's name, at the right log position,
    while the lease was live". It is not authentication, and the log file
    remains the trust boundary it always was.
    """
    # A POSITION OR A COUNT IS A WHOLE NUMBER (AUD-071). These were read
    # through int(), so "x" raised ValueError out of the fold, and "7", 7.9
    # and True were taken for 7, 7 and 1: a record the writer never writes
    # became state by conversion.
    for name in _WHOLE_FIELDS:
        if name in payload and not _whole(payload[name]):
            raise JobTransitionError(
                f"seq {seq}: {job.job_id!r} records {name} "
                f"{payload[name]!r}; a position or a count is an int")
    # AND AN ID OR A REASON IS TEXT (AUD-232). A job handed out under a task
    # id that is a list was written, and folded by both readers; the auditor,
    # which keys its answers by task, raised on it.
    for name in _TEXT_FIELDS:
        if not isinstance(payload.get(name), (str, type(None))):
            raise JobTransitionError(
                f"seq {seq}: {job.job_id!r} records {name} "
                f"{payload[name]!r}; an id or a reason is text")
    # FOR THE TASK IT WAS QUEUED FOR (AUD-326). A job is closed on its task's
    # verdict: handed out for another, it was closed on that one's.
    if dst is JobState.DISPATCHED and "task_id" in payload and (
            payload["task_id"] or None) != (job.task_id or None):
        raise JobTransitionError(
            f"seq {seq}: {job.job_id!r} was queued for task {job.task_id!r} "
            f"and is handed out for {payload['task_id']!r}; what work a job "
            "is for is said by whoever queues it")
    # TO WHOM, UNDER WHICH LEASE, AND RENEWED BY NOBODY YET (AUD-375). A
    # hand-out that named no holder was folded, as one to nobody. And one that
    # began its count of renewals below none was renewed past the bound that
    # the count is there for: from -1000, a thousand times more.
    if dst is JobState.DISPATCHED:
        unsaid = [n for n in ("lease_holder", "lease_id")
                  if not payload.get(n)]
        if unsaid:
            raise JobTransitionError(
                f"seq {seq}: {job.job_id!r} is handed out and the record "
                f"names no {' and no '.join(unsaid)}")
        if payload.get("lease_renewals", 0):
            raise JobTransitionError(
                f"seq {seq}: {job.job_id!r} is handed out under a lease that "
                f"was renewed {payload['lease_renewals']} times; a new lease "
                "has been renewed by nobody")
    # The write path decides at head_seq and the record it writes lands at
    # head_seq + 1. Evaluating liveness at ``seq`` would therefore refuse a
    # report that ``report`` had just accepted, at exactly the boundary seq.
    at = seq - 1
    # TWO edges out of DISPATCHED belong to somebody other than the holder,
    # and for the same reason: the holder is the party that has gone away.
    #
    #   DISPATCHED -> READY   the supervisor returns the work to the queue
    #   DISPATCHED -> FAILED  the supervisor gives up, the budget being spent
    #
    # Neither can be guarded by actor, because the actor who ought to speak
    # is the dead worker. Both are guarded instead by the fact they claim --
    # that the lease has lapsed -- which is checked here against replayed
    # state rather than taken from the record.
    #
    # ONLY the second one was missing, and its absence made a whole branch of
    # reconcile() unreachable: the give-up path built its record, the reducer
    # refused it as an outcome reported by a non-holder, reconcile's tolerant
    # move() swallowed the refusal as though a racing process had moved the
    # job, and the job stayed DISPATCHED under a lease nobody held, forever.
    # The retry budget's own enforcement branch could not execute.
    #
    # It went unseen because the mutation covering the budget dies on the
    # GUARD rather than on the ACTION: delete the `attempts >= max_attempts`
    # test and the job is requeued past its budget, which the long campaign
    # notices. Leave the guard in place and the give-up is refused, the job
    # sticks, and `attempts <= max_attempts` is still true of a job that is
    # simply stuck. Defence in depth masking a dead branch.
    lapsed_handover = (job.state is JobState.DISPATCHED
                       and dst in {JobState.READY, JobState.FAILED}
                       and not job.lease_is_live(at)
                       and not payload.get("lease_holder")
                       and not payload.get("lease_id"))
    if (job.state is JobState.DISPATCHED and dst in OUTCOME_STATES
            and not lapsed_handover):
        if actor != job.lease_holder:
            raise JobTransitionError(
                f"seq {seq}: {job.job_id!r} is leased to "
                f"{job.lease_holder!r}, and {actor!r} is reporting its "
                f"outcome as {dst.value}. An attempt is reported by the "
                "worker that holds it; a record from anyone else is a "
                "verdict on work they were not doing.")
        if not job.lease_is_live(at):
            raise JobTransitionError(
                f"seq {seq}: lease {job.lease_id!r} on {job.job_id!r} lapsed "
                f"after seq {job.lease_expires_after_seq}. A late report does "
                "not get to decide the outcome -- the work may already have "
                "been redone.")
    if (job.state is JobState.DISPATCHED
            and dst in {JobState.READY, JobState.FAILED}
            and actor != job.lease_holder
            and job.lease_is_live(at)):
        # The handover edges, guarded by the fact they claim. A record that
        # takes work away from a LIVE lease hands the same attempt to a
        # second worker, or declares an attempt dead while it is still
        # running.
        raise JobTransitionError(
            f"seq {seq}: {job.job_id!r} is moved to {dst.value} as though "
            f"its lease had lapsed, but lease {job.lease_id!r} runs to seq "
            f"{job.lease_expires_after_seq}. Reclaiming a live lease hands "
            "the same work to a second worker.")
    if (job.state is JobState.DISPATCHED and dst is JobState.READY
            and job.attempts >= job.max_attempts):
        # Given back with nothing left to spend, it would never be handed out
        # and never fail: no move leads from READY to FAILED. reconcile()
        # gives such a job up instead (AUD-265).
        raise JobTransitionError(
            f"seq {seq}: {job.job_id!r} goes back to the queue with "
            f"{job.attempts} attempts spent of {job.max_attempts}; a job with "
            "none left has failed")
    if dst is JobState.RETRY_WAIT:
        _reauthorize_retry(job, payload, seq=seq)
    if (job.state is JobState.READY and dst is JobState.DISPATCHED
            and "attempts" not in payload):
        # THE COUNT IS SPENT BY WHOEVER HANDS THE WORK OUT (AUD-265). The
        # rules below hold the number a record names, and one that named none
        # was folded with the count as it was: a job handed out for ever on a
        # budget of one.
        raise JobTransitionError(
            f"seq {seq}: {job.job_id!r} is handed out and the record counts "
            "no attempt")
    if "attempts" in payload:
        want = payload["attempts"]
        allowed = (job.attempts + 1
                   if (job.state is JobState.READY
                       and dst is JobState.DISPATCHED)
                   else job.attempts)
        if want != allowed:
            raise JobTransitionError(
                f"seq {seq}: {job.job_id!r} has {job.attempts} attempts and "
                f"this record sets {want}. The count is what max_attempts "
                "bounds, so a record that may rewrite it may retry forever.")
        # AND THE COUNT IS BOUNDED, not merely arithmetically consistent.
        #
        # The rule above says only that the number moves by one and only on
        # the hand-out edge. It never compared the result to the budget, so a
        # history in which a job is handed out past max_attempts replayed
        # clean -- and REPLAY is where a forged or hand-written record has to
        # be refused, since the write path only stops callers who were not
        # attacking.
        if want > job.max_attempts:
            raise JobTransitionError(
                f"seq {seq}: {job.job_id!r} is handed out for attempt {want} "
                f"against a budget of {job.max_attempts}. The budget is what "
                "bounds the count, and a history that spends more than it was "
                "given is not one this reader will rebuild.")
    if (payload.get("lease_holder") or payload.get("lease_id")) and not (
            job.state is JobState.READY and dst is JobState.DISPATCHED):
        raise JobTransitionError(
            f"seq {seq}: {job.job_id!r} {job.state.value} -> {dst.value} "
            "carries a lease. Ownership is taken at dispatch and cleared on "
            "the way out; a record that grants one anywhere else is naming "
            "its own owner.")
    if (job.state is JobState.READY and dst is JobState.DISPATCHED
            and payload.get("lease_expires_after_seq", -1) - seq
            > MAX_LEASE_SEQS):
        # THE END A DISPATCH NAMES (AUD-069). A renewal's end is decided from
        # its own position; a dispatch carries the end its writer computed,
        # at + 1 + lease_seqs, which lands no farther than lease_seqs past
        # the record. One reaching farther than any grant may is a record
        # naming its own expiry, and it held the job past every reconcile.
        raise JobTransitionError(
            f"seq {seq}: {job.job_id!r} is handed out under a lease running "
            f"to seq {payload['lease_expires_after_seq']}, past the "
            f"{MAX_LEASE_SEQS} positions one grant of possession may reach")
    # AND IT CARRIES WHAT A WRITER OF THAT MOVE WRITES (AUD-265). A field was
    # folded from whichever record had it, so a move to READY could name the
    # task a job ran, or a backoff that never ends.
    odd = sorted(k for k in payload
                 if k not in _EVERY_MOVE and k not in _MOVE_FIELDS.get(dst, ())
                 and not (k in _NO_LEASE and payload[k] == _NO_LEASE[k]))
    if odd:
        raise JobTransitionError(
            f"seq {seq}: {job.job_id!r} {job.state.value} -> {dst.value} "
            f"carries {odd}, which no writer of that move writes")


#: What the record of a move carries whatever the move, by the state it leads
#: to, and as the absence of a lease (AUD-265).
_EVERY_MOVE = frozenset({"job_id", "src", "dst", "reason"})
_MOVE_FIELDS = {
    JobState.DISPATCHED: frozenset({
        "lease_id", "lease_holder", "lease_expires_after_seq",
        "lease_renewals", "attempts", "task_id"}),
    JobState.SUCCEEDED: frozenset({"closed_by"}),
    JobState.RETRY_WAIT: frozenset({"closed_by", "last_failure",
                                    "backoff_until_seq"}),
    JobState.FAILED: frozenset({"closed_by", "last_failure"}),
    JobState.BLOCKED: frozenset({"blocked_by"}),
}
_NO_LEASE = {"lease_id": "", "lease_holder": "",
             "lease_expires_after_seq": -1}


def _reauthorize_retry(job: Job, payload: dict, *, seq: int) -> None:
    """Refuse a retry :meth:`Scheduler.report` does not write (AUD-265).

    A failure is retried when its class may be and an attempt is left, after a
    backoff that the attempt decides. The record names all three, and replay
    took each as given: a failed verification was put back for another try,
    which is how a pass is eventually obtained, and a backoff could end at
    once or never.
    """
    said = payload.get("last_failure")
    kind = said.split(":", 1)[0] if isinstance(said, str) else said
    if kind not in {c.value for c in RETRYABLE}:
        raise JobTransitionError(
            f"seq {seq}: {job.job_id!r} is put back for a retry after "
            f"{said!r}; only {sorted(c.value for c in RETRYABLE)} may be")
    if job.attempts >= job.max_attempts:
        raise JobTransitionError(
            f"seq {seq}: {job.job_id!r} is put back for a retry with "
            f"{job.attempts} attempts spent of {job.max_attempts}")
    wait = backoff_for(job.attempts)
    if payload.get("backoff_until_seq") != seq - 1 + wait:
        raise JobTransitionError(
            f"seq {seq}: {job.job_id!r} waits for its retry until seq "
            f"{payload.get('backoff_until_seq')!r}; attempt {job.attempts} "
            f"is followed by {wait} positions, to seq {seq - 1 + wait}")


#: What a job that nothing has moved yet has in the fields its moves set, the
#: ones an enqueue is refused for by name aside.
_UNMOVED = {"backoff_until_seq": -1, "lease_id": None, "lease_holder": None,
            "lease_renewals": 0, "last_failure": None, "enqueued_seq": -1,
            "updated_seq": -1, "reason": ""}
#: The transition fields that are positions or counts (AUD-071).
_WHOLE_FIELDS = ("lease_expires_after_seq", "backoff_until_seq", "attempts",
                 "lease_renewals")
#: The transition fields that are ids or reasons (AUD-232).
_TEXT_FIELDS = ("lease_id", "lease_holder", "task_id", "last_failure",
                "reason")


def _whole(value) -> bool:
    """An int that is not a bool: a position or a count."""
    return isinstance(value, int) and not isinstance(value, bool)


def _job_state(value, seq: int, which: str) -> JobState:
    """A record's state name as a JobState, or the refusal that it names
    none. JobState() raised its own ValueError out of the fold (AUD-071)."""
    try:
        return JobState(value)
    except (ValueError, TypeError):
        raise JobTransitionError(
            f"seq {seq}: the record's {which} is {value!r}, which is not a "
            "job state") from None


def _apply_edge(job: Job, edge: JobEdge, payload: dict, *, seq: int) -> Job:
    """Fold an authorized transition into a job. Pure; no I/O."""
    updates: dict[str, Any] = {
        "state": edge.dst, "revision": job.revision + 1, "updated_seq": seq,
        "reason": payload.get("reason") or edge.reason}
    for name in ("lease_id", "lease_holder", "task_id", "last_failure"):
        if name in payload:
            val = payload[name]
            updates[name] = None if val == "" else val
    for name in ("lease_expires_after_seq", "backoff_until_seq", "attempts",
                 "lease_renewals"):
        if name in payload:
            updates[name] = int(payload[name])
    if edge.dst in TERMINAL or edge.dst in PENDING:
        # Leaving DISPATCHED always drops the lease. Doing it here rather than
        # trusting each caller to pass the clearing fields is what stops a
        # requeued job from carrying an owner it no longer has.
        #
        # The renewal COUNT goes with it. Carrying it across would make a job
        # that a previous worker had extended to the bound unrenewable by the
        # next one, for reasons belonging to a lease that no longer exists --
        # and dispatch's own reset does not cover this, because the fields
        # this function does not name are the fields it silently drops.
        updates.setdefault("lease_id", None)
        updates.setdefault("lease_holder", None)
        updates.setdefault("lease_expires_after_seq", -1)
        updates.setdefault("lease_renewals", 0)
    return replace(job, **updates)


def p_reason(payload: dict) -> str:
    """The stated reason for a priority change, or empty: text, and not what
    str() makes of a number or a list (AUD-374)."""
    reason = payload.get("reason")
    return reason if isinstance(reason, str) else ""


def _require_priority(priority: int) -> None:
    if isinstance(priority, bool) or not isinstance(priority, int):
        raise SchedulerError(
            f"priority must be an int, got {type(priority).__name__}")
    if not MIN_PRIORITY <= priority <= MAX_PRIORITY:
        raise SchedulerError(
            f"priority {priority} is outside [{MIN_PRIORITY}, "
            f"{MAX_PRIORITY}]; an unbounded priority is a denial of service "
            "on every other job")


def _exceeds(need: dict, capacity: dict) -> dict:
    """The entries of ``need`` that ``capacity`` cannot satisfy."""
    over = {}
    for k, v in sorted(need.items()):
        if v > capacity.get(k, 0):
            over[k] = v
    return over


def job_from_record(rec: dict) -> Job:
    """Rebuild a job from a log payload, validating its shape."""
    if not isinstance(rec, dict):
        raise SchedulerError(f"job record is {type(rec).__name__}")
    known = set(Job.__dataclass_fields__)
    unknown = set(rec) - known
    if unknown:
        raise SchedulerError(
            f"job record carries unknown fields {sorted(unknown)}; refusing "
            "to project a job this version does not fully understand")
    named = rec.get("job_id")
    if not isinstance(named, str) or not named:
        # A job id is a key of every map this module keeps; a list there
        # raised TypeError out of the fold (AUD-071).
        raise SchedulerError(
            f"job record names job_id {named!r}; a job is named by a "
            "non-empty str")
    for name, form in (("depends_on", list),
                       ("requires_evidence", list),
                       ("resources", dict)):
        if name in rec and not isinstance(rec[name], form):
            # In the form the writer writes (AUD-071). Converted, a
            # dependency list written as a string named each of its letters,
            # one written as a map named its keys, and a resource map written
            # as pairs was taken for the map.
            raise SchedulerError(
                f"job record's {name} is {type(rec[name]).__name__}; the "
                f"writer writes a {form.__name__}")
    try:
        return Job(
            job_id=rec["job_id"], work_digest=rec["work_digest"],
            submitter=rec["submitter"], priority=rec["priority"],
            state=JobState(rec.get("state", INITIAL.value)),
            revision=rec.get("revision", 0),
            depends_on=tuple(rec.get("depends_on", ())),
            requires_evidence=tuple(rec.get("requires_evidence", ())),
            requires_capability=rec.get("requires_capability"),
            resources=dict(rec.get("resources", {})),
            max_attempts=rec.get("max_attempts", DEFAULT_MAX_ATTEMPTS),
            attempts=rec.get("attempts", 0),
            backoff_until_seq=rec.get("backoff_until_seq", -1),
            idempotency_key=rec.get("idempotency_key"),
            task_id=rec.get("task_id"), lease_id=rec.get("lease_id"),
            lease_holder=rec.get("lease_holder"),
            lease_expires_after_seq=rec.get("lease_expires_after_seq", -1),
            lease_renewals=rec.get("lease_renewals", 0),
            last_failure=rec.get("last_failure"),
            enqueued_seq=rec.get("enqueued_seq", -1),
            updated_seq=rec.get("updated_seq", -1),
            reason=rec.get("reason", ""))
    except (KeyError, TypeError, ValueError) as exc:
        raise SchedulerError(f"job record is malformed: {exc}") from exc
