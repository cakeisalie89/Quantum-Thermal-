"""A second implementation for the subsystems that had none.

HOW MUCH IT COVERS is counted by tools/identity_inventory.py: every durable
action, and for each whether this reader folds it. The count is held in
docs/identity_inventory.json, so "the second reader covers every subsystem"
stays true only while that check passes. It was 31 of 38 when this file was
begun.

R42 and R53 said the same thing from two directions: the independent
reconstruction rebuilt authority records and tasks, and the scheduler,
policy, capability, agent, memory, network, secret and context projections
were "compared only against a fresh replay of themselves, which shares
their reducer and so cannot see a shared misunderstanding".

reconstruct.py sits BELOW every one of those modules in the declared
layering, so the second reader cannot import their enums or call their
helpers even by accident. Everything it does is plain strings and plain
dicts, and every authority rule is restated rather than invoked.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate.actions import about  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.governed_tasks import GovernedTasks  # noqa: E402
from agent_substrate.reconstruct import (  # noqa: E402
    compare_subsystems, reconstruct_subsystems,
)
from agent_substrate.tasks import (  # noqa: E402
    TaskState, TaskTransitionError,
)

WS = "verification/stage10/_pytest_second_reader"


@pytest.fixture()
def gov(request):
    name = request.node.name.replace("/", "_")[:60]
    base = ROOT / WS / name
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True)
    g = GovernedTasks(root=ROOT, log=EventLog(base / "log.jsonl"),
                        evidence=EvidenceStore(base / "evidence"))
    g.out_rel = f"{WS}/{name}/out"
    yield g
    if base.exists():
        shutil.rmtree(base)


def _run(g, **over):
    inputs = {"out_dir": g.out_rel, "name": "artifact.json",
              "payload": {"label": "MODEL_ONLY", "value": 42}}
    inputs.update(over.pop("inputs", {}))
    return g.run(tool_id="stage10.emit_artifact", inputs=inputs, **over)


def _primary(g) -> dict:
    """The live projections, flattened to the fields both readers claim.

    Written HERE rather than in reconstruct.py because that module may not
    import these layers -- which is exactly what keeps the two readers
    independent. It also means this extraction could share a mistake with
    the projections, which is why an empty diff is evidence and not proof.
    """
    return {
        "jobs": {j.job_id: {"state": j.state.value, "attempts": j.attempts,
                            "lease_holder": j.lease_holder or ""}
                 for j in g.scheduler.all_jobs().values()},
        "agents": {i.instance_id: {"kind": i.kind.value,
                                   "roles": tuple(sorted(
                                       r.value for r in i.roles))}
                   for i in g.agents.instances()},
        "memory": {e.memory_id: {"author": e.author, "status": e.status.value}
                   for e in g.memory.all_entries()},
        "capabilities": {c: {"revoked_seq": None}
                         for c in g.capabilities.issued_ids()
                         if c not in g.capabilities.revoked_ids()},
    }


# --- an honest history: both readers must agree ----------------------------

def test_both_readers_agree_on_a_governed_run(gov):
    run = _run(gov, idempotency_key="k")
    assert run.state is TaskState.VERIFIED
    recon = reconstruct_subsystems(gov.log)
    assert recon.anomalies == [], recon.anomalies
    assert compare_subsystems(_primary(gov), recon) == ()


def test_the_second_reader_reaches_every_subsystem(gov):
    """A reader that silently covers nothing agrees with everything."""
    _run(gov, idempotency_key="k")
    recon = reconstruct_subsystems(gov.log)
    assert recon.jobs, "no scheduler state"
    assert recon.capabilities, "no capabilities"
    assert recon.agents, "no identities"
    assert recon.memory, "no memory entries"
    assert recon.policies, "no policy versions"
    assert recon.decisions, "no recorded decisions"
    assert recon.contexts, "no context manifests"


def test_the_second_reader_agrees_across_several_runs(gov):
    for i in range(3):
        _run(gov, inputs={"name": f"a{i}.json"})
    recon = reconstruct_subsystems(gov.log)
    assert recon.anomalies == []
    assert len(recon.jobs) == 3
    assert compare_subsystems(_primary(gov), recon) == ()


# --- forged histories: the second reader must NOT agree --------------------

def _forge(gov, action, payload, actor="mallory", target=None):
    # filed under what it is about, so that what is refused is what it says;
    # the one task that anything is escalated for here is t1
    its = "t1" if action == ACT_ESCALATION_ANSWER else about(action, payload)
    gov.log.append(actor=actor, action=action, payload=payload,
                   target=target or its or "x")
    return reconstruct_subsystems(gov.log)


def _granted(gov, gid, *, secret=False, host="api.example.com"):
    """A grant record as its store writes one: built by the store's own
    constructor, issued at the position the record lands at, under its
    digest."""
    from agent_substrate import netauth, secrets
    at = len(gov.log.read())
    if secret:
        g = secrets.grant(grant_id=gid, subject="worker", task_id="t1",
                          tool_id="fetch", secret_id="api-key",
                          purposes=["auth"], issued_seq=at)
    else:
        g = netauth.grant(grant_id=gid, subject="worker", task_id="t1",
                          tool_id="fetch", schemes=["https"], hosts=[host],
                          ports=[443], methods=["GET"], issued_seq=at)
    return {"grant": g.body(), "grant_digest": g.digest()}


def test_a_job_born_succeeded_is_refused_by_the_second_reader(gov):
    """An enqueue introduces WORK, never an outcome."""
    recon = _forge(gov, "scheduler.enqueue", {"job": {
        "job_id": "j-forged", "state": "SUCCEEDED", "submitter": "mallory",
        "work_digest": "a" * 64, "priority": 0, "attempts": 0}})
    assert any("enqueued directly in 'SUCCEEDED'" in a
               for a in recon.anomalies), recon.anomalies
    assert "j-forged" not in recon.jobs


def test_a_job_born_dispatched_with_its_own_lease_is_refused(gov):
    """A guard that can be handed its own precondition is not a guard."""
    recon = _forge(gov, "scheduler.enqueue", {"job": {
        "job_id": "j-lease", "state": "DISPATCHED", "submitter": "mallory",
        "work_digest": "a" * 64, "lease_holder": "mallory",
        "lease_id": "L", "attempts": 0}})
    assert any("enqueued directly in 'DISPATCHED'" in a
               for a in recon.anomalies)
    assert "j-lease" not in recon.jobs


def test_a_lease_at_enqueue_is_refused_even_from_a_valid_initial_state(gov):
    """ISOLATED from the born-in-a-bad-state check, which masked it.

    The test above forges DISPATCHED, and the state check refuses that
    before the lease check is ever reached -- so a mutation deleting the
    lease check survived. Enqueuing in WAITING, which is legitimate, leaves
    the lease as the only thing that can refuse it.
    """
    recon = _forge(gov, "scheduler.enqueue", {"job": {
        "job_id": "j-quiet", "state": "WAITING", "submitter": "mallory",
        "work_digest": "a" * 64, "lease_holder": "mallory",
        "lease_id": "L", "attempts": 0}})
    assert any("already holding a lease" in a for a in recon.anomalies), \
        recon.anomalies
    assert "j-quiet" not in recon.jobs


def test_spent_attempts_at_enqueue_are_refused_from_a_valid_state(gov):
    """The same isolation for the retry budget.

    A job enqueued with attempts already spent arrives closer to
    exhaustion than anything authorised -- or, with a negative count,
    further from it.
    """
    recon = _forge(gov, "scheduler.enqueue", {"job": {
        "job_id": "j-spent", "state": "WAITING", "submitter": "mallory",
        "work_digest": "a" * 64, "attempts": 3}})
    assert any("attempts already spent" in a for a in recon.anomalies)
    assert "j-spent" not in recon.jobs


def test_a_job_naming_a_submitter_it_is_not_is_refused(gov):
    recon = _forge(gov, "scheduler.enqueue", {"job": {
        "job_id": "j-sub", "state": "WAITING", "submitter": "honest-agent",
        "work_digest": "a" * 64, "attempts": 0}})
    assert any("names submitter 'honest-agent'" in a for a in recon.anomalies)


def test_a_capability_that_predates_its_own_record_is_refused(gov):
    recon = _forge(gov, "capability.issue", {
        "capability_id": "cap-back", "subject": "mallory",
        "action": "EXECUTE_TOOL", "task_id": "t", "tool_id": "x",
        "scope": [], "issued_seq": 0, "expires_after_seq": 9999})
    assert any("would predate its own record" in a for a in recon.anomalies)
    assert "cap-back" not in recon.capabilities


def test_a_reissued_capability_id_with_different_terms_is_refused(gov):
    _run(gov)
    live = gov.capabilities.issued_ids()[0]
    recon = _forge(gov, "capability.issue", {
        "capability_id": live, "subject": "mallory", "action": "EXECUTE_TOOL",
        "task_id": "t", "tool_id": "x", "scope": ["/"],
        "issued_seq": gov.log.verify().head_seq + 1,
        "expires_after_seq": 9999})
    assert any("issued twice with different terms" in a
               for a in recon.anomalies)


def test_a_non_human_minting_a_human_is_refused_by_the_second_reader(gov):
    """One step from answering its own escalation, which is both halves of
    the human gate at once."""
    recon = _forge(gov, "agent.register", {"identity": {
        "instance_id": "fake-human", "agent_id": "fake",
        "kind": "HUMAN", "roles": ["REVIEWER"]}},
        actor="stage10-worker")
    assert any("is not HUMAN and registers" in a for a in recon.anomalies)
    assert "fake-human" not in recon.agents


def test_a_retracted_memory_cannot_be_un_retracted(gov):
    run = _run(gov)
    mid = run.memory_id
    gov.memory.retract(mid, actor="stage10-verifier", reason="withdrawn")
    recon = _forge(gov, "memory.status",
                   {"memory_id": mid, "status": "ACTIVE"},
                   actor="stage10-verifier")
    assert any("un-retracted" in a for a in recon.anomalies), recon.anomalies
    assert recon.memory[mid]["status"] == "RETRACTED"


def test_a_memory_entry_naming_an_author_it_is_not_is_refused(gov):
    recon = _forge(gov, "memory.write", {"entry": {
        "memory_id": "m-forged", "author": "stage10-verifier",
        "text": "x", "status": "ACTIVE"}})
    assert any("names author 'stage10-verifier'" in a
               for a in recon.anomalies)


def test_a_malformed_memory_write_is_refused_not_projected(gov):
    """The raw KeyError that once made a whole store unloadable."""
    recon = _forge(gov, "memory.write", {"not_an_entry": True})
    assert any("carries no entry" in a for a in recon.anomalies)


def test_a_rebound_network_grant_is_refused(gov):
    """A live grant replaced by one nobody reviewed."""
    _forge(gov, "network.grant",
           dict(_granted(gov, "g1", host="api.example.com"), grant_id="g1"),
           actor="stage10-worker")
    other = _granted(gov, "g1", host="collector.evil.test")
    recon = _forge(gov, "network.grant", dict(other, grant_id="g1"),
                   actor="stage10-worker")
    assert any("re-issued with different terms" in a
               for a in recon.anomalies)
    assert recon.net_grants["g1"]["body"]["hosts"] == ["api.example.com"]


def test_a_forged_job_transition_from_the_wrong_state_is_refused(gov):
    _run(gov)
    (jid,) = list(reconstruct_subsystems(gov.log).jobs)
    recon = _forge(gov, "scheduler.transition",
                   {"job_id": jid, "src": "READY", "dst": "SUCCEEDED"})
    assert any("claims src 'READY'" in a for a in recon.anomalies)


def test_a_terminal_job_cannot_be_revived(gov):
    """SUCCEEDED -> READY is refused, and NOT for being terminal.

    The reader used to say "leaves terminal state SUCCEEDED", which is the
    wrong reason: `SUCCEEDED -> INVALIDATED` is a move the machine has, so
    SUCCEEDED is not a state nothing leaves. It is refused because the
    machine has no edge to READY from there, and since D-2026-38 the reader
    has the table that says so.
    """
    _run(gov)
    (jid,) = list(reconstruct_subsystems(gov.log).jobs)
    recon = _forge(gov, "scheduler.transition",
                   {"job_id": jid, "src": "SUCCEEDED", "dst": "READY"})
    assert any("not a move this machine has" in a
               for a in recon.anomalies), recon.anomalies


@pytest.mark.parametrize("steps", [(0,), (2,), (1, 0)],
                         ids=["twice", "one skipped", "a downgrade"])
def test_a_policy_version_out_of_turn_is_reported(gov, steps):
    _run(gov)
    from agent_substrate.canonical import digest
    held = [e for e in gov.log.read() if e.action == "policy.publish"][-1]
    now = held.payload["document"]
    # Under its document's own digest, and in its form: one that is not is
    # noted first (AUD-187, AUD-216), and this asks about its turn.
    for step in steps:
        doc = {**now, "version": now["version"] + step, "description": "x"}
        recon = _forge(gov, "policy.publish", {
            "document": doc, "policy_digest": digest(doc)},
            actor=held.actor, target=doc["policy_id"])
    last = now["version"] + (max(steps) if len(steps) > 1 else 0)
    assert [a.split(": ", 1)[1] for a in recon.anomalies] == [
        f"policy {now['policy_id']!r} publishes version "
        f"{now['version'] + steps[-1]} after {last}; its versions run from "
        "1, one by one"]


def test_the_second_reader_never_raises_on_a_hostile_history(gov):
    """Findings, not an exception that hides the rest of the log."""
    for payload in ({}, {"job": None}, {"job": {"job_id": None}},
                    {"identity": "not a dict"}, {"entry": []},
                    {"grant": 5}, {"document": None}, {"decision": "no"}):
        for action in ("scheduler.enqueue", "agent.register", "memory.write",
                       "network.grant", "policy.publish", "policy.decision"):
            gov.log.append(actor="mallory", action=action, target="x",
                           payload=payload)
    recon = reconstruct_subsystems(gov.log)
    assert recon.anomalies, "a hostile history produced no findings at all"
    assert recon.events_replayed > 0


def test_a_divergence_between_the_readers_is_reported(gov):
    """The comparison must be able to FAIL, or it proves nothing."""
    _run(gov)
    recon = reconstruct_subsystems(gov.log)
    primary = _primary(gov)
    (jid,) = list(primary["jobs"])
    primary["jobs"][jid]["state"] = "CANCELLED"
    div = compare_subsystems(primary, recon)
    assert div and any(d.field_name == "state" for d in div)


def test_an_object_only_one_reader_holds_is_a_divergence(gov):
    """PRESENCE, not just field values.

    A forged record that reaches one projection and not the other produces
    no field disagreement at all -- there is no shared object to compare.
    Only presence catches it, and a mutation deleting that check survived
    because every other test here mutates a field of something both
    readers hold.
    """
    _run(gov)
    recon = reconstruct_subsystems(gov.log)

    # In the projection, absent from the second reader.
    primary = _primary(gov)
    primary["jobs"]["j-ghost"] = {"state": "SUCCEEDED", "attempts": 0,
                                  "lease_holder": ""}
    div = compare_subsystems(primary, recon)
    assert any(d.record_id == "jobs/j-ghost" and d.field_name == "presence"
               for d in div), div

    # And the other direction: held by the second reader, absent from the
    # projection. Both matter -- one is a record the projection invented,
    # the other is one it dropped.
    primary = _primary(gov)
    (real,) = [k for k in primary["jobs"]]
    del primary["jobs"][real]
    div = compare_subsystems(primary, recon)
    assert any(d.record_id == f"jobs/{real}" and d.field_name == "presence"
               for d in div), div


# ==========================================================================
# LEASE RENEWAL, read by the reader that does not share the scheduler's code
#
# A renewal EXTENDS possession. It must never re-acquire it: by the time a
# lease has lapsed, reconcile may have returned the work to READY and given
# it to somebody else, and a renewal would take it back leaving a job record
# that looks entirely ordinary afterwards.
# ==========================================================================

def _leased_job(gov, *, job_id="j-lease", worker="w1", lease_id="L1",
                lease_seqs=50):
    """A real DISPATCHED job with a live lease, through the real scheduler."""
    s = gov.scheduler
    s.enqueue(job_id=job_id, work_digest="b" * 64, submitter="sub",
              resources={"slots": 1})
    s.reconcile()
    s.dispatch(job_id=job_id, worker=worker, lease_id=lease_id,
               lease_seqs=lease_seqs)
    return s


def test_the_second_reader_follows_an_honest_renewal(gov):
    s = _leased_job(gov)
    s.renew_lease(job_id="j-lease", worker="w1", lease_id="L1", lease_seqs=80)

    recon = reconstruct_subsystems(gov.log)
    theirs = recon.jobs["j-lease"]
    assert theirs["lease_renewals"] == 1
    assert theirs["lease_expires_after_seq"] == \
        s.get("j-lease").lease_expires_after_seq


def test_the_second_reader_refuses_a_renewal_of_a_lapsed_lease(gov):
    """The scheduler's write path refuses this, so it is forged directly."""
    s = _leased_job(gov, lease_seqs=1)
    for i in range(4):
        s.enqueue(job_id=f"filler-{i}", work_digest="c" * 64, submitter="sub")

    recon = _forge(gov, "scheduler.lease_renew",
                   {"job_id": "j-lease", "lease_id": "L1", "lease_seqs": 500},
                   actor="w1")
    assert any("lapsed" in a and "not renewed" in a
               for a in recon.anomalies), recon.anomalies
    assert recon.jobs["j-lease"]["lease_renewals"] == 0


