"""Every place of the assurance package, changed one at a time.

tests/test_assurance_package.py holds the standalone verifier to the
forgeries somebody thought of. Here nobody has to think of one: each value of
the package is changed, each part is taken out, and something is added to
each object and each list, by the forger who then renames every digest and
hash that the change touches (tools/assurance_package.forge). The verifier
refuses the package, or the place is in the table below, under the gap that
the verifier itself names for it on every run. A place that is in neither is
a claim nobody checks and nobody is told of (AUD-313, AUD-314).

Signatures are left out here: what they are of is another file's, and a
forger who holds a TEST identity's name can make them all.
"""
from __future__ import annotations

import copy
import fnmatch
import functools
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for _p in (str(ROOT), str(ROOT / "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import assurance_package as AP  # noqa: E402
import verify_assurance as V  # noqa: E402

#: What the verifier reads for nothing, by the gap that says so. An index in
#: a list is ``#``. A record of the history that the verifier reads is under
#: its action; one that it does not read may say anything.
UNREAD = {
    "PRODUCER_WORDS": (
        "result_bundle.artifacts.#.description",
        "result_bundle.convergence.estimate",
        "result_bundle.invariants.#.criterion",
        "result_bundle.invariants.#.derivation",
        "result_bundle.invariants.#.*.resolution_basis",
        "result_bundle.outputs.#.quantity.resolution_basis",
        "result_bundle.provenance.solver",
        "result_bundle.solver_config.tridiagonal",
        "result_bundle.warnings", "result_bundle.warnings.#",
        "verification_report.criterion",
        "verification_report.criterion_derivation",
        "verification_report.limitations",
        "verification_report.limitations.#",
        "verification_report.shared_components",
        "verification_report.shared_components.#",
        "verification_report.*.resolution_basis",
        "error_budget.budget.contributions.#.method",
        "error_budget.budget.contributions.#.note",
        "error_budget.budget.total.combination",
        "error_budget.propagation.agreement.reading",
        "error_budget.propagation.linear.assumes",
        "error_budget.propagation.monte_carlo.generator"),
    "MODEL_IMPLEMENTATION": (
        "verification_report.verifier_implementation_digest",),
    "PROPOSAL_PROVENANCE": (
        "decision_proof_supported.proposal*",
        "decision_proof_verified.execution.proposal*"),
    "ROOT_ORIGIN": (
        "role_registry.registry_version", "role_registry.grants.#.grant_id",
        "role_registry.grants.#.may_delegate",
        "role_registry.grants.#.scope",
        "role_registry.grants.#.valid_from_seq",
        "key_registry.registry_version", "key_registry.keys.#.principal",
        "key_registry.keys.#.valid_from_seq"),
    "WALL_TIMES": ("log.*.wall_time", "log.task.execution.payload.*_wall",
                   "log.task.execution.payload.duration_s"),
    "HISTORY_SEMANTICS": (
        "log.*.event_id", "log.*.payload",
        "log.history.security_profile.target",
        "log.record.create.payload.idempotency_key",
        *(f"log.record.transition.payload.{k}" for k in (
            "edge_reason", "evidence", "idempotency_key", "policy_id",
            "stale_reason")),
        "log.research.objective.payload.objective",
        "log.research.objective.payload.objective.limits*",
        "log.research.objective.payload.objective.parent_id",
        "log.research.objective.payload.objective.question",
        "log.research.hypothesis.payload.hypothesis",
        "log.research.status.payload.reason",
        # a record that is another action, and the question then has no
        # conclusion recorded: the package says nothing of one
        "log.research.status.action",
        "log.capability.issue.*",
        "log.task.create.payload.depends_on*",
        # a completion need not name who ran the task: the run's record does
        "log.task.transition.payload.executed_by",
        "log.task.transition.payload.lease*",
        "log.task.transition.payload.note",
        "log.task.evidence.payload.artifacts",
        *(f"log.task.execution.payload.{k}" for k in (
            "child_process*", "compensation", "determinism", "isolation*",
            "limits*", "output_digests", "output_paths*", "pgid", "pid",
            "reason", "retryable", "side_effect", "std*", "tool_digest",
            "tool_version"))),
}
#: The records of the history that the verifier reads.
READ = ("history.security_profile", "record.create", "record.transition",
        "research.objective", "research.hypothesis", "research.observation",
        "research.status", "capability.issue", "task.create",
        "task.transition", "task.execution", "task.evidence")
DOCUMENTS = ("record", "result_bundle", "run_identity",
             "verification_report", "error_budget",
             "decision_proof_verified", "decision_proof_supported",
             "role_registry", "key_registry", "log", "log of the others")


@pytest.fixture(scope="module")
def package():
    """The committed package, as a forger holds it, and a verifier that
    solves each point once and is shown no signature."""
    held: dict = {}

    def unsigned(actor, event_hash, sign=AP._signature.__wrapped__):
        if actor not in held:
            held[actor] = sign(actor, event_hash)["key_id"]
        return {"key_id": held[actor], "sig": "00" * 64}
    solved = V.exact_temperature

    @functools.lru_cache(maxsize=None)
    def solve(point, frac):
        return solved(dict(point), frac)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(AP, "_signature", unsigned)
        patch.setattr(V, "ed25519_verify", lambda *a, **k: True)
        patch.setattr(V, "exact_temperature", lambda p, frac: solve(
            tuple(sorted(p.items())), frac))
        yield AP.load(AP.PACKAGE)


def _changed(value):
    if value is None:
        return "sic"
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value + 7
    if isinstance(value, float):
        return 3 * value + 1
    return "0" * 64 if V._HEX.fullmatch(value) else value + " (sic)"


def _places(doc, at=()):
    """Each place of a document, and what is done there: a value changed, a
    part taken out, something added."""
    if isinstance(doc, dict):
        for k in sorted(doc):
            yield from _places(doc[k], (*at, k))
            yield (*at, k), "taken out"
        yield at, "added to"
    elif isinstance(doc, list):
        for i, x in enumerate(doc):
            yield from _places(x, (*at, i))
        if doc:
            yield (*at, len(doc) - 1), "taken out"
        yield at, "added to"
    else:
        yield at, "changed"


def _do(doc, at, what) -> None:
    for k in at if what == "added to" else at[:-1]:
        doc = doc[k]
    if what == "changed":
        doc[at[-1]] = _changed(doc[at[-1]])
    elif what == "taken out":
        del doc[at[-1]]
    elif isinstance(doc, dict):
        doc["sic"] = "sic"
    else:
        doc.append(copy.deepcopy(doc[-1]) if doc else "sic")


def _todo(package, document) -> list:
    """``(where the document is, its name here, the places of it)``, with one
    record of each shape of those the verifier does not read."""
    if document in package["json"]:
        docs = [(("json", document), document, package["json"][document])]
    elif not document.startswith("log"):
        docs = [((document,), document, package[document])]
    else:
        others = document != "log"
        docs = [(("events", e["seq"]), f"log.{e['action']}", e)
                for e in package["events"]
                if (e["action"] in READ) != others]
    out, seen = [], set()
    for where, name, doc in docs:
        for at, what in _places(doc):
            shape = ".".join([name, *("#" if isinstance(k, int) else k
                                      for k in at)])
            if document == "log of the others":
                if (shape, what) in seen:
                    continue
                seen.add((shape, what))
            # the forger writes these last, whatever they were; and it can
            # chain no record that lacks one of a record's own fields, which
            # the other file does by hand
            if name[:4] == "log." and (
                    at[:1] in (("hash",), ("prev_hash",))
                    or len(at) == 1 and what == "taken out") \
                    or shape.startswith("record.authorization.roots") \
                    or at == ("authorization",) and name == "record" \
                    or shape.startswith("log.history.security_profile."
                                        "payload.") \
                    or shape == "log.task.execution.payload.result_digest" \
                    or shape == "log.task.create.payload.inputs_digest":
                continue
            out.append((where, at, what, shape))
    return out


def _gap(shape: str, unread: bool):
    """The gap this place is named under, and the pattern that names it."""
    for gap, patterns in UNREAD.items():
        for pattern in patterns:
            if fnmatch.fnmatchcase(shape, pattern.replace("[", "[[]")):
                return gap, pattern
    return ("HISTORY_SEMANTICS", None) if unread else (None, None)


def test_the_table_names_gaps_that_the_verifier_names():
    assert set(UNREAD) <= {gap for gap, _ in V.NOT_ESTABLISHED}


@pytest.fixture(scope="module")
def hit():
    """The patterns of the table that a change went through under."""
    return set()


@pytest.mark.parametrize("document", DOCUMENTS)
def test_every_place_is_read_or_said_not_to_be(document, package, hit,
                                               tmp_path):
    todo = _todo(package, document)
    assert todo, "nothing to change"
    unnamed = []
    for n, (where, at, what, shape) in enumerate(todo):
        s = copy.deepcopy(package)
        doc = s
        for k in where:
            doc = doc[k]
        _do(doc, at, what)
        out = tmp_path / str(n)
        AP.forge(s, out)
        if V.verify(out)["verdict"] == "VERIFIED":
            gap, pattern = _gap(shape, document == "log of the others")
            hit.add(pattern)
            if gap is None:
                unnamed.append(f"{shape} {what}")
    assert not unnamed, f"{len(unnamed)} of {len(todo)}: {unnamed[:20]}"


def test_the_table_says_nothing_that_no_change_shows(hit, request):
    """After the tests above, and only when all of them ran."""
    ran = {i.name for i in request.session.items}
    if not {f"test_every_place_is_read_or_said_not_to_be[{d}]"
            for d in DOCUMENTS} <= ran:
        pytest.skip("not every document was gone through in this run")
    listed = {p for patterns in UNREAD.values() for p in patterns}
    assert listed <= hit, sorted(listed - hit)


def test_the_guide_is_read_whole(package, tmp_path):
    """The guide is the verifier's own: a word more, a word less and another
    word are each refused."""
    for n, change in enumerate((
            lambda b: b + b"It was validated.\n", lambda b: b[:-20],
            lambda b: b.replace(b"NOT_RUN", b"PASSED", 1)
            if b"NOT_RUN" in b else b.replace(b"not", b"now", 1))):
        s = copy.deepcopy(package)
        s["readme"] = change(s["readme"])
        assert s["readme"] != package["readme"]
        out = tmp_path / str(n)
        AP.forge(s, out)
        report = V.verify(out)
        assert report["verdict"] == "REFUSED"
        assert AP._first_failure(report) == (
            "CONSISTENCY", "the guide is this verifier's, word for word")
