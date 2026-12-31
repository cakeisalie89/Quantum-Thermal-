"""A document is read by its digest, and a decision by its own, by every
reader of the policy's and the egress registry's records.

AUD-186. The policy store and the service registry held a published
document and a registered contract to the digest of what they parsed, not
to the form their writers write: a document or a contract in another form,
stated under the digest of the one read from it, was replayed. The egress
store holds a grant to the form issue() writes (AUD-106).

AUD-187. The second reader took a publication's, a contract's and a
decision's stated digest without asking what they hash to, judged a
decision with no request against an empty one, and recorded every
decision's subject and action as None. The audit index joined a decision
to the publication stating the digest it cites, and explained a decision
under a document that hashes to another digest as complete.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate import netauth as N  # noqa: E402
from agent_substrate import policy as PO  # noqa: E402
from agent_substrate.audit import AuditIndex  # noqa: E402
from agent_substrate.canonical import digest  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.reconstruct import reconstruct_subsystems  # noqa: E402

RULE = PO.rule(rule_id="r", effect=PO.Effect.ALLOW, actions=("act",),
               subjects=("*",), roles=("*",), resources=("*",),
               obligations=("record_evidence", "single_use"))
DOC = PO.document(policy_id="p", version=1, rules=(RULE,))
SVC = N.service(service_id="svc", hosts=["api.example.com"],
                operations=(N.ServiceOperation(method="GET", path="/v1"),),
                quota_per_task=5)
REQ = PO.PolicyRequest(action="act", subject="s", role="WORKER",
                       resource="res")


def _log(tmp_path, *records) -> EventLog:
    log = EventLog(tmp_path / "log.jsonl")
    for actor, action, target, payload in records:
        log.append(actor=actor, action=action, target=target,
                   payload=payload)
    return log


def _publish(body: dict, stated: str | None = None):
    return ("owner", PO.ACT_POLICY_PUBLISH, "p",
            {"document": body,
             "policy_digest": stated if stated is not None
             else PO.document_from_record(body).digest()})


def _decide(*, policy_digest=None, request=True, stated=None):
    d = DOC.evaluate(REQ).to_record()
    if policy_digest is not None:
        d["policy_digest"] = policy_digest
    if not request:
        del d["request"]
    own = digest({k: v for k, v in d.items() if k != "at_seq"})
    return ("w", PO.ACT_POLICY_DECISION, "res",
            {"decision": d,
             "decision_digest": stated if stated is not None else own})


def _register(body: dict, stated: str | None = None):
    return ("owner", N.ACT_SERVICE_REGISTER, "svc",
            {"service": body,
             "service_digest": stated if stated is not None
             else N.service_from_record(body).digest()})


def _notes(log, seq: int) -> list:
    out = reconstruct_subsystems(log)
    return [a for a in out.anomalies if a.startswith(f"seq {seq}:")]


# ---- AUD-186: the form the writers write ---------------------------------

def _rule_body(**change) -> dict:
    return {**DOC.body(), "rules": [{**DOC.body()["rules"][0], **change}]}


@pytest.mark.parametrize("body", [
    {k: v for k, v in DOC.body().items() if k != "description"},
    _rule_body(obligations=["single_use", "record_evidence"]),
    _rule_body(obligations=["record_evidence", "single_use",
                            "single_use"]),
    {**DOC.body(), "not_after": 4102444800},
], ids=["no-description", "unsorted", "repeated", "integer-expiry"])
def test_a_document_not_in_the_form_publish_writes_is_refused(tmp_path,
                                                              body):
    """Each is read as DOC, or as DOC with an expiry, and was replayed under
    the digest of the document read from it."""
    log = _log(tmp_path, _publish(body))
    with pytest.raises(PO.PolicyError, match="form its store writes"):
        PO.PolicyStore(log).load()


@pytest.mark.parametrize("change", [
    {"operations": [{"method": "get", "path": "/v1"}]},
    {"hosts": ["API.example.com"]},
    {"description": None},
], ids=["lower-case-method", "upper-case-host", "null-description"])
def test_a_contract_not_in_the_form_register_writes_is_refused(tmp_path,
                                                               change):
    log = _log(tmp_path, _register({**SVC.body(), **change}))
    with pytest.raises(N.NetworkError, match="form its store writes"):
        N.NetworkAuthority(log).load()


def test_what_the_writers_write_is_read_back(tmp_path):
    """CONTROL: a document published and a contract registered by their
    writers, and a decision made by the store, are read back by the stores,
    the second reader and the audit index alike."""
    log = EventLog(tmp_path / "log.jsonl")
    store = PO.PolicyStore(log).load()
    store.publish(DOC, actor="owner")
    made = store.decide_and_record("p", REQ, actor="w")
    N.NetworkAuthority(log).load().register_service(SVC, actor="owner")
    PO.PolicyStore(log).load()
    N.NetworkAuthority(log).load()
    out = reconstruct_subsystems(log)
    assert not out.anomalies, out.anomalies
    assert out.policies["p"] and "svc" in out.services
    assert AuditIndex.from_log(log).explain_decision(made.at_seq).complete


# ---- AUD-187: the other readers, by digest -------------------------------

def test_the_second_reader_refuses_a_publication_whose_digest_is_not_its_documents(  # noqa: E501
        tmp_path):
    log = _log(tmp_path, _publish(DOC.body(), stated="f" * 64))
    with pytest.raises(PO.PolicyError):
        PO.PolicyStore(log).load()
    notes = _notes(log, 0)
    assert any("not its document's" in n for n in notes), notes
    assert not reconstruct_subsystems(log).policies.get("p")


def test_the_second_reader_refuses_a_contract_whose_digest_is_not_its_body(
        tmp_path):
    log = _log(tmp_path, _register(SVC.body(), stated="f" * 64))
    with pytest.raises(N.NetworkError):
        N.NetworkAuthority(log).load()
    notes = _notes(log, 0)
    assert any("not its body's" in n for n in notes), notes
    assert "svc" not in reconstruct_subsystems(log).services


def test_the_second_reader_notes_a_decision_whose_digest_is_not_its_own(
        tmp_path):
    log = _log(tmp_path, _publish(DOC.body()), _decide(stated="0" * 64))
    with pytest.raises(PO.PolicyError):
        PO.PolicyStore(log).load()
    notes = _notes(log, 1)
    assert any("not its content's" in n for n in notes), notes


def test_the_second_reader_notes_a_decision_with_no_request(tmp_path):
    """Judged against an empty request, a DENY by no rule matched it."""
    d = DOC.evaluate(PO.PolicyRequest(action="other", subject="s",
                                      role="WORKER", resource="res"))
    rec = d.to_record()
    del rec["request"]
    own = digest({k: v for k, v in rec.items() if k != "at_seq"})
    log = _log(tmp_path, _publish(DOC.body()),
               ("w", PO.ACT_POLICY_DECISION, "res",
                {"decision": rec, "decision_digest": own}))
    with pytest.raises(PO.PolicyError, match="no request"):
        PO.PolicyStore(log).load()
    notes = _notes(log, 1)
    assert any("records no request" in n for n in notes), notes


def test_the_second_reader_records_who_asked_for_what(tmp_path):
    log = _log(tmp_path, _publish(DOC.body()), _decide())
    PO.PolicyStore(log).load()
    seen = reconstruct_subsystems(log).decisions[1]
    assert (seen["subject"], seen["action"]) == ("s", "act"), seen


def test_the_audit_index_finds_a_document_that_is_not_the_one_cited(
        tmp_path):
    """A publication stating one digest over a document that hashes to
    another, and a decision citing the stated one: explained as complete."""
    log = _log(tmp_path, _publish(DOC.body(), stated="f" * 64),
               _decide(policy_digest="f" * 64))
    exp = AuditIndex.from_log(log).explain_decision(1)
    assert not exp.complete
    assert any("hashes to" in g for g in exp.gaps), exp.gaps


def test_the_audit_index_finds_a_decision_whose_digest_is_not_its_own(
        tmp_path):
    log = _log(tmp_path, _publish(DOC.body()), _decide(stated="0" * 64))
    exp = AuditIndex.from_log(log).explain_decision(1)
    assert not exp.complete
    assert exp.gaps == ("the decision's stated digest is not its content's: "
                        "what is recorded is not what was decided",)


def test_the_audit_index_says_so_beside_another_hole(tmp_path):
    """The second reader names such a digest too, and is asked only where the
    auditor's own joins found nothing: of a decision that also cites a
    document this log does not hold, they alone say it."""
    log = _log(tmp_path, _publish(DOC.body()),
               _decide(stated="0" * 64, policy_digest="f" * 64))
    gaps = AuditIndex.from_log(log).explain_decision(1).gaps
    assert any("not its content's" in g for g in gaps), gaps
    assert any("matches no version" in g for g in gaps), gaps


def test_a_decision_in_its_own_words_is_explained_whole(tmp_path):
    """CONTROL: the raw records a store would write, read alike."""
    log = _log(tmp_path, _publish(DOC.body()), _decide())
    PO.PolicyStore(log).load()
    assert not _notes(log, 1)
    exp = AuditIndex.from_log(log).explain_decision(1)
    assert exp.complete and exp.outcome == "ALLOW", exp.gaps
