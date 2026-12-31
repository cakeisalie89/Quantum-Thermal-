"""The anchored projections, written by several writers on one log (Wave B).

The memory store's search (tests/test_agent_memory.py, the lifecycle from
several writers) held one projection to a full load after every operation.
These hold the others that decide against the history they write onto: the
capability ledger, the policy store, the agent directory, the scheduler, the
authority store, the idempotency ledger, the proposal ingress, the egress
authority, the secret store, the research ledger, the inference gateway
and the role delegations.

Three writers, each a projection of its own on one log, write a history
between them; each catches up from its anchor when it writes and when it is
asked, along the anchored route or the full read, and reopens. After every
operation:

  * every writer holds what a load of the history up to its own position
    holds, read past its public view;
  * a write by a writer, behind the log or not, decides and writes exactly
    what a projection just loaded from a copy of the log decides and writes
    beside it -- so a writer behind the log decides as the log as it is
    decides (AUD-095, AUD-096, AUD-097, AUD-100), and a refusal costs the
    log nothing but the record a refusal is designed to leave;
  * the second reader agrees with a fresh load of the whole history;
  * a receipt the ingress never writes, closing a history, is refused by
    both readers (AUD-104, AUD-105);
  * a result made VERIFIED past the authority store, closing a history,
    grounds an observation in neither reader (AUD-111);
  * a record the inference gateway's parse refuses, closing a history, is
    refused by both readers (AUD-114);
  * a role record the role delegations refuse to read, closing a history,
    is refused by both readers (AUD-117).

The histories are Hypothesis's, derandomized: each search runs the same 200
histories on every machine.
"""
from __future__ import annotations

import collections
import copy
import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate import netauth as N  # noqa: E402
from agent_substrate import proposals as PR  # noqa: E402
from agent_substrate import roles as RL  # noqa: E402
from agent_substrate.agents import (  # noqa: E402
    BOOTSTRAP, AgentDirectory, AgentError, AgentRole, PrincipalKind, identity,
)
from agent_substrate.authority import (  # noqa: E402
    Role, State, TransitionError, allowed_targets, find_edge,
)
from agent_substrate.canonical import digest  # noqa: E402
from agent_substrate.capability import (  # noqa: E402
    Action, CapabilityError, CapabilityLedger, issue,
)
from agent_substrate.events import ChainState, EventLog  # noqa: E402
from agent_substrate.idempotency import (  # noqa: E402
    ACT_BIND, IdempotencyError, IdempotencyLedger,
)
from agent_substrate.policy import (  # noqa: E402
    ANY, Effect, PolicyError, PolicyRequest, PolicyStore, document, rule,
)
from agent_substrate.reconstruct import (  # noqa: E402
    compare, compare_bindings, compare_subsystems, reconstruct,
    reconstruct_subsystems,
    reconstruct_tasks,
)
from agent_substrate.scheduler import (  # noqa: E402
    FailureClass, JobState, Scheduler, SchedulerError,
)
from agent_substrate.store import AuthorityStore, StoreError  # noqa: E402

_WRITERS = 3


# ==========================================================================
# THE HARNESS
# ==========================================================================
def _bytes(path) -> bytes:
    return path.read_bytes() if path.exists() else b""


def _lines(path) -> int:
    return len(_bytes(path).splitlines())


def _records(path, start) -> list:
    """What the log holds from line ``start`` on, as written: who, what,
    on what, with what."""
    lines = _bytes(path).splitlines()
    return [(r["actor"], r["action"], r["target"], r["payload"])
            for r in map(json.loads, lines[start:])]


def _copy(path, scratch):
    """A copy of the log and its witness, for a projection to decide on
    beside the writer."""
    scratch.mkdir()
    for f in (path, path.with_suffix(path.suffix + ".head")):
        if f.exists():
            shutil.copy(f, scratch / f.name)
    return scratch / path.name


def _through(path, seq) -> EventLog:
    """The history up to ``seq`` alone: the log's first records, with a
    witness naming the last of them."""
    cut = path.parent / f"through-{seq}" / path.name
    cut.parent.mkdir()
    lines = path.read_bytes().split(b"\n")[:seq + 1] if seq >= 0 else []
    cut.write_bytes(b"".join(line + b"\n" for line in lines))
    log = EventLog(cut)
    if seq >= 0:
        head = json.loads(lines[-1])
        log._write_head(ChainState(seq, head["hash"]))
    return log


def _ops(kinds, weights, first):
    """Histories of 6 to 24 operations, the first of kind ``first``, the
    rest drawn by ``weights``."""
    from hypothesis import strategies as st
    pool = st.sampled_from([k for k, n in weights.items()
                            for _ in range(n)])
    rest = st.lists(pool.flatmap(kinds.__getitem__), min_size=5,
                    max_size=23)
    return st.tuples(kinds[first], rest).map(lambda t: [t[0], *t[1]])


def _house_ops(st) -> dict:
    """Catching up, along either route, and reopening: what every search
    interleaves with its writes."""
    w = st.integers(0, _WRITERS - 1)
    return {"catch_up": st.tuples(st.just("catch_up"), w,
                                  st.sampled_from(("anchored", "full"))),
            "reopen": st.tuples(st.just("reopen"), w)}


class _Search:
    """One projection's search. A subclass says how to build, read, write
    and catch one up; :meth:`run` is the same for all twelve, the
    ingress's, the research ledger's, the gateway's and the role
    delegations' closing a history with one step more."""

    #: What a refusal raises.
    refusal: tuple = ()
    #: What a refusal may write: none, or the record of the refusal itself
    #: where that is the design (the scheduler's gate records a denial).
    refusal_records: tuple = ()

    def make(self, log):
        raise NotImplementedError

    def setup(self, path) -> None:
        """The history every example starts from."""

    def held(self, p) -> dict:
        raise NotImplementedError

    def position(self, p) -> int:
        raise NotImplementedError

    def resolve(self, op, fresh):
        """``op`` with what it names bound against a projection just
        loaded, so that writes are made and not only refused."""
        return op

    def write(self, p, op) -> None:
        raise NotImplementedError

    def catch_up(self, p, route) -> None:
        raise NotImplementedError

    def agree(self, fresh, sub, path) -> None:
        """The second reader's reconstruction ``sub`` against ``fresh``."""
        raise NotImplementedError

    def load(self, path):
        return self.make(EventLog(path)).load()

    def second(self, path):
        """The second reader's reconstruction of the history at ``path``."""
        return reconstruct_subsystems(EventLog(path))

    def refused(self, p, op) -> bool:
        try:
            self.write(p, op)
        except self.refusal:
            return True
        return False

    def held_through(self, path, seq, cache) -> dict:
        if seq not in cache:
            cache[seq] = self.held(self.make(_through(path, seq)).load())
        return cache[seq]

    def run(self, d, ops) -> collections.Counter:
        path = d / "log.jsonl"
        self.setup(path)
        writers = [self.load(path) for _ in range(_WRITERS)]
        cache: dict = {}
        fresh, read = self.load(path), _bytes(path)
        n: collections.Counter = collections.Counter()
        for i, op in enumerate(ops):
            kind, w = op[0], op[1]
            if kind == "catch_up":
                self.catch_up(writers[w], op[2])
                n["catch_ups"] += 1
            elif kind == "reopen":
                writers[w] = self.load(path)
                n["reopens"] += 1
            else:
                start = _lines(path)
                beside = self.load(_copy(path, d / f"beside-{i}"))
                op = self.resolve(op, beside)
                expect = (self.refused(beside, op),
                          _records(beside.log.path, start))
                behind = self.position(writers[w]) < start - 1
                refused = self.refused(writers[w], op)
                wrote = _records(path, start)
                if refused:
                    assert all(r[1] in self.refusal_records
                               for r in wrote), op
                assert (refused, wrote) == expect, op
                n["writes"] += 1
                n["refused"] += refused
                n["behind"] += behind
            for p in writers:
                assert self.held(p) == self.held_through(
                    path, self.position(p), cache), op
            now = _bytes(path)
            if now == read:
                continue                  # nothing written: nothing to read
            fresh, read = self.load(path), now
            self.agree(fresh, self.second(path), path)
        for p in writers:
            self.catch_up(p, "anchored")
            assert self.held(p) == self.held(fresh)
        return n


def _search(tmp_path_factory, search, history,
            fixed=()) -> collections.Counter:
    """Run ``search`` over the histories in ``fixed``, then over the
    derandomized ``history``; the totals of what its histories did."""
    from hypothesis import HealthCheck, given, settings
    totals: collections.Counter = collections.Counter()
    for ops in fixed:
        for k, v in search.run(tmp_path_factory.mktemp("writers"),
                               ops).items():
            totals[k] += v

    @settings(max_examples=200, deadline=None, derandomize=True,
              database=None, suppress_health_check=[HealthCheck.too_slow])
    @given(ops=history)
    def run(ops):
        for k, v in search.run(tmp_path_factory.mktemp("writers"),
                               ops).items():
            totals[k] += v

    run()
    return totals


# ==========================================================================
# THE CAPABILITY LEDGER
#
# Grants minted by the root issuer and by others, for terms bounded and
# not; delegated by their holders and by others, narrower and not, from
# grants issued, revoked and expired since a writer last read; revoked by
# their issuers, by the root and by others.
# ==========================================================================
_C_IDS = ("c0", "c1", "c2", "c3", "c4", "c5", "c6")
_C_WHO = ("root", "ann", "bob")
_C_SCOPE = ("verification/stage10",)
_C_NARROW = ("verification/stage10/sub",)


def _c_cap(cid, subject, narrow=False):
    return issue(capability_id=cid, subject=subject,
                 action=Action.READ_PATHS, task_id="t1",
                 scope=_C_NARROW if narrow else _C_SCOPE, issued_seq=1)


def _c_history():
    from hypothesis import strategies as st
    w, cid, who = (st.integers(0, _WRITERS - 1), st.sampled_from(_C_IDS),
                   st.sampled_from(_C_WHO))
    held = st.integers(0, 4)
    kinds = {
        "issue": st.tuples(st.just("issue"), w, cid, who,
                           st.sampled_from(("root", "root", "root", "ann")),
                           st.sampled_from((None, None, None, 4))),
        "delegate": st.tuples(st.just("delegate"), w, cid, held, who,
                              st.sampled_from(("the holder",) * 5 + _C_WHO),
                              st.booleans()),
        "revoke": st.tuples(st.just("revoke"), w, held,
                            st.sampled_from(("the issuer", "the issuer")
                                            + _C_WHO)),
        **_house_ops(st),
    }
    return _ops(kinds, {"issue": 4, "delegate": 3, "revoke": 2,
                        "catch_up": 2, "reopen": 1}, "issue")


class _Capabilities(_Search):
    refusal = (CapabilityError,)

    def make(self, log):
        return CapabilityLedger(log)

    def setup(self, path) -> None:
        CapabilityLedger(EventLog(path)).load().anoint(actor="root")

    def held(self, p) -> dict:
        return {"issued": {k: v.body() for k, v in sorted(p._issued.items())},
                "issued_by": dict(sorted(p._issued_by.items())),
                "revoked": sorted(p._revoked),
                "root": (p._root, p._root_seq), "at": p._at_seq,
                "position": (p._folded_through, p._folded_hash)}

    def position(self, p) -> int:
        return p._folded_through

    def resolve(self, op, fresh):
        ids = sorted(fresh._issued)

        def pick(i):
            return ids[i % len(ids)] if ids else _C_IDS[i % len(_C_IDS)]

        kind = op[0]
        if kind == "delegate":
            _, w, cid, i, subject, actor, narrow = op
            parent = pick(i)
            if actor == "the holder":
                cap = fresh._issued.get(parent)
                actor = cap.subject if cap is not None else _C_WHO[0]
            return (kind, w, cid, parent, subject, actor, narrow)
        if kind == "revoke":
            _, w, i, actor = op
            cid = pick(i)
            if actor == "the issuer":
                actor = fresh._issued_by.get(cid, _C_WHO[0])
            return (kind, w, cid, actor)
        return op

    def write(self, p, op) -> None:
        kind = op[0]
        if kind == "issue":
            _, _, cid, subject, actor, lifetime = op
            p.issue(_c_cap(cid, subject), actor=actor,
                    lifetime_seqs=lifetime)
        elif kind == "delegate":
            _, _, cid, parent, subject, actor, narrow = op
            p.delegate(_c_cap(cid, subject, narrow), parent_id=parent,
                       actor=actor)
        elif kind == "revoke":
            _, _, cid, actor = op
            p.revoke(cid, actor=actor, reason="withdrawn")

    def catch_up(self, p, route) -> None:
        if route == "full":
            p._fold_anchor = None
        p._fold_new()

    def agree(self, fresh, sub, path) -> None:
        assert sub.root_issuer == fresh._root
        assert {k: v["revoked_seq"] is not None
                for k, v in sub.capabilities.items()} == {
            k: k in fresh._revoked for k in fresh._issued}
        assert not sub.anomalies, sub.anomalies


def test_grants_written_by_several_writers_agree_everywhere(
        tmp_path_factory):
    """Wave B. Every writer of the capability ledger holds what a load of
    the history up to its own position holds, after every operation; each
    write decides as a ledger just loaded decides; and the second reader
    agrees with a fresh load."""
    totals = _search(tmp_path_factory, _Capabilities(), _c_history())
    assert totals["writes"] and totals["behind"], totals


# ==========================================================================
# THE POLICY STORE
#
# Versions of two policies published by their owners and by others, open
# and closed, in force and expired; withdrawn by their owners and by
# others; decisions recorded under them, permitted and denied, and asked of
# a policy withdrawn, expired or never published.
# ==========================================================================
_P_IDS = ("p0", "p1")
_P_WHO = ("ops", "ops", "eve")


def _p_doc(pid, version, effect, expired):
    return document(policy_id=pid, version=version,
                    not_after=1.0 if expired else None,
                    rules=(rule(rule_id="the-rule", effect=effect,
                                actions=("act",), subjects=(ANY,),
                                roles=(ANY,), resources=(ANY,),
                                reason="as published"),))


def _p_history():
    from hypothesis import strategies as st
    w, pid, who = (st.integers(0, _WRITERS - 1), st.sampled_from(_P_IDS),
                   st.sampled_from(_P_WHO))
    kinds = {
        "publish": st.tuples(st.just("publish"), w, pid, who,
                             st.sampled_from((Effect.ALLOW, Effect.ALLOW,
                                              Effect.DENY)),
                             st.sampled_from((False, False, False, True))),
        "withdraw": st.tuples(st.just("withdraw"), w, pid, who),
        "decide": st.tuples(st.just("decide"), w, pid,
                            st.sampled_from(("alice", "bob"))),
        **_house_ops(st),
    }
    return _ops(kinds, {"publish": 4, "withdraw": 1, "decide": 3,
                        "catch_up": 2, "reopen": 1}, "publish")