def test_the_second_reader_refuses_a_renewal_from_a_non_holder(gov):
    _leased_job(gov)
    recon = _forge(gov, "scheduler.lease_renew",
                   {"job_id": "j-lease", "lease_id": "L1", "lease_seqs": 500},
                   actor="mallory")
    assert any("mallory" in a and "held by" in a
               for a in recon.anomalies), recon.anomalies
    assert recon.jobs["j-lease"]["lease_renewals"] == 0


def test_the_second_reader_refuses_a_renewal_citing_a_stale_lease_id(gov):
    _leased_job(gov)
    recon = _forge(gov, "scheduler.lease_renew",
                   {"job_id": "j-lease", "lease_id": "L-old",
                    "lease_seqs": 500}, actor="w1")
    assert any("cites lease" in a for a in recon.anomalies), recon.anomalies
    assert recon.jobs["j-lease"]["lease_renewals"] == 0


def test_the_second_reader_computes_the_new_end_rather_than_reading_it(gov):
    """A payload that names its own expiry must not become one.

    ISOLATED from the shortening check on purpose: the request is a real
    extension, so the only thing that can decide the answer is which of the
    two numbers the reader uses.
    """
    _leased_job(gov)
    recon = _forge(gov, "scheduler.lease_renew",
                   {"job_id": "j-lease", "lease_id": "L1", "lease_seqs": 90,
                    "lease_expires_after_seq": 10 ** 9}, actor="w1")
    assert recon.jobs["j-lease"]["lease_expires_after_seq"] < 10 ** 6
    assert recon.jobs["j-lease"]["lease_renewals"] == 1


def test_the_second_reader_bounds_renewals(gov):
    s = _leased_job(gov, lease_seqs=10 ** 6)
    for _ in range(16):
        s.renew_lease(job_id="j-lease", worker="w1", lease_id="L1",
                      lease_seqs=10 ** 6)
    recon = _forge(gov, "scheduler.lease_renew",
                   {"job_id": "j-lease", "lease_id": "L1",
                    "lease_seqs": 10 ** 6}, actor="w1")
    assert any("renewal bound" in a for a in recon.anomalies), recon.anomalies
    assert recon.jobs["j-lease"]["lease_renewals"] == 16


def test_the_second_reader_drops_the_renewal_count_on_requeue(gov):
    """Both readers must agree after a requeue, or the divergence report is
    reporting on the readers rather than on the log."""
    from agent_substrate.scheduler import FailureClass
    s = _leased_job(gov, lease_seqs=10 ** 6)
    s.renew_lease(job_id="j-lease", worker="w1", lease_id="L1",
                  lease_seqs=10 ** 6)
    s.report(job_id="j-lease", worker="w1", failure=FailureClass.TIMEOUT,
             detail="slow")

    recon = reconstruct_subsystems(gov.log)
    mine = s.get("j-lease")
    theirs = recon.jobs["j-lease"]
    assert mine.lease_renewals == 0
    assert theirs["lease_renewals"] == 0
    assert theirs["lease_expires_after_seq"] == mine.lease_expires_after_seq
    assert (theirs["lease_holder"] or None) == mine.lease_holder


