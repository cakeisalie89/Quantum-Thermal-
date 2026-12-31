"""What a capture is, who the second reader asks about each record, and the
rules it had stated more widely than the primaries (AUD-062 to AUD-067).

AUD-062. An admission asks for a report captured by a governed verification
task before its verdict. Both readers took any ``task.evidence`` record
naming the task as a capture, from anyone, at any time before the verdict:
one record by another principal made a report no check produced read as
the check's, and the store admitted a result on it. A capture is the
runner's, made while the task executes.

AUD-329. And it is of what the run left. The runner sweeps the directory a
tool writes in, so its capture holds whatever lay there; and one it made in an
attempt that ended with its supervisor stood on the verdict of the next.
Both readers admitted a bundle that no verified run had made. What a task
produced is what the run it was completed on left, by that run's own record.

AUD-063. Given an authenticator, the second reader refused the records whose
writers it does not attest, and decided admissions on a task replay, and
research proofs on a subsystem replay, that read the history without one.

AUD-064. The directory admits a HUMAN by the bootstrap or by an active human;
the second reader also took one admitted by a name the log never admitted,
or by a retired human, and that human's answer to an escalation.

AUD-065. A transition naming a starting state the replay does not have is
refused by the store and the task projection; the second reader judged it
from the state it had and applied it.

AUD-066. The store counts a policy version that is an integer; the second
reader counted any, and a bound promotion stood on a policy the store says
was never published.

AUD-067. An allowed read under a delegated capability whose ancestor was
revoked is one the read path refuses; the second reader asked only of the
capability the read cited.

AUD-277. An agent registered twice ran the model as one party and its check
as another; what a result is admitted on is asked of agents.

AUD-331. A verdict is a second party's. The gate asks the directory for a
verifier that is registered to be one, has not left, and is no run of the
agent whose work it judges. Every replay compared two names.

AUD-101. The store takes a move's policy and stale reason from its payload
wherever the payload has the key; the second reader kept the record's own
unless the payload named one. A record picked up again after STALE read as
stale here, and compare() did not diff the field; past the gate, a
promotion the store refuses for naming no policy (I5) was PROMOTED and
canonical here, with nothing reported.
"""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate import agents as A  # noqa: E402
from agent_substrate import capability as C  # noqa: E402
from agent_substrate import governed_tasks  # noqa: E402
from agent_substrate import principals as pr  # noqa: E402
from agent_substrate import reconstruct as rc  # noqa: E402
from agent_substrate.audit import AuditIndex  # noqa: E402
from agent_substrate.authority import Role, State  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.governed_model import (  # noqa: E402
    VERIFIER_TOOLS, GovernedModelRuns, GovernedOrigins, ModelRunRefused,
)
from agent_substrate.governed_tasks import (  # noqa: E402
    CAPTURER, SUBMITTER_ID, VERIFIER_ID, WORKER_ID, GovernedTasks,
)
from agent_substrate.policy import Effect, document, rule  # noqa: E402
from agent_substrate.separate_verify import (  # noqa: E402
    SeparateVerification,
)
from agent_substrate.store import AuthorityStore, StoreError  # noqa: E402
from agent_substrate.tasks import TaskTransitionError  # noqa: E402
from test_task_execution_phase import run_record  # noqa: E402

sys.path.insert(0, str(ROOT / "tests"))
from governed_case import CHECK, MODEL, PARAMS  # noqa: E402

DIG = "d" * 64


# ============================================= a history written by hand
# A scientific result admitted under admission/1 on a governed run and a
# governed check, every record signed unless a test says otherwise. The
# second reader is asked of it, and of who made what the store's own rule.

class _Store(dict):
    def put(self, doc) -> str:
        b = json.dumps(doc, sort_keys=True).encode()
        sha = hashlib.sha256(b).hexdigest()
        self[sha] = b
        return sha


IMPL, VIMPL, D0 = "a" * 64, "b" * 64, "c" * 64
_BUNDLE = {"artifacts": [], "convergence": {}, "environment_digest": D0,
           "implementation_digest": IMPL,
           "invariants": [{"name": "energy", "holds": True}],
           "model_id": "thermal.slab_transient", "model_version": "1",
           "observation_kind": "SIMULATION_RESULT", "outputs": [],
           "parameter_digest": D0, "parameters": {}, "provenance": {},
           "schema_version": "1", "seeds": [], "solver_config": {},
           "warnings": []}


def _report(**over) -> dict:
    r = {"check_id": "chk", "check_type": "INDEPENDENT_IMPLEMENTATION",
         "criterion": "agree", "criterion_derivation": "stated",
         "establishes": "INDEPENDENT_NUMERICAL_AGREEMENT", "evidence": [],
         "independence": "SEPARATE_CODE", "limitations": [], "measured": {},
         "observations": [], "producer_implementation_digest": IMPL,
         "shared_components": [], "status": "PASS",
         "subject_digest": rc._sci_json_digest(_BUNDLE),
         "subject_model": "thermal.slab_transient", "threshold": 0.1,
         "verifier_id": "checker", "verifier_implementation_digest": VIMPL}
    r.update(over)
    return r


_NAMES = ("submitter", "scheduler", "checker", "runner", "verifier2",
          CAPTURER, "proposer", "reviewer", "mallory", "promoter")
_WHO = {n: pr.test_identity(n) for n in _NAMES}
_KEYS = pr.KeyRegistry([s.registered() for s in _WHO.values()],
                       allow_test_keys=True)


class _World:
    def __init__(self, tmp: Path):
        self.ev = _Store()
        self.bundle = self.ev.put(_BUNDLE)
        self.report = self.ev.put(_report())
        self.fake = self.ev.put(_report(limitations=["none"]))
        self.log = EventLog(tmp / "log.jsonl")
        self.att = pr.Attestations(tmp / "log.attestations.jsonl")

    def put(self, actor, action, target, payload, signed=True):
        if signed:
            return pr.signed_append(self.log, self.att, _WHO[actor],
                                    registry=_KEYS, action=action,
                                    target=target, payload=payload)
        return self.log.append(actor=actor, action=action, target=target,
                               payload=payload)

    def move(self, actor, tid, src, dst, role, signed=True, **extra):
        self.put(actor, "task.transition", tid,
                 {"task_id": tid, "src": src, "dst": dst, "role": role,
                  **extra}, signed=signed)

    def attempt(self, tid, tool, executor, captured, left, ended="COMPLETED",
                while_executing=None, k="", too_soon=None):
        """Taken from the queue, run, and swept: the lease, and the run."""
        n = self.log.verify().head_seq + 1
        lease = {"lease_id": f"L-{tid}{k}", "holder": executor,
                 "granted_seq": n, "expires_after_seq": n + 1000}
        self.move("scheduler", tid, "QUEUED", "LEASED", "SCHEDULER",
                  lease=lease)
        self.move(executor, tid, "LEASED", "EXECUTING", "WORKER",
                  lease_id=lease["lease_id"])
        if too_soon:
            self.put(CAPTURER, "task.evidence", tid,
                     {"task_id": tid, "artifacts": {f"{tid}/old": too_soon}})
        ran = run_record(tid, tool, ended, output_digests={
            f"out{i}": sha for i, sha in enumerate(left)})
        self.put(executor, "task.execution", tid, ran)
        if while_executing:
            while_executing(self, tid)
        self.put(CAPTURER, "task.evidence", tid,
                 {"task_id": tid, "artifacts": {f"{tid}/out{k}": captured}})
        return lease, ran

    def task(self, tid, tool, executor, captured, *, verdict_signed=True,
             while_completed=None, while_executing=None, ended="COMPLETED",
             ran_tool=None, left=None, before=None, too_soon=None,
             verdict="VERIFIED"):
        """``left``: what the run's own record says it left, when that is not
        what was captured. ``before``: what an attempt before it left, which
        its supervisor swept and did not live to complete. ``too_soon``: what
        the runner captures in this attempt with no run of it recorded."""
        self.put("submitter", "task.create", tid,
                 {"task_id": tid, "tool_id": tool, "submitter": "submitter",
                  "inputs_digest": D0, "depends_on": []})
        self.move("scheduler", tid, "CREATED", "VALIDATED", "SCHEDULER")
        self.move("scheduler", tid, "VALIDATED", "QUEUED", "SCHEDULER")
        if before:
            self.attempt(tid, tool, executor, before, (before,), k="-0")
            self.move("scheduler", tid, "EXECUTING", "QUEUED", "SCHEDULER")
        lease, ran = self.attempt(
            tid, ran_tool or tool, executor, captured,
            left or (captured,), ended, while_executing, too_soon=too_soon)
        self.move(executor, tid, "EXECUTING", "COMPLETED", "WORKER",
                  lease_id=lease["lease_id"],
                  result_digest=ran["result_digest"])
        if while_completed:
            while_completed(self, tid)
        self.move("verifier2", tid, "COMPLETED", verdict, "VERIFIER",
                  signed=verdict_signed)

    def told(self, *steps):
        """What the directory is told: a name, the agent it is a run of and
        its role, or that somebody has left."""
        for name, *said in steps:
            if said == ["left"]:
                self.put(CAPTURER, "agent.retire", name,
                         {"instance_id": name, "reason": "gone"})
                continue
            agent, role = said
            self.put(CAPTURER, "agent.register", name, {"identity": A.identity(
                agent_id=agent, instance_id=name, roles={A.AgentRole(role)},
                kind=A.PrincipalKind.AGENT, registered_by=CAPTURER).body()})
        return self

    def proposed(self):
        self.put("proposer", "record.create", "sr",
                 {"record_id": "sr", "kind": "scientific_result",
                  "proposer": "proposer",
                  "evidence": {"result_bundle": self.bundle},
                  "depends_on": [], "policy_id": None})
        return self

    def decided(self, report, by="reviewer", proposed=False, taken_by=None):
        """Taken up, and VERIFIED, by ``by``; or taken up by another."""
        base = {"record_id": "sr", "policy_id": None, "stale_reason": None,
                "edge_reason": "x", "idempotency_key": None}
        if not proposed:
            self.proposed()
        self.put(taken_by or by, "record.transition", "sr",
                 {**base, "src": "PROPOSED", "dst": "UNDER_REVIEW",
                  "role": "VERIFIER", "evidence": {}})
        self.put(by, "record.transition", "sr",
                 {**base, "src": "UNDER_REVIEW", "dst": "VERIFIED",
                  "role": "VERIFIER",
                  "evidence": {"verification_report": report},
                  "admission_policy": "scientific_result.admission/1"})
        return self

    def promoted(self, report, by="promoter"):
        self.put(by, "record.transition", "sr",
                 {"record_id": "sr", "src": "VERIFIED", "dst": "PROMOTED",
                  "role": "PROMOTER", "policy_id": "p", "stale_reason": None,
                  "edge_reason": "x", "idempotency_key": None,
                  "evidence": {"verification_report": report,
                               "policy_id": "p"},
                  "admission_policy": "scientific_result.admission/1"})
        return self

    def origins(self, report, bundle=None, actor="reviewer",
                before_seq=None, verified_by=None):
        """What the store's rule finds wrong with where the evidence came
        from, asked of the production reader over a copy of this history."""
        d = self.log.path.parent / "asked"
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir()
        for p in self.log.path.parent.glob("log.jsonl*"):
            if p.is_file():
                shutil.copy(p, d / p.name)
        gov = GovernedTasks(root=ROOT, log=EventLog(d / "log.jsonl"),
                            evidence=EvidenceStore(d / "evidence"))
        return GovernedOrigins(gov).problems(
            report_sha=report, bundle_sha=bundle or self.bundle,
            proposer="proposer", actor=actor, before_seq=before_seq,
            verified_by=verified_by)

    def second(self, authenticated=False):
        auth = pr.Authenticator(self.att, _KEYS) if authenticated else None
        return rc.reconstruct(EventLog(self.log.path), evidence=self.ev,
                              authenticator=auth)


