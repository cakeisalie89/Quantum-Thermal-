"""Transactional authority store: the live projection over the event log.

The log is the truth; this is a cache of it. That inversion is deliberate and
is what makes crash recovery tractable -- there is no state here that cannot
be rebuilt by replaying events, so a lost or corrupted snapshot costs time,
never authority.

TRANSACTION MODEL

A mutation is: authorize against the state machine, append one event, then
update the in-memory projection. The append is the commit point. A crash
before it leaves no trace; a crash after it leaves a durable event that the
next :meth:`AuthorityStore.load` replays. There is no window in which a
mutation is half-applied, because the projection is derived rather than
independently written.

CONCURRENCY

Optimistic, via ``expected_revision``. Two writers racing on one record both
read revision N; the first commits N+1; the second is refused because the log
it appends onto no longer shows N. Authority never resolves a conflict by
last-writer-wins -- the loser is told, and re-reads.

IDEMPOTENCY

Callers may supply an ``idempotency_key``. A replayed request carrying a key
already present in the log is a no-op returning the original outcome, so a
retried tool call cannot double-apply a transition.
"""
from __future__ import annotations

import copy
import json
import time
from collections import ChainMap
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from typing import cast

from . import actions, learned_rules, result_rules
from .agents import (ACT_AGENT_REGISTER, ACT_AGENT_RETIRE, Party, introduced,
                     no_judge, no_part)
from .authority import (
    INITIAL,
    Role,
    State,
    TransitionError,
    TransitionRequest,
    check,
)
from .canonical import canonical_bytes, digest, is_digest, json_object
from .events import (Anchor, ChainBroken, Event, EventLog, EventLogError,
                     judged_at, projection_fold, projection_load,
                     require_extends)
from .projection import ProjectionIdentityError, ReducerIdentity, identity_of
from .roles import ACTIONS as ROLE_ACTIONS
from .roles import (AUTHORITY_ROLES, POLICY_OWNER, PROMOTER, PROPOSER,
                    VERIFIER, RoleError, RoleRefused, RoleView, enforced)

#: What a snapshot of this store is, for :class:`ReducerIdentity`.
PROJECTION_KIND = "authority_store"
#: Serialized snapshot shape. 2 added the ``projection`` identity; a v1
#: snapshot cannot say which reducer made it, so it is replayed, not trusted.
#: 3 added each record's scientific admission and its basis. 4 added the
#: latest wall time folded: without it, a load from a checkpoint would judge
#: a policy's expiry from the tail's times alone (D-2026-168). 5 added the
#: request each idempotency key completed: without it, a load from a
#: checkpoint could not tell a key's retry from another request (AUD-102).
#: 6 added who each party is: without it, a load from a checkpoint would take
#: an agent registered twice for two parties (AUD-341).
SNAPSHOT_VERSION = 6
#: Bump when ``_apply``'s semantics change ON PURPOSE. The source digest
#: already changes with the code; this is the declaration for what it cannot
#: see -- a behaviour change arriving through a dependency outside the package.
REDUCER_VERSION = 1


class StoreError(Exception):
    """Base for store-level refusals."""


class ConcurrencyError(StoreError):
    """The record changed since it was read. Re-read and retry."""


class UnknownRecord(StoreError):
    """No such record in the projection."""


class _KeyApplied(Exception):
    """Under the writer lock: a request under this idempotency key completed
    since the write checked it (AUD-098). Answered as a retry is."""


@dataclass(frozen=True)
class Record:
    """One authority-bearing claim."""
    record_id: str
    kind: str
    proposer: str
    state: State = INITIAL
    revision: int = 0
    #: evidence key -> sha256 digest
    evidence: dict = field(default_factory=dict)
    #: record_ids this record's validity depends on
    depends_on: tuple = ()
    policy_id: str | None = None
    created_seq: int = -1
    updated_seq: int = -1
    #: Set when the record left PROMOTED because a dependency moved.
    stale_reason: str | None = None
    #: For a scientific_result in VERIFIED or PROMOTED only: whether the
    #: transition that put it there is admitted HERE, re-derived from its
    #: evidence and its origin -- ``result_rules.ADMITTED`` or
    #: ``result_rules.UNVERIFIABLE``. None for every other record and state.
    #: The state is where the log walked the record; this is whether that
    #: walk is authority this reader can stand behind.
    admission: str | None = None
    #: What the admission was decided on: the policy the transition named,
    #: its position, its actor, for a promotion who gave the verdict it
    #: stands on, and -- when UNVERIFIABLE -- why.
    admission_basis: dict | None = None

    def to_record(self) -> dict:
        return {
            "record_id": self.record_id, "kind": self.kind,
            "proposer": self.proposer, "state": self.state.value,
            "revision": self.revision, "evidence": dict(self.evidence),
            "depends_on": list(self.depends_on), "policy_id": self.policy_id,
            "created_seq": self.created_seq, "updated_seq": self.updated_seq,
            "stale_reason": self.stale_reason,
            "admission": self.admission,
            "admission_basis": (dict(self.admission_basis)
                                if self.admission_basis else None),
        }


# Event action names. Kept as constants so a typo cannot silently create a
# second, unhandled action that the reducer ignores.
ACT_CREATE = "record.create"
ACT_TRANSITION = "record.transition"
ACT_DEPEND = "record.depend"
#: The digest of a projection snapshot, recorded at the position it covers.
#:
#: A checkpoint file says "the state at seq K is blob D". Nothing
#: authenticated that: the file's self-hash is recomputable by whoever can
#: write the file, so a rewritten checkpoint pointing at a forged snapshot
#: restored cleanly while the log itself still verified. The claim is now
#: also made IN the log, where the hash chain covers it. See D-2026-30. And
#: every replay holds it to the state that it has there (AUD-378).
ACT_CHECKPOINT_STATE = "checkpoint.state"

#: Default actor for a checkpoint anchor. Whoever can append can write one,
#: and it needs no role: what it says of the state is what the replay has at
#: its position, or it is refused with the history that holds it. It is
#: attributed, because an unattributed record in an audited log is a gap in
#: the audit.
CHECKPOINT_ACTOR = "checkpointer"

#: What a snapshot says of a record that each reader decides for itself, by
#: the evidence it is given, and on which no two need agree.
_DECIDED_HERE = ("admission", "admission_basis")


def _told(state: dict) -> dict:
    """A snapshot's parts, each as the one text it has, without what each
    reader decides for itself."""
    records = state.get("records")
    if isinstance(records, dict):
        records = {rid: {k: v for k, v in r.items() if k not in _DECIDED_HERE}
                   if isinstance(r, dict) else r
                   for rid, r in records.items()}
    return {part: canonical_bytes(records if part == "records" else held)
            for part, held in state.items()}

#: A history's declaration that every later promotion on it names a policy
#: that was published on it, by a principal the declaration names, and that
#: is still in force at the promotion -- not withdrawn, not expired
#: (D-2026-148). Made once; it only ever narrows what promotes.
ACT_POLICY_BINDING = "authority.policy_binding"
#: The policy subsystem's records, read here for the binding alone.
_POLICY_PUBLISH = "policy.publish"
_POLICY_WITHDRAW = "policy.withdraw"

#: The actions THIS reducer applies. Everything else on the log is either
#: another subsystem's business (skipped) or unrecognised (refused) -- see
#: :mod:`agent_substrate.actions` for why those two cases must be told apart.
OWNED = frozenset({ACT_CREATE, ACT_TRANSITION, ACT_DEPEND,
                   ACT_CHECKPOINT_STATE, ACT_POLICY_BINDING})



def _request(action: str, actor: str, p: dict) -> dict:
    """What a request under an idempotency key asked of its record, as the
    record that completed it states it (AUD-102): the fields a retry of the
    same request carries again, and none the store derived -- a move's
    source state and edge are the record's, not the request's."""
    fields = (("kind", "evidence", "depends_on", "policy_id")
              if action == ACT_CREATE else
              ("dst", "role", "evidence", "policy_id", "stale_reason")
              if action == ACT_TRANSITION else ("depends_on",))
    return {"action": action, "actor": actor,
            "record_id": p.get("record_id"),
            **{f: p.get(f) for f in fields}}


def _binding_publishers(p, seq) -> list:
    """The policy authorities a binding names: a non-empty list of ids."""
    named = p.get("publishers") if isinstance(p, dict) else None
    where = f"seq {seq}: " if seq is not None else ""
    if (not isinstance(named, list) or not named
            or not all(isinstance(x, str) and x for x in named)):
        raise StoreError(
            f"{where}a policy binding names its policy authorities: a "
            "non-empty list of principal ids")
    return sorted(set(named))


def _record_ids(value, what: str) -> tuple:
    """A list of record ids, read as one (AUD-184).

    The store iterated whatever it was given. A string iterates its
    characters and a dict its keys, so dependencies "ab" were the records
    'a' and 'b', and a dict was its keys; the second reader refuses both,
    so the two readers disagreed. An iterator lasts one pass and the
    writers made two: the existence check spent it, and the record was
    written depending on nothing. Each entry is still asked whether it was
    recorded, which an entry that is not a record id never was.
    """
    if not isinstance(value, (list, tuple)):
        raise StoreError(
            f"{what} are a list of record ids, not {type(value).__name__}")
    return tuple(value)


def _require_policy_id(value, where: str) -> None:
    """A policy is named by a non-empty id, or not at all (AUD-185). I5
    asks only whether a promotion names one, and the number 5 did."""
    if value is not None and (not isinstance(value, str) or not value):
        raise StoreError(
            f"{where} names the policy {value!r}; a policy is named by a "
            "non-empty id, or not at all")


def _require_key(key) -> None:
    """An idempotency key is a string, or absent (AUD-185), as the
    scheduler holds its own: the snapshot sorts the keys, and a number
    among strings does not sort."""
    if key is not None and not isinstance(key, str):
        raise StoreError(
            f"an idempotency key is a string, not {type(key).__name__}")