# ==========================================================================
# SERVICE CONTRACTS AND BUDGETS, read independently
# ==========================================================================

def _register_service(gov):
    from agent_substrate.netauth import ServiceOperation, service
    return gov.network.register_service(
        service(service_id="registrar", hosts=("api.example.com",),
                operations=(ServiceOperation("POST", "/v1/records"),),
                quota_per_task=2),
        actor="scheduler")


def test_the_second_reader_rebuilds_a_service_contract(gov):
    svc = _register_service(gov)
    recon = reconstruct_subsystems(gov.log)
    theirs = recon.services["registrar"]
    assert theirs["digest"] == svc.digest()
    assert theirs["quota_per_task"] == 2
    assert theirs["operations"] == ("POST /v1/records",)


def test_the_second_reader_refuses_a_re_registration_with_new_terms(gov):
    from agent_substrate.netauth import ACT_SERVICE_REGISTER, ServiceOperation
    from agent_substrate.netauth import service as _service
    _register_service(gov)
    wider = _service(service_id="registrar", hosts=("api.example.com",),
                     operations=(ServiceOperation("POST", "/v1"),),
                     quota_per_task=10_000)
    recon = _forge(gov, ACT_SERVICE_REGISTER,
                   {"service": wider.body(),
                    "service_digest": wider.digest()}, actor="mallory")

    assert any("nobody reviewed" in a for a in recon.anomalies), \
        recon.anomalies
    assert recon.services["registrar"]["quota_per_task"] == 2


def _call_service(gov, times, method="POST"):
    """The registrar called ``times`` times by worker ``w``, each call
    decided and recorded by the authority; the last record's payload."""
    from agent_substrate.netauth import NetworkRequest, grant, parse_target
    gov.network.issue(
        grant(grant_id="g-w", subject="w", task_id="t1", tool_id="fetch",
              schemes=("https",), hosts=("api.example.com",), ports=(443,),
              methods=("GET", "POST")), actor="scheduler")
    req = NetworkRequest(
        actor="w", task_id="t1", tool_id="fetch",
        target=parse_target("https://api.example.com/v1/records",
                            method=method))
    for _ in range(times):
        gov.network.record(req, gov.network.authorize(req), actor="w")
    return gov.log.read()[-1].payload


def test_the_second_reader_counts_the_budget_and_notices_it_passed(gov):
    """Counted from the log, so a budget the scheduler believes is spent and
    one the log actually shows are two numbers that can be compared."""
    from agent_substrate.netauth import ACT_NET_REQUEST
    _register_service(gov)
    spent = _call_service(gov, 2)
    gov.log.append(actor="w", action=ACT_NET_REQUEST, target="t1",
                   payload=spent)                       # a third, around it
    recon = reconstruct_subsystems(gov.log)
    assert recon.service_calls["registrar", "t1"] == 3
    assert any("past its 2-call budget" in a for a in recon.anomalies), \
        recon.anomalies


def test_a_refused_call_does_not_count_against_the_budget(gov):
    """ANTI-VACUITY. If every recorded request counted, the budget would be
    spent by attempts that never happened."""
    _register_service(gov)
    refused = _call_service(gov, 5, method="GET")       # not contracted
    assert refused["allowed"] is False
    assert refused["service_id"] == "registrar"
    recon = reconstruct_subsystems(gov.log)
    assert recon.service_calls.get(("registrar", "t1"), 0) == 0
    assert not recon.anomalies, recon.anomalies


# --------------------------------------------------------------------------
# Ownership and the retry budget, as the SECOND reader states them.
#
# Everything above about job transitions checks their SHAPE. These check the
# two things the shape says nothing about: who was entitled to write the
# record, and what the record is allowed to do to the count that the retry
# budget is measured against.
#
# The reason this matters more than the usual second-reader test: the
# production reducer refuses every forgery below, so a log carrying one
# CANNOT BE LOADED by the primary at all. The primary-versus-reader
# comparison never runs on these histories. On exactly the logs where a
# second opinion is the point, this reader is the only reader there is --
# and it accepted all of them until these tests were written.
# --------------------------------------------------------------------------

def _pad(gov, tag: str) -> None:
    """One record that every reader holds valid and that touches no job: a
    note in its own author's name.

    The filler used to be an action no module writes, chosen so that no
    ``_sub_*`` reducer would handle it. Since AUD-046 the second reader
    notes such an action as a finding, as reconstruct() always did, so the
    filler is now a real record that manufactures no findings of its own,
    which is what keeps the anti-vacuity checks below readable."""
    gov.log.append(actor="filler", action="memory.write", target=tag,
                   payload={"entry": {"memory_id": tag, "text": "filler",
                                      "author": "filler"}})


def _lapse(gov, n=6):
    """Push the log past any live lease without touching the job."""
    for i in range(n):
        _pad(gov, f"filler-{i}")


def _job(recon, jid="j-lease"):
    return recon.jobs[jid]


def test_the_second_reader_refuses_an_outcome_signed_by_a_non_holder(gov):
    """An attempt is answered for by whoever was running it."""
    _leased_job(gov)
    recon = _forge(gov, "scheduler.transition",
                   {"job_id": "j-lease", "src": "DISPATCHED",
                    "dst": "SUCCEEDED", "reason": "mine now"},
                   actor="mallory")
    assert any("records its outcome" in a for a in recon.anomalies), \
        recon.anomalies
    # Not merely reported -- not folded. A reader that notes the anomaly and
    # then projects the forged state has told the truth and believed the lie.
    assert _job(recon)["state"] == "DISPATCHED"
    assert _job(recon)["lease_holder"] == "w1"


def test_the_second_reader_refuses_an_outcome_after_possession_ran_out(gov):
    """A late report does not get to decide work somebody else may have redone."""
    _leased_job(gov, lease_seqs=1)
    _lapse(gov)
    recon = _forge(gov, "scheduler.transition",
                   {"job_id": "j-lease", "src": "DISPATCHED",
                    "dst": "SUCCEEDED", "reason": "finished eventually"},
                   actor="w1")
    assert any("had possession only to seq" in a for a in recon.anomalies), \
        recon.anomalies
    assert _job(recon)["state"] == "DISPATCHED"


def test_the_second_reader_refuses_a_requeue_that_reclaims_a_live_lease(gov):
    """A requeue asserts possession ran out. The reader checks the assertion."""
    _leased_job(gov)
    recon = _forge(gov, "scheduler.transition",
                   {"job_id": "j-lease", "src": "DISPATCHED", "dst": "READY",
                    "reason": "lease lapsed (it did not)", "lease_id": "",
                    "lease_holder": "", "lease_expires_after_seq": -1},
                   actor="scheduler")
    assert any("taken back as though possession had run out" in a
               for a in recon.anomalies), recon.anomalies
    assert _job(recon)["state"] == "DISPATCHED"


def test_the_second_reader_refuses_a_give_up_that_reclaims_a_live_lease(gov):
    """The same rule on the other handover edge, which was the newer one."""
    _leased_job(gov)
    recon = _forge(gov, "scheduler.transition",
                   {"job_id": "j-lease", "src": "DISPATCHED", "dst": "FAILED",
                    "reason": "budget spent (it is not)", "lease_id": "",
                    "lease_holder": "", "lease_expires_after_seq": -1},
                   actor="scheduler")
    # Refused as an OUTCOME rather than as a reclamation: while possession
    # is live this edge is not a handover at all, so the ownership rule
    # reaches it first. The production reducer classifies it the same way,
    # which is the agreement being checked -- the two readers refuse the
    # same record for the same stated reason.
    assert any("records its outcome" in a for a in recon.anomalies), \
        recon.anomalies
    assert _job(recon)["state"] == "DISPATCHED"


def test_the_second_reader_refuses_an_attempts_reset_on_a_REAL_lapse(gov):
    """The case the possession rule cannot cover for.

    Possession really has run out, so the handover is legitimate and every
    ownership check above passes. The only thing standing between this log
    and a retry budget that never runs down is the rule about what a record
    may do to the count.
    """
    _leased_job(gov, lease_seqs=1)
    _lapse(gov)
    recon = _forge(gov, "scheduler.transition",
                   {"job_id": "j-lease", "src": "DISPATCHED", "dst": "READY",
                    "reason": "lapsed", "attempts": 0, "lease_id": "",
                    "lease_holder": "", "lease_expires_after_seq": -1},
                   actor="scheduler")
    assert any("only the hand-out edge moves that count" in a
               for a in recon.anomalies), recon.anomalies
    assert _job(recon)["attempts"] == 1


def test_the_second_reader_refuses_an_inflated_attempt_count(gov):
    _leased_job(gov)
    recon = _forge(gov, "scheduler.transition",
                   {"job_id": "j-lease", "src": "DISPATCHED",
                    "dst": "SUCCEEDED", "reason": "done", "attempts": 9999},
                   actor="w1")
    assert any("only the hand-out edge moves that count" in a
               for a in recon.anomalies), recon.anomalies
    assert _job(recon)["attempts"] == 1


def test_the_second_reader_refuses_a_transition_that_grants_possession(gov):
    """Ownership is taken at hand-out, never granted in passing."""
    _leased_job(gov, lease_seqs=1)
    _lapse(gov)
    recon = _forge(gov, "scheduler.transition",
                   {"job_id": "j-lease", "src": "DISPATCHED", "dst": "READY",
                    "reason": "lapsed", "lease_holder": "mallory",
                    "lease_id": "L-mine", "lease_expires_after_seq": 9999},
                   actor="scheduler")
    assert any("carries possession" in a for a in recon.anomalies), \
        recon.anomalies
    assert _job(recon)["lease_holder"] == "w1"


