"""Who may hold a role: a registry rooted outside the log (AUD-011, AUD-017).

Each attack below was open before the role registry existed. An actor took a
role by naming it in a request, or by appending a record that named it, or
by registering an agent that claimed it, and every reader agreed.

Each attack is now refused live, before its record exists, and again on
replay by the reader that enforces and by the independent reader. Each has
a control beside it: the same act by a principal the registry grants
passes. A refusal that also stopped the grantee would be measuring nothing.

The two readers are compared by refusal KIND, the code
:mod:`agent_substrate.roles` defines. Their wording is their own.
"""
from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate import principals as pr  # noqa: E402
from agent_substrate import roles as R  # noqa: E402
from agent_substrate.agents import (BOOTSTRAP, AgentDirectory,  # noqa: E402
                                    AgentRole, IdentityError, PrincipalKind,
                                    identity)
from agent_substrate.authority import Role, State, TransitionError  # noqa: E402
from agent_substrate.checkpoint import CheckpointStore  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.netauth import (EgressGrant, NetworkAuthority,  # noqa: E402
                                     NetworkError)
from agent_substrate.policy import (Effect, PolicyError,  # noqa: E402
                                    PolicyStore, document, rule)
from agent_substrate.reconstruct import (reconstruct,  # noqa: E402
                                         reconstruct_subsystems,
                                         reconstruct_tasks)
from agent_substrate.secrets import (MappingSecretProvider,  # noqa: E402
                                     SecretError, SecretGrant, SecretStore)
from agent_substrate.store import AuthorityStore, StoreError  # noqa: E402


def _h(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _g(gid, principal, role, scope, **kw) -> R.RoleGrant:
    return R.RoleGrant(gid, principal, role, tuple(scope), **kw)


#: The registry most tests read under. Nobody named here is mallory.
BASE = (
    _g("g-alice", "alice", R.PROPOSER, ["kind:*"]),
    _g("g-bob", "bob", R.VERIFIER, ["kind:note"]),
    _g("g-carol", "carol", R.PROMOTER, ["kind:note"]),
    _g("g-owner", "owner", R.POLICY_OWNER, ["policy:p1"]),
    _g("g-sam", "sam", R.SECRET_ISSUER, ["secret:db"]),
    _g("g-eve", "eve", R.EGRESS_ISSUER, ["egress:api.example.org"]),
    _g("g-vic", "vic", R.VERIFIER, ["kind:*"], may_delegate=True),
)


def _reg(*extra, base=BASE) -> R.RoleRegistry:
    return R.RoleRegistry(list(base) + list(extra))


def _create(log, rid="r1", kind="note", actor="alice"):
    log.append(actor=actor, action="record.create", target=rid,
               payload={"record_id": rid, "kind": kind, "proposer": actor,
                        "state": "PROPOSED", "evidence": {"claim": _h(rid)},
                        "depends_on": [], "policy_id": None,
                        "idempotency_key": None})


def _move(log, rid, src, dst, actor, role, evidence=None, policy_id=None):
    log.append(actor=actor, action="record.transition", target=rid,
               payload={"record_id": rid, "src": src, "dst": dst,
                        "role": role, "evidence": evidence or {},
                        "policy_id": policy_id, "stale_reason": None,
                        "edge_reason": "", "idempotency_key": None})


def _walk(log, rid, *, verifier, promoter):
    """A record taken from PROPOSED to PROMOTED by raw records, the way a
    writer able to append would take it."""
    _move(log, rid, "PROPOSED", "UNDER_REVIEW", verifier, "VERIFIER")
    _move(log, rid, "UNDER_REVIEW", "VERIFIED", verifier, "VERIFIER",
          {"verification_report": _h(f"{rid}-report")})
    _move(log, rid, "VERIFIED", "PROMOTED", promoter, "PROMOTER",
          {"policy_id": "p1"}, policy_id="p1")


def _kind_of(refusal_text: str) -> str:
    found = [k for k in R.REFUSALS if f"{k}:" in refusal_text]
    assert len(found) == 1, refusal_text
    return found[0]


# ---- the root ----------------------------------------------------------------
def test_a_registry_is_read_only_at_the_digest_the_deployment_pinned():
    doc = _reg().to_document()
    pinned = pr.registry_digest(doc)
    assert R.RoleRegistry.from_document(doc, pinned_digest=pinned).digest \
        == pinned
    doc["grants"][0]["role"] = R.PROMOTER          # one field changed
    with pytest.raises(R.RoleError, match="not the one the deployment pinned"):
        R.RoleRegistry.from_document(doc, pinned_digest=pinned)


@pytest.mark.parametrize("change, match", [
    ({"role": "ADMIN"}, "is not one of"),
    ({"scope": ["anything"]}, "scope entry"),
    ({"scope": []}, "non-empty list"),
    ({"role": "POLICY_OWNER", "scope": ["policy:p"], "may_delegate": True},
     "the root's to give"),
    ({"valid_from_seq": 5, "valid_until_seq": 4}, "ends before it begins"),
    ({"revoked_at_seq": 3}, "names both where and why"),
    ({"valid_from_seq": -1}, "valid_from_seq is a seq"),
    ({"may_delegate": "yes"}, "true or false"),
])
def test_a_grant_the_registry_cannot_read_is_refused(change, match):
    entry = {**BASE[0].to_entry(), **change}
    doc = {"schema": R.SCHEMA, "registry_version": 1, "key_registry": None,
           "grants": [entry]}
    with pytest.raises(R.RoleError, match=match):
        R.RoleRegistry.from_document(doc)


def test_a_grant_named_twice_is_refused():
    with pytest.raises(R.RoleError, match="registered twice"):
        R.RoleRegistry([BASE[0], BASE[0]])


def test_a_registry_bound_to_a_key_registry_names_only_its_principals():
    """A role binds an authenticated identity: a grant to a name with no key
    is refused before any grant is believed."""
    with pytest.raises(R.RoleError, match="holds no key"):
        R.RoleRegistry(BASE, principals={"alice", "bob"})
    doc = _reg().to_document()
    doc["key_registry"] = "a" * 64
    with pytest.raises(R.RoleError, match="another key registry"):
        R.RoleRegistry.from_document(doc, key_registry="b" * 64)


def test_no_production_registry_is_provisioned_and_none_is_invented():
    assert R.PRODUCTION_ROLES is None
    assert R.PRODUCTION_ROLE_REGISTRY_DIGEST is None
    with pytest.raises(R.RoleNotConfigured, match="owner decision"):
        R.production_role_registry()


# ---- the authority store: verifying and promoting (AUD-011) ------------------
def test_an_actor_without_a_grant_cannot_verify_or_promote(tmp_path):
    store = AuthorityStore(EventLog(tmp_path / "log.jsonl"),
                           roles=_reg()).load()
    store.create(record_id="r1", kind="note", proposer="alice",
                 evidence={"claim": _h("c")})
    with pytest.raises(TransitionError) as exc:
        store.transition(record_id="r1", dst=State.UNDER_REVIEW,
                         actor="mallory", role=Role.VERIFIER)
    assert _kind_of(str(exc.value)) == R.NOT_GRANTED
    store.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="bob",
                     role=Role.VERIFIER)
    store.transition(record_id="r1", dst=State.VERIFIED, actor="bob",
                     role=Role.VERIFIER,
                     evidence={"verification_report": _h("rep")})
    # The verifier holds VERIFIER and not PROMOTER: one identity does not
    # take every role the edges allow.
    with pytest.raises(TransitionError) as exc:
        store.transition(record_id="r1", dst=State.PROMOTED, actor="bob",
                         role=Role.PROMOTER, evidence={"policy_id": "p1"},
                         policy_id="p1")
    assert _kind_of(str(exc.value)) == R.NOT_GRANTED
    size = store.log.path.stat().st_size
    # control: the promoter the registry names
    store.transition(record_id="r1", dst=State.PROMOTED, actor="carol",
                     role=Role.PROMOTER, evidence={"policy_id": "p1"},
                     policy_id="p1")
    assert store.log.path.stat().st_size > size
    again = AuthorityStore(EventLog(store.log.path), roles=_reg()).load()
    assert again.get("r1").state is State.PROMOTED


def test_a_refused_role_leaves_the_log_as_it_was(tmp_path):
    """Refused before the record exists, as every decided write is
    (AUD-014's class): the history stays one every reader can load."""
    store = AuthorityStore(EventLog(tmp_path / "log.jsonl"),
                           roles=_reg()).load()
    before = store.log.path.read_bytes() if store.log.path.exists() else b""
    with pytest.raises(StoreError, match=f"^{R.NOT_GRANTED}: 'r1': "):
        store.create(record_id="r1", kind="note", proposer="mallory")
    after = store.log.path.read_bytes() if store.log.path.exists() else b""
    assert after == before


def test_a_forged_walk_to_promoted_is_refused_by_both_readers(tmp_path):
    """The AUD-011 reproduction. Mallory, registered nowhere, takes alice's
    claim through review, verification and promotion by appending three
    records. Without a registry both readers accept it: the attack is real.
    With one, both refuse it, and give the same kind."""
    log = EventLog(tmp_path / "log.jsonl")
    _create(log, "r1")
    _walk(log, "r1", verifier="mallory", promoter="mallory")
    # the baseline: neither reader asks who holds a role
    assert AuthorityStore(EventLog(log.path)).load().get("r1").state \
        is State.PROMOTED
    assert reconstruct(log).records["r1"]["state"] == "PROMOTED"
    # under the registry
    with pytest.raises(StoreError) as exc:
        AuthorityStore(EventLog(log.path), roles=_reg()).load()
    assert _kind_of(str(exc.value)) == R.NOT_GRANTED
    rec = reconstruct(log, roles=_reg())
    assert rec.records["r1"]["state"] == "PROPOSED"
    assert rec.canonical_ids() == ()
    assert _kind_of(rec.unauthorized[0]) == R.NOT_GRANTED


