"""Replay re-admits scientific authority; it does not remember it.

The store decides a scientific_result's edge into VERIFIED or PROMOTED under
the admission policy of ``agent_substrate.result_rules``, with origin asked of the
governed task history. These tests hold REPLAY to the same rule, in two
readers that share no code for it: the store's ``load()`` and the independent
``agent_substrate.reconstruct``.

Every forged history here starts from a genuine one -- thermal 1D run and
checked as governed tasks and decided through the store -- and appends to the
log directly, the way a writer that bypasses the store would. Each forgery is
refused by both readers; the genuine history is admitted by both (control).
Evidence that cannot be read is neither: the record keeps its position and
reads UNVERIFIABLE, is not canonical and is not reused.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate import reconstruct as rc  # noqa: E402
from agent_substrate import result_rules  # noqa: E402
from agent_substrate.governed_tasks import POLICY_ID  # noqa: E402
from agent_substrate.authority import Role, State  # noqa: E402
from agent_substrate.canonical import digest  # noqa: E402
from agent_substrate.checkpoint import CheckpointStore  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.governed_model import (  # noqa: E402
    CHECK_WORKER_ID, MODEL_RUN_TOOLS, REVIEWER_ID, VERIFIER_TOOLS,
    GovernedModelRuns, GovernedOrigins, ModelRunRefused,
)
from agent_substrate.governed_tasks import SUBMITTER_ID  # noqa: E402
from agent_substrate.store import AuthorityStore, StoreError  # noqa: E402

WS = "verification/stage10/_pytest_models_replay"
from governed_case import CHECK, MODEL, PARAMS, captured_late  # noqa: E402
PROMOTER = "result-promoter"


@pytest.fixture(scope="module")
def world():
    base = ROOT / WS
    if base.exists():
        shutil.rmtree(base)
    (base / "genuine").mkdir(parents=True)
    log = EventLog(base / "genuine" / "log.jsonl")
    ev = EvidenceStore(base / "genuine" / "evidence")
    g = GovernedModelRuns(root=ROOT, log=log, evidence=ev)
    run = g.propose(**MODEL, parameters=PARAMS, out_dir=f"{WS}/genuine/run")
    chk = g.check(run, check_id=CHECK, out_dir=f"{WS}/genuine/check")
    assert g.decide(run, chk).state is State.VERIFIED
    yield run, chk
    if base.exists():
        shutil.rmtree(base)


def _copy(name: str) -> Path:
    """The genuine history and its evidence, copied, for one test to damage."""
    src, dst = ROOT / WS / "genuine", ROOT / WS / name
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    shutil.copytree(src / "evidence", dst / "evidence")
    shutil.copy(src / "log.jsonl", dst / "log.jsonl")
    return dst


def _open(base: Path) -> GovernedModelRuns:
    """The store's reading of ``base``: evidence and governed origin both
    attached, as production has them."""
    return GovernedModelRuns(root=ROOT, log=EventLog(base / "log.jsonl"),
                             evidence=EvidenceStore(base / "evidence"))


def _second_reader(base: Path, *, evidence: bool = True):
    return rc.reconstruct(EventLog(base / "log.jsonl"),
                          evidence=(EvidenceStore(base / "evidence")
                                    if evidence else None))


def _put(base: Path, doc) -> str:
    return EvidenceStore(base / "evidence").put(
        json.dumps(doc, indent=1, sort_keys=True).encode())


def _doc(base: Path, sha: str) -> dict:
    return json.loads(EvidenceStore(base / "evidence").get(sha))


def _append_transition(base: Path, rid: str, *, src: str, dst: str,
                       actor: str, role: str, evidence: dict,
                       policy=result_rules.CURRENT_POLICY,
                       policy_id=None) -> None:
    """A record.transition written straight to the log -- the store never
    saw it. Shaped exactly as the store writes one."""
    payload = {"record_id": rid, "src": src, "dst": dst, "role": role,
               "evidence": evidence, "policy_id": policy_id,
               "stale_reason": None, "edge_reason": "forged",
               "idempotency_key": None}
    if policy is not None:
        payload["admission_policy"] = policy
    EventLog(base / "log.jsonl").append(
        actor=actor, action="record.transition", target=rid,
        payload=payload)


def _under_review(base: Path, rid: str, bundle_sha) -> None:
    # by a store alone: a governed run introduces whom the directory lacks
    store = AuthorityStore(EventLog(base / "log.jsonl")).load()
    store.create(record_id=rid, kind=result_rules.KIND,
                 proposer=SUBMITTER_ID,
                 evidence=({"result_bundle": bundle_sha}
                           if bundle_sha else {}))
    store.transition(record_id=rid, dst=State.UNDER_REVIEW,
                     actor=REVIEWER_ID, role=Role.VERIFIER)


def _check_task(base: Path, chk) -> str:
    return chk.governed.task_id


def _nobody_registered(base: Path, who: str) -> None:
    """The history at ``base``, appended anew, in which somebody else is
    introduced where ``who`` was: the directory of agents has nothing of it
    then. Every record keeps its place, for a grant names its own."""
    path = base / "log.jsonl"
    events = EventLog(path).read()
    path.unlink()
    log, other = EventLog(path), "somebody-else"
    met = 0
    for ev in events:
        target, payload = ev.target, ev.payload
        if ev.action == "agent.register" and \
                payload["identity"]["instance_id"] == who:
            target, met = other, met + 1
            payload = {**payload, "identity": {
                **payload["identity"], "instance_id": other,
                "agent_id": other}}
        log.append(actor=ev.actor, action=ev.action, target=target,
                   payload=payload, wall_time=ev.wall_time)
    assert met == 1


def _invalidate(base: Path, task_id: str) -> None:
    """VERIFIED -> INVALIDATED for a task: an edge the task machine permits
    (SYSTEM, an input changed), so the task replay accepts it."""
    EventLog(base / "log.jsonl").append(
        actor="system", action="task.transition", target=task_id,
        payload={"task_id": task_id, "src": "VERIFIED",
                 "dst": "INVALIDATED", "role": "SYSTEM",
                 "note": "an input changed"})


# ---- the control ----------------------------------------------------------

def test_the_genuine_history_is_admitted_by_both_readers(world):
    run, _ = world
    base = _copy("control")
    g = _open(base)
    rec = g.authority.get(run.record_id)
    assert rec.state is State.VERIFIED
    assert rec.admission == result_rules.ADMITTED
    assert rec.admission_basis["policy"] == result_rules.CURRENT_POLICY
    recon = _second_reader(base)
    assert recon.records[run.record_id]["admission"] == "ADMITTED"
    assert not recon.unauthorized and not recon.anomalies
    assert not recon.unverifiable
    assert rc.compare(g.authority, recon) == ()


# ---- forged histories: refused by both ------------------------------------

def _genuine_report(base, chk) -> dict:
    return _doc(base, chk.report_sha256)


def _forged(case: str, base: Path, run, chk) -> dict:
    """Set up ``case`` on ``base`` and return how the forged transition is
    made: {rid, bundle_sha, report_sha, actor, policy}."""
    rid = f"forged-{case}"
    bundle_sha = run.bundle_sha256
    report = _genuine_report(base, chk)
    report_sha = chk.report_sha256
    actor = REVIEWER_ID
    policy = result_rules.CURRENT_POLICY
    if case == "wrong-subject":
        report_sha = _put(base, {**report, "subject_digest": "c" * 64})
    elif case == "fail":
        report_sha = _put(base, {**report, "status": "FAIL"})
    elif case == "not-run":
        report_sha = _put(base, {**report, "status": "NOT_RUN"})
    elif case == "same-producer":
        bundle = _doc(base, run.bundle_sha256)
        report_sha = _put(base, {**report, "verifier_implementation_digest":
                                 bundle["implementation_digest"]})
    elif case == "experimental-validation":
        report_sha = _put(base, {**report,
                                 "establishes": "EXPERIMENTAL_VALIDATION"})
    elif case == "failed-invariant":
        bundle = json.loads(json.dumps(_doc(base, run.bundle_sha256)))
        bundle["invariants"][0]["holds"] = False
        bundle_sha = _put(base, bundle)
        report_sha = _put(base, {**report, "subject_digest": digest(bundle)})
    elif case == "forged-pass":
        # Every content rule holds: the genuine report's own fields, in
        # other bytes. No governed verification captured THESE bytes.
        report_sha = _put(base, report)
        assert report_sha != chk.report_sha256
    elif case in ("self-verified", "registered-to-run-it"):
        # The genuine report, decided by the actor that executed the check.
        # It is registered to run it, and refused for that first (AUD-341);
        # of whom the directory has nothing, the admission rule is asked.
        actor = CHECK_WORKER_ID
        if case == "self-verified":
            _nobody_registered(base, actor)
    elif case == "late-evidence":
        # A well-formed PASS attached to the genuine check task AFTER its
        # verdict: the task replay ignores task.evidence, so nothing but
        # this rule stands between it and an admission.
        report_sha = _put(base, report)
        EventLog(base / "log.jsonl").append(
            actor="system", action="task.evidence",
            target=_check_task(base, chk),
            payload={"task_id": _check_task(base, chk),
                     "artifacts": {"late/verification.json": report_sha}})
    elif case == "invalidated-check":
        _invalidate(base, _check_task(base, chk))
    elif case == "unknown-policy":
        policy = "scientific_result.admission/0"
    elif case == "no-policy":
        policy = None
    elif case == "no-bundle":
        # Missing evidence, as a missing CITATION: the record never named a
        # bundle. (A cited digest that does not resolve is the other kind of
        # missing, and is UNVERIFIABLE -- see the tests below.)
        bundle_sha = None
    else:                                                # pragma: no cover
        raise AssertionError(case)
    return {"rid": rid, "bundle_sha": bundle_sha, "report_sha": report_sha,
            "actor": actor, "policy": policy}


FORGERIES = ["wrong-subject", "fail", "not-run", "same-producer",
             "experimental-validation", "failed-invariant", "forged-pass",
             "self-verified", "registered-to-run-it", "late-evidence",
             "invalidated-check", "unknown-policy", "no-policy", "no-bundle"]


@pytest.mark.parametrize("case", FORGERIES)
def test_a_forged_admission_is_refused_by_both_readers(world, case):
    run, chk = world
    base = _copy(f"forged-{case}")
    f = _forged(case, base, run, chk)
    _under_review(base, f["rid"], f["bundle_sha"])
    _append_transition(base, f["rid"], src="UNDER_REVIEW", dst="VERIFIED",
                       actor=f["actor"], role="VERIFIER",
                       evidence={"verification_report": f["report_sha"]},
                       policy=f["policy"])
    why = ("who is registered as" if case == "registered-to-run-it"
           else "not admissible")
    with pytest.raises(StoreError, match=why):
        _open(base)
    recon = _second_reader(base)
    refused = [u for u in recon.unauthorized if f["rid"] in u]
    assert refused, (case, recon.unauthorized)
    assert recon.records[f["rid"]]["state"] == "UNDER_REVIEW"
    assert recon.records[f["rid"]]["admission"] is None


@pytest.mark.parametrize("late", [True, False], ids=["late", "in time"])
def test_a_report_captured_after_the_verdict_counts_for_neither_reader(
        world, late):
    """The run left the report, by its own record; the runner captured it
    once the check had its verdict. What was judged is what had been captured
    by then: "late-evidence" adds a report that the run had not left, which
    is refused for that (AUD-329), whenever it is captured."""
    run, chk = world
    base = _copy(f"captured-{'late' if late else 'in-time'}")
    moved = captured_late(EventLog, base / "log.jsonl", _check_task(base, chk),
                          late=lambda rel: late)
    assert bool(moved) is late
    recon = _second_reader(base)
    if not late:                                                  # control
        assert _open(base).authority.get(run.record_id).state \
            is State.VERIFIED
        assert recon.records[run.record_id]["state"] == "VERIFIED"
        return
    with pytest.raises(StoreError, match="not admissible"):
        _open(base)
    assert recon.records[run.record_id]["state"] == "UNDER_REVIEW"
    assert any(run.record_id in u for u in recon.unauthorized)


def test_each_forgery_fails_for_its_own_reason(world):
    """Not vacuous: the store's refusals name different rules, so no single
    check is carrying every case."""
    run, chk = world
    reasons = {}
    for case in ("fail", "forged-pass", "self-verified", "late-evidence",
                 "invalidated-check", "unknown-policy"):
        base = _copy(f"reason-{case}")
        f = _forged(case, base, run, chk)
        _under_review(base, f["rid"], f["bundle_sha"])
        _append_transition(base, f["rid"], src="UNDER_REVIEW",
                           dst="VERIFIED", actor=f["actor"], role="VERIFIER",
                           evidence={"verification_report": f["report_sha"]},
                           policy=f["policy"])
        with pytest.raises(StoreError) as exc:
            _open(base)
        reasons[case] = str(exc.value)
    assert "reported FAIL" in reasons["fail"]
    for case in ("forged-pass", "late-evidence", "invalidated-check"):
        assert "not an artefact of any VERIFIED governed verification" \
            in reasons[case], case
    assert "executed by the proposer, the decider" in reasons["self-verified"]
    assert "not one this code can decide under" in reasons["unknown-policy"]


@pytest.mark.parametrize("case, says", [
    ("another-report", "brings evidence \\['verification_report'\\]"),
    ("its-check-withdrawn", "not admissible")])
def test_a_forged_promotion_is_refused_by_both_readers(world, case, says):
    """PROMOTED is held to the same rule: a genuine VERIFIED record promoted
    by a line citing a report nobody's governed verification produced, and
    by one citing its own once the check that made it was withdrawn."""
    run, chk = world
    base = _copy(case)
    cited = {"policy_id": POLICY_ID}
    if case == "another-report":
        cited["verification_report"] = _put(base, _genuine_report(base, chk))
    else:
        _invalidate(base, _check_task(base, chk))
        cited["verification_report"] = chk.report_sha256
    _append_transition(base, run.record_id, src="VERIFIED", dst="PROMOTED",
                       actor=PROMOTER, role="PROMOTER", policy_id=POLICY_ID,
                       evidence=cited)
    with pytest.raises(StoreError, match=says):
        _open(base)
    recon = _second_reader(base)
    assert any(run.record_id in u and "PROMOTED" in u
               for u in recon.unauthorized)
    assert recon.records[run.record_id]["state"] == "VERIFIED"
    assert recon.canonical_ids() == ()


# ---- as of the transition, not as of the head -----------------------------

def test_a_check_invalidated_later_does_not_rewrite_history(world):
    """Admission is judged at the transition's position. A check task
    invalidated AFTER the result was admitted leaves the older history
    loadable and admitted by both readers -- and the result is no longer
    reused, because reuse asks whether its origin still holds NOW."""
    run, chk = world
    base = _copy("invalidated-later")
    g0 = _open(base)
    ident = g0.authority.get(run.record_id).evidence["run_identity"]
    assert run.record_id in g0.reusable(ident)             # control
    _invalidate(base, _check_task(base, chk))
    g = _open(base)
    rec = g.authority.get(run.record_id)
    assert rec.state is State.VERIFIED
    assert rec.admission == result_rules.ADMITTED
    recon = _second_reader(base)
    assert recon.records[run.record_id]["admission"] == "ADMITTED"
    assert rc.compare(g.authority, recon) == ()
    assert run.record_id not in g.reusable(ident)


# ---- evidence that cannot be read: UNVERIFIABLE, never VERIFIED -----------

def _promote(base: Path, rid: str) -> AuthorityStore:
    g = _open(base)
    g.authority.transition(
        record_id=rid, dst=State.PROMOTED, actor=PROMOTER,
        role=Role.PROMOTER, policy_id=POLICY_ID,
        evidence={"verification_report":
                  g.authority.get(rid).evidence["verification_report"],
                  "policy_id": POLICY_ID})
    return g


def test_the_governed_path_declares_the_binding(world):
    """D-2026-148 on the production path: the governed history binds its
    promotions to the owner's published policy. A promotion naming a
    policy nobody published, or the governed policy after its owner
    withdraws it, is refused live and by both readers on replay."""
    from agent_substrate.policy import PolicyStore
    run, chk = world
    base = _copy("binding")
    g = _open(base)
    assert g.authority.policy_binding["publishers"] == ["owner"]
    rid = run.record_id
    report = g.authority.get(rid).evidence["verification_report"]
    with pytest.raises(StoreError, match="not published"):
        g.authority.transition(
            record_id=rid, dst=State.PROMOTED, actor=PROMOTER,
            role=Role.PROMOTER, policy_id="p",
            evidence={"verification_report": report, "policy_id": "p"})
    PolicyStore(EventLog(base / "log.jsonl")).load().withdraw(
        POLICY_ID, actor="owner", reason="the review that adopted it was "
                                         "itself withdrawn")
    g = _open(base)
    with pytest.raises(StoreError, match="withdrawn"):
        g.authority.transition(
            record_id=rid, dst=State.PROMOTED, actor=PROMOTER,
            role=Role.PROMOTER, policy_id=POLICY_ID,
            evidence={"verification_report": report, "policy_id": POLICY_ID})
    _append_transition(base, rid, src="VERIFIED", dst="PROMOTED",
                       actor=PROMOTER, role="PROMOTER", policy_id=POLICY_ID,
                       evidence={"verification_report": report,
                                 "policy_id": POLICY_ID})
    with pytest.raises(StoreError, match="withdrawn"):
        _open(base)
    recon = _second_reader(base)
    assert any(rid in u and "withdrawn" in u for u in recon.unauthorized)
    assert recon.records[rid]["state"] == "VERIFIED"


def _prebound(tmp_path: Path, publishers) -> EventLog:
    """A history whose binding was declared before the governed path ever
    opened it."""
    log = EventLog(tmp_path / "log.jsonl")
    AuthorityStore(log).load().bind_policies(actor="mallory",
                                             publishers=publishers)
    return log


@pytest.mark.parametrize("publishers", [("mallory",), ("owner", "mallory")])
def test_the_governed_path_refuses_a_binding_naming_another_authority(
        tmp_path, publishers):
    """D-2026-148, adversarial review. The binding is declared once, so a
    writer who declares it first chooses the policy authorities for good.
    Adopted, it would let a policy that writer published promote on the
    governed history. The governed path refuses the history instead."""
    log = _prebound(tmp_path, publishers)
    with pytest.raises(ModelRunRefused, match="only policy authority"):
        GovernedModelRuns(root=ROOT, log=log,
                          evidence=EvidenceStore(tmp_path / "evidence"))
    assert AuthorityStore(log).load().policy_binding["publishers"] == \
        sorted(publishers)


def test_control_a_prior_binding_naming_only_the_owner_is_adopted(tmp_path):
    """Who declared it does not matter: a binding to the owner alone is
    the one the governed path would have declared."""
    log = _prebound(tmp_path, ("owner",))
    g = GovernedModelRuns(root=ROOT, log=log,
                          evidence=EvidenceStore(tmp_path / "evidence"))
    assert g.authority.policy_binding == {"seq": 0, "publishers": ["owner"]}


def test_lost_evidence_is_unverifiable_to_both_readers(world):
    run, chk = world
    base = _copy("lost")
    g = _promote(base, run.record_id)
    # control: promoted on admitted evidence, canonical to both readers
    assert run.record_id in g.authority.canonical()
    assert run.record_id in _second_reader(base).canonical_ids()

    EvidenceStore(base / "evidence")._blob_path(chk.report_sha256).unlink()
    g = _open(base)                      # loads: not a refusal
    rec = g.authority.get(run.record_id)
    assert rec.state is State.PROMOTED
    assert rec.admission == result_rules.UNVERIFIABLE
    assert "does not resolve" in rec.admission_basis["detail"]
    assert run.record_id not in g.authority.canonical()
    assert run.record_id not in g.reusable(rec.evidence["run_identity"])

    recon = _second_reader(base)
    assert recon.records[run.record_id]["state"] == "PROMOTED"
    assert recon.records[run.record_id]["admission"] == "UNVERIFIABLE"
    assert any(run.record_id in u for u in recon.unverifiable)
    assert recon.canonical_ids() == ()
    assert not recon.unauthorized
    assert rc.compare(g.authority, recon) == ()


def test_readers_with_no_evidence_say_unverifiable(world):
    """Neither reader has anything to read: both keep the position and
    neither admits it."""
    run, _ = world
    base = _copy("no-evidence")
    _promote(base, run.record_id)
    store = AuthorityStore(EventLog(base / "log.jsonl")).load()
    rec = store.get(run.record_id)
    assert rec.state is State.PROMOTED
    assert rec.admission == result_rules.UNVERIFIABLE
    assert store.canonical() == {}
    recon = _second_reader(base, evidence=False)
    assert recon.records[run.record_id]["admission"] == "UNVERIFIABLE"
    assert recon.canonical_ids() == ()
    assert rc.compare(store, recon) == ()


def test_a_store_that_cannot_see_governed_execution_does_not_admit(world):
    """Evidence attached, origin view not: the content can be read and
    supports the result, and the store still does not say ADMITTED."""
    run, _ = world
    base = _copy("no-origins")
    store = AuthorityStore(EventLog(base / "log.jsonl"),
                           evidence=EvidenceStore(base / "evidence")).load()
    rec = store.get(run.record_id)
    assert rec.admission == result_rules.UNVERIFIABLE
    assert "governed execution" in rec.admission_basis["detail"]
    # and the second reader, which always has its own task replay, does:
    # the disagreement is what compare() is for.
    diffs = rc.compare(store, _second_reader(base))
    assert [d.field_name for d in diffs] == ["admission"]


# ---- snapshots: re-derived, not inherited ---------------------------------

def test_a_snapshot_restore_re_derives_admission(world, tmp_path):
    run, _ = world
    base = _copy("snapshot")
    g = _open(base)
    cps = CheckpointStore(tmp_path / "cp")
    g.authority.checkpoint(cps, blobs=g.evidence)
    assert g.authority.snapshot()["records"][run.record_id]["admission"] \
        == result_rules.ADMITTED
    log = EventLog(base / "log.jsonl")
    blind = AuthorityStore.load_from(log, cps, blobs=g.evidence,
                                     evidence=g.evidence)
    assert blind.loaded_prefix_verified is False     # the snapshot was used
    assert blind.get(run.record_id).admission == result_rules.UNVERIFIABLE
    seeing = AuthorityStore.load_from(log, cps, blobs=g.evidence,
                                      evidence=g.evidence,
                                      origins=GovernedOrigins(g.gov))
    assert seeing.get(run.record_id).admission == result_rules.ADMITTED
    # An anchor is held to the replay (AUD-378) without what each reader
    # decides for itself: one that can decide less than its writer takes it.
    less = AuthorityStore(log, evidence=g.evidence).load()
    assert less.get(run.record_id).admission == result_rules.UNVERIFIABLE
    second = _second_reader(base)
    assert (second.anchors_asked, second.anomalies) == (1, [])


# ---- conformance: two statements of one rule ------------------------------

def test_both_readers_state_the_record_shapes_the_package_writes(world):
    run, chk = world
    base = _copy("shapes")
    bundle, report = _doc(base, run.bundle_sha256), _doc(base,
                                                         chk.report_sha256)
    assert set(bundle) == result_rules.BUNDLE_KEYS \
        == set(rc._SCI_BUNDLE_FIELDS)
    # the package writes the current shape; the older one is still read,
    # under the policy that admitted it (AUD-025)
    assert set(report) == result_rules.REPORT_KEYS_V2 \
        == set(rc._SCI_REPORT_FIELDS_V2)
    assert result_rules.REPORT_KEYS == set(rc._SCI_REPORT_FIELDS)
    assert result_rules.REPORT_KEYS_V2 == result_rules.REPORT_KEYS \
        | {"agreement"}
    assert rc._SCI_BUNDLE_FIELDS == tuple(sorted(rc._SCI_BUNDLE_FIELDS))
    assert rc._SCI_REPORT_FIELDS == tuple(sorted(rc._SCI_REPORT_FIELDS))
    assert rc._SCI_REPORT_FIELDS_V2 == tuple(
        sorted(rc._SCI_REPORT_FIELDS_V2))


def test_both_readers_admit_the_same_tools_and_policies():
    assert rc._SCI_CHECK_TOOLS == VERIFIER_TOOLS
    assert rc._SCI_RUN_TOOLS == MODEL_RUN_TOOLS
    assert rc._SCI_POLICIES == set(result_rules.POLICIES) == {
        result_rules.POLICY_V1, result_rules.POLICY_V2}
    assert rc._SCI_KIND == result_rules.KIND
    assert result_rules.CURRENT_POLICY in rc._SCI_POLICIES


def test_the_restated_digest_is_the_canonical_one(world):
    run, _ = world
    base = _copy("digest")
    bundle = _doc(base, run.bundle_sha256)
    assert rc._sci_json_digest(bundle) == digest(bundle) == run.bundle_digest


# ---- the auditor ----------------------------------------------------------

def _audit(base: Path, *extra) -> tuple:
    if str(ROOT / "tools") not in sys.path:
        sys.path.insert(0, str(ROOT / "tools"))
    import contextlib
    import io

    import audit_log
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = audit_log.main([str(base / "log.jsonl"), "--json", "replay",
                               *extra])
    return code, json.loads(buf.getvalue())


def test_the_auditor_admits_with_the_evidence_and_not_without(world):
    run, _ = world
    base = _copy("audit")
    code, out = _audit(base, "--evidence", str(base / "evidence"))
    assert code == 0, out
    assert out["records"]["admission"] == {run.record_id: "ADMITTED"}
    code, out = _audit(base)
    assert code == 1, "an admission the auditor could not decide passed"
    assert out["records"]["admission"] == {run.record_id: "UNVERIFIABLE"}
    assert out["records"]["unverifiable"]


def test_the_auditor_refuses_a_forged_admission(world):
    run, chk = world
    base = _copy("audit-forged")
    f = _forged("forged-pass", base, run, chk)
    _under_review(base, f["rid"], f["bundle_sha"])
    _append_transition(base, f["rid"], src="UNDER_REVIEW", dst="VERIFIED",
                       actor=f["actor"], role="VERIFIER",
                       evidence={"verification_report": f["report_sha"]})
    code, out = _audit(base, "--evidence", str(base / "evidence"))
    assert code == 1
    assert any(f["rid"] in u for u in out["records"]["unauthorized"])


# ---- the second reader's content rule, alone ------------------------------
#
# End to end, a hand-written report is refused for its ORIGIN before its
# content matters, so the forgeries above cannot tell whether the second
# reader reads content at all. Here origin is satisfied by construction -- a
# task view in which governed tasks captured exactly these documents -- and
# each content rule is broken on its own, beside the store's statement of it.

@pytest.fixture(scope="module")
def pair():
    from scientific.checks.slab_mol import run_check
    from scientific.model import run_model
    from scientific.models.slab_transient import SlabTransientModel
    bundle = run_model(SlabTransientModel(), PARAMS)
    report = run_check(bundle, verifier_id="checker")
    return bundle.to_record(), report.to_record()


class _Blobs:
    def __init__(self):
        self.held = {}

    def put(self, doc) -> str:
        # Infinity is no JSON (AUD-379); 1e999 is, and is read as one
        raw = json.dumps(doc, sort_keys=True).replace(
            "Infinity", "1e999").encode()
        sha = hashlib.sha256(raw).hexdigest()
        self.held[sha] = raw
        return sha

    def get(self, sha):
        return self.held[sha]


def _view(bundle_sha, report_sha, *, checker="checker", worker="worker"):
    return {
        "run": {"tool_id": "model.thermal.slab_transient.run",
                "history": [(1, "CREATED"), (6, "VERIFIED")],
                "captured": [(4, bundle_sha)], "executions": [(3, worker)]},
        "chk": {"tool_id": "model.independent_check",
                "history": [(7, "CREATED"), (12, "VERIFIED")],
                "captured": [(10, report_sha)],
                "executions": [(9, checker)]},
    }


def _second_reader_admits(bundle, report, *, at_seq=20,
                          policy=result_rules.CURRENT_POLICY, **view):
    blobs = _Blobs()
    b, r = blobs.put(bundle), blobs.put(report)
    return rc._sci_admission(
        record_id="r", evidence={"result_bundle": b,
                                 "verification_report": r},
        policy=policy, proposer="proposer",
        actor="reviewer", at_seq=at_seq, store=blobs,
        tasks=lambda: _view(b, r, **view))


def test_control_the_second_reader_admits_the_genuine_pair(pair):
    verdict, why = _second_reader_admits(*pair)
    assert verdict == "ADMITTED", why


CONTENT_CHANGES = [
    ("report", {"status": "FAIL"}),
    ("report", {"status": "NOT_RUN"}),
    ("report", {"subject_digest": "c" * 64}),
    ("report", {"check_type": "INVARIANT"}),
    ("report", {"establishes": "EXPERIMENTAL_VALIDATION"}),
    ("report", {"independence": "NONE"}),
    ("report", {"producer_implementation_digest": "d" * 64}),
    ("report", {"verifier_implementation_digest": "PRODUCER"}),
    ("report", {"verifier_implementation_digest": "not-a-digest"}),
    ("report", {"surplus": 1}),
    ("bundle", {"observation_kind": "PROCESSED_OBSERVATION"}),
    ("bundle", {"invariants": []}),
    ("bundle", {"invariants": "BROKEN"}),
    ("bundle", {"surplus": 1}),
]


def _changed(pair, which, change):
    bundle, report = (json.loads(json.dumps(d)) for d in pair)
    if change.get("verifier_implementation_digest") == "PRODUCER":
        change = {"verifier_implementation_digest":
                  bundle["implementation_digest"]}
    if which == "bundle":
        if change.get("invariants") == "BROKEN":
            bundle["invariants"][0]["holds"] = False
        else:
            bundle.update(change)
        report["subject_digest"] = digest(bundle)
    else:
        report.update(change)
    return bundle, report


@pytest.mark.parametrize("which,change", CONTENT_CHANGES)
def test_both_readers_refuse_the_same_content(pair, which, change):
    bundle, report = _changed(pair, which, change)
    assert result_rules.verification_problems(bundle, report), change
    verdict, why = _second_reader_admits(bundle, report)
    assert verdict is None and why.startswith("not so:"), (change, why)


@pytest.mark.parametrize("which", ["bundle", "report"])
@pytest.mark.parametrize("odd, takes", [
    ("NaN", False), ("Infinity", False), ("-Infinity", False),
    ("[" * 20_000 + "]" * 20_000, False), ("null", True)],
    ids=["nan", "infinity", "minus-infinity", "past-the-parser", "null"])
def test_neither_reader_takes_for_json_what_is_none(pair, which, odd, takes):
    """AUD-379. ``json.loads`` takes ``NaN``, which no JSON holds. The first
    reader refuses a report that says it anywhere; the second took one, and
    admitted a result that the first refuses, where it was put in a place
    that no rule asks about."""
    bundle, report = pair
    at = "the place that no rule asks about"
    if which == "report":
        report = json.loads(json.dumps(report))
        report["agreement"][0][1]["zero_state"] = at
    else:
        bundle = {**bundle, "surplus": at}
    held = {}
    for name, doc in (("result_bundle", bundle),
                      ("verification_report", report)):
        raw = json.dumps(doc).replace(json.dumps(at), odd).encode()
        held[name] = hashlib.sha256(raw).hexdigest(), raw
    cites = {name: sha for name, (sha, _) in held.items()}
    fetch = dict(held.values()).__getitem__

    first = result_rules.record_problems(cites, fetch)
    verdict, why = rc._sci_admission(
        record_id="r", evidence=cites, policy=result_rules.CURRENT_POLICY,
        proposer="proposer", actor="reviewer", at_seq=20,
        store=SimpleNamespace(get=fetch),
        tasks=lambda: _view(*cites.values()))
    if not takes:
        assert "cannot be read as JSON" in first[0]
        assert (verdict, why) == (
            None, "the cited bundle or report is not a JSON object")
    elif which == "report":
        assert (first, verdict) == ([], "ADMITTED"), why
    else:
        assert "is not a ResultBundle record" in first[0]
        assert verdict is None and why.startswith("not so: ")


def _first_agreed(report: dict) -> list:
    return report["agreement"][0]


def _agreed_output_failed(keep_number: bool):
    """The bundle's first agreed output marked FAILED, and the report made
    about that bundle: an agreement on an output nobody computed -- with
    no quantity, as a failed output is written, or still carrying its
    number, as a forger could write one (then only the status says so)."""
    def edit(r: dict, b: dict) -> None:
        name = r["agreement"][0][0]
        out = next(o for o in b["outputs"] if o["name"] == name)
        out.update(status="FAILED", reason="test")
        if not keep_number:
            out["quantity"] = None
        r["subject_digest"] = digest(b)
    return edit


AGREEMENT_CHANGES = [
    ("none stated", lambda r, b: r.pop("agreement")),
    ("failed output", _agreed_output_failed(False)),
    ("failed output still carrying its number", _agreed_output_failed(True)),
    ("empty", lambda r, b: r.update(agreement=[])),
    ("not a list", lambda r, b: r.update(agreement={})),
    ("not a pair", lambda r, b: r["agreement"].__setitem__(
        0, [_first_agreed(r)[0]])),
    ("twice", lambda r, b: r["agreement"].append(
        [_first_agreed(r)[0], dict(_first_agreed(r)[1])])),
    ("no such output", lambda r, b: _first_agreed(r).__setitem__(
        0, "T_nowhere")),
    ("negative error", lambda r, b: _first_agreed(r)[1].update(
        resolution=-1.0)),
    ("no error", lambda r, b: _first_agreed(r)[1].update(resolution=None)),
    ("no value", lambda r, b: _first_agreed(r)[1].update(value="300")),
    ("a boolean", lambda r, b: _first_agreed(r)[1].update(value=False)),
    ("another unit", lambda r, b: _first_agreed(r)[1].update(unit="degC")),
    ("an integer no float holds", lambda r, b: _first_agreed(r)[1].update(
        value=10 ** 400)),
    ("an error no float holds", lambda r, b: _first_agreed(r)[1].update(
        resolution=10 ** 400)),
    ("an infinite value", lambda r, b: _first_agreed(r)[1].update(
        value=float("inf"))),
]


@pytest.mark.parametrize("name,edit", AGREEMENT_CHANGES,
                         ids=[c[0] for c in AGREEMENT_CHANGES])
def test_both_readers_refuse_the_same_agreement(pair, name, edit):
    """admission/2's agreement rule (AUD-025), stated twice: whatever the
    store refuses in a report's agreement, the second reader refuses."""
    bundle, report = (json.loads(json.dumps(d)) for d in pair)
    edit(report, bundle)
    assert result_rules.verification_problems(bundle, report), name
    verdict, why = _second_reader_admits(bundle, report)
    assert verdict is None and why.startswith("not so:"), (name, why)


