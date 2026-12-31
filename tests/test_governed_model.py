"""A scientific-model result, from proposal to authority, with no self-certification.

The whole target line, run for real on the transient slab:

    propose -> governed run (policy, capability, bounded subprocess,
    evidence, re-execution by a separate verifier) -> ResultBundle
    -> independent check as a separate governed task by a different
    executor -> VerificationResult as evidence -> authority decision by a
    reviewer who neither proposed nor executed anything.

Then every way that line could be short-circuited is tried: the executor
deciding, the proposer verifying, a report about another bundle, a FAIL, a
check that ran the producer's code, a check fed bytes other than the cited
ones. Each must end short of VERIFIED.
"""
from __future__ import annotations

import dataclasses
import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate.agents import (  # noqa: E402
    BOOTSTRAP, AgentRole, PrincipalKind, identity,
)
from agent_substrate.authority import Role, State, TransitionError  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.governed_model import (  # noqa: E402
    CHECK_WORKER_ID, REVIEWER_ID, TOOL_RUN_SLAB, TOOL_RUN_SURFACE,
    GovernedModelRuns, ModelRunRefused,
)
from agent_substrate.governed_tasks import (  # noqa: E402
    SUBMITTER_ID, WORKER_ID,
)
from agent_substrate.tasks import TaskState  # noqa: E402

WS = "verification/stage10/_pytest_models"
from governed_case import CHECK, INVALID, MODEL, PARAMS  # noqa: E402


@pytest.fixture(scope="module")
def world():
    base = ROOT / WS / "shared"
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True)
    log = EventLog(base / "log.jsonl")
    ev = EvidenceStore(base / "evidence")
    g = GovernedModelRuns(root=ROOT, log=log, evidence=ev)
    run = g.propose(**MODEL, parameters=PARAMS, out_dir=f"{WS}/shared/run")
    chk = g.check(run, check_id=CHECK, out_dir=f"{WS}/shared/check")
    yield g, run, chk, log, ev
    if base.exists():
        shutil.rmtree(base)


def test_the_governed_run_and_the_check_both_verified(world):
    g, run, chk, _, _ = world
    assert run.governed.state is TaskState.VERIFIED
    assert chk.governed.state is TaskState.VERIFIED
    assert g.authority.get(run.record_id).state is State.PROPOSED


def test_the_report_is_about_this_bundle_and_passes(world):
    g, run, chk, _, _ = world
    report = json.loads(g.evidence.get(chk.report_sha256))
    assert report["subject_digest"] == run.bundle_digest
    assert report["status"] == "PASS"
    assert report["independence"] == "DIFFERENT_DISCRETIZATION"
    assert report["verifier_id"] == CHECK_WORKER_ID


def test_the_executor_cannot_decide(world):
    g, run, chk, _, _ = world
    for actor in (WORKER_ID, CHECK_WORKER_ID, SUBMITTER_ID):
        with pytest.raises(ModelRunRefused, match="cannot decide"):
            g.decide(run, chk, reviewer=actor)


def test_the_proposer_cannot_verify_through_the_store(world):
    """EB6 (AUD-191). The proposer, in the verifier's role, may neither take
    its own result into review nor verify it once a reviewer has: the store
    refuses each under I4, and the record stays where it was. The test asked
    for PROPOSED -> VERIFIED, an edge the table does not have, so the table
    refused it before I4 was asked and the test passed with I4 deleted."""
    g, run, chk, _, _ = world
    with pytest.raises(TransitionError, match="I4"):
        g.authority.transition(record_id=run.record_id,
                               dst=State.UNDER_REVIEW, actor=SUBMITTER_ID,
                               role=Role.VERIFIER)
    assert g.authority.get(run.record_id).state is State.PROPOSED
    g.authority.transition(record_id=run.record_id, dst=State.UNDER_REVIEW,
                           actor=REVIEWER_ID, role=Role.VERIFIER)  # control
    with pytest.raises(TransitionError, match="I4"):
        g.authority.transition(
            record_id=run.record_id, dst=State.VERIFIED, actor=SUBMITTER_ID,
            role=Role.VERIFIER,
            evidence={"verification_report": chk.report_sha256})
    assert g.authority.get(run.record_id).state is State.UNDER_REVIEW