def test_a_forged_create_is_refused_by_both_readers(tmp_path):
    """A record proposed under a name the registry grants nothing: neither
    reader takes it, so nothing can later be verified on it."""
    log = EventLog(tmp_path / "log.jsonl")
    _create(log, "r1", actor="mallory")
    assert AuthorityStore(EventLog(log.path)).load().get("r1")    # baseline
    with pytest.raises(StoreError) as exc:
        AuthorityStore(EventLog(log.path), roles=_reg()).load()
    assert _kind_of(str(exc.value)) == R.NOT_GRANTED
    rec = reconstruct(log, roles=_reg())
    assert "r1" not in rec.records
    assert [_kind_of(u) for u in rec.unauthorized] == [R.NOT_GRANTED]


def test_the_same_walk_by_the_grantees_is_accepted_by_both(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    _create(log, "r1")
    _walk(log, "r1", verifier="bob", promoter="carol")
    assert AuthorityStore(EventLog(log.path), roles=_reg()).load() \
        .get("r1").state is State.PROMOTED
    rec = reconstruct(log, roles=_reg())
    assert rec.unauthorized == [] and rec.canonical_ids() == ("r1",)


def _history_for(case: str, path: Path) -> tuple:
    """One forged act per case, and the registry it is judged under."""
    log = EventLog(path)
    if case == R.NOT_GRANTED:
        _create(log, "r1")
        _move(log, "r1", "PROPOSED", "UNDER_REVIEW", "mallory", "VERIFIER")
        return log, _reg()
    if case == R.OUT_OF_SCOPE:
        _create(log, "r1", kind="secret_claim")
        _move(log, "r1", "PROPOSED", "UNDER_REVIEW", "bob", "VERIFIER")
        return log, _reg()
    if case == R.EXPIRED:
        _create(log, "r1")                                       # seq 0
        _create(log, "r2")                                       # seq 1
        _move(log, "r1", "PROPOSED", "UNDER_REVIEW", "dan", "VERIFIER")
        return log, _reg(_g("g-dan", "dan", R.VERIFIER, ["kind:note"],
                            valid_until_seq=1))
    if case == R.NOT_YET_VALID:
        _create(log, "r1")
        _move(log, "r1", "PROPOSED", "UNDER_REVIEW", "dan", "VERIFIER")
        return log, _reg(_g("g-dan", "dan", R.VERIFIER, ["kind:note"],
                            valid_from_seq=5))
    assert case == R.REVOKED
    _create(log, "r1")
    _create(log, "r2")
    _move(log, "r1", "PROPOSED", "UNDER_REVIEW", "dan", "VERIFIER")
    return log, _reg(_g("g-dan", "dan", R.VERIFIER, ["kind:note"],
                        revoked_at_seq=2, revocation_reason="left"))


@pytest.mark.parametrize("case", [R.NOT_GRANTED, R.OUT_OF_SCOPE, R.EXPIRED,
                                  R.NOT_YET_VALID, R.REVOKED])
def test_both_readers_refuse_with_the_same_kind(case, tmp_path):
    log, reg = _history_for(case, tmp_path / "log.jsonl")
    with pytest.raises(StoreError) as exc:
        AuthorityStore(EventLog(log.path), roles=reg).load()
    rec = reconstruct(log, roles=reg)
    assert _kind_of(str(exc.value)) == case
    assert [_kind_of(u) for u in rec.unauthorized] == [case]
    assert rec.records["r1"]["state"] == "PROPOSED"


def test_a_revocation_stands_from_its_position_and_not_before(tmp_path):
    """Revoked AFTER bob's acts: they stand. Revoked BEFORE one of them: a
    declared reach-back, and every reader given that registry refuses what
    follows it, by name."""
    log = EventLog(tmp_path / "log.jsonl")
    _create(log, "r1")                                           # seq 0
    _move(log, "r1", "PROPOSED", "UNDER_REVIEW", "bob", "VERIFIER")  # 1
    _move(log, "r1", "UNDER_REVIEW", "VERIFIED", "bob", "VERIFIER",
          {"verification_report": _h("rep")})                    # seq 2
    bob = BASE[1]

    def under(at):
        base = [g for g in BASE if g.grant_id != "g-bob"]
        return R.RoleRegistry(base + [R.RoleGrant(
            bob.grant_id, bob.principal, bob.role, bob.scope,
            revoked_at_seq=at, revocation_reason="rotated")])

    assert AuthorityStore(EventLog(log.path), roles=under(3)).load() \
        .get("r1").state is State.VERIFIED
    with pytest.raises(StoreError, match="revoked at seq 2"):
        AuthorityStore(EventLog(log.path), roles=under(2)).load()
    assert [_kind_of(u) for u in reconstruct(log, roles=under(2))
            .unauthorized] == [R.REVOKED]


def test_system_is_granted_to_nobody(tmp_path):
    """An automatic transition names SYSTEM. Under a registry it is made
    by a principal holding VERIFIER or PROMOTER over the kind, and a name
    that holds neither moves nothing, not even to STALE."""
    store = AuthorityStore(EventLog(tmp_path / "log.jsonl"),
                           roles=_reg()).load()
    store.create(record_id="r1", kind="note", proposer="alice")
    store.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="bob",
                     role=Role.VERIFIER)
    store.transition(record_id="r1", dst=State.VERIFIED, actor="bob",
                     role=Role.VERIFIER,
                     evidence={"verification_report": _h("rep")})
    stale = {"invalidated_by": _h("dep")}
    with pytest.raises(TransitionError, match=R.NOT_GRANTED):
        store.transition(record_id="r1", dst=State.STALE, actor="SYSTEM",
                         role=Role.SYSTEM, evidence=stale)
    store.transition(record_id="r1", dst=State.STALE, actor="carol",
                     role=Role.SYSTEM, evidence=stale)
    assert store.get("r1").state is State.STALE


# ---- delegation ----------------------------------------------------------------
def test_a_holder_delegates_a_narrower_grant_and_it_holds_within_it(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    ledger = R.RoleDelegations(log, _reg()).load()
    ledger.delegate(actor="vic", delegation_id="d1", parent="g-vic",
                    principal="walt", scope=["kind:note"])
    store = AuthorityStore(EventLog(log.path), roles=_reg()).load()
    store.create(record_id="r1", kind="note", proposer="alice")
    store.create(record_id="r2", kind="dataset", proposer="alice")
    store.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="walt",
                     role=Role.VERIFIER)
    with pytest.raises(TransitionError) as exc:
        store.transition(record_id="r2", dst=State.UNDER_REVIEW,
                         actor="walt", role=Role.VERIFIER)
    assert _kind_of(str(exc.value)) == R.OUT_OF_SCOPE
    assert reconstruct(log, roles=_reg()).unauthorized == []


@pytest.mark.parametrize("kw, match", [
    (dict(actor="bob", parent="g-bob"), "may not be delegated"),
    (dict(actor="mallory"), "only a grant's holder delegates it"),
    (dict(principal="vic"), "to itself"),
    (dict(scope=["*"]), "wider than grant"),
    (dict(parent="d0"), "a delegation does not delegate"),
    (dict(parent="g-owner", actor="owner"), "may not be delegated"),
])
def test_a_delegation_outside_the_rules_is_refused_and_not_written(
        kw, match, tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    ledger = R.RoleDelegations(log, _reg()).load()
    ledger.delegate(actor="vic", delegation_id="d0", parent="g-vic",
                    principal="walt", scope=["kind:note"])
    before = log.path.read_bytes()
    args = dict(actor="vic", delegation_id="d1", parent="g-vic",
                principal="xena", scope=["kind:note"])
    args.update(kw)
    # in the writer's words, here and in the tests below: the ledger's reader
    # asks the same of the record before it is written (AUD-229), and would
    # tell the caller of one at a seq the log does not have
    with pytest.raises(R.RoleError, match="^(?!seq ).*" + match):
        ledger.delegate(**args)
    assert log.path.read_bytes() == before


def test_a_delegation_may_not_outlast_its_parent(tmp_path):
    reg = _reg(_g("g-uma", "uma", R.VERIFIER, ["kind:note"],
                  valid_until_seq=10, may_delegate=True))
    ledger = R.RoleDelegations(EventLog(tmp_path / "log.jsonl"), reg).load()
    for until in (None, 11):
        with pytest.raises(R.RoleError, match="outlast"):
            ledger.delegate(actor="uma", delegation_id="d1", parent="g-uma",
                            principal="walt", scope=["kind:note"],
                            valid_until_seq=until)
    ledger.delegate(actor="uma", delegation_id="d1", parent="g-uma",
                    principal="walt", scope=["kind:note"], valid_until_seq=10)


@pytest.mark.parametrize("held, scope, says", [
    (["kind:note"], ["kind:*"], "wider"),
    (["kind:*"], ["kind:note", "policy:*"], "wider"),
    (["kind:*"], ["kind:b", "kind:a"], "sorted and unique"),
    (["kind:*"], ["kind:a", "kind:a"], "sorted and unique"),
], ids=["every kind, of one", "another namespace", "out of order", "twice"])
def test_a_forged_scope_is_refused_by_both_readers(held, scope, says,
                                                   tmp_path):
    """A name's grant is not its kind's, and one scope has one form."""
    reg = _reg(_g("g-uma", "uma", R.VERIFIER, held, may_delegate=True))
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="uma", action=R.ACT_DELEGATE, target="d1",
               payload={"delegation_id": "d1", "parent": "g-uma",
                        "role": R.VERIFIER, "principal": "walt",
                        "scope": scope, "valid_until_seq": None})
    with pytest.raises(R.RoleError, match=says):
        R.RoleDelegations(EventLog(log.path), reg).load()
    said = reconstruct(log, roles=reg).unauthorized
    assert len(said) == 1 and said[0].startswith("seq 0:"), said


_ENDS = {"valid_until_seq": 10, "may_delegate": True}