def test_both_readers_decide_an_older_admission_under_its_own_policy(pair):
    """A report written before the agreement is admitted under admission/1
    by both readers, as it was; the newer shape is refused under the older
    policy by both, and the older shape under the newer."""
    bundle, report = pair
    old = {k: v for k, v in report.items() if k != "agreement"}
    v1 = result_rules.POLICY_V1
    assert result_rules.verification_problems(bundle, old, v1) == []
    assert _second_reader_admits(bundle, old, policy=v1)[0] == "ADMITTED"
    assert result_rules.verification_problems(bundle, report, v1)
    assert _second_reader_admits(bundle, report, policy=v1)[0] is None
    assert result_rules.verification_problems(bundle, old)
    assert _second_reader_admits(bundle, old)[0] is None


@pytest.mark.parametrize("policy", [None, "", "scientific_result.admission/0",
                                    "scientific_result.admission/3"])
def test_neither_reader_decides_under_a_policy_it_does_not_know(pair, policy):
    """A name neither reader defines is refused as that, by both -- even for
    a report whose every content rule a known policy holds (the older
    shape, which admission/1 admits). Without the report's shape to fail
    it, nothing but the policy rule stands between such a name and an
    admission: the name is not read as any rule it is not."""
    bundle, report = pair
    old = {k: v for k, v in report.items() if k != "agreement"}
    assert result_rules.verification_problems(
        bundle, old, result_rules.POLICY_V1) == []
    problems = result_rules.admission_problems(
        policy, {}, fetch=None, origins=None, proposer="p", actor="v",
        before_seq=None)
    assert problems and "not one this code can decide under" in problems[0]
    verdict, why = _second_reader_admits(bundle, old, policy=policy)
    assert verdict is None and "is not one this reader" in why, why


