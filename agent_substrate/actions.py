"""Every action name this package writes, and which subsystem owns it.

WHY A REGISTRY RATHER THAN EACH REDUCER GUESSING

The design premise is that ONE hash-chained log is the authority history.
Several reducers project it: the authority store reads ``record.*``, the
scheduler reads ``scheduler.*``, the policy store reads ``policy.*``, and so
on. Each of them meets every other subsystem's events on the way past.

Two behaviours were in tension, and both are right:

  * an event a reducer does not understand must NOT be silently skipped --
    that is how a future writer adds an authority-relevant event that older
    readers quietly drop, and the state they reconstruct is then confidently
    wrong;
  * an event belonging to another subsystem is not this reducer's business,
    and refusing it makes a shared log impossible -- which is what actually
    happened: the authority store raised on ``policy.publish`` and no two
    subsystems could use one log.

The distinction the reducers were missing is between FOREIGN and UNKNOWN. A
foreign action is one this package writes and another reducer owns: skip it.
An unknown action is one nothing here writes: refuse, because it is either a
newer schema this build cannot interpret or something that has no business in
the log.

ADDING AN ACTION IS AN EDIT TO THIS FILE

Deliberately. A new durable action is a new thing the system can be asked to
remember, and it should be visible in review rather than appearing as a
string somewhere.
"""
from __future__ import annotations

import functools
from typing import FrozenSet

#: action -> the module that owns and applies it.
OWNERS: dict = {
    # agent_substrate.store -- the authority record state machine
    "record.create": "store",
    "record.transition": "store",
    "record.depend": "store",
    #: The digest of a projection snapshot, at the log position it describes.
    #: Written so a checkpoint's claim about state lives INSIDE the hash
    #: chain rather than only in a file anyone can rewrite. See D-2026-30.
    "checkpoint.state": "store",
    # agent_substrate.governed_tasks -- the durable task lifecycle
    "task.create": "governed_tasks",
    "task.transition": "governed_tasks",
    "task.execution": "governed_tasks",
    "task.evidence": "governed_tasks",
    "task.compensation": "governed_tasks",
    "task.compensation.authorize": "governed_tasks",
    "task.separate_verification": "governed_tasks",
    "task.reexecution": "governed_tasks",
    # agent_substrate.capability -- the ledger that makes a grant real
    "capability.issue": "capability",
    "capability.revoke": "capability",
    "capability.root": "capability",
    # agent_substrate.policy
    "policy.publish": "policy",
    "policy.decision": "policy",
    # D-2026-148: a policy's owner withdraws it, and from then on it
    # authorizes nothing
    "policy.withdraw": "policy",
    # agent_substrate.scheduler
    "scheduler.enqueue": "scheduler",
    "scheduler.transition": "scheduler",
    "scheduler.priority": "scheduler",
    "scheduler.lease_renew": "scheduler",
    # agent_substrate.memory
    "memory.write": "memory",
    "memory.status": "memory",
    # AUD-044: a source invalidated, whether or not anything rests on it yet
    "memory.invalidate": "memory",
    # agent_substrate.agents
    "agent.register": "agents",
    "agent.retire": "agents",
    "agent.message": "agents",
    "agent.claim": "agents",
    "agent.escalation": "agents",
    "agent.escalation.answer": "agents",
    # agent_substrate.netauth
    "network.grant": "netauth",
    "network.service": "netauth",
    "network.request": "netauth",
    "network.result": "netauth",
    # agent_substrate.secrets
    "secret.grant": "secrets",
    "secret.access": "secrets",
    # Missing until follow-up A: a provisioning record made every reducer
    # on the log refuse the whole history as UNKNOWN (D-2026-85).
    "secret.provision": "secrets",
    # agent_substrate.context
    "context.build": "context",
    # agent_substrate.readpath -- every governed read, permitted or refused
    "file.read": "readpath",
    # agent_substrate.idempotency -- durable, owner-scoped request identity
    "idempotency.bind": "idempotency",
    # agent_substrate.proposals -- a proposal received at the ingress: input,
    # NON_AUTHORITATIVE, recorded before anything runs
    "proposal.receive": "proposals",
    # agent_substrate.inference -- Gate B: spending authority granted by the
    # root issuer, and each model call reserved at its worst case, dispatched
    # inside its lease, and settled once. A response is input, never evidence.
    "inference.budget": "inference",
    "inference.reserve": "inference",
    "inference.dispatch": "inference",
    "inference.result": "inference",
    # agent_substrate.research -- Gate C: objectives, hypotheses decided
    # from verified results, observations read from result bundles, what
    # became of each, and the bounded controller's steps. None is authority.
    "research.objective": "research",
    "research.hypothesis": "research",
    "research.observation": "research",
    "research.status": "research",
    "research.step": "research",
    # Assurance F: how long one source's observations stay current, set by
    # the objective's owner
    "research.freshness": "research",
    # agent_substrate.events -- the security profile a history is written
    # under, declared by its first event and enforced by the read primitives
    # themselves; every reducer meets it at seq 0 and passes it by (D-2026-92)
    "history.security_profile": "events",
    # agent_substrate.store -- D-2026-148: promotions on this history name a
    # policy published on it by an authority it names, and in force
    "authority.policy_binding": "store",
    # agent_substrate.roles -- AUD-011, AUD-017: a holder passes a narrower
    # copy of a registry grant to another principal, and withdraws it. The
    # grants themselves come from a registry outside the log.
    "role.delegate": "roles",
    "role.revoke": "roles",
}

