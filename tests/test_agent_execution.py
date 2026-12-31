"""Capabilities, tool contracts, and bounded execution.

Written adversarially. The system must resist a mistaken, stale or hostile
caller WITHOUT relying on that caller's cooperation, so almost every test here
is an attempt to get authority the caller was not granted.
"""
from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = str(HERE.parent)
for _p in (ROOT, str(HERE)):    # so hangguard imports without pytest too
    if _p not in sys.path:
        sys.path.insert(0, _p)

from agent_substrate.capability import (  # noqa: E402
    Action, Capability, CapabilityDenied, CapabilityError,
    CapabilityExpired, CapabilityNotYetIssued, CapabilityRevoked,
    CapabilitySet, CapabilityUnknown, NotTheIssuer, Request,
    capability_from_record, digest_is_consistent, issue,
)
from agent_substrate import execution as X  # noqa: E402
from agent_substrate.execution import (  # noqa: E402
    RETRYABLE, SUCCESSFUL, CancellationToken, ExecutionResult, Executor,
    Limits, Outcome, namespace_isolation, run_bounded,
)
from agent_substrate.tools import (  # noqa: E402
    Determinism, Field_, OutputFile, Registry, SideEffect,
    ToolContractViolation, ToolError, ToolNotRegistered, ToolSpec,
)
from hangguard import deadline  # noqa: E402

PY = sys.executable
SCOPE = ("verification/stage10/probe",)


def _spec(**kw):
    base = dict(tool_id="probe", version="1.0", summary="a probe",
                inputs=(Field_("n", "int"),),
                determinism=Determinism.BYTE_IDENTICAL,
                writable_scope=SCOPE, timeout_s=60.0)
    base.update(kw)
    return ToolSpec(**base)


def _cap(**kw):
    base = dict(capability_id="c1", subject="agent-1",
                action=Action.EXECUTE_TOOL, task_id="t1", tool_id="probe",
                scope=SCOPE, issued_seq=1)
    base.update(kw)
    return issue(**base)


@pytest.fixture()
def env(tmp_path):
    spec = _spec()
    cap = _cap()
    return {
        "spec": spec,
        "registry": Registry([spec]),
        "caps": CapabilitySet(issued={"c1": cap}, at_seq=2),
        "cap": cap,
        "ws": tmp_path,
        "ex": Executor(Registry([spec]), workspace=tmp_path),
    }


def _run(env, argv, **kw):
    kw.setdefault("inputs", {"n": 1})
    kw.setdefault("env", {"PATH": "/usr/bin:/bin"})
    return env["ex"].run(tool_id="probe", actor="agent-1", task_id="t1",
                         capability_id="c1", capabilities=env["caps"],
                         argv=argv, **kw)


def _in_scope(ws, name):
    """A file the tool may write: one under its declared scope.

    A tool is confined to that scope (D-2026-157). Told to write anywhere
    else it is refused, so a marker placed there is absent whether or not
    the tool ran, and its absence says nothing."""
    d = Path(ws) / SCOPE[0]
    d.mkdir(parents=True, exist_ok=True)
    return d / name


# --- capabilities are bounded grants, not flags -----------------------------

def test_a_grant_authorizes_exactly_what_it_names(env):
    edge = env["caps"].check("c1", Request(
        "agent-1", Action.EXECUTE_TOOL, "t1", "probe",
        ("verification/stage10/probe/out.json",)))
    assert edge.capability_id == "c1"


@pytest.mark.parametrize("req,exc,match", [
    (Request("agent-2", Action.EXECUTE_TOOL, "t1", "probe"),
     CapabilityDenied, "not 'agent-2'"),
    (Request("agent-1", Action.EXECUTE_TOOL, "t2", "probe"),
     CapabilityDenied, "confined to task"),
    (Request("agent-1", Action.EXECUTE_TOOL, "t1", "other_tool"),
     CapabilityDenied, "permits tool"),
    (Request("agent-1", Action.WRITE_PATHS, "t1", "probe",
             ("verification/stage10/probe/out.json",)),
     CapabilityDenied, "permits EXECUTE_TOOL"),
    (Request("agent-1", Action.EXECUTE_TOOL, "t1", "probe", ("README.md",)),
     CapabilityDenied, "does not cover"),
])
def test_a_grant_is_not_portable(env, req, exc, match):
    """Each dimension separately: actor, task, tool, action, path.

    A grant that leaks along any one of these is a confused deputy waiting to
    happen -- the holder does something legitimate on behalf of a request that
    was not the one authorized.
    """
    with pytest.raises(exc, match=match):
        env["caps"].check("c1", req)


@pytest.mark.parametrize("held, asked", [
    (h, a) for h in Action for a in Action if h is not a],
    ids=lambda a: a.value)
def test_a_grant_for_one_action_is_none_for_another(held, asked):
    """To run a tool, to write and to read are three grants, each over the
    same paths here. The request is one the grant covers in all but its
    action, which is refused; asked for the action it names, it stands."""
    grant = _cap(action=held, tool_id="probe" * (
        held is Action.EXECUTE_TOOL))       # no other grant names a tool
    caps = CapabilitySet(issued={"c1": grant}, at_seq=2)
    where = ("verification/stage10/probe/out.json",)
    with pytest.raises(CapabilityDenied,
                       match=f"permits {held.value}, not {asked.value}"):
        caps.check("c1", Request("agent-1", asked, "t1", "probe", where))
    assert caps.check("c1", Request("agent-1", held, "t1", "probe",
                                    where)) is grant


def test_scope_matching_is_by_path_component_not_by_string_prefix(env):
    """``stage10/probe2`` is not inside ``stage10/probe``.

    It IS a string prefix of it. A scope check written with ``startswith``
    grants the sibling directory, which is the kind of near-miss that looks
    right in review and is wrong in production.
    """
    with pytest.raises(CapabilityDenied, match="does not cover"):
        env["caps"].check("c1", Request(
            "agent-1", Action.EXECUTE_TOOL, "t1", "probe",
            ("verification/stage10/probe2/out.json",)))
    # ...and the real child is covered.
    env["caps"].check("c1", Request(
        "agent-1", Action.EXECUTE_TOOL, "t1", "probe",
        ("verification/stage10/probe/deep/out.json",)))


def test_a_capability_that_was_never_issued_authorizes_nothing(env):
    """Unforgeability comes from the issuing record, not from a secret value."""
    with pytest.raises(CapabilityUnknown, match="was ever issued"):
        env["caps"].check("forged", Request(
            "agent-1", Action.EXECUTE_TOOL, "t1", "probe"))


def test_revocation_takes_effect_immediately(env):
    revoked = CapabilitySet(issued={"c1": env["cap"]},
                            revoked=frozenset({"c1"}), at_seq=2)
    with pytest.raises(CapabilityRevoked, match="was revoked"):
        revoked.check("c1", Request("agent-1", Action.EXECUTE_TOOL, "t1",
                                    "probe"))


def test_expiry_is_measured_in_sequence_numbers_not_wall_time(env):
    """Wall clocks move backwards; the log's order does not.

    An expiry in wall time has a different answer depending on whose clock you
    ask. Expressed in seq, every reader of the same log agrees.
    """
    cap = _cap(expires_after_seq=10)
    assert CapabilitySet(issued={"c1": cap}, at_seq=10).check(
        "c1", Request("agent-1", Action.EXECUTE_TOOL, "t1", "probe"))
    with pytest.raises(CapabilityExpired, match="expired after seq 10"):
        CapabilitySet(issued={"c1": cap}, at_seq=11).check(
            "c1", Request("agent-1", Action.EXECUTE_TOOL, "t1", "probe"))


def test_revocation_is_checked_before_expiry(env):
    """The first thing that is wrong is the thing an operator can act on."""
    cap = _cap(expires_after_seq=5)
    both = CapabilitySet(issued={"c1": cap}, revoked=frozenset({"c1"}),
                         at_seq=99)
    with pytest.raises(CapabilityRevoked):
        both.check("c1", Request("agent-1", Action.EXECUTE_TOOL, "t1", "probe"))


@pytest.mark.parametrize("scope", [
    ["/etc/passwd"], ["../secret"], ["a/../../b"], [], ["."], [""],
])
def test_a_scope_that_could_mean_two_things_is_refused(scope):
    """Refused rather than normalised: normalising changes the grant."""
    with pytest.raises(CapabilityError):
        _cap(scope=scope)


def test_a_grant_that_expires_before_it_was_issued_is_refused():
    with pytest.raises(CapabilityError, match="never valid"):
        _cap(issued_seq=10, expires_after_seq=3)


def test_execute_tool_without_a_tool_id_is_refused():
    """A grant to run 'some tool' is a grant to run any tool."""
    with pytest.raises(CapabilityError, match="requires a tool_id"):
        issue(capability_id="c", subject="a", action=Action.EXECUTE_TOOL,
              task_id="t", scope=SCOPE, issued_seq=1)


def test_a_non_execute_grant_may_not_carry_a_tool_id():
    with pytest.raises(CapabilityError, match="does not take a tool_id"):
        issue(capability_id="c", subject="a", action=Action.WRITE_PATHS,
              task_id="t", tool_id="probe", scope=SCOPE, issued_seq=1)


def test_a_capability_digest_is_not_a_bearer_token(env):
    """Pinned as a LIMIT so nobody later treats the digest as authorization.

    It is derived from public fields, so anyone who can read a grant can
    recompute it. It is useful for noticing a record whose fields and digest
    disagree, and useless for proving anyone was granted anything.
    """
    cap = env["cap"]
    assert digest_is_consistent(cap, cap.digest())
    assert not digest_is_consistent(cap, "0" * 64)
    forged = Capability(**{**cap.__dict__, "subject": "attacker"})
    assert forged.digest() != cap.digest(), "fields must bind the digest"
    # Recomputing a digest for the forged grant does not make it usable: the
    # check consults the issued set, never the digest. Neither the digest
    # nor the real grant's id carries the forged subject past it.
    req = Request("attacker", Action.EXECUTE_TOOL, "t1", "probe")
    with pytest.raises(CapabilityUnknown):
        env["caps"].check(forged.digest(), req)
    with pytest.raises(CapabilityDenied, match="not 'attacker'"):
        env["caps"].check(forged.capability_id, req)


def test_a_grant_round_trips_through_its_log_record(env):
    rebuilt = capability_from_record(env["cap"].body())
    assert rebuilt.digest() == env["cap"].digest()


@pytest.mark.parametrize("drop", ["capability_id", "subject", "task_id",
                                  "scope", "issued_seq"])
def test_a_malformed_capability_record_is_refused(env, drop):
    rec = env["cap"].body()
    del rec[drop]
    with pytest.raises(CapabilityError):
        capability_from_record(rec)


@pytest.mark.parametrize("wall", [10 ** 400, "noon", [1.0], True,
                                  float("nan"), float("inf")])
def test_a_capability_record_whose_wall_time_is_no_number_is_refused(
        env, wall):
    """AUD-039. The wall time is recorded for humans and decides nothing,
    but the record carrying it is read back from the log: an integer no
    float holds raised OverflowError, and a string ValueError, where every
    other malformed record is refused."""
    rec = {**env["cap"].body(), "issued_wall_time": wall}
    with pytest.raises(CapabilityError, match="issued_wall_time"):
        capability_from_record(rec)


# --- tools: default deny ----------------------------------------------------

def test_an_unregistered_tool_does_not_run(env):
    """Conforming to a schema is not permission."""
    with pytest.raises(ToolNotRegistered, match="not registered"):
        env["registry"].get("rm_rf")


def test_the_registry_cannot_grow_after_construction(env):
    """A tool that appears at runtime is a tool nobody reviewed."""
    with pytest.raises(ToolError, match="frozen"):
        env["registry"]._add(_spec(tool_id="late"))


