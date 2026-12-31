"""One honest record of every durable action, written by its own writer.

Two things are asked of them, each of which used to be asked by reading:

* **AUD-203**, whose name a record carries. docs/identity_inventory.json says
  it holds every identity-bearing field of every action, and its fields were
  listed by hand: a dozen that hold a principal's name were not on it, a
  read's requester among them. Here the payloads are searched for the names.
* **AUD-204**, that what the second reader refuses, the reader that acts
  refuses too. The second reader is a detector: it had always refused a
  question raised already answered (AUD-201) and it was the acting one,
  which never did, that a compensation ran on. Here each field of each
  record is changed in turn and both are asked.
* **AUD-216**, the same the other way: what the acting reader refuses, the
  second one notes. An audit is asked of a history nothing will load any
  more, and it said nothing of a registration as proposer and verifier both.
* **AUD-350**, and in its own words: a record without what it is about ended
  the load of two stores with KeyError. **AUD-374**: so did one naming a list
  where an id is looked up, with TypeError.
"""
from __future__ import annotations

import builtins
import copy
import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT), str(ROOT / "tests"), str(ROOT / "tools")):
    if p not in sys.path:
        sys.path.insert(0, p)

import identity_inventory as II  # noqa: E402
import test_agent_compensation as C  # noqa: E402
import test_inference_gateway as G  # noqa: E402
import test_research_ledger as RL  # noqa: E402
import test_role_authority as RA  # noqa: E402
from agent_substrate import actions, reconstruct as rc  # noqa: E402
from agent_substrate import inference as I  # noqa: E402
from agent_substrate import roles as R  # noqa: E402
from agent_substrate.agents import (  # noqa: E402
    BOOTSTRAP, AgentDirectory, AgentRole, PrincipalKind, identity,
)
from agent_substrate.canonical import digest  # noqa: E402
from agent_substrate.capability import (  # noqa: E402
    Action, CapabilityLedger, issue,
)
from agent_substrate.checkpoint import CheckpointStore  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.governed_tasks import GovernedTasks  # noqa: E402
from agent_substrate.idempotency import IdempotencyLedger  # noqa: E402
from agent_substrate.memory import MemoryStore  # noqa: E402
from agent_substrate.netauth import (  # noqa: E402
    NetworkAuthority, NetworkRequest, ServiceOperation, grant, parse_target,
    service,
)
from agent_substrate.policy import PolicyStore  # noqa: E402
from agent_substrate.research import ResearchLedger  # noqa: E402
from agent_substrate.scheduler import Scheduler, default_policy  # noqa: E402
from agent_substrate.secrets import (  # noqa: E402
    MappingSecretProvider, SecretRef, SecretStore,
)
from agent_substrate.secrets import grant as secret_grant  # noqa: E402
from agent_substrate.authority import Role, State  # noqa: E402
from agent_substrate.store import AuthorityStore  # noqa: E402

INVENTORY = json.loads((ROOT / "docs/identity_inventory.json").read_text(
    encoding="utf-8"))
ENTRIES = {a["action"]: a for a in INVENTORY["actions"]}
#: The composed demonstration's recorded history (docs/assurance): the
#: actions no small world here writes.
PACKAGE = ROOT / "docs/assurance/package/slab-mid-plane/history/log.jsonl"


# ---- one writer after another ----------------------------------------------
def _directory(log):
    a = AgentDirectory(log).load()
    for iid, kind, role in (("hana", PrincipalKind.HUMAN, "REVIEWER"),
                            ("ann", PrincipalKind.AGENT, "PROPOSER"),
                            ("ben", PrincipalKind.AGENT, "VERIFIER")):
        a.register(identity(agent_id=f"{iid}-software", instance_id=iid,
                            kind=kind, roles={AgentRole[role]}), by=BOOTSTRAP)
    a.claim(claim_id="c1", task_id="t1", subject="peak", by_instance="ann",
            value_digest=digest(1), role=AgentRole.PROPOSER)
    a.send(message_id="m1", sender_instance="ann", task_id="t1",
           recipient_agent="ben-software", subject="look at this",
           body_digest=digest("body"))
    a.escalate(escalation_id="e1", task_id="t1", raised_by="ann",
               question="ship it?", options=("yes", "no"))
    a.answer(escalation_id="e1", answered_by="hana", answer="yes",
             reason="checked it")
    a.retire("ben", by="hana", reason="left the project")


def _grants(log):
    caps = CapabilityLedger(log).load()
    caps.anoint(actor="root")
    caps.issue(issue(capability_id="cap1", subject="ann", task_id="t1",
                     action=Action.READ_PATHS, scope=("repo/a",),
                     issued_seq=1), actor="root")
    caps.revoke("cap1", actor="root", reason="rotated")


