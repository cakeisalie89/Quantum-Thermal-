#!/usr/bin/env python3
"""Fuzz every parser and trust boundary in the agent substrate.

WHAT THIS IS FOR

Every module in ``agent_substrate`` refuses malformed input somewhere, and each
of those refusals was written against the malformed inputs its author thought
of. Fuzzing is the part that supplies the ones nobody thought of: truncated
records, type confusion, absurd sizes, structures that are valid JSON and
invalid everything else.

WHAT COUNTS AS A FINDING

Not "it raised". Refusing is the correct behaviour and every target declares
which exceptions ARE the refusal. A finding is:

  ACCEPTED   malformed input was accepted as valid -- the worst outcome, and
             the one that turns a parser into an authority hole. Seen only
             where a target has an oracle that knows better than the parser;
  CRASHED    an exception outside the declared set, which means the refusal
             happened by accident rather than by design, in a place nobody
             chose;
  HUNG       the target did not return inside its bound. Counted SEPARATELY
             and never as a pass, for the same reason the mutation harness
             treats a timeout as a defect rather than a kill: a hang is not a
             test result.

DETERMINISM

The campaign is seeded and the seed is printed. A finding is reproducible
from ``--seed``. With ``--save`` it is also written out as a standalone corpus
file, named by its input, so the regression test does not depend on the fuzzer
running again.

BOUNDS

Each case runs under a wall-clock alarm and a size cap. An unbounded fuzzer
finds a memory exhaustion in itself before it finds one in the target.

USAGE

    python3 tools/fuzz_substrate.py --cases 500
    python3 tools/fuzz_substrate.py --seed 1234 --target events
    python3 tools/fuzz_substrate.py --corpus tests/fuzz_corpus   # replay only
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import pathlib
import random
import signal
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

#: Per-case wall-clock bound. A target that exceeds it is a HUNG finding.
CASE_TIMEOUT_S = 5

#: Inputs above this are not generated. The bound is the point: a fuzzer that
#: allocates a gigabyte has found a defect in itself.
MAX_INPUT_BYTES = 256 * 1024

ACCEPTED = "ACCEPTED"
CRASHED = "CRASHED"
HUNG = "HUNG"


class Hung(Exception):
    """The target did not return inside its bound."""


class Accepted(AssertionError):
    """A target took as valid what it must refuse: its own oracle says so.

    A target that only returns has said nothing, so nothing else can report
    this kind. It was reported as a crash."""


class _Deadline:
    """SIGALRM bound around one case. Not a substitute for the target's own."""

    def __init__(self, seconds: int):
        self.seconds = seconds

    def __enter__(self):
        def fire(signum, frame):
            raise Hung(f"target did not return within {self.seconds}s")
        self.previous = signal.signal(signal.SIGALRM, fire)
        signal.alarm(self.seconds)
        return self

    def __exit__(self, *exc):
        signal.alarm(0)
        signal.signal(signal.SIGALRM, self.previous)
        return False


# ---- targets -------------------------------------------------------------
def _log_reader(data: bytes):
    from agent_substrate.events import EventLog
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "log.jsonl"
        path.write_bytes(data)
        return EventLog(path).read(strict=True)


def _head_reader(data: bytes):
    from agent_substrate.events import EventLog
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "log.jsonl"
        path.write_bytes(b"")
        (Path(tmp) / "log.jsonl.head").write_bytes(data)
        return EventLog(path).head()


def _checkpoint_reader(data: bytes):
    from agent_substrate.checkpoint import CheckpointStore
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp) / "checkpoints"
        d.mkdir()
        (d / "000000.json").write_bytes(data)
        store = CheckpointStore(d)
        return [store.read(seq) for seq in store.seqs()]


def _evidence_name(data: bytes):
    from agent_substrate.evidence import EvidenceStore
    with tempfile.TemporaryDirectory() as tmp:
        return EvidenceStore(Path(tmp)).contains(
            data.decode("utf-8", "surrogateescape"))



def _read_path(data: bytes):
    """Fuzz the governed read boundary's path parser.

    A path is the most attacker-shaped input this package takes: it arrives
    as a string, it is compared against an authority, and it is then handed
    to the kernel. Anything it accepts, it accepts on behalf of a reader.
    """
    from agent_substrate.safeio import split_relative

    return split_relative(data.decode("utf-8", "surrogateescape"))


def _read_beneath(data: bytes):
    """Fuzz an actual confined read against a real, tiny root.

    The parser above says which paths are expressible. This says what
    happens when one reaches the filesystem: whatever the bytes are, the
    result must be a refusal or a bounded read, never a hang and never
    content from outside the root.
    """
    import os
    import tempfile

    from agent_substrate.safeio import ReadRoot

    rel = data.decode("utf-8", "surrogateescape")
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "f.txt"), "wb") as fh:
            fh.write(b"in-root")
        with ReadRoot(d, max_bytes=4096) as rr:
            return rr.read(rel)


#: How many operations one fuzzed sequence may perform. Bounded so a case
#: stays inside CASE_TIMEOUT_S with room to spare, and so a finding is a
#: sequence a person can read.
MAX_SEQUENCE_OPS = 48

#: Job and record identifiers the sequence may name. Small on purpose:
#: interesting interleavings need operations to COLLIDE, and a fuzzer that
#: invents a fresh id every time never makes two operations meet.
SEQUENCE_ARITY = 4


def replay_invariants(path) -> int:
    """Rebuild everything from the log and check what must be true.

    Extracted from the sequence target so it can be TESTED. An invariant
    inlined in a fuzz target is only ever exercised by inputs the fuzzer
    happens to generate, so nothing establishes that it can fire at all --
    and an invariant that cannot fire is indistinguishable from one that
    holds.
    """
    from agent_substrate.events import EventLog
    from agent_substrate.policy import PolicyStore
    from agent_substrate.reconstruct import compare, reconstruct
    from agent_substrate.scheduler import JobState, Scheduler
    from agent_substrate.store import AuthorityStore

    report = EventLog(path).verify()
    if not report.ok:
        raise AssertionError(
            "a sequence of legal-and-refused operations left an "
            f"unverifiable log: {report.problems[:3]}")
    fresh_log = EventLog(path)
    rebuilt = Scheduler(fresh_log, policy=PolicyStore(fresh_log).load(),
                        policy_id="scheduler.default",
                        capacity={"slots": 4}).load()
    rebuilt_store = AuthorityStore(fresh_log).load()
    differences = compare(rebuilt_store, reconstruct(fresh_log))
    if differences:
        raise AssertionError(
            "primary and independent reconstruction disagree after a "
            f"fuzzed sequence: {differences[:3]}")
    for job in rebuilt.all_jobs().values():
        if job.state is JobState.DISPATCHED and not job.lease_holder:
            raise AssertionError(
                f"{job.job_id} is DISPATCHED with no lease holder")
        if job.attempts > job.max_attempts:
            raise AssertionError(
                f"{job.job_id} was attempted {job.attempts} times against a "
                f"budget of {job.max_attempts}")
    return len(rebuilt.all_jobs())