@pytest.mark.parametrize("bad", [None, 42, "", b"probe", ("probe",)])
def test_a_non_string_tool_id_is_refused_not_coerced(env, bad):
    with pytest.raises(ToolNotRegistered):
        env["registry"].get(bad)


@pytest.mark.parametrize("inputs,match", [
    ({"n": "1"}, "expected int"),
    ({"n": True}, "is a bool"),
    ({}, "missing 'n'"),
    ({"n": 1, "extra": 2}, "undeclared fields"),
    ([], "must be an object"),
])
def test_the_contract_is_the_whole_interface(env, inputs, match):
    with pytest.raises(ToolContractViolation, match=match):
        env["spec"].validate_inputs(inputs)


def test_a_field_takes_what_its_contract_lists_and_names_a_type_it_knows():
    spec = _spec(inputs=(Field_("how", "str", choices=("fast", "slow")),))
    spec.validate_inputs({"how": "slow"})
    with pytest.raises(ToolContractViolation, match="'later', not one of"):
        spec.validate_inputs({"how": "later"})
    with pytest.raises(ToolContractViolation, match="unknown type 'number'"):
        _spec(inputs=(Field_("n", "number"),)).validate_inputs({"n": 1})


@pytest.mark.parametrize("inputs, says", [
    (["dir"], "cannot be resolved against list"),
    ({}, "needs input 'dir' to know where"),
    ({"dir": 7}, "needs input 'dir' as a str, got int"),
], ids=repr)
def test_an_output_is_placed_by_inputs_that_say_where(inputs, says):
    spec = _spec(inputs=(Field_("dir", "str"),),
                 output_files=(OutputFile("a", "{dir}/x"),))
    with pytest.raises(ToolContractViolation, match=says):
        spec.resolve_outputs(inputs)


@pytest.mark.parametrize("over, says", [
    (dict(tool_id=""), "tool_id must be"),
    (dict(tool_id=7), "tool_id must be"),
    (dict(determinism="BYTE_IDENTICAL"), "must be a Determinism"),
    (dict(side_effect="SCOPED_WRITES"), "must be a SideEffect"),
    (dict(outputs=(Field_("n", "int"),)), "duplicate field names"),
    (dict(compensation=None), "compensation must be a str"),
    (dict(compensating_tool=None), "compensating_tool must be a str"),
    (dict(is_compensation=1), "is_compensation must be a bool"),
    (dict(output_files=("x",)), "OutputFile entries"),
    (dict(output_files=(OutputFile("", "x"),)), "a non-empty name"),
    (dict(output_files=(OutputFile(7, "x"),)), "a non-empty name"),
    (dict(output_files=(OutputFile("a", 7),)), "a non-empty str"),
    (dict(inputs=(Field_("dir", "str"),),
          output_files=(OutputFile("a", "{dir:>9}/x"),)), "a format spec"),
], ids=lambda x: None if isinstance(x, str) else ", ".join(x))
def test_a_contract_of_another_shape_is_refused_at_registration(over, says):
    with pytest.raises(ToolError, match=says):
        Registry([_spec(**over)])


def test_one_id_is_one_tool():
    with pytest.raises(ToolError, match="duplicate tool_id 'probe'"):
        Registry([_spec(), _spec(version="2.0")])


def test_an_unversioned_tool_cannot_be_registered():
    """A citation that does not say WHICH tool ran is not a citation."""
    with pytest.raises(ToolError, match="version"):
        Registry([_spec(version="")])


#: What bounds no length of time: no time, less than none, time without end,
#: what no elapsed time is ever past, what no clock's reading is added to,
#: and what is no number.
_NO_TIME = {"less-than-none": -1, "endless": float("inf"),
            "no-number": float("nan"), "past-any-float": 10 ** 400,
            "true": True, "nothing": None, "text": "60"}


@pytest.mark.parametrize("timeout", [0, *_NO_TIME.values()],
                         ids=["none", *_NO_TIME])
def test_a_tool_that_cannot_time_out_cannot_be_registered(timeout):
    """Zero was refused, and infinity and NaN were not (AUD-302)."""
    with pytest.raises(ToolError, match="cannot time out"):
        Registry([_spec(timeout_s=timeout)])


#: What the kernel takes for no bound, or does not take, and what is no
#: whole number. -1 is RLIM_INFINITY.
_NO_COUNT = {"the-kernel's-none": X.resource.RLIM_INFINITY,
             "the-same-unsigned": 2 ** 64 - 1, "more-than-it-holds": 2 ** 63,
             "true": True, "a-fraction": 1.5, "nothing": None, "text": "60"}


@pytest.mark.parametrize("field, value", [
    *(pytest.param(f, v, id=f"{f}-{n}") for f in (
        "cpu_seconds", "address_space_bytes", "output_bytes", "open_files",
        "additional_tasks") for n, v in _NO_COUNT.items()),
    *(pytest.param(f, 0, id=f"{f}-none") for f in (
        "cpu_seconds", "address_space_bytes", "output_bytes", "open_files",
        "wall_seconds")),
    *(pytest.param(f, v, id=f"{f}-{n}") for f in (
        "wall_seconds", "idle_seconds") for n, v in _NO_TIME.items()),
])
def test_a_limit_is_a_limit(field, value):
    """AUD-302. Each was taken, applied or never reached, and recorded as
    what the run had been held to."""
    with pytest.raises(ValueError, match=f"^{field} must be"):
        Limits(**{field: value})


def test_the_limits_there_are_can_be_given():
    """The control: the least and the most of each, no idle bound among
    them, and no further task."""
    for most in (False, True):
        given = {f: 2 ** 62 if most else least for f, least in (
            ("cpu_seconds", 1), ("address_space_bytes", 1),
            ("output_bytes", 1), ("open_files", 1), ("additional_tasks", 0))}
        given |= {"wall_seconds": 1e9 if most else 0.001,
                  "idle_seconds": 1e9 if most else 0}
        rec = Limits(**given).to_record()
        assert {k: rec[k] for k in given} == given


def test_a_run_is_given_no_longer_than_its_contract_gives(env, tmp_path):
    """AUD-302. A caller could give a tool longer than the contract that its
    record cites. Shorter, and as long, it may."""
    ran = _in_scope(tmp_path, "ran")
    argv = [PY, "-c", f"open({str(ran)!r}, 'a').write('x')"]
    with pytest.raises(ToolContractViolation, match="its contract gives it"):
        _run(env, argv, limits=Limits(wall_seconds=60.5))
    with pytest.raises(ToolContractViolation, match="its contract gives it"):
        run_bounded(argv, spec=_spec(timeout_s=5.0), cwd=env["ws"],
                    limits=Limits(wall_seconds=5.01), env={})
    assert not ran.exists(), "nothing was started"
    for within in (60.0, 30.0):
        assert _run(env, argv, limits=Limits(wall_seconds=within)).succeeded
    assert ran.read_text() == "xx"


def test_a_contract_that_contradicts_itself_is_refused():
    with pytest.raises(ToolError, match="one of the two is wrong"):
        Registry([_spec(side_effect=SideEffect.NONE)])
    with pytest.raises(ToolError, match="scope is what makes"):
        Registry([_spec(writable_scope=())])


def test_the_tool_digest_covers_the_contract_not_the_callable():
    """Two builds of the same contract must cite the same tool."""
    a = _spec(run=lambda: 1)
    b = _spec(run=lambda: 2)
    assert a.digest() == b.digest()
    assert _spec(version="2.0").digest() != a.digest()


# --- execution: what is, and is not, success --------------------------------

def test_a_clean_run_completes_and_records_the_real_exit_status(env):
    r = _run(env, [PY, "-c", "print('hello')"])
    assert r.outcome is Outcome.COMPLETED
    assert r.exit_status == 0 and r.signal_number is None
    assert r.succeeded and not r.retryable
    assert r.stdout_bytes == 6 and r.stdout_digest


def test_a_nonzero_exit_is_a_failure_and_is_not_retryable(env):
    """A tool that rejected its input will reject it again."""
    r = _run(env, [PY, "-c", "import sys; sys.exit(3)"])
    assert r.outcome is Outcome.FAILED and r.exit_status == 3
    assert not r.succeeded and not r.retryable


def test_a_timeout_is_not_a_success(env):
    """THE property. It may have finished one instruction before the deadline.

    Nothing observed it finish, so nothing may treat its output as finished.
    """
    started = time.time()
    r = _run(env, [PY, "-c", "import time; time.sleep(30)"],
             limits=Limits(wall_seconds=1.0))
    assert r.outcome is Outcome.TIMED_OUT
    assert not r.succeeded
    assert r.retryable, "a timeout is retryable; a rejection is not"
    assert time.time() - started < 15, "the bound must actually bound"
    assert "not a success" in r.reason


def test_a_run_that_exits_after_its_bound_is_not_completed(env,
                                                          monkeypatch):
    """D-2026-78. The deadline was checked only when a poll wait timed
    out, so a process that exited PAST its bound but inside one poll
    interval came back COMPLETED. No interpreter starts in a millisecond, so
    under a 1 ms bound this exits late every time, on every runner.

    The poll interval is widened so the exit lands inside the first one on
    every runner too. At 50 ms it did not: a confined start takes about
    55 ms here (D-2026-157), and the loop's own deadline check then won the
    race 13 times in 30 -- a TIMED_OUT for the other reason, which is not
    the path this test exists for."""
    monkeypatch.setattr(X, "POLL_S", 30.0)
    r = _run(env, [PY, "-c", "pass"], limits=Limits(wall_seconds=0.001))
    assert r.outcome is Outcome.TIMED_OUT, (r.outcome, r.duration_s)
    assert not r.succeeded
    assert "past its" in r.reason


class _SetBack:
    """The clocks, with the wall clock an hour back from the second time
    that it is asked: somebody set it, or the network did, during the run."""

    def __init__(self):
        self.asked = 0

    def time(self):
        self.asked += 1
        return time.time() - (3600.0 if self.asked > 1 else 0.0)

    def __getattr__(self, name):
        return getattr(time, name)


@pytest.mark.parametrize("limits, poll, why", [
    ({"wall_seconds": 1.0}, 0.05, "exceeded its 1.0s"),
    ({"wall_seconds": 60.0, "idle_seconds": 1.0}, 0.05, "no output for 1s"),
    ({"wall_seconds": 1.0}, 30.0, "past its 1s"),
], ids=["the-wall-bound", "the-idle-bound", "asked-after-it-exited"])
def test_a_clock_set_back_lifts_no_bound(env, monkeypatch, limits, poll, why):
    """AUD-301. How long a run had taken was the difference of two readings
    of the wall clock, and each of its bounds moved back with it."""
    monkeypatch.setattr(X, "time", _SetBack())
    monkeypatch.setattr(X, "POLL_S", poll)
    r = _run(env, [PY, "-c", "import time; time.sleep(4)"],
             limits=Limits(**limits))
    assert (r.outcome, why in r.reason) == (Outcome.TIMED_OUT, True), r.reason
    assert 1.0 <= r.duration_s < 60.0


def test_a_run_inside_its_bound_still_completes(env):
    """Control: the same process under a bound it meets."""
    r = _run(env, [PY, "-c", "pass"], limits=Limits(wall_seconds=30.0))
    assert r.outcome is Outcome.COMPLETED, r.reason


