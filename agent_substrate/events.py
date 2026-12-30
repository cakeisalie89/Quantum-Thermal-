"""Append-only, hash-chained event log: the authority history of record.

Everything else in this package is derived state. If the snapshot disagrees
with the log, the log wins -- so the log has to be the thing an attacker or a
crash cannot quietly edit.

WHAT THE CHAIN DETECTS, AND HOW

Each record carries ``prev_hash`` (the previous record's ``hash``) and its own
``hash`` over every other field. That single link makes four distinct attacks
visible rather than requiring four separate checks:

tampering
    Editing any field changes that record's recomputed hash.
deletion / reordering
    Breaks the ``prev_hash`` link at the seam, and breaks ``seq`` contiguity.
truncation
    Undetectable from the file alone -- a prefix of a valid chain is a valid
    chain. This is why :meth:`EventLog.verify` accepts an ``expected_head``
    and why :class:`ChainState` is persisted separately: a truncated log fails
    against a head recorded elsewhere. Stated plainly because a chain that
    silently tolerates truncation offers much less than it appears to.
forking
    Two records claiming the same ``seq``, or two chains sharing a prefix and
    diverging, are detected by head comparison rather than by scanning.

TIME

Wall-clock time is recorded but is never authority: a clock can move
backwards, and an attacker may control it. Ordering comes from ``seq``, which
is monotonic and gap-free by construction. ``wall_time`` is diagnostic only,
and :meth:`verify` deliberately does NOT reject non-monotonic wall times --
doing so would make a correct log unreadable after a legitimate NTP
correction. It reports them instead.

Where a rule does depend on time -- a policy's ``not_after`` -- it is judged
at :func:`judged_at`: the latest wall time the history has reached, never a
record's own alone. A record's wall time is what its writer's clock said,
and a clock set back would otherwise revive what had already expired on
this history (D-2026-168). A clock set forward expires things early, which
fails closed.

CRASH SAFETY

Append is: serialize, write, flush, ``fsync``, then update the head pointer.
A crash mid-append can leave a partial trailing line; :meth:`verify` treats a
malformed tail as a truncation boundary and reports the last intact record,
so recovery is possible without discarding history. A record ends in its
newline: a final line without one is that same torn tail even when every
other byte of the record reached the disk and it parses, and no append is
written after unterminated bytes (:func:`_parse_line`).

COST, AND WHY IT IS NOT A SIDE ISSUE

:meth:`append` used to verify the ENTIRE chain before every write, which is
O(n) per append and O(n^2) over a history. Measured: 2.1 ms per append at 100
records, 10.4 ms at 800, with each doubling of n roughly quadrupling total
time. At a hundred thousand records an append would cost over a second, and
building such a log would take most of a day.

That is a security property, not a performance footnote. A check whose cost
grows without bound is a check that gets switched off, and the same defect had
already been found once in this package's checkpointing.

So an :class:`EventLog` verifies the whole chain on its FIRST append and
verifies only the tail after an :class:`Anchor` thereafter. The guarantee that
buys, stated exactly:

  * no writer extends a chain that was already broken when it started;
  * no writer extends damage that appeared at or after its anchor, including
    damage from another process interleaved between two of its own appends;
  * damage done to the PREFIX during this writer's lifetime is not caught by
    its appends -- it is caught by :meth:`verify`, which every reader performs
    before projecting, and by the next writer's first append.

``full_verify_every`` restores periodic whole-chain checking for a deployment
that wants the middle case closed at a quadratic price, and defaults to off
because that price is the one that ends up disabling the check entirely.

CONCURRENT WRITERS

An append is read-then-write: it verifies the chain to learn the head, then
writes a record linked to it. Two writers doing that at once both read the
same head and both write a record claiming the same ``seq``, which does not
merely lose one of them -- it CORRUPTS the log. Every later append then fails
against a broken chain, so a moment of concurrency ends the log's life.

That is not hypothetical; it was measured. Four processes appending to one log
produced four records at seq 0, and 56 of the 60 appends afterwards were
refused against the chain they had broken.

:meth:`append` and :meth:`append_verified` therefore hold an exclusive
``flock`` on a sidecar lock file across the whole verify-and-write section.
What that does and does not give you:

  * it serializes every writer that goes through this class, on one host and
    on a local filesystem;
  * ``flock`` is ADVISORY -- a process that opens the file and writes to it
    directly is not stopped, and nothing here can stop it;
  * ``flock`` semantics over NFS and some network filesystems are unreliable,
    so a log shared that way is not protected by this;
  * on a platform without ``fcntl`` the append REFUSES rather than proceeding
    unlocked, because an unlocked append is the failure above.
"""
from __future__ import annotations

import contextlib
import errno
import functools
import json
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

try:                                    # POSIX advisory locking
    import fcntl
except ImportError:                     # pragma: no cover - non-POSIX
    fcntl = None  # type: ignore[assignment]  # no module: locking is off

from .canonical import (
    CANONICAL_FORM_VERSION,
    ZERO_DIGEST,
    CanonicalizationError,
    canonical_bytes,
    digest,
    is_digest,
)

#: Fields every event carries. Hashing covers all of them except ``hash``.
_HASHED_FIELDS = (
    "seq", "event_id", "wall_time", "actor", "action", "target",
    "payload", "prev_hash", "canonical_form_version",
)

#: A single line longer than this is refused. The anchored readers read at
#: most this much of a line before refusing it, so one hostile line cannot
#: make an O(new) read buffer an unbounded one. The whole-chain read holds
#: the whole file, so its memory is bounded by the log's size, not by this.
MAX_EVENT_BYTES = 4 * 1024 * 1024

#: How deep a record nests: the record is the first level, its payload the
#: second, and each list or object inside a level more. A record nesting
#: deeper is refused by the writer and by every reader (AUD-050).
#:
#: The bound has to be the log's own. Left unstated, it was the
#: interpreter's: the JSON parser recurses once for each level and raises
#: ``RecursionError`` past its limit, which is 9,997 levels on CPython 3.12,
#: 9,998 on 3.13 and under a thousand on 3.11, and the encoder stops one
#: level sooner. One line of twenty kilobytes of brackets raised that out
#: of every read of a log and out of every append to it; a line at the limit
#: verified under one interpreter and not under another; and a payload two
#: thousand levels deep was appended and read back, for whatever recursive
#: code met it next.
#:
#: Sixty-four levels is far below any interpreter's limit, and
#: ``tests/test_json_nesting.py`` holds it well above the eight a proposal
#: is held to.
MAX_NESTING = 64

#: THE SECURITY PROFILE A HISTORY IS WRITTEN UNDER, declared by its FIRST
#: event and by no other. A history with no declaration is
#: ``UNAUTHENTICATED_LEGACY`` -- every log written before the declaration
#: existed, read exactly as before. ``AUTHENTICATED_REQUIRED`` means every
#: event must be authenticated, and it is enforced HERE, in the verified-read
#: primitives every reader in this package reads through, so a reader cannot
#: skip authentication by leaving out one optional argument: handed a
#: REQUIRED history without an authenticator, it is handed no events, and
#: with one that asks only some actors, none either.
#:
#: What the declaration does not do on its own: stop a writer holding the
#: file from rewriting the whole history WITHOUT it. That is a downgrade,
#: and it is refused by a deployment that pins the profile it requires
#: (``EventLog(..., required_profile=...)``) -- the same division as the
#: chain and its external head witness.
#:
#: ``GOVERNED`` is ``AUTHENTICATED_REQUIRED`` and more (AUD-020). Its
#: declaration names the requirement it states and the digests of the key
#: registry and the ROLE registry the history is read under. A role
#: registry was otherwise the reader's choice: a reader built without one
#: read a promotion by a principal holding no grant as a promotion. A log
#: opened on a GOVERNED history without both registries, or with others,
#: reads nothing, and every reader that enforces roles enforces the one its
#: log was opened with (:func:`agent_substrate.roles.enforced`).
#: ``UNAUTHENTICATED_LEGACY`` and ``AUTHENTICATED_REQUIRED`` keep their
#: behaviour: they are the explicitly legacy profiles, and a deployment that
#: pins GOVERNED refuses a history declaring either as a downgrade.
ACT_SECURITY_PROFILE = "history.security_profile"
PROFILE_UNAUTHENTICATED_LEGACY = "UNAUTHENTICATED_LEGACY"
PROFILE_AUTHENTICATED_REQUIRED = "AUTHENTICATED_REQUIRED"
PROFILE_GOVERNED = "GOVERNED"
PROFILES = frozenset({PROFILE_UNAUTHENTICATED_LEGACY,
                      PROFILE_AUTHENTICATED_REQUIRED, PROFILE_GOVERNED})
#: The profiles under which every event authenticates.
AUTHENTICATED_PROFILES = frozenset({PROFILE_AUTHENTICATED_REQUIRED,
                                    PROFILE_GOVERNED})
#: How much each profile requires. A deployment that pins one refuses a
#: history declaring less.
_STRENGTH = {PROFILE_UNAUTHENTICATED_LEGACY: 0,
             PROFILE_AUTHENTICATED_REQUIRED: 1, PROFILE_GOVERNED: 2}
#: What a GOVERNED declaration states, and the fields it states it in.
GOVERNED_REQUIREMENT = "harness/history-security/v1"
_GOVERNED_FIELDS = frozenset({"profile", "requirement", "key_registry",
                              "role_registry"})


def _declaration_problem(payload) -> str | None:
    """Why a security-profile declaration is not one, or None."""
    profile = payload.get("profile") if isinstance(payload, dict) else None
    # A string before it is looked up: a profile that was a list raised
    # here, in the check every read and every append of the log makes, and
    # in the archive's, which asks this rule (AUD-048).
    if not isinstance(profile, str) or profile not in PROFILES:
        return f"unknown security profile {profile!r}"
    if profile == PROFILE_GOVERNED and (
            set(payload) != _GOVERNED_FIELDS
            or payload["requirement"] != GOVERNED_REQUIREMENT
            or not is_digest(payload["key_registry"])
            or not is_digest(payload["role_registry"])):
        return (f"a {PROFILE_GOVERNED} declaration states its requirement "
                f"({GOVERNED_REQUIREMENT}) and the sha256 digests of its "
                "key_registry and role_registry, and nothing else")
    return None


def last_position(path: Path) -> int | None:
    """The position that the last whole line of a log's file names, as the
    file is now, or None where that line names none.

    UNVERIFIED, and a position alone: it is what a caller asks another reader
    about, which then has to have read that far (AUD-279). What is wrong with
    a log whose last line is no record is that reader's to say."""
    try:
        whole = path.read_bytes().rpartition(b"\n")[0].rstrip()
        seq = json.loads(whole.rpartition(b"\n")[2])["seq"]
    except (OSError, ValueError, RecursionError, KeyError, TypeError):
        return None
    return seq if isinstance(seq, int) and not isinstance(seq, bool) else None


