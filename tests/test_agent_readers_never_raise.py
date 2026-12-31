"""No independent reader raises on a record's content (AUD-047).

reconstruct, reconstruct_tasks and reconstruct_subsystems are the second
implementation: plain dictionaries, read from the log alone. Each says a
hostile history produces findings, not an exception that hides the rest of
the log. The one test of that tried eight payloads against six actions.

A value of the wrong type somewhere deeper raised at 57 places across the
three: an id that is a list cannot be a key, a number cannot be iterated, a
list has no ``get``. Any actor that can append could write one, and every
consumer of the reader then got an exception where it wanted findings.

The auditor (``audit.AuditIndex``) said nothing of the sort and raised on 21
of the values of a governed run, one of which ended its sweep over every task
(AUD-231). It reads each field by the kind its writer gives it, and what is
of another kind is left out and named as a gap.

The claim is structural now (``reconstruct._never_raising``). These hold it
over every value of a genuine history, and over every key the module reads
under every registered action. The last test takes the guard away and
requires the sweep to find all three readers raising: a sweep that cannot
fail holds nothing.
"""
from __future__ import annotations

import copy
import dataclasses
import inspect
import io
import re
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate import actions  # noqa: E402
from agent_substrate import audit as AU  # noqa: E402
from agent_substrate import reconstruct as RC  # noqa: E402
from agent_substrate.authority import Role, State  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.events import Event, EventLog  # noqa: E402
from agent_substrate.governed_tasks import GovernedTasks  # noqa: E402
from agent_substrate.store import AuthorityStore  # noqa: E402
from agent_substrate.tasks import TaskState  # noqa: E402

WS = "verification/stage10/_pytest_never_raise"

#: One value of each kind JSON has that a field of another kind may meet.
WRONG = ([], {"x": 1}, 7, None, "x")

READERS = ("reconstruct", "reconstruct_tasks", "reconstruct_subsystems")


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


class _History:
    """A log whose verified events are the ones given. It answers the
    readers' one read primitive from memory, so that a history can differ
    from a genuine one in a single value without being written out."""

    def __init__(self, report, events):
        self._report, self._events = report, events

    def read_verified(self, **kw):
        return self._report, list(self._events)


def _positions(value, depth=2, prefix=()):
    """Every position in a payload, two levels down."""
    if isinstance(value, dict) and depth:
        for k, v in value.items():
            yield prefix + (k,)
            yield from _positions(v, depth - 1, prefix + (k,))
    elif isinstance(value, list) and depth:
        for i, v in enumerate(value[:2]):
            yield prefix + (i,)
            yield from _positions(v, depth - 1, prefix + (i,))


def _replaced(payload, path, value):
    out = copy.deepcopy(payload)
    cur = out
    for k in path[:-1]:
        cur = cur[k]
    cur[path[-1]] = value
    return out


def _genuine(gov):
    run = gov.run(tool_id="stage10.emit_artifact", idempotency_key="k",
                  inputs={"out_dir": gov.out_rel, "name": "artifact.json",
                          "payload": {"label": "MODEL_ONLY", "value": 42}})
    assert run.state is TaskState.VERIFIED
    report, events = gov.log.read_verified()
    return report, events


def _sweep_history(report, events) -> tuple:
    """(histories tried, [(reader, action, position, value, error)])."""
    tried, raised = 0, []
    for name in READERS:
        reader = getattr(RC, name)
        for i, ev in enumerate(events):
            for path in _positions(ev.payload):
                for wrong in WRONG:
                    mutated = dataclasses.replace(
                        ev, payload=_replaced(ev.payload, path, wrong))
                    tried += 1
                    try:
                        reader(_History(
                            report, events[:i] + [mutated] + events[i + 1:]))
                    except Exception as exc:              # noqa: BLE001
                        raised.append((name, ev.action,
                                       ".".join(map(str, path)), wrong,
                                       f"{type(exc).__name__}: {exc}"))
    return tried, raised