_MODEL, _CHECK = "model.thermal.slab_transient.run", "model.independent_check"


def _world(tmp_path, left_too=False, **chk) -> _World:
    """``left_too``: the check's run says that it left the other report."""
    w = _World(tmp_path)
    w.task("run", "model.thermal.slab_transient.run", "runner", w.bundle)
    if left_too:
        chk["left"] = (w.report, w.fake)
    w.task("chk", "model.independent_check", "checker", w.report, **chk)
    return w


def _admission(r) -> tuple:
    rec = r.records.get("sr") or {}
    return rec.get("state"), rec.get("admission")


def test_the_history_written_by_hand_is_admitted_as_written(tmp_path):
    """The control the forgeries below differ from."""
    w = _world(tmp_path)
    w.decided(w.report)
    assert _admission(w.second()) == ("VERIFIED", "ADMITTED")
    assert _admission(w.second(authenticated=True)) == (
        "VERIFIED", "ADMITTED")


# --------------------------- AUD-321: a completion is of a run that completed
@pytest.mark.parametrize("over", [{"ended": "FAILED"},
                                  {"ended": "TIMED_OUT"},
                                  {"ran_tool": "stage10.emit_artifact"}],
                         ids=lambda o: next(iter(o.values())))
@pytest.mark.parametrize("which", ["run", "chk"])
def test_a_result_is_not_admitted_on_a_run_that_did_not_complete(
        tmp_path, which, over):
    """What a completion cited nobody looked at: a result was admitted on a
    run of the model, or on a check, that its own record says had failed."""
    w = _World(tmp_path)
    w.task("run", _MODEL, "runner", w.bundle,
           **(over if which == "run" else {}))
    w.task("chk", _CHECK, "checker", w.report,
           **(over if which == "chk" else {}))
    w.decided(w.report)
    r = w.second()
    assert _admission(r) == ("UNDER_REVIEW", None), r.unauthorized
    t = rc.reconstruct_tasks(EventLog(w.log.path))
    assert t.verified_ids() == (("chk",) if which == "run" else ("run",))
    with pytest.raises(TaskTransitionError):
        w.origins(w.report)


# ---------------------------------- AUD-277, AUD-331: who is another party
def _here(tmp_path, *told) -> _World:
    """The history of :func:`_world`, once the directory was told who is
    who."""
    w = _World(tmp_path).told(*told)
    w.task("run", _MODEL, "runner", w.bundle)
    w.task("chk", _CHECK, "checker", w.report)
    return w


def _not_admitted(w, state="UNDER_REVIEW") -> str:
    """Why the second reader does not admit the result."""
    r = w.second()
    assert _admission(r) == (state, None if state == "UNDER_REVIEW"
                             else "ADMITTED"), r.unauthorized
    (why,) = r.unauthorized
    return why


#: the parties of the history, each a run of its own agent
_EACH = {"proposer": ("one", "PROPOSER"), "runner": ("two", "EXECUTOR"),
         "checker": ("three", "EXECUTOR"), "reviewer": ("four", "VERIFIER"),
         "promoter": ("five", "AUDITOR")}


def _all(**but) -> list:
    return [(name, *said) for name, said in {**_EACH, **but}.items()]


@pytest.mark.parametrize("twin", ["proposer", "runner", "reviewer"])
def test_a_check_is_another_agents_than_the_work(tmp_path, twin):
    """AUD-277. An agent registered twice ran the model as one party and its
    check as another, and both readers admitted the result: they compared
    the names of the instances."""
    w = _here(tmp_path, *_all(checker=(_EACH[twin][0], "EXECUTOR")))
    w.decided(w.report)
    (why,) = w.origins(w.report)
    assert "or by another run of the agent of one of them" in why
    assert "and by no other run of an agent of theirs" in _not_admitted(w)


@pytest.mark.parametrize("told", [(), [("runner", "one", "EXECUTOR")],
                                  _all()],
                         ids=["nobody", "the runner alone", "everybody"])
def test_a_result_of_four_agents_is_admitted(tmp_path, told):
    """CONTROL. Whoever is registered nowhere is taken for itself."""
    w = _here(tmp_path, *told)
    w.decided(w.report)
    assert w.origins(w.report) == []
    r = w.second()
    assert _admission(r) == ("VERIFIED", "ADMITTED"), r.unauthorized
    assert AuditIndex.from_log(w.log).explain_record("sr").gaps == ()


@pytest.mark.parametrize("told, by, why, said", [
    (_all(reviewer=("one", "VERIFIER")), "reviewer", "run of agent 'one'", 1),
    (_all(reviewer=("two", "VERIFIER")), "reviewer", "run of agent 'two'", 0),
    ([], "runner", "whose own work it is", 0),
    (_all(reviewer=("four", "AUDITOR")), "reviewer", "not to verify", 1),
    ([*_all(), ("reviewer", "left")], "reviewer", "who had left at seq", 1),
], ids=["another run of the proposer's agent", "another run of the runner's",
        "whoever ran the model", "registered otherwise", "had left"])
def test_a_result_is_verified_by_a_second_party(tmp_path, told, by, why,
                                                said):
    """AUD-331. Whoever gives the verdict on a result has neither proposed it
    nor run it, under any name, and is a verifier that is still here."""
    w = _here(tmp_path, *told)
    w.decided(w.report, by=by, taken_by="verifier2")
    at = w.log.verify().head_seq
    (live,) = w.origins(w.report, actor=by, before_seq=at)
    assert f"it is decided by {by!r}, " in live and why in live
    second = _not_admitted(w)
    # what is asked of a record of any kind is asked first (AUD-341), and it
    # is all that the auditor asks
    asked = "UNDER_REVIEW -> VERIFIED" if said else "it is decided"
    assert f"{asked} by {by!r}, " in second and why in second
    gaps = AuditIndex.from_log(w.log).explain_record("sr").gaps
    assert len(gaps) == said and all(
        f"UNDER_REVIEW -> VERIFIED by {by!r}, " in g for g in gaps), gaps


@pytest.mark.parametrize("before, after, now", [
    ([("reviewer", "four", "VERIFIER")], [("reviewer", "left")], None),
    ([("reviewer", "four", "VERIFIER")], [("runner", "four", "EXECUTOR")],
     "another run of agent 'four'"),
    ([], [("reviewer", "four", "AUDITOR")], "not to verify"),
], ids=["who gave it has left", "the runner was another run of its agent",
        "who gave it does something else"])
def test_what_the_directory_is_told_later_leaves_a_result(
        tmp_path, before, after, now):
    """What a verdict is asked, it is asked as the directory stood there.
    Asked as it stands now, that its judge has left takes nothing from it."""
    w = _here(tmp_path, *before)
    w.decided(w.report)
    at = w.log.verify().head_seq
    w.told(*after)
    assert w.origins(w.report, before_seq=at) == []
    r = w.second()
    assert _admission(r) == ("VERIFIED", "ADMITTED"), r.unauthorized
    assert AuditIndex.from_log(w.log).explain_record("sr").gaps == ()
    found = w.origins(w.report)
    assert found == [] if now is None else \
        len(found) == 1 and now in found[0], found


@pytest.mark.parametrize("before, after, why", [
    ([("reviewer", "one", "VERIFIER"), ("reviewer", "four", "VERIFIER")], [],
     "run of agent 'one'"),
    ([("reviewer", "four", "VERIFIER"), ("reviewer", "left")],
     [("reviewer", "left")], "who had left at seq "),
], ids=["registered twice", "left twice"])
def test_the_first_that_the_directory_is_told_counts(tmp_path, before, after,
                                                     why):
    """A second registration of one instance, and a second retirement, are
    records that the directory refuses, and with them the whole history. To
    the readers that go on past one, neither gives the party another agent
    or has it here until then."""
    w = _here(tmp_path, *_all(reviewer=before[0][1:]), *before[1:])
    w.decided(w.report, taken_by="verifier2")
    w.told(*after)
    with pytest.raises(A.IdentityError):
        w.origins(w.report)
    assert why in _not_admitted(w)
    (gap,) = AuditIndex.from_log(w.log).explain_record("sr").gaps
    assert why in gap


@pytest.mark.parametrize("by", ["reviewer", "runner"])
def test_a_second_verdict_is_a_verdict_as_the_first_was(tmp_path, by):
    """A result gone stale is checked again and verified again. Whoever ran
    the model gives this verdict no more than the first, though another gave
    that one."""
    w = _here(tmp_path)
    w.decided(w.report)
    base = {"record_id": "sr", "policy_id": None, "stale_reason": None,
            "edge_reason": "x", "idempotency_key": None}
    w.put(CAPTURER, "record.transition", "sr", {
        **base, "src": "VERIFIED", "dst": "STALE", "role": "SYSTEM",
        "evidence": {"invalidated_by": DIG}, "stale_reason": "it moved"})
    w.put("reviewer", "record.transition", "sr", {
        **base, "src": "STALE", "dst": "UNDER_REVIEW", "role": "VERIFIER",
        "evidence": {}})
    w.task("again", _CHECK, "checker", w.fake)
    w.put(by, "record.transition", "sr", {
        **base, "src": "UNDER_REVIEW", "dst": "VERIFIED", "role": "VERIFIER",
        "evidence": {"verification_report": w.fake},
        "admission_policy": "scientific_result.admission/1"})
    r = w.second()
    if by == "reviewer":
        assert _admission(r) == ("VERIFIED", "ADMITTED"), r.unauthorized
        return
    assert _admission(r)[0] == "UNDER_REVIEW"
    (why,) = r.unauthorized
    assert "it is decided by 'runner', whose own work it is" in why


@pytest.mark.parametrize("told, by, why", [
    (_all(), "promoter", None),
    (_all(promoter=("one", "VERIFIER")), "promoter", "run of agent 'one'"),
    ([*_all(), ("promoter", "left")], "promoter", "who had left at seq"),
], ids=["another agent", "another run of the proposer's agent", "had left"])
def test_a_result_is_promoted_by_another_than_its_proposer(
        tmp_path, told, by, why):
    """Whoever promotes is asked the same of the proposer, and not what it is
    registered to do: the directory has no role for it."""
    w = _here(tmp_path, *told)
    w.decided(w.report).promoted(w.report, by=by)
    at = w.log.verify().head_seq
    live = w.origins(w.report, actor=by, before_seq=at,
                     verified_by="reviewer")
    gaps = AuditIndex.from_log(w.log).explain_record("sr").gaps
    if why is None:
        assert live == [] and gaps == ()
        assert _admission(w.second()) == ("PROMOTED", "ADMITTED")
        return
    assert len(live) == 1 and why in live[0], live
    assert why in _not_admitted(w, "VERIFIED")
    assert len(gaps) == 1 and why in gaps[0], gaps


