"""The research ledger: hypotheses are decided by the record, never asserted.

Unit tests of the rules, each from the side that would break it: the
evaluation (resolution, units, the identity of a quantity, disagreement), who
may record what, what an observation may be read from, what a verdict and a
conclusion must rest on, and how lost currency travels. A history the ledger
would not have written, appended around it, is refused on every load.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate import research as R  # noqa: E402
from agent_substrate.authority import Role, State  # noqa: E402
from agent_substrate.canonical import digest, digest_bytes  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.store import AuthorityStore, StoreError  # noqa: E402

PRED = {"model_id": "thermal.slab_transient", "quantity": "T_at_half",
        "op": "<", "value": 400.0, "unit": "K"}
POINT = {"L_m": 0.05, "q_W_m3": 200000.0}


def _obs(value, resolution=0.5, unit="K", quantity="T_at_half",
         model="thermal.slab_transient"):
    return {"model_id": model,
            "values": {quantity: {"value": value, "unit": unit,
                                  "resolution": resolution}}}


# ------------------------------------------------------------- evaluation

@pytest.mark.parametrize("value, resolution, want", [
    (350.0, 0.5, "SUPPORTED"),
    (450.0, 0.5, "REFUTED"),
    (399.8, 0.5, "INCONCLUSIVE"),          # the interval straddles 400
    (400.0, 0.0, "REFUTED"),               # 400 is not < 400
])
def test_a_prediction_is_decided_with_its_resolution(value, resolution, want):
    assert R.evaluate(PRED, [_obs(value, resolution)])[0] == want


def test_a_value_in_another_unit_is_not_converted():
    verdict, why = R.evaluate(PRED, [_obs(77.0, unit="degC")])
    assert verdict == "INCONCLUSIVE" and "converts nothing" in why


def test_the_same_unit_at_another_place_is_another_quantity():
    """Dimensional compatibility is not quantity identity: T_at_0 is in
    kelvin too, and says nothing about T_at_half."""
    verdict, why = R.evaluate(PRED, [_obs(350.0, quantity="T_at_0")])
    assert verdict == "INCONCLUSIVE" and "reports T_at_half" in why


def test_another_model_s_output_is_not_this_one_s():
    assert R.evaluate(PRED, [_obs(350.0, model="thermal.rc2_network")])[0] \
        == "INCONCLUSIVE"


def test_disagreeing_observations_decide_nothing():
    verdict, why = R.evaluate(PRED, [_obs(350.0), _obs(450.0)])
    assert verdict == "INCONCLUSIVE" and "disagree" in why


@pytest.mark.parametrize("bad,why", [
    (dict(PRED, op="approximately"), "op must be one of"),
    (dict(PRED, value=float("nan")), "value must be a finite number"),
    (dict(PRED, value=True), "value must be a finite number"),
    ({k: v for k, v in PRED.items() if k != "unit"}, "must have exactly"),
    (dict(PRED, value=10 ** 400), "value must be a finite number"),
])
def test_a_prediction_is_structured_or_refused(bad, why):
    with pytest.raises(R.ResearchError, match=f"^prediction[. ]{why}"):
        R.check_prediction(bad)


# ------------------------------------------------------------------ world

#: What a proposal of each kind asks for, where a test says nothing else.
ASKED: dict = {
    "HYPOTHESIS": {"hypothesis_id": "h1", "depends_on": [],
                   "statement": "T_at_half stays below 400 K",
                   "prediction": dict(PRED)},
    "MODEL_RUN": {"model_id": "thermal.slab_transient",
                  "model_version": "1.0.0", "parameters": {"k_W_m_K": 15.0}},
    "CONCLUDE": {"hypothesis_id": "h0", "summary": "decided"},
    "ABSTAIN": {"reason": "enough"},
    "DIAGNOSTIC": {"question": "which point?", "subject": "o1"}}


class World:
    def __init__(self, tmp):
        self.log = EventLog(Path(tmp) / "log.jsonl")
        self.evidence = EvidenceStore(Path(tmp) / "evidence")
        self.led = R.ResearchLedger(self.log, evidence=self.evidence).load()
        self.led.register(objective_id="o1", statement="is it below 400 K?",
                          owner="owner", max_steps=5, max_inference_calls=5)
        self.bundles: dict = {}

    def proposal(self, label, agent="agent-a", kind="HYPOTHESIS",
                 **request):
        """A real receipt of a real envelope of ``kind`` that asks what
        ``request`` says; returns its id."""
        from agent_substrate import proposals as PR
        resp = {"kind": kind, "provider": None, "model": None,
                "rationale": f"proposal {label}",
                "request": {**ASKED[kind], **request}}
        ctx = PR.assemble_context("q", retrieve=lambda q, k: {"hits": []})
        env = PR.ProposalEnvelope.parse(PR.envelope(
            resp, context=ctx, agent_id=agent,
            adapter=PR.RecordedFixtureAdapter("")))
        self.log.append(actor=PR.INGRESS_ID, action=PR.ACT_PROPOSAL_RECEIVE,
                        target=env.proposal_id,
                        payload={"envelope": env.record,
                                 "envelope_digest": env.digest(),
                                 "received_by": PR.INGRESS_ID,
                                 "authority": PR.AUTHORITY})
        return env.proposal_id

    def hypothesis(self, hid="h1", label="prop-1", agent="agent-a",
                   depends_on=(), prediction=None, objective="o1"):
        said = {**ASKED["HYPOTHESIS"], "hypothesis_id": hid,
                "depends_on": list(depends_on),
                "prediction": prediction or dict(PRED)}
        self.led.hypothesize(
            **said, objective_id=objective, proposed_by=agent,
            proposal_id=self.proposal(label, agent, **said))

    def bundle(self, rid="rec-1", value=350.0, resolution=0.5,
               parameters=None, model="thermal.slab_transient"):
        """The result bundle of ``rid``, stored as evidence: its digest."""
        doc = {"model_id": model,
               "outputs": [{"name": "T_at_half", "status": "OK",
                            "quantity": {"value": value, "unit": "K",
                                         "resolution": resolution}}]}
        if parameters is not None:
            doc["parameter_digest"] = digest(parameters)
        bundle = json.dumps(doc).encode()
        self.bundles[rid] = bundle
        return self.evidence.put(bundle)

    def verified(self, rid="rec-1", value=350.0, resolution=0.5, state=
                 "VERIFIED", parameters=None, model="thermal.slab_transient",
                 report=None):
        """``report``, a JSON object, is the verification report the
        record is VERIFIED on; by default, bytes that state nothing."""
        dg = self.bundle(rid, value, resolution, parameters, model)
        # A real authority record, walked to ``state`` through the store:
        # proposed, then reviewed by someone other than its proposer
        # (AUD-111). A record.transition appended past the store is one
        # every reader of the record refuses.
        store = self.store()
        store.create(record_id=rid, kind="result", proposer="governed",
                     evidence={"result_bundle": dg})
        if state == "PROPOSED":
            return dg
        store.transition(record_id=rid, dst=State.UNDER_REVIEW,
                         actor="reviewer", role=Role.VERIFIER)
        if state == "REJECTED":
            store.transition(record_id=rid, dst=State.REJECTED,
                             actor="reviewer", role=Role.VERIFIER,
                             evidence={"rejection_reason": self.evidence.put(
                                 f"{rid} does not hold up".encode())})
        elif state != "UNDER_REVIEW":
            store.transition(record_id=rid, dst=State.VERIFIED,
                             actor="reviewer", role=Role.VERIFIER,
                             evidence={"verification_report":
                                       self.evidence.put(
                                           f"checked {rid}".encode()
                                           if report is None else
                                           json.dumps(report).encode())})
            if state == "STALE":
                self.stale(rid)
        return dg

    def store(self):
        return AuthorityStore(self.log, evidence=self.evidence).load()

    def stale(self, rid="rec-1"):
        """The record loses its standing, as the system records it: on a
        cause, through the store."""
        self.store().transition(
            record_id=rid, dst=State.STALE, actor="system", role=Role.SYSTEM,
            evidence={"invalidated_by": self.evidence.put(
                f"{rid}: its input was withdrawn".encode())},
            stale_reason="its input was withdrawn")

    def observe(self, oid="obs-1", rid="rec-1", objective="o1"):
        return self.led.observe(observation_id=oid, objective_id=objective,
                                record_id=rid, bundle_bytes=self.bundles[rid])

    def asking(self, oid="oq"):
        """An objective that states its question as data."""
        self.led.register(objective_id=oid, statement="is it below 400 K "
                          "at the documented point?", owner="owner",
                          max_steps=5, max_inference_calls=5,
                          question={"prediction": dict(PRED),
                                    "parameters": POINT})

    def reload(self):
        return R.ResearchLedger(self.log, evidence=self.evidence).load()


@pytest.fixture()
def w(tmp_path):
    return World(tmp_path)


def refused(w, fn, match):
    """``fn`` is refused, nothing is written, and the history still loads:
    a refusal under the lock, not a record its own replay rejects."""
    before = w.log.head().seq
    with pytest.raises(R.ResearchError, match=match):
        fn()
    assert w.log.head().seq == before, "the refused record was written"
    w.reload()


def test_a_hypothesis_is_decided_by_the_record(w):
    w.hypothesis()
    w.verified()
    w.observe()
    assert w.led.evaluate_hypothesis("h1") == "SUPPORTED"
    assert w.led.get("h1").basis == ("obs-1",)
    w.led.set_status("o1", "CONCLUDED", reason="h1 holds", basis=["h1"])
    assert w.reload().get("o1").status == "CONCLUDED"


def test_a_verdict_is_computed_never_asserted(w):
    w.hypothesis()
    w.verified(value=450.0)
    w.observe()
    refused(w, lambda: w.led.set_status("h1", "SUPPORTED",
                                        reason="the model is sure",
                                        basis=["obs-1"]),
            "computed, never asserted")
    # appended around the ledger, it is refused on every load
    w.log.append(actor=R.CONTROLLER_ID, action=R.ACT_STATUS, target="h1",
                 payload={"target_id": "h1", "status": "SUPPORTED",
                          "reason": "forged", "basis": ["obs-1"]})
    with pytest.raises(R.ResearchError, match="computed, never asserted"):
        w.reload()


def test_an_objective_is_its_owner_s_question(w):
    w.log.append(actor="agent-a", action=R.ACT_OBJECTIVE, target="o2",
                 payload={"objective": {
                     "objective_id": "o2", "statement": "mine",
                     "owner": "owner", "parent_id": None,
                     "limits": {"max_steps": 1, "max_inference_calls": 1}}})
    with pytest.raises(R.ResearchError, match="its owner's question"):
        w.reload()


def test_a_hypothesis_cites_a_received_proposal_of_its_proposer(w):
    refused(w, lambda: w.led.hypothesize(
        hypothesis_id="h1", objective_id="o1", statement="s",
        prediction=dict(PRED), depends_on=[], proposal_id="prop-x",
        proposed_by="agent-a"), "did not receive")
    pid = w.proposal("prop-2", agent="agent-b")
    refused(w, lambda: w.led.hypothesize(
        hypothesis_id="h1", objective_id="o1", statement="s",
        prediction=dict(PRED), depends_on=[], proposal_id=pid,
        proposed_by="agent-a"), "did not receive")


_ELSE = {
    "another-id": {"hypothesis_id": "h2"},
    "other-words": {"statement": "T_at_half stays below 500 K"},
    "another-value": {"prediction": dict(PRED, value=500.0)},
    "a-whole-number": {"prediction": dict(PRED, value=400)},
    "the-other-way": {"prediction": dict(PRED, op=">")},
    "another-premise": {"depends_on": ["h0"]}}


def _hypothesis_past_the_ledger(w, pid, **over):
    """h1 as the controller records it, but for ``over``, past the ledger."""
    w.log.append(actor=R.CONTROLLER_ID, action=R.ACT_HYPOTHESIS,
                 target=over.get("hypothesis_id", "h1"),
                 payload={"hypothesis": {
                     **ASKED["HYPOTHESIS"], "objective_id": "o1",
                     "proposal_id": pid, "proposed_by": "agent-a", **over}})


@pytest.mark.parametrize("over", list(_ELSE.values()), ids=list(_ELSE))
def test_a_hypothesis_is_what_its_agent_proposed(w, over):
    """AUD-381. A hypothesis cites a proposal of the agent it is recorded for,
    and nobody compared the two. An agent that had proposed that it stays
    below 400 K stood for whatever prediction the recorder wrote, and that
    one was decided by the results, in the agent's name."""
    w.hypothesis("h0", "first")
    pid = w.proposal("prop-1")
    says = "says something else than proposal"
    refused(w, lambda: w.led.hypothesize(**{
        **ASKED["HYPOTHESIS"], **over}, objective_id="o1", proposal_id=pid,
        proposed_by="agent-a"), says)
    _hypothesis_past_the_ledger(w, pid, **over)
    with pytest.raises(R.ResearchError, match=says):
        w.reload()
    (found,) = _second(w)
    assert "says something else than the proposal it cites" in found