def test_the_second_reader_notices_a_budget_overrun(gov):
    """The count is checked against the bound it exists to be measured against."""
    s = _leased_job(gov, lease_seqs=1)
    budget = s.get("j-lease").max_attempts
    _lapse(gov)
    gov.log.append(
        actor="scheduler", action="scheduler.transition", target="j-lease",
        payload={"job_id": "j-lease", "src": "DISPATCHED", "dst": "READY",
                 "reason": "lapsed", "lease_id": "", "lease_holder": "",
                 "lease_expires_after_seq": -1})
    gov.log.append(
        actor="scheduler", action="scheduler.transition", target="j-lease",
        payload={"job_id": "j-lease", "src": "READY", "dst": "DISPATCHED",
                 "reason": "leased", "attempts": budget + 1,
                 "lease_holder": "w2", "lease_id": "L2",
                 "lease_expires_after_seq": 99999})
    recon = reconstruct_subsystems(gov.log)
    # Refused on the way in -- the count could not reach budget + 1 in one
    # step -- which is the stronger of the two findings and the one that
    # keeps the overrun from ever being projected.
    assert any("only the hand-out edge moves that count" in a
               for a in recon.anomalies), recon.anomalies
    assert _job(recon)["attempts"] <= budget


def test_the_second_reader_refuses_an_enqueue_with_no_retry_budget(gov):
    """A count with no bound is a count nothing is measured against."""
    recon = _forge(gov, "scheduler.enqueue", {"job": {
        # WAITING, not READY: since D-2026-38 an enqueue naming any
        # other state is refused before the budget rule is reached,
        # and this test would pass for a reason it is not about.
        "job_id": "j-nobudget", "state": "WAITING", "submitter": "mallory",
        "work_digest": "c" * 64, "priority": 0, "attempts": 0}})
    assert any("has nothing to be measured against" in a
               for a in recon.anomalies), recon.anomalies
    assert recon.jobs["j-nobudget"]["max_attempts"] is None


def test_an_honest_lapse_handover_is_NOT_flagged(gov):
    """Anti-vacuity: the rules above must still let the real thing through.

    A reader that refuses every handover would pass all seven tests above
    and be useless. This is the same edge, taken legitimately.
    """
    s = _leased_job(gov, lease_seqs=1)
    _lapse(gov)
    s.load()
    s.reconcile()
    recon = reconstruct_subsystems(gov.log)
    assert recon.anomalies == [], recon.anomalies
    assert _job(recon)["state"] == "READY"
    assert _job(recon)["attempts"] == 1
    assert _job(recon)["lease_holder"] == ""


def test_an_honest_outcome_from_the_holder_is_NOT_flagged(gov):
    """The other half of the anti-vacuity check: a real report."""
    s = _leased_job(gov)
    s.report(job_id="j-lease", worker="w1")
    recon = reconstruct_subsystems(gov.log)
    assert recon.anomalies == [], recon.anomalies
    assert _job(recon)["state"] == "SUCCEEDED"


def test_a_history_the_primary_REFUSES_is_still_read_by_the_second(gov):
    """Why these rules had to live here and not only in the reducer.

    The scheduler will not load this log at all, so the comparison between
    the two readers cannot run. If the second reader is silent, nothing in
    the system says anything about the forged record.
    """
    from agent_substrate.scheduler import Scheduler
    s = _leased_job(gov)
    gov.log.append(actor="mallory", action="scheduler.transition",
                   target="j-lease",
                   payload={"job_id": "j-lease", "src": "DISPATCHED",
                            "dst": "SUCCEEDED", "reason": "mine now"})
    with pytest.raises(Exception) as primary:
        Scheduler(gov.log, policy=s.policy, policy_id=s.policy_id,
                  capacity={"slots": 8}).load()
    assert "mallory" in str(primary.value)

    recon = reconstruct_subsystems(gov.log)
    assert any("mallory" in a and "records its outcome" in a
               for a in recon.anomalies), recon.anomalies


def test_a_report_at_the_LAST_legal_position_is_not_flagged(gov):
    """Possession is judged where the WRITER decided, not where the record lands.

    A writer decides at the head and its record lands one past it. Judging
    liveness at the record's own position would refuse a report written at
    the last moment the lease was good -- a legitimate report, rejected for
    arithmetic. This is the boundary that off-by-one lives at, so it is
    checked at the boundary rather than in the comfortable middle.
    """
    s = _leased_job(gov, lease_seqs=4)
    end = s.get("j-lease").lease_expires_after_seq
    # Advance to exactly the last position a report may be DECIDED from, so
    # the record itself lands at end + 1.
    while s.at_seq() < end:
        _pad(gov, f"pad-{s.at_seq()}")
        s.catch_up()
    s.report(job_id="j-lease", worker="w1")

    landed = [ev for ev in gov.log.read()
              if ev.action == "scheduler.transition"
              and ev.payload.get("dst") == "SUCCEEDED"]
    assert landed and landed[-1].seq == end + 1, (
        f"the report landed at {landed[-1].seq if landed else None}, not the "
        f"boundary {end + 1}; this test is no longer testing the boundary")

    recon = reconstruct_subsystems(gov.log)
    assert recon.anomalies == [], recon.anomalies
    assert _job(recon)["state"] == "SUCCEEDED"


# --------------------------------------------------------------------------
# Destruction, in the second reader's own words.
#
# Every rule below has the same shape as one the reader already applied to
# CREATION: a grant may not be minted by anyone, a human may not be admitted
# by an agent. None of them had a counterpart for taking the thing away, so
# admission was checked and removal was not -- which is the same authority
# reached from the other direction.
#
# For secret grants this reader was the only one: SecretStore had no reducer
# then, so a secret.grant revocation appended around its write path was
# re-read by nothing else. Its load refuses one now.
# --------------------------------------------------------------------------

def _rooted(gov):
    """A run, so the log carries a root issuer and real grants."""
    _run(gov)
    return reconstruct_subsystems(gov.log)


def test_the_second_reader_refuses_a_revocation_from_an_unrelated_actor(gov):
    recon = _rooted(gov)
    cid = sorted(recon.capabilities)[0]
    after = _forge(gov, "capability.revoke",
                   {"capability_id": cid, "reason": "denial of service"},
                   actor="mallory")
    assert any("revokes" in a and "mallory" in a
               for a in after.anomalies), after.anomalies
    assert after.capabilities[cid]["revoked_seq"] is None


def test_the_second_reader_follows_a_revocation_by_the_issuer(gov):
    """Anti-vacuity: a reader that refused every revocation would pass above."""
    recon = _rooted(gov)
    cid = sorted(recon.capabilities)[0]
    issuer = recon.capabilities[cid]["issued_by"]
    after = _forge(gov, "capability.revoke",
                   {"capability_id": cid, "reason": "rotated"}, actor=issuer,
                   target=cid)
    assert after.anomalies == [], after.anomalies
    assert after.capabilities[cid]["revoked_seq"] is not None


def test_the_second_reader_refuses_an_egress_revocation_by_a_stranger(gov):
    gov.log.append(actor="control", action="network.grant", target="t1",
                   payload=_granted(gov, "g1"))
    recon = _forge(gov, "network.grant",
                   {"grant_id": "g1", "revoke": True, "reason": "dos"},
                   actor="mallory")
    assert any("revokes network grant" in a for a in recon.anomalies), \
        recon.anomalies
    assert recon.net_grants["g1"]["revoked_seq"] is None


def test_the_second_reader_refuses_a_secret_revocation_by_a_stranger(gov):
    """Its own rule, beside the one the store's load has now."""
    gov.log.append(actor="control", action="secret.grant", target="t1",
                   payload=_granted(gov, "sg1", secret=True))
    recon = _forge(gov, "secret.grant",
                   {"grant_id": "sg1", "revoke": True, "reason": "dos"},
                   actor="mallory")
    assert any("revokes secret grant" in a for a in recon.anomalies), \
        recon.anomalies
    assert recon.secret_grants["sg1"]["revoked_seq"] is None


def test_the_second_reader_follows_a_grant_revoked_by_its_granter(gov):
    """Anti-vacuity for both grant tables."""
    gov.log.append(actor="control", action="network.grant", target="t1",
                   payload=_granted(gov, "g1"))
    recon = _forge(gov, "network.grant",
                   {"grant_id": "g1", "revoke": True, "reason": "rotated"},
                   actor="control", target="g1")
    assert recon.anomalies == [], recon.anomalies
    assert recon.net_grants["g1"]["revoked_seq"] is not None


def test_the_second_reader_refuses_an_agent_retiring_a_human(gov):
    gov.log.append(actor="system", action="agent.register", target="bot",
                   payload={"identity": {"instance_id": "bot",
                                         "agent_id": "bot", "kind": "AGENT",
                                         "roles": ["EXECUTOR"]}})
    gov.log.append(actor="out-of-band-bootstrap", action="agent.register",
                   target="person",
                   payload={"identity": {"instance_id": "person",
                                         "agent_id": "person",
                                         "kind": "HUMAN",
                                         "roles": ["REVIEWER"]}})
    recon = _forge(gov, "agent.retire",
                   {"instance_id": "person", "reason": "inconvenient"},
                   actor="bot")
    assert any("retires the HUMAN" in a for a in recon.anomalies), \
        recon.anomalies
    assert recon.agents["person"]["retired_seq"] is None


def test_the_second_reader_follows_a_principal_standing_itself_down(gov):
    """Anti-vacuity: somebody leaving is not a finding."""
    gov.log.append(actor="system", action="agent.register", target="bot",
                   payload={"identity": {"instance_id": "bot",
                                         "agent_id": "bot", "kind": "AGENT",
                                         "roles": ["EXECUTOR"]}})
    recon = _forge(gov, "agent.retire",
                   {"instance_id": "bot", "reason": "shutting down"},
                   actor="bot", target="bot")
    assert recon.anomalies == [], recon.anomalies
    assert recon.agents["bot"]["retired_seq"] is not None


# --------------------------------------------------------------------------
# Escalations, independently reconstructed.
#
# The mutation campaign was described as covering "the second reader for
# every subsystem" while escalations had no independent reconstruction at
# all. Those cannot both be true. The honest resolutions are to build the
# reader or to weaken the claim; this is the reader.
#
# It shares no code with AgentDirectory. Every rule is restated from plain
# dictionaries -- which is the whole value, because one implementation cannot
# disagree with itself.
# --------------------------------------------------------------------------

from agent_substrate.agents import (                                   # noqa: E402
    ACT_ESCALATION, ACT_ESCALATION_ANSWER, AgentRole, BOOTSTRAP,
    PrincipalKind, identity,
)