def _egress(log):
    a = NetworkAuthority(log).load()
    a.register_service(
        service(service_id="registrar", hosts=("api.example.com",),
                operations=(ServiceOperation("GET", "/v1"),),
                quota_per_task=3), actor="root")
    a.issue(grant(grant_id="g1", subject="ann", task_id="t1", tool_id="fetch",
                  schemes=("https",), hosts=("api.example.com",),
                  ports=(443,), methods=("GET",)), actor="root")
    req = NetworkRequest(actor="ann", task_id="t1", tool_id="fetch",
                         target=parse_target("https://api.example.com/v1"))
    assert a.record(req, a.authorize(req), actor="ann").allowed
    a.record_result(req, actor="ann", outcome="OK", status=200)
    a.revoke("g1", actor="root", reason="the work is done")


def _secrets(log):
    s = SecretStore(log).load()
    s.provision(MappingSecretProvider({"token": "a-value-to-hide"}), "token",
                actor="deploy")
    s.issue(secret_grant(grant_id="sg1", subject="ann", task_id="t1",
                         tool_id="fetch", secret_id="token",
                         purposes=("auth",)), actor="root")
    s.resolve(SecretRef("token"), grant_id="sg1", actor="ann", task_id="t1",
              tool_id="fetch", purpose="auth").reveal()
    s.revoke("sg1", actor="root", reason="the work is done")


def _queue(log):
    policy = PolicyStore(log).load()
    policy.publish(default_policy(), actor="olive")
    q = Scheduler(log, policy=policy, policy_id="scheduler.default").load()
    q.enqueue(job_id="j1", work_digest=digest("work"), submitter="ann",
              task_id="t1")
    q.set_priority(job_id="j1", priority=9, actor="root", role="SCHEDULER",
                   reason="it can wait")
    q.reconcile()
    q.dispatch(job_id="j1", worker="wes", lease_id="L1", lease_seqs=50,
               actor="root", task_id="t1")
    q.renew_lease(job_id="j1", worker="wes", lease_id="L1", lease_seqs=60)
    q.report(job_id="j1", worker="wes")
    policy.withdraw("scheduler.default", actor="olive", reason="replaced")


def _records(log):
    s = AuthorityStore(log).load()
    s.create(record_id="r0", kind="note", proposer="ann",
             evidence={"claim": digest("r0")})
    s.create(record_id="r1", kind="note", proposer="ann",
             evidence={"claim": digest("r1")})
    s.add_dependency(record_id="r1", depends_on=("r0",), actor="ann")
    s.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="ben",
                 role=Role.VERIFIER)
    s.checkpoint(CheckpointStore(log.path.parent / "cp"), actor="ann",
                 blobs=EvidenceStore(log.path.parent / "blobs"))


def _notes(log):
    m = MemoryStore(log).load()
    m.remember(memory_id="m1", text="it peaks at the middle", author="ann",
               derived_from=(digest("source"),))
    m.remember(memory_id="m2", text="an unrelated note", author="ann")
    m.invalidate_source(digest("source"), actor="ben", reason="rerun")
    m.retract("m2", actor="ann", reason="mistaken")
    IdempotencyLedger(log).load().bind(
        owner="ann", tool_id="fetch", key="k1", request_digest=digest("q"),
        task_id="t1", job_id="j1")


def _delegations(log):
    d = R.RoleDelegations(log, RA._reg()).load()
    d.delegate(actor="vic", delegation_id="d1", parent="g-vic",
               principal="walt", scope=["kind:note"])
    d.revoke(actor="vic", delegation_id="d1", reason="rotation")


def _questions(log):
    w = RL.World(log.path.parent)
    w.led.register(objective_id="o2", statement="assigned", owner="owner",
                   max_steps=2, max_inference_calls=2, assignees=["agent-a"])
    w.led.record_freshness(
        policy_id="f1", objective_id="o1", model_id="probe-1",
        kind="HISTORICAL", params={}, actor="owner",
        rationale="what it read then stays what it read")


def _spending(log):
    """Reservations granted and refused, a call that failed, one answered,
    one whose gateway died, and the budget withdrawn."""
    w = G.World(log.path.parent, lambda req, prompt, n: (
        I.ProviderReply("ERROR") if n == 1 else G.ok()),
        max_calls_per_window=2)
    w.infer(w.request("a"))
    with pytest.raises(I.InferenceRefused, match="RATE_LIMITED"):
        w.infer(w.request("b"))
    w.clock.t += 120
    w.gw._dispatch(w.gw._reserve(w.request("c"), w.prompt))
    w.clock.t += 120
    w.gateway().recover()
    w.gw.withdraw_budget("b1", actor="owner", reason="the work is done")


