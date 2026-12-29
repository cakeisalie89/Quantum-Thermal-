"""Whether a process that held something is still there.

WHY THIS EXISTS

A lease expires in SEQUENCE NUMBERS, which is what makes the queue
reproducible: replay the log and every deadline falls in the same place.
It has one consequence that only shows up after a crash. The thing that
advances the sequence is the log, the thing that writes the log is the
supervisor, and the supervisor is the thing that died -- so a lease held
by a dead process never lapses, and recovery can never fire.

Wall-clock expiry would fix that and break replay. The alternative is
EVIDENCE: ask the operating system whether the process that holds the
lease still exists. When the answer is a confident no, a recovering
supervisor may reclaim the work and say why. When the answer is anything
else, it may not.

A PID IS NOT AN IDENTITY

Pids are reused, and a reused pid is a different program wearing a dead
one's name. Five facts together are an identity strong enough to act on,
and each is cheap:

  boot id       from /proc/sys/kernel/random/boot_id. A machine that
                rebooted has a new one, so every pid recorded before the
                reboot is known-stale without inspecting anything.
  start ticks   field 22 of /proc/<pid>/stat, the process's start time in
                clock ticks since boot. Reuse gives a DIFFERENT start
                time, which is what distinguishes "still running" from
                "somebody else is now that number".
  pid           the number itself, which is only meaningful with the two
                above.
  machine id    from /etc/machine-id. A boot id other than ours is either a
                later boot of THIS machine -- its earlier processes are all
                gone -- or another machine, whose processes nothing here
                can see. Only the machine id tells the two apart (AUD-030).
  namespace     from /proc/self/ns/pid. Two containers of one machine have
                one boot id and each its own process numbers. A supervisor
                in one did not find the other's number among its own
                processes, took that for its end, and gave a task whose
                worker was running to a second one (AUD-303). A number of
                another namespace says nothing here.

WHAT CAN BE ASKED FROM ANY NAMESPACE

A lock. A supervisor holds one byte of the log's lock file while it lives
(:func:`presence`), and its lease names the byte. Whoever can open that file
on this machine can ask whether the byte is held, and the kernel lets go of
it when the supervisor ends, however it ends.

THREE ANSWERS, NOT TWO

``liveness`` returns ALIVE, GONE or UNKNOWN, and UNKNOWN is load-bearing:
a record from another host, or from a kernel that does not publish this,
is not evidence that the holder is dead. Treating "I cannot tell" as
"it is gone" is how two workers end up running one task, which is the
exact failure a lease exists to prevent.
"""
from __future__ import annotations

import os
import secrets
import struct
import sys
import threading
from dataclasses import dataclass

try:
    import fcntl
except ImportError:                 # pragma: no cover - non-POSIX platforms
    fcntl = None                    # type: ignore[assignment]

#: The process is running and is the same one that was recorded.
ALIVE = "ALIVE"
#: The process that was recorded no longer exists. Safe to reclaim from.
GONE = "GONE"
#: Not answerable here: another host, another boot, or no /proc.
UNKNOWN = "UNKNOWN"

_BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"
_PID_NAMESPACE_PATH = "/proc/self/ns/pid"
_MACHINE_ID_PATHS = ("/etc/machine-id", "/var/lib/dbus/machine-id")


def boot_id() -> str:
    """This boot's identifier, or '' when the platform does not offer one.

    Empty rather than a guess: a synthesised value would compare unequal
    across processes on the SAME boot, which would make every record look
    stale and turn every recovery into a reclaim.
    """
    try:
        with open(_BOOT_ID_PATH, encoding="ascii") as fh:
            return fh.read().strip()
    except OSError:                                  # pragma: no cover
        return ""


def machine_id() -> str:
    """This machine's identifier, or '' when the platform offers none.

    What tells a reboot of THIS machine from another machine: both report a
    boot id other than ours, and only the first proves a process gone. Empty
    rather than invented, as :func:`boot_id` is.
    """
    for path in _MACHINE_ID_PATHS:
        try:
            with open(path, encoding="ascii") as fh:
                found = fh.read().strip()
        except (OSError, UnicodeDecodeError):
            continue
        if found:
            return found
    return ""


def pid_namespace() -> str:
    """The namespace this process's numbers belong to, or '' when the
    platform names none. Empty rather than invented, as :func:`boot_id`."""
    try:
        return os.readlink(_PID_NAMESPACE_PATH)
    except OSError:
        return ""