def judged_at(latest: float | None, wall_time: float) -> float:
    """The time an expiry is judged at, for a record carrying ``wall_time``
    on a history whose latest wall time so far is ``latest`` (None before
    the first record).

    A writer passes its clock reading and the latest time of the history it
    is about to append onto; a replay passes the record's wall time and the
    latest time of what it folded. Both get the same answer, because the
    record carries the clock reading the writer used: max() is unchanged by
    folding the record itself in first."""
    return wall_time if latest is None else max(latest, wall_time)


class UnverifiedReadRefused(RuntimeError):
    """An authority-layer module asked the log for records nothing verified.

    Deliberately NOT an :class:`EventLogError`. Several projections catch
    ``EventLogError`` to fall back to a full verified read; a programming
    error caught there would be converted into a quiet fallback, and this is
    the one refusal that must never be quiet.
    """


def _refuse_unverified_caller(depth: int) -> None:
    """Refuse the raw parse to any ``agent_substrate`` module but this one.

    D-2026-76. The static guard (``tools/verified_read_guard.py``) finds a
    raw read by what the receiver is CALLED; an alias defeats it. This asks
    the frame that actually made the call which module it is in, so inside
    the authority layer the raw parse is reachable only through
    :meth:`EventLog.read_verified` / :meth:`EventLog.read_verified_from`,
    whatever the caller named the object. Tests, tools and diagnostics are
    outside ``agent_substrate`` and are unaffected: an unverified parse is a
    legitimate thing to LOOK at, and never a legitimate thing to fold.
    """
    caller = sys._getframe(depth).f_globals.get("__name__")
    # Code run by exec() may carry no module name at all -- Snakemake runs a
    # rule body with __name__ = None (D-2026-79). That is not the authority
    # layer, and a guard that crashes on it is not a guard.
    if not isinstance(caller, str):
        caller = ""
    if caller.startswith("agent_substrate.") and caller != __name__:
        raise UnverifiedReadRefused(
            f"{caller} read the event log without verifying it. Fold from "
            "log.read_verified() or log.read_verified_from(anchor): the "
            "records a projection folds must be the records whose chain "
            "was checked, from the same read")


class EventLogError(Exception):
    """Base class for log integrity failures. Always fail closed."""


class ChainBroken(EventLogError):
    """The hash chain does not link. Tampering, deletion or reordering."""


class SequenceBroken(EventLogError):
    """``seq`` is not contiguous and ascending from zero."""


class MalformedEvent(EventLogError):
    """A record is unparseable or structurally invalid."""


class TruncatedTail(MalformedEvent):
    """The FINAL line is a partial append: the expected crash signature.

    Distinct from :class:`MalformedEvent` because the two need different
    answers. A half-written last record is what a SIGKILL between two
    appends leaves behind and the complete records before it are intact; an
    unparseable record with more records AFTER it is damage. Treating both
    as "unparseable" cost every record in the log -- see D-2026-50.

    Carries the records that were complete, because throwing them away is
    precisely how a recoverable log became indistinguishable from a corrupt
    one.
    """

    def __init__(self, message: str, events: list, lineno: int):
        super().__init__(message)
        self.events = events
        self.lineno = lineno


class UnreadableForm(MalformedEvent):
    """The record is in a canonical form this build does not read.

    A subclass of :class:`MalformedEvent` so every existing caller still
    fails closed, and a distinct type so a caller that wants to tell "your
    reader is old" from "this log was altered" can.

    WHY THERE IS NO MIGRATION PATH FOR A NEWER FORM

    Migrating a record means deciding what its fields mean. For a form this
    build has never seen, that decision is a guess -- and the fields in
    question are authority-relevant by construction, because everything in
    the hashed body is. A reader that guessed would produce a confident
    projection from a record it did not understand, which is the failure
    mode this whole package exists to prevent.

    So a newer form is refused, and the refusal SAYS it is a newer form. An
    older form would be migrated by a registered upgrade; none exists,
    because there has only ever been one form.
    """


class HeadMismatch(EventLogError):
    """The log's head disagrees with an independently recorded head.

    This is the truncation and rollback detector. It is a separate class
    because the operational response differs: the log is not corrupt, it is
    *incomplete or stale*, and the missing tail may be recoverable.
    """


@dataclass(frozen=True)
class Event:
    """One immutable authority-relevant fact."""
    seq: int
    event_id: str
    wall_time: float
    actor: str
    action: str
    target: str
    payload: dict
    prev_hash: str
    hash: str
    canonical_form_version: int = CANONICAL_FORM_VERSION

    def body(self) -> dict:
        """The hashed portion: everything except ``hash`` itself."""
        return {f: getattr(self, f) for f in _HASHED_FIELDS}

    def recompute_hash(self) -> str:
        return digest(self.body())

    def to_record(self) -> dict:
        rec = self.body()
        rec["hash"] = self.hash
        return rec


@dataclass(frozen=True)
class ChainState:
    """An independently persisted witness to the log's head.

    Held apart from the log precisely so that truncating the log is
    detectable. A log alone cannot prove it is complete.

    WHAT IT BOUNDS, EXACTLY. The witness is written AFTER the append it
    describes, so it is a lower bound on the history rather than a mirror
    of it: truncation back to or below the witness's position is detected,
    and events appended after the last witness update are not covered. A
    process killed between the two leaves the witness one event behind,
    which verify() reports as a note rather than a problem -- the safe
    direction, since the alternative ordering would let the witness claim
    history the log never received.
    """
    seq: int
    head_hash: str

    def to_record(self) -> dict:
        return {"seq": self.seq, "head_hash": self.head_hash}


@dataclass(frozen=True)
class VerifyReport:
    """Outcome of a chain verification. Structured, never a bare bool.

    ``prefix_verified`` is the field that keeps an incremental verification
    honest. :meth:`EventLog.verify_from` re-checks only the records after a
    caller-supplied anchor and leaves this False, with
    ``unverified_through`` naming the last seq it did not look at. A report
    that says ``ok`` while carrying ``prefix_verified=False`` is saying
    something strictly weaker than one that does not, and callers that treat
    the two alike are the reason this is a field rather than a docstring.
    """
    ok: bool
    count: int
    head_seq: int
    head_hash: str
    problems: list = field(default_factory=list)
    #: Non-fatal observations: wall-clock regressions, unusual gaps in time.
    notes: list = field(default_factory=list)
    #: False when records before an anchor were trusted rather than re-checked.
    prefix_verified: bool = True
    #: Last seq that was trusted without being re-checked; -1 when none were.
    unverified_through: int = -1
    #: True when the final line was a partial append -- the ordinary crash
    #: signature. ``ok`` is still False: a torn line must keep refusing, or
    #: the next append buries it under a record that makes the file parse
    #: again. What this adds is that ``count`` and the returned events are
    #: now the complete records BEFORE the tear, so a crashed log can be
    #: recovered instead of being indistinguishable from a corrupt one.
    truncated_tail: bool = False
    #: An anchor at the last record this pass verified, taken from the bytes
    #: it verified; None when it verified none. A projection resumes from
    #: this rather than from a second read: :meth:`EventLog.anchor_at`
    #: reads the log again, and nothing tied what it found to what was
    #: verified.
    verified_anchor: "Anchor | None" = None

    def torn_tail_only(self) -> bool:
        """True when the ONLY complaint is a partial final append.

        The torn-tail message is appended before the chain walk and before
        the witness check, so if it is the single entry in ``problems``
        nothing else objected: the records through ``head_seq`` are a
        verified chain and the damage is strictly after them.

        A caller may use this to act on the verified PREFIX. It is not a
        softer ``ok`` and does not become one: a real break, or a witness
        recording a seq the log no longer reaches, adds a second problem and
        this goes False.
        """
        return self.truncated_tail and len(self.problems) == 1

    def raise_if_bad(self) -> "VerifyReport":
        if not self.ok:
            raise ChainBroken("; ".join(self.problems) or "chain invalid")
        return self


def _nests_deeper(value, bound: int) -> bool:
    """Whether ``value`` nests more than ``bound`` lists and objects deep,
    itself counted. Walked with a stack of its own and no recursion, so the
    answer is the same however deep the caller already is. A tuple is a
    list here, as it is to the encoder."""
    stack = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        inside: Iterable
        if isinstance(item, dict):
            inside = item.values()
        elif isinstance(item, (list, tuple)):
            inside = item
        else:
            continue
        if depth > bound:
            return True
        stack.extend((x, depth + 1) for x in inside)
    return False


def _too_deep(line: bytes, rec) -> bool:
    """Whether the record ``line`` encodes nests past :data:`MAX_NESTING`.

    Each level opens with a bracket, so a line with no more brackets than
    the bound allows levels cannot nest past it, whatever its strings hold.
    That is two counts, and it answers for nearly every record; only a line
    with more brackets is walked."""
    return (line.count(b"{") + line.count(b"[") > MAX_NESTING
            and _nests_deeper(rec, MAX_NESTING))


def _validate_field_types(rec: dict, where: str) -> None:
    checks = (
        ("seq", int), ("event_id", str), ("wall_time", (int, float)),
        ("actor", str), ("action", str), ("target", str),
        ("payload", dict), ("prev_hash", str), ("hash", str),
        ("canonical_form_version", int),
    )
    for name, typ in checks:
        if name not in rec:
            raise MalformedEvent(f"{where}: missing field {name!r}")
        if isinstance(typ, tuple):
            ok = isinstance(rec[name], typ) and not isinstance(rec[name], bool)
        else:
            ok = isinstance(rec[name], typ) and not (
                typ is int and isinstance(rec[name], bool))
        if not ok:
            raise MalformedEvent(
                f"{where}: field {name!r} is "
                f"{type(rec[name]).__name__}, expected {typ}")
    for name in ("prev_hash", "hash"):
        if not is_digest(rec[name]):
            raise MalformedEvent(
                f"{where}: {name!r} is not a lowercase sha256 digest")
    if rec["seq"] < 0:
        raise MalformedEvent(f"{where}: seq is negative")

    # THE VERSION IS TRIAGED BEFORE THE FIELDS, and the order is the point.
    #
    # A record written by a NEWER build carries fields this one has never
    # heard of. Checked in the other order, it died as "unhashed extra
    # fields ['provenance_class']" -- which tells an operator the log was
    # TAMPERED WITH, when what actually happened is that their reader is
    # old. Those two send a person to completely different places, and the
    # message is the only thing that decides which.
    #
    # It is still a refusal. See UnreadableForm on why a form you cannot
    # verify is a form you cannot migrate.
    form = rec["canonical_form_version"]
    if form != CANONICAL_FORM_VERSION:
        raise UnreadableForm(
            f"{where}: this record is canonical form v{form} and this build "
            f"reads v{CANONICAL_FORM_VERSION}. "
            + ("A NEWER form: upgrade the reader. This is not corruption and "
               "not tampering -- the record may be perfectly valid under "
               "rules this build does not have."
               if form > CANONICAL_FORM_VERSION else
               "An OLDER form, and no upgrade to v"
               f"{CANONICAL_FORM_VERSION} is registered for it."))

    unknown = set(rec) - set(_HASHED_FIELDS) - {"hash"}
    if unknown:
        # An unknown field would not be hashed, so it could carry unverified
        # content beside a valid digest.
        raise MalformedEvent(
            f"{where}: unhashed extra fields {sorted(unknown)}")


