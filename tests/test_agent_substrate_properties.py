"""Property and stateful tests for the authority substrate.

Example-based tests prove a rule holds for the cases someone thought of.
These prove it holds for cases nobody thought of, which is the failure mode
that matters for a component that decides what becomes canonical.

The stateful test is the centrepiece: Hypothesis drives the real store through
arbitrary interleavings of create / transition / depend / invalidate and
checks the invariants after every single step. A violation is reported as the
shortest sequence that produces it.
"""
from __future__ import annotations

import os
import shutil
import sys
from types import SimpleNamespace

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    Bundle, RuleBasedStateMachine, initialize, invariant, rule,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent_substrate.authority import (  # noqa: E402
    TERMINAL, Role, State, TransitionError, TransitionRequest,
    check,
)
from agent_substrate.canonical import (  # noqa: E402
    CanonicalizationError, digest, is_digest,
)
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.invalidation import (  # noqa: E402
    apply_invalidation, find_cycles, plan_invalidation,
)
from agent_substrate.reconstruct import (  # noqa: E402
    Reconstruction, compare, reconstruct,
)
from agent_substrate.store import AuthorityStore  # noqa: E402

DIG = "b" * 64

#: JSON-representable values, excluding the float hazards canonicalization
#: refuses. Nested so key ordering actually gets exercised.
json_values = st.recursive(
    st.none() | st.booleans() | st.integers(-10_000, 10_000)
    | st.text(max_size=24),
    lambda children: st.lists(children, max_size=4)
    | st.dictionaries(st.text(min_size=1, max_size=8), children, max_size=4),
    max_leaves=12,
)


# ---------------------------------------------------------------------------
# canonical serialization
# ---------------------------------------------------------------------------

@given(json_values)
@settings(max_examples=200, deadline=None)
def test_digest_is_deterministic_for_any_json_value(value):
    assert digest(value) == digest(value)


@given(st.dictionaries(st.text(min_size=1, max_size=6), json_values,
                       max_size=6))
@settings(max_examples=200, deadline=None)
def test_digest_ignores_key_insertion_order(mapping):
    shuffled = dict(reversed(list(mapping.items())))
    assert digest(mapping) == digest(shuffled)


@given(json_values)
@settings(max_examples=200, deadline=None)
def test_every_digest_is_syntactically_valid(value):
    assert is_digest(digest(value))


@given(st.floats(allow_nan=True, allow_infinity=True))
@settings(max_examples=100, deadline=None)
def test_only_finite_floats_are_serializable(f):
    if f != f or f in (float("inf"), float("-inf")):
        with pytest.raises(CanonicalizationError):
            digest({"x": f})
    else:
        assert is_digest(digest({"x": f}))


# ---------------------------------------------------------------------------
# the transition table, over arbitrary inputs
# ---------------------------------------------------------------------------

@given(st.sampled_from(sorted(TERMINAL, key=lambda s: s.value)),
       st.sampled_from(list(State)), st.sampled_from(list(Role)))
@settings(max_examples=400, deadline=None)
def test_no_role_can_ever_leave_a_terminal_state(src, dst, role):
    # Sampled from TERMINAL rather than filtered down to it. Two of eight
    # states are terminal, so ``assume`` discarded three examples in four and
    # tripped Hypothesis's filter_too_much health check on some seeds -- a
    # suite that fails one run in N is a suite people learn to re-run.
    with pytest.raises(TransitionError):
        check(TransitionRequest("r", src, dst, "actor", role,
                                {"verification_report": DIG,
                                 "policy_id": "p", "revocation_reason": DIG,
                                 "superseded_by": DIG,
                                 "invalidated_by": DIG,
                                 "rejection_reason": DIG},
                                proposer="other", policy_id="p"))


@given(st.sampled_from(list(State)), st.sampled_from(list(Role)))
@settings(max_examples=400, deadline=None)
def test_promotion_is_unreachable_from_anything_but_verified(src, role):
    """I1, over every (source, role) pair rather than the ones we imagined."""
    assume(src is not State.VERIFIED)
    with pytest.raises(TransitionError):
        check(TransitionRequest("r", src, State.PROMOTED, "carol", role,
                                {"verification_report": DIG,
                                 "policy_id": "p"},
                                proposer="alice", policy_id="p"))