def test_who_ran_the_model_gives_no_verdict_through_the_store(world):
    """AUD-331, asked of the store and not of decide(), which asks first: the
    run's own worker, and another run of its agent that may verify."""
    g, _, chk, _, _ = world
    rid, twin = _fork(world, "by-its-runner").record_id, "ran-it-and-judges"
    agents = g.gov.agents
    agents.register(identity(
        agent_id=agents.get(WORKER_ID).agent_id, instance_id=twin,
        kind=PrincipalKind.AGENT, roles={AgentRole.VERIFIER}), by=BOOTSTRAP)
    g.authority.transition(record_id=rid, dst=State.UNDER_REVIEW,
                           actor=REVIEWER_ID, role=Role.VERIFIER)

    def verify(actor):
        g.authority.transition(
            record_id=rid, dst=State.VERIFIED, actor=actor,
            role=Role.VERIFIER,
            evidence={"verification_report": chk.report_sha256})

    for who, why in ((WORKER_ID, "whose own work it is"),
                     (twin, "another run of agent")):
        with pytest.raises(TransitionError, match=why):
            verify(who)
        assert g.authority.get(rid).state is State.UNDER_REVIEW
    verify(REVIEWER_ID)                                         # control
    assert g.authority.get(rid).state is State.VERIFIED


def test_the_check_is_not_run_by_the_producer(world):
    g, run, _, _, _ = world
    with pytest.raises(ModelRunRefused, match="proposed or ran"):
        g.check(run, check_id=CHECK, out_dir=f"{WS}/shared/x",
                worker=WORKER_ID)


@pytest.mark.parametrize("of", [SUBMITTER_ID, WORKER_ID, CHECK_WORKER_ID])
def test_another_run_of_a_partys_agent_takes_no_other_part(world, of):
    """AUD-277, AUD-331. Each was refused under its own name, and let in
    under another that the directory has for a run of the same agent. It is
    refused before anything is written: refused by the admission alone, it
    would be the result that is rejected and not the party."""
    g, run, chk, log, _ = world
    agents = g.gov.agents
    for name, role in ((f"{of}-judges", AgentRole.VERIFIER),
                       (f"{of}-checks", AgentRole.EXECUTOR)):
        agents.register(identity(
            agent_id=agents.get(of).agent_id, instance_id=name,
            kind=PrincipalKind.AGENT, roles={role}), by=BOOTSTRAP)
    before, state = log.verify().head_seq, g.authority.get(run.record_id).state
    with pytest.raises(ModelRunRefused, match=f"another run of '{of}''s "
                                              "agent, and cannot decide on"):
        g.decide(run, chk, reviewer=f"{of}-judges")
    if of != CHECK_WORKER_ID:
        with pytest.raises(ModelRunRefused, match=f"another run of '{of}''s "
                                                  "agent, and cannot check"):
            g.check(run, check_id=CHECK, out_dir=f"{WS}/shared/twin",
                    worker=f"{of}-checks")
    assert log.verify().head_seq == before
    assert g.authority.get(run.record_id).state is state


def _fork(world, name):
    """A fresh record for the same bundle, so a decision on it does not
    consume the shared one."""
    g, run, chk, _, _ = world
    rid = f"{run.record_id}-{name}"
    g.authority.create(record_id=rid, kind="scientific_result",
                       proposer=SUBMITTER_ID,
                       evidence={"result_bundle": run.bundle_sha256})
    return dataclasses.replace(run, record_id=rid)


def _tampered(world, **changes):
    g, _, chk, _, _ = world
    rep = {**json.loads(g.evidence.get(chk.report_sha256)), **changes}
    sha = g.evidence.put(json.dumps(rep, sort_keys=True).encode())
    return dataclasses.replace(chk, report_sha256=sha)