def test_the_second_reader_re_hashes_what_the_store_returns(pair):
    """A store handing back other bytes than the digest names is not
    evidence. Re-hashed here, not trusted to the store."""
    blobs = _Blobs()
    b, r = blobs.put(pair[0]), blobs.put(pair[1])
    blobs.held[r] = json.dumps({**pair[1], "status": "PASS"},
                               indent=2).encode()
    verdict, why = rc._sci_admission(
        record_id="r", evidence={"result_bundle": b,
                                 "verification_report": r},
        policy=result_rules.CURRENT_POLICY, proposer="proposer",
        actor="reviewer", at_seq=20, store=blobs,
        tasks=lambda: _view(b, r))
    assert verdict == "UNVERIFIABLE" and "its own bytes" in why


@pytest.mark.parametrize("view,at_seq,why", [
    ({"checker": "reviewer"}, 20, "someone other than"),
    ({"checker": "proposer"}, 20, "someone other than"),
    ({"checker": "worker"}, 20, "someone other than"),
    ({}, 12, "standing VERIFIED before this transition"),
])
def test_the_second_reader_asks_who_and_when(pair, view, at_seq, why):
    verdict, reason = _second_reader_admits(*pair, at_seq=at_seq, **view)
    assert verdict is None and why in reason, reason