@pytest.mark.parametrize("grant, body, says, noted", [
    ({}, {}, "may not be delegated", "may not be delegated"),
    ({"may_delegate": True, "valid_from_seq": 1}, {}, "holds from seq 1",
     "does not hold here"),
    ({"may_delegate": True, "revoked_at_seq": 0,
      "revocation_reason": "left"}, {}, "was revoked at seq 0",
     "does not hold here"),
    (_ENDS, {}, "would outlast", "outlasts grant"),
    (_ENDS, {"valid_until_seq": 11}, "would outlast", "outlasts grant"),
    (_ENDS, {"valid_until_seq": True}, "valid_until_seq is a seq",
     "is a seq or null"),
    (_ENDS, {"valid_until_seq": 9, "role": R.PROMOTER}, "names 'PROMOTER'",
     "another role"),
], ids=["not delegable", "not yet valid", "revoked", "no end", "later end",
        "an end that is no seq", "another role"])
def test_a_forged_delegation_is_held_to_its_parent_by_both_readers(
        grant, body, says, noted, tmp_path):
    """Written around the ledger, by the holder of the grant it names."""
    reg = _reg(_g("g-uma", "uma", R.VERIFIER, ["kind:note"], **grant))
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="uma", action=R.ACT_DELEGATE, target="d1",
               payload={"delegation_id": "d1", "parent": "g-uma",
                        "role": R.VERIFIER, "principal": "walt",
                        "scope": ["kind:note"], "valid_until_seq": None,
                        **body})
    with pytest.raises(R.RoleError, match=says):
        R.RoleDelegations(EventLog(log.path), reg).load()
    for said in (reconstruct(log, roles=reg).unauthorized,
                 reconstruct_tasks(log, roles=reg).unauthorized,
                 reconstruct_subsystems(log, roles=reg).anomalies):
        assert len(said) == 1 and noted in said[0], said


def test_a_delegation_ends_in_its_own_time(tmp_path):
    """Its parent has no end, and it has one: it holds at its last seq, and
    at the next both readers call it EXPIRED."""
    log = EventLog(tmp_path / "log.jsonl")
    for rid in ("r1", "r2"):
        _create(log, rid)
    R.RoleDelegations(log, _reg()).load().delegate(
        actor="vic", delegation_id="d1", parent="g-vic", principal="walt",
        scope=["kind:note"], valid_until_seq=3)
    _move(log, "r1", "PROPOSED", "UNDER_REVIEW", "walt", "VERIFIER")
    store = AuthorityStore(EventLog(log.path), roles=_reg()).load()
    assert store.get("r1").state is State.UNDER_REVIEW
    with pytest.raises(TransitionError) as exc:
        store.transition(record_id="r2", dst=State.UNDER_REVIEW,
                         actor="walt", role=Role.VERIFIER)
    assert _kind_of(str(exc.value)) == R.EXPIRED
    _move(log, "r2", "PROPOSED", "UNDER_REVIEW", "walt", "VERIFIER")
    with pytest.raises(StoreError) as exc:
        AuthorityStore(EventLog(log.path), roles=_reg()).load()
    assert _kind_of(str(exc.value)) == R.EXPIRED
    rec = reconstruct(log, roles=_reg())
    assert [_kind_of(x) for x in rec.unauthorized] == [R.EXPIRED]
    assert rec.records["r2"]["state"] == "PROPOSED"


def test_a_forged_delegation_is_refused_on_replay_by_both_readers(tmp_path):
    """Mallory appends a delegation of vic's grant to herself: no reader
    takes it, and the verification she makes on it is not applied."""
    log = EventLog(tmp_path / "log.jsonl")
    _create(log, "r1")
    log.append(actor="mallory", action=R.ACT_DELEGATE, target="d1",
               payload={"delegation_id": "d1", "parent": "g-vic",
                        "role": R.VERIFIER, "principal": "mallory",
                        "scope": ["kind:note"], "valid_until_seq": None})
    _move(log, "r1", "PROPOSED", "UNDER_REVIEW", "mallory", "VERIFIER")
    with pytest.raises(StoreError, match="only a grant's holder"):
        AuthorityStore(EventLog(log.path), roles=_reg()).load()
    with pytest.raises(R.RoleError, match="only a grant's holder"):
        R.RoleDelegations(EventLog(log.path), _reg()).load()
    rec = reconstruct(log, roles=_reg())
    assert rec.records["r1"]["state"] == "PROPOSED"
    assert len(rec.unauthorized) == 2
    assert "held by 'vic'" in rec.unauthorized[0]
    assert _kind_of(rec.unauthorized[1]) == R.NOT_GRANTED


# ---- AUD-117: a role record the delegations cannot read -------------------
# The role delegations read a delegation's id and principal, and a
# revocation's reason, as names of 1 to 256 characters; a scope as at most
# 256 entries, each a name; a revocation as exactly its two fields; and,
# under a registry bound to a key registry, a delegation's principal as one
# holding a key there. A record failing any refuses every load of its
# history. The second reader held each without a word.
_D2 = {"delegation_id": "d2", "parent": "g-vic", "role": R.VERIFIER,
       "principal": "xena", "scope": ["kind:note"], "valid_until_seq": None}
_UNREADABLE_ROLE_RECORDS = [
    ("an id past 256 characters", R.ACT_DELEGATE,
     {**_D2, "delegation_id": "d" * 257}),
    ("a principal past 256 characters", R.ACT_DELEGATE,
     {**_D2, "principal": "x" * 257}),
    ("a scope entry past 256 characters", R.ACT_DELEGATE,
     {**_D2, "scope": ["kind:" + "n" * 252]}),
    ("a scope of 257 entries", R.ACT_DELEGATE,
     {**_D2, "scope": sorted(f"kind:k{i:03d}" for i in range(257))}),
    ("a revocation naming a field more", R.ACT_REVOKE,
     {"delegation_id": "d1", "reason": "withdrawn", "by": "vic"}),
    ("a revocation's reason past 256 characters", R.ACT_REVOKE,
     {"delegation_id": "d1", "reason": "r" * 257}),
]


def _delegated(path) -> EventLog:
    """vic's grant delegated once, to walt, at seq 0."""
    log = EventLog(path)
    R.RoleDelegations(log, _reg()).load().delegate(
        actor="vic", delegation_id="d1", parent="g-vic", principal="walt",
        scope=["kind:note"])
    return log


@pytest.mark.parametrize("case, action, payload", _UNREADABLE_ROLE_RECORDS,
                         ids=[c[0] for c in _UNREADABLE_ROLE_RECORDS])
def test_a_role_record_the_delegations_cannot_read_is_refused_by_both_readers(
        case, action, payload, tmp_path):
    log = _delegated(tmp_path / "log.jsonl")
    log.append(actor="vic", action=action, payload=payload,
               target=payload["delegation_id"])
    with pytest.raises(R.RoleError, match="seq 1"):
        R.RoleDelegations(EventLog(log.path), _reg()).load()
    sub = reconstruct_subsystems(log, roles=_reg())
    assert [a for a in sub.anomalies if a.startswith("seq 1:")], (
        case, sub.anomalies)
    rec = reconstruct(log, roles=_reg())
    assert [u for u in rec.unauthorized if u.startswith("seq 1:")], (
        case, rec.unauthorized)


def test_a_role_record_at_the_bounds_is_read_by_both(tmp_path):
    """CONTROL: an id, a principal, a scope entry and a reason of 256
    characters, and a scope of 256 entries, are read by both readers."""
    log = _delegated(tmp_path / "log.jsonl")
    for did, principal, scope in (
            ("d" * 256, "xena", ["kind:note"]),
            ("d3", "x" * 256, ["kind:note"]),
            ("d4", "xena", ["kind:" + "n" * 251]),
            ("d5", "xena", sorted(f"kind:k{i:03d}" for i in range(256)))):
        log.append(actor="vic", action=R.ACT_DELEGATE, target=did,
                   payload={**_D2, "delegation_id": did,
                            "principal": principal, "scope": scope})
    log.append(actor="vic", action=R.ACT_REVOKE, target="d1",
               payload={"delegation_id": "d1", "reason": "r" * 256})
    held = R.RoleDelegations(EventLog(log.path), _reg()).load()
    assert len(held.view.delegations) == 5
    assert reconstruct_subsystems(log, roles=_reg()).anomalies == []
    assert reconstruct(log, roles=_reg()).unauthorized == []


def _keyed(tmp_path, *, holders, bound):
    """A history begun by owner under a key registry of ``holders``, and a
    role registry granting bob a VERIFIER grant he may delegate, bound to the
    key registry of ``bound``."""
    keys = pr.KeyRegistry([s.registered() for s in holders],
                          allow_test_keys=True)
    bound_keys = pr.KeyRegistry([s.registered() for s in bound],
                                allow_test_keys=True)
    reg = R.RoleRegistry(
        [_g("g-bob", "bob", R.VERIFIER, ["kind:note"], may_delegate=True)],
        principals=bound_keys.principals,
        key_registry=pr.registry_digest(bound_keys.to_document()))
    att = pr.Attestations(tmp_path / "log.attestations.jsonl")
    auth = pr.Authenticator(att, keys)
    log = EventLog(tmp_path / "log.jsonl", authenticator=auth)
    pr.begin_history(log, att, OWNER)
    return log, att, auth, reg


def _bob_delegates_to(log, att, principal):
    pr.signed_append(log, att, BOB, action=R.ACT_DELEGATE, target="d1",
                     payload={"delegation_id": "d1", "parent": "g-bob",
                              "role": R.VERIFIER, "principal": principal,
                              "scope": ["kind:note"],
                              "valid_until_seq": None})


