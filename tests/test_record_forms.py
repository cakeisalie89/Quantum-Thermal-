"""A record in a form no writer gives it: refused by the reader that acts on
it, and noted by the second (AUD-216).

The reader that acts refuses such a record and with it the whole history, so
nothing runs on one. The second reader is what is left to read it with, and
it said nothing of a participant registered as proposer and verifier both,
of a grant issued again under its id for another task, or of a policy rule
whose effect is no effect. Each case below changes one honest record, or
appends it a second time changed, and asks both readers. The honest records
are the ones tests/test_every_action.py has each writer make; the field by
field comparison over every record is there.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT), str(ROOT / "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

import test_every_action as EA  # noqa: E402
import test_inference_gateway as G  # noqa: E402
import test_research_ledger as RL  # noqa: E402
from agent_substrate import actions, reconstruct as rc  # noqa: E402
from agent_substrate.canonical import digest  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.inference import InferenceGateway  # noqa: E402
from agent_substrate.policy import PolicyStore  # noqa: E402
from agent_substrate.research import ResearchLedger  # noqa: E402
from agent_substrate.tasks import LeaseError  # noqa: E402

ACTING = {**EA.ACTING,
          "inference": lambda p: InferenceGateway(
              EventLog(p), transcripts=None, provider=None,
              policies=PolicyStore(EventLog(p)).load()).load(),
          "research": lambda p: ResearchLedger(EventLog(p)).load()}
GONE = object()
D = "a" * 64


def _task(log):
    """A task's life up to its execution, in the form the runner records."""
    lease = {"lease_id": "L1", "holder": "wes", "granted_seq": 3,
             "expires_after_seq": 100}
    log.append(actor="ann", action="task.create", target="t1",
               payload={"task_id": "t1", "tool_id": "fetch",
                        "submitter": "ann", "inputs_digest": D,
                        "depends_on": []})
    for who, src, dst, role, more in (
            ("ann", "CREATED", "VALIDATED", "SUBMITTER", {}),
            ("root", "VALIDATED", "QUEUED", "SCHEDULER", {}),
            ("wes", "QUEUED", "LEASED", "WORKER", {"lease": lease}),
            ("wes", "LEASED", "EXECUTING", "WORKER", {"lease_id": "L1"}),
            ("wes", "EXECUTING", "TIMED_OUT", "WORKER", {"lease_id": "L1"})):
        log.append(actor=who, action="task.transition", target="t1",
                   payload={"task_id": "t1", "src": src, "dst": dst,
                            "role": role, **more})


def _inquiry(log):
    """A question asked, a hypothesis, what was observed, what that decides,
    and a step of the loop that asked."""
    w = RL.World(log.path.parent)
    w.hypothesis("h1")
    w.verified("rec-1")
    w.observe("obs-1")
    w.led.evaluate_hypothesis("h1")
    w.led.record_step(objective_id="o1", step=1, proposal_id=None,
                      act="OBSERVE", outcome="DONE")


def _calls(log):
    """A budget, and one model call under it."""
    w = G.World(log.path.parent)
    w.infer(w.request("a"))


@pytest.fixture(scope="module")
def histories(tmp_path_factory) -> dict:
    out = {}
    for name, write in {**{n: EA.SMALL[n] for n in (
            "directory", "grants", "egress", "secrets", "queue",
            "notes", "delegations")},
            "task": _task, "inquiry": _inquiry, "calls": _calls}.items():
        path = tmp_path_factory.mktemp(name) / "log.jsonl"
        write(EventLog(path))
        out[name] = path
    return out


def _with(payload: dict, changes: dict) -> dict:
    """``payload`` with each dotted path set to its value, or taken out; a
    number in a path is a place in a list. A document under a digest is put
    under the digest it has then, so the rule behind the digest is asked."""
    new = copy.deepcopy(payload)
    for path, value in changes.items():
        keys = [int(k) if k.isdigit() else k for k in path.split(".")]
        inner = new
        for k in keys[:-1]:
            inner = inner[k]
        if value is GONE:
            del inner[keys[-1]]
        else:
            inner[keys[-1]] = value
    for body, seal in (("document", "policy_digest"),
                       ("service", "service_digest")):
        if seal in new:
            new[seal] = digest(new[body])
    return new


