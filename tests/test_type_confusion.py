"""A value of the wrong type is refused, in the reader's own words.

AUD-177. A capability's scope, an agent identity's roles and an SBOM's
components were iterated without a type check: a number, a boolean or null
raised TypeError out of the capability ledger's and the agent directory's
replays and out of the offline verifier. The fuzzer counted TypeError as a
refusal (AUD-176), so its campaigns never said so.

AUD-178. A string is iterable too. A scope given as "docs" was read as its
characters, the grant ('c', 'd', 'o', 's'): the paths at or under c, d, o
and s, and none under docs. A dict was read as its keys. issue(), the
ledger's reader and the second reader all read them that way.

AUD-179. The second reader restated none of the ledger's rules for a
scope's form. It projected a grant from scopes the ledger refuses -- an
empty list, null as an empty scope, a list holding a number or an empty
string, '.', '..' and '/etc', which covered etc/ -- and read './a' as
covering nothing where the ledger reads 'a'.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from agent_substrate.agents import IdentityError, identity_from_record  # noqa: E402
from agent_substrate.capability import (  # noqa: E402
    ACT_ISSUE, Action, CapabilityError, CapabilityLedger,
    capability_from_record, issue,
)
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.reconstruct import reconstruct_subsystems  # noqa: E402

GRANT = {"capability_id": "c1", "subject": "w", "action": "WRITE_PATHS",
         "task_id": "t", "tool_id": "", "issued_seq": 0,
         "expires_after_seq": -1}

#: Each a value of the wrong type where a list belongs. The two strings were
#: read as their characters and the dict as its keys; the others raised
#: TypeError.
NOT_A_LIST = [5, None, True, 1.5, {"docs": 1}, "docs", "verification"]


@pytest.mark.parametrize("scope", NOT_A_LIST, ids=repr)
def test_a_grant_record_whose_scope_is_not_a_list_is_refused(scope):
    with pytest.raises(CapabilityError, match="list of path prefixes"):
        capability_from_record({**GRANT, "scope": scope})


@pytest.mark.parametrize("scope", NOT_A_LIST, ids=repr)
def test_a_grant_issued_with_a_scope_that_is_not_a_list_is_refused(scope):
    with pytest.raises(CapabilityError, match="list of path prefixes"):
        issue(capability_id="c1", subject="w", action=Action.WRITE_PATHS,
              task_id="t", scope=scope, issued_seq=0)


def test_a_list_scope_is_what_it_was():
    """CONTROL: the same prefix as a list is the grant it always was."""
    assert capability_from_record({**GRANT, "scope": ["docs"]}).scope == (
        "docs",)
    assert issue(capability_id="c1", subject="w", action=Action.WRITE_PATHS,
                 task_id="t", scope=("docs",), issued_seq=0).scope == (
        "docs",)


def _log_with_scope(tmp_path, scope):
    """A root grant, then a grant c2 issued by the same root whose scope is
    ``scope`` -- as a raw record, since issue() refuses what is refused."""
    log = EventLog(tmp_path / "log.jsonl")
    led = CapabilityLedger(log).load()
    led.issue(issue(capability_id="root-cap", subject="holder",
                    action=Action.READ_PATHS, task_id="t1",
                    scope=("verification/stage10",), issued_seq=1),
              actor="control-plane")
    seq = max(ev.seq for ev in log.read()) + 1
    log.append(actor="control-plane", action=ACT_ISSUE, target="t1",
               payload={**GRANT, "task_id": "t1", "capability_id": "c2",
                        "scope": scope, "issued_seq": seq})
    return log


def test_the_ledger_refuses_a_recorded_string_scope(tmp_path):
    """AUD-178, the ledger's replay: the record is refused, not read as the
    grant ('c', 'd', 'o', 's')."""
    log = _log_with_scope(tmp_path, "docs")
    with pytest.raises(CapabilityError, match="list of path prefixes"):
        CapabilityLedger(log).load()


def test_the_second_reader_refuses_a_recorded_string_scope(tmp_path):
    """AUD-178, restated: the second reader notes the record and projects no
    grant from it; tuple() had made the string's characters the scope."""
    out = reconstruct_subsystems(_log_with_scope(tmp_path, "docs"))
    assert "c2" not in out.capabilities, out.capabilities.get("c2")
    assert any("scope is not a list" in a for a in out.anomalies), (
        out.anomalies)
    assert "root-cap" in out.capabilities, "CONTROL: the root grant stands"


#: Scopes the ledger refuses: empty, an entry that is not a non-empty
#: string, the root, a traversal, an absolute path alone and beside a
#: relative one -- and the wrong types again, here read by both readers.
REFUSED = [[], [""], [5], ["."], [".."], ["a/../b"], ["/etc"],
           ["docs", "/etc"], None, "docs", {"docs": 1}]


@pytest.mark.parametrize("scope", REFUSED, ids=repr)
def test_the_two_readers_refuse_the_same_scopes(tmp_path, scope):
    """AUD-179. A scope the ledger refuses projects no grant in the second
    reader either, and the second reader says why."""
    log = _log_with_scope(tmp_path, scope)
    with pytest.raises(CapabilityError):
        CapabilityLedger(log).load()
    out = reconstruct_subsystems(log)
    assert "c2" not in out.capabilities, out.capabilities.get("c2")
    assert any("'c2'" in a and "scope is not a list" in a
               for a in out.anomalies), out.anomalies


#: Scopes the ledger accepts in a form it never writes, and one it does.
ACCEPTED = [["./a"], ["a/./b"], ["a//b"], ["a/"], ["b", "a"], ["a", "a"],
            ["docs"]]


@pytest.mark.parametrize("scope", ACCEPTED, ids=repr)
def test_the_two_readers_read_the_same_scope(tmp_path, scope):
    """AUD-179. The second reader reads each scope as the ledger does: in a
    path's form, sorted and de-duplicated. './a' had covered nothing there
    and a/ in the ledger."""
    log = _log_with_scope(tmp_path, scope)
    cap = CapabilityLedger(log).load().in_force().issued["c2"]
    out = reconstruct_subsystems(log)
    assert out.capabilities["c2"]["scope"] == cap.scope, (
        out.capabilities["c2"]["scope"], cap.scope)


@pytest.mark.parametrize("roles", [5, None, True, 1.5])
def test_an_identity_whose_roles_are_not_a_list_is_refused(roles):
    """AUD-177, as AUD-061: in the directory's own words."""
    rec = {"agent_id": "a", "instance_id": "i", "kind": "AGENT",
           "roles": roles}
    with pytest.raises(IdentityError, match="roles are not a list"):
        identity_from_record(rec)


@pytest.mark.parametrize("components", [5, None, True, 1.5, "x"])
def test_an_sbom_whose_components_are_not_a_list_is_a_problem(components):
    """AUD-177: the offline verifier says what is wrong and does not raise."""
    import supply_chain as SC
    doc = {"bomFormat": "CycloneDX", "specVersion": "1.5",
           "components": components}
    assert "its components are not a list" in SC.sbom_problems(doc, ROOT)