def test_no_reader_raises_on_a_genuine_history_with_one_value_replaced(gov):
    """Every value in a governed run's history, replaced in turn by a value
    of each other kind, with every record after it kept."""
    report, events = _genuine(gov)
    tried, raised = _sweep_history(report, events)
    assert not raised, (len(raised), raised[:5])
    # Anti-vacuity: the run wrote a history worth walking.
    assert len({ev.action for ev in events}) >= 15
    assert tried > 3000, tried


#: Every key the module reads from a payload or from a dictionary inside
#: one, taken from its source: the names a wrong value can be put under.
KEYS = sorted(set(re.findall(r'\.get\(\s*"(\w+)"', inspect.getsource(RC)))
              | set(re.findall(r'\[\s*"(\w+)"\s*\]', inspect.getsource(RC))))


def _event(seq, action, payload) -> Event:
    """A record whose actor is "x", the plain value of every key the
    sweep sets: a payload naming its submitter, proposer or author by the
    plain value is the actor's own, and reaches what follows that check."""
    return Event(seq=seq, event_id=f"e{seq}", wall_time=1.0 + seq,
                 actor="x", action=action, target="t", payload=payload,
                 prev_hash="0" * 64, hash=f"{seq:064x}")


#: What a record says where the plain value would have its reader stop at
#: once, and the record that stands before it: a move is read past its first
#: line only when it takes a task from where the history has it, under no
#: lease or one that can be read (AUD-306).
PLACED = {"task.transition": (
    {"src": "CREATED", "dst": "VALIDATED", "role": "SUBMITTER",
     "lease": None},
    ("task.create", {"task_id": "x", "tool_id": "x", "submitter": "x",
                     "inputs_digest": "0" * 64, "depends_on": []}))}


def _sweep_actions(report) -> tuple:
    tried, raised = 0, []
    for name in READERS:
        reader = getattr(RC, name)
        for action in sorted(actions.OWNERS):
            says, *first = PLACED.get(action, ({},))
            plain = {**{k: "x" for k in KEYS}, **says}
            for wrong in WRONG[:3]:
                cases = [("every key", {k: wrong for k in KEYS})]
                cases += [(k, {**plain, k: wrong}) for k in KEYS]
                cases += [(k + " in a dictionary",
                           {**plain, k: {**plain, k2: wrong}})
                          for k in ("job", "identity", "entry", "grant",
                                    "document", "decision", "manifest",
                                    "envelope", "objective", "hypothesis",
                                    "step", "lease", "evidence")
                          for k2 in KEYS[::7]]
                for where, payload in cases:
                    tried += 1
                    try:
                        # twice: the second meets what the first left
                        reader(_History(report, [
                            _event(i, *rec) for i, rec in enumerate(
                                [*first, *[(action, payload)] * 2])]))
                    except Exception as exc:              # noqa: BLE001
                        raised.append((name, action, where, wrong,
                                       f"{type(exc).__name__}: {exc}"))
    return tried, raised


def test_no_reader_raises_on_any_registered_action(gov):
    """Every action a module of this package writes, with every key the
    readers read set to a plausible string and one of them, or all, to a
    value of another kind."""
    report, _ = gov.log.read_verified()
    assert len(KEYS) > 150 and "job_id" in KEYS and "record_id" in KEYS
    tried, raised = _sweep_actions(report)
    assert not raised, (len(raised), raised[:5])
    assert tried > 50_000, tried


