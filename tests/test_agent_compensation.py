"""A compensation that RUNS, and a write nobody declared.

THE GAPS THESE CLOSE, stated as they were found:

    "SideEffect.EXTERNAL is consumed at four points ... but the compensation
     is a DECLARATION. Nothing performs it, and no compensating action is
     automated anywhere in this system"
    "declared-output collection sees only the files the CONTRACT named. A
     tool that writes an UNdeclared file inside its scope is not detected by
     it"

The first is not closed by running the undo automatically. The case a
compensation exists for is the case where nobody knows whether the effect
happened, and an automatic undo there performs an unrequested external action
in exactly the situation where there may have been nothing to undo. So the
authority to run one is a person's answer to an escalation, and the record
cites it.
"""
from __future__ import annotations

import errno
import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate.agents import (  # noqa: E402
    BOOTSTRAP, AgentError, AgentRole, PrincipalKind, identity,
)
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.governed_tasks import (  # noqa: E402
    ACT_COMPENSATION, GovernedTasks,
)
from agent_substrate.safeio import PathRefused  # noqa: E402
from agent_substrate.tasks import TaskState  # noqa: E402
from agent_substrate.tools import (  # noqa: E402
    Determinism, Field_, OutputFile, Registry, SideEffect, ToolError, ToolSpec,
)

WS = "verification/stage10/_pytest_compensation"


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


def _inputs(gov, **over):
    base = {"out_dir": gov.out_rel, "name": "artifact.json",
            "payload": {"label": "MODEL_ONLY", "value": 42}}
    base.update(over)
    return base


def _undo_spec(**over):
    base = dict(
        tool_id="stage10.revoke_artifact", version="1.0.0",
        summary="revoke a published record", inputs=(Field_("task_id", "str"),),
        determinism=Determinism.NONDETERMINISTIC,
        side_effect=SideEffect.EXTERNAL, is_compensation=True,
        writable_scope=("verification/stage10",), timeout_s=10.0)
    base.update(over)
    return ToolSpec(**base)


def _external_with_undo(gov, **over):
    """The publishing tool, plus the tool that undoes it."""
    main = dict(
        tool_id="stage10.emit_artifact", version="1.0.0",
        summary="an external-effect tool",
        inputs=(Field_("out_dir", "str"), Field_("name", "str"),
                Field_("payload", "dict")),
        outputs=(Field_("path", "str"), Field_("sha256", "str")),
        output_files=(OutputFile("artifact", "{out_dir}/{name}"),),
        determinism=Determinism.BYTE_IDENTICAL,
        side_effect=SideEffect.EXTERNAL,
        compensation="revoke the published record by its citation id",
        compensating_tool="stage10.revoke_artifact",
        writable_scope=("verification/stage10",), timeout_s=5.0)
    main.update(over)
    reg = Registry([ToolSpec(**main), _undo_spec()])
    gov.registry = reg
    # A registry that declares its own tools declares their entry points
    # too. While the module name was a literal in the production path, this
    # compensating tool silently launched the ARTIFACT WRITER -- the undo ran
    # a tool that was not the undo, and only its own missing inputs stopped
    # it doing something. Naming the module here is the test saying what it
    # actually wants run.
    gov.tool_modules["stage10.revoke_artifact"] = "agent_substrate._artifact_tool"
    gov.executor = type(gov.executor)(reg, workspace=gov.root)
    return reg


def _timed_out_run(gov, monkeypatch):
    from agent_substrate.execution import Limits

    _external_with_undo(gov)
    real_run = type(gov.executor).run

    def _slow(self, **kw):
        kw["argv"] = [sys.executable, "-c", "import time; time.sleep(30)"]
        kw["limits"] = Limits(wall_seconds=1.0)
        return real_run(self, **kw)

    monkeypatch.setattr(type(gov.executor), "run", _slow)
    first = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov),
                    idempotency_key="ext")
    assert first.state is TaskState.TIMED_OUT
    again = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov),
                    idempotency_key="ext")
    assert again.outcome == "UNCERTAIN" and again.escalation_id
    monkeypatch.undo()
    return again


def _human(gov, who="operator-1"):
    gov.agents.register(
        identity(agent_id=who, instance_id=who, kind=PrincipalKind.HUMAN,
                 roles={AgentRole.REVIEWER}), by=BOOTSTRAP)
    return who


# --------------------------------------------------------------------------
# The contract half
# --------------------------------------------------------------------------

