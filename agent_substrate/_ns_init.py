"""PID 1 of a tool's namespaces: run the tool, say how it ended, and take
every process it left behind down with it (D-2026-149).

Started by :func:`agent_substrate.execution.run_bounded` as

    unshare --user --map-root-user --pid --fork --kill-child --net --ipc -- \\
        python -I -S _ns_init.py STATUS_FD [--confine MODE POLICY] -- TOOL...

WHY A SHIM. The first process in a PID namespace is its init. The kernel
does not deliver to an init a signal it has no handler for, so a tool
running as PID 1 would survive its own SIGTERM, and a tool killed by a
signal would be reported as an exit. This process is that init, so the
tool runs as an ordinary process with ordinary signal semantics.

WHAT IT GUARANTEES. When this process exits, the kernel kills every other
process in the namespace. That includes a grandchild that called setsid()
to leave the process group the executor signals; such a grandchild
outlived the timeout before (finding R-1). Orphans in the namespace are
reparented here and reaped.

HOW IT REPORTS. The tool's wait status is written to STATUS_FD as
``exit N`` or ``signal N``, because an init cannot re-raise a signal on
itself. The executor reads it, so a signal death is still a signal death.

WHAT IT CONFINES (D-2026-157). With ``--confine MODE POLICY`` the forked
child restricts itself with Landlock before it executes the tool, so the
tool and everything it starts can open only what POLICY grants, and proves
it by failing to open, and to truncate, a probe path the policy does not
grant. Then it has the kernel refuse the calls by which a tool would leave
that neither a namespace nor Landlock bounds (AUD-252), and proves that by
making each. It reports ``confined ...`` and ``filtered ...`` first. If one of
them cannot be put in force, MODE decides: ``research`` reports ``unconfined
REASON`` or ``unfiltered REASON`` and runs the tool, so the record says so;
``high_assurance`` reports ``refused REASON`` and does not run it. So with a
kernel whose Landlock does not reach truncation: ``research`` reports ``gap
REASON`` after ``confined ...``, and ``high_assurance`` refuses.

Standard library only, started with -I -S: nothing on the host's path or
in the tool's environment decides how this runs.
"""
import errno
import json
import os
import signal
import struct
import sys

_FORWARDED = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
_MODES = ("research", "high_assurance")

# ---- filesystem confinement (D-2026-157, finding R-3) ----------------------
#
# Landlock, through the three system calls it is, from the standard library:
# this process runs with -I -S and imports nothing it was not built with. The
# numbers are the generic syscall numbers, shared by every architecture since
# Landlock was added (5.13). The ruleset is applied HERE, after the
# namespaces exist and before the tool is forked, so the tool and everything
# it starts -- a grandchild that calls setsid() included -- inherit it and
# cannot shed it.
_SYS_LANDLOCK_CREATE_RULESET = 444
_SYS_LANDLOCK_ADD_RULE = 445
_SYS_LANDLOCK_RESTRICT_SELF = 446
_LANDLOCK_CREATE_RULESET_VERSION = 1
_LANDLOCK_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38

_EXECUTE, _WRITE_FILE, _READ_FILE, _READ_DIR = 1, 2, 4, 8
_TRUNCATE, _IOCTL_DEV = 1 << 14, 1 << 15
#: Landlock ABI version -> how many access bits it handles.
_ABI_ACCESS_BITS = {1: 13, 2: 14, 3: 15, 4: 15, 5: 16}
#: The rights a rule on a FILE may carry; the rest only make sense beneath a
#: directory, and the kernel refuses them on a file.
_FILE_RIGHTS = _EXECUTE | _WRITE_FILE | _READ_FILE | _TRUNCATE | _IOCTL_DEV
_READ_RIGHTS = _EXECUTE | _READ_FILE | _READ_DIR
_LIST_RIGHTS = _READ_DIR


class ConfinementError(Exception):
    """Confinement was asked for and is not in force."""


