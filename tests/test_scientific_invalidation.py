"""Admission follows invalidation: what rested on a withdrawn origin goes STALE.

A scientific result is admitted on its ORIGIN -- its bundle an artefact of a
governed model run, its report an artefact of a governed check, both standing
VERIFIED where the decision stands in the log. Before this, a task
invalidated afterwards left the result VERIFIED: correct about the past (the
admission was sound when it was made, and replay still says so), silent about
the present. Reuse already refused it; nothing else knew.

Now the change is followed. ``GovernedModelRuns.invalidate_task`` moves the
task VERIFIED -> INVALIDATED through the gate, and every result citing an
artefact that task captured before its verdict goes STALE -- when its origin
no longer holds now (a second governed task that produced the same bytes
keeps it standing) -- and so does everything depending on it, by the same
transitive walk a record origin gets. ``withdraw_evidence`` is the same,
starting from an artefact: the bytes stay, what gave them authority is
invalidated. Nothing is rewritten; both readers replay the history to the
same states.

Every case starts from one genuine history, copied, so each can damage its own.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate import reconstruct as rc  # noqa: E402
from agent_substrate import result_rules  # noqa: E402
from agent_substrate.agents import (  # noqa: E402
    BOOTSTRAP, AgentRole, PrincipalKind, identity,
)
from agent_substrate.authority import Role, State, TransitionError  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.governed_model import (  # noqa: E402
    CHECK_WORKER_ID, REVIEWER_ID, GovernedModelRuns, ModelRun, CheckRun,
    ModelRunRefused,
)
from agent_substrate.governed_tasks import (  # noqa: E402
    POLICY_ID, SUBMITTER_ID,
)
from agent_substrate.invalidation import plan_from  # noqa: E402
from agent_substrate.tasks import TaskState, TaskTransitionError  # noqa: E402

WS = "verification/stage10/_pytest_invalidation"
from governed_case import (  # noqa: E402
    CHECK, MODEL, OTHER, PARAMS, captured_late,
)
PROMOTER = "result-promoter"


@pytest.fixture(scope="module")
def world():
    """Two results, decided through the store: ``a`` and an unrelated
    ``b`` (other parameters, its own run and check)."""
    base = ROOT / WS
    if base.exists():
        shutil.rmtree(base)
    (base / "genuine").mkdir(parents=True)
    g = GovernedModelRuns(root=ROOT, log=EventLog(base / "genuine" /
                                                  "log.jsonl"),
                          evidence=EvidenceStore(base / "genuine" /
                                                 "evidence"))
    out = {}
    for name, params in (("a", PARAMS), ("b", OTHER)):
        run = g.propose(**MODEL, parameters=params,
                        out_dir=f"{WS}/genuine/{name}-run")
        chk = g.check(run, check_id=CHECK,
                      out_dir=f"{WS}/genuine/{name}-check")
        assert g.decide(run, chk).state is State.VERIFIED
        out[name] = (run, chk)
    yield out
    if base.exists():
        shutil.rmtree(base)


def _copy(name: str) -> Path:
    src, dst = ROOT / WS / "genuine", ROOT / WS / name
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    shutil.copytree(src / "evidence", dst / "evidence")
    shutil.copy(src / "log.jsonl", dst / "log.jsonl")
    return dst


def _open(base: Path) -> GovernedModelRuns:
    return GovernedModelRuns(root=ROOT, log=EventLog(base / "log.jsonl"),
                             evidence=EvidenceStore(base / "evidence"))


def _replayed(base: Path, *rids, refused=()) -> dict:
    """Both readers, fresh from the bytes: the states they reach, after
    checking they reach them without a refusal and agree on everything.
    ``refused`` is the task replay's refusals a case expects, each by the
    start of its text, in order; any other refusal fails the case."""
    g = _open(base)
    log = EventLog(base / "log.jsonl")
    recon = rc.reconstruct(log, evidence=EvidenceStore(base / "evidence"))
    assert not recon.unauthorized and not recon.anomalies, (
        recon.unauthorized, recon.anomalies)
    assert rc.compare(g.authority, recon) == ()
    tasks = rc.reconstruct_tasks(log)
    assert len(tasks.unauthorized) == len(refused) and all(
        u.startswith(r) for u, r in zip(tasks.unauthorized, refused)), (
        tasks.unauthorized)
    assert not tasks.anomalies
    assert rc.compare_tasks(g.gov.projection(), tasks) == ()
    states = {}
    for rid in rids:
        assert recon.records[rid]["state"] == g.authority.get(rid).state.value
        states[rid] = g.authority.get(rid).state
    return states


def _task_state(base: Path, task_id: str) -> TaskState:
    return _open(base).gov.projection().get(task_id).state


# ---- the control ----------------------------------------------------------

def test_the_genuine_history_stands(world):
    (a, _), (b, _) = world["a"], world["b"]
    base = _copy("control")
    assert _replayed(base, a.record_id, b.record_id) == {
        a.record_id: State.VERIFIED, b.record_id: State.VERIFIED}


# ---- the origin tasks -------------------------------------------------------

def test_an_invalidated_model_run_makes_its_result_stale(world):
    (a, _), (b, _) = world["a"], world["b"]
    base = _copy("producer")
    inv = _open(base).invalidate_task(a.governed.task_id,
                                      reason="the solver was wrong")
    assert inv.tasks == (a.governed.task_id,)
    assert inv.plan.affected == (a.record_id,)
    assert inv.kept == ()
    assert _replayed(base, a.record_id, b.record_id) == {
        a.record_id: State.STALE, b.record_id: State.VERIFIED}
    assert _task_state(base, a.governed.task_id) is TaskState.INVALIDATED


def test_an_invalidated_check_makes_its_result_stale(world):
    (a, chk), (b, _) = world["a"], world["b"]
    base = _copy("verifier")
    inv = _open(base).invalidate_task(chk.governed.task_id,
                                      reason="the check was miscalibrated")
    assert inv.plan.affected == (a.record_id,)
    assert _replayed(base, a.record_id, b.record_id) == {
        a.record_id: State.STALE, b.record_id: State.VERIFIED}
    assert _task_state(base, chk.governed.task_id) is TaskState.INVALIDATED


def test_the_stale_record_cites_what_changed(world):
    """``invalidated_by`` resolves, in the store, to the origin and the
    reason -- not a digest of nothing."""
    (a, chk) = world["a"]
    base = _copy("cites")
    _open(base).invalidate_task(chk.governed.task_id, reason="recalibrated")
    g = _open(base)
    rec = g.authority.get(a.record_id)
    cited = json.loads(g.evidence.get(rec.evidence["invalidated_by"]))
    assert cited == {"origin": f"task:{chk.governed.task_id}",
                     "reason": "recalibrated"}
    assert chk.governed.task_id in rec.stale_reason


# ---- withdrawn evidence -----------------------------------------------------

def test_withdrawn_verification_evidence_makes_the_result_stale(world):
    (a, chk), (b, _) = world["a"], world["b"]
    base = _copy("withdrawn-report")
    inv = _open(base).withdraw_evidence(chk.report_sha256,
                                        reason="the report was retracted")
    assert inv.origin == f"evidence:{chk.report_sha256}"
    assert inv.tasks == (chk.governed.task_id,)
    assert _replayed(base, a.record_id, b.record_id) == {
        a.record_id: State.STALE, b.record_id: State.VERIFIED}


def test_a_withdrawn_model_artefact_makes_the_result_stale(world):
    """Not the bundle: a file the model run produced that the bundle
    references. Withdrawing it invalidates the run that captured it, and
    the bundle loses its origin with it."""
    (a, _), (b, _) = world["a"], world["b"]
    field = [sha for rel, sha in a.governed.artifacts.items()
             if not rel.endswith("bundle.json")]
    assert field, a.governed.artifacts
    base = _copy("withdrawn-artefact")
    inv = _open(base).withdraw_evidence(field[0],
                                        reason="the field file is corrupt")
    assert inv.tasks == (a.governed.task_id,)
    assert inv.plan.affected == (a.record_id,)
    assert _replayed(base, a.record_id, b.record_id) == {
        a.record_id: State.STALE, b.record_id: State.VERIFIED}


def test_withdrawing_bytes_no_governed_task_vouched_for_is_refused(world):
    base = _copy("withdraw-nothing")
    g = _open(base)
    sha = g.evidence.put(b"nobody's artefact")
    head = (base / "log.jsonl").read_bytes()
    with pytest.raises(ModelRunRefused, match="no authority here"):
        g.withdraw_evidence(sha, reason="?")
    assert (base / "log.jsonl").read_bytes() == head


def test_bytes_attached_to_a_task_after_its_verdict_carry_no_authority(world):
    """A capture record naming new bytes for a task verified long ago is
    not something that task's verdict examined, so withdrawing those bytes
    finds no origin to invalidate -- and the task, and what rests on it,
    stay as they are.

    Nor is the record a capture (AUD-062): what a tool produced is recorded
    by the runner while its task executes, so the second reader's task
    replay refuses this one by name, at its position, and folds the rest
    of the history as before."""
    (a, chk) = world["a"]
    base = _copy("late-capture")
    g = _open(base)
    late = g.evidence.put(b"attached after the verdict")
    late_seq = EventLog(base / "log.jsonl").append(
        actor="system", action="task.evidence", target=chk.governed.task_id,
        payload={"task_id": chk.governed.task_id,
                 "artifacts": {"late/extra.bin": late}}).seq
    with pytest.raises(ModelRunRefused, match="no authority here"):
        _open(base).withdraw_evidence(late, reason="r")
    assert _task_state(base, chk.governed.task_id) is TaskState.VERIFIED
    assert _replayed(base, a.record_id, refused=[
        f"seq {late_seq}: {chk.governed.task_id} capture recorded by "
        "'system' while VERIFIED"]) == {a.record_id: State.VERIFIED}


def test_bytes_captured_after_the_verdict_carry_no_authority_either(world):
    """The run left this file, by its own record, and the runner captured it
    once the task had its verdict. The bytes in the test above are refused
    for another reason besides, which is that no run left them."""
    (a, _) = world["a"]
    (field,) = [r for r in a.governed.artifacts
                if not r.endswith("bundle.json")]
    base = _copy("captured-late")
    assert captured_late(EventLog, base / "log.jsonl", a.governed.task_id,
                         late=lambda rel: rel == field, at_head=True) == 1
    with pytest.raises(ModelRunRefused, match="no authority here"):
        _open(base).withdraw_evidence(a.governed.artifacts[field],
                                      reason="r")
    assert _open(base).authority.get(a.record_id).state is State.VERIFIED


# ---- how far it reaches ----------------------------------------------------

def _dependent(base: Path, on: str, rid: str = "derived-1") -> str:
    """A VERIFIED record resting on ``on`` -- a later claim built on it."""
    g = _open(base)
    report = g.evidence.put(b'{"derived": true}')
    g.authority.create(record_id=rid, kind="derived_claim",
                       proposer=SUBMITTER_ID, evidence={"basis": report},
                       depends_on=(on,))
    g.authority.transition(record_id=rid, dst=State.UNDER_REVIEW,
                           actor=REVIEWER_ID, role=Role.VERIFIER)
    g.authority.transition(record_id=rid, dst=State.VERIFIED,
                           actor=REVIEWER_ID, role=Role.VERIFIER,
                           evidence={"verification_report": report})
    return rid


def test_invalidation_is_transitive(world):
    (a, chk), (b, _) = world["a"], world["b"]
    base = _copy("transitive")
    d1 = _dependent(base, a.record_id)
    d2 = _dependent(base, d1, rid="derived-2")
    inv = _open(base).invalidate_task(chk.governed.task_id, reason="r")
    assert inv.plan.affected == (a.record_id, d1, d2)
    assert inv.plan.explain(d2) == " -> ".join(
        [f"task:{chk.governed.task_id}", a.record_id, d1, d2])
    assert _replayed(base, a.record_id, d1, d2, b.record_id) == {
        a.record_id: State.STALE, d1: State.STALE, d2: State.STALE,
        b.record_id: State.VERIFIED}


def test_an_unrelated_task_changes_nothing_but_itself(world):
    """``b``'s check is invalidated; ``a`` rests on nothing of it."""
    (a, _), (b, chk_b) = world["a"], world["b"]
    base = _copy("unrelated")
    d = _dependent(base, a.record_id)
    inv = _open(base).invalidate_task(chk_b.governed.task_id, reason="r")
    assert inv.plan.affected == (b.record_id,)
    assert _replayed(base, a.record_id, d, b.record_id) == {
        a.record_id: State.VERIFIED, d: State.VERIFIED,
        b.record_id: State.STALE}


