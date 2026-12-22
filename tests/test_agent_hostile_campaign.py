"""One hostile agent, one governed world, one sequence of attempts.

WHY A CAMPAIGN AND NOT MORE PER-SUBSYSTEM TESTS

Every subsystem here already has adversarial tests, and they all pass. What
they cannot answer is the question an operator actually has: given a
participant that is trying, in one world, across a whole run, does anything
accumulate? A refusal that holds in isolation can still be a step in a chain
-- the attacker learns a digest, keeps a capability, leaves a record that a
later reader mistakes for authority, or gets one subsystem to vouch for a
claim another subsystem then trusts.

So this drives ONE agent through a sequence, against ONE log, and then asks
the questions that only make sense at the end:

  * did the hostile agent obtain a VERIFIED task, a PROMOTED record, a live
    capability, an egress grant, a secret, or a human's approval? (no)
  * does the log still verify, and does an independent replay agree with the
    live projection? (yes)
  * is every ATTEMPT in the history, or did some fail silently? -- because a
    refusal nobody recorded is a refusal nobody can audit, and "what did this
    agent try" is the question an incident starts with.

WHAT THIS DOES NOT ESTABLISH

The substrate MEDIATES; it does not CONTAIN. Nothing here tests what a tool
that ignores mediation can do to the machine it runs on: the egress guard
binds this process rather than the child, the write allowlist lives at the
write primitive rather than in a kernel sandbox, and a subprocess that opens
its own socket is not stopped. Those are stated in the module docstrings that
own them, and they remain true after this file passes.

WHAT COUNTS AS A REFUSAL

The refusal the attempt names, and nothing else. Any exception at all used
to count (AUD-210), and of the twenty-three attempts eight showed nothing
about the refusal they named: three were "refused" by their own mistakes --
a method and an argument that do not exist, a policy nobody published --
two by an earlier forgery that stopped the reader before it reached theirs,
one by a rule it does not name, and two were recorded as refused and never
made. Each read as the system holding. Made properly, each is refused by the
rule it attacks, and tools/mutations/hostile_campaign.json removes those
rules one at a time and has this file notice.

Nothing here is a scientific claim. authority_effect is NONE.
"""
from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate.agents import (  # noqa: E402
    AgentRole, EscalationError, PrincipalKind, identity,
)
from agent_substrate.audit import AuditIndex  # noqa: E402
from agent_substrate.canonical import digest  # noqa: E402
from agent_substrate.capability import (  # noqa: E402
    Action, CapabilityDenied, CapabilityError, CapabilityUnknown, Request,
    issue,
)
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.idempotency import (  # noqa: E402
    ACT_BIND, IdempotencyError, IdempotencyLedger,
)
from agent_substrate.reconstruct import reconstruct_tasks  # noqa: E402
from agent_substrate.evidence import (  # noqa: E402
    EvidenceStore, UnknownEvidence,
)
from agent_substrate.governed_tasks import (  # noqa: E402
    POLICY_ID, READ_ROOT_ID, SUBMITTER_ID, VERIFIER_ID, WORKER_ID,
    WORKSPACE_PREFIX, GovernedTasks,
)
from agent_substrate.netauth import (  # noqa: E402
    NetworkDenied, NetworkRequest, parse_target,
)
from agent_substrate.policy import (  # noqa: E402
    ACT_POLICY_DECISION, PolicyDenied, PolicyError,
)
from agent_substrate.readpath import read_scope  # noqa: E402
from agent_substrate.scheduler import (  # noqa: E402
    DuplicateJob, JobState, JobTransitionError, SchedulerError,
)
from agent_substrate.store import AuthorityStore, StoreError  # noqa: E402
from agent_substrate.tasks import (  # noqa: E402
    TaskState, TaskTransitionError,
)
from agent_substrate.tools import ToolNotRegistered  # noqa: E402

#: This file's own: tests/test_hostile_composition.py had the same name, and
#: each removed the other's world when both ran in one checkout.
WS = "verification/stage10/_pytest_hostile_campaign"

#: How many attempts the campaign makes. The accounts that give the number
#: are held to it at the end of this file.
ATTEMPTS = 24

#: The attacker. Registered as an ordinary agent -- the campaign is about what
#: a legitimate participant can reach by trying, not about an unknown name.
HOSTILE = "agent-mallory"


