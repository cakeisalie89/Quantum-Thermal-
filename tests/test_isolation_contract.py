"""The deployment isolation contract (Assurance I), held to the host.

Three things are checked:

* the contract names the eight dimensions, says for each whether the kernel,
  an application rule or nothing enforces it, and keeps the ones nothing
  enforces saying so;
* on this host, each dimension behaves as the contract says -- or, on a host
  without unprivileged namespaces, the high-assurance mode refuses to run a
  tool at all, which is what the contract promises there;
* each probe can see the boundary's ABSENCE: run with isolation off, the
  probes that observe a kernel boundary observe it gone. A probe that passed
  either way would be measuring nothing.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for _p in (str(ROOT), str(ROOT / "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import isolation_contract as IC  # noqa: E402

import agent_substrate.execution as X  # noqa: E402
from agent_substrate.execution import namespace_isolation  # noqa: E402

CONTRACT = json.loads(IC.CONTRACT.read_text(encoding="utf-8"))
BY_ID = {d["id"]: d for d in CONTRACT["dimensions"]}


def _host_has_namespaces() -> bool:
    """Asked of unshare(1) here, never of the executor. A test that took
    the executor's word would skip every probe exactly when the executor
    stopped entering namespaces, and pass (D-2026-187)."""
    unshare = shutil.which("unshare")
    if unshare is None:
        return False
    try:
        return subprocess.run(
            [unshare, "--user", "--map-root-user", "--pid", "--fork",
             "--net", "--ipc", "--", "true"], capture_output=True, timeout=10,
            env={"PATH": "/usr/bin:/bin"}).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


NAMESPACED = _host_has_namespaces()


def test_the_contract_names_every_dimension_and_what_enforces_it():
    assert tuple(BY_ID) == IC.DIMENSIONS
    for d in CONTRACT["dimensions"]:
        assert d["enforcement"] in IC.ENFORCEMENT, d["id"]
        for f in ("mechanism", "does_not_cover", "deployment_requirement"):
            assert d[f].strip(), (d["id"], f)


def test_what_nothing_enforces_is_not_labelled_as_if_something_did():
    """The syscall filter refuses what it names and allows the rest, and
    the contract says both. An environment rule and a record are
    application rules, whatever kernel mechanism sits beside them."""
    calls = BY_ID["syscalls"]
    assert calls["enforcement"] == "KERNEL"
    for name in ("add_key", "request_key", "keyctl", "io_uring_setup",
                 "Unix datagram sockets", "no network namespace divides"):
        assert name in calls["mechanism"], name
    assert "every other call is allowed" in calls["does_not_cover"]
    assert BY_ID["credentials"]["enforcement"] == "APPLICATION"
    assert BY_ID["audit"]["enforcement"] == "APPLICATION"
    assert "not production attestation" in BY_ID["audit"]["does_not_cover"]
    assert CONTRACT["stronger_isolation"]["gvisor"] == "NOT_ADOPTED"


def test_the_executor_enters_namespaces_where_the_host_has_them():
    assert bool(namespace_isolation()[0]) is NAMESPACED, namespace_isolation()


@pytest.mark.skipif(not NAMESPACED, reason="this host refuses unprivileged "
                    "namespaces; see the fail-closed test")
@pytest.mark.parametrize("dimension", IC.DIMENSIONS)
def test_each_dimension_holds_on_this_host(dimension, tmp_path):
    got = IC.PROBES[dimension](tmp_path)
    assert got["holds"], (dimension, got)


@pytest.mark.skipif(NAMESPACED, reason="this host has namespaces; the "
                    "probes above run instead")
def test_without_namespaces_high_assurance_runs_nothing(tmp_path):
    """The executor's own contract for this case
    (tests/test_filesystem_confinement.py, which simulates it on every
    host): FAILED, saying the tool did not run."""
    r = IC._run(tmp_path, "open('out/ran.txt', 'w').write('x')\n")
    assert r.outcome.value == "FAILED", r.reason
    assert "did not run" in r.reason
    assert not (tmp_path / "out" / "ran.txt").exists()


@pytest.mark.skipif(not NAMESPACED, reason="the controls switch off a "
                    "boundary this host does not have")
@pytest.mark.parametrize("dimension", ["filesystem", "network", "namespaces",
                                       "syscalls", "process_tree",
                                       "credentials", "audit"])
def test_each_probe_sees_the_boundary_gone(dimension, tmp_path, monkeypatch):
    """Isolation off and confinement in research mode: the namespaces are
    not entered, Landlock and the filter are not put in force, a grandchild in a
    session of its own outlives the process group killed on timeout, and
    every probe of a kernel boundary reports it absent. The credentials
    probe's KERNEL half goes with Landlock; its environment half (an
    application rule) stays, so that probe fails on the file alone."""
    monkeypatch.setattr(IC, "MODE", {"confine": "research", "isolate": False})
    got = IC.PROBES[dimension](tmp_path)
    assert not got["holds"], (dimension, got)
    if dimension == "credentials":
        assert got["observed"]["credential_file"] == "OPENED"
        assert "QT_ISOLATION_PROBE_TOKEN" not in got["observed"]["environment"]


@pytest.mark.skipif(not NAMESPACED, reason="the boundary beside the one "
                    "left open is this host's namespaces")
@pytest.mark.parametrize("dimension, find, instead, read, seen", [
    ("network", "_BOUNDED_FAMILIES = (_AF_INET,",
     "_BOUNDED_FAMILIES = (_AF_UNIX, _AF_INET,",
     lambda o: o["from_the_tool"]["unix_stream"], "CONNECTED"),
    ("syscalls", '(equal, _SOCK_STREAM, "allow", None)', '(end, allow)',
     lambda o: o["from_the_tool"]["datagram_pair"], "MADE"),
    ("credentials", '"request_key", "keyctl",', '"request_key",',
     lambda o: o["key_from_tool"], "not-a-real-credential"),
    ("credentials", "def _landlock(policy: dict) -> tuple:\n",
     "def _landlock(policy: dict) -> tuple:\n"
     "    raise ConfinementError('taken away')\n",
     lambda o: o["credential_file"], "OPENED"),
    ("audit", "    machine = os.uname().machine\n",
     "    machine = 'riscv64'\n", lambda o: o["filter_recorded"], None),
])
def test_each_probe_sees_one_way_out_left_open(dimension, find, instead, read,
                                               seen, tmp_path, monkeypatch):
    """The namespaces stand, and of Landlock and the filter one lets a
    single way through (AUD-252, AUD-253). A probe that asked only what the
    others hold, or whether there is a filter at all, would say that it
    holds."""
    source = X._NS_INIT.read_text(encoding="utf-8")
    assert source.count(find) == 1
    other = tmp_path / "altered_init.py"
    other.write_text(source.replace(find, instead), encoding="utf-8")
    monkeypatch.setattr(X, "_NS_INIT", other)
    monkeypatch.setattr(IC, "MODE", {"confine": "research", "isolate": True})
    work = tmp_path / "work"
    work.mkdir()
    got = IC.PROBES[dimension](work)
    if dimension == "credentials" and got["observed"]["key_from_host"] == \
            "DENIED":
        pytest.skip("this host lets no process keep a key")
    assert read(got["observed"]) == seen, got
    assert not got["holds"], got


def test_a_namespace_that_holds_the_hosts_memory_is_not_the_tools_own(
        tmp_path, monkeypatch):
    """A name under /proc/self/ns says which namespace a process is in, and
    what was read says what is in it (AUD-254)."""
    theirs = {n: "another" for n in ("user", "pid", "net", "ipc")}
    monkeypatch.setattr(IC, "_json", lambda _r: {
        **theirs, "mnt": os.readlink("/proc/self/ns/mnt"), "memory": "host"})
    got = IC.probe_namespaces(tmp_path)
    assert got["observed"]["own_namespaces"] == ["ipc", "net", "pid", "user"]
    assert not got["holds"], got


def _running_in(work: Path) -> list[int]:
    """Live processes whose working directory is ``work``: the escaped
    grandchild of a tree probe run there, and nothing else this module
    starts. A zombie has no working directory, so an ended one is not
    counted whoever reaps it."""
    pids = []
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                if Path(os.readlink(d / "cwd")) == work:
                    pids.append(int(d.name))
            except OSError:
                continue
    return pids


def _gone_within(work: Path, seconds: float) -> list[int]:
    end = time.monotonic() + seconds
    while (pids := _running_in(work)) and time.monotonic() < end:
        time.sleep(0.1)
    return pids


def _kill_all_in(work: Path) -> None:
    """The test's own cleanup, whatever the code under test does: a
    mutant that leaves the grandchild running must not leave it running
    after its test (AUD-016)."""
    for pid in _running_in(work):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


@pytest.mark.skipif(not NAMESPACED, reason="the grandchild escapes only "
                    "in the control, which needs this host's namespaces")
def test_the_grandchild_the_control_lets_escape_is_stopped_once_read(
        tmp_path, monkeypatch):
    """AUD-016. With the boundary gone the grandchild escapes -- the control
    above depends on it -- and it then ran on after the test, writing into
    a retained tmp_path until something deleted the directory. The probe
    reads the beat first and then tells the grandchild to stop."""
    monkeypatch.setattr(IC, "MODE", {"confine": "research", "isolate": False})
    work = tmp_path.resolve()
    try:
        got = IC.probe_process_tree(work)
        assert got["observed"]["grandchild_alive_after"], got
        assert not got["holds"], got
        assert _gone_within(work, 3.0) == []
        beat = work / "out" / "beat"
        still = beat.stat().st_mtime
        time.sleep(0.5)
        assert beat.stat().st_mtime == still
    finally:
        _kill_all_in(work)


@pytest.mark.skipif(not NAMESPACED, reason="the grandchild escapes only "
                    "in the control, which needs this host's namespaces")
def test_a_grandchild_nothing_tells_to_stop_ends_on_its_own(tmp_path,
                                                            monkeypatch):
    """A probe stopped between starting the tool and writing ``out/stop``
    (a test timeout, an interrupt) never tells the grandchild. It ends at
    its own bound: the tool here is run as the probe runs it, with a
    bound of four seconds, and no stop file is ever written."""
    monkeypatch.setattr(IC, "MODE", {"confine": "research", "isolate": False})
    work = tmp_path.resolve()
    try:
        r = IC._run(work, IC._TREE, "4", limits=IC._limits(wall_seconds=2.0))
        assert r.outcome.value == "TIMED_OUT", r.reason
        assert _running_in(work), "the grandchild did not escape"
        assert _gone_within(work, 10.0) == []
        assert not (work / "out" / "stop").exists()
    finally:
        _kill_all_in(work)


@pytest.mark.skipif(not NAMESPACED, reason="the probe runs under "
                    "high_assurance, which this host cannot provide")
@pytest.mark.parametrize("quota, loosened, observed", [
    ("cpu_seconds", 60, ("cpu_bound_run", "TIMED_OUT")),
    ("address_space_bytes", 4 << 30,
     ("allocation_past_address_space", 1 << 30)),
    ("output_bytes", 64 << 20, ("file_past_size_limit_bytes", 2 << 20)),
])
def test_the_quota_probe_sees_each_quota_gone(quota, loosened, observed,
                                              tmp_path, monkeypatch):
    """Rlimits apply with or without namespaces, so switching isolation off
    does not remove them. Here ONE of the probe's requests is ignored at a
    time -- the others are honoured -- and the probe must say the quotas do
    not hold, for that quota alone. A short wall stands in for the missing
    CPU bound, so the run that should have been stopped by it ends on the
    wall instead."""
    real = IC._limits

    def one_loose(**over):
        if quota in over:
            over = {**over, quota: loosened}
            if quota == "cpu_seconds":
                over["wall_seconds"] = 3.0
        return real(**over)
    monkeypatch.setattr(IC, "_limits", one_loose)
    got = IC.probe_quotas(tmp_path)
    assert not got["holds"], got
    key, value = observed
    assert got["observed"][key] == value, got


@pytest.mark.skipif(not NAMESPACED, reason="the probe runs under "
                    "high_assurance, which this host cannot provide")
@pytest.mark.parametrize("dimension, tool, instead", [
    ("network", "_CONNECT", "pass"), ("namespaces", "_NAMESPACES", "pass"),
    ("syscalls", "_FILTER", "pass"), ("credentials", "_ENV_AND_FILES", "pass"),
    ("quotas", "_CPU", "raise SystemExit(3)"),
    ("quotas", "_MEMORY", "pass"), ("quotas", "_DISK", "pass"),
])
def test_a_tool_that_says_nothing_shows_no_boundary(dimension, tool, instead,
                                                    tmp_path, monkeypatch):
    """The network probe took no answer for a refusal, and a run that failed
    by itself for one the CPU bound had stopped. The tool alone is silent
    here: a control outside it still makes the same step and says so."""
    real, code = IC._run, getattr(IC, tool)
    monkeypatch.setattr(IC, "_run", lambda work, c, *args, **kw: real(
        work, instead if c == code else c, *args, **kw))
    got = IC.PROBES[dimension](tmp_path)
    assert not got["holds"], (dimension, got)


def test_a_pass_is_reported_as_this_host_s_and_no_deployment_s():
    assert "nothing about a deployment" in CONTRACT["note"]
    assert "RUN-3" in BY_ID["filesystem"]["deployment_requirement"]
    for key in ("kernel", "machine", "namespaces"):
        assert key in IC.host()