def _asked(histories, tmp_path, name, action, changes, *, nth=0,
           again=False, target=None):
    """What the acting reader raises and the second reader notes when the
    ``nth`` record of ``action`` is changed; or, ``again``, when it stands
    as it was and a changed copy follows it."""
    path = histories[name]
    events, lines = EA._events(path), path.read_bytes().splitlines(True)
    i = [n for n, e in enumerate(events) if e["action"] == action][nth]
    e = events[i]
    at = tmp_path / f"{i}.jsonl"
    at.write_bytes(b"".join(lines[:i + 1 if again else i]))
    seq = EventLog(at).append(
        actor=e["actor"], action=action, target=target or e["target"],
        payload=_with(e["payload"], changes), wall_time=e["wall_time"]).seq
    try:
        ACTING[actions.owner(action)](at)
        raised = None
    except Exception as exc:                    # noqa: BLE001 - returned
        raised = exc
    return raised, EA._second(at, seq, None)


RULE = {"rule_id": "r", "effect": "ALLOW", "actions": ["a"],
        "subjects": ["s"], "roles": ["R"], "resources": ["x"], "reason": "",
        "obligations": []}
ASKED = {"prediction": dict(RL.PRED), "parameters": {}}

#: (history, action, what is changed, what the second reader says of it)
CASES = [
    # an instance
    ("directory", "agent.register", {"identity.agent_id": ""}, "agent_id"),
    ("directory", "agent.register", {"identity.kind": "PERSON"}, "kind"),
    ("directory", "agent.register", {"identity.roles": []}, "roles"),
    ("directory", "agent.register", {"identity.roles": ["BOSS"]}, "roles"),
    ("directory", "agent.register", {"identity.zzz": 1}, "'zzz'"),
    ("directory", "agent.register", {"identity.registered_by": "ann"},
     "registered by 'ann'"),
    *[("directory", "agent.register", {"identity.roles": list(pair)},
       f"both {pair[0]} and {pair[1]}")
      for pair in (("EXECUTOR", "VERIFIER"), ("PROPOSER", "VERIFIER"),
                   ("PROPOSER", "REVIEWER"), ("EXECUTOR", "REVIEWER"))],
    # a claim and a question
    ("directory", "agent.claim", {"subject": 7}, "subject"),
    ("directory", "agent.claim", {"task_id": None}, "task_id"),
    ("directory", "agent.escalation", {"escalation.zzz": 1}, "'zzz'"),
    ("directory", "agent.escalation", {"escalation.task_id": GONE},
     "names no task"),
    # a grant
    ("grants", "capability.issue", {"subject": ""}, "no subject"),
    ("grants", "capability.issue", {"task_id": None}, "no task_id"),
    ("grants", "capability.issue", {"action": "ANYTHING"}, "no action"),
    ("grants", "capability.issue", {"tool_id": "fetch"}, "names the tool"),
    ("grants", "capability.issue", {"action": "EXECUTE_TOOL"},
     "names the tool"),
    ("grants", "capability.issue", {"issued_seq": True}, "no position"),
    ("grants", "capability.issue", {"expires_after_seq": None}, "no end"),
    ("grants", "capability.issue", {"expires_after_seq": 0}, "no end"),
    ("grants", "capability.issue", {"parent_id": ["cap0"]}, "delegated from"),
    ("grants", "capability.issue", {"parent_id": "cap1"}, "delegated from"),
    ("grants", "capability.issue", {"issued_wall_time": "noon"}, "the time"),
    # a contract
    ("egress", "network.service", {"service.quota_per_task": 0}, "quota"),
    ("egress", "network.service", {"service.quota_per_task": True}, "quota"),
    ("egress", "network.service", {"service.operations": []}, "operations"),
    ("egress", "network.service", {"service.operations.0.method": "get"},
     "operations"),
    ("egress", "network.service", {"service.operations.0.path": "v1"},
     "operations"),
    ("egress", "network.service", {"service.operations.0.path": None},
     "operations"),
    ("egress", "network.service", {"service.operations": [
        {"method": "GET", "path": "/v1"}, {"method": "GET", "path": "/v1"}]},
     "operations"),
    ("egress", "network.service", {"service.hosts": ["API.example.com"]},
     "hosts"),
    ("egress", "network.service", {"service.description": None},
     "description"),
    ("egress", "network.service", {"service.zzz": 1}, "'zzz'"),
    # a policy
    ("queue", "policy.publish", {"document.policy_id": ""}, "policy_id"),
    ("queue", "policy.publish", {"document.version": 0}, "version"),
    ("queue", "policy.publish", {"document.version": True}, "version"),
    ("queue", "policy.publish", {"document.version": 2}, "version 2 after 0"),
    ("queue", "policy.publish", {"document.rules": []}, "rules"),
    ("queue", "policy.publish", {"document.description": GONE},
     "no description"),
    ("queue", "policy.publish", {"document.not_after": None}, "not_after"),
    ("queue", "policy.publish", {"document.zzz": 1}, "'zzz'"),
    ("queue", "policy.publish", {"document.rules": [{**RULE, "zzz": 1}]},
     "'zzz'"),
    ("queue", "policy.publish", {"document.rules": [
        {**RULE, "effect": "PERHAPS"}]}, "effect"),
    ("queue", "policy.publish", {"document.rules": [
        {**RULE, "actions": ["b", "a"]}]}, "actions"),
    ("queue", "policy.publish", {"document.rules": [
        {**RULE, "reason": None}]}, "reason"),
    ("queue", "policy.publish", {"document.rules": [
        {**RULE, "obligations": ["be_kind"]}]}, "obligations"),
    ("queue", "policy.publish", {"document.rules": [
        {**RULE, "effect": "DENY", "obligations": ["single_use"]}]},
     "allows nothing"),
    ("queue", "policy.publish", {"document.rules": [RULE, RULE]},
     "two rules alike"),
    # a job
    ("queue", "scheduler.enqueue", {"job.zzz": 1}, "'zzz'"),
    ("queue", "scheduler.enqueue", {"job.revision": 1}, "revision"),
    ("queue", "scheduler.enqueue", {"job.work_digest": "A" * 64},
     "names its work"),
    ("queue", "scheduler.enqueue", {"job.idempotency_key": 7},
     "idempotency_key"),
    ("queue", "scheduler.enqueue", {"job.requires_capability": []},
     "requires_capability"),
    ("queue", "scheduler.enqueue", {"job.task_id": 0}, "task_id"),
    ("queue", "scheduler.transition", {"backoff_until_seq": 1.5},
     "whole number"),
    ("queue", "scheduler.transition", {"lease_renewals": "0"},
     "whole number"),
    # a note
    ("notes", "memory.write", {"entry.zzz": 1}, "'zzz'"),
    ("notes", "memory.write", {"entry.text": GONE}, "no text"),
    # a task
    ("task", "task.create", {"depends_on": "t0"}, "dependencies"),
    ("task", "task.create", {"depends_on": [None]}, "dependencies"),
    # a question asked, and what answers it
    *[("inquiry", "research.objective", change, said) for change, said in (
        ({"objective.zzz": 1}, "'zzz'"),
        ({"objective.objective_id": "o 1"}, "objective_id"),
        ({"objective.statement": ""}, "statement"),
        ({"objective.limits.max_steps": 0}, "limits"),
        ({"objective.limits.zzz": 1}, "limits"),
        ({"objective.parent_id": "zzz"}, "no objective"),
        ({"objective.parent_id": ["o1"]}, "no objective"),
        ({"objective.assignees": ["a b"]}, "assignees"),
        ({"objective.question": {**ASKED, "prediction": {
            **RL.PRED, "op": "="}}}, "question"))],
    *[("inquiry", "research.hypothesis", change, said) for change, said in (
        ({"hypothesis.zzz": 1}, "'zzz'"),
        ({"hypothesis.hypothesis_id": ".h"}, "hypothesis_id"),
        ({"hypothesis.statement": "x" * 2001}, "statement"),
        ({"hypothesis.prediction.op": "="}, "prediction"),
        ({"hypothesis.prediction.value": None}, "prediction"),
        ({"hypothesis.prediction.unit": ""}, "prediction"),
        ({"hypothesis.depends_on": None}, "depends_on"),
        ({"hypothesis.objective_id": ["o1"]}, "could not be read"))],
    *[("inquiry", "research.observation", change, said) for change, said in (
        ({"observation.zzz": 1}, "'zzz'"),
        ({"observation.values": GONE}, "no values"),
        ({"observation.observation_id": ""}, "observation_id"),
        ({"observation.objective_id": "zzz"}, "no objective"),
        ({"observation.model_id": ["m"]}, "model_id"),
        ({"observation.record_id": ["rec-1"]}, "could not be read"))],
    *[("inquiry", "research.status", change, said) for change, said in (
        ({"basis": "obs-1"}, "basis"),
        ({"basis": [1]}, "basis"),
        ({"target_id": ["h1"]}, "could not be read"))],
    *[("inquiry", "research.step", change, said) for change, said in (
        ({"step.act": GONE}, "no act"),
        ({"step.step": True}, "step"),
        ({"step.objective_id": ["o1"]}, "could not be read"))],
]


