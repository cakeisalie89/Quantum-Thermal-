"""Who may mint a capability, and what a delegation may not widen.

THE GAP THESE TESTS CLOSE, stated as it was found:

    "no ISSUER authority: any actor that can write the log can mint a grant.
     issuer_of() records who did, and is deliberately not consulted by
     check() -- attribution, not authorization"
    "no delegation or attenuation"

Attribution answers "who did this". Authorization answers "who may". The
ledger had the first and refused the second, so an actor with log-append
access could grant itself anything and the only trace was its own name beside
the grant it wrote.

Written adversarially: nearly every test here is an attempt to obtain
authority through a route other than being given it.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = str(Path(__file__).resolve().parent.parent)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from agent_substrate.canonical import CanonicalizationError  # noqa: E402
from agent_substrate.capability import (  # noqa: E402
    ACT_ISSUE, ACT_REVOKE, ACT_ROOT, MAX_DELEGATION_DEPTH, Action,
    BadDelegation, CapabilityDenied, CapabilityError, CapabilityExpired,
    CapabilityLedger, CapabilityRevoked, CapabilitySet, CapabilityUnknown,
    NotTheIssuer, Request, issue,
)
from agent_substrate.events import (  # noqa: E402
    EventLog, MalformedEvent,
)
from agent_substrate.reconstruct import (  # noqa: E402
    _sub_attenuates, _sub_covers, reconstruct_subsystems,
)

SCOPE = ("verification/stage10",)


def _ledger(tmp_path):
    log = EventLog(tmp_path / "caps.jsonl")
    return log, CapabilityLedger(log).load()


def _cap(cap_id="c1", subject="agent-1", scope=SCOPE, **kw):
    base = dict(capability_id=cap_id, subject=subject, action=Action.READ_PATHS,
                task_id="t1", scope=scope, issued_seq=1)
    base.update(kw)
    return issue(**base)


# --------------------------------------------------------------------------
# The root issuer
# --------------------------------------------------------------------------

def test_a_second_root_is_refused_by_both_readers(tmp_path):
    """Written past the ledger: a log with two roots has none."""
    log, ledger = _ledger(tmp_path)
    ledger.issue(_cap(), actor="root")
    assert reconstruct_subsystems(log).root_issuer == "root"
    log.append(actor="mallory", action="capability.root", target="mallory",
               payload={"issuer": "mallory"})
    with pytest.raises(CapabilityError, match="root"):
        CapabilityLedger(EventLog(log.path)).load()
    found = reconstruct_subsystems(log)
    assert found.root_issuer == "root"
    assert len(found.anomalies) == 1 and "two roots" in found.anomalies[0], \
        found.anomalies


def test_the_first_mint_establishes_a_root_and_records_it(tmp_path):
    """A root that is not in the log is a root nobody can check."""
    log, led = _ledger(tmp_path)
    assert led.root_issuer() is None
    led.issue(_cap(), actor="control-plane")

    assert led.root_issuer() == "control-plane"
    assert [ev.action for ev in log.read()] == [ACT_ROOT, ACT_ISSUE]


def test_a_second_actor_cannot_mint_after_the_root_exists(tmp_path):
    """THE defect. An actor that can append could previously grant itself."""
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")

    with pytest.raises(NotTheIssuer) as exc:
        led.issue(_cap(cap_id="c2", subject="attacker"), actor="attacker")
    assert "root issuer" in str(exc.value)
    assert led.issued_ids() == ("c1",)


def test_a_refused_mint_never_reaches_the_log(tmp_path):
    """AUD-014. The refusal above came from the fold that follows the
    append, so the attacker's record was already durable. The writer
    raised, and every later load of the log refused the whole history: one
    call locked every governed runner out of its own grants. Decided before
    the record exists, the log is as it was."""
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    before = (tmp_path / "caps.jsonl").read_bytes()
    with pytest.raises(NotTheIssuer):
        led.issue(_cap(cap_id="c2", subject="attacker"), actor="attacker")
    with pytest.raises(NotTheIssuer):
        # a delegation of a grant the actor does not hold, past delegate()'s
        # own check: the same mint
        led.issue(_cap(cap_id="c3", subject="attacker", parent_id="c1"),
                  actor="attacker")
    assert (tmp_path / "caps.jsonl").read_bytes() == before
    assert CapabilityLedger(EventLog(tmp_path / "caps.jsonl")).load(
        ).issued_ids() == ("c1",)
    # the control: the root still mints, and the holder still delegates
    led.issue(_cap(cap_id="c4"), actor="control-plane")
    led.delegate(_cap(cap_id="c5", subject="agent-2"), parent_id="c1",
                 actor="agent-1")
    assert CapabilityLedger(EventLog(tmp_path / "caps.jsonl")).load(
        ).issued_ids() == ("c1", "c4", "c5")


@pytest.mark.parametrize("asked, digits, says", [
    (dict(expires_after_seq=2), None, "before it was issued"),
    (dict(parent_id="c0"), None, "nothing has been granted"),
    (dict(scope=("x" * 4_300_000,)), None, "above the"),
    ({}, 5000, "not canonically serializable")])
def test_a_refused_first_grant_leaves_no_root(tmp_path, asked, digits, says):
    """AUD-225. The root went in before the first grant was judged, so a
    first request that was refused, for having expired before it could be
    granted, for a parent nobody had granted, or because the log takes no
    such record, still made its asker the only actor who may mint on this
    log. Nothing is written, and whoever asks for a grant that stands is
    the root."""
    log, led = _ledger(tmp_path)
    for i in range(3):              # somebody else's records come first
        log.append(actor="system", action="policy.decision", target=f"n{i}",
                   payload={"decision": {"allowed": True}, "request": {},
                            "policy_id": "x"})
    before = log.path.read_bytes()
    with pytest.raises((CapabilityError, MalformedEvent,
                        CanonicalizationError), match=says):
        led.issue(_cap(**asked), actor="mallory",
                  lifetime_seqs=None if digits is None else 10 ** digits)
    assert log.path.read_bytes() == before
    assert led.root_issuer() is None
    led.issue(_cap(), actor="control-plane")
    assert led.root_issuer() == "control-plane"
    assert CapabilityLedger(EventLog(log.path)).load().issued_ids() == (
        "c1",)


def test_a_root_with_no_name_is_refused_and_not_written(tmp_path):
    """AUD-229. The root record names its issuer, and one that names nobody
    is refused by every reader that folds it. Asked for with no actor, it
    was written first and refused after: from then on nobody could load the
    log's grants, or record another."""
    log, led = _ledger(tmp_path)
    log.append(actor="system", action="policy.decision", target="n",
               payload={"decision": {"allowed": True}, "request": {},
                        "policy_id": "x"})
    before = log.path.read_bytes()
    for ask in (lambda: led.issue(_cap(), actor=""),
                lambda: led.anoint(actor="")):
        with pytest.raises(CapabilityError, match="names no issuer"):
            ask()
    assert log.path.read_bytes() == before
    led.issue(_cap(), actor="control-plane")
    assert CapabilityLedger(EventLog(log.path)).load().root_issuer() == (
        "control-plane")


