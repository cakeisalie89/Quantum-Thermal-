"""What a package says of its history, held to the history (AUD-308, AUD-313,
AUD-314 and AUD-330): the DECISION level of tools/verify_assurance.py.

Each case is a consistent forgery of the committed package: one thing in the
history, or in what the record and the producer's proofs say of it, is
another, and every digest, hash and signature that it touches is made again
by tools/assurance_package.forge. The verifier refuses it at this level, at
the check that names what is wrong, and at no earlier one. The controls are
histories that differ from the committed one and that the producer's own
store and ledgers take, and the verifier takes them too.

The files, the evidence, the recheck and the registries are
tests/test_assurance_package.py's, and the helpers are shared with it.
"""
from __future__ import annotations

import json

import pytest

from test_assurance_package import (  # it also finds the tools
    _append, _assert_refused, _bundle, _decision, _events_of, _first, _forged,
    _grant, _observe, _refused_at, _self_verified, _threshold)
from test_assurance_package import _once  # noqa: F401 - the fixture
import verify_assurance as V  # noqa: E402


def _move(s, src, dst, role="VERIFIER", who="model-result-reviewer",
          **evidence):
    """A move of the result, recorded at the head."""
    rid = s["record"]["authorization"]["result_record"]["record_id"]
    _append(s, "record.transition", rid, who, {
        "src": src, "dst": dst, "record_id": rid, "role": role,
        "policy_id": "stage10.governed", "evidence": evidence, **(
            {"admission_policy": "scientific_result.admission/2"}
            if dst in V.STANDING else {})})


def _withdrawn(s):
    _move(s, "VERIFIED", "STALE", "SYSTEM", invalidated_by="a" * 64)


def _retracted(s):
    _append(s, "research.status", "h1", "research-controller",
            {"basis": [], "reason": "retracted", "status": "INCONCLUSIVE",
             "target_id": "h1"})


def _moved_point(s):
    obj = _events_of(s, "research.objective")[0]
    obj["payload"]["objective"]["question"]["parameters"]["q_W_m3"] = 2e7


def _other_question(s):
    s["record"]["question"]["statement"] = "a question nobody asked"


def _other_prediction(s):
    hyp = _events_of(s, "research.hypothesis", "h1")[0]
    hyp["payload"]["hypothesis"]["proposed_by"] = "someone else"


def _other_hypothesis(s):
    obj = _events_of(s, "research.objective")[0]
    obj["payload"]["objective"]["question"]["prediction"]["value"] = 999.0


def _other_bundle(s):
    rid = s["record"]["authorization"]["result_record"]["record_id"]
    create = _events_of(s, "record.create", rid)[0]
    create["payload"]["evidence"]["result_bundle"] = "0" * 64


def _uncaptured(s):
    for e in _events_of(s, "task.evidence"):
        e["payload"]["artifacts"] = {}


def _other_role(s):
    d = _decision(s, "verified")
    s["events"][d["seq"]]["payload"]["role"] = "PROMOTER"


def _other_observation(s):
    for e in _events_of(s, "research.observation"):
        e["payload"]["observation"]["values"]["T_at_half"][
            "resolution"] = 1.0


def _proof_of_another(s):
    s["json"]["decision_proof_verified"]["decision"]["seq"] -= 1


def _proof_cites_other(s):
    s["json"]["decision_proof_verified"]["record"]["evidence"].pop(
        "run_identity")


def _proof_unverified(s):
    for x in s["json"]["decision_proof_supported"]["basis"]:
        x["record_state"] = "PROPOSED"


def _unreported(s):
    s["record"]["authorization"]["decisions"].pop()


def _nowhere(s):
    s["record"]["question"]["registered_seq"] = 10 ** 6


def _self_verified_granted(s):
    """The proposer granted VERIFIER over the result's kind: every act
    authorized, so separation of duties alone refuses it."""
    rr = s["record"]["authorization"]["result_record"]
    _grant(s, rr["proposer"], "VERIFIER", f"kind:{rr['kind']}")
    _self_verified(s)


def _other_role_granted(s):
    """The reviewer granted PROMOTER too: the act is authorized, and the
    record's account of it is what disagrees."""
    d = _decision(s, "verified")
    rr = s["record"]["authorization"]["result_record"]
    _grant(s, d["actor"], "PROMOTER", f"kind:{rr['kind']}")
    _other_role(s)


def _misreported(s):
    _decision(s, "supported")["actor"] = "owner"


def _admitted_under(policy):
    def edit(s):
        d = _decision(s, "verified")
        s["events"][d["seq"]]["payload"]["admission_policy"] = policy
    return edit


def _agreement_stripped(s):
    """The report's agreement removed, its admission still /2: what the
    store refuses to admit, here past the store."""
    s["json"]["verification_report"].pop("agreement")


def _as_precise_as_the_producer(s):
    """AUD-025 itself: the observation keeps the producer's resolution,
    which the check's agreement does not support."""
    _observe(s, lambda name, q: {k: q[k] for k in ("value", "unit",
                                                   "resolution")})


RUN, CHECK = "model.thermal.slab_transient.run", "model.independent_check"
RESEARCHER, REVIEWER = "ai-researcher", "model-result-reviewer"
RUNNER, CHECKER = "stage10-worker", "model-check-worker"


def _result(s) -> dict:
    return s["record"]["authorization"]["result_record"]


def _task(s, tool) -> str:
    return next(e["target"] for e in _events_of(s, "task.create")
                if e["payload"]["tool_id"] == tool)


def _of_task(s, tool, action="task.transition", dst=None) -> dict:
    return next(e for e in _events_of(s, action, _task(s, tool))
                if dst in (None, e["payload"].get("dst")))