SMALL = {"directory": _directory, "grants": _grants, "egress": _egress,
         "secrets": _secrets, "queue": _queue, "records": _records,
         "notes": _notes, "delegations": _delegations,
         "questions": _questions, "spending": _spending}


def _undone(path):
    """A governed run of an external tool that timed out, and the undo a
    person's answer authorized."""
    base = ROOT / C.WS / "every-action"
    shutil.rmtree(base, ignore_errors=True)
    base.mkdir(parents=True)
    mp = pytest.MonkeyPatch()
    try:
        g = GovernedTasks(root=ROOT, log=EventLog(base / "log.jsonl"),
                          evidence=EvidenceStore(base / "evidence"))
        g.out_rel = f"{C.WS}/every-action/out"
        run = C._timed_out_run(g, mp)
        who = C._human(g)
        g.agents.answer(escalation_id=run.escalation_id, answered_by=who,
                        answer="COMPENSATE", reason="it was published")
        g.compensate(task_id=run.task_id, escalation_id=run.escalation_id)
        shutil.copyfile(base / "log.jsonl", path)
    finally:
        mp.undo()
        shutil.rmtree(base, ignore_errors=True)


@pytest.fixture(scope="module")
def histories(tmp_path_factory) -> dict:
    """name -> the path of a history, each in a directory of its own."""
    out = {}
    for name, write in SMALL.items():
        path = tmp_path_factory.mktemp(name) / "log.jsonl"
        write(EventLog(path))
        out[name] = path
    out["undone"] = tmp_path_factory.mktemp("undone") / "log.jsonl"
    _undone(out["undone"])
    out["package"] = tmp_path_factory.mktemp("package") / "log.jsonl"
    shutil.copyfile(PACKAGE, out["package"])
    return out


def _events(path) -> list:
    return [json.loads(x) for x in path.read_text(
        encoding="utf-8").splitlines()]


def _leaves(x, path=()):
    """``(path, value)`` of everything in a payload, a list's items under
    the list's own name."""
    if isinstance(x, dict):
        for k, v in x.items():
            yield path + (k,), v
            yield from _leaves(v, path + (k,))
    elif isinstance(x, list):
        for i, v in enumerate(x):
            yield path + (i,), v
            yield from _leaves(v, path + (i,))


def _name(path) -> str:
    return ".".join(k for k in path if isinstance(k, str))


def test_there_is_a_record_of_every_durable_action(histories):
    """A new action fails this until its own writer is called here, and what
    the tests below ask is then asked of it."""
    seen = {e["action"] for p in histories.values() for e in _events(p)}
    missing = set(II.durable_actions()) - seen
    assert not missing, f"no history here holds {sorted(missing)}"


# ---- AUD-203: whose name a record carries ----------------------------------
def _principals(events) -> set:
    """Everybody a history names by acting, and by registering."""
    who = {e["actor"] for e in events}
    for e in events:
        if e["action"] == "agent.register":
            body = e["payload"]["identity"]
            who |= {body["instance_id"], body["agent_id"]}
    return who


def test_every_field_that_names_a_principal_is_in_the_inventory(histories):
    """By value: a field that holds the name of somebody who acted in, or
    was registered into, the same history is one the inventory classifies."""
    unnamed: dict = {}
    for path in histories.values():
        events = _events(path)
        who = _principals(events)
        for e in events:
            entry = {f["name"] for f in ENTRIES[e["action"]]["fields"]
                     if f["role"] != "NONE"}
            for at, v in _leaves(e["payload"]):
                name = _name(at)
                if isinstance(v, str) and v in who and not any(
                        name == f or name.startswith(f + ".")
                        for f in entry):
                    unnamed.setdefault((e["action"], name), v)
    assert not unnamed, unnamed


def test_every_field_the_inventory_names_is_one_a_record_carries(histories):
    """A path written wrong classifies nothing: decision.subject, where the
    subject is decision.request.subject."""
    carried: dict = {}
    for path in histories.values():
        for e in _events(path):
            carried.setdefault(e["action"], set()).update(
                _name(at) for at, _ in _leaves(e["payload"]))
    absent = [(a, f["name"]) for a, entry in ENTRIES.items()
              for f in entry["fields"]
              if f["role"] != "NONE" and f["name"] not in carried[a]]
    assert not absent, absent


