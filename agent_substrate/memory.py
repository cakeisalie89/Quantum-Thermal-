"""Durable memory: what the agent remembers, and why that is not authority.

THE DISTINCTION THIS MODULE EXISTS TO KEEP

An agent that runs for months needs to carry conclusions forward. The danger
is not that it remembers; it is that a remembered sentence gradually acquires
the standing of a checked one. "We established last month that the coupling
term is negligible" is a proposal with a long history, and a system that
cannot tell it apart from a verified result will eventually promote it.

So memory here is a separate kind of record with a separate store, and the
separation is structural rather than advisory:

  * a memory entry lives in the event log, NEVER in the evidence store, so its
    digest does not resolve as evidence and any transition citing it is
    refused by the check that already exists;
  * nothing in the authority path imports this module -- the layering test
    enforces the direction, so an authority decision CANNOT read memory even
    by mistake;
  * an entry names what it was derived from, and when one of those sources is
    invalidated the entry becomes STALE without anyone having to remember to
    do it.

WHAT A MEMORY MAY DO

Influence a proposal. Provide a starting point. Say "last time this failed for
reason X". All of that is useful and none of it is authority.

WHAT A MEMORY MAY NOT DO

Become evidence. Satisfy a gate. Stand in for a verification. Assert its own
confidence into a decision. Override a policy. Those are refused, and each
refusal has a test named after the attack rather than after the method.

RETRIEVABLE MEMORY KEEPS ITS LOWER AUTHORITY

Memory that cannot be searched is memory nobody uses, so :meth:`recall`
exists. What it deliberately does NOT do is put memory into the document
index: the corpus there is an allowlisted set of governed documents, and
letting an agent's own notes join it would mean an agent could write text
into the corpus it is later handed back with the retrieval layer's
provenance on it. That is the attack the corpus allowlist exists to stop, and
routing memory around it through a shared index would reopen it one import
away.

So recall is a SEPARATE surface over a separate store, and every hit carries
the two facts that keep it in its place: ``evidence_status``, which never
varies, and ``status``, which is the system's view rather than the author's.
Non-current entries are excluded unless a caller asks for them by name, and
when included they arrive carrying the status that says why they are not
current. A retrieval that quietly returned a RETRACTED entry would undo the
retraction for every reader who searched instead of listing.

STATUS IS NOT CONFIDENCE

``confidence`` is the author's own estimate and is treated as commentary --
recorded, never compared, never summed. ``status`` is the system's, derived
from events: an entry goes STALE when a source is invalidated, SUPERSEDED when
a later entry replaces it, RETRACTED when its author withdraws it. A reader
that filters on status is asking the system; one that filters on confidence is
asking the agent about itself.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from enum import Enum

from . import actions
from .canonical import digest, reads_as_digest
from .events import (
    EventLogError, projection_fold, projection_load, require_extends,
)

ACT_MEMORY_WRITE = "memory.write"
ACT_MEMORY_STATUS = "memory.status"
#: A source withdrawn, recorded whether or not anything rests on it yet
#: (AUD-044).
ACT_MEMORY_INVALIDATE = "memory.invalidate"

#: An entry longer than this is refused. Memory that nobody can read is not
#: memory, and an unbounded entry is a replay-time memory bomb.
MAX_ENTRY_BYTES = 16 * 1024

#: And a bound across ALL entries. The per-entry bound alone stops one large
#: write and permits a million small ones, which reaches the same place more
#: slowly: every reader of the log rebuilds the whole store in memory, so an
#: unbounded total is a replay-time bomb assembled from acceptable pieces.
#:
#: Counted over LIVE text only -- retracted and superseded entries keep their
#: bytes in the log, and must, because the history is the point. What this
#: bounds is what a projection holds and what a recall has to search.
MAX_TOTAL_BYTES = 4 * 1024 * 1024

#: How many hits :meth:`MemoryStore.recall` will return at most. Bounded for
#: the same reason retrieval's k is: an unbounded result set is a way to make
#: any caller's context window somebody else's decision.
MAX_RECALL = 50


class MemoryError_(Exception):
    """Base class. Every failure here is fail-closed."""


class UnknownMemory(MemoryError_):
    """No such entry."""


class MemoryStatus(str, Enum):
    """The system's view of an entry. Derived from events, never asserted."""

    ACTIVE = "ACTIVE"
    #: A source it was derived from was invalidated.
    STALE = "STALE"
    #: A later entry replaces it.
    SUPERSEDED = "SUPERSEDED"
    #: Its author withdrew it.
    RETRACTED = "RETRACTED"


#: Statuses a reader must not treat as current.
NOT_CURRENT = frozenset({MemoryStatus.STALE, MemoryStatus.SUPERSEDED,
                         MemoryStatus.RETRACTED})