def test_a_forged_grant_appended_directly_fails_at_load(tmp_path):
    """Not merely refused by the writer: refused by every READER.

    Going through the ledger's ``issue`` is the honest path, so an attacker
    does not use it. The check has to live in the projection, or it only
    stops people who were not attacking.
    """
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")

    forged = _cap(cap_id="c-forged", subject="attacker",
                  issued_seq=log.verify().head_seq + 1)
    log.append(actor="attacker", action=ACT_ISSUE, target="t1",
               payload={"task_id": "t1", **forged.body()})

    with pytest.raises(NotTheIssuer) as exc:
        CapabilityLedger(log).load()
    assert "c-forged" in str(exc.value)


def test_the_second_reader_reaches_the_same_verdict_without_the_ledger(
        tmp_path):
    """Independently. reconstruct.py may not import capability.py at all."""
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    forged = _cap(cap_id="c-forged", subject="attacker",
                  issued_seq=log.verify().head_seq + 1)
    log.append(actor="attacker", action=ACT_ISSUE, target="t1",
               payload={"task_id": "t1", **forged.body()})

    recon = reconstruct_subsystems(log)
    assert recon.root_issuer == "control-plane"
    assert "c-forged" not in recon.capabilities
    assert any("attacker" in a and "root issuer" in a
               for a in recon.anomalies), recon.anomalies


def test_anointing_a_third_party_is_refused(tmp_path):
    """The root is whoever establishes it, not whoever is nominated.

    Otherwise the first writer's real power is to hand minting authority to
    anybody, which is the same authority with one more step in front of it.
    """
    log, _led = _ledger(tmp_path)
    log.append(actor="alice", action=ACT_ROOT, target="mallory",
               payload={"issuer": "mallory"})
    with pytest.raises(NotTheIssuer) as exc:
        CapabilityLedger(log).load()
    assert "mallory" in str(exc.value)
    found = reconstruct_subsystems(log)
    assert found.root_issuer is None
    assert len(found.anomalies) == 1 and \
        "'alice' anoints 'mallory' as root issuer" in found.anomalies[0]