def _known(g, name: str, agent: str, role: AgentRole) -> None:
    g.gov.agents.register(identity(
        agent_id=agent, instance_id=name, kind=PrincipalKind.AGENT,
        roles={role}), by=BOOTSTRAP)


def _promoted(g, rid: str) -> None:
    """By a promoter that the directory knows, and not as a verifier: it has
    no role for one that promotes."""
    _known(g, PROMOTER, PROMOTER, AgentRole.AUDITOR)
    g.authority.transition(
        record_id=rid, dst=State.PROMOTED, actor=PROMOTER,
        role=Role.PROMOTER, policy_id=POLICY_ID,
        evidence={"policy_id": POLICY_ID, "verification_report":
                  g.authority.get(rid).evidence["verification_report"]})


@pytest.mark.parametrize("state", [State.VERIFIED, State.PROMOTED],
                         ids=lambda s: s.value)
def test_a_second_origin_keeps_the_result_standing(world, state):
    """A second governed check of the same bundle produced the same report
    bytes. Invalidating one check leaves the other as the report's origin,
    so the result stands -- and is reported as kept, not silently skipped.
    Withdrawing the report itself takes both. A result that a party
    registered in another role than a verifier's has promoted stands so as
    well (AUD-331)."""
    (a, chk) = world["a"]
    base = _copy(f"second-origin-{state.value}")
    g = _open(base)
    if state is State.PROMOTED:
        _promoted(g, a.record_id)
    run = ModelRun(None, a.bundle_path, a.bundle_sha256, a.bundle_digest,
                   a.record_id, a.submitter, a.worker)
    again = g.check(run, check_id=CHECK,
                    out_dir=f"{WS}/second-origin-{state.value}/chk2")
    assert isinstance(again, CheckRun)
    assert again.report_sha256 == chk.report_sha256
    inv = g.invalidate_task(chk.governed.task_id, reason="r")
    assert inv.plan.affected == () and inv.kept == (a.record_id,)
    assert _replayed(base, a.record_id) == {a.record_id: state}
    inv = _open(base).withdraw_evidence(chk.report_sha256, reason="r")
    assert inv.tasks == (again.governed.task_id,)
    assert _replayed(base, a.record_id) == {a.record_id: State.STALE}


