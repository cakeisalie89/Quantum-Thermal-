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


@pytest.mark.parametrize("asked, limits, first, second", [
    ({"budget_id": "b9"}, {}, "BUDGET_UNKNOWN", "no such budget"),
    ({"caller": "mallory"}, {}, "CALLER_NOT_ALLOWED", "does not name"),
    ({"model": "other"}, {}, "MODEL_NOT_ALLOWED", "does not cover"),
    ({}, {"max_input_bytes": 10}, "prompt bytes", "prompt_bytes over"),
    ({"max_output_tokens": 1001}, {}, "output tokens", "output_tokens over"),
    ({"max_output_bytes": 10_001}, {}, "output bytes", "output_bytes over"),
    ({"timeout_s": 31}, {}, "timeout seconds", "timeout_s over"),
    ({"max_attempts": 4}, {}, "attempts", "max_attempts over"),
    ({}, {"max_calls": 1}, "calls: 1 held", "over the budget's totals"),
    ({}, {"max_input_tokens": 800}, "input tokens: ", "budget's totals"),
    ({}, {"max_output_tokens": 149}, "output tokens: ", "budget's totals"),
    ({}, {"max_calls_per_window": 1}, "RATE_LIMITED", "rate window"),
], ids=lambda x: str(x) if isinstance(x, dict) else None)
def test_a_granted_reservation_the_budget_refuses(tmp_path, asked, limits,
                                                  first, second):
    """One call is made under the budget, and a second is granted by a record
    that no gateway would write. Each limit is held by both readers."""
    w = G.World(tmp_path, **limits)
    if "max_input_bytes" not in limits:
        w.infer(w.request("a"))
    assert _anomalies(w) == []
    req = w.request("b", **asked)
    G._append_raw(w, I.ACT_RESERVE, req.request_id, G._granted(w, req))
    _both_refuse(w, first, second)


@pytest.mark.parametrize("asked, limits", [
    ({"max_output_tokens": 1000, "max_output_bytes": 10_000, "timeout_s": 30},
     {}),
    ({}, {"max_calls": 2}), ({}, {"max_output_tokens": 150}),
    ({}, {"max_calls_per_window": 2}),
], ids=str)
def test_a_granted_reservation_at_the_budget_s_edge(tmp_path, asked, limits):
    """CONTROL: exactly what the budget allows."""
    w = G.World(tmp_path, **limits)
    w.infer(w.request("a"))
    req = w.request("b", **asked)
    G._append_raw(w, I.ACT_RESERVE, req.request_id, G._granted(w, req))
    assert w.gateway().budget_usage("b1")["calls"] == 2
    assert _anomalies(w) == []


@pytest.mark.parametrize("asked, attempt, first, second", [
    ({"key": "once", "max_attempts": 1}, 2, "ATTEMPTS_EXHAUSTED",
     "more attempts than the request allows"),
    ({"key": "done"}, 2, "already has an answer", "after it was answered"),
    ({"key": "done", "max_output_tokens": 99}, 1, "one key, one question",
     "a second question for one key"),
], ids=["past its attempts", "after its answer", "another's key"])
def test_a_reservation_out_of_its_turn(tmp_path, asked, attempt, first,
                                       second):
    replies = [I.ProviderReply("ERROR"), G.ok()]
    w = G.World(tmp_path, lambda req, prompt, n: replies.pop(0))
    assert not w.infer(w.request("once", max_attempts=1)).ok
    assert w.infer(w.request("done")).ok
    req = w.request(**asked)
    G._append_raw(w, I.ACT_RESERVE, req.request_id,
                  G._granted(w, req, attempt=attempt))
    _both_refuse(w, first, second)


@pytest.mark.parametrize("change, first, second", [
    ({"request_id": "infer-" + "0" * 64}, "not its request's digest",
     "filed under another id"),
    ({"attempt": True}, "attempt True where the next is 1",
     "inference attempt True where 1 is next"),
    ({"attempt": 2}, "attempt 2 where the next is 1",
     "inference attempt 2 where 1 is next"),
    ({"granted": False, "refusal": "TIRED"}, "refusal 'TIRED' is not one of",
     "refusal 'TIRED' is not one"),
    ({"granted": False, "refusal": None}, "refusal None is not one of",
     "refusal None is not one"),
    ({"lease_until": 0}, "lease_until is not", "an inference lease that is"),
], ids=str)
def test_a_reservation_its_gateway_would_not_write(tmp_path, change, first,
                                                   second):
    w = G.World(tmp_path)
    p = {**G._granted(w, w.request()), **change}
    G._append_raw(w, I.ACT_RESERVE, p["request_id"], p)
    _both_refuse(w, first, second)


def test_a_budget_under_a_digest_that_is_not_its_own(tmp_path):
    w = G.World(tmp_path)
    G._append_raw(w, I.ACT_BUDGET, "b2", {
        "budget": G.budget(budget_id="b2").body(),
        "budget_digest": G.budget().digest()}, actor="owner")
    _both_refuse(w, "budget digest mismatch", "digest is not its own")


