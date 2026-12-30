"""Independent witnesses to the log's head (Assurance E).

The limitation they address, M-3, is reproduced first: a log truncated or
rewritten together with its own head witness verifies. Then the protocol,
from the witness's side (it cosigns only an extension of what it cosigned)
and from the verifier's (a log that disagrees with what an authorized
witness cosigned is TRUNCATED or FORKED; junk cosignatures count for
nothing; the reach of the witnessing is stated, and STALE past a bound).

Every key here is a TEST key, signed by the REFERENCE_ONLY provider, and
every witness runs in this process: a fixture of the protocol, not an
independent deployment of it.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import threading
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate import witness as W  # noqa: E402
from agent_substrate.canonical import digest  # noqa: E402
from agent_substrate.events import ChainState, EventLog  # noqa: E402

NAME = "lab-log"


def key(label: str) -> bytes:
    """A deterministic TEST secret."""
    return hashlib.sha256(f"test-witness-key:{label}".encode()).digest()


class Clock:
    def __init__(self, t: float = 1_800_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


class World:
    def __init__(self, tmp: Path, n: int = 5, witnesses=("w1",)):
        self.tmp = tmp
        self.clock = Clock()
        self.log = EventLog(tmp / "log.jsonl")
        self.append(n)
        self.witnesses = {
            w: W.Witness(w, key(w), tmp / "witness" / w, clock=self.clock)
            for w in witnesses}
        for wit in self.witnesses.values():
            wit.provision(self.checkpoint_at(0))
        self.cosigs: list = []

    def append(self, n: int) -> None:
        for i in range(n):
            self.log.append(actor="writer", action="note.fixture",
                            target=f"t{i}", payload={"i": i})

    def events(self):
        report, events = self.log.read_verified()
        report.raise_if_bad()
        return events

    def checkpoint_at(self, seq: int) -> W.Checkpoint:
        ev = self.events()
        return W.Checkpoint(W.origin_of(NAME, ev), seq, ev[seq].hash)

    def witness(self, wid="w1", upto=None):
        """Ask ``wid`` to cosign the head (or ``upto``), from where it is."""
        ev = self.events()
        upto = ev[-1].seq if upto is None else upto
        wit = self.witnesses[wid]
        last = wit._load(W.origin_of(NAME, ev)).seq
        c = wit.add_checkpoint(self.checkpoint_at(upto),
                               W.proof_records(ev, last, upto))
        self.cosigs.append(c)
        return c

    def root(self, quorum=1, ids=None):
        ids = ids or list(self.witnesses)
        return W.TrustRoot(origin=W.origin_of(NAME, self.events()),
                           witnesses={i: self.witnesses[i].public_key
                                      for i in ids}, quorum=quorum)

    def verify(self, **kw):
        _, ev = self.log.read_verified()
        root = kw.pop("root", None) or self.root()
        return W.verify_witnessed(ev, kw.pop("cosigs", self.cosigs), root,
                                  **kw)


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


# ------------------------------------------------- M-3, before and after

def _truncate_with_its_witness(log: EventLog, keep: int) -> None:
    """The attack M-3 describes: cut the log AND rewrite the head witness
    beside it to agree."""
    lines = log.path.read_text(encoding="utf-8").splitlines(keepends=True)
    log.path.write_text("".join(lines[:keep]), encoding="utf-8")
    last = json.loads(lines[keep - 1])
    log._write_head(ChainState(last["seq"], last["hash"]))


def test_m3_reproduced_a_log_cut_with_its_own_witness_verifies(w):
    w.witness()
    w.append(3)
    _truncate_with_its_witness(w.log, 4)
    report, events = w.log.read_verified()
    assert report.ok and events[-1].seq == 3      # consistent with itself


def test_m3_closed_an_independent_cosignature_shows_the_cut(w):
    w.witness()                                   # cosigned seq 4
    _truncate_with_its_witness(w.log, 3)
    rep = w.verify()
    assert not rep.ok
    assert any(p.startswith("TRUNCATED: w1 cosigned seq 4") for p in
               rep.problems)


def test_m3_closed_even_when_the_holder_drops_the_cosignatures(w):
    """The verifier asks the witness itself, where the log's holder cannot
    reach: deleting the stored cosignatures hides nothing."""
    w.witness()
    _truncate_with_its_witness(w.log, 3)
    asked = [wit.latest(W.origin_of(NAME, w.events()[:1]))
             for wit in w.witnesses.values()]
    rep = w.verify(cosigs=asked)
    assert any(p.startswith("TRUNCATED") for p in rep.problems)


def _rewrite(log: EventLog, seq: int) -> None:
    """Change record ``seq`` and re-chain everything after it, head witness
    included: a rewrite every local check accepts. Written as canonical
    bytes, as the log's own writer writes them: a reader refuses any other
    encoding (AUD-005), and a forger with the disk writes this one."""
    from agent_substrate.canonical import canonical_bytes, digest
    recs = [json.loads(x) for x in
            log.path.read_text(encoding="utf-8").splitlines()]
    prev = recs[seq - 1]["hash"]
    for r in recs[seq:]:
        if r["seq"] == seq:
            r["payload"] = {"i": "rewritten"}
        r["prev_hash"] = prev
        body = {k: v for k, v in r.items() if k != "hash"}
        r["hash"] = digest(body)
        prev = r["hash"]
    log.path.write_bytes(b"".join(canonical_bytes(r) + b"\n" for r in recs))
    log._write_head(ChainState(recs[-1]["seq"], recs[-1]["hash"]))


def test_a_rewritten_history_verifies_locally_and_is_forked_to_a_witness(w):
    w.witness()
    _rewrite(w.log, 2)
    report, _ = w.log.read_verified()
    assert report.ok                              # M-3's other half
    rep = w.verify()
    assert any(p.startswith("FORKED: w1 cosigned") for p in rep.problems)
    # and the witness refuses to cosign the rewritten history forward
    w.append(1)
    with pytest.raises(W.Fork):
        w.witness()


def test_control_an_honest_log_verifies_witnessed_to_its_head(w):
    w.witness()
    w.append(2)
    w.witness()
    rep = w.verify()
    assert rep.ok and rep.witnessed_through == 6 and rep.unwitnessed == 0
    assert rep.problems == [] and rep.notes == []


# -------------------------------------------- the witness: monotonic, linked

def test_a_witness_refuses_to_roll_back(w):
    w.witness()
    with pytest.raises(W.Rollback):
        w.witnesses["w1"].add_checkpoint(w.checkpoint_at(2), [])


def test_a_witness_refuses_another_head_at_a_position_it_cosigned(w):
    w.witness()
    cp = w.checkpoint_at(4)
    other = W.Checkpoint(cp.origin, 4, "e" * 64)
    with pytest.raises(W.Fork):
        w.witnesses["w1"].add_checkpoint(other, [])
    # the same head again is the same answer: a lost reply costs nothing
    again = w.witnesses["w1"].add_checkpoint(cp, [])
    assert again.checkpoint == cp


def _nested(depth: int) -> dict:
    """A payload nested ``depth`` deep: more than any interpreter encodes."""
    out = cur = {}
    for _ in range(depth):
        cur["k"] = {}
        cur = cur["k"]
    return out


def _rehashed(rec: dict) -> dict:
    """``rec`` with its hash recomputed: a record that hashes, whatever a
    field of it was changed to."""
    body = {k: v for k, v in rec.items() if k != "hash"}
    return dict(body, hash=digest(body))


@pytest.mark.parametrize("damage, why", [
    (lambda p: p[:-1], "needs exactly"),
    (lambda p: p + p[-1:], "needs exactly"),
    (lambda p: [dict(p[0], payload={"i": "x"})] + p[1:], "does not hash"),
    (lambda p: [dict(p[0], seq=p[0]["seq"] + 1)] + p[1:], "numbered"),
    (lambda p: p[1:] + p[:1], "numbered"),
    (lambda p: [dict(p[0], extra=1)] + p[1:], "not a log record"),
    # AUD-049: each of these raised an error that was not the witness's --
    # the encoder's on a number no canonical form holds and on nesting past
    # what the interpreter encodes, TypeError on a link that is no string
    (lambda p: [dict(p[0], wall_time=float("nan"))] + p[1:],
     "cannot be hashed"),
    (lambda p: [dict(p[0], payload=_nested(100_000))] + p[1:],
     "cannot be hashed"),
    (lambda p: [_rehashed(dict(p[0], prev_hash=7))] + p[1:], "links to 7"),
    (lambda p: [_rehashed(dict(p[0], prev_hash=None))] + p[1:],
     "links to None"),
])
def test_a_witness_refuses_records_that_do_not_extend_its_head(
        w, damage, why):
    ev = w.events()
    w.append(3)
    ev = w.events()
    proof = W.proof_records(ev, 0, ev[-1].seq)
    with pytest.raises(W.WitnessError, match=why):
        w.witnesses["w1"].add_checkpoint(w.checkpoint_at(ev[-1].seq),
                                         damage(proof))
    # nothing was recorded: the honest proof still works from seq 0
    c = w.witnesses["w1"].add_checkpoint(w.checkpoint_at(ev[-1].seq), proof)
    assert c.checkpoint.seq == ev[-1].seq


def test_a_witness_refuses_a_head_the_records_do_not_reach(w):
    w.append(2)
    ev = w.events()
    cp = W.Checkpoint(w.checkpoint_at(0).origin, ev[-1].seq, "f" * 64)
    with pytest.raises(W.WitnessError, match="end at"):
        w.witnesses["w1"].add_checkpoint(cp, W.proof_records(ev, 0,
                                                             ev[-1].seq))


def test_a_checkpoint_at_the_witnessed_head_takes_no_records(w):
    """Asked again for the head it cosigned, a witness signs it again, and
    is shown nothing: records beside it prove nothing it would check."""
    w.witness()
    ev = w.events()
    with pytest.raises(W.WitnessError, match="needs no records"):
        w.witnesses["w1"].add_checkpoint(w.checkpoint_at(4),
                                         W.proof_records(ev, 3, 4))


def test_one_log_under_two_names_is_two_origins_to_a_witness(w):
    """A witness keeps one file for each origin, named by the origin with
    what a file name cannot hold replaced. Two names that differ only there
    share the file, and neither is taken for the other."""
    ev = w.events()
    wit = W.Witness("w7", key("w7"), w.tmp / "witness" / "w7")
    colon = W.Checkpoint(W.origin_of("lab:log", ev), 0, ev[0].hash)
    under = W.Checkpoint(W.origin_of("lab_log", ev), 0, ev[0].hash)
    assert colon.origin != under.origin
    assert wit._path(colon.origin) == wit._path(under.origin)
    wit.provision(colon)
    with pytest.raises(W.WitnessError, match="already witnesses"):
        wit.provision(under)
    head = W.Checkpoint(under.origin, 4, ev[4].hash)
    with pytest.raises(W.WitnessError, match="names another origin"):
        wit.add_checkpoint(head, W.proof_records(ev, 0, 4))
    # the name it was provisioned for still extends
    assert wit.add_checkpoint(W.Checkpoint(colon.origin, 4, ev[4].hash),
                              W.proof_records(ev, 0, 4)).checkpoint.seq == 4


@pytest.mark.parametrize("name", ["", "lab log", "lab/log", "l" * 65, 7,
                                  None, ["lab-log"]])
def test_a_log_or_a_witness_is_named_by_an_id(w, tmp_path, name):
    with pytest.raises(W.WitnessError, match="is not an id"):
        W.origin_of(name, w.events())
    with pytest.raises(W.WitnessError, match="is not an id"):
        W.Witness(name, key("w1"), tmp_path / "nowhere")
    assert not (tmp_path / "nowhere").exists(), "and it keeps no state"


def test_an_empty_log_has_no_origin():
    with pytest.raises(W.WitnessError, match="no origin"):
        W.origin_of(NAME, [])


def test_a_witness_that_lost_its_state_trusts_nothing_it_is_shown(w):
    w.witness()
    shutil.rmtree(w.tmp / "witness" / "w1")
    (w.tmp / "witness" / "w1").mkdir()
    with pytest.raises(W.WitnessError, match="re-provisioning is the "):
        w.witness()
    # re-provisioning is the owner's act, from the log's first record
    w.witnesses["w1"].provision(w.checkpoint_at(0))
    assert w.witness().checkpoint.seq == 4


def test_a_witness_is_provisioned_once_and_only_at_the_first_record(w):
    with pytest.raises(W.WitnessError, match="already witnesses"):
        w.witnesses["w1"].provision(w.checkpoint_at(0))
    fresh = W.Witness("w9", key("w9"), w.tmp / "witness" / "w9")
    with pytest.raises(W.WitnessError, match="first record"):
        fresh.provision(w.checkpoint_at(3))


def test_a_witness_refuses_a_log_it_was_not_provisioned_for(tmp_path, w):
    other = World(tmp_path / "other")
    ev = other.events()
    with pytest.raises(W.WitnessError, match="holds no state"):
        w.witnesses["w1"].add_checkpoint(other.checkpoint_at(4),
                                         W.proof_records(ev, 0, 4))


def test_a_witness_persists_before_it_answers(w, monkeypatch):
    """A crash after the state is written and before the cosignature is
    returned leaves a witness that cosigned nothing it forgot: asked again,
    it signs the same checkpoint."""
    wit = w.witnesses["w1"]
    real = wit._cosign

    def crash(cp):
        raise RuntimeError("killed before replying")

    monkeypatch.setattr(wit, "_cosign", crash)
    with pytest.raises(RuntimeError):
        w.witness()
    monkeypatch.setattr(wit, "_cosign", real)
    assert wit._load(w.checkpoint_at(0).origin).seq == 4
    assert wit.add_checkpoint(w.checkpoint_at(4), []).checkpoint.seq == 4


# ---------------------------------------- the verifier: what counts, and reach

def test_junk_cosignatures_count_for_nothing(w, tmp_path):
    good = w.witness()
    stranger = W.Witness("w-unknown", key("w-unknown"), tmp_path / "s")
    stranger.provision(w.checkpoint_at(0))
    ev = w.events()
    foreign = stranger.add_checkpoint(w.checkpoint_at(4),
                                      W.proof_records(ev, 0, 4))
    forged = W.Cosignature("w1", good.time, "00" * 64, good.checkpoint)
    moved = W.Cosignature("w1", good.time, good.signature,
                          W.Checkpoint(good.checkpoint.origin, 3,
                                       ev[3].hash))
    retimed = W.Cosignature("w1", good.time + 1, good.signature,
                            good.checkpoint)
    rep = w.verify(cosigs=[foreign, forged, moved, retimed])
    assert rep.witnessed_through == -1 and not rep.ok
    assert len(rep.notes) == 4 and rep.problems == []
    # junk beside a good cosignature changes nothing
    rep = w.verify(cosigs=[foreign, forged, moved, retimed, good])
    assert rep.ok and rep.witnessed_through == 4


def test_what_is_not_a_head_cosignature_is_a_note(w, tmp_path):
    """AUD-049. A verifier is handed a list by whoever holds the log. An
    item of it that is not a head cosignature raised ``AttributeError``: a
    record nobody parsed, nothing at all, and a TREE cosignature -- which
    is genuine, signed by this very witness, over another message."""
    good = w.witness()
    ev = w.events()
    tree_witness = W.TreeWitness("w1", key("w1"), tmp_path / "tree")
    tree_witness.provision_tree(W.tree_checkpoint_of(NAME, ev[:1]))
    tree = tree_witness.add_tree_checkpoint(
        W.tree_checkpoint_of(NAME, ev), W.tree_proof(ev, 1, len(ev)))
    junk = [tree, good.to_record(), None, 7, [good]]
    rep = w.verify(cosigs=junk)
    assert rep.witnessed_through == -1 and not rep.ok and rep.problems == []
    assert rep.notes == ["not a head cosignature; not counted"] * len(junk)
    # beside a good cosignature it changes nothing
    rep = w.verify(cosigs=junk + [good])
    assert rep.ok and rep.witnessed_through == 4
    assert len(rep.notes) == len(junk)


# ------------------------------------------------------- the record forms
_ORIGIN = "lab-log/" + "a" * 64
_CP = {"origin": _ORIGIN, "seq": 3, "head": "b" * 64}
_COSIG = {"witness_id": "w1", "time": 1_800_000_000, "signature": "00" * 64,
          "checkpoint": _CP}


def test_a_cosignature_and_its_record_are_one_thing(w):
    good = w.witness()
    again = W.Cosignature.from_record(good.to_record())
    assert again == good and again.checkpoint == good.checkpoint
    assert w.verify(cosigs=[again]).ok, "what was parsed counts as it did"
    assert W.Checkpoint.from_record(_CP).to_record() == _CP


@pytest.mark.parametrize("rec, why", [
    (dict(_COSIG, witness_id=["w1"]), "not an id"),
    (dict(_COSIG, witness_id={"w1": 1}), "not an id"),
    (dict(_COSIG, witness_id=7), "not an id"),
    (dict(_COSIG, witness_id=None), "not an id"),
    (dict(_COSIG, witness_id=""), "not an id"),
    (dict(_COSIG, witness_id="w 1"), "not an id"),
    (dict(_COSIG, witness_id="w" * 65), "not an id"),
    (dict(_COSIG, time=True), "whole seconds"),
    (dict(_COSIG, time=1.5), "whole seconds"),
    (dict(_COSIG, time="1800000000"), "whole seconds"),
    (dict(_COSIG, time=None), "whole seconds"),
    (dict(_COSIG, signature=7), "is hex"),
    (dict(_COSIG, signature=None), "is hex"),
    (dict(_COSIG, signature=["00"]), "is hex"),
    (dict(_COSIG, checkpoint=None), "exactly origin, seq, head"),
    (dict(_COSIG, checkpoint=dict(_CP, extra=1)), "exactly origin, seq, head"),
    (dict(_COSIG, checkpoint={"origin": _ORIGIN, "seq": 3}),
     "exactly origin, seq, head"),
    (dict(_COSIG, checkpoint=list(_CP)), "exactly origin, seq, head"),
    (dict(_COSIG, extra=1), "exactly witness_id"),
    ({k: v for k, v in _COSIG.items() if k != "time"}, "exactly witness_id"),
    (list(_COSIG), "exactly witness_id"),
    (None, "exactly witness_id"),
])
def test_a_record_that_is_not_a_cosignature_is_refused(rec, why):
    """AUD-049. ``witness_id`` was read without asking what it was, and a
    list went on to raise ``TypeError`` in the verifier. No test held the
    record form at all: every rule here could be removed unnoticed."""
    with pytest.raises(W.WitnessError, match=why):
        W.Cosignature.from_record(rec)


@pytest.mark.parametrize("change, why", [
    ({"origin": "a\nb"}, "not one line"),
    ({"origin": " "}, "not one line"),
    ({"origin": 7}, "not one line"),
    ({"seq": -1}, "not a position"),
    ({"seq": True}, "not a position"),
    ({"seq": 3.0}, "not a position"),
    ({"seq": "3"}, "not a position"),
    ({"head": "B" * 64}, "not a sha256 digest"),
    ({"head": "b" * 63}, "not a sha256 digest"),
    ({"head": 7}, "not a sha256 digest"),
])
def test_a_record_that_is_not_a_checkpoint_is_refused(change, why):
    with pytest.raises(W.WitnessError, match=why):
        W.Checkpoint.from_record(dict(_CP, **change))
    with pytest.raises(W.WitnessError, match=why):
        W.Cosignature.from_record(dict(_COSIG, checkpoint=dict(_CP,
                                                               **change)))


def test_a_cosignature_built_in_process_is_held_to_the_same_shape():
    """The rules are the object's, not the record form's: whatever builds a
    cosignature, a verifier is never handed a malformed one."""
    cp = W.Checkpoint.from_record(_CP)
    tree = W.TreeCheckpoint(_ORIGIN, 4, "c" * 64)
    assert W.Cosignature("w1", 1, "00" * 64, cp).checkpoint is cp
    for args, why in (((["w1"], 1, "00" * 64, cp), "not an id"),
                      (("w1", True, "00" * 64, cp), "whole seconds"),
                      (("w1", 1, b"\x00" * 64, cp), "is hex"),
                      (("w1", 1, "00" * 64, tree), "covers a Checkpoint"),
                      (("w1", 1, "00" * 64, _CP), "covers a Checkpoint")):
        with pytest.raises(W.WitnessError, match=why):
            W.Cosignature(*args)


def test_an_authorized_witness_s_cosignature_of_another_log_counts_nothing(
        tmp_path, w):
    """w1 witnesses two logs. What it cosigned for the other one is
    neither evidence for this log nor a fork of it."""
    other = World(tmp_path / "other")
    wit = w.witnesses["w1"]
    wit.provision(other.checkpoint_at(0))
    ev = other.events()
    elsewhere = wit.add_checkpoint(other.checkpoint_at(4),
                                   W.proof_records(ev, 0, 4))
    rep = w.verify(cosigs=[elsewhere])
    assert rep.problems == [] and rep.witnessed_through == -1
    assert rep.notes == ["w1: cosigned another log; not counted"]


def test_a_trust_root_for_another_log_counts_nothing(tmp_path, w):
    w.witness()
    other = World(tmp_path / "other")
    rep = w.verify(root=W.TrustRoot(
        origin=W.origin_of(NAME, other.events()),
        witnesses={"w1": w.witnesses["w1"].public_key}))
    assert not rep.ok and "another log" in rep.problems[0]


def test_the_reach_is_stated_and_stale_past_a_bound(w):
    w.witness()
    w.append(20)
    rep = w.verify()
    assert rep.ok and (rep.witnessed_through, rep.unwitnessed) == (4, 20)
    assert not w.verify(max_lag=10).ok
    assert w.verify(max_lag=20).ok
    cosigned = w.clock.t
    assert not w.verify(max_age_s=3600, now=cosigned + 7200).ok
    assert w.verify(max_age_s=3600, now=cosigned + 3000).ok


def test_a_quorum_is_reached_by_distinct_witnesses_only(tmp_path):
    w = World(tmp_path, witnesses=("w1", "w2", "w3"))
    w.witness("w1")
    w.append(1)
    w.witness("w1")                    # two cosignatures, one witness
    assert len({c.signature for c in w.cosigs}) == 2
    assert w.verify(root=w.root(quorum=2)).witnessed_through == -1
    w.append(1)
    w.witness("w2")
    rep = w.verify(root=w.root(quorum=2))
    # w1 reached 5, w2 reached 6: two of them vouch through 5
    assert rep.ok and rep.witnessed_through == 5 and rep.unwitnessed == 1
    with pytest.raises(W.WitnessError, match="quorum"):
        w.root(quorum=4)


def test_a_cosignature_dated_ahead_is_not_fresh_for_good(tmp_path):
    """AUD-276. The age is counted from the newest cosignature. One dated a
    year ahead, by a clock that is wrong or a witness that lies, was the
    newest for a year: whatever was cosigned meanwhile, or nothing at all,
    the report was not stale."""
    w = World(tmp_path, witnesses=("w1", "w2"))
    now, hour = w.clock.t, 3600
    w.clock.t = now + 365 * 24 * hour
    w.witness("w1")
    root = w.root(quorum=2)
    ahead = w.verify(root=root, max_age_s=hour, now=now)
    assert ahead.stale and "is from None" in ahead.notes[-1]
    # what another cosigned in its time is the newest there is
    w.clock.t = now
    w.witness("w2")
    assert w.verify(root=root, max_age_s=hour, now=now + hour).ok
    late = w.verify(root=root, max_age_s=hour, now=now + hour + 1)
    assert late.stale and f"is from {int(now)};" in late.notes[-1]
    # and the first counts for what it saw, whenever it says that it did
    assert late.witnessed_through == 4 and not late.problems


def test_a_clock_a_little_ahead_is_not_a_time_ahead(w):
    """Two clocks never agree: a cosignature from within the bound of the
    reader's time, on either side, was given now."""
    w.clock.t += 3600
    w.witness()
    assert w.verify(max_age_s=3600, now=w.clock.t - 3600).ok
    assert w.verify(max_age_s=3600, now=w.clock.t - 3601).stale