class _Policies(_Search):
    refusal = (PolicyError,)

    def make(self, log):
        return PolicyStore(log)

    def held(self, p) -> dict:
        return {"published": {k: [(seq, d.digest()) for seq, d in v]
                              for k, v in sorted(p._published.items())},
                "owner": dict(sorted(p._owner.items())),
                "withdrawn": dict(sorted(p._withdrawn.items())),
                "latest_wall": p._latest_wall,
                "loaded_through": p._loaded_through,
                "position": (p._folded_through, p._folded_hash)}

    def position(self, p) -> int:
        return p._folded_through

    def resolve(self, op, fresh):
        if op[0] == "publish":
            _, w, pid, actor, effect, expired = op
            return ("publish", w, pid, len(fresh.versions(pid)) + 1, actor,
                    effect, expired)
        return op

    def write(self, p, op) -> None:
        kind = op[0]
        if kind == "publish":
            _, _, pid, version, actor, effect, expired = op
            p.publish(_p_doc(pid, version, effect, expired), actor=actor)
        elif kind == "withdraw":
            _, _, pid, actor = op
            p.withdraw(pid, actor=actor, reason="retired")
        elif kind == "decide":
            _, _, pid, subject = op
            p.decide_and_record(pid, PolicyRequest(
                action="act", subject=subject, role="WORKER",
                resource="res"), actor=subject)

    def catch_up(self, p, route) -> None:
        if route == "full":
            p._anchor = None
        p._fold_new()

    def agree(self, fresh, sub, path) -> None:
        assert {k: [v["version"] for v in vs]
                for k, vs in sub.policies.items()} == {
            k: [d.version for _, d in v] for k, v in fresh._published.items()}
        assert {k: o["withdrawn_seq"]
                for k, o in sub.policy_owners.items()} == {
            k: fresh._withdrawn[k][0] if k in fresh._withdrawn else None
            for k in fresh._owner}
        assert sorted(sub.decisions) == [
            ev.seq for ev in EventLog(path).read()
            if ev.action == "policy.decision"]
        assert not sub.anomalies, sub.anomalies


def test_policies_written_by_several_writers_agree_everywhere(
        tmp_path_factory):
    """Wave B. Every writer of the policy store holds what a load of the
    history up to its own position holds, after every operation; each
    write decides as a store just loaded decides; and the second reader
    agrees with a fresh load."""
    totals = _search(tmp_path_factory, _Policies(), _p_history())
    assert totals["writes"] and totals["behind"], totals


# ==========================================================================
# THE AGENT DIRECTORY
#
# Seeded with two humans and an agent. Principals registered and retired,
# by themselves, by those who admitted them, by humans and by agents;
# messages sent, again and rewritten; claims made, again and contradicted;
# escalations raised, answered, by humans and by others, and withdrawn.
# ==========================================================================
_A_NEW = ("a1", "a2", "h2")
_A_MSGS = ("m0", "m1", "m2")
_A_CLAIMS = ("k0", "k1")
_A_ESC = ("e0", "e1", "e2")
_A_BY = ("h0", "h1", "a0", "a1")


def _a_ident(iid, by):
    human = iid.startswith("h")
    return identity(agent_id=iid, instance_id=iid,
                    kind=PrincipalKind.HUMAN if human
                    else PrincipalKind.AGENT,
                    roles=(AgentRole.REVIEWER,) if human
                    else (AgentRole.PROPOSER, AgentRole.EXECUTOR),
                    registered_by=by)


def _a_history():
    from hypothesis import strategies as st
    w, held = st.integers(0, _WRITERS - 1), st.integers(0, 5)
    kinds = {
        "register": st.tuples(st.just("register"), w,
                              st.sampled_from(_A_NEW),
                              st.sampled_from(_A_BY)),
        "retire": st.tuples(st.just("retire"), w, held,
                            st.sampled_from(("itself", "its registrar")
                                            + _A_BY)),
        "send": st.tuples(st.just("send"), w, st.sampled_from(_A_MSGS),
                          held, st.sampled_from(("a0", "h0", "a1")),
                          st.integers(0, 1)),
        "claim": st.tuples(st.just("claim"), w, st.sampled_from(_A_CLAIMS),
                           held, st.integers(0, 1),
                           st.sampled_from((AgentRole.PROPOSER,
                                            AgentRole.VERIFIER))),
        "escalate": st.tuples(st.just("escalate"), w,
                              st.sampled_from(_A_ESC), held),
        "answer": st.tuples(st.just("answer"), w, held, held,
                            st.sampled_from(("yes", "no", "maybe"))),
        "withdraw": st.tuples(st.just("withdraw"), w, held,
                              st.sampled_from(("the asker", "h0"))),
        **_house_ops(st),
    }
    return _ops(kinds, {"register": 2, "retire": 1, "send": 2, "claim": 2,
                        "escalate": 2, "answer": 3, "withdraw": 1,
                        "catch_up": 2, "reopen": 1}, "register")


class _Agents(_Search):
    refusal = (AgentError,)

    def make(self, log):
        return AgentDirectory(log)

    def setup(self, path) -> None:
        d = AgentDirectory(EventLog(path)).load()
        d.register(_a_ident("h0", BOOTSTRAP), by=BOOTSTRAP)
        d.register(_a_ident("h1", "h0"), by="h0")
        d.register(_a_ident("a0", "h0"), by="h0")

    def held(self, p) -> dict:
        return {"identities": {k: v.to_record()
                               for k, v in sorted(p._identities.items())},
                "messages": {k: v.to_record()
                             for k, v in sorted(p._messages.items())},
                "claims": {k: v.to_record()
                           for k, v in sorted(p._claims.items())},
                "escalations": {k: v.to_record()
                                for k, v in sorted(p._escalations.items())},
                "at": p._at_seq,
                "position": (p._folded_through, p._folded_hash)}

    def position(self, p) -> int:
        return p._folded_through

    def resolve(self, op, fresh):
        ids = sorted(fresh._identities)
        escs = sorted(fresh._escalations)

        def who(i):
            return ids[i % len(ids)]

        def esc(i):
            return escs[i % len(escs)] if escs else _A_ESC[i % len(_A_ESC)]

        kind = op[0]
        if kind == "retire":
            _, w, i, by = op
            iid = who(i)
            if by == "itself":
                by = iid
            elif by == "its registrar":
                by = fresh._identities[iid].registered_by
            return (kind, w, iid, by)
        if kind == "send":
            _, w, mid, i, to, body = op
            return (kind, w, mid, who(i), to, body)
        if kind == "claim":
            _, w, cid, i, value, role = op
            return (kind, w, cid, who(i), value, role)
        if kind == "escalate":
            _, w, eid, i = op
            return (kind, w, eid, who(i))
        if kind == "answer":
            _, w, e, i, answer = op
            return (kind, w, esc(e), who(i), answer)
        if kind == "withdraw":
            _, w, e, by = op
            eid = esc(e)
            if by == "the asker":
                found = fresh._escalations.get(eid)
                by = found.raised_by if found is not None else "a0"
            return (kind, w, eid, by)
        return op

    def write(self, p, op) -> None:
        kind = op[0]
        if kind == "register":
            _, _, iid, by = op
            p.register(_a_ident(iid, by), by=by)
        elif kind == "retire":
            _, _, iid, by = op
            p.retire(iid, by=by, reason="stood down")
        elif kind == "send":
            _, _, mid, sender, to, body = op
            p.send(message_id=mid, sender_instance=sender,
                   recipient_agent=to, task_id="t1", subject="status",
                   body_digest=digest({"body": body}))
        elif kind == "claim":
            _, _, cid, by, value, role = op
            p.claim(claim_id=cid, task_id="t1", subject="answer",
                    value_digest=digest({"value": value}), by_instance=by,
                    role=role)
        elif kind == "escalate":
            _, _, eid, by = op
            p.escalate(escalation_id=eid, task_id="t1", question="which?",
                       raised_by=by, options=("yes", "no"))
        elif kind == "answer":
            _, _, eid, by, answer = op
            p.answer(escalation_id=eid, answered_by=by, answer=answer,
                     reason="decided")
        elif kind == "withdraw":
            _, _, eid, by = op
            p.withdraw(escalation_id=eid, by=by, reason="no longer needed")

    def catch_up(self, p, route) -> None:
        if route == "full":
            p._anchor = None
        p._fold_new()

    def agree(self, fresh, sub, path) -> None:
        assert {k: v["retired_seq"] is not None
                for k, v in sub.agents.items()} == {
            k: v.retired_seq >= 0 for k, v in fresh._identities.items()}
        assert {k: v["state"] for k, v in sub.escalations.items()} == {
            k: v.state.value for k, v in fresh._escalations.items()}
        assert not sub.anomalies, sub.anomalies


def test_the_directory_written_by_several_writers_agrees_everywhere(
        tmp_path_factory):
    """Wave B. Every writer of the agent directory holds what a load of the
    history up to its own position holds, after every operation; each write
    decides as a directory just loaded decides; and the second reader
    agrees with a fresh load."""
    totals = _search(tmp_path_factory, _Agents(), _a_history())
    assert totals["writes"] and totals["behind"], totals


# ==========================================================================
# THE SCHEDULER
#
# Each writer is a scheduler with a policy store of its own. Versions of the
# scheduling policy that open and close enqueueing, and that suspend
# dispatch (AUD-100), published by its owner through any writer's store;
# jobs enqueued under keys, again and for other work, and on one another;
# made ready, dispatched under leases, renewed, reported on by their
# holders and by others, reprioritised, cancelled and invalidated.
# ==========================================================================
_S_POLICY = "scheduler.default"
_S_JOBS = ("j0", "j1", "j2", "j3")
_S_WORK = ("aa" * 32, "bb" * 32)
_S_WORKERS = ("wa", "wb")


def _s_doc(version, form):
    """A version that is open, closed to enqueueing, or suspends
    dispatch."""
    rules = [rule(rule_id="deny-priority-escalation-by-workers",
                  effect=Effect.DENY, actions=("scheduler.raise_priority",),
                  subjects=(ANY,), roles=("WORKER", "SUBMITTER"),
                  resources=(ANY,), reason="only the scheduler")]
    if form == "closed":
        rules.append(rule(rule_id="closed", effect=Effect.DENY,
                          actions=("scheduler.enqueue",), subjects=(ANY,),
                          roles=(ANY,), resources=(ANY,), reason="closed"))
    elif form == "suspended":
        rules.append(rule(rule_id="suspended", effect=Effect.DENY,
                          actions=("scheduler.dispatch",), subjects=(ANY,),
                          roles=(ANY,), resources=(ANY,),
                          reason="dispatch suspended"))
    else:
        assert form == "open", form
    rules.append(rule(rule_id="allow-scheduling", effect=Effect.ALLOW,
                      actions=("scheduler.enqueue", "scheduler.dispatch",
                               "scheduler.raise_priority",
                               "scheduler.cancel"),
                      subjects=(ANY,), roles=(ANY,), resources=(ANY,)))
    return document(policy_id=_S_POLICY, version=version, rules=tuple(rules))


def _s_history():
    from hypothesis import strategies as st
    w, jid, held = (st.integers(0, _WRITERS - 1), st.sampled_from(_S_JOBS),
                    st.integers(0, 3))
    holder = st.sampled_from(_S_WORKERS + ("the holder",) * 3)
    kinds = {
        "publish": st.tuples(st.just("publish"), w,
                             st.sampled_from(("open", "open", "closed",
                                              "suspended"))),
        "enqueue": st.tuples(st.just("enqueue"), w, jid, st.integers(0, 1),
                             st.sampled_from((None, None, "k0", "k1")),
                             st.lists(held, max_size=1).map(tuple),
                             st.integers(0, 3)),
        "ready": st.tuples(st.just("ready"), w, held),
        "dispatch": st.tuples(st.just("dispatch"), w, held,
                              st.sampled_from(_S_WORKERS),
                              st.sampled_from((1, 6))),
        "renew": st.tuples(st.just("renew"), w, held, holder),
        "report": st.tuples(st.just("report"), w, held, holder,
                            st.sampled_from((None, None, "TRANSIENT",
                                             "PERMANENT"))),
        "priority": st.tuples(st.just("priority"), w, held,
                              st.integers(0, 3),
                              st.sampled_from(("SCHEDULER", "WORKER"))),
        "cancel": st.tuples(st.just("cancel"), w, held),
        "invalidate": st.tuples(st.just("invalidate"), w, held),
        "advance": st.tuples(st.just("advance"), w, held,
                             st.sampled_from(_S_WORKERS),
                             st.sampled_from((None, None, None, "renew",
                                              "TRANSIENT", "PERMANENT"))),
        **_house_ops(st),
    }
    return _ops(kinds, {"publish": 2, "enqueue": 3, "advance": 6,
                        "ready": 1, "dispatch": 1, "renew": 1, "report": 1,
                        "priority": 1, "cancel": 1, "invalidate": 1,
                        "catch_up": 2, "reopen": 1}, "enqueue")