class _Unterminated(MalformedEvent):
    """The line has no newline: the file ends inside it."""


class _Unparseable(MalformedEvent):
    """The line is not UTF-8 JSON."""


def _parse_line(raw: bytes, where: str) -> dict | None:
    """The record one log line holds, None for a blank line, or raise.

    THE ONE STATEMENT OF WHAT A LINE IS, for every reader in this module. A
    record is its canonical bytes (:func:`canonical_bytes`) and one ``\\n``,
    and nothing else is:

    * framing is ``\\n`` and only ``\\n``. The whole-chain reader split with
      ``splitlines()``, which also breaks at ``\\r``; the anchored readers
      iterate the file, which does not. They disagreed about where records
      begin: a CR in place of a newline verified in full and made
      :meth:`EventLog.anchor_at` raise a bare JSON error, and a CR in a
      record's whitespace verified from an anchor and failed in full.
    * the newline is part of the record. A final record whose newline never
      reached the disk parsed and verified, and the next append was written
      onto the same line: two acknowledged records became one unparseable
      final line.
    * the bytes are the canonical encoding of what they parse to. The hash
      covers the PARSED body, so every other encoding of a record verified
      too -- other whitespace, key order or escapes, or a key given twice,
      whose last value the hash covers and whose first is what a first-wins
      parser shows. The bytes on disk then said things no check had read.

    Blank lines are still skipped, as they always were: they carry nothing.
    A blank line without its newline is not blank, it is an unterminated
    tail, and is refused as one.
    """
    if len(raw) > MAX_EVENT_BYTES:
        raise MalformedEvent(
            f"{where}: {len(raw)} bytes exceeds the {MAX_EVENT_BYTES}-byte "
            "bound")
    if not raw.endswith(b"\n"):
        raise _Unterminated(f"{where}: the line has no newline")
    if not raw.strip():
        return None
    try:
        rec = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise _Unparseable(
            f"{where}: unparseable ({type(exc).__name__})") from exc
    except RecursionError:
        # Past the parser's own limit, which is far past the bound. NOT
        # _Unparseable: the line is whole, and a reader that took it for a
        # torn final append would let the next append cut it off.
        raise MalformedEvent(
            f"{where}: nests deeper than {MAX_NESTING} levels") from None
    if not isinstance(rec, dict):
        raise MalformedEvent(
            f"{where}: record is {type(rec).__name__}, not an object")
    _validate_field_types(rec, where)
    if _too_deep(raw, rec):
        raise MalformedEvent(
            f"{where}: nests deeper than {MAX_NESTING} levels")
    try:
        canonical = canonical_bytes(rec)
    except CanonicalizationError as exc:
        raise MalformedEvent(f"{where}: not canonically encodable: {exc}") \
            from exc
    if canonical + b"\n" != raw:
        raise MalformedEvent(
            f"{where}: the line is not the canonical encoding of the record "
            "it parses to; the hash covers the parsed record, so these "
            "bytes may say what no check read")
    return rec


def _cause(exc: MalformedEvent) -> str:
    """What a torn or unparseable line's message names as its cause."""
    if isinstance(exc, _Unterminated):
        return "no newline"
    return type(exc.__cause__ or exc).__name__


@dataclass(frozen=True)
class Anchor:
    """A caller's assertion that the log is verified through ``seq``.

    Carries byte offsets so verification of the tail does not have to read the
    prefix to reach it. The offsets are a shortcut, never a trust input: the
    record found at ``record_offset`` must parse and must hash to
    ``head_hash``, or the anchor is refused. A rewritten log moves those
    bytes, the seek lands mid-record, and the check fails closed.
    """
    seq: int
    head_hash: str
    #: Byte offset where the record at ``seq`` begins.
    record_offset: int
    #: Byte offset just past that record, where the tail starts.
    next_offset: int

    def to_record(self) -> dict:
        return {"seq": self.seq, "head_hash": self.head_hash,
                "record_offset": self.record_offset,
                "next_offset": self.next_offset}

    @property
    def chain_state(self) -> ChainState:
        return ChainState(self.seq, self.head_hash)


#: The writer locks held in this process: each lock file's identity, and the
#: thread holding it (AUD-116). A read that finds a partial final line waits
#: for the writer lock before it calls that line a crash's residue -- except
#: in the thread that holds the lock, which would wait for itself.
_WRITER_LOCKS: dict = {}


def sync_dir(path) -> None:
    """Have the kernel write out what the directory ``path`` lists. A file's
    ``fsync`` is of its bytes and not of its name: one just made can be gone
    after the power was. A directory that cannot be opened or written out so
    is left as it is; the bytes themselves are the caller's to sync."""
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY)
    except OSError:                                        # pragma: no cover
        return
    try:
        os.fsync(fd)
    except OSError:                                        # pragma: no cover
        pass
    finally:
        os.close(fd)


def make_dirs(path) -> None:
    """The directory ``path``, and what it lies in: each one that is made is
    written out where it is listed."""
    path, missing = Path(path), []
    while not path.is_dir() and path != path.parent:
        missing.append(path)
        path = path.parent
    for made in reversed(missing):
        made.mkdir(exist_ok=True)
        sync_dir(made.parent)