@pytest.mark.parametrize("which", ["run", "chk"])
@pytest.mark.parametrize("agent, takes", [("six", True), ("four", False)],
                         ids=["another agent", "another run of who verified"])
def test_a_promotion_stands_on_the_verdict_before_it(tmp_path, which, agent,
                                                     takes):
    """AUD-331. A promotion takes the place of no verdict. The run, or the
    check, that a verdict was given on is withdrawn, and one made again by
    another run of the agent that gave the verdict held the result up once
    it was promoted: only the promoter was asked about."""
    w = _here(tmp_path, *_all(), ("mallory", agent, "EXECUTOR"))
    w.decided(w.report)
    w.move(CAPTURER, which, "VERIFIED", "INVALIDATED", "SYSTEM")
    w.task("again", _MODEL if which == "run" else _CHECK, "mallory",
           w.bundle if which == "run" else w.report)
    w.promoted(w.report)
    live = w.origins(w.report, actor="promoter", verified_by="reviewer",
                     before_seq=w.log.verify().head_seq)
    if takes:
        assert live == []
        assert _admission(w.second()) == ("PROMOTED", "ADMITTED")
        return
    why = _not_admitted(w, "VERIFIED")
    if which == "run":
        assert live == ["it was verified by 'reviewer', and the run it rests "
                        "on is that party's, or another run of its agent's"]
        assert "it was verified by 'reviewer', whose own run, or" in why
    else:
        assert len(live) == 1 and "or by another run of the agent" in live[0]
        assert "and by no other run of an agent of theirs" in why


# ------------------------------------------ AUD-062: what a capture is
def _launder(actor):
    def go(w, tid):
        w.put(actor, "task.evidence", tid,
              {"task_id": tid, "artifacts": {"x/report.json": w.fake}})
    return go


@pytest.mark.parametrize("when, actor", [
    ("while_completed", "mallory"),       # another principal, before the verdict
    ("while_executing", "mallory"),       # another principal, while it runs
    ("while_completed", CAPTURER),        # the runner's name, after the run
])
def test_a_report_attached_by_anyone_but_the_runner_is_no_capture(
        tmp_path, when, actor):
    # its run says that it left the other report too: whose capture that is,
    # and when it was made, is all that is wrong
    w = _world(tmp_path, left_too=True, **{when: _launder(actor)})
    w.decided(w.fake)
    (why,) = w.origins(w.fake)
    assert "not an artefact of any VERIFIED governed verification" in why
    for authenticated in (False, True):
        r = w.second(authenticated)
        assert _admission(r) == ("UNDER_REVIEW", None), r.unauthorized
        assert any("captured by no governed verification" in u
                   for u in r.unauthorized), r.unauthorized
    t = rc.reconstruct_tasks(EventLog(w.log.path))
    assert [d for _, d in t.tasks["chk"]["captured"]] == [w.report]
    assert any("recorded by the runner" in u for u in t.unauthorized)


def test_the_runners_capture_of_what_the_run_left_still_counts(tmp_path):
    w = _world(tmp_path, left_too=True, while_executing=_launder(CAPTURER))
    w.decided(w.fake)
    assert _admission(w.second()) == ("VERIFIED", "ADMITTED")


# ------------------------- AUD-329: what a task produced is what its run left
@pytest.mark.parametrize("which", ["run", "chk"])
@pytest.mark.parametrize("how", [
    "it lay where the run left its own",
    "an attempt before it left it, and it lay there still",
    "it was swept before the run",
    "an attempt before it left it, and it was swept before the run"])
def test_what_the_run_did_not_leave_is_not_what_its_task_produced(
        tmp_path, which, how):
    """The runner captures every file in the directory a tool writes in. A
    bundle that lay there before the run was admitted on the verdict of a run
    that had not made it; and so was one changed before the sweep, in an
    attempt that ended with its supervisor, once an honest attempt after it
    had been verified."""
    w = _World(tmp_path)
    other = {**_BUNDLE, "warnings": ["none that matter"]}
    fake = w.fake if which == "chk" else w.ev.put(other)

    def swept(w, tid):
        w.put(CAPTURER, "task.evidence", tid,
              {"task_id": tid, "artifacts": {f"{tid}/other": fake}})

    said = {"it lay where the run left its own": {"while_executing": swept},
            "an attempt before it left it, and it lay there still":
            {"before": fake, "while_executing": swept},
            "it was swept before the run": {"too_soon": fake},
            "an attempt before it left it, and it was swept before the run":
            {"before": fake, "too_soon": fake}}[how]
    w.task("run", _MODEL, "runner", w.bundle,
           **(said if which == "run" else {}))
    report = w.report
    if which == "run":
        report = w.ev.put(_report(subject_digest=rc._sci_json_digest(other)))
    w.task("chk", _CHECK, "checker", report,
           **(said if which == "chk" else {}))
    genuine = w.bundle
    if which == "run":
        w.bundle = fake
    cited = fake if which == "chk" else report
    w.decided(cited)
    (why,) = w.origins(cited)
    assert "not an artefact of any VERIFIED governed " + (
        "verification" if which == "chk" else "model run") in why
    assert w.origins(report, genuine) == []
    r = w.second()
    assert _admission(r) == ("UNDER_REVIEW", None), r.unauthorized
    assert any(("captured by no governed verification" if which == "chk"
                else "captured by no governed model run") in u
               for u in r.unauthorized), r.unauthorized
    t = rc.reconstruct_tasks(EventLog(w.log.path))
    assert not t.unauthorized
    assert [d for _, d in t.tasks[which]["captured"]] == [
        genuine if which == "run" else report]
    assert f"{which}/out-0" not in t.tasks[which]["artifacts"]
    # and a proof does not say of the run that it made it
    events = EventLog(w.log.path).read_verified()[1]
    assert rc._execution(events, fake, 10 ** 6) is None
    assert rc._execution(events, genuine, 10 ** 6)["task_id"] == "run"


def test_a_proof_names_the_run_and_not_a_later_sweep_of_its_directory(
        tmp_path):
    """The last capture of a bundle was its producer: a check whose runner
    swept a directory that held the bundle had run the model."""
    w = _world(tmp_path, while_executing=lambda w, tid: w.put(
        CAPTURER, "task.evidence", tid,
        {"task_id": tid, "artifacts": {"x/bundle.json": w.bundle}}))
    w.decided(w.report)
    seq = next(e.seq for e in EventLog(w.log.path).read_verified()[1]
               if e.action == "record.transition"
               and e.payload.get("dst") == "VERIFIED")
    proof = rc.derive_decision_proof(EventLog(w.log.path), seq,
                                     evidence=w.ev)
    assert (proof["execution"]["task_id"],
            proof["execution"]["executor"]) == ("run", "runner")


def test_a_proof_names_the_task_that_captured_the_bundle(tmp_path):
    """The decision proof's account of who ran the work is read from the
    capture of the bundle: the last record naming it, by anyone, until
    now. Mallory's naming it for the check made the check its producer."""
    w = _World(tmp_path)

    def named(who, tid):
        w.put(who, "task.evidence", tid,
              {"task_id": tid, "artifacts": {"x/bundle.json": w.bundle}})

    # three runs of the model left it and stand verified, so whose capture a
    # record is, and when it was made, is all that is wrong with these: for
    # the first run, once its verdict was given; for the last while it ran,
    # of whose files the runner captured another; and for the check
    w.task("first", _MODEL, "mallory", w.bundle)
    w.task("run", _MODEL, "runner", w.bundle)
    named(CAPTURER, "first")
    w.task("last", _MODEL, "mallory", w.fake, left=(w.fake, w.bundle),
           while_executing=lambda w, tid: named("mallory", tid))
    w.task("chk", _CHECK, "checker", w.report, left=(w.report, w.bundle),
           while_completed=lambda w, tid: named("mallory", tid))
    w.decided(w.report)
    seq = next(e.seq for e in EventLog(w.log.path).read_verified()[1]
               if e.action == "record.transition"
               and e.payload.get("dst") == "VERIFIED")
    events = EventLog(w.log.path).read_verified()[1]
    made = rc._execution(events, w.bundle, seq)
    assert (made["task_id"], made["executor"]) == ("run", "runner")


def _withdrawn(tid):
    return lambda w: w.move(CAPTURER, tid, "VERIFIED", "INVALIDATED",
                            "SYSTEM")


def _run_again(tid, tool=_MODEL):
    """Another task that left the bundle's bytes, by another worker."""
    return lambda w: w.task(tid, tool, "mallory", w.bundle)


def _run_again_and_rejected(w):
    w.task("again", _MODEL, "mallory", w.bundle, verdict="REJECTED")


@pytest.mark.parametrize("first, then, names", [
    ((), (), ("run", "runner")),
    ((_run_again_and_rejected,), (), ("run", "runner")),
    ((_run_again("again", _CHECK),), (), ("run", "runner")),
    ((), (_withdrawn("run"), _run_again("again")), ("again", "mallory")),
    ((_run_again("again"), _withdrawn("run")), (), ("again", "mallory")),
    ((_run_again("again"), _withdrawn("again")), (), ("run", "runner")),
    ((_run_again("again"),), (), ("again", "mallory")),
    ((), (_run_again("again"),), ("run", "runner")),
], ids=["one run", "and one that was rejected", "and a check that left it too",
        "withdrawn once it was proposed, and made again",
        "withdrawn before, and made again", "made again, and that withdrawn",
        "two, and it was proposed on the later",
        "two, and it was proposed on the first"])
def test_a_proof_names_a_run_that_the_decision_stands_on(
        tmp_path, first, then, names):
    """AUD-332. The proof of a verification named, for who ran the model, the
    last capture of the bundle before the record was proposed: the run that
    had been withdrawn, for a result verified again on another; one that was
    rejected; or a check. And every reader of it said that it holds."""
    w = _World(tmp_path)
    w.task("run", _MODEL, "runner", w.bundle)
    for step in first:
        step(w)
    w.proposed()
    for step in then:
        step(w)
    w.task("chk", _CHECK, "checker", w.report)
    w.decided(w.report, proposed=True)
    log = EventLog(w.log.path)
    seq = log.verify().head_seq
    assert _admission(w.second()) == ("VERIFIED", "ADMITTED")
    proof = rc.derive_decision_proof(log, seq, evidence=w.ev)
    made = proof["execution"]
    assert (made["task_id"], made["executor"], made["task_verifier"]) == (
        *names, "verifier2")
    assert rc.verify_decision_proof(log, proof, evidence=w.ev) == []
    other = "run" if names[0] == "again" else "again"
    proof["execution"] = {**made, "task_id": other}
    assert len(rc.verify_decision_proof(log, proof, evidence=w.ev)) == 1