class _Schedulers(_Search):
    refusal = (SchedulerError, PolicyError)
    #: A refusal the policy makes is recorded, by design (Scheduler._gate).
    refusal_records = ("policy.decision",)

    def make(self, log):
        return Scheduler(log, policy=PolicyStore(log).load(),
                         policy_id=_S_POLICY)

    def setup(self, path) -> None:
        PolicyStore(EventLog(path)).load().publish(_s_doc(1, "open"),
                                                   actor="ops")

    def held(self, p) -> dict:
        return {"jobs": {k: v.to_record() for k, v in sorted(p._jobs.items())},
                "keys": dict(sorted(p._keys.items())),
                "loaded_through": p._loaded_through,
                # The time a policy's expiry is judged at (AUD-099).
                "latest_wall": getattr(p, "_latest_wall", None),
                "position": (p._seen_through, p._seen_hash)}

    def position(self, p) -> int:
        return p._seen_through

    def resolve(self, op, fresh):
        """An index picks one of the jobs the log holds, and "the holder" is
        the lease's, so that moves are made and not only refused. A job
        enqueued is named afresh, and may name a job that exists already."""
        kind = op[0]
        ids = sorted(fresh._jobs)

        def pick(i):
            return ids[i % len(ids)] if ids else _S_JOBS[i % len(_S_JOBS)]

        def holder(jid, who):
            job = fresh._jobs.get(jid)
            if who != "the holder":
                return who
            return (job.lease_holder if job is not None and job.lease_holder
                    else _S_WORKERS[0])

        if kind == "publish":
            return ("publish", op[1],
                    len(fresh.policy.versions(_S_POLICY)) + 1, op[2])
        if kind == "advance":
            # The job's next step, as its state stands in the log: a move
            # made, so that a history reaches the lifecycle's far end.
            _, w, i, worker, failure = op
            jid = pick(i)
            job = fresh._jobs.get(jid)
            state = job.state if job is not None else None
            if state in (JobState.WAITING, JobState.RETRY_WAIT):
                return ("ready", w, jid)
            if state is JobState.READY:
                return ("dispatch", w, jid, worker, 6)
            if state is JobState.DISPATCHED:
                if failure == "renew":
                    return ("renew", w, jid, job.lease_holder)
                return ("report", w, jid, job.lease_holder, failure)
            if state is JobState.SUCCEEDED:
                return ("invalidate", w, jid)
            # No job yet, or one at its end: new work, under a name the
            # log does not hold where one is left.
            free = [j for j in _S_JOBS if j not in fresh._jobs]
            if state is None or free:
                return ("enqueue", w, jid if state is None else free[0], 0,
                        None, (), 3)
            return ("cancel", w, jid)
        if kind == "enqueue":
            _, w, jid, work, key, deps, priority = op
            return (kind, w, jid, work, key, tuple(pick(d) for d in deps),
                    priority)
        if kind in ("renew", "report"):
            jid = pick(op[2])
            return (kind, op[1], jid, holder(jid, op[3]), *op[4:])
        return (kind, op[1], pick(op[2]), *op[3:])

    def write(self, p, op) -> None:
        kind = op[0]
        if kind == "publish":
            _, _, version, form = op
            p.policy.publish(_s_doc(version, form), actor="ops")
        elif kind == "enqueue":
            _, _, jid, work, key, deps, priority = op
            p.enqueue(job_id=jid, work_digest=_S_WORK[work], submitter="sue",
                      idempotency_key=key, depends_on=deps,
                      priority=priority)
        elif kind == "ready":
            p.mark_ready(op[2])
        elif kind == "dispatch":
            _, _, jid, worker, lease = op
            p.dispatch(job_id=jid, worker=worker, lease_id=f"L-{jid}",
                       lease_seqs=lease)
        elif kind == "renew":
            _, _, jid, worker = op
            p.renew_lease(job_id=jid, worker=worker, lease_id=f"L-{jid}",
                          lease_seqs=6)
        elif kind == "report":
            _, _, jid, worker, failure = op
            p.report(job_id=jid, worker=worker,
                     failure=None if failure is None
                     else FailureClass(failure), detail="as it went")
        elif kind == "priority":
            _, _, jid, priority, role = op
            p.set_priority(job_id=jid, priority=priority,
                           actor="scheduler" if role == "SCHEDULER"
                           else "wa", role=role, reason="reordered")
        elif kind == "cancel":
            p.cancel(job_id=op[2], actor="sue", reason="no longer wanted")
        elif kind == "invalidate":
            p.invalidate(job_id=op[2], actor="system",
                         reason="its input changed")

    def catch_up(self, p, route) -> None:
        if route == "full":
            p._anchor = None
            p.catch_up(force=True)
        else:
            p.catch_up()

    def agree(self, fresh, sub, path) -> None:
        assert {k: v["state"] for k, v in sub.jobs.items()} == {
            k: v.state.value for k, v in fresh._jobs.items()}
        assert not sub.anomalies, sub.anomalies


def test_the_queue_written_by_several_writers_agrees_everywhere(
        tmp_path_factory):
    """Wave B. Every writer of the scheduler, each with a policy store of
    its own, holds what a load of the history up to its own position holds,
    after every operation; each write decides as a scheduler just loaded
    decides; and the second reader agrees with a fresh load."""
    totals = _search(tmp_path_factory, _Schedulers(), _s_history())
    assert totals["writes"] and totals["behind"], totals


# ==========================================================================
# THE AUTHORITY STORE
#
# Records proposed, again under an id taken and under a key spent, on
# dependencies recorded and not; walked along the state machine -- picked
# up, verified, promoted, made stale with a reason, re-verified, superseded,
# revoked, rejected -- and moved off it, by their proposers and by others,
# in the roles the edges name and in others, with the evidence an edge asks
# for, without it and with what the record already carries, at the
# revision read and at one passed since; made to depend on records created
# since a writer last read, and on themselves; promoted under a binding
# declared since, on policies published, withdrawn and expired since, by
# the authorities the binding names and by others.
# ==========================================================================
_R_IDS = ("r0", "r1", "r2")
_R_WHO = ("ann", "bob", "cat")
_R_STALE = "a dependency moved"
#: The walk a record takes when nothing refuses it: picked up, verified,
#: promoted, made stale, picked up again.
_R_ON = {State.PROPOSED: State.UNDER_REVIEW,
         State.UNDER_REVIEW: State.VERIFIED,
         State.VERIFIED: State.PROMOTED,
         State.PROMOTED: State.STALE,
         State.STALE: State.UNDER_REVIEW}


def _r_history():
    from hypothesis import strategies as st
    w, i = st.integers(0, _WRITERS - 1), st.integers(0, 11)
    key = st.sampled_from((None,) * 4 + ("k0", "k1"))
    policy = st.sampled_from(("p0", "p0", "p1", None))
    kinds = {
        "create": st.tuples(st.just("create"), w,
                            st.sampled_from(("new",) * 4 + ("taken",)), i,
                            st.sampled_from(_R_WHO),
                            st.sampled_from((None, None, "recorded",
                                             "unrecorded")), policy, key),
        "transition": st.tuples(
            st.just("transition"), w, i, i,
            st.sampled_from(("on",) * 8 + ("an edge",) * 2 + ("anywhere",)),
            st.sampled_from(("another",) * 9 + ("the proposer",)),
            st.sampled_from(("the edge's",) * 9 + ("any",)),
            st.sampled_from(("the edge's",) * 8 + ("carried", "none")),
            policy,
            st.sampled_from((None,) * 6 + ("read", "passed")), key),
        "depend": st.tuples(st.just("depend"), w, i, i,
                            st.sampled_from(("recorded",) * 3 + (
                                "itself", "unrecorded"))),
        "bind": st.tuples(st.just("bind"), w,
                          st.sampled_from((("ops",), ("ops", "eve"),
                                           ("ops", "eve")))),
        "publish": st.tuples(st.just("publish"), w,
                             st.sampled_from(_P_IDS),
                             st.sampled_from(_P_WHO),
                             st.sampled_from((False,) * 4 + (True,))),
        "withdraw": st.tuples(st.just("withdraw"), w,
                              st.sampled_from(_P_IDS),
                              st.sampled_from(_P_WHO)),
        **_house_ops(st),
    }
    weights = {"create": 3, "transition": 15, "depend": 1, "bind": 1,
               "publish": 3, "withdraw": 1, "catch_up": 2, "reopen": 1}
    pool = st.sampled_from([k for k, n in weights.items()
                            for _ in range(n)])
    # A binding and the policies it names, often in place before the first
    # promotion: drawn among the rest alone, no history promoted under one.
    opening = st.lists(st.sampled_from(("bind", "publish", "publish"))
                       .flatmap(kinds.__getitem__), max_size=3)
    rest = st.lists(pool.flatmap(kinds.__getitem__), min_size=5,
                    max_size=40)
    return st.tuples(kinds["create"], opening, rest).map(
        lambda t: [t[0], *t[1], *t[2]])


def _r_fixed() -> list:
    """A promotion under a binding, by a writer behind the log, for each
    answer the binding gives: permitted; refused for a policy withdrawn,
    expired, published by no authority the binding names, and never
    published. The random histories draw some of these and not others."""
    def made(w=0):
        return ("transition", w, 0, 0, "on", "another", "the edge's",
                "the edge's", "p0", None, None)
    opening = [("create", 0, "new", 0, "ann", None, "p0", None),
               ("bind", 0, ("ops",))]
    walk = [made(), made(), ("catch_up", 1, "anchored")]
    by_ops = [("publish", 0, "p0", "ops", False)]
    return [opening + by_ops + walk + [made(2)],
            opening + by_ops + walk + [("withdraw", 1, "p0", "ops"),
                                       made(2)],
            opening + by_ops + walk + [("publish", 1, "p0", "ops", True),
                                       made(2)],
            opening + [("publish", 0, "p0", "eve", False)] + walk
            + [made(2)],
            opening + walk + [made(2)]]


class _Authority(_Search):
    refusal = (StoreError, TransitionError, PolicyError)

    def make(self, log):
        return AuthorityStore(log)

    def held(self, p) -> dict:
        return {"records": {k: v.to_record()
                            for k, v in sorted(p._records.items())},
                "keys": dict(sorted(p._applied_keys.items())),
                # what each key completed (AUD-102); absent before it
                "requests": json.loads(json.dumps(
                    getattr(p, "_key_requests", None), sort_keys=True)),
                "binding": p._binding,
                "policies": json.loads(json.dumps(p._policy_view)),
                "latest_wall": p._latest_wall,
                "position": (p._loaded_through, p._loaded_hash)}

    def position(self, p) -> int:
        return p._loaded_through

    def resolve(self, op, fresh):
        ids = sorted(fresh._records)

        def pick(i):
            return ids[i % len(ids)] if ids else _R_IDS[i % len(_R_IDS)]

        kind = op[0]
        if kind == "create":
            _, w, which, i, proposer, dep, policy, key = op
            free = [x for x in _R_IDS if x not in fresh._records]
            rid = free[0] if which == "new" and free else pick(i)
            deps = (() if dep is None or (dep == "recorded" and not ids)
                    else ("r9",) if dep == "unrecorded" else (pick(i),))
            return (kind, w, rid, proposer, deps, policy, key)
        if kind == "transition":
            (_, w, i, j, dst, actor, role, evidence, policy, revision,
             key) = op
            rid = pick(i)
            cur = fresh._records.get(rid)
            state = State.PROPOSED if cur is None else cur.state
            carried = {} if cur is None else cur.evidence
            at = 1 if cur is None else cur.revision
            targets = sorted(allowed_targets(state), key=lambda s: s.value)
            dst = (_R_ON.get(state, State.PROMOTED) if dst == "on" else
                   targets[j % len(targets)] if dst == "an edge" and targets
                   else list(State)[j % len(State)])
            edge = find_edge(state, dst)
            proposer = _R_WHO[0] if cur is None else cur.proposer
            others = [x for x in _R_WHO if x != proposer]
            actor = (others[j % len(others)] if actor == "another"
                     else proposer)
            role = (list(Role)[j % len(Role)] if role == "any" or edge is None
                    else min(edge.roles, key=lambda r: r.value))
            cited = {}
            if evidence != "none" and edge is not None:
                # what the edge asks for, made at this revision -- a report
                # supplied now -- or, "carried", what the record already
                # carries where it carries it (I3)
                cited = {k: (policy or "p0") if k == "policy_id"
                         else carried[k] if evidence == "carried"
                         and k in carried
                         else digest({"record": rid, "key": k, "at": at})
                         for k in sorted(edge.requires_evidence)}
            revision = {None: None, "read": at, "passed": at - 1}[revision]
            return (kind, w, rid, dst, actor, role, cited, policy, revision,
                    key)
        if kind == "depend":
            _, w, i, j, dep = op
            rid = pick(i)
            deps = ((rid,) if dep == "itself" else
                    ("r9",) if dep == "unrecorded" else (pick(j),))
            return (kind, w, rid, deps)
        if kind == "publish":
            _, w, pid, owner, expired = op
            version = len(PolicyStore(fresh.log).load().versions(pid)) + 1
            return (kind, w, pid, version, owner, expired)
        return op

    def write(self, p, op) -> None:
        kind = op[0]
        if kind == "create":
            _, _, rid, proposer, deps, policy, key = op
            p.create(record_id=rid, kind="claim", proposer=proposer,
                     depends_on=deps, policy_id=policy,
                     idempotency_key=key)
        elif kind == "transition":
            _, _, rid, dst, actor, role, cited, policy, revision, key = op
            p.transition(record_id=rid, dst=dst, actor=actor, role=role,
                         evidence=cited, policy_id=policy,
                         expected_revision=revision,
                         stale_reason=(_R_STALE if dst is State.STALE
                                       else None),
                         idempotency_key=key)
        elif kind == "depend":
            _, _, rid, deps = op
            p.add_dependency(record_id=rid, depends_on=deps, actor="ann")
        elif kind == "bind":
            _, _, publishers = op
            p.bind_policies(actor="ops", publishers=publishers)
        elif kind == "publish":
            # another subsystem's writer on the same log: what a promotion
            # under the binding is judged on
            _, _, pid, version, owner, expired = op
            PolicyStore(p.log).load().publish(
                _p_doc(pid, version, Effect.ALLOW, expired), actor=owner)
        elif kind == "withdraw":
            _, _, pid, owner = op
            PolicyStore(p.log).load().withdraw(pid, actor=owner,
                                               reason="retired")

    def catch_up(self, p, route) -> None:
        if route == "full":
            p._anchor = None
            p.catch_up(force=True)
        else:
            p.catch_up()

    def second(self, path):
        return reconstruct(EventLog(path))

    def agree(self, fresh, rec, path) -> None:
        assert not rec.unauthorized, rec.unauthorized
        assert not rec.anomalies, rec.anomalies
        assert compare(fresh, rec) == ()
        # every field the two readers both hold, not only those compare()
        # diffs
        fields = ("record_id", "kind", "proposer", "state", "revision",
                  "evidence", "depends_on", "policy_id", "created_seq",
                  "updated_seq", "stale_reason", "admission")
        assert {k: {f: v[f] for f in fields}
                for k, v in sorted(rec.records.items())} == {
            k: {f: r.to_record()[f] for f in fields}
            for k, r in sorted(fresh._records.items())}
        assert sorted(rec.canonical_ids()) == sorted(fresh.canonical())


def test_records_written_by_several_writers_agree_everywhere(
        tmp_path_factory):
    """Wave B. Every writer of the authority store holds what a load of
    the history up to its own position holds, after every operation; each
    write decides as a store just loaded decides, with another subsystem's
    writer publishing and withdrawing the policies its promotions stand
    on; and the second reader agrees with a fresh load, field by field."""
    totals = _search(tmp_path_factory, _Authority(), _r_history(),
                     fixed=_r_fixed())
    assert totals["writes"] and totals["behind"], totals


# ==========================================================================
# THE IDEMPOTENCY LEDGER
#
# Keys bound by two owners for two tools, to one request and to another,
# for a task of their own and for the task the scope already names; the
# same request again under a bound key, and another request under it;
# a binding appended again past the gate, as a crash-retry appends it,
# carrying the first record's position; and another subsystem's records
# between them, which the ledger folds past.
# ==========================================================================
_B_WHO = ("ann", "bob")
_B_TOOLS = ("t1", "t2")
_B_KEYS = ("k0", "k1")
_B_REQUESTS = tuple(digest({"request": n}) for n in range(2))


def _b_history():
    from hypothesis import strategies as st
    w = st.integers(0, _WRITERS - 1)
    kinds = {
        "bind": st.tuples(st.just("bind"), w, st.sampled_from(_B_WHO),
                          st.sampled_from(_B_TOOLS),
                          st.sampled_from(_B_KEYS),
                          st.sampled_from((0, 0, 1)),
                          st.sampled_from(("new", "new", "bound"))),
        "retry": st.tuples(st.just("retry"), w, st.integers(0, 7)),
        "foreign": st.tuples(st.just("foreign"), w,
                             st.sampled_from(_P_IDS)),
        **_house_ops(st),
    }
    return _ops(kinds, {"bind": 6, "retry": 2, "foreign": 1,
                        "catch_up": 2, "reopen": 1}, "bind")


