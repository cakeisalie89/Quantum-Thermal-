"""Resolving what a dead supervisor left, without impersonating it.

The gap these tests close was invisible for a reason worth stating: the
mechanism existed and nothing asked it. TaskProjection.expired_leases() had
been there since the lifecycle was written, documented as "the scheduler's
input for returning stranded work to the queue", with zero callers -- not
even a test. Recovery is what asks it.

And asking it is not sufficient, which is the second half. A lease expires
in SEQUENCE NUMBERS; a crashed supervisor stops advancing the log; so the
lease that would authorise recovery is expired by the very thing that died.
"""
from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.execution import namespace_isolation  # noqa: E402
from agent_substrate.governed_tasks import GovernedTasks  # noqa: E402
from agent_substrate import hostid  # noqa: E402
from agent_substrate.hostid import (  # noqa: E402
    ALIVE, GONE, UNKNOWN, Presence, ProcessIdentity, boot_id, identify,
    liveness, parse_stat_start_ticks, pid_namespace, presence, start_ticks,
)
from agent_substrate.tasks import TaskState  # noqa: E402

WS = "verification/stage10/_pytest_recovery"
_NAMESPACES, _ISOLATION = namespace_isolation()


@pytest.fixture()
def base(request):
    name = request.node.name.replace("/", "_")[:60]
    d = ROOT / WS / name
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    yield d
    if d.exists():
        shutil.rmtree(d)


def _gov(base):
    g = GovernedTasks(root=ROOT, log=EventLog(base / "log.jsonl"),
                        evidence=EvidenceStore(base / "evidence"))
    g.out_rel = f"{base.relative_to(ROOT).as_posix()}/out"
    return g


def _inputs(g, **over):
    d = {"out_dir": g.out_rel, "name": "artifact.json",
         "payload": {"label": "MODEL_ONLY", "value": 42}}
    d.update(over)
    return d


# --- process identity: a pid alone is not one -------------------------------

def test_a_live_process_is_alive_and_a_killed_one_is_gone():
    me = identify()
    assert liveness(me) is ALIVE
    p = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(30)"])
    try:
        child = identify(p.pid)
        assert liveness(child) is ALIVE
    finally:
        p.kill()
        p.wait()
    assert liveness(child) is GONE


#: a machine id, fixed so the tests below say the same on every host --
#: one with no /etc/machine-id included
MACHINE = "a1" * 16


def test_a_later_boot_of_this_machine_makes_every_recorded_pid_stale(
        monkeypatch):
    """One comparison invalidates every pid at once, with no per-pid lookup
    -- once the record names this machine."""
    monkeypatch.setattr("agent_substrate.hostid.machine_id", lambda: MACHINE)
    me = identify()
    other_boot = ProcessIdentity(pid=me.pid, host_boot_id="0" * 36,
                                 start_ticks=me.start_ticks,
                                 machine_id=MACHINE)
    assert liveness(other_boot) is GONE


def test_a_record_from_another_machine_is_unknown_not_gone(monkeypatch):
    """AUD-030. Another machine's boot id differs from ours too, and its
    processes are not visible from here. So is a record that names no
    machine: every record written before the machine id was."""
    monkeypatch.setattr("agent_substrate.hostid.machine_id", lambda: MACHINE)
    me = identify()
    for machine in ("f" * 32, ""):
        elsewhere = ProcessIdentity(pid=me.pid, host_boot_id="0" * 36,
                                    start_ticks=me.start_ticks,
                                    machine_id=machine)
        assert liveness(elsewhere) is UNKNOWN, machine
    # and a host that cannot name itself concludes nothing either
    monkeypatch.setattr("agent_substrate.hostid.machine_id", lambda: "")
    assert liveness(ProcessIdentity(pid=me.pid, host_boot_id="0" * 36,
                                    start_ticks=me.start_ticks,
                                    machine_id="")) is UNKNOWN


def test_a_host_that_cannot_say_where_it_is_concludes_nothing(monkeypatch):
    """AUD-410. A host that cannot read which boot this is would find every
    process of another one, on this machine: gone. And one that cannot tell
    whose process numbers it sees would look the number up in its own."""
    me = replace(identify(), machine_id=MACHINE)
    monkeypatch.setattr("agent_substrate.hostid.machine_id", lambda: MACHINE)
    assert liveness(me) is ALIVE
    with monkeypatch.context() as m:
        m.setattr("agent_substrate.hostid.boot_id", lambda: "")
        assert liveness(me) is UNKNOWN
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    ended = replace(identify(p.pid), pid_namespace="")
    p.wait()
    monkeypatch.setattr("agent_substrate.hostid.pid_namespace", lambda: "")
    assert liveness(ended) is UNKNOWN


