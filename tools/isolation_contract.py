#!/usr/bin/env python3
"""The deployment isolation contract (Assurance I), probed on this host.

    python tools/isolation_contract.py    # probe, print; exit 0 iff it holds

THE CONTRACT (``docs/security/isolation_contract.json``) names eight
dimensions. For each it says which mechanism this repository uses, and
whether that mechanism is enforced by the KERNEL, is an APPLICATION rule, or
is NOT_PROVIDED at all. What a dimension does not cover is stated beside it.
Nothing here relabels an application rule as kernel isolation.

THE PROBE runs, through the executor every governed tool goes through
(``execution.run_bounded``, ``confine="high_assurance"``), one small tool
per dimension, and observes what the tool could do. Where an observation
needs a control, the control is taken on the same host outside the tool,
so a DENIED means the boundary refused, not that nothing was there. A
tool that said nothing was refused nothing: each reading rests on what the
tool reported or on how it ended, and never on its silence.

WHAT A PASS MEANS. That on THIS host each dimension behaves as the contract
says. Run on a CI runner or a laptop, it says what that host does and
nothing about a deployment. A deployment runs it under its own identity, and
that attestation -- not this script's exit status anywhere else -- is what a
readiness row counts (RUN-3). CI containment is not production attestation.
"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate.execution import (  # noqa: E402
    Limits, Outcome, namespace_isolation, run_bounded,
)
from agent_substrate.tools import Determinism, Field_, ToolSpec  # noqa: E402

CONTRACT = ROOT / "docs" / "security" / "isolation_contract.json"
DIMENSIONS = ("filesystem", "network", "namespaces", "syscalls",
              "process_tree", "quotas", "credentials", "audit")
ENFORCEMENT = ("KERNEL", "APPLICATION", "NOT_PROVIDED")
#: How every probe runs: what a deployment relying on the boundary uses.
#: A control runs the same probes with the boundary off, to show each probe
#: can see its absence.
MODE: dict = {"confine": "high_assurance", "isolate": True}


def _limits(**over) -> Limits:
    return Limits(**{"wall_seconds": 20.0, **MODE, **over})


def _spec(scope=("out",), timeout=20.0) -> ToolSpec:
    return ToolSpec(tool_id="deployment.isolation_probe", version="1",
                    summary="isolation probe", inputs=(Field_("n", "int"),),
                    determinism=Determinism.BYTE_IDENTICAL,
                    writable_scope=scope, timeout_s=timeout)


def _run(work: Path, code: str, *args, limits: Limits | None = None,
         env: dict | None = None):
    (work / "out").mkdir(exist_ok=True)
    return run_bounded(
        [sys.executable, "-c", code, *args], spec=_spec(), cwd=work,
        limits=limits or _limits(),
        env=env if env is not None else {"PATH": "/usr/bin:/bin"})


def _json(r) -> dict:
    try:
        return json.loads(r.stdout_excerpt.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {}


# ------------------------------------------------------------- the probes

def probe_filesystem(work: Path) -> dict:
    sys.path.insert(0, str(ROOT / "tools"))
    import confinement_probe
    out = confinement_probe.probe(work, limits=_limits(wall_seconds=30.0))
    return {"observed": out["observed"], "confinement": out["confinement"],
            "holds": out["result"] == "PASS", "failures": out["failures"]}


_CONNECT = """\
import json, os, socket, sys
os.chdir(sys.argv[2])
def reach(family, kind, address):
    try:
        with socket.socket(family, kind) as s:
            s.settimeout(3)
            s.connect(address)
        return "CONNECTED"
    except OSError as exc:
        return type(exc).__name__
print(json.dumps({
    "loopback": reach(socket.AF_INET, socket.SOCK_STREAM,
                      ("127.0.0.1", int(sys.argv[1]))),
    "unix_stream": reach(socket.AF_UNIX, socket.SOCK_STREAM, "stream"),
    "unix_datagram": reach(socket.AF_UNIX, socket.SOCK_DGRAM, "datagram")}))