#: Where a status may move to. Enforced on REPLAY as well as on the write
#: path, because a reducer that just assigns whatever a record says lets one
#: appended line rewrite history.
#:
#: Nothing leads back to ACTIVE. That is the point rather than an omission: a
#: note goes stale because a source it rested on was invalidated, and if that
#: source becomes trustworthy again the honest record is a NEW entry, not a
#: quiet reinstatement of the old one. RETRACTED is terminal for the same
#: reason -- an author withdrew a statement, and un-withdrawing it by fiat
#: would leave the log saying it was never withdrawn.
STATUS_EDGES: dict = {
    MemoryStatus.ACTIVE: frozenset({
        MemoryStatus.STALE, MemoryStatus.SUPERSEDED, MemoryStatus.RETRACTED}),
    MemoryStatus.STALE: frozenset({
        MemoryStatus.SUPERSEDED, MemoryStatus.RETRACTED}),
    MemoryStatus.SUPERSEDED: frozenset({MemoryStatus.RETRACTED}),
    MemoryStatus.RETRACTED: frozenset(),
}

#: Status moves that WITHDRAW a statement, and so belong to whoever made it.
#: Both are the author's call and neither is anybody else's.
#:
#: STALE and INVALIDATED are deliberately absent. Those say a premise the
#: entry rested on stopped holding -- a fact about the world, cascaded over
#: entries with many authors by whoever noticed it. Requiring authorship
#: there would stop the cascade doing the only thing it exists for.
_AUTHORS_OWN: frozenset = frozenset({
    MemoryStatus.RETRACTED, MemoryStatus.SUPERSEDED,
})


@dataclass(frozen=True)
class MemoryEntry:
    """One thing the agent remembers, with where it came from."""

    memory_id: str
    text: str
    author: str
    #: Evidence digests and record ids this was derived from. An entry with an
    #: empty list is allowed and is marked as such: an observation with no
    #: source is a hunch, and calling it one is more useful than pretending.
    derived_from: tuple = ()
    #: The author's own estimate. Commentary; never compared or summed.
    confidence: str = "unstated"
    status: MemoryStatus = MemoryStatus.ACTIVE
    #: Why it is not current, when it is not.
    status_reason: str = ""
    superseded_by: str | None = None
    created_seq: int = -1
    updated_seq: int = -1
    #: Set when this entry summarizes other entries. The summary NEVER
    #: replaces them -- see ``MemoryStore.summarize``.
    summarizes: tuple = ()

    def body(self) -> dict:
        return {"memory_id": self.memory_id, "text": self.text,
                "author": self.author,
                "derived_from": list(self.derived_from),
                "confidence": self.confidence,
                "summarizes": list(self.summarizes)}

    def digest(self) -> str:
        """Content digest of what was remembered, not of its status."""
        return digest(self.body())

    def to_record(self) -> dict:
        rec = self.body()
        rec.update({"status": self.status.value,
                    "status_reason": self.status_reason,
                    "superseded_by": self.superseded_by,
                    "created_seq": self.created_seq,
                    "updated_seq": self.updated_seq})
        return rec

    @property
    def is_current(self) -> bool:
        return self.status not in NOT_CURRENT


def entry_from_record(rec: dict) -> MemoryEntry:
    """Rebuild an entry from a log payload, validating its shape."""
    if not isinstance(rec, dict):
        raise MemoryError_(f"memory record is {type(rec).__name__}")
    known = set(MemoryEntry.__dataclass_fields__)
    unknown = set(rec) - known
    if unknown:
        raise MemoryError_(
            f"memory record carries unknown fields {sorted(unknown)}; "
            "refusing to project an entry this version does not fully "
            "understand")
    _check_record_types(rec)
    try:
        return MemoryEntry(
            memory_id=rec["memory_id"], text=rec["text"],
            author=rec["author"],
            derived_from=tuple(rec.get("derived_from", ())),
            confidence=rec.get("confidence", "unstated"),
            status=MemoryStatus(rec.get("status", "ACTIVE")),
            status_reason=rec.get("status_reason", ""),
            superseded_by=rec.get("superseded_by"),
            created_seq=rec.get("created_seq", -1),
            updated_seq=rec.get("updated_seq", -1),
            summarizes=tuple(rec.get("summarizes", ())))
    except (KeyError, TypeError, ValueError) as exc:
        raise MemoryError_(f"memory record is malformed: {exc}") from exc


#: The type each field of a memory record holds, when it is present.
_STR_FIELDS = ("memory_id", "text", "author", "confidence", "status_reason")
_LIST_FIELDS = ("derived_from", "summarizes")
_SEQ_FIELDS = ("created_seq", "updated_seq")