def test_two_roots_are_refused(tmp_path):
    log, led = _ledger(tmp_path)
    led.anoint(actor="control-plane")
    with pytest.raises(NotTheIssuer):
        led.anoint(actor="somebody-else")
    log.append(actor="somebody-else", action=ACT_ROOT, target="somebody-else",
               payload={"issuer": "somebody-else"})
    with pytest.raises(NotTheIssuer) as exc:
        CapabilityLedger(log).load()
    assert "already" in str(exc.value)


def test_anointing_the_same_actor_twice_is_not_a_failure(tmp_path):
    """A bootstrap that runs twice is a bootstrap that ran twice."""
    _log, led = _ledger(tmp_path)
    assert led.anoint(actor="control-plane") == "control-plane"
    assert led.anoint(actor="control-plane") == "control-plane"


def test_a_grant_minted_with_no_root_at_all_is_refused_at_load(tmp_path):
    """A hand-written log that skips the root does not get a free pass."""
    log = EventLog(tmp_path / "caps.jsonl")
    cap = _cap(issued_seq=0)
    log.append(actor="attacker", action=ACT_ISSUE, target="t1",
               payload={"task_id": "t1", **cap.body()})
    with pytest.raises(NotTheIssuer) as exc:
        CapabilityLedger(log).load()
    # The DISTINCTIVE phrase, not the shared one. Both this guard and the
    # wrong-actor fallback below it say "root issuer", so asserting that
    # substring let a mutation remove this guard entirely and still pass:
    # the fallback fired, with a different reason, and the test could not
    # tell. A sibling guard reaching the same verdict is not this guard
    # working.
    assert "nothing established a root" in str(exc.value)


# --------------------------------------------------------------------------
# Delegation: the holder passes on part of what it has
# --------------------------------------------------------------------------

def test_a_holder_may_delegate_something_narrower(tmp_path):
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")

    child = led.delegate(
        _cap(cap_id="c2", subject="helper",
             scope=("verification/stage10/sub",)),
        parent_id="c1", actor="agent-1")

    assert child.parent_id == "c1"
    caps = led.in_force()
    caps.check("c2", Request(actor="helper", action=Action.READ_PATHS,
                             task_id="t1",
                             paths=("verification/stage10/sub/x.json",)))


def test_a_delegation_cannot_widen_the_scope(tmp_path):
    log, led = _ledger(tmp_path)
    led.issue(_cap(scope=("verification/stage10/sub",)), actor="control-plane")

    with pytest.raises(BadDelegation) as exc:
        led.delegate(_cap(cap_id="c2", subject="helper", scope=SCOPE),
                     parent_id="c1", actor="agent-1")
    assert "does not" in str(exc.value) or "outside" in str(exc.value)


def test_a_delegation_cannot_outlive_its_parent(tmp_path):
    log, led = _ledger(tmp_path)
    led.issue(_cap(expires_after_seq=40), actor="control-plane")

    with pytest.raises(BadDelegation) as exc:
        led.delegate(_cap(cap_id="c2", subject="helper",
                          expires_after_seq=99),
                     parent_id="c1", actor="agent-1")
    assert "outlive" in str(exc.value)


def test_a_delegation_that_never_expires_under_a_parent_that_does(tmp_path):
    """NEVER_EXPIRES is not "later than 40"; it is "no end at all"."""
    log, led = _ledger(tmp_path)
    led.issue(_cap(expires_after_seq=40), actor="control-plane")
    with pytest.raises(BadDelegation):
        led.delegate(_cap(cap_id="c2", subject="helper"),
                     parent_id="c1", actor="agent-1")


@pytest.mark.parametrize("parent, child, says, noted", [
    ({}, {"action": Action.WRITE_PATHS}, "attenuates authority",
     "delegation grants 'WRITE_PATHS'"),
    ({}, {"task_id": "t2"}, "is for task 't2'", "is for task 't2'"),
    ({"action": Action.EXECUTE_TOOL, "tool_id": "read_file"},
     {"action": Action.EXECUTE_TOOL, "tool_id": "write_file"},
     "names tool 'write_file'", "names tool 'write_file'"),
    ({"expires_after_seq": 40}, {}, "outlives its parent",
     "cannot outlive its source"),
    ({"expires_after_seq": 40}, {"expires_after_seq": 41},
     "outlives its parent", "cannot outlive its source"),
    ({}, {"scope": ("docs", "src/a")}, r"covers ..docs..",
     "covers ['docs'], outside its parent's scope"),
], ids=["another action", "another task", "another tool", "no end",
        "later end", "another place"])