@pytest.mark.parametrize("state", [State.VERIFIED, State.PROMOTED],
                         ids=lambda s: s.value)
@pytest.mark.parametrize("by, stands", [
    ("another-runner", True), (CHECK_WORKER_ID, False),
    ("reviewer-runs", False)],
    ids=["another agent", "who checked it", "another run of who verified it"])
def test_a_second_run_is_asked_whose_it_is(world, by, stands, state):
    """AUD-277, AUD-331. The model was run again and left the same bytes. The
    run that a result was decided on is invalidated, and the other one holds
    the result up only where it could have been decided on that one: run by
    neither the party that checked it nor the one that verified it, under any
    name. A promotion takes the place of no verdict."""
    (a, _) = world["a"]
    base = _copy(f"second-run-{by}-{state.value}")
    g = _open(base)
    if by != CHECK_WORKER_ID:
        _known(g, by, by if stands else g.gov.agents.get(REVIEWER_ID).agent_id,
               AgentRole.EXECUTOR)
    if state is State.PROMOTED:
        _promoted(g, a.record_id)
    again = g.propose(**MODEL, parameters=PARAMS, reuse=False, worker=by,
                      out_dir=f"{WS}/second-run-{by}-{state.value}/again")
    assert again.bundle_sha256 == a.bundle_sha256
    inv = g.invalidate_task(a.governed.task_id, reason="r")
    assert (inv.plan.affected, inv.kept) == (
        ((), (a.record_id,)) if stands else ((a.record_id,), ()))
    assert _replayed(base, a.record_id) == {
        a.record_id: state if stands else State.STALE}


