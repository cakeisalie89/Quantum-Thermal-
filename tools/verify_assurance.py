#!/usr/bin/env python3
"""Verify a scientific assurance package from the package alone.

    python3 -I verify_assurance.py PACKAGE [--expect-package-digest HEX]
                                           [--expect-head SEQ:HASH]

PORTABLE BY CONSTRUCTION. This file imports the Python standard library and
nothing else. Copy it by itself to a machine with no checkout of the
repository and no network, and run it there. Obtain it from somewhere you
trust, never from the package: a package that brought its own verifier
would be checking itself, so this program refuses to run from inside the
package it is asked about.

WHAT IT TRUSTS: its own code and the Python standard library. Nothing the
package says is taken as true until a check below has held it to something
else in the package, or to a computation of the verifier's own. The
producing agent, its explanations, its CI logs, its workspace and its
cached projections are not consulted: none of them is in the package.

WHAT IT ESTABLISHES, IN ORDER. Seven levels, each needing the one before
it and reported separately; a level after a failed one is NOT_REACHED,
never passed.

  INTEGRITY     every file is exactly the one SHA256SUMS lists, nothing is
                missing or added, nothing is a link, and each evidence file
                is named by its own digest;
  CONSISTENCY   the record and the evidence say the same things: the model,
                its inputs and their units, its outputs, the check's subject,
                the error budget's point and value. The record states the
                problem this verifier can recheck, claims no kind of
                establishment the package cannot carry, and names every gap
                this verifier knows of. All else it says of its evidence is
                what the evidence says, and what it and the guide say in
                words is what this verifier says in their place. The bundle
                and its check's report have the parts this verifier knows,
                and no other;
  HISTORY       the event log is a hash chain from its genesis, each record
                in the canonical encoding, ending at the head the record
                states;
  AUTHENTICATION
                the history's first record declares it GOVERNED, naming the
                digests of the key and role registries the package carries,
                and every record is attested by a key that registry holds
                for its actor, valid at its position, its Ed25519 signature
                verified here (RFC 8032, restated: nothing is imported);
  AUTHORIZATION every act the role registry governs -- each record's
                proposal and each transition, each governed task's
                submission, execution and verification, each policy
                publication, whose policies promote, each reservation of
                spending, and what is recorded of each question -- was made
                by a party a grant names, for that role, over that scope, at
                that position: the producer's rules, restated. A history
                holding a governed act whose rules are not restated here is
                refused;
  DECISION      what the record reports is in that history as reported, and
                by records the producer's own ledgers take: the question its
                owner registered, once and before anything was recorded of
                an answer; the hypothesis, which rests on no other; what
                became of it, recorded by no agent that works on it; the
                result, proposed by one party and verified by another on
                exactly this package's evidence, each of its moves one its
                lifecycle has, and not withdrawn since; the governed run that
                made the bundle and another party's check of it, each asked
                for just that, which stood then and stand at the head of the
                history. A party is an agent, by what the history registers:
                two instances of one agent are one party, and one that had
                left, or is registered for something else, takes no part;
                the hypothesis decided on an observation of this result; and
                the producer's proofs of the two decisions, part by part;
  RECHECK       the verifier's own computation. It solves the stated
                equations in closed form (an eigenfunction series, its
                coefficients integrated exactly, its eigenvalues found by
                bracketed Newton iteration, all written here) and holds the
                package to it: every temperature the model reported, the
                model's whole final profile, the budget's measured
                discretization, the parametric spread (the same declared
                draws, propagated through the exact solution instead of the
                model), the budget's arithmetic, what the check measured,
                the model's heat balance, and the hypothesis's verdict.

WHAT IT CANNOT ESTABLISH is listed in NOT_ESTABLISHED and reported on every
run. Two of the items an operator can supply: a package digest and a history
head, each obtained from a channel independent of the package
(--expect-package-digest, --expect-head). Without them, a package anyone
assembled consistently passes every level: consistency is not origin.

EXIT STATUS
  0  every level holds, and every expectation supplied matched
  1  REFUSED: a check failed, or an expectation did not match
  2  UNREADABLE: there is no package at that path
  3  MISUSE: the verifier is inside the package, or an argument is malformed
  anything else, including 4 for an error inside the verifier, is not a pass
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import stat
import struct
import sys
from pathlib import Path
from typing import Any, Iterable

VERSION = 7
RECORD_SCHEMA = "scientific-assurance-record/2"
REPORT_SCHEMA = "assurance-verification/2"
#: the one problem this verifier can recheck, by name; a package about any
#: other is refused rather than rechecked against the wrong equations
PROBLEM = "slab-1d-insulated-convective/1"

SUMS = "SHA256SUMS"
RECORD = "assurance_record.json"
LOG = "history/log.jsonl"
README = "README.md"
#: the history's roots, which the package carries: the attestation of each
#: record, and the key and role registries its first record declares
ATTESTATIONS = "history/attestations.jsonl"
KEY_REGISTRY = "trust/key_registry.json"
ROLE_REGISTRY = "trust/role_registry.json"
ROOT_FILES = (ATTESTATIONS, KEY_REGISTRY, ROLE_REGISTRY)
GOVERNED = "GOVERNED"
GOVERNED_REQUIREMENT = "harness/history-security/v1"
EVIDENCE = "evidence/"
MAX_FILES = 256
MAX_DEPTH = 4
MAX_FILE_BYTES = 8 << 20
MAX_TOTAL_BYTES = 32 << 20
MAX_LINE_BYTES = 1 << 20
#: how deep a log record nests, the record itself counted: the log's own
#: bound (agent_substrate.events.MAX_NESTING), restated here as a number
MAX_NESTING = 64
_PATH = re.compile(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*")
_PACKAGE_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_HEX = re.compile(r"[0-9a-f]{64}")
_SUM_LINE = re.compile(r"([0-9a-f]{64})  (\S+)")
_EPS = sys.float_info.epsilon

RECORD_KEYS = frozenset({
    "schema", "package_id", "verifier", "question", "hypothesis",
    "mathematical_statement", "assumptions", "model", "inputs", "toolchain",
    "results", "error_budget", "independent_checks", "formal", "evidence",
    "authorization", "history", "establishment", "authority", "trust_roots",
    "not_established", "reproduction"})
EVIDENCE_ROLES = frozenset({
    "result_bundle", "run_identity", "temperature_field",
    "verification_report", "error_budget", "decision_proof_verified",
    "decision_proof_supported"})
#: the units the closed-form solution below is written in; a record that
#: states another unit for an input is not asking about these equations
UNITS = {"L_m": "m", "T0_K": "K", "T_inf_K": "K", "h_W_m2_K": "W m^-2 K^-1",
         "k_W_m_K": "W m^-1 K^-1", "q_W_m3": "W m^-3",
         "rho_c_J_m3_K": "J m^-3 K^-1", "t_end_s": "s", "n_cells": "1",
         "n_steps": "1"}
#: where the model reports a temperature, as a fraction of L
SAMPLES = {"T_at_0": 0.0, "T_at_quarter": 0.25, "T_at_half": 0.5,
           "T_at_three_quarter": 0.75, "T_at_L": 1.0}
#: what else it reports: the heat put in, the heat that left, what the slab
#: holds more than at the start, and how far the three are from balancing
ENERGIES = {"energy_in": "J m^-2", "energy_out": "J m^-2",
            "stored_energy_change": "J m^-2",
            "energy_relative_residual": "1"}
#: the bound the model holds that balance to
BALANCE = 1e-9
#: the check of the model whose report a package carries: the one whose
#: criterion this verifier can apply again
CHECK = {"check_id": "thermal.slab_method_of_lines",
         "check_type": "INDEPENDENT_IMPLEMENTATION",
         "independence": "DIFFERENT_DISCRETIZATION",
         "evidence": [], "observations": []}
#: Roache's factor of safety on a two-level discretization estimate: the
#: criterion the producer's own analytic check applies, restated here
GCI_SAFETY = 3.0
#: what a package may say of the kinds of establishment it cannot carry
UNCLAIMED = ("NOT_RUN", "NOT_ESTABLISHED")
CARRIED = ("NUMERICALLY_VERIFIED",)
NOT_CARRIED = ("FORMALLY_PROVED", "INDEPENDENTLY_REPRODUCED",
               "EXPERIMENTALLY_VALIDATED", "MODEL_ASSESSED")
#: decisions a record may report as the result's standing state
STANDING = ("VERIFIED", "PROMOTED")
#: the admission policies a scientific result's verification is decided
#: under. The second asks the check to state its agreement -- its own value
#: and error for each output it compared -- and an observation of the result
#: then claims no more precision than that agreement supports (AUD-025).
#: Restated, not imported: this file runs alone.
ADMISSION_V1 = "scientific_result.admission/1"
ADMISSION_V2 = "scientific_result.admission/2"
_EVENT_FIELDS = ("seq", "event_id", "wall_time", "actor", "action", "target",
                 "payload", "prev_hash", "canonical_form_version")

#: What this verifier cannot establish from a package, whatever the package
#: says. A record must name every one of them: a record that leaves one out
#: claims more than any offline check can give it.
NOT_ESTABLISHED = (
    ("PACKAGE_ORIGIN",
     "that this is the package that was published: a package anyone "
     "assembled consistently passes every level. Supply "
     "--expect-package-digest, obtained independently of the package."),
    ("HISTORY_ANCHORED",
     "that the history is the producer's whole history and not a consistent "
     "rewrite: the chain binds its records to one another, not to anything "
     "outside. Supply --expect-head from an independent witness."),
    ("PRODUCER_EXECUTION",
     "that the producer's processes did what the log records: the log is "
     "the producer's statement, chained, and signed with the keys the "
     "package carries."),
    ("MODEL_IMPLEMENTATION",
     "that the code at the stated implementation digests computed the "
     "bundle and made its check: re-running either needs the producer's "
     "source."),
    ("ROOT_ORIGIN",
     "that the key and role registries are the ones the producer's "
     "deployment holds: the history's first record pins their digests, so "
     "they are the history's own, and a history and registries assembled "
     "together pass. Supply --expect-package-digest or --expect-head, "
     "obtained independently of the package."),
    ("KEY_CUSTODY",
     "that each record was signed by the party it names: every key in the "
     "registry is a TEST identity, whose secret anyone can derive from its "
     "name, so the signatures show that the protocol was followed, not who "
     "acted. No production key is provisioned (an owner decision)."),
    ("FORMAL_PROOF", "any machine-checked proof: the package carries none."),
    ("PHYSICAL_VALIDITY",
     "that the equations describe any real slab: no temperature of one was "
     "observed."),
    ("INPUT_DISTRIBUTIONS",
     "that the declared input spreads are right: they are declared, not "
     "measured."),
    ("PRODUCER_TOOLCHAIN",
     "the producer's interpreter, libraries and machine: the bundle states "
     "them, and nothing here can see them."),
    ("WALL_TIMES",
     "when anything happened: the times in the log are the producer's "
     "clock."),
    ("HISTORY_SEMANTICS",
     "what the history's other records mean: the verifier reads the "
     "question, the hypothesis and what was said of either, the "
     "observations of the result, the result's creation and transitions, "
     "and the creation, transitions, runs and captured evidence of the "
     "governed tasks, with the capabilities issued for the one that ran the "
     "model and the policies that a promotion names. Every other record is "
     "chained, signed and not interpreted, and so is what one of these says "
     "that nothing here rests on: a note, a reason, a limit, a lease, a key, "
     "a path, a process, what a tool printed, what else lay where it "
     "wrote."),
    ("PROPOSAL_PROVENANCE",
     "which inference, asked under which context, gave a proposal: the "
     "producer's proofs of the two decisions say so, and the verifier reads "
     "no proposal and no inference."),
    ("PRODUCER_WORDS",
     "what the evidence and the history say in words: the sentences of the "
     "question and of the hypothesis, the descriptions, methods, bases, "
     "notes, criteria, warnings and limitations are the producer's, in the "
     "record too. The verifier reads the prediction, the numbers, the units, "
     "the names, the digests and the verdicts, and all else that the record "
     "and the guide say is in its own words."),
)
LEVELS = ("INTEGRITY", "CONSISTENCY", "HISTORY", "AUTHENTICATION",
          "AUTHORIZATION", "DECISION", "RECHECK")

# ---------------------------------------------------- the package's words
#
# WHAT A PACKAGE SAYS THAT IS NO COPY OF ITS EVIDENCE OR ITS HISTORY: the
# problem it is about, what it assumes, what is established and what is not,
# what a reader has to trust, and how to check it all. The words are this
# verifier's, and the producer writes the record and the guide with them from
# here. A package that says anything else in their place is refused, for
# nothing in it could hold it to anything (AUD-314).

NON_AUTHORITATIVE = "NON_AUTHORITATIVE"
PACKAGES = "docs/assurance/package/"
EQUATIONS = (
    "rho_c dT/dt = k d2T/dx2 + q, for 0 < x < L and t > 0",
    "dT/dx = 0 at x = 0: the face is insulated (the slab's symmetry plane)",
    "-k dT/dx = h (T - T_inf) at x = L: convection to the surroundings",
    "T = T0 at t = 0, everywhere")
EXACT = ("T = T_s(x) + sum_n c_n exp(-k t z_n^2 / (rho_c L^2)) cos(z_n x / L),"
         " T_s = T_inf + q L / h + q (L^2 - x^2) / (2 k),"
         " z_n tan z_n = h L / k,"
         " c_n the projection of T0 - T_s on cos(z_n x / L)")
ASSUMPTIONS = (
    "conduction in one dimension, with k and rho_c constant",
    "a uniform volumetric source q",
    "an insulated face at x = 0 and convection with a constant h at x = L, "
    "with no radiation",
    "a uniform initial temperature T0",
    "the inputs are exact at the documented point; the budget's parametric "
    "part is conditional on declared, illustrative spreads")
TRUST_ROOTS = (
    "the verifier, tools/verify_assurance.py, obtained independently of this "
    "package, from the repository at a commit you trust; this package does "
    "not carry it",
    "a Python 3 interpreter and its standard library",
    "for the package's origin: the sha256 of SHA256SUMS, obtained from a "
    "channel independent of the package, such as the repository's history "
    "at a commit you trust; the package is not signed, because signing needs "
    "an identity only the owner can provision",
    "for the history: a head (seq and hash) from a witness independent of "
    "the producer; none is offered here",
    "for authority: the key and role registries the history's first "
    "record declares, which the package carries and the verifier holds "
    "every record and every governed act to. Their keys are TEST "
    "identities, whose secrets anyone can derive from their names; a "
    "production registry is an owner decision")
#: Who ran the check whose report the package carries, and the two checks
#: beside it: the budget's, and this verifier's own.
CHECK_RUN_BY = ("the producer's governed check task, verified separately "
                "before the reviewer decided")
OTHER_CHECKS = (
    {"check_id": "thermal.slab_series", "evidence": "error_budget",
     "status": "MEASURED",
     "establishes": "the model's discretization error at the point, against "
                    "the closed-form series",
     "run_by": "tools/slab_uq.py"},
    {"check_id": "verify_assurance.exact_solution", "evidence": None,
     "status": "RUN_BY_THE_VERIFIER",
     "establishes": "agreement with the verifier's own closed-form solution, "
                    "and the verdict it gives",
     "run_by": "whoever runs the verifier: the result is in their report, "
               "never in this record"})
ANCHORED_BY = ("nothing outside this package: compare the head with one "
               "obtained independently (--expect-head)")


def reproduction(package_id: str) -> list:
    """How a reader checks the package, step by step."""
    return [
        f"1. Obtain the package: the directory {PACKAGES}{package_id} of the "
        "repository at a commit you trust, and tools/verify_assurance.py "
        "from that commit or another you trust.",
        "2. Verify its integrity and origin: python3 -I verify_assurance.py "
        "PACKAGE --expect-package-digest DIGEST, with DIGEST the sha256 of "
        "SHA256SUMS as your trusted channel gives it.",
        "3. Identify its dependencies: verifying needs only Python 3 and its "
        "standard library. Re-running the model needs the repository at a "
        "commit whose model closure digests to the record's "
        "implementation_digest, with its locked environment (uv sync).",
        "4. Run the independent check: the verifier's RECHECK level solves "
        "the stated equations in closed form and reports what it measured.",
        "5. Inspect the assumptions: the record's mathematical_statement and "
        "assumptions, the budget's contributions and the check's limitations "
        "(evidence files named in the record).",
        "6. Confirm the authority decision: the verifier's DECISION level; "
        "with the repository, python tools/assurance_package.py --check also "
        "re-runs the model at the recorded inputs.",
        "7. Corrupt an artifact and observe the refusal: change one byte of "
        "any file of a copy and run the verifier again; it refuses at "
        "INTEGRITY and names the file.",
    ]


def said(package_id: str) -> dict:
    """What a record says in words, by its fields."""
    return {
        "schema": RECORD_SCHEMA,
        "package_id": package_id,
        "verifier": {"program": "tools/verify_assurance.py",
                     "version": VERSION,
                     "obtain": "from the repository at a commit you trust; "
                               "never from this package, which does not "
                               "carry it"},
        "mathematical_statement": {
            "problem": PROBLEM, "equations": list(EQUATIONS),
            "output": "T_at_half = T(L/2, t_end)",
            "exact_solution": EXACT,
            "discretization": "the model: cell-centred finite volume with "
                              "Crank-Nicolson in time, at n_cells and "
                              "n_steps; samples interpolated linearly "
                              "between cell centres"},
        "assumptions": list(ASSUMPTIONS),
        "formal": {"status": "NOT_RUN",
                   "reason": "no machine-checked proof of any statement here "
                             "exists: the Lean toolchain was not permitted to "
                             "execute where this was produced, an owner "
                             "decision that is pending"},
        "establishment": {
            "FORMALLY_PROVED": "NOT_RUN: no proof exists",
            "NUMERICALLY_VERIFIED": "CLAIMED: an independent method-of-lines "
                                    "check passed, and the closed-form series "
                                    "measured the discretization; the "
                                    "verifier re-derives the agreement",
            "INDEPENDENTLY_REPRODUCED": "NOT_ESTABLISHED: no party but the "
                                        "producer has run the verifier on "
                                        "this package; a reader who runs it "
                                        "holds their own evidence, which "
                                        "this record does not claim",
            "EXPERIMENTALLY_VALIDATED": "NOT_RUN: no temperature of a real "
                                        "slab was observed",
            "MODEL_ASSESSED": "NOT_RUN: every proposal came from a scripted "
                              "agent; no language model assessed anything"},
        "authority": NON_AUTHORITATIVE,
        "trust_roots": list(TRUST_ROOTS),
        "not_established": [{"id": k, "why": v} for k, v in NOT_ESTABLISHED],
        "reproduction": reproduction(package_id),
    }


def guide(package_id: str) -> bytes:
    """The package's README. It cites no digest: the record holds them, and a
    guide that restated one could disagree with it."""
    steps = "\n".join(reproduction(package_id))
    gaps = "\n".join(f"- {k}: {v}" for k, v in NOT_ESTABLISHED)
    roots = "\n".join(f"- {r}" for r in TRUST_ROOTS)
    return f"""# Assurance package: the slab's mid-plane temperature