def _landlock(policy: dict) -> tuple:
    """Restrict this process and its descendants to ``policy``, then prove
    it: a path the policy does not grant must be refused to open, and to
    truncate.

    ``policy`` is ``{"read": [...], "list": [...], "write": [...],
    "probe": path}``. Returns what is in force and what it was seen to leave
    open, which is ``""`` where the kernel refused both; or raises
    :class:`ConfinementError` -- and the caller then does not run the tool.
    """
    import ctypes
    import stat

    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long

    def fail(what: str):
        err = ctypes.get_errno()
        raise ConfinementError(f"{what}: {os.strerror(err) if err else '?'}")

    abi = libc.syscall(_SYS_LANDLOCK_CREATE_RULESET, None, ctypes.c_size_t(0),
                       ctypes.c_uint32(_LANDLOCK_CREATE_RULESET_VERSION))
    if abi < 1:
        fail("Landlock is not available")
    handled = (1 << _ABI_ACCESS_BITS.get(abi, 16)) - 1
    attr = ctypes.create_string_buffer(struct.pack("=Q", handled), 8)
    ruleset = libc.syscall(_SYS_LANDLOCK_CREATE_RULESET, attr,
                           ctypes.c_size_t(8), ctypes.c_uint32(0))
    if ruleset < 0:
        fail("cannot create a Landlock ruleset")
    try:
        grants = ([(p, _READ_RIGHTS) for p in policy.get("read", ())]
                  + [(p, _LIST_RIGHTS) for p in policy.get("list", ())]
                  + [(p, handled) for p in policy.get("write", ())])
        for path, rights in grants:
            try:
                fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except FileNotFoundError:
                continue          # a path that is not there grants nothing
            try:
                allowed = rights & handled
                if not stat.S_ISDIR(os.fstat(fd).st_mode):
                    allowed &= _FILE_RIGHTS
                rule = ctypes.create_string_buffer(
                    struct.pack("=Qi", allowed, fd), 12)
                if libc.syscall(_SYS_LANDLOCK_ADD_RULE, ctypes.c_int(ruleset),
                                ctypes.c_int(_LANDLOCK_RULE_PATH_BENEATH),
                                rule, ctypes.c_uint32(0)) != 0:
                    fail(f"cannot grant {path}")
            finally:
                os.close(fd)
        if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            fail("cannot set no_new_privs")
        if libc.syscall(_SYS_LANDLOCK_RESTRICT_SELF, ctypes.c_int(ruleset),
                        ctypes.c_uint32(0)) != 0:
            fail("cannot restrict this process")
    finally:
        os.close(ruleset)
    # THE PROOF. A restriction that reports success is a claim; an open the
    # kernel refuses is an observation. A probe that opens means the policy
    # granted it, or nothing was restricted -- either way the record would
    # say "confined" of a tool that is not, so the tool does not run.
    probe = policy.get("probe")
    if not probe:
        raise ConfinementError("no probe path: confinement cannot be shown")
    try:
        fd = os.open(probe, os.O_RDONLY | os.O_CLOEXEC)
    except PermissionError:
        pass
    except OSError as exc:
        raise ConfinementError(f"the probe could not be tried: {exc}")
    else:
        os.close(fd)
        raise ConfinementError(
            f"{probe} was readable after restriction: the confinement this "
            "run would report is not in force")
    # AND A TRUNCATION, WHICH OPENS NOTHING. truncate(2) takes a path, and
    # Landlock handles it only since ABI 3 (Linux 6.2): before, a tool whose
    # every open outside its scope was refused could still empty the file
    # (AUD-215). Cut to the length it has, the probe keeps its bytes
    # whatever the kernel answers.
    try:
        os.truncate(probe, os.stat(probe).st_size)
    except PermissionError:
        return f"landlock abi {abi}", ""
    except OSError as exc:
        raise ConfinementError(f"the probe could not be tried: {exc}")
    return f"landlock abi {abi}", (
        "a file outside the policy can be truncated by its path, which "
        "Landlock restricts only since ABI 3 (Linux 6.2)")


