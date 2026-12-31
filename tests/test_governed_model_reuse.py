"""A verified scientific result is reused by its evidence, never by its name.

A proposal first obtains, from a governed tool, the run identity it would
have here. A prior result with that identity is reused only if the authority
layer VERIFIED or PROMOTED it AND its evidence re-derives now: the bundle and
its artefacts resolve, the bundle's own provenance carries the identity, and
the cited report still supports the bundle. Each exclusion is exercised with
a record that passes every other condition, against a control that the
genuine record is reusable.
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
from agent_substrate.canonical import digest  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.governed_model import (  # noqa: E402
    REVIEWER_ID, TOOL_RUN_SLAB, GovernedModelRuns, ModelRunRefused,
)
from agent_substrate.governed_tasks import POLICY_ID, SUBMITTER_ID  # noqa: E402
from agent_substrate.tasks import TaskState  # noqa: E402

WS = "verification/stage10/_pytest_models_reuse"
from governed_case import CHECK, MODEL, OTHER, PARAMS  # noqa: E402


def _model_runs(log) -> int:
    report, events = log.read_verified()
    assert report.ok
    return sum(1 for e in events if e.action == "task.create"
               and e.payload.get("tool_id") == TOOL_RUN_SLAB)


@pytest.fixture(scope="module")
def world():
    base = ROOT / WS
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True)
    log = EventLog(base / "log.jsonl")
    ev = EvidenceStore(base / "evidence")
    g = GovernedModelRuns(root=ROOT, log=log, evidence=ev)
    first = g.propose(**MODEL, parameters=PARAMS, out_dir=f"{WS}/first")
    chk = g.check(first, check_id=CHECK, out_dir=f"{WS}/check")
    assert g.decide(first, chk).state is State.VERIFIED
    yield g, first, chk, log, ev
    if base.exists():
        shutil.rmtree(base)


def test_the_first_proposal_had_nothing_to_reuse(world):
    _, first, _, _, _ = world
    assert first.reused_from == ""
    assert first.governed.state is TaskState.VERIFIED


def test_an_identical_proposal_reuses_the_verified_result(world):
    g, first, _, log, _ = world
    runs = _model_runs(log)
    again = g.propose(**MODEL, parameters=PARAMS, out_dir=f"{WS}/again")
    assert again.reused_from == first.record_id
    assert again.governed is None
    assert again.bundle_sha256 == first.bundle_sha256
    assert again.bundle_digest == first.bundle_digest
    assert _model_runs(log) == runs, "reuse ran the model anyway"


def test_the_identity_task_agrees_with_the_bundle(world):
    """The identity a proposal computes before running is the identity the
    run records in its own bundle: one definition, two call sites."""
    g, first, _, _, _ = world
    ident = g.identity(**MODEL, parameters=PARAMS, out_dir=f"{WS}/ident")
    assert ident == g.authority.get(first.record_id).evidence["run_identity"]


def test_other_parameters_are_recomputed(world):
    g, first, _, log, _ = world
    runs = _model_runs(log)
    other = g.propose(**MODEL, parameters=OTHER,
                      out_dir=f"{WS}/other")
    assert other.reused_from == ""
    assert other.governed.state is TaskState.VERIFIED
    assert other.bundle_digest != first.bundle_digest
    assert _model_runs(log) == runs + 1


def test_reuse_can_be_declined_and_an_identical_rerun_is_a_new_claim(world):
    g, first, _, log, _ = world
    runs = _model_runs(log)
    fresh = g.propose(**MODEL, parameters=PARAMS, out_dir=f"{WS}/fresh",
                      reuse=False)
    assert fresh.reused_from == "" and fresh.governed is not None
    assert _model_runs(log) == runs + 1
    # Same bytes (the run is byte-identical), a separate record: one record
    # per governed task, so the rerun cannot collide with the first by content.
    assert fresh.bundle_digest == first.bundle_digest
    assert fresh.record_id != first.record_id
    assert g.authority.get(fresh.record_id).state is State.PROPOSED


def test_a_reused_run_is_not_checked_or_decided_again(world):
    g, _, chk, _, _ = world
    again = g.propose(**MODEL, parameters=PARAMS, out_dir=f"{WS}/again2")
    assert again.reused_from
    with pytest.raises(ModelRunRefused, match="already decided"):
        g.check(again, check_id=CHECK, out_dir=f"{WS}/recheck")
    with pytest.raises(ModelRunRefused, match="already decided"):
        g.decide(again, chk)


# ---- what is NOT reusable ---------------------------------------------------

def _doc(ev, sha) -> dict:
    return json.loads(ev.get(sha))


def _put(ev, doc) -> str:
    return ev.put(json.dumps(doc, sort_keys=True).encode())


def _record(world, name, *, state=State.VERIFIED, identity=None,
            bundle_sha=None, report_sha=None):
    """A scientific_result record taken to ``state`` through the store,
    citing ``identity`` as its run identity. It cites the genuine first
    result's bundle and report -- the artefacts the governed run and the
    governed check captured -- unless told which others to cite. Documents
    re-serialized here would be other bytes, which no governed task
    produced, and the store would refuse them (as
    :func:`test_a_forged_bundle_is_refused_by_the_store` shows)."""
    g, first, chk, _, ev = world
    rec0 = g.authority.get(first.record_id)
    rid = f"{first.record_id}-{name}"
    g.authority.create(record_id=rid, kind="scientific_result",
                       proposer=SUBMITTER_ID,
                       evidence={"result_bundle":
                                     bundle_sha or first.bundle_sha256,
                                 "run_identity":
                                     identity or rec0.evidence["run_identity"]})
    if state is State.PROPOSED:
        return rid
    g.authority.transition(record_id=rid, dst=State.UNDER_REVIEW,
                           actor=REVIEWER_ID, role=Role.VERIFIER)
    if state is State.UNDER_REVIEW:
        return rid
    if state is State.VERIFIED:
        evidence = {"verification_report": report_sha or chk.report_sha256}
    else:
        evidence = {"rejection_reason": _put(ev, {"why": "test"})}
    g.authority.transition(record_id=rid,
                           dst=(State.VERIFIED if state is State.VERIFIED
                                else State.REJECTED),
                           actor=REVIEWER_ID, role=Role.VERIFIER,
                           evidence=evidence)
    return rid


def _ident(world) -> str:
    g, first, _, _, _ = world
    return g.authority.get(first.record_id).evidence["run_identity"]


def test_control_the_genuine_record_is_reusable(world):
    g, first, _, _, _ = world
    assert g.authority.get(first.record_id).admission == "ADMITTED"
    assert first.record_id in g.reusable(_ident(world))


@pytest.mark.parametrize("state", [State.PROPOSED, State.UNDER_REVIEW,
                                   State.REJECTED])
def test_an_undecided_or_rejected_result_is_not_reused(world, state):
    g = world[0]
    rid = _record(world, f"state-{state.value.lower()}", state=state)
    assert g.authority.get(rid).state is state
    assert rid not in g.reusable(_ident(world))


def test_a_forged_bundle_is_refused_by_the_store(world):
    """What the identity check used to be the only defence against: a bundle
    written by hand, carrying another identity, with a matching report. The
    report says PASS about it; neither was produced by governed execution,
    and the store refuses the edge before reuse is ever asked."""
    g, first, chk, _, ev = world
    lie = json.loads(json.dumps(_doc(ev, first.bundle_sha256)))
    lie["provenance"]["run_identity"]["parameter_digest"] = "a" * 64
    report = {**_doc(ev, chk.report_sha256), "subject_digest": digest(lie)}
    rid = f"{first.record_id}-forged-bundle"
    g.authority.create(record_id=rid, kind="scientific_result",
                       proposer=SUBMITTER_ID,
                       evidence={"result_bundle": _put(ev, lie),
                                 "run_identity": _ident(world)})
    g.authority.transition(record_id=rid, dst=State.UNDER_REVIEW,
                           actor=REVIEWER_ID, role=Role.VERIFIER)
    with pytest.raises(TransitionError, match="not an artefact of any"):
        g.authority.transition(
            record_id=rid, dst=State.VERIFIED, actor=REVIEWER_ID,
            role=Role.VERIFIER,
            evidence={"verification_report": _put(ev, report)})
    assert g.authority.get(rid).state is State.UNDER_REVIEW
    assert rid not in g.reusable(_ident(world))


def test_a_record_citing_an_identity_its_bundle_does_not_carry(world):
    """The record cites the identity being asked for; its bundle -- a genuine
    governed run's, with the genuine check of it, so the store ADMITS it --
    carries another. The bundle is believed, not the citation, and only this
    check excludes it."""
    g, first, _, _, _ = world
    other = g.propose(**MODEL, parameters=OTHER,
                      out_dir=f"{WS}/carried", reuse=False)
    ochk = g.check(other, check_id=CHECK, out_dir=f"{WS}/carried-check")
    rid = _record(world, "carries-another", bundle_sha=other.bundle_sha256,
                  report_sha=ochk.report_sha256)
    rec = g.authority.get(rid)
    assert rec.state is State.VERIFIED and rec.admission == "ADMITTED"
    assert rec.evidence["run_identity"] == _ident(world)
    assert rid not in g.reusable(_ident(world))


def _move(g, rid, dst, actor, role, key, **kw):
    ev = {key: g.evidence.put(json.dumps({"why": dst.value}).encode())}
    if dst is State.PROMOTED:
        ev = {"verification_report":
              g.authority.get(rid).evidence["verification_report"],
              "policy_id": POLICY_ID}
    g.authority.transition(record_id=rid, dst=dst, actor=actor, role=role,
                           evidence=ev, **kw)


@pytest.mark.parametrize("steps", [
    [(State.REVOKED, "result-promoter", Role.PROMOTER, "revocation_reason")],
    [(State.STALE, "system", Role.SYSTEM, "invalidated_by")],
    [(State.PROMOTED, "result-promoter", Role.PROMOTER, ""),
     (State.SUPERSEDED, "result-promoter", Role.PROMOTER, "superseded_by")],
    [(State.PROMOTED, "result-promoter", Role.PROMOTER, ""),
     (State.REVOKED, "result-promoter", Role.PROMOTER, "revocation_reason")],
], ids=["revoked", "stale", "superseded", "promoted-then-revoked"])
def test_a_result_withdrawn_after_verification_is_not_reused(world, steps):
    """The case only the state filter catches: the record WAS verified, so
    it still cites a report that supports its bundle, and its evidence is
    intact -- but authority has since been withdrawn from it."""
    g = world[0]
    rid = _record(world, "withdrawn-" + "-".join(s[0].value for s in steps))
    for dst, actor, role, key in steps:
        _move(g, rid, dst, actor, role, key,
              **({"policy_id": POLICY_ID} if dst is State.PROMOTED else {}))
    rec = g.authority.get(rid)
    assert rec.state is steps[-1][0]
    # The store clears the admission when authority is withdrawn.
    assert rec.admission is None
    from agent_substrate.result_rules import record_problems
    assert record_problems(rec.evidence, g.evidence.get) == [], (
        "the report no longer supports the bundle: the test would not "
        "isolate the state filter")
    assert rid not in g.reusable(_ident(world))


@pytest.mark.parametrize("state", [State.PROPOSED, State.UNDER_REVIEW,
                                   State.REJECTED, State.REVOKED,
                                   State.STALE, State.SUPERSEDED])
def test_reuse_does_not_lean_on_the_admission_for_the_state(world, state):
    """Through the store, ADMITTED implies VERIFIED or PROMOTED: the store
    clears the admission whenever a record leaves them, so every withdrawn
    result above is excluded by its admission before its state is asked.
    Reuse does not lean on that. The genuine result, forced behind the
    store's back into a state that carries no authority while still reading
    ADMITTED, is not reused."""
    g, first, _, _, _ = world
    g2 = _copy(f"forced-{state.value.lower()}")
    assert first.record_id in g2.reusable(_ident(world))        # control
    rec = g2.authority.get(first.record_id)
    g2.authority._records[first.record_id] = dataclasses.replace(
        rec, state=state)
    assert g2.authority.get(first.record_id).admission == "ADMITTED"
    assert first.record_id not in g2.reusable(_ident(world))


def test_reuse_does_not_lean_on_the_admission_for_the_kind(world):
    """The same for the kind: only a scientific_result is ever admitted, and
    reuse still asks. Forced to another kind while reading ADMITTED, the
    genuine result is not reused."""
    g, first, _, _, _ = world
    g2 = _copy("forced-kind")
    rec = g2.authority.get(first.record_id)
    g2.authority._records[first.record_id] = dataclasses.replace(
        rec, kind="stage10_artifact")
    assert g2.authority.get(first.record_id).admission == "ADMITTED"
    assert first.record_id not in g2.reusable(_ident(world))


def test_a_record_whose_citation_disagrees_with_its_bundle(world):
    """The other direction: the bundle carries the identity, the record
    cites another. Both must name it."""
    g = world[0]
    rid = _record(world, "other-citation", identity=g.evidence.put(b"{}"))
    assert g.authority.get(rid).state is State.VERIFIED
    assert rid not in g.reusable(_ident(world))


def test_a_promoted_result_is_reusable(world):
    g, _, chk, _, _ = world
    rid = _record(world, "promoted")
    rec = g.authority.transition(
        record_id=rid, dst=State.PROMOTED, actor="result-promoter",
        role=Role.PROMOTER, policy_id=POLICY_ID,
        evidence={"verification_report":
                  g.authority.get(rid).evidence["verification_report"],
                  "policy_id": POLICY_ID})
    assert rec.state is State.PROMOTED and rec.admission == "ADMITTED"
    assert rid in g.reusable(_ident(world))


@pytest.mark.parametrize("agent, takes", [
    ("another", True), ("the reviewer's", False)])
def test_a_promoted_result_is_asked_who_verified_it(world, agent, takes):
    """AUD-331. A promoted result stands on its verdict still: not on a run
    that another run of its verifier's agent has made. Reuse asks where the
    evidence comes from as of now, and asked it for the promoter alone, who
    has nothing to do with the run."""
    _, first, _, _, _ = world
    at = f"asked-of-{len(agent)}"
    g = _copy(at)
    ident = g.authority.get(first.record_id).evidence["run_identity"]
    cited = g.authority.get(first.record_id).evidence["verification_report"]
    g.authority.transition(
        record_id=first.record_id, dst=State.PROMOTED,
        actor="result-promoter", role=Role.PROMOTER, policy_id=POLICY_ID,
        evidence={"verification_report": cited, "policy_id": POLICY_ID})
    assert first.record_id in g.reusable(ident)
    g.gov.agents.register(identity(
        agent_id=agent if takes else g.gov.agents.get(REVIEWER_ID).agent_id,
        instance_id="runs-it-again", kind=PrincipalKind.AGENT,
        roles={AgentRole.EXECUTOR}), by=BOOTSTRAP)
    again = g.propose(**MODEL, parameters=PARAMS, reuse=False,
                      worker="runs-it-again", out_dir=f"{WS}/{at}/again")
    assert again.bundle_sha256 == first.bundle_sha256
    # the first run is withdrawn, and nobody has followed that to the result
    g.gov.log.append(actor="system", action="task.transition",
                     target=first.governed.task_id,
                     payload={"task_id": first.governed.task_id,
                              "src": "VERIFIED", "dst": "INVALIDATED",
                              "role": "SYSTEM", "note": "an input changed"})
    now = GovernedModelRuns(root=ROOT, log=EventLog(g.gov.log.path),
                            evidence=g.evidence)
    rec = now.authority.get(first.record_id)
    assert rec.state is State.PROMOTED and rec.admission == "ADMITTED"
    assert rec.admission_basis["verified_by"] == REVIEWER_ID
    assert (first.record_id in now.reusable(ident)) is takes


def test_a_bundle_that_is_not_a_bundle_is_skipped_not_fatal(world):
    """A record citing JSON that is not a bundle is excluded, and the search
    goes on to the genuine one rather than raising."""
    g, first, _, _, ev = world
    rec0 = g.authority.get(first.record_id)
    # Sorts before the genuine record, so the search meets it first.
    rid = "result-!notabundle"
    assert rid < first.record_id
    g.authority.create(record_id=rid, kind="scientific_result",
                       proposer=SUBMITTER_ID,
                       evidence={"result_bundle": _put(ev, ["not", "a"]),
                                 "run_identity": rec0.evidence["run_identity"]})
    # Forced to VERIFIED and ADMITTED behind the store's back, which neither
    # the store nor its replay would do: the only way to reach reuse's own
    # guard against an unreadable bundle is to place the record there.
    g.authority._records[rid] = dataclasses.replace(
        g.authority._records[rid], state=State.VERIFIED,
        admission="ADMITTED")
    found = g.reusable(_ident(world))
    assert rid not in found and first.record_id in found


def test_a_result_whose_artefact_no_longer_resolves(world):
    """Admission reads the bundle and the report; the field files the bundle
    names are reuse's own question. Removed from a copy, the record stays
    ADMITTED and only the artefact check excludes it."""
    g, first, _, _, _ = world
    g2 = _copy("copy-lost-artefact")
    bundle = _doc(g2.evidence, first.bundle_sha256)
    assert bundle["artifacts"], "no artefact: the test would be vacuous"
    g2.evidence._blob_path(bundle["artifacts"][0]["digest"]).unlink()
    assert g2.authority.get(first.record_id).admission == "ADMITTED"
    assert first.record_id not in g2.reusable(_ident(world))


@pytest.mark.parametrize("key", ["verification_report", "result_bundle"])
def test_a_result_whose_evidence_went_while_loaded_is_not_reused(world, key):
    """The decision is re-derived too. Admitted when this store loaded, the
    cited document is then removed: the record still reads ADMITTED here,
    and reuse's own re-read is what excludes it."""
    g, first, _, _, _ = world
    g2 = _copy(f"copy-went-{key}")
    rec = g2.authority.get(first.record_id)
    assert rec.admission == "ADMITTED"
    g2.evidence._blob_path(rec.evidence[key]).unlink()
    assert g2.authority.get(first.record_id).admission == "ADMITTED"
    assert first.record_id not in g2.reusable(_ident(world))