A portable package of evidence for one answer: whether the transient slab's
temperature at x = L/2 stays below 1000 K at the documented point. It is
evidence and authorizes nothing (NON_AUTHORITATIVE), and it is a statement
about a model (MODEL_ONLY): no temperature of a real slab was observed.

The record is `assurance_record.json`. The run's event log is
`history/log.jsonl`. Each piece of evidence is `evidence/<sha256>`, named by
its own digest, and the record says which is which. `SHA256SUMS` lists
every other file.

## Checking it

    python3 -I verify_assurance.py PATH/TO/THIS/DIRECTORY \\
        [--expect-package-digest SHA256] [--expect-head SEQ:SHA256]

The verifier imports the Python standard library and nothing else. Obtain
it independently of this package: a package cannot vouch for its own
checker. It reports seven levels (INTEGRITY, CONSISTENCY, HISTORY,
AUTHENTICATION, AUTHORIZATION, DECISION, RECHECK) and exits 0 only when every
one holds and every expectation you supplied matched. At AUTHENTICATION and
AUTHORIZATION it holds every record of the history to a key, and every act
the role registry governs to a grant, under the two registries the
history's first record declares and this package carries. At DECISION it
holds the question, the run, its check, the result and the verdict to the
rules the producer's own ledgers keep. At RECHECK it solves the slab
equations itself, in closed form, and holds the package's numbers to its own.
The words of this guide and of the record are the verifier's too: it refuses
a package that says anything else in their place.

## What you must trust

{roots}

## What no offline check establishes

The verifier lists these on every run. Without the two expectations, a
package anyone assembled consistently passes every level: consistency is
not origin.

{gaps}

## Reproducing it

{steps}
""".encode()


class Misuse(Exception):
    """The verifier was asked to do something it must not."""


class Unreadable(Exception):
    """There is no package to read."""


class Refused(Exception):
    """A check that could not even be evaluated: (check, detail)."""


# ------------------------------------------------------------ encodings

def canonical(obj) -> bytes:
    """The one byte form of a record: sorted keys, ASCII, no whitespace, no
    NaN. Restated from the producer's contract, not imported."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=True,
                      separators=(",", ":"), allow_nan=False).encode("ascii")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _no_duplicates(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"the key {k!r} is given twice")
        out[k] = v
    return out


def _no_constant(name):
    raise ValueError(f"{name} is not JSON")


def _finite(text: str) -> float:
    """A JSON number as a float, refused if it does not fit one: 1e400 is
    valid JSON and parses to infinity without passing through
    ``parse_constant``."""
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"{text} is not a finite number")
    return value


def strict_json(raw: bytes, where: str):
    """JSON as one reading of it: UTF-8, no key given twice (whose first and
    last values different readers would show), no NaN, Infinity or number
    too large for a float."""
    try:
        return json.loads(raw.decode("utf-8"),
                          object_pairs_hook=_no_duplicates,
                          parse_constant=_no_constant, parse_float=_finite)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise Refused(f"{where} is one reading of JSON",
                      f"{type(exc).__name__}: {exc}") from exc


# ------------------------------------------------------------ the files

def _walk(root: Path) -> dict:
    """relative path -> size, for every regular file under ``root``; a link,
    a device or anything else that is not a file or a directory is refused,
    and so is a tree past the bounds."""
    out: dict = {}
    total = 0

    def visit(d: Path, rel: str, depth: int):
        nonlocal total
        if depth > MAX_DEPTH:
            raise Refused("the package is no deeper than the bound",
                          f"{rel or '.'} is {depth} levels down")
        with os.scandir(d) as it:
            entries = sorted(it, key=lambda e: e.name)
        for e in entries:
            r = f"{rel}{e.name}"
            st = e.stat(follow_symlinks=False)
            if stat.S_ISDIR(st.st_mode):
                visit(Path(e.path), r + "/", depth + 1)
            elif stat.S_ISREG(st.st_mode):
                out[r] = st.st_size
                total += st.st_size
                if len(out) > MAX_FILES or total > MAX_TOTAL_BYTES:
                    raise Refused("the package is within its bounds",
                                  f"more than {MAX_FILES} files or "
                                  f"{MAX_TOTAL_BYTES} bytes")
            else:
                raise Refused("every entry is a file or a directory",
                              f"{r} is a link or a special file")
    visit(root, "", 0)
    return out