class EventLog:
    """A durable, append-only, hash-chained log stored as JSON Lines."""

    #: Seconds an append will wait for the writer lock before refusing. A
    #: blocking wait with no bound is indistinguishable from a hang, and "the
    #: process is stuck" is a much worse thing to debug than "the lock was
    #: held for 30 seconds by pid N".
    LOCK_TIMEOUT_S = 30.0

    def __init__(self, path: Path | str, *, authenticator=None,
                 required_profile: str | None = None, roles=None,
                 signing=None):
        self.path = Path(path)
        #: whether this handle has had the log's name written out
        self._listed = False
        if required_profile is not None and required_profile not in PROFILES:
            raise EventLogError(
                f"unknown security profile {required_profile!r}")
        #: Called with the verified events of every read (``complete`` for a
        #: whole-history read, not for an anchored tail) and returning a
        #: report with ``ok``, ``lines()`` and ``refused`` seqs -- in
        #: practice :class:`agent_substrate.principals.Authenticator`, which
        #: this module does not import: the log sits below the key layer.
        #: An AUTHENTICATED_REQUIRED history is read only by one that asks
        #: every actor; one naming a ``require`` scope is refused.
        self.authenticator = authenticator
        #: The profile the DEPLOYMENT requires. A history declaring less is
        #: a downgrade and does not read.
        self.required_profile = required_profile
        #: The role registry this log is read under (AUD-020): an object
        #: with ``to_document()``, in practice
        #: :class:`agent_substrate.roles.RoleRegistry`, which this module
        #: does not import. A GOVERNED history is read only when its digest
        #: is the one the history declares; the readers that enforce roles
        #: enforce this one.
        self.roles = roles
        #: The keys this handle writes with (S2a): an object whose
        #: ``prepare(log, event)`` attests the exact record before it is
        #: written, under the writer lock -- in practice
        #: :class:`agent_substrate.principals.Signing`, which this module
        #: does not import. With one, every append the handle makes is signed
        #: by its actor's key, whichever writer makes it, and an actor the
        #: handle holds no key for is refused before anything is written.
        #: An append given its own ``before_write`` (a signed append) is
        #: signed by that, not by this.
        self.signing = signing
        #: The declared profile, once a read has established it. Genesis
        #: never changes, so it is learned once per object.
        self._profile: str | None = None
        #: Genesis's declaration, when it declares a profile.
        self._declaration: dict | None = None
        self.head_path = self.path.with_suffix(self.path.suffix + ".head")
        #: A SIDECAR, not the log itself: the lock must outlive a log that is
        #: rotated, truncated or not yet created, and locking a file that does
        #: not exist is not possible.
        self.lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        #: Set by the first append and advanced by each one after it. Held per
        #: OBJECT, not per path: a new EventLog on the same file starts with
        #: no anchor and therefore full-verifies once, which is what makes
        #: "no writer extends an already-broken chain" true per process.
        self._anchor: Anchor | None = None
        self._appends_since_full = 0
        #: 0 disables periodic whole-chain verification during append. See
        #: the module docstring for exactly which case that leaves open.
        self.full_verify_every = 0

    @contextlib.contextmanager
    def exclusive(self):
        """Hold the writer lock for the whole verify-and-append section.

        Exposed rather than private because a caller performing a multi-event
        transaction needs the same lock, and reaching for a private method is
        how a second, subtly different locking discipline gets written.
        """
        if fcntl is None:                       # pragma: no cover - non-POSIX
            raise EventLogError(
                "appending needs POSIX advisory locking (fcntl), which this "
                "platform does not provide. Refusing rather than appending "
                "unlocked: two unlocked writers corrupt the chain rather "
                "than losing a record.")
        make_dirs(self.lock_path.parent)
        fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        deadline = time.monotonic() + self.LOCK_TIMEOUT_S
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise EventLogError(
                            f"could not take the writer lock on "
                            f"{self.lock_path} within "
                            f"{self.LOCK_TIMEOUT_S}s; another writer is "
                            "holding it") from None
                    time.sleep(0.005)
            st = os.fstat(fd)
            held = (st.st_dev, st.st_ino)
            _WRITER_LOCKS[held] = threading.get_ident()
            try:
                yield
            finally:
                # Before the descriptor closes: until then no other thread
                # can take this lock, so none can have recorded it since.
                _WRITER_LOCKS.pop(held, None)
        finally:
            # Closing the descriptor releases the flock -- that is the POSIX
            # guarantee, and it is what makes this safe against an exception
            # inside the block AND against the process dying. An explicit
            # LOCK_UN before the close would be a line nothing could ever
            # observe, which is worse than no line at all: it reads as a
            # safeguard and defends nothing.
            os.close(fd)

    @contextlib.contextmanager
    def _no_append_in_flight(self):
        """True, with the writer lock held SHARED until the block ends; or
        False, where waiting for it would settle nothing (AUD-116).

        A reader that does not hold the writer lock reads while others
        append, and a read that overlaps an append can end in the first
        bytes of a record whose last bytes are still being written. Every
        append holds this lock from before its first byte until after its
        last, so a read made under it sees no append in flight: a partial
        final line there is a crash's residue. SHARED, because it has to
        exclude writers and need not exclude other readers.

        It does not wait:

        * in the thread that holds the writer lock already. It would wait
          for itself until the bound below, and under that lock no append
          is in flight: what it read is already the answer;
        * where there is no lock file. Every append makes it before its
          first byte, so no append has ever been in flight; and a read does
          not make it, because a log may be read where it cannot be written;
        * on a platform without ``fcntl``, where nothing appends;
        * past the writer's own bound, :attr:`LOCK_TIMEOUT_S`. The read it
          was asked to settle is then the answer, refused as it always was.
        """
        fd = self._lock_shared()
        try:
            yield fd is not None
        finally:
            if fd is not None:
                os.close(fd)

    def _lock_shared(self) -> "int | None":
        """A descriptor holding the writer lock shared, or None: see
        :meth:`_no_append_in_flight` for when it is None."""
        if fcntl is None:   # pragma: no cover - non-POSIX: nothing appends
            return None
        try:
            fd = os.open(str(self.lock_path), os.O_RDONLY)
        except OSError:
            return None
        held = False
        try:
            st = os.fstat(fd)
            if _WRITER_LOCKS.get((st.st_dev, st.st_ino)) \
                    != threading.get_ident():
                until = time.monotonic() + self.LOCK_TIMEOUT_S
                while not held:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                        held = True
                    except OSError:
                        if time.monotonic() > until:
                            break
                        time.sleep(0.005)
        finally:
            if not held:
                os.close(fd)
        return fd if held else None

    # ---- reading ------------------------------------------------------
    def __iter__(self) -> Iterator[Event]:
        # Iteration is the raw parse under another name; the same refusal
        # applies, decided by the frame that asked for the next record.
        _refuse_unverified_caller(2)
        yield from self.read()

    def read(self, *, strict: bool = True,
             _spans: list | None = None) -> list:
        """Parse every record. With ``strict`` a malformed tail raises.

        UNVERIFIED: this parses, it does not check the chain. Inside
        ``agent_substrate`` only this module may call it (D-2026-76);
        everything that folds records uses :meth:`read_verified`.

        ``_spans``, for :meth:`read_verified` only, is filled with the
        ``(record_offset, next_offset)`` of each record returned -- also
        before a :class:`TruncatedTail` is raised -- so a verified read can
        hand back an anchor at the head it verified without reading the log
        a second time.
        """
        _refuse_unverified_caller(2)
        events: list = []
        spans: list = [] if _spans is None else _spans
        if not self.path.exists():
            return events
        # ONE SNAPSHOT, and under concurrency that is the whole point.
        #
        # Deciding whether a torn line is the LAST line is a comparison
        # between two facts, and they have to come from the same bytes.
        # Iterating the handle and then asking it what remains asks at two
        # different times: five other processes append to this log, so a
        # line that was final when it was parsed can have a complete record
        # after it a microsecond later, and the reader then calls a crash
        # signature "damage". That is not hypothetical -- it is what a
        # six-worker campaign did on a hosted runner while passing here
        # eight times out of eight. Read once; classify against that.
        blob = self.path.read_bytes()
        size = len(blob)
        pos = lineno = 0
        while pos < size:
            # Framed at b"\n" and nowhere else, as the anchored readers
            # frame it (_parse_line says why that has to be one rule).
            nl = blob.find(b"\n", pos)
            start, pos = pos, (size if nl < 0 else nl + 1)
            lineno += 1
            try:
                rec = _parse_line(blob[start:pos], f"line {lineno}")
            except (_Unterminated, _Unparseable) as exc:
                if not strict:
                    break
                # A partial trailing line is the expected crash signature
                # -- and it is ONLY that when nothing follows it IN THIS
                # SNAPSHOT. The message used to say "if this is the final
                # line", leaving the question open and making the caller
                # answer it by discarding the whole log.
                if blob[pos:].strip():
                    raise MalformedEvent(
                        f"line {lineno}: unparseable "
                        f"({_cause(exc)}) and NOT the final "
                        "line -- complete records follow it, so this is "
                        "damage rather than a torn final append") from exc
                # The final line with no newline is torn too, even when it
                # parses: its write did not finish, and an append after it
                # would land on the same line.
                raise TruncatedTail(
                    f"line {lineno}: partial final record "
                    f"({_cause(exc)}); the log was truncated "
                    f"mid-append and the {len(events)} complete "
                    "record(s) before it are intact",
                    events, lineno) from exc
            if rec is None:
                continue
            events.append(Event(**rec))
            spans.append((start, pos))
        return events

    def head(self) -> ChainState | None:
        """The independently recorded head, if present."""
        import json
        if not self.head_path.exists():
            return None
        try:
            rec = json.loads(self.head_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError,
                RecursionError) as exc:
            raise MalformedEvent(
                f"head witness is unreadable: {type(exc).__name__}") from exc
        if (not isinstance(rec, dict)
                or not is_digest(rec.get("head_hash", ""))
                or not isinstance(rec.get("seq"), int)):
            raise MalformedEvent("head witness is structurally invalid")
        return ChainState(seq=rec["seq"], head_hash=rec["head_hash"])

    # ---- verification -------------------------------------------------
    def verify(self, *, expected_head: ChainState | None = None,
               use_witness: bool = True) -> VerifyReport:
        """Verify the whole chain. Fail closed; report every problem found.

        Returns the report alone. A caller that also wants the records must
        use :meth:`read_verified` rather than reading the file again --
        see the window that second read opens, documented there.
        """
        return self.read_verified(expected_head=expected_head,
                                  use_witness=use_witness)[0]

    def read_verified(self, *, expected_head: ChainState | None = None,
                      use_witness: bool = True) -> tuple:
        """``(report, events)`` from ONE pass over the file.

        WHY THIS EXISTS, AND WHAT READING TWICE COSTS

        :meth:`verify` already parses every record in order to check it, so
        handing the list back costs nothing. What it buys is coherence. A
        caller that verifies and then reads again is looking at two
        different reads of a file another process is appending to, and the
        second one returns records the first never checked. Reproduced, with
        a record whose chain link is broken landing in that window:
        `governed_tasks.projection()` folded it and reported a task
        attributed to an actor nobody authorized, from a log that did not
        verify -- under a docstring reading "rebuild task state from the
        verified log. Fail closed."

        It is also cheaper, which is the unusual part: one pass instead of
        two. A warm governed run made 11 ``verify()`` calls and **19** passes
        over the log, the extra eight being exactly the eight
        ``projection()`` calls reading a second time.

        WHAT IT STILL DOES NOT CLOSE. Records are read once, so nothing can
        land between the check and the fold. A rewrite of EARLIER bytes
        while this pass is in flight is a different matter and this does not
        address it; that is the threat model :meth:`verify` lives in
        generally, and the filesystem is trusted to the extent stated in
        :mod:`agent_substrate.checkpoint`.

        THE EVENTS ARE THE VERIFIED PREFIX, NOT THE WHOLE PARSE. Every record
        returned passed its link check; the first record that did not, and
        everything after it, is withheld. On a clean report that is every
        record. On a failed one it used to be every record too, so a caller
        that looked at the events before -- or instead of -- raising on the
        report was handed exactly the records the report refused. The report
        is unchanged: ``count`` and ``head_seq`` still describe the file as
        parsed, because the witness comparison is about the file.

        A PARTIAL FINAL LINE IS READ AGAIN UNDER THE WRITER LOCK (AUD-116).
        This read takes no lock, and other processes append while it reads:
        it can see the first bytes of a record whose last bytes are not yet
        written. From those bytes alone an append in flight and a crash's
        residue look the same, and D-2026-50 keeps the residue refused. So
        when that is the only complaint, the read is made again holding the
        writer lock shared, with no append in flight, and that read is the
        answer: a record completed since is read and checked, and a line
        still partial is a crash's residue, refused as before.
        """
        out = self._read_verified_once(expected_head, use_witness)
        if out[0].torn_tail_only():
            with self._no_append_in_flight() as settled:
                if settled:
                    out = self._read_verified_once(expected_head, use_witness)
        return out

    def _read_verified_once(self, expected_head, use_witness) -> tuple:
        """One pass of :meth:`read_verified`: the witness, then the log."""
        problems: list = []
        notes: list = []
        # THE WITNESS IS SAMPLED FIRST, AND THE ORDER IS THE WHOLE POINT.
        #
        # A writer appends the record and THEN updates the witness. A reader
        # that sampled them in that same order could read the log before
        # another process's append and the witness after it, and would then
        # report TRUNCATED -- damage -- for a log that was merely being
        # written to. A six-process campaign produced exactly that: "witness
        # records seq 33 but the log ends at 32".
        #
        # Sampled in the OPPOSITE order to the write, the only skew possible
        # is a witness that lags the log, which is already the benign case:
        # it is what a crash between the append and the witness update
        # leaves, and it is reported as a note rather than a problem.
        witness = expected_head
        if witness is None and use_witness:
            try:
                witness = self.head()
            except EventLogError as exc:
                problems.append(str(exc))
        truncated_tail = False
        spans: list = []
        try:
            events = self.read(strict=True, _spans=spans)
        except TruncatedTail as exc:
            # NOT a return, and NOT a pass either.
            #
            # The complete records are kept and checked below -- discarding
            # them was the defect (D-2026-50): a log whose only damage is a
            # half-written last line could not give up a single record.
            #
            # But this stays a PROBLEM, so `ok` is still False. A torn line
            # must keep refusing, because the next append is where it either
            # gets noticed or gets buried under a valid record that makes
            # the file parse again -- and a buried torn record is damage
            # nothing can find afterwards. `truncated_tail` says which kind
            # of refusal this is; it does not soften it.
            events, truncated_tail = exc.events, True
            problems.append(str(exc))
        except EventLogError as exc:
            return (VerifyReport(False, 0, -1, ZERO_DIGEST,
                                 problems + [str(exc)]), [])

        verified = self._verified_prefix_length(
            events, 0, ZERO_DIGEST, None, problems, notes)

        head_seq = events[-1].seq if events else -1
        head_hash = events[-1].hash if events else ZERO_DIGEST
        self._check_witness(events, head_seq, witness, problems, notes)
        admitted = self._security_gate(events[:verified], problems,
                                       whole=True)
        anchor = None
        if admitted:
            last = admitted[-1]
            anchor = Anchor(last.seq, last.hash, *spans[len(admitted) - 1])
        return (VerifyReport(not problems, len(events), head_seq, head_hash,
                             problems, notes,
                             truncated_tail=truncated_tail,
                             verified_anchor=anchor),
                admitted)

    # ---- the security profile ------------------------------------------
    def _security_gate(self, events: list, problems: list, *,
                       whole: bool) -> list:
        """The history's security profile, enforced on a read. Returns a
        PREFIX of ``events`` -- the ones that may be folded -- and adds a
        problem for everything it refuses, so the report fails closed.

        ``whole`` is a read from genesis; otherwise ``events`` is a tail
        after an anchor, and the profile is the one genesis declared.
        """
        profile = (self._profile_of(events, problems) if whole
                   else self._genesis_profile(problems))
        if not whole:
            for ev in events:
                if ev.action == ACT_SECURITY_PROFILE:
                    problems.append(
                        f"seq {ev.seq}: a history declares its security "
                        "profile once, as its first event")
                    profile = None
        if profile is None:
            return []
        nonempty = bool(events) or not whole
        if nonempty:
            # Remembered only once the history HAS a genesis to have
            # declared it. An empty history declares nothing yet: its first
            # event may declare AUTHENTICATED_REQUIRED, and an anchored read
            # takes this for genesis's answer.
            self._profile = profile
            if whole and events[0].action == ACT_SECURITY_PROFILE:
                self._declaration = events[0].payload
        if (self.required_profile is not None and nonempty
                and _STRENGTH[profile] < _STRENGTH[self.required_profile]):
            problems.append(
                f"DOWNGRADE: this deployment requires "
                f"{self.required_profile} and the history declares "
                f"{profile}")
            return []
        required = bool({profile, self.required_profile}
                        & AUTHENTICATED_PROFILES)
        #: what the refusals below name: the profile that requires it
        named = (profile if profile in AUTHENTICATED_PROFILES
                 else self.required_profile)
        if self.authenticator is None:
            # NON-EMPTY, not "returned events": an anchored read of an empty
            # tail is a writer's head check, and a writer that cannot
            # authenticate its head must not extend the history either.
            if required and nonempty:
                problems.append(
                    f"this history is {named} and "
                    "the reader was given no authenticator: none of its "
                    "events is read")
                return []
            return events
        scope = getattr(self.authenticator, "require", None)
        if required and nonempty and scope is not None:
            # An authenticator given ``require`` asks only those actors, and
            # every other event passes it unasked. Under REQUIRED every actor
            # authenticates, so a narrowed one reads nothing (AUD-012).
            problems.append(
                f"this history is {named}, so every "
                "actor authenticates, and the reader's authenticator asks "
                f"only {sorted(str(p) for p in scope)}: none of its events "
                "is read")
            return []
        if profile == PROFILE_GOVERNED and nonempty:
            why = self._governed_refusal(self._declaration)
            if why is not None:
                problems.append(why)
                return []
        report = self.authenticator(events, complete=whole)
        if report.ok:
            return events
        problems.extend(f"unauthenticated: {line}" for line in report.lines())
        if report.refused:
            first = min(report.refused)
            return [ev for ev in events if ev.seq < first]
        return events

    def _governed_refusal(self, decl) -> str | None:
        """Why this log may not read a GOVERNED history, or None: it holds
        the key registry and the role registry the declaration names, each
        compared by the digest of its canonical document. The log sits
        below both registries' modules and imports neither."""
        if not isinstance(decl, dict):
            return (f"this history is {PROFILE_GOVERNED} and its "
                    "declaration cannot be read: none of its events is read")
        for name, held in (
                ("key", getattr(self.authenticator, "registry", None)),
                ("role", self.roles)):
            document = getattr(held, "to_document", None)
            got = digest(document()) if callable(document) else None
            want = decl[f"{name}_registry"]
            if got != want:
                return (f"this history is {PROFILE_GOVERNED}: it is read "
                        f"with the {name} registry it declares "
                        f"({want[:12]}), and this log holds "
                        f"{'none' if got is None else got[:12]}: none of "
                        "its events is read")
        return None

    def _profile_of(self, events: list, problems: list) -> str | None:
        """The profile ``events`` -- a whole history -- declares. None, with
        a problem, when the declaration is misplaced or unknown."""
        profile = PROFILE_UNAUTHENTICATED_LEGACY
        for ev in events:
            if ev.action != ACT_SECURITY_PROFILE:
                continue
            declared = ev.payload.get("profile")
            if ev.seq != 0:
                problems.append(
                    f"seq {ev.seq}: a history declares its security profile "
                    "once, as its first event")
                return None
            why = _declaration_problem(ev.payload)
            if why is not None:
                problems.append(f"seq 0: {why}")
                return None
            profile = declared
        return profile

    def _genesis_profile(self, problems: list) -> str | None:
        """The profile genesis declares, for a read that starts after an
        anchor. Genesis is inside the prefix an anchored read already
        trusts; its own record is still checked -- parsed, its hash
        recomputed, its link to nothing confirmed -- before it is believed."""
        if self._profile is not None:
            return self._profile
        try:
            with self.path.open("rb") as fh:
                line = fh.readline(MAX_EVENT_BYTES + 1)
            rec = _parse_line(line, "seq 0")
            if rec is None:
                raise MalformedEvent("genesis is a blank line")
            ev = Event(**rec)
        except (OSError, ValueError, KeyError, TypeError,
                MalformedEvent) as exc:
            problems.append(f"genesis record is unreadable: {exc}")
            return None
        if (ev.seq != 0 or ev.prev_hash != ZERO_DIGEST
                or ev.recompute_hash() != ev.hash):
            problems.append("genesis record does not check")
            return None
        if ev.action == ACT_SECURITY_PROFILE:
            self._declaration = ev.payload
        return self._profile_of([ev], problems)

    def _verified_prefix_length(self, events, first_seq: int,
                                prev_hash: str, prev_wall, problems: list,
                                notes: list) -> int:
        """Check ``events`` as a chain; return how many lead with no problem.

        Every record is still checked and every problem still reported --
        the report's job is to say everything that is wrong. What this adds
        is the position of the FIRST problem, because that is where trust
        ends: a record after a broken link links to something unverified,
        however well it hashes. Shared by the whole-chain and anchored paths
        so there is one statement of where the verified prefix stops.
        """
        verified = len(events)
        expected = first_seq
        for i, ev in enumerate(events):
            before = len(problems)
            keep_going = self._check_link(ev, expected, prev_hash, prev_wall,
                                          problems, notes)
            if len(problems) > before:
                verified = min(verified, i)
            if not keep_going:
                break
            prev_wall = ev.wall_time
            prev_hash = ev.hash
            expected += 1
        return verified

    # The two verification paths -- whole-chain and from-an-anchor -- share
    # these. Two copies of "what makes a record acceptable" would drift, and
    # the incremental path is exactly where a weakened copy would go unnoticed.
    @staticmethod
    def _check_link(ev, expected_seq: int, prev_hash: str, prev_wall,
                    problems: list, notes: list) -> bool:
        """Check one record against its expected position. False = stop."""
        if ev.seq != expected_seq:
            problems.append(
                f"seq {ev.seq} at position {expected_seq}: sequence must be "
                "contiguous and ascending from 0")
        if ev.prev_hash != prev_hash:
            problems.append(
                f"seq {ev.seq}: prev_hash {ev.prev_hash[:12]} does not "
                f"link to {prev_hash[:12]}")
        try:
            recomputed = ev.recompute_hash()
        except CanonicalizationError as exc:
            problems.append(f"seq {ev.seq}: not hashable: {exc}")
            return False
        if recomputed != ev.hash:
            problems.append(
                f"seq {ev.seq}: hash {ev.hash[:12]} != recomputed "
                f"{recomputed[:12]}; record was altered")
        if ev.canonical_form_version != CANONICAL_FORM_VERSION:
            problems.append(
                f"seq {ev.seq}: canonical form v"
                f"{ev.canonical_form_version} != "
                f"v{CANONICAL_FORM_VERSION};"
                " digests are not comparable across forms")
        if prev_wall is not None and ev.wall_time < prev_wall:
            # Diagnostic, not fatal: clocks legitimately move backwards.
            notes.append(
                f"seq {ev.seq}: wall_time went backwards "
                f"({ev.wall_time} < {prev_wall}); ordering uses seq, not "
                "wall time")
        return True

    def _check_witness(self, events: list, head_seq: int, witness,
                       problems: list, notes: list) -> None:
        """Compare the log with the independently held witness, at the
        position the witness records.

        Takes the witness ALREADY SAMPLED. Reading it here would put the
        sample after the log read, which is the ordering that turns another
        process's append into a TRUNCATED report -- see :meth:`verify`.

        WHEREVER THE LOG ENDS (AUD-298). The two were compared only where the
        log ended at the witness's position. A history rewritten from its
        first record and made one record longer was a witness "behind the
        log", a note, and its verification was clean. A witness that lags is
        still a record this log had: the log's record there has its hash, or
        the log is another one. ``events`` are the records read. An anchored
        read holds none before its anchor, and says of an older witness that
        it was not compared.
        """
        if witness is None:
            return
        if witness.seq > head_seq:
            problems.append(
                f"TRUNCATED: witness records seq {witness.seq} but "
                "the log "
                f"ends at {head_seq}; {witness.seq - head_seq} record(s) "
                "are missing")
            return
        there = next((ev.hash for ev in reversed(events)
                      if ev.seq == witness.seq), None)
        if there is not None and there != witness.head_hash:
            problems.append(
                f"FORKED: witness head {witness.head_hash[:12]} != "
                f"log record {there[:12]} at the same seq ({witness.seq}); "
                "this is not the history the witness recorded")
        elif witness.seq < head_seq:
            notes.append(
                f"witness is behind the log ({witness.seq} < {head_seq}); "
                "expected only if a crash occurred between append and "
                "witness update" + ("" if there is not None else
                                    ", and it is before what was read here, "
                                    "so the two were not compared"))

    # ---- appending ----------------------------------------------------
    def anchor_at(self, seq: int, *,
                  head_hash: str | None = None) -> "Anchor":
        """Build an anchor for ``seq`` by reading the log once.

        Deliberately the slow path, and NOT a verification: the record at
        ``seq`` must parse and hash to its own stored hash, and nothing
        before it is checked as a chain. An anchor is worth what verified
        the log it was taken from.

        ``head_hash`` is the hash the caller verified at ``seq``, and the
        anchor is refused unless the record found there has it. Without it
        the anchor describes whatever the log holds at ``seq`` when this
        second read happens, and nothing ties that to an earlier
        verification. A caller holding a verified read does not call this:
        it takes :attr:`VerifyReport.verified_anchor`, built from the bytes
        that read verified.
        """
        if seq < 0:
            raise EventLogError(f"cannot anchor at negative seq {seq}")
        offset = 0
        with self.path.open("rb") as fh:
            while raw := fh.readline(MAX_EVENT_BYTES + 1):
                start, offset = offset, offset + len(raw)
                rec = _parse_line(raw, f"offset {start}")
                if rec is None or rec["seq"] != seq:
                    continue
                ev = Event(**rec)
                if ev.recompute_hash() != ev.hash:
                    raise ChainBroken(
                        f"seq {seq}: record does not hash to its own "
                        "stored hash; refusing to anchor on it")
                if head_hash is not None and ev.hash != head_hash:
                    raise ChainBroken(
                        f"seq {seq}: the record there hashes to "
                        f"{ev.hash[:12]}, not the {head_hash[:12]} it was "
                        "verified as; the log changed after it was read")
                return Anchor(seq, ev.hash, start, offset)
        raise EventLogError(f"no record at seq {seq}")

    def _open_for(self, anchor: "Anchor"):
        """Open the log for anchored reading, or say the log is not there.

        A missing log is a chain failure for an anchored caller, not an OS
        error to be raised through: something produced an anchor for a log
        that no longer exists.
        """
        try:
            return self.path.open("rb")
        except FileNotFoundError:
            raise ChainBroken(
                f"anchor claims seq {anchor.seq} but the log does not "
                "exist") from None

    def _read_anchored(self, fh, anchor: "Anchor") -> "Event":
        """The record ``anchor`` names, read from ``fh``, or raise.

        One seek and one line: the anchor's byte range must hold exactly one
        record, that record must sit at the anchor's seq, must hash to the
        anchor's hash, and must hash to its own. Shared by every caller that
        needs to know an anchor belongs to THIS log, so there is one
        statement of what "belongs" means rather than one per caller.

        The size comes from ``fstat`` on the open handle rather than ``stat``
        on the path, so the length checked is the length of the file actually
        being read. A path can be replaced between the two calls; a handle
        cannot.
        """
        size = os.fstat(fh.fileno()).st_size
        if anchor.next_offset > size:
            raise ChainBroken(
                f"TRUNCATED: anchor ends at byte {anchor.next_offset} but the "
                f"log is {size} bytes; {anchor.next_offset - size} byte(s) "
                "are missing")
        fh.seek(anchor.record_offset)
        raw = fh.readline(MAX_EVENT_BYTES + 1)
        if anchor.record_offset + len(raw) != anchor.next_offset:
            raise ChainBroken(
                f"anchor at seq {anchor.seq} does not describe the bytes "
                "now at its offset; the log was rewritten")
        try:
            rec = _parse_line(raw, f"anchor seq {anchor.seq}")
            if rec is None:
                raise MalformedEvent(f"anchor seq {anchor.seq}: a blank line")
            anchored = Event(**rec)
        except (UnicodeDecodeError, ValueError, TypeError,
                EventLogError) as exc:
            raise ChainBroken(
                f"anchor at seq {anchor.seq} does not point at a valid "
                f"record: {exc}") from exc
        if anchored.seq != anchor.seq:
            raise ChainBroken(
                f"anchor claims seq {anchor.seq} but the record there is "
                f"seq {anchored.seq}")
        if anchored.hash != anchor.head_hash:
            raise ChainBroken(
                f"anchor expects hash {anchor.head_hash[:12]} at seq "
                f"{anchor.seq}, found {anchored.hash[:12]}")
        if anchored.recompute_hash() != anchored.hash:
            raise ChainBroken(
                f"seq {anchor.seq}: the anchored record does not hash to "
                "its own stored hash")
        return anchored

    def check_anchor(self, anchor: "Anchor") -> "Event":
        """Raise unless ``anchor`` names a record that is in THIS log.

        O(1), and the cheapest honest answer to "does this anchor belong
        here". Not a verification: the prefix is not read and the tail is not
        read, so this says nothing about the chain. It says the one thing a
        byte count cannot -- that the bytes at the anchor's offset are the
        record it claims, in the log it was handed, rather than a record of
        the same LENGTH in a different log.

        That distinction is not academic. Two logs of similar length agree on
        every question answerable from ``stat()``, and an anchor taken from
        one will seek happily into the other, land mid-record, and read a
        fragment. Any caller deciding something durable from "this anchor
        fits" -- what to delete, which snapshot to restore from -- needs this
        one and not that one.
        """
        with self._open_for(anchor) as fh:
            return self._read_anchored(fh, anchor)

    def verify_from(self, anchor: "Anchor", *,
                    use_witness: bool = True) -> VerifyReport:
        """Verify only the records after ``anchor``, TRUSTING the prefix.

        This is strictly weaker than :meth:`verify` and the returned report
        says so: ``prefix_verified`` is False and ``unverified_through``
        names the last seq that was taken on faith. Tampering with records
        before the anchor is invisible here -- by construction, since not
        reading them is the entire point -- and only :meth:`verify` will find
        it.

        The anchor itself is not trusted blindly: the record at its offset
        must parse, must sit at the anchor's seq, and must hash to the
        anchor's hash. Any disagreement raises rather than silently falling
        back to a full pass, because a caller who asked for the cheap check
        and received the expensive one has been given a cost profile they did
        not choose -- and, worse, a caller who asked for the cheap check and
        received a *successful* one has no way to tell which they got.

        Returns the report alone. A caller that also wants the records must
        use :meth:`read_verified_from` -- the anchored twin of
        :meth:`read_verified`, for the same reason.
        """
        return self._verified_tail(anchor, use_witness=use_witness)[0]

    def read_verified_from(self, anchor: "Anchor", *,
                           use_witness: bool = True) -> tuple:
        """``(report, events)`` for the records after ``anchor``, ONE pass.

        The anchored counterpart of :meth:`read_verified`, and it exists for
        the reason that one does. :meth:`verify_from` followed by any second
        read of the tail folds records the verification never saw: the file
        is shared, and appends land between the two. ``AuthorityStore
        .load_from`` did exactly that, under a comment saying the tail it
        re-read was "the tail this load already reads and already verified".

        ``events`` is the verified prefix of the tail, as in
        :meth:`read_verified`; the prefix before the anchor is trusted, as in
        :meth:`verify_from`, and the report says so.
        """
        report, tail = self._verified_tail(anchor, use_witness=use_witness)
        return report, [ev for ev, _, _ in tail]

    def _verified_tail(self, anchor: "Anchor", *,
                       use_witness: bool = True) -> tuple:
        """``(report, triples)``: the tail after ``anchor``, checked, once.

        The single place the anchored paths read the tail. ``triples`` are
        ``(event, record_offset, next_offset)`` for the verified prefix only,
        so a caller building an anchor from the last one builds it at a
        record that was checked -- never at one past a broken link.

        A partial final line is read again under the writer lock, as
        :meth:`read_verified` reads it (AUD-116): an append in flight is the
        record it becomes, and a crash's residue is refused as before.
        """
        try:
            return self._verified_tail_once(anchor, use_witness)
        except TruncatedTail as exc:
            torn = exc
        with self._no_append_in_flight() as settled:
            if settled:
                return self._verified_tail_once(anchor, use_witness)
        raise torn

    def _verified_tail_once(self, anchor: "Anchor", use_witness) -> tuple:
        """One pass of :meth:`_verified_tail`: the witness, then the tail."""
        problems: list = []
        notes: list = []
        # Sampled before the log, for the reason given in verify().
        witness = None
        if use_witness:
            try:
                witness = self.head()
            except EventLogError as exc:
                problems.append(str(exc))

        with self._open_for(anchor) as fh:
            anchored = self._read_anchored(fh, anchor)
            tail = self._read_tail(fh, anchor.next_offset, problems)

        verified = self._verified_prefix_length(
            [ev for ev, _, _ in tail], anchor.seq + 1, anchor.head_hash,
            anchored.wall_time, problems, notes)

        head_seq = tail[-1][0].seq if tail else anchor.seq
        head_hash = tail[-1][0].hash if tail else anchor.head_hash
        self._check_witness([anchored, *(ev for ev, _, _ in tail)], head_seq,
                            witness, problems, notes)
        admitted = self._security_gate(
            [ev for ev, _, _ in tail[:verified]], problems, whole=False)

        return (VerifyReport(not problems, len(tail), head_seq, head_hash,
                             problems, notes, prefix_verified=False,
                             unverified_through=anchor.seq),
                tail[:len(admitted)])

    def advance(self, anchor: "Anchor") -> tuple:
        """Verify and read what follows ``anchor``; return it and a new one.

        The pair a live projection needs to stay current for O(new) instead
        of O(history): the records it has not seen, and an anchor at the new
        head so the next call is just as cheap.

        WHY THIS EXISTS

        Every reducer here re-reads the log before it decides, because a
        decision made against a stale projection is the defect that leaves a
        perfect chain nobody can replay. Doing that with a full read made
        each governed operation cost the whole history: a profile of 120
        campaign cycles spent 10 of 13 seconds inside read(), and doubling
        the campaign length quadrupled its wall time. That is the quadratic
        defect this repository has already recorded twice, in a third place.

        The prefix is TRUSTED, exactly as in :meth:`verify_from` -- which is
        the same bargain :meth:`append` already makes on every write, and
        for the same reason. :meth:`load` still verifies in full, so a
        process that starts fresh checks everything.

        Returns ``(events, anchor)``. When nothing has been appended the
        anchor comes back unchanged, so a caller can hold it indefinitely.

        ONE READ. This used to verify the tail and then open the file again
        to read it for the caller -- the verify-then-read window, in the one
        method every live projection's catch-up goes through. A record
        appended between the two reads came back to the caller unchecked,
        and so did the anchor built from it, which every later call then
        trusted as prefix. The records returned are the records checked.
        """
        report, tail = self._verified_tail(anchor)
        if not report.ok:
            raise ChainBroken(
                "refusing to advance past a broken chain: "
                + "; ".join(report.problems))
        if not tail:
            return [], anchor
        last, record_offset, next_offset = tail[-1]
        return ([ev for ev, _, _ in tail],
                Anchor(last.seq, last.hash, record_offset, next_offset))

    # ``read_from`` -- an unverified tail parse "paired with verify_from" --
    # is gone. Its only caller paired them as two reads, which is the defect;
    # a primitive whose correct use needs a second primitive and a promise is
    # an invitation to the window. :meth:`read_verified_from` is the pairing.

    def _read_tail(self, fh, offset: int, problems: list) -> list:
        """Records after ``offset``, each with the byte range it occupies.

        Returns ``(event, record_offset, next_offset)`` triples. The offsets
        cost nothing to track here and are the only way to build an anchor
        at the new head without re-reading the whole log -- which is what
        :meth:`advance` needs and what keeps a projection's catch-up O(new)
        instead of O(history).
        """
        events: list = []
        fh.seek(offset)
        pos = offset
        lineno = 0
        # Bounded: a line is refused at MAX_EVENT_BYTES, not buffered whole
        # first, which iterating the file did.
        while raw := fh.readline(MAX_EVENT_BYTES + 1):
            here, pos = pos, pos + len(raw)
            lineno += 1
            try:
                rec = _parse_line(raw, "after anchor")
            except _Unterminated as exc:
                # A TruncatedTail, as the whole-log read names it: the final
                # line, partial, with the complete records before it. It is
                # still a MalformedEvent to every caller that catches one.
                raise TruncatedTail(
                    "the final record after the anchor has no newline; the "
                    "log was truncated mid-append",
                    [ev for ev, _, _ in events], lineno) from exc
            except _Unparseable as exc:
                raise MalformedEvent(
                    f"unparseable record after the anchor "
                    f"({_cause(exc)}); if this is the final line the "
                    "log was truncated mid-append") from exc
            if rec is not None:
                events.append((Event(**rec), here, pos))
        return events

    def append(self, *, actor: str, action: str, target: str,
               payload: dict | None = None,
               event_id: str | None = None,
               wall_time: float | None = None,
               before_write=None) -> Event:
        """Append one event, linked to the current head. Durable on return.

        Verifies the existing chain first: appending onto a broken log would
        extend the damage and make the break harder to locate.

        ``before_write``, when given, is called with the exact record --
        seq, hash and all -- under the writer lock and BEFORE its bytes are
        written; if it raises, nothing is written. It is how a signed append
        makes the record's attestation durable first
        (:func:`agent_substrate.principals.signed_append`).
        """
        with self.exclusive():
            report = self._checked_head()
            ev, new_anchor = self._write_event(
                report.head_seq, report.head_hash, actor=actor, action=action,
                target=target, payload=payload, event_id=event_id,
                wall_time=wall_time, before_write=before_write)
            self._anchor = new_anchor
            self._appends_since_full = (
                0 if report.prefix_verified else self._appends_since_full + 1)
        return ev

    def _checked_head(self):
        """Verify the chain and return its head. Caller holds the lock.

        Factored out of :meth:`append` so that :meth:`append_if_head` uses
        the SAME verification rather than a second, subtly different one --
        a duplicated check is a check that drifts, and this one decides
        whether anything may be written at all.
        """
        anchor = self._anchor
        if anchor is not None and self._needs_full_verify():
            anchor = None
        if anchor is None:
            report = self.verify()
        else:
            try:
                report = self.verify_from(anchor)
            except ChainBroken:
                # The anchor no longer describes the bytes at its offset:
                # the log was rewritten, rotated or truncated. Falling back
                # to a FULL verify is strictly stronger, not weaker, and it
                # will refuse the append if the damage is real.
                self._anchor = None
                report = self.verify()
        if not report.ok:
            raise ChainBroken(
                "refusing to append to a broken chain: "
                + "; ".join(report.problems))
        return report

    @property
    def written_anchor(self) -> "Anchor | None":
        """An anchor at the last record THIS handle wrote, or None.

        The write path verified the chain up to the record and wrote it, so
        the anchor is as trustworthy as one :meth:`anchor_at` builds, without
        the full read. A caller that holds a projection through that record
        can catch it up with :meth:`advance` for O(new). None after damage
        forced a full verify, or before this handle has written.
        """
        return self._anchor

    def append_decided(self, decide, *, before_write=None,
                       judge=None) -> "Event":
        """Decide and record under ONE lock. The read-decide-write primitive.

        ``decide`` is called with the verified head sequence, while the
        writer lock is held, and returns the keyword arguments for the
        append: ``actor``, ``action``, ``target`` and ``payload``. It may
        raise instead, and the exception propagates with nothing written --
        that is how a caller refuses work it has just discovered somebody
        else already took.

        WHY THE DECISION HAS TO HAPPEN IN HERE

        The lock makes one WRITE atomic. It does not make read-decide-write
        atomic, and every reducer in this package does exactly that: read the
        state, check that the transition is legal, append a record naming the
        state it started from. Two processes each read a job as READY, each
        took the lock in its turn, and each wrote a transition out of READY.
        Nothing failed at the time -- the hash chain was perfect and both
        records were well formed -- and the log was permanently unreplayable,
        because the second record moves a job from a state the replay has
        already left. Four processes reproduced it on the first attempt.

        The alternative, comparing the head afterwards and retrying, was
        tried and is worse: under six writers almost every attempt lost, and
        a bounded retry turned contention into a refusal while an unbounded
        one would have turned it into a hang.

        ``decide`` MUST NOT APPEND. It runs with the lock held, and this lock
        is not reentrant: an append inside it waits for itself until the
        lock timeout. Reading the log is fine and is the point.

        ``judge``, when given, is called with the exact record, under the
        same lock, before its attestation is prepared and before its bytes
        are written. What it raises propagates, and nothing is written. It
        is how a ledger puts the record to the reducer that will read it
        (AUD-229).
        """
        with self.exclusive():
            report = self._checked_head()
            kwargs = decide(report.head_seq)
            if not isinstance(kwargs, dict):
                raise EventLogError(
                    "decide() must return the append keywords as a dict; "
                    f"got {type(kwargs).__name__}")
            ev, new_anchor = self._write_event(
                report.head_seq, report.head_hash,
                actor=kwargs["actor"], action=kwargs["action"],
                target=kwargs["target"], payload=kwargs.get("payload"),
                event_id=kwargs.get("event_id"),
                wall_time=kwargs.get("wall_time"),
                before_write=before_write, judge=judge)
            self._anchor = new_anchor
            self._appends_since_full = (
                0 if report.prefix_verified else self._appends_since_full + 1)
        return ev

    def _needs_full_verify(self) -> bool:
        """True when the periodic whole-chain check is due, if enabled."""
        return (self.full_verify_every > 0
                and self._appends_since_full >= self.full_verify_every)

    def append_verified(self, anchor: "Anchor", *, actor: str, action: str,
                        target: str, payload: dict | None = None,
                        event_id: str | None = None,
                        wall_time: float | None = None) -> tuple:
        """Append, re-checking only the records after ``anchor``.

        Returns ``(event, new_anchor)``, where the new anchor covers the
        record just written -- so a caller appending in a loop pays O(1) per
        append instead of re-hashing the whole log each time. That quadratic
        cost is not academic: it is the mechanism by which a chain check gets
        switched off in practice, and a switched-off check is worse than a
        cheap one because nothing records that it stopped running.

        The prefix is TRUSTED, exactly as in :meth:`verify_from`. This is a
        separate method rather than a keyword on :meth:`append` so that the
        weaker guarantee cannot be selected by accident, and so the default
        stays the strong one.
        """
        with self.exclusive():
            report = self.verify_from(anchor)
            if not report.ok:
                raise ChainBroken(
                    "refusing to append to a broken chain: "
                    + "; ".join(report.problems))
            out = self._write_event(
                report.head_seq, report.head_hash, actor=actor, action=action,
                target=target, payload=payload, event_id=event_id,
                wall_time=wall_time)
            self._anchor = out[1]
            return out

    @staticmethod
    def draft(head_seq: int, head_hash: str, *, actor: str, action: str,
              target: str, payload: dict | None,
              event_id: str | None = None,
              wall_time: float | None = None) -> tuple:
        """The record an append onto this head would write, and its line, or
        the refusal of it. Nothing is written: a writer whose one request
        takes two records asks for the second before it writes the first
        (AUD-225)."""
        import uuid

        payload = dict(payload or {})
        body: dict[str, Any] = {
            "seq": head_seq + 1,
            "event_id": event_id or uuid.uuid4().hex,
            "wall_time": time.time() if wall_time is None else wall_time,
            "actor": actor,
            "action": action,
            "target": target,
            "payload": payload,
            "prev_hash": head_hash,
            "canonical_form_version": CANONICAL_FORM_VERSION,
        }
        # A payload nesting past the bound is refused here, before it is
        # encoded: every reader would refuse the line, and the encoder's own
        # limit is not the place to find out. The record is one level and
        # the payload the next.
        if _nests_deeper(payload, MAX_NESTING - 1):
            raise MalformedEvent(
                f"event nests deeper than {MAX_NESTING} levels, the bound "
                "every reader holds a record to")
        # Reject unhashable payloads before touching the file, so a bad append
        # cannot leave a partial line behind.
        #
        # And hand back what every reader will read: the record as its
        # canonical bytes parse, not the caller's Python values. A tuple came
        # back from the log a list and an int key a string, under the same
        # hash, so a projection folding its own append held what no replay
        # of the log did (AUD-008).
        body = json.loads(canonical_bytes(body))
        ev = Event(**body, hash=digest(body))
        line = canonical_bytes(ev.to_record()) + b"\n"
        if len(line) > MAX_EVENT_BYTES:
            raise MalformedEvent(
                f"event is {len(line)} bytes, above the "
                f"{MAX_EVENT_BYTES}-byte bound")
        # THE WRITER HOLDS ITS LINE TO THE READER'S RULE (AUD-051). What a
        # line is has one statement, _parse_line, and the writer never asked
        # it. An actor, an action, a target, an event id or a wall time of
        # the wrong kind was encoded, hashed and written: the record was
        # durable and no reader would read it, so every read of the log
        # failed from then on and every append after it was refused. Asked
        # here, before an attestation is prepared and before a byte is
        # written.
        try:
            _parse_line(line, "this event")
        except MalformedEvent as exc:
            raise MalformedEvent(f"refusing to write {exc}") from None
        return ev, line

    def _write_event(self, head_seq: int, head_hash: str, *, actor: str,
                     action: str, target: str, payload: dict | None,
                     event_id: str | None, wall_time: float | None,
                     before_write=None, judge=None) -> tuple:
        """Build, bound-check and durably write one record. One writer."""
        if before_write is None and self.signing is not None:
            before_write = functools.partial(self.signing.prepare, self)
        payload = dict(payload or {})
        if action == ACT_SECURITY_PROFILE and (
                head_seq != -1 or _declaration_problem(payload) is not None):
            raise EventLogError(
                "a security profile is declared once, as a history's first "
                "event, and must be one of " + ", ".join(sorted(PROFILES))
                + ("" if head_seq != -1 else
                   f": {_declaration_problem(payload)}"))
        ev, line = self.draft(
            head_seq, head_hash, actor=actor, action=action, target=target,
            payload=payload, event_id=event_id, wall_time=wall_time)
        # A REQUIRED history is written only with its attestation prepared
        # FIRST: an unsigned record would be durable and unauthenticated,
        # and every read after it would fail closed. Refused here, before
        # anything is written, rather than found by the next reader. The
        # profile is the one the head check just read -- or the one this
        # record declares, when it is genesis.
        declares = (action == ACT_SECURITY_PROFILE
                    and payload.get("profile") in AUTHENTICATED_PROFILES)
        current = None
        if before_write is None and head_seq >= 0:
            # Whatever path reached here, the profile is known before an
            # unsigned write: the head check read it, or genesis is read now.
            unread: list = []
            current = (self._profile if self._profile is not None
                       else self._genesis_profile(unread))
            if current is None:
                raise EventLogError(
                    "refusing an unsigned append: the history's security "
                    "profile cannot be read (" + "; ".join(unread) + ")")
        if before_write is None and (
                declares
                or self.required_profile in AUTHENTICATED_PROFILES
                or current in AUTHENTICATED_PROFILES):
            named = (payload.get("profile") if declares
                     else current if current in AUTHENTICATED_PROFILES
                     else self.required_profile)
            raise EventLogError(
                f"this history ({named}) is written only with the record's "
                "attestation prepared before it (a log opened with "
                "signing=, or agent_substrate.principals.signed_append)")
        if judge is not None:
            judge(ev)
        if before_write is not None:
            before_write(ev)

        make_dirs(self.path.parent)
        with self.path.open("ab") as fh:
            # Offsets are taken from the handle, not from a prior stat: an
            # append-mode write lands at the true end of file, which a stat
            # taken earlier may no longer describe.
            start = fh.tell()
            # The head check refuses a torn tail, and it reads under this
            # lock; this is the same question asked of the bytes the write
            # will follow. A record written after unterminated bytes joins
            # their line and neither can be read again.
            if start and not self._ends_with_newline(start):
                raise ChainBroken(
                    f"refusing to append: byte {start - 1} of {self.path} "
                    "is not a newline, so the last line is unterminated and "
                    "this record would be written onto it")
            written = fh.write(line)
            if written != len(line):
                # A SHORT WRITE. write() is allowed to store fewer bytes
                # than it was given and say so in its return value rather
                # than by raising -- the classic way a full disk produces a
                # half record with nothing in the logs. BufferedWriter
                # normally retries until it raises, so this is cheap
                # insurance against a file-like object that does not, and
                # against the day this opens something other than a plain
                # file. Raising here leaves the partial line on disk for the
                # reader to refuse, which is the safe direction: the
                # alternative is a witness that names a record only half
                # present.
                raise OSError(
                    errno.ENOSPC,
                    f"short write: {written} of {len(line)} bytes reached "
                    f"{self.path}; the record is not durable and the "
                    "witness will not be advanced")
            fh.flush()
            os.fsync(fh.fileno())
            end = fh.tell()
        if not self._listed:
            # The first record made the file. Its bytes were durable and its
            # name was not, with everything appended under it (AUD-299).
            # Whoever wrote it may have died before this, so each handle sees
            # to it once, and not the one that found the file empty (AUD-347).
            sync_dir(self.path.parent)
            self._listed = True
        self._write_head(ChainState(ev.seq, ev.hash))
        return ev, Anchor(ev.seq, ev.hash, start, end)

    def _ends_with_newline(self, size: int) -> bool:
        """True when byte ``size - 1`` of the log is a newline."""
        with self.path.open("rb") as fh:
            fh.seek(size - 1)
            return fh.read(1) == b"\n"

    def _write_head(self, state: ChainState) -> None:
        """Update the witness atomically: temp file, fsync, rename."""
        import json
        import tempfile
        self.head_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.head_path.parent),
                                   prefix=".head-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(state.to_record(), fh, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.head_path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def projection_load(load):
    """A projection's full rebuild: the one way past a refused fold.

    D-2026-156. Clears a refusal :func:`projection_fold` remembered, then
    rebuilds from the whole verified log -- which refuses again if the
    record that caused it is still there. A load that raises is remembered
    in its turn: it has emptied the projection and kept whatever anchor it
    held, and a catch-up resumed from that anchor would fold the new
    records onto nothing.
    """
    @functools.wraps(load)
    def run(self, *args, **kwargs):
        self._fold_refused = None
        try:
            return load(self, *args, **kwargs)
        except BaseException as exc:
            self._fold_refused = exc
            raise
    return run