def _check_record_types(rec: dict) -> None:
    """Refuse a record whose fields do not hold what an entry holds.

    AUD-045. The keys were checked and their values were not. A write whose
    text was a number loaded, and then live_bytes() raised AttributeError on
    it, and so did every later remember() by any author, since each checks
    the store's total first. A record the store cannot use is refused when
    it is read, not when something later trips over it."""
    for name in _STR_FIELDS:
        if name in rec and not isinstance(rec[name], str):
            raise MemoryError_(
                f"memory record's {name} is {type(rec[name]).__name__}, not "
                "str; a record the store cannot use is refused when it is "
                "read")
    if rec.get("memory_id") == "":
        raise MemoryError_("memory record's memory_id is empty")
    for name in _LIST_FIELDS:
        if name in rec and (
                not isinstance(rec[name], (list, tuple))
                or not all(isinstance(x, str) for x in rec[name])):
            raise MemoryError_(
                f"memory record's {name} is not a list of str; a record the "
                "store cannot use is refused when it is read")
    sup = rec.get("superseded_by")
    if sup is not None and not isinstance(sup, str):
        raise MemoryError_(
            f"memory record's superseded_by is {type(sup).__name__}, not a "
            "memory id")
    for name in _SEQ_FIELDS:
        if name in rec and (isinstance(rec[name], bool)
                            or not isinstance(rec[name], int)):
            raise MemoryError_(
                f"memory record's {name} is {type(rec[name]).__name__}, not "
                "int")