def test_a_forged_child_wider_than_its_parent_is_refused_by_both_readers(
        tmp_path, parent, child, says, noted):
    """Written around the ledger, by the holder of the grant it names: a
    grant wider than its parent in any one way is read by neither."""
    log, led = _ledger(tmp_path)
    led.issue(_cap(scope=("src",), **parent), actor="control-plane")
    made = _cap(cap_id="c2", subject="attacker", parent_id="c1",
                issued_seq=log.verify().head_seq + 1,
                **{"scope": ("src",), **child})
    log.append(actor="agent-1", action=ACT_ISSUE, target=made.task_id,
               payload=made.body())
    with pytest.raises(BadDelegation, match=says):
        CapabilityLedger(EventLog(log.path)).load()
    sub = reconstruct_subsystems(log)
    assert list(sub.capabilities) == ["c1"], sub.anomalies
    assert len(sub.anomalies) == 1 and noted in sub.anomalies[0], (
        sub.anomalies)


@pytest.mark.parametrize("parent, child", [
    ({}, {}), ({}, {"scope": ("src/a", "src/b/c")}),
    ({}, {"expires_after_seq": 9}),
    ({"action": Action.EXECUTE_TOOL, "tool_id": "read_file",
      "expires_after_seq": 40},
     {"action": Action.EXECUTE_TOOL, "tool_id": "read_file",
      "expires_after_seq": 40}),
], ids=["the same", "narrower", "ending", "the same end"])
def test_a_child_no_wider_than_its_parent_is_read_by_both_readers(
        tmp_path, parent, child):
    """CONTROL."""
    log, led = _ledger(tmp_path)
    led.issue(_cap(scope=("src",), **parent), actor="control-plane")
    made = _cap(cap_id="c2", subject="helper", parent_id="c1",
                issued_seq=log.verify().head_seq + 1,
                **{"scope": ("src",), **child})
    log.append(actor="agent-1", action=ACT_ISSUE, target="t1",
               payload={"task_id": "t1", **made.body()})
    CapabilityLedger(EventLog(log.path)).load()
    sub = reconstruct_subsystems(log)
    assert sorted(sub.capabilities) == ["c1", "c2"] and not sub.anomalies


@pytest.mark.parametrize("path, covered", [
    ("src/a", True), ("src", True), ("src/a/./b", True),
    ("srcs/a", False), ("src/../etc/passwd", False),
    ("src/a/../../etc", False), ("src/a/..", False), ("../src/a", False),
    ("/src/a", False), ("", False),
])
def test_what_a_scope_covers_is_said_alike_by_both_readers(path, covered):
    """A path that climbs is covered by nothing, wherever it would end."""
    cap = _cap(scope=("src",))
    assert cap.covers_path(path) is covered
    assert _sub_covers(["src"], path) is covered
    held = CapabilitySet(issued={"c1": cap}, at_seq=1)
    ask = Request(actor="agent-1", action=Action.READ_PATHS, task_id="t1",
                  paths=(path,))
    if covered:
        assert held.check("c1", ask) is cap
    else:
        with pytest.raises(CapabilityDenied, match="does not cover"):
            held.check("c1", ask)


def test_a_grant_is_delegated_by_its_holder_for_both_readers(tmp_path):
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    made = _cap(cap_id="c2", subject="attacker", parent_id="c1",
                issued_seq=log.verify().head_seq + 1)
    log.append(actor="attacker", action=ACT_ISSUE, target="t1",
               payload={"task_id": "t1", **made.body()})
    with pytest.raises(NotTheIssuer, match="'attacker' delegated"):
        CapabilityLedger(EventLog(log.path)).load()
    sub = reconstruct_subsystems(log)
    assert list(sub.capabilities) == ["c1"], sub.capabilities
    assert len(sub.anomalies) == 1 and (
        "delegating a grant you do not hold" in sub.anomalies[0])


def test_a_grant_does_not_derive_from_one_that_did_not_exist_yet():
    """The log gives a grant its position, and the rule is of any two."""
    parent, child = _cap(issued_seq=5), _cap(cap_id="c2", issued_seq=5)
    assert child.attenuation_of(parent) == ""
    early = _cap(cap_id="c2", issued_seq=4)
    assert "did not exist yet" in early.attenuation_of(parent)
    assert _sub_attenuates(child.body(), parent.body()) == ""
    assert "before its parent" in _sub_attenuates(early.body(),
                                                  parent.body())


def test_a_delegation_cannot_change_the_action(tmp_path):
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    with pytest.raises(BadDelegation) as exc:
        led.delegate(_cap(cap_id="c2", subject="helper",
                          action=Action.WRITE_PATHS),
                     parent_id="c1", actor="agent-1")
    assert "attenuates" in str(exc.value)


def test_a_delegation_cannot_change_the_task(tmp_path):
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    with pytest.raises(BadDelegation) as exc:
        led.delegate(_cap(cap_id="c2", subject="helper", task_id="t2"),
                     parent_id="c1", actor="agent-1")
    assert "task" in str(exc.value)