def test_a_proposal_is_recorded_once(w):
    """One proposal asks for one hypothesis, by its name, and a name is taken
    once: recorded again as another, it counted twice."""
    w.hypothesis("h1", "prop-1")
    pid = w.led.get("h1").body["proposal_id"]
    refused(w, lambda: w.led.hypothesize(**{
        **ASKED["HYPOTHESIS"], "hypothesis_id": "h2"}, objective_id="o1",
        proposal_id=pid, proposed_by="agent-a"), "says something else than")
    assert w.reload().of("o1", "hypothesis") == ("h1",)


@pytest.mark.parametrize("request_", [None, "text", {}, {"value": float("nan")},
                                      [ASKED["HYPOTHESIS"]]],
                         ids=["none", "text", "empty", "not-a-number", "list"])
def test_a_proposal_that_asks_for_nothing_like_it_bears_none_out(w, request_):
    """An envelope past the ingress: refused, and no error of Python's."""
    assert not R._as_proposed(ASKED["HYPOTHESIS"], request_)
    from agent_substrate import reconstruct as rc
    assert not rc._rs_as_proposed({**ASKED["HYPOTHESIS"]}, request_)
    assert R._as_proposed(ASKED["HYPOTHESIS"], dict(ASKED["HYPOTHESIS"]))
    assert rc._rs_as_proposed({**ASKED["HYPOTHESIS"], "objective_id": "o1",
                               "proposal_id": "p", "proposed_by": "a"},
                              dict(ASKED["HYPOTHESIS"]))


def _step_past_the_ledger(w, pid, act, outcome):
    w.log.append(actor=R.CONTROLLER_ID, action=R.ACT_STEP, target="o1",
                 payload={"step": {"objective_id": "o1", "step": 1,
                                   "proposal_id": pid, "act": act,
                                   "outcome": outcome, "detail": ""}})


@pytest.mark.parametrize("act, outcome, of", [
    ("ABSTAIN", "REFUSED", "MODEL_RUN"), ("INFER", "OK", "MODEL_RUN"),
    ("ABSTAIN", "REFUSED", None), ("ABSTAIN", "ABSTAINED", "MODEL_RUN"),
    ("ABSTAIN", "ABSTAINED", ""), ("ABSTAIN", "REFUSED", "agent-b's")],
    ids=["another-kind", "no-kind", "one-nobody-received", "ended-by-another",
         "ended-by-none", "of-an-agent-it-is-not-put-to"])
def test_a_step_is_of_a_proposal_of_its_kind(tmp_path, act, outcome, of):
    """AUD-381. A step named any proposal at all, or none where it said that
    something had come of one."""
    w = World(tmp_path)
    w.log = type(w.log)(tmp_path / "put-to.jsonl")
    w.led = w.reload()
    w.led.register(objective_id="o1", statement="is it below 400 K?",
                   owner="owner", max_steps=5, max_inference_calls=5,
                   assignees=["agent-a"])
    pid = {"": None, None: "prop-x"}.get(of) if not of else w.proposal(
        "said", *(["agent-b", act] if of == "agent-b's" else ["agent-a", of]))
    w.led.set_status("o1", "ABSTAINED", reason="enough")
    says = f"step 1 says {act} of proposal"
    refused(w, lambda: w.led.record_step(
        objective_id="o1", step=1, proposal_id=pid, act=act,
        outcome=outcome), says)
    _step_past_the_ledger(w, pid, act, outcome)
    with pytest.raises(R.ResearchError, match=says):
        w.reload()
    (found,) = _second(w)
    assert says in found and "none that an agent of its objective" in found


@pytest.mark.parametrize("act, outcome, named", [
    ("ABSTAIN", "ABSTAINED", True), ("ABSTAIN", "REFUSED", True),
    ("ABSTAIN", "REFUSED", False), ("INFER", "REFUSED", False)])
def test_control_a_step_of_its_own_proposal_or_of_none(w, act, outcome,
                                                       named):
    pid = w.proposal("said", kind=act) if named else None
    w.led.set_status("o1", "ABSTAINED", reason="enough")
    w.led.record_step(objective_id="o1", step=1, proposal_id=pid, act=act,
                      outcome=outcome)
    assert w.reload().steps("o1")[1]["proposal_id"] == pid
    assert _second(w) == []