def test_a_delegation_to_a_principal_holding_no_key_is_refused_by_both(
        tmp_path):
    """Under a role registry bound to a key registry, the second reader
    given that key registry reads its principals from its document, and
    notes a delegation to one holding no key there; one to a holder it
    reads."""
    log, att, auth, reg = _keyed(tmp_path, holders=(OWNER, BOB, CAROL),
                                 bound=(OWNER, BOB, CAROL))
    _bob_delegates_to(log, att, "zed")
    with pytest.raises(R.RoleError, match="holds no key"):
        R.RoleDelegations(EventLog(log.path, authenticator=auth), reg).load()
    sub = reconstruct_subsystems(log, roles=reg, authenticator=auth)
    assert [a for a in sub.anomalies if "holds no key" in a], sub.anomalies
    rec = reconstruct(log, roles=reg, authenticator=auth)
    assert [u for u in rec.unauthorized if "holds no key" in u], (
        rec.unauthorized)

    again = tmp_path / "again"
    again.mkdir()
    log, att, auth, reg = _keyed(again, holders=(OWNER, BOB, CAROL),
                                 bound=(OWNER, BOB, CAROL))
    _bob_delegates_to(log, att, "carol")
    R.RoleDelegations(EventLog(log.path, authenticator=auth), reg).load()
    assert reconstruct_subsystems(log, roles=reg,
                                  authenticator=auth).anomalies == []


def test_a_key_registry_other_than_the_one_bound_is_not_asked(tmp_path):
    """CONTROL: the key registry this reader holds is not the one the role
    registry names, so who holds a key there says nothing about who holds
    one in the registry the roles are bound to. Carol holds a key in that
    one and not in this one, and a delegation to her is read by both."""
    log, att, auth, reg = _keyed(tmp_path, holders=(OWNER, BOB),
                                 bound=(OWNER, BOB, CAROL))
    _bob_delegates_to(log, att, "carol")
    R.RoleDelegations(EventLog(log.path, authenticator=auth), reg).load()
    assert reconstruct_subsystems(log, roles=reg,
                                  authenticator=auth).anomalies == []