def test_a_result_this_reader_could_not_admit_is_not_reused(world):
    """UNVERIFIABLE is not reusable, even once the evidence is back.

    Loaded while the report was away, the record's admission is
    UNVERIFIABLE; the report is then restored, so every document resolves
    and supports the bundle -- only the admission filter excludes it. A
    fresh load, with the evidence present, admits it again (control)."""
    g, first, chk, _, _ = world
    base = ROOT / WS / "copy-unverifiable"
    g_prep = _copy("copy-unverifiable")
    blob = g_prep.evidence._blob_path(chk.report_sha256)
    kept = blob.read_bytes()
    blob.unlink()
    g2 = GovernedModelRuns(root=ROOT, log=EventLog(base / "log.jsonl"),
                           evidence=EvidenceStore(base / "evidence"))
    rec = g2.authority.get(first.record_id)
    assert rec.state is State.VERIFIED and rec.admission == "UNVERIFIABLE"
    assert "does not resolve" in rec.admission_basis["detail"]
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(kept)
    from agent_substrate.result_rules import record_problems
    assert record_problems(rec.evidence, g2.evidence.get) == []
    assert first.record_id not in g2.reusable(_ident(world))
    g3 = GovernedModelRuns(root=ROOT, log=EventLog(base / "log.jsonl"),
                           evidence=EvidenceStore(base / "evidence"))
    assert g3.authority.get(first.record_id).admission == "ADMITTED"
    assert first.record_id in g3.reusable(_ident(world))