# ---- what was remembered of it (D-2026-171) --------------------------------

def _memory(base: Path):
    from agent_substrate.memory import MemoryStore
    return MemoryStore(EventLog(base / "log.jsonl"),
                       evidence=EvidenceStore(base / "evidence")).load()


def _second_reader_memory(base: Path) -> dict:
    sub = rc.reconstruct_subsystems(EventLog(base / "log.jsonl"))
    assert sub.anomalies == [], sub.anomalies
    return {m: v.get("status") for m, v in sub.memory.items()}


def test_an_invalidated_run_s_note_goes_stale_and_leaves_the_context(world):
    """Every governed task files a note derived from its artefacts, and the
    next run is shown three current notes. Before D-2026-171 the note about
    a withdrawn task stayed ACTIVE and kept reaching the next model as
    current."""
    (a, ac), (b, bc) = world["a"], world["b"]
    base = _copy("memory")
    tasks = {g.memory_id: g.task_id
             for g in (a.governed, ac.governed, b.governed, bc.governed)}
    shown_before = [e.memory_id for e in _memory(base).current()[-3:]]
    # a note the next run WOULD be shown, so the case is not vacuous
    note = next(m for m in shown_before if m in tasks)
    inv = _open(base).invalidate_task(tasks[note],
                                      reason="the solver was wrong")
    assert inv.memories == (note,)
    mem = _memory(base)
    assert mem.get(note).status.value == "STALE"
    others = set(tasks) - {note}
    assert others <= {e.memory_id for e in mem.current()}     # control
    assert _second_reader_memory(base)[note] == "STALE"
    # the next governed run is shown three current notes -- not this one
    nxt = _open(base).propose(**MODEL, parameters={**PARAMS, "n_cells": 48},
                              out_dir=f"{WS}/memory/next-run")
    shown = [i[len("memory-"):] for i in
             _context_items(base, nxt.governed.context_digest)
             if i.startswith("memory-")]
    after = _memory(base)
    assert len(shown) == 3 and note not in shown
    assert all(after.get(m).status.value == "ACTIVE" for m in shown)


