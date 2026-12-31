"""Proof-carrying decisions (Assurance D).

A decision's justification is derived from the verified history as it stood
at the decision: the proposal it answered and the model call and budget
behind it, the context and the policy in force, who proposed and who
decided, the evidence it cites and whether those bytes are held, the state
of what it depends on, and what it changed. An independent verifier -- in a
process that cannot import the primary reducers -- recalculates all of it
from the log on disk and compares; it never uses the proof's own claims.

The decisions here are real: the Gate C objective run end to end, whose
reviewer's VERIFIED decision and whose ledger's SUPPORTED verdict are each
proved, and then attacked.
"""
from __future__ import annotations

import copy
import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
for _p in (str(ROOT), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_research_loop as RL  # noqa: E402

from agent_substrate import proposals as PR  # noqa: E402
from agent_substrate import research as R  # noqa: E402
from agent_substrate import research_loop as L  # noqa: E402
from agent_substrate.agents import AgentDirectory  # noqa: E402
from agent_substrate.authority import Role, State  # noqa: E402
from agent_substrate.canonical import digest  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.policy import PolicyStore  # noqa: E402
from agent_substrate.reconstruct import (  # noqa: E402
    PROOF_SCHEMA, derive_decision_proof, reconstruct,
    reconstruct_subsystems, reconstruct_tasks, verify_decision_proof,
)
from agent_substrate.separate_verify import (  # noqa: E402
    verify_in_separate_process,
)
from agent_substrate.store import AuthorityStore  # noqa: E402


#: An agent that does nothing, registered before the run. Where its record
#: stands a test puts another.
SPARE = "a-bystander"


class Decided:
    """A finished Gate C history, and its two critical decisions."""

    def __init__(self, w):
        self.w = w
        self.evidence = w.base / "evidence"
        evs = w.events()
        self.verified = next(e for e in evs if e.action == "record.transition"
                             and e.payload.get("dst") == "VERIFIED")
        self.verdict = next(e for e in evs if e.action == "research.status"
                            and e.payload.get("status") == "SUPPORTED")

    def proof(self, ev):
        return derive_decision_proof(self.w.log, ev.seq,
                                     evidence=EvidenceStore(self.evidence))

    def verify(self, proof):
        return verify_decision_proof(self.w.log, proof,
                                     evidence=EvidenceStore(self.evidence))


@pytest.fixture(scope="module")
def decided():
    w = RL.World("decision-proof", L.scripted_agent(
        hypothesis=RL.hypothesis(), run=RL.SLAB["request"]))
    AgentDirectory(w.log).load().register(RL.identity(
        agent_id=SPARE, instance_id=SPARE, kind=RL.PrincipalKind.AGENT,
        roles={RL.AgentRole.PROPOSER}), by="system")
    assert w.controller().run("slab-q").status == "CONCLUDED"
    yield Decided(w)
    w.clean()


# ------------------------------------------------------- honest decisions

def test_a_reviewer_s_decision_carries_its_whole_justification(decided):
    p = decided.proof(decided.verified)
    assert p["schema"] == PROOF_SCHEMA and p["accepted"] is True
    assert p["decision"]["outcome"] == "VERIFIED"
    assert p["separation_of_duties"]["distinct"] is True
    assert p["record"]["admission"] == "ADMITTED"
    assert set(p["evidence_held"]) == {"result_bundle", "run_identity",
                                       "verification_report"}
    assert all(p["evidence_held"].values())
    run = p["execution"]
    assert run["executor"] and run["task_verifier"] and run["capabilities"]
    chain = run["proposal"]
    assert chain["kind"] == "MODEL_RUN" and chain["agent_id"] == RL.AGENT
    assert chain["bound_by"] == RL.AGENT
    assert chain["inference"]["granted"] and \
        chain["inference"]["outcome"] == "OK"
    assert chain["context"]["policy_identity"] == "research.default@1"
    assert chain["context"]["policy_in_force"] is True
    assert decided.verify(p) == []


def test_a_verdict_carries_its_basis_and_the_proposal_behind_it(decided):
    p = decided.proof(decided.verdict)
    assert p["accepted"] and p["decision"]["outcome"] == "SUPPORTED"
    [b] = p["basis"]
    assert b["record_state"] == "VERIFIED" and b["bundle_held"]
    assert p["proposal"]["kind"] == "HYPOTHESIS"
    assert decided.verify(p) == []


def test_the_proof_agrees_with_the_primary_projections(decided):
    """The proof is the SECOND reader's account; the primary readers must
    say the same, or one of the two is wrong."""
    w = decided.w
    p = decided.proof(decided.verified)
    rec = AuthorityStore(w.log).load().get(p["record"]["record_id"])
    assert (rec.state.value, rec.proposer, rec.policy_id) == (
        "VERIFIED", p["record"]["proposer"], p["record"]["policy_id"])
    assert dict(rec.evidence) == p["record"]["evidence"]
    store = EvidenceStore(decided.evidence)
    assert all(store.contains(d) for d in rec.evidence.values())
    chain = p["execution"]["proposal"]
    got = PR.received(w.log)[chain["proposal_id"]]
    assert (got["agent_id"], got["kind"], got["digest"]) == (
        chain["agent_id"], chain["kind"], chain["envelope_digest"])
    gw = w._gateway()
    out = gw.outcome(chain["inference"]["request_id"])
    assert out.ok and out.attempt == chain["inference"]["attempt"]
    assert PolicyStore(w.log).load().in_force(
        "research.default").identity == chain["context"]["policy_identity"]
    verdict = decided.proof(decided.verdict)
    led = R.ResearchLedger(w.log).load()
    assert led.get("h1").status == verdict["decision"]["outcome"]
    assert list(led.get("h1").basis) == [
        b["observation_id"] for b in verdict["basis"]]


def test_an_honest_proof_verifies_in_a_process_that_cannot_cheat(decided):
    for ev in (decided.verified, decided.verdict):
        got = verify_in_separate_process(
            decided.w.base / "log.jsonl", proof=decided.proof(ev),
            evidence_root=decided.evidence)
        assert got.ok, (got.reason, got.findings)


# ------------------------------------------------------- forged proofs

def _set(d, path, value):
    *head, last = path.split(".")
    for k in head:
        d = d[int(k)] if isinstance(d, list) else d[k]
    if value is _DROP:
        del d[last]
    else:
        d[last] = value


_DROP = object()

FORGERIES = [
    # (decision, field, forged value, what the verifier must name)
    ("verified", "decision.actor", "the-owner", "decision.actor"),
    ("verified", "decision.outcome", "PROMOTED", "decision.outcome"),
    ("verified", "head.hash", "0" * 64, "head.hash"),
    ("verified", "record.evidence.verification_report", "f" * 64,
     "record.evidence.verification_report"),
    ("verified", "separation_of_duties.decider", "ai-researcher",
     "separation_of_duties.decider"),
    ("verified", "execution.proposal", None, "execution.proposal"),
    ("verified", "execution.proposal.context.policy_identity",
     "research.default@0", "policy_identity"),
    ("verified", "execution.proposal.inference.budget_id", "unlimited",
     "budget_id"),
    ("verified", "execution.capabilities", ["cap-root"],
     "execution.capabilities"),
    ("verified", "record.depends_on", {"rec-x": "VERIFIED"},
     "record.depends_on"),
    ("verified", "evidence_held", _DROP, "evidence_held: missing"),
    ("verified", "reviewer_approval", "signed by the owner",
     "reviewer_approval: in the proof, and nowhere in the history"),
    ("verdict", "basis.0.record_state", "PROMOTED", "record_state"),
    ("verdict", "basis.0.values.T_at_half.value", 1.0, "values"),
    ("verdict", "hypothesis.prediction.value", 10.0, "prediction"),
    ("verdict", "proposal.agent_id", "the-owner", "agent_id"),
]


@pytest.mark.parametrize("which, path, value, named", FORGERIES,
                         ids=[f"{f[0]}:{f[1]}" for f in FORGERIES])
def test_a_forged_proof_does_not_pass(decided, which, path, value, named):
    proof = copy.deepcopy(decided.proof(getattr(decided, which)))
    _set(proof, path, value)
    found = decided.verify(proof)
    assert found and any(named in f for f in found), found


def test_a_forged_proof_does_not_pass_in_the_separate_process(decided):
    proof = copy.deepcopy(decided.proof(decided.verified))
    proof["separation_of_duties"]["decider"] = "ai-researcher"
    got = verify_in_separate_process(
        decided.w.base / "log.jsonl", proof=proof,
        evidence_root=decided.evidence)
    assert not got.ok and got.exit_status == 1
    assert any("decider" in f for f in got.findings)


@pytest.mark.parametrize("proof, why", [
    ({}, "not a decision-proof/1"),
    ({"schema": PROOF_SCHEMA, "decision": {"seq": True}}, "no decision"),
    ({"schema": PROOF_SCHEMA, "decision": {"seq": 10**9}}, "no record"),
])
def test_a_proof_of_nothing_is_refused(decided, proof, why):
    assert any(why in f for f in decided.verify(proof))


def test_a_proof_of_an_event_that_decides_nothing_is_refused(decided):
    ev = next(e for e in decided.w.events()
              if e.action == "inference.dispatch")
    found = decided.verify({"schema": PROOF_SCHEMA,
                            "decision": {"seq": ev.seq}})
    assert any("not a decision" in f for f in found)


# ------------------------------------- decisions whose HONEST proof fails

def _copy_history(decided, tmp_path):
    shutil.copytree(decided.w.base / "evidence", tmp_path / "evidence")
    shutil.copy(decided.w.base / "log.jsonl", tmp_path / "log.jsonl")
    return EventLog(tmp_path / "log.jsonl"), tmp_path / "evidence"


def test_a_decision_whose_evidence_is_gone_fails_its_conditions(decided,
                                                                 tmp_path):
    log, evidence = _copy_history(decided, tmp_path)
    report = decided.verified.payload["evidence"]["verification_report"]
    (evidence / report[:2] / report[2:]).unlink()
    proof = derive_decision_proof(log, decided.verified.seq,
                                  evidence=EvidenceStore(evidence))
    found = verify_decision_proof(log, proof,
                                  evidence=EvidenceStore(evidence))
    assert any("not held" in f for f in found), found


def test_a_decision_the_gates_refuse_cannot_be_proved_sound(decided,
                                                            tmp_path):
    """A transition appended around the store -- the proposer verifying its
    own claim -- is recorded, and its honest proof says so."""
    log, evidence = _copy_history(decided, tmp_path)
    store = AuthorityStore(log).load()
    store.create(record_id="claim-x", kind="claim", proposer="mallory")
    store.transition(record_id="claim-x", dst=State.UNDER_REVIEW,
                     actor="bob", role=Role.VERIFIER)
    forged = log.append(actor="mallory", action="record.transition",
                        target="claim-x", payload={
                            "record_id": "claim-x", "src": "UNDER_REVIEW",
                            "dst": "VERIFIED", "role": "VERIFIER",
                            "evidence": {"verification_report": "a" * 64},
                            "policy_id": None})
    proof = derive_decision_proof(log, forged.seq,
                                  evidence=EvidenceStore(evidence))
    assert proof["accepted"] is False
    found = verify_decision_proof(log, proof,
                                  evidence=EvidenceStore(evidence))
    assert any("not one this reader accepted" in f for f in found)
    assert any("proposer" in f for f in found)


def test_a_verdict_on_values_that_its_evidence_does_not_hold(decided,
                                                             tmp_path):
    """AUD-372. An observation recorded as saying a million kelvin, where its
    bundle says 331, and the verdict that follows from it. The ledger refuses
    the history. The proof of the verdict was checked with that bundle in the
    checker's hands, and held."""
    log = EventLog(tmp_path / "log.jsonl")
    for e in decided.w.events()[:decided.verdict.seq + 1]:
        p = copy.deepcopy(e.payload)
        if e.action == "research.observation":
            p["observation"]["values"]["T_at_half"]["value"] = 1.0e6
        if e.seq == decided.verdict.seq:
            p["status"] = "REFUTED"
        log.append(actor=e.actor, action=e.action, target=e.target,
                   payload=p, wall_time=e.wall_time)
    evidence = EvidenceStore(decided.evidence)
    with pytest.raises(R.ResearchError, match="its bundle does not hold"):
        R.ResearchLedger(log, evidence=evidence).load()
    proof = derive_decision_proof(log, decided.verdict.seq,
                                  evidence=evidence)
    found = verify_decision_proof(log, proof, evidence=evidence)
    assert any("not one this reader accepted" in f for f in found), found
    # nor does one that quotes the record as it stands
    observed = next(e.payload["observation"] for e in log.read()
                    if e.action == "research.observation")
    honest = decided.proof(decided.verdict)
    basis = {**honest["basis"][0], "values": observed["values"]}
    found = verify_decision_proof(log, {**proof, "accepted": True, "basis": [
        basis]}, evidence=evidence)
    assert any("values" in f and "the history says None" in f
               for f in found), found


# ---------------------------------- records that the readers refuse (AUD-312)

def _told_again(decided, tmp_path, decision, early=None, proposed=None,
                late=None):
    """The history up to ``decision`` once more, record by record, with
    ``early`` where the spare record stands, ``proposed`` where the note of
    the run does, right before its result was proposed, and ``late`` right
    before the decision; and where the decision is now."""
    log = EventLog(tmp_path / "log.jsonl")

    def put(actor, action, target, payload, at):
        return log.append(actor=actor, action=action, target=target,
                          payload=payload, wall_time=at)
    for e in decided.w.events():
        if e.target == SPARE and early is not None:
            forged = put(*early, e.wall_time)
            continue
        if e.action == "memory.write" and proposed is not None:
            forged, proposed = put(*proposed, e.wall_time), None
            continue
        if e.seq == decision.seq:
            if late is not None:
                forged = put(*late, e.wall_time)
            put(e.actor, e.action, e.target, e.payload, e.wall_time)
            break
        put(e.actor, e.action, e.target, e.payload, e.wall_time)
    return log, forged, log.read_verified()[1][-1].seq


def _of(decided, action, **says):
    """The history's first record of ``action`` whose payload says so."""
    return next(e for e in decided.w.events() if e.action == action
                and says.items() <= {**e.payload, "target": e.target}.items())


def _again(e, actor="mallory", **over):
    """``e`` as somebody else writes it, and with other words."""
    return actor, e.action, e.target, {**e.payload, **over}


def _quoted(decided, log, seq) -> dict:
    """The proof, less where its records stand."""
    proof = derive_decision_proof(log, seq,
                                  evidence=EvidenceStore(decided.evidence))
    return {k: v for k, v in proof.items() if k not in ("head", "decision")}


def _task(decided) -> str:
    return decided.proof(decided.verified)["execution"]["task_id"]


def _forgeries(d) -> dict:
    """what is forged -> (the decision whose proof quotes one like it, where
    the forged one stands, and the record)"""
    tid = _task(d)
    hyp = _of(d, "research.hypothesis")
    got = _of(d, "proposal.receive", target=hyp.payload["hypothesis"][
        "proposal_id"])
    asked = got.payload["envelope"]["inference"]
    rid = asked["request_id"]
    built = _of(d, "context.build",
                manifest_digest=asked["context_manifest_digest"])
    seen = _of(d, "research.observation")
    ran = _of(d, "task.execution", target=tid)
    done = _of(d, "task.transition", target=tid, dst="VERIFIED")
    grant = _of(d, "capability.issue", target=tid)
    policy = _of(d, "policy.publish", target="research.default")
    values = {k: {**v, "value": 1.0}
              for k, v in seen.payload["observation"]["values"].items()}
    return {
        "an observation again, with other values": (d.verdict, "late", _again(
            seen, observation={**seen.payload["observation"],
                               "values": values})),
        "the hypothesis, before it was proposed": (d.verdict, "early", _again(
            hyp, hypothesis={**hyp.payload["hypothesis"], "prediction": {
                **hyp.payload["hypothesis"]["prediction"], "value": 1.0}})),
        "the proposal, before the agent was asked": (d.verdict, "early", _again(
            got, envelope={**got.payload["envelope"],
                           "agent_id": "the-owner"})),
        "a reservation that was not granted": (d.verdict, "early", _again(
            _of(d, "inference.reserve", target=rid), granted=False)),
        "a result before the call": (d.verdict, "early", _again(
            _of(d, "inference.result", target=rid), outcome="TIMEOUT")),
        "a context built under another policy": (d.verdict, "early", _again(
            built, manifest={**built.payload["manifest"],
                             "policy_identity": "anything.goes@1"})),
        "a policy published by somebody else": (d.verdict, "early", _again(
            policy, document={**policy.payload["document"], "version": 7})),
        "a policy withdrawn by somebody else": (d.verdict, "early", (
            "mallory", "policy.withdraw", policy.target,
            {"policy_id": "research.default", "reason": "none"})),
        "a run by somebody else, of a verified task": (
            d.verified, "proposed", _again(ran)),
        "a verification by somebody else": (
            d.verified, "proposed", _again(done)),
        "a capability that was not granted": (d.verified, "proposed", _again(
            grant, capability_id="cap-root")),
        "a key bound to a task by somebody else": (d.verified, "early", _again(
            _of(d, "idempotency.bind", target=tid), owner="mallory",
            key="no such proposal")),
        "a key bound before its task was there": (d.verified, "early", _again(
            _of(d, "idempotency.bind", target=tid), actor=RL.AGENT,
            key="no such proposal")),
    }


FORGED = (
    "an observation again, with other values",
    "the hypothesis, before it was proposed",
    "the proposal, before the agent was asked",
    "a reservation that was not granted",
    "a result before the call",
    "a context built under another policy",
    "a policy published by somebody else",
    "a policy withdrawn by somebody else",
    "a run by somebody else, of a verified task",
    "a verification by somebody else",
    "a capability that was not granted",
    "a key bound to a task by somebody else",
    "a key bound before its task was there",
)


#: What no reader refuses, and nothing cites: a key bound to a task that is
#: not there yet. (A context's record that states another manifest's digest
#: was among these until the second reader named it: AUD-389.)
STANDS_ALONE = {"a key bound to a task by somebody else",
                "a key bound before its task was there"}


def test_every_forgery_is_tried(decided):
    assert set(_forgeries(decided)) == set(FORGED)


@pytest.mark.parametrize("what", FORGED)
def test_a_proof_quotes_no_record_that_the_readers_refuse(decided, tmp_path,
                                                          what):
    """Whether the decision was accepted was asked of the replays, and what it
    rested on was taken from the log as it lay: by the last record under an
    id, or the first. A record that is refused says nothing here."""
    decision, where, record = _forgeries(decided)[what]
    log, forged, at = _told_again(decided, tmp_path, decision,
                                  **{where: record})
    says = [line for out in (reconstruct(log), reconstruct_tasks(log),
                             reconstruct_subsystems(log))
            for line in (*out.anomalies, *getattr(out, "unauthorized", ()))]
    refused = any(line.startswith(f"seq {forged.seq}: ") for line in says)
    assert refused == (what not in STANDS_ALONE), says
    assert _quoted(decided, log, at) == _quoted(decided, decided.w.log,
                                                decision.seq)


def test_a_proof_quotes_the_context_that_its_agent_was_asked_on(decided,
                                                                tmp_path):
    """And not one built before it, which no reader refuses: another task's,
    under another policy."""
    decision, where, (_who, action, _of, said) = _forgeries(decided)[
        "a context built under another policy"]
    manifest = {**said["manifest"], "task_id": "another"}
    log, _built, at = _told_again(decided, tmp_path, decision, **{where: (
        "somebody", action, "another", {
            **said, "manifest": manifest,
            "manifest_digest": digest(manifest)})})
    assert reconstruct_subsystems(log).anomalies == []
    assert _quoted(decided, log, at) == _quoted(decided, decided.w.log,
                                                decision.seq)


class _NotAttested:
    """An authenticator that has everything attested but one record."""
    registry = require = None

    def __init__(self, seq):
        self.refused = {seq}

    def __call__(self, events, *, complete=True):
        return self

    def lines(self):
        return [f"seq {s}: NOT_ATTESTED: nobody signed it"
                for s in self.refused]


def test_a_proof_quotes_no_record_that_nobody_attests(decided):
    seen = _of(decided, "research.observation")
    honest = decided.proof(decided.verdict)["basis"]
    proof = derive_decision_proof(
        decided.w.log, decided.verdict.seq, authenticator=_NotAttested(
            seen.seq), evidence=EvidenceStore(decided.evidence))
    assert [b["values"] for b in honest] == [
        seen.payload["observation"]["values"]]
    assert [b["values"] for b in proof["basis"]] == [None]
    assert proof["proposal"] == decided.proof(decided.verdict)["proposal"]


def test_a_proof_quotes_no_record_that_a_replay_never_came_to(
        decided, monkeypatch):
    """A reader stops at one more record that it cannot read than it sets
    aside, and folds nothing after it."""
    from agent_substrate import reconstruct as rc
    hyp = _of(decided, "research.hypothesis")
    held = {b: decided.proof(decided.verdict)[b]
            for b in ("hypothesis", "proposal")}

    asked, fold = _of(decided, "research.objective"), rc._sub_research
    assert asked.seq < hyp.seq < decided.verdict.seq

    def unread(ev, *rest):
        if ev.seq == asked.seq:
            raise RecursionError("this record cannot be read")
        return fold(ev, *rest)
    monkeypatch.setattr(rc, "_UNREADABLE_LIMIT", 0)
    monkeypatch.setattr(rc, "_sub_research", unread)
    proof = decided.proof(decided.verdict)
    assert held["hypothesis"]["prediction"] and held["proposal"]
    assert proof["hypothesis"]["prediction"] is None
    assert proof["proposal"] is None


def test_a_proof_is_json_and_survives_transport(decided):
    p = decided.proof(decided.verified)
    assert decided.verify(json.loads(json.dumps(p))) == []



# ----------------------------------------- the rules, one at a time

class _LyingStore:
    """Returns bytes for every digest -- the wrong ones."""

    def get(self, digest):
        return b"not what was cited"


def test_the_reader_rehashes_what_a_store_returns(decided):
    p = derive_decision_proof(decided.w.log, decided.verified.seq,
                              evidence=_LyingStore())
    assert not any(p["evidence_held"].values())


def _ev(seq, action, wall_time=0.0, **payload):
    from types import SimpleNamespace
    return SimpleNamespace(seq=seq, action=action, payload=payload,
                           wall_time=wall_time)


def test_a_policy_is_in_force_only_as_published_and_not_withdrawn():
    from agent_substrate.reconstruct import _policy_in_force
    pub = [_ev(1, "policy.publish", document={"policy_id": "p",
                                              "version": 1}),
           _ev(2, "policy.publish", document={"policy_id": "p",
                                              "version": 2}),
           _ev(3, "policy.withdraw", policy_id="p")]
    assert _policy_in_force(pub, "p@1", at_seq=2)
    assert not _policy_in_force(pub, "p@1", at_seq=3)      # superseded
    assert _policy_in_force(pub, "p@2", at_seq=3)
    assert not _policy_in_force(pub, "p@2", at_seq=4)      # withdrawn
    assert not _policy_in_force(pub, "q@1", at_seq=4)
    assert not _policy_in_force(pub, "not-an-identity", at_seq=4)
    # expired by the time the history reached, whatever the record's own
    # clock said (D-2026-168)
    exp = [_ev(1, "policy.publish", wall_time=10.0,
               document={"policy_id": "p", "version": 1, "not_after": 20.0}),
           _ev(2, "policy.decision", wall_time=15.0),
           _ev(3, "policy.decision", wall_time=30.0),
           _ev(4, "policy.decision", wall_time=15.0)]
    assert _policy_in_force(exp, "p@1", at_seq=2)
    assert not _policy_in_force(exp, "p@1", at_seq=3)
    assert not _policy_in_force(exp, "p@1", at_seq=4)


def _record_derived(**over):
    d = {"decision": {"kind": "record", "outcome": "VERIFIED"},
         "accepted": True,
         "separation_of_duties": {"distinct": True},
         "evidence_held": {"verification_report": True},
         "record": {"kind": "scientific_result", "admission": "ADMITTED",
                    "depends_on": {"r0": "VERIFIED"}},
         "execution": {"proposal": {
             "inference": {"granted": True, "outcome": "OK"},
             "context": {"policy_in_force": True}}}}
    for path, value in over.items():
        _set(d, path, value)
    return d


@pytest.mark.parametrize("path, value, why", [
    ("accepted", False, "not one this reader accepted"),
    ("separation_of_duties.distinct", False, "proposer"),
    ("evidence_held.verification_report", False, "not held"),
    ("record.admission", "UNVERIFIABLE", "not ADMITTED"),
    ("record.depends_on.r0", "STALE", "dependency"),
    ("execution.proposal.inference.granted", False, "granted"),
    ("execution.proposal.inference.outcome", "TIMEOUT", "granted"),
    ("execution.proposal.context.policy_in_force", False, "not in force"),
])
def test_each_condition_of_a_record_decision_is_checked(path, value, why):
    from agent_substrate.reconstruct import _conditions
    assert _conditions(_record_derived()) == []
    assert any(why in f for f in _conditions(_record_derived(
        **{path: value})))


def _held(**over):
    return [{"observation_id": "o", "record_state": "VERIFIED",
             "bundle_held": True, "freshness": "FRESH", **over}]


@pytest.mark.parametrize("basis, why", [
    ([], "no basis"),
    (_held(record_state="STALE"), "rests on a record STALE"),
    (_held(bundle_held=False), "bundle is not held"),
    # Assurance F: freshness at the decision
    (_held(freshness="UNKNOWN"), "freshness had run out"),
    (_held(freshness="SUPERSEDED"), "freshness had run out"),
    (_held(freshness=None), "freshness had run out"),
])
def test_each_condition_of_a_verdict_is_checked(basis, why):
    from agent_substrate.reconstruct import _conditions

    def d(b):
        return {"decision": {"kind": "research", "outcome": "SUPPORTED"},
                "accepted": True, "basis": b, "proposal": None}
    for control in ("FRESH", "HISTORICAL"):
        assert _conditions(d(_held(freshness=control))) == []
    assert any(why in f for f in _conditions(d(basis)))