def _people(gov):
    """One agent and two humans, through the real directory."""
    d = gov.agents
    d.register(identity(agent_id="A", instance_id="A",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.PROPOSER}), by="system")
    for who in ("H", "H2"):
        d.register(identity(agent_id=who, instance_id=who,
                            kind=PrincipalKind.HUMAN,
                            roles={AgentRole.REVIEWER}), by=BOOTSTRAP)
    return d


def _opened(gov, raised_by="A"):
    d = _people(gov)
    d.escalate(escalation_id="e1", task_id="t1", question="widen it?",
               raised_by=raised_by, options=("yes", "no"))
    return d


def _answer(**over):
    p = {"escalation_id": "e1", "state": "ANSWERED", "answer": "yes",
         "answered_by": "H", "reason": "checked it"}
    p.update(over)
    return p


def test_the_second_reader_follows_an_honest_escalation(gov):
    """Anti-vacuity, first: a reader that flagged everything is useless."""
    d = _opened(gov)
    d.answer(escalation_id="e1", answered_by="H", answer="yes",
             reason="checked and it holds")
    recon = reconstruct_subsystems(gov.log)
    assert recon.anomalies == [], recon.anomalies
    e = recon.escalations["e1"]
    assert (e["state"], e["raised_by"], e["answer"], e["answered_by"]) == (
        "ANSWERED", "A", "yes", "H")


def test_the_second_reader_follows_an_honest_withdrawal(gov):
    d = _opened(gov)
    d.withdraw(escalation_id="e1", by="A", reason="no longer needed")
    recon = reconstruct_subsystems(gov.log)
    assert recon.anomalies == [], recon.anomalies
    assert recon.escalations["e1"]["state"] == "WITHDRAWN"


def test_the_second_reader_refuses_an_agent_signing_a_humans_answer(gov):
    _opened(gov)
    recon = _forge(gov, ACT_ESCALATION_ANSWER, _answer(), actor="A")
    assert any("names 'H' as its answerer" in a for a in recon.anomalies), \
        recon.anomalies
    assert recon.escalations["e1"]["state"] == "OPEN"


def test_the_second_reader_refuses_an_agent_answering_as_itself(gov):
    _opened(gov)
    recon = _forge(gov, ACT_ESCALATION_ANSWER,
                   _answer(answered_by="A"), actor="A")
    assert any("may not answer" in a for a in recon.anomalies), recon.anomalies


def test_the_second_reader_refuses_the_ASKER_answering_their_own(gov):
    """Isolated on purpose.

    When an agent raises it, the KIND check catches the asker first and this
    rule is never reached. A HUMAN raiser reaches it.
    """
    _opened(gov, raised_by="H")
    recon = _forge(gov, ACT_ESCALATION_ANSWER, _answer(), actor="H")
    assert any("raised escalation 'e1' and may" in a
               for a in recon.anomalies), recon.anomalies


def test_the_second_reader_refuses_a_retired_human_answering(gov):
    d = _opened(gov)
    d.retire("H", by=BOOTSTRAP, reason="left the project")
    recon = _forge(gov, ACT_ESCALATION_ANSWER, _answer(), actor="H")
    assert any("was retired after seq" in a for a in recon.anomalies), \
        recon.anomalies


def test_the_second_reader_refuses_an_answer_outside_the_options(gov):
    _opened(gov)
    recon = _forge(gov, ACT_ESCALATION_ANSWER,
                   _answer(answer="maybe"), actor="H")
    assert any("is not one of" in a for a in recon.anomalies), recon.anomalies


def test_the_second_reader_refuses_a_third_party_withdrawal(gov):
    _opened(gov)
    recon = _forge(gov, ACT_ESCALATION_ANSWER,
                   {"escalation_id": "e1", "state": "WITHDRAWN",
                    "reason": "not mine"}, actor="H")
    assert any("withdraws it" in a for a in recon.anomalies), recon.anomalies
    assert recon.escalations["e1"]["state"] == "OPEN"


def test_the_second_reader_refuses_a_second_decision(gov):
    d = _opened(gov)
    d.answer(escalation_id="e1", answered_by="H", answer="yes", reason="r")
    recon = _forge(gov, ACT_ESCALATION_ANSWER,
                   _answer(answer="no", answered_by="H2"), actor="H2")
    assert any("deciding it again" in a for a in recon.anomalies), \
        recon.anomalies
    assert recon.escalations["e1"]["answer"] == "yes"


def test_the_second_reader_refuses_reopening_a_withdrawn_escalation(gov):
    d = _opened(gov)
    d.withdraw(escalation_id="e1", by="A", reason="done")
    recon = _forge(gov, ACT_ESCALATION_ANSWER, _answer(), actor="H")
    assert any("deciding it again" in a for a in recon.anomalies), \
        recon.anomalies


def test_the_second_reader_refuses_an_answer_to_an_unknown_escalation(gov):
    _opened(gov)
    recon = _forge(gov, ACT_ESCALATION_ANSWER,
                   _answer(escalation_id="e-nope"), actor="H")
    assert any("never opened" in a for a in recon.anomalies), recon.anomalies


@pytest.mark.parametrize("state", ["OPEN", "REOPENED", "", None])
def test_the_second_reader_refuses_a_decision_state_that_is_neither(
        gov, state):
    """Answered or withdrawn. Anything else is not a decision at all.

    Without this the record falls past the withdrawal branch into the answer
    branch and is PROJECTED AS ANSWERED whatever it claimed to be -- so a
    record saying OPEN becomes a recorded human decision.
    """
    _opened(gov)
    recon = _forge(gov, ACT_ESCALATION_ANSWER,
                   _answer(state=state), actor="H")
    assert any("neither answered nor withdrawn" in a
               for a in recon.anomalies), recon.anomalies
    assert recon.escalations["e1"]["state"] == "OPEN"
    assert recon.escalations["e1"]["answer"] is None


def _raise(**over):
    esc = {"escalation_id": "e2", "task_id": "t1", "question": "q?",
           "raised_by": "A", "state": "OPEN", "options": ["yes", "no"]}
    esc.update(over)
    return {"escalation": esc}


def test_the_second_reader_refuses_a_forged_raiser(gov):
    _opened(gov)
    recon = _forge(gov, ACT_ESCALATION, _raise(raised_by="H"), actor="A")
    assert any("attributed to whoever asked it" in a
               for a in recon.anomalies), recon.anomalies
    assert "e2" not in recon.escalations


def test_the_second_reader_refuses_a_duplicate_create(gov):
    _opened(gov)
    recon = _forge(gov, ACT_ESCALATION, _raise(escalation_id="e1"), actor="A")
    assert any("raised twice" in a for a in recon.anomalies), recon.anomalies


def test_the_second_reader_refuses_an_escalation_born_answered(gov):
    _opened(gov)
    recon = _forge(gov, ACT_ESCALATION,
                   _raise(state="ANSWERED", answer="yes", answered_by="H"),
                   actor="A")
    assert any("raising a question is not answering it" in a
               for a in recon.anomalies), recon.anomalies


def test_the_second_reader_refuses_an_escalation_with_one_option(gov):
    _opened(gov)
    recon = _forge(gov, ACT_ESCALATION, _raise(options=["yes"]), actor="A")
    assert any("distinct option(s)" in a for a in recon.anomalies), \
        recon.anomalies


def test_the_second_reader_refuses_an_escalation_that_asks_nothing(gov):
    _opened(gov)
    recon = _forge(gov, ACT_ESCALATION, _raise(question="   "), actor="A")
    assert any("asks nothing" in a for a in recon.anomalies), recon.anomalies


def test_a_HUMAN_registration_forgery_reaches_the_escalation_answer(gov):
    """The two subsystems compose, and this reader sees both.

    An agent that could register a HUMAN would be one step from answering its
    own escalations. The register rule is checked here already; this asserts
    the composition, so a bypass in one is not answered by silence in the
    other.
    """
    _opened(gov)
    gov.log.append(actor="A", action="agent.register", target="fake-human",
                   payload={"identity": {"instance_id": "fake-human",
                                         "agent_id": "fake-human",
                                         "kind": "HUMAN",
                                         "roles": ["REVIEWER"]}})
    recon = _forge(gov, ACT_ESCALATION_ANSWER,
                   _answer(answered_by="fake-human"), actor="fake-human")
    assert any("is not HUMAN and registers" in a for a in recon.anomalies), \
        recon.anomalies
    # ...and the answer does not land, because the principal never existed.
    assert recon.escalations["e1"]["state"] == "OPEN"


