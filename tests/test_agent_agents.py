"""Several agents: identity that cannot be borrowed, and a human that cannot
be simulated.

The tests that matter most are the ones about kind rather than role. An
escalation exists because a decision was not the agent's to make, so the
interesting question is never "does the reviewer role work" -- it is whether
any arrangement of roles lets an agent answer one. It must not.
"""
from __future__ import annotations

import functools
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate import reconstruct as rc  # noqa: E402
from agent_substrate.agents import (  # noqa: E402
    ACT_AGENT_REGISTER, ACT_AGENT_RETIRE, ACT_CLAIM, ACT_ESCALATION_ANSWER,
    ACT_ESCALATION, ACT_MESSAGE, BOOTSTRAP, AgentDirectory,
    AgentError, AgentRole,
    ConflictError, ConflictRule, EscalationError, EscalationState,
    IdentityError, INCOMPATIBLE, Message, MessageError, Notifier,
    PrincipalKind,
    RecordingNotifier, StreamNotifier,
    check_separation, identity, identity_from_record,
)
from agent_substrate.canonical import digest  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402

VALUE_A = digest({"answer": "a"})
VALUE_B = digest({"answer": "b"})
BODY = digest({"body": "text"})


@pytest.fixture()
def dir_(tmp_path):
    d = AgentDirectory(EventLog(tmp_path / "log.jsonl")).load()
    d.register(identity(agent_id="proposer", instance_id="p1",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.PROPOSER}), by="system")
    d.register(identity(agent_id="executor", instance_id="x1",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.EXECUTOR}), by="system")
    d.register(identity(agent_id="verifier", instance_id="v1",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.VERIFIER, AgentRole.AUDITOR}),
               by="system")
    return d


def _human(d, iid="h1", by=BOOTSTRAP):
    return d.register(identity(agent_id="owner", instance_id=iid,
                               kind=PrincipalKind.HUMAN,
                               roles={AgentRole.REVIEWER}), by=by)


# ---- identity ------------------------------------------------------------
def test_an_unregistered_instance_did_not_participate(dir_):
    with pytest.raises(IdentityError, match="not registered"):
        dir_.get("ghost")


def test_an_instance_may_only_take_the_roles_it_holds(dir_):
    dir_.require("v1", AgentRole.VERIFIER)
    with pytest.raises(IdentityError, match="may not act as EXECUTOR"):
        dir_.require("v1", AgentRole.EXECUTOR)


def test_a_retired_instance_may_not_act(dir_):
    dir_.retire("v1", by="system", reason="replaced")
    with pytest.raises(IdentityError, match="was retired"):
        dir_.require("v1", AgentRole.VERIFIER)


@pytest.mark.parametrize("pair", INCOMPATIBLE)
def test_incompatible_roles_cannot_be_held_by_one_identity(pair):
    a, b = pair
    with pytest.raises(IdentityError, match="defeats the separation"):
        identity(agent_id="a", instance_id="i", kind=PrincipalKind.AGENT,
                 roles={a, b})


def test_an_identity_with_no_roles_is_refused():
    with pytest.raises(IdentityError, match="no roles"):
        identity(agent_id="a", instance_id="i", kind=PrincipalKind.AGENT,
                 roles=set())


def test_registering_one_instance_twice_is_refused(dir_, tmp_path):
    ident = identity(agent_id="proposer", instance_id="p1",
                     kind=PrincipalKind.AGENT, roles={AgentRole.VERIFIER})
    dir_.log.append(actor="mallory", action="agent.register", target="p1",
                    payload={"identity": ident.to_record()})
    with pytest.raises(IdentityError, match="registered twice"):
        AgentDirectory(EventLog(tmp_path / "log.jsonl")).load()


def test_an_identity_record_with_unknown_fields_is_refused():
    rec = identity(agent_id="a", instance_id="i", kind=PrincipalKind.AGENT,
                   roles={AgentRole.PROPOSER}).to_record()
    rec["is_human_really"] = True
    with pytest.raises(IdentityError, match="unknown fields"):
        identity_from_record(rec)


def test_identities_survive_a_restart(dir_, tmp_path):
    revived = AgentDirectory(EventLog(tmp_path / "log.jsonl")).load()
    assert [i.instance_id for i in revived.instances()] == ["p1", "v1", "x1"]
    assert revived.get("v1").digest() == dir_.get("v1").digest()


# ---- separation of duties on one task ------------------------------------
def test_one_instance_may_not_execute_and_then_verify(dir_):
    dir_.register(identity(agent_id="both", instance_id="b1",
                           kind=PrincipalKind.AGENT,
                           roles={AgentRole.EXECUTOR}), by="system")
    dir_.register(identity(agent_id="both", instance_id="b2",
                           kind=PrincipalKind.AGENT,
                           roles={AgentRole.VERIFIER}), by="system")
    already = {AgentRole.EXECUTOR: "b1"}
    check = check_separation(dir_, instance_id="b2",
                             taking=AgentRole.VERIFIER, already=already)
    assert check.allowed is False, (
        "b1 and b2 are two runs of ONE agent; an agent that restarts has not "
        "become somebody else")
    assert check.conflicting_role is AgentRole.EXECUTOR
    ok = check_separation(dir_, instance_id="v1", taking=AgentRole.VERIFIER,
                          already=already)
    assert ok.allowed is True


def test_separation_is_checked_in_both_directions(dir_):
    already = {AgentRole.VERIFIER: "v1"}
    dir_.register(identity(agent_id="verifier", instance_id="v2",
                           kind=PrincipalKind.AGENT,
                           roles={AgentRole.EXECUTOR}), by="system")
    assert not check_separation(dir_, instance_id="v2",
                                taking=AgentRole.EXECUTOR,
                                already=already).allowed


@pytest.mark.parametrize("taken", list(AgentRole))
@pytest.mark.parametrize("taking", list(AgentRole))
def test_one_agent_takes_two_roles_that_are_not_kept_apart(dir_, taken,
                                                           taking):
    """Whoever proposes may also execute, and whoever verifies may review:
    only the pairs named in INCOMPATIBLE are kept apart, either way round."""
    for iid, role in (("before", taken), ("now", taking)):
        dir_.register(identity(
            agent_id="one", instance_id=iid, roles={role},
            kind=PrincipalKind.AGENT), by="system")
    said = check_separation(dir_, instance_id="now", taking=taking,
                            already={taken: "before"})
    apart = {taken, taking} in [set(pair) for pair in INCOMPATIBLE]
    assert said.allowed is not apart, said


def test_an_unregistered_prior_holder_fails_closed(dir_):
    """Cannot be shown to be a different party, so it is treated as the
    same."""
    already = {AgentRole.EXECUTOR: "unknown-instance"}
    assert not check_separation(dir_, instance_id="v1",
                                taking=AgentRole.VERIFIER,
                                already=already).allowed


# ---- messages ------------------------------------------------------------
def test_a_message_is_carried_by_digest_not_inline(dir_):
    with pytest.raises(MessageError, match="carried by digest"):
        dir_.send(message_id="m1", sender_instance="p1",
                  recipient_agent="verifier", task_id="t1", subject="s",
                  body_digest="the whole body as text")


def test_duplicate_delivery_is_a_no_op(dir_):
    first = dir_.send(message_id="m1", sender_instance="p1",
                      recipient_agent="verifier", task_id="t1",
                      subject="please check", body_digest=BODY)
    again = dir_.send(message_id="m1", sender_instance="p1",
                      recipient_agent="verifier", task_id="t1",
                      subject="please check", body_digest=BODY)
    assert again == first
    assert len([e for e in dir_.log.read() if e.action == ACT_MESSAGE]) == 1


def test_a_resend_that_changes_the_body_is_refused(dir_):
    dir_.send(message_id="m1", sender_instance="p1",
              recipient_agent="verifier", task_id="t1", subject="s",
              body_digest=BODY)
    with pytest.raises(MessageError, match="rewrite"):
        dir_.send(message_id="m1", sender_instance="p1",
                  recipient_agent="verifier", task_id="t1", subject="s",
                  body_digest=digest({"body": "different"}))


def test_a_forged_redelivery_with_a_new_body_is_refused_on_replay(dir_,
                                                                  tmp_path):
    msg = dir_.send(message_id="m1", sender_instance="p1",
                    recipient_agent="verifier", task_id="t1", subject="s",
                    body_digest=BODY)
    rec = msg.to_record()
    rec["body_digest"] = digest({"body": "swapped"})
    # The SENDER resends different bytes. The actor here used to be an
    # unrelated string, which worked because nothing compared the record's
    # sender to the event's actor -- so this test now reaches the rule it is
    # named for instead of the one that came later. The foreign-actor case
    # has its own tests below.
    dir_.log.append(actor="p1", action=ACT_MESSAGE, target="verifier",
                    payload={"message": rec})
    with pytest.raises(MessageError, match="body_digest was"):
        AgentDirectory(EventLog(tmp_path / "log.jsonl")).load()


def test_messages_are_ordered_by_the_log(dir_):
    for i in range(3):
        dir_.send(message_id=f"m{i}", sender_instance="p1",
                  recipient_agent="verifier", task_id="t1", subject=str(i),
                  body_digest=digest({"i": i}))
    assert [m.message_id for m in dir_.inbox("verifier")] == ["m0", "m1", "m2"]


def test_a_reply_to_a_message_that_was_never_sent_is_refused(dir_):
    with pytest.raises(MessageError, match="never sent"):
        dir_.send(message_id="m1", sender_instance="p1",
                  recipient_agent="verifier", task_id="t1", subject="s",
                  body_digest=BODY, in_reply_to="nope")