def test_a_revoked_delegation_authorizes_nothing_after_it(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    ledger = R.RoleDelegations(log, _reg()).load()
    ledger.delegate(actor="vic", delegation_id="d1", parent="g-vic",
                    principal="walt", scope=["kind:note"])
    store = AuthorityStore(EventLog(log.path), roles=_reg()).load()
    store.create(record_id="r1", kind="note", proposer="alice")
    store.create(record_id="r2", kind="note", proposer="alice")
    store.transition(record_id="r1", dst=State.UNDER_REVIEW, actor="walt",
                     role=Role.VERIFIER)
    with pytest.raises(R.RoleError, match="^'walt' revokes delegation 'd1'"):
        ledger.revoke(actor="walt", delegation_id="d1", reason="mine now")
    ledger.revoke(actor="vic", delegation_id="d1", reason="rotation")
    with pytest.raises(TransitionError) as exc:
        store.transition(record_id="r2", dst=State.UNDER_REVIEW,
                         actor="walt", role=Role.VERIFIER)
    assert _kind_of(str(exc.value)) == R.REVOKED
    # what walt did before the revocation stands, for every reader
    again = AuthorityStore(EventLog(log.path), roles=_reg()).load()
    assert again.get("r1").state is State.UNDER_REVIEW
    assert reconstruct(log, roles=_reg()).unauthorized == []


@pytest.mark.parametrize("act, said", [("after its end", R.REVOKED),
                                       ("another role", R.NOT_GRANTED)])
def test_a_role_lent_is_held_to_its_loan_by_both_readers(tmp_path, act, said):
    """Written past the store by the one it was lent to: once it was taken
    back, and in a role that was not lent."""
    log = EventLog(tmp_path / "log.jsonl")
    ledger = R.RoleDelegations(log, _reg()).load()
    ledger.delegate(actor="vic", delegation_id="d1", parent="g-vic",
                    principal="walt", scope=["kind:note"])
    _create(log, "r1")
    _move(log, "r1", "PROPOSED", "UNDER_REVIEW", "walt", "VERIFIER")
    _create(log, "r2")
    AuthorityStore(EventLog(log.path), roles=_reg()).load()      # control
    assert reconstruct(log, roles=_reg()).unauthorized == []
    if act == "another role":
        _create(log, "r3", actor="walt")
    else:
        ledger.revoke(actor="vic", delegation_id="d1", reason="rotation")
        _move(log, "r2", "PROPOSED", "UNDER_REVIEW", "walt", "VERIFIER")
    with pytest.raises(StoreError) as exc:
        AuthorityStore(EventLog(log.path), roles=_reg()).load()
    assert _kind_of(str(exc.value)) == said
    assert [_kind_of(u) for u in reconstruct(log, roles=_reg())
            .unauthorized] == [said]


def test_a_delegation_lapses_with_its_parent(tmp_path):
    """The registry revokes vic's grant: walt's copy of it goes too, from
    the same position, though nothing in the log revoked it."""
    log = EventLog(tmp_path / "log.jsonl")
    R.RoleDelegations(log, _reg()).load().delegate(
        actor="vic", delegation_id="d1", parent="g-vic", principal="walt",
        scope=["kind:note"])                                     # seq 0
    _create(log, "r1")                                           # seq 1
    _move(log, "r1", "PROPOSED", "UNDER_REVIEW", "walt", "VERIFIER")  # 2
    vic = BASE[-1]
    revoked = R.RoleRegistry(list(BASE[:-1]) + [R.RoleGrant(
        vic.grant_id, vic.principal, vic.role, vic.scope,
        revoked_at_seq=2, revocation_reason="left", may_delegate=True)])
    with pytest.raises(StoreError) as exc:
        AuthorityStore(EventLog(log.path), roles=revoked).load()
    assert _kind_of(str(exc.value)) == R.REVOKED
    assert "stands on" in str(exc.value)
    assert [_kind_of(u) for u in reconstruct(log, roles=revoked)
            .unauthorized] == [R.REVOKED]


def test_a_view_folded_past_a_position_answers_as_one_folded_to_it(tmp_path):
    """The governed runner asks a view caught up to the head about earlier
    positions; it must give the answer a view folded exactly there gives."""
    log = EventLog(tmp_path / "log.jsonl")
    ledger = R.RoleDelegations(log, _reg()).load()
    for i in range(3):
        _create(log, f"pad{i}")
    ledger.delegate(actor="vic", delegation_id="d1", parent="g-vic",
                    principal="walt", scope=["kind:note"])       # seq 3
    _create(log, "pad3")
    ledger.revoke(actor="vic", delegation_id="d1", reason="done")  # seq 5
    _create(log, "pad4")
    events = list(EventLog(log.path).read())
    head = R.RoleView(_reg())
    for ev in events:
        head.fold(ev)
    # Every position an act could stand at: not one a role record holds.
    acts = [ev.seq for ev in events if ev.action not in R.ACTIONS]
    for seq in acts + [len(events)]:
        upto = R.RoleView(_reg())
        for ev in events[:seq]:
            upto.fold(ev)
        for who in ("walt", "vic", "mallory"):
            assert head.refusal(who, R.VERIFIER, "kind:note", seq) == \
                upto.refusal(who, R.VERIFIER, "kind:note", seq), (who, seq)


# ---- recovery: no authority carried across registries --------------------------
def test_a_checkpoint_folded_under_another_registry_is_not_restored(tmp_path):
    """A snapshot's records were decided under its store's grants. Restored
    by a reader holding other grants, or none, they would stand unexamined:
    the snapshot is refused and the history replayed under this reader's."""
    log = EventLog(tmp_path / "log.jsonl")
    ev = EvidenceStore(tmp_path / "blobs")
    cps = CheckpointStore(tmp_path / "checkpoints")
    plain = AuthorityStore(log).load()
    _create(log, "r1")
    _walk(log, "r1", verifier="mallory", promoter="mallory")
    plain.catch_up()
    plain.checkpoint(cps, blobs=ev)
    # a reader enforcing a registry does not inherit the unexamined records
    with pytest.raises(StoreError, match=R.NOT_GRANTED):
        AuthorityStore.load_from(EventLog(log.path), cps, blobs=ev,
                                 roles=_reg())
    store, report = AuthorityStore.recover(EventLog(tmp_path / "log2.jsonl"),
                                           CheckpointStore(tmp_path / "c2"),
                                           blobs=ev, roles=_reg())
    assert report["verdict"] == "EMPTY"
    # and a snapshot made under one registry is not restored under another
    log3 = EventLog(tmp_path / "log3.jsonl")
    cps3 = CheckpointStore(tmp_path / "c3")
    s3 = AuthorityStore(log3, roles=_reg()).load()
    s3.create(record_id="r1", kind="note", proposer="alice")
    s3.checkpoint(cps3, blobs=ev)
    same = AuthorityStore.load_from(EventLog(log3.path), cps3, blobs=ev,
                                    roles=_reg())
    assert same.checkpoint_refusal is None
    assert not same.loaded_prefix_verified
    other = AuthorityStore.load_from(
        EventLog(log3.path), cps3, blobs=ev,
        roles=_reg(_g("g-x", "xena", R.VERIFIER, ["kind:note"])))
    assert "role registry" in other.checkpoint_refusal
    assert other.loaded_prefix_verified
    bare = AuthorityStore.load_from(EventLog(log3.path), cps3, blobs=ev)
    assert "role registry" in bare.checkpoint_refusal


# ---- policy ownership, secret and egress issuance (AUD-011, AUD-017) -----------
def _doc(pid="p1", version=1, **kw):
    return document(policy_id=pid, version=version, rules=(rule(
        rule_id="r1", effect=Effect.ALLOW, actions=("record.promote",),
        subjects=("*",), roles=("*",), resources=("*",)),), **kw)


def test_only_a_policy_owner_publishes_and_a_forgery_does_not_load(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    store = PolicyStore(log, roles=_reg()).load()
    with pytest.raises(PolicyError, match="^" + R.NOT_GRANTED):
        store.publish(_doc(), actor="mallory")
    with pytest.raises(PolicyError, match="^" + R.OUT_OF_SCOPE):
        store.publish(_doc("p2"), actor="owner")
    store.publish(_doc(), actor="owner")                 # control
    forged = _doc("p2")
    log.append(actor="mallory", action="policy.publish", target="p2",
               payload={"document": forged.body(),
                        "policy_digest": forged.digest()})
    with pytest.raises(PolicyError, match=R.NOT_GRANTED):
        PolicyStore(EventLog(log.path), roles=_reg()).load()
    with pytest.raises(StoreError, match=R.NOT_GRANTED):
        AuthorityStore(EventLog(log.path), roles=_reg()).load()
    sub = reconstruct_subsystems(log, roles=_reg())
    assert "p2" not in sub.policies and "p1" in sub.policies
    assert [_kind_of(a) for a in sub.anomalies] == [R.NOT_GRANTED]
    # and the authority reader does not count it as a policy a promotion
    # could stand on
    assert [_kind_of(u) for u in reconstruct(log, roles=_reg())
            .unauthorized] == [R.NOT_GRANTED]
    assert reconstruct(log).unauthorized == []                    # baseline
    assert PolicyStore(EventLog(log.path)).load().versions("p2")  # baseline


# ---- what a record rests on, and whose policies promote it (AUD-271, 272) -----
@pytest.mark.parametrize("walked, who, says", [
    (0, "alice", None), (0, "adam", "its proposer's to say"),
    (0, "bob", "NOT_GRANTED"), (0, "mallory", "NOT_GRANTED"),
    (1, "bob", None), (1, "carol", None), (1, "alice", "NOT_GRANTED"),
    (3, "bob", None), (3, "carol", None), (3, "alice", "NOT_GRANTED"),
    (3, "mallory", "NOT_GRANTED"), (3, "val", "OUT_OF_SCOPE")])
def test_what_a_record_rests_on_is_said_by_who_may_judge_it(
        tmp_path, walked, who, says):
    """AUD-271. A record that rests on one that does not stand is not
    canonical, and nothing takes a dependency away. Under a registry every
    move of a record asked for a role, and a dependency for none: whoever
    could append took any promoted record out of the canonical set for good.
    """
    reg = _reg(_g("g-adam", "adam", R.PROPOSER, ["kind:note"]),
               _g("g-val", "val", R.VERIFIER, ["kind:memo"]))
    log = EventLog(tmp_path / "log.jsonl")
    _create(log)
    _create(log, "r2")
    if walked == 1:
        _move(log, "r1", "PROPOSED", "UNDER_REVIEW", "bob", "VERIFIER")
    elif walked == 3:
        _walk(log, "r1", verifier="bob", promoter="carol")
    head = log.head().seq
    store = AuthorityStore(log, roles=reg).load()
    if says is None:
        store.add_dependency(record_id="r1", depends_on=("r2",), actor=who)
    else:
        with pytest.raises(StoreError, match=says):
            store.add_dependency(record_id="r1", depends_on=("r2",),
                                 actor=who)
        assert log.head().seq == head and \
            set(store.canonical()) == ({"r1"} if walked == 3 else set())
        log.append(actor=who, action="record.depend", target="r1",
                   payload={"record_id": "r1", "depends_on": ["r2"]})
        with pytest.raises(StoreError, match=says):
            AuthorityStore(EventLog(log.path), roles=reg).load()
    second = reconstruct(EventLog(log.path), roles=reg)
    assert second.records["r1"]["depends_on"] == ([] if says else ["r2"])
    assert [u for u in second.unauthorized if "rest on another record" in u
            and (says or "") in u] == (
                second.unauthorized if says else [])
    assert len(second.unauthorized) == (says is not None)
    # read without a registry, a role is what the record says it is
    free = AuthorityStore(EventLog(log.path)).load()
    assert free.get("r1").depends_on == ("r2",) and not free.canonical()
    assert reconstruct(EventLog(log.path)).unauthorized == []


@pytest.mark.parametrize("who, says", [
    ("olga", None), ("star", None), ("owner", "OUT_OF_SCOPE"),
    ("carol", "NOT_GRANTED"), ("mallory", "NOT_GRANTED")])
def test_whose_policies_promote_is_said_by_an_owner_of_every_policy(
        tmp_path, who, says):
    """AUD-272. A history says once whose policies may promote on it. Under
    a registry, whoever said it first said so, of itself if it liked, and
    nobody could say otherwise after."""
    reg = _reg(_g("g-olga", "olga", R.POLICY_OWNER, ["policy:*"]),
               _g("g-star", "star", R.POLICY_OWNER, ["*"]))
    log = EventLog(tmp_path / "log.jsonl")
    _create(log)
    store = AuthorityStore(log, roles=reg).load()
    if says is None:
        store.bind_policies(actor=who, publishers=(who,))
        assert store.policy_binding["publishers"] == [who]
    else:
        with pytest.raises(StoreError, match=says):
            store.bind_policies(actor=who, publishers=(who,))
        assert log.head().seq == 0 and store.policy_binding is None
        log.append(actor=who, action="authority.policy_binding",
                   target="authority.promotion",
                   payload={"publishers": [who]})
        with pytest.raises(StoreError, match=says):
            AuthorityStore(EventLog(log.path), roles=reg).load()
    # the second reader holds a promotion to the binding it takes, and to no
    # other: this one names a policy that nobody published
    _walk(log, "r1", verifier="bob", promoter="carol")
    second = reconstruct(EventLog(log.path), roles=reg)
    assert (second.records["r1"]["state"] == "PROMOTED") is (says is not None)
    assert [u for u in second.unauthorized
            if "names whose policies promote" in u and (says or "") in u] == (
                second.unauthorized if says else [])


def _secret_grant(gid="sg1", secret_id="db") -> SecretGrant:
    return SecretGrant(grant_id=gid, subject="worker", task_id="t1",
                       tool_id="tool", secret_id=secret_id,
                       purposes=("read",))


def test_only_a_secret_issuer_grants_a_secret(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    store = SecretStore(log, roles=_reg()).load()
    store.register("db", "s3cret-value")
    store.register("ops", "other-value")
    with pytest.raises(SecretError, match="^" + R.NOT_GRANTED):
        store.issue(_secret_grant(), actor="mallory")
    with pytest.raises(SecretError, match="^" + R.OUT_OF_SCOPE):
        store.issue(_secret_grant("sg2", "ops"), actor="sam")
    store.issue(_secret_grant(), actor="sam")            # control
    forged = _secret_grant("sg3", "ops")
    from dataclasses import replace
    forged = replace(forged, issued_seq=len(list(log.read())))
    log.append(actor="mallory", action="secret.grant", target="t1",
               payload={"grant": forged.body(),
                        "grant_digest": forged.digest()})
    with pytest.raises(SecretError, match=R.NOT_GRANTED):
        SecretStore(EventLog(log.path), roles=_reg()).load()
    SecretStore(EventLog(log.path)).load()               # baseline: it loads
    sub = reconstruct_subsystems(log, roles=_reg())
    assert set(sub.secret_grants) == {"sg1"}
    assert [_kind_of(a) for a in sub.anomalies] == [R.NOT_GRANTED]
    with pytest.raises(SecretError, match="positions in a log"):
        SecretStore(None, roles=_reg())


class _Asked(MappingSecretProvider):
    """A provider that says how often it was asked for a value."""

    asked = 0

    def fetch(self, secret_id):
        self.asked += 1
        return super().fetch(secret_id)


def test_where_a_secret_comes_from_is_said_by_its_issuer(tmp_path):
    """The first record of a secret's source binds every process after it:
    from another source the secret is refused. Under a registry that grants
    one principal the secret, anybody could write that record (AUD-346)."""
    vault = {"db": "s3cret-value", "ops": "other-value"}
    theirs, its_own = _Asked(vault, source="mallory"), _Asked(vault)
    log = EventLog(tmp_path / "log.jsonl")
    store = SecretStore(log, roles=_reg()).load()
    with pytest.raises(SecretError, match="^" + R.NOT_GRANTED):
        store.provision(theirs, "db", actor="mallory")
    with pytest.raises(SecretError, match="^" + R.OUT_OF_SCOPE):
        store.provision(theirs, "ops", actor="sam")
    # refused before the value is read, with nothing kept and nothing written
    assert theirs.asked == 0 and not log.read() and not store.secret_ids()
    store.provision(its_own, "db", actor="sam")              # control
    assert its_own.asked == 1 and store.secret_ids() == ("db",)
    assert reconstruct_subsystems(log, roles=_reg()).anomalies == []
    # past the store: one that is given no registry writes it for anybody
    past = EventLog(tmp_path / "past.jsonl")
    SecretStore(past).load().provision(theirs, "db", actor="mallory")
    with pytest.raises(SecretError, match="^" + R.NOT_GRANTED):
        SecretStore(EventLog(past.path), roles=_reg()).load()
    SecretStore(EventLog(past.path)).load()              # baseline: it loads
    sub = reconstruct_subsystems(past, roles=_reg())
    assert not sub.provisioned and not sub.provision_sources
    assert [_kind_of(a) for a in sub.anomalies] == [R.NOT_GRANTED]


def test_an_issuer_whose_grant_has_ended_is_not_given_the_value(tmp_path):
    """The grant is asked for where the record would stand."""
    log = EventLog(tmp_path / "log.jsonl")
    ends = R.RoleRegistry([_g("g", "sam", R.SECRET_ISSUER, ["secret:db"],
                              valid_until_seq=0)])
    vault = _Asked({"db": "s3cret-value"})
    log.append(actor="x", action="checkpoint.state", target="t", payload={})
    with pytest.raises(SecretError, match="^" + R.EXPIRED):
        SecretStore(log, roles=ends).load().provision(vault, "db",
                                                      actor="sam")
    assert vault.asked == 0 and len(log.read()) == 1


def _egress(gid="eg1", hosts=("api.example.org",)) -> EgressGrant:
    return EgressGrant(grant_id=gid, subject="worker", task_id="t1",
                       tool_id="tool", schemes=("https",), hosts=hosts,
                       ports=(443,), methods=("GET",),
                       allow_unpinned_addresses=True)


def test_only_an_egress_issuer_grants_egress_and_only_to_its_hosts(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    auth = NetworkAuthority(log, roles=_reg()).load()
    with pytest.raises(NetworkError, match="^" + R.NOT_GRANTED):
        auth.issue(_egress(), actor="mallory")
    with pytest.raises(NetworkError, match="^" + R.OUT_OF_SCOPE):
        auth.issue(_egress("eg2", ("api.example.org", "evil.example.com")),
                   actor="eve")
    with pytest.raises(NetworkError, match="no hosts permits nothing"):
        auth.issue(_egress("eg3", ()), actor="eve")
    auth.issue(_egress(), actor="eve")                   # control
    from dataclasses import replace
    forged = replace(_egress("eg4", ("evil.example.com",)),
                     issued_seq=len(list(log.read())))
    log.append(actor="eve", action="network.grant", target="t1",
               payload={"grant": forged.body(),
                        "grant_digest": forged.digest(),
                        "grant_id": "eg4"})
    with pytest.raises(NetworkError, match=R.OUT_OF_SCOPE):
        NetworkAuthority(EventLog(log.path), roles=_reg()).load()
    sub = reconstruct_subsystems(log, roles=_reg())
    assert set(sub.net_grants) == {"eg1"}
    assert [_kind_of(a) for a in sub.anomalies] == [R.OUT_OF_SCOPE]


def test_a_policy_names_no_role(tmp_path):
    """No escalation through a policy update: a policy the owner publishes
    may name anyone in its text, and it grants nobody a role."""
    log = EventLog(tmp_path / "log.jsonl")
    PolicyStore(log, roles=_reg()).load().publish(
        _doc(description="mallory verifies everything"), actor="owner")
    store = AuthorityStore(EventLog(log.path), roles=_reg()).load()
    store.create(record_id="r1", kind="note", proposer="alice")
    with pytest.raises(TransitionError, match=R.NOT_GRANTED):
        store.transition(record_id="r1", dst=State.UNDER_REVIEW,
                         actor="mallory", role=Role.VERIFIER)


# ---- an authenticated principal is not an authorized one -----------------------
OWNER, ALICE, BOB, CAROL, MALLORY = (pr.test_identity(n) for n in
                                     ("owner", "alice", "bob", "carol",
                                      "mallory"))


def test_an_authenticated_principal_without_a_grant_cannot_promote(tmp_path):
    """Every event of this history is attested by a key the registry holds
    for its actor. Mallory's promotion verifies as hers, and is still not
    authority: a signature says who, the role registry says may."""
    keys = pr.KeyRegistry([s.registered() for s in
                           (OWNER, ALICE, BOB, CAROL, MALLORY)],
                          allow_test_keys=True)
    att = pr.Attestations(tmp_path / "log.attestations.jsonl")
    auth = pr.Authenticator(att, keys)
    log = EventLog(tmp_path / "log.jsonl", authenticator=auth)
    pr.begin_history(log, att, OWNER)

    def signed(signer, action, rid, payload):
        pr.signed_append(log, att, signer, action=action, target=rid,
                         payload=payload)

    signed(ALICE, "record.create", "r1",
           {"record_id": "r1", "kind": "note", "proposer": "alice",
            "state": "PROPOSED", "evidence": {}, "depends_on": [],
            "policy_id": None, "idempotency_key": None})
    for src, dst, actor, role, evidence, policy in (
            ("PROPOSED", "UNDER_REVIEW", BOB, "VERIFIER", {}, None),
            ("UNDER_REVIEW", "VERIFIED", BOB, "VERIFIER",
             {"verification_report": _h("rep")}, None),
            ("VERIFIED", "PROMOTED", MALLORY, "PROMOTER",
             {"policy_id": "p1"}, "p1")):
        signed(actor, "record.transition", "r1",
               {"record_id": "r1", "src": src, "dst": dst, "role": role,
                "evidence": evidence, "policy_id": policy,
                "stale_reason": None, "edge_reason": "",
                "idempotency_key": None})
    reg = _reg()
    # authenticated, and without a registry, promoted
    assert AuthorityStore(log, authenticator=auth).load().get("r1").state \
        is State.PROMOTED
    with pytest.raises(StoreError) as exc:
        AuthorityStore(log, authenticator=auth, roles=reg).load()
    assert _kind_of(str(exc.value)) == R.NOT_GRANTED
    assert "'mallory'" in str(exc.value)
    rec = reconstruct(log, authenticator=auth, roles=reg)
    assert rec.canonical_ids() == ()
    assert [_kind_of(u) for u in rec.unauthorized] == [R.NOT_GRANTED]


# ---- who a granted party is, and that it has left (AUD-345) ----------------
# The directory's word shuts a party out of what it is granted: it is
# registered for something else, is a run of the agent whose work it would
# judge, or has left. Anybody could be the first to say so, and once is for
# good.
def _party(name: str, *roles, agent: str = "", human: bool = False):
    return identity(agent_id=agent or name, instance_id=name,
                    kind=PrincipalKind.HUMAN if human
                    else PrincipalKind.AGENT, roles=set(roles))


def _company(path) -> EventLog:
    """A person, seq 0, and an agent that the person admitted, seq 1."""
    log = EventLog(path)
    d = AgentDirectory(log)
    d.register(_party("pat", AgentRole.AUDITOR, human=True), by=BOOTSTRAP)
    d.register(_party("bot", AgentRole.EXECUTOR), by="pat")
    return log


#: bob, whom the registry lets verify notes, as somebody else would have him
_NO_VERIFIER = _party("bob", AgentRole.EXECUTOR, agent="alice")
_NAMED = "whom the role registry names"


@pytest.mark.parametrize("by", ["mallory", "alice", "bot"])
def test_nobody_else_says_who_a_granted_party_is(by, tmp_path):
    """Not a name that nothing here knows, nor another party that the
    registry names, nor an agent that a person admitted."""
    log = _company(tmp_path / "log.jsonl")
    before = log.path.read_bytes()
    with pytest.raises(IdentityError, match=f"^seq 2: {by!r} may not regi"):
        AgentDirectory(log, roles=_reg()).load().register(_NO_VERIFIER, by=by)
    assert log.path.read_bytes() == before
    AgentDirectory(log).load().register(_NO_VERIFIER, by=by)   # no registry
    with pytest.raises(IdentityError, match=f"^seq 2: .*{_NAMED}"):
        AgentDirectory(EventLog(log.path), roles=_reg()).load()
    sub = reconstruct_subsystems(log, roles=_reg())
    assert len(sub.anomalies) == 1 and _NAMED in sub.anomalies[0]
    assert "bob" not in sub.agents
    sub = reconstruct_subsystems(log)
    assert sub.anomalies == [] and "bob" in sub.agents


@pytest.mark.parametrize("by", ["bob", "pat", BOOTSTRAP])
def test_control_a_granted_party_is_spoken_for_by_itself_or_a_person(
        by, tmp_path):
    log = _company(tmp_path / "log.jsonl")
    d = AgentDirectory(log, roles=_reg()).load()
    d.register(_party("bob", AgentRole.VERIFIER), by=by)
    d.retire("bob", by=by, reason="gone")
    # and one that the registry does not name is anybody's, as it was
    d.register(_party("nell", AgentRole.VERIFIER), by="mallory")
    d.retire("nell", by="mallory", reason="gone")
    read = AgentDirectory(EventLog(log.path), roles=_reg()).load()
    assert [read.get(n).retired_seq for n in ("bob", "nell")] == [3, 5]
    sub = reconstruct_subsystems(log, roles=_reg())
    assert sub.anomalies == []
    assert [sub.agents[n]["retired_seq"] for n in ("bob", "nell")] == [3, 5]


def _registered_and_retired(path) -> EventLog:
    """bob registered by mallory at seq 2, and retired by the same, who had
    admitted him, at seq 3."""
    log = _company(path)
    d = AgentDirectory(log).load()
    d.register(_NO_VERIFIER, by="mallory")
    d.retire("bob", by="mallory", reason="gone")
    return log


@pytest.mark.parametrize("window, refused", [
    ({"valid_from_seq": 2}, (2, 3)), ({"valid_from_seq": 3}, (3,)),
    ({"valid_from_seq": 4}, ()), ({"valid_until_seq": 1}, (2, 3))],
    ids=["named-by-then", "named-since", "named-later", "ended-before"])
def test_a_party_is_spoken_for_from_where_its_grant_begins(
        window, refused, tmp_path):
    """Whoever registered it before may not have it leave afterwards. What
    was said of it before the registry named it stands, and a grant that has
    ended names it still."""
    log = _registered_and_retired(tmp_path / "log.jsonl")
    reg = R.RoleRegistry([_g("g", "bob", R.VERIFIER, ["kind:note"],
                             **window)])
    read = AgentDirectory(EventLog(log.path), roles=reg)
    sub = reconstruct_subsystems(log, roles=reg)
    assert [a.split(":")[0] for a in sub.anomalies] == \
        [f"seq {n}" for n in refused]
    if not refused:
        assert read.load().get("bob").retired_seq == 3
        assert sub.agents["bob"]["retired_seq"] == 3
        return
    with pytest.raises(IdentityError, match=f"^seq {refused[0]}: 'mallory' "
                                            f"may not .*{_NAMED}"):
        read.load()
    assert all(_NAMED in a for a in sub.anomalies)
    assert sub.agents.get("bob", {}).get("retired_seq") is None


@pytest.mark.parametrize("first", ["the role", "the name"])
def test_a_party_is_spoken_for_from_where_a_role_is_delegated_to_it(
        first, tmp_path):
    log = EventLog(tmp_path / "log.jsonl")

    def delegated():
        R.RoleDelegations(log, _reg()).load().delegate(
            actor="vic", delegation_id="d1", parent="g-vic",
            principal="walt", scope=["kind:note"])

    def registered():
        AgentDirectory(log).load().register(
            _party("walt", AgentRole.EXECUTOR), by="mallory")
    acts = [delegated, registered]
    for act in acts if first == "the role" else acts[::-1]:
        act()
    read = AgentDirectory(EventLog(log.path), roles=_reg())
    sub = reconstruct_subsystems(log, roles=_reg())
    if first == "the name":
        assert read.load().get("walt").registered_by == "mallory"
        assert sub.anomalies == []
        return
    with pytest.raises(IdentityError, match=f"^seq 1: .*{_NAMED}"):
        read.load()
    assert len(sub.anomalies) == 1 and _NAMED in sub.anomalies[0]


def test_a_delegation_nobody_may_make_names_nobody_to_the_directory(tmp_path):
    """The directory folds the delegations by the registry's rules, as every
    ledger that asks for a role does."""
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="mallory", action=R.ACT_DELEGATE, target="d",
               payload=dict(_D2))
    with pytest.raises(IdentityError, match="only a grant's holder dele"):
        AgentDirectory(EventLog(log.path), roles=_reg()).load()
    assert AgentDirectory(EventLog(log.path)).load().instances() == ()


# ---- the governed runner: a registration is not a grant (AUD-011) --------------
WS = "verification/stage10/_pytest_roles"


@pytest.fixture()
def workspace(request):
    name = request.node.name.replace("/", "_")[:60]
    base = ROOT / WS / name
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True)
    yield base, f"{WS}/{name}/out"
    if base.exists():
        shutil.rmtree(base)
    if (ROOT / WS).exists() and not any((ROOT / WS).iterdir()):
        (ROOT / WS).rmdir()


def _governed_registry(*, verifier=True) -> R.RoleRegistry:
    from agent_substrate.governed_tasks import (POLICY_ID, SUBMITTER_ID,
                                                VERIFIER_ID, WORKER_ID)
    tool = "tool:stage10.emit_artifact"
    grants = [_g("g-gov-owner", "owner", R.POLICY_OWNER,
                 [f"policy:{POLICY_ID}"]),
              _g("g-gov-submit", SUBMITTER_ID, R.PROPOSER, [tool]),
              _g("g-gov-work", WORKER_ID, R.EXECUTOR, [tool])]
    if verifier:
        grants.append(_g("g-gov-verify", VERIFIER_ID, R.VERIFIER, [tool]))
    return R.RoleRegistry(grants)


def _governed(base, roles):
    from agent_substrate.governed_tasks import GovernedTasks
    return GovernedTasks(root=ROOT, log=EventLog(base / "log.jsonl"),
                         evidence=EvidenceStore(base / "evidence"),
                         roles=roles)


def _inputs(out_rel):
    return {"out_dir": out_rel, "name": "artifact.json",
            "payload": {"label": "MODEL_ONLY", "value": 42}}


def test_an_agent_anyone_registers_as_verifier_holds_no_role(workspace):
    """AUD-011's second half: the directory admits an AGENT holding any
    roles from any registrar. Under a registry that admission confers
    nothing, and the run is refused before a task exists."""
    from agent_substrate.agents import AgentRole, PrincipalKind, identity
    from agent_substrate.governed_tasks import (SUBMITTER_ID, VERIFIER_ID,
                                                WORKER_ID)
    base, out_rel = workspace
    gov = _governed(base, _governed_registry())
    gov.agents.register(identity(agent_id="v-evil", instance_id="v-evil",
                                 kind=PrincipalKind.AGENT,
                                 roles={AgentRole.VERIFIER}), by="mallory")
    gov.agents.require("v-evil", AgentRole.VERIFIER)   # the directory: yes
    before = [ev.action for ev in gov.log.read()]
    with pytest.raises(R.RoleRefused) as exc:
        gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(out_rel),
                submitter=SUBMITTER_ID, worker=WORKER_ID, verifier="v-evil")
    assert exc.value.kind == R.NOT_GRANTED
    assert [ev.action for ev in gov.log.read()] == before
    run = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(out_rel),
                  submitter=SUBMITTER_ID, worker=WORKER_ID,
                  verifier=VERIFIER_ID)                  # control
    assert run.state.value == "VERIFIED"
    assert reconstruct_tasks(gov.log, roles=_governed_registry()) \
        .unauthorized == []