def test_without_the_guard_the_sweeps_find_every_reader_raising(
        gov, monkeypatch):
    """CONTROL. The fold, called as it was before AUD-047: with nothing to
    set a record aside, each reader raises on some value, and the sweeps
    say which. A sweep that passed here would hold nothing above."""
    def unguarded(fold, log, **kw):
        return fold(log, _unreadable={}, _at=[None], **kw)

    report, events = _genuine(gov)
    monkeypatch.setattr(RC, "_never_raising", unguarded)
    _, in_history = _sweep_history(report, events)
    _, alone = _sweep_actions(report)
    # A governed task run writes no authority record, so its history has
    # nothing for reconstruct() to trip on; the second sweep reaches it.
    for name in READERS[1:]:
        assert any(r[0] == name for r in in_history), name
    for name in READERS:
        assert any(r[0] == name for r in alone), name
    # Of the kinds, AttributeError came at 3b5de26 only from
    # reconstruct_subsystems folding a record.create the record replay
    # refuses -- a string where evidence was read with .get -- which
    # AUD-111 no longer folds; the record replay it now asks first raises
    # TypeError there, unguarded.
    kinds = {r[4].split(":")[0] for r in in_history + alone}
    assert {"TypeError", "ValueError"} <= kinds, kinds


# ---- the auditor (AUD-231) -----------------------------------------------
def _with_records(gov) -> list:
    """A governed run, and beside it one record that rests on another."""
    _genuine(gov)
    store = AuthorityStore(gov.log, evidence=gov.evidence).load()
    report = gov.evidence.put(b"report")
    for rid, needs in (("r1", ()), ("r2", ("r1",))):
        store.create(record_id=rid, kind="claim", proposer="p", evidence={},
                     depends_on=needs)
        for dst, says in ((State.UNDER_REVIEW, {}),
                          (State.VERIFIED, {"verification_report": report})):
            store.transition(record_id=rid, dst=dst, actor="v",
                             role=Role.VERIFIER, evidence=says)
    return gov.log.read_verified()[1]


def _asked(events) -> tuple:
    """(what every explanation calls a gap, [(query, error)]): the auditor's
    index made of ``events``, and each query asked of it."""
    try:
        ix = AU.AuditIndex(events)
    except Exception as exc:                              # noqa: BLE001
        return [], [("index", f"{type(exc).__name__}: {exc}")]
    decided = [e.seq for e in events if e.action == "policy.decision"]
    gaps: list = []

    def explained():
        for s in ix.subjects():
            for exp in (ix.explain_task(s), ix.explain_record(s)):
                exp.render()
                gaps.extend(exp.gaps if exp.steps else ())
        for seq in decided:
            exp = ix.explain_decision(seq)
            exp.render()
            gaps.extend(exp.gaps)
    asks = {
        "explain": explained, "audit_all": ix.audit_all,
        "audit_records": ix.audit_records, "records": ix.records,
        "decisions": ix.decisions, "denials": ix.denials,
        "versions": lambda: [ix.policy_versions(p) for p in (
            "stage10.governed", "x")],
        "by version": lambda: ix.decisions_by_policy_version("x", 1),
        "by capability": lambda: ix.tasks_using_capability("x"),
        "by actor": lambda: [ix.tasks_touched_by(a) for a in ix.actors()],
        "by tool": lambda: ix.tool_uses("stage10.emit_artifact"),
        "by artifact": lambda: ix.trace_artifact("0" * 64),
        "timeline": ix.timeline, "metrics": ix.metrics,
        "emit": lambda: ix.emit(io.StringIO())}
    raised = []
    for name, ask in asks.items():
        try:
            ask()
        except Exception as exc:                          # noqa: BLE001
            raised.append((name, f"{type(exc).__name__}: {exc}"))
    return gaps, raised


#: The fields the auditor reads, and the kinds of value that are not theirs.
#: An id may be null; the others are written whenever their record is.
NOT_THEIRS = {
    **dict.fromkeys(("task_id", "record_id", "src", "dst"),
                    ([], {"x": 1}, 7)),
    **dict.fromkeys(("evidence", "artifacts", "decision", "request",
                     "document"), ([], 7, None, "x")),
    "depends_on": ({"x": 1}, 7, None, "x"),
    "duration_s": ([], {"x": 1}, None, "x")}
#: The records inside a record that it reads. No query reads a queued job's.
READ_WITHIN = ("decision", "document", "capability")