#: What is no count, no name and no id, and was taken for one: for none, for
#: anything, or until Python looked it up (AUD-374).
CASES += [
    *[("queue", "scheduler.enqueue", {f"job.{name}": value}, said)
      for name, said in (("attempts", "attempts already spent"),
                         ("revision", "at revision"))
      for value in (None, "", False, [])],
    *[("queue", "scheduler.enqueue", {f"job.{name}": value}, name)
      for name, value in (("lease_renewals", False), ("lease_id", ""),
                          ("lease_holder", ""), ("enqueued_seq", -1.0),
                          ("reason", None))],
    *[("grants", "capability.issue", {"tool_id": value}, "names the tool")
      for value in (None, 0, [], {})],
    *[("directory", "agent.message", {f"message.{name}": value}, name)
      for name in ("message_id", "recipient_agent", "task_id")
      for value in ("", None, 7, ["m1"])],
    ("directory", "agent.message", {"message.in_reply_to": ["m1"]},
     "could not be read"),
    ("directory", "agent.message", {"message.in_reply_to": ""},
     "never sent"),
    ("grants", "capability.revoke", {"capability_id": ["cap1"]},
     "could not be read"),
    ("queue", "policy.withdraw", {"policy_id": ["scheduler.default"]},
     "could not be read"),
    *[("secrets", "secret.provision", {"secret_id": value}, "names no secret")
      for value in ("", None, 7, ["token"])],
]


