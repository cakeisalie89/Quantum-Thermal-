"""Who the parties of a record are, for a record of any kind (AUD-341).

A verdict on a claim is a second party's, and so is its promotion. Of a
scientific result every reader asks the directory who its parties are; of
every other record they compared two names. An agent registered twice took up,
verified and promoted what it had proposed, a party that had left did, and one
that was registered to do something else.

Each case is written twice: by the store, which refuses it, and past it, for
the readers of a history that nobody wrote through the store.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate.agents import (  # noqa: E402
    AgentDirectory, AgentRole as A, PrincipalKind, identity,
)
from agent_substrate.audit import AuditIndex  # noqa: E402
from agent_substrate.authority import Role, State  # noqa: E402
from agent_substrate.checkpoint import CheckpointStore  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.reconstruct import reconstruct  # noqa: E402
from agent_substrate.store import AuthorityStore, StoreError  # noqa: E402

D = {n: f"{n:x}" * 64 for n in range(1, 7)}
#: instance -> the agent it is a run of, and what it is registered to do
THREE = {"alice": ("one", A.PROPOSER), "vera": ("two", A.VERIFIER),
         "pam": ("three", A.AUDITOR)}


def _told(log: EventLog, who: dict, left: tuple = ()) -> None:
    d = AgentDirectory(log)
    for name, (agent, role) in who.items():
        d.register(identity(agent_id=agent, instance_id=name,
                            kind=PrincipalKind.AGENT, roles={role}),
                   by="system")
    for name in left:
        d.retire(name, by="system", reason="gone")


def _walk(store: AuthorityStore, rid: str, proposer: str, verifier: str,
          promoter: str) -> None:
    store.create(record_id=rid, kind="claim", proposer=proposer,
                 evidence={"source": D[1]})
    for dst, who, role, ev in (
            (State.UNDER_REVIEW, verifier, Role.VERIFIER, {}),
            (State.VERIFIED, verifier, Role.VERIFIER,
             {"verification_report": D[2]}),
            (State.PROMOTED, promoter, Role.PROMOTER, {"policy_id": "p"})):
        store.transition(record_id=rid, dst=dst, actor=who, role=role,
                         evidence=ev, policy_id="p")


def _moves(store: AuthorityStore) -> None:
    """A claim proposed, taken up, verified, promoted and made to rest on
    another, whose parties nobody has registered."""
    _walk(store, "base", "a", "b", "c")
    _walk(store, "r", "alice", "vera", "pam")
    store.add_dependency(record_id="r", depends_on=("base",), actor="pam")


def _twice(**who) -> dict:
    return {**THREE, **who}


#: name -> (who is registered, who had left, the state the record is left in
#: by a reader that does not take the move, which move that is, why)
CASES = {
    "the verifier is another run of the proposer's agent": (
        _twice(vera=("one", A.VERIFIER)), (), "PROPOSED",
        "-> UNDER_REVIEW by 'vera'", "run of agent 'one', as "),
    "the promoter is another run of it": (
        _twice(pam=("one", A.AUDITOR)), (), "VERIFIED",
        "-> PROMOTED by 'pam'", "run of agent 'one', as "),
    "the verifier is registered to do something else": (
        _twice(vera=("two", A.EXECUTOR)), (), "PROPOSED",
        "-> UNDER_REVIEW by 'vera'", "registered "),
    "the proposer is registered to do something else": (
        _twice(alice=("one", A.EXECUTOR)), (), None,
        "by 'alice'", "registered "),
    "the proposer had left": (
        THREE, ("alice",), None, "by 'alice'", "had left at seq 3"),
    "the verifier had left": (
        THREE, ("vera",), "PROPOSED", "-> UNDER_REVIEW by 'vera'",
        "had left at seq 3"),
    "the promoter had left": (
        THREE, ("pam",), "VERIFIED", "-> PROMOTED by 'pam'",
        "had left at seq 3"),
}


@pytest.fixture(scope="module")
def written(tmp_path_factory) -> list:
    """What the store writes of the claim where nobody is registered: each
    name is a party of its own there."""
    log = EventLog(tmp_path_factory.mktemp("w") / "log.jsonl")
    _moves(AuthorityStore(log).load())
    return log.read_verified()[1]


def _past_the_store(path: Path, who: dict, left: tuple, written) -> EventLog:
    log = EventLog(path)
    _told(log, who, left)
    for ev in written:
        log.append(actor=ev.actor, action=ev.action, target=ev.target,
                   payload=ev.payload)
    return log


def _gaps(log: EventLog) -> tuple:
    return AuditIndex.from_log(log).explain_record("r").gaps


def test_three_parties_are_taken_by_every_reader(tmp_path, written):
    log = _past_the_store(tmp_path / "l", THREE, (), written)
    assert AuthorityStore(log).load().get("r").state is State.PROMOTED
    r = reconstruct(log)
    assert r.records["r"]["state"] == "PROMOTED"
    assert (r.unauthorized, r.anomalies, _gaps(log)) == ([], [], ())


@pytest.mark.parametrize("case", sorted(CASES))
def test_the_store_writes_no_move_of_one_who_is_no_other_party(tmp_path,
                                                               case):
    who, left, state, move, why = CASES[case]
    log = EventLog(tmp_path / "l")
    _told(log, who, left)
    store = AuthorityStore(log).load()
    with pytest.raises(StoreError) as refused:
        _moves(store)
    assert move in str(refused.value) and why in str(refused.value)
    now = AuthorityStore(log).load().all_records().get("r")
    assert (None if now is None else now.state.value) == state


@pytest.mark.parametrize("case", sorted(CASES))
def test_no_reader_takes_the_move_from_a_history(tmp_path, written, case):
    who, left, state, move, why = CASES[case]
    log = _past_the_store(tmp_path / "l", who, left, written)
    with pytest.raises(StoreError) as refused:
        AuthorityStore(log).load()
    assert move in str(refused.value) and why in str(refused.value)
    r = reconstruct(log)
    assert (r.records.get("r") or {}).get("state") == state
    assert any(move in u and why in u for u in r.unauthorized), r.unauthorized
    assert any(move in g and why in g for g in _gaps(log)), _gaps(log)


def test_what_a_party_did_before_it_left_stands(tmp_path, written):
    log = EventLog(tmp_path / "l")
    _told(log, THREE)
    for ev in written:
        log.append(actor=ev.actor, action=ev.action, target=ev.target,
                   payload=ev.payload)
    d = AgentDirectory(log)
    for name in THREE:
        d.retire(name, by="system", reason="gone")
    assert AuthorityStore(log).load().get("r").state is State.PROMOTED
    assert reconstruct(log).records["r"]["state"] == "PROMOTED"
    assert _gaps(log) == ()


def test_one_registered_later_was_nobodys_run_before(tmp_path, written):
    """The directory is asked as it stood where the move was written."""
    log = EventLog(tmp_path / "l")
    for ev in written:
        log.append(actor=ev.actor, action=ev.action, target=ev.target,
                   payload=ev.payload)
    _told(log, _twice(vera=("one", A.VERIFIER), pam=("one", A.AUDITOR)))
    assert AuthorityStore(log).load().get("r").state is State.PROMOTED
    assert reconstruct(log).records["r"]["state"] == "PROMOTED"
    assert _gaps(log) == ()


def test_one_that_had_left_says_nothing_of_what_a_record_rests_on(tmp_path,
                                                                 written):
    """A dependency is never taken away, and one on a record that does not
    stand takes a promoted record out of the canonical set."""
    log = EventLog(tmp_path / "l")
    _told(log, THREE)
    for ev in written[:-1]:
        log.append(actor=ev.actor, action=ev.action, target=ev.target,
                   payload=ev.payload)
    AgentDirectory(log).retire("pam", by="system", reason="gone")
    at = len(log.read_verified()[1]) - 1
    store = AuthorityStore(log).load()
    with pytest.raises(StoreError, match=f"'pam', who had left at seq {at}"):
        store.add_dependency(record_id="r", depends_on=("base",), actor="pam")
    assert "r" in AuthorityStore(log).load().canonical()
    ev = written[-1]
    log.append(actor=ev.actor, action=ev.action, target=ev.target,
               payload=ev.payload)
    with pytest.raises(StoreError, match=f"'pam', who had left at seq {at}"):
        AuthorityStore(log).load()
    r = reconstruct(log)
    assert r.records["r"]["depends_on"] == []
    assert any(f"who had left at seq {at}" in u for u in r.unauthorized)
    assert any(f"by 'pam', who had left at seq {at}" in g
               for g in _gaps(log)), _gaps(log)


def test_a_withdrawal_may_be_the_proposer_s_agent_s(tmp_path, written):
    """The lifecycle asks a second party of a verdict and of a promotion. That
    a record is withdrawn may be anybody's to say who holds the role."""
    log = _past_the_store(tmp_path / "l", _twice(ann=("one", A.AUDITOR)), (),
                          written)
    AuthorityStore(log).load().transition(
        record_id="r", dst=State.REVOKED, actor="ann", role=Role.PROMOTER,
        evidence={"revocation_reason": D[4]})
    assert AuthorityStore(log).load().get("r").state is State.REVOKED
    r = reconstruct(log)
    assert (r.records["r"]["state"], r.unauthorized) == ("REVOKED", [])
    assert _gaps(log) == ()