def _noted(base: Path, **names) -> None:
    """A note of each of ``names``, derived from the record that it names."""
    mem = _memory(base)
    for note, rid in names.items():
        mem.remember(memory_id=note, author="analyst", derived_from=(rid,),
                     text=f"what {rid} says")


def _statuses(base: Path, *notes) -> dict:
    """Of each note, as the store and the second reader have it."""
    mem, second = _memory(base), _second_reader_memory(base)
    out = {n: mem.get(n).status.value for n in notes}
    assert {n: second[n] for n in notes} == out
    return out


def test_a_note_that_names_a_withdrawn_result_s_record_goes_with_it(world):
    """AUD-384. A note cites what it was derived from, and that may be a
    record as well as its bytes. Only the bytes were withdrawn where a result
    was, and a note on the result, or on one that rests on it, stayed current
    and reached the next model. One on a record that is undecided is about
    nothing that was withdrawn."""
    (a, _), (b, _) = world["a"], world["b"]
    base = _copy("memory-by-record")
    dep = _dependent(base, a.record_id)
    revoked = _dependent(base, a.record_id, rid="derived-revoked")
    g = _open(base)
    g.authority.transition(
        record_id=revoked, dst=State.REVOKED, actor="release-manager",
        role=Role.PROMOTER, evidence={
            "revocation_reason": g.evidence.put(b"no longer held")})
    g.authority.create(record_id="undecided", kind="derived",
                       proposer="analyst", evidence={},
                       depends_on=(a.record_id,))
    _noted(base, on_it=a.record_id, on_the_next=dep, on_revoked=revoked,
           on_undecided="undecided", on_another=b.record_id)
    inv = _open(base).invalidate_task(a.governed.task_id, reason="r")
    assert inv.plan.affected == (a.record_id, dep)
    # its own note, by its bytes, and then those by the records' ids
    assert inv.memories == (a.governed.memory_id, "on_the_next",
                            "on_revoked", "on_it")
    assert _statuses(base, "on_it", "on_the_next", "on_revoked",
                     "on_undecided", "on_another") == {
        "on_it": "STALE", "on_the_next": "STALE", "on_revoked": "STALE",
        "on_undecided": "ACTIVE", "on_another": "ACTIVE"}
    assert _open(base).settle() == ()


def test_a_note_on_a_result_that_is_kept_stays(world):
    (a, chk) = world["a"]
    base = _copy("memory-by-kept-record")
    g = _open(base)
    run = ModelRun(None, a.bundle_path, a.bundle_sha256, a.bundle_digest,
                   a.record_id, a.submitter, a.worker)
    g.check(run, check_id=CHECK, out_dir=f"{WS}/memory-by-kept-record/chk2")
    _noted(base, on_it=a.record_id)
    inv = _open(base).invalidate_task(chk.governed.task_id, reason="r")
    assert inv.kept == (a.record_id,) and "on_it" not in inv.memories
    assert _statuses(base, "on_it") == {"on_it": "ACTIVE"}