def test_a_proof_of_a_withdrawal_names_the_run_it_was_proposed_on(tmp_path):
    """Where no run stands any more, the proof still says which there was."""
    w = _world(tmp_path)
    w.decided(w.report)
    _withdrawn("run")(w)
    w.put(CAPTURER, "record.transition", "sr",
          {"record_id": "sr", "src": "VERIFIED", "dst": "STALE",
           "role": "SYSTEM", "policy_id": None, "edge_reason": "x",
           "stale_reason": "task:run", "idempotency_key": None,
           "evidence": {"invalidated_by": D0}})
    log = EventLog(w.log.path)
    proof = rc.derive_decision_proof(log, log.verify().head_seq,
                                     evidence=w.ev)
    assert proof["accepted"] and proof["execution"]["task_id"] == "run"


def test_the_auditor_says_that_the_work_a_result_rests_on_was_withdrawn(
        tmp_path):
    """AUD-334. To withdraw a run moves its task, and the result only when
    somebody follows it: until then the explanation of the result was
    complete. Not so where others made the same again and were verified."""
    w = _world(tmp_path)
    w.decided(w.report)

    def said():
        return [g for g in AuditIndex.from_log(w.log).explain_record(
            "sr").gaps if "rests on withdrawn work" in g]

    assert said() == []
    _withdrawn("run")(w)
    (why,) = said()
    assert "result_bundle" in why and "{'run': 'INVALIDATED'}" in why
    _withdrawn("chk")(w)
    assert "verification_report" in said()[1]
    _run_again("again")(w)
    w.task("checked-again", _CHECK, "checker", w.report)
    assert said() == []


@pytest.mark.parametrize("when, actor", [
    ("while_executing", "mallory"),       # another principal, while it runs
    ("while_completed", CAPTURER),        # the runner's name, after the run
])
def test_the_auditor_takes_nobody_s_word_for_what_a_task_left(
        tmp_path, when, actor):
    """AUD-410. The run a result was read from is withdrawn. A task that
    stands VERIFIED says that it left the same bytes, and the runner did not
    capture them from it while it ran: the result rests on it no more than on
    anything else."""
    w = _world(tmp_path)
    w.decided(w.report)

    def beside(w, tid):
        w.put(actor, "task.evidence", tid,
              {"task_id": tid, "artifacts": {f"{tid}/out": w.bundle}})
    other = w.ev.put({**_BUNDLE, "warnings": ["another"]})
    w.task("beside", _MODEL, "mallory", other, left=(other, w.bundle),
           **{when: beside})
    _withdrawn("run")(w)
    gaps = AuditIndex.from_log(w.log).explain_record("sr").gaps
    assert ["{'run': 'INVALIDATED'}" in g for g in gaps
            if "rests on withdrawn work" in g] == [True]


# ------------------------------------- AUD-063: authenticated throughout
def test_an_admission_does_not_stand_on_a_verdict_nobody_attested(tmp_path):
    w = _world(tmp_path, verdict_signed=False)
    w.decided(w.report)
    assert _admission(w.second()) == ("VERIFIED", "ADMITTED"), \
        "a legacy history read without an authenticator reads as written"
    r = w.second(authenticated=True)
    assert any("unauthenticated" in u and "verifier2" in u
               for u in r.unauthorized), r.unauthorized
    assert _admission(r) == ("UNDER_REVIEW", None)


def test_the_task_and_subsystem_readers_refuse_what_they_cannot_attest(
        tmp_path):
    w = _World(tmp_path)
    w.put("submitter", "task.create", "t",
          {"task_id": "t", "tool_id": "x", "submitter": "submitter",
           "inputs_digest": D0, "depends_on": []})
    w.put("scheduler", "task.transition", "t",
          {"task_id": "t", "src": "CREATED", "dst": "VALIDATED",
           "role": "SCHEDULER"}, signed=False)
    auth = pr.Authenticator(w.att, _KEYS)
    assert rc.reconstruct_tasks(EventLog(w.log.path)).states() == {
        "t": "VALIDATED"}
    t = rc.reconstruct_tasks(EventLog(w.log.path), authenticator=auth)
    assert t.states() == {"t": "CREATED"}
    assert any("unauthenticated" in u for u in t.unauthorized)
    w.put("scheduler", "capability.root", "scheduler",
          {"issuer": "scheduler"}, signed=False)
    s = rc.reconstruct_subsystems(EventLog(w.log.path), authenticator=auth)
    assert s.root_issuer is None
    assert any("unauthenticated" in a for a in s.anomalies)
    assert rc.reconstruct_subsystems(
        EventLog(w.log.path)).root_issuer == "scheduler"


def test_a_research_proof_reads_its_subsystems_under_the_authenticator(
        tmp_path, monkeypatch):
    """The research proof's two subsystem replays are handed the
    authenticator its record replay is: they were handed none."""
    w = _World(tmp_path)
    w.put("reviewer", "research.status", "h1",
          {"target_id": "h1", "status": "SUPPORTED", "basis": []})
    seen = []
    real = rc.reconstruct_subsystems

    def spy(log, **kw):
        seen.append(kw.get("authenticator"))
        return real(log, **kw)

    monkeypatch.setattr(rc, "reconstruct_subsystems", spy)
    rc.derive_decision_proof(EventLog(w.log.path), 0,
                             authenticator=pr.Authenticator(w.att, _KEYS))
    # each call enters twice, once through _never_raising
    assert len(seen) >= 2 and all(a is not None for a in seen), seen


# ------------------------------------------- AUD-064: who admits a human
def _escalated(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    d = A.AgentDirectory(log).load()
    for name in ("h1", "h2"):
        d.register(A.identity(agent_id=name, instance_id=name,
                              kind=A.PrincipalKind.HUMAN,
                              roles={A.AgentRole.REVIEWER}), by=A.BOOTSTRAP)
    d.register(A.identity(agent_id="bot", instance_id="bot",
                          kind=A.PrincipalKind.AGENT,
                          roles={A.AgentRole.PROPOSER}), by="system")
    d.escalate(escalation_id="e1", task_id="t1", question="ship it?",
               raised_by="bot", options=("yes", "no"))
    return log, d


def _mint_and_answer(log, registrar):
    fake = A.identity(agent_id="fake", instance_id="fake",
                      kind=A.PrincipalKind.HUMAN,
                      roles={A.AgentRole.REVIEWER})
    log.append(actor=registrar, action=A.ACT_AGENT_REGISTER, target="fake",
               payload={"identity": fake.to_record()})
    log.append(actor="fake", action=A.ACT_ESCALATION_ANSWER, target="t1",
               payload={"escalation_id": "e1", "state": "ANSWERED",
                        "answer": "yes", "answered_by": "fake",
                        "reason": "r"})


@pytest.mark.parametrize("registrar, why", [
    ("mallory", "no principal this log admitted"),
    ("h2", "a party that has left"),
])
def test_a_human_admitted_by_neither_the_bootstrap_nor_an_active_human(
        tmp_path, registrar, why):
    log, d = _escalated(tmp_path)
    if registrar == "h2":
        d.retire("h2", by="h2", reason="left")
    _mint_and_answer(log, registrar)
    with pytest.raises(A.IdentityError, match="may not register a HUMAN"):
        A.AgentDirectory(EventLog(log.path)).load()
    s = rc.reconstruct_subsystems(EventLog(log.path))
    assert "fake" not in s.agents
    assert any(why in a for a in s.anomalies), s.anomalies
    assert s.escalations["e1"]["state"] == "OPEN"


def test_a_human_admitted_by_an_active_human_still_answers(tmp_path):
    log, _ = _escalated(tmp_path)
    _mint_and_answer(log, "h1")
    assert A.AgentDirectory(EventLog(log.path)).load().escalation(
        "e1").state is A.EscalationState.ANSWERED
    s = rc.reconstruct_subsystems(EventLog(log.path))
    assert s.escalations["e1"]["answered_by"] == "fake"


# --------------------------------------- AUD-065: where a move starts
def _forged_move(log, rid, src, dst, actor, role, evidence, policy_id=None):
    payload = {"record_id": rid, "dst": dst, "role": role,
               "evidence": evidence, "policy_id": policy_id,
               "stale_reason": None, "edge_reason": "forged",
               "idempotency_key": None}
    if src is not ...:
        payload["src"] = src
    log.append(actor=actor, action="record.transition", target=rid,
               payload=payload)


def test_a_record_moved_from_where_it_is_not_is_refused_by_both(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    AuthorityStore(log).load().create(record_id="r1", kind="result",
                                      proposer="alice")
    _forged_move(log, "r1", "VERIFIED", "UNDER_REVIEW", "bob", "VERIFIER",
                 {})
    with pytest.raises(StoreError, match="moves it from"):
        AuthorityStore(EventLog(log.path)).load()
    r = rc.reconstruct(EventLog(log.path))
    assert r.records["r1"]["state"] == "PROPOSED"
    assert any("where the replay does not have it" in u
               for u in r.unauthorized), r.unauthorized


def test_a_record_naming_no_starting_state_is_judged_as_the_store_does(
        tmp_path):
    """The store asked a claimed src only when there was one, and moved a
    record that named none. Its writer names it, and neither reader takes a
    move without it now (AUD-307)."""
    log = EventLog(tmp_path / "log.jsonl")
    AuthorityStore(log).load().create(record_id="r1", kind="result",
                                      proposer="alice")
    _forged_move(log, "r1", ..., "UNDER_REVIEW", "bob", "VERIFIER", {})
    with pytest.raises(StoreError, match="moves it from None"):
        AuthorityStore(EventLog(log.path)).load()
    r = rc.reconstruct(EventLog(log.path))
    assert r.records["r1"]["state"] == "PROPOSED"
    (why,) = r.unauthorized
    assert "it moves the record from None" in why


@pytest.fixture()
def gov(request):
    name = request.node.name.replace("/", "_")[:60]
    base = ROOT / "verification/stage10/_pytest_second_rules" / name
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True)
    g = GovernedTasks(root=ROOT, log=EventLog(base / "log.jsonl"),
                      evidence=EvidenceStore(base / "evidence"))
    g.out_rel = f"verification/stage10/_pytest_second_rules/{name}/out"
    yield g
    if base.exists():
        shutil.rmtree(base)


def _run(gov, **over):
    kw = dict(tool_id="stage10.emit_artifact",
              inputs={"out_dir": gov.out_rel, "name": "a.json",
                      "payload": {"v": 1}},
              submitter=SUBMITTER_ID, worker=WORKER_ID, verifier=VERIFIER_ID)
    kw.update(over)
    return gov.run(**kw)


@pytest.mark.parametrize("src", ["COMPLETED", None])
def test_a_task_moved_from_where_it_is_not_is_refused(gov, src):
    """VERIFIED -> INVALIDATED is an edge, the system's. A record claiming
    to leave COMPLETED, or naming no state it leaves, was applied by the
    second reader from where the task was; the projection refuses both,
    and says so of the first in these words."""
    run = _run(gov)
    payload = {"task_id": run.task_id, "dst": "INVALIDATED",
               "role": "SYSTEM"}
    if src is not None:
        payload["src"] = src
    gov.log.append(actor="system", action="task.transition",
                   target=run.task_id, payload=payload)
    if src is not None:
        with pytest.raises(TaskTransitionError, match="moves it from"):
            gov.projection()
    t = rc.reconstruct_tasks(gov.log)
    assert t.states()[run.task_id] == "VERIFIED", t.unauthorized
    assert any("where the replay does not have it" in u
               for u in t.unauthorized), t.unauthorized


# ----------------------------------- AUD-066: a version is an integer
def _bound(tmp_path, version):
    log = EventLog(tmp_path / "log.jsonl")
    doc = document(policy_id="promote", version=1, rules=(rule(
        rule_id="r1", effect=Effect.ALLOW, actions=("record.promote",),
        subjects=("*",), roles=("*",), resources=("*",)),))
    body = doc.body()
    body["version"] = version
    log.append(actor="owner", action="policy.publish", target="promote",
               payload={"document": body, "policy_digest": doc.digest()})
    s = AuthorityStore(log).load()
    s.bind_policies(actor="owner", publishers=("owner",))
    s.create(record_id="r1", kind="result", proposer="alice",
             policy_id="promote")
    s.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="bob",
                 role=Role.VERIFIER)
    s.transition(record_id="r1", dst=State.VERIFIED, actor="bob",
                 role=Role.VERIFIER, evidence={"verification_report": DIG})
    _forged_move(log, "r1", "VERIFIED", "PROMOTED", "carol", "PROMOTER",
                 {"policy_id": "promote"}, "promote")
    return log