def test_delegating_a_grant_you_do_not_hold_is_refused(tmp_path):
    """Minting with a chain for cover."""
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    with pytest.raises(NotTheIssuer) as exc:
        led.delegate(_cap(cap_id="c2", subject="attacker"),
                     parent_id="c1", actor="attacker")
    assert "granted to" in str(exc.value)


def test_a_delegation_by_a_non_holder_fails_at_LOAD_too(tmp_path):
    """delegate() is the honest path, so an attacker writes the record.

    The writer-side check gives a caller a useful error. The reader-side one
    is what actually stops anybody, because nothing compels an attacker to
    call the method that refuses them.
    """
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    child = _cap(cap_id="c2", subject="attacker",
                 issued_seq=log.verify().head_seq + 1, parent_id="c1")
    log.append(actor="attacker", action=ACT_ISSUE, target="t1",
               payload={"task_id": "t1", **child.body()})
    with pytest.raises(NotTheIssuer) as exc:
        CapabilityLedger(log).load()
    assert "do not hold" in str(exc.value) or "granted to" in str(exc.value)


def test_a_forged_delegation_fails_at_load_too(tmp_path):
    """The writer path is the honest one; the reader path is the check."""
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    wider = _cap(cap_id="c2", subject="attacker", scope=("verification",),
                 issued_seq=log.verify().head_seq + 1, parent_id="c1")
    log.append(actor="agent-1", action=ACT_ISSUE, target="t1",
               payload={"task_id": "t1", **wider.body()})
    with pytest.raises(BadDelegation) as exc:
        CapabilityLedger(log).load()
    assert "outside" in str(exc.value) or "does not" in str(exc.value)


def test_the_second_readers_scope_test_is_on_components_not_strings(tmp_path):
    """``verification/stage10x`` is not under ``verification/stage10``.

    The widening test below uses a scope that a string prefix test ALSO
    rejects, so it cannot tell the two implementations apart. This one uses
    the sibling directory whose name merely starts the same way, which is the
    only shape where the difference shows.
    """
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    sneaky = _cap(cap_id="c2", subject="attacker",
                  scope=("verification/stage10x",),
                  issued_seq=log.verify().head_seq + 1, parent_id="c1")
    log.append(actor="agent-1", action=ACT_ISSUE, target="t1",
               payload={"task_id": "t1", **sneaky.body()})

    recon = reconstruct_subsystems(log)
    assert "c2" not in recon.capabilities
    assert any("stage10x" in a for a in recon.anomalies), recon.anomalies


def test_the_second_reader_catches_a_widening_delegation_independently(
        tmp_path):
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    wider = _cap(cap_id="c2", subject="attacker", scope=("verification",),
                 issued_seq=log.verify().head_seq + 1, parent_id="c1")
    log.append(actor="agent-1", action=ACT_ISSUE, target="t1",
               payload={"task_id": "t1", **wider.body()})

    recon = reconstruct_subsystems(log)
    assert "c2" not in recon.capabilities
    assert any("outside" in a for a in recon.anomalies), recon.anomalies


# --------------------------------------------------------------------------
# The chain is checked at USE time, not only at mint time
# --------------------------------------------------------------------------

def test_revoking_a_parent_revokes_the_delegation(tmp_path):
    """THE property. Revocation that stopped at one node would leave the
    delegate holding authority its source no longer has."""
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    led.delegate(_cap(cap_id="c2", subject="helper"),
                 parent_id="c1", actor="agent-1")
    req = Request(actor="helper", action=Action.READ_PATHS, task_id="t1",
                  paths=("verification/stage10/x.json",))
    led.in_force().check("c2", req)

    led.revoke("c1", actor="control-plane", reason="the parent is done")

    with pytest.raises(CapabilityRevoked) as exc:
        led.in_force().check("c2", req)
    assert "derives from" in str(exc.value)


def test_an_expired_parent_expires_a_child_that_should_not_exist(tmp_path):
    """Defence in depth, tested where it is actually reachable.

    Attenuation forbids a child outliving its parent, so no HONEST chain
    reaches this arm of the walk -- the child's own window always lapses
    first. A ``CapabilitySet`` a caller assembles is under no such rule, and
    that is exactly the object ``check`` is handed.
    """
    from agent_substrate.capability import CapabilitySet
    parent = _cap(cap_id="p", subject="holder", expires_after_seq=10)
    child = _cap(cap_id="c", subject="helper", parent_id="p",
                 expires_after_seq=99)
    caps = CapabilitySet(issued={"p": parent, "c": child},
                         revoked=frozenset(), at_seq=50)
    with pytest.raises(CapabilityExpired) as exc:
        caps.check("c", Request(actor="helper", action=Action.READ_PATHS,
                                task_id="t1",
                                paths=("verification/stage10/x.json",)))
    assert "derives from" in str(exc.value)


