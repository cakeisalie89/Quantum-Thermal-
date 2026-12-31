"""What a ledger writes, its own reader takes (AUD-229).

Every ledger here decides a record, writes it and folds it. One whose fold
refused the record had already made it durable, and every load of the log
refused it from then on: nobody could open that history as that ledger again,
and nothing could be taken back. An identity with no roles was enough, a
policy whose expiry was a whole number, a memory whose confidence was a 3.
The writers' own checks were asked what somebody had thought to ask.

Each write below is made as it should be, and then again with one argument at
a time made odd: empty, of another type, out of range, or a field of an
object built by hand set past its constructor. Whatever the call answers,

  * the log it leaves is one its own ledger loads;
  * a call that was refused left the log as it was, but for the denial a
    policy decision records, and left its ledger able to make the write as
    it should be;
  * the independent reader finds nothing wrong with what was written, and
    the auditor can read all of it.

The reducer is asked before the record's bytes are written, and asked again
to fold it once they are. So a write that fails in between leaves nothing in
the ledger that the log does not hold.

A write of one of these ledgers that is not made here is in ``NOT_MADE``, and
the last test finds a new one that is in neither place.
"""
from __future__ import annotations

import ast
import copy
import dataclasses
import enum
import inspect
import json
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate import inference as I  # noqa: E402
from agent_substrate import netauth as N  # noqa: E402
from agent_substrate import research as R  # noqa: E402
from agent_substrate import roles as RL  # noqa: E402
from agent_substrate import secrets as SE  # noqa: E402
from agent_substrate.agents import (  # noqa: E402
    BOOTSTRAP, AgentDirectory, AgentRole, PrincipalKind, identity,
)
from agent_substrate.audit import AuditIndex  # noqa: E402
from agent_substrate.authority import Role, State  # noqa: E402
from agent_substrate.canonical import digest  # noqa: E402
from agent_substrate.capability import (  # noqa: E402
    Action, CapabilityLedger, issue,
)
from agent_substrate.checkpoint import CheckpointStore  # noqa: E402
from agent_substrate.events import EventLog, EventLogError  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.idempotency import IdempotencyLedger  # noqa: E402
from agent_substrate.memory import MemoryStore  # noqa: E402
from agent_substrate.policy import (  # noqa: E402
    ANY, Effect, PolicyRequest, PolicyStore, document, rule,
)
from agent_substrate.reconstruct import (  # noqa: E402
    reconstruct, reconstruct_subsystems,
)
from agent_substrate.scheduler import (  # noqa: E402
    FailureClass, JobState, Scheduler, default_policy,
)
from agent_substrate.store import AuthorityStore, StoreError  # noqa: E402

D1, D2 = digest({"n": 1}), digest({"n": 2})

#: Records a refused call is meant to leave: the denial itself.
A_REFUSAL_RECORDS = {"policy.decision"}
#: What the independent reader is meant to say of a write that is taken. A
#: response to egress nobody allowed is recorded, for it to be found.
MEANT = {"record_result": "a response to egress nobody authorized"}


def _identity(name, role=AgentRole.PROPOSER, kind=PrincipalKind.AGENT):
    return identity(agent_id=name, instance_id=name, kind=kind, roles={role})


def _document(pid="p2", version=1, **kw):
    return document(policy_id=pid, version=version, rules=(rule(
        rule_id="r1", effect=Effect.ALLOW, actions=("act",), subjects=(ANY,),
        roles=(ANY,), resources=(ANY,), reason="why"),), **kw)


def _capability(cid="c2", **kw):
    return issue(**{**dict(
        capability_id=cid, subject="agent-1", action=Action.READ_PATHS,
        task_id="t1", scope=("docs", "tools"), issued_seq=0), **kw})


# Each world writes a short history and says how its ledger is opened and what
# each of its writes looks like when it is made as it should be.

