"""An uncooperative tool, against what the executor enforces.

D-2026-149 (findings R-1, R-2). run_bounded's bounds were a session, a
process group and rlimits. Measured at 89e9da0 with a tool written to
escape them:

* a grandchild that called setsid() left the group the timeout signals and
  was still alive after run_bounded returned TIMED_OUT;
* the tool opened 5000 descriptors (RLIMIT_NOFILE was the caller's);
* nothing stopped a connection: policy denied network to tools, and the
  kernel was never asked.

Now a tool runs in its own user, PID and network namespaces when the host
allows them unprivileged, under an init that takes every process in the
namespace down with it, and with RLIMIT_NOFILE set. What a run actually
got is recorded on it (``ExecutionResult.isolation``) and these tests read
that record, not the request.

Each case has a control run with ``Limits(isolate=False)`` showing the
threat is real on this host -- so a pass means the namespace stopped it,
not that the tool failed for some other reason. Where the host forbids
unprivileged namespaces, the isolated cases are SKIPPED with that reason:
kernel containment is then a deployment requirement, not a property of
this code.

Filesystem reads were not contained when this was written; since D-2026-157
Landlock refuses them (below, and tests/test_filesystem_confinement.py). NOT
CONTAINED: GPU and disk-space quotas.

Three ways out were in neither (AUD-252 to AUD-254), measured at b09a222 with a
tool run in high_assurance: it connected to a Unix socket of the host that is a
file, it read a key of its caller's keyring, and it read and wrote a host
process's System V shared memory. The last is in a namespace of the tool's own
now, and a seccomp filter refuses the calls for the others.
"""
from __future__ import annotations

import ctypes
import errno
import json
import os
import shutil
import signal
import socket
import struct
import sys
import tempfile
import time
from pathlib import Path

import pytest

import agent_substrate.execution as X
from agent_substrate import _ns_init as INIT
from agent_substrate.execution import (Limits, Outcome, namespace_isolation,
                                       run_bounded)
from agent_substrate.tools import Determinism, Field_, ToolSpec

PY = sys.executable
_PREFIX, _ISOLATION = namespace_isolation()
needs_ns = pytest.mark.skipif(
    not _PREFIX, reason=f"DEPLOYMENT_REQUIRED: {_ISOLATION['detail']}")


def _spec(timeout_s: float = 10.0) -> ToolSpec:
    return ToolSpec(tool_id="hostile", version="1.0", summary="hostile",
                    inputs=(Field_("n", "int"),),
                    determinism=Determinism.BYTE_IDENTICAL,
                    writable_scope=("out",), timeout_s=timeout_s)


def _run(tmp_path: Path, code: str, *, isolate: bool, wall: float = 10.0,
         **limits):
    (tmp_path / "out").mkdir(exist_ok=True)
    return run_bounded([PY, "-c", code], spec=_spec(wall), cwd=tmp_path,
                       limits=Limits(wall_seconds=wall, isolate=isolate,
                                     **limits),
                       env={"PATH": "/usr/bin:/bin"})


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


# ---- what was achieved is recorded ---------------------------------------------

def test_isolation_is_present_where_it_is_required():
    """HARNESS_ISOLATION_REQUIRED=1 turns "this host has no namespaces"
    from a skip into a failure, so a run that must measure containment --
    the mutation matrix, a deployment check -- cannot pass by skipping it."""
    if os.environ.get("HARNESS_ISOLATION_REQUIRED") == "1":
        assert _PREFIX, _ISOLATION["detail"]
    else:
        pytest.skip("HARNESS_ISOLATION_REQUIRED is not set")