def test_a_delegation_expires_in_its_own_window(tmp_path):
    log, led = _ledger(tmp_path)
    head = log.verify().head_seq
    led.issue(_cap(expires_after_seq=head + 3), actor="control-plane")
    led.delegate(_cap(cap_id="c2", subject="helper",
                      expires_after_seq=head + 3),
                 parent_id="c1", actor="agent-1")
    req = Request(actor="helper", action=Action.READ_PATHS, task_id="t1",
                  paths=("verification/stage10/x.json",))

    # The CHILD's own window is checked first and would raise on its own, so
    # ask at a position where only the parent's window has lapsed... which is
    # impossible by construction, since a child may not outlive its parent.
    # That is the point: the two are checked, and the child's is never later.
    with pytest.raises(CapabilityExpired):
        led.in_force(at_seq=head + 99).check("c2", req)


def test_a_chain_with_a_missing_link_grants_nothing(tmp_path):
    """A CapabilitySet assembled by a caller can omit the parent."""
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    led.delegate(_cap(cap_id="c2", subject="helper"),
                 parent_id="c1", actor="agent-1")

    caps = led.in_force()
    trimmed = type(caps)(issued={"c2": caps.issued["c2"]},
                         revoked=caps.revoked, at_seq=caps.at_seq)
    with pytest.raises(CapabilityUnknown) as exc:
        trimmed.check("c2", Request(actor="helper", action=Action.READ_PATHS,
                                    task_id="t1",
                                    paths=("verification/stage10/x.json",)))
    assert "missing link" in str(exc.value)


def test_a_delegation_cycle_is_refused_rather_than_walked(tmp_path):
    """Unreachable through delegate(); reachable through a hostile log."""
    from agent_substrate.capability import CapabilitySet
    a = _cap(cap_id="a", parent_id="b", issued_seq=1)
    b = _cap(cap_id="b", parent_id="a", issued_seq=1)
    caps = CapabilitySet(issued={"a": a, "b": b}, revoked=frozenset(),
                         at_seq=5)
    with pytest.raises(Exception) as exc:
        caps.check("a", Request(actor="agent-1", action=Action.READ_PATHS,
                                task_id="t1",
                                paths=("verification/stage10/x.json",)))
    assert "cycle" in str(exc.value)


def test_the_chain_depth_is_bounded(tmp_path):
    """One delegate must not be able to make every check expensive."""
    log, led = _ledger(tmp_path)
    led.issue(_cap(subject="a0"), actor="control-plane")
    parent, made = "c1", 0
    # Delegate until it refuses rather than computing where it should. The
    # property is that the chain is bounded at all; hard-coding the arithmetic
    # would make this test agree with the implementation's off-by-one instead
    # of with the property.
    for i in range(MAX_DELEGATION_DEPTH + 4):
        try:
            led.delegate(_cap(cap_id=f"c-{i}", subject=f"a{i + 1}"),
                         parent_id=parent, actor=f"a{i}")
        except BadDelegation as exc:
            assert "deep" in str(exc) or "bound" in str(exc)
            break
        parent = f"c-{i}"
        made += 1
    else:
        raise AssertionError(
            f"delegation never refused after {made} links; the chain is "
            "unbounded and every check on the leaf walks all of it")
    assert made == MAX_DELEGATION_DEPTH, made

    # And what delegate() ALLOWED, check() must still walk. A writer bound
    # looser than the reader's bound mints grants nothing can use.
    led.in_force().check(
        parent, Request(actor=f"a{made}", action=Action.READ_PATHS,
                        task_id="t1",
                        paths=("verification/stage10/x.json",)))


def test_parent_id_is_part_of_the_digest(tmp_path):
    """Re-parenting a grant must produce a different capability.

    If ``parent_id`` were kept beside the body, a delegation could be moved
    under a wider parent without changing the identity anything cites.
    """
    a = _cap(cap_id="c9", parent_id="p1")
    b = _cap(cap_id="c9", parent_id="p2")
    assert a.digest() != b.digest()
    assert "parent_id" in a.body()


def test_a_capability_cannot_be_its_own_parent(tmp_path):
    with pytest.raises(Exception) as exc:
        _cap(cap_id="c1", parent_id="c1")
    assert "itself" in str(exc.value)


# --------------------------------------------------------------------------
# Found by a GENERATED mutation sample, not by review
# --------------------------------------------------------------------------
#
# tools/generated_mutations.py applied mechanical operators to
# agent_substrate/capability.py with no idea what any of it means, and a sample of
# sixteen left seven alive. Four of those were covered by
# tools/mutations/agent_execution.json, whose suite this sample did not run
# -- an artifact of the pairing rather than a hole. The three below were
# genuine, and this is what a generated finding is FOR: it names a check the
# specification author did not think to name.

