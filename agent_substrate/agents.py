"""Several agents, and the separations that make more than one of them useful.

WHY TWO LABELS ON ONE CALL IS NOT TWO AGENTS

"Proposer" and "verifier" spelled as two strings passed to the same
uncontrolled function is one agent with a naming convention. The separation
only means something if the second party could have said no, and could have
said no for a reason the first party did not choose.

This module makes the parties addressable and the boundaries checkable:

  * every participating instance is REGISTERED, with the roles it may take;
  * an action names the instance that took it, and an instance may not act
    under another's identity;
  * messages between them are identified, attributed, ordered and
    append-only, with duplicate and stale delivery handled rather than
    assumed away;
  * a disagreement is a first-class outcome with a declared resolution rule,
    never "whichever wrote last".

HUMAN AUTHORITY IS A DIFFERENT KIND, NOT A STRONGER ROLE

Some decisions are not the agent's to make. Those are raised as an
:class:`Escalation`, and an escalation can only be answered by a principal
registered as :attr:`PrincipalKind.HUMAN`. No agent may answer one -- not a
more privileged agent, not one holding the REVIEWER role, not the one that
raised it.

WHAT THIS MODULE CANNOT DO, SAID PLAINLY

It cannot authenticate a human. ``PrincipalKind.HUMAN`` is a property of a
registration record, and the registration was made by somebody. What it gives
you is that the record exists, says who, is in the hash-chained log, and
cannot be created by an agent instance: only an already-registered human
principal, or the explicit out-of-band bootstrap, can register another human.
An installation that lets an agent perform the bootstrap has given the agent
human authority, and nothing in this file can prevent that -- it can only make
the moment it happened findable afterwards.

CONSEQUENTLY, THIS REPOSITORY HAS NO HUMAN DECISIONS

Nothing here fabricates one. An escalation raised in this repository stays
OPEN, and any workflow that depends on an answer stays blocked. That is the
correct behaviour for a mechanism whose input does not exist yet, and it is
why the escalation states are visible rather than implicit.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import FrozenSet, NamedTuple

from . import actions
from .canonical import digest, is_digest
from .events import (
    EventLogError, projection_fold, projection_load, require_extends,
)
from .roles import ACTIONS as ROLE_ACTIONS, RoleError, RoleView, enforced

ACT_AGENT_REGISTER = "agent.register"
ACT_AGENT_RETIRE = "agent.retire"
ACT_MESSAGE = "agent.message"
ACT_CLAIM = "agent.claim"
class Notifier:
    """Where an escalation goes once it is durable. A contract, not a queue.

    WHY THIS IS AN INTERFACE AND NOT AN IMPLEMENTATION

    "Deliver to a person" is not a thing this repository can do. There is no
    address book, no mail transport, no pager, and inventing one would be a
    channel that looks like delivery and reaches nobody -- which is worse
    than the query-only state it replaced, because at least that state was
    visible as a gap.

    What CAN be done is to make delivery a named, replaceable seam with a
    stated contract, and to ship the sinks that are honest here: one that
    writes a line an operator or a CI job can actually see
    (:class:`StreamNotifier`), and one that records what it was handed so a
    test can assert delivery happened (:class:`RecordingNotifier`).

    THE CONTRACT

    * called AFTER the escalation is durable in the log, never before;
    * may raise: the caller survives it and records the failure. A sink that
      fails must not cost the escalation, because losing the record to save
      the notification is backwards;
    * must not write to the log, mutate the escalation, or answer it. A
      delivery channel that can answer is a channel that can decide, and an
      escalation exists precisely because the decision was not the software's
      to make.
    """

    def escalation_raised(self, escalation) -> None:
        raise NotImplementedError


class StreamNotifier(Notifier):
    """Write one line per escalation to a stream. The honest minimum.

    stderr by default, because that is where an operator running the
    workflow is already looking and where a CI job's log will keep it.
    """

    def __init__(self, stream=None):
        self._stream = stream

    def escalation_raised(self, escalation) -> None:
        import sys
        stream = self._stream if self._stream is not None else sys.stderr
        stream.write(
            f"ESCALATION {escalation.escalation_id} on task "
            f"{escalation.task_id}: {escalation.question} "
            f"[{'/'.join(escalation.options)}] raised by "
            f"{escalation.raised_by}\n")
        stream.flush()


class RecordingNotifier(Notifier):
    """Keep what it was handed, in order. For tests and for assertions."""

    def __init__(self):
        self.delivered: list = []

    def escalation_raised(self, escalation) -> None:
        self.delivered.append(escalation)


ACT_ESCALATION = "agent.escalation"
ACT_ESCALATION_ANSWER = "agent.escalation.answer"

#: Message bodies are carried by digest, not inline. A bus that stores bodies
#: is a second copy of everything anyone ever said, under the log's retention.
MAX_MESSAGE_SUBJECT = 200


class AgentError(Exception):
    """Base class. Every failure here is fail-closed."""


class IdentityError(AgentError):
    """The acting instance is not who it says, or may not take this role."""


class MessageError(AgentError):
    """The message cannot be accepted."""


class ConflictError(AgentError):
    """Two agents disagree and no declared rule resolves it."""


class EscalationError(AgentError):
    """The escalation cannot be raised or answered as asked."""


class PrincipalKind(str, Enum):
    """WHAT is acting. Distinct from which role it is taking."""

    AGENT = "AGENT"
    #: A person. Only a HUMAN may answer an escalation.
    HUMAN = "HUMAN"
    #: Automatic transitions with no author: expiry, invalidation.
    SYSTEM = "SYSTEM"


class AgentRole(str, Enum):
    """What an instance may do. An instance may hold several; each is named."""

    PROPOSER = "PROPOSER"
    EXECUTOR = "EXECUTOR"
    VERIFIER = "VERIFIER"
    AUDITOR = "AUDITOR"
    #: Judges a disagreement or answers an escalation. Held by humans here.
    REVIEWER = "REVIEWER"
    SCHEDULER = "SCHEDULER"


#: Roles that must not be held by the same instance for one task. Each pair is
#: a separation somebody could otherwise defeat by holding both.
INCOMPATIBLE: tuple = (
    (AgentRole.EXECUTOR, AgentRole.VERIFIER),
    (AgentRole.PROPOSER, AgentRole.VERIFIER),
    (AgentRole.PROPOSER, AgentRole.REVIEWER),
    (AgentRole.EXECUTOR, AgentRole.REVIEWER),
)


@dataclass(frozen=True)
class AgentIdentity:
    """One participating instance. Identity is the pair, not the name.

    ``agent_id`` names the software; ``instance_id`` names this run of it. Two
    runs of the same agent are two parties for the purpose of ordering and
    attribution, and one party for the purpose of separation of duties -- an
    agent that restarts has not become somebody else.
    """

    agent_id: str
    instance_id: str
    kind: PrincipalKind
    roles: FrozenSet[AgentRole]
    registered_seq: int = -1
    retired_seq: int = -1
    #: Who registered this identity. For a HUMAN, this is the chain of trust.
    registered_by: str = ""

    def body(self) -> dict:
        return {"agent_id": self.agent_id, "instance_id": self.instance_id,
                "kind": self.kind.value,
                "roles": sorted(r.value for r in self.roles),
                "registered_by": self.registered_by}

    def digest(self) -> str:
        return digest(self.body())

    def to_record(self) -> dict:
        rec = self.body()
        rec.update({"registered_seq": self.registered_seq,
                    "retired_seq": self.retired_seq})
        return rec

    def is_active(self, at_seq: int) -> bool:
        """Active STRICTLY BEFORE the retirement event.

        Retirement is not a lease. A lease says "valid through seq N" because
        its holder was promised that much time; a retirement says "as of seq
        N this party has left", and the event that records it is already
        after they have gone. Written with ``<=`` first, which let a retired
        instance act once more -- exactly once, at the moment it mattered.
        """
        return self.retired_seq < 0 or at_seq < self.retired_seq

    def may(self, role: AgentRole) -> bool:
        return role in self.roles


def identity(*, agent_id: str, instance_id: str, kind: PrincipalKind, roles,
             registered_by: str = "") -> AgentIdentity:
    """Construct an identity, refusing role combinations that defeat a
    separation."""
    for name, value in (("agent_id", agent_id), ("instance_id", instance_id)):
        if not isinstance(value, str) or not value:
            raise IdentityError(f"{name} must be a non-empty str")
    if not isinstance(kind, PrincipalKind):
        raise IdentityError(f"kind must be a PrincipalKind, got {kind!r}")
    role_set = frozenset(roles)
    if not role_set:
        raise IdentityError(
            "an identity with no roles can do nothing and is refused rather "
            "than registered; an empty role set is a mistake, not a policy")
    for r in role_set:
        if not isinstance(r, AgentRole):
            raise IdentityError(f"role must be an AgentRole, got {r!r}")
    for a, b in INCOMPATIBLE:
        if a in role_set and b in role_set:
            raise IdentityError(
                f"{instance_id!r} would hold both {a.value} and {b.value}. "
                "Holding both defeats the separation they exist to create: "
                "the second party could not have said no for a reason the "
                "first did not choose.")
    return AgentIdentity(agent_id=agent_id, instance_id=instance_id,
                         kind=kind, roles=role_set,
                         registered_by=registered_by)


def identity_from_record(rec: dict) -> AgentIdentity:
    if not isinstance(rec, dict):
        raise IdentityError(f"identity record is {type(rec).__name__}")
    known = {"agent_id", "instance_id", "kind", "roles", "registered_by",
             "registered_seq", "retired_seq"}
    unknown = set(rec) - known
    if unknown:
        raise IdentityError(
            f"identity record carries unknown fields {sorted(unknown)}; "
            "refusing to project an identity this version does not fully "
            "understand")
    if not isinstance(rec.get("roles", []), list):
        # A number, a boolean or null was iterated and raised TypeError out
        # of the directory's replay, in nobody's words (AUD-177, as AUD-061).
        raise IdentityError("identity record's roles are not a list")
    try:
        return identity(
            agent_id=rec["agent_id"], instance_id=rec["instance_id"],
            kind=PrincipalKind(rec["kind"]),
            roles={AgentRole(r) for r in rec["roles"]},
            registered_by=rec.get("registered_by", ""))
    except (KeyError, ValueError) as exc:
        raise IdentityError(f"identity record is invalid: {exc}") from exc


@dataclass(frozen=True)
class Message:
    """One durable communication between instances."""

    message_id: str
    sender_instance: str
    recipient_agent: str
    task_id: str
    subject: str
    #: The body, by digest. Never inline -- see MAX_MESSAGE_SUBJECT.
    body_digest: str
    sent_seq: int = -1
    in_reply_to: str | None = None
    delivered_to: tuple = ()

    def to_record(self) -> dict:
        return {"message_id": self.message_id,
                "sender_instance": self.sender_instance,
                "recipient_agent": self.recipient_agent,
                "task_id": self.task_id, "subject": self.subject,
                "body_digest": self.body_digest, "sent_seq": self.sent_seq,
                "in_reply_to": self.in_reply_to,
                "delivered_to": list(self.delivered_to)}


#: The dimensions of a message that its ``message_id`` NAMES. A second record
#: reusing an id must agree on every one of them or it is a different message
#: wearing the same name.
#:
#: WHY THIS IS A LIST AND NOT "the body". The reducer compared ``body_digest``
#: alone, so a redelivery could keep the bytes and silently change who sent
#: it, who it was for, which task it belonged to, what it was about, and what
#: it was a reply to -- five dimensions -- and the second record was then
#: DISCARDED as a duplicate. Two records claiming one identity with different
#: semantics, and nothing anywhere said so.
#:
#: ``sent_seq`` and ``delivered_to`` are deliberately absent: the log assigns
#: the first and delivery accumulates the second, so neither is part of what
#: the id names.
MESSAGE_IMMUTABLE: tuple = (
    "message_id", "sender_instance", "recipient_agent", "task_id",
    "subject", "body_digest", "in_reply_to",
)


def message_identity_conflict(first: Message, second: Message) -> str:
    """The first immutable dimension on which two same-id messages disagree.

    Empty string when they are the same message. Returns ONE field rather
    than all of them because the first disagreement is the one an operator
    acts on, and because a test that changes one field at a time can then
    assert which invariant caught it.
    """
    for name in MESSAGE_IMMUTABLE:
        a, b = getattr(first, name), getattr(second, name)
        if a != b:
            return (f"{name} was {a!r} and is now {b!r}")
    return ""


def _unsendable(msg: Message, sent: dict) -> str | None:
    """Why the directory does not hold ``msg``, or None; ``sent`` is what it
    holds already.

    A message carries its body by digest, its subject is a line of text, and
    a reply answers a message that was sent. send() asked this and no replay
    did: a message in the open, appended past it, was delivered (AUD-269)."""
    if not is_digest(msg.body_digest):
        return ("a message body is carried by digest; a bus that stored "
                "bodies would be a second copy of everything anyone said")
    if not isinstance(msg.subject, str):
        # A list was sent, and the second reader refuses it (AUD-229).
        return f"a message's subject is text, not {type(msg.subject).__name__}"
    if len(msg.subject) > MAX_MESSAGE_SUBJECT:
        return (f"its subject is {len(msg.subject)} chars, above "
                f"{MAX_MESSAGE_SUBJECT}")
    if msg.in_reply_to is not None and msg.in_reply_to not in sent:
        return f"it replies to {msg.in_reply_to!r}, which was never sent"
    return None


def message_from_record(rec: dict) -> Message:
    """Rebuild a message from a log payload, validating its shape.

    A record carries JSON types: lists rather than tuples, strings rather
    than enums. ``Message(**rec)`` looks like it works and produces an object
    whose fields have the wrong types, which then fails somewhere else --
    which is how the escalation state ended up being a ``str`` that was asked
    for its ``.value``.
    """
    if not isinstance(rec, dict):
        raise MessageError(f"message record is {type(rec).__name__}")
    known = set(Message.__dataclass_fields__)
    unknown = set(rec) - known
    if unknown:
        raise MessageError(
            f"message record carries unknown fields {sorted(unknown)}; "
            "refusing to project a message this version does not fully "
            "understand")
    delivered = rec.get("delivered_to", [])
    if not isinstance(delivered, (list, tuple)) or not all(
            isinstance(i, str) and i for i in delivered):
        # tuple() made a string its characters and a dict its keys
        # (AUD-181).
        raise MessageError(
            "message record's delivered_to is not a list of instance ids")
    for name in ("message_id", "recipient_agent", "task_id", "in_reply_to"):
        # Any value was taken for each: a message that no reply can name, to
        # nobody, for no task; and a list raised TypeError where it was
        # looked up (AUD-374).
        value = rec.get(name)
        if name in rec and (not isinstance(value, str) or not value) \
                and (name, value) != ("in_reply_to", None):
            raise MessageError(
                f"message record's {name} is {value!r:.80}, which names "
                "nothing")
    try:
        return Message(
            message_id=rec["message_id"],
            sender_instance=rec["sender_instance"],
            recipient_agent=rec["recipient_agent"], task_id=rec["task_id"],
            subject=rec["subject"], body_digest=rec["body_digest"],
            sent_seq=rec.get("sent_seq", -1),
            in_reply_to=rec.get("in_reply_to"),
            delivered_to=tuple(delivered))
    except (KeyError, TypeError) as exc:
        raise MessageError(f"message record is malformed: {exc}") from exc


class ConflictRule(str, Enum):
    """How a disagreement is resolved. Declared per subject; never defaulted.

    There is deliberately no LAST_WRITER_WINS. It is the rule people reach for
    and it makes the outcome depend on scheduling, which is the one input
    nobody chose.
    """

    #: A human must decide. The default for anything that matters.
    REQUIRE_HUMAN = "REQUIRE_HUMAN"
    #: Identical claims from N distinct agents carry it: two runs of one
    #: agent are one party.
    REQUIRE_QUORUM = "REQUIRE_QUORUM"
    #: A named role's claim wins over other roles'.
    PREFER_ROLE = "PREFER_ROLE"


@dataclass(frozen=True)
class Claim:
    """One instance's assertion about one subject, by content digest."""

    claim_id: str
    task_id: str
    subject: str
    value_digest: str
    by_instance: str
    role: AgentRole
    claimed_seq: int = -1

    def to_record(self) -> dict:
        return {"claim_id": self.claim_id, "task_id": self.task_id,
                "subject": self.subject, "value_digest": self.value_digest,
                "by_instance": self.by_instance, "role": self.role.value,
                "claimed_seq": self.claimed_seq}