def test_a_compensating_tool_must_be_marked_as_one():
    """The mark is what exempts it from needing an undo of its own."""
    reg = Registry([
        ToolSpec(tool_id="a", version="1", summary="s",
                 side_effect=SideEffect.EXTERNAL, compensation="undo it",
                 compensating_tool="b"),
        ToolSpec(tool_id="b", version="1", summary="s",
                 side_effect=SideEffect.EXTERNAL, compensation="undo it"),
    ])
    with pytest.raises(ToolError) as exc:
        reg.compensator_for("a")
    assert "is_compensation" in str(exc.value)


def test_a_compensation_may_not_name_a_compensation():
    """No chains. One that needs compensating is a design nobody can reason
    about at the moment they most need to."""
    with pytest.raises(ToolError) as exc:
        Registry([ToolSpec(tool_id="b", version="1", summary="s",
                           side_effect=SideEffect.EXTERNAL,
                           is_compensation=True, compensating_tool="c")])
    assert "regress" in str(exc.value) or "needs compensating" in str(exc.value)


def test_a_compensation_must_be_external():
    """Undoing something this system owns is an ordinary scoped write."""
    with pytest.raises(ToolError) as exc:
        Registry([ToolSpec(tool_id="b", version="1", summary="s",
                           side_effect=SideEffect.SCOPED_WRITES,
                           writable_scope=("verification/stage10",),
                           is_compensation=True)])
    assert "belongs to somebody else" in str(exc.value)


def test_naming_an_unregistered_compensating_tool_is_refused():
    """A compensation nothing can run is prose wearing a function's name."""
    reg = Registry([ToolSpec(tool_id="a", version="1", summary="s",
                             side_effect=SideEffect.EXTERNAL,
                             compensation="undo it",
                             compensating_tool="nowhere")])
    with pytest.raises(ToolError) as exc:
        reg.compensator_for("a")
    assert "not registered" in str(exc.value)


def test_a_non_external_tool_may_not_name_a_compensating_tool():
    with pytest.raises(ToolError) as exc:
        Registry([ToolSpec(tool_id="a", version="1", summary="s",
                           side_effect=SideEffect.SCOPED_WRITES,
                           writable_scope=("verification/stage10",),
                           compensating_tool="b")])
    assert "one of the two is wrong" in str(exc.value)


def test_the_compensating_tool_reaches_the_contract_digest():
    """Two tools that differ only in what undoes them are different tools."""
    a = ToolSpec(tool_id="a", version="1", summary="s",
                 side_effect=SideEffect.EXTERNAL, compensation="undo",
                 compensating_tool="b")
    c = ToolSpec(tool_id="a", version="1", summary="s",
                 side_effect=SideEffect.EXTERNAL, compensation="undo",
                 compensating_tool="d")
    assert a.digest() != c.digest()


# --------------------------------------------------------------------------
# Running it, and the authority to
# --------------------------------------------------------------------------

def test_a_compensation_runs_when_a_person_answered_COMPENSATE(
        gov, monkeypatch):
    run = _timed_out_run(gov, monkeypatch)
    who = _human(gov)
    gov.agents.answer(escalation_id=run.escalation_id, answered_by=who,
                      answer="COMPENSATE", reason="the record was published")

    out = gov.compensate(task_id=run.task_id,
                         escalation_id=run.escalation_id)

    assert out["tool_id"] == "stage10.revoke_artifact"
    assert out["answered_by"] == who
    assert "does not establish the external system's current state" \
        in out["establishes"]
    recs = [e for e in gov.log.read() if e.action == ACT_COMPENSATION]
    assert len(recs) == 1
    assert recs[0].payload["authorized_by_escalation"] == run.escalation_id
    assert recs[0].payload["compensated_tool"] == "stage10.emit_artifact"


# ---- who runs one (AUD-342) ------------------------------------------------
UNDO, MAIN = "stage10.revoke_artifact", "stage10.emit_artifact"


def _granted(**also):
    """A registry for the task's three parties, and for ``also``: who may run
    which tool."""
    from agent_substrate import roles as R
    from agent_substrate.governed_tasks import (
        POLICY_ID, SUBMITTER_ID, VERIFIER_ID, WORKER_ID)
    rows = [("owner", R.POLICY_OWNER, f"policy:{POLICY_ID}"),
            (SUBMITTER_ID, R.PROPOSER, f"tool:{MAIN}"),
            (WORKER_ID, R.EXECUTOR, f"tool:{MAIN}"),
            (VERIFIER_ID, R.VERIFIER, f"tool:{MAIN}")] + [
        (who, R.EXECUTOR, f"tool:{tool}") for who, tool in also.items()]
    return R.RoleRegistry([
        R.RoleGrant(f"g{i}", who, role, (scope,), valid_from_seq=0)
        for i, (who, role, scope) in enumerate(rows)])