@dataclass(frozen=True)
class Presence:
    """One byte of one file, held by a process for as long as it lives. The
    file is named as the kernel names it: another one put in its place holds
    nobody's bytes, and says nothing of who held one in the first."""

    device: int
    inode: int
    byte: int

    def to_record(self) -> dict:
        return {"device": self.device, "inode": self.inode,
                "byte": self.byte}

    @classmethod
    def from_record(cls, raw: object) -> "Presence | None":
        if not isinstance(raw, dict):
            return None
        said = [v for v in map(raw.get, ("device", "inode", "byte"))
                if isinstance(v, int) and not isinstance(v, bool)
                and 0 <= v < 1 << 63]
        return cls(*said) if len(said) == 3 else None


#: The bytes held lie past anything a lock file has in it, which is nothing.
_FIRST_BYTE = 1 << 40
#: ``struct flock`` where a file offset has eight bytes: type, whence, start,
#: length, pid.
_FLOCK = struct.Struct("hhqqi4x")
#: Linux's numbers for asking after a lock that is an open file's and for
#: taking one (``F_OFD_GETLK`` and ``F_OFD_SETLK``), the same on each of its
#: architectures. ``fcntl`` is not asked for them: an interpreter built
#: against a C library older than they are has no names for them, on a kernel
#: that has the locks, and a worker it ran held nothing (AUD-337).
_GETLK, _SETLK = 36, 37


class _Held:
    """The bytes this process holds, by the file each is of."""

    def __init__(self) -> None:
        self.files: dict = {}       # (device, inode) -> (fd, Presence)
        self.guard = threading.Lock()


_held = _Held()


def _forget_in_child() -> None:
    """A forked child holds no byte of its own, and lets go of its copy of
    its parent's: the parent still has it."""
    _held.guard = threading.Lock()
    for fd, _ in _held.files.values():
        os.close(fd)
    _held.files.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forget_in_child)


def _ask(fd: int, command: int, byte: int) -> int:
    """The lock ``command`` at ``byte`` of ``fd``, exclusive: the type of the
    lock that answers. The lock is the open file's and not the process's: a
    process's own lock ends when it closes any descriptor of the file, as
    the log's writer does after every append."""
    want = _FLOCK.pack(fcntl.F_WRLCK, os.SEEK_SET, byte, 1, 0)
    return _FLOCK.unpack(fcntl.fcntl(fd, command, want))[0]