@given(st.text(min_size=1, max_size=12))
@settings(max_examples=200, deadline=None)
def test_self_verification_is_refused_for_any_identity(actor):
    """I4 must not depend on the particular names used in examples."""
    with pytest.raises(TransitionError, match="I4"):
        check(TransitionRequest("r", State.UNDER_REVIEW, State.VERIFIED,
                                actor, Role.VERIFIER,
                                {"verification_report": DIG}, proposer=actor))


@given(st.text(max_size=70))
@settings(max_examples=300, deadline=None)
def test_only_real_digests_satisfy_an_evidence_requirement(token):
    """I6 over arbitrary strings, not just the obviously-wrong ones."""
    req = TransitionRequest("r", State.UNDER_REVIEW, State.VERIFIED, "bob",
                            Role.VERIFIER, {"verification_report": token},
                            proposer="alice")
    if is_digest(token):
        check(req)
    else:
        with pytest.raises(TransitionError, match="I6"):
            check(req)


# ---------------------------------------------------------------------------
# stateful: drive the real store through arbitrary histories
# ---------------------------------------------------------------------------

class AuthorityMachine(RuleBasedStateMachine):
    """Arbitrary interleavings; invariants checked after every step."""

    ids = Bundle("ids")

    def __init__(self):
        super().__init__()
        import tempfile
        from pathlib import Path
        self.dir = Path(tempfile.mkdtemp())
        self.store = AuthorityStore(EventLog(self.dir / "ev.jsonl")).load()
        self.counter = 0
        self.reports = 0

    def teardown(self):
        shutil.rmtree(self.dir)

    @initialize()
    def _seed(self):
        pass

    @rule(target=ids)
    def create_root(self):
        self.counter += 1
        rid = f"r{self.counter}"
        self.store.create(record_id=rid, kind="result", proposer="alice",
                          policy_id="p1")
        return rid

    @rule(target=ids, parent=ids)
    def create_child(self, parent):
        self.counter += 1
        rid = f"r{self.counter}"
        self.store.create(record_id=rid, kind="result", proposer="alice",
                          policy_id="p1", depends_on=(parent,))
        return rid

    @rule(rid=ids)
    def review(self, rid):
        if self.store.get(rid).state in (State.PROPOSED, State.STALE):
            self.store.transition(record_id=rid, dst=State.UNDER_REVIEW,
                                  actor="bob", role=Role.VERIFIER)

    @rule(rid=ids)
    def verify_record(self, rid):
        """Every verification presents a report of its own.

        This rule presented one constant digest. Since I3 asks for FRESH
        evidence (AUD-004), that is refused the second time a record is
        verified -- after an invalidation put it back under review -- so
        the machine failed on any history it drew that re-verified, and
        passed on every other: at random, on a tree with nothing wrong in
        it (AUD-052)."""
        if self.store.get(rid).state is State.UNDER_REVIEW:
            self.reports += 1
            self.store.transition(
                record_id=rid, dst=State.VERIFIED, actor="bob",
                role=Role.VERIFIER,
                evidence={"verification_report":
                          digest({"report": self.reports})})

    @rule(rid=ids)
    def verify_on_the_report_it_carried(self, rid):
        """I3 as a history property: a record back under review is not
        verified again on the report it already carried."""
        rec = self.store.get(rid)
        carried = rec.evidence.get("verification_report")
        if rec.state is State.UNDER_REVIEW and carried is not None:
            with pytest.raises(TransitionError, match="I3"):
                self.store.transition(
                    record_id=rid, dst=State.VERIFIED, actor="bob",
                    role=Role.VERIFIER,
                    evidence={"verification_report": carried})
            assert self.store.get(rid).state is State.UNDER_REVIEW

    @rule(rid=ids)
    def promote(self, rid):
        if self.store.get(rid).state is State.VERIFIED:
            self.store.transition(record_id=rid, dst=State.PROMOTED,
                                  actor="carol", role=Role.PROMOTER,
                                  evidence={"policy_id": "p1"},
                                  policy_id="p1")

    @rule(rid=ids)
    def revoke(self, rid):
        st_ = self.store.get(rid).state
        if st_ in (State.PROMOTED, State.VERIFIED, State.STALE,
                   State.SUPERSEDED):
            self.store.transition(record_id=rid, dst=State.REVOKED,
                                  actor="carol", role=Role.PROMOTER,
                                  evidence={"revocation_reason": DIG})

    @rule(rid=ids)
    def invalidate(self, rid):
        apply_invalidation(self.store, rid, reason="property test")

    # ---- invariants, checked after every rule ------------------------
    @invariant()
    def promoted_records_were_verified_first(self):
        """I1 as a history property, not merely an edge property."""
        recon = reconstruct(self.store.log)
        for rid, rec in recon.records.items():
            states = [s for _, s in rec["history"]]
            if State.PROMOTED.value in states:
                i = states.index(State.PROMOTED.value)
                assert State.VERIFIED.value in states[:i], (
                    f"{rid} reached PROMOTED without prior VERIFIED: {states}")

    @invariant()
    def terminal_states_are_never_left(self):
        recon = reconstruct(self.store.log)
        for rid, rec in recon.records.items():
            states = [s for _, s in rec["history"]]
            for term in (State.REVOKED.value, State.REJECTED.value):
                if term in states:
                    assert states.index(term) == len(states) - 1, (
                        f"{rid} left terminal {term}: {states}")

    @invariant()
    def no_canonical_record_depends_on_a_stale_one(self):
        """The whole point of transitive invalidation.

        THIS ASSERTION USED TO BE ABOUT ``state`` AND WAS WRONG ABOUT THE
        SYSTEM IT WAS CHECKING.

        It read: for every record whose STATE is PROMOTED, no dependency is
        STALE, REVOKED or REJECTED. That is not what the enforcement path
        provides and never was. ``store.py`` applies one event at a time and
        never looks at dependents; ``invalidation`` cascades only when a
        caller runs it. So revoking a foundation leaves its dependents
        PROMOTED until somebody runs the cascade, and
        ``test_canonical_authority_resting_on_a_withdrawn_dependency_is_a_gap``
        in the audit suite asserts exactly that, deliberately, as a
        provenance gap the auditor reports.

        Two parts of this repository therefore said incompatible things
        about the same condition: one that it could not happen, one that it
        could and was reported. Hypothesis found the gap the first time it
        generated a revocation of a record with a promoted dependent.

        The resolution was not to delete this invariant. It is stated here
        against the guarantee the system now actually makes -- **canonical**
        excludes authority resting on a withdrawn foundation, transitively,
        because ``store.canonical()`` was changed in the same commit to
        answer that way. A record's ``state`` still reads PROMOTED until a
        cascade runs, and the audit gap for that is still the right report.
        """
        recs = self.store.all_records()
        dead = {State.STALE, State.REVOKED, State.REJECTED}
        canonical = self.store.canonical()
        for rid in canonical:
            for dep in recs[rid].depends_on:
                assert recs[dep].state not in dead, (
                    f"canonical {rid} depends on {dep} in {recs[dep].state}")
                assert dep in canonical, (
                    f"canonical {rid} depends on {dep}, which is not "
                    "canonical; the exclusion has to be transitive or the "
                    "grandchild stands on the same withdrawn input")
        # ...and the second reader has to agree about it, from the log
        # alone. Two readers that disagree about what is canonical is the
        # divergence this whole package exists to surface.
        recon = reconstruct(self.store.log)
        assert recon.canonical_ids() == tuple(sorted(canonical)), (
            f"live {sorted(canonical)} vs replay "
            f"{list(recon.canonical_ids())}")

    @invariant()
    def reconstruction_always_agrees(self):
        assert compare(self.store, reconstruct(self.store.log)) == ()

    @invariant()
    def the_log_always_verifies(self):
        assert self.store.log.verify().ok


