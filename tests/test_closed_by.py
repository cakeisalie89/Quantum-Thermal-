"""On whose verdict a job was closed (AUD-203).

A governed job is closed by the worker that held it, and the record names in
``closed_by`` the verifier on whose verdict: a copy of a fact the task's own
record holds, kept for whoever reads the queue alone. No reader compared the
two, so a worker could close its own job as judged by anybody.
"""
from __future__ import annotations

import copy
import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.governed_tasks import GovernedTasks  # noqa: E402
from agent_substrate.reconstruct import reconstruct_tasks  # noqa: E402
from agent_substrate.tasks import (  # noqa: E402
    TaskState, TaskTransitionError)

WS = "verification/stage10/_pytest_closed_by"
VERIFIER = "stage10-verifier"


@pytest.fixture(scope="module")
def run():
    """One governed run, VERIFIED: its records, as lines and as events."""
    base = ROOT / WS
    shutil.rmtree(base, ignore_errors=True)
    base.mkdir(parents=True)
    try:
        g = GovernedTasks(root=ROOT, log=EventLog(base / "log.jsonl"),
                          evidence=EvidenceStore(base / "evidence"))
        out = g.run(tool_id="stage10.emit_artifact",
                    inputs={"out_dir": f"{WS}/out", "name": "artifact.json",
                            "payload": {"label": "MODEL_ONLY", "value": 1}})
        assert out.state is TaskState.VERIFIED, out.reason
        lines = (base / "log.jsonl").read_bytes().splitlines(True)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    return lines, [json.loads(x) for x in lines]


def _at(events, action, dst) -> int:
    return next(i for i, e in enumerate(events) if e["action"] == action
                and e["payload"].get("dst") == dst)


def _written(tmp_path, lines, then) -> Path:
    """A log of ``lines`` and the records appended after them."""
    path = tmp_path / str(len(list(tmp_path.iterdir()))) / "log.jsonl"
    path.parent.mkdir()
    path.write_bytes(b"".join(lines))
    for e, change in then:
        payload = copy.deepcopy(e["payload"])
        payload.update(change)
        EventLog(path).append(actor=e["actor"], action=e["action"],
                              target=e["target"], payload=payload,
                              wall_time=e["wall_time"])
    return path


def _replayed(tmp_path, lines, then) -> list:
    """What the second reader's task replay says of that log."""
    return list(reconstruct_tasks(EventLog(
        _written(tmp_path, lines, then))).anomalies)


def test_control_a_job_closed_on_its_verifiers_verdict(tmp_path, run):
    lines, events = run
    closed = _at(events, "scheduler.transition", "SUCCEEDED")
    e = events[closed]
    assert e["payload"]["closed_by"] == VERIFIER != e["actor"]
    assert _replayed(tmp_path, lines, []) == []
    assert _replayed(tmp_path, lines[:closed], [(e, {})]) == []
    # and one its own holder closed names nobody else
    assert _replayed(tmp_path, lines[:closed],
                     [(e, {"closed_by": e["actor"]})]) == []


@pytest.mark.parametrize("judge", ["operator-1", "scheduler", "", 7])
def test_a_job_is_closed_on_nobody_elses_word(tmp_path, run, judge):
    lines, events = run
    closed = _at(events, "scheduler.transition", "SUCCEEDED")
    (said,) = _replayed(tmp_path, lines[:closed],
                        [(events[closed], {"closed_by": judge})])
    assert f"on the word of {judge!r}, who gave its task" in said


def test_a_verdict_not_given_closes_nothing(tmp_path, run):
    """The worker's record alone: closed before the verifier has judged."""
    lines, events = run
    verdict = _at(events, "task.transition", "VERIFIED")
    closed = _at(events, "scheduler.transition", "SUCCEEDED")
    (said,) = _replayed(tmp_path, lines[:verdict], [(events[closed], {})])
    assert "no such verdict" in said


def test_a_verdict_is_for_the_attempt_it_judged(tmp_path, run):
    """The same task handed out again: an older verdict closes nothing."""
    lines, events = run
    closed = events[_at(events, "scheduler.transition", "SUCCEEDED")]
    handed = events[_at(events, "scheduler.transition", "DISPATCHED")]
    (said,) = _replayed(tmp_path, lines, [
        (handed, {"job_id": "job-again"}), (closed, {"job_id": "job-again"})])
    assert "job 'job-again' is closed as SUCCEEDED" in said


def test_an_empty_executor_is_a_claim(tmp_path, run):
    """AUD-204. A completion names who ran the work, and the execution
    record is who did. Naming nobody was read as saying nothing."""
    lines, events = run
    done = _at(events, "task.transition", "COMPLETED")
    e = events[done]
    assert e["payload"]["executed_by"] == e["actor"]

    def acting(change):
        path = _written(tmp_path, lines[:done], [(e, change)])
        return GovernedTasks(root=ROOT, log=EventLog(path),
                             evidence=EvidenceStore(path.parent / "ev")
                             ).projection()

    acting({})
    with pytest.raises(TaskTransitionError, match="Separation of"):
        acting({"executed_by": ""})
    assert any("names '' as its executor" in x for x in _replayed(
        tmp_path, lines[:done], [(e, {"executed_by": ""})]))


def test_a_job_failed_on_a_verdict_that_verified_it(tmp_path, run):
    lines, events = run
    closed = _at(events, "scheduler.transition", "SUCCEEDED")
    (said,) = _replayed(tmp_path, lines[:closed],
                        [(events[closed], {"dst": "FAILED"})])
    assert "is closed as FAILED on the word of" in said