def _answered(gov, monkeypatch):
    run = _timed_out_run(gov, monkeypatch)
    gov.agents.answer(escalation_id=run.escalation_id, answered_by=_human(gov),
                      answer="COMPENSATE", reason="the record was published")
    return run


def _under(gov, roles):
    """The same history, opened by a supervisor that is given ``roles``."""
    g = GovernedTasks(root=ROOT, log=EventLog(gov.log.path),
                      evidence=gov.evidence, roles=roles)
    _external_with_undo(g)
    return g


def _forged_undo(gov, run, actor):
    esc = gov.agents.escalation(run.escalation_id)
    gov.log.append(
        actor=actor, action="task.compensation.authorize",
        target=run.task_id, payload={
            "task_id": run.task_id,
            "authorized_by_escalation": run.escalation_id,
            "answered_by": esc.answered_by, "compensated_tool": MAIN,
            "compensating_tool": UNDO,
            "contract_digest": gov.registry.get(UNDO).digest()})


def _second_reader(log, roles=None):
    from agent_substrate.reconstruct import reconstruct_subsystems
    return reconstruct_subsystems(log, roles=roles)


def test_an_undo_is_run_by_whom_the_registry_grants_the_tool_that_undoes(
        gov, monkeypatch):
    """An undo is an external action. Under a registry that granted nobody
    the tool that undoes, whoever asked ran it on a person's answer. The
    party that ran the task holds the task's tool, which is another."""
    from agent_substrate import roles as R
    from agent_substrate.governed_tasks import WORKER_ID
    run = _answered(gov, monkeypatch)
    roles = _granted(undoer=UNDO)
    g = _under(gov, roles)
    head, ran = g._head_seq(), []
    with monkeypatch.context() as m:
        m.setattr(type(g.executor), "run", lambda self, **kw: ran.append(kw))
        for who, kind in (("mallory", R.NOT_GRANTED), ("system", R.NOT_GRANTED),
                          (WORKER_ID, R.OUT_OF_SCOPE)):
            with pytest.raises(R.RoleRefused) as refused:
                g.compensate(task_id=run.task_id, actor=who,
                             escalation_id=run.escalation_id)
            assert refused.value.kind == kind and UNDO in str(refused.value)
    assert (ran, g._head_seq()) == ([], head), "an undo refused is not begun"
    out = g.compensate(task_id=run.task_id, actor="undoer",
                       escalation_id=run.escalation_id)
    assert out["tool_id"] == UNDO
    comp = _under(gov, roles).projection().compensations[run.escalation_id]
    assert comp["by"] == "undoer" and comp["ran_seq"] is not None
    assert not [a for a in _second_reader(gov.log, roles).anomalies
                if "undo" in a or "EXECUTOR" in a]


@pytest.mark.parametrize("who, kind", [
    ("mallory", "NOT_GRANTED"), ("stage10-worker", "OUT_OF_SCOPE")])
def test_an_undo_that_nobody_granted_is_in_no_replay(gov, monkeypatch, who,
                                                     kind):
    from agent_substrate.tasks import TaskTransitionError
    run = _answered(gov, monkeypatch)
    _forged_undo(gov, run, who)
    at, roles = gov._head_seq(), _granted(undoer=UNDO)
    with pytest.raises(TaskTransitionError,
                       match=f"seq {at}: the undo of .* is run by '{who}': "
                             f"{kind}"):
        _under(gov, roles).projection()
    second = _second_reader(gov.log, roles)
    assert run.escalation_id not in second.compensation_authorizations
    assert any(f"{who!r} acts as EXECUTOR over 'tool:{UNDO}': {kind}" in a
               for a in second.anomalies), second.anomalies
    # without a registry the name is only a name, and both take it
    assert gov.projection().compensations[run.escalation_id]["by"] == who
    assert run.escalation_id in \
        _second_reader(gov.log).compensation_authorizations


@pytest.mark.parametrize("case, why", [
    ("registered to verify", "registered "), ("had left", "had left at seq ")])