def test_another_kind_is_never_reused(world):
    g, first, _, _, _ = world
    rec0 = g.authority.get(first.record_id)
    # Everything the result carries but its report, which the verifier
    # supplies: one a record is created with verifies nothing (AUD-004).
    g.authority.create(record_id="not-a-result", kind="stage10_artifact",
                       proposer=SUBMITTER_ID,
                       evidence={k: v for k, v in rec0.evidence.items()
                                 if k != "verification_report"})
    g.authority.transition(record_id="not-a-result", dst=State.UNDER_REVIEW,
                           actor=REVIEWER_ID, role=Role.VERIFIER)
    g.authority.transition(record_id="not-a-result", dst=State.VERIFIED,
                           actor=REVIEWER_ID, role=Role.VERIFIER,
                           evidence={"verification_report":
                                     rec0.evidence["verification_report"]})
    assert "not-a-result" not in g.reusable(_ident(world))


def _copy(name) -> GovernedModelRuns:
    """The shared history and evidence, copied, so a test can damage the
    evidence without damaging the world the others use."""
    base = ROOT / WS / name
    if base.exists():
        shutil.rmtree(base)
    shutil.copytree(ROOT / WS / "evidence", base / "evidence")
    shutil.copy(ROOT / WS / "log.jsonl", base / "log.jsonl")
    return GovernedModelRuns(root=ROOT, log=EventLog(base / "log.jsonl"),
                             evidence=EvidenceStore(base / "evidence"))