def projection_fold(fold):
    """An incremental catch-up that never resumes past a refusal.

    D-2026-156. Every catch-up moved its anchor past the new records before
    applying them, and most marked a record folded before checking it. A
    record the reducer refused -- written by anything outside the gate --
    refused the first decision, and the second call began AFTER it: it
    decided against a projection that had skipped the refused record, and
    wrote onto a history every fresh load refuses. So a fold that raised is
    remembered, and every later fold, and every decision taken after one,
    raises it again until :func:`projection_load` succeeds.
    """
    @functools.wraps(fold)
    def run(self, *args, **kwargs):
        check_projection(self)
        try:
            return fold(self, *args, **kwargs)
        except BaseException as exc:
            self._fold_refused = exc
            raise
    return run


def check_projection(owner) -> None:
    """Raise the refusal a fold of ``owner`` remembered, if there is one.

    For an answer given from the projection without folding first: a
    position it has already read is not a position it can still vouch for
    once a later record has been refused."""
    refused = getattr(owner, "_fold_refused", None)
    if refused is not None:
        raise refused


def require_extends(events: list, through: int, folded_hash: "str | None",
                    *, after: "Anchor | None" = None) -> None:
    """Raise unless ``events`` extend the history a projection folded.

    ``events`` is a verified read: from genesis when ``after`` is None, or
    what :meth:`EventLog.advance` returned with ``after`` the anchor it
    returned. The projection has folded through seq ``through``, and the
    record it folded there hashed to ``folded_hash``.

    A projection folds by seq. It takes every record at or below its
    position to be one it has already folded, which holds while the log
    only grows, and nothing checked it (AUD-006). A log restored from a
    backup, witness and all, verifies, and its records below the position
    are other records. A live store joined that history's tail to the old
    history's state, decided on a record the log no longer held, and wrote
    a transition for it that no replay of the log can apply. Two routes led
    there: the full read a catch-up falls back to when its anchor no longer
    fits, and an anchor that lags the records the projection appended
    itself, which ``advance`` follows without finding anything wrong.

    The record at the position is the whole question. The chain is
    verified, so if the log still holds that record, it still holds
    everything the projection folded below it.
    """
    start = (events[0].seq if events
             else (0 if after is None else after.seq + 1))
    if through < start - 1:
        raise ChainBroken(
            f"this projection has folded through seq {through} and was "
            f"handed records from seq {start}: the ones between were never "
            "folded")
    if through < start:
        return
    if through - start >= len(events):
        raise ChainBroken(
            f"this projection has folded through seq {through} and the log "
            f"now ends at seq {start + len(events) - 1}: the history it "
            "folded is not the log's. Reload to read the log as it is.")
    held = events[through - start]
    if held.seq != through or held.hash != folded_hash:
        raise ChainBroken(
            f"seq {through}: this projection folded "
            f"{str(folded_hash)[:12]} there and the log now holds "
            f"{held.hash[:12]}: the history below its position was "
            "rewritten. Reload to read the log as it is.")