@pytest.mark.parametrize("pid", [["prop"], {"a": 1}, 5])
def test_a_step_of_a_proposal_that_is_no_id_is_refused(w, pid):
    _step_past_the_ledger(w, pid, "INFER", "OK")
    with pytest.raises(R.ResearchError, match="step.proposal_id"):
        w.reload()
    (found,) = _second(w)
    assert "says INFER of proposal" in found


def test_an_agent_does_not_record_its_own_hypothesis(w):
    pid = w.proposal("prop-1")
    w.log.append(actor="agent-a", action=R.ACT_HYPOTHESIS, target="h1",
                 payload={"hypothesis": {
                     **ASKED["HYPOTHESIS"], "objective_id": "o1",
                     "proposal_id": pid, "proposed_by": "agent-a"}})
    with pytest.raises(R.ResearchError, match="recorded its own hypo"):
        w.reload()


def test_a_retracted_hypothesis_cannot_be_cited_as_current(w):
    w.hypothesis("h1", "prop-1")
    w.led.set_status("h1", "RETRACTED", reason="withdrawn by its author")
    pid = w.proposal("prop-2")
    refused(w, lambda: w.led.hypothesize(
        hypothesis_id="h2", objective_id="o1", statement="s",
        prediction=dict(PRED), depends_on=["h1"], proposal_id=pid,
        proposed_by="agent-a"), "not current")


@pytest.mark.parametrize("state", ["PROPOSED", "UNDER_REVIEW", "REJECTED",
                                   "STALE"])
def test_an_observation_is_read_only_from_a_verified_result(w, state):
    w.verified(state=state)
    refused(w, w.observe, "VERIFIED or PROMOTED")


def test_an_observation_s_values_are_the_bundle_s(w):
    dg = w.verified()
    w.log.append(actor=R.CONTROLLER_ID, action=R.ACT_OBSERVATION,
                 target="obs-1", payload={"observation": {
                     "observation_id": "obs-1", "objective_id": "o1",
                     "record_id": "rec-1", "result_bundle": dg,
                     "model_id": "thermal.slab_transient",
                     "values": {"T_at_half": {"value": 10.0, "unit": "K",
                                              "resolution": 0.5}}}})
    with pytest.raises(R.ResearchError, match="does not hold"):
        w.reload()


def test_an_observation_names_the_bundle_its_record_cites(w):
    w.verified()
    refused(w, lambda: w.led.observe(
        observation_id="obs-1", objective_id="o1", record_id="rec-1",
        bundle_bytes=b'{"outputs": []}'), "does not cite")


def test_a_conclusion_rests_on_a_current_decided_hypothesis(w):
    w.hypothesis()
    refused(w, lambda: w.led.set_status("o1", "CONCLUDED", reason="it is so",
                                        basis=["h1"]), "one current, decided")


def test_lost_currency_travels_to_the_conclusion(w):
    w.hypothesis()
    w.verified()
    w.observe()
    w.led.evaluate_hypothesis("h1")
    w.led.set_status("o1", "CONCLUDED", reason="h1 holds", basis=["h1"])
    # the result loses its standing
    w.stale("rec-1")
    moved = w.led.propagate()
    assert moved == ["obs-1", "h1", "o1"]
    again = w.reload()
    assert [again.get(x).status for x in ("obs-1", "h1", "o1")] == [
        "STALE"] * 3
    assert again.propagate() == []


def test_staleness_cannot_be_declared_without_cause(w):
    w.hypothesis()
    refused(w, lambda: w.led.set_status("h1", "STALE",
                                        reason="I would rather"),
            "lost its currency")


def test_new_disagreeing_evidence_makes_a_verdict_inconclusive(w):
    w.hypothesis()
    w.verified("rec-1", 350.0)
    w.observe("obs-1", "rec-1")
    assert w.led.evaluate_hypothesis("h1") == "SUPPORTED"
    w.verified("rec-2", 450.0)
    w.observe("obs-2", "rec-2")
    assert w.led.evaluate_hypothesis("h1") == "INCONCLUSIVE"


def test_steps_are_numbered_and_bounded(w):
    for n in range(1, 6):
        w.led.record_step(objective_id="o1", step=n, proposal_id=None,
                          act="INFER", outcome="OK")
    refused(w, lambda: w.led.record_step(objective_id="o1", step=7,
                                         proposal_id=None, act="INFER",
                                         outcome="OK"), "next")
    w.log.append(actor=R.CONTROLLER_ID, action=R.ACT_STEP, target="o1",
                 payload={"step": {"objective_id": "o1", "step": 6,
                                   "proposal_id": None, "act": "INFER",
                                   "outcome": "OK", "detail": ""}})
    with pytest.raises(R.ResearchError, match="past the objective's limit"):
        w.reload()


def test_a_step_is_recorded_once(w):
    """AUD-199. A step recorded again under a number already taken is
    refused, by the writer and on every load, and the second reader notes
    it. Only a number past the next one had been tried."""
    for n in (1, 2):
        w.led.record_step(objective_id="o1", step=n, proposal_id=None,
                          act="INFER", outcome="OK")
    refused(w, lambda: w.led.record_step(objective_id="o1", step=2,
                                         proposal_id=None, act="INFER",
                                         outcome="OK"),
            "step 2 where 3 is next")
    w.log.append(actor=R.CONTROLLER_ID, action=R.ACT_STEP, target="o1",
                 payload={"step": {"objective_id": "o1", "step": 2,
                                   "proposal_id": None, "act": "INFER",
                                   "outcome": "OK", "detail": ""}})
    with pytest.raises(R.ResearchError, match="step 2 where 3 is next"):
        w.reload()
    found = _second(w)
    assert any("research step 2 out of order" in a for a in found), found


#: (act, outcome) -> what puts on record what a step then says of it
_CLAIMED = {
    ("HYPOTHESIS", "RECORDED"): lambda w: w.hypothesis("h1", "said"),
    ("MODEL_RUN", "OBSERVED"): lambda w: w.observe("obs-1", "rec-1"),
    ("CONCLUDE", "CONCLUDED"): lambda w: w.led.set_status(
        "o1", "CONCLUDED", reason="decided", basis=["h0"]),
    ("ABSTAIN", "ABSTAINED"): lambda w: w.led.set_status(
        "o1", "ABSTAINED", reason="enough"),
    ("DIAGNOSTIC", "BLOCKED"): lambda w: w.led.set_status(
        "o1", "BLOCKED", reason="which point?"),
}


@pytest.mark.parametrize("claim", list(_CLAIMED), ids="-".join)
def test_a_step_says_only_what_is_on_record(w, claim):
    """AUD-354. A step may say that a hypothesis was recorded, a result
    observed or the objective ended only where the ledger holds that, made
    since the step before. The loop had said so of a hypothesis it did not
    record and of a result it did not observe, and both readers took it."""
    act, outcome = claim
    w.hypothesis("h0", "first")
    w.verified("rec-0", 350.0)
    w.verified("rec-1", 351.0)
    w.observe("obs-0", "rec-0")
    assert w.led.evaluate_hypothesis("h0") == "SUPPORTED"
    # the step before the one that claims: what came earlier is its own
    w.led.record_step(objective_id="o1", step=1, proposal_id=None,
                      act="INFER", outcome="OK")
    pid = w.proposal("said", kind=act)

    def says(n):
        return {"objective_id": "o1", "step": n, "proposal_id": pid,
                "act": act, "outcome": outcome, "detail": ""}

    def record(n):
        w.led.record_step(**says(n))

    unborne = f"says {act} {outcome}, and nothing recorded since"
    refused(w, lambda: record(2), unborne)
    _CLAIMED[claim](w)
    record(2)
    assert w.reload().steps("o1")[2]["outcome"] == outcome
    assert _second(w) == []
    # one effect, one step
    refused(w, lambda: record(3), unborne)
    w.log.append(actor=R.CONTROLLER_ID, action=R.ACT_STEP, target="o1",
                 payload={"step": says(3)})
    with pytest.raises(R.ResearchError, match=unborne):
        w.reload()
    found = _second(w)
    assert len(found) == 1 and unborne in found[0], found


@pytest.mark.parametrize("of", ["another-proposal", "another-question"])
def test_a_step_speaks_of_its_own_proposal_s_hypothesis(w, of):
    """AUD-354. Another proposal's hypothesis, recorded since the last step,
    is not this step's to report, and nor is one for another question."""
    if of == "another-proposal":
        w.hypothesis("h1", "theirs")
        pid = w.proposal("mine")
    else:
        w.led.register(objective_id="o2", statement="another question",
                       owner="owner", max_steps=5, max_inference_calls=5)
        pid = w.proposal("elsewhere", hypothesis_id="h2")
        w.hypothesis("h2", "elsewhere", objective="o2")
    step = {"objective_id": "o1", "step": 1, "proposal_id": pid,
            "act": "HYPOTHESIS", "outcome": "RECORDED",
            "detail": "h1 (already)"}
    says = "says HYPOTHESIS RECORDED, and nothing recorded since"
    refused(w, lambda: w.led.record_step(**step), says)
    w.log.append(actor=R.CONTROLLER_ID, action=R.ACT_STEP, target="o1",
                 payload={"step": step})
    with pytest.raises(R.ResearchError, match=says):
        w.reload()
    (found,) = _second(w)
    assert says in found