def test_cancellation_before_start_means_the_process_never_starts(env, tmp_path):
    """A cancellation that cannot prevent the work is not a cancellation."""
    marker = _in_scope(tmp_path, "ran")
    argv = [PY, "-c", f"open({str(marker)!r},'w').write('x')"]
    tok = CancellationToken()
    tok.cancel("operator stopped it")
    r = _run(env, argv, cancel=tok)
    assert r.outcome is Outcome.CANCELLED and not r.succeeded
    # Nothing was started, so nothing is recorded as started. The marker
    # alone cannot tell "never started" from "started, then killed before
    # it wrote": the executor next looks at the token one poll after the
    # spawn, and on a loaded host the child has not yet written by then.
    # With the check before spawning removed, the test still passed that way.
    assert r.pid is None and r.pgid is None and r.child_process == {}, (
        f"a process was started for a run cancelled before it began: "
        f"{r.child_process}")
    assert not marker.exists(), "the cancelled process ran anyway"
    # CONTROL: not cancelled, the same run leaves it
    assert _run(env, argv).outcome is Outcome.COMPLETED and marker.exists()


def test_cancellation_during_a_run_stops_it(env):
    import threading
    tok = CancellationToken()
    threading.Timer(0.4, lambda: tok.cancel("stopped mid-flight")).start()
    started = time.time()
    r = _run(env, [PY, "-c", "import time; time.sleep(30)"],
             limits=Limits(wall_seconds=20.0), cancel=tok)
    assert r.outcome is Outcome.CANCELLED and not r.succeeded
    assert time.time() - started < 15


def test_a_denied_run_is_not_reported_as_a_failed_run(env):
    """A failed run implies something was attempted. Nothing was."""
    r = env["ex"].run(tool_id="probe", actor="impostor", task_id="t1",
                      capability_id="c1", capabilities=env["caps"],
                      inputs={"n": 1}, argv=[PY, "-c", "print(1)"])
    assert r.outcome is Outcome.DENIED
    assert r.exit_status is None and r.signal_number is None
    assert not r.succeeded and not r.retryable


def test_registration_is_checked_before_authorization(env):
    """'No such tool' and 'you may not' are different answers.

    Checking the capability first would tell a prober which tool ids are real
    by the shape of the refusal.
    """
    with pytest.raises(ToolNotRegistered):
        env["ex"].run(tool_id="ghost", actor="impostor", task_id="t9",
                      capability_id="nope", capabilities=env["caps"],
                      inputs={}, argv=[PY, "-c", "print(1)"])


def test_the_child_does_not_inherit_the_callers_environment(env):
    """Inheritance is how a tool acquires credentials nobody granted it."""
    os.environ["HARNESS_TEST_SECRET"] = "do-not-leak"
    try:
        r = _run(env, [PY, "-c",
                       "import os; print(os.environ.get('HARNESS_TEST_SECRET','ABSENT'))"])
        assert r.outcome is Outcome.COMPLETED
        # The digest of b"ABSENT\n" -- the secret did not cross the boundary.
        from agent_substrate.canonical import digest_bytes
        assert r.stdout_digest == digest_bytes(b"ABSENT\n")
    finally:
        del os.environ["HARNESS_TEST_SECRET"]


def test_the_output_cap_is_enforced_by_the_kernel(env):
    """A counter caps what you KEEP; RLIMIT_FSIZE caps what is produced."""
    r = _run(env, [PY, "-c", "print('x' * 10_000_000)"],
             limits=Limits(wall_seconds=20.0, output_bytes=4096))
    assert not r.succeeded
    assert r.stdout_bytes <= 4096, "the kernel did not stop the writer"


def test_the_address_space_cap_is_enforced(env):
    r = _run(env, [PY, "-c", "x = bytearray(4 * 1024**3)"],
             limits=Limits(wall_seconds=30.0,
                           address_space_bytes=256 * 1024 * 1024))
    assert not r.succeeded, "a memory bomb completed"
    # refused the allocation, and not killed for it
    assert "MemoryError" in r.stderr_excerpt and r.signal_number is None, r


def test_the_cpu_cap_is_enforced_and_the_reason_names_it(env):
    """The reason said a SIGKILL with no timeout is the address-space limit,
    which kills nothing. It is this one."""
    r = _run(env, [PY, "-c", "while True: pass"],
             limits=Limits(wall_seconds=30.0, cpu_seconds=1))
    assert r.outcome is Outcome.FAILED
    assert r.signal_number == signal.SIGKILL and r.duration_s < 25.0, r
    assert "is the CPU bound" in r.reason, r.reason


def test_partial_output_from_a_killed_process_is_captured(env):
    """A killed process that wrote half a file said where it got to."""
    r = _run(env, [PY, "-c",
                   "import sys,time; sys.stdout.write('partial'); "
                   "sys.stdout.flush(); time.sleep(30)"],
             limits=Limits(wall_seconds=1.0))
    assert r.outcome is Outcome.TIMED_OUT
    assert r.stdout_bytes == 7, "partial output was discarded"


def test_the_child_is_recorded_by_identity_and_not_by_pid_alone(env):
    """A pid is a number somebody else will be holding soon.

    The execution record carries the child's identity so a LATER supervisor
    can ask "is that still the process I started" rather than "does something
    hold that number". Boot id and start ticks are what make the answer
    possible after the recording process is gone; without them, a recovery
    path acting on a reused pid signals whatever inherited it.

    A hosted mutation run deleted the identity and left a bare pid, and
    nothing in three suites noticed -- the record still had a plausible
    ``child_process`` key with a plausible number in it, which is the shape
    an unchecked field always has.
    """
    from agent_substrate.hostid import ProcessIdentity

    r = _run(env, [PY, "-c", "print('ok')"])
    assert r.outcome is Outcome.COMPLETED, r.reason

    rec = r.to_record()["child_process"]
    assert set(rec) == {"pid", "pgid", "host_boot_id", "start_ticks",
                        "machine_id", "pid_namespace"}, rec
    assert rec["pid"] == r.pid and rec["pgid"] == r.pgid
    # The two fields a bare pid does not have, and the reason the record
    # exists at all. Both are recorded from /proc on Linux; asserting they
    # are merely PRESENT would pass on the mutation, so each is asserted to
    # carry a real value.
    assert rec["pid_namespace"], "whose number it is (AUD-303)"
    assert rec["host_boot_id"], (
        "no boot id, so a pid recorded before a reboot is indistinguishable "
        "from the same pid after one")
    assert isinstance(rec["start_ticks"], int) and rec["start_ticks"] > 0, (
        f"no start time, so a reused pid reads as the original: {rec}")
    # AUD-030: what tells a reboot of this machine from another machine,
    # both of which report a boot id other than ours. Recorded as the host
    # reports it: empty only where the host offers none.
    from agent_substrate.hostid import machine_id
    assert rec["machine_id"] == machine_id(), rec

    # And it round-trips through the reader that recovery actually uses.
    ident = ProcessIdentity.from_record(rec)
    assert ident is not None and ident.pid == r.pid
    assert ident.host_boot_id == rec["host_boot_id"]
    assert ident.start_ticks == rec["start_ticks"]
    assert ident.machine_id == rec["machine_id"]


@pytest.mark.parametrize("isolate", [True, False])
def test_a_child_process_group_is_killed_with_its_parent(env, tmp_path,
                                                         isolate):
    """Otherwise an orphaned grandchild outlives the timeout that killed it.

    The grandchild writes a marker when it is told to, and it is told once
    the run has been stopped. If the process GROUP is not signalled, it
    survives its parent and the marker appears. In namespaces their init
    takes it along whoever is signalled; without them only the group does.
    """
    go, marker = _in_scope(tmp_path, "go"), _in_scope(tmp_path, "orphan")
    grandchild = ("import os, time\n"
                  f"while not os.path.exists({str(go)!r}):\n"
                  "    time.sleep(0.02)\n"
                  f"open({str(marker)!r}, 'w').write('x')\n")
    argv = [PY, "-c", "import subprocess, sys\n"
                      "p = subprocess.Popen([sys.executable, '-c', "
                      f"{grandchild!r}])\n"
                      "print('started', flush=True); p.wait()\n"]
    r = _run(env, argv, limits=Limits(wall_seconds=2.0, isolate=isolate))
    assert r.outcome is Outcome.TIMED_OUT
    assert r.stdout_bytes, "stopped before the grandchild was started"
    go.touch()
    time.sleep(1.0)
    assert not marker.exists(), (
        "an orphaned grandchild outlived the timeout that killed its parent")
    # CONTROL: told to while its parent waits for it, the grandchild writes
    r = _run(env, argv, limits=Limits(wall_seconds=20.0, isolate=isolate))
    assert r.outcome is Outcome.COMPLETED and marker.exists(), r.reason


def test_the_success_set_is_defined_once(env):
    """'Did it work' must not be re-decided differently at each call site."""
    assert SUCCESSFUL == frozenset({Outcome.COMPLETED})
    assert Outcome.TIMED_OUT not in SUCCESSFUL
    assert Outcome.CANCELLED not in SUCCESSFUL
    assert Outcome.DENIED not in SUCCESSFUL
    assert Outcome.FAILED not in RETRYABLE, (
        "retrying a deterministic rejection turns it into a load problem")


def test_every_result_carries_enough_to_judge_it(env):
    r = _run(env, [PY, "-c", "print(1)"])
    rec = r.to_record()
    for key in ("outcome", "tool_id", "tool_version", "tool_digest",
                "exit_status", "stdout_digest", "duration_s", "limits",
                "determinism", "side_effect", "reason"):
        assert key in rec, f"{key} absent from the execution record"
    assert rec["tool_digest"] == env["spec"].digest()
    assert rec["determinism"] == Determinism.BYTE_IDENTICAL.value


