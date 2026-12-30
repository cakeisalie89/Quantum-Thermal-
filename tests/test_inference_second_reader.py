"""The inference records, read a second time.

``reconstruct_subsystems`` restates the gateway's rules without importing it.
A history the gateway wrote reads clean and agrees with the gateway about
what is held against each budget. A record appended around the gateway is
refused by the gateway's own replay AND reported by the second reader: two
implementations, each refusing the forgery for its own reasons.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
for _p in (str(ROOT), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_inference_gateway as G  # noqa: E402

from agent_substrate import inference as I  # noqa: E402
from agent_substrate import proposals as PR  # noqa: E402
from agent_substrate.canonical import digest  # noqa: E402
from agent_substrate.reconstruct import reconstruct_subsystems  # noqa: E402


def _anomalies(w) -> list:
    return reconstruct_subsystems(w.log).anomalies


def _both_refuse(w, match_primary: str, match_second: str) -> None:
    with pytest.raises(I.InferenceError, match=match_primary):
        w.gateway()
    found = _anomalies(w)
    assert any(match_second in a for a in found), found


def test_a_history_the_gateway_wrote_reads_clean_and_agrees(tmp_path):
    def script(req, prompt, n):
        return I.ProviderReply("ERROR") if n == 1 else G.ok()

    w = G.World(tmp_path, script, max_calls_per_window=4)
    w.infer(w.request("a"))
    w.infer(w.request("b"))
    with pytest.raises(I.InferenceRefused):
        w.infer(w.request("c"))            # rate window: a and b took two
    req = w.request("d")
    w.clock.t += 120
    att = w.gw._reserve(req, w.prompt)
    w.gw._dispatch(att)
    w.clock.t += req.timeout_s + I.LEASE_GRACE_S + 1
    w.gateway().recover()                              # LOST
    w.gw.withdraw_budget("b1", actor="owner", reason="done")
    sub = reconstruct_subsystems(w.log)
    assert sub.anomalies == [], sub.anomalies
    held = w.gateway().budget_usage("b1")
    b = sub.inference_budgets["b1"]
    assert (b["calls"], b["cost"], b["in"], b["out"]) == (
        held["calls"], held["cost_micro"], held["input_tokens"],
        held["output_tokens"])
    assert b["withdrawn_seq"] is not None


def test_a_budget_granted_by_anyone_but_the_root(tmp_path):
    w = G.World(tmp_path, publish=False)
    body = G.budget().body()
    G._append_raw(w, I.ACT_BUDGET, "b1", {"budget": body,
                                          "budget_digest": G.budget().digest()},
                  actor="mallory")
    _both_refuse(w, "root issuer", "grants spending")


def test_a_withdrawal_by_someone_else(tmp_path):
    w = G.World(tmp_path)
    G._append_raw(w, I.ACT_BUDGET, "b1", {"budget_id": "b1",
                                          "withdraw": True, "reason": "x"},
                  actor="mallory")
    _both_refuse(w, "withdrawn by whoever", "which 'owner' issued")


def test_a_granted_reservation_over_the_budget(tmp_path):
    w = G.World(tmp_path, max_cost_micro=10)
    req = w.request()
    G._append_raw(w, I.ACT_RESERVE, req.request_id, G._granted(w, req))
    _both_refuse(w, "BUDGET_EXHAUSTED", "over the budget's totals")


def test_a_granted_reservation_on_a_withdrawn_budget(tmp_path):
    """AUD-199: held of the gateway, and not of the second reader."""
    w = G.World(tmp_path)
    w.gw.withdraw_budget("b1", actor="owner", reason="done")
    req = w.request()
    G._append_raw(w, I.ACT_RESERVE, req.request_id, G._granted(w, req))
    _both_refuse(w, "BUDGET_WITHDRAWN", "a withdrawn budget")


def test_a_granted_reservation_for_a_stale_context(tmp_path):
    w = G.World(tmp_path)
    w.policies.publish(G._policy(2), actor="owner")
    req = w.request()
    G._append_raw(w, I.ACT_RESERVE, req.request_id, G._granted(w, req))
    _both_refuse(w, "CONTEXT_STALE", "policy no longer in force")


def test_a_granted_reservation_for_an_unrecorded_context(tmp_path):
    w = G.World(tmp_path)
    ctx = w.build_context(record=False, task="t9")
    req = w.request(context=ctx)
    G._append_raw(w, I.ACT_RESERVE, req.request_id, G._granted(w, req))
    _both_refuse(w, "CONTEXT_UNKNOWN", "no context.build")


def test_a_reservation_for_less_than_its_worst_case(tmp_path):
    w = G.World(tmp_path)
    req = w.request()
    G._append_raw(w, I.ACT_RESERVE, req.request_id, G._granted(
        w, req, reserved={"input_tokens": 1, "output_tokens": 1,
                          "cost_micro": 0}))
    _both_refuse(w, "worst case", "less than its worst")


def test_a_caller_reserving_its_own_spending(tmp_path):
    w = G.World(tmp_path)
    req = w.request()
    G._append_raw(w, I.ACT_RESERVE, req.request_id, G._granted(w, req),
                  actor=G.CALLER)
    _both_refuse(w, "own spending", "its own request")


def test_a_second_attempt_while_the_first_is_open(tmp_path):
    w = G.World(tmp_path)
    req = w.request()
    w.gw._reserve(req, w.prompt)
    G._append_raw(w, I.ACT_RESERVE, req.request_id, G._granted(
        w, req, attempt=2))
    _both_refuse(w, "an attempt is open", "while an attempt is open")


def test_an_answer_without_a_dispatch(tmp_path):
    w = G.World(tmp_path)
    req = w.request()
    w.gw._reserve(req, w.prompt)
    G._append_raw(w, I.ACT_RESULT, req.request_id, {
        "request_id": req.request_id, "attempt": 1, "outcome": I.OK,
        "dispatched": False, "usage": G.USAGE, "cost_micro": 0,
        "overrun": False, "response_sha256": "0" * 64, "response_bytes": 1,
        "claimed": None, "error": "", "latency_ms": 1,
        "settled_by": "gateway"})
    _both_refuse(w, "dispatched", "contradicts")


def test_a_settlement_at_the_wrong_cost(tmp_path):
    w = G.World(tmp_path)
    req = w.request()
    att = w.gw._reserve(req, w.prompt)
    w.gw._dispatch(att)
    G._append_raw(w, I.ACT_RESULT, req.request_id, {
        "request_id": req.request_id, "attempt": 1, "outcome": I.TIMEOUT,
        "dispatched": True, "usage": None, "cost_micro": 0,
        "overrun": False, "response_sha256": None, "response_bytes": None,
        "claimed": None, "error": "", "latency_ms": 1,
        "settled_by": "gateway"})
    _both_refuse(w, "the rule gives", "where the rule gives")


def test_a_recovery_inside_the_lease(tmp_path):
    w = G.World(tmp_path)
    req = w.request()
    att = w.gw._reserve(req, w.prompt)
    w.gw._dispatch(att)
    G._append_raw(w, I.ACT_RESULT, req.request_id, {
        "request_id": req.request_id, "attempt": 1, "outcome": I.LOST,
        "dispatched": True, "usage": None, "cost_micro": att.reserved_cost,
        "overrun": False, "response_sha256": None, "response_bytes": None,
        "claimed": None, "error": "", "latency_ms": None,
        "settled_by": "recovery"})
    _both_refuse(w, "lease still held", "inside the lease")


def test_a_dispatch_by_another_actor(tmp_path):
    w = G.World(tmp_path)
    req = w.request()
    w.gw._reserve(req, w.prompt)
    G._append_raw(w, I.ACT_DISPATCH, req.request_id, {
        "request_id": req.request_id, "attempt": 1, "reserve_seq": 3},
        actor="mallory")
    _both_refuse(w, "reserved it", "acts on an inference attempt")


def test_a_second_settlement(tmp_path):
    w = G.World(tmp_path)
    out = w.infer()
    res = w.records(I.ACT_RESULT)[0].payload
    G._append_raw(w, I.ACT_RESULT, out.request_id, dict(res))
    _both_refuse(w, "settled twice", "settled twice")


def test_a_v2_receipt_naming_an_inference_never_granted(tmp_path):
    """The ingress refuses it; appended around the ingress, the second
    reader still finds it."""
    w = G.World(tmp_path)
    out = w.infer()
    rec = I.envelope_from_inference(
        out, context=G._retrieval(), agent_id=G.CALLER,
        manifest_digest=w.context.manifest.digest())
    rec["inference"]["request_id"] = "infer-" + "9" * 64
    rec = PR.seal(rec)
    env = PR.ProposalEnvelope.parse(rec)
    w.log.append(actor=PR.INGRESS_ID, action=PR.ACT_PROPOSAL_RECEIVE,
                 target=env.proposal_id,
                 payload={"envelope": env.record,
                          "envelope_digest": env.digest(),
                          "received_by": PR.INGRESS_ID,
                          "authority": PR.AUTHORITY})
    found = _anomalies(w)
    assert any("never granted" in a for a in found), found


def test_a_v2_receipt_in_another_agent_s_name(tmp_path):
    w = G.World(tmp_path)
    out = w.infer()
    rec = I.envelope_from_inference(
        out, context=G._retrieval(), agent_id="researcher-b",
        manifest_digest=w.context.manifest.digest())
    env = PR.ProposalEnvelope.parse(rec)
    w.log.append(actor=PR.INGRESS_ID, action=PR.ACT_PROPOSAL_RECEIVE,
                 target=env.proposal_id,
                 payload={"envelope": env.record,
                          "envelope_digest": env.digest(),
                          "received_by": PR.INGRESS_ID,
                          "authority": PR.AUTHORITY})
    found = _anomalies(w)
    assert any("asked a model" in a for a in found), found


def test_a_v2_receipt_the_gateway_wrote_reads_clean(tmp_path):
    w = G.World(tmp_path)
    out = w.infer()
    rec = I.envelope_from_inference(
        out, context=G._retrieval(), agent_id=G.CALLER,
        manifest_digest=w.context.manifest.digest())
    PR.ProposalIngress(w.log, inference_check=w.gw.binding_problems
                       ).receive(rec)
    assert _anomalies(w) == []


def test_an_answer_is_received_as_one_proposal(tmp_path):
    """AUD-357. Sealed with another retrieval context, one recorded answer
    is another envelope with an id of its own. Both were received, and a
    run it asked for could be executed under each."""
    w = G.World(tmp_path)
    out = w.infer()

    def sealed(query):
        return I.envelope_from_inference(
            out, context=PR.assemble_context(
                query, retrieve=lambda q, k: {"hits": []}),
            agent_id=G.CALLER, manifest_digest=w.context.manifest.digest())

    def ingress():
        return PR.ProposalIngress(w.log,
                                  inference_check=w.gw.binding_problems)

    # one that receives it, and one that reads of it afterwards
    held, late = ingress(), ingress()
    assert held.answered(out.request_id) is None
    assert late.answered(out.request_id) is None
    first = held.receive(sealed("one")).envelope
    # asked by itself: a restarted caller asks this before it seals anything
    assert late.answered(out.request_id)["envelope"].record == first.record
    assert held.receive(sealed("one")).duplicate
    before = w.log.head().seq
    for at in (held, late, ingress()):
        with pytest.raises(PR.ProposalRefused,
                           match=f"was received as {first.proposal_id}"):
            at.receive(sealed("another"))
        assert at.answered(out.request_id)["envelope"].record == first.record
        assert at.answered("infer-" + "0" * 64) is None
    assert w.log.head().seq == before
    assert _anomalies(w) == []
    # appended around the gate: no reader of receipts takes it
    env = PR.ProposalEnvelope.parse(sealed("another"))
    w.log.append(actor=PR.INGRESS_ID, action=PR.ACT_PROPOSAL_RECEIVE,
                 target=env.proposal_id,
                 payload={"envelope": env.record,
                          "envelope_digest": env.digest(),
                          "received_by": PR.INGRESS_ID,
                          "authority": PR.AUTHORITY})
    with pytest.raises(PR.ProposalRefused, match="is not received again"):
        PR.received(w.log)
    recon = reconstruct_subsystems(w.log)
    assert len(recon.anomalies) == 1 and \
        f"and is received again as {env.proposal_id}" in recon.anomalies[0]
    assert list(recon.proposals) == [first.proposal_id]


def test_an_answer_whose_receipt_was_not_written_is_received_as_nothing(
        tmp_path):
    """AUD-357. The receipt was judged, and then the signer had no key. The
    answer may still be received, and as another proposal."""
    from agent_substrate.events import EventLogError

    class NoKey:
        def prepare(self, _log, ev):
            raise EventLogError(f"no key for {ev.actor!r}")

    w = G.World(tmp_path)
    out = w.infer()

    def sealed(query):
        return I.envelope_from_inference(
            out, context=PR.assemble_context(
                query, retrieve=lambda q, k: {"hits": []}),
            agent_id=G.CALLER, manifest_digest=w.context.manifest.digest())
    ing = PR.ProposalIngress(w.log, inference_check=w.gw.binding_problems)
    was, w.log.signing = w.log.signing, NoKey()
    with pytest.raises(EventLogError, match="no key for"):
        ing.receive(sealed("one"))
    w.log.signing = was
    assert ing.answered(out.request_id) is None
    assert not ing.receive(sealed("another")).duplicate
    assert _anomalies(w) == []


# ------------------------------------------------ the gateway's parse (AUD-114)
#
# A budget, a request and an answer the gateway's own parse refuses. Each
# refuses every load of its history, so the second reader notes it rather
# than holding it. Each change below is one the parse refuses, on a record
# that is otherwise what a writer would append: a budget granted by the
# root under its own digest, a reservation filed under its request's own
# digest, an answer to a granted, dispatched attempt at the rule's cost.

#: (what is wrong, the change to a budget's body, the gateway's words)
_UNREADABLE_BUDGETS = [
    ("no calls", lambda b: b["limits"].update(max_calls=0),
     "max_calls must be an int >= 1"),
    ("no window", lambda b: b["limits"].update(window_s=0),
     "window_s must be an int >= 1"),
    ("a cost bound that is a bool",
     lambda b: b["limits"].update(max_cost_micro=True),
     "max_cost_micro must be an int >= 0"),
    ("no time for a request", lambda b: b["per_request"].update(timeout_s=0),
     "timeout_s must be an int >= 1"),
    ("a bound it does not have",
     lambda b: b["per_request"].update(extra=1),
     "budget.per_request must have exactly"),
    ("a bound missing", lambda b: b["limits"].pop("max_calls"),
     "budget.limits must have exactly"),
    ("models out of order", lambda b: (
        b.update(models=["zz-model", G.MODEL]),
        b["prices"].update({"zz-model": {"input": 1, "output": 1}})),
     "canonical form"),
    ("a caller twice", lambda b: b.update(callers=[G.CALLER, G.CALLER]),
     "without repeats"),
    ("no callers", lambda b: b.update(callers=[]), "a non-empty list"),
    ("a caller that is no name", lambda b: b.update(callers=["no name!"]),
     "budget.callers.. is not a name"),
    ("a provider that is no name", lambda b: b.update(provider="no name!"),
     "budget.provider is not a name"),
    ("an id that is no name", lambda b: b.update(budget_id="b 2"),
     "budget_id is not a name"),
    ("a price for a model it does not name", lambda b: b["prices"].update(
        {"zz-model": {"input": 1, "output": 1}}),
     "price exactly the models"),
    ("a price that is no int",
     lambda b: b["prices"][G.MODEL].update(input="1"),
     "input must be an int >= 0"),
    ("a price without its output",
     lambda b: b["prices"][G.MODEL].pop("output"), "must have exactly"),
    ("a field a budget does not have", lambda b: b.update(note="x"),
     "budget must have exactly"),
]


@pytest.mark.parametrize("what,change,words", _UNREADABLE_BUDGETS,
                         ids=[c[0] for c in _UNREADABLE_BUDGETS])
def test_a_budget_the_gateway_cannot_read(tmp_path, what, change, words):
    """Granted by the root under its own digest, and refused by the
    gateway's parse: the second reader notes it and holds no such budget
    (AUD-114)."""
    w = G.World(tmp_path)
    body = G.budget(budget_id="b2").body()
    change(body)
    G._append_raw(w, I.ACT_BUDGET, "b2", {"budget": body,
                                          "budget_digest": digest(body)},
                  actor="owner")
    _both_refuse(w, words, "an inference budget the gateway cannot read")
    assert set(reconstruct_subsystems(w.log).inference_budgets) == {"b1"}


#: (what is wrong, the change to a request's body, the gateway's words)
_UNREADABLE_REQUESTS = [
    ("another response schema",
     lambda r: r.update(response_schema="free-text/1"),
     "a proposal response"),
    ("a prompt digest that is not one",
     lambda r: r.update(prompt_sha256="p" * 64),
     "prompt_sha256 is not a digest"),
    ("a prompt digest in upper case",
     lambda r: r.update(prompt_sha256=r["prompt_sha256"].upper()),
     "prompt_sha256 is not a digest"),
    ("a manifest digest that is not one",
     lambda r: r.update(context_manifest_digest="sha256:" + "0" * 57),
     "context_manifest_digest is not a digest"),
    ("no purpose", lambda r: r.update(purpose=""), "1..200 characters"),
    ("a purpose too long", lambda r: r.update(purpose="p" * 201),
     "1..200 characters"),
    ("a key that is no name",
     lambda r: r.update(idempotency_key="not a name!"),
     "idempotency_key is not a name"),
    ("a caller that is no name", lambda r: r.update(caller="researcher a"),
     "request.caller is not a name"),
    ("a model that is no name", lambda r: r.update(model="-model"),
     "request.model is not a name"),
    ("a budget id that is no name", lambda r: r.update(budget_id="b" * 129),
     "request.budget_id is not a name"),
    ("no output tokens", lambda r: r.update(max_output_tokens=0),
     "max_output_tokens must be an int >= 1"),
    ("a prompt size that is a bool", lambda r: r.update(prompt_bytes=True),
     "prompt_bytes must be an int >= 1"),
    ("no attempts", lambda r: r.update(max_attempts=0),
     "max_attempts must be an int >= 1"),
]


@pytest.mark.parametrize("granted", [False, True], ids=["refused", "granted"])
@pytest.mark.parametrize("what,change,words", _UNREADABLE_REQUESTS,
                         ids=[c[0] for c in _UNREADABLE_REQUESTS])
def test_a_reservation_whose_request_the_gateway_cannot_read(
        tmp_path, what, change, words, granted):
    """A reservation filed under its request's own digest, recorded as
    refused or as granted at the request's worst case, whose request the
    gateway's parse refuses: the second reader notes it for that, as the
    gateway refuses it first for that, and holds no attempt (AUD-114)."""
    w = G.World(tmp_path)
    req = w.request(key="k-raw").body()
    change(req)
    rid = "infer-" + digest(req)
    p = {"request_id": rid, "request": req, "attempt": 1, "granted": False,
         "refusal": "BUDGET_UNKNOWN", "reason": "", "reserved": None,
         "lease_until": None}
    if granted:
        tin, tout = I.input_bound(req["prompt_bytes"]), req["max_output_tokens"]
        p.update(granted=True, refusal=None, reserved={
            "input_tokens": tin, "output_tokens": tout,
            "cost_micro": I.cost_micro(G.budget().prices, G.MODEL, tin,
                                       tout)},
            lease_until=w.clock.t + req["timeout_s"] + I.LEASE_GRACE_S)
    G._append_raw(w, I.ACT_RESERVE, rid, p)
    _both_refuse(w, words, "whose request the gateway cannot read")
    sub = reconstruct_subsystems(w.log)
    assert not sub.inference_attempts and not sub.inference_keys


@pytest.mark.parametrize("said", [1, "no", 0, None, "", []], ids=repr)
def test_a_reservation_is_granted_or_it_is_not(tmp_path, said):
    """AUD-374. 1 and "no" were a yes to the gateway and to this reader, and
    to the reader of a decision's chain a no; 0 and null were a refusal."""
    w = G.World(tmp_path)
    att = w.gw._reserve(w.request(), w.prompt)
    honest = w.log.read()[-1]
    assert honest.action == I.ACT_RESERVE and honest.payload["granted"] is True
    assert not reconstruct_subsystems(w.log).anomalies and att.attempt == 1
    other = w.request(key="k-other").body()
    rid = "infer-" + digest(other)
    G._append_raw(w, I.ACT_RESERVE, rid, {
        **honest.payload, "request": other, "request_id": rid,
        "refusal": None if said else "BUDGET_UNKNOWN", "granted": said})
    _both_refuse(w, "is granted or it is not", "is no yes and no no")
    assert not [k for k in reconstruct_subsystems(w.log).inference_attempts
                if k[0] == rid]