def presence(lock_path) -> Presence | None:
    """Hold a byte of ``lock_path`` until this process ends, and say which.

    One for each file, however often it is asked for. None where the platform
    has no such lock or the file cannot be opened: the lease then names no
    byte, and from another namespace nobody can tell what became of its
    holder."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return None
    st = os.fstat(fd)
    key = (st.st_dev, st.st_ino)
    with _held.guard:
        if key not in _held.files:
            for _ in range(16):
                byte = _FIRST_BYTE + secrets.randbelow(_FIRST_BYTE)
                try:
                    _ask(fd, _SETLK, byte)
                except OSError:
                    continue
                _held.files[key] = (fd, Presence(*key, byte))
                return _held.files[key][1]
        os.close(fd)
        return _held.files[key][1] if key in _held.files else None


def _holds(recorded: "Presence | None", lock_path) -> str:
    """Whether the byte ``recorded`` is held in ``lock_path``: ALIVE, GONE,
    or UNKNOWN where the file is another one than it was held in."""
    if recorded is None or lock_path is None \
            or not sys.platform.startswith("linux"):
        return UNKNOWN
    try:
        fd = os.open(str(lock_path), os.O_RDWR)
    except OSError:
        return UNKNOWN
    try:
        st = os.fstat(fd)
        if (st.st_dev, st.st_ino) != (recorded.device, recorded.inode):
            return UNKNOWN
        return GONE if _ask(fd, _GETLK, recorded.byte) \
            == fcntl.F_UNLCK else ALIVE
    except OSError:
        return UNKNOWN
    finally:
        os.close(fd)


def parse_stat_start_ticks(raw: str) -> int | None:
    """Field 22 of a /proc/<pid>/stat line, or None if it cannot be read.

    SEPARATE FROM THE FILE READ SO IT CAN BE TESTED, which matters here
    more than usual: the interesting input is a process whose NAME contains
    a parenthesis, and arranging for one of those to exist is far harder
    than handing this function the line such a process would produce.

    The comm field is field 2 and the kernel wraps it in parentheses
    WITHOUT escaping anything inside it. A process named ``foo) 1 2 3`` is
    legal, and splitting on whitespace -- or anchoring on the FIRST ')' --
    shifts every later field, so the start time is read from the wrong
    column. That does not fail loudly; it returns a plausible integer, and
    a live process then looks like a reused pid. Anchoring on the LAST ')'
    is what makes the field positions true again.
    """
    if not isinstance(raw, str):                     # pragma: no cover
        return None
    close = raw.rfind(")")
    if close == -1:
        return None
    rest = raw[close + 2:].split()
    # After comm, field 3 is state; start time is field 22, so index 19.
    if len(rest) < 20:
        return None
    try:
        return int(rest[19])
    except ValueError:
        return None


def start_ticks(pid: int) -> int | None:
    """Process start time in clock ticks since boot, or None."""
    try:
        with open(f"/proc/{int(pid)}/stat", encoding="utf-8",
                  errors="replace") as fh:
            raw = fh.read()
    except (OSError, ValueError):
        return None
    return parse_stat_start_ticks(raw)


@dataclass(frozen=True)
class ProcessIdentity:
    """Enough to say whether a recorded process is still that process."""

    pid: int
    pgid: int | None = None
    #: Boot this pid was recorded on. Empty when unavailable.
    host_boot_id: str = ""
    #: Start time in clock ticks. None when unavailable.
    start_ticks: int | None = None
    #: The machine the boot belongs to. Empty when unavailable, and in every
    #: record written before AUD-030.
    machine_id: str = ""
    #: The namespace the pid is a number of. Empty when unavailable, and in
    #: every record written before AUD-303.
    pid_namespace: str = ""
    #: The byte it holds while it lives, when it holds one.
    held: Presence | None = None

    def to_record(self) -> dict:
        return {"pid": self.pid, "pgid": self.pgid,
                "host_boot_id": self.host_boot_id,
                "start_ticks": self.start_ticks,
                "machine_id": self.machine_id,
                "pid_namespace": self.pid_namespace,
                **({"held": self.held.to_record()} if self.held else {})}

    @classmethod
    def from_record(cls, raw: object) -> "ProcessIdentity | None":
        if not isinstance(raw, dict):
            return None
        pid = raw.get("pid")
        if not isinstance(pid, int) or isinstance(pid, bool):
            return None
        pgid = raw.get("pgid")
        ticks = raw.get("start_ticks")
        return cls(pid=pid,
                   pgid=pgid if isinstance(pgid, int) else None,
                   host_boot_id=str(raw.get("host_boot_id") or ""),
                   start_ticks=ticks if isinstance(ticks, int) else None,
                   machine_id=str(raw.get("machine_id") or ""),
                   pid_namespace=str(raw.get("pid_namespace") or ""),
                   held=Presence.from_record(raw.get("held")))


def identify(pid: int | None = None, *,
             held: Presence | None = None) -> ProcessIdentity:
    """Identity of ``pid``, defaulting to this process; ``held`` is the byte
    it holds, when it is one that holds one."""
    real = os.getpid() if pid is None else int(pid)
    try:
        pgid = os.getpgid(real)
    except OSError:                                  # pragma: no cover
        pgid = None
    return ProcessIdentity(pid=real, pgid=pgid, host_boot_id=boot_id(),
                           start_ticks=start_ticks(real),
                           machine_id=machine_id(),
                           pid_namespace=pid_namespace(), held=held)


def liveness(recorded: ProcessIdentity | None, lock_path=None) -> str:
    """ALIVE, GONE or UNKNOWN for a previously recorded process.

    The order of the checks is the argument. Boot comes first because a
    reboot invalidates every pid at once and needs no per-process lookup.
    Start time comes last because it is the only thing that separates
    "still running" from "that number belongs to somebody else now".

    A number is looked up only where it is one of this process's own
    namespace. Of a process of another one, or of one whose record cannot
    say, the byte it holds in ``lock_path`` is asked, and where that says
    nothing nothing is concluded (AUD-303).
    """
    if recorded is None:
        return UNKNOWN
    here = boot_id()
    if not here or not recorded.host_boot_id:
        # One side cannot say which boot it is from, so nothing about the
        # pid is safe to conclude.
        return UNKNOWN
    if here != recorded.host_boot_id:
        # A later boot of THIS machine cannot still be running a process
        # from an earlier one. But another machine's boot id differs from
        # ours too, and its processes are not visible from here: GONE only
        # when the record names this machine (AUD-030). A record that names
        # none -- every one written before -- concludes nothing.
        mine = machine_id()
        if mine and recorded.machine_id == mine:
            return GONE
        return UNKNOWN
    namespace = pid_namespace()
    if not namespace or recorded.pid_namespace != namespace:
        return _holds(recorded.held, lock_path)
    now = start_ticks(recorded.pid)
    if now is None:
        # No such pid on a boot we KNOW is the same one: the process ended.
        return GONE
    if recorded.start_ticks is None:
        # The pid exists, but the record cannot say it is the same process.
        # Refusing here costs a stalled recovery; guessing costs two
        # workers on one task.
        return _holds(recorded.held, lock_path)
    return ALIVE if now == recorded.start_ticks else GONE