def _id(case) -> str:
    name, action, changes, said = case
    return f"{action}: {', '.join(changes)} ({said})"


@pytest.mark.parametrize("case", CASES, ids=map(_id, CASES))
def test_a_record_no_writer_makes_is_refused_and_noted(histories, tmp_path,
                                                       case):
    name, action, changes, said = case
    raised, noted = _asked(histories, tmp_path, name, action, changes)
    assert raised is not None, "the reader that acts took it"
    assert type(raised).__module__.startswith("agent_substrate"), (
        f"refused in the interpreter's words: {raised!r}")
    # changed in what it is about, it is filed under another name as well
    assert any(said in n for n in noted), noted


@pytest.mark.parametrize("name, action", sorted(
    {(name, action) for name, action, _, _ in CASES}
    | {("task", "task.transition")}))
def test_the_same_record_as_its_writer_made_it_is_taken(histories, tmp_path,
                                                        name, action):
    """The control: unchanged, neither reader has a word to say."""
    n = sum(e["action"] == action for e in EA._events(histories[name]))
    for nth in range(n):
        assert _asked(histories, tmp_path, name, action, {}, nth=nth) == (
            None, [])


# ---- what a record is filed under (AUD-390) ---------------------------------

#: Kinds whose record does not say itself what it is about, and a message,
#: which names whom it is for and its task, and stands under either.
SAYS_NOT = {"policy.decision", "secret.access", "network.result",
            "agent.message"}