def agents(log, _tmp):
    d = AgentDirectory(log).load()
    for who, role, kind in (("p1", AgentRole.PROPOSER, PrincipalKind.AGENT),
                            ("e1", AgentRole.EXECUTOR, PrincipalKind.AGENT),
                            ("h1", AgentRole.REVIEWER, PrincipalKind.HUMAN)):
        d.register(_identity(who, role, kind), by=BOOTSTRAP)
    d.send(message_id="m1", sender_instance="p1", recipient_agent="e1",
           task_id="t1", subject="s", body_digest=D1)
    d.escalate(escalation_id="q1", task_id="t1", question="?", raised_by="e1",
               options=("yes", "no"))
    return lambda log: AgentDirectory(log).load(), {
        "register": dict(ident=_identity("v1", AgentRole.VERIFIER),
                         by="system"),
        "retire": dict(instance_id="p1", by=BOOTSTRAP, reason="done"),
        "send": dict(message_id="m2", sender_instance="e1",
                     recipient_agent="p1", task_id="t1", subject="answer",
                     body_digest=D2, in_reply_to="m1"),
        "claim": dict(claim_id="k1", task_id="t1", subject="result",
                      value_digest=D1, by_instance="p1",
                      role=AgentRole.PROPOSER),
        "escalate": dict(escalation_id="q2", task_id="t1", question="?",
                         raised_by="p1", options=("yes", "no")),
        "answer": dict(escalation_id="q1", answered_by="h1", answer="yes",
                       reason="read"),
        "withdraw": dict(escalation_id="q1", by="e1", reason="found it")}


def capabilities(log, _tmp):
    led = CapabilityLedger(log).load()
    led.issue(_capability("c1"), actor="root")
    return lambda log: CapabilityLedger(log).load(), {
        "issue": dict(cap=_capability(), actor="root", lifetime_seqs=9),
        "delegate": dict(cap=_capability(subject="agent-2",
                                         scope=("docs",)),
                         parent_id="c1", actor="agent-1"),
        "revoke": dict(capability_id="c1", actor="root", reason="done")}


def first_capability(log, _tmp):
    """A log nobody has been granted anything on."""
    return lambda log: CapabilityLedger(log).load(), {
        "anoint": dict(actor="root"),
        "issue": dict(cap=_capability(), actor="root", lifetime_seqs=9)}


def idempotency(log, _tmp):
    IdempotencyLedger(log).load().bind(
        owner="o", tool_id="tool", key="k1", request_digest=D1, task_id="t1",
        job_id="j1")
    return lambda log: IdempotencyLedger(log).load(), {
        "bind": dict(owner="o", tool_id="tool", key="k2", request_digest=D2,
                     task_id="t2", job_id="j2")}


def memory(log, tmp):
    evidence = EvidenceStore(tmp / "evidence")
    held = evidence.put(b"held")

    def opened(log):
        return MemoryStore(log, evidence=evidence).load()
    mem = opened(log)
    mem.remember(memory_id="m1", text="a", author="a1", derived_from=(held,))
    mem.remember(memory_id="m2", text="b", author="a1")
    return opened, {
        "remember": dict(memory_id="m3", text="c", author="a1",
                         derived_from=(held, "a page"), confidence="low",
                         summarizes=("m1",)),
        "summarize": dict(memory_id="m4", text="both", author="a1",
                          summarizes=("m1", "m2"), confidence="low"),
        "retract": dict(memory_id="m1", actor="a1", reason="wrong"),
        "supersede": dict(old_id="m1", new_id="m2", actor="a1",
                          reason="better"),
        "invalidate_source": dict(source=held, actor="x", reason="changed")}


def egress(log, _tmp):
    def contract(sid, host):
        return N.service(
            service_id=sid, hosts=(host,), quota_per_task=3,
            operations=(N.ServiceOperation("GET", "/v1"),),
            description="the schema service")

    def allowed(gid):
        return N.grant(grant_id=gid, subject="w", task_id="t1",
                       tool_id="fetch", schemes=("https",),
                       hosts=("api.example.org",), ports=(443,),
                       methods=("GET",), paths=("/v1",),
                       allow_unpinned_addresses=True)
    net = N.NetworkAuthority(log).load()
    net.register_service(contract("s1", "api.example.org"), actor="owner")
    net.issue(allowed("g1"), actor="owner")
    asked = N.NetworkRequest(
        actor="w", task_id="t1", tool_id="fetch",
        target=N.parse_target("https://api.example.org/v1/schema"),
        resolved_address=None)
    given = net.authorize(asked, grant_id="g1")
    assert given.allowed, given.reason
    net.record(asked, given, actor="w")
    return lambda log: N.NetworkAuthority(log).load(), {
        "register_service": dict(svc=contract("s2", "b.example.org"),
                                 actor="owner"),
        "issue": dict(g=allowed("g2"), actor="owner"),
        "revoke": dict(grant_id="g1", actor="owner", reason="done"),
        "record": dict(req=asked, decision=given, actor="w"),
        "record_result": dict(req=asked, actor="w", outcome="ok", status=200,
                              response_digest=D1)}