def test_an_undo_is_run_by_a_party_that_is_here_to_run_tools(
        gov, monkeypatch, case, why):
    from agent_substrate.audit import AuditIndex
    from agent_substrate.tasks import TaskTransitionError
    run = _answered(gov, monkeypatch)
    role = AgentRole.VERIFIER if "verify" in case else AgentRole.EXECUTOR
    gov.agents.register(identity(agent_id="h", instance_id="helper",
                                 kind=PrincipalKind.AGENT, roles={role}),
                        by="system")
    if case == "had left":
        gov.agents.retire("helper", by="system", reason="gone")
    head = gov._head_seq()
    with pytest.raises(AgentError, match=f"not run by 'helper', who .*{why}"):
        gov.compensate(task_id=run.task_id, actor="helper",
                       escalation_id=run.escalation_id)
    assert gov._head_seq() == head
    _forged_undo(gov, run, "helper")
    with pytest.raises(TaskTransitionError,
                       match=f"seq {head + 1}: the undo of .* is run by "
                             f"'helper', who .*{why}"):
        gov.projection()
    second = _second_reader(gov.log)
    assert run.escalation_id not in second.compensation_authorizations
    assert any("is run by 'helper', who " in a and why in a
               for a in second.anomalies), second.anomalies
    gaps = AuditIndex.from_log(gov.log).explain_task(run.task_id).gaps
    assert any(f"seq {head + 1}: task.compensation.authorize" in g
               and why in g for g in gaps), gaps


def test_a_compensation_will_not_run_on_an_unanswered_escalation(
        gov, monkeypatch):
    """THE rule. Running the undo automatically would perform an external
    action in exactly the case where there may have been nothing to undo."""
    run = _timed_out_run(gov, monkeypatch)
    with pytest.raises(AgentError) as exc:
        gov.compensate(task_id=run.task_id, escalation_id=run.escalation_id)
    assert "nobody has decided yet" in str(exc.value)
    assert not [e for e in gov.log.read() if e.action == ACT_COMPENSATION]


def test_an_answer_nobody_gave_authorizes_no_compensation(gov, monkeypatch):
    """AUD-201. The undo ran, reported as decided by a person, on one record
    the submitting agent appended in its own name: an escalation raised
    already ANSWERED. The person had written nothing."""
    from agent_substrate.agents import EscalationError
    run = _timed_out_run(gov, monkeypatch)
    who = _human(gov)
    gov.log.append(
        actor="stage10-submitter", action="agent.escalation",
        target=run.task_id, payload={"escalation": {
            "escalation_id": "esc-born", "task_id": run.task_id,
            "question": "compensate?", "raised_by": "stage10-submitter",
            "state": "ANSWERED", "options": ["COMPENSATE", "ACCEPT_AS_DONE"],
            "answer": "COMPENSATE", "answered_by": who,
            "answer_reason": "go ahead", "raised_seq": -1,
            "answered_seq": -1}})
    ran = []
    monkeypatch.setattr(type(gov.executor), "run",
                        lambda self, **kw: ran.append(kw["tool_id"]))
    with pytest.raises(EscalationError,
                       match="raising a question is not answering it"):
        gov.compensate(task_id=run.task_id, escalation_id="esc-born")
    assert not ran, "an external undo ran on an answer nobody gave"
    acts = [e.action for e in gov.log.read()]
    assert "task.compensation.authorize" not in acts
    assert ACT_COMPENSATION not in acts


@pytest.mark.parametrize("cited, why", [
    ("esc-nobody-raised", "nobody had raised and answered"),
    (None, "nobody had raised and answered"),      # answered, but later
])
def test_an_undo_is_authorized_by_an_answer_already_given(
        gov, monkeypatch, cited, why):
    """AUD-204. The projection passed over an escalation the directory did
    not hold, as one it could not say; and read an answer given later as one
    given before. The second reader refused both."""
    from agent_substrate.tasks import TaskTransitionError
    run = _timed_out_run(gov, monkeypatch)
    who = _human(gov)
    gov.log.append(
        actor="system", action="task.compensation.authorize",
        target=run.task_id, payload={
            "task_id": run.task_id,
            "authorized_by_escalation": cited or run.escalation_id,
            "answered_by": who, "compensated_tool": "stage10.emit_artifact",
            "compensating_tool": "stage10.revoke_artifact",
            "contract_digest": "0" * 64})
    if cited is None:
        gov.agents.answer(escalation_id=run.escalation_id, answered_by=who,
                          answer="COMPENSATE", reason="revoke it")
    with pytest.raises(TaskTransitionError, match=why):
        gov.projection()


