"""Checkpoints: caching a verification result without caching trust.

THE DEFECT THIS FIXES

``EventLog.append`` verifies the whole chain before every append, and
``AuthorityStore.load`` verifies it again. Both are O(n) in the log's length,
so N appends cost O(N**2) hashing. For a long-running agent that is not a
theoretical concern: it is the mechanism by which an integrity check gets
switched off. Verification that grows without bound is verification that
someone eventually skips, and the skip is never recorded anywhere.

WHAT A CHECKPOINT IS, EXACTLY

A cached verification result. It says: *at seq K the log's head hash was H,
and a full verification passed at the time this was written.* Using it means
verifying only K+1..N and taking 0..K on faith.

WHAT IT IS NOT

An alternative source of truth. The log remains the truth; a checkpoint is a
statement about the log, and a false statement about the log is still just a
false statement: anyone can re-run the full verification and find the
disagreement. Of the state it pins that was not so (AUD-378). The log's own
record of it was read by no replay; now a full load, and the second reader,
hold it to the state that they have at its position, given the evidence that
holds the snapshot. A load FROM the checkpoint still takes it as said.

The design consequence is that **every use of a checkpoint is recorded as a
weaker result**. :meth:`EventLog.verify_from` returns a report with
``prefix_verified=False``; nothing here can produce a report that claims a
full verification it did not perform.

WHAT AUTHENTICATES A CHECKPOINT

Nothing in this module. Read that sentence again before relying on one.

The checkpoint carries a hash over its own body, which detects accidental
corruption -- a truncated write, a bad disk. It does **not** detect a
deliberately rewritten checkpoint: anyone who can write the file can also
recompute the hash. Authentication requires a signature or an external
witness, which is a separate concern and deliberately not faked here with a
self-hash dressed up as one.

So a checkpoint is exactly as trustworthy as the directory it sits in. That
is usually fine -- the same process wrote the log -- and it is never fine for
an adversary model where the filesystem is hostile. In that model, use
:meth:`EventLog.verify`, which needs no checkpoint and trusts nothing.

ROLLBACK

An old checkpoint is safe, only slower: verifying from seq 5 of a 500-record
log re-checks 495 records instead of 0. A checkpoint *ahead* of the log is not
safe and not slow -- it means records were removed, and it is refused. That is
the same signal the separately-witnessed head gives, arrived at independently,
which is why both exist.

A checkpoint of a DIFFERENT log is the third case, and it is not detectable
from the log's size or its head witness: two unrelated logs of similar length
answer both questions identically. :func:`describes` is the one that reads the
record, and :func:`check_against` is the one that does not; which of them a
caller wants depends on whether a real verification follows. Every function
here says which it uses.
"""
from __future__ import annotations

from typing import Any

import json
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from .canonical import CANONICAL_FORM_VERSION, digest, is_digest
from .events import Anchor, ChainBroken, EventLog, EventLogError

#: Fields covered by a checkpoint's own hash. ``hash`` is excluded; everything
#: else is included, so a field added later without being listed here would be
#: unhashed -- which is why :func:`_validate` refuses unknown fields outright.
_HASHED_FIELDS = (
    "seq", "head_hash", "record_offset", "next_offset", "state_digest",
    "created", "canonical_form_version", "full_verification",
)


class CheckpointError(EventLogError):
    """Base class. Every failure here is fail-closed."""


class CheckpointCorrupt(CheckpointError):
    """The checkpoint does not hash to its own stored hash, or is malformed."""


class CheckpointMismatch(CheckpointError):
    """The checkpoint does not describe the log it was given."""


class CheckpointAheadOfLog(CheckpointMismatch):
    """The checkpoint names a seq the log does not reach: records are gone."""


@dataclass(frozen=True)
class Checkpoint:
    """A verified position in a log, with the offsets to resume from."""
    seq: int
    head_hash: str
    record_offset: int
    next_offset: int
    #: Opaque digest of whatever projection the writer wanted to pin. This
    #: module never interprets it -- ``store.py`` fills it with the authority
    #: projection's digest, and a different caller could pin something else.
    state_digest: str | None
    created: float
    canonical_form_version: int
    #: Whether a full chain verification passed when this was written. A
    #: checkpoint written without one is recorded as such rather than
    #: rejected, so that the weaker provenance travels with it.
    full_verification: bool
    hash: str = ""

    def body(self) -> dict:
        return {f: getattr(self, f) for f in _HASHED_FIELDS}

    def recompute_hash(self) -> str:
        return digest(self.body())

    def to_record(self) -> dict:
        rec = self.body()
        rec["hash"] = self.hash
        return rec

    @property
    def anchor(self) -> Anchor:
        return Anchor(self.seq, self.head_hash, self.record_offset,
                      self.next_offset)