def policies(log, _tmp):
    PolicyStore(log).load().publish(_document("p1"), actor="owner")
    return lambda log: PolicyStore(log).load(), {
        "publish": dict(doc=_document("p2", description="second",
                                      not_after=4e9), actor="owner"),
        "withdraw": dict(policy_id="p1", actor="owner", reason="done"),
        "decide_and_record": dict(policy_id="p1", req=PolicyRequest(
            action="act", subject="alice", role="WORKER", resource="res",
            task_id="t1", attributes={"size": 1}), actor="alice",
            target="res")}


def roles(log, _tmp):
    registry = RL.RoleRegistry([
        RL.RoleGrant("g-vic", "vic", RL.VERIFIER, ("kind:*",),
                     may_delegate=True)])
    RL.RoleDelegations(log, registry).load().delegate(
        actor="vic", delegation_id="d1", parent="g-vic", principal="ann",
        scope=["kind:note"])
    return lambda log: RL.RoleDelegations(log, registry).load(), {
        "delegate": dict(actor="vic", delegation_id="d2", parent="g-vic",
                         principal="bea", scope=["kind:note"],
                         valid_until_seq=90),
        "revoke": dict(actor="vic", delegation_id="d1", reason="done")}


def secrets(log, _tmp):
    provider = SE.MappingSecretProvider({"db": "a long enough value",
                                         "db2": "another long value"})

    def allowed(gid):
        return SE.grant(grant_id=gid, subject="w", task_id="t1",
                        tool_id="fetch", secret_id="db",
                        purposes=("read",))

    def opened(log):
        """A value is its process's own; the log holds that it was given."""
        store = SE.SecretStore(log).load()
        store.register("db", "a long enough value")
        return store
    first = SE.SecretStore(log).load()
    first.provision(provider, "db", actor="deployment")
    first.issue(allowed("g1"), actor="owner")
    return opened, {
        "provision": dict(provider=provider, secret_id="db2",
                          actor="deployment"),
        "provision_all": dict(provider=provider, secret_ids=("db2",),
                              actor="deployment"),
        "issue": dict(g=allowed("g2"), actor="owner"),
        "revoke": dict(grant_id="g1", actor="owner", reason="done")}


def jobs(log, _tmp):
    def opened(log):
        return Scheduler(log, policy=PolicyStore(log).load(),
                         policy_id="scheduler.default",
                         capacity={"slots": 4}).load()
    PolicyStore(log).load().publish(default_policy(), actor="owner")
    s = opened(log)
    for name in ("j0", "j1", "j2", "j3"):
        s.enqueue(job_id=name, work_digest=D1, submitter="owner",
                  task_id="t1" if name == "j1" else None)
    for name in ("j0", "j1", "j2"):
        s.mark_ready(name)
    s.dispatch(job_id="j0", worker="w", lease_id="l0", lease_seqs=40)
    s.report(job_id="j0", worker="w")
    s.enqueue(job_id="j5", work_digest=D1, submitter="owner",
              depends_on=("j0",))
    s.dispatch(job_id="j2", worker="w", lease_id="l2", lease_seqs=40)
    return opened, {
        "enqueue": dict(job_id="j4", work_digest=D2, submitter="owner",
                        priority=5, depends_on=("j1",),
                        requires_evidence=(D1,), requires_capability="c1",
                        resources={"slots": 1}, max_attempts=2,
                        idempotency_key="k", task_id="t4"),
        "set_priority": dict(job_id="j1", priority=1, actor="scheduler",
                             role="SCHEDULER", reason="late"),
        "transition": dict(job_id="j3", dst=JobState.READY,
                           actor="scheduler", reason="ready"),
        "mark_ready": dict(job_id="j3", actor="scheduler"),
        "reconcile": dict(actor="scheduler"),
        "invalidate": dict(job_id="j0", actor="owner", reason="changed"),
        "dispatch": dict(job_id="j1", worker="w", lease_id="l1",
                         lease_seqs=40, actor="scheduler", task_id="t1"),
        "renew_lease": dict(job_id="j2", worker="w", lease_id="l2",
                            lease_seqs=50),
        "report": dict(job_id="j2", worker="w",
                       failure=FailureClass.TRANSIENT, detail="again"),
        "cancel": dict(job_id="j1", actor="owner", reason="not needed",
                       cascade=True)}