@pytest.mark.parametrize("ids, quorum", [
    (("w1", "w2"), 1), (("w1", "w2"), 2), (("w1", "w2", "w3"), 2),
    (("w1", "w2", "w3"), 3)])
def test_one_key_is_one_witness_under_two_names(tmp_path, ids, quorum):
    """AUD-275. A quorum is of parties. The root that gives one key to two
    ids counted its holder twice: ``w1`` cosigned as both, and a quorum of
    two of three had witnessed the log."""
    w = World(tmp_path, witnesses=("w1", "w3"))
    twin = W.Witness("w2", key("w1"), tmp_path / "twin", clock=w.clock)
    twin.provision(w.checkpoint_at(0))
    assert twin.public_key == w.witnesses["w1"].public_key
    w.witnesses["w2"] = twin
    w.witness("w1")
    w.witness("w2")
    with pytest.raises(W.WitnessError, match="have one key"):
        w.root(quorum=quorum, ids=ids)
    # the control: the same quorum of witnesses that are not one another
    if quorum == 2 and len(ids) == 2:
        w.witness("w3")
        assert w.verify(root=w.root(quorum=2, ids=("w1", "w3"))).ok


@settings(max_examples=60, deadline=None, derandomize=True, database=None)
@given(n=st.integers(3, 12), cut=st.integers(1, 12), tamper=st.integers(1, 12),
       witnessed=st.integers(0, 12))