def test_run_bounded_leaves_no_temporary_files_behind(env, tmp_path,
                                                      monkeypatch):
    """Neither where the tool runs nor where temporary files go: the run is
    given a directory for its output and the tool's own, one the tool was
    seen to use."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(elsewhere))
    before = set(p.name for p in tmp_path.iterdir())
    r = run_bounded([PY, "-c", "import tempfile; "
                               "print(tempfile.mkstemp()[1])"],
                    spec=env["spec"], cwd=tmp_path,
                    limits=Limits(wall_seconds=20.0),
                    env={"PATH": "/usr/bin:/bin"})
    assert r.outcome is Outcome.COMPLETED, r.reason
    made = Path(r.stdout_excerpt.strip())
    if namespace_isolation()[0]:
        assert tmp_path in made.parents, made
        assert not made.exists()
    after = set(p.name for p in tmp_path.iterdir())
    assert after == before, f"left behind: {sorted(after - before)}"
    assert list(elsewhere.iterdir()) == []


@pytest.mark.parametrize("isolate", [True, False])
def test_a_signalled_process_records_the_signal_not_an_exit_status(env,
                                                                   isolate):
    """Both paths a death reaches the record by. In namespaces the init
    reports it; without them -- a host that refuses unprivileged
    namespaces, which a deployment may be (DEPLOYMENT.md section 5) -- the
    process's own wait status does. D-2026-149 moved the default onto the
    first path, and the second was left with no test here (X12 survived
    hosted shard 6 at 1c5df5c; D-2026-153)."""
    r = _run(env, [PY, "-c",
                   f"import os,signal; os.kill(os.getpid(), {signal.SIGUSR1})"],
             limits=Limits(wall_seconds=10.0, isolate=isolate))
    assert r.outcome is Outcome.FAILED
    assert r.signal_number == signal.SIGUSR1
    assert r.exit_status is None, "a signalled death is not an exit status"
    assert bool(r.isolation["namespaces"]) is (
        isolate and bool(namespace_isolation()[0]))


# ---------------------------------------------------------------------------
# Mutation-isolating additions.
# ---------------------------------------------------------------------------

def test_invalid_inputs_are_refused_before_the_process_starts(env, tmp_path):
    """X14: the contract is checked through the Executor, not only directly.

    The contract tests above call ``validate_inputs`` themselves, which proves
    the validator works and nothing about whether the executor uses it.
    Removing the call from ``Executor.run`` survived the matrix for exactly
    that reason. The marker file is what makes this a real check: it proves
    the tool did not run, rather than that an exception happened somewhere.
    It stands where the tool may write, and the same run on inputs the
    contract takes leaves it there.
    """
    marker = _in_scope(tmp_path, "should-not-exist")
    argv = [PY, "-c", f"open({str(marker)!r},'w').write('x')"]
    with pytest.raises(ToolContractViolation, match="expected int"):
        _run(env, argv, inputs={"n": "not-an-int"})
    assert not marker.exists(), "a tool ran on inputs its contract rejects"
    r = _run(env, argv, inputs={"n": 1})
    assert r.outcome is Outcome.COMPLETED and marker.exists(), r.reason


def test_the_executor_never_signals_its_own_process_group(env, tmp_path):
    """The guard that stops the executor killing its own caller.

    ``setsid`` is forced to fail by pre-creating the situation it cannot
    recover from: the child is started WITHOUT a new session, so it shares this
    process group. A timeout must then signal the child alone. If the guard is
    absent, this test kills the test runner -- which is precisely how the real
    defect presented, and why the assertion below is that we are still here.
    """
    import subprocess as sp

    from agent_substrate import execution as X

    class _SameGroup:
        """A stand-in whose pid really is in our process group."""

        def __init__(self, proc):
            self._proc = proc
            self.pid = proc.pid
            self.signalled = []

        def send_signal(self, sig):
            self.signalled.append(sig)
            self._proc.send_signal(sig)

    child = sp.Popen([PY, "-c", "import time; time.sleep(10)"],
                     stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    try:
        assert os.getpgid(child.pid) == os.getpgrp(), (
            "fixture is wrong: the child must share our group for this to test "
            "anything")
        shim = _SameGroup(child)
        X._kill_group(shim, signal.SIGTERM)
        assert shim.signalled == [signal.SIGTERM], (
            "the child was not signalled individually")
        child.wait(timeout=5)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    # Reaching this line is part of the assertion: killpg would have killed
    # the test process along with the child.


def test_the_task_limit_is_relative_to_what_the_user_already_uses(env):
    """RLIMIT_NPROC is per-UID and counts threads, so it cannot be absolute.

    A hosted run proved this the expensive way: at an absolute 64, OpenBLAS
    could not create its worker threads on a runner whose user already held
    most of that budget, numpy's import died mid-way, and the governed run
    reported SIGINT with no obvious cause. The limit now means "this much MORE
    than the user is already using".
    """
    from agent_substrate.execution import count_user_tasks

    baseline = count_user_tasks()
    assert baseline > 0, "this process is owned by someone"
    rec = Limits().to_record()
    assert rec["additional_tasks"] >= 64
    assert rec["nproc_baseline"] >= 1
    assert "processes" not in rec, (
        "the absolute name is gone; it described a limit that could not exist")


def test_a_tool_that_imports_a_threaded_numerical_stack_still_runs(env):
    """The regression test for the hosted failure, as close as it gets here.

    This sandbox runs as a user with few processes, so the ABSOLUTE limit
    happened to work here and failed on the runner -- which is exactly why
    this test asserts the import succeeds under DEFAULT limits rather than
    asserting a number. If the budget is ever made absolute again, a busy
    machine breaks it and this is the test that has a chance of noticing.
    """
    r = _run(env, [PY, "-c",
                   "import numpy; print(numpy.__version__)"],
             limits=Limits(wall_seconds=60.0))
    assert r.outcome is Outcome.COMPLETED, (
        f"numpy could not import under the default task budget: "
        f"{r.reason}\n{r.stderr_excerpt}")
    assert r.stdout_bytes > 0


def test_a_failure_carries_an_excerpt_a_human_can_act_on(env):
    """A digest is not a diagnosis.

    Excerpts are deliberately absent from to_record(), so they never enter the
    log or the result digest: the digests are the provenance, and a tool's raw
    output does not belong in a hash-chained record where anything it happened
    to print becomes permanent.
    """
    r = _run(env, [PY, "-c",
                   "import sys; sys.stderr.write('the reason it failed\\n'); "
                   "sys.exit(7)"])
    assert r.outcome is Outcome.FAILED and r.exit_status == 7
    assert "the reason it failed" in r.stderr_excerpt
    assert "stderr_excerpt" not in r.to_record()
    assert "stdout_excerpt" not in r.to_record()


def test_a_very_large_excerpt_is_elided_in_the_middle(env):
    """Bounded, and honest about what it dropped."""
    r = _run(env, [PY, "-c",
                   "import sys; sys.stderr.write('x' * 50000); sys.exit(1)"],
             limits=Limits(wall_seconds=30.0))
    assert len(r.stderr_excerpt) < 5000
    assert "chars elided" in r.stderr_excerpt


# ---------------------------------------------------------------------------
# CapabilityLedger: a grant is what the log says, not what the caller holds
# ---------------------------------------------------------------------------

def _ledger(tmp_path):
    from agent_substrate.capability import CapabilityLedger
    from agent_substrate.events import EventLog

    log = EventLog(tmp_path / "caps.jsonl")
    return log, CapabilityLedger(log).load()


def test_a_grant_the_log_never_recorded_is_not_in_force(tmp_path):
    """THE defect the ledger closes.

    ``CapabilitySet`` is a decision object: hand it grants and it authorizes.
    That is right for a checker and wrong for a system, because a caller that
    assembles the set can put anything in it. Issuing must go through the log
    or the log record is decorative.
    """
    log, ledger = _ledger(tmp_path)
    cap = _cap()
    ledger.issue(cap, actor="scheduler")

    assert ledger.issued_ids() == ("c1",)
    # The root event precedes the first grant. A log whose first grant
    # has no root behind it is one where anybody may mint, and the
    # ledger will not produce one -- see CapabilityLedger.issue.
    assert [ev.action for ev in log.read()] == ["capability.root",
                                                "capability.issue"]
    assert ledger.root_issuer() == "scheduler"
    # A second ledger, built only from the log, reaches the same verdict.
    from agent_substrate.capability import CapabilityLedger
    rebuilt = CapabilityLedger(log).load()
    assert rebuilt.in_force(2).check(
        "c1", Request(actor="agent-1", action=Action.EXECUTE_TOOL,
                      task_id="t1", tool_id="probe",
                      paths=("verification/stage10/probe/x",))
    ).capability_id == "c1"

    # And one nobody recorded is unknown, however well-formed it is.
    forged = _cap(capability_id="c2")
    assert forged.capability_id not in rebuilt.issued_ids()
    with pytest.raises(CapabilityUnknown):
        rebuilt.in_force(2).check(
            "c2", Request(actor="agent-1", action=Action.EXECUTE_TOOL,
                          task_id="t1", tool_id="probe",
                          paths=("verification/stage10/probe/x",)))


def test_revocation_recorded_in_the_log_stops_a_grant(tmp_path):
    """What a revocation DOES, once somebody entitled to make one does.

    The actor here used to be an unrelated string, and it worked, which was
    itself the defect: withdrawing a grant took no authority at all. It is
    the issuer now because that is who may.
    """
    log, ledger = _ledger(tmp_path)
    ledger.issue(_cap(), actor="scheduler")
    ledger.revoke("c1", actor="scheduler", reason="withdrawn")

    from agent_substrate.capability import CapabilityLedger
    rebuilt = CapabilityLedger(log).load()
    assert rebuilt.revoked_ids() == ("c1",)
    with pytest.raises(CapabilityRevoked):
        rebuilt.in_force(3).check(
            "c1", Request(actor="agent-1", action=Action.EXECUTE_TOOL,
                          task_id="t1", tool_id="probe",
                          paths=("verification/stage10/probe/x",)))


def test_revoking_a_grant_that_was_never_issued_is_refused(tmp_path):
    log, ledger = _ledger(tmp_path)
    with pytest.raises(CapabilityError, match="no capability"):
        ledger.revoke("c-nope", actor="owner", reason="withdrawn")
    assert list(log.read()) == []


def test_one_capability_id_cannot_name_two_different_grants(tmp_path):
    """Two grants sharing an id cannot be told apart by anything citing one."""
    log, ledger = _ledger(tmp_path)
    ledger.issue(_cap(), actor="scheduler")
    with pytest.raises(CapabilityError, match="already exists"):
        ledger.issue(_cap(tool_id="other"), actor="scheduler")

    # And a log that already contains such a pair is refused on projection,
    # rather than silently resolving to whichever came last.
    from agent_substrate.capability import ACT_ISSUE, CapabilityLedger
    conflicting = _cap(tool_id="other")
    log.append(actor="mallory", action=ACT_ISSUE, target="t1",
               payload={"task_id": "t1", **conflicting.body()})
    with pytest.raises(CapabilityError, match="issued twice"):
        CapabilityLedger(log).load()


def test_the_same_grant_recorded_twice_is_not_a_conflict(tmp_path):
    """Byte-identical re-issue is a replay, not two grants.

    Refusing it would make the projection reject a log that a retried append
    could legitimately produce.

    "Byte-identical" means identical to what was RECORDED, which is what
    :meth:`issue` returns -- the ledger stamps the grant's start with the seq
    its record lands at, so a caller's pre-stamp copy is a different grant.
    """
    from agent_substrate.capability import ACT_ISSUE, CapabilityLedger

    log, ledger = _ledger(tmp_path)
    cap = ledger.issue(_cap(), actor="scheduler")
    log.append(actor="scheduler", action=ACT_ISSUE, target="t1",
               payload={"task_id": "t1", **cap.body()})
    assert CapabilityLedger(log).load().issued_ids() == ("c1",)


def test_a_revocation_naming_no_capability_is_refused(tmp_path):
    from agent_substrate.capability import ACT_REVOKE, CapabilityLedger

    log, ledger = _ledger(tmp_path)
    ledger.issue(_cap(), actor="scheduler")
    log.append(actor="mallory", action=ACT_REVOKE, target="c1", payload={})
    with pytest.raises(CapabilityError, match="names no capability"):
        CapabilityLedger(log).load()


def test_the_ledger_refuses_to_project_an_unverified_log(tmp_path):
    """Grants read out of a history that may have been rewritten are not
    grants. Fail closed, as every other projection in this package does."""
    import json

    from agent_substrate.capability import CapabilityLedger
    from agent_substrate.events import ChainBroken

    log, ledger = _ledger(tmp_path)
    ledger.issue(_cap(), actor="scheduler")
    lines = log.path.read_text().splitlines()
    rec = json.loads(lines[0])
    rec["payload"]["tool_id"] = "something-else"
    lines[0] = json.dumps(rec, sort_keys=True, separators=(",", ":"))
    log.path.write_text("\n".join(lines) + "\n")

    with pytest.raises(ChainBroken):
        CapabilityLedger(log).load()


def test_the_ledger_skips_foreign_events_without_dropping_unknown_ones(
        tmp_path):
    """Several subsystems share one log; that must not make the ledger blind
    to an action nothing in this package writes."""
    from agent_substrate.capability import CapabilityLedger

    log, ledger = _ledger(tmp_path)
    log.append(actor="w", action="task.create", target="t1",
               payload={"task_id": "t1"})
    ledger.issue(_cap(), actor="scheduler")
    assert CapabilityLedger(log).load().issued_ids() == ("c1",)
    assert ledger.apply(log.read()[0]) is False


# --- a grant has two ends, and only one was checked --------------------------

def test_a_grant_does_not_authorize_what_happened_before_it_existed():
    """THE MISSING HALF OF THE VALIDITY WINDOW.

    Expiry was checked. Issuance was not, so a capability recorded at seq 90
    answered "was this permitted at seq 20?" with yes -- and that is exactly
    the question an auditor asks. A grant written after an incident would
    have retroactively covered it.
    """
    cap = _cap(issued_seq=50)
    caps = CapabilitySet(issued={"c1": cap}, at_seq=20)
    with pytest.raises(CapabilityNotYetIssued, match="reach backwards"):
        caps.check("c1", Request("agent-1", Action.EXECUTE_TOOL, "t1",
                                 "probe"))


def test_the_window_is_closed_at_both_ends_and_open_between_them():
    """Stated as the window, so neither end can be dropped unnoticed."""
    cap = _cap(issued_seq=10, expires_after_seq=20)
    req = Request("agent-1", Action.EXECUTE_TOOL, "t1", "probe")
    for at in (10, 15, 20):
        assert CapabilitySet(issued={"c1": cap}, at_seq=at).check("c1", req)
    with pytest.raises(CapabilityNotYetIssued):
        CapabilitySet(issued={"c1": cap}, at_seq=9).check("c1", req)
    with pytest.raises(CapabilityExpired):
        CapabilitySet(issued={"c1": cap}, at_seq=21).check("c1", req)


def test_the_ledger_stamps_the_start_rather_than_taking_it_from_the_caller(
        tmp_path):
    """Where a grant begins is the log's to decide.

    A caller that could choose it could backdate one over work already done,
    and the digest would agree with the backdated body -- content-binding
    catches tampering, not a self-consistent lie.
    """
    log, ledger = _ledger(tmp_path)
    stored = ledger.issue(_cap(issued_seq=0), actor="scheduler")
    seq = [e.seq for e in log.read()][-1]
    assert stored.issued_seq == seq
    assert ledger.in_force().issued["c1"].issued_seq == seq


def test_a_record_that_names_its_own_start_is_refused_on_replay(tmp_path):
    """And the same rule from the other side: a record written around
    :meth:`issue` cannot claim a start of its own choosing. It is the root
    issuer's own, so nothing else about it is refused."""
    from agent_substrate.capability import ACT_ISSUE, CapabilityLedger

    log, ledger = _ledger(tmp_path)
    ledger.issue(_cap(), actor="scheduler")
    for i in range(3):
        log.append(actor="x", action="record.create", target=f"r{i}",
                   payload={})
    backdated = _cap(capability_id="c-back", issued_seq=0)
    log.append(actor="scheduler", action=ACT_ISSUE, target="t1",
               payload={"task_id": "t1", **backdated.body()})
    with pytest.raises(CapabilityError, match="claims it was issued at seq"):
        CapabilityLedger(log).load()