class _Bindings(_Search):
    refusal = (IdempotencyError,)

    def make(self, log):
        return IdempotencyLedger(log)

    def held(self, p) -> dict:
        return {"bindings": {k: b.to_record()
                             for k, b in sorted(p.bindings().items())},
                "at": p._at_seq,
                "position": (p._folded_through, p._folded_hash)}

    def position(self, p) -> int:
        return p._folded_through

    def resolve(self, op, fresh):
        kind = op[0]
        if kind == "bind":
            _, w, owner, tool, key, request, task = op
            found = fresh.lookup(owner=owner, tool_id=tool, key=key)
            # a task of its own, named by where the request lands; or the
            # task the scope already names
            task_id = (found.task_id if task == "bound" and found
                       else f"task-{len(_bytes(fresh.log.path).splitlines())}")
            return (kind, w, owner, tool, key, _B_REQUESTS[request],
                    task_id, f"job-{task_id}")
        if kind == "retry":
            _, w, i = op
            bound = sorted(fresh.bindings().values(),
                           key=lambda b: b.bound_seq)
            return (kind, w, bound[i % len(bound)].to_record()
                    if bound else None)
        if kind == "foreign":
            _, w, pid = op
            version = len(PolicyStore(fresh.log).load().versions(pid)) + 1
            return (kind, w, pid, version)
        return op

    def write(self, p, op) -> None:
        kind = op[0]
        if kind == "bind":
            _, _, owner, tool, key, request, task_id, job_id = op
            p.bind(owner=owner, tool_id=tool, key=key,
                   request_digest=request, task_id=task_id, job_id=job_id)
        elif kind == "retry":
            # past the gate: the record a crash-retry appends, byte for
            # byte the binding in force, its position the first record's
            _, _, record = op
            if record is not None:
                p.log.append(actor=record["owner"], action=ACT_BIND,
                             target=record["task_id"], payload=record)
        elif kind == "foreign":
            _, _, pid, version = op
            PolicyStore(p.log).load().publish(
                _p_doc(pid, version, Effect.ALLOW, False), actor="ops")

    def catch_up(self, p, route) -> None:
        if route == "full":
            p._anchor = None
        p.catch_up()

    def second(self, path):
        return reconstruct_tasks(EventLog(path))

    def agree(self, fresh, rec, path) -> None:
        assert not rec.anomalies, rec.anomalies
        assert compare_bindings(fresh, rec) == ()
        # every field the two readers both hold, not only those
        # compare_bindings diffs
        assert {(b.owner, b.tool_id, b.key): (b.task_id, b.request_digest,
                                              b.job_id, b.bound_seq)
                for b in fresh.bindings().values()} == {
            scope: (b["task_id"], b["request_digest"], b["job_id"],
                    b["bound_seq"]) for scope, b in rec.bindings.items()}


def test_bindings_written_by_several_writers_agree_everywhere(
        tmp_path_factory):
    """Wave B. Every writer of the idempotency ledger holds what a load of
    the history up to its own position holds, after every operation; each
    bind decides as a ledger just loaded decides; and the second reader
    agrees with a fresh load, a retried append of a binding included."""
    totals = _search(tmp_path_factory, _Bindings(), _b_history())
    assert totals["writes"] and totals["behind"], totals


# ==========================================================================
# THE PROPOSAL INGRESS
#
# Proposals from two agents, received by ingresses under three names, one
# of them an agent's own, the same proposal by more than one; a receipt
# appended again past the gate, byte for byte, as a crash-retry appends
# it; and another subsystem's records between them, which the ingress folds
# past. A history may close with a receipt the ingress never writes: by the
# proposing agent, in another's name, claiming authority, or of an envelope
# the ingress cannot read. Both readers refuse it.
# ==========================================================================
_I_AGENTS = ("ai-a", "ai-b")
_I_NAMES = (PR.INGRESS_ID, "ingress-b", "ai-a")
_I_FORGED = ("own", "name", "authority", "schema", "request")
_I_ENVELOPES: dict = {}


def _i_envelope(agent: int, n: int) -> dict:
    """Agent ``agent``'s proposal ``n``: a recorded response under a
    context of its own."""
    if (agent, n) not in _I_ENVELOPES:
        text = (ROOT / "integrations" / "proposals" /
                "recorded_fixture.jsonl").read_text(encoding="utf-8")
        hits = [{"path": "STACK.md", "line_start": n + 1,
                 "line_end": n + 2, "source_sha256": digest("STACK.md"),
                 "text": f"span {n}", "evidence_status": PR.EVIDENCE_STATUS}]
        fixture = PR.RecordedFixtureAdapter(text)
        _I_ENVELOPES[agent, n] = PR.envelope(
            list(fixture.responses({}))[n % 3],
            context=PR.assemble_context(
                "slab", retrieve=lambda q, k: {"hits": hits}),
            agent_id=_I_AGENTS[agent], adapter=fixture)
    return _I_ENVELOPES[agent, n]


def _i_history():
    from hypothesis import strategies as st
    w = st.integers(0, _WRITERS - 1)
    kinds = {
        "receive": st.tuples(st.just("receive"), w,
                             st.sampled_from((0, 0, 1, 2)),
                             st.integers(0, 1), st.integers(0, 3)),
        "retry": st.tuples(st.just("retry"), w, st.integers(0, 7)),
        "foreign": st.tuples(st.just("foreign"), w,
                             st.sampled_from(_P_IDS)),
        **_house_ops(st),
    }
    forged = st.tuples(st.just("forge"), w, st.sampled_from(_I_FORGED),
                       st.integers(0, 1), st.integers(0, 3))
    return st.tuples(
        _ops(kinds, {"receive": 6, "retry": 2, "foreign": 1, "catch_up": 2,
                     "reopen": 1}, "receive"),
        st.one_of(st.none(), forged)).map(
            lambda t: t[0] + ([t[1]] if t[1] else []))


def _i_fixed() -> list:
    """One proposal received by two writers, the second behind; a retried
    receipt; and each receipt the ingress never writes, closing the
    history."""
    return [[("receive", 0, 0, 0, 0), ("receive", 1, 1, 0, 0),
             ("retry", 2, 0), ("receive", 2, 2, 1, 1),
             ("catch_up", 1, "anchored"), ("forge", 0, how, 0, 0)]
            for how in _I_FORGED]


class _Ingress(PR.ProposalIngress):
    """The ingress, loaded as the harness loads a projection."""

    def load(self):
        self._catch_up()
        return self


class _Proposals(_Search):
    refusal = (PR.ProposalRefused,)

    def make(self, log):
        return _Ingress(log)

    def held(self, p) -> dict:
        return {"received": {pid: (r["digest"], r["agent_id"], r["kind"],
                                   r["seq"])
                             for pid, r in sorted(p._received.items())},
                "position": (p._folded_through, p._folded_hash)}

    def position(self, p) -> int:
        return p._folded_through

    def resolve(self, op, fresh):
        kind = op[0]
        if kind == "receive":
            _, w, name, agent, n = op
            return (kind, w, _I_NAMES[name], _i_envelope(agent, n))
        if kind == "retry":
            _, w, i = op
            receipts = [r for r in _records(fresh.log.path, 0)
                        if r[1] == PR.ACT_PROPOSAL_RECEIVE]
            return (kind, w, receipts[i % len(receipts)]
                    if receipts else None)
        if kind == "foreign":
            _, w, pid = op
            version = len(PolicyStore(fresh.log).load().versions(pid)) + 1
            return (kind, w, pid, version)
        return op

    def write(self, p, op) -> None:
        kind = op[0]
        if kind == "receive":
            # an ingress under the name the history gives it; the agent's
            # own name receives the other agent's proposals, not its own
            _, _, name, record = op
            p.actor = name
            p.receive(record)
        elif kind == "retry":
            # past the gate: a receipt appended again, byte for byte
            _, _, record = op
            if record is not None:
                actor, action, target, payload = record
                p.log.append(actor=actor, action=action, target=target,
                             payload=payload)
        elif kind == "foreign":
            _, _, pid, version = op
            PolicyStore(p.log).load().publish(
                _p_doc(pid, version, Effect.ALLOW, False), actor="ops")

    def catch_up(self, p, route) -> None:
        if route == "full":
            p._anchor = None
        p._catch_up()

    def agree(self, fresh, sub, path) -> None:
        assert not sub.anomalies, sub.anomalies
        held = {pid: {"digest": r["digest"], "agent_id": r["agent_id"],
                      "kind": r["kind"]}
                for pid, r in fresh._received.items()}
        assert compare_subsystems({"proposals": held}, sub) == ()
        # every field the two readers both hold
        assert held == sub.proposals

    def run(self, d, ops) -> collections.Counter:
        forged = ops[-1] if ops[-1][0] == "forge" else None
        n = super().run(d, ops[:-1] if forged else ops)
        if forged is not None:
            self.forge(d / "log.jsonl", forged)
            n["forged"] += 1
        return n

    def forge(self, path, op) -> None:
        """A receipt the ingress never writes, appended past the gate: the
        ingress refuses the history, along either route, and the second
        reader reports the receipt and holds what it held before it."""
        _, _, how, agent, n = op
        rec = copy.deepcopy(_i_envelope(agent, n))
        if how == "schema":
            rec["schema"] = "proposal-envelope/9"
        elif how == "request":
            rec["request"]["extra"] = 1
        rec = PR.seal(rec)
        actor = rec["agent_id"] if how == "own" else PR.INGRESS_ID
        payload = {"envelope": rec, "envelope_digest": digest(rec),
                   "received_by": "someone-else" if how == "name" else actor,
                   "authority": "VERIFIED" if how == "authority"
                   else PR.AUTHORITY}
        anchored, whole = self.load(path), self.load(path)
        before = reconstruct_subsystems(EventLog(path)).proposals
        ev = EventLog(path).append(actor=actor,
                                   action=PR.ACT_PROPOSAL_RECEIVE,
                                   target=rec["proposal_id"],
                                   payload=payload)
        with pytest.raises(PR.ProposalRefused):
            PR.received(EventLog(path))
        with pytest.raises(PR.ProposalRefused):
            anchored._catch_up()
        whole._anchor = None
        with pytest.raises(PR.ProposalRefused):
            whole._catch_up()
        sub = reconstruct_subsystems(EventLog(path))
        assert [a for a in sub.anomalies
                if a.startswith(f"seq {ev.seq}: ")], sub.anomalies
        assert sub.proposals == before


def test_proposals_received_by_several_writers_agree_everywhere(
        tmp_path_factory):
    """Wave B. Every ingress holds what a load of the history up to its own
    position holds, after every operation; each receipt decides as an
    ingress just loaded decides; the second reader agrees with a fresh
    load; and a receipt the ingress never writes, closing a history, is
    refused by both readers (AUD-104, AUD-105)."""
    totals = _search(tmp_path_factory, _Proposals(), _i_history(),
                     fixed=_i_fixed())
    assert totals["writes"] and totals["behind"] and totals["forged"], \
        totals


# ==========================================================================
# THE EGRESS AUTHORITY
#
# Egress grants issued by two issuers over two hosts, under ids that come
# again; revoked by their issuers and by others; requests decided and
# recorded against them, by writers behind the log; a grant appended again
# past the gate, byte for byte, as a crash-retry appends it; and another
# subsystem's records between them.
# ==========================================================================
_E_IDS = ("e0", "e1", "e2")
_E_WHO = ("root", "ops")
_E_HOSTS = ("api.example.org", "data.example.org")


def _e_grant(gid, host):
    return N.grant(grant_id=gid, subject="ann", task_id="t1",
                   tool_id="fetch", schemes=["https"], hosts=[host],
                   ports=[443], methods=["GET"])


def _e_history():
    from hypothesis import strategies as st
    w = st.integers(0, _WRITERS - 1)
    kinds = {
        "issue": st.tuples(st.just("issue"), w, st.sampled_from(_E_IDS),
                           st.sampled_from(_E_WHO),
                           st.sampled_from(_E_HOSTS)),
        "revoke": st.tuples(st.just("revoke"), w, st.sampled_from(_E_IDS),
                            st.sampled_from(_E_WHO)),
        "request": st.tuples(st.just("request"), w,
                             st.sampled_from(_E_HOSTS)),
        "retry": st.tuples(st.just("retry"), w, st.integers(0, 7)),
        "foreign": st.tuples(st.just("foreign"), w,
                             st.sampled_from(_P_IDS)),
        **_house_ops(st),
    }
    return _ops(kinds, {"issue": 4, "revoke": 2, "request": 3, "retry": 2,
                        "foreign": 1, "catch_up": 2, "reopen": 1}, "issue")


class _Egress(_Search):
    refusal = (N.NetworkError,)

    def make(self, log):
        return N.NetworkAuthority(log)

    def held(self, p) -> dict:
        return {"grants": {gid: (g.digest(), p._granted_by.get(gid))
                           for gid, g in sorted(p._grants.items())},
                "revoked": sorted(p._revoked),
                "calls": dict(sorted(p._service_calls.items())),
                "position": (p._folded_through, p._folded_hash)}

    def position(self, p) -> int:
        return p._folded_through

    def resolve(self, op, fresh):
        kind = op[0]
        if kind == "retry":
            _, w, i = op
            grants = [r for r in _records(fresh.log.path, 0)
                      if r[1] == N.ACT_NET_GRANT and not r[3].get("revoke")]
            return (kind, w, grants[i % len(grants)] if grants else None)
        if kind == "foreign":
            _, w, pid = op
            version = len(PolicyStore(fresh.log).load().versions(pid)) + 1
            return (kind, w, pid, version)
        return op

    def write(self, p, op) -> None:
        kind = op[0]
        if kind == "issue":
            _, _, gid, who, host = op
            p.issue(_e_grant(gid, host), actor=who)
        elif kind == "revoke":
            _, _, gid, who = op
            p.revoke(gid, actor=who, reason="rotated")
        elif kind == "request":
            # decided, and decided again under the lock where it is
            # recorded: never refused, always written
            _, _, host = op
            req = N.NetworkRequest(actor="ann", task_id="t1",
                                   tool_id="fetch",
                                   target=N.parse_target(
                                       f"https://{host}/v1"))
            p.record(req, p.authorize(req), actor="ann")
        elif kind == "retry":
            # past the gate: a grant appended again, byte for byte, its
            # position the first record's
            _, _, record = op
            if record is not None:
                actor, action, target, payload = record
                p.log.append(actor=actor, action=action, target=target,
                             payload=payload)
        elif kind == "foreign":
            _, _, pid, version = op
            PolicyStore(p.log).load().publish(
                _p_doc(pid, version, Effect.ALLOW, False), actor="ops")

    def catch_up(self, p, route) -> None:
        if route == "full":
            p._fold_anchor = None
        p._fold_new()

    def agree(self, fresh, sub, path) -> None:
        assert not sub.anomalies, sub.anomalies
        # every field the two readers both hold of a grant
        assert {gid: (e["digest"], e["granted_by"],
                      e["revoked_seq"] is not None)
                for gid, e in sub.net_grants.items()} == {
            gid: (g.digest(), fresh._granted_by.get(gid),
                  gid in fresh._revoked)
            for gid, g in fresh._grants.items()}