# ---- AUD-204: what the second reader refuses, the acting one refuses --------
def _scheduler(path):
    policy = PolicyStore(EventLog(path)).load()
    pid = next(e.payload["document"]["policy_id"]
               for e in EventLog(path).read() if e.action == "policy.publish")
    return Scheduler(EventLog(path), policy=policy, policy_id=pid).load()


def _tasks(path):
    AgentDirectory(EventLog(path)).load()
    return GovernedTasks(root=ROOT, log=EventLog(path),
                         evidence=EvidenceStore(path.parent / "evidence")
                         ).projection()


#: The reader that acts on each module's records.
ACTING = {
    "agents": lambda p: AgentDirectory(EventLog(p)).load(),
    "capability": lambda p: CapabilityLedger(EventLog(p)).load(),
    "governed_tasks": _tasks,
    "idempotency": lambda p: IdempotencyLedger(EventLog(p)).load(),
    "inference": lambda p: I.InferenceGateway(
        EventLog(p), transcripts=EvidenceStore(p.parent / "transcripts"),
        policies=PolicyStore(EventLog(p)).load(),
        provider=I.FixtureProvider(G.PROVIDER, None)).load(),
    "memory": lambda p: MemoryStore(EventLog(p)).load(),
    "netauth": lambda p: NetworkAuthority(EventLog(p)).load(),
    "policy": lambda p: PolicyStore(EventLog(p)).load(),
    "research": lambda p: ResearchLedger(EventLog(p)).load(),
    "roles": lambda p: R.RoleDelegations(EventLog(p), RA._reg()).load(),
    "scheduler": _scheduler,
    "secrets": lambda p: SecretStore(EventLog(p)).load(),
    "store": lambda p: AuthorityStore(EventLog(p)).load(),
}
#: Where the acting reader takes what the second one notes, and why that is
#: no hole: the field, or "" for the whole record.
TOLERATED = {
    ("task.evidence", ""): "no projection refuses it, and what reads it "
                           "asks that the runner wrote it, as it ran "
                           "(AUD-062, AUD-392)",
    ("agent.escalation", "escalation.state"): "left out, it is OPEN, the "
                                              "one state escalate() writes",
    ("record.transition", "src"): "a move naming none is judged from the "
                                  "state the replay holds, by both; the "
                                  "second also says so (AUD-065)",
    ("scheduler.enqueue", "job.state"): "left out, it is WAITING, the one "
                                        "state enqueue() writes",
    ("scheduler.enqueue", "job.max_attempts"): "left out, it is the "
                                               "default enqueue() writes",
}


def _second(path, seq, roles) -> list:
    """What the second reader says of the record at ``seq``."""
    said = []
    for replay in (rc.reconstruct, rc.reconstruct_tasks,
                   rc.reconstruct_subsystems):
        out = replay(EventLog(path), roles=roles)
        said += [*out.anomalies, *getattr(out, "unauthorized", ())]
    return [x for x in said if x.startswith(f"seq {seq}:")]


def _values(v, who) -> list:
    """What a field is changed to, by what it held."""
    if isinstance(v, bool):
        return [not v, "yes", None]
    if isinstance(v, int):
        return [-1, v + 1, True, str(v), None, [v]]
    if isinstance(v, str):
        return ["", "zzz", who, 7, None, v + "\ud800", [v]]
    if isinstance(v, list):
        return [[], [None], "abc", None]
    return [{}, None] if isinstance(v, dict) else ["zzz", who, 7]


GONE = object()


def _changed(payload, who):
    """``(field, payload)`` for each field changed to each value, and left
    out, and one no record has added at each level."""
    for at, v in _leaves(payload):
        for value in [x for x in _values(v, who)
                      if type(x) is not type(v) or x != v] + [GONE]:
            new = copy.deepcopy(payload)
            inner = new
            for k in at[:-1]:
                inner = inner[k]
            if value is GONE:
                del inner[at[-1]]
            else:
                inner[at[-1]] = value
            yield _name(at), new
        if isinstance(v, dict):
            new = copy.deepcopy(payload)
            inner = new
            for k in at:
                inner = inner[k]
            inner["zzz"] = 1
            yield _name(at) + ".zzz", new
    yield "zzz", {**payload, "zzz": 1}


#: The histories asked, and whose records in each: the undone run's are the
#: task projection's, the rest of its actions being in the small ones, as
#: are the inference gateway's of its own, and the research ledger's change
#: nobody's authority.
ASKED = {**{n: None for n in SMALL if n != "questions"},
         "undone": "governed_tasks", "spending": "inference"}