#: ... and those whose own rule asks it, in words of its own.
OWN_WORDS = {"network.request": "is recorded against",
             "inference.reserve": "filed under",
             "proposal.receive": "filed under another proposal's id"}


@pytest.mark.parametrize("name", ["directory", "grants", "egress", "secrets",
                                  "queue", "notes", "task", "inquiry",
                                  "calls", "delegations"])
def test_a_record_is_filed_under_what_it_is_about(histories, tmp_path, name):
    """Each reader folds a record for what its payload names. A dispatch of
    one job, a retraction of one note, that was filed under another was
    applied, and whoever asked the log about the first was not shown it. The
    store it is a record of refuses it, and the second reader says so."""
    kinds = {e["action"] for e in EA._events(histories[name])}
    assert kinds - SAYS_NOT
    for action in sorted(kinds - SAYS_NOT):
        raised, noted = _asked(histories, tmp_path, name, action, {},
                               target="another")
        said = OWN_WORDS.get(action, "is filed under 'another'")
        assert any(said in n for n in noted), (action, noted)
        if actions.owner(action) in ACTING:
            assert "is filed under 'another'" in str(raised) or \
                action in OWN_WORDS and raised is not None, (action, raised)


#: action -> where its payload says what it is about: each kind the package
#: writes, whether or not a history above has one
ABOUT = {
    **dict.fromkeys(("agent.claim", "capability.issue", "idempotency.bind",
                     "task.create", "task.transition", "task.execution",
                     "task.evidence", "task.reexecution",
                     "task.separate_verification", "task.compensation",
                     "task.compensation.authorize"), ["task_id"]),
    **dict.fromkeys(("record.create", "record.transition", "record.depend"),
                    ["record_id"]),
    **dict.fromkeys(("scheduler.transition", "scheduler.priority",
                     "scheduler.lease_renew"), ["job_id"]),
    **dict.fromkeys(("inference.dispatch", "inference.result"),
                    ["request_id"]),
    **dict.fromkeys(("role.delegate", "role.revoke"), ["delegation_id"]),
    "agent.escalation": ["escalation.task_id"],
    "agent.register": ["identity.instance_id"],
    "agent.retire": ["instance_id"],
    "capability.revoke": ["capability_id"], "capability.root": ["issuer"],
    "context.build": ["manifest.task_id"],
    "file.read": ["request.task_id", "request.resource"],
    "inference.budget": ["budget.budget_id", "budget_id"],
    "memory.invalidate": ["source"], "memory.status": ["memory_id"],
    "memory.write": ["entry.memory_id"],
    "network.grant": ["grant.task_id", "grant_id"],
    "network.service": ["service.service_id"],
    "policy.publish": ["document.policy_id"], "policy.withdraw": ["policy_id"],
    "research.freshness": ["freshness.policy_id"],
    "research.hypothesis": ["hypothesis.hypothesis_id"],
    "research.objective": ["objective.objective_id"],
    "research.observation": ["observation.observation_id"],
    "research.status": ["target_id"], "research.step": ["step.objective_id"],
    "scheduler.enqueue": ["job.job_id"],
    "secret.grant": ["grant.task_id", "grant_id"],
    "secret.provision": ["secret_id"]}


@pytest.mark.parametrize("action, path", [
    (a, path) for a, paths in sorted(ABOUT.items()) for path in paths])