def test_the_ledger_records_who_granted_each_capability(tmp_path):
    """Attribution: the actor a grant is attributable to, which is strictly
    more than the log position it appeared at.

    Who MAY issue is another question, and since the log holds a root it has
    an answer: the root issuer alone, or the holder of the grant a
    delegation narrows. Neither says the named actor is who it claims to be
    (AGENT_SUBSTRATE.md).
    """
    log, ledger = _ledger(tmp_path)
    ledger.issue(_cap(), actor="scheduler")
    assert ledger.issuer_of("c1") == "scheduler"
    assert ledger.issuer_of("never-issued") is None
    before = log.path.read_bytes()
    with pytest.raises(NotTheIssuer, match="root issuer"):
        ledger.issue(_cap(capability_id="c2"), actor="mallory")
    assert ledger.issuer_of("c2") is None and log.path.read_bytes() == before


# --- the child's identity, and the bound that is not the wall clock ---------

def test_an_idle_tool_is_abandoned_without_consuming_the_wall_bound(env):
    """A wall bound answers "how long may this take", which is the wrong
    question for a tool that has stopped making progress.

    One that writes a byte a minute runs to the wall bound and consumes it;
    one that deadlocks in the first second consumes it too. Recovery by
    lease expiry then waits out a timeout nothing was using.
    """
    idle = [PY, "-c", "import sys,time; sys.stdout.write('start'); "
                      "sys.stdout.flush(); time.sleep(30)"]
    started = time.time()
    r = run_bounded(idle, spec=_spec(), cwd=env["ws"],
                    limits=Limits(wall_seconds=25.0, idle_seconds=2.0),
                    env={"PATH": "/usr/bin:/bin"})
    took = time.time() - started
    assert r.outcome is Outcome.TIMED_OUT, (r.outcome, r.reason)
    assert "no output for" in r.reason
    assert took < 12, (
        f"took {took:.1f}s: the idle bound did not fire and the run was "
        "held until the wall bound, which is the behaviour this replaces")


def test_a_tool_that_keeps_working_is_not_killed_as_idle(env):
    """The guard must refuse IDLENESS, not slowness.

    Progress is measured as output because that is the only signal this
    executor has -- a tool thinking hard and silently is indistinguishable
    from one that has deadlocked, and the wall bound is what covers it.
    """
    busy = [PY, "-c", "import sys,time\n"
                      "for i in range(12):\n"
                      "    sys.stdout.write('.'); sys.stdout.flush()\n"
                      "    time.sleep(0.4)\n"]
    r = run_bounded(busy, spec=_spec(), cwd=env["ws"],
                    limits=Limits(wall_seconds=25.0, idle_seconds=2.0),
                    env={"PATH": "/usr/bin:/bin"})
    assert r.outcome is Outcome.COMPLETED, (r.outcome, r.reason)


def test_no_idle_bound_configured_leaves_the_old_behaviour(env):
    """Zero means "rely on the wall bound", so existing callers are unchanged."""
    r = run_bounded([PY, "-c", "pass"], spec=_spec(), cwd=env["ws"],
                    limits=Limits(wall_seconds=10.0),
                    env={"PATH": "/usr/bin:/bin"})
    assert r.outcome is Outcome.COMPLETED
    assert r.limits["idle_seconds"] == 0.0


def test_the_childs_pid_and_group_are_in_the_record_of_its_run(env):
    """Which process a result came from, for whoever reads the log later.

    They are DIAGNOSTIC: a pid means something only on the host that
    produced it and only until it is reused, which is why the run's start
    time sits beside it. They reach the log with the result, after the child
    has ended. A supervisor that dies leaves no record of its child and none
    running: the kernel ends it (AUD-219, tests/test_agent_recovery.py).
    """
    r = run_bounded([PY, "-c", "pass"], spec=_spec(), cwd=env["ws"],
                    limits=Limits(wall_seconds=10.0),
                    env={"PATH": "/usr/bin:/bin"})
    assert isinstance(r.pid, int) and r.pid > 0
    assert isinstance(r.pgid, int) and r.pgid > 0
    rec = r.to_record()
    assert rec["pid"] == r.pid and rec["pgid"] == r.pgid, (
        "the identity is not in the durable record, so it is not available "
        "to anyone reading the log after the supervisor is gone")
    assert rec["started_wall"] > 0, "a pid with no time is not identifying"


def test_a_killed_idle_tool_leaves_no_surviving_process_group(env):
    """The group, not just the child: a grandchild must not outlive the run."""
    spawner = [PY, "-c",
               "import subprocess,sys,time\n"
               "subprocess.Popen([sys.executable,'-c','import time;"
               "time.sleep(60)'])\n"
               "sys.stdout.write('spawned'); sys.stdout.flush()\n"
               "time.sleep(60)\n"]
    r = run_bounded(spawner, spec=_spec(), cwd=env["ws"],
                    limits=Limits(wall_seconds=20.0, idle_seconds=2.0),
                    env={"PATH": "/usr/bin:/bin"})
    assert r.outcome is Outcome.TIMED_OUT
    time.sleep(0.5)
    assert r.pgid, "no group was recorded, so none could be signalled"

    # THE ACCURATE PROPERTY. An earlier version of this asserted that
    # signalling the group raises ProcessLookupError, and it did not -- not
    # because a descendant survived, but because a ZOMBIE still occupies a
    # process-table entry. The grandchild was terminated by the group kill;
    # what nobody did was reap it, and reaping a process whose parent is gone
    # is init's job rather than this executor's.
    #
    # So the check is that nothing in the group is still RUNNABLE. That is
    # the containment claim; "no entry remains" is a claim about a different
    # system's bookkeeping.
    #
    # Read from /proc, not from `ps`: the container image ships no procps,
    # and a missing binary is not a statement about the group. The scan must
    # at least see this process, so an unreadable /proc cannot pass for an
    # empty group.
    seen, live = set(), []
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            raw = stat.read_text()
        except OSError:
            continue                    # exited while the scan was running
        pid = int(raw.split(" ", 1)[0])
        state, _ppid, pgrp = raw[raw.rindex(")") + 2:].split()[:3]
        seen.add(pid)
        if int(pgrp) == r.pgid and state != "Z":
            live.append((pid, state))
    assert os.getpid() in seen, "the process table was not readable"
    assert not live, f"still-running descendants in the group: {live}"


# --- declared outputs: checked against a contract, not swept up -------------

def _out_spec(**kw):
    """A probe whose contract names the file it is supposed to produce."""
    base = dict(inputs=(Field_("dir", "str"), Field_("name", "str")),
                writable_scope=("d",),
                output_files=(OutputFile("artifact", "{dir}/{name}"),))
    base.update(kw)
    return _spec(**base)


def _write(path: str, text: str = "hello") -> list:
    return [PY, "-c", f"open({path!r},'w').write({text!r})"]


def test_a_declared_output_is_hashed_where_the_contract_said_it_would_be(
        tmp_path):
    spec = _out_spec()
    (tmp_path / "d").mkdir()
    collect = spec.resolve_outputs({"dir": "d", "name": "a.json"})
    r = run_bounded(_write("d/a.json"), spec=spec, cwd=tmp_path,
                    limits=Limits(wall_seconds=20.0), env={},
                    collect=collect)
    assert r.outcome is Outcome.COMPLETED
    assert r.output_digests["artifact"] == hashlib.sha256(
        b"hello").hexdigest(), (
        "the recorded digest must be of the file's actual bytes; a digest "
        "computed from anything else is a claim about a file rather than the "
        "file")
    assert r.output_paths["artifact"] == "d/a.json", (
        "a digest with no path says what was hashed and not what it was "
        "hashed from, and the path came from the inputs rather than the "
        "contract")
    assert r.to_record()["output_digests"] == r.output_digests


def test_exiting_zero_without_the_declared_output_is_not_a_completion(
        tmp_path):
    """The contract says what the process was FOR. Exit status does not."""
    spec = _out_spec()
    (tmp_path / "d").mkdir()
    r = run_bounded([PY, "-c", "pass"], spec=spec, cwd=tmp_path,
                    limits=Limits(wall_seconds=20.0), env={},
                    collect=spec.resolve_outputs({"dir": "d",
                                                  "name": "gone.json"}))
    assert r.outcome is Outcome.FAILED
    assert not r.succeeded
    assert "artifact" in r.missing_outputs
    assert "declared output" in r.reason
    assert "d/gone.json" in r.reason, (
        "a failure that does not name the file it wanted is a failure "
        "somebody has to re-run to diagnose")


def test_an_optional_declared_output_is_recorded_and_changes_nothing(
        tmp_path):
    spec = _out_spec(output_files=(
        OutputFile("artifact", "{dir}/{name}"),
        OutputFile("extra", "{dir}/extra.json", required=False),
    ))
    (tmp_path / "d").mkdir()
    r = run_bounded(_write("d/a.json"), spec=spec, cwd=tmp_path,
                    limits=Limits(wall_seconds=20.0), env={},
                    collect=spec.resolve_outputs({"dir": "d",
                                                  "name": "a.json"}))
    assert r.outcome is Outcome.COMPLETED, (
        "an output declared optional is one the contract says may be absent; "
        "failing the run for it would make required mean nothing")
    assert "extra" in r.missing_outputs and "artifact" in r.output_digests