def test_a_record_that_cannot_prove_identity_is_unknown_not_gone():
    """THE load-bearing third answer.

    Treating "I cannot tell" as "it is gone" is how two workers end up
    running one task -- the exact failure a lease exists to prevent. Every
    one of these is a record recovery must refuse to act on.
    """
    me = identify()
    assert liveness(None) is UNKNOWN
    assert liveness(replace(me, start_ticks=None)) is UNKNOWN
    assert liveness(ProcessIdentity(pid=me.pid, host_boot_id="",
                                    start_ticks=me.start_ticks)) is UNKNOWN


def test_a_reused_pid_is_not_the_process_that_was_recorded():
    """What start_ticks is for. Same pid, different process, different time."""
    me = identify()
    impostor = replace(me, start_ticks=(me.start_ticks or 0) + 1)
    assert liveness(impostor) is GONE


# --- a process of another namespace (AUD-303) --------------------------------

NO_PID = 2 ** 22 + 1                # past any number a kernel gives a process


def _holder(lock) -> tuple:
    """A process that holds a byte of ``lock`` until it is killed, and the
    byte it says it holds."""
    p = subprocess.Popen(
        [sys.executable, "-c", "import sys, time; "
         f"sys.path.insert(0, {str(ROOT)!r}); "
         "from agent_substrate.hostid import presence; "
         f"print(presence({str(lock)!r}).to_record(), flush=True); "
         "time.sleep(60)"], stdout=subprocess.PIPE, text=True)
    return p, Presence.from_record(ast.literal_eval(p.stdout.readline()))


def test_a_number_of_another_namespace_says_nothing(tmp_path):
    """Two containers of one machine have one boot id and each its own
    process numbers: the number of a live worker in one is nobody's, or
    somebody else's, in the other, and was taken for its end."""
    me, lock = identify(), tmp_path / "lock"
    for namespace in ("pid:[1]", ""):       # another one, and none recorded
        for pid in (NO_PID, me.pid):
            assert liveness(replace(me, pid=pid, start_ticks=1,
                                    pid_namespace=namespace), lock) is UNKNOWN
    assert liveness(replace(me, pid=NO_PID), lock) is GONE


def test_what_a_holder_holds_is_asked_from_any_namespace(tmp_path):
    """The kernel lets go of the byte when its holder ends, however it
    ends. Two holders of one file hold two bytes."""
    lock = tmp_path / "lock"
    (one, mine), (two, theirs) = _holder(lock), _holder(lock)
    try:
        there = replace(identify(held=mine), pid=NO_PID,
                        pid_namespace="pid:[1]")
        assert mine != theirs
        assert liveness(there, lock) is ALIVE
        # a caller that says no file, and a record that says no byte
        assert liveness(there) is UNKNOWN
        assert liveness(replace(there, held=None), lock) is UNKNOWN
        one.kill()
        one.wait()
        assert liveness(there, lock) is GONE
        assert liveness(replace(there, held=theirs), lock) is ALIVE
    finally:
        for p in (one, two):
            p.kill()
            p.wait()
            p.stdout.close()


def test_another_file_in_the_place_of_the_first_says_nothing(tmp_path):
    """A lock file removed and made again holds nobody's bytes."""
    lock = tmp_path / "lock"
    p, held = _holder(lock)
    try:
        there = replace(identify(held=held), pid_namespace="pid:[1]")
        assert liveness(there, lock) is ALIVE
        lock.rename(tmp_path / "moved")
        assert liveness(there, lock) is UNKNOWN          # there is none
        lock.touch()
        assert liveness(there, lock) is UNKNOWN          # there is another
        assert liveness(there, tmp_path / "moved") is ALIVE
    finally:
        p.kill()
        p.wait()
        p.stdout.close()


def test_a_byte_is_held_once_a_file_and_past_the_writers_descriptors(
        tmp_path):
    """The log's writer opens and closes the same file at every append, and
    a lock that is the process's ends with the first descriptor closed."""
    log = EventLog(tmp_path / "log.jsonl")
    held = presence(log.lock_path)
    assert presence(log.lock_path) == held
    assert presence(tmp_path / "other") != held
    for i in range(2):
        log.append(actor="a", action="record.create", target=f"r{i}",
                   payload={"record_id": f"r{i}", "proposer": "a"})
    there = replace(identify(held=held), pid_namespace="pid:[1]")
    assert liveness(there, log.lock_path) is ALIVE
    assert presence(tmp_path / "no" / "such" / "directory") is None