@pytest.mark.parametrize("version", ["1", 1.0, None])
def test_a_promotion_bound_to_a_version_that_is_no_integer_is_refused(
        tmp_path, version):
    log = _bound(tmp_path, version)
    with pytest.raises(StoreError, match="was not published"):
        AuthorityStore(EventLog(log.path)).load()
    r = rc.reconstruct(EventLog(log.path))
    assert r.records["r1"]["state"] == "VERIFIED"
    assert r.canonical_ids() == ()
    assert any("not counted as published" in a for a in r.anomalies)


def test_a_promotion_bound_to_an_integer_version_stands(tmp_path):
    log = _bound(tmp_path, 1)
    assert AuthorityStore(EventLog(log.path)).load().get(
        "r1").state is State.PROMOTED
    assert rc.reconstruct(EventLog(log.path)).canonical_ids() == ("r1",)


# -------------------------------- AUD-067: a read under a revoked line
def _read(log, cid):
    log.append(actor="bob", action="file.read", target="t1",
               payload={"request": {"actor": "bob", "root_id": "ws",
                                    "resource": "data/x/y",
                                    "task_id": "t1", "tool_id": ""},
                        "allowed": True, "result": {"digest": DIG},
                        "capability_id": cid})


def _delegated(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    L = C.CapabilityLedger(log).load()
    L.issue(C.issue(capability_id="c1", subject="alice",
                    action=C.Action.READ_PATHS, task_id="t1",
                    scope=("ws/data",), issued_seq=0), actor="root")
    L.delegate(C.issue(capability_id="c2", subject="bob",
                       action=C.Action.READ_PATHS, task_id="t1",
                       scope=("ws/data/x",), issued_seq=0),
               parent_id="c1", actor="alice")
    return log, L


def _request():
    return C.Request(actor="bob", action=C.Action.READ_PATHS, task_id="t1",
                     paths=("ws/data/x/y",))


def test_a_read_under_a_child_of_a_revoked_grant_is_noted(tmp_path):
    log, L = _delegated(tmp_path)
    L.revoke("c1", actor="root", reason="withdrawn")
    with pytest.raises(C.CapabilityRevoked):
        C.CapabilityLedger(EventLog(log.path)).load().in_force().check(
            "c2", _request())
    _read(log, "c2")
    s = rc.reconstruct_subsystems(EventLog(log.path))
    assert s.reads == 0
    assert any("derives from 'c1', which was revoked" in a
               for a in s.anomalies), s.anomalies


def test_a_read_under_a_live_line_still_counts(tmp_path):
    log, _ = _delegated(tmp_path)
    _read(log, "c2")
    s = rc.reconstruct_subsystems(EventLog(log.path))
    assert s.reads == 1, s.anomalies


# ================================== AUD-062 in the primary, governed
WS = "verification/stage10/_pytest_capture_rule"


def _governed_world(base: Path, when: str, *, actor: str = "mallory",
                    separate: bool = True):
    """A governed run and its check, with ``actor`` attaching a report it
    wrote to the check task before the verdict: ``when`` is after the
    check's separate verification, as the task completes, or while it
    executes. ``separate=False`` sets the check's separate verification
    aside, to hold a rule of the store's that it would otherwise reach
    first."""
    if base.exists():
        shutil.rmtree(base)
    (base / "w").mkdir(parents=True)
    log = EventLog(base / "w" / "log.jsonl")
    ev = EvidenceStore(base / "w" / "evidence")
    g = GovernedModelRuns(root=ROOT, log=log, evidence=ev)
    held: dict = {}
    decided, append = log.append_decided, log.append

    def is_check(tid) -> bool:
        task = g.gov.projection().get(tid)
        return task is not None and task.tool_id in VERIFIER_TOOLS

    def forge(tid, execution=None) -> None:
        if execution is not None:
            # While the task executes: the report is on disk, where the
            # check wrote it, and not yet captured.
            rel = next(v for v in execution["output_paths"].values()
                       if v.endswith("verification.json"))
            genuine = json.loads((ROOT / rel).read_bytes())
        else:
            arts = {}
            for x in log.read_verified()[1]:
                if x.action == "task.evidence" and x.actor == CAPTURER and \
                        x.payload.get("task_id") == tid:
                    arts = x.payload["artifacts"]
            rel = next(k for k in arts if k.endswith("verification.json"))
            genuine = json.loads(ev.get(arts[rel]))
        fake = copy.deepcopy(genuine)
        for _, q in fake.get("agreement") or []:
            q["resolution"] = q["resolution"] / 1000.0
        held["fake"] = ev.put(json.dumps(fake, sort_keys=True).encode(),
                              media_type="application/json")
        append(actor=actor, action="task.evidence", target=tid,
               payload={"task_id": tid,
                        "artifacts": {f"{actor}/verification.json":
                                      held["fake"]}})

    def hooked_decided(decide, **kw):
        e = decided(decide, **kw)
        p = e.payload
        if when == "completed" and e.action == "task.transition" and \
                p.get("dst") == "COMPLETED" and "fake" not in held and \
                is_check(p.get("task_id", e.target)):
            forge(p.get("task_id", e.target))
        if when == "executing" and e.action == "task.execution" and \
                "fake" not in held and is_check(p.get("task_id")):
            forge(p.get("task_id"), execution=p)
        return e

    def hooked_append(**kw):
        e = append(**kw)
        if when == "after-separate" and "fake" not in held and \
                kw.get("action") == "task.separate_verification" and \
                is_check(kw["payload"]["task_id"]):
            forge(kw["payload"]["task_id"])
        return e

    log.append_decided, log.append = hooked_decided, hooked_append
    real = governed_tasks.verify_in_separate_process
    if not separate:
        governed_tasks.verify_in_separate_process = lambda *a, **k: \
            SeparateVerification(ok=True, exit_status=0,
                                 reason="set aside by this case")
    try:
        run = g.propose(**MODEL, parameters=PARAMS, out_dir=f"{WS}/w/run")
        try:
            chk = g.check(run, check_id=CHECK, out_dir=f"{WS}/w/check")
        except ModelRunRefused as exc:
            chk = exc
    finally:
        log.append_decided, log.append = decided, append
        governed_tasks.verify_in_separate_process = real
    return run, chk, held.get("fake")


@pytest.fixture(scope="module")
def laundered():
    base = ROOT / WS
    run, chk, fake = _governed_world(base, "after-separate")
    yield base, run, chk, fake
    if base.exists():
        shutil.rmtree(base)


def _copy_world(base: Path, name: str) -> Path:
    dst = base / name
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir()
    shutil.copytree(base / "w" / "evidence", dst / "evidence")
    shutil.copy(base / "w" / "log.jsonl", dst / "log.jsonl")
    return dst


def _governed(d: Path) -> GovernedModelRuns:
    return GovernedModelRuns(root=ROOT, log=EventLog(d / "log.jsonl"),
                             evidence=EvidenceStore(d / "evidence"))


def test_the_store_admits_nothing_on_a_report_no_check_produced(laundered):
    base, run, chk, fake = laundered
    d = _copy_world(base, "fake")
    rec = _governed(d).decide(run, dataclasses.replace(
        chk, report_sha256=fake))
    assert rec.state is State.REJECTED
    assert _governed(d).authority.get(run.record_id).state is State.REJECTED
    r = rc.reconstruct(EventLog(d / "log.jsonl"),
                       evidence=EvidenceStore(d / "evidence"))
    assert r.records[run.record_id]["state"] == "REJECTED"


def test_the_genuine_report_is_still_admitted_beside_it(laundered):
    base, run, chk, _ = laundered
    d = _copy_world(base, "genuine")
    assert _governed(d).decide(run, chk).state is State.VERIFIED
    r = rc.reconstruct(EventLog(d / "log.jsonl"),
                       evidence=EvidenceStore(d / "evidence"))
    assert r.records[run.record_id]["admission"] == "ADMITTED"


def test_a_duplicate_is_answered_with_the_runners_capture(gov):
    first = _run(gov, idempotency_key="k1")
    gov.log.append(actor="mallory", action="task.evidence",
                   target=first.task_id,
                   payload={"task_id": first.task_id,
                            "artifacts": {"x/a.json": DIG}})
    again = _run(gov, idempotency_key="k1")
    assert again.duplicate_of == first.task_id
    assert again.artifacts == first.artifacts


def _refused_on(base: Path, run, chk, fake) -> None:
    """The store, asked to admit the result on ``fake``, refuses it, and
    holds the refusal on replay."""
    assert fake is not None
    assert not isinstance(chk, ModelRunRefused), chk
    g = _governed(base / "w")
    rec = g.decide(run, dataclasses.replace(chk, report_sha256=fake))
    assert rec.state is State.REJECTED
    assert _governed(base / "w").authority.get(run.record_id).state \
        is State.REJECTED


def test_the_runners_name_outside_the_execution_is_no_capture():
    """Under the runner's name -- which an unauthenticated log lets any
    writer use -- after the check's separate verification: a record no
    execution made. Refused for that alone: the actor is the runner's."""
    base = ROOT / (WS + "_runner_name")
    try:
        _refused_on(base, *_governed_world(base, "after-separate",
                                           actor=CAPTURER))
    finally:
        if base.exists():
            shutil.rmtree(base)


def test_anothers_record_while_the_task_executes_is_no_capture():
    """Another principal's record, made while the check task executes.
    The check's separate verification refuses such a run before its
    verdict (below); set aside, the store's own rule still refuses the
    result: what is captured is the runner's, whenever it is recorded."""
    base = ROOT / (WS + "_executing")
    try:
        _refused_on(base, *_governed_world(base, "executing",
                                           separate=False))
    finally:
        if base.exists():
            shutil.rmtree(base)


def test_a_check_whose_history_holds_anothers_capture_is_refused():
    """Attached before the check's separate verification, the record is
    one that verification finds, and the run is REJECTED: a check that
    stood on it would stand on a history its own reader refuses."""
    base = ROOT / (WS + "_early")
    try:
        _, chk, fake = _governed_world(base, "completed")
        assert fake is not None
        assert isinstance(chk, ModelRunRefused), chk
        assert "recorded by the runner" in str(chk)
    finally:
        if base.exists():
            shutil.rmtree(base)


# ------------------- AUD-101: a move's policy and stale reason, restated
#
# The store takes a move's policy and stale reason from its payload,
# wherever the payload has the key. This reader kept the record's own
# unless the payload named one.

def _walked(log, *, reason="a dependency moved"):
    """r1 proposed under p0, picked up, verified, promoted, made stale with
    ``reason`` and picked up again, every move through the store."""
    s = AuthorityStore(log).load()
    s.create(record_id="r1", kind="claim", proposer="alice", policy_id="p0")
    s.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="bob",
                 role=Role.VERIFIER)
    s.transition(record_id="r1", dst=State.VERIFIED, actor="bob",
                 role=Role.VERIFIER,
                 evidence={"verification_report": DIG})
    s.transition(record_id="r1", dst=State.PROMOTED, actor="carol",
                 role=Role.PROMOTER, evidence={"policy_id": "p0"})
    s.transition(record_id="r1", dst=State.STALE, actor="sys",
                 role=Role.SYSTEM, evidence={"invalidated_by": "e" * 64},
                 stale_reason=reason)
    s.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="bob",
                 role=Role.VERIFIER)
    return s