def _scheduler_sequence(data: bytes):
    """Drive the real state machines through a fuzzed SEQUENCE of operations.

    WHAT THIS TARGETS THAT THE OTHERS DO NOT

    Every target above fuzzes ONE RECORD: bytes in, a parse or a refusal
    out. That finds a parser that trusts its input, and it cannot find
    anything about ORDER -- and order is where the interesting defects in
    this package have actually been. Dispatch before ready. Report from a
    worker whose lease lapsed. Renew after reconcile requeued the job.
    Cancel between the two halves of a promotion. None of those is a
    malformed record; each is a well-formed record in the wrong place.

    THE INVARIANT, WHICH IS THE WHOLE POINT

    Every operation may legitimately be refused, and refusals are not
    findings -- a fuzzed sequence is mostly illegal moves. What may NEVER
    happen is that the sequence leaves a log the system cannot rebuild
    itself from. So the operations run inside a refusal-tolerant loop and
    the REPLAY runs outside it: a projection is loaded from scratch, an
    independent reconstruction is compared against it, and anything either
    of them raises reaches run_case as an undeclared exception.

    That invariant is not hypothetical. A perfectly valid chain that no
    reducer could replay is the exact defect four concurrent processes
    produced, and the exact one a badly ordered single-process sequence can
    produce too.
    """
    import tempfile

    from agent_substrate.authority import Role, State, TransitionError
    from agent_substrate.canonical import digest
    from agent_substrate.events import EventLog
    from agent_substrate.policy import PolicyError, PolicyStore
    from agent_substrate.scheduler import (
        FailureClass, Scheduler, SchedulerError, default_policy,
    )
    from agent_substrate.store import AuthorityStore, StoreError

    if not data:
        return None
    with tempfile.TemporaryDirectory() as d:
        path = pathlib.Path(d) / "log.jsonl"
        log = EventLog(path)
        pol = PolicyStore(log).load()
        pol.publish(default_policy(), actor="owner")
        sched = Scheduler(log, policy=pol, policy_id="scheduler.default",
                          capacity={"slots": 4}).load()
        store = AuthorityStore(log).load()

        # Every refusal the state machines are ENTITLED to make. Written
        # out rather than caught as Exception: a bare except here would
        # swallow the AssertionError the invariant below raises, and the
        # target would report success over a log nobody could replay --
        # which is the vacuous-verifier defect, inside the fuzzer.
        # The machines' own, and nothing a value nobody checked would raise.
        refusals = (SchedulerError, StoreError, PolicyError, TransitionError)
        ops = data[:MAX_SEQUENCE_OPS]
        for i, byte in enumerate(ops):
            which = byte % 10
            n = (byte // 10) % SEQUENCE_ARITY
            jid = f"j{n}"
            rid = f"r{n}"
            before = None
            if jid in sched.all_jobs():
                before = sched.get(jid).state.value
            outcome = "ok"
            try:
                if which == 0:
                    sched.enqueue(job_id=jid, work_digest=digest({"j": n}),
                                  submitter="p1")
                elif which == 1:
                    sched.reconcile()
                elif which == 2:
                    sched.dispatch(job_id=jid, worker=f"w{i % 2}",
                                   lease_id=f"L{i}", lease_seqs=1 + (i % 5))
                elif which == 3:
                    sched.report(job_id=jid, worker=f"w{i % 2}")
                elif which == 4:
                    sched.report(job_id=jid, worker=f"w{i % 2}",
                                 failure=FailureClass.TRANSIENT)
                elif which == 5:
                    sched.renew_lease(job_id=jid, worker=f"w{i % 2}",
                                      lease_id=f"L{i - 1}", lease_seqs=8)
                elif which == 6:
                    sched.cancel(job_id=jid, actor="p1", reason="fuzz")
                elif which == 7:
                    store.create(record_id=rid, kind="claim", proposer="p1")
                elif which == 8:
                    store.transition(record_id=rid, dst=State.UNDER_REVIEW,
                                     actor="v1", role=Role.VERIFIER)
                else:
                    sched.set_priority(job_id=jid, priority=1 + (i % 8),
                                       actor="scheduler", role="SCHEDULER",
                                       reason="fuzz")
            except refusals as exc:
                outcome = type(exc).__name__      # an illegal move, refused
            finally:
                # THE FEEDBACK SIGNAL FOR A STATE MACHINE. Which state the
                # operation was attempted from, which operation it was, and
                # whether the machine allowed it. Two sequences that ran the
                # same lines and attempted different transitions are
                # different cases, and this is what says so.
                feature(("sched", before, which, outcome))

        # OUTSIDE the tolerant loop, on purpose. Everything below is the
        # invariant, and anything it raises is a finding.
        return replay_invariants(path)


def _record_target(builder):
    def run(data: bytes):
        rec = json.loads(data.decode("utf-8", "surrogateescape"))
        return builder(rec)
    return run


def _policy_decision(data: bytes):
    """A recorded VERDICT, not a document.

    document_from_record was already fuzzed. The decision record is the other
    half and the more dangerous one: it is what an auditor reads to learn why
    something was permitted, and ``PolicyStore._recheck_decision`` is the only
    thing standing between a forged ALLOW and every reader downstream
    repeating it.
    """
    from agent_substrate.events import EventLog
    from agent_substrate.policy import (
        ACT_POLICY_DECISION, ANY, Effect, PolicyStore, document, rule,
    )
    rec = json.loads(data.decode("utf-8", "surrogateescape"))
    if not isinstance(rec, dict):
        # An event's payload is an object: no writer appends anything else,
        # and the log's own reader is the events target (AUD-176).
        raise ValueError("a decision record is an object")
    with tempfile.TemporaryDirectory() as tmp:
        log = EventLog(Path(tmp) / "log.jsonl")
        store = PolicyStore(log).load()
        store.publish(document(
            policy_id="p", version=1,
            rules=(rule(rule_id="r", effect=Effect.ALLOW, actions=("act",),
                        subjects=(ANY,), roles=(ANY,), resources=(ANY,),
                        obligations=("record_evidence",)),)), actor="owner")
        log.append(actor="attacker", action=ACT_POLICY_DECISION, target="t",
                   payload=rec)
        return PolicyStore(log).load()


def _capability_chain(data: bytes):
    """A grant record folded against a live root issuer.

    capability_from_record covers the SHAPE of a grant. This covers the
    authority question the shape cannot ask: who minted it, what it claims to
    derive from, and whether that derivation widens anything.
    """
    from agent_substrate.capability import (
        ACT_ISSUE, Action, CapabilityLedger, issue,
    )
    from agent_substrate.events import EventLog
    rec = json.loads(data.decode("utf-8", "surrogateescape"))
    if not isinstance(rec, dict):
        # An event's payload is an object: no writer appends anything else,
        # and the log's own reader is the events target (AUD-176).
        raise ValueError("a grant record is an object")
    with tempfile.TemporaryDirectory() as tmp:
        log = EventLog(Path(tmp) / "log.jsonl")
        led = CapabilityLedger(log).load()
        led.issue(issue(capability_id="root-cap", subject="holder",
                        action=Action.READ_PATHS, task_id="t1",
                        scope=("verification/stage10",), issued_seq=1),
                  actor="control-plane")
        log.append(actor="attacker", action=ACT_ISSUE, target="t1",
                   payload=rec)
        return CapabilityLedger(log).load()


def _url_target(data: bytes):
    from agent_substrate.netauth import parse_target
    return parse_target(data.decode("utf-8", "surrogateescape"))


def _host_match(data: bytes):
    from agent_substrate.netauth import host_matches
    text = data.decode("utf-8", "surrogateescape")
    half = len(text) // 2 or 1
    return host_matches(text[:half], text[half:])


def _redactor(data: bytes):
    from agent_substrate.secrets import Redactor
    held = "a-secret-value-long-enough"
    r = Redactor()
    r.add("s1", held)
    out = r.walk(data.decode("utf-8", "surrogateescape"))
    if held in out:
        raise Accepted("the registered value is still there")
    return out


def _canonical(data: bytes):
    from agent_substrate.canonical import canonical_bytes
    return canonical_bytes(json.loads(data.decode("utf-8",
                                                  "surrogateescape")))


def _rag_index(data: bytes):
    from agent_substrate import rag_index
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "index.json"
        path.write_bytes(data)
        return rag_index.load_index(path)



def _proposal_refused():
    from agent_substrate.proposals import ProposalRefused
    return ProposalRefused


def _fmu_refused():
    from scientific.fmi_boundary import FmuRefused
    return FmuRefused


def _sc_refused():
    sys.path.insert(0, str(ROOT / "tools"))
    import supply_chain as SC
    return SC.Refused


def _hdf5_refused():
    from scientific.hdf5_bundle import Hdf5Refused
    return Hdf5Refused


def _auth_error():
    from agent_substrate.principals import AuthenticationError
    return AuthenticationError


def _registry_seed() -> bytes:
    from agent_substrate import principals as pr
    reg = pr.KeyRegistry([pr.test_identity("owner").registered(),
                          pr.test_identity("alice").registered()],
                         allow_test_keys=True)
    return json.dumps(reg.to_document(), sort_keys=True).encode()


# ---- actor authentication -------------------------------------------------
#: One genuine history, built once: three events by fixed test identities
#: with fixed ids and times, so their hashes -- and their genuine
#: attestations -- are the same on every run.
_GENUINE: dict = {}


def _genuine_history():
    if _GENUINE:
        return _GENUINE
    from agent_substrate import principals as pr
    from agent_substrate.events import EventLog
    tmp = Path(tempfile.mkdtemp(prefix="fuzz-att-"))
    log = EventLog(tmp / "log.jsonl")
    owner, alice = pr.test_identity("owner"), pr.test_identity("alice")
    for i, who in enumerate((owner, alice, alice)):
        log.append(actor=who.principal, action="record.create",
                   target=f"r{i}", event_id=f"fuzz-{i}", wall_time=1.0 + i,
                   payload={"record_id": f"r{i}", "kind": "k",
                            "proposer": who.principal})
    report, events = log.read_verified()
    signer = {"owner": owner, "alice": alice}
    genuine = [signer[ev.actor].attest(ev) for ev in events]
    _GENUINE.update(
        events=events, genuine=genuine,
        registry=pr.KeyRegistry([owner.registered(), alice.registered()],
                                allow_test_keys=True),
        seed=b"".join(json.dumps(a, sort_keys=True).encode() + b"\n"
                      for a in genuine))
    return _GENUINE


def _attestation_file(data: bytes):
    """Fuzz the attestation file against a fixed, genuine history.

    Refusing is not the point here -- authenticate REPORTS, it does not
    raise. The oracle is the claim: whatever the file says, an event is
    authenticated only if the file holds its GENUINE attestation. Anything
    else authenticated is ACCEPTED, the finding that matters.
    """
    from agent_substrate import principals as pr
    g = _genuine_history()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "att.jsonl"
        path.write_bytes(data)
        report = pr.authenticate(g["events"], pr.Attestations(path),
                                 g["registry"])
    lines = set()
    for raw in data.split(b"\n"):
        try:
            rec = json.loads(raw)
        except (ValueError, UnicodeDecodeError, RecursionError):
            continue
        if isinstance(rec, dict):
            lines.add(json.dumps(rec, sort_keys=True))
    for ev, att in zip(g["events"], g["genuine"]):
        if ev.seq not in report.refused and \
                json.dumps(att, sort_keys=True) not in lines:
            raise Accepted(
                f"seq {ev.seq} authenticated without its genuine "
                "attestation")
    return report


def _key_registry(data: bytes):
    """Fuzz a key-registry document. A document is refused or it is a
    registry whose every key id is derived from its key and whose every
    lifecycle is coherent -- nothing in between."""
    from agent_substrate import principals as pr
    reg = pr.KeyRegistry.from_bytes(data, allow_test_keys=True)
    for key in reg._keys.values():
        if key.key_id != pr.key_id(key.public, test=key.is_test):
            raise Accepted(f"{key.key_id!r} is not the id "
                           "of its key")
        if not isinstance(key.principal, str) or not key.principal:
            raise Accepted("a key with no principal")
    return reg

# ---- the numeric backend's parsers ------------------------------------------
def _cpuinfo(data: bytes):
    """``/proc/cpuinfo`` text, as the run identity reads it. Whatever the
    text, the record names only SIMD features the text itself lists, and it
    canonicalises -- it is digested into every run identity."""
    from scientific.identity import digest
    from scientific.run_identity import cpu_record
    text = data.decode("utf-8", "replace")
    rec = cpu_record(text)
    listed = set()
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip() in ("flags", "Features"):
            listed |= set(value.split())
    invented = sorted(set(rec["simd"]) - listed)
    if invented:
        raise Accepted(f"SIMD features {invented[:3]} the "
                       "text does not list")
    digest(rec)
    return rec


def _proc_maps(data: bytes):
    """``/proc/self/maps`` text, as the backend probe reads it: an answer is
    an absolute path the text names, whose basename is the soname asked
    for -- or no answer."""
    from scientific.backend_probe import _path_for_soname
    text = data.decode("utf-8", "replace")
    found = _path_for_soname(text, "libm.so.6")
    if found is not None and (not found.startswith("/")
                              or found.rsplit("/", 1)[-1] != "libm.so.6"
                              or found not in text):
        raise Accepted(f"{found!r} named for libm.so.6")
    return found


# ---- the harness completion programme's parsers -------------------------

def _envelope_seed() -> bytes:
    from agent_substrate import proposals as PR
    from agent_substrate.canonical import digest
    fixture = ROOT / "integrations" / "proposals" / "recorded_fixture.jsonl"
    ad = PR.RecordedFixtureAdapter(fixture.read_text(encoding="utf-8"))
    resp = next(iter(ad.responses({})))
    ctx = PR.assemble_context("slab", retrieve=lambda q, k: {"hits": [{
        "path": "STACK.md", "line_start": 1, "line_end": 3,
        "source_sha256": digest("STACK.md"), "text": "reviewed text",
        "evidence_status": PR.EVIDENCE_STATUS}]}, k=1)
    rec = PR.envelope(resp, context=ctx, agent_id="ai-fuzz", adapter=ad)
    return json.dumps(rec, sort_keys=True).encode()


def _proposal_envelope(data: bytes):
    """A proposal as an AI sends it. Whatever is accepted is sealed by its
    own content, NON_AUTHORITATIVE, and carries no authority-shaped key at
    any depth."""
    from agent_substrate import proposals as PR
    env = PR.ProposalEnvelope.parse(json.loads(data.decode("utf-8")))
    rec = env.record
    if rec["proposal_id"] != PR.proposal_id_of(rec):
        raise Accepted("an id that is not its content's")
    if rec.get("authority") != PR.AUTHORITY:
        raise Accepted(f"authority {rec.get('authority')!r}")

    def keys(o):
        if isinstance(o, dict):
            for k, v in o.items():
                yield k
                yield from keys(v)
        elif isinstance(o, list):
            for v in o:
                yield from keys(v)
    bad = PR.FORBIDDEN_KEYS & set(keys(rec))
    if bad:
        raise Accepted(f"authority-shaped keys {sorted(bad)}")
    return env


_STATUS_CACHE: dict = {}


def _harness_status_document(data: bytes):
    """A committed harness status, as ``verify`` compares it: anything but
    the derived bytes is stale -- never accepted because it parses."""
    import tempfile as _tf
    sys.path.insert(0, str(ROOT / "tools"))
    import harness_status as HS
    # the committed status stands in for a derivation (which re-runs every
    # audit and takes seconds): what is under test is the comparison, and
    # tests/test_harness_status.py holds the committed status to the derived
    if "st" not in _STATUS_CACHE:
        _STATUS_CACHE["st"] = json.loads(
            (ROOT / "docs" / "harness_status.json").read_text())
    st = _STATUS_CACHE["st"]
    want = HS.documents(st)
    with _tf.TemporaryDirectory() as d:
        root = Path(d)
        for rel, text in want.items():
            q = root / rel
            q.parent.mkdir(parents=True, exist_ok=True)
            q.write_text(text, encoding="utf-8")
        jrel = next(r for r in want if str(r).endswith(".json"))
        (root / jrel).write_bytes(data)
        problems = HS.stale(root, st)
    same = data == want[jrel].encode("utf-8")
    if not same and not problems:
        raise Accepted("a status document that is not the "
                       "derived one")
    if same and problems:
        raise AssertionError(f"REFUSED the derived document: {problems}")
    return problems


def _fmu_description_seed() -> bytes:
    return (ROOT / "integrations" / "fmi" / "thermal_rc2"
            / "modelDescription.xml").read_bytes()


def _fmu_description(data: bytes):
    """A model description inside an otherwise well-formed FMU, read at the
    boundary. Whatever is accepted is FMI 3.0, NON_AUTHORITATIVE, a
    simulation result, and every float variable with a causality has a
    defined unit whose own BaseUnit is the coherent SI unit of that name --
    read here from the bytes, not from what the boundary returned
    (D-2026-128)."""
    import tempfile as _tf
    import zipfile as _zf
    from scientific import fmi_boundary as FB
    with _tf.TemporaryDirectory() as d:
        fmu = Path(d) / "x.fmu"
        with _zf.ZipFile(fmu, "w") as z:
            z.writestr("modelDescription.xml", data)
            for ident in ("thermal_rc2", "x"):
                z.writestr(f"binaries/{FB.PLATFORM}/{ident}.so", b"\x7fELF")
        desc = FB.describe(fmu)
    if desc.fmi_version != "3.0":
        raise Accepted(f"fmiVersion {desc.fmi_version!r}")
    import xml.etree.ElementTree as _ET
    si = {"s": {"s": 1}, "K": {"K": 1}, "J": {"kg": 1, "m": 2, "s": -2},
          "W": {"kg": 1, "m": 2, "s": -3},
          "J/K": {"kg": 1, "m": 2, "s": -2, "K": -1},
          "W/K": {"kg": 1, "m": 2, "s": -3, "K": -1}}
    meant: dict = {}
    for u in _ET.fromstring(data).findall("UnitDefinitions/Unit"):
        bu = u.find("BaseUnit")
        meant.setdefault(u.get("name"), []).append(
            None if bu is None else (
                {k: int(bu.get(k, "0")) for k in ("kg", "m", "s", "A", "K",
                                                  "mol", "cd", "rad")
                 if int(bu.get(k, "0"))},
                float(bu.get("factor", "1")), float(bu.get("offset", "0"))))
    for v in desc.variables:
        if v.type in ("Float64", "Float32") and v.causality in (
                "parameter", "input", "output"):
            if v.unit not in desc.units:
                raise Accepted(f"{v.name} in an undefined "
                               "unit")
            if meant.get(v.unit) != [(si.get(v.unit), 1.0, 0.0)]:
                raise Accepted(
                    f"{v.name} in {v.unit!r} defined as "
                    f"{meant.get(v.unit)}")
    return desc


def _supply_chain_policy(data: bytes):
    """A signing policy file. Whatever is accepted names an exact identity,
    derived from its repository, workflow and ref, under GitHub Actions'
    issuer -- never a pattern."""
    import tempfile as _tf
    sys.path.insert(0, str(ROOT / "tools"))
    import supply_chain as SC
    with _tf.TemporaryDirectory() as d:
        f = Path(d) / "p.json"
        f.write_bytes(data)
        p = SC.load_policy(f)
    want = f"{p['source_repository']}/{p['workflow_path']}@{p['ref']}"
    if p["signer_identity"] != want or "*" in p["signer_identity"]:
        raise Accepted("a signer identity that is not exact")
    if p["oidc_issuer"] != "https://token.actions.githubusercontent.com":
        raise Accepted("another issuer")
    return p


def _sbom(data: bytes):
    """An SBOM as verify reads it. One with no problems names exactly the
    locked environments' packages -- the same triples, no more, no less."""
    sys.path.insert(0, str(ROOT / "tools"))
    import supply_chain as SC
    doc = json.loads(data.decode("utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("not an object")
    probs = SC.sbom_problems(doc, ROOT)

    def triples(d):
        return {(c["name"], c["version"],
                 json.dumps(c.get("properties"), sort_keys=True))
                for c in d.get("components", [])}
    if not probs and triples(doc) != triples(SC.sbom(ROOT)):
        raise Accepted("an SBOM naming other packages")
    return probs


def _hdf5_seed() -> bytes:
    import tempfile as _tf
    from scientific import hdf5_bundle as H
    from scientific.models.slab_transient import SlabTransientModel
    b = SlabTransientModel().run({"L_m": 0.05, "k_W_m_K": 15.0,
                                  "rho_c_J_m3_K": 3.6e6, "q_W_m3": 2.0e5,
                                  "h_W_m2_K": 50.0, "T_inf_K": 300.0,
                                  "T0_K": 300.0, "t_end_s": 600.0})
    with _tf.TemporaryDirectory() as d:
        f = Path(d) / "b.h5"
        H.write(f, b)
        return f.read_bytes()


def _hdf5_reader(data: bytes):
    """A result's HDF5 representation, read back. The reader holds an
    accepted file to the bundle digest it records; whatever it returns must
    also round-trip as a bundle."""
    import tempfile as _tf
    from scientific import hdf5_bundle as H
    from scientific.result import ResultBundle
    with _tf.TemporaryDirectory() as d:
        f = Path(d) / "x.h5"
        f.write_bytes(data)
        bundle, _artifacts, _links = H.read(f)
    again = ResultBundle.from_record(json.loads(json.dumps(
        bundle.to_record())))
    if again.digest() != bundle.digest():
        raise Accepted("a bundle that does not round-trip")
    return bundle


def _binding(data: bytes):
    """An idempotency binding as its ledger replays it: the actor and the
    position from the event, everything else from a payload nobody vouched
    for (AUD-188)."""
    from agent_substrate.idempotency import binding_from_record
    rec = json.loads(data.decode("utf-8", "surrogateescape"))
    return binding_from_record(rec, actor="fuzz", seq=1)


def _inference_response(data: bytes):
    """A provider's answer, as the gateway parses it before anything reads
    it (AUD-188). The bytes are the model's."""
    from agent_substrate.inference import parse_response
    return parse_response(data)


def _role_registry(data: bytes):
    """A role registry file's bytes (AUD-188)."""
    from agent_substrate.roles import RoleRegistry
    return RoleRegistry.from_bytes(data)


def _stat_line(data: bytes):
    """A /proc/<pid>/stat line, as the host identity reads a start time
    (AUD-188)."""
    from agent_substrate.hostid import parse_stat_start_ticks
    return parse_stat_start_ticks(data.decode("utf-8", "surrogateescape"))


def _seed(record) -> bytes:
    return json.dumps(record).encode()


#: Every record reader of the substrate, and the target that reaches it
#: (AUD-188). tests/test_agent_fuzz.py finds the readers in the code -- a
#: function named ..._from_record or parse_..., and a class's from_record,
#: from_bytes or from_document -- and asks that each is named here, that
#: its target exists, and that the target's seed reaches it. A reader added
#: without a target fails that test rather than going unfuzzed.
READERS = {
    "agents.py:identity_from_record": "identity",
    "agents.py:message_from_record": "message",
    "agents.py:escalation_from_record": "escalation",
    "archive.py:Segment.from_record": "archive_segment",
    "capability.py:capability_from_record": "capability",
    "context.py:manifest_from_record": "context_manifest",
    "hostid.py:parse_stat_start_ticks": "stat_line",
    "hostid.py:Presence.from_record": "process_identity",
    "hostid.py:ProcessIdentity.from_record": "process_identity",
    "idempotency.py:binding_from_record": "idempotency_binding",
    "inference.py:parse_response": "inference_response",
    "memory.py:entry_from_record": "memory",
    "netauth.py:parse_target": "url",
    "netauth.py:service_from_record": "service_contract",
    "netauth.py:grant_from_record": "egress_grant",
    "netauth.py:request_from_record": "egress_request",
    "netauth.py:target_from_record": "egress_request",
    "policy.py:document_from_record": "policy",
    "principals.py:KeyRegistry.from_bytes": "key_registry",
    "principals.py:KeyRegistry.from_document": "key_registry",
    "projection.py:ReducerIdentity.from_record": "reducer_identity",
    "roles.py:RoleRegistry.from_bytes": "role_registry",
    "roles.py:RoleRegistry.from_document": "role_registry",
    "scheduler.py:job_from_record": "job",
    "secrets.py:grant_from_record": "secret_grant",
    "witness.py:Checkpoint.from_record": "witness_checkpoint",
    "witness.py:Cosignature.from_record": "witness_cosignature",
    "witness.py:TreeCheckpoint.from_record": "tree_checkpoint",
}


def _targets() -> dict:
    """name -> (callable, declared refusal exceptions, seed inputs)."""
    from agent_substrate.agents import (
        AgentError, escalation_from_record, identity_from_record,
        message_from_record,
    )
    from agent_substrate.capability import (
        CapabilityError, capability_from_record,
    )
    from agent_substrate.canonical import CanonicalizationError
    from agent_substrate.checkpoint import CheckpointError
    from agent_substrate.context import ContextError, manifest_from_record
    from agent_substrate.events import EventLogError
    from agent_substrate.evidence import EvidenceError
    from agent_substrate.memory import MemoryError_, entry_from_record
    from agent_substrate.safeio import SafeIOError
    from agent_substrate.netauth import NetworkError, grant_from_record
    from agent_substrate.policy import PolicyError, document_from_record
    from agent_substrate.scheduler import SchedulerError, job_from_record
    # The record readers that had no target (AUD-188).
    from agent_substrate.archive import ZERO_DIGEST, ArchiveError, Segment
    from agent_substrate.hostid import ProcessIdentity
    from agent_substrate.idempotency import IdempotencyError
    from agent_substrate.netauth import request_from_record
    from agent_substrate.netauth import service_from_record
    from agent_substrate.projection import ReducerIdentity
    from agent_substrate.roles import SCHEMA as ROLE_SCHEMA
    from agent_substrate.roles import RoleError
    from agent_substrate.secrets import SecretError
    from agent_substrate.secrets import grant_from_record as secret_grant
    from agent_substrate.witness import (
        Checkpoint, Cosignature, TreeCheckpoint, WitnessError,
    )

    #: Every target may also raise these: a malformed byte string is not JSON
    #: and is not valid UTF-8, and saying so is a refusal like any other.
    #: TypeError and KeyError are not among them (AUD-176). A parser that
    #: raises one has met a value it never checked: a crash, in a place
    #: nobody chose. Declared here, they made every such crash a refusal.
    common = (ValueError, UnicodeDecodeError, json.JSONDecodeError)

    return {
        "attestations": (_attestation_file, (),
                         [_genuine_history()["seed"],
                          _genuine_history()["seed"] + b'{"seq": 3, "ev',
                          b'{"abort": "' + b"a" * 64 + b'", "seq": 9}\n',
                          b"[" * 100_000 + b"\n"]),
        "key_registry": (_key_registry, (_auth_error(),),
                         [_registry_seed(), b"[" * 100_000]),
        "cpuinfo": (_cpuinfo, (),
                    [b"processor\t: 0\nvendor_id\t: GenuineIntel\n"
                     b"flags\t\t: fpu sse sse2 avx avx2 avx512f\n",
                     b"processor\t: 0\nFeatures\t: fp asimd sve\n"
                     b"CPU part\t: 0xd0c\n"]),
        "proc_maps": (_proc_maps, (),
                      [b"7f0-7f1 r-xp 0 08:01 1 /usr/lib/libm.so.6\n"
                       b"7f2-7f3 r--p 0 00:00 0 [vdso]\n"]),
        "events": (_log_reader, (EventLogError,) + common,
                   [b'{"seq":0,"event_id":"a","wall_time":1.0,"actor":"a",'
                    b'"action":"record.create","target":"t","payload":{},'
                    b'"prev_hash":"' + b"0" * 64 + b'","hash":"' + b"1" * 64
                    + b'","canonical_form_version":1}\n',
                    # nesting past the parser, as the attestation reader
                    # and the key registry are seeded (AUD-050)
                    b"[" * 100_000 + b"\n"]),
        "log_head": (_head_reader, (EventLogError,) + common,
                     [b'{"seq": 3, "head_hash": "' + b"a" * 64 + b'"}',
                      b"[" * 100_000]),
        "checkpoint": (_checkpoint_reader, (CheckpointError,) + common,
                       [b'{"seq": 1, "head_hash": "' + b"b" * 64
                        + b'", "state_digest": null}',
                        b"[" * 100_000]),
        "evidence_name": (_evidence_name, (EvidenceError,) + common,
                          [b"c" * 64, b"../../etc/passwd", b""]),
        "capability": (_record_target(capability_from_record),
                       (CapabilityError,) + common,
                       [json.dumps({
                           "capability_id": "c1", "subject": "w",
                           "action": "WRITE_PATHS", "task_id": "t",
                           "tool_id": "", "scope": ["verification/stage10"],
                           "issued_seq": 0,
                           "expires_after_seq": -1}).encode()]),
        "policy": (_record_target(document_from_record),
                   (PolicyError,) + common,
                   [json.dumps({
                       "policy_id": "p", "version": 1, "description": "",
                       "rules": [{"rule_id": "r", "effect": "ALLOW",
                                  "actions": ["*"], "subjects": ["*"],
                                  "roles": ["*"], "resources": ["*"],
                                  "reason": ""}]}).encode()]),
        "policy_decision": (
            _policy_decision, (PolicyError, EventLogError) + common,
            [json.dumps({
                "decision": {
                    "allowed": True, "policy_id": "p", "version": 1,
                    "policy_digest": "d" * 64, "rule_id": "r",
                    "effect": "ALLOW",
                    "request": {"action": "act", "subject": "s",
                                "role": "WORKER", "resource": "r",
                                "task_id": "", "attributes": {}},
                    "reason": "", "obligations": ["record_evidence"],
                    "at_seq": -1},
                "decision_digest": "e" * 64}).encode()]),
        "capability_chain": (
            _capability_chain, (CapabilityError, EventLogError) + common,
            [json.dumps({
                "task_id": "t1", "capability_id": "c2", "subject": "helper",
                "action": "READ_PATHS", "tool_id": "",
                "scope": ["verification/stage10"], "issued_seq": 2,
                "expires_after_seq": -1,
                "parent_id": "root-cap"}).encode()]),
        "job": (_record_target(job_from_record), (SchedulerError,) + common,
                [json.dumps({"job_id": "j", "work_digest": "d" * 64,
                             "submitter": "s", "priority": 9,
                             "state": "WAITING"}).encode()]),
        "memory": (_record_target(entry_from_record),
                   (MemoryError_,) + common,
                   [json.dumps({"memory_id": "m", "text": "t",
                                "author": "a"}).encode()]),
        "identity": (_record_target(identity_from_record),
                     (AgentError,) + common,
                     [json.dumps({"agent_id": "a", "instance_id": "i",
                                  "kind": "AGENT",
                                  "roles": ["PROPOSER"]}).encode()]),
        "message": (_record_target(message_from_record),
                    (AgentError,) + common,
                    [json.dumps({"message_id": "m", "sender_instance": "i",
                                 "recipient_agent": "a", "task_id": "t",
                                 "subject": "s",
                                 "body_digest": "e" * 64}).encode()]),
        "escalation": (_record_target(escalation_from_record),
                       (AgentError,) + common,
                       [json.dumps({"escalation_id": "e", "task_id": "t",
                                    "question": "q?", "raised_by": "p",
                                    "options": ["y", "n"]}).encode()]),
        "egress_grant": (_record_target(grant_from_record),
                         (NetworkError,) + common,
                         [json.dumps({
                             "grant_id": "g", "subject": "s", "task_id": "t",
                             "tool_id": "x", "schemes": ["https"],
                             "hosts": ["api.example.com"], "ports": [443],
                             "methods": ["GET"]}).encode()]),
        "context_manifest": (_record_target(manifest_from_record),
                             (ContextError,) + common,
                             [json.dumps({
                                 "task_id": "t", "purpose": "p",
                                 "items": [], "omissions": [],
                                 "budget_bytes": 10, "used_bytes": 0,
                                 "policy_identity": "", "policy_digest": "",
                                 "at_seq": 1}).encode()]),
        "read_path": (_read_path, (SafeIOError,) + common,
                      [b"a/b.txt", b"../../etc/passwd", b"/etc/passwd",
                       b"a//b", b"a/./b", b".", b"", b"a\x00b"]),
        "read_beneath": (_read_beneath,
                         (SafeIOError, FileNotFoundError) + common,
                         [b"f.txt", b"../f.txt", b"missing", b"f.txt/x"]),
        "url": (_url_target, (NetworkError,) + common,
                [b"https://api.example.com/v1",
                 b"https://user@evil.test/", b"http://[::1]:80/x"]),
        "host_match": (_host_match, common,
                       [b"*.example.comsub.example.com"]),
        "redaction": (_redactor, common,
                      [b"a-secret-value-long-enough in a line"]),
        "canonical": (_canonical, (CanonicalizationError,) + common,
                      [b'{"a": 1, "b": [1, 2, {"c": null}]}']),
        "scheduler_sequence": (
            _scheduler_sequence, common + (OSError,),
            [bytes([0, 1, 2, 3]), bytes([0, 1, 2, 5, 1, 2, 3]),
             bytes([7, 8, 0, 1, 2, 6]), bytes(range(10))]),
        "rag_index": (_rag_index, common + (OSError,),
                      [b'{"schema_version": 1, "chunks": []}']),
        # the harness completion programme's parsers
        "proposal_envelope": (_proposal_envelope,
                              (_proposal_refused(),) + common,
                              [_envelope_seed(), b"{}", b"[]"]),
        "harness_status_document": (_harness_status_document, common,
                                    [b"{}", b"not json"]),
        "fmu_description": (_fmu_description, (_fmu_refused(),) + common,
                            [_fmu_description_seed()]),
        "supply_chain_policy": (_supply_chain_policy,
                                (_sc_refused(),) + common,
                                [(ROOT / "docs" / "supply_chain_ci_policy"
                                  ".json").read_bytes()]),
        "sbom": (_sbom, common, [b'{"bomFormat": "CycloneDX", '
                                 b'"specVersion": "1.5", "components": []}']),
        "hdf5_bundle": (_hdf5_reader, (_hdf5_refused(), OSError) + common,
                        [_hdf5_seed()]),
        # The record readers that had no target (AUD-188). READERS above
        # names which target reaches which reader.
        "secret_grant": (_record_target(secret_grant),
                         (SecretError,) + common,
                         [_seed({"grant_id": "g", "subject": "w",
                                 "task_id": "t", "tool_id": "x",
                                 "secret_id": "s", "purposes": ["read"],
                                 "issued_seq": 0,
                                 "expires_after_seq": -1})]),
        "service_contract": (_record_target(service_from_record),
                             (NetworkError,) + common,
                             [_seed({"service_id": "svc",
                                     "hosts": ["api.example.com"],
                                     "operations": [{"method": "GET",
                                                     "path": "/v1"}],
                                     "quota_per_task": 5,
                                     "description": ""})]),
        # A request read back from an egress record, and the destination in
        # it, before replay decides it again (AUD-202).
        "egress_request": (_record_target(request_from_record),
                           (NetworkError,) + common,
                           [_seed({"actor": "w", "task_id": "t1",
                                   "tool_id": "x",
                                   "target": {"scheme": "https",
                                              "host": "api.example.com",
                                              "port": 443, "path": "/v1",
                                              "method": "GET",
                                              "direction": "EGRESS",
                                              "literal_address": None},
                                   "resolved_address": None}),
                            _seed({"actor": "w", "task_id": "t1",
                                   "tool_id": "x",
                                   "target": {"scheme": "https",
                                              "host": "10.0.0.7",
                                              "port": 8443, "path": "/",
                                              "method": "POST",
                                              "direction": "EGRESS",
                                              "literal_address": "10.0.0.7",
                                              "has_query": True},
                                   "resolved_address": "10.0.0.7"})]),
        "idempotency_binding": (_binding, (IdempotencyError,) + common,
                                [_seed({"key": "k", "tool_id": "t",
                                        "request_digest": "a" * 64,
                                        "task_id": "t1", "job_id": "",
                                        "bound_seq": 1})]),
        "inference_response": (_inference_response,
                               (_proposal_refused(),) + common,
                               [_seed({"kind": "NOTE", "model": "m",
                                       "provider": "p", "rationale": "r",
                                       "request": {}})]),
        "role_registry": (_role_registry, (RoleError,) + common,
                          [_seed({"schema": ROLE_SCHEMA,
                                  "registry_version": 1,
                                  "key_registry": None, "grants": []})]),
        "reducer_identity": (_record_target(ReducerIdentity.from_record),
                             common,
                             [_seed({"projection_kind": "authority_store",
                                     "reducer_id": "r",
                                     "reducer_version": 1,
                                     "reducer_digest": None,
                                     "projection_schema_version": 5})]),
        "archive_segment": (_record_target(Segment.from_record),
                            (ArchiveError,) + common,
                            [_seed({"start": 0, "end": 1, "digest": "a" * 64,
                                    "frontier": [], "root": "b" * 64,
                                    "prev_hash": ZERO_DIGEST,
                                    "last_hash": "c" * 64})]),
        "process_identity": (_record_target(ProcessIdentity.from_record),
                             common,
                             [_seed({"pid": 7, "pgid": 7,
                                     "host_boot_id": "b", "start_ticks": 9,
                                     "machine_id": "m", "pid_namespace": "n",
                                     "held": {"device": 1, "inode": 2,
                                              "byte": 3}})]),
        "stat_line": (_stat_line, common,
                      [b"7 (a) b) S 1 7 7 0 -1 4194304 1 0 0 0 0 0 0 0 20 0 "
                       b"1 0 4242 1 1 1"]),
        "witness_checkpoint": (_record_target(Checkpoint.from_record),
                               (WitnessError,) + common,
                               [_seed({"origin": "log/" + "a" * 64,
                                       "seq": 3, "head": "b" * 64})]),
        "witness_cosignature": (_record_target(Cosignature.from_record),
                                (WitnessError,) + common,
                                [_seed({"witness_id": "w", "time": 1,
                                        "signature": "00",
                                        "checkpoint": {
                                            "origin": "log/" + "a" * 64,
                                            "seq": 3, "head": "b" * 64}})]),
        "tree_checkpoint": (_record_target(TreeCheckpoint.from_record),
                            (WitnessError,) + common,
                            [_seed({"origin": "log/" + "a" * 64, "size": 3,
                                    "root": "b" * 64})]),
    }


# ---- coverage feedback ---------------------------------------------------
#
# WHY A RANDOM FUZZER PLATEAUS
#
# Random mutation reaches a deep parser state by luck, and the luck runs out
# fast: past the first few branches the probability that an unguided mutation
# lands on the byte pattern which opens the next one is negligible. So a
# campaign of ten thousand random cases explores roughly what a campaign of
# five hundred did, and reports the same "no findings" with the same
# confidence. R50 named this as the gap it was.
#
# Feedback closes it in the standard way: run each case with line coverage
# on, and KEEP the inputs that reached somewhere new. The next mutation
# starts from one of those rather than from a seed, so progress compounds.
#
# WHY THIS IS AFFORDABLE
#
# sys.monitoring (PEP 669) charges only for the code objects that stay
# instrumented, and the callback returns DISABLE for every file outside
# agent_substrate -- permanently, per instruction. Measured cost on this suite:
# 1.3x, against roughly 30x for sys.settrace. A tracer nobody can afford to
# leave on is a tracer that gets switched off.

#: Which sys.monitoring tool slot to claim. 0-5 are free for tools; the
#: profiler and debugger ids are avoided so a run under either still works.
_TOOL_ID = 3

#: Inputs kept per target. Bounded because a corpus that grows without limit
#: makes each later case slower to choose from and the campaign's cost
#: depend on its own history.
MAX_CORPUS_PER_TARGET = 64

#: How often a case starts from a DECLARED SEED rather than from something
#: the campaign kept. See the comment at the selection site: without this
#: the corpus dilutes the seeds and guided coverage falls below unguided.
SEED_SHARE = 0.5


#: Features a TARGET declares interesting, unioned with line coverage to
#: form a case's signature.
#:
#: WHY LINES ARE NOT ENOUGH FOR A STATE MACHINE
#:
#: Line coverage over these parsers saturates in a few hundred random cases:
#: measured, the sequence target reaches 1538 lines from its seeds alone and
#: feedback on that signal made coverage very slightly WORSE, because the
#: kept corpus dilutes the seeds while telling the fuzzer nothing new. The
#: interesting thing about a sequence is not which lines ran but which
#: (state, operation, outcome) triples were attempted, and no line coverage
#: can see the difference between dispatching a READY job and dispatching a
#: CANCELLED one -- both run the same lines and one of them is the case that
#: matters.
_FEATURES: set = set()


def feature(item) -> None:
    """Declare that this case reached something worth keeping an input for."""
    _FEATURES.add(item)


def _take_features() -> frozenset:
    global _FEATURES
    out = frozenset(_FEATURES)
    _FEATURES = set()
    return out


#: Where coverage is counted: the substrate, and the scientific core, whose
#: parsers read what the host says about itself (``cpuinfo``, ``proc_maps``).
_COVERED = ("agent_substrate", f"{os.sep}scientific{os.sep}")


class Coverage:
    """Line coverage inside ``agent_substrate`` and ``scientific``, collected
    per case.

    Falls back to collecting NOTHING when sys.monitoring is unavailable or
    its tool slot is taken -- and says so rather than reporting an empty
    coverage set as though the code executed nothing, which would make the
    guidance silently random again.
    """

    def __init__(self):
        self.available = False
        self.reason = ""
        self._hits: set = set()
        # the module, where this build has one: its API is the runtime's
        self._mon: Any = getattr(sys, "monitoring", None)
        if self._mon is None:                     # pragma: no cover
            self.reason = "sys.monitoring is not available on this build"
            return
        try:
            self._mon.use_tool_id(_TOOL_ID, "harness-fuzz")
        except ValueError as exc:                 # pragma: no cover
            self.reason = f"tool id {_TOOL_ID} is in use: {exc}"
            return
        self._mon.register_callback(
            _TOOL_ID, self._mon.events.LINE, self._line)
        self.available = True

    def _line(self, code, line):
        if not any(pkg in code.co_filename for pkg in _COVERED):
            # DISABLE is permanent for this instruction until events are
            # restarted, which is exactly what makes the cost bearable.
            return self._mon.DISABLE
        self._hits.add((code.co_filename, line))
        return None

    def start(self) -> None:
        if self.available:
            self._mon.set_events(_TOOL_ID, self._mon.events.LINE)

    def stop(self) -> None:
        if self.available:
            self._mon.set_events(_TOOL_ID, 0)

    def take(self) -> frozenset:
        """The lines hit since the last call, and reset."""
        hits = frozenset(self._hits)
        self._hits = set()
        return hits

    def close(self) -> None:
        if self.available:
            self.stop()
            self._mon.free_tool_id(_TOOL_ID)
            self.available = False


# ---- mutation ------------------------------------------------------------
def _mutate(rng: random.Random, seed: bytes) -> bytes:
    """One mutation of ``seed``. Bounded by construction."""
    data = bytearray(seed)
    how = rng.randrange(11)
    if not data:
        data = bytearray(b"{}")
    if how == 0:                                    # bit flip
        i = rng.randrange(len(data))
        data[i] ^= 1 << rng.randrange(8)
    elif how == 1:                                  # truncate
        data = data[:rng.randrange(len(data) + 1)]
    elif how == 2:                                  # duplicate a slice
        i = rng.randrange(len(data))
        j = min(len(data), i + rng.randrange(1, 64))
        data[i:i] = data[i:j]
    elif how == 3:                                  # insert control bytes
        i = rng.randrange(len(data) + 1)
        data[i:i] = bytes(rng.randrange(256)
                          for _ in range(rng.randrange(1, 16)))
    elif how == 4:                                  # very long field
        data += b'"' + b"A" * rng.randrange(1, 4096) + b'"'
    elif how == 5:                                  # nesting
        depth = rng.randrange(1, 200)
        data = bytearray(b"[" * depth + b"1" + b"]" * depth)
    elif how == 6:                                  # type confusion
        try:
            obj = json.loads(bytes(data).decode("utf-8", "surrogateescape"))
        except Exception:                           # noqa: BLE001
            obj = {}
        if isinstance(obj, dict) and obj:
            key = rng.choice(sorted(obj))
            obj[key] = rng.choice(
                [None, [], {}, True, -1, 10 ** 20, "", "\x00", 1.5,
                 [[]] * 5])
        data = bytearray(json.dumps(obj).encode())
    elif how == 7:                                  # unicode and nulls
        data += rng.choice([b"\x00", b"\xff\xfe", "‮".encode(),
                            "\ud800".encode("utf-8", "surrogatepass")])
    elif how == 8:                                  # traversal-shaped strings
        data += rng.choice([b"../", b"..\\", b"%2e%2e%2f", b"/etc/passwd",
                            b"\x00/etc/passwd"])
    elif how == 9:                                  # base64-ish noise
        data += base64.b64encode(bytes(rng.randrange(256)
                                       for _ in range(rng.randrange(1, 64))))
    else:                                           # empty
        data = bytearray()
    return bytes(data[:MAX_INPUT_BYTES])


# ---- the campaign --------------------------------------------------------
def run_case(name: str, fn, declared, data: bytes) -> dict | None:
    """Run one case. Returns a finding, or None when the target behaved."""
    try:
        with _Deadline(CASE_TIMEOUT_S):
            fn(data)
    except Hung as exc:
        return {"target": name, "kind": HUNG, "detail": str(exc),
                "input_b64": base64.b64encode(data).decode()}
    except Accepted as exc:
        return {"target": name, "kind": ACCEPTED, "detail": str(exc),
                "input_b64": base64.b64encode(data).decode()}
    except declared:
        return None                                 # a refusal: correct
    except RecursionError:
        # Bounded by the interpreter rather than by the target. Reported so a
        # parser that recurses on attacker-controlled nesting is visible.
        return {"target": name, "kind": CRASHED,
                "detail": "RecursionError: nesting is bounded by the "
                          "interpreter, not by this parser",
                "input_b64": base64.b64encode(data).decode()}
    except MemoryError:                             # pragma: no cover
        return {"target": name, "kind": CRASHED, "detail": "MemoryError",
                "input_b64": base64.b64encode(data).decode()}
    except BaseException as exc:                    # noqa: BLE001 - the point
        return {"target": name, "kind": CRASHED,
                "detail": f"{type(exc).__name__}: {exc}",
                "input_b64": base64.b64encode(data).decode(),
                "traceback": traceback.format_exc(limit=4)}
    return None


def campaign(*, cases: int, seed: int, only: str | None = None,
             guided: bool = True) -> tuple:
    """Run a bounded campaign. Returns (findings, cases_run, stats).

    With ``guided``, each case runs under line coverage and any input that
    reached a line no earlier case reached is kept and mutated from. The
    corpus starts as the declared seeds, so an unguided run is the same
    campaign with the feedback switched off -- which is how the two are
    compared rather than asserted about.
    """
    rng = random.Random(seed)
    targets = _targets()
    if only:
        if only not in targets:
            raise SystemExit(
                f"unknown target {only!r}; known: {sorted(targets)}")
        targets = {only: targets[only]}
    findings: list = []
    run = 0
    names = sorted(targets)
    cov = Coverage()
    corpus = {n: list(targets[n][2]) for n in names}
    reached: dict = {n: set() for n in names}
    feats: dict = {n: set() for n in names}
    kept = 0
    # Captured BEFORE the close in the finally below, which sets available
    # to False. Reading it afterwards reported every guided campaign as
    # unguided -- a status field describing the state of the machinery
    # rather than the state of the run.
    measuring = cov.available
    # Feedback is possible whenever there is ANY signal: line coverage, or a
    # target's own declared features. A target that reports features can be
    # guided on a build where sys.monitoring is unavailable.
    was_guided = bool(guided)
    unavailable = cov.reason if not measuring else ""
    try:
        if measuring:
            cov.start()
        for i in range(cases):
            name = names[i % len(names)]
            fn, declared, seeds = targets[name]
            # HALF THE TIME, START FROM A DECLARED SEED.
            #
            # The first version of this loop chose uniformly from the whole
            # corpus, and measured WORSE than no guidance at all: within a
            # few hundred cases the corpus held ninety mutated inputs and
            # three seeds, so a valid record was the parent two per cent of
            # the time and every case was mutating something already broken.
            # Coverage went DOWN. Keeping the seeds in play is what makes
            # the feedback compound instead of drift.
            if corpus[name] and rng.random() >= SEED_SHARE:
                parent = rng.choice(corpus[name])
            else:
                parent = rng.choice(seeds)
            data = _mutate(rng, parent)
            run += 1
            if measuring:
                cov.take()                        # discard anything pending
            _take_features()
            found = run_case(name, fn, declared, data)
            lines = cov.take() if measuring else frozenset()
            marks = _take_features()
            if lines or marks:
                new_signal = ((lines - reached[name])
                              | (marks - feats[name]))
                reached[name] |= lines
                feats[name] |= marks
                if new_signal:
                    # Both signals are MEASURED either way; only the
                    # feedback is switched off. Measuring one arm and not
                    # the other would make the comparison between them
                    # meaningless, which is the whole reason --no-guidance
                    # exists.
                    if guided and len(corpus[name]) < MAX_CORPUS_PER_TARGET:
                        corpus[name].append(data)
                        kept += 1
            if found is not None:
                found["seed"] = seed
                findings.append(found)
    finally:
        cov.close()
    stats = {
        "guided": bool(was_guided),
        "guidance_unavailable": unavailable,
        "lines_reached": sum(len(v) for v in reached.values()),
        "features_reached": sum(len(v) for v in feats.values()),
        "inputs_kept": kept,
        "targets": len(names),
    }
    return findings, run, stats


def corpus_name(finding: dict) -> str:
    """The file a finding is kept in: the same for the same input, in any
    process."""
    kept = hashlib.sha256(finding["input_b64"].encode()).hexdigest()[:8]
    return f"{finding['target']}-{finding['kind'].lower()}-{kept}.json"


def replay_corpus(corpus: Path) -> list:
    """Re-run every committed regression input. Any finding is a failure."""
    targets = _targets()
    findings: list = []
    for path in sorted(corpus.glob("*.json")):
        case = json.loads(path.read_text(encoding="utf-8"))
        name = case["target"]
        if name not in targets:
            findings.append({"target": name, "kind": CRASHED,
                             "detail": f"{path.name}: unknown target"})
            continue
        fn, declared, _ = targets[name]
        data = base64.b64decode(case["input_b64"])
        found = run_case(name, fn, declared, data)
        if found is not None:
            found["corpus_file"] = path.name
            findings.append(found)
    return findings


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cases", type=int, default=400)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--target", default=None)
    ap.add_argument("--corpus", type=Path,
                    default=ROOT / "tests" / "fuzz_corpus")
    ap.add_argument("--replay-only", action="store_true")
    ap.add_argument("--no-guidance", action="store_true",
                    help="run without coverage feedback, for comparison")
    ap.add_argument("--min-lines", type=int, default=0,
                    help="fail if the campaign reached fewer lines than this")
    ap.add_argument("--min-features", type=int, default=0,
                    help="fail if it reached fewer state transitions")
    ap.add_argument("--save", action="store_true",
                    help="write new findings into the corpus directory")
    args = ap.parse_args()

    args.corpus.mkdir(parents=True, exist_ok=True)
    print(f"replaying corpus: {args.corpus}")
    regressions = replay_corpus(args.corpus)
    for f in regressions:
        print(f"  REGRESSION {f['kind']:8s} {f['target']}: {f['detail']}")
    if not regressions:
        n = len(list(args.corpus.glob("*.json")))
        print(f"  {n} corpus case(s), none a finding again")

    findings: list = []
    if not args.replay_only:
        seed = args.seed if args.seed is not None else random.randrange(2**31)
        print(f"\ncampaign: {args.cases} cases, seed {seed}")
        findings, run, stats = campaign(cases=args.cases, seed=seed,
                                        only=args.target,
                                        guided=not args.no_guidance)
        print(f"  {run} case(s) run over "
              f"{len(_targets()) if not args.target else 1} target(s)")
        if stats["guided"]:
            print(f"  coverage-guided: {stats['lines_reached']} line(s) "
                  f"and {stats['features_reached']} state-transition "
                  f"feature(s) reached, {stats['inputs_kept']} input(s) kept")
        elif stats["lines_reached"] or stats["features_reached"]:
            print(f"  UNGUIDED: {stats['lines_reached']} line(s) and "
                  f"{stats['features_reached']} state-transition feature(s) "
                  "reached, feedback off (measured for comparison only)")
        elif stats["guidance_unavailable"]:
            print("  coverage guidance UNAVAILABLE "
                  f"({stats['guidance_unavailable']}); this campaign was "
                  "random, and says so rather than reporting guided cases "
                  "it did not run")
        for f in findings:
            print(f"  {f['kind']:8s} {f['target']}: {f['detail']}")
            if args.save:
                name = corpus_name(f)
                (args.corpus / name).write_text(
                    json.dumps(f, indent=2, sort_keys=True), encoding="utf-8")
                print(f"           saved as {name}")
        if not findings:
            print("  no findings")

        # THE ANTI-VACUITY FLOOR, AND WHY A FUZZER NEEDS ONE.
        #
        # "no findings" is the same sentence whether the campaign exercised
        # the whole package or nothing at all: a target that raises at
        # import, a mutation operator that started returning b"", a refusal
        # tuple widened until every case is "correctly refused" -- each of
        # those turns this tool into a green tick over an empty run. The
        # floors make the campaign state how much it actually reached and
        # fail when that collapses.
        if args.min_lines and stats["lines_reached"] < args.min_lines:
            print(f"  FLOOR: reached {stats['lines_reached']} line(s), "
                  f"below the required {args.min_lines}. A campaign that "
                  "stopped reaching the code is not a campaign that found "
                  "nothing")
            return 1
        if args.min_features and stats["features_reached"] < args.min_features:
            print(f"  FLOOR: reached {stats['features_reached']} state "
                  f"transition(s), below the required {args.min_features}")
            return 1

    return 1 if (regressions or findings) else 0


if __name__ == "__main__":
    raise SystemExit(main())