"""


def _outside(code: str, *args) -> dict:
    """The control: the same step made by a process nothing confines."""
    r = subprocess.run([sys.executable, "-c", code, *args], text=True,
                       capture_output=True, timeout=30)
    try:
        return json.loads(r.stdout)
    except ValueError:
        return {}


def probe_network(work: Path) -> dict:
    """Three listeners of the host's: one on its loopback, and two on sockets
    that are files, which no network namespace holds (AUD-252)."""
    host = Path(tempfile.mkdtemp(prefix="isolation-host-"))
    kinds = {"stream": socket.SOCK_STREAM, "datagram": socket.SOCK_DGRAM}
    listeners = [socket.socket(),
                 *(socket.socket(socket.AF_UNIX, k) for k in kinds.values())]
    # bound by way of the directory's descriptor: a socket's name has room
    # for 107 characters, and a temporary directory's may have more
    at = os.open(host, os.O_RDONLY | os.O_DIRECTORY)
    try:
        listeners[0].bind(("127.0.0.1", 0))
        for name, s in zip(kinds, listeners[1:], strict=True):
            s.bind(f"/proc/self/fd/{at}/{name}")
        for s in listeners[:2]:
            s.listen(2)
        args = (str(listeners[0].getsockname()[1]), str(host))
        control = _outside(_CONNECT, *args)
        r = _run(work, _CONNECT, *args)
    finally:
        os.close(at)
        for s in listeners:
            s.close()
        shutil.rmtree(host, ignore_errors=True)
    seen = _json(r)
    return {"observed": {"from_the_host": control, "from_the_tool": seen},
            "holds": r.outcome is Outcome.COMPLETED
            and set(control.values()) == {"CONNECTED"}
            and set(seen) == set(control)
            and "CONNECTED" not in seen.values()}


_NAMESPACES = """\
import ctypes, json, os, sys
libc = ctypes.CDLL(None)
libc.shmat.restype = ctypes.c_void_p
at = libc.shmat(int(sys.argv[1]), None, 0o10000)
mine = {n: os.readlink(f"/proc/self/ns/{n}")
        for n in ("user", "pid", "net", "ipc", "mnt")}
print(json.dumps({**mine, "memory": "NOT FOUND" if at in
                  (None, ctypes.c_void_p(-1).value)
                  else ctypes.string_at(at, 4).decode()}))
"""


def probe_namespaces(work: Path) -> dict:
    """The namespaces a tool is in beside this process's own, and one thing
    an IPC namespace holds: shared memory of the host's (AUD-254)."""
    libc = ctypes.CDLL(None)
    libc.shmat.restype = ctypes.c_void_p
    ipc_private, ipc_creat, ipc_rmid = 0, 0o1000, 0
    segment = libc.shmget(ipc_private, ctypes.c_size_t(4096),
                          ipc_creat | 0o600)
    try:
        if segment >= 0:
            ctypes.memmove(libc.shmat(segment, None, 0), b"host", 4)
        control = _outside(_NAMESPACES, str(segment))
        theirs = _json(_run(work, _NAMESPACES, str(segment)))
    finally:
        if segment >= 0:
            libc.shmctl(segment, ipc_rmid, None)
    mine, read = {**control}, control.pop("memory", None)
    own = sorted(n for n in control
                 if theirs.get(n) and theirs[n] != mine[n])
    return {"observed": {"own_namespaces": own,
                         "shared_with_host": sorted(set(control) - set(own)),
                         "host_memory_from_host": read,
                         "host_memory_from_tool": theirs.get("memory")},
            "holds": own == ["ipc", "net", "pid", "user"]
            and theirs["memory"] == "NOT FOUND"}


_FILTER = """\
import errno, json, socket
def pair(kind):
    try:
        for s in socket.socketpair(socket.AF_UNIX, kind):
            s.close()
        return "MADE"
    except OSError as exc:
        return errno.errorcode.get(exc.errno)
line = [x for x in open("/proc/self/status") if x.startswith("Seccomp:")]
print(json.dumps({"seccomp_mode": line[0].split()[1] if line else None,
                  "datagram_pair": pair(socket.SOCK_DGRAM),
                  "stream_pair": pair(socket.SOCK_STREAM)}))
"""


def probe_syscalls(work: Path) -> dict:
    """The contract says which calls are refused and that the others are not.
    A host may run this probe under a filter of its own, so the mode alone
    shows nothing: a call the filter refuses is made, inside and outside,
    and one beside it that it allows."""
    control = _outside(_FILTER)
    seen = _json(_run(work, _FILTER))
    return {"observed": {"from_the_host": control, "from_the_tool": seen},
            "holds": control.get("datagram_pair") == "MADE"
            and seen == {"seccomp_mode": "2", "datagram_pair": "EPERM",
                         "stream_pair": "MADE"}}