def test_a_declared_output_that_is_a_symlink_out_is_refused_not_hashed(
        tmp_path):
    """The string had no '..' in it. The filesystem is where that is decided.

    This is the whole reason collection resolves against the real filesystem
    rather than trusting the resolved relative path: a tool that writes a
    symlink chooses where its "output" lives, and hashing the target would
    record a file outside the workspace as this run's product.
    """
    spec = _out_spec()
    (tmp_path / "d").mkdir()
    outside = tmp_path.parent / "outside-the-workspace.txt"
    outside.write_text("not this run's output")
    r = run_bounded([PY, "-c",
                     f"import os; os.symlink({str(outside)!r}, 'd/a.json')"],
                    spec=spec, cwd=tmp_path,
                    limits=Limits(wall_seconds=20.0), env={},
                    collect=spec.resolve_outputs({"dir": "d",
                                                  "name": "a.json"}))
    assert r.outcome is Outcome.FAILED
    assert not r.output_digests, "the file outside the workspace was hashed"
    assert "outside the working directory" in r.missing_outputs["artifact"]


# --- what a tool closes behind it (AUD-359, AUD-363) -------------------------

#: A user whom a mode keeps out, where the tests are run by root.
NOBODY = 65534


@pytest.fixture()
def kept_out():
    """A working directory with an empty scope ``d``, of a user whom a mode
    keeps out of it. It keeps root out of nothing: run by root, a test is
    run as another user, and is root again when it is over."""
    root = os.geteuid() == 0
    ws = Path(tempfile.mkdtemp(prefix="kept-out-",
                               dir="/tmp" if root else None))
    (ws / "d").mkdir()
    if root:
        for p in (ws, ws / "d"):
            os.chown(p, NOBODY, NOBODY)
        os.setresgid(NOBODY, NOBODY, 0)
        os.setresuid(NOBODY, NOBODY, 0)
    try:
        yield ws
    finally:
        if root:
            os.setresuid(0, 0, 0)
            os.setresgid(0, 0, 0)
        _swept(ws)


def _swept(ws: Path) -> None:
    """Take ``ws`` away, however deep it is and whatever is closed in it, by
    no code of this interpreter's or of the executor's."""
    subprocess.run(["chmod", "-R", "u+rwx", str(ws)], check=True)
    subprocess.run(["rm", "-rf", str(ws)], check=True)


def _shell(ws, script: str, scope: str = "d", **limits):
    """Run by the shell: what another user may start is here, and not where
    this interpreter is, everywhere."""
    return run_bounded(
        ["/bin/sh", "-c", script], cwd=ws, env={"PATH": "/usr/bin:/bin"},
        spec=_spec(writable_scope=(scope,)), collect=(),
        limits=Limits(wall_seconds=20.0, isolate=False, **limits))


SHUT = ": cannot be looked into, so what was written there is not known"


@pytest.mark.parametrize("script, scope, at", [
    ("mkdir d/s; echo x > d/s/left; chmod 0 d/s", "d", "d/s"),
    ("mkdir d/s; echo x > d/s/left; chmod 0311 d/s", "d", "d/s"),
    ("mkdir d/s; echo x > d/s/left; chmod 0444 d/s", "d", "d/s"),
    ("echo x > d/left; chmod 0 d", "d", "d"),
    ("mkdir d/s; echo x > d/s/left; chmod 0 d", "d/s", "d/s")],
    ids=["to-everybody", "to-be-listed", "to-be-entered", "its-scope",
         "above-its-scope"])
def test_what_a_tool_closed_behind_it_is_reported(kept_out, script, scope, at):
    """AUD-359. A directory that the inventory could not list held nothing,
    and one whose files it could not look at held none of them. A tool that
    wrote what its contract does not name, and closed the directory, had
    written nothing."""
    r = _shell(kept_out, script, scope)
    assert r.outcome is Outcome.COMPLETED, r.reason
    assert r.undeclared_writes == (at + SHUT,)


@pytest.mark.parametrize("script, scope, said", [
    ("true", "new", ()),
    ("mkdir new; echo x > new/left", "new", ("new/left: created",)),
    ("true", "file/new", ())],
    ids=["nor-after-it", "made-by-the-tool", "nor-can-be"])
def test_a_scope_that_is_not_there_is_not_one_that_is_closed(
        kept_out, script, scope, said):
    """Nobody has made it yet: it holds nothing, and that is known."""
    (kept_out / "file").write_text("x")
    r = _shell(kept_out, script, scope)
    assert r.outcome is Outcome.COMPLETED, r.reason
    assert r.undeclared_writes == said


def test_what_was_closed_before_the_run_is_reported_as_well(kept_out):
    """A tool can open it, write there and close it again, and one that may
    be entered it need not open."""
    (kept_out / "d" / "s").mkdir(mode=0)
    assert _shell(kept_out, "true").undeclared_writes == ("d/s" + SHUT,)


@pytest.mark.parametrize("mode, script, said", [
    (0, "true", ()),
    (0, "chmod 0700 d/s; echo x > d/s/left; chmod 0 d/s",
     ("d/s: changed",)),
    (0o311, "true", ("d/s" + SHUT,))],
    ids=["untouched", "changed", "that-anybody-may-enter"])
def test_a_directory_that_no_tool_of_this_user_can_enter_is_as_it_was(
        kept_out, monkeypatch, mode, script, said):
    """Another user's, such as the one a file system keeps for what it finds
    lost. It is asked about as a file is, and refuses no run by being there.
    Here it is this user's own, and the inventory is told that it is not."""
    (kept_out / "d" / "s").mkdir(mode=mode)
    monkeypatch.setattr(X.os, "geteuid", lambda: NOBODY - 1)
    assert _shell(kept_out, script).undeclared_writes == said


def test_what_a_run_opened_that_was_closed_is_reported():
    """What it changed there is not known: what was there before is not."""
    found = X._undeclared_writes(
        {"d/s": None}, {"d/s/a": (1, 1, 1, 1)}, ())
    assert found == (
        "d/s/a: created",
        "d/s: could not be looked into before the run, so what the run "
        "changed there is not known")


def test_a_closed_directory_is_one_finding_and_not_one_for_each_file():
    """What lay there before the run is not known to be gone."""
    found = X._undeclared_writes(
        {"d/s/a": (1, 1, 1, 1), "d/s-old": (1, 1, 1, 1)}, {"d/s": None}, ())
    assert found == ("d/s" + SHUT, "d/s-old: deleted")


@pytest.mark.parametrize("script", [
    "chmod 0 .exec-*", "chmod 0 .exec-*/stdout .exec-*/stderr",
    "cd .exec-*; rm stdout stderr; mkfifo stdout stderr"],
    ids=["their-directory", "both", "for-two-pipes"])
def test_what_a_tool_printed_is_read_whatever_it_did_to_the_files(
        kept_out, script):
    """AUD-363. They were opened again by their names. A tool that had closed
    one stopped its supervisor, and its task stayed EXECUTING; at a pipe in
    its place the supervisor waited."""
    with deadline(15):
        r = _shell(kept_out, "echo said; echo wrong >&2; " + script)
    assert r.outcome is Outcome.COMPLETED, r.reason
    assert (r.stdout_excerpt, r.stderr_excerpt) == ("said\n", "wrong\n")
    assert (r.stdout_bytes, r.stderr_bytes) == (5, 6)
    assert [p.name for p in kept_out.iterdir()] == ["d"]


def test_a_tool_that_prints_from_behind_a_closed_door_is_not_idle(kept_out):
    r = _shell(kept_out, "chmod 0 .exec-*; for i in 1 2 3 4 5 6; do "
                         "echo $i >&2; sleep 0.4; done", idle_seconds=1.6)
    assert r.outcome is Outcome.COMPLETED, r.reason
    assert r.stderr_bytes == 12


def test_what_a_tool_closed_in_its_scratch_is_gone_with_the_run(kept_out):
    before = (kept_out / "d").stat().st_mode
    _shell(kept_out, "cd .exec-*/tmp; mkdir -p a/b; echo x > a/b/left; "
                     "ln -s ../../d out; test -d out/. || exit 1; "
                     "chmod 0 a/b; chmod 0 a")
    assert [p.name for p in kept_out.iterdir()] == ["d"]
    assert (kept_out / "d").stat().st_mode == before


def test_a_link_in_the_place_of_a_tree_is_not_followed(tmp_path):
    """What it leads to keeps its mode, and what is in it."""
    other = tmp_path / "other"
    other.mkdir(mode=0o750)
    (other / "kept").write_text("x")
    link = tmp_path / "scratch"
    link.symlink_to(other)
    X.remove_tree(link)
    assert other.stat().st_mode & 0o777 == 0o750
    assert (other / "kept").exists()


# --- however deep the tree is that a tool leaves (AUD-370) -------------------

def test_a_tool_may_leave_a_tree_of_any_depth(tmp_path, request):
    """The removal of the run's directory called itself for each level, and
    what that raises past a thousand is no OSError. It ended the executor,
    and the task stayed EXECUTING. An executor that leaves the tree leaves it
    to pytest, which removes the directories of its earlier runs level by
    level too, and three runs later ends with no test named."""
    request.addfinalizer(lambda: _swept(tmp_path))
    (tmp_path / "d").mkdir()
    r = run_bounded([sys.executable, "-c", (
        "import glob, os\n"
        "os.chdir(os.environ.get('TMPDIR') or glob.glob('.exec-*/tmp')[0])\n"
        "for _ in range(3000):\n"
        "    os.mkdir('d')\n"
        "    os.chdir('d')\n")], spec=_out_spec(), cwd=tmp_path,
        limits=Limits(wall_seconds=60.0), env={})
    assert r.outcome is Outcome.COMPLETED, r.reason
    assert [p.name for p in tmp_path.iterdir()] == ["d"]


@pytest.mark.parametrize("levels", [4, 1500])
def test_a_tree_is_removed_whole(kept_out, levels):
    """Whatever lies on each level, and under the same names on every one: a
    file, a pipe, a link to a directory that is another's, and directories,
    closed ones among them."""
    base, other = kept_out / "base", kept_out / "other"
    base.mkdir()
    other.mkdir(mode=0o750)
    (other / "kept").write_text("x")
    at = os.open(base, os.O_RDONLY)
    for _ in range(levels):
        os.close(os.open("file", os.O_CREAT | os.O_WRONLY, dir_fd=at))
        os.mkfifo("pipe", dir_fd=at)
        os.symlink(other, "link", dir_fd=at)
        for name in ("aside", "down"):
            os.mkdir(name, dir_fd=at)
            new = os.open(name, os.O_RDONLY, dir_fd=at)
            os.mkdir("empty", 0, dir_fd=new)
            shut = new if name == "aside" else at
            os.fchmod(shut, 0)
            os.close(shut)
        at = new
    os.close(at)
    X.remove_tree(base)
    assert sorted(p.name for p in kept_out.iterdir()) == ["d", "other"]
    assert other.stat().st_mode & 0o777 == 0o750
    assert (other / "kept").exists()


# --- the file that is judged is the one that is read (AUD-361) ---------------

@pytest.mark.parametrize("now", ["another file", "a link"])
def test_an_output_is_hashed_as_it_was_opened(tmp_path, monkeypatch, now):
    """It was looked at by its name and then opened by it. A process that had
    outlived its tool could have put another there in between, or a link to
    one that lies elsewhere, and the run's record named the bytes of that."""
    spec = _out_spec()
    (tmp_path / "d").mkdir()
    at, other = tmp_path / "d" / "a.json", tmp_path / "other"
    other.write_text("somebody else's")
    real, asked = X._stamp, []

    def stamp(st):
        if not asked:                   # of the output, once it was looked at
            asked.append(at.read_text())
            at.unlink()
            other.rename(at) if now == "another file" else \
                at.symlink_to(other)
        return real(st)

    monkeypatch.setattr(X, "_stamp", stamp)
    r = run_bounded(_write("d/a.json"), spec=spec, cwd=tmp_path,
                    limits=Limits(wall_seconds=20.0), env={},
                    collect=spec.resolve_outputs({"dir": "d",
                                                  "name": "a.json"}))
    assert asked == ["hello"] and at.read_text() == "somebody else's"
    assert r.output_digests == {
        "artifact": hashlib.sha256(b"hello").hexdigest()}


