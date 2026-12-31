"""Adversarial and property tests for the agent authority substrate.

The subsystem under test decides what becomes canonical, so the tests are
written from the attacker's side: every check that could be quietly removed
gets a test that fails when it is. Where a property holds for all inputs
rather than a chosen few, Hypothesis generates the inputs.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT_PATH = Path(ROOT)
sys.path.insert(0, ROOT)

from agent_substrate.audit import AuditIndex  # noqa: E402
from agent_substrate.authority import (  # noqa: E402
    EDGES, INITIAL, TERMINAL, Role, State, TransitionError,
    TransitionRequest, allowed_targets, check,
)
from agent_substrate import events as ev_mod  # noqa: E402
from agent_substrate.canonical import (  # noqa: E402
    CanonicalizationError, assert_digest_stable, canonical_bytes, digest,
    is_digest,
)
from agent_substrate.events import (  # noqa: E402
    _HASHED_FIELDS, ChainBroken, ChainState, EventLog, MalformedEvent,
    require_extends,
)
from agent_substrate.invalidation import (  # noqa: E402
    apply_invalidation, find_cycles, plan_invalidation,
)
from agent_substrate.reconstruct import compare, reconstruct  # noqa: E402
from agent_substrate.store import (  # noqa: E402
    AuthorityStore, ConcurrencyError, StoreError, UnknownRecord,
)

DIG = "b" * 64


# ---------------------------------------------------------------------------
# canonical
# ---------------------------------------------------------------------------

def test_key_order_does_not_change_the_digest():
    assert digest({"a": 1, "b": 2}) == digest({"b": 2, "a": 1})


def test_nan_and_infinity_are_refused_not_serialized():
    """They are not JSON, do not round-trip, and NaN != NaN breaks equality."""
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(CanonicalizationError):
            digest({"x": bad})


def test_non_json_types_are_refused():
    with pytest.raises(CanonicalizationError):
        digest({"x": {1, 2}})


def test_uppercase_digests_are_not_digests():
    """Two spellings of one digest would break set and equality semantics."""
    d = digest({"a": 1})
    assert is_digest(d) and not is_digest(d.upper())


def test_digests_are_stable_across_repeated_serialization():
    assert_digest_stable({"z": [3, 2, 1], "a": {"n": None, "t": True}})


# ---------------------------------------------------------------------------
# event log: the chain must detect every edit
# ---------------------------------------------------------------------------

def _log_with(tmp_path, n=4):
    log = EventLog(tmp_path / "ev.jsonl")
    for i in range(n):
        log.append(actor="a", action="record.create", target=f"r{i}",
                   payload={"record_id": f"r{i}", "kind": "k",
                            "proposer": "a", "i": i})
    return log


def test_a_well_formed_chain_verifies(tmp_path):
    log = _log_with(tmp_path)
    rep = log.verify()
    assert rep.ok and rep.count == 4 and rep.head_seq == 3


def test_tampering_with_a_payload_is_detected(tmp_path):
    log = _log_with(tmp_path)
    lines = log.path.read_text().splitlines()
    rec = json.loads(lines[1])
    rec["payload"]["i"] = 999            # edit content, leave hash alone
    lines[1] = json.dumps(rec, sort_keys=True, separators=(",", ":"))
    log.path.write_text("\n".join(lines) + "\n")
    rep = log.verify()
    assert not rep.ok
    assert any("was altered" in p for p in rep.problems), rep.problems


def test_deleting_a_middle_record_breaks_the_chain(tmp_path):
    log = _log_with(tmp_path)
    lines = log.path.read_text().splitlines()
    del lines[1]
    log.path.write_text("\n".join(lines) + "\n")
    rep = log.verify()
    assert not rep.ok
    assert any("does not link" in p or "sequence" in p for p in rep.problems)


def test_reordering_records_is_detected(tmp_path):
    log = _log_with(tmp_path)
    lines = log.path.read_text().splitlines()
    lines[1], lines[2] = lines[2], lines[1]
    log.path.write_text("\n".join(lines) + "\n")
    assert not log.verify().ok


def test_truncation_is_caught_by_the_independent_witness(tmp_path):
    """A prefix of a valid chain is itself a valid chain.

    This is the one attack the chain cannot see on its own, which is why the
    head is witnessed separately. Without the witness this test would pass a
    truncated log.
    """
    log = _log_with(tmp_path)
    lines = log.path.read_text().splitlines()
    log.path.write_text("\n".join(lines[:2]) + "\n")
    rep = log.verify()
    assert not rep.ok
    assert any("TRUNCATED" in p for p in rep.problems), rep.problems
    # And without the witness the truncation is genuinely invisible:
    assert log.verify(use_witness=False).ok


def test_a_forked_head_is_detected(tmp_path):
    log = _log_with(tmp_path)
    rep = log.verify()
    forged = ChainState(seq=rep.head_seq, head_hash="c" * 64)
    assert any("FORKED" in p
               for p in log.verify(expected_head=forged).problems)


def _written_again(log, n: int) -> None:
    """Another history of ``n`` records in the log's file, every link of it
    whole, and the head that was kept of the first left as it was."""
    kept = log.head_path.read_bytes()
    log.path.unlink()
    log.head_path.unlink()
    other = EventLog(log.path)
    for i in range(n):
        other.append(actor="mallory", action="record.create", target=f"m{i}",
                     payload={"record_id": f"m{i}", "proposer": "mallory",
                              "kind": "note"})
    log.head_path.write_bytes(kept)


@pytest.mark.parametrize("n", [3, 4, 7])
def test_a_history_rewritten_and_made_longer_is_not_the_one_witnessed(
        tmp_path, n):
    """AUD-298. The kept head was compared with the log only where the log
    ended at it. A history rewritten from its first record and made one
    longer was a witness that lags, a note, and its verification clean."""
    log = _log_with(tmp_path, n=3)
    assert log.head().seq == 2
    _written_again(log, n)
    again = EventLog(log.path)
    rep = again.verify()
    assert not rep.ok
    assert any(p.startswith("FORKED") and "(2)" in p for p in rep.problems), \
        rep.problems
    with pytest.raises(ChainBroken, match="FORKED"):
        again.append(actor="a", action="record.create", target="x",
                     payload={"record_id": "x", "proposer": "a"})
    # and only the witness can say so
    assert again.verify(use_witness=False).ok


def test_a_witness_that_lags_is_a_note_where_the_record_is_its_own(tmp_path):
    """CONTROL: what a crash between the append and the witness leaves."""
    log = _log_with(tmp_path, n=3)
    kept = log.head_path.read_bytes()
    log.append(actor="a", action="record.create", target="late",
               payload={"record_id": "late", "proposer": "a"})
    log.head_path.write_bytes(kept)
    rep = EventLog(log.path).verify()
    assert rep.ok, rep.problems
    assert any("behind the log (2 < 3)" in n and "not compared" not in n
               for n in rep.notes), rep.notes


def test_an_anchored_read_compares_the_witness_where_it_read(tmp_path):
    """From the anchor on it asks what the whole read asks, and of a witness
    older than its anchor it says that it did not."""
    log = _log_with(tmp_path, n=5)
    kept = log.head()
    lagging = ChainState(seq=3, head_hash="c" * 64)
    log._write_head(lagging)
    for seq in (1, 2, 3):
        rep = EventLog(log.path).verify_from(log.anchor_at(seq))
        assert any(p.startswith("FORKED") for p in rep.problems), (seq, rep)
    rep = EventLog(log.path).verify_from(log.anchor_at(4))
    assert rep.ok and any("not compared" in n for n in rep.notes), rep
    log._write_head(kept)
    rep = EventLog(log.path).verify_from(log.anchor_at(4))
    assert rep.ok and not rep.notes, rep


def test_unhashed_extra_fields_are_refused(tmp_path):
    """An extra field is not covered by the hash, so it is unverified content."""
    log = _log_with(tmp_path, n=1)
    rec = json.loads(log.path.read_text().splitlines()[0])
    rec["smuggled"] = "not covered by the digest"
    log.path.write_text(json.dumps(rec, sort_keys=True) + "\n")
    assert not log.verify().ok


# The line, not only the record (AUD-005). The hash covers the PARSED record,
# so a reader that stopped at the hash accepted every other encoding of the
# same record -- and the bytes on disk could then say what no check read.

def _encodings_of(line: bytes) -> dict:
    """Other bytes that parse to the record ``line`` holds."""
    rec = json.loads(line)
    canon = json.dumps(rec, sort_keys=True, separators=(",", ":"))
    return {
        "spaces": json.dumps(rec, sort_keys=True),
        "key order": json.dumps(dict(reversed(list(rec.items()))),
                                separators=(",", ":")),
        # json keeps the LAST value, which is the true one, so the hash
        # matches; a first-wins parser shows the injected one instead.
        "a key given twice": canon.replace("{", '{"actor":"mallory",', 1),
        "an escape for a plain letter": canon.replace(
            '"actor":"a"', '"actor":"\\u0061"', 1),
        "a CR before the newline": canon + "\r",
    }


@pytest.mark.parametrize("how", sorted(_encodings_of(
    b'{"actor":"a","x":1}')))
def test_a_record_is_its_canonical_bytes_and_no_other(tmp_path, how):
    log = _log_with(tmp_path)
    anchor = log.anchor_at(0)
    lines = log.path.read_bytes().split(b"\n")
    lines[1] = _encodings_of(lines[1])[how].encode()
    log.path.write_bytes(b"\n".join(lines))

    assert json.loads(lines[1].decode())["actor"] == "a"   # the same record
    rep = EventLog(log.path).verify()
    assert not rep.ok, f"{how}: a re-encoded record verified"
    assert any("canonical encoding" in p for p in rep.problems), rep.problems
    with pytest.raises(MalformedEvent, match="canonical encoding"):
        EventLog(log.path).verify_from(anchor)


def test_the_canonical_bytes_of_the_same_record_still_verify(tmp_path):
    """The control: rewriting a record AS its canonical bytes is no change."""
    log = _log_with(tmp_path)
    anchor = log.anchor_at(0)
    lines = log.path.read_bytes().split(b"\n")
    rec = json.loads(lines[1])
    lines[1] = json.dumps(rec, sort_keys=True, ensure_ascii=True,
                          separators=(",", ":")).encode()
    log.path.write_bytes(b"\n".join(lines))
    assert EventLog(log.path).verify().ok
    assert EventLog(log.path).verify_from(anchor).ok


def test_every_reader_frames_records_at_a_newline_and_nowhere_else(tmp_path):
    """The whole-chain reader split at a CR too; the anchored readers did not.

    A CR in place of the first newline verified in full -- read as two
    records -- while anchor_at() raised a bare JSON error on the same bytes.
    """
    log = _log_with(tmp_path)
    raw = log.path.read_bytes()
    i = raw.index(b"\n")
    log.path.write_bytes(raw[:i] + b"\r" + raw[i + 1:])
    assert not EventLog(log.path).verify().ok
    with pytest.raises(MalformedEvent):
        EventLog(log.path).anchor_at(1)


def test_the_event_append_returns_is_the_event_a_replay_reads(tmp_path):
    """AUD-008. A projection folds its own append from the Event append()
    returns; a replay folds what the log parses to. The two hashed alike and
    differed as values -- a tuple came back a list, an int key a string --
    so a writer's own projection held what no replay of the log held."""
    log = EventLog(tmp_path / "ev.jsonl")
    written = log.append(actor="a", action="probe", target="t",
                         payload={"deps": ("x", "y"), "m": {1: "one"}})
    (replayed,) = EventLog(log.path).read_verified()[1]
    assert written.hash == replayed.hash
    assert written.payload == replayed.payload == {
        "deps": ["x", "y"], "m": {"1": "one"}}