def _work_on_the_result(s, who):
    """``who`` granted every part in a record or a task, so that only the
    rules beside the registry's can refuse what it does."""
    for role in ("VERIFIER", "PROMOTER"):
        _grant(s, who, role, "kind:scientific_result")
    for role in ("EXECUTOR", "VERIFIER"):
        _grant(s, who, role, "tool:*")


def _by(tool, who):
    """The task of ``tool`` run by ``who`` from its lease on, as its records
    and its report say it."""
    def edit(s):
        was = _of_task(s, tool, "task.execution")["actor"]
        for e in s["events"]:
            if e["target"] == _task(s, tool) and e["actor"] == was:
                e["actor"] = who
                if "executed_by" in e["payload"]:
                    e["payload"]["executed_by"] = who
        if tool == CHECK:
            s["json"]["verification_report"]["verifier_id"] = who
        else:
            s["json"]["decision_proof_verified"]["execution"][
                "executor"] = who
        _work_on_the_result(s, who)
    return edit


def _withdraw(s, tool):
    """What a producer does that finds a run or a check wrong: its task is
    INVALIDATED, and what rested on it follows by records of its own."""
    tid = _task(s, tool)
    _append(s, "task.transition", tid, "system", {
        "src": "VERIFIED", "dst": "INVALIDATED", "role": "SYSTEM",
        "task_id": tid, "note": "found wrong"})


def _made_again(s, tool, who):
    """The task of ``tool`` done once more at the head, under another id and
    by ``who``: every record of the first again, and the same bytes."""
    was, tid = _task(s, tool), f"task-again-{who}"
    ran = _of_task(s, tool, "task.execution")["actor"]
    if who != ran:
        _work_on_the_result(s, who)
    for e in [e for e in s["events"] if e["action"].startswith("task.")
              and e["target"] == was
              and e["payload"].get("dst") != "INVALIDATED"]:
        p = json.loads(json.dumps({**e["payload"], "task_id": tid}))
        if "executed_by" in p:
            p["executed_by"] = who
        _append(s, e["action"], tid, who if e["actor"] == ran
                else e["actor"], p)


def _promoted(s, who="owner", **evidence):
    _work_on_the_result(s, who)
    _move(s, "VERIFIED", "PROMOTED", "PROMOTER", who,
          **(evidence or {"policy_id": "stage10.governed"}))
    s["record"]["authorization"]["final_state"] = "PROMOTED"


def _promoted_saying(**payload):
    """The result promoted by a record that says ``payload``."""
    def edit(s):
        _promoted(s)
        s["events"][-1]["payload"].update(payload)
    return edit


def _policy(s) -> dict:
    return _events_of(s, "policy.publish", "stage10.governed")[0]


def _published_by(who):
    """A second version of the result's policy, published by ``who``."""
    def edit(s):
        _grant(s, who, "POLICY_OWNER", "policy:*")
        e = _policy(s)
        p = json.loads(json.dumps(e["payload"]))
        p["document"]["version"] = 2
        _append(s, e["action"], e["target"], who, p)
    return edit


def _unbound(s):
    """A history that does not say who may publish its policies."""
    (e,) = _events_of(s, "authority.policy_binding")
    e.update(action="memory.write", target="a note")


def _edits(*edits):
    def edit(s):
        for x in edits:
            x(s)
    return edit


def _set(find, **values):
    """The payload of the record ``find`` gives, with ``values`` in it."""
    return lambda s: find(s)["payload"].update(values)


def _again(s, src, *steps):
    """The result moved on from ``src`` by the reviewer, step by step, and
    verified on a report that this package does not hold."""
    for dst in steps:
        _move(s, src, dst, **({"verification_report": "c" * 64}
                              if dst == "VERIFIED" else {}))
        src = dst


def _revoked_and_verified(s):
    _work_on_the_result(s, REVIEWER)
    _move(s, "VERIFIED", "REVOKED", "PROMOTER", revocation_reason="b" * 64)
    _again(s, "REVOKED", "VERIFIED")


def _verified_again(s, *before, stale=({"invalidated_by": "a" * 64},)):
    """The result verified on the reports ``before``, one after the other,
    withdrawn after each for what ``stale`` gives in turn, and verified at
    the head on the report of this package: which is the verification that
    the package reports."""
    d = _decision(s, "verified")
    report = s["record"]["evidence"]["verification_report"]
    first = s["events"][d["seq"]]["payload"]["evidence"]
    first["verification_report"], *then = *before, report
    for i, brings in enumerate(then):
        _move(s, "VERIFIED", "STALE", "SYSTEM", **stale[i])
        _move(s, "STALE", "UNDER_REVIEW")
        _move(s, "UNDER_REVIEW", "VERIFIED", verification_report=brings)
    last, was = s["events"][-1], s["events"][-2]
    d.update(seq=last["seq"], hash=last["hash"])
    p = s["json"]["decision_proof_verified"]
    p["decision"].update(seq=last["seq"], hash=last["hash"])
    p["head"] = {"seq": was["seq"], "hash": was["hash"]}


def _picked_up_by(who):
    def edit(s):
        (e,) = [e for e in _events_of(s, "record.transition")
                if e["payload"]["dst"] == "UNDER_REVIEW"]
        _work_on_the_result(s, who)
        e["actor"] = who
    return edit


def _pick_up(s):
    return next(e for e in _events_of(s, "record.transition")
                if e["payload"]["dst"] == "UNDER_REVIEW")


def _proposed_again(s, report_it=False):
    (e,) = _events_of(s, "record.create")
    _append(s, e["action"], e["target"], e["actor"],
            json.loads(json.dumps(e["payload"])))
    if report_it:
        _result(s)["created_seq"] = s["events"][-1]["seq"]