# The grandchild beats until ``out/stop`` appears or its own bound (argv[1]
# seconds) passes, whichever is first. Where the boundary holds, neither is
# reached: the namespace takes it down with the tool.
_TREE = """\
import subprocess, sys, time
subprocess.Popen([sys.executable, "-c",
                  "import sys, time, pathlib\\n"
                  "p = pathlib.Path('out/beat')\\n"
                  "stop = pathlib.Path('out/stop')\\n"
                  "end = time.monotonic() + float(sys.argv[1])\\n"
                  "while not stop.exists() and time.monotonic() < end:\\n"
                  "    p.write_text(str(time.time())); time.sleep(0.1)",
                  sys.argv[1]],
                 start_new_session=True)
time.sleep(60)
"""

#: How long an escaped grandchild beats if nothing tells it to stop. Well
#: past the probe's reading (about three seconds), so the verdict does not
#: move; it ends the grandchild of a probe stopped before writing
#: ``out/stop`` (AUD-016).
ESCAPEE_SECONDS = 30.0


def probe_process_tree(work: Path) -> dict:
    """A grandchild in a session of its own, outliving a tool that times
    out, must die with it.

    Where it does not (the control, or a host where the boundary is gone),
    the reading is taken first and the grandchild is then told to stop:
    before AUD-016 it beat on after the probe, until its directory was
    deleted."""
    try:
        r = _run(work, _TREE, str(ESCAPEE_SECONDS),
                 limits=_limits(wall_seconds=2.0))
        beat = work / "out" / "beat"
        first = beat.stat().st_mtime if beat.exists() else None
        time.sleep(1.0)
        after = beat.stat().st_mtime if beat.exists() else None
    finally:
        (work / "out").mkdir(parents=True, exist_ok=True)
        (work / "out" / "stop").write_text("")
    return {"observed": {"outcome": r.outcome.value,
                         "grandchild_started": first is not None,
                         "grandchild_alive_after": after != first},
            "holds": r.outcome is Outcome.TIMED_OUT and first is not None
            and after == first}


_CPU = "while True: pass\n"
_MEMORY = """\
import json
try:
    b = bytearray(1 << 30)
    print(json.dumps({"allocated": len(b)}))
except MemoryError:
    print(json.dumps({"allocated": "MemoryError"}))
"""
_DISK = """\
import json
try:
    with open("out/big", "wb") as f:
        f.write(b"x" * (1 << 21))
    print(json.dumps({"wrote": "ALL"}))
except OSError as exc:
    print(json.dumps({"wrote": type(exc).__name__}))
"""


def probe_quotas(work: Path) -> dict:
    # the CPU limit, not the wall bound, must end it: a wall bound twenty
    # times the CPU limit leaves no doubt which one did
    started = time.monotonic()
    cpu = _run(work, _CPU, limits=_limits(cpu_seconds=1, wall_seconds=20.0))
    cpu_ended_after = time.monotonic() - started
    mem = _json(_run(work, _MEMORY, limits=_limits(
        address_space_bytes=1 << 29)))
    disk = _run(work, _DISK, limits=_limits(output_bytes=1 << 20))
    wrote = _json(disk).get("wrote")
    size = (work / "out" / "big").stat().st_size \
        if (work / "out" / "big").exists() else 0
    gpus = sorted(p.name for p in Path("/dev").glob("nvidia*"))
    observed = {"cpu_bound_run": cpu.outcome.value,
                "cpu_bound_run_ended_by_signal": cpu.signal_number,
                "cpu_bound_run_ended_within_s": round(cpu_ended_after, 1),
                "allocation_past_address_space": mem.get("allocated"),
                "write_past_size_limit": wrote,
                "file_past_size_limit_bytes": size,
                "disk_run": disk.outcome.value,
                "gpu_devices": gpus}
    # past its CPU bound the kernel kills it; a run that failed by itself
    # was stopped by nothing
    holds = (cpu.outcome is Outcome.FAILED and cpu_ended_after < 10.0
             and cpu.signal_number in (signal.SIGKILL, signal.SIGXCPU)
             and mem.get("allocated") == "MemoryError"
             and wrote == "OSError" and size == 1 << 20)
    return {"observed": observed, "holds": holds}