def test_a_record_verified_again_after_an_invalidation_is_a_history_too():
    """The history Hypothesis drew, kept: a child verified, its parent
    invalidated, the child reviewed and verified again. The machine failed
    on it for presenting the report the record already carried; it is run
    here on every pass, with the refusal I3 makes of that report checked on
    the way."""
    state = AuthorityMachine()
    try:
        state.create_root()
        parent = state.create_root()
        child = state.create_child(parent=parent)
        state.review(rid=child)
        state.verify_record(rid=child)
        first = state.store.get(child).evidence["verification_report"]
        state.invalidate(rid=parent)
        assert state.store.get(child).state is State.STALE
        state.review(rid=child)
        state.verify_on_the_report_it_carried(rid=child)
        assert state.store.get(child).state is State.UNDER_REVIEW
        state.verify_record(rid=child)
        again = state.store.get(child)
        assert again.state is State.VERIFIED
        assert again.evidence["verification_report"] != first
        for check_ in (state.promoted_records_were_verified_first,
                       state.terminal_states_are_never_left,
                       state.no_canonical_record_depends_on_a_stale_one,
                       state.reconstruction_always_agrees,
                       state.the_log_always_verifies):
            check_()
    finally:
        state.teardown()


TestAuthorityMachine = AuthorityMachine.TestCase
TestAuthorityMachine.settings = settings(
    max_examples=40, stateful_step_count=30, deadline=None,
    suppress_health_check=[HealthCheck.too_slow,
                           HealthCheck.filter_too_much],
)