class _OriginTaken:
    """A view of governed execution under which every cited artefact came
    from separated governed tasks: origin satisfied by construction, so
    what is held is the content rule reuse re-derives. The governed path's
    origin rule is held in ``tests/test_scientific_authority_replay.py``."""

    def __init__(self, _gov):
        pass

    def problems(self, **_):
        return []

    def shared(self):
        import contextlib
        return contextlib.nullcontext()


def test_a_result_admitted_under_admission_1_is_reused_under_it(
        world, monkeypatch):
    """AUD-025's migration, at reuse. A record admitted under admission/1,
    citing a report written before the agreement, is judged again under
    admission/1 when reuse re-derives its decision: not refused for lacking
    what admission/2 asks. The same report decided under the current rule
    is not admissible (control: the rule reuse applies is the record's)."""
    from agent_substrate import governed_model as GM
    from agent_substrate import result_rules
    monkeypatch.setattr(GM, "GovernedOrigins", _OriginTaken)
    g, first, chk, _, _ = world
    base = ROOT / WS / "copy-admission-1"
    g2 = _copy("copy-admission-1")
    rid = f"{first.record_id}-admission-1"
    rec0 = g2.authority.get(first.record_id)
    g2.authority.create(record_id=rid, kind="scientific_result",
                        proposer=SUBMITTER_ID, evidence={
                            "result_bundle": first.bundle_sha256,
                            "run_identity": rec0.evidence["run_identity"]})
    g2.authority.transition(record_id=rid, dst=State.UNDER_REVIEW,
                            actor=REVIEWER_ID, role=Role.VERIFIER)
    report = _doc(g2.evidence, chk.report_sha256)
    old = _put(g2.evidence, {k: v for k, v in report.items()
                             if k != "agreement"})
    assert result_rules.record_problems(
        {"result_bundle": first.bundle_sha256, "verification_report": old},
        g2.evidence.get)                            # not admissible now
    _, events = g2.authority.log.read_verified()
    template = [e for e in events if e.action == "record.transition"
                and e.payload.get("dst") == "VERIFIED"][-1]
    EventLog(base / "log.jsonl").append(
        actor=REVIEWER_ID, action="record.transition", target=rid,
        payload={**template.payload, "record_id": rid,
                 "admission_policy": result_rules.POLICY_V1,
                 "evidence": {"verification_report": old}})
    g3 = GovernedModelRuns(root=ROOT, log=EventLog(base / "log.jsonl"),
                           evidence=EvidenceStore(base / "evidence"))
    rec = g3.authority.get(rid)
    assert rec.admission == "ADMITTED"
    assert rec.admission_basis["policy"] == result_rules.POLICY_V1
    assert rid in g3.reusable(_ident(world))


