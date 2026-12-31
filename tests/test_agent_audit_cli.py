"""The read-only auditor, exercised by BEHAVIOUR rather than by presence.

A command that exists is not a command that works. Every test here runs the
tool the way an operator would -- on a real governed history and on a forged
one -- and checks three things a committed auditor has to get right:

  * it answers the question,
  * it reports a finding in the EXIT STATUS, not only in prose nobody pipes,
  * and it does not touch the log.

The last one is asserted by hashing the file before and after every single
command, because "read-only" is exactly the kind of property that is true
when written and quietly false two refactors later -- and an auditor that
mutates the history it is auditing has destroyed the evidence it was called
to preserve.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

sys.path.insert(0, str(ROOT / "tools"))
import audit_log as CLI  # noqa: E402

from agent_substrate.authority import Role, State  # noqa: E402
from agent_substrate.canonical import (  # noqa: E402
    canonical_bytes, digest_bytes)
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.audit import one_line  # noqa: E402
from agent_substrate.governed_tasks import (  # noqa: E402
    ACT_TASK_TRANSITION, SUBMITTER_ID, VERIFIER_ID, WORKER_ID,
    GovernedTasks,
)

from agent_substrate.store import (  # noqa: E402
    ACT_CREATE, ACT_TRANSITION, AuthorityStore)

WS = "verification/stage10/_pytest_auditcli"


@pytest.fixture()
def governed(request):
    """A real governed run, so the tool is tested on production shapes."""
    name = request.node.name.replace("/", "_")[:60]
    base = ROOT / WS / name
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True)
    g = GovernedTasks(root=ROOT, log=EventLog(base / "log.jsonl"),
                        evidence=EvidenceStore(base / "evidence"))
    g.out_rel = f"{WS}/{name}/out"
    run = g.run(tool_id="stage10.emit_artifact",
                inputs={"out_dir": g.out_rel, "name": "a.json",
                        "payload": {"v": 1}},
                submitter=SUBMITTER_ID, worker=WORKER_ID,
                verifier=VERIFIER_ID)
    yield g, run
    if base.exists():
        shutil.rmtree(base)


@pytest.fixture()
def forged(tmp_path):
    """One actor moving a task end to end, naming a ghost as its executor."""
    log = EventLog(tmp_path / "log.jsonl")
    tid = "t-forged"
    dg = digest_bytes(b"a result nobody produced")

    def tr(src, dst, role, **extra):
        payload = {"task_id": tid, "src": src, "dst": dst, "role": role}
        payload.update(extra)
        log.append(actor="mallory", action=ACT_TASK_TRANSITION, target=tid,
                   payload=payload)

    log.append(actor="mallory", action="task.create", target=tid,
               payload={"task_id": tid, "tool_id": "probe",
                        "submitter": "mallory", "inputs_digest": dg})
    tr("CREATED", "VALIDATED", "SUBMITTER")
    tr("VALIDATED", "QUEUED", "SCHEDULER")
    tr("QUEUED", "LEASED", "WORKER",
       lease={"lease_id": "L1", "holder": "mallory", "granted_seq": 3,
              "expires_after_seq": 9999})
    tr("LEASED", "EXECUTING", "WORKER", lease_id="L1")
    log.append(actor="mallory", action="task.execution", target=tid,
               payload={"task_id": tid, "result_digest": dg,
                        "outcome": "COMPLETED", "tool_id": "probe"})
    tr("EXECUTING", "COMPLETED", "WORKER", lease_id="L1",
       executed_by="a-ghost", result_digest=dg)
    tr("COMPLETED", "VERIFIED", "VERIFIER")
    return log, tid


def _run(log_path, *argv, capsys=None):
    """In-process, so a finding is a return value rather than a stack trace."""
    return CLI.main([str(log_path), *argv])


#: Every command the tool has: the last two name what they ask about, which
#: _asked fills in from the history.
ALL_COMMANDS = [
    ("verify",), ("subjects",), ("actors",), ("gaps",), ("replay",),
    ("decisions",), ("decisions", "--all"), ("decisions", "--denied"),
    ("timeline",), ("explain", "THE TASK"), ("decision", "THE DECISION"),
]


def _asked(gov, run, argv) -> tuple:
    seq = next(e.seq for e in gov.log.read() if e.action == "policy.decision")
    return tuple({"THE TASK": run.task_id, "THE DECISION": str(seq)}.get(a, a)
                 for a in argv)


def test_every_command_is_asked_about():
    assert {argv[0] for argv in ALL_COMMANDS} == set(CLI.COMMANDS)


# --- it answers ------------------------------------------------------------

@pytest.mark.parametrize("argv", ALL_COMMANDS)
def test_every_command_answers_on_a_real_governed_history(governed, argv,
                                                          capsys):
    gov, run = governed
    assert _run(gov.log.path, *_asked(gov, run, argv)) == CLI.OK, argv
    out = capsys.readouterr().out
    if argv == ("decisions", "--denied"):
        assert not out.strip(), "nothing was denied in this history"
    else:
        assert out.strip(), f"{argv} printed nothing"


def test_explain_renders_the_chain_of_a_verified_task(governed, capsys):
    gov, run = governed
    assert _run(gov.log.path, "explain", run.task_id) == CLI.OK
    out = capsys.readouterr().out
    assert "VERIFIED" in out
    assert "ran stage10.emit_artifact" in out
    assert "PROVENANCE GAPS" not in out


def test_a_governed_history_has_no_gaps_and_the_replay_agrees(governed,
                                                              capsys):
    gov, _ = governed
    assert _run(gov.log.path, "gaps") == CLI.OK
    assert "no provenance gaps" in capsys.readouterr().out
    assert _run(gov.log.path, "replay") == CLI.OK
    assert "found nothing to report" in capsys.readouterr().out


def test_the_json_form_is_actually_machine_readable(governed, capsys):
    """A --json flag that emits prose is worse than no flag."""
    gov, run = governed
    assert _run(gov.log.path, "--json", "explain", run.task_id) == CLI.OK
    rec = json.loads(capsys.readouterr().out)
    assert rec["subject"] == run.task_id
    assert rec["outcome"] == "VERIFIED"
    assert rec["complete"] is True
    assert [s["seq"] for s in rec["steps"]] == sorted(
        s["seq"] for s in rec["steps"]), "steps must be in log order"


def test_decisions_names_the_rule_that_decided(governed, capsys):
    gov, _ = governed
    assert _run(gov.log.path, "decisions", "--all") == CLI.OK
    out = capsys.readouterr().out
    decided = [e.payload["decision"] for e in gov.log.read()
               if e.action == "policy.decision"]
    assert decided and all(
        f"ALLOW {d['request']['action']} on " in out and
        f"under stage10.governed@1 [{d['rule_id']}]" in out
        for d in decided), out


# --- it reports findings in the EXIT STATUS --------------------------------

def test_a_forged_history_is_a_finding_not_a_clean_report(forged, capsys):
    """The whole point. A tool that printed this and exited 0 would be run
    in a pipeline that ignored it."""
    log, tid = forged
    assert _run(log.path, "gaps") == CLI.FINDING
    out = capsys.readouterr().out
    assert "executor and verifier are both 'mallory'" in out


def test_the_replay_reports_what_it_refused(forged, capsys):
    log, _ = forged
    assert _run(log.path, "replay") == CLI.FINDING
    out = capsys.readouterr().out
    assert "would be refused today" in out
    assert "0 verified" in out


def _policy_history(tmp_path, **over):
    """A policy, and one decision under it that says ``over``."""
    from agent_substrate.canonical import digest
    from agent_substrate.policy import (Effect, PolicyRequest, PolicyStore,
                                        document, rule)
    log = EventLog(tmp_path / "log.jsonl")
    doc = document(policy_id="p", version=1, rules=[rule(
        rule_id="r", effect=Effect.ALLOW, actions=["read"],
        subjects=["ann"], roles=["*"], resources=["x"])])
    PolicyStore(log).load().publish(doc, actor="owner")
    made = {**doc.evaluate(PolicyRequest(
        action="read", subject="mallory", role="A",
        resource="x")).to_record(), **over}
    seq = log.append(actor="gate", action="policy.decision", target="p",
                     payload={"decision": made, "decision_digest": digest(
                         {k: v for k, v in made.items() if k != "at_seq"})}
                     ).seq
    return log, seq


#: An ALLOW that the policy of the history does not give.
AN_ALLOW = {"allowed": True, "effect": "ALLOW", "rule_id": "r",
            "reason": "allowed by rule r"}


@pytest.mark.parametrize("over, said", [(AN_ALLOW, True), ({}, False)],
                         ids=["forged", "control"])
def test_the_replay_asks_every_ledger_s_reader(tmp_path, capsys, over, said):
    """AUD-365. It asked the records' reader and the tasks'. The third reads
    every other ledger's records, refused this decision, and was not asked:
    "the independent replay found nothing to report", and an exit of 0."""
    log, seq = _policy_history(tmp_path, **over)
    assert _run(log.path, "replay") == (CLI.FINDING if said else CLI.OK)
    out = capsys.readouterr().out
    assert (f"FINDING: seq {seq}: a decision the rules of 'p' do not give"
            in out) is said
    assert ("found nothing to report" in out) is not said
    assert "and the rest: 2 events replayed" in out
    assert _run(log.path, "--json", "replay") == (
        CLI.FINDING if said else CLI.OK)
    subs = json.loads(capsys.readouterr().out)["subsystems"]
    assert (subs["replayed"], bool(subs["anomalies"])) == (2, said)


@pytest.mark.parametrize("value, said", [(1.0e6, True), (350.0, False)],
                         ids=["forged", "control"])
def test_the_replay_reads_the_bundle_that_an_observation_is_of(
        tmp_path, capsys, value, said):
    """AUD-372. It was given the evidence for a result's admission, and did
    not ask with it whether what was observed is what the result says."""
    import test_research_ledger as LR
    w = LR.World(tmp_path)
    w.verified(parameters=LR.POINT, report=LR.FOUND)
    LR._append_observation(w, **LR._says(value=value))
    assert _run(w.log.path, "replay", "--evidence", str(w.evidence.root)) \
        == (CLI.FINDING if said else CLI.OK)
    out = capsys.readouterr().out
    assert ("that says its values are" in out) is said
    assert ("found nothing to report" in out) is not said


@pytest.mark.parametrize("state, said", [("PROMOTED", True),
                                         ("PROPOSED", False)],
                         ids=["forged", "control"])
def test_the_replay_holds_a_checkpoints_anchor_to_the_history(
        tmp_path, capsys, state, said):
    """AUD-378. The log's own record vouches for the state of every record
    before it, and the auditor asked nothing of what it vouches for."""
    log, blobs = EventLog(tmp_path / "log.jsonl"), EvidenceStore(
        tmp_path / "evidence")
    store = AuthorityStore(log, evidence=blobs).load()
    store.create(record_id="r1", kind="claim", proposer="ann", evidence={})
    snap = store.snapshot()
    snap["records"]["r1"]["state"] = state
    log.append(actor="mal", action="checkpoint.state", target="seq:0",
               payload={"through_seq": 0, "head_hash": log.read()[0].hash,
                        "state_digest": blobs.put(canonical_bytes(snap))})
    for given, asked in ((("--evidence", str(blobs.root)), 1), ((), 0)):
        said_here = said and bool(given)
        assert _run(log.path, "--json", "replay", *given) == (
            CLI.FINDING if said_here else CLI.OK)
        records = json.loads(capsys.readouterr().out)["records"]
        assert records["anchors_asked"] == asked
        assert [f"['r1']['state'] is '{state}'" in a
                for a in records["anomalies"]] == [True] * said_here


@pytest.mark.parametrize("over, said", [(AN_ALLOW, True), ({}, False)],
                         ids=["forged", "control"])
def test_the_sweep_asks_about_each_decision(tmp_path, capsys, over, said):
    """AUD-366. It went over the tasks and the records, and said that this
    history had no provenance gaps."""
    log, seq = _policy_history(tmp_path, **over)
    assert _run(log.path, "gaps") == (CLI.FINDING if said else CLI.OK)
    out = capsys.readouterr().out
    assert out.startswith(f"policy decision@{seq}: ALLOW\n    - the second "
                          "reader: " if said else "no provenance gaps\n")
    assert _run(log.path, "decision", str(seq)) == (
        CLI.FINDING if said else CLI.OK)


def test_an_admission_nobody_could_decide_is_a_finding(tmp_path, capsys):
    """A scientific result that the log walked into VERIFIED, and no store to
    read what it cites. The replay leaves it where the log put it and decides
    nothing: a command that succeeded would have it taken for admitted."""
    log = EventLog(tmp_path / "log.jsonl")
    store = AuthorityStore(log).load()
    store.create(record_id="r1", kind="scientific_result", proposer="ann",
                 evidence={"result_bundle": digest_bytes(b"a bundle")})
    store.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="bob",
                     role=Role.VERIFIER)
    # recorded around the store, which decides no admission without evidence
    log.append(actor="bob", action=ACT_TRANSITION, target="r1", payload={
        "record_id": "r1", "src": "UNDER_REVIEW", "dst": "VERIFIED",
        "role": "VERIFIER", "stale_reason": None, "edge_reason": "",
        "evidence": {"verification_report": digest_bytes(b"a report")},
        "policy_id": None, "idempotency_key": None,
        "admission_policy": "scientific_result.admission/1"})
    assert _run(log.path, "replay") == CLI.FINDING
    out = capsys.readouterr().out
    assert "scientific admission: r1 UNVERIFIABLE" in out
    assert "FINDING: seq 2: r1 -> VERIFIED: no evidence store was given" in out


def test_explaining_the_forged_task_is_also_a_finding(forged, capsys):
    log, tid = forged
    assert _run(log.path, "explain", tid) == CLI.FINDING
    assert "PROVENANCE GAPS" in capsys.readouterr().out


def test_a_broken_chain_is_a_finding_from_every_command(governed, capsys):
    """And it must not look like the tool falling over.

    A traceback and a finding are read very differently by whoever is on
    call, and only one of them is this tool working.
    """
    gov, run = governed
    commands = [_asked(gov, run, argv) for argv in ALL_COMMANDS
                if argv != ("verify",)]
    lines = gov.log.path.read_text().splitlines()
    rec = json.loads(lines[1])
    rec["payload"]["note"] = "tampered"
    lines[1] = json.dumps(rec, sort_keys=True, separators=(",", ":"))
    gov.log.path.write_text("\n".join(lines) + "\n")

    assert _run(gov.log.path, "verify") == CLI.FINDING
    assert "BROKEN" in capsys.readouterr().out
    for argv in commands:
        assert _run(gov.log.path, *argv) == CLI.FINDING, argv
        assert "does not verify" in capsys.readouterr().err


def test_a_question_that_cannot_be_ASKED_is_distinct_from_a_finding(governed):
    """Exit 2, not 1. 'No such task' and 'this task is broken' are different
    answers, and a caller that cannot tell them apart will treat a typo as
    an incident."""
    gov, _ = governed
    assert _run(gov.log.path, "explain", "task-that-does-not-exist") == \
        CLI.CANNOT_ASK
    assert _run(gov.log.path, "decision", "9999") == CLI.CANNOT_ASK
    assert CLI.main([str(ROOT / "no" / "such" / "log.jsonl"), "verify"]) == \
        CLI.CANNOT_ASK


# --- it does not write -----------------------------------------------------

@pytest.mark.parametrize("argv", ALL_COMMANDS)
def test_no_command_modifies_the_log(governed, argv):
    """Hashed before and after, for every command, every time.

    Not a docstring promise: an auditor is run mid-incident by somebody who
    is not certain what they are doing, and the cost of being wrong here is
    the evidence.
    """
    gov, run = governed
    before = hashlib.sha256(gov.log.path.read_bytes()).hexdigest()
    assert _run(gov.log.path, *_asked(gov, run, argv)) == CLI.OK
    after = hashlib.sha256(gov.log.path.read_bytes()).hexdigest()
    assert before == after, f"{argv} modified the log"


def test_the_auditor_writes_nothing_anywhere_beneath_the_log(governed):
    """Not only the log file: no sidecar, no index, no 'audit happened'
    record, no lock left behind."""
    gov, run = governed
    base = gov.log.path.parent
    before = {p: p.stat().st_mtime_ns for p in sorted(base.rglob("*"))
              if p.is_file()}
    for argv in ALL_COMMANDS:
        _run(gov.log.path, *_asked(gov, run, argv))
    after = {p: p.stat().st_mtime_ns for p in sorted(base.rglob("*"))
             if p.is_file()}
    assert set(after) == set(before), (
        f"the auditor created or removed files: "
        f"{set(after) ^ set(before)}")
    assert after == before, "the auditor modified a file it should only read"


def test_the_auditor_appends_no_event_of_its_own(governed):
    gov, run = governed
    n_before = gov.log.verify().count
    for argv in ALL_COMMANDS:
        _run(gov.log.path, *_asked(gov, run, argv))
    assert gov.log.verify().count == n_before


# --- it is a real command, not an importable function ----------------------

def test_it_runs_as_a_subprocess_with_the_documented_exit_codes(governed):
    """The in-process tests above would pass for a module that cannot be
    invoked. This is the interface an operator and a CI step actually use.
    """
    gov, run = governed
    ok = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "audit_log.py"),
         str(gov.log.path), "explain", run.task_id],
        capture_output=True, text=True, timeout=120)
    assert ok.returncode == CLI.OK, ok.stderr
    assert "VERIFIED" in ok.stdout

    missing = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "audit_log.py"),
         str(gov.log.path), "explain", "nope"],
        capture_output=True, text=True, timeout=120)
    assert missing.returncode == CLI.CANNOT_ASK
    assert "no task 'nope'" in missing.stderr


def test_the_workflow_runs_the_auditor_over_the_governed_run():
    """A committed auditor nobody runs is an auditor of nothing.

    The point of this row is not that the file exists; it is that a hosted
    run asks these questions of a real history on every push, and fails when
    the answer is a finding.
    """
    wf = (ROOT / ".github" / "workflows" / "agent-substrate.yml").read_text(
        encoding="utf-8")
    steps = [s for s in wf.split("\n      - ")
             if "LOG=verification/stage10/governed/task_log.jsonl\n" in s]
    assert len(steps) == 1, "no one step reads the governed run's own log"
    asked = {ln.split('"$LOG"', 1)[1].split()[0]
             for ln in steps[0].splitlines()
             if ln.strip().startswith("uv run python tools/audit_log.py ")}
    assert asked == {"verify", "gaps", "replay", "decisions"}, asked


# ---- AUD-349: what a name may do to a report ---------------------------------

#: What a writer may call a record, and what each does to a page that shows it
#: as it is: a line that no record says, a line taken back, a line that is read
#: the other way round, and text that UTF-8 does not hold.
NAMES = {
    "a line of its own": "r1\nseq 99    bob                record.create"
                         "          r9",
    "a line taken back": "r1\x1b[1A\x1b[2K",
    "read backwards": "r1\u202e",
    "no text": "r1\ud800",
}
#: Every command, over the record of that name.
ASKED = [["verify"], ["subjects"], ["actors"], ["gaps"],
         ["explain", "NAME", "--kind", "record"], ["decisions", "--all"],
         ["timeline"], ["replay"]]


def _named(tmp_path, name):
    """A record of that name, by a party of that name, and one that cannot
    be explained whole, whose anomaly names it."""
    log = EventLog(tmp_path / "named.jsonl")
    AuthorityStore(log, evidence=EvidenceStore(
        tmp_path / "evidence")).load().create(
            record_id=name, kind="claim", proposer=name)
    log.append(actor=name, action=ACT_CREATE, target=name,
               payload={"record_id": name})
    return log


@pytest.mark.parametrize("name", NAMES.values(), ids=list(NAMES))
@pytest.mark.parametrize("argv", ASKED, ids=[a[0] for a in ASKED])
def test_a_name_in_the_log_writes_no_line_of_the_report(tmp_path, capsys,
                                                       name, argv):
    log = _named(tmp_path, name)
    argv = [name if a == "NAME" else a for a in argv]
    assert CLI.main([str(log.path), *argv]) in (CLI.OK, CLI.FINDING)
    said = capsys.readouterr().out
    assert said.endswith("\n")
    lines = said[:-1].split("\n")
    assert all(line.isprintable() for line in lines), said
    assert not [x for x in lines if x.startswith("seq 99")]
    if argv[0] == "timeline":
        assert [x.split()[:2] for x in lines] == [["seq", "0"], ["seq", "1"]]
    if argv[0] in ("subjects", "actors"):
        assert len(lines) == 1 and one_line(name) in lines[0]


def test_control_the_report_shows_an_ordinary_name_as_it_is(tmp_path, capsys):
    log = _named(tmp_path, "Zoë's record: 40 K")
    assert CLI.main([str(log.path), "subjects"]) == CLI.OK
    assert capsys.readouterr().out == "Zoë's record: 40 K\n"


def test_an_explanation_gives_each_thing_it_says_one_line(tmp_path):
    from agent_substrate.audit import AuditIndex
    name = NAMES["a line of its own"]
    e = AuditIndex.from_log(_named(tmp_path, name)).explain_record(name)
    assert e.steps and e.gaps
    # its subject, its steps, the word before its gaps, and its gaps
    assert len(e.render().split("\n")) == 2 + len(e.steps) + len(e.gaps)