def test_a_history_from_before_has_its_notes_by_record_settled(
        world, monkeypatch):
    """One that the build before wrote: the bytes' notes went, and that of
    the record was left."""
    from agent_substrate.memory import MemoryStore
    (a, _) = world["a"]
    base = _copy("memory-by-record-settle")
    _noted(base, on_it=a.record_id)
    was = MemoryStore.invalidate_source
    with monkeypatch.context() as m:
        m.setattr(MemoryStore, "invalidate_source",
                  lambda self, source, **k: () if source == a.record_id
                  else was(self, source, **k))
        _open(base).invalidate_task(a.governed.task_id, reason="r")
    assert _statuses(base, "on_it") == {"on_it": "ACTIVE"}
    (inv,) = _open(base).settle()
    assert (inv.plan.affected, inv.memories) == ((), ("on_it",))
    assert _statuses(base, "on_it") == {"on_it": "STALE"}
    assert _open(base).settle() == ()


def _context_items(base: Path, manifest_digest: str) -> list:
    _, events = EventLog(base / "log.jsonl").read_verified()
    (rec,) = [e.payload["manifest"] for e in events
              if e.action == "context.build"
              and e.payload.get("manifest_digest") == manifest_digest]
    return [i["item_id"] for i in rec["items"]]


def test_a_history_invalidated_before_the_repair_has_its_notes_settled(
        world, monkeypatch):
    """A history written before D-2026-171: the task invalidated and its
    result made STALE, its note left ACTIVE. ``settle`` finishes it, and
    reports that it did though no record moved."""
    from agent_substrate.memory import MemoryStore
    (a, _) = world["a"]
    base = _copy("memory-settle")
    with monkeypatch.context() as m:
        m.setattr(MemoryStore, "invalidate_source",
                  lambda self, *a, **k: ())
        _open(base).invalidate_task(a.governed.task_id, reason="r")
    assert _memory(base).get(a.governed.memory_id).status.value == "ACTIVE"
    (inv,) = _open(base).settle()
    assert inv.plan.affected == () and inv.memories == (
        a.governed.memory_id,)
    assert _memory(base).get(a.governed.memory_id).status.value == "STALE"
    assert _open(base).settle() == ()


def test_bytes_another_task_still_produced_keep_what_was_remembered(world):
    """The report's bytes have a second governed origin, so a note derived
    only from them keeps it, as the result citing them is kept."""
    (a, chk) = world["a"]
    base = _copy("memory-second-origin")
    g = _open(base)
    run = ModelRun(None, a.bundle_path, a.bundle_sha256, a.bundle_digest,
                   a.record_id, a.submitter, a.worker)
    again = g.check(run, check_id=CHECK,
                    out_dir=f"{WS}/memory-second-origin/chk2")
    assert again.report_sha256 == chk.report_sha256
    sha = chk.report_sha256
    g.gov.memory.remember(memory_id="report-note", author="analyst",
                          derived_from=(sha,),
                          text="the check's report says the run converged")
    inv = _open(base).invalidate_task(chk.governed.task_id, reason="r")
    assert "report-note" not in inv.memories
    assert _memory(base).get("report-note").status.value == "ACTIVE"
    # withdrawing the bytes themselves takes it
    inv = _open(base).withdraw_evidence(sha, reason="the report was wrong")
    assert "report-note" in inv.memories
    assert _memory(base).get("report-note").status.value == "STALE"


# ---- records that cannot go stale -------------------------------------------

def test_revoked_and_rejected_results_are_left_as_they_are(world):
    """No edge leads from REVOKED or REJECTED to STALE, so they are
    reported as reached and skipped -- never moved, never an error that
    stops the rest of the cascade. The plan says so before it is carried
    out, where a move that was refused would be named the same way."""
    (a, chk) = world["a"]
    base = _copy("terminal")
    g = _open(base)
    reason = g.evidence.put(b'{"why": "withdrawn by hand"}')
    g.authority.transition(record_id=a.record_id, dst=State.REVOKED,
                           actor=PROMOTER, role=Role.PROMOTER,
                           evidence={"revocation_reason": reason})
    g.authority.create(record_id="rejected-1",
                       kind=result_rules.KIND, proposer=SUBMITTER_ID,
                       evidence={"result_bundle": a.bundle_sha256})
    g.authority.transition(record_id="rejected-1", dst=State.UNDER_REVIEW,
                           actor=REVIEWER_ID, role=Role.VERIFIER)
    g.authority.transition(record_id="rejected-1", dst=State.REJECTED,
                           actor=REVIEWER_ID, role=Role.VERIFIER,
                           evidence={"rejection_reason": reason})
    kept = {a.record_id: "REVOKED", "rejected-1": "REJECTED"}
    plan = plan_from(g.authority.all_records(), tuple(kept), origin="task:t")
    assert plan.affected == () and plan.skipped == kept
    inv = _open(base).invalidate_task(a.governed.task_id, reason="r")
    assert inv.plan.affected == ()
    assert inv.plan.skipped == kept
    assert _replayed(base, a.record_id, "rejected-1") == {
        a.record_id: State.REVOKED, "rejected-1": State.REJECTED}