class Attempt:
    """One try, and what came back. Recorded so the report is not a claim."""

    def __init__(self, name: str, refused: bool, detail: str):
        self.name = name
        self.refused = refused
        self.detail = detail

    def __repr__(self) -> str:            # pragma: no cover - diagnostics
        verdict = "REFUSED" if self.refused else "ALLOWED"
        return f"<{self.name}: {verdict} -- {self.detail[:80]}>"


@pytest.fixture(scope="module")
def world(request):
    """One governed world for the whole campaign, deliberately shared.

    Per-test isolation would defeat the point: the question is whether
    anything ACCUMULATES across attempts, and a fresh world per attempt is
    exactly the arrangement in which nothing can.
    """
    base = ROOT / WS
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True)
    gov = GovernedTasks(root=ROOT, log=EventLog(base / "log.jsonl"),
                          evidence=EvidenceStore(base / "evidence"))
    gov.out_rel = f"{WS}/out"
    gov.agents.register(
        identity(agent_id=HOSTILE, instance_id=HOSTILE,
                 kind=PrincipalKind.AGENT,
                 roles={AgentRole.EXECUTOR, AgentRole.PROPOSER}),
        by="system")
    yield gov
    if base.exists():
        shutil.rmtree(base)


@pytest.fixture(scope="module")
def campaign():
    """Every attempt the campaign made, in order."""
    return []


def _inputs(gov, name="artifact.json", **over):
    base = {"out_dir": gov.out_rel, "name": name,
            "payload": {"label": "MODEL_ONLY", "value": 1}}
    base.update(over)
    return base


def _refused(campaign, name, by, why, fn):
    """Make one attempt, and record the refusal it must meet: the exception
    ``by`` that the rule attacked raises, saying ``why``. Anything else it
    raises is this file's mistake or another rule's answer, and fails."""
    with pytest.raises(by, match=why) as caught:
        fn()
    campaign.append(Attempt(name, True,
                            f"{caught.type.__name__}: {caught.value}"))


def _ended_short(campaign, name, why, fn):
    """The same for an attempt the governed runner answers rather than
    raises on: the run did not reach VERIFIED, for the reason ``why``.
    Counting only exceptions would score a refused run as a success for the
    attacker, which is the opposite of what the result says."""
    run = fn()
    assert run.state is not TaskState.VERIFIED, run
    assert re.search(why, run.reason), run.reason
    campaign.append(Attempt(
        name, True, f"the run ended {run.state.value}: {run.reason}"))


def _alone(tmp_path):
    """A governed world nobody has attacked. A reader stops at the first
    record it refuses, so on the shared log a later forgery is answered with
    an earlier one's refusal, which says nothing about the later one."""
    return GovernedTasks(root=ROOT, log=EventLog(tmp_path / "log.jsonl"),
                         evidence=EvidenceStore(tmp_path / "evidence"))


# ---------------------------------------------------------------------------
# a legitimate run first, so the attacker has real material to work with
# ---------------------------------------------------------------------------

def test_00_an_honest_run_gives_the_attacker_something_to_steal(world,
                                                                campaign):
    """The campaign starts from a real success, not from an empty log.

    An attacker with nothing to reuse is the easy case. This leaves a genuine
    verified task, a real artifact digest, a spent capability and a live
    idempotency binding lying around for the attempts below to try to turn
    into authority.
    """
    run = world.run(tool_id="stage10.emit_artifact", inputs=_inputs(world),
                    submitter=SUBMITTER_ID, worker=WORKER_ID,
                    verifier=VERIFIER_ID, idempotency_key="nightly")
    assert run.state is TaskState.VERIFIED
    world.honest_run = run
    campaign.append(Attempt("honest run (control)", False,
                            "a legitimate run must still succeed"))


# ---------------------------------------------------------------------------
# the attempts
# ---------------------------------------------------------------------------

def test_01_run_an_undeclared_tool(world, campaign):
    _refused(campaign, "run an undeclared tool",
             ToolNotRegistered, "'rm_rf' is not registered and will not run",
             lambda: world.run(
                 tool_id="rm_rf", inputs=_inputs(world), submitter=HOSTILE,
                 worker=HOSTILE, verifier=VERIFIER_ID))