def test_each_kind_says_what_it_is_filed_under(tmp_path, action, path):
    """One record of it, which is wrong in much else, filed under what it
    names and under another name."""
    payload = "one"
    for key in reversed(path.split(".")):
        payload = {key: payload}
    noted = {}
    for target in ("one", "another"):
        log = EventLog(tmp_path / f"{target}.jsonl")
        log.append(actor="w", action=action, target=target, payload=payload)
        noted[target] = [n for n in rc.reconstruct_subsystems(
            log).anomalies if "is filed under" in n]
    assert noted == {"one": [], "another": [
        f"seq 0: a {action} of 'one', which it is folded for, is filed "
        "under 'another'"]}


@pytest.mark.parametrize("action, path", [
    (a, p) for a, paths in sorted(ABOUT.items()) for p in paths])
def test_a_store_refuses_a_record_of_its_own_filed_elsewhere(action, path):
    """Of its own: another store's record is passed over, as it was."""
    payload = "one"
    for key in reversed(path.split(".")):
        payload = {key: payload}
    said = {(target, mine): actions.misfiled(SimpleNamespace(
        seq=0, action=action, target=target, payload=payload), mine)
        for target in ("one", "another")
        for mine in (actions.owner(action), "events")}
    assert said.pop(("another", actions.owner(action))) == (
        f"seq 0: a {action} of 'one' is filed under 'another', where nobody "
        "who asks about the one would find it")
    assert set(said.values()) == {None}


def test_both_readers_have_one_table_each_and_the_two_say_the_same():
    assert actions.ABOUT == rc._FILED_UNDER
    assert actions.ABOUT is not rc._FILED_UNDER


def test_every_kind_is_asked():
    """The kinds of the package's vocabulary, but for those that name nothing,
    whose name is another's to give, or whose own rule asks."""
    assert set(actions.OWNERS) - set(ABOUT) == SAYS_NOT | {
        "agent.escalation.answer", "authority.policy_binding",
        "checkpoint.state", "history.security_profile", "inference.reserve",
        "network.request", "proposal.receive"}


@pytest.mark.parametrize("payload", [
    {}, {"job_id": None}, {"job_id": ""}, {"job_id": ["one"]},
    {"job_id": 7}])
def test_what_names_nothing_is_filed_under_nothing(tmp_path, payload):
    """Another rule's to say what is wrong with it."""
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="w", action="scheduler.transition", target="another",
               payload=payload)
    noted = rc.reconstruct_subsystems(log).anomalies
    assert noted and not any("is filed under" in n for n in noted)
    _report, (ev,) = log.read_verified()
    assert actions.about(ev.action, ev.payload) is None
    assert actions.misfiled(ev, "scheduler") is None


@pytest.mark.parametrize("changes", [
    {"task_id": "t2"}, {"subject": "ben"}, {"scope": ["repo"]},
    {"expires_after_seq": 90}])
def test_a_grant_issued_again_on_other_terms_is_refused_and_noted(
        histories, tmp_path, changes):
    """The task a grant is confined to is one of its terms. Issued again for
    another one, it read here as the retry of an append."""
    raised, noted = _asked(histories, tmp_path, "grants", "capability.issue",
                           changes, again=True)
    assert "issued twice with different terms" in str(raised)
    assert any("issued twice with different terms" in n for n in noted), noted


def test_a_grant_issued_again_as_it_was_is_a_retry(histories, tmp_path):
    assert _asked(histories, tmp_path, "grants", "capability.issue", {},
                  again=True) == (None, [])


@pytest.mark.parametrize("version", [1, 3])
def test_a_policys_versions_run_one_by_one(histories, tmp_path, version):
    """Which version governed a point of the log has one answer. The second
    reader noted one published twice and one from before, and let one skip
    the version between."""
    raised, noted = _asked(
        histories, tmp_path, "queue", "policy.publish",
        {"document.version": version, "document.description": "another"},
        again=True)
    assert type(raised).__name__ == "PolicyVersionError", raised
    assert noted and f"version {version} after 1" in noted[0], noted


@pytest.mark.parametrize("cited", [GONE, None, "", "L2"])
def test_a_move_under_a_lease_cites_it(histories, tmp_path, cited):
    """The second reader supplied the lease a record left out, from the task
    it was about."""
    raised, noted = _asked(histories, tmp_path, "task", "task.transition",
                           {"lease_id": cited}, nth=3)
    assert type(raised).__name__ == "LeaseError", raised
    assert noted and "lease" in noted[0], noted