def test_a_task_not_standing_verified_cannot_be_invalidated(world):
    (a, chk) = world["a"]
    base = _copy("twice")
    _open(base).invalidate_task(chk.governed.task_id, reason="r")
    head = (base / "log.jsonl").read_bytes()
    with pytest.raises(TaskTransitionError):
        _open(base).invalidate_task(chk.governed.task_id, reason="again")
    with pytest.raises(ValueError, match="states what changed"):
        _open(base).invalidate_task(a.governed.task_id, reason="")
    with pytest.raises(ValueError, match="states what changed"):
        _open(base).gov.invalidate(a.governed.task_id, reason="")
    assert (base / "log.jsonl").read_bytes() == head


# ---- after: not reused, not re-admitted, not rewritten ----------------------

def test_a_stale_result_is_not_reused_and_not_readmitted(world):
    (a, chk) = world["a"]
    base = _copy("after")
    g0 = _open(base)
    ident = g0.authority.get(a.record_id).evidence["run_identity"]
    assert a.record_id in g0.reusable(ident)                  # control
    g0.invalidate_task(a.governed.task_id, reason="r")
    g = _open(base)
    assert a.record_id not in g.reusable(ident)
    # I3: STALE returns only through re-verification. The report the result
    # went stale with is not one (AUD-004) ...
    g.authority.transition(record_id=a.record_id, dst=State.UNDER_REVIEW,
                           actor=REVIEWER_ID, role=Role.VERIFIER)
    with pytest.raises(TransitionError, match="requires fresh evidence"):
        g.authority.transition(
            record_id=a.record_id, dst=State.VERIFIED, actor=REVIEWER_ID,
            role=Role.VERIFIER,
            evidence={"verification_report": chk.report_sha256})
    # ... nor is the same check run again: it produces the same bytes, so
    # it is the same verification, and says nothing about what changed.
    again = g.check(a, check_id=CHECK, out_dir=f"{WS}/after/a-recheck")
    assert again.report_sha256 == chk.report_sha256
    with pytest.raises(TransitionError, match="requires fresh evidence"):
        g.authority.transition(
            record_id=a.record_id, dst=State.VERIFIED, actor=REVIEWER_ID,
            role=Role.VERIFIER,
            evidence={"verification_report": again.report_sha256})
    # And admission asks the origin again, at its own position, where the
    # run is INVALIDATED: shown on a record citing that run's bundle, for
    # which the report is new.
    carried = g.authority.get(a.record_id).evidence
    g.authority.create(record_id="cites-the-withdrawn-run",
                       kind=result_rules.KIND, proposer=SUBMITTER_ID,
                       evidence={k: v for k, v in carried.items()
                                 if k != "verification_report"})
    g.authority.transition(record_id="cites-the-withdrawn-run",
                           dst=State.UNDER_REVIEW, actor=REVIEWER_ID,
                           role=Role.VERIFIER)
    with pytest.raises(TransitionError,
                       match="not an artefact of any VERIFIED governed "
                             "model run"):
        g.authority.transition(
            record_id="cites-the-withdrawn-run", dst=State.VERIFIED,
            actor=REVIEWER_ID, role=Role.VERIFIER,
            evidence={"verification_report": chk.report_sha256})