# ---- the calls neither a namespace nor Landlock bounds (AUD-252, AUD-253) ---
#
# A network namespace bounds the sockets of a network, and Landlock what is
# opened by its name. Between them a confined tool had three ways left to what
# is outside it. It connected to a Unix socket of the host that is a file: no
# namespace holds one, and Landlock restricts who may open a file, not who may
# connect to it. Behind such sockets are a container engine, a session bus, an
# agent that signs with the caller's keys. It could make a socket of a family
# no network namespace divides, vsock for one. And it read what was in the
# kernel keyring of whoever started it, which a child inherits as it inherits
# an environment. A seccomp filter refuses the calls that do this. It is put
# in force after Landlock, in the same child, and like it cannot be shed.
#
# A NARROW FILTER, AND NOT A SANDBOX OF ITS OWN. It names what it refuses and
# allows every other call. It does not make the kernel's surface smaller.
#
# seccomp reads the numbers a call is made with and never what they point to,
# so it cannot tell one address from another. That is why the SOCKET is
# refused and not the connection, and why a pair of datagram sockets is: each
# end of one still sends to any address, where a stream's is connected for
# good. io_uring makes sockets and connections by itself, where no filter sees
# them, so a ring is refused.
_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER = 22, 2
_AF_UNIX, _AF_INET, _AF_INET6, _AF_NETLINK = 1, 2, 10, 16
_SOCK_STREAM, _SOCK_DGRAM, _SOCK_SEQPACKET = 1, 2, 5
#: The families whose sockets a network namespace bounds. Netlink is what the
#: resolver and ``if_nameindex`` ask the kernel by.
_BOUNDED_FAMILIES = (_AF_INET, _AF_INET6, _AF_NETLINK)
#: Machine and pointer size -> the architecture a call is recorded under
#: (AUDIT_ARCH_*), and the numbers of the calls named here.
_CALLS = {
    ("x86_64", 8): (0xC000003E, {
        "socket": 41, "socketpair": 53, "add_key": 248, "request_key": 249,
        "keyctl": 250, "io_uring_setup": 425}),
    ("aarch64", 8): (0xC00000B7, {
        "socket": 198, "socketpair": 199, "add_key": 217, "request_key": 218,
        "keyctl": 219, "io_uring_setup": 425}),
}
_REFUSED = ("add_key", "request_key", "keyctl", "io_uring_setup")
#: From here up are x86_64's x32 numbers: the same calls by other numbers,
#: under the same architecture. No other call has a number so high.
_X32 = 0x40000000


def _program(machine: str, pointer: int) -> bytes:
    """The filter for one architecture, as the kernel reads it: one
    ``struct sock_filter`` after another, jumps counted forward."""
    try:
        arch, call = _CALLS[machine, pointer]
    except KeyError:
        raise ConfinementError(
            f"no call numbers are known here for {machine} with "
            f"{pointer * 8}-bit pointers, so no filter can be built") from None
    load, equal, least, mask, end = 0x20, 0x15, 0x35, 0x54, 0x06
    number, architecture, first, second = 0, 4, 16, 24
    kill, refuse, allow = 0x80000000, 0x00050000 | errno.EPERM, 0x7FFF0000
    # (operation, operand, where to go if so, where if not); None: the next
    steps: list = [
        (load, architecture), (equal, arch, None, "kill"),
        (load, number), (least, _X32, "refuse", None),
        (equal, call["socket"], "socket", None),
        (equal, call["socketpair"], "pair", None),
        *((equal, call[name], "refuse", None) for name in _REFUSED),
        (end, allow),
        "socket", (load, first),
        *((equal, family, "allow", None) for family in _BOUNDED_FAMILIES),
        (end, refuse),
        "pair", (load, first), (equal, _AF_UNIX, None, "refuse"),
        # the low four bits are the type; the rest are SOCK_CLOEXEC and
        # SOCK_NONBLOCK
        (load, second), (mask, 0xF),
        (equal, _SOCK_STREAM, "allow", None),
        (equal, _SOCK_SEQPACKET, "allow", "refuse"),
        "refuse", (end, refuse), "allow", (end, allow), "kill", (end, kill)]
    at: dict = {}
    code: list = []
    for step in steps:
        if isinstance(step, str):
            at[step] = len(code)
        else:
            code.append(step)
    out = b""
    for here, (op, operand, *jumps) in enumerate(code):
        yes, no = (0 if j is None else at[j] - here - 1
                   for j in (jumps or (None, None)))
        out += struct.pack("=HBBI", op, yes, no, operand)
    return out


