"""A recorded list is read as what it is, by every reader of it.

AUD-180. The egress authority's and the policy's list readers refused the
bare string and read a dict as its keys: an egress grant's or a service
contract's hosts, a policy rule's match fields and its obligations. The
policy store and the service registry checked only the digest of what they
parsed, so a dict stated under that digest was replayed as its keys.

AUD-181. The agent directory took an escalation's options and a message's
delivered-to list unchecked: escalate() made "approve" the letters a, p, r,
o, v and e, and the replay took a string, a dict, entries of any type, and
fewer than two options.

AUD-182. An egress grant's paths of the wrong type raised TypeError out of
its reader and out of the egress authority's load.

AUD-183. The second reader took a policy document's rules as recorded and a
service contract's hosts through tuple(): a string the stores refuse was
held, a service's hosts as single characters, and nothing was noted.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate import agents as A  # noqa: E402
from agent_substrate import netauth as N  # noqa: E402
from agent_substrate import policy as PO  # noqa: E402
from agent_substrate.canonical import digest  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.reconstruct import reconstruct_subsystems  # noqa: E402

EG = {"grant_id": "g", "subject": "s", "task_id": "t", "tool_id": "x",
      "schemes": ["https"], "hosts": ["api.example.com"], "ports": [443],
      "methods": ["GET"]}
SVC = N.service(service_id="svc", hosts=["api.example.com"],
                operations=(N.ServiceOperation(method="GET", path="/v1"),),
                quota_per_task=5).body()
RULE = PO.rule(rule_id="r", effect=PO.Effect.ALLOW, actions=("act",),
               subjects=("*",), roles=("*",), resources=("*",),
               obligations=("record_evidence",))
DOC = PO.document(policy_id="p", version=1, rules=(RULE,)).body()


def _with(rec: dict, **change) -> dict:
    return {**rec, **change}


def _rule_with(**change) -> dict:
    return {**DOC, "rules": [{**DOC["rules"][0], **change}]}


# ---- AUD-180: a dict is not a list, in the readers ----------------------

@pytest.mark.parametrize("field, value", [
    ("hosts", {"api.example.com": 1}),
    ("paths", {"/v1": 1}),
])
def test_an_egress_grant_list_given_as_a_dict_is_refused(field, value):
    with pytest.raises(N.NetworkError, match="list of values"):
        N.grant_from_record(_with(EG, **{field: value}))


def test_a_grant_or_a_contract_built_with_a_dict_is_refused():
    """The write side shares the reader: a caller's dict is not a list."""
    with pytest.raises(N.NetworkError, match="list of values"):
        N.grant(**_with(EG, hosts={"api.example.com": 1}))
    with pytest.raises(N.NetworkError, match="list of values"):
        N.service(service_id="svc", hosts={"api.example.com": 1},
                  operations=(N.ServiceOperation(method="GET", path="/"),),
                  quota_per_task=5)


@pytest.mark.parametrize("field", ["actions", "subjects", "roles",
                                   "resources"])
def test_a_policy_match_field_given_as_a_dict_is_refused(field):
    with pytest.raises(PO.PolicyError, match="list of strings"):
        PO.document_from_record(_rule_with(**{field: {"x": 1}}))


def test_policy_obligations_given_as_a_dict_are_refused():
    with pytest.raises(PO.PolicyError, match="list of names"):
        PO.document_from_record(
            _rule_with(obligations={"record_evidence": 1}))


def test_a_list_or_a_tuple_is_what_it_was():
    """CONTROL: each reader takes the list it always took, the API a tuple
    too, and obligations given as null are none, as they always were."""
    assert N.grant_from_record(EG).hosts == ("api.example.com",)
    assert N.grant(**_with(EG, hosts=("api.example.com",))).hosts == (
        "api.example.com",)
    assert N.service_from_record(SVC).hosts == ("api.example.com",)
    assert PO.document_from_record(DOC).rules[0].actions == ("act",)
    assert PO.document_from_record(
        _rule_with(obligations=None)).rules[0].obligations == ()


def _publish(tmp_path, doc: dict) -> EventLog:
    """``doc`` published under the digest of the document its store reads
    from it, as a writer who wanted it read would state it."""
    try:
        stated = PO.document_from_record(doc).digest()
    except PO.PolicyError:
        stated = digest(doc)
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="owner", action=PO.ACT_POLICY_PUBLISH, target="p",
               payload={"document": doc, "policy_digest": stated})
    return log