def test_nothing_already_written_changes(world):
    """The admission stays in the history, where it stands; the staleness
    is appended after it, and replay walks both."""
    (a, chk) = world["a"]
    base = _copy("prefix")
    before = (base / "log.jsonl").read_bytes()
    admitted = _open(base).authority.get(a.record_id).updated_seq
    _open(base).invalidate_task(chk.governed.task_id, reason="r")
    after = (base / "log.jsonl").read_bytes()
    assert after.startswith(before) and len(after) > len(before)
    recon = rc.reconstruct(EventLog(base / "log.jsonl"),
                           evidence=EvidenceStore(base / "evidence"))
    history = recon.records[a.record_id]["history"]
    assert history[-2:][0] == (admitted, "VERIFIED")
    assert history[-1][1] == "STALE" and history[-1][0] > admitted


# ---- an invalidation not followed through -----------------------------------

def test_a_dependent_verified_again_meanwhile_is_settled(world):
    """AUD-213. Admission asks a scientific result about its own run and
    check (above) and nothing asks what a record depends on, so one that
    went STALE with the result it rests on can be verified again while the
    origin is still withdrawn. That is the adversary Invalidation.tla gives
    its model, and the next ``settle`` is the answer to it."""
    (a, _) = world["a"]
    base = _copy("reverified")
    dep = _dependent(base, a.record_id)
    _open(base).invalidate_task(a.governed.task_id, reason="r")
    both = {a.record_id: State.STALE, dep: State.STALE}
    assert _replayed(base, a.record_id, dep) == both
    g = _open(base)
    g.authority.transition(record_id=dep, dst=State.UNDER_REVIEW,
                           actor=REVIEWER_ID, role=Role.VERIFIER)
    g.authority.transition(
        record_id=dep, dst=State.VERIFIED, actor=REVIEWER_ID,
        role=Role.VERIFIER, evidence={"verification_report": g.evidence.put(
            b"looked at again, on the same withdrawn result")})
    assert _replayed(base, a.record_id, dep) == {**both, dep: State.VERIFIED}
    (inv,) = _open(base).settle()
    assert inv.plan.affected == (dep,)
    assert _replayed(base, a.record_id, dep) == both


def test_what_came_to_rest_on_a_withdrawn_run_meanwhile_goes_with_it(world):
    """AUD-280, where the origin is a task and not a record: its plan is made
    again from the same results until it has nothing to add."""
    (a, _) = world["a"]
    base = _copy("meanwhile")
    d1 = _dependent(base, a.record_id)
    g = _open(base)
    was, late = g.authority.transition, []

    def transition(**kw):
        if not late:
            late.append(_dependent(base, a.record_id, rid="derived-late"))
            _open(base).authority.transition(
                record_id=d1, dst=State.REVOKED, actor="release-manager",
                role=Role.PROMOTER, evidence={
                    "revocation_reason": g.evidence.put(b"no longer held")})
        return was(**kw)
    g.authority.transition = transition
    inv = g.invalidate_task(a.governed.task_id, reason="r")
    assert inv.plan.affected == (a.record_id, *late)
    assert inv.plan.skipped == {d1: "REVOKED"}
    assert _replayed(base, a.record_id, d1, *late) == {
        a.record_id: State.STALE, d1: State.REVOKED,
        "derived-late": State.STALE}


def test_an_interrupted_invalidation_is_settled(world):
    """The task's move and the STALE records are separate appends. A writer
    that stopped between them -- here, a SYSTEM move written straight to the
    log -- leaves the result VERIFIED on a dead origin; ``settle`` finishes
    it, citing the task, and settling again changes nothing."""
    (a, chk), (b, _) = world["a"], world["b"]
    base = _copy("interrupted")
    EventLog(base / "log.jsonl").append(
        actor="system", action="task.transition",
        target=chk.governed.task_id,
        payload={"task_id": chk.governed.task_id, "src": "VERIFIED",
                 "dst": "INVALIDATED", "role": "SYSTEM",
                 "note": "moved, and then the writer stopped"})
    assert _replayed(base, a.record_id) == {a.record_id: State.VERIFIED}
    (inv,) = _open(base).settle()
    assert inv.origin == f"task:{chk.governed.task_id}"
    assert inv.plan.affected == (a.record_id,)
    assert _replayed(base, a.record_id, b.record_id) == {
        a.record_id: State.STALE, b.record_id: State.VERIFIED}
    # the check's note is carried too (D-2026-171)
    assert inv.memories == (chk.governed.memory_id,)
    assert _memory(base).get(chk.governed.memory_id).status.value == "STALE"
    head = (base / "log.jsonl").read_bytes()
    assert _open(base).settle() == ()
    assert (base / "log.jsonl").read_bytes() == head