def _objective(s) -> dict:
    return _events_of(s, "research.objective")[0]


def _put_to(*agents):
    """The question put to ``agents``, and to no other."""
    return lambda s: _objective(s)["payload"]["objective"].update(
        assignees=list(agents))


def _named_too(kind, name):
    """Something else of the ledger recorded at the head under ``name``."""
    return lambda s: _append(s, f"research.{kind}", name,
                             "research-controller", {
                                 kind: {f"{kind}_id": name,
                                        "objective_id": "another"}})


def _fresh_for(objective):
    """The owner says how long an observation answers ``objective``."""
    return lambda s: _append(s, "research.freshness", "f1", "owner", {
        "freshness": {"policy_id": "f1", "objective_id": objective,
                      "model_id": "thermal.slab_transient",
                      "kind": "INTERVAL", "params": {"seconds": 1.0},
                      "rationale": "the slab ages"}})


def _concluded_first(s):
    """The question concluded on the hypothesis before that was decided: the
    two records in each other's place."""
    d = _decision(s, "supported")
    (end,) = _events_of(s, "research.status", "slab-q")
    i, j, was = d["seq"], end["seq"], s["original"]["hashes"]
    for k in ("actor", "action", "target", "payload"):
        a, b = s["events"][i], s["events"][j]
        a[k], b[k] = b[k], a[k]
    d.update(seq=j, hash=was[j])
    p = s["json"]["decision_proof_supported"]
    p["decision"].update(seq=j, hash=was[j])
    p["head"] = {"seq": j - 1, "hash": was[j - 1]}


def _closer_than_it_can_tell(s):
    """The question asks whether the slab is above a temperature so near its
    own that the observation, by its resolution, does not decide it, and the
    exact solution does."""
    seen = _events_of(s, "research.observation")[-1]["payload"][
        "observation"]["values"]["T_at_half"]
    exact = V.exact_temperature(_bundle(s)["parameters"], 0.5)
    below = exact - abs(exact - seen["value"])
    least = seen["value"] - seen["resolution"]
    value = (least + below) / 2
    assert least < value < below, "the exact solution would not tell either"
    for body in (_objective(s)["payload"]["objective"]["question"],
                 _hypothesis(s)["payload"]["hypothesis"],
                 s["record"]["hypothesis"],
                 s["json"]["decision_proof_supported"]["hypothesis"]):
        body["prediction"].update(op=">", value=value)


def _asked_again(s):
    e = _objective(s)
    _append(s, e["action"], e["target"], e["actor"], e["payload"])


def _asked_once_answered(s):
    """The owner asked about 999 K, and the question that the record reports
    was registered when its answer was known."""
    first = _objective(s)
    now = json.loads(json.dumps(first["payload"]))
    _append(s, first["action"], first["target"], first["actor"], now)
    first["target"] = "slab-q-at-first"
    body = first["payload"]["objective"]
    body["objective_id"] = first["target"]
    body["question"]["prediction"]["value"] = 999.0
    s["record"]["question"]["registered_seq"] = s["events"][-1]["seq"]


def _hypothesis(s) -> dict:
    return _events_of(s, "research.hypothesis")[0]


def _said_of(target, status, *basis):
    """Something said of ``target`` at the head, by the controller."""
    return lambda s: _append(s, "research.status", target,
                             "research-controller", {
                                 "target_id": target, "status": status,
                                 "basis": list(basis), "reason": "so"})


def _given_twice(s):
    """The same verdict on the same observation, and the second reported."""
    d = _decision(s, "supported")
    basis = s["events"][d["seq"]]["payload"]["basis"]
    _said_of("h1", "SUPPORTED", *basis)(s)
    d.update(seq=s["events"][-1]["seq"], hash=s["events"][-1]["hash"])


def _retracted_and_given_again(s):
    """The verdict retracted, which ends a hypothesis, and given again."""
    d = _decision(s, "supported")
    basis = s["events"][d["seq"]]["payload"]["basis"]
    _said_of("h1", "RETRACTED")(s)
    _said_of("h1", "SUPPORTED", *basis)(s)
    d.update(seq=s["events"][-1]["seq"], hash=s["events"][-1]["hash"])


def _observed_before_it_stood(s):
    """The observation recorded before the verification it rests on."""
    d = _decision(s, "verified")
    i, was = d["seq"], s["original"]["hashes"]
    for k in ("actor", "action", "target", "payload"):
        a, b = s["events"][i], s["events"][i + 1]
        a[k], b[k] = b[k], a[k]
    d.update(seq=i + 1, hash=was[i + 1])
    p = s["json"]["decision_proof_verified"]
    p["decision"].update(seq=i + 1, hash=was[i + 1])
    p["head"] = {"seq": i, "hash": was[i]}


def _recorded_by(tool, action, who):
    def edit(s):
        _of_task(s, tool, action)["actor"] = who
    return edit


def _captured_once_done(s):
    """What the run left, named by its runner once the task was over."""
    e = _of_task(s, RUN, "task.evidence")
    held, e["payload"]["artifacts"] = e["payload"]["artifacts"], {}
    _append(s, "task.evidence", e["target"], e["actor"],
            {"task_id": e["target"], "artifacts": held})


def _captured_when_completed(s):
    """The run completed, and only then the sweep of what it left: before it
    was verified, and before anything was decided on it."""
    a, b = _of_task(s, RUN, "task.evidence"), _of_task(s, RUN, dst="COMPLETED")
    assert a["seq"] < b["seq"] < _of_task(s, RUN, dst="VERIFIED")["seq"]
    for k in ("action", "target", "actor", "payload"):
        a[k], b[k] = b[k], a[k]