_GOOD = dict(actor="alice", action="record.create", target="r1",
             payload={"record_id": "r1", "kind": "k", "proposer": "alice"})


@pytest.mark.parametrize("field, value", [
    ("actor", ["alice"]), ("actor", 7), ("actor", None),
    ("action", ["record.create"]), ("action", 7), ("action", None),
    ("target", ["r1"]), ("target", 7), ("target", None),
    ("target", {"id": "r1"}),
    ("event_id", 7), ("event_id", ["e"]),
    ("wall_time", "now"), ("wall_time", True), ("wall_time", [1.0]),
])
def test_the_writer_refuses_what_its_own_reader_would(tmp_path, field, value):
    """AUD-051. What a line is has one statement, and the writer did not ask
    it. A field of the wrong kind was encoded, hashed and written; the
    record was durable, no reader would read it, and from then on every
    read of the log failed and every append was refused."""
    log = EventLog(tmp_path / "ev.jsonl")
    log.append(actor="alice", action="record.create", target="r0",
               payload={"record_id": "r0", "kind": "k", "proposer": "alice"})
    before = log.path.read_bytes()
    signed: list = []
    with pytest.raises(MalformedEvent,
                       match=f"refusing to write this event: field "
                             f"'{field}' is"):
        log.append(**dict(_GOOD, **{field: value}),
                   before_write=signed.append)
    assert log.path.read_bytes() == before, "nothing was written"
    assert signed == [], "and nothing was signed for it"
    assert EventLog(log.path).verify().ok
    assert log.append(**_GOOD).seq == 1, "and the log goes on"


def test_a_writer_of_the_package_cannot_end_the_log_with_a_bad_id(tmp_path):
    """The same, reached through a module: the capability ledger wrote its
    root record under whatever it was given, and the log no longer read."""
    from agent_substrate.capability import CapabilityLedger
    log = EventLog(tmp_path / "ev.jsonl")
    log.append(**_GOOD)
    for actor in (7, ["owner"], None):
        with pytest.raises(MalformedEvent, match="refusing to write"):
            CapabilityLedger(EventLog(log.path)).load().anoint(actor=actor)
        assert EventLog(log.path).verify().ok
    assert CapabilityLedger(EventLog(log.path)).load().anoint(
        actor="owner") == "owner"


def test_a_record_over_the_size_bound_is_refused_by_writer_and_reader(
        tmp_path):
    """The bound on a record's size had no test on either side."""
    log = EventLog(tmp_path / "ev.jsonl")
    log.append(**_GOOD)
    before = log.path.read_bytes()
    big = {"text": "x" * ev_mod.MAX_EVENT_BYTES}
    with pytest.raises(MalformedEvent, match="event is .* bytes, above the"):
        log.append(actor="alice", action="note.fixture", target="big",
                   payload=big)
    assert log.path.read_bytes() == before
    # the same record, hashed and chained by a holder of the file
    prev = json.loads(before.splitlines()[-1])
    body = {"seq": 1, "event_id": "forged", "wall_time": 2.0,
            "actor": "alice", "action": "note.fixture", "target": "big",
            "payload": big, "prev_hash": prev["hash"],
            "canonical_form_version": ev_mod.CANONICAL_FORM_VERSION}
    with log.path.open("ab") as fh:
        fh.write(canonical_bytes(dict(body, hash=digest(body))) + b"\n")
    for f in log.path.parent.glob(log.path.name + ".*"):
        f.unlink()
    report = EventLog(log.path).verify()
    assert not report.ok and "exceeds the" in report.problems[0]
    with pytest.raises(MalformedEvent, match="exceeds the"):
        EventLog(log.path).read_verified_from(ev_mod.Anchor(
            seq=0, head_hash=prev["hash"], record_offset=0,
            next_offset=len(before)))


def test_a_partial_trailing_line_is_reported_as_truncation(tmp_path):
    """The expected crash signature: killed mid-append."""
    log = _log_with(tmp_path)
    with log.path.open("a") as fh:
        fh.write('{"seq": 4, "event_id": "hal')
    rep = log.verify()
    assert not rep.ok
    assert any("truncated mid-append" in p or "unparseable" in p
               for p in rep.problems)


def test_appending_to_a_broken_chain_is_refused(tmp_path):
    """Extending damage would make the break harder to locate."""
    log = _log_with(tmp_path)
    lines = log.path.read_text().splitlines()
    del lines[1]
    log.path.write_text("\n".join(lines) + "\n")
    with pytest.raises(ChainBroken):
        log.append(actor="a", action="record.create", target="x", payload={})


def test_wall_clock_going_backwards_is_noted_not_fatal(tmp_path):
    """Clocks legitimately move backwards; ordering uses seq."""
    log = EventLog(tmp_path / "ev.jsonl")
    log.append(actor="a", action="record.create", target="r0",
               payload={"record_id": "r0", "kind": "k", "proposer": "a"},
               wall_time=1000.0)
    log.append(actor="a", action="record.create", target="r1",
               payload={"record_id": "r1", "kind": "k", "proposer": "a"},
               wall_time=500.0)
    rep = log.verify()
    assert rep.ok, rep.problems
    assert any("backwards" in n for n in rep.notes)


# ---------------------------------------------------------------------------
# authority: the invariants, proved over the whole graph
# ---------------------------------------------------------------------------

def test_I1_promoted_is_reachable_only_from_verified():
    into = [e.src for e in EDGES if e.dst is State.PROMOTED]
    assert into == [State.VERIFIED], into


def test_I2_terminal_states_have_no_outgoing_edges():
    for term in TERMINAL:
        assert allowed_targets(term) == frozenset(), term


def test_I3_stale_cannot_reach_promoted_without_reverification():
    """No direct edge, and every path must pass through VERIFIED."""
    assert State.PROMOTED not in allowed_targets(State.STALE)
    # Exhaustive: enumerate all simple paths STALE -> PROMOTED.
    paths, stack = [], [(State.STALE, [State.STALE])]
    while stack:
        node, path = stack.pop()
        for nxt in allowed_targets(node):
            if nxt in path:
                continue
            if nxt is State.PROMOTED:
                paths.append(path + [nxt])
            else:
                stack.append((nxt, path + [nxt]))
    assert paths, "expected at least one recovery path to exist"
    for p in paths:
        assert State.VERIFIED in p, f"path bypasses verification: {p}"


# I3's "fresh evidence" (AUD-004). Both readers judge an edge on the record's
# evidence merged with the transition's, so the report a record went STALE
# with satisfied UNDER_REVIEW -> VERIFIED again, and the record was
# re-verified and re-promoted on nothing new. Both readers agreed, so
# nothing flagged it.
FRESH = digest({"report": "made after the record went stale"})


def test_I3_the_gate_refuses_a_report_the_record_already_carried():
    req = dict(record_id="r1", src=State.UNDER_REVIEW, dst=State.VERIFIED,
               actor="bob", role=Role.VERIFIER, proposer="alice",
               evidence={"verification_report": DIG})
    with pytest.raises(TransitionError, match="fresh evidence"):
        check(TransitionRequest(**req,
                                prior_evidence={"verification_report": DIG}))
    check(TransitionRequest(**req))              # the control: nothing prior


def _gone_stale(tmp_path):
    s = _store(tmp_path)
    _promote(s, "r1")
    s.transition(record_id="r1", dst=State.STALE, actor="system",
                 role=Role.SYSTEM, evidence={"invalidated_by": DIG})
    s.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="bob",
                 role=Role.VERIFIER)
    return s


@pytest.mark.parametrize("evidence", [{}, {"verification_report": DIG}],
                         ids=["inherited", "cited-again"])
def test_I3_back_from_stale_needs_a_report_it_did_not_carry(tmp_path,
                                                            evidence):
    s = _gone_stale(tmp_path)
    with pytest.raises(TransitionError, match="fresh evidence"):
        s.transition(record_id="r1", dst=State.VERIFIED, actor="bob",
                     role=Role.VERIFIER, evidence=evidence)
    assert s.get("r1").state is State.UNDER_REVIEW


def test_I3_back_from_stale_on_a_new_report_is_verified(tmp_path):
    """The control: the route back exists, through a fresh verification."""
    s = _gone_stale(tmp_path)
    s.transition(record_id="r1", dst=State.VERIFIED, actor="bob",
                 role=Role.VERIFIER, evidence={"verification_report": FRESH})
    assert s.get("r1").state is State.VERIFIED


def test_I3_a_first_verification_does_not_rest_on_the_proposer_s_report(
        tmp_path):
    """The same rule, the first time round: a report the proposer attached
    at creation is not a verification the verifier made."""
    s = _store(tmp_path)
    s.create(record_id="r1", kind="claim", proposer="alice",
             evidence={"verification_report": DIG})
    s.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="bob",
                 role=Role.VERIFIER)
    with pytest.raises(TransitionError, match="fresh evidence"):
        s.transition(record_id="r1", dst=State.VERIFIED, actor="bob",
                     role=Role.VERIFIER)
    s.transition(record_id="r1", dst=State.VERIFIED, actor="bob",
                 role=Role.VERIFIER, evidence={"verification_report": FRESH})