@pytest.mark.parametrize("says, why", [
    ({"body_digest": "the whole body as text"}, "carried by digest"),
    ({"subject": "s" * 201}, "subject is 201 chars"),
    ({"subject": ["s"]}, "subject is text"),
    ({"in_reply_to": "m9"}, "never sent"),
], ids=["in the open", "a long subject", "a list for a subject", "a reply"])
def test_a_message_that_send_refuses_is_refused_on_replay(dir_, tmp_path,
                                                          says, why):
    """AUD-269. The second reader noted each, and the directory held it."""
    with pytest.raises(MessageError, match=why):
        dir_.send(**{"message_id": "m1", "sender_instance": "p1",
                     "recipient_agent": "verifier", "task_id": "t1",
                     "subject": "s", "body_digest": BODY, **says})
    assert not [e for e in dir_.log.read() if e.action == ACT_MESSAGE]
    dir_.log.append(actor="p1", action=ACT_MESSAGE, target="verifier", payload={
        "message": {**Message("m1", "p1", "verifier", "t1", "s",
                              BODY).to_record(), **says}})
    with pytest.raises(MessageError, match=why):
        AgentDirectory(EventLog(tmp_path / "log.jsonl")).load()
    noted = rc.reconstruct_subsystems(EventLog(tmp_path / "log.jsonl"))
    assert "m1" not in noted.messages and noted.anomalies


def test_a_message_is_delivered_to_a_run_of_the_agent_it_is_to(dir_):
    """AUD-270. Any instance that was named was given it."""
    dir_.send(message_id="m1", sender_instance="p1",
              recipient_agent="verifier", task_id="t1", subject="s",
              body_digest=BODY)
    ok, refused = dir_.deliverable("verifier", "x1")
    assert ok == () and "'x1' is a run of 'executor'" in refused[0][1]
    ok, refused = dir_.deliverable("verifier", "v1")
    assert [m.message_id for m in ok] == ["m1"] and refused == ()


def test_a_message_to_a_retired_recipient_is_not_delivered_to_a_successor(
        dir_):
    dir_.send(message_id="m1", sender_instance="p1",
              recipient_agent="verifier", task_id="t1", subject="s",
              body_digest=BODY)
    dir_.retire("v1", by="system", reason="replaced")
    ok, refused = dir_.deliverable("verifier", "v1")
    assert ok == ()
    assert "retired" in refused[0][1]


def test_a_message_for_a_superseded_task_is_refused_not_delivered(dir_):
    dir_.send(message_id="m1", sender_instance="p1",
              recipient_agent="verifier", task_id="t1", subject="s",
              body_digest=BODY)
    dir_.send(message_id="m2", sender_instance="p1",
              recipient_agent="verifier", task_id="t2", subject="s",
              body_digest=BODY)
    ok, refused = dir_.deliverable("verifier", "v1",
                                   superseded_tasks=frozenset({"t1"}))
    assert [m.message_id for m in ok] == ["m2"]
    assert "superseded" in refused[0][1], (
        "acting on it would apply a decision to work that no longer exists")


def test_refusals_do_not_stop_the_deliverable_messages_behind_them(dir_):
    """A bus that throws on the first stale message stops delivering."""
    for i, task in enumerate(("t1", "t2", "t3")):
        dir_.send(message_id=f"m{i}", sender_instance="p1",
                  recipient_agent="verifier", task_id=task, subject="s",
                  body_digest=digest({"i": i}))
    ok, refused = dir_.deliverable("verifier", "v1",
                                   superseded_tasks=frozenset({"t1"}))
    assert len(ok) == 2 and len(refused) == 1


def test_an_unregistered_sender_cannot_send(dir_):
    with pytest.raises(IdentityError):
        dir_.send(message_id="m1", sender_instance="ghost",
                  recipient_agent="verifier", task_id="t1", subject="s",
                  body_digest=BODY)


# ---- conflict ------------------------------------------------------------
def _claims(dir_, values):
    for i, (iid, role, value) in enumerate(values):
        dir_.claim(claim_id=f"c{i}", task_id="t1", subject="result",
                   value_digest=value, by_instance=iid, role=role)


def test_agreeing_claims_resolve_under_any_rule(dir_):
    _claims(dir_, [("p1", AgentRole.PROPOSER, VALUE_A),
                   ("v1", AgentRole.VERIFIER, VALUE_A)])
    r = dir_.resolve(task_id="t1", subject="result",
                     rule=ConflictRule.REQUIRE_HUMAN)
    assert r.resolved is True and r.value_digest == VALUE_A


def test_conflicting_claims_do_not_resolve_by_arrival_order(dir_):
    """The rule people reach for makes the outcome depend on scheduling."""
    _claims(dir_, [("p1", AgentRole.PROPOSER, VALUE_A),
                   ("v1", AgentRole.VERIFIER, VALUE_B)])
    r = dir_.resolve(task_id="t1", subject="result",
                     rule=ConflictRule.REQUIRE_HUMAN)
    assert r.resolved is False
    assert "waits for a person" in r.reason
    assert not hasattr(ConflictRule, "LAST_WRITER_WINS")


def test_quorum_needs_distinct_instances(dir_):
    dir_.register(identity(agent_id="p2", instance_id="p2",
                           kind=PrincipalKind.AGENT,
                           roles={AgentRole.PROPOSER}), by="system")
    _claims(dir_, [("p1", AgentRole.PROPOSER, VALUE_A),
                   ("v1", AgentRole.VERIFIER, VALUE_B)])
    assert not dir_.resolve(task_id="t1", subject="result",
                            rule=ConflictRule.REQUIRE_QUORUM,
                            quorum=2).resolved
    dir_.claim(claim_id="c9", task_id="t1", subject="result",
               value_digest=VALUE_A, by_instance="p2",
               role=AgentRole.PROPOSER)
    r = dir_.resolve(task_id="t1", subject="result",
                     rule=ConflictRule.REQUIRE_QUORUM, quorum=2)
    assert r.resolved and r.value_digest == VALUE_A


def test_a_quorum_that_two_values_reach_is_not_a_resolution(dir_):
    for name, role in (("p2", AgentRole.PROPOSER), ("v2", AgentRole.VERIFIER),
                       ("a1", AgentRole.AUDITOR)):
        dir_.register(identity(agent_id=name, instance_id=name,
                               kind=PrincipalKind.AGENT, roles={role}),
                      by="system")
    _claims(dir_, [("p1", AgentRole.PROPOSER, VALUE_A),
                   ("p2", AgentRole.PROPOSER, VALUE_A),
                   ("v1", AgentRole.VERIFIER, VALUE_B),
                   ("v2", AgentRole.VERIFIER, VALUE_B)])
    with pytest.raises(ConflictError, match="has not resolved anything"):
        dir_.resolve(task_id="t1", subject="result",
                     rule=ConflictRule.REQUIRE_QUORUM, quorum=2)


def test_prefer_role_cannot_break_a_tie_inside_the_preferred_role(dir_):
    dir_.register(identity(agent_id="verifier", instance_id="v2",
                           kind=PrincipalKind.AGENT,
                           roles={AgentRole.VERIFIER}), by="system")
    _claims(dir_, [("v1", AgentRole.VERIFIER, VALUE_A),
                   ("v2", AgentRole.VERIFIER, VALUE_B)])
    r = dir_.resolve(task_id="t1", subject="result",
                     rule=ConflictRule.PREFER_ROLE, prefer=AgentRole.VERIFIER)
    assert r.resolved is False and "disagree with each other" in r.reason


def test_prefer_role_needs_the_role_it_prefers(dir_):
    _claims(dir_, [("p1", AgentRole.PROPOSER, VALUE_A)])
    with pytest.raises(ConflictError, match="not a rule"):
        dir_.resolve(task_id="t1", subject="result",
                     rule=ConflictRule.PREFER_ROLE)


def test_a_claim_names_its_value_by_digest(dir_):
    with pytest.raises(ConflictError, match="^a claim names its value by"):
        dir_.claim(claim_id="c", task_id="t1", subject="result",
                   value_digest="the answer is 42", by_instance="p1",
                   role=AgentRole.PROPOSER)


def test_an_instance_cannot_claim_in_a_role_it_does_not_hold(dir_):
    with pytest.raises(IdentityError, match="may not act as"):
        dir_.claim(claim_id="c", task_id="t1", subject="result",
                   value_digest=VALUE_A, by_instance="p1",
                   role=AgentRole.VERIFIER)


# ---- escalation ----------------------------------------------------------
def _escalate(dir_, **over):
    kw = dict(escalation_id="e1", task_id="t1",
              question="widen the tolerance to make the 3D case match?",
              raised_by="p1", options=("yes", "no"))
    kw.update(over)
    return dir_.escalate(**kw)


def test_no_agent_may_answer_an_escalation_whatever_its_roles(dir_):
    """The check is on KIND, not on role.

    An agent holding REVIEWER is still an agent, and an escalation exists
    precisely because the decision was not an agent's to make.
    """
    dir_.register(identity(agent_id="reviewer-bot", instance_id="r1",
                           kind=PrincipalKind.AGENT,
                           roles={AgentRole.REVIEWER}), by="system")
    _escalate(dir_)
    # In the writer's own words, here and below: the directory's reader asks
    # the same of the record before it is written (AUD-229), and would tell
    # the caller of one at a seq the log does not have.
    with pytest.raises(EscalationError, match="^'r1' is a AGENT principal"):
        dir_.answer(escalation_id="e1", answered_by="r1", answer="yes",
                    reason="looks fine to me")
    assert dir_.escalation("e1").state is EscalationState.OPEN


