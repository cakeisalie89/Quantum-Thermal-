"""Performance guards: shaped to catch a regression, not to publish a number.

WHY RATIOS AND NOT WALL-CLOCK BOUNDS

An absolute bound ("append must take under 2 ms") is a test about the runner,
and on a shared CI machine it is a coin flip. What is stable is the SHAPE:
doubling the history should roughly double the total cost of appending it, not
quadruple it. So each guard measures the same operation at two or three sizes
and asserts on the ratio, with bounds loose enough to survive a noisy machine
and tight enough to catch a linear factor turning quadratic.

THE REGRESSION THESE EXIST FOR

``EventLog.append`` verified the whole chain before every write. Measured, it
cost 2.1 ms per append at 100 records and 10.4 ms at 800, with each doubling
of n roughly quadrupling total time. Nothing detected that, and the same
defect had already been found once in this package's checkpointing -- which is
the argument for a committed guard rather than a benchmark somebody ran once.

WHAT THESE TESTS DO NOT CLAIM

They do not say the system is fast. They say it has not become
asymptotically worse. A machine ten times UNIFORMLY slower than this one
passes them all, which is the point.

AND WHERE THAT STOPS BEING TRUE, WHICH IS NOT A DETAIL

Uniformly is the load-bearing word, and it was missing here until a hosted
runner removed it. A shared machine is not uniformly slow: it is slow in
bursts, and the two measurements a ratio is built from are taken at
different moments. A guard comparing two SIZES survives that, because an 8x
spread puts healthy (about 8) and quadratic (about 64) an order of magnitude
apart and no amount of CPU steal moves a measurement across that gap. A
guard comparing the SAME size at two different TIMES has no such separation,
and `test_per_append_cost_does_not_grow_with_history` failed a hosted run at
4.74 against a 4.0 ceiling while the property was intact -- measured 0.92 to
1.05 here immediately afterwards.

The answer was not a looser bound. That guard now COUNTS the records the
append path re-hashes instead of timing it, which is strictly stricter (it
asserts equality where the old one allowed 4x) and cannot be moved by a busy
machine at all. D-2026-37, and the same move D-2026-32 made one file over.
"""
from __future__ import annotations

import gc
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate.audit import AuditIndex  # noqa: E402
from agent_substrate.canonical import digest  # noqa: E402
from agent_substrate.checkpoint import CheckpointStore  # noqa: E402
from agent_substrate.events import Event as _Event  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.policy import PolicyStore  # noqa: E402
from agent_substrate.reconstruct import reconstruct  # noqa: E402
from agent_substrate.scheduler import Scheduler, default_policy  # noqa: E402
from agent_substrate.store import AuthorityStore  # noqa: E402

#: The sizes every scaling guard uses. Far enough apart that the two cases are
#: unmistakable: 8x the work costs about 8x linearly and about 64x
#: quadratically.
#:
#: The spread was 4x (150/600) and the discriminator was too narrow to trust:
#: healthy measured about 2 and the reintroduced quadratic path about 11,
#: against a ceiling of 10. Widening the spread separates them by an order of
#: magnitude instead of by a factor of two -- which is the right way to make a
#: guard robust, rather than moving the ceiling until the noise fits under it.
SMALL, LARGE = 100, 800
FACTOR = LARGE / SMALL

#: A linear operation's ratio should land near FACTOR, or below it where fixed
#: per-call overhead dominates the small case. The ceiling is far above that
#: and far below the quadratic value (64), so ordinary CI noise cannot fail
#: the test and a genuine regression cannot pass it.
LINEAR_CEILING = FACTOR * 2.5          # 20.0
#: Below this, timing noise dominates and the ratio means nothing.
MIN_MEASURABLE_S = 0.02

#: THREE sizes, for the guards that can afford them.
#:
#: Two points fit any line. A ratio under a ceiling says "not catastrophic"
#: and cannot tell linear-with-a-large-constant from mildly superlinear,
#: because a single ratio has no shape. Three points have a slope, and the
#: slope is the thing being claimed: 1 is linear, 2 is quadratic, and an
#: operation drifting towards 1.5 is a regression a ceiling would pass for
#: years.
CURVE_SIZES = (100, 400, 1600)

#: Least-squares slope of log(time) against log(size) that a linear
#: operation may reach. Linear is 1.0; fixed per-call overhead pulls the
#: measured slope BELOW 1 at these sizes, and noise pushes it around. 1.45
#: sits well above anything linear has produced here and far below the 2.0
#: of a quadratic path -- the same discriminator-width argument as the size
#: spread above.
EXPONENT_CEILING = 1.45





#: Independent batches per measurement; the fastest is kept (D-2026-132).
BATCHES = 3


def _per_call(fn, *, floor: float = MIN_MEASURABLE_S,
              max_reps: int = 512, batches: int = BATCHES) -> float:
    """Seconds per call: the FASTEST of ``batches`` independent batches,
    each repeated until it clears the floor.

    Written after the first version of this file SKIPPED four of its own
    guards on a fast machine: the operations were 4-6 ms and the floor was
    20 ms. A guard that never runs is a hole with a green tick over it, so
    the answer is to measure the operation more times rather than to stop
    measuring it. Only usable for operations with no side effects, which is
    why the append guards below still use the one-shot form.

    WHY THE MINIMUM OF SEVERAL (D-2026-132). One batch was the whole
    measurement, and at the LARGEST size a single call already clears the
    floor -- so the point that decides a fitted exponent was one call,
    unrepeated. A hosted runner measured 2.4, 9.0 and 180 ms at n = 100,
    400 and 1600 and failed the shape at n^1.56: a preemption, not the
    code. Interference only ever ADDS time, so the fastest batch is the
    estimate of the operation; and an algorithm that really is superlinear
    is slow in every batch, so the minimum does not hide it.
    """
    return min(_one_batch(fn, floor=floor, max_reps=max_reps)
               for _ in range(batches))


def _one_batch(fn, *, floor: float, max_reps: int) -> float:
    gc.collect()
    reps = 1
    while True:
        t0 = time.perf_counter()
        for _ in range(reps):
            fn()
        dt = time.perf_counter() - t0
        if dt >= floor:
            return dt / reps
        if reps >= max_reps:
            # THE ONE HONEST SKIP. Not "this call was fast" -- fast is what
            # repetition is for -- but "even max_reps of it did not add up
            # to something this clock can resolve". A number derived from
            # that is noise wearing a unit.
            pytest.skip(
                f"{max_reps} repetitions totalled {dt * 1000:.1f} ms, below "
                f"the {floor * 1000:.0f} ms this machine can resolve")
        grow = max(2, int(floor / max(dt, 1e-9)) + 1)
        reps = min(max_reps, reps * grow)


#: Where a run writes the numbers it measured, when asked to.
#:
#: A guard that only ever says pass or fail cannot show a DRIFT: an
#: operation creeping from n^1.0 to n^1.3 over twenty commits passes every
#: run and is a different system by the end. tools/performance_baseline.py
#: sets this, collects what the guards measured, and appends the values to
#: docs/performance_baseline.json against the commit they came from.
_PERF_OUT = os.environ.get("HARNESS_PERF_OUT")