def test_egress_written_by_several_writers_agrees_everywhere(
        tmp_path_factory):
    """Wave B. Every egress authority holds what a load of the history up to
    its own position holds, after every operation; each issue, revocation
    and recorded decision decides as an authority just loaded decides; and
    the second reader agrees with a fresh load, a grant appended again
    included (AUD-106)."""
    totals = _search(tmp_path_factory, _Egress(), _e_history())
    assert totals["writes"] and totals["behind"], totals


# ==========================================================================
# THE SECRET STORE
#
# Grants over one secret, issued by two issuers under ids that come again,
# for terms bounded and not; revoked by their issuers and by others; the
# secret revealed under them, each use decided again under the lock where it
# is recorded, by writers behind the log; a grant appended again past the
# gate, byte for byte; and another subsystem's records between them.
# ==========================================================================
from agent_substrate import secrets as SS  # noqa: E402

_K_IDS = ("s0", "s1", "s2")
_K_WHO = ("root", "ops")
#: Ends as positions: a grant stamped past its end is refused, one stamped
#: before it is in force through it.
_K_ENDS = (None, None, 3, 6, 9, 12)


def _k_grant(gid, end):
    return SS.grant(grant_id=gid, subject="ann", task_id="t1",
                    tool_id="fetch", secret_id="api-key", purposes=["auth"],
                    expires_after_seq=SS.NEVER_EXPIRES if end is None
                    else end)


def _k_history():
    from hypothesis import strategies as st
    w = st.integers(0, _WRITERS - 1)
    kinds = {
        "issue": st.tuples(st.just("issue"), w, st.sampled_from(_K_IDS),
                           st.sampled_from(_K_WHO),
                           st.sampled_from(_K_ENDS)),
        "revoke": st.tuples(st.just("revoke"), w, st.sampled_from(_K_IDS),
                            st.sampled_from(_K_WHO)),
        "reveal": st.tuples(st.just("reveal"), w, st.sampled_from(_K_IDS)),
        "retry": st.tuples(st.just("retry"), w, st.integers(0, 7)),
        "foreign": st.tuples(st.just("foreign"), w,
                             st.sampled_from(_P_IDS)),
        **_house_ops(st),
    }
    return _ops(kinds, {"issue": 4, "revoke": 2, "reveal": 4, "retry": 2,
                        "foreign": 1, "catch_up": 2, "reopen": 1}, "issue")


class _Secrets(_Search):
    refusal = (SS.SecretError,)

    def make(self, log):
        # the value is the process's own, never the log's: each store
        # holds it as a deployment would
        st = SS.SecretStore(log=log)
        st.register("api-key", "v" * 24)
        return st

    def held(self, p) -> dict:
        return {"grants": {gid: (g.digest(), p._granted_by.get(gid))
                           for gid, g in sorted(p._grants.items())},
                "revoked": sorted(p._revoked),
                "position": (p._folded_through, p._folded_hash)}

    def position(self, p) -> int:
        return p._folded_through

    def resolve(self, op, fresh):
        kind = op[0]
        if kind == "retry":
            _, w, i = op
            grants = [r for r in _records(fresh.log.path, 0)
                      if r[1] == SS.ACT_SECRET_GRANT
                      and not r[3].get("revoke")]
            return (kind, w, grants[i % len(grants)] if grants else None)
        if kind == "foreign":
            _, w, pid = op
            version = len(PolicyStore(fresh.log).load().versions(pid)) + 1
            return (kind, w, pid, version)
        return op

    def write(self, p, op) -> None:
        kind = op[0]
        if kind == "issue":
            _, _, gid, who, end = op
            p.issue(_k_grant(gid, end), actor=who)
        elif kind == "revoke":
            _, _, gid, who = op
            p.revoke(gid, actor=who, reason="rotated")
        elif kind == "reveal":
            # decided again under the lock where the use is recorded: the
            # value revealed and the use written, or refused and nothing
            _, _, gid = op
            p.resolve(SS.SecretRef("api-key"), grant_id=gid, actor="ann",
                      task_id="t1", tool_id="fetch",
                      purpose="auth").reveal()
        elif kind == "retry":
            _, _, record = op
            if record is not None:
                actor, action, target, payload = record
                p.log.append(actor=actor, action=action, target=target,
                             payload=payload)
        elif kind == "foreign":
            _, _, pid, version = op
            PolicyStore(p.log).load().publish(
                _p_doc(pid, version, Effect.ALLOW, False), actor="ops")

    def catch_up(self, p, route) -> None:
        if route == "full":
            p._fold_anchor = None
        p._fold_new()

    def agree(self, fresh, sub, path) -> None:
        assert not sub.anomalies, sub.anomalies
        assert {gid: (e["digest"], e["granted_by"],
                      e["revoked_seq"] is not None)
                for gid, e in sub.secret_grants.items()} == {
            gid: (g.digest(), fresh._granted_by.get(gid),
                  gid in fresh._revoked)
            for gid, g in fresh._grants.items()}
        # every recorded use, judged covered where it was recorded
        uses = [r for r in _records(path, 0) if r[1] == SS.ACT_SECRET_ACCESS]
        assert sub.secret_uses == len(uses)


def test_secrets_written_by_several_writers_agree_everywhere(
        tmp_path_factory):
    """Wave B. Every secret store holds what a load of the history up to its
    own position holds, after every operation; each issue, revocation and
    use decides as a store just loaded decides; and the second reader agrees
    with a fresh load, and takes every use recorded -- one decided at its
    grant's end among them (AUD-109)."""
    totals = _search(tmp_path_factory, _Secrets(), _k_history())
    assert totals["writes"] and totals["behind"], totals


# ==========================================================================
# THE RESEARCH LEDGER
#
# One objective, asked by its owner. Hypotheses recorded by the controller
# from proposals the ingress received, some resting on others. Results made
# VERIFIED through the authority store, by a reviewer, on a report stating
# its agreement or one stating nothing; withdrawn, and VERIFIED again.
# Observations read from them, by writers behind the log; verdicts computed,
# conclusions drawn and statuses set; lost currency carried; a freshness
# policy set by the owner and by another, one of them running until another
# subsystem's record; the controller's steps; and, closing a history, a
# result made VERIFIED past the store with an observation read from it.
# ==========================================================================
from agent_substrate import research as R  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402

_O_RECS = ("rec-0", "rec-1", "rec-2")
#: The T_at_half each record's bundle states: below 400 K, above it, and an
#: interval straddling it.
_O_VALUE = {"rec-0": 350.0, "rec-1": 450.0, "rec-2": 399.8}
_O_HYPS = ("h0", "h1", "h2")
_O_OBS = ("obs-0", "obs-1", "obs-2", "obs-3")
_O_PRED = {"model_id": "thermal.slab_transient", "quantity": "T_at_half",
           "op": "<", "value": 400.0, "unit": "K"}
#: A report stating its agreement: the check's own value of T_at_half and
#: its error, which bound a producer's value v by |v - 352| + 1.
_O_AGREED = {"agreement": [["T_at_half", {"value": 352.0,
                                          "resolution": 1.0}]]}
#: Statuses set by hand: a retraction, verdicts asserted, a staleness and
#: an expiry declared, conclusions drawn and, rarely, an abstention, which
#: ends the objective.
_O_STATUS = (("h2", "RETRACTED", ()), ("h0", "SUPPORTED", ("obs-0",)),
             ("h1", "REFUTED", ("obs-1",)), ("obs-0", "STALE", ()),
             ("obs-1", "EXPIRED", ()), ("o1", "CONCLUDED", ("h0",)),
             ("o1", "CONCLUDED", ("h1",)), ("o1", "CONCLUDED", ("h0",)),
             ("o1", "CONCLUDED", ("h1",)), ("o1", "ABSTAINED", ()))
_O_FRESH = (("HISTORICAL", ()), ("SOURCE_WITHDRAWAL", ()),
            ("UNTIL_EVENT", (("action", "policy.publish"),
                             ("target", "p0"))))
_O_FORGED = ("past review", "by its proposer", "on no report")
#: The ledger's clock: every writer, and every ledger loaded beside one,
#: decides at the same time, the latest the history has reached.
_O_CLOCK = 1_700_000_000.0


def _o_bundle(rid):
    return json.dumps({"model_id": "thermal.slab_transient", "outputs": [
        {"name": "T_at_half", "status": "OK", "quantity": {
            "value": _O_VALUE[rid], "unit": "K",
            "resolution": 0.5}}]}).encode()


def _o_history():
    from hypothesis import strategies as st
    w = st.integers(0, _WRITERS - 1)
    rid = st.sampled_from(_O_RECS)
    kinds = {
        "verify": st.tuples(st.just("verify"), w, rid, st.booleans()),
        "withdraw": st.tuples(st.just("withdraw"), w, rid),
        "reverify": st.tuples(st.just("reverify"), w, rid, st.booleans()),
        "hypothesize": st.tuples(
            st.just("hypothesize"), w, st.sampled_from(_O_HYPS),
            st.sampled_from(((),) * 7 + tuple((d,) for d in
                                              _O_HYPS + _O_OBS))),
        "observe": st.tuples(st.just("observe"), w,
                             st.sampled_from(_O_OBS), rid),
        "evaluate": st.tuples(st.just("evaluate"), w, st.sampled_from(
            _O_HYPS * 4 + ("o1", "obs-0"))),
        "status": st.tuples(st.just("status"), w, st.sampled_from(_O_STATUS)),
        "propagate": st.tuples(st.just("propagate"), w),
        "freshness": st.tuples(st.just("freshness"), w,
                               st.sampled_from(_O_FRESH),
                               st.sampled_from(("owner", "owner", "agent-a"))),
        "step": st.tuples(st.just("step"), w, st.integers(1, 4)),
        "foreign": st.tuples(st.just("foreign"), w,
                             st.sampled_from(_P_IDS)),
        **_house_ops(st),
    }
    forged = st.tuples(st.just("forge"), w, st.sampled_from(_O_FORGED))
    return st.tuples(
        _ops(kinds, {"verify": 3, "withdraw": 2, "reverify": 1,
                     "hypothesize": 4, "observe": 5, "evaluate": 5,
                     "status": 3, "propagate": 3, "freshness": 1, "step": 1,
                     "foreign": 1, "catch_up": 2, "reopen": 1}, "verify"),
        st.one_of(st.none(), forged)).map(
            lambda t: t[0] + ([t[1]] if t[1] else []))


def _o_fixed() -> list:
    """A result VERIFIED on a report stating its agreement, observed by a
    writer loaded before it was (AUD-112); one withdrawn and VERIFIED again
    on such a report, observed by a writer that read it before; a
    hypothesis resting on another; the two observations disagreeing, so
    the verdict is INCONCLUSIVE and nothing is concluded on it; lost
    currency carried; and each forgery the store refuses, closing the
    history (AUD-111). And a policy that runs until
    another subsystem's record: an observation lapsing when it is recorded,
    the verdict renewed by a re-observation, concluded on, and its result
    withdrawn."""
    return [[("verify", 0, "rec-0", True), ("observe", 1, "obs-0", "rec-0"),
             ("verify", 2, "rec-1", False), ("catch_up", 0, "anchored"),
             ("withdraw", 2, "rec-1"), ("reverify", 2, "rec-1", True),
             ("observe", 0, "obs-1", "rec-1"),
             ("hypothesize", 2, "h1", ("h0",)), ("evaluate", 1, "h0"),
             ("status", 0, ("o1", "CONCLUDED", ("h0",))),
             ("withdraw", 1, "rec-0"), ("propagate", 2),
             ("forge", 0, how)]
            for how in _O_FORGED] + [
        [("freshness", 0, _O_FRESH[2], "owner"),
         ("verify", 1, "rec-0", False), ("observe", 2, "obs-0", "rec-0"),
         ("evaluate", 0, "h0"), ("foreign", 1, "p0"),
         ("observe", 0, "obs-1", "rec-0"), ("evaluate", 1, "h0"),
         ("status", 2, ("o1", "CONCLUDED", ("h0",))), ("propagate", 0),
         ("withdraw", 1, "rec-0"), ("propagate", 2),
         ("catch_up", 0, "full")]]