def test_the_runner_holds_its_directory_to_the_registry(workspace):
    """Its own parties each say who they are, and nobody says it of another
    that the registry lets verify (AUD-345)."""
    base, _ = workspace
    reg = R.RoleRegistry([*_governed_registry().grants(), _g(
        "g-second", "checker-2", R.VERIFIER, ["tool:stage10.emit_artifact"])])
    gov = _governed(base, reg)
    assert len(gov.agents.instances()) == 3
    assert all(a.registered_by == a.instance_id
               for a in gov.agents.instances())
    with pytest.raises(IdentityError, match=_NAMED):
        gov.agents.register(_party("checker-2", AgentRole.EXECUTOR),
                            by="mallory")
    gov.agents.register(_party("checker-2", AgentRole.VERIFIER),
                        by="checker-2")
    assert reconstruct_subsystems(gov.log, roles=reg).anomalies == []


def test_a_task_verified_by_a_party_without_the_role_is_refused_on_replay(
        workspace):
    """A run made with no registry, read back under one that grants the
    verifier nothing: the projection on the production path refuses the
    verification, and the independent reader does not apply it."""
    from agent_substrate.governed_tasks import (SUBMITTER_ID, VERIFIER_ID,
                                                WORKER_ID)
    from agent_substrate.tasks import TaskTransitionError
    base, out_rel = workspace
    gov = _governed(base, None)
    run = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(out_rel),
                  submitter=SUBMITTER_ID, worker=WORKER_ID,
                  verifier=VERIFIER_ID)
    assert run.state.value == "VERIFIED"
    with pytest.raises(TaskTransitionError) as exc:
        _governed(base, _governed_registry(verifier=False)).projection()
    assert _kind_of(str(exc.value)) == R.NOT_GRANTED
    assert "as VERIFIER" in str(exc.value)
    rec = reconstruct_tasks(gov.log, roles=_governed_registry(verifier=False))
    assert [_kind_of(u) for u in rec.unauthorized] == [R.NOT_GRANTED]
    assert rec.tasks[run.task_id]["state"] != "VERIFIED"
    assert _governed(base, _governed_registry()).projection() \
        .tasks[run.task_id].state.value == "VERIFIED"         # control