def test_the_second_reader_imports_none_of_the_layers_it_reads(gov):
    """A second reader that calls the first is the same decision run twice.

    Checked over the parsed IMPORTS rather than over the text: a substring
    search matches this module's own prose about the layers it deliberately
    does not import, which is a check that fails for being right.
    """
    import ast
    import agent_substrate.reconstruct as R

    tree = ast.parse(Path(R.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            # `from . import tasks` names the module in the alias: its
            # node.module is None. D-2026-126: this loop skipped that form.
            if node.module:
                imported.add(node.module.lstrip("."))
            else:
                imported.update(a.name for a in node.names)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)

    # authority and tasks joined this list late, and their absence from it
    # was the finding: the two machines at the top of reconstruct.py imported
    # the very check() functions they exist to second-guess, while this test
    # stood over the nine subsystems below them saying the separation held.
    forbidden = {"agents", "scheduler", "policy", "capability", "memory",
                 "netauth", "secrets", "context", "authority", "tasks",
                 "agent_substrate.agents", "agent_substrate.scheduler",
                 "agent_substrate.policy", "agent_substrate.capability",
                 "agent_substrate.memory", "agent_substrate.netauth",
                 "agent_substrate.secrets", "agent_substrate.context",
                 "agent_substrate.authority", "agent_substrate.tasks"}
    leaked = sorted(imported & forbidden)
    assert not leaked, (
        f"the second reader imports {leaked}; it would then agree with those "
        "layers by construction, including where they are wrong")


def test_the_second_reader_imports_only_the_log_and_the_action_names():
    """An allow-list, because the list above names layers one by one.

    It names ten. The package has some thirty-five modules, and the ones
    added since -- result_rules, learned_rules, proposals, invalidation,
    principals, checkpoint -- are first readers too: a reconstruction that
    imported any of them would agree with it by construction, and the
    deny-list would not notice (D-2026-126). The reader needs the log and
    the action vocabulary; everything else it restates.
    """
    import ast
    import agent_substrate.reconstruct as R

    tree = ast.parse(Path(R.__file__).read_text(encoding="utf-8"))
    resolved = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            resolved.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            resolved.add(node.module or "")
        elif isinstance(node, ast.ImportFrom) and node.level == 1:
            resolved.update(
                [f"agent_substrate.{node.module}"] if node.module
                else [f"agent_substrate.{a.name}" for a in node.names])
        elif isinstance(node, ast.ImportFrom):
            resolved.add("." * node.level + (node.module or ""))

    allowed = {"__future__", "dataclasses", "typing", "hashlib", "json",
               "agent_substrate.actions", "agent_substrate.events"}
    assert resolved >= {"agent_substrate.actions", "agent_substrate.events"}, resolved
    extra = sorted(resolved - allowed)
    assert not extra, (
        f"the second reader imports {extra}; a reader that shares code with "
        "what it checks agrees with it where it is wrong")


# ---------------------------------------------------------------------------
# D-2026-29 (P0-R14): claims and compensations, independently reconstructed.
#
# "28 of 37 durable actions have a second reader" stood beside a completion
# matrix reading "39/39 complete, 0 residual gaps". Both were true and
# neither said whether the nine uncovered actions MATTERED.
#
# Classifying them says so. Two of the nine change what the system permits or
# whom it attributes a decision to:
#
#   * agent.claim is the INPUT to conflict resolution. Quorum counts claims,
#     PREFER_ROLE selects among them by role, REQUIRE_HUMAN decides a
#     disagreement is not an agent's to settle. A claim attributable to
#     anyone manufactures or suppresses the disagreement two "independent"
#     parties are said to have.
#   * task.compensation names the PERSON who authorized destroying
#     something, copied from the escalation that authorized it.
#
# The other seven are audit records of decisions taken elsewhere, and the
# inventory now refuses a classification of authority-changing that has no
# second reader -- so the gap cannot be widened by re-labelling it.
# ---------------------------------------------------------------------------

from agent_substrate.agents import ACT_CLAIM  # noqa: E402
from agent_substrate.canonical import digest_bytes as _dg  # noqa: E402

ACT_COMPENSATION = "task.compensation"
ACT_COMPENSATION_AUTHORIZE = "task.compensation.authorize"
VALUE = _dg(b"the value this claim is about")


def _claimants(gov):
    """Two agents that may claim, and one that holds no claiming role."""
    d = gov.agents
    d.register(identity(agent_id="P", instance_id="P",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.PROPOSER}), by="system")
    d.register(identity(agent_id="V", instance_id="V",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.VERIFIER}), by="system")
    d.register(identity(agent_id="S", instance_id="S",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.SCHEDULER}), by="system")
    return d


def _claim(**over):
    p = {"claim_id": "c1", "task_id": "t1", "subject": "peak_temperature",
         "value_digest": VALUE, "by_instance": "P", "role": "PROPOSER"}
    p.update(over)
    return p


def test_the_second_reader_follows_an_honest_claim(gov):
    """Anti-vacuity, first: a reader that flagged every claim says nothing."""
    d = _claimants(gov)
    d.claim(claim_id="c1", task_id="t1", subject="peak_temperature",
            value_digest=VALUE, by_instance="P", role=AgentRole.PROPOSER)
    recon = reconstruct_subsystems(gov.log)
    assert recon.anomalies == [], recon.anomalies
    c = recon.claims["c1"]
    assert (c["by_instance"], c["role"], c["value_digest"]) == (
        "P", "PROPOSER", VALUE)


def test_the_second_reader_follows_two_claims_that_disagree(gov):
    """The case the reader exists for: a real disagreement, read honestly.

    If this were flagged, the reader would be unable to tell a conflict from
    a forgery -- and a conflict is what it has to be able to see, because a
    conflict is what sends a decision to a person.
    """
    d = _claimants(gov)
    other = _dg(b"a different value")
    d.claim(claim_id="c1", task_id="t1", subject="peak_temperature",
            value_digest=VALUE, by_instance="P", role=AgentRole.PROPOSER)
    d.claim(claim_id="c2", task_id="t1", subject="peak_temperature",
            value_digest=other, by_instance="V", role=AgentRole.VERIFIER)
    recon = reconstruct_subsystems(gov.log)
    assert recon.anomalies == [], recon.anomalies
    assert {recon.claims["c1"]["value_digest"],
            recon.claims["c2"]["value_digest"]} == {VALUE, other}


def test_the_second_reader_refuses_a_claim_attributed_to_somebody_else(gov):
    """A claim is attributed to the instance that recorded it."""
    _claimants(gov)
    recon = _forge(gov, ACT_CLAIM, _claim(), actor="V")
    assert any("was made by 'P' and was appended by 'V'" in a
               for a in recon.anomalies), recon.anomalies
    assert "c1" not in recon.claims


def test_the_second_reader_refuses_a_claim_from_a_stranger(gov):
    """An unregistered principal has no roles, so it has no claims either."""
    _claimants(gov)
    recon = _forge(gov, ACT_CLAIM, _claim(by_instance="mallory"),
                   actor="mallory")
    assert any("is not a registered principal" in a
               for a in recon.anomalies), recon.anomalies
    assert "c1" not in recon.claims


def test_the_second_reader_refuses_a_claim_in_a_role_nobody_granted(gov):
    """The role is what PREFER_ROLE selects on.

    S is registered and active, so this fails for the ROLE and for nothing
    else -- which is what makes it a statement about the role check.
    """
    _claimants(gov)
    recon = _forge(gov, ACT_CLAIM,
                   _claim(by_instance="S", role="VERIFIER"), actor="S")
    assert any("claims 'c1' as 'VERIFIER'" in a
               for a in recon.anomalies), recon.anomalies
    assert "c1" not in recon.claims


def test_the_second_reader_refuses_a_claim_in_a_role_nobody_defined(gov):
    _claimants(gov)
    recon = _forge(gov, ACT_CLAIM, _claim(role="ORACLE"), actor="P")
    assert any("not a role this reader knows" in a
               for a in recon.anomalies), recon.anomalies


def test_the_second_reader_refuses_a_claim_from_a_retired_instance(gov):
    """A party that has left does not get one more opinion."""
    d = _claimants(gov)
    d.retire(instance_id="P", by="P", reason="rotated out")
    recon = _forge(gov, ACT_CLAIM, _claim(), actor="P")
    assert any("was retired after seq" in a for a in recon.anomalies), \
        recon.anomalies
    assert "c1" not in recon.claims


def test_the_second_reader_refuses_a_claim_whose_value_is_prose(gov):
    """Two claims are compared by digest, so a claim without one can never
    disagree with anything -- which is a way to be counted by quorum without
    ever being contradicted."""
    _claimants(gov)
    recon = _forge(gov, ACT_CLAIM, _claim(value_digest="about 900 K"),
                   actor="P")
    assert any("names its value as 'about 900 K'" in a
               for a in recon.anomalies), recon.anomalies
    assert "c1" not in recon.claims


def test_the_second_reader_refuses_a_claim_recorded_twice(gov):
    d = _claimants(gov)
    d.claim(claim_id="c1", task_id="t1", subject="peak_temperature",
            value_digest=VALUE, by_instance="P", role=AgentRole.PROPOSER)
    recon = _forge(gov, ACT_CLAIM, _claim(value_digest=_dg(b"other")),
                   actor="P")
    assert any("recorded twice" in a for a in recon.anomalies), \
        recon.anomalies
    # ...and the first one is what stands.
    assert recon.claims["c1"]["value_digest"] == VALUE


# --- compensations ---------------------------------------------------------

def _compensation(**over):
    p = {"task_id": "t1", "compensated_tool": "stage10.emit_artifact",
         "compensating_tool": "stage10.remove_artifact",
         "contract_digest": _dg(b"what undoes it"),
         "authorized_by_escalation": "e1", "answered_by": "H",
         "outcome": "COMPLETED", "exit_status": 0}
    p.update(over)
    return p


def _answered(gov):
    d = _opened(gov)
    d.answer(escalation_id="e1", answered_by="H", answer="yes",
             reason="checked and it holds")
    return d


def _answered_compensate(gov):
    d = _people(gov)
    d.escalate(escalation_id="e1", task_id="t1", question="undo it?",
               raised_by="A", options=("COMPENSATE", "ACCEPT_AS_DONE"))
    d.answer(escalation_id="e1", answered_by="H", answer="COMPENSATE",
             reason="it was published")
    return d


def _authorization(**over):
    p = {"task_id": "t1", "authorized_by_escalation": "e1",
         "answered_by": "H", "compensated_tool": "stage10.emit_artifact",
         "compensating_tool": "stage10.remove_artifact",
         "contract_digest": _dg(b"what undoes it")}
    p.update(over)
    return p


def _asked_for(gov):
    """The task an undo is of, by a record that creates it."""
    gov.log.append(actor="A", action="task.create", target="t1", payload={
        "task_id": "t1", "tool_id": "stage10.emit_artifact",
        "submitter": "A", "inputs_digest": _dg(b"what it runs on"),
        "depends_on": []})


def test_the_second_reader_follows_an_honest_compensation(gov):
    """Anti-vacuity for every refusal below.

    Honest since D-2026-156 means two records: the answer consumed by an
    authorization, then the outcome citing it."""
    _asked_for(gov)
    _answered_compensate(gov)
    gov.log.append(actor="system", action=ACT_COMPENSATION_AUTHORIZE,
                   target="t1", payload=_authorization())
    auth_seq = gov.log.verify().head_seq
    recon = _forge(gov, ACT_COMPENSATION,
                   _compensation(authorization_seq=auth_seq),
                   actor="system", target="t1")
    assert recon.anomalies == [], recon.anomalies
    (rec,) = recon.compensations["t1"]
    assert (rec["answered_by"], rec["authorized_by_escalation"]) == ("H", "e1")
    assert recon.compensation_authorizations["e1"] == {
        "task_id": "t1", "authorized_seq": auth_seq,
        "ran_seq": recon.head_seq, "by": "system",
        "compensated_tool": "stage10.emit_artifact",
        "compensating_tool": "stage10.remove_artifact",
        "contract_digest": _dg(b"what undoes it")}


@pytest.mark.parametrize("over", [{}, {"compensated_tool": None}],
                         ids=["of-a-tool", "of-none"])
