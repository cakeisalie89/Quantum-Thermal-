"""Ledger follow-up A: the audit trail, read a second time.

Seven durable actions had no independent reader: ``agent.message``,
``file.read``, ``network.result``, ``secret.access``, ``secret.provision``,
``task.reexecution`` and ``task.separate_verification`` (the ledger said
nine; ``agent.claim`` and ``task.compensation`` had readers since D-2026-29 --
D-2026-84). Each records what HAPPENED and changes nothing any reducer
permits, which the identity inventory says with a reason per action. This
module holds both halves of that:

* each has a second reader now, in ``agent_substrate/reconstruct.py``: records
  its writer produced read clean (control), and a record its writer could
  not have produced is a finding, case by case;
* a forged record of each kind -- one every primary reader accepts, so it
  reaches the log's readers intact -- moves no authority-bearing view, and
  the second reader names it.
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

from agent_substrate import reconstruct as rc  # noqa: E402
from agent_substrate.agents import (  # noqa: E402
    AgentDirectory, AgentRole, PrincipalKind, identity,
)
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.governed_model import GovernedModelRuns  # noqa: E402
from agent_substrate.netauth import (  # noqa: E402
    grant as net_grant, NetworkAuthority, NetworkError, NetworkRequest,
    parse_target,
)
from agent_substrate.secrets import (  # noqa: E402
    MappingSecretProvider, SecretRef, SecretStore, grant as secret_grant,
)

WS = "verification/stage10/_pytest_audit_actions"
DIGEST = "ab" * 32
ACTOR, TASK, TOOL = "agent-worker-1", "task-1", "fetch.schema"


def _findings(log: EventLog) -> list:
    return (rc.reconstruct_subsystems(log).anomalies
            + rc.reconstruct_tasks(log).anomalies)


# ---- genuine histories ------------------------------------------------------

@pytest.fixture(scope="module")
def governed():
    """A governed history: tasks, capabilities, governed reads, re-executions
    and separate-process verifications, written by the real runner."""
    base = ROOT / WS
    if base.exists():
        shutil.rmtree(base)
    (base / "genuine").mkdir(parents=True)
    g = GovernedModelRuns(root=ROOT,
                          log=EventLog(base / "genuine" / "log.jsonl"),
                          evidence=EvidenceStore(base / "genuine" / "ev"))
    from governed_case import MODEL, PARAMS
    g.propose(**MODEL, parameters=PARAMS,
              out_dir=f"{WS}/genuine/run")
    yield base / "genuine"
    if base.exists():
        shutil.rmtree(base)


def _copy(governed: Path, name: str) -> EventLog:
    dst = governed.parent / name
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir()
    shutil.copy(governed / "log.jsonl", dst / "log.jsonl")
    return EventLog(dst / "log.jsonl")


def _last(log: EventLog, action: str):
    _, events = log.read_verified()
    return [e for e in events if e.action == action][-1]


@pytest.fixture()
def directory(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    d = AgentDirectory(log).load()
    for agent, iid, role in (("proposer", "p1", AgentRole.PROPOSER),
                             ("verifier", "v1", AgentRole.VERIFIER)):
        d.register(identity(agent_id=agent, instance_id=iid,
                            kind=PrincipalKind.AGENT, roles={role}),
                   by="system")
    d.send(message_id="m1", sender_instance="p1", recipient_agent="verifier",
           task_id="t1", subject="please check", body_digest=DIGEST)
    d.send(message_id="m2", sender_instance="v1", recipient_agent="proposer",
           task_id="t1", subject="checked", body_digest=DIGEST,
           in_reply_to="m1")
    d.send(message_id="m1", sender_instance="p1", recipient_agent="verifier",
           task_id="t1", subject="please check", body_digest=DIGEST)
    return log


@pytest.fixture()
def secrets(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    s = SecretStore(log)
    s.register("api-token", "hunter2-super-secret-token-value")
    s.issue(secret_grant(grant_id="sg1", subject=ACTOR, task_id=TASK,
                         tool_id=TOOL, secret_id="api-token",
                         purposes=("call-schema-api",)), actor="owner")
    s.resolve(SecretRef("api-token"), grant_id="sg1", actor=ACTOR,
              task_id=TASK, tool_id=TOOL, purpose="call-schema-api").reveal()
    s.provision(MappingSecretProvider({"db-pass": "correct-horse-battery"}),
                "db-pass")
    return log


def _net_req(url="https://api.example.com/v1/schema"):
    return NetworkRequest(actor=ACTOR, task_id=TASK, tool_id=TOOL,
                          target=parse_target(url, method="GET"),
                          resolved_address=None)


@pytest.fixture()
def network(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    a = NetworkAuthority(log)
    a.issue(net_grant(grant_id="g1", subject=ACTOR, task_id=TASK,
                      tool_id=TOOL, schemes=("https",),
                      hosts=("api.example.com",), ports=(443,),
                      methods=("GET",)), actor="scheduler")
    req = _net_req()
    a.record(req, a.authorize(req), actor=ACTOR)
    a.record_result(req, actor=ACTOR, outcome="OK", status=200,
                    response_digest=DIGEST)
    return log


# ---- controls: what the writers write reads clean ---------------------------

def test_control_a_governed_history_reads_clean(governed):
    log = EventLog(governed / "log.jsonl")
    s, t = rc.reconstruct_subsystems(log), rc.reconstruct_tasks(log)
    assert s.anomalies == [] and t.anomalies == []
    assert s.reads >= 2, "no governed read accepted: the control is vacuous"
    checks = [c for task in t.tasks.values() for c in task["checks"]]
    assert {a for _, a, _ in checks} == {"task.reexecution",
                                         "task.separate_verification"}


def test_control_messages_read_clean(directory):
    s = rc.reconstruct_subsystems(directory)
    assert s.anomalies == []
    assert set(s.messages) == {"m1", "m2"}


def test_control_secret_use_and_provisioning_read_clean(secrets):
    s = rc.reconstruct_subsystems(secrets)
    assert s.anomalies == []
    assert s.secret_uses == 1 and set(s.provisioned) == {"db-pass"}


def test_control_an_answered_request_reads_clean(network):
    s = rc.reconstruct_subsystems(network)
    assert s.anomalies == [] and s.net_results == 1


# ---- agent.message ------------------------------------------------------------

def _message(**over):
    rec = {"message_id": "m9", "sender_instance": "p1",
           "recipient_agent": "verifier", "task_id": "t1",
           "subject": "s", "body_digest": DIGEST, "sent_seq": -1,
           "in_reply_to": None, "delivered_to": []}
    rec.update(over)
    return rec


@pytest.mark.parametrize("actor,rec,why", [
    ("v1", _message(), "was appended by 'v1'"),
    ("p1", _message(body_digest="the whole body"), "other than a digest"),
    ("p1", _message(subject="x" * 201), "subject send() refuses"),
    ("p1", _message(in_reply_to="never-sent"), "which was never sent"),
    ("p1", _message(message_id="m1", subject="something else"),
     "re-sent with ['subject'] changed"),
    ("p1", {**_message(), "priority": "urgent"}, "malformed"),
    ("p1", {k: v for k, v in _message().items() if k != "task_id"},
     "malformed"),
])
def test_a_message_its_writer_could_not_have_sent(directory, actor, rec,
                                                  why):
    directory.append(actor=actor, action="agent.message",
                     target=rec["recipient_agent"], payload={"message": rec})
    found = rc.reconstruct_subsystems(directory).anomalies
    assert len(found) == 1 and why in found[0], found


# ---- file.read ----------------------------------------------------------------

def _forge_read(log, change):
    real = _last(log, "file.read")
    p = json.loads(json.dumps(real.payload))
    actor = change(p) or real.actor
    log.append(actor=actor, action="file.read",
               target=p["request"]["task_id"], payload=p)


def _other_actor(p):
    p["request"]["actor"] = "intruder"
    return "intruder"


@pytest.mark.parametrize("name,change,why", [
    ("unissued", lambda p: p.update(capability_id="cap-never"),
     "this log never issued"),
    ("out-of-scope",
     lambda p: p["request"].update(root_id="elsewhere"),
     "does not permit"),
    ("other-task", lambda p: p["request"].update(task_id="task-other"),
     "does not permit"),
    ("not-the-holder", _other_actor, "does not permit"),
    ("misattributed", lambda p: p["request"].update(actor="intruder"),
     "the reader is who recorded it"),
    ("no-digest", lambda p: p["result"].update(digest=None), "no digest"),
    ("refused-with-bytes", lambda p: p.update(allowed=False),
     "bytes were read that nothing authorized"),
    ("no-verdict", lambda p: p.update(allowed="yes"),
     "whether it was allowed"),
])
def test_a_governed_read_its_writer_could_not_have_recorded(governed, name,
                                                            change, why):
    log = _copy(governed, f"read-{name}")
    _forge_read(log, change)
    found = rc.reconstruct_subsystems(log).anomalies
    assert len(found) == 1 and why in found[0], found


def test_a_read_under_a_lapsed_capability(governed):
    """Every capability in a governed history is issued with an expiry; a
    read recorded after it is a read nothing authorized."""
    log = _copy(governed, "read-lapsed")
    real = _last(log, "file.read")
    cap = rc.reconstruct_subsystems(log).capabilities[
        real.payload["capability_id"]]
    assert isinstance(cap["expires_after_seq"], int) \
        and cap["expires_after_seq"] >= 0
    while log.read_verified()[0].head_seq <= cap["expires_after_seq"]:
        log.append(actor="system", action="memory.status", target="pad",
                   payload={"padding": True})
    log.append(actor=real.actor, action="file.read", target=real.target,
               payload=real.payload)
    found = [f for f in rc.reconstruct_subsystems(log).anomalies
             if "file" in f or "capability" in f]
    assert any("expired after seq" in f for f in found), found


# ---- network.result -----------------------------------------------------------

def test_a_result_with_no_request_behind_it(network):
    req = _net_req("https://api.example.com/v2/other")
    NetworkAuthority(network).record_result(req, actor=ACTOR, outcome="OK",
                                            status=200)
    found = rc.reconstruct_subsystems(network).anomalies
    assert len(found) == 1 and "nobody authorized" in found[0], found


def test_one_request_answers_once(network):
    req = _net_req()
    NetworkAuthority(network).record_result(req, actor=ACTOR, outcome="OK")
    found = rc.reconstruct_subsystems(network).anomalies
    assert len(found) == 1 and "nobody authorized" in found[0], found


def test_a_refused_request_answers_nothing(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    a = NetworkAuthority(log)
    req = _net_req()
    decision = a.authorize(req)
    assert decision.allowed is False
    a.record(req, decision, actor=ACTOR)
    a.record_result(req, actor=ACTOR, outcome="OK", status=200)
    found = rc.reconstruct_subsystems(log).anomalies
    assert len(found) == 1 and "nobody authorized" in found[0], found


def test_another_actor_cannot_answer_my_request(network):
    req = _net_req()
    NetworkAuthority(network).record_result(req, actor="somebody-else",
                                            outcome="OK")
    found = rc.reconstruct_subsystems(network).anomalies
    assert len(found) == 1 and "'somebody-else'" in found[0], found


def test_a_response_digest_must_be_a_digest(network):
    req = _net_req()
    a = NetworkAuthority(network)
    a.record(req, a.authorize(req), actor=ACTOR)
    before = network.path.read_bytes()
    with pytest.raises(NetworkError, match="recorded by its digest"):
        a.record_result(req, actor=ACTOR, outcome="OK",
                        response_digest="the response body")
    assert network.path.read_bytes() == before
    network.append(actor=ACTOR, action="network.result", target=req.task_id,
                   payload={"target": req.target.to_record(), "outcome": "OK",
                            "status": None,
                            "response_digest": "the response body"})
    found = rc.reconstruct_subsystems(network).anomalies
    assert len(found) == 1 and "not a digest" in found[0], found


# ---- secret.access and secret.provision ---------------------------------------

def _use(**over):
    p = {"secret_id": "api-token", "grant_id": "sg1", "tool_id": TOOL,
         "purpose": "call-schema-api"}
    p.update(over)
    return p


@pytest.mark.parametrize("actor,target,over,why", [
    (ACTOR, TASK, {"grant_id": "sg-never"}, "never issued"),
    (ACTOR, TASK, {"grant_digest": DIGEST}, "cites other terms"),
    ("intruder", TASK, {}, "(subject)"),
    (ACTOR, "task-other", {}, "(task)"),
    (ACTOR, TASK, {"tool_id": "other.tool"}, "(tool)"),
    (ACTOR, TASK, {"purpose": "exfiltrate"}, "(purpose)"),
    (ACTOR, TASK, {"secret_id": "other-secret"}, "(secret)"),
])
def test_a_secret_use_no_grant_covers(secrets, actor, target, over, why):
    real = _last(secrets, "secret.access")
    payload = {**_use(grant_digest=real.payload["grant_digest"]), **over}
    secrets.append(actor=actor, action="secret.access", target=target,
                   payload=payload)
    found = rc.reconstruct_subsystems(secrets).anomalies
    assert len(found) == 1 and why in found[0], found


def test_a_secret_used_after_its_grant_was_revoked(secrets):
    SecretStore(secrets).load().revoke("sg1", actor="owner", reason="rotated")
    real = _last(secrets, "secret.access")
    secrets.append(actor=real.actor, action="secret.access",
                   target=real.target, payload=real.payload)
    found = rc.reconstruct_subsystems(secrets).anomalies
    assert len(found) == 1 and "was revoked" in found[0], found


@pytest.mark.parametrize("payload,why", [
    ({"secret_id": "db-pass", "provider": "mapping", "bytes": 21,
      "value": "correct-horse-battery"}, "never content"),
    ({"secret_id": "db-pass", "provider": "mapping", "bytes": 0},
     "an empty secret"),
    ({"secret_id": "db-pass", "provider": "mapping", "bytes": True},
     "an empty secret"),
    ({"secret_id": "", "provider": "mapping", "bytes": 9},
     "names no secret"),
])
def test_a_provisioning_record_its_writer_could_not_have_made(secrets,
                                                              payload, why):
    secrets.append(actor="deployment", action="secret.provision",
                   target="db-pass", payload=payload)
    found = rc.reconstruct_subsystems(secrets).anomalies
    assert len(found) == 1 and why in found[0], found


# ---- context.build (AUD-389) --------------------------------------------------

@pytest.mark.parametrize("change, why", [
    (lambda p: p["manifest"]["items"][0].update(content_digest="0" * 64),
     "that is none: its manifest is no context's"),
    (lambda p: p["manifest"].update(at_seq=0),
     "that is none: its manifest is no context's"),
    (lambda p: p.update(manifest_digest="0" * 64),
     "that is none: its manifest is no context's"),
    (lambda p: p.pop("manifest_digest"),
     "that is none: its manifest is no context's"),
    (lambda p: p.update(manifest="text"),
     "that is none: its manifest is no context's"),
    (lambda p: p.update(manifest=None, manifest_digest=None),
     "that is none: its manifest is no context's"),
    (lambda p: _again(p, purpose=7),
     "that is none: its manifest is no context's"),
    (lambda p: _again(p, task_id=["t"]),
     "that is none: its manifest is no context's")],
    ids=["another-item", "another-head", "another-digest", "no-digest",
         "a-text", "nothing", "no-purpose", "no-task"])
def test_a_context_its_writer_could_not_have_recorded(governed, change,
                                                      why):
    """What an agent was shown is on record by the digests of its parts, and
    the manifest by its own. A manifest that said something else than its
    digest was passed over by every reader: nothing cites it, and nobody said
    that it is there."""
    log = _copy(governed, "context-forged")
    real = _last(log, "context.build")
    before = rc.reconstruct_subsystems(log)
    assert before.anomalies == [] and before.contexts[real.target]
    p = json.loads(json.dumps(real.payload))
    change(p)
    log.append(actor=real.actor, action="context.build",
               target=real.target, payload=p)
    after = rc.reconstruct_subsystems(log)
    (found,) = after.anomalies
    assert why in found
    assert after.contexts == before.contexts


def _again(p, **over):
    """Another manifest, under its own digest."""
    from agent_substrate.canonical import digest
    p["manifest"].update(over)
    p["manifest_digest"] = digest(p["manifest"])


def test_control_a_context_recorded_again_is_one_more(governed):
    log = _copy(governed, "context-again")
    real = _last(log, "context.build")
    log.append(actor=real.actor, action="context.build", target=real.target,
               payload=real.payload)
    sub = rc.reconstruct_subsystems(log)
    assert sub.anomalies == []
    assert [c["digest"] for c in sub.contexts[real.target]] == [
        real.payload["manifest_digest"]] * 2


# ---- task.reexecution and task.separate_verification --------------------------

def _forge_check(log, action, change, *, actor=None):
    real = _last(log, action)
    p = json.loads(json.dumps(real.payload))
    change(p)
    log.append(actor=actor or real.actor, action=action, target=real.target,
               payload=p)


@pytest.mark.parametrize("action,change,actor,why", [
    ("task.reexecution", lambda p: None, None, "while the task is VERIFIED"),
    ("task.separate_verification", lambda p: None, None,
     "while the task is VERIFIED"),
])
def test_a_check_recorded_after_the_verdict(governed, action, change, actor,
                                            why):
    log = _copy(governed, f"late-{action}")
    _forge_check(log, action, change, actor=actor)
    found = rc.reconstruct_tasks(log).anomalies
    assert len(found) == 1 and why in found[0], found


def _completed_task(governed, name):
    """A copy whose history stops at a task's completion: the first
    re-execution record and everything after it removed, so the task stands
    COMPLETED and a check record is the next thing its verifier writes."""
    src = (governed / "log.jsonl").read_text().splitlines(keepends=True)
    cut = next(i for i, line in enumerate(src)
               if json.loads(line)["action"] == "task.reexecution")
    dst = governed.parent / name
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir()
    (dst / "log.jsonl").write_text("".join(src[:cut]))
    real = json.loads(src[cut])
    sep = next(json.loads(line) for line in src[cut:]
               if json.loads(line)["action"] == "task.separate_verification")
    return EventLog(dst / "log.jsonl"), real, sep


@pytest.mark.parametrize("change,by_executor,why", [
    (lambda p: None, True, "the task's executor"),
    (lambda p: p.update(tool_id="other.tool"), False, "and the task ran"),
    (lambda p: p.update(determinism="BEST_EFFORT"), False,
     "not declared BYTE_IDENTICAL"),
    (lambda p: p.update(compared=[]), False, "compared nothing"),
])
def test_a_reexecution_its_writer_could_not_have_recorded(governed, change,
                                                         by_executor, why):
    log, real, _ = _completed_task(governed, "reexec")
    assert rc.reconstruct_tasks(log).tasks[real["target"]]["state"] \
        == "COMPLETED"
    p = json.loads(json.dumps(real["payload"]))
    change(p)
    actor = (rc.reconstruct_tasks(log).tasks[real["target"]]["executed_by"]
             if by_executor else real["actor"])
    log.append(actor=actor, action="task.reexecution", target=real["target"],
               payload=p)
    found = rc.reconstruct_tasks(log).anomalies
    assert len(found) == 1 and why in found[0], found


@pytest.mark.parametrize("change,why", [
    (lambda p: p.update(ok=True, findings=["seq 3: something"]),
     "ok=True with 1 finding"),
    (lambda p: p.update(head_seq=0), "must cover the task's completion"),
    (lambda p: p.update(head_seq=10 ** 6), "the next record at the earliest"),
    (lambda p: p.update(head_seq=p["head_seq"] + 1),
     "the next record at the earliest"),
    (lambda p: p.update(ok=False, head_seq=10 ** 6),
     "the next record at the earliest"),
    (lambda p: p.update(ok=False, head_seq=-2),
     "the next record at the earliest"),
    (lambda p: p.update(ok=False, head_seq=None),
     "the next record at the earliest"),
    (lambda p: p.update(head_seq=float(p["head_seq"])),
     "the next record at the earliest"),
    (lambda p: p.pop("ok"), "records no verdict"),
    (lambda p: p.update(findings=None), "records no verdict"),
    # AUD-387: it answers for what it replayed, and as a process that ended
    (lambda p: p.update(events_replayed=0), "having replayed 0 of its events"),
    (lambda p: p.update(events_replayed=p["head_seq"]), "of its events"),
    (lambda p: p.update(events_replayed=p["head_seq"] + 2), "of its events"),
    (lambda p: p.update(events_replayed=None), "having replayed None of"),
    (lambda p: p.update(events_replayed=True), "having replayed True of"),
    (lambda p: p.update(exit_status=1), "a process that exited 1"),
    (lambda p: p.update(exit_status=None), "a process that exited None"),
    (lambda p: p.update(exit_status=False), "a process that exited False"),
])
def test_a_separate_verification_its_writer_could_not_have_recorded(
        governed, change, why):
    log, _, sep = _completed_task(governed, "sepv")
    p = json.loads(json.dumps(sep["payload"]))
    head = log.read_verified()[0].head_seq
    p.update(head_seq=head, events_replayed=head + 1)
    change(p)
    log.append(actor=sep["actor"], action="task.separate_verification",
               target=sep["target"], payload=p)
    found = rc.reconstruct_tasks(log).anomalies
    assert len(found) == 1 and why in found[0], found


def test_control_a_check_recorded_at_the_right_moment(governed):
    """The genuine records, replayed onto the truncated history, read clean
    -- so the cases above fail for their own reasons."""
    log, real, sep = _completed_task(governed, "check-control")
    log.append(actor=real["actor"], action="task.reexecution",
               target=real["target"], payload=real["payload"])
    head = log.read_verified()[0].head_seq
    p = dict(sep["payload"], head_seq=head, events_replayed=head + 1)
    log.append(actor=sep["actor"], action="task.separate_verification",
               target=sep["target"], payload=p)
    t = rc.reconstruct_tasks(log)
    assert t.anomalies == []
    assert len(t.tasks[real["target"]]["checks"]) == 2


def _exits(status, answer) -> object:
    from types import SimpleNamespace
    return lambda *a, **k: SimpleNamespace(
        returncode=status, stderr="", stdout=answer)


def _ends(exc) -> object:
    def run(*a, **k):
        raise exc
    return run


#: What the independent verifier may come to, but for an answer that vouches
#: for the log: each as its process ends, or does not.
_CAME_TO_NOTHING = {
    "did-not-finish": _ends(subprocess.TimeoutExpired("python", 300.0)),
    "could-not-be-started": _ends(FileNotFoundError("python")),
    "said-nothing": _exits(0, ""),
    "crashed": _exits(139, '{"ok": false}'),
    "crashed-saying-ok": _exits(139, '{"ok": true, "head_seq": 9}'),
    "could-not-read-the-log": _exits(2, '{"ok": false, "reason": "no"}'),
    "reached-for-what-it-checks": _exits(3, '{"ok": false}'),
    "disagrees-with-itself": _exits(0, '{"ok": false, "head_seq": 3}'),
    "read-too-little": _exits(0, '{"ok": true, "head_seq": 0}'),
    "found-something": _exits(1, '{"ok": false, "findings": ["seq 1: x"], '
                                 '"head_seq": 5}'),
    "findings-that-are-none": _exits(1, '{"ok": false, "findings": 3}')}


@pytest.mark.parametrize("ended", list(_CAME_TO_NOTHING))
def test_a_check_that_came_to_nothing_is_no_anomaly(governed, monkeypatch,
                                                    ended):
    """AUD-388. The runner records what became of the check, and refuses the
    run. A verifier that had not finished has found nothing, and its record
    was called one that no runner had written: from then on the independent
    verification of every run in that history found one anomaly, and refused
    it. The history itself was as its writer had left it."""
    from agent_substrate import separate_verify as V
    log, _, sep = _completed_task(governed, f"nothing-{ended}")
    with monkeypatch.context() as m:
        m.setattr(V.subprocess, "run", _CAME_TO_NOTHING[ended])
        said = V.verify_in_separate_process(log.path)
    assert not said.ok
    log.append(actor=sep["actor"], action="task.separate_verification",
               target=sep["target"], payload={
                   "task_id": sep["target"], **said.to_record()})
    second = rc.reconstruct_tasks(log)
    assert second.anomalies == [] and second.unauthorized == []
    assert second.tasks[sep["target"]]["state"] == "COMPLETED"
    # and it bears no verdict out
    log.append(actor=sep["actor"], action="task.transition",
               target=sep["target"], payload={
                   "task_id": sep["target"], "src": "COMPLETED",
                   "dst": "VERIFIED", "role": "VERIFIER", "note": "?"})
    (found,) = rc.reconstruct_tasks(log).anomalies
    assert "task.separate_verification" in found


# ---- what a completion and a verdict stand on (AUD-371) -----------------------

def _told_again(governed, name, change):
    """The history once more, with what ``change`` makes of each record of
    its first task: given the record and a copy of what it says, it hands
    back the records that stand there now, as ``(actor, action, payload)``;
    where it hands back none, a record stands that says nothing of a task,
    for what comes after cites where it is. A run that says something else
    has another digest, and what cites it cites that."""
    from agent_substrate.canonical import digest
    dst = governed.parent / name
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir()
    log, task, was = EventLog(dst / "log.jsonl"), None, {}
    for e in EventLog(governed / "log.jsonl").read():
        p = json.loads(json.dumps(e.payload))
        if e.action == "task.create" and task is None:
            task = p["task_id"]
        of = (p["request"] if e.action == "file.read" else p).get("task_id")
        told = [(e.actor, e.action, p)] if of != task \
            else change(e, p) or [("somebody", "agent.message", {})]
        for actor, action, q in told:
            if action == "task.execution":
                now = digest({k: v for k, v in q.items()
                              if k not in ("task_id", "result_digest")})
                was[q["result_digest"]], q["result_digest"] = now, now
            elif q.get("result_digest") in was:
                q["result_digest"] = was[q["result_digest"]]
            log.append(actor=actor, action=action, target=e.target, payload=q)
    return log, task


SEPARATE, AGAIN = "task.separate_verification", "task.reexecution"


def _as(action, over=None, *, actor=None, before=()):
    """A change of the records of one action: each says ``over`` as well, is
    by ``actor``, and comes after ``before``. With no ``over``, none is."""
    def change(e, p):
        if e.action != action:
            return [(e.actor, e.action, p)]
        first = [(who, action, {**p, **says}) for who, says in before]
        return first if over is None else [
            *first, (actor or e.actor, action, {**p, **over})]
    return change


def _both(*changes):
    def change(e, p):
        out = [(e.actor, e.action, p)]
        for one in changes:
            out = [new for actor, action, q in out for new in one(
                type("Rec", (), {"actor": actor, "action": action,
                                 "target": e.target})(), q)]
        return out
    return change


REFUSED = {"ok": False, "findings": ["seq 3: something"]}
OTHER = "another-verifier"


@pytest.mark.parametrize("change, lacks", [
    (_as(SEPARATE, REFUSED), [SEPARATE]),
    (_as(SEPARATE, REFUSED, before=[("stage10-verifier", {})]), [SEPARATE]),
    (_as(SEPARATE), [SEPARATE]),
    (_as(AGAIN), [AGAIN]),
    (_as(SEPARATE, {}, actor=OTHER), [SEPARATE]),
    (_both(_as(SEPARATE, {}, actor=OTHER), _as(AGAIN, {}, actor=OTHER)),
     [AGAIN, SEPARATE]),
], ids=["that-refused-it", "that-refused-it-at-last", "never-made",
        "never-run-again", "by-another", "both-by-another"])
def test_a_verdict_stands_on_its_own_maker_s_checks(governed, change, lacks):
    """A task whose own check in a separate process had refused it stood
    VERIFIED, and neither reader said a word of it. It stands there still:
    the gate reads none of this, and the finding is that it did not hold."""
    log, task = _told_again(governed, "verdict", change)
    t = rc.reconstruct_tasks(log)
    (said,) = t.anomalies
    assert "is VERIFIED by 'stage10-verifier'" in said and str(lacks) in said
    assert t.tasks[task]["state"] == "VERIFIED" and t.unauthorized == []


@pytest.mark.parametrize("change", [
    _as(SEPARATE, {}, before=[(OTHER, REFUSED)]),
    _as(SEPARATE, {}, before=[("stage10-verifier", REFUSED)]),
    _both(_as("task.execution", {"determinism": "NONDETERMINISTIC"}),
          _as(AGAIN)),
    _both(_as(SEPARATE), _as(AGAIN)),
], ids=["after-one-who-stopped", "asked-again", "of-a-tool-that-promises-less",
        "with-no-check-recorded"])
def test_control_a_verdict_that_its_checks_bear_out(governed, change):
    """What stood in the way may be gone when it is asked again, and another
    may finish what a verifier that stopped began. A verdict with no check at
    all recorded is no contradiction: the auditor names what is not there."""
    log, task = _told_again(governed, "verdict-control", change)
    t = rc.reconstruct_tasks(log)
    assert t.anomalies == [] and t.tasks[task]["state"] == "VERIFIED"


def _output(p) -> str:
    """Where the run left the first of its outputs."""
    return sorted(p["artifacts"])[0]


@pytest.mark.parametrize("change, then", [
    (lambda p: p["artifacts"].pop(_output(p)),
     "nothing that its run left was captured"),
    (lambda p: p["artifacts"].update({_output(p): DIGEST}),
     "no read of theirs found what was captured at"),
], ids=["not-at-all", "as-something-else"])
def test_what_a_completed_run_left_was_captured(governed, change, then):
    """The runner fails a run whose outputs it does not hold as they were,
    and nobody verifies it."""
    where = []

    def lose(e, p):
        if e.action == "task.evidence":
            where.append(_output(p))
            change(p)
        return [(e.actor, e.action, p)]
    log, task = _told_again(governed, "uncaptured", lose)
    t = rc.reconstruct_tasks(log)
    said, of_the_verdict = t.anomalies
    assert "not captured as it was" in said and str(where) in said
    assert then in of_the_verdict
    assert t.tasks[task]["state"] == "VERIFIED"


# ---- what a verdict's giver read (AUD-380) -----------------------------------

READ, VERIFIER = "file.read", "stage10-verifier"


def _reads(told):
    """A change of the reads of one output of the task: ``told``, given the
    reader and what the record says, hands back those that stand there."""
    def change(e, p):
        if e.action != READ or p["request"]["resource"] != change.at:
            if e.action == "task.evidence":
                change.at = _output(p)
            return [(e.actor, e.action, p)]
        return [(who, READ, q) for who, q in told(e.actor, p)]
    return change


def _said(p, part=None, **over):
    """The record ``p`` where it says ``over``, or its ``part`` does."""
    return {**p, **({part: {**p[part], **over}} if part else over)}


@pytest.mark.parametrize("told", [
    lambda who, p: [],
    lambda who, p: [(OTHER, p)],
    lambda who, p: [(who, _said(p, "result", digest=DIGEST))],
    lambda who, p: [(who, p), (who, _said(p, "result", digest=DIGEST))],
    lambda who, p: [(who, _said(p, "request", resource="elsewhere"))],
    lambda who, p: [(who, _said(p, "request", root_id="evidence"))],
    lambda who, p: [(who, _said(p, allowed=False))],
    lambda who, p: [(who, _said(p, result=None))],
    lambda who, p: [(who, _said(p, "result", digest=None))],
], ids=["never-made", "by-another", "that-found-something-else",
        "that-found-something-else-at-last", "of-another-file",
        "in-another-place", "that-was-refused", "that-says-nothing",
        "that-names-nothing"])
def test_a_verdict_stands_on_what_its_maker_read(governed, told):
    """Whoever gives a verdict reads each file that the run left and gives it
    only where that is what was captured. A verdict whose maker had read
    nothing, or something else, stood, and no reader said a word of it."""
    change = _reads(told)
    log, task = _told_again(governed, "read", change)
    t = rc.reconstruct_tasks(log)
    (said,) = t.anomalies
    assert f"is VERIFIED by {VERIFIER!r}, and no read of theirs found" in said
    assert str([change.at]) in said
    assert t.tasks[task]["state"] == "VERIFIED" and t.unauthorized == []


@pytest.mark.parametrize("told", [
    lambda who, p: [(who, _said(p, "result", digest=DIGEST)), (who, p)],
    lambda who, p: [(OTHER, _said(p, "result", digest=DIGEST)), (who, p)],
    lambda who, p: [(who, p), (OTHER, _said(p, "result", digest=DIGEST))],
    lambda who, p: [(who, p), (who, _said(p, "request", root_id="evidence"))],
    lambda who, p: [(who, _said(p, "request", purpose="another"))],
], ids=["read-again", "after-another-s", "before-another-s",
        "and-one-elsewhere", "for-another-reason"])
def test_control_a_verdict_that_its_maker_s_reads_bear_out(governed, told):
    log, task = _told_again(governed, "read-control", _reads(told))
    t = rc.reconstruct_tasks(log)
    assert t.anomalies == [] and t.tasks[task]["state"] == "VERIFIED"


@pytest.mark.parametrize("of", [["a-list"], "a-task-nobody-created"])
def test_a_read_for_what_is_no_task_is_the_other_reader_s_to_name(governed,
                                                                  of):
    """The reader of the tasks asks of each read which one it is for."""
    log = _copy(governed, f"read-for-{type(of).__name__}")
    real = _last(log, "file.read")
    p = json.loads(json.dumps(real.payload))
    p["request"]["task_id"] = of
    log.append(actor=real.actor, action="file.read", target=real.target,
               payload=p)
    assert rc.reconstruct_tasks(log).anomalies == []
    assert rc.reconstruct_subsystems(log).anomalies


def test_a_read_before_the_work_was_done_bears_out_no_verdict(governed):
    """What was read is what the run left, once it had left it."""
    kept = []

    def early(e, p):
        if e.action == "task.evidence":
            early.at = _output(p)
        if e.action == READ:
            return []
        done = e.action == "task.transition" and p["dst"] == "COMPLETED"
        return [*(kept if done else ()), (e.actor, e.action, p)]
    for e in EventLog(governed / "log.jsonl").read():
        if e.action == READ and (not kept or kept[0][2]["request"]["task_id"]
                                 == e.payload["request"]["task_id"]):
            kept.append((e.actor, READ, json.loads(json.dumps(e.payload))))
    log, _task = _told_again(governed, "read-early", early)
    (said,) = rc.reconstruct_tasks(log).anomalies
    assert "no read of theirs found" in said and early.at in said


def test_a_run_that_left_nothing_is_not_verified(governed):
    """There is nothing in it to verify, and the runner refuses one."""
    def nothing(e, p):
        if e.action == "task.execution":
            p["output_digests"], p["output_paths"] = {}, {}
            # one that promises less is not run again, with nothing to compare
            p["determinism"] = "NONDETERMINISTIC"
        return [] if e.action in ("task.evidence", READ, AGAIN) else [
            (e.actor, e.action, p)]
    log, task = _told_again(governed, "left-nothing", nothing)
    t = rc.reconstruct_tasks(log)
    (said,) = t.anomalies
    assert "and nothing that its run left was captured" in said
    assert t.tasks[task]["state"] == "VERIFIED"


def test_a_completed_run_wrote_what_its_contract_names(governed):
    log, _task = _told_again(governed, "strays", _as("task.execution", {
        "undeclared_writes": ["verification/stage10/left.txt: created"]}))
    (said,) = rc.reconstruct_tasks(log).anomalies
    assert "which its contract does not name" in said and "left.txt" in said


@pytest.mark.parametrize("compared", [
    ["identity.json", "one-more.json"], ["another.json"],
    ["elsewhere/identity.json"], ["dentity.json"],
], ids=["more", "another", "elsewhere", "part-of-a-name"])
def test_a_second_run_is_compared_with_what_the_first_left(governed,
                                                           compared):
    log, _task = _told_again(governed, "compared", _as(AGAIN, {
        "compared": compared}))
    first, then = rc.reconstruct_tasks(log).anomalies
    assert "what was not compared was not reproduced" in first
    # and it stands for nothing at the verdict
    assert str([AGAIN]) in then


@pytest.mark.parametrize("compared, all_of_them", [
    (["a.json", "b/a.json"], True), (["b/a.json", "a.json"], True),
    (["a.json"], False), (["b/a.json"], False),
    (["a.json", "a.json"], False), (["a.json", "b/a.json", "c"], False),
    (["run/a.json", "run/b/a.json"], True),
    (["out/run/a.json", "out/run/b/a.json"], True),
    (["elsewhere/a.json", "elsewhere/b/a.json"], False),
])
def test_a_second_run_is_compared_with_each_that_the_first_left(
        compared, all_of_them):
    """One output that is not compared is one that was not reproduced, and
    two of one name are two (AUD-325)."""
    assert rc._each_of(compared, {
        "out/run/a.json": DIGEST, "out/run/b/a.json": DIGEST}) is all_of_them


def test_an_attempt_is_not_held_to_the_run_of_the_one_before(governed):
    """Replayed without the gate: an attempt whose run nobody recorded left
    nothing, by any record, and promised nothing."""
    def twice(e, p):
        if e.action != "task.execution":
            return [(e.actor, e.action, p)] if e.action != AGAIN else []
        p["undeclared_writes"] = ["left.txt: created"]
        p["output_digests"]["more"] = DIGEST
        return [(e.actor, e.action, p), *(
            (e.actor, "task.transition", {"task_id": p["task_id"], "src": src,
                                          "dst": dst, "role": "SYSTEM"})
            for src, dst in (("EXECUTING", "QUEUED"), ("QUEUED", "LEASED"),
                             ("LEASED", "EXECUTING")))]
    log, task = _told_again(governed, "twice", twice)
    t = rc.reconstruct_tasks(log, reauthorize=False)
    assert t.anomalies == [] and t.tasks[task]["state"] == "VERIFIED"


@pytest.mark.parametrize("record, at", [
    ({"output_digests": {"a": DIGEST}, "output_paths": {"a": "out/a.json"}},
     {"out/a.json": DIGEST}),
    ({"output_digests": {"out/a.json": DIGEST}}, {"out/a.json": DIGEST}),
    ({"output_digests": {"out/a.json": DIGEST}, "output_paths": {}},
     {"out/a.json": DIGEST}),
    ({"output_digests": {}}, {}), ({"output_digests": [DIGEST]}, {}),
    ({}, {}),
])
def test_where_a_run_left_what_it_left(record, at):
    assert rc._outputs_of(record) == at


# ---- the registry -------------------------------------------------------------

def test_every_durable_action_is_registered():
    """D-2026-85. ``secret.provision`` was written by SecretStore.provision
    and absent from ``actions.OWNERS``, so every reducer on a shared log
    refused the whole history as UNKNOWN the moment a secret was
    provisioned. The inventory enumerated the constant; nothing held the
    registry to it."""
    import ast
    from agent_substrate import actions
    written = set()
    for f in sorted((ROOT / "agent_substrate").glob("*.py")):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id.startswith("ACT_")
                    and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)):
                written.add(node.value.value)
    assert "secret.provision" in written, "the test would be vacuous"
    assert sorted(written - set(actions.OWNERS)) == []


def test_a_provisioned_secret_does_not_stop_the_other_readers(secrets):
    """The consequence, end to end: a genuine provisioning record on a
    shared log, and the readers that meet it on the way past still load."""
    from agent_substrate.store import AuthorityStore
    AuthorityStore(secrets).load()
    SecretStore(secrets).load()
    NetworkAuthority(secrets).load()


# ---- none of them changes authority --------------------------------------------

def _authority_view(log: EventLog, evidence: Path) -> dict:
    """Every authority-bearing answer the primaries give about ``log``."""
    g = GovernedModelRuns(root=ROOT, log=log,
                          evidence=EvidenceStore(evidence))
    s = rc.reconstruct_subsystems(log)
    return {
        "authority": g.authority.state_digest(),
        "tasks": {tid: (t.state.value, t.executed_by)
                  for tid, t in g.gov.projection().tasks.items()},
        "capabilities": sorted(s.capabilities),
        "secret_grants": sorted(s.secret_grants),
        "net_grants": sorted(s.net_grants),
        "jobs": {j: v.get("state") for j, v in s.jobs.items()},
        "agents": sorted(s.agents),
        "claims": sorted(s.claims),
    }


def _forgeries(log: EventLog):
    """One record of each kind that every primary reader accepts and the
    second reader refuses. Of a message there is none: the directory asks of
    each record what the second reader asks (AUD-269)."""
    read = _last(log, "file.read")
    reexec = _last(log, "task.reexecution")
    sep = _last(log, "task.separate_verification")
    return [
        ("file.read", read.actor, read.target,
         {**read.payload, "capability_id": "cap-never"}),
        ("network.result", ACTOR, TASK,
         {"target": parse_target("https://x.example/").to_record(),
          "outcome": "OK", "status": 200, "response_digest": None}),
        ("secret.access", ACTOR, TASK, _use(grant_id="sg-never")),
        ("secret.provision", "deployment", "db-pass",
         {"secret_id": "db-pass", "provider": "mapping", "bytes": 9,
          "value": "leaked"}),
        ("task.reexecution", reexec.actor, reexec.target, reexec.payload),
        ("task.separate_verification", sep.actor, sep.target,
         {**sep.payload, "findings": ["seq 1: x"]}),
    ]


def test_a_forged_audit_record_changes_no_authority(governed):
    log = _copy(governed, "no-authority")
    before = _authority_view(log, governed / "ev")
    assert before["authority"] and before["tasks"] and before["capabilities"]
    kinds = []
    for action, actor, target, payload in _forgeries(log):
        log.append(actor=actor, action=action, target=target,
                   payload=payload)
        kinds.append(action)
        assert _authority_view(log, governed / "ev") == before, action
    assert sorted(kinds) == sorted(
        {"file.read", "network.result", "secret.access",
         "secret.provision", "task.reexecution",
         "task.separate_verification"})
    found = _findings(log)
    assert len(found) == len(kinds), found