class AuthorityStore:
    """Live projection with transactional mutation through the log."""

    def __init__(self, log: EventLog, *, evidence=None, origins=None,
                 authenticator=None, roles=None):
        self.log = log
        #: Optional :class:`~agent_substrate.roles.RoleRegistry` (AUD-011).
        #: When present, a record is proposed only by a principal it grants
        #: PROPOSER over the record's kind, and a transition is made only by
        #: one it grants the role the transition claims. Both are decided
        #: before the write and again on every replay. Absent -- as in
        #: production until a registry is provisioned -- a role is what the
        #: request says, held only to the edge.
        #: A GOVERNED history's registry is enforced whether or not the
        #: caller passes it: the one the log was opened with (AUD-020).
        self.roles = enforced(log, roles)
        self._role_view = (None if self.roles is None
                           else RoleView(self.roles))
        #: Optional :class:`~agent_substrate.principals.Authenticator`. When
        #: present, a history whose events are not attested by keys the
        #: registry holds for their actors is refused on load and on every
        #: catch-up. Absent -- as in production until keys are provisioned
        #: -- actors are names, as they always were.
        self.authenticator = authenticator
        #: Optional view of governed execution (see
        #: :func:`agent_substrate.result_rules.admission_problems`): answers
        #: "did an authorized governed verification produce this report, about
        #: this bundle, before this position". Supplied by the layer that runs
        #: governed tasks, because this one sits below them. Without it a
        #: scientific_result can be neither admitted live nor re-admitted on
        #: replay -- it reads back UNVERIFIABLE.
        self.origins = origins
        #: Optional :class:`~agent_substrate.evidence.EvidenceStore` (or
        #: anything with a compatible ``contains``). When present, every cited
        #: digest must resolve to content this store actually holds, which is
        #: what turns I6 from "looks like a digest" into "is evidence". When
        #: absent, citations are checked for shape only -- see
        #: :func:`~agent_substrate.authority.check` for why that remains
        #: allowed.
        self.evidence = evidence
        self._records: dict = {}
        #: idempotency key -> the record it completed a request for. A set
        #: would answer 'has this key been used' but not 'for what', and a
        #: key replayed against a DIFFERENT record must be an error rather
        #: than a silent success returning someone else's record.
        self._applied_keys: dict = {}
        #: idempotency key -> the request it completed (see ``_request``).
        #: The record alone answered 'for what' too coarsely: another
        #: request for the SAME record under a spent key -- a revocation
        #: under the key its promotion spent -- was answered as the retry,
        #: and nothing was done (AUD-102).
        self._key_requests: dict = {}
        self._loaded_through: int = -1
        #: The hash of the record at ``_loaded_through``: what a catch-up
        #: holds the log to (events.require_extends).
        self._loaded_hash: str | None = None
        self._loaded_prefix_verified: bool = True
        #: Set by :meth:`load_from` when it refused a snapshot; see
        #: :attr:`checkpoint_refusal`.
        self._checkpoint_refusal: str | None = None
        #: An anchor at ``_loaded_through``, so catching up costs O(new)
        #: rather than O(history). See Scheduler for why that matters.
        self._anchor: Anchor | None = None
        #: The binding declared by this history, or None: ``{"seq",
        #: "publishers"}``. See ACT_POLICY_BINDING.
        self._binding: dict | None = None
        #: policy_id -> ``{"publisher", "published": [[seq, version,
        #: not_after]], "withdrawn_seq"}``, from the log's policy records;
        #: ``publisher`` is the latest version's.
        self._policy_view: dict = {}
        #: instance -> who the directory has it for, up to here (AUD-341)
        self._parties: dict = {}
        #: The latest wall time folded: what a policy's expiry is judged
        #: against (events.judged_at, D-2026-168).
        self._latest_wall: float | None = None

    @property
    def _resolver(self):
        """The digest predicate to enforce with.

        ``None`` means shape-only enforcement -- see
        :func:`~agent_substrate.authority.check`.
        """
        return None if self.evidence is None else self.evidence.contains

    @property
    def _fetch(self):
        """Bytes by digest, verified on every read; None without a store."""
        return None if self.evidence is None else self.evidence.get

    def _admit(self, rec: "Record", dst: State, evidence: dict, *,
               policy, actor: str, seq: int | None) -> tuple:
        """``(admission, basis)`` for a scientific_result moving into ``dst``.

        Raises :class:`StoreError` when the evidence resolves and does NOT
        support the transition -- the same answer as any transition the
        machine would refuse today. Evidence this reader cannot resolve is
        not a refusal and not a pass: UNVERIFIABLE, with the reason.
        """
        learned = learned_rules.refusal(rec.kind, dst)
        if learned is not None:
            raise StoreError(f"seq {seq}: {rec.record_id!r}: {learned}")
        if rec.kind != result_rules.KIND or dst not in (State.VERIFIED,
                                                        State.PROMOTED):
            return None, None
        basis = {"policy": policy, "seq": seq, "actor": actor}
        judge = self._judge_of(rec, dst)
        if judge is not None:
            basis["verified_by"] = judge
        try:
            problems = result_rules.admission_problems(
                policy, evidence, fetch=self._fetch, origins=self.origins,
                proposer=rec.proposer, actor=actor, before_seq=seq,
                verified_by=judge)
        except result_rules.EvidenceUnavailable as exc:
            return result_rules.UNVERIFIABLE, {**basis, "detail": str(exc)}
        if problems:
            raise StoreError(
                f"seq {seq}: {rec.record_id!r} -> {dst.value} is not "
                f"admissible under {policy!r}: {'; '.join(problems)}. "
                "Presence in the log is not authority.")
        return result_rules.ADMITTED, basis

    @staticmethod
    def _judge_of(rec: "Record", dst: State) -> str | None:
        """Who gave the verdict that a move of ``rec`` into ``dst`` stands
        on, or None where the move is the verdict (AUD-331)."""
        if dst is State.VERIFIED:
            return None
        return str((rec.admission_basis or {}).get("actor", ""))

    # ---- projection ---------------------------------------------------
    @projection_load
    def load(self) -> "AuthorityStore":
        """Rebuild the projection from the verified log. Fail closed.

        The records folded are the records verified: ONE read. Verifying the
        log and then reading it again folds whatever another process appended
        in between, unchecked -- the defect D-2026-41 closed in one reducer
        and D-2026-70 here and at the sixteen other sites it stood.
        """
        report, events = self.log.read_verified()
        report.raise_if_bad()
        self._records = {}
        self._applied_keys = {}
        self._key_requests = {}
        self._loaded_through = -1
        self._loaded_hash = None
        self._loaded_prefix_verified = True
        self._anchor = None
        self._binding = None
        self._policy_view = {}
        self._parties = {}
        self._latest_wall = None
        self._role_view = None if self.roles is None else RoleView(self.roles)
        self._authenticate(events)
        with self._one_origin_view():
            for ev in events:
                self._apply(ev)
        self._reanchor(report)
        return self

    def _authenticate(self, events, *, complete: bool = True) -> None:
        """Refuse a history whose actors are not who it says they are."""
        if self.authenticator is None:
            return
        report = self.authenticator(events, complete=complete)
        if not report.ok:
            lines = report.lines()
            raise StoreError(
                f"the history does not authenticate ({len(lines)} "
                f"finding(s)): {'; '.join(lines[:3])}. An actor is a name "
                "until a key the registry holds for it says otherwise.")

    def _one_origin_view(self):
        """Every admission re-decided in the block asks origin of one view
        of governed execution, where the view offers that (``shared``); a
        load that built one per admission was O(n*k)."""
        shared = getattr(self.origins, "shared", None)
        return shared() if shared is not None else nullcontext()

    def _reanchor(self, report) -> None:
        """Take an anchor at the position this projection has reached: the
        head of the verified read it just folded, from that read's bytes."""
        self._anchor = report.verified_anchor

    @projection_fold
    def catch_up(self, *, force: bool = False) -> "AuthorityStore":
        """Fold in everything appended since this projection last read.

        The same rule the scheduler follows, for the same reason. Two
        processes each read a record as UNDER_REVIEW and each appended a
        transition out of it; both appends were correct on their own terms,
        and the log was then unreplayable, because the second record moves a
        record from a state the replay has already left.

        ``force`` skips the cheap witness check, which can legitimately lag
        the log after a crash between an append and the witness update.
        """
        if not force:
            witness = None
            try:
                witness = self.log.head()
            except Exception:            # noqa: BLE001 - unreadable: do the work
                witness = None
            if witness is not None and witness.seq <= self._loaded_through:
                return self
        self._fold_new()
        return self

    @projection_fold
    def _fold_new(self) -> None:
        """Fold everything this projection has not seen, in O(new).

        Anchored, for the reason given in the scheduler: a full read here
        made every governed write cost the whole history. Falls back to a
        full verified read when there is no anchor or the anchor no longer
        describes the bytes at its offset.
        """
        if self._anchor is not None:
            try:
                events, moved = self.log.advance(self._anchor)
            except EventLogError:
                self._anchor = None
            else:
                require_extends(events, self._loaded_through,
                                self._loaded_hash, after=moved)
                self._anchor = moved
                self._authenticate([ev for ev in events
                                    if ev.seq > self._loaded_through],
                                   complete=False)
                with self._one_origin_view():
                    for ev in events:
                        if ev.seq > self._loaded_through:
                            self._apply(ev)
                return
        report, events = self.log.read_verified()
        report.raise_if_bad()
        require_extends(events, self._loaded_through, self._loaded_hash)
        self._authenticate(events)
        with self._one_origin_view():
            for ev in events:
                if ev.seq > self._loaded_through:
                    self._apply(ev)
        self._reanchor(report)

    def _append_decided(self, build):
        """Re-read, rebuild the record and write, all under one lock.

        ``build`` is a function rather than a dict because a record whose
        payload was decided before the re-read is exactly the record this
        exists to prevent. It may raise, and that refusal is the caller's
        answer: the loser of a race discovers there that the transition it
        wanted is no longer available.
        """
        def under_lock(head_seq):
            # The chain was verified by append_decided immediately above.
            self._fold_new()
            return build()

        # An admission asks where its evidence came from three times: before
        # the record is made, of the record, and as it is folded. Each asks
        # as of the record's position, so one view answers them.
        with self._one_origin_view():
            ev = self.log.append_decided(under_lock, judge=self._judge)
            self._apply(ev)
        # The anchor is NOT updated here, and does not need to be: the fold
        # inside the lock above already moved it, so it lags this projection
        # by exactly the one record just written. The next catch-up re-reads
        # that record and skips it by sequence number, which is O(1).
        return ev

    def _judge(self, ev: Event) -> None:
        """Put the record itself to the reducer every load uses, before a
        byte of it is written (AUD-246).

        ``build`` asks what somebody thought to ask, and what the reducer
        then refused was durable already. It is folded over a copy of this
        store whose maps take what the fold sets, so a record that is
        refused, or that fails to be written, leaves nothing here. What the
        store holds of policies and roles is not copied: no record it writes
        changes either.
        """
        trial = copy.copy(self)
        trial._records = cast(dict, ChainMap({}, self._records))
        trial._applied_keys = cast(dict, ChainMap({}, self._applied_keys))
        trial._key_requests = cast(dict, ChainMap({}, self._key_requests))
        trial._apply(ev)

    def _apply(self, ev: Event) -> None:
        """Fold one event into the projection, or refuse it as a StoreError.

        A record whose payload this reducer cannot read -- a field missing
        or of the wrong type, a state that does not exist -- was refused as
        a bare KeyError or ValueError (AUD-007): out of every caller's
        ``except StoreError``, and in the dependency branch's words, leaking
        "the projection's internals". The refusal is the same; its type is
        now this store's.
        """
        try:
            self._fold_one(ev)
        except (KeyError, TypeError, ValueError) as exc:
            raise StoreError(
                f"seq {ev.seq}: a {ev.action} record this reducer cannot "
                f"read ({type(exc).__name__}: {exc})") from exc

    @actions.asks_filing("store", StoreError)
    def _fold_one(self, ev: Event) -> None:
        """Fold one event into the projection.

        Tolerant of exactly one thing: another subsystem's event on the same
        log. An UNRECOGNISED action is still an error, because silently
        ignoring one would let a future writer add authority-relevant events
        that older readers quietly drop -- and the state those readers
        reconstruct would then be confidently wrong.
        """
        reached = self._latest_wall
        self._latest_wall = judged_at(self._latest_wall, ev.wall_time)
        try:
            kind = actions.require_known(ev.action, mine=OWNED,
                                         where=f"seq {ev.seq}")
        except actions.UnknownAction as exc:
            # Re-raised as this store's own error type. The classification is
            # shared; the exception contract is not, so a caller that catches
            # StoreError still catches everything this store refuses.
            raise StoreError(str(exc)) from exc
        if kind == actions.FOREIGN:
            # Another subsystem's event on the shared log. Not this reducer's
            # business, and refusing it would make one log impossible to
            # share -- which is exactly what happened before this branch
            # existed: the authority store raised on 'policy.publish'.
            #
            # Except for what a promotion needs to know: which policies
            # were published, by whom, and whether they were withdrawn. The
            # policy store is the strict reader of those records; this one
            # keeps the facts the binding is judged on, and counts any
            # recorded withdrawal -- the direction that fails closed.
            if ev.action in (_POLICY_PUBLISH, _POLICY_WITHDRAW):
                if self._role_view is not None:
                    self._require_policy_owner(ev)
                self._fold_policy_record(ev)
            # And the delegations a role is held through (AUD-011), when a
            # registry is enforced: a refused one refuses the history.
            if self._role_view is not None and ev.action in ROLE_ACTIONS:
                try:
                    self._role_view.fold(ev)
                except RoleError as exc:
                    raise StoreError(str(exc)) from exc
            # And who each party is (AUD-341): whose run an instance is, what
            # it is registered to do, and when it left.
            if ev.action in (ACT_AGENT_REGISTER, ACT_AGENT_RETIRE):
                introduced(ev, ev.payload, self._parties)
            self._loaded_through, self._loaded_hash = ev.seq, ev.hash
            return
        p = ev.payload
        if ev.action == ACT_POLICY_BINDING:
            if self._binding is not None:
                raise StoreError(
                    f"seq {ev.seq}: the policy binding was declared at seq "
                    f"{self._binding['seq']}; a second declaration could "
                    "name other policy authorities")
            self._require_binding_owner(ev.actor, ev.seq)
            self._binding = {"seq": ev.seq,
                             "publishers": _binding_publishers(p, ev.seq)}
            self._loaded_through, self._loaded_hash = ev.seq, ev.hash
            return
        if ev.action == ACT_CHECKPOINT_STATE:
            # A FACT ABOUT THE PROJECTION, NOT A CHANGE TO IT.
            #
            # Folding it into records would make "somebody took a snapshot"
            # and "somebody changed a record" the same kind of event. It
            # moves the position and nothing else; load_from reads it back
            # out of the tail to check what a checkpoint file claims. And
            # what it says of the state is held to the state.
            untrue = self._anchor_untrue(ev.payload, reached)
            if untrue is not None:
                raise StoreError(f"seq {ev.seq}: a checkpoint's anchor "
                                 f"{untrue}")
            self._loaded_through, self._loaded_hash = ev.seq, ev.hash
            return
        key = p.get("idempotency_key")
        if key is not None and not isinstance(key, str):
            # A key is a string or nothing, as the scheduler holds its own
            # on write and on replay (AUD-185). A number was kept, and the
            # snapshot, which sorts the keys, then raised TypeError, and
            # the state digest with it.
            raise StoreError(
                f"seq {ev.seq}: a {ev.action} record carries the "
                f"idempotency key {key!r}; a key is a string")
        if key in self._applied_keys:
            # ONE REQUEST PER KEY (AUD-273). The writers answer a spent key
            # with the record it completed, and write nothing under it again.
            # A second record under one, appended past them, took the key
            # from the first: a retry of the first request was answered as
            # another's.
            raise StoreError(
                f"seq {ev.seq}: a {ev.action} record is written under the "
                f"idempotency key {key!r}, which had completed a request for "
                f"{self._applied_keys[key]!r}")
        if key:
            self._applied_keys[key] = p.get("record_id", ev.target)
            self._key_requests[key] = _request(ev.action, ev.actor, p)
        if ev.action == ACT_CREATE:
            rid = p["record_id"]
            # WHAT A RECORD IS NAMED BY, AND ITS KIND (AUD-185). create()
            # names it by the event's target, which the log holds to a
            # string; the payload's id was taken as it came. A number, a
            # boolean or null named a record the snapshot could not sort
            # among the others, and the snapshot, the state digest and the
            # comparison with the second reader raised TypeError.
            if not isinstance(rid, str) or not rid:
                raise StoreError(
                    f"seq {ev.seq}: a create names the record {rid!r}; a "
                    "record id is a non-empty string")
            if not isinstance(p["kind"], str) or not p["kind"]:
                raise StoreError(
                    f"seq {ev.seq}: {rid!r} is of kind {p['kind']!r}; a "
                    "kind is a non-empty string, and roles are scoped by it")
            # A CREATE INTRODUCES A CLAIM. IT DOES NOT ASSERT A VERDICT.
            #
            # This read `state` from the payload, so a single appended line
            # produced a record born in PROMOTED -- the state that carries
            # canonical authority and is reachable only from VERIFIED by I1
            # -- and store.canonical() reported it. The transition reducer
            # above was hardened to refuse a forged walk to PROMOTED; this
            # skipped the walk entirely by starting at the destination, so
            # the state machine was never consulted at all.
            #
            # It also replaced an existing record wholesale, which is the
            # same defect pointed at history instead of at authority: a
            # second create for a live id reset its state and its evidence.
            if rid in self._records:
                raise StoreError(
                    f"seq {ev.seq}: {rid!r} already exists and this record "
                    "creates it again; a second create would silently "
                    "replace the first one's state, evidence and history")
            claimed_state = p.get("state", INITIAL.value)
            if claimed_state != INITIAL.value:
                raise StoreError(
                    f"seq {ev.seq}: {rid!r} is created directly in "
                    f"{claimed_state}. A create introduces a claim; every "
                    f"state after {INITIAL.value} is reached by a transition "
                    "that is authorized on its own terms.")
            # The proposer is who the log says wrote this. Separation of
            # duties is checked against it -- a proposer may not verify its
            # own record -- so a create that could name one could choose the
            # party it has to differ from.
            claimed_proposer = p["proposer"]
            if claimed_proposer != ev.actor:
                raise StoreError(
                    f"seq {ev.seq}: {rid!r} names {claimed_proposer!r} as "
                    f"its proposer but was appended by {ev.actor!r}; who "
                    "proposed a record is the log's to say, and separation "
                    "of duties is measured from it")
            why = no_part(self._parties, ev.actor, PROPOSER, ev.seq)
            if why is not None:
                raise StoreError(f"seq {ev.seq}: {rid!r} is proposed by "
                                 f"{ev.actor!r}, {why}")
            if self._role_view is not None:
                refusal = self._role_view.refusal(
                    ev.actor, PROPOSER, f"kind:{p['kind']}", ev.seq)
                if refusal is not None:
                    raise StoreError(
                        f"seq {ev.seq}: {rid!r} was proposed by "
                        f"{ev.actor!r}: {refusal[0]}: {refusal[1]}. "
                        "Presence in the log is not authority.")
            evidence = p.get("evidence", {})
            if not isinstance(evidence, dict):
                # dict() made a list of pairs a mapping, which the second
                # reader refuses (AUD-184).
                raise StoreError(
                    f"seq {ev.seq}: {rid!r} carries evidence that is not a "
                    "mapping of names to digests")
            evidence = dict(evidence)
            for k, v in evidence.items():
                # FORM, not resolution: evidence may legitimately have been
                # archived since, and requiring it to resolve here would turn
                # an archival policy into a retroactive authority failure.
                # Same reasoning as the transition reducer above.
                if not is_digest(v):
                    raise StoreError(
                        f"seq {ev.seq}: evidence {k!r} on {rid!r} is not a "
                        "sha256 digest, so what was cited could be altered "
                        "after the fact")
            deps = _record_ids(p.get("depends_on", []),
                               f"seq {ev.seq}: {rid!r}'s dependencies")
            for dep in deps:
                if dep not in self._records:
                    raise StoreError(
                        f"seq {ev.seq}: {rid!r} depends on {dep!r}, which "
                        "nothing has recorded; a record may not depend on "
                        "something unrecorded")
            _require_policy_id(p.get("policy_id"), f"seq {ev.seq}: {rid!r}")
            self._records[rid] = Record(
                record_id=rid, kind=p["kind"], proposer=ev.actor,
                state=INITIAL,
                revision=1, evidence=evidence,
                depends_on=deps,
                policy_id=p.get("policy_id"),
                created_seq=ev.seq, updated_seq=ev.seq)
        elif ev.action == ACT_TRANSITION:
            rid = p["record_id"]
            if rid not in self._records:
                # As for a dependency: a transition of a record nobody
                # created moves nothing, and replay refuses it by name.
                raise StoreError(
                    f"seq {ev.seq}: a transition names {rid!r}, which was "
                    "never created")
            cur = self._records[rid]
            # RE-AUTHORIZE ON REPLAY, FROM THE STATE THIS REPLAY REACHED.
            #
            # This used to take p["dst"] and apply it. Nothing was checked:
            # not the edge, not the role, not separation of duties, not the
            # declared src -- which was written into the payload and then
            # ignored. One appended line moved a record from UNDER_REVIEW
            # straight to PROMOTED, the state that carries canonical
            # authority and is reachable only from VERIFIED by I1, and
            # store.canonical() reported it.
            #
            # reconstruct.py refused the same log correctly, and that is
            # what hid this: the test asserting "an unauthorized transition
            # in the log is not applied" asked the INDEPENDENT reader, while
            # the live projection -- the one every caller consults -- applied
            # it. A second reader is a detector, not a substitute for the
            # first reader being right.
            #
            # No resolver is passed. Evidence may legitimately have been
            # archived since a historical transition was made, and forcing
            # resolution here would turn an archival policy into a
            # retroactive authority failure. The state machine is still
            # enforced in full.
            # The writer always says which: one that names none was written
            # past it too, and was taken as if it agreed (AUD-307).
            claimed = p.get("src")
            if claimed != cur.state.value:
                raise StoreError(
                    f"seq {ev.seq}: {rid!r} is {cur.state.value}, but the "
                    f"record moves it from {claimed}. A transition whose "
                    "starting state the replay does not agree with was not "
                    "written through the gate.")
            # A move names a policy by an id, and gives a reason as a string
            # (AUD-185), as transition() writes them.
            _require_policy_id(p.get("policy_id"), f"seq {ev.seq}: {rid!r}")
            reason = p.get("stale_reason")
            if reason is not None and not isinstance(reason, str):
                raise StoreError(
                    f"seq {ev.seq}: {rid!r} is given the stale reason "
                    f"{reason!r}; a reason is a string")
            merged_evidence = {**cur.evidence, **p.get("evidence", {})}
            try:
                edge = check(TransitionRequest(
                    record_id=rid, src=cur.state, dst=State(p["dst"]),
                    actor=ev.actor, role=Role(p["role"]),
                    evidence=merged_evidence, proposer=cur.proposer,
                    policy_id=p.get("policy_id") or cur.policy_id,
                    prior_evidence=cur.evidence))
            except TransitionError as exc:
                raise StoreError(
                    f"seq {ev.seq}: {rid!r} {cur.state.value} -> "
                    f"{p.get('dst')} would be refused today: {exc}. Presence "
                    "in the log is not authority.") from exc
            # WHO THE TWO ARE, and not only what they are called (AUD-341):
            # an agent registered twice verified and promoted what it had
            # proposed, and so did one that had left.
            why = no_judge(
                self._parties, ev.actor,
                (cur.proposer,) if edge.requires_distinct_actor else (),
                ev.seq,
                role=VERIFIER if p["role"] == Role.VERIFIER.value else None)
            if why is not None:
                raise StoreError(
                    f"seq {ev.seq}: {rid!r} {cur.state.value} -> {p['dst']} "
                    f"by {ev.actor!r}, {why}")
            # WHO HOLDS THE ROLE CLAIMED (AUD-011), at this position.
            if self._role_view is not None:
                try:
                    self._role_view.require(
                        ev.actor, AUTHORITY_ROLES[p["role"]],
                        f"kind:{cur.kind}", ev.seq)
                except RoleRefused as exc:
                    raise StoreError(
                        f"seq {ev.seq}: {rid!r} {cur.state.value} -> "
                        f"{p.get('dst')} by {ev.actor!r} as {p['role']}: "
                        f"{exc}. Presence in the log is not authority."
                    ) from exc
            # AND RE-ADMIT, FOR A SCIENTIFIC RESULT. The edge above checks
            # roles and that evidence is SHAPED like a digest; for this kind
            # that is not authority. The cited bundle and report are read,
            # held to the admission policy the transition names, and bound
            # to the governed executions that produced them -- or, if they
            # cannot be read here, the record is UNVERIFIABLE rather than
            # silently VERIFIED. See agent_substrate.result_rules.
            if State(p["dst"]) is State.PROMOTED:
                refusal = self._policy_refusal(
                    p.get("policy_id") or cur.policy_id,
                    merged_evidence.get("policy_id"), ev.seq,
                    judged_at(self._latest_wall, ev.wall_time))
                if refusal is not None:
                    raise StoreError(
                        f"seq {ev.seq}: {rid!r} -> PROMOTED: {refusal}. "
                        "Presence in the log is not authority.")
            admission, basis = self._admit(
                cur, State(p["dst"]), merged_evidence,
                policy=p.get("admission_policy"), actor=ev.actor,
                seq=ev.seq)
            self._records[rid] = replace(
                cur, state=State(p["dst"]), revision=cur.revision + 1,
                evidence=merged_evidence,
                updated_seq=ev.seq,
                stale_reason=p.get("stale_reason", cur.stale_reason),
                policy_id=p.get("policy_id", cur.policy_id),
                admission=admission, admission_basis=basis)
        elif ev.action == ACT_DEPEND:
            rid = p["record_id"]
            if rid not in self._records:
                # A raw KeyError leaks the projection's internals and skips
                # the domain error every other refusal here raises.
                raise StoreError(
                    f"seq {ev.seq}: a dependency record names {rid!r}, which "
                    "was never created")
            cur = self._records[rid]
            deps = _record_ids(p["depends_on"],
                               f"seq {ev.seq}: {rid!r}'s new dependencies")
            for dep in deps:
                if dep not in self._records:
                    raise StoreError(
                        f"seq {ev.seq}: {rid!r} is made to depend on "
                        f"{dep!r}, which nothing has recorded; an "
                        "unsatisfiable dependency is one nothing will ever "
                        "resolve")
                if dep == rid:
                    # add_dependency() refuses it, and the replay took it
                    # (AUD-184).
                    raise StoreError(
                        f"seq {ev.seq}: {rid!r} is made to depend on "
                        "itself, which add_dependency refuses")
            why = no_part(self._parties, ev.actor, None, ev.seq)
            if why is not None:
                raise StoreError(f"seq {ev.seq}: {rid!r} is made to depend on "
                                 f"another record by {ev.actor!r}, {why}")
            self._require_may_depend(cur, ev.actor, ev.seq)
            merged = tuple(dict.fromkeys(cur.depends_on + deps))
            self._records[rid] = replace(
                cur, depends_on=merged, revision=cur.revision + 1,
                updated_seq=ev.seq)
        else:                                   # pragma: no cover - closed
            # Unreachable: require_known already classified this action as
            # MINE, and OWNED lists exactly the three handled above. Kept so
            # that adding a fourth to OWNED without handling it fails loudly.
            raise StoreError(
                f"seq {ev.seq}: {ev.action!r} is listed as owned by this "
                "reducer and has no branch handling it")
        self._loaded_through, self._loaded_hash = ev.seq, ev.hash

    # ---- snapshotting -------------------------------------------------
    def snapshot(self) -> dict:
        """The whole projection, canonically serializable.

        ``_applied_keys`` is included because idempotency is part of the
        state: a snapshot that dropped it would let a replayed request with a
        previously-used key apply a second time, which is precisely the thing
        idempotency keys exist to stop. Sorted, because a set has no order and
        a digest over an unordered thing is not a digest over anything. What
        each key completed is included for the same reason: without it a
        load from the snapshot could not tell a key's retry from another
        request for the same record under it (AUD-102).

        ``projection`` names the reducer that produced it (see
        :mod:`agent_substrate.projection`). It is inside the snapshot, so the
        state digest a checkpoint pins -- and the ``checkpoint.state`` record
        that pins it in the log -- covers it: the identity cannot be swapped
        without breaking the pin.
        """
        return {
            "snapshot_version": SNAPSHOT_VERSION,
            "projection": type(self).reducer_identity().to_record(),
            "loaded_through": self._loaded_through,
            "records": {rid: r.to_record()
                        for rid, r in sorted(self._records.items())},
            "applied_keys": dict(sorted(self._applied_keys.items())),
            "applied_requests": dict(sorted(self._key_requests.items())),
            "policy_binding": self.policy_binding,
            "policies": {pid: {"publisher": v["publisher"],
                               "published": [list(x) for x in v["published"]],
                               "withdrawn_seq": v["withdrawn_seq"]}
                         for pid, v in sorted(self._policy_view.items())},
            "latest_wall": self._latest_wall,
            "parties": {who: [*was._replace(roles=list(was.roles))]
                        for who, was in sorted(self._parties.items())},
            **({} if self._role_view is None
               else {"roles": self._role_view.export()}),
        }

    def snapshot_digest(self) -> str:
        """Digest of the WHOLE snapshot, including its log position.

        That position is part of what a checkpoint pins, so it belongs here.
        It also makes this the wrong function for "are these two projections
        in the same state": on a shared log a live store's position is its own
        last write, while a freshly loaded one has read to the head, and the
        two differ while describing identical records. Use
        :meth:`state_digest` for that question.
        """
        return digest(self.snapshot())

    def state_digest(self) -> str:
        """Digest of the STATE alone: records and idempotency keys, with the
        request each key completed.

        Position-independent, so two projections built by different routes --
        a full replay, a checkpointed load, a live store mid-run -- can be
        compared for the thing that actually matters.
        """
        snap = self.snapshot()
        return digest({"records": snap["records"],
                       "applied_keys": snap["applied_keys"],
                       "applied_requests": snap["applied_requests"]})

    def _restore(self, snap: dict) -> None:
        """Rebuild the projection from a snapshot. Validates, never assumes.

        Structure only. Whether the snapshot's reducer is THIS reducer is
        decided in :meth:`load_from`, which can still choose to replay.
        """
        if (not isinstance(snap, dict)
                or snap.get("snapshot_version") != SNAPSHOT_VERSION):
            raise StoreError(
                f"snapshot is not a version-{SNAPSHOT_VERSION} projection "
                "snapshot; refusing to guess at its shape")
        try:
            ReducerIdentity.from_record(snap.get("projection"))
        except ProjectionIdentityError as exc:
            raise StoreError(
                f"snapshot does not say which reducer produced it: {exc}"
            ) from exc
        records = snap.get("records")
        keys = snap.get("applied_keys")
        through = snap.get("loaded_through")
        if (not isinstance(records, dict) or not isinstance(keys, dict)
                or not isinstance(through, int) or isinstance(through, bool)):
            raise StoreError("snapshot fields are structurally invalid")
        rebuilt = {}
        for rid, r in records.items():
            if not isinstance(r, dict):
                raise StoreError(f"snapshot record {rid!r} is not an object")
            try:
                rebuilt[rid] = Record(
                    record_id=r["record_id"], kind=r["kind"],
                    proposer=r["proposer"], state=State(r["state"]),
                    revision=r["revision"], evidence=dict(r["evidence"]),
                    depends_on=tuple(r["depends_on"]),
                    policy_id=r["policy_id"], created_seq=r["created_seq"],
                    updated_seq=r["updated_seq"],
                    stale_reason=r["stale_reason"],
                    admission=r["admission"],
                    admission_basis=r["admission_basis"])
            except (KeyError, TypeError, ValueError) as exc:
                raise StoreError(
                    f"snapshot record {rid!r} is malformed: {exc}") from exc
            if rebuilt[rid].record_id != rid:
                raise StoreError(
                    f"snapshot key {rid!r} disagrees with the record it holds "
                    f"({rebuilt[rid].record_id!r})")
        # A SNAPSHOT'S ADMISSION IS RE-DERIVED, NOT INHERITED. It was
        # decided by whichever store took the checkpoint, with whatever
        # evidence and view of governed execution that store had; this store
        # may have less (or more). Authority is what THIS reader can
        # establish now, so each admitted scientific result is decided again
        # on the basis it was recorded with.
        with self._one_origin_view():
            for rid, rec in list(rebuilt.items()):
                if rec.admission is None:
                    continue
                b = rec.admission_basis or {}
                admission, basis = self._admit(
                    rec, rec.state, rec.evidence, policy=b.get("policy"),
                    actor=b.get("actor", ""), seq=b.get("seq"))
                rebuilt[rid] = replace(rec, admission=admission,
                                       admission_basis=basis)
        self._records = rebuilt
        if not all(isinstance(k, str) and isinstance(v, str)
                   for k, v in keys.items()):
            raise StoreError(
                "snapshot applied_keys must map key -> record_id")
        self._applied_keys = dict(keys)
        requests = snap.get("applied_requests")
        if (not isinstance(requests, dict) or set(requests) != set(keys)
                or not all(isinstance(v, dict)
                           and isinstance(v.get("action"), str)
                           for v in requests.values())):
            raise StoreError(
                "snapshot applied_requests must name, for every key, the "
                "request it completed (AUD-102)")
        self._key_requests = {k: dict(v) for k, v in requests.items()}
        self._loaded_through = through
        # The snapshot names its position, not the record there; the
        # caller binds it to the checkpoint's hash once that is checked.
        self._loaded_hash = None
        binding = snap.get("policy_binding")
        policies = snap.get("policies", {})
        if binding is not None:
            if not isinstance(binding, dict) or not isinstance(
                    binding.get("seq"), int):
                raise StoreError("snapshot policy_binding is malformed")
            binding = {"seq": binding["seq"],
                       "publishers": _binding_publishers(binding, None)}
        if not isinstance(policies, dict) or not all(
                isinstance(v, dict) and isinstance(v.get("published"), list)
                for v in policies.values()):
            raise StoreError("snapshot policies are malformed")
        latest = snap.get("latest_wall")
        if latest is not None and (isinstance(latest, bool) or
                                   not isinstance(latest, (int, float))):
            raise StoreError("snapshot latest_wall is malformed")
        parties = snap.get("parties")
        if not isinstance(parties, dict) or not all(
                isinstance(v, list) and len(v) == 4 and isinstance(v[0], str)
                and isinstance(v[1], list) and type(v[2]) is int
                and (v[3] is None or type(v[3]) is int)
                for v in parties.values()):
            raise StoreError("snapshot parties are malformed")
        self._latest_wall = latest
        self._parties = {who: Party(v[0], tuple(v[1]), v[2], v[3])
                         for who, v in parties.items()}
        self._binding = binding
        if self._role_view is not None:
            # Same registry, or load_from would not have restored it
            # (_foreign_roles): the delegations it folded stand.
            try:
                self._role_view.restore(snap.get("roles"))
            except RoleError as exc:
                raise StoreError(f"snapshot roles: {exc}") from exc
        self._policy_view = {pid: {"publisher": v.get("publisher"),
                                   "published": [list(x)
                                                 for x in v["published"]],
                                   "withdrawn_seq": v.get("withdrawn_seq")}
                             for pid, v in policies.items()}

    # ---- checkpointing -------------------------------------------------
    def _anchor_untrue(self, p: dict, reached: float | None) -> str | None:
        """What an anchor says that this replay does not find so, or None
        (AUD-378). ``reached`` is the wall time that the history had reached
        before it.

        A load from a checkpoint takes the anchor's word for what 0..K replay
        to. No replay read it: a snapshot that somebody had written, vouched
        for by an anchor of theirs, restored a record PROMOTED that the
        history leaves PROPOSED, and a full load of the same log found
        nothing to say.

        It names the position directly before its own, where the one writer
        puts it, and the record there. The snapshot is compared where it is
        at hand and is this reducer's, under these role grants: one that is
        another's is not restored here either (:meth:`load_from`), and of one
        that is not held nothing can be said.
        """
        through, dg = p.get("through_seq"), p.get("state_digest")
        if type(through) is not int or through != self._loaded_through \
                or p.get("head_hash") != self._loaded_hash:
            return (f"names seq {through!r} and the head hash "
                    f"{str(p.get('head_hash'))[:12]!r}, and stands directly "
                    f"after seq {self._loaded_through}, which hashes to "
                    f"{str(self._loaded_hash)[:12]!r}")
        if not is_digest(dg):
            return f"cites its snapshot as {dg!r:.80}, which is no digest"
        if self._fetch is None:
            return None                                 # none to read it from
        mine = {**self.snapshot(), "latest_wall": reached}
        if digest(mine) == dg:
            return None
        try:
            held = self._fetch(dg)
        except Exception:                               # noqa: BLE001
            return None                                 # not at hand
        snap = json_object(held)
        if snap is None:
            return f"vouches for {dg[:12]}, which is no snapshot"
        if self._foreign_reducer(snap) or self._foreign_roles(snap):
            return None
        here, there = _told(mine), _told(snap)
        differ = sorted(k for k in {*here, *there}
                        if here.get(k) != there.get(k))
        return (f"vouches for the snapshot {dg[:12]}, whose "
                f"{', '.join(map(repr, differ))} this history does not "
                "replay to") \
            if differ else None

    def checkpoint(self, checkpoints, *, blobs=None,
                   actor: str = CHECKPOINT_ACTOR):
        """Verify the log in full, snapshot the projection, pin both.

        The snapshot goes into a content-addressed blob store and the
        checkpoint records its digest, so the two cannot drift: a snapshot
        whose bytes changed no longer resolves to the digest the checkpoint
        names, and :meth:`load_from` refuses it. This is why the checkpoint
        holds a digest rather than the state itself -- the state is evidence,
        and evidence in this package is stored in exactly one way.

        ``blobs`` defaults to the store's attached evidence store. Passing a
        separate one is allowed and is the right choice if snapshots should
        not share a retention policy with cited evidence.

        THE SAME CLAIM IS ALSO WRITTEN TO THE LOG.

        A checkpoint file is authenticated by nothing -- its self-hash is
        recomputable by anyone who can write the file, and the checkpoint
        module says so in its own docstring. So the file alone could say
        "the state at seq K is blob D" about any blob at all. The claim is
        therefore ALSO appended as a ``checkpoint.state`` record, where the
        hash chain covers it and rewriting it breaks verification.

        Returns the written :class:`~agent_substrate.checkpoint.Checkpoint`.
        """
        from . import checkpoint as cp_mod

        target = blobs if blobs is not None else self.evidence
        if target is None:
            raise StoreError(
                "checkpointing needs a blob store for the snapshot; attach "
                "one as AuthorityStore(log, evidence=...) or pass blobs=")

        # The log can have advanced since this projection last applied an
        # event: other subsystems share it, and other processes may write to
        # it. A checkpoint that pins the CURRENT head while holding a snapshot
        # taken at an earlier position describes neither, and load_from
        # refuses it -- correctly, and only long afterwards. So the projection
        # is brought up to the head first.
        #
        # This could not happen while the store was the only writer, which is
        # exactly why it appeared the moment the log became shared.
        head = self.log.verify().head_seq
        if self._loaded_through < head:
            self.load()
        made: dict = {}

        def under_lock(head_seq: int) -> dict:
            # THE SNAPSHOT, THE CHECKPOINT AND THE CLAIM AT ONE HEAD
            # (D-2026-116).
            #
            # They were three steps with nothing holding the log still
            # between them, so a process checkpointing beside another
            # snapshotted the state at one seq and anchored the checkpoint at
            # a later one -- the other's claim had landed in between. Four
            # processes did it on the first run, and the restart then refused
            # the checkpoint by raising. Under the writer lock nothing lands:
            # the projection is caught up to this head, snapshotted, and the
            # checkpoint created at the same head.
            self._fold_new()
            payload = canonical_bytes(self.snapshot())
            dg = target.put(payload, media_type="application/json")
            cp = cp_mod.create(self.log, state_digest=dg)
            if cp.seq != self._loaded_through:
                raise StoreError(
                    f"the snapshot covers seq {self._loaded_through} and the "
                    f"checkpoint would anchor at {cp.seq}; refusing to pin a "
                    "state to a position it does not describe")
            made["cp"] = cp
            # THE CLAIM GOES IN THE LOG, WHERE THE HASH CHAIN COVERS IT.
            #
            # The checkpoint is created FIRST, against the head the snapshot
            # describes, so cp.seq names that position rather than the
            # position of this record, which lands at cp.seq + 1 -- in the
            # tail load_from replays.
            #
            # If the process dies between the append and the write below, the
            # log carries an anchor for a checkpoint nobody has. That is a
            # fact about a snapshot that exists in the blob store and is
            # harmless; the reverse order would leave a checkpoint nothing
            # anchors, which is the state this whole record exists to make
            # unloadable.
            return {"actor": actor, "action": ACT_CHECKPOINT_STATE,
                    "target": f"seq:{cp.seq}",
                    "payload": {"through_seq": cp.seq, "state_digest": dg,
                                "head_hash": cp.head_hash}}

        self.log.append_decided(under_lock, judge=self._judge)
        checkpoints.write(made["cp"])
        return made["cp"]

    @classmethod
    def recover(cls, log, checkpoints, *, blobs, evidence=None,
                origins=None, roles=None) -> tuple:
        """Restart a projection, deciding by the checkpoint audit how.

        THE PRODUCTION RECOVERY PATH (R41). A restarting process asks the
        store's checkpoints what they are, against THIS log, and loads
        accordingly; it never takes a checkpoint on trust and never reports
        "nothing usable" as success:

        * USABLE (or UNPARSEABLE with something usable) -- the newest
          checkpoint that describes the log is restored and the tail folded:
          CHECKPOINT_ASSISTED, with the weaker trust that implies -- the
          prefix is not re-read, ``loaded_prefix_verified`` is False, and a
          corrupt newer checkpoint is reported, not skipped silently. That
          the snapshot is what the prefix replays to is taken from the log's
          own anchor, which whoever can append can write: a full replay that
          has the snapshot asks it, and refuses the history (AUD-378);
        * NONE_USABLE -- the store holds checkpoints and none describes this
          log (foreign, corrupt, or ahead of a truncated log): a full replay
          from genesis, and the verdict says NONE_USABLE -- a recovery that
          found its checkpoints useless is not a healthy one;
        * EMPTY -- a full replay; nothing to report.

        A snapshot of another reducer falls back to genesis inside
        :meth:`load_from` and says so (``checkpoint_refusal``). Truncation of
        the log's tail is the head witness's to detect, on every read --
        a checkpoint cannot vouch for records after it. The checkpoint is
        never a second source of truth: the restored state must equal what
        the log replays to, which :meth:`recover_and_compare` checks.

        Returns ``(store, report)``."""
        audit = checkpoints.audit(log)
        report = {"verdict": audit.verdict,
                  "classified": [list(x) for x in audit.classified],
                  "problems": list(audit.problems),
                  "not_describing": list(audit.not_describing)}
        if audit.verdict in ("USABLE", "UNPARSEABLE"):
            try:
                store = cls.load_from(log, checkpoints, blobs=blobs,
                                      evidence=evidence, origins=origins,
                                      roles=roles)
            except StoreError as exc:
                # A checkpoint the audit could not fault -- it parses and
                # names this log's bytes -- that load_from refuses anyway: its
                # snapshot does not describe the position it anchors, or does
                # not resolve. A restart must not depend on it and must not
                # fail on it either: a full replay, reported as the unhealthy
                # recovery it is (D-2026-116).
                store = cls(log, evidence=evidence, origins=origins,
                            roles=roles).load()
                report.update(mode="FULL_REPLAY", checkpoint_seq=None,
                              prefix_verified=store.loaded_prefix_verified,
                              refusal=str(exc), healthy=False)
                return store, report
            refusal = store.checkpoint_refusal
            report.update(
                mode="FULL_REPLAY_FOREIGN_REDUCER" if refusal
                else "CHECKPOINT_ASSISTED",
                checkpoint_seq=None if refusal else audit.describing[-1],
                prefix_verified=store.loaded_prefix_verified,
                refusal=refusal,
                healthy=audit.verdict == "USABLE" and not refusal)
            return store, report
        store = cls(log, evidence=evidence, origins=origins,
                    roles=roles).load()
        report.update(mode="FULL_REPLAY", checkpoint_seq=None,
                      prefix_verified=store.loaded_prefix_verified,
                      refusal=None, healthy=audit.verdict == "EMPTY")
        return store, report

    @classmethod
    def recover_and_compare(cls, log, checkpoints, *, blobs, evidence=None,
                            origins=None, roles=None) -> tuple:
        """:meth:`recover`, then a full replay, and the two compared record
        by record: ``(store, report)`` with ``report["agrees"]``."""
        store, report = cls.recover(log, checkpoints, blobs=blobs,
                                    evidence=evidence, origins=origins,
                                    roles=roles)
        full = cls(log, evidence=evidence, origins=origins,
                   roles=roles).load()
        a = {k: (v.state.value, v.evidence, v.proposer)
             for k, v in store.all_records().items()}
        b = {k: (v.state.value, v.evidence, v.proposer)
             for k, v in full.all_records().items()}
        report["agrees"] = a == b
        report["records"] = len(b)
        return store, report

    @classmethod
    def load_from(cls, log, checkpoints, *, blobs, evidence=None,
                  origins=None, authenticator=None, roles=None,
                  require_checkpoint: bool = False) -> "AuthorityStore":
        """Load by restoring the newest usable snapshot and replaying the tail.

        This is the cheap load, and it is cheap for the same reason it is
        weaker: the records before the checkpoint are never read, so tampering
        with them is invisible here. ``store.loaded_prefix_verified`` is False
        afterwards, and stays False, so a caller can tell which kind of load
        produced the state they are holding.

        Falls back to a full :meth:`load` when no usable checkpoint exists --
        unless ``require_checkpoint``, which turns a missing checkpoint into
        an error rather than a silent switch to the expensive path. Use it
        where a sudden O(n) load would be a problem worth hearing about.

        A snapshot produced by a DIFFERENT REDUCER is not usable either, and
        takes the same exit: replay from genesis, or refuse under
        ``require_checkpoint``. :attr:`checkpoint_refusal` says why, so the
        switch to the expensive path is never silent.
        """
        from . import checkpoint as cp_mod

        store = cls(log, evidence=evidence, origins=origins,
                    authenticator=authenticator, roles=roles)
        if authenticator is not None:
            # A snapshot says nothing about who wrote the records before
            # it, so an authenticated load reads them all.
            return store.load()
        cp = checkpoints.latest_usable(log)
        if cp is None:
            if require_checkpoint:
                raise StoreError(
                    "no usable checkpoint for this log, and one was required")
            return store.load()
        if cp.state_digest is None:
            raise StoreError(
                f"checkpoint at seq {cp.seq} pins no snapshot; it records a "
                "log position only and cannot restore a projection")

        raw = blobs.get(cp.state_digest)      # verified on read by the store
        try:
            snap = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise StoreError(
                f"snapshot {cp.state_digest[:12]} is unparseable: "
                f"{type(exc).__name__}") from exc

        # SAME LOG, DIFFERENT REDUCER, DIFFERENT PROJECTION.
        #
        # The snapshot is what the reducer of its day made of 0..cp.seq.
        # Restoring it and folding the tail with THIS reducer builds a state
        # neither version of the code computes from the log. Checked before
        # anything is restored, because the only correct response is to not
        # use the snapshot at all.
        refusal = cls._foreign_reducer(snap) or store._foreign_roles(snap)
        if refusal is not None:
            if require_checkpoint:
                raise StoreError(
                    f"checkpoint at seq {cp.seq} holds a snapshot this "
                    f"reducer did not produce ({refusal}), and a checkpoint "
                    "was required. Replaying from genesis is the only "
                    "correct load; refusing rather than doing it silently.")
            store = store.load()
            store._checkpoint_refusal = refusal
            return store
        store._restore(snap)

        if store._loaded_through != cp.seq:
            raise StoreError(
                f"snapshot covers the log through seq "
                f"{store._loaded_through} but the checkpoint anchors at "
                f"{cp.seq}; refusing to replay from a position the snapshot "
                "does not describe")
        store._loaded_hash = cp.head_hash

        # ONE read of the tail: the records folded below are the records
        # this report checked. Until D-2026-70 the tail was verified here and
        # then read AGAIN for the fold, under a comment claiming it was "the
        # tail this load already reads and already verified" -- it was the
        # tail a second read returned, which is whatever had been appended by
        # then, checked by nothing.
        report, tail = cp_mod.read_verified_with(log, cp)
        report_ok = getattr(report, "ok", False)
        if not report_ok:
            raise ChainBroken("; ".join(report.problems) or "chain invalid")

        # WHAT THE CHECKPOINT FILE SAYS, AGAINST WHAT THE LOG SAYS.
        #
        # Until D-2026-30 the snapshot was pinned only by the checkpoint
        # file, whose self-hash anyone able to write the file can recompute.
        # A rewritten checkpoint naming a forged snapshot loaded cleanly,
        # produced a record the gate would have refused, and left the log
        # verifying perfectly -- because the forgery was never in the log.
        #
        # The anchoring record is in the verified tail, so the check costs
        # nothing beyond the comparison.
        anchored = False
        for ev in tail:
            if ev.action == ACT_CHECKPOINT_STATE:
                p = ev.payload if isinstance(ev.payload, dict) else {}
                if p.get("through_seq") == cp.seq:
                    if p.get("state_digest") != cp.state_digest:
                        raise StoreError(
                            f"checkpoint at seq {cp.seq} pins snapshot "
                            f"{str(cp.state_digest)[:12]} but the log records "
                            f"{str(p.get('state_digest'))[:12]} for that "
                            "position. The log is what the projection is "
                            "reconstructed from; a file claiming otherwise is "
                            "claiming a state this history never reached.")
                    # The head hash is NOT re-compared here, deliberately.
                    #
                    # verify_with above already required the record at the
                    # checkpoint's offset to BE at cp.seq and to hash to
                    # cp.head_hash. A checkpoint whose head hash is wrong
                    # dies there, with a message about the log's bytes,
                    # before this loop runs. A comparison here would be a
                    # guard no mutation can kill -- which this repository
                    # has removed four times already rather than keep as a
                    # line that looks like protection and is not.
                    #
                    # The record still CARRIES head_hash: the second reader
                    # checks it against the record actually at that seq,
                    # which is a different question asked by a different
                    # reader, and that one is killable.
                    anchored = True
            store._apply(ev)
        if not anchored:
            raise StoreError(
                f"checkpoint at seq {cp.seq} is not anchored in the log: no "
                "checkpoint.state record names that position. A snapshot "
                "nothing in the hash chain vouches for is a file, and a file "
                "is not evidence about a history.")
        store._loaded_prefix_verified = False
        return store

    @property
    def loaded_prefix_verified(self) -> bool:
        """False when this projection came from a checkpoint, not a full read.

        Exposed rather than inferred, because "did anyone actually check the
        first ten thousand records" is not a question a caller should have to
        reconstruct from how the object was built.
        """
        return self._loaded_prefix_verified

    @property
    def checkpoint_refusal(self) -> str | None:
        """Why :meth:`load_from` discarded a snapshot and replayed, if it did.

        None when a checkpoint was used or none existed. A string when one
        existed and was refused because a different reducer produced it --
        the case where the expensive path was the correct one, and a caller
        wondering why a checkpointed load took O(n) deserves the answer.
        """
        return self._checkpoint_refusal

    # ---- reducer identity -----------------------------------------------
    @classmethod
    def reducer_identity(cls) -> ReducerIdentity:
        """The identity of the reducer THIS class folds events with.

        Computed from the class, so a subclass that overrides ``_apply`` --
        or inherits it -- is identified by the code that actually runs.
        """
        return identity_of(cls, projection_kind=PROJECTION_KIND,
                           reducer="_apply", reducer_version=REDUCER_VERSION,
                           projection_schema_version=SNAPSHOT_VERSION)

    def _foreign_roles(self, snap) -> str | None:
        """Why ``snap`` was folded under other role grants than this
        reader enforces, or None.

        A snapshot's records were decided under the registry its store held.
        Restored by a reader holding another one, or none, they would stand
        unexamined under grants nobody checked them against. The way a role
        would be gained through recovery is closed here. The snapshot is not
        used, and a full replay decides every record under this reader's
        registry."""
        held = snap.get("roles") if isinstance(snap, dict) else None
        if self._role_view is None:
            return None if held is None else (
                "the snapshot was folded under a role registry, and this "
                "reader enforces none")
        if not isinstance(held, dict):
            return ("the snapshot was folded without a role registry, and "
                    "this reader enforces one")
        if held.get("registry") != self.roles.digest:
            return (f"the snapshot was folded under role registry "
                    f"{str(held.get('registry'))[:12]}, and this reader "
                    f"enforces {self.roles.digest[:12]}")
        return None

    @classmethod
    def _foreign_reducer(cls, snap) -> str | None:
        """Why ``snap`` was not produced by this reducer; None if it was.

        A snapshot that cannot establish its producer -- an older schema, a
        missing or malformed identity, an unreadable source digest on either
        side -- is foreign. "Cannot tell" is never "same".
        """
        if not isinstance(snap, dict):
            return None             # malformed, not foreign: _restore refuses
        if snap.get("snapshot_version") != SNAPSHOT_VERSION:
            return (f"snapshot schema v{snap.get('snapshot_version')!r}, this "
                    f"code reads v{SNAPSHOT_VERSION}")
        try:
            theirs = ReducerIdentity.from_record(snap.get("projection"))
        except ProjectionIdentityError as exc:
            return f"no valid reducer identity ({exc})"
        why = cls.reducer_identity().refusals(theirs)
        return "; ".join(why) if why else None

    # ---- reads --------------------------------------------------------
    def get(self, record_id: str) -> Record:
        try:
            return self._records[record_id]
        except KeyError:
            raise UnknownRecord(record_id) from None

    def all_records(self) -> dict:
        return dict(self._records)

    def canonical(self) -> dict:
        """Records that carry canonical authority, foundations included.

        A RECORD IS CANONICAL WHEN ITS STATE SAYS SO **AND** EVERYTHING IT
        RESTS ON IS CANONICAL TOO.

        This used to be the first half alone, and the second half was
        somebody's job to remember. ``store.py`` applies one event at a time
        and never looks at dependents; :mod:`agent_substrate.invalidation`
        cascades only when a caller runs it. So revoking a foundation left
        every record promoted on the strength of it still PROMOTED, still
        returned here, and still described as canonical authority -- with every
        individual transition legal and nothing in the enforcement path able
        to say otherwise. The auditor reported it as a provenance gap, which
        is an observation after the fact rather than an answer to "what is
        canonical right now".

        It is transitive by construction, because the shortcut is the bug
        :mod:`agent_substrate.invalidation` was written against: marking, or
        here excluding, only the immediate children leaves the grandchild
        canonical on the same withdrawn input.

        A dependency cycle resolves to NOT canonical. A cycle is a modelling
        error, and the fail-closed answer to "is this authority sound" when
        the graph cannot say is no.

        A record is counted once everything it rests on has been: from the
        foundations up, and one step for each edge. It was asked of each
        record by calling this of what it rests on, and a chain of a thousand
        records ended the interpreter's stack: nothing that such a store held
        could be read as canonical, and no invalidation reached its end
        (AUD-281).

        This does not change any record's ``state``: a withdrawal still
        leaves its dependents PROMOTED until a cascade runs, and the audit
        gap for that is still the right report. What changes is that reading
        the canonical set no longer hands back authority resting on an input
        nobody believes any more.
        """
        waits: dict = {}        # record -> what it rests on and is not
        carries: dict = {}      # counted yet; and what rests on a record
        for rid, rec in self._records.items():
            if rec.state is not State.PROMOTED:
                continue
            if (rec.kind == result_rules.KIND
                    and rec.admission != result_rules.ADMITTED):
                # PROMOTED on evidence this reader cannot re-derive is a
                # position in the log, not authority it can stand behind.
                continue
            waits[rid] = set(rec.depends_on)
            for dep in waits[rid]:
                carries.setdefault(dep, []).append(rid)
        sound = [rid for rid, on in waits.items() if not on]
        for rid in sound:                     # it grows while it is walked
            for above in carries.get(rid, ()):
                waits[above].discard(rid)
                if not waits[above]:
                    sound.append(above)
        # What still waits rests on a record that is not canonical, or on
        # itself: a cycle decides nothing.
        counted = set(sound)
        return {k: v for k, v in self._records.items() if k in counted}

    # ---- writes -------------------------------------------------------
    def create(self, *, record_id: str, kind: str, proposer: str,
               evidence: dict | None = None, depends_on: tuple = (),
               policy_id: str | None = None,
               idempotency_key: str | None = None) -> Record:
        # THE FORM THE REPLAY READS, held before anything else (AUD-184,
        # AUD-185): what this writes, the replay takes back. depends_on is
        # read once, here; an iterator was spent by the existence check
        # below, and the record written depending on nothing.
        if not isinstance(record_id, str) or not record_id:
            raise StoreError(
                f"a record id is a non-empty string, not {record_id!r}")
        if not isinstance(kind, str) or not kind:
            raise StoreError(
                f"{record_id!r}: a kind is a non-empty string, not {kind!r}")
        _require_policy_id(policy_id, repr(record_id))
        _require_key(idempotency_key)
        depends_on = _record_ids(depends_on, f"{record_id!r}'s dependencies")
        # Read the log before deciding anything. Every check below is about
        # the state of the store, and this projection's copy of it is only
        # current until another process writes.
        self.catch_up()
        # Order matters and was wrong once: checking existence first made the
        # idempotent branch unreachable, because a completed create always
        # leaves the record in place. A retried request would then get
        # "already exists" -- which is exactly the failure an idempotency key
        # is bought to prevent.
        if idempotency_key:
            done_for = self._applied_keys.get(idempotency_key)
            if done_for is not None:
                if done_for != record_id:
                    raise StoreError(
                        f"idempotency key {idempotency_key!r} already "
                        f"completed a request for {done_for!r}; reusing it "
                        f"for {record_id!r} would return the wrong record")
                self._require_retry(idempotency_key, record_id, {
                    "action": ACT_CREATE, "actor": proposer,
                    "record_id": record_id, "kind": kind,
                    "evidence": dict(evidence or {}),
                    "depends_on": list(depends_on), "policy_id": policy_id})
                return self.get(record_id)
        evidence = dict(evidence or {})
        for k, v in evidence.items():
            if not is_digest(v):
                raise StoreError(
                    f"evidence {k!r} must be a sha256 digest so it cannot be "
                    f"altered after being cited; got {type(v).__name__}")
        self._require_evidence_exists(evidence)

        def build():
            # A request under this key that completed between the check
            # above and this lock is the retry the key is for (AUD-098):
            # answered with its record, not refused as one that exists.
            if idempotency_key and idempotency_key in self._applied_keys:
                raise _KeyApplied()
            # Re-checked on every attempt, against the log as it stands.
            # "This id is free" and "these dependencies exist" are both
            # facts about a moment, and another process creating the same id
            # between the check and the write is exactly the race.
            if record_id in self._records:
                raise StoreError(f"record {record_id!r} already exists")
            for dep in depends_on:
                if dep not in self._records:
                    raise StoreError(
                        f"dependency {dep!r} does not exist; a record may "
                        "not depend on something unrecorded")
            # WHO MAY PROPOSE (AUD-011), at the position this is written at.
            if self._role_view is not None:
                try:
                    self._role_view.require(
                        proposer, PROPOSER, f"kind:{kind}",
                        self._loaded_through + 1, what=f"{record_id!r}: ")
                except RoleRefused as exc:
                    raise StoreError(str(exc)) from exc
            return dict(
                actor=proposer, action=ACT_CREATE, target=record_id,
                payload={"record_id": record_id, "kind": kind,
                         "proposer": proposer, "state": INITIAL.value,
                         "evidence": evidence,
                         "depends_on": list(depends_on),
                         "policy_id": policy_id,
                         "idempotency_key": idempotency_key})

        try:
            self._append_decided(build)
        except _KeyApplied:
            return self.create(
                record_id=record_id, kind=kind, proposer=proposer,
                evidence=evidence, depends_on=depends_on,
                policy_id=policy_id, idempotency_key=idempotency_key)
        return self.get(record_id)

    def transition(self, *, record_id: str, dst: State, actor: str,
                   role: Role, evidence: dict | None = None,
                   policy_id: str | None = None,
                   expected_revision: int | None = None,
                   stale_reason: str | None = None,
                   idempotency_key: str | None = None) -> Record:
        """Authorize and commit a state transition."""
        # The form the replay reads (AUD-185).
        _require_policy_id(policy_id, repr(record_id))
        if stale_reason is not None and not isinstance(stale_reason, str):
            raise StoreError(
                f"{record_id!r}: a stale reason is a string, not "
                f"{type(stale_reason).__name__}")
        _require_key(idempotency_key)
        self.catch_up()
        if idempotency_key:
            done_for = self._applied_keys.get(idempotency_key)
            if done_for is not None:
                if done_for != record_id:
                    raise StoreError(
                        f"idempotency key {idempotency_key!r} already "
                        f"completed a request for {done_for!r}; reusing it "
                        f"for {record_id!r} would return the wrong record")
                self._require_retry(idempotency_key, record_id, {
                    "action": ACT_TRANSITION, "actor": actor,
                    "record_id": record_id,
                    "dst": getattr(dst, "value", dst),
                    "role": getattr(role, "value", role),
                    "evidence": dict(evidence or {}), "policy_id": policy_id,
                    "stale_reason": stale_reason})
                return self.get(record_id)
        evidence = dict(evidence or {})

        def build():
            # The retry the key is for, completed since the check above
            # (AUD-098): answered with the record, not refused as a move
            # from a state the record has left.
            if idempotency_key and idempotency_key in self._applied_keys:
                raise _KeyApplied()
            # EVERY decision here is re-made against the log at the instant
            # of the write: the source state, the revision, the edge and the
            # evidence. A transition recorded from a src the replay has
            # already left leaves a perfectly valid chain nobody can replay.
            cur = self.get(record_id)
            if (expected_revision is not None
                    and cur.revision != expected_revision):
                raise ConcurrencyError(
                    f"{record_id}: expected revision {expected_revision}, "
                    f"found {cur.revision}; the record changed since it was "
                    "read")
            req = TransitionRequest(
                record_id=record_id, src=cur.state, dst=dst, actor=actor,
                role=role, evidence={**cur.evidence, **evidence},
                proposer=cur.proposer, policy_id=policy_id or cur.policy_id,
                prior_evidence=cur.evidence)
            # raises TransitionError if not permitted, including when a
            # cited digest does not resolve in the attached evidence store
            edge = check(req, resolve=self._resolver)
            # The edge permits the role; the registry says whether THIS
            # actor holds it, here (AUD-011).
            if self._role_view is not None:
                try:
                    self._role_view.require(
                        actor, AUTHORITY_ROLES[role.value],
                        f"kind:{cur.kind}", self._loaded_through + 1,
                        what=f"{record_id} {cur.state.value} -> "
                             f"{dst.value} as {role.value}: ")
                except RoleRefused as exc:
                    raise TransitionError(str(exc)) from exc
            # decided BEFORE the append, so the refused edge never reaches
            # the log; replay refuses it too (_admit), for a log written
            # by something other than this method
            learned = learned_rules.refusal(cur.kind, dst)
            if learned is not None:
                raise StoreError(f"{record_id}: {learned}")
            # The binding is judged at the position and the time this record
            # is written with, which is what its replay will judge it at.
            now = time.time()
            if dst is State.PROMOTED:
                refusal = self._policy_refusal(
                    policy_id or cur.policy_id, req.evidence.get("policy_id"),
                    self._loaded_through + 1,
                    judged_at(self._latest_wall, now))
                if refusal is not None:
                    raise StoreError(f"{record_id} -> PROMOTED: {refusal}")
            payload = {"record_id": record_id, "src": cur.state.value,
                       "dst": dst.value, "role": role.value,
                       "evidence": evidence,
                       "policy_id": policy_id or cur.policy_id,
                       "stale_reason": stale_reason,
                       "edge_reason": edge.reason,
                       "idempotency_key": idempotency_key}
            if cur.kind == result_rules.KIND and dst in (State.VERIFIED,
                                                         State.PROMOTED):
                self._require_admissible(cur, dst, req.evidence, actor)
                # The durable record names the rule it was admitted under,
                # so replay decides it under THAT rule and not under
                # whatever this code says in a later version.
                payload["admission_policy"] = result_rules.CURRENT_POLICY
            return dict(actor=actor, action=ACT_TRANSITION,
                        target=record_id, payload=payload, wall_time=now)

        try:
            self._append_decided(build)
        except _KeyApplied:
            return self.transition(
                record_id=record_id, dst=dst, actor=actor, role=role,
                evidence=evidence, policy_id=policy_id,
                expected_revision=expected_revision,
                stale_reason=stale_reason, idempotency_key=idempotency_key)
        return self.get(record_id)

    def _require_retry(self, key: str, record_id: str, asked: dict) -> None:
        """Refuse ``asked`` under ``key`` unless it is the request the key
        completed for ``record_id``: its retry (AUD-102).

        Answered as the retry, another request under a spent key returned
        the record as it stood and wrote nothing -- a revocation under the
        key its promotion spent left the record PROMOTED and canonical, and
        the caller was told nothing had failed. The scheduler refuses the
        same reuse for different work (test_13 of the hostile campaign).

        A move that names no policy asks for the record's own, which is
        what its first attempt recorded however it named it; so a retry
        that names none is the retry of either.
        """
        done = self._key_requests.get(key)
        same = done is not None and all(
            done.get(f) == v or (f == "policy_id" and v is None
                                 and asked["action"] == ACT_TRANSITION)
            for f, v in asked.items())
        if not same:
            what = "nothing this store can name" if done is None else (
                f"{done.get('action')} by {done.get('actor')!r}"
                + (f" to {done['dst']}" if done.get("dst") else ""))
            raise StoreError(
                f"idempotency key {key!r} already completed a different "
                f"request for {record_id!r} ({what}); answered as its "
                "retry, this one would be done by nothing and reported "
                "done")

    # ---- the policy binding (D-2026-148) --------------------------------
    @property
    def policy_binding(self) -> dict | None:
        """``{"seq", "publishers"}`` if this history binds promotions to
        published policies, else None."""
        return None if self._binding is None else {
            "seq": self._binding["seq"],
            "publishers": list(self._binding["publishers"])}

    def bind_policies(self, *, actor: str, publishers) -> dict:
        """Declare that every later promotion on this history names a
        policy published on it by one of ``publishers`` and still in force.
        Once per history; it narrows what promotes and widens nothing."""
        named = _binding_publishers({"publishers": list(publishers)}, None)

        def build():
            if self._binding is not None:
                raise StoreError(
                    f"the policy binding was already declared at seq "
                    f"{self._binding['seq']}")
            return dict(actor=actor, action=ACT_POLICY_BINDING,
                        target="authority.promotion",
                        payload={"publishers": named})

        self._append_decided(build)
        return self.policy_binding or {}

    def _require_binding_owner(self, actor: str, seq: int) -> None:
        """Under a role registry, whose policies promote on this history is
        said by a POLICY_OWNER of every policy (AUD-272). It is said once,
        and whoever said it first said it for good, of itself if it liked."""
        self._require_role(actor, (POLICY_OWNER,), "policy:*", seq,
                           "names whose policies promote on this history")

    def _require_may_depend(self, rec: "Record", actor: str,
                            seq: int) -> None:
        """Under a role registry, who may make a record rest on another
        (AUD-271): whoever proposed it, until a verifier takes the claim up,
        and then a verifier or a promoter of its kind. A record that rests on
        one that does not stand is not canonical, and a dependency is never
        taken away: added by anybody, it took a promoted record out of the
        canonical set for good."""
        what = f"makes {rec.record_id!r} rest on another record"
        if rec.state is not INITIAL:
            self._require_role(actor, (VERIFIER, PROMOTER),
                               f"kind:{rec.kind}", seq, what)
            return
        self._require_role(actor, (PROPOSER,), f"kind:{rec.kind}", seq, what)
        if self._role_view is not None and actor != rec.proposer:
            raise StoreError(
                f"seq {seq}: {actor!r} {what}, which {rec.proposer!r} "
                "proposed; until a verifier takes the claim up, what it rests "
                "on is its proposer's to say")

    def _require_role(self, actor: str, roles: tuple, value: str, seq: int,
                      what: str) -> None:
        if self._role_view is None:
            return
        try:
            self._role_view.require(actor, roles, value, seq)
        except RoleRefused as exc:
            raise StoreError(f"seq {seq}: {actor!r} {what}: {exc}. Presence "
                             "in the log is not authority.") from exc

    def _require_policy_owner(self, ev) -> None:
        """Under a role registry, a policy version a promotion may stand on
        was published by a POLICY_OWNER of that policy (AUD-011). The
        policy store refuses any other; so does this reader, rather than
        letting a promotion stand on a version that store refused."""
        view = self._role_view
        p = ev.payload if isinstance(ev.payload, dict) else {}
        doc = p.get("document") if ev.action == _POLICY_PUBLISH else None
        pid = doc.get("policy_id") if isinstance(doc, dict) else None
        if view is None or not isinstance(pid, str):
            return
        refusal = view.refusal(ev.actor, POLICY_OWNER, f"policy:{pid}",
                               ev.seq)
        if refusal is not None:
            raise StoreError(
                f"seq {ev.seq}: {ev.actor!r} published a version of {pid!r}: "
                f"{refusal[0]}: {refusal[1]}. Presence in the log is not "
                "authority.")

    def _fold_policy_record(self, ev) -> None:
        p = ev.payload if isinstance(ev.payload, dict) else {}
        if ev.action == _POLICY_PUBLISH:
            doc = p.get("document")
            if not isinstance(doc, dict):
                return
            pid, version = doc.get("policy_id"), doc.get("version")
            if not isinstance(pid, str) or not isinstance(version, int):
                return
            not_after = doc.get("not_after")
            view = self._policy_view.setdefault(
                pid, {"publisher": ev.actor, "published": [],
                      "withdrawn_seq": None})
            # The publisher a binding asks about is the publisher of the
            # version in force, the latest (AUD-015): a later version by
            # someone else is the one a promotion after it stands on.
            view["publisher"] = ev.actor
            view["published"].append(
                [ev.seq, version,
                 not_after if isinstance(not_after, (int, float))
                 and not isinstance(not_after, bool) else None])
        else:
            pid = p.get("policy_id")
            view = self._policy_view.get(pid) if isinstance(pid, str) \
                else None
            if view is not None and view["withdrawn_seq"] is None:
                view["withdrawn_seq"] = ev.seq

    def _policy_refusal(self, policy_id, cited, seq: int,
                        wall_time: float) -> str | None:
        """Why a promotion at ``seq`` and ``wall_time`` naming ``policy_id``
        (and citing ``cited`` in its evidence) is not bound to a policy in
        force; None if it is, or if this history declared no binding."""
        if self._binding is None:
            return None
        for pid in dict.fromkeys(x for x in (policy_id, cited)
                                 if x is not None):
            # The view holds what was folded before this position -- in a
            # replay, the records before it; live, the head -- so every
            # version in it was published by then.
            view = self._policy_view.get(pid)
            live = [] if view is None else view["published"]
            if view is None or not live:
                return (f"policy {pid!r} was not published on this history "
                        f"by seq {seq}; an unpublished policy authorizes "
                        "nothing")
            if view["publisher"] not in self._binding["publishers"]:
                return (f"policy {pid!r} was published by "
                        f"{view['publisher']!r}, who is not a policy "
                        "authority this history names "
                        f"({self._binding['publishers']})")
            if view["withdrawn_seq"] is not None and \
                    view["withdrawn_seq"] <= seq:
                return (f"policy {pid!r} was withdrawn at seq "
                        f"{view['withdrawn_seq']}")
            not_after = live[-1][2]
            if not_after is not None and wall_time > not_after:
                return (f"policy {pid!r} version {live[-1][1]} expired at "
                        f"{not_after}, before this promotion "
                        f"(wall time {wall_time})")
        if policy_id is None and cited is None:
            return "a bound promotion names no policy"
        return None

    def _require_admissible(self, cur: "Record", dst: State,
                            evidence: dict, actor: str) -> None:
        """A scientific result is VERIFIED only on evidence that supports it,
        produced by governed execution. Decided BEFORE the append: live, what
        cannot be established is refused, because a claim that cannot be
        checked must not become a permanent fact of the log.

        The edge's own rule is that the cited report EXISTS; for this kind
        that is not enough, so the content is read and held to the current
        admission policy of :mod:`agent_substrate.result_rules`, and its origin
        is asked of the governed-execution view.
        """
        try:
            problems = result_rules.admission_problems(
                result_rules.CURRENT_POLICY, evidence, fetch=self._fetch,
                origins=self.origins, proposer=cur.proposer, actor=actor,
                before_seq=self._loaded_through + 1,
                verified_by=self._judge_of(cur, dst))
        except result_rules.EvidenceUnavailable as exc:
            raise TransitionError(
                f"a scientific_result cannot be verified here: {exc}"
            ) from None
        if problems:
            raise TransitionError(
                "the cited evidence does not support this scientific "
                f"result: {'; '.join(problems)}")

    def _require_evidence_exists(self, evidence: dict) -> None:
        """Refuse a citation at creation time, not only at promotion time.

        Catching a fabricated digest here means the log never records it. If
        the check happened only at the gate, the fabrication would already be
        a permanent, hash-chained fact by the time anyone noticed -- true
        forever that the agent claimed it, and impossible to remove.
        """
        if self.evidence is None:
            return
        from .evidence import UnknownEvidence, require_resolvable
        try:
            require_resolvable(evidence, self.evidence.contains)
        except UnknownEvidence as exc:
            raise StoreError(str(exc)) from exc

    def add_dependency(self, *, record_id: str, depends_on: tuple,
                       actor: str = "SYSTEM") -> Record:
        # Read once (AUD-184): an iterator was spent by the checks below,
        # and recorded as no dependency at all.
        depends_on = _record_ids(depends_on,
                                 f"{record_id!r}'s new dependencies")
        self.catch_up()

        def build():
            self.get(record_id)  # raises UnknownRecord if it does not exist
            for dep in depends_on:
                if dep not in self._records:
                    raise StoreError(f"dependency {dep!r} does not exist")
                if dep == record_id:
                    raise StoreError(
                        f"{record_id!r} cannot depend on itself")
            return dict(
                actor=actor, action=ACT_DEPEND, target=record_id,
                payload={"record_id": record_id,
                         "depends_on": list(depends_on)})

        self._append_decided(build)
        return self.get(record_id)