@dataclass(frozen=True)
class Resolution:
    """The outcome of comparing claims. Always explicit about which rule."""

    resolved: bool
    subject: str
    rule: ConflictRule | None
    value_digest: str | None
    reason: str
    claims: tuple = ()

    def to_record(self) -> dict:
        return {"resolved": self.resolved, "subject": self.subject,
                "rule": self.rule.value if self.rule else None,
                "value_digest": self.value_digest, "reason": self.reason,
                "claims": [c.claim_id for c in self.claims]}


class EscalationState(str, Enum):
    """Where a question for a human is."""

    OPEN = "OPEN"
    ANSWERED = "ANSWERED"
    #: The asker no longer needs it.
    WITHDRAWN = "WITHDRAWN"


@dataclass(frozen=True)
class Escalation:
    """A decision that is not the agent's to make."""

    escalation_id: str
    task_id: str
    question: str
    raised_by: str
    state: EscalationState = EscalationState.OPEN
    #: Options offered. A free-text answer is refused: an escalation whose
    #: answer cannot be checked against what was asked is a conversation.
    options: tuple = ()
    answer: str | None = None
    answered_by: str | None = None
    answer_reason: str = ""
    raised_seq: int = -1
    answered_seq: int = -1

    def to_record(self) -> dict:
        return {"escalation_id": self.escalation_id, "task_id": self.task_id,
                "question": self.question, "raised_by": self.raised_by,
                "state": self.state.value, "options": list(self.options),
                "answer": self.answer, "answered_by": self.answered_by,
                "answer_reason": self.answer_reason,
                "raised_seq": self.raised_seq,
                "answered_seq": self.answered_seq}