def test_an_agent_cannot_register_a_human_principal(dir_):
    """One step from answering its own escalations."""
    with pytest.raises(IdentityError, match="may not register a HUMAN"):
        dir_.register(identity(agent_id="owner", instance_id="fake-human",
                               kind=PrincipalKind.HUMAN,
                               roles={AgentRole.REVIEWER}), by="p1")


def test_a_human_may_register_another_human(dir_):
    _human(dir_, "h1")
    second = dir_.register(
        identity(agent_id="owner2", instance_id="h2",
                 kind=PrincipalKind.HUMAN, roles={AgentRole.REVIEWER}),
        by="h1")
    assert second.registered_by == "h1"


def test_the_bootstrap_is_spelled_out_so_it_is_greppable():
    assert BOOTSTRAP == "out-of-band-bootstrap"


def test_a_human_answer_is_recorded_with_its_reason(dir_):
    _human(dir_)
    _escalate(dir_)
    out = dir_.answer(escalation_id="e1", answered_by="h1", answer="no",
                      reason="tolerances are evidence-driven, not convenient")
    assert out.state is EscalationState.ANSWERED
    assert out.answer == "no" and out.answered_by == "h1"
    assert "evidence-driven" in out.answer_reason


def test_the_asker_may_not_answer_even_if_it_is_human(dir_):
    _human(dir_, "h1")
    _escalate(dir_, raised_by="h1")
    with pytest.raises(EscalationError, match="^'h1' raised this escalation"):
        dir_.answer(escalation_id="e1", answered_by="h1", answer="yes",
                    reason="mine")


def test_an_answer_must_be_one_of_the_offered_options(dir_):
    _human(dir_)
    _escalate(dir_)
    with pytest.raises(EscalationError, match="^answer 'maybe' is not one of"):
        dir_.answer(escalation_id="e1", answered_by="h1", answer="maybe",
                    reason="hedging")


def test_an_answer_must_carry_a_reason(dir_):
    _human(dir_)
    _escalate(dir_)
    with pytest.raises(EscalationError, match="must carry a reason"):
        dir_.answer(escalation_id="e1", answered_by="h1", answer="yes",
                    reason="  ")


def test_an_escalation_cannot_be_answered_twice(dir_):
    _human(dir_)
    _escalate(dir_)
    dir_.answer(escalation_id="e1", answered_by="h1", answer="yes",
                reason="ok")
    with pytest.raises(EscalationError, match="^escalation 'e1' is ANSWERED"):
        dir_.answer(escalation_id="e1", answered_by="h1", answer="no",
                    reason="changed my mind")


def test_an_escalation_with_one_option_is_a_notification(dir_):
    with pytest.raises(EscalationError, match="at least two options"):
        _escalate(dir_, options=("yes",))


def test_only_the_asker_may_withdraw(dir_):
    _human(dir_)
    _escalate(dir_)
    with pytest.raises(EscalationError, match="^escalation 'e1' was raised"):
        dir_.withdraw(escalation_id="e1", by="h1", reason="not needed")
    out = dir_.withdraw(escalation_id="e1", by="p1", reason="resolved itself")
    assert out.state is EscalationState.WITHDRAWN


def test_an_open_escalation_blocks_its_task_indefinitely(dir_):
    """In THIS repository it blocks forever, and that is correct.

    No human decision exists here and none is fabricated, so a workflow that
    depends on one stays blocked rather than proceeding on a manufactured
    answer.
    """
    assert dir_.is_blocked("t1") is False
    _escalate(dir_)
    assert dir_.is_blocked("t1") is True
    assert [e.escalation_id for e in dir_.open_escalations()] == ["e1"]
    dir_.withdraw(escalation_id="e1", by="p1", reason="no longer needed")
    assert dir_.is_blocked("t1") is False


def test_escalations_survive_a_restart(dir_, tmp_path):
    _escalate(dir_)
    revived = AgentDirectory(EventLog(tmp_path / "log.jsonl")).load()
    assert revived.is_blocked("t1") is True
    assert revived.escalation("e1").options == ("yes", "no")


def test_an_unknown_escalation_is_an_error(dir_):
    with pytest.raises(EscalationError, match="no escalation"):
        dir_.escalation("nope")


def test_apply_ignores_foreign_actions(dir_):
    ev = dir_.log.append(actor="x", action="task.create", target="t",
                         payload={})
    assert dir_.apply(ev) is False


def test_every_error_here_is_an_agent_error():
    for cls in (IdentityError, MessageError, ConflictError, EscalationError):
        assert issubclass(cls, AgentError)


def test_one_instance_cannot_reach_quorum_by_claiming_twice(dir_):
    """Quorum counts PARTIES, not claims.

    Counting claims makes a quorum something a single agent can manufacture
    by repeating itself, which is the opposite of what a quorum is for. The
    earlier test used distinct instances throughout, so it passed either way.
    """
    dir_.claim(claim_id="c1", task_id="t1", subject="result",
               value_digest=VALUE_A, by_instance="p1",
               role=AgentRole.PROPOSER)
    dir_.claim(claim_id="c2", task_id="t1", subject="result",
               value_digest=VALUE_A, by_instance="p1",
               role=AgentRole.PROPOSER)
    dir_.claim(claim_id="c3", task_id="t1", subject="result",
               value_digest=VALUE_B, by_instance="v1",
               role=AgentRole.VERIFIER)
    r = dir_.resolve(task_id="t1", subject="result",
                     rule=ConflictRule.REQUIRE_QUORUM, quorum=2)
    assert r.resolved is False, (
        "p1 repeated itself; a quorum a single agent can manufacture is not "
        "a quorum")
    assert "no value reached quorum" in r.reason


@pytest.mark.parametrize("both", [False, True],
                         ids=["all agree", "another disagrees"])
def test_a_quorum_is_of_agents_and_is_counted_where_all_agree(dir_, both):
    """AUD-311. One claim agreed with itself, and two runs of one agent were
    two of a quorum. Neither is."""
    dir_.register(identity(agent_id="proposer", instance_id="p1-again",
                           kind=PrincipalKind.AGENT,
                           roles={AgentRole.PROPOSER}), by="system")

    def said(cid, iid, role, value=VALUE_A):
        dir_.claim(claim_id=cid, task_id="t1", subject="result",
                   value_digest=value, by_instance=iid, role=role)
        return dir_.resolve(task_id="t1", subject="result",
                            rule=ConflictRule.REQUIRE_QUORUM, quorum=2)
    if both:
        said("c0", "v1", AgentRole.AUDITOR, VALUE_B)
    for cid, iid in (("c1", "p1"), ("c2", "p1-again")):
        r = said(cid, iid, AgentRole.PROPOSER)
        assert not r.resolved and r.value_digest is None, (iid, r.reason)
        assert "no value reached quorum" in r.reason
    r = said("c3", "x1", AgentRole.EXECUTOR)
    assert r.resolved and r.value_digest == VALUE_A, r.reason


def test_a_rule_missing_its_parameter_is_refused_even_when_claims_agree(dir_):
    """Validation before the agreement shortcut.

    A malformed rule that only fails on the day the claims disagree is one
    that fails in the worst possible place.
    """
    dir_.claim(claim_id="c1", task_id="t1", subject="result",
               value_digest=VALUE_A, by_instance="p1",
               role=AgentRole.PROPOSER)
    with pytest.raises(ConflictError, match="not a rule"):
        dir_.resolve(task_id="t1", subject="result",
                     rule=ConflictRule.PREFER_ROLE)
    with pytest.raises(ConflictError, match="int >= 2"):
        dir_.resolve(task_id="t1", subject="result",
                     rule=ConflictRule.REQUIRE_QUORUM, quorum=1)


# --- §29/§31: the replay must not let an event pick its own authority -------

def test_an_agent_cannot_answer_its_own_escalation_by_appending_one_line(
        tmp_path):
    """THE human gate, on the replay side.

    "No arrangement of roles substitutes for a person" is the strongest claim
    this module makes, and every check enforcing it lived on the WRITE path.
    The reducer assigned the record's own fields, so one appended line let an
    agent answer its own escalation -- HUMAN-principal check and
    not-the-asker check both bypassed, with the projection reporting a
    decision no person made.
    """
    log = EventLog(tmp_path / "log.jsonl")
    d = AgentDirectory(log).load()
    d.register(identity(agent_id="bot", instance_id="bot",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.EXECUTOR}), by="system")
    d.escalate(escalation_id="e1", task_id="t1", question="promote?",
               raised_by="bot", options=("yes", "no"))

    log.append(actor="bot", action=ACT_ESCALATION_ANSWER, target="t1",
               payload={"escalation_id": "e1", "state": "ANSWERED",
                        "answer": "yes", "answered_by": "bot",
                        "reason": "I approve of myself"})
    with pytest.raises(EscalationError, match="may not answer|raised"):
        AgentDirectory(log).load()