def test_detection_is_exactly_the_witnessed_prefix(tmp_path_factory, n, cut,
                                                   tamper, witnessed):
    """Whatever is cut or rewritten AT OR BELOW a cosigned position is
    detected; what happened after it is not, and the report says how many
    records that is."""
    w = World(tmp_path_factory.mktemp("p"), n=n)
    head = n - 1
    witnessed = min(witnessed, head)
    if witnessed:
        w.witness(upto=witnessed)
    keep = min(cut, n)
    if tamper < keep:
        _rewrite(w.log, tamper)
    if keep < n:
        _truncate_with_its_witness(w.log, keep)
    rep = w.verify()
    harmed = keep - 1 < witnessed or (tamper < keep and tamper <= witnessed)
    if witnessed:
        assert (not rep.ok) == harmed, (rep.problems, keep, tamper)
    else:
        assert rep.witnessed_through == -1 and not rep.ok


# -------------------------------------- two requests at once (AUD-274)
def _at_once(monkeypatch, cls, store, *requests) -> list:
    """The requests, each on a thread of its own, and what each was answered.
    Whoever comes to record what it was shown waits there for the other, for
    as long as one that is kept out may be taken to be."""
    both, was = threading.Barrier(len(requests)), getattr(cls, store)

    def slow(self, cp):
        try:
            both.wait(timeout=0.5)
        except threading.BrokenBarrierError:
            pass                    # the other is not let in, and that is it
        return was(self, cp)
    monkeypatch.setattr(cls, store, slow)
    said: list = []

    def ask(request):
        try:
            said.append(request())
        except W.WitnessError as exc:
            said.append(exc)
    threads = [threading.Thread(target=ask, args=(r,)) for r in requests]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert len(said) == len(requests), "one of them was never answered"
    return sorted(said, key=lambda x: isinstance(x, Exception))