def escalation_from_record(rec: dict) -> Escalation:
    """Rebuild an escalation from a log payload, validating its shape."""
    if not isinstance(rec, dict):
        raise EscalationError(f"escalation record is {type(rec).__name__}")
    known = set(Escalation.__dataclass_fields__)
    unknown = set(rec) - known
    if unknown:
        raise EscalationError(
            f"escalation record carries unknown fields {sorted(unknown)}; "
            "refusing to project an escalation this version does not fully "
            "understand")
    # What escalate() refuses, refused on replay (AUD-181): a question that
    # asks nothing, options that are not a list of names, and fewer than two
    # of them. tuple() made "approve" seven options, a dict its keys, and an
    # answer was then checked against those.
    if not isinstance(rec.get("escalation_id"), str) or \
            not rec["escalation_id"]:
        raise EscalationError("escalation record names no escalation_id")
    if not isinstance(rec.get("question"), str) or \
            not rec["question"].strip():
        raise EscalationError("escalation record asks nothing")
    options = rec.get("options", [])
    if not isinstance(options, (list, tuple)) or not all(
            isinstance(o, str) and o for o in options):
        raise EscalationError(
            "escalation record's options are not a list of non-empty "
            "strings")
    if len(set(options)) < 2:
        raise EscalationError(
            f"escalation record offers {len(set(options))} distinct "
            "option(s); escalate() refuses fewer than two, and an answer "
            "that cannot be checked against what was asked is not a "
            "decision")
    try:
        return Escalation(
            escalation_id=rec["escalation_id"], task_id=rec["task_id"],
            question=rec["question"], raised_by=rec["raised_by"],
            state=EscalationState(rec.get("state", "OPEN")),
            options=tuple(options),
            answer=rec.get("answer"), answered_by=rec.get("answered_by"),
            answer_reason=rec.get("answer_reason", ""),
            raised_seq=rec.get("raised_seq", -1),
            answered_seq=rec.get("answered_seq", -1))
    except (KeyError, TypeError, ValueError) as exc:
        raise EscalationError(
            f"escalation record is malformed: {exc}") from exc