KNOWN: FrozenSet[str] = frozenset(OWNERS)

#: What a reducer should do with an action.
MINE = "MINE"
FOREIGN = "FOREIGN"
UNKNOWN = "UNKNOWN"


class UnknownAction(Exception):
    """An action no module in this package writes. Always fail closed."""


def owner(action: str) -> str | None:
    """Which module owns ``action``, or None if nothing here writes it."""
    return OWNERS.get(action)


def unknown_refusal(ev) -> str | None:
    """Why a reducer refuses ``ev``, or None when this package writes its
    action. Worded once, for every reducer over a shared log: another
    subsystem's action is skipped, and one no module writes is refused, as
    a newer schema this build cannot read or something with no business in
    the log (AUD-046, AUD-054)."""
    if owner(ev.action) is not None:
        return None
    return (f"seq {ev.seq}: unknown action {ev.action!r}; no module in this "
            "package writes it, so a reader that read past it would be "
            "missing whatever it recorded")


#: Where a record says what it is about, which is the name its writer files
#: it under; of two places, the second is that of a withdrawal. Not here: a
#: kind that names nothing itself (a use of a secret, the answer to an egress
#: request), a policy's decision, whose caller says what it is filed under, a
#: message, which names whom it is for and its task and stands under either,
#: and a receipt, a reservation, an egress request and an escalation's
#: answer, which their own readers ask. The second reader has a table of its
#: own (``reconstruct._FILED_UNDER``), and a test holds the two to be one.
ABOUT: dict = {
    "agent.claim": (("task_id",),),
    "agent.escalation": (("escalation", "task_id"),),
    "agent.register": (("identity", "instance_id"),),
    "agent.retire": (("instance_id",),),
    "capability.issue": (("task_id",),),
    "capability.revoke": (("capability_id",),),
    "capability.root": (("issuer",),),
    "context.build": (("manifest", "task_id"),),
    "file.read": (("request", "task_id"), ("request", "resource")),
    "idempotency.bind": (("task_id",),),
    "inference.budget": (("budget", "budget_id"), ("budget_id",)),
    "inference.dispatch": (("request_id",),),
    "inference.result": (("request_id",),),
    "memory.invalidate": (("source",),),
    "memory.status": (("memory_id",),),
    "memory.write": (("entry", "memory_id"),),
    "network.grant": (("grant", "task_id"), ("grant_id",)),
    "network.service": (("service", "service_id"),),
    "policy.publish": (("document", "policy_id"),),
    "policy.withdraw": (("policy_id",),),
    "record.create": (("record_id",),),
    "record.depend": (("record_id",),),
    "record.transition": (("record_id",),),
    "research.freshness": (("freshness", "policy_id"),),
    "research.hypothesis": (("hypothesis", "hypothesis_id"),),
    "research.objective": (("objective", "objective_id"),),
    "research.observation": (("observation", "observation_id"),),
    "research.status": (("target_id",),),
    "research.step": (("step", "objective_id"),),
    "role.delegate": (("delegation_id",),),
    "role.revoke": (("delegation_id",),),
    "scheduler.enqueue": (("job", "job_id"),),
    "scheduler.lease_renew": (("job_id",),),
    "scheduler.priority": (("job_id",),),
    "scheduler.transition": (("job_id",),),
    "secret.grant": (("grant", "task_id"), ("grant_id",)),
    "secret.provision": (("secret_id",),),
    "task.compensation": (("task_id",),),
    "task.compensation.authorize": (("task_id",),),
    "task.create": (("task_id",),),
    "task.evidence": (("task_id",),),
    "task.execution": (("task_id",),),
    "task.reexecution": (("task_id",),),
    "task.separate_verification": (("task_id",),),
    "task.transition": (("task_id",),),
}