def test_I3_a_stale_report_written_past_the_gate_is_refused_on_replay(
        tmp_path):
    """Both readers, for a log written by something other than the store."""
    s = _gone_stale(tmp_path)
    s.log.append(actor="bob", action="record.transition", target="r1",
                 payload={"record_id": "r1", "src": "UNDER_REVIEW",
                          "dst": "VERIFIED", "role": "VERIFIER",
                          "evidence": {}, "policy_id": "p1"})
    with pytest.raises(StoreError, match="fresh evidence"):
        AuthorityStore(EventLog(s.log.path)).load()
    recon = reconstruct(EventLog(s.log.path))
    assert any("fresh evidence" in u for u in recon.unauthorized), (
        recon.unauthorized)
    assert recon.records["r1"]["state"] == "UNDER_REVIEW"


# I6: what a record cites is its proposer's (AUD-309). The evidence of a move
# is laid over the record's, and nothing asked what it changed there. A
# reviewer put another digest under the proposer's key and verified that, and
# the record was PROMOTED as the claim of somebody who had never seen it. The
# parties were distinct, and both readers agreed.
CITED, OTHER = digest({"claim": "the proposer's"}), digest({"claim": "other"})
_WALK = [("UNDER_REVIEW", "bob", "VERIFIER", {}),
         ("VERIFIED", "bob", "VERIFIER", {"verification_report": FRESH}),
         ("PROMOTED", "carol", "PROMOTER", {"policy_id": "p1"}),
         ("STALE", "system", "SYSTEM", {"invalidated_by": DIG}),
         ("SUPERSEDED", "carol", "PROMOTER", {"superseded_by": DIG}),
         ("REVOKED", "carol", "PROMOTER", {"revocation_reason": DIG})]


def _step(s, n: int, **also):
    dst, actor, role, evidence = _WALK[n]
    return s.transition(record_id="r1", dst=State(dst), actor=actor,
                        role=Role(role), evidence={**evidence, **also},
                        policy_id="p1" if dst == "PROMOTED" else None)


def _cited(tmp_path, n: int):
    """A record that cites ``CITED``, through the first ``n`` moves."""
    s = _store(tmp_path)
    s.create(record_id="r1", kind="claim", proposer="alice",
             evidence={"result": CITED})
    for k in range(n):
        _step(s, k)
    return s


@pytest.mark.parametrize("n, also", [
    *[(n, {"result": OTHER}) for n in range(len(_WALK))],
    *[(n, {"another_result": OTHER}) for n in range(len(_WALK))],
    (2, {"verification_report": OTHER}),
], ids=lambda x: _WALK[x][0] if isinstance(x, int) else next(iter(x)))
def test_I6_a_move_changes_nothing_that_the_record_cites(tmp_path, n, also):
    s = _cited(tmp_path, n)
    with pytest.raises(TransitionError, match="brings evidence"):
        _step(s, n, **also)
    src, (dst, actor, role, evidence) = s.get("r1").state.value, _WALK[n]
    s.log.append(actor=actor, action="record.transition", target="r1",
                 payload={"record_id": "r1", "src": src, "dst": dst,
                          "role": role, "evidence": {**evidence, **also},
                          "policy_id": "p1"})
    with pytest.raises(StoreError, match="brings evidence"):
        AuthorityStore(EventLog(s.log.path)).load()
    recon = reconstruct(EventLog(s.log.path))
    (key,) = also
    assert any("would be refused today: I6" in u and repr(key) in u
               for u in recon.unauthorized), recon.unauthorized
    assert recon.records["r1"]["state"] == src
    gaps = AuditIndex.from_log(EventLog(s.log.path)).explain_record("r1").gaps
    assert any("brings evidence" in g and key in g and actor in g
               for g in gaps), gaps


def test_I6_a_move_may_say_again_what_is_cited_and_carry_a_note(tmp_path):
    """CONTROL: every move of the walk, with the record's own evidence
    repeated and a note in words beside its own."""
    s = _cited(tmp_path, 0)
    for n in range(len(_WALK)):
        _step(s, n, result=CITED, note="as read on Tuesday")
    assert s.get("r1").evidence["result"] == CITED
    assert compare(s, reconstruct(EventLog(s.log.path))) == ()
    gaps = AuditIndex.from_log(EventLog(s.log.path)).explain_record("r1").gaps
    assert not any("brings evidence" in g for g in gaps), gaps


def test_I6_a_verification_that_failed_brings_its_report(tmp_path):
    """CONTROL: what a rejection is made on is a reason, and the report."""
    s = _cited(tmp_path, 1)
    s.transition(record_id="r1", dst=State.REJECTED, actor="bob",
                 role=Role.VERIFIER, evidence={"rejection_reason": DIG,
                                               "verification_report": FRESH})
    assert s.get("r1").state is State.REJECTED
    assert compare(s, reconstruct(EventLog(s.log.path))) == ()


def _transition_requests_without_prior(source: str) -> list:
    """Lines building a TransitionRequest that do not say what the record
    carried before it."""
    import ast
    return [node.lineno for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call)
            and getattr(node.func, "id", None) == "TransitionRequest"
            and not any(k.arg == "prior_evidence" for k in node.keywords)]


def test_every_production_transition_request_says_what_was_there_before():
    """A request built without it is judged as if the record carried
    nothing, which is the first verification's case and no other."""
    found = {}
    for path in sorted((ROOT_PATH / "agent_substrate").glob("*.py")):
        lines = _transition_requests_without_prior(
            path.read_text(encoding="utf-8"))
        if lines:
            found[path.name] = lines
    assert found == {}, found
    assert _transition_requests_without_prior(
        "TransitionRequest(record_id='x')\n") == [1]      # the control


def test_I4_the_proposer_cannot_verify_their_own_record():
    with pytest.raises(TransitionError, match="I4"):
        check(TransitionRequest("r", State.UNDER_REVIEW, State.VERIFIED,
                                "alice", Role.VERIFIER,
                                {"verification_report": DIG},
                                proposer="alice"))


def test_I4_refuses_when_the_proposer_is_unknown():
    """Absent knowledge, refuse -- do not assume separation of duties held."""
    with pytest.raises(TransitionError, match="I4"):
        check(TransitionRequest("r", State.UNDER_REVIEW, State.VERIFIED,
                                "bob", Role.VERIFIER,
                                {"verification_report": DIG}, proposer=None))


def test_I5_promotion_requires_an_explicit_policy_identity():
    with pytest.raises(TransitionError, match="I5"):
        check(TransitionRequest("r", State.VERIFIED, State.PROMOTED, "carol",
                                Role.PROMOTER,
                                {"verification_report": DIG,
                                 "policy_id": "p1"},
                                proposer="alice", policy_id=None))


@pytest.mark.parametrize("named", ["", None, 7, ["p1"]], ids=repr)
def test_I5_a_policy_is_named_by_a_text(named):
    with pytest.raises(TransitionError, match="I5: policy_id must be a non"):
        check(TransitionRequest("r", State.VERIFIED, State.PROMOTED, "carol",
                                Role.PROMOTER,
                                {"verification_report": DIG,
                                 "policy_id": named},
                                proposer="alice", policy_id="p1"))


def test_I6_evidence_must_be_a_content_digest():
    with pytest.raises(TransitionError, match="I6"):
        check(TransitionRequest("r", State.UNDER_REVIEW, State.VERIFIED, "bob",
                                Role.VERIFIER,
                                {"verification_report": "see the report"},
                                proposer="alice"))


def test_the_system_role_can_never_promote():
    """Automatic machinery must not be able to make something canonical."""
    for e in EDGES:
        if e.dst is State.PROMOTED:
            assert Role.SYSTEM not in e.roles


def test_every_edge_is_reachable_from_the_initial_state():
    """A rule nothing can ever trigger is dead policy pretending to be live."""
    reachable, stack = {INITIAL}, [INITIAL]
    while stack:
        for nxt in allowed_targets(stack.pop()):
            if nxt not in reachable:
                reachable.add(nxt)
                stack.append(nxt)
    unreachable = {e.src for e in EDGES} - reachable
    assert not unreachable, f"unreachable edge sources: {unreachable}"


def test_no_edge_has_an_empty_role_set():
    for e in EDGES:
        assert e.roles, f"{e.src}->{e.dst} can never be triggered"


# ---------------------------------------------------------------------------
# store
# ---------------------------------------------------------------------------

def _store(tmp_path):
    return AuthorityStore(EventLog(tmp_path / "ev.jsonl")).load()


def _promote(s, rid, deps=()):
    s.create(record_id=rid, kind="result", proposer="alice", policy_id="p1",
             depends_on=deps)
    s.transition(record_id=rid, dst=State.UNDER_REVIEW, actor="bob",
                 role=Role.VERIFIER)
    s.transition(record_id=rid, dst=State.VERIFIED, actor="bob",
                 role=Role.VERIFIER, evidence={"verification_report": DIG})
    return s.transition(record_id=rid, dst=State.PROMOTED, actor="carol",
                        role=Role.PROMOTER, evidence={"policy_id": "p1"},
                        policy_id="p1")


def test_a_full_promotion_cycle_becomes_canonical(tmp_path):
    s = _store(tmp_path)
    assert _promote(s, "r1").state is State.PROMOTED
    assert sorted(s.canonical()) == ["r1"]


def test_stale_revision_is_refused(tmp_path):
    s = _store(tmp_path)
    _promote(s, "r1")
    with pytest.raises(ConcurrencyError):
        s.transition(record_id="r1", dst=State.REVOKED, actor="carol",
                     role=Role.PROMOTER,
                     evidence={"revocation_reason": DIG}, expected_revision=1)


def test_idempotency_key_prevents_double_application(tmp_path):
    s = _store(tmp_path)
    _promote(s, "r1")
    before = s.get("r1").revision
    for _ in range(3):
        s.transition(record_id="r1", dst=State.REVOKED, actor="carol",
                     role=Role.PROMOTER,
                     evidence={"revocation_reason": DIG},
                     idempotency_key="revoke-once")
    assert s.get("r1").revision == before + 1


def test_evidence_must_be_a_digest_at_creation(tmp_path):
    s = _store(tmp_path)
    with pytest.raises(StoreError, match="digest"):
        s.create(record_id="r1", kind="k", proposer="a",
                 evidence={"report": "prose"})