def records(log, tmp):
    s = AuthorityStore(log).load()
    s.create(record_id="r1", kind="note", proposer="p", evidence={})
    s.create(record_id="r2", kind="note", proposer="p", evidence={})
    return lambda log: AuthorityStore(log).load(), {
        "create": dict(record_id="r3", kind="note", proposer="p",
                       evidence={"basis": D1}, depends_on=("r1",),
                       policy_id="p1", idempotency_key="k"),
        "transition": dict(record_id="r1", dst=State.UNDER_REVIEW, actor="v",
                           role=Role.VERIFIER, evidence={"note": "seen"},
                           policy_id="p1", expected_revision=1,
                           idempotency_key="k"),
        "add_dependency": dict(record_id="r1", depends_on=("r2",),
                               actor="SYSTEM"),
        "bind_policies": dict(actor="owner", publishers=("owner",)),
        "checkpoint": dict(checkpoints=CheckpointStore(tmp / "checkpoints"),
                           blobs=EvidenceStore(tmp / "blobs"),
                           actor="keeper")}


def research(log, _tmp):
    R.ResearchLedger(log).load().register(
        objective_id="o1", statement="is it below 400 K?", owner="owner",
        max_steps=5, max_inference_calls=5)
    return lambda log: R.ResearchLedger(log).load(), {
        "register": dict(objective_id="o2", statement="and at half?",
                         owner="owner", max_steps=5, max_inference_calls=5,
                         parent_id="o1", assignees=["a"]),
        "set_status": dict(target_id="o1", status="ABSTAINED",
                           reason="done", basis=()),
        "record_step": dict(objective_id="o1", step=1, proposal_id=None,
                            act="INFER", outcome="OK", detail="d"),
        "record_freshness": dict(
            policy_id="f1", objective_id="o1", model_id="thermal.slab",
            kind="INTERVAL", params={"seconds": 60.0}, rationale="why",
            actor="owner")}


def budgets(log, tmp):
    def budget(bid):
        return I.Budget(
            budget_id=bid, provider="fixture", models=("m",), callers=("c",),
            max_calls=20, max_cost_micro=10_000, max_input_tokens=1000,
            max_output_tokens=1000, window_s=60, max_calls_per_window=20,
            max_input_bytes=1000, max_request_output_tokens=100,
            max_output_bytes=1000, max_timeout_s=30, max_attempts=3,
            prices={"m": {"input": 1, "output": 2}})
    transcripts = EvidenceStore(tmp / "transcripts")

    def opened(log):
        return I.InferenceGateway(
            log, transcripts=transcripts, policies=PolicyStore(log).load(),
            provider=I.FixtureProvider("fixture", lambda *a: None)).load()
    CapabilityLedger(log).load().anoint(actor="owner")
    opened(log).publish_budget(budget("b1"), actor="owner")
    return opened, {
        "publish_budget": dict(budget=budget("b2"), actor="owner"),
        "withdraw_budget": dict(budget_id="b1", actor="owner",
                                reason="done")}


WORLDS = {f.__name__: f for f in (
    agents, capabilities, first_capability, idempotency, memory, egress,
    policies, roles, secrets, jobs, records, research, budgets)}

#: The writes of these ledgers that are not made here, and why.
_AN_OBJECTIVE = "needs a received proposal, or a verified result, before it"
NOT_MADE = {"InferenceGateway.infer": "needs a model's answer",
            "InferenceGateway.recover": "takes no argument",
            "ResearchLedger.hypothesize": _AN_OBJECTIVE,
            "ResearchLedger.observe": _AN_OBJECTIVE,
            "ResearchLedger.evaluate_hypothesis": _AN_OBJECTIVE,
            "ResearchLedger.propagate": _AN_OBJECTIVE}


# ---------------------------------------------------------------- the odd ones
TEXT = ("", " ", "\x00", "a\ud800", 3, None, ["a"], {"a": 1})
WHOLE = (-1, 0, True, 1.5, 2 ** 63, 10 ** 5000, float("nan"), "3", None)
SERIES = ((), ("",), ("a", "a"), [1], [None], (("a",),), {"a": 1}, None)
MAP = ({}, {"": ""}, {"a": None}, {"a": float("nan")}, {1: 2}, [], None)