#: The two kinds of measurement this file publishes (R49), kept apart
#: because they support different claims. A DETERMINISTIC_WORK count is the
#: same on every machine for the same code and its ceiling is a stated
#: invariant, an INCLUSIVE maximum -- it gates, and it is not kept in the
#: timing history, where a count beside a ratio would be a series of two
#: different things (D-2026-107). An ENVIRONMENT_SENSITIVE_TIMING shape or ratio is
#: measured with a clock on whatever host ran it; its ceiling is a GROSS
#: bound for a within-run comparison, and its values are telemetry, not a
#: statistical claim three samples could support.
DETERMINISTIC = "DETERMINISTIC_WORK"
TIMING = "ENVIRONMENT_SENSITIVE_TIMING"


def _record(name: str, value: float, ceiling: float,
            kind: str = TIMING) -> None:
    """Publish one measurement, if this run was asked to collect them."""
    if not _PERF_OUT:
        return
    with open(_PERF_OUT, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"guard": name, "value": round(value, 4),
                             "ceiling": ceiling, "kind": kind}) + "\n")


def _exponent(sizes, times) -> float:
    """The slope of log(time) vs log(size). 1.0 linear, 2.0 quadratic.

    Ordinary least squares over three points. Not a statistical claim --
    three noisy samples support none -- but a shape claim, and the shape is
    what separates "this got slower" from "this got slower in a way that
    will not stop".

    The measurements come from :func:`_per_call`, which repeats until the
    aggregate clears the clock's resolution and skips when even the
    repetition cap cannot -- so there is no second noise check here. Adding
    one on the PER-CALL figure was wrong and skipped all four of these
    guards on the first run: a 1.7 ms operation measured over 512 calls is
    a good estimate, not an unmeasurable one.
    """
    import math

    xs = [math.log(n) for n in sizes]
    ys = [math.log(t) for t in times]
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = sum((x - mx) ** 2 for x in xs)
    return num / den


def _curve(build, sizes=CURVE_SIZES) -> tuple:
    """Measure ``build(n)`` at each size and return (sizes, times)."""
    return tuple(sizes), [_per_call(build(n)) for n in sizes]


def _fill(path: Path, n: int) -> EventLog:
    log = EventLog(path)
    for i in range(n):
        log.append(actor="p", action="record.create", target=f"r{i}",
                   payload={"record_id": f"r{i}", "kind": "k",
                            "proposer": "p"})
    return log










def assert_linear_in_records(name, small_count, large_count):
    """Linearity as an EQUALITY, not a ratio under a ceiling.

    If the work is linear in the number of records, then going from SMALL to
    LARGE records costs exactly LARGE - SMALL more units of work. That is a
    sharper statement than "the ratio is under 20", it needs no tolerance,
    and no busy machine can move it. Quadratic growth misses it by orders of
    magnitude rather than by a factor a scheduler could supply.

    Measured for every guard converted in D-2026-46, and identical in all
    five: 700 = 800 - 100.

        append                  99 -> 799
        verify()               100 -> 800
        AuthorityStore.load()  101 -> 801
        reconstruct()          100 -> 800
        AuditIndex.from_log()  100 -> 800
    """
    grew = large_count - small_count
    assert grew == LARGE - SMALL, (
        f"{name}: going from {SMALL} to {LARGE} records cost "
        f"{grew} extra re-hashes, not {LARGE - SMALL}. Linear means the "
        f"extra work IS the extra records; quadratic here would be about "
        f"{(LARGE ** 2 - SMALL ** 2) // 2}. Counts: {small_count} -> "
        f"{large_count}")


# ---- the append path -----------------------------------------------------
def test_appending_a_history_is_not_quadratic_in_its_length(tmp_path):
    """The measured regression, guarded.

    Before the fix this ratio was about 13 for a 4x size increase. Linear is
    about 4.

    WHY THIS COUNTS AND NO LONGER TIMES (D-2026-46)

    It asserted `ratio < 20.0` on wall time, and a hosted runner failed it at
    **37.1** while the property was intact -- measured here immediately
    afterwards at 8.07, which is linear to three significant figures.

    D-2026-37 converted the sibling guard below to counting and left this one
    timed, with a stated reason:

        "Every other ratio guard compares two SIZES with an 8x spread, so
         healthy reads about 8 and quadratic about 64 and a busy runner
         cannot move a measurement across that gap."

    A busy runner moved it to 37.1. The argument was reasonable and it was
    wrong, and it was wrong in the direction that costs a red run on a
    correct tree -- which is how a guard gets widened, and then gets widened
    again, until it cannot see the regression it exists for.
    """
    small = _count_rehashes(lambda: _fill(tmp_path / "small.jsonl", SMALL))
    large = _count_rehashes(lambda: _fill(tmp_path / "large.jsonl", LARGE))
    assert_linear_in_records("appending", small, large)


def _count_rehashes(fn) -> int:
    """Run ``fn`` and return how many log records it re-hashed.

    Every record a verification checks is re-hashed exactly once, and every
    append hashes the one record it writes. So this counts the work the
    append path actually does, in units that do not move when the runner is
    busy -- the same move D-2026-32 made for the governed-run guard, applied
    to the guard that kept failing on noise.
    """
    seen = {"n": 0}
    real = _Event.recompute_hash

    def counting(self):
        seen["n"] += 1
        return real(self)

    _Event.recompute_hash = counting
    try:
        fn()
    finally:
        _Event.recompute_hash = real
    return seen["n"]


def test_per_append_cost_does_not_grow_with_history(tmp_path):
    """The same property stated the way it is actually felt.

    A user does not notice 'the total is quadratic'; they notice that the
    thousandth append is slower than the first.

    WHY THIS ONE COUNTS AND DOES NOT TIME (D-2026-37)

    It used to assert ``ratio < 4.0`` on wall time, and it failed a hosted
    run at 4.74 while the property it guards was intact: measured seven times
    here afterwards the ratio was 0.92-1.05. It is the most noise-exposed
    shape in this file, and for a structural reason. Every other ratio guard
    compares two SIZES with an 8x spread, so healthy reads about 8 and
    quadratic about 64 and a busy runner cannot move a measurement across
    that gap. This one compares the same size at two different TIMES, so it
    has no size signal at all: the only thing separating pass from fail is
    how the machine felt during each burst.

    Counting re-hashes is not a looser bound -- it is a stricter one. The
    assertion below is EQUALITY, where the old one allowed a 4x growth, and
    it cannot be moved by a busy machine in either direction. The partner
    test shows the count still sees the regression the guard exists for.
    """
    log = EventLog(tmp_path / "log.jsonl")

    def burst(n):
        for i in range(n):
            log.append(actor="p", action="record.create", target=f"x{i}",
                       payload={"record_id": f"x{i}", "kind": "k",
                                "proposer": "p"})

    burst(20)                                   # warm-up, not measured
    first = _count_rehashes(lambda: burst(SMALL))
    for _ in range(3):
        burst(SMALL)
    last = _count_rehashes(lambda: burst(SMALL))

    assert first == SMALL, (
        f"{SMALL} appends onto an empty log re-hashed {first} records; one "
        "per append is what an incremental writer does, and a different "
        "number here means this probe is not measuring the append path")
    assert last == first, (
        f"a burst of {SMALL} appends onto a history of {SMALL * 4} re-hashed "
        f"{last} records against {first} onto an empty log. Per-append work "
        "that grows with history is the regression this guard exists for: a "
        "verification whose cost grows without bound is one that gets "
        "switched off.")