def test_a_load_from_a_checkpoint_knows_who_each_party_is(tmp_path):
    """It folds what comes after the checkpoint, and the directory's records
    came before it."""
    log, blobs = EventLog(tmp_path / "l"), EvidenceStore(tmp_path / "blobs")
    _told(log, _twice(pam=("one", A.AUDITOR), gone=("four", A.AUDITOR)),
          ("gone",))
    source, report = blobs.put(b"source"), blobs.put(b"report")
    store = AuthorityStore(log, evidence=blobs).load()
    store.create(record_id="r", kind="claim", proposer="alice",
                 evidence={"source": source})
    for dst, ev in ((State.UNDER_REVIEW, {}),
                    (State.VERIFIED, {"verification_report": report})):
        store.transition(record_id="r", dst=dst, actor="vera",
                         role=Role.VERIFIER, evidence=ev)
    cps = CheckpointStore(tmp_path / "cp")
    store.checkpoint(cps)
    cheap = AuthorityStore.load_from(log, cps, blobs=blobs, evidence=blobs)
    assert cheap.checkpoint_refusal is None
    assert cheap.loaded_prefix_verified is False
    assert cheap.snapshot() == AuthorityStore(
        log, evidence=blobs).load().snapshot()
    for who, why in (("pam", "another run of agent 'one', as is 'alice'"),
                     ("gone", "who had left at seq 4")):
        with pytest.raises(StoreError, match=f"by '{who}', {why}"):
            cheap.transition(record_id="r", dst=State.PROMOTED, actor=who,
                             role=Role.PROMOTER, policy_id="p",
                             evidence={"policy_id": "p"})