def _odd(value):
    """What an argument that should be like ``value`` might be instead."""
    if isinstance(value, enum.Enum):
        return (value.value, "", None)
    if isinstance(value, bool):
        return (None, 0, "yes")
    if isinstance(value, str):
        return TEXT + (value + "\n",)
    if isinstance(value, (int, float)):
        return WHOLE
    if isinstance(value, (tuple, list, set, frozenset)):
        return SERIES
    if isinstance(value, dict):
        return MAP
    if value is None:
        return ("", 3, (), ["a"])
    return ()


def _by_hand(obj, field, value):
    """``obj`` with ``field`` set past its constructor, as whoever builds the
    object without the function that checks it does."""
    out = copy.copy(obj)
    object.__setattr__(out, field, value)
    return out


def _variants(kwargs):
    for name, value in kwargs.items():
        for odd in _odd(value):
            yield name, odd, {**kwargs, name: odd}
        if dataclasses.is_dataclass(value):
            for f in dataclasses.fields(value):
                for odd in _odd(getattr(value, f.name)):
                    yield (f"{name}.{f.name}", odd,
                           {**kwargs, name: _by_hand(value, f.name, odd)})


def _say(value) -> str:
    try:
        return repr(value)[:60]
    except ValueError:              # an int too long to print
        return f"an int of {value.bit_length()} bits"


def _findings(log) -> list:
    """What the readers that are not the ledger's own say of ``log``."""
    unread = AuditIndex(log.read_verified()[1]).misread
    return [*reconstruct(log).anomalies,
            *reconstruct_subsystems(log).anomalies,
            *(f"seq {seq}: the auditor cannot read {what}"
              for seq, left in unread.items() for what in left)]


def _world(name, tmp_path) -> tuple:
    """(how the ledger is opened, its writes, the history before them)."""
    first = EventLog(tmp_path / "first.jsonl")
    opened, writes = WORLDS[name](first, tmp_path)
    raw = first.path.read_bytes() if first.path.exists() else b""
    if raw:
        assert _findings(first) == []
    return opened, writes, raw


@pytest.mark.parametrize("name", sorted(WORLDS))
def test_whatever_a_write_is_asked_its_own_ledger_can_open_the_log(
        name, tmp_path):
    opened, writes, raw = _world(name, tmp_path)
    wrong, tried = [], 0
    for method, kwargs in writes.items():
        for what, odd, given in [("nothing", None, kwargs),
                                 *_variants(kwargs)]:
            tried += 1
            at = f"{method}({what}={_say(odd)})"
            path = tmp_path / f"{tried}.jsonl"
            path.write_bytes(raw)
            ledger, refused = opened(EventLog(path)), None
            try:
                getattr(ledger, method)(**given)
            except Exception as exc:                     # noqa: BLE001
                refused = f"{type(exc).__name__}: {str(exc)[:120]}"
            left = path.read_bytes()
            assert left.startswith(raw), at
            wrote = [json.loads(ln)["action"]
                     for ln in left[len(raw):].splitlines()]
            if what == "nothing":
                assert refused is None and wrote, (at, refused)
            try:
                opened(EventLog(path))
            except Exception as exc:                     # noqa: BLE001
                wrong.append(f"{at} wrote {wrote}, and no load of the log "
                             f"takes it: {str(exc)[:120]}")
                continue
            if refused is not None and not set(wrote) <= A_REFUSAL_RECORDS:
                wrong.append(f"{at} was refused ({refused}) and wrote "
                             f"{wrote}")
            elif refused is not None:
                try:
                    getattr(ledger, method)(**kwargs)
                    opened(EventLog(path))
                except Exception as exc:                 # noqa: BLE001
                    wrong.append(f"{at} was refused, and then the ledger "
                                 f"would not make the write as it should "
                                 f"be: {str(exc)[:120]}")
            else:
                found = [f for f in (_findings(EventLog(path)) if wrote
                                     else ())
                         if MEANT.get(method, "\0") not in f]
                if found:
                    wrong.append(f"{at} was taken, and another reader "
                                 f"says: {found[0][:120]}")
            path.unlink()
            path.with_suffix(".jsonl.head").unlink(missing_ok=True)
    assert not wrong, f"{len(wrong)} of {tried}:\n" + "\n".join(wrong[:20])
    assert tried > 40, tried