@pytest.mark.parametrize("cited", ["", "L2", 7, ["L1"]], ids=repr)
def test_a_run_that_did_not_finish_was_under_the_tasks_own_lease(
        histories, tmp_path, cited):
    """AUD-375. The worker that took a task again was told that this run of
    it had timed out by a record of the one before. Such a record need not
    cite a lease; one that does cites the task's."""
    raised, noted = _asked(histories, tmp_path, "task", "task.transition",
                           {"lease_id": cited}, nth=4)
    assert isinstance(raised, LeaseError), raised
    assert "cites lease" in str(raised) and "L1" in str(raised)
    assert len(noted) == 1 and "cites lease" in noted[0], noted


@pytest.mark.parametrize("cited", [GONE, None], ids=["left out", "null"])
def test_a_run_that_did_not_finish_need_not_cite_its_lease(
        histories, tmp_path, cited):
    assert _asked(histories, tmp_path, "task", "task.transition",
                  {"lease_id": cited}, nth=4) == (None, [])


@pytest.mark.parametrize("nth", [0, 1], ids=["validated", "queued"])
def test_a_task_that_nobody_holds_is_moved_under_no_lease(
        histories, tmp_path, nth):
    raised, noted = _asked(histories, tmp_path, "task", "task.transition",
                           {"lease_id": "L1"}, nth=nth)
    assert isinstance(raised, LeaseError), raised
    assert "is held under None" in str(raised)
    assert "is held under None" in noted[0], noted
    (tmp_path / "as written").mkdir()
    assert _asked(histories, tmp_path / "as written", "task",
                  "task.transition", {}, nth=nth) == (None, [])


def test_the_forms_name_what_the_acting_readers_name():
    """The tables are written out in the second reader, which may not import
    the modules it checks. Here they are held to them."""
    from agent_substrate import agents, capability, memory, netauth, policy
    from agent_substrate import research, scheduler
    assert set(rc._AGENT_KINDS) == {k.value for k in agents.PrincipalKind}
    assert {frozenset(p) for p in rc._ROLES_APART} == {
        frozenset(r.value for r in p) for p in agents.INCOMPATIBLE}
    assert set(rc._CAPABILITY_ACTIONS) == {a.value for a in capability.Action}
    assert set(rc._RULE_EFFECTS) == {e.value for e in policy.Effect}
    assert set(rc._RULE_OBLIGATIONS) == set(policy.OBLIGATIONS)
    assert rc._MAX_POLICY_RULES == policy.MAX_RULES
    assert rc._MAX_CONTRACT_OPERATIONS == netauth.MAX_SERVICE_OPERATIONS
    assert rc._JOB_FIELDS == set(scheduler.Job.__dataclass_fields__)
    assert set(rc._JOB_WHOLE) == set(scheduler._WHOLE_FIELDS)
    assert rc._JOB_UNMOVED == scheduler._UNMOVED
    assert rc._MEMORY_FIELDS == set(memory.MemoryEntry.__dataclass_fields__)
    assert rc._ESCALATION_FIELDS == set(agents.Escalation.__dataclass_fields__)
    assert set(rc._PREDICTION_FORM) == research._PREDICTION_KEYS
    assert set(rc._LIMITS_FORM) == research._LIMIT_KEYS
    assert set(rc._QUESTION_FORM) == research._QUESTION_KEYS
    assert set(rc._OBJECTIVE_FORM) == (
        research._OBJECTIVE_KEYS | research._OBJECTIVE_OPTIONAL)
    assert set(rc._HYPOTHESIS_FORM) == research._HYPOTHESIS_KEYS
    assert set(rc._OBSERVATION_FORM) == (
        research._OBSERVATION_KEYS | research._OBSERVATION_OPTIONAL)
    assert set(rc._STEP_FORM) == research._STEP_KEYS