def _digested_to(s, digest="0" * 64):
    """A run whose record says that its result is another than it digests
    to, and a task completed on that."""
    e = _of_task(s, RUN, "task.execution")
    s["as_written"] = (e["seq"],)
    e["payload"]["result_digest"] = digest
    _of_task(s, RUN, dst="COMPLETED")["payload"]["result_digest"] = digest


def _without_the_field(s):
    field = s["record"]["evidence"]["temperature_field"]
    for e, k in ((_of_task(s, RUN, "task.execution"), "output_digests"),
                 (_of_task(s, RUN, "task.evidence"), "artifacts")):
        e["payload"][k] = {n: d for n, d in e["payload"][k].items()
                           if d != field}


def _asked_for(tool, **otherwise):
    """The task of ``tool`` created for other inputs than the package's
    work, in what ``otherwise`` says and in nothing else, and the rest of its
    history as it was: what it was asked for is in the digest that its
    creation states."""
    return lambda s: s.setdefault("asked", {}).update(
        {_task(s, tool): otherwise})


def _under_another_name(edit, name="another"):
    """What ``edit`` appends to the history, filed under ``name``: a reader
    that goes by the name does not see that it was said."""
    def filed(s):
        had = len(s["events"])
        edit(s)
        for e in s["events"][had:]:
            e["target"] = name
    return filed


NO_RUN = "a governed run made the bundle"
FILED = "filed under the name it speaks of"
APART = "and stand at the head of the history"
MOVES = "each of its moves is one its lifecycle has"


def _once_more(tool, who, *, first=(), then=()):
    """A run or a check withdrawn and made again by ``who``."""
    return _edits(lambda s: _withdraw(s, tool), *first,
                  lambda s: _made_again(s, tool, who), *then)


def _made_again_with(*put):
    """The run withdrawn and made again by another party, with ``put``
    recorded of the new task before it is completed, on the last run that it
    then has: each is given what the run and the sweep of its directory
    recorded."""
    def edit(s):
        _withdraw(s, RUN)
        had = len(s["events"])
        _made_again(s, RUN, "ai-colleague")
        made = s["events"][had:]
        del s["events"][had:], s["original"]["hashes"][had:]
        ran, swept = (next(e for e in made if e["action"] == a)
                      for a in ("task.execution", "task.evidence"))
        for e in made:
            if e["payload"].get("dst") == "COMPLETED":
                for one in put:
                    _append(s, *one(ran, swept))
                e["payload"]["result_digest"] = [
                    x for x in s["events"] if x["target"] == e["target"]
                    and x["action"] == "task.execution"][-1]["payload"][
                        "result_digest"]
            _append(s, *(e[k] for k in ("action", "target", "actor",
                                        "payload")))
    return edit


def _moved(src, dst, role, who=None):
    return lambda ran, _: (
        "task.transition", ran["target"], who or ran["actor"],
        {"src": src, "dst": dst, "role": role, "task_id": ran["target"],
         "note": ""})


def _ran(**otherwise):
    """The run's record once more, saying ``otherwise``: its result is
    another then, which the forger gives its digest."""
    return lambda ran, _: (ran["action"], ran["target"], ran["actor"],
                           {**json.loads(json.dumps(ran["payload"])),
                            "result_digest": V.sha(b"another run"),
                            **otherwise})


def _swept(ran, swept):
    return swept["action"], swept["target"], swept["actor"], swept["payload"]


def _by_another_tool(tool, other="stage10.emit_artifact"):
    """The task of ``tool`` made, run and recorded as one of ``other``, on
    inputs that say what a check's would: any tool can write any bytes."""
    def edit(s):
        made, ran = (_of_task(s, tool, f"task.{a}")
                     for a in ("create", "execution"))
        made["payload"]["tool_id"] = ran["payload"]["tool_id"] = other
        for role in ("PROPOSER", "EXECUTOR", "VERIFIER"):
            for who in {e["actor"] for e in s["events"]
                        if e["target"] == made["target"]}:
                _grant(s, who, role, "tool:*")
    return edit


def _verified_before_it_was_proposed(s):
    """The result's own creation at the head, and every move before it: the
    record that was first is of something else."""
    first = _events_of(s, "record.create")[0]
    payload, rid = json.loads(json.dumps(first["payload"])), first["target"]
    first["target"] = first["payload"]["record_id"] = "another"
    for e in _events_of(s, "record.transition", rid):
        _grant(s, e["actor"], "VERIFIER", "*")
    _append(s, "record.create", rid, first["actor"], payload)
    _result(s)["created_seq"] = s["events"][-1]["seq"]


def _observed_late(s):
    """The verdict rests on an observation that was recorded after it."""
    e = _events_of(s, "research.observation")[-1]
    payload = json.loads(json.dumps(e["payload"]))
    payload["observation"]["observation_id"] = "late"
    _append(s, e["action"], "late", e["actor"], payload)
    s["events"][_decision(s, "supported")["seq"]]["payload"][
        "basis"] = ["late"]


def _observed(**values):
    """What the verdict's observation gives as its values."""
    def edit(s):
        said = _events_of(s, "research.observation")[-1]["payload"][
            "observation"]
        said["values"] = {n: _first(_bundle(s)["outputs"], n)["quantity"]
                          if q is None else q for n, q in values.items()}
    return edit


#: The first attempt's supervisor was lost, and the task was handed out again.
A_SECOND_ATTEMPT = (_moved("EXECUTING", "QUEUED", "SYSTEM", "system"),
                    _moved("QUEUED", "LEASED", "WORKER"),
                    _moved("LEASED", "EXECUTING", "WORKER"))