def test_two_sides_of_a_fork_shown_at_once_are_not_both_cosigned(
        tmp_path, monkeypatch):
    """It read its last checkpoint, asked, and recorded, with nothing between
    two requests: both sides extended what it had read."""
    a, b = World(tmp_path / "a", n=3), World(tmp_path / "b", n=0,
                                             witnesses=())
    shutil.copytree(a.tmp, b.tmp, dirs_exist_ok=True)
    a.append(2)
    b.log.append(actor="writer", action="note.fixture", target="other",
                 payload={})
    wit = a.witnesses["w1"]

    def shown(w, upto):
        ev = w.events()
        return lambda: wit.add_checkpoint(w.checkpoint_at(upto),
                                          W.proof_records(ev, 0, upto))
    given, refused = _at_once(monkeypatch, W.Witness, "_store",
                              shown(a, 3), shown(b, 3))
    assert isinstance(given, W.Cosignature)
    assert isinstance(refused, W.Fork), refused
    assert wit.latest(given.checkpoint.origin).checkpoint == given.checkpoint


def test_a_witness_is_provisioned_once_by_two_at_once(tmp_path, monkeypatch):
    w = World(tmp_path, witnesses=())
    wit = W.Witness("w1", key("w1"), tmp_path / "state", clock=w.clock)
    done, refused = _at_once(
        monkeypatch, W.Witness, "_store",
        *[lambda: wit.provision(w.checkpoint_at(0))] * 2)
    assert done is None and "already witnesses" in str(refused)