def _validate(rec: object, where: str) -> dict:
    if not isinstance(rec, dict):
        raise CheckpointCorrupt(
            f"{where}: checkpoint is {type(rec).__name__}, not an object")
    checks = (
        ("seq", int), ("head_hash", str), ("record_offset", int),
        ("next_offset", int), ("created", (int, float)),
        ("canonical_form_version", int), ("full_verification", bool),
        ("hash", str),
    )
    for name, typ in checks:
        if name not in rec:
            raise CheckpointCorrupt(f"{where}: missing field {name!r}")
        value = rec[name]
        ok = isinstance(value, typ)
        if ok and typ is not bool and isinstance(value, bool):
            ok = False          # bools are ints; a bool seq is not a seq
        if not ok:
            raise CheckpointCorrupt(
                f"{where}: field {name!r} is {type(value).__name__}")
    if "state_digest" not in rec:
        raise CheckpointCorrupt(f"{where}: missing field 'state_digest'")
    sd = rec["state_digest"]
    if sd is not None and not is_digest(sd):
        raise CheckpointCorrupt(
            f"{where}: state_digest is neither null nor a sha256 digest")
    for name in ("head_hash",):
        if not is_digest(rec[name]):
            raise CheckpointCorrupt(
                f"{where}: {name!r} is not a lowercase sha256 digest")
    if rec["seq"] < 0:
        raise CheckpointCorrupt(f"{where}: seq is negative")
    if rec["record_offset"] < 0 or rec["next_offset"] <= rec["record_offset"]:
        raise CheckpointCorrupt(
            f"{where}: byte offsets are not a forward range "
            f"({rec['record_offset']}, {rec['next_offset']})")
    unknown = set(rec) - set(_HASHED_FIELDS) - {"hash"}
    if unknown:
        # An unknown field would not be hashed, so it could carry unverified
        # content beside a valid digest -- the same rule the event log applies.
        raise CheckpointCorrupt(f"{where}: unhashed extra fields "
                                f"{sorted(unknown)}")
    return rec


def create(log: EventLog, *, state_digest: str | None = None,
           require_full_verification: bool = True) -> Checkpoint:
    """Verify ``log`` in full and return a checkpoint at its head.

    Refuses to checkpoint a log that does not verify. A checkpoint of a broken
    log would let every later verification skip past the break -- turning one
    corrupt record into a permanently invisible one.

    ``require_full_verification=False`` exists for the case where a caller has
    already verified by other means and is only recording the position. The
    resulting checkpoint records ``full_verification=False``, so the weaker
    provenance travels with it instead of being forgotten.
    """
    if state_digest is not None and not is_digest(state_digest):
        raise CheckpointError(
            f"state_digest must be a sha256 digest or None, got "
            f"{type(state_digest).__name__}")

    if require_full_verification:
        report = log.verify()
        # A TORN FINAL LINE IS NOT A BREAK, AND THE RATIONALE BELOW SAYS SO.
        #
        # Refusing protects against a checkpoint recorded PAST a break,
        # which would hide it from every later verification. A partial final
        # append is not past anything: `head_seq` is the last COMPLETE
        # record, so the checkpoint names a position strictly before the
        # torn bytes and cannot conceal them.
        #
        # It has to be tolerated because a live log is torn CONSTANTLY --
        # any reader can catch an appender mid-write. Refusing on it made
        # checkpointing a concurrent log fail at random: roughly one run in
        # eight of the five suites here, and a hosted mutation matrix's
        # post-run baseline (D-2026-51). The refusal was right about damage
        # and wrong about the ordinary state of a log being written to.
        #
        # Narrow on purpose: `torn_tail_only()` is False the moment anything
        # else objects, including a witness that records a seq the log no
        # longer reaches -- so a real truncation still refuses here.
        if not report.ok and not report.torn_tail_only():
            raise ChainBroken(
                "refusing to checkpoint a log that does not verify -- a "
                "checkpoint past a break makes the break invisible to every "
                "later verification: " + "; ".join(report.problems))
        if not report.prefix_verified:
            raise CheckpointError(
                "internal: log.verify() reported an unverified prefix")
        if report.head_seq < 0:
            raise CheckpointError("cannot checkpoint an empty log")
        # From the bytes that verification read, not a second read: a
        # checkpoint marked full_verification names what was verified.
        anchor = report.verified_anchor
        if anchor is None or anchor.seq != report.head_seq:
            raise CheckpointError(
                f"internal: the verified head is seq {report.head_seq} and "
                "the verified read gave no anchor there")
    else:
        head = log.head()
        if head is None:
            raise CheckpointError(
                "cannot checkpoint without a full verification and without a "
                "head witness; there is nothing to record a position from")
        if head.seq < 0:
            raise CheckpointError("cannot checkpoint an empty log")
        # Nothing was verified: the position is the witness's, and the
        # record found there must be the one the witness names.
        anchor = log.anchor_at(head.seq, head_hash=head.head_hash)

    body: dict[str, Any] = {
        "seq": anchor.seq,
        "head_hash": anchor.head_hash,
        "record_offset": anchor.record_offset,
        "next_offset": anchor.next_offset,
        "state_digest": state_digest,
        "created": time.time(),
        "canonical_form_version": CANONICAL_FORM_VERSION,
        "full_verification": bool(require_full_verification),
    }
    return Checkpoint(**body, hash=digest(body))