def test_a_record_cannot_depend_on_something_unrecorded(tmp_path):
    s = _store(tmp_path)
    with pytest.raises(StoreError, match="does not exist"):
        s.create(record_id="r1", kind="k", proposer="a",
                 depends_on=("ghost",))


def test_an_unknown_action_refuses_to_project(tmp_path):
    """Silently skipping would let a newer writer add events we drop."""
    log = EventLog(tmp_path / "ev.jsonl")
    log.append(actor="x", action="record.invent", target="r",
               payload={"record_id": "r"})
    with pytest.raises(StoreError, match="unknown action"):
        AuthorityStore(log).load()


def test_the_store_refuses_to_load_a_broken_log(tmp_path):
    s = _store(tmp_path)
    _promote(s, "r1")
    lines = s.log.path.read_text().splitlines()
    del lines[1]
    s.log.path.write_text("\n".join(lines) + "\n")
    with pytest.raises(ChainBroken):
        AuthorityStore(s.log).load()


# ---------------------------------------------------------------------------
# invalidation
# ---------------------------------------------------------------------------

def test_invalidation_runs_against_an_evidence_backed_store(tmp_path):
    """REGRESSION. The cascade cited a digest it never stored.

    Every other test in this section builds a store with NO evidence store
    attached, so ``authority.check`` has no resolver and never asks whether
    the cited ``invalidated_by`` digest names anything. Attach one -- which is
    what the governed path does -- and the citation is checked. It did not
    resolve, so the cascade raised on its first transition and dependency
    invalidation was unavailable in the only configuration where evidence
    means anything.

    The failure mode was silent and severe: a record whose foundation had been
    withdrawn could never be marked STALE, leaving canonical authority resting
    on a withdrawn input with no way to correct it.
    """
    from agent_substrate.evidence import EvidenceStore

    ev = EvidenceStore(tmp_path / "blobs")
    report = ev.put(b"verification report")
    s = AuthorityStore(EventLog(tmp_path / "ev.jsonl"), evidence=ev).load()

    def promote(rid, deps=()):
        s.create(record_id=rid, kind="result", proposer="alice",
                 policy_id="p1", depends_on=deps)
        s.transition(record_id=rid, dst=State.UNDER_REVIEW, actor="bob",
                     role=Role.VERIFIER)
        s.transition(record_id=rid, dst=State.VERIFIED, actor="bob",
                     role=Role.VERIFIER,
                     evidence={"verification_report": report})
        s.transition(record_id=rid, dst=State.PROMOTED, actor="carol",
                     role=Role.PROMOTER,
                     evidence={"verification_report": report,
                               "policy_id": "p1"}, policy_id="p1")

    promote("param")
    promote("result", ("param",))
    apply_invalidation(s, "param", reason="bound changed")

    assert s.get("result").state is State.STALE
    # And the citation it wrote is real: the digest resolves to stored bytes.
    cited = s.get("result").evidence["invalidated_by"]
    assert ev.contains(cited), (
        "the cascade cited a digest that resolves to nothing; a name that "
        "resolves to nothing is an assertion, not evidence")


def test_invalidation_is_transitive_not_just_immediate_children(tmp_path):
    """The classic bug: marking only direct dependents."""
    s = _store(tmp_path)
    _promote(s, "param")
    _promote(s, "result", ("param",))
    _promote(s, "summary", ("result",))
    _promote(s, "report", ("summary",))
    plan = plan_invalidation(s.all_records(), "param")
    assert plan.affected == ("result", "summary", "report")
    apply_invalidation(s, "param", reason="bound changed")
    assert sorted(s.canonical()) == ["param"]


class _Meanwhile:
    """A second writer's store on the log of ``store``, which acts once,
    right before the first record is moved."""

    def __init__(self, store, act):
        self.other = AuthorityStore(EventLog(store.log.path)).load()
        self.was, self.act = store.transition, act
        store.transition = self

    def __call__(self, **kw):
        act, self.act = self.act, None
        if act is not None:
            act(self.other)
        return self.was(**kw)


def _revoke(rid):
    return lambda s: s.transition(
        record_id=rid, dst=State.REVOKED, actor="carol", role=Role.PROMOTER,
        evidence={"revocation_reason": DIG})


def test_an_invalidation_goes_on_past_a_record_moved_meanwhile(tmp_path):
    """AUD-280. The move of a record that another writer had revoked since
    the plan was made was refused, and the plan ended there: every record
    after it stayed canonical on the same dead input."""
    s = _store(tmp_path)
    _promote(s, "param")
    _promote(s, "first", ("param",))
    _promote(s, "second", ("param",))
    _promote(s, "third", ("first",))
    _Meanwhile(s, _revoke("first"))
    plan = apply_invalidation(s, "param", reason="bound changed")
    assert plan.affected == ("second", "third")
    assert plan.skipped == {"first": "REVOKED"}
    assert plan.explain("third") == "param -> first -> third"
    assert {r: s.get(r).state for r in ("first", "second", "third")} == {
        "first": State.REVOKED, "second": State.STALE, "third": State.STALE}
    assert compare(s, reconstruct(s.log)) == ()


def test_an_invalidation_takes_in_what_came_to_rest_on_it_meanwhile(
        tmp_path):
    """AUD-280. A record that another writer promoted on the origin, or on
    what rests on it, after the plan was made was in no plan."""
    s = _store(tmp_path)
    _promote(s, "param")
    _promote(s, "first", ("param",))
    s.create(record_id="draft", kind="result", proposer="alice",
             policy_id="p1", depends_on=("param",))

    def other(o):
        _promote(o, "late", ("param",))
        _promote(o, "later", ("late",))
        o.transition(record_id="draft", dst=State.UNDER_REVIEW, actor="bob",
                     role=Role.VERIFIER)
        o.transition(record_id="draft", dst=State.VERIFIED, actor="bob",
                     role=Role.VERIFIER,
                     evidence={"verification_report": DIG})
    _Meanwhile(s, other)
    plan = apply_invalidation(s, "param", reason="bound changed")
    assert plan.affected == ("first", "draft", "late", "later")
    assert plan.skipped == {}
    assert plan.explain("later") == "param -> late -> later"
    assert sorted(s.canonical()) == ["param"]
    assert {s.get(r).state for r in plan.affected} == {State.STALE}


def test_an_invalidation_refused_for_another_reason_says_so(tmp_path):
    """Only a record that cannot go stale any more is passed over."""
    from agent_substrate.invalidation import apply_plan
    s = _store(tmp_path)
    _promote(s, "param")
    _promote(s, "first", ("param",))
    plan = plan_invalidation(s.all_records(), "param")
    was = s.transition

    def refused(**kw):
        raise TransitionError("the registry does not grant it")
    s.transition = refused
    with pytest.raises(TransitionError, match="does not grant it"):
        apply_plan(s, plan, reason="bound changed")
    s.transition = was
    assert s.get("first").state is State.PROMOTED


def test_a_record_verified_again_meanwhile_does_not_keep_it_from_ending(
        tmp_path):
    """Each record is moved once. A writer who verifies one again as often
    as it goes stale is the next invalidation's to answer (AUD-213)."""
    s = _store(tmp_path)
    _promote(s, "param")
    _promote(s, "first", ("param",))
    other = AuthorityStore(EventLog(s.log.path)).load()
    was, moves = s.catch_up, []

    def catch_up(**kw):
        got = was(**kw)
        if s.get("first").state is State.STALE:
            moves.append(1)
            assert len(moves) < 5, "it does not end"
            other.transition(record_id="first", dst=State.UNDER_REVIEW,
                             actor="bob", role=Role.VERIFIER)
            other.transition(record_id="first", dst=State.VERIFIED,
                             actor="bob", role=Role.VERIFIER, evidence={
                                 "verification_report": digest("again")})
            got = was(**kw)
        return got
    s.catch_up = catch_up
    plan = apply_invalidation(s, "param", reason="bound changed")
    assert plan.affected == ("first",) and moves == [1]
    s.catch_up = was
    assert s.get("first").state is State.VERIFIED
    assert apply_invalidation(s, "param", reason="again").affected == (
        "first",)


def test_invalidation_explains_why(tmp_path):
    s = _store(tmp_path)
    _promote(s, "a")
    _promote(s, "b", ("a",))
    _promote(s, "c", ("b",))
    plan = plan_invalidation(s.all_records(), "a")
    assert plan.explain("c") == "a -> b -> c"


def test_terminal_records_are_skipped_but_traversed_through(tmp_path):
    """A revoked record still conducts invalidation to its dependents."""
    s = _store(tmp_path)
    _promote(s, "a")
    _promote(s, "b", ("a",))
    _promote(s, "c", ("b",))
    s.transition(record_id="b", dst=State.REVOKED, actor="carol",
                 role=Role.PROMOTER, evidence={"revocation_reason": DIG})
    plan = plan_invalidation(s.all_records(), "a")
    assert "b" in plan.skipped and "c" in plan.affected


def test_dependency_cycles_are_reported_not_fatal(tmp_path):
    s = _store(tmp_path)
    _promote(s, "a")
    _promote(s, "b", ("a",))
    s.add_dependency(record_id="a", depends_on=("b",))
    assert find_cycles(s.all_records())
    plan_invalidation(s.all_records(), "a")      # must not hang or raise


def test_a_record_reached_by_two_paths_is_no_cycle(tmp_path):
    """AUD-281. Of a record that two of the origin's dependents rest on, or
    that rests on both, the plan said that the graph loops."""
    s = _store(tmp_path)
    _promote(s, "a")
    _promote(s, "b", ("a",))
    _promote(s, "c", ("a",))
    _promote(s, "d", ("b", "c"))
    plan = plan_invalidation(s.all_records(), "a")
    assert plan.affected == ("b", "c", "d") and plan.cycles == ()
    # and one that does loop is told by the plan too, whichever two paths
    # the walk came by: b and c are each reached from a, not one another
    s.add_dependency(record_id="b", depends_on=("c",))
    s.add_dependency(record_id="c", depends_on=("b",))
    plan = plan_invalidation(s.all_records(), "a")
    assert plan.cycles == (("b", "c", "b"),) == find_cycles(s.all_records())
    assert plan_invalidation(s.all_records(), "d").cycles == ()