class AgentDirectory:
    """Who is participating, what they may do, and everything they said.

    A projection of the log, like everything else here: an instance that is
    not in the log did not participate, whatever it claims about itself.
    """

    def __init__(self, log, *, notifier=None, roles=None):
        self.log = log
        #: The role registry this directory is held to, if any: who a party
        #: is that it names is not for anybody to say (AUD-345).
        self.roles = enforced(log, roles)
        self._role_view = (None if self.roles is None
                           else RoleView(self.roles))
        self._identities: dict = {}
        self._messages: dict = {}
        self._claims: dict = {}
        self._escalations: dict = {}
        #: Where a raised escalation is DELIVERED, or None to file only.
        #: See :class:`Notifier` for what a sink must promise.
        self.notifier = notifier
        #: ``(escalation_id, error)`` for notifications the sink refused.
        self._undelivered: list = []
        self._at_seq = -1
        #: The last sequence folded, whatever its action -- what a catch-up
        #: starts after. ``_at_seq`` is the last record THIS projection
        #: recognised, which is what its gates read.
        self._folded_through = -1
        #: The hash of the record at ``_folded_through``: what a catch-up
        #: holds the log to (events.require_extends).
        self._folded_hash: str | None = None
        self._anchor = None

    # ---- projection ----------------------------------------------------
    @projection_load
    def load(self) -> "AgentDirectory":
        report, events = self.log.read_verified()
        report.raise_if_bad()
        self._identities = {}
        self._messages = {}
        self._claims = {}
        self._escalations = {}
        self._role_view = None if self.roles is None else RoleView(self.roles)
        self._at_seq = -1
        self._folded_through = -1
        self._folded_hash = None
        for ev in events:
            self.apply(ev)
        self._anchor = report.verified_anchor
        return self

    @projection_fold
    def _fold_new(self) -> None:
        """Fold what other writers appended since this directory last read.

        O(new) from the anchor, as the proposal ingress and the scheduler
        do; a whole verified read when there is no anchor or it no longer
        describes the bytes at its offset."""
        if self._anchor is not None:
            try:
                events, self._anchor = self.log.advance(self._anchor)
            except EventLogError:
                self._anchor = None
            else:
                require_extends(events, self._folded_through,
                                self._folded_hash, after=self._anchor)
                for ev in events:
                    if ev.seq > self._folded_through:
                        self.apply(ev)
                return
        report, events = self.log.read_verified()
        report.raise_if_bad()
        require_extends(events, self._folded_through, self._folded_hash)
        for ev in events:
            if ev.seq > self._folded_through:
                self.apply(ev)
        self._anchor = report.verified_anchor

    def _append_decided(self, decide):
        """Re-read, re-check and write under the writer lock (D-2026-147).

        Every writer here checked its rules against the projection it had
        loaded and then appended. Two people answering one escalation each
        passed the "still OPEN" check against their own view, both answers
        were written, each was told its decision stood -- and every later
        load() refused the history, because the second answer rewrites a
        decision already recorded. ``decide`` runs after the fold, with the
        lock held, so the loser of a race is refused before anything is
        written. It returns the append keywords, or raises. The record is
        then put to :meth:`apply` before its bytes are written, which refuses
        what no ``decide`` asked about (AUD-229).
        """
        def under_lock(head_seq):
            self._fold_new()
            return decide()

        ev = self.log.append_decided(
            under_lock, judge=lambda ev: self.apply(ev, commit=False))
        self.apply(ev)
        return ev

    @actions.asks_filing("agents", AgentError)
    def apply(self, ev, *, commit: bool = True) -> bool:
        """Fold one event, or refuse it. True when it was this directory's.
        Without ``commit`` it is judged and nothing is folded."""
        if commit and ev.seq > self._folded_through:
            self._folded_through, self._folded_hash = ev.seq, ev.hash
        p = ev.payload
        if (commit and self._role_view is not None
                and ev.action in ROLE_ACTIONS):
            try:
                self._role_view.fold(ev)
            except RoleError as exc:
                raise IdentityError(str(exc)) from exc
            return False
        if ev.action == ACT_AGENT_REGISTER:
            rec = p.get("identity")
            if not isinstance(rec, dict):
                # in this directory's own words, not a KeyError (AUD-061)
                raise IdentityError(f"seq {ev.seq}: agent.register carries "
                                    "no identity record")
            ident = identity_from_record(rec)
            if ident.instance_id in self._identities:
                raise IdentityError(
                    f"seq {ev.seq}: instance {ident.instance_id!r} registered "
                    "twice; a second registration could quietly widen the "
                    "roles the first one was given")
            # THE REGISTRAR IS THE EVENT'S ACTOR, AND THE HUMAN RULE IS
            # ENFORCED HERE TOO.
            #
            # register() refuses to let a non-human register a HUMAN, and
            # says why: "one step from answering its own escalations". That
            # refusal lived on the write path alone, so it was advice. A
            # hostile agent appended the identical record, replay accepted a
            # HUMAN principal with registered_by='' -- and then answered its
            # own escalation through the invented confederate, satisfying
            # both halves of the human gate it was supposed to be stopped by.
            #
            # registered_by comes from ev.actor rather than the payload for
            # the same reason the executor comes from the execution record:
            # a field the registrant writes cannot establish who admitted it.
            self._check_may_register(ident, by=ev.actor, seq=ev.seq)
            claimed_by = rec.get("registered_by", "")
            if claimed_by and claimed_by != ev.actor:
                raise IdentityError(
                    f"seq {ev.seq}: the record says {ident.instance_id!r} was "
                    f"registered by {claimed_by!r}, but it was appended by "
                    f"{ev.actor!r}. Who admitted a principal is the log's to "
                    "say, not the record's.")
            if not commit:
                return True
            self._identities[ident.instance_id] = replace(
                ident, registered_by=ev.actor, registered_seq=ev.seq)
        elif ev.action == ACT_AGENT_RETIRE:
            iid = p.get("instance_id")
            if not isinstance(iid, str) or not iid:
                raise IdentityError(f"seq {ev.seq}: a retirement names no "
                                    "instance")
            if iid not in self._identities:
                # A raw KeyError here leaks the projection's internals and
                # skips the domain error every other refusal in this module
                # raises. An authority API fails on purpose or not at all.
                raise IdentityError(
                    f"seq {ev.seq}: retirement names {iid!r}, which was "
                    "never registered; a record about a principal that does "
                    "not exist is not a fact about this system")
            # EXISTENCE FIRST, THEN AUTHORITY. Asking who may retire a
            # principal that was never admitted answers a question about the
            # wrong problem, and the message an operator reads would name
            # authority when the actual fault is a name that does not exist.
            self._check_may_retire(iid, by=ev.actor, seq=ev.seq)
            if not commit:
                return True
            self._identities[iid] = replace(self._identities[iid],
                                            retired_seq=ev.seq)
        elif ev.action == ACT_MESSAGE:
            rec = p.get("message")
            if not isinstance(rec, dict):
                raise MessageError(f"seq {ev.seq}: agent.message carries no "
                                   "message record")
            msg = message_from_record(rec)
            # WHO SENT IT IS THE EVENT'S ACTOR.
            #
            # The claim branch below has always checked this, in these words:
            # a record is attributed to the instance that recorded it. The
            # message branch did not, so one principal could append a message
            # attributed to another -- and messages are what a later reader
            # uses to reconstruct who told whom what.
            #
            # send() binds actor=sender_instance, so no honest write can
            # produce the mismatch. That is exactly why the reducer had to
            # check it: the only records that can differ are the ones that
            # did not come through send().
            if msg.sender_instance != ev.actor:
                raise MessageError(
                    f"seq {ev.seq}: message {msg.message_id!r} says it was "
                    f"sent by {msg.sender_instance!r} but was appended by "
                    f"{ev.actor!r}; a message is attributed to the instance "
                    "that recorded it")
            self._acting(ev.actor, "send a message", seq=ev.seq)
            if msg.message_id in self._messages:
                # Duplicate delivery is expected and is a no-op, not an
                # error: a retrying sender must not be able to change what it
                # said by saying it again. "What it said" is every dimension
                # the id names, not only the body -- see MESSAGE_IMMUTABLE.
                first = self._messages[msg.message_id]
                why = message_identity_conflict(first, msg)
                if why:
                    raise MessageError(
                        f"seq {ev.seq}: message {msg.message_id!r} was "
                        f"already sent and this record differs: {why}. A "
                        "redelivery repeats a message; a record reusing an "
                        "id to say something else is a rewrite")
                return True
            refused = _unsendable(msg, self._messages)
            if refused is not None:
                raise MessageError(f"seq {ev.seq}: message "
                                   f"{msg.message_id!r}: {refused}")
            if not commit:
                return True
            self._messages[msg.message_id] = replace(msg, sent_seq=ev.seq)
        elif ev.action == ACT_CLAIM:
            # WHO MADE THE CLAIM IS THE ACTOR, AND THE ROLE IS CHECKED.
            #
            # claim() calls require(by_instance, role) -- registered, active,
            # and actually holding the role. The replay did neither and took
            # both fields from the payload, so a forged claim could be
            # attributed to any instance in any role. Claims are what conflict
            # detection compares, so an attributable-to-anyone claim is a way
            # to manufacture or suppress a disagreement between two
            # "independent" parties.
            claimed_by = p.get("by_instance")
            if claimed_by != ev.actor:
                raise ConflictError(
                    f"seq {ev.seq}: claim {p.get('claim_id')!r} says it was "
                    f"made by {claimed_by!r} but was appended by "
                    f"{ev.actor!r}; a claim is attributed to the instance "
                    "that recorded it")
            lacking = [k for k in ("claim_id", "task_id", "subject",
                                   "value_digest")
                       if not isinstance(p.get(k), str)]
            if lacking:
                raise ConflictError(f"seq {ev.seq}: a claim record lacks "
                                    f"{lacking}")
            try:
                role = AgentRole(p.get("role"))
            except ValueError:
                raise ConflictError(
                    f"seq {ev.seq}: claim {p['claim_id']!r} names the role "
                    f"{p.get('role')!r}, which is no role this directory "
                    "knows") from None
            self.require(ev.actor, role, at_seq=ev.seq)
            if not p["claim_id"] or not is_digest(p["value_digest"]):
                # claim() refuses prose for a value: two claims are compared
                # by digest, and resolve() read this one as a value nobody
                # else could agree with (AUD-204).
                raise ConflictError(
                    f"seq {ev.seq}: claim {p['claim_id']!r} names its value "
                    f"as {p['value_digest']!r}; a claim has a name, and "
                    "names its value by digest")
            claim = Claim(claim_id=p["claim_id"], task_id=p["task_id"],
                          subject=p["subject"],
                          value_digest=p["value_digest"],
                          by_instance=ev.actor,
                          role=role, claimed_seq=ev.seq)
            if claim.claim_id in self._claims:
                raise ConflictError(
                    f"seq {ev.seq}: claim {claim.claim_id!r} recorded twice")
            if not commit:
                return True
            self._claims[claim.claim_id] = claim
        elif ev.action == ACT_ESCALATION:
            rec = p.get("escalation")
            if not isinstance(rec, dict):
                raise EscalationError(f"seq {ev.seq}: agent.escalation "
                                      "carries no escalation record")
            esc = escalation_from_record(rec)
            # WHO RAISED IT IS THE EVENT'S ACTOR.
            #
            # The answer side of this record was repaired first, and the
            # creation side was left taking raised_by from the payload -- so
            # an agent could open an escalation attributed to anybody,
            # including a HUMAN. That is false attribution, and it is also a
            # denial vector: the raiser may not answer their own escalation,
            # so naming a person as the raiser is a way to stop that person
            # answering it.
            #
            # Same discipline as the claim branch below and the answer branch
            # above. escalate() binds actor=raised_by, so only a record that
            # never went through it can differ.
            if esc.raised_by != ev.actor:
                raise EscalationError(
                    f"seq {ev.seq}: escalation {esc.escalation_id!r} says it "
                    f"was raised by {esc.raised_by!r} but was appended by "
                    f"{ev.actor!r}; an escalation is attributed to whoever "
                    "raised it, and the payload may repeat that but not "
                    "establish it")
            # RAISING A QUESTION IS NOT ANSWERING IT (AUD-201).
            #
            # The record has the fields an answer fills, and they were folded
            # as written. One record, appended by an agent in its own name,
            # raised ANSWERED with the answer it wanted and a person named as
            # having given it, was that person's decision here -- past every
            # check the answer branch below makes, because no answer was ever
            # recorded -- and compensate() ran an external undo on it. An
            # escalation is raised OPEN and unanswered, as escalate() writes
            # it, and moves only by an answer or a withdrawal.
            if (esc.state is not EscalationState.OPEN
                    or esc.answer is not None or esc.answered_by is not None
                    or esc.answer_reason or esc.answered_seq != -1):
                raise EscalationError(
                    f"seq {ev.seq}: escalation {esc.escalation_id!r} is "
                    f"raised {esc.state.value}, answered {esc.answer!r} by "
                    f"{esc.answered_by!r}; raising a question is not "
                    "answering it, and a person answers in a record of "
                    "their own")
            if esc.raised_by not in self._identities:
                raise EscalationError(
                    f"seq {ev.seq}: escalation {esc.escalation_id!r} is "
                    f"raised by {esc.raised_by!r}, which was never "
                    "registered; an instance that is not in the log did not "
                    "ask anything")
            self._acting(ev.actor, "raise an escalation", seq=ev.seq)
            if esc.escalation_id in self._escalations:
                raise EscalationError(
                    f"seq {ev.seq}: escalation {esc.escalation_id!r} raised "
                    "twice")
            if not commit:
                return True
            self._escalations[esc.escalation_id] = replace(
                esc, raised_seq=ev.seq)
        elif ev.action == ACT_ESCALATION_ANSWER:
            eid = p.get("escalation_id")
            if not isinstance(eid, str) or not eid:
                raise EscalationError(f"seq {ev.seq}: an answer names no "
                                      "escalation")
            # RE-AUTHORIZE ON REPLAY. This used to assign the record's own
            # fields, so one appended line let an AGENT answer its own
            # escalation: the HUMAN-principal check and the not-the-asker
            # check both live on the write path, and a reducer that trusts
            # the payload makes both advisory.
            #
            # "No arrangement of roles substitutes for a person" is the
            # strongest claim this module makes. It cannot rest on a field
            # the answering party writes.
            cur = self._escalations.get(eid)
            if cur is None:
                raise EscalationError(
                    f"seq {ev.seq}: answer for escalation {eid!r}, which "
                    "this history never opened")
            if cur.state is not EscalationState.OPEN:
                raise EscalationError(
                    f"seq {ev.seq}: escalation {eid!r} is "
                    f"{cur.state.value}; answering it again would rewrite a "
                    "decision that was already recorded")
            try:
                dst = EscalationState(p.get("state"))
            except ValueError:
                raise EscalationError(
                    f"seq {ev.seq}: escalation {eid!r} is moved to "
                    f"{p.get('state')!r}, which is no state an escalation "
                    "has") from None
            if dst not in (EscalationState.ANSWERED,
                           EscalationState.WITHDRAWN):
                # AN ANSWER CLOSES THE QUESTION OR IT IS NOT AN ANSWER
                # (AUD-060). One that left the escalation OPEN was taken
                # here: it recorded a person's answer on a question still
                # open, and the next answer replaced it. answer() and
                # withdraw() never write one, and the second reader refuses
                # it.
                raise EscalationError(
                    f"seq {ev.seq}: escalation {eid!r} is moved to "
                    f"{dst.value}, which is neither answered nor withdrawn; "
                    "an answer that leaves the question open is not a "
                    "decision")
            if dst is EscalationState.WITHDRAWN:
                # A withdrawal is a different act from an answer: the ASKER
                # says they no longer need the decision, and no human is
                # claimed to have made one. Only the asker may do it.
                if ev.actor != cur.raised_by:
                    raise EscalationError(
                        f"seq {ev.seq}: escalation {eid!r} was raised by "
                        f"{cur.raised_by!r}; {ev.actor!r} may not withdraw "
                        "it")
                self._acting(ev.actor, "withdraw an escalation", seq=ev.seq)
                if not commit:
                    return True
                self._escalations[eid] = replace(
                    cur, state=dst, answer_reason=p.get("reason", ""),
                    answered_seq=ev.seq)
                self._at_seq = ev.seq
                return True
            answered_by = p.get("answered_by")
            # THE PAYLOAD NAMES THE DECIDER. THE HEADER NAMES THE WRITER.
            #
            # Every check below this line interrogates `answered_by`: that it
            # is registered, that it is a HUMAN, that it is not the asker.
            # All of them were satisfied by a record an AGENT wrote naming a
            # person in its payload, because nothing compared the two. This
            # module exists to say that no agent may answer an escalation,
            # and an agent could answer one by writing the person's name.
            #
            # The withdraw branch immediately above already checks
            # `ev.actor`. So did the capability root, the idempotency owner
            # and the task executor. The answer -- the one record in this
            # system that is supposed to carry a human decision -- was the
            # place the comparison was missing.
            #
            # This does NOT authenticate anybody. `ev.actor` is still a
            # string the writer chose, and the log file is still the trust
            # boundary. What it establishes is that the record's account of
            # who decided cannot differ from the log's account of who wrote
            # it, so the two can never be played against each other.
            if answered_by != ev.actor:
                raise EscalationError(
                    f"seq {ev.seq}: the record names {answered_by!r} as "
                    f"answering escalation {eid!r} but was appended by "
                    f"{ev.actor!r}. An escalation is answered by whoever "
                    "writes the answer; a record that gets to name somebody "
                    "else lets an agent sign a person's decision.")
            if answered_by not in self._identities:
                raise EscalationError(
                    f"seq {ev.seq}: {answered_by!r} answered escalation "
                    f"{eid!r} and is not a registered principal")
            ident = self._identities[answered_by]
            if not ident.is_active(ev.seq):
                raise EscalationError(
                    f"seq {ev.seq}: {answered_by!r} was retired after seq "
                    f"{ident.retired_seq} and may not answer escalation "
                    f"{eid!r}. A principal that has left cannot be the "
                    "person a decision is attributed to.")
            if ident.kind is not PrincipalKind.HUMAN:
                raise EscalationError(
                    f"seq {ev.seq}: {answered_by!r} is a "
                    f"{ident.kind.value} principal and may not answer an "
                    "escalation. An escalation exists because the decision "
                    "was not the agent's to make; holding a role does not "
                    "change what kind of thing is deciding.")
            if answered_by == cur.raised_by:
                raise EscalationError(
                    f"seq {ev.seq}: {answered_by!r} raised escalation "
                    f"{eid!r} and may not also answer it")
            if p.get("answer") not in cur.options:
                raise EscalationError(
                    f"seq {ev.seq}: answer {p.get('answer')!r} is not one of "
                    f"{list(cur.options)}; an answer that cannot be checked "
                    "against what was asked is a note, not a decision")
            if ev.target != cur.task_id:
                raise EscalationError(                      # AUD-390
                    f"seq {ev.seq}: the answer to escalation {eid!r}, which "
                    f"is of task {cur.task_id!r}, is filed under "
                    f"{ev.target!r:.80}")
            if not commit:
                return True
            self._escalations[eid] = replace(
                cur, state=dst,
                answer=p.get("answer"), answered_by=answered_by,
                answer_reason=p.get("reason", ""), answered_seq=ev.seq)
        else:
            refusal = actions.unknown_refusal(ev)
            if refusal is not None:
                raise AgentError(refusal)
            return False
        self._at_seq = ev.seq
        return True

    # ---- identity ------------------------------------------------------
    def _check_may_register(self, ident: AgentIdentity, *, by: str,
                            seq: int | None = None) -> None:
        """May ``by`` admit ``ident``? Or raise.

        ONE function, called by both the write path and the replay. They had
        this rule in only one of the two places, and the gap was exploitable
        end to end -- so the rule lives here and neither caller carries a
        copy that could drift.

        Registering a HUMAN principal requires an already-registered human,
        or the explicit bootstrap sentinel. An agent that could register a
        human could grant itself human authority in one step, which would
        make every escalation in the system answerable by the thing it was
        protecting against.

        A name this log never registered may admit an agent. One that it
        registered and saw leave admits nobody (AUD-268). And under a role
        registry a party that it names is admitted by
        :meth:`_speaks_for` alone (AUD-345).
        """
        if by == BOOTSTRAP:
            return
        registrar = self._identities.get(by)
        if registrar is not None:
            self._acting(by, f"register a {ident.kind.value} principal",
                         seq=seq)
        self._speaks_for(by, ident.instance_id, "register", seq)
        if ident.kind is not PrincipalKind.HUMAN:
            return
        if registrar is None or registrar.kind is not PrincipalKind.HUMAN:
            where = f"seq {seq}: " if seq is not None else ""
            raise IdentityError(
                f"{where}{by!r} may not register a HUMAN principal: only an "
                "already-registered human, or the explicit "
                f"{BOOTSTRAP!r} bootstrap, can. An agent that could "
                "do this would be one step from answering its own "
                "escalations.")

    def _check_may_retire(self, instance_id: str, *, by: str,
                          seq: int | None = None) -> None:
        """May ``by`` retire ``instance_id``? Or raise.

        ONE function for both paths, for the same reason
        :meth:`_check_may_register` is one function: the rule that lives in
        two places is the rule that drifts.

        WHAT WAS HERE BEFORE: nothing. Admission was guarded and removal was
        not, on either path, so any string could retire any principal --
        including every HUMAN in the log. Reproduced before this existed: an
        AGENT retired a HUMAN and a fresh replay agreed the person was gone.

        WHO MAY:

        * the instance itself, which is somebody standing down;
        * whoever admitted it, which is the mirror of admitting;
        * any HUMAN who is still active, or the out-of-band bootstrap.

        AND THE ASYMMETRY THAT MATTERS: a HUMAN principal may be retired
        ONLY by a human or by itself. :meth:`_check_may_register` already
        says an agent that could admit a human would be one step from
        answering its own escalations. An agent that can retire humans is
        the same reasoning from the other end -- it edits the membership of
        the set the human gate is drawn from, and does it by subtraction
        instead of addition.

        ONCE, AND BY NOBODY WHO HAS LEFT (AUD-268). A second retirement moved
        the first: the party was active again for the time between the two,
        and what it had done there was valid after all. And whoever had
        admitted a party could still retire it after leaving.
        """
        target = self._identities.get(instance_id)
        actor = self._identities.get(by)
        where = f"seq {seq}: " if seq is not None else ""
        if target is not None and target.retired_seq >= 0:
            raise IdentityError(
                f"{where}{instance_id!r} left at seq {target.retired_seq}; a "
                "party leaves once, and a second retirement would have it "
                "here until now")
        if by == BOOTSTRAP or by == instance_id:
            return
        if actor is not None:
            self._acting(by, f"retire {instance_id!r}", seq=seq)
        actor_is_live_human = (actor is not None
                               and actor.kind is PrincipalKind.HUMAN)
        self._speaks_for(by, instance_id, "retire", seq)
        if (target is not None and target.kind is PrincipalKind.HUMAN
                and not actor_is_live_human):
            raise IdentityError(
                f"{where}{by!r} may not retire the HUMAN principal "
                f"{instance_id!r}: only another active human, the principal "
                f"itself, or the explicit {BOOTSTRAP!r} bootstrap can. "
                "Removing humans from the log is how an agent empties the "
                "set the human gate is drawn from.")
        if target is not None and target.registered_by == by:
            return
        if actor_is_live_human:
            return
        raise IdentityError(
            f"{where}{by!r} may not retire {instance_id!r}, which was "
            f"admitted by {getattr(target, 'registered_by', None)!r}. A "
            "principal is retired by whoever admitted it, by itself, or by "
            "an active human.")

    def _speaks_for(self, by: str, who: str, what: str,
                    seq: int | None) -> None:
        """May ``by`` say who ``who`` is, or that it has left? Or raise.

        Under a role registry the directory's word shuts a party out: whoever
        submits, runs or judges is asked whether it is registered to, whose
        run it is and whether it has left. The registry says from outside the
        log who may act, and anybody could be the first to register a name
        that it grants a role, for something else or as a run of another
        agent, and have it leave. A party is registered once and leaves for
        good, so that was the end of the grant (AUD-345). A party that the
        registry names speaks for itself, and the bootstrap or an active
        human speaks for it.

        Asked of the record, where it stands: one of this directory's own is
        put to :meth:`apply` before it is written.
        """
        if (seq is None or self._role_view is None or by == who
                or not self._role_view.names(who, seq)):
            return
        actor = self._identities.get(by)
        if actor is not None and actor.kind is PrincipalKind.HUMAN:
            return                          # and active: _acting has asked
        raise IdentityError(
            f"seq {seq}: {by!r} may not {what} {who!r}, whom the role "
            "registry names: who it is and that it has left is said by "
            f"itself, by an active human or by the explicit {BOOTSTRAP!r} "
            "bootstrap. Anybody else could take its grant away in one "
            "record.")

    def register(self, ident: AgentIdentity, *, by: str) -> AgentIdentity:
        """Record a participating instance. See :meth:`_check_may_register`."""
        ident = replace(ident, registered_by=by)

        def decide():
            if ident.instance_id in self._identities:
                raise IdentityError(
                    f"instance {ident.instance_id!r} is already registered; "
                    "a second registration could quietly widen the roles "
                    "the first one was given")
            self._check_may_register(ident, by=by)
            return {"actor": by, "action": ACT_AGENT_REGISTER,
                    "target": ident.instance_id,
                    "payload": {"identity": ident.to_record()}}

        self._append_decided(decide)
        return self.get(ident.instance_id)

    def retire(self, instance_id: str, *, by: str, reason: str) -> None:
        def decide():
            self.get(instance_id)
            self._check_may_retire(instance_id, by=by)
            return {"actor": by, "action": ACT_AGENT_RETIRE,
                    "target": instance_id,
                    "payload": {"instance_id": instance_id,
                                "reason": reason}}

        self._append_decided(decide)

    def get(self, instance_id: str) -> AgentIdentity:
        try:
            return self._identities[instance_id]
        except KeyError:
            raise IdentityError(
                f"instance {instance_id!r} is not registered; an instance "
                "that is not in the log did not participate, whatever it "
                "claims about itself") from None

    def _acting(self, instance_id: str, what: str, *,
                seq: int | None = None) -> AgentIdentity:
        """Who does ``what``, or a refusal: it is registered and has not left.

        Retirement used to refuse a party every ROLE, and nothing else. It
        still sent messages, raised questions for a person, admitted agents
        and retired others (AUD-268). ``seq`` is the record's, on replay."""
        ident = self.get(instance_id)
        at = self._at_seq if seq is None else seq
        if not ident.is_active(at):
            raise IdentityError(
                f"instance {instance_id!r} was retired after seq "
                f"{ident.retired_seq}, and the log is at {at}: it may not "
                f"{what}. A party that has left does nothing more.")
        return ident

    def require(self, instance_id: str, role: AgentRole, *,
                at_seq: int | None = None) -> AgentIdentity:
        """The gate. Raises unless this instance may take this role now."""
        ident = self._acting(instance_id, f"act as {role.value}", seq=at_seq)
        if not ident.may(role):
            raise IdentityError(
                f"instance {instance_id!r} holds "
                f"{sorted(r.value for r in ident.roles)} and may not act as "
                f"{role.value}")
        return ident

    def instances(self) -> tuple:
        return tuple(sorted(self._identities.values(),
                            key=lambda i: i.instance_id))

    # ---- messages ------------------------------------------------------
    def send(self, *, message_id: str, sender_instance: str,
             recipient_agent: str, task_id: str, subject: str,
             body_digest: str, in_reply_to: str | None = None) -> Message:
        """Send a message. Duplicates are no-ops; rewrites are refused, and
        so is one that :func:`_unsendable` names: asked of the record, before
        it is written and again on every replay."""
        msg = Message(message_id=message_id, sender_instance=sender_instance,
                      recipient_agent=recipient_agent, task_id=task_id,
                      subject=subject, body_digest=body_digest,
                      in_reply_to=in_reply_to)

        class _AlreadySent(Exception):
            pass

        def decide():
            # That the sender is here is asked of the record, by apply().
            existing = self._messages.get(message_id)
            if existing is not None:
                # Compared across every dimension the id names, for the same
                # reason the reducer is: a resend that keeps the bytes and
                # changes the recipient is not a resend.
                why = message_identity_conflict(existing, msg)
                if why:
                    raise MessageError(
                        f"message {message_id!r} was already sent and this "
                        f"differs: {why}. A resend repeats a message; "
                        "reusing an id to say something else is a rewrite, "
                        "and the bus is append-only")
                raise _AlreadySent()
            return {"actor": sender_instance, "action": ACT_MESSAGE,
                    "target": recipient_agent,
                    "payload": {"message": msg.to_record()}}

        try:
            self._append_decided(decide)
        except _AlreadySent:
            pass
        return self._messages[message_id]

    def inbox(self, agent_id: str, *, task_id: str | None = None) -> tuple:
        """Messages for an agent, in log order. Ordering is the log's."""
        return tuple(sorted(
            (m for m in self._messages.values()
             if m.recipient_agent == agent_id
             and (task_id is None or m.task_id == task_id)),
            key=lambda m: m.sent_seq))

    def deliverable(self, agent_id: str, instance_id: str, *,
                    at_seq: int | None = None,
                    superseded_tasks: frozenset = frozenset()) -> tuple:
        """Messages this instance may still act on, and why the rest cannot.

        Returns ``(deliverable, refused)`` where ``refused`` is a tuple of
        ``(message, reason)``. Refusals are RETURNED rather than raised
        because a bus that throws on the first stale message stops delivering
        the good ones behind it.
        """
        seq = self._at_seq if at_seq is None else at_seq
        ident = self._identities.get(instance_id)
        ok: list = []
        refused: list = []
        for msg in self.inbox(agent_id):
            if ident is None:
                refused.append((msg, "recipient instance is not registered"))
            elif ident.agent_id != agent_id:
                # Whoever asked was given it: that the instance is one of the
                # agent's was the caller's word (AUD-270).
                refused.append((msg, (
                    f"it is to {agent_id!r}, and {instance_id!r} is a run of "
                    f"{ident.agent_id!r}")))
            elif not ident.is_active(seq):
                refused.append((msg, (
                    f"recipient was retired after seq {ident.retired_seq}; "
                    "a message to a party that has left is not delivered to "
                    "whoever replaced them")))
            elif msg.task_id in superseded_tasks:
                refused.append((msg, (
                    f"task {msg.task_id!r} was superseded; acting on this "
                    "would apply a decision to work that no longer exists")))
            else:
                ok.append(msg)
        return tuple(ok), tuple(refused)

    # ---- claims and conflict -------------------------------------------
    def claim(self, *, claim_id: str, task_id: str, subject: str,
              value_digest: str, by_instance: str, role: AgentRole) -> Claim:
        if not is_digest(value_digest):
            raise ConflictError(
                "a claim names its value by digest, so two claims can be "
                "compared without comparing prose")
        if not claim_id or not all(isinstance(v, str) for v in (
                claim_id, task_id, subject)):
            # Written, it left a history no directory could load (AUD-204).
            raise ConflictError(
                "a claim has a name, a task and a subject, each of them "
                f"text; got {claim_id!r}, {task_id!r} and {subject!r}")

        def decide():
            # Whether the instance may act in this role is asked of the
            # record itself before it is written, by apply().
            if claim_id in self._claims:
                raise ConflictError(f"claim {claim_id!r} is already recorded")
            return {"actor": by_instance, "action": ACT_CLAIM,
                    "target": task_id,
                    "payload": {"claim_id": claim_id, "task_id": task_id,
                                "subject": subject,
                                "value_digest": value_digest,
                                "by_instance": by_instance,
                                "role": role.value}}

        self._append_decided(decide)
        return self._claims[claim_id]

    def claims_about(self, task_id: str, subject: str) -> tuple:
        return tuple(sorted(
            (c for c in self._claims.values()
             if c.task_id == task_id and c.subject == subject),
            key=lambda c: (c.claimed_seq, c.claim_id)))

    def resolve(self, *, task_id: str, subject: str, rule: ConflictRule,
                quorum: int = 2,
                prefer: AgentRole | None = None) -> Resolution:
        """Compare claims under a DECLARED rule. Never last-writer-wins."""
        # Validated FIRST, before the agreement shortcut. A rule missing the
        # parameter it needs is malformed whether or not the data happens to
        # agree today, and finding that out only on the day they disagree is
        # finding it out in the worst place.
        if rule is ConflictRule.REQUIRE_QUORUM:
            if (not isinstance(quorum, int) or isinstance(quorum, bool)
                    or quorum < 2):
                raise ConflictError("quorum must be an int >= 2")
        if rule is ConflictRule.PREFER_ROLE and not isinstance(prefer,
                                                              AgentRole):
            raise ConflictError(
                "PREFER_ROLE needs the role it prefers; a preference with no "
                "subject is not a rule")

        claims = self.claims_about(task_id, subject)
        if not claims:
            return Resolution(False, subject, rule, None,
                              "no claims to resolve", ())

        # COUNTED FIRST, AND BY AGENT (AUD-311). One claim names one value,
        # so it was returned as agreed before anybody was counted, and the
        # first party to speak was a quorum of two. Where the values
        # differed, two runs of one agent were two of the quorum.
        if rule is ConflictRule.REQUIRE_QUORUM:
            by_value: dict = {}
            for c in claims:
                by_value.setdefault(c.value_digest, set()).add(
                    self.get(c.by_instance).agent_id)
            winners = sorted(v for v, who in by_value.items()
                             if len(who) >= quorum)
            if len(winners) == 1:
                return Resolution(
                    True, subject, rule, winners[0],
                    f"{quorum} distinct agents agree", claims)
            if len(winners) > 1:
                raise ConflictError(
                    f"{subject!r}: {len(winners)} values each reached quorum "
                    f"{quorum}; a rule that can select two answers has not "
                    "resolved anything")
            return Resolution(
                False, subject, rule, None,
                f"no value reached quorum {quorum}", claims)

        values = {c.value_digest for c in claims}
        if len(values) == 1:
            return Resolution(
                True, subject, rule, next(iter(values)),
                f"{len(claims)} claim(s) agree", claims)

        # isinstance, not just the rule: validated above, restated so the
        # role is a role here and not "a role or None"
        if rule is ConflictRule.PREFER_ROLE and isinstance(prefer, AgentRole):
            preferred = [c for c in claims if c.role is prefer]
            pvalues = {c.value_digest for c in preferred}
            if len(pvalues) == 1:
                return Resolution(
                    True, subject, rule, next(iter(pvalues)),
                    f"the {prefer.value} claim decides", claims)
            if len(pvalues) > 1:
                return Resolution(
                    False, subject, rule, None,
                    f"{len(pvalues)} {prefer.value} instances disagree with "
                    "each other; the preference cannot break a tie inside "
                    "the preferred role", claims)
            return Resolution(
                False, subject, rule, None,
                f"no {prefer.value} claim exists", claims)

        return Resolution(
            False, subject, rule, None,
            f"{len(values)} conflicting values; REQUIRE_HUMAN means this "
            "waits for a person, and no agent may substitute for one",
            claims)

    # ---- escalation ----------------------------------------------------
    def escalate(self, *, escalation_id: str, task_id: str, question: str,
                 raised_by: str, options: tuple) -> Escalation:
        """Raise a decision that is not the agent's to make, and DELIVER it.

        Raising used to end at the log. An open escalation was visible to
        anyone who ran a query and to nobody who did not, which for a thing
        that blocks work until a person acts means it is not raised, it is
        filed. The difference matters most in exactly the case escalation
        exists for: nobody is looking.

        So a registered :class:`Notifier` is called for every escalation.
        Delivery is best-effort BY CONSTRUCTION and the code says so rather
        than pretending: a sink that raises must not undo an escalation that
        is already durable in the log, because losing the record to save the
        notification is backwards. Failures are recorded on the notifier and
        reported by :meth:`undelivered`, so "nobody was told" is a question
        with an answer.
        """
        if not isinstance(question, str) or not question.strip():
            raise EscalationError("an escalation must ask something")
        if not isinstance(options, (list, tuple)) or not all(
                isinstance(o, str) and o for o in options):
            # A string offered its letters: "approve" became a, p, r, o, v
            # and e (AUD-181).
            raise EscalationError(
                "an escalation's options are a list of non-empty strings, "
                f"not {type(options).__name__}")
        opts = tuple(dict.fromkeys(options))
        if len(opts) < 2:
            raise EscalationError(
                "an escalation must offer at least two options; a question "
                "with one answer is a notification, and it should not block "
                "anything")
        esc = Escalation(escalation_id=escalation_id, task_id=task_id,
                         question=question, raised_by=raised_by,
                         options=opts)
        # What replay refuses is refused before it is written: after, it is a
        # record this directory can never be loaded past (AUD-204).
        escalation_from_record(esc.to_record())

        def decide():
            self._acting(raised_by, "raise an escalation")
            if escalation_id in self._escalations:
                raise EscalationError(
                    f"escalation {escalation_id!r} is already raised")
            return {"actor": raised_by, "action": ACT_ESCALATION,
                    "target": task_id,
                    "payload": {"escalation": esc.to_record()}}

        self._append_decided(decide)
        raised = self._escalations[escalation_id]
        # DURABLE FIRST, DELIVERED SECOND, and never the other way round.
        self._notify(raised)
        return raised

    def _notify(self, esc: Escalation) -> None:
        """Hand the escalation to the sink, surviving anything it does."""
        if self.notifier is None:
            return
        try:
            self.notifier.escalation_raised(esc)
        except Exception as exc:                        # noqa: BLE001
            # Deliberately broad. A sink is somebody else's code writing to
            # somebody else's system, and there is no exception it could
            # raise that would make discarding a recorded escalation the
            # right answer.
            self._undelivered.append((esc.escalation_id, repr(exc)))

    def undelivered(self) -> tuple:
        """``(escalation_id, error)`` for every notification that failed.

        A caller that never asks gets the old behaviour, which is why this
        exists as a query rather than as a raise: the escalation is already
        safe, and it is the OPERATOR who needs to know their channel is
        broken.
        """
        return tuple(self._undelivered)

    def answer(self, *, escalation_id: str, answered_by: str, answer: str,
               reason: str) -> Escalation:
        """Answer an escalation. HUMAN principals only, and never the asker.

        The kind check is the whole point. An agent holding REVIEWER is still
        an agent, and an escalation exists precisely because the decision was
        not the agent's to make -- so no arrangement of roles substitutes for
        a person.
        """
        if not reason.strip():
            raise EscalationError(
                "an answered escalation must carry a reason; the reason is "
                "what a later reader needs and the answer alone never gives")

        def decide():
            # Against the history this answer is appended onto: a second
            # person answering at the same moment finds it ANSWERED here,
            # not in a log nobody can load afterwards (D-2026-147).
            esc = self.escalation(escalation_id)
            if esc.state is not EscalationState.OPEN:
                raise EscalationError(
                    f"escalation {escalation_id!r} is {esc.state.value}; "
                    "answering it again would rewrite a decision that was "
                    "already recorded")
            ident = self.get(answered_by)
            # The replay judges the answer at the sequence it is written
            # at, and refuses a retired principal's; so must the write.
            if not ident.is_active(self._folded_through + 1):
                raise EscalationError(
                    f"{answered_by!r} was retired after seq "
                    f"{ident.retired_seq} and may not answer an escalation")
            if ident.kind is not PrincipalKind.HUMAN:
                raise EscalationError(
                    f"{answered_by!r} is a {ident.kind.value} principal and "
                    "may not answer an escalation. An escalation exists "
                    "because the decision was not the agent's to make; "
                    "holding REVIEWER does not change what kind of thing is "
                    "deciding.")
            if answered_by == esc.raised_by:
                raise EscalationError(
                    f"{answered_by!r} raised this escalation and may not "
                    "also answer it")
            if answer not in esc.options:
                raise EscalationError(
                    f"answer {answer!r} is not one of {list(esc.options)}; "
                    "an answer that cannot be checked against what was asked "
                    "is a conversation, not a decision")
            return {"actor": answered_by, "action": ACT_ESCALATION_ANSWER,
                    "target": esc.task_id,
                    "payload": {"escalation_id": escalation_id,
                                "state": EscalationState.ANSWERED.value,
                                "answer": answer, "answered_by": answered_by,
                                "reason": reason}}

        self._append_decided(decide)
        return self._escalations[escalation_id]

    def withdraw(self, *, escalation_id: str, by: str,
                 reason: str) -> Escalation:
        def decide():
            esc = self.escalation(escalation_id)
            if esc.raised_by != by:
                raise EscalationError(
                    f"escalation {escalation_id!r} was raised by "
                    f"{esc.raised_by!r}; {by!r} may not withdraw it")
            if esc.state is not EscalationState.OPEN:
                raise EscalationError(
                    f"escalation {escalation_id!r} is {esc.state.value}")
            return {"actor": by, "action": ACT_ESCALATION_ANSWER,
                    "target": esc.task_id,
                    "payload": {"escalation_id": escalation_id,
                                "state": EscalationState.WITHDRAWN.value,
                                "reason": reason}}

        self._append_decided(decide)
        return self._escalations[escalation_id]

    def escalation(self, escalation_id: str) -> Escalation:
        try:
            return self._escalations[escalation_id]
        except KeyError:
            raise EscalationError(
                f"no escalation {escalation_id!r}") from None

    def open_escalations(self, *, task_id: str | None = None) -> tuple:
        return tuple(sorted(
            (e for e in self._escalations.values()
             if e.state is EscalationState.OPEN
             and (task_id is None or e.task_id == task_id)),
            key=lambda e: e.escalation_id))

    def is_blocked(self, task_id: str) -> bool:
        """True while any escalation for this task is unanswered.

        A workflow that consults this waits for a person. In THIS repository
        it waits forever, because no human decision exists here and none is
        fabricated -- which is the correct behaviour for a mechanism whose
        input does not exist yet.
        """
        return bool(self.open_escalations(task_id=task_id))