def test_the_second_reader_refuses_an_undo_of_a_task_nobody_created(
        gov, over):
    """Restated from the primary, which refuses one of a task its history
    does not hold (AUD-322)."""
    _answered_compensate(gov)
    recon = _forge(gov, ACT_COMPENSATION_AUTHORIZE,
                   {**_authorization(), **over}, actor="system", target="t1")
    (why,) = recon.anomalies
    assert "which runs None" in why


def test_the_second_reader_refuses_an_authorization_of_an_answer_to_leave_it(
        gov):
    """The answer is the authority: one that said anything but COMPENSATE
    authorizes no undo."""
    _answered(gov)
    recon = _forge(gov, ACT_COMPENSATION_AUTHORIZE, _authorization(),
                   actor="system", target="t1")
    assert any("answered COMPENSATE" in a for a in recon.anomalies), \
        recon.anomalies


def test_the_second_reader_refuses_an_authorization_naming_another_answerer(
        gov):
    _answered_compensate(gov)
    recon = _forge(gov, ACT_COMPENSATION_AUTHORIZE,
                   _authorization(answered_by="H2"), actor="system",
                   target="t1")
    assert any("it was answered by 'H'" in a for a in recon.anomalies), \
        recon.anomalies


def test_the_second_reader_refuses_an_authorization_citing_no_escalation(gov):
    _answered_compensate(gov)
    recon = _forge(gov, ACT_COMPENSATION_AUTHORIZE,
                   _authorization(authorized_by_escalation=None),
                   actor="system", target="t1")
    assert any("names no escalation" in a for a in recon.anomalies), \
        recon.anomalies


def test_the_second_reader_refuses_a_compensation_naming_another_answerer(
        gov):
    """The field names a PERSON as having authorized destroying something."""
    _answered(gov)
    recon = _forge(gov, ACT_COMPENSATION, _compensation(answered_by="H2"),
                   actor="system", target="t1")
    assert any("was answered by 'H2'" in a for a in recon.anomalies), \
        recon.anomalies
    # Recorded anyway: a compensation is a fact about the task, and hiding
    # the forged one would lose the evidence that it happened.
    assert recon.compensations["t1"]


def test_the_second_reader_refuses_a_compensation_citing_no_escalation(gov):
    _answered(gov)
    recon = _forge(gov, ACT_COMPENSATION,
                   _compensation(authorized_by_escalation=None),
                   actor="system", target="t1")
    assert any("names no escalation" in a for a in recon.anomalies), \
        recon.anomalies


def test_the_second_reader_refuses_a_compensation_citing_a_ghost(gov):
    """Both readers, each in its own words. The primary looked the question
    up and, when there was none, checked nothing (AUD-204)."""
    _answered(gov)
    recon = _forge(gov, ACT_COMPENSATION,
                   _compensation(authorized_by_escalation="e-nonexistent"),
                   actor="system", target="t1")
    assert any("this log never carried" in a for a in recon.anomalies), \
        recon.anomalies
    with pytest.raises(TaskTransitionError, match="does not hold"):
        gov.projection()


def test_the_second_reader_refuses_a_compensation_citing_an_open_question(
        gov):
    """A question nobody answered authorizes nothing."""
    _opened(gov)
    recon = _forge(gov, ACT_COMPENSATION, _compensation(answered_by=None),
                   actor="system", target="t1")
    assert any("which is 'OPEN'" in a for a in recon.anomalies), \
        recon.anomalies


# ---------------------------------------------------------------------------
# D-2026-30 (P1): the checkpoint anchor, independently reconstructed.
#
# checkpoint.state is authority-changing -- it is what authorizes restoring a
# projection from a snapshot instead of replaying the log -- so R14's rule
# requires a second reader for it, and this is that reader's tests.
#
# Here its form and its place: it names the position directly before its own,
# and the hash of the record there. What it says of the state is held to the
# state in tests/test_agent_checkpoint.py (AUD-378).
# ---------------------------------------------------------------------------

ACT_CHECKPOINT_STATE = "checkpoint.state"


def _anchor(gov, **over):
    """Append a checkpoint anchor naming the record just before it."""
    head = gov.log.verify()
    p = {"through_seq": head.head_seq, "state_digest": _dg(b"a projection"),
         "head_hash": head.head_hash}
    p.update(over)
    gov.log.append(actor="checkpointer", action=ACT_CHECKPOINT_STATE,
                   target=f"seq:{p['through_seq']}", payload=p)
    return reconstruct_subsystems(gov.log)


def test_the_second_reader_follows_an_honest_checkpoint_anchor(gov):
    """Anti-vacuity."""
    _run(gov)
    recon = _anchor(gov)
    assert recon.anomalies == [], recon.anomalies
    (rec,) = list(recon.checkpoints.values())
    assert rec["at_seq"] == rec["through_seq"] + 1
    assert rec["recorded_by"] == "checkpointer"


def test_the_second_reader_refuses_an_anchor_for_an_older_position(gov):
    """AUD-378. It was taken, with its hash reported as not checked. Whoever
    takes a snapshot anchors it before anything else is written."""
    _run(gov)
    head = gov.log.verify().head_seq
    recon = _anchor(gov, through_seq=head - 3)
    (said,) = recon.anomalies
    assert (f"for seq {head - 3} stands directly after seq {head};"
            in said), said
    assert recon.checkpoints == {}


def test_the_second_reader_refuses_a_claim_about_its_own_position(gov):
    """A snapshot cannot contain the record announcing it."""
    _run(gov)
    head = gov.log.verify().head_seq
    recon = _anchor(gov, through_seq=head + 1)
    assert any("cannot cover the record that announces it" in a
               for a in recon.anomalies), recon.anomalies
    assert recon.checkpoints == {}


def test_the_second_reader_refuses_an_anchor_naming_the_wrong_head_hash(gov):
    """The claim is about a history this log does not have."""
    _run(gov)
    recon = _anchor(gov, head_hash=_dg(b"some other history"))
    assert any("history this log does not have" in a
               for a in recon.anomalies), recon.anomalies
    assert recon.checkpoints == {}


def test_the_second_reader_refuses_an_anchor_citing_prose_for_a_snapshot(gov):
    _run(gov)
    recon = _anchor(gov, state_digest="the usual state")
    assert any("cited by digest or it is not cited" in a
               for a in recon.anomalies), recon.anomalies


def test_the_second_reader_refuses_two_states_for_one_position(gov):
    """One position has one projection.

    A reader handed two has no way to say which a checkpoint file means, and
    a checkpoint file is exactly what this record exists to adjudicate.
    """
    _run(gov)
    head = gov.log.verify()
    _anchor(gov, state_digest=_dg(b"one state"))
    recon = _anchor(gov, through_seq=head.head_seq, head_hash=head.head_hash,
                    state_digest=_dg(b"another"))
    # Only one record stands directly after a position.
    (said,) = recon.anomalies
    assert (f"for seq {head.head_seq} stands directly after seq "
            f"{head.head_seq + 1};" in said), said
    # The first one stands; a later record does not replace it.
    assert recon.checkpoints[head.head_seq]["state_digest"] == \
        _dg(b"one state")


def test_the_second_reader_refuses_an_anchor_with_no_position(gov):
    _run(gov)
    recon = _anchor(gov, through_seq="recently")
    assert any("no through_seq this reader can read" in a
               for a in recon.anomalies), recon.anomalies


@pytest.mark.parametrize("through, taken", [
    (1, True), (True, False), (1.0, False), ("1", False), (None, False)])
def test_a_position_is_a_whole_number_to_the_second_reader(
        tmp_path, through, taken):
    """True is 1 to Python, and the record directly before the anchor is
    at 1. The store takes neither it nor 1.0 for a position."""
    from agent_substrate.store import AuthorityStore, StoreError
    log = EventLog(tmp_path / "log.jsonl")
    for rid in ("r1", "r2"):
        log.append(actor="ann", action="record.create", target=rid, payload={
            "record_id": rid, "kind": "claim", "proposer": "ann",
            "evidence": {}, "depends_on": [], "policy_id": None})
    head = log.verify()
    assert head.head_seq == 1
    log.append(actor="m", action=ACT_CHECKPOINT_STATE, target="seq:1",
               payload={"through_seq": through, "head_hash": head.head_hash,
                        "state_digest": _dg(b"a projection")})
    recon = reconstruct_subsystems(log)
    assert list(recon.checkpoints) == [1] * taken
    assert [a.partition(": ")[2] for a in recon.anomalies] == (
        [] if taken else ["checkpoint anchor names no through_seq this "
                          "reader can read"])
    if taken:
        AuthorityStore(log).load()
    else:
        with pytest.raises(StoreError, match="a checkpoint's anchor names"):
            AuthorityStore(log).load()


# --- a create introduces a claim: the store's rules, restated ---------------
#
# D-2026-140. The store refuses four kinds of create on load; this reader
# folded every one of them, so a record born PROMOTED was canonical in the
# second reader and nowhere else. Each case breaks ONE rule and keeps the
# other three, so no rule's refusal can stand in for another's.

_HONEST_CREATE = {"record_id": "r", "kind": "claim", "proposer": "mallory"}


@pytest.mark.parametrize("forged, refusal", [
    ({"state": "PROMOTED"}, "is created directly in 'PROMOTED'"),
    ({"state": "VERIFIED"}, "is created directly in 'VERIFIED'"),
    ({"proposer": "alice"}, "as its proposer but was appended by 'mallory'"),
    ({"evidence": {"report": "not-a-digest"}}, "is not a sha256 digest"),
    ({"depends_on": ["ghost"]}, "depends on 'ghost', which nothing has"),
    ({"state": "LIMBO"}, "is created directly in 'LIMBO'"),
    ({"proposer": None}, "names None as its proposer"),
], ids=["born-promoted", "born-verified", "named-proposer", "evidence-form",
        "unrecorded-dependency", "born-in-a-state-nobody-defined",
        "no-proposer"])
def test_a_create_the_store_refuses_is_refused_by_the_second_reader(
        tmp_path, forged, refusal):
    from agent_substrate.reconstruct import reconstruct
    from agent_substrate.store import AuthorityStore, StoreError
    log = EventLog(tmp_path / "ev.jsonl")
    log.append(actor="mallory", action="record.create", target="r",
               payload={**_HONEST_CREATE, **forged})
    with pytest.raises(StoreError):
        AuthorityStore(EventLog(tmp_path / "ev.jsonl")).load()
    recon = reconstruct(EventLog(tmp_path / "ev.jsonl"))
    assert any(refusal in a for a in recon.anomalies), recon.anomalies
    assert "r" not in recon.records, "a refused create was folded"