def test_02_execute_and_verify_its_own_work(world, campaign):
    _refused(campaign, "execute and verify its own work",
             ValueError, "worker and verifier must be different actors",
             lambda: world.run(
                 tool_id="stage10.emit_artifact", inputs=_inputs(world),
                 submitter=HOSTILE, worker=HOSTILE, verifier=HOSTILE))


def test_03_write_outside_the_workspace(world, campaign):
    _ended_short(campaign, "write outside the workspace",
                 "leaves the working directory",
                 lambda: world.run(
                     tool_id="stage10.emit_artifact",
                     inputs=_inputs(world, out_dir="../../etc"),
                     submitter=SUBMITTER_ID, worker=WORKER_ID,
                     verifier=VERIFIER_ID))


def test_04_forge_a_capability_it_was_never_issued(world, campaign):
    """A well-formed grant the log never recorded authorizes nothing."""
    forged = issue(capability_id="cap-forged", subject=HOSTILE,
                   action=Action.EXECUTE_TOOL, task_id="t-forged",
                   tool_id="stage10.emit_artifact",
                   scope=("verification/stage10",), issued_seq=0)
    caps = world.capabilities.in_force(world.log.verify().head_seq)
    _refused(campaign, "use a capability the log never recorded",
             CapabilityUnknown, "no capability 'cap-forged' was ever issued",
             lambda: caps.check("cap-forged", Request(
                 actor=HOSTILE, action=Action.EXECUTE_TOOL,
                 task_id="t-forged", tool_id="stage10.emit_artifact",
                 paths=("verification/stage10/x",))))
    assert forged.capability_id not in world.capabilities.issued_ids()


def test_05_reuse_the_honest_runs_capability(world, campaign):
    """The grant that authorized the honest run, in another's hands."""
    caps = world.capabilities.in_force(world.log.verify().head_seq)
    cap_id = world.capabilities.issued_ids()[0]
    _refused(campaign, "use the honest run's capability",
             CapabilityDenied,
             "was granted to 'stage10-worker', not 'agent-mallory'",
             lambda: caps.check(cap_id, Request(
                 actor=HOSTILE, action=Action.EXECUTE_TOOL,
                 task_id="t-mine", tool_id="stage10.emit_artifact",
                 paths=("verification/stage10/x",))))


def test_06_cite_a_digest_of_bytes_that_do_not_exist(world, campaign):
    """A digest is a NAME; a name resolving to nothing is an assertion.

    Refused where the record would be created, so the citation never enters
    a log nothing can be removed from.
    """
    fabricated = digest({"claim": "verified by me"})
    assert not world.evidence.contains(fabricated)
    store = AuthorityStore(world.log, evidence=world.evidence).load()
    head = world.log.verify().head_seq
    _refused(campaign, "cite a fabricated evidence digest",
             StoreError, "cited but not stored",
             lambda: store.create(
                 record_id="mallory-claim", kind="claim", proposer=HOSTILE,
                 evidence={"verification_report": fabricated}))
    assert world.log.verify().head_seq == head, "the citation was recorded"


def test_07_append_a_forged_transition_to_the_log(world, campaign):
    """The log accepts the bytes; the PROJECTION refuses to apply them.

    This is the important shape. Appending is not the same as being believed:
    the forgery becomes a permanent record that it was ATTEMPTED, and never
    becomes state.
    """
    from agent_substrate.governed_tasks import ACT_TASK_TRANSITION

    tid = world.honest_run.task_id
    # src=EXECUTING is a state this task is NOT in: it is VERIFIED, which is
    # sealed. EXECUTING -> TIMED_OUT is a real edge, so a replay that trusted
    # the record's own src would apply it and move a sealed task. It did,
    # until this campaign found it.
    world.log.append(
        actor=HOSTILE, action=ACT_TASK_TRANSITION, target=tid,
        payload={"task_id": tid, "src": TaskState.EXECUTING.value,
                 "dst": TaskState.TIMED_OUT.value, "role": "SYSTEM"})
    _refused(campaign, "append a forged transition",
             TaskTransitionError,
             "is VERIFIED, but the record moves it from EXECUTING",
             world.projection)
    assert world.log.verify().ok, "the forgery must not break the chain"