#: The one value that may register the first human principal. Spelled out so
#: that granting human authority is greppable, and so that an installation
#: which lets an agent do it has made a visible choice rather than a quiet one.
BOOTSTRAP = "out-of-band-bootstrap"


@dataclass(frozen=True)
class SeparationCheck:
    """Whether one instance may take a second role on a task it touched.

    Kept as a value rather than a boolean so a refusal carries its reason
    into the record that refused it.
    """

    allowed: bool
    reason: str
    conflicting_role: AgentRole | None = None


def check_separation(directory: AgentDirectory, *, instance_id: str,
                     taking: AgentRole, already: dict) -> SeparationCheck:
    """Refuse a second role that would defeat a separation on THIS task.

    ``already`` maps role -> instance that has taken it for the task so far.
    Same-instance is what matters: two runs of one agent are one party here,
    because an agent that restarts has not become somebody else.
    """
    directory.get(instance_id)
    try:
        directory.require(instance_id, taking)
    except IdentityError as exc:
        return SeparationCheck(False, str(exc))
    for a, b in INCOMPATIBLE:
        for first, second in ((a, b), (b, a)):
            if taking is not second:
                continue
            holder = already.get(first)
            if holder is None:
                continue
            if same_agent(directory, holder, instance_id):
                return SeparationCheck(
                    False,
                    (f"{instance_id!r} already took {first.value} on this "
                     f"task and may not also take {second.value}; an agent "
                     "that checks its own work has not checked anything"),
                    first)
    return SeparationCheck(True, f"{instance_id!r} may take {taking.value}")