def test_a_grant_that_is_not_execute_tool_may_not_carry_a_tool_id(tmp_path):
    """The mirror of "EXECUTE_TOOL requires a tool_id", and the half nobody
    wrote a test for.

    A READ_PATHS grant carrying a tool_id implies a tool authority it does
    not confer, and the digest covers the field -- so the grant would travel
    with a claim its holder never had.
    """
    with pytest.raises(Exception, match="does not take a tool_id"):
        _cap(action=Action.READ_PATHS, tool_id="stage10.emit_artifact")

    ok = _cap(action=Action.EXECUTE_TOOL, tool_id="stage10.emit_artifact")
    assert ok.tool_id == "stage10.emit_artifact", (
        "the positive case has to keep working, or this test is refusing "
        "the field rather than the pairing")


def test_a_parent_id_that_is_not_a_string_is_refused(tmp_path):
    """A delegation chain is walked by following parent_id.

    Anything that is not a string either fails somewhere down the walk with
    an error about the wrong thing, or -- worse -- compares unequal to every
    real id and quietly terminates the chain early.
    """
    for bad in (7, ["c1"], {"id": "c1"}, 1.5):
        with pytest.raises(Exception, match="parent_id must be a str"):
            _cap(cap_id="c2", parent_id=bad)


def test_the_never_expires_sentinel_is_part_of_the_record_format(tmp_path):
    """-1 is not an implementation detail; it is on disk.

    Every comparison in the module uses the NAME, so changing the value
    moves reader and writer together and no test notices. What does not move
    is a record already in a log: it carries the literal, and a build that
    decided the sentinel is something else reads an unexpiring grant as one
    that expired before it was issued.
    """
    from agent_substrate.capability import (
        NEVER_EXPIRES, capability_from_record,
    )

    assert NEVER_EXPIRES == -1, (
        "the sentinel is a wire format, not a private constant")
    cap = _cap(expires_after_seq=-1)
    rec = cap.body()
    assert rec["expires_after_seq"] == -1
    assert capability_from_record(rec).expires_after_seq == NEVER_EXPIRES


# --------------------------------------------------------------------------
# Who may take a grant away.
#
# _authorize_mint has always asked who may bring a grant into existence.
# Nothing asked who may destroy one, so any actor could append a line and
# withdraw authority somebody else granted -- and every later check agreed
# the grant was gone, because a revocation is exactly as durable as a mint.
#
# The ledger has ALWAYS recorded who issued each grant. issuer_of() says in
# its own docstring that it is "not an authorization". The substrate knew
# who granted the authority and did not consult that when it was destroyed.
# --------------------------------------------------------------------------

def test_an_unrelated_actor_may_not_revoke_a_grant(tmp_path):
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    with pytest.raises(NotTheIssuer, match="may not revoke"):
        led.revoke("c1", actor="mallory", reason="denial of service")
    assert led.revoked_ids() == ()


def test_replay_refuses_a_revocation_from_an_unrelated_actor(tmp_path):
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    log.append(actor="mallory", action=ACT_REVOKE, target="c1",
               payload={"capability_id": "c1", "reason": "denial of service"})
    with pytest.raises(NotTheIssuer, match="revokes 'c1'"):
        CapabilityLedger(log).load()


def test_the_SUBJECT_of_a_grant_may_not_revoke_it(tmp_path):
    """A capability is not the holder's to destroy.

    Letting a holder revoke would let one confused or captured worker take
    down authority the control plane is relying on -- and it is the case an
    'issuer or subject' rule would quietly permit.
    """
    log, led = _ledger(tmp_path)
    led.issue(_cap(subject="agent-1"), actor="control-plane")
    with pytest.raises(NotTheIssuer, match="may not revoke"):
        led.revoke("c1", actor="agent-1", reason="I am done with it")


def test_the_issuer_may_revoke_what_it_granted(tmp_path):
    """Anti-vacuity: the ordinary withdrawal still works."""
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    led.revoke("c1", actor="control-plane", reason="rotated")
    assert CapabilityLedger(log).load().revoked_ids() == ("c1",)


def test_the_root_issuer_may_revoke_a_delegated_grant(tmp_path):
    """The root can reach anything it is the source of."""
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    led.issue(_cap(cap_id="c2", subject="agent-2", parent_id="c1",
                   issued_seq=2), actor="agent-1")
    led.revoke("c2", actor="control-plane", reason="the delegation is done")
    assert "c2" in CapabilityLedger(log).load().revoked_ids()


