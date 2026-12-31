"""Audit queries: turning a log into answers.

WHY THIS IS NOT "JUST READ THE JSONL"

Recording everything is worthless if the only way to use it is to read it. The
questions that matter after an incident -- why is this canonical, what produced
these bytes, who authorized it, what did it depend on -- each require joining
several record types in a particular order, and a person doing that by hand at
2am will get it wrong. Worse, they will get it *plausibly* wrong, and a
plausible reconstruction is more dangerous than no reconstruction.

So the joins live here, once, and are tested.

THE COMPLETENESS CHECK IS THE INTERESTING PART

:meth:`AuditIndex.explain_task` reconstructs a chain. :meth:`gaps` asks the
harder question: is the chain COMPLETE? A task that reached VERIFIED must have
an execution record, an evidence record, and a capability issued for it. If any
is missing, the state is not wrong exactly -- the state machine permitted every
transition it saw -- but the provenance has a hole, and a hole in provenance is
indistinguishable from a fabrication that nobody happened to notice.

Finding that gap is a different job from enforcing the transition, and it is
one only a reader of the whole history can do.

THE SAME QUESTION, ASKED OF AUTHORITY RECORDS

:meth:`AuditIndex.explain_record` is the twin of :meth:`explain_task` over
``record.*``. It matters more, not less: a task chain describes work, an
authority chain describes what the project treats as CANONICAL. The store
applies one event at a time and never looks backwards, so three holes are
invisible to it and visible here --

  * a transition whose ``src`` is not the previous transition's ``dst``,
    which means the history was not written through :class:`AuthorityStore`
    at all (the store reads current state, so it cannot produce one);
  * an edge the state machine does not have, or one taken by the record's own
    proposer where separation of duties is required;
  * a record still PROMOTED whose dependency is no longer canonical. Nothing
    in ``store.py`` watches dependents; :mod:`agent_substrate.invalidation`
    cascades only when a caller runs it, so a cascade that was never run leaves
    canonical authority resting on withdrawn foundations and no single
    transition is wrong. Nor does anything there watch the runs: a scientific
    result whose run was withdrawn stands until somebody follows it.

WHICH TASK, OR RECORD, A RECORD IS ABOUT

A record is filed under a target, and its payload names the task or the
authority record that it is about. The writers give both the same name. The
ledgers go by the payload, and refuse a history in which the two differ. An
explanation is of whatever the log holds: it goes by the payload too, and a
record that was filed under another name is a gap in the explanation of both.

POLICY DECISIONS ARE A QUERY, NOT A CHAIN

:meth:`decisions` and :meth:`denials` answer "what did this subject try, and
what refused it". ``PolicyStore.decide_and_record`` records denials precisely
so that question has an answer; leaving the records unqueryable would have
made recording them ceremony.

REDACTION

Audit output is meant to be read, pasted into incident notes, and attached to
reports. Anything that looks like a credential is replaced before it leaves
this module. That is a coarse net over a surface that should not contain
secrets in the first place -- the executor replaces the child's environment
rather than inheriting it, and raw tool output never enters the log -- so this
is the second line, not the first.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import cached_property
from typing import Sequence

from .authority import (CANONICAL, INITIAL, State, find_edge,
                        not_its_own)
from .canonical import CanonicalizationError, digest, is_digest
from .events import VerifyReport
from .reconstruct import (SubsystemReconstruction, _at, _found_at,
                          _spoken_of, _unlike, reconstruct_subsystems)

#: Patterns that must never leave this module intact. Deliberately coarse: a
#: false positive costs a redacted string in a report, a false negative costs a
#: leaked credential in one.
#: Matched against a key whose separators have already been flattened to
#: spaces, so the alternatives below use " ?" rather than "[_-]?" -- writing
#: both forms would be two rules to keep in step and one of them would rot.
_SECRET_HINTS = re.compile(
    r"(?i)\b(token|secret|password|passwd|api ?key|authorization|bearer|"
    r"private ?key|credential|passphrase|session ?id|cookie)\b")

REDACTED = "[REDACTED]"


def one_line(text: str) -> str:
    """``text`` as one line for a person to read, each character that is not
    printed as itself shown by its escape, as ``repr`` does.

    A record's names are what its writer gave. Shown as they are, a newline
    in one began a line of its own, so a report said what no record does; an
    escape sequence could hide the line before it; and a lone surrogate,
    which JSON carries and UTF-8 does not, ended the report there
    (AUD-349)."""
    return "".join(c if c.isprintable() else
                   c.encode("unicode_escape").decode("ascii") for c in text)


def _looks_secret(key: object) -> bool:
    """Does this key name suggest a credential?

    Separators are normalised to spaces first. Without that, ``bearer_token``
    slips through: ``_`` is a word character, so ``\btoken\b`` finds no
    boundary inside it. A test caught that, and the same reasoning covers
    ``api-key``, ``client.secret`` and every other joined form.
    """
    flattened = re.sub(r"[_\-.:/]+", " ", str(key))
    return bool(_SECRET_HINTS.search(flattened))


def redact(value):
    """Recursively blank anything whose KEY suggests a credential.

    Keyed rather than value-matched on purpose. Matching values would mean
    guessing whether a 64-character string is a digest or a token, and this
    package is full of digests that must stay readable.
    """
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            out[k] = REDACTED if _looks_secret(k) else redact(v)
        return out
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


@dataclass(frozen=True)
class Step:
    """One link in a provenance chain, in terms a reader can act on."""

    seq: int
    when: float
    actor: str
    action: str
    summary: str
    detail: dict = field(default_factory=dict)

    def to_record(self) -> dict:
        return {"seq": self.seq, "when": self.when, "actor": self.actor,
                "action": self.action, "summary": self.summary,
                "detail": redact(self.detail)}


@dataclass(frozen=True)
class Explanation:
    """The answer to 'why is this what it is'."""

    subject: str
    outcome: str
    steps: tuple
    gaps: tuple
    actors: tuple

    @property
    def complete(self) -> bool:
        """No missing links. NOT a claim that the outcome is correct."""
        return not self.gaps

    def to_record(self) -> dict:
        return {"subject": self.subject, "outcome": self.outcome,
                "complete": self.complete,
                "steps": [s.to_record() for s in self.steps],
                "gaps": list(self.gaps), "actors": list(self.actors)}

    def render(self) -> str:
        """A plain-text chain, for an incident note or a terminal: a line
        for each thing that is said, whatever the names in it hold."""
        lines = [f"{self.subject}: {self.outcome}"]
        for s in self.steps:
            lines.append(f"  seq {s.seq:<5} {s.actor:<18} {s.summary}")
        if self.gaps:
            lines.append("  PROVENANCE GAPS:")
            lines.extend(f"    - {g}" for g in self.gaps)
        return "\n".join(map(one_line, lines))


#: What a task in each terminal state must be able to show. A state reached
#: without its supporting records is a state whose provenance has a hole.
REQUIRED_RECORDS = {
    "VERIFIED": ("task.create", "capability.issue", "task.execution",
                 "task.evidence"),
    "COMPLETED": ("task.create", "capability.issue", "task.execution"),
    "FAILED": ("task.create", "task.execution"),
    "TIMED_OUT": ("task.create", "task.execution"),
}

#: Authority-record and policy action names, spelled once. They are strings
#: here rather than imports from every writer because an audit reads a
#: HISTORY: a record written by an older build must still be readable, and
#: binding these to whatever the current writer happens to call them would
#: make the reader silently skip records it should be explaining.
ACT_RECORD_CREATE = "record.create"
ACT_RECORD_TRANSITION = "record.transition"
ACT_RECORD_DEPEND = "record.depend"
ACT_POLICY_PUBLISH = "policy.publish"
ACT_POLICY_DECISION = "policy.decision"
ACT_POLICY_WITHDRAW = "policy.withdraw"

_RECORD_ACTIONS = (ACT_RECORD_CREATE, ACT_RECORD_TRANSITION,
                   ACT_RECORD_DEPEND)
#: What is written for a task, and folded for the one that the payload names.
_TASK_ACTIONS = frozenset({
    "task.create", "task.transition", "task.execution", "task.evidence",
    "task.reexecution", "task.separate_verification", "task.compensation",
    "task.compensation.authorize", "capability.issue", "idempotency.bind",
    "agent.claim", "network.request"})
#: What says that a tool was run: a task's own run, a second one by whoever
#: verifies it, and an undo.
_RUNS = frozenset({"task.execution", "task.reexecution", "task.compensation"})

#: Who captures what a run left (governed_tasks.CAPTURER).
_CAPTURER = "system"

#: State names that carry canonical authority, as they appear in the log.
_CANONICAL_NAMES = frozenset(s.value for s in CANONICAL)


def _edge_for(src, dst):
    """The state-machine edge for two state NAMES, or None.

    Names, because this reads a log. A state a newer build introduced is not
    an edge this build can vouch for, and returning None makes the caller
    report that rather than crash on it.
    """
    try:
        return find_edge(State(src), State(dst))
    except ValueError:
        return None


def _digest_or_none(obj) -> str | None:
    """The canonical digest of ``obj``, or None for a value that has none
    (AUD-187)."""
    try:
        return digest(obj)
    except CanonicalizationError:
        return None


#: What this index reads of a record, and the kind each is when its writer
#: writes it.
_READ_AS: dict = {
    "task_id": str, "record_id": str, "src": str, "dst": str, "state": str,
    "executed_by": str, "policy_id": str, "policy_digest": str,
    "capability_id": str, "tool_id": str, "parent_id": str,
    "compensating_tool": str, "subject": str, "action": str,
    "depends_on": list,
    "evidence": dict, "artifacts": dict, "output_digests": dict,
    "decision": dict, "request": dict,
    "document": dict, "capability": dict, "duration_s": float}
#: The records inside a record whose fields are read as well.
_WITHIN = frozenset({"decision", "document", "capability"})
_KIND_NAMES = {str: "text", list: "a list of text", dict: "an object",
               float: "a number of seconds"}


def _is(value, kind) -> bool:
    """Whether ``value`` is of the kind a field is written in."""
    if kind is list:
        return isinstance(value, list) and all(
            isinstance(v, str) for v in value)
    if kind is float:
        # Printed as a float, which an integer of 400 digits is not.
        return (isinstance(value, (int, float))
                and not isinstance(value, bool) and abs(value) < 1e300)
    return isinstance(value, kind)


def _as_written(payload) -> tuple:
    """``(what a payload says in the kinds its fields are written in,
    [what was left out])``.

    A value of another kind raised out of whatever query met it: an id that
    is a list cannot be a key, a number has no items. The sweep over every
    task ended there, with whatever it had not reached unsaid (AUD-231).
    Left out here, the query answers over the rest, and what was left out is
    a gap in the answer. An id may be absent, and is then written null."""
    if not isinstance(payload, dict):
        return {}, ["the record's content is no object"]
    said, left = dict(payload), []
    for name in payload.keys() & _READ_AS.keys():
        value, kind = payload[name], _READ_AS[name]
        if value is None and kind is str:
            continue
        if not _is(value, kind):
            del said[name]
            left.append(f"{name} {str(value)[:60]!r} is not "
                        f"{_KIND_NAMES[kind]}")
        elif name in _WITHIN:
            said[name], within = _as_written(value)
            left += [f"{name}'s {w}" for w in within]
    return said, sorted(left)


class AuditIndex:
    """A queryable view over a verified log.

    No query here raises on what a record says: see :func:`_as_written`. The
    records themselves are handed back as they are, by :meth:`timeline`,
    :meth:`emit` and the range queries.
    """

    def __init__(self, events):
        self.events = list(events)
        #: seq -> what its record holds in a form its writer does not write,
        #: which every explanation of its subject repeats as a gap.
        self.misread: dict = {}
        self._said: dict = {}
        for ev in self.events:
            said, left = _as_written(ev.payload)
            # No ledger folds a record of a task that names none. It was a
            # step of whatever it was filed under, and the explanation of
            # that one was complete (AUD-367).
            named = self._named_by(ev)
            if named and isinstance(ev.payload, dict) and \
                    ev.payload.get(named) in (None, "") and \
                    ev.payload.get(named) != ev.target:
                left.append(f"its {named} names nothing")
            if left:
                self._said[ev.seq], self.misread[ev.seq] = said, tuple(left)
        #: ``(lo, hi)`` when this index covers only part of the log, else
        #: None. Carried so an answer over a slice can say it is one.
        self.window: tuple | None = None
        #: whose keys and roles the log is held to, for the second reader
        self._roots: dict = {"authenticator": None, "roles": None}
        #: subject -> its records, and those filed under another name than
        #: the one they are about (AUD-286)
        self._by_subject: dict = {}
        self._misfiled: list = []
        self._by_actor: dict = {}
        #: what registers and retires a party
        self._directory = [ev for ev in self.events if ev.action in (
            "agent.register", "agent.retire")]
        #: each grant's own record, and where it was first revoked
        self._granted: dict = {}
        self._revoked: dict = {}
        for ev in self.events:
            if ev.action == "capability.issue":
                self._granted.setdefault(
                    self._says(ev).get("capability_id"), ev)
            elif ev.action == "capability.revoke":
                self._revoked.setdefault(
                    self._says(ev).get("capability_id"), ev.seq)
            subject = self._about(ev)
            self._by_subject.setdefault(subject, []).append(ev)
            if subject != ev.target:
                self._misfiled.append(ev)
            self._by_actor.setdefault(ev.actor, []).append(ev)

    @classmethod
    def from_log(cls, log, *, since_seq: int | None = None,
                 until_seq: int | None = None) -> "AuditIndex":
        """Build from a log, verifying it first. Fail closed.

        An audit over an unverified log answers questions about a document
        that may have been rewritten, which is worse than refusing: it
        produces a confident answer with no basis.

        A WINDOW IS NOT A SHORTCUT PAST VERIFICATION

        ``since_seq`` / ``until_seq`` narrow what the index HOLDS, and the
        whole log is still verified first. That ordering is the point: the
        cost this exists to bound is holding every event in memory, not
        checking the chain, and skipping the check to save time would make
        the window a way to audit a rewritten history cheaply.

        A windowed index says so. :attr:`window` is non-None, and every
        query that could mislead a reader into thinking they saw everything
        carries that with it -- see :meth:`window_note`.
        """
        report, events = log.read_verified()
        report.raise_if_bad()
        if since_seq is None and until_seq is None:
            whole = cls(events)
            whole._roots = {k: getattr(log, k, None) for k in whole._roots}
            return whole
        lo = -1 if since_seq is None else int(since_seq)
        hi = None if until_seq is None else int(until_seq)
        if hi is not None and hi < lo:
            raise ValueError(
                f"window [{lo}, {hi}] ends before it starts; an empty window "
                "would answer every question with 'nothing happened'")
        kept = [ev for ev in events
                if ev.seq >= lo and (hi is None or ev.seq <= hi)]
        idx = cls(kept)
        idx.window = (lo, hi)
        return idx

    @cached_property
    def _second(self) -> SubsystemReconstruction | None:
        """What the second reader makes of these records, or None for a
        part of a history, which no reader can fold."""
        if self.window is not None:
            return None
        whole = VerifyReport(ok=True, count=len(self.events), head_seq=-1,
                             head_hash="")
        return reconstruct_subsystems(
            _at(whole, self.events, self.events[-1].seq)
            if self.events else _at(whole, [], -1), **self._roots)

    def _says(self, ev) -> dict:
        """What ``ev`` says, in the kinds its fields are written in."""
        return self._said.get(ev.seq, ev.payload)

    def _about(self, ev) -> str:
        """The task or the authority record that ``ev`` is about: the one
        that its payload names.

        A move of one task that was filed under another was missing from the
        explanation of the first, which called itself complete, and was a
        step of the second (AUD-286). The ledgers refuse a history that holds
        one (AUD-390), and an explanation is of whatever the log holds."""
        key = self._named_by(ev)
        return (key and self._says(ev).get(key)) or ev.target

    @staticmethod
    def _named_by(ev) -> str | None:
        """The field that names what ``ev`` is about, if one does."""
        return ("record_id" if ev.action in _RECORD_ACTIONS else
                "task_id" if ev.action in _TASK_ACTIONS else None)

    def _task_of(self, ev) -> str | None:
        """The task that ``ev`` is of, or None for a record of no task: a
        policy, a party and an objective are none's.

        Most writers name it on top; a read names it in its request, a
        decision in the request it answers, a job in the job."""
        if ev.action in _TASK_ACTIONS:
            return self._about(ev)
        said = [self._says(ev)]
        for _ in range(3):
            for part in said:
                of = part.get("task_id")
                if isinstance(of, str) and of:
                    return of
            said = [part[k] for part in said for k in sorted(part)
                    if isinstance(part[k], dict)]
        return None

    def _misfiled_gaps(self, subject: str, *, records: bool) -> tuple:
        return tuple(
            f"seq {ev.seq}: a {ev.action} record is about "
            f"{self._about(ev)!r}, which it is folded for, and is filed under "
            f"{ev.target!r}; its writer files each under what it is about"
            for ev in self._misfiled
            if subject in (ev.target, self._about(ev))
            and (ev.action in _RECORD_ACTIONS) is records)

    def _misread_gaps(self, events) -> tuple:
        return tuple(
            f"seq {ev.seq}: a {ev.action} record in a form its writer does "
            f"not write: {'; '.join(self.misread[ev.seq])}. It is read as "
            "saying nothing there" for ev in events
            if ev.seq in self.misread)

    def window_note(self) -> str:
        """"" for a full index; a sentence naming the window otherwise.

        Attached to anything a reader might mistake for a complete answer.
        An audit that quietly answers about a slice is worse than one that
        refuses, because the reader cannot tell.
        """
        if self.window is None:
            return ""
        lo, hi = self.window
        end = "end" if hi is None else hi
        return (f"NOTE: this index covers seq {lo}..{end} only; events "
                "outside that window were not read")

    def _window_gap(self) -> tuple:
        """The note, as a gap of an explanation (AUD-287). What lies outside
        the window was not read, so nothing says that no link is missing: a
        withdrawal after it, or an execution before it, was simply not seen,
        and the explanation called itself complete."""
        return (self.window_note(),) if self.window is not None else ()

    # ---- time and position ranges --------------------------------------
    def between_seq(self, lo: int, hi: int) -> tuple:
        """Every event in a POSITION range, inclusive. The exact query.

        Position rather than wall time is the query that always means
        something: seq is the log's own order and two readers agree on it.
        """
        if hi < lo:
            raise ValueError(f"seq range [{lo}, {hi}] ends before it starts")
        return tuple(
            Step(ev.seq, ev.wall_time, ev.actor, ev.action,
                 f"{ev.action} on {ev.target}", dict(ev.payload))
            for ev in self.events if lo <= ev.seq <= hi)

    def between_wall(self, start: float, end: float) -> tuple:
        """Every event in a WALL-CLOCK range, inclusive of both ends.

        Offered because an incident arrives as a time, and refused as a
        basis for anything else: wall time on an event is what the writing
        machine's clock said, it is not ordered, and two events with the
        same stamp have no defined sequence. Use it to FIND a region and
        :meth:`between_seq` to reason about one.
        """
        if end < start:
            raise ValueError(
                f"wall range [{start}, {end}] ends before it starts")
        return tuple(
            Step(ev.seq, ev.wall_time, ev.actor, ev.action,
                 f"{ev.action} on {ev.target}", dict(ev.payload))
            for ev in self.events if start <= ev.wall_time <= end)

    # ---- cross-task ----------------------------------------------------
    def tasks_using_capability(self, capability_id: str) -> tuple:
        """Which tasks a grant was USED for, not merely issued against.

        Issuance names one task, and the question an incident asks is what
        the grant went on to touch. A read cites the grant that let it
        through. A run of a tool cites none, and is under the last one that
        whoever ran it had been given for that tool and that task.

        Every record that names a grant was one of its uses, and the first
        of those is its own: a grant that nobody used was answered with the
        task it was issued for, and the run that one let happen with nothing
        (AUD-368).
        """
        held: dict = {}
        out: dict = {}
        for ev in self.events:
            p, of, under = self._says(ev), self._task_of(ev), None
            if ev.action == "capability.issue":
                if p.get("action") == "EXECUTE_TOOL":
                    held[p.get("subject"), p.get("tool_id"), of] = \
                        p.get("capability_id")
            elif ev.action in _RUNS and p.get("outcome") != "DENIED":
                under = held.get((ev.actor, self._tool_run(ev), of))
            elif ev.action == "file.read" and p.get("allowed") is True:
                under = p.get("capability_id")
            if under is not None and under == capability_id:
                out.setdefault(of or ev.target, []).append(ev.seq)
        return tuple(sorted((tid, tuple(seqs)) for tid, seqs in out.items()))

    def _tool_run(self, ev) -> str | None:
        """The tool that ``ev`` says was run."""
        return self._says(ev).get("compensating_tool" if ev.action
                                  == "task.compensation" else "tool_id")

    def decisions_by_policy_version(self, policy_id: str,
                                    version: int) -> tuple:
        """Everything ONE published version of a policy decided.

        The cross-task question the row named: "what did this policy version
        decide". Matching on the version rather than the id, because a policy
        that has been republished has decided different things under each.
        """
        return tuple(
            step for step in self.decisions(policy_id=policy_id)
            if step.detail.get("version") == version)

    def tasks_touched_by(self, actor: str) -> tuple:
        """Every task one actor appears in, with the actions it took there.

        What a record of no task was filed under was listed as one: a
        history, a policy, a research objective (AUD-368)."""
        out: dict = {}
        for ev in self._by_actor.get(actor, ()):
            tid = self._task_of(ev)
            if tid is not None:
                out.setdefault(tid, set()).add(ev.action)
        return tuple(sorted((tid, tuple(sorted(acts)))
                            for tid, acts in out.items()))

    def tool_uses(self, tool_id: str) -> tuple:
        """Every execution of one tool, across every task: a task's own
        run, a second one by whoever verifies it, and an undo, each with how
        it ended where its record says so.

        A grant for the tool, a task made for it and a key bound to it were
        each counted as an execution, and an undo was not (AUD-368)."""
        out = []
        for ev in self.events:
            p = self._says(ev)
            if ev.action not in _RUNS or self._tool_run(ev) != tool_id:
                continue
            out.append(Step(
                ev.seq, ev.wall_time, ev.actor, ev.action,
                f"{ev.action} of {tool_id} on {self._about(ev)}"
                + (f" -> {p['outcome']}" if p.get("outcome") else ""),
                dict(p)))
        return tuple(out)

    # ---- queries -------------------------------------------------------
    def subjects(self) -> tuple:
        return tuple(sorted({*self._by_subject,
                             *(ev.target for ev in self._misfiled)}))

    def actors(self) -> tuple:
        return tuple(sorted(self._by_actor))

    def actions_by(self, actor: str) -> tuple:
        """Everything one actor did, in order. The 'who touched this' query."""
        return tuple(self._by_actor.get(actor, ()))

    def explain_task(self, task_id: str) -> Explanation:
        """Reconstruct why a task ended as it did, and say what is missing."""
        events = self._by_subject.get(task_id, [])
        misfiled = self._misfiled_gaps(task_id, records=False)
        if not events:
            return Explanation(task_id, "UNKNOWN", (),
                               (f"no records for {task_id!r}", *misfiled,
                                *self._window_gap()), ())

        steps = []
        outcome = "UNKNOWN"
        seen_actions = set()
        transitions: list = []
        for ev in events:
            seen_actions.add(ev.action)
            p = self._says(ev)
            if ev.action == "task.create":
                summary = (f"created for tool {p.get('tool_id')!r}, inputs "
                           f"{str(p.get('inputs_digest'))[:12]}")
                detail = {"tool_id": p.get("tool_id"),
                          "inputs_digest": p.get("inputs_digest")}
            elif ev.action == "task.transition":
                summary = (f"{p.get('src')} -> {p.get('dst')} "
                           f"as {p.get('role')}")
                if p.get("note"):
                    summary += f"  ({str(p['note'])[:80]})"
                outcome = p.get("dst", outcome)
                detail = {k: p.get(k) for k in
                          ("src", "dst", "role", "result_digest",
                           "executed_by")}
                transitions.append((ev.seq, p.get("src"), p.get("dst")))
            elif ev.action == "capability.issue":
                summary = (f"granted {p.get('subject')!r} "
                           f"{p.get('action')} on tool "
                           f"{p.get('tool_id')!r} scoped to {p.get('scope')}, "
                           f"expiring after seq {p.get('expires_after_seq')}")
                detail = {k: p.get(k) for k in
                          ("capability_id", "subject", "action", "tool_id",
                           "scope", "expires_after_seq")}
            elif ev.action == "task.execution":
                summary = (f"ran {p.get('tool_id')} v{p.get('tool_version')} "
                           f"-> {p.get('outcome')} "
                           f"(exit={p.get('exit_status')}, "
                           f"signal={p.get('signal_number')}, "
                           f"{p.get('duration_s', 0):.2f}s)")
                detail = {k: p.get(k) for k in
                          ("outcome", "tool_id", "tool_version", "tool_digest",
                           "exit_status", "signal_number", "determinism",
                           "limits", "stdout_digest", "stderr_digest",
                           "result_digest")}
            elif ev.action == "task.evidence":
                arts = p.get("artifacts", {})
                summary = f"captured {len(arts)} artifact(s) as evidence"
                detail = {"artifacts": arts}
            elif ev.action == "idempotency.bind":
                # The owner is the EVENT'S actor here too. Reporting the
                # payload's claim would let a forged binding name whoever it
                # liked as the submitter in the audit trail, which is the
                # shape that already bit this module once: the auditor read
                # an attacker-controlled field and told the reader the
                # attack had worked.
                summary = (
                    f"bound idempotency key {p.get('key')!r} for tool "
                    f"{p.get('tool_id')!r} to request "
                    f"{str(p.get('request_digest'))[:12]}, owned by "
                    f"{ev.actor!r}; a later submission of the same request "
                    "under this key resolves here and does not re-execute")
                detail = {"key": p.get("key"), "owner": ev.actor,
                          "tool_id": p.get("tool_id"),
                          "request_digest": p.get("request_digest"),
                          "job_id": p.get("job_id")}
            else:
                summary = f"{ev.action}"
                detail = dict(p)
            steps.append(Step(ev.seq, ev.wall_time, ev.actor, ev.action,
                              summary, detail))

        gaps = self._gaps(task_id, outcome, seen_actions, steps,
                          transitions)
        gaps += self._execution_count_gaps(task_id, steps)
        gaps += self._execution_phase_gaps(task_id, steps)
        gaps += self._party_gaps(task_id, steps)
        gaps += self._grant_gaps(task_id, steps)
        gaps += self._verdict_gaps(task_id, steps)
        gaps += self._misread_gaps(ev for ev in events
                                   if ev.action not in _RECORD_ACTIONS)
        gaps += misfiled + self._window_gap()
        actors = tuple(sorted({s.actor for s in steps}))
        return Explanation(task_id, outcome, tuple(steps), gaps, actors)

    def _execution_count_gaps(self, task_id: str,
                              steps: Sequence[Step]) -> tuple:
        """Did the work run more than once under one task identity?

        This is the question an idempotency claim actually rests on, and it
        is answerable from the log rather than from the ledger's own
        bookkeeping: one task, one execution record. A SUPPRESSED duplicate
        writes nothing -- that is the whole point of suppressing it -- so
        the evidence for "it did not run twice" is the absence of a second
        record here, not the presence of a note saying so.
        """
        runs = [s for s in steps if s.action == "task.execution"]
        if len(runs) <= 1:
            return ()
        seqs = ", ".join(str(s.seq) for s in runs)
        return (
            f"{task_id} has {len(runs)} execution records (seq {seqs}); one "
            "task identity ran the work more than once, so anything binding "
            "a key to this task is suppressing duplicates it already let "
            "through",)

    def _execution_phase_gaps(self, task_id: str,
                              steps: Sequence[Step]) -> tuple:
        """Execution records the lifecycle has no place for.

        The governed runner writes one in EXECUTING, between the tool's run
        and its outcome. One anywhere else -- after the verdict above all --
        names an executor for work that was not running, and the executor is
        what verification is judged against.

        And a completion is of the run of its own attempt, that completed
        (AUD-321). This printed how each run had ended, and a task completed
        on one that had failed was explained as complete.
        """
        found = []
        state = None
        run: tuple | None = None     # the attempt's: how it ended, its result
        for s in steps:
            if s.action == "task.transition":
                state = s.detail.get("dst")
                if state == "EXECUTING":
                    run = None
                elif state == "COMPLETED" and run is None:
                    found.append(
                        f"seq {s.seq}: {task_id} is completed by an attempt "
                        "that has no execution record; nothing says that its "
                        "tool was run")
                elif state == "COMPLETED" and run is not None and run != (
                        "COMPLETED", s.detail.get("result_digest")):
                    found.append(
                        f"seq {s.seq}: {task_id} is completed on a run "
                        f"recorded as {run[0]!r}, with result "
                        f"{str(run[1])[:12]}, where it cites "
                        f"{str(s.detail.get('result_digest'))[:12]}; a task "
                        "is completed on what its own run gave, if that "
                        "completed")
            elif s.action == "task.execution" and state == "EXECUTING":
                if run is not None:
                    found.append(
                        f"seq {s.seq}: a second execution record for one "
                        f"attempt at {task_id}; an attempt has one run, and "
                        "this one says again how it ended")
                else:
                    run = (s.detail.get("outcome"),
                           s.detail.get("result_digest"))
            elif s.action == "task.execution" and state != "EXECUTING":
                found.append(
                    f"seq {s.seq}: execution record by {s.actor!r} while "
                    f"{task_id} was {state!r}; the tool runs between "
                    "EXECUTING and its outcome, so this record was not "
                    "written through the gate")
        return tuple(found)

    def _stood(self, capability_id, at: int) -> bool:
        """Whether a grant, and each that it was delegated from, was recorded
        before ``at`` and had neither ended nor been revoked there."""
        seen: set = set()
        while capability_id not in seen:
            seen.add(capability_id)
            ev = self._granted.get(capability_id)
            if ev is None or ev.seq >= at or \
                    self._revoked.get(capability_id, at) < at:
                return False
            p = self._says(ev)
            end = p.get("expires_after_seq")
            if type(end) is not int or 0 <= end < at:
                return False
            if not p.get("parent_id"):
                return True
            capability_id = p["parent_id"]
        return False                       # delegated from itself

    def _grant_gaps(self, task_id: str, steps: Sequence[Step]) -> tuple:
        """Runs of a tool that nobody was let run (AUD-323).

        A finished task had to show a grant, and any that named it was one:
        the grant that its verifier reads under is on every task. This asks
        for the one that let whoever ran the tool run it: given to them, for
        this tool and this task, and in force where the work began. A run
        that was DENIED ran nothing."""
        found = []
        state, began = None, -1
        for s in steps:
            if s.action == "task.transition":
                state = s.detail.get("dst")
                if state == "EXECUTING":
                    began = s.seq
            elif s.action == "task.execution" and state == "EXECUTING" and \
                    s.detail.get("outcome") != "DENIED" and not any(
                        g.action == "capability.issue"
                        and g.detail["subject"] == s.actor
                        and g.detail["action"] == "EXECUTE_TOOL"
                        and g.detail["tool_id"] == s.detail.get("tool_id")
                        and self._stood(g.detail["capability_id"], began)
                        for g in steps):
                found.append(
                    f"seq {s.seq}: {s.actor!r} ran "
                    f"{s.detail.get('tool_id')!r} for {task_id}, and no "
                    "grant to run it was theirs and in force at seq "
                    f"{began}, where the work began; the gate asks for one "
                    "before the tool starts")
        return tuple(found)

    def _verdict_gaps(self, task_id: str, steps: Sequence[Step]) -> tuple:
        """What a VERIFIED verdict stands on that is not there: a check in a
        process of its own and, of a tool that promises the same bytes, a
        second run of it (AUD-371); and a read of each file that the run
        left, which found it as it was captured (AUD-380).

        Whoever gives the verdict makes both, once the task has completed,
        and under a grant of their own. The gate asks for neither, so a
        verdict without them, or against what they found, was permitted; and
        its explanation was complete."""
        found: list = []
        exact, checks = False, {}
        held: dict = {}
        read: dict = {}
        for s in steps:
            if s.action == "task.execution":
                exact = s.detail.get("determinism") == "BYTE_IDENTICAL"
            elif s.action == "task.evidence":
                held.update(s.detail.get("artifacts") or {})
            elif s.action == "file.read":
                read.setdefault(s.actor, {}).update(_found_at(s.detail))
            elif s.action in ("task.separate_verification",
                              "task.reexecution"):
                checks[s.actor, s.action] = s
            elif s.action != "task.transition":
                continue
            elif s.detail.get("dst") == "EXECUTING":
                held = {}
            elif s.detail.get("dst") == "COMPLETED":
                checks, read = {}, {}
            elif s.detail.get("dst") == "VERIFIED":
                apart = _unlike(held, read.get(s.actor, {}))
                if not held:
                    found.append(
                        f"seq {s.seq}: VERIFIED by {s.actor!r}, and nothing "
                        f"that the run of {task_id} left was captured")
                elif apart:
                    found.append(
                        f"seq {s.seq}: VERIFIED by {s.actor!r}, and no read "
                        f"of theirs found what was captured at {apart}")
                own = checks.get((s.actor, "task.separate_verification"))
                if own is None or own.detail.get("ok") is not True:
                    said = ("is recorded" if own is None else
                            f"says so: at seq {own.seq} it found "
                            f"{own.detail.get('findings')!r:.200}")
                    found.append(
                        f"seq {s.seq}: VERIFIED by {s.actor!r}, and no check "
                        f"of {task_id} by them in a process of its own "
                        f"{said}")
                again = checks.get((s.actor, "task.reexecution"))
                if exact and again is None:
                    found.append(
                        f"seq {s.seq}: VERIFIED by {s.actor!r}, and no "
                        f"second run of {task_id} by them is recorded; its "
                        "tool promises the same bytes, which is asked by "
                        "running it again")
                elif again is not None and not any(
                        g.action == "capability.issue"
                        and g.detail["subject"] == again.actor
                        and g.detail["action"] == "EXECUTE_TOOL"
                        and g.detail["tool_id"] == again.detail.get("tool_id")
                        and self._stood(g.detail["capability_id"], g.seq + 1)
                        for g in steps if g.seq < again.seq):
                    found.append(
                        f"seq {again.seq}: {again.actor!r} ran "
                        f"{again.detail.get('tool_id')!r} again for "
                        f"{task_id}, and no grant to run it was theirs")
        return tuple(found)

    def _gaps(self, task_id: str, outcome: str, seen: set,
              steps: Sequence[Step], transitions: list) -> tuple:
        """Structural holes in a chain. The question enforcement cannot ask."""
        gaps = []

        # A connected walk, the same check explain_record makes. Without it a
        # forged record naming a convenient src changes the OUTCOME this
        # method reports: a hostile campaign appended one claiming
        # EXECUTING -> TIMED_OUT against a task sitting in VERIFIED, the
        # projection refused it (correctly), and the audit still read the
        # task as TIMED_OUT because it took the last dst it saw.
        #
        # The two answers must not disagree. An auditor that reports a state
        # the enforcement path rejected is telling a reader the attack worked.
        expected = None
        for seq, src, dst in transitions:
            if expected is not None and src != expected:
                gaps.append(
                    f"seq {seq}: transition claims to start at {src!r} but "
                    f"the chain was at {expected!r}; a record whose starting "
                    "state the history does not agree with was not written "
                    "through the gate, and the outcome reported above is the "
                    "forged one")
            expected = dst
        for required in REQUIRED_RECORDS.get(outcome, ()):
            if required not in seen:
                gaps.append(
                    f"{outcome} without a {required} record: the transition "
                    "was permitted, but nothing supports it")

        if outcome == "VERIFIED":
            executed_by = None
            verified_by = None
            judged = -1
            for s in steps:
                if s.action == "task.execution" and verified_by is None:
                    # The durable statement of who ran the tool, made by the
                    # actor that ran it. This is the only source for it --
                    # up to the verdict: a record appended after it names
                    # nobody the verdict judged (_execution_phase_gaps
                    # reports it).
                    executed_by = s.actor
                elif s.action == "task.transition":
                    if s.detail.get("dst") == "COMPLETED":
                        # NOT s.detail["executed_by"]. This check exists to
                        # catch a history that did not go through the gate,
                        # and reading the forger's own field to decide
                        # whether the forger cheated answers no every time.
                        # The actor is who the log says moved it; a payload
                        # naming someone else is itself the finding.
                        if executed_by is None:
                            executed_by = s.actor
                        claimed = s.detail.get("executed_by")
                        if claimed and claimed != executed_by:
                            gaps.append(
                                f"seq {s.seq}: the completion names "
                                f"{claimed!r} as the executor, but the log "
                                f"shows {executed_by!r}; separation of duties "
                                "is judged against the executor, so a record "
                                "that renames one is choosing its own "
                                "verifier")
                    elif s.detail.get("dst") == "VERIFIED":
                        verified_by, judged = s.actor, s.seq
            if executed_by is not None and executed_by == verified_by:
                # Should be unreachable through the state machine. Checked
                # anyway: this reads the LOG, so it catches a history written
                # by something that did not go through the gate.
                gaps.append(
                    f"executor and verifier are both {executed_by!r}; the "
                    "state machine forbids this, so a log containing it was "
                    "not written through the gate")
            elif verified_by is not None:
                why = self._another_run(verified_by, executed_by, judged)
                if why is not None:
                    gaps.append(
                        f"seq {judged}: verified by {verified_by!r}, {why}; "
                        "the gate asks the directory for a verifier that is "
                        "another agent")
        return tuple(gaps)

    def _parties(self, at: int) -> dict:
        """instance -> (the agent it is a run of, its roles, where it had
        left or None), as the directory stood at ``at``."""
        known: dict = {}
        for ev in self._directory:
            if ev.seq >= at:
                break
            p = self._says(ev)
            who, name = p.get("identity"), str(p.get("instance_id"))
            if ev.action == "agent.register" and isinstance(who, dict):
                roles = who.get("roles")
                known.setdefault(str(who.get("instance_id")), (
                    str(who.get("agent_id")),
                    roles if isinstance(roles, list) else [], None))
            elif ev.action == "agent.retire" and name in known:
                agent, roles, left = known[name]
                known[name] = (agent, roles, ev.seq if left is None else left)
        return known

    def _no_part(self, who: str, role: str | None, at: int) -> str | None:
        """Why the directory, as it stood at ``at``, has no part for ``who``
        in ``role``, or None (AUD-336). A party nobody registered is taken
        for itself; ``role`` is None for an act it has no role for."""
        agent, roles, left = self._parties(at).get(who, (who, [role], None))
        if left is not None:
            return f"who had left at seq {left}"
        if role is not None and role not in roles:
            return f"who was registered in another role, not as {role}"
        return None

    def _another_run(self, judge: str, first, at: int) -> str | None:
        """Why ``judge`` is no second party to the work of ``first``, as the
        directory stood at ``at``, or None: a run of the same agent
        (AUD-331)."""
        known = self._parties(at)
        agent = known.get(judge, (judge,))[0]
        if known.get(first, (first,))[0] == agent:
            return (f"a run of agent {agent!r}, as is {first!r}, whose work "
                    "it is")
        return None

    def _party_gaps(self, task_id: str, steps: Sequence[Step]) -> tuple:
        """What was done for the task by a party that had left, or that the
        directory has registered for something else (AUD-336). The gate asks
        it of whoever submits, runs and verifies, and runs an undo."""
        parts = {"SUBMITTER": "PROPOSER", "WORKER": "EXECUTOR",
                 "VERIFIER": "VERIFIER"}
        found = []
        for s in steps:
            part = {"task.create": "PROPOSER", "task.execution": "EXECUTOR",
                    # an undo is a run of a tool, too (AUD-342)
                    "task.compensation.authorize": "EXECUTOR",
                    "task.transition": parts.get(str(s.detail.get("role")))
                    }.get(s.action)
            why = self._no_part(s.actor, part, s.seq) if part else None
            if why is not None:
                found.append(
                    f"seq {s.seq}: {s.action} of {task_id} by {s.actor!r}, "
                    f"{why}; the gate asks the directory for each party of a "
                    "task before it begins")
        return tuple(found)

    # ---- authority records ---------------------------------------------
    def records(self) -> tuple:
        """Every authority record id the history mentions."""
        return tuple(sorted(
            {self._says(ev).get("record_id") or ev.target
             for ev in self.events if ev.action in _RECORD_ACTIONS}))

    @cached_property
    def _origins(self) -> tuple:
        """``(left, state)``: for each digest, the tasks whose run left it
        and whose runner captured it while they executed, as an admission
        asks; and for each task the state that it is in at the end."""
        state: dict = {}
        ran: dict = {}
        left: dict = {}
        for ev in self.events:
            p = self._says(ev)
            of = p.get("task_id")
            if of is None:
                continue
            if ev.action == "task.transition":
                state[of] = p.get("dst")
                if state[of] == "EXECUTING":    # an attempt begins with none
                    ran.pop(of, None)
                    for made in left.values():
                        made.discard(of)
            elif ev.action == "task.execution":
                ran[of] = p.get("output_digests") or {}
            elif ev.action == "task.evidence" and ev.actor == _CAPTURER \
                    and state.get(of) == "EXECUTING":
                own = [v for v in ran.get(of, {}).values()
                       if isinstance(v, str)]
                for sha in (p.get("artifacts") or {}).values():
                    if isinstance(sha, str) and sha in own:
                        left.setdefault(sha, set()).add(of)
        return left, state

    def _made_by(self, sha: str) -> dict:
        """The tasks that left ``sha``, and the state each is in."""
        left, state = self._origins
        return {of: state[of] for of in sorted(left.get(sha, ()))}

    def _record_walks(self) -> dict:
        """record_id -> (proposer, final state name, declared dependencies).

        Built once per query over the whole history, because the dependency
        check is cross-record: a record cannot tell from its own events
        whether the thing it rests on is still canonical.
        """
        walks: dict = {}
        for ev in self.events:
            p = self._says(ev)
            rid = p.get("record_id")
            if not rid:
                continue
            if ev.action == ACT_RECORD_CREATE:
                walks.setdefault(rid, {"proposer": p.get("proposer"),
                                       "state": INITIAL.value,
                                       "depends_on": []})
                walks[rid]["proposer"] = p.get("proposer")
                walks[rid]["state"] = p.get("state", INITIAL.value)
                walks[rid]["depends_on"] += list(p.get("depends_on") or ())
            elif ev.action == ACT_RECORD_TRANSITION:
                w = walks.setdefault(rid, {"proposer": None, "state": None,
                                           "depends_on": []})
                w["state"] = p.get("dst")
            elif ev.action == ACT_RECORD_DEPEND:
                w = walks.setdefault(rid, {"proposer": None, "state": None,
                                           "depends_on": []})
                w["depends_on"] += list(p.get("depends_on") or ())
        return walks

    def explain_record(self, record_id: str) -> Explanation:
        """Reconstruct an authority record's history and say what is missing.

        The authority twin of :meth:`explain_task`. See the module docstring
        for why the three checks below are not redundant with the state
        machine that already permitted every transition.
        """
        events = [ev for ev in self._by_subject.get(record_id, [])
                  if ev.action in _RECORD_ACTIONS]
        misfiled = self._misfiled_gaps(record_id, records=True)
        if not events:
            return Explanation(record_id, "UNKNOWN", (),
                               (f"no authority records for {record_id!r}",
                                *misfiled, *self._window_gap()), ())

        steps = []
        outcome = "UNKNOWN"
        proposer = None
        created = False
        depends_on: list = []
        # THE CREATE IS READ AS THE STORE READS IT (AUD-033). The store
        # refuses a second create, a create in any state but PROPOSED, and
        # one whose payload names a proposer other than the actor that
        # appended it. Reading those fields as claimed let a forged history
        # be explained as complete: a record created straight into VERIFIED
        # read as VERIFIED, and a create naming someone else as proposer
        # chose whom separation of duties is judged against -- the field a
        # forger writes, the shape _gaps already refuses for tasks.
        forged: list = []
        for ev in events:
            p = self._says(ev)
            if ev.action == ACT_RECORD_CREATE:
                if created:
                    forged.append(
                        f"seq {ev.seq}: {record_id} is created a second time; "
                        "the store refuses a create of a record that exists, "
                        "so this history was not written through it")
                created = True
                proposer = ev.actor
                claimed = p.get("proposer")
                if claimed != ev.actor:
                    forged.append(
                        f"seq {ev.seq}: the create names {claimed!r} as the "
                        f"proposer but was appended by {ev.actor!r}; "
                        "separation of duties is judged against the "
                        "proposer, and the store refuses a create that "
                        "names anyone but its writer")
                outcome = p.get("state", INITIAL.value)
                if outcome != INITIAL.value:
                    forged.append(
                        f"seq {ev.seq}: {record_id} is created directly in "
                        f"{outcome}; every state after {INITIAL.value} is "
                        "reached by a transition the store authorizes, so "
                        "this history was not written through it, and the "
                        "outcome reported above is the forged one")
                depends_on += list(p.get("depends_on") or ())
                summary = (f"proposed as kind {p.get('kind')!r} in state "
                           f"{outcome}, citing "
                           f"{len(p.get('evidence') or {})} evidence key(s)")
                detail = {k: p.get(k) for k in
                          ("kind", "proposer", "state", "evidence",
                           "depends_on", "policy_id")}
            elif ev.action == ACT_RECORD_TRANSITION:
                summary = (f"{p.get('src')} -> {p.get('dst')} "
                           f"as {p.get('role')}")
                if p.get("stale_reason"):
                    summary += f"  ({str(p['stale_reason'])[:80]})"
                outcome = p.get("dst", outcome)
                detail = {k: p.get(k) for k in
                          ("src", "dst", "role", "evidence", "policy_id",
                           "stale_reason", "edge_reason")}
            else:                                    # ACT_RECORD_DEPEND
                added = list(p.get("depends_on") or ())
                depends_on += added
                summary = f"declared a dependency on {added}"
                detail = {"depends_on": added}
            steps.append(Step(ev.seq, ev.wall_time, ev.actor, ev.action,
                              summary, detail))

        gaps = tuple(forged) + self._record_gaps(
            record_id, outcome, steps, created=created, proposer=proposer,
            depends_on=depends_on) + self._misread_gaps(events) + \
            misfiled + self._window_gap()
        actors = tuple(sorted({s.actor for s in steps}))
        return Explanation(record_id, outcome, tuple(steps), gaps, actors)

    def _record_gaps(self, record_id: str, outcome: str,
                     steps: Sequence[Step], *,
                     created: bool, proposer, depends_on: list) -> tuple:
        """Holes only a reader of the whole history can see."""
        gaps = []
        if not created:
            gaps.append(
                f"{record_id} has transitions but no {ACT_RECORD_CREATE} "
                "record: its origin, proposer and initial evidence are "
                "unrecorded, so nothing establishes what was claimed")

        # A connected walk from PROPOSED. The store reads current state
        # before appending, so it CANNOT produce a discontinuity; one in the
        # log means the history was written around the store.
        expected = INITIAL.value if created else None
        kind = next((s.detail.get("kind") for s in steps
                     if s.action == ACT_RECORD_CREATE), None)
        cites: dict = {}
        for s in steps:
            brought = s.detail.get("evidence")
            brought = brought if isinstance(brought, dict) else {}
            had, cites = cites, {**cites, **brought}
            if s.action != ACT_RECORD_TRANSITION:
                part = "PROPOSER" if s.action == ACT_RECORD_CREATE else None
                why = self._no_part(s.actor, part, s.seq)
                if why is not None:
                    gaps.append(f"seq {s.seq}: {s.action} by {s.actor!r}, "
                                f"{why}; the store refuses it")
                continue
            src, dst = s.detail.get("src"), s.detail.get("dst")
            if expected is not None and src != expected:
                gaps.append(
                    f"seq {s.seq}: transition claims to start at {src!r} but "
                    f"the record was at {expected!r}; the store reads current "
                    "state before appending, so this history was not written "
                    "through it")
            expected = dst
            edge = _edge_for(src, dst)
            if edge is None:
                gaps.append(
                    f"seq {s.seq}: {src} -> {dst} is not an edge of the "
                    "authority state machine; no transition through check() "
                    "could have produced it")
                continue
            if edge.requires_distinct_actor and proposer is not None \
                    and s.actor == proposer:
                gaps.append(
                    f"seq {s.seq}: {s.actor!r} proposed {record_id} and also "
                    f"performed {src} -> {dst}, which requires a distinct "
                    "actor (I4); the state machine forbids this, so a log "
                    "containing it was not written through the gate")
            else:
                # Who the two are, and not only what they are called: asked
                # of a scientific result alone at first (AUD-331, AUD-341).
                role = s.detail.get("role")
                why = self._no_part(
                    s.actor, role if role == "VERIFIER" else None, s.seq)
                if why is None and edge.requires_distinct_actor:
                    why = self._another_run(s.actor, proposer, s.seq)
                if why is not None:
                    gaps.append(
                        f"seq {s.seq}: {src} -> {dst} by {s.actor!r}, {why}; "
                        "the store refuses it")
            if dst == State.PROMOTED.value and not (
                    s.detail.get("policy_id")
                    or (s.detail.get("evidence") or {}).get("policy_id")):
                gaps.append(
                    f"seq {s.seq}: promotion of {record_id} names no policy "
                    "(I5); nothing records under which rules it became "
                    "canonical")
            # The gate asks it of all that the record cites by then. This
            # asked it of what the move itself brought, and found a hole in
            # the promotion of every record that its verdict stays with.
            missing = sorted(edge.requires_evidence - set(cites))
            # policy_id may be carried on the record rather than repeated in
            # the transition's evidence; the dedicated check above covers it.
            missing = [m for m in missing
                       if not (m == "policy_id" and s.detail.get("policy_id"))]
            if missing:
                gaps.append(
                    f"seq {s.seq}: {src} -> {dst} requires evidence "
                    f"{missing}, and the record does not carry it (I6)")
            stale = sorted(k for k in edge.requires_fresh
                           if k in cites and cites[k] == had.get(k))
            if stale:
                gaps.append(
                    f"seq {s.seq}: {src} -> {dst} brings no {stale} of its "
                    "own; one that was there before is no verification made "
                    "by this move (I3)")
            others = not_its_own(edge, had, brought)
            if others:
                gaps.append(
                    f"seq {s.seq}: {src} -> {dst} brings evidence {others}, "
                    f"by {s.actor!r}; what {record_id} cites is its "
                    "proposer's, and this moved it on something else (I6)")

        # What it was read from, and checked in. To withdraw a run moves its
        # task, and the result only once somebody follows it: until then the
        # explanation of the result was complete (AUD-334).
        if kind == "scientific_result" and outcome in (
                State.VERIFIED.value, State.PROMOTED.value):
            for key in ("result_bundle", "verification_report"):
                made = self._made_by(str(cites.get(key)))
                if "VERIFIED" not in made.values():
                    gaps.append(
                        f"{record_id} is still {outcome} while no task that "
                        f"left its {key} stands VERIFIED ({made}); a result "
                        "follows a withdrawal only when a caller runs that, "
                        "so it rests on withdrawn work and no single "
                        "transition is wrong")

        # The cross-record hole. Nothing in store.py watches dependents.
        if outcome in _CANONICAL_NAMES and depends_on:
            walks = self._record_walks()
            for dep in sorted(set(depends_on)):
                w = walks.get(dep)
                if w is None:
                    gaps.append(
                        f"{record_id} is {outcome} but depends on {dep!r}, "
                        "which this history never created: canonical "
                        "authority resting on something unrecorded")
                elif w["state"] not in _CANONICAL_NAMES:
                    gaps.append(
                        f"{record_id} is still {outcome} while its dependency "
                        f"{dep!r} is {w['state']}; invalidation cascades only "
                        "when a caller runs it, so this is canonical "
                        "authority resting on withdrawn foundations and no "
                        "single transition is wrong")
        return tuple(gaps)

    def audit_records(self) -> tuple:
        """Explain every authority record. Gaps first."""
        return tuple(sorted((self.explain_record(r) for r in self.records()),
                            key=lambda e: (e.complete, e.subject)))

    # ---- policy ---------------------------------------------------------
    def decisions(self, *, subject: str | None = None,
                  action: str | None = None, resource: str | None = None,
                  policy_id: str | None = None,
                  allowed: bool | None = None) -> tuple:
        """Recorded policy decisions, oldest first, narrowed by any filter.

        Every filter is exact-match and conjunctive. Substring or pattern
        matching is deliberately absent: an auditor who half-matches a
        subject gets a confident answer about the wrong principal.
        """
        out = []
        for ev in self.events:
            if ev.action != ACT_POLICY_DECISION:
                continue
            d = self._says(ev).get("decision") or {}
            req = d.get("request") or {}
            if subject is not None and req.get("subject") != subject:
                continue
            if action is not None and req.get("action") != action:
                continue
            if resource is not None and req.get("resource") != resource:
                continue
            if policy_id is not None and d.get("policy_id") != policy_id:
                continue
            if allowed is not None and bool(d.get("allowed")) != allowed:
                continue
            out.append(Step(
                ev.seq, ev.wall_time, ev.actor, ev.action,
                f"{'ALLOW' if d.get('allowed') else 'DENY'} "
                f"{req.get('action')} on {req.get('resource')!r} for "
                f"{req.get('subject')!r} under "
                f"{d.get('policy_id')}@{d.get('version')} "
                f"[{d.get('rule_id') or 'no rule'}]: {d.get('reason')}",
                {**d, "decision_digest":
                 self._says(ev).get("decision_digest")}))
        return tuple(out)

    def denials(self, **filters) -> tuple:
        """What was refused. The query an incident starts with."""
        filters.pop("allowed", None)
        return self.decisions(allowed=False, **filters)

    def policy_versions(self, policy_id: str) -> tuple:
        """``(seq, version, digest)`` per publication, oldest first.

        Read from the log rather than from :class:`PolicyStore` on purpose:
        an auditor asking which document decided must not depend on a
        projection built by the same code whose decision is in question.
        """
        out = []
        for ev in self.events:
            if ev.action != ACT_POLICY_PUBLISH:
                continue
            doc = self._says(ev).get("document") or {}
            if doc.get("policy_id") != policy_id:
                continue
            out.append((ev.seq, doc.get("version"),
                        self._says(ev).get("policy_digest") or ""))
        return tuple(out)

    def explain_decision(self, at_seq: int) -> Explanation:
        """One decision, joined to the document version that made it.

        The join is the point. A decision record names a policy digest; the
        publication record holds the document. Checking that the digest
        matches a version this log actually published is what distinguishes
        a decision from an assertion that one was made.
        """
        ev = next((e for e in self.events
                   if e.seq == at_seq and e.action == ACT_POLICY_DECISION),
                  None)
        if ev is None:
            return Explanation(f"decision@{at_seq}", "UNKNOWN", (),
                               (f"no policy decision at seq {at_seq}",
                                *self._window_gap()), ())
        d = self._says(ev).get("decision") or {}
        made = (ev.payload or {}).get("decision")
        steps = [s for s in self.decisions() if s.seq == at_seq]
        gaps = [*self._misread_gaps([ev])]
        # A DECISION AND A DOCUMENT, EACH BY ITS OWN DIGEST (AUD-187). The
        # join below matched the digest a decision cites to the digest a
        # publication states, and neither statement was asked what it
        # hashes to: a publication stating one digest over a document that
        # hashes to another, cited by a decision, explained that decision
        # as complete. The policy store refuses both.
        if (ev.payload or {}).get("decision_digest") != _digest_or_none(
                {k: v for k, v in made.items() if k != "at_seq"}
                if isinstance(made, dict) else made):
            gaps.append(
                "the decision's stated digest is not its content's: what "
                "is recorded is not what was decided")
        published = self.policy_versions(d.get("policy_id") or "")
        cited = d.get("policy_digest")
        match = [(seq, ver, dg) for seq, ver, dg in published if dg == cited]
        for seq, ver, dg in published:
            if dg == cited:
                doc_ev = next(e for e in self.events if e.seq == seq)
                gaps += self._misread_gaps([doc_ev])
                held = _digest_or_none(
                    (doc_ev.payload or {}).get("document"))
                if held != dg:
                    gaps.append(
                        f"the publication at seq {seq} states the digest "
                        f"{dg[:12]}, but its document hashes to "
                        f"{str(held)[:12]}: the document that decided is "
                        "not the one the decision cites")
                steps.insert(0, Step(
                    seq, doc_ev.wall_time, doc_ev.actor, doc_ev.action,
                    f"published {d.get('policy_id')} version {ver} "
                    f"({dg[:12]}), the document that decided",
                    {"policy_digest": dg, "version": ver}))
        if not published:
            gaps.append(
                f"the decision cites policy {d.get('policy_id')!r}, which "
                "this log never published: the rules it was decided under "
                "are not in the history")
        elif not match:
            gaps.append(
                f"the decision cites policy digest "
                f"{str(d.get('policy_digest'))[:12]}, which matches no "
                f"version of {d.get('policy_id')!r} in this log "
                f"(published: {[v for _, v, _ in published]}); two documents "
                "with one id and version but different content is a "
                "tampering signature")
        elif match[0][1] != d.get("version"):
            gaps.append(
                f"the decision claims version {d.get('version')} but the "
                f"document with that digest was published as version "
                f"{match[0][1]}")
        withdrawn = next(
            (e for e in self.events if e.action == ACT_POLICY_WITHDRAW
             and self._says(e).get("policy_id") == d.get("policy_id")
             and e.seq < at_seq), None)
        if withdrawn is not None:
            gaps.append(
                f"policy {d.get('policy_id')!r} was withdrawn by "
                f"{withdrawn.actor!r} at seq {withdrawn.seq}, before this "
                "decision: a withdrawn policy decides nothing (D-2026-148)")
        # WHAT THE SECOND READER SAYS OF IT (AUD-366). The joins above hold
        # a decision to a document that some publication holds. Nothing
        # asked whether that was the version in force at its place, whether
        # it had ended, or whether its rules give this answer: an ALLOW by a
        # rule that the document has not, and one under a document published
        # after it, were explained as complete, where the policy store and
        # the second reader refuse them. It is asked where nothing above
        # found a hole, so that one cause is told once.
        second = None if gaps else self._second
        if second is not None:
            where = {at_seq, *(seq for seq, _, _ in match)}
            found = [n for n in second.anomalies if _spoken_of(n) in where]
            if not found and at_seq not in second.decisions:
                found = [f"seq {at_seq}: this decision was not come to"]
            gaps += [f"the second reader: {n}" for n in found]
        gaps += self._window_gap()
        return Explanation(
            f"decision@{at_seq}",
            "ALLOW" if d.get("allowed") else "DENY",
            tuple(steps), tuple(gaps),
            tuple(sorted({s.actor for s in steps})))

    def trace_artifact(self, digest: str) -> tuple:
        """Which tasks claim to have produced these bytes.

        Plural on purpose. Two tasks producing an identical artifact is
        normal for a deterministic tool and is exactly what a reader
        investigating a duplicate needs to see.
        """
        if not is_digest(digest):
            raise ValueError(
                f"{digest!r} is not a sha256 digest; artifacts are traced by "
                "content, not by name")
        out = []
        for ev in self.events:
            if ev.action != "task.evidence":
                continue
            p = self._says(ev)
            for rel, dg in (p.get("artifacts") or {}).items():
                if dg == digest:
                    out.append((p.get("task_id") or ev.target, rel, ev.seq))
        return tuple(sorted(out))

    def timeline(self) -> tuple:
        """Every event as a readable step. The incident-reconstruction view."""
        return tuple(
            Step(ev.seq, ev.wall_time, ev.actor, ev.action,
                 f"{ev.action} on {ev.target}", dict(ev.payload))
            for ev in self.events)

    # ---- metrics and emission ------------------------------------------
    def metrics(self) -> dict:
        """Counts an operator watches, derived from the log rather than kept.

        WHY DERIVED AND NOT COUNTED AS IT HAPPENS

        A counter incremented at the point of an event is a second record of
        that event, kept somewhere the log's guarantees do not reach: it
        drifts on a crash, resets on a restart, and disagrees with the
        history without anything noticing. These are folded from the same
        bytes every other answer here comes from, so a metric and an
        explanation cannot tell different stories.

        The cost is that this is O(n) in history, which is the correct trade
        for a number nobody polls in a loop. A caller that wants a cheap
        recent view builds a WINDOWED index and asks that.
        """
        by_action: dict = {}
        by_actor: dict = {}
        denials = 0
        refusals = 0
        for ev in self.events:
            by_action[ev.action] = by_action.get(ev.action, 0) + 1
            by_actor[ev.actor] = by_actor.get(ev.actor, 0) + 1
            p = ev.payload if isinstance(ev.payload, dict) else {}
            d = p.get("decision")
            # A policy's, and not an egress decision, which is recorded
            # under the same name; and what was refused wherever a record
            # says so, a read and a request by "allowed" (AUD-368).
            if ev.action == ACT_POLICY_DECISION and isinstance(d, dict) \
                    and d.get("allowed") is False:
                denials += 1
            if p.get("ok") is False or p.get("allowed") is False:
                refusals += 1
        return {
            "events": len(self.events),
            "head_seq": self.events[-1].seq if self.events else -1,
            "actions": dict(sorted(by_action.items())),
            "actors": dict(sorted(by_actor.items())),
            "distinct_actors": len(by_actor),
            "policy_denials": denials,
            "recorded_refusals": refusals,
            "window": list(self.window) if self.window else None,
        }

    def emit(self, sink, *, redactor=None) -> int:
        """Write every event to a structured SINK. Returns how many.

        WHAT A SINK IS AND IS NOT

        The log is the authority history and stays the only thing anything
        is decided from. A sink is a COPY, for somewhere an operator already
        watches -- a file a collector tails, a stream a CI job keeps. Nothing
        here reads a sink back, and nothing may: a second copy that could be
        cited would be a second history, and the one on disk is the one with
        a hash chain.

        Redacted on the way out, through the same coarse net the rest of this
        module uses, and then, record by record and not its payload alone,
        through ``redactor`` where one is given (AUD-248): it knows values,
        and a target or an actor can hold one. The net is the SECOND line of
        defence and is stated as such: the executor builds the child's
        environment rather than inheriting it, and raw tool output never
        enters the log, so a secret should not be there to redact. This runs
        anyway, because the cost of being wrong about that is a credential in
        a collector.
        """
        write = getattr(sink, "write", None)
        if not callable(write):
            raise TypeError(
                "a sink must have a write() method, got "
                f"{type(sink).__name__}")
        count = 0
        for ev in self.events:
            record = {
                "seq": ev.seq, "wall_time": ev.wall_time, "actor": ev.actor,
                "action": ev.action, "target": ev.target,
                "payload": redact(ev.payload),
            }
            if redactor is not None:
                record = redactor(record)
            write(json.dumps(record, sort_keys=True, default=str) + "\n")
            count += 1
        flush = getattr(sink, "flush", None)
        if callable(flush):
            flush()
        return count

    def audit_all(self) -> tuple:
        """Explain every task. Returns those with provenance gaps first."""
        seen = set()
        out = []
        for ev in self.events:
            tid = self._says(ev).get("task_id")
            if not tid and (ev.action in _TASK_ACTIONS or (
                    "task_id" in (ev.payload or {})
                    and ev.seq in self.misread)):
                tid = ev.target
            if tid and tid not in seen:
                seen.add(tid)
                out.append(self.explain_task(tid))
        return tuple(sorted(out, key=lambda e: (e.complete, e.subject)))