def test_unverified_dependents_are_not_marked_stale(tmp_path):
    """Regression: Hypothesis found the plan proposing an impossible edge.

    An earlier version kept its own list of non-invalidatable states and had
    it wrong -- PROPOSED and UNDER_REVIEW were planned for invalidation, but
    the transition table has no edge from either into STALE, so applying the
    plan raised TransitionError.

    The semantics matter as much as the crash: a record that has not been
    verified has asserted nothing about its inputs, so a changed dependency
    cannot falsify it. It was never fresh and cannot go stale.
    """
    s = _store(tmp_path)
    _promote(s, "param")
    s.create(record_id="draft", kind="result", proposer="alice",
             policy_id="p1", depends_on=("param",))
    assert s.get("draft").state is State.PROPOSED
    plan = plan_invalidation(s.all_records(), "param")
    assert "draft" not in plan.affected
    assert plan.skipped.get("draft") == State.PROPOSED.value
    apply_invalidation(s, "param", reason="bound changed")   # must not raise
    assert s.get("draft").state is State.PROPOSED


def test_invalidatable_states_are_derived_from_the_transition_table(tmp_path):
    """The two must not be able to drift apart again."""
    from agent_substrate.invalidation import INVALIDATABLE
    assert INVALIDATABLE == frozenset(
        e.src for e in EDGES if e.dst is State.STALE)
    assert INVALIDATABLE == {State.VERIFIED, State.PROMOTED}


def test_a_record_cannot_depend_on_itself(tmp_path):
    s = _store(tmp_path)
    _promote(s, "a")
    with pytest.raises(StoreError, match="itself"):
        s.add_dependency(record_id="a", depends_on=("a",))


# ---------------------------------------------------------------------------
# independent reconstruction (differential)
# ---------------------------------------------------------------------------

def test_reconstruction_agrees_with_the_live_store(tmp_path):
    s = _store(tmp_path)
    _promote(s, "param")
    _promote(s, "result", ("param",))
    apply_invalidation(s, "param", reason="changed")
    assert compare(s, reconstruct(s.log)) == ()


def test_reconstruction_refuses_a_broken_log(tmp_path):
    s = _store(tmp_path)
    _promote(s, "r1")
    lines = s.log.path.read_text().splitlines()
    del lines[2]
    s.log.path.write_text("\n".join(lines) + "\n")
    with pytest.raises(ChainBroken):
        reconstruct(s.log)


def test_an_unauthorized_transition_in_the_log_is_not_applied(tmp_path):
    """A log written by a compromised writer must not become canonical.

    The event is hash-valid -- it was appended through the real log -- but the
    state machine would refuse it today, so replay reports it and leaves the
    record where it was.
    """
    log = EventLog(tmp_path / "ev.jsonl")
    log.append(actor="alice", action="record.create", target="r1",
               payload={"record_id": "r1", "kind": "k", "proposer": "alice",
                        "state": State.PROPOSED.value, "policy_id": "p1"})
    # PROPOSED -> PROMOTED: no such edge (I1).
    log.append(actor="alice", action="record.transition", target="r1",
               payload={"record_id": "r1", "src": State.PROPOSED.value,
                        "dst": State.PROMOTED.value,
                        "role": Role.PROMOTER.value,
                        "evidence": {}, "policy_id": "p1"})
    rec = reconstruct(log)
    assert rec.records["r1"]["state"] == State.PROPOSED.value
    assert rec.canonical_ids() == ()
    assert any("would be refused today" in u for u in rec.unauthorized)


# AUD-007. Records replay cannot read: the primary store refused each as a
# bare KeyError or ValueError, out of every caller's ``except StoreError``,
# and the second reader applied one of them -- a dependency naming no
# dependency -- in silence.
_UNREADABLE = {
    "a transition of a record never created": ("record.transition", "ghost", {
        "record_id": "ghost", "src": "PROPOSED", "dst": "UNDER_REVIEW",
        "role": "VERIFIER", "expected_revision": 0, "evidence": {}},
        "never created"),
    "a create without record_id": ("record.create", "x", {
        "kind": "claim", "proposer": "p"}, "cannot read"),
    "a transition without record_id": ("record.transition", "r0", {
        "dst": "UNDER_REVIEW", "role": "VERIFIER"}, "cannot read"),
    "a transition without dst": ("record.transition", "r0", {
        "record_id": "r0", "src": "PROPOSED", "role": "VERIFIER"},
        "cannot read"),
    "a transition to no state": ("record.transition", "r0", {
        "record_id": "r0", "src": "PROPOSED", "dst": "NOT_A_STATE",
        "role": "VERIFIER"}, "cannot read"),
    "a transition without role": ("record.transition", "r0", {
        "record_id": "r0", "src": "PROPOSED", "dst": "UNDER_REVIEW"},
        "cannot read"),
    "a dependency naming none": ("record.depend", "r0", {"record_id": "r0"},
                                 "cannot read"),
}


@pytest.mark.parametrize("name", sorted(_UNREADABLE))
def test_a_record_replay_cannot_read_is_refused_by_both_readers(tmp_path,
                                                                name):
    action, target, payload, said = _UNREADABLE[name]
    log = EventLog(tmp_path / "ev.jsonl")
    AuthorityStore(log).load().create(record_id="r0", kind="claim",
                                      proposer="p")
    log.append(actor="rev", action=action, target=target, payload=payload)
    with pytest.raises(StoreError, match=said):
        AuthorityStore(EventLog(log.path)).load()
    r = reconstruct(EventLog(log.path))
    # what no reader can place is an anomaly, and a move that no gate would
    # make is unauthorized
    anomalies = r.anomalies + r.unauthorized
    assert anomalies, (
        "the second reader passed in silence a record the store refuses")
    # In the reader's own words. Since AUD-047 a branch that raises on a
    # record is set aside with a note of its own, so a refusal somebody
    # removed would still leave a note here: that one.
    assert not any("could not be read" in a for a in anomalies), anomalies


def test_reconstruction_uses_a_separate_implementation():
    """Guard against someone 'simplifying' the duplication away.

    If reconstruct imported the store's reducer, agreement between them would
    be circular and prove nothing.
    """
    src = Path(ROOT, "agent_substrate", "reconstruct.py").read_text()
    assert "AuthorityStore" not in src.split('"""', 2)[2], \
        "reconstruct must not import the store's reducer"


# ---------------------------------------------------------------------------
# crash recovery
# ---------------------------------------------------------------------------

def test_state_survives_a_crash_between_append_and_witness_update(tmp_path):
    """Simulates dying after the durable append but before the head write."""
    s = _store(tmp_path)
    _promote(s, "r1")
    # the head as it stood one record earlier: that record's own hash
    before = s.log.read_verified()[1][-2]
    s.log._write_head(ChainState(seq=before.seq, head_hash=before.hash))
    rep = s.log.verify()
    assert rep.ok, rep.problems           # a lagging witness is not corruption
    assert any("witness is behind" in n for n in rep.notes)
    assert AuthorityStore(s.log).load().get("r1").state is State.PROMOTED


# ---------------------------------------------------------------------------
# Mutation-isolating tests.
#
# A mutation run against this suite left five mutants alive. Every one of them
# was alive for the same reason: the tests above provoke corruptions that trip
# TWO checks at once, so deleting either check still leaves the other to fail
# the test. That is the "passes for the wrong reason" failure -- the suite was
# proving that *something* rejected the input, not that the *specific rule*
# did.
#
# The tests below each disable exactly one invariant's worth of input, leaving
# every adjacent check satisfied, so that removing the rule under test is the
# only way to make the input acceptable.
#
# Honesty about what each one is worth:
#   * M2/M3 were genuine coverage gaps -- linkage and sequence are independent
#     properties and nothing exercised them independently.
#   * M9 was a genuine hole: no test asserted role enforcement at all.
#   * M7/M11 are redundant with an adjacent check under the CURRENT edge table,
#     so they cannot be killed by outcome alone; they are killed by asserting
#     WHICH rule rejected the request, plus (for M7) a structural test that the
#     guard still holds if the table grows an edge out of a terminal state.
# ---------------------------------------------------------------------------


def _rewrite_tail(log, **changes):
    """Rewrite the final record's hashed fields, keeping everything else sound.

    Recomputes that record's own ``hash`` and re-witnesses the head, so the
    only property left violated is whichever one ``changes`` breaks. Without
    both fix-ups the record would ALSO fail its self-hash check and the
    witness comparison, which is exactly the masking this file is here to
    remove.
    """
    lines = log.path.read_text().splitlines()
    rec = json.loads(lines[-1])
    rec.update(changes)
    body = {f: rec[f] for f in _HASHED_FIELDS}
    rec["hash"] = digest(body)
    lines[-1] = json.dumps(rec, sort_keys=True, separators=(",", ":"))
    log.path.write_text("\n".join(lines) + "\n")
    log.head_path.write_text(
        json.dumps({"seq": rec["seq"], "head_hash": rec["hash"]}), "utf-8")
    return rec


@pytest.mark.parametrize("held", [
    [], {}, {"seq": 2}, {"seq": "2", "head_hash": "a" * 64},
    {"seq": 2, "head_hash": "A" * 64}, {"seq": 2, "head_hash": None},
], ids=repr)
def test_a_head_witness_of_another_shape_is_refused(tmp_path, held):
    log = _log_with(tmp_path, n=3)
    log.head_path.write_text(json.dumps(held), "utf-8")
    with pytest.raises(MalformedEvent, match="structurally invalid"):
        log.head()
    assert not log.verify().ok


def test_a_projection_takes_no_record_past_the_next(tmp_path):
    """The records between were never folded, and nothing it says holds."""
    log = _log_with(tmp_path, n=4)
    events = list(log.read())
    require_extends(events[2:], 1, events[1].hash)
    with pytest.raises(ChainBroken, match="ones between were never folded"):
        require_extends(events[3:], 1, events[1].hash)


def test_a_broken_link_is_caught_when_sequence_and_hashes_are_intact(tmp_path):
    """M2: only the prev_hash linkage is wrong.

    ``seq`` stays contiguous, the record's own hash recomputes correctly, and
    the witness matches the new head. The chain-link check is the only thing
    standing between this log and a clean verdict -- so if it is deleted, the
    log verifies and an attacker has spliced in a record whose ancestry is
    not the one it claims.
    """
    log = _log_with(tmp_path, n=3)
    genuine = json.loads(log.path.read_text().splitlines()[-1])["prev_hash"]
    forged = "b" * 64
    assert forged != genuine
    _rewrite_tail(log, prev_hash=forged)

    rep = log.verify()
    assert not rep.ok, "a forged ancestry link must not verify"
    linkage = [p for p in rep.problems if "does not link" in p]
    assert linkage, rep.problems
    # Isolation: nothing ELSE is wrong with this log.
    assert rep.problems == linkage, (
        "test is not isolating -- another check also fires: " f"{rep.problems}")