def test_a_record_picked_up_again_after_stale_reads_as_the_store_reads_it(
        tmp_path):
    """Through the store alone: the move out of STALE states no reason,
    and the store clears it; so does this reader."""
    s = _walked(EventLog(tmp_path / "log.jsonl"))
    assert s.get("r1").stale_reason is None
    r = rc.reconstruct(EventLog(s.log.path))
    assert r.records["r1"]["stale_reason"] is None
    assert rc.compare(s, r) == ()


def test_the_stale_reason_stands_while_the_record_is_stale(tmp_path):
    """Control: the reason a move into STALE states is held by both, until
    a move out of STALE states none."""
    log = EventLog(tmp_path / "log.jsonl")
    s = AuthorityStore(log).load()
    s.create(record_id="r1", kind="claim", proposer="alice")
    s.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="bob",
                 role=Role.VERIFIER)
    s.transition(record_id="r1", dst=State.VERIFIED, actor="bob",
                 role=Role.VERIFIER, evidence={"verification_report": DIG})
    s.transition(record_id="r1", dst=State.STALE, actor="sys",
                 role=Role.SYSTEM, evidence={"invalidated_by": "e" * 64},
                 stale_reason="a dependency moved")
    r = rc.reconstruct(EventLog(log.path))
    assert s.get("r1").stale_reason == "a dependency moved"
    assert r.records["r1"]["stale_reason"] == "a dependency moved"
    assert rc.compare(s, r) == ()


@pytest.mark.parametrize("field, value", [
    ("stale_reason", "read past the store"), ("created_seq", 99),
    ("updated_seq", 99),
])
def test_compare_diffs_every_field_both_readers_hold(tmp_path, field,
                                                     value):
    """compare() is the detector of the two readers parting: a field
    both hold and it does not diff is one they can part on unseen, as the
    stale reason did."""
    s = _walked(EventLog(tmp_path / "log.jsonl"))
    r = rc.reconstruct(EventLog(s.log.path))
    r.records["r1"][field] = value
    assert [(d.record_id, d.field_name) for d in rc.compare(s, r)] == [
        ("r1", field)]


def test_compare_names_a_record_one_reader_holds_alone(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    _walked(log)
    store, recon = AuthorityStore(log).load(), rc.reconstruct(log)
    assert rc.compare(store, recon) == ()                       # control
    ((rid, held),) = recon.records.items()
    recon.records.clear()
    assert [(d.record_id, d.live, d.reconstructed)
            for d in rc.compare(store, recon)] == [(rid, "present", "ABSENT")]
    recon.records.update({rid: held, "r-more": held})
    assert [(d.record_id, d.live, d.reconstructed)
            for d in rc.compare(store, recon)] == [
        ("r-more", "ABSENT", "present")]


def _cleared(tmp_path):
    """r1 promoted under p0, then -- past the gate -- made stale by a move
    whose payload states no policy, and walked back to VERIFIED by moves
    that state none either."""
    log = EventLog(tmp_path / "log.jsonl")
    s = AuthorityStore(log).load()
    s.create(record_id="r1", kind="claim", proposer="alice", policy_id="p0")
    s.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="bob",
                 role=Role.VERIFIER)
    s.transition(record_id="r1", dst=State.VERIFIED, actor="bob",
                 role=Role.VERIFIER, evidence={"verification_report": DIG})
    s.transition(record_id="r1", dst=State.PROMOTED, actor="carol",
                 role=Role.PROMOTER, evidence={"policy_id": "p0"})
    _forged_move(log, "r1", "PROMOTED", "STALE", "sys", "SYSTEM",
                 {"invalidated_by": "e" * 64})
    _forged_move(log, "r1", "STALE", "UNDER_REVIEW", "bob", "VERIFIER", {})
    _forged_move(log, "r1", "UNDER_REVIEW", "VERIFIED", "bob", "VERIFIER",
                 {"verification_report": "f" * 64})
    return log


def test_a_move_that_states_no_policy_clears_it_for_both(tmp_path):
    log = _cleared(tmp_path)
    s = AuthorityStore(EventLog(log.path)).load()
    assert s.get("r1").policy_id is None
    r = rc.reconstruct(EventLog(log.path))
    assert r.records["r1"]["policy_id"] is None
    assert rc.compare(s, r) == ()


def test_a_promotion_naming_no_policy_after_one_is_refused_by_both(tmp_path):
    """The store refuses the promotion for naming no policy (I5), and so
    the history; this reader, keeping the record's p0, took it PROMOTED and
    canonical and reported nothing -- the only reader of a history the
    store will not load."""
    log = _cleared(tmp_path)
    _forged_move(log, "r1", "VERIFIED", "PROMOTED", "carol", "PROMOTER",
                 {"policy_id": "p0"})
    with pytest.raises(StoreError, match="I5"):
        AuthorityStore(EventLog(log.path)).load()
    r = rc.reconstruct(EventLog(log.path))
    assert r.records["r1"]["state"] == "VERIFIED"
    assert "r1" not in r.canonical_ids()
    assert any("I5" in u for u in r.unauthorized), r.unauthorized


def test_a_promotion_naming_its_policy_after_one_stands_for_both(tmp_path):
    """Control: the same walk, the promotion naming p0, stands in both."""
    log = _cleared(tmp_path)
    _forged_move(log, "r1", "VERIFIED", "PROMOTED", "carol", "PROMOTER",
                 {"policy_id": "p0"}, policy_id="p0")
    s = AuthorityStore(EventLog(log.path)).load()
    assert s.get("r1").state is State.PROMOTED and "r1" in s.canonical()
    r = rc.reconstruct(EventLog(log.path))
    assert r.records["r1"]["state"] == "PROMOTED"
    assert "r1" in r.canonical_ids()
    assert rc.compare(s, r) == ()


def test_a_move_whose_payload_states_neither_keeps_both_for_both(tmp_path):
    """The other half of the store's rule: a payload without the key
    leaves the record's own policy and stale reason, in both readers."""
    log = EventLog(tmp_path / "log.jsonl")
    s = AuthorityStore(log).load()
    s.create(record_id="r1", kind="claim", proposer="alice", policy_id="p0")
    s.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="bob",
                 role=Role.VERIFIER)
    s.transition(record_id="r1", dst=State.VERIFIED, actor="bob",
                 role=Role.VERIFIER, evidence={"verification_report": DIG})
    s.transition(record_id="r1", dst=State.STALE, actor="sys",
                 role=Role.SYSTEM, evidence={"invalidated_by": "e" * 64},
                 stale_reason="a dependency moved")
    log.append(actor="bob", action="record.transition", target="r1",
               payload={"record_id": "r1", "src": "STALE",
                        "dst": "UNDER_REVIEW", "role": "VERIFIER",
                        "evidence": {}, "edge_reason": "forged",
                        "idempotency_key": None})
    held = AuthorityStore(EventLog(log.path)).load()
    assert (held.get("r1").policy_id, held.get("r1").stale_reason) == (
        "p0", "a dependency moved")
    r = rc.reconstruct(EventLog(log.path))
    assert (r.records["r1"]["policy_id"],
            r.records["r1"]["stale_reason"]) == ("p0", "a dependency moved")
    assert rc.compare(held, r) == ()


# ------------------- AUD-106: a grant asked its identity before its position
#
# Both grant stores, the egress authority's and the secret store's, ask a
# second record of a granted id its identity first -- its digest -- and only
# a new grant its position; and they refuse a record whose stated digest is
# not its body's. The second reader, one function for both, asked the
# position first, and so read either store's retried append as backdated;
# and it held, without a word, a grant whose stated digest was not its
# body's.

from agent_substrate import netauth as N  # noqa: E402
from agent_substrate import secrets as SS  # noqa: E402
from agent_substrate.canonical import digest  # noqa: E402

KINDS = ("network", "secret")


def _issue(kind, log):
    """``g1``, issued through its store onto an empty log: at seq 0."""
    if kind == "network":
        N.NetworkAuthority(log).load().issue(N.grant(
            grant_id="g1", subject="ann", task_id="t1", tool_id="fetch",
            schemes=["https"], hosts=["example.org"], ports=[443],
            methods=["GET"]), actor="root")
    else:
        st = SS.SecretStore(log=log).load()
        st.register("api-key", "v" * 24)
        st.issue(SS.grant(grant_id="g1", subject="ann", task_id="t1",
                          tool_id="fetch", secret_id="api-key",
                          purposes=["auth"]), actor="root")
    (ev,) = log.read()
    return ev


def _refused(kind, log) -> bool:
    try:
        (N.NetworkAuthority(log) if kind == "network"
         else SS.SecretStore(log=log)).load()
    except (N.NetworkError, SS.SecretError):
        return True
    return False


def _table(kind, recon):
    return recon.net_grants if kind == "network" else recon.secret_grants


def _another(first, **body):
    """A second grant record beside ``first``'s: its body changed by
    ``body``, stated under the digest of what it then is."""
    grant = {**first.payload["grant"], **body}
    grant = {k: v for k, v in grant.items() if v is not KeyError}
    return dict(first.payload, grant=grant, grant_digest=digest(grant))


@pytest.mark.parametrize("kind", KINDS)
def test_a_retried_grant_append_is_taken_by_both(tmp_path, kind):
    """Byte for byte, carrying the first record's position, as a crash-retry
    appends it: a replay to the store, read as backdated here."""
    log = EventLog(tmp_path / "log.jsonl")
    first = _issue(kind, log)
    log.append(actor=first.actor, action=first.action, target=first.target,
               payload=first.payload)
    assert not _refused(kind, log)
    recon = rc.reconstruct_subsystems(log)
    assert not recon.anomalies, recon.anomalies
    assert _table(kind, recon)["g1"]["issued_seq"] == first.seq == 0


@pytest.mark.parametrize("kind", KINDS)
def test_a_grant_whose_stated_digest_is_not_its_bodys_is_refused_by_both(
        tmp_path, kind):
    log = EventLog(tmp_path / "log.jsonl")
    first = _issue(kind, log)
    payload = dict(_another(first, grant_id="g2", issued_seq=1),
                   grant_digest="0" * 64)
    log.append(actor="root", action=first.action, target="t1",
               payload=payload)
    assert _refused(kind, log)
    recon = rc.reconstruct_subsystems(log)
    assert any("states a digest that is not its body's" in a
               for a in recon.anomalies), recon.anomalies
    assert "g2" not in _table(kind, recon)