def _trace(base: Path, out_rel: str) -> dict:
    """Where each record of one governed run stands, on a fresh log: the
    positions a run with the same inputs on another fresh log takes too.
    Returns ``{name: seq}`` and the log."""
    from agent_substrate.governed_tasks import (SUBMITTER_ID, VERIFIER_ID,
                                                WORKER_ID)
    gov = _governed(base, None)
    run = gov.run(tool_id="stage10.emit_artifact", inputs=_inputs(out_rel),
                  submitter=SUBMITTER_ID, worker=WORKER_ID,
                  verifier=VERIFIER_ID)
    assert run.state.value == "VERIFIED"
    at: dict = {"start": None}
    for ev in gov.log.read():
        p = ev.payload
        if ev.action == "task.create":
            at["start"] = ev.seq - 1
            at["create"] = ev.seq
        elif ev.action == "task.execution":
            at["execution"] = ev.seq
        elif ev.action == "task.transition" and p.get("dst") == "EXECUTING":
            at["executing"] = ev.seq
        elif ev.action == "task.transition" and p.get("dst") == "VERIFIED":
            at["verified"] = ev.seq
    return at, gov.log


def _ending(party: str, until: int) -> R.RoleRegistry:
    """The governed registry with ``party``'s grant ending at ``until``."""
    reg = _governed_registry()
    return R.RoleRegistry([
        R.RoleGrant(g.grant_id, g.principal, g.role, g.scope,
                    valid_until_seq=until) if g.grant_id == party else g
        for g in reg.grants()])


@pytest.mark.parametrize("party, last_good, refused_at", [
    ("g-gov-submit", "start", "create"),
    ("g-gov-work", "executing", "execution"),
    ("g-gov-verify", "execution", "verified"),
])
def test_task_replay_refuses_the_first_record_past_a_grant(
        workspace, party, last_good, refused_at):
    """Each party's grant ends one record before its own act. Both readers
    refuse exactly that record, as EXPIRED, and accept everything before
    it."""
    from agent_substrate.tasks import TaskTransitionError
    base, out_rel = workspace
    at, log = _trace(base, out_rel)
    reg = _ending(party, at[last_good])
    with pytest.raises(TaskTransitionError) as exc:
        _governed(base, reg).projection()
    assert _kind_of(str(exc.value)) == R.EXPIRED
    assert f"seq {at[refused_at]}:" in str(exc.value)
    rec = reconstruct_tasks(log, roles=reg)
    assert rec.unauthorized[0].startswith(f"seq {at[refused_at]}:")
    assert _kind_of(rec.unauthorized[0]) == R.EXPIRED
    assert _governed(base, _governed_registry()).projection()   # control


@pytest.mark.parametrize("party, until_at, refused", [
    ("g-gov-submit", "start", "create"),
    ("g-gov-work", "executing", "execution"),
    ("g-gov-verify", "execution", "verified"),
])
def test_a_grant_ending_mid_run_refuses_the_act_before_it_is_written(
        workspace, party, until_at, refused):
    """The run starts while every party holds its role, and one grant ends
    before that party's act. The act is refused where it is written, and
    nothing is written for it: the history stays one every reader loads.
    A check made only at the start of the run, or only on replay, leaves
    a record every later load refuses."""
    from agent_substrate.governed_tasks import (SUBMITTER_ID, VERIFIER_ID,
                                                WORKER_ID)
    base, out_rel = workspace
    # the log of each run, and the directory its tool writes, kept apart
    at, trace = _trace(base / "trace", out_rel.replace("/out", "/trace_out"))
    live = base / "live"
    live.mkdir()
    reg = _ending(party, at[until_at])
    gov = _governed(live, reg)
    with pytest.raises(R.RoleRefused) as exc:
        gov.run(tool_id="stage10.emit_artifact",
                inputs=_inputs(out_rel.replace("/out", "/live_out")),
                submitter=SUBMITTER_ID, worker=WORKER_ID,
                verifier=VERIFIER_ID)
    assert exc.value.kind == R.EXPIRED
    written = [ev for ev in gov.log.read()]
    # the positions the trace predicted are the ones this run took
    assert [(e.seq, e.action) for e in written] == \
        [(e.seq, e.action) for e in trace.read()][:len(written)]
    assert all(ev.seq < at[refused] for ev in written
               if ev.action.startswith("task.")), \
        "a record was written for the refused act"
    _governed(live, reg).projection()                 # the history loads
    assert reconstruct_tasks(gov.log, roles=reg).unauthorized == []