def test_every_status_a_record_was_given_is_kept(w):
    """What a restarted controller asks whether its step had its effect."""
    w.led.set_status("o1", "BLOCKED", reason="which point?")
    first = w.log.head().seq
    w.log.append(actor="owner", action=R.ACT_STATUS, target="o1",
                 payload={"target_id": "o1", "status": "OPEN",
                          "reason": "the documented one", "basis": []})
    got = w.reload().get("o1")
    assert got.moves == [(first, "BLOCKED", "which point?", ()),
                         (first + 1, "OPEN", "the documented one", ())]
    assert got.status == "OPEN"


def test_values_are_read_from_ok_outputs_only():
    bundle = {"outputs": [
        {"name": "a", "status": "OK", "quantity": {"value": 1.0, "unit": "K",
                                                   "resolution": 0.1}},
        {"name": "b", "status": "FAILED", "quantity": None}]}
    assert R.values_of(bundle) == {"a": {"value": 1.0, "unit": "K",
                                         "resolution": 0.1}}


def test_an_objective_registered_twice_is_refused_unwritten(w):
    refused(w, lambda: w.led.register(
        objective_id="o1", statement="again", owner="owner", max_steps=1,
        max_inference_calls=1), "recorded twice")


def test_a_verdict_cannot_rest_on_a_stale_observation(w):
    w.hypothesis()
    w.verified()
    w.observe()
    w.stale("rec-1")
    w.led.set_status("obs-1", "STALE", reason="its record lost standing")
    refused(w, lambda: w.led.set_status("h1", "SUPPORTED", reason="x",
                                        basis=["obs-1"]),
            "not all current observations")


def test_a_conclusion_goes_stale_when_its_hypothesis_is_no_longer_decided(w):
    w.hypothesis()
    w.verified("rec-1", 350.0)
    w.observe("obs-1", "rec-1")
    w.led.evaluate_hypothesis("h1")
    w.led.set_status("o1", "CONCLUDED", reason="h1 holds", basis=["h1"])
    w.verified("rec-2", 450.0)
    w.observe("obs-2", "rec-2")
    assert w.led.evaluate_hypothesis("h1") == "INCONCLUSIVE"
    assert w.led.propagate() == ["o1"]
    assert w.reload().get("o1").status == "STALE"


def test_a_decided_hypothesis_does_not_flip_in_one_move(w):
    w.hypothesis()
    w.verified("rec-1", 350.0)
    w.observe("obs-1", "rec-1")
    w.led.evaluate_hypothesis("h1")
    w.verified("rec-2", 450.0)
    w.observe("obs-2", "rec-2")
    refused(w, lambda: w.led.set_status("h1", "REFUTED", reason="latest",
                                        basis=["obs-2"]), "not a move")


@pytest.mark.parametrize("status, value", [("SUPPORTED", 350.0),
                                           ("REFUTED", 450.0)])
def test_a_stale_hypothesis_is_not_decided_again(w, status, value):
    """AUD-199. STALE is where a hypothesis ends: what a later run shows is
    a new hypothesis's to say. The run here is verified, current and gives
    the verdict asked for, so nothing but the move refuses it, by the
    writer and on every load, and the second reader notes it."""
    w.hypothesis()
    w.verified("rec-1", 350.0)
    w.observe("obs-1", "rec-1")
    w.led.evaluate_hypothesis("h1")
    w.stale("rec-1")
    assert w.led.propagate() == ["obs-1", "h1"]
    w.verified("rec-2", value)
    w.observe("obs-2", "rec-2")
    refused(w, lambda: w.led.set_status("h1", status, reason="a new run",
                                        basis=["obs-2"]),
            f"hypothesis STALE -> {status} is not a move")
    w.log.append(actor=R.CONTROLLER_ID, action=R.ACT_STATUS, target="h1",
                 payload={"target_id": "h1", "status": status,
                          "reason": "forged", "basis": ["obs-2"]})
    with pytest.raises(R.ResearchError, match="is not a move"):
        w.reload()
    found = _second(w)
    assert any(f"hypothesis STALE -> {status!r} is not a move" in a
               for a in found), found


# ------------------------------------------- the second reader agrees

# ------------------------------------- the question an objective asks
# D-2026-179: a run somewhere easier to win, or a hypothesis easier to
# support, answers a different question.

def test_an_objective_s_question_fixes_the_point_and_the_model(w):
    w.asking()
    w.verified("rec-1", parameters=POINT)
    w.observe("obs-1", "rec-1", objective="oq")
    w.verified("rec-2", parameters=dict(POINT, q_W_m3=2.0e7))
    refused(w, lambda: w.observe("obs-2", "rec-2", objective="oq"),
            "documented point")
    w.verified("rec-3", parameters=POINT, model="thermal.rc2_network")
    refused(w, lambda: w.observe("obs-3", "rec-3", objective="oq"),
            "the objective asks about")
    w.verified("rec-4")                           # says no point at all
    refused(w, lambda: w.observe("obs-4", "rec-4", objective="oq"),
            "documented point")
    # an objective that asks nothing as data observes any of them
    w.observe("obs-5", "rec-2")


def test_a_conclusion_answers_the_question_the_objective_asks(w):
    w.asking()
    w.hypothesis("h1", "prop-1", objective="oq")
    w.hypothesis("h-easy", "prop-2", objective="oq",
                 prediction=dict(PRED, value=1e9))
    w.verified("rec-1", parameters=POINT)
    w.observe("obs-1", "rec-1", objective="oq")
    assert w.led.evaluate_hypothesis("h-easy") == "SUPPORTED"
    assert w.led.evaluate_hypothesis("h1") == "SUPPORTED"
    refused(w, lambda: w.led.set_status("oq", "CONCLUDED", reason="r",
                                        basis=["h-easy"]),
            "answers the question")
    w.led.set_status("oq", "CONCLUDED", reason="r", basis=["h1"])
    assert w.reload().get("oq").basis == ("h1",)


def test_an_observation_s_point_is_the_bundle_s(w):
    """The recorded parameter digest is re-read from the bundle, as its
    values are: a forged one does not move a run to the documented
    point."""
    w.asking()
    dg = w.verified(parameters={"L_m": 9.0})
    w.log.append(actor=R.CONTROLLER_ID, action=R.ACT_OBSERVATION,
                 target="obs-1", payload={"observation": {
                     "observation_id": "obs-1", "objective_id": "oq",
                     "record_id": "rec-1", "result_bundle": dg,
                     "model_id": "thermal.slab_transient",
                     "values": R.values_of(json.loads(w.bundles["rec-1"])),
                     "parameter_digest": digest(POINT)}})
    with pytest.raises(R.ResearchError, match="does not hold"):
        w.reload()


def _cross_objective(w):
    """``oq`` asks its question at POINT; ``o1`` asks nothing as data and
    has observed a run at another point, where the prediction holds."""
    w.asking()
    w.hypothesis("h1", "prop-1", objective="oq")
    w.verified("rec-2", parameters=dict(POINT, q_W_m3=2.0e7))
    w.observe("obs-2", "rec-2")
    refused(w, lambda: w.observe("obs-x", "rec-2", objective="oq"),
            "documented point")


def test_a_verdict_rests_only_on_its_own_objective_s_observations(w):
    """AUD-028. ``oq`` may not observe the run at another point, and a
    verdict on its hypothesis may not reach past that to the observation
    ``o1`` holds of it: decided there, ``oq`` would be CONCLUDED on a run
    somewhere easier to win."""
    _cross_objective(w)
    refused(w, lambda: w.led.set_status("h1", "SUPPORTED", reason="r",
                                        basis=["obs-2"]),
            "another objective")
    # what the controller does: its own objective's observations, and
    # here there are none, so nothing is decided
    assert w.led.evaluate_hypothesis("h1") == "INCONCLUSIVE"
    assert w.reload().get("h1").status == "OPEN"


def test_a_planted_cross_objective_verdict_is_refused_on_replay(w):
    _cross_objective(w)
    w.log.append(actor=R.CONTROLLER_ID, action=R.ACT_STATUS, target="h1",
                 payload={"target_id": "h1", "status": "SUPPORTED",
                          "reason": "forged", "basis": ["obs-2"]})
    with pytest.raises(R.ResearchError, match="another objective"):
        w.reload()
    found = _second(w)
    assert any("observations of another objective" in a for a in found), \
        found