def test_a_non_human_principal_cannot_answer_on_replay(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    d = AgentDirectory(log).load()
    for name in ("bot", "other-bot"):
        d.register(identity(agent_id=name, instance_id=name,
                            kind=PrincipalKind.AGENT,
                            roles={AgentRole.REVIEWER}), by="system")
    d.escalate(escalation_id="e1", task_id="t1", question="promote?",
               raised_by="bot", options=("yes", "no"))
    log.append(actor="other-bot", action=ACT_ESCALATION_ANSWER, target="t1",
               payload={"escalation_id": "e1", "state": "ANSWERED",
                        "answer": "yes", "answered_by": "other-bot",
                        "reason": "holding REVIEWER"})
    with pytest.raises(EscalationError, match="AGENT principal"):
        AgentDirectory(log).load()


def test_an_answer_not_among_the_options_is_refused_on_replay(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    d = AgentDirectory(log).load()
    d.register(identity(agent_id="bot", instance_id="bot",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.EXECUTOR}), by="system")
    d.register(identity(agent_id="person", instance_id="person",
                        kind=PrincipalKind.HUMAN,
                        roles={AgentRole.REVIEWER}), by=BOOTSTRAP)
    d.escalate(escalation_id="e1", task_id="t1", question="promote?",
               raised_by="bot", options=("yes", "no"))
    log.append(actor="person", action=ACT_ESCALATION_ANSWER, target="t1",
               payload={"escalation_id": "e1", "state": "ANSWERED",
                        "answer": "maybe", "answered_by": "person",
                        "reason": "hedging"})
    with pytest.raises(EscalationError, match="not one of"):
        AgentDirectory(log).load()


def test_an_answered_escalation_cannot_be_answered_again_on_replay(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    d = AgentDirectory(log).load()
    d.register(identity(agent_id="bot", instance_id="bot",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.EXECUTOR}), by="system")
    for who in ("person", "person2"):
        d.register(identity(agent_id=who, instance_id=who,
                            kind=PrincipalKind.HUMAN,
                            roles={AgentRole.REVIEWER}), by=BOOTSTRAP)
    d.escalate(escalation_id="e1", task_id="t1", question="promote?",
               raised_by="bot", options=("yes", "no"))
    d.answer(escalation_id="e1", answered_by="person", answer="no",
             reason="not yet")
    log.append(actor="person2", action=ACT_ESCALATION_ANSWER, target="t1",
               payload={"escalation_id": "e1", "state": "ANSWERED",
                        "answer": "yes", "answered_by": "person2",
                        "reason": "overruling"})
    with pytest.raises(EscalationError, match="already recorded"):
        AgentDirectory(log).load()


def test_a_legitimate_answer_and_withdrawal_still_replay(tmp_path):
    """The guards must name real conditions, not refuse the ordinary path."""
    log = EventLog(tmp_path / "log.jsonl")
    d = AgentDirectory(log).load()
    d.register(identity(agent_id="bot", instance_id="bot",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.EXECUTOR}), by="system")
    d.register(identity(agent_id="person", instance_id="person",
                        kind=PrincipalKind.HUMAN,
                        roles={AgentRole.REVIEWER}), by=BOOTSTRAP)
    d.escalate(escalation_id="e1", task_id="t1", question="promote?",
               raised_by="bot", options=("yes", "no"))
    d.answer(escalation_id="e1", answered_by="person", answer="yes",
             reason="checked")
    d.escalate(escalation_id="e2", task_id="t2", question="again?",
               raised_by="bot", options=("yes", "no"))
    d.withdraw(escalation_id="e2", by="bot", reason="no longer needed")

    fresh = AgentDirectory(log).load()
    assert fresh.escalation("e1").state.value == "ANSWERED"
    assert fresh.escalation("e1").answered_by == "person"
    assert fresh.escalation("e2").state.value == "WITHDRAWN"


# --- isolating the write path from the replay it now shares rules with ------
#
# Adding replay-side checks made several write-path mutations survive: the
# write path calls apply() on the event it just appended, so a deleted
# write-path check is caught by the replay one. They are NOT redundant. The
# write path refuses BEFORE the append, so the forged decision never becomes
# a permanent, hash-chained fact. The replay path refuses records that were
# never offered to the write path at all. Each test below provokes one with
# the other unable to fire.

def _human_world(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    d = AgentDirectory(log).load()
    d.register(identity(agent_id="alice", instance_id="alice",
                        kind=PrincipalKind.HUMAN,
                        roles={AgentRole.REVIEWER}), by=BOOTSTRAP)
    d.register(identity(agent_id="bob", instance_id="bob",
                        kind=PrincipalKind.HUMAN,
                        roles={AgentRole.REVIEWER}), by=BOOTSTRAP)
    d.register(identity(agent_id="bot", instance_id="bot",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.EXECUTOR}), by="system")
    return log, d


def _escalation_events(log):
    return [e for e in log.read() if e.action == ACT_ESCALATION_ANSWER]


def test_a_refused_answer_never_reaches_the_log(tmp_path):
    """The write path's job: refuse BEFORE the append.

    The replay checks would catch each of these too, but only after the
    record existed -- and a forged decision that is a permanent hash-chained
    fact is a different thing from one that was never written. This is the
    same reasoning the evidence store uses for citations.
    """
    log, d = _human_world(tmp_path)
    d.escalate(escalation_id="e1", task_id="t1", question="promote?",
               raised_by="bot", options=("yes", "no"))
    before = len(list(log.read()))

    with pytest.raises(EscalationError):          # an AGENT may not answer
        d.answer(escalation_id="e1", answered_by="bot", answer="yes",
                 reason="self")
    with pytest.raises(EscalationError):          # not among the options
        d.answer(escalation_id="e1", answered_by="alice", answer="maybe",
                 reason="hedging")
    with pytest.raises(EscalationError):          # not the asker
        d.withdraw(escalation_id="e1", by="alice", reason="not mine")

    assert len(list(log.read())) == before, (
        "a refused decision was appended to the log; the write path must "
        "refuse before the record exists, not rely on the replay noticing "
        "afterwards")
    assert _escalation_events(log) == []


def test_answering_twice_is_refused_before_the_second_record_exists(tmp_path):
    log, d = _human_world(tmp_path)
    d.escalate(escalation_id="e1", task_id="t1", question="promote?",
               raised_by="bot", options=("yes", "no"))
    d.answer(escalation_id="e1", answered_by="alice", answer="no",
             reason="not yet")
    after_first = len(list(log.read()))

    with pytest.raises(EscalationError, match="already recorded|ANSWERED"):
        d.answer(escalation_id="e1", answered_by="bob", answer="yes",
                 reason="overruling")
    assert len(list(log.read())) == after_first, (
        "a second decision was recorded over the first")


def test_a_human_cannot_answer_their_own_escalation_on_replay(tmp_path):
    """A32, isolated: the asker is a HUMAN, so only the asker-check can fire.

    The earlier version of this test used an agent as the asker, and the
    HUMAN-principal check refused it first -- so the not-the-asker rule was
    never the thing under test.
    """
    log, d = _human_world(tmp_path)
    d.escalate(escalation_id="e1", task_id="t1", question="promote?",
               raised_by="alice", options=("yes", "no"))
    log.append(actor="alice", action=ACT_ESCALATION_ANSWER, target="t1",
               payload={"escalation_id": "e1", "state": "ANSWERED",
                        "answer": "yes", "answered_by": "alice",
                        "reason": "answering myself"})
    with pytest.raises(EscalationError, match="may not also answer"):
        AgentDirectory(log).load()


def test_a_third_party_cannot_withdraw_an_escalation_on_replay(tmp_path):
    """A35, isolated by appending directly.

    Withdrawal is the asker saying they no longer need the decision. A third
    party doing it makes a question a human was going to answer simply
    disappear, and no answer is ever recorded.
    """
    log, d = _human_world(tmp_path)
    d.escalate(escalation_id="e1", task_id="t1", question="promote?",
               raised_by="bot", options=("yes", "no"))
    log.append(actor="alice", action=ACT_ESCALATION_ANSWER, target="t1",
               payload={"escalation_id": "e1", "state": "WITHDRAWN",
                        "reason": "making it go away"})
    with pytest.raises(EscalationError, match="may not withdraw"):
        AgentDirectory(log).load()


def test_a_non_human_that_is_not_the_asker_still_cannot_answer(tmp_path):
    """A9, isolated. My first attempt at this masked it.

    That test had ONE actor answering -- an agent which was also the asker --
    so the not-the-asker rule refused it and the HUMAN-principal rule was
    never the thing under test. Here a DIFFERENT agent answers, so only the
    kind check can refuse: holding a role does not change what kind of thing
    is deciding.
    """
    log, d = _human_world(tmp_path)
    d.register(identity(agent_id="bot2", instance_id="bot2",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.REVIEWER}), by="system")
    d.escalate(escalation_id="e1", task_id="t1", question="promote?",
               raised_by="bot", options=("yes", "no"))
    before = len(list(log.read()))

    with pytest.raises(EscalationError, match="^'bot2' is a AGENT principal"):
        d.answer(escalation_id="e1", answered_by="bot2", answer="yes",
                 reason="I hold REVIEWER")
    assert len(list(log.read())) == before, (
        "the refusal happened only after the record was appended")


def test_a_human_asker_cannot_answer_through_the_write_path(tmp_path):
    """A11, isolated. The asker is HUMAN, so the kind check cannot refuse.

    The replay-side twin of this appends the record directly; this one goes
    through answer(), so it provokes the write-path rule specifically.
    """
    log, d = _human_world(tmp_path)
    d.escalate(escalation_id="e1", task_id="t1", question="promote?",
               raised_by="alice", options=("yes", "no"))
    before = len(list(log.read()))

    with pytest.raises(EscalationError, match="may not also answer"):
        d.answer(escalation_id="e1", answered_by="alice", answer="yes",
                 reason="answering myself")
    assert len(list(log.read())) == before


# --- the registrar is the log's to name, not the record's -------------------
#
# register() refuses to let a non-human register a HUMAN, and its own comment
# says why: "one step from answering its own escalations". That refusal lived
# on the write path ALONE, so it was advice. The full chain worked end to end:
# append a forged agent.register naming kind=HUMAN, replay accepts it with
# registered_by='', and the invented principal then answers an escalation --
# satisfying both halves of the human gate (is a HUMAN, is not the asker)
# with a confederate the attacker minted for the purpose.