def _read(root: Path, rel: str) -> bytes:
    """A file's bytes, opened without following a link, bounded."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(root / rel, flags)
    except OSError as exc:
        raise Refused(f"{rel} can be read", f"{type(exc).__name__}: {exc}") \
            from exc
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE_BYTES:
            raise Refused(f"{rel} is a file within the bound",
                          f"mode {st.st_mode:o}, {st.st_size} bytes")
        data = fh.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise Refused(f"{rel} is a file within the bound", "it grew")
    return data


def _parse_sums(raw: bytes) -> dict:
    """SHA256SUMS: one ``<digest>  <path>`` line per file, sorted, each path
    once, every path inside the package, the file ending in a newline."""
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise Refused("SHA256SUMS is ASCII", str(exc)) from exc
    if not text.endswith("\n"):
        raise Refused("SHA256SUMS ends with a newline", "it does not")
    out: dict = {}
    last = None
    for n, line in enumerate(text[:-1].split("\n"), 1):
        m = _SUM_LINE.fullmatch(line)
        if m is None:
            raise Refused("every SHA256SUMS line is <sha256>  <path>",
                          f"line {n}: {line[:120]!r}")
        digest_, path = m.groups()
        segs = path.split("/")
        if not _PATH.fullmatch(path) or any(s in (".", "..") for s in segs):
            raise Refused("every listed path is inside the package",
                          f"line {n}: {path!r}")
        if path == SUMS:
            raise Refused("SHA256SUMS does not list itself", f"line {n}")
        if last is not None and path <= last:
            raise Refused("SHA256SUMS lists each path once, in order",
                          f"line {n}: {path!r} after {last!r}")
        out[path], last = digest_, path
    return out


# ------------------------------------------------------- the exact solution

def _eigenvalue(n: int, bi: float) -> float:
    """The n-th root z of z sin z = Bi cos z, which lies in
    ((n - 1) pi, (n - 1/2) pi): Newton's method kept inside a shrinking
    bracket, falling back to bisection whenever a step would leave it."""
    a, b = (n - 1) * math.pi, (n - 0.5) * math.pi

    def f(z):
        return z * math.sin(z) - bi * math.cos(z)

    fa = f(a)
    z = 0.5 * (a + b)
    for _ in range(200):
        fz = f(z)
        if fz == 0.0:
            return z
        if (fz < 0.0) == (fa < 0.0):
            a, fa = z, fz
        else:
            b = z
        d = (1.0 + bi) * math.sin(z) + z * math.cos(z)
        nxt = z - fz / d if d != 0.0 else 0.5 * (a + b)
        if not a < nxt < b:
            nxt = 0.5 * (a + b)
        if abs(nxt - z) <= 4.0 * _EPS * abs(nxt):
            return nxt
        z = nxt
    return z


def exact_temperature(p: dict, frac: float, *, max_terms: int = 400) -> float:
    """T(frac L, t_end) for rho c T_t = k T_xx + q on 0 < x < L, insulated
    at x = 0, convective to T_inf at x = L, uniform T0 at t = 0.

    T = T_s + sum_n c_n exp(-k t z_n^2 / (rho c L^2)) cos(z_n x / L), with
    T_s = T_inf + q L / h + q (L^2 - x^2) / (2 k), z_n tan z_n = h L / k,
    and c_n the projection of T0 - T_s = A + B x^2 on cos(z_n x / L),
    integrated in closed form. Terms are summed until the next decay factor
    underflows."""
    L, k, rc = p["L_m"], p["k_W_m_K"], p["rho_c_J_m3_K"]
    q, h, tinf = p["q_W_m3"], p["h_W_m2_K"], p["T_inf_K"]
    t0, t = p["T0_K"], p["t_end_s"]
    if not (L > 0 and k > 0 and rc > 0 and h > 0 and t > 0 and q >= 0):
        raise Refused("the inputs are inside the equations' domain",
                      f"L, k, rho c, h, t > 0 and q >= 0: {p}")
    x = frac * L
    bi = h * L / k
    fo = k * t / (rc * L * L)
    a = t0 - tinf - q * L / h - q * L * L / (2.0 * k)
    b = q / (2.0 * k)
    total = tinf + q * L / h + q * (L * L - x * x) / (2.0 * k)
    for n in range(1, max_terms + 1):
        z = _eigenvalue(n, bi)
        decay = math.exp(-fo * z * z)
        if decay == 0.0:
            return total
        lam = z / L
        s, c = math.sin(z), math.cos(z)
        i0 = s / lam
        i2 = L * L * s / lam + 2.0 * L * c / lam ** 2 - 2.0 * s / lam ** 3
        norm = 0.5 * L + math.sin(2.0 * z) / (4.0 * lam)
        total += (a * i0 + b * i2) / norm * decay * math.cos(lam * x)
    raise Refused("the series converges at these inputs",
                  f"{max_terms} terms did not reach underflow: outside what "
                  "this verifier rechecks")


def _admissible(p: dict) -> bool:
    """The physical domain the declared draws must fall in."""
    return all(p[k] > 0 for k in ("k_W_m_K", "rho_c_J_m3_K", "h_W_m2_K",
                                  "L_m", "T_inf_K", "T0_K")) \
        and p["q_W_m3"] >= 0


def _propagate(base: dict, spreads: dict, *, rel_step: Any, samples: Any,
               seed: Any) -> dict:
    """The declared spreads through the exact solution: central differences
    at ``base``, and the same seeded draws the producer declares, in the
    same order (each sample's parameters in sorted order)."""
    if not (isinstance(samples, int) and not isinstance(samples, bool)
            and 30 <= samples <= 20000 and isinstance(seed, int)
            and isinstance(rel_step, float) and 0.0 < rel_step <= 0.1
            and set(spreads) <= set(UNITS) - {"n_cells", "n_steps"}
            and all(_number(s) and s > 0 for s in spreads.values())):
        raise Refused("the propagation is one this verifier can repeat",
                      f"{samples!r} samples, seed {seed!r}, step "
                      f"{rel_step!r}, spreads {spreads}")
    var, slopes = 0.0, {}
    for name in sorted(spreads):
        p0 = float(base[name])
        step = rel_step * (abs(p0) if p0 != 0 else 1.0)
        up = exact_temperature({**base, name: p0 + step}, 0.5)
        dn = exact_temperature({**base, name: p0 - step}, 0.5)
        slopes[name] = (up - dn) / (2.0 * step)
        var += (slopes[name] * spreads[name]) ** 2
    rng = random.Random(seed)
    ys: list = []
    redrawn = 0
    while len(ys) < samples:
        p = dict(base)
        for name in sorted(spreads):
            p[name] = rng.gauss(float(base[name]), spreads[name])
        if not _admissible(p):
            redrawn += 1
            if redrawn > 10 * samples:
                raise Refused("the declared draws fall in the domain",
                              "almost every draw is outside it")
            continue
        ys.append(exact_temperature(p, 0.5))
    ys.sort()
    n = len(ys)
    mean = sum(ys) / n
    std = math.sqrt(sum((y - mean) ** 2 for y in ys) / (n - 1))

    def quantile(f):
        i = f * (n - 1)
        lo = int(math.floor(i))
        hi = min(lo + 1, n - 1)
        return ys[lo] + (ys[hi] - ys[lo]) * (i - lo)

    return {"std_linear": math.sqrt(var), "slopes": slopes,
            "mean": mean, "std": std,
            "p2_5": quantile(0.025), "p97_5": quantile(0.975),
            "redrawn": redrawn}


def _field(raw: bytes) -> tuple:
    """(x, T) from the model's field artifact: ``QTSL1``, a JSON header
    line, then x [m] and T [K] at the cell centres as little-endian
    float64."""
    if not raw.startswith(b"QTSL1\n"):
        raise Refused("the field artifact is in its stated format",
                      "no QTSL1 magic")
    end = raw.index(b"\n", 6)
    head = strict_json(raw[6:end], "the field header")
    n = head.get("n")
    if head.get("dtype") != "<f8" or head.get("columns") != ["x", "T"] or \
            head.get("units") != {"T": "K", "x": "m"} or \
            not isinstance(n, int) or n < 2 or len(raw) - end - 1 != 16 * n:
        raise Refused("the field artifact is in its stated format",
                      f"header {head}, {len(raw) - end - 1} bytes of data")
    body = raw[end + 1:]
    return (struct.unpack(f"<{n}d", body[:8 * n]),
            struct.unpack(f"<{n}d", body[8 * n:]))


# ------------------------------------------------ authentication, restated
#
# WHO WROTE EACH RECORD, checked from the RFC and the documents alone. The
# producer authenticates its history with agent_substrate.principals and
# agent_substrate.ed25519; nothing here imports either, and the separate
# process (tools/independent_verify.py, which may not import them) reads a
# governed history with this code instead. Each rule below restates the
# producer's, finding kind for finding kind, so the two can be held to the
# same histories and made to disagree when either changes.

#: RFC 8032 section 5.1: the field prime, the group order, the curve
#: constant d, and a square root of -1.
_ED_P = 2 ** 255 - 19
_ED_L = 2 ** 252 + 27742317777372353535851937790883648493
_ED_D = -121665 * pow(121666, _ED_P - 2, _ED_P) % _ED_P
_ED_I = pow(2, (_ED_P - 1) // 4, _ED_P)
#: what an attestation signs: the domain, then the event's hash in ASCII
ATTESTATION_DOMAIN = b"qta-agent/event-attestation/v1\x00"
KEY_SCHEMA_V1 = "qta-agent/key-registry/v1"
KEY_SCHEMA_V2 = "qta-agent/key-registry/v2"
_KEY_FIELDS_V1 = frozenset({"key_id", "principal", "scheme", "public"})
_KEY_FIELDS_V2 = _KEY_FIELDS_V1 | {
    "status", "valid_from_seq", "valid_until_seq", "revoked_at_seq",
    "revocation_reason", "compromised_from_seq", "replacement_key"}
_MAX_KEYS = 4096
_MAX_NAME = 256
_LOWER = re.compile(r"[0-9a-f]*")


def _ed_x(y: int, sign: int):
    """The x of the point with ``y``, or None: RFC 8032 5.1.3."""
    if y >= _ED_P:
        return None
    u, v = (y * y - 1) % _ED_P, (_ED_D * y * y + 1) % _ED_P
    x2 = u * pow(v, _ED_P - 2, _ED_P) % _ED_P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_ED_P + 3) // 8, _ED_P)
    if (x * x - x2) % _ED_P:
        x = x * _ED_I % _ED_P
    if (x * x - x2) % _ED_P:
        return None
    return _ED_P - x if (x & 1) != sign else x


def _ed_point(raw: bytes):
    """Extended coordinates of an encoded point, or None."""
    if len(raw) != 32:
        return None
    n = int.from_bytes(raw, "little")
    y, sign = n & ((1 << 255) - 1), n >> 255
    x = _ed_x(y, sign)
    return None if x is None else (x, y, 1, x * y % _ED_P)


def _ed_small(pt) -> bool:
    """[8]pt is the identity: one of the eight points of small order, which
    no secret stands behind."""
    x, y, z, _ = _ed_times(8, pt)
    return x % _ED_P == 0 and (y - z) % _ED_P == 0


def _ed_add(a, b):
    """RFC 8032 5.1.4, the unified addition in extended coordinates."""
    (x1, y1, z1, t1), (x2, y2, z2, t2) = a, b
    aa = (y1 - x1) * (y2 - x2) % _ED_P
    bb = (y1 + x1) * (y2 + x2) % _ED_P
    cc = 2 * _ED_D * t1 * t2 % _ED_P
    dd = 2 * z1 * z2 % _ED_P
    e, f, g, h = bb - aa, dd - cc, dd + cc, bb + aa
    return (e * f % _ED_P, g * h % _ED_P, f * g % _ED_P, e * h % _ED_P)


def _ed_times(k: int, pt):
    out = (0, 1, 1, 0)
    while k:
        if k & 1:
            out = _ed_add(out, pt)
        pt, k = _ed_add(pt, pt), k >> 1
    return out


#: the base point B: y = 4/5, x even
_ED_BY = 4 * pow(5, _ED_P - 2, _ED_P) % _ED_P
_ED_BX = _ed_x(_ED_BY, 0)
_ED_B = (_ED_BX, _ED_BY, 1, _ED_BX * _ED_BY % _ED_P)


def ed25519_verify(public: bytes, message: bytes, signature: bytes) -> bool:
    """RFC 8032 5.1.7, with the equation [S]B = R + [k]A that the RFC
    allows in place of the cofactored one; the producer checks the same
    equation, so the two cannot disagree on a small-order component. Both
    refuse a public key of small order, under which anyone can sign
    (AUD-026). Bytes an adversary wrote: anything malformed is False, never
    an exception."""
    if not (isinstance(public, (bytes, bytearray)) and len(public) == 32
            and isinstance(signature, (bytes, bytearray))
            and len(signature) == 64):
        return False
    a, r = _ed_point(bytes(public)), _ed_point(bytes(signature[:32]))
    s = int.from_bytes(signature[32:], "little")
    if a is None or r is None or s >= _ED_L or _ed_small(a):
        return False
    k = int.from_bytes(hashlib.sha512(
        bytes(signature[:32]) + bytes(public) + message).digest(),
        "little") % _ED_L
    lhs, rhs = _ed_times(s, _ED_B), _ed_add(r, _ed_times(k, a))
    return ((lhs[0] * rhs[2] - rhs[0] * lhs[2]) % _ED_P == 0
            and (lhs[1] * rhs[2] - rhs[1] * lhs[2]) % _ED_P == 0)


def _hex_of(value, length: int) -> bool:
    """Exactly ``length`` lowercase hex digits: the one encoding a signer
    writes, so one signature has one record."""
    return (isinstance(value, str) and len(value) == length
            and _LOWER.fullmatch(value) is not None)


def _seq_or_none(value, what: str):
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise Refused("every key's lifecycle is in log positions",
                      f"{what} is {value!r}")
    return value


def _key_name(value, what: str) -> str:
    if not isinstance(value, str) or not value or len(value) > _MAX_NAME:
        raise Refused("every key names itself and its principal",
                      f"{what} is {value!r}")
    return value


def derived_key_id(public: bytes, *, test: bool) -> str:
    """A key's id is derived from the key, never chosen."""
    kid = f"ed25519:{hashlib.sha256(public).hexdigest()[:32]}"
    return "test:" + kid if test else kid


def read_key_registry(doc, *, allow_test_keys: bool) -> dict:
    """``key_id -> key``, from a key-registry document (v1 or v2). Every
    rule the producer's registry keeps is restated; a document either
    reading would refuse is refused."""
    if not isinstance(doc, dict) or doc.get("schema") not in (
            KEY_SCHEMA_V1, KEY_SCHEMA_V2):
        shown = doc.get("schema") if isinstance(doc, dict) else doc
        raise Refused("the key registry is a key-registry document",
                      f"schema {shown!r}")
    v2 = doc["schema"] == KEY_SCHEMA_V2
    if v2 and (set(doc) != {"schema", "registry_version", "keys"}
               or not isinstance(doc.get("registry_version"), int)
               or isinstance(doc.get("registry_version"), bool)):
        raise Refused("the key registry's header is readable", sorted(doc))
    entries = doc.get("keys")
    if not isinstance(entries, list) or len(entries) > _MAX_KEYS:
        raise Refused("the key registry lists its keys", type(entries))
    keys: dict = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != (
                _KEY_FIELDS_V2 if v2 else _KEY_FIELDS_V1):
            raise Refused("every key entry has exactly its fields",
                          sorted(entry) if isinstance(entry, dict)
                          else entry)
        kid = _key_name(entry["key_id"], "key_id")
        if entry["scheme"] != "ed25519" or not _hex_of(entry["public"], 64):
            raise Refused("every key is an Ed25519 public key in lowercase "
                          "hex", kid)
        public = bytes.fromhex(entry["public"])
        point = _ed_point(public)
        if point is None:
            raise Refused("every key is the canonical encoding of a curve "
                          "point", kid)
        if _ed_small(point):
            raise Refused("no key is a point of small order, under which "
                          "anyone can sign (AUD-026)", kid)
        test = kid.startswith("test:")
        if kid != derived_key_id(public, test=test):
            raise Refused("every key id is derived from its key", kid)
        if test and not allow_test_keys:
            raise Refused("no TEST key is read where test keys are not "
                          "admitted", kid)
        if kid in keys:
            raise Refused("no key is registered twice", kid)
        key: dict[str, Any] = {
               "key_id": kid,
               "principal": _key_name(entry["principal"], "principal"),
               "public": public, "valid_from_seq": 0,
               "valid_until_seq": None, "revoked_at_seq": None,
               "revocation_reason": None, "compromised_from_seq": None,
               "replacement_key": None}
        if v2:
            key.update(
                valid_from_seq=_seq_or_none(entry["valid_from_seq"],
                                            "valid_from_seq") or 0,
                valid_until_seq=_seq_or_none(entry["valid_until_seq"],
                                             "valid_until_seq"),
                revoked_at_seq=_seq_or_none(entry["revoked_at_seq"],
                                            "revoked_at_seq"),
                revocation_reason=None if entry["revocation_reason"] is None
                else _key_name(entry["revocation_reason"],
                               "revocation_reason"),
                compromised_from_seq=_seq_or_none(
                    entry["compromised_from_seq"], "compromised_from_seq"),
                replacement_key=None if entry["replacement_key"] is None
                else _key_name(entry["replacement_key"], "replacement_key"))
            status = ("COMPROMISED"
                      if key["compromised_from_seq"] is not None else
                      "REVOKED" if key["revoked_at_seq"] is not None else
                      "ROTATED" if key["valid_until_seq"] is not None else
                      "ACTIVE")
            if entry["status"] != status:
                raise Refused("every key's status is what its lifecycle "
                              "says", f"{kid}: {entry['status']!r}, the "
                              f"lifecycle says {status}")
        if (key["valid_until_seq"] is not None
                and key["valid_until_seq"] < key["valid_from_seq"]):
            raise Refused("no key expires before it begins", kid)
        if (key["revoked_at_seq"] is None) != (
                key["revocation_reason"] is None):
            raise Refused("a revocation names both where and why", kid)
        keys[kid] = key
    for key in keys.values():
        nxt = keys.get(key["replacement_key"]) \
            if key["replacement_key"] is not None else None
        if key["replacement_key"] is not None and (
                nxt is None or nxt["principal"] != key["principal"]):
            raise Refused("a key's replacement is a key of the same "
                          "principal", key["key_id"])
    return keys


def key_refusal_at(key: dict, seq: int):
    """``(kind, detail)`` when ``key`` may not sign the event at ``seq``:
    the producer's lifecycle rule, in its order."""
    kid = key["key_id"]
    if key["compromised_from_seq"] is not None and \
            seq >= key["compromised_from_seq"]:
        return ("KEY_COMPROMISED", f"{kid!r} is declared compromised from "
                f"seq {key['compromised_from_seq']}")
    if key["revoked_at_seq"] is not None and seq >= key["revoked_at_seq"]:
        return ("KEY_REVOKED", f"{kid!r} was revoked at seq "
                f"{key['revoked_at_seq']} ({key['revocation_reason']})")
    if seq < key["valid_from_seq"]:
        return ("KEY_NOT_YET_VALID",
                f"{kid!r} speaks from seq {key['valid_from_seq']}")
    if key["valid_until_seq"] is not None and seq > key["valid_until_seq"]:
        return ("KEY_EXPIRED", f"{kid!r} spoke until seq "
                f"{key['valid_until_seq']}")
    return None


def read_attestation_file(raw: bytes) -> dict:
    """The attestation file: each line an attestation or an abort record.
    A last line with no newline is a prepare a crash tore, and is skipped,
    as the producer skips it. A line in any other shape is MALFORMED."""
    out: dict = {"by_hash": {}, "malformed": [], "aborted": set(),
                 "torn_tail": False}
    lines = raw.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    elif lines:
        out["torn_tail"] = True
        lines.pop()
    for n, line in enumerate(lines, 1):
        try:
            rec = strict_json(line, f"attestation line {n}")
        except Refused:
            out["malformed"].append(n)
            continue
        seq = rec.get("seq") if isinstance(rec, dict) else None
        good_seq = isinstance(seq, int) and not isinstance(seq, bool) \
            and seq >= 0
        if isinstance(rec, dict) and set(rec) == {"abort", "seq"} and \
                good_seq and _hex_of(rec["abort"], 64):
            out["aborted"].add(rec["abort"])
        elif (isinstance(rec, dict)
              and set(rec) == {"seq", "event_hash", "key_id", "sig"}
              and good_seq and _hex_of(rec["event_hash"], 64)
              and isinstance(rec["key_id"], str)
              and 0 < len(rec["key_id"]) <= _MAX_NAME
              and _hex_of(rec["sig"], 128)):
            out["by_hash"].setdefault(rec["event_hash"], []).append(rec)
        else:
            out["malformed"].append(n)
    return out


def _field_of(ev, name: str):
    return ev[name] if isinstance(ev, dict) else getattr(ev, name)


def authenticate_events(events, attested: dict, keys: dict, *,
                        complete: bool = True, require=None) -> dict:
    """Every event whose actor must authenticate (every actor when
    ``require`` is None) carries an attestation by a key the registry holds
    for that actor, valid at the event's position, whose signature verifies
    over the domain and the event's hash. ``findings`` are ``(seq, kind,
    detail)``, seq None for a finding about the file; ``refused`` the
    positions of the events that did not authenticate."""
    events = list(events)
    by_hash, aborted = attested["by_hash"], attested["aborted"]
    findings: list = [(None, "MALFORMED",
                       f"attestation line {n} is not an attestation")
                      for n in attested["malformed"]]
    committed = {_field_of(ev, "hash") for ev in events}
    findings += [(None, "ABORTED_COMMITTED",
                  f"an abort names committed event {h[:16]}...; no writer "
                  "aborts what it committed")
                 for h in sorted(aborted & committed)]
    principals = {k["principal"] for k in keys.values()}
    refused: set = set()
    seen: set = set()
    authenticated = 0
    for ev in events:
        seq, actor, h = (_field_of(ev, "seq"), _field_of(ev, "actor"),
                         _field_of(ev, "hash"))
        if require is not None and actor not in require:
            continue
        seen.add(h)
        atts = by_hash.get(h, [])
        if actor not in principals:
            findings.append((seq, "NO_KEY",
                             f"no key is registered for {actor!r}"))
            refused.add(seq)
            continue
        if not atts:
            findings.append((seq, "MISSING",
                             f"no attestation of this event by {actor!r}"))
            refused.add(seq)
            continue
        why: list = []
        for att in atts:
            key = keys.get(att["key_id"])
            if key is None:
                why.append(("UNKNOWN_KEY", f"{att['key_id']!r} is not a "
                            "registered key"))
            elif key["principal"] != actor:
                why.append(("WRONG_PRINCIPAL", f"signed by a key of "
                            f"{key['principal']!r}, and the event names "
                            f"{actor!r}"))
            elif key_refusal_at(key, seq) is not None:
                why.append(key_refusal_at(key, seq))
            elif att["seq"] != seq or not ed25519_verify(
                    key["public"], ATTESTATION_DOMAIN + h.encode("ascii"),
                    bytes.fromhex(att["sig"])):
                why.append(("BAD_SIGNATURE",
                            f"{key['key_id']!r} did not sign this event"))
            else:
                why = []
                break
        if why:
            findings += [(seq, k, d) for k, d in why]
            refused.add(seq)
        else:
            authenticated += 1
    head = _field_of(events[-1], "seq") if events else -1
    pending = {h for h, atts in by_hash.items()
               if h not in seen and h not in aborted
               and all(a["seq"] == head + 1 for a in atts)}
    if len(pending) > 1:
        pending = set()
    for h in sorted(set(by_hash) - seen - aborted - pending) \
            if complete else ():
        if require is None or any(
                keys.get(a["key_id"]) is not None
                and keys[a["key_id"]]["principal"] in require
                for a in by_hash[h]):
            findings.append((None, "DANGLING",
                             f"an attestation names event hash {h[:16]}..., "
                             "which is in no event of this history"))
    return {"findings": findings, "refused": refused,
            "authenticated": authenticated}


class _Held:
    """A document a reader holds and compares by its digest."""

    def __init__(self, doc):
        self._doc = json.loads(json.dumps(doc))

    def to_document(self):
        return json.loads(json.dumps(self._doc))


class _AuthenticationReport:
    def __init__(self, result: dict):
        self.findings = result["findings"]
        self.refused = result["refused"]
        self.authenticated = result["authenticated"]

    @property
    def ok(self) -> bool:
        return not self.findings

    def lines(self) -> list:
        return [f"seq {s}: {k}: {d}" if s is not None else f"{k}: {d}"
                for s, k, d in self.findings]


class RestatedAuthenticator:
    """What a reader of the event log is given to authenticate a history,
    built from this file's code alone: the attestation file's path and the
    key-registry document. Shaped as the log expects an authenticator to
    be -- called with the events, ``require``, and a ``registry`` whose
    document the log compares with what a GOVERNED history declares."""

    def __init__(self, attestations, registry_doc, *,
                 allow_test_keys: bool = False, require=None):
        self.require = None if require is None else frozenset(require)
        self.attestations_path = Path(attestations)
        self.keys = read_key_registry(registry_doc,
                                      allow_test_keys=allow_test_keys)
        self.registry = _Held(registry_doc)

    def __call__(self, events, *, complete: bool = True):
        try:
            raw = self.attestations_path.read_bytes()
        except FileNotFoundError:
            raw = b""
        return _AuthenticationReport(authenticate_events(
            events, read_attestation_file(raw), self.keys,
            complete=complete, require=self.require))


def held_document(doc):
    """A role registry, or any other document a reader is given to compare
    by digest and read as a document: nothing is imported to hold it."""
    return _Held(doc)


# ------------------------------------------------------------ the levels

def _level_integrity(ctx, check):
    root = ctx["root"]
    present = _walk(root)
    if SUMS not in present:
        raise Refused("the package has a SHA256SUMS", "it has none")
    sums = _read(root, SUMS)
    listed = _parse_sums(sums)
    ctx["package_digest"] = sha(sums)
    missing = sorted(set(listed) - set(present))
    extra = sorted(set(present) - set(listed) - {SUMS})
    check("every listed file is present", not missing, f"missing {missing}")
    check("every file present is listed", not extra, f"unlisted {extra}")
    for rel in (RECORD, LOG, README, *ROOT_FILES):
        check(f"{rel} is in the package", rel in listed and rel in present,
              "it is not")
    for rel in sorted(listed):
        check(f"{rel} is a file the package's layout has",
              rel in (RECORD, README, LOG) or (
                  rel.startswith(EVIDENCE) and "/" not in rel[len(EVIDENCE):])
              or rel in ROOT_FILES,
              "the layout is the record, the guide, the history, its "
              "attestations, the two registries and evidence/<sha256>")
    for rel in sorted(set(listed) & set(present)):
        data = _read(root, rel)
        d = sha(data)
        check(f"{rel} is the bytes SHA256SUMS lists", d == listed[rel],
              f"sha256 {d}, listed {listed[rel]}")
        if rel.startswith(EVIDENCE):
            check(f"{rel} is named by its own digest",
                  rel == EVIDENCE + d, f"its sha256 is {d}")
        ctx["files"][rel] = data


def _q(o: dict) -> dict:
    return o.get("quantity") or {}


def _number(v) -> bool:
    """A number a float holds, and holds finitely: a JSON integer too
    large for a float parses to an int ``math.isfinite`` cannot convert,
    and is refused here rather than raised."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:
        return False


def _agreement(ver: dict, bundle: dict) -> tuple:
    """The check's own value and error for each output it compared, as its
    report states them: ``({name: (value, error)}, problems)``.

    A report that states no agreement (one decided under admission/1) gives
    ``{}`` and no problem; whether its admission asked for one is the
    decision level's question. A stated agreement is read strictly: a list
    of ``[name, quantity]`` pairs, each name once, each an OK output of the
    bundle, each value and error a finite number (the error not negative)
    in that output's unit -- and T_at_half among them, since the verdict is
    about it. Anything else is a problem, never a smaller claim."""
    if "agreement" not in ver:
        return {}, []
    agree = ver["agreement"]
    if not isinstance(agree, list):
        return {}, [f"the agreement is {agree!r}"]
    outs = {o.get("name"): _q(o) for o in bundle.get("outputs") or ()
            if isinstance(o, dict) and o.get("status") == "OK"}
    found: dict = {}
    problems = []
    for entry in agree:
        if not (isinstance(entry, list) and len(entry) == 2
                and isinstance(entry[0], str)
                and isinstance(entry[1], dict)):
            problems.append(f"an entry {entry!r} is not [name, quantity]")
            continue
        name, q = entry
        v, r = q.get("value"), q.get("resolution")
        if name in found:
            problems.append(f"{name} is stated twice")
        elif name not in outs:
            problems.append(f"{name} is not an OK output of the bundle")
        elif not (_number(v) and _number(r) and r >= 0):
            problems.append(f"{name}: value {v!r}, error {r!r}")
        elif q.get("unit") != outs[name].get("unit"):
            problems.append(f"{name} is in {q.get('unit')!r}, the output "
                            f"in {outs[name].get('unit')!r}")
        else:
            found[name] = (v, r)
    if "T_at_half" not in found and not problems:
        problems.append("T_at_half is not among the outputs compared")
    return found, problems


def _parts_apart(stated: dict, told: dict) -> list:
    """Each part of ``stated`` that is not as ``told``, with the parts either
    has and the other has not: ``(part, the one's, the other's)``."""
    return [(k, stated.get(k), told.get(k)) for k in sorted({*stated, *told})
            if k not in stated or k not in told
            or canonical(stated[k]) != canonical(told[k])]


def _sans(doc, *keys):
    """``doc`` without ``keys``, when it is something that has any."""
    return {k: v for k, v in doc.items() if k not in keys} \
        if isinstance(doc, dict) else doc


def _wordless(doc: dict, *words) -> dict:
    """``doc`` without its ``words``: parts it has, each of them text or a
    list of texts, that this verifier reads for nothing. One that is not
    there, or that is no text, stays and is named."""
    def text(v) -> bool:
        return isinstance(v, str) or isinstance(v, list) and all(
            isinstance(x, str) for x in v)
    odd = [w for w in words if w not in doc or not text(doc[w])]
    return {**_sans(doc, *words), **({"no text": odd} if odd else {})}


def _quantity(value, unit, resolution=None, kind="NOT_STATED", digits=None,
              *, exact=False) -> dict:
    """A quantity as this verifier writes one, without the words that say
    where its resolution is from. Whether it is a zero follows from the
    rest, and nobody has assessed its uncertainty."""
    zero = ("EXACT_ZERO" if value == 0 else "RESOLVED") if exact else \
        "RESOLUTION_NOT_STATED" if resolution is None else \
        "BELOW_RESOLUTION" if abs(value) <= resolution else "RESOLVED"
    return {"value": value, "unit": unit, "resolution": resolution,
            "resolution_class": kind, "reporting_digits": digits,
            "exact": exact, "zero_state": zero,
            "uncertainty_class": "NOT_ASSESSED"}


def _bundle_told(bundle: dict, ident: dict) -> tuple:
    """The bundle without its words, as it states it, and as this verifier
    writes one around the names, numbers and digests that it holds the
    bundle to elsewhere."""
    def plain(q):
        return _wordless(q, "resolution_basis")
    stated = {
        **_wordless(bundle, "warnings"),
        "convergence": _wordless(bundle["convergence"], "method",
                                 "estimate"),
        "solver_config": _wordless(bundle["solver_config"], "tridiagonal"),
        "provenance": _wordless(bundle["provenance"], "solver"),
        "artifacts": [_wordless(a, "description")
                      for a in bundle["artifacts"]],
        "outputs": [{**o, "quantity": plain(o["quantity"])}
                    for o in bundle["outputs"]],
        "invariants": [{**_wordless(x, "criterion", "derivation"),
                        "measured": plain(x["measured"]),
                        "threshold": plain(x["threshold"])}
                       for x in bundle["invariants"]]}

    def output(o):
        q, name = o["quantity"], o["name"]
        return {"name": name, "status": "OK", "reason": "",
                "quantity": _quantity(
                    q["value"], q["unit"], q["resolution"],
                    *(("DISCRETIZATION_ESTIMATE", 10) if name in SAMPLES
                      else ("ACCUMULATED_BOUND",
                            6 if ENERGIES[name] == "1" else 10)))}

    def held(x):
        exact = x["invariant_id"] == "finite"
        return {"invariant_id": x["invariant_id"], "holds": True, **{
            k: _quantity(x[k]["value"], x[k]["unit"], exact=exact)
            for k in ("measured", "threshold")}}
    params, (art,) = bundle["parameters"], bundle["artifacts"]
    return stated, {
        **{k: bundle[k] for k in (
            "model_id", "model_version", "implementation_digest",
            "parameters", "parameter_digest", "environment_digest")},
        "schema_version": 1, "observation_kind": "SIMULATION_RESULT",
        "seeds": [], "solver_config": {},
        "convergence": {k: params[k] for k in ("n_cells", "n_steps")},
        "provenance": {"environment": bundle["provenance"]["environment"],
                       "run_identity": ident},
        "artifacts": [{"name": "temperature_field",
                       "media_type": "application/octet-stream",
                       "digest": art["digest"],
                       "size_bytes": art["size_bytes"]}],
        "outputs": [output(o) for o in bundle["outputs"]],
        "invariants": [held(x) for x in bundle["invariants"]]}


def _report_told(ver: dict) -> tuple:
    """The check's report without its words, as :func:`_bundle_told` has the
    bundle."""
    def plain(q):
        return _wordless(q, "resolution_basis")
    stated = {**_wordless(ver, "criterion", "criterion_derivation",
                          "limitations", "shared_components"),
              "measured": plain(ver["measured"]),
              "threshold": plain(ver["threshold"])}
    told = {**CHECK, "status": "PASS",
            "establishes": "INDEPENDENT_NUMERICAL_AGREEMENT",
            **{k: ver[k] for k in (
                "subject_model", "subject_digest", "verifier_id",
                "producer_implementation_digest")},
            "verifier_implementation_digest": next(iter(_HEX.findall(
                str(ver["verifier_implementation_digest"]))), None),
            "measured": _quantity(ver["measured"]["value"], "1", 1e-6,
                                  "SINGLE_EVALUATION", 6),
            "threshold": _quantity(ver["threshold"]["value"], "1",
                                   exact=True)}
    if "agreement" in ver:
        stated["agreement"] = [[n, plain(q)] for n, q in ver["agreement"]]
        told["agreement"] = [[n, _quantity(
            q["value"], "K", q["resolution"], "DISCRETIZATION_ESTIMATE")]
            for n, q in ver["agreement"]]
    return stated, told


def _observed(th: dict, agreed) -> dict:
    """What an observation of the bundle's T_at_half may say: its value and
    unit, and the producer's resolution widened to what the check's
    agreement supports, ``max(r_producer, |v_producer - v_check| +
    r_check)`` -- the producer's own resolution when no agreement is
    stated (AUD-025)."""
    v, r = th.get("value"), th.get("resolution")
    if agreed is not None and _number(v) and _number(r):
        r = max(r, abs(v - agreed[0]) + agreed[1])
    return {"value": v, "unit": th.get("unit"), "resolution": r}


def _level_consistency(ctx, check):
    files = ctx["files"]
    rec = strict_json(files[RECORD], RECORD)
    if not isinstance(rec, dict):
        raise Refused("the record is an object", type(rec).__name__)
    ctx["record"] = rec
    name = rec.get("package_id")
    if not isinstance(name, str) or not _PACKAGE_ID.fullmatch(name):
        raise Refused("the record names its package", f"{name!r}")
    check("the record has exactly the record's fields",
          set(rec) == RECORD_KEYS,
          f"extra {sorted(set(rec) - RECORD_KEYS)}, missing "
          f"{sorted(RECORD_KEYS - set(rec))}")
    check("the record is a scientific assurance record",
          rec.get("schema") == RECORD_SCHEMA, f"schema {rec.get('schema')!r}")
    check("the record was made for this verifier's version",
          (rec.get("verifier") or {}).get("version") == VERSION,
          f"version {(rec.get('verifier') or {}).get('version')!r}")
    stmt = rec.get("mathematical_statement") or {}
    check("the record asks about the problem this verifier rechecks",
          stmt.get("problem") == PROBLEM, f"problem {stmt.get('problem')!r}")

    ev = rec.get("evidence") or {}
    check("the record names each kind of evidence once",
          set(ev) == EVIDENCE_ROLES,
          f"extra {sorted(set(ev) - EVIDENCE_ROLES)}, missing "
          f"{sorted(EVIDENCE_ROLES - set(ev))}")
    held = {r[len(EVIDENCE):] for r in files if r.startswith(EVIDENCE)}
    named = {d for d in ev.values() if isinstance(d, str)}
    check("every evidence file is one the record names, and each it names "
          "is here", held == named,
          f"unnamed {sorted(held - named)}, absent {sorted(named - held)}")
    check("each kind of evidence is its own file", len(named) == len(ev),
          "two kinds name one file")
    if not EVIDENCE_ROLES <= set(ev) or not named <= held:
        raise Refused("the evidence can be read", "it is not all here")

    def load(role):
        return strict_json(files[EVIDENCE + ev[role]], role)

    bundle, ident, ver = (load("result_bundle"), load("run_identity"),
                          load("verification_report"))
    budget, pv, ps = (load("error_budget"), load("decision_proof_verified"),
                      load("decision_proof_supported"))
    xs, ts = _field(files[EVIDENCE + ev["temperature_field"]])
    ctx.update(bundle=bundle, verification=ver, budget=budget,
               proof_verified=pv, proof_supported=ps, field=(xs, ts),
               evidence=ev)

    model = rec.get("model") or {}
    for k in ("model_id", "model_version", "implementation_digest"):
        check(f"the bundle's {k} is the record's",
              bundle.get(k) == model.get(k),
              f"{bundle.get(k)!r}, record {model.get(k)!r}")
    params = bundle.get("parameters") or {}
    inputs = rec.get("inputs") or {}
    check("the record's inputs are the bundle's parameters",
          {k: (v or {}).get("value") for k, v in inputs.items()} == params,
          f"record {inputs}, bundle {params}")
    units = {k: (v or {}).get("unit") for k, v in inputs.items()}
    check("every input is in the unit the equations are written in",
          units == UNITS, f"record units {units}")
    check("the bundle's parameter digest is its parameters'",
          bundle.get("parameter_digest") == sha(canonical(params)),
          "it is not")
    check("the bundle is a simulation result, not a measurement",
          bundle.get("observation_kind") == "SIMULATION_RESULT",
          f"{bundle.get('observation_kind')!r}")
    outs = {o.get("name"): o for o in bundle.get("outputs") or ()}
    th = outs.get("T_at_half") or {}
    stated = (rec.get("results") or {}).get("T_at_half") or {}
    check("the record's T_at_half is the bundle's",
          th.get("status") == "OK" and all(
              _q(th).get(k) == stated.get(k)
              for k in ("value", "unit", "resolution", "resolution_basis")),
          f"bundle {_q(th)}, record {stated}")
    names = [o.get("name") for o in bundle.get("outputs") or ()]
    check("the bundle reports each output this verifier knows, once, and no "
          "other", sorted(names) == sorted({**SAMPLES, **ENERGIES})
          and all(o.get("status") == "OK" and not o.get("reason")
                  for o in outs.values()), f"{names}")
    grid = bundle.get("convergence") or {}
    check("the bundle was computed on the grid its parameters name, and drew "
          "nothing at random",
          [grid.get("n_cells"), grid.get("n_steps"), bundle.get("seeds"),
           bundle.get("schema_version")] ==
          [params.get("n_cells"), params.get("n_steps"), [], 1],
          f"{grid}, seeds {bundle.get('seeds')}")
    arts = bundle.get("artifacts") or []
    check("the bundle's one artifact is the field the record names",
          len(arts) == 1 and arts[0].get("digest") == ev["temperature_field"]
          and arts[0].get("size_bytes") ==
          len(files[EVIDENCE + ev["temperature_field"]]),
          f"artifacts {arts}")
    for k in ("model_id", "model_version", "implementation_digest",
              "parameter_digest", "environment_digest"):
        check(f"the run identity's {k} is the bundle's",
              ident.get(k) == bundle.get(k), f"{ident.get(k)!r}")
    origin = bundle.get("provenance") or {}
    env = origin.get("environment") or {}
    check("the bundle's environment is the one its digest names",
          bundle.get("environment_digest") == sha(canonical(env)),
          "it is another")
    check("the run identity is the bundle's, of a run that rested on no "
          "other",
          ident == origin.get("run_identity") == {
              **{k: bundle.get(k) for k in (
                  "model_id", "model_version", "implementation_digest",
                  "parameter_digest", "environment_digest", "seeds")},
              "backend_status": env.get("backend_status"),
              "upstream_evidence": [], "workflow_revision": ""},
          f"{ident}")
    tool = rec.get("toolchain") or {}
    check("the record's toolchain is what the bundle states",
          tool.get("environment_digest") == bundle.get("environment_digest")
          and tool.get("python") == env.get("python")
          and tool.get("distributions") == env.get("distributions")
          and tool.get("stated_by") == "producer",
          f"record {tool}")

    check("the check's subject is this bundle",
          ver.get("subject_digest") == sha(canonical(bundle)),
          f"subject {ver.get('subject_digest')}, bundle "
          f"{sha(canonical(bundle))}")
    check("the check names the bundle's producer, and is not its code",
          ver.get("producer_implementation_digest") ==
          bundle.get("implementation_digest") and
          ver.get("verifier_implementation_digest") not in
          (None, bundle.get("implementation_digest")),
          f"producer {ver.get('producer_implementation_digest')}, verifier "
          f"{ver.get('verifier_implementation_digest')}")
    check("the check is the one this verifier knows, of this model",
          not _parts_apart({k: ver.get(k) for k in CHECK}, CHECK)
          and ver.get("subject_model") ==
          f"{bundle.get('model_id')}@{bundle.get('model_version')}",
          f"{ {k: ver.get(k) for k in CHECK} } of "
          f"{ver.get('subject_model')!r}")
    mv = (ver.get("measured") or {}).get("value")
    tv = (ver.get("threshold") or {}).get("value")
    check("the check passed on what it measured",
          ver.get("status") == "PASS" and isinstance(mv, (int, float))
          and isinstance(tv, (int, float)) and mv <= tv,
          f"status {ver.get('status')!r}, measured {mv!r}, threshold {tv!r}")
    check("the check establishes numerical agreement and no more",
          ver.get("establishes") == "INDEPENDENT_NUMERICAL_AGREEMENT",
          f"{ver.get('establishes')!r}")
    agreed, unread = _agreement(ver, bundle)
    ctx["agreement"] = agreed
    check("the check states its agreement, if it states one, as its own "
          "value and error for outputs it compared, T_at_half among them",
          not unread, "; ".join(unread))
    claimed = {str(x.get("uncertainty_class")) for x in (
        *map(_q, outs.values()), ver.get("measured") or {},
        ver.get("threshold") or {},
        *(x for _, x in ver.get("agreement") or ()),
        *(x.get(k) or {} for x in bundle.get("invariants") or ()
          for k in ("measured", "threshold")))}
    check("no quantity claims an uncertainty that somebody assessed",
          claimed == {"NOT_ASSESSED"}, f"{sorted(claimed)}")
    checks = rec.get("independent_checks") or []
    first = checks[0] if checks else {}
    check("the record's check is the one in the evidence",
          first.get("evidence") == "verification_report"
          and first.get("check_id") == ver.get("check_id")
          and first.get("status") == ver.get("status"),
          f"record {first}, evidence {ver.get('check_id')!r}")

    b = budget.get("budget") or {}
    check("the budget is the slab's, at the bundle's point",
          budget.get("schema") == "slab-error-budget/1"
          and budget.get("point") == params, f"point {budget.get('point')}")
    check("the budget is of this model's implementation",
          (budget.get("model") or {}).get("implementation_digest") ==
          bundle.get("implementation_digest"),
          f"{(budget.get('model') or {}).get('implementation_digest')!r}")
    check("the budget is of the bundle's T_at_half",
          b.get("output") == "T_at_half" and b.get("unit") == "K"
          and b.get("value") == _q(th).get("value"),
          f"{b.get('output')!r} = {b.get('value')!r} {b.get('unit')!r}")
    eb = rec.get("error_budget") or {}
    check("the record states the budget's total and statement",
          eb.get("evidence") == "error_budget"
          and eb.get("total_half_width") == (b.get("total") or {}).get(
              "half_width") and eb.get("statement") == b.get("statement"),
          f"record {eb}")
    check("the budget and the package authorize nothing",
          budget.get("authority") == b.get("authority") ==
          rec.get("authority") == "NON_AUTHORITATIVE",
          f"{budget.get('authority')!r}, {rec.get('authority')!r}")

    est = rec.get("establishment") or {}
    check("the record says something of every kind of establishment",
          set(est) == set(CARRIED + NOT_CARRIED), f"kinds {sorted(est)}")
    over = [k for k in NOT_CARRIED
            if not str(est.get(k, "")).startswith(UNCLAIMED)]
    check("the record claims no establishment the package cannot carry",
          not over, f"claimed {over}: nothing here could check them")
    check("the record claims no formal proof",
          (rec.get("formal") or {}).get("status") in UNCLAIMED,
          f"{rec.get('formal')}")
    key_doc = strict_json(files[KEY_REGISTRY], KEY_REGISTRY)
    role_doc = strict_json(files[ROLE_REGISTRY], ROLE_REGISTRY)
    ctx.update(key_doc=key_doc, role_doc=role_doc)
    roots = (rec.get("authorization") or {}).get("roots")
    check("the record states the history's roots: GOVERNED, its "
          "requirement, the attestations, and each registry's file and the "
          "digest of its document",
          roots == {"profile": GOVERNED,
                    "requirement": GOVERNED_REQUIREMENT,
                    "attestations": ATTESTATIONS,
                    "key_registry": {"file": KEY_REGISTRY,
                                     "sha256": sha(canonical(key_doc))},
                    "role_registry": {"file": ROLE_REGISTRY,
                                      "sha256": sha(canonical(role_doc))}},
          f"record {roots}")
    gaps = {g.get("id") for g in rec.get("not_established") or ()
            if isinstance(g, dict)}
    hidden = [i for i, _ in NOT_ESTABLISHED if i not in gaps]
    check("the record names every gap this verifier knows of", not hidden,
          f"not named: {hidden}")
    told = {
        **said(name),
        "model": {**{k: bundle.get(k) for k in (
            "model_id", "model_version", "implementation_digest")},
            "method": grid.get("method")},
        "inputs": {k: {"value": v, "unit": UNITS.get(k)}
                   for k, v in params.items()},
        "toolchain": {
            "stated_by": "producer",
            "environment_digest": bundle.get("environment_digest"),
            **{k: env.get(k) for k in ("python", "implementation", "machine",
                                       "distributions")}},
        "results": {"T_at_half": {k: _q(th).get(k) for k in (
            "value", "unit", "resolution", "resolution_basis")}},
        "error_budget": {
            "evidence": "error_budget", "statement": b.get("statement"),
            "total_half_width": (b.get("total") or {}).get("half_width")},
        "independent_checks": [
            {"evidence": "verification_report", "run_by": CHECK_RUN_BY,
             **{k: ver.get(k) for k in ("check_id", "status", "independence",
                                        "establishes")}}, *OTHER_CHECKS]}
    odd = [f"{what}: {k}: {x}, not {y}" for what, pair in (
        ("bundle", _bundle_told(bundle, ident)),
        ("report", _report_told(ver))) for k, x, y in _parts_apart(*pair)]
    check("the bundle and its check's report have the parts this verifier "
          "knows, each quantity whole, and what it does not read is text",
          not odd, "; ".join(odd[:2]))
    apart = _parts_apart({k: rec.get(k) for k in told}, told)
    check("all else the record says is what its evidence says, or this "
          "verifier in words", not apart,
          "; ".join(f"{k}: {x}, not {y}" for k, x, y in apart[:2]))
    check("the guide is this verifier's, word for word",
          files[README] == guide(name), "it says something else")


def _nests_deeper(value, bound: int) -> bool:
    """Whether ``value`` nests more than ``bound`` lists and objects deep,
    itself counted; walked with a stack and no recursion."""
    stack = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        inside: Iterable
        if isinstance(item, dict):
            inside = item.values()
        elif isinstance(item, list):
            inside = item
        else:
            continue
        if depth > bound:
            return True
        stack.extend((x, depth + 1) for x in inside)
    return False


def _parse_log(raw: bytes) -> list:
    """The records of the log, each its canonical bytes and one newline,
    every field present and typed, its hash its body's digest, each linked
    to the one before from a genesis."""
    if not raw.endswith(b"\n"):
        raise Refused("the log ends with a newline", "its last line is torn")
    events = []
    prev = "0" * 64
    for n, line in enumerate(raw[:-1].split(b"\n")):
        where = f"log line {n + 1}"
        if len(line) > MAX_LINE_BYTES:
            raise Refused("every log line is within the bound", where)
        rec = strict_json(line, where)
        if not isinstance(rec, dict) or set(rec) != set(_EVENT_FIELDS) | {
                "hash"}:
            shown = sorted(rec) if isinstance(rec, dict) else rec
            raise Refused("every log record has exactly the event's fields",
                          f"{where}: {shown!r}")
        seq = rec["seq"]
        typed = (isinstance(seq, int) and not isinstance(seq, bool)
                 and isinstance(rec["payload"], dict)
                 and all(isinstance(rec[f], str) for f in (
                     "event_id", "actor", "action", "target", "prev_hash",
                     "hash"))
                 and isinstance(rec["wall_time"], (int, float))
                 and not isinstance(rec["wall_time"], bool)
                 and rec["canonical_form_version"] == 1
                 and not isinstance(rec["canonical_form_version"], bool))
        if not typed:
            raise Refused("every log record's fields have their types",
                          where)
        if _nests_deeper(rec, MAX_NESTING):
            raise Refused("every log record nests within the bound",
                          f"{where}: deeper than {MAX_NESTING} levels")
        if canonical(rec) != line:
            raise Refused("every log line is its record's canonical bytes",
                          f"{where}: the hash covers the parsed record, so "
                          "other bytes may say what no check read")
        body = {f: rec[f] for f in _EVENT_FIELDS}
        if rec["seq"] != n:
            raise Refused("the log's positions run from 0 without a gap",
                          f"{where} is seq {rec['seq']}")
        if rec["prev_hash"] != prev:
            raise Refused("every record links to the one before it",
                          f"seq {n}: prev_hash {rec['prev_hash'][:16]}, the "
                          f"record before is {prev[:16]}")
        if sha(canonical(body)) != rec["hash"] or not _HEX.fullmatch(
                rec["hash"]):
            raise Refused("every record's hash is its body's digest",
                          f"seq {n}")
        prev = rec["hash"]
        events.append(rec)
    return events


def _level_history(ctx, check):
    events = _parse_log(ctx["files"][LOG])
    ctx["events"] = events
    hist = ctx["record"].get("history") or {}
    head = hist.get("head") or {}
    check("the history ends at the head the record states",
          head == {"seq": events[-1]["seq"], "hash": events[-1]["hash"]},
          f"record {head}, log ends at seq {events[-1]['seq']} "
          f"{events[-1]['hash']}")
    check("the record counts the history's records",
          hist.get("events") == len(events) and hist.get("log") == LOG,
          f"record {hist.get('events')!r} at {hist.get('log')!r}, log "
          f"{len(events)}")


# --------------------------------------------- authority, restated

#: The role registry's document and its rules, restated from the producer's
#: (agent_substrate.roles): who holds which role, over what, from and to
#: which positions. A grant names an identity the key registry holds.
ROLE_SCHEMA = "harness/role-registry/v1"
_ROLE_HEADER = frozenset({"schema", "registry_version", "key_registry",
                          "grants"})
_GRANT_FIELDS = frozenset({"grant_id", "principal", "role", "scope",
                           "valid_from_seq", "valid_until_seq",
                           "revoked_at_seq", "revocation_reason",
                           "may_delegate"})
_ROLES = ("PROPOSER", "EXECUTOR", "VERIFIER", "PROMOTER", "POLICY_OWNER",
          "SECRET_ISSUER", "EGRESS_ISSUER", "HUMAN_APPROVER",
          "RELEASE_AUTHORITY")
_DELEGABLE = ("PROPOSER", "EXECUTOR", "VERIFIER", "PROMOTER")
_NAMESPACES = ("kind", "tool", "budget", "objective", "policy", "secret",
               "egress", "approval", "release")
_MAX_GRANTS = 4096
_MAX_SCOPE = 256
#: The registry roles that may stand behind each role a transition of the
#: authority state machine claims; SYSTEM is held by a VERIFIER or PROMOTER.
_RECORD_ROLES = {"PROPOSER": ("PROPOSER",), "VERIFIER": ("VERIFIER",),
                 "PROMOTER": ("PROMOTER",),
                 "SYSTEM": ("VERIFIER", "PROMOTER")}
#: The registry role behind each party to a governed task; the scheduler's
#: moves are not acts the registry governs.
_TASK_ROLES = {"SUBMITTER": "PROPOSER", "WORKER": "EXECUTOR",
               "VERIFIER": "VERIFIER"}
#: The moves a record's lifecycle has: the role each is made in, whether the
#: record's proposer may make it, and the evidence it is decided on, which it
#: must carry: the producer's, restated (AUD-308).
_RECORD_MOVES: dict = {
    ("PROPOSED", "UNDER_REVIEW"): ("VERIFIER", False, ()),
    ("PROPOSED", "REJECTED"): ("VERIFIER", False, ("rejection_reason",)),
    ("UNDER_REVIEW", "VERIFIED"): ("VERIFIER", False,
                                   ("verification_report",)),
    ("UNDER_REVIEW", "REJECTED"): ("VERIFIER", False, ("rejection_reason",)),
    ("VERIFIED", "PROMOTED"): ("PROMOTER", False, ("policy_id",)),
    ("VERIFIED", "STALE"): ("SYSTEM", True, ("invalidated_by",)),
    ("PROMOTED", "STALE"): ("SYSTEM", True, ("invalidated_by",)),
    ("PROMOTED", "SUPERSEDED"): ("PROMOTER", True, ("superseded_by",)),
    ("PROMOTED", "REVOKED"): ("PROMOTER", True, ("revocation_reason",)),
    ("VERIFIED", "REVOKED"): ("PROMOTER", True, ("revocation_reason",)),
    ("STALE", "UNDER_REVIEW"): ("VERIFIER", False, ()),
    ("STALE", "SUPERSEDED"): ("PROMOTER", True, ("superseded_by",)),
    ("STALE", "REVOKED"): ("PROMOTER", True, ("revocation_reason",)),
    ("SUPERSEDED", "REVOKED"): ("PROMOTER", True, ("revocation_reason",)),
}
#: What may be said of a hypothesis after each thing said of it, from OPEN:
#: the research ledger's moves, restated (AUD-313). After one that is not
#: here, nothing may. The ledger also takes the same verdict again, once an
#: observation under it has lapsed. When one lapses is not restated here, so
#: a verdict given twice is refused, and not read as a renewal.
_VERDICT_MOVES: dict = {
    "OPEN": ("INCONCLUSIVE", "REFUTED", "RETRACTED", "STALE", "SUPERSEDED",
             "SUPPORTED"),
    "INCONCLUSIVE": ("REFUTED", "RETRACTED", "STALE", "SUPERSEDED",
                     "SUPPORTED"),
    "SUPPORTED": ("INCONCLUSIVE", "RETRACTED", "STALE", "SUPERSEDED"),
    "REFUTED": ("INCONCLUSIVE", "RETRACTED", "STALE", "SUPERSEDED"),
}
#: The research records that are named out of one list of ids.
_NAMED = ("research.objective", "research.hypothesis",
          "research.observation")
#: The moves a governed task's lifecycle has, and the roles each is made in:
#: the producer's, restated (AUD-313).
_TASK_MOVES: dict = {
    ("CREATED", "VALIDATED"): ("SCHEDULER", "SUBMITTER"),
    ("CREATED", "REJECTED"): ("SCHEDULER", "SUBMITTER"),
    ("CREATED", "CANCELLED"): ("SCHEDULER", "SUBMITTER", "SYSTEM"),
    ("VALIDATED", "QUEUED"): ("SCHEDULER",),
    ("VALIDATED", "CANCELLED"): ("SCHEDULER", "SUBMITTER", "SYSTEM"),
    ("QUEUED", "LEASED"): ("SCHEDULER", "WORKER"),
    ("QUEUED", "CANCELLED"): ("SCHEDULER", "SUBMITTER", "SYSTEM"),
    ("LEASED", "EXECUTING"): ("WORKER",),
    ("LEASED", "CANCELLED"): ("SCHEDULER", "SUBMITTER", "SYSTEM"),
    ("LEASED", "QUEUED"): ("SCHEDULER", "SYSTEM"),
    ("EXECUTING", "COMPLETED"): ("WORKER",),
    ("EXECUTING", "FAILED"): ("WORKER",),
    ("EXECUTING", "TIMED_OUT"): ("SYSTEM", "WORKER"),
    ("EXECUTING", "CANCELLED"): ("SCHEDULER", "SUBMITTER", "SYSTEM"),
    ("EXECUTING", "QUEUED"): ("SCHEDULER", "SYSTEM"),
    ("COMPLETED", "VERIFIED"): ("VERIFIER",),
    ("COMPLETED", "REJECTED"): ("VERIFIER",),
    ("FAILED", "QUEUED"): ("SCHEDULER",),
    ("TIMED_OUT", "QUEUED"): ("SCHEDULER",),
    ("VERIFIED", "INVALIDATED"): ("SYSTEM",),
}
#: Who records what a governed tool produced, and only while its task
#: executes; the tool that runs this package's model, and the one that
#: checks a result: what the producer's admission asks of the tasks behind a
#: verification, restated (AUD-313).
_CAPTURER = "system"
_RUN_TOOL = "model.thermal.slab_transient.run"
_CHECK_TOOL = "model.independent_check"
#: Acts the registry governs whose rules this verifier does not restate. A
#: history holding one is refused rather than read as authorized.
UNREAD_GOVERNED_ACTS = ("role.delegate", "role.revoke", "secret.grant",
                        "secret.provision", "network.grant",
                        "policy.withdraw", "record.depend")
#: the name under which whoever starts a history admits its first person
_BOOTSTRAP = "out-of-band-bootstrap"


def _seq_ok(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) \
        and value >= 0


def _scope_entry(value) -> bool:
    if value == "*":
        return True
    ns, sep, rest = value.partition(":") if isinstance(value, str) and \
        0 < len(value) <= _MAX_NAME else ("", "", "")
    return bool(sep) and ns in _NAMESPACES and bool(rest)


def read_role_registry(doc, *, principals, key_digest: str) -> list:
    """The grants of a role-registry document, each typed and checked as
    the producer's registry checks it; every grant names a principal the
    key registry holds, and a document bound to another key registry is
    refused."""
    if not isinstance(doc, dict) or set(doc) != _ROLE_HEADER or \
            doc.get("schema") != ROLE_SCHEMA:
        raise Refused("the role registry is a role-registry document",
                      sorted(doc) if isinstance(doc, dict) else doc)
    if not _seq_ok(doc["registry_version"]):
        raise Refused("the role registry's version is readable",
                      doc["registry_version"])
    bound = doc["key_registry"]
    if bound is not None and bound != key_digest:
        raise Refused("the role registry is bound to the key registry the "
                      "package carries", f"bound to {bound!r}")
    entries = doc["grants"]
    if not isinstance(entries, list) or len(entries) > _MAX_GRANTS:
        raise Refused("the role registry lists its grants", type(entries))
    grants, seen = [], set()
    for e in entries:
        if not isinstance(e, dict) or set(e) != _GRANT_FIELDS:
            raise Refused("every grant has exactly its fields",
                          sorted(e) if isinstance(e, dict) else e)
        gid = e["grant_id"]
        ok = (isinstance(gid, str) and 0 < len(gid) <= _MAX_NAME
              and gid not in seen
              and isinstance(e["principal"], str)
              and e["principal"] in principals
              and e["role"] in _ROLES
              and isinstance(e["scope"], list)
              and 0 < len(e["scope"]) <= _MAX_SCOPE
              and all(_scope_entry(x) for x in e["scope"])
              and _seq_ok(e["valid_from_seq"])
              and all(e[f] is None or _seq_ok(e[f])
                      for f in ("valid_until_seq", "revoked_at_seq"))
              and (e["valid_until_seq"] is None
                   or e["valid_until_seq"] >= e["valid_from_seq"])
              and (e["revoked_at_seq"] is None) ==
              (e["revocation_reason"] is None)
              and (e["revocation_reason"] is None or (
                  isinstance(e["revocation_reason"], str)
                  and 0 < len(e["revocation_reason"]) <= _MAX_NAME))
              and isinstance(e["may_delegate"], bool)
              and (not e["may_delegate"] or e["role"] in _DELEGABLE))
        if not ok:
            raise Refused("every grant is well formed, and names a "
                          "principal the key registry holds", repr(gid))
        seen.add(gid)
        grants.append(e)
    return sorted(grants, key=lambda g: g["grant_id"])


def grant_refusal(grants, principal, role: str, value: str, seq: int):
    """``(kind, detail)`` when no grant lets ``principal`` act as ``role``
    over ``value`` at ``seq``; None when one does. The producer's order:
    its grants by id, the first refusal met is the answer."""
    held = [g for g in grants if g["principal"] == principal
            and g["role"] == role]
    if not held:
        return ("NOT_GRANTED", f"{principal!r} holds no {role} grant")
    first = None
    for g in held:
        gid = g["grant_id"]
        if g["revoked_at_seq"] is not None and seq >= g["revoked_at_seq"]:
            lapse = ("REVOKED", f"grant {gid!r} was revoked at seq "
                     f"{g['revoked_at_seq']} ({g['revocation_reason']})")
        elif seq < g["valid_from_seq"]:
            lapse = ("NOT_YET_VALID", f"grant {gid!r} holds from seq "
                     f"{g['valid_from_seq']}")
        elif g["valid_until_seq"] is not None and seq > g["valid_until_seq"]:
            lapse = ("EXPIRED", f"grant {gid!r} held until seq "
                     f"{g['valid_until_seq']}")
        else:
            ns = value.partition(":")[0]
            if any(x == "*" or x == value or x == f"{ns}:*"
                   for x in g["scope"]):
                return None
            lapse = ("OUT_OF_SCOPE", f"{role} {gid!r} ranges over "
                     f"{sorted(g['scope'])}, not {value!r}")
        first = first or lapse
    return first


#: what is recorded of a research question once it is asked
_OF_A_QUESTION = ("research.hypothesis", "research.observation",
                  "research.step", "research.status")


def governed_acts(events: list) -> tuple:
    """Every act in the history the role registry governs, as
    ``(seq, actor, roles, value, what)``, and the ones it does not, by
    action. A record or task is judged by the kind or tool its creation
    named, and what is said of a research question by the question it is of,
    whose owner may say how it stands without a grant."""
    kinds: dict = {}
    tools: dict = {}
    about: dict = {}
    owners: dict = {}
    acts: list = []
    other: dict = {}
    for e in events:
        a, p, seq, who = e["action"], e["payload"] or {}, e["seq"], \
            e["actor"]
        if a == "record.create":
            kinds[e["target"]] = p.get("kind")
            acts.append((seq, who, ("PROPOSER",), f"kind:{p.get('kind')}",
                         f"{e['target']} proposed"))
        elif a == "record.transition":
            rid = p.get("record_id")
            acts.append((seq, who, _RECORD_ROLES.get(str(p.get("role")), ()),
                         f"kind:{kinds.get(rid)}",
                         f"{rid} {p.get('src')} -> {p.get('dst')} as "
                         f"{p.get('role')}"))
        elif a == "policy.publish":
            given = p.get("document")
            doc = given if isinstance(given, dict) else {}
            acts.append((seq, who, ("POLICY_OWNER",),
                         f"policy:{doc.get('policy_id')}",
                         f"policy {doc.get('policy_id')} published"))
        elif a == "authority.policy_binding":
            acts.append((seq, who, ("POLICY_OWNER",), "policy:*",
                         "whose policies promote declared"))
        elif a == "inference.reserve":
            acts.append((seq, who, ("EXECUTOR",),
                         f"budget:{(p.get('request') or {}).get('budget_id')}",
                         f"{e['target']} reserved"))
        elif a == "research.objective":
            about.setdefault(e["target"], e["target"])
            owners.setdefault(e["target"], _body(e).get("owner"))
            other[a] = other.get(a, 0) + 1
        elif a in _OF_A_QUESTION and not (
                a == "research.status"
                and who == owners.get(about.get(p.get("target_id")))):
            of = about.get(p.get("target_id")) if a == "research.status" \
                else _body(e).get("objective_id")
            about.setdefault(e["target"], of)
            acts.append((seq, who, ("EXECUTOR",), f"objective:{of}",
                         f"{a} of {of}"))
        elif a == "task.create":
            tools[e["target"]] = p.get("tool_id")
            acts.append((seq, who, ("PROPOSER",), f"tool:{p.get('tool_id')}",
                         f"{e['target']} submitted"))
        elif a == "task.transition" and p.get("role") in _TASK_ROLES:
            acts.append((seq, who, (_TASK_ROLES[p["role"]],),
                         f"tool:{tools.get(e['target'])}",
                         f"{e['target']} {p.get('src')} -> {p.get('dst')} "
                         f"as {p.get('role')}"))
        elif a == "task.compensation.authorize":
            acts.append((seq, who, ("EXECUTOR",),
                         f"tool:{p.get('compensating_tool')}",
                         f"the undo of {p.get('task_id')} run"))
        elif a == "task.execution":
            acts.append((seq, who, ("EXECUTOR",),
                         f"tool:{tools.get(e['target'])}",
                         f"{e['target']} executed"))
        else:
            other[a] = other.get(a, 0) + 1
    return acts, other


def _level_authentication(ctx, check):
    events = ctx["events"]
    key_doc, role_doc = ctx["key_doc"], ctx["role_doc"]
    first = events[0] if events else {}
    check("the history's first record declares it GOVERNED, under the "
          "registries the package carries",
          first.get("action") == "history.security_profile"
          and first.get("payload") == {
              "profile": GOVERNED, "requirement": GOVERNED_REQUIREMENT,
              "key_registry": sha(canonical(key_doc)),
              "role_registry": sha(canonical(role_doc))},
          f"seq 0 is {first.get('action')!r}: {first.get('payload')}")
    again = [e["seq"] for e in events[1:]
             if e["action"] == "history.security_profile"]
    check("the history declares its profile once", not again,
          f"again at {again}")
    keys = read_key_registry(key_doc, allow_test_keys=True)
    ctx["keys"] = keys
    ctx["measured"]["keys"] = {
        "registered": len(keys),
        "test_identities": sum(1 for k in keys if k.startswith("test:"))}
    attested = read_attestation_file(ctx["files"][ATTESTATIONS])
    check("the attestation file is whole: no torn last line",
          not attested["torn_tail"], "its last line is torn")
    hashes = {e["hash"] for e in events}
    stray = sorted(h for h in set(attested["by_hash"]) - hashes
                   if h not in attested["aborted"])
    check("every attestation names a record of the history", not stray,
          f"{len(stray)} name none, e.g. {stray[:1]}")
    result = authenticate_events(events, attested, keys, complete=True)
    check("every record is attested by a key the registry holds for its "
          "actor, valid at its position, whose signature verifies",
          not result["findings"] and result["authenticated"] == len(events),
          "; ".join(f"seq {s}: {k}: {d}" if s is not None else f"{k}: {d}"
                    for s, k, d in result["findings"][:4]))
    ctx["measured"]["authenticated"] = result["authenticated"]


def _level_authorization(ctx, check):
    events, rec = ctx["events"], ctx["record"]
    principals = {k["principal"] for k in ctx["keys"].values()}
    grants = read_role_registry(ctx["role_doc"], principals=principals,
                                key_digest=sha(canonical(ctx["key_doc"])))
    unread = sorted({e["action"] for e in events
                     if e["action"] in UNREAD_GOVERNED_ACTS})
    check("the history holds no governed act whose rules this verifier "
          "does not restate", not unread, f"it holds {unread}")
    acts, other = governed_acts(events)
    refused = []
    for seq, who, roles, value, what in acts:
        why = ("NOT_GRANTED", "the act names no role a grant could hold") \
            if not roles else None
        for role in roles:
            r = grant_refusal(grants, who, role, value, seq)
            if r is None:
                why = None
                break
            why = why or r
        if why is not None:
            refused.append(f"seq {seq}: {what} by {who!r}: {why[0]}: "
                           f"{why[1]}")
    check("every act the role registry governs was made by a party it "
          "granted, over that scope, at that position", not refused,
          "; ".join(refused[:3]))
    told: dict = {}
    for_others = []
    for e in events:
        if e["action"] in ("agent.register", "agent.retire"):
            of, by, who = e["target"], e["actor"], told.get(e["actor"])
            person = who and who["kind"] == "HUMAN" and not who["left"]
            if by not in (of, _BOOTSTRAP) and not person and any(
                    g["principal"] == of and g["valid_from_seq"] <= e["seq"]
                    for g in grants):
                for_others.append(f"seq {e['seq']}: {e['action']} of "
                                  f"{of!r} by {by!r}")
        introduce(told, e)
    check("who a party is that the role registry names, and that it has "
          "left, was said by itself, by the bootstrap or by an active human",
          not for_others, "; ".join(for_others[:3]))
    creates = [e for e in events if e["action"] == "record.create"]
    named = [e["seq"] for e in creates
             if (e["payload"] or {}).get("proposer") != e["actor"]]
    check("every record's proposer is the party that appended it",
          not named, f"at {named}")
    rr = (rec.get("authorization") or {}).get("result_record") or {}
    decided = {seq for seq, *_ in acts}
    behind = [s for s in [rr.get("created_seq")] + [
        d.get("seq") for d in (rec.get("authorization") or {}).get(
            "decisions") or () if d.get("name") == "verified"]
        if s not in decided]
    check("the result's proposal and its verification are among the acts "
          "judged", not behind, f"not judged: {behind}")
    ctx["measured"]["authorization"] = {
        "acts_judged": len(acts), "grants": len(grants),
        "not_governed": dict(sorted(other.items()))}


# --------------------------------------------- the ledgers' rules, restated

def _body(e: dict) -> dict:
    """The document that a record carries: a research record's under its own
    name, a registration's as the identity it registers."""
    said_ = (e.get("payload") or {}).get(
        "identity" if e["action"] == "agent.register"
        else e["action"].rpartition(".")[2])
    return said_ if isinstance(said_, dict) else {}


def _decided_on(key, value) -> bool:
    """Whether ``value`` is what a move can be decided on: the digest of
    something that says why, or, of a policy, its name."""
    return isinstance(value, str) and bool(
        value if key == "policy_id" else _HEX.fullmatch(value))


def not_in_force(events: list, at: int, names: Iterable) -> list:
    """Which of the policies ``names`` a promotion at ``at`` may not stand
    on. Each has a name; and where the history says who may publish them,
    each was published, in its last version by one of those, and had not run
    out, by the history's own clock (WALL_TIMES). A history that withdraws a
    policy is refused before this is asked (UNREAD_GOVERNED_ACTS)."""
    bound = [e["payload"].get("publishers") for e in events[:at]
             if e["action"] == "authority.policy_binding"]
    now = max(e["wall_time"] for e in events[:at + 1])
    off = []
    for name in names:
        made = [(e["actor"], e["payload"]["document"].get("not_after"))
                for e in events[:at] if e["action"] == "policy.publish"
                and e["payload"]["document"].get("policy_id") == name
                and isinstance(e["payload"]["document"].get("version"), int)]
        by, ends = made[-1] if made else (None, None)
        if not _decided_on("policy_id", name) or bound and (
                by not in bound[0] or ends is not None and now > ends):
            off.append(name)
    return off


def stray_moves(events: list, rid, create: dict) -> list:
    """What a store would refuse among the records that made and moved
    ``rid``: a second creation, a move before the creation at ``create``, one
    from a state the moves before it had not left it in, one its lifecycle
    does not have, one made in a role or by a party it does not allow, one
    without the evidence it is decided on, or one that changes or adds to
    what the record cites beyond that. A verification brings a report that
    the record did not cite already, and a promotion is made under a policy
    in force."""
    strays: list = []
    state: Any = "PROPOSED"
    made = create.get("payload") or {}
    proposer, cited = made.get("proposer"), dict(made.get("evidence") or {})
    for e in events:
        p = e.get("payload") or {}
        if e["action"] == "record.create" and p.get("record_id") == rid:
            if e["seq"] != create["seq"]:
                strays.append(f"seq {e['seq']}: proposed again")
        elif e["action"] == "record.transition" \
                and p.get("record_id") == rid:
            src, dst = p.get("src"), p.get("dst")
            role, its_own, on = _RECORD_MOVES.get((src, dst),
                                                  ("nobody's", False, ()))
            if (e["seq"] < create["seq"] or src != state
                    or p.get("role") != role
                    or (e["actor"] == proposer and not its_own)):
                strays.append(f"seq {e['seq']}: {state}, moved from {src} "
                              f"to {dst} by {e['actor']!r} as "
                              f"{p.get('role')}")
            brought = p.get("evidence") or {}
            has = {**cited, **brought}
            for k in on:
                if not _decided_on(k, has.get(k)):
                    strays.append(f"seq {e['seq']}: {dst}, on no {k!r}")
            if dst == "VERIFIED" and has.get("verification_report") == \
                    cited.get("verification_report"):
                strays.append(f"seq {e['seq']}: verified on the report it "
                              "had")
            off = not_in_force(events, e["seq"], (
                p.get("policy_id") or made.get("policy_id"),
                has.get("policy_id"))) if dst == "PROMOTED" else []
            if off:
                strays.append(f"seq {e['seq']}: promoted under {off}, not "
                              "in force")
            for k in sorted(set(brought) - set(on)):
                if (brought[k] != cited[k] if k in cited
                        else _HEX.fullmatch(str(brought[k]))):
                    strays.append(f"seq {e['seq']}: brings another {k!r}")
            cited, state = has, dst
    return strays


def stray_verdicts(events: list, hypothesis) -> list:
    """What was said of ``hypothesis`` that the producer's ledger refuses:
    after something that ends it, or that does not follow from what was said
    before."""
    strays: list = []
    now = "OPEN"
    for e in events:
        if e["action"] == "research.status" and e["target"] == hypothesis:
            then = str((e.get("payload") or {}).get("status"))
            if then not in _VERDICT_MOVES.get(now, ()):
                strays.append(f"seq {e['seq']}: {now}, and then {then}")
            now = then
    return strays


def run_digest(p: dict) -> str:
    """What an execution record's ``result_digest`` is the digest of: all
    else it says."""
    return sha(canonical({k: v for k, v in p.items()
                          if k not in ("task_id", "result_digest")}))


def asked_of(tool, paths: dict, who, *, bundle: dict, bundle_sha256=None,
             bundle_path=None) -> str:
    """The ``inputs_digest`` a task of ``tool`` is created with when it is
    asked for this package's work: the model at the bundle's parameters, or
    the check of these bytes by ``who`` runs it, and the directory that it
    leaves its files in, by ``paths``."""
    wrote = paths.get("bundle" if tool == _RUN_TOOL else "verification")
    into = {"out_dir": str(wrote).rpartition("/")[0]}
    return sha(canonical({**into, **{k: bundle.get(k) for k in (
        "model_id", "model_version", "parameters")}}
        if tool == _RUN_TOOL else {
            **into, "bundle_path": bundle_path, "verifier_id": who,
            "bundle_sha256": bundle_sha256, "check_id": CHECK["check_id"]}))


def _ran(p: dict, tool) -> bool:
    """An execution record of a run of ``tool`` that completed: it says so,
    with the exit status of one, it left what its contract declares and
    nothing else, and the result its task is completed on is the digest of
    all it says (AUD-321)."""
    return (p.get("tool_id") == tool and {k: p.get(k, "not said") for k in (
        "outcome", "exit_status", "signal_number", "missing_outputs",
        "undeclared_writes")} == {
            "outcome": "COMPLETED", "exit_status": 0, "signal_number": None,
            "missing_outputs": {}, "undeclared_writes": []}
            and p.get("result_digest") == run_digest(p))


#: where each record that this verifier reads says what it is about
_ABOUT = {"record.create": "record_id", "record.transition": "record_id",
          "research.status": "target_id",
          "research.objective": "objective_id",
          "research.hypothesis": "hypothesis_id",
          "research.observation": "observation_id",
          "agent.register": "instance_id", "agent.retire": "instance_id",
          **{f"task.{k}": "task_id" for k in (
              "create", "transition", "execution", "evidence")}}


def misfiled(events: list) -> list:
    """The records this verifier reads that are filed under another name
    than the one they speak of: no writer of the producer's makes one, and
    whichever name a reader goes by, it misses what the other says."""
    lost = []
    for e in events:
        key = _ABOUT.get(e["action"])
        if key is not None:
            of = {**(e.get("payload") or {}), **_body(e)}.get(key)
            if of != e["target"]:
                lost.append(f"seq {e['seq']}: {e['action']} of {of!r}, "
                            f"filed under {e['target']!r}")
    return lost


#: what a party of a task is registered to do, for each part it takes in it
_PART = {"SUBMITTER": "PROPOSER", "WORKER": "EXECUTOR",
         "VERIFIER": "VERIFIER"}


def introduce(known: dict, e: dict) -> None:
    """What one record says of who an instance is: the agent it is a run of,
    its roles, and that it has left. The first of each counts."""
    if e["action"] == "agent.register":
        who = _body(e)
        known.setdefault(e["target"], {
            "agent": who["agent_id"], "left": False,
            "kind": who["kind"], "roles": list(who["roles"])})
    elif e["action"] == "agent.retire":
        known.get(e["target"], {})["left"] = True


def directory(events: list, before: int) -> dict:
    """Who each instance is, as the history had it before ``before``."""
    known: dict = {}
    for e in events[:before]:
        introduce(known, e)
    return known


def whose(known: dict, who):
    """The agent that ``who`` is a run of: two runs of one agent are one
    party (AUD-277). A name that nobody registered is taken for itself."""
    return known[who]["agent"] if who in known else who


def no_part(known: dict, who, role) -> bool:
    """Whether the directory has no part for ``who`` in ``role``: it had
    left, or is registered for something else (AUD-336). ``role`` is None
    for an act that it has no role for, as a promotion is."""
    was = known.get(who)
    return was is not None and (
        was["left"] or role is not None and role not in was["roles"])


def produced(events: list, before: int) -> dict:
    """What governed tasks produced, by digest: the tool, what it was asked,
    where it left its files, who ran it and who verified it, for each task
    whose runner captured it while the task executed, and that was VERIFIED
    at ``before``, by moves its lifecycle has, on a run that completed and
    left it, by parties that the directory had for their parts, and not by
    the agent that ran it. A record that names a digest
    is no capture of it, one appended for a finished task changes nothing of
    its run, and what an attempt before the last one left is nothing the
    task was verified on. An attempt has one run, and one party begins it,
    runs it and completes it: the lease's holder, to the producer. A second
    record of the run would say who ran the work, and what it left, again
    (AUD-329). The records are read by the name each is filed under, which
    is the one it speaks of (:func:`misfiled`)."""
    asker: dict = {}
    tools: dict = {}
    asked: dict = {}
    paths: dict = {}
    states: dict = {}
    ran: dict = {}
    gave: dict = {}
    left: dict = {}
    judged: dict = {}
    held: dict = {}
    known: dict = {}
    strayed: set = set()
    for e in events[:before]:
        a, tid, p = e["action"], e["target"], e.get("payload") or {}
        introduce(known, e)
        if a == "task.create":
            if tid in tools or p.get("submitter") != e["actor"] \
                    or no_part(known, e["actor"], "PROPOSER"):
                strayed.add(tid)
            asker.setdefault(tid, e["actor"])
            tools.setdefault(tid, p.get("tool_id"))
            asked.setdefault(tid, p.get("inputs_digest"))
        elif a == "task.execution":
            if tid in gave or e["actor"] != ran.get(tid):
                strayed.add(tid)
                continue
            gave[tid] = p.get("result_digest") \
                if _ran(p, tools.get(tid)) else None
            left[tid] = p.get("output_digests") or {}
            paths[tid] = p.get("output_paths") or {}
        elif a == "task.transition":
            now, to = states.get(tid, "CREATED"), p.get("dst")
            if to == "EXECUTING":
                ran[tid] = e["actor"]    # whoever begins an attempt runs it
                gave.pop(tid, None)      # it begins with no run
                left.pop(tid, None)      # and with nothing one left
                held.pop(tid, None)
            if p.get("src") != now \
                    or p.get("role") not in _TASK_MOVES.get((now, to), ()) \
                    or (p["role"] in _PART
                        and no_part(known, e["actor"], _PART[p["role"]])) \
                    or (p["role"] == "SUBMITTER"
                        and e["actor"] != asker.get(tid)) \
                    or p.get("executed_by") not in (None, ran.get(tid)) \
                    or (to == "VERIFIED" and whose(known, e["actor"])
                        == whose(known, ran.get(tid))) \
                    or (to == "COMPLETED" and (
                        gave.get(tid) is None or e["actor"] != ran.get(tid)
                        or p.get("result_digest") != gave[tid])):
                strayed.add(tid)
            states[tid] = to
            if to == "VERIFIED":
                judged[tid] = e["actor"]
        elif a == "task.evidence" and e["actor"] == _CAPTURER \
                and states.get(tid) == "EXECUTING":
            # and it is what the run left: hashed when the process ended, by
            # who ran it, and again by the runner when it swept
            for digest in (p.get("artifacts") or {}).values():
                if digest in left.get(tid, {}).values():
                    held.setdefault(tid, []).append((str(digest), e["seq"]))
    out: dict = {}
    for tid, files in held.items():
        if states.get(tid) == "VERIFIED" and tid not in strayed:
            for digest, seq in files:
                out.setdefault(digest, []).append({
                    "tool": tools.get(tid), "asked": asked.get(tid),
                    "paths": paths.get(tid), "task_id": tid,
                    "captured_seq": seq, "executor": ran.get(tid),
                    "task_verifier": judged[tid]})
    return out


def _at(events: list, seq) -> dict:
    if not isinstance(seq, int) or isinstance(seq, bool) or \
            not 0 <= seq < len(events):
        raise Refused("every position the record names is in the history",
                      f"seq {seq!r}")
    return events[seq]


def by_its_workers(events: list, of) -> list:
    """What an agent that works on the question ``of`` recorded of it, which
    the producer's ledger takes from none (AUD-285): one that it was put to,
    one that proposed a hypothesis for it, or another run of either."""
    known: dict = {}
    works: set = set()
    about = {of}
    own = []
    for e in events:
        introduce(known, e)
        a, b = e["action"], _body(e)
        if a == "research.objective" and e["target"] == of:
            works.update(b.get("assignees") or ())
        elif a in _OF_A_QUESTION and (e["target"] in about if a ==
                                      "research.status"
                                      else b.get("objective_id") == of):
            about.add(e["target"])
            if a == "research.hypothesis":
                works.add(b.get("proposed_by"))
            if whose(known, e["actor"]) in {whose(known, w) for w in works}:
                own.append(f"seq {e['seq']}: {a} by {e['actor']!r}")
    return own


def _the_question(ctx, check) -> tuple:
    """The question as its owner registered it, and the hypothesis made for
    it: the two records."""
    rec, events = ctx["record"], ctx["events"]
    q, hyp = rec.get("question") or {}, rec.get("hypothesis") or {}
    obj, of = _at(events, q.get("registered_seq")), q.get("objective_id")
    o = _body(obj)
    asked = [e["seq"] for e in events
             if e["action"] in _NAMED and e["target"] == of]
    answers = [e["seq"] for e in events
               if e["action"] in ("research.hypothesis",
                                  "research.observation")
               and _body(e).get("objective_id") == of]
    check("the question is the one the owner registered, once, and before "
          "anything was recorded of an answer",
          asked == [obj["seq"]]
          and obj["actor"] == q.get("asked_by") == o.get("owner")
          and o.get("statement") == q.get("statement")
          and all(obj["seq"] < at for at in answers),
          f"seq {obj['seq']}: {obj['action']} {obj['target']} by "
          f"{obj['actor']}; registered at {asked}, answered at {answers}")
    check("the run answered the point the question asked about",
          (o.get("question") or {}).get("parameters") ==
          ctx["bundle"].get("parameters"),
          f"asked {(o.get('question') or {}).get('parameters')}")
    check("the hypothesis predicts what the question asked",
          (o.get("question") or {}).get("prediction") ==
          hyp.get("prediction"), f"{hyp.get('prediction')}")
    hid = hyp.get("hypothesis_id")
    hev = [e for e in events if e["action"] in _NAMED
           and e["target"] == hid]
    h = _body(hev[0]) if hev else {}
    by = h.get("proposed_by")
    check("the hypothesis is in the history once, as the record states it, "
          "resting on no other and recorded by another than its proposer",
          len(hev) == 1 and h.get("prediction") == hyp.get("prediction")
          and by == hyp.get("proposed_by") != hev[0]["actor"]
          and h.get("objective_id") == of
          and h.get("depends_on") == [],
          f"{len(hev)} records; {h}")
    check("the hypothesis is by a party that the question was put to",
          by in list(o.get("assignees", [by])),
          f"{by!r}, and it was put to {o.get('assignees')}")
    check("nothing that became of the question was recorded by an agent "
          "that works on it", not (own := by_its_workers(events, of)),
          "; ".join(own[:3]))
    check("no rule is set for how long an observation answers the question: "
          "this verifier does not restate those",
          not any(e["action"] == "research.freshness"
                  and _body(e).get("objective_id") == of for e in events),
          "the history holds a research.freshness for it")
    said_ = [(e["seq"], e["target"], e["payload"].get("status"),
              e["payload"].get("basis")) for e in events
             if e["action"] == "research.status" and e["target"] in (of, hid)]
    ends = [x for x in said_ if x[1] == of]
    check("nothing is recorded of the question since but its conclusion on "
          "this hypothesis, once that was decided",
          [x[2:] for x in ends] in ([], [("CONCLUDED", [hid])])
          and all([x[2] for x in said_ if x[1] == hid and x[0] < end[0]][-1:]
                  in (["SUPPORTED"], ["REFUTED"]) for end in ends),
          f"{said_}")
    return obj, hev[0]


def _the_result(ctx, check) -> tuple:
    """The result, as it was proposed and as it was verified: the two
    records."""
    rec, events, ev = ctx["record"], ctx["events"], ctx["evidence"]
    auth = rec["authorization"]
    rr, dv = auth.get("result_record") or {}, ctx["decisions"]["verified"]
    create = _at(events, rr.get("created_seq"))
    cp = create.get("payload") or {}
    check("the result was proposed as the record states, citing this "
          "package's bundle and run identity, and resting on no other",
          create["action"] == "record.create"
          and create["target"] == rr.get("record_id") == cp.get("record_id")
          and cp.get("kind") == rr.get("kind") == "scientific_result"
          and cp.get("proposer") == rr.get("proposer")
          and cp.get("state") == "PROPOSED" and cp.get("depends_on") == []
          and (cp.get("evidence") or {}) == {
              "result_bundle": ev["result_bundle"],
              "run_identity": ev["run_identity"]},
          f"seq {create['seq']}: {create['action']} {cp}")
    d = _at(events, dv.get("seq"))
    dp = d.get("payload") or {}
    check("the verification is in the history as the record reports it",
          d["hash"] == dv.get("hash") and d["action"] == dv.get("action")
          == "record.transition" and d["actor"] == dv.get("actor")
          and d["target"] == dp.get("record_id") == rr.get("record_id")
          and dp.get("dst") == dv.get("outcome") == "VERIFIED"
          and dp.get("role") == dv.get("role") == "VERIFIER"
          and (dp.get("evidence") or {}) == {
              "verification_report": ev["verification_report"]},
          f"seq {d['seq']}: {d['action']} by {d['actor']}: {dp}")
    moved = [e for e in events if e["action"] == "record.transition"
             and (e.get("payload") or {}).get("record_id") ==
             rr.get("record_id")]
    own = []
    for e in [d] + [e for e in moved if e["seq"] > d["seq"]
                    and e["payload"].get("dst") == "PROMOTED"]:
        known = directory(events, e["seq"])
        if whose(known, e["actor"]) == whose(known, cp.get("proposer")) or \
                no_part(known, e["actor"], "VERIFIER" if e is d else None):
            own.append(f"seq {e['seq']}: by {e['actor']!r}")
    check("the parties that verified and promoted the result are of other "
          "agents than proposed it, and the directory had each for its part",
          not own, f"proposed by {cp.get('proposer')!r}; {own}")
    under = [dp.get("admission_policy")] + [
        e["payload"].get("admission_policy") for e in moved
        if e["seq"] > d["seq"] and e["payload"].get("dst") == "PROMOTED"]
    stated = "agreement" in ctx["verification"]
    check("the verification, and each promotion since, was decided under an "
          "admission policy this verifier reads, and the check states its "
          "agreement exactly when that policy asks for it",
          all(policy in (ADMISSION_V1, ADMISSION_V2)
              and stated == (policy == ADMISSION_V2) for policy in under),
          f"policies {under}; the report "
          f"{'states' if stated else 'does not state'} an agreement")
    strays = stray_moves(events, rr.get("record_id"), create)
    check("the result was proposed once, and each of its moves is one its "
          "lifecycle has, from where the last left it, on evidence of its "
          "own", not strays, "; ".join(strays[:3]))
    moves = [(e["seq"], e["actor"], e["payload"].get("dst")) for e in moved]
    ctx["moves"] = moves
    final = moves[-1][2] if moves else None
    since = [dst for at, _, dst in moves if at > d["seq"]]
    check("the result still stands at the head of the history",
          final == auth.get("final_state") and final in STANDING
          and all(dst in STANDING for dst in since),
          f"its last transition is to {final!r}, and since its verification "
          f"it was moved to {since}; the record says "
          f"{auth.get('final_state')!r}")
    return create, d


def _the_work(ctx, check, create: dict, d: dict) -> None:
    """The governed tasks the result stands on: a run of the model that made
    the bundle and its field, and a check of it by another party."""
    events, ev = ctx["events"], ctx["evidence"]
    bundle = ctx["bundle"]
    proposer = (create.get("payload") or {}).get("proposer")
    # where any run left the bundle: its check was asked to read one of them
    lay = {str(e["payload"]["output_paths"].get(name)) for e in events
           if e["action"] == "task.execution"
           for name, digest in e["payload"]["output_digests"].items()
           if digest == ev["result_bundle"]}

    def standing(before: int) -> tuple:
        made = produced(events, before)
        field = {t["task_id"] for t in made.get(ev["temperature_field"], ())}

        def for_this(t, bundle_path=None) -> bool:
            return t["asked"] == asked_of(
                t["tool"], t["paths"], t["executor"], bundle=bundle,
                bundle_sha256=ev["result_bundle"], bundle_path=bundle_path)
        return ([t for t in made.get(ev["result_bundle"], ())
                 if t["tool"] == _RUN_TOOL and t["task_id"] in field
                 and for_this(t)],
                [t for t in made.get(ev["verification_report"], ())
                 if t["tool"] == _CHECK_TOOL
                 and any(for_this(t, path) for path in sorted(lay))])

    def apart(before: int, promoter=None) -> bool:
        """Whether a run stood before ``before``, none of them the work of
        the agent that verified the result, and a check by another agent
        than any that ran it, verified the result, proposed or promotes
        it."""
        known = directory(events, before)
        runs, checks = ({whose(known, t["executor"]) for t in ts}
                        for ts in standing(before))
        judge = whose(known, d["actor"])
        return bool(runs) and judge not in runs and bool(checks - runs - {
            judge, whose(known, proposer), whose(known, promoter)})

    runs, checks = standing(d["seq"])
    check("a governed run made the bundle and its field, and a governed "
          "check its report, each asked for just that, and verified before "
          "the result was",
          bool(runs) and bool(checks), f"runs {runs}, checks {checks}")
    check("the report names the party that ran the check",
          ctx["verification"].get("verifier_id") in
          {t["executor"] for t in checks},
          f"{ctx['verification'].get('verifier_id')!r}, run by "
          f"{sorted({t['executor'] for t in checks})}")
    asked = [(d["seq"], None), *((at, who) for at, who, dst in ctx["moves"]
                                 if at > d["seq"] and dst == "PROMOTED"),
             (len(events), None)]
    lost = [at for at, who in asked if not apart(at, who)]
    check("a run that made the bundle and its field, by another agent than "
          "verified the result, and a check of it by a third, stood wherever "
          "it was promoted, and stand at the head of the history", not lost,
          "; ".join(f"before seq {at}: {standing(at)}" for at in lost[:2]))


def _the_verdict(ctx, check) -> dict:
    """The record that decided the hypothesis."""
    rec, events, ev = ctx["record"], ctx["events"], ctx["evidence"]
    bundle, agreed = ctx["bundle"], ctx["agreement"]
    hid = (rec.get("hypothesis") or {}).get("hypothesis_id")
    rid = rec["authorization"]["result_record"].get("record_id")
    ds = ctx["decisions"]["supported"]
    s = _at(events, ds.get("seq"))
    sp = s.get("payload") or {}
    check("the verdict is in the history as the record reports it",
          s["hash"] == ds.get("hash") and s["action"] == ds.get("action")
          == "research.status" and s["actor"] == ds.get("actor")
          and s["target"] == hid == sp.get("target_id")
          and sp.get("status") == ds.get("outcome") == "SUPPORTED",
          f"seq {s['seq']}: {s['action']} {s['target']} by {s['actor']}: "
          f"{sp.get('status')!r}")
    outs = {o.get("name"): _q(o) for o in bundle.get("outputs") or ()}

    def as_it_is(e) -> bool:
        """Whether an observation says of this result what may be said."""
        body = _body(e)
        values = body.get("values") or {}
        return _sans(body, "values") == {
            "observation_id": e["target"], "record_id": rid,
            "objective_id": rec["question"].get("objective_id"),
            "model_id": bundle.get("model_id"),
            "parameter_digest": bundle.get("parameter_digest"),
            "result_bundle": ev["result_bundle"]} \
            and "T_at_half" in values and all(
                n in outs and (n in agreed or not agreed)
                and x == _observed(outs[n], agreed.get(n))
                for n, x in values.items())

    basis = list(sp.get("basis") or ())
    seen = [e for e in events if e["action"] in _NAMED
            and e["target"] in basis]
    good = [e for e in seen if as_it_is(e)]
    check("the verdict rests on an observation of this result's T_at_half, "
          "no more precise than its check's agreement supports",
          bool(good) and len(good) == len(seen) == len(set(basis))
          == len(basis), f"basis {basis}; {len(good)} of {len(seen)} "
          "observations cite this result as it is")

    pred = (rec.get("hypothesis") or {}).get("prediction") or {}
    says = [_evaluate(pred["op"], t["value"] - t["resolution"],
                      t["value"] + t["resolution"], pred["value"])
            for t in (_body(e)["values"]["T_at_half"] for e in good)]
    check("each observation the verdict rests on gives it, what it cannot "
          "tell counted against it", set(says) == {"SUPPORTED"}, f"{says}")

    def state_at(seq: int):
        return next((dst for at, _, dst in reversed(ctx["moves"])
                     if at < seq), None)
    withdrawn = [e["seq"] for e in events if e["action"] == "research.status"
                 and e["target"] in basis]
    check("each observation the verdict rests on was made before it, of a "
          "result that stood then, and was not withdrawn",
          not withdrawn and all(e["seq"] < s["seq"] and state_at(e["seq"])
                                in STANDING for e in seen),
          f"withdrawn at {withdrawn}; made at {[e['seq'] for e in seen]}, "
          f"where the result was {[state_at(e['seq']) for e in seen]}")
    strays = stray_verdicts(events, hid)
    check("each thing said of the hypothesis follows from what was said "
          "before", not strays, "; ".join(strays[:3]))
    latest = [e["seq"] for e in events if e["action"] == "research.status"
              and e["target"] == hid]
    check("the verdict still stands at the head of the history",
          latest[-1:] == [s["seq"]],
          f"the hypothesis's last status is at seq {latest[-1:]}")
    ctx["observed"] = good
    ctx["result_at_verdict"] = state_at(s["seq"])
    return s


def _the_proofs(ctx, check, create: dict, d: dict, s: dict,
                hev: dict) -> None:
    """The producer's proofs of the two decisions, each part held to what
    the history says; where a proposal came from is not read
    (PROPOSAL_PROVENANCE)."""
    rec, events, ev = ctx["record"], ctx["events"], ctx["evidence"]
    rr = rec["authorization"]["result_record"]
    pv, ps = ctx["proof_verified"], ctx["proof_supported"]
    for name, proof, at in (("verified", pv, d), ("supported", ps, s)):
        pd = proof.get("decision") or {}
        before = _at(events, at["seq"] - 1)
        check(f"the producer's proof of the {name} decision is about this "
              "history's record of it",
              proof.get("schema") == "decision-proof/1"
              and proof.get("accepted") is True
              and pd.get("seq") == at["seq"] and pd.get("hash") == at["hash"]
              and pd.get("actor") == at["actor"]
              and pd.get("action") == at["action"]
              and proof.get("head") == {"seq": before["seq"],
                                        "hash": before["hash"]},
              f"proof decision {pd}, head {proof.get('head')}")
    pr = pv.get("record") or {}
    sod = pv.get("separation_of_duties") or {}
    cited = {k: ev[k] for k in ("result_bundle", "run_identity",
                                "verification_report")}
    check("the proof of the verification cites this package's evidence and "
          "two parties",
          pr.get("record_id") == rr.get("record_id")
          and pr.get("proposer") == rr.get("proposer")
          and pr.get("evidence") == cited
          and sod == {"proposer": rr.get("proposer"), "decider": d["actor"],
                      "distinct": True},
          f"record {pr}, separation {sod}")
    pb = ps.get("basis") or []
    check("the proof of the verdict rests on this result, verified",
          bool(pb) and all(x.get("result_bundle") == ev["result_bundle"]
                           and x.get("record_state") in STANDING
                           for x in pb)
          and (ps.get("hypothesis") or {}).get("prediction") ==
          (rec.get("hypothesis") or {}).get("prediction"),
          f"basis {pb}")

    def decided(at: dict, **more) -> dict:
        return {**{k: at[k] for k in ("seq", "hash", "actor", "action")},
                "subject": at["target"], **more}
    # the run the proof names stood when the result was verified: the last
    # that had left the bundle when the result was proposed on it, or else
    # since (AUD-332)
    run: dict = max((t for t in produced(events, d["seq"]).get(
        ev["result_bundle"], ()) if t["tool"] == _RUN_TOOL), key=lambda t: (
            t["captured_seq"] < create["seq"], t["captured_seq"]), default={})
    under = sorted(str(e["payload"].get("capability_id"))
                   for e in events[:d["seq"]]
                   if e["action"] == "capability.issue"
                   and e["payload"].get("task_id") == run.get("task_id"))
    told_verified = {
        "schema": "decision-proof/1", "accepted": True, "head": pv["head"],
        "decision": decided(d, kind="record", role="VERIFIER",
                            outcome="VERIFIED"),
        "record": {**{k: rr.get(k) for k in ("record_id", "kind", "proposer",
                                             "created_seq")},
                   "policy_id": create["payload"].get("policy_id"),
                   "admission": "ADMITTED", "depends_on": {},
                   "evidence": cited},
        "separation_of_duties": sod,
        "evidence_held": dict.fromkeys(cited, True),
        "execution": {**_sans(run, "tool", "asked", "paths"),
                      "capabilities": under}}
    h = _body(hev)
    told_supported = {
        "schema": "decision-proof/1", "accepted": True, "head": ps["head"],
        "decision": decided(s, kind="research", outcome="SUPPORTED"),
        "hypothesis": {k: h.get(k) for k in (
            "hypothesis_id", "prediction", "proposal_id", "proposed_by")},
        "basis": [{**{k: _body(e).get(k) for k in (
            "observation_id", "record_id", "result_bundle", "values")},
            "record_state": ctx["result_at_verdict"], "bundle_held": True,
            "freshness": "HISTORICAL"} for e in sorted(
                ctx["observed"], key=lambda e: s["payload"]["basis"].index(
                    e["target"]))]}
    stated = {**pv, "execution": _sans(pv.get("execution"), "proposal")}
    for name, proof, told in (
            ("verified", stated, told_verified),
            ("supported", _sans(ps, "proposal"), told_supported)):
        apart = _parts_apart(proof, told)
        check(f"each part of the producer's proof of the {name} decision is "
              "what the history says", not apart,
              "; ".join(f"{k}: {x}, not {y}" for k, x, y in apart[:2]))


def _level_decision(ctx, check):
    rec, events = ctx["record"], ctx["events"]
    auth = rec.get("authorization") or {}
    decisions = {d.get("name"): d for d in auth.get("decisions") or ()
                 if isinstance(d, dict)}
    if set(decisions) != {"verified", "supported"}:
        raise Refused("the record reports the result's verification and "
                      "the hypothesis's verdict",
                      f"{sorted(map(str, decisions))}")
    ctx["decisions"] = decisions
    obj, hev = _the_question(ctx, check)
    create, d = _the_result(ctx, check)
    _the_work(ctx, check, create, d)
    s = _the_verdict(ctx, check)
    _the_proofs(ctx, check, create, d, s, hev)
    h = _body(hev)

    def reported(at: dict, name: str, outcome: str, **more) -> dict:
        return {"name": name, "outcome": outcome,
                "proof": f"decision_proof_{name}",
                **{k: at[k] for k in ("seq", "hash", "action", "actor")},
                **more}
    told = {
        "question": {"objective_id": obj["target"], "asked_by": obj["actor"],
                     "statement": _body(obj).get("statement"),
                     "registered_seq": obj["seq"]},
        "hypothesis": {k: h.get(k) for k in (
            "hypothesis_id", "statement", "prediction", "proposed_by")},
        "authorization": {
            "result_record": {
                "record_id": create["target"], "created_seq": create["seq"],
                **{k: create["payload"].get(k) for k in ("kind",
                                                         "proposer")}},
            "decisions": [reported(d, "verified", "VERIFIED",
                                   role=d["payload"]["role"]),
                          reported(s, "supported", "SUPPORTED")],
            "final_state": ctx["moves"][-1][2], "roots": auth.get("roots")},
        "history": {"log": LOG, "events": len(events),
                    "head": {k: events[-1][k] for k in ("seq", "hash")},
                    "anchored_by": ANCHORED_BY}}
    lost = misfiled(events)
    check("each record this verifier reads is filed under the name it speaks "
          "of", not lost, "; ".join(lost[:3]))
    apart = _parts_apart({k: rec.get(k) for k in told}, told)
    check("all else the record says of the question, the hypothesis, the "
          "decisions and the history is what the history says", not apart,
          "; ".join(f"{k}: {x}, not {y}" for k, x, y in apart[:2]))


def _evaluate(op: str, lo: float, hi: float, value: float) -> str:
    """A prediction ``T op value`` against an interval [lo, hi] for T."""
    if op in ("<", "<="):
        holds, fails = (hi < value, lo >= value) if op == "<" else \
            (hi <= value, lo > value)
    elif op in (">", ">="):
        holds, fails = (lo > value, hi <= value) if op == ">" else \
            (lo >= value, hi < value)
    else:
        raise Refused("the prediction's comparison is one this verifier "
                      "evaluates", f"{op!r}")
    return "SUPPORTED" if holds else "REFUTED" if fails else "INCONCLUSIVE"


def _near(stated, told) -> bool:
    """Whether ``stated`` is ``told``, each float to its last digits: the
    same sum has not the same last one on every interpreter."""
    if isinstance(told, float):
        return isinstance(stated, float) and math.isclose(
            stated, told, rel_tol=1e-12)
    if isinstance(told, dict):
        return isinstance(stated, dict) and set(stated) == set(told) and all(
            _near(stated[k], told[k]) for k in told)
    if isinstance(told, list):
        return isinstance(stated, list) and len(stated) == len(told) and all(
            map(_near, stated, told))
    return type(stated) is type(told) and stated == told


#: What the budget says of itself, and each contribution it has: its class,
#: its basis, and the estimate it replaces.
BUDGET_STATUS = ("MODEL_ONLY: no physical observation; the parametric "
                 "interval is conditional on declared spreads")
_CONTRIBUTIONS = {
    "discretization": ("NUMERICAL", "ESTIMATED", None),
    "discretization_against_the_series": ("NUMERICAL", "MEASURED",
                                          "discretization"),
    "series_reference": ("NUMERICAL", "ESTIMATED", None),
    "rounding": ("NUMERICAL", "ESTIMATED", None),
    "parameters": ("PARAMETRIC", "ASSUMED", None),
    "model_form": ("MODEL_FORM", "NOT_ESTABLISHED", None),
    "measurement": ("MEASUREMENT", "NOT_ESTABLISHED", None)}
#: the step of the producer's central differences, as a part of the input
_REL_STEP = 1e-3
#: how many standard errors its two propagations may be apart
_AGREEMENT_SE = 3.0


def _budget_told(ctx, budget: dict) -> tuple:
    """The budget without its words, as it states it, and as its own numbers
    make it from the ones this verifier has held to its solution."""
    b, p = budget["budget"], ctx["bundle"]["parameters"]
    model = ctx["record"]["model"]
    prop = budget["propagation"]
    lin, mc = prop["linear"], prop["monte_carlo"]
    th = next(_q(o) for o in ctx["bundle"]["outputs"]
              if o["name"] == "T_at_half")
    cs = {c["name"]: c for c in b["contributions"]}
    measured = cs["discretization_against_the_series"]["half_width"]
    est, half = th["resolution"], 0.5 * (mc["p97_5"] - mc["p2_5"])
    widths = {"discretization": est, "series_reference": 0.0,
              "discretization_against_the_series": measured,
              "rounding": 64 * _EPS * abs(th["value"]), "parameters": half}
    slopes = {r["parameter"]: r["coefficient"] for r in lin["rows"]}
    spreads = budget["spreads"]
    parts = {k: (slopes[k] * spreads[k]) ** 2 for k in sorted(spreads)}
    var = math.fsum(parts.values())
    gap = abs(mc["std"] - lin["std"])
    se = mc["std"] / math.sqrt(2.0 * (mc["samples"] - 1))
    used = [k for k in _CONTRIBUTIONS if k in widths
            and k != "discretization"]
    left = [k for k in _CONTRIBUTIONS if k not in widths]
    total = math.fsum(widths[k] for k in used)
    name = f"{model['model_id']}@{model['model_version']}"
    told = {
        "schema": "slab-error-budget/1", "status": BUDGET_STATUS,
        "authority": NON_AUTHORITATIVE, "point": p, "spreads": spreads,
        "model": {"id": model["model_id"], "version": model["model_version"],
                  "implementation_digest": model["implementation_digest"]},
        "reference": {"check": "thermal.slab_series", "unit": "K",
                      "value": budget["reference"]["value"]},
        "estimate_covers_measured": {
            "estimate": est, "measured": measured, "ratio": measured / est,
            "verdict": "ESTIMATE_COVERS_MEASURED" if measured <= est
            else "ESTIMATE_DOES_NOT_COVER"},
        "propagation": {
            "linear": {
                "method": "LINEAR_CENTRAL_DIFFERENCE", "rel_step": _REL_STEP,
                "value_at_base": th["value"], "std": math.sqrt(var),
                "evaluations": 1 + 2 * len(spreads),
                "rows": [{"parameter": k, "sigma": spreads[k],
                          "coefficient": slopes[k], "variance_part": parts[k],
                          "share": parts[k] / var} for k in parts]},
            "monte_carlo": {
                "method": "MONTE_CARLO", "std_standard_error": se,
                **{k: mc[k] for k in ("samples", "seed", "redrawn", "mean",
                                      "std", "p2_5", "p97_5")}},
            "agreement": {
                "std_linear": lin["std"], "std_monte_carlo": mc["std"],
                "gap": gap, "monte_carlo_standard_error": se,
                "verdict": "AGREE_WITHIN_SAMPLING"
                if gap <= _AGREEMENT_SE * se else "DIFFER"}},
        "budget": {
            "schema": "error-budget/1", "authority": NON_AUTHORITATIVE,
            "model": name, "output": "T_at_half", "unit": "K",
            "value": th["value"],
            "contributions": [
                {"name": k, "class": c, "basis": how, "supersedes": old,
                 "half_width": widths.get(k)}
                for k, (c, how, old) in _CONTRIBUTIONS.items()],
            "total": {"half_width": total, "includes": used,
                      "replaced_by_a_measurement": ["discretization"],
                      "excludes_not_established": left},
            "statement": f"T_at_half = {th['value']:.6g} +/- {total:.3g} K: "
                         "the parametric part at 95% under the declared "
                         "input distributions, the numerical part as "
                         "measured or estimated, each said which; not "
                         "established: " + ", ".join(left)}}
    stated = {
        **budget,
        "propagation": {
            **prop, "linear": _wordless(lin, "assumes"),
            "monte_carlo": _wordless(mc, "generator"),
            "agreement": _wordless(prop["agreement"], "reading")},
        "budget": {**b, "total": _wordless(b["total"], "combination"),
                   "contributions": [_wordless(c, "method", "note")
                                     for c in b["contributions"]]}}
    return stated, told


def _rounded(p: dict, hottest: float) -> tuple:
    """What the model's roundings can come to in a temperature, and in its
    heat balance. Each step rounds the temperatures, and in its operator it
    rounds them alpha dt / dx^2 times over: the balance adds all of that up,
    a temperature forgets it as fast as the slab's slowest mode dies."""
    held = p["rho_c_J_m3_K"] * p["L_m"]
    fo = p["k_W_m_K"] * p["t_end_s"] / (held * p["L_m"])
    lasts = min(fo, 0.5 + p["k_W_m_K"] / (p["h_W_m2_K"] * p["L_m"]))
    each, over = (_EPS * hottest * (64.0 + 4.0 * p["n_steps"]
                                    + p["n_cells"] ** 2 * span)
                  for span in (lasts, fo))
    return each, held * over


def _balance(ctx, check, outs: dict, ts: tuple) -> None:
    """The energies the model reports and the invariants it says it held,
    from its inputs and its final profile."""
    p = ctx["bundle"]["parameters"]
    ein, eout, gained, resid = (outs[k]["value"] for k in ENERGIES)
    given = p["q_W_m3"] * p["L_m"] * p["t_end_s"]
    holds = p["rho_c_J_m3_K"] * p["L_m"] / len(ts) * math.fsum(
        t - p["T0_K"] for t in ts)
    hottest = max(abs(t) for t in ts)
    rounding, heat = _rounded(p, hottest)
    exchanged = max(abs(ein), abs(gained))
    scale = max(exchanged, heat / BALANCE)
    off = (ein - eout - gained) / scale
    check("the model's heat balance is of the heat its source gives and the "
          "heat its final profile holds, and closes",
          math.isclose(ein, given, rel_tol=1e-12)
          and abs(gained - holds) <= BALANCE * scale and _near(resid, off)
          and abs(off) <= BALANCE,
          f"in {ein!r}, given {given!r}; gained {gained!r}, held {holds!r}; "
          f"out {eout!r}; residual {resid!r}, recomputed {off!r}")
    bound = 4 * (p["n_cells"] + p["n_steps"]) * _EPS
    check("each of its terms is in its unit, to the rounding of its sums",
          all(outs[k].get("unit") == unit and _near(
              outs[k].get("resolution"), BALANCE if unit == "1" else
              heat + bound * max(exchanged, abs(outs[k]["value"])))
              for k, unit in ENERGIES.items()),
          str([(k, outs[k].get("resolution"), outs[k].get("unit"))
               for k in ENERGIES]))
    told = [("finite", True, 0.0, "1", 0.0, "1"),
            ("energy_balance", True, abs(resid), "1", BALANCE, "1"),
            ("minimum_principle", True,
             max(0.0, min(p["T0_K"], p["T_inf_K"]) - min(ts)), "K",
             rounding, "K")]
    stated = [[x.get("invariant_id"), x.get("holds"),
               *((x.get(k) or {}).get(v) for k in ("measured", "threshold")
                 for v in ("value", "unit"))]
              for x in ctx["bundle"].get("invariants") or ()]
    check("the model's invariants are the three this verifier knows, each "
          "measured and held to its bound",
          _near(stated, [list(x) for x in told])
          and all(x[2] <= x[4] for x in told), f"{stated}, not {told}")


def _level_recheck(ctx, check):
    bundle, budget = ctx["bundle"], ctx["budget"]
    p = bundle["parameters"]
    outs = {o.get("name"): _q(o) for o in bundle.get("outputs") or ()
            if o.get("status") == "OK"}
    m = ctx["measured"]
    exact = {}
    for name, frac in SAMPLES.items():
        o = outs.get(name) or {}
        e = exact[name] = exact_temperature(p, frac)
        r: Any = o.get("resolution")
        v: Any = o.get("value")
        ok = isinstance(r, (int, float)) and isinstance(v, (int, float))
        tol = GCI_SAFETY * r + 64 * _EPS * abs(e) if ok else 0.0
        check(f"the model's {name} is the exact solution's, within 3 times "
              "its own discretization estimate",
              ok and abs(v - e) <= tol,
              f"model {v!r}, exact {e!r}, criterion {tol!r}")
    for name, (vc, rc) in sorted(ctx["agreement"].items()):
        if name in exact:
            ex = exact[name]
            crit = rc + 64 * _EPS * abs(ex)
            check(f"the check's own {name} is the exact solution's, within "
                  "the error it states for it",
                  abs(vc - ex) <= crit,
                  f"check {vc!r}, exact {ex!r}, criterion {crit!r}")
    if ctx["agreement"]:
        ver = ctx["verification"]
        apart = max(abs(outs[k]["value"] - vc) /
                    (GCI_SAFETY * outs[k]["resolution"] + rc)
                    for k, (vc, rc) in ctx["agreement"].items())
        check("the check measured what the agreement it states gives, on a "
              "bound of one",
              math.isclose(ver["measured"]["value"], apart, rel_tol=1e-9)
              and ver["threshold"]["value"] == 1.0,
              f"measured {ver['measured']['value']!r}, the agreement gives "
              f"{apart!r}, threshold {ver['threshold']['value']!r}")
    xs, ts = ctx["field"]
    L = p["L_m"]
    worst = max(abs(t - exact_temperature(p, x / L)) for x, t in zip(xs, ts))
    widest = max((outs.get(n) or {}).get("resolution") or 0.0
                 for n in SAMPLES)
    tol = GCI_SAFETY * widest + 64 * _EPS * max(abs(t) for t in ts)
    m["field_max_deviation_K"] = worst
    check("the model's whole final profile is the exact solution's, within "
          "3 times its widest estimate",
          len(xs) == p.get("n_cells") and worst <= tol,
          f"{len(xs)} cells, largest deviation {worst!r}, criterion {tol!r}")
    _balance(ctx, check, outs, ts)

    model_t = outs["T_at_half"]["value"]
    e = exact["T_at_half"]
    measured = abs(model_t - e)
    m.update(T_exact_at_half_K=e, model_minus_exact_K=model_t - e)
    ref = (budget.get("reference") or {}).get("value")
    check("the producer's reference is the exact solution",
          isinstance(ref, float) and abs(ref - e) <= 1e-9 * abs(e),
          f"recorded {ref!r}, exact {e!r}")
    b = budget.get("budget") or {}
    cs = {c.get("name"): c for c in b.get("contributions") or ()}
    meas = cs.get("discretization_against_the_series") or {}
    check("the budget's measured discretization is |model - exact|",
          meas.get("basis") == "MEASURED"
          and isinstance(meas.get("half_width"), float)
          and math.isclose(meas["half_width"], measured, rel_tol=1e-9,
                           abs_tol=1e-15),
          f"recorded {meas.get('half_width')!r}, recomputed {measured!r}")

    lin = (budget.get("propagation") or {}).get("linear") or {}
    mc = (budget.get("propagation") or {}).get("monte_carlo") or {}
    spreads = budget.get("spreads") or {}
    mine = _propagate(p, spreads, rel_step=lin.get("rel_step"),
                      samples=mc.get("samples"), seed=mc.get("seed"))
    m["propagation"] = mine
    tol = GCI_SAFETY * measured + 64 * _EPS * abs(e)
    m["propagation_tolerance_K"] = tol
    for k_rec, k_mine, src in (("std", "std_linear", lin),
                               ("mean", "mean", mc), ("std", "std", mc),
                               ("p2_5", "p2_5", mc), ("p97_5", "p97_5", mc)):
        v = src.get(k_rec)
        check(f"the {src.get('method', '?').lower()} {k_rec} is what the "
              "declared spreads give through the exact solution",
              isinstance(v, float) and abs(v - mine[k_mine]) <= tol,
              f"recorded {v!r}, recomputed {mine[k_mine]!r}, criterion "
              f"{tol!r}")
    lost = [r.get("parameter") for r in lin.get("rows") or ()
            if not abs(r["coefficient"] - mine["slopes"][r["parameter"]])
            * spreads[r["parameter"]] <= tol]
    check("the answer's dependence on each input is the exact solution's",
          not lost, f"another for {lost}")
    check("the same draws needed the same redraws",
          mc.get("redrawn") == mine["redrawn"],
          f"recorded {mc.get('redrawn')!r}, recomputed {mine['redrawn']}")

    par = cs.get("parameters") or {}
    check("the parametric contribution is half the central 95% interval",
          par.get("basis") == "ASSUMED"
          and isinstance(par.get("half_width"), float)
          and par["half_width"] == 0.5 * (mc["p97_5"] - mc["p2_5"]),
          f"{par.get('half_width')!r}")
    rnd = cs.get("rounding") or {}
    check("the rounding contribution is 64 eps |T|",
          rnd.get("half_width") == 64 * _EPS * abs(model_t),
          f"{rnd.get('half_width')!r}")
    replaced = {c.get("supersedes") for c in cs.values()
                if c.get("supersedes")}
    for c in cs.values():
        if c.get("supersedes") is not None:
            check(f"{c.get('name')} replaces only an estimate, and is a "
                  "measurement", c.get("basis") == "MEASURED"
                  and (cs.get(c["supersedes"]) or {}).get("basis") ==
                  "ESTIMATED", f"{c}")
        check(f"{c.get('name')} carries a number exactly when it is "
              "established",
              (c.get("basis") == "NOT_ESTABLISHED") ==
              (c.get("half_width") is None)
              and c.get("basis") in ("MEASURED", "ESTIMATED", "ASSUMED",
                                     "NOT_ESTABLISHED"), f"{c}")
    used = [c for c in b.get("contributions") or ()
            if c.get("basis") != "NOT_ESTABLISHED"
            and c.get("name") not in replaced]
    total = b.get("total") or {}
    hw = sum(c["half_width"] for c in used)
    check("the budget's total is the sum of what it includes",
          total.get("includes") == [c["name"] for c in used]
          and total.get("half_width") == hw
          and total.get("excludes_not_established") == [
              c.get("name") for c in b.get("contributions") or ()
              if c.get("basis") == "NOT_ESTABLISHED"]
          and total.get("replaced_by_a_measurement") == sorted(replaced),
          f"recorded {total}, recomputed {hw!r}")
    check("the budget's statement says its own numbers",
          str(b.get("statement", "")).startswith(
              f"T_at_half = {model_t:.6g} +/- {hw:.3g} K:"),
          f"{b.get('statement')!r}")
    ratio = (budget.get("estimate_covers_measured") or {})
    est = _q(next((o for o in bundle.get("outputs") or ()
                   if o.get("name") == "T_at_half"), {})).get("resolution")
    check("the budget's verdict on the model's estimate is the one the "
          "numbers give",
          ratio.get("verdict") == ("ESTIMATE_COVERS_MEASURED"
                                   if measured <= est else
                                   "ESTIMATE_DOES_NOT_COVER")
          and ratio.get("estimate") == est,
          f"recorded {ratio.get('verdict')!r}")
    stated, told = _budget_told(ctx, budget)
    parts = [k for k in sorted({*stated, *told})
             if not _near(stated.get(k), told.get(k))]
    check("each number and name of the budget is what its own numbers give",
          not parts, "; ".join(f"{k}: {stated.get(k)}, not {told.get(k)}"
                               for k in parts[:1]))

    pred = (ctx["record"].get("hypothesis") or {}).get("prediction") or {}
    check("the prediction is of a temperature this verifier computes",
          pred.get("quantity") == "T_at_half" and pred.get("unit") == "K"
          and isinstance(pred.get("value"), (int, float)),
          f"{pred}")
    near = measured + 64 * _EPS * abs(e)
    verdict = _evaluate(pred["op"], e - near, e + near, pred["value"])
    spread = _evaluate(pred["op"], mine["p2_5"] - near, mine["p97_5"] + near,
                       pred["value"])
    m.update(verdict_at_the_point=verdict,
             verdict_under_declared_spreads=spread,
             margin_K=abs(pred["value"] - e) - near)
    decided = next(d.get("outcome") for d in
                   ctx["record"]["authorization"]["decisions"]
                   if d.get("name") == "supported")
    check("the recorded verdict is the one the exact solution gives",
          verdict == decided, f"recorded {decided!r}, exact gives "
          f"{verdict!r}")


# ------------------------------------------------------------ the run

def _expect_head(text: str) -> tuple:
    seq, sep, h = (text or "").partition(":")
    if not sep or not seq.isdigit() or not _HEX.fullmatch(h):
        raise Misuse(f"--expect-head is SEQ:SHA256, not {text!r}")
    return int(seq), h


def verify(package, *, expect_digest: str | None = None,
           expect_head: str | None = None) -> dict:
    """The verification report for the package at ``package``."""
    root = Path(package)
    if expect_digest is not None and not _HEX.fullmatch(expect_digest):
        raise Misuse("--expect-package-digest is a lowercase sha256")
    head = _expect_head(expect_head) if expect_head is not None else None
    try:
        st = os.lstat(root)
    except OSError as exc:
        raise Unreadable(f"no package at {root}: {exc}") from exc
    if not stat.S_ISDIR(st.st_mode):
        raise Unreadable(f"{root} is not a directory")
    here = Path(__file__).resolve()
    if root.resolve() in here.parents:
        raise Misuse("this verifier is inside the package it is asked "
                     "about; obtain it independently of the package")
    ctx: dict = {"root": root, "files": {}, "measured": {}}
    report: dict = {"schema": REPORT_SCHEMA, "verifier_version": VERSION,
                    "package": str(root), "levels": []}
    reached = True
    for name, fn in zip(LEVELS, (_level_integrity, _level_consistency,
                                 _level_history, _level_authentication,
                                 _level_authorization, _level_decision,
                                 _level_recheck)):
        if not reached:
            report["levels"].append({"level": name, "status": "NOT_REACHED",
                                     "checks": []})
            continue
        checks: list = []

        def check(label, cond, detail="", _c=checks):
            _c.append({"check": label,
                       "status": "PASS" if cond else "FAIL",
                       "detail": "" if cond else str(detail)[:600]})

        try:
            fn(ctx, check)
        except Refused as exc:
            check(exc.args[0], False, exc.args[1])
        except Exception as exc:                    # noqa: BLE001
            # anything a level did not expect is a failure of that level,
            # never a pass
            check("the level ran to its end", False,
                  f"{type(exc).__name__}: {exc}")
        ok = bool(checks) and all(c["status"] == "PASS" for c in checks)
        report["levels"].append({"level": name,
                                 "status": "PASS" if ok else "FAIL",
                                 "checks": checks})
        reached = ok

    expectations = {}
    gaps = dict(NOT_ESTABLISHED)
    digest_ = ctx.get("package_digest")
    if expect_digest is not None:
        expectations["package_digest"] = (
            "MATCH" if digest_ == expect_digest else
            f"MISMATCH: the package's is {digest_}")
        if digest_ == expect_digest:
            gaps.pop("PACKAGE_ORIGIN")
            gaps.pop("ROOT_ORIGIN", None)
    if head is not None:
        events = ctx.get("events") or []
        seq, h = head
        found = events[seq]["hash"] if seq < len(events) else None
        expectations["head"] = (
            "MATCH" if found == h else
            "MISMATCH: the history does not hold that head" if found else
            "MISMATCH: the history ends before that head")
        if found == h:
            gaps.pop("HISTORY_ANCHORED")
            gaps.pop("ROOT_ORIGIN", None)
    report["package_digest"] = digest_
    report["expectations"] = expectations
    report["measured"] = ctx["measured"]
    report["not_established"] = [{"id": k, "why": v} for k, v in gaps.items()]
    passed = all(lv["status"] == "PASS" for lv in report["levels"]) and all(
        v == "MATCH" for v in expectations.values())
    report["verdict"] = "VERIFIED" if passed else "REFUSED"
    return report


def _first_failure(report: dict) -> str:
    for lv in report["levels"]:
        for c in lv["checks"]:
            if c["status"] == "FAIL":
                return f"{lv['level']}: {c['check']}: {c['detail']}"
    for k, v in report["expectations"].items():
        if v != "MATCH":
            return f"expected {k}: {v}"
    return ""


def _one_line(text: str) -> str:
    """``text`` as one line of a terminal. A package's names are its
    maker's, and a newline in one wrote a line of its own beside this
    program's: "VERIFIED", say (AUD-349)."""
    return "".join(c if c.isprintable() else
                   c.encode("unicode_escape").decode("ascii") for c in text)


def _say(text: str) -> None:
    print(_one_line(f"assurance package: {text}"), file=sys.stderr)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("package")
    ap.add_argument("--expect-package-digest", default=None,
                    help="sha256 of SHA256SUMS, obtained independently")
    ap.add_argument("--expect-head", default=None,
                    help="SEQ:SHA256 of a history head, obtained "
                         "independently")
    args = ap.parse_args(argv)
    try:
        report = verify(args.package, expect_digest=args.expect_package_digest,
                        expect_head=args.expect_head)
    except Misuse as exc:
        _say(f"MISUSE: {exc}")
        return 3
    except Unreadable as exc:
        _say(f"UNREADABLE: {exc}")
        return 2
    except Exception as exc:                        # noqa: BLE001
        _say(f"VERIFIER ERROR, not a pass: {type(exc).__name__}: {exc}")
        return 4
    print(json.dumps(report, indent=1, sort_keys=True))
    if report["verdict"] == "VERIFIED":
        _say(f"VERIFIED at {len(LEVELS)} levels; "
             f"{len(report['not_established'])} things not established "
             "(listed)")
        return 0
    _say(f"REFUSED: {_first_failure(report)}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