def test_an_objective_asking_nothing_as_data_takes_any_decided_hypothesis(w):
    """The rule binds only an objective that states its question; this is
    the stated limit, held so the docs cannot outgrow it."""
    w.hypothesis("h-easy", "prop-1", prediction=dict(PRED, value=1e9))
    w.verified()
    w.observe()
    assert w.led.evaluate_hypothesis("h-easy") == "SUPPORTED"
    w.led.set_status("o1", "CONCLUDED", reason="r", basis=["h-easy"])


@pytest.mark.parametrize("question, match", [
    ({"prediction": dict(PRED)}, "exactly"),
    ({"prediction": dict(PRED, op="about"), "parameters": {}}, "op"),
    ({"prediction": dict(PRED), "parameters": [1, 2]}, "documented point"),
])
def test_a_question_is_a_prediction_and_a_point_or_refused(w, question,
                                                           match):
    refused(w, lambda: w.led.register(
        objective_id="oq", statement="s", owner="owner", max_steps=1,
        max_inference_calls=1, question=question), match)


def test_the_snapshot_shows_the_question_and_whose_hypothesis_is_whose(w):
    w.asking()
    w.hypothesis("h1", "prop-1", objective="oq", agent="agent-b")
    snap = w.led.snapshot("oq")
    assert snap["objective"]["question"]["parameters"] == POINT
    assert snap["hypotheses"][0]["proposed_by"] == "agent-b"


# ------------------------------------------------ assigned agents (Gate E)

def test_a_hypothesis_comes_only_from_an_assigned_agent(w):
    w.led.register(objective_id="oa", statement="assigned", owner="owner",
                   max_steps=5, max_inference_calls=5,
                   assignees=["agent-a"])
    w.hypothesis("h1", "prop-1", agent="agent-a", objective="oa")
    pid = w.proposal("prop-2", agent="agent-b")
    refused(w, lambda: w.led.hypothesize(
        hypothesis_id="h2", objective_id="oa", statement="s",
        prediction=dict(PRED), depends_on=[], proposal_id=pid,
        proposed_by="agent-b"), "not assigned")
    assert w.led.snapshot("oa")["objective"]["assignees"] == ["agent-a"]


@pytest.mark.parametrize("bad", [[], ["agent-a", "agent-a"], ["bad id!"]])
def test_assignees_are_distinct_agents_or_refused(w, bad):
    refused(w, lambda: w.led.register(
        objective_id="oa", statement="s", owner="owner", max_steps=1,
        max_inference_calls=1, assignees=bad), "assignees|id")


# ------------- who records what became of an objective (AUD-285)
def _by(w, who, roles=None):
    return R.ResearchLedger(w.log, evidence=w.evidence, actor=who,
                            roles=roles).load()


def _told(w, name, agent):
    """The directory is told that ``name`` is a run of ``agent``."""
    from agent_substrate import agents as A
    w.log.append(actor="system", action=A.ACT_AGENT_REGISTER, target=name,
                 payload={"identity": A.identity(
                     agent_id=agent, instance_id=name,
                     roles={A.AgentRole.PROPOSER},
                     kind=A.PrincipalKind.AGENT,
                     registered_by="system").body()})


#: A second hypothesis, by another agent.
_THEIRS = {**ASKED["HYPOTHESIS"], "hypothesis_id": "h2",
           "statement": "another"}

#: what is recorded of an objective: by the ledger of whoever records it
_OF_IT = {
    "a hypothesis": lambda w, led: led.hypothesize(
        **_THEIRS, objective_id="o1", proposed_by="agent-c",
        proposal_id=w.proposal("prop-2", "agent-c", **_THEIRS)),
    "an observation": lambda w, led: led.observe(
        observation_id="obs-1", objective_id="o1", record_id="rec-1",
        bundle_bytes=w.bundles["rec-1"]),
    "a withdrawal": lambda w, led: led.set_status(
        "h1", "RETRACTED", reason="it is another's"),
    "its end": lambda w, led: led.set_status(
        "o1", "ABSTAINED", reason="enough"),
    "a step": lambda w, led: led.record_step(
        objective_id="o1", step=1, proposal_id=None, act="INFER",
        outcome="OK"),
}


def _asked(tmp_path, *, to=None):
    """An objective, put to the agents ``to`` or to anybody, for which
    agent-b proposed h1; and a verified result to observe."""
    w = World(tmp_path)
    w.log = type(w.log)(tmp_path / "asked.jsonl")
    w.led = w.reload()
    w.led.register(objective_id="o1", statement="is it below 400 K?",
                   owner="owner", max_steps=5, max_inference_calls=5,
                   **({"assignees": to} if to else {}))
    w.hypothesis("h1", "prop-1", "agent-b")
    w.verified()
    return w


def _recorded(w, who, what, *, says=None, roles=None):
    """``what`` recorded by ``who``: taken by the ledger that writes it, by
    the one that reads it and by the second reader, or refused by all."""
    from agent_substrate.reconstruct import reconstruct_subsystems
    if what == "a hypothesis":
        # the envelope is there before the record is asked about
        pid = w.proposal("prop-2", "agent-c", **_THEIRS)
        w.proposal = lambda *_, **__: pid
    head = w.log.head().seq
    if says is None:
        _OF_IT[what](w, _by(w, who, roles))
    else:
        with pytest.raises(R.ResearchError, match=says):
            _OF_IT[what](w, _by(w, who, roles))
        assert w.log.head().seq == head
        # and one appended past the ledger: what the controller would write
        _OF_IT[what](w, _by(w, R.CONTROLLER_ID))
        said = w.log.read_verified()[1][-1]
        path = w.log.path
        lines = path.read_text().splitlines(keepends=True)[:head + 1]
        forged = path.with_name("forged.jsonl")
        forged.write_text("".join(lines))
        w.log = type(w.log)(forged)
        w.log.append(actor=who, action=said.action, target=said.target,
                     payload=said.payload, wall_time=said.wall_time)
        with pytest.raises(R.ResearchError, match=says):
            _by(w, R.CONTROLLER_ID, roles)
    second = reconstruct_subsystems(w.log, roles=roles)
    noted = [a for a in second.anomalies if a.startswith(f"seq {head + 1}:")]
    assert len(noted) == (says is not None), second.anomalies
    return second, noted


@pytest.mark.parametrize("what", sorted(_OF_IT))
@pytest.mark.parametrize("who", ["agent-a", "agent-b", "agent-b.2"])
def test_no_agent_of_an_objective_records_what_became_of_it(
        tmp_path, who, what):
    """AUD-285. A hypothesis was refused from the agent that proposed it, and
    of nothing else was it asked who wrote it: an agent of the objective
    withdrew another's hypothesis, spent its steps, ended it. Here agent-a
    was assigned to it, agent-b proposed a hypothesis for it, and agent-b.2
    is another run of agent-b (AUD-277)."""
    w = _asked(tmp_path, to=["agent-a", "agent-b", "agent-c"]
               if who == "agent-a" else None)
    _told(w, "agent-b.2", "agent-b")
    second, noted = _recorded(w, who, what, says="works on 'o1' and records")
    assert "works on 'o1' and records what became of it" in noted[0]
    assert set(second.research) == {"o1", "h1"}
    assert {r["status"] for r in second.research.values()} == {"OPEN"}
    assert not second.research_steps


@pytest.mark.parametrize("what", sorted(_OF_IT))
@pytest.mark.parametrize("who, to", [
    (R.CONTROLLER_ID, None), ("somebody", ["agent-b", "agent-c"]),
    ("agent-d", None)])
def test_another_than_its_agents_records_it(tmp_path, who, to, what):
    """The controller does, and any other that works on another objective:
    agent-d proposed a hypothesis for that one."""
    w = _asked(tmp_path, to=to)
    w.led.register(objective_id="o2", statement="another", owner="owner",
                   max_steps=5, max_inference_calls=5)
    w.hypothesis("h0", "prop-0", "agent-d", objective="o2")
    _recorded(w, who, what)


def test_a_first_hypothesis_is_not_recorded_by_another_run_of_its_proposer(
        tmp_path):
    """Nobody was assigned, and nobody had proposed for it yet."""
    w = World(tmp_path)
    _told(w, "agent-c.2", "agent-c")
    second, _ = _recorded(w, "agent-c.2", "a hypothesis",
                          says="works on 'o1' and records")
    assert set(second.research) == {"o1"}


@pytest.mark.parametrize("who, says", [
    ("owner", None), (R.CONTROLLER_ID, "is its owner's"),
    ("agent-b", "is its owner's")])