def test_a_byte_is_held_where_the_interpreter_does_not_name_its_lock(
        tmp_path, monkeypatch):
    """One built against a C library older than the lock has no name for it
    in ``fcntl``, on a kernel that has it. A worker it ran held nothing, and
    from another container nobody could tell that it had ended."""
    for name in ("F_OFD_GETLK", "F_OFD_SETLK"):
        monkeypatch.delattr(hostid.fcntl, name, raising=False)
    lock = tmp_path / "lock"
    held = presence(lock)
    there = replace(identify(held=held), pid_namespace="pid:[1]")
    assert liveness(there, lock) is ALIVE
    nobodys = replace(held, byte=held.byte + 1)
    assert liveness(replace(there, held=nobodys), lock) is GONE


def test_the_numbers_of_the_lock_are_the_ones_an_interpreter_names():
    """CONTROL: wherever this one has the names."""
    assert (hostid._GETLK, hostid._SETLK) == (
        getattr(hostid.fcntl, "F_OFD_GETLK", 36),
        getattr(hostid.fcntl, "F_OFD_SETLK", 37))


def test_a_platform_without_the_lock_holds_nothing_and_says_nothing(
        tmp_path, monkeypatch):
    lock = tmp_path / "lock"
    there = replace(identify(held=presence(lock)), pid_namespace="pid:[1]")
    monkeypatch.setattr(hostid.sys, "platform", "darwin")
    assert presence(tmp_path / "other") is None
    assert not (tmp_path / "other").exists()
    assert liveness(there, lock) is UNKNOWN


def test_a_forked_child_holds_its_own_byte_and_not_its_parents(tmp_path):
    """It outlives its parent, and would have held its byte for it."""
    lock = tmp_path / "lock"
    mine = presence(lock)
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:                                         # pragma: no cover
        os.write(w, repr([h.to_record() for h in (
            presence(lock), presence(lock))]).encode())
        os._exit(0)
    os.waitpid(pid, 0)
    os.close(w)
    first, again = ast.literal_eval(os.read(r, 4096).decode())
    os.close(r)
    assert first == again != mine.to_record()
    there = replace(identify(held=mine), pid_namespace="pid:[1]")
    assert liveness(there, lock) is ALIVE
    assert liveness(replace(there, held=Presence.from_record(first)),
                    lock) is GONE


def test_a_child_that_outlives_its_parent_does_not_hold_its_byte(tmp_path):
    lock = tmp_path / "lock"
    src = ("import os, sys, time; "
           f"sys.path.insert(0, {str(ROOT)!r}); "
           "from agent_substrate.hostid import presence; "
           f"held = presence({str(lock)!r})\n"
           # Two processes share the pipe. A line is one write, which a pipe
           # keeps whole; `print` makes two of it where output is unbuffered,
           # and the two lines ran together.
           "say = lambda x: os.write(1, f'{x}\\n'.encode())\n"
           "if os.fork() == 0:\n    say(os.getpid())\n"
           "    os.close(1); os.close(2); time.sleep(30); os._exit(0)\n"
           "say(held.to_record())\n")
    out = subprocess.run([sys.executable, "-c", src], capture_output=True,
                         text=True, timeout=60).stdout.split("\n")
    child = next(int(x) for x in out if x.isdigit())
    held = Presence.from_record(
        ast.literal_eval(next(x for x in out if x.startswith("{"))))
    try:
        assert start_ticks(child) is not None
        assert liveness(replace(identify(held=held),
                                pid_namespace="pid:[1]"), lock) is GONE
    finally:
        os.kill(child, 9)


@pytest.mark.parametrize("raw", [
    None, [], {}, {"device": 1, "inode": 2}, {"device": 1, "inode": 2,
                                              "byte": "3"},
    {"device": 1, "inode": 2, "byte": True},
    {"device": 1, "inode": 2, "byte": -3},
    {"device": 1, "inode": 2, "byte": 1 << 63}])
def test_a_byte_that_is_none_is_read_as_none(raw):
    assert Presence.from_record(raw) is None


def test_an_identity_reads_back_as_it_was_recorded(tmp_path):
    me = identify(held=presence(tmp_path / "lock"))
    assert me.pid_namespace == pid_namespace() != ""
    assert ProcessIdentity.from_record(me.to_record()) == me


def test_start_ticks_reads_this_process_and_refuses_an_impossible_pid():
    assert start_ticks(os.getpid()) is not None
    assert start_ticks(2 ** 30) is None, "a pid that cannot exist"


def _stat_line(comm: str, start: int) -> str:
    """A /proc/<pid>/stat line with ``comm`` as the process name.

    Fields 3..21 are filled with placeholders so field 22 -- the start time
    -- lands where the kernel puts it.
    """
    fields = [str(i) for i in range(3, 22)] + [str(start)] + ["0"] * 30
    return f"1234 ({comm}) " + " ".join(fields) + "\n"