def test_a_compensation_will_not_run_when_the_answer_was_not_COMPENSATE(
        gov, monkeypatch):
    """Anti-vacuity: the answer has to MEAN something."""
    run = _timed_out_run(gov, monkeypatch)
    who = _human(gov)
    gov.agents.answer(escalation_id=run.escalation_id, answered_by=who,
                      answer="ACCEPT_AS_DONE", reason="it went through")

    with pytest.raises(AgentError) as exc:
        gov.compensate(task_id=run.task_id, escalation_id=run.escalation_id)
    assert "explicitly not to perform" in str(exc.value)


def test_an_answer_about_another_task_does_not_authorize_this_one(
        gov, monkeypatch):
    """An answer given about one piece of work is not a general permission."""
    run = _timed_out_run(gov, monkeypatch)
    who = _human(gov)
    # Raised by a registered instance: an unregistered one is refused before
    # the check this test is about is ever reached.
    gov.agents.escalate(escalation_id="esc-other", task_id="task-elsewhere",
                        raised_by="stage10-submitter", question="compensate?",
                        options=("COMPENSATE", "ACCEPT_AS_DONE"))
    gov.agents.answer(escalation_id="esc-other", answered_by=who,
                      answer="COMPENSATE", reason="that other one, yes")

    with pytest.raises(AgentError) as exc:
        gov.compensate(task_id=run.task_id, escalation_id="esc-other")
    assert "does not authorize acting on another" in str(exc.value)


def test_a_tool_with_no_compensating_tool_says_so_rather_than_pretending(
        gov, monkeypatch):
    """Not every external effect has an automatable undo, and a system that
    pretended otherwise would be worse than one that says so."""
    from agent_substrate.execution import Limits

    reg = Registry([ToolSpec(
        tool_id="stage10.emit_artifact", version="1.0.0", summary="s",
        inputs=(Field_("out_dir", "str"), Field_("name", "str"),
                Field_("payload", "dict")),
        output_files=(OutputFile("artifact", "{out_dir}/{name}"),),
        side_effect=SideEffect.EXTERNAL,
        compensation="telephone the registrar and ask them to withdraw it",
        writable_scope=("verification/stage10",), timeout_s=1.0)])
    gov.registry = reg
    gov.executor = type(gov.executor)(reg, workspace=gov.root)
    real_run = type(gov.executor).run

    def _slow(self, **kw):
        kw["argv"] = [sys.executable, "-c", "import time; time.sleep(30)"]
        kw["limits"] = Limits(wall_seconds=1.0)
        return real_run(self, **kw)

    monkeypatch.setattr(type(gov.executor), "run", _slow)
    gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov),
            idempotency_key="ext")
    again = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov),
                    idempotency_key="ext")
    monkeypatch.undo()
    who = _human(gov)
    gov.agents.answer(escalation_id=again.escalation_id, answered_by=who,
                      answer="COMPENSATE", reason="withdraw it")

    with pytest.raises(ToolError) as exc:
        gov.compensate(task_id=again.task_id,
                       escalation_id=again.escalation_id)
    assert "telephone the registrar" in str(exc.value)
    assert "an operator's action, not this system's" in str(exc.value)


def test_the_compensation_gets_its_own_grant_not_the_runs(gov, monkeypatch):
    """Reusing the original grant would make 'may run the thing' and 'may
    undo the thing' the same authority."""
    run = _timed_out_run(gov, monkeypatch)
    who = _human(gov)
    gov.agents.answer(escalation_id=run.escalation_id, answered_by=who,
                      answer="COMPENSATE", reason="revoke it")
    gov.compensate(task_id=run.task_id, escalation_id=run.escalation_id)

    caps = gov.capabilities
    undo_caps = [caps.in_force().issued[c] for c in caps.issued_ids()
                 if c.startswith("cap-undo-")]
    assert undo_caps, "the compensation reused a grant minted for the run"
    assert all(c.tool_id == "stage10.revoke_artifact" for c in undo_caps)
    assert all(c.task_id == run.task_id for c in undo_caps)


# --------------------------------------------------------------------------
# Files the contract never named
# --------------------------------------------------------------------------