@pytest.mark.parametrize("named", ["not-a-digest", "A" * 64, "ab" * 31,
                                   "sha256:" + "0" * 64],
                         ids=["no digest", "upper case", "too short",
                              "prefixed"])
def test_an_answer_naming_its_response_by_no_digest(tmp_path, named):
    """An OK answer to a granted, dispatched attempt, at the rule's cost,
    naming its response by something that is no digest: the gateway refuses
    it, and the second reader notes it and holds the attempt unsettled
    (AUD-114)."""
    w = G.World(tmp_path)
    req = w.request()
    att = w.gw._reserve(req, w.prompt)
    w.gw._dispatch(att)
    cost, _, _, over = I.settlement(att, I.OK, G.USAGE, G.budget().prices,
                                    G.MODEL)
    G._append_raw(w, I.ACT_RESULT, req.request_id, {
        "request_id": req.request_id, "attempt": 1, "outcome": I.OK,
        "dispatched": True, "usage": dict(G.USAGE), "cost_micro": cost,
        "overrun": over, "response_sha256": named, "response_bytes": 10,
        "claimed": None, "error": "", "latency_ms": 1,
        "settled_by": "gateway"})
    _both_refuse(w, "OK without usage or a response",
                 "without usage or a response digest")
    held = reconstruct_subsystems(w.log).inference_attempts
    assert held[(req.request_id, 1)]["result"] is None