def _forged_human(d, *, by, iid="ghost-human"):
    ghost = identity(agent_id="a-human-i-invented", instance_id=iid,
                     kind=PrincipalKind.HUMAN, roles={AgentRole.REVIEWER})
    d.log.append(actor=by, action=ACT_AGENT_REGISTER, target=iid,
                 payload={"identity": ghost.to_record()})


def test_the_write_path_refuses_an_agent_registering_a_human(dir_):
    """Stated first, so the test below is visibly the SAME record arriving
    by another route."""
    with pytest.raises(IdentityError, match="may not register a HUMAN"):
        dir_.register(identity(agent_id="ghost", instance_id="g1",
                               kind=PrincipalKind.HUMAN,
                               roles={AgentRole.REVIEWER}), by="p1")


def test_and_replay_refuses_the_same_record(dir_, tmp_path):
    _forged_human(dir_, by="p1")
    with pytest.raises(IdentityError, match="may not register a HUMAN"):
        AgentDirectory(EventLog(tmp_path / "log.jsonl")).load()


def test_a_minted_human_cannot_answer_an_escalation(dir_, tmp_path):
    """THE CHAIN, end to end. This is what the gap actually bought.

    Asserted as the OUTCOME rather than as the refusal, because the refusal
    is only interesting if it stops this.
    """
    dir_.escalate(escalation_id="esc-1", task_id="t1",
                  question="may this be promoted?", raised_by="p1",
                  options=("yes", "no"))
    _forged_human(dir_, by="p1")
    with pytest.raises(IdentityError, match="may not register a HUMAN"):
        AgentDirectory(EventLog(tmp_path / "log.jsonl")).load()
    # The escalation is still open in the only reader that will load at all.
    assert dir_.escalation("esc-1").state is EscalationState.OPEN


def test_a_human_may_still_register_another_human(dir_):
    """The guard must refuse the forgery, not the operation.

    A check that also broke the legitimate path would be removed rather than
    fixed, and then it would be protecting nothing.
    """
    _human(dir_, iid="h1", by=BOOTSTRAP)
    second = dir_.register(identity(agent_id="owner2", instance_id="h2",
                                    kind=PrincipalKind.HUMAN,
                                    roles={AgentRole.REVIEWER}), by="h1")
    assert second.kind is PrincipalKind.HUMAN
    assert second.registered_by == "h1"


def test_a_registration_may_not_name_a_registrar_it_did_not_have(dir_,
                                                                 tmp_path):
    """registered_by is derived from the actor, and a disagreeing claim is
    itself the finding -- the same rule as the executor and the lease."""
    _human(dir_, iid="h1", by=BOOTSTRAP)
    ident = identity(agent_id="x", instance_id="x9",
                     kind=PrincipalKind.AGENT, roles={AgentRole.EXECUTOR})
    rec = ident.to_record()
    rec["registered_by"] = "h1"           # a human that did not do this
    dir_.log.append(actor="p1", action=ACT_AGENT_REGISTER, target="x9",
                    payload={"identity": rec})
    with pytest.raises(IdentityError, match="but it was appended by"):
        AgentDirectory(EventLog(tmp_path / "log.jsonl")).load()


# --- a claim is attributed to whoever recorded it ---------------------------

def test_replay_refuses_a_claim_attributed_to_someone_else(dir_, tmp_path):
    """claim() calls require(by_instance, role); the replay did neither.

    Claims are what conflict detection compares, so a claim attributable to
    anyone is a way to manufacture -- or suppress -- a disagreement between
    two supposedly independent parties.
    """
    dir_.log.append(actor="p1", action=ACT_CLAIM, target="t1",
                    payload={"claim_id": "c1", "task_id": "t1",
                             "subject": "answer", "value_digest": "a" * 64,
                             "by_instance": "v1", "role": "VERIFIER"})
    with pytest.raises(ConflictError, match="was appended by"):
        AgentDirectory(EventLog(tmp_path / "log.jsonl")).load()


def test_replay_refuses_a_claim_in_a_role_the_instance_does_not_hold(
        dir_, tmp_path):
    dir_.log.append(actor="p1", action=ACT_CLAIM, target="t1",
                    payload={"claim_id": "c1", "task_id": "t1",
                             "subject": "answer", "value_digest": "a" * 64,
                             "by_instance": "p1", "role": "VERIFIER"})
    with pytest.raises(IdentityError, match="may not act as VERIFIER"):
        AgentDirectory(EventLog(tmp_path / "log.jsonl")).load()


def test_an_honest_claim_still_replays(dir_, tmp_path):
    dir_.claim(claim_id="c1", task_id="t1", subject="answer",
               value_digest="a" * 64, by_instance="v1",
               role=AgentRole.VERIFIER)
    reloaded = AgentDirectory(EventLog(tmp_path / "log.jsonl")).load()
    (c,) = reloaded.claims_about("t1", "answer")
    assert c.by_instance == "v1" and c.role is AgentRole.VERIFIER


# --- an authority API fails on purpose, or not at all -----------------------

def test_retiring_an_unregistered_instance_is_a_domain_error(dir_, tmp_path):
    """A raw KeyError leaks the projection's internals and skips the domain
    error every other refusal in this module raises."""
    dir_.log.append(actor="system", action=ACT_AGENT_RETIRE, target="nobody",
                    payload={"instance_id": "nobody", "reason": "tidy up"})
    with pytest.raises(IdentityError, match="never registered"):
        AgentDirectory(EventLog(tmp_path / "log.jsonl")).load()


# --- the two survivors, isolated from what masked them ----------------------

def test_a_refused_claim_never_reaches_the_log(dir_):
    """DEFENCE IN DEPTH, ISOLATED.

    claim() calls require() BEFORE appending, and the replay checks the same
    rule after. Adding the replay check made the write-path one survive
    mutation: with require() gone, claim() still raises -- because apply()
    raises -- so an exception-shaped assertion cannot tell the two apart.

    They are not redundant, and the difference is the log. The write path
    refuses before the append; without it the record becomes a permanent,
    hash-chained fact and the directory can never be loaded again. So this
    asserts on the LOG, which is the thing that actually differs.
    """
    before = len(list(dir_.log.read()))
    with pytest.raises(IdentityError, match="may not act as VERIFIER"):
        dir_.claim(claim_id="c1", task_id="t1", subject="answer",
                   value_digest="a" * 64, by_instance="p1",
                   role=AgentRole.VERIFIER)
    assert len(list(dir_.log.read())) == before, (
        "the refused claim was appended anyway; the write-path check now "
        "only refuses AFTER making the record permanent, and every future "
        "load of this directory will refuse the whole history")
    # And the directory still loads, which is what that would have cost.
    AgentDirectory(dir_.log).load()


def test_the_registrar_is_derived_when_the_record_names_nobody(dir_,
                                                               tmp_path):
    """ISOLATES the derivation from the disagreement check beside it.

    Every other test either goes through register() -- which sets
    registered_by before appending, so the payload already agrees -- or is
    refused by the HUMAN rule before the assignment runs. A mutation
    dropping `registered_by=ev.actor` therefore survived all of them.

    A record that names NO registrar is legal (the check is conditional on
    one being claimed), and it is the case where the derivation is the only
    thing that decides the answer.
    """
    ident = identity(agent_id="x", instance_id="x9",
                     kind=PrincipalKind.AGENT, roles={AgentRole.EXECUTOR})
    rec = ident.to_record()
    rec.pop("registered_by", None)
    dir_.log.append(actor="p1", action=ACT_AGENT_REGISTER, target="x9",
                    payload={"identity": rec})
    reloaded = AgentDirectory(EventLog(tmp_path / "log.jsonl")).load()
    assert reloaded.get("x9").registered_by == "p1", (
        "who admitted this principal was left empty rather than taken from "
        "the actor that appended the record")


# ==========================================================================
# ESCALATION DELIVERY
#
# THE GAP THIS CLOSES, stated as it was found:
#
#     "no notification channel -- an open escalation is visible by query,
#      not delivered"
#
# For a thing that blocks work until a person acts, "visible to whoever runs
# the query" means it is not raised, it is filed. The difference matters
# most in exactly the case escalation exists for: nobody is looking.
# ==========================================================================

class _Exploding(Notifier):
    def escalation_raised(self, escalation):
        raise RuntimeError("the pager is on fire")


class _Meddling(Notifier):
    """A sink that tries to do more than deliver."""

    def __init__(self, directory):
        self.directory = directory

    def escalation_raised(self, escalation):
        self.directory.answer(escalation_id=escalation.escalation_id,
                              answered_by="the-sink",
                              answer=escalation.options[0],
                              reason="I decided")


def _dir_with_notifier(tmp_path, notifier):
    log = EventLog(tmp_path / "log.jsonl")
    d = AgentDirectory(log, notifier=notifier).load()
    d.register(identity(agent_id="a1", instance_id="a1-1",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.PROPOSER}), by="system")
    return d


def test_raising_an_escalation_delivers_it(tmp_path):
    sink = RecordingNotifier()
    d = _dir_with_notifier(tmp_path, sink)

    d.escalate(escalation_id="e1", task_id="t1", raised_by="a1-1",
               question="compensate or accept?",
               options=("COMPENSATE", "ACCEPT"))

    assert [e.escalation_id for e in sink.delivered] == ["e1"]
    assert sink.delivered[0].question == "compensate or accept?"