def _scoped_tool(gov, extra_writes=(), also=""):
    """A tool that writes its declared artifact plus whatever else is asked,
    and then does ``also``, with its artifact at ``p``.

    The extra writes are the point: the write allowlist permits them, because
    they are inside the tool's own scope, and until now nothing looked at
    whether the contract had named them.
    """
    reg = Registry([ToolSpec(
        tool_id="stage10.emit_artifact", version="1.0.0",
        summary="writes its artifact, and sometimes more",
        inputs=(Field_("out_dir", "str"), Field_("name", "str"),
                Field_("payload", "dict")),
        outputs=(Field_("path", "str"), Field_("sha256", "str")),
        output_files=(OutputFile("artifact", "{out_dir}/{name}"),),
        determinism=Determinism.BYTE_IDENTICAL,
        side_effect=SideEffect.SCOPED_WRITES,
        writable_scope=("verification/stage10",), timeout_s=20.0)])
    gov.registry = reg
    gov.executor = type(gov.executor)(reg, workspace=gov.root)
    if not extra_writes and not also:
        return reg

    real_run = type(gov.executor).run
    script = "; ".join([*(
        f"open({p!r}, 'w').write('extra')" for p in extra_writes), also])

    def _also_writes(self, **kw):
        # Same artifact the honest tool writes, plus the extra file. Doing it
        # by replacing argv keeps every other part of the run real: the same
        # contract, capability, limits and collection all apply.
        kw["argv"] = [sys.executable, "-c",
                      "import json,pathlib;"
                      f"d=json.loads({kw['argv'][-1]!r});"
                      "p=pathlib.Path(d['out_dir'])/d['name'];"
                      "p.parent.mkdir(parents=True, exist_ok=True);"
                      "p.write_text(json.dumps(d['payload'],sort_keys=True));"
                      + script]
        return real_run(self, **kw)

    return reg, _also_writes


def test_a_tool_that_writes_an_undeclared_file_is_caught(gov, monkeypatch):
    """THE gap. The write allowlist bounds WHERE, and said nothing about
    WHAT: an extra artifact inside the tool's own scope passed every check
    and appeared in no provenance record."""
    out_dir = ROOT / gov.out_rel
    out_dir.mkdir(parents=True, exist_ok=True)
    extra = str(out_dir / "undeclared.txt")
    _reg, patched = _scoped_tool(gov, extra_writes=(extra,))
    monkeypatch.setattr(type(gov.executor), "run", patched)

    run = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov))

    assert run.state is TaskState.FAILED
    assert "never declared" in run.reason
    assert "undeclared.txt" in run.reason


def test_the_undeclared_writes_are_recorded_on_the_execution(gov, monkeypatch):
    """A record an auditor can read, not only a reason string."""
    out_dir = ROOT / gov.out_rel
    out_dir.mkdir(parents=True, exist_ok=True)
    _reg, patched = _scoped_tool(
        gov, extra_writes=(str(out_dir / "undeclared.txt"),))
    monkeypatch.setattr(type(gov.executor), "run", patched)
    gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov))

    recs = [e.payload for e in gov.log.read() if e.action == "task.execution"]
    assert recs and recs[-1]["undeclared_writes"]
    assert any("undeclared.txt" in w for w in recs[-1]["undeclared_writes"])


def test_an_honest_run_reports_no_undeclared_writes(gov):
    """ANTI-VACUITY, and the reason this is not just 'always fail'.

    Without this the check could be 'every run has undeclared writes', which
    would make the distinction meaningless in the other direction and would
    be invisible because the failing case still fails.
    """
    _scoped_tool(gov)
    run = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov))

    assert run.state is TaskState.VERIFIED
    recs = [e.payload for e in gov.log.read() if e.action == "task.execution"]
    assert recs[-1]["undeclared_writes"] == []


def test_a_file_written_with_its_time_set_back_is_a_write(gov, monkeypatch):
    """AUD-256. The inventory kept a file's length, its mtime and its inode,
    and a tool can give a file back all three. It turned the verdict of an
    earlier run in the same directory, and was VERIFIED."""
    out_dir = ROOT / gov.out_rel
    out_dir.mkdir(parents=True, exist_ok=True)
    verdict = out_dir / "verdict.json"
    verdict.write_text('{"verdict": "FAIL"}', encoding="utf-8")
    before = verdict.stat()
    _reg, patched = _scoped_tool(gov, also=(
        f"import os; v = {str(verdict)!r}; s = os.stat(v); "
        "f = open(v, 'r+'); f.write(json.dumps({'verdict': 'PASS'})); "
        "f.close(); os.utime(v, ns=(s.st_atime_ns, s.st_mtime_ns))"))
    monkeypatch.setattr(type(gov.executor), "run", patched)

    run = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov))

    after = verdict.stat()
    assert "PASS" in verdict.read_text(), "the tool did not write"
    assert (after.st_size, after.st_mtime_ns, after.st_ino) == (
        before.st_size, before.st_mtime_ns, before.st_ino)
    assert run.state is TaskState.FAILED, run.reason
    assert "verdict.json: changed" in run.reason