@pytest.mark.parametrize("changes,why", [
    ({"status": "FAIL"}, "reported FAIL"),
    ({"status": "NOT_RUN"}, "reported NOT_RUN"),
    ({"subject_digest": "c" * 64}, "different bundle"),
    ({"verifier_implementation_digest": None}, "producer's own code"),
    ({"check_type": "INVARIANT"}, "not an independent check"),
    ({"producer_implementation_digest": "d" * 64}, "another producer"),
])
def test_a_report_that_does_not_support_the_result_rejects_it(
        world, changes, why):
    g, run, _, _, _ = world
    forked = _fork(world, why.split()[-1].replace("'", ""))
    if changes.get("verifier_implementation_digest", 1) is None:
        bundle = json.loads(g.evidence.get(run.bundle_sha256))
        changes = {"verifier_implementation_digest":
                   bundle["implementation_digest"]}
    rec = g.decide(forked, _tampered(world, **changes))
    assert rec.state is State.REJECTED
    reason = json.loads(g.evidence.get(rec.evidence["rejection_reason"]))
    assert any(why in p for p in reason["problems"]), reason


def test_the_real_report_verifies_the_result(world):
    """This consumes the shared record; every test after it works on a
    fork."""
    g, run, chk, log, _ = world
    rec = g.decide(run, chk)
    assert rec.state is State.VERIFIED
    assert rec.evidence["verification_report"] == chk.report_sha256
    assert rec.evidence["result_bundle"] == run.bundle_sha256
    # VERIFIED is not canonical; nothing on this path promotes.
    assert run.record_id not in g.authority.canonical()


def test_no_executor_wrote_an_authority_event(world):
    """The model's run and the check's run never touched authority: every
    record event in the log is the proposer's create or a reviewer's
    transition."""
    _, _, _, log, _ = world
    report, events = log.read_verified()
    assert report.ok
    actors = {(e.action, e.actor) for e in events
              if e.action.startswith("record.")}
    assert actors, "no authority event at all: the test would be vacuous"
    assert {a for _, a in actors} <= {SUBMITTER_ID, REVIEWER_ID}
    assert not {a for _, a in actors} & {WORKER_ID, CHECK_WORKER_ID}


def test_a_check_fed_other_bytes_refuses(world, tmp_path):
    g, run, _, _, _ = world
    wrong = dataclasses.replace(run, bundle_sha256="e" * 64)
    with pytest.raises(ModelRunRefused, match="check task was"):
        g.check(wrong, check_id=CHECK, out_dir=f"{WS}/shared/wrong")


def test_an_unadmitted_check_is_refused(world):
    g, run, _, _, _ = world
    with pytest.raises(ModelRunRefused, match="no independent check "
                       "'no.such.check' is admitted"):
        g.check(run, check_id="no.such.check", out_dir=f"{WS}/shared/none")


def test_the_bundle_evidence_is_a_simulation_result_with_no_verdict(world):
    g, run, _, _, _ = world
    bundle = json.loads(g.evidence.get(run.bundle_sha256))
    assert bundle["observation_kind"] == "SIMULATION_RESULT"
    assert not {"verified", "status", "accepted"} & set(bundle)


def test_a_bundle_whose_invariant_failed_is_rejected(world):
    """A PASS report about a bundle that does not hold its own invariants is
    not enough: the reviewer reads the bundle too."""
    g, run, chk, _, _ = world
    from agent_substrate.canonical import digest
    bundle = json.loads(g.evidence.get(run.bundle_sha256))
    bundle["invariants"][0]["holds"] = False
    sha = g.evidence.put(json.dumps(bundle, sort_keys=True).encode())
    forked = dataclasses.replace(_fork(world, "invariant"),
                                 bundle_sha256=sha,
                                 bundle_digest=digest(bundle))
    report = _tampered(world, subject_digest=digest(bundle))
    rec = g.decide(forked, report)
    assert rec.state is State.REJECTED
    reason = json.loads(g.evidence.get(rec.evidence["rejection_reason"]))
    assert any("invariants not holding" in p for p in reason["problems"])


def test_a_bundle_that_is_not_the_one_proposed_is_rejected(world):
    """The report is of the bundle held, and the proposal named another."""
    g, _, chk, _, _ = world
    rec = g.decide(dataclasses.replace(_fork(world, "another"),
                                       bundle_digest="0" * 64), chk)
    assert rec.state is State.REJECTED
    reason = json.loads(g.evidence.get(rec.evidence["rejection_reason"]))
    assert "the bundle in evidence is not the one proposed" in \
        reason["problems"]