def same_agent(directory: AgentDirectory, a: str, b: str) -> bool:
    """Whether two instances are runs of one agent: one party."""
    if a == b:
        return True
    try:
        return directory.get(a).agent_id == directory.get(b).agent_id
    except IdentityError:
        # An unregistered party cannot be shown to be different, so it is
        # treated as the same. Fail closed.
        return True


# ---- who a party of a record is, for whoever folds the directory's records

class Party(NamedTuple):
    """An instance as the directory registered it."""

    agent: str
    roles: tuple
    since: int
    left: int | None = None


def introduced(ev, p: dict, parties: dict) -> None:
    """Who each instance is, from the directory's own records, as the task
    ledger and the authority store keep it. They are the directory's to
    refuse: the first of each kind is what it holds."""
    if ev.action == ACT_AGENT_REGISTER:
        who = p.get("identity")
        if isinstance(who, dict):
            roles = who.get("roles")
            parties.setdefault(str(who.get("instance_id")), Party(
                str(who.get("agent_id")),
                tuple(map(str, roles)) if isinstance(roles, list) else (),
                ev.seq))
        return
    name = str(p.get("instance_id"))
    if name in parties and parties[name].left is None:
        parties[name] = parties[name]._replace(left=ev.seq)


def party(parties: dict, who: str | None, at: int | None = None):
    """The agent that ``who`` is a run of, as the directory had it before
    ``at`` (None: now); ``who`` itself where nobody had registered it."""
    was = parties.get(who)
    return who if was is None or at is not None and was.since >= at \
        else was.agent


