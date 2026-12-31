"""Verification in a process that cannot import what it is checking.

THE GAP THESE CLOSE, stated as it was found:

    "separation is implementation-level only: same process, same language,
     same canonical-form module"
    "no separate-process or separate-dependency verifier"

reconstruct.py restates every authority rule rather than importing the
reducers it checks, which is real separation kept by DISCIPLINE. Discipline
decays silently: one future edit importing the primary reducer "to remove the
duplication" makes the comparison circular while it goes on reporting
agreement. So the same reader also runs where that shortcut is unavailable.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.governed_tasks import (  # noqa: E402
    ACT_SEPARATE_VERIFY, GovernedTasks,
)
from agent_substrate.separate_verify import (  # noqa: E402
    EXIT_CLEAN, EXIT_FINDINGS, EXIT_IMPORT_GUARD, EXIT_UNREADABLE,
    SeparateVerification, SeparateVerificationFailed,
    verify_in_separate_process,
)
from agent_substrate.tasks import TaskState  # noqa: E402

WS = "verification/stage10/_pytest_separate"
VERIFIER = ROOT / "tools" / "independent_verify.py"


@pytest.fixture()
def log(tmp_path):
    """A clean log, MEASURED clean: the store loads it.

    It used to create its records in 'DRAFT' with no proposer -- a log the
    store refuses -- and read clean only because the second reader did not
    check a create (D-2026-140).
    """
    from agent_substrate.store import AuthorityStore
    lg = EventLog(tmp_path / "log.jsonl")
    for i in range(3):
        lg.append(actor="a", action="record.create", target=f"r{i}",
                  payload={"record_id": f"r{i}", "proposer": "a",
                           "title": "x", "kind": "note"})
    AuthorityStore(EventLog(lg.path)).load()
    return lg


@pytest.fixture()
def gov(request, tmp_path):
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


def _inputs(gov, **over):
    base = {"out_dir": gov.out_rel, "name": "artifact.json",
            "payload": {"label": "MODEL_ONLY", "value": 42}}
    base.update(over)
    return base


# --------------------------------------------------------------------------
# It really is another process, and it really cannot cheat
# --------------------------------------------------------------------------

def test_a_clean_log_verifies(log):
    v = verify_in_separate_process(log.path, root=ROOT)
    assert v.ok, v.reason
    assert v.exit_status == EXIT_CLEAN
    assert v.events_replayed == 3
    assert v.raise_if_bad() is v


@pytest.mark.parametrize("value, says", [(1.0e6, True), (350.0, False)],
                         ids=["forged", "control"])
def test_the_child_reads_the_evidence_that_it_is_given(tmp_path, value,
                                                       says):
    """AUD-372. It was handed the evidence for a proof alone, and without one
    said nothing of having been given it. An observation of what its bundle
    does not say was read as clean."""
    import test_research_ledger as LR
    w = LR.World(tmp_path)
    w.verified(parameters=LR.POINT, report=LR.FOUND)
    LR._append_observation(w, **LR._says(value=value))
    v = verify_in_separate_process(w.log.path, root=ROOT,
                                   evidence_root=w.evidence.root)
    assert v.ok is not says, v.reason
    assert any("its bundle holds" in f for f in v.findings) is says
    # and without it nobody has asked, as the documentation has it
    assert verify_in_separate_process(w.log.path, root=ROOT).ok


@pytest.mark.parametrize("state, says", [("PROMOTED", True),
                                         ("PROPOSED", False)],
                         ids=["forged", "control"])
def test_the_child_holds_a_checkpoints_anchor_to_the_history(
        tmp_path, state, says):
    """AUD-378. A record of the log vouches for the state of all the records
    before it, and nobody had asked whether it is so. The child says of how
    many it was given the snapshot to ask."""
    from agent_substrate.canonical import canonical_bytes
    from agent_substrate.store import AuthorityStore
    log, blobs = EventLog(tmp_path / "log.jsonl"), EvidenceStore(
        tmp_path / "evidence")
    store = AuthorityStore(log, evidence=blobs).load()
    store.create(record_id="r1", kind="claim", proposer="ann", evidence={})
    snap = store.snapshot()
    snap["records"]["r1"]["state"] = state
    log.append(actor="mal", action="checkpoint.state", target="seq:0",
               payload={"through_seq": 0, "head_hash": log.read()[0].hash,
                        "state_digest": blobs.put(canonical_bytes(snap))})
    v = verify_in_separate_process(log.path, root=ROOT,
                                   evidence_root=blobs.root)
    assert v.ok is not says, v.reason
    assert [f"['r1']['state'] is '{state}'" in f for f in v.findings] == (
        [True] if says else [])
    # and without the evidence there is no snapshot to ask, and it says so
    assert verify_in_separate_process(log.path, root=ROOT).ok
    for given, asked in (["--evidence", str(blobs.root)], 1), ([], 0):
        said = json.loads(subprocess.run(
            [sys.executable, str(VERIFIER), str(log.path), "--root",
             str(ROOT), *given], capture_output=True, text=True).stdout)
        assert (said["checkpoint_anchors"], said["anchors_asked"]) == (
            1, asked)


def test_the_child_decides_an_admission_by_the_evidence_it_is_given(
        tmp_path):
    """A result walked into VERIFIED around the store, on bytes that nobody
    holds."""
    from agent_substrate.canonical import digest_bytes
    from agent_substrate.store import AuthorityStore
    from agent_substrate.authority import Role, State
    log = EventLog(tmp_path / "log.jsonl")
    store = AuthorityStore(log).load()
    store.create(record_id="r1", kind="scientific_result", proposer="worker",
                 evidence={"result_bundle": digest_bytes(b"a bundle")})
    store.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="v1",
                     role=Role.VERIFIER)
    log.append(actor="v1", action="record.transition", target="r1", payload={
        "record_id": "r1", "src": "UNDER_REVIEW", "dst": "VERIFIED",
        "role": "VERIFIER",
        "evidence": {"verification_report": digest_bytes(b"a report")},
        "admission_policy": "scientific_result.admission/1"})
    assert verify_in_separate_process(log.path, root=ROOT).ok
    v = verify_in_separate_process(log.path, root=ROOT,
                                   evidence_root=tmp_path / "evidence")
    assert not v.ok and len(v.findings) == 1, v.findings
    assert "seq 2: r1 -> VERIFIED: " in v.findings[0]
    assert digest_bytes(b"a bundle")[:12] in v.findings[0]


def test_the_verifier_refuses_to_import_the_reducers_it_checks():
    """The whole point, asserted as an ImportError rather than a convention.

    A reader that imports the primary reducer is a second call to the first
    implementation, and it agrees with itself for free.
    """
    from tools.independent_verify import FORBIDDEN

    probe = (
        "import sys; sys.path.insert(0, %r);\n"
        "from tools.independent_verify import _Refuse;\n"
        "sys.meta_path.insert(0, _Refuse());\n"
        "import agent_substrate.scheduler\n" % str(ROOT)
    )
    proc = subprocess.run([sys.executable, "-c", probe],
                          capture_output=True, text=True, cwd=str(ROOT))
    assert proc.returncode != 0
    assert "refuses to import" in proc.stderr

    # And the list is not empty, which a guard over nothing would be.
    assert len(FORBIDDEN) >= 8
    for name in ("agent_substrate.scheduler", "agent_substrate.governed_tasks",
                 "agent_substrate.capability", "agent_substrate.policy",
                 "agent_substrate.authority", "agent_substrate.tasks"):
        assert name in FORBIDDEN


def _admitted_by_the_guard(names):
    """The subset of ``names`` the verifier's guard lets a process import.

    One process per name: an import refused part-way leaves the package
    half-loaded, and the next probe in the same process would be measuring
    that rather than the guard.
    """
    admitted = []
    for name in names:
        probe = (
            "import sys; sys.path.insert(0, %r);\n"
            "from tools.independent_verify import _Refuse;\n"
            "sys.meta_path.insert(0, _Refuse());\n"
            "import importlib; importlib.import_module(%r)\n"
            % (str(ROOT), name))
        proc = subprocess.run([sys.executable, "-c", probe],
                              capture_output=True, text=True, cwd=str(ROOT))
        if proc.returncode == 0:
            admitted.append(name)
        else:
            assert "refuses to import" in proc.stderr, (name, proc.stderr)
    return admitted


def test_every_named_primary_is_refused_including_the_two_gates():
    """D-2026-126: the guard refused FORBIDDEN and admitted everything else.

    FORBIDDEN never named agent_substrate.authority or agent_substrate.tasks -- the two
    gates reconstruct.py was decoupled from -- so this process, built to be
    the one place the shortcut is unavailable, would have loaded either
    without a word. Each name is probed in its own process: the claim is
    that the import FAILS, not that the name is in a set.
    """
    from tools.independent_verify import FORBIDDEN

    assert _admitted_by_the_guard(sorted(FORBIDDEN)) == []


def test_a_module_nobody_named_is_refused_too():
    """The point of an allow-list: nobody has to have thought of it.

    hostid and safeio are not reducers and appear on no list; the verifier
    still does not need them, so it does not get them.
    """
    from tools.independent_verify import FORBIDDEN, PERMITTED

    unnamed = ["agent_substrate.hostid", "agent_substrate.safeio"]
    assert not set(unnamed) & (FORBIDDEN | PERMITTED)
    assert _admitted_by_the_guard(unnamed) == []


def test_the_permitted_modules_are_what_the_verifier_actually_loads(log):
    """PERMITTED is a measurement, and is held to it.

    A permitted module the verifier does not load is room for a future
    import nobody reviewed; a loaded module that is not permitted cannot
    happen, because the guard would have refused it. So the set the
    verifier loads on a real run, under its own guard, must equal PERMITTED.
    """
    from tools.independent_verify import FORBIDDEN, PERMITTED

    assert not FORBIDDEN & PERMITTED
    probe = (
        "import sys, json; sys.path.insert(0, %r);\n"
        "sys.argv = ['independent_verify', %r, '--root', %r];\n"
        "import tools.independent_verify as V;\n"
        "rc = V.main();\n"
        "print(json.dumps(sorted(m for m in sys.modules\n"
        "                        if m.split('.')[0] == 'agent_substrate')),\n"
        "      file=sys.stderr);\n"
        "raise SystemExit(rc)\n"
        % (str(ROOT), str(log.path), str(ROOT)))
    proc = subprocess.run([sys.executable, "-c", probe],
                          capture_output=True, text=True, cwd=str(ROOT))
    assert proc.returncode == EXIT_CLEAN, proc.stdout + proc.stderr
    loaded = json.loads(proc.stderr.strip().splitlines()[-1])
    assert set(loaded) == PERMITTED, loaded


def test_the_verifier_source_does_not_import_a_primary_reducer():
    """Structural, so the guard cannot be removed and the import added."""
    src = VERIFIER.read_text(encoding="utf-8")
    body = src.partition("def main()")[2]
    for forbidden in ("agent_substrate.scheduler", "agent_substrate.governed_tasks",
                      "agent_substrate.store", "agent_substrate.audit"):
        assert f"import {forbidden}" not in body


def test_it_runs_in_a_different_process(log, tmp_path):
    """Not a function call wearing the word 'independent'."""
    marker = tmp_path / "pid.json"
    proc = subprocess.run(
        [sys.executable, str(VERIFIER), str(log.path), "--root", str(ROOT)],
        capture_output=True, text=True, cwd=str(ROOT))
    assert proc.returncode == 0
    doc = json.loads(proc.stdout)
    assert doc["ok"] and doc["events_replayed"] == 3
    marker.write_text("ok", encoding="utf-8")


# --------------------------------------------------------------------------
# A crashed verifier is not a pass
# --------------------------------------------------------------------------

def test_a_log_with_findings_is_refused(log):
    """A forged record makes the independent process say no."""
    log.append(actor="mallory", action="record.transition", target="r0",
               payload={"record_id": "r0", "src": "PROMOTED",
                        "dst": "SUPERSEDED", "policy_id": "p"})
    v = verify_in_separate_process(log.path, root=ROOT)
    assert not v.ok
    assert v.exit_status == EXIT_FINDINGS
    assert v.findings
    with pytest.raises(SeparateVerificationFailed):
        v.raise_if_bad()


def test_a_transition_the_second_reader_refuses_is_a_finding(log):
    """It was not (S2-2). The child counted the second reader's anomalies
    and dropped what it REFUSES: a transition the state machine would not
    take is recorded as unauthorized, not as an anomaly. r0 taken PROPOSED
    -> PROMOTED, an edge the machine does not have, read as a clean log in
    the separate process while the second reader refused it in-process."""
    log.append(actor="mallory", action="record.transition", target="r0",
               payload={"record_id": "r0", "src": "PROPOSED",
                        "dst": "PROMOTED", "role": "PROMOTER",
                        "evidence": {}, "policy_id": None,
                        "stale_reason": None, "edge_reason": "",
                        "idempotency_key": None})
    v = verify_in_separate_process(log.path, root=ROOT)
    assert not v.ok and v.exit_status == EXIT_FINDINGS, v.reason
    assert any("PROPOSED -> PROMOTED" in f for f in v.findings), v.findings


def test_a_task_record_the_second_reader_refuses_is_a_finding(gov):
    """The same for the task reader: an execution record appended after the
    verdict, by a party that holds no lease, would rename who executed work
    already judged. The task reader refuses it; the separate process
    reported the log clean."""
    run = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov))
    assert run.state is TaskState.VERIFIED
    _, events = EventLog(gov.log.path).read_verified()
    done = [e for e in events if e.action == "task.execution"][-1]
    gov.log.append(actor="mallory", action="task.execution",
                   target=done.target, payload=dict(done.payload))
    v = verify_in_separate_process(gov.log.path, root=ROOT)
    assert not v.ok and v.exit_status == EXIT_FINDINGS, v.reason
    assert any("execution record while VERIFIED" in f for f in v.findings), \
        v.findings


def test_an_unreadable_log_is_refused(tmp_path):
    bad = tmp_path / "not-a-log.jsonl"
    bad.write_text("{ this is not json\n", encoding="utf-8")
    v = verify_in_separate_process(bad, root=ROOT)
    assert not v.ok
    assert v.exit_status == EXIT_UNREADABLE


def test_a_missing_verifier_is_refused_rather_than_skipped(log, tmp_path):
    """A verifier that is not there has not agreed with anything."""
    empty = tmp_path / "no-tools"
    (empty / "tools").mkdir(parents=True)
    v = verify_in_separate_process(log.path, root=empty)
    assert not v.ok
    assert "has not agreed with anything" in v.reason


def test_a_verifier_that_cannot_start_is_refused(log):
    v = verify_in_separate_process(
        log.path, root=ROOT, python="/nonexistent/python")
    assert not v.ok
    assert "could not be started" in v.reason


def test_a_timeout_is_refused_not_ignored(log, monkeypatch):
    """A verifier that hangs is one that never says no."""
    real = subprocess.run

    def _slow(*a, **kw):
        raise subprocess.TimeoutExpired(cmd=a[0] if a else "?", timeout=0.01)

    monkeypatch.setattr(subprocess, "run", _slow)
    v = verify_in_separate_process(log.path, root=ROOT, timeout_s=0.01)
    assert not v.ok
    assert "never says no" in v.reason
    monkeypatch.setattr(subprocess, "run", real)


def test_an_unparseable_answer_is_not_a_verdict(log, monkeypatch):
    class _Proc:
        returncode = 0
        stdout = "this is not json"
        stderr = ""

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: _Proc())
    v = verify_in_separate_process(log.path, root=ROOT)
    assert not v.ok
    assert "not a verdict" in v.reason


def _answers(monkeypatch, stdout: str, returncode: int = 0) -> None:
    class _Proc:
        stderr = ""

    _Proc.stdout, _Proc.returncode = stdout, returncode
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: _Proc())


@pytest.mark.parametrize("answer, why", [
    ('{"ok": "no", "head_seq": 2, "events_replayed": 3}',
     "while reporting ok='no'"),
    ("null", "an unparseable verdict is not a verdict"),
    ('["ok"]', "an unparseable verdict is not a verdict"),
    ('{"ok": true, "head_seq": "2"}', "read the log through seq -1"),
    ('{"ok": true, "head_seq": true}', "read the log through seq -1"),
    ('{"ok": true, "head_seq": 1}', "read the log through seq 1, and was "
                                    "asked about it through seq 2"),
    ('{"ok": true}', "it has confirmed nothing of what it did not read"),
    # AUD-387: as far as it was asked, and nothing done
    ('{"ok": true, "head_seq": 2}', "that it replayed 0 of its 3 events"),
    ('{"ok": true, "head_seq": 2, "events_replayed": 2}',
     "that it replayed 2 of its 3 events; it has confirmed nothing of the "
     "others"),
    ('{"ok": true, "head_seq": 2, "events_replayed": true}',
     "that it replayed 0 of its 3 events"),
])
def test_an_answer_that_is_no_verdict_is_refused_and_does_not_raise(
        log, monkeypatch, answer, why):
    """AUD-279. A child that answers in another shape, or that read less than
    the log held when it was asked, has confirmed nothing. Nor has one that
    says it replayed less than that (AUD-387)."""
    _answers(monkeypatch, answer)
    v = verify_in_separate_process(log.path, root=ROOT)
    assert not v.ok and why in v.reason, v.reason


def test_a_child_that_crashed_is_told_by_its_status(log, monkeypatch):
    """Whatever it had answered before."""
    _answers(monkeypatch, '{"ok": true, "head_seq": 2}', 9)
    v = verify_in_separate_process(log.path, root=ROOT)
    assert not v.ok and "exited 9" in v.reason, v.reason


def test_an_answer_about_every_record_there_was_is_taken(log, monkeypatch):
    """CONTROL: the log may have grown since, and the child read more."""
    for head in (2, 5):
        _answers(monkeypatch, json.dumps({"ok": True, "head_seq": head,
                                          "events_replayed": head + 1}))
        v = verify_in_separate_process(log.path, root=ROOT)
        assert v.ok and (v.head_seq, v.events_replayed) == (head, head + 1)


def test_findings_that_are_no_list_are_not_read_as_one(log, monkeypatch):
    _answers(monkeypatch, json.dumps({"ok": False, "findings": "broken"}),
             EXIT_FINDINGS)
    v = verify_in_separate_process(log.path, root=ROOT)
    assert (v.ok, v.findings) == (False, ())


def test_a_relative_path_is_the_callers(log, monkeypatch):
    """AUD-279. The child stands in the repository's directory, and looked
    there for the path as its caller wrote it. No log was there, a history
    with no records has no anomalies, and the log was called clean."""
    monkeypatch.chdir(log.path.parent)
    v = verify_in_separate_process(log.path.name, root=ROOT)
    assert v.ok and v.head_seq == 2, v
    log.append(actor="mallory", action="record.transition", target="r0",
               payload={"record_id": "r0", "src": "PROPOSED",
                        "dst": "PROMOTED", "role": "PROMOTER",
                        "evidence": {}})
    v = verify_in_separate_process(log.path.name, root=ROOT)
    assert not v.ok and v.exit_status == EXIT_FINDINGS, v


def test_a_relative_root_and_interpreter_are_the_callers(
        log, tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT.parent)
    v = verify_in_separate_process(log.path, root=Path(ROOT.name))
    assert v.ok, v
    here = tmp_path / "python-here"
    here.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    here.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    v = verify_in_separate_process(log.path, root=ROOT,
                                   python="./python-here")
    assert v.ok, v


def test_a_log_that_is_not_there_is_refused(tmp_path):
    """By the caller, and by the program whoever runs it."""
    v = verify_in_separate_process(tmp_path / "none.jsonl", root=ROOT)
    assert not v.ok and v.exit_status is None
    assert "a history nobody found has not been verified" in v.reason
    p = subprocess.run([sys.executable, str(VERIFIER),
                        str(tmp_path / "none.jsonl")], capture_output=True,
                       text=True, timeout=120)
    assert p.returncode == EXIT_UNREADABLE
    assert json.loads(p.stdout)["ok"] is False
    assert "there is no log at" in json.loads(p.stdout)["reason"]


def test_a_log_whose_last_line_is_no_record_is_the_childs_to_refuse(log):
    with open(log.path, "ab") as fh:
        fh.write(b"[1]\n")
    v = verify_in_separate_process(log.path, root=ROOT)
    assert not v.ok and v.exit_status in (EXIT_FINDINGS, EXIT_UNREADABLE), v


def test_exit_zero_with_ok_false_is_refused(log, monkeypatch):
    """A status and a verdict that disagree are not evidence."""
    class _Proc:
        returncode = 0
        stdout = json.dumps({"ok": False, "reason": "something"})
        stderr = ""

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: _Proc())
    v = verify_in_separate_process(log.path, root=ROOT)
    assert not v.ok
    assert "disagree" in v.reason


def test_an_unexpected_exit_status_is_a_crashed_verifier(log, monkeypatch):
    class _Proc:
        returncode = 139
        stdout = json.dumps({"ok": False})
        stderr = "Segmentation fault"

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: _Proc())
    v = verify_in_separate_process(log.path, root=ROOT)
    assert not v.ok
    assert "crashed verifier is not a pass" in v.reason


def test_the_import_guard_status_says_the_verifier_is_wrong(log, monkeypatch):
    """Not a log finding. It sends an operator to a different place."""
    class _Proc:
        returncode = EXIT_IMPORT_GUARD
        stdout = json.dumps({"ok": False, "reason": "import guard: nope"})
        stderr = ""

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: _Proc())
    v = verify_in_separate_process(log.path, root=ROOT)
    assert not v.ok
    assert "its agreement would have meant nothing" in v.reason


# --------------------------------------------------------------------------
# The production caller
# --------------------------------------------------------------------------

def test_a_governed_run_records_the_independent_verdict(gov):
    run = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov))
    assert run.state is TaskState.VERIFIED

    recs = [e.payload for e in gov.log.read()
            if e.action == ACT_SEPARATE_VERIFY]
    assert len(recs) == 1, "the governed run did not consult another process"
    assert recs[0]["ok"] and recs[0]["exit_status"] == 0
    assert recs[0]["events_replayed"] > 0


def test_a_verifier_that_did_not_finish_refuses_that_run_and_no_other(
        gov, monkeypatch):
    """AUD-388, the reproducer. One verification timed out, on a machine that
    was busy. The run was refused, as it must be, and so was every run after
    it, each by its own verification, which found an anomaly in the record of
    the one that had not finished."""
    import agent_substrate.separate_verify as V
    real = subprocess.run

    def hangs(argv, *a, **kw):
        if str(VERIFIER) in map(str, argv):
            raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
        return real(argv, *a, **kw)

    with monkeypatch.context() as m:
        m.setattr(V.subprocess, "run", hangs)
        refused = gov.run(tool_id="stage10.emit_artifact",
                          inputs=_inputs(gov))
    assert refused.state is TaskState.REJECTED
    assert "did not finish within" in refused.reason
    after = gov.run(tool_id="stage10.emit_artifact",
                    inputs={**_inputs(gov), "name": "after.json"})
    assert after.state is TaskState.VERIFIED, after.reason
    assert verify_in_separate_process(gov.log.path, root=ROOT).ok


def test_a_run_is_REJECTED_when_the_independent_process_refuses(
        gov, monkeypatch):
    """The verdict is load-bearing, not decorative.

    A verifier whose answer changes nothing is a log line, and this project
    has a name for those.
    """
    import agent_substrate.governed_tasks as G

    monkeypatch.setattr(
        G, "verify_in_separate_process",
        lambda *a, **kw: SeparateVerification(
            ok=False, exit_status=1, reason="a forged transition at seq 9"))

    run = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov))

    assert run.state is TaskState.REJECTED
    assert "independent process verification refused" in run.reason
    assert "forged transition at seq 9" in run.reason


def test_the_refusal_is_recorded_even_when_it_refuses(gov, monkeypatch):
    """'The independent verifier said no' is exactly the fact an auditor
    must be able to find."""
    import agent_substrate.governed_tasks as G

    monkeypatch.setattr(
        G, "verify_in_separate_process",
        lambda *a, **kw: SeparateVerification(
            ok=False, exit_status=2, reason="unreadable"))
    gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov))

    recs = [e.payload for e in gov.log.read()
            if e.action == ACT_SEPARATE_VERIFY]
    assert recs and recs[-1]["ok"] is False
    assert recs[-1]["exit_status"] == 2


def test_a_crashed_verifier_does_not_produce_a_verified_run(gov, monkeypatch):
    import agent_substrate.governed_tasks as G

    monkeypatch.setattr(
        G, "verify_in_separate_process",
        lambda *a, **kw: SeparateVerification(
            ok=False, exit_status=139, reason="a crashed verifier is not a pass"))
    run = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov))
    assert run.state is not TaskState.VERIFIED


# ---- AUD-029: the separate process's evidence reader ---------------------
# Its names come from the log being verified. The primary store refuses a
# name that is no digest before building a path, reads only a regular file
# without following a link or waiting on a FIFO, and bounds what it reads;
# the separate process, which may not import the store, now says the same.
# No case below names a device: before the fix, one would have been read
# until memory ran out.

def _separate_reader():
    import importlib.util
    spec = importlib.util.spec_from_file_location("independent_verify_029",
                                                  VERIFIER)
    iv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(iv)
    return iv


#: 64 characters, no digest: ``..`` and a tail that leads out of the store
CRAFTED = ".." + "./" * 28 + "/probe"


@pytest.mark.parametrize("name", [CRAFTED, "..probe", "AB" * 32, "g" * 64,
                                  "ab"])
def test_the_separate_reader_builds_no_path_from_a_name_that_is_no_digest(
        tmp_path, name):
    assert len(CRAFTED) == 64
    (tmp_path / "probe").write_bytes(b"outside the store")
    (tmp_path / "store").mkdir()
    reader = _separate_reader()._FileEvidence(str(tmp_path / "store"))
    with pytest.raises(ValueError, match="not a digest"):
        reader.get(name)


def test_the_separate_reader_reads_a_regular_file_and_nothing_else(tmp_path):
    import hashlib
    import os
    store = tmp_path / "store"
    data = b"a blob"
    dg = hashlib.sha256(data).hexdigest()
    (store / dg[:2]).mkdir(parents=True)
    (store / dg[:2] / dg[2:]).write_bytes(data)
    reader = _separate_reader()._FileEvidence(str(store))
    assert reader.get(dg) == data
    # a FIFO under a digest's name is refused at once, not waited on
    fifo = "f" * 64
    (store / "ff").mkdir()
    os.mkfifo(store / "ff" / fifo[2:])
    with pytest.raises(ValueError, match="not a regular file"):
        reader.get(fifo)
    # a link under a digest's name is not followed
    link = "e" * 64
    (store / "ee").mkdir()
    (store / "ee" / link[2:]).symlink_to(store / dg[:2] / dg[2:])
    with pytest.raises(OSError):
        reader.get(link)


def test_the_separate_reader_reads_no_more_than_a_blob(tmp_path, monkeypatch):
    import hashlib
    iv = _separate_reader()
    store = tmp_path / "store"
    data = b"longer than the bound"
    dg = hashlib.sha256(data).hexdigest()
    (store / dg[:2]).mkdir(parents=True)
    (store / dg[:2] / dg[2:]).write_bytes(data)
    monkeypatch.setattr(iv, "MAX_BLOB_BYTES", 4)
    with pytest.raises(ValueError, match="larger than a blob"):
        iv._FileEvidence(str(store)).get(dg)


def test_the_second_reader_asks_no_store_for_a_name_that_is_no_digest():
    from agent_substrate import reconstruct as RC
    asked = []

    class Spy:
        def get(self, name):
            asked.append(name)
            return b""

    assert RC._resolves(Spy(), CRAFTED) is False
    assert RC._resolves(Spy(), "AB" * 32) is False
    assert asked == []