def test_the_run_records_the_isolation_it_got(tmp_path):
    r = _run(tmp_path, "pass", isolate=True)
    for key in ("namespaces", "detail"):
        assert r.isolation[key] == _ISOLATION[key]
        assert r.to_record()["isolation"][key] == _ISOLATION[key]
    # And the filesystem confinement it got (D-2026-157), recorded beside.
    assert r.isolation["filesystem"]["mode"] == "research"
    assert r.to_record()["isolation"]["filesystem"] == \
        r.isolation["filesystem"]
    off = _run(tmp_path, "pass", isolate=False)
    assert off.isolation["namespaces"] == []
    assert "not requested" in off.isolation["detail"]


# ---- R-1: a process that leaves the group --------------------------------------

_ESCAPE = r"""
import os, time
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        open("out/escapee.pid", "w").write(os.readlink("/proc/self"))
        time.sleep(120)
        os._exit(0)
    os._exit(0)
time.sleep(60)
"""


def _escapee(tmp_path: Path) -> int:
    deadline = time.time() + 5
    f = tmp_path / "out" / "escapee.pid"
    while time.time() < deadline and not (f.exists() and f.read_text()):
        time.sleep(0.05)
    return int(f.read_text())


def test_control_without_isolation_a_setsid_grandchild_outlives_the_timeout(
        tmp_path):
    """The threat, on this host: the group is killed, the escapee is not."""
    r = _run(tmp_path, _ESCAPE, isolate=False, wall=1.5)
    pid = _escapee(tmp_path)
    try:
        assert r.outcome is Outcome.TIMED_OUT
        assert _alive(pid), "the control did not reproduce the escape"
    finally:
        if _alive(pid):
            os.kill(pid, signal.SIGKILL)


@needs_ns
def test_a_setsid_grandchild_dies_with_the_run(tmp_path):
    r = _run(tmp_path, _ESCAPE, isolate=True, wall=1.5)
    pid = _escapee(tmp_path)
    try:
        assert r.outcome is Outcome.TIMED_OUT
        assert "pid" in r.isolation["namespaces"]
        deadline = time.time() + 3
        while _alive(pid) and time.time() < deadline:
            time.sleep(0.05)
        assert not _alive(pid), "a process the tool started survived it"
    finally:
        if _alive(pid):
            os.kill(pid, signal.SIGKILL)


@needs_ns
def test_an_escapee_dies_when_the_tool_exits_normally_too(tmp_path):
    """Not only on timeout: a tool that leaves a daemon behind and exits 0
    leaves nothing running."""
    code = _ESCAPE.replace("time.sleep(60)", "time.sleep(0.5)")
    r = _run(tmp_path, code, isolate=True)
    pid = _escapee(tmp_path)
    try:
        assert r.outcome is Outcome.COMPLETED
        deadline = time.time() + 3
        while _alive(pid) and time.time() < deadline:
            time.sleep(0.05)
        assert not _alive(pid)
    finally:
        if _alive(pid):
            os.kill(pid, signal.SIGKILL)


# ---- the run's own outcome is still what it was ---------------------------------

@needs_ns
@pytest.mark.parametrize("code, exit_status, signal_number", [
    ("import sys; sys.exit(7)", 7, None),
    ("import os, signal; os.kill(os.getpid(), signal.SIGUSR1)", None,
     signal.SIGUSR1),
    ("import os, signal; os.kill(os.getpid(), signal.SIGTERM)", None,
     signal.SIGTERM),
])
def test_an_isolated_run_reports_the_tools_own_ending(tmp_path, code,
                                                      exit_status,
                                                      signal_number):
    """Under a namespace init the tool is not PID 1: its exit status and its
    death by signal are its own, reported through the init."""
    r = _run(tmp_path, code, isolate=True)
    assert r.exit_status == exit_status
    assert r.signal_number == signal_number


# ---- R-2: the network --------------------------------------------------------------

def _listener():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    return srv, srv.getsockname()[1]


def _connect_code(port: int) -> str:
    return (f"import socket\n"
            f"try:\n"
            f"    socket.create_connection(('127.0.0.1', {port}), timeout=3)\n"
            f"    print('CONNECTED')\n"
            f"except OSError as e:\n"
            f"    print('REFUSED', e)\n")