def _filter_calls() -> tuple:
    """Have the kernel refuse those calls to this process and its
    descendants, then make each and see it refused. Returns what is in force,
    and ``""`` for what is left open; or raises :class:`ConfinementError`."""
    import ctypes

    machine = os.uname().machine
    program = _program(machine, struct.calcsize("P"))
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    held = ctypes.create_string_buffer(program, len(program))
    prog = ctypes.create_string_buffer(struct.pack(
        "@HP", len(program) // 8, ctypes.addressof(held)))
    for what, args in (
            ("set no_new_privs", (_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)),
            ("install a seccomp filter",
             (_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, prog, 0, 0))):
        if libc.prctl(*args) != 0:
            raise ConfinementError(
                f"cannot {what}: {os.strerror(ctypes.get_errno())}")
    # THE PROOF, as for Landlock: each way out is tried, and refused by this
    # filter's own answer. The C library knows the numbers of its own calls,
    # so the two sockets do not rest on the table above.
    pair, ring = (ctypes.c_int * 2)(), ctypes.create_string_buffer(120)
    number = _CALLS[machine, struct.calcsize("P")][1]
    session = -3                                # KEY_SPEC_SESSION_KEYRING
    for what, tried in (
            ("a Unix socket",
             lambda: libc.socket(_AF_UNIX, _SOCK_STREAM, 0)),
            ("a pair of Unix datagram sockets",
             lambda: libc.socketpair(_AF_UNIX, _SOCK_DGRAM, 0, pair)),
            ("the caller's session keyring",
             lambda: libc.syscall(number["keyctl"], 0, session, 0)),
            ("an io_uring", lambda: libc.syscall(
                number["io_uring_setup"], 1, ring))):
        ctypes.set_errno(0)
        if tried() != -1 or ctypes.get_errno() != errno.EPERM:
            raise ConfinementError(
                f"{what} could be had after the filter was installed: what "
                "this run would report is not in force")
    return f"seccomp on {machine}", ""


def _report(fd: int, line: str) -> None:
    os.write(fd, (" ".join(line.split()) + "\n").encode())


def main(argv: list) -> int:
    confine = None
    if len(argv) >= 7 and argv[2] == "--confine" and argv[5] == "--":
        confine, rest = (argv[3], argv[4]), argv[6:]
    elif len(argv) >= 4 and argv[2] == "--":
        rest = argv[3:]
    else:
        rest = []
    if not rest or (confine is not None and confine[0] not in _MODES):
        os.write(2, b"usage: _ns_init.py STATUS_FD "
                    b"[--confine research|high_assurance POLICY] -- ARGV...\n")
        return 2
    status_fd = int(argv[1])
    tool = rest
    os.set_inheritable(status_fd, False)
    pid = os.fork()
    if pid == 0:
        for s in _FORWARDED:
            signal.signal(s, signal.SIG_DFL)
        if confine is not None:
            # IN THE CHILD, before exec: the tool keeps this process id, so
            # the policy's "/proc/self" names the tool's own process and no
            # other. Reported on the status descriptor, which exec closes,
            # and only once all of it is in force: what a tool that did not
            # run was confined by is nothing.
            mode, policy = confine
            said = []
            for word, put in (
                    ("confined", lambda: _landlock(json.loads(policy))),
                    ("filtered", _filter_calls)):
                try:
                    applied, gap = put()
                    if gap and mode == "high_assurance":
                        raise ConfinementError(gap)
                    said += [f"{word} {applied}"] + [f"gap {gap}"] * bool(gap)
                except (ConfinementError, ValueError) as exc:
                    if mode == "high_assurance":
                        _report(status_fd, f"refused {exc}")
                        os._exit(126)
                    said.append(f"un{word} {exc}")
            for line in said:
                _report(status_fd, line)
        try:
            os.execvp(tool[0], tool)
        except OSError as exc:
            os.write(2, f"cannot execute {tool[0]}: {exc}\n".encode())
        os._exit(127)

    def forward(signum, _frame):
        try:
            os.kill(pid, signum)
        except ProcessLookupError:
            pass

    for s in _FORWARDED:
        signal.signal(s, forward)
    status = 0
    while True:
        try:
            done, st = os.waitpid(-1, 0)    # an init reaps every orphan
        except ChildProcessError:
            break
        if done == pid:
            status = st
            break
    if os.WIFSIGNALED(status):
        num = os.WTERMSIG(status)
        os.write(status_fd, f"signal {num}\n".encode())
        return 128 + num
    code = os.WEXITSTATUS(status)
    os.write(status_fd, f"exit {code}\n".encode())
    return code


if __name__ == "__main__":
    os._exit(main(sys.argv))