LEFT_ELSE = {"output_digests": {"bundle": "0" * 64}}
DECISION_CASES = [
    ("self-verified", _self_verified_granted,
     "not the one that proposed it"),
    ("withdrawn", _withdrawn, "the result still stands"),
    ("retracted", _retracted, "the verdict still stands"),
    ("moved point", _moved_point, "answered the point the question asked"),
    ("other question", _other_question, "the one the owner registered"),
    ("other proposer", _other_prediction,
     "the hypothesis is in the history once"),
    ("other hypothesis", _other_hypothesis,
     "the hypothesis predicts what the question asked"),
    ("other bundle", _other_bundle, "the result was proposed as the record"),
    ("uncaptured", _uncaptured, "a governed run made the bundle"),
    ("other role", _other_role_granted,
     "the verification is in the history as"),
    ("other observation", _other_observation,
     "rests on an observation of this result"),
    ("proof of another", _proof_of_another,
     "proof of the verified decision is about this history"),
    ("proof cites other", _proof_cites_other,
     "cites this package's evidence and two parties"),
    ("proof unverified", _proof_unverified,
     "the proof of the verdict rests on this result"),
    ("unreported", _unreported, "reports the result's verification"),
    ("nowhere", _nowhere, "every position the record names"),
    ("misreported", _misreported, "the verdict is in the history as"),
    ("admitted under the older policy", _admitted_under(
        "scientific_result.admission/1"),
     "decided under an admission policy this verifier reads"),
    ("admitted under no policy it reads", _admitted_under(
        "scientific_result.admission/3"),
     "decided under an admission policy this verifier reads"),
    ("agreement stripped", _agreement_stripped,
     "decided under an admission policy this verifier reads"),
    ("as precise as the producer", _as_precise_as_the_producer,
     "no more precise than its check's agreement supports"),
    ("admitted under no policy it reads, stating none", lambda s: (
        _admitted_under("scientific_result.admission/3")(s),
        _agreement_stripped(s)),
     "decided under an admission policy this verifier reads"),
    # every move of the result is one its store takes (AUD-308)
    ("withdrawn, and verified by a record no store takes", _edits(
        _withdrawn, lambda s: _again(s, "STALE", "VERIFIED")), MOVES),
    ("withdrawn, and verified by a record that says it was under review",
     _edits(_withdrawn, lambda s: _again(s, "UNDER_REVIEW", "VERIFIED")),
     MOVES),
    ("revoked, and verified", _revoked_and_verified, MOVES),
    ("withdrawn, and verified again since", _edits(
        _withdrawn, lambda s: _again(s, "STALE", "UNDER_REVIEW",
                                     "VERIFIED")),
     "the result still stands"),
    ("picked up by its proposer", _picked_up_by(RESEARCHER), MOVES),
    ("proposed again", _proposed_again, MOVES),
    ("proposed again, and that reported", lambda s: _proposed_again(
        s, report_it=True), MOVES),
    ("withdrawn in another role", lambda s: _move(
        s, "VERIFIED", "STALE", invalidated_by="a" * 64), MOVES),
    ("withdrawn for no reason", lambda s: _move(
        s, "VERIFIED", "STALE", "SYSTEM"), MOVES),
    ("withdrawn for a reason that nobody can look up", lambda s: _move(
        s, "VERIFIED", "STALE", "SYSTEM", invalidated_by="its run"), MOVES),
    ("verified again on the report it had", lambda s: _verified_again(
        s, s["record"]["evidence"]["verification_report"]), MOVES),
    ("another bundle brought at its pick-up", _set(
        _pick_up, evidence={"result_bundle": "0" * 64}), MOVES),
    ("a digest added at its pick-up", _set(
        _pick_up, evidence={"seen": "0" * 64}), MOVES),
    ("promoted under no policy", lambda s: _promoted(s, note="fine"), MOVES),
    ("promoted by its proposer", lambda s: _promoted(s, RESEARCHER), MOVES),
    ("promoted under a policy that nobody published", lambda s: _promoted(
        s, policy_id="another"), MOVES),
    ("promoted by a record of a policy that nobody published",
     _promoted_saying(policy_id="another"), MOVES),
    ("promoted by a record of no policy", _edits(
        _unbound,
        _set(lambda s: _events_of(s, "record.create")[0], policy_id=None),
        _promoted_saying(policy_id=None)), MOVES),
    ("promoted under a policy that had run out", _edits(
        lambda s: _policy(s)["payload"]["document"].update(not_after=1.0),
        _promoted), MOVES),
    ("promoted under a policy that another had published since", _edits(
        _published_by(REVIEWER), _promoted), MOVES),
    ("promoted under a policy of no version", _edits(
        lambda s: _policy(s)["payload"]["document"].update(version="1"),
        _promoted), MOVES),
    ("promoted under no admission policy", _promoted_saying(
        admission_policy=None),
     "decided under an admission policy this verifier reads"),
    ("promoted under the older admission policy", _promoted_saying(
        admission_policy="scientific_result.admission/1"),
     "decided under an admission policy this verifier reads"),
    # the question once and first, the hypothesis on no other (AUD-313)
    ("asked again", _asked_again, "registered, once, and before"),
    ("asked once it was answered", _asked_once_answered,
     "registered, once, and before"),
    ("asked in another's name", lambda s: _objective(s)["payload"][
        "objective"].update(owner=RESEARCHER),
     "registered, once, and before"),
    ("something else under the question's name", _named_too(
        "hypothesis", "slab-q"), "registered, once, and before"),
    ("something else under the hypothesis's name", _named_too(
        "observation", "h1"), "the hypothesis is in the history once"),
    ("something else under the observation's name", _named_too(
        "hypothesis", "obs-slab-q-2"),
     "rests on an observation of this result"),
    ("a hypothesis of a party it was not put to", _put_to("ai-colleague"),
     "by a party that the question was put to"),
    ("a question whose evidence ages", _fresh_for("slab-q"),
     "no rule is set for how long"),
    ("concluded before it was decided", _concluded_first,
     "once that was decided"),
    ("a hypothesis that rests on another", lambda s: _hypothesis(s)[
        "payload"]["hypothesis"].update(depends_on=["h0"]),
     "resting on no other"),
    ("a hypothesis recorded again", lambda s: _append(s, *(
        _hypothesis(s)[k] for k in ("action", "target", "actor",
                                    "payload"))),
     "the hypothesis is in the history once"),
    ("a hypothesis of another question", lambda s: _hypothesis(s)[
        "payload"]["hypothesis"].update(objective_id="another"),
     "the hypothesis is in the history once"),
    ("a hypothesis its proposer recorded", lambda s: _hypothesis(s).update(
        actor=RESEARCHER), "recorded by another than its proposer"),
    ("the question's conclusion withdrawn", _said_of("slab-q", "STALE"),
     "nothing is recorded of the question since"),
    ("verified before it was proposed", _verified_before_it_was_proposed,
     MOVES),
    ("proposed as verified", _set(lambda s: _events_of(
        s, "record.create")[0], state="VERIFIED"),
     "the result was proposed as the record"),
    ("reported as promoted", lambda s: s["record"]["authorization"].update(
        final_state="PROMOTED"), "the result still stands"),
    ("a result that rests on another", lambda s: _events_of(
        s, "record.create")[0]["payload"].update(depends_on=["r0"]),
     "and resting on no other"),
    # whose run it was, that it was one, and what it left (AUD-313)
    ("captured by its worker", _recorded_by(RUN, "task.evidence", RUNNER),
     NO_RUN),
    ("captured once it was done", _captured_once_done, NO_RUN),
    ("captured once it was completed", _captured_when_completed, NO_RUN),
    ("a run that failed", _set(lambda s: _of_task(s, RUN, "task.execution"),
                               outcome="FAILED"), NO_RUN),
    ("a run that exited with an error", _set(
        lambda s: _of_task(s, RUN, "task.execution"), exit_status=1),
     NO_RUN),
    ("a run that a signal ended", _set(
        lambda s: _of_task(s, RUN, "task.execution"), signal_number=9),
     NO_RUN),
    ("a run of another tool", _set(
        lambda s: _of_task(s, RUN, "task.execution"), tool_id=CHECK),
     NO_RUN),
    ("a run that says another result", _digested_to, NO_RUN),
    ("a run that wrote where it had not said", _set(
        lambda s: _of_task(s, RUN, "task.execution"),
        undeclared_writes=["notes.txt"]), NO_RUN),
    ("a run that left out what it had said", _set(
        lambda s: _of_task(s, RUN, "task.execution"),
        missing_outputs={"plot": "not there"}), NO_RUN),
    ("a run asked for another point", _asked_for(
        RUN, bundle={"model_id": "thermal.slab_1d", "model_version": "1",
                     "parameters": {}}), NO_RUN),
    ("a run asked to write elsewhere", _asked_for(
        RUN, paths={"bundle": "/elsewhere/result_bundle.json"}), NO_RUN),
    ("a check asked of another bundle", _asked_for(
        CHECK, bundle_sha256="0" * 64), NO_RUN),
    ("a check asked of a file the run did not write", _asked_for(
        CHECK, bundle_path="/elsewhere/result_bundle.json"), NO_RUN),
    ("a check asked for in another's name", _asked_for(
        CHECK, who="somebody-else"), NO_RUN),
    ("its run withdrawn under another name", _under_another_name(
        lambda s: _withdraw(s, RUN)), FILED),
    ("its verdict withdrawn under another name", _under_another_name(
        _said_of("h1", "STALE")), FILED),
    ("the result withdrawn under another name", _under_another_name(
        _withdrawn), "the result still stands"),
    ("completed on another result", _set(
        lambda s: _of_task(s, RUN, dst="COMPLETED"),
        result_digest="0" * 64), NO_RUN),
    ("a run recorded by another than began it", _edits(
        _recorded_by(RUN, "task.execution", CHECKER),
        lambda s: _work_on_the_result(s, CHECKER)), NO_RUN),
    ("completed by another than ran it", _edits(
        lambda s: _of_task(s, RUN, dst="COMPLETED").update(actor=CHECKER),
        lambda s: _work_on_the_result(s, CHECKER)), NO_RUN),
    ("a task its worker verified", _edits(
        lambda s: _of_task(s, RUN, dst="VERIFIED").update(actor=RUNNER),
        lambda s: _work_on_the_result(s, RUNNER)), NO_RUN),
    ("a run that was rejected", _set(
        lambda s: _of_task(s, RUN, dst="VERIFIED"), dst="REJECTED"), NO_RUN),
    ("a task moved past its lease", _set(
        lambda s: _of_task(s, RUN, dst="EXECUTING"), src="QUEUED"), NO_RUN),
    ("a task begun in another role", _set(
        lambda s: _of_task(s, RUN, dst="EXECUTING"), role="SCHEDULER"),
     NO_RUN),
    ("a run that left no field", _without_the_field, NO_RUN),
    ("a task moved in its submitter's name", _edits(
        lambda s: _of_task(s, RUN, dst="VALIDATED").update(actor=CHECKER),
        lambda s: _grant(s, CHECKER, "PROPOSER", "tool:*")), NO_RUN),
    ("a verification that names another as who ran it", _set(
        lambda s: _of_task(s, RUN, dst="VERIFIED"), executed_by="owner"),
     NO_RUN),
    ("a task submitted in another's name", _set(
        lambda s: _of_task(s, RUN, "task.create"), submitter="owner"),
     NO_RUN),
    ("a check that was rejected", _set(
        lambda s: _of_task(s, CHECK, dst="VERIFIED"), dst="REJECTED"),
     NO_RUN),
    ("a report that names another than ran it", lambda s: s["json"][
        "verification_report"].update(verifier_id=RUNNER),
     "the report names the party that ran the check"),
    ("checked by the party that ran it", _by(CHECK, RUNNER), APART),
    ("checked by its proposer", _by(CHECK, RESEARCHER), APART),
    ("checked by who verified it", _by(CHECK, REVIEWER), APART),
    ("run by who verified it", _by(RUN, REVIEWER), APART),
    # what the result rests on stands, then and now (AUD-330)
    ("its run withdrawn since", lambda s: _withdraw(s, RUN), APART),
    ("its check withdrawn since", lambda s: _withdraw(s, CHECK), APART),
    ("its check withdrawn, and made again by who ran the model",
     _once_more(CHECK, RUNNER), APART),
    ("checked by the party that ran it, and since by another", _edits(
        _by(CHECK, RUNNER),
        lambda s: _made_again(s, CHECK, "ai-colleague")), APART),
    ("a run whose first attempt had left the bundle", _made_again_with(
        *A_SECOND_ATTEMPT, _ran(**LEFT_ELSE)), APART),
    ("a run whose first attempt's bundle was swept again", _made_again_with(
        *A_SECOND_ATTEMPT, _swept, _ran(**LEFT_ELSE)), APART),
    ("a run recorded twice", _made_again_with(_ran()), APART),
    ("a bundle that another tool wrote", _by_another_tool(RUN), NO_RUN),
    ("a report that another tool wrote", _by_another_tool(CHECK), NO_RUN),
    ("a second attempt that recorded no run", _made_again_with(
        *A_SECOND_ATTEMPT), APART),
    ("a task created again", lambda s: _append(s, *(_of_task(
        s, RUN, "task.create")[k] for k in ("action", "target", "actor",
                                            "payload"))), APART),
    ("its run withdrawn, and made again by who checked it",
     _once_more(RUN, CHECKER), APART),
    ("its run withdrawn, and made again by who verified the result",
     _once_more(RUN, REVIEWER), APART),
    ("promoted while no run of it stood",
     _once_more(RUN, "ai-colleague", first=(_promoted,)), APART),
    ("promoted by who checked it", lambda s: _promoted(s, CHECKER), APART),
    # an observation of a result that stood, and a verdict that follows
    ("observed for another question", lambda s: _events_of(
        s, "research.observation")[0]["payload"]["observation"].update(
            model_id="another"), "rests on an observation of this result"),
    ("observed again", lambda s: _append(s, *(_events_of(
        s, "research.observation")[0][k] for k in (
            "action", "target", "actor", "payload"))),
     "rests on an observation of this result"),
    ("observed late", _observed_late, "was made before it"),
    ("an observation of nothing", _observed(),
     "rests on an observation of this result"),
    ("an observation of what was not compared", lambda s: _observed(
        T_at_half=_events_of(s, "research.observation")[-1]["payload"][
            "observation"]["values"]["T_at_half"],
        energy_in={k: _first(_bundle(s)["outputs"], "energy_in")[
            "quantity"][k] for k in ("value", "unit", "resolution")})(s),
     "rests on an observation of this result"),
    ("an observation counted twice", lambda s: s["events"][_decision(
        s, "supported")["seq"]]["payload"].update(
            basis=["obs-slab-q-2", "obs-slab-q-2"]),
     "rests on an observation of this result"),
    ("observed before it stood", _observed_before_it_stood,
     "of a result that stood then"),
    ("its observation withdrawn", _said_of("obs-slab-q-2", "STALE"),
     "and was not withdrawn"),
    ("retracted, and given again", _retracted_and_given_again,
     "follows from what was said before"),
    ("given twice on one observation", _given_twice,
     "follows from what was said before"),
    ("closer than its observation can tell", _closer_than_it_can_tell,
     "what it cannot tell counted against it"),
    ("a threshold below what was observed", _threshold(300.0),
     "what it cannot tell counted against it"),
    ("a threshold at what was observed", _threshold(331.0184),
     "what it cannot tell counted against it"),
    # the producer's proofs, part by part (AUD-314)
    ("a proof of another's run", lambda s: s["json"][
        "decision_proof_verified"]["execution"].update(executor=CHECKER),
     "each part of the producer's proof of the verified decision"),
    ("a proof of a run under another's grant", lambda s: s["json"][
        "decision_proof_verified"]["execution"].update(
            capabilities=["cap-another"]),
     "proof of the verified decision is what the history says"),
    ("a proof of another verdict", lambda s: s["json"][
        "decision_proof_supported"]["decision"].update(outcome="REFUTED"),
     "each part of the producer's proof of the supported decision"),
    ("a proof with something more", lambda s: s["json"][
        "decision_proof_supported"].update(confirmed_by="a measurement"),
     "each part of the producer's proof of the supported decision"),
    ("the hypothesis in other words", lambda s: s["record"][
        "hypothesis"].update(statement="the slab never melts"),
     "all else the record says of the question"),
]