# ---------------------------------------------------------------------------
# what rests on what, whatever its shape (AUD-281)
# ---------------------------------------------------------------------------

def _graph(edges: dict, bad=()) -> tuple:
    """``edges`` as a store holds them and as the second reader does:
    promoted records, but for the ``bad`` ones, which are STALE."""
    state = {r: State.STALE if r in bad else State.PROMOTED for r in edges}
    mine = {r: SimpleNamespace(depends_on=tuple(on), state=state[r],
                               kind="k", admission=None)
            for r, on in edges.items()}
    theirs = Reconstruction(records={
        r: {"depends_on": list(on), "state": state[r].value, "kind": "k",
            "admission": None} for r, on in edges.items()})
    return mine, theirs


def _canonical(edges: dict, bad=()) -> set:
    """What both readers call canonical, by the store's own function."""
    mine, theirs = _graph(edges, bad)
    got = AuthorityStore.canonical(SimpleNamespace(_records=mine))
    assert list(got) == [r for r in edges if r in got], "in their order"
    assert set(theirs.canonical_ids()) == set(got)
    return set(got)


def test_no_walk_of_the_records_is_as_deep_as_they_are():
    """AUD-281. Each of three walks called itself for what a record rests
    on, and a chain of a thousand records was deeper than the interpreter
    goes: the store could not say what was canonical, nor the second reader,
    and no plan looked for a cycle."""
    n = 5000
    chain = {f"r{i:04d}": [f"r{i - 1:04d}"] if i else [] for i in range(n)}
    first, last = "r0000", f"r{n - 1:04d}"
    assert len(_canonical(chain)) == n
    assert _canonical(chain, bad=("r2500",)) == {
        f"r{i:04d}" for i in range(2500)}
    # the same where what a record rests on comes after it
    assert len(_canonical(dict(reversed(list(chain.items()))))) == n
    mine, _ = _graph(chain)
    assert find_cycles(mine) == ()
    plan = plan_invalidation(mine, first)
    assert len(plan.affected) == n - 1 and plan.cycles == ()
    loop = {**chain, first: [last]}
    assert _canonical(loop) == set()
    (cycle,) = find_cycles(_graph(loop)[0])
    assert len(cycle) == n + 1 and cycle[0] == cycle[-1]


@settings(max_examples=300, deadline=None, derandomize=True, database=None)
@given(st.dictionaries(st.sampled_from("abcdef"), st.lists(
    st.sampled_from("abcdefg"), max_size=3, unique=True), min_size=1),
    st.sets(st.sampled_from("abcdef"), max_size=2))
def test_what_is_canonical_and_what_loops_in_any_small_graph(edges, bad):
    """Against the definitions, spelled out: a record is canonical when it
    stands, and everything reached from it does, and none of that is on a
    cycle; and there is a cycle told where one is, and nowhere else. ``g`` is
    a record that nobody holds."""
    def reached(r) -> set:
        got: set = set()
        todo = list(edges.get(r, ()))
        while todo:
            x = todo.pop()
            if x not in got:
                got.add(x)
                todo += edges.get(x, ())
        return got
    loops = {r for r in edges if r in reached(r)}
    assert _canonical(edges, bad) == {
        r for r in edges if all(x in edges and x not in bad
                                and x not in loops
                                for x in {r, *reached(r)})}
    found = find_cycles(_graph(edges, bad)[0])
    assert bool(found) == bool(loops)
    for path in found:
        assert path[0] == path[-1] and len(set(path)) == len(path) - 1
        assert all(b in edges[a] for a, b in zip(path, path[1:]))
    assert {r for path in found for r in path} <= loops