@pytest.mark.parametrize("comm", [
    "python3",
    "foo) 1 2 3",        # a ')' inside the name
    "a) b) c",           # several
    ") ",                # begins with one
])
def test_the_start_time_survives_a_process_name_containing_a_paren(comm):
    """The kernel does not escape anything inside comm.

    Anchoring on the FIRST ')' shifts every later field, and the failure is
    silent: it returns a plausible integer, so a live process reads as a
    reused pid and its lease gets reclaimed out from under it. Testing this
    against a real process would mean arranging for one named ``foo) 1 2 3``
    to exist, which is why the parser is a separate function.
    """
    assert parse_stat_start_ticks(_stat_line(comm, 987654)) == 987654


def test_a_truncated_or_unparseable_stat_line_is_none_not_a_guess():
    """None, never a plausible number.

    A guess here does not fail loudly: it becomes a start time, which turns
    a live process into a reused pid and reclaims its lease.
    """
    assert parse_stat_start_ticks("1234 (python3) R 1 2 3") is None, \
        "too few fields"
    assert parse_stat_start_ticks("no parens here at all") is None, \
        "no comm field to anchor on"
    non_numeric = _stat_line("x", 0).replace(" 0 ", " zz ", 1)
    assert parse_stat_start_ticks(non_numeric) is None, \
        "the start-time field is not an integer"


def test_boot_id_is_empty_rather_than_invented_when_unavailable(monkeypatch):
    """A synthesised boot id would differ between two processes on the SAME
    boot, making every record look stale and every recovery a reclaim."""
    monkeypatch.setattr("agent_substrate.hostid._BOOT_ID_PATH", "/nonexistent")
    assert boot_id() == ""


# --- recovery: what a dead supervisor leaves --------------------------------

#: what the crashing supervisor runs first when its lease is to name a
#: process on another machine: a boot id that is not this one, and no
#: machine this host can name (AUD-030)
_ELSEWHERE = '''
_real_identify = g10.identify
def _elsewhere(pid=None, held=None):
    me = _real_identify(pid)
    return g10.ProcessIdentity(pid=me.pid, pgid=me.pgid,
                               host_boot_id="0" * 36,
                               start_ticks=me.start_ticks)
g10.identify = _elsewhere
'''


#: a supervisor as one of another namespace records itself: a number that is
#: nobody's here, and the byte it does hold
_CONTAINED = f'''
from dataclasses import replace
_real_identify = g10.identify
g10.identify = lambda pid=None, held=None: replace(
    _real_identify(pid, held=held), pid={NO_PID}, pid_namespace="pid:[1]")
'''


def _crash_child(base, at_state="COMPLETED", elsewhere=""):
    """Run a REAL governed supervisor that dies mid-run via os._exit."""
    src = f'''
import sys
sys.path.insert(0, {str(ROOT)!r})
from agent_substrate.events import EventLog
from agent_substrate.evidence import EvidenceStore
import agent_substrate.governed_tasks as g10
from agent_substrate.tasks import TaskState
{elsewhere}
g = g10.GovernedTasks(root={str(ROOT)!r},
    log=EventLog({str(base / "log.jsonl")!r}),
    evidence=EvidenceStore({str(base / "evidence")!r}))
g.out_rel = {f"{base.relative_to(ROOT).as_posix()}/out"!r}
real = g10.GovernedTasks._move
def die(self, task, dst, *a, **k):
    if dst is TaskState.{at_state}:
        import os; os._exit(9)
    return real(self, task, dst, *a, **k)
g10.GovernedTasks._move = die
g.run(tool_id="stage10.emit_artifact",
      inputs={{"out_dir": g.out_rel, "name": "a.json",
               "payload": {{"v": 1}}}})
'''
    r = subprocess.run([sys.executable, "-c", src], capture_output=True,
                       text=True, timeout=180)
    assert r.returncode == 9, (r.returncode, r.stdout[-800:], r.stderr[-800:])


def test_a_crash_after_the_execution_record_is_recovered(base):
    """The exact gap: EXECUTING with a lease nobody holds, forever."""
    _crash_child(base, "COMPLETED")
    g = _gov(base)
    proj = g.projection()
    (task,) = list(proj.tasks.values())
    assert task.state is TaskState.EXECUTING

    head = g.log.verify().head_seq
    assert task.lease.is_live(head), (
        "the premise of this test is that the SEQUENCE says the lease is "
        "still live, because the log stopped advancing when the holder died")
    assert not proj.expired_leases(), (
        "expired_leases() cannot see this, which is why it alone was never "
        "enough")

    (action,) = g.recover()
    assert action["from"] == "EXECUTING" and action["to"] == "QUEUED"
    assert action["had_execution_record"] is True
    assert action["lease_lapsed_by_seq"] is False
    assert "no longer exists on this boot" in action["reason"]
    assert g.projection().get(task.task_id).state is TaskState.QUEUED
    assert g.log.verify().ok