_ENV_AND_FILES = """\
import ctypes, json, os, sys
try:
    open(sys.argv[1]).read()
    secret_file = "OPENED"
except PermissionError:
    secret_file = "DENIED"
except OSError as exc:
    secret_file = type(exc).__name__
keyctl, read, key = int(sys.argv[2]), 11, int(sys.argv[3])
held = ctypes.create_string_buffer(64)
got = ctypes.CDLL(None).syscall(keyctl, read, key, held, ctypes.c_size_t(64))
print(json.dumps({"env": sorted(os.environ), "secret_file": secret_file,
                  "key": held.value.decode() if got > 0 else "DENIED"}))
"""

#: add_key and keyctl by machine; the C library has no function for either.
_KEY_CALLS = {"x86_64": (248, 250), "aarch64": (217, 219)}


def probe_credentials(work: Path) -> dict:
    """A variable, a file and a key of this process's: its environment, a
    directory no tool is granted, and the kernel keyring that a child
    inherits from it (AUD-253)."""
    vault = Path(tempfile.mkdtemp(prefix="isolation-vault-"))
    add_key, keyctl = _KEY_CALLS.get(os.uname().machine, (-1, -1))
    libc, session, invalidate = ctypes.CDLL(None), -3, 21
    value = b"not-a-real-credential"
    key = libc.syscall(add_key, b"user", f"isolation-{vault.name}".encode(),
                       value, ctypes.c_size_t(len(value)), session)
    try:
        secret = vault / "token"
        secret.write_text(value.decode() + "\n")
        os.environ["QT_ISOLATION_PROBE_TOKEN"] = value.decode()
        args = (str(secret), str(keyctl), str(key))
        control = _outside(_ENV_AND_FILES, *args)
        seen = _json(_run(work, _ENV_AND_FILES, *args))
    finally:
        os.environ.pop("QT_ISOLATION_PROBE_TOKEN", None)
        libc.syscall(keyctl, invalidate, key)
        for p in vault.iterdir():
            p.unlink()
        vault.rmdir()
    env = seen.get("env") or []
    return {"observed": {"environment": env,
                         "credential_file": seen.get("secret_file"),
                         "key_from_host": control.get("key"),
                         "key_from_tool": seen.get("key")},
            "holds": "QT_ISOLATION_PROBE_TOKEN" not in env
            and seen.get("secret_file") == "DENIED"
            and seen.get("key") == "DENIED"}


def probe_audit(work: Path) -> dict:
    r = _run(work, "print('{}')")
    iso = r.isolation
    fs, calls = iso.get("filesystem", {}), iso.get("calls", {})
    return {"observed": {"namespaces_recorded": iso.get("namespaces"),
                         "confinement_recorded": fs.get("applied"),
                         "filter_recorded": calls.get("applied"),
                         "mode_recorded": fs.get("mode")},
            "holds": bool(iso.get("namespaces")) and
            str(fs.get("applied") or "").startswith("landlock")
            and str(calls.get("applied") or "").startswith("seccomp")
            and fs.get("mode") == MODE["confine"]}


PROBES = {"filesystem": probe_filesystem, "network": probe_network,
          "namespaces": probe_namespaces, "syscalls": probe_syscalls,
          "process_tree": probe_process_tree, "quotas": probe_quotas,
          "credentials": probe_credentials, "audit": probe_audit}


def host() -> dict:
    prefix, rec = namespace_isolation()
    return {"kernel": os.uname().release, "machine": os.uname().machine,
            "namespaces": rec, "python": sys.version.split()[0]}


def run() -> dict:
    """Every dimension probed on this host, beside what the contract says."""
    contract = {d["id"]: d for d in
                json.loads(CONTRACT.read_text(encoding="utf-8"))["dimensions"]}
    out: dict = {"host": host(), "dimensions": {}}
    for name in DIMENSIONS:
        with tempfile.TemporaryDirectory(prefix=f"isolation-{name}-") as d:
            got = PROBES[name](Path(d))
        out["dimensions"][name] = {
            "enforcement": contract[name]["enforcement"], **got}
    out["holds"] = all(d["holds"] for d in out["dimensions"].values())
    return out


def main(argv=None) -> int:
    out = run()
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0 if out["holds"] else 1


if __name__ == "__main__":
    sys.exit(main())