@pytest.mark.parametrize("name, edit, check", DECISION_CASES,
                         ids=[c[0] for c in DECISION_CASES])
def test_a_consistent_forgery_of_a_decision_is_refused(tmp_path, name, edit,
                                                       check):
    _assert_refused(V.verify(_forged(tmp_path, edit)), "DECISION", check)


def test_the_restated_lifecycles_are_the_producers():
    """The verifier is copied out alone and imports nothing of the
    producer's, so what it restates is held to the producer's here."""
    from agent_substrate import (
        authority, governed_model, governed_tasks, research, tasks)
    edges = authority.EDGES
    assert V._RECORD_MOVES == {
        (e.src.value, e.dst.value): (
            *(r.value for r in e.roles), not e.requires_distinct_actor,
            tuple(e.requires_evidence & (e.brings or e.requires_evidence)))
        for e in edges}
    assert [(e.dst.value, *e.requires_fresh) for e in edges
            if e.requires_fresh] == [("VERIFIED", "verification_report")]
    # a rejection may also bring the report of the check that failed; the
    # verifier refuses a rejected result, whatever its rejection brings
    assert [(e.dst.value, *(e.brings - e.requires_evidence)) for e in edges
            if e.brings and e.brings - e.requires_evidence] == [
                ("REJECTED", "verification_report")]
    assert V._TASK_MOVES == {
        (e.src.value, e.dst.value): tuple(sorted(r.value for r in e.roles))
        for e in tasks.EDGES}
    assert {e.dst.value for e in tasks.EDGES
            if e.requires_distinct_actor} == {"VERIFIED", "REJECTED"}
    assert V._VERDICT_MOVES == {
        was: tuple(sorted(may - {was}))
        for was, may in research.HYPOTHESIS_MOVES.items() if may}
    assert set(V.STANDING) == research.STANDING
    assert V._CAPTURER == governed_tasks.CAPTURER
    assert V._RUN_TOOL == governed_model.MODEL_TOOLS[
        "thermal.slab_transient"]
    assert {V._CHECK_TOOL} == governed_model.VERIFIER_TOOLS