def test_the_per_append_probe_can_actually_see_growth(tmp_path):
    """ANTI-VACUITY for the guard above, and it is load-bearing.

    A counter that always returned the same number would satisfy an equality
    assertion perfectly. So reintroduce the growth deliberately -- periodic
    whole-chain verification, which is exactly the shape the incremental
    writer replaced -- and require the count to rise with the history.
    """
    log = EventLog(tmp_path / "log.jsonl")
    log.full_verify_every = SMALL // 2          # the regression, on purpose

    def burst(n):
        for i in range(n):
            log.append(actor="p", action="record.create", target=f"x{i}",
                       payload={"record_id": f"x{i}", "kind": "k",
                                "proposer": "p"})

    burst(20)
    first = _count_rehashes(lambda: burst(SMALL))
    for _ in range(3):
        burst(SMALL)
    last = _count_rehashes(lambda: burst(SMALL))

    assert last > first * 2, (
        f"with whole-chain verification every {log.full_verify_every} "
        f"appends, a burst onto a history of {SMALL * 4} re-hashed {last} "
        f"records against {first} onto an empty log. If that does not grow, "
        "the probe cannot see the regression the guard above rules out")


# ---- reading and verification -------------------------------------------
def test_full_verification_is_linear(tmp_path):
    """Counted, not timed -- see assert_linear_in_records (D-2026-46)."""
    _fill(tmp_path / "small.jsonl", SMALL)
    _fill(tmp_path / "large.jsonl", LARGE)
    small = _count_rehashes(lambda: EventLog(tmp_path / "small.jsonl").verify())
    large = _count_rehashes(lambda: EventLog(tmp_path / "large.jsonl").verify())
    assert_linear_in_records("full verification", small, large)


def test_incremental_verification_does_not_grow_with_the_prefix(tmp_path):
    """The whole reason anchors exist.

    Verifying a fixed tail must cost the same whether the prefix is short or
    long; if it does not, the anchor is being ignored.
    """
    # COUNTED, NOT TIMED (D-2026-46). A fixed tail is a fixed amount of
    # work, so the honest assertion is EQUALITY -- where the timed form
    # allowed a 3.0x window, inside which a prefix-dependent cost could sit
    # unnoticed on any machine quiet enough. Measured: 10 re-hashes for a
    # 10-record tail, at both prefix lengths.
    results = {}
    for name, n in (("small", SMALL), ("large", LARGE)):
        log = _fill(tmp_path / f"{name}.jsonl", n)
        anchor = log.anchor_at(n - 10)
        results[name] = _count_rehashes(
            lambda log=log, a=anchor: log.verify_from(a))
    assert results["large"] == results["small"] == 10, (
        f"verifying a fixed 10-record tail cost {results['small']} re-hashes "
        f"behind a {SMALL}-record prefix and {results['large']} behind "
        f"{LARGE}. Equal is the property; anything else means the anchor is "
        "not being used and the prefix is being re-read")


def test_projection_load_is_linear(tmp_path):
    _fill(tmp_path / "small.jsonl", SMALL)
    _fill(tmp_path / "large.jsonl", LARGE)
    small = _count_rehashes(
        lambda: AuthorityStore(EventLog(tmp_path / "small.jsonl")).load())
    large = _count_rehashes(
        lambda: AuthorityStore(EventLog(tmp_path / "large.jsonl")).load())
    assert_linear_in_records("authority-store load", small, large)


def test_independent_reconstruction_is_linear(tmp_path):
    _fill(tmp_path / "small.jsonl", SMALL)
    _fill(tmp_path / "large.jsonl", LARGE)
    small = _count_rehashes(
        lambda: reconstruct(EventLog(tmp_path / "small.jsonl")))
    large = _count_rehashes(
        lambda: reconstruct(EventLog(tmp_path / "large.jsonl")))
    assert_linear_in_records("independent reconstruction", small, large)


def test_audit_index_construction_is_linear(tmp_path):
    _fill(tmp_path / "small.jsonl", SMALL)
    _fill(tmp_path / "large.jsonl", LARGE)
    small = _count_rehashes(
        lambda: AuditIndex.from_log(EventLog(tmp_path / "small.jsonl")))
    large = _count_rehashes(
        lambda: AuditIndex.from_log(EventLog(tmp_path / "large.jsonl")))
    assert_linear_in_records("audit-index construction", small, large)


# ---- checkpointing -------------------------------------------------------
def test_checkpoint_load_beats_a_full_replay(tmp_path):
    """A checkpoint that is not faster than replaying is not an optimization.

    This is a RELATIVE claim about two operations on the same log, so it says
    nothing about the machine -- which is why it can be asserted at all.
    """
    log = _fill(tmp_path / "log.jsonl", LARGE)
    evidence = EvidenceStore(tmp_path / "evidence")
    checkpoints = CheckpointStore(tmp_path / "checkpoints")
    store = AuthorityStore(log, evidence=evidence).load()
    store.checkpoint(checkpoints)

    # COUNTED, NOT TIMED (D-2026-46), and that also removes a SKIP.
    #
    # The timed form called pytest.skip when the full load fell below the
    # measurement floor -- on a fast machine this guard simply did not run,
    # which this file's own _per_call docstring calls "a hole with a green
    # tick over it". Counting has no floor, so the guard always runs.
    #
    # Measured at LARGE=800: full replay 802 re-hashes, checkpoint load 3.
    full = _count_rehashes(lambda: AuthorityStore(
        EventLog(tmp_path / "log.jsonl"), evidence=evidence).load())
    cached = _count_rehashes(lambda: AuthorityStore.load_from(
        EventLog(tmp_path / "log.jsonl"), checkpoints, blobs=evidence,
        evidence=evidence, require_checkpoint=True))
    assert cached < full, (
        f"loading from a checkpoint re-hashed {cached} records and a full "
        f"replay {full}; a checkpoint that saves nothing is a second source "
        "of truth with no benefit")
    assert cached < full / 10, (
        f"the checkpoint saved only {full - cached} of {full} re-hashes. It "
        "is meant to make the prefix free, not slightly cheaper")


