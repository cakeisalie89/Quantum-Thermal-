"""Independent reconstruction of durable state from the event log alone.

This module exists to answer one question without trusting the running
system: *given only the log, what is canonical?*

It is written as a SECOND implementation on purpose. It does not import
:class:`~agent_substrate.store.AuthorityStore` and does not share its reducer,
and it does not import the modules whose decisions it re-checks -- not their
enums, not their tables, and above all not their ``check`` functions. If both
agree, that is differential evidence: two implementations reading the same
evidence reached the same verdict. Reusing the store's reducer, or calling
the gate to ask whether the gate would have allowed something, would make the
comparison circular and worthless, which is why the duplication is deliberate
rather than an oversight.

That duplication was, for a long time, only HALF true here. The nine
subsystems below restated every rule in plain strings; the two machines at
the top of this file -- authority records and tasks -- imported
``authority.check`` and ``tasks.check`` and handed each replayed record
straight back to them. A weakened production gate would have been reproduced
faithfully by the reader that exists to notice it, and the differential
comparison would have come back empty: the most reassuring possible output
from two readers that never disagreed about anything. Both are restated now,
in the block under the imports.

Where the store folds events into dataclasses through ``dataclasses.replace``,
this walks the log with plain dictionaries and re-derives each field from
scratch. The two disagree loudly if either has a bug.

It trusts NOTHING except the log's bytes:
  * not the live process,
  * not any snapshot,
  * not the store's projection,
  * not conversation history or a model's recollection.

Every transition is re-authorized during replay against THIS module's own
statement of the rules. An event those rules would refuse today is reported
rather than applied -- which is how a log written by a compromised or older
writer, or under a since changed policy, becomes visible instead of being
silently absorbed. Whether this module's statement of the rules still matches
production's is a question for the conformance tests, which can name a
difference; it is not a question a reader that called production could ever
have asked.

TWO MACHINES, THE SAME TREATMENT

:func:`reconstruct` covers authority records. :func:`reconstruct_tasks` covers
the task lifecycle, and it exists for a reason that is not symmetry: the task
projection is the one on the PRODUCTION path, and it is the one that turned
out to re-authorize forged records against a starting state the record itself
declared. A second implementation is the defence against that class -- not
because the second one is more careful, but because two readers that disagree
say so, and a single reader with a hole says nothing at all.

Both now judge records the same way as well: against restated rules, with a
refusal recorded as a string rather than raised as somebody else's exception
type.

The two replays differ in what they do about a refusal, and deliberately.
``governed_tasks.projection`` is ENFORCEMENT: it raises, because a reader
that cannot tell which records went through the gate must not hand back a
state. This module is DIAGNOSIS: it records the problem and keeps going, so
one bad record does not hide the twenty after it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TypeGuard, cast

from . import actions
from .events import EventLog, judged_at

# ---------------------------------------------------------------------------
# THE RULES, RESTATED.
#
# This module used to import ``authority.check`` and ``tasks.check`` and hand
# each replayed record to them. That made the "independent" re-authorization a
# call back into the implementation it exists to check: if the production gate
# was wrong, this reader was wrong in the same way and the differential
# comparison came back empty -- the most reassuring possible output from two
# readers that never actually disagreed about anything.
#
# The docstring on :class:`SubsystemReconstruction` below already said so, in
# those words, about the nine subsystems it covers. The two machines at the
# TOP of this file -- authority records and tasks -- were the ones still doing
# it, which is the shape of defect this whole module exists to find: the rule
# was written down, the rule was right, and the code beside it did the other
# thing.
#
# So: everything a replayed record is judged against is spelled out here, in
# plain strings and plain dicts, derived from nothing. That has a cost -- two
# statements of the same rule can drift -- and the cost is paid deliberately:
#
#   * drift is a TEST failure, not a silent agreement. The conformance tests
#     in tests/test_agent_differential.py compare these tables element by
#     element against the production ones and name the difference.
#   * agreement by construction is not recoverable by any test at all. A
#     reader that calls the gate agrees with a broken gate perfectly, and
#     there is no assertion that can see it from outside.
#
# A restatement that is merely a copy of the table is still worth having for
# the second reason. It is not worth pretending it is more than that: two
# statements can share a MISUNDERSTANDING that the log cannot reveal, so an
# empty diff here is evidence, not proof.
# ---------------------------------------------------------------------------

#: Every authority state this reader knows. A record naming anything else is
#: reported rather than applied: a state this reader cannot reason about is
#: not a state it may silently carry forward.
_AUTH_STATES = frozenset({
    "PROPOSED", "UNDER_REVIEW", "VERIFIED", "PROMOTED", "STALE",
    "SUPERSEDED", "REVOKED", "REJECTED",
})

#: Who may act on an authority record.
_AUTH_ROLES = frozenset({"PROPOSER", "VERIFIER", "PROMOTER", "SYSTEM"})

#: Where a record is born.
_AUTH_INITIAL = "PROPOSED"

#: States nothing may leave (I2). Leaving one is a revival, and recovery is a
#: NEW record with new evidence, which leaves a trail.
_AUTH_TERMINAL = frozenset({"REVOKED", "REJECTED"})

#: The one state carrying canonical authority.
_AUTH_PROMOTED = "PROMOTED"


@dataclass(frozen=True)
class _Rule:
    """One permitted authority transition, as this reader states it."""

    #: Roles permitted to trigger it. Empty would mean nobody.
    roles: frozenset
    #: Evidence keys that must be present, and digest-shaped unless the key
    #: is an identity rather than content.
    evidence: frozenset = frozenset()
    #: True when the actor must differ from the record's proposer (I4).
    distinct_actor: bool = False
    #: Evidence keys the transition must supply itself, with a value the
    #: record did not already carry (I3): the merge satisfies ``evidence``
    #: with what the record had, and that is not a fresh verification.
    fresh: frozenset = frozenset()
    #: Evidence keys the transition may set anew, when they are not the
    #: ones it needs (I6, AUD-309).
    brings: frozenset | None = None


#: The authority transition graph. (src, dst) -> the rule that permits it.
#: Any pair absent from this table is forbidden, which is what makes the
#: forbidden states unreachable rather than merely unwritten.
_AUTH_EDGES = {
    # D-2026-105: picking a claim up for review is not the proposer's.
    ("PROPOSED", "UNDER_REVIEW"): _Rule(frozenset({"VERIFIER"}),
                                        distinct_actor=True),
    ("PROPOSED", "REJECTED"): _Rule(
        frozenset({"VERIFIER"}), frozenset({"rejection_reason"}), True),
    ("UNDER_REVIEW", "VERIFIED"): _Rule(
        frozenset({"VERIFIER"}), frozenset({"verification_report"}), True,
        frozenset({"verification_report"})),
    ("UNDER_REVIEW", "REJECTED"): _Rule(
        frozenset({"VERIFIER"}), frozenset({"rejection_reason"}), True,
        brings=frozenset({"rejection_reason", "verification_report"})),
    # I1: the ONLY edge into PROMOTED, and it needs a different actor.
    ("VERIFIED", "PROMOTED"): _Rule(
        frozenset({"PROMOTER"}),
        frozenset({"verification_report", "policy_id"}), True,
        brings=frozenset({"policy_id"})),
    ("VERIFIED", "STALE"): _Rule(
        frozenset({"SYSTEM"}), frozenset({"invalidated_by"})),
    ("PROMOTED", "STALE"): _Rule(
        frozenset({"SYSTEM"}), frozenset({"invalidated_by"})),
    ("PROMOTED", "SUPERSEDED"): _Rule(
        frozenset({"PROMOTER"}), frozenset({"superseded_by"})),
    ("PROMOTED", "REVOKED"): _Rule(
        frozenset({"PROMOTER"}), frozenset({"revocation_reason"})),
    ("VERIFIED", "REVOKED"): _Rule(
        frozenset({"PROMOTER"}), frozenset({"revocation_reason"})),
    # I3: STALE returns only through re-verification.
    ("STALE", "UNDER_REVIEW"): _Rule(frozenset({"VERIFIER"}),
                                     distinct_actor=True),
    ("STALE", "SUPERSEDED"): _Rule(
        frozenset({"PROMOTER"}), frozenset({"superseded_by"})),
    ("STALE", "REVOKED"): _Rule(
        frozenset({"PROMOTER"}), frozenset({"revocation_reason"})),
    ("SUPERSEDED", "REVOKED"): _Rule(
        frozenset({"PROMOTER"}), frozenset({"revocation_reason"})),
}

#: Evidence keys that name an IDENTITY rather than a piece of content, and so
#: are required to be present and non-empty rather than digest-shaped. Stated
#: as a set rather than as a special case buried in a loop so that adding a
#: second such key is a decision somebody makes on purpose.
_AUTH_IDENTITY_EVIDENCE = frozenset({"policy_id"})

_HEX = frozenset("0123456789abcdef")


def _is_digest(value: object) -> TypeGuard[str]:
    """True for a lowercase 64-character sha256 hex digest, and nothing else.

    Restated rather than imported for the same reason as everything else
    here. Uppercase is rejected deliberately: one logical digest with two
    spellings makes a set of digests contain duplicates that compare unequal.
    """
    return (isinstance(value, str) and len(value) == 64
            and all(c in _HEX for c in value))


def _create_refusal(p: dict, actor: str, recs: dict) -> str | None:
    """Why the store would refuse this create, restated (D-2026-140).

    A create introduces a CLAIM: it is born in the initial state, proposed
    by whoever appended it, citing evidence by digest, depending only on
    records already held. The store refused every other create on load; this
    reader folded each of them, so a record born PROMOTED was canonical here
    and nowhere else -- and the second reader is the only reader of a log the
    store will not load.
    """
    rid, kind, pid = p.get("record_id"), p.get("kind"), p.get("policy_id")
    if not isinstance(rid, str) or not rid:
        # Restated, AUD-185: the store refuses it, and could not snapshot
        # a record named by a number among the others.
        return "is named by something other than a non-empty string"
    if not isinstance(kind, str) or not kind:
        return f"is of kind {kind!r}; a kind is a non-empty string"
    if pid is not None and (not isinstance(pid, str) or not pid):
        return f"names the policy {pid!r}; a policy is named by an id"
    state = p.get("state", _AUTH_INITIAL)
    if state != _AUTH_INITIAL:
        return (f"is created directly in {state!r}; every state after "
                f"{_AUTH_INITIAL} is reached by a transition authorized on "
                "its own terms")
    if p.get("proposer") != actor:
        return (f"names {p.get('proposer')!r} as its proposer but was "
                f"appended by {actor!r}; separation of duties is measured "
                "from who proposed it")
    evidence = p.get("evidence", {})
    if not isinstance(evidence, dict):
        return "carries evidence that is not a mapping"
    for k, v in evidence.items():
        if not _is_digest(v):
            return (f"cites evidence {k!r} that is not a sha256 digest, so "
                    "what was cited could be altered after the fact")
    deps = p.get("depends_on", [])
    if not isinstance(deps, list):
        return "carries dependencies that are not a list"
    for dep in deps:
        if dep not in recs:
            return (f"depends on {dep!r}, which nothing has recorded")
    return None


def _auth_refusal(*, record_id, src, dst, actor, role, evidence, proposer,
                  policy_id, prior=None):
    """Why this authority transition would be refused, or None if it stands.

    A STRING rather than an exception, because this reader diagnoses instead
    of enforcing: one bad record must not hide the twenty after it.
    """
    if src not in _AUTH_STATES:
        return (f"{src!r} is not an authority state this reader knows, so it "
                "cannot say what may follow it")
    if dst not in _AUTH_STATES:
        return (f"{dst!r} is not an authority state this reader knows; a "
                "record may not invent one")
    if role not in _AUTH_ROLES:
        return (f"{role!r} is not a role this reader knows; a record may not "
                "invent the authority it acts under")

    if src in _AUTH_TERMINAL:
        return (f"I2: {src} is terminal; {record_id} cannot leave it. Create "
                "a new record with new evidence instead.")

    rule = _AUTH_EDGES.get((src, dst))
    if rule is None:
        return (f"no edge {src} -> {dst}; permitted targets are "
                f"{sorted(d for (s, d) in _AUTH_EDGES if s == src)}")

    if role not in rule.roles:
        return (f"role {role} may not perform {src} -> {dst}; requires one "
                f"of {sorted(rule.roles)}")

    if rule.distinct_actor:
        if proposer is None:
            return (f"I4: {src} -> {dst} requires a distinct actor, but the "
                    "record's proposer is unknown; refusing rather than "
                    "assuming separation of duties")
        if actor == proposer:
            return (f"I4: {actor!r} proposed {record_id} and may not also "
                    f"perform {src} -> {dst}")

    missing = sorted(rule.evidence - set(evidence))
    if missing:
        return f"I6: {src} -> {dst} requires evidence {missing}"

    # ``prior`` is the record's evidence before this transition; ``evidence``
    # is that merged with the transition's own.
    prior = prior or {}
    inherited = sorted(k for k in rule.fresh
                       if evidence.get(k) == prior.get(k))
    if inherited:
        return (f"I3: {src} -> {dst} requires fresh evidence {inherited}: "
                "the record already carried it, so this transition verified "
                "nothing new")

    for key in sorted(rule.evidence):
        val = evidence.get(key)
        if key in _AUTH_IDENTITY_EVIDENCE:
            if not isinstance(val, str) or not val:
                return f"I5: {key} must be a non-empty id"
            continue
        if not _is_digest(val):
            return (f"I6: evidence {key!r} must be a sha256 digest, got "
                    f"{type(val).__name__}; evidence is referenced by content "
                    "so it cannot be altered after being cited")

    # Restated, AUD-309: what the record cites is its proposer's, and a
    # transition brings what it is decided on, or a note.
    anew = rule.evidence if rule.brings is None else rule.brings
    for key, val in sorted(evidence.items()):
        if key in anew or key in prior and val == prior[key]:
            continue
        if key in prior:
            return (f"I6: {src} -> {dst} changes the {key!r} that "
                    f"{record_id} cites; that is its proposer's")
        if key not in rule.evidence and _is_digest(val):
            return (f"I6: {src} -> {dst} adds a {key!r} to what {record_id} "
                    "cites, and is not decided on one")

    if dst == _AUTH_PROMOTED and policy_id is None:
        return "I5: promotion requires an explicit policy identity in force"
    return None


#: Every task state this reader knows.
_TASK_STATES = frozenset({
    "CREATED", "VALIDATED", "QUEUED", "LEASED", "EXECUTING", "COMPLETED",
    "FAILED", "TIMED_OUT", "CANCELLED", "VERIFIED", "REJECTED", "INVALIDATED",
})

#: Who may move a task.
_TASK_ROLES = frozenset({"SUBMITTER", "SCHEDULER", "WORKER", "VERIFIER",
                         "SYSTEM"})

_TASK_INITIAL = "CREATED"

#: Finished work. No further PROGRESS is possible from these -- which is not
#: the same as sealed: VERIFIED -> INVALIDATED records a fact ABOUT finished
#: work, and is in the table below for exactly that reason.
_TASK_TERMINAL = frozenset({"VERIFIED", "REJECTED", "CANCELLED",
                            "INVALIDATED"})

_TASK_LEASED = "LEASED"
_TASK_EXECUTING = "EXECUTING"
#: Who records what a governed tool produced: the runner, under this name,
#: while the task executes (governed_tasks._capture), restated.
_CAPTURER = "system"
#: The root that a verifier reads a task's files under
#: (governed_tasks.READ_ROOT_ID), restated.
_READ_ROOT = "repo"
_TASK_QUEUED = "QUEUED"
_TASK_COMPLETED = "COMPLETED"
_TASK_VERIFIED = "VERIFIED"


@dataclass(frozen=True)
class _TaskRule:
    """One permitted task transition, as this reader states it."""

    roles: frozenset
    #: True when the actor must differ from the one that executed the task.
    distinct_actor: bool = False
    #: True when the mover must hold the task's current, unexpired lease.
    lease: bool = False


#: States a task may be cancelled from: every pre-terminal one.
_TASK_CANCELLABLE = ("CREATED", "VALIDATED", "QUEUED", "LEASED", "EXECUTING")

#: The task transition graph.
_TASK_EDGES = {
    ("CREATED", "VALIDATED"): _TaskRule(
        frozenset({"SUBMITTER", "SCHEDULER"})),
    ("CREATED", "REJECTED"): _TaskRule(
        frozenset({"SUBMITTER", "SCHEDULER"})),
    ("VALIDATED", "QUEUED"): _TaskRule(frozenset({"SCHEDULER"})),
    ("QUEUED", "LEASED"): _TaskRule(frozenset({"SCHEDULER", "WORKER"})),
    ("LEASED", "EXECUTING"): _TaskRule(frozenset({"WORKER"}), lease=True),
    ("EXECUTING", "COMPLETED"): _TaskRule(frozenset({"WORKER"}), lease=True),
    ("EXECUTING", "FAILED"): _TaskRule(frozenset({"WORKER"}), lease=True),
    ("EXECUTING", "TIMED_OUT"): _TaskRule(frozenset({"WORKER", "SYSTEM"})),
    # The ONLY edge into VERIFIED, and it needs a different actor.
    ("COMPLETED", "VERIFIED"): _TaskRule(
        frozenset({"VERIFIER"}), distinct_actor=True),
    ("COMPLETED", "REJECTED"): _TaskRule(
        frozenset({"VERIFIER"}), distinct_actor=True),
    **{(s, "CANCELLED"): _TaskRule(
        frozenset({"SUBMITTER", "SCHEDULER", "SYSTEM"}))
       for s in _TASK_CANCELLABLE},
    # A lapsed lease returns the work to the queue rather than stranding it.
    ("LEASED", "QUEUED"): _TaskRule(frozenset({"SCHEDULER", "SYSTEM"})),
    ("EXECUTING", "QUEUED"): _TaskRule(frozenset({"SCHEDULER", "SYSTEM"})),
    # Retry paths for the outcomes that are retryable.
    ("FAILED", "QUEUED"): _TaskRule(frozenset({"SCHEDULER"})),
    ("TIMED_OUT", "QUEUED"): _TaskRule(frozenset({"SCHEDULER"})),
    # An input changed, so a prior verification no longer describes it.
    ("VERIFIED", "INVALIDATED"): _TaskRule(frozenset({"SYSTEM"})),
}

#: The fields a lease record must carry, and the one it may. Restated so that
#: a lease shape this build cannot interpret is a finding rather than a
#: TypeError from somebody else's constructor.
_LEASE_REQUIRED = frozenset({"lease_id", "holder", "granted_seq",
                             "expires_after_seq"})
_LEASE_OPTIONAL = frozenset({"holder_process"})


def _parse_lease(raw):
    """The lease as plain fields, or None if this reader cannot read it."""
    if not isinstance(raw, dict) or not raw:
        return None
    keys = set(raw)
    if not _LEASE_REQUIRED <= keys:
        return None
    if not keys <= (_LEASE_REQUIRED | _LEASE_OPTIONAL):
        return None
    # Each field of its kind (AUD-306). Not a special case for bools,
    # deliberately: production asks isinstance too, and Python's True IS 1
    # there, so a reader that refused booleans would disagree with the gate
    # about an input the gate accepts.
    if not all(isinstance(raw[k], str) for k in ("lease_id", "holder")) or \
            not all(isinstance(raw[k], int)
                    for k in ("granted_seq", "expires_after_seq")):
        return None
    # What it may leave out is None, as the first reader has it. Left out
    # here too, one lease that both had read was a divergence between them
    # (AUD-324).
    return {"holder_process": None, **raw}


#: How a run ends, as its execution record says it, restated.
_RUN_ENDS = frozenset({"COMPLETED", "FAILED", "TIMED_OUT", "CANCELLED",
                       "DENIED"})


def _strange_run(p: dict, tool) -> str | None:
    """Why an execution record is none of a run of ``tool``, or None,
    restated (AUD-321)."""
    if p.get("tool_id") != tool:
        return f"is of tool {p.get('tool_id')!r}, and it runs {tool!r}"
    if not isinstance(p.get("outcome"), str) or \
            p["outcome"] not in _RUN_ENDS:
        return f"ended as {p.get('outcome')!r}, which is no way a run ends"
    if p["outcome"] == "COMPLETED" and (
            p.get("exit_status") != 0 or p.get("signal_number") is not None):
        return (f"completed, and exited {p.get('exit_status')!r} on signal "
                f"{p.get('signal_number')!r}")
    if p.get("result_digest") != _sci_json_digest(
            {k: v for k, v in p.items()
             if k not in ("task_id", "result_digest")}):
        return "names a result that is not the digest of what it says"
    return None


def _file_digests(files) -> tuple:
    """The digests in a table of files by name, and nothing of another
    shape."""
    return tuple(d for d in files.values() if isinstance(d, str)) \
        if isinstance(files, dict) else ()


def _outputs_of(p: dict) -> dict:
    """Where a run left each of its outputs, and what lay there, by the
    record of it."""
    files, at = p.get("output_digests"), p.get("output_paths")
    return {str(at.get(name, name)) if isinstance(at, dict) else name: dg
            for name, dg in files.items()} if isinstance(files, dict) else {}


def _each_of(compared: list, outputs: dict) -> bool:
    """Whether ``compared`` names every output that a run left, and no
    other, each as it lies beneath one directory."""
    name = compared[0]
    return any({at[:-len(name)] + c for c in compared} == set(outputs)
               for at in outputs if f"/{at}".endswith(f"/{name}"))


def _task_refusal(*, task_id, src, dst, actor, role, at_seq, lease, lease_id,
                  executed_by, result_digest, submitter, granted, gave=None,
                  ended=None):
    """Why this task transition would be refused, or None if it stands.
    ``gave`` and ``ended`` are what the run of the attempt the task is in
    gave, and how it ended: None where the attempt has no run yet."""
    if src not in _TASK_STATES:
        return (f"{src!r} is not a task state this reader knows, so it "
                "cannot say what may follow it")
    if dst not in _TASK_STATES:
        return (f"{dst!r} is not a task state this reader knows; a record "
                "may not invent one")
    if role not in _TASK_ROLES:
        return (f"{role!r} is not a task role this reader knows; a record "
                "may not invent the authority it acts under")

    rule = _TASK_EDGES.get((src, dst))
    if rule is None:
        if src in _TASK_TERMINAL:
            return (f"{src} is terminal; task {task_id} cannot leave it. "
                    "Recovery is a NEW task, which leaves a trail; reviving "
                    "this one would not.")
        return (f"no edge {src} -> {dst}; permitted targets are "
                f"{sorted(d for (s, d) in _TASK_EDGES if s == src)}")

    if role not in rule.roles:
        return (f"role {role} may not perform {src} -> {dst}; requires one "
                f"of {sorted(rule.roles)}")

    # Whose the task is, restated (AUD-259): its submitter moves it as its
    # submitter, and whoever holds it moves it as its worker.
    if role == "SUBMITTER" and actor != submitter:
        return (f"{actor!r} moves it as its submitter, and {submitter!r} "
                "submitted it")
    if role == "WORKER" and src in (_TASK_LEASED, _TASK_EXECUTING) \
            and lease and lease.get("holder") != actor:
        return (f"lease {lease.get('lease_id')!r} is held by "
                f"{lease.get('holder')!r}, not {actor!r}")
    if role == "WORKER" and dst == _TASK_LEASED and granted \
            and granted.get("holder") != actor:
        return (f"{actor!r} takes it, in a lease held by "
                f"{granted.get('holder')!r}")

    if rule.lease:
        if not lease:
            return (f"{src} -> {dst} requires the task's lease, and it holds "
                    "none")
        if lease_id != lease.get("lease_id"):
            return (f"lease {lease_id!r} is not this task's lease "
                    f"({lease.get('lease_id')!r}); a worker reporting on work "
                    "it does not own is reporting on work someone else may "
                    "have redone")
        end = lease["expires_after_seq"]
        if at_seq > end:
            return (f"lease {lease.get('lease_id')!r} lapsed after seq "
                    f"{end}; the log is at {at_seq}. A worker back from the "
                    "dead does not get to report success.")
    elif lease_id is not None and dst != _TASK_LEASED and (
            not lease or lease_id != lease.get("lease_id")):
        # Restated (AUD-375): a move that need cite no lease, and cites one,
        # is under this task's or of another attempt.
        return (f"{src} -> {dst} cites lease {lease_id!r:.80}, and the task "
                f"is held under {(lease or {}).get('lease_id')!r}")

    if rule.distinct_actor:
        if executed_by is None:
            return (f"{src} -> {dst} requires an actor distinct from the "
                    "executor, but no executor is recorded; refusing rather "
                    "than assuming independence")
        if actor == executed_by:
            return (f"{actor!r} executed {task_id} and may not also perform "
                    f"{src} -> {dst}. An agent that verifies its own work "
                    "has not verified anything.")

    if dst == _TASK_COMPLETED and not _is_digest(result_digest or ""):
        return ("COMPLETED requires the digest of the execution result; a "
                "completion with no result to point at is an assertion")
    # Restated (AUD-321): on a run of this attempt, that completed.
    if dst == _TASK_COMPLETED and ended is None:
        return ("this attempt has no execution record; nothing says that "
                "its tool was run")
    if dst == _TASK_COMPLETED and ended != "COMPLETED":
        return (f"its run is recorded as {ended!r}; what did not complete "
                "completes no task")
    if dst == _TASK_COMPLETED and result_digest != gave:
        return (f"it cites result {str(result_digest)[:12]}, and its run "
                f"gave {str(gave)[:12]}")
    if result_digest is not None and result_digest != gave:
        # Restated, AUD-310: no other move gives a task another result.
        return (f"it names result {str(result_digest)[:12]}, and its run "
                f"gave {str(gave)[:12]}")
    return None


# ---------------------------------------------------------------------------
# SCIENTIFIC ADMISSION, RESTATED.
#
# For a record of kind scientific_result, the edge into VERIFIED or PROMOTED
# is not authority because the table above permits it. The cited bundle and
# report are read, held to the admission policy the transition names, and
# bound to the governed tasks that produced them. Production decides this in
# agent_substrate.result_rules and the origin view of
# agent_substrate.governed_model; this reader decides it again from the log and
# the evidence bytes, in its own code, importing neither -- nor
# agent_substrate.canonical: the digest a report must name is recomputed below
# from its definition.
#
# Three outcomes, and they are not two:
#   ADMITTED      the evidence resolves here and supports the transition;
#   refused       it resolves and does NOT -- reported as unauthorized and
#                 not applied, like any transition the rules refuse;
#   UNVERIFIABLE  it cannot be read here (no evidence store given, or a cited
#                 digest that does not resolve): the record keeps the state
#                 the log walked it to, and is not canonical.
# ---------------------------------------------------------------------------

_SCI_KIND = "scientific_result"

#: The states whose entry is an admission.
_SCI_ADMITTING = frozenset({"VERIFIED", "PROMOTED"})
#: NF-1T: a record whose kind begins with this has NO admission policy, so
#: no edge into VERIFIED or PROMOTED (agent_substrate.learned_rules, restated).
_LEARNED_PREFIX = "learned_"

#: Admission policies this reader can decide under. A transition naming any
#: other -- or none -- is refused: old authority is not re-read under a rule
#: it was never admitted by.
_SCI_POLICY_V2 = "scientific_result.admission/2"
_SCI_POLICIES = frozenset({"scientific_result.admission/1", _SCI_POLICY_V2})

_SCI_ADMITTED = "ADMITTED"
_SCI_UNVERIFIABLE = "UNVERIFIABLE"

#: The fields of a ResultBundle and of a VerificationResult record, as this
#: reader states them. Sorted tuples rather than sets, so a conformance test
#: that finds them different can print the difference in order.
_SCI_BUNDLE_FIELDS = (
    "artifacts", "convergence", "environment_digest",
    "implementation_digest", "invariants", "model_id", "model_version",
    "observation_kind", "outputs", "parameter_digest", "parameters",
    "provenance", "schema_version", "seeds", "solver_config", "warnings")
_SCI_REPORT_FIELDS = (
    "check_id", "check_type", "criterion", "criterion_derivation",
    "establishes", "evidence", "independence", "limitations", "measured",
    "observations", "producer_implementation_digest", "shared_components",
    "status", "subject_digest", "subject_model", "threshold", "verifier_id",
    "verifier_implementation_digest")
#: Under admission/2 the report also states its agreement (AUD-025).
_SCI_REPORT_FIELDS_V2 = tuple(sorted(_SCI_REPORT_FIELDS + ("agreement",)))

#: Governed tools whose captured artefacts count, by what they are. A report
#: from any other tool -- or from no tool -- is not a governed verification.
_SCI_CHECK_TOOLS = frozenset({"model.independent_check"})
#: The last two are run tools of models this repository no longer carries:
#: no task can be created under them, and they are recognised so that a
#: history which used them replays to what it recorded.
_SCI_RUN_TOOLS = frozenset({"model.thermal.slab_transient.run",
                            "model.thermal.rc2_network.run",
                            "model.surface.langmuir_capture.run",
                            "model.fmi.thermal_rc2.run",
                            "model.thermal.conduction_1d.run",
                            "model.thermal.conduction_2d_axisymmetric.run"})


class _SciUnreadable(Exception):
    """A cited digest does not resolve to its own bytes here."""


def _sci_json_digest(obj) -> str:
    """The digest a report names its subject by: sha256 of the one canonical
    JSON text (sorted keys, ASCII, no whitespace, no NaN)."""
    import hashlib
    import json
    text = json.dumps(obj, sort_keys=True, ensure_ascii=True,
                      separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sci_not_json(token: str):
    raise ValueError(f"{token} is not JSON")


def _sci_fetch(evidence, sha: str):
    """The parsed document ``sha`` names, or the string ``"not JSON"``: of
    one that says ``NaN``, which the first reader does not take either, and
    of one nested so deep that nothing reads it, which ended this replay.

    Raises :class:`_SciUnreadable` when the store does not give back bytes
    that hash to ``sha`` -- re-hashed HERE rather than trusted to the store,
    which is production code this reader does not lean on."""
    import hashlib
    import json
    try:
        raw = evidence.get(sha)
    except Exception as exc:                             # noqa: BLE001
        raise _SciUnreadable(
            f"{sha[:12]} does not resolve ({type(exc).__name__})") from None
    if not isinstance(raw, (bytes, bytearray)) \
            or hashlib.sha256(raw).hexdigest() != sha:
        raise _SciUnreadable(f"{sha[:12]} did not come back as its own bytes")
    try:
        return json.loads(raw, parse_constant=_sci_not_json)
    except (ValueError, RecursionError):
        return "not JSON"


def _sci_invariants_hold(bundle) -> bool:
    inv = bundle.get("invariants")
    return (isinstance(inv, list) and len(inv) > 0
            and all(isinstance(i, dict) and i.get("holds") is True
                    for i in inv))


#: no finite float reaches it, and NaN compares with nothing
_SCI_INF = float("inf")


def _sci_number(v: object) -> TypeGuard[float]:
    """A number a float holds, and holds finitely -- restated without the
    math module, which this reader's allow-list does not hold. An integer
    too large for a float is refused, not raised."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:
        f = float(v)
    except OverflowError:
        return False
    return -_SCI_INF < f < _SCI_INF


def _sci_agreement_ok(bundle, report) -> bool:
    """Restated (AUD-025): the report states, for each output it compared,
    the check's own finite value and error, in the output's unit, each
    output named once and an OK output of this bundle."""
    agree = report.get("agreement")
    if not isinstance(agree, list) or not agree:
        return False
    outputs = {o.get("name"): o for o in bundle.get("outputs") or ()
               if isinstance(o, dict)}
    seen: set = set()
    for entry in agree:
        if not (isinstance(entry, list) and len(entry) == 2
                and isinstance(entry[0], str)
                and isinstance(entry[1], dict)) or entry[0] in seen:
            return False
        seen.add(entry[0])
        o = outputs.get(entry[0])
        oq = o.get("quantity") if isinstance(o, dict) else None
        q = entry[1]
        v, r = q.get("value"), q.get("resolution")
        if (o is None or o.get("status") != "OK"
                or not isinstance(oq, dict)
                or not _sci_number(v)
                or not _sci_number(r)
                or r < 0
                or q.get("unit") != oq.get("unit")):
            return False
    return True


#: The content rule as a table: (what is asked, the question). Each question
#: takes the bundle, the report, and the digest of the bundle. The report's
#: fields, and under admission/2 its agreement, are asked by _sci_content.
_SCI_CONTENT = (
    ("the bundle has exactly a ResultBundle's fields",
     lambda b, r, d: tuple(sorted(b)) == _SCI_BUNDLE_FIELDS),
    ("the report is about this bundle",
     lambda b, r, d: r.get("subject_digest") == d),
    ("the check passed",
     lambda b, r, d: r.get("status") == "PASS"),
    ("the check is an independent implementation",
     lambda b, r, d: r.get("check_type") == "INDEPENDENT_IMPLEMENTATION"),
    ("the check establishes independent numerical agreement and nothing "
     "more -- not experimental validation",
     lambda b, r, d: r.get("establishes")
     == "INDEPENDENT_NUMERICAL_AGREEMENT"),
    ("the check declares an independence",
     lambda b, r, d: r.get("independence") not in (None, "NONE")),
    ("the report names this bundle's producer",
     lambda b, r, d: r.get("producer_implementation_digest")
     == b.get("implementation_digest")),
    ("the verifying code is not the producer's",
     lambda b, r, d: _is_digest(r.get("verifier_implementation_digest"))
     and r.get("verifier_implementation_digest")
     != b.get("implementation_digest")),
    ("the bundle is a simulation result",
     lambda b, r, d: b.get("observation_kind") == "SIMULATION_RESULT"),
    ("the bundle ran invariants and every one holds",
     lambda b, r, d: _sci_invariants_hold(b)),
)


def _sci_content(policy) -> tuple:
    """The content questions under ``policy``: the shared table, the
    report's exact fields as the policy states them, and under admission/2
    the agreement the observation is bounded by (AUD-025)."""
    fields = (_SCI_REPORT_FIELDS_V2 if policy == _SCI_POLICY_V2
              else _SCI_REPORT_FIELDS)
    rows: tuple = _SCI_CONTENT + (
        (f"the report has exactly a VerificationResult's fields under "
         f"{policy}", lambda b, r, d: tuple(sorted(r)) == fields),)
    if policy == _SCI_POLICY_V2:
        rows += (("the report states the check's own value and error for "
                  "each output it compared",
                  lambda b, r, d: _sci_agreement_ok(b, r)),)
    return rows


def _sci_task_producers(tasks: dict, sha: str, tools: frozenset,
                        at_seq: int) -> list:
    """``(task_id, executor)`` for every task of ``tools`` that captured
    ``sha`` and was still VERIFIED at ``at_seq``. A capture is its runner's,
    made while the task executed (``reconstruct_tasks``), so it precedes the
    task's one verdict. ``executor`` is whoever the last execution record
    before the verdict names."""
    found = []
    for tid, t in sorted(tasks.items()):
        if t.get("tool_id") not in tools:
            continue
        state_then = None
        verdict = None
        for seq, state in t.get("history", ()):
            if seq >= at_seq:
                break
            state_then = state
            if state == "VERIFIED" and verdict is None:
                verdict = seq
        if state_then != "VERIFIED" or verdict is None:
            continue
        if not any(dg == sha for _, dg in t.get("captured", ())):
            continue
        before = [actor for seq, actor in t.get("executions", ())
                  if seq < verdict]
        found.append((tid, before[-1] if before else None))
    return found


def _told_apart(ev, p: dict, known: dict) -> None:
    """Who each instance is, from the records that register and retire it:
    the agent it is a run of, its roles, and whether it has left. The first
    of each counts; :func:`_sub_agent_register` says what is wrong with
    them."""
    if ev.action == "agent.register":
        who = p.get("identity")
        if isinstance(who, dict):
            roles = who.get("roles")
            known.setdefault(str(who.get("instance_id")), {
                "agent": str(who.get("agent_id")), "left": None,
                "since": ev.seq,
                "roles": [str(r) for r in roles]
                if isinstance(roles, list) else []})
    elif ev.action == "agent.retire":
        cur = known.get(str(p.get("instance_id")))
        if cur is not None and cur["left"] is None:
            cur["left"] = ev.seq


def _whose(known: dict, who):
    """The agent that ``who`` is a run of, as the directory had registered
    it; ``who`` itself where nobody had (AUD-277)."""
    return known[who]["agent"] if who in known else who


def _no_part(known: dict, who: str, role: "str | None") -> "str | None":
    """Why ``who`` may not act in ``role``, restated (AUD-336), from the
    directory as it stood there: it had left, or is registered for something
    else. A party nobody registered is taken for itself, and of an act that
    the directory has no role for, None, only the first is asked."""
    cur = known.get(who)
    if cur is None:
        return None
    if cur["left"] is not None:
        return f"who had left at seq {cur['left']}"
    if role is not None and role not in cur["roles"]:
        does = {"PROPOSER": "propose", "EXECUTOR": "execute",
                "VERIFIER": "verify"}[role]
        return f"who is registered as {sorted(cur['roles'])}, not to {does}"
    return None


def _may_not_depend(cur: dict, ev, grants: dict,
                    delegations: dict) -> "str | None":
    """Why ``ev`` may not make the record ``cur`` rest on another, under a
    role registry, or None (AUD-271): it is the proposer's to say until a
    verifier takes the claim up, and then a verifier's or a promoter's of
    its kind."""
    fresh = cur["state"] == "PROPOSED"
    asked = [_role_refusal(grants, delegations, ev.actor, role,
                           f"kind:{cur['kind']}", ev.seq)
             for role in (("PROPOSER",) if fresh
                          else ("VERIFIER", "PROMOTER"))]
    if None not in asked:
        return f"{asked[0][0]}: {asked[0][1]}"
    if fresh and ev.actor != cur["proposer"]:
        return (f"{cur['proposer']!r} proposed it, and until a verifier "
                "takes it up what it rests on is its proposer's to say")
    return None


def _judges_itself(known: dict, judge: str, made_by,
                   verdict: bool = True) -> "str | None":
    """Why the verdict of ``judge`` on what ``made_by`` made is not a second
    party's, restated (AUD-331), from the directory as it stood when the
    verdict was given. Of a promotion, which is no ``verdict``, it is not
    asked what the promoter is registered to do."""
    if judge in made_by:
        return "whose own work it is"
    why = _no_part(known, judge, "VERIFIER" if verdict else None)
    if why is not None:
        return why
    its = _whose(known, judge)
    twins = sorted(str(w) for w in made_by if _whose(known, w) == its)
    if twins:
        return f"a run of agent {its!r}, as are {twins}, whose work it is"
    return None


def _sci_admission(*, record_id, evidence, policy, proposer, actor, at_seq,
                   store, tasks, known=None, verified_by=None):
    """``(verdict, why)`` for a scientific_result entering VERIFIED or
    PROMOTED at ``at_seq``. ``verdict`` is ADMITTED, UNVERIFIABLE, or None
    for refused. ``tasks`` is a zero-argument callable returning this
    module's own task replay of the same log. ``known`` is what the directory
    held of each party by then: two runs of one agent are one party
    (AUD-277). ``verified_by`` is who gave the verdict that a promotion
    stands on, None for the verdict itself."""
    if policy not in _SCI_POLICIES:
        return None, (f"admission policy {policy!r} is not one this reader "
                      f"decides under ({sorted(_SCI_POLICIES)})")
    bundle_sha = evidence.get("result_bundle")
    report_sha = evidence.get("verification_report")
    for name, sha in (("result_bundle", bundle_sha),
                      ("verification_report", report_sha)):
        if not _is_digest(sha):
            return None, f"{record_id} cites no {name} digest"
    if store is None:
        return _SCI_UNVERIFIABLE, ("no evidence store was given to this "
                                   "reader, so nothing it cites can be read")
    try:
        bundle = _sci_fetch(store, bundle_sha)
        report = _sci_fetch(store, report_sha)
    except _SciUnreadable as exc:
        return _SCI_UNVERIFIABLE, str(exc)
    if not isinstance(bundle, dict) or not isinstance(report, dict):
        return None, "the cited bundle or report is not a JSON object"
    try:
        subject = _sci_json_digest(bundle)
    except ValueError:
        return None, "the cited bundle has no canonical form"
    failed = [asked for asked, question in _sci_content(policy)
              if not question(bundle, report, subject)]
    if failed:
        return None, "not so: " + "; ".join(failed)
    view = tasks()
    checks = _sci_task_producers(view, report_sha, _SCI_CHECK_TOOLS, at_seq)
    runs = _sci_task_producers(view, bundle_sha, _SCI_RUN_TOOLS, at_seq)
    if not checks:
        return None, (f"report {report_sha[:12]} was captured by no governed "
                      "verification task standing VERIFIED before this "
                      "transition")
    if not runs:
        return None, (f"bundle {bundle_sha[:12]} was captured by no governed "
                      "model run standing VERIFIED before this transition")
    known = known or {}
    ran_it = {_whose(known, who) for _, who in runs}
    verdict = verified_by is None
    decided = {_whose(known, x) for x in (proposer, actor, verified_by)}
    independent = [tid for tid, who in checks
                   if who is not None and _whose(known, who) not in decided
                   and _whose(known, who) not in ran_it]
    if not independent:
        return None, ("no verification of this report was executed by "
                      "someone other than the proposer, the decider and "
                      "the model run's executor, and by no other run of an "
                      "agent of theirs")
    why = _judges_itself(known, actor, (
        proposer, *(who for _, who in runs)) if verdict else (proposer,),
        verdict)
    if why is not None:
        return None, f"it is decided by {actor!r}, {why}"
    if not verdict and _whose(known, verified_by) in ran_it:
        return None, (f"it was verified by {verified_by!r}, whose own run, or "
                      "another run of whose agent, is what it rests on")
    return _SCI_ADMITTED, f"checked by {', '.join(independent)}"




# ---------------------------------------------------------------------------
# WHO HOLDS A ROLE, RESTATED (AUD-011, AUD-017).
#
# A role registry is a document supplied from outside the log, and a
# delegation and its revocation are records in the log. Each is read here
# from the document and the records, in this module's own words, and is
# never asked of agent_substrate.roles. A reader that asked the registry
# module whether its own grant held would agree with a broken one.
# ---------------------------------------------------------------------------

_ROLE_SCHEMA = "harness/role-registry/v1"
_ROLE_NAMES = frozenset({
    "PROPOSER", "EXECUTOR", "VERIFIER", "PROMOTER", "POLICY_OWNER",
    "SECRET_ISSUER", "EGRESS_ISSUER", "HUMAN_APPROVER", "RELEASE_AUTHORITY"})
#: The roles a holder may pass on, once; the rest are the root's to give.
_ROLE_DELEGABLE = frozenset({"PROPOSER", "EXECUTOR", "VERIFIER", "PROMOTER"})
_ROLE_NAMESPACES = frozenset({"kind", "tool", "budget", "objective", "policy",
                              "secret", "egress", "approval", "release"})
#: The registry roles behind each role a record transition claims. SYSTEM is
#: granted to nobody.
_ROLE_BEHIND = {"PROPOSER": ("PROPOSER",), "VERIFIER": ("VERIFIER",),
                "PROMOTER": ("PROMOTER",), "SYSTEM": ("VERIFIER", "PROMOTER")}
#: The registry role behind each task role. SCHEDULER and SYSTEM move a task
#: for the control plane, and no grant stands behind them.
_TASK_ROLE_BEHIND = {"SUBMITTER": "PROPOSER", "WORKER": "EXECUTOR",
                     "VERIFIER": "VERIFIER"}
_ROLE_DELEGATION_FIELDS = frozenset({"delegation_id", "parent", "role",
                                     "principal", "scope",
                                     "valid_until_seq"})
#: A revocation names exactly these (AUD-117).
_ROLE_REVOKE_FIELDS = frozenset({"delegation_id", "reason"})
#: The registry module's bounds, restated (AUD-117): an id, a principal, a
#: reason and a scope entry are each a name of 1 to 256 characters, and a
#: scope holds at most 256 entries.
_ROLE_MAX_NAME = 256
_ROLE_MAX_SCOPE = 256
#: And exactly what its document and each grant in it name, and how many
#: grants it holds (AUD-409).
_ROLE_MAX_GRANTS = 4096
_ROLE_HEADER = frozenset({"schema", "registry_version", "key_registry",
                          "grants"})
_ROLE_GRANT_FIELDS = frozenset({
    "grant_id", "principal", "role", "scope", "valid_from_seq",
    "valid_until_seq", "revoked_at_seq", "revocation_reason",
    "may_delegate"})


def _role_name(value) -> bool:
    return isinstance(value, str) and 0 < len(value) <= _ROLE_MAX_NAME


def _role_seq(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) \
        and value >= 0


def _role_entry_ok(value) -> bool:
    if value == "*":
        return True
    ns, sep, rest = value.partition(":") if _role_name(value) \
        else ("", "", "")
    return bool(sep) and ns in _ROLE_NAMESPACES and bool(rest)


def _role_grant_reads(g) -> bool:
    """Whether the deployment's reader reads this entry of a registry: it
    names exactly a grant's fields, each of its type, ends no earlier than
    it begins, and says where it was revoked and why, or neither."""
    if not isinstance(g, dict) or set(g) != _ROLE_GRANT_FIELDS:
        return False
    start, end, cut, why = (g["valid_from_seq"], g["valid_until_seq"],
                            g["revoked_at_seq"], g["revocation_reason"])
    return (_role_name(g["grant_id"]) and _role_name(g["principal"])
            and isinstance(g["role"], str) and g["role"] in _ROLE_NAMES
            and isinstance(g["scope"], list)
            and 0 < len(g["scope"]) <= _ROLE_MAX_SCOPE
            and all(_role_entry_ok(x) for x in g["scope"])
            and _role_seq(start)
            and (end is None or _role_seq(end) and end >= start)
            and (cut is None or _role_seq(cut))
            and (why is None or _role_name(why))
            and (cut is None) == (why is None)
            and isinstance(g["may_delegate"], bool))


def _roles_read(doc) -> tuple:
    """``(grants by id, problem)``, from a role registry document. A
    registry object is read through its document, never its methods.

    One the deployment's own reader refuses is refused here (AUD-409): a
    field it does not know, a revocation without a reason or a key registry
    named by a number was read, and the last was then not asked about."""
    if hasattr(doc, "to_document"):
        doc = doc.to_document()
    if (not isinstance(doc, dict) or set(doc) != _ROLE_HEADER
            or doc["schema"] != _ROLE_SCHEMA
            or not isinstance(doc["registry_version"], int)
            or isinstance(doc["registry_version"], bool)
            or not (doc["key_registry"] is None
                    or _role_name(doc["key_registry"]))
            or not isinstance(doc["grants"], list)
            or len(doc["grants"]) > _ROLE_MAX_GRANTS):
        return {}, f"the role registry given is not a {_ROLE_SCHEMA} document"
    grants: dict = {}
    for g in doc["grants"]:
        if not _role_grant_reads(g):
            return {}, ("the role registry holds a grant this reader cannot "
                        f"read: {str(g)[:80]}")
        if g["grant_id"] in grants:
            return {}, f"the role registry holds {g['grant_id']!r} twice"
        if g["may_delegate"] and g["role"] not in _ROLE_DELEGABLE:
            return {}, (f"the role registry lets {g['grant_id']!r} delegate "
                        f"{g['role']}, which only the root gives")
        grants[g["grant_id"]] = g
    return grants, None


def _role_keyholders(roles, authenticator):
    """Who holds a key in the key registry ``roles`` is bound to (AUD-117):
    the principals of that key registry's document, when this reader was
    given a key registry -- through ``authenticator`` -- whose document has
    the digest the role registry's document names. None when it names none,
    or this reader holds none at that digest; then who holds a key is not
    asked here."""
    doc = roles.to_document() if hasattr(roles, "to_document") else roles
    want = doc.get("key_registry") if isinstance(doc, dict) else None
    document = getattr(getattr(authenticator, "registry", None),
                       "to_document", None)
    if want is None or not callable(document):
        return None
    keys = document()
    if _sci_json_digest(keys) != want or not isinstance(
            keys.get("keys"), list):
        return None
    return frozenset(k["principal"] for k in keys["keys"]
                     if isinstance(k, dict)
                     and isinstance(k.get("principal"), str))


def _role_lapse(g: dict, seq: int):
    """``(kind, detail)`` when registry grant ``g`` does not hold at
    ``seq``."""
    if g["revoked_at_seq"] is not None and seq >= g["revoked_at_seq"]:
        return ("REVOKED", f"grant {g['grant_id']!r} was revoked at seq "
                           f"{g['revoked_at_seq']}")
    if seq < g["valid_from_seq"]:
        return ("NOT_YET_VALID", f"grant {g['grant_id']!r} holds from seq "
                                 f"{g['valid_from_seq']}")
    if g["valid_until_seq"] is not None and seq > g["valid_until_seq"]:
        return ("EXPIRED", f"grant {g['grant_id']!r} held until seq "
                           f"{g['valid_until_seq']}")
    return None


def _role_delegation_lapse(d: dict, parent, seq: int):
    if parent is None:
        return ("REVOKED", f"delegation {d['delegation_id']!r} stands on a "
                           "grant the registry does not hold")
    if d["revoked_at_seq"] is not None and seq >= d["revoked_at_seq"]:
        return ("REVOKED", f"delegation {d['delegation_id']!r} was revoked "
                           f"at seq {d['revoked_at_seq']}")
    if seq <= d["seq"]:
        return ("NOT_YET_VALID", f"delegation {d['delegation_id']!r} was "
                                 f"made at seq {d['seq']}")
    if d["valid_until_seq"] is not None and seq > d["valid_until_seq"]:
        return ("EXPIRED", f"delegation {d['delegation_id']!r} held until "
                           f"seq {d['valid_until_seq']}")
    lapse = _role_lapse(parent, seq)
    return None if lapse is None else (
        lapse[0], f"delegation {d['delegation_id']!r} stands on {lapse[1]}")


def _role_covers(scope, value: str) -> bool:
    ns = value.partition(":")[0]
    return "*" in scope or value in scope or f"{ns}:*" in scope


def _role_refusal(grants: dict, delegations: dict, principal, role: str,
                  value: str, seq: int):
    """``(kind, detail)`` when ``principal`` may not act as ``role`` over
    ``value`` at ``seq``. The registry's grants by id, then the
    delegations by id: the first refusal met is the answer."""
    held = [(g, None) for _, g in sorted(grants.items())
            if g["principal"] == principal and g["role"] == role]
    held += [(d, grants.get(d["parent"]))
             for _, d in sorted(delegations.items())
             if d["principal"] == principal and d["role"] == role
             and d["seq"] < seq]
    if not held:
        return ("NOT_GRANTED", f"{principal!r} holds no {role} grant")
    first = None
    for g, parent in held:
        lapse = (_role_delegation_lapse(g, parent, seq)
                 if "delegation_id" in g else _role_lapse(g, seq))
        if lapse is None:
            if _role_covers(g["scope"], value):
                return None
            name = g.get("delegation_id") or g["grant_id"]
            lapse = ("OUT_OF_SCOPE", f"{role} {name!r} ranges over "
                                     f"{g['scope']}, not {value!r}")
        first = first or lapse
    return first


def _role_any_refusal(grants, delegations, principal, roles, value, seq):
    """None when ``principal`` holds any of ``roles``; else the first
    role's refusal."""
    first = None
    for role in roles:
        r = _role_refusal(grants, delegations, principal, role, value, seq)
        if r is None:
            return None
        first = first or r
    return first


def _role_delegation_refusal(grants: dict, delegations: dict, actor, p,
                             seq: int) -> str | None:
    """Why a ``role.delegate`` record is refused, restated."""
    if not isinstance(p, dict) or set(p) != _ROLE_DELEGATION_FIELDS:
        return "a role.delegate record of the wrong shape"
    did = p["delegation_id"]
    if not _role_name(did):
        return "a delegation names no id of 1 to 256 characters"
    if did in delegations:
        return f"delegation {did!r} is made a second time"
    parent = grants.get(p["parent"]) if isinstance(p["parent"], str) \
        else None
    if parent is None:
        return (f"delegation {did!r} names {p['parent']!r}, no grant of the "
                "registry: a delegation does not delegate")
    if actor != parent["principal"]:
        return (f"{actor!r} delegates {p['parent']!r}, held by "
                f"{parent['principal']!r}")
    if not parent["may_delegate"]:
        return f"grant {p['parent']!r} may not be delegated"
    lapse = _role_lapse(parent, seq)
    if lapse is not None:
        return f"grant {p['parent']!r} does not hold here: {lapse[1]}"
    if p["role"] != parent["role"]:
        return f"delegation {did!r} names another role than its parent's"
    if not _role_name(p["principal"]):
        return (f"delegation {did!r} names no principal of 1 to 256 "
                "characters")
    if p["principal"] == actor:
        return f"{actor!r} delegates {parent['role']} to itself"
    scope = p["scope"]
    if (not isinstance(scope, list) or not scope
            or len(scope) > _ROLE_MAX_SCOPE
            or not all(_role_entry_ok(x) for x in scope)
            or scope != sorted(set(scope))):
        return f"delegation {did!r}: a scope is a sorted list of entries"
    pscope = parent["scope"]
    for c in scope:
        wider = ("*" not in pscope if c == "*"
                 else ("*" not in pscope and c not in pscope)
                 if c.endswith(":*") else not _role_covers(pscope, c))
        if wider:
            return (f"delegation {did!r} reaches {c!r}, outside grant "
                    f"{p['parent']!r}")
    until = p["valid_until_seq"]
    if until is not None and not _role_seq(until):
        return f"delegation {did!r}: valid_until_seq is a seq or null"
    if parent["valid_until_seq"] is not None and (
            until is None or until > parent["valid_until_seq"]):
        return f"delegation {did!r} outlasts grant {p['parent']!r}"
    return None


def _role_fold(grants: dict, delegations: dict, ev, p,
               holders=None) -> str | None:
    """Fold a role record into ``delegations``; the refusal if it is one
    these rules refuse, which is then not folded. ``holders``, when not
    None, are the principals the role registry is bound to
    (:func:`_role_keyholders`)."""
    if ev.action == "role.delegate":
        why = _role_delegation_refusal(grants, delegations, ev.actor, p,
                                       ev.seq)
        if why is None and holders is not None \
                and p["principal"] not in holders:
            why = (f"{p['principal']!r} holds no key in the key registry "
                   "the role registry is bound to")
        if why is None:
            delegations[p["delegation_id"]] = {
                "delegation_id": p["delegation_id"], "parent": p["parent"],
                "delegator": ev.actor, "principal": p["principal"],
                "role": p["role"], "scope": list(p["scope"]),
                "seq": ev.seq, "valid_until_seq": p["valid_until_seq"],
                "revoked_at_seq": None}
        return why
    if not isinstance(p, dict) or set(p) != _ROLE_REVOKE_FIELDS:
        return "a role.revoke record of the wrong shape"
    did = p["delegation_id"]
    d = delegations.get(did) if isinstance(did, str) else None
    if d is None:
        return f"a revocation names delegation {did!r}, never made"
    if ev.actor != d["delegator"]:
        return (f"{ev.actor!r} revokes delegation {did!r}, made by "
                f"{d['delegator']!r}")
    if d["revoked_at_seq"] is not None:
        return f"delegation {did!r} was already revoked"
    if not _role_name(p["reason"]):
        return "a revocation says why, in 1 to 256 characters"
    d["revoked_at_seq"] = ev.seq
    return None


#: The snapshot this reader can hold to its own replay: the version of its
#: shape, and the declared one of the reducer that made it.
_SNAPSHOT_OF = (6, 1)
#: What a snapshot keeps of a record. Its admission is each reader's to
#: decide, by the evidence it is given.
_SNAPSHOT_RECORD = (
    "record_id", "kind", "proposer", "state", "revision", "evidence",
    "depends_on", "policy_id", "created_seq", "updated_seq", "stale_reason")
#: What a request under an idempotency key asked of its record (AUD-102).
_REQUEST_ASKED = {
    "record.create": ("kind", "evidence", "depends_on", "policy_id"),
    "record.transition": ("dst", "role", "evidence", "policy_id",
                          "stale_reason"),
    "record.depend": ("depends_on",)}


def _anchor_said(dg, evidence, here) -> str | None:
    """AN ANCHOR IS HELD TO THE REPLAY (AUD-378), restated. What the snapshot
    ``dg`` says otherwise than ``here``, which is this replay's own state in
    a snapshot's form: "" where it says the same, and None where it is not
    asked, being not held here or of a version this reader does not restate.

    A load from a checkpoint takes the anchor's word for the state of all the
    records before it, and no reader had asked whether it is so."""
    if evidence is None or not _is_digest(dg):
        return None
    try:
        snap = _sci_fetch(evidence, dg)
    except _SciUnreadable:
        return None
    if not isinstance(snap, dict):
        return f"an anchor vouches for {dg[:12]}, which is no snapshot"
    by = snap.get("projection")
    made = by.get("reducer_version") if isinstance(by, dict) else None
    if snap.get("snapshot_version") != _SNAPSHOT_OF[0] \
            or type(made) is not int or made != _SNAPSHOT_OF[1]:
        return None
    mine, theirs = here(), dict(snap)
    theirs.pop("projection")
    held = theirs.get("roles")
    if "roles" not in mine or not isinstance(held, dict) \
            or held.get("registry") != mine["roles"]["registry"]:
        # Folded under other grants than this reader's, or by none.
        mine.pop("roles", None)
        theirs.pop("roles", None)
    recs = theirs.get("records")
    if isinstance(recs, dict):
        theirs["records"] = {
            rid: {k: v for k, v in r.items()
                  if k not in ("admission", "admission_basis")}
            if isinstance(r, dict) else r for rid, r in recs.items()}
    at, a, b = "", theirs, mine
    while isinstance(a, dict) and isinstance(b, dict):
        # down to the first thing that differs, for whoever reads this
        apart = [k for k in {*a, *b}
                 if k not in a or k not in b or not _same_json(a[k], b[k])]
        if not apart:
            return ""
        k = min(apart)
        at, a, b = f"{at}[{k!r}]", a.get(k, "left out"), b.get(k, "nothing")
    return (f"an anchor vouches for the snapshot {dg[:12]}, whose {at} is "
            f"{a!r:.200}; this replay has {b!r:.200}")


@dataclass
class Reconstruction:
    """The verdict, plus everything needed to argue with it."""
    #: record_id -> plain dict of reconstructed fields
    records: dict = field(default_factory=dict)
    #: Transitions the state machine would refuse if replayed today.
    unauthorized: list = field(default_factory=list)
    #: Structural problems in the log that did not stop replay.
    anomalies: list = field(default_factory=list)
    #: Scientific results the log walked into VERIFIED or PROMOTED whose
    #: admission this reader could not decide, and why. Applied -- the state
    #: is where the log put them -- and never canonical.
    unverifiable: list = field(default_factory=list)
    #: Scientific admissions decided here, and the task replays built to
    #: decide them -- one per reconstruction however many there are. A
    #: counter, so the guard counts work instead of timing it.
    admissions_decided: int = 0
    task_replays: int = 0
    #: Checkpoint anchors whose snapshot was at hand, and was held to this
    #: replay. Of the others this reader knows the place and the form alone.
    anchors_asked: int = 0
    events_replayed: int = 0
    #: Events belonging to another subsystem on the same log. Counted so a
    #: reader can tell "this reconstruction saw a mixed log and ignored the
    #: parts that are not authority records" from "this log had 3 events".
    foreign_events: int = 0
    head_seq: int = -1
    head_hash: str = ""

    def canonical_ids(self) -> tuple:
        """Records carrying canonical authority, foundations included.

        Restated here in this reader's own terms, and it is worth saying
        what the rule is rather than only that it is duplicated: a record is
        canonical when its own state says so AND everything it rests on is
        canonical too. Transitive, because excluding only the immediate
        children leaves the grandchild standing on the same withdrawn input.

        A cycle resolves to not canonical. The fail-closed answer to "is
        this authority sound" when the graph cannot say is no.

        Asked downwards, from each record to what it rests on, and answered
        on the way back; the way back is a list and no call stack, which a
        chain of a thousand records was deeper than (AUD-281).
        """
        verdict: dict = {}

        def stands(rid) -> bool:
            rec = self.records.get(rid)
            return (rec is not None and rec["state"] == _AUTH_PROMOTED
                    and (rec["kind"] != _SCI_KIND
                         or rec["admission"] == _SCI_ADMITTED))

        for top in self.records:
            todo = [top]
            asked: set = set()
            while todo:
                rid = todo[-1]
                if rid not in verdict and rid not in asked:
                    asked.add(rid)
                    if not stands(rid):
                        verdict[rid] = False
                    else:                     # first what it rests on
                        todo += [dep for dep in
                                 self.records[rid].get("depends_on") or ()
                                 if dep not in verdict and dep not in asked]
                        continue
                if rid not in verdict:
                    # what has no answer yet is waiting for this one
                    verdict[rid] = all(
                        verdict.get(dep, False) for dep in
                        self.records[rid].get("depends_on") or ())
                todo.pop()
        return tuple(sorted(rid for rid in self.records if verdict[rid]))

    def states(self) -> dict:
        return {rid: r["state"] for rid, r in self.records.items()}


#: Actions this function interprets. Everything else this package writes is
#: another subsystem's and is counted rather than treated as damage.
_AUTHORITY_ACTIONS = frozenset({"record.create", "record.transition",
                                "record.depend"})


#: THE SECURITY PROFILE, RESTATED from :mod:`agent_substrate.events` as data
#: and not imported: the read primitive refuses an AUTHENTICATED_REQUIRED
#: history to a reader with no authenticator, and this reader refuses it in its
#: own code as well, so a primitive that stopped refusing is disagreed with.
_PROFILE_ACTION = "history.security_profile"
_PROFILE_REQUIRED = "AUTHENTICATED_REQUIRED"
_PROFILE_GOVERNED = "GOVERNED"
_GOVERNED_REQUIREMENT = "harness/history-security/v1"
_PROFILES = frozenset({"UNAUTHENTICATED_LEGACY", _PROFILE_REQUIRED,
                       _PROFILE_GOVERNED})
#: The profiles under which every actor authenticates.
_AUTHENTICATED = frozenset({_PROFILE_REQUIRED, _PROFILE_GOVERNED})


def _profile_declared(events) -> str | None:
    """The profile genesis declares, as this reader reads it: a string, or
    nothing. It is read before any record is folded, where nothing sets a
    record aside, and it is tested for membership: a profile that was a
    list raised there (AUD-047)."""
    if (events and events[0].action == _PROFILE_ACTION
            and isinstance(events[0].payload, dict)):
        profile = events[0].payload.get("profile")
        if isinstance(profile, str):
            return profile
    return None


def _governed_problem(events, key_registry, roles) -> str | None:
    """A GOVERNED history (AUD-020), RESTATED: it is read only with the key
    registry and the role registry its declaration names, each compared by
    the digest of its canonical document, computed here and not asked of
    the read primitive, so a primitive that stopped refusing is disagreed
    with."""
    if _profile_declared(events) != _PROFILE_GOVERNED:
        return None
    decl = events[0].payload
    if decl.get("requirement") != _GOVERNED_REQUIREMENT:
        return (f"the history is {_PROFILE_GOVERNED} under a requirement "
                f"this reader does not read ({decl.get('requirement')!r}): "
                "none of its events is folded")
    for name, held in (("key", key_registry), ("role", roles)):
        document = getattr(held, "to_document", None)
        got = _sci_json_digest(document()) if callable(document) else None
        want = decl.get(f"{name}_registry")
        if got is None or got != want:
            return (f"the history is {_PROFILE_GOVERNED} and declares its "
                    f"{name} registry {str(want)[:12]}; this reader was "
                    f"given {'none' if got is None else got[:12]}: none of "
                    "its events is folded")
    return None


#: D-2026-148, RESTATED. A history may declare, once, that every later
#: promotion names a policy published on it by an authority the declaration
#: names, not withdrawn and not expired at the promotion. Folded here from
#: the policy records themselves and judged by this module's own rule, not
#: by asking the store: a second reader that asked the store would agree
#: with a broken store. The action is dispatched on by its literal below,
#: as every other action here is: tools/identity_inventory.py measures
#: coverage from comparisons against literals, and a named constant would
#: read there as mentioned, not dispatched.


def _bound_promotion_refusal(binding: dict, policies: dict, policy_ids,
                             seq: int, wall_time) -> str | None:
    named = [x for x in policy_ids if x is not None]
    if not named:
        return "a bound promotion names no policy"
    for pid in dict.fromkeys(named):
        entry = policies.get(pid)
        before = [] if entry is None else entry["versions"]
        if entry is None or not before:
            return f"policy {pid!r} was not published on this history by {seq}"
        if entry["by"] not in binding["publishers"]:
            return (f"policy {pid!r} was published by {entry['by']!r}, not a "
                    "policy authority the history names")
        if entry["withdrawn"] is not None and entry["withdrawn"] <= seq:
            return f"policy {pid!r} was withdrawn at seq {entry['withdrawn']}"
        limit = before[-1][2]
        if limit is not None and wall_time > limit:
            return f"policy {pid!r} expired at {limit}"
    return None


def _attested(events, authenticator, findings: list) -> tuple:
    """``(events, refused seqs)`` for a reader given ``authenticator``: the
    authenticator's verdict on who wrote each event, and this module's
    refusal of what it refuses, noted in ``findings``. With none, the events
    as read, for a log that authenticates in its read primitive.

    :func:`reconstruct` authenticated the events it folded and nothing it
    consulted: its task replay, which decides whether a governed
    verification stands behind an admission, and the research proof's
    subsystem replay read the same history unauthenticated. A verdict the
    reader itself named unauthenticated decided an admission (restated for
    the task and subsystem readers)."""
    if authenticator is None:
        return events, set()
    scope = getattr(authenticator, "require", None)
    declared = _profile_declared(events)
    if declared in _AUTHENTICATED and scope is not None:
        findings.append(
            f"the history is {declared}, where every actor authenticates, "
            f"and the authenticator given asks only "
            f"{sorted(str(p) for p in scope)}: none of its events is folded")
        return [], set()
    auth = authenticator(events)
    findings.extend(f"unauthenticated: {line}" for line in auth.lines())
    return events, set(auth.refused)


#: How many records of one history a reader sets aside as unreadable before
#: it stops folding. Each one costs a fold of the whole history, so without
#: a bound a history made of nothing else would cost its length squared.
_UNREADABLE_LIMIT = 64


def _never_raising(fold, log, **kw):
    """Fold ``log`` with ``fold`` so that a record's CONTENT cannot raise
    out of it (AUD-047).

    Each reader here says it never raises on content: a hostile history
    produces findings, not an exception that hides the rest of the log. The
    readers are long dispatches over payloads nobody typed, and a value of a
    type a branch did not expect raised at dozens of places: an id that is
    a list cannot be a key, a number cannot be iterated. So the claim is
    made structural. A record whose reading raises is set aside, with a
    note naming it and the error, and the history is folded again from its
    start without it. What the reader then reports is the fold of the
    records it could read, and never a half-applied one.

    A history holding more than ``_UNREADABLE_LIMIT`` such records is
    folded up to the first one past the limit, and says so.

    Verification is not content. ``report.raise_if_bad()`` raises before
    any record is folded, and what a reader does before its first record,
    or after its last, raises as it did.
    """
    unreadable: dict = {}
    while True:
        at: list = [None]
        try:
            return fold(log, _unreadable=unreadable, _at=at, **kw)
        except Exception as exc:                         # noqa: BLE001
            ev = at[0]
            if ev is None or ev.seq in unreadable:
                raise
            last = len(unreadable) >= _UNREADABLE_LIMIT
            unreadable[ev.seq] = (
                f"seq {ev.seq}: {ev.action!r} could not be read "
                f"({type(exc).__name__}); not applied"
                + (f". More than {_UNREADABLE_LIMIT} records of this "
                   "history could not be read, and nothing after this one "
                   "is folded" if last else ""), last)


def reconstruct(log: EventLog, *, reauthorize: bool = True,
                evidence=None, authenticator=None,
                roles=None, _unreadable: dict | None = None,
                _at: list | None = None) -> Reconstruction:
    """Rebuild authority state from a verified log.

    Verification comes first and is fatal: reconstructing from a chain that
    does not verify would produce a confident answer from untrusted bytes.

    ``evidence`` is anything with ``get(digest) -> bytes``. Without it, a
    scientific result's admission cannot be decided and reads UNVERIFIABLE;
    with it, the admission is decided here -- see SCIENTIFIC ADMISSION,
    RESTATED, above.

    Never raises on content: see ``_never_raising``.
    """
    if _unreadable is None or _at is None:
        return _never_raising(reconstruct, log, reauthorize=reauthorize,
                              evidence=evidence, authenticator=authenticator,
                              roles=roles)
    report, events = log.read_verified()
    report.raise_if_bad()

    out = Reconstruction(head_seq=report.head_seq, head_hash=report.head_hash)
    # Deliberately dict-of-dicts rather than the store's dataclasses.
    recs: dict = out.records
    # This module's own task replay, for origin -- built once, and only if a
    # scientific admission is actually asked.
    held: list = []

    # WHO WROTE EACH EVENT, when an authenticator is given: an event whose
    # actor is not attested is refused and not folded, like a transition
    # the machine refuses. The verdict is the authenticator's -- one
    # signature check, not restated -- and the refusal is this reader's.
    unattested: set = set()
    scope = getattr(authenticator, "require", None)
    declared = _profile_declared(events)
    if scope is not None and declared in _AUTHENTICATED:
        # An authenticator asking only some actors passes the others
        # unasked, and in a REQUIRED history every actor authenticates
        # (AUD-012): refused here too, not left to the primitive.
        out.unauthorized.append(
            f"the history is {declared}, where every actor "
            "authenticates, and the authenticator given asks only "
            f"{sorted(str(p) for p in scope)}: none of its events is folded")
        events = []
    elif authenticator is not None:
        auth = authenticator(events)
        out.unauthorized.extend(f"unauthenticated: {line}"
                                for line in auth.lines())
        unattested = auth.refused
    elif declared in _AUTHENTICATED:
        out.unauthorized.append(
            f"the history is {declared} and no authenticator was "
            "given: none of its events is folded")
        events = []
    # A GOVERNED history is read with the registries it declares, the key
    # registry this reader authenticates with and the role registry it is
    # given (AUD-020), restated.
    why = _governed_problem(events, getattr(authenticator, "registry", None),
                            roles)
    if why is not None:
        out.unauthorized.append(why)
        events = []

    # WHO HOLDS WHICH ROLE, when a role registry is given (AUD-011): read
    # from its document, and the delegations from the history, restated.
    role_grants: dict = {}
    delegations: dict = {}
    holders = None
    if roles is not None:
        role_grants, problem = _roles_read(roles)
        holders = _role_keyholders(roles, authenticator or getattr(
            log, "authenticator", None))
        if problem is not None:
            out.unauthorized.append(
                f"{problem}: none of the history's events is folded")
            events = []

    # Authenticated as this reader is: a verification task stands behind an
    # admission only on records whose writers are attested, where an
    # authenticator is given (restated).
    def task_view() -> dict:
        if not held:
            held.append(reconstruct_tasks(log, roles=roles,
                                          authenticator=authenticator).tasks)
            out.task_replays += 1
        return held[0]

    binding: dict | None = None
    policies: dict = {}
    #: instance -> who the directory has it for, up to here (AUD-277)
    known: dict = {}
    #: idempotency key -> the record it completed a request for (AUD-273),
    #: and what the request asked of it
    spent: dict = {}
    asked: dict = {}
    #: the latest wall time folded: a policy's expiry is judged against it,
    #: not against a record's own wall time (D-2026-168), restated
    latest_wall: float | None = None

    for ev in events:
        _at[0] = ev
        out.events_replayed += 1
        if ev.seq in _unreadable:
            why, last = _unreadable[ev.seq]
            out.anomalies.append(why)
            if last:
                break
            continue
        if ev.seq in unattested:
            continue
        reached = latest_wall
        latest_wall = judged_at(latest_wall, ev.wall_time)
        p = ev.payload
        action = ev.action
        rid = p.get("record_id")

        if action in ("agent.register", "agent.retire"):
            _told_apart(ev, p, known)

        if action == "checkpoint.state":
            # Its place and its form are :func:`_sub_checkpoint`'s to ask.
            def here() -> dict:
                """The state directly before the anchor, as this replay has
                it, in a snapshot's form."""
                state = {
                    "snapshot_version": _SNAPSHOT_OF[0],
                    "loaded_through": ev.seq - 1,
                    "records": {r: {k: cur[k] for k in _SNAPSHOT_RECORD}
                                for r, cur in recs.items()},
                    "applied_keys": spent, "applied_requests": asked,
                    "policy_binding": None if binding is None else {
                        "seq": binding["seq"],
                        "publishers": sorted(binding["publishers"])},
                    "policies": {pid: {"publisher": was["by"],
                                       "published": was["versions"],
                                       "withdrawn_seq": was["withdrawn"]}
                                 for pid, was in policies.items()},
                    "latest_wall": reached,
                    "parties": {who: [was["agent"], was["roles"],
                                      was["since"], was["left"]]
                                for who, was in known.items()}}
                if roles is not None:
                    doc = roles.to_document() if hasattr(
                        roles, "to_document") else roles
                    state["roles"] = {
                        "registry": _sci_json_digest(doc),
                        "delegations": [d for _, d in
                                        sorted(delegations.items())]}
                return state
            said = _anchor_said(p.get("state_digest"), evidence, here)
            out.anchors_asked += said is not None
            if said:
                out.anomalies.append(f"seq {ev.seq}: {said}")
            out.foreign_events += 1
            continue

        if roles is not None and action in ("role.delegate", "role.revoke"):
            why = _role_fold(role_grants, delegations, ev, p, holders)
            if why is not None:
                out.unauthorized.append(f"seq {ev.seq}: {why}; not applied")
            out.foreign_events += 1
            continue

        if action == "history.security_profile":
            if ev.seq != 0 or p.get("profile") not in _PROFILES:
                out.unauthorized.append(
                    f"seq {ev.seq}: a security profile is declared once, by "
                    "a history's first event, and must be a known one")
            continue

        if action == "authority.policy_binding":
            named = p.get("publishers")
            if binding is not None:
                out.unauthorized.append(
                    f"seq {ev.seq}: a second policy binding; the first, at "
                    f"seq {binding['seq']}, stands")
            elif (not isinstance(named, list) or not named
                  or not all(isinstance(x, str) and x for x in named)):
                out.unauthorized.append(
                    f"seq {ev.seq}: a policy binding that names no policy "
                    "authority; not applied")
            else:
                # Restated (AUD-272): a POLICY_OWNER of every policy says it.
                r = None if roles is None else _role_refusal(
                    role_grants, delegations, ev.actor, "POLICY_OWNER",
                    "policy:*", ev.seq)
                if r is not None:
                    out.unauthorized.append(
                        f"seq {ev.seq}: {ev.actor!r} names whose policies "
                        f"promote on this history: {r[0]}: {r[1]}; not "
                        "applied")
                    continue
                binding = {"seq": ev.seq, "publishers": set(named)}
            continue

        if action in ("policy.publish", "policy.withdraw"):
            doc = p.get("document") if action == "policy.publish" else None
            if roles is not None and isinstance(doc, dict):
                # a version published by no POLICY_OWNER of it is not a
                # policy a promotion may stand on (AUD-011)
                r = _role_refusal(role_grants, delegations, ev.actor,
                                  "POLICY_OWNER",
                                  f"policy:{doc.get('policy_id')}", ev.seq)
                if r is not None:
                    out.unauthorized.append(
                        f"seq {ev.seq}: {ev.actor!r} publishes "
                        f"{doc.get('policy_id')!r}: {r[0]}: {r[1]}; not "
                        "applied")
                    out.foreign_events += 1
                    continue
            if (isinstance(doc, dict)
                    and isinstance(doc.get("policy_id"), str)
                    and not isinstance(doc.get("version"), int)):
                # The store counts a version that is an integer and no
                # other, and the policy store refuses one; this reader took
                # any, so a bound promotion stood here on a policy the
                # store says was never published (restated).
                out.anomalies.append(
                    f"seq {ev.seq}: a version {doc.get('version')!r} of "
                    f"{doc['policy_id']!r} that is not an integer; not "
                    "counted as published")
            elif isinstance(doc, dict) and isinstance(doc.get("policy_id"),
                                                      str):
                limit = doc.get("not_after")
                entry = policies.setdefault(
                    doc["policy_id"], {"by": ev.actor, "versions": [],
                                       "withdrawn": None})
                # who published the version in force, the latest (AUD-015)
                entry["by"] = ev.actor
                entry["versions"].append(
                    (ev.seq, doc.get("version"),
                     limit if isinstance(limit, (int, float))
                     and not isinstance(limit, bool) else None))
            elif action == "policy.withdraw":
                entry = policies.get(p.get("policy_id"))
                if entry is not None and entry["withdrawn"] is None:
                    entry["withdrawn"] = ev.seq
            out.foreign_events += 1
            continue

        key = p.get("idempotency_key")
        if (action in _AUTHORITY_ACTIONS and key is not None
                and not isinstance(key, str)):
            # Restated, AUD-185: the store refuses a key that is not a
            # string; its snapshot could not sort one among the others.
            out.anomalies.append(
                f"seq {ev.seq}: {rid!r} carries the idempotency key "
                f"{key!r}, which is not a string; not applied")
            continue
        if action in _AUTHORITY_ACTIONS and key in spent:
            # Restated, AUD-273: a key completes one request.
            out.anomalies.append(
                f"seq {ev.seq}: a {action} record is written under the "
                f"idempotency key {key!r}, which had completed a request for "
                f"{spent[key]!r}; not applied")
            continue

        if action == "record.create":
            if rid in recs:
                out.anomalies.append(
                    f"seq {ev.seq}: duplicate create for {rid!r}")
                continue
            refused = _create_refusal(p, ev.actor, recs)
            if refused is not None:
                # Not folded, like a job enqueued past its start: a create
                # the store refuses is not a record.
                out.anomalies.append(f"seq {ev.seq}: {rid!r} {refused}")
                continue
            why = _no_part(known, ev.actor, "PROPOSER")
            if why is not None:
                out.unauthorized.append(
                    f"seq {ev.seq}: {rid!r} is proposed by {ev.actor!r}, "
                    f"{why}; not applied")
                continue
            if roles is not None:
                r = _role_refusal(role_grants, delegations, ev.actor,
                                  "PROPOSER", f"kind:{p.get('kind')}",
                                  ev.seq)
                if r is not None:
                    out.unauthorized.append(
                        f"seq {ev.seq}: {rid!r} proposed by {ev.actor!r}: "
                        f"{r[0]}: {r[1]}; not applied")
                    continue
            recs[rid] = {
                "record_id": rid,
                "kind": p.get("kind"),
                "proposer": p.get("proposer"),
                "state": _AUTH_INITIAL,
                "revision": 1,
                "evidence": dict(p.get("evidence", {})),
                "depends_on": list(p.get("depends_on", [])),
                "policy_id": p.get("policy_id"),
                "created_seq": ev.seq,
                "updated_seq": ev.seq,
                "stale_reason": None,
                "admission": None,
                # who gave the verdict the record stands on
                "verified_by": "",
                "history": [(ev.seq, _AUTH_INITIAL)],
            }

        elif action == "record.transition":
            cur = recs.get(rid)
            if cur is None:
                out.anomalies.append(
                    f"seq {ev.seq}: transition for unknown record {rid!r}")
                continue
            pid, why = p.get("policy_id"), p.get("stale_reason")
            if (pid is not None and (not isinstance(pid, str) or not pid)) \
                    or (why is not None and not isinstance(why, str)):
                # Restated, AUD-185: a move names a policy by an id and
                # gives a stale reason as a string; the store refuses any
                # other.
                out.anomalies.append(
                    f"seq {ev.seq}: {rid} is moved naming the policy "
                    f"{pid!r} with the stale reason {why!r}; not applied")
                continue
            src_claimed = p.get("src")
            if cur["state"] != src_claimed:
                out.anomalies.append(
                    f"seq {ev.seq}: {rid} claims src {src_claimed} but replay "
                    f"has it in {cur['state']}")
                if reauthorize:
                    # The store refuses it: a transition whose starting state
                    # the replay does not agree with, or that names none
                    # (AUD-307), was not written through the gate. This
                    # reader judged it from the state it had
                    # and applied it, so a history the store refuses read
                    # here as canonical (restated).
                    out.unauthorized.append(
                        f"seq {ev.seq}: {rid} {cur['state']} -> "
                        f"{p.get('dst')} would be refused today: it moves "
                        f"the record from {src_claimed}, where the replay "
                        "does not have it; not applied")
                    continue
            if reauthorize:
                # Judged against THIS module's restatement of the rules, not
                # by calling authority.check. A second reader that asks the
                # gate whether the gate would have allowed something agrees
                # with a broken gate perfectly.
                refusal = _auth_refusal(
                    record_id=rid,
                    src=cur["state"],
                    dst=p.get("dst"),
                    actor=ev.actor,
                    role=p.get("role"),
                    evidence={**cur["evidence"], **p.get("evidence", {})},
                    proposer=cur["proposer"],
                    policy_id=p.get("policy_id") or cur["policy_id"],
                    prior=cur["evidence"])
                if refusal is not None:
                    out.unauthorized.append(
                        f"seq {ev.seq}: {rid} {cur['state']} -> "
                        f"{p.get('dst')} "
                        f"would be refused today: {refusal}")
                    # Do NOT apply. An unauthorized transition must not become
                    # canonical merely because it is present in the log.
                    continue
                # Who the two are, and not only what they are called,
                # restated (AUD-341).
                two = _AUTH_EDGES[(cur["state"], p["dst"])].distinct_actor
                why = _judges_itself(
                    known, ev.actor, (cur["proposer"],) if two else (),
                    p.get("role") == "VERIFIER")
                if why is not None:
                    out.unauthorized.append(
                        f"seq {ev.seq}: {rid} {cur['state']} -> "
                        f"{p.get('dst')} by {ev.actor!r}, {why}; not applied")
                    continue
            if reauthorize and roles is not None:
                # The edge permits the role; the registry says whether this
                # actor holds it, here (AUD-011).
                behind = _ROLE_BEHIND.get(p.get("role"))
                r = (("NOT_GRANTED", f"no registry role stands behind "
                                     f"{p.get('role')!r}")
                     if behind is None else
                     _role_any_refusal(role_grants, delegations, ev.actor,
                                       behind, f"kind:{cur['kind']}",
                                       ev.seq))
                if r is not None:
                    out.unauthorized.append(
                        f"seq {ev.seq}: {rid} {cur['state']} -> "
                        f"{p.get('dst')} by {ev.actor!r} as "
                        f"{p.get('role')}: {r[0]}: {r[1]}; not applied")
                    continue
            if (reauthorize and binding is not None
                    and p.get("dst") == _AUTH_PROMOTED):
                refusal = _bound_promotion_refusal(
                    binding, policies,
                    (p.get("policy_id") or cur["policy_id"],
                     {**cur["evidence"],
                      **p.get("evidence", {})}.get("policy_id")),
                    ev.seq, latest_wall)
                if refusal is not None:
                    out.unauthorized.append(
                        f"seq {ev.seq}: {rid} {cur['state']} -> PROMOTED "
                        f"would be refused today: {refusal}")
                    continue
            if (reauthorize and isinstance(cur["kind"], str)
                    and cur["kind"].startswith(_LEARNED_PREFIX)
                    and p.get("dst") in _SCI_ADMITTING):
                # restated here, not imported from learned_rules: a second
                # reader that asked the gate would agree with a broken gate
                out.unauthorized.append(
                    f"seq {ev.seq}: {rid} {cur['state']} -> {p.get('dst')} "
                    "would be refused today: a learned record has no "
                    "admission policy")
                continue
            admission = None
            if (reauthorize and cur["kind"] == _SCI_KIND
                    and p.get("dst") in _SCI_ADMITTING):
                out.admissions_decided += 1
                admission, why = _sci_admission(
                    record_id=rid,
                    evidence={**cur["evidence"], **p.get("evidence", {})},
                    policy=p.get("admission_policy"),
                    proposer=cur["proposer"], actor=ev.actor,
                    at_seq=ev.seq, store=evidence, tasks=task_view,
                    known=known,
                    verified_by=None if p.get("dst") == "VERIFIED"
                    else cur["verified_by"])
                if admission is None:
                    out.unauthorized.append(
                        f"seq {ev.seq}: {rid} {cur['state']} -> "
                        f"{p.get('dst')} would be refused today: {why}")
                    continue
                if admission == _SCI_UNVERIFIABLE:
                    out.unverifiable.append(
                        f"seq {ev.seq}: {rid} -> {p.get('dst')}: {why}")
            if p.get("dst") not in _AUTH_STATES:
                # Reachable only with reauthorize=False, which is a DIAGNOSTIC
                # mode and not a permissive one: a state this reader cannot
                # name is not a state it may carry forward as though it had
                # understood it.
                out.anomalies.append(
                    f"seq {ev.seq}: {rid} moves to {p.get('dst')!r}, which is "
                    "not an authority state this reader knows; not applied")
                continue
            if p["dst"] == "VERIFIED":
                cur["verified_by"] = ev.actor
            cur["state"] = p["dst"]
            cur["revision"] += 1
            cur["evidence"].update(p.get("evidence", {}))
            cur["updated_seq"] = ev.seq
            cur["admission"] = admission
            # A move's policy and stale reason are what its payload says,
            # where the payload says anything: the store's rule (AUD-101).
            # This kept the record's own unless the payload named one, so a
            # record picked up again after STALE read here as stale for a
            # reason the store had cleared, and, past the gate, a move that
            # stated no policy left this reader the record's -- and with it
            # a promotion the store refuses for naming none (I5), PROMOTED
            # and canonical here with nothing reported.
            if "stale_reason" in p:
                cur["stale_reason"] = p["stale_reason"]
            if "policy_id" in p:
                cur["policy_id"] = p["policy_id"]
            cur["history"].append((ev.seq, p["dst"]))

        elif action == "record.depend":
            cur = recs.get(rid)
            if cur is None:
                out.anomalies.append(
                    f"seq {ev.seq}: dependency for unknown record {rid!r}")
                continue
            # The store refuses a dependency on a record nobody created: it
            # is one nothing will ever resolve (D-2026-140, restated).
            if "depends_on" not in p:
                # And one that names no dependency at all: the store refuses
                # it, and this reader applied it as an empty one (AUD-007).
                out.anomalies.append(
                    f"seq {ev.seq}: a dependency record for {rid!r} names no "
                    "depends_on; not applied")
                continue
            deps = p["depends_on"]
            if isinstance(deps, list) and rid in deps:
                # Restated, AUD-184: add_dependency refuses it.
                out.anomalies.append(
                    f"seq {ev.seq}: {rid!r} is made to depend on itself; "
                    "not applied")
                continue
            unrecorded = ([d for d in deps if d not in recs]
                          if isinstance(deps, list) else [deps])
            if unrecorded:
                out.anomalies.append(
                    f"seq {ev.seq}: {rid!r} is made to depend on "
                    f"{unrecorded[0]!r}, which nothing has recorded; not "
                    "applied")
                continue
            why = _no_part(known, ev.actor, None) or (
                None if roles is None else _may_not_depend(
                    cur, ev, role_grants, delegations))
            if why is not None:
                out.unauthorized.append(
                    f"seq {ev.seq}: {ev.actor!r} makes {rid!r} rest on "
                    f"another record: {why}; not applied")
                continue
            for dep in deps:
                if dep not in cur["depends_on"]:
                    cur["depends_on"].append(dep)
            cur["revision"] += 1
            cur["updated_seq"] = ev.seq

        elif actions.classify(action, mine=_AUTHORITY_ACTIONS) \
                == actions.FOREIGN:
            # Another subsystem's event. Counted, not applied, and NOT an
            # anomaly: the authority records this function rebuilds are not
            # affected by it. What IS an anomaly is the case below.
            out.foreign_events += 1
        else:
            out.anomalies.append(
                f"seq {ev.seq}: unknown action {action!r}; not applied. "
                "Nothing in this package writes it, so this reconstruction "
                "is missing whatever it recorded.")
        if action in _AUTHORITY_ACTIONS and key:
            spent[key] = rid                     # by a record it applied
            asked[key] = {"action": action, "actor": ev.actor,
                          "record_id": rid,
                          **{f: p.get(f) for f in _REQUEST_ASKED[action]}}
    return out


@dataclass(frozen=True)
class Divergence:
    """A disagreement between the live projection and the reconstruction."""
    record_id: str
    field_name: str
    live: object
    reconstructed: object

    def __str__(self) -> str:
        return (f"{self.record_id}.{self.field_name}: live={self.live!r} "
                f"reconstructed={self.reconstructed!r}")


@dataclass
class TaskReconstruction:
    """The task lifecycle as a second reader sees it."""
    #: task_id -> plain dict of reconstructed fields
    tasks: dict = field(default_factory=dict)
    #: (owner, tool_id, key) -> plain dict of binding fields.
    #:
    #: Keyed by the TUPLE, deliberately, rather than by the digest
    #: IdempotencyLedger uses for the same scope. Sharing that digest would
    #: make the two readers agree by construction about the one thing worth
    #: checking independently -- whether two submissions occupy the same
    #: namespace. A collision or a mis-derived scope on either side shows up
    #: here as a disagreement instead of being reproduced faithfully.
    bindings: dict = field(default_factory=dict)
    #: Transitions the machine would refuse if replayed today.
    unauthorized: list = field(default_factory=list)
    #: Structural problems that did not stop replay.
    anomalies: list = field(default_factory=list)
    events_replayed: int = 0
    foreign_events: int = 0
    head_seq: int = -1
    head_hash: str = ""

    def states(self) -> dict:
        return {tid: t["state"] for tid, t in sorted(self.tasks.items())}

    def verified_ids(self) -> tuple:
        return tuple(sorted(tid for tid, t in self.tasks.items()
                            if t["state"] == _TASK_VERIFIED))


def reconstruct_tasks(log: EventLog, *, reauthorize: bool = True,
                      roles=None, authenticator=None,
                      _unreadable: dict | None = None,
                      _at: list | None = None) -> TaskReconstruction:
    """Replay the task lifecycle from the log alone. Never raises on content.

    A SECOND implementation, in plain dictionaries, sharing no reducer with
    ``governed_tasks.projection``. See the module docstring for why that
    duplication is the point rather than an oversight.

    With ``roles`` (a role registry, read through its document), a task's
    submitter, executor and verifier each hold their role over
    ``tool:<tool id>`` where their record stands (AUD-011), restated here.
    """
    if _unreadable is None or _at is None:
        return _never_raising(reconstruct_tasks, log,
                              reauthorize=reauthorize, roles=roles,
                              authenticator=authenticator)
    report, events = log.read_verified()
    report.raise_if_bad()
    out = TaskReconstruction(head_seq=report.head_seq,
                             head_hash=report.head_hash)
    events, unsigned = _attested(events, authenticator, out.unauthorized)
    why = _governed_problem(events, getattr(
        authenticator or getattr(log, "authenticator", None), "registry",
        None), roles)
    if why is not None:
        out.unauthorized.append(why)
        events = []
    role_grants: dict = {}
    delegations: dict = {}
    holders = None
    if roles is not None:
        role_grants, problem = _roles_read(roles)
        holders = _role_keyholders(roles, authenticator or getattr(
            log, "authenticator", None))
        if problem is not None:
            out.unauthorized.append(
                f"{problem}: none of the history's events is folded")
            events = []

    def role_refusal(actor, role: str, tool_id, seq: int) -> tuple | None:
        if roles is None:
            return None
        return _role_refusal(role_grants, delegations, actor, role,
                             f"tool:{tool_id}", seq)
    tasks: dict = {}
    bindings: dict = {}
    #: instance -> who the directory has it for, up to here (AUD-331)
    known: dict = {}
    #: job id -> (the task it was last handed out for, where), for the one
    #: thing this replay reads of the queue: whom a job's close names
    handed: dict = {}
    #: job id -> the task it is for, who queued it, on what work, and the
    #: lease it is out under, None while it is not (AUD-326); and the same by
    #: the task
    let: dict = {}
    let_for: dict = {}
    owned = {"task.create", "task.transition", "task.execution",
             "task.evidence", "idempotency.bind", "task.reexecution",
             "task.separate_verification"}

    for ev in events:
        _at[0] = ev
        out.events_replayed += 1
        if ev.seq in _unreadable:
            why, last = _unreadable[ev.seq]
            out.anomalies.append(why)
            if last:
                break
            continue
        action = ev.action
        if ev.seq in unsigned:
            continue
        if roles is not None and action in ("role.delegate", "role.revoke"):
            why = _role_fold(role_grants, delegations, ev, ev.payload,
                             holders)
            if why is not None:
                out.unauthorized.append(f"seq {ev.seq}: {why}; not applied")
            out.foreign_events += 1
            continue
        if action == "scheduler.transition":
            why = _job_judge(ev, ev.payload, tasks, handed)
            if why is not None:
                out.anomalies.append(f"seq {ev.seq}: {why}")
        if action in ("scheduler.enqueue", "scheduler.transition",
                      "scheduler.lease_renew"):
            _let_out(action, ev, ev.payload, let, let_for)
        if action in ("agent.register", "agent.retire"):
            _told_apart(ev, ev.payload, known)
        if action == "file.read":
            req = ev.payload.get("request")
            of = req.get("task_id") if isinstance(req, dict) else None
            if isinstance(of, str) and of in tasks and \
                    tasks[of]["state"] == _TASK_COMPLETED:
                tasks[of]["read"].setdefault(ev.actor, {}).update(
                    _found_at(ev.payload))
        if action not in owned:
            kind = actions.classify(action, mine=owned)
            if kind == actions.UNKNOWN:
                out.anomalies.append(
                    f"seq {ev.seq}: unknown action {action!r}; no module in "
                    "this package writes it, so this reconstruction cannot "
                    "say what it meant")
            else:
                out.foreign_events += 1
            continue
        p = ev.payload

        if action == "idempotency.bind":
            _replay_binding(ev, p, bindings, out, tasks)
            continue

        tid = p.get("task_id", ev.target)
        if not isinstance(p.get("task_id"), str) or not p.get("task_id"):
            # Named as the primary names it (AUD-074): by the record's
            # task_id. Read by its target when the payload named none, such
            # a record was folded here into a task the primary refuses to
            # hear of, and the two readers held different histories.
            out.anomalies.append(
                f"seq {ev.seq}: {action} names task {p.get('task_id')!r}; "
                "a task record names its task by its task_id")
            continue

        if action == "task.create":
            if tid in tasks:
                out.anomalies.append(
                    f"seq {ev.seq}: task {tid!r} created twice; the second "
                    "record would silently replace the first one's history")
                continue
            unnamed = [k for k in ("tool_id", "inputs_digest")
                       if not isinstance(p.get(k), str) or not p.get(k)]
            if unnamed:
                # Restated (AUD-074): the primary refuses a create naming no
                # tool or no inputs, and this reader folded one.
                out.anomalies.append(
                    f"seq {ev.seq}: task {tid!r} is created with no "
                    f"{' and no '.join(unnamed)}; the work has to say what "
                    "it runs and on what")
                continue
            if p.get("submitter") != ev.actor:
                # Restated here for the reason every rule in this module is:
                # the primary refuses such a record, so a log carrying one
                # never reaches the comparison between the two readers.
                out.anomalies.append(
                    f"seq {ev.seq}: task {tid!r} names submitter "
                    f"{p.get('submitter')!r} and was appended by "
                    f"{ev.actor!r}; whoever asked for the work is whoever "
                    "wrote the request")
                continue
            waits = p.get("depends_on", [])
            if not isinstance(waits, list) or not all(map(_f_name, waits)):
                out.anomalies.append(
                    f"seq {ev.seq}: task {tid!r} depends on {waits!r:.80}; "
                    "dependencies are a list of task ids")
                continue
            why = _no_part(known, ev.actor, "PROPOSER")
            if why is not None:
                out.unauthorized.append(
                    f"seq {ev.seq}: task {tid!r} is submitted by "
                    f"{ev.actor!r}, {why}; not applied")
                continue
            r = role_refusal(ev.actor, "PROPOSER", p.get("tool_id"), ev.seq)
            if r is not None:
                out.unauthorized.append(
                    f"seq {ev.seq}: task {tid!r} submitted by {ev.actor!r}: "
                    f"{r[0]}: {r[1]}; not applied")
                continue
            tasks[tid] = {
                "task_id": tid, "tool_id": p.get("tool_id"),
                "submitter": p.get("submitter"),
                "inputs_digest": p.get("inputs_digest"),
                "state": _TASK_INITIAL, "revision": 1,
                "executed_by": None, "result_digest": None,
                "outcome": None, "lease": None,
                "depends_on": list(p.get("depends_on") or ()),
                "created_seq": ev.seq, "updated_seq": ev.seq,
                "artifacts": {}, "history": [(ev.seq, _TASK_INITIAL)],
                # (seq, digest) of every artefact this attempt's run left
                # and its runner captured, what the run left, and (seq, actor)
                # of every execution record: WHEN matters to a scientific
                # admission, which asks what had been captured and who had
                # run the task at the moment of its verdict.
                "captured": [], "left": (), "executions": [],
                # where the run left each output, by its own record, what it
                # wrote besides, and whether its tool promised the same
                # bytes again (AUD-371)
                "outputs": {}, "strays": None, "exact": False,
                # (seq, action, actor) of every check record this reader
                # accepted: a re-execution or a separate-process verification
                # made while the task stood COMPLETED.
                "checks": [],
                # checker -> which of the two that they made stand
                "stand": {},
                # reader -> each path that they read once the task had
                # completed, and what their record says they found (AUD-380)
                "read": {},
            }
            continue

        cur = tasks.get(tid)
        if cur is None:
            out.anomalies.append(
                f"seq {ev.seq}: {action} for unknown task {tid!r}; nothing "
                "records what was being asked for")
            continue

        if action == "task.evidence":
            arts = p.get("artifacts") or {}
            if reauthorize and (cur["state"] != _TASK_EXECUTING
                                or ev.actor != _CAPTURER):
                # A capture is the runner's, made while the tool's work is
                # the task's: between EXECUTING and its outcome. Folded from
                # anyone at any time before the verdict, one record by
                # another principal made a report no check produced read as
                # captured by a governed verification, and an admission
                # stood on it -- in this reader and in the primary.
                out.unauthorized.append(
                    f"seq {ev.seq}: {tid} capture recorded by {ev.actor!r} "
                    f"while {cur['state']}; what a tool produced is "
                    f"recorded by the runner ({_CAPTURER!r}) while the task "
                    "executes; not applied")
                continue
            cur["artifacts"].update(arts)
            # and it is of what the run left, by the run's own record: the
            # runner sweeps a directory, whatever lay in it (AUD-329)
            cur["captured"].extend((ev.seq, dg) for dg in _file_digests(arts)
                                   if dg in cur["left"])
            continue
        if action == "task.execution":
            # Restated, not imported: the tool runs in EXECUTING, under the
            # lease, and only the holder runs it. Folded anywhere else, a
            # record appended after the verdict renamed the executor of work
            # already judged -- and this reader agreed with the primary,
            # which had the same defect.
            if reauthorize:
                held = _lease_of(cur)
                holder = held.get("holder") if held else None
                if cur["state"] != _TASK_EXECUTING:
                    out.unauthorized.append(
                        f"seq {ev.seq}: {tid} execution record while "
                        f"{cur['state']}; a tool runs between EXECUTING and "
                        "its outcome, so this would rename the executor of "
                        "work that is not running")
                    continue
                if ev.actor != holder:
                    out.unauthorized.append(
                        f"seq {ev.seq}: {tid} execution recorded by "
                        f"{ev.actor!r}, and the lease is held by "
                        f"{holder!r}; only the holder runs the task")
                    continue
                why = _no_part(known, ev.actor, "EXECUTOR")
                if why is not None:
                    out.unauthorized.append(
                        f"seq {ev.seq}: {tid} is executed by {ev.actor!r}, "
                        f"{why}; not applied")
                    continue
                r = role_refusal(ev.actor, "EXECUTOR", cur["tool_id"],
                                 ev.seq)
                if r is not None:
                    out.unauthorized.append(
                        f"seq {ev.seq}: {tid} executed by {ev.actor!r}: "
                        f"{r[0]}: {r[1]}; not applied")
                    continue
                why = _strange_run(p, cur["tool_id"])
                if why is None and cur["outcome"] is not None:
                    why = ("is this attempt's second: its run is recorded "
                           f"already, as {cur['outcome']}")
                if why is not None:
                    out.unauthorized.append(
                        f"seq {ev.seq}: {tid} is given a run that {why}; "
                        "not applied")
                    continue
            cur["executed_by"] = ev.actor
            cur["result_digest"] = p.get("result_digest")
            cur["outcome"] = p.get("outcome")
            cur["left"] = _file_digests(p.get("output_digests"))
            cur["outputs"] = _outputs_of(p)
            cur["strays"] = p.get("undeclared_writes")
            cur["exact"] = p.get("determinism") == "BYTE_IDENTICAL"
            cur["executions"].append((ev.seq, ev.actor))
            continue
        if action in ("task.reexecution", "task.separate_verification"):
            why = _task_check_record(action, ev, p, cur)
            if why:
                out.anomalies.append(f"seq {ev.seq}: {tid} {why}")
            else:
                cur["checks"].append((ev.seq, action, ev.actor))
                stand = cur["stand"].setdefault(ev.actor, set())
                (stand.add if p.get("ok", True) else stand.discard)(action)
            continue

        # task.transition
        claimed = p.get("src")
        if cur["state"] != claimed:
            out.anomalies.append(
                f"seq {ev.seq}: {tid} claims src {claimed} but replay has it "
                f"in {cur['state']}")
            if reauthorize:
                # The task projection refuses it, and one that names no
                # starting state: a record whose src the replay does not
                # agree with was not written through the gate. Judged from
                # the state this replay had and applied, it read here as a
                # move the primary refuses (restated).
                out.unauthorized.append(
                    f"seq {ev.seq}: {tid} {cur['state']} -> {p.get('dst')} "
                    f"would be refused today: it moves the task from "
                    f"{claimed}, where the replay does not have it; not "
                    "applied")
                continue
        # The same question about the OTHER field the record gets to name.
        # Who executed the task decides who is allowed to verify it, and only
        # a task.execution record establishes it. A transition may repeat
        # that answer; it may not supply one, and it may not change it.
        claimed_by = p.get("executed_by")
        if claimed_by is not None and claimed_by != cur["executed_by"]:
            out.anomalies.append(
                f"seq {ev.seq}: {tid} names {claimed_by!r} as its executor, "
                f"but replay has {cur['executed_by']!r}; the executor comes "
                "from the execution record, so this record is naming the "
                "actor that verification has to differ from")
        lease = None
        if p.get("lease"):
            lease = _parse_lease(p["lease"])
            if lease is None:
                # The first reader folds no history that holds one; its move
                # was applied here, under a lease nobody could read (AUD-306).
                out.anomalies.append(
                    f"seq {ev.seq}: {tid} carries a lease record this build "
                    "cannot interpret; not applied")
                continue
        if reauthorize:
            # From the state THIS replay reached, never from the claim. A
            # forger who names a convenient src would otherwise have every
            # pair in the table available, which is exactly the defect the
            # production projection had.
            #
            # And judged by _task_refusal above rather than by tasks.check:
            # the executor the separation-of-duties rule measures against
            # comes from the execution record this replay saw, and the rule
            # itself is stated here so that weakening the production one does
            # not quietly weaken this reader too.
            held = _lease_of(cur) or lease
            refusal = _task_refusal(
                task_id=tid, src=cur["state"], dst=p.get("dst"),
                actor=ev.actor, role=p.get("role"), at_seq=ev.seq,
                lease=held,
                # the lease the record cites, not the one it should have
                lease_id=(lease.get("lease_id") if lease
                          else p.get("lease_id")),
                executed_by=cur["executed_by"],
                result_digest=p.get("result_digest"),
                submitter=cur["submitter"], granted=lease,
                gave=cur["result_digest"], ended=cur["outcome"])
            if refusal is not None:
                out.unauthorized.append(
                    f"seq {ev.seq}: {tid} {cur['state']} -> {p.get('dst')} "
                    f"would be refused today: {refusal}")
                # Do NOT apply. Presence in the log is not authority.
                continue
            why = _not_let(cur, lease, let_for.get(tid, ())) \
                if p.get("dst") == _TASK_LEASED else None
            if why is not None:
                out.unauthorized.append(
                    f"seq {ev.seq}: {tid} {cur['state']} -> {_TASK_LEASED} "
                    f"by {ev.actor!r}: {why}; not applied")
                continue
            behind = _TASK_ROLE_BEHIND.get(p.get("role"))
            if behind == "VERIFIER":
                why = _judges_itself(known, ev.actor, (cur["executed_by"],))
            elif behind is not None:
                why = _no_part(known, ev.actor, behind)
            if why is not None:
                out.unauthorized.append(
                    f"seq {ev.seq}: {tid} {cur['state']} -> {p.get('dst')} "
                    f"by {ev.actor!r} as {p.get('role')}, {why}; not applied")
                continue
            r = (None if behind is None
                 else role_refusal(ev.actor, behind, cur["tool_id"],
                                   ev.seq))
            if r is not None:
                out.unauthorized.append(
                    f"seq {ev.seq}: {tid} {cur['state']} -> {p.get('dst')} "
                    f"by {ev.actor!r} as {p.get('role')}: {r[0]}: {r[1]}; "
                    "not applied")
                continue

        # The lease follows the task, not the record. Only the move INTO
        # LEASED carries one; the moves that need it afterwards cite its id
        # and rely on the task still holding it. Replacing the lease on every
        # transition drops it at the next step and then refuses the
        # completion -- which is what this replay did until the differential
        # test compared it against the live projection and disagreed.
        dst = p.get("dst")
        if dst not in _TASK_STATES:
            # Reachable only with reauthorize=False. See the authority replay
            # for why this is an anomaly rather than a silent application.
            out.anomalies.append(
                f"seq {ev.seq}: {tid} moves to {dst!r}, which is not a task "
                "state this reader knows; not applied")
            continue
        why = _against_its_record(cur, ev.actor, dst)
        if why is not None:
            # Said, and applied: the gate reads none of this, so the first
            # reader has the task where the record puts it.
            out.anomalies.append(f"seq {ev.seq}: {tid} {why}")
        if dst == _TASK_EXECUTING:
            # An attempt begins with no run, no result, and nothing that one
            # before it left behind.
            cur["outcome"] = cur["result_digest"] = None
            cur["left"], cur["captured"], cur["artifacts"] = (), [], {}
            cur["outputs"], cur["strays"], cur["exact"] = {}, None, False
        if dst == _TASK_LEASED:
            cur["lease"] = lease
        elif dst == _TASK_QUEUED or dst in _TASK_TERMINAL:
            # Requeued or finished work holds nothing: a lease that outlives
            # the work it owned is a lease somebody else has to wait out.
            cur["lease"] = None
        if cur["state"] == _TASK_COMPLETED:
            # A verdict: the only ways out of COMPLETED are a verifier's.
            cur["verdict"] = (ev.seq, ev.actor, dst)
        cur["state"] = p["dst"]
        cur["revision"] += 1
        cur["updated_seq"] = ev.seq
        # Nor is cur["result_digest"] (AUD-310): it is the run's, by the
        # execution record, and the verdict's record could rename it.
        # cur["executed_by"] is NOT updated here. It was, and that single
        # line put this reader back underneath the bypass the production
        # projection had already been fixed for: the reauthorization above
        # correctly used the replayed executor, and then the payload
        # overwrote it in time for the NEXT transition to be checked against
        # the forger's choice.
        cur["history"].append((ev.seq, p["dst"]))

    out.tasks = tasks
    out.bindings = bindings
    return out


def _let_out(action: str, ev, p: dict, let: dict, let_for: dict) -> None:
    """Whose each job is and the lease it is out under, restated (AUD-326).
    What the queue would not hold is the subsystem replay's to say."""
    job = p.get("job") if action == "scheduler.enqueue" else None
    jid = (job if isinstance(job, dict) else p).get("job_id")
    if not isinstance(jid, str):
        return
    if action == "scheduler.enqueue":
        if isinstance(job, dict) and jid not in let and \
                isinstance(job.get("task_id"), str):
            let[jid] = [job["task_id"], ev.actor, job.get("work_digest"),
                        None]
            let_for.setdefault(job["task_id"], []).append(let[jid])
        return
    held = let.get(jid)
    if held is None:
        return
    if action == "scheduler.transition":
        held[3] = ([p.get("lease_id"), p.get("lease_holder"),
                    p.get("lease_expires_after_seq")]
                   if p.get("dst") == "DISPATCHED" else None)
    elif held[3] is not None and type(p.get("lease_seqs")) is int:
        held[3][2] = ev.seq + p["lease_seqs"]


def _not_let(cur: dict, lease, jobs) -> "str | None":
    """Why a task is taken under a lease that the queue has not let its work
    out under, or None, restated (AUD-326). A job is a task's when the task's
    submitter queued it, for the task's work; with none, nothing is asked."""
    of = [cur["task_id"], cur["submitter"], cur["inputs_digest"]]
    out = [job[3] for job in jobs if job[:3] == of]
    mine = [lease[k] for k in ("lease_id", "holder", "expires_after_seq")] \
        if lease else None
    if not out or (mine is not None and mine in out):
        return None
    return (f"it is taken under {mine}, and its work is let out under "
            f"{[o for o in out if o is not None] or 'no lease'}; whose it is "
            "and until when is the queue's to say")


def _job_judge(ev, p: dict, tasks: dict, handed: dict) -> "str | None":
    """Why a job's close names a judge this history does not hold, or None.

    A governed job is closed by its lease holder, and ``closed_by`` names the
    verifier on whose verdict: a copy of what the task's own record says, for
    whoever reads the queue alone. No reader compared it, so a worker could
    close its job as judged by anybody (AUD-203). It is the writer itself, or
    who gave the job's task its verdict since the job was handed out, and the
    job succeeded exactly when that verdict was VERIFIED.
    """
    jid, dst = p.get("job_id"), p.get("dst")
    if not isinstance(jid, str):
        return None                          # the subsystem replay says so
    if dst == "DISPATCHED":
        handed[jid] = (p.get("task_id"), ev.seq)
    judge = p.get("closed_by")
    if judge is None or judge == ev.actor:
        return None
    task_id, since = handed.get(jid, (None, ev.seq))
    task = tasks.get(task_id) if isinstance(task_id, str) else None
    at, by, verdict = (task or {}).get("verdict") or (-1, None, None)
    if by == judge and at > since and \
            (dst == "SUCCEEDED") == (verdict == _TASK_VERIFIED):
        return None
    return (f"job {jid!r} is closed as {dst} on the word of {judge!r}, who "
            f"gave its task {task_id!r} no such verdict")


@dataclass
class SubsystemReconstruction:
    """Authority state of the subsystems that had no second reader.

    WHY THESE ARE HERE AND NOT IN THEIR OWN MODULES

    Because a second reader that lives beside the first, imports the
    first's enums and calls the first's helpers is not a second reader --
    it is the same decision run twice, agreeing with itself. This module
    sits BELOW scheduler, policy, capability, agents, memory, netauth,
    secrets and context in the declared layering, so it cannot import any
    of them even by accident. Everything below is plain strings and plain
    dicts, and every rule is restated rather than called.

    That restatement is the point and also the cost: two implementations
    can still share a misunderstanding the log cannot reveal, which is why
    an empty diff is evidence rather than proof.
    """

    jobs: dict = field(default_factory=dict)
    policies: dict = field(default_factory=dict)
    #: policy_id -> {"by": owner, "withdrawn_seq": seq or None}
    #: (D-2026-148): who may withdraw a policy, and whether one did.
    policy_owners: dict = field(default_factory=dict)
    decisions: dict = field(default_factory=dict)
    capabilities: dict = field(default_factory=dict)
    agents: dict = field(default_factory=dict)
    memory: dict = field(default_factory=dict)
    #: Bytes of text its current entries hold (AUD-262).
    memory_live: int = 0
    #: Sources the log has invalidated (AUD-043, AUD-044): what makes a
    #: STALE move by anybody other than the author a premise rather than
    #: a withdrawal.
    memory_invalidated: set = field(default_factory=set)
    net_grants: dict = field(default_factory=dict)
    secret_grants: dict = field(default_factory=dict)
    contexts: dict = field(default_factory=dict)
    #: The one actor this log permits to mint grants, or None if none yet.
    root_issuer: "str | None" = None
    #: The latest wall time folded: a policy's expiry is judged against it
    #: (events.judged_at, D-2026-168).
    latest_wall: "float | None" = None
    #: escalation_id -> the question, its state and who decided it.
    escalations: dict = field(default_factory=dict)
    #: proposal_id -> what the ingress received: digest, agent, kind.
    #:
    #: A proposal permits nothing, so a forged receipt changes no decision;
    #: but it is the record of what an AI asked for, and an investigation
    #: reads it -- so it is read twice, under rules restated here.
    proposals: dict = field(default_factory=dict)
    #: inference request -> the proposal its answer was received as
    answers: dict = field(default_factory=dict)
    #: manifest digest -> ``{"seq", "policy_identity"}`` of the first
    #: context.build whose stated digest is its manifest's (Gate B). A model
    #: call names one of these, and one that names none is a call nobody can
    #: reconstruct.
    context_manifests: dict = field(default_factory=dict)
    #: budget_id -> spending authority as this reader rebuilt it: issuer,
    #: terms, withdrawal, and what is held against it.
    inference_budgets: dict = field(default_factory=dict)
    #: (request_id, attempt) -> one granted attempt: what it reserved, its
    #: lease, its dispatch and its settlement.
    inference_attempts: dict = field(default_factory=dict)
    #: idempotency key -> the request first granted under it
    inference_keys: dict = field(default_factory=dict)
    #: delegation id -> the delegation as this reader folded it, with its
    #: revocation's position, when it was given a role registry (AUD-117)
    role_delegations: dict = field(default_factory=dict)
    #: research id -> ``{"kind", "status", "body", "basis"}`` (Gate C):
    #: objectives, hypotheses and observations as this reader rebuilt them.
    research: dict = field(default_factory=dict)
    #: objective id -> steps recorded
    research_steps: dict = field(default_factory=dict)
    #: objective id -> what was recorded of it since its last step, as
    #: (outcome, proposal id or None): what a step may claim (AUD-354)
    research_since: dict = field(default_factory=dict)
    #: objective id -> the agents that work on it (AUD-285)
    research_workers: dict = field(default_factory=dict)
    #: (objective id, model id) -> ``{"body", "seq", "by"}``: a source's
    #: freshness policy (Assurance F), as this reader rebuilt it
    research_freshness: dict = field(default_factory=dict)
    #: (action, target) -> the latest seq it was recorded at, for a policy
    #: that lasts until an event
    last_seen: dict = field(default_factory=dict)
    #: record id -> ``{"state", "result_bundle"}``: what a research
    #: observation may be read from, as the record transitions leave it.
    sci_states: dict = field(default_factory=dict)
    #: claim_id -> what one instance asserted about one subject.
    #:
    #: Claims are the input to conflict resolution, so a claim attributable
    #: to anyone is a way to manufacture or suppress a disagreement between
    #: two parties the system is about to call independent.
    claims: dict = field(default_factory=dict)
    #: through_seq -> what a checkpoint anchor claimed about that position.
    #:
    #: A checkpoint FILE is authenticated by nothing; the claim it makes
    #: about a projection is only evidence when the log carries it too. This
    #: reader is where that claim is read back from the log by something
    #: that is not the store.
    checkpoints: dict = field(default_factory=dict)
    #: task_id -> the compensations recorded against it, in order.
    #:
    #: A compensation does not move the task -- it is a fact ABOUT one --
    #: which is why it is kept as a list beside the tasks rather than folded
    #: into them. What it carries that needs a second reader is the name of
    #: the PERSON who authorized destroying something.
    compensations: dict = field(default_factory=dict)
    #: escalation_id -> ``{"task_id", "authorized_seq", "ran_seq"}``, who
    #: authorized it, and what is undone with what: the undo each answer
    #: authorized (D-2026-156). ``ran_seq`` None is an authorization with no
    #: recorded outcome -- an undo whose effect is not known, which is a
    #: state to report rather than an anomaly.
    compensation_authorizations: dict = field(default_factory=dict)
    #: task_id -> the tool it was created to run, which is what an undo of
    #: it undoes (AUD-322).
    task_tools: dict = field(default_factory=dict)
    #: service_id -> its contract as this reader rebuilt it.
    services: dict = field(default_factory=dict)
    #: (service_id, task_id) -> permitted calls counted from the log.
    service_calls: dict = field(default_factory=dict)
    #: The audit trail, read a second time (ledger follow-up A): message id
    #: -> the dimensions it names; governed reads and secret uses that a
    #: live grant covered; egress results answering an allowed request of
    #: their own; secrets provisioned, by id -> seq.
    messages: dict = field(default_factory=dict)
    reads: int = 0
    secret_uses: int = 0
    provisioned: dict = field(default_factory=dict)
    #: secret_id -> the provider its first provisioning named (D-2026-156)
    provision_sources: dict = field(default_factory=dict)
    net_results: int = 0
    #: (actor, task, target) -> allowed requests not yet answered.
    egress_open: dict = field(default_factory=dict)
    anomalies: list = field(default_factory=list)
    events_replayed: int = 0
    head_seq: int = -1


#: Job states a job may be BORN in. Restated here rather than imported: a
#: forged enqueue naming SUCCEEDED or DISPATCHED is the attack, and a second
#: reader that asks the scheduler what counts as initial would inherit the
#: scheduler's answer along with any mistake in it.
#:
#: ONE state, not two. This read ``{"WAITING", "READY"}`` until D-2026-38,
#: while the scheduler admits ``WAITING`` alone and refuses anything else at
#: enqueue. A job born READY has skipped the check that its dependencies
#: hold, and this reader folded one without a word.
_JOB_INITIAL = {"WAITING"}

#: Every move the job machine has, restated here in this module's own terms
#: for the same reason the authority and task edges are.
#:
#: This table did not exist until D-2026-38, and its absence was not a
#: cosmetic gap. The only structural check on a job transition was that the
#: source state agreed with the replay and was not in a hand-listed terminal
#: set -- so `WAITING -> SUCCEEDED`, a move the scheduler does not have,
#: replayed clean and left the job reading SUCCEEDED. A job that was never
#: dispatched cannot have been verified, and the reader that exists to say
#: so said nothing.
_JOB_EDGES = frozenset({
    ("WAITING", "READY"),
    ("WAITING", "BLOCKED"),
    ("READY", "DISPATCHED"),
    ("READY", "BLOCKED"),
    ("READY", "WAITING"),
    ("DISPATCHED", "SUCCEEDED"),
    ("DISPATCHED", "RETRY_WAIT"),
    ("DISPATCHED", "FAILED"),
    ("DISPATCHED", "READY"),
    ("DISPATCHED", "BLOCKED"),
    ("RETRY_WAIT", "READY"),
    ("RETRY_WAIT", "FAILED"),
    ("RETRY_WAIT", "BLOCKED"),
    ("SUCCEEDED", "INVALIDATED"),
    ("WAITING", "CANCELLED"),
    ("READY", "CANCELLED"),
    ("DISPATCHED", "CANCELLED"),
    ("RETRY_WAIT", "CANCELLED"),
})

#: States nothing leaves, DERIVED from the table above rather than listed
#: beside it -- a summary maintained by hand next to the thing it summarises
#: is a second statement that can drift from the first, which is exactly how
#: the set this replaces came to call SUCCEEDED terminal while
#: ``SUCCEEDED -> INVALIDATED`` is a move the machine has.
_JOB_SEALED = ({d for _, d in _JOB_EDGES} - {s for s, _ in _JOB_EDGES})

#: Leaving DISPATCHED with a verdict on the attempt that was running. Named
#: here, in strings, for the same reason as the sets above: a second reader
#: that asked the scheduler which edges are verdicts would agree with it by
#: construction, including where the scheduler is wrong.
_JOB_OUTCOME = {"SUCCEEDED", "RETRY_WAIT", "FAILED"}

#: The out-of-band sentinel a log's first humans are admitted under. Spelled
#: out here rather than imported, like everything else in this module: if the
#: directory's sentinel and this one ever drift apart, the divergence is the
#: finding rather than something both readers agree about by construction.
_BOOTSTRAP = "out-of-band-bootstrap"

#: Where a question for a human can be. Spelled out rather than imported,
#: like every other vocabulary in this module.
_ESC_OPEN = "OPEN"
_ESC_TERMINAL = {"ANSWERED", "WITHDRAWN"}

#: What an instance may be doing when it makes a claim. Spelled out rather
#: than imported, like every other vocabulary in this module: if the
#: directory's roles and these drift apart, the divergence is the finding.
_AGENT_ROLES = {"PROPOSER", "EXECUTOR", "VERIFIER", "AUDITOR", "REVIEWER",
                "SCHEDULER"}

#: The fewest options an escalation may offer. A question with one answer is
#: a notification and should not block anything; a question with none cannot
#: be answered at all. Restated: if the directory's bound and this one drift
#: apart, the divergence is the finding.
_ESC_MIN_OPTIONS = 2


def reconstruct_subsystems(log: EventLog, *, roles=None,
                           authenticator=None, evidence=None,
                           _unreadable: dict | None = None,
                           _at: list | None = None
                           ) -> SubsystemReconstruction:
    """Replay every remaining authority subsystem, independently.

    Never raises on content: a hostile history produces findings, not an
    exception that hides the rest of the log.

    With ``roles`` (a role registry, read through its document), a policy
    version, a secret grant and an egress grant are each held to the role
    that issues them (AUD-011, AUD-017), restated here.

    With ``evidence`` (anything with ``get(digest) -> bytes``), an
    observation says what the bundle and the report that its record cites
    say, or is not applied, as the first reader has it. Without, what it
    says is taken as it is recorded, and nothing here has asked (AUD-372).
    """
    if _unreadable is None or _at is None:
        return _never_raising(reconstruct_subsystems, log, roles=roles,
                              authenticator=authenticator,
                              evidence=evidence)
    report, events = log.read_verified()
    report.raise_if_bad()
    out = SubsystemReconstruction(head_seq=report.head_seq)
    events, unsigned = _attested(events, authenticator, out.anomalies)
    why = _governed_problem(events, getattr(
        authenticator or getattr(log, "authenticator", None), "registry",
        None), roles)
    if why is not None:
        out.anomalies.append(why)
        events = []
    role_grants: dict = {}
    delegations: dict = {}
    holders = None
    if roles is not None:
        role_grants, problem = _roles_read(roles)
        holders = _role_keyholders(roles, authenticator or getattr(
            log, "authenticator", None))
        if problem is not None:
            out.anomalies.append(
                f"{problem}: none of the history's events is folded")
            events = []
    out.role_delegations = delegations
    # A scientific record's state here is the one the record replay gives
    # it (AUD-111): only a create or a transition reconstruct() takes is
    # read. Read as the log left it, a record.transition anyone appended
    # made a result VERIFIED here that the store refuses, and an
    # observation read from it passed unremarked. What reconstruct()
    # refuses, it reports; here it is not taken. The record replay runs
    # over the records this replay verified: a second read of the file
    # would fold whatever was appended since (D-2026-70).
    taken = _records_taken(
        _Prefix(report, events, report.head_seq), roles,
        authenticator or getattr(log, "authenticator", None)) if any(
        ev.action in ("record.create", "record.transition")
        for ev in events) else frozenset()

    def refused(ev, role: str, values) -> bool:
        if roles is None:
            return False
        for value in values:
            r = _role_refusal(role_grants, delegations, ev.actor, role,
                              value, ev.seq)
            if r is not None:
                _note(out, ev, f"{ev.actor!r} acts as {role} over "
                               f"{value!r}: {r[0]}: {r[1]}; not applied")
                return True
        return False
    #: instance -> who the directory has it for, up to here
    known: dict = {}
    # The record immediately before the one being folded, as (seq, hash).
    #
    # Held rather than a full seq -> hash index, deliberately: an index over
    # every record would be memory proportional to the log for the sake of
    # one check, and the one writer anchors the position it just left, under
    # the lock it left it under. An anchor for another position is refused
    # (AUD-378); it was taken, and reported as not hash-checked.
    prev = (-1, "")
    for ev in events:
        _at[0] = ev
        out.events_replayed += 1
        out.latest_wall = judged_at(out.latest_wall, ev.wall_time)
        if ev.seq in _unreadable:
            why, last = _unreadable[ev.seq]
            out.anomalies.append(why)
            if last:
                break
            # The record is in the chain whether or not it could be read:
            # the next one's claim about its predecessor is about this one.
            prev = (ev.seq, ev.hash)
            continue
        if ev.seq in unsigned:
            prev = (ev.seq, ev.hash)        # in the chain, attested or not
            continue
        p = ev.payload if isinstance(ev.payload, dict) else {}
        a = ev.action
        about = _filed_under(ev, p, out)
        if about is not None and about != ev.target:
            _note(out, ev, f"a {a} of {about!r:.80}, which it is folded "
                           f"for, is filed under {ev.target!r:.80}")
        if roles is not None and a in ("role.delegate", "role.revoke"):
            why = _role_fold(role_grants, delegations, ev, p, holders)
            if why is not None:
                _note(out, ev, f"{why}; not applied")
        elif a == "scheduler.enqueue":
            _sub_enqueue(ev, p, out)
        elif a == "scheduler.transition":
            _sub_job_transition(ev, p, out)
        elif a == "scheduler.lease_renew":
            _sub_lease_renew(ev, p, out)
        elif a == "scheduler.priority":
            _sub_priority(ev, p, out)
        elif a == "policy.publish":
            doc = p.get("document")
            if not (isinstance(doc, dict) and refused(
                    ev, "POLICY_OWNER", [f"policy:{doc.get('policy_id')}"])):
                _sub_policy_publish(ev, p, out)
        elif a == "policy.withdraw":
            _sub_policy_withdraw(ev, p, out)
        elif a == "policy.decision":
            _sub_policy_decision(ev, p, out)
        elif a == "capability.root":
            _sub_capability_root(ev, p, out)
        elif a == "capability.issue":
            _sub_capability_issue(ev, p, out)
        elif a == "capability.revoke":
            _sub_capability_revoke(ev, p, out)
        elif a in ("agent.register", "agent.retire") and _not_spoken_for(
                ev, p, out, role_grants, delegations):
            pass                             # noted there, and not taken
        elif a == "agent.register":
            _told_apart(ev, p, known)
            _sub_agent_register(ev, p, out)
        elif a == "agent.retire":
            _told_apart(ev, p, known)
            _sub_agent_retire(ev, p, out)
        elif a == "checkpoint.state":
            _sub_checkpoint(ev, p, out, prev)
        elif a == "agent.claim":
            _sub_claim(ev, p, out)
        elif a == "task.create":
            # its lifecycle is reconstruct_tasks()'s; here, what it runs
            if isinstance(p.get("tool_id"), str) and p["tool_id"]:
                out.task_tools.setdefault(p.get("task_id"), p["tool_id"])
        elif a == "task.compensation":
            _sub_compensation(ev, p, out)
        elif a == "task.compensation.authorize":
            # an undo is a run of the tool that undoes (AUD-342), restated
            why = _no_part(known, ev.actor, "EXECUTOR")
            if why is not None:
                _note(out, ev, f"the undo of {p.get('task_id')!r} is run by "
                               f"{ev.actor!r}, {why}; not applied")
            elif not refused(ev, "EXECUTOR",
                             [f"tool:{p.get('compensating_tool')}"]):
                _sub_compensation_authorize(ev, p, out)
        elif a == "agent.escalation":
            _sub_escalation(ev, p, out)
        elif a == "agent.escalation.answer":
            _sub_escalation_answer(ev, p, out)
        elif a == "memory.write":
            _sub_memory_write(ev, p, out)
        elif a == "memory.status":
            _sub_memory_status(ev, p, out)
        elif a == "memory.invalidate":
            _sub_memory_invalidate(ev, p, out)
        elif a == "network.service":
            # who may contract a host (AUD-059), restated
            rec = p.get("service")
            hosts = rec.get("hosts") if isinstance(rec, dict) else None
            if not (isinstance(rec, dict) and refused(
                    ev, "EGRESS_ISSUER",
                    [f"egress:{h}" for h in hosts or []] or ["egress:*"])):
                _sub_service(ev, p, out)
        elif a == "network.request":
            if _sub_egress_use(ev, p, out):
                _sub_service_call(ev, p, out)
                _sub_net_request_seen(ev, p, out)
        elif a == "network.result":
            _sub_network_result(ev, p, out)
        elif a == "agent.message":
            _sub_message(ev, p, out)
        elif a == "file.read":
            _sub_file_read(ev, p, out)
        elif a == "secret.access":
            _sub_secret_access(ev, p, out)
        elif a == "secret.provision":
            if not refused(ev, "SECRET_ISSUER",
                           [f"secret:{p.get('secret_id')}"]):
                _sub_secret_provision(ev, p, out)
        elif a == "network.grant":
            body = p.get("grant") if not p.get("revoke") else None
            hosts = body.get("hosts") if isinstance(body, dict) else None
            if not (isinstance(body, dict) and refused(
                    ev, "EGRESS_ISSUER",
                    [f"egress:{h}" for h in hosts or []] or ["egress:*"])):
                _sub_grant(ev, p, out, out.net_grants, "network")
        elif a == "secret.grant":
            body = p.get("grant") if not p.get("revoke") else None
            if not (isinstance(body, dict) and refused(
                    ev, "SECRET_ISSUER",
                    [f"secret:{body.get('secret_id')}"])):
                _sub_grant(ev, p, out, out.secret_grants, "secret")
        elif a == "context.build":
            _sub_context(ev, p, out)
        elif a == "proposal.receive":
            _sub_proposal(ev, p, out)
        elif a == "inference.budget":
            _sub_inference_budget(ev, p, out)
        elif a == "inference.reserve":
            # who may spend a budget (AUD-079), restated
            req = p.get("request")
            if not (isinstance(req, dict) and refused(
                    ev, "EXECUTOR", [f"budget:{req.get('budget_id')}"])):
                _sub_inference_reserve(ev, p, out)
        elif a == "inference.dispatch":
            _sub_inference_dispatch(ev, p, out)
        elif a == "inference.result":
            _sub_inference_result(ev, p, out)
        elif a == "record.create":
            if ev.seq in taken:
                out.sci_states[p.get("record_id")] = {
                    "state": "PROPOSED", **{
                        k: (p.get("evidence") or {}).get(k)
                        for k in ("result_bundle", "verification_report")}}
        elif a == "record.transition":
            cur = out.sci_states.get(p.get("record_id"))
            if cur is not None and ev.seq in taken:
                cur["state"] = p.get("dst")
                cur.update((k, v) for k, v in (
                    p.get("evidence") or {}).items() if k in cur
                    and k != "state")
        elif a.startswith("research."):
            # who may record what became of an objective (AUD-285), restated:
            # an EXECUTOR over it, or, of a status, its owner
            oid = _rs_objective(ev, p, out)
            if oid is None or (a == "research.status" and ev.actor ==
                               out.research[oid]["body"].get("owner")) or \
                    not refused(ev, "EXECUTOR", [f"objective:{oid}"]):
                _sub_research(ev, p, out, evidence)
        elif actions.owner(a) is None:
            # AUD-046: noted, as reconstruct() notes it, not skipped.
            _note(out, ev, f"unknown action {a!r}; not applied. Nothing in "
                           "this package writes it, so this reconstruction "
                           "is missing whatever it recorded")
        out.last_seen[(a, ev.target)] = ev.seq
        prev = (ev.seq, ev.hash)
    return out


def _note(out, ev, text: str) -> None:
    out.anomalies.append(f"seq {ev.seq}: {text}")


#: Where a record names what it is about, which is what its writer files it
#: under; of two places, the second is that of a withdrawal. Each reader
#: folds a record for what its payload names, and whoever asks the log what
#: became of a job, a memory or a policy asks by the name it is filed under:
#: a move filed under another was applied, and was missing from the answer
#: (AUD-390; AUD-286 was this for tasks and authority records). The readers
#: that act on a record have a table of their own (``actions.ABOUT``). Not
#: here: what names nothing itself (a use of a secret, the answer to an egress
#: request), a policy's decision, whose caller says what it is filed under, a
#: message, which names whom it is for and its task and stands under either,
#: and a receipt, a reservation and an egress request, which their own rules
#: ask.
_FILED_UNDER = {
    "agent.claim": (("task_id",),),
    "agent.escalation": (("escalation", "task_id"),),
    "agent.register": (("identity", "instance_id"),),
    "agent.retire": (("instance_id",),),
    "capability.issue": (("task_id",),),
    "capability.revoke": (("capability_id",),),
    "capability.root": (("issuer",),),
    "context.build": (("manifest", "task_id"),),
    "file.read": (("request", "task_id"), ("request", "resource")),
    "idempotency.bind": (("task_id",),),
    "inference.budget": (("budget", "budget_id"), ("budget_id",)),
    "inference.dispatch": (("request_id",),),
    "inference.result": (("request_id",),),
    "memory.invalidate": (("source",),),
    "memory.status": (("memory_id",),),
    "memory.write": (("entry", "memory_id"),),
    "network.grant": (("grant", "task_id"), ("grant_id",)),
    "network.service": (("service", "service_id"),),
    "policy.publish": (("document", "policy_id"),),
    "policy.withdraw": (("policy_id",),),
    "record.create": (("record_id",),),
    "record.depend": (("record_id",),),
    "record.transition": (("record_id",),),
    "research.freshness": (("freshness", "policy_id"),),
    "research.hypothesis": (("hypothesis", "hypothesis_id"),),
    "research.objective": (("objective", "objective_id"),),
    "research.observation": (("observation", "observation_id"),),
    "research.status": (("target_id",),),
    "research.step": (("step", "objective_id"),),
    "role.delegate": (("delegation_id",),),
    "role.revoke": (("delegation_id",),),
    "scheduler.enqueue": (("job", "job_id"),),
    "scheduler.lease_renew": (("job_id",),),
    "scheduler.priority": (("job_id",),),
    "scheduler.transition": (("job_id",),),
    "secret.grant": (("grant", "task_id"), ("grant_id",)),
    "secret.provision": (("secret_id",),),
    "task.compensation": (("task_id",),),
    "task.compensation.authorize": (("task_id",),),
    "task.create": (("task_id",),),
    "task.evidence": (("task_id",),),
    "task.execution": (("task_id",),),
    "task.reexecution": (("task_id",),),
    "task.separate_verification": (("task_id",),),
    "task.transition": (("task_id",),),
}


def _filed_under(ev, p: dict, out) -> str | None:
    """What ``ev`` is about, as its own payload names it, or None where it
    names nothing. An answer names the escalation, and is filed under the
    task that one is of."""
    if ev.action == "agent.escalation.answer":
        eid = p.get("escalation_id")
        esc = out.escalations.get(eid) if isinstance(eid, str) else None
        return None if esc is None else esc["task_id"]
    for path in _FILED_UNDER.get(ev.action, ()):
        named: object = p
        for key in path:
            named = named.get(key) if isinstance(named, dict) else None
        if isinstance(named, str) and named:
            return named
    return None


# ---------------------------------------------------------------------------
# THE FORM OF A RECORD (AUD-216).
#
# A reader that acts on a record refuses one its writer could not have
# written, and the whole history with it. This reader asked of each record
# what somebody had thought to restate, and took the rest as it came: an
# instance holding two roles that may not meet, a registration in another's
# name, a grant issued again under its id for another task, a rule whose
# effect is neither ALLOW nor DENY. No reader that acts would load such a
# history, so an audit that asked this one alone was the only thing left
# reading it, and it was told nothing. What each field may hold is written
# out below, field by field, in the form its writer gives it.
# ---------------------------------------------------------------------------

def _f_name(v) -> bool:
    return isinstance(v, str) and bool(v)


def _f_text(v) -> bool:
    return isinstance(v, str)


def _f_any(v) -> bool:
    """A field some other rule here reads, or that its reader ignores."""
    return True


def _f_whole(low: int):
    """A whole number, no bool, of at least ``low``."""
    return lambda v: _grant_int(v) and v >= low


def _f_one_of(*names: str):
    return lambda v: isinstance(v, str) and v in names


def _f_said(limit: int):
    """Text that says something, in at most ``limit`` characters."""
    return lambda v: isinstance(v, str) and 0 < len(v) <= limit


def _f_names(v) -> bool:
    """Names as a store keeps a list of them: sorted, none twice, one at
    least."""
    return _grant_list(v, _f_name)


def _misshapen(body, form: dict, may_lack: tuple = ()) -> str:
    """The first thing about ``body`` its writer would not have written, in
    words, or ``""``. ``form`` gives each field the test its value passes."""
    if not isinstance(body, dict):
        return "is not an object"
    for name in body:
        if name not in form:
            return f"carries {name!r}, a field its writer does not write"
    for name, holds in form.items():
        if name not in body:
            if name not in may_lack:
                return f"has no {name}"
        elif not holds(body[name]):
            return f"has {name} {body[name]!r:.80}"
    return ""


#: What an instance is, and the roles it may not hold together: whoever holds
#: the second could not have said no to the first.
_AGENT_KINDS = ("AGENT", "HUMAN", "SYSTEM")
_ROLES_APART = (("EXECUTOR", "VERIFIER"), ("PROPOSER", "VERIFIER"),
                ("PROPOSER", "REVIEWER"), ("EXECUTOR", "REVIEWER"))
_IDENTITY_FORM = {
    "agent_id": _f_name, "instance_id": _f_name,
    "kind": _f_one_of(*_AGENT_KINDS),
    "roles": lambda v: isinstance(v, list) and bool(v) and all(
        isinstance(r, str) and r in _AGENT_ROLES for r in v),
    "registered_by": _f_any, "registered_seq": _f_any,
    "retired_seq": _f_any}

_RULE_EFFECTS = ("ALLOW", "DENY")
_RULE_OBLIGATIONS = ("escalate_external_effect", "record_evidence",
                     "redact_output", "single_use", "verify_declared_outputs")
_MAX_POLICY_RULES = 512
_RULE_FORM = {
    "rule_id": _f_name, "effect": _f_one_of(*_RULE_EFFECTS),
    "actions": _f_names, "subjects": _f_names, "roles": _f_names,
    "resources": _f_names, "reason": _f_text,
    "obligations": lambda v: _grant_list(
        v, _f_one_of(*_RULE_OBLIGATIONS), empty=True)}
_POLICY_FORM = {
    "policy_id": _f_name, "version": _f_whole(1),
    "rules": lambda v: isinstance(v, list) and
    0 < len(v) <= _MAX_POLICY_RULES,
    "description": _f_text,
    "not_after": lambda v: isinstance(v, float) and v > 0}

_MAX_CONTRACT_OPERATIONS = 128
_OPERATION_FORM = {
    "method": lambda v: _f_name(v) and v == v.upper(),
    "path": lambda v: isinstance(v, str) and v.startswith("/")}


def _f_operations(v) -> bool:
    """A contract's operations: each a method and a path, in that order,
    none twice."""
    return (isinstance(v, list) and 0 < len(v) <= _MAX_CONTRACT_OPERATIONS
            and not any(_misshapen(o, _OPERATION_FORM) for o in v)
            and all((a["method"], a["path"]) < (b["method"], b["path"])
                    for a, b in zip(v, v[1:])))


_SERVICE_FORM = {
    "service_id": _f_name, "hosts": lambda v: _grant_list(v, _grant_host),
    "operations": _f_operations, "quota_per_task": _f_whole(1),
    "description": _f_text}

_JOB_FIELDS = frozenset({
    "job_id", "work_digest", "submitter", "priority", "state", "revision",
    "depends_on", "requires_evidence", "requires_capability", "resources",
    "max_attempts", "attempts", "backoff_until_seq", "idempotency_key",
    "task_id", "lease_id", "lease_holder", "lease_expires_after_seq",
    "lease_renewals", "last_failure", "enqueued_seq", "updated_seq",
    "reason"})
_JOB_WHOLE = ("lease_expires_after_seq", "backoff_until_seq", "attempts",
              "lease_renewals")
_JOB_TEXT = ("lease_id", "lease_holder", "task_id", "last_failure", "reason")

_MEMORY_FIELDS = frozenset({
    "memory_id", "text", "author", "derived_from", "confidence", "status",
    "status_reason", "superseded_by", "created_seq", "updated_seq",
    "summarizes"})
_ESCALATION_FIELDS = frozenset({
    "escalation_id", "task_id", "question", "raised_by", "state", "options",
    "answer", "answered_by", "answer_reason", "raised_seq", "answered_seq"})

_RS_ID_FIRST = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                         "abcdefghijklmnopqrstuvwxyz0123456789")
_RS_ID_REST = _RS_ID_FIRST | frozenset("._:-")


def _f_id(v) -> bool:
    """A research id: a letter or digit, then at most 127 of those and
    ``._:-``."""
    return (isinstance(v, str) and 0 < len(v) <= 128
            and v[0] in _RS_ID_FIRST and _RS_ID_REST.issuperset(v))


_PREDICTION_FORM = {
    "model_id": _f_id, "quantity": _f_id,
    "op": _f_one_of("<", "<=", ">", ">="),
    "value": lambda v: _sci_number(v), "unit": _f_said(64)}
_LIMITS_FORM = {"max_steps": _f_whole(1), "max_inference_calls": _f_whole(1)}
_QUESTION_FORM = {
    "prediction": lambda v: not _misshapen(v, _PREDICTION_FORM),
    "parameters": lambda v: isinstance(v, dict)}
_OBJECTIVE_FORM = {
    "objective_id": _f_id, "statement": _f_said(2000), "owner": _f_id,
    "parent_id": _f_any,
    "limits": lambda v: not _misshapen(v, _LIMITS_FORM),
    "question": lambda v: not _misshapen(v, _QUESTION_FORM),
    "assignees": lambda v: isinstance(v, list) and all(map(_f_id, v))}
_HYPOTHESIS_FORM = {
    "hypothesis_id": _f_id, "objective_id": _f_any,
    "statement": _f_said(2000),
    "prediction": lambda v: not _misshapen(v, _PREDICTION_FORM),
    "depends_on": lambda v: isinstance(v, list) and len(v) <= 32,
    "proposal_id": _f_any, "proposed_by": _f_any}
_OBSERVATION_FORM = {
    "observation_id": _f_id, "objective_id": _f_any, "record_id": _f_any,
    "result_bundle": lambda v: _is_digest(v), "model_id": _f_name,
    "values": _f_any, "observed_at": _f_any, "parameter_digest": _f_any}
_STEP_FORM = {
    "objective_id": _f_any, "step": _f_whole(1), "proposal_id": _f_any,
    "act": _f_any, "outcome": _f_any, "detail": _f_any}


def _records_taken(read, roles, authenticator) -> frozenset:
    """The seqs of the record events the record replay takes: each create
    and transition :func:`reconstruct` applies to a record (AUD-111), when
    it replays ``read`` -- the history the subsystem replay verified --
    under the same registry and the authenticator that replay reads it
    with: the one it was given, else its log's own. Given neither, the
    record replay folds nothing of a history where every actor
    authenticates, and nothing is taken."""
    r = reconstruct(read, roles=roles, authenticator=authenticator)
    return frozenset(seq for rec in r.records.values()
                     for seq, _ in rec["history"])


# ---------------------------------------------------------------------------
# AUDIT RECORDS, READ A SECOND TIME (ledger follow-up A).
#
# Five durable actions here, and two task actions in reconstruct_tasks,
# record what HAPPENED rather than change what is permitted: a message, a
# governed read, an egress result, a secret's use, a secret's provisioning.
# Each is classified NOT authority-changing in docs/identity_inventory.json,
# with its reason, and tests/test_second_reader_audit_actions.py shows that a
# forged one moves no primary projection. That is exactly why they need a
# second reader: they are the trail an investigation reads, and nothing
# consults them afterwards to notice they are false. A record the writer
# could not have produced is a finding here.
#
# Stricter than the primaries in places, deliberately and said so beside
# each rule: several of these have no reducer at all, and where one exists
# it checks only what it needs in order to fold.
# ---------------------------------------------------------------------------

#: Every field a message record may carry, and the ones its id NAMES. A
#: redelivery repeats all of the latter; a record that changes one is a
#: rewrite wearing the same id.
_MSG_FIELDS = frozenset({"message_id", "sender_instance", "recipient_agent",
                         "task_id", "subject", "body_digest", "sent_seq",
                         "in_reply_to", "delivered_to"})
_MSG_NAMED = ("message_id", "sender_instance", "recipient_agent", "task_id",
              "subject", "body_digest", "in_reply_to")
_MSG_REQUIRED = frozenset(_MSG_NAMED) - {"in_reply_to"}
_MSG_SUBJECT_MAX = 200


def _sub_gone(out, who: str) -> str:
    """Why ``who`` acts no more: it was registered here and has left, or empty
    (AUD-268). A name this log never registered is each caller's to judge."""
    was = out.agents.get(who)
    if was is None or was["retired_seq"] is None:
        return ""
    return (f"{who!r} left at seq {was['retired_seq']}; a party that has left "
            "does nothing more")


def _sub_message(ev, p: dict, out) -> None:
    rec = p.get("message")
    if not isinstance(rec, dict):
        _note(out, ev, "agent.message carries no message record")
        return
    unknown = sorted(set(rec) - _MSG_FIELDS)
    missing = sorted(_MSG_REQUIRED - set(rec))
    if unknown or missing:
        _note(out, ev, f"message record is malformed (unknown {unknown}, "
                       f"missing {missing})")
        return
    mid = rec["message_id"]
    for name in ("message_id", "recipient_agent", "task_id"):
        if not _f_name(rec[name]):
            # Any value was taken for each (AUD-374).
            _note(out, ev, f"a message's {name} is {rec[name]!r:.80}, which "
                           "names nothing")
            return
    # Who sent it is who appended it -- the primary's own rule.
    if rec["sender_instance"] != ev.actor:
        _note(out, ev, f"message {mid!r} says it was sent by "
                       f"{rec['sender_instance']!r} and was appended by "
                       f"{ev.actor!r}")
        return
    gone = _sub_gone(out, ev.actor) if ev.actor in out.agents else (
        f"{ev.actor!r} is not a registered principal")
    if gone:
        _note(out, ev, f"message {mid!r} is sent, and {gone}")
        return
    delivered = rec.get("delivered_to", [])
    if not isinstance(delivered, list) or not all(
            isinstance(i, str) and i for i in delivered):
        # Restated with the primary (AUD-181), of a copy as of the first:
        # a redelivery was passed on what it repeats alone (AUD-216).
        _note(out, ev, f"message {mid!r} lists who received it as something "
                       "other than instance ids")
        return
    prior = out.messages.get(mid)
    if prior is not None:
        changed = [k for k in _MSG_NAMED if prior.get(k) != rec.get(k)]
        if changed:
            _note(out, ev, f"message {mid!r} is re-sent with {changed} "
                           "changed; a redelivery repeats a message and "
                           "this one says something else")
        return
    # What send() refuses: the body is carried by digest, the subject is
    # bounded, and a reply answers a message that was sent. The primary's
    # replay asks it too since AUD-269.
    if not _is_digest(rec["body_digest"]):
        _note(out, ev, f"message {mid!r} carries its body as something "
                       "other than a digest")
        return
    if not isinstance(rec["subject"], str) \
            or len(rec["subject"]) > _MSG_SUBJECT_MAX:
        _note(out, ev, f"message {mid!r} has a subject send() refuses")
        return
    reply = rec.get("in_reply_to")
    if reply is not None and reply not in out.messages:
        _note(out, ev, f"message {mid!r} replies to {reply!r}, which was "
                       "never sent")
        return
    out.messages[mid] = {**{k: rec.get(k) for k in _MSG_NAMED},
                         "sent_seq": ev.seq}


def _sub_grant_live(entry: dict, at_seq: int) -> str:
    """Why ``entry`` (a capability or grant this reader holds) authorizes
    nothing at ``at_seq``; empty when it is in force there."""
    issued = entry.get("issued_seq")
    if not isinstance(issued, int) or at_seq < issued:
        return f"was not yet issued at seq {at_seq}"
    revoked = entry.get("revoked_seq")
    if revoked is not None and revoked <= at_seq:
        return f"was revoked at seq {revoked}"
    end = entry.get("expires_after_seq")
    if isinstance(end, int) and end != -1 and at_seq > end:
        return f"expired after seq {end}"
    return ""


def _sub_chain_problem(out, cap: dict, at_seq: int) -> str:
    """Why a delegated capability authorizes nothing at ``at_seq`` for a
    reason above it: an ancestor revoked, expired or never issued, or a
    cycle. Empty when every ancestor is in force there.

    Restated from the capability set's check, which walks the chain: a
    revoked parent takes its subtree with it. This reader asked only of the
    capability a read cited, so a read under a child of a revoked grant,
    which the read path refuses, read here as covered."""
    seen = {cap.get("capability_id")}
    cur = cap
    while cur.get("parent_id"):
        pid = cur["parent_id"]
        if pid in seen:
            return f"sits on a delegation cycle through {pid!r}"
        seen.add(pid)
        parent = out.capabilities.get(pid)
        if parent is None:
            return f"derives from {pid!r}, which this log never issued"
        why = _sub_grant_live(parent, at_seq)
        if why:
            return f"derives from {pid!r}, which {why}"
        cur = parent
    return ""


def _sub_file_read(ev, p: dict, out) -> None:
    req = p.get("request")
    if not isinstance(req, dict):
        _note(out, ev, "file.read carries no request")
        return
    if req.get("actor") != ev.actor:
        _note(out, ev, f"a read by {req.get('actor')!r} was appended by "
                       f"{ev.actor!r}; the reader is who recorded it")
        return
    allowed = p.get("allowed")
    if not isinstance(allowed, bool):
        _note(out, ev, "file.read does not say whether it was allowed")
        return
    result = p.get("result")
    if not allowed:
        if result is not None:
            _note(out, ev, "a refused read carries a result: bytes were read "
                           "that nothing authorized")
        return
    if not isinstance(result, dict) or not _is_digest(result.get("digest")):
        _note(out, ev, "an allowed read records no digest of what it read")
        return
    cid = p.get("capability_id")
    cap = out.capabilities.get(cid)
    if cap is None:
        _note(out, ev, f"an allowed read cites capability {cid!r}, which "
                       "this log never issued")
        return
    why = _sub_grant_live(cap, ev.seq) or _sub_chain_problem(out, cap,
                                                              ev.seq)
    if why:
        _note(out, ev, f"an allowed read cites capability {cid!r}, which "
                       f"{why}")
        return
    root = req.get("root_id")
    if not isinstance(root, str) or "/" in root or root in ("", ".", ".."):
        # a grant over a directory of one root would cover it (AUD-358)
        _note(out, ev, f"an allowed read under {root!r}, which is no name "
                       "of a root: a root is named by one path segment")
        return
    scoped = f"{root}/{req.get('resource')}"
    if (cap.get("subject") != ev.actor or cap.get("action") != "READ_PATHS"
            or cap.get("task_id") != req.get("task_id")
            or not _sub_covers(cap.get("scope"), scoped)):
        _note(out, ev, f"capability {cid!r} does not permit {ev.actor!r} to "
                       f"read {scoped!r} for task {req.get('task_id')!r}")
        return
    out.reads += 1


#: What an egress request's record carries, restated (AUD-202): the payload
#: record() writes, the request in it, and the request's target.
_NET_RECORD = frozenset({"request", "decision", "service_id", "task_id",
                         "allowed"})
_NET_REQUEST = frozenset({"actor", "task_id", "tool_id", "target",
                          "resolved_address"})
_NET_TARGET = frozenset({"scheme", "host", "port", "path", "method",
                         "direction", "literal_address"})


def _sub_egress_use(ev, p: dict, out) -> bool:
    """Whether a recorded egress request was a call its grant covers.

    This reader held every egress grant -- issued where, revoked where,
    expiring where -- and consulted none of it for a use: a request recorded
    as allowed after its grant's revocation read as ordinary traffic
    (D-2026-156). Then it asked only whether the grant was in force
    (AUD-202): a request by another actor, or to a host, by a method, for a
    tool or a task the grant never covered, still read as ordinary traffic.
    A use is asked here what the authority asked when it allowed it, as a
    read and a secret's use are.
    """
    req, decision = p.get("request"), p.get("decision")
    allowed = p.get("allowed")
    if not isinstance(req, dict) or not isinstance(decision, dict) or \
            not isinstance(allowed, bool) or set(p) != _NET_RECORD:
        _note(out, ev, "network.request is not a request, the decision on it "
                       "and whether it was allowed")
        return False
    if req.get("actor") != ev.actor:
        _note(out, ev, f"an egress request by {req.get('actor')!r} was "
                       f"appended by {ev.actor!r}; the requester is who "
                       "recorded it")
        return False
    if p["task_id"] != req.get("task_id") or ev.target != p["task_id"]:
        _note(out, ev, f"an egress request for task {req.get('task_id')!r} "
                       f"is recorded against {p['task_id']!r}")
        return False
    if (decision.get("allowed") is not allowed
            or decision.get("service_id") != p["service_id"]
            or not _same_json(decision.get("request"), req)):
        _note(out, ev, "an egress request is recorded with a decision that "
                       "is not on it, or is not the one stated")
        return False
    if not allowed:
        return False
    raw = decision.get("grant_id")
    gid = raw if isinstance(raw, str) else None
    g = out.net_grants.get(gid)
    if g is None:
        _note(out, ev, f"an egress request was allowed under grant {raw!r}, "
                       "which this log never issued")
        return False
    why = _sub_grant_live({**g, "expires_after_seq":
                           (g.get("body") or {}).get("expires_after_seq")},
                          ev.seq)
    if why:
        _note(out, ev, f"egress grant {gid!r} {why}, and a request under it "
                       "was recorded as allowed")
        return False
    why = _sub_request_unread(req)
    if why:
        _note(out, ev, f"an allowed egress request {why}")
        return False
    outside = _sub_egress_outside(g["body"], req)
    if outside:
        _note(out, ev, f"egress grant {gid!r} does not cover this request "
                       f"({', '.join(outside)})")
        return False
    t = req["target"]
    svc = next((s for s in out.services.values()
                if any(_sub_host_under(h, t["host"]) for h in s["hosts"])),
               None)
    if svc is not None and not _sub_contracted(svc, t):
        _note(out, ev, f"service {svc['service_id']!r} has no contracted "
                       f"operation {t['method']} {t['path']!r}, and a "
                       "request for it was recorded as allowed")
        return False
    addr = req["resolved_address"] or t["literal_address"]
    stated = {k: v for k, v in decision.items() if k != "reason"}
    if not _same_json(stated, {
            "allowed": True, "grant_id": gid, "grant_digest": g["digest"],
            "request": req, "pinned_addresses": g["body"]["addresses"],
            "authorized_host": t["host"], "authorized_port": t["port"],
            "authorized_scheme": t["scheme"], "authorized_address": addr,
            "address_mode": "UNPINNED_ACCEPTED" if addr is None else "PINNED",
            "service_id": svc and svc["service_id"],
            "service_digest": svc and svc["digest"]}):
        _note(out, ev, f"an allowed egress request under {gid!r} states "
                       "other terms than its grant and its contract give")
        return False
    return True


def _same_json(a, b) -> bool:
    """Whether two recorded values are one JSON text: True is not 1 here,
    as it is under Python's equality."""
    try:
        return _sci_json_digest(a) == _sci_json_digest(b)
    except (TypeError, ValueError):
        return False


def _sub_request_unread(req: dict) -> str:
    """Why the authority would not read ``req`` as a request it was asked;
    empty when it would: every field of its kind, and the target in the form
    the parse of a URL leaves one in."""
    t = req.get("target")
    if set(req) != _NET_REQUEST or not isinstance(t, dict) or \
            set(t) - {"has_query"} != _NET_TARGET:
        return "does not carry a request's fields and a target's"
    if t.get("has_query", True) is not True:
        return "says something else of a query than that there was one"
    if not all(isinstance(req[k], str) and req[k]
               for k in ("actor", "task_id", "tool_id")):
        return "names no actor, no task or no tool"
    if not isinstance(req["resolved_address"], (str, type(None))):
        return "resolved its host to something other than an address"
    host, port, path = t["host"], t["port"], t["path"]
    if not all(isinstance(v, str) and v
               for v in (t["scheme"], host, path, t["method"])):
        return "names no scheme, host, path or method"
    literal = _grant_ipv4(host) or _grant_ipv6(host)
    if t["literal_address"] != (host if literal else None):
        return "does not say whether its host is an address"
    if not literal and not all(x and _HOST_LETTERS.issuperset(x)
                               for x in host.removesuffix(".").split(".")):
        return f"names {host!r}, which is no host name"
    if host != host.lower() or len(host) > 253 or path[0] != "/" or any(
            c in v for v in (host, path) for c in "?#\t\r\n"):
        return "names its host or its path in a form no URL parses to"
    if not _grant_int(port) or not 1 <= port <= 65535:
        return f"names port {port!r}"
    shown = "" if (t["scheme"], port) in (("https", 443), ("http", 80)) \
        else f":{port}"
    if len(f"{t['scheme']}://{host}{shown}{path}") + 2 * (":" in host) > 8192:
        return "is for a URL longer than any the authority reads"
    return ""


#: A host name's characters: what else a URL's host may hold, two clients
#: read apart (AUD-206).
_HOST_LETTERS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-_")


def _sub_climbs(path: str) -> bool:
    """Whether a path has a ``..`` segment on the readings the authority
    refuses (AUD-207): as written; with its escapes decoded until none is
    left; a backslash as a slash; and a segment as what precedes its ``;``."""
    seen = ""
    while path != seen:
        seen, (head, *rest) = path, path.split("%")
        path = head + "".join(
            chr(int(x[:2], 16)) + x[2:]
            if len(x) > 1 and _GRANT_HEX.issuperset(x[:2]) else "%" + x
            for x in rest)
    return any(x.split(";")[0] == ".."
               for x in path.replace("\\", "/").split("/"))


def _sub_host_under(pattern: str, host: str) -> bool:
    """Whether ``host`` is the name ``pattern`` gives or, after ``*.``, one
    strictly below it: labels compared from the right, never text."""
    want, have = pattern.split("."), host.rstrip(".").lower().split(".")
    if want[0] != "*":
        return have == want
    return len(have) >= len(want) and have[1 - len(want):] == want[1:]


def _sub_path_under(prefix: str, path: str) -> bool:
    """Whether ``path`` is ``prefix`` or below it, by component; a path that
    climbs, on any reading, is under nothing, and two leading slashes are not
    one."""
    def parts(p: str) -> list:
        root = "//" if p.startswith("//") and p[2:3] != "/" else "/"
        return [root] + [x for x in p.split("/") if x not in ("", ".")]
    want, have = parts(prefix), parts(path)
    return have[:len(want)] == want and not _sub_climbs(path)


def _sub_contracted(svc: dict, t: dict) -> bool:
    """Whether a service's contract has the operation a target asks for."""
    ops = (op.split(" ", 1) for op in svc["operations"])
    return any(m == t["method"] and _sub_path_under(prefix, t["path"])
               for m, prefix in ops)


def _sub_egress_outside(g: dict, req: dict) -> list:
    """What of a request its grant does not cover, by name; empty when it
    covers all of it."""
    t = req["target"]
    addr = req["resolved_address"] or t["literal_address"]
    if addr is None:
        # Nothing resolved to compare: a pin is not satisfied by that.
        there = not g["addresses"]
    else:
        there = (_grant_ip(addr)
                 and _sub_address_class(addr) in g["address_classes"]
                 and (not g["addresses"] or addr in g["addresses"]))
    return [name for name, ok in (
        ("subject", g["subject"] == req["actor"]),
        ("task", g["task_id"] == req["task_id"]),
        ("tool", g["tool_id"] == req["tool_id"]),
        ("direction", g["direction"] == t["direction"]),
        ("scheme", t["scheme"] in g["schemes"]),
        ("host", any(_sub_host_under(h, t["host"]) for h in g["hosts"])),
        ("port", t["port"] in g["ports"]),
        ("method", t["method"] in g["methods"]),
        ("path", not g["paths"] or any(_sub_path_under(x, t["path"])
                                       for x in g["paths"])),
        ("address", there),
    ) if not ok]


def _sub_net_request_seen(ev, p: dict, out) -> None:
    """Remember an egress that stands (:func:`_sub_egress_use`), so its
    result has something to answer."""
    key = (ev.actor, p["task_id"], _sub_target_key(p["request"]["target"]))
    out.egress_open[key] = out.egress_open.get(key, 0) + 1


def _sub_target_key(target) -> str:
    import json
    try:
        return json.dumps(target, sort_keys=True)
    except (TypeError, ValueError):
        return repr(target)


def _sub_network_result(ev, p: dict, out) -> None:
    rd = p.get("response_digest")
    if rd is not None and not _is_digest(rd):
        _note(out, ev, "network.result carries a response digest that is "
                       "not a digest")
        return
    key = (ev.actor, ev.target, _sub_target_key(p.get("target")))
    if out.egress_open.get(key, 0) < 1:
        _note(out, ev, f"{ev.actor!r} records a network result for task "
                       f"{ev.target!r} with no allowed request of its own "
                       "to that target; a response to egress nobody "
                       "authorized")
        return
    out.egress_open[key] -= 1
    out.net_results += 1


def _sub_secret_access(ev, p: dict, out) -> None:
    gid = p.get("grant_id")
    g = out.secret_grants.get(gid)
    if g is None:
        _note(out, ev, f"secret {p.get('secret_id')!r} was used under grant "
                       f"{gid!r}, which this log never issued")
        return
    if p.get("grant_digest") != g.get("digest"):
        _note(out, ev, f"a use of grant {gid!r} cites other terms than the "
                       "grant this log holds")
        return
    why = _sub_grant_live({**g, "expires_after_seq":
                           (g.get("body") or {}).get("expires_after_seq")},
                          ev.seq)
    if why:
        _note(out, ev, f"secret grant {gid!r} {why}, and was used")
        return
    body = g.get("body") or {}
    purposes = body.get("purposes") or ()
    wrong = [name for name, ok in (
        ("secret", body.get("secret_id") == p.get("secret_id")),
        ("subject", body.get("subject") == ev.actor),
        ("task", body.get("task_id") == ev.target),
        ("tool", body.get("tool_id") == p.get("tool_id")),
        ("purpose", "*" in purposes or p.get("purpose") in purposes),
    ) if not ok]
    if wrong:
        _note(out, ev, f"secret grant {gid!r} does not cover this use "
                       f"({', '.join(wrong)})")
        return
    out.secret_uses += 1


#: The only fields a provisioning record carries: which secret, the
#: provider's description, and a byte COUNT. Anything else is a place a
#: value could have been written.
_PROVISION_FIELDS = frozenset({"secret_id", "provider", "bytes"})


def _sub_secret_provision(ev, p: dict, out) -> None:
    extra = sorted(set(p) - _PROVISION_FIELDS)
    if extra:
        _note(out, ev, f"secret.provision carries {extra}; a provisioning "
                       "record names a secret and a length, never content")
        return
    n = p.get("bytes")
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        _note(out, ev, f"secret {p.get('secret_id')!r} was provisioned with "
                       f"{n!r} bytes; an empty secret is a refusal, not a "
                       "value")
        return
    sid = p.get("secret_id")
    if not isinstance(sid, str) or not sid:
        _note(out, ev, "secret.provision names no secret")
        return
    # One id, one source (D-2026-156), restated: a second provisioning from a
    # different provider would give holders two credentials under one name.
    first = out.provision_sources.get(sid)
    if first is not None and first != p.get("provider"):
        _note(out, ev, f"secret {sid!r} is provisioned from "
                       f"{p.get('provider')!r} and was provisioned from "
                       f"{first!r}; one id, two credentials")
        return
    out.provision_sources.setdefault(sid, p.get("provider"))
    out.provisioned[sid] = ev.seq


def _sub_enqueue(ev, p: dict, out) -> None:
    job = p.get("job")
    if not isinstance(job, dict):
        _note(out, ev, "enqueue carries no job record")
        return
    jid = job.get("job_id")
    if not isinstance(jid, str) or not jid:
        _note(out, ev, "enqueue names no job_id")
        return
    if jid in out.jobs:
        _note(out, ev, f"job {jid!r} enqueued twice; the second would "
                       "replace the first one's state and history")
        return
    state = job.get("state")
    if state not in _JOB_INITIAL:
        # A create introduces WORK, never a verdict and never a position
        # further along than the start. A job born SUCCEEDED was never run;
        # one born DISPATCHED arrives holding the lease that the ownership
        # check on its outcome edges would otherwise demand; and one born
        # READY -- which this reader used to admit, until D-2026-38 --
        # arrives past the check that its dependencies hold.
        _note(out, ev, f"job {jid!r} is enqueued directly in {state!r}; work "
                       f"is introduced in {sorted(_JOB_INITIAL)[0]!r} and "
                       "reaches anything else by a transition that is "
                       "recorded")
        return
    if job.get("submitter") != ev.actor:
        _note(out, ev, f"job {jid!r} names submitter "
                       f"{job.get('submitter')!r} but was appended by "
                       f"{ev.actor!r}")
        return
    spent = job.get("attempts", 0)
    if spent or not _grant_int(spent):
        # None and '' are no count either (AUD-374).
        _note(out, ev, f"job {jid!r} is enqueued with {spent!r:.80} attempts "
                       "already spent")
        return
    if job.get("lease_holder") or job.get("lease_id"):
        _note(out, ev, f"job {jid!r} is enqueued already holding a lease")
        return
    end = job.get("lease_expires_after_seq", -1)
    if isinstance(end, bool) or not isinstance(end, int) or end >= 0:
        # Restated (AUD-068): the scheduler refuses an enqueue naming a
        # lease end, as it refuses one naming a holder; ownership, and how
        # long it lasts, are taken at dispatch.
        _note(out, ev, f"job {jid!r} is enqueued with a lease running to "
                       f"{end!r}; a lease is taken at dispatch")
        return
    strange = sorted(map(str, set(job) - _JOB_FIELDS))
    if strange:
        _note(out, ev, f"job {jid!r} carries {strange[0]!r}, a field its "
                       "writer does not write")
        return
    revision = job.get("revision", 0)
    if revision or not _grant_int(revision):
        _note(out, ev, f"job {jid!r} is enqueued at revision "
                       f"{revision!r:.80}; nothing has moved it yet")
        return
    moved = [f for f, v in _JOB_UNMOVED.items()
             if type(job.get(f, v)) is not type(v) or job.get(f, v) != v]
    if moved:
        _note(out, ev, f"job {jid!r} is enqueued with {moved} set, which only "
                       "a move sets")
        return
    if not _is_digest(job.get("work_digest")):
        _note(out, ev, f"job {jid!r} names its work as "
                       f"{job.get('work_digest')!r:.80}; work is named by a "
                       "sha256 digest")
        return
    for name in ("requires_capability", "idempotency_key", "task_id"):
        if job.get(name) is not None and not isinstance(job[name], str):
            _note(out, ev, f"job {jid!r} has {name} {job[name]!r:.80}; it is "
                           "a name or nothing")
            return
    # What the scheduler's enqueue refuses, restated (AUD-068, AUD-070): a
    # priority that is not a whole number from 0 to 9, a citation that is
    # not a digest, a resource need that is not a whole, non-negative number
    # of a named resource. The primary refuses a history holding one; a
    # second reader that read it clean would be the only one left reading.
    if not _job_priority_ok(job.get("priority")):
        _note(out, ev, f"job {jid!r} is enqueued at priority "
                       f"{job.get('priority')!r}; a priority is a whole "
                       "number from 0 to 9")
        return
    cited = job.get("requires_evidence", [])
    if not isinstance(cited, list) or not all(_is_digest(c) for c in cited):
        _note(out, ev, f"job {jid!r} cites {cited!r}; what a job waits on is "
                       "named by sha256 digests")
        return
    needs = job.get("resources", {})
    if not isinstance(needs, dict) or not all(
            isinstance(k, str) and k and isinstance(v, int)
            and not isinstance(v, bool) and v >= 0
            for k, v in needs.items()):
        _note(out, ev, f"job {jid!r} declares the need {needs!r}; a need is "
                       "a whole, non-negative number of a named resource")
        return
    # What a job waits on, restated (AUD-068): the scheduler refuses an
    # enqueue whose dependencies are not a list of at most
    # _MAX_JOB_DEPENDENCIES jobs, each enqueued before it and each still
    # able to succeed. A dependency the primary refuses was read clean here.
    deps = job.get("depends_on", [])
    if not isinstance(deps, list) or len(deps) > _MAX_JOB_DEPENDENCIES:
        _note(out, ev, f"job {jid!r} depends on {deps!r}; dependencies are "
                       f"a list of at most {_MAX_JOB_DEPENDENCIES} job ids")
        return
    for dep in deps:
        if not isinstance(dep, str) or dep not in out.jobs:
            _note(out, ev, f"job {jid!r} depends on {dep!r}, which no "
                           "enqueue before it introduced")
            return
        if out.jobs[dep]["state"] not in _JOB_CAN_SUCCEED:
            _note(out, ev, f"job {jid!r} depends on {dep!r}, which is "
                           f"{out.jobs[dep]['state']} and can never succeed")
            return
    # The retry budget arrives here or nowhere. A job whose enqueue does not
    # state a whole, positive bound has no bound this reader can hold it to,
    # and saying so is better than quietly substituting a default that the
    # scheduler happens to use today.
    budget = job.get("max_attempts")
    if isinstance(budget, bool) or not isinstance(budget, int) or budget < 1:
        _note(out, ev, f"job {jid!r} is enqueued with a retry budget of "
                       f"{budget!r}; the count has nothing to be measured "
                       "against")
        budget = None
    out.jobs[jid] = {
        "job_id": jid, "state": state,
        "work_digest": job.get("work_digest"),
        "submitter": ev.actor, "priority": job.get("priority"),
        "task_id": job.get("task_id"),
        "attempts": 0,
        "max_attempts": budget,
        "lease_holder": "",
        "lease_expires_after_seq": job.get("lease_expires_after_seq", -1),
        "idempotency_key": job.get("idempotency_key"),
        "enqueued_seq": ev.seq, "depends_on": list(deps),
        "waits_until": -1,
    }


def _sub_job_transition(ev, p: dict, out) -> None:
    """One move of a job, judged by its own state and who records it.

    What the scheduling policy permits is not asked here. Which policy governs
    a queue is how its scheduler was started, and no record says it; the
    scheduler asks it again of every enqueue, raised priority, dispatch and
    cancel it replays (AUD-260)."""
    jid = p.get("job_id")
    cur = out.jobs.get(jid)
    if cur is None:
        _note(out, ev, f"transition for unknown job {jid!r}")
        return
    src, dst = p.get("src"), p.get("dst")
    if cur["state"] != src:
        _note(out, ev, f"job {jid!r} claims src {src!r} but replay has it "
                       f"in {cur['state']!r}")
        return
    if (src, dst) not in _JOB_EDGES:
        # THE STRUCTURAL CHECK, AND IT USED TO BE A SUMMARY OF ONE.
        #
        # Until D-2026-38 this asked only whether the source was in a
        # hand-listed terminal set, which let every move the machine does
        # not have through: `WAITING -> SUCCEEDED` replayed clean and left
        # the job reading SUCCEEDED, with no anomaly recorded.
        if src in _JOB_SEALED:
            _note(out, ev, f"job {jid!r} leaves terminal state {src!r}, "
                           "which nothing leaves; the work is over")
        else:
            _note(out, ev, f"job {jid!r} moves {src!r} -> {dst!r}, which is "
                           "not a move this machine has")
        return
    for name in _JOB_WHOLE:
        if name in p and not _grant_int(p[name]):
            _note(out, ev, f"job {jid!r} records {name} {p[name]!r:.80}; a "
                           "position or a count is a whole number")
            return
    for name in _JOB_TEXT:
        if p.get(name) is not None and not isinstance(p[name], str):
            _note(out, ev, f"job {jid!r} records {name} {p[name]!r:.80}; an "
                           "id or a reason is text")
            return
    if dst == "DISPATCHED" and "task_id" in p and (
            p["task_id"] or None) != (cur.get("task_id") or None):
        # Restated (AUD-326): a job is closed on its task's verdict.
        _note(out, ev, f"job {jid!r} is handed out for task "
                       f"{p['task_id']!r}, and was queued for "
                       f"{cur.get('task_id')!r}")
        return

    # WHO IS ALLOWED TO SAY THIS, AND WHAT MAY IT SAY ABOUT THE BUDGET.
    #
    # Everything above this point checks the SHAPE of the move: that the
    # job exists, that it is where the record says it is, that it is not
    # coming back from the dead. None of that asks who wrote the record or
    # what the record does to the retry count -- so a hand-written line
    # naming a job's outcome on behalf of a worker that never reported,
    # or one that quietly sets attempts back to zero, replayed clean here
    # and this reader said it had no findings.
    #
    # That is worse than it sounds. The scheduler's own reducer refuses all
    # of these, so a log carrying one cannot be loaded by the primary at
    # all -- which means the comparison of the two readers never runs, and
    # THIS reader is the only one left looking at the history. A second
    # opinion that accepts a wider language than the first is not a second
    # opinion on the logs that matter.
    #
    # Restated below in this module's own terms, from the event header and
    # the state this replay has built, never from the payload's own claims.
    end = cur.get("lease_expires_after_seq", -1)
    # The writer decided at the head and its record landed one past it, so
    # possession is judged at the position the decision was taken from.
    # Judging it at ev.seq would reject a report written at the last legal
    # moment.
    holds = bool(cur.get("lease_id")) and isinstance(end, int) and (
        (ev.seq - 1) <= end)
    grants = bool(p.get("lease_holder")) or bool(p.get("lease_id"))

    # Two ways out of DISPATCHED are nobody's to sign but the supervisor's,
    # because the party who ought to sign them is the worker that stopped
    # answering: the work goes back on the queue, or the queue gives up on
    # it. They are legitimate exactly when the thing they assert is true --
    # that possession has run out -- and when they hand ownership to no one.
    handover = (src == "DISPATCHED" and dst in {"READY", "FAILED"}
                and not holds and not grants)
    if src == "DISPATCHED" and dst in _JOB_OUTCOME and not handover:
        if cur.get("lease_holder") != ev.actor:
            _note(out, ev, f"job {jid!r} is held by "
                           f"{cur.get('lease_holder')!r} and {ev.actor!r} "
                           f"records its outcome as {dst!r}; an attempt is "
                           "answered for by whoever was running it")
            return
        if not holds:
            _note(out, ev, f"job {jid!r} had possession only to seq {end!r} "
                           f"and the log is at {ev.seq}; an outcome arriving "
                           "after that decides work somebody else may "
                           "already have redone")
            return
    if (src == "DISPATCHED" and dst in {"READY", "FAILED"}
            and cur.get("lease_holder") != ev.actor and holds):
        _note(out, ev, f"job {jid!r} is taken back as though possession had "
                       f"run out, but it runs to seq {end!r}; the same work "
                       "would be handed to a second worker")
        return
    if "attempts" in p:
        want = p.get("attempts")
        # A retry is counted where one is handed out, and nowhere else. Any
        # other record that names the count is rewriting the only number
        # the budget is measured against.
        charge = src == "READY" and dst == "DISPATCHED"
        have = cur.get("attempts") or 0
        allowed = have + 1 if charge else have
        if want != allowed:
            _note(out, ev, f"job {jid!r} has {have} attempt(s) and this "
                           f"record sets {want!r}; only the hand-out edge "
                           "moves that count, and only by one")
            return
    # What the scheduler asks of a hand-out and of a retry, restated
    # (AUD-265): that the count is spent, that the work it rests on is done,
    # that its wait is over; that the failure is one that is retried, with an
    # attempt left, after the wait that attempt earns.
    spent = cur.get("attempts") or 0
    if dst == "DISPATCHED":
        unmet = [d for d in cur["depends_on"]
                 if out.jobs[d]["state"] != "SUCCEEDED"]
        if "attempts" not in p or unmet or ev.seq <= cur["waits_until"]:
            _note(out, ev, f"job {jid!r} is handed out with "
                           f"{p.get('attempts', 'no')} attempt counted, "
                           f"{unmet} not done and a wait until seq "
                           f"{cur['waits_until']}")
            return
        # To whom, under which lease, and renewed by nobody yet: restated
        # (AUD-375).
        if not p.get("lease_holder") or not p.get("lease_id") \
                or p.get("lease_renewals", 0):
            _note(out, ev, f"job {jid!r} is handed out to "
                           f"{p.get('lease_holder')!r} under lease "
                           f"{p.get('lease_id')!r}, renewed "
                           f"{p.get('lease_renewals', 0)} times; a hand-out "
                           "names both, and nobody has renewed a new lease")
            return
    left = (cur.get("max_attempts") or 0) - spent
    if dst == "RETRY_WAIT" and (
            str(p.get("last_failure")).partition(":")[0] not in _JOB_RETRIED
            or left < 1 or p.get("backoff_until_seq")
            != ev.seq - 1 + _job_wait(spent)):
        _note(out, ev, f"job {jid!r} is put back for a retry after "
                       f"{p.get('last_failure')!r:.80}, with {left} attempts "
                       f"left, until seq {p.get('backoff_until_seq')!r}")
        return
    if src == "DISPATCHED" and dst == "READY" and left < 1:
        _note(out, ev, f"job {jid!r} goes back to the queue with no attempt "
                       "left; nothing would run it, and nothing fail it")
        return
    if grants and not (src == "READY" and dst == "DISPATCHED"):
        _note(out, ev, f"job {jid!r} {src!r} -> {dst!r} carries possession; "
                       "it is taken when the work is handed out and dropped "
                       "on the way back, never granted in passing")
        return
    if src == "READY" and dst == "DISPATCHED":
        # How far the possession handed out here reaches (AUD-069). The
        # writer's end lands at most lease_seqs past the record; one reaching
        # farther than any grant may names its own expiry.
        reach = p.get("lease_expires_after_seq", -1)
        if isinstance(reach, bool) or not isinstance(reach, int) or \
                reach - ev.seq > _MAX_LEASE_SEQS:
            _note(out, ev, f"job {jid!r} is handed out under a lease to seq "
                           f"{reach!r}; one grant of possession reaches at "
                           f"most {_MAX_LEASE_SEQS} positions past the record "
                           "that makes it")
            return

    # And what no writer of this move puts in its record, restated too: a
    # field is taken below from whichever record has it.
    said = _JOB_SAID.get(str(dst), _JOB_SAID[""])
    odd = sorted(k for k in p if k not in said
                 and not (k in _JOB_NO_LEASE and p[k] == _JOB_NO_LEASE[k]))
    if odd:
        _note(out, ev, f"job {jid!r} {src!r} -> {dst!r} carries {odd}, which "
                       "no writer of that move writes")
        return

    cur["state"] = dst
    if "backoff_until_seq" in p:
        cur["waits_until"] = p["backoff_until_seq"]
    if "lease_holder" in p:
        cur["lease_holder"] = p.get("lease_holder") or ""
    if "lease_id" in p:
        cur["lease_id"] = p.get("lease_id") or ""
    if "lease_expires_after_seq" in p:
        cur["lease_expires_after_seq"] = p.get("lease_expires_after_seq", -1)
    if "lease_renewals" in p:
        cur["lease_renewals"] = p.get("lease_renewals", 0)
    if "attempts" in p:
        cur["attempts"] = p.get("attempts")
    if dst != "DISPATCHED":
        # Leaving DISPATCHED drops the lease AND its renewal budget. A count
        # carried across would limit the next worker for reasons belonging to
        # a lease that no longer exists.
        cur["lease_id"] = ""
        cur["lease_holder"] = ""
        cur["lease_expires_after_seq"] = -1
        cur["lease_renewals"] = 0
    # The bound the count exists to be measured against. Checked here rather
    # than only on the hand-out edge so that a budget overrun is a finding
    # about the HISTORY, whatever combination of records produced it.
    budget = cur.get("max_attempts")
    if isinstance(budget, int) and (cur.get("attempts") or 0) > budget:
        _note(out, ev, f"job {jid!r} has spent {cur.get('attempts')} "
                       f"attempt(s) against a budget of {budget}")


#: A lease may be extended this many times before the work has to be
#: reconsidered. Restated rather than imported: if the scheduler's bound and
#: this one drifted apart, the divergence is the finding.
_MAX_LEASE_RENEWALS = 16

#: The farthest one grant of possession reaches: a dispatch's lease, or one
#: renewal's extension (AUD-069). Restated rather than imported, like the
#: count above: the count bounds possession only while each grant is
#: bounded too.
_MAX_LEASE_SEQS = 1_000_000

#: The failures that are retried, and how long each attempt's wait is, in
#: positions: restated rather than imported (AUD-265).
_JOB_RETRIED = frozenset({"TRANSIENT", "TIMEOUT", "RESOURCE_EXHAUSTED"})


#: What the record of a move holds, by where it leads, and what stands in it
#: for no lease (AUD-265).
_JOB_SAID = {"": frozenset({"job_id", "src", "dst", "reason"})}
for _to, _more in (("DISPATCHED", ("lease_id", "lease_holder", "task_id",
                                   "lease_expires_after_seq",
                                   "lease_renewals", "attempts")),
                   ("SUCCEEDED", ("closed_by",)),
                   ("RETRY_WAIT", ("closed_by", "last_failure",
                                   "backoff_until_seq")),
                   ("FAILED", ("closed_by", "last_failure")),
                   ("BLOCKED", ("blocked_by",))):
    _JOB_SAID[_to] = _JOB_SAID[""].union(_more)
_JOB_NO_LEASE = {"lease_id": "", "lease_holder": "",
                 "lease_expires_after_seq": -1}
#: What a job that nothing has moved has in the fields only a move sets.
_JOB_UNMOVED = {"backoff_until_seq": -1, "lease_id": None,
                "lease_holder": None, "lease_renewals": 0,
                "last_failure": None, "enqueued_seq": -1, "updated_seq": -1,
                "reason": ""}


def _job_wait(attempts: int) -> int:
    """Four positions after the first attempt, twice as many after each one
    more, and never more than 1,024."""
    return min(1024, 4 << (attempts - 1)) if attempts > 0 else 0


#: The priorities a job may have, restated rather than imported (AUD-070).
_JOB_PRIORITIES = range(0, 10)


def _job_priority_ok(value) -> bool:
    """A whole number from 0 to 9: what the scheduler writes."""
    return isinstance(value, int) and not isinstance(value, bool) and \
        value in _JOB_PRIORITIES


#: The most jobs one job may wait on, restated rather than imported (the
#: scheduler's MAX_DEPENDENCIES; AUD-068).
_MAX_JOB_DEPENDENCIES = 64


def _job_can_still_succeed() -> frozenset:
    """The job states from which SUCCEEDED is still reachable over
    _JOB_EDGES, by backward search, as the scheduler derives its own
    CAN_STILL_SUCCEED (AUD-068)."""
    reach = {"SUCCEEDED"}
    changed = True
    while changed:
        changed = False
        for src, dst in _JOB_EDGES:
            if dst in reach and src not in reach:
                reach.add(src)
                changed = True
    return frozenset(reach)


_JOB_CAN_SUCCEED = _job_can_still_succeed()


def _sub_lease_renew(ev, p: dict, out) -> None:
    """Extend a live lease, in this reader's own words.

    The rule this exists to check independently is that a renewal EXTENDS
    possession and never re-acquires it. A lapsed lease may already have been
    reconciled away and the work given to somebody else, so renewing one
    would restore ownership the scheduler had taken -- and the job record
    would look ordinary afterwards.

    The new end is computed from ``ev.seq``, never read from the payload, for
    the same reason a capability may not name its own issued_seq.
    """
    jid = p.get("job_id")
    cur = out.jobs.get(jid)
    if cur is None:
        _note(out, ev, f"lease renewal for unknown job {jid!r}")
        return
    if cur["state"] != "DISPATCHED":
        _note(out, ev, f"job {jid!r} is {cur['state']!r}; only a DISPATCHED "
                       "job holds a lease that could be renewed")
        return
    if cur.get("lease_holder") != ev.actor:
        _note(out, ev, f"{ev.actor!r} renews a lease held by "
                       f"{cur.get('lease_holder')!r}")
        return
    if p.get("lease_id") != cur.get("lease_id"):
        _note(out, ev, f"renewal cites lease {p.get('lease_id')!r} and job "
                       f"{jid!r} holds {cur.get('lease_id')!r}")
        return
    end = cur.get("lease_expires_after_seq")
    if not isinstance(end, int) or ev.seq > end:
        _note(out, ev, f"lease on {jid!r} lapsed after {end!r} and the log is "
                       f"at {ev.seq}; a lapsed lease is lost, not renewed")
        return
    if cur.get("lease_renewals", 0) >= _MAX_LEASE_RENEWALS:
        _note(out, ev, f"lease on {jid!r} is at the "
                       f"{_MAX_LEASE_RENEWALS}-renewal bound")
        return
    seqs = p.get("lease_seqs")
    if not isinstance(seqs, int) or isinstance(seqs, bool) or seqs < 1:
        _note(out, ev, f"lease_seqs on {jid!r} is {seqs!r}")
        return
    if seqs > _MAX_LEASE_SEQS:
        _note(out, ev, f"a renewal of {seqs} positions on {jid!r} reaches "
                       f"past the {_MAX_LEASE_SEQS} one grant may")
        return
    new_end = ev.seq + seqs
    if new_end <= end:
        _note(out, ev, f"renewing {jid!r} to {new_end} would not extend a "
                       f"lease running to {end}")
        return
    cur["lease_expires_after_seq"] = new_end
    cur["lease_renewals"] = cur.get("lease_renewals", 0) + 1


def _sub_priority(ev, p: dict, out) -> None:
    jid = p.get("job_id")
    cur = out.jobs.get(jid)
    if cur is None:
        _note(out, ev, f"priority change for unknown job {jid!r}")
        return
    # Restated (AUD-070): the primary refuses a priority that is not a whole
    # number from 0 to 9, so a history holding one is read by nobody else.
    # Whether a raise was the policy's to allow is not restated: the policy
    # the scheduler asks is its constructor's, which the log does not name.
    new = p.get("priority")
    if not _job_priority_ok(new):
        _note(out, ev, f"job {jid!r} is given priority {new!r}; a priority "
                       "is a whole number from 0 to 9")
        return
    if new < cur["priority"] and not _f_name(p.get("reason")):
        # Restated (AUD-374): work is made more urgent for a stated reason.
        _note(out, ev, f"job {jid!r} is raised to priority {new} for the "
                       f"reason {p.get('reason')!r:.80}, which is none")
        return
    cur["priority"] = new


def _sub_policy_publish(ev, p: dict, out) -> None:
    doc = p.get("document")
    if not isinstance(doc, dict):
        _note(out, ev, "policy.publish carries no document")
        return
    pid = doc.get("policy_id")
    # WHAT A DOCUMENT IS: its body, by its digest (AUD-187), as for a grant
    # (AUD-106). The policy store refuses a publication whose stated digest
    # is not its document's; this reader took the stated one, and a decision
    # citing it stood here under a document that hashes to another.
    try:
        whole = _sci_json_digest(doc)
    except (TypeError, ValueError):
        _note(out, ev, f"policy {pid!r}'s document is not canonical JSON")
        return
    if p.get("policy_digest") != whole:
        _note(out, ev, f"policy {pid!r} version {doc.get('version')!r} "
                       "states a digest that is not its document's")
        return
    # The document as the store keeps one: a list it would sort, a field that
    # is no list of names (AUD-183), a rule with a field it does not know or
    # an effect that is none, is refused there.
    why = _misshapen(doc, _POLICY_FORM, ("not_after",))
    for n, r in enumerate(doc["rules"] if not why else ()):
        why = why or _misshapen(r, _RULE_FORM)
        if not why and r["obligations"] and r["effect"] != "ALLOW":
            why = "obliges by a rule that allows nothing"
        if not why and any(r["rule_id"] == x["rule_id"]
                           for x in doc["rules"][:n]):
            why = "names two rules alike"
        if why:
            why = f"rule {r.get('rule_id')!r} {why}"
            break
    if why:
        _note(out, ev, f"policy {pid!r} version {doc.get('version')!r}: "
                       f"{why}")
        return
    owner = out.policy_owners.setdefault(pid, {"by": ev.actor,
                                               "withdrawn_seq": None})
    if owner["withdrawn_seq"] is not None:
        _note(out, ev, f"policy {pid!r} is republished after its withdrawal "
                       f"at seq {owner['withdrawn_seq']}")
        return
    versions = out.policies.setdefault(pid, [])
    version = doc["version"]
    last = versions[-1]["version"] if versions else 0
    if version != last + 1:
        # Versions run from 1, one by one, so that which of them governed a
        # point of the log has one answer. A version published twice, one
        # from before, which would answer for the range it was superseded
        # over, and one that skips another (AUD-216), each leave two.
        _note(out, ev, f"policy {pid!r} publishes version {version!r} after "
                       f"{last!r}; its versions run from 1, one by one")
        return
    if ev.actor != owner["by"]:
        # Restated, AUD-015: a policy's later versions are its owner's.
        _note(out, ev, f"{ev.actor!r} publishes version "
                       f"{doc.get('version')!r} of {pid!r}, which "
                       f"{owner['by']!r} published")
        return
    versions.append({"version": version, "digest": p.get("policy_digest"),
                     "effective_seq": ev.seq,
                     "not_after": doc.get("not_after"),
                     "rules": doc.get("rules") or []})


def _sub_policy_withdraw(ev, p: dict, out) -> None:
    """Restated, D-2026-148: a policy is withdrawn once, by its owner (the
    publisher of its first version), and only if it was published."""
    pid = p.get("policy_id")
    owner = out.policy_owners.get(pid)
    if owner is None:
        _note(out, ev, f"policy.withdraw names {pid!r}, which nothing "
                       "published")
    elif owner["withdrawn_seq"] is not None:
        _note(out, ev, f"policy {pid!r} is withdrawn again (first at seq "
                       f"{owner['withdrawn_seq']})")
    elif ev.actor != owner["by"]:
        _note(out, ev, f"{ev.actor!r} withdraws {pid!r}, which "
                       f"{owner['by']!r} published")
    else:
        owner["withdrawn_seq"] = ev.seq


#: What a recorded decision holds, and the request in it: every field its
#: writer writes, and no other (AUD-261).
_DECISION_FIELDS = frozenset({
    "allowed", "policy_id", "version", "policy_digest", "rule_id", "effect",
    "request", "reason", "obligations", "at_seq"})
_DECISION_REQUEST = frozenset({"action", "subject", "role", "resource",
                               "task_id", "attributes"})


def _sub_policy_decision(ev, p: dict, out) -> None:
    d = p.get("decision")
    if not isinstance(d, dict):
        _note(out, ev, "policy.decision carries no decision")
        return
    # A decision by its own digest, and with the request it answered
    # (AUD-187): the store refuses one whose stated digest is not its
    # content's, and one with no request, whose verdict cannot be re-derived.
    # This reader took both, and judged the second against an empty request.
    req = d.get("request")
    try:
        own = _sci_json_digest({k: v for k, v in d.items() if k != "at_seq"})
    except (TypeError, ValueError):
        own = None
    if p.get("decision_digest") != own:
        _note(out, ev, "a decision whose stated digest is not its content's")
    if not isinstance(req, dict):
        _note(out, ev, "a decision that records no request, so its verdict "
                       "cannot be re-derived")
    # Restated: a decision is taken under the version in force at its
    # position -- published, not withdrawn, not expired at the latest time
    # the history has reached (D-2026-168) -- and cites that version.
    pid = d.get("policy_id")
    versions = out.policies.get(pid) or []
    owner = out.policy_owners.get(pid) or {}
    expiry = versions[-1].get("not_after") if versions else None
    if not versions:
        _note(out, ev, f"a decision under {pid!r}, which nothing published")
    elif owner.get("withdrawn_seq") is not None:
        _note(out, ev, f"a decision under {pid!r}, withdrawn at seq "
                       f"{owner['withdrawn_seq']}")
    elif isinstance(expiry, (int, float)) and not isinstance(expiry, bool) \
            and out.latest_wall is not None and out.latest_wall > expiry:
        _note(out, ev, f"a decision under {pid!r}, expired at {expiry} "
                       f"(the history had reached {out.latest_wall})")
    elif d.get("policy_digest") != versions[-1].get("digest"):
        _note(out, ev, f"a decision citing a digest of {pid!r} other than "
                       "the version in force")
    elif isinstance(req, dict):
        want = _sub_policy_verdict(versions[-1].get("rules") or [], req)
        got = (d.get("allowed"), d.get("effect"), d.get("rule_id"),
               list(d.get("obligations") or []))
        if got != want:
            _note(out, ev, f"a decision the rules of {pid!r} do not give: "
                           f"recorded {got}, the rules give {want}")
        # and the rest of what it says, restated (AUD-261): the version it
        # was taken under, the deciding rule's reason or the words for none,
        # and no field its writer does not write.
        else:
            rule = next((r for r in versions[-1].get("rules") or []
                         if isinstance(r, dict)
                         and r.get("rule_id") == want[2]), None)
            why = "no rule matched; the default is deny" if rule is None \
                else rule.get("reason") or (
                    f"{'allowed' if want[0] else 'denied'} by rule {want[2]}")
            odd = sorted(
                {k for k in d if k not in _DECISION_FIELDS}
                | {k for k in _DECISION_FIELDS if k not in d}
                | {f"request.{k}" for k in set(req) ^ _DECISION_REQUEST}
                | ({"version"} if d.get("version")
                   != versions[-1].get("version") else set())
                | ({"reason"} if d.get("reason") != why else set())
                | ({"at_seq"} if d.get("at_seq") != -1 else set()))
            if odd:
                _note(out, ev, f"a decision under {pid!r} says in {odd} what "
                               "the rules do not")
    out.decisions[ev.seq] = {
        "allowed": d.get("allowed"), "policy_id": d.get("policy_id"),
        "policy_digest": d.get("policy_digest"), "actor": ev.actor,
        # A decision states who asked and for what in its request; read
        # from the decision's top level, both were always None (AUD-187).
        "subject": req.get("subject") if isinstance(req, dict) else None,
        "action": req.get("action") if isinstance(req, dict) else None,
    }


def _sub_policy_verdict(rules: list, req: dict) -> tuple:
    """``(allowed, effect, rule_id, obligations)`` for ``req``, restated
    (section 6.2): every field of a rule must hold, ``*`` holding of
    anything; a holding DENY overrides every ALLOW and the first DENY in
    document order decides; otherwise the first holding ALLOW decides, and
    the obligations are those of every holding ALLOW; with none holding,
    the answer is DENY, decided by no rule."""
    def holds(r) -> bool:
        return all("*" in (r.get(f) or ()) or req.get(k) in (r.get(f) or ())
                   for f, k in (("actions", "action"),
                                ("subjects", "subject"), ("roles", "role"),
                                ("resources", "resource")))
    held = [r for r in rules if isinstance(r, dict) and holds(r)]
    deny = next((r for r in held if r.get("effect") == "DENY"), None)
    if deny is not None:
        return (False, "DENY", deny.get("rule_id"), [])
    allow = [r for r in held if r.get("effect") == "ALLOW"]
    if allow:
        return (True, "ALLOW", allow[0].get("rule_id"),
                sorted({o for r in allow for o in r.get("obligations") or ()}))
    return (False, "DENY", None, [])


def _sub_capability_root(ev, p: dict, out) -> None:
    """Who may mint. Restated: the writer of the record IS the root.

    A record anointing a third party, or a second root after a first, is the
    forgery this reducer exists to notice independently of the ledger that
    would also notice it.
    """
    issuer = p.get("issuer")
    if not isinstance(issuer, str) or not issuer:
        _note(out, ev, "capability.root names no issuer")
        return
    if issuer != ev.actor:
        _note(out, ev, f"{ev.actor!r} anoints {issuer!r} as root issuer; "
                       "the root is whoever establishes it, and nominating "
                       "somebody else is a delegation wearing a root's name")
        return
    if out.root_issuer is not None and out.root_issuer != issuer:
        _note(out, ev, f"{issuer!r} claims root issuer, but "
                       f"{out.root_issuer!r} already holds it; a log with "
                       "two roots has no root")
        return
    out.root_issuer = issuer


def _sub_scope(scope) -> tuple | None:
    """A recorded grant's scope as the ledger reads it, or None where the
    ledger refuses it (AUD-178, AUD-179).

    Restated rather than imported, from ``capability._normalise_scope``: a
    non-empty list of non-empty strings, none absolute, none with a '..'
    component, each with something left once its empty and '.' components
    are dropped, as a path drops them; sorted and de-duplicated. tuple()
    had made a string's characters a scope, and with the rules unread an
    empty list, '.' and '..' were grants here and '/etc' covered etc/.
    """
    if not isinstance(scope, list) or not scope:
        return None
    out = set()
    for raw in scope:
        if not isinstance(raw, str) or not raw or raw.startswith("/"):
            return None
        parts = [x for x in raw.split("/") if x not in ("", ".")]
        if not parts or ".." in parts:
            return None
        out.add("/".join(parts))
    return tuple(sorted(out))


def _sub_covers(scope, rel: str) -> bool:
    """Does one of ``scope``'s prefixes cover ``rel``, by path components?

    Restated rather than imported. A string prefix test would say
    ``a/stage10x`` is under ``a/stage10``, and this reducer exists so that a
    mistake in the capability module is visible rather than shared.
    """
    if not isinstance(rel, str) or not rel or rel.startswith("/"):
        return False
    # An empty component and a '.' are dropped, as the read drops them:
    # "a/./b" is a/b to the reader that opens it, and was here a file nobody
    # had granted (AUD-217).
    target = tuple(x for x in rel.split("/") if x not in ("", "."))
    if ".." in target:
        return False
    for allowed in scope or ():
        if not isinstance(allowed, str):
            return False
        a = tuple(x for x in allowed.split("/") if x)
        if a and target[:len(a)] == a:
            return True
    return False


def _sub_attenuates(child: dict, parent: dict) -> str:
    """"" when ``child`` is no wider than ``parent``, else why it is wider."""
    if child.get("action") != parent.get("action"):
        return (f"delegation grants {child.get('action')!r} from a parent "
                f"granting {parent.get('action')!r}")
    if child.get("task_id") != parent.get("task_id"):
        return (f"delegation is for task {child.get('task_id')!r} from a "
                f"parent confined to {parent.get('task_id')!r}")
    if (child.get("tool_id") or "") != (parent.get("tool_id") or ""):
        return (f"delegation names tool {child.get('tool_id')!r}, its parent "
                f"names {parent.get('tool_id')!r}")
    outside = [x for x in (child.get("scope") or ())
               if not _sub_covers(parent.get("scope"), x)]
    if outside:
        return (f"delegation covers {sorted(outside)}, outside its parent's "
                f"scope {list(parent.get('scope') or ())}")
    pexp = parent.get("expires_after_seq")
    cexp = child.get("expires_after_seq")
    if pexp != -1:
        if cexp == -1 or (isinstance(cexp, int) and isinstance(pexp, int)
                          and cexp > pexp):
            return (f"delegation expires after {cexp}, its parent after "
                    f"{pexp}; a child cannot outlive its source")
    ciss, piss = child.get("issued_seq"), parent.get("issued_seq")
    if isinstance(ciss, int) and isinstance(piss, int) and ciss < piss:
        return (f"delegation is issued at {ciss}, before its parent at "
                f"{piss}")
    return ""


_CAPABILITY_ACTIONS = ("EXECUTE_TOOL", "WRITE_PATHS", "READ_PATHS")


def _sub_grant_unread(p: dict) -> str:
    """What the ledger refuses to read of a grant, restated, or ``""``. It
    passes over a field it does not know, and so does this."""
    for name in ("subject", "task_id"):
        if not _f_name(p.get(name)):
            return f"names no {name}"
    act = p.get("action")
    if not isinstance(act, str) or act not in _CAPABILITY_ACTIONS:
        return f"permits {act!r}, which is no action"
    if not isinstance(p.get("tool_id", ""), str):
        # None and 0 read as no tool (AUD-374).
        return f"names the tool {p['tool_id']!r:.80}, which is no name"
    if bool(p.get("tool_id", "")) != (act == "EXECUTE_TOOL"):
        return (f"permits {act} and names the tool {p.get('tool_id', '')!r}; "
                "a grant to run a tool names one, and no other does")
    start, end = p.get("issued_seq"), p.get("expires_after_seq", -1)
    if not _grant_int(start):
        return f"starts at {start!r}, which is no position"
    if end != -1 and (not _grant_int(end) or end < start):
        return f"runs to {end!r}, which is no end a grant has"
    up = p.get("parent_id", "")
    if up is not None and not isinstance(up, str) or \
            up == p.get("capability_id"):
        return f"is delegated from {up!r}"
    wall = p.get("issued_wall_time", 0.0)
    if not _sci_number(wall):
        return f"was issued at the time {wall!r}"
    return ""


def _sub_capability_issue(ev, p: dict, out) -> None:
    cid = p.get("capability_id")
    if not isinstance(cid, str) or not cid:
        _note(out, ev, "capability.issue names no capability_id")
        return
    why = _sub_grant_unread(p)
    if why:
        _note(out, ev, f"capability {cid!r} {why}")
        return
    issued = p.get("issued_seq")
    prior = out.capabilities.get(cid)
    # What two records of one grant must agree on: every term of it, the task
    # it is confined to among them, which was left out here, so that a grant
    # issued again for another task read as a retry (AUD-216).
    terms = {"subject": p["subject"], "action": p["action"],
             "task_id": p["task_id"], "tool_id": p.get("tool_id", ""),
             "scope": _sub_scope(p.get("scope")), "issued_seq": issued,
             "expires_after_seq": p.get("expires_after_seq", -1),
             "parent_id": p.get("parent_id") or ""}
    if prior is not None:
        if prior["terms"] == terms:
            return                          # a retried append of the same
        _note(out, ev, f"capability {cid!r} is issued twice with different "
                       "terms; two grants sharing an id cannot be told apart")
        return
    if issued != ev.seq:
        # WHERE a grant starts is the log's to say. One appended at seq 90
        # claiming seq 5 reads as authority in force for 5..89.
        _note(out, ev, f"capability {cid!r} claims issued_seq {issued!r} at "
                       f"seq {ev.seq}; it would predate its own record")
        return
    scope = _sub_scope(p.get("scope"))
    if scope is None:
        # The ledger refuses this scope, so no grant is read from it here
        # either (AUD-178, AUD-179).
        _note(out, ev, f"capability {cid!r}'s scope is not a list of "
                       "repository-relative path prefixes")
        return
    cap = {
        "capability_id": cid, "subject": p.get("subject"),
        "action": p.get("action"), "task_id": p.get("task_id"),
        "tool_id": p.get("tool_id"), "scope": scope,
        "issued_seq": issued,
        "expires_after_seq": p.get("expires_after_seq"),
        # Who minted it. Kept out of "terms" so the grant's identity does not
        # depend on who recorded it -- and kept at all so a revocation has
        # something to be checked against.
        "issued_by": ev.actor,
        "parent_id": p.get("parent_id") or "",
        "revoked_seq": None,
        "terms": terms,
    }
    # MAY THIS ACTOR MINT? Restated from the same three cases the ledger
    # applies, and reached without asking it. A grant nobody was authorized
    # to create is not recorded here at all, so a divergence between the two
    # readers shows up as a missing capability rather than as agreement.
    if out.root_issuer is None:
        _note(out, ev, f"capability {cid!r} is minted with no root issuer "
                       "established; authority answering to nobody")
        return
    parent_id = cap["parent_id"]
    if parent_id:
        parent = out.capabilities.get(parent_id)
        if parent is None:
            _note(out, ev, f"capability {cid!r} is delegated from "
                           f"{parent_id!r}, which this log has not issued")
            return
        if ev.actor != parent.get("subject"):
            _note(out, ev, f"{ev.actor!r} delegated {parent_id!r}, granted to "
                           f"{parent.get('subject')!r}; delegating a grant "
                           "you do not hold is minting")
            return
        why = _sub_attenuates(cap, parent)
        if why:
            _note(out, ev, why)
            return
    elif ev.actor != out.root_issuer:
        _note(out, ev, f"{ev.actor!r} minted {cid!r}; the root issuer is "
                       f"{out.root_issuer!r}")
        return
    out.capabilities[cid] = cap


def _sub_capability_revoke(ev, p: dict, out) -> None:
    """Withdraw a grant, checking who is entitled to.

    The mint side of this reader has always asked whether the actor could
    create the grant. Nothing asked whether it could destroy one, so an
    arbitrary actor could revoke authority the root issued and this reader
    reported no finding.
    """
    cid = p.get("capability_id")
    cur = out.capabilities.get(cid)
    if cur is None:
        _note(out, ev, f"revoke for unknown capability {cid!r}")
        return
    if ev.actor != cur.get("issued_by") and ev.actor != out.root_issuer:
        _note(out, ev, f"{ev.actor!r} revokes {cid!r}, granted by "
                       f"{cur.get('issued_by')!r}; a grant is withdrawn by "
                       f"whoever made it or by the root issuer "
                       f"({out.root_issuer!r})")
        return
    if cur["revoked_seq"] is None:
        cur["revoked_seq"] = ev.seq


def _not_spoken_for(ev, p: dict, out, grants: dict,
                    delegations: dict) -> bool:
    """Whether somebody else than itself, the bootstrap or an active human
    says who a party is that the role registry names, or that it has left:
    restated (AUD-345), and a finding. The registry names a party from where
    its first grant begins, or a delegation to it was made."""
    ident = p.get("identity") if ev.action == "agent.register" else p
    iid = ident.get("instance_id") if isinstance(ident, dict) else None
    if ev.actor in (iid, _BOOTSTRAP) or not (any(
            g["principal"] == iid and g["valid_from_seq"] <= ev.seq
            for g in grants.values()) or any(
            d["principal"] == iid and d["seq"] < ev.seq
            for d in delegations.values())):
        return False
    if out.agents.get(ev.actor, {}).get("kind") == "HUMAN":
        return False                 # and whether active is asked with others
    _note(out, ev, f"{ev.actor!r} says of {iid!r}, whom the role registry "
                   "names, who it is or that it has left: that is its own to "
                   "say, or an active human's; not applied")
    return True


def _sub_agent_register(ev, p: dict, out) -> None:
    ident = p.get("identity")
    if not isinstance(ident, dict):
        _note(out, ev, "agent.register carries no identity")
        return
    iid = ident.get("instance_id")
    if not isinstance(iid, str) or not iid:
        _note(out, ev, "agent.register names no instance_id")
        return
    if iid in out.agents:
        _note(out, ev, f"instance {iid!r} registered twice")
        return
    why = _misshapen(ident, _IDENTITY_FORM,
                     ("registered_by", "registered_seq", "retired_seq"))
    if why:
        _note(out, ev, f"instance {iid!r}'s identity {why}")
        return
    said = ident.get("registered_by")
    if said and said != ev.actor:
        _note(out, ev, f"instance {iid!r} says it was registered by "
                       f"{said!r} and was registered by {ev.actor!r}")
        return
    for a, b in _ROLES_APART:
        if a in ident["roles"] and b in ident["roles"]:
            _note(out, ev, f"instance {iid!r} is registered as both {a} and "
                           f"{b}; whoever holds the second could not have "
                           "said no to the first")
            return
    kind = ident.get("kind")
    by = ev.actor
    registrar = out.agents.get(by)
    gone = _sub_gone(out, by)
    if gone and by != _BOOTSTRAP:
        _note(out, ev, f"{by!r} registers {iid!r}, and {gone}")
        return
    if kind == "HUMAN" and by != _BOOTSTRAP:
        # A HUMAN is admitted by the out-of-band bootstrap or by a human the
        # log holds and has not retired: the directory's rule, restated. An
        # agent that can mint a HUMAN is one step from answering its own
        # escalation, which is both halves of the human gate at once.
        if registrar is not None and registrar.get("kind") != "HUMAN":
            _note(out, ev, f"{by!r} is not HUMAN and registers {iid!r} as "
                           "HUMAN")
            return
        # And neither is a name the log never admitted: this reader took one,
        # and the human it minted answered escalations here while the
        # directory refused the history.
        if registrar is None:
            _note(out, ev, f"{by!r} registers {iid!r} as HUMAN and is no "
                           "principal this log admitted; a human is admitted "
                           "by the bootstrap or by an active human")
            return
    out.agents[iid] = {
        "instance_id": iid, "agent_id": ident.get("agent_id"),
        "kind": kind, "roles": tuple(sorted(ident.get("roles") or ())),
        "registered_by": by, "registered_seq": ev.seq, "retired_seq": None,
    }


def _sub_agent_retire(ev, p: dict, out) -> None:
    """Remove a principal, checking who is entitled to.

    Admission was checked here -- a non-human registering a human is a
    finding. Removal was not checked at all, so anything could retire
    anybody, including every human in the log. Admission and removal are
    the same authority reached from two directions, and only one of them
    was guarded.
    """
    iid = p.get("instance_id")
    cur = out.agents.get(iid)
    if cur is None:
        _note(out, ev, f"retire for unknown instance {iid!r}")
        return
    by = ev.actor
    if cur["retired_seq"] is not None:
        _note(out, ev, f"{iid!r} is retired again, and left at seq "
                       f"{cur['retired_seq']}; a party leaves once")
        return
    gone = _sub_gone(out, by)
    if gone and by != _BOOTSTRAP:
        _note(out, ev, f"{by!r} retires {iid!r}, and {gone}")
        return
    actor = out.agents.get(by)
    live_human = actor is not None and actor.get("kind") == "HUMAN"
    if by != _BOOTSTRAP and by != iid:
        if cur.get("kind") == "HUMAN" and not live_human:
            _note(out, ev, f"{by!r} retires the HUMAN {iid!r} and is not an "
                           "active human itself; subtracting people is how "
                           "the set the human gate draws from is emptied")
            return
        if cur.get("registered_by") != by and not live_human:
            _note(out, ev, f"{by!r} retires {iid!r}, admitted by "
                           f"{cur.get('registered_by')!r}; a principal is "
                           "retired by whoever admitted it, by itself, or "
                           "by an active human")
            return
    cur["retired_seq"] = ev.seq


def _sub_escalation(ev, p: dict, out) -> None:
    """Open a question for a human, in this reader's own words.

    WHY THIS EXISTS. The mutation campaign was described as covering "the
    second reader for every subsystem" while escalations had no independent
    reconstruction at all. Those two cannot both be true, and the honest
    resolutions are to build the reader or to weaken the claim. This is the
    reader.

    It shares no code with AgentDirectory. Every rule below is restated from
    plain dictionaries, which is the whole value: two implementations can
    still share a misunderstanding, and one implementation cannot disagree
    with itself.
    """
    esc = p.get("escalation")
    if not isinstance(esc, dict):
        _note(out, ev, "agent.escalation carries no escalation")
        return
    eid = esc.get("escalation_id")
    if not isinstance(eid, str) or not eid:
        _note(out, ev, "agent.escalation names no escalation_id")
        return
    if eid in out.escalations:
        _note(out, ev, f"escalation {eid!r} raised twice; the second record "
                       "would replace a question somebody may already have "
                       "answered")
        return
    # WHO RAISED IT IS THE EVENT'S ACTOR. The raiser may not answer their own
    # escalation, so a forged raiser is not only false attribution -- it is a
    # way to stop the named party answering.
    if esc.get("raised_by") != ev.actor:
        _note(out, ev, f"escalation {eid!r} says it was raised by "
                       f"{esc.get('raised_by')!r} and was appended by "
                       f"{ev.actor!r}; a question is attributed to whoever "
                       "asked it")
        return
    state = esc.get("state")
    if state != _ESC_OPEN:
        # An escalation is a question. One born ANSWERED was never asked,
        # and carries a decision nobody is recorded as having made.
        _note(out, ev, f"escalation {eid!r} is raised directly in "
                       f"{state!r}; raising a question is not answering it")
        return
    options = esc.get("options")
    if not isinstance(options, (list, tuple)):
        _note(out, ev, f"escalation {eid!r} offers {type(options).__name__} "
                       "rather than a list of options")
        return
    if not all(isinstance(o, str) and o for o in options):
        # Restated with the primary (AUD-181): an option is a name.
        _note(out, ev, f"escalation {eid!r} offers an option that is not a "
                       "non-empty string")
        return
    if len(set(options)) < _ESC_MIN_OPTIONS:
        _note(out, ev, f"escalation {eid!r} offers "
                       f"{len(set(options))} distinct option(s); an answer "
                       "that cannot be checked against what was asked is a "
                       "conversation, not a decision")
        return
    if not isinstance(esc.get("question"), str) or \
            not esc["question"].strip():
        _note(out, ev, f"escalation {eid!r} asks nothing")
        return
    if esc.get("answer") is not None or esc.get("answered_by") is not None \
            or esc.get("answer_reason") or esc.get("answered_seq", -1) != -1:
        _note(out, ev, f"escalation {eid!r} is raised already carrying an "
                       "answer")
        return
    strange = sorted(map(str, set(esc) - _ESCALATION_FIELDS))
    if strange or "task_id" not in esc:
        _note(out, ev, f"escalation {eid!r} " + (
            f"carries {strange[0]!r}, a field its writer does not write"
            if strange else "names no task"))
        return
    if ev.actor not in out.agents:
        # Restated with the primary (AUD-201): escalate() asks the directory
        # for the raiser, and this reader took a question from anybody.
        _note(out, ev, f"escalation {eid!r} is raised by {ev.actor!r}, "
                       "which this log never registered")
        return
    gone = _sub_gone(out, ev.actor)
    if gone:
        _note(out, ev, f"escalation {eid!r} is raised, and {gone}")
        return
    out.escalations[eid] = {
        "escalation_id": eid, "task_id": esc.get("task_id"),
        "raised_by": ev.actor, "state": _ESC_OPEN,
        "options": tuple(options), "answer": None, "answered_by": None,
        "raised_seq": ev.seq, "answered_seq": None,
    }


def _sub_escalation_answer(ev, p: dict, out) -> None:
    """Answer or withdraw, checking who is entitled to which."""
    eid = p.get("escalation_id")
    cur = out.escalations.get(eid)
    if cur is None:
        _note(out, ev, f"answer for escalation {eid!r}, which this history "
                       "never opened")
        return
    if cur["state"] != _ESC_OPEN:
        _note(out, ev, f"escalation {eid!r} is {cur['state']!r}; deciding it "
                       "again would rewrite a decision already recorded")
        return
    dst = p.get("state")
    if dst not in _ESC_TERMINAL:
        _note(out, ev, f"escalation {eid!r} is moved to {dst!r}, which is "
                       "neither answered nor withdrawn")
        return

    if dst == "WITHDRAWN":
        # A withdrawal is a different act from an answer: the ASKER says they
        # no longer need the decision, and no human is claimed to have made
        # one. Only the asker may do it -- otherwise a third party can retire
        # a question somebody was waiting on.
        if ev.actor != cur["raised_by"]:
            _note(out, ev, f"escalation {eid!r} was raised by "
                           f"{cur['raised_by']!r} and {ev.actor!r} withdraws "
                           "it; retiring somebody else's question is not "
                           "theirs to do")
            return
        gone = _sub_gone(out, ev.actor)
        if gone:
            _note(out, ev, f"escalation {eid!r} is withdrawn, and {gone}")
            return
        cur["state"] = "WITHDRAWN"
        cur["answered_seq"] = ev.seq
        return

    answered_by = p.get("answered_by")
    # The payload names the decider; the header names the writer. Every check
    # below interrogates `answered_by`, so without this they all pass on a
    # borrowed name.
    if answered_by != ev.actor:
        _note(out, ev, f"escalation {eid!r} names {answered_by!r} as its "
                       f"answerer and was appended by {ev.actor!r}; an agent "
                       "that can write a person's name can sign their "
                       "decision")
        return
    ident = out.agents.get(answered_by)
    if ident is None:
        _note(out, ev, f"{answered_by!r} answered escalation {eid!r} and is "
                       "not a registered principal")
        return
    if ident.get("retired_seq") is not None:
        _note(out, ev, f"{answered_by!r} was retired after seq "
                       f"{ident['retired_seq']} and may not answer "
                       f"{eid!r}; a principal that has left cannot be the "
                       "person a decision is attributed to")
        return
    if ident.get("kind") != "HUMAN":
        # The strongest claim the directory makes, restated independently:
        # an escalation exists because the decision was not the agent's to
        # make, and no arrangement of roles substitutes for a person.
        _note(out, ev, f"{answered_by!r} is a {ident.get('kind')!r} "
                       f"principal and may not answer {eid!r}; holding a "
                       "role does not change what kind of thing is deciding")
        return
    if answered_by == cur["raised_by"]:
        _note(out, ev, f"{answered_by!r} raised escalation {eid!r} and may "
                       "not also answer it")
        return
    if p.get("answer") not in cur["options"]:
        _note(out, ev, f"answer {p.get('answer')!r} to {eid!r} is not one of "
                       f"{list(cur['options'])}")
        return
    cur["state"] = "ANSWERED"
    cur["answer"] = p.get("answer")
    cur["answered_by"] = answered_by
    cur["answered_seq"] = ev.seq


def _sub_checkpoint(ev, p: dict, out, prev) -> None:
    """Replay one checkpoint anchor: a claim about a projection's state.

    WHY A SNAPSHOT NEEDS A RECORD AT ALL

    A checkpoint file says "the state at seq K is blob D", and the checkpoint
    module is explicit that nothing authenticates the file: its self-hash is
    recomputable by whoever can write it. So the file alone could name any
    blob, and a rewritten one restored a forged projection while the log went
    on verifying perfectly -- because the forgery was never in the log.

    Putting the claim in the log puts it under the hash chain. This reader is
    the part that reads it back without asking the store what it meant.

    WHAT IS CHECKED WHERE

    Here the form, and the place: an anchor names the position directly
    before its own, and the hash of the record there. So one position has one
    anchor, and is not given two states. What it says of the state is held to
    the state by the replay that has it (:func:`_anchor_said`), given the
    evidence that holds the snapshot.
    """
    through = p.get("through_seq")
    if not isinstance(through, int) or isinstance(through, bool):
        _note(out, ev, "checkpoint anchor names no through_seq this reader "
                       "can read")
        return
    if through >= ev.seq:
        # The snapshot cannot contain the record announcing it, so a claim
        # at or after its own position describes a projection that did not
        # exist when it was written.
        _note(out, ev, f"checkpoint anchor at seq {ev.seq} claims the state "
                       f"through seq {through}; a snapshot cannot cover the "
                       "record that announces it")
        return

    dg = p.get("state_digest")
    if not _is_digest(dg):
        _note(out, ev, f"checkpoint anchor for seq {through} names its "
                       f"snapshot as {dg!r}; a snapshot is cited by digest "
                       "or it is not cited")
        return
    hh = p.get("head_hash")
    if not _is_digest(hh):
        _note(out, ev, f"checkpoint anchor for seq {through} names head hash "
                       f"{hh!r}, which is not a digest")
        return

    if prev[0] != through:
        _note(out, ev, f"checkpoint anchor for seq {through} stands directly "
                       f"after seq {prev[0]}; whoever takes a snapshot "
                       "anchors it before anything else is written")
        return
    if prev[1] != hh:
        _note(out, ev, f"checkpoint anchor for seq {through} names head "
                       f"hash {hh[:12]} and the record there hashes to "
                       f"{str(prev[1])[:12]}; the claim is about a "
                       "history this log does not have")
        return

    out.checkpoints[through] = {
        "through_seq": through, "state_digest": dg, "head_hash": hh,
        "recorded_by": ev.actor, "at_seq": ev.seq,
    }


def _sub_claim(ev, p: dict, out) -> None:
    """Replay one claim, and ask whether whoever made it could have.

    WHY A CLAIM NEEDS A SECOND READER AT ALL

    A claim is not a state change, and for a long time that was treated as
    the same thing as not being authority. It is the INPUT to conflict
    resolution: quorum counts claims, PREFER_ROLE selects among them by
    role, and REQUIRE_HUMAN decides that a disagreement is not an agent's to
    settle. So a claim attributable to anyone, or made in a role its author
    does not hold, is a way to manufacture a quorum or to invent the
    disagreement that sends a decision to a person -- or to suppress one.

    Every rule below is restated in this module's own terms, from the event
    header and the identities THIS replay admitted, never from the payload's
    own account of who made it.
    """
    cid = p.get("claim_id")
    if not isinstance(cid, str) or not cid:
        _note(out, ev, "claim names no claim_id")
        return
    if cid in out.claims:
        _note(out, ev, f"claim {cid!r} recorded twice; the second would "
                       "replace an assertion somebody may already have "
                       "counted")
        return

    for name in ("task_id", "subject"):
        if not isinstance(p.get(name), str):
            _note(out, ev, f"claim {cid!r} has {name} {p.get(name)!r:.80}; "
                           "a claim is about something, in a task")
            return

    by = p.get("by_instance")
    if by != ev.actor:
        _note(out, ev, f"claim {cid!r} says it was made by {by!r} and was "
                       f"appended by {ev.actor!r}; a claim is attributed to "
                       "the instance that recorded it")
        return

    role = p.get("role")
    if role not in _AGENT_ROLES:
        _note(out, ev, f"claim {cid!r} is made in role {role!r}, which is "
                       "not a role this reader knows")
        return

    ident = out.agents.get(ev.actor)
    if ident is None:
        _note(out, ev, f"{ev.actor!r} makes claim {cid!r} and is not a "
                       "registered principal")
        return
    retired = ident.get("retired_seq")
    if retired is not None and ev.seq >= retired:
        _note(out, ev, f"{ev.actor!r} was retired after seq {retired} and "
                       f"makes claim {cid!r} at seq {ev.seq}; a party that "
                       "has left does not get one more opinion")
        return
    if role not in (ident.get("roles") or ()):
        _note(out, ev, f"{ev.actor!r} holds "
                       f"{list(ident.get('roles') or ())} and claims "
                       f"{cid!r} as {role!r}; a role nobody granted is a "
                       "role conflict resolution would weigh anyway")
        return

    if not _is_digest(p.get("value_digest")):
        _note(out, ev, f"claim {cid!r} names its value as "
                       f"{p.get('value_digest')!r}; a claim carries a digest "
                       "so two of them can be compared without comparing "
                       "prose, and one that does not can never disagree "
                       "with anything")
        return

    out.claims[cid] = {
        "claim_id": cid, "task_id": p.get("task_id"),
        "subject": p.get("subject"), "value_digest": p.get("value_digest"),
        "by_instance": ev.actor, "role": role, "claimed_seq": ev.seq,
    }


#: What an authorization says is undone, and with what, restated. The record
#: of the undo repeats it (AUD-322).
_UNDO = ("compensated_tool", "compensating_tool", "contract_digest")


def _sub_compensation(ev, p: dict, out) -> None:
    """Replay one compensation, and hold it to what authorized it.

    A compensation does not move the task and is not folded into one here
    either: "was compensated" and "did not happen" must not become the same
    answer. What it carries is ``answered_by`` -- a copy of the escalation's
    answerer, so an auditor can see who authorized destroying something
    without joining two tables.

    A convenience nothing checks is a field a forged record sets freely, and
    it names a PERSON: it is compared with the escalation it cites, and one
    citing an escalation nobody raised is a finding. So is one of other tools
    than were authorized, one that ended as no run does, and one that another
    than whoever was authorized wrote (AUD-322).
    """
    tid = p.get("task_id")
    eid = p.get("authorized_by_escalation")
    named = p.get("answered_by")
    record = {
        "task_id": tid, "compensating_tool": p.get("compensating_tool"),
        "compensated_tool": p.get("compensated_tool"),
        "authorized_by_escalation": eid, "answered_by": named,
        "outcome": p.get("outcome"), "at_seq": ev.seq,
        # None: a record made before an undo's was asked for (AUD-360)
        "undeclared_writes": p.get("undeclared_writes"),
    }
    out.compensations.setdefault(tid, []).append(record)

    granted = out.compensation_authorizations.get(eid) if eid else None
    if granted is None or granted["authorized_seq"] != \
            p.get("authorization_seq") or granted["task_id"] != tid:
        _note(out, ev, f"compensation of {tid!r} cites authorization "
                       f"{p.get('authorization_seq')!r} of escalation "
                       f"{eid!r}, which this log does not hold; an undo is "
                       "recorded against the authorization it ran under")
    elif granted["ran_seq"] is not None:
        _note(out, ev, f"the outcome of the compensation authorized at seq "
                       f"{granted['authorized_seq']} was already recorded, "
                       f"at seq {granted['ran_seq']}")
    else:
        granted["ran_seq"] = ev.seq
        other = [k for k in _UNDO if p.get(k) != granted[k]]
        if ev.actor != granted["by"]:
            other.append("actor")
        status = p.get("exit_status")
        if not isinstance(p.get("outcome"), str) or \
                p["outcome"] not in _RUN_ENDS:
            other.append("outcome")
        elif p["outcome"] == "COMPLETED" and \
                (type(status) is not int or status != 0):
            other.append("exit_status")              # AUD-391
        if other:
            _note(out, ev, f"the undo of {tid!r} is recorded with another "
                           f"{' and another '.join(other)} than it was "
                           f"authorized with at seq "
                           f"{granted['authorized_seq']}, or than a run has")

    if not eid:
        _note(out, ev, f"compensation of {tid!r} names no escalation; an "
                       "undo nobody authorized is an undo that authorized "
                       "itself")
        return
    esc = out.escalations.get(eid)
    if esc is None:
        _note(out, ev, f"compensation of {tid!r} cites escalation {eid!r}, "
                       "which this log never carried")
        return
    if esc.get("state") != "ANSWERED":
        _note(out, ev, f"compensation of {tid!r} cites escalation {eid!r}, "
                       f"which is {esc.get('state')!r}; a question nobody "
                       "answered authorizes nothing")
        return
    if named != esc.get("answered_by"):
        _note(out, ev, f"compensation of {tid!r} says escalation {eid!r} was "
                       f"answered by {named!r}; that escalation was answered "
                       f"by {esc.get('answered_by')!r}. A record naming who "
                       "authorized an undo may repeat the escalation and may "
                       "not disagree with it")


def _sub_compensation_authorize(ev, p: dict, out) -> None:
    """One answer, one undo (D-2026-156), restated from the log alone.

    The primary refuses a second authorization citing one escalation. Here
    it is a finding, and so is an authorization citing an escalation that
    was not answered COMPENSATE about this task: the answer is the
    authority, and the record that consumes it must be able to point at it.
    """
    tid = p.get("task_id")
    eid = p.get("authorized_by_escalation")
    if not eid:
        _note(out, ev, f"compensation authorization for {tid!r} names no "
                       "escalation")
        return
    prior = out.compensation_authorizations.get(eid)
    if prior is not None:
        _note(out, ev, f"escalation {eid!r} already authorized a "
                       f"compensation, at seq {prior['authorized_seq']}; one "
                       "answer authorizes one undo")
        return
    esc = out.escalations.get(eid)
    if esc is None or esc.get("state") != "ANSWERED" or \
            esc.get("answer") != "COMPENSATE" or \
            esc.get("task_id") != tid:
        _note(out, ev, f"compensation of {tid!r} is authorized by "
                       f"escalation {eid!r}, which this log does not hold "
                       "answered COMPENSATE about that task")
    elif p.get("answered_by") != esc.get("answered_by"):
        _note(out, ev, f"compensation authorization for {tid!r} says "
                       f"{eid!r} was answered by {p.get('answered_by')!r}; "
                       f"it was answered by {esc.get('answered_by')!r}")
    runs = out.task_tools.get(tid)
    if runs is None or p.get("compensated_tool") != runs or \
            not _f_name(p.get("compensating_tool")) or \
            not _is_digest(p.get("contract_digest")):
        _note(out, ev, f"compensation authorization for {tid!r}, which runs "
                       f"{runs!r}, is of {p.get('compensated_tool')!r} by "
                       f"{p.get('compensating_tool')!r}; it names the task's "
                       "tool and, by its contract, the one that undoes it")
    out.compensation_authorizations[eid] = {
        "task_id": tid, "authorized_seq": ev.seq, "ran_seq": None,
        "by": ev.actor, **{k: p.get(k) for k in _UNDO}}


#: The most text one entry holds, and all the current ones together. Restated
#: rather than imported (AUD-262).
_MEMORY_MAX_ENTRY = 16 * 1024
_MEMORY_MAX_LIVE = 4 * 1024 * 1024


def _sub_memory_write(ev, p: dict, out) -> None:
    entry = p.get("entry")
    if not isinstance(entry, dict):
        _note(out, ev, "memory.write carries no entry; a record this reader "
                       "cannot read is refused rather than projected")
        return
    mid = entry.get("memory_id")
    if not isinstance(mid, str) or not mid:
        _note(out, ev, "memory.write names no memory_id")
        return
    if mid in out.memory:
        _note(out, ev, f"memory {mid!r} written twice")
        return
    if entry.get("author") != ev.actor:
        _note(out, ev, f"memory {mid!r} names author {entry.get('author')!r} "
                       f"but was appended by {ev.actor!r}")
        return
    status = entry.get("status", "ACTIVE")
    if not isinstance(status, (str, type(None))):
        # AUD-045: a list here raised a raw TypeError, unhashable, from a
        # reader that notes what it cannot read and never raises.
        _note(out, ev, f"memory {mid!r} is written with a status that is "
                       f"{type(status).__name__}, not a status")
        return
    if status not in _MEMORY_EDGES:
        _note(out, ev, f"memory {mid!r} is written with unknown status "
                       f"{status!r}")
        return
    # AUD-043. A status is derived from events, never asserted: an entry is
    # written ACTIVE and names no replacement of itself.
    if status != "ACTIVE" or entry.get("superseded_by") is not None:
        _note(out, ev, f"memory {mid!r} is written as {status}, superseded "
                       f"by {entry.get('superseded_by')!r}; an entry is "
                       "written ACTIVE")
        return
    # AUD-045. A record the store cannot use is refused when it is read:
    # each field holds what an entry holds.
    why = _memory_field_types(entry)
    if why:
        _note(out, ev, f"memory {mid!r}: {why}")
        return
    # AUD-262. What the store's writer refuses, restated: an entry with
    # nothing in it, one over its bound, one that would put what is live over
    # the bound on all of it, and a summary of what is not there.
    try:
        size = len(entry["text"].encode("utf-8"))
    except UnicodeEncodeError:              # a lone surrogate (AUD-350)
        _note(out, ev, f"memory {mid!r} is not text that UTF-8 holds; its "
                       "store writes no such entry")
        return
    absent = [m for m in entry.get("summarizes") or () if m not in out.memory]
    if not entry["text"].strip() or size > _MEMORY_MAX_ENTRY \
            or out.memory_live + size > _MEMORY_MAX_LIVE or absent:
        _note(out, ev, f"memory {mid!r} holds {size} bytes of text beside "
                       f"{out.memory_live} live, and summarizes {absent} that "
                       "this log does not hold; its store writes no such "
                       "entry")
        return
    rests_on = list(entry.get("derived_from") or ()) + list(
        entry.get("summarizes") or ())
    new = {"memory_id": mid, "author": ev.actor, "status": status,
           "written_seq": ev.seq, "rests_on": rests_on, "bytes": size}
    # Born STALE when it rests on an invalidated source, directly or through
    # the entries it summarizes or derives from (AUD-089), restated from the
    # memory store's rule.
    out.memory_live += size
    out.memory[mid] = new
    if _memory_rests_on_invalidated(out, new):
        _memory_withdrawn(out)


def _memory_field_types(entry: dict) -> str:
    """Why an entry record's fields do not hold what an entry holds, or ''.
    Restated from the memory store's own check, not imported (AUD-045)."""
    for name in entry:
        if name not in _MEMORY_FIELDS:
            return f"it carries {name!r}, a field its writer does not write"
    if "text" not in entry:
        return "it has no text"
    for name in ("text", "author", "confidence", "status_reason"):
        if name in entry and not isinstance(entry[name], str):
            return f"its {name} is {type(entry[name]).__name__}, not str"
    for name in ("derived_from", "summarizes"):
        v = entry.get(name, [])
        if not isinstance(v, (list, tuple)) or not all(
                isinstance(x, str) for x in v):
            return f"its {name} is not a list of str"
    for name in ("created_seq", "updated_seq"):
        if name in entry and (isinstance(entry[name], bool)
                              or not isinstance(entry[name], int)):
            return f"its {name} is {type(entry[name]).__name__}, not int"
    return ""


def _memory_rests_on_invalidated(out, cur: dict, also=None) -> bool:
    """Whether a memory derives from an invalidated source, directly or
    through the entries it summarizes or derives from (AUD-043)."""
    seen: set = set()
    frontier = [cur]
    while frontier:
        e = frontier.pop()
        if e["memory_id"] in seen:
            continue
        seen.add(e["memory_id"])
        for ref in e.get("rests_on", ()):
            if ref in out.memory_invalidated or ref == also:
                return True
            if ref in out.memory:
                frontier.append(out.memory[ref])
    return False


def _memory_withdrawn(out) -> None:
    """Whatever rests on an invalidated source is current no longer, where
    the record that makes it so is read, and with no record of its own
    (AUD-382): each entry is asked, whatever its store went on to write."""
    for cur in out.memory.values():
        if cur["status"] == "ACTIVE" and \
                _memory_rests_on_invalidated(out, cur):
            cur["status"] = "STALE"
            out.memory_live -= cur["bytes"]


def _sub_memory_invalidate(ev, p: dict, out) -> None:
    """AUD-044: a source invalidated, whether or not anything rests on it."""
    src, reason = p.get("source"), p.get("reason", "")
    if not isinstance(src, str) or not src or not isinstance(reason, str):
        _note(out, ev, f"memory.invalidate names source {src!r} with reason "
                       f"{reason!r}; not applied")
        return
    out.memory_invalidated.add(src)
    _memory_withdrawn(out)


#: Where a memory's status may move, and which moves are its author's alone.
#: RESTATED from the memory store's rules rather than imported: this reader
#: imports no reducer, and a second opinion that called the first one's code
#: would be the first opinion twice (D-2026-158, finding M-2).
_MEMORY_EDGES = {
    "ACTIVE": frozenset({"STALE", "SUPERSEDED", "RETRACTED"}),
    "STALE": frozenset({"SUPERSEDED", "RETRACTED"}),
    "SUPERSEDED": frozenset({"RETRACTED"}),
    "RETRACTED": frozenset(),
}
_MEMORY_AUTHORS_OWN = frozenset({"RETRACTED", "SUPERSEDED"})


def _sub_memory_status(ev, p: dict, out) -> None:
    mid = p.get("memory_id")
    if not isinstance(mid, str):
        # AUD-045: a list here raised a raw TypeError, unhashable.
        _note(out, ev, f"status change for unknown memory {mid!r}")
        return
    cur = out.memory.get(mid)
    if cur is None:
        _note(out, ev, f"status change for unknown memory {mid!r}")
        return
    new = p.get("status")
    if not isinstance(new, (str, type(None))):
        # AUD-045, as in the write above.
        _note(out, ev, f"memory {mid!r} is moved to a status that is "
                       f"{type(new).__name__}, not a status")
        return
    if cur["status"] == "RETRACTED" and new != "RETRACTED":
        # A withdrawn note that can be un-withdrawn is a note whose author
        # never really withdrew it.
        _note(out, ev, f"memory {mid!r} is un-retracted to {new!r}")
        return
    # M-2. Only un-retraction was refused here, so this reader took a
    # retraction or a supersession by somebody other than the author, a
    # STALE note made ACTIVE again, and a status no store has -- each of
    # which the primary refuses -- and reported the result as the memory's
    # state, with no anomaly.
    if new not in _MEMORY_EDGES:
        _note(out, ev, f"memory {mid!r} is moved to unknown status {new!r}")
        return
    if new != cur["status"] and new not in _MEMORY_EDGES[cur["status"]]:
        _note(out, ev, f"memory {mid!r} may not move from {cur['status']} "
                       f"to {new}")
        return
    if new in _MEMORY_AUTHORS_OWN and ev.actor != cur["author"]:
        _note(out, ev, f"{ev.actor!r} moves memory {mid!r} to {new}; it was "
                       f"written by {cur['author']!r}, and withdrawing or "
                       "replacing a statement is its author's alone")
        return
    if not isinstance(p.get("reason", ""), str):
        _note(out, ev, f"the move of memory {mid!r} gives a reason that is "
                       "not a str")
        return
    # AUD-043. Only its author's SUPERSEDED move names what replaces an
    # entry, and an entry goes STALE only on a source it rests on having
    # been invalidated. Restated from the memory store's rules.
    sup = p.get("superseded_by")
    if sup is not None and (new != "SUPERSEDED" or not isinstance(sup, str)
                            or sup not in out.memory):
        _note(out, ev, f"the move of memory {mid!r} to {new} names {sup!r} "
                       "as its replacement; only its author's SUPERSEDED "
                       "move names one, and one this log holds")
        return
    src = p.get("invalidated_source")
    if src and (new != "STALE" or not isinstance(src, str)):
        _note(out, ev, f"the move of memory {mid!r} to {new} carries "
                       f"invalidated source {src!r}; only a STALE move does")
        return
    if new == "STALE" and not _memory_rests_on_invalidated(
            out, cur, also=src or None):
        _note(out, ev, f"memory {mid!r} is moved to STALE by {ev.actor!r}, "
                       "and nothing it rests on has been invalidated")
        return
    if src:
        out.memory_invalidated.add(src)
        _memory_withdrawn(out)
    if cur["status"] == "ACTIVE" and new != "ACTIVE":
        out.memory_live -= cur["bytes"]
    cur["status"] = new


#: A grant's fields, and the values its store takes, restated from
#: agent_substrate.netauth and agent_substrate.secrets (AUD-107). A store
#: holds a record to the form its issue() writes, byte for byte, so this
#: reader asks the same: a body exactly as its store would write it, its
#: types JSON's own -- a list, a bool, an int that is no bool.
_GRANT_FIELDS = {
    "network": frozenset({
        "grant_id", "subject", "task_id", "tool_id", "schemes", "hosts",
        "ports", "methods", "paths", "address_classes", "addresses",
        "allow_unpinned_addresses", "issued_seq", "expires_after_seq",
        "direction"}),
    "secret": frozenset({
        "grant_id", "subject", "task_id", "tool_id", "secret_id",
        "purposes", "issued_seq", "expires_after_seq"}),
}
_GRANT_SCHEMES = frozenset({"http", "https"})
_GRANT_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "POST", "PUT",
                            "PATCH", "DELETE"})
_GRANT_CLASSES = frozenset({"PUBLIC", "LOOPBACK", "PRIVATE", "SPECIAL"})
_GRANT_HEX = frozenset("0123456789ABCDEFabcdef")


def _grant_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _grant_list(value, item, *, empty: bool = False) -> bool:
    """A list as a store writes one: each item one it takes, sorted, none
    twice, and none at all only where the store allows it."""
    return (isinstance(value, list) and (empty or len(value) > 0)
            and all(item(v) for v in value)
            and all(a < b for a, b in zip(value, value[1:])))


def _grant_name(value, names) -> bool:
    return isinstance(value, str) and value in names


def _grant_host(h) -> bool:
    """A host pattern in the form its store keeps: stripped, lower case, no
    trailing dot, no empty label, a wildcard only as the first label, and
    never alone."""
    if not isinstance(h, str) or not h or h != h.strip().lower().rstrip("."):
        return False
    labels = h.split(".")
    return h != "*" and all(labels) and "*" not in labels[1:]


def _grant_path(p) -> bool:
    """A path prefix in the form its store keeps, the one PurePosixPath
    writes: absolute, two leading slashes kept and more made one, no empty
    or '.' component, no '..', and no trailing slash."""
    if not isinstance(p, str) or not p.startswith("/"):
        return False
    root = "//" if p.startswith("//") and not p.startswith("///") else "/"
    parts = [x for x in p.split("/") if x not in ("", ".")]
    return ".." not in parts and p == root + "/".join(parts)


def _grant_ipv4(s: str) -> bool:
    """An IPv4 literal as ipaddress reads one: four decimal octets, each one
    to three ASCII digits, with no leading zero, at most 255."""
    octets = s.split(".")
    if len(octets) != 4:
        return False
    for o in octets:
        if not (o and o.isascii() and o.isdigit()) or len(o) > 3:
            return False
        if (o != "0" and o[0] == "0") or int(o) > 255:
            return False
    return True


def _grant_ipv6(s: str) -> bool:
    """An IPv6 literal as ipaddress reads one: a scope after one '%', an
    IPv4 suffix in place of the last two groups, one '::' standing for at
    least one group, and groups of one to four hex digits."""
    addr, sep, scope = s.partition("%")
    if sep and (not scope or "%" in scope):
        return False
    parts = addr.split(":") if addr else []
    if len(parts) < 3:
        return False
    if "." in parts[-1]:
        if not _grant_ipv4(parts[-1]):
            return False
        parts = parts[:-1] + ["0", "0"]
    if len(parts) > 9:
        return False
    skip = None
    for i in range(1, len(parts) - 1):
        if not parts[i]:
            if skip is not None:
                return False
            skip = i
    if skip is not None:
        hi, lo = skip, len(parts) - skip - 1
        if not parts[0]:
            hi -= 1
            if hi:
                return False
        if not parts[-1]:
            lo -= 1
            if lo:
                return False
        if 8 - (hi + lo) < 1:
            return False
    else:
        if len(parts) != 8 or not parts[0] or not parts[-1]:
            return False
        hi, lo = 8, 0
    groups = parts[:hi] + (parts[len(parts) - lo:] if lo else [])
    return all(g and len(g) <= 4 and _GRANT_HEX.issuperset(g)
               for g in groups)


def _grant_ip(a) -> bool:
    """A pinned address: an IP literal, as the store asks ipaddress."""
    return isinstance(a, str) and "/" not in a and (
        _grant_ipv4(a) or _grant_ipv6(a))


def _ip_number(a: str) -> tuple:
    """An address literal, which ``_grant_ip`` has taken, as its width and
    its number."""
    if _grant_ipv4(a):
        n = 0
        for octet in a.split("."):
            n = n * 256 + int(octet)
        return 32, n
    halves = []
    for half in (a.partition("%")[0].split("::") + [""])[:2]:
        groups: list = []
        for g in half.split(":") if half else []:
            if "." in g:                    # an IPv4 address in the last two
                last = _ip_number(g)[1]
                groups += [last >> 16, last & 0xFFFF]
            else:
                groups.append(int(g, 16))
        halves.append(groups)
    n = 0
    for g in halves[0] + [0] * (8 - len(halves[0]) - len(halves[1])) \
            + halves[1]:
        n = n << 16 | g
    return 128, n


#: What an address is, by the first range that holds it: the IANA
#: special-purpose registries, read by hand rather than through the flags
#: the authority asks its interpreter for. An IPv4 address no range holds is
#: PUBLIC, and so is an IPv6 one inside 2000::/3; any other is SPECIAL,
#: allocated to nobody.
_ADDRESS_RANGES = tuple(
    (kind, _ip_number(net)[0], _ip_number(net)[1], int(size))
    for kind, nets in (
        ("SPECIAL", "0.0.0.0/32 224.0.0.0/4 ::/128 ff00::/8"),
        ("LOOPBACK", "127.0.0.0/8 ::1/128"),
        ("PUBLIC", "192.0.0.9/32 192.0.0.10/32 2001:1::1/128 2001:1::2/128 "
                   "2001:3::/32 2001:4:112::/48 2001:20::/28 2001:30::/28"),
        ("PRIVATE", "0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 169.254.0.0/16 "
                    "172.16.0.0/12 192.0.0.0/24 192.0.2.0/24 192.168.0.0/16 "
                    "198.18.0.0/15 198.51.100.0/24 203.0.113.0/24 "
                    "240.0.0.0/4 64:ff9b:1::/48 100::/64 2001::/23 "
                    "2001:db8::/32 2002::/16 3fff::/20 fc00::/7 fe80::/10 "
                    "fec0::/10"),
        ("PUBLIC", "0.0.0.0/0 2000::/3"),
        ("SPECIAL", "::/0"))
    for net, _, size in (x.partition("/") for x in nets.split()))


def _sub_address_class(addr: str) -> str:
    """What kind of address ``addr`` is; an IPv4 address carried in IPv6 is
    the IPv4 address a connection to it reaches (AUD-057)."""
    width, n = _ip_number(addr)
    if width == 128 and n >> 32 == 0xFFFF:
        width, n = 32, n & 0xFFFFFFFF
    return next(kind for kind, w, net, size in _ADDRESS_RANGES
                if w == width and n >> (w - size) == net >> (w - size))


def _grant_unreadable(body: dict, what: str) -> "str | None":
    """Why the store would not take ``body`` as a grant in its own form, or
    None: each store's grant_from_record and grant() restated, and the form
    its issue() writes (AUD-107)."""
    fields = _GRANT_FIELDS[what]
    if set(body) != fields:
        return (f"fields unknown {sorted(set(body) - fields)}, missing "
                f"{sorted(fields - set(body))}")
    ids = ("grant_id", "subject", "task_id", "tool_id") + (
        ("secret_id",) if what == "secret" else ())
    for k in ids:
        if not isinstance(body[k], str) or not body[k]:
            return f"{k} is no non-empty str"
    issued, expires = body["issued_seq"], body["expires_after_seq"]
    if not _grant_int(issued) or issued < 0:
        return "issued_seq is no non-negative int"
    if expires != -1 and (not _grant_int(expires) or expires < issued):
        return "expires_after_seq is no int at or after issued_seq"
    if what == "secret":
        if not _grant_list(body["purposes"],
                           lambda v: isinstance(v, str) and bool(v)):
            return "purposes are not the strings its store writes"
        return None
    for k, item, empty in (
            ("schemes", lambda v: _grant_name(v, _GRANT_SCHEMES), False),
            ("hosts", _grant_host, False),
            ("ports", lambda v: _grant_int(v) and 1 <= v <= 65535, False),
            ("methods", lambda v: _grant_name(v, _GRANT_METHODS), False),
            ("paths", _grant_path, True),
            ("address_classes", lambda v: _grant_name(v, _GRANT_CLASSES),
             False),
            ("addresses", _grant_ip, True)):
        if not _grant_list(body[k], item, empty=empty):
            return f"{k} are not what its store writes"
    if not isinstance(body["allow_unpinned_addresses"], bool):
        return "allow_unpinned_addresses is no bool"
    if body["direction"] != "EGRESS":
        return "direction is not EGRESS, the one its store writes"
    return None


def _sub_grant(ev, p: dict, out, table: dict, what: str) -> None:
    if p.get("revoke"):
        gid = p.get("grant_id")
        cur = table.get(gid)
        if cur is None:
            _note(out, ev, f"revoke for unknown {what} grant {gid!r}")
            return
        # WHO MAY TAKE IT AWAY. Issuing a grant was checked here and
        # withdrawing one was not, in this reader and in both of the
        # ledgers it reads after -- so one appended line removed authority
        # somebody else granted, and every reader agreed it was gone,
        # because a revocation is exactly as durable as a grant.
        #
        # For secrets this was the only reader that asked, while that store
        # had no reducer. It has one, and refuses a forged revocation itself.
        if ev.actor != cur.get("granted_by"):
            _note(out, ev, f"{ev.actor!r} revokes {what} grant {gid!r}, "
                           f"granted by {cur.get('granted_by')!r}; a grant "
                           "is withdrawn by whoever made it")
            return
        if cur["revoked_seq"] is None:
            cur["revoked_seq"] = ev.seq
        return
    grant = p.get("grant")
    if not isinstance(grant, dict):
        _note(out, ev, f"{what}.grant carries no grant body")
        return
    # WHAT A GRANT IS: its body, by its digest. Both stores refuse a record
    # whose stated digest is not its body's; this reader held it (AUD-106).
    try:
        whole = _sci_json_digest(grant)
    except (TypeError, ValueError):
        _note(out, ev, f"{what} grant body is not canonical JSON")
        return
    if p.get("grant_digest") != whole:
        _note(out, ev, f"{what} grant {grant.get('grant_id')!r} states a "
                       "digest that is not its body's")
        return
    # Its id is the body's: the payload's beside it names nothing a store
    # reads (AUD-106).
    gid = grant.get("grant_id")
    if not isinstance(gid, str) or not gid:
        _note(out, ev, f"{what} grant names no grant_id")
        return
    # IDENTITY FIRST, then position, as both stores ask: a retried append
    # carries the first record's position, and asked its position first it
    # read as backdated (AUD-106).
    prior = table.get(gid)
    if prior is not None:
        if prior["digest"] == whole:
            return                          # a retried append of the same
        _note(out, ev, f"{what} grant {gid!r} is re-issued with different "
                       "terms; the live grant would be replaced by one "
                       "nobody reviewed")
        return
    # WHERE A GRANT STARTS IS THE LOG'S TO SAY.
    #
    # Each store refuses it too, in its own words. A grant names its
    # position, an int and not True, which equals 1: a body naming
    # none is refused by both stores, the egress authority's because the
    # digest it checks is of a body that names one (AUD-106).
    issued = grant.get("issued_seq")
    if isinstance(issued, bool) or issued != ev.seq:
        _note(out, ev, f"{what} grant {gid!r} claims "
                       f"issued_seq {issued!r} at seq {ev.seq}; it would "
                       "predate its own record")
        return
    # WHAT A STORE READS: every rule of its parse, in the form it writes a
    # grant in (AUD-107).
    why = _grant_unreadable(grant, what)
    if why is not None:
        _note(out, ev, f"{what} grant {gid!r} is not one its store reads: "
                       f"{why}")
        return
    table[gid] = {"grant_id": gid, "digest": whole,
                  "issued_seq": ev.seq, "revoked_seq": None,
                  "granted_by": ev.actor, "body": grant}


def _sub_service(ev, p: dict, out) -> None:
    """A service contract, in this reader's own words.

    The rule restated is that a contract in force may not be replaced by one
    nobody reviewed: every decision recorded under the old terms would
    afterwards read as though it had been made under the new.
    """
    rec = p.get("service")
    if not isinstance(rec, dict):
        _note(out, ev, "network.service carries no service")
        return
    sid = rec.get("service_id")
    if not isinstance(sid, str) or not sid:
        _note(out, ev, "network.service names no service_id")
        return
    hosts = rec.get("hosts")
    if not isinstance(hosts, list) or not hosts or not all(
            isinstance(h, str) and h for h in hosts):
        # Restated: the egress store refuses hosts that are not a list of
        # names. tuple() made a string its characters and a dict its keys
        # (AUD-183).
        _note(out, ev, f"service {sid!r}'s hosts are not a list of host "
                       "names")
        return
    # A contract by its digest (AUD-187), as a grant (AUD-106): the registry
    # refuses one whose stated digest is not its body's.
    try:
        whole = _sci_json_digest(rec)
    except (TypeError, ValueError):
        _note(out, ev, f"service {sid!r}'s body is not canonical JSON")
        return
    if p.get("service_digest") != whole:
        _note(out, ev, f"service {sid!r} states a digest that is not its "
                       "body's")
        return
    why = _misshapen(rec, _SERVICE_FORM)
    if why:
        _note(out, ev, f"service {sid!r} {why}")
        return
    prior = out.services.get(sid)
    if prior is not None:
        if prior["digest"] != p.get("service_digest"):
            _note(out, ev, f"service {sid!r} is registered again with "
                           "different terms; the contract in force would be "
                           "replaced by one nobody reviewed")
        return
    # One host, one contract (AUD-059): a second contract claiming a host
    # another claims would decide for it instead of the one in force.
    for other in sorted(out.services.values(),
                        key=lambda s: str(s["service_id"])):
        for a in rec.get("hosts") or ():
            for b in other["hosts"]:
                if _sub_hosts_overlap(a, b):
                    _note(out, ev, f"service {sid!r} claims {a!r}, which "
                                   f"overlaps {b!r} of service "
                                   f"{other['service_id']!r}; one host is "
                                   "decided by one contract; not applied")
                    return
    out.services[sid] = {
        "service_id": sid, "digest": p.get("service_digest"),
        "hosts": tuple(hosts),
        "quota_per_task": rec.get("quota_per_task"),
        "operations": tuple(sorted(
            f"{o.get('method')} {o.get('path')}"
            for o in (rec.get("operations") or [])
            if isinstance(o, dict))),
        "registered_seq": ev.seq,
    }


def _sub_hosts_overlap(a, b) -> bool:
    """Whether some host matches both host patterns, in this reader's own
    words: labels compared right-anchored, ``*.`` covering strict subdomains
    and never its own apex (AUD-059)."""
    if not isinstance(a, str) or not isinstance(b, str) or not a or not b:
        return False
    la = tuple(a.rstrip(".").lower().split("."))
    lb = tuple(b.rstrip(".").lower().split("."))
    if la[0] != "*" and lb[0] != "*":
        return la == lb
    if la[0] == "*" and lb[0] == "*":
        n = min(len(la), len(lb)) - 1
        return n > 0 and la[-n:] == lb[-n:]
    wild, name = (la, lb) if la[0] == "*" else (lb, la)
    stem = wild[1:]
    return bool(stem) and len(name) > len(stem) and name[-len(stem):] == stem


def _sub_service_call(ev, p: dict, out) -> None:
    """Count a PERMITTED call against a service's per-task budget.

    Counted here rather than trusted from the primary, so a budget the
    scheduler believes is spent and one the log actually shows are two
    numbers that can be compared. Asked only of a call that stands
    (:func:`_sub_egress_use`): a refusal cost the caller nothing and must not
    cost it a call it never made.
    """
    sid, task = p["service_id"], p["task_id"]
    if not sid:
        return
    key = (sid, task)           # joined, two pairs could read alike (AUD-353)
    cur = out.service_calls.get(key, 0)
    out.service_calls[key] = cur + 1
    svc = out.services.get(sid)
    if svc is not None and isinstance(svc.get("quota_per_task"), int) \
            and out.service_calls[key] > svc["quota_per_task"]:
        _note(out, ev, f"service {sid!r} has now been called "
                       f"{out.service_calls[key]} time(s) for task {task!r}, "
                       f"past its {svc['quota_per_task']}-call budget")


#: The context manifest, restated rather than imported from
#: agent_substrate.context. The gateway holds a context when its reader
#: takes the manifest and the record's stated digest is the digest of the
#: record as written, which for that reader is version 2's full form. A
#: reservation naming any other context.build names a context the gateway
#: never holds, and this reader holds the same ones, by these rules.
_CTX_TIERS = frozenset({
    "OWNER_INSTRUCTION", "SYSTEM_POLICY", "TASK_STATE", "TASK_EVIDENCE",
    "RETRIEVED_EVIDENCE", "TOOL_RESULT", "PRIOR_MODEL_OUTPUT", "SCRATCH",
    "MEMORY"})
_CTX_KEYS = frozenset({
    "manifest_version", "task_id", "purpose", "items", "omissions",
    "budget_bytes", "used_bytes", "policy_identity", "policy_digest",
    "at_seq"})
_CTX_ITEM_KEYS = frozenset({
    "item_id", "tier", "content_digest", "byte_len", "source",
    "summary_of", "summarizes_item"})
_CTX_OMISSION_KEYS = frozenset({
    "item_id", "tier", "content_digest", "byte_len", "reason",
    "summarized_by"})
_CTX_MAX_ITEMS = 4096
#: What no context leaves out (AUD-292), restated.
_CTX_MANDATORY = frozenset({
    "OWNER_INSTRUCTION", "SYSTEM_POLICY", "TASK_STATE", "TASK_EVIDENCE"})


def _ctx_count(n, low: int) -> bool:
    return isinstance(n, int) and not isinstance(n, bool) and n >= low


def _ctx_rows_held(m: dict) -> bool:
    """Each item and omission in its full form, every field of its kind."""
    for rows, keys, text_key in ((m["items"], _CTX_ITEM_KEYS, "source"),
                                 (m["omissions"], _CTX_OMISSION_KEYS,
                                  "reason")):
        for r in rows:
            if not isinstance(r, dict) or set(r) != keys:
                return False
            if not (isinstance(r["item_id"], str) and r["item_id"]
                    and isinstance(r["tier"], str)
                    and r["tier"] in _CTX_TIERS
                    and _is_digest(r["content_digest"])
                    and _ctx_count(r["byte_len"], 0)
                    and isinstance(r[text_key], str)):
                return False
    return True


def _ctx_summaries_held(items: list, omissions: list) -> bool:
    """Every id once; a summary names a source available with exactly the
    digest it claims, which no other summary claims; an omission a summary
    replaced says so, and names that summary; one it did not says not."""
    ids = [r["item_id"] for r in items + omissions]
    if len(set(ids)) != len(ids):
        return False
    available = {r["item_id"]: r["content_digest"] for r in items + omissions}
    shown = {r["item_id"]: r for r in items}
    claimed: dict = {}
    for r in items:
        of, src = r["summary_of"], r["summarizes_item"]
        if of is None and src is None:
            continue
        if of is None or src is None or not _is_digest(of):
            return False
        if not isinstance(src, str) or not src or src == r["item_id"]:
            return False
        if available.get(src) != of or src in claimed:
            return False
        claimed[src] = r["item_id"]
    for o in omissions:
        by = o["summarized_by"]
        if by is None:
            if o["item_id"] in claimed:
                return False
            continue
        s = shown.get(by) if isinstance(by, str) else None
        if s is None or s["summary_of"] != o["content_digest"] \
                or s["summarizes_item"] != o["item_id"]:
            return False
    return True


def _ctx_manifest_held(m) -> TypeGuard[dict]:
    """Whether the gateway holds ``m`` as a context: version 2 in its full
    form, every field of its kind, and its summaries consistent."""
    if not isinstance(m, dict) or set(m) != _CTX_KEYS:
        return False
    if not (_ctx_count(m["manifest_version"], 2)
            and m["manifest_version"] == 2):
        return False
    if not all(isinstance(m[k], str) and m[k] for k in ("task_id",
                                                        "purpose")):
        return False
    if not all(isinstance(m[k], str) for k in ("policy_identity",
                                               "policy_digest")):
        return False
    if not (_ctx_count(m["budget_bytes"], 1) and _ctx_count(m["used_bytes"], 0)
            and _ctx_count(m["at_seq"], -1)
            and m["used_bytes"] <= m["budget_bytes"]):
        return False
    if not (isinstance(m["items"], list) and isinstance(m["omissions"], list)
            and len(m["items"]) + len(m["omissions"]) <= _CTX_MAX_ITEMS):
        return False
    if not _ctx_rows_held(m) or not _ctx_summaries_held(m["items"],
                                                        m["omissions"]):
        return False
    # Restated, AUD-292: nothing a decision needs is left out, and the bytes
    # used are the bytes of what is shown.
    if any(o["tier"] in _CTX_MANDATORY for o in m["omissions"]):
        return False
    return m["used_bytes"] == sum(i["byte_len"] for i in m["items"])


def _citable_context(p: dict) -> str | None:
    """The digest by which a context.build is cited: the one it states, where
    that is its manifest's own. A record that states one digest and carries
    another cannot be cited, and nor can a manifest the gateway would not
    hold: indexed on its digest alone, one the gateway's reader refuses stood
    here as a context, and a reservation naming it, which the gateway
    refuses, was granted here."""
    manifest = p.get("manifest")
    if not _ctx_manifest_held(manifest):
        return None
    try:
        own = _sci_json_digest(manifest)
    except (TypeError, ValueError):
        return None
    return own if own == p.get("manifest_digest") else None


def _sub_context(ev, p: dict, out) -> None:
    """What an agent was shown, by digests. A record that holds no manifest,
    or one that is not what the record says its digest is, tells of a context
    that nobody had, and each reader passed over it in silence (AUD-389)."""
    own = _citable_context(p)
    if own is None:
        _note(out, ev, f"a context for {ev.target!r:.80} that is none: its "
                       "manifest is no context's, or is not what the record "
                       "says its digest is")
        return
    manifest = p["manifest"]
    out.contexts.setdefault(manifest["task_id"], []).append(
        {"digest": own, "seq": ev.seq})
    out.context_manifests.setdefault(own, {
        "seq": ev.seq, "policy_identity": manifest.get("policy_identity")})


#: The proposal envelope, restated rather than imported from
#: agent_substrate.proposals: its closed field set, the one authority value it
#: may carry, how its id is derived, the keys that would make it a claim
#: about authority, every other rule the ingress reads an envelope by, and
#: the receipt the ingress writes (AUD-104, AUD-105). If the ingress and this
#: reader drift apart, the divergence is the finding.
_PROP_FIELDS = frozenset({
    "schema", "proposal_id", "kind", "agent_id", "source", "context",
    "request", "rationale_sha256", "parent_proposal_id", "iteration",
    "created_by", "authority"})
_PROP_KINDS = frozenset({"MODEL_RUN", "SIMULATION_PLAN", "RETRY",
                         "DIAGNOSTIC", "CODE_PATCH", "HYPOTHESIS",
                         "CONCLUDE", "ABSTAIN"})
_PROP_AUTHORITY = "NON_AUTHORITATIVE"
#: A proposal a model produced through the inference gateway.
_PROP_SCHEMA_V2 = "proposal-envelope/2"
_PROP_FORBIDDEN = frozenset({
    "state", "status", "verdict", "verified", "promoted", "approved",
    "decision", "transition", "signature", "signed", "evidence",
    "verification", "authority_state", "out_dir", "output_path",
    "write_path", "canonical"})
_PROP_SCHEMA_V1 = "proposal-envelope/1"
#: The parse's bounds: the canonical bytes of an envelope, and its nesting.
_PROP_MAX_BYTES = 64 * 1024
_PROP_MAX_DEPTH = 8
#: A tuple, as the ingress's: asked of any JSON value, an object or a list
#: among them, membership compares and never hashes.
_PROP_ADAPTERS = ("recorded-fixture", "external-client", "inference-gateway")
_PROP_GATEWAY = "inference-gateway"
_PROP_REQUEST_KEYS = {
    "MODEL_RUN": frozenset({"model_id", "model_version", "parameters"}),
    "SIMULATION_PLAN": frozenset({"steps"}),
    "RETRY": frozenset({"retry_of"}),
    "DIAGNOSTIC": frozenset({"question", "subject"}),
    "CODE_PATCH": frozenset({"patch_sha256", "files", "summary"}),
    "HYPOTHESIS": frozenset({"hypothesis_id", "statement", "prediction",
                             "depends_on"}),
    "CONCLUDE": frozenset({"hypothesis_id", "summary"}),
    "ABSTAIN": frozenset({"reason"}),
}
_PROP_SOURCE_KEYS = frozenset({"adapter", "provider", "model"})
_PROP_CONTEXT_KEYS = frozenset({"digest", "retrieved"})
_PROP_CITATION_KEYS = frozenset({"path", "line_start", "line_end",
                                 "source_sha256"})
_PROP_CREATED_KEYS = frozenset({"adapter_version", "input_digest"})
_PROP_INFERENCE_KEYS = frozenset({"request_id", "attempt", "response_sha256",
                                  "context_manifest_digest"})
#: The four keys of the receipt the ingress writes, and no other.
_PROP_RECEIPT_KEYS = frozenset({"envelope", "envelope_digest", "received_by",
                                "authority"})
#: The characters of a name, and of the tokens a credential is made of:
#: ASCII, as the ingress's patterns are. Restated as sets and scans, not as
#: its patterns run on the same engine.
_PROP_UPPER = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
_PROP_UPPER_DIGIT = _PROP_UPPER | frozenset("0123456789")
_PROP_ALNUM = _PROP_UPPER_DIGIT | frozenset("abcdefghijklmnopqrstuvwxyz")
_PROP_NAME_CHARS = _PROP_ALNUM | frozenset("._@/-")
_PROP_KEY_CHARS = _PROP_ALNUM | frozenset("_-")
_PROP_BEARER_CHARS = _PROP_ALNUM | frozenset("._~+/=-")
_PROP_SLACK_CHARS = _PROP_ALNUM | frozenset("-")


def _prop_keys(obj, found: set) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and k.lower() in _PROP_FORBIDDEN:
                found.add(k)
            _prop_keys(v, found)
    elif isinstance(obj, list):
        for v in obj:
            _prop_keys(v, found)


def _prop_name(value) -> bool:
    """An ASCII letter or digit, then up to 127 of those or of '._@/-'."""
    return (isinstance(value, str) and 0 < len(value) <= 128
            and value[0] in _PROP_ALNUM
            and all(c in _PROP_NAME_CHARS for c in value))


def _prop_id(value, prefix: str) -> bool:
    """``prefix`` and a sha-256 digest: a proposal's id, a request's."""
    return (isinstance(value, str) and value.startswith(prefix)
            and _is_digest(value[len(prefix):]))


def _prop_word(text: str, i: int) -> bool:
    """Whether the character at ``i`` is a word's: a letter or a digit, in
    any script, or the underscore. Outside the text it is not."""
    return 0 <= i < len(text) and (text[i].isalnum() or text[i] == "_")


def _prop_run(text: str, i: int, chars: frozenset, enough: int) -> int:
    """How many characters from ``i`` on are in ``chars``, counted up to
    ``enough``."""
    n = 0
    while n < enough and i + n < len(text) and text[i + n] in chars:
        n += 1
    return n


def _prop_credential(text: str) -> bool:
    """Whether ``text`` carries what the ingress takes for a credential: a
    secret key, a private key's armour, a bearer token, an access key id, a
    GitHub, Slack or Google token. Where the ingress asks for a word to
    begin there, a word character before the token makes it none."""
    for i in range(len(text)):
        if text.startswith("sk-", i) and _prop_run(
                text, i + 3, _PROP_KEY_CHARS, 16) == 16:
            return True
        if text.startswith("-----BEGIN ", i):
            j = i + 11
            while True:
                if text.startswith("PRIVATE KEY-----", j):
                    return True
                if j < len(text) and (text[j] == " "
                                      or text[j] in _PROP_UPPER):
                    j += 1
                    continue
                break
        if _prop_word(text, i - 1):
            continue
        if text.startswith("Bearer", i):
            j = i + 6
            while j < len(text) and text[j].isspace():
                j += 1
            if j > i + 6 and _prop_run(
                    text, j, _PROP_BEARER_CHARS, 16) == 16:
                return True
        if (text.startswith("AKIA", i)
                and _prop_run(text, i + 4, _PROP_UPPER_DIGIT, 17) == 16
                and not _prop_word(text, i + 20)):
            return True
        if (text.startswith("gh", i) and text[i + 2:i + 3] in tuple("pousr")
                and text.startswith("_", i + 3)
                and _prop_run(text, i + 4, _PROP_ALNUM, 20) == 20):
            return True
        if (text.startswith("xox", i) and text[i + 3:i + 4] in tuple("abpr")
                and text.startswith("-", i + 4)
                and _prop_run(text, i + 5, _PROP_SLACK_CHARS, 10) == 10):
            return True
        if text.startswith("AIza", i) and _prop_run(
                text, i + 4, _PROP_KEY_CHARS, 30) == 30:
            return True
    return False


def _prop_text(value) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 2000


def _prop_walk(obj, depth: int = 0) -> "str | None":
    """Bounded nesting, and no credential in a key or a string."""
    if depth > _PROP_MAX_DEPTH:
        return f"nested deeper than {_PROP_MAX_DEPTH}"
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and _prop_credential(k):
                return "a key carries what looks like a credential"
            why = _prop_walk(v, depth + 1)
            if why is not None:
                return why
    elif isinstance(obj, list):
        for v in obj:
            why = _prop_walk(v, depth + 1)
            if why is not None:
                return why
    elif isinstance(obj, str) and _prop_credential(obj):
        return "a string carries what looks like a credential"
    return None


def _prop_request(kind: str, req) -> "str | None":
    """Why a request of ``kind`` is not one the ingress reads."""
    if not isinstance(req, dict) or set(req) != _PROP_REQUEST_KEYS[kind]:
        return f"a {kind} request whose keys are not its kind's"
    if kind == "MODEL_RUN":
        if not (_prop_name(req["model_id"])
                and _prop_name(req["model_version"])):
            return "a model run naming no model"
        if not isinstance(req["parameters"], dict):
            return "a model run whose parameters are no object"
    elif kind == "SIMULATION_PLAN":
        steps = req["steps"]
        if not isinstance(steps, list) or not 1 <= len(steps) <= 32:
            return "a plan of no 1 to 32 runs"
        for st in steps:
            why = _prop_request("MODEL_RUN", st)
            if why is not None:
                return why
    elif kind == "RETRY":
        retry_of = req["retry_of"]
        if not _prop_id(retry_of, "prop-"):
            return "a retry of no proposal id"
    elif kind == "DIAGNOSTIC":
        if not (_prop_text(req["question"]) and _prop_text(req["subject"])):
            return "a question or subject of no 1 to 2000 characters"
    elif kind == "CODE_PATCH":
        if not _is_digest(req["patch_sha256"]):
            return "a patch not carried by its digest"
        files = req["files"]
        if not isinstance(files, list) or not all(
                isinstance(f, str) and f and not f.startswith("/")
                and ".." not in f.split("/") for f in files):
            return "a patch naming its files by no relative path"
        if not isinstance(req["summary"], str) or len(req["summary"]) > 2000:
            return "a patch summary of more than 2000 characters"
    elif kind == "HYPOTHESIS":
        if not _prop_name(req["hypothesis_id"]):
            return "a hypothesis named by no name"
        if not _prop_text(req["statement"]):
            return "a statement of no 1 to 2000 characters"
        if not isinstance(req["prediction"], dict):
            return "a prediction that is no object"
        deps = req["depends_on"]
        if not isinstance(deps, list) or len(deps) > 32 or not all(
                _prop_name(d) for d in deps):
            return "a hypothesis depending on no 32 names"
    elif kind == "CONCLUDE":
        if not _prop_name(req["hypothesis_id"]):
            return "a conclusion naming no hypothesis"
        if not _prop_text(req["summary"]):
            return "a summary of no 1 to 2000 characters"
    elif kind == "ABSTAIN":
        if not _prop_text(req["reason"]):
            return "a reason of no 1 to 2000 characters"
    return None


def _prop_unreadable(env: dict) -> "str | None":
    """Why the ingress cannot read ``env``, its fields being its schema's:
    each rule its parse reads an envelope by, but the four noted on their
    own (authority, kind, authority-bearing keys, and the id)."""
    import json
    schema = env["schema"]
    if schema not in (_PROP_SCHEMA_V1, _PROP_SCHEMA_V2):
        return f"schema {schema!r} is neither envelope schema"
    try:
        size = len(json.dumps(env, sort_keys=True, ensure_ascii=True,
                              separators=(",", ":"), allow_nan=False))
    except (TypeError, ValueError):
        size = 0                     # not canonical: noted on its own
    if size > _PROP_MAX_BYTES:
        return f"{size} bytes, over {_PROP_MAX_BYTES}"
    why = _prop_walk(env)
    if why is not None:
        return why
    if not _prop_name(env["agent_id"]):
        return "an agent_id that is no name"
    src = env["source"]
    if not isinstance(src, dict) or set(src) != _PROP_SOURCE_KEYS:
        return "a source whose keys are not a source's"
    if src["adapter"] not in _PROP_ADAPTERS:
        return f"adapter {src['adapter']!r} is none the ingress takes"
    if (src["adapter"] == _PROP_GATEWAY) != (schema == _PROP_SCHEMA_V2):
        return "only the inference gateway's proposals are /2, and all are"
    if schema == _PROP_SCHEMA_V2:
        inf = env["inference"]
        if not isinstance(inf, dict) or set(inf) != _PROP_INFERENCE_KEYS:
            return "an inference whose keys are not an inference's"
        rid, n = inf["request_id"], inf["attempt"]
        if not _prop_id(rid, "infer-"):
            return "an inference naming no request id"
        if isinstance(n, bool) or not isinstance(n, int) \
                or not 1 <= n <= 1000:
            return "an inference attempt outside 1 to 1000"
        if not (_is_digest(inf["response_sha256"])
                and _is_digest(inf["context_manifest_digest"])):
            return "an inference naming its response or context by no digest"
    for k in ("provider", "model"):
        if src[k] is not None and not _prop_name(src[k]):
            return f"a source {k} that is no name or null"
    ctx = env["context"]
    if not isinstance(ctx, dict) or set(ctx) != _PROP_CONTEXT_KEYS:
        return "a context whose keys are not a context's"
    if not _is_digest(ctx["digest"]):
        return "a context named by no digest"
    cites = ctx["retrieved"]
    if not isinstance(cites, list) or len(cites) > 64:
        return "a context of no 64 citations"
    for c in cites:
        if not isinstance(c, dict) or set(c) != _PROP_CITATION_KEYS:
            return "a citation whose keys are not a citation's"
        path = c["path"]
        if not isinstance(path, str) or path.startswith("/") \
                or ".." in path.split("/"):
            return "a citation by no relative path"
        lines = (c["line_start"], c["line_end"])
        if any(isinstance(n, bool) or not isinstance(n, int)
               for n in lines) or not 1 <= lines[0] <= lines[1]:
            return "a citation of no line range"
        if not _is_digest(c["source_sha256"]):
            return "a citation naming its source by no digest"
    if not _is_digest(env["rationale_sha256"]):
        return "a rationale carried by no digest"
    parent, it = env["parent_proposal_id"], env["iteration"]
    if parent is not None and not _prop_id(parent, "prop-"):
        return "a parent that is no proposal id"
    if isinstance(it, bool) or not isinstance(it, int) \
            or not 0 <= it <= 10_000:
        return "an iteration outside 0 to 10000"
    if (parent is None) != (it == 0):
        return "iteration 0 without a parent, and only iteration 0"
    cb = env["created_by"]
    if not isinstance(cb, dict) or set(cb) != _PROP_CREATED_KEYS:
        return "a created_by whose keys are not its own"
    if not _prop_name(cb["adapter_version"]):
        return "an adapter version that is no name"
    if not _is_digest(cb["input_digest"]):
        return "an input named by no digest"
    kind = env["kind"]
    if isinstance(kind, str) and kind in _PROP_REQUEST_KEYS:
        return _prop_request(kind, env["request"])
    return None                      # an unknown kind is noted on its own


def _sub_proposal(ev, p: dict, out) -> None:
    env = p.get("envelope")
    if not isinstance(env, dict):
        _note(out, ev, "proposal.receive carries no envelope")
        return
    want_fields = (_PROP_FIELDS | {"inference"}
                   if env.get("schema") == _PROP_SCHEMA_V2 else _PROP_FIELDS)
    if set(env) != want_fields:
        _note(out, ev, f"proposal envelope fields differ: unknown "
                       f"{sorted(set(env) - want_fields)}, missing "
                       f"{sorted(want_fields - set(env))}")
        return
    if env.get("schema") == _PROP_SCHEMA_V2:
        _sub_proposal_inference(ev, env, out)
    # Past here every note is a refusal: an envelope the ingress cannot read
    # and a receipt it never writes are reported and not held (AUD-104,
    # AUD-105). A /2 proposal whose inference the log does not bear out is
    # reported above and held, as the ingress holds it; the ingress refuses
    # to submit it.
    noted = len(out.anomalies)
    if env.get("authority") != _PROP_AUTHORITY:
        _note(out, ev, f"a proposal claiming authority "
                       f"{env.get('authority')!r}")
    if env.get("kind") not in _PROP_KINDS:
        _note(out, ev, f"proposal kind {env.get('kind')!r} is not one "
                       "this reader knows")
    bad: set = set()
    _prop_keys(env, bad)
    if bad:
        _note(out, ev, f"a proposal carrying authority-bearing keys "
                       f"{sorted(bad)}")
    why = _prop_unreadable(env)
    if why is not None:
        _note(out, ev, f"a proposal envelope the ingress cannot read: {why}")
    body = {k: v for k, v in env.items() if k != "proposal_id"}
    try:
        want = "prop-" + _sci_json_digest(body)
        whole = _sci_json_digest(env)
    except (TypeError, ValueError):
        _note(out, ev, "a proposal envelope that is not canonical JSON")
        return
    pid = env.get("proposal_id")
    if pid != want:
        _note(out, ev, f"proposal id {str(pid)[:20]} is not the digest of "
                       "its content")
    if ev.target != pid:
        _note(out, ev, "a receipt filed under another proposal's id")
    if p.get("envelope_digest") != whole:
        _note(out, ev, "a receipt whose stated digest is not its "
                       "envelope's")
    if p.get("received_by") != ev.actor:
        _note(out, ev, f"received_by {p.get('received_by')!r} is not the "
                       f"writer {ev.actor!r}")
    if ev.actor == env.get("agent_id"):
        _note(out, ev, "the proposing agent wrote its own receipt; only "
                       "the ingress receives")
    if set(p) != _PROP_RECEIPT_KEYS:
        _note(out, ev, f"a receipt carrying unknown "
                       f"{sorted(set(p) - _PROP_RECEIPT_KEYS)}, missing "
                       f"{sorted(_PROP_RECEIPT_KEYS - set(p))}")
    if p.get("authority") != _PROP_AUTHORITY:
        _note(out, ev, f"a receipt claiming authority "
                       f"{p.get('authority')!r}")
    if len(out.anomalies) > noted:
        return
    prior = out.proposals.get(pid)
    if prior is not None and prior["digest"] != whole:
        _note(out, ev, f"{pid} received again with different content")
        return
    if env.get("schema") == _PROP_SCHEMA_V2:
        # one answer, one proposal (AUD-357)
        asked = env["inference"]["request_id"]
        first = out.answers.setdefault(asked, pid)
        if first != pid:
            _note(out, ev, f"the answer to {asked} was received as {first}, "
                           f"and is received again as {pid}")
            return
    out.proposals.setdefault(pid, {"digest": whole,
                                   "agent_id": env.get("agent_id"),
                                   "kind": env.get("kind"),
                                   "request": env.get("request")})


def _sub_proposal_inference(ev, env: dict, out) -> None:
    """A /2 proposal names the inference it came from. Restated: that
    attempt was granted, settled OK on this log before the receipt, with the
    response the proposal names, for the context it names, at the request of
    the agent that proposes. What the response SAID is in the transcript
    store, which this reader does not hold; the ingress checked it."""
    inf = env.get("inference")
    src = env.get("source")
    if not isinstance(src, dict) or src.get("adapter") != "inference-gateway":
        _note(out, ev, "a /2 proposal not from the inference gateway")
    if not isinstance(inf, dict):
        _note(out, ev, "a /2 proposal names no inference")
        return
    n = inf.get("attempt")
    att = (out.inference_attempts.get((inf.get("request_id"), n))
           if isinstance(n, int) and not isinstance(n, bool) else None)
    if att is None:
        _note(out, ev, f"a proposal names inference {inf.get('request_id')!r}"
                       f" attempt {n!r}, which this log never granted")
        return
    res = att.get("result")
    if res is None or res.get("outcome") != "OK":
        _note(out, ev, "a proposal names an inference that did not end OK")
        return
    if res.get("response_sha256") != inf.get("response_sha256"):
        _note(out, ev, "a proposal names a response its inference did not "
                       "record")
    req = att["request"]
    if req.get("context_manifest_digest") != \
            inf.get("context_manifest_digest"):
        _note(out, ev, "a proposal names another context than its inference")
    if req.get("caller") != env.get("agent_id"):
        _note(out, ev, f"{env.get('agent_id')!r} proposes what "
                       f"{req.get('caller')!r} asked a model")


# ---------------------------------------------------------------------------
# THE INFERENCE GATEWAY, READ A SECOND TIME (Gate B).
#
# Spending authority and model calls, restated rather than imported from
# agent_substrate.inference. A budget and a request are read as the
# gateway's own parse reads them, and an answer names its response by a
# digest (AUD-114). The budget is the root issuer's to grant. A
# reservation is the request's WORST case, within every total and the rate
# window, for a recorded context whose policy is still the newest in force.
# A dispatch falls inside its lease. Each attempt is settled once, at the
# cost the settlement rule gives. Where the gateway and this reader disagree,
# the disagreement is the finding.
# ---------------------------------------------------------------------------

_INF_FRAMING_TOKENS = 256
_INF_LEASE_GRACE_S = 30.0
_INF_REFUSALS = frozenset({
    "BUDGET_UNKNOWN", "BUDGET_WITHDRAWN", "CALLER_NOT_ALLOWED",
    "MODEL_NOT_ALLOWED", "OVER_REQUEST_LIMIT", "BUDGET_EXHAUSTED",
    "RATE_LIMITED", "ATTEMPTS_EXHAUSTED", "CONTEXT_UNKNOWN",
    "CONTEXT_STALE"})
_INF_OUTCOMES = frozenset({"OK", "SCHEMA_REFUSED", "OUTPUT_TOO_LARGE",
                           "PROVIDER_ERROR", "TIMEOUT", "RATE_LIMITED",
                           "CANCELLED", "NOT_SENT", "LOST"})
#: outcomes that say the request left, and the one that says it did not
_INF_SENT = frozenset({"OK", "SCHEMA_REFUSED", "OUTPUT_TOO_LARGE",
                       "PROVIDER_ERROR", "TIMEOUT", "RATE_LIMITED", "LOST"})
_INF_RECOVERY = frozenset({"NOT_SENT", "LOST"})
_INF_REQUEST_FIELDS = frozenset({
    "schema", "budget_id", "caller", "purpose", "model", "prompt_sha256",
    "prompt_bytes", "context_manifest_digest", "max_output_tokens",
    "max_output_bytes", "timeout_s", "max_attempts", "idempotency_key",
    "response_schema"})


def _inf_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


#: The gateway's parse, restated from agent_substrate.inference (AUD-114):
#: Budget.from_body and InferenceRequest.from_body. A record the gateway
#: cannot read refuses every load of its history, so this reader notes it
#: rather than holding it: a budget of no calls, its models or callers out
#: of the order the gateway writes them or named twice, a provider that is
#: no name, a bound it does not have; a request for another response than a
#: proposal's, naming its prompt by no digest, with no purpose, under a key
#: that is no name, for no output tokens.
_INF_BUDGET_FIELDS = frozenset({
    "schema", "budget_id", "provider", "models", "callers", "limits",
    "per_request", "prices"})
#: each bound a budget states, and the least the gateway takes for it
_INF_LIMITS = {"max_calls": 1, "max_cost_micro": 0, "max_input_tokens": 0,
               "max_output_tokens": 0, "window_s": 1,
               "max_calls_per_window": 1}
_INF_PER_REQUEST = {"max_input_bytes": 1, "max_output_tokens": 1,
                    "max_output_bytes": 1, "timeout_s": 1, "max_attempts": 1}
_INF_REQUEST_COUNTS = ("prompt_bytes", "max_output_tokens",
                       "max_output_bytes", "timeout_s", "max_attempts")
_INF_NAME_FIRST = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                            "abcdefghijklmnopqrstuvwxyz0123456789")
_INF_NAME_REST = _INF_NAME_FIRST | frozenset("._@/:-")


def _inf_name(v) -> bool:
    """A name as the gateway reads one: one to 128 characters, the first a
    letter or digit, the rest those or one of ``._@/:-``."""
    return (isinstance(v, str) and 0 < len(v) <= 128
            and v[0] in _INF_NAME_FIRST
            and all(c in _INF_NAME_REST for c in v[1:]))


def _inf_budget_unreadable(body: dict) -> "str | None":
    """Why the gateway's parse refuses ``body`` -- a budget under its
    schema -- or None (AUD-114)."""
    if set(body) != _INF_BUDGET_FIELDS:
        return (f"fields unknown {sorted(set(body) - _INF_BUDGET_FIELDS)}, "
                f"missing {sorted(_INF_BUDGET_FIELDS - set(body))}")
    for part, least in (("limits", _INF_LIMITS),
                        ("per_request", _INF_PER_REQUEST)):
        got = body[part]
        if not isinstance(got, dict) or set(got) != set(least):
            return f"{part} without exactly its bounds"
        for k, n in least.items():
            if not _inf_int(got[k]) or got[k] < n:
                return f"{part}.{k} is no int >= {n}"
    for k in ("models", "callers"):
        names = body[k]
        if not isinstance(names, list) or not names or not all(
                _inf_name(v) for v in names):
            return f"{k} is no non-empty list of names"
        # strictly ascending: none twice, in the order the gateway writes
        if any(a >= b for a, b in zip(names, names[1:])):
            return f"{k} named twice or out of the order the gateway writes"
    prices = body["prices"]
    if not isinstance(prices, dict) or set(prices) != set(body["models"]):
        return "prices for other than exactly its models"
    for pr in prices.values():
        if not isinstance(pr, dict) or set(pr) != {"input", "output"} or \
                not all(_inf_int(v) and v >= 0 for v in pr.values()):
            return "a price that is not two ints >= 0"
    for k in ("budget_id", "provider"):
        if not _inf_name(body[k]):
            return f"{k} is no name"
    return None


def _inf_request_unreadable(req: dict) -> "str | None":
    """Why the gateway's parse refuses ``req`` -- a request with exactly a
    request's fields, under its schema -- or None (AUD-114)."""
    if req["response_schema"] != "proposal-response/1":
        return f"a response asked for under {req['response_schema']!r}"
    for k in ("prompt_sha256", "context_manifest_digest"):
        if not _is_digest(req[k]):
            return f"{k} is no digest"
    if not isinstance(req["purpose"], str) or \
            not 0 < len(req["purpose"]) <= 200:
        return "a purpose of other than 1 to 200 characters"
    for k in ("budget_id", "caller", "model", "idempotency_key"):
        if not _inf_name(req[k]):
            return f"{k} is no name"
    for k in _INF_REQUEST_COUNTS:
        if not _inf_int(req[k]) or req[k] < 1:
            return f"{k} is no int >= 1"
    return None


def _inf_cost(prices: dict, model, tin: int, tout: int) -> int:
    pr = prices.get(model) or {}
    total = tin * pr.get("input", 0) + tout * pr.get("output", 0)
    return -(-total // 1_000_000)


def _sub_inference_budget(ev, p: dict, out) -> None:
    if p.get("withdraw"):
        bid = p.get("budget_id")
        cur = out.inference_budgets.get(bid)
        if cur is None:
            _note(out, ev, f"inference budget {bid!r} withdrawn, never "
                           "issued")
        elif ev.actor != cur["issued_by"]:
            _note(out, ev, f"{ev.actor!r} withdraws inference budget {bid!r}"
                           f", which {cur['issued_by']!r} issued")
        elif cur["withdrawn_seq"] is None:
            cur["withdrawn_seq"] = ev.seq
        return
    body = p.get("budget")
    if not isinstance(body, dict) or body.get("schema") != \
            "inference-budget/1":
        _note(out, ev, "inference.budget carries no budget")
        return
    why = _inf_budget_unreadable(body)
    if why is not None:
        _note(out, ev, f"an inference budget the gateway cannot read: {why}")
        return
    try:
        whole = _sci_json_digest(body)
    except (TypeError, ValueError):
        _note(out, ev, "an inference budget that is not canonical JSON")
        return
    if p.get("budget_digest") != whole:
        _note(out, ev, "an inference budget whose stated digest is not its "
                       "own")
        return
    if out.root_issuer is None or ev.actor != out.root_issuer:
        _note(out, ev, f"{ev.actor!r} grants spending, and the root issuer "
                       f"is {out.root_issuer!r}")
        return
    bid = body.get("budget_id")
    prior = out.inference_budgets.get(bid)
    if prior is not None:
        if prior["digest"] != whole:
            _note(out, ev, f"inference budget {bid!r} re-issued with other "
                           "terms")
        return
    out.inference_budgets[bid] = {
        "issued_by": ev.actor, "digest": whole, "body": body,
        "withdrawn_seq": None, "calls": 0, "cost": 0, "in": 0, "out": 0,
        "times": []}


def _inf_policy_current(identity, out, wall: float) -> bool:
    """Is ``identity`` (``policy_id@version``) the newest version of its
    policy, published, not withdrawn and not expired at ``wall``?"""
    if not isinstance(identity, str) or "@" not in identity:
        return False
    pid, _, ver = identity.rpartition("@")
    versions = out.policies.get(pid) or []
    owner = out.policy_owners.get(pid) or {}
    if not versions or owner.get("withdrawn_seq") is not None:
        return False
    newest = versions[-1]
    expiry = newest.get("not_after")
    if expiry is not None and judged_at(out.latest_wall, wall) > expiry:
        return False
    return str(newest.get("version")) == ver


def _inf_grant_problem(req: dict, attempt: int, wall: float, out) -> str:
    """Why the budget would refuse this attempt, or ''."""
    b = out.inference_budgets.get(req.get("budget_id"))
    if b is None:
        return "no such budget"
    if b["withdrawn_seq"] is not None:
        return "a withdrawn budget"
    body = b["body"]
    lim, per = body.get("limits") or {}, body.get("per_request") or {}
    if req.get("caller") not in (body.get("callers") or ()):
        return "a caller the budget does not name"
    if req.get("model") not in (body.get("models") or ()):
        return "a model the budget does not cover"
    for k, cap in (("prompt_bytes", "max_input_bytes"),
                   ("max_output_tokens", "max_output_tokens"),
                   ("max_output_bytes", "max_output_bytes"),
                   ("timeout_s", "timeout_s"),
                   ("max_attempts", "max_attempts")):
        if not _inf_int(req.get(k)) or req[k] > per.get(cap, -1):
            return f"{k} over the per-request bound"
    ctx = out.context_manifests.get(req.get("context_manifest_digest"))
    if ctx is None:
        return "a context no context.build on this log records"
    if not _inf_policy_current(ctx.get("policy_identity"), out, wall):
        return "a context built under a policy no longer in force"
    if attempt > req["max_attempts"]:
        return "more attempts than the request allows"
    tin = req["prompt_bytes"] + _INF_FRAMING_TOKENS
    tout = req["max_output_tokens"]
    cost = _inf_cost(body.get("prices") or {}, req.get("model"), tin, tout)
    for held, add, cap in ((b["calls"], 1, lim.get("max_calls", -1)),
                           (b["cost"], cost, lim.get("max_cost_micro", -1)),
                           (b["in"], tin, lim.get("max_input_tokens", -1)),
                           (b["out"], tout, lim.get("max_output_tokens", -1))):
        if held + add > cap:
            return "over the budget's totals"
    window = lim.get("window_s", 0)
    if sum(1 for t in b["times"] if t > wall - window) >= \
            lim.get("max_calls_per_window", 0):
        return "over the budget's rate window"
    return ""


def _sub_inference_reserve(ev, p: dict, out) -> None:
    req = p.get("request")
    if not isinstance(req, dict) or set(req) != _INF_REQUEST_FIELDS or \
            req.get("schema") != "inference-request/1":
        _note(out, ev, "an inference reservation carrying no request")
        return
    why = _inf_request_unreadable(req)
    if why is not None:
        _note(out, ev, "an inference reservation whose request the gateway "
                       f"cannot read: {why}")
        return
    try:
        rid = "infer-" + _sci_json_digest(req)
    except (TypeError, ValueError):
        _note(out, ev, "an inference request that is not canonical JSON")
        return
    if p.get("request_id") != rid or ev.target != rid:
        _note(out, ev, "an inference reservation filed under another id")
        return
    if ev.actor == req.get("caller"):
        _note(out, ev, f"{ev.actor!r} reserved spending for its own request")
        return
    mine = [a for (r, _), a in out.inference_attempts.items() if r == rid]
    nxt = 1 + max((a["attempt"] for a in mine), default=0)
    n = p.get("attempt")
    if not _inf_int(n) or n != nxt:
        _note(out, ev, f"inference attempt {n!r} where {nxt} is next")
        return
    if not isinstance(p.get("granted"), bool):
        _note(out, ev, f"an inference reservation granted "
                       f"{p.get('granted')!r:.80}, which is no yes and no no")
        return
    if not p["granted"]:
        if p.get("refusal") not in _INF_REFUSALS:
            _note(out, ev, f"inference refusal {p.get('refusal')!r} is not "
                           "one the gateway gives")
        return
    if any(a["result"] is None or a["result"].get("outcome") == "OK"
           for a in mine):
        _note(out, ev, f"{rid} reserved again while an attempt is open or "
                       "after it was answered")
        return
    key = req.get("idempotency_key")
    if out.inference_keys.get(key, rid) != rid:
        _note(out, ev, f"{rid} granted under {key!r}, which "
                       f"{out.inference_keys[key]} holds: a second question "
                       "for one key")
        return
    why = _inf_grant_problem(req, n, ev.wall_time, out)
    if why:
        _note(out, ev, f"a granted inference reservation the budget "
                       f"refuses: {why}")
        return
    b = out.inference_budgets[req["budget_id"]]
    tin = req["prompt_bytes"] + _INF_FRAMING_TOKENS
    tout = req["max_output_tokens"]
    cost = _inf_cost(b["body"].get("prices") or {}, req.get("model"),
                     tin, tout)
    if p.get("reserved") != {"input_tokens": tin, "output_tokens": tout,
                             "cost_micro": cost}:
        _note(out, ev, "an inference reservation for less than its worst "
                       "case")
        return
    lease = ev.wall_time + req["timeout_s"] + _INF_LEASE_GRACE_S
    if p.get("lease_until") != lease:
        _note(out, ev, "an inference lease that is not the timeout and "
                       "grace past its reservation")
        return
    out.inference_keys.setdefault(key, rid)
    out.inference_attempts[(rid, n)] = {
        "attempt": n, "actor": ev.actor, "request": req, "in": tin,
        "out": tout, "cost": cost, "lease_until": lease,
        "dispatch_seq": None, "result": None}
    b["calls"] += 1
    b["cost"] += cost
    b["in"] += tin
    b["out"] += tout
    b["times"].append(ev.wall_time)


def _inf_attempt(ev, p: dict, out):
    n = p.get("attempt")
    att = (out.inference_attempts.get((p.get("request_id"), n))
           if _inf_int(n) else None)
    if att is None:
        _note(out, ev, f"{ev.action} for an attempt no reservation granted")
        return None
    if ev.actor != att["actor"]:
        _note(out, ev, f"{ev.actor!r} acts on an inference attempt "
                       f"{att['actor']!r} reserved")
        return None
    return att


def _sub_inference_dispatch(ev, p: dict, out) -> None:
    att = _inf_attempt(ev, p, out)
    if att is None:
        return
    if att["dispatch_seq"] is not None or att["result"] is not None:
        _note(out, ev, "an inference attempt dispatched twice or after its "
                       "result")
        return
    if ev.wall_time + att["request"]["timeout_s"] > att["lease_until"]:
        _note(out, ev, "an inference dispatch outside its lease")
        return
    att["dispatch_seq"] = ev.seq


def _sub_inference_result(ev, p: dict, out) -> None:
    att = _inf_attempt(ev, p, out)
    if att is None:
        return
    if att["result"] is not None:
        _note(out, ev, "an inference attempt settled twice")
        return
    outcome = p.get("outcome")
    sent = att["dispatch_seq"] is not None
    if outcome not in _INF_OUTCOMES:
        _note(out, ev, f"inference outcome {outcome!r}")
        return
    if p.get("dispatched") is not sent or (outcome in _INF_SENT
                                           and not sent) or \
            (outcome == "NOT_SENT" and sent):
        _note(out, ev, f"an inference {outcome} that the dispatch record "
                       "contradicts")
        return
    if outcome in _INF_RECOVERY and ev.wall_time <= att["lease_until"]:
        _note(out, ev, f"inference {outcome} written inside the lease")
        return
    usage = p.get("usage")
    good_usage = (isinstance(usage, dict)
                  and set(usage) == {"input_tokens", "output_tokens"}
                  and all(_inf_int(v) and v >= 0 for v in usage.values()))
    if outcome == "OK" and (not good_usage or not _is_digest(
            p.get("response_sha256"))):
        _note(out, ev, "an OK inference without usage or a response digest")
        return
    req = att["request"]
    b = out.inference_budgets[req["budget_id"]]
    if not sent:
        cost, tin, tout, over = 0, 0, 0, False
    elif outcome == "OK" and isinstance(usage, dict):
        tin, tout = usage["input_tokens"], usage["output_tokens"]
        cost = _inf_cost(b["body"].get("prices") or {}, req.get("model"),
                         tin, tout)
        over = cost > att["cost"] or tin > att["in"] or tout > att["out"]
    else:
        cost, tin, tout, over = att["cost"], att["in"], att["out"], False
    if p.get("cost_micro") != cost or p.get("overrun") is not over:
        _note(out, ev, f"an inference settled at {p.get('cost_micro')!r} "
                       f"where the rule gives {cost}")
        return
    b["cost"] += cost - att["cost"]
    b["in"] += tin - att["in"]
    b["out"] += tout - att["out"]
    att["result"] = {"outcome": outcome,
                     "response_sha256": p.get("response_sha256"),
                     "cost": cost}


# ---------------------------------------------------------------------------
# RESEARCH RECORDS, READ A SECOND TIME (Gate C).
#
# Restated rather than imported from agent_substrate.research: who may
# register an objective, what a hypothesis must cite, what an observation
# may be read from, which moves a status may make, how a verdict is
# COMPUTED from observations (never asserted), and how steps are bounded.
# ---------------------------------------------------------------------------

_RS_MOVES = {
    "hypothesis": {"OPEN": {"SUPPORTED", "REFUTED", "INCONCLUSIVE",
                            "RETRACTED", "SUPERSEDED", "STALE"},
                   "INCONCLUSIVE": {"INCONCLUSIVE", "SUPPORTED", "REFUTED",
                                    "RETRACTED", "SUPERSEDED", "STALE"},
                   "SUPPORTED": {"SUPPORTED", "INCONCLUSIVE", "RETRACTED",
                                 "SUPERSEDED", "STALE"},
                   "REFUTED": {"REFUTED", "INCONCLUSIVE", "RETRACTED",
                               "SUPERSEDED", "STALE"}},
    "observation": {"CURRENT": {"STALE", "EXPIRED"}},
    "objective": {"OPEN": {"CONCLUDED", "ABSTAINED", "EXHAUSTED", "BLOCKED"},
                  "BLOCKED": {"OPEN", "ABSTAINED", "EXHAUSTED"},
                  "CONCLUDED": {"STALE"}},
}
_RS_CURRENT = {"hypothesis": {"OPEN", "SUPPORTED", "REFUTED",
                              "INCONCLUSIVE"},
               "observation": {"CURRENT"},
               "objective": {"OPEN", "BLOCKED", "CONCLUDED"}}


def _rs_current(out, rid) -> bool:
    r = out.research.get(rid)
    return r is not None and r["status"] in _RS_CURRENT[r["kind"]]


# Freshness (Assurance F), restated from the policy kinds rather than
# imported: what an observation is now, at time ``at``.
_RS_USABLE = ("FRESH", "HISTORICAL")
_RS_LAPSED = ("UNKNOWN", "SUPERSEDED")
_RS_SOURCE_REST = _RS_ID_REST | frozenset("@/")


def _f_source(v) -> bool:
    """An id in a freshness policy: a research id's form, with ``@`` and
    ``/`` besides."""
    return (isinstance(v, str) and 0 < len(v) <= 128
            and v[0] in _RS_ID_FIRST and _RS_SOURCE_REST.issuperset(v))


def _f_lasting(v) -> bool:
    return _sci_number(v) and v > 0


def _f_named(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _f_written(v) -> bool:
    """An action that something here writes (AUD-288)."""
    return isinstance(v, str) and actions.owner(v) is not None


_FRESHNESS_FORM = {
    "policy_id": _f_source, "objective_id": _f_source, "model_id": _f_source,
    "kind": _f_one_of("HISTORICAL", "SOURCE_WITHDRAWAL", "UNTIL_EVENT",
                      "INTERVAL", "PERIODIC"),
    "params": lambda v: isinstance(v, dict),
    "rationale": lambda v: isinstance(v, str) and 0 < len(v.strip()) <= 500}
_RS_PARAMS: dict = {
    "HISTORICAL": {}, "SOURCE_WITHDRAWAL": {},
    "UNTIL_EVENT": {"action": _f_written, "target": _f_named},
    "INTERVAL": {"seconds": _f_lasting}, "PERIODIC": {"seconds": _f_lasting}}


def _rs_instant(text):
    """Seconds since the epoch of ``YYYY-MM-DDTHH:MM:SS[.ffffff]`` with
    ``Z`` or ``+HH:MM``, or None when ``text`` is not one. Restated without
    the datetime module the first reader parses it with."""
    if not isinstance(text, str) or not text.isascii() or len(text) < 20:
        return None
    head, rest = text[:19], text[19:]
    if [head[i] for i in (4, 7, 10, 13, 16)] != ["-", "-", "T", ":", ":"]:
        return None
    parts = (head[0:4], head[5:7], head[8:10], head[11:13], head[14:16],
             head[17:19])
    if not all(x.isdigit() for x in parts):
        return None
    y, mo, d, h, mi, sec = (int(x) for x in parts)
    frac = 0.0
    if rest.startswith("."):
        n = 1
        while n < len(rest) and rest[n].isdigit():
            n += 1
        if not 2 <= n <= 7:
            return None
        frac = int(rest[1:n]) / 10 ** (n - 1)
        rest = rest[n:]
    if rest == "Z":
        offset = 0
    elif len(rest) == 6 and rest[0] in "+-" and rest[3] == ":" and \
            rest[1:3].isdigit() and rest[4:6].isdigit() and \
            int(rest[1:3]) <= 23 and int(rest[4:6]) <= 59:
        offset = (int(rest[1:3]) * 60 + int(rest[4:6])) * 60 * \
            (1 if rest[0] == "+" else -1)
    else:
        return None
    leap = y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)
    days_in = (31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30,
               31)
    if not (1 <= mo <= 12 and 1 <= d <= days_in[mo - 1] and h <= 23
            and mi <= 59 and sec <= 59):
        return None
    # days since 1970-01-01, by the civil-from-days identity
    yy = y - (mo <= 2)
    era = yy // 400
    yoe = yy - era * 400
    doy = (153 * (mo + (-3 if mo > 2 else 9)) + 2) // 5 + d - 1
    days = era * 146097 + yoe * 365 + yoe // 4 - yoe // 100 + doy - 719468
    return days * 86400 + h * 3600 + mi * 60 + sec + frac - offset


def _rs_standing(out, oid, at: float) -> str:
    rec = out.research[oid]
    b = rec["body"]
    if (out.sci_states.get(b.get("record_id")) or {}).get("state") not in \
            ("VERIFIED", "PROMOTED"):
        return "WITHDRAWN"
    entry = out.research_freshness.get((b.get("objective_id"),
                                        b.get("model_id")))
    if entry is None or entry["body"]["kind"] == "HISTORICAL":
        return "HISTORICAL"
    pol = entry["body"]
    kind = pol["kind"]
    if kind == "SOURCE_WITHDRAWAL":
        return "FRESH"
    if kind == "UNTIL_EVENT":
        seen = out.last_seen.get((pol["params"]["action"],
                                  pol["params"]["target"]))
        return "UNKNOWN" if seen is not None and seen > rec["seq"] \
            else "FRESH"
    t = rec.get("observed_at")
    if t is None:
        return "UNKNOWN"
    if kind == "PERIODIC" and any(
            r["kind"] == "observation" and r.get("observed_at") is not None
            and r["observed_at"] > t
            and r["body"].get("objective_id") == b.get("objective_id")
            and r["body"].get("model_id") == b.get("model_id")
            for r in out.research.values()):
        return "SUPERSEDED"
    return "UNKNOWN" if at > t + pol["params"]["seconds"] else "FRESH"


def _rs_verdict(pred: dict, observations: list) -> str:
    """The verdict on a prediction, in this reader's words: matching model,
    quantity by name and unit, and the output's resolution counted against
    the claim. Disagreement, a unit mismatch, or no matching output decides
    nothing."""
    found = []
    for o in observations:
        if o.get("model_id") != pred.get("model_id"):
            continue
        v = (o.get("values") or {}).get(pred.get("quantity"))
        if v is None:
            continue
        if v.get("unit") != pred.get("unit"):
            return "INCONCLUSIVE"
        found.append(v)
    if not found:
        return "INCONCLUSIVE"
    seen = set()
    t, op = pred.get("value"), pred.get("op")
    for v in found:
        r = v.get("resolution")
        if not (_sci_number(v.get("value")) and _sci_number(r)) or r < 0:
            # a resolution is a bound: one below zero turns the interval
            # inside out, and decides nothing (AUD-056)
            return "INCONCLUSIVE"
        lo, hi = v["value"] - v["resolution"], v["value"] + v["resolution"]
        if op == "<":
            seen.add("SUPPORTED" if hi < t else "REFUTED" if lo >= t
                     else "INCONCLUSIVE")
        elif op == "<=":
            seen.add("SUPPORTED" if hi <= t else "REFUTED" if lo > t
                     else "INCONCLUSIVE")
        elif op == ">":
            seen.add("SUPPORTED" if lo > t else "REFUTED" if hi <= t
                     else "INCONCLUSIVE")
        elif op == ">=":
            seen.add("SUPPORTED" if lo >= t else "REFUTED" if hi < t
                     else "INCONCLUSIVE")
        else:
            return "INCONCLUSIVE"
    return seen.pop() if len(seen) == 1 else "INCONCLUSIVE"


def _rs_objective(ev, p: dict, out) -> "str | None":
    """The recorded objective that ``ev`` records something of: what a
    hypothesis, an observation or a step names, or what a status is of."""
    if ev.action == "research.status":
        rec = out.research.get(p.get("target_id")) \
            if isinstance(p.get("target_id"), str) else None
        oid = None if rec is None else p["target_id"] \
            if rec["kind"] == "objective" else rec["body"].get("objective_id")
    elif ev.action in ("research.hypothesis", "research.observation",
                       "research.step"):
        body = p.get(ev.action.partition(".")[2])
        oid = body.get("objective_id") if isinstance(body, dict) else None
    else:
        return None
    if not isinstance(oid, str) or \
            (out.research.get(oid) or {}).get("kind") != "objective":
        return None
    return oid


def _rs_worker(ev, oid, out, by=None) -> bool:
    """Whether ``ev`` is recorded by an agent that works on ``oid``, which an
    agent does not record what became of (AUD-285): one it was assigned to,
    one that proposed a hypothesis for it, as ``by`` did the one that ``ev``
    records, or another run of any of them."""
    def agent(who):
        return (out.agents.get(who) or {}).get("agent_id", who)
    if agent(ev.actor) not in map(agent, {*out.research_workers[oid], by}):
        return False
    _note(out, ev, f"{ev.actor!r} works on {oid!r} and records what became "
                   "of it")
    return True


def _rs_values(bundle: dict, report) -> dict:
    """What an observation of a verified result may say each output is,
    restated: the producer's value, within what the producer states and what
    the check that the report is of found (AUD-025). An output that the
    check did not compare is not observed, and a report that states no
    agreement bounds nothing."""
    found: dict = {}
    given = bundle.get("outputs")
    for o in given if isinstance(given, list) else ():
        q = o.get("quantity") if isinstance(o, dict) else None
        if not isinstance(q, dict) or o.get("status") != "OK" or \
                not isinstance(o.get("name"), str) or \
                not isinstance(q.get("value"), (int, float)):
            continue
        r = q.get("resolution") or 0.0
        if type(r) in (int, float) and not r < 0:
            found[o["name"]] = {"value": q["value"], "unit": q.get("unit"),
                                "resolution": r}
    agree = report.get("agreement") if isinstance(report, dict) else None
    if not isinstance(agree, list):
        return found
    checked = {e[0]: (e[1]["value"], e[1]["resolution"]) for e in agree
               if isinstance(e, list) and len(e) == 2
               and isinstance(e[0], str) and isinstance(e[1], dict)
               and _sci_number(e[1].get("value"))
               and _sci_number(e[1].get("resolution"))
               and e[1]["resolution"] >= 0}
    return {name: {**v, "resolution": max(
                v["resolution"], abs(v["value"] - checked[name][0])
                + checked[name][1])}
            for name, v in found.items() if name in checked}


def _rs_not_its_bundle(evidence, sci: dict, b: dict) -> str | None:
    """What an observation says that its bundle does not, or None. A bundle
    that is not held says nothing, as the first reader has it."""
    try:
        bundle = _sci_fetch(evidence, b["result_bundle"])
        report = _sci_fetch(evidence, sci["verification_report"]) \
            if _is_digest(sci.get("verification_report")) else None
    except _SciUnreadable as exc:
        return f"read from what is not held: {exc}"
    if not isinstance(bundle, dict):
        return "read from a bundle that is no JSON object"
    for what, held in (("values", _rs_values(bundle, report)),
                       *((k, bundle.get(k)) for k in (
                           "model_id", "observed_at", "parameter_digest"))):
        if b.get(what) != held:
            return (f"that says its {what} are {b.get(what)!r:.200}, and its "
                    f"bundle holds {held!r:.200}")
    return None


def _sub_research(ev, p: dict, out, evidence=None) -> None:
    a = ev.action
    if a == "research.objective":
        b = p.get("objective")
        if not isinstance(b, dict) or not isinstance(b.get("limits"), dict):
            _note(out, ev, "research.objective carries no objective")
            return
        if ev.actor != b.get("owner"):
            _note(out, ev, f"{ev.actor!r} registers an objective in "
                           f"{b.get('owner')!r}'s name")
            return
        oid = b.get("objective_id")
        if oid in out.research:
            _note(out, ev, f"research id {oid!r} recorded twice")
            return
        q = b.get("question")
        if "question" in b and not (
                isinstance(q, dict) and set(q) == {"prediction", "parameters"}
                and isinstance(q["prediction"], dict)
                and isinstance(q["parameters"], dict)):
            _note(out, ev, "an objective whose question is not a prediction "
                           "and a documented point")
            return
        who = b.get("assignees")
        if "assignees" in b and not (
                isinstance(who, list) and who and len(set(who)) == len(who)
                and all(isinstance(a, str) and a for a in who)):
            _note(out, ev, "an objective whose assignees are not a list of "
                           "distinct agents")
            return
        why = _misshapen(b, _OBJECTIVE_FORM, ("question", "assignees"))
        if why:
            _note(out, ev, f"an objective {why}")
            return
        up = b["parent_id"]
        if up is not None and (
                not isinstance(up, str)
                or (out.research.get(up) or {}).get("kind") != "objective"):
            _note(out, ev, f"a subgoal of {up!r}, which is no objective")
            return
        out.research[oid] = {"kind": "objective", "status": "OPEN",
                             "body": b, "basis": []}
        out.research_workers[oid] = set(who or ())
    elif a == "research.hypothesis":
        b = p.get("hypothesis")
        if not isinstance(b, dict):
            _note(out, ev, "research.hypothesis carries no hypothesis")
            return
        why = _misshapen(b, _HYPOTHESIS_FORM)
        if why:
            _note(out, ev, f"a hypothesis {why}")
            return
        obj = out.research.get(b.get("objective_id"))
        if obj is None or obj["kind"] != "objective" or \
                obj["status"] != "OPEN":
            _note(out, ev, "a hypothesis for an objective that is not open")
            return
        if any(not _rs_current(out, d) for d in b.get("depends_on") or ()):
            _note(out, ev, "a hypothesis depending on something not current")
            return
        prop = out.proposals.get(b.get("proposal_id"))
        if prop is None or prop.get("agent_id") != b.get("proposed_by") or \
                prop.get("kind") != "HYPOTHESIS":
            _note(out, ev, "a hypothesis citing no received HYPOTHESIS of "
                           "its proposer")
            return
        if not _rs_as_proposed(b, prop["request"]):
            _note(out, ev, "a hypothesis that says something else than the "
                           "proposal it cites")
            return
        if ev.actor == b.get("proposed_by"):
            _note(out, ev, "an agent recording its own hypothesis")
            return
        who = obj["body"].get("assignees")
        if who is not None and b.get("proposed_by") not in who:
            _note(out, ev, "a hypothesis from an agent not assigned to its "
                           "objective")
            return
        if b.get("hypothesis_id") in out.research:
            _note(out, ev, "research id recorded twice")
            return
        if _rs_worker(ev, b["objective_id"], out, b["proposed_by"]):
            return
        out.research[b.get("hypothesis_id")] = {
            "kind": "hypothesis", "status": "OPEN", "body": b, "basis": []}
        out.research_workers[b["objective_id"]].add(b["proposed_by"])
        _rs_made(out, b["objective_id"], ("RECORDED", b["proposal_id"]))
    elif a == "research.freshness":
        _sub_research_freshness(ev, p, out)
    elif a == "research.observation":
        b = p.get("observation")
        if not isinstance(b, dict):
            _note(out, ev, "research.observation carries no observation")
            return
        why = _misshapen(b, _OBSERVATION_FORM,
                         ("observed_at", "parameter_digest"))
        if why:
            _note(out, ev, f"an observation {why}")
            return
        if (out.research.get(b["objective_id"]) or {}).get("kind") != \
                "objective":
            _note(out, ev, f"an observation for {b['objective_id']!r}, which "
                           "is no objective")
            return
        when = None
        if "observed_at" in b:
            when = _rs_instant(b["observed_at"])
            if when is None or when > out.latest_wall:
                _note(out, ev, f"an observation observed at "
                               f"{b['observed_at']!r}: not an instant with "
                               "an offset, or later than the history has "
                               "reached")
                return
        # Restated: an objective that states its question is observed only
        # at its documented point, from the model it asks about.
        q = ((out.research.get(b.get("objective_id")) or {}).get("body")
             or {}).get("question")
        if q is not None and (
                b.get("model_id") != q["prediction"].get("model_id") or
                b.get("parameter_digest") !=
                _sci_json_digest(q["parameters"])):
            _note(out, ev, "an observation of an objective's question read "
                           "from another model or another point")
            return
        sci = out.sci_states.get(b.get("record_id")) or {}
        if sci.get("state") not in ("VERIFIED", "PROMOTED"):
            _note(out, ev, f"an observation read from a record that is "
                           f"{sci.get('state')!r}")
            return
        if sci.get("result_bundle") != b.get("result_bundle"):
            _note(out, ev, "an observation naming a bundle its record does "
                           "not cite")
            return
        other = None if evidence is None else \
            _rs_not_its_bundle(evidence, sci, b)
        if other is not None:
            _note(out, ev, f"an observation {other}")
            return
        if b.get("observation_id") in out.research:
            _note(out, ev, "research id recorded twice")
            return
        if _rs_worker(ev, b["objective_id"], out):
            return
        out.research[b.get("observation_id")] = {
            "kind": "observation", "status": "CURRENT", "body": b,
            "basis": [], "seq": ev.seq, "observed_at": when}
        _rs_made(out, b["objective_id"], ("OBSERVED", None))
    elif a == "research.status":
        _sub_research_status(ev, p, out)
    elif a == "research.step":
        b = p.get("step")
        if not isinstance(b, dict):
            _note(out, ev, "research.step carries no step")
            return
        why = _misshapen(b, _STEP_FORM)
        if why:
            _note(out, ev, f"a research step {why}")
            return
        obj = out.research.get(b.get("objective_id"))
        if obj is None or obj["kind"] != "objective":
            _note(out, ev, f"research step {b.get('step')!r} of no "
                           "objective")
            return
        have = out.research_steps.get(b.get("objective_id"), 0)
        if b.get("step") != have + 1 or \
                b.get("step") > obj["body"]["limits"].get("max_steps", 0):
            _note(out, ev, f"research step {b.get('step')!r} out of order "
                           "or past its objective's limit")
            return
        if _rs_worker(ev, b["objective_id"], out):
            return
        claim = (b["act"], b["outcome"])
        said = _rs_step_of(out, obj["body"].get("assignees"), b, claim)
        if said is not None:
            _note(out, ev, f"research step {b['step']} says {said}")
            return
        if claim in _RS_CLAIMS and (
                claim[1], b["proposal_id"] if claim[1] == "RECORDED"
                else None) not in out.research_since.get(
                    b["objective_id"], ()):
            _note(out, ev, f"research step {b['step']} says {claim[0]} "
                           f"{claim[1]}, and nothing recorded since the "
                           "step before it bears that out")
            return
        out.research_steps[b.get("objective_id")] = have + 1
        out.research_since.pop(b["objective_id"], None)


#: (act, outcome) a step may state only of something on record, restated:
#: its own proposal's hypothesis, a result observed, the objective's end.
_RS_CLAIMS = (
    ("HYPOTHESIS", "RECORDED"), ("MODEL_RUN", "OBSERVED"),
    ("CONCLUDE", "CONCLUDED"), ("ABSTAIN", "ABSTAINED"),
    ("DIAGNOSTIC", "BLOCKED"))


def _rs_as_proposed(b: dict, request) -> bool:
    """Whether a hypothesis is the one its proposal asked for (AUD-381)."""
    try:
        return _sci_json_digest(request) == _sci_json_digest(
            {k: v for k, v in b.items()
             if k not in ("objective_id", "proposal_id", "proposed_by")})
    except (TypeError, ValueError):
        return False


def _rs_step_of(out, who, b: dict, claim: tuple) -> "str | None":
    """Why a step is not of the proposal that it names, or None (AUD-381):
    one of another kind, by an agent that its objective is not put to, or
    none, where it says that something came of one."""
    pid = b["proposal_id"]
    if pid is None and claim not in _RS_CLAIMS:
        return None
    prop = out.proposals.get(pid) if isinstance(pid, str) else None
    if prop is not None and prop["kind"] == claim[0] and (
            who is None or prop["agent_id"] in who):
        return None
    return (f"{claim[0]} of proposal {pid!r}, which is none that an agent of "
            "its objective made of that kind")


def _rs_made(out, oid, what: tuple) -> None:
    """Something a step of objective ``oid`` may state from here on, until
    the objective's next step."""
    out.research_since.setdefault(oid, []).append(what)


def _sub_research_freshness(ev, p: dict, out) -> None:
    """Restated: an objective's owner sets, once per source, how long its
    observations stay current -- a known kind with exactly its parameters,
    and a reason, each in the form its writer holds it to (AUD-306)."""
    b = p.get("freshness")
    if not isinstance(b, dict):
        _note(out, ev, "research.freshness carries no policy")
        return
    why = _misshapen(b, _FRESHNESS_FORM)
    if why:
        _note(out, ev, f"a freshness policy {why}")
        return
    why = _misshapen(b["params"], _RS_PARAMS[b["kind"]])
    if why:
        _note(out, ev, f"a {b['kind']} policy whose params {why}")
        return
    obj = out.research.get(b["objective_id"])
    if obj is None or obj["kind"] != "objective" or \
            ev.actor != obj["body"].get("owner"):
        _note(out, ev, f"{ev.actor!r} sets the freshness of evidence for "
                       f"{b['objective_id']!r}, which is not its objective")
        return
    key = (b["objective_id"], b["model_id"])
    if key in out.research_freshness or any(
            f["body"]["policy_id"] == b["policy_id"]
            for f in out.research_freshness.values()):
        _note(out, ev, f"a second freshness policy for {key!r}, or a "
                       "policy id recorded twice")
        return
    out.research_freshness[key] = {"body": b, "seq": ev.seq,
                                   "by": ev.actor}


def _sub_research_status(ev, p: dict, out) -> None:
    rid, status = p.get("target_id"), p.get("status")
    rec = out.research.get(rid)
    if rec is None:
        _note(out, ev, f"a research status for unrecorded {rid!r}")
        return
    if status not in _RS_MOVES[rec["kind"]].get(rec["status"], set()):
        _note(out, ev, f"research {rec['kind']} {rec['status']} -> "
                       f"{status!r} is not a move")
        return
    basis = p.get("basis")
    if not isinstance(basis, list) or not all(map(_f_text, basis)):
        _note(out, ev, f"a research status resting on {basis!r:.80}; a basis "
                       "is a list of ids")
        return
    if rec["kind"] == "hypothesis" and status in ("SUPPORTED", "REFUTED",
                                                  "INCONCLUSIVE"):
        # Restated: a verdict rests only on observations of its own
        # objective, which answer that objective's question (AUD-028).
        foreign = sorted(o for o in basis if o in out.research
                         and out.research[o]["kind"] == "observation"
                         and out.research[o]["body"].get("objective_id")
                         != rec["body"].get("objective_id"))
        if foreign:
            _note(out, ev, f"a hypothesis verdict resting on {foreign}, "
                           "observations of another objective")
            return
        obs = [out.research[o]["body"] for o in basis
               if o in out.research
               and out.research[o]["kind"] == "observation"
               and _rs_current(out, o)]
        if not basis or len(obs) != len(basis) or \
                _rs_verdict(rec["body"].get("prediction") or {}, obs) \
                != status:
            _note(out, ev, f"a hypothesis verdict {status} the cited "
                           "observations do not give")
            return
        lapsed = [o for o in basis
                  if _rs_standing(out, o, out.latest_wall) not in _RS_USABLE]
        if lapsed:
            _note(out, ev, f"a verdict resting on {lapsed}, whose freshness "
                           "had run out")
            return
        if status == rec["status"] and (
                set(basis) == set(rec["basis"]) or all(
                    _rs_current(out, o) and _rs_standing(
                        out, o, out.latest_wall) in _RS_USABLE
                    for o in rec["basis"])):
            _note(out, ev, f"{rid!r} decided {status} again with nothing "
                           "in its basis lapsed")
            return
    if rec["kind"] == "objective" and status == "CONCLUDED":
        h = out.research.get(basis[0]) if len(basis) == 1 else None
        if h is None or h["kind"] != "hypothesis" or \
                h["status"] not in ("SUPPORTED", "REFUTED") or \
                h["body"].get("objective_id") != rid:
            _note(out, ev, "a conclusion resting on no decided hypothesis "
                           "of its objective")
            return
        q = rec["body"].get("question")
        if q is not None and h["body"].get("prediction") != q["prediction"]:
            _note(out, ev, "a conclusion on a hypothesis that does not make "
                           "the prediction its objective asks about")
            return
        if any(not _rs_current(out, o) or _rs_standing(
                out, o, out.latest_wall) not in _RS_USABLE
               for o in h["basis"]):
            _note(out, ev, "a conclusion resting on evidence whose "
                           "freshness had run out")
            return
    if status == "EXPIRED" and \
            _rs_standing(out, rid, out.latest_wall) not in _RS_LAPSED:
        _note(out, ev, f"{rid!r} declared EXPIRED while its freshness held "
                       "(or its source was withdrawn, which is STALE)")
        return
    if status == "STALE":
        if rec["kind"] == "observation":
            lost = (out.sci_states.get(rec["body"].get("record_id"))
                    or {}).get("state") not in ("VERIFIED", "PROMOTED")
        elif rec["kind"] == "objective":
            lost = any(d not in out.research or out.research[d]["status"]
                       not in ("SUPPORTED", "REFUTED") for d in rec["basis"])
        else:
            lost = any(not _rs_current(out, d) for d in
                       list(rec["basis"]) + list(rec["body"].get(
                           "depends_on") or []))
        if not lost:
            _note(out, ev, f"{rid!r} declared STALE with nothing lost")
            return
    oid = rid if rec["kind"] == "objective" else rec["body"]["objective_id"]
    if _rs_worker(ev, oid, out):
        return
    owner = out.research[oid]["body"].get("owner")
    if status == "OPEN" and ev.actor != owner:
        _note(out, ev, f"{ev.actor!r} opens {oid!r} again, which waits for a "
                       f"person: that it need not is its owner's ({owner!r}) "
                       "to say")
        return
    rec["status"] = status
    if status in ("SUPPORTED", "REFUTED", "INCONCLUSIVE", "CONCLUDED"):
        rec["basis"] = list(basis)
    if rec["kind"] == "objective":
        _rs_made(out, rid, (status, None))


def compare_subsystems(primary: dict, recon: SubsystemReconstruction) -> tuple:
    """Divergences between a primary projection and the second reader.

    ``primary`` is a mapping of subsystem name -> {id: {field: value}},
    extracted by the caller from the live projections. The extraction is
    the caller's because reconstruct.py may not import those layers, which
    is what keeps the two readers independent in the first place.
    """
    out: list = []
    tables = {"jobs": recon.jobs, "capabilities": recon.capabilities,
              "agents": recon.agents, "memory": recon.memory,
              "net_grants": recon.net_grants, "services": recon.services,
              "secret_grants": recon.secret_grants,
              "escalations": recon.escalations,
              "claims": recon.claims,
              "checkpoints": recon.checkpoints,
              "proposals": recon.proposals}
    for name, theirs in tables.items():
        mine = primary.get(name)
        if mine is None:
            continue
        for key in sorted(set(mine) | set(theirs)):
            a, b = mine.get(key), theirs.get(key)
            if a is None:
                out.append(Divergence(f"{name}/{key}", "presence", None,
                                      "present in the second reader"))
                continue
            if b is None:
                out.append(Divergence(f"{name}/{key}", "presence",
                                      "present in the projection", None))
                continue
            for fld, want in sorted(a.items()):
                got = b.get(fld)
                if got != want:
                    out.append(Divergence(f"{name}/{key}", fld, want, got))
    return tuple(out)


def _replay_binding(ev, p: dict, bindings: dict, out, tasks: dict) -> None:
    """Project one idempotency.bind, in this reader's own words.

    Shares no code with
    :class:`~agent_substrate.idempotency.IdempotencyLedger`. The rules are
    restated rather than imported, because a second reader that calls the first
    one's reducer is not a second reader -- it is the same decision, run twice,
    agreeing with itself.

    Records anomalies rather than raising: this module's contract is that a
    hostile history produces findings, not an exception that hides the rest
    of the log.
    """
    if not isinstance(p, dict):
        out.anomalies.append(
            f"seq {ev.seq}: idempotency binding payload is not an object")
        return
    key, tool_id = p.get("key"), p.get("tool_id")
    task_id, request_digest = p.get("task_id"), p.get("request_digest")
    for name, value in (("key", key), ("tool_id", tool_id),
                        ("task_id", task_id),
                        ("request_digest", request_digest)):
        if not isinstance(value, str) or not value:
            out.anomalies.append(
                f"seq {ev.seq}: idempotency binding has no usable {name!r}")
            return
    # The owner is the EVENT'S actor. A payload naming its own owner chose
    # whose namespace to write into.
    claimed_owner = p.get("owner")
    if claimed_owner is not None and claimed_owner != ev.actor:
        out.anomalies.append(
            f"seq {ev.seq}: binding names owner {claimed_owner!r} but was "
            f"appended by {ev.actor!r}; a lookup answered for the claimed "
            "owner would hand one actor another's task")
        return
    # What the ledger refuses to read, restated (AUD-103): a request
    # identity not derived from canonical bytes, a job that is not a str,
    # a position that is not an int.
    if not _is_digest(request_digest):
        out.anomalies.append(
            f"seq {ev.seq}: idempotency binding's request_digest is not a "
            "sha-256 digest")
        return
    job_id = p.get("job_id", "")
    if not isinstance(job_id, str):
        out.anomalies.append(
            f"seq {ev.seq}: idempotency binding's job_id is not a str")
        return
    claimed_seq = p.get("bound_seq", ev.seq)
    if not isinstance(claimed_seq, int) or isinstance(claimed_seq, bool):
        out.anomalies.append(
            f"seq {ev.seq}: idempotency binding's bound_seq is not an int")
        return

    # IDENTITY FIRST, then position: the ledger's order, and its reason. A
    # retried append of a binding in force carries the first record's
    # position; asked of its position first, it read here as backdated,
    # while the ledger took it. And the identity is the whole binding --
    # its job and its position too -- where this took any record naming
    # the same task and request, which the ledger refuses (AUD-103).
    scope = (ev.actor, tool_id, key)
    prior = bindings.get(scope)
    if prior is not None:
        if (prior["task_id"], prior["request_digest"], prior["job_id"],
                prior["bound_seq"]) == (task_id, request_digest, job_id,
                                        claimed_seq):
            return                       # a retried append of the same bind
        out.anomalies.append(
            f"seq {ev.seq}: idempotency key {key!r} for {tool_id!r} is "
            f"rebound: the binding at seq {prior['bound_seq']} names task "
            f"{prior['task_id']!r}, job {prior['job_id']!r}, and this record "
            f"task {task_id!r}, job {job_id!r} at seq {claimed_seq}; a "
            "record that is not the binding's retry rebinds it, and every "
            "later resubmission of the original request would resolve to "
            "the new work")
        return
    made = tasks.get(task_id)
    if made is not None and (made["submitter"], made["tool_id"]) != (
            ev.actor, tool_id):
        # Restated, AUD-320: a key stands for its owner's own request.
        out.anomalies.append(
            f"seq {ev.seq}: {ev.actor!r} binds idempotency key {key!r} of "
            f"tool {tool_id!r} to task {task_id!r}, which "
            f"{made['submitter']!r} submitted to run {made['tool_id']!r}; "
            "not applied")
        return
    if claimed_seq != ev.seq:
        out.anomalies.append(
            f"seq {ev.seq}: binding claims bound_seq {claimed_seq!r}, which "
            "backdates the moment a duplicate would first have been caught")
        return
    bindings[scope] = {
        "key": key, "owner": ev.actor, "tool_id": tool_id,
        "task_id": task_id, "request_digest": request_digest,
        "job_id": job_id, "bound_seq": ev.seq,
    }


def compare_bindings(ledger, recon) -> tuple:
    """Divergences between the ledger's bindings and the second reader's.

    The interesting direction is a binding one reader holds and the other
    does not: that is a namespace the two disagree about, and the ledger is
    what decides whether work re-runs.
    """
    out: list = []
    mine = {(b.owner, b.tool_id, b.key): b
            for b in ledger.bindings().values()}
    theirs = recon.bindings
    for scope in sorted(set(mine) | set(theirs)):
        a, b = mine.get(scope), theirs.get(scope)
        label = f"{scope[0]}/{scope[1]}/{scope[2]}"
        if a is None:
            out.append(Divergence(label, "binding", None, b["task_id"]))
            continue
        if b is None:
            out.append(Divergence(label, "binding", a.task_id, None))
            continue
        # every field both readers hold (AUD-103): the job too
        for fld, x, y in (("task_id", a.task_id, b["task_id"]),
                          ("request_digest", a.request_digest,
                           b["request_digest"]),
                          ("job_id", a.job_id, b["job_id"]),
                          ("bound_seq", a.bound_seq, b["bound_seq"])):
            if x != y:
                out.append(Divergence(label, fld, x, y))
    return tuple(out)


def _task_check_record(action: str, ev, p: dict, cur: dict) -> str:
    """Why a ``task.reexecution`` or ``task.separate_verification`` record
    is not one the governed runner could have written; empty when it is.

    Both are facts about HOW a result was checked, made by the verifier
    between the task's completion and its verdict. Neither moves the task --
    the verdict is a transition, re-authorized above -- which is why the
    identity inventory classifies them as not authority-changing. They are
    what an auditor reads to learn how the verdict was reached, so a record
    made by the executor itself, after the verdict, or saying a failed check
    passed, is a finding.
    """
    if cur["state"] != _TASK_COMPLETED:
        return (f"{action} recorded while the task is {cur['state']}; a "
                "check is made between completion and the verdict")
    if cur["executed_by"] is None or ev.actor == cur["executed_by"]:
        return (f"{action} recorded by {ev.actor!r}, the task's executor "
                f"({cur['executed_by']!r}); a check is not the checked "
                "party's to record")
    if action == "task.reexecution":
        compared = p.get("compared")
        if p.get("tool_id") != cur["tool_id"]:
            return (f"re-executed {p.get('tool_id')!r}, and the task ran "
                    f"{cur['tool_id']!r}")
        if p.get("determinism") != "BYTE_IDENTICAL":
            return ("claims a byte-for-byte re-execution of a tool not "
                    "declared BYTE_IDENTICAL")
        if not isinstance(compared, list) or not compared \
                or not all(isinstance(c, str) and c for c in compared):
            return "re-execution compared nothing"
        if not _each_of(compared, cur["outputs"]):
            return (f"re-execution compared {compared}, and the run left "
                    f"{sorted(cur['outputs'])}; what was not compared was "
                    "not reproduced")
        return ""
    ok, findings = p.get("ok"), p.get("findings")
    if not isinstance(ok, bool) or not isinstance(findings, list):
        return "separate verification records no verdict"
    head, n = p.get("head_seq"), p.get("events_replayed")
    if type(head) is not int or not -1 <= head < ev.seq:
        return (f"separate verification read the log through {head!r}, and "
                "it is itself the next record at the earliest")
    if not ok:
        # It vouches for nothing, and the run is refused. One that did not
        # finish, or was not there to run, found nothing and read nothing,
        # and says so (AUD-388): called an anomaly, that one record had every
        # later run of the history refused by its own verification.
        return ""
    if findings:
        return (f"separate verification says ok={ok} with "
                f"{len(findings)} finding(s)")
    if head < max(seq for seq, st in cur["history"]
                  if st == _TASK_COMPLETED):
        return (f"separate verification read the log through {head!r}; "
                "it must cover the task's completion")
    if type(n) is not int or not head < n <= ev.seq:
        return (f"separate verification vouches for the log through {head}, "
                f"having replayed {n!r} of its events")
    status = p.get("exit_status")
    if type(status) is not int or status != 0:
        return (f"separate verification says ok of a process that exited "
                f"{status!r}")
    return ""


def _against_its_record(cur: dict, actor: str, dst: str) -> str | None:
    """What a completion, or a verdict, is recorded against the record of,
    or None.

    The gate judges a move by who makes it and from where. That what the run
    left was captured, and that the checks were made and passed, is the
    runner's to see to before it asks for the move, and it does. So a
    history in which it was not so was none of the runner's, and nobody said
    so: a task whose own check in a separate process had refused it stood
    VERIFIED, for every reader (AUD-371). A task of which no check at all is
    recorded is the auditor's to name."""
    if dst == _TASK_COMPLETED:
        lost = sorted(at for at, dg in cur["outputs"].items()
                      if cur["artifacts"].get(at) != dg)
        if lost:
            return (f"completed, and what its run left at {lost} was not "
                    "captured as it was; a run whose outputs are not held "
                    "has FAILED")
        if cur["strays"]:
            return (f"completed, and its run wrote {cur['strays']!r:.200}, "
                    "which its contract does not name; such a run has FAILED")
    elif dst == _TASK_VERIFIED and cur["checks"]:
        lacks = {"task.separate_verification"} | (
            {"task.reexecution"} if cur["exact"] else set())
        lacks -= cur["stand"].get(actor, set())
        if lacks:
            return (f"is VERIFIED by {actor!r}, and no {sorted(lacks)} of "
                    "theirs bears that out; the checks are made by whoever "
                    "gives the verdict, and each has to stand")
        apart = _unlike(cur["artifacts"], cur["read"].get(actor, {}))
        if not cur["artifacts"]:
            return (f"is VERIFIED by {actor!r}, and nothing that its run "
                    "left was captured; there is nothing in it to verify")
        if apart:
            return (f"is VERIFIED by {actor!r}, and no read of theirs found "
                    f"what was captured at {apart}; whoever gives the verdict "
                    "reads each file again, and finds it as it was")
    return None


def _found_at(p: dict) -> dict:
    """``{path: digest}`` of what a read found among the files that tasks
    leave, by its own record; empty of one that was refused, and of one under
    another root. Whether the grant that it names let it is the subsystem
    replay's to say."""
    req, got = p.get("request"), p.get("result")
    if p.get("allowed") is not True or not isinstance(req, dict) or \
            not isinstance(got, dict) or req.get("root_id") != _READ_ROOT or \
            not isinstance(req.get("resource"), str):
        return {}
    return {req["resource"]: got.get("digest")}


def _unlike(held: dict, found: dict) -> list:
    """The paths of ``held`` at which nothing was found, or something else."""
    return sorted(at for at, dg in held.items()
                  if at not in found or found[at] != dg)


def _lease_of(cur: dict):
    """The lease this replay is currently holding, if any.

    Plain fields rather than a :class:`~agent_substrate.tasks.Lease`:
    constructing the production dataclass here would import the layer this
    reader exists to second-guess, and would inherit its idea of what a lease
    record even looks like.
    """
    return _parse_lease(cur.get("lease"))


def compare_tasks(projection, recon: TaskReconstruction) -> tuple:
    """Diff the live task projection against the independent replay.

    Empty means two implementations reading the same bytes reached the same
    verdict. Anything else is a divergence one of them has to answer for.
    """
    diffs: list = []
    live = dict(projection.tasks)
    for tid in sorted(set(live) | set(recon.tasks)):
        if tid not in live:
            diffs.append(Divergence(tid, "<presence>", "ABSENT", "present"))
            continue
        if tid not in recon.tasks:
            diffs.append(Divergence(tid, "<presence>", "present", "ABSENT"))
            continue
        lv, rc = live[tid], recon.tasks[tid]
        for name, lval, rval in (
            ("state", lv.state.value, rc["state"]),
            ("tool_id", lv.tool_id, rc["tool_id"]),
            ("submitter", lv.submitter, rc["submitter"]),
            ("inputs_digest", lv.inputs_digest, rc["inputs_digest"]),
            ("executed_by", lv.executed_by, rc["executed_by"]),
            ("result_digest", lv.result_digest, rc["result_digest"]),
            # The lease is state, not decoration. A replay that keeps a
            # finished task's lease says the work is still owned by a worker
            # that has stopped, and nothing else in this diff would notice.
            ("lease", lv.lease.to_record() if lv.lease else None,
             rc["lease"]),
        ):
            if lval != rval:
                diffs.append(Divergence(tid, name, lval, rval))
    return tuple(diffs)


def compare(store, recon: Reconstruction) -> tuple:
    """Diff a live store against an independent reconstruction.

    Returns a tuple of :class:`Divergence`. Empty means the two implementations
    agree -- the only outcome that should ever occur in a healthy system.
    """
    diffs: list = []
    live = store.all_records()
    for rid in sorted(set(live) | set(recon.records)):
        if rid not in live:
            diffs.append(Divergence(rid, "<presence>", "ABSENT", "present"))
            continue
        if rid not in recon.records:
            diffs.append(Divergence(rid, "<presence>", "present", "ABSENT"))
            continue
        lv, rc = live[rid], recon.records[rid]
        for name, lval, rval in (
            ("state", lv.state.value, rc["state"]),
            ("kind", lv.kind, rc["kind"]),
            ("proposer", lv.proposer, rc["proposer"]),
            ("revision", lv.revision, rc["revision"]),
            ("evidence", dict(lv.evidence), rc["evidence"]),
            ("depends_on", list(lv.depends_on), rc["depends_on"]),
            ("policy_id", lv.policy_id, rc["policy_id"]),
            # Every field the two readers both hold (AUD-101): the stale
            # reason went undiffed here while the readers parted on it.
            ("stale_reason", lv.stale_reason, rc["stale_reason"]),
            ("created_seq", lv.created_seq, rc["created_seq"]),
            ("updated_seq", lv.updated_seq, rc["updated_seq"]),
            # Decided by two implementations from the same bytes: the store
            # through result_rules and its origin view, this reader through
            # its own restatement. A weakened rule on either side is a
            # disagreement here.
            ("admission", lv.admission, rc["admission"]),
        ):
            if lval != rval:
                diffs.append(Divergence(rid, name, lval, rval))
    return tuple(diffs)


# ================================================ proof-carrying decisions
#
# Assurance D. A decision's JUSTIFICATION -- the proposal it answered, the
# context and policy it was decided under, the budget that paid for the
# model call, who decided and who proposed, the evidence it cites and
# whether those bytes are held, the state of what it depends on, and what
# the decision changed -- derived HERE, from the verified history as it
# stood at the decision, by this module's own replay. Nothing in it is read
# from the proof being checked: a proof is a CLAIM about a decision, and
# verify_decision_proof() recalculates every field and every condition and
# reports where the claim and the history part.
#
# It is not an authority engine. It decides nothing that the gates did not
# already decide; it restates what they checked so a reader who trusts
# neither the decider nor the proof's author can check it, in a process
# that cannot reach the primary reducers (tools/independent_verify.py).

PROOF_SCHEMA = "decision-proof/1"
_DECIDED_STATES = ("VERIFIED", "PROMOTED")
_VERDICTS = ("SUPPORTED", "REFUTED", "INCONCLUSIVE")


class _Prefix:
    """The verified history as it stood at ``upto``: a log-shaped view over
    the first records of a chain verified whole. A prefix of a verified
    chain is a verified chain.

    It carries no roots. The proof hands the history's authenticator and
    roles to each reader it builds on a prefix (AUD-063), and a reader
    handed them asks its log for none: a copy kept here as well would be a
    second way to hand them over, held to nothing."""

    def __init__(self, report, events: list, upto: int):
        import dataclasses
        self._events = [e for e in events if e.seq <= upto]
        last = self._events[-1] if self._events else None
        self._report = dataclasses.replace(
            report, head_seq=last.seq if last else -1,
            head_hash=last.hash if last else "")

    def read_verified(self):
        return self._report, list(self._events)


def _at(report, events: list, upto: int) -> EventLog:
    """The history at ``upto``, for readers that take a log: they call
    nothing on it but ``read_verified``, and are handed its roots beside
    it."""
    return cast(EventLog, _Prefix(report, events, upto))


class _PrefixAuthenticator:
    """An authenticator read over a PREFIX of the history: the attestations
    of the records after it are in the file, and a whole-history read would
    call each of them dangling. The prefix is read as the catch-up it is;
    the registry and the scope are the authenticator's own."""

    def __init__(self, authenticator):
        self._authenticator = authenticator
        self.registry = getattr(authenticator, "registry", None)
        self.require = getattr(authenticator, "require", None)

    def __call__(self, events, *, complete: bool = True):
        return self._authenticator(events, complete=False)


def _prefix_roots(authenticator, roles) -> dict:
    """What a reader of a prefix is given: the history's roots, with the
    authenticator reading it as a prefix."""
    return {"authenticator": None if authenticator is None
            else _PrefixAuthenticator(authenticator), "roles": roles}


def _spoken_of(note: str) -> int | None:
    """The record that a replay's ``note`` is about: it begins with where
    that one is."""
    head = note.removeprefix("unauthenticated: ").partition(":")[0]
    at = head.removeprefix("seq ")
    return int(at) if at != head and at.isdecimal() else None


def _heard(report, events: list, before: int, evidence, roots) -> list:
    """The records before ``before`` as a proof may quote them (AUD-312).

    One that a replay refuses, that nobody attests, or that a replay never
    came to, keeps its place and its time and says nothing. What a decision
    rested on was taken from the log as it lay, by the last record under an
    id. An observation appended again by anybody, with other values, was
    refused by both readers and stood in the proof of the verdict, and the
    separate process confirmed it."""
    import dataclasses
    log = _at(report, events, before - 1)
    silent: set = set()
    for out in (reconstruct(log, evidence=evidence, **roots),
                reconstruct_tasks(log, **roots),
                reconstruct_subsystems(log, evidence=evidence, **roots)):
        silent |= {_spoken_of(x) for x in (
            *out.anomalies, *getattr(out, "unauthorized", ()))}
        silent |= {e.seq for e in events[out.events_replayed:]}
    return [dataclasses.replace(e, actor="", action="", target="", payload={})
            if e.seq in silent else e for e in events if e.seq < before]


def _resolves(evidence, digest_) -> bool:
    """``evidence`` holds bytes for ``digest_`` that re-hash to it. Re-hashed
    HERE: whatever ``evidence`` is, it is not trusted to say so."""
    import hashlib
    # a digest, not just 64 characters: the name comes from the log, and a
    # store that builds a path from it is handed nothing else (AUD-029)
    if evidence is None or not _is_digest(digest_):
        return False
    try:
        data = evidence.get(digest_)
    except Exception:                                   # noqa: BLE001
        return False
    return isinstance(data, bytes) and \
        hashlib.sha256(data).hexdigest() == digest_


def _policy_in_force(events: list, identity: str, at_seq: int) -> bool:
    """``identity`` (``id@version``) is the latest published version of its
    policy before ``at_seq``, the policy is not withdrawn by then, and it had
    not expired by the latest time the history had reached at ``at_seq``
    (events.judged_at, D-2026-168)."""
    pid, sep, ver = (identity or "").rpartition("@")
    if not sep:
        return False
    latest, withdrawn, expiry, wall = None, False, None, None
    for e in events:
        if e.seq > at_seq:
            break
        wall = judged_at(wall, e.wall_time)
        if e.seq == at_seq:
            continue
        p = e.payload if isinstance(e.payload, dict) else {}
        if e.action == "policy.publish":
            doc = p.get("document") or p.get("policy") or {}
            if isinstance(doc, dict) and doc.get("policy_id") == pid:
                latest, expiry = doc.get("version"), doc.get("not_after")
        elif e.action == "policy.withdraw" and p.get("policy_id") == pid:
            withdrawn = True
    expired = (isinstance(expiry, (int, float)) and
               not isinstance(expiry, bool) and wall is not None and
               wall > expiry)
    return not withdrawn and not expired and latest is not None and \
        str(latest) == ver


def _proposal_chain(events: list, proposal_id, before: int) -> dict | None:
    """The received proposal, the inference that produced it and the
    context it was asked under -- or None if nothing was received."""
    rec = next((e for e in events if e.action == "proposal.receive"
                and e.target == proposal_id and e.seq < before), None)
    if rec is None:
        return None
    env = rec.payload.get("envelope") or {}
    out: dict = {"proposal_id": proposal_id, "agent_id": env.get("agent_id"),
                 "kind": env.get("kind"),
                 "envelope_digest": rec.payload.get("envelope_digest"),
                 "received_seq": rec.seq, "inference": None,
                 "context": None}
    inf = env.get("inference")
    if not isinstance(inf, dict):
        return out
    rid = inf.get("request_id")
    reserve = next((e for e in events if e.action == "inference.reserve"
                    and e.target == rid and e.seq < rec.seq
                    and e.payload.get("attempt") == inf.get("attempt")),
                   None)
    result = next((e for e in events if e.action == "inference.result"
                   and e.target == rid and e.seq < rec.seq
                   and e.payload.get("attempt") == inf.get("attempt")),
                  None)
    req = (reserve.payload.get("request") or {}) if reserve else {}
    out["inference"] = {
        "request_id": rid, "attempt": inf.get("attempt"),
        "budget_id": req.get("budget_id"),
        "reserve_seq": reserve.seq if reserve else None,
        "granted": bool(reserve and reserve.payload.get("granted") is True),
        "outcome": result.payload.get("outcome") if result else None}
    md = inf.get("context_manifest_digest")
    # A record that states this digest and holds another manifest is none
    # to this reader (AUD-389), and so none here: a proof had quoted the
    # policy of such a one (AUD-312).
    built = next((e for e in events if e.action == "context.build"
                  and e.seq < rec.seq
                  and e.payload.get("manifest_digest") == md), None)
    manifest = (built.payload.get("manifest") or {}) if built else {}
    identity = manifest.get("policy_identity", "")
    at = reserve.seq if reserve else rec.seq
    out["context"] = {
        "manifest_digest": md,
        "recorded_seq": built.seq if built else None,
        "policy_identity": identity,
        "policy_in_force": _policy_in_force(events, identity, at)}
    return out


def _execution(events: list, bundle, before: int,
               proposed: int | None = None) -> dict | None:
    """The governed task whose run a decision at ``before`` has for the maker
    of ``bundle``: who executed it, who verified it, under which
    capabilities, and the proposal it answered.

    That is a run of a model that stands VERIFIED there, which is what an
    admission asks; of several, the last to have the bundle captured before
    the record citing it was ``proposed``, or else after. Where none stands,
    the same is asked of the ones that do not. The last capture before the
    proposal was named, whatever had become of its task: the proof of a
    result verified again said that the run which had been withdrawn made
    it (AUD-332)."""
    caps: dict = {}
    state: dict = {}
    left: dict = {}
    tool: dict = {}
    for e in events:
        if e.seq >= before:
            break
        of = (e.payload or {}).get("task_id")
        if e.action == "task.create":
            tool[of] = e.payload.get("tool_id")
        elif e.action == "task.transition":
            state[of] = e.payload.get("dst")
            if state[of] == _TASK_EXECUTING:
                left.pop(of, None)      # an attempt begins with nothing
                caps.pop(of, None)
        elif e.action == "task.execution":
            left[of] = _file_digests(e.payload.get("output_digests"))
        # what the run left, and its runner captured while the task executed
        # (restated, AUD-062, AUD-329)
        elif e.action == "task.evidence" and e.actor == _CAPTURER and \
                state.get(of) == _TASK_EXECUTING \
                and bundle in _file_digests(e.payload.get("artifacts")) \
                and bundle in left.get(of, ()):
            caps[of] = e
    if not caps:
        return None
    tid, cap = max(caps.items(), key=lambda of: (
        state.get(of[0]) == "VERIFIED" and tool.get(of[0]) in _SCI_RUN_TOOLS,
        proposed is None or of[1].seq < proposed, of[1].seq))
    mine = [e for e in events if e.seq < before
            and (e.payload or {}).get("task_id") == tid]
    executor = next((e.actor for e in reversed(mine)
                     if e.action == "task.execution"), None)
    verifier = next((e.actor for e in reversed(mine)
                     if e.action == "task.transition"
                     and e.payload.get("dst") == "VERIFIED"), None)
    # the key it was submitted under: a binding may name a task that is not
    # there yet, and then it is the request of nobody
    made = min((e.seq for e in mine if e.action == "task.create"),
               default=before)
    bind = next((e for e in mine if e.action == "idempotency.bind"
                 and e.seq > made), None)
    out: dict = {"task_id": tid, "captured_seq": cap.seq,
                 "executor": executor, "task_verifier": verifier,
                 "capabilities": sorted(
                     e.payload.get("capability_id") for e in mine
                     if e.action == "capability.issue"),
                 "proposal": None}
    if bind is not None:
        chain = _proposal_chain(events, bind.payload.get("key"), bind.seq)
        if chain is not None:
            chain["bound_by"] = bind.payload.get("owner")
        out["proposal"] = chain
    return out


def derive_decision_proof(log, seq: int, *, evidence=None,
                          authenticator=None, roles=None) -> dict:
    """The justification of the decision recorded at ``seq``, as this
    reader derives it from the verified history alone. ``evidence`` is
    anything with ``get(digest) -> bytes``; what it returns is re-hashed
    here, and without it no cited bytes are held.

    ``authenticator`` and ``roles`` are the history's roots, for an
    authenticated or GOVERNED history: the decision is re-derived under
    them, and a GOVERNED history read without them folds nothing, so no
    decision of it is accepted."""
    report, events = log.read_verified()
    report.raise_if_bad()
    ev = next((e for e in events if e.seq == seq), None)
    if ev is None:
        raise ValueError(f"no record at seq {seq}")
    prev = next((e for e in events if e.seq == seq - 1), None)
    p = ev.payload if isinstance(ev.payload, dict) else {}
    base = {"schema": PROOF_SCHEMA,
            "decision": {"seq": seq, "hash": ev.hash, "actor": ev.actor,
                         "action": ev.action, "subject": ev.target},
            "head": {"seq": seq - 1, "hash": prev.hash if prev else ""}}
    roots = _prefix_roots(authenticator, roles)
    if ev.action == "record.transition":
        return _record_proof(base, report, events, ev, p, evidence, roots)
    if ev.action == "research.status" and p.get("status") in _VERDICTS:
        return _research_proof(base, report, events, ev, p, evidence,
                               roots)
    raise ValueError(f"seq {seq} is {ev.action}, not a decision this "
                     "reader proves")


def _record_proof(base, report, events, ev, p, evidence, roots):
    rid, outcome = p.get("record_id"), p.get("dst")
    after = reconstruct(_at(report, events, ev.seq),
                        evidence=evidence, **roots)
    rec = after.records.get(rid) or {}
    cited = dict(rec.get("evidence") or {})
    base["decision"].update(kind="record", outcome=outcome,
                            role=p.get("role"))
    base["accepted"] = (rec.get("state") == outcome
                        and rec.get("updated_seq") == ev.seq)
    base["record"] = {
        "record_id": rid, "kind": rec.get("kind"),
        "proposer": rec.get("proposer"),
        "created_seq": rec.get("created_seq"),
        "policy_id": rec.get("policy_id"), "evidence": cited,
        "admission": rec.get("admission"),
        "depends_on": {d: (after.records.get(d) or {}).get("state")
                       for d in rec.get("depends_on") or ()}}
    base["separation_of_duties"] = {
        "proposer": rec.get("proposer"), "decider": ev.actor,
        "distinct": rec.get("proposer") != ev.actor}
    base["evidence_held"] = {k: _resolves(evidence, v)
                             for k, v in sorted(cited.items())}
    base["execution"] = _execution(
        _heard(report, events, ev.seq, evidence, roots),
        cited.get("result_bundle"), ev.seq, rec.get("created_seq"))
    return base


def _research_proof(base, report, events, ev, p, evidence, roots):
    hid, outcome = ev.target, p.get("status")
    sub = reconstruct_subsystems(_at(report, events, ev.seq),
                                 roles=roots["roles"],
                                 authenticator=roots["authenticator"],
                                 evidence=evidence)
    recs = reconstruct(_at(report, events, ev.seq), **roots).records
    told = _heard(report, events, ev.seq, evidence, roots)
    hyp = next((e.payload.get("hypothesis") or {} for e in told
                if e.action == "research.hypothesis" and e.target == hid), {})
    observed = {e.target: e.payload.get("observation") or {}
                for e in told if e.action == "research.observation"}
    base["decision"].update(kind="research", outcome=outcome)
    base["accepted"] = ((sub.research.get(hid) or {}).get("status")
                        == outcome and not any(
                            a.startswith(f"seq {ev.seq}:")
                            for a in sub.anomalies))
    base["hypothesis"] = {
        "hypothesis_id": hid, "prediction": hyp.get("prediction"),
        "proposal_id": hyp.get("proposal_id"),
        "proposed_by": hyp.get("proposed_by")}
    # what each observation was AT the decision: judged against the history
    # before it, at the time the decision record carries (Assurance F)
    before = reconstruct_subsystems(_at(report, events, ev.seq - 1),
                                    roles=roots["roles"],
                                    authenticator=roots["authenticator"],
                                    evidence=evidence)
    at = judged_at(before.latest_wall, ev.wall_time)
    basis = []
    for oid in p.get("basis") or ():
        o = observed.get(oid) or {}
        r = recs.get(o.get("record_id")) or {}
        known = (before.research.get(oid) or {}).get("kind") == "observation"
        basis.append({"observation_id": oid,
                      "record_id": o.get("record_id"),
                      "record_state": r.get("state"),
                      "result_bundle": o.get("result_bundle"),
                      "bundle_held": _resolves(evidence,
                                               o.get("result_bundle")),
                      "values": o.get("values"),
                      "freshness": _rs_standing(before, oid, at)
                      if known else None})
    base["basis"] = basis
    base["proposal"] = _proposal_chain(told, hyp.get("proposal_id"), ev.seq)
    return base


def _differences(claim, derived, path: str = "") -> list:
    if isinstance(claim, dict) and isinstance(derived, dict):
        out = []
        for k in sorted(set(claim) | set(derived), key=str):
            where = f"{path}.{k}" if path else str(k)
            if k not in claim:
                out.append(f"{where}: missing from the proof")
            elif k not in derived:
                out.append(f"{where}: in the proof, and nowhere in the "
                           "history")
            else:
                out.extend(_differences(claim[k], derived[k], where))
        return out
    if isinstance(claim, list) and isinstance(derived, list) and \
            len(claim) == len(derived):
        out = []
        for i, (c, d) in enumerate(zip(claim, derived)):
            out.extend(_differences(c, d, f"{path}[{i}]"))
        return out
    if claim != derived:
        return [f"{path}: the proof says {claim!r}; the history says "
                f"{derived!r}"]
    return []


def _conditions(d: dict) -> list:
    """What must hold of a decision, by this reader's own derivation."""
    out = []
    if not d.get("accepted"):
        out.append("the decision is not one this reader accepted: the "
                   "history does not reach the outcome it records")
    kind = d["decision"].get("kind")
    if kind == "record":
        decided = d["decision"].get("outcome") in _DECIDED_STATES
        if decided and not d["separation_of_duties"]["distinct"]:
            out.append("the decider is the record's proposer")
        if not all(d["evidence_held"].values()):
            missing = sorted(k for k, v in d["evidence_held"].items()
                             if not v)
            out.append(f"cited evidence is not held: {missing}")
        if decided and d["record"]["kind"] == "scientific_result" and \
                d["record"]["admission"] != "ADMITTED":
            out.append(f"the result is {d['record']['admission']}, not "
                       "ADMITTED")
        if decided and any(s not in _DECIDED_STATES for s in
                           d["record"]["depends_on"].values()):
            out.append("a dependency is not standing at the decision")
        chain = (d.get("execution") or {}).get("proposal")
    else:
        if not d["basis"]:
            out.append("a verdict with no basis")
        for b in d["basis"]:
            if b["record_state"] not in _DECIDED_STATES:
                out.append(f"{b['observation_id']} rests on a record "
                           f"{b['record_state']}")
            if not b["bundle_held"]:
                out.append(f"{b['observation_id']}'s bundle is not held")
            if b["freshness"] not in _RS_USABLE:
                out.append(f"{b['observation_id']} was {b['freshness']} at "
                           "the decision: its freshness had run out")
        chain = d.get("proposal")
    if chain and chain.get("inference"):
        inf = chain["inference"]
        if not inf["granted"] or inf["outcome"] != "OK":
            out.append("the proposal's model call was not granted and "
                       "answered")
        if not (chain.get("context") or {}).get("policy_in_force"):
            out.append("the proposal's context names a policy not in force "
                       "when its call was granted")
    return out


def verify_decision_proof(log, proof, *, evidence=None, authenticator=None,
                          roles=None) -> list:
    """Every way ``proof`` departs from the history, and every condition
    the decision does not meet -- [] when the proof is the history's own
    account of a decision that holds. The proof's claims are compared,
    never used."""
    if not isinstance(proof, dict) or proof.get("schema") != PROOF_SCHEMA:
        return [f"not a {PROOF_SCHEMA} proof"]
    seq = (proof.get("decision") or {}).get("seq")
    if isinstance(seq, bool) or not isinstance(seq, int):
        return ["the proof names no decision position"]
    try:
        derived = derive_decision_proof(log, seq, evidence=evidence,
                                        authenticator=authenticator,
                                        roles=roles)
    except ValueError as exc:
        return [str(exc)]
    return _differences(proof, derived) + _conditions(derived)