def test_a_direct_store_transition_cannot_bypass_the_content_rule(world):
    """The residual the last tranche recorded: a reviewer writing VERIFIED
    to the store directly, citing a report that exists and says FAIL. The
    store now reads the report itself."""
    g, run, _, _, _ = world
    forked = _fork(world, "direct")
    g.authority.transition(record_id=forked.record_id, dst=State.UNDER_REVIEW,
                           actor=REVIEWER_ID, role=Role.VERIFIER)
    fail = _tampered(world, status="FAIL")
    with pytest.raises(TransitionError, match="does not support"):
        g.authority.transition(record_id=forked.record_id,
                               dst=State.VERIFIED, actor=REVIEWER_ID,
                               role=Role.VERIFIER,
                               evidence={"verification_report":
                                         fail.report_sha256})


def test_a_failed_run_is_never_proposed(world, monkeypatch):
    """With reuse on, invalid parameters stop at the identity task; with it
    off, at the model run. Either way nothing is proposed. And an identity
    task that failed after its output was captured, as one whose captured
    bytes are not the ones it declared does, is a failed one too: its
    artifact is there to be read, and only its state says not to."""
    g, _, _, _, _ = world
    before = set(g.authority.all_records())
    ran = g.gov.run

    def drifted(**kw):
        return dataclasses.replace(ran(**kw), state=TaskState.FAILED,
                                   reason="the captured bytes differ")

    with monkeypatch.context() as m:
        m.setattr(g.gov, "run", drifted)
        with pytest.raises(ModelRunRefused, match="identity task was FAILED: "
                                                  "the captured bytes"):
            g.identity(**MODEL, parameters=PARAMS,
                       out_dir=f"{WS}/shared/drifted")
    with pytest.raises(ModelRunRefused, match="identity task was"):
        g.propose(**MODEL, parameters=INVALID,
                  out_dir=f"{WS}/shared/badrun-reuse")
    with pytest.raises(ModelRunRefused, match="governed run was"):
        g.propose(**MODEL, parameters=INVALID, reuse=False,
                  out_dir=f"{WS}/shared/badrun-noreuse")
    assert set(g.authority.all_records()) == before


def test_a_run_that_left_something_else_is_never_proposed(world, monkeypatch):
    """The run is VERIFIED, and what it left is nothing, or says not which
    run it was, or is not what the record of its task stands on."""
    g, run, _, _, _ = world
    before = set(g.authority.all_records())
    bundle = json.loads(g.evidence.get(run.bundle_sha256))
    out = f"{WS}/shared/left"

    def leaving(doc=None, **kw):
        left = {} if doc is None else {f"{out}/bundle.json": g.evidence.put(
            json.dumps(doc, sort_keys=True).encode())}
        monkeypatch.setattr(g.gov, "run", lambda **_: dataclasses.replace(
            run.governed, artifacts=left, **kw))

    def propose():
        return g.propose(**MODEL, parameters=PARAMS, out_dir=out, reuse=False)

    leaving()
    with pytest.raises(ModelRunRefused, match="no captured bundle at"):
        propose()
    with pytest.raises(ModelRunRefused, match="no captured identity"):
        g.identity(**MODEL, parameters=PARAMS, out_dir=out)
    with pytest.raises(ModelRunRefused, match="no captured verification at"):
        g.check(run, check_id=CHECK, out_dir=out)
    leaving({**bundle, "provenance": {}}, task_id="task-with-no-record")
    with pytest.raises(ModelRunRefused, match="records no run identity"):
        propose()
    leaving({**bundle, "seed": 7})
    with pytest.raises(ModelRunRefused, match="exists for another bundle"):
        propose()
    assert set(g.authority.all_records()) == before
    monkeypatch.setattr(g.gov, "run", lambda **_: dataclasses.replace(
        run.governed, artifacts={f"{out}/bundle.json": run.bundle_sha256}))
    assert propose().record_id == run.record_id     # control: the same again
    assert set(g.authority.all_records()) == before