def _audited(events) -> tuple:
    """(histories tried, [what a query raised], [what no gap names])."""
    tried, raised, unsaid = 0, [], []
    for i, ev in enumerate(events):
        for path in _positions(ev.payload):
            at = f"{ev.action} {'.'.join(map(str, path))}"
            for wrong in WRONG:
                tried += 1
                gaps, errors = _asked(events[:i] + [dataclasses.replace(
                    ev, payload=_replaced(ev.payload, path, wrong))]
                    + events[i + 1:])
                raised += [(at, wrong, *e) for e in errors]
                if (path[-1] in NOT_THEIRS
                        and wrong in NOT_THEIRS[path[-1]]
                        and (len(path) == 1
                             or len(path) == 2 and path[0] in READ_WITHIN)
                        and not any(g.startswith(f"seq {ev.seq}: a ")
                                    and str(path[-1]) in g
                                    and "its writer does not write" in g
                                    for g in gaps)):
                    unsaid.append((at, wrong))
    return tried, raised, unsaid


def test_the_auditor_answers_over_one_value_replaced_and_says_so(gov):
    """Every value in turn, as for the readers above. No query raises, and
    a value that is not of its field's kind is a gap in what is explained:
    answered over in silence, it would read as nothing wrong."""
    events = _with_records(gov)
    gaps, raised = _asked(events)
    assert not raised and not gaps                                # control
    assert not AU.AuditIndex(events).misread
    tried, raised, unsaid = _audited(events)
    assert not raised, (len(raised), raised[:5])
    assert not unsaid, (len(unsaid), unsaid[:5])
    assert tried > 1500, tried


def test_a_task_whose_record_names_it_by_a_list_is_still_audited(gov):
    """The one record there is of a task: it is found by its target."""
    ev = _event(0, "task.create", {"task_id": ["t"], "tool_id": "x"})
    (exp,) = AU.AuditIndex([ev]).audit_all()
    assert exp.subject == ev.target and not exp.complete
    assert "task_id" in exp.gaps[0]


@pytest.mark.parametrize("seconds", [10 ** 400, True, -1, 0, 1.5])
def test_a_run_s_length_is_printed_or_named_as_a_gap(seconds):
    """An integer no float holds is a number, and printing it raised."""
    ev = _event(0, "task.execution", {
        "task_id": "t", "tool_id": "x", "duration_s": seconds})
    (exp,) = AU.AuditIndex([ev]).audit_all()
    named = [g for g in exp.gaps if "duration_s" in g]
    assert bool(named) == (seconds is True or seconds == 10 ** 400), exp.gaps


def test_the_auditor_answers_over_every_registered_action():
    """Every key the module reads, wrong one at a time and all at once,
    under every action a module of this package writes."""
    src = inspect.getsource(AU)
    keys = sorted(set(re.findall(r'\.get\(\s*"(\w+)"', src)))
    assert len(keys) > 25 and "task_id" in keys and "decision" in keys
    plain = {k: "x" for k in keys}
    tried, raised = 0, []
    for action in sorted(actions.OWNERS):
        for wrong in WRONG[:4]:
            for payload in [{k: wrong for k in keys}] + [
                    {**plain, k: wrong} for k in keys]:
                tried += 1
                _, errors = _asked([_event(i, action, payload)
                                    for i in range(2)])
                raised += [(action, wrong, *e) for e in errors]
    assert not raised, (len(raised), raised[:5])
    assert tried > 5000, tried


def test_read_as_they_come_the_auditor_raises(gov, monkeypatch):
    """CONTROL. The payloads as they are, which is how it read them: the
    sweep finds it raising, and saying nothing where it does not."""
    monkeypatch.setattr(AU, "_as_written", lambda payload: (payload, []))
    _, raised, unsaid = _audited(_with_records(gov))
    assert {e[2] for e in raised} >= {"index", "explain", "audit_all",
                                      "records", "decisions", "by actor"}
    assert unsaid