class MemoryStore:
    """Durable agent memory, projected from the log. Never authority.

    ``evidence`` is accepted so that ``derived_from`` citations can be
    CHECKED -- an entry may not claim to come from a digest the store does not
    hold. It is a read-only use: nothing here ever writes to the evidence
    store, which is what keeps a memory from becoming citable as evidence.
    """

    def __init__(self, log, *, evidence=None):
        self.log = log
        self.evidence = evidence
        self._entries: dict = {}
        #: Bytes of text the current entries hold: :meth:`live_bytes`.
        self._live = 0
        #: source digest -> memory_ids derived from it.
        self._by_source: dict = {}
        self._invalidated: set = set()
        self._folded_through = -1
        #: The hash of the record at ``_folded_through``: what a catch-up
        #: holds the log to (events.require_extends).
        self._folded_hash: str | None = None
        self._anchor = None

    # ---- projection ----------------------------------------------------
    @projection_load
    def load(self) -> "MemoryStore":
        report, events = self.log.read_verified()
        report.raise_if_bad()
        self._entries = {}
        self._live = 0
        self._by_source = {}
        self._invalidated = set()
        self._folded_through = -1
        self._folded_hash = None
        for ev in events:
            self.apply(ev)
        self._anchor = report.verified_anchor
        return self

    @projection_fold
    def _fold_new(self) -> None:
        """Fold what other writers appended since this store last read:
        O(new) from the anchor, a whole verified read without one."""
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

    def catch_up(self) -> "MemoryStore":
        """Fold what other writers appended since this store last read, and
        return the store. A reader that shows memory as current reads it as
        the log holds it now (AUD-092), as a write decides against it
        (AUD-091)."""
        self._fold_new()
        return self

    def _append_decided(self, decide):
        """Re-read, re-check and write under the writer lock (D-2026-147).

        Two writers of one memory id each found the id free in the store
        they had loaded, both writes were appended, and every later load()
        refused the history ("written twice"). The rules the replay applies
        are decided here against the history the record is appended onto,
        so the loser is refused before anything is written. The record is
        then put to :meth:`apply` before its bytes are written, which refuses
        what no ``decide`` asked about (AUD-229)."""
        def under_lock(head_seq):
            self._fold_new()
            return decide()

        ev = self.log.append_decided(
            under_lock, judge=lambda ev: self.apply(ev, commit=False))
        self.apply(ev)
        return ev

    def apply(self, ev, *, commit: bool = True) -> bool:
        """Fold one event, or refuse it. True when it was this store's.
        Without ``commit`` it is judged and nothing is folded."""
        if commit and ev.seq > self._folded_through:
            self._folded_through, self._folded_hash = ev.seq, ev.hash
        p = ev.payload
        if ev.action == ACT_MEMORY_WRITE:
            if not isinstance(p, dict) or "entry" not in p:
                # A raw KeyError here leaks the payload's shape and makes the
                # WHOLE store unloadable with an exception that names no
                # subject. Found by a killed child process writing a
                # malformed memory.write into a live log: the record was
                # wrong, and the diagnosis said 'entry'.
                raise MemoryError_(
                    f"seq {ev.seq}: a memory.write from {ev.actor!r} carries "
                    "no entry; a record this store cannot read is refused "
                    "rather than projected")
            entry = entry_from_record(p["entry"])
            if (entry.status is not MemoryStatus.ACTIVE
                    or entry.superseded_by is not None):
                # AUD-043. A status is derived from events and never
                # asserted; the write path writes every entry ACTIVE, and
                # a write that named its own status or its own replacement
                # would be a status move no rule was asked about.
                raise MemoryError_(
                    f"seq {ev.seq}: memory {entry.memory_id!r} is written "
                    f"as {entry.status.value}, superseded by "
                    f"{entry.superseded_by!r}; an entry is written ACTIVE "
                    "and its status moves only by a status record")
            if entry.memory_id in self._entries:
                raise MemoryError_(
                    f"seq {ev.seq}: memory {entry.memory_id!r} written twice; "
                    "a second write would silently replace a remembered "
                    "statement without recording that it changed")
            if entry.author != ev.actor:
                # M-1 (D-2026-158). An entry names its own author, and the
                # record that wrote it names an actor; recall() hands back
                # the first. Unchecked, anybody who could append wrote in
                # anybody's name: a statement attributed to someone who
                # never made it, which its real writer could not even
                # retract, since retraction is the named author's. The
                # independent reader already refused it.
                raise MemoryError_(
                    f"seq {ev.seq}: memory {entry.memory_id!r} names "
                    f"{entry.author!r} as its author and was appended by "
                    f"{ev.actor!r}; a memory is written in its author's own "
                    "name or not at all")
            try:
                self._check_write(entry)
            except MemoryError_ as exc:
                raise type(exc)(f"seq {ev.seq}: {exc}") from None
            if not commit:
                return True
            entry = replace(entry, created_seq=ev.seq, updated_seq=ev.seq)
            self._put(entry)
            for src in entry.derived_from:
                self._by_source.setdefault(src, set()).add(entry.memory_id)
            # An entry resting on an already-invalidated source is born
            # stale rather than being briefly treated as current: one
            # derived from it, and one resting on it through the entries it
            # summarizes or derives from (AUD-089), which is what the
            # cascade reaches and what a STALE move's premise asks for.
            # Written after the cascade, the second was born ACTIVE, and
            # nothing later moved it.
            if self._rests_on_invalidated(entry):
                self._put(replace(
                    entry, status=MemoryStatus.STALE,
                    status_reason="rests on an already-invalidated source",
                    updated_seq=ev.seq))
        elif ev.action == ACT_MEMORY_STATUS:
            # Refused, not raised: a raw KeyError or ValueError here names no
            # record and escapes every caller that handles a refusal
            # (D-2026-158, as the "carries no entry" case above).
            mid = p.get("memory_id")
            if not isinstance(mid, str):
                # AUD-045: a list here raised a raw TypeError, unhashable.
                raise MemoryError_(
                    f"seq {ev.seq}: a status change from {ev.actor!r} for "
                    f"unknown memory {mid!r} is refused rather than projected")
            cur = self._entries.get(mid)
            if cur is None:
                raise MemoryError_(
                    f"seq {ev.seq}: a status change from {ev.actor!r} for "
                    f"unknown memory {mid!r} is refused rather than projected")
            # RE-AUTHORIZE ON REPLAY. This used to assign whatever the record
            # said, so one appended line moved a RETRACTED note back to
            # ACTIVE -- a statement its author had withdrawn, presented as
            # current again, in a store that feeds the agent's context.
            try:
                dst = MemoryStatus(p.get("status"))
            except ValueError:
                raise MemoryError_(
                    f"seq {ev.seq}: {mid!r} is moved to unknown status "
                    f"{p.get('status')!r}; no memory has it") from None
            allowed = STATUS_EDGES.get(cur.status, frozenset())
            if dst is not cur.status and dst not in allowed:
                raise MemoryError_(
                    f"seq {ev.seq}: {mid!r} is {cur.status.value} and may not "
                    f"move to {dst.value}. Permitted: "
                    f"{sorted(x.value for x in allowed) or 'nothing'}. "
                    "A status a replay would refuse today does not become "
                    "state by being present in the log.")
            if dst in _AUTHORS_OWN and ev.actor != cur.author:
                # The same rule the write path applies. Withdrawing someone
                # else's statement is a different act, and a replay that let
                # it through would make the write-path check advisory.
                #
                # SUPERSEDED BELONGS HERE AND WAS MISSING. The rule was
                # stated for RETRACTED, argued for in prose, enforced on
                # both paths -- and its sibling, which is strictly worse,
                # had no check anywhere. Retracting someone else's note
                # removes it; superseding it removes it AND points every
                # later reader at an entry the superseder chose. Anyone
                # could write their own version of a finding, supersede the
                # original with it, and recall() would afterwards return
                # theirs and not the author's.
                #
                # INVALIDATED is deliberately NOT in this set. That status
                # is a consequence of a source changing, cascaded over
                # entries with many different authors by whoever noticed;
                # it asserts that a premise is gone, not that the author
                # withdrew anything, and requiring authorship there would
                # make the cascade unable to do the one thing it is for.
                verb = ("retract" if dst is MemoryStatus.RETRACTED
                        else "supersede")
                raise MemoryError_(
                    f"seq {ev.seq}: {mid!r} was written by {cur.author!r}; "
                    f"{ev.actor!r} may not {verb} it.")
            why = self._move_refusal(cur, dst, p)
            if why is not None:
                raise MemoryError_(f"seq {ev.seq}: {why}")
            if not commit:
                return True
            self._put(replace(
                cur, status=dst,
                status_reason=p.get("reason", ""),
                superseded_by=p.get("superseded_by", cur.superseded_by),
                updated_seq=ev.seq))
            if p.get("invalidated_source"):
                self._invalidated.add(p["invalidated_source"])
        elif ev.action == ACT_MEMORY_INVALIDATE:
            # AUD-044. An invalidation is a fact of the log for every
            # reader, whether or not anything rests on the source yet.
            src, reason = p.get("source"), p.get("reason", "")
            if not isinstance(src, str) or not src \
                    or not isinstance(reason, str):
                raise MemoryError_(
                    f"seq {ev.seq}: an invalidation from {ev.actor!r} names "
                    f"source {src!r} with reason {reason!r}; a record this "
                    "store cannot read is refused rather than projected")
            if not commit:
                return True
            self._invalidated.add(src)
        else:
            if actions.owner(ev.action) is None:
                # AUD-046. Another subsystem's action is skipped; one that
                # no module writes is refused, as the authority store
                # refuses it: a newer schema, or no business in the log.
                raise MemoryError_(
                    f"seq {ev.seq}: unknown action {ev.action!r}; no module "
                    "in this package writes it, so this store would be "
                    "missing whatever it recorded")
            return False
        return True

    def _move_refusal(self, cur: MemoryEntry, dst: MemoryStatus,
                      p: dict) -> str | None:
        """Why a status move the edge and authorship rules allow is still
        refused, or None. Replay and the write path ask the same question.
        """
        reason = p.get("reason", "")
        if not isinstance(reason, str):
            return (f"the move of {cur.memory_id!r} gives a reason that is "
                    f"{type(reason).__name__}, not str")
        sup = p.get("superseded_by")
        if sup is not None:
            # AUD-043. Only its author's SUPERSEDED move names what replaces
            # an entry. Taken from any status record, a STALE move from
            # anybody pointed every reader of the author's note at a note of
            # the mover's own: the substitution the authorship rule stops.
            if dst is not MemoryStatus.SUPERSEDED:
                return (f"a move of {cur.memory_id!r} to {dst.value} names "
                        f"{sup!r} as its replacement; only its author's "
                        "SUPERSEDED move does that")
            if not isinstance(sup, str) or sup not in self._entries:
                return (f"{cur.memory_id!r} is superseded by {sup!r}, which "
                        "this store does not hold")
        src = p.get("invalidated_source")
        if src:
            if not isinstance(src, str):
                return (f"the move of {cur.memory_id!r} names an invalidated "
                        f"source that is {type(src).__name__}, not str")
            if dst is not MemoryStatus.STALE:
                return (f"a move of {cur.memory_id!r} to {dst.value} carries "
                        "an invalidated source; only a STALE move does")
        if dst is MemoryStatus.STALE and not self._rests_on_invalidated(
                cur, also=src or None):
            # AUD-043. STALE is open to every actor, so that invalidating a
            # source cascades over entries with many authors. What makes
            # that safe is its premise, and replay never checked it.
            return (f"{cur.memory_id!r} is moved to STALE, and nothing it "
                    "rests on has been invalidated; an entry goes stale "
                    "because a source it derives from was withdrawn, not "
                    "because somebody says so")
        return None

    def _rests_on_invalidated(self, entry: MemoryEntry, *,
                              also: str | None = None) -> bool:
        """True when ``entry`` derives from an invalidated source, directly
        or through the entries it summarizes or derives from: the reach of
        invalidate_source's cascade. ``also`` is a source the record being
        decided invalidates itself."""
        seen: set = set()
        frontier = [entry]
        while frontier:
            e = frontier.pop()
            if e.memory_id in seen:
                continue
            seen.add(e.memory_id)
            for ref in e.derived_from + e.summarizes:
                if ref in self._invalidated or ref == also:
                    return True
                up = self._entries.get(ref)
                if up is not None:
                    frontier.append(up)
        return False

    # ---- reads ---------------------------------------------------------
    def live_bytes(self) -> int:
        """Bytes of text a projection is holding right now.

        Live only: a retracted or superseded entry keeps its bytes in the log
        and must, because the history is the point. What this measures is
        what a reader has to hold and what a recall has to search.
        """
        return self._live

    def _put(self, entry: MemoryEntry) -> None:
        """Hold ``entry``, and keep the total of what is live. Added up anew
        for each record, it would make a replay cost the square of what was
        ever remembered."""
        was = self._entries.get(entry.memory_id)
        if was is not None and was.is_current:
            self._live -= len(was.text.encode("utf-8"))
        if entry.is_current:
            self._live += len(entry.text.encode("utf-8"))
        self._entries[entry.memory_id] = entry

    def _check_write(self, entry: MemoryEntry) -> None:
        """Refuse an entry this store does not take: asked by the write path
        and again by every replay (AUD-262). The bounds were the writer's
        alone, and they are there for the reader. A record past them, written
        by anything else, was held in full by everybody who loaded the log.
        """
        if not entry.text.strip():
            raise MemoryError_(
                "a memory entry must have text; an empty one is a record that "
                "something was remembered without recording what")
        try:
            size = len(entry.text.encode("utf-8"))
        except UnicodeEncodeError:
            # A lone surrogate, as an escaped one in JSON decodes to. No
            # file holds it and no context shows it (AUD-084). A record with
            # one raised this error out of every load, past whoever handles
            # a refusal, and the second reader held the entry (AUD-350).
            raise MemoryError_(
                f"memory entry {entry.memory_id!r} is not text: it holds a "
                "lone surrogate, which UTF-8 does not") from None
        if size > MAX_ENTRY_BYTES:
            raise MemoryError_(
                f"memory entry is over the {MAX_ENTRY_BYTES}-byte bound")
        for other in entry.summarizes:
            if other not in self._entries:
                raise MemoryError_(
                    f"memory {entry.memory_id!r} summarizes {other!r}, which "
                    "does not exist")
        would_be = self._live + size
        if would_be > MAX_TOTAL_BYTES:
            raise MemoryTooLarge(
                f"writing {entry.memory_id!r} would put live memory at "
                f"{would_be} bytes, over the {MAX_TOTAL_BYTES} bound. The "
                "per-entry bound stops one large write and permits a million "
                "small ones, which reaches the same place more slowly: every "
                "reader rebuilds this store in memory. Retract or supersede "
                "what is no longer current -- both free the bound, and "
                "neither loses the history")

    def recall(self, query: str, *, k: int = 5,
               include_non_current: bool = False) -> tuple:
        """Search memory. Returns :class:`MemoryHit`, never entries.

        A HIT rather than an entry on purpose. An entry is the record; a hit
        is a search result, and the difference is that a hit carries the two
        labels that stop it drifting into authority -- ``evidence_status``,
        which never varies, and ``status``, which is the system's view of
        whether the entry is still current at all.

        Non-current entries are excluded by default. A retrieval that quietly
        returned a RETRACTED entry would undo the retraction for everybody
        who searched instead of listing, which is a way of un-withdrawing a
        statement without an event saying so. Asking for them is possible and
        is a deliberate act, and they arrive carrying the status that says
        why they are not current.

        Ranking is term overlap, tie-broken by ``memory_id`` so two readers
        of the same log return the same order. This is a small store and a
        cheap ranker; nothing here pretends to be a search engine.
        """
        if not isinstance(k, int) or isinstance(k, bool) or k < 1:
            raise MemoryError_(f"k must be an int >= 1, got {k!r}")
        if k > MAX_RECALL:
            raise MemoryError_(
                f"k={k} is over the {MAX_RECALL} bound; an unbounded result "
                "set makes the caller's context window somebody else's "
                "decision")
        terms = _terms(query)
        if not terms:
            # A FAST PATH, not the rule. Without it an empty query still
            # comes back empty, because the intersection below is what
            # collects an entry at all -- so a mutation removing this line
            # cannot be killed, and saying so is more honest than pretending
            # it guards something. The rule is `if not matched: continue`.
            return ()
        scored = []
        for e in self._entries.values():
            if not e.is_current and not include_non_current:
                continue
            body = _terms(e.text)
            matched = terms & body
            if not matched:
                continue
            scored.append((len(matched), e.memory_id, e))
        # Descending by match count, ascending by id. The id break is what
        # makes this deterministic, which is what makes two readers of the
        # same log return the same order.
        scored.sort(key=lambda t: (-t[0], t[1]))
        return tuple(MemoryHit(
            memory_id=e.memory_id, text=e.text, author=e.author,
            status=e.status, confidence=e.confidence,
            derived_from=e.derived_from, score=n)
            for n, _mid, e in scored[:k])

    def get(self, memory_id: str) -> MemoryEntry:
        try:
            return self._entries[memory_id]
        except KeyError:
            raise UnknownMemory(f"no memory {memory_id!r}") from None

    def current(self) -> tuple:
        """Entries a reader may treat as current. Sorted, so replay agrees."""
        return tuple(sorted((e for e in self._entries.values()
                             if e.is_current), key=lambda e: e.memory_id))

    def all_entries(self) -> tuple:
        return tuple(sorted(self._entries.values(), key=lambda e: e.memory_id))

    def derived_from(self, source: str) -> tuple:
        return tuple(sorted(self._by_source.get(source, ())))

    # ---- writes --------------------------------------------------------
    def remember(self, *, memory_id: str, text: str, author: str,
                 derived_from: tuple = (), confidence: str = "unstated",
                 summarizes: tuple = ()) -> MemoryEntry:
        """Record something. Refuses citations that do not resolve."""
        if not isinstance(memory_id, str) or not memory_id:
            raise MemoryError_("memory_id must be a non-empty str")
        if not isinstance(text, str):
            raise MemoryError_(
                f"a memory entry's text is a str, not {type(text).__name__}")
        derived_from = tuple(dict.fromkeys(derived_from))
        for src in derived_from:
            if reads_as_digest(src) and self.evidence is not None:
                if not self.evidence.contains(src):
                    raise MemoryError_(
                        f"memory {memory_id!r} claims to derive from "
                        f"{src[:12]}, which does not resolve; an entry citing "
                        "evidence that does not exist would read to a later "
                        "auditor exactly like one that does")
        entry = MemoryEntry(memory_id=memory_id, text=text, author=author,
                            derived_from=derived_from, confidence=confidence,
                            summarizes=tuple(summarizes))

        def decide():
            if memory_id in self._entries:
                raise MemoryError_(f"memory {memory_id!r} already exists")
            self._check_write(entry)
            return {"actor": author, "action": ACT_MEMORY_WRITE,
                    "target": memory_id,
                    "payload": {"entry": entry.to_record()}}

        self._append_decided(decide)
        born = self.get(memory_id)
        if born.status is MemoryStatus.STALE:
            # AUD-089. Born stale, it moves what already rests on it: an
            # entry that named it before it was written, which the cascade
            # over its source, run before it existed, could not reach.
            self._cascade(
                [e.memory_id for e in self._entries.values()
                 if memory_id in e.summarizes or memory_id in e.derived_from],
                actor=author,
                reason=f"rests on {memory_id!r}, which was born stale on an "
                       "invalidated source")
        return self.get(memory_id)

    def summarize(self, *, memory_id: str, text: str, author: str,
                  summarizes: tuple, confidence: str = "unstated"
                  ) -> MemoryEntry:
        """Write a summary. The sources REMAIN, and remain current.

        A summary that replaced its sources would be the mechanism by which a
        long-running agent loses the ability to check itself: the detail is
        gone, the summary reads as established, and nothing records that a
        compression happened. So this adds a record and removes none.
        """
        if not summarizes:
            raise MemoryError_(
                "a summary must name what it summarizes; otherwise it is an "
                "assertion with a reassuring name")
        return self.remember(memory_id=memory_id, text=text, author=author,
                             confidence=confidence, summarizes=summarizes)

    def _set_status(self, memory_id: str, status: MemoryStatus, *,
                    actor: str, reason: str, superseded_by: str | None = None,
                    invalidated_source: str | None = None,
                    only_if_current: bool = False) -> MemoryEntry:
        """Move ``memory_id`` to ``status``, decided under the writer lock
        by the replay's own rules: the edge, and authorship of a
        withdrawal. ``only_if_current`` is the cascade's: an entry that
        stopped being current meanwhile raises :class:`_NoLongerCurrent`
        and is left alone."""
        payload = {"memory_id": memory_id, "status": status.value,
                   "reason": reason}
        if superseded_by is not None:
            payload["superseded_by"] = superseded_by
        if invalidated_source is not None:
            payload["invalidated_source"] = invalidated_source

        def decide():
            cur = self.get(memory_id)
            if only_if_current and cur.status in NOT_CURRENT:
                raise _NoLongerCurrent()
            allowed = STATUS_EDGES.get(cur.status, frozenset())
            if status is not cur.status and status not in allowed:
                raise MemoryError_(
                    f"{memory_id!r} is {cur.status.value} and may not move "
                    f"to {status.value}")
            if status in _AUTHORS_OWN and actor != cur.author:
                raise MemoryError_(
                    f"memory {memory_id!r} was written by {cur.author!r}; "
                    f"{actor!r} may not withdraw it")
            if superseded_by is not None:
                self.get(superseded_by)
            why = self._move_refusal(cur, status, payload)
            if why is not None:
                raise MemoryError_(why)
            return {"actor": actor, "action": ACT_MEMORY_STATUS,
                    "target": memory_id, "payload": payload}

        self._append_decided(decide)
        return self.get(memory_id)

    def retract(self, memory_id: str, *, actor: str,
                reason: str) -> MemoryEntry:
        """Withdraw an entry. The text stays in the log; the status changes."""
        # AUD-091. Read the log before deciding, as every write of the
        # authority store does: this projection's copy of it is only current
        # until another process writes, and an entry another process wrote
        # was refused here as unknown.
        self._fold_new()
        entry = self.get(memory_id)
        if entry.author != actor:
            raise MemoryError_(
                f"memory {memory_id!r} was written by {entry.author!r}; "
                f"{actor!r} may not retract it. Withdrawing someone else's "
                "statement is a different act from withdrawing your own, and "
                "the log should say which happened.")
        return self._set_status(memory_id, MemoryStatus.RETRACTED,
                                actor=actor, reason=reason)

    def supersede(self, *, old_id: str, new_id: str, actor: str,
                  reason: str) -> MemoryEntry:
        """Replace an entry with a later one. The author's call, like retract.

        Superseding is the stronger of the two withdrawals: it removes the
        entry from ``current()`` and names its replacement, so every later
        reader is pointed at whatever the superseder chose.
        """
        self._fold_new()                 # AUD-091, as retract() says
        self.get(new_id)
        entry = self.get(old_id)
        if entry.author != actor:
            raise MemoryError_(
                f"memory {old_id!r} was written by {entry.author!r}; "
                f"{actor!r} may not supersede it. Replacing someone else's "
                "statement with your own is not a correction, and the log "
                "should say which happened.")
        return self._set_status(old_id, MemoryStatus.SUPERSEDED, actor=actor,
                                reason=reason, superseded_by=new_id)

    def invalidate_source(self, source: str, *, actor: str,
                          reason: str) -> tuple:
        """A source changed. Everything derived from it stops being current.

        Transitive: a summary of a stale entry is stale, because compressing
        something that stopped being true does not make it true again.
        """
        if not isinstance(source, str) or not source \
                or not isinstance(reason, str):
            raise MemoryError_(
                "an invalidation names a source and a reason, each a str")

        # AUD-044. The invalidation is a record of its own, written before
        # the cascade, whether or not anything rests on the source yet. It
        # used to travel on the cascade's first STALE record only, and a
        # cascade over nothing wrote none: the source reached this
        # process's set and no other reader's, so after a reload an entry
        # citing it was born ACTIVE. Recorded once: invalidating a source
        # the log already holds invalidated adds nothing to it, so that
        # settling an invalidation again changes nothing.
        def decide():
            if source in self._invalidated:
                raise _AlreadyInvalidated()
            return {"actor": actor, "action": ACT_MEMORY_INVALIDATE,
                    "target": source,
                    "payload": {"source": source, "reason": reason}}

        try:
            self._append_decided(decide)
        except _AlreadyInvalidated:
            pass
        frontier = list(self.derived_from(source))
        return self._cascade(
            frontier, actor=actor,
            reason=f"derived from {source[:12]}, which was invalidated: "
                   f"{reason}")

    def _cascade(self, frontier: list, *, actor: str, reason: str) -> tuple:
        """Move to STALE each current entry of ``frontier``, and what rests
        on each, through the entries that summarize or derive from it: the
        cascade of an invalidation, and of a stale birth (AUD-089)."""
        moved: list = []
        seen: set = set()
        while frontier:
            mid = frontier.pop()
            if mid in seen:
                continue
            seen.add(mid)
            entry = self._entries.get(mid)
            if entry is None:
                continue
            # AUD-089. An entry no longer current is not moved, and what
            # rests on the source through it is followed all the same. The
            # cascade stopped here, and a summary of a retracted note on the
            # source stayed current.
            if entry.status not in NOT_CURRENT:
                try:
                    moved.append(self._set_status(
                        mid, MemoryStatus.STALE, actor=actor, reason=reason,
                        only_if_current=True))
                except _NoLongerCurrent:
                    pass
            frontier.extend(
                e.memory_id for e in self._entries.values()
                if mid in e.summarizes or mid in e.derived_from)
        return tuple(moved)