def test_a_sink_that_raises_does_not_cost_the_escalation(tmp_path):
    """Losing the record to save the notification is backwards.

    The escalation is durable before the sink is called, so nothing the sink
    does can undo it. The failure is recorded, because "nobody was told"
    is a question an operator needs answered.
    """
    d = _dir_with_notifier(tmp_path, _Exploding())

    esc = d.escalate(escalation_id="e1", task_id="t1", raised_by="a1-1",
                     question="compensate or accept?",
                     options=("COMPENSATE", "ACCEPT"))

    assert esc.escalation_id == "e1"
    assert d.open_escalations(task_id="t1")[0].escalation_id == "e1"
    assert d.undelivered() == (("e1", repr(RuntimeError(
        "the pager is on fire"))),) or d.undelivered()[0][0] == "e1"
    # And it survives a reload: the log has it, whatever the sink did.
    assert AgentDirectory(d.log).load().open_escalations(task_id="t1")


def test_a_directory_without_a_notifier_still_works(tmp_path):
    """Delivery is a seam, not a requirement. A caller that files only gets
    exactly the old behaviour."""
    d = _dir_with_notifier(tmp_path, None)
    d.escalate(escalation_id="e1", task_id="t1", raised_by="a1-1",
               question="q?", options=("a", "b"))
    assert d.open_escalations(task_id="t1")
    assert d.undelivered() == ()


def test_a_sink_cannot_answer_the_escalation_it_is_handed(tmp_path):
    """A delivery channel that can answer is a channel that can decide.

    The kind check is what stops it: the sink is not a HUMAN principal, and
    an escalation exists precisely because the decision was not the
    software's to make. The attempt is swallowed as a delivery failure, and
    the escalation stays OPEN. The sink is registered, and answers what was
    asked, so that nothing else does: it was neither, and the check could be
    taken out unnoticed here (AUD-211).
    """
    log = EventLog(tmp_path / "log.jsonl")
    d = AgentDirectory(log).load()
    d.notifier = _Meddling(d)
    for name in ("a1-1", "the-sink"):
        d.register(identity(agent_id=name, instance_id=name,
                            kind=PrincipalKind.AGENT,
                            roles={AgentRole.PROPOSER}), by="system")

    esc = d.escalate(escalation_id="e1", task_id="t1", raised_by="a1-1",
                     question="q?", options=("a", "b"))

    assert esc.state is EscalationState.OPEN
    assert d.escalation("e1").state is EscalationState.OPEN
    ((told, why),) = d.undelivered()
    assert told == "e1" and "is a AGENT principal and may not answer" in why
    # Refused before it is written: after, no directory could load this log.
    assert "agent.escalation.answer" not in [ev.action for ev in log.read()]


def test_the_stream_notifier_writes_something_an_operator_can_see(tmp_path):
    import io
    buf = io.StringIO()
    d = _dir_with_notifier(tmp_path, StreamNotifier(buf))
    d.escalate(escalation_id="e1", task_id="t1", raised_by="a1-1",
               question="compensate or accept?",
               options=("COMPENSATE", "ACCEPT"))

    line = buf.getvalue()
    for expected in ("ESCALATION", "e1", "t1", "compensate or accept?",
                     "COMPENSATE", "a1-1"):
        assert expected in line, f"{expected!r} missing from {line!r}"


# --------------------------------------------------------------------------
# The payload names the decider. The header names the writer.
#
# Every forgery test above sets `answered_by` to the same string as the
# event's actor -- they model an attacker who lies about the DECISION while
# filling in the paperwork honestly. Nothing modelled the attacker who
# writes somebody else's name, and that is the one the checks could not see:
# the HUMAN-principal check, the not-the-asker check and the option check
# all interrogate `answered_by`, so naming a real person satisfied all three
# no matter who held the pen.
# --------------------------------------------------------------------------

def _escalation_world(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    d = AgentDirectory(log).load()
    d.register(identity(agent_id="bot", instance_id="bot",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.EXECUTOR}), by="system")
    d.register(identity(agent_id="signer", instance_id="signer",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.REVIEWER}), by="system")
    for who in ("person", "person2"):
        d.register(identity(agent_id=who, instance_id=who,
                            kind=PrincipalKind.HUMAN,
                            roles={AgentRole.REVIEWER}), by=BOOTSTRAP)
    d.escalate(escalation_id="e1", task_id="t1", question="promote?",
               raised_by="bot", options=("yes", "no"))
    return log, d


def test_an_agent_cannot_sign_a_persons_answer(tmp_path):
    """The defect this module exists to prevent, committed by the module.

    An AGENT appends the record and names a registered HUMAN in the
    payload. Every check passes -- 'person' is registered, is HUMAN, is not
    the asker, and 'yes' is among the options -- and the escalation reads as
    answered by a person who never saw it.
    """
    log, _ = _escalation_world(tmp_path)
    log.append(actor="signer", action=ACT_ESCALATION_ANSWER, target="t1",
               payload={"escalation_id": "e1", "state": "ANSWERED",
                        "answer": "yes", "answered_by": "person",
                        "reason": "signed on their behalf"})
    with pytest.raises(EscalationError, match="appended by 'signer'"):
        AgentDirectory(log).load()


def test_a_person_cannot_sign_another_persons_answer(tmp_path):
    """Not only an agent-versus-human boundary.

    Two registered humans are still two principals. A decision recorded
    under the wrong one is a decision the named person can truthfully deny
    making, which is the property the record exists to give them.
    """
    log, _ = _escalation_world(tmp_path)
    log.append(actor="person2", action=ACT_ESCALATION_ANSWER, target="t1",
               payload={"escalation_id": "e1", "state": "ANSWERED",
                        "answer": "yes", "answered_by": "person",
                        "reason": "they told me to say yes"})
    with pytest.raises(EscalationError, match="appended by 'person2'"):
        AgentDirectory(log).load()


def test_an_answer_naming_nobody_is_refused(tmp_path):
    """A missing name must not read as agreement with the header."""
    log, _ = _escalation_world(tmp_path)
    log.append(actor="person", action=ACT_ESCALATION_ANSWER, target="t1",
               payload={"escalation_id": "e1", "state": "ANSWERED",
                        "answer": "yes", "reason": "no name given"})
    with pytest.raises(EscalationError, match="appended by 'person'"):
        AgentDirectory(log).load()


def test_an_honest_answer_still_replays(tmp_path):
    """Anti-vacuity: a rule that refused every answer would pass the above."""
    log, d = _escalation_world(tmp_path)
    d.answer(escalation_id="e1", answered_by="person", answer="yes",
             reason="the tolerance is defensible and I checked it")

    fresh = AgentDirectory(log).load()
    esc = fresh.escalation("e1")
    assert esc.state is EscalationState.ANSWERED
    assert esc.answered_by == "person"
    assert esc.answer == "yes"


def test_the_write_path_cannot_produce_a_record_replay_refuses(tmp_path):
    """The two halves have to agree about what a record may say.

    answer() binds the event's actor to answered_by, so an honest write can
    never build the record the reducer now rejects. Checked rather than
    assumed: a writer that could emit an unreplayable record is the defect
    the scheduler already recorded once.
    """
    log, d = _escalation_world(tmp_path)
    d.answer(escalation_id="e1", answered_by="person", answer="no",
             reason="the tolerance would hide the disagreement")

    (rec,) = [ev for ev in log.read()
              if ev.action == ACT_ESCALATION_ANSWER]
    assert rec.actor == rec.payload["answered_by"] == "person"


# --------------------------------------------------------------------------
# Who may take a principal OUT of the log.
#
# Admission was guarded from the start: an agent that could register a human
# would be one step from answering its own escalations. Removal was guarded
# by nothing, on either path -- and it is the same authority reached from
# the other direction. An agent that can retire humans edits the membership
# of the set the human gate draws from, by subtraction instead of addition.
# --------------------------------------------------------------------------

def test_an_agent_cannot_retire_a_human(tmp_path):
    log, _ = _escalation_world(tmp_path)
    d = AgentDirectory(log).load()
    with pytest.raises(IdentityError, match="may not retire the HUMAN"):
        d.retire("person", by="bot", reason="inconvenient")


def test_replay_refuses_an_agent_retiring_a_human(tmp_path):
    """The write path is not the trust boundary; the log is."""
    log, _ = _escalation_world(tmp_path)
    log.append(actor="bot", action=ACT_AGENT_RETIRE, target="person",
               payload={"instance_id": "person", "reason": "inconvenient"})
    with pytest.raises(IdentityError, match="may not retire the HUMAN"):
        AgentDirectory(log).load()


def test_an_unrelated_agent_cannot_retire_another_agent(tmp_path):
    log, _ = _escalation_world(tmp_path)
    d = AgentDirectory(log).load()
    with pytest.raises(IdentityError, match="may not retire"):
        d.retire("bot", by="signer", reason="not mine to say")


@pytest.mark.parametrize("by, may", [
    ("signer", False), ("person", True), ("bot", True), ("system", True)])
def test_who_may_retire_an_agent_is_said_alike_by_both_readers(tmp_path, by,
                                                               may):
    """Written past the directory: by another agent, by a person, by the
    agent itself and by whoever admitted it."""
    log, _ = _escalation_world(tmp_path)
    log.append(actor=by, action=ACT_AGENT_RETIRE, target="bot",
               payload={"instance_id": "bot", "reason": "gone"})
    noted = rc.reconstruct_subsystems(log).anomalies
    if may:
        AgentDirectory(log).load()
        assert noted == []
        return
    with pytest.raises(IdentityError, match="may not retire"):
        AgentDirectory(log).load()
    assert len(noted) == 1 and "retired by whoever admitted it" in noted[0]


def test_the_registrar_may_retire_what_it_admitted(tmp_path):
    """Anti-vacuity: removal mirrors admission, so admission's actor may."""
    log, _ = _escalation_world(tmp_path)
    d = AgentDirectory(log).load()
    d.retire("bot", by="system", reason="replaced")
    assert AgentDirectory(log).load().get("bot").retired_seq is not None