def test_a_published_rule_with_a_dict_is_refused_by_both_readers(tmp_path):
    """AUD-180 on replay, and AUD-183: the store checked only the digest of
    the document it parsed, and the second reader took the rules as
    recorded."""
    log = _publish(tmp_path, _rule_with(actions={"act": 1}))
    with pytest.raises(PO.PolicyError, match="list of strings"):
        PO.PolicyStore(log).load()
    out = reconstruct_subsystems(log)
    assert not out.policies.get("p"), out.policies
    assert any("rule 'r' has actions {'act': 1}" in a
               for a in out.anomalies), out.anomalies


def _register(tmp_path, svc: dict) -> EventLog:
    try:
        stated = N.service_from_record(svc).digest()
    except N.NetworkError:
        stated = digest(svc)
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="root", action=N.ACT_SERVICE_REGISTER, target="svc",
               payload={"service": svc, "service_digest": stated})
    return log


@pytest.mark.parametrize("hosts", [{"api.example.com": 1},
                                   "api.example.com"], ids=repr)
def test_a_contract_whose_hosts_are_not_a_list_is_refused_by_both(
        tmp_path, hosts):
    """AUD-180 (the dict, read as its keys by both) and AUD-183 (the
    string, which the store refused and the second reader held as its
    characters)."""
    log = _register(tmp_path, _with(SVC, hosts=hosts))
    with pytest.raises(N.NetworkError):
        N.NetworkAuthority(log).load()
    out = reconstruct_subsystems(log)
    assert "svc" not in out.services, out.services.get("svc")
    assert any("hosts are not a list" in a for a in out.anomalies), (
        out.anomalies)


def test_the_readers_take_the_contract_and_the_policy_they_always_took(
        tmp_path):
    """CONTROL for the two above."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    log = _register(tmp_path / "a", SVC)
    N.NetworkAuthority(log).load()
    assert reconstruct_subsystems(log).services["svc"]["hosts"] == (
        "api.example.com",)
    log = _publish(tmp_path / "b", DOC)
    PO.PolicyStore(log).load()
    out = reconstruct_subsystems(log)
    assert out.policies["p"] and not out.anomalies, out.anomalies


def test_a_published_rule_with_a_string_is_noted_by_the_second_reader(
        tmp_path):
    """AUD-183: the store always refused a match field given as a string;
    the second reader held the document and said nothing."""
    log = _publish(tmp_path, _rule_with(roles="*"))
    with pytest.raises(PO.PolicyError):
        PO.PolicyStore(log).load()
    out = reconstruct_subsystems(log)
    assert not out.policies.get("p"), out.policies
    assert any("rule 'r' has roles '*'" in a for a in out.anomalies), (
        out.anomalies)


# ---- AUD-182: an egress grant's paths -----------------------------------

@pytest.mark.parametrize("paths", [5, True, None], ids=repr)
def test_egress_paths_of_the_wrong_type_are_refused_not_raised(paths):
    with pytest.raises(N.NetworkError, match="list of values"):
        N.grant_from_record(_with(EG, paths=paths))


def test_the_egress_store_refuses_a_recorded_grant_whose_paths_are_a_number(
        tmp_path):
    """Its load raised TypeError: the grant record's paths are 5."""
    body = _with(N.grant(**EG).body(), paths=5)
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="root", action="network.grant", target="t",
               payload={"grant": body, "grant_digest": digest(body)})
    with pytest.raises(N.NetworkError):
        N.NetworkAuthority(log).load()


# ---- AUD-181: an escalation's options and a message's recipients --------