def test_a_result_whose_artefact_bytes_changed_is_not_reused(world):
    """Present is not intact: the artefact's file is still where it was,
    with other bytes in it. Every read re-hashes."""
    g, first, _, _, _ = world
    g2 = _copy("copy-corrupt")
    art = _doc(g2.evidence, first.bundle_sha256)["artifacts"][0]["digest"]
    path = g2.evidence._blob_path(art)
    path.unlink()
    path.write_bytes(b"not the temperature field")
    assert first.record_id not in g2.reusable(_ident(world))
    # control: the undamaged history still reuses it
    assert first.record_id in g.reusable(_ident(world))


def test_a_run_reused_after_its_evidence_went_is_recomputed(world):
    """End to end on a copy: remove the genuine result's artefact from the
    store and the same proposal runs the model again."""
    g, first, _, _, _ = world
    g2 = _copy("copy-lost")
    bundle = _doc(g2.evidence, first.bundle_sha256)
    for a in bundle["artifacts"]:
        g2.evidence._blob_path(a["digest"]).unlink()
    runs = _model_runs(g2.gov.log)
    out = g2.propose(**MODEL, parameters=PARAMS,
                     out_dir=f"{WS}/copy-lost/run")
    assert out.reused_from == ""
    assert _model_runs(g2.gov.log) == runs + 1
    # control: before the removal, this history would have reused it
    assert first.record_id in g.reusable(_ident(world))