def test_a_sequence_gap_is_caught_when_the_chain_still_links(tmp_path):
    """M3: only ``seq`` is wrong.

    The record still hash-links to its true predecessor and its own hash is
    correct, so the chain is cryptographically sound; what is wrong is that
    it claims position 7 while sitting at position 2. Sequence is what gives
    the log a total order (wall time cannot -- see the module docstring), so
    losing this check loses the ability to detect a record removed from, or
    inserted into, the middle without breaking the hash chain around it.
    """
    log = _log_with(tmp_path, n=3)
    _rewrite_tail(log, seq=7)

    rep = log.verify()
    assert not rep.ok, "a log with a sequence gap must not verify"
    gaps = [p for p in rep.problems if "contiguous" in p]
    assert gaps, rep.problems
    assert rep.problems == gaps, (
        "test is not isolating -- another check also fires: " f"{rep.problems}")


def test_the_two_chain_checks_are_independent(tmp_path):
    """The reason M2 and M3 masked each other, asserted directly.

    Deleting a middle record breaks BOTH properties at once. The two tests
    above show each property failing alone; this one records why the older
    deletion test could never distinguish them, so a future reader does not
    "simplify" them back into one.
    """
    log = _log_with(tmp_path, n=4)
    lines = log.path.read_text().splitlines()
    del lines[1]
    log.path.write_text("\n".join(lines) + "\n")
    problems = log.verify().problems
    assert any("does not link" in p for p in problems)
    assert any("contiguous" in p for p in problems)


def test_I2_is_enforced_by_the_terminal_guard_not_by_an_absent_edge():
    """M7: assert WHICH rule refuses, not merely that something refuses.

    ``find_edge`` returns None for every terminal source today, so deleting
    the I2 guard changes the error message without changing the outcome. The
    guard is not therefore decorative: it is what keeps I2 true if the edge
    table ever grows. Pinning the message here means a mutant that removes
    the guard is visible immediately rather than the day someone adds an edge.
    """
    for src in TERMINAL:
        req = TransitionRequest(
            record_id="r1", src=src, dst=State.UNDER_REVIEW,
            actor="v", role=Role.VERIFIER, proposer="p")
        with pytest.raises(TransitionError, match=r"I2: .* is terminal"):
            check(req)


def test_I2_holds_even_if_the_edge_table_grows_an_edge_out_of_a_terminal_state(
        monkeypatch):
    """M7, structurally: the guard, not the table, is what enforces I2.

    A future edit -- by a person or by a model editing this repository -- that
    adds a recovery edge out of REVOKED must not silently resurrect revoked
    authority. Here such an edge is injected into the lookup table and the
    request is still refused, which is the property the guard actually buys.
    """
    from agent_substrate import authority as A

    smuggled = A.Edge(State.REVOKED, State.UNDER_REVIEW,
                      frozenset({Role.VERIFIER}), reason="hypothetical")
    monkeypatch.setitem(A._BY_PAIR, (State.REVOKED, State.UNDER_REVIEW),
                        smuggled)
    assert A.find_edge(State.REVOKED, State.UNDER_REVIEW) is smuggled

    with pytest.raises(TransitionError, match=r"I2: REVOKED is terminal"):
        A.check(TransitionRequest(
            record_id="r1", src=State.REVOKED, dst=State.UNDER_REVIEW,
            actor="v", role=Role.VERIFIER, proposer="p"))


def test_a_wrong_role_is_refused_on_an_edge_that_needs_nothing_else():
    """M9: role enforcement, with every other precondition satisfied.

    PROPOSED -> UNDER_REVIEW requires no evidence, and an actor who is not
    the proposer (I4), as this one is not: the role is the only thing that
    can reject this request. The actor was the proposer here, and I4 refused
    the request with the role check gone.
    """
    req = TransitionRequest(
        record_id="r1", src=State.PROPOSED, dst=State.UNDER_REVIEW,
        actor="q", role=Role.PROPOSER, proposer="p")
    with pytest.raises(TransitionError,
                       match=r"role PROPOSER may not perform"):
        check(req)


def test_the_system_role_cannot_promote_even_with_perfect_evidence():
    """M9, on the edge that matters most.

    Every other precondition for promotion is met here: the source is
    VERIFIED (I1), the actor differs from the proposer (I4), both evidence
    keys are present and well formed (I6), and a policy identity is in force
    (I5). Only the role is wrong. If the role check is removed, an automatic
    SYSTEM actor can make a claim canonical with no human or agent promoter
    -- the single most valuable capability an adversary could take here.
    """
    req = TransitionRequest(
        record_id="r1", src=State.VERIFIED, dst=State.PROMOTED,
        actor="sys", role=Role.SYSTEM, proposer="p",
        evidence={"verification_report": "a" * 64, "policy_id": "policy-1"},
        policy_id="policy-1")
    with pytest.raises(TransitionError, match=r"role SYSTEM may not perform"):
        check(req)
    # And the same request from a PROMOTER is accepted, proving the role was
    # the only thing rejected above rather than some unnoticed precondition.
    ok = check(TransitionRequest(
        record_id="r1", src=State.VERIFIED, dst=State.PROMOTED,
        actor="promoter", role=Role.PROMOTER, proposer="p",
        evidence={"verification_report": "a" * 64, "policy_id": "policy-1"},
        policy_id="policy-1"))
    assert ok.dst is State.PROMOTED


def test_missing_evidence_is_reported_as_missing_not_as_malformed():
    """M11: assert WHICH rule refuses.

    Omitting a required key and supplying a bad value are different operator
    errors, and the digest loop would reject both (``is_digest(None)`` is
    False) -- which is why deleting the presence check changed nothing
    observable. It is still worth keeping and worth pinning: "requires
    evidence ['verification_report']" tells the caller what to supply, while
    "must be a sha256 digest, got NoneType" sends them looking at a value
    they never passed.
    """
    req = TransitionRequest(
        record_id="r1", src=State.UNDER_REVIEW, dst=State.VERIFIED,
        actor="v", role=Role.VERIFIER, proposer="p", evidence={})
    with pytest.raises(TransitionError,
                       match=r"I6: .* requires evidence \['verification_report'\]"):
        check(req)


def test_missing_and_malformed_evidence_produce_different_diagnostics():
    """The other half of M11: the two paths must stay distinguishable."""
    common = dict(record_id="r1", src=State.UNDER_REVIEW, dst=State.VERIFIED,
                  actor="v", role=Role.VERIFIER, proposer="p")
    with pytest.raises(TransitionError, match=r"requires evidence") as missing:
        check(TransitionRequest(evidence={}, **common))
    with pytest.raises(TransitionError, match=r"must be a sha256 digest") as bad:
        check(TransitionRequest(evidence={"verification_report": "nope"},
                                **common))
    assert str(missing.value) != str(bad.value)


def test_missing_policy_id_evidence_is_reported_as_missing():
    """M11 on the promotion edge, where two evidence keys are required.

    ``policy_id`` takes the I5 branch of the validation loop rather than the
    digest branch, so without the presence check a missing ``policy_id``
    would be diagnosed as "must be a non-empty id" -- an I5 complaint about a
    value that was never supplied.
    """
    req = TransitionRequest(
        record_id="r1", src=State.VERIFIED, dst=State.PROMOTED,
        actor="promoter", role=Role.PROMOTER, proposer="p",
        evidence={"verification_report": "a" * 64}, policy_id="policy-1")
    with pytest.raises(TransitionError,
                       match=r"I6: .* requires evidence \['policy_id'\]"):
        check(req)


def test_the_live_store_refuses_a_forged_transition_not_only_reconstruct(
        tmp_path):
    """THE §29 anti-pattern, in the reducer that decides what is canonical.

    ``test_an_unauthorized_transition_in_the_log_is_not_applied`` asserts
    that ``reconstruct`` refuses a forged record, and it always passed. The
    LIVE store applied the same record without checking anything: not the
    edge, not the role, not separation of duties, not even the ``src`` it
    wrote into the payload itself.

    One appended line therefore moved a record from UNDER_REVIEW straight to
    PROMOTED -- the state carrying canonical authority, reachable only from
    VERIFIED by I1 -- and ``store.canonical()`` reported it.

    A second reader is a DETECTOR. It is not a substitute for the first
    reader being right, and asking only the detector is how this survived.
    """
    log = EventLog(tmp_path / "ev.jsonl")
    s = AuthorityStore(log).load()
    s.create(record_id="r1", kind="claim", proposer="alice")
    s.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="bob",
                 role=Role.VERIFIER)

    log.append(actor="mallory", action="record.transition", target="r1",
               payload={"record_id": "r1", "src": State.VERIFIED.value,
                        "dst": State.PROMOTED.value,
                        "role": Role.PROMOTER.value,
                        "evidence": {}, "policy_id": "p1"})

    with pytest.raises(StoreError, match="moves it from"):
        AuthorityStore(log).load()


def test_the_live_store_refuses_an_edge_the_machine_does_not_have(tmp_path):
    """Stated as the property: replay re-authorizes, it does not just apply.

    Here the declared src AGREES with the replay, so the src check cannot be
    what refuses it. The edge itself is the thing that does not exist.
    """
    log = EventLog(tmp_path / "ev.jsonl")
    s = AuthorityStore(log).load()
    s.create(record_id="r1", kind="claim", proposer="alice")

    # PROPOSED -> PROMOTED: no such edge (I1).
    log.append(actor="mallory", action="record.transition", target="r1",
               payload={"record_id": "r1", "src": State.PROPOSED.value,
                        "dst": State.PROMOTED.value,
                        "role": Role.PROMOTER.value,
                        "evidence": {}, "policy_id": "p1"})
    with pytest.raises(StoreError, match="would be refused today"):
        AuthorityStore(log).load()


