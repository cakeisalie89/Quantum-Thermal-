"""Crash injection at every boundary a transaction can be interrupted at.

WHAT "CRASH" MEANS HERE

Every in-memory object is abandoned and the state is rebuilt from the log
alone. That is the strongest form of the test available without killing a
process, because it asserts the property that actually matters: nothing the
system knows may live only in a projection. Where a real process is needed --
a worker that dies holding a lease -- a subprocess is used and killed.

THE PROPERTY UNDER TEST, AT EVERY BOUNDARY

After the crash, the recovered state must be exactly what the durable record
implies, and must never be MORE advanced than it. A task that was executing
when the machine died must not come back verified; a job whose lease lapsed
must not come back owned; a verification that had not been recorded must not
come back recorded. The direction matters: losing progress is a cost, and
gaining it is a failure.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate.agents import (  # noqa: E402
    AgentDirectory, AgentRole, PrincipalKind, identity,
)
from agent_substrate.audit import AuditIndex  # noqa: E402
from agent_substrate.authority import (  # noqa: E402
    Role, State, TransitionError,
)
from agent_substrate.canonical import digest  # noqa: E402
from agent_substrate.capability import (  # noqa: E402
    Action, CapabilitySet, issue as issue_cap,
)
from agent_substrate.checkpoint import CheckpointStore  # noqa: E402
from agent_substrate.events import (  # noqa: E402
    ChainBroken, EventLog, MalformedEvent, TruncatedTail,
)
from agent_substrate.evidence import (  # noqa: E402
    CorruptEvidence, EvidenceStore, UnknownEvidence,
)
from agent_substrate.policy import PolicyStore  # noqa: E402
from agent_substrate.reconstruct import compare, reconstruct  # noqa: E402
from agent_substrate.scheduler import (  # noqa: E402
    FailureClass, JobState, Scheduler, default_policy,
)
from agent_substrate.store import (  # noqa: E402
    AuthorityStore, StoreError, UnknownRecord,
)

WORK = digest({"work": "stage10"})


class World:
    """Everything durable, rebuildable from the log by construction."""

    def __init__(self, root: Path):
        self.root = root
        self.log = EventLog(root / "log.jsonl")
        self.evidence = EvidenceStore(root / "evidence")
        self.checkpoints = CheckpointStore(root / "checkpoints")
        self.reload()

    def reload(self) -> "World":
        """THE crash. Every projection is discarded and rebuilt from the log."""
        self.log = EventLog(self.root / "log.jsonl")
        self.policy = PolicyStore(self.log).load()
        self.sched = Scheduler(self.log, policy=self.policy,
                               policy_id="scheduler.default",
                               capacity={"slots": 4})
        self.sched.load()
        self.store = AuthorityStore(self.log, evidence=self.evidence).load()
        self.agents = AgentDirectory(self.log).load()
        return self


@pytest.fixture()
def world(tmp_path):
    w = World(tmp_path)
    w.policy.publish(default_policy(), actor="owner")
    w.agents.register(identity(agent_id="proposer", instance_id="p1",
                               kind=PrincipalKind.AGENT,
                               roles={AgentRole.PROPOSER}), by="system")
    w.agents.register(identity(agent_id="worker", instance_id="w1",
                               kind=PrincipalKind.AGENT,
                               roles={AgentRole.EXECUTOR}), by="system")
    w.agents.register(identity(agent_id="verifier", instance_id="v1",
                               kind=PrincipalKind.AGENT,
                               roles={AgentRole.VERIFIER}), by="system")
    return w.reload()


# ---- 1. proposal created -> crash ---------------------------------------
def test_a_proposal_survives_a_crash_and_is_no_further_along(world):
    world.store.create(record_id="r1", kind="claim", proposer="p1")
    world.reload()
    rec = world.store.get("r1")
    assert rec.state is State.PROPOSED, (
        "recovery must not advance a record past what the log records")
    assert rec.proposer == "p1"


def test_a_crash_before_the_append_leaves_no_trace(world):
    """The append is the commit point. Before it, nothing happened."""
    before = world.log.verify().head_seq
    with pytest.raises(StoreError):
        world.store.create(record_id="r1", kind="claim", proposer="p1",
                           evidence={"report": "not-a-digest"})
    world.reload()
    assert world.log.verify().head_seq == before
    with pytest.raises(UnknownRecord, match="r1"):
        world.store.get("r1")


# ---- 2. queued -> crash --------------------------------------------------
def test_a_queued_job_comes_back_queued(world):
    world.sched.enqueue(job_id="j1", work_digest=WORK, submitter="p1")
    world.sched.reconcile()
    assert world.sched.get("j1").state is JobState.READY
    world.reload()
    assert world.sched.get("j1").state is JobState.READY
    assert world.sched.get("j1").attempts == 0


# ---- 3. lease granted -> the worker dies ---------------------------------
def test_a_dead_worker_s_lease_lapses_and_the_work_returns(world):
    world.sched.enqueue(job_id="j1", work_digest=WORK, submitter="p1")
    world.sched.reconcile()
    world.sched.dispatch(job_id="j1", worker="w1", lease_id="L1",
                         lease_seqs=2)
    world.reload()
    assert world.sched.get("j1").state is JobState.DISPATCHED, (
        "the lease is durable; a crash does not release it early")
    assert world.sched.get("j1").lease_holder == "w1"

    for i in range(4):
        world.sched.set_priority(job_id="j1", priority=9, actor="scheduler",
                                 role="SCHEDULER", reason=f"tick {i}")
    world.reload()
    world.sched.reconcile()
    job = world.sched.get("j1")
    assert job.state is JobState.READY
    assert job.lease_holder is None


def test_a_worker_process_killed_mid_execution_leaves_a_recoverable_log(
        tmp_path):
    """A real process, really killed, holding a real lease.

    The in-process version of this test cannot show that the log survives a
    SIGKILL between the fsync and the next statement; this one can.
    """
    log_path = tmp_path / "log.jsonl"
    script = tmp_path / "worker.py"
    script.write_text(f'''
import sys, time
sys.path.insert(0, {str(ROOT)!r})
from agent_substrate.events import EventLog
log = EventLog({str(log_path)!r})
for i in range(1000):
    log.append(actor="w1", action="probe", target="t", payload={{"i": i}})
    sys.stdout.write("x")
    sys.stdout.flush()
''', encoding="utf-8")
    proc = subprocess.Popen([sys.executable, str(script)],
                            stdout=subprocess.PIPE, start_new_session=True)
    try:
        assert proc.stdout.read(1) == b"x"
        time.sleep(0.05)
    finally:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        proc.wait(timeout=10)

    report = EventLog(log_path).verify()
    # A SIGKILL has two landings and the scheduler picks. Asserting `ok` for
    # whichever one arrived is how this test passed for weeks and then went
    # red on a hosted runner (D-2026-50). The property that holds on BOTH is
    # recoverability: the complete records are there either way.
    assert report.count >= 1, "at least the first append must have survived"
    if report.truncated_tail:
        # Landed mid-write. Still refused -- the next append must not bury
        # the torn line -- but every complete record before it is readable.
        assert not report.ok, "a torn line must keep refusing"
        assert any("truncated mid-append" in x for x in report.problems)
    else:
        assert report.ok, report.problems[:3]


# ---- 3b. the two landings a SIGKILL has, each on purpose -----------------
#
# The test above kills a real process mid-loop, so WHICH landing it gets is
# up to the scheduler: between two appends (a clean log) or inside one (a
# partial final line). It asserted `report.ok` for whichever it happened to
# get, and for a long time it got the clean one. On a hosted 3.13 runner it
# got the other, and `verify()` answered count=0 -- every record in the log
# discarded because the last one was half-written. See D-2026-50.
#
# These construct both landings directly, so neither depends on losing or
# winning a race, and the third states the property that must NOT be
# softened in the process: a log missing records is still damage.

def _log_with(tmp_path, n):
    from agent_substrate.events import EventLog as _EL
    log = _EL(tmp_path / "log.jsonl")
    for i in range(n):
        log.append(actor="w1", action="probe", target="t", payload={"i": i})
    return tmp_path / "log.jsonl"


def test_a_partial_final_append_still_yields_every_complete_record(tmp_path):
    """The landing the hosted runner found. The torn line is the crash
    signature; the records before it are a chain and are still a chain."""
    p = _log_with(tmp_path, 5)
    p.write_bytes(p.read_bytes() + b'{"seq": 5, "actor": "w1", "act')
    report = EventLog(p).verify()
    # STILL REFUSED, and that is deliberate: see
    # test_the_log_refuses_to_grow_onto_a_partial_line for what tolerating
    # it would cost. What changed is everything below.
    assert not report.ok
    assert report.truncated_tail is True
    assert report.count == 5, "the complete records must survive the torn one"
    assert [e.payload["i"] for e in EventLog(p).read_verified()[1]] == [
        0, 1, 2, 3, 4], "and they must be readable, not merely counted"


def test_a_clean_kill_between_appends_is_not_reported_as_truncated(tmp_path):
    """The control. Without it `truncated_tail` could be hardwired True and
    the test above would still pass."""
    report = EventLog(_log_with(tmp_path, 5)).verify()
    assert report.ok and report.count == 5
    assert report.truncated_tail is False
    assert not report.problems


def test_an_unparseable_record_with_records_after_it_is_still_damage(tmp_path):
    """The line between the two. A torn FINAL append is recoverable; an
    unparseable record in the middle is corruption and must stay refused."""
    p = _log_with(tmp_path, 5)
    lines = p.read_bytes().split(b"\n")
    p.write_bytes(b"\n".join(lines[:2] + [b'{"broken'] + lines[2:]))
    report = EventLog(p).verify()
    assert not report.ok
    assert report.truncated_tail is False
    assert report.count == 0, (
        "corruption in the middle yields nothing: unlike a torn tail, what "
        "follows the damage cannot be trusted to be the original chain")
    assert any("NOT the final line" in x for x in report.problems), (
        report.problems[:3])


def test_the_reader_classifies_against_a_single_snapshot_of_the_file(
        tmp_path, monkeypatch):
    """Whether a torn line is the LAST line is a comparison, and both halves
    have to come from the same bytes.

    The first version of this repair iterated the open handle and then asked
    that handle what remained, which asks at two different times. Five other
    processes append to a shared log: a line that is final when it is parsed
    can have a complete record after it a microsecond later, and the reader
    then calls the ordinary crash signature "damage". A six-worker campaign
    did exactly that on a hosted runner while passing eight of eight here,
    which is why this asserts the property instead of racing for it.
    """
    p = _log_with(tmp_path, 3)
    p.write_bytes(p.read_bytes() + b'{"seq": 3, "act')

    reads = []
    real = Path.read_bytes

    def counting(self):
        if self == p:
            reads.append(1)
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", counting)
    EventLog(p).read(strict=False)
    assert reads == [1], (
        f"the log was consulted {len(reads)} time(s) in one read(); a "
        "classification split across two of them is a race")


def test_records_actually_lost_are_still_TRUNCATED_even_with_a_torn_tail(
        tmp_path):
    """THE ONE THAT MUST NOT BE SOFTENED BY THE REST.

    Tolerating a torn tail must not tolerate a log that is SHORT. The
    witness is the authority on how far the log reached, and a truncation
    -- accidental or deliberate -- still fails closed.
    """
    p = _log_with(tmp_path, 5)
    lines = p.read_bytes().split(b"\n")
    p.write_bytes(b"\n".join(lines[:3]) + b'\n{"seq": 3, "act')
    report = EventLog(p).verify()
    assert not report.ok, "a log missing records must never verify"
    assert any(x.startswith("TRUNCATED") for x in report.problems), (
        report.problems[:3])
    assert report.count == 3, "what survived is still reported, and is 3"


# ---- 3c. the landing between the two: every byte but the newline ----------
#
# The writer puts a record and its newline down in one write, so a crash can
# leave any prefix of the line -- including all of it but the last byte. That
# prefix PARSES. It was read as a complete record, the log verified, and the
# next append was written onto the same line: two records, the second one
# acknowledged, became one unparseable final line (AUD-002).

def _log_ending_unterminated(tmp_path, n):
    """``n`` complete records, then one whose newline never reached the disk.

    The witness is left where that crash leaves it, at the last append that
    RETURNED: the unterminated record was never acknowledged.
    """
    p = _log_with(tmp_path, n)
    witness = EventLog(p).head_path.read_bytes()
    EventLog(p).append(actor="w1", action="probe", target="t",
                       payload={"i": n})
    p.write_bytes(p.read_bytes()[:-1])
    EventLog(p).head_path.write_bytes(witness)
    return p


def test_a_final_record_without_its_newline_is_a_torn_tail(tmp_path):
    p = _log_ending_unterminated(tmp_path, 4)
    json.loads(p.read_bytes().split(b"\n")[-1])     # it does parse
    report = EventLog(p).verify()
    assert not report.ok, "a record whose write did not finish verified"
    assert report.truncated_tail is True
    assert report.torn_tail_only(), report.problems
    assert report.count == 4
    assert [e.payload["i"] for e in EventLog(p).read_verified()[1]] == [
        0, 1, 2, 3], "the records before the tear are still readable"


def test_no_append_lands_on_a_final_record_without_its_newline(tmp_path):
    p = _log_ending_unterminated(tmp_path, 4)
    before = p.read_bytes()
    with pytest.raises(ChainBroken, match="refusing to append"):
        EventLog(p).append(actor="w1", action="probe", target="t",
                           payload={"i": 5})
    assert p.read_bytes() == before, "the refused append wrote something"


def test_the_anchored_read_refuses_a_tail_without_its_newline(tmp_path):
    """The same tear, seen from an anchor: the only read a running writer's
    head check makes. Asked of verify_from directly, so the refusal here is
    the anchored reader's and not the write path's own guard."""
    p = tmp_path / "log.jsonl"
    writer = EventLog(p)
    for i in range(3):
        writer.append(actor="w1", action="probe", target="t",
                      payload={"i": i})
    anchor = writer.written_anchor
    witness = writer.head_path.read_bytes()
    EventLog(p).append(actor="w2", action="probe", target="t",
                       payload={"i": 3})
    p.write_bytes(p.read_bytes()[:-1])
    writer.head_path.write_bytes(witness)
    with pytest.raises(MalformedEvent, match="no newline"):
        writer.verify_from(anchor)
    before = p.read_bytes()
    with pytest.raises(MalformedEvent, match="no newline"):
        writer.append(actor="w1", action="probe", target="t",
                      payload={"i": 4})
    assert p.read_bytes() == before


# ---- 4. capability granted -> revoked ------------------------------------
def test_a_revoked_capability_blocks_a_job_that_was_already_ready(world):
    cap = issue_cap(capability_id="c1", subject="w1",
                    action=Action.EXECUTE_TOOL, task_id="t1",
                    tool_id="stage10.emit_artifact",
                    scope=("verification/stage10",), issued_seq=0)
    world.sched.enqueue(job_id="j1", work_digest=WORK, submitter="p1",
                        requires_capability="c1", task_id="t1")
    live = CapabilitySet(issued={"c1": cap}, at_seq=world.sched.at_seq())
    world.sched.reconcile(capabilities=live)
    assert world.sched.get("j1").state is JobState.READY

    world.reload()
    revoked = CapabilitySet(issued={"c1": cap}, revoked=frozenset({"c1"}),
                            at_seq=world.sched.at_seq())
    world.sched.reconcile(capabilities=revoked)
    assert world.sched.get("j1").state is JobState.BLOCKED
    assert "revoked" in world.sched.get("j1").reason


# ---- 5-6. execution times out / dies before the completion record --------
def test_a_timed_out_attempt_is_retryable_and_a_crash_preserves_that(world):
    world.sched.enqueue(job_id="j1", work_digest=WORK, submitter="p1")
    world.sched.reconcile()
    world.sched.dispatch(job_id="j1", worker="w1", lease_id="L1",
                         lease_seqs=50)
    world.sched.report(job_id="j1", worker="w1",
                       failure=FailureClass.TIMEOUT, detail="wall bound")
    world.reload()
    job = world.sched.get("j1")
    assert job.state is JobState.RETRY_WAIT
    assert job.attempts == 1
    assert "TIMEOUT" in job.last_failure


def test_output_that_exists_without_a_completion_record_is_not_completed(
        world):
    """The dangerous asymmetry: bytes on disk are not a recorded outcome."""
    world.sched.enqueue(job_id="j1", work_digest=WORK, submitter="p1")
    world.sched.reconcile()
    world.sched.dispatch(job_id="j1", worker="w1", lease_id="L1",
                         lease_seqs=50)
    produced = world.evidence.put(b"the artifact the tool wrote")
    world.reload()
    assert world.sched.get("j1").state is JobState.DISPATCHED, (
        "an artifact on disk is not a completion; only the record is")
    assert world.evidence.contains(produced), (
        "and the artifact must still be there, so the retry can compare")


# ---- 7. evidence stored -> corrupted -------------------------------------
def test_corrupted_evidence_is_detected_on_read_not_trusted(world):
    """The blob is located through the store's OWN path function.

    Written first as a name-matching search across the tree:

        next(p for p in root.rglob("*")
             if p.is_file() and dg[8:] in p.name or p.name.endswith(dg[-8:]))

    which parses as ``(is_file and ...) or endswith(...)`` -- so it could
    return a metadata file, or any file whose name happened to end with those
    eight characters. Locally it picked the blob; on the hosted runner it
    picked something else, tampering with a file the read path never touches,
    and the test reported that corruption was NOT detected. A test that
    selects its own target by guessing can pass while checking nothing.
    """
    dg = world.evidence.put(b"a measurement record")
    blob = world.evidence._blob_path(dg)
    assert blob.is_file(), "the store's own path function must name the blob"
    original = blob.read_bytes()
    assert original == b"a measurement record"

    blob.write_bytes(original + b" tampered")
    world.reload()
    with pytest.raises(CorruptEvidence):
        world.evidence.get(dg)
    assert not world.evidence.verify_store().ok
    blob.write_bytes(original)
    assert world.evidence.get(dg) == original


def test_a_record_citing_evidence_that_vanished_cannot_be_promoted(world):
    dg = world.evidence.put(b"a verification report")
    # The verifier supplies the report; a report the record was created
    # with would not be a verification of it (I3, AUD-004).
    world.store.create(record_id="r1", kind="claim", proposer="p1")
    world.store.transition(record_id="r1", dst=State.UNDER_REVIEW,
                           actor="v1", role=Role.VERIFIER)
    world.store.transition(record_id="r1", dst=State.VERIFIED, actor="v1",
                           role=Role.VERIFIER,
                           evidence={"verification_report": dg})

    for p in sorted((world.root / "evidence").rglob("*")):
        if p.is_file():
            p.unlink()
    world.reload()
    with pytest.raises(TransitionError, match="cited but not stored"):
        world.store.transition(record_id="r1", dst=State.PROMOTED,
                               actor="owner", role=Role.PROMOTER,
                               policy_id="p1",
                               evidence={"policy_id": "p1"})


# ---- 8. verification begins -> a dependency is invalidated ---------------
def test_a_dependency_invalidated_mid_verification_blocks_the_dependent(
        world):
    world.sched.enqueue(job_id="upstream", work_digest=WORK, submitter="p1")
    world.sched.enqueue(job_id="downstream", work_digest=digest({"w": 2}),
                        submitter="p1", depends_on=("upstream",))
    world.sched.reconcile()
    world.sched.dispatch(job_id="upstream", worker="w1", lease_id="L1",
                         lease_seqs=50)
    world.sched.report(job_id="upstream", worker="w1")
    world.sched.reconcile()
    world.sched.dispatch(job_id="downstream", worker="w1", lease_id="L2",
                         lease_seqs=50)

    world.sched.invalidate(job_id="upstream", actor="system",
                           reason="the input changed")
    world.reload()
    assert world.sched.get("downstream").state is JobState.BLOCKED


# ---- 9. verification succeeds -> crash before the transition -------------
def test_a_verification_that_was_not_recorded_did_not_happen(world):
    world.sched.enqueue(job_id="j1", work_digest=WORK, submitter="p1")
    world.sched.reconcile()
    world.sched.dispatch(job_id="j1", worker="w1", lease_id="L1",
                         lease_seqs=50)
    # The verifier finishes its work and the process dies here.
    world.reload()
    assert world.sched.get("j1").state is JobState.DISPATCHED, (
        "recovery must never be MORE advanced than the log; a verification "
        "nobody recorded is a verification nobody can check")


# ---- 10-11. crash before checkpoint; corrupt checkpoint ------------------
def test_a_missing_checkpoint_costs_time_and_never_authority(world):
    for i in range(5):
        world.store.create(record_id=f"r{i}", kind="claim", proposer="p1")
    world.reload()
    assert len(world.store.all_records()) == 5
    assert world.store.loaded_prefix_verified is True


def test_a_corrupt_checkpoint_is_detected_rather_than_restored(world):
    for i in range(3):
        world.store.create(record_id=f"r{i}", kind="claim", proposer="p1")
    cp = world.store.checkpoint(world.checkpoints)
    files = sorted(p for p in (world.root / "checkpoints").rglob("*")
                   if p.is_file())
    assert files, "the checkpoint must be on disk to be corrupted"
    log = EventLog(world.root / "log.jsonl")

    def restore():
        return AuthorityStore.load_from(log, CheckpointStore(
            world.root / "checkpoints"), blobs=world.evidence,
            evidence=world.evidence, require_checkpoint=True)

    assert len(restore().all_records()) == 3  # control: as written, it is one
    raw = json.loads(files[-1].read_text(encoding="utf-8"))
    raw["seq"] = raw["seq"] + 100
    files[-1].write_text(json.dumps(raw), encoding="utf-8")

    store = AuthorityStore(log, evidence=world.evidence)
    with pytest.raises(StoreError, match="no usable checkpoint"):
        restore()
    assert cp.seq >= 0
    assert store.load().all_records()


# ---- 12-13. restart -> reconstruction -> audit ---------------------------
def test_primary_and_independent_reconstruction_agree_after_a_crash(world):
    dg = world.evidence.put(b"a report")
    world.store.create(record_id="r1", kind="claim", proposer="p1",
                       evidence={"verification_report": dg})
    world.store.transition(record_id="r1", dst=State.UNDER_REVIEW,
                           actor="v1", role=Role.VERIFIER)
    world.sched.enqueue(job_id="j1", work_digest=WORK, submitter="p1")
    world.reload()

    independent = reconstruct(world.log)
    assert independent.states()["r1"] == world.store.get("r1").state.value, (
        "a second implementation reading the same log must reach the same "
        "state; a difference is a bug in one of them and the log decides")
    assert compare(world.store, independent) == (), (
        "the live projection and the independent reconstruction must agree "
        "field for field after a crash")
    assert not independent.unauthorized, independent.unauthorized


def test_the_audit_chain_is_answerable_after_a_crash(world):
    world.sched.enqueue(job_id="j1", work_digest=WORK, submitter="p1")
    world.reload()
    index = AuditIndex.from_log(world.log)
    timeline = index.timeline()
    assert timeline, "the history must be readable after recovery"
    assert any(getattr(e, "action", None) == "scheduler.enqueue"
               for e in timeline)


def test_full_verification_still_catches_a_tampered_prefix(world):
    """Incremental verification is an optimization, not a replacement."""
    for i in range(6):
        world.store.create(record_id=f"r{i}", kind="claim", proposer="p1")
    path = world.root / "log.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    rec = json.loads(lines[2])
    rec["actor"] = "mallory"
    lines[2] = json.dumps(rec, sort_keys=True, separators=(",", ":"))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    report = EventLog(path).verify()
    assert not report.ok
    assert any("altered" in p or "does not link" in p
               for p in report.problems), report.problems[:3]


def test_a_truncated_log_is_detected_by_the_separately_held_witness(world):
    for i in range(4):
        world.store.create(record_id=f"r{i}", kind="claim", proposer="p1")
    path = world.root / "log.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(lines[:-2]) + "\n", encoding="utf-8")

    report = EventLog(path).verify()
    assert not report.ok
    assert any("TRUNCATED" in p for p in report.problems), report.problems


def test_a_partial_trailing_line_is_treated_as_a_truncation_boundary(world):
    world.store.create(record_id="r1", kind="claim", proposer="p1")
    path = world.root / "log.jsonl"
    intact = [e.seq for e in EventLog(path).read()]
    with path.open("ab") as fh:
        fh.write(b'{"seq": 99, "actor": "half-writ')

    with pytest.raises(TruncatedTail, match="partial final record"):
        EventLog(path).read(strict=True)
    salvaged = EventLog(path).read(strict=False)
    assert [e.seq for e in salvaged] == intact, (
        "a crash mid-append must not cost the records before it")


# ---- the composite: nothing unsafe becomes true --------------------------
@pytest.mark.parametrize("boundary", [
    "after_enqueue", "after_dispatch", "after_failure", "after_success",
    "after_invalidation",
])
def test_recovery_is_never_more_advanced_than_the_log(world, boundary):
    world.sched.enqueue(job_id="j1", work_digest=WORK, submitter="p1")
    expected = JobState.WAITING
    if boundary != "after_enqueue":
        world.sched.reconcile()
        world.sched.dispatch(job_id="j1", worker="w1", lease_id="L1",
                             lease_seqs=50)
        expected = JobState.DISPATCHED
    if boundary == "after_failure":
        world.sched.report(job_id="j1", worker="w1",
                           failure=FailureClass.PERMANENT)
        expected = JobState.FAILED
    if boundary in ("after_success", "after_invalidation"):
        world.sched.report(job_id="j1", worker="w1")
        expected = JobState.SUCCEEDED
    if boundary == "after_invalidation":
        world.sched.invalidate(job_id="j1", actor="system", reason="changed")
        expected = JobState.INVALIDATED

    world.reload()
    assert world.sched.get("j1").state is expected


def test_the_log_refuses_to_grow_onto_damage(world):
    world.store.create(record_id="r1", kind="claim", proposer="p1")
    path = world.root / "log.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    rec = json.loads(lines[-1])
    rec["actor"] = "mallory"
    lines[-1] = json.dumps(rec, sort_keys=True, separators=(",", ":"))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with pytest.raises(ChainBroken, match="refusing to append"):
        EventLog(path).append(actor="a", action="probe", target="t",
                              payload={})


def test_evidence_that_never_existed_cannot_be_recovered_into_existence(
        world):
    with pytest.raises(UnknownEvidence):
        world.evidence.get("0" * 64)


def test_the_reconstruction_reports_a_log_it_could_not_fully_interpret(world):
    """FOREIGN is skipped in silence; UNKNOWN must never be.

    The independent reconstruction rebuilds authority records only, so
    another subsystem's events are correctly not its business. An action
    NOTHING in this package writes is a different thing entirely: whatever it
    recorded is missing from the reconstruction, and a reader who is not told
    that will treat an incomplete answer as a complete one.
    """
    world.store.create(record_id="r1", kind="claim", proposer="p1")
    clean = reconstruct(world.log)
    assert clean.anomalies == [], clean.anomalies
    assert clean.foreign_events > 0, (
        "this log carries policy and agent events; they must be counted as "
        "foreign rather than passed over invisibly")

    world.log.append(actor="mallory", action="record.invented.by.a.future",
                     target="r1", payload={"record_id": "r1"})
    dirty = reconstruct(world.log)
    assert any("unknown action" in a for a in dirty.anomalies), (
        dirty.anomalies)
    assert any("missing whatever it recorded" in a for a in dirty.anomalies)


def test_several_subsystems_share_one_log(world):
    """The property the action registry exists for.

    Before it, the authority store raised on 'policy.publish' and no two
    subsystems could use one log -- which made the package's central premise,
    that one hash-chained log is the authority history, unimplementable.
    """
    world.store.create(record_id="r1", kind="claim", proposer="p1")
    world.sched.enqueue(job_id="j1", work_digest=WORK, submitter="p1")
    world.agents.escalate(escalation_id="e1", task_id="t1",
                          question="proceed?", raised_by="p1",
                          options=("yes", "no"))
    world.reload()

    assert world.store.get("r1").state is State.PROPOSED
    assert world.sched.get("j1").state is JobState.WAITING
    assert world.agents.is_blocked("t1") is True
    assert world.policy.in_force("scheduler.default").version == 1
    actions_seen = {ev.action for ev in world.log.read()}
    assert {"record.create", "scheduler.enqueue", "agent.escalation",
            "policy.publish"} <= actions_seen