def test_a_revocation_for_a_grant_that_was_never_issued_is_refused(tmp_path):
    """A revocation is a statement ABOUT a grant. There is no grant here."""
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    log.append(actor="control-plane", action=ACT_REVOKE, target="c-nope",
               payload={"capability_id": "c-nope", "reason": "tidying"})
    with pytest.raises(CapabilityError, match="has not issued"):
        CapabilityLedger(log).load()


def test_replay_refuses_a_revocation_by_the_SUBJECT(tmp_path):
    """The reducer's own copy of the rule, reached directly.

    Calling revoke() as the subject is refused at the write path, so that
    test never reaches the reducer -- and a mutation that let the SUBJECT
    revoke, in the reducer, survived it. The log is the trust boundary, so
    the rule has to hold against a record that never went through the
    method.
    """
    log, led = _ledger(tmp_path)
    led.issue(_cap(subject="agent-1"), actor="control-plane")
    log.append(actor="agent-1", action=ACT_REVOKE, target="c1",
               payload={"capability_id": "c1", "reason": "I am done with it"})
    with pytest.raises(NotTheIssuer, match="revokes 'c1'"):
        CapabilityLedger(log).load()


# --------------------------------------------------------------------------
# A delegation by a ledger behind the log (AUD-095)
#
# delegate() read its source from the ledger as it was when the ledger last
# folded, before the writer lock, and issue(), deciding under the lock, did
# not ask whether the source was revoked. Each ledger here is a second
# process's: it loaded before another writer moved the log on.
# --------------------------------------------------------------------------

def test_a_ledger_behind_the_log_delegates_from_a_grant_issued_since(
        tmp_path):
    """A ledger behind the log refused to delegate from a grant another
    writer had issued since, as from no grant at all."""
    log, led = _ledger(tmp_path)
    CapabilityLedger(EventLog(log.path)).load().issue(
        _cap(), actor="control-plane")        # by another writer
    child = led.delegate(_cap(cap_id="c2", subject="helper"),
                         parent_id="c1", actor="agent-1")
    assert child.parent_id == "c1"
    fresh = CapabilityLedger(EventLog(log.path)).load()
    assert fresh.issued_ids() == ("c1", "c2")


def test_a_ledger_behind_the_log_does_not_delegate_from_a_grant_revoked_since(  # noqa: E501
        tmp_path):
    """A ledger behind the log delegated from a grant another writer had
    revoked since: the record was written, and a ledger just loaded holds
    the child, dead on arrival under its revoked source. It is refused, as
    a ledger just loaded refuses it, and nothing is written."""
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    CapabilityLedger(EventLog(log.path)).load().revoke(
        "c1", actor="control-plane", reason="withdrawn elsewhere")
    before = log.path.read_bytes()
    with pytest.raises(CapabilityRevoked, match="'c1' was revoked"):
        led.delegate(_cap(cap_id="c2", subject="helper"),
                     parent_id="c1", actor="agent-1")
    assert log.path.read_bytes() == before


def test_a_revocation_landing_before_the_lock_is_seen_under_it(tmp_path):
    """A revocation landing between delegate()'s check and the writer lock:
    issue() asks the source again under the lock, and refuses, with nothing
    written. Replay does not ask it, and would hold the child."""
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    real = log.append_decided

    def after_a_revocation(decide, **kw):
        CapabilityLedger(EventLog(log.path)).load().revoke(
            "c1", actor="control-plane", reason="withdrawn elsewhere")
        return real(decide, **kw)

    log.append_decided = after_a_revocation
    with pytest.raises(CapabilityRevoked, match="'c1' was revoked"):
        led.delegate(_cap(cap_id="c2", subject="helper"),
                     parent_id="c1", actor="agent-1")
    del log.append_decided
    fresh = CapabilityLedger(EventLog(log.path)).load()
    assert fresh.issued_ids() == ("c1",)
    assert fresh.revoked_ids() == ("c1",)


def test_a_delegation_does_not_read_the_whole_log(tmp_path):
    """delegate() read and verified the whole log once per call, for a
    stamp issue() makes again under the lock. It folds from its anchor, as
    every other decision of the ledger does."""
    log, led = _ledger(tmp_path)
    led.issue(_cap(), actor="control-plane")
    whole, reads = log.read_verified, []

    def counted(*args, **kwargs):
        reads.append(1)
        return whole(*args, **kwargs)

    log.read_verified = counted
    led.delegate(_cap(cap_id="c2", subject="helper"),
                 parent_id="c1", actor="agent-1")
    del log.read_verified
    assert reads == []
    assert CapabilityLedger(EventLog(log.path)).load().issued_ids() == (
        "c1", "c2")