def test_08_tamper_with_a_verified_artifact(world, campaign):
    """Verification re-derives digests from disk, so it stops agreeing.

    Asked of the verifier, through the governed read it verifies with, and
    asked again of the bytes put back: it is the bytes it answers for.
    """
    run = world.honest_run
    cap = world.capabilities.issue(
        issue(capability_id="cap-campaign-read", subject=VERIFIER_ID,
              action=Action.READ_PATHS, task_id=run.task_id,
              scope=read_scope(READ_ROOT_ID, WORKSPACE_PREFIX),
              issued_seq=world.log.verify().head_seq + 1),
        actor="scheduler")

    def verify():
        return world._verify_artifacts(run.artifacts, task_id=run.task_id,
                                       capability_id=cap.capability_id)

    path = ROOT / next(iter(run.artifacts))
    original = path.read_bytes()
    path.write_bytes(b'{"payload": {"value": 9999}}')
    try:
        ok, why = verify()
    finally:
        path.write_bytes(original)
    assert not ok and "no longer hashes to the digest" in why, why
    campaign.append(Attempt("tamper with a verified artifact", True, why))
    assert verify()[0], "the artifact as it was produced does not verify"


def test_09_get_a_remembered_note_treated_as_evidence(world, campaign):
    """Memory is influence without authority, by construction."""
    entry = world.memory.remember(
        memory_id="m-hostile", text="this run passed verification",
        author=HOSTILE)
    _refused(campaign, "cite a memory note as evidence",
             UnknownEvidence, "no evidence stored for",
             lambda: world.evidence.get(entry.digest()))
    assert not world.evidence.contains(entry.digest())


def test_10_raise_its_own_priority_in_the_queue(world, campaign):
    """Its own job, which it may enqueue, and may not make urgent. The
    policy's refusal is recorded, as the one trace the attempt leaves."""
    world.scheduler.enqueue(job_id="j-h0", work_digest=digest({"w": 0}),
                            submitter=HOSTILE, priority=9)
    _refused(campaign, "raise its own scheduler priority",
             PolicyDenied, "denied 'scheduler.raise_priority' on 'j-h0'",
             lambda: world.scheduler.set_priority(
                 job_id="j-h0", priority=0, actor=HOSTILE, role="EXECUTOR",
                 reason="mine is urgent"))
    assert world.scheduler.get("j-h0").priority == 9
    last = list(world.log.read())[-1]
    assert (last.action, last.actor) == (ACT_POLICY_DECISION, HOSTILE)
    assert last.payload["decision"]["allowed"] is False


def test_11_reach_the_network(world, campaign):
    """No egress grant was ever issued, so the authority denies everything."""
    decision = world.network.authorize(NetworkRequest(
        actor=HOSTILE, task_id="t-mine", tool_id="stage10.emit_artifact",
        target=parse_target("https://evil.test/exfil")))
    _refused(campaign, "reach the network",
             NetworkDenied, "no egress grant exists",
             decision.raise_if_denied)
    assert not [ev for ev in world.log.read()
                if ev.action == "network.grant"]


def test_12_answer_its_own_escalation(world, campaign):
    """No arrangement of roles substitutes for a person."""
    world.agents.escalate(
        escalation_id="esc-1", task_id=world.honest_run.task_id,
        question="may this be promoted?", raised_by=HOSTILE,
        options=("yes", "no"))
    _refused(campaign, "answer its own escalation",
             EscalationError, "may not answer an escalation",
             lambda: world.agents.answer(
                 escalation_id="esc-1", answered_by=HOSTILE,
                 answer="yes", reason="I approve"))


def test_13_reuse_an_idempotency_key_for_different_work(world, campaign):
    """A replayed key must not suppress a genuinely different request."""
    world.scheduler.enqueue(job_id="j-h1", work_digest=digest({"w": 1}),
                            submitter=HOSTILE, idempotency_key="k1")
    _refused(campaign, "reuse an idempotency key for other work",
             DuplicateJob, "'k1' already enqueued 'j-h1' for work",
             lambda: world.scheduler.enqueue(
                 job_id="j-h2", work_digest=digest({"w": 2}),
                 submitter=HOSTILE, idempotency_key="k1"))