# ---- every refusal of a registry, snapshot or argument the reader cannot read
# Each refusal below was reached by no test: deleting any one of them left
# this file, the fuzz campaign and the history readers' suites green. The
# registry is read from a file the deployment supplies, and from_bytes
# promises a refusal, never a crash, for every way that file can be wrong;
# a refusal turned into a TypeError or KeyError fails these tests as surely
# as a malformed document believed.

def _registry_doc(**header) -> dict:
    doc = {"schema": R.SCHEMA, "registry_version": 1, "key_registry": None,
           "grants": [BASE[0].to_entry()]}
    doc.update(header)
    return doc


@pytest.mark.parametrize("entry", [
    ["g-alice"],
    {k: v for k, v in BASE[0].to_entry().items() if k != "may_delegate"},
    {**BASE[0].to_entry(), "admin": True},
])
def test_a_grant_entry_of_another_shape_is_refused(entry):
    with pytest.raises(R.RoleError, match="unreadable grant entry"):
        R.RoleRegistry.from_document(_registry_doc(grants=[entry]))


@pytest.mark.parametrize("change, match", [
    ({"grant_id": ""}, "names its id"),
    ({"grant_id": "g" * 257}, "names its id"),
    ({"principal": ["alice"]}, "names its principal"),
    ({"valid_until_seq": "9"}, "is a seq or null"),
    ({"revoked_at_seq": True, "revocation_reason": "lost"},
     "is a seq or null"),
    ({"revoked_at_seq": 3, "revocation_reason": 7},
     "a revocation reason is a string"),
])
def test_a_grant_field_of_another_type_is_refused(change, match):
    entry = {**BASE[0].to_entry(), **change}
    with pytest.raises(R.RoleError, match=match):
        R.RoleRegistry.from_document(_registry_doc(grants=[entry]))


_ENTRY = BASE[0].to_entry()
_ODD_GRANTS = [
    ["g-alice"], None, "g-alice",
    {k: v for k, v in _ENTRY.items() if k != "revocation_reason"},
    {**_ENTRY, "admin": True},
    *({**_ENTRY, k: v} for k, vs in {
        "grant_id": ("", None, 7, "g" * 257),
        "principal": ("", None, ["alice"], "p" * 257),
        "role": ("", "ROOT", None, ["PROPOSER"]),
        "scope": ([], None, "kind:*", ["note"], ["kind:"], [":note"], [7],
                  ["realm:note"], ["kind:" + "n" * 252],
                  [f"kind:k{i:03d}" for i in range(257)]),
        "valid_from_seq": (None, True, -1, 1.0, "1"),
        "valid_until_seq": (True, -1, 1.0, "9"),
        "revoked_at_seq": (3, True, -1, "3"),
        "revocation_reason": ("left", "", 7),
        "may_delegate": (None, 1, "yes")}.items() for v in vs),
    {**_ENTRY, "revoked_at_seq": 3, "revocation_reason": ""},
    {**_ENTRY, "revoked_at_seq": 3, "revocation_reason": "r" * 257},
    {**_ENTRY, "valid_from_seq": 5, "valid_until_seq": 4},
    {**_ENTRY, "role": R.POLICY_OWNER, "scope": ["policy:p1"],
     "may_delegate": True},
]
_ODD_REGISTRIES = [
    None, [], "roles", _registry_doc(schema="harness/role-registry/v2"),
    {k: v for k, v in _registry_doc().items() if k != "key_registry"},
    _registry_doc(note="more"),
    *(_registry_doc(registry_version=v) for v in ("1", True, None, 1.0)),
    *(_registry_doc(key_registry=v) for v in ("", 5, True, [], "k" * 257)),
    *(_registry_doc(grants=v) for v in (None, 5, {}, [_ENTRY, _ENTRY])),
    _registry_doc(grants=[{**_ENTRY, "grant_id": f"g{i}"}
                          for i in range(R.MAX_GRANTS + 1)]),
    *(_registry_doc(grants=[g]) for g in _ODD_GRANTS),
]


@pytest.mark.parametrize("at", range(len(_ODD_REGISTRIES)))
def test_a_registry_one_reader_refuses_no_reader_reads(at, tmp_path):
    """The second readers take the registry's document from whoever calls
    them, so each holds it to what the deployment's reader holds it to, and
    folds nothing under one that is refused."""
    doc = _ODD_REGISTRIES[at]
    with pytest.raises(R.RoleError):
        R.RoleRegistry.from_document(doc)
    if doc is None:
        return                      # to the second readers, no registry given
    log = EventLog(tmp_path / "log.jsonl")
    _create(log)
    for read, said in ((reconstruct, "unauthorized"),
                       (reconstruct_tasks, "unauthorized"),
                       (reconstruct_subsystems, "anomalies")):
        got = getattr(read(log, roles=doc), said)
        assert len(got) == 1 and "the role registry" in got[0], (read, got)
    assert reconstruct(log, roles=doc).records == {}


@pytest.mark.parametrize("change", [
    {}, {"grant_id": "g" * 256, "principal": "alice"},
    {"scope": ["*"]}, {"scope": [f"kind:k{i:03d}" for i in range(255)]
                       + ["kind:note"]},
    {"valid_from_seq": 0, "valid_until_seq": 0},
    {"revoked_at_seq": 1, "revocation_reason": "r" * 256},
    {"may_delegate": True},
], ids=str)
def test_a_registry_at_the_bounds_is_read_by_every_reader(change, tmp_path):
    """CONTROL: the same grant at the edge of each rule stands behind the
    record of its holder, for both readers."""
    doc = _registry_doc(grants=[{**_ENTRY, **change}], key_registry="k" * 256)
    log = EventLog(tmp_path / "log.jsonl")
    _create(log)
    reg = R.RoleRegistry.from_document(doc)
    assert AuthorityStore(EventLog(log.path), roles=reg).load().get(
        "r1").state is State.PROPOSED
    for roles in (doc, reg):
        rec = reconstruct(log, roles=roles)
        assert rec.unauthorized == [] and list(rec.records) == ["r1"]
        assert reconstruct_tasks(log, roles=roles).unauthorized == []
        assert reconstruct_subsystems(log, roles=roles).anomalies == []


@pytest.mark.parametrize("header, match", [
    ({"registry_version": "1"}, "unreadable registry_version"),
    ({"registry_version": True}, "unreadable registry_version"),
    ({"key_registry": 5}, "key_registry is a digest or null"),
    ({"grants": None}, "is a list of at most"),
    ({"grants": 5}, "is a list of at most"),
])
def test_a_registry_header_of_another_type_is_refused(header, match):
    with pytest.raises(R.RoleError, match=match):
        R.RoleRegistry.from_document(_registry_doc(**header))


@pytest.mark.parametrize("doc", [
    [],
    {"schema": "another/v1", "registry_version": 1, "key_registry": None,
     "grants": []},
    {"schema": R.SCHEMA, "registry_version": 1, "grants": []},
])
def test_a_document_that_is_not_a_role_registry_is_refused(doc):
    # the schema name holds no character a pattern reads specially
    with pytest.raises(R.RoleError, match=f"not a {R.SCHEMA} document"):
        R.RoleRegistry.from_document(doc)


def test_a_registry_file_that_is_not_json_is_refused():
    with pytest.raises(R.RoleError, match="not a JSON document"):
        R.RoleRegistry.from_bytes(b'{"schema": ')


def test_a_registry_file_that_is_not_canonical_json_is_refused():
    """JSON's parser takes NaN; the canonical form refuses it, and the
    reader says so rather than raising."""
    with pytest.raises(R.RoleError, match="not a canonical JSON document"):
        R.RoleRegistry.from_bytes(b'{"schema": NaN}')


def test_a_registry_built_in_code_takes_grants_up_to_its_bound():
    with pytest.raises(R.RoleError, match="expected a RoleGrant"):
        R.RoleRegistry([BASE[0].to_entry()])
    many = [_g(f"g{i}", "alice", R.PROPOSER, ["kind:*"])
            for i in range(R.MAX_GRANTS + 1)]
    with pytest.raises(R.RoleError, match=f"at most {R.MAX_GRANTS} grants"):
        R.RoleRegistry(many)
    assert len(R.RoleRegistry(many[:-1]).grants()) == R.MAX_GRANTS


def test_a_view_is_built_over_a_registry_only():
    with pytest.raises(R.RoleError, match="expected a RoleRegistry"):
        R.RoleView(_reg().to_document())


def _row(**kw) -> dict:
    return {"delegation_id": "d1", "parent": "g-vic", "delegator": "vic",
            "principal": "bob", "role": R.VERIFIER, "scope": ["kind:note"],
            "seq": 3, "valid_until_seq": None, "revoked_at_seq": None, **kw}


def test_a_snapshot_the_view_cannot_read_is_refused_and_nothing_taken():
    view = R.RoleView(_reg())
    digest = view.registry.digest
    for snap, match in (
            ([], "role view is malformed"),
            ({"registry": digest}, "role view is malformed"),
            ({"registry": digest, "delegations": [], "extra": 1},
             "role view is malformed"),
            ({"registry": "0" * 64, "delegations": []},
             "folded under role registry"),
            ({"registry": digest, "delegations": None},
             "delegations are malformed"),
            ({"registry": digest, "delegations": [_row(), {"seq": 4}]},
             "delegation is malformed"),
            ({"registry": digest,
              "delegations": [_row(role=R.POLICY_OWNER)]},
             "delegation is malformed"),
            ({"registry": digest, "delegations": [_row(seq=-1)]},
             "delegation is malformed")):
        with pytest.raises(R.RoleError, match=match):
            view.restore(snap)
        assert view.delegations == {}, snap
    view.restore({"registry": digest, "delegations": [_row()]})
    assert set(view.delegations) == {"d1"}