@pytest.mark.parametrize("kind", KINDS)
def test_a_grant_issued_at_true_is_refused_by_both(tmp_path, kind):
    """At seq 1, where True equals the position in Python."""
    log = EventLog(tmp_path / "log.jsonl")
    first = _issue(kind, log)
    log.append(actor="root", action=first.action, target="t1",
               payload=_another(first, grant_id="g2", issued_seq=True))
    assert log.read()[-1].seq == 1
    assert _refused(kind, log)
    recon = rc.reconstruct_subsystems(log)
    assert any("predate its own record" in a for a in recon.anomalies), \
        recon.anomalies
    assert "g2" not in _table(kind, recon)


@pytest.mark.parametrize("kind", KINDS)
def test_a_grant_whose_id_is_only_beside_its_body_is_refused_by_both(
        tmp_path, kind):
    """The payload's grant_id names nothing a store reads."""
    log = EventLog(tmp_path / "log.jsonl")
    first = _issue(kind, log)
    payload = dict(_another(first, grant_id=KeyError, issued_seq=1),
                   grant_id="g2")
    log.append(actor="root", action=first.action, target="t1",
               payload=payload)
    assert _refused(kind, log)
    recon = rc.reconstruct_subsystems(log)
    assert any("names no grant_id" in a for a in recon.anomalies), \
        recon.anomalies
    assert "g2" not in _table(kind, recon)


@pytest.mark.parametrize("kind", KINDS)
def test_a_grant_naming_no_position_is_refused_by_both(tmp_path, kind):
    """Under its own digest, at seq 0: the secret store refuses a grant
    naming no position, and the egress authority refuses it as a body whose
    digest is not the grant's, which names one."""
    log = EventLog(tmp_path / "log.jsonl")
    first = _issue(kind, log)
    scratch = EventLog(tmp_path / "other.jsonl")
    scratch.append(actor="root", action=first.action, target="t1",
                   payload=_another(first, issued_seq=KeyError))
    assert scratch.read()[-1].seq == 0
    assert _refused(kind, scratch)
    recon = rc.reconstruct_subsystems(scratch)
    assert any("predate its own record" in a for a in recon.anomalies), \
        recon.anomalies
    assert "g1" not in _table(kind, recon)


@pytest.mark.parametrize("kind, field, value", [
    ("network", "hosts", ["EXAMPLE.org"]),
    ("secret", "purposes", ["sign", "auth"]),
], ids=["network", "secret"])
def test_a_grant_not_in_its_stores_form_is_refused_by_both(tmp_path, kind,
                                                            field, value):
    """Under the digest of the grant its store reads from it, which is not
    its own: the store took it, as another grant than its record states."""
    log = EventLog(tmp_path / "log.jsonl")
    first = _issue(kind, log)
    body = dict(first.payload["grant"], grant_id="g2", issued_seq=1,
                **{field: value})
    read = (N if kind == "network" else SS).grant_from_record(body)
    assert read.body() != body
    log.append(actor="root", action=first.action, target="t1",
               payload=dict(first.payload, grant=body,
                            grant_digest=read.digest()))
    assert _refused(kind, log)
    recon = rc.reconstruct_subsystems(log)
    assert any("states a digest that is not its body's" in a
               for a in recon.anomalies), recon.anomalies
    assert "g2" not in _table(kind, recon)


# ------------------- AUD-107: a grant read by every rule its store reads by
#
# Each grant store refuses a body its parse does not take -- an unknown or
# missing field, a scheme, port, method, address class, pinned address or
# path it does not take, an expiry before the start -- and one not in the
# form its issue() writes. The second reader asked a body its digest, its
# id and its position, and nothing of its content: it held, without a word,
# grants both stores refuse. And the egress authority held a record to its
# form by Python's equality, in which 1 is True, so a body naming
# allow_unpinned_addresses 1, under the digest of the grant read from it,
# was taken by the egress authority and refused by the second reader. (The
# secret store converts none of its fields on the way in; its equality is
# its bytes.)

import ipaddress  # noqa: E402
from pathlib import PurePosixPath  # noqa: E402

_EG = N.grant(grant_id="g1", subject="ann", task_id="t1", tool_id="fetch",
              schemes=["https"], hosts=["example.org"], ports=[443],
              methods=["GET"]).body()
_SG = SS.grant(grant_id="g1", subject="ann", task_id="t1", tool_id="fetch",
               secret_id="api-key", purposes=["auth"]).body()


def _both(tmp_path, kind, body, stated=None):
    """``body`` appended at seq 0 under ``stated``, its own digest by
    default: whether its store refuses the history, and what the second
    reader makes of it."""
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="root", action=f"{kind}.grant", target="t1",
               payload={"grant": body, "grant_digest":
                        digest(body) if stated is None else stated})
    return _refused(kind, log), rc.reconstruct_subsystems(log)


@pytest.mark.parametrize("kind, change", [
    ("network", {"ports": [70000]}),
    ("network", {"ports": [0]}),
    ("network", {"ports": [443, 80]}),
    ("network", {"ports": [443, 443]}),
    ("network", {"hosts": ["EXAMPLE.org"]}),
    ("network", {"hosts": [" example.org"]}),
    ("network", {"hosts": ["example.org."]}),
    ("network", {"hosts": ["a.*.example.org"]}),
    ("network", {"hosts": ["*"]}),
    ("network", {"hosts": ["a..org"]}),
    ("network", {"schemes": ["ftp"]}),
    ("network", {"methods": ["FETCH"]}),
    ("network", {"paths": ["/a/../b"]}),
    ("network", {"paths": ["/a/"]}),
    ("network", {"addresses": ["1.2.3.256"]}),
    ("network", {"addresses": ["01.2.3.4"]}),
    ("network", {"addresses": ["\u0661.2.3.4"]}),
    ("network", {"addresses": ["fe80::1%"]}),
    ("network", {"addresses": ["fe80::1%a/b"]}),
    ("network", {"addresses": ["1:2:3:4::5:6:7:8"]}),
    ("network", {"addresses": ["12345::"]}),
    ("network", {"address_classes": ["public"]}),
    ("network", {"allow_unpinned_addresses": 1}),
    ("network", {"direction": "INGRESS"}),
    ("network", {"expires_after_seq": True}),
    ("network", {"issued_seq": 0.0}),
    ("network", {"note": "x"}),
    ("secret", {"purposes": ["sign", "auth"]}),
    ("secret", {"purposes": []}),
    ("secret", {"purposes": [""]}),
    ("secret", {"purposes": "ab"}),
    ("secret", {"issued_seq": 0.0}),
    ("secret", {"secret_id": ""}),
    ("secret", {"note": "x"}),
], ids=lambda v: v if isinstance(v, str) else "-".join(f"{k}" for k in v))
def test_a_grant_its_store_does_not_read_is_refused_by_both(
        tmp_path, kind, change):
    body = dict(_EG if kind == "network" else _SG, **change)
    refused, recon = _both(tmp_path, kind, body)
    assert refused
    assert any("not one its store reads" in a for a in recon.anomalies), \
        recon.anomalies
    assert "g1" not in _table(kind, recon)


@pytest.mark.parametrize("value", [1, 0, 1.0, 0.0, -0.0])
def test_a_body_naming_a_number_for_a_bool_is_refused_by_both(tmp_path,
                                                             value):
    """Under the digest of the grant its store reads from it, in which
    allow_unpinned_addresses is the bool the number equals: the egress
    authority, holding the record to that grant's body by Python's
    equality, took it."""
    body = dict(_EG, allow_unpinned_addresses=value)
    read = N.grant_from_record(body)
    assert read.body()["allow_unpinned_addresses"] is bool(value)
    refused, recon = _both(tmp_path, "network", body, read.digest())
    assert refused
    assert any("states a digest that is not its body's" in a
               for a in recon.anomalies), recon.anomalies
    assert "g1" not in recon.net_grants


@pytest.mark.parametrize("kind", KINDS)
def test_a_grant_expiring_before_it_is_issued_is_refused_by_both(tmp_path,
                                                                 kind):
    """Issued at seq 1, expiring after seq 0: never in force, and refused
    by each store's grant()."""
    log = EventLog(tmp_path / "log.jsonl")
    first = _issue(kind, log)
    log.append(actor="root", action=first.action, target="t1",
               payload=_another(first, grant_id="g2", issued_seq=1,
                                expires_after_seq=0))
    assert log.read()[-1].seq == 1
    assert _refused(kind, log)
    recon = rc.reconstruct_subsystems(log)
    assert any("not one its store reads" in a for a in recon.anomalies), \
        recon.anomalies
    assert "g2" not in _table(kind, recon)


def test_the_names_the_second_reader_restates_are_its_stores():
    """The fields, schemes, methods, address classes and direction each
    store takes, restated where the second reader may not import them."""
    assert rc._GRANT_FIELDS["network"] == set(
        N.EgressGrant.__dataclass_fields__)
    assert rc._GRANT_FIELDS["secret"] == set(
        SS.SecretGrant.__dataclass_fields__)
    assert rc._GRANT_SCHEMES == set(N.DEFAULT_PORTS)
    assert rc._GRANT_METHODS == N.METHODS
    assert rc._GRANT_CLASSES == {c.value for c in N.AddressClass}
    assert [d.value for d in N.Direction] == ["EGRESS"]
    assert N.NEVER_EXPIRES == SS.NEVER_EXPIRES == -1


@pytest.mark.parametrize("kind, change", [
    ("network", {}),
    ("network", {"hosts": ["*.example.org", "example.org"],
                 "ports": [1, 443, 65535], "schemes": ["http", "https"],
                 "methods": ["DELETE", "GET", "HEAD", "OPTIONS", "PATCH",
                             "POST", "PUT"],
                 "paths": ["/", "//a", "/a/b"],
                 "addresses": ["1.2.3.4", "::ffff:1.2.3.4", "fe80::1%eth0"],
                 "address_classes": ["LOOPBACK", "PRIVATE", "PUBLIC",
                                     "SPECIAL"],
                 "allow_unpinned_addresses": True,
                 "expires_after_seq": 9}),
    ("network", {"expires_after_seq": -1.0}),
    ("secret", {}),
    ("secret", {"purposes": ["auth", "sign"], "expires_after_seq": 0}),
], ids=["network", "network-full", "network-never-as-float", "secret",
        "secret-full"])
def test_a_grant_its_store_reads_is_taken_by_both(tmp_path, kind, change):
    """Control: at the bounds and in the forms each store reads."""
    body = dict(_EG if kind == "network" else _SG, **change)
    refused, recon = _both(tmp_path, kind, body)
    assert not refused
    assert not recon.anomalies, recon.anomalies
    assert _table(kind, recon)["g1"]["digest"] == digest(body)