def test_the_identity_is_this_model_these_parameters_this_environment(world):
    """What "the same run" means, pinned: the model and version, its
    implementation digest now, the VALIDATED parameters (defaults filled
    in), and the interpreter, the numeric libraries and the numeric backend
    -- of the environment the governed tool RAN in, whose thread counts are
    pinned, not of this test process's."""
    import subprocess
    from scientific.models.slab_transient import SlabTransientModel
    g, first, _, _, ev = world
    ident = _doc(ev, g.authority.get(first.record_id)
                 .evidence["run_identity"])
    model = SlabTransientModel()
    assert ident["model_id"] == MODEL["model_id"]
    assert ident["model_version"] == MODEL["model_version"]
    assert ident["implementation_digest"] == model.implementation_digest()
    assert ident["parameter_digest"] == digest(model.validate(PARAMS))
    assert ident["parameter_digest"] != digest(PARAMS)
    # The worker probed ITS runtime backend, so the expectation is computed
    # in a process with exactly the worker's environment -- not in this
    # one, which may run under a dispatch override (OPENBLAS_CORETYPE,
    # NPY_DISABLE_CPU_FEATURES: the dispatch-sensitivity job) that the
    # governed tool, by design, does not inherit.
    probe = ("from scientific.backend_probe import run_environment\n"
             "from scientific.run_identity import environment_digest\n"
             "print(environment_digest(run_environment()))")
    worker_like = subprocess.run(
        [sys.executable, "-c", probe], env=g.gov._tool_environment(),
        capture_output=True, text=True, check=True, timeout=120)
    assert ident["environment_digest"] == worker_like.stdout.strip()
    assert ident["backend_status"] == "RESOLVED"