def test_the_store_puts_what_it_writes_to_its_reader_whatever_it_asked(
        tmp_path):
    """AUD-246. The writes above are asked about by the writer that makes
    them. These are what one that forgot to ask would decide, and they went
    to the log: a second create of an id, one born PROMOTED, a move from a
    state the record is not in. A key a refused record names is not spent."""
    log = EventLog(tmp_path / "log.jsonl")
    store = AuthorityStore(log).load()
    store.create(record_id="r1", kind="claim", proposer="p")
    create = {"record_id": "r2", "kind": "claim", "proposer": "p",
              "evidence": {}, "depends_on": [], "policy_id": None,
              "idempotency_key": "k"}
    move = {"record_id": "r1", "src": "UNDER_REVIEW", "dst": "VERIFIED",
            "role": "VERIFIER", "evidence": {}, "idempotency_key": "k"}
    raw, held = log.path.read_bytes(), _held(store)
    for action, payload, why in (
            ("record.create", {**create, "record_id": "r1"},
             "already exists"),
            ("record.create", {**create, "state": "PROMOTED"},
             "created directly in PROMOTED"),
            ("record.transition", move, "but the record moves it from")):
        with pytest.raises(StoreError, match=why):
            store._append_decided(lambda: {
                "actor": "p", "action": action, "payload": payload,
                "target": payload["record_id"]})
        assert log.path.read_bytes() == raw and _held(store) == held
    assert store.create(record_id="r2", kind="claim", proposer="p",
                        idempotency_key="k").record_id == "r2"
    assert set(AuthorityStore(EventLog(log.path)).load()._records) == {
        "r1", "r2"}


class _NoKey:
    """A signer that holds no key for whoever writes: it is asked once the
    record is judged, and before a byte of it is written."""

    def prepare(self, _log, ev):
        raise EventLogError(f"no key for {ev.actor!r}")


def _held(ledger) -> dict:
    """What the ledger holds of its history, by value."""
    parts = {**vars(ledger), **vars(getattr(ledger, "view", object))}
    return {k: copy.deepcopy(v) for k, v in parts.items()
            if isinstance(v, (dict, set, list))}


@pytest.mark.parametrize("name", sorted(WORLDS))
def test_a_write_that_fails_once_judged_leaves_nothing_in_the_ledger(
        name, tmp_path):
    opened, writes, raw = _world(name, tmp_path)
    for method, kwargs in writes.items():
        path = tmp_path / f"{method}.jsonl"
        path.write_bytes(raw)
        ledger = opened(EventLog(path))
        before = _held(ledger)
        assert before, "nothing to compare"
        ledger.log.signing = _NoKey()
        with pytest.raises(EventLogError, match="no key for"):
            getattr(ledger, method)(**kwargs)
        assert path.read_bytes() == raw, method
        assert _held(ledger) == before, method
        ledger.log.signing = None
        getattr(ledger, method)(**kwargs)
        assert path.read_bytes() != raw, method
        opened(EventLog(path))


def _writers(cls) -> set:
    """The public methods of ``cls`` that write to its log, by themselves or
    by way of another of its methods."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(cls)))
    methods = {n.name: n for n in tree.body[0].body
               if isinstance(n, ast.FunctionDef)}

    def writes(name, seen=()) -> bool:
        if name not in methods or name in seen:
            return False
        for n in ast.walk(methods[name]):
            if not (isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Attribute)):
                continue
            on, called = ast.unparse(n.func.value), n.func.attr
            if (on, called) == ("self", "_append_decided") or (
                    on.endswith("log")
                    and called in ("append", "append_decided")):
                return True
            if on == "self" and writes(called, (*seen, name)):
                return True
        return False
    return {f"{cls.__name__}.{m}" for m in methods
            if not m.startswith("_") and writes(m)}


def test_every_write_of_these_ledgers_is_made_here_or_named(tmp_path):
    made, found = set(), set()
    for name in WORLDS:
        (tmp_path / name).mkdir()
        opened, writes, raw = _world(name, tmp_path / name)
        path = tmp_path / name / "log.jsonl"
        path.write_bytes(raw)
        cls = type(opened(EventLog(path)))
        made |= {f"{cls.__name__}.{m}" for m in writes}
        found |= _writers(cls)
    assert made <= found, f"the scan does not see {sorted(made - found)}"
    assert found - made == set(NOT_MADE), (
        "a write is neither made above nor named with the reason it is not, "
        f"or a name is stale: {sorted((found - made) ^ set(NOT_MADE))}")