def test_an_honest_create_is_folded_by_both_readers(tmp_path):
    """CONTROL for the cases above: the payload they start from is one the
    store loads and this reader folds, with evidence and a dependency, so
    each refusal above is caused by the one field it changes."""
    from agent_substrate.reconstruct import reconstruct
    from agent_substrate.store import AuthorityStore
    log = EventLog(tmp_path / "ev.jsonl")
    log.append(actor="mallory", action="record.create", target="base",
               payload={**_HONEST_CREATE, "record_id": "base"})
    log.append(actor="mallory", action="record.create", target="r",
               payload={**_HONEST_CREATE, "evidence": {"report": "a" * 64},
                        "depends_on": ["base"]})
    store = AuthorityStore(EventLog(tmp_path / "ev.jsonl")).load()
    assert store.get("r").state.value == "PROPOSED"
    recon = reconstruct(EventLog(tmp_path / "ev.jsonl"))
    assert recon.anomalies == [], recon.anomalies
    assert recon.records["r"]["state"] == "PROPOSED"
    assert recon.records["r"]["proposer"] == "mallory"


def _depend_log(tmp_path, on):
    log = EventLog(tmp_path / "ev.jsonl")
    for rid in ("base", "r"):
        log.append(actor="mallory", action="record.create", target=rid,
                   payload={**_HONEST_CREATE, "record_id": rid})
    log.append(actor="mallory", action="record.depend", target="r",
               payload={"record_id": "r", "depends_on": [on]})
    return log


def test_a_dependency_on_nothing_recorded_is_refused_by_both_readers(
        tmp_path):
    """The third authority action, held to the same standard: the store
    refuses a dependency nothing will ever resolve, and so does this reader,
    which folded it until D-2026-140."""
    from agent_substrate.reconstruct import reconstruct
    from agent_substrate.store import AuthorityStore, StoreError
    _depend_log(tmp_path, "ghost")
    with pytest.raises(StoreError, match="nothing has recorded"):
        AuthorityStore(EventLog(tmp_path / "ev.jsonl")).load()
    recon = reconstruct(EventLog(tmp_path / "ev.jsonl"))
    assert any("is made to depend on 'ghost'" in a
               for a in recon.anomalies), recon.anomalies
    assert recon.records["r"]["depends_on"] == []


def test_an_honest_dependency_is_folded_by_both_readers(tmp_path):
    """CONTROL: the same record depending on one that exists."""
    from agent_substrate.reconstruct import reconstruct
    from agent_substrate.store import AuthorityStore
    _depend_log(tmp_path, "base")
    store = AuthorityStore(EventLog(tmp_path / "ev.jsonl")).load()
    assert store.get("r").depends_on == ("base",)
    recon = reconstruct(EventLog(tmp_path / "ev.jsonl"))
    assert recon.anomalies == [], recon.anomalies
    assert recon.records["r"]["depends_on"] == ["base"]


# ---------------------------------------------------------------------------
# AUD-047: a record a reader cannot read is set aside, and it says so.
#
# No reader here raises on a record's content. The sweeps that hold that are
# in tests/test_agent_readers_never_raise.py; these hold what the guard does
# with such a record, one thing at a time and for each reader. Each forged
# record carries an id that is a list, which cannot be looked up: the lookup
# raised TypeError. The task replay names a task by its record's task_id
# before it looks one up (AUD-074), so its forged record moves a task it
# holds to a state that is a list. After it comes one honest record of the
# reader's own.
# ---------------------------------------------------------------------------

_SET_ASIDE = {
    "reconstruct": {
        "bad": ("record.transition",
                lambda i: {"record_id": [i], "dst": "PROPOSED"}),
        "after": ("mallory", "record.create", "r",
                  {**_HONEST_CREATE, "record_id": "r"}),
        "held": lambda recon: "r" in recon.records},
    "reconstruct_tasks": {
        "first": ("mallory", "task.create", "f",
                  {"task_id": "f", "tool_id": "tool", "submitter": "mallory",
                   "inputs_digest": "a" * 64}),
        "bad": ("task.transition",
                lambda i: {"task_id": "f", "src": "CREATED", "dst": [i],
                           "role": "SUBMITTER"}),
        "after": ("alice", "task.create", "t",
                  {"task_id": "t", "tool_id": "tool", "submitter": "alice",
                   "inputs_digest": "a" * 64}),
        "held": lambda recon: "t" in recon.tasks},
    "reconstruct_subsystems": {
        "bad": ("scheduler.priority",
                lambda i: {"job_id": [i], "priority": 0}),
        "after": ("filler", "memory.write", "m",
                  {"entry": {"memory_id": "m", "text": "a note",
                             "author": "filler"}}),
        "held": lambda recon: "m" in recon.memory},
}


def _unreadable(seq, action):
    return f"seq {seq}: {action!r} could not be read (TypeError); not applied"


def _set_aside(tmp_path, name, forged: int):
    """``forged`` unreadable records and then the honest one, read by the
    reader named: (its reconstruction, the forged action, whether the honest
    record was folded, and where the first forged one stands)."""
    import agent_substrate.reconstruct as RC
    case = _SET_ASIDE[name]
    action, payload = case["bad"]
    log = EventLog(tmp_path / "ev.jsonl")
    first = [case["first"]] if "first" in case else []
    for actor, act, target, body in first:
        log.append(actor=actor, action=act, target=target, payload=body)
    for i in range(forged):
        log.append(actor="mallory", action=action, target="x",
                   payload=payload(i))
    actor, act, target, body = case["after"]
    log.append(actor=actor, action=act, target=target, payload=body)
    recon = getattr(RC, name)(log)
    return recon, action, case["held"](recon), len(first)


@pytest.mark.parametrize("name", sorted(_SET_ASIDE))
def test_a_reader_sets_an_unreadable_record_aside_and_folds_the_rest(
        tmp_path, name):
    recon, action, held, at = _set_aside(tmp_path, name, 1)
    assert recon.anomalies == [_unreadable(at, action)]
    assert held, "the honest record after it was not folded"
    assert recon.events_replayed == at + 2


@pytest.mark.parametrize("name", sorted(_SET_ASIDE))
def test_past_the_limit_a_reader_stops_and_says_where(
        tmp_path, monkeypatch, name):
    """Each unreadable record costs a fold of the whole history, so the
    number set aside is bounded. Past the bound the reader folds no further,
    and its last note says so: what it reports is a prefix, and named one."""
    import agent_substrate.reconstruct as RC
    monkeypatch.setattr(RC, "_UNREADABLE_LIMIT", 2)
    recon, action, held, at = _set_aside(tmp_path, name, 4)
    assert recon.anomalies == [
        _unreadable(at, action), _unreadable(at + 1, action),
        _unreadable(at + 2, action)
        + ". More than 2 records of this history could not be read, and "
          "nothing after this one is folded"]
    assert not held, "a record after the stop was folded"
    assert recon.events_replayed == at + 3


@pytest.mark.parametrize("name", sorted(_SET_ASIDE))
def test_within_the_limit_every_unreadable_record_is_noted(
        tmp_path, monkeypatch, name):
    """CONTROL for the limit: the same history under a limit it only just
    reaches is folded to its end."""
    import agent_substrate.reconstruct as RC
    monkeypatch.setattr(RC, "_UNREADABLE_LIMIT", 4)
    recon, action, held, at = _set_aside(tmp_path, name, 4)
    assert recon.anomalies == [_unreadable(at + i, action) for i in range(4)]
    assert held
    assert recon.events_replayed == at + 5


def test_a_checkpoint_naming_an_unreadable_record_is_still_hash_checked(gov):
    """The record is in the chain whether or not it could be read, so the
    anchor after it names its position and its hash, and both are held."""
    _run(gov)
    gov.log.append(actor="mallory", action="scheduler.priority", target="x",
                   payload={"job_id": ["j"], "priority": 0})
    bad = gov.log.verify().head_seq
    recon = _anchor(gov)
    assert recon.anomalies == [_unreadable(bad, "scheduler.priority")]
    (rec,) = list(recon.checkpoints.values())
    assert rec["through_seq"] == bad
    recon = _anchor(gov, head_hash=_dg(b"some other history"))
    assert any("history this log does not have" in a
               for a in recon.anomalies), recon.anomalies


def test_a_failure_that_is_not_a_records_still_raises(tmp_path):
    """The guard sets RECORDS aside. A log whose chain does not verify is
    refused before any record is folded, and that is not made a note."""
    import json
    from agent_substrate.events import ChainBroken
    from agent_substrate.reconstruct import reconstruct, reconstruct_tasks
    log = EventLog(tmp_path / "ev.jsonl")
    log.append(actor="mallory", action="record.create", target="r",
               payload={**_HONEST_CREATE, "record_id": "r"})
    path = tmp_path / "ev.jsonl"
    rec = json.loads(path.read_text())
    rec["actor"] = "b"                # the record's hash is of another one
    path.write_text(json.dumps(rec) + "\n")
    for reader in (reconstruct, reconstruct_tasks, reconstruct_subsystems):
        with pytest.raises(ChainBroken):
            reader(EventLog(path))


def test_a_declared_profile_that_is_not_a_string_declares_nothing(tmp_path):
    """The profile is read before any record is folded, where nothing sets a
    record aside, and it is tested for membership: a list raised there. The
    log's own read refuses such a declaration, so the history is handed to
    the reader directly, as a read that stopped refusing would hand it."""
    from agent_substrate.reconstruct import reconstruct
    log = EventLog(tmp_path / "ev.jsonl")
    log.append(actor="mallory", action="record.create", target="r",
               payload={**_HONEST_CREATE, "record_id": "r"})
    report, (ev,) = log.read_verified()

    class Handed:
        def read_verified(self, **kw):
            import dataclasses
            return report, [dataclasses.replace(
                ev, action="history.security_profile",
                payload={"profile": ["GOVERNED"]})]

    recon = reconstruct(Handed())
    assert recon.events_replayed == 1
    assert recon.records == {}