def test_a_budget_is_issued_once_or_with_the_same_terms(tmp_path):
    w = G.World(tmp_path)
    for calls, clean in ((20, True), (21, False)):
        b = G.budget(max_calls=calls)
        G._append_raw(w, I.ACT_BUDGET, "b1", {
            "budget": b.body(), "budget_digest": b.digest()}, actor="owner")
        if clean:
            assert w.gateway().budget_usage("b1")["calls"] == 0
            assert _anomalies(w) == []
    _both_refuse(w, "different terms", "with other terms")


def _in_flight(w):
    """A dispatched attempt, and the result its gateway would write."""
    req = w.request()
    att = w.gw._reserve(req, w.prompt)
    w.gw._dispatch(att)
    return req, att, {
        "request_id": req.request_id, "attempt": 1, "outcome": I.OK,
        "dispatched": True, "usage": G.USAGE,
        "cost_micro": I.cost_micro(G.budget().prices, G.MODEL, 100, 50),
        "overrun": False, "response_sha256": "0" * 64, "response_bytes": 1,
        "claimed": None, "error": "", "latency_ms": 1,
        "settled_by": "gateway"}


def test_a_result_as_its_gateway_writes_it_is_read_by_both(tmp_path):
    w = G.World(tmp_path)
    req, _, said = _in_flight(w)
    G._append_raw(w, I.ACT_RESULT, req.request_id, said)
    assert w.gateway().budget_usage("b1")["input_tokens"] == 100
    assert _anomalies(w) == []


@pytest.mark.parametrize("change, first, second", [
    ({"outcome": "FINE"}, "outcome 'FINE'", "inference outcome 'FINE'"),
    ({"outcome": I.NOT_SENT, "usage": None, "response_sha256": None,
      "cost_micro": 0}, "NOT_SENT for an attempt", "contradicts"),
    ({"dispatched": False}, "says dispatched=False", "contradicts"),
    ({"dispatched": 1}, "says dispatched=1", "contradicts"),
    ({"usage": None}, "OK without usage", "without usage"),
    ({"usage": [100, 50]}, "OK without usage", "without usage"),
    ({"usage": {"input_tokens": 100}}, "OK without usage", "without usage"),
    ({"usage": {**G.USAGE, "more": 1}}, "OK without usage", "without usage"),
    ({"usage": {**G.USAGE, "output_tokens": True}}, "OK without usage",
     "without usage"),
    ({"usage": {**G.USAGE, "output_tokens": "50"}}, "OK without usage",
     "without usage"),
    ({"usage": {**G.USAGE, "output_tokens": -1}}, "OK without usage",
     "without usage"),
    ({"response_sha256": None}, "OK without usage", "a response digest"),
    ({"cost_micro": 0}, "the rule gives", "where the rule gives"),
    ({"overrun": True}, "the rule gives", "where the rule gives"),
    ({"overrun": 0}, "the rule gives", "where the rule gives"),
    ({"usage": {**G.USAGE, "output_tokens": 101}, "cost_micro": 302},
     "the rule gives", "where the rule gives"),
    ({"usage": {"input_tokens": 800, "output_tokens": 0},
      "cost_micro": 800}, "the rule gives", "where the rule gives"),
], ids=lambda x: ", ".join(f"{k}={v}" for k, v in x.items())[:60]
   if isinstance(x, dict) else None)
def test_a_result_its_gateway_would_not_write(tmp_path, change, first,
                                              second):
    w = G.World(tmp_path)
    req, att, said = _in_flight(w)
    if first == "OK without usage":        # settled at what it was held at
        change = {"cost_micro": att.reserved_cost, **change}
    G._append_raw(w, I.ACT_RESULT, req.request_id, {**said, **change})
    _both_refuse(w, first, second)


@pytest.mark.parametrize("when, first, second", [
    ("again", "dispatched twice", "dispatched twice"),
    ("after its result", "after its result", "after its result"),
    ("late", "dispatched too late", "outside its lease"),
    ("never reserved", "no granted reservation", "no reservation granted"),
    ("of attempt True", "attempt True is not a", "no reservation granted"),
])
def test_a_dispatch_out_of_its_turn(tmp_path, when, first, second):
    w = G.World(tmp_path)
    if when in ("again", "after its result"):
        req, _, said = _in_flight(w)
        if when == "after its result":
            G._append_raw(w, I.ACT_RESULT, req.request_id, said)
    else:
        req = w.request()
        if when != "never reserved":
            w.gw._reserve(req, w.prompt)
        if when == "late":
            w.clock.t += I.LEASE_GRACE_S + 1
    G._append_raw(w, I.ACT_DISPATCH, req.request_id, {
        "request_id": req.request_id,
        "attempt": True if when == "of attempt True" else 1,
        "reserve_seq": 3})
    _both_refuse(w, first, second)


def test_a_granted_reservation_under_a_withdrawn_policy(tmp_path):
    w = G.World(tmp_path)
    w.policies.withdraw(G.POLICY, actor="owner", reason="done")
    req = w.request()
    G._append_raw(w, I.ACT_RESERVE, req.request_id, G._granted(w, req))
    _both_refuse(w, "CONTEXT_STALE", "policy no longer in force")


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