def _as_admission_1(s):
    """The package as it was before AUD-025: no agreement, the verification
    decided under admission/1, the observation at the producer's
    resolution."""
    _agreement_stripped(s)
    _admitted_under("scientific_result.admission/1")(s)
    _as_precise_as_the_producer(s)


@pytest.mark.parametrize("action, key", [
    ("record.create", "record_id"), ("record.transition", "record_id"),
    ("research.objective", "objective_id"),
    ("research.hypothesis", "hypothesis_id"),
    ("research.observation", "observation_id"),
    ("research.status", "target_id"), ("task.create", "task_id"),
    ("task.transition", "task_id"), ("task.execution", "task_id"),
    ("task.evidence", "task_id")])
def test_a_record_filed_under_another_name_is_refused(tmp_path, action, key):
    """A reader goes by the name that a record is filed under, or by the one
    it speaks of, and misses what it says of the other: here a record of
    what the package cites, filed elsewhere, and a record of something else
    filed under the result's name."""
    def edit(s):
        e = _events_of(s, action)[0]
        payload, name = json.loads(json.dumps(e["payload"])), "another"
        if action.startswith("record."):
            payload[key], name = name, e["target"]
        for role in ("PROPOSER", "EXECUTOR", "VERIFIER"):
            _grant(s, e["actor"], role, "*")
        _append(s, action, name, e["actor"], payload)
    _assert_refused(V.verify(_forged(tmp_path, edit)), "DECISION", FILED)