class _Research(_Search):
    refusal = (R.ResearchError, StoreError, TransitionError)

    def setup(self, path) -> None:
        # evidence is content-addressed and shared, as a deployment's is:
        # a ledger loaded beside a writer reads the same bundles
        self.ev = EvidenceStore(path.parent / "evidence")
        self.pids: dict = {}
        log = EventLog(path)
        self.make(log).load().register(
            objective_id="o1", statement="is it below 400 K?",
            owner="owner", max_steps=3, max_inference_calls=3)
        ctx = PR.assemble_context("q", retrieve=lambda q, k: {"hits": []})
        for hid in _O_HYPS:
            env = PR.ProposalEnvelope.parse(PR.envelope(
                {"kind": "HYPOTHESIS", "provider": None, "model": None,
                 "rationale": f"proposal {hid}",
                 "request": {"hypothesis_id": hid, "statement": hid,
                             "prediction": dict(_O_PRED),
                             "depends_on": []}},
                context=ctx, agent_id="agent-a",
                adapter=PR.RecordedFixtureAdapter("")))
            log.append(actor=PR.INGRESS_ID, action=PR.ACT_PROPOSAL_RECEIVE,
                       target=env.proposal_id,
                       payload={"envelope": env.record,
                                "envelope_digest": env.digest(),
                                "received_by": PR.INGRESS_ID,
                                "authority": PR.AUTHORITY})
            self.pids[hid] = env.proposal_id
        # one hypothesis recorded before any writer reads, so that verdicts
        # are reached; the others are the search's
        self.make(log).load().hypothesize(
            hypothesis_id="h0", objective_id="o1", statement="h0",
            prediction=dict(_O_PRED), depends_on=[],
            proposal_id=self.pids["h0"], proposed_by="agent-a")

    def make(self, log):
        return R.ResearchLedger(log, evidence=self.ev,
                                clock=lambda: _O_CLOCK)

    def held(self, p) -> dict:
        return {"recs": {rid: (r.kind, r.status, r.body, r.seq,
                               tuple(r.basis), r.reason, tuple(r.history))
                         for rid, r in sorted(p._recs.items())},
                "sci": {rid: (s["state"], s["evidence"], s["depends_on"],
                              tuple(s["history"]))
                        for rid, s in sorted(p._sci.items())},
                "proposals": dict(p._proposals),
                "steps": {o: dict(s) for o, s in p._steps.items()},
                "freshness": {k: (f["body"], f["seq"], f["by"])
                              for k, f in p._freshness.items()},
                "by_source": {k: list(v) for k, v in p._by_source.items()},
                "observed_at": dict(p._observed_at),
                "last_seen": dict(p._last_seen),
                "latest_wall": p._latest_wall,
                "position": (p._folded_through, p._folded_hash)}

    def position(self, p) -> int:
        return p._folded_through

    def resolve(self, op, fresh):
        if op[0] == "foreign":
            _, w, pid = op
            version = len(PolicyStore(fresh.log).load().versions(pid)) + 1
            return ("foreign", w, pid, version)
        if op[0] in ("verify", "reverify"):
            # a report of its own for each verification: the store refuses
            # a record verified again on a report it already carries (I3)
            n = sum(1 for r in _records(fresh.log.path, 0)
                    if r[1] == "record.transition"
                    and r[3].get("record_id") == op[2]
                    and r[3].get("dst") == "VERIFIED")
            return (*op, n)
        return op

    def write(self, p, op) -> None:
        kind = op[0]
        if kind in ("verify", "reverify", "withdraw"):
            # another subsystem's records, made through the store
            store = AuthorityStore(p.log, evidence=self.ev).load()
            rid = op[2]
            if kind == "verify":
                store.create(record_id=rid, kind="result",
                             proposer="governed", evidence={
                                 "result_bundle": self.ev.put(
                                     _o_bundle(rid))})
            if kind == "withdraw":
                store.transition(
                    record_id=rid, dst=State.STALE, actor="system",
                    role=Role.SYSTEM, evidence={"invalidated_by": self.ev.put(
                        f"{rid}: its input was withdrawn".encode())},
                    stale_reason="its input was withdrawn")
                return
            store.transition(record_id=rid, dst=State.UNDER_REVIEW,
                             actor="reviewer", role=Role.VERIFIER)
            report = dict(_O_AGREED) if op[3] else {}
            store.transition(
                record_id=rid, dst=State.VERIFIED, actor="reviewer",
                role=Role.VERIFIER, evidence={
                    "verification_report": self.ev.put(json.dumps(
                        {**report, "verification": f"{rid}/{op[4]}"}
                    ).encode())})
        elif kind == "hypothesize":
            _, _, hid, deps = op
            p.hypothesize(hypothesis_id=hid, objective_id="o1",
                          statement=hid, prediction=dict(_O_PRED),
                          depends_on=list(deps), proposal_id=self.pids[hid],
                          proposed_by="agent-a")
        elif kind == "observe":
            _, _, oid, rid = op
            p.observe(observation_id=oid, objective_id="o1", record_id=rid,
                      bundle_bytes=_o_bundle(rid))
        elif kind == "evaluate":
            p.evaluate_hypothesis(op[2])
        elif kind == "status":
            target, status, basis = op[2]
            p.set_status(target, status, reason="the search's",
                         basis=list(basis))
        elif kind == "propagate":
            p.propagate()
        elif kind == "freshness":
            (fkind, params), actor = op[2], op[3]
            p.record_freshness(
                policy_id=f"fresh-{fkind}", objective_id="o1",
                model_id="thermal.slab_transient", kind=fkind,
                params=dict(params), actor=actor,
                rationale="how long a run of it stays current")
        elif kind == "step":
            p.record_step(objective_id="o1", step=op[2], proposal_id=None,
                          act="INFER", outcome="OK")
        elif kind == "foreign":
            _, _, pid, version = op
            PolicyStore(p.log).load().publish(
                _p_doc(pid, version, Effect.ALLOW, False), actor="ops")

    def catch_up(self, p, route) -> None:
        if route == "full":
            p._fold_anchor = None
        p._fold_new()

    def agree(self, fresh, sub, path) -> None:
        assert not sub.anomalies, sub.anomalies
        assert {rid: (r["kind"], r["status"], tuple(r["basis"]))
                for rid, r in sub.research.items()} == {
            rid: (r.kind, r.status, tuple(r.basis))
            for rid, r in fresh._recs.items()}
        # a record's state is the one both readers take from the store's
        # rules (AUD-111)
        assert {rid: s["state"] for rid, s in sub.sci_states.items()} == {
            rid: s["state"] for rid, s in fresh._sci.items()}
        assert sub.research_steps == {o: len(s) for o, s in
                                      fresh._steps.items() if s}

    def run(self, d, ops) -> collections.Counter:
        forged = ops[-1] if ops[-1][0] == "forge" else None
        n = super().run(d, ops[:-1] if forged else ops)
        if forged is not None:
            self.forge(d / "log.jsonl", forged)
            n["forged"] += 1
        return n

    def forge(self, path, op) -> None:
        """A result made VERIFIED past the store, and an observation read
        from it appended past the ledger: the ledger refuses the history in
        the store's words, along either route, as the store does; and the
        subsystem replay takes no state from the forged move and notes the
        observation (AUD-111)."""
        how = op[2]
        anchored, whole = self.load(path), self.load(path)
        dg = self.ev.put(_o_bundle("rec-0"))
        store = AuthorityStore(EventLog(path), evidence=self.ev).load()
        store.create(record_id="rec-x", kind="result", proposer="governed",
                     evidence={"result_bundle": dg})
        if how != "past review":
            store.transition(record_id="rec-x", dst=State.UNDER_REVIEW,
                             actor="reviewer", role=Role.VERIFIER)
        EventLog(path).append(
            actor="governed" if how == "by its proposer" else "reviewer",
            action="record.transition", target="rec-x", payload={
                "record_id": "rec-x",
                "src": "PROPOSED" if how == "past review" else "UNDER_REVIEW",
                "dst": "VERIFIED", "role": "VERIFIER",
                "evidence": {} if how == "on no report" else {
                    "verification_report": self.ev.put(b"a report")},
                "policy_id": None, "stale_reason": None,
                "edge_reason": "forged", "idempotency_key": None})
        ev = EventLog(path).append(
            actor=R.CONTROLLER_ID, action=R.ACT_OBSERVATION, target="obs-x",
            payload={"observation": {
                "observation_id": "obs-x", "objective_id": "o1",
                "record_id": "rec-x", "result_bundle": dg,
                "model_id": "thermal.slab_transient",
                "values": R.values_of(json.loads(_o_bundle("rec-0")))}})
        words = "would be refused today"
        with pytest.raises(R.ResearchError, match=words):
            self.load(path)
        with pytest.raises(R.ResearchError, match=words):
            anchored._fold_new()
        whole._fold_anchor = None
        with pytest.raises(R.ResearchError, match=words):
            whole._fold_new()
        with pytest.raises(StoreError, match=words):
            AuthorityStore(EventLog(path), evidence=self.ev).load()
        sub = reconstruct_subsystems(EventLog(path))
        assert [a for a in sub.anomalies if a.startswith(f"seq {ev.seq}: ")
                and "an observation read from a record that is" in a], \
            sub.anomalies
        assert sub.sci_states["rec-x"]["state"] != "VERIFIED"


def test_research_written_by_several_writers_agrees_everywhere(
        tmp_path_factory):
    """Wave B. Every research ledger holds what a load of the history up to
    its own position holds, after every operation; each record, verdict,
    status, policy and step decides as a ledger just loaded decides -- an
    observation read by a writer behind the log among them (AUD-112); the
    second reader agrees with a fresh load; and a result made VERIFIED past
    the store, closing a history, grounds an observation in neither reader
    (AUD-111)."""
    totals = _search(tmp_path_factory, _Research(), _o_history(),
                     fixed=_o_fixed())
    assert totals["writes"] and totals["behind"] and totals["forged"], \
        totals


# ==========================================================================
# THE INFERENCE GATEWAY
#
# Three processes of one gateway, under its one actor. Spending authority
# granted by the root and by another, on the terms it was granted on and on
# others, and withdrawn by its issuer and by another. Questions asked under
# keys that come again, by callers a budget names and ones it does not, for
# contexts recorded under the policy in force, under one a later version
# superseded and under one that runs out; reserved by writers behind the
# log, dispatched and settled by them at every outcome, inside the lease and
# past it, or asked whole of a scripted provider; leases run out and
# recovery settles them; the rate window and the totals fill. And, closing
# a history, a record the gateway's parse refuses, appended past it: a
# budget, a request, or an answer naming no response (AUD-114).
# ==========================================================================
from agent_substrate import inference as I  # noqa: E402
from agent_substrate.context import (  # noqa: E402
    ContextBuilder, Tier, record_context,
)

_G_POLICY = "inference.default"
_G_MODEL = "fixture-model"
_G_PROVIDER = "fixture-provider"
#: The search's clock starts past every wall time another subsystem's
#: record carries -- those are the host's -- so a lease, the rate window
#: and a policy's expiry are judged on the search's own time everywhere.
_G_T0 = 4_000_000_000.0
#: Version 2 of the policy runs out 100 s into a history.
_G_EXPIRES = {2: _G_T0 + 100.0}
#: (task, policy version) of each context a request may name; the first
#: three are recorded before any writer reads.
_G_CTX = (("t1", 1), ("t2", 1), ("t1", 2), ("t1", 3))
#: (max_output_tokens, timeout_s, max_attempts, model): within every
#: bound, one attempt only, over the per-request bound, and for a model no
#: budget covers
_G_SIZES = ((100, 5, 3, _G_MODEL), (100, 5, 1, _G_MODEL),
            (2000, 5, 3, _G_MODEL), (100, 5, 3, "other-model"))
#: The question each idempotency key names -- (budget, context, caller,
#: size) -- as the step that holds the key asks it
_G_QUESTIONS = {"k0": ("b1", 0, "researcher-a", 0),
                "k1": ("b2", 1, "researcher-b", 0),
                "k2": ("b2", 0, "researcher-a", 1),
                "k3": ("b1", 2, "researcher-a", 0),
                "k4": ("b3", 1, "researcher-a", 0),
                "k5": ("b2", 3, "researcher-a", 0)}
_G_KEYS = tuple(_G_QUESTIONS)
#: How a question departs from its key's, in one field (index, value): a
#: different question under a key another holds, unless it is the first
_G_ASKED = ((None, None),) * 8 + (
    (0, "b1"), (0, "b4"), (2, "researcher-b"), (2, I.GATEWAY_ID), (1, 1),
    (1, 2), (3, 2), (3, 3))
#: Seconds the clock moves: 30 past a reservation is its dispatch's last
#: moment, 35 its lease's, and 60 its rate window's.
_G_TICKS = (1, 5, 30, 31, 36, 61)
_G_OUTCOMES = (I.OK, I.OK, I.SCHEMA_REFUSED, I.PROVIDER_ERROR, I.TIMEOUT,
               I.CANCELLED, I.NOT_SENT, I.LOST)
#: How an OK settlement is stated: usage within the reservation, over it,
#: none, or no response
_G_SETTLE = ("within", "within", "over", "no usage", "no response")
_G_USAGE = {"within": {"input_tokens": 100, "output_tokens": 50},
            "over": {"input_tokens": 5000, "output_tokens": 50}}
#: What the scripted provider answers a whole question with
_G_REPLIES = ("ok", "ok", "flaky", "error", "timeout", "malformed",
              "no usage")
_G_RESPONSE = json.dumps({
    "kind": "MODEL_RUN", "provider": "some-provider", "model": "some-model",
    "rationale": "run the transient slab at the documented point",
    "request": {"model_id": "thermal.slab_transient",
                "model_version": "1.0.0", "parameters": {"n": 1}}},
    sort_keys=True).encode()
_G_FORGED = ("budget: max_calls 0", "budget: models out of order",
             "budget: a caller twice", "budget: a provider that is no name",
             "budget: a per-request bound it does not have",
             "request: another response schema",
             "request: a prompt digest that is not one",
             "request: no purpose", "request: a key that is no name",
             "request: no output tokens",
             "answer: a response digest that is not one")


def _g_policy(version, pid=_G_POLICY):
    return document(policy_id=pid, version=version,
                    not_after=_G_EXPIRES.get(version) if pid == _G_POLICY
                    else None,
                    rules=(rule(rule_id="r", effect=Effect.ALLOW,
                                actions=("infer",), subjects=(ANY,),
                                roles=(ANY,), resources=(ANY,)),))


_G_BUILT: dict = {}


def _g_context(task, version, pid=_G_POLICY):
    """A context built for ``task`` under ``pid@version``: the same one,
    byte for byte, every time it is asked for."""
    if (task, version, pid) not in _G_BUILT:
        b = ContextBuilder(task_id=task, purpose="propose a model run",
                           policy_identity=f"{pid}@{version}",
                           policy_digest=_g_policy(version, pid).digest(),
                           at_seq=0)
        b.add(item_id="instr", tier=Tier.OWNER_INSTRUCTION,
              text=f"propose one run of the transient slab for {task}")
        b.add(item_id="policy", tier=Tier.SYSTEM_POLICY,
              text=f"policy {pid}@{version}")
        b.add(item_id="state", tier=Tier.TASK_STATE, text="no runs yet")
        _G_BUILT[(task, version, pid)] = b.build(budget_bytes=10_000)
    return _G_BUILT[(task, version, pid)]


def _g_request(bid, key, ci, caller, size, ctx=None):
    ctx = ctx or _g_context(*_G_CTX[ci])
    tokens, timeout, attempts, model = _G_SIZES[size]
    return I.InferenceRequest.for_prompt(
        I.render_prompt(ctx), context=ctx, budget_id=bid, caller=caller,
        model=model, idempotency_key=key, max_output_tokens=tokens,
        max_output_bytes=4000, timeout_s=timeout, max_attempts=attempts)


def _g_ask(key, how):
    """The question asked under ``key``: its own, or departing as ``how``
    says. As (budget, key, context, caller, size)."""
    q = list(_G_QUESTIONS[key])
    if how[0] is not None:
        q[how[0]] = how[1]
    bid, ci, caller, size = q
    return (bid, key, ci, caller, size)


def _g_budget(bid, terms="as granted"):
    """b1 roomy; b2 tight -- four calls, two requests' output tokens and
    three calls a minute, for two callers; b3 one call a minute; b4 roomy.
    On other terms, one call fewer. b1, b2 and b3 are granted before any
    writer reads, b4 by the search, and b5 never."""
    tight = bid == "b2"
    calls = (4 if tight else 20) - (terms != "as granted")
    return I.Budget(
        budget_id=bid, provider=_G_PROVIDER, models=(_G_MODEL,),
        callers=("researcher-a", "researcher-b") if tight
        else ("researcher-a",),
        max_calls=calls, max_cost_micro=10_000_000,
        max_input_tokens=1_000_000,
        max_output_tokens=200 if tight else 100_000, window_s=60,
        max_calls_per_window={"b2": 3, "b3": 1}.get(bid, 20),
        max_input_bytes=100_000,
        max_request_output_tokens=1000, max_output_bytes=10_000,
        max_timeout_s=30, max_attempts=3,
        prices={_G_MODEL: {"input": 1_000_000, "output": 2_000_000}})