def test_the_live_store_refuses_self_verification_on_replay(tmp_path):
    """Separation of duties survives the replay, not only the write path."""
    log = EventLog(tmp_path / "ev.jsonl")
    s = AuthorityStore(log).load()
    s.create(record_id="r1", kind="claim", proposer="alice")
    s.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="bob",
                 role=Role.VERIFIER)

    log.append(actor="alice", action="record.transition", target="r1",
               payload={"record_id": "r1", "src": State.UNDER_REVIEW.value,
                        "dst": State.VERIFIED.value,
                        "role": Role.VERIFIER.value,
                        "evidence": {"verification_report": DIG}})
    with pytest.raises(StoreError, match="would be refused today"):
        AuthorityStore(log).load()


def test_replay_does_not_require_evidence_that_has_since_been_archived(
        tmp_path):
    """The refusal must be the state machine, not a resolver.

    A replay verifying historical transitions may legitimately run against a
    store that no longer holds long-expired evidence. Forcing resolution here
    would turn an archival policy into a retroactive authority failure, so
    the re-authorization deliberately passes no resolver.
    """
    from agent_substrate.evidence import EvidenceStore

    ev = EvidenceStore(tmp_path / "blobs")
    report = ev.put(b"verification report")
    log = EventLog(tmp_path / "ev.jsonl")
    s = AuthorityStore(log, evidence=ev).load()
    s.create(record_id="r1", kind="claim", proposer="alice")
    s.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="bob",
                 role=Role.VERIFIER)
    s.transition(record_id="r1", dst=State.VERIFIED, actor="bob",
                 role=Role.VERIFIER, evidence={"verification_report": report})

    # The evidence is archived away; the history must still replay.
    ev._blob_path(report).unlink()
    reloaded = AuthorityStore(log, evidence=ev).load()
    assert reloaded.get("r1").state is State.VERIFIED


# --- a create introduces a claim; it does not assert a verdict --------------
#
# The transition reducer was hardened to refuse a forged walk to PROMOTED.
# This skipped the walk entirely: record.create read `state` from the payload,
# so ONE appended line produced a record born in PROMOTED -- the state that
# carries canonical authority, reachable only from VERIFIED by I1 -- and
# store.canonical() reported it as canonical authority.
#
# The state machine was not defeated. It was never consulted.

def _forged_create(log, **over):
    rec = {"record_id": "forged", "kind": "claim", "proposer": "mallory"}
    rec.update(over)
    log.append(actor="mallory", action="record.create",
               target=rec["record_id"], payload=rec)


def test_a_record_cannot_be_created_directly_in_promoted(tmp_path):
    log = EventLog(tmp_path / "ev.jsonl")
    _forged_create(log, state="PROMOTED")
    with pytest.raises(StoreError, match="created directly in PROMOTED"):
        AuthorityStore(EventLog(tmp_path / "ev.jsonl")).load()


@pytest.mark.parametrize("state", ["VERIFIED", "UNDER_REVIEW", "PROMOTED"])
def test_no_state_but_the_initial_one_may_be_asserted_at_creation(tmp_path,
                                                                   state):
    """Stated over the states worth reaching, not only the worst one."""
    log = EventLog(tmp_path / "ev.jsonl")
    _forged_create(log, state=state)
    with pytest.raises(StoreError, match="created directly in"):
        AuthorityStore(EventLog(tmp_path / "ev.jsonl")).load()


def test_the_forged_record_does_not_reach_canonical(tmp_path):
    """Asserted as the OUTCOME: canonical() answers 'what does this system
    hold to be true'. A store that had read the history up to the record
    refuses it and holds what it held, and the reader that reads on past a
    record it refuses holds nothing by it either."""
    log = EventLog(tmp_path / "ev.jsonl")
    store = AuthorityStore(log).load()
    store.create(record_id="r1", kind="claim", proposer="alice")
    _forged_create(log, state="PROMOTED")
    with pytest.raises(StoreError, match="created directly in PROMOTED"):
        store.catch_up()
    with pytest.raises(UnknownRecord):
        store.get("forged")
    assert store.canonical() == {}
    recon = reconstruct(EventLog(tmp_path / "ev.jsonl"))
    assert recon.canonical_ids() == ()
    assert any("PROMOTED" in a for a in recon.anomalies), recon.anomalies


def test_a_create_may_not_name_a_proposer_it_did_not_have(tmp_path):
    """Separation of duties is measured from the proposer -- a proposer may
    not verify its own record -- so a create that could name one could choose
    the party it has to differ from."""
    log = EventLog(tmp_path / "ev.jsonl")
    _forged_create(log, proposer="alice")
    with pytest.raises(StoreError, match="was appended by"):
        AuthorityStore(EventLog(tmp_path / "ev.jsonl")).load()


def test_a_second_create_cannot_replace_a_live_record(tmp_path):
    """The same defect pointed at history instead of at authority: it reset
    the first record's state, evidence and revision."""
    log = EventLog(tmp_path / "ev.jsonl")
    s = AuthorityStore(log).load()
    s.create(record_id="r1", kind="claim", proposer="alice")
    log.append(actor="mallory", action="record.create", target="r1",
               payload={"record_id": "r1", "kind": "claim",
                        "proposer": "mallory", "state": "PROPOSED"})
    with pytest.raises(StoreError, match="already exists"):
        AuthorityStore(EventLog(tmp_path / "ev.jsonl")).load()


def test_cited_evidence_must_be_a_digest_at_creation(tmp_path):
    """FORM, not resolution. Evidence may legitimately have been archived
    since, and requiring it to resolve on replay would turn an archival
    policy into a retroactive authority failure -- the same reasoning the
    transition reducer already carries."""
    log = EventLog(tmp_path / "ev.jsonl")
    _forged_create(log, evidence={"report": "trust-me"})
    with pytest.raises(StoreError, match="not a sha256 digest"):
        AuthorityStore(EventLog(tmp_path / "ev.jsonl")).load()


def test_a_create_may_not_depend_on_something_unrecorded(tmp_path):
    log = EventLog(tmp_path / "ev.jsonl")
    _forged_create(log, depends_on=["ghost"])
    with pytest.raises(StoreError, match="nothing has recorded"):
        AuthorityStore(EventLog(tmp_path / "ev.jsonl")).load()


def test_a_dependency_record_for_an_unknown_record_is_a_domain_error(
        tmp_path):
    """An authority API fails on purpose, or not at all."""
    log = EventLog(tmp_path / "ev.jsonl")
    log.append(actor="mallory", action="record.depend", target="nobody",
               payload={"record_id": "nobody", "depends_on": ["x"]})
    with pytest.raises(StoreError, match="never created"):
        AuthorityStore(EventLog(tmp_path / "ev.jsonl")).load()


def test_an_ordinary_create_still_replays(tmp_path):
    """The guard must refuse forgeries, not records."""
    log = EventLog(tmp_path / "ev.jsonl")
    s = AuthorityStore(log).load()
    s.create(record_id="r1", kind="claim", proposer="alice")
    s.create(record_id="r2", kind="claim", proposer="bob",
             depends_on=("r1",))
    reloaded = AuthorityStore(EventLog(tmp_path / "ev.jsonl")).load()
    assert reloaded.get("r1").state is State.PROPOSED
    assert reloaded.get("r1").proposer == "alice"
    assert reloaded.get("r2").depends_on == ("r1",)


def test_the_create_proposer_guard_makes_its_own_derivation_unobservable():
    """WHY one mutation was removed as EQUIVALENT rather than left surviving.

    The reducer writes ``proposer=ev.actor``. Replacing that with
    ``p["proposer"]`` changes nothing, because the guard above it refuses any
    create whose claimed proposer differs from the actor -- unconditionally,
    with no try/except in between -- so the two are the same value by the
    time either runs.

    That is a fact about the guard's SHAPE, so the shape is what this
    asserts. Make the guard conditional (as the equivalent-looking one in
    agents.py is, deliberately) and the derivation becomes observable again,
    this test fails, and the mutation belongs back in the spec.

    The property itself is not untested: the guard has its own mutation, and
    it is killed.
    """
    import ast

    from pathlib import Path as _P
    src = (_P(ROOT) / "agent_substrate" / "store.py").read_text(
        encoding="utf-8")
    lines = src.split("\n")
    guard = [i for i, x in enumerate(lines)
             if x.strip() == "if claimed_proposer != ev.actor:"]
    assign = [i for i, x in enumerate(lines)
              if x.strip() == "record_id=rid, kind=p[\"kind\"], "
                             "proposer=ev.actor,"]
    assert len(guard) == 1 and len(assign) == 1, (guard, assign)
    assert guard[0] < assign[0]

    between = "\n".join(lines[guard[0]:assign[0]])
    assert "try" not in between and "except" not in between, (
        "a try/except now sits between the guard and the assignment, so the "
        "guard can be skipped and the derivation is observable again")
    # And the guard is a plain `if`, not nested under a truthiness test on
    # the claim itself -- which is exactly what makes agents.py's version
    # non-equivalent.
    assert ast.parse(lines[guard[0]].strip() + "\n    pass")


# ==========================================================================
# A RECORD FROM A FORM THIS BUILD DOES NOT READ
#
# THE GAP THIS CLOSES, stated as it was found:
#
#     "no schema version on an event record, so a newer writer's fields are
#      refused rather than migrated"
#
# The version was there all along. What was missing is that the refusal said
# the wrong thing: a v2 record died as "unhashed extra fields
# ['provenance_class']", which tells an operator their log was TAMPERED WITH
# when what happened is that their reader is old. Those send a person to
# completely different places, and the message is the only thing deciding
# which.
# ==========================================================================

def _log_with_form(tmp_path, version, extra=None):
    from agent_substrate.events import EventLog as _EL

    path = tmp_path / "formed.jsonl"
    lg = _EL(path)
    lg.append(actor="a", action="record.create", target="r",
              payload={"record_id": "r", "state": "DRAFT", "title": "x",
                       "kind": "note"})
    rec = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    rec["canonical_form_version"] = version
    if extra:
        rec.update(extra)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, sort_keys=True) + "\n")
    return _EL(path)


def test_a_newer_form_says_the_reader_is_old_not_that_the_log_is_bad(
        tmp_path):
    from agent_substrate.events import UnreadableForm

    lg = _log_with_form(tmp_path, 2, {"provenance_class": "v2-invented"})
    with pytest.raises(UnreadableForm) as exc:
        list(lg.read())
    msg = str(exc.value)
    assert "canonical form v2" in msg
    assert "upgrade the reader" in msg
    assert "not corruption and not tampering" in msg
    assert "unhashed extra fields" not in msg