class _NoLongerCurrent(Exception):
    """A cascade found an entry no longer current under the lock."""


class _AlreadyInvalidated(Exception):
    """The log already holds the source invalidated; nothing to record."""


# ---- the boundary, as a callable refusal --------------------------------
class MemoryTooLarge(MemoryError_):
    """The live store would exceed its total bound."""


class MemoryIsNotEvidence(MemoryError_):
    """Something tried to use a remembered statement as evidence."""


@dataclass(frozen=True)
class MemoryHit:
    """One search result. NOT an entry, and deliberately a different type.

    Two labels travel with every hit and neither is optional:

    * ``evidence_status`` never varies. It is a class attribute rather than a
      field so that no construction path can set it to anything else -- a
      "status" a caller can choose is a label, not a property.
    * ``status`` is the system's view of the entry, so a caller that asked
      for non-current results cannot receive one without also receiving the
      reason it is not current.

    A hit has no ``digest``. Entries have one and it deliberately does not
    resolve in the evidence store; a hit does not offer the field at all, so
    passing one where evidence is expected fails at the attribute rather than
    three layers later.
    """

    #: Fixed for every hit, forever. Not a field: not settable.
    evidence_status = "REMEMBERED_TEXT_NOT_EVIDENCE"

    memory_id: str
    text: str
    author: str
    status: MemoryStatus
    confidence: str
    derived_from: tuple
    #: How many distinct query terms this entry matched.
    score: int

    @property
    def is_current(self) -> bool:
        return self.status is MemoryStatus.ACTIVE


def _terms(text: str) -> set:
    """Lowercased word tokens. Deliberately trivial and deterministic."""
    return {w for w in re.findall(r"[a-z0-9_]+", str(text).lower())
            if len(w) > 1}


def refuse_as_evidence(entry: MemoryEntry) -> None:
    """Always raises. Kept as a function so the refusal has a call site.

    The structural guarantees are the real defence -- a memory digest does not
    resolve in the evidence store, and no module in the authority path can
    import this one. This exists for the case where a caller has BOTH in hand
    and is about to pass the wrong one, so the refusal names what went wrong
    instead of surfacing as "evidence does not resolve" three layers away.
    """
    raise MemoryIsNotEvidence(
        f"memory {entry.memory_id!r} is a remembered statement, not evidence. "
        "It may inform a proposal and may not support a transition: nothing "
        "checked it, and its digest does not resolve in the evidence store "
        "precisely so that this cannot be done by accident.")