@pytest.mark.parametrize("name,moves,why", [
    ("a promotion of what nobody verified", [
        ("PROPOSED", "UNDER_REVIEW", "vera", "VERIFIER", {}),
        ("UNDER_REVIEW", "VERIFIED", "vera", "VERIFIER", {}),
        ("VERIFIED", "PROMOTED", "pam", "PROMOTER", {"policy_id": "p"})],
     "VERIFIED -> PROMOTED requires evidence ['verification_report'], and "
     "the record does not carry it (I6)"),
    ("a verdict on the report that it had", [
        ("PROPOSED", "UNDER_REVIEW", "vera", "VERIFIER", {}),
        ("UNDER_REVIEW", "VERIFIED", "vera", "VERIFIER",
         {"verification_report": D[2]}),
        ("VERIFIED", "STALE", "SYSTEM", "SYSTEM", {"invalidated_by": D[3]}),
        ("STALE", "UNDER_REVIEW", "vera", "VERIFIER", {}),
        ("UNDER_REVIEW", "VERIFIED", "vera", "VERIFIER", {})],
     "UNDER_REVIEW -> VERIFIED brings no ['verification_report'] of its own"),
])
def test_the_auditor_asks_for_all_that_a_record_cites_by_then(
        tmp_path, name, moves, why):
    """It asked each move for the evidence of its edge, and not the record:
    a promotion that left the verdict's report where it was had a hole, and
    every claim that was promoted as it should be."""
    log = EventLog(tmp_path / "l")
    AuthorityStore(log).load().create(record_id="r", kind="claim",
                                      proposer="alice",
                                      evidence={"source": D[1]})
    for src, dst, who, role, ev in moves:
        log.append(actor=who, action="record.transition", target="r",
                   payload={"record_id": "r", "src": src, "dst": dst,
                            "role": role, "evidence": ev, "policy_id": "p",
                            "stale_reason": None, "edge_reason": "",
                            "idempotency_key": None})
    assert [g for g in _gaps(log) if why in g], _gaps(log)
    with pytest.raises(StoreError):
        AuthorityStore(log).load()