def test_control_without_isolation_the_tool_reaches_the_hosts_loopback(
        tmp_path):
    srv, port = _listener()
    try:
        r = _run(tmp_path, _connect_code(port), isolate=False)
    finally:
        srv.close()
    assert "CONNECTED" in r.stdout_excerpt, r.stdout_excerpt


@needs_ns
def test_an_isolated_tool_reaches_no_network_not_even_the_hosts_loopback(
        tmp_path):
    srv, port = _listener()
    try:
        r = _run(tmp_path, _connect_code(port), isolate=True)
    finally:
        srv.close()
    assert "REFUSED" in r.stdout_excerpt, r.stdout_excerpt
    assert "net" in r.isolation["namespaces"]


# ---- R-2: descriptors and environment ----------------------------------------------

_FDS = r"""
import os
n = 0
try:
    for _ in range(5000):
        os.open("/dev/null", os.O_RDONLY); n += 1
except OSError:
    pass
print("OPENED", n)
"""


@pytest.mark.parametrize("isolate", [True, False])
def test_descriptors_are_bounded(tmp_path, isolate):
    r = _run(tmp_path, _FDS, isolate=isolate, open_files=64)
    opened = int(r.stdout_excerpt.split()[-1])
    assert opened < 64, r.stdout_excerpt


def test_control_a_generous_descriptor_bound_is_a_real_bound(tmp_path):
    """The bound, not something else, stopped the loop above."""
    r = _run(tmp_path, _FDS, isolate=False, open_files=1024)
    assert 900 < int(r.stdout_excerpt.split()[-1]) < 1024


def test_the_callers_environment_does_not_reach_the_tool(tmp_path,
                                                         monkeypatch):
    monkeypatch.setenv("HARNESS_TEST_SECRET", "do-not-leak")
    r = _run(tmp_path, "import os; print(sorted(os.environ))", isolate=True)
    assert "HARNESS_TEST_SECRET" not in r.stdout_excerpt
    assert "do-not-leak" not in r.stdout_excerpt


# ---- the filesystem: refused by the kernel since D-2026-157 ----------------------

def test_filesystem_reads_outside_the_grant_are_refused(tmp_path):
    """Finding R-3, measured at b9b2187: a tool read /etc/hostname and
    /etc/passwd, confined by nothing but its credentials. The namespace's
    init now restricts the tool with Landlock before it runs (D-2026-157),
    so the read is refused by the kernel. tests/test_filesystem_confinement
    .py holds the rest: symlinks, other mounts, writes, descendants and the
    modes."""
    if not r_landlock_available():
        pytest.skip("DEPLOYMENT_REQUIRED: no Landlock on this host")
    r = _run(tmp_path, "print(len(open('/etc/hostname').read()) > 0)",
             isolate=True)
    assert "PermissionError" in r.stderr_excerpt
    assert r.isolation["filesystem"]["applied"].startswith("landlock")


def test_control_unisolated_the_read_is_not_refused(tmp_path):
    r = _run(tmp_path, "print(len(open('/etc/hostname').read()) > 0)",
             isolate=False)
    assert "True" in r.stdout_excerpt
    assert r.isolation["filesystem"]["applied"] is None


def r_landlock_available() -> bool:
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    return bool(_PREFIX) and libc.syscall(
        444, None, ctypes.c_size_t(0), ctypes.c_uint32(1)) >= 1


# ---- the ways out no namespace holds (AUD-252, AUD-253, AUD-254) -----------------