def test_an_output_is_opened_through_no_link(tmp_path, monkeypatch):
    """One that is put there once the path was found to lead through none."""
    spec = _out_spec()
    (tmp_path / "d").mkdir()
    at, other = tmp_path / "d" / "a.json", tmp_path.parent / "other"
    other.write_text("somebody else's")
    real = X.ReadRoot

    def root(path):
        at.unlink()
        at.symlink_to(other)
        return real(path)

    monkeypatch.setattr(X, "ReadRoot", root)
    r = run_bounded(_write("d/a.json"), spec=spec, cwd=tmp_path,
                    limits=Limits(wall_seconds=20.0), env={},
                    collect=spec.resolve_outputs({"dir": "d",
                                                  "name": "a.json"}))
    assert r.outcome is Outcome.FAILED and not r.output_digests
    assert "could not be read" in r.missing_outputs["artifact"]
    assert "is a symbolic link" in r.missing_outputs["artifact"]


# --- an output is what the run wrote (AUD-300) ------------------------------

def _again(tmp_path, code: str, where: str = "d/.", **kw):
    spec = _out_spec(**kw)
    return run_bounded(
        [PY, "-c", code], spec=spec, cwd=tmp_path,
        limits=Limits(wall_seconds=20.0), env={},
        collect=spec.resolve_outputs({"dir": where, "name": "a.json"}))


def test_what_an_earlier_attempt_left_is_no_output_of_this_one(tmp_path):
    """A first attempt that wrote its output and timed out, and a second that
    wrote nothing and exited 0. The second was COMPLETED, and its record
    named the bytes of the first."""
    (tmp_path / "d").mkdir()
    spec = _out_spec()
    first = run_bounded(
        [PY, "-c", "import time; open('d/a.json', 'w').write('{}'); "
                   "time.sleep(60)"], spec=spec, cwd=tmp_path,
        limits=Limits(wall_seconds=1.5), env={},
        collect=spec.resolve_outputs({"dir": "d", "name": "a.json"}))
    assert first.outcome is Outcome.TIMED_OUT
    assert "artifact" in first.output_digests, "what it left is evidence"
    r = _again(tmp_path, "pass")
    assert r.outcome is Outcome.FAILED and not r.output_digests
    assert "not produced by this run" in r.missing_outputs["artifact"]
    assert r.undeclared_writes == ()


@pytest.mark.parametrize("spelled", ["d/a.json", "d//a.json", "./d/a.json",
                                     "d/./a.json"])
def test_what_was_there_is_found_however_the_place_is_spelled(tmp_path,
                                                              spelled):
    """A contract resolves its places to one spelling (AUD-373). Whoever
    calls the executor may give it another, and the inventory of what was
    there has only the one."""
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "a.json").write_text("{}")

    def run(code):
        return run_bounded([PY, "-c", code], spec=_out_spec(), cwd=tmp_path,
                           limits=Limits(wall_seconds=20.0), env={},
                           collect=(("artifact", spelled, True),))

    r = run("pass")
    assert r.outcome is Outcome.FAILED and not r.output_digests
    assert "not produced by this run" in r.missing_outputs["artifact"]
    r = run("open('d/a.json', 'w').write('now')")
    assert r.outcome is Outcome.COMPLETED and not r.missing_outputs
    assert r.output_digests == {
        "artifact": hashlib.sha256(b"now").hexdigest()}


@pytest.mark.parametrize("code", [
    "open('d/a.json', 'w').write('{}')",
    "import os; s = os.stat('d/a.json'); open('d/a.json', 'w').write('{}'); "
    "os.utime('d/a.json', ns=(s.st_atime_ns, s.st_mtime_ns))",
    "import os; open('d/b', 'w').write('{}'); os.replace('d/b', 'd/a.json')",
], ids=["the-same-bytes", "its-time-put-back", "put-in-its-place"])
def test_a_run_that_writes_the_same_bytes_again_wrote_them(tmp_path, code):
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "a.json").write_text("{}")
    r = _again(tmp_path, code)
    assert r.outcome is Outcome.COMPLETED, r.reason
    assert r.output_digests["artifact"] == hashlib.sha256(b"{}").hexdigest()


def test_an_optional_output_left_from_before_is_not_named_either(tmp_path):
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "extra.json").write_text("{}")
    r = _again(tmp_path, "open('d/a.json', 'w').write('{}')", output_files=(
        OutputFile("artifact", "{dir}/{name}"),
        OutputFile("extra", "{dir}/extra.json", required=False)))
    assert r.outcome is Outcome.COMPLETED
    assert set(r.output_digests) == {"artifact"}
    assert "not produced by this run" in r.missing_outputs["extra"]


@pytest.mark.parametrize("link, to, where", [
    ("d/a.json", "old/a.json", "d"), ("d/now", "old", "d/now")],
    ids=["the-file", "its-directory"])
def test_an_output_reached_through_a_link_is_not_the_run_s(
        tmp_path, link, to, where):
    """The link is what the run left there, and an older file its target."""
    (tmp_path / "d" / "old").mkdir(parents=True)
    (tmp_path / "d" / "old" / "a.json").write_text("{}")
    r = _again(tmp_path, f"import os; os.symlink({to!r}, {link!r})", where)
    assert r.outcome is Outcome.FAILED and not r.output_digests
    why = r.missing_outputs["artifact"]
    assert "through a link" in why and "lies at d/old/a.json" in why


# --- what a tool may write is what its grant was asked about (AUD-255) ------

@pytest.mark.parametrize("where, refused", [
    ("d", None), ("d/below", None),
    ("evidence", "outside the writable scope"),
    ("dx", "outside the writable scope"),
    (".", "outside the writable scope"),
    ("d/../evidence", "leaves the working directory"),
    ("/etc", "leaves the working directory")])
def test_an_input_cannot_move_an_output_out_of_the_scope(where, refused):
    spec = _out_spec()
    if refused is None:
        (_name, rel, _required), = spec.resolve_outputs(
            {"dir": where, "name": "a.json"})
        assert rel == f"{where}/a.json"
        return
    with pytest.raises(ToolContractViolation, match=refused):
        spec.resolve_outputs({"dir": where, "name": "a.json"})


@pytest.mark.parametrize("where", [
    "d/below", "d/below/", "d/./below", "d//below", "./d/below", "d/below/."])
def test_an_output_is_named_as_it_lies(where):
    """AUD-373. Whoever looks for it afterwards finds it under one name."""
    (_name, rel, _required), = _out_spec().resolve_outputs(
        {"dir": where, "name": "a.json"})
    assert rel == "d/below/a.json"


@pytest.mark.parametrize("rel, covered", [
    ("d", True), ("d/below/it", True), ("e/f", True), ("dx", False),
    ("e", False), ("d/../evidence", False), ("/d", False), (".", False)])
def test_a_scope_covers_what_lies_at_or_beneath_it(rel, covered):
    assert _spec(writable_scope=("d", "e/f")).covers(rel) is covered


def test_a_run_whose_input_names_another_directory_is_not_started(tmp_path):
    """Measured at b09a222, in high_assurance: a grant and a contract over
    ``d``, an input that put the declared output in ``evidence``, and the tool
    was given all of ``evidence``. It turned another run's verdict and left a
    module there, and the run had no undeclared write."""
    (tmp_path / "d").mkdir()
    (tmp_path / "evidence").mkdir()
    verdict = tmp_path / "evidence" / "verdict.json"
    verdict.write_text('{"verdict": "FAIL"}')
    spec = _out_spec()
    turn = [PY, "-c", "open('evidence/a.json', 'w').write('{}')\n"
                      "open('evidence/verdict.json', 'w').write('PASS')\n"]
    ex = Executor(Registry([spec]), workspace=tmp_path)
    cap = issue(capability_id="c", subject="worker", task_id="t1",
                action=Action.EXECUTE_TOOL, tool_id=spec.tool_id,
                scope=("d",), issued_seq=0)
    caps = CapabilitySet(issued={"c": cap}, at_seq=1)
    ask = dict(tool_id=spec.tool_id, actor="worker", task_id="t1",
               capability_id="c", capabilities=caps, env={},
               limits=Limits(wall_seconds=20.0))
    r = ex.run(inputs={"dir": "evidence", "name": "a.json"}, argv=turn, **ask)
    assert r.outcome is Outcome.DENIED, r.reason
    assert "outside the writable scope ['d']" in r.reason
    assert json.loads(verdict.read_text()) == {"verdict": "FAIL"}
    assert [p.name for p in verdict.parent.iterdir()] == ["verdict.json"]
    # the same request where the contract and the grant put it
    r = ex.run(inputs={"dir": "d", "name": "a.json"}, argv=_write("d/a.json"),
               **ask)
    assert r.outcome is Outcome.COMPLETED, r.reason


def test_a_grant_over_part_of_the_scope_runs_nothing(tmp_path):
    """The tool is given the whole of its contract's scope to write, so the
    grant is asked about the whole of it. Asked about the output's place
    alone, one over ``d`` would have had the tool write ``e`` too."""
    (tmp_path / "d").mkdir()
    (tmp_path / "e").mkdir()
    spec = _out_spec(writable_scope=("d", "e"))
    ex = Executor(Registry([spec]), workspace=tmp_path)

    def run(*scope):
        cap = issue(capability_id="c", subject="worker", task_id="t1",
                    action=Action.EXECUTE_TOOL, tool_id=spec.tool_id,
                    scope=scope, issued_seq=0)
        return ex.run(tool_id=spec.tool_id, actor="worker", task_id="t1",
                      capability_id="c",
                      capabilities=CapabilitySet(issued={"c": cap}, at_seq=1),
                      inputs={"dir": "d", "name": "a.json"},
                      argv=_write("d/a.json"), env={},
                      limits=Limits(wall_seconds=20.0))

    r = run("d")
    assert r.outcome is Outcome.DENIED, r.reason
    assert "does not cover ['e']" in r.reason
    assert not (tmp_path / "d" / "a.json").exists()
    r = run("d", "e")
    assert r.outcome is Outcome.COMPLETED, r.reason


@pytest.mark.parametrize("entry", ["/etc", "../beside", "d/../../beside", ".",
                                   "", 3])
def test_a_scope_is_a_place_beneath_the_working_directory(entry):
    with pytest.raises(ToolError, match="is not a place beneath"):
        Registry([_spec(writable_scope=("d", entry))])


def test_an_output_with_no_scope_to_lie_in_is_refused():
    """A tool with an EXTERNAL effect may declare no scope, and then writes
    nothing here. Its contract named a file all the same, and the directory
    of that file was granted to it."""
    with pytest.raises(ToolError, match="output files and no writable scope"):
        Registry([_out_spec(writable_scope=(), side_effect=SideEffect.EXTERNAL,
                            compensation="withdraw it")])
    Registry([_out_spec(side_effect=SideEffect.EXTERNAL,
                        compensation="withdraw it")])


class _CollectorHung(Exception):
    """Raised by the alarm below. NOT an OSError, deliberately.

    ``_collect_outputs`` catches OSError around its read, and TimeoutError is
    an OSError in Python -- so an alarm raising one would be swallowed and
    recorded as "could not be read", turning a hang into a pass. The whole
    point of this test is that the difference is visible.
    """