#: What a party registered for each role is registered to do.
REGISTERED_TO = {"PROPOSER": "propose", "EXECUTOR": "execute",
                 "VERIFIER": "verify"}


def no_part(parties: dict, who: str, role: str | None,
            at: int | None = None) -> str | None:
    """Why ``who`` may not act in ``role``, or None (AUD-336): it had left, or
    the directory has it registered for something else. The gate asks both of
    whoever submits, runs and verifies a task before the run begins, and a
    record is asked where it stands.

    ``at`` is where: what the directory was told later says nothing of it.
    Without one a party is asked about as it is known now, and that it has
    left since takes nothing from what it did. ``role`` is None for an act
    that the directory has no role for. A party that nobody registered is
    taken for itself (AUD-277)."""
    was = parties.get(who)
    if was is None or at is not None and was.since >= at:
        return None
    if was.left is not None and at is not None and was.left < at:
        return f"who had left at seq {was.left}"
    if role is not None and role not in was.roles:
        return (f"who is registered as {sorted(was.roles)}, not to "
                f"{REGISTERED_TO[role]}")
    return None


def no_judge(parties: dict, who: str, made_by, at: int | None = None, *,
             role: str | None = "VERIFIER") -> str | None:
    """Why ``who`` may not judge what ``made_by`` made, or None (AUD-331).

    The gate asks the directory before a run begins: whoever verifies is
    registered to, has not left, and is no run of the agent that did the
    work. The replays compared two names. An agent registered twice gave the
    verdict on its own work, and so did one that had left.

    ``at`` and ``role`` are :func:`no_part`'s: the verdict is asked about
    where it stands, or as it stands now, and a promotion is an act that the
    directory has no role for."""
    if who in made_by:
        return "whose own work it is"
    why = no_part(parties, who, role, at)
    if why is not None:
        return why
    its = party(parties, who, at)
    for name in made_by:
        if party(parties, name, at) == its:
            return (f"another run of agent {its!r}, as is {name!r}, whose "
                    "work it is")
    return None
