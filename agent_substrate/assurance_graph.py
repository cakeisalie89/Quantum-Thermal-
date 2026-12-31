"""The causal assurance graph: what rests on what, as the history says (6.1).

A DISPOSABLE PROJECTION

Built from a verified read of the log and nothing else, rebuilt on every
call, never written anywhere. It decides nothing: the authority store, the
research ledger and memory decide, and they carry a withdrawal through their
own cascades. The graph is how an auditor asks a question across all of them
at once -- which observations a conclusion depended on, what a model was
shown, who authorized it, what goes stale if one premise is withdrawn -- and
how a test checks that the cascades did what the graph says they should.

EDGES ARE RECORDED, NEVER INFERRED

Every edge comes from a field a writer recorded: a record's cited evidence
and dependencies, an observation's source record, a verdict's basis, a
memory's sources, a context's items, an inference's context, a proposal's
citations and the task it asked for. Two things that merely occur together,
or near each other in the log, are not connected. An edge runs from a
premise to what rests on it.

``DIRECT_EVIDENCE``          bytes or a record a thing was read from
``CLAIMED_SUPPORT``          a citation, or the proposal a claim came from:
                             what somebody SAID supports it
``SCIENTIFIC_VERIFICATION``  the report and the verifier a verdict rests on
``LOGICAL_DERIVATION``       a computed verdict's basis; a conclusion's
                             hypothesis; a hypothesis's premises
``HISTORICAL_DEPENDENCY``    what a record declared it depends on; the task
                             that produced some bytes
``CONTEXT_INCLUSION``        what a model or a task was shown
``AUTHORIZATION``            the policy and the actor a decision was taken
                             under
``SUMMARY_DERIVATION``       a memory derived from bytes or summarizing
                             another memory
``SUPERSESSION``             what withdrew or replaced it
``MODEL_OUTPUT``             what a model said, given what it was shown
``REQUEST``                  the proposal that asked for a task

The last two are not in the directive's list, and are kept apart from it on
purpose: folded into evidence or derivation, a model's answer or an agent's
request would read as support.

WHAT A WITHDRAWAL REACHES (:func:`withdrawal`)

Currency travels only along DIRECT_EVIDENCE, SCIENTIFIC_VERIFICATION,
LOGICAL_DERIVATION, HISTORICAL_DEPENDENCY and SUMMARY_DERIVATION. Bytes keep
their currency while ANOTHER task that produced them stands VERIFIED (a
second governed origin keeps a result standing, and one that nobody verified
is none); everything else loses it when ANY premise does. What an earlier
withdrawal took is not reached by a later one. A context or a proposal that
included withdrawn content is EXPOSED, not stale: the model saw it, and the
record of what it saw stays true. So is what came of it, step by step: the
answer given on that context, the proposal it made, the task that asked for.

WHAT THIS IS NOT

Complete. Only the edges listed above are built; an action this module does
not read contributes nothing, and :attr:`Graph.unread` counts them, so a
reader can see how much of the history the graph covers. It counts a record
too that holds something in a kind its writer does not write: that reads as
saying nothing there, and the rest of the history is read.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum

from .canonical import is_digest


class Edge(str, Enum):
    DIRECT_EVIDENCE = "DIRECT_EVIDENCE"
    CLAIMED_SUPPORT = "CLAIMED_SUPPORT"
    SCIENTIFIC_VERIFICATION = "SCIENTIFIC_VERIFICATION"
    LOGICAL_DERIVATION = "LOGICAL_DERIVATION"
    HISTORICAL_DEPENDENCY = "HISTORICAL_DEPENDENCY"
    CONTEXT_INCLUSION = "CONTEXT_INCLUSION"
    AUTHORIZATION = "AUTHORIZATION"
    SUMMARY_DERIVATION = "SUMMARY_DERIVATION"
    SUPERSESSION = "SUPERSESSION"
    MODEL_OUTPUT = "MODEL_OUTPUT"
    REQUEST = "REQUEST"


#: The edges currency travels along.
CARRIES = frozenset({Edge.DIRECT_EVIDENCE, Edge.SCIENTIFIC_VERIFICATION,
                     Edge.LOGICAL_DERIVATION, Edge.HISTORICAL_DEPENDENCY,
                     Edge.SUMMARY_DERIVATION})
#: The edges along which withdrawn content is exposed, not made stale.
EXPOSES = frozenset({Edge.CONTEXT_INCLUSION, Edge.MODEL_OUTPUT,
                     Edge.CLAIMED_SUPPORT, Edge.REQUEST})

#: State each stateful kind is in when it no longer stands.
NOT_STANDING = {
    "record": {"STALE", "INVALIDATED", "REVOKED", "SUPERSEDED", "REJECTED"},
    "task": {"INVALIDATED", "REJECTED", "FAILED", "CANCELLED"},
    "observation": {"STALE", "EXPIRED"},
    "hypothesis": {"STALE", "RETRACTED", "SUPERSEDED"},
    "objective": {"STALE"},
    "memory": {"STALE", "SUPERSEDED", "RETRACTED"},
}
_RECORD_EVIDENCE_EDGE = {"verification_report": Edge.SCIENTIFIC_VERIFICATION,
                         "invalidated_by": Edge.SUPERSESSION}


@dataclass(frozen=True)
class Link:
    src: str
    dst: str
    kind: Edge
    seq: int
    note: str = ""


@dataclass
class Graph:
    """Nodes are ``kind:id`` strings; ``state`` holds what the history last
    recorded for the stateful ones."""

    links: list = field(default_factory=list)
    state: dict = field(default_factory=dict)
    #: node -> facts recorded about it: who proposed, under which policy
    facts: dict = field(default_factory=dict)
    #: actions this projection does not read, or not whole, and how often
    #: they occurred
    unread: dict = field(default_factory=dict)
    #: names of the sources that memory was told are withdrawn
    withdrawn: set = field(default_factory=set)
    head_seq: int = -1

    def add(self, src: str, dst: str, kind: Edge, seq: int,
            note: str = "") -> None:
        if src and dst and not src.endswith(":") and not dst.endswith(":"):
            self.links.append(Link(src, dst, kind, seq, note))

    def into(self, node: str) -> list:
        return [x for x in self.links if x.dst == node]

    def out_of(self, node: str) -> list:
        return [x for x in self.links if x.src == node]

    def nodes(self) -> set:
        return {x.src for x in self.links} | {x.dst for x in self.links} | \
            set(self.state)


class _Written:
    """One record's fields, each in the kind that its writer writes. A field
    of another kind reads as absent, and ``odd`` says that there was one.

    The verified log says that a record was appended, and not that its writer
    was one of this package's. A list where an object belongs raised out of
    the graph, and of every question an auditor had (AUD-295)."""

    def __init__(self):
        self.odd = False

    def _of(self, kind, x, none):
        if x is None:
            return none
        if isinstance(x, kind):
            return x
        self.odd = True
        return none

    def object(self, x) -> dict:
        return self._of(dict, x, {})

    def each(self, x, kind=str) -> list:
        """The members of a list that are of ``kind``."""
        kept = []
        for v in self._of((list, tuple), x, []):
            if isinstance(v, kind):
                kept.append(v)
            else:
                self.odd = True
        return kept

    def text(self, x) -> str:
        return self._of(str, x, "")

    def bytes_of(self, evidence) -> list:
        """``(key, node)`` of an evidence object, in the order of its keys."""
        return [(k, _b(self.text(v)))
                for k, v in sorted(self.object(evidence).items())]


def _b(sha: str) -> str:
    return f"bytes:{sha}" if sha else ""


def build(events) -> Graph:
    """The graph of a VERIFIED read of a log."""
    g = Graph()
    proposals: set = set()
    for ev in events:
        g.head_seq = ev.seq
        w = _Written()
        if not _read(g, proposals, w, ev.action, ev.seq, ev,
                     w.object(ev.payload)) or w.odd:
            g.unread[ev.action] = g.unread.get(ev.action, 0) + 1
    _remembered(g)
    return g


def _remembered(g: Graph) -> None:
    """What only the whole history says of a memory (AUD-383): what each name
    that it derives from is the name of, for an entry may name one that is
    written after it; and whether it rests on a source that was withdrawn,
    which it then does with no record of its own. That is followed by name,
    as the memory itself follows it."""
    up: dict = {}
    for i, x in enumerate(g.links):
        if x.kind is not Edge.SUMMARY_DERIVATION:
            continue
        name = x.src.partition(":")[2]
        up.setdefault(name, []).append(x.dst)
        if x.src.startswith("bytes:") and not is_digest(name):
            for kind in ("memory", "record"):
                if f"{kind}:{name}" in g.state:
                    g.links[i] = replace(x, src=f"{kind}:{name}")
                    break
    names, seen = list(g.withdrawn), set()
    while names:
        for node in up.get(names.pop(), ()):
            if node not in seen:
                seen.add(node)
                names.append(node.partition(":")[2])
                if g.state.get(node) == "ACTIVE":
                    g.state[node] = "STALE"


def _moved(g: Graph, node: str, state: str) -> None:
    """``node`` is in ``state`` now, where the record says which and what."""
    if state and not node.endswith(":"):
        g.state[node] = state


def _read(g: Graph, proposals: set, w: _Written, a: str, s: int, ev,
          p: dict) -> bool:
    """Add what one record says. False when its action is not read."""
    def of(kind: str, field: str) -> str:
        return f"{kind}:{w.text(p.get(field))}"
    if a == "record.create":
        rid = of("record", "record_id")
        _moved(g, rid, "PROPOSED")
        g.facts.setdefault(rid, {})["proposer"] = ev.actor
        for k, sha in w.bytes_of(p.get("evidence")):
            g.add(sha, rid, _RECORD_EVIDENCE_EDGE.get(
                k, Edge.DIRECT_EVIDENCE), s, k)
        for dep in w.each(p.get("depends_on")):
            g.add(f"record:{dep}", rid, Edge.HISTORICAL_DEPENDENCY, s)
    elif a == "record.depend":
        rid = of("record", "record_id")
        for dep in w.each(p.get("depends_on")) or \
                [w.text(p.get("depends_on_id"))]:
            g.add(f"record:{dep}", rid, Edge.HISTORICAL_DEPENDENCY, s)
    elif a == "record.transition":
        rid = of("record", "record_id")
        dst = w.text(p.get("dst"))
        _moved(g, rid, dst)
        for k, sha in w.bytes_of(p.get("evidence")):
            if k == "policy_id":
                continue
            g.add(sha, rid, _RECORD_EVIDENCE_EDGE.get(
                k, Edge.DIRECT_EVIDENCE), s, k)
        if dst == "VERIFIED":
            g.add(f"actor:{ev.actor}", rid, Edge.SCIENTIFIC_VERIFICATION,
                  s, "verified by")
        if dst == "PROMOTED":
            g.add(f"actor:{ev.actor}", rid, Edge.AUTHORIZATION, s,
                  "promoted by")
            g.add(of("policy", "policy_id"), rid, Edge.AUTHORIZATION, s,
                  "in force")
        if p.get("admission_policy"):
            g.facts.setdefault(rid, {})["admission_policy"] = \
                p["admission_policy"]
    elif a == "task.create":
        _moved(g, of("task", "task_id"), "SUBMITTED")
    elif a == "task.transition":
        _moved(g, of("task", "task_id"), w.text(p.get("dst")))
    elif a == "task.evidence":
        for sha in sorted(w.each([*w.object(p.get("artifacts")).values()])):
            g.add(of("task", "task_id"), _b(sha),
                  Edge.HISTORICAL_DEPENDENCY, s, "produced")
    elif a == "idempotency.bind":
        key = w.text(p.get("key"))
        if key in proposals:
            g.add(f"proposal:{key}", of("task", "task_id"), Edge.REQUEST, s)
    elif a == "policy.decision":
        d = w.object(p.get("decision"))
        if d.get("allowed"):
            g.add(f"policy:{w.text(d.get('policy_id'))}",
                  f"task:{ev.target}", Edge.AUTHORIZATION, s, "decision")
    elif a == "context.build":
        m = w.object(p.get("manifest"))
        ctx = of("context", "manifest_digest")
        for item in w.each(m.get("items"), dict):
            src = w.text(item.get("source"))
            # What else a source may be is a name of the caller's: a path of
            # sixty-four letters was a digest here (AUD-348).
            node = (src if src.startswith("memory:") else _b(src)
                    if is_digest(src) else "")
            g.add(node, ctx, Edge.CONTEXT_INCLUSION, s,
                  w.text(item.get("item_id")))
        g.add(ctx, f"task:{w.text(m.get('task_id'))}",
              Edge.CONTEXT_INCLUSION, s, "shown to the task's run")
        if m.get("policy_identity"):
            g.facts.setdefault(ctx, {})["policy"] = m["policy_identity"]
    elif a == "inference.reserve":
        req = w.object(p.get("request"))
        g.add(f"context:{w.text(req.get('context_manifest_digest'))}",
              of("inference", "request_id"), Edge.CONTEXT_INCLUSION,
              s, "what the model was shown")
    elif a == "proposal.receive":
        pid = f"proposal:{ev.target}"
        proposals.add(ev.target)
        env = w.object(p.get("envelope"))
        g.facts.setdefault(pid, {})["agent"] = env.get("agent_id")
        inf = w.object(env.get("inference"))
        g.add(f"inference:{w.text(inf.get('request_id'))}", pid,
              Edge.MODEL_OUTPUT, s)
        for c in w.each(env.get("citations"), dict):
            g.add(_b(w.text(c.get("source_sha256"))), pid,
                  Edge.CLAIMED_SUPPORT, s, w.text(c.get("path")))
    elif a == "research.observation":
        b = w.object(p.get("observation"))
        oid = f"observation:{w.text(b.get('observation_id'))}"
        _moved(g, oid, "CURRENT")
        g.add(f"record:{w.text(b.get('record_id'))}", oid,
              Edge.DIRECT_EVIDENCE, s)
        g.add(_b(w.text(b.get("result_bundle"))), oid, Edge.DIRECT_EVIDENCE,
              s)
    elif a == "research.hypothesis":
        b = w.object(p.get("hypothesis"))
        hid = f"hypothesis:{w.text(b.get('hypothesis_id'))}"
        _moved(g, hid, "OPEN")
        g.add(f"proposal:{w.text(b.get('proposal_id'))}", hid,
              Edge.CLAIMED_SUPPORT, s, "proposed")
        for dep in w.each(b.get("depends_on")):
            g.add(_research_node(g, dep), hid, Edge.LOGICAL_DERIVATION, s)
    elif a == "research.objective":
        b = w.object(p.get("objective"))
        _moved(g, f"objective:{w.text(b.get('objective_id'))}", "OPEN")
    elif a == "research.status":
        node = _research_node(g, w.text(p.get("target_id")))
        if node:
            _moved(g, node, w.text(p.get("status")))
            for x in w.each(p.get("basis")):
                g.add(_research_node(g, x), node,
                      Edge.LOGICAL_DERIVATION, s, "basis")
    elif a == "memory.write":
        e = w.object(p.get("entry")) or p
        mid = f"memory:{w.text(e.get('memory_id'))}"
        _moved(g, mid, "ACTIVE")
        for sha in w.each(e.get("derived_from")):
            g.add(_b(sha), mid, Edge.SUMMARY_DERIVATION, s)
        for m in w.each(e.get("summarizes")):
            g.add(f"memory:{m}", mid, Edge.SUMMARY_DERIVATION, s)
    elif a == "memory.status":
        mid = of("memory", "memory_id")
        _moved(g, mid, w.text(p.get("status")))
        g.add(of("memory", "superseded_by"), mid, Edge.SUPERSESSION, s)
        g.withdrawn |= {w.text(p.get("invalidated_source"))} - {""}
    elif a == "memory.invalidate":
        g.withdrawn |= {w.text(p.get("source"))} - {""}
    else:
        return False
    return True


def _research_node(g: Graph, rid) -> str:
    for kind in ("observation", "hypothesis", "objective"):
        if f"{kind}:{rid}" in g.state:
            return f"{kind}:{rid}"
    return ""


def standing(g: Graph, node: str) -> bool:
    kind = node.split(":", 1)[0]
    return g.state.get(node) not in NOT_STANDING.get(kind, ())


def withdrawal(g: Graph, roots) -> dict:
    """What withdrawing ``roots`` reaches: ``{"stale": ..., "exposed": ...}``.

    ``stale``: every node whose currency rests on a root, through the edges
    in :data:`CARRIES` -- bytes with a task that left them, unless another
    that did stands VERIFIED. ``exposed``: what was shown, said or asked on
    the strength of something stale, and what came of that, which keeps
    saying what it said.

    A task that had only completed, or that went back to the queue, held up
    the bytes it left, and the withdrawal of the one task that was verified
    reached nothing; and what had fallen before was in every answer
    (AUD-333)."""
    lost = set(roots)
    changed = True
    while changed:
        changed = False
        for node in g.nodes() - lost:
            premises = [x for x in g.into(node) if x.kind in CARRIES]
            if not premises:
                continue
            if node.startswith("bytes:"):
                left = {x.src for x in premises
                        if x.kind is Edge.HISTORICAL_DEPENDENCY}
                gone = bool(left & lost) and not any(
                    g.state.get(t) == "VERIFIED" for t in left - lost)
            else:
                gone = any(x.src in lost for x in premises)
            if gone:
                lost.add(node)
                changed = True
    exposed: set = set()
    frontier = set(lost)
    while frontier:
        # One step on and further (AUD-294): the context that showed it was
        # reported, and not the answer that a model gave on that context.
        frontier = {x.dst for x in g.links if x.kind in EXPOSES
                    and x.src in frontier} - lost - exposed
        exposed |= frontier
    return {"stale": lost - set(roots), "exposed": exposed}


def upstream(g: Graph, node: str) -> list:
    """Every link on a path INTO ``node``: what it rests on, transitively."""
    out, seen, frontier = [], {node}, [node]
    while frontier:
        for x in g.into(frontier.pop()):
            out.append(x)
            if x.src not in seen:
                seen.add(x.src)
                frontier.append(x.src)
    return out


def downstream(g: Graph, node: str) -> list:
    out, seen, frontier = [], {node}, [node]
    while frontier:
        for x in g.out_of(frontier.pop()):
            out.append(x)
            if x.dst not in seen:
                seen.add(x.dst)
                frontier.append(x.dst)
    return out


def explain(g: Graph, node: str, *, held=None) -> dict:
    """The auditor's questions about ``node``, answered from the graph.

    ``held``, when given, is ``held(sha) -> bool``: whether the bytes are in
    the evidence store now. Every answer is a list of nodes or facts the
    history recorded; nothing is inferred from co-occurrence."""
    up = upstream(g, node)
    nodes = {x.src for x in up}

    def of(kind):
        return sorted(n for n in nodes if n.startswith(kind + ":"))

    def by(kinds):
        return sorted({f"{x.src} ({x.note})" if x.note else x.src
                       for x in up if x.kind in kinds})

    shown = sorted({x.src for x in up
                    if x.kind is Edge.CONTEXT_INCLUSION
                    and x.dst.startswith(("context:", "inference:"))})
    gone = withdrawal(g, [node])
    return {
        "node": node, "state": g.state.get(node),
        "observations": of("observation"),
        "source_bytes": {b: (None if held is None else bool(held(b[6:])))
                         for b in of("bytes")},
        "model_was_shown": shown,
        "assumptions": sorted({f"{n}: {k}={v}" for n in nodes | {node}
                               for k, v in g.facts.get(n, {}).items()
                               if k in ("admission_policy", "policy")}),
        "policies_in_force": of("policy"),
        "verified_by": by({Edge.SCIENTIFIC_VERIFICATION}),
        "authorized_by": by({Edge.AUTHORIZATION}),
        "dependents": sorted({x.dst for x in downstream(g, node)}),
        "stale_if_withdrawn": sorted(gone["stale"]),
        "exposed_if_withdrawn": sorted(gone["exposed"]),
    }