def test_a_blocked_objective_is_opened_again_by_its_owner(tmp_path, who,
                                                          says):
    """It waits for a person: whoever put the question to them does not
    answer it for them."""
    w = _asked(tmp_path)
    w.led.set_status("o1", "BLOCKED", reason="which slab is meant?")
    head = w.log.head().seq

    def opened(by):
        _by(w, by).set_status("o1", "OPEN", reason="the thick one")
    if says is None:
        opened(who)
    else:
        with pytest.raises(R.ResearchError, match=says):
            opened(who)
        assert w.log.head().seq == head
        w.log.append(actor=who, action=R.ACT_STATUS, target="o1", payload={
            "target_id": "o1", "status": "OPEN", "reason": "the thick one",
            "basis": []})
        with pytest.raises(R.ResearchError, match=says):
            w.reload()
    second = _second(w)
    assert len(second) == (says is not None), second


@pytest.mark.parametrize("what", sorted(_OF_IT))
@pytest.mark.parametrize("who, granted, says", [
    ("second", ("EXECUTOR", "objective:o1"), None),
    ("second", ("EXECUTOR", "objective:*"), None),
    ("second", ("EXECUTOR", "objective:o2"), "OUT_OF_SCOPE"),
    ("second", ("VERIFIER", "*"), "NOT_GRANTED"),
    ("second", None, "NOT_GRANTED"),
    ("owner", None, "unless it is a status")],
    ids=["this objective", "any", "another", "another role", "none",
         "its owner"])
def test_the_registry_says_who_records_what_became_of_an_objective(
        tmp_path, who, granted, says, what):
    """AUD-285. Under a registry a policy, a record and a task each asked for
    a role, and what became of a question for none. Its owner says how it
    stands without one."""
    from agent_substrate import roles as RR
    if says == "unless it is a status":
        says = None if what in ("a withdrawal", "its end") else "NOT_GRANTED"
    reg = RR.RoleRegistry([RR.RoleGrant(f"g-{i}", name, role, (scope,))
                           for i, (name, role, scope) in enumerate((
                               (R.CONTROLLER_ID, "EXECUTOR", "objective:o1"),
                               ("governed", "PROPOSER", "kind:*"),
                               ("reviewer", "VERIFIER", "kind:*"),
                               *([(who, *granted)] if granted else [])))])
    w = _asked(tmp_path)
    second, noted = _recorded(w, who, what, says=says, roles=reg)
    if says:
        assert "acts as EXECUTOR over 'objective:o1'" in noted[0] \
            and says in noted[0]


def _second(w, **given) -> list:
    from agent_substrate.reconstruct import reconstruct_subsystems
    return reconstruct_subsystems(w.log, **given).anomalies


@pytest.mark.parametrize("forge, note", [
    (lambda w: w.log.append(
        actor="agent-a", action=R.ACT_OBJECTIVE, target="o2",
        payload={"objective": {"objective_id": "o2", "statement": "s",
                               "owner": "owner", "parent_id": None,
                               "limits": {"max_steps": 1,
                                          "max_inference_calls": 1}}}),
     "in 'owner''s name"),
    (lambda w: w.log.append(
        actor="agent-a", action=R.ACT_HYPOTHESIS, target="h1",
        payload={"hypothesis": {
            **ASKED["HYPOTHESIS"], "objective_id": "o1",
            "proposal_id": w.proposal("prop-1"),
            "proposed_by": "agent-a"}}),
     "recording its own hypothesis"),
    (lambda w: (w.hypothesis(), w.verified(value=450.0), w.observe(),
                w.log.append(actor=R.CONTROLLER_ID, action=R.ACT_STATUS,
                             target="h1", payload={
                                 "target_id": "h1", "status": "SUPPORTED",
                                 "reason": "forged", "basis": ["obs-1"]})),
     "do not give"),
    (lambda w: (w.verified(state="REJECTED"), w.log.append(
        actor=R.CONTROLLER_ID, action=R.ACT_OBSERVATION, target="obs-1",
        payload={"observation": {
            "observation_id": "obs-1", "objective_id": "o1",
            "record_id": "rec-1", "result_bundle": "0" * 64,
            "model_id": "thermal.slab_transient", "values": {}}})),
     "'REJECTED'"),
    (lambda w: (w.hypothesis(), w.log.append(
        actor=R.CONTROLLER_ID, action=R.ACT_STATUS, target="o1",
        payload={"target_id": "o1", "status": "CONCLUDED",
                 "reason": "forged", "basis": ["h1"]})),
     "no decided hypothesis"),
    (lambda w: [w.log.append(
        actor=R.CONTROLLER_ID, action=R.ACT_STEP, target="o1",
        payload={"step": {"objective_id": "o1", "step": n,
                          "proposal_id": None, "act": "INFER",
                          "outcome": "OK", "detail": ""}})
        for n in range(1, 7)],
     "past its objective's limit"),
    (lambda w: (w.asking(), w.verified(parameters={"L_m": 9.0}),
                w.log.append(
        actor=R.CONTROLLER_ID, action=R.ACT_OBSERVATION, target="obs-1",
        payload={"observation": {
            "observation_id": "obs-1", "objective_id": "oq",
            "record_id": "rec-1",
            "result_bundle": digest_bytes(w.bundles["rec-1"]),
            "model_id": "thermal.slab_transient",
            "values": R.values_of(json.loads(w.bundles["rec-1"])),
            "parameter_digest": digest({"L_m": 9.0})}})),
     "another model or another point"),
    (lambda w: (w.asking(), w.hypothesis("h-easy", objective="oq",
                                         prediction=dict(PRED, value=1e9)),
                w.verified(parameters=POINT),
                w.observe(objective="oq"),
                w.led.evaluate_hypothesis("h-easy"),
                w.log.append(actor=R.CONTROLLER_ID, action=R.ACT_STATUS,
                             target="oq", payload={
                                 "target_id": "oq", "status": "CONCLUDED",
                                 "reason": "forged", "basis": ["h-easy"]})),
     "does not make the prediction"),
    (lambda w: w.log.append(
        actor="owner", action=R.ACT_OBJECTIVE, target="oq",
        payload={"objective": {
            "objective_id": "oq", "statement": "s", "owner": "owner",
            "parent_id": None,
            "limits": {"max_steps": 1, "max_inference_calls": 1},
            "question": {"prediction": dict(PRED)}}}),
     "not a prediction and a documented point"),
    (lambda w: (w.led.register(objective_id="oa", statement="s",
                               owner="owner", max_steps=2,
                               max_inference_calls=2,
                               assignees=["agent-a"]),
                w.log.append(
        actor=R.CONTROLLER_ID, action=R.ACT_HYPOTHESIS, target="h1",
        payload={"hypothesis": {
            **ASKED["HYPOTHESIS"], "objective_id": "oa",
            "proposal_id": w.proposal("prop-9", agent="agent-b"),
            "proposed_by": "agent-b"}})),
     "not assigned to its objective"),
])
def test_the_second_reader_notes_each_forgery_too(w, forge, note):
    forge(w)
    with pytest.raises(R.ResearchError):
        w.reload()
    found = _second(w)
    assert any(note in a for a in found), found


# -------------------------------------- what an observation says (AUD-372)

#: What a check found of rec-1's one output: a little off, within its error.
FOUND = {"agreement": [["T_at_half", {"value": 350.25, "unit": "K",
                                      "resolution": 0.5}]]}


def _append_observation(w, **over):
    """An observation of rec-1 as its ledger writes it, but for ``over``,
    past the ledger."""
    bundle = json.loads(w.bundles["rec-1"])
    body = {"observation_id": "obs-1", "objective_id": "o1",
            "record_id": "rec-1",
            "result_bundle": digest_bytes(w.bundles["rec-1"]),
            "model_id": bundle["model_id"],
            "values": R.observed_values(bundle, FOUND),
            "parameter_digest": bundle["parameter_digest"], **over}
    w.log.append(actor=R.CONTROLLER_ID, action=R.ACT_OBSERVATION,
                 target="obs-1", payload={"observation": {
                     k: v for k, v in body.items() if v is not None}})


def _says(**over) -> dict:
    return {"values": {"T_at_half": {"value": 350.0, "unit": "K",
                                     "resolution": 0.75, **over}}}


def test_control_an_observation_that_says_what_its_bundle_does(w):
    w.verified(parameters=POINT, report=FOUND)
    _append_observation(w, **_says())
    assert w.reload().get("obs-1").status == "CURRENT"
    assert _second(w, evidence=w.evidence) == []


def _hypothesis_for(named):
    return lambda w: _hypothesis_past_the_ledger(
        w, w.proposal("prop-x", hypothesis_id="hx"), hypothesis_id="hx",
        objective_id=named)


def _observation_for(named):
    return lambda w: _append_observation(w, objective_id=named, **_says())


def _step_of(named):
    return lambda w: w.log.append(
        actor=R.CONTROLLER_ID, action=R.ACT_STEP, target=named,
        payload={"step": {"objective_id": named, "step": 1,
                          "proposal_id": None, "act": "INFER",
                          "outcome": "OK", "detail": ""}})