def test_an_older_form_says_no_upgrade_is_registered(tmp_path):
    from agent_substrate.events import UnreadableForm

    lg = _log_with_form(tmp_path, 0)
    with pytest.raises(UnreadableForm) as exc:
        list(lg.read())
    assert "OLDER form" in str(exc.value)
    assert "no upgrade" in str(exc.value)


def test_an_unreadable_form_is_still_a_refusal(tmp_path):
    """Every existing caller must keep failing closed, so the new type is a
    MalformedEvent -- a caller that catches the old one is unaffected."""
    from agent_substrate.events import MalformedEvent, UnreadableForm

    assert issubclass(UnreadableForm, MalformedEvent)
    lg = _log_with_form(tmp_path, 7)
    with pytest.raises(MalformedEvent):
        list(lg.read())
    assert not lg.verify().ok


def test_a_genuinely_malformed_record_still_says_malformed(tmp_path):
    """ANTI-VACUITY. If every refusal became 'wrong form', the new message
    would be worse than the old one: it would send every operator to the
    upgrade page, including the one whose log really was altered."""
    from agent_substrate.events import EventLog as _EL
    from agent_substrate.events import MalformedEvent, UnreadableForm

    path = tmp_path / "bad.jsonl"
    lg = _EL(path)
    lg.append(actor="a", action="record.create", target="r",
              payload={"record_id": "r", "state": "DRAFT", "title": "x",
                       "kind": "note"})
    rec = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    rec["smuggled"] = "not hashed, not versioned"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, sort_keys=True) + "\n")

    with pytest.raises(MalformedEvent) as exc:
        list(_EL(path).read())
    assert not isinstance(exc.value, UnreadableForm)
    assert "unhashed extra fields" in str(exc.value)


# ---------------------------------------------------------------------------
# D-2026-31 (P1): canonical authority resting on a withdrawn foundation.
#
# Two parts of this repository said incompatible things about one condition:
#
#   * tests/test_agent_substrate_properties.py asserted, as an invariant
#     checked after every rule, that no PROMOTED record depends on a STALE,
#     REVOKED or REJECTED one;
#   * tests/test_agent_audit.py asserts, deliberately and with an
#     anti-vacuity partner, that exactly that state is REACHABLE and is
#     reported by the auditor as a provenance gap -- "store.py applies one
#     event at a time and never looks at dependents".
#
# Both were written on purpose. Only one can be true, and the second was:
# revoking a foundation leaves every record promoted on the strength of it
# PROMOTED, and store.canonical() returned them. Hypothesis found it the
# first time it generated a revocation of a record with a promoted dependent,
# which is the first time anything had.
#
# The resolution is not to make revocation cascade -- the auditor's report is
# right, and a withdrawal must stay a single cheap act. It is that CANONICAL
# now means what it says: promoted, and resting on foundations that are
# themselves canonical.
# ---------------------------------------------------------------------------

def test_canonical_holds_when_the_foundations_hold(tmp_path):
    """Anti-vacuity, first: the rule must not exclude a sound chain."""
    s = _store(tmp_path)
    _promote(s, "param")
    _promote(s, "result", ("param",))
    _promote(s, "summary", ("result",))
    assert sorted(s.canonical()) == ["param", "result", "summary"]


def test_canonical_excludes_a_record_resting_on_a_revoked_foundation(
        tmp_path):
    """The reproducer, deterministic and without hypothesis."""
    s = _store(tmp_path)
    _promote(s, "param")
    _promote(s, "result", ("param",))
    s.transition(record_id="param", dst=State.REVOKED, actor="carol",
                 role=Role.PROMOTER, evidence={"revocation_reason": DIG})

    # The STATE is untouched -- a withdrawal does not rewrite its dependents,
    # and the audit gap for that is still the right report.
    assert s.get("result").state is State.PROMOTED
    # What changed is the answer to "what is canonical".
    assert sorted(s.canonical()) == []


def test_the_exclusion_is_transitive_not_just_immediate_children(tmp_path):
    """The classic bug, in the other direction.

    ``result`` is excluded because ``param`` is revoked. ``summary`` depends
    on ``result``, whose STATE still reads PROMOTED -- so a rule that looked
    only at each dependency's state would leave the grandchild standing on
    the same withdrawn input.
    """
    s = _store(tmp_path)
    _promote(s, "param")
    _promote(s, "result", ("param",))
    _promote(s, "summary", ("result",))
    s.transition(record_id="param", dst=State.REVOKED, actor="carol",
                 role=Role.PROMOTER, evidence={"revocation_reason": DIG})

    assert s.get("summary").state is State.PROMOTED
    assert s.get("result").state is State.PROMOTED
    assert sorted(s.canonical()) == []


def test_a_rejected_foundation_is_withdrawn_too(tmp_path):
    """REVOKED is not the only way authority stops being there."""
    s = _store(tmp_path)
    s.create(record_id="param", kind="result", proposer="alice",
             policy_id="p1")
    s.transition(record_id="param", dst=State.REJECTED, actor="bob",
                 role=Role.VERIFIER,
                 evidence={"rejection_reason": DIG})
    _promote(s, "result", ("param",))
    assert s.get("result").state is State.PROMOTED
    assert sorted(s.canonical()) == []


def test_a_dependency_cycle_is_not_canonical(tmp_path):
    """The fail-closed answer when the graph cannot say.

    The store refuses to create a record naming a dependency that does not
    exist, so a cycle arrives through ``depend()`` afterwards. Whichever way
    the traversal enters it, the answer is no: a cycle is a modelling error
    and "is this authority sound" has no other safe answer.
    """
    s = _store(tmp_path)
    _promote(s, "a")
    _promote(s, "b", ("a",))
    s.add_dependency(record_id="a", depends_on=("b",), actor="carol")
    assert sorted(s.canonical()) == []


def test_both_readers_agree_about_a_withdrawn_foundation(tmp_path):
    """The rule is restated in reconstruct.py, so the two must agree.

    An empty diff between them is the only outcome that should ever occur,
    and it is worth checking HERE because the condition is one the live
    projection and the replay could easily answer differently: one holds
    dataclasses, the other plain dicts, and neither asks the other.
    """
    s = _store(tmp_path)
    _promote(s, "param")
    _promote(s, "result", ("param",))
    _promote(s, "summary", ("result",))
    assert reconstruct(s.log).canonical_ids() == ("param", "result",
                                                  "summary")

    s.transition(record_id="param", dst=State.REVOKED, actor="carol",
                 role=Role.PROMOTER, evidence={"revocation_reason": DIG})
    assert reconstruct(s.log).canonical_ids() == ()
    assert compare(s, reconstruct(s.log)) == ()


def test_running_the_cascade_leaves_the_same_answer(tmp_path):
    """The two routes to "not canonical" must not contradict each other.

    Excluding a record from the canonical set does not mark it STALE, and
    running the cascade does. Both have to end in the same verdict, or the
    system would have an incentive to prefer whichever reading it liked.
    """
    from agent_substrate.evidence import EvidenceStore
    from agent_substrate.invalidation import apply_invalidation

    s = AuthorityStore(EventLog(tmp_path / "ev.jsonl"),
                       evidence=EvidenceStore(tmp_path / "ev")).load()
    report = s.evidence.put(b'{"verified": true}')

    def promote(rid, deps=()):
        s.create(record_id=rid, kind="result", proposer="alice",
                 depends_on=deps)
        s.transition(record_id=rid, dst=State.UNDER_REVIEW, actor="bob",
                     role=Role.VERIFIER)
        s.transition(record_id=rid, dst=State.VERIFIED, actor="bob",
                     role=Role.VERIFIER,
                     evidence={"verification_report": report})
        s.transition(record_id=rid, dst=State.PROMOTED, actor="carol",
                     role=Role.PROMOTER, policy_id="p1",
                     evidence={"verification_report": report,
                               "policy_id": "p1"})

    promote("param")
    promote("result", ("param",))
    s.transition(record_id="param", dst=State.REVOKED, actor="carol",
                 role=Role.PROMOTER, evidence={"revocation_reason": report})
    before = sorted(s.canonical())

    apply_invalidation(s, "param", reason="dependency revoked")
    assert s.get("result").state is State.STALE
    assert sorted(s.canonical()) == before == []


# ---- a retry racing the request it repeats (AUD-098) ----------------------
#
# create() and transition() answer an idempotency key before the writer
# lock; a request under the same key completing between that answer and the
# lock left its retry refused, as a record that existed or as a move from a
# state the record had left: the failure the key is there to prevent.

def _after(s, first):
    """``s``'s next write takes the writer lock only once ``first`` -- the
    request it repeats, made by another process -- has completed."""
    real = s.log.append_decided

    def then_the_write(decide, **kw):
        first()
        return real(decide, **kw)

    s.log.append_decided = then_the_write


def test_a_create_retry_racing_its_request_is_answered_with_the_record(
        tmp_path):
    s = _store(tmp_path)
    other = AuthorityStore(EventLog(s.log.path)).load()
    _after(s, lambda: other.create(record_id="r1", kind="result",
                                   proposer="alice", policy_id="p1",
                                   idempotency_key="make-r1"))
    rec = s.create(record_id="r1", kind="result", proposer="alice",
                   policy_id="p1", idempotency_key="make-r1")
    del s.log.append_decided
    assert rec.record_id == "r1"
    log = EventLog(s.log.path)
    assert [ev.action for ev in log.read()].count("record.create") == 1
    assert AuthorityStore(log).load().get("r1") == rec


def test_a_transition_retry_racing_its_request_is_answered_with_the_record(
        tmp_path):
    s = _store(tmp_path)
    _promote(s, "r1")
    other = AuthorityStore(EventLog(s.log.path)).load()

    def revoke(store):
        return store.transition(record_id="r1", dst=State.REVOKED,
                                actor="carol", role=Role.PROMOTER,
                                evidence={"revocation_reason": DIG},
                                idempotency_key="revoke-once")

    _after(s, lambda: revoke(other))
    rec = revoke(s)
    del s.log.append_decided
    assert rec.state is State.REVOKED
    log = EventLog(s.log.path)
    revocations = [ev for ev in log.read()
                   if ev.action == "record.transition"
                   and ev.payload.get("dst") == State.REVOKED.value]
    assert len(revocations) == 1
    assert AuthorityStore(log).load().get("r1") == rec