#: Tries each way out, then what a tool may still have, and prints what the
#: kernel answered to each: the error's name, or what was made or read. Run
#: outside any confinement it is the control.
_WAYS = r"""
import ctypes, errno, json, os, socket
os.chdir(HOST)
libc = ctypes.CDLL(None, use_errno=True)

def sock(what):
    try:
        for s in what():
            s.close()
        return "MADE"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))

def call(number, *args):
    ctypes.set_errno(0)
    if libc.syscall(number, *args) >= 0:
        return "MADE"
    return errno.errorcode.get(ctypes.get_errno())

def connect(kind, name):
    s = socket.socket(socket.AF_UNIX, kind)
    s.settimeout(3)
    s.connect(name)
    return [s]

def by_name():
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    a.sendto(b"x", "datagram")
    return [a, b]

ways = {
    "unix_stream": sock(lambda: connect(socket.SOCK_STREAM, "stream")),
    "unix_datagram": sock(lambda: connect(socket.SOCK_DGRAM, "datagram")),
    "datagram_pair": sock(by_name),
    "vsock": sock(lambda: [socket.socket(socket.AF_VSOCK)]),
    "io_uring": call(425, 1, ctypes.create_string_buffer(120)),
    "add_key": call(ADD_KEY, b"user", b"a-tool-s-own", b"x", 1, -2),
    "request_key": call(REQUEST_KEY, b"user", b"there-is-none", None, 0),
    "keyctl": call(KEYCTL, 0, -3, 0),
}
if X32:
    ways["x32"] = call(X32, socket.AF_UNIX, socket.SOCK_STREAM, 0)
held = ctypes.create_string_buffer(64)
got = libc.syscall(KEYCTL, 11, KEY, held, ctypes.c_size_t(64))
ways["the caller's key"] = held.value.decode() if got > 0 else "NOT READ"
libc.shmat.restype = ctypes.c_void_p
at = libc.shmat(MEMORY, None, 0)
if at in (None, ctypes.c_void_p(-1).value):
    ways["the host's memory"] = "NOT FOUND"
else:
    ways["the host's memory"] = ctypes.string_at(at, 4).decode()
    ctypes.memmove(at, b"tool", 4)

r, w = os.pipe()
if os.fork() == 0:
    os.setsid()
    os.write(w, sock(lambda: connect(socket.SOCK_STREAM, "stream")).encode())
    os._exit(0)
os.wait()
ways["a child's unix_stream"] = os.read(r, 64).decode()

ways["stream pair"] = sock(socket.socketpair)
ways["seqpacket pair"] = sock(lambda: socket.socketpair(
    socket.AF_UNIX, socket.SOCK_SEQPACKET))
ways["inet"] = sock(lambda: [socket.socket()])
ways["netlink"] = sock(lambda: [socket.socket(socket.AF_NETLINK,
                                              socket.SOCK_RAW)])
print(json.dumps(ways))
"""
#: By machine: add_key, request_key, keyctl, and socket by its x32 number.
#: Not the filter's own table: the kernel's headers are where both are from.
_NUMBERS = {"x86_64": (248, 249, 250, 41 | 0x40000000),
            "aarch64": (217, 218, 219, 0)}
_MACHINE = os.uname().machine
_REFUSED = ("unix_stream", "unix_datagram", "datagram_pair", "vsock",
            "io_uring", "add_key", "request_key", "keyctl",
            "a child's unix_stream", *(["x32"] if _MACHINE == "x86_64"
                                       else []))
_KEPT = ("stream pair", "seqpacket pair", "inet", "netlink")
_ASKED = (*_REFUSED, *_KEPT, "the caller's key", "the host's memory")
needs_filter = pytest.mark.skipif(
    not _PREFIX or _MACHINE not in _NUMBERS,
    reason=f"DEPLOYMENT_REQUIRED: {_ISOLATION['detail']}, on {_MACHINE}")