def _g_history():
    from hypothesis import strategies as st
    w = st.integers(0, _WRITERS - 1)
    ask = st.builds(_g_ask, st.sampled_from(_G_KEYS),
                    st.sampled_from(_G_ASKED))
    kinds = {
        "publish": st.tuples(st.just("publish"), w, st.sampled_from(
            ("b1", "b2", "b3", "b4", "b4")), st.sampled_from(
            ("owner",) * 4 + ("mallory",)), st.sampled_from(
            ("as granted",) * 3 + ("other terms",))),
        "withdraw": st.tuples(st.just("withdraw"), w, st.sampled_from(
            ("b1", "b2", "b3", "b4", "b5")), st.sampled_from(
            ("owner", "owner", "mallory"))),
        "reserve": st.tuples(st.just("reserve"), w, ask),
        "dispatch": st.tuples(st.just("dispatch"), w, st.integers(0, 7)),
        "settle": st.tuples(st.just("settle"), w, st.integers(0, 7),
                            st.sampled_from(_G_OUTCOMES),
                            st.sampled_from(_G_SETTLE)),
        "infer": st.tuples(st.just("infer"), w, ask,
                           st.sampled_from(_G_REPLIES)),
        "recover": st.tuples(st.just("recover"), w),
        "tick": st.tuples(st.just("tick"), w, st.sampled_from(_G_TICKS)),
        "policy": st.tuples(st.just("policy"), w),
        "context": st.tuples(st.just("context"), w,
                             st.integers(0, len(_G_CTX) - 1)),
        **_house_ops(st),
    }
    forged = st.tuples(st.just("forge"), w, st.sampled_from(_G_FORGED))
    return st.tuples(
        _ops(kinds, {"publish": 2, "withdraw": 1, "reserve": 5,
                     "dispatch": 4, "settle": 3, "infer": 3, "recover": 3,
                     "tick": 5, "policy": 1, "context": 2, "catch_up": 2,
                     "reopen": 1}, "publish"),
        st.one_of(st.none(), forged)).map(
            lambda t: t[0] + ([t[1]] if t[1] else []))


def _g_fixed() -> list:
    """A question asked by one writer and again by a writer behind it while
    its attempt is open; dispatched at its lease's last moment and
    answered. A second question under the key the first holds. A third,
    not dispatched by its lease's last moment and settled NOT_SENT by
    recovery, the settlement its own writer then tried not written; asked
    again, dispatched and settled LOST by recovery; asked a third time and
    answered over its reservation; and asked again, answered already.
    A budget granted by another than the root and re-granted on other
    terms; a tight one whose rate window fills and passes, whose output
    tokens and calls run out, withdrawn by another and by its issuer, and
    asked of after. A context superseded by a later policy version, the
    context built for that version granted until the version runs out, and
    the one after it. Whole questions of a provider that fails first and
    answers, that is asked again, that fails with one attempt allowed, that
    answers what no parser reads, that times out until the budget refuses
    the next attempt, and that states no usage. And each record the
    gateway's parse refuses, closing a history (AUD-114)."""
    a = ("b1", "k0", 0, "researcher-a", 0)
    third = ("b1", "k1", 0, "researcher-a", 0)
    tight = ("b2", "k1", 1, "researcher-b", 0)
    tight2 = ("b2", "k2", 0, "researcher-a", 1)
    tight3 = ("b2", "k0", 1, "researcher-b", 0)
    histories = [
        [("reserve", 0, a), ("reserve", 1, a), ("tick", 2, 30),
         ("dispatch", 2, 0), ("settle", 1, 0, I.OK, "within"),
         ("reserve", 2, ("b1", "k0", 1, "researcher-a", 0)),
         ("reserve", 1, third), ("tick", 0, 31), ("dispatch", 0, 1),
         ("tick", 0, 5), ("recover", 1), ("settle", 0, 0, I.LOST, "within"),
         ("reserve", 2, third), ("dispatch", 1, 0), ("tick", 2, 36),
         ("recover", 0), ("reserve", 1, third), ("dispatch", 2, 0),
         ("settle", 0, 0, I.OK, "over"), ("catch_up", 2, "full"),
         ("reserve", 0, third)],
        [("publish", 0, "b4", "mallory", "as granted"),
         ("publish", 1, "b2", "owner", "as granted"),
         ("publish", 2, "b2", "owner", "other terms"),
         ("reserve", 0, tight), ("settle", 1, 0, I.CANCELLED, "within"),
         ("reserve", 1, tight), ("dispatch", 2, 0),
         ("settle", 0, 0, I.TIMEOUT, "within"), ("reserve", 2, tight),
         ("reserve", 0, tight2), ("settle", 1, 0, I.CANCELLED, "within"),
         ("reserve", 0, tight2), ("tick", 1, 61), ("reserve", 2, tight2),
         ("reserve", 1, tight3), ("withdraw", 0, "b2", "mallory"),
         ("withdraw", 1, "b2", "owner"), ("withdraw", 2, "b2", "owner"),
         ("reserve", 0, ("b2", "k5", 1, "researcher-b", 0))],
        [("policy", 0), ("reserve", 1, a),
         ("reserve", 0, ("b1", "k1", 2, "researcher-a", 0)),
         ("tick", 1, 36), ("tick", 1, 36), ("tick", 2, 31),
         ("reserve", 2, ("b1", "k2", 2, "researcher-a", 0)),
         ("policy", 1), ("context", 0, 3),
         ("reserve", 1, ("b1", "k2", 3, "researcher-a", 0)),
         ("recover", 0)],
        [("infer", 0, a, "flaky"), ("infer", 1, a, "ok"),
         ("infer", 2, ("b1", "k1", 0, "researcher-a", 1), "error"),
         ("infer", 0, ("b1", "k1", 0, "researcher-a", 1), "ok"),
         ("infer", 1, ("b1", "k2", 1, "researcher-a", 0), "malformed"),
         ("infer", 2, ("b5", "k2", 1, "researcher-a", 0), "ok"),
         ("infer", 0, ("b2", "k5", 1, "researcher-b", 0), "timeout"),
         ("infer", 1, ("b1", "k3", 1, "researcher-a", 0), "no usage"),
         ("reopen", 0), ("catch_up", 1, "anchored")],
    ]
    out = list(histories)
    for i, form in enumerate(_G_FORGED):
        out.append(histories[i % len(histories)][:6] + [("forge", i % 3,
                                                          form)])
    return out


class _Inference(_Search):
    refusal = (I.InferenceError, PolicyError)
    #: a reservation the budget refuses is recorded as refused (B2)
    refusal_records = (I.ACT_RESERVE,)

    def setup(self, path) -> None:
        self.now, self.reply = _G_T0, "ok"
        # transcripts are content-addressed and shared, as a deployment's
        # are: a gateway loaded beside a writer reads the same responses
        self.ts = EvidenceStore(path.parent / "transcripts")
        log = EventLog(path)
        CapabilityLedger(log).load().anoint(actor="owner")
        PolicyStore(log).load().publish(_g_policy(1), actor="owner")
        for task, version in _G_CTX[:3]:
            record_context(log, _g_context(task, version).manifest,
                           actor="context-builder")
        gw = self.make(log).load()
        for bid in ("b1", "b2", "b3"):
            gw.publish_budget(_g_budget(bid), actor="owner")

    def make(self, log):
        return I.InferenceGateway(
            log, transcripts=self.ts, policies=PolicyStore(log).load(),
            provider=I.FixtureProvider(_G_PROVIDER, self._reply),
            clock=lambda: self.now, sleep=lambda s: None)

    def _reply(self, req, prompt, n):
        how = self.reply
        if how == "flaky":
            how = "error" if n == 1 else "ok"
        if how == "error":
            return I.ProviderReply("ERROR", error="the search's")
        if how == "timeout":
            return I.ProviderReply(I.TIMEOUT)
        body = (b'{"not": "a response"}' if how == "malformed"
                else _G_RESPONSE)
        return I.ProviderReply(
            "OK", body, None if how == "no usage"
            else dict(_G_USAGE["within"]),
            {"provider": "claimed-p", "model": "claimed-m"})

    def held(self, p) -> dict:
        return {"root": p._root,
                "budgets": {bid: (st.budget.digest(), st.issued_by, st.seq,
                                  st.withdrawn_seq, st.calls, st.held_cost,
                                  st.held_in, st.held_out,
                                  tuple(st.reserve_times))
                            for bid, st in sorted(p._budgets.items())},
                "attempts": {key: (req.request_id, a.actor, a.reserve_seq,
                                   a.reserved_in, a.reserved_out,
                                   a.reserved_cost, a.lease_until,
                                   a.timeout_s, a.dispatch_seq, a.result,
                                   a.result_seq)
                             for key, (a, req) in sorted(
                                 p._attempts.items())},
                "requests": {rid: sorted(atts) for rid, atts in
                             sorted(p._requests.items())},
                "keys": dict(p._keys),
                "contexts": {d: s for d, (s, _m) in p._contexts.items()},
                "latest_wall": p._latest_wall,
                "position": (p._folded_through, p._folded_hash)}

    def position(self, p) -> int:
        return p._folded_through

    def resolve(self, op, fresh):
        kind = op[0]
        if kind == "tick":
            # the one clock every gateway reads, moved once
            self.now += op[2]
        elif kind in ("dispatch", "settle"):
            # an attempt a fresh load holds: an open one, mostly
            every = sorted(fresh._attempts)
            open_ = [k for k in every if fresh._attempts[k][0].result is None]
            pool = open_ if open_ and op[2] < 6 else every
            return (kind, op[1], pool[op[2] % len(pool)] if pool else None,
                    *op[3:])
        elif kind == "policy":
            version = len(PolicyStore(fresh.log).load().versions(
                _G_POLICY)) + 1
            return (kind, op[1], version if version <= 3 else None)
        return op

    def write(self, p, op) -> None:
        kind = op[0]
        if kind == "publish":
            _, _, bid, who, terms = op
            p.publish_budget(_g_budget(bid, terms), actor=who)
        elif kind == "withdraw":
            _, _, bid, who = op
            p.withdraw_budget(bid, actor=who, reason="spent")
        elif kind == "reserve":
            try:
                p._reserve(_g_request(*op[2]), I.render_prompt(
                    _g_context(*_G_CTX[op[2][2]])))
            except I._Answered:
                pass                  # answered already: nothing reserved
        elif kind in ("dispatch", "settle"):
            key = op[2]
            if key is None:
                return
            if key not in p._attempts:
                # a writer acts on an attempt it has read: the one it
                # reserved, or one a catch-up brought
                p._fold_new()
            att, req = p._attempts[key]
            try:
                if kind == "dispatch":
                    p._dispatch(att)
                    return
                outcome, how = op[3], op[4]
                ok = outcome == I.OK
                resp = (self.ts.put(_G_RESPONSE,
                                    media_type="application/json")
                        if ok and how != "no response" else None)
                p._settle(att, req, outcome,
                          usage=dict(_G_USAGE[how]) if ok and how in
                          _G_USAGE else None, response_sha256=resp,
                          response_bytes=len(_G_RESPONSE) if resp else None,
                          claimed=None, error="" if ok else "the search's",
                          latency_ms=1)
            except I._Settled:
                pass                  # settled by another first: nothing
        elif kind == "infer":
            self.reply = op[3]
            req = _g_request(*op[2])
            try:
                p.infer(req, I.render_prompt(_g_context(*_G_CTX[op[2][2]])))
            except I.InferenceRefused:
                # a retry the budget refused, after attempts recorded
                # before it: what was written is compared, not the verdict
                pass
        elif kind == "recover":
            p.recover()
        elif kind == "policy":
            if op[2] is not None:
                PolicyStore(p.log).load().publish(_g_policy(op[2]),
                                                  actor="owner")
        elif kind == "context":
            record_context(p.log, _g_context(*_G_CTX[op[2]]).manifest,
                           actor="context-builder")

    def catch_up(self, p, route) -> None:
        if route == "full":
            p._fold_anchor = None
        p._fold_new()

    def agree(self, fresh, sub, path) -> None:
        assert not sub.anomalies, sub.anomalies
        assert sub.root_issuer == fresh._root
        assert {bid: (b["issued_by"], b["digest"], b["withdrawn_seq"],
                      b["calls"], b["cost"], b["in"], b["out"],
                      tuple(b["times"]))
                for bid, b in sub.inference_budgets.items()} == {
            bid: (st.issued_by, st.budget.digest(), st.withdrawn_seq,
                  st.calls, st.held_cost, st.held_in, st.held_out,
                  tuple(st.reserve_times))
            for bid, st in fresh._budgets.items()}
        assert {key: (a["actor"], a["in"], a["out"], a["cost"],
                      a["lease_until"], a["dispatch_seq"],
                      a["result"] and (a["result"]["outcome"],
                                       a["result"]["response_sha256"],
                                       a["result"]["cost"]))
                for key, a in sub.inference_attempts.items()} == {
            key: (att.actor, att.reserved_in, att.reserved_out,
                  att.reserved_cost, att.lease_until, att.dispatch_seq,
                  att.result and (att.result["outcome"],
                                  att.result["response_sha256"],
                                  att.result["cost_micro"]))
            for key, (att, _req) in fresh._attempts.items()}
        assert sub.inference_keys == fresh._keys
        assert {d: c["seq"] for d, c in sub.context_manifests.items()} == {
            d: s for d, (s, _m) in fresh._contexts.items()}

    def run(self, d, ops) -> collections.Counter:
        forged = ops[-1] if ops[-1][0] == "forge" else None
        n = super().run(d, ops[:-1] if forged else ops)
        if forged is not None:
            self.forge(d / "log.jsonl", forged)
            n["forged"] += 1
        return n

    def forge(self, path, op) -> None:
        """A record the gateway's parse refuses, appended past it: the
        gateway refuses the history, on a load and along either route of a
        catch-up, and the second reader notes the record (AUD-114)."""
        form = op[2]
        anchored, whole = self.load(path), self.load(path)
        log = EventLog(path)
        what, _, how = form.partition(": ")
        if what == "budget":
            body = _g_budget("b9").body()
            {"max_calls 0": lambda: body["limits"].update(max_calls=0),
             "models out of order": lambda: (
                 body.update(models=["zz-model", _G_MODEL]),
                 body["prices"].update(
                     {"zz-model": {"input": 1, "output": 1}})),
             "a caller twice": lambda: body.update(
                 callers=["researcher-a", "researcher-a"]),
             "a provider that is no name": lambda: body.update(
                 provider="no name!"),
             "a per-request bound it does not have": lambda: body[
                 "per_request"].update(extra=1)}[how]()
            ev = log.append(actor="owner", action=I.ACT_BUDGET, target="b9",
                            payload={"budget": body,
                                     "budget_digest": digest(body)})
        elif what == "request":
            req = _g_request("b1", "kx", 0, "researcher-a", 0).body()
            req.update({"another response schema": {
                            "response_schema": "free-text/1"},
                        "a prompt digest that is not one": {
                            "prompt_sha256": "p" * 64},
                        "no purpose": {"purpose": ""},
                        "a key that is no name": {
                            "idempotency_key": "not a name!"},
                        "no output tokens": {"max_output_tokens": 0}}[how])
            rid = "infer-" + digest(req)
            ev = log.append(
                actor=I.GATEWAY_ID, action=I.ACT_RESERVE, target=rid,
                wall_time=self.now, payload={
                    "request_id": rid, "request": req, "attempt": 1,
                    "granted": False, "refusal": "BUDGET_UNKNOWN",
                    "reason": "", "reserved": None, "lease_until": None})
        else:
            # a question granted and dispatched on spending of its own, for
            # a context under a policy of its own, and answered past the
            # gateway with no response it could read
            gw = self.load(path)
            gw.publish_budget(_g_budget("b9"), actor="owner")
            PolicyStore(log).load().publish(
                _g_policy(1, "inference.forge"), actor="owner")
            ctx = _g_context("tx", 1, "inference.forge")
            record_context(log, ctx.manifest, actor="context-builder")
            req = _g_request("b9", "kx", 0, "researcher-a", 0, ctx=ctx)
            att = gw._reserve(req, I.render_prompt(ctx))
            gw._dispatch(att)
            usage = dict(_G_USAGE["within"])
            cost, _, _, over = I.settlement(
                att, I.OK, usage, gw._budgets["b9"].budget.prices, _G_MODEL)
            ev = log.append(
                actor=I.GATEWAY_ID, action=I.ACT_RESULT,
                target=req.request_id, wall_time=self.now, payload={
                    "request_id": req.request_id, "attempt": att.attempt,
                    "outcome": I.OK, "dispatched": True, "usage": usage,
                    "cost_micro": cost, "overrun": over,
                    "response_sha256": "not-a-digest",
                    "response_bytes": len(_G_RESPONSE), "claimed": None,
                    "error": "", "latency_ms": 1, "settled_by": "gateway"})
        with pytest.raises(I.InferenceError):
            self.load(path)
        with pytest.raises(I.InferenceError):
            anchored._fold_new()
        whole._fold_anchor = None
        with pytest.raises(I.InferenceError):
            whole._fold_new()
        sub = reconstruct_subsystems(EventLog(path))
        assert [a for a in sub.anomalies if a.startswith(f"seq {ev.seq}: ")
                and "inference" in a], (form, sub.anomalies)