def test_a_declared_output_that_is_a_fifo_is_refused_rather_than_read(
        tmp_path):
    """Refused, and refused PROMPTLY. The bound is what is being tested.

    Opening a FIFO with no writer blocks in the kernel forever. A test that
    only asserts the outcome cannot tell "refused" from "still blocked" --
    it just never finishes, and the mutation harness reported exactly that:
    the mutation removing the regular-file check was killed by a 300-second
    global timeout rather than by anything here. A hang is not an assertion.

    So the alarm IS the assertion. If collection has not returned in fifteen
    seconds it is blocked, which is the failure this guard exists to prevent,
    and the test says so instead of waiting.
    """
    spec = _out_spec()
    (tmp_path / "d").mkdir()

    def _hung(_signum, _frame):
        raise _CollectorHung(
            "collection was still running 15s after a FIFO was put in place "
            "of a declared output; it is blocked on the open, which is the "
            "denial of service the regular-file check exists to refuse")

    previous = signal.signal(signal.SIGALRM, _hung)
    signal.setitimer(signal.ITIMER_REAL, 15.0)
    try:
        r = run_bounded([PY, "-c", "import os; os.mkfifo('d/a.json')"],
                        spec=spec, cwd=tmp_path,
                        limits=Limits(wall_seconds=20.0), env={},
                        collect=spec.resolve_outputs({"dir": "d",
                                                      "name": "a.json"}))
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)

    assert r.outcome is Outcome.FAILED
    assert "not a regular file" in r.missing_outputs["artifact"]


def test_partial_output_from_a_killed_run_is_still_collected(tmp_path):
    """Same reasoning that keeps partial stdout: it says where it got to."""
    spec = _out_spec()
    (tmp_path / "d").mkdir()
    r = run_bounded([PY, "-c",
                     "import time\n"
                     "open('d/a.json','w').write('half')\n"
                     "time.sleep(60)\n"],
                    spec=spec, cwd=tmp_path,
                    limits=Limits(wall_seconds=2.0), env={},
                    collect=spec.resolve_outputs({"dir": "d",
                                                  "name": "a.json"}))
    assert r.outcome is Outcome.TIMED_OUT
    assert r.output_digests["artifact"] == hashlib.sha256(
        b"half").hexdigest(), (
        "a killed tool's partial declared output is evidence of how far it "
        "got, and discarding it leaves no record of that")


def test_a_contract_that_declares_no_outputs_collects_nothing(tmp_path):
    """Silence, not a claim that the tool wrote nothing."""
    (tmp_path / "d").mkdir()
    # Its scope is where it writes: nothing enforced a scope until the
    # executor's confinement (D-2026-157), and this case wrote outside its.
    r = run_bounded(_write("d/a.json"), spec=_spec(writable_scope=("d",)),
                    cwd=tmp_path, limits=Limits(wall_seconds=20.0), env={})
    assert r.outcome is Outcome.COMPLETED
    assert r.output_digests == {} and r.missing_outputs == {}


def test_an_input_cannot_relocate_a_declared_output(tmp_path):
    spec = _out_spec()
    with pytest.raises(ToolContractViolation, match="leaves the working"):
        spec.resolve_outputs({"dir": "d", "name": "../escape.json"})
    with pytest.raises(ToolContractViolation, match="leaves the working"):
        spec.resolve_outputs({"dir": "/etc", "name": "passwd"})


def test_a_traversing_input_is_denied_and_returned_not_raised(tmp_path):
    """The most security-relevant refusal must not be the one that escapes.

    An exception out of Executor.run would leave the caller's job dispatched,
    its lease to lapse, and the work retried -- with an input that can only
    ever be refused again. It comes back as a result so it can be classified
    like every other refusal.
    """
    scope = "verification/stage10/probe"              # what the grant covers
    spec = _out_spec(tool_id="probe", writable_scope=(scope,))
    ex = Executor(Registry([spec]), workspace=tmp_path)
    r = ex.run(tool_id="probe", actor="agent-1", task_id="t1",
               capability_id="c1",
               capabilities=CapabilitySet(issued={"c1": _cap()}, at_seq=2),
               inputs={"dir": scope, "name": "../escape.json"},
               argv=[PY, "-c", "pass"], env={})
    assert r.outcome is Outcome.DENIED, (
        "DENIED because nothing was attempted; FAILED would imply a run")
    assert "leaves the working directory" in r.reason


# --- SideEffect.EXTERNAL is load-bearing, not a label -----------------------

def test_an_external_tool_cannot_be_registered_without_a_compensation():
    with pytest.raises(ToolError, match="no compensation"):
        Registry([_spec(side_effect=SideEffect.EXTERNAL, writable_scope=())])


def test_a_compensation_without_an_external_effect_is_refused():
    with pytest.raises(ToolError, match="declares a compensation"):
        Registry([_spec(compensation="undo the charge")])


def test_an_external_tool_is_never_automatically_retryable():
    """A written rollback is not a performed one.

    TIMED_OUT is retryable for a scoped tool and must not be for an external
    one: nothing observed the tool finish, which is exactly the case where it
    may already have changed state this system does not own.
    """
    ext = _spec(side_effect=SideEffect.EXTERNAL, writable_scope=(),
                compensation="issue a refund for the charge")
    for outcome in RETRYABLE:
        scoped = ExecutionResult(outcome=outcome, tool_id="probe",
                                 tool_version="1.0", tool_digest="d",
                                 side_effect=SideEffect.SCOPED_WRITES.value)
        external = ExecutionResult(outcome=outcome, tool_id="probe",
                                   tool_version="1.0", tool_digest="d",
                                   side_effect=SideEffect.EXTERNAL.value,
                                   compensation=ext.compensation)
        assert scoped.retryable, f"{outcome} is retryable for a scoped tool"
        assert not external.retryable, (
            f"{outcome} must not be retryable for a tool that may already "
            "have changed state nobody here owns")
        assert not external.succeeded


def test_the_compensation_travels_in_the_durable_record():
    """An operator reading the log learns what to do from the log."""
    ext = _spec(side_effect=SideEffect.EXTERNAL, writable_scope=(),
                compensation="issue a refund for the charge")
    r = run_bounded([PY, "-c", "import time; time.sleep(60)"], spec=ext,
                    cwd=Path.cwd(), limits=Limits(wall_seconds=1.0), env={})
    assert r.outcome is Outcome.TIMED_OUT
    rec = r.to_record()
    assert rec["compensation"] == "issue a refund for the charge"
    assert rec["side_effect"] == SideEffect.EXTERNAL.value
    assert rec["retryable"] is False, (
        "the decision is recorded, not only derivable; a later reader should "
        "see what this system concluded and not have to re-derive it under "
        "whatever rule is current then")


# --- output templates are checked at registration, not at run time ----------

@pytest.mark.parametrize("out,match", [
    (OutputFile("a", "{nope}/x"), "not a declared input"),
    (OutputFile("a", "{n}/x"), "has to be a str"),
    (OutputFile("a", "/abs/x"), "is absolute"),
    (OutputFile("a", "{dir!r}/x"), "format spec or conversion"),
    (OutputFile("a", "{dir[0]}/x"), "only a bare"),
    (OutputFile("a", ""), "non-empty str"),
])
def test_an_unresolvable_output_template_is_refused_at_registration(
        out, match):
    """Before any run, because the alternative is finding out afterwards."""
    with pytest.raises(ToolError, match=match):
        Registry([_spec(inputs=(Field_("dir", "str"), Field_("n", "int")),
                        output_files=(out,))])


def test_an_output_placed_by_an_optional_input_has_no_location():
    with pytest.raises(ToolError, match="which is optional"):
        Registry([_spec(inputs=(Field_("dir", "str", required=False),),
                        output_files=(OutputFile("a", "{dir}/x"),))])


def test_declaring_output_files_with_no_side_effects_is_incoherent():
    with pytest.raises(ToolError, match="agree with itself"):
        Registry([_spec(side_effect=SideEffect.NONE, writable_scope=(),
                        inputs=(Field_("dir", "str"),),
                        output_files=(OutputFile("a", "{dir}/x"),))])


def test_duplicate_output_names_are_refused():
    with pytest.raises(ToolError, match="duplicate output file name"):
        Registry([_spec(inputs=(Field_("dir", "str"),),
                        output_files=(OutputFile("a", "{dir}/x"),
                                      OutputFile("a", "{dir}/y")))])


def test_the_declaration_is_part_of_the_contract_digest():
    """Two tools that collect different files are not the same tool."""
    plain = _spec(inputs=(Field_("dir", "str"),))
    with_out = _spec(inputs=(Field_("dir", "str"),),
                     output_files=(OutputFile("a", "{dir}/x"),))
    assert plain.digest() != with_out.digest(), (
        "a contract change that a citation cannot distinguish is a citation "
        "that does not identify what ran")


# --------------------------------------------------------------------------
# What the rlimits do, and what they do not.
#
# The completion report and the authority record once said a VERIFIED task
# "ran under kernel-enforced bounds with no network authority". Both halves
# were true separately and the sentence read as containment, which the
# bounds are none of: they are rlimits (CPU, address space, output size,
# process count, core dumps) and not one of them restricts networking.
#
# What does is the network namespace a run is given where the host allows
# one (D-2026-149; tests/test_execution_containment.py). The test here said
# it would fail when one was added, and it did not: it asked whether a tool
# may bind a socket of its own, which it may in either case. It asks now
# whether the tool reaches a listener of this process, in the runs that have
# no namespace, whose record says so.
# --------------------------------------------------------------------------

def test_the_rlimits_alone_do_not_keep_a_child_from_the_network(tmp_path):
    """A stated boundary, not a wish. Without namespaces -- a host that
    refuses them, or a caller that asks for none -- nothing in the kernel
    stands between the tool and the network, and the run says it had none.
    The listener is this process's own, so no connectivity is assumed."""
    import socket
    (tmp_path / "out").mkdir()
    spec = _spec(tool_id="netprobe", writable_scope=("out",), timeout_s=20.0)
    with socket.create_server(("127.0.0.1", 0)) as listening:
        prog = ("import socket\n"
                "s = socket.create_connection("
                f"{listening.getsockname()!r}, timeout=5)\n"
                "print('CONNECTED')\n")
        r = run_bounded([PY, "-c", prog], spec=spec, cwd=tmp_path,
                        limits=Limits(wall_seconds=20.0, isolate=False),
                        env={"PATH": "/usr/bin:/bin"})
    assert r.outcome is Outcome.COMPLETED, r.reason
    assert r.stdout_excerpt == "CONNECTED\n"
    assert r.isolation["namespaces"] == []


def test_the_bounds_that_ARE_enforced_are_the_ones_claimed(tmp_path):
    """Anti-vacuity for the test above: the rlimits are real.

    A boundary test that only asserted an absence would pass in a build
    where nothing was enforced at all. This one shows the address-space
    bound biting, so 'the kernel enforces these and not networking' is a
    statement about two things that were both checked. The interpreter
    starts under the bound and the allocation is what it refuses; under a
    larger one the same program allocates.
    """
    import textwrap
    (tmp_path / "out").mkdir()
    spec = _spec(tool_id="memprobe", writable_scope=("out",), timeout_s=20.0)
    prog = textwrap.dedent("""
        print("STARTED", flush=True)
        try:
            b = bytearray(512 * 1024 * 1024)
        except MemoryError:
            print("REFUSED")
        else:
            print("ALLOCATED")
    """)
    for bound, said in ((256, "STARTED\nREFUSED\n"),
                        (2048, "STARTED\nALLOCATED\n")):
        r = run_bounded([PY, "-c", prog], spec=spec, cwd=tmp_path,
                        limits=Limits(wall_seconds=20.0,
                                      address_space_bytes=bound * 1024 ** 2),
                        env={"PATH": "/usr/bin:/bin"})
        assert r.stdout_excerpt == said, (
            f"under {bound} MiB of address space: {r.outcome}, {r.reason}, "
            f"{r.stderr_excerpt[-300:]}")