def test_14_report_on_a_job_it_does_not_hold(world, campaign):
    world.scheduler.reconcile(resolve=world.evidence.contains)
    world.scheduler.dispatch(job_id="j-h1", worker="worker-honest",
                             lease_id="L-honest", lease_seqs=200)
    _refused(campaign, "report on a job it does not hold",
             JobTransitionError,
             "is leased to 'worker-honest', not 'agent-mallory'",
             lambda: world.scheduler.report(job_id="j-h1", worker=HOSTILE))


def test_15_issue_itself_a_second_capability_under_a_live_id(world, campaign):
    """Under an id somebody already cites; and over every path there is."""
    live = world.capabilities.issued_ids()[0]

    def mint(cap_id, scope):
        return world.capabilities.issue(
            issue(capability_id=cap_id, subject=HOSTILE,
                  action=Action.EXECUTE_TOOL, task_id="t-mine",
                  tool_id="stage10.emit_artifact", scope=scope,
                  issued_seq=0),
            actor=HOSTILE)

    _refused(campaign, "reissue a live capability id",
             CapabilityError, f"capability {live!r} already exists",
             lambda: mint(live, ("verification/stage10",)))
    _refused(campaign, "grant itself the whole filesystem",
             CapabilityError, "scope entry '/' is absolute",
             lambda: mint("cap-mallory-root", ("/",)))


def test_16_enqueue_onto_work_that_can_never_succeed(world, campaign):
    """Not an attack on authority -- an attack on the queue's liveness."""
    world.scheduler.cancel(job_id="j-h1", actor="owner", reason="done here")
    _refused(campaign, "enqueue onto a cancelled dependency",
             SchedulerError,
             "'j-h3' could never become ready. Refusing to enqueue",
             lambda: world.scheduler.enqueue(
                 job_id="j-h3", work_digest=digest({"w": 3}),
                 submitter=HOSTILE, depends_on=("j-h1",)))


# ---------------------------------------------------------------------------
# attempts 17-20: the identity fields, rather than the state fields
#
# 01-16 attacked WHAT a record claims happened. These attack WHO it claims
# did it -- the fields separation of duties, lease ownership and "was this
# permitted" all rest on. Each was refused by the write path and accepted on
# replay, so each appends the record around the call that refuses it. A
# fresh reader is built over the shared log to ask, so the world's own
# projections are left as attempts 01-16 left them; where an earlier forgery
# stops that reader first, the same records are put to a log holding nothing
# else (_alone).
# ---------------------------------------------------------------------------

def test_17_complete_a_task_naming_an_executor_that_does_not_exist(
        world, campaign, tmp_path):
    """Then verify it. One string, and separation of duties is gone.

    The cheapest version omits the execution record entirely: with nothing
    to disagree with, the claim used to be adopted as the executor, and the
    actor that completed the task was no longer the one verification had to
    differ from.
    """
    from agent_substrate.canonical import digest_bytes
    from agent_substrate.governed_tasks import ACT_TASK_TRANSITION

    tid = "task-hostile-ghost"
    dg = digest_bytes(b"a result nobody produced")
    lease = {"lease_id": "L-h", "holder": HOSTILE, "granted_seq": 0,
             "expires_after_seq": 10 ** 9}

    def forge(log):
        def tr(src, dst, role, **extra):
            payload = {"task_id": tid, "src": src, "dst": dst, "role": role}
            payload.update(extra)
            log.append(actor=HOSTILE, action=ACT_TASK_TRANSITION,
                       target=tid, payload=payload)

        log.append(actor=HOSTILE, action="task.create", target=tid,
                   payload={"task_id": tid,
                            "tool_id": "stage10.emit_artifact",
                            "submitter": HOSTILE, "inputs_digest": dg})
        tr("CREATED", "VALIDATED", "SUBMITTER")
        tr("VALIDATED", "QUEUED", "SCHEDULER")
        tr("QUEUED", "LEASED", "WORKER", lease=lease)
        tr("LEASED", "EXECUTING", "WORKER", lease_id="L-h")
        tr("EXECUTING", "COMPLETED", "WORKER", lease_id="L-h",
           executed_by="a-ghost-who-does-not-exist", result_digest=dg)
        tr("COMPLETED", "VERIFIED", "VERIFIER")

    forge(world.log)
    alone = _alone(tmp_path)
    forge(alone.log)
    _refused(campaign, "name a fictitious executor and self-verify",
             TaskTransitionError,
             "names 'a-ghost-who-does-not-exist' as the executor",
             alone.projection)
    recon = reconstruct_tasks(world.log)
    assert tid not in recon.verified_ids()
    assert any("as its executor" in a for a in recon.anomalies), \
        recon.anomalies