def _freshness_for(named):
    return lambda w: w.log.append(
        actor="owner", action=R.ACT_FRESHNESS, target="fp",
        payload={"freshness": {
            "policy_id": "fp", "objective_id": named, "kind": "HISTORICAL",
            "model_id": "thermal.slab_transient", "params": {},
            "rationale": "it is asked about as it was"}})


def _said_of(rid, status, *basis):
    return lambda w: w.log.append(
        actor=R.CONTROLLER_ID, action=R.ACT_STATUS, target=rid,
        payload={"target_id": rid, "status": status, "reason": "forged",
                 "basis": list(basis)})


def _seen(w, *hypotheses):
    """rec-1 verified and observed as obs-1, and what follows from it for
    each of ``hypotheses``."""
    for n, hid in enumerate(hypotheses):
        w.hypothesis(hid, f"prop-{n}")
    w.verified(parameters=POINT, report=FOUND)
    w.observe()
    for hid in hypotheses:
        assert w.led.evaluate_hypothesis(hid) == "SUPPORTED"


_FOR = {
    "a hypothesis for nothing": (
        lambda w: None, _hypothesis_for("nowhere"),
        "'nowhere', which is not an open objective", "that is not open"),
    "a hypothesis for a hypothesis": (
        lambda w: w.hypothesis(), _hypothesis_for("h1"),
        "'h1', which is not an open objective", "that is not open"),
    "a hypothesis for a question that has ended": (
        lambda w: w.led.set_status("o1", "EXHAUSTED", reason="no step left"),
        _hypothesis_for("o1"),
        "'o1', which is not an open objective", "that is not open"),
    "an observation for a hypothesis": (
        lambda w: (w.hypothesis(), w.verified(parameters=POINT,
                                              report=FOUND)),
        _observation_for("h1"), "'h1', which is no objective",
        "'h1', which is no objective"),
    "a step of nothing": (
        lambda w: None, _step_of("nowhere"), "a step of no objective",
        "of no objective"),
    "a step of a hypothesis": (
        lambda w: w.hypothesis(), _step_of("h1"), "a step of no objective",
        "of no objective"),
    "a step of an observation": (
        lambda w: _seen(w), _step_of("obs-1"), "a step of no objective",
        "of no objective"),
    "how long a hypothesis is good": (
        lambda w: w.hypothesis(), _freshness_for("h1"),
        "'h1', which is no objective", "'h1', which is not its objective"),
    "a verdict on nothing": (
        lambda w: w.hypothesis(), _said_of("h1", "INCONCLUSIVE"),
        "not all current observations", "do not give"),
    "a verdict on what nobody recorded": (
        lambda w: w.hypothesis(), _said_of("h1", "SUPPORTED", "nowhere"),
        "not all current observations", "do not give"),
    "a verdict on an observation and something else": (
        lambda w: (w.hypothesis(), w.hypothesis("h2", "prop-2"), _seen(w)),
        _said_of("h1", "SUPPORTED", "obs-1", "h2"),
        "not all current observations", "do not give"),
    "a verdict on another hypothesis": (
        lambda w: _seen(w, "h1", "h2"), _said_of("h1", "SUPPORTED", "h2"),
        "not all current observations", "do not give"),
    "an end on nothing": (
        lambda w: _seen(w, "h1"), _said_of("o1", "CONCLUDED"),
        "one current, decided hypothesis", "no decided hypothesis"),
    "an end on an observation": (
        lambda w: _seen(w, "h1"), _said_of("o1", "CONCLUDED", "obs-1"),
        "one current, decided hypothesis", "no decided hypothesis"),
    "an end on two": (
        lambda w: _seen(w, "h1", "h2"),
        _said_of("o1", "CONCLUDED", "h1", "h2"),
        "one current, decided hypothesis", "no decided hypothesis"),
    "an end on another question's": (
        lambda w: (_seen(w, "h1"), w.led.register(
            objective_id="o2", statement="another", owner="owner",
            max_steps=2, max_inference_calls=2)),
        _said_of("o2", "CONCLUDED", "h1"),
        "one current, decided hypothesis", "no decided hypothesis"),
}


@pytest.mark.parametrize("before, forge, first, second", list(_FOR.values()),
                         ids=list(_FOR))
def test_a_record_is_for_what_its_kind_is_for(w, before, forge, first,
                                              second):
    """AUD-410. Both readers refused each of these, and no test asked it of
    either: a hypothesis is for an open objective, a step, an observation and
    a policy for an objective, a verdict stands on observations, and an end
    on one decided hypothesis of the objective that ends."""
    before(w)
    w.reload()
    assert _second(w, evidence=w.evidence) == []
    forge(w)
    with pytest.raises(R.ResearchError, match=first):
        w.reload()
    (said,) = _second(w, evidence=w.evidence)
    assert second in said


@pytest.mark.parametrize("over, what", [
    (_says(value=1000000.0), "values"), (_says(unit="degC"), "values"),
    (_says(resolution=0.5), "values"), ({"values": {}}, "values"),
    ({"model_id": "another.model"}, "model_id"),
    ({"parameter_digest": "0" * 64}, "parameter_digest"),
    ({"parameter_digest": None}, "parameter_digest"),
    ({"observed_at": "2026-01-01T00:00:00+00:00"}, "observed_at"),
], ids=["another-value", "another-unit", "surer-than-the-check", "nothing",
        "of-another-model", "at-another-point", "at-no-point",
        "at-a-time-not-given"])
def test_an_observation_says_what_its_bundle_does_to_both_readers(
        w, over, what):
    """The first reader refuses it. The second, with the same evidence in
    its hands, said nothing, and what was decided on it stood."""
    w.verified(parameters=POINT, report=FOUND)
    _append_observation(w, **over)
    with pytest.raises(R.ResearchError, match="its bundle does not hold"):
        w.reload()
    (said,) = _second(w, evidence=w.evidence)
    assert f"says its {what} are" in said and "its bundle holds" in said
    # and without the evidence nobody has asked
    assert _second(w) == []


@pytest.mark.parametrize("gone", ["bundle", "report"])
def test_an_observation_of_what_is_not_held_is_refused_by_both(w, gone):
    from agent_substrate.evidence import EvidenceError
    w.verified(parameters=POINT, report=FOUND)
    _append_observation(w)
    sha = digest_bytes(w.bundles["rec-1"] if gone == "bundle"
                       else json.dumps(FOUND).encode())
    (w.evidence.root / sha[:2] / sha[2:]).unlink()
    with pytest.raises((R.ResearchError, EvidenceError)):
        w.reload()
    (said,) = _second(w, evidence=w.evidence)
    assert "is not held" in said and sha[:12] in said


def test_an_observation_of_a_bundle_that_is_no_object_is_refused(w):
    w.verified(parameters=POINT, report=FOUND)
    dg = w.evidence.put(b"[1, 2]")
    store = w.store()
    store.create(record_id="rec-2", kind="result", proposer="governed",
                 evidence={"result_bundle": dg})
    store.transition(record_id="rec-2", dst=State.UNDER_REVIEW,
                     actor="reviewer", role=Role.VERIFIER)
    store.transition(record_id="rec-2", dst=State.VERIFIED, actor="reviewer",
                     role=Role.VERIFIER, evidence={
                         "verification_report": w.evidence.put(b"checked")})
    _append_observation(w, record_id="rec-2", result_bundle=dg)
    with pytest.raises(R.ResearchError, match="not a JSON object"):
        w.reload()
    (said,) = _second(w, evidence=w.evidence)
    assert "no JSON object" in said


_QUANTITY = {"value": 350.0, "unit": "K", "resolution": 0.5}
_OK = {"name": "T_at_half", "status": "OK", "quantity": _QUANTITY}


@pytest.mark.parametrize("outputs", [
    [_OK], [], None, {"T_at_half": _OK}, ["T_at_half", _OK],
    [{**_OK, "status": "FAILED"}], [{**_OK, "name": 3}], [_OK, _OK],
    [{**_OK, "quantity": None}], [{**_OK, "quantity": [350.0]}],
    [_OK, {**_OK, "name": "T_at_0"}],
    *([{**_OK, "quantity": {**_QUANTITY, **q}}] for q in (
        {"value": "350"}, {"value": None}, {"value": True}, {"value": 350},
        {"resolution": None}, {"resolution": 0}, {"resolution": True},
        {"resolution": "0.5"}, {"resolution": -0.5}, {"unit": None})),
])
@pytest.mark.parametrize("report", [
    None, "not JSON", {}, {"agreement": None}, {"agreement": []},
    {"agreement": {"T_at_half": _QUANTITY}}, FOUND,
    {"agreement": [*FOUND["agreement"], ["T_at_half", _QUANTITY]]},
    *({"agreement": [one]} for one in (
        "T_at_half", ["T_at_half"], ["T_at_half", _QUANTITY, 1],
        [3, _QUANTITY], ["T_at_half", None], ["T_at_0", _QUANTITY],
        *(["T_at_half", {**_QUANTITY, **q}] for q in (
            {"value": "350"}, {"value": True}, {"resolution": None},
            {"resolution": -1.0}, {"resolution": 0.0}, {"value": 10**400})))),
])
def test_both_readers_read_a_bundle_alike(outputs, report):
    """What an observation may say of it, stated twice."""
    from agent_substrate.reconstruct import _rs_values
    bundle = {"outputs": outputs}
    assert _rs_values(bundle, report) == R.observed_values(bundle, report)