class DecidedWriter:
    """A projection that decides against the history it appends onto.

    D-2026-156. The agent directory and the memory store carry their own
    copies of this (D-2026-147); the capability ledger, the egress authority
    and the secret store share this one. A subclass has ``log``, an
    ``apply(ev)`` that calls :meth:`_folded` with each event and that, asked
    with ``commit=False``, refuses what it refuses and folds nothing, and a
    ``load()`` that calls :meth:`_reset_fold` before folding and
    :meth:`_set_fold_anchor` after.

    Three things it gives a writer:

    * :meth:`_fold_new` folds what OTHER writers appended since this
      projection last read -- O(new) from an anchor, or one verified read when
      there is none or it no longer describes the bytes at its offset. A
      decision taken after it is taken against the log as it is, not as it
      was when this object loaded.
    * :meth:`_append_decided` runs a caller's ``decide()`` after that fold,
      with the writer lock held, and appends what it returns. Nothing can land
      between the decision and its record, so the loser of a race is refused
      before anything is written instead of leaving a history every later
      load refuses.
    * :meth:`_judge` puts the record itself to the reducer that will read
      it, before its bytes are written. ``decide`` asks what it was written
      to ask; an identity with no roles, or a policy whose expiry is a whole
      number, passed it, was written, and was then refused by the fold here
      and by every load after it (AUD-229).

    A fold that raised is remembered (:func:`projection_fold`): every later
    fold and decision raises it until ``load()``, which a subclass decorates
    with :func:`projection_load`, succeeds.

    ``decide`` MUST NOT APPEND: the lock is not reentrant.
    """

    _folded_through: int = -1
    #: The hash of the record at ``_folded_through``: what a catch-up holds
    #: the log to (:func:`require_extends`).
    _folded_hash: "str | None" = None
    _fold_anchor: "Anchor | None" = None

    def _reset_fold(self) -> None:
        self._folded_through = -1
        self._folded_hash = None
        self._fold_anchor = None

    def _folded(self, ev) -> None:
        if ev.seq > self._folded_through:
            self._folded_through, self._folded_hash = ev.seq, ev.hash

    def _set_fold_anchor(self, report: "VerifyReport") -> None:
        """Resume from the head of the verified read just folded, as its
        bytes were verified: not from a second read of the log."""
        self._fold_anchor = report.verified_anchor

    @projection_fold
    def _fold_new(self) -> None:
        if self._fold_anchor is not None:
            try:
                events, self._fold_anchor = self.log.advance(
                    self._fold_anchor)
            except EventLogError:
                self._fold_anchor = None
            else:
                require_extends(events, self._folded_through,
                                self._folded_hash, after=self._fold_anchor)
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
        self._set_fold_anchor(report)

    def _append_decided(self, decide) -> "Event":
        """``decide(head_seq)`` returns the append keywords or raises; it
        runs after the fold, under the lock, so ``head_seq`` is the position
        this projection has just folded through."""
        def under_lock(head_seq: int) -> dict:
            self._fold_new()
            return decide(head_seq)

        ev = self.log.append_decided(under_lock, judge=self._judge)
        self.apply(ev)
        return ev

    def _judge(self, ev) -> None:
        """What this ledger's reducer would raise for a record not written
        yet. Nothing is folded."""
        self.apply(ev, commit=False)

    # The subclass's, declared for the type checker: its log, and its reducer.
    # One that answers _judge itself takes no ``commit``.
    log: "EventLog"
    apply: "Callable[..., bool]"