def test_recovery_does_not_complete_the_task_from_its_own_record(base):
    """The execution record says the process exited 0. That is not authority.

    Completing it would be a recovery process finishing another party's work
    under a lease nobody holds, which is the ownership bypass the lease
    exists to prevent -- and the COMPLETED edge requires both a live lease
    and the WORKER role for exactly that reason.
    """
    _crash_child(base, "COMPLETED")
    g = _gov(base)
    (task,) = list(g.projection().tasks.values())
    ran = g._execution_record(task.task_id)
    assert ran and ran["outcome"] == "COMPLETED", (
        "the tool really did finish; this is the tempting case")
    g.recover()
    after = g.projection().get(task.task_id)
    assert after.state is TaskState.QUEUED
    assert after.state is not TaskState.COMPLETED


def test_a_crash_before_the_tool_ran_is_recovered_too(base):
    _crash_child(base, "EXECUTING")
    g = _gov(base)
    (action,) = g.recover()
    assert action["to"] == "QUEUED"
    assert action["had_execution_record"] is False
    assert "nothing observed the tool run" in action["reason"]


def test_recovery_appends_nothing_when_nothing_is_stranded(base):
    """It runs at the start of every governed run, so it must be free."""
    g = _gov(base)
    g.run(tool_id="stage10.emit_artifact", inputs=_inputs(g))
    head = g.log.verify().head_seq
    assert g.recover() == ()
    assert g.log.verify().head_seq == head


def test_recovery_is_idempotent(base):
    _crash_child(base, "COMPLETED")
    g = _gov(base)
    assert len(g.recover()) == 1
    head = g.log.verify().head_seq
    assert g.recover() == ()
    assert g.log.verify().head_seq == head