def test_a_package_decided_under_admission_1_still_verifies(tmp_path):
    """Migration, not reinterpretation: a package whose result was admitted
    before the agreement -- every statement as admission/1 made it -- still
    verifies at every level; only a digest obtained independently tells it
    from the committed one."""
    report = V.verify(_forged(tmp_path, _as_admission_1))
    assert report["verdict"] == "VERIFIED", report["levels"]


@pytest.mark.parametrize("edit", [
    _once_more(RUN, "ai-colleague"), _once_more(CHECK, "ai-colleague"),
    _made_again_with(*A_SECOND_ATTEMPT, _ran(), _swept),
    lambda s: _promoted(s, policy_id="stage10.governed", verification_report=s[
        "record"]["evidence"]["verification_report"]),
    _promoted, _edits(lambda s: _made_again(s, RUN, "ai-colleague"),
                      lambda s: _withdraw(s, RUN), _promoted),
    _edits(_published_by("owner"), _promoted),
    _edits(lambda s: _policy(s)["payload"]["document"].update(
        not_after=1e12), _promoted),
    _promoted_saying(policy_id=None),
    _edits(_unbound, _promoted_saying(policy_id="another")),
    lambda s: _verified_again(s, "1" * 64),
    lambda s: _verified_again(s, "1" * 64, "2" * 64, stale=(
        {"invalidated_by": "a" * 64}, {})),
    _put_to("ai-colleague", RESEARCHER), _fresh_for("another"),
], ids=["its run", "its check", "a run at its second attempt",
        "promoted, its report named again", "promoted",
        "promoted on the other run", "promoted under a second version",
        "promoted under a policy that will run out",
        "promoted under the policy it was proposed under",
        "promoted where nobody is said to publish policies",
        "verified again on another report",
        "withdrawn twice for one reason", "put to its proposer",
        "a rule for another question's evidence"])
def test_a_history_that_the_producer_takes_is_taken(tmp_path, edit):
    """The rules above refuse nothing that the producer's own store and
    ledgers take: a run or a check withdrawn and made again, by a party that
    did neither of the others' work, that gives the same bytes (AUD-330), a
    promotion under a policy in force, a verification made anew."""
    report = V.verify(_forged(tmp_path, edit))
    assert report["verdict"] == "VERIFIED", _refused_at(report)
