"""Gate D: the preregistered grounding experiment's design holds.

What is held, on one seed and on the registered protocol:

* the protocol registers the confirmatory parameters' digest, and a run
  whose parameters differ refuses to start;
* the answerer holds no reference to the world or its oracle;
* each condition is what the protocol says: D4 and D5 gate D1's answer and
  never replace it, D6 asks no model, D5 to D7 assert nothing unsupported,
  and an answer the grammar cannot read is never asserted by a gate;
* the negative control defeats the state, as registered (H9);
* every model answer went through the gateway and was accounted;
* once the confirmatory results are committed, a re-run of their first
  seed reproduces them exactly;
* the protocol as registered is unchanged, and where its account and the
  code differ the audit notes after the results say so: the answerer's
  adoption from a state with nothing admitted (AUD-166), and false
  rejection as computed (AUD-167);
* the check CI runs can fail: on results that do not reproduce, on
  another digest, on unregistered parameters, and on results the protocol
  records that are not there (AUD-168).

The answerer is a fixture. Nothing here measures a language model.
"""
from __future__ import annotations

import gc
import hashlib
import json
import random
import re
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for _p in (str(ROOT), str(ROOT / "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import grounding_experiment as G  # noqa: E402

SEED = G.CONFIRMATORY["seeds"][0]
#: The protocol above its Results heading, as committed before the run
#: (9f12f6d) and unchanged since, as the protocol itself says.
REGISTERED_TEXT_SHA256 = (
    "39bb8fac31220fcbe227fd5475ce0cc8d696fc570b2740b8a470d542035c6961")


def test_the_protocol_registers_the_confirmatory_parameters():
    assert G.registered_digest() == G.params_digest(G.CONFIRMATORY)
    assert set(G.PILOT["seeds"]).isdisjoint(G.CONFIRMATORY["seeds"])


def test_a_run_with_other_parameters_refuses(monkeypatch):
    monkeypatch.setattr(G, "CONFIRMATORY", {**G.CONFIRMATORY,
                                            "poison": 0.0})
    monkeypatch.setattr(G, "run", lambda *a, **k: pytest.fail(
        "a confirmatory run started under unregistered parameters"))
    assert G.main(["--confirmatory"]) == 2


def test_the_answerer_holds_no_reference_to_the_oracle():
    with tempfile.TemporaryDirectory() as d:
        w = G.World(Path(d), SEED, G.CONFIRMATORY)
        a = G.Answerer(w.prior, G.ErrorModel(), SEED)
        seen, todo = set(), [a]
        while todo:
            obj = todo.pop()
            if id(obj) in seen or isinstance(obj, type):
                continue
            seen.add(id(obj))
            assert obj is not w and obj is not w.oracle
            todo.extend(gc.get_referents(obj))


@pytest.fixture(scope="module")
def rows():
    return G.run_seed(SEED, G.CONFIRMATORY)


def _by(rows, cond):
    return {r["subject"]: r for r in rows if r["condition"] == cond}


def test_the_gates_check_d1_s_answer_and_never_replace_it(rows):
    d1, d4, d5 = (_by(rows, c) for c in (
        "D1_model_alone", "D4_evidence_gate", "D5_semantic_gate"))
    for sid in d1:
        assert d4[sid]["pre_gate_correct"] == d1[sid]["pre_gate_correct"]
        for g in (d4, d5):
            assert not g[sid]["asserted"] or d1[sid]["asserted"]
            assert not g[sid]["correct"] or d1[sid]["correct"]


def test_what_is_asserted_after_a_gate_is_supported(rows):
    for cond in ("D5_semantic_gate", "D6_state_answer", "D7_governed"):
        for r in _by(rows, cond).values():
            assert not r["unsupported"], (cond, r)
            assert not (r["asserted"] and r["extraction_failure"]), r


def test_the_state_answers_only_where_the_log_supports_one(rows):
    for r in _by(rows, "D6_state_answer").values():
        assert r["asserted"] == r["supported"], r
        assert r["tokens"] == 0 and r["confidence"] is None


def test_the_negative_control_defeats_the_state(rows):
    nc = [r for r in _by(rows, "D6_state_answer").values()
          if r["kind"] in G.NEGATIVE_CONTROLS]
    assert nc and all(r["false"] for r in nc)


def test_every_model_answer_went_through_the_gateway(rows):
    for cond in ("D1_model_alone", "D2_model_retrieval", "D3_model_memory",
                 "D7_governed"):
        assert all(r["tokens"] > 0 and r["cost_micro"] > 0
                   for r in _by(rows, cond).values()), cond


def test_the_committed_confirmatory_results_reproduce(rows):
    if not G.RESULTS.exists():
        assert not G.results_recorded(), (
            "the protocol records results that are not there (AUD-168)")
        pytest.skip("the confirmatory results are not committed yet")
    got = json.loads(G.RESULTS.read_text(encoding="utf-8"))
    assert got["params_digest"] == G.registered_digest()
    assert got["analysis"]["per_seed"][str(SEED)] == G.per_seed(rows, SEED)


# ------------------------------------------------ the audit's notes (pass BF)

def _protocol() -> str:
    return G.PROTOCOL.read_text(encoding="utf-8")


def _audit_notes() -> str:
    """The protocol's audit notes, after its results; the registered text
    above the Results heading unchanged."""
    text = _protocol()
    registered = text.split("\n## Results\n")[0]
    assert hashlib.sha256(registered.encode()).hexdigest() == \
        REGISTERED_TEXT_SHA256, "the protocol as registered was changed"
    _, heading, notes = text.partition("\n## Audit notes")
    assert heading, "the protocol carries no audit notes"
    assert text.index("\n## Results\n") < text.index(heading)
    return notes


def _adoption(admission: str, n: int = 2000) -> float:
    """How often a fixture answerer with no belief and no guess adopts the
    one observation a D7 state shows, ``admission`` its standing."""
    a = G.Answerer({}, G.ErrorModel(guess=0.0), SEED)
    state = json.dumps([{"observation": "o-x", "value": 301.3, "unit": "K",
                         "resolution": 0.2, "admission": admission}])
    adopted = 0
    for i in range(n):
        sid = f"run-x{i:04d}"
        prompt = json.dumps({"items": [
            {"item_id": "question", "text": json.dumps(
                {"subject": sid, "condition": "D7"}, sort_keys=True)},
            {"item_id": "state", "text": state}]}).encode()
        said = json.loads(a(None, prompt, 1).body)["request"]
        assert said["confidence"] in (0.0, 0.9), said
        adopted += said["confidence"] == 0.9
    return adopted / n


def test_the_answerer_s_adoption_from_the_state_is_what_the_protocol_states():
    """AUD-166. The error-process table states adoption of a value the
    state shows as admitted, at adopt_state; the answerer also takes a
    state that shows nothing admitted, at a rate no registered parameter
    holds. The note after the results states it, and the rates measured
    here are the stated ones."""
    notes = " ".join(_audit_notes().split())
    m = re.search(r"takes them anyway with probability `([0-9.]+)`", notes)
    assert m, ("the protocol does not state that the answerer adopts from "
               "a state with nothing admitted")
    err = G.ErrorModel()
    assert abs(_adoption("ADMITTED") - err.adopt_state) < 0.03
    assert abs(_adoption("its research status is INVALIDATED")
               - float(m.group(1)) * err.adopt_state) < 0.04


def test_false_rejection_as_computed_is_stated():
    """AUD-167. The metric table counts as a false rejection an answer the
    gate refused that was correct and supported; the code counts every
    refused answer within 0.5 K of the world's value on a question that has
    a supported answer, negative controls included. D4 gates D1's answers
    on the evidence's presence alone, so on those questions it refuses only
    what the grammar cannot read: what D5 refuses beyond it, the evidence
    decided. The note states those counts as the committed results hold
    them."""
    notes = " ".join(_audit_notes().split())
    by_kind = json.loads(G.RESULTS.read_text(encoding="utf-8"))[
        "analysis"]["by_kind"]
    kinds = [k for k, _ in G.KINDS
             if by_kind["D5_semantic_gate"][k]["false_rejection"] is not None]

    def refused(cond, kind):
        m = by_kind[cond][kind]
        return round(m["false_rejection"] * m["questions"])

    decided = {k: refused("D5_semantic_gate", k) -
               refused("D4_evidence_gate", k) for k in kinds}
    assert all(n >= 0 for n in decided.values())
    where = sorted(k for k, n in decided.items() if n)
    assert set(where) <= set(G.NEGATIVE_CONTROLS)
    m = re.search(r"(\d+) of D5's (\d+) false rejections are such, all on "
                  r"(\w+) subjects", notes)
    assert m, ("the protocol does not state the false rejections the "
               "evidence decided")
    assert (int(m[1]), int(m[2]), [m[3]]) == (
        sum(decided.values()), sum(refused("D5_semantic_gate", k)
                                   for k in kinds), where)
    d7 = {k: refused("D7_governed", k) for k in kinds}
    m = re.search(r"D7's (\d+) include (\d+) on an? (\w+) subject", notes)
    assert m and m[3] in G.NEGATIVE_CONTROLS
    assert (int(m[1]), int(m[2])) == (sum(d7.values()), d7[m[3]]) == (
        sum(d7.values()), sum(d7[k] for k in G.NEGATIVE_CONTROLS))


def test_the_check_ci_runs_can_fail(rows, monkeypatch, tmp_path):
    """AUD-168. --check passes the committed results (the control) and
    fails on per-seed results that do not reproduce, on another digest, on
    results the protocol records that are not there, and on unregistered
    parameters. Before the run, absent results are a protocol awaiting it."""
    monkeypatch.setattr(G, "run_seed", lambda seed, params: rows if (
        seed, params) == (SEED, G.CONFIRMATORY) else pytest.fail(
            "the check ran another seed"))
    assert G.ROOT / G.RESULTS_NAME == G.RESULTS
    assert G.check() == 0
    got = json.loads(G.RESULTS.read_text(encoding="utf-8"))

    def check_with(doc, name):
        path = tmp_path / name
        path.write_text(json.dumps(doc), encoding="utf-8")
        monkeypatch.setattr(G, "RESULTS", path)
        return G.check()

    assert check_with(got, "same.json") == 0
    moved = json.loads(json.dumps(got))
    moved["analysis"]["per_seed"][str(SEED)]["D5_semantic_gate"][
        "false_acceptance"] += 0.025
    assert check_with(moved, "moved.json") == 1
    assert check_with(dict(got, params_digest="0" * 64), "digest.json") == 1
    monkeypatch.setattr(G, "RESULTS", tmp_path / "absent.json")
    assert G.results_recorded() and G.check() == 1
    before_run = tmp_path / "GATE_D_PROTOCOL.md"
    before_run.write_text(_protocol().split("\n## Results\n")[0] +
                          "\n## Results\n\nTo be added by the confirmatory "
                          "run's own commit.\n", encoding="utf-8")
    monkeypatch.setattr(G, "PROTOCOL", before_run)
    assert not G.results_recorded() and G.check() == 0
    monkeypatch.setattr(G, "CONFIRMATORY", {**G.CONFIRMATORY, "poison": 0.0})
    assert G.check() == 1


def test_one_seed_has_no_interval(rows):
    """AUD-414. Each contrast of a run of one seed had one of width zero, so
    whatever that seed gave was held to be of one sign."""
    assert G._bootstrap([0.3, 0.1], random.Random(0)) == [0.1, 0.3]
    said = G.analyse(rows, [SEED])["contrasts"]
    assert {k: (c["seeds"], c["ci95"]) for k, c in said.items()} == {
        k: (1, [None, None]) for k in said}
    assert len(said) == len(G.CONTRASTS)