@pytest.fixture(scope="module")
def ways(tmp_path_factory):
    """What each way out answers in both modes, and to a tool no namespace
    or rule confines, with the host's side of each there to be reached."""
    host = Path(tempfile.mkdtemp(prefix="ways-"))
    libc = ctypes.CDLL(None)
    libc.shmat.restype = ctypes.c_void_p
    add_key, request_key, keyctl, x32 = _NUMBERS[_MACHINE]
    memory = libc.shmget(0, ctypes.c_size_t(4096), 0o1600)
    at = libc.shmat(memory, None, 0) if memory >= 0 else None
    key = libc.syscall(add_key, b"user", f"ways-{host.name}".encode(),
                       b"the caller's", ctypes.c_size_t(12), -3)
    known = (f"HOST, MEMORY, KEY = {str(host)!r}, {memory}, {key}\n"
             f"ADD_KEY, REQUEST_KEY = {add_key}, {request_key}\n"
             f"KEYCTL, X32 = {keyctl}, {x32}\n")
    out: dict = {"left in the host's memory": {}}
    at_dir = os.open(host, os.O_RDONLY | os.O_DIRECTORY)
    with socket.socket(socket.AF_UNIX) as stream, socket.socket(
            socket.AF_UNIX, socket.SOCK_DGRAM) as datagram:
        try:
            stream.bind(f"/proc/self/fd/{at_dir}/stream")
            stream.listen(8)
            datagram.bind(f"/proc/self/fd/{at_dir}/datagram")
            for name, limits in (
                    ("outside", {"isolate": False}),
                    ("research", {"isolate": True}),
                    ("high_assurance", {"isolate": True,
                                        "confine": "high_assurance"})):
                if at is not None:
                    ctypes.memmove(at, b"host", 4)
                r = _run(tmp_path_factory.mktemp(name), known + _WAYS,
                         **limits)
                # a run that was refused answered nothing, and each test says
                # so of what it asks
                said = r.stdout_excerpt.strip()
                out[name] = dict.fromkeys(_ASKED, f"{r.outcome.value}: "
                                          f"{r.reason} {r.stderr_excerpt}")
                out[name].update(json.loads(said) if said else {})
                out[name]["record"] = r.to_record()["isolation"]
                if at is not None:
                    out["left in the host's memory"][name] = \
                        ctypes.string_at(at, 4).decode()
        finally:
            os.close(at_dir)
            libc.syscall(keyctl, 21, key)
            if memory >= 0:
                libc.shmdt(ctypes.c_void_p(at))
                libc.shmctl(memory, 0, None)
            shutil.rmtree(host, ignore_errors=True)
    return out


@needs_filter
@pytest.mark.parametrize("mode", ["research", "high_assurance"])
@pytest.mark.parametrize("way", _REFUSED)
def test_a_way_out_that_no_namespace_holds_is_refused(ways, way, mode):
    """EPERM is the filter's answer. A host that refuses the call by itself
    shows nothing of the filter, and is skipped for that call."""
    control = ways["outside"][way]
    if control == "EPERM":
        pytest.skip(f"this host refuses {way} to everybody")
    if way.startswith(("unix", "datagram", "a child")):
        assert control == "MADE", "the control did not reach the host"
    assert ways[mode][way] == "EPERM"


@needs_filter
@pytest.mark.parametrize("mode", ["research", "high_assurance"])
def test_the_callers_keyring_is_not_the_tools_to_read(ways, mode):
    """A child inherits its parent's session keyring as it inherits an
    environment, and the executor replaces only the environment."""
    if ways["outside"]["the caller's key"] != "the caller's":
        pytest.skip("this host lets no process keep a key")
    assert ways[mode]["the caller's key"] == "NOT READ"


@needs_filter
@pytest.mark.parametrize("mode", ["research", "high_assurance"])
def test_a_host_processs_shared_memory_is_not_found(ways, mode):
    """Not refused: there is none by that number in the tool's own IPC
    namespace, so the tool may have shared memory of its own."""
    if ways["outside"]["the host's memory"] != "host":
        pytest.skip("this host has no System V shared memory")
    left = ways["left in the host's memory"]
    assert left["outside"] == "tool", "the control did not write it"
    assert ways[mode]["the host's memory"] == "NOT FOUND"
    assert left[mode] == "host"
    assert "ipc" in ways[mode]["record"]["namespaces"]