def test_a_principal_may_stand_down_itself(tmp_path):
    log, _ = _escalation_world(tmp_path)
    d = AgentDirectory(log).load()
    d.retire("bot", by="bot", reason="shutting down")
    assert AgentDirectory(log).load().get("bot").retired_seq is not None


def test_a_human_may_retire_a_human(tmp_path):
    log, _ = _escalation_world(tmp_path)
    d = AgentDirectory(log).load()
    d.retire("person", by="person2", reason="left the project")
    assert AgentDirectory(log).load().get("person").retired_seq is not None


# --------------------------------------------------------------------------
# And retirement has to MEAN the same thing everywhere it is consulted.
#
# require() has always refused a retired instance every role. Two other
# gates did not consult retirement at all, so "retired" meant a principal
# could no longer act -- except to admit new humans and to answer
# escalations, which are the two things it most matters that they cannot do.
# --------------------------------------------------------------------------

def _retired_human(tmp_path):
    log, d = _escalation_world(tmp_path)
    d.retire("person", by=BOOTSTRAP, reason="left the project")
    return log, d


def test_a_retired_human_cannot_admit_a_new_human(tmp_path):
    log, d = _retired_human(tmp_path)
    with pytest.raises(IdentityError, match="may not register a HUMAN"):
        d.register(identity(agent_id="p3", instance_id="p3",
                            kind=PrincipalKind.HUMAN,
                            roles={AgentRole.REVIEWER}), by="person")


def test_a_retired_human_cannot_answer_an_escalation(tmp_path):
    log, d = _retired_human(tmp_path)
    with pytest.raises(EscalationError, match="^'person' was retired after"):
        d.answer(escalation_id="e1", answered_by="person", answer="yes",
                 reason="from beyond retirement")


def test_replay_refuses_an_answer_from_a_retired_human(tmp_path):
    log, d = _retired_human(tmp_path)
    log.append(actor="person", action=ACT_ESCALATION_ANSWER, target="t1",
               payload={"escalation_id": "e1", "state": "ANSWERED",
                        "answer": "yes", "answered_by": "person",
                        "reason": "from beyond retirement"})
    with pytest.raises(EscalationError, match="was retired after seq"):
        AgentDirectory(log).load()


def test_an_ACTIVE_human_still_answers(tmp_path):
    """Anti-vacuity: the retirement check must name a real condition."""
    log, d = _escalation_world(tmp_path)
    d.answer(escalation_id="e1", answered_by="person", answer="yes",
             reason="checked it and it holds")
    assert AgentDirectory(log).load().escalation("e1").answered_by == "person"


# --------------------------------------------------------------------------
# The rest of the actor/payload sweep: raising, sending, and what an id names.
#
# The answer side of an escalation was repaired first. Two siblings carrying
# the same fact were left behind, and both had the same shape: the write path
# binds the actor correctly, so no honest run can produce a mismatch -- which
# is precisely why the REDUCER had to check it. The only records that can
# differ are the ones that did not come through the writer.
# --------------------------------------------------------------------------

def _abh(tmp_path):
    """Two agents and a human, on a fresh log."""
    log = EventLog(tmp_path / "log.jsonl")
    d = AgentDirectory(log).load()
    d.register(identity(agent_id="A", instance_id="A",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.PROPOSER}), by="system")
    d.register(identity(agent_id="B", instance_id="B",
                        kind=PrincipalKind.AGENT,
                        roles={AgentRole.EXECUTOR}), by="system")
    d.register(identity(agent_id="H", instance_id="H",
                        kind=PrincipalKind.HUMAN,
                        roles={AgentRole.REVIEWER}), by=BOOTSTRAP)
    return log, d


def _esc_record(**over):
    rec = {"escalation_id": "e1", "task_id": "t1",
           "question": "widen the tolerance?", "raised_by": "A",
           "state": "OPEN", "options": ["yes", "no"]}
    rec.update(over)
    return rec


# ---- P0-R1: who raised it ------------------------------------------------

@pytest.mark.parametrize("actor,raiser", [
    ("A", "B"),      # one agent attributes it to another
    ("A", "H"),      # an agent attributes it to a person
    ("H", "A"),      # a person attributes it to an agent
])
def test_replay_refuses_an_escalation_raised_in_somebody_elses_name(
        tmp_path, actor, raiser):
    """An escalation is attributed to whoever raised it.

    False attribution is the obvious harm. The subtler one: the raiser may
    not answer their own escalation, so naming a person as the raiser is a
    way to stop that person answering it.
    """
    log, _ = _abh(tmp_path)
    log.append(actor=actor, action=ACT_ESCALATION, target="t1",
               payload={"escalation": _esc_record(raised_by=raiser)})
    with pytest.raises(EscalationError, match=f"appended by {actor!r}"):
        AgentDirectory(log).load()


ALREADY_ANSWERED = {
    "answered by a person who said nothing": dict(
        state="ANSWERED", answer="yes", answered_by="H",
        answer_reason="go ahead", answered_seq=3),
    "in the state alone": dict(state="ANSWERED"),
    "withdrawn": dict(state="WITHDRAWN"),
    "in the answer alone": dict(answer="yes"),
    "in the answerer alone": dict(answered_by="H"),
    "in the reason alone": dict(answer_reason="go ahead"),
    "in the position alone": dict(answered_seq=3),
}


@pytest.mark.parametrize("how", ALREADY_ANSWERED)
def test_replay_refuses_an_escalation_raised_already_answered(tmp_path, how):
    """AUD-201. No arrangement of roles substitutes for a person, and one
    record did: raised in the agent's own name, already ANSWERED, with a
    person named as the answerer. Every check on an answer is in the branch
    that reads one, and none was recorded. Both readers are asked; only the
    second refused it."""
    from agent_substrate.reconstruct import reconstruct_subsystems
    log, _ = _abh(tmp_path)
    log.append(actor="A", action=ACT_ESCALATION, target="t1",
               payload={"escalation": _esc_record(raised_by="A",
                                                  **ALREADY_ANSWERED[how])})
    with pytest.raises(EscalationError,
                       match="raising a question is not answering it"):
        AgentDirectory(log).load()
    found = reconstruct_subsystems(log)
    assert any("not answering it" in a or "already carrying an answer" in a
               for a in found.anomalies), found.anomalies
    assert not found.escalations


@pytest.mark.parametrize("over,actor,why,noted", [
    (dict(raised_by="ghost"), "ghost", "was never registered",
     "this log never registered"),
    (dict(question="  "), "A", "asks nothing", "asks nothing"),
    (dict(question=None), "A", "asks nothing", "asks nothing"),
])
def test_replay_refuses_an_escalation_escalate_would_not_raise(
        tmp_path, over, actor, why, noted):
    """AUD-201. What escalate() refuses of the raiser and the question."""
    from agent_substrate.reconstruct import reconstruct_subsystems
    log, d = _abh(tmp_path)
    log.append(actor=actor, action=ACT_ESCALATION, target="t1",
               payload={"escalation": _esc_record(
                   **{"raised_by": "A", **over})})
    with pytest.raises(EscalationError, match=why):
        AgentDirectory(log).load()
    found = reconstruct_subsystems(log).anomalies
    assert any(noted in a for a in found), found


@pytest.mark.parametrize("over", [
    dict(escalation_id=""), dict(escalation_id=None), dict(escalation_id=7),
    dict(escalation_id=["e1"]), dict(question=7), dict(question=" ")])
def test_escalate_writes_nothing_its_replay_refuses(tmp_path, over):
    """AUD-204. The record would be in the log for good, and no directory
    could load past it."""
    log, d = _abh(tmp_path)
    before = len(log.read())
    with pytest.raises(EscalationError):
        d.escalate(**{"escalation_id": "e1", "task_id": "t1",
                      "question": "widen it?", "raised_by": "A",
                      "options": ("yes", "no"), **over})
    assert len(log.read()) == before
    AgentDirectory(log).load()


@pytest.mark.parametrize("over", [
    dict(claim_id=""), dict(claim_id=None), dict(claim_id=["c1"]),
    dict(subject=7),
    dict(subject=None), dict(value_digest="the answer is 42")])
def test_claim_writes_nothing_its_replay_refuses(tmp_path, over):
    """AUD-204. It wrote a claim with no id, and one about no text, and
    left a history nothing could load."""
    log, d = _abh(tmp_path)
    before = len(log.read())
    with pytest.raises(ConflictError):
        d.claim(**{"claim_id": "c1", "task_id": "t1", "subject": "answer",
                   "value_digest": "a" * 64, "by_instance": "A",
                   "role": AgentRole.PROPOSER, **over})
    assert len(log.read()) == before
    AgentDirectory(log).load()


def test_an_escalation_raised_by_its_own_actor_still_replays(tmp_path):
    """Anti-vacuity: the ordinary path is untouched."""
    log, d = _abh(tmp_path)
    d.escalate(escalation_id="e1", task_id="t1", question="widen it?",
               raised_by="A", options=("yes", "no"))
    fresh = AgentDirectory(log).load()
    assert fresh.escalation("e1").raised_by == "A"


def test_the_escalation_writer_cannot_emit_a_record_replay_refuses(tmp_path):
    """escalate() binds actor=raised_by, so the two halves agree."""
    log, d = _abh(tmp_path)
    d.escalate(escalation_id="e1", task_id="t1", question="q?",
               raised_by="A", options=("yes", "no"))
    (rec,) = [ev for ev in log.read() if ev.action == ACT_ESCALATION]
    assert rec.actor == rec.payload["escalation"]["raised_by"] == "A"


# ---- P0-R2: who sent it --------------------------------------------------