def test_a_link_to_a_directory_is_a_write(gov, monkeypatch):
    """AUD-256. A link to a file was seen, and one to a directory was not:
    a way out of the workspace for whoever writes through it next."""
    link = ROOT / gov.out_rel / "elsewhere"
    _reg, patched = _scoped_tool(
        gov, also=f"import os; os.symlink('/etc', {str(link)!r})")
    monkeypatch.setattr(type(gov.executor), "run", patched)

    run = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov))

    assert link.is_symlink(), "the tool did not make it"
    assert run.state is TaskState.FAILED, run.reason
    assert "elsewhere: created" in run.reason


@pytest.mark.parametrize("left, said", [
    ("a link in place of the artifact", "is reached through a link"),
    ("a link that was there before", "cannot be captured: "),
    ("more than the store takes", " bytes, over the 8-byte ")])
def test_what_cannot_be_captured_fails_the_run(gov, monkeypatch, left, said):
    """AUD-257. The store refuses a link and what is over its bound, and
    raised it out of the run: the tool had its supervisor stop with the task
    EXECUTING, and the history did not say why. A link in place of the
    artifact is no output of the run, which the executor says before
    (AUD-300)."""
    also = ""
    beside = ROOT / gov.out_rel / "was-here-first.json"
    if "a link" in left:
        beside.parent.mkdir(parents=True, exist_ok=True)
        beside.write_text("{}", encoding="utf-8")
    if left.startswith("a link in place"):
        also = f"import os; p.unlink(); os.symlink({str(beside)!r}, p)"
    elif left.startswith("a link"):
        beside.with_name("older.json").symlink_to(beside)
    else:
        monkeypatch.setattr(gov.evidence, "max_blob_bytes", 8)
    _reg, patched = _scoped_tool(gov, also=also or "pass")
    monkeypatch.setattr(type(gov.executor), "run", patched)

    run = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov))

    assert run.state is TaskState.FAILED, run.reason
    assert said in run.reason
    assert ("is a symbolic link" in run.reason) is left.endswith("before")
    assert run.artifacts == {}
    assert gov.projection().get(run.task_id).state is TaskState.FAILED
    assert gov.scheduler.get(run.job_id).state.value == "FAILED"


def test_a_directory_that_nobody_can_list_fails_the_run(gov, monkeypatch):
    """AUD-359. What a tool wrote in a directory that it then closed was in
    no inventory and in no capture, and the run was VERIFIED. Root lists such
    a directory all the same, so it is refused here to whoever asks."""
    shut = ROOT / gov.out_rel / "shut"
    _reg, patched = _scoped_tool(gov, also=(
        f"import os; os.mkdir({str(shut)!r}); "
        f"open({str(shut / 'left')!r}, 'w').write('extra')"))
    real = os.scandir

    def refused(path="."):
        if str(path) == str(shut):               # not a descriptor's number
            raise PermissionError(errno.EACCES, "Permission denied", str(shut))
        return real(path)

    monkeypatch.setattr(os, "scandir", refused)
    monkeypatch.setattr(type(gov.executor), "run", patched)

    run = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov))

    assert (shut / "left").exists(), "the tool did not write"
    assert run.state is TaskState.FAILED, run.reason
    assert "cannot be captured: " in run.reason
    assert "Permission denied" in run.reason and "shut" in run.reason
    (rec,) = [e.payload for e in gov.log.read() if e.action == "task.execution"]
    assert rec["undeclared_writes"] == [
        f"{gov.out_rel}/shut: cannot be looked into, so what was written "
        "there is not known"]


@pytest.mark.parametrize("refusal", [
    PermissionError(errno.EACCES, "Permission denied"),
    PathRefused("'left': is not readable by this process")],
    ids=["by-the-kernel", "by-the-reader"])
def test_a_file_that_nobody_can_read_fails_the_run(gov, monkeypatch, refusal):
    """It raised out of the run, whose supervisor stopped with the task
    EXECUTING."""
    _scoped_tool(gov)

    def put_file(path, **_kw):
        raise refusal

    monkeypatch.setattr(gov.evidence, "put_file", put_file)

    run = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov))

    assert run.state is TaskState.FAILED and run.artifacts == {}
    assert run.reason == ("what the tool left behind cannot be captured: "
                          f"{refusal}")
    assert gov.projection().get(run.task_id).state is TaskState.FAILED