_POOL = {
    "network": {
        "schemes": [["https"], ["http", "https"], ["https", "http"],
                    ["HTTPS"], ["ftp"], [], "https", [1]],
        "hosts": [["example.org"], ["EXAMPLE.org"], ["example.org."],
                  [" example.org"], ["*.example.org"], ["a.*.org"], ["*"],
                  ["a..org"], [], ["a.org", "b.org"], ["b.org", "a.org"],
                  ["a.org", "a.org"], [""], [7]],
        "ports": [[443], [80, 443], [443, 80], [443, 443], [0], [65536],
                  [True], [443.0], [], 443],
        "methods": [["GET"], ["get"], ["GET", "POST"], ["POST", "GET"],
                    ["FETCH"], []],
        "paths": [[], ["/"], ["/a"], ["/a/"], ["//a"], ["///a"],
                  ["/a/./b"], ["/a/../b"], ["a"], ["/b", "/a"],
                  ["/a", "/b"], "/a", {"/a": 1}],
        "address_classes": [["PUBLIC"], ["public"], ["LOOPBACK", "PUBLIC"],
                            ["PUBLIC", "LOOPBACK"], [], ["OTHER"]],
        "addresses": [[], ["1.2.3.4"], ["1.2.3.999"], ["::1"],
                      ["fe80::1%eth0"], ["01.2.3.4"],
                      ["1.2.3.4", "::1"], ["::1", "1.2.3.4"],
                      ["1.2.3.4/32"], [":::1"]],
        "allow_unpinned_addresses": [False, True, 0, 1, 0.0, -0.0, 1.0,
                                     "yes", None],
        "issued_seq": [0, 0.0, -0.0, True, False, "0", 1, -1],
        "expires_after_seq": [-1, -1.0, 0, 5, True, "5", -2],
        "direction": ["EGRESS", "INGRESS", "egress"],
        "subject": ["ann", "", 7],
    },
    "secret": {
        "purposes": [["auth"], ["auth", "sign"], ["sign", "auth"],
                     ["auth", "auth"], [""], [], "auth", [7], ("auth",)],
        "secret_id": ["api-key", "", None],
        "issued_seq": [0, 0.0, -0.0, True, False, "0", 1, -1],
        "expires_after_seq": [-1, -1.0, 0, 5, True, "5", -2],
        "subject": ["ann", "", 7],
    },
}


@pytest.mark.parametrize("kind", KINDS)
def test_the_second_reader_takes_the_grants_its_store_takes(tmp_path, kind):
    """AUD-107. Bodies drawn from the near misses of each rule, one to
    three fields changed, a field added or one taken away, each stated
    under its own digest or under the digest of the grant its store reads
    from it: the store refuses the history exactly when the second reader
    reports the grant and holds nothing."""
    from hypothesis import given, settings
    from hypothesis import strategies as st

    pool = _POOL[kind]
    base = _EG if kind == "network" else _SG
    change = st.sampled_from(sorted(pool)).flatmap(
        lambda k: st.tuples(st.just(k), st.sampled_from(pool[k])))
    runs = {"n": 0}

    @settings(max_examples=600, deadline=None, derandomize=True,
              database=None)
    @given(st.lists(change, min_size=1, max_size=3),
           st.sampled_from(("own", "read", "extra", "missing")))
    def agree(changes, how):
        body = dict(base, **dict(changes))
        if how == "extra":
            body["note"] = "x"
        elif how == "missing":
            body.pop(sorted(body)[runs["n"] % len(body)])
        stated = digest(body)
        if how == "read":
            try:
                stated = (N if kind == "network"
                          else SS).grant_from_record(body).digest()
            except (N.NetworkError, SS.SecretError):
                pass
        runs["n"] += 1
        d = tmp_path / f"case-{runs['n']}"
        d.mkdir()
        refused, recon = _both(d, kind, body, stated)
        held = "g1" in _table(kind, recon)
        assert refused is not held, (body, stated, recon.anomalies)
        assert bool(recon.anomalies) is refused, recon.anomalies

    agree()


_IP_PARTS = ("1", "0", "00", "01", "255", "256", "1234", "12345", "ffff",
             "FFFF", "g", ".", ":", "::", "%", "eth0", "/", "a", "",
             "\u0661", "\u00b2")


def test_the_second_reader_reads_an_ip_literal_as_ipaddress_does():
    """AUD-107. Restated without the module: on strings made of the
    parts of IPv4 and IPv6 literals, scopes and slashes among them, the
    second reader takes the literals ipaddress takes."""
    from hypothesis import given, settings
    from hypothesis import strategies as st

    def takes(s):
        try:
            ipaddress.ip_address(s)
        except ValueError:
            return False
        return True

    @settings(max_examples=3000, deadline=None, derandomize=True,
              database=None)
    @given(st.lists(st.sampled_from(_IP_PARTS), max_size=12).map("".join))
    def agree(s):
        assert rc._grant_ip(s) is takes(s), repr(s)

    agree()
    for s in ("1.2.3.4", "::", "::1", "1::", "fe80::1%eth0",
              "::ffff:1.2.3.4", "1:2:3:4:5:6:7:8", "1:2:3:4:5:6:1.2.3.4"):
        assert rc._grant_ip(s) and takes(s), s


_PATH_PARTS = ("/", "//", "a", "b", ".", "..", "\\", " ")


def test_the_second_reader_keeps_a_path_as_its_store_does():
    """AUD-107. Restated without pathlib: a path prefix is in its store's
    form exactly when the store takes it and keeps it as it is."""
    from hypothesis import given, settings
    from hypothesis import strategies as st

    def kept(p):
        try:
            return N._normalise_paths([p]) == (p,)
        except N.NetworkError:
            return False

    @settings(max_examples=2000, deadline=None, derandomize=True,
              database=None)
    @given(st.lists(st.sampled_from(_PATH_PARTS), max_size=8).map("".join))
    def agree(p):
        assert rc._grant_path(p) is kept(p), repr(p)

    agree()
    assert PurePosixPath("//a").as_posix() == "//a"
    assert rc._grant_path("//a") and not rc._grant_path("///a")


_HOST_PARTS = ("a", "B", ".", "*", " ", "İ", "-", "")


def test_the_second_reader_keeps_a_host_as_its_store_does():
    """AUD-107. A host pattern is in its store's form exactly when the
    store takes it and keeps it as it is."""
    from hypothesis import given, settings
    from hypothesis import strategies as st

    def kept(h):
        try:
            return N._normalise_hosts([h]) == (h,)
        except N.NetworkError:
            return False

    @settings(max_examples=2000, deadline=None, derandomize=True,
              database=None)
    @given(st.lists(st.sampled_from(_HOST_PARTS), max_size=8).map("".join))
    def agree(h):
        assert rc._grant_host(h) is kept(h), repr(h)

    agree()


# ------------------- AUD-109: a use judged where its record lands
#
# The read path, the egress authority and the secret store each decide a
# recorded use under the writer lock, folded through the log's head, and
# write the record of the use after the head. Each judged the grant AT the
# head, so a grant expiring there allowed a use whose record lands past its
# end -- which the second reader, judging a use at its record's own position
# (D-2026-156), reported. Each now judges the use where its record lands.

from agent_substrate.capability import CapabilityLedger  # noqa: E402
from agent_substrate.readpath import (  # noqa: E402
    GovernedReader, ReadDenied, ReadRequest)

USES = ("read", "egress", "secret")
#: ``edge``: the head stands at the grant's last position, so the use's
#: record would land past it; ``inside``: one position earlier.
WHERE = {"edge": 0, "inside": 1}


def _use_at(tmp_path, use, where):
    """A grant expiring after seq 3, issued through its store at seq 1 --
    after the capability ledger's root record, or another grant -- other
    grants after it, and the head at 3 - WHERE[where] when the use is
    decided. Returns (what the writer did, the log)."""
    end, back = 3, WHERE[where]
    log = EventLog(tmp_path / "log.jsonl")
    if use == "read":
        (tmp_path / "root").mkdir()
        (tmp_path / "root" / "a.txt").write_bytes(b"content")
        led = CapabilityLedger(log).load()     # its root record is seq 0

        def grant(cid, expires=C.NEVER_EXPIRES):
            led.issue(C.issue(capability_id=cid, subject="ann",
                              action=C.Action.READ_PATHS, task_id="t1",
                              scope=("ws/",), issued_seq=len(log.read()),
                              expires_after_seq=expires), actor="root")
        grant("c1", end)
        for n in range(2 - back):
            grant(f"x{n}")
        assert log.read()[-1].seq == end - back
        with GovernedReader(log, root_id="ws", root_path=tmp_path / "root",
                            capabilities=led) as r:
            try:
                r.read(ReadRequest(actor="ann", task_id="t1", root_id="ws",
                                   resource="a.txt", purpose="test"),
                       capability_id="c1")
            except ReadDenied:
                return "refused", log
        return "used", log
    if use == "egress":
        na = N.NetworkAuthority(log).load()

        def grant(gid, expires=N.NEVER_EXPIRES):
            na.issue(N.grant(grant_id=gid, subject="ann", task_id="t1",
                             tool_id="fetch", schemes=["https"],
                             hosts=["example.org"], ports=[443],
                             methods=["GET"], expires_after_seq=expires),
                     actor="root")
        grant("x9")
        grant("g1", end)
        for n in range(2 - back):
            grant(f"x{n}")
        assert log.read()[-1].seq == end - back
        req = N.NetworkRequest(actor="ann", task_id="t1", tool_id="fetch",
                               target=N.parse_target("https://example.org/"))
        d = na.record(req, na.authorize(req, grant_id="g1"), actor="ann")
        return ("used" if d.allowed else "refused"), log
    st = SS.SecretStore(log=log).load()
    ref = st.register("api-key", "v" * 24)

    def grant(gid, expires=SS.NEVER_EXPIRES):
        st.issue(SS.grant(grant_id=gid, subject="ann", task_id="t1",
                          tool_id="fetch", secret_id="api-key",
                          purposes=["auth"], expires_after_seq=expires),
                 actor="root")
    grant("x9")
    grant("g1", end)
    for n in range(2 - back):
        grant(f"x{n}")
    assert log.read()[-1].seq == end - back
    try:
        st.resolve(ref, grant_id="g1", actor="ann", task_id="t1",
                   tool_id="fetch", purpose="auth").reveal()
    except SS.SecretExpired:
        return "refused", log
    return "used", log


@pytest.mark.parametrize("use", USES)
def test_a_use_whose_record_would_land_past_its_grant_is_refused(tmp_path,
                                                                 use):
    """At the grant's last position: the use would be recorded after it."""
    did, log = _use_at(tmp_path, use, "edge")
    assert did == "refused"
    last = log.read()[-1]
    if use == "secret":
        assert last.action == "secret.grant"       # nothing was revealed
    else:
        assert last.seq == 4 and not last.payload.get("allowed")
    recon = rc.reconstruct_subsystems(log)
    assert not recon.anomalies, recon.anomalies


@pytest.mark.parametrize("use", USES)
def test_a_use_recorded_at_its_grants_last_position_is_taken_by_both(
        tmp_path, use):
    """Control: one position earlier the record lands at the grant's last
    position, and both readers take it."""
    did, log = _use_at(tmp_path, use, "inside")
    assert did == "used"
    last = log.read()[-1]
    assert last.seq == 3 and last.action in (
        "file.read", "network.request", "secret.access")
    recon = rc.reconstruct_subsystems(log)
    assert not recon.anomalies, recon.anomalies