def test_the_record_cites_the_identity_its_bundle_carries(world):
    from agent_substrate.canonical import digest
    g, run, _, _, _ = world
    rec = g.authority.get(run.record_id)
    bundle = json.loads(g.evidence.get(run.bundle_sha256))
    identity = bundle["provenance"]["run_identity"]
    assert rec.evidence["run_identity"] == digest(identity)
    assert json.loads(g.evidence.get(rec.evidence["run_identity"])) == \
        identity
    assert identity["parameter_digest"] and identity["implementation_digest"]


# ---- a second model, and a check the admission policy does not name -------

SURFACE = {"model_id": "surface.langmuir_capture", "model_version": "1.0.0"}
SURFACE_PARAMS = {"pressure_Pa": 1e-4, "T_gas_K": 300.0, "mass_amu": 17.035,
                  "sticking": 0.55, "capacity_per_m2": 1e19,
                  "window_s": 1.0, "n_windows": 3}


@pytest.fixture(scope="module")
def world2():
    base = ROOT / WS / "second"
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True)
    log = EventLog(base / "log.jsonl")
    g = GovernedModelRuns(root=ROOT, log=log,
                          evidence=EvidenceStore(base / "evidence"))
    yield g, log
    if base.exists():
        shutil.rmtree(base)


def test_a_second_model_through_the_governed_path_is_verified(world2):
    """A different model, a different check (RK4 on the pressure form), the
    same line -- and the history names the tool that ran IT."""
    g, log = world2
    run = g.propose(**SURFACE, parameters=SURFACE_PARAMS,
                    out_dir=f"{WS}/second/surface")
    chk = g.check(run, check_id="surface_adsorption.rk4_pressure_form",
                  out_dir=f"{WS}/second/surface-check")
    report = json.loads(g.evidence.get(chk.report_sha256))
    assert report["status"] == "PASS", report
    assert g.decide(run, chk).state is State.VERIFIED
    _, events = log.read_verified()
    tools = {e.payload["tool_id"] for e in events
             if e.action == "task.create"}
    assert TOOL_RUN_SURFACE in tools and TOOL_RUN_SLAB not in tools


def test_a_passing_analytic_reference_is_not_admission(world2):
    """Admission policy scientific_result.admission/2, as /1 before it,
    admits an INDEPENDENT_IMPLEMENTATION check. The slab's exact-series check is an
    ANALYTIC_REFERENCE: it passes, and the result is still REJECTED -- a
    PASS of a kind the policy does not name is not support, and nothing
    here widens the policy to make a test pass."""
    g, _ = world2
    run = g.propose(**MODEL, parameters=PARAMS, out_dir=f"{WS}/second/slab")
    chk = g.check(run, check_id="thermal.slab_series",
                  out_dir=f"{WS}/second/slab-series")
    assert json.loads(g.evidence.get(chk.report_sha256))["status"] == "PASS"
    rec = g.decide(run, chk)
    assert rec.state is State.REJECTED
    reason = json.loads(g.evidence.get(rec.evidence["rejection_reason"]))
    assert reason["problems"] == ["the report is not an independent check"]


def test_a_check_admitted_for_another_model_is_refused(world2):
    """The surface model's RK4 check run on a slab bundle refuses to compare
    unlike problems: the check task fails, and nothing reaches the
    reviewer."""
    g, _ = world2
    run = g.propose(**MODEL, parameters={**PARAMS, "n_cells": 48},
                    out_dir=f"{WS}/second/slab2")
    with pytest.raises(ModelRunRefused, match="check task was"):
        g.check(run, check_id="surface_adsorption.rk4_pressure_form",
                out_dir=f"{WS}/second/wrongcheck")
    assert g.authority.get(run.record_id).state is State.PROPOSED


def test_a_model_with_no_governed_tool_is_refused(world):
    g, _, _, log, _ = world
    head = log.verify().head_seq
    with pytest.raises(ModelRunRefused, match="no governed tool"):
        g.propose(model_id="no.such.model", model_version="1.0.0",
                  parameters={}, out_dir=f"{WS}/shared/nosuch")
    assert log.verify().head_seq == head, "a refused model left history"