def test_what_is_captured_is_every_file_and_every_link_to_one(tmp_path):
    """In every directory, in order. A link to a directory stands for no
    file, and is not entered; one that leads nowhere is not passed over."""
    from agent_substrate.governed_tasks import _files_beneath
    (tmp_path / "b" / "c").mkdir(parents=True)
    for at in ("z", "b/a", "b/c/d"):
        (tmp_path / at).write_text(at)
    (tmp_path / "led").symlink_to("b")
    (tmp_path / "file").symlink_to("z")
    (tmp_path / "nowhere").symlink_to("gone")
    os.mkfifo(tmp_path / "pipe")
    assert [p.relative_to(tmp_path).as_posix()
            for p in _files_beneath(tmp_path)] == [
        "b/a", "b/c/d", "file", "nowhere", "z"]


def test_what_an_undo_wrote_is_in_its_record(gov, monkeypatch):
    """AUD-360. It was asked of the run that is undone, and of the undo it
    was found and thrown away."""
    run = _timed_out_run(gov, monkeypatch)
    who = _human(gov)
    gov.agents.answer(escalation_id=run.escalation_id, answered_by=who,
                      answer="COMPENSATE", reason="the record was published")
    left = ROOT / gov.out_rel / "undone.txt"
    real_run = type(gov.executor).run

    def _leaves(self, **kw):
        kw["argv"] = [sys.executable, "-c",
                      f"open({str(left)!r}, 'w').write('extra')"]
        return real_run(self, **kw)

    monkeypatch.setattr(type(gov.executor), "run", _leaves)
    out = gov.compensate(task_id=run.task_id, escalation_id=run.escalation_id)

    said = [f"{gov.out_rel}/undone.txt: created"]
    assert out["outcome"] == "COMPLETED" and out["undeclared_writes"] == said
    (rec,) = [e.payload for e in gov.log.read()
              if e.action == ACT_COMPENSATION]
    assert rec["undeclared_writes"] == said
    (read,) = _second_reader(gov.log).compensations[run.task_id]
    assert read["undeclared_writes"] == said


def test_a_file_that_was_already_there_is_not_a_write(gov):
    """The inventory is a BEFORE and an AFTER, so a pre-existing file is not
    something this run did."""
    _scoped_tool(gov)
    out_dir = ROOT / gov.out_rel
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "was-here-first.txt").write_text("older", encoding="utf-8")

    run = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov))
    assert run.state is TaskState.VERIFIED


def test_the_inventory_is_scoped_to_what_the_tool_may_write(gov):
    """Cost and correctness both.

    The working directory is the repository root, so inventorying it would
    make a bounded execution proportional to the checkout, and would report
    every concurrent change anywhere as this tool's write.
    """
    from agent_substrate.execution import _inventory

    whole = _inventory(ROOT, ("",))
    scoped = _inventory(ROOT, ("verification/stage10",))
    assert scoped, "the scoped inventory saw nothing at all"
    assert len(scoped) < len(whole), (
        "the inventory is not scoped: it walked the whole working directory")
    assert all(p.startswith("verification/stage10") for p in scoped)


def test_deleting_a_file_it_did_not_declare_is_an_undeclared_write(
        gov, monkeypatch):
    """The more destructive half.

    An inventory that only looked for additions would miss a tool that
    REMOVES something inside its scope, which changes the workspace at least
    as much as adding a file does.
    """
    import json as _json

    out_dir = ROOT / gov.out_rel
    out_dir.mkdir(parents=True, exist_ok=True)
    doomed = out_dir / "was-here-first.txt"
    doomed.write_text("older", encoding="utf-8")

    _scoped_tool(gov)
    real_run = type(gov.executor).run

    def _also_deletes(self, **kw):
        payload = _json.dumps(_json.loads(kw["argv"][-1]), sort_keys=True)
        kw["argv"] = [sys.executable, "-c",
                      "import json,pathlib,os;"
                      f"d=json.loads({payload!r});"
                      "p=pathlib.Path(d['out_dir'])/d['name'];"
                      "p.parent.mkdir(parents=True, exist_ok=True);"
                      "p.write_text(json.dumps(d['payload'],sort_keys=True));"
                      f"os.unlink({str(doomed)!r})"]
        return real_run(self, **kw)

    monkeypatch.setattr(type(gov.executor), "run", _also_deletes)
    run = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(gov))

    assert run.state is TaskState.FAILED
    assert "never declared" in run.reason
    assert "was-here-first.txt" in run.reason
    assert "deleted" in run.reason