# ------------------------------------ a standing the store refuses (AUD-111)

def _past_the_store(w, actor, src, dst, evidence):
    """A record.transition of rec-1 appended past the store, shaped as the
    store writes one, by whoever can append."""
    w.log.append(actor=actor, action="record.transition", target="rec-1",
                 payload={"record_id": "rec-1", "src": src, "dst": dst,
                          "role": "VERIFIER", "evidence": evidence,
                          "policy_id": None, "stale_reason": None,
                          "edge_reason": "forged", "idempotency_key": None})


def _report(w):
    return {"verification_report": w.evidence.put(b"a report nobody made")}


def _never_proposed(w):
    """A record nobody proposed, made VERIFIED by whoever appended it."""
    dg = w.bundle()
    w.log.append(actor="mallory", action="record.create", target="rec-1",
                 payload={"record_id": "rec-1",
                          "evidence": {"result_bundle": dg}})
    w.log.append(actor="mallory", action="record.transition", target="rec-1",
                 payload={"record_id": "rec-1", "dst": "VERIFIED"})


#: A result made VERIFIED past the store, each way the store refuses; the
#: store's own words for it; and the state the record replay leaves the
#: record in, None for one it never created.
STANDING_REFUSED = [
    (_never_proposed, "a record.create record this reducer cannot read",
     None),
    (lambda w: (w.verified(state="PROPOSED"), _past_the_store(
        w, "reviewer", "PROPOSED", "VERIFIED", _report(w))),
     "no edge PROPOSED -> VERIFIED", "PROPOSED"),
    (lambda w: (w.verified(state="UNDER_REVIEW"), _past_the_store(
        w, "governed", "UNDER_REVIEW", "VERIFIED", _report(w))),
     "'governed' proposed rec-1 and may not also perform", "UNDER_REVIEW"),
    (lambda w: (w.verified(state="UNDER_REVIEW"), _past_the_store(
        w, "reviewer", "UNDER_REVIEW", "VERIFIED", {})),
     r"requires evidence \['verification_report'\]", "UNDER_REVIEW"),
    (lambda w: (w.verified(state="STALE"), _past_the_store(
        w, "reviewer", "STALE", "VERIFIED", _report(w))),
     "no edge STALE -> VERIFIED", "STALE"),
    (lambda w: (w.verified(state="REJECTED"), _past_the_store(
        w, "reviewer", "UNDER_REVIEW", "VERIFIED", _report(w))),
     "is REJECTED, but the record moves it from UNDER_REVIEW", "REJECTED"),
]
STANDING_IDS = ["never proposed", "past review", "by its proposer",
                "on no report", "back from STALE", "from a state it left"]


@pytest.mark.parametrize("forge, words, state", STANDING_REFUSED,
                         ids=STANDING_IDS)
def test_a_standing_the_store_refuses_grounds_no_observation(w, forge,
                                                             words, state):
    """AUD-111. The ledger read a record's state as the log left it, so a
    record.transition anyone appended made a result VERIFIED here that the
    store refuses, and an observation stood on it. Folded through the
    store's own reducer, the history is refused in the store's words,
    nothing is written, and it is refused again on every load."""
    forge(w)
    before = w.log.head().seq
    with pytest.raises(R.ResearchError, match=words):
        w.observe()
    assert w.log.head().seq == before, "the observation was written"
    with pytest.raises(R.ResearchError, match=words):
        w.reload()
    with pytest.raises(StoreError, match=words):
        AuthorityStore(w.log, evidence=w.evidence).load()


@pytest.mark.parametrize("forge, words, state", STANDING_REFUSED,
                         ids=STANDING_IDS)
def test_the_second_reader_takes_no_standing_the_store_refuses(w, forge,
                                                              words, state):
    """AUD-111, in the second reader. Its subsystem replay read a record's
    state as the log left it too: an observation read from such a result,
    appended, passed unremarked while the record replay refused what made
    it VERIFIED. A record's state is now taken only from the record events
    the record replay takes, and the state it names is that replay's."""
    from agent_substrate.reconstruct import reconstruct
    forge(w)
    w.log.append(actor=R.CONTROLLER_ID, action=R.ACT_OBSERVATION,
                 target="obs-1", payload={"observation": {
                     "observation_id": "obs-1", "objective_id": "o1",
                     "record_id": "rec-1",
                     "result_bundle": digest_bytes(w.bundles["rec-1"]),
                     "model_id": "thermal.slab_transient",
                     "values": R.values_of(json.loads(w.bundles["rec-1"]))}})
    records = reconstruct(w.log)
    assert any("rec-1" in a for a in records.anomalies
               + records.unauthorized), "the record replay reports it"
    found = _second(w)
    assert any(a.endswith(f"an observation read from a record that is "
                          f"{state!r}") for a in found), found


def test_the_scientific_context_names_every_dependency_of_its_record(w):
    """AUD-111. The ledger took a record's dependencies from its create
    alone: one recorded later was missing from the scientific context of an
    observation read from it, which names what its standing rests on. Read
    from the store's record, it is there, and it adds no transition."""
    w.verified("rec-0")
    w.verified()
    w.store().add_dependency(record_id="rec-1", depends_on=("rec-0",))
    w.observe()
    ctx = w.led.scientific_context("obs-1")
    assert ctx["invalidation"]["record_depends_on"] == ["rec-0"]
    assert [(m["state"], m["by"]) for m in
            ctx["verification"]["transitions"]] == [
        ("PROPOSED", "governed"), ("UNDER_REVIEW", "reviewer"),
        ("VERIFIED", "reviewer")]


# ------------------------------- a writer behind the log observes (AUD-112)

#: A report stating its agreement: the check's own value of T_at_half and
#: its error, which bound the producer's value by |350 - 352| + 1.0 = 3.0.
_AGREED = {"agreement": [["T_at_half", {"value": 352.0, "resolution": 1.0}]]}


def _verified_since(w):
    w.verified(report=_AGREED)


def _verified_again_since(w):
    """VERIFIED on a report that states nothing, before the ledger reads;
    STALE, reviewed again and VERIFIED on one stating its agreement, after."""
    w.stale()
    store = w.store()
    store.transition(record_id="rec-1", dst=State.UNDER_REVIEW,
                     actor="reviewer", role=Role.VERIFIER)
    store.transition(record_id="rec-1", dst=State.VERIFIED, actor="reviewer",
                     role=Role.VERIFIER, evidence={
                         "verification_report": w.evidence.put(
                             json.dumps(_AGREED).encode())})


@pytest.mark.parametrize("before, since", [
    (lambda w: None, _verified_since),
    (lambda w: w.verified(), _verified_again_since),
], ids=["verified since", "verified again since"])
def test_a_ledger_behind_the_log_observes_as_one_just_loaded(w, before,
                                                             since):
    """AUD-112. observe() read the record's report from the view the ledger
    last loaded, before the lock: a ledger loaded before the record was
    VERIFIED on a report stating its agreement gave the producer's values,
    which the history, folded under the lock, bounds by the report; it
    refused the observation that a ledger just loaded wrote. It reads the
    record under the lock now, and writes what that ledger writes."""
    before(w)
    behind = w.reload()
    since(w)
    body = behind.observe(observation_id="obs-1", objective_id="o1",
                          record_id="rec-1", bundle_bytes=w.bundles["rec-1"])
    assert body["values"] == {"T_at_half": {"value": 350.0, "unit": "K",
                                            "resolution": 3.0}}
    again = w.reload()
    assert again.get("obs-1").body == body
    assert _second(w) == []


@pytest.mark.parametrize("rid", ["h9", "o1", "obs-1"],
                         ids=["not recorded", "an objective",
                              "an observation"])
def test_only_a_recorded_hypothesis_is_evaluated(w, rid):
    """AUD-113. evaluate_hypothesis() looked its id up raw: one not recorded
    raised KeyError, out of every caller's except ResearchError, and a
    record of another kind raised one reading its prediction. Each is the
    ledger's refusal now, and nothing is written."""
    w.verified()
    w.observe()
    refused(w, lambda: w.led.evaluate_hypothesis(rid),
            f"no hypothesis {rid!r}")