def test_inference_written_by_several_writers_agrees_everywhere(
        tmp_path_factory, monkeypatch):
    """Wave B. Every gateway holds what a load of the history up to its own
    position holds, after every operation; each grant, withdrawal,
    reservation, dispatch, settlement, recovery and whole question decides
    as a gateway just loaded decides; the second reader agrees with a fresh
    load; and a record the gateway's parse refuses, closing a history, is
    refused by both readers (AUD-114)."""
    # a question asked whole records how long the provider took: the host's
    # time, and the one field two gateways deciding alike write apart
    monkeypatch.setattr(I, "_ms", lambda start: 1)
    totals = _search(tmp_path_factory, _Inference(), _g_history(),
                     fixed=_g_fixed())
    assert totals["writes"] and totals["behind"] and totals["forged"], \
        totals


# ==========================================================================
# THE ROLE DELEGATIONS
#
# Grants of a fixed registry delegated by their holders and by others: grants
# that may be delegated and one that may not, a root role, a grant that holds
# throughout, one that ends, one that begins late and one revoked
# mid-history; delegations narrower than their parents and wider, to their
# delegators and to others, outlasting their parents and not; revoked by
# their delegators and by others, once and again. Another subsystem's
# records fall between them and carry the log across each grant's edges.
# ==========================================================================
_RD_REG = RL.RoleRegistry([
    RL.RoleGrant("g-ann", "ann", RL.VERIFIER, ("kind:note",),
                 may_delegate=True),
    RL.RoleGrant("g-bob", "bob", RL.PROPOSER, ("kind:*",),
                 valid_until_seq=8, may_delegate=True),
    RL.RoleGrant("g-cat", "cat", RL.PROMOTER, ("kind:note", "tool:t1"),
                 valid_from_seq=4, may_delegate=True),
    RL.RoleGrant("g-dan", "dan", RL.VERIFIER, ("kind:*",)),
    RL.RoleGrant("g-eve", "eve", RL.EXECUTOR, ("tool:*",),
                 revoked_at_seq=10, revocation_reason="compromised",
                 may_delegate=True),
    RL.RoleGrant("g-fay", "fay", RL.VERIFIER, ("kind:*",),
                 may_delegate=True),
    RL.RoleGrant("g-own", "owner", RL.POLICY_OWNER, ("policy:p1",)),
])
#: The grants delegations name, weighted toward those that may be delegated
#: and whose edges a history crosses: bob's, cat's and eve's.
_RD_PARENTS = ("g-ann", "g-bob", "g-bob", "g-cat", "g-cat", "g-dan",
               "g-eve", "g-eve", "g-fay", "g-own", "g-none")
_RD_IDS = ("d0", "d1", "d2", "d3", "d4", "d5", "d6", "d7")
_RD_WHO = ("ann", "bob", "walt", "xena")
#: A scope as wide as, narrower than or wider than its parent's.
_RD_SCOPES = ("narrow", "same", "wider", "elsewhere")
_RD_FORGED = (
    "an id past 256 characters", "a principal past 256 characters",
    "a scope entry past 256 characters", "a scope of 257 entries",
    "a revocation naming a field more",
    "a revocation's reason past 256 characters",
    "by another than the holder", "wider than its parent",
    "to its delegator", "a revocation by another than its delegator")


def _rd_scope(parent, variant) -> list:
    g = _RD_REG.get(parent)
    have = list(g.scope) if g is not None else ["kind:note"]
    narrow = [{"kind:*": "kind:note", "tool:*": "tool:t1"}.get(e, e)
              for e in have[:1]]
    return {"narrow": narrow, "same": have, "wider": ["*"],
            "elsewhere": ["egress:x.example"]}[variant]


def _rd_history():
    from hypothesis import strategies as st
    w = st.integers(0, _WRITERS - 1)
    kinds = {
        "delegate": st.tuples(
            st.just("delegate"), w, st.sampled_from(_RD_IDS),
            st.sampled_from(_RD_PARENTS),
            st.sampled_from(("the holder",) * 4 + _RD_WHO),
            st.sampled_from(_RD_WHO + ("the delegator",)),
            st.sampled_from(_RD_SCOPES),
            st.sampled_from((None, None, 6, 12))),
        "revoke": st.tuples(
            st.just("revoke"), w, st.integers(0, 4),
            st.sampled_from(("the delegator",) * 3 + _RD_WHO),
            st.sampled_from(("withdrawn", "withdrawn", ""))),
        "filler": st.tuples(st.just("filler"), w),
        **_house_ops(st),
    }
    ops = _ops(kinds, {"delegate": 5, "revoke": 2, "filler": 3,
                       "catch_up": 2, "reopen": 1}, "delegate")
    forge = st.tuples(st.just("forge"), st.just(0),
                      st.sampled_from(_RD_FORGED))
    return st.tuples(ops, st.one_of(st.none(), forge)).map(
        lambda t: t[0] + ([t[1]] if t[1] else []))


def _rd_fixed() -> list:
    """Each grant's edges crossed: bob's grant delegated before and after it
    ends at seq 8, cat's before and after it begins at seq 4, eve's before
    and after its revocation at seq 10, and a delegation revoked and
    revoked again by a writer behind the log. Then each forged record
    closes a history of its own."""
    fill = [("filler", 0)] * 3
    return [
        *[[("delegate", 0, "d0", "g-fay", "the holder", "walt", "narrow",
            None), ("filler", 1), ("forge", 0, form)]
          for form in _RD_FORGED],
        [("delegate", 0, "d0", "g-cat", "the holder", "walt", "same", None),
         *fill,
         ("delegate", 1, "d1", "g-cat", "the holder", "walt", "same", None),
         ("delegate", 2, "d2", "g-bob", "the holder", "xena", "narrow", 8),
         ("delegate", 0, "d5", "g-eve", "the holder", "walt", "narrow",
          None),
         *fill, *fill,
         ("delegate", 0, "d3", "g-bob", "the holder", "xena", "narrow",
          None),
         ("delegate", 1, "d4", "g-eve", "the holder", "walt", "narrow",
          None),
         ("revoke", 2, 0, "the delegator", "withdrawn"),
         ("revoke", 0, 0, "the delegator", "withdrawn"),
         ("forge", 0, "a revocation by another than its delegator")],
        [("delegate", 0, "d0", "g-ann", "the holder", "walt", "same", None),
         ("delegate", 1, "d0", "g-fay", "the holder", "xena", "narrow", 6),
         ("revoke", 2, 0, "xena", "withdrawn"),
         ("delegate", 2, "d1", "g-dan", "the holder", "walt", "same", None),
         ("delegate", 0, "d2", "g-fay", "the holder", "fay", "same", None),
         ("delegate", 1, "d3", "g-fay", "the holder", "walt", "wider", None),
         ("delegate", 2, "d4", "g-ann", "bob", "walt", "same", None),
         ("forge", 0, "a scope of 257 entries")],
    ]


class _Roles(_Search):
    refusal = (RL.RoleError,)

    def make(self, log):
        return RL.RoleDelegations(log, _RD_REG)

    def setup(self, path) -> None:
        CapabilityLedger(EventLog(path)).load().anoint(actor="root")

    def held(self, p) -> dict:
        return {"view": p.view.export(),
                "position": (p._folded_through, p._folded_hash)}

    def position(self, p) -> int:
        return p._folded_through

    def resolve(self, op, fresh):
        kind = op[0]
        if kind == "delegate":
            _, w, did, parent, actor, principal, scope, until = op
            if actor == "the holder":
                g = _RD_REG.get(parent)
                actor = g.principal if g is not None else "ann"
            if principal == "the delegator":
                principal = actor
            return (kind, w, did, parent, actor, principal,
                    _rd_scope(parent, scope), until)
        if kind == "revoke":
            _, w, i, actor, reason = op
            ids = sorted(fresh.view.delegations)
            did = ids[i % len(ids)] if ids else _RD_IDS[i % len(_RD_IDS)]
            if actor == "the delegator":
                d = fresh.view.delegations.get(did)
                actor = d.delegator if d is not None else "ann"
            return (kind, w, did, actor, reason)
        return op

    def write(self, p, op) -> None:
        kind = op[0]
        if kind == "delegate":
            _, _, did, parent, actor, principal, scope, until = op
            p.delegate(actor=actor, delegation_id=did, parent=parent,
                       principal=principal, scope=scope,
                       valid_until_seq=until)
        elif kind == "revoke":
            _, _, did, actor, reason = op
            p.revoke(actor=actor, delegation_id=did, reason=reason)
        elif kind == "filler":
            # another subsystem's record, written past this projection
            n = _lines(p.log.path)
            CapabilityLedger(EventLog(p.log.path)).load().issue(
                _c_cap(f"f{n}", "ann"), actor="root")

    def catch_up(self, p, route) -> None:
        if route == "full":
            p._fold_anchor = None
        p._fold_new()

    def second(self, path):
        return reconstruct_subsystems(EventLog(path), roles=_RD_REG)

    def agree(self, fresh, sub, path) -> None:
        assert not sub.anomalies, sub.anomalies
        assert {k: (d["parent"], d["delegator"], d["principal"], d["role"],
                    tuple(d["scope"]), d["seq"], d["valid_until_seq"],
                    d["revoked_at_seq"])
                for k, d in sub.role_delegations.items()} == {
            k: (d.parent, d.delegator, d.principal, d.role, d.scope, d.seq,
                d.valid_until_seq, d.revoked_at_seq)
            for k, d in fresh.view.delegations.items()}

    def run(self, d, ops) -> collections.Counter:
        forged = ops[-1] if ops[-1][0] == "forge" else None
        n = super().run(d, ops[:-1] if forged else ops)
        if forged is not None:
            self.forge(d / "log.jsonl", forged)
            n["forged"] += 1
        return n

    def forge(self, path, op) -> None:
        """A role record the role delegations refuse, appended past them:
        they refuse the history, on a load and along either route of a
        catch-up, and the second reader notes the record (AUD-117)."""
        form = op[2]
        fresh = self.load(path)
        live = {k: v for k, v in fresh.view.delegations.items()
                if v.revoked_at_seq is None}
        if "revocation" in form and not live:
            fresh.delegate(actor="fay", delegation_id="dz", parent="g-fay",
                           principal="walt", scope=["kind:note"])
            live = {"dz": fresh.view.delegations["dz"]}
        anchored, whole = self.load(path), self.load(path)
        log = EventLog(path)
        body = {"delegation_id": "dx", "parent": "g-fay",
                "role": RL.VERIFIER, "principal": "xena",
                "scope": ["kind:note"], "valid_until_seq": None}
        actor = "fay"
        if "revocation" in form:
            did, d = sorted(live.items())[0]
            payload = {"delegation_id": did, "reason": "withdrawn"}
            actor = d.delegator
            if form == "a revocation naming a field more":
                payload["by"] = actor
            elif form == "a revocation's reason past 256 characters":
                payload["reason"] = "r" * 257
            else:
                actor = "mallory"
            ev = log.append(actor=actor, action=RL.ACT_REVOKE, target=did,
                            payload=payload)
        else:
            body.update({
                "an id past 256 characters": {"delegation_id": "d" * 257},
                "a principal past 256 characters": {"principal": "x" * 257},
                "a scope entry past 256 characters": {
                    "scope": ["kind:" + "n" * 252]},
                "a scope of 257 entries": {
                    "scope": sorted(f"kind:k{i:03d}" for i in range(257))},
                "by another than the holder": {},
                "wider than its parent": {"scope": ["*"]},
                "to its delegator": {"principal": "fay"}}[form])
            if form == "by another than the holder":
                actor = "mallory"
            ev = log.append(actor=actor, action=RL.ACT_DELEGATE,
                            target=body["delegation_id"], payload=body)
        with pytest.raises(RL.RoleError):
            self.load(path)
        with pytest.raises(RL.RoleError):
            anchored._fold_new()
        whole._fold_anchor = None
        with pytest.raises(RL.RoleError):
            whole._fold_new()
        sub = self.second(path)
        assert [a for a in sub.anomalies
                if a.startswith(f"seq {ev.seq}: ")], (form, sub.anomalies)


def test_role_delegations_written_by_several_writers_agree_everywhere(
        tmp_path_factory):
    """Wave B. Every writer of the role delegations holds what a load of the
    history up to its own position holds, after every operation; each
    delegation and revocation decides as a projection just loaded decides;
    the second reader folds the delegations a fresh load holds; and a role
    record the role delegations refuse to read, closing a history, is
    refused by both readers (AUD-117)."""
    totals = _search(tmp_path_factory, _Roles(), _rd_history(),
                     fixed=_rd_fixed())
    assert totals["writes"] and totals["behind"] and totals["forged"], \
        totals