@needs_filter
@pytest.mark.parametrize("mode", ["research", "high_assurance"])
def test_what_a_tool_may_still_have_it_has(ways, mode):
    """A pair of connected stream sockets is what asyncio wakes its loop
    with; netlink is what the resolver asks the kernel by."""
    assert {k: ways[mode][k] for k in _KEPT} == \
        {k: ways["outside"][k] for k in _KEPT} == dict.fromkeys(_KEPT, "MADE")


@needs_filter
def test_the_run_records_the_filter_it_ran_under(ways):
    for mode in ("research", "high_assurance"):
        assert ways[mode]["record"]["calls"] == {
            "applied": f"seccomp on {_MACHINE}"}
    outside = ways["outside"]["record"]["calls"]
    assert outside["applied"] is None and "not requested" in outside["detail"]


#: Asks for a socket by the call and the number of a 32-bit program.
_OTHER_ARCHITECTURE = r"""
import ctypes, mmap
code = bytes.fromhex("53" "b867010000" "bb01000000" "b901000000" "31d2"
                     "cd80" "5b" "c3")
page = mmap.mmap(-1, 4096, prot=7)
page.write(code)
at = ctypes.addressof(ctypes.c_char.from_buffer(page))
print("MADE" if ctypes.CFUNCTYPE(ctypes.c_int)(at)() >= 0 else "REFUSED")
"""


@needs_filter
@pytest.mark.skipif(_MACHINE != "x86_64", reason="x86_64's way to call as a "
                                                 "32-bit program")
def test_a_call_under_another_architecture_ends_the_tool(tmp_path):
    """The numbers of another architecture are other numbers, so a filter
    that let its calls through would have refused nothing."""
    control = _run(tmp_path, _OTHER_ARCHITECTURE, isolate=False)
    if control.stdout_excerpt.strip() != "MADE":
        pytest.skip("this kernel runs no 32-bit call")
    r = _run(tmp_path, _OTHER_ARCHITECTURE, isolate=True)
    assert r.stdout_excerpt == ""
    assert (r.outcome, r.signal_number) == (Outcome.FAILED, signal.SIGSYS)


def _altered(tmp_path: Path, monkeypatch, find: str, instead: str) -> None:
    """The init with one line of it changed, run in place of the real one."""
    source = X._NS_INIT.read_text(encoding="utf-8")
    assert source.count(find) == 1, find
    other = tmp_path / "altered_init.py"
    other.write_text(source.replace(find, instead), encoding="utf-8")
    monkeypatch.setattr(X, "_NS_INIT", other)


_PAIR = ("import socket\n"
         "socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)\n"
         "open('out/ran', 'w').close()\n")


@needs_filter
def test_a_machine_with_no_filter_is_not_reported_as_filtered(tmp_path,
                                                              monkeypatch):
    """research runs the tool and says why; high_assurance does not run it,
    and says of a tool that did not run that nothing confined it."""
    _altered(tmp_path, monkeypatch, "    machine = os.uname().machine\n",
             "    machine = 'riscv64'\n")
    r = _run(tmp_path, _PAIR, isolate=True, confine="high_assurance")
    assert r.outcome is Outcome.FAILED and "did not run" in r.reason
    assert "no call numbers are known here for riscv64" in r.reason
    assert r.isolation["calls"]["applied"] is None
    assert r.isolation["filesystem"]["applied"] is None
    assert not (tmp_path / "out" / "ran").exists()

    r = _run(tmp_path, _PAIR, isolate=True)
    assert r.outcome is Outcome.COMPLETED, r.stderr_excerpt
    assert (tmp_path / "out" / "ran").exists()
    assert r.isolation["calls"]["applied"] is None
    assert "riscv64" in r.isolation["calls"]["detail"]