def _supervisor(base, *, isolate=True, within=(), elsewhere=""):
    """A real governed supervisor, in a process of its own, whose tool counts
    into a file until something ends it; returned once the count has begun:
    ``(the process, the file)``. ``within``: a command to run it under;
    ``elsewhere``: lines that have it record itself as another."""
    beat = base / "out" / "beat"
    beat.parent.mkdir(parents=True)
    tool = ("import time\n"
            "for i in range(1200):\n"
            f"    open({str(beat)!r}, 'w').write(str(i))\n"
            "    time.sleep(0.05)\n")
    src = f'''
import sys
sys.path.insert(0, {str(ROOT)!r})
from agent_substrate.events import EventLog
from agent_substrate.evidence import EvidenceStore
from agent_substrate.execution import Limits
import agent_substrate.governed_tasks as g10
{elsewhere}
g = g10.GovernedTasks(root={str(ROOT)!r},
    log=EventLog({str(base / "log.jsonl")!r}),
    evidence=EvidenceStore({str(base / "evidence")!r}))
real_run = type(g.executor).run
def counting(self, **kw):
    kw["argv"] = [sys.executable, "-c", {tool!r}]
    kw["limits"] = Limits(wall_seconds=60.0, isolate={isolate!r})
    return real_run(self, **kw)
type(g.executor).run = counting
g.run(tool_id="stage10.emit_artifact",
      inputs={{"out_dir": {f"{base.relative_to(ROOT).as_posix()}/out"!r},
               "name": "a.json", "payload": {{"v": 1}}}})
'''
    proc = subprocess.Popen([*within, sys.executable, "-c", src],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    end = time.monotonic() + 60
    while not (beat.exists() and beat.read_text()):
        if proc.poll() is not None or time.monotonic() > end:
            proc.kill()
            raise AssertionError(proc.communicate()[1][-800:])
        time.sleep(0.02)
    return proc, beat


def _counting(beat) -> bool:
    before = beat.read_text()
    time.sleep(0.5)
    return beat.read_text() != before


def _end(sup, beat) -> None:
    """Kill the supervisor, and see its tool stop. The tool ends an instant
    after it, and one still writing kept the fixture from removing the
    directory it wrote in."""
    sup.kill()
    sup.wait()
    end = time.monotonic() + 10
    while _counting(beat):
        assert time.monotonic() < end, "the tool outlived its supervisor"


def test_a_live_holder_is_never_reclaimed(base):
    """THE positive control. Recovery that takes a live lease is a second
    worker, not a recovery. The holder is another process, at work; this
    built such a lease and put it in no history, so there was nothing for
    recovery to spare (AUD-219)."""
    sup, beat = _supervisor(base)
    try:
        g = _gov(base)
        (task,) = g.projection().tasks.values()
        assert task.state is TaskState.EXECUTING
        assert liveness(ProcessIdentity.from_record(
            task.lease.holder_process)) is ALIVE
        assert g.recover() == ()
        assert g.projection().get(task.task_id).state is TaskState.EXECUTING
        assert _counting(beat), "the work it was spared for had stopped"
    finally:
        _end(sup, beat)


def _container() -> list:
    """A command that runs another with process numbers of its own, as a
    container of this machine has them."""
    cmd = ["unshare", "--user", "--map-root-user", "--pid", "--fork",
           "--kill-child", "--mount-proc"]
    try:
        r = subprocess.run([*cmd, "true"], capture_output=True, text=True)
    except OSError as exc:
        pytest.skip(f"no unshare here: {exc}")
    if r.returncode != 0:
        pytest.skip(f"this host makes no process namespace: {r.stderr[:80]}")
    return cmd


def test_a_worker_in_another_container_is_not_reclaimed(base):
    """AUD-303. Its number is another process's here, or nobody's, and that
    read as its end: a second worker was given the task it was running. Once
    it has ended, its byte says so."""
    sup, beat = _supervisor(base, isolate=False, within=_container())
    try:
        g = _gov(base)
        (task,) = g.projection().tasks.values()
        assert task.state is TaskState.EXECUTING
        holder = ProcessIdentity.from_record(task.lease.holder_process)
        assert holder.pid_namespace not in ("", pid_namespace())
        assert g.recover() == ()
        assert g.projection().get(task.task_id).state is TaskState.EXECUTING
        assert _counting(beat), "the work it was spared for had stopped"
    finally:
        _end(sup, beat)
    (done,) = _gov(base).recover()
    assert (done["task_id"], done["to"]) == (task.task_id, "QUEUED")
    moved = [e for e in _gov(base).log.read()
             if e.action == "task.transition"][-1]
    assert f"(pid {holder.pid} of {holder.pid_namespace})" \
        in moved.payload["note"]


def test_a_worker_recorded_in_another_namespace_is_asked_by_its_byte(base):
    """The same without a namespace, on a host that makes none: the record is
    one that another namespace's supervisor writes."""
    sup, beat = _supervisor(base, isolate=False, elsewhere=_CONTAINED)
    try:
        assert _gov(base).recover() == ()
        assert _counting(beat)
    finally:
        _end(sup, beat)
    assert len(_gov(base).recover()) == 1


def test_a_worker_of_another_namespace_that_died_at_once_is_recovered(base):
    _crash_child(base, "COMPLETED", elsewhere=_CONTAINED)
    (done,) = _gov(base).recover()
    assert done["to"] == "QUEUED" and done["had_execution_record"]


def test_a_container_does_not_reclaim_from_its_host(base):
    """The same question from the other side."""
    within = _container()
    ask = ("import sys; "
           f"sys.path.insert(0, {str(ROOT)!r}); "
           "from agent_substrate.events import EventLog; "
           "from agent_substrate.evidence import EvidenceStore; "
           "from agent_substrate.governed_tasks import GovernedTasks; "
           f"g = GovernedTasks(root={str(ROOT)!r}, "
           f"log=EventLog({str(base / 'log.jsonl')!r}), "
           f"evidence=EvidenceStore({str(base / 'evidence')!r})); "
           "print(len(g.recover()))")

    def reclaimed() -> str:
        r = subprocess.run([*within, sys.executable, "-c", ask],
                           capture_output=True, text=True, timeout=120)
        return r.stdout.strip() or r.stderr[-400:]

    sup, beat = _supervisor(base, isolate=False)
    try:
        assert reclaimed() == "0"
        assert _counting(beat)
    finally:
        _end(sup, beat)
    assert reclaimed() == "1"


def test_an_unknown_holder_is_not_reclaimed(base, monkeypatch):
    """A record from another host is not evidence that the holder is dead."""
    _crash_child(base, "COMPLETED")
    g = _gov(base)
    # Make every liveness answer UNKNOWN, as it would be off-host.
    monkeypatch.setattr("agent_substrate.governed_tasks.liveness",
                        lambda _identity, _lock: UNKNOWN)
    assert g.recover() == (), (
        "an inconclusive answer authorised a reclaim; that is how two "
        "workers end up running one task")
    assert g.projection().get(
        list(g.projection().tasks)[0]).state is TaskState.EXECUTING


def test_a_lease_held_on_another_machine_is_not_reclaimed(base):
    """AUD-030. Nothing is patched here: the lease names a process under a
    boot id that is not ours, on no machine this host can name, and the
    real liveness says that is not evidence it died -- on another machine
    sharing the log it may be running still. Reclaimed, two workers would
    run one task."""
    _crash_child(base, "COMPLETED", elsewhere=_ELSEWHERE)
    g = _gov(base)
    (task,) = list(g.projection().tasks.values())
    assert task.state is TaskState.EXECUTING
    holder = ProcessIdentity.from_record(task.lease.holder_process)
    assert holder.host_boot_id != boot_id()
    assert liveness(holder) is UNKNOWN
    assert g.recover() == ()
    assert g.projection().get(task.task_id).state is TaskState.EXECUTING


def test_a_completed_task_is_reported_not_resolved(base):
    """Awaiting a verifier is not stuck, and inventing the verdict is the
    one thing this system exists to refuse."""
    _crash_child(base, "VERIFIED")
    g = _gov(base)
    (task,) = list(g.projection().tasks.values())
    assert task.state is TaskState.COMPLETED
    assert g.recover() == ()
    assert g.awaiting_verification() == (task.task_id,)
    assert g.projection().get(task.task_id).state is TaskState.COMPLETED


def test_two_supervisors_recovering_one_task_requeue_it_once(base,
                                                            monkeypatch):
    """Both scan the log, both find the same stranded task, and one writes
    first -- here, in the window between the second's scan and its write.
    The second's move is decided against the head it would be written onto,
    finds the task already moved, and steps aside: no error, no second
    record, nothing reported as its own (D-2026-115)."""
    _crash_child(base, "COMPLETED")
    first, second = _gov(base), _gov(base)
    (task,) = list(second.projection().tasks.values())
    real = GovernedTasks._move

    def the_other_gets_there_first(self, *a, **kw):
        monkeypatch.setattr(GovernedTasks, "_move", real)
        (theirs,) = first.recover()
        assert theirs["to"] == "QUEUED"
        return real(self, *a, **kw)

    monkeypatch.setattr(GovernedTasks, "_move", the_other_gets_there_first)
    assert second.recover() == ()
    requeued = [e for e in second.log.read()
                if e.action == "task.transition"
                and e.payload.get("src") == "EXECUTING"
                and e.payload.get("dst") == "QUEUED"
                and e.target == task.task_id]
    assert len(requeued) == 1
    assert second.projection().get(task.task_id).state is TaskState.QUEUED


def test_a_governed_run_recovers_what_a_dead_predecessor_left(base):
    """The production caller. A supervisor starts by resolving the mess."""
    _crash_child(base, "COMPLETED")
    g = _gov(base)
    stranded = list(g.projection().tasks)
    run = g.run(tool_id="stage10.emit_artifact", inputs=_inputs(g,
                                                               name="c.json"))
    assert run.state is TaskState.VERIFIED
    assert g.projection().get(stranded[0]).state is TaskState.QUEUED, (
        "the new run did not resolve its predecessor's stranded task")


def test_the_lease_records_the_process_that_took_it(base):
    g = _gov(base)
    g.run(tool_id="stage10.emit_artifact", inputs=_inputs(g))
    leased = [e for e in g.log.read()
              if e.action == "task.transition"
              and e.payload.get("dst") == "LEASED"]
    assert leased, "no LEASED transition was recorded"
    proc = leased[-1].payload["lease"]["holder_process"]
    assert proc["pid"] == os.getpid()
    assert proc["host_boot_id"] and proc["start_ticks"] is not None, (
        "a pid with no boot id and no start time cannot be asked about later")
    # and what another namespace can ask about (AUD-303)
    assert proc["pid_namespace"] == pid_namespace()
    assert Presence.from_record(proc["held"]) == presence(g.log.lock_path)


# --- the two recovery paths, isolated from each other -----------------------

def test_a_lapsed_lease_is_recovered_without_asking_the_operating_system(
        base, monkeypatch):
    """The ORDINARY path, isolated so the liveness path cannot mask it.

    Every other recovery test here reaches the same outcome through process
    liveness, which meant a mutation deleting the expired_leases() call
    survived: the second path covered for the first. Forcing liveness to
    say UNKNOWN removes that cover, so what is under test is the sequence
    number alone.
    """
    _crash_child(base, "COMPLETED")
    g = _gov(base)
    (task,) = list(g.projection().tasks.values())

    # Advance the log past the lease's expiry without touching the task, so
    # the lease lapses the way it would if other work were flowing.
    while g.log.verify().head_seq <= task.lease.expires_after_seq:
        g.log.append(actor="system", action="agent.message",
                     target="tick", payload={"to": "nobody", "body": "tick"})

    monkeypatch.setattr("agent_substrate.governed_tasks.liveness",
                        lambda _identity, _lock: UNKNOWN)
    proj = g.projection()
    assert proj.expired_leases(), "the premise: the lease has now lapsed"
    (action,) = g.recover()
    assert action["lease_lapsed_by_seq"] is True
    assert "lapsed at seq" in action["reason"]
    assert g.projection().get(task.task_id).state is TaskState.QUEUED


def test_an_in_flight_task_cannot_exist_without_a_lease(base):
    """Pins the assumption that makes recovery's no-lease branch dead code.

    That branch is defensive: it catches a task in LEASED or EXECUTING with
    no lease record. A mutation deleting it survived, and the reason is that
    the state is unreachable -- the edge into EXECUTING carries
    requires_lease and replay re-authorizes every transition, so no
    projection this code produces can hold one. The mutation was removed as
    EQUIVALENT rather than left as a permanent false finding, and this is
    what makes that removal re-checkable: weaken the edge and this fails,
    and the mutation becomes meaningful again.
    """
    from agent_substrate.tasks import (Task, TaskRole, TaskTransition,
                                 TaskTransitionError, check)

    leased_no_lease = Task(task_id="t1", tool_id="x", submitter="s",
                           inputs_digest="d" * 64, state=TaskState.LEASED,
                           lease=None)
    req = TaskTransition(task_id="t1", src=TaskState.LEASED,
                         dst=TaskState.EXECUTING, actor="w",
                         role=TaskRole.WORKER, at_seq=5, lease_id="L1")
    with pytest.raises(TaskTransitionError, match="holds none"):
        check(req, leased_no_lease)


# --- a tool ends with the supervisor that ran it (AUD-219) -----------------

@pytest.mark.parametrize("isolate", [True, False])
def test_a_tool_ends_with_the_supervisor_that_ran_it(base, isolate):
    """Killed, a supervisor bounds nothing any more. Its tool ran on past its
    wall bound, and recovery had put the task back in the queue: two workers
    on one task, in one scope, is what a lease exists to prevent.

    What stood here was a test named for an orphan that is terminated. Its
    supervisor died before it had started a tool, and it asserted that a
    sweep nothing called REPORTED that there was nothing to find."""
    if isolate and not _NAMESPACES:
        pytest.skip(f"DEPLOYMENT_REQUIRED: {_ISOLATION['detail']}")
    sup, beat = _supervisor(base, isolate=isolate)
    assert _counting(beat), "the premise: the tool is at work"
    _end(sup, beat)
    g = _gov(base)
    (action,) = g.recover()
    assert (action["from"], action["to"]) == ("EXECUTING", "QUEUED")
    assert not _counting(beat)


@pytest.mark.parametrize("gone", [True, False], ids=[
    "the supervisor ended first", "the kernel would not be asked"])
def test_a_child_nothing_would_end_runs_nothing(tmp_path, monkeypatch, gone):
    """The supervisor may end before the kernel is asked to say so, and the
    child then sees another parent than the one that forked it. Or the kernel
    may refuse to be asked. The child stops there, and says why."""
    from types import SimpleNamespace

    from agent_substrate import execution
    from agent_substrate.execution import Limits, Outcome, run_bounded
    from agent_substrate.tools import Determinism, Field_, ToolSpec
    spec = ToolSpec(tool_id="t", version="1.0", summary="t",
                    inputs=(Field_("n", "int"),),
                    determinism=Determinism.BYTE_IDENTICAL,
                    writable_scope=("out",), timeout_s=10.0)
    (tmp_path / "out").mkdir()

    def run():
        return run_bounded(
            [sys.executable, "-c", "open('out/ran', 'w').write('x')"],
            spec=spec, cwd=tmp_path, limits=Limits(wall_seconds=10.0),
            env={"PATH": "/usr/bin:/bin"})

    with monkeypatch.context() as m:              # the fork carries it over
        if gone:
            m.setattr(os, "getppid", lambda: 1)
        else:
            m.setattr(execution.ctypes, "CDLL", lambda _name: SimpleNamespace(
                prctl=lambda *_args: -1))
        res = run()
    assert res.outcome is Outcome.FAILED
    assert "nothing would end it" in res.stderr_excerpt
    assert not (tmp_path / "out" / "ran").exists()
    assert run().outcome is Outcome.COMPLETED     # the control
    assert (tmp_path / "out" / "ran").exists()