def _sealed(payload: dict) -> dict:
    """``payload`` with the document it carries under a digest put under the
    digest it has now, so that the rule behind the digest is asked."""
    new = dict(payload)
    for body, seal in (("document", "policy_digest"),
                       ("service", "service_digest"),
                       ("budget", "budget_digest"),
                       ("request", "request_id"),
                       ("grant", "grant_digest")):
        if seal in new and isinstance(new.get(body), dict):
            new[seal] = digest(new[body])
    return new


def _kind(e: dict) -> tuple:
    """What a record of its action it is: those that take something back,
    and of what an answer was asked, granted or not and how it ended."""
    p = e["payload"]
    return (e["action"], "revoke" in p, "withdraw" in p, p.get("granted"),
            p.get("outcome") if e["action"] == I.ACT_RESULT else None)


@pytest.fixture(scope="module")
def compared(histories, tmp_path_factory):
    """For each record changed, in its place and then after the honest one it
    is a copy of: the action and the field, what the acting reader raised or
    None, and what the second one noted."""
    done: dict = {}

    def of(name):
        if name in done:
            return done[name]
        path, at = histories[name], tmp_path_factory.mktemp("asked") / "log"
        roles = RA._reg() if name == "delegations" else None
        events, lines = _events(path), path.read_bytes().splitlines(True)
        first: dict = {}
        for i, e in enumerate(events):
            if (e["action"], "") not in TOLERATED and \
                    ASKED.get(name) in (None, actions.owner(e["action"])):
                first.setdefault(_kind(e), i)
        out = done[name] = []

        def ask(action, field, before, actor, payload, e):
            for p in at.parent.glob("log*"):
                p.unlink()
            at.write_bytes(b"".join(before))
            if actor is not None:
                # under the name it says now, so that a changed name is
                # judged for what it names, and not for where it stands
                EventLog(at).append(
                    actor=actor, action=action, payload=payload,
                    target=actions.about(action, payload) or e["target"],
                    wall_time=e["wall_time"])
            seq = len(before) - (actor is None)
            try:
                ACTING[actions.owner(action)](at)
                raised = None
            except Exception as exc:            # noqa: BLE001 - returned
                raised = f"{type(exc).__name__}: {exc}"
            return action, field, raised, _second(at, seq, roles)

        for i in first.values():
            e, action = events[i], events[i]["action"]
            who = next((x["actor"] for x in events
                        if x["actor"] != e["actor"]), "zzz-somebody")
            honest = ask(action, "", lines[:i + 1], None, None, e)
            assert honest[2:] == (None, []), honest
            cases = [("<the actor>", who, e["payload"])]
            for field, p in _changed(e["payload"], who):
                cases.append((field, e["actor"], p))
                if _sealed(p) != p:
                    cases.append((field, e["actor"], _sealed(p)))
            for field, actor, p in cases:
                for before in (lines[:i], lines[:i + 1]):
                    out.append(ask(action, field, before, actor, p, e))
        return out
    return of


def _deciding(cases) -> list:
    """Those of records that change what anyone may do, the inventory's
    ``authority_changing``: an audit trail may be read more strictly than it
    is folded, and the second reader says where it is."""
    return [x for x in cases if ENTRIES[x[0]]["authority_changing"]]


@pytest.mark.parametrize("name", [*ASKED, "questions"])
def test_an_acting_reader_refuses_in_its_own_words(compared, name):
    """AUD-350. Whoever fails closed handles the store's refusal, and Python's
    own error for what a record lacks or holds goes past it: of a policy with
    no document, a secret grant with no grant, a memory that is no text."""
    raised = [x for x in compared(name) if x[2] is not None]
    assert raised, "nothing here was refused by the acting reader"
    own = {x.__name__ for x in vars(builtins).values()
           if isinstance(x, type) and issubclass(x, Exception)}
    assert "KeyError" in own and "UnicodeEncodeError" in own
    raw = [x[:3] for x in raised if x[2].split(":")[0] in own]
    assert not raw, raw


@pytest.mark.parametrize("name", ASKED)
def test_the_acting_reader_refuses_what_the_second_does(compared, name):
    noted = [x for x in _deciding(compared(name))
             if x[3] and (x[0], x[1]) not in TOLERATED]
    assert noted, "nothing here was refused by the second reader"
    taken = [(action, field, said[0])
             for action, field, raised, said in noted if raised is None]
    assert not taken, taken


@pytest.mark.parametrize("name", ASKED)
def test_the_second_reader_notes_what_the_acting_one_refuses(compared, name):
    refused = [x for x in _deciding(compared(name)) if x[2] is not None]
    assert refused, "nothing here was refused by the acting reader"
    unsaid = [(action, field, raised)
              for action, field, raised, said in refused if not said]
    assert not unsaid, unsaid