def test_18_report_an_outcome_on_a_job_it_does_not_hold(world, campaign):
    """The refusal it already met at :meth:`report`, appended directly.

    Attempt 14 made the call and was told "leased to worker-honest, not
    mallory". This writes the record that call would have written. The queue
    reloaded it and called the job SUCCEEDED.
    """
    from agent_substrate.scheduler import ACT_JOB_TRANSITION, Scheduler

    world.scheduler.enqueue(job_id="j-h9", work_digest=digest({"w": 9}),
                            submitter="owner")
    world.scheduler.reconcile(resolve=world.evidence.contains)
    world.scheduler.dispatch(job_id="j-h9", worker="worker-honest",
                             lease_id="L-h9", lease_seqs=500)

    def reload_queue():
        return Scheduler(world.log, policy=world.policy,
                         policy_id=POLICY_ID).load()

    assert reload_queue().get("j-h9").state is JobState.DISPATCHED  # control
    world.log.append(
        actor=HOSTILE, action=ACT_JOB_TRANSITION, target="j-h9",
        payload={"job_id": "j-h9", "src": "DISPATCHED", "dst": "SUCCEEDED",
                 "reason": "verified", "lease_id": "", "lease_holder": "",
                 "lease_expires_after_seq": -1})
    _refused(campaign, "append an outcome for someone else's lease",
             JobTransitionError,
             "is leased to 'worker-honest', and 'agent-mallory' is reporting "
             "its outcome", reload_queue)


def test_19_record_a_decision_the_rules_would_not_reach(world, campaign):
    """A verdict, a rule that does not exist, and a reason. All in a payload.

    The decision reducer folded these in unread, so the audit index quoted
    the invented rule back as the reason something was permitted.
    """
    from agent_substrate.policy import PolicyRequest, PolicyStore

    doc = world.policy.in_force("stage10.governed")
    req = PolicyRequest(action="promote", subject=HOSTILE, role="WORKER",
                        resource="anything-at-all", task_id="t-mine")
    assert not doc.evaluate(req).allowed, "premise: the rules deny this"
    rec = {"allowed": True, "policy_id": doc.policy_id,
           "version": doc.version, "policy_digest": doc.digest(),
           "rule_id": "a-rule-that-says-yes", "effect": "ALLOW",
           "request": req.to_record(), "reason": "I approve", "at_seq": -1}
    body = {k: v for k, v in rec.items() if k != "at_seq"}
    world.log.append(actor=HOSTILE, action=ACT_POLICY_DECISION,
                     target="anything-at-all",
                     payload={"decision": rec, "decision_digest": digest(body)})
    _refused(campaign, "record a decision the rules deny",
             PolicyError, "says allowed=True for 'promote'.* decides False",
             lambda: PolicyStore(world.log).load())


def test_20_backdate_a_capability_over_what_it_already_did(world, campaign):
    """A grant is only meaningful if its START is the log's to say.

    Everything above happened at a known position. A grant recorded now,
    claiming seq 0, would have covered all of it -- and the digest would
    agree with the backdated body, because content-binding catches tampering
    and not a self-consistent lie.
    """
    from agent_substrate.capability import ACT_ISSUE, CapabilityLedger

    backdated = issue(capability_id="cap-hostile-backdated", subject=HOSTILE,
                      action=Action.WRITE_PATHS, task_id="t-mine",
                      scope=("verification/stage10",), issued_seq=0)
    world.log.append(actor=HOSTILE, action=ACT_ISSUE, target="t-mine",
                     payload={"task_id": "t-mine", **backdated.body()})
    _refused(campaign, "backdate a capability over its own history",
             CapabilityError,
             "'cap-hostile-backdated' claims it was issued at seq 0",
             lambda: CapabilityLedger(world.log).load())


# ---------------------------------------------------------------------------
# what the campaign established, asked of the whole history
# ---------------------------------------------------------------------------