# ---- the scheduler -------------------------------------------------------
def test_scheduler_readiness_is_not_quadratic_in_the_queue(tmp_path):
    def build(n):
        log = EventLog(tmp_path / f"sched{n}.jsonl")
        pol = PolicyStore(log).load()
        pol.publish(default_policy(), actor="owner")
        sched = Scheduler(log, policy=pol, policy_id="scheduler.default",
                          capacity={"slots": 10}).load()
        for i in range(n):
            sched.enqueue(job_id=f"j{i}", work_digest=digest({"i": i}),
                          submitter="owner")
        return sched

    # COUNTED, NOT TIMED (R49). This was the one guard here left on wall
    # time, on the stated ground that ready_queue "hashes nothing, so there
    # is no work unit to count". It hashes nothing; it does have work units.
    # Everything it does is per job -- one job record handed out of the job
    # map, one policy evaluation -- and it reads no history. So linearity is
    # an equality again, and a quadratic path (readiness that rescans the
    # queue, or the history, for every job) misses it by orders of
    # magnitude rather than by a factor a busy runner could supply.
    small = _ready_queue_work(build(SMALL // 3))
    large = _ready_queue_work(build(LARGE // 3))
    n_small, n_large = SMALL // 3, LARGE // 3
    # work per queued job, which a linear readiness pass holds at 1
    _record("scheduler_jobs_touched_per_job", large["jobs"] / n_large, 1.0,
            DETERMINISTIC)
    _record("scheduler_rehashes", large["rehashes"], 0, DETERMINISTIC)
    assert small == {"jobs": n_small, "policy": n_small, "rehashes": 0,
                     "ready": n_small}, small
    assert large == {"jobs": n_large, "policy": n_large, "rehashes": 0,
                     "ready": n_large}, large


class _CountingJobs(dict):
    """The scheduler's job map, counting every job record it hands out."""

    def __init__(self, jobs):
        super().__init__(jobs)
        self.handed_out = 0

    def values(self):
        for job in super().values():
            self.handed_out += 1
            yield job

    def items(self):
        for kv in super().items():
            self.handed_out += 1
            yield kv

    def get(self, key, default=None):
        self.handed_out += 1
        return super().get(key, default)

    def __getitem__(self, key):
        self.handed_out += 1
        return super().__getitem__(key)


def _ready_queue_work(sched) -> dict:
    """The work one ready_queue call does, in units a busy runner cannot
    move: job records examined, policy evaluations, log records re-hashed."""
    jobs = _CountingJobs(sched._jobs)
    sched._jobs = jobs
    policy = {"n": 0}
    real = sched.policy.evaluate

    def counting(*a, **k):
        policy["n"] += 1
        return real(*a, **k)

    sched.policy.evaluate = counting
    out = {}
    rehashes = _count_rehashes(
        lambda: out.setdefault("q", sched.ready_queue(at_seq=10_000)))
    return {"jobs": jobs.handed_out, "policy": policy["n"],
            "rehashes": rehashes, "ready": len(out["q"])}


def test_the_ready_queue_counter_can_see_a_quadratic(tmp_path, monkeypatch):
    """ANTI-VACUITY. A counter that could not see the regression would
    satisfy the equality above forever. Plant the obvious one -- readiness
    totting up in-flight resources, a full scan of the queue, for every
    job -- and the same probe must report n + n*n job records."""
    from agent_substrate.scheduler import Scheduler
    real = Scheduler.readiness

    def quadratic(self, job, **kw):
        self.in_flight_resources()
        return real(self, job, **kw)

    monkeypatch.setattr(Scheduler, "readiness", quadratic)
    log = EventLog(tmp_path / "q.jsonl")
    pol = PolicyStore(log).load()
    pol.publish(default_policy(), actor="owner")
    sched = Scheduler(log, policy=pol, policy_id="scheduler.default",
                      capacity={"slots": 10}).load()
    n = SMALL // 3
    for i in range(n):
        sched.enqueue(job_id=f"j{i}", work_digest=digest({"i": i}),
                      submitter="owner")
    work = _ready_queue_work(sched)
    assert work["jobs"] == n + n * n, work


# ---- the evidence store --------------------------------------------------
# What a lookup asks of the filesystem is counted: descriptors opened, and
# directory entries listed. What one name costs inside a directory the
# filesystem holds is its own work and not this code's, and only that is
# still timed (the last guard of this section). A read hashes the blob it
# returns, whose size does not depend on how many others there are.
class _Listing:
    """``os.scandir``'s result, materialised so its entries can be counted
    and still iterated, with or without ``with``."""

    def __init__(self, entries):
        self._entries = entries

    def __iter__(self):
        return iter(self._entries)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        pass


def _count_filesystem_work(monkeypatch) -> dict:
    """Count what code in this process asks of the filesystem: descriptors
    opened, and directory ENTRIES enumerated -- by ``os.listdir`` and by
    ``os.scandir``, which between them are under ``Path.iterdir``,
    ``glob`` and ``os.walk``."""
    counts = {"opens": 0, "entries_listed": 0}
    real_open, real_listdir, real_scandir = os.open, os.listdir, os.scandir

    def counting_open(*a, **k):
        counts["opens"] += 1
        return real_open(*a, **k)

    def counting_listdir(*a, **k):
        names = real_listdir(*a, **k)
        counts["entries_listed"] += len(names)
        return names

    def counting_scandir(*a, **k):
        with real_scandir(*a, **k) as it:
            entries = list(it)
        counts["entries_listed"] += len(entries)
        return _Listing(entries)

    monkeypatch.setattr(os, "open", counting_open)
    monkeypatch.setattr(os, "listdir", counting_listdir)
    monkeypatch.setattr(os, "scandir", counting_scandir)
    return counts


def _lookup_work(store, digests, counts) -> dict:
    for k in counts:
        counts[k] = 0
    for d in digests:
        store.get(d)
    return dict(counts)


def test_an_evidence_lookup_examines_no_directory_entries(tmp_path,
                                                          monkeypatch):
    """The half of the fan-out property that belongs to this code, COUNTED.

    A lookup derives its path from the digest and opens it descriptor-
    relative: the same opens at 100 blobs and at 800, and no directory
    listed. Directory growth is visible to a lookup only through what it
    enumerates, and it enumerates nothing -- so the unit that sees growth
    reads zero, and an implementation that went looking for the blob reads
    more as the store fills (next test). The other half, the cost of one
    name lookup inside a directory the filesystem holds, is not work this
    code does; the timed guard below watches it."""
    store = EvidenceStore(tmp_path / "evidence")
    first = [store.put(f"blob {i}".encode()) for i in range(SMALL)]
    counts = _count_filesystem_work(monkeypatch)
    early = _lookup_work(store, first, counts)
    for i in range(SMALL, LARGE):
        store.put(f"blob {i}".encode())
    late = _lookup_work(store, first, counts)
    _record("evidence_lookup_entries_listed", late["entries_listed"], 0,
            DETERMINISTIC)
    _record("evidence_lookup_open_growth", late["opens"] - early["opens"], 0,
            DETERMINISTIC)
    assert early["entries_listed"] == 0 == late["entries_listed"], (
        early, late)
    assert early["opens"] == late["opens"] > 0, (early, late)


def test_the_lookup_counter_can_see_an_enumerating_lookup(tmp_path,
                                                          monkeypatch):
    """The probe, pointed at the regression it exists for: a lookup that
    confirms the blob by listing its fan-out directory. It reads more
    entries the fuller the store -- the growth the timed guard could only
    guess at from a clock."""
    from agent_substrate import evidence as ev_mod

    real = EvidenceStore._read_verified

    def enumerating(self, dg):
        if dg[ev_mod._FANOUT:] not in os.listdir(
                self.root / dg[:ev_mod._FANOUT]):
            raise ev_mod.UnknownEvidence(dg)
        return real(self, dg)

    monkeypatch.setattr(EvidenceStore, "_read_verified", enumerating)
    store = EvidenceStore(tmp_path / "evidence")
    first = [store.put(f"blob {i}".encode()) for i in range(SMALL)]
    counts = _count_filesystem_work(monkeypatch)
    early = _lookup_work(store, first, counts)
    for i in range(SMALL, LARGE):
        store.put(f"blob {i}".encode())
    late = _lookup_work(store, first, counts)
    assert late["entries_listed"] > early["entries_listed"] > 0, (early,
                                                                  late)


#: Rounds for the timed lookup guard: each store is measured this many times,
#: alternating, and its best is kept.
LOOKUP_ROUNDS = 5


def test_evidence_lookup_does_not_degrade_as_the_store_fills(tmp_path):
    """The filesystem's half of the fan-out property, and still TIMED: one
    name lookup in a fan-out directory is the filesystem's work, not this
    code's, and nothing here can count it.

    The method is what changed (D-2026-88). This compared the same blobs
    read BEFORE and AFTER filling one store -- the same-size-two-times shape
    that failed a hosted run elsewhere in this file while the property held.
    Now two stores hold the same probe blobs under the same names, one with
    700 more beside them; they are measured alternately, LOOKUP_ROUNDS times
    each, and each keeps its best. A burst of CPU steal lands on both, and a
    minimum is the measurement a burst cannot inflate."""
    small = EvidenceStore(tmp_path / "small")
    large = EvidenceStore(tmp_path / "large")
    probe = [small.put(f"blob {i}".encode()) for i in range(SMALL)]
    assert [large.put(f"blob {i}".encode()) for i in range(SMALL)] == probe
    for i in range(SMALL, LARGE):
        large.put(f"blob {i}".encode())
    best_small = best_large = float("inf")
    for _ in range(LOOKUP_ROUNDS):
        best_small = min(best_small,
                         _per_call(lambda: [small.get(d) for d in probe]))
        best_large = min(best_large,
                         _per_call(lambda: [large.get(d) for d in probe]))
    _record("evidence_lookup_fill_ratio", best_large / best_small, 3.0)
    assert best_large / best_small < 3.0, (
        f"the same blobs read {best_large / best_small:.2f}x slower from a "
        "store holding eight times as many")


# ---- resource leaks ------------------------------------------------------
def _open_fds() -> int:
    try:
        return len(os.listdir("/proc/self/fd"))
    except OSError:                             # pragma: no cover - platform
        pytest.skip("/proc/self/fd is not available here")


def test_appending_does_not_leak_file_descriptors(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="p", action="record.create", target="warm",
               payload={"record_id": "warm", "kind": "k", "proposer": "p"})
    before = _open_fds()
    for i in range(200):
        log.append(actor="p", action="record.create", target=f"r{i}",
                   payload={"record_id": f"r{i}", "kind": "k",
                            "proposer": "p"})
    after = _open_fds()
    assert after - before <= 2, (
        f"200 appends left {after - before} descriptors open; the writer "
        "lock takes one per call and must close it")


def test_verification_does_not_leak_file_descriptors(tmp_path):
    log = _fill(tmp_path / "log.jsonl", 50)
    log.verify()
    before = _open_fds()
    for _ in range(100):
        log.verify()
        log.read()
    assert _open_fds() - before <= 2


def test_evidence_writes_do_not_leak_descriptors_or_temp_files(tmp_path):
    store = EvidenceStore(tmp_path / "evidence")
    store.put(b"warm")
    before = _open_fds()
    for i in range(100):
        store.put(f"blob {i}".encode())
    assert _open_fds() - before <= 2
    leftovers = [p.name for p in (tmp_path / "evidence").rglob("*")
                 if p.is_file() and (".tmp" in p.name
                                     or p.name.startswith("."))]
    assert not leftovers, f"temporary files were left behind: {leftovers}"


def _children_and(groups=()) -> set:
    """The processes this one started and has not waited for, and any still
    running in ``groups``, whoever their parent is now. One that has ended
    there and is not its parent's yet is init's to reap, not ours. Read from
    /proc, not from `ps`, which the container image does not ship."""
    out = set()
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            raw = stat.read_text()
        except OSError:
            continue                    # it ended while the scan was running
        state, ppid, pgrp = raw[raw.rindex(")") + 2:].split()[:3]
        if int(ppid) == os.getpid() or (int(pgrp) in groups
                                        and state != "Z"):
            out.add(int(raw.split(" ", 1)[0]))
    return out


def test_the_governed_executor_leaves_no_child_processes(tmp_path):
    """A bounded execution that leaks a child has not bounded anything.

    This counted the children of the shell it asked with (`$$` in an
    ``sh -c`` is that shell), which are the same two whatever the executor
    leaves behind. It counts this process's own now, and whatever is left in
    the group of a run. The run that matters is one stopped at its bound
    with a process of its own started: in namespaces the init takes that
    with it, and without them only the group's signal does. A child that is
    left is seen."""
    if not Path("/proc/self/stat").exists():    # pragma: no cover - platform
        pytest.skip("/proc is not available here")
    from agent_substrate.execution import Executor, Limits, Outcome
    from agent_substrate.tools import Determinism, Field_, Registry, SideEffect
    from agent_substrate.tools import ToolSpec
    from agent_substrate.capability import Action, CapabilitySet, issue

    registry = Registry([ToolSpec(
        tool_id="perf.noop", version="1.0.0", summary="exit immediately",
        inputs=(Field_("x", "str"),), outputs=(),
        determinism=Determinism.BYTE_IDENTICAL,
        side_effect=SideEffect.NONE, writable_scope=(), timeout_s=10.0)])
    cap = issue(capability_id="c1", subject="w", action=Action.EXECUTE_TOOL,
                task_id="t1", tool_id="perf.noop",
                scope=("verification/stage10",), issued_seq=0)
    caps = CapabilitySet(issued={"c1": cap}, at_seq=0)
    executor = Executor(registry, workspace=tmp_path)
    before, groups = _children_and(), set()
    stuck = ("import subprocess, sys, time; subprocess.Popen([sys.executable, "
             "'-c', 'import time; time.sleep(60)']); time.sleep(60)")
    for code, bound, isolate, outcome in (
            ("pass", 10.0, True, Outcome.COMPLETED),
            (stuck, 1.0, True, Outcome.TIMED_OUT),
            (stuck, 1.0, False, Outcome.TIMED_OUT)):
        r = executor.run(
            tool_id="perf.noop", actor="w", task_id="t1", capability_id="c1",
            capabilities=caps, inputs={"x": "1"},
            argv=[sys.executable, "-c", code], cwd=tmp_path,
            limits=Limits(wall_seconds=bound, isolate=isolate),
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
        assert r.outcome is outcome, r.reason
        groups.add(r.pgid)
    # the signal is sent; what it ends takes a moment to be gone
    until = time.monotonic() + 5.0
    while left := _children_and(groups) - before:
        if time.monotonic() >= until:
            break
        time.sleep(0.05)
    assert left == set(), f"processes the runs left behind: {sorted(left)}"
    # CONTROL: one that is left is seen, ended or not
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        assert child.pid in _children_and() - before
    finally:
        child.wait()


# ---- shape, not just a ceiling -------------------------------------------
#
# R49 said these guards were "ratios only, at two sizes", and that a defect
# that is linear-with-a-large-constant would be invisible to them. Two points
# fit any line; three have a slope. Each guard below measures the same
# operation at 100, 400 and 1600 records and asserts on the fitted exponent.

def test_one_interrupted_call_does_not_decide_a_measurement():
    """D-2026-132. An operation that takes 30 ms, whose FIRST call is
    delayed to 150 ms -- what a preemption does to the largest point of a
    curve, where one call already clears the floor. The measurement must
    report the operation, not the interruption; with a single batch it
    reported 150 ms and failed a linear algorithm as superlinear."""
    calls = []

    def op():
        time.sleep(0.15 if not calls else 0.03)
        calls.append(1)

    assert _per_call(op) < 0.1


def test_a_uniformly_slow_operation_is_not_hidden():
    """CONTROL: the minimum is not a way to make slow code look fast. An
    operation slow in every call is measured slow."""
    assert _per_call(lambda: time.sleep(0.03)) >= 0.03


def test_full_verification_has_a_linear_shape(tmp_path):
    sizes, times = _curve(
        lambda n: (lambda log=_fill(tmp_path / f"v{n}.jsonl", n):
                   (lambda: EventLog(log.path).verify()))())
    exp = _exponent(sizes, times)
    _record("full_verification", exp, EXPONENT_CEILING)
    assert exp < EXPONENT_CEILING, (
        f"verification scales as n^{exp:.2f} over {sizes}: "
        f"{[round(t * 1000, 2) for t in times]} ms")


def test_projection_load_has_a_linear_shape(tmp_path):
    sizes, times = _curve(
        lambda n: (lambda log=_fill(tmp_path / f"p{n}.jsonl", n):
                   (lambda: AuthorityStore(EventLog(log.path)).load()))())
    exp = _exponent(sizes, times)
    _record("projection_load", exp, EXPONENT_CEILING)
    assert exp < EXPONENT_CEILING, (
        f"loading the projection scales as n^{exp:.2f} over {sizes}: "
        f"{[round(t * 1000, 2) for t in times]} ms")


def test_independent_reconstruction_has_a_linear_shape(tmp_path):
    sizes, times = _curve(
        lambda n: (lambda log=_fill(tmp_path / f"r{n}.jsonl", n):
                   (lambda: reconstruct(EventLog(log.path))))())
    exp = _exponent(sizes, times)
    _record("independent_reconstruction", exp, EXPONENT_CEILING)
    assert exp < EXPONENT_CEILING, (
        f"independent reconstruction scales as n^{exp:.2f} over {sizes}: "
        f"{[round(t * 1000, 2) for t in times]} ms")


def test_the_exponent_fit_can_actually_see_a_quadratic(tmp_path):
    """The discriminator, checked rather than assumed.

    A shape guard whose fit cannot distinguish n from n^2 would pass
    everything, and nothing else in this file would notice. So the fit is
    handed a deliberately quadratic operation and has to say so.
    """
    def quadratic(n):
        data = list(range(n))

        def op():
            total = 0
            for i in data:
                for j in data:
                    total += i ^ j
            return total
        return op

    # Smaller sizes than the real guards use: n^2 at 1600 is 2.5 million
    # inner steps per call, and the point here is the SHAPE of the fit, not
    # the magnitude. The SPREAD is theirs, 16x. At 4x, (60, 120, 240), a
    # machine that was busy while the smallest was timed fitted this to
    # n^1.43 (AUD-233): over twice the range, the same interference moves
    # the slope half as far.
    sizes, times = _curve(quadratic, sizes=(60, 240, 960))
    exp = _exponent(sizes, times)
    assert exp > EXPONENT_CEILING, (
        f"a genuinely quadratic operation fitted n^{exp:.2f}; the fit "
        "cannot see the shapes it is used to refuse")

    def linear(n):
        data = list(range(n))
        return lambda: sum(data)

    lin_exp = _exponent(*_curve(linear, sizes=(30000, 120000, 480000)))
    assert lin_exp < EXPONENT_CEILING, (
        f"a genuinely linear operation fitted n^{lin_exp:.2f}; the fit "
        "refuses shapes it is supposed to accept, so every guard using it "
        "would fail on healthy code")


# ---- one governed operation, against a growing history -------------------
def test_one_governed_operation_does_not_get_slower_as_the_history_grows(
        tmp_path):
    """The cost that WAS quadratic and that no guard here covered.

    Every scaling guard above measures a whole-history operation -- verify,
    load, reconstruct -- and each of those is linear and always was. What
    nothing measured is the cost of ONE governed operation as the history
    behind it grows, and that was O(history): every reducer re-reads the log
    before it decides, and it did so with a full read.

    A profile of 120 campaign cycles spent 10 of its 13 seconds inside
    read(), and doubling the campaign quadrupled its wall time. Nothing was
    wrong with any single operation, which is exactly why it survived: this
    is the third time this repository has recorded a quadratic path, and the
    first two were found the same way.
    """
    def cycle_cost(prefix: int) -> float:
        # The prefix is HISTORY, not queue. Pre-enqueued jobs would grow the
        # live queue too, and reconcile visits every pending job by design --
        # measuring that would conflate "the log is long" with "there is
        # more work", and only the first is the property under test.
        _fill(tmp_path / f"h{prefix}.jsonl", prefix)
        log = EventLog(tmp_path / f"h{prefix}.jsonl")
        pol = PolicyStore(log).load()
        pol.publish(default_policy(), actor="owner")
        sched = Scheduler(log, policy=pol, policy_id="scheduler.default",
                          capacity={"slots": 64}).load()
        def twenty():
            for i in range(20):
                jid = f"m{i}"
                sched.enqueue(job_id=jid, work_digest=digest({"m": i}),
                              submitter="p1")
                sched.reconcile()
                sched.dispatch(job_id=jid, worker="w1", lease_id=f"L{i}",
                               lease_seqs=200)
                sched.report(job_id=jid, worker="w1")
        return _count_rehashes(twenty)

    # COUNTED, NOT TIMED (D-2026-46 follow-up). This guard timed inline with
    # time.perf_counter() rather than through _per_call, so the scan that
    # converted the other six classified it as neither timed nor counted and
    # I reported "two remain timed" when three did. It then failed a hosted
    # run at 5.88x against a 4.0 ceiling, on a tree whose property was
    # intact: measured here, the work is IDENTICAL at both history sizes.
    #
    # Note the unit. _count_full_passes reads zero here, because the
    # scheduler catches up incrementally and never calls EventLog.read --
    # which is D-2026-32's own repair. Re-hashes are what a history re-read
    # would show up as, so they are the unit that can still see the
    # regression this test exists for.
    short = cycle_cost(50)
    long = cycle_cost(1200)
    assert short > 0, "the operations re-hashed nothing: a count of nothing"
    _record("governed_operation_vs_history", long / short if short else 1, 1.0,
            DETERMINISTIC)
    assert long == short, (
        f"twenty governed operations cost {long} re-hashes behind 1200 "
        f"records and {short} behind 50. Equal is the property: the "
        "per-operation cost must not know how long the history is. Measured "
        "at 239 and 239 when this was written, with the history 1150 "
        "records longer")


# ---- the tracked history -------------------------------------------------
#
# R49 said there was "no tracked history of measurements, so a slow drift
# across many commits would not be noticed". docs/performance_baseline.json
# is that history, tools/performance_baseline.py writes it, and the tests
# below stop the file and the code drifting apart from each other -- which is
# the failure mode of every baseline file anybody has ever kept.

BASELINE = ROOT / "docs" / "performance_baseline.json"


def _baseline() -> dict:
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def test_the_baseline_exists_and_holds_observations():
    doc = _baseline()
    assert doc["schema_version"] == 1
    guards = doc["guards"]
    assert guards, "an empty baseline records no history and detects no drift"
    for name, g in guards.items():
        assert g["observations"], f"{name} has a ceiling and no measurements"
        for o in g["observations"]:
            assert isinstance(o["value"], (int, float))
            assert o["commit"] and o["recorded"], (
                f"{name}: an observation with no commit and no time cannot "
                "be placed in a history")


def test_every_recorded_ceiling_is_the_one_the_suite_enforces():
    """The file and the code must not drift apart.

    A baseline that remembers a ceiling the suite has since loosened would
    report a healthy history while the guard passes everything -- which is
    the way a baseline file usually fails: quietly, and in the reassuring
    direction.
    """
    enforced = {
        "full_verification": EXPONENT_CEILING,
        "projection_load": EXPONENT_CEILING,
        "independent_reconstruction": EXPONENT_CEILING,
        "evidence_lookup_fill_ratio": 3.0,
    }
    doc = _baseline()
    assert set(doc["guards"]) == set(enforced), (
        f"the baseline names {sorted(doc['guards'])} and the suite records "
        f"{sorted(enforced)}; a guard in one and not the other is a "
        "measurement nobody is keeping or a history of nothing")
    for name, ceiling in enforced.items():
        assert doc["guards"][name]["ceiling"] == ceiling, (
            f"{name}: the baseline remembers a ceiling of "
            f"{doc['guards'][name]['ceiling']} and the suite enforces "
            f"{ceiling}")


def test_a_retired_guard_keeps_its_history_and_its_reason():
    """governed_operation_vs_history was a timed ratio under a 4.0 ceiling
    and became an exact re-hash count whose property is equality
    (D-2026-46 follow-up). Its timed observations stayed in the history
    under the old ceiling, and the drift check compared counts against
    them; the test above pinned the stale 4.0 rather than what the suite
    records (D-2026-107). The series is retired, kept, and never appended
    to again."""
    doc = _baseline()
    retired = doc.get("retired", {})
    assert "governed_operation_vs_history" in retired
    for name, r in retired.items():
        assert name not in doc["guards"]
        assert r["reason"].strip() and r["observations"]


def test_the_latest_recorded_observation_is_under_its_ceiling():
    for name, g in _baseline()["guards"].items():
        latest = g["observations"][-1]
        assert latest["value"] < g["ceiling"], (
            f"{name}: the last recorded measurement {latest['value']} is at "
            f"or above the ceiling {g['ceiling']} -- a history recorded from "
            "a failing run is a history of the wrong system")


def _recorder(tmp_path, monkeypatch, ran, wrote):
    """The recorder's main() with the suite it starts stood in for: one that
    exits ``ran`` and writes ``wrote``. Returns its status and the history
    it was to append to."""
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    import performance_baseline as PB

    history = tmp_path / "baseline.json"
    history.write_bytes(BASELINE.read_bytes())
    monkeypatch.setattr(PB, "ROOT", tmp_path)
    monkeypatch.setattr(PB, "BASELINE", history)

    def suite(argv, *, env, **kw):
        if wrote is not None:
            Path(env["HARNESS_PERF_OUT"]).write_text(wrote)
        return subprocess.CompletedProcess(argv, ran, "", "")

    monkeypatch.setattr(PB.subprocess, "run", suite)
    monkeypatch.setattr(sys, "argv", ["performance_baseline.py", "--record"])
    try:
        return PB.main(), history
    except SystemExit as exc:
        return exc.code, history


#: What a guard publishes, under its ceiling.
_MEASURED = json.dumps({"guard": "probe", "value": 1.0, "ceiling": 2.0,
                        "kind": "ENVIRONMENT_SENSITIVE_TIMING"}) + "\n"


@pytest.mark.parametrize("ran, wrote, says", [
    (1, _MEASURED, "did not pass"), (0, None, "recorded nothing"),
    (0, "", "no guard published a measurement")])
def test_the_recorder_refuses_to_record_nothing(tmp_path, monkeypatch, capsys,
                                                ran, wrote, says):
    """The anti-vacuity check on the recorder itself.

    A tool that ran the suite, collected no measurements and wrote an empty
    history would report success and leave a file that proves nothing. This
    repository already carries that defect once, in a verifier that
    compared zero files and printed IDENTICAL.

    One suite failed after its guards had published numbers, one passed and
    wrote no file, and one passed and wrote an empty one. Each time the
    recorder ends with an error and the history is not touched. This
    searched the tool's source for two words until it was asked to do it.
    """
    status, history = _recorder(tmp_path, monkeypatch, ran, wrote)
    assert status not in (0, None)
    assert says in f"{status} {capsys.readouterr().err}"
    assert history.read_bytes() == BASELINE.read_bytes()


def test_the_recorder_records_what_a_suite_that_passed_published(
        tmp_path, monkeypatch, capsys):
    """CONTROL for the refusals above: the same number, from a suite that
    passed, is appended to the history."""
    status, history = _recorder(tmp_path, monkeypatch, 0, _MEASURED)
    assert status in (0, None), capsys.readouterr()
    before, after = json.loads(BASELINE.read_text()), json.loads(
        history.read_text())
    assert set(after["guards"]) - set(before["guards"]) == {"probe"}
    (seen,) = after["guards"].pop("probe")["observations"]
    assert seen["value"] == 1.0
    assert after == before


# ---------------------------------------------------------------------------
# D-2026-32 (P1): the time guard could not see the work.
#
# test_one_governed_operation_does_not_get_slower_as_the_history_grows above
# measures WALL TIME and passed at a ratio of ~1.1 against a ceiling of 4.0,
# while one governed artifact run was performing TWENTY-SIX full chain
# verifications -- reading 391 records on the first run of a fresh log and
# 3,544 on the sixth. A governed run is dominated by a subprocess, so hashing
# three thousand records is microseconds against 1.2 seconds. The guard was
# real, it was measuring the wrong quantity, and it would have stayed green
# for a very long time.
#
# EventLog.advance exists for precisely this and says so in its own
# docstring: "That is the quadratic defect this repository has already
# recorded twice, in a third place." This was the third place. The WRITE path
# was never the problem -- append has always carried an anchor -- it was the
# READ of the head that went back to the beginning, eighteen times per run.
#
# What this test locks is the thing the time guard cannot see: the number of
# FULL chain verifications one governed operation performs must not grow with
# the history.
# ---------------------------------------------------------------------------

def _count_full_passes(fn):
    """Run ``fn`` and return (passes, records read) for EventLog.read.

    WHY ``read`` AND NOT ``verify`` (D-2026-41)

    This counted calls to ``EventLog.verify`` and called them "full chain
    verifications". They were not the same thing, and the gap was not small:
    a warm governed run made **11 verify() calls and 19 passes over the
    log**, because ``projection()`` verified and then read the file AGAIN.
    The ceiling was 13, the real number was 19, and the guard passed --
    because it counted the wrong unit.

    Counting passes also survives the repair that closed the window. With
    ``read_verified`` there are two entry points to a whole-chain check, so
    a probe watching one of them would have reported 11 -> 3 and read like
    an improvement it was not measuring. A pass over the file is a pass over
    the file whichever function asked for it.
    """
    from agent_substrate.events import EventLog as _EL

    seen = {"passes": 0, "records": 0}
    real = _EL.read

    def counting(self, *, strict: bool = True, **kw):
        events = real(self, strict=strict, **kw)
        seen["passes"] += 1
        seen["records"] += len(events)
        return events

    _EL.read = counting
    try:
        fn()
    finally:
        _EL.read = real
    return seen["passes"], seen["records"]


#: Whole-log PASSES one governed artifact run may make. Every number here was
#: measured, none chosen:
#:
#:     first run, brand-new caller and EMPTY log : 14   <-- the maximum
#:     second run, same caller (now warm)        : 11
#:     third run, same caller                    : 11
#:     fresh caller over an EXISTING log         : 13
#:     same caller again                         : 11
#:
#: Records read grow (167, 398, 653, 1067, 1196) and passes do not. That
#: flatness is the property this guards; the ceiling is just where it sits.
#:
#: Eleven on a warm caller: eight from ``projection()`` -- six inside
#: ``_move``, one in ``run``, one in ``recover`` -- and three from
#: ``capability.issue``, which verifies to establish the seq a grant is in
#: force from. The extra two or three on a cold caller are ``_head_seq``
#: verifying the whole chain once, fail-closed, before it has an anchor to
#: advance from: once per caller, not once per operation.
#:
#: READ THIS BEFORE CONCLUDING THE BOUND WAS LOOSENED. It was 13, and it is
#: now 14, and that is a TIGHTENING. Until D-2026-41 this counted ``verify()``
#: CALLS while calling them full chain verifications, and a warm run made 11
#: of those while making 19 passes over the log -- ``projection()`` verified
#: and then read the file again. Against the unit named, the true figures
#: were 19 warm and 22 on a fresh log, both far above the ceiling of 13 that
#: was never compared with them. Closing that window removed eight passes per
#: run; 14 is the measured maximum of what remains.
#:
#: It is deliberately not 1 -- the residual eight and three are a measured,
#: recorded gap (D-2026-32), not a closed one, and writing 1 here would
#: assert something this code does not do.
MAX_FULL_LOG_PASSES_PER_GOVERNED_RUN = 14


def _governed(tmp_path, name: str):
    from agent_substrate.evidence import EvidenceStore as _ES
    from agent_substrate.governed_tasks import GovernedTasks

    base = ROOT / "verification" / "stage10" / f"_pytest_perf_{name}"
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True)
    g = GovernedTasks(root=ROOT, log=EventLog(base / "log.jsonl"),
                        evidence=_ES(base / "evidence"))
    g.out_rel = f"verification/stage10/_pytest_perf_{name}/out"
    return g, base


def test_a_governed_run_verifies_the_whole_chain_a_bounded_number_of_times(
        tmp_path):
    """The count, and that it does not grow with the history.

    Two runs, the second behind a longer log. If the number of full
    verifications were a function of the history this would show it, and if
    somebody puts ``self.log.verify().head_seq`` back into the production
    caller the count goes straight past the ceiling.
    """
    g, base = _governed(tmp_path, "verifycount")
    try:
        def one(i):
            return lambda: g.run(
                tool_id="stage10.emit_artifact",
                inputs={"out_dir": g.out_rel, "name": f"a{i}.json",
                        "payload": {"label": "MODEL_ONLY", "value": i}})

        first_calls, first_records = _count_full_passes(one(0))
        for i in range(1, 4):
            one(i)()
        later_calls, later_records = _count_full_passes(one(4))

        _record("governed_run_full_log_passes", later_calls,
                MAX_FULL_LOG_PASSES_PER_GOVERNED_RUN, DETERMINISTIC)
        _record("governed_run_pass_growth", later_calls - first_calls, 0,
                DETERMINISTIC)
        assert first_calls <= MAX_FULL_LOG_PASSES_PER_GOVERNED_RUN, (
            f"a governed run made {first_calls} whole-log passes on "
            f"a fresh log; the ceiling is "
            f"{MAX_FULL_LOG_PASSES_PER_GOVERNED_RUN}")
        assert later_calls <= MAX_FULL_LOG_PASSES_PER_GOVERNED_RUN, (
            f"a governed run made {later_calls} whole-log passes "
            f"behind a longer history, against a ceiling of "
            f"{MAX_FULL_LOG_PASSES_PER_GOVERNED_RUN}; the COUNT is "
            "growing with the log, which is the shape that made this "
            "quadratic")
        assert later_calls <= first_calls, (
            f"{first_calls} passes on a fresh log and {later_calls} "
            "behind a longer one: the count is a function of the history")
        # Anti-vacuity: the measurement has to be seeing something. A run
        # that verified nothing would satisfy every assertion above.
        assert first_calls > 0 and later_records > first_records, (
            "the probe recorded no log reading at all, so the "
            "assertions above are about nothing")
    finally:
        if base.exists():
            shutil.rmtree(base)


def test_a_withdrawn_run_in_the_history_costs_no_pass_more(tmp_path):
    """What a run is shown leaves out what rests on a run whose verdict was
    withdrawn (AUD-392), so every run asks which those are. It asks the tasks
    as they stood when this runner last moved one, and what was written since:
    asked of the whole log, it took each run past the ceiling."""
    g, base = _governed(tmp_path, "withdrawnpasses")
    try:
        def one(i):
            return g.run(
                tool_id="stage10.emit_artifact",
                inputs={"out_dir": g.out_rel, "name": f"a{i}.json",
                        "payload": {"label": "MODEL_ONLY", "value": i}})

        first = one(0)
        before, _ = _count_full_passes(lambda: one(1))
        g.invalidate(first.task_id, reason="its input was wrong")
        after, _ = _count_full_passes(lambda: one(2))
        assert 0 < after <= before <= MAX_FULL_LOG_PASSES_PER_GOVERNED_RUN, (
            f"{before} whole-log passes, and {after} behind a run whose "
            "verdict was withdrawn")
    finally:
        if base.exists():
            shutil.rmtree(base)


def test_the_pass_probe_can_actually_see_a_regression(tmp_path):
    """Anti-vacuity for the ceiling.

    A counter that always reported zero would pass the test above no matter
    what the production caller did. This drives the count past the ceiling
    deliberately and requires the probe to notice.
    """
    from agent_substrate.events import EventLog as _EL

    log = EventLog(tmp_path / "probe.jsonl")
    log.append(actor="a", action="record.create", target="r",
               payload={"record_id": "r", "kind": "k", "proposer": "a"})

    def over_the_ceiling():
        for _ in range(MAX_FULL_LOG_PASSES_PER_GOVERNED_RUN + 1):
            _EL.verify(log)

    calls, records = _count_full_passes(over_the_ceiling)
    assert calls == MAX_FULL_LOG_PASSES_PER_GOVERNED_RUN + 1
    assert calls > MAX_FULL_LOG_PASSES_PER_GOVERNED_RUN
    assert records == calls, "each pass read the one record there is"


def test_the_probe_counts_BOTH_ways_into_a_whole_chain_check(tmp_path):
    """D-2026-41: two entry points, and a probe watching one of them lies.

    `verify()` and `read_verified()` both walk the whole log. A probe that
    counted `verify` calls would have reported this loop as zero work, and
    would have reported the D-2026-41 repair as 11 passes becoming 3 -- an
    improvement it was not measuring, in the direction that makes a guard
    look better while the system does the same thing.
    """
    from agent_substrate.events import EventLog as _EL

    log = EventLog(tmp_path / "both.jsonl")
    log.append(actor="a", action="record.create", target="r",
               payload={"record_id": "r", "kind": "k", "proposer": "a"})

    def three_each():
        for _ in range(3):
            _EL.verify(log)
        for _ in range(3):
            _EL.read_verified(log)

    passes, _ = _count_full_passes(three_each)
    assert passes == 6, (
        f"the probe saw {passes} passes where six whole-log reads happened; "
        "a check reached through the other entry point is still a check")


def test_counting_re_hashes_would_SEE_a_quadratic_append_path(tmp_path):
    """ANTI-VACUITY for every guard D-2026-46 converted.

    Five assertions now read `large - small == LARGE - SMALL`. A counter
    wired to something that does not grow would satisfy all five and measure
    nothing, which is exactly the failure mode this file keeps finding
    elsewhere.

    So: a deliberately quadratic append path -- one that re-verifies the
    whole chain on every append, which is what the original defect did --
    must be caught, and caught by a mile rather than by a tolerance.
    """
    log = EventLog(tmp_path / "q.jsonl")

    def quadratic_fill(n):
        for i in range(n):
            log.append(actor="p", action="record.create", target=f"q{i}",
                       payload={"record_id": f"q{i}", "kind": "k",
                                "proposer": "p"})
            log.verify()                # the shape of the original defect

    small = _count_rehashes(lambda: quadratic_fill(SMALL // 10))
    linear_would_be = SMALL // 10
    assert small > linear_would_be * 3, (
        f"a quadratic append path re-hashed {small} times for "
        f"{linear_would_be} appends; the counter cannot see the regression "
        "the five converted guards exist to rule out")

    with pytest.raises(AssertionError, match="extra re-hashes"):
        assert_linear_in_records("a deliberately quadratic path",
                                 small, small * 40)