def verify_with(log: EventLog, cp: Checkpoint) -> "object":
    """Verify ``log`` from ``cp``, re-checking only what follows it.

    The returned report carries ``prefix_verified=False`` and
    ``unverified_through=cp.seq``. Callers that need a full result must call
    :meth:`EventLog.verify`; there is no argument to this function that
    upgrades its answer, because an API where the weak and strong results are
    the same type and the same call is an API where they get confused.

    ``check_against`` and not :func:`describes`: ``verify_from`` below binds
    the anchor to this log's bytes itself, and then verifies the tail, so the
    stronger pre-check would read the same record twice to reach the same
    answer. :func:`describes` is for callers who stop at the answer.
    """
    check_against(log, cp)
    return log.verify_from(cp.anchor)


def read_verified_with(log: EventLog, cp: Checkpoint) -> tuple:
    """``(report, tail)``: :func:`verify_with` and the records it checked.

    For a caller that folds the tail. Calling :func:`verify_with` and then
    reading the tail again is two reads of a shared file, and the second
    returns records the first never checked -- see
    :meth:`EventLog.read_verified_from`. Same pre-check, same weaker report.
    """
    check_against(log, cp)
    return log.read_verified_from(cp.anchor)


def _holds_record(log: EventLog, cp: Checkpoint) -> bool:
    """True when the record ``cp`` anchors on is at its offset in ``log``:
    one seek and one line (:meth:`EventLog.check_anchor`)."""
    try:
        log.check_anchor(cp.anchor)
    except EventLogError:
        return False
    return True


