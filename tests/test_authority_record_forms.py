"""An authority record is read in the form its writers write it.

AUD-184. The authority store read a record's dependencies by iterating what
it was given: a string as its characters and a dict as its keys, on replay
and through create() and add_dependency(), and an iterator was spent by the
writers' existence check, so the record was written depending on nothing.
The learned-model ledger's register() did the same one level up. On replay
the store took a dependency of a record on itself, which add_dependency()
refuses, and evidence given as a list of pairs. The second reader refused
the string, the dict and the pairs at a create, so the readers disagreed,
and took the self-dependency.

AUD-185. The store took a record's id, kind, policy and stale reason, and
an idempotency key, as whatever was recorded. Its snapshot sorts ids and
keys, so one record named by a number, or one key that was a number (which
create() and transition() also wrote), and the snapshot, the state digest
and the comparison with the second reader raised TypeError. A kind or a
policy that was a number, a list or empty was held by both readers.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate.authority import Role, State  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.learned_lifecycle import (  # noqa: E402
    LearnedLedger, LedgerError,
)
from agent_substrate.reconstruct import compare, reconstruct  # noqa: E402
from agent_substrate.store import (  # noqa: E402
    ACT_CREATE, ACT_DEPEND, ACT_TRANSITION, AuthorityStore, StoreError,
)

D = "a" * 64


def _history(tmp_path, *records) -> Path:
    """Records 'a', 'b' and 'r0', written by the store's own writer, then
    ``records`` appended as they stand: (actor, action, target, payload)."""
    path = tmp_path / "log.jsonl"
    store = AuthorityStore(EventLog(path)).load()
    for rid in ("a", "b", "r0"):
        store.create(record_id=rid, kind="claim", proposer="p1",
                     idempotency_key=f"k-{rid}")
    for actor, action, target, payload in records:
        EventLog(path).append(actor=actor, action=action, target=target,
                              payload=payload)
    return path


def _create(rid="n", **change):
    p = {"record_id": rid, "kind": "claim", "proposer": "p1",
         "state": "PROPOSED", "evidence": {}, "depends_on": [],
         "policy_id": None, "idempotency_key": None}
    p.update(change)
    return ("p1", ACT_CREATE, "n", p)


def _depend(rid, deps):
    return ("SYSTEM", ACT_DEPEND, rid, {"record_id": rid, "depends_on": deps})


def _move(rid="a", **change):
    p = {"record_id": rid, "src": "PROPOSED", "dst": "UNDER_REVIEW",
         "role": "VERIFIER", "evidence": {}, "policy_id": None,
         "stale_reason": None, "idempotency_key": None}
    p.update(change)
    return ("v1", ACT_TRANSITION, rid, p)


def _load(path):
    return AuthorityStore(EventLog(path)).load()


def _noted(path, seq: int = 3):
    """What the second reader says about the record at ``seq``."""
    out = reconstruct(EventLog(path))
    return [a for a in out.anomalies + out.unauthorized
            if a.startswith(f"seq {seq}:")], out


# ---- AUD-184: a list of record ids, and a mapping of evidence -----------

@pytest.fixture
def store(tmp_path):
    s = AuthorityStore(EventLog(tmp_path / "w.jsonl")).load()
    for rid in ("a", "b", "r0"):
        s.create(record_id=rid, kind="claim", proposer="p1")
    return s


@pytest.mark.parametrize("record, value", [
    ("create", {"a": 1}),
    ("create", "ab"),
    ("depend", {"a": 1}),
    ("depend", "ab"),
])
def test_dependencies_given_as_a_dict_or_a_string_are_refused_on_replay(
        tmp_path, record, value):
    """'ab' was the records 'a' and 'b', and a dict its keys; the second
    reader refused both, so the two readers disagreed."""
    rec = (_create(depends_on=value) if record == "create"
           else _depend("r0", value))
    path = _history(tmp_path, rec)
    with pytest.raises(StoreError, match="list of record ids"):
        _load(path)
    notes, _ = _noted(path)
    assert notes, "the second reader no longer refuses it"


def test_a_record_made_to_depend_on_itself_is_refused_by_both_readers(
        tmp_path):
    """add_dependency() refuses it; both replays took it."""
    path = _history(tmp_path, _depend("r0", ["r0"]))
    with pytest.raises(StoreError, match="itself"):
        _load(path)
    notes, out = _noted(path)
    assert any("itself" in n for n in notes), out.anomalies
    assert out.records["r0"]["depends_on"] == []


def test_evidence_given_as_pairs_is_refused_on_replay(tmp_path):
    """dict() made a list of pairs a mapping; the second reader refused
    the record."""
    path = _history(tmp_path, _create(evidence=[["report", D]]))
    with pytest.raises(StoreError, match="not a mapping"):
        _load(path)
    notes, _ = _noted(path)
    assert any("not a mapping" in n for n in notes)


@pytest.mark.parametrize("given", [
    lambda: "ab", lambda: {"a": 1}, lambda: iter(["a"]),
], ids=["string", "dict", "iterator"])
def test_create_takes_its_dependencies_as_a_list(store, given):
    """An iterator was spent by the existence check, and the record was
    written depending on nothing."""
    with pytest.raises(StoreError, match="list of record ids"):
        store.create(record_id="n", kind="claim", proposer="p1",
                     depends_on=given())
    assert "n" not in store.all_records()


@pytest.mark.parametrize("given", [
    lambda: "ab", lambda: {"a": 1}, lambda: iter(["a"]),
], ids=["string", "dict", "iterator"])
def test_add_dependency_takes_its_dependencies_as_a_list(store, given):
    with pytest.raises(StoreError, match="list of record ids"):
        store.add_dependency(record_id="r0", depends_on=given())
    assert store.get("r0").depends_on == ()


def test_the_learned_ledger_reads_its_dependencies_once(tmp_path):
    """register() checked its links over the iterator, then recorded what
    was left of it: nothing."""
    ev = EvidenceStore(tmp_path / "evidence")
    store = AuthorityStore(EventLog(tmp_path / "log.jsonl"),
                           evidence=ev).load()
    led = LearnedLedger(store, ev)
    up = led.register({"schema": "scientific-moe-model-manifest/1",
                       "configuration_digest": "c"}, actor="p")
    with pytest.raises(LedgerError, match="list of record ids"):
        led.register({"schema": "scientific-moe-distributed/1", "n": 1},
                     actor="p", depends_on=iter([up]))
    rid = led.register({"schema": "scientific-moe-distributed/1", "n": 2},
                       actor="p", depends_on=[up])
    assert store.get(rid).depends_on == (up,)


def test_a_list_or_a_tuple_is_what_it_was(tmp_path, store):
    """CONTROL: dependencies as a list or a tuple, and evidence as a
    mapping, are written, replayed and read alike by both readers."""
    store.create(record_id="n", kind="claim", proposer="p1",
                 depends_on=["a"], evidence={"report": D})
    store.add_dependency(record_id="n", depends_on=("b",))
    again = _load(store.log.path)
    assert again.get("n").depends_on == ("a", "b")
    assert again.get("n").evidence == {"report": D}
    assert compare(again, reconstruct(EventLog(store.log.path))) == ()


# ---- AUD-185: an id, a kind, a policy, a reason and a key ---------------

@pytest.mark.parametrize("rid", [5, True, None, ""])
def test_a_record_named_by_anything_but_a_string_is_refused(tmp_path, rid):
    """Held, a record named by a number made the snapshot, the state digest
    and the comparison with the second reader raise TypeError."""
    path = _history(tmp_path, _create(rid=rid))
    with pytest.raises(StoreError, match="record id"):
        _load(path)
    notes, out = _noted(path)
    assert notes and rid not in out.records, out.anomalies


@pytest.mark.parametrize("kind", [5, ["claim"], ""])
def test_a_kind_that_is_not_a_name_is_refused_by_both_readers(tmp_path,
                                                             kind):
    path = _history(tmp_path, _create(kind=kind))
    with pytest.raises(StoreError, match="kind"):
        _load(path)
    notes, out = _noted(path)
    assert notes and "n" not in out.records, out.anomalies


def test_a_create_with_no_kind_is_refused_by_the_second_reader(tmp_path):
    """The store refused it (its kind is read by name); the second reader
    held a record of kind None."""
    rec = _create()
    del rec[3]["kind"]
    path = _history(tmp_path, rec)
    with pytest.raises(StoreError):
        _load(path)
    notes, out = _noted(path)
    assert notes and "n" not in out.records, out.anomalies


@pytest.mark.parametrize("rec", [
    _create(policy_id=5), _create(policy_id=""), _create(policy_id=["p"]),
    _move(policy_id=5), _move(policy_id=["p"]),
], ids=["create-5", "create-empty", "create-list", "move-5", "move-list"])
def test_a_policy_that_is_not_an_id_is_refused_by_both_readers(tmp_path,
                                                              rec):
    """I5 asks whether a promotion names a policy; 5 did."""
    path = _history(tmp_path, rec)
    with pytest.raises(StoreError, match="names the policy"):
        _load(path)
    notes, _ = _noted(path)
    assert notes


def test_a_stale_reason_that_is_not_a_string_is_refused_by_both_readers(
        tmp_path):
    path = _history(tmp_path, _move(stale_reason=5))
    with pytest.raises(StoreError, match="stale reason"):
        _load(path)
    notes, out = _noted(path)
    assert notes and out.records["a"]["state"] == "PROPOSED"


@pytest.mark.parametrize("rec", [
    _create(idempotency_key=5), _move(idempotency_key=1.5),
], ids=["create", "move"])
def test_an_idempotency_key_that_is_not_a_string_is_refused(tmp_path, rec):
    """Held beside the writer's string keys, the snapshot could not sort
    it, and raised TypeError."""
    path = _history(tmp_path, rec)
    with pytest.raises(StoreError, match="idempotency key"):
        _load(path)
    notes, _ = _noted(path)
    assert notes


@pytest.mark.parametrize("call,why", [
    (lambda s: s.create(record_id="", kind="claim", proposer="p1"),
     "a record id is a non-empty string"),
    (lambda s: s.create(record_id="n", kind=5, proposer="p1"),
     "'n': a kind is a non-empty string, not 5"),
    (lambda s: s.create(record_id="n", kind="", proposer="p1"),
     "'n': a kind is a non-empty string, not ''"),
    (lambda s: s.create(record_id="n", kind="claim", proposer="p1",
                        policy_id=5), "'n' names the policy 5"),
    (lambda s: s.create(record_id="n", kind="claim", proposer="p1",
                        policy_id=""), "'n' names the policy ''"),
    (lambda s: s.create(record_id="n", kind="claim", proposer="p1",
                        idempotency_key=5), "an idempotency key is a string"),
    (lambda s: s.transition(record_id="a", dst=State.UNDER_REVIEW,
                            actor="v1", role=Role.VERIFIER, policy_id=5),
     "'a' names the policy 5"),
    (lambda s: s.transition(record_id="a", dst=State.UNDER_REVIEW,
                            actor="v1", role=Role.VERIFIER, stale_reason=5),
     "'a': a stale reason is a string, not int"),
    (lambda s: s.transition(record_id="a", dst=State.UNDER_REVIEW,
                            actor="v1", role=Role.VERIFIER,
                            idempotency_key=7),
     "an idempotency key is a string"),
], ids=["empty-id", "kind-5", "kind-empty", "policy-5", "policy-empty",
        "key-5", "move-policy-5", "move-reason-5", "move-key-7"])
def test_the_writers_refuse_what_the_replay_refuses(store, call, why):
    """Written, each was a record its own replay now refuses; the key, a
    snapshot that raised TypeError. Each in the writer's own words: the
    replay's rules, asked next, speak of a record at a position the log does
    not have."""
    before = store.log.verify()
    with pytest.raises(StoreError, match="^" + why):
        call(store)
    assert store.log.verify().head_seq == before.head_seq
    store.snapshot()


def test_the_writers_records_are_read_back_alike(store):
    """CONTROL: what the writers write, with a policy, a stale reason's
    absence and string keys, reloads, snapshots, and both readers agree."""
    store.create(record_id="n", kind="claim", proposer="p1",
                 policy_id="pol", idempotency_key="k-n")
    store.transition(record_id="n", dst=State.UNDER_REVIEW, actor="v1",
                     role=Role.VERIFIER, idempotency_key="k-m")
    again = _load(store.log.path)
    assert again.snapshot()["applied_keys"]["k-n"] == "n"
    assert again.state_digest() == store.state_digest()
    assert compare(again, reconstruct(EventLog(store.log.path))) == ()