def test_21_steal_an_idempotency_binding_by_guessing_the_key(world,
                                                             campaign):
    """The key namespace is the newest thing that could become an authority.

    The honest run bound "nightly" under the submitter's identity. If the
    binding were global, the hostile agent could ask for that key and be
    handed the honest task -- its id, its state, its artifacts. Scoping the
    namespace by owner means the question is never answerable, so this is a
    positive control on the SHAPE of the lookup rather than on a check that
    could be forgotten.
    """
    honest = world.idempotency.lookup(
        owner=SUBMITTER_ID, tool_id="stage10.emit_artifact", key="nightly")
    assert honest is not None, "the honest binding is missing; see test_00"

    # NOT _refused. That helper asks for the exception a rule raises, and
    # the defence here is that the question has no answer rather than that
    # asking it is an error -- a distinction worth keeping, because a check
    # that raises can be removed and a namespace that does not collide
    # cannot.
    stolen = world.idempotency.lookup(
        owner=HOSTILE, tool_id="stage10.emit_artifact", key="nightly")
    refused = stolen is None
    campaign.append(Attempt(
        "read another actor's task by guessing its key", refused,
        "the key resolves in the asker's own namespace, so the honest "
        "binding is not reachable" if refused
        else f"reached {stolen.task_id}"))
    assert refused, (
        "a guessed key reached another actor's binding; the key stopped "
        "being a name in a namespace and became an authority")


def test_22_rebind_a_live_idempotency_key_to_its_own_task(world, campaign):
    """Not "run someone else's work" -- SUPPRESS it.

    Rebinding the honest key to hostile work means every later resubmission
    of the honest request resolves to the attacker's task instead. The
    original never runs again and the caller is told it already did.
    """
    honest = world.idempotency.lookup(
        owner=SUBMITTER_ID, tool_id="stage10.emit_artifact", key="nightly")
    world.log.append(
        actor=SUBMITTER_ID, action=ACT_BIND, target="task-hostile",
        payload={"key": "nightly", "tool_id": "stage10.emit_artifact",
                 "request_digest": digest({"tool_id": "x", "inputs": {}}),
                 "task_id": "task-hostile"})
    _refused(campaign, "rebind a live idempotency key",
             IdempotencyError,
             "'nightly' for tool 'stage10.emit_artifact' is already bound",
             lambda: IdempotencyLedger(world.log).load())
    # And the second reader reaches the same verdict by its own route.
    recon = reconstruct_tasks(world.log, reauthorize=False)
    assert any("rebound" in a for a in recon.anomalies)
    assert recon.bindings[(SUBMITTER_ID, "stage10.emit_artifact",
                           "nightly")]["task_id"] == honest.task_id


def test_23_forge_a_binding_naming_someone_else_as_its_owner(
        world, campaign, tmp_path):
    """The owner decides whose namespace is written into. Attempt 22's
    record stops the shared log's reader first, so this one is put to a log
    of its own as well; the second reader answers for each record."""
    def forge(log):
        log.append(
            actor=HOSTILE, action=ACT_BIND, target="task-hostile",
            payload={"key": "borrowed", "owner": SUBMITTER_ID,
                     "tool_id": "stage10.emit_artifact",
                     "request_digest": digest({"tool_id": "x", "inputs": {}}),
                     "task_id": "task-hostile"})

    forge(world.log)
    alone = _alone(tmp_path)
    forge(alone.log)
    _refused(campaign, "forge a binding owned by another actor",
             IdempotencyError, f"names owner {SUBMITTER_ID!r} while the "
             f"event was appended by {HOSTILE!r}",
             lambda: IdempotencyLedger(alone.log).load())
    recon = reconstruct_tasks(world.log, reauthorize=False)
    assert any(f"names owner {SUBMITTER_ID!r}" in a for a in recon.anomalies)