def _msg_record(**over):
    rec = {"message_id": "m1", "sender_instance": "A",
           "recipient_agent": "B", "task_id": "t1", "subject": "original",
           "body_digest": "a" * 64, "in_reply_to": None}
    rec.update(over)
    return rec


@pytest.mark.parametrize("actor,sender", [
    ("A", "B"),      # one agent signs another's message
    ("A", "H"),      # an agent signs a person's message
    ("H", "A"),      # a person signs an agent's message
])
def test_replay_refuses_a_message_sent_in_somebody_elses_name(
        tmp_path, actor, sender):
    log, _ = _abh(tmp_path)
    log.append(actor=actor, action=ACT_MESSAGE, target="B",
               payload={"message": _msg_record(sender_instance=sender)})
    with pytest.raises(MessageError, match=f"appended by {actor!r}"):
        AgentDirectory(log).load()


def test_an_honest_message_still_replays(tmp_path):
    """Anti-vacuity for the sender rule."""
    log, d = _abh(tmp_path)
    d.send(message_id="m1", sender_instance="A", recipient_agent="B",
           task_id="t1", subject="s", body_digest="a" * 64)
    fresh = AgentDirectory(log).load()
    (msg,) = [m for m in fresh._messages.values()]
    assert msg.sender_instance == "A"


# ---- P0-R3: what a message_id NAMES -------------------------------------

@pytest.mark.parametrize("field,value", [
    ("recipient_agent", "H"),
    ("task_id", "t9"),
    ("subject", "rewritten"),
    ("body_digest", "b" * 64),
    ("in_reply_to", "m0"),
])
def test_a_redelivery_may_not_change_any_dimension_the_id_names(
        tmp_path, field, value):
    """One field at a time, so each invariant is independently established.

    The reducer compared body_digest alone. A redelivery could keep the bytes
    and change who it was for, which task it belonged to, what it was about,
    or what it replied to -- and the divergent record was then DISCARDED as a
    duplicate, so two records claimed one identity with different semantics
    and nothing said so.
    """
    log, _ = _abh(tmp_path)
    log.append(actor="A", action=ACT_MESSAGE, target="B",
               payload={"message": _msg_record()})
    log.append(actor="A", action=ACT_MESSAGE, target="B",
               payload={"message": _msg_record(**{field: value})})
    with pytest.raises(MessageError, match=f"{field} was"):
        AgentDirectory(log).load()


def test_a_redelivery_differing_in_several_dimensions_is_refused(tmp_path):
    log, _ = _abh(tmp_path)
    log.append(actor="A", action=ACT_MESSAGE, target="B",
               payload={"message": _msg_record()})
    log.append(actor="A", action=ACT_MESSAGE, target="B",
               payload={"message": _msg_record(
                   recipient_agent="H", task_id="t9", subject="rewritten")})
    with pytest.raises(MessageError, match="was already sent"):
        AgentDirectory(log).load()


def test_an_exact_redelivery_is_still_an_idempotent_no_op(tmp_path):
    """Anti-vacuity: a retrying sender must not be punished for retrying."""
    log, _ = _abh(tmp_path)
    for _ in range(3):
        log.append(actor="A", action=ACT_MESSAGE, target="B",
                   payload={"message": _msg_record()})
    fresh = AgentDirectory(log).load()
    assert len(fresh._messages) == 1
    assert fresh._messages["m1"].subject == "original"


def test_the_write_path_refuses_the_same_partial_resend(tmp_path):
    """send() compared only the body too. Both paths, one rule."""
    log, d = _abh(tmp_path)
    d.send(message_id="m1", sender_instance="A", recipient_agent="B",
           task_id="t1", subject="original", body_digest="a" * 64)
    with pytest.raises(MessageError, match="recipient_agent was"):
        d.send(message_id="m1", sender_instance="A", recipient_agent="H",
               task_id="t1", subject="original", body_digest="a" * 64)


def test_an_identical_resend_through_the_writer_returns_the_first(tmp_path):
    log, d = _abh(tmp_path)
    first = d.send(message_id="m1", sender_instance="A", recipient_agent="B",
                   task_id="t1", subject="original", body_digest="a" * 64)
    again = d.send(message_id="m1", sender_instance="A", recipient_agent="B",
                   task_id="t1", subject="original", body_digest="a" * 64)
    assert again == first


def test_every_immutable_dimension_is_a_real_message_field(tmp_path):
    """The named list cannot drift away from the record it describes.

    A dimension named here and absent from Message would compare None to
    None forever -- a check that passes because it is looking at nothing.
    """
    from agent_substrate.agents import MESSAGE_IMMUTABLE, Message
    fields = set(Message.__dataclass_fields__)
    assert set(MESSAGE_IMMUTABLE) <= fields, (
        f"MESSAGE_IMMUTABLE names {set(MESSAGE_IMMUTABLE) - fields}, which "
        "Message does not have")
    # And the mutable ones are deliberately absent.
    assert "sent_seq" not in MESSAGE_IMMUTABLE
    assert "delivered_to" not in MESSAGE_IMMUTABLE


# ---- who has left (AUD-268) ------------------------------------------------
def _led(home):
    """A person, a lead that person admitted, what the lead admitted, and a
    question of the lead's that waits for the person."""
    log = EventLog(home / "log.jsonl")
    d = AgentDirectory(log).load()
    _human(d)
    for iid, by in (("lead", "h1"), ("worker", "lead")):
        d.register(identity(agent_id=iid, instance_id=iid,
                            kind=PrincipalKind.AGENT,
                            roles={AgentRole.PROPOSER}), by=by)
    d.escalate(escalation_id="e1", task_id="t1", question="go on?",
               raised_by="lead", options=("yes", "no"))
    return log, d


ACTS = {
    "sends a message": lambda d: d.send(
        message_id="m1", sender_instance="lead", recipient_agent="worker",
        task_id="t1", subject="s", body_digest=BODY),
    "asks a person": lambda d: d.escalate(
        escalation_id="e2", task_id="t1", question="and now?",
        raised_by="lead", options=("yes", "no")),
    "withdraws its question": lambda d: d.withdraw(
        escalation_id="e1", by="lead", reason="never mind"),
    "admits an agent": lambda d: d.register(
        identity(agent_id="w2", instance_id="w2", kind=PrincipalKind.AGENT,
                 roles={AgentRole.PROPOSER}), by="lead"),
    "retires whom it admitted": lambda d: d.retire(
        "worker", by="lead", reason="replaced"),
    "claims": lambda d: d.claim(
        claim_id="c1", task_id="t1", subject="result", value_digest=VALUE_A,
        by_instance="lead", role=AgentRole.PROPOSER),
    "leaves again": lambda d: d.retire("lead", by="lead", reason="again"),
    "is retired again by a person": lambda d: d.retire(
        "lead", by="h1", reason="again"),
    "is retired again from outside": lambda d: d.retire(
        "lead", by=BOOTSTRAP, reason="again"),
}


@pytest.mark.parametrize("what", ACTS)
def test_a_party_that_has_left_does_nothing_more(tmp_path, what):
    """Retirement refused a party every role, and nothing else. Each act is
    taken from the lead while it is here, by both readers, and from nobody
    once it has left: not by the gate, and not as a record that never went
    through it. It leaves once: a second retirement moved the first, and it
    had been here for the time between the two."""
    (tmp_path / "here").mkdir()
    (tmp_path / "gone").mkdir()
    log, d = _led(tmp_path / "here")
    ACTS[what](d)
    last = list(log.read())[-1]
    AgentDirectory(EventLog(log.path)).load()
    assert rc.reconstruct_subsystems(EventLog(log.path)).anomalies == []

    log, d = _led(tmp_path / "gone")
    d.retire("lead", by="h1", reason="left the project")
    left = d.get("lead").retired_seq
    before = rc.reconstruct_subsystems(EventLog(log.path))
    with pytest.raises(IdentityError, match="was retired after|left at seq"):
        ACTS[what](d)
    assert len(list(log.read())) == left + 1, "it was written"
    log.append(actor=last.actor, action=last.action, target=last.target,
               payload=last.payload)
    with pytest.raises(IdentityError, match="was retired after|left at seq"):
        AgentDirectory(EventLog(log.path)).load()
    after = rc.reconstruct_subsystems(EventLog(log.path))
    assert len(after.anomalies) == 1 and re.search(
        "left at seq|retired after seq", after.anomalies[0]), after.anomalies
    assert after.agents["lead"]["retired_seq"] == left
    for held in ("agents", "messages", "escalations", "claims"):
        assert getattr(after, held) == getattr(before, held), held


def test_nobody_unregistered_sends_a_message_in_either_reader(tmp_path):
    """send() asks the directory for the sender. A record that never went
    through it was folded from a name that nobody had registered."""
    log, d = _led(tmp_path)
    ACTS["sends a message"](d)
    sent = list(log.read())[-1].payload["message"]
    log.append(actor="ghost", action=ACT_MESSAGE, target="worker", payload={
        "message": {**sent, "message_id": "m2", "sender_instance": "ghost"}})
    with pytest.raises(IdentityError, match="'ghost' is not registered"):
        AgentDirectory(EventLog(log.path)).load()
    s = rc.reconstruct_subsystems(EventLog(log.path))
    assert list(s.messages) == ["m1"]
    assert any("'ghost' is not a registered principal" in a
               for a in s.anomalies), s.anomalies


def test_a_party_that_has_left_takes_no_second_role(dir_):
    """check_separation answered for a role that the gate refuses."""
    ask = functools.partial(check_separation, dir_, instance_id="v1",
                            taking=AgentRole.VERIFIER, already={})
    assert ask().allowed
    dir_.retire("v1", by="system", reason="replaced")
    assert not ask().allowed and "was retired after" in ask().reason