def _directory(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    d = A.AgentDirectory(log).load()
    d.register(A.identity(agent_id="p", instance_id="p-1",
                          kind=A.PrincipalKind.AGENT,
                          roles={A.AgentRole.PROPOSER}), by="system")
    return log, d


@pytest.mark.parametrize("options", ["approve", {"y": 1, "n": 1},
                                     ["y", 5], ["y", ""]], ids=repr)
def test_escalate_refuses_options_that_are_not_a_list_of_names(
        tmp_path, options):
    """escalate() made "approve" the letters a, p, r, o, v and e."""
    _log, d = _directory(tmp_path)
    with pytest.raises(A.EscalationError, match="list of non-empty"):
        d.escalate(escalation_id="e1", task_id="t", question="go?",
                   raised_by="p-1", options=options)


def test_escalate_takes_a_list_or_a_tuple_of_names(tmp_path):
    """CONTROL."""
    _log, d = _directory(tmp_path)
    esc = d.escalate(escalation_id="e1", task_id="t", question="go?",
                     raised_by="p-1", options=("approve", "reject"))
    assert esc.options == ("approve", "reject")


@pytest.mark.parametrize("options", [
    "approve", {"y": 1, "n": 1}, [5, 6], ["only"], [], ["y", "y"],
    ["y", ""]], ids=repr)
def test_a_recorded_escalation_whose_options_escalate_refuses_is_refused_by_both(
        tmp_path, options):
    """The replay took each of these; the second reader refused five, and
    held [5, 6] and ['y', ''] as the primary did."""
    log, _d = _directory(tmp_path)
    rec = {"escalation_id": "e1", "task_id": "t", "question": "go?",
           "raised_by": "p-1", "state": "OPEN", "options": options,
           "answer": None, "answered_by": None, "answer_reason": "",
           "raised_seq": -1, "answered_seq": -1}
    log.append(actor="p-1", action=A.ACT_ESCALATION, target="t",
               payload={"escalation": rec})
    with pytest.raises(A.EscalationError):
        A.AgentDirectory(log).load()
    out = reconstruct_subsystems(log)
    assert "e1" not in out.escalations, out.escalations.get("e1")
    assert any("e1" in a for a in out.anomalies), out.anomalies


MSG = {"message_id": "m1", "sender_instance": "p-1", "recipient_agent": "p",
       "task_id": "t", "subject": "s", "body_digest": "e" * 64}


def _with_its_sender(tmp_path) -> EventLog:
    """A log on which whoever sends ``MSG`` is registered, at seq 0: a message
    of nobody's is refused for that (AUD-268)."""
    log = EventLog(tmp_path / "log.jsonl")
    A.AgentDirectory(log).load().register(A.identity(
        agent_id="p", instance_id="p-1", kind=A.PrincipalKind.AGENT,
        roles={A.AgentRole.EXECUTOR}), by=A.BOOTSTRAP)
    return log


@pytest.mark.parametrize("delivered", ["p-1", {"p-1": 1}, [5], [""]],
                         ids=repr)
def test_a_message_whose_recipients_are_not_a_list_of_ids_is_refused(
        tmp_path, delivered):
    """By its reader, and by the second reader, which held it."""
    with pytest.raises(A.MessageError, match="delivered_to"):
        A.message_from_record({**MSG, "delivered_to": delivered})
    log = _with_its_sender(tmp_path)
    log.append(actor="p-1", action=A.ACT_MESSAGE, target="t",
               payload={"message": {**MSG, "delivered_to": delivered}})
    out = reconstruct_subsystems(log)
    assert "m1" not in out.messages, out.messages.get("m1")
    assert any("'m1' lists" in a for a in out.anomalies), out.anomalies


@pytest.mark.parametrize("delivered", ["p-1", {"p-1": 1}, [5], [""]],
                         ids=repr)
def test_a_copy_of_a_message_lists_its_recipients_in_the_same_form(
        tmp_path, delivered):
    """AUD-216: the second reader passed a redelivery on what it repeats, and
    never read who it says received it; the directory reads every copy."""
    log = _with_its_sender(tmp_path)
    for rec in (MSG, {**MSG, "delivered_to": delivered}):
        log.append(actor="p-1", action=A.ACT_MESSAGE, target="t",
                   payload={"message": rec})
    with pytest.raises(A.MessageError, match="delivered_to"):
        A.AgentDirectory(log).load()
    noted = reconstruct_subsystems(log).anomalies
    assert [a for a in noted if a.startswith("seq 2:") and "'m1' lists" in a], (
        noted)


def test_a_message_with_its_recipients_listed_is_read_by_both(tmp_path):
    """CONTROL."""
    rec = {**MSG, "delivered_to": ["p-1"]}
    assert A.message_from_record(rec).delivered_to == ("p-1",)
    log = _with_its_sender(tmp_path)
    log.append(actor="p-1", action=A.ACT_MESSAGE, target="t",
               payload={"message": rec})
    assert "m1" in A.AgentDirectory(log).load()._messages
    second = reconstruct_subsystems(log)
    assert "m1" in second.messages and not second.anomalies