def about(action: str, payload) -> str | None:
    """What a record of ``action`` that says ``payload`` is about, and so the
    name it is filed under; None where it names nothing."""
    for path in ABOUT.get(action, ()):
        named = payload
        for key in path:
            named = named.get(key) if isinstance(named, dict) else None
        if isinstance(named, str) and named:
            return named
    return None


def misfiled(ev, mine: str) -> str | None:
    """Why the reducer of module ``mine`` refuses ``ev``, a record of its own
    that is filed under another name than the one it is about, or None
    (AUD-390). A reducer folds a record for what its payload names, and
    whoever asks the log what became of a job or a grant asks by the name:
    a withdrawal filed under another took effect, and was missing from the
    answer. No writer here files one so."""
    if owner(ev.action) != mine:
        return None
    named = about(ev.action, ev.payload)
    if named is None or named == ev.target:
        return None
    return (f"seq {ev.seq}: a {ev.action} of {named!r:.80} is filed under "
            f"{ev.target!r:.80}, where nobody who asks about the one would "
            "find it")


def asks_filing(mine: str, error):
    """For the fold of module ``mine``: a record of its own that
    :func:`misfiled` names is refused, as ``error``. Asked last, so that what
    is wrong with the record itself is said first."""
    def wrap(fold):
        @functools.wraps(fold)
        def run(self, ev, *args, **kwargs):
            out = fold(self, ev, *args, **kwargs)
            why = misfiled(ev, mine)
            if why is not None:
                raise error(why)
            return out
        return run
    return wrap


def classify(action: str, *, mine) -> str:
    """MINE, FOREIGN or UNKNOWN, from one reducer's point of view.

    ``mine`` is the set of actions this reducer applies. An action in it is
    MINE; one owned by another module here is FOREIGN and may be skipped; and
    anything else is UNKNOWN, which is the case that must never be skipped.
    """
    if action in mine:
        return MINE
    if action in OWNERS:
        return FOREIGN
    return UNKNOWN


def require_known(action: str, *, mine, where: str = "") -> str:
    """Classify, raising :class:`UnknownAction` for anything unrecognised."""
    kind = classify(action, mine=mine)
    if kind is UNKNOWN or kind == UNKNOWN:
        prefix = f"{where}: " if where else ""
        raise UnknownAction(
            f"{prefix}unknown action {action!r}. No module in this package "
            "writes it, so it is either a record from a newer schema this "
            "build cannot interpret or something that does not belong in the "
            "log. Refusing to project a history with a hole in it: an "
            "authority-relevant event that older readers quietly drop makes "
            "the state they reconstruct confidently wrong.")
    return kind
