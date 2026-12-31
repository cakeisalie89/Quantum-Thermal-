"""Transitive dependency invalidation.

The failure this prevents is specific and quiet: a parameter changes, the
result that used it is marked stale, and a *third* record that was promoted on
the strength of that result stays canonical. Authority then rests on an input
nobody believes any more. Marking only immediate children is the common
shortcut and it is exactly the bug.

Traversal is over the reverse edges (dependents), breadth-first, with an
explicit visited set. Cycles are tolerated rather than rejected at traversal
time: a dependency cycle is a modelling error worth reporting, but discovering
one midway through invalidation must not abort the invalidation and leave the
graph half-marked. :func:`find_cycles` finds them, and a plan names those
among the records it reaches. A record reached twice is no cycle (AUD-281).

OTHER WRITERS

A plan is made in full and then carried out, a record at a time, and the log
has other writers. Each step is decided where it is written
(:func:`_carry_out`): a record that somebody moved meanwhile, and that cannot
go stale any more, is named among the skipped, and what comes after it is
moved all the same. What came to rest on the origin meanwhile is in no plan
made before it, so the plan is made again until it has nothing to add.

WHAT INVALIDATION CITES

Marking a record STALE requires ``invalidated_by`` evidence, and evidence is
referenced by content. :func:`_origin_evidence` therefore STORES the origin
and reason it cites rather than only hashing them; see its docstring for the
defect that distinction closes.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace

from .authority import Role, State, TransitionError


@dataclass(frozen=True)
class InvalidationPlan:
    """What a change to ``origin`` implies, computed before anything moves."""
    origin: str
    #: Records that must become STALE, in breadth-first order.
    affected: tuple
    #: record_id -> the path from origin that reaches it. Answers "why".
    paths: dict
    #: Records that would be affected but are already terminal or stale.
    skipped: dict
    #: Dependency cycles among the records that the traversal reached.
    cycles: tuple = ()
    #: The records resting directly on an origin that is no record itself;
    #: None where the origin is one.
    roots: tuple | None = None

    def explain(self, record_id: str) -> str:
        path = self.paths.get(record_id)
        if not path:
            return f"{record_id} is not affected by a change to {self.origin}"
        return " -> ".join(path)


def build_reverse_index(records: dict) -> dict:
    """Map each record to the records that depend on it."""
    rev: dict = {rid: set() for rid in records}
    for rid, rec in records.items():
        for dep in rec.depends_on:
            if dep in rev:
                rev[dep].add(rid)
            # A dangling dependency is a data error, not a traversal error;
            # the store refuses to create one, so reaching here means the log
            # was written by something else.
    return {k: tuple(sorted(v)) for k, v in rev.items()}


def _invalidatable_states() -> frozenset:
    """States that actually have an edge to STALE, read from the table.

    Derived rather than restated. An earlier version kept its own list of
    "not invalidatable" states and got it wrong: PROPOSED and UNDER_REVIEW
    were treated as invalidatable, but the transition table has no edge from
    either into STALE, so the plan proposed a transition the state machine
    then refused. Hypothesis found it by driving invalidation over an
    arbitrary graph.

    The semantics are right as well as convenient. A record that has not yet
    been verified has made no claim that a changed dependency could falsify;
    it was never fresh, so it cannot go stale. Only VERIFIED and PROMOTED
    assert something about their inputs.
    """
    from .authority import EDGES
    return frozenset(e.src for e in EDGES if e.dst is State.STALE)


#: Computed once from the transition table so the two cannot drift apart.
INVALIDATABLE: frozenset = _invalidatable_states()


def plan_invalidation(records: dict, origin: str) -> InvalidationPlan:
    """Compute the full transitive consequence of ``origin`` changing."""
    if origin not in records:
        raise KeyError(f"unknown record {origin!r}")
    rev = build_reverse_index(records)
    affected: list = []
    paths: dict = {origin: [origin]}
    skipped: dict = {}
    seen = {origin}
    queue = deque([origin])
    while queue:
        cur = queue.popleft()
        for child in rev.get(cur, ()):
            if child in seen:
                continue
            seen.add(child)
            paths[child] = paths[cur] + [child]
            state = records[child].state
            if state not in INVALIDATABLE:
                skipped[child] = state.value
                # Still traverse through it: a SUPERSEDED record's dependents
                # may themselves be live and must be reached.
                queue.append(child)
                continue
            affected.append(child)
            queue.append(child)
    return InvalidationPlan(origin=origin, affected=tuple(affected),
                            paths=paths, skipped=skipped,
                            cycles=find_cycles(
                                {r: records[r] for r in paths}))


def find_cycles(records: dict) -> tuple:
    """The dependency cycles among ``records``, by depth-first search with an
    active stack: each a path of what rests on what, back to where it began.
    One for each edge that closes a path, so that there is none where there
    is no cycle and at least one where there is."""
    cycles: list = []
    done: set = set()
    for top in sorted(records):
        if top in done:
            continue
        at = {top: 0}                         # the path walked, and where
        left = [iter(records[top].depends_on)]     # and what is left of it
        while left:
            dep = next(left[-1], None)
            if dep is None:
                left.pop()
                done.add(at.popitem()[0])
            elif dep in at:
                cycles.append(tuple(list(at)[at[dep]:] + [dep]))
            elif dep in records and dep not in done:
                at[dep] = len(at)
                left.append(iter(records[dep].depends_on))
    return tuple(dict.fromkeys(cycles))


def apply_invalidation(store, origin: str, *, reason: str,
                       actor: str = "SYSTEM") -> InvalidationPlan:
    """Execute a plan: mark every transitively affected record STALE.

    The plan is computed first, in full, then applied. Computing and applying
    in one pass would let a mid-traversal failure leave the graph partially
    invalidated -- some records stale, others still canonical on the same
    dead input. Returns the plan as it was carried out.
    """
    return _carry_out(store, plan_invalidation(store.all_records(), origin),
                      reason=reason, actor=actor)


def _carry_out(store, plan: InvalidationPlan, *, reason: str,
               actor: str) -> InvalidationPlan:
    """Mark STALE what the plan affects, among other writers (AUD-280).

    The plan is as of the records it was made from, and each move is decided
    against the head it is written onto. One that was refused there, because
    somebody had revoked that record since, ended the plan: every record
    after it stayed canonical on the same dead input. And a record that came
    to rest on the origin while the plan was carried out was in no plan. The
    first is named among the skipped now, and the plan is made again until
    nothing new is in it. Each record is moved once, so that a writer who
    verifies one again does not keep this from ending: what stands on a
    withdrawn origin after that is the next invalidation's to find.
    """
    cited = _origin_evidence(store, plan.origin, reason)
    moved: list = []
    left: dict = {}
    todo: InvalidationPlan | None = plan
    while todo is not None:
        for rid in todo.affected:
            try:
                store.transition(
                    record_id=rid, dst=State.STALE, actor=actor,
                    role=Role.SYSTEM, evidence={"invalidated_by": cited},
                    stale_reason=f"{reason}: {todo.explain(rid)}")
            except TransitionError:
                state = store.get(rid).state
                if state in INVALIDATABLE:
                    raise                       # refused for another reason
                left[rid] = state.value
            else:
                moved.append(rid)
        store.catch_up()
        todo = _anew(store.all_records(), plan, {*moved, *left})
        if todo is not None:
            plan = replace(plan, paths={**todo.paths, **plan.paths},
                           skipped={**todo.skipped, **plan.skipped},
                           cycles=tuple(dict.fromkeys(
                               plan.cycles + todo.cycles)))
    return replace(plan, affected=tuple(moved), skipped={
        **{r: s for r, s in plan.skipped.items() if r not in moved}, **left})


def _anew(records: dict, plan: InvalidationPlan,
          done: set) -> InvalidationPlan | None:
    """The same plan of the records as they are now, less what was already
    gone through; None where that leaves nothing."""
    now = (plan_invalidation(records, plan.origin) if plan.roots is None
           else plan_from(records, plan.roots, origin=plan.origin))
    rest = tuple(r for r in now.affected if r not in done)
    return replace(now, affected=rest) if rest else None


def plan_from(records: dict, roots, *, origin: str) -> InvalidationPlan:
    """The plan when what changed is OUTSIDE the record graph.

    ``origin`` names it -- a governed task, a withdrawn artefact -- and
    ``roots`` are the records resting on it directly. The roots are affected
    themselves, where their state has an edge to STALE, and so is everything
    that transitively depends on them: each root's dependents are found by
    :func:`plan_invalidation`, the same walk a record origin gets, so the two
    kinds of change cannot disagree about how far staleness reaches.
    """
    affected: list = []
    paths: dict = {}
    skipped: dict = {}
    cycles: list = []
    for root in roots:
        if root not in records:
            raise KeyError(f"unknown record {root!r}")
        paths.setdefault(root, [origin, root])
        state = records[root].state
        if state not in INVALIDATABLE:
            skipped[root] = state.value
        elif root not in affected:
            affected.append(root)
    for root in roots:
        sub = plan_invalidation(records, root)
        for rid in sub.affected:
            if rid not in affected:
                affected.append(rid)
                paths.setdefault(rid, [origin] + sub.paths[rid])
        for rid, state in sub.skipped.items():
            if rid not in affected:
                skipped.setdefault(rid, state)
                paths.setdefault(rid, [origin] + sub.paths[rid])
        cycles += sub.cycles
    return InvalidationPlan(origin=origin, affected=tuple(affected),
                            paths=paths, skipped=skipped,
                            cycles=tuple(dict.fromkeys(cycles)),
                            roots=tuple(roots))


def apply_plan(store, plan: InvalidationPlan, *, reason: str,
               actor: str = "SYSTEM") -> InvalidationPlan:
    """Execute a plan computed in full beforehand, citing its origin.
    Returns the plan as it was carried out."""
    return _carry_out(store, plan, reason=reason, actor=actor)


def _origin_evidence(store, origin: str, reason: str) -> str:
    """The digest cited as ``invalidated_by`` -- STORED, not just computed.

    A DEFECT THIS CLOSES, AND WHY EVERY TEST MISSED IT

    This used to return ``digest({...})`` and store nothing. Against a store
    with no evidence store attached that works, because :func:`authority.check`
    only resolves citations when it has a resolver -- and every test of this
    module used exactly that configuration. Attach an evidence store, which is
    what the governed path does, and the citation is checked, does not resolve,
    and the cascade raises on its FIRST transition.

    The consequence was not a cosmetic one. In the only configuration where
    evidence means anything, dependency invalidation could not run: a record
    whose foundation had been withdrawn could never be marked STALE, so
    canonical authority would rest on a withdrawn input with no way to correct
    it. :meth:`AuditIndex.explain_record` reports that state as a provenance
    gap; before this fix the gap was unfixable.

    The rule the old code broke is the one this package states everywhere
    else: a digest is a NAME, and a name that resolves to nothing is an
    assertion, not evidence. Invalidation was asserting.

    With no evidence store attached the digest is still returned unstored --
    the store has no resolver, so there is nothing to resolve against, and
    refusing here would make the state machine untestable without a
    filesystem for no gain in safety.
    """
    from .canonical import canonical_bytes, digest

    body = {"origin": origin, "reason": reason}
    evidence = getattr(store, "evidence", None)
    if evidence is None:
        return digest(body)
    return evidence.put(canonical_bytes(body), media_type="application/json")