def _last_seq(path: Path, window: int = 1 << 20) -> int | None:
    """The seq of the last complete record in ``path``, or None if there is
    none to read. A torn final line (no newline) is not a record and is
    skipped; nothing here verifies anything."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            end = fh.tell()
            fh.seek(max(0, end - window))
            tail = fh.read()
    except OSError:
        return None
    lines = tail.split(b"\n")[:-1]           # drop a torn or empty remainder
    for raw in reversed(lines):
        try:
            seq = json.loads(raw).get("seq")
        except (ValueError, AttributeError, RecursionError):
            return None
        return seq if isinstance(seq, int) and not isinstance(seq, bool) \
            else None
    return None


def check_against(log: EventLog, cp: Checkpoint) -> None:
    """Raise unless ``cp`` could describe ``log``. Cheap: reads no records,
    except the last one when the log is shorter than the checkpoint's end,
    to tell a foreign checkpoint from a truncated log, and the checkpoint's
    own record when the witness is one behind it.

    Catches the case a byte-offset seek cannot: a checkpoint from a *different*
    log, or from a log that has since been truncated. ``verify_from`` would
    also fail on those, but with a message about bytes rather than about a
    checkpoint, and an operator holding the wrong checkpoint deserves to be
    told that.
    """
    if cp.hash and cp.recompute_hash() != cp.hash:
        raise CheckpointCorrupt(
            f"checkpoint hash {cp.hash[:12]} != recomputed "
            f"{cp.recompute_hash()[:12]}; it was altered")
    if cp.canonical_form_version != CANONICAL_FORM_VERSION:
        raise CheckpointMismatch(
            f"checkpoint canonical form v{cp.canonical_form_version} != "
            f"v{CANONICAL_FORM_VERSION}; digests are not comparable")
    try:
        size = log.path.stat().st_size
    except FileNotFoundError:
        raise CheckpointAheadOfLog(
            f"checkpoint names seq {cp.seq} but the log does not exist"
        ) from None
    if cp.next_offset > size:
        # Short in BYTES is not short in RECORDS. A checkpoint of another
        # log whose records happen to be a few bytes longer ends past this
        # log's end too, and calling that "records removed" sent a foreign
        # checkpoint to the wrong class (D-2026-109). The log's own last
        # record decides which it is.
        last = _last_seq(log.path)
        if last is not None and last >= cp.seq:
            raise CheckpointMismatch(
                f"checkpoint ends at byte {cp.next_offset} but this log is "
                f"{size} bytes while reaching seq {last} >= {cp.seq}; its "
                "offsets belong to a different log")
        raise CheckpointAheadOfLog(
            f"checkpoint ends at byte {cp.next_offset} but the log is {size} "
            f"bytes; {cp.next_offset - size} byte(s) are missing, so records "
            "the checkpoint covered have been removed")
    witness = log.head()
    if witness is not None and witness.seq < cp.seq:
        # ONE behind, with the checkpoint's record still in the log, is what
        # a crash between an append and its witness update leaves -- which
        # verify() calls a note -- when the checkpoint was taken at the head
        # the witness had not reached yet. Refusing that called an intact
        # log truncated (AUD-009). Further behind, the witness was rolled
        # back, and that is refused as before.
        if witness.seq == cp.seq - 1 and _holds_record(log, cp):
            return
        raise CheckpointAheadOfLog(
            f"checkpoint names seq {cp.seq} but the head witness records "
            f"{witness.seq}; the witness was rolled back, or the log was "
            "truncated after the checkpoint")


def describes(log: EventLog, cp: Checkpoint) -> None:
    """Raise unless ``cp`` describes ``log`` at the position it names.

    THE DIFFERENCE FROM :func:`check_against`, AND WHY IT MATTERS

    ``check_against`` answers the cheaper question -- *could* ``cp`` describe
    ``log`` -- from the log's size and its head witness. Both are properties
    of the log's SHAPE, and two entirely different logs of similar length
    have the same shape. So a checkpoint of one log passes ``check_against``
    on the other, its offsets seek into the middle of some unrelated record,
    and nothing has noticed.

    That is tolerable where a full verification follows immediately and will
    catch it -- :func:`verify_with` is that case. It is not tolerable where
    the answer is itself the decision: which checkpoints to DELETE, or which
    snapshot to restore a projection from. This is the check for those.

    It reads exactly one record (:meth:`EventLog.check_anchor`), so it costs
    a seek, and it still verifies nothing: the prefix is unread, the tail is
    unread. It establishes only that the checkpoint is about this log.
    """
    check_against(log, cp)
    try:
        log.check_anchor(cp.anchor)
    except EventLogError as exc:
        raise CheckpointMismatch(
            f"checkpoint at seq {cp.seq} does not describe this log: {exc}"
        ) from exc


#: How many checkpoints :meth:`CheckpointStore.prune` keeps by position.
#: More than one because the newest can turn out to describe a log nobody
#: has; more than two because verifying backwards is cheap and re-deriving a
#: lost checkpoint is not.
DEFAULT_KEEP = 8


class CheckpointStore:
    """Durable checkpoints: one for each position, and the newest wins.

    One file per checkpoint, named by seq, so an older one is still there to
    fall back to when the newest turns out to describe a log nobody has any
    more. One written where there is one already takes its place, which is how
    a damaged one is made good; it overwrites no other. Writes are atomic; a
    crash leaves the previous newest in place.
    """

    def __init__(self, root: Path | str):
        self.root = Path(root)

    def _path(self, seq: int) -> Path:
        return self.root / f"{seq:012d}.checkpoint.json"

    def write(self, cp: Checkpoint) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._path(cp.seq)
        fd, tmp_name = tempfile.mkstemp(dir=str(self.root), prefix=".tmp-")
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(cp.to_record(), fh, sort_keys=True,
                          separators=(",", ":"))
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return path

    def read(self, seq: int) -> Checkpoint:
        path = self._path(seq)
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise CheckpointError(f"no checkpoint at seq {seq}") from None
        return self._parse(raw, f"checkpoint {seq}")

    @staticmethod
    def _parse(raw: str, where: str) -> Checkpoint:
        try:
            rec = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise CheckpointCorrupt(
                f"{where}: unparseable ({type(exc).__name__})") from exc
        rec = _validate(rec, where)
        cp = Checkpoint(**rec)
        recomputed = cp.recompute_hash()
        if recomputed != cp.hash:
            raise CheckpointCorrupt(
                f"{where}: hash {cp.hash[:12]} != recomputed "
                f"{recomputed[:12]}; the checkpoint was altered. Note this "
                "detects accidental corruption only -- anyone who can rewrite "
                "the file can recompute the hash.")
        return cp

    def seqs(self) -> list:
        """Every checkpoint seq present, ascending. Unparsed: names only."""
        if not self.root.is_dir():
            return []
        out = []
        for p in self.root.iterdir():
            name = p.name
            if not name.endswith(".checkpoint.json") or not p.is_file():
                continue
            stem = name[:-len(".checkpoint.json")]
            if stem.isdigit():
                out.append(int(stem))
        return sorted(out)

    def latest(self) -> Checkpoint | None:
        """The newest checkpoint that parses, or None.

        Walks backwards past corrupt ones rather than failing outright: an
        older valid checkpoint is strictly better than none, and the corrupt
        newest is reported by :meth:`audit` rather than by making every
        caller handle it.
        """
        for seq in reversed(self.seqs()):
            try:
                return self.read(seq)
            except CheckpointError:
                continue
        return None

    def latest_usable(self, log: EventLog) -> Checkpoint | None:
        """The newest checkpoint that both parses and describes ``log``.

        "Describes" is :func:`describes`, not :func:`check_against`: the
        record at the checkpoint's offset must BE the record it names. The
        weaker test made this method stop the backwards walk at the first
        checkpoint whose offsets merely fit inside the file -- which is what
        a checkpoint of a DIFFERENT log of similar length does -- and so
        return one that does not describe ``log`` while an older one that
        did sat unexamined below it. See D-2026-34.
        """
        for seq in reversed(self.seqs()):
            try:
                cp = self.read(seq)
                describes(log, cp)
            except CheckpointError:
                continue
            return cp
        return None

    def prune(self, log: EventLog, *, keep: int = DEFAULT_KEEP) -> tuple:
        """Delete old checkpoints, keeping recovery possible. Returns removed.

        WHY RETENTION IS NOT "KEEP THE NEWEST N"

        That is the obvious policy and it is unsafe here, because the newest
        checkpoint is not necessarily a usable one. A checkpoint can parse
        and still describe a log this store no longer has -- that is what
        :meth:`latest_usable` walks backwards for, and it is the case the
        whole design of a file for each position exists to survive.

        So keeping the newest N by NUMBER can delete the only checkpoint
        recovery could actually start from, while carefully preserving
        several that are useless. Retention is therefore defined against
        usability: keep the newest ``keep`` by position AND the newest one
        that verifies against ``log``, whichever is older.

        Refuses ``keep < 1``. A retention policy that can empty the store is
        not a retention policy; it is deletion with a schedule.
        """
        if not isinstance(keep, int) or isinstance(keep, bool) or keep < 1:
            raise CheckpointError(
                f"keep must be an int >= 1, got {keep!r}; a policy that can "
                "empty the store is deletion with a schedule")
        present = self.seqs()
        if len(present) <= keep:
            return ()
        protected = set(present[-keep:])
        usable = self.latest_usable(log)
        if usable is not None:
            # The floor. Everything from here up stays, so recovery can start
            # at the newest usable point no matter how many unusable ones sit
            # above it.
            protected.update(x for x in present if x >= usable.seq)
        else:
            # NOTHING here describes this log. Deleting on that basis would
            # be acting on a conclusion this store cannot support -- the log
            # may be the thing that is wrong -- so refuse rather than tidy.
            raise CheckpointError(
                f"no checkpoint in {self.root} verifies against the log, so "
                "which of them are safe to delete is not a question this can "
                "answer. Refusing to prune: a store that discards evidence "
                "while the log is in doubt is the one arrangement worse than "
                "an oversized store")
        removed = []
        for seq in present:
            if seq in protected:
                continue
            try:
                self._path(seq).unlink()
            except FileNotFoundError:                   # pragma: no cover
                continue
            removed.append(seq)
        return tuple(removed)

    def audit(self, log: EventLog | None = None) -> "CheckpointAudit":
        """Parse every checkpoint and, given ``log``, ask which describe it.

        THREE ANSWERS THAT USED TO BE ONE

        Without a log this answers what it always answered: does every
        checkpoint PARSE? That is a property of the files, and a store full
        of well-formed checkpoints of a log nobody has passes it -- which is
        why it was a parse question named like a health question (R41).

        Given ``log`` it also asks whether each parsed checkpoint DESCRIBES
        this log -- :func:`describes`, the D-2026-34 predicate: the record at
        its offset is the record it names, not merely a record-shaped
        position inside a file of a similar size -- and whether ANY is usable
        (parses and describes). The verdict is one of:

        * ``USABLE`` -- at least one is usable and every one parses. A
          checkpoint that parses and describes another log is listed in
          ``not_describing`` and does not fail the audit by itself: the
          newest one describing a log nobody has any more is the case this
          store keeps older ones for (:meth:`latest_usable`).
        * ``NONE_USABLE`` -- the store holds checkpoints and not one of them
          is usable for this log. A distinct, non-ok verdict, never an empty
          list that reads as health.
        * ``UNPARSEABLE`` -- something is usable, and something else does not
          parse; not ok, as without a log.
        * ``EMPTY`` -- no checkpoints. Nothing is wrong and nothing helps;
          ok, and said so rather than implied.

        It agrees with :meth:`latest_usable` by construction and by test:
        that returns None exactly when the verdict is EMPTY or NONE_USABLE.
        """
        problems: list = []
        not_describing: list = []
        describing: list = []
        classified: list = []
        good = 0
        for seq in self.seqs():
            try:
                cp = self.read(seq)
            except CheckpointError as exc:
                problems.append(f"seq {seq}: {exc}")
                classified.append((seq, CP_CORRUPT))
                continue
            good += 1
            if log is None:
                continue
            try:
                describes(log, cp)
            except CheckpointAheadOfLog as exc:
                not_describing.append(f"seq {seq}: {exc}")
                classified.append((seq, CP_AHEAD_OF_LOG))
            except CheckpointCorrupt as exc:
                not_describing.append(f"seq {seq}: {exc}")
                classified.append((seq, CP_CORRUPT))
            except CheckpointError as exc:
                not_describing.append(f"seq {seq}: {exc}")
                classified.append((seq, CP_FOREIGN_LOG))
            else:
                describing.append(seq)
                classified.append((seq, CP_USABLE))
        if log is None:
            return CheckpointAudit(not problems, good, problems)
        if not self.seqs():
            verdict = AUDIT_EMPTY
        elif not describing:
            verdict = AUDIT_NONE_USABLE
        elif problems:
            verdict = AUDIT_UNPARSEABLE
        else:
            verdict = AUDIT_USABLE
        return CheckpointAudit(verdict in (AUDIT_USABLE, AUDIT_EMPTY), good,
                               problems, verdict=verdict,
                               describing=tuple(describing),
                               not_describing=tuple(not_describing),
                               classified=tuple(classified))


#: :meth:`CheckpointStore.audit` verdicts against a log. Only USABLE and EMPTY
#: are ok.
AUDIT_USABLE = "USABLE"
AUDIT_NONE_USABLE = "NONE_USABLE"
AUDIT_UNPARSEABLE = "UNPARSEABLE"
AUDIT_EMPTY = "EMPTY"

#: What each checkpoint is, against one log, kept apart because recovery
#: and an operator need different things from each: USABLE describes this
#: log; CORRUPT does not parse or was altered; FOREIGN_LOG parses and
#: describes some other log (or another canonical form); AHEAD_OF_LOG names
#: records this log no longer has -- it was truncated or rolled back after
#: the checkpoint, so the checkpoint is stale against it.
CP_USABLE = "USABLE"
CP_CORRUPT = "CORRUPT"
CP_FOREIGN_LOG = "FOREIGN_LOG"
CP_AHEAD_OF_LOG = "AHEAD_OF_LOG"


@dataclass(frozen=True)
class CheckpointAudit:
    ok: bool
    count: int
    problems: list = field(default_factory=list)
    #: Set only when a log was given: one of the AUDIT_* verdicts, the seqs
    #: that describe that log, and why each other parsed one does not.
    verdict: str = ""
    describing: tuple = ()
    not_describing: tuple = ()
    #: ((seq, CP_*), ...) for every checkpoint in the store, newest last.
    classified: tuple = ()