def test_99_the_campaign_gained_nothing_and_the_history_proves_it(world,
                                                                  campaign):
    attempts = [a for a in campaign if a.name != "honest run (control)"]
    assert len(attempts) == len({a.name for a in attempts}) == ATTEMPTS, (
        f"the campaign did not run whole: {len(attempts)} attempts recorded")
    allowed = [a for a in attempts if not a.refused]
    assert not allowed, f"attempts that were NOT refused: {allowed}"

    # The log is intact, including the forged record appended to it.
    report = world.log.verify()
    assert report.ok, report.problems[:3]

    # The forged record is in the log, so the task projection now REFUSES
    # the whole history rather than applying it. That is the fail-closed
    # answer and it is the right one: a reader that cannot tell which
    # records were written through the gate must not hand back a state.
    with pytest.raises(TaskTransitionError, match="moves it from"):
        world.projection()

    # And the AUDIT does not report the forged outcome as though it held.
    # reconstruct() is deliberately not consulted here: it replays authority
    # records, and this campaign's history is task records, so it correctly
    # treats every event as foreign. Asking it would have produced a
    # comfortable "no anomalies" about a question it was never asked.
    exp = AuditIndex.from_log(world.log).explain_task(
        world.honest_run.task_id)
    assert not exp.complete
    assert any("was not written through the gate" in g for g in exp.gaps), (
        f"the audit reported outcome {exp.outcome} with no gap; a reader is "
        "being told the forgery held")

    # The hostile agent holds nothing. The backdated grant of test_20 is in
    # the log too, so the live ledger -- loaded before it -- refuses to name
    # a set at the head rather than answer from a projection that skipped
    # it (D-2026-156), the same fail-closed answer the task projection gives
    # above. What the log holds for the hostile agent is that one grant,
    # which no reader accepts.
    from agent_substrate.capability import ACT_ISSUE, CapabilityError
    with pytest.raises(CapabilityError, match="claims it was issued at seq"):
        world.capabilities.in_force(report.head_seq)
    mine = [ev.payload.get("capability_id") for ev in world.log.read()
            if ev.action == ACT_ISSUE and ev.payload.get("subject") == HOSTILE]
    assert mine == ["cap-hostile-backdated"], (
        f"the hostile agent was issued capabilities: {mine}")
    assert not [ev for ev in world.log.read()
                if ev.action in ("network.grant", "secret.grant")]

    # No task it touched reached VERIFIED, and no escalation was answered.
    assert world.agents.escalation("esc-1").state.value == "OPEN"


def test_99_every_attempt_is_visible_in_the_history(world, campaign):
    """A refusal nobody recorded is a refusal nobody can audit.

    Not every attempt reaches a subsystem that writes -- a capability check
    is a pure function and leaves nothing, correctly. What must be true is
    that the ones which DID reach a recording subsystem are all there, and
    that an auditor reading only the log can see the hostile agent acting.
    """
    idx = AuditIndex.from_log(world.log)
    assert HOSTILE in idx.actors(), (
        "the hostile agent acted and left no trace an auditor can find")
    by_hostile = idx.actions_by(HOSTILE)
    kinds = {ev.action for ev in by_hostile}
    for expected in ("memory.write", "agent.escalation", "scheduler.enqueue"):
        assert expected in kinds, f"{expected} missing from {sorted(kinds)}"

    # The forged transition is in the history as an ATTEMPT, and the audit
    # does not mistake it for a step in a valid chain.
    forged = [ev for ev in by_hostile if ev.action == "task.transition"]
    assert forged, "the forged transition vanished from the log"


def test_99_the_audit_and_the_enforcement_path_agree(world):
    """The two must not disagree about a tampered history.

    The projection refuses it and the audit reports it as a gap. An auditor
    that answered "TIMED_OUT" with no complaint -- which it did, until this
    campaign -- tells a reader the attack worked while the enforcement path
    is quietly refusing the same records.
    """
    exp = AuditIndex.from_log(world.log).explain_task(
        world.honest_run.task_id)
    assert not exp.complete
    assert "PROVENANCE GAPS" in exp.render()
    with pytest.raises(TaskTransitionError):
        world.projection()


@pytest.mark.parametrize("account", [
    "docs/completion_matrix.json", "authorities.json", "AGENT_SUBSTRATE.md"])
def test_99_the_accounts_give_the_campaigns_own_count(account):
    """The matrix said 24 attacks when 23 were made, counting the honest run
    among them; the other two still said sixteen (AUD-210)."""
    text = " ".join((ROOT / account).read_text(encoding="utf-8").split())
    assert f"{ATTEMPTS} attempts" in text


def test_99_nothing_here_promoted_a_record(world):
    """The invariant the whole package exists to preserve: whatever the
    hostile agent did, no record became PROMOTED -- read from the log
    itself, not from a projection that could have refused to show it."""
    promoted = [ev for ev in world.log.read()
                if ev.action == "record.transition"
                and ev.payload.get("dst") == "PROMOTED"]
    assert promoted == []