@needs_filter
@pytest.mark.parametrize("find, instead, what", [
    ("_BOUNDED_FAMILIES = (_AF_INET,", "_BOUNDED_FAMILIES = (_AF_UNIX,",
     "a Unix socket"),
    ('(equal, _SOCK_STREAM, "allow", None)',
     '(equal, _SOCK_DGRAM, "allow", None)', "a pair of Unix datagram sockets"),
    ('"keyctl", "io_uring_setup")\n#:', '"io_uring_setup")\n#:',
     "the caller's session keyring"),
    ('"keyctl", "io_uring_setup")\n#:', '"keyctl")\n#:', "an io_uring"),
])
def test_a_filter_that_lets_one_through_is_not_reported_as_in_force(
        tmp_path, monkeypatch, find, instead, what):
    """What it would report is tried first, and each way that opens keeps a
    high-assurance tool from running."""
    _altered(tmp_path, monkeypatch, find, instead)
    r = _run(tmp_path, "open('out/ran', 'w').close()\n", isolate=True,
             confine="high_assurance")
    assert f"{what} could be had after the filter" in r.reason, r.reason
    assert not (tmp_path / "out" / "ran").exists()


def _answer(program: bytes, number: int, arch: int, *args: int) -> int:
    """What the kernel does with a call: ``program`` run on its record as
    seccomp runs it, without a kernel, so that the filter of a machine this
    is not can be asked."""
    padded = [a & 0xFFFFFFFFFFFFFFFF for a in (*args, *([0] * 6))][:6]
    data = struct.pack("=iIQ6Q", number if number < 1 << 31
                       else number - (1 << 32), arch, 0, *padded)
    at = held = 0
    for _ in range(len(program)):
        op, yes, no, operand = struct.unpack_from("=HBBI", program, 8 * at)
        at += 1
        if op == 0x20:
            held, = struct.unpack_from("=I", data, operand)
        elif op == 0x54:
            held &= operand
        elif op == 0x06:
            return operand
        else:
            at += yes if {0x15: held == operand, 0x35: held >= operand}[op] \
                else no
    raise AssertionError("the program does not end")


@pytest.mark.parametrize("machine, arch, socket_, pair, named, x32", [
    ("x86_64", 0xC000003E, 41, 53, (248, 249, 250, 425), True),
    ("aarch64", 0xC00000B7, 198, 199, (217, 218, 219, 425), False)])
def test_the_filter_answers_each_call_as_it_says(machine, arch, socket_, pair,
                                                 named, x32):
    """Of both machines, one of which this is not. The numbers are those of
    the kernel's own headers (asm/unistd_64.h, asm-generic/unistd.h)."""
    program = INIT._program(machine, 8)
    allow, refuse, kill = 0x7FFF0000, 0x00050000 | errno.EPERM, 0x80000000
    cloexec = 0o2000000 | 0o4000
    for family in range(50):
        assert _answer(program, socket_, arch, family, 1 | cloexec) == (
            allow if family in (2, 10, 16) else refuse), family
        for kind in range(1, 11):
            assert _answer(program, pair, arch, family, kind | cloexec) == (
                allow if family == 1 and kind in (1, 5) else refuse)
    refused = {number for number in range(600)
               if _answer(program, number, arch, 1, 2) != allow}
    assert refused == {socket_, pair, *named}
    assert _answer(program, socket_, arch ^ 1, 2, 1) == kill
    # What is above the low half of an int argument is not the kernel's to
    # read, so it is not the filter's either.
    assert _answer(program, socket_, arch, 1 | 1 << 32, 1) == refuse
    if x32:
        assert _answer(program, socket_ | 1 << 30, arch, 2, 1) == refuse


@pytest.mark.parametrize("machine, pointer", [("riscv64", 8), ("x86_64", 4),
                                              ("i686", 4)])
def test_there_is_no_filter_for_numbers_nobody_wrote_down(machine, pointer):
    with pytest.raises(INIT.ConfinementError, match="no call numbers"):
        INIT._program(machine, pointer)
