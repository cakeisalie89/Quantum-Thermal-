"""AI proposes, the harness decides: the ingress boundary, tried from both
sides.

From the front: a proposal is parsed under a closed schema, refused for
every field a proposer could use to claim authority, carries no
credential, and is content-addressed. From behind: once received it is a
record in the log (written by the ingress, never by the agent), it reaches
execution only through the governed path with its own agent as submitter,
and that agent can do nothing a proposer cannot -- decide, verify, sign as
a verifier, execute the check, or write outside governed execution. The
second reader reads every receipt again under rules restated in its own
words.
"""
from __future__ import annotations

import copy
import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent_substrate import proposals as PR  # noqa: E402
from agent_substrate import reconstruct as rc  # noqa: E402
from agent_substrate.agents import (  # noqa: E402
    AgentRole, IdentityError, PrincipalKind, identity,
)
from agent_substrate.authority import Role, State, TransitionError  # noqa: E402
from agent_substrate.canonical import canonical_bytes, digest  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.governed_model import (  # noqa: E402
    CHECK_WORKER_ID, REVIEWER_ID, GovernedModelRuns, ModelRunRefused,
)
from agent_substrate.store import StoreError  # noqa: E402

WS = "verification/stage10/_pytest_proposals"
FIXTURE = ROOT / "integrations" / "proposals" / "recorded_fixture.jsonl"
FIXTURE_TEXT = FIXTURE.read_text(encoding="utf-8")
AGENT = "ai-proposer-fixture"


def _context(hits=None):
    hits = hits if hits is not None else [{
        "path": "STACK.md", "line_start": 1, "line_end": 3,
        "source_sha256": digest("STACK.md"), "text": "reviewed text",
        "evidence_status": PR.EVIDENCE_STATUS}]
    return PR.assemble_context("slab", retrieve=lambda q, k: {"hits": hits})


def _ingress(log, **over):
    """An ingress that can ask what a cited source is now: what
    :func:`_context` says of its one hit."""
    return PR.ProposalIngress(log, **{"source_digest": digest, **over})


def _responses():
    return list(PR.RecordedFixtureAdapter(FIXTURE_TEXT).responses({}))


def _record(i=0, **over):
    rec = PR.envelope(_responses()[i], context=_context(), agent_id=AGENT,
                      adapter=PR.RecordedFixtureAdapter(FIXTURE_TEXT))
    rec.update(over)
    return PR.seal(rec) if "proposal_id" not in over else rec


# ------------------------------------------------------------------ schema

def test_every_fixture_response_makes_a_valid_envelope():
    for i, _ in enumerate(_responses()):
        env = PR.ProposalEnvelope.parse(_record(i))
        assert env.record["authority"] == "NON_AUTHORITATIVE"
        assert env.proposal_id == PR.proposal_id_of(env.record)
        assert env.record["source"]["adapter"] == "recorded-fixture"


def test_the_id_is_the_content_and_cannot_be_chosen():
    rec = _record()
    rec["iteration"] = 0
    bad = dict(rec, proposal_id="prop-" + "0" * 64)
    with pytest.raises(PR.ProposalRefused, match="digest of the proposal"):
        PR.ProposalEnvelope.parse(bad)


def _mutated(path, value):
    rec = copy.deepcopy(_record())
    d = rec
    for k in path[:-1]:
        d = d[k]
    if value is KeyError:
        del d[path[-1]]
    else:
        d[path[-1]] = value
    return PR.seal(rec)


@pytest.mark.parametrize("path, value, why", [
    (("authority",), "AUTHORITATIVE", "never authoritative"),
    (("authority",), "VERIFIED", "never authoritative"),
    (("schema",), "proposal-envelope/0", "schema"),
    (("kind",), "APPEND_TRANSITION", "kind"),
    (("agent_id",), "", "agent_id"),
    (("source", "adapter"), "trusted-core", "adapter"),
    (("source", "secret"), "x", "unknown"),
    (("context", "digest"), "abc", "context.digest"),
    (("context", "retrieved"), [{"path": "/etc/passwd", "line_start": 1,
                                 "line_end": 1,
                                 "source_sha256": "0" * 64}], "relative"),
    (("context", "retrieved"), [{"path": "a.md", "line_start": 3,
                                 "line_end": 1,
                                 "source_sha256": "0" * 64}], "line range"),
    (("rationale_sha256",), "a rationale in clear", "digest"),
    (("parent_proposal_id",), "prop-" + "1" * 64, "iteration 0"),
    (("iteration",), 2, "iteration 0"),
    (("iteration",), True, "iteration"),
    (("created_by", "input_digest"), "x", "input_digest"),
    (("request", "model_id"), "../../etc", "not a name"),
    (("request", "parameters"), [1, 2], "parameters"),
    (("request", "extra"), 1, "unknown"),
    (("request",), KeyError, "missing"),
    (("timestamp",), "now", "unknown"),
])
def test_a_malformed_envelope_is_refused(path, value, why):
    with pytest.raises(PR.ProposalRefused, match=why):
        PR.ProposalEnvelope.parse(_mutated(path, value))


@pytest.mark.parametrize("start, end", [(True, True), (1, True), (True, 2)])
def test_a_citation_numbered_by_booleans_is_refused(start, end):
    """AUD-083. A line number is a number. bool is an int, so a citation at
    lines true..true was taken as line 1, in an envelope whose other
    numbers, the iteration and the inference's attempt, refuse a boolean."""
    with pytest.raises(PR.ProposalRefused, match="line range"):
        PR.ProposalEnvelope.parse(_mutated(("context", "retrieved"), [{
            "path": "a.md", "line_start": start, "line_end": end,
            "source_sha256": "0" * 64}]))


@pytest.mark.parametrize("key", ["status", "verdict", "verified",
                                 "signature", "evidence", "out_dir",
                                 "transition", "Promoted"])
def test_an_authority_bearing_key_anywhere_is_refused(key):
    rec = _record()
    rec["request"]["parameters"][key] = "VERIFIED"
    with pytest.raises(PR.ProposalRefused, match="cannot carry"):
        PR.ProposalEnvelope.parse(PR.seal(rec))


@pytest.mark.parametrize("secret", [
    "sk-ant-api03-" + "a" * 40, "Bearer " + "b" * 30,
    "-----BEGIN RSA PRIVATE KEY-----", "AKIA" + "C" * 16,
    "ghp_" + "d" * 36, "xoxb-" + "1" * 20])
def test_a_credential_is_refused_and_never_stored(secret, tmp_path):
    resp = dict(_responses()[2])
    resp["request"] = dict(resp["request"], question=f"use {secret}")
    with pytest.raises(PR.ProposalRefused, match="credential"):
        PR.envelope(resp, context=_context(), agent_id=AGENT,
                    adapter=PR.RecordedFixtureAdapter(FIXTURE_TEXT))
    log = EventLog(tmp_path / "log.jsonl")
    rec = _record(2)
    rec["request"]["question"] = f"use {secret}"
    with pytest.raises(PR.ProposalRefused):
        _ingress(log).receive(PR.seal(rec))
    assert secret not in (tmp_path / "log.jsonl").read_text() \
        if (tmp_path / "log.jsonl").exists() else True


@pytest.mark.parametrize("secret", [
    "sk-ant-api03-" + "a" * 40, "AKIA" + "C" * 16, "ghp_" + "d" * 36])
def test_a_credential_as_a_key_is_refused_and_never_stored(secret, tmp_path):
    """AUD-041. The credential test read every string a proposal holds but
    its keys, and a free-form map -- a model run's parameters -- takes any
    key: a credential written as one was sealed, received and appended to
    the log. The refusal does not repeat it."""
    rec = _record()
    rec["request"]["parameters"][secret] = 1.0
    with pytest.raises(PR.ProposalRefused, match="credential") as refused:
        PR.ProposalEnvelope.parse(PR.seal(rec))
    assert secret not in str(refused.value)
    log = EventLog(tmp_path / "log.jsonl")
    with pytest.raises(PR.ProposalRefused):
        _ingress(log).receive(PR.seal(rec))
    path = tmp_path / "log.jsonl"
    assert not path.exists() or secret not in path.read_text()


def test_non_json_oversized_and_deep_records_are_refused():
    rec = _record()
    rec["request"]["parameters"]["L_m"] = float("nan")
    with pytest.raises(PR.ProposalRefused):
        PR.ProposalEnvelope.parse(rec)
    rec = _record(2)
    rec["request"]["question"] = "x" * (PR.MAX_RECORD_BYTES + 1)
    with pytest.raises(PR.ProposalRefused):
        PR.ProposalEnvelope.parse(PR.seal(rec))
    deep: dict = {}
    d = deep
    for _ in range(PR.MAX_DEPTH + 2):
        d["a"] = {}
        d = d["a"]
    rec = _record()
    rec["request"]["parameters"]["nested"] = deep
    with pytest.raises(PR.ProposalRefused, match="deeper"):
        PR.ProposalEnvelope.parse(PR.seal(rec))
    with pytest.raises(PR.ProposalRefused):
        PR.ProposalEnvelope.parse(["not", "a", "record"])


def test_a_code_patch_is_a_digest_outside_authority():
    resp = {"kind": "CODE_PATCH", "provider": "any", "model": "any",
            "rationale": "r", "request": {"patch_sha256": "e" * 64,
                                          "files": ["scientific/x.py"],
                                          "summary": "s"}}
    env = PR.ProposalEnvelope.parse(PR.envelope(
        resp, context=_context(), agent_id=AGENT,
        adapter=PR.ExternalClientAdapter(lambda c: resp)))
    assert env.kind == "CODE_PATCH"
    resp["request"]["patch_sha256"] = "diff --git a b"
    with pytest.raises(PR.ProposalRefused, match="by digest"):
        PR.envelope(resp, context=_context(), agent_id=AGENT,
                    adapter=PR.ExternalClientAdapter(lambda c: resp))


# ---------------------------------------------------------------- adapters

def test_an_external_client_is_held_to_the_same_envelope():
    seen = {}

    def client(ctx):
        seen.update(ctx)
        return {"kind": "MODEL_RUN", "provider": "some-provider",
                "model": "some-model-2", "rationale": "because",
                "request": {"model_id": "thermal.rc2_network",
                            "model_version": "1.0.0", "parameters": {}}}
    ad = PR.ExternalClientAdapter(client)
    ctx = _context()
    [resp] = list(ad.responses(ctx))
    env = PR.ProposalEnvelope.parse(PR.envelope(resp, context=ctx,
                                                agent_id=AGENT, adapter=ad))
    assert env.record["source"] == {"adapter": "external-client",
                                    "provider": "some-provider",
                                    "model": "some-model-2"}
    assert set(seen) == {"query", "hits", "evidence_status"}
    assert seen["evidence_status"] == PR.EVIDENCE_STATUS


@pytest.mark.parametrize("resp", [
    {"kind": "MODEL_RUN", "provider": None, "model": None, "rationale": "r",
     "request": {"model_id": "m", "model_version": "1", "parameters": {}},
     "authority": "VERIFIED"},
    {"kind": "MODEL_RUN", "provider": None, "model": None, "rationale": "r",
     "request": {"model_id": "m", "model_version": "1",
                 "parameters": {"verified": True}}},
    "VERIFIED",
])
def test_a_client_claiming_authority_is_refused(resp):
    ad = PR.ExternalClientAdapter(lambda c: resp)
    with pytest.raises(PR.ProposalRefused):
        for r in ad.responses(_context()):
            PR.envelope(r, context=_context(), agent_id=AGENT, adapter=ad)


@pytest.mark.parametrize("rationale", ["r" * 20_001, None, ["r"]],
                         ids=["a text too long", "none", "a list"])
def test_a_rationale_is_a_text_of_a_bounded_length(rationale):
    resp = {"kind": "MODEL_RUN", "provider": None, "model": None,
            "rationale": rationale, "request": {
                "model_id": "m", "model_version": "1", "parameters": {}}}
    ad = PR.ExternalClientAdapter(lambda c: resp)
    with pytest.raises(PR.ProposalRefused, match="at most 20000 characters"):
        for r in ad.responses(_context()):
            PR.envelope(r, context=_context(), agent_id=AGENT, adapter=ad)


def test_the_trusted_core_names_no_provider_and_imports_no_client():
    src = (ROOT / "agent_substrate" / "proposals.py").read_text().lower()
    for name in ("anthropic", "openai", "gemini", "import requests",
                 "import httpx", "urllib.request", "api_key"):
        assert name not in src, name


# ----------------------------------------------------------------- context

def test_retrieved_text_is_stamped_not_evidence_and_cited():
    ctx = _context()
    assert ctx["evidence_status"] == PR.EVIDENCE_STATUS
    assert ctx["generation"] == "NONE"
    assert PR.citations(ctx) == [{"line_end": 3, "line_start": 1,
                                  "path": "STACK.md",
                                  "source_sha256": digest("STACK.md")}]
    with pytest.raises(PR.ProposalRefused, match="stamped"):
        _context([{"path": "a", "line_start": 1, "line_end": 1,
                   "source_sha256": "0" * 64, "text": "t",
                   "evidence_status": "EVIDENCE"}])


def test_governed_retrieval_over_the_real_corpus():
    from agent_substrate.rag_index import retrieve
    ctx = PR.assemble_context("finite element slab verification",
                              retrieve=retrieve, k=3)
    assert ctx["hits"] and all(h["source_sha256"] for h in ctx["hits"])
    assert PR.assemble_context("finite element slab verification",
                               retrieve=retrieve, k=3)["digest"] == \
        ctx["digest"], "retrieval is deterministic"


def test_a_stale_citation_is_refused(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    ing = _ingress(log, source_digest=lambda p: "f" * 64)
    with pytest.raises(PR.ProposalRefused, match="stale"):
        ing.receive(_record())
    assert not (tmp_path / "log.jsonl").exists() or \
        PR.received(log) == {}


def test_a_citation_that_nobody_can_ask_about_is_refused(tmp_path):
    """AUD-278. An ingress with no way to ask what a source is now received
    a proposal that cites one as if it had asked."""
    log = EventLog(tmp_path / "log.jsonl")
    ing = PR.ProposalIngress(log)
    with pytest.raises(PR.ProposalRefused, match="no way to ask"):
        ing.receive(_record())
    assert not PR.received(log)
    nothing = PR.seal(PR.envelope(
        _responses()[0], context=_context([]), agent_id=AGENT,
        adapter=PR.RecordedFixtureAdapter(FIXTURE_TEXT)))
    assert not PR.ProposalEnvelope.parse(nothing).citations
    assert ing.receive(nothing).seq == 0                          # control


@pytest.mark.parametrize("now, why", [
    ({"source_digest": lambda path: "f" * 64}, "a stale context"),
    ({"source_digest": lambda path: None}, "a stale context"),
    ({"source_digest": None}, "no way to ask"),
], ids=["changed", "gone", "nobody asks"])
def test_a_source_that_changed_since_the_receipt_is_not_submitted(
        tmp_path, now, why):
    """AUD-278. It was asked about where the proposal is received, and what
    came of the source until it was submitted, by a recovery days later, was
    not."""
    log = EventLog(tmp_path / "log.jsonl")
    pid = _ingress(log).receive(_record()).envelope.proposal_id

    class Runs:
        asked: list = []

        def propose(self, **kw):
            self.asked.append(kw["idempotency_key"])
    with pytest.raises(PR.ProposalRefused, match=why):
        _ingress(log, **now).submit(pid, Runs(), out_dir="o")
    assert Runs.asked == []
    _ingress(log).submit(pid, Runs(), out_dir="o")                # control
    assert Runs.asked == [pid]


# ----------------------------------------------------------------- receipt

def test_receipt_is_durable_idempotent_and_written_by_the_ingress(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    ing = _ingress(log)
    rec = _record()
    first = ing.receive(rec)
    again = ing.receive(rec)
    assert not first.duplicate and again.duplicate
    assert again.seq == first.seq
    _, events = log.read_verified()
    receipts = [e for e in events if e.action == PR.ACT_PROPOSAL_RECEIVE]
    assert len(receipts) == 1
    assert receipts[0].actor == PR.INGRESS_ID != AGENT
    assert PR.received(log)[first.envelope.proposal_id]["agent_id"] == AGENT


def _whole_log_passes(fn):
    """Run ``fn``; return how many times the whole log was read. Every
    verified read goes through EventLog.read, and the anchored catch-up
    does not (see tests/test_agent_performance.py::_count_full_passes)."""
    seen = {"passes": 0}
    real = EventLog.read

    def counting(self, *, strict: bool = True, **kw):
        seen["passes"] += 1
        return real(self, strict=strict, **kw)

    EventLog.read = counting
    try:
        fn()
    finally:
        EventLog.read = real
    return seen["passes"]


def _distinct(i):
    return PR.envelope(_responses()[0], context=_context([{
        "path": "STACK.md", "line_start": i + 1, "line_end": i + 2,
        "source_sha256": digest("STACK.md"), "text": f"span {i}",
        "evidence_status": PR.EVIDENCE_STATUS}]), agent_id=AGENT,
        adapter=PR.RecordedFixtureAdapter(FIXTURE_TEXT))


def test_a_running_ingress_reads_the_history_once_not_once_per_receipt(
        tmp_path):
    """D-2026-119: each receipt re-read and re-verified the whole log to ask
    whether its proposal was there already -- quadratic over a long history.
    One ingress, many receipts: the history is read once, when the ingress
    first looks, and O(new) after that, whatever else is appended between."""
    log = EventLog(tmp_path / "log.jsonl")
    ing = _ingress(log)
    other = _ingress(EventLog(log.path))

    def rounds(start, n):
        def go():
            for i in range(start, start + n):
                ing.receive(_distinct(i))
                other.receive(_distinct(100 + i))   # another writer, between
        return go

    # Warm: each ingress's first look, and each log handle's first check of
    # its head, read the history. A bounded number, not one per receipt.
    assert 0 < _whole_log_passes(rounds(0, 2)) <= 5
    assert _whole_log_passes(rounds(2, 22)) == 0
    assert len(PR.received(log)) == 48
    def never(_pid):
        return False
    mine = {e.proposal_id for e in ing.pending(never)}
    assert len(mine) == 48
    assert mine == {e.proposal_id for e in other.pending(never)}


def test_the_pass_probe_sees_an_ingress_that_reads_everything(tmp_path):
    """Anti-vacuity for the count above: a fresh ingress per receipt -- the
    old cost, one whole read each -- is what the probe reports."""
    log = EventLog(tmp_path / "log.jsonl")

    def fresh_each_time():
        for i in range(5):
            _ingress(log).receive(_distinct(i))

    assert _whole_log_passes(fresh_each_time) >= 5


def test_an_unreadable_history_is_refused_not_projected_empty(tmp_path):
    """A first draft of received() discarded read_verified's report, so a log
    with a broken chain gave an empty projection -- every proposal silently
    'never received' -- instead of a refusal."""
    log = EventLog(tmp_path / "log.jsonl")
    _ingress(log).receive(_record())
    _ingress(log).receive(_record(1))
    lines = log.path.read_text().splitlines(keepends=True)
    lines[0] = lines[0].replace('"proposal.receive"', '"proposal.recieve"')
    log.path.write_text("".join(lines))
    with pytest.raises(Exception, match="(?i)hash|chain|seq"):
        PR.received(EventLog(tmp_path / "log.jsonl"))


def test_the_agent_cannot_be_its_own_ingress(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    with pytest.raises(PR.ProposalRefused, match="cannot be the ingress"):
        _ingress(log, actor=AGENT).receive(_record())


def test_a_receipt_its_own_reader_refuses_is_not_written(tmp_path):
    """AUD-246. The ingress asks who it is before it decides. This one is
    renamed in between, as the agent whose proposal it is, so the receipt is
    one no reader of receipts takes: it was written, and from then on every
    ingress refused the log."""
    log = EventLog(tmp_path / "log.jsonl")
    rec = _record()
    ing = _ingress(log)
    now = {c["path"]: c["source_sha256"]
           for c in PR.ProposalEnvelope.parse(rec).citations}
    assert now

    def renamed(path):
        ing.actor = AGENT
        return now[path]

    ing.source_digest = renamed
    with pytest.raises(PR.ProposalRefused, match="only an ingress receives"):
        ing.receive(rec)
    assert not log.path.exists() or log.path.read_bytes() == b""
    assert ing._received == {}
    assert _ingress(log).receive(rec).seq == 0


def test_a_receipt_that_is_not_written_is_not_held(tmp_path):
    """It is judged, and then the signer has no key for the ingress. The
    proposal is not a duplicate of a receipt nobody wrote."""
    from agent_substrate.events import EventLogError

    class NoKey:
        def prepare(self, _log, ev):
            raise EventLogError(f"no key for {ev.actor!r}")

    ing = _ingress(EventLog(tmp_path / "log.jsonl"))
    ing.log.signing = NoKey()
    with pytest.raises(EventLogError, match="no key for"):
        ing.receive(_record())
    assert ing._received == {}
    ing.log.signing = None
    got = ing.receive(_record())
    assert (got.seq, got.duplicate) == (0, False)


def test_a_projection_refuses_one_id_with_another_content(tmp_path):
    """The id is the content's digest, so 'one id, two contents' is a forged
    id -- refused by the parse before any comparison could matter."""
    log = EventLog(tmp_path / "log.jsonl")
    rec = _record()
    _ingress(log).receive(rec)
    other = copy.deepcopy(rec)
    other["iteration"] = 0
    other["request"]["parameters"]["L_m"] = 0.06
    log.append(actor=PR.INGRESS_ID, action=PR.ACT_PROPOSAL_RECEIVE,
               target=rec["proposal_id"],
               payload={"envelope": other, "envelope_digest": digest(other),
                        "received_by": PR.INGRESS_ID,
                        "authority": PR.AUTHORITY})
    with pytest.raises(PR.ProposalRefused):
        PR.received(log)


# ========================================== AUD-104 and AUD-105: past the gate
#
# The ingress's fold took any receipt whose envelope parsed: one the
# proposing agent wrote, one in another receiver's name, one claiming
# authority, one carrying another key; and recovery resubmitted it, as the
# agent's (AUD-104). A /2 receipt appended past the gate was submitted on a
# claim of provenance nothing had checked. The second reader reported two
# of these and held them all; and of the rules the ingress reads an envelope
# by it restated four, so it held, silently, envelopes the ingress refuses
# to read (AUD-105).

def _receipt(log, rec, *, actor=PR.INGRESS_ID, **payload):
    """A receipt appended past the gate: as receive() writes it, but for
    ``payload``'s changes; a value of KeyError removes the key."""
    body = {"envelope": rec, "envelope_digest": digest(rec),
            "received_by": actor, "authority": PR.AUTHORITY, **payload}
    log.append(actor=actor, action=PR.ACT_PROPOSAL_RECEIVE,
               target=rec["proposal_id"],
               payload={k: v for k, v in body.items() if v is not KeyError})


def _refused_by_both(log, rec, why, *noted):
    """The ingress refuses the history; the second reader reports the
    receipt, in a note holding each of ``noted``, and does not hold it."""
    with pytest.raises(PR.ProposalRefused, match=why):
        PR.received(log)
    recon = rc.reconstruct_subsystems(log)
    assert any(all(n in a for n in noted) for a in recon.anomalies), \
        recon.anomalies
    assert rec["proposal_id"] not in recon.proposals


@pytest.mark.parametrize("actor, payload, why, noted", [
    (AGENT, {}, "its own proposal", "wrote its own receipt"),
    (PR.INGRESS_ID, {"received_by": "someone-else"}, "in the name of",
     "is not the writer"),
    (PR.INGRESS_ID, {"authority": "VERIFIED"}, "receipt claiming authority",
     "a receipt claiming authority 'VERIFIED'"),
    (PR.INGRESS_ID, {"note": 1}, r"unknown \['note'\]",
     "a receipt carrying unknown ['note']"),
    (PR.INGRESS_ID, {"authority": KeyError}, r"missing \['authority'\]",
     "missing ['authority']"),
], ids=["own", "another-name", "authority", "another-key", "no-authority"])
def test_a_receipt_the_ingress_never_writes_is_refused_by_both(
        tmp_path, actor, payload, why, noted):
    """AUD-104. The ingress refuses the history, as it refuses a receipt
    whose digest is not its envelope's, and recovery finds nothing to
    resubmit; the second reader reports the receipt and does not hold
    it."""
    log = EventLog(tmp_path / "log.jsonl")
    rec = _record()
    _receipt(log, rec, actor=actor, **payload)
    _refused_by_both(log, rec, why, noted)
    with pytest.raises(PR.ProposalRefused, match=why):
        _ingress(log).pending(lambda pid: False)


def test_a_receipt_by_another_ingress_is_taken_by_both(tmp_path):
    """Control: in its own name, by an ingress that is not the agent, as
    receive() writes it."""
    log = EventLog(tmp_path / "log.jsonl")
    rec = _record()
    _receipt(log, rec, actor="ingress-2")
    got = PR.received(log)
    assert got[rec["proposal_id"]]["seq"] == 0
    recon = rc.reconstruct_subsystems(log)
    assert not recon.anomalies, recon.anomalies
    assert rc.compare_subsystems({"proposals": {
        pid: {"digest": r["digest"], "agent_id": r["agent_id"],
              "kind": r["kind"]} for pid, r in got.items()}}, recon) == ()


class _Runs:
    """The governed path, recording what it is asked and running nothing."""

    def __init__(self):
        self.asked: list = []

    def propose(self, **kw):
        self.asked.append(kw)
        return "submitted"


def _sealed(*changes):
    """The fixture's first proposal, each of ``changes`` applied, sealed."""
    rec = copy.deepcopy(_record())
    for change in changes:
        change(rec)
    return PR.seal(rec)


def _set(*path, value):
    def change(rec):
        d = rec
        for k in path[:-1]:
            d = d[k]
        d[path[-1]] = value
    return change


def _as_v2(rec):
    rec["schema"] = PR.SCHEMA_V2
    rec["inference"] = {"request_id": "infer-" + "a" * 64, "attempt": 1,
                        "response_sha256": "b" * 64,
                        "context_manifest_digest": "c" * 64}
    rec["source"]["adapter"] = PR.GATEWAY_ADAPTER


@pytest.mark.parametrize("check, why", [
    (None, "only by an ingress that can check"),
    (lambda env: ["no granted reservation for the inference it names"],
     "not what the recorded inference said: no granted reservation"),
], ids=["no-check", "check-fails"])
def test_a_v2_receipt_past_the_gate_is_never_submitted_unchecked(
        tmp_path, check, why):
    """AUD-104. A /2 proposal is received only by an ingress that checks
    the inference it names. One appended past the gate was resubmitted on
    the claim alone. The ingress holds it, as received, and refuses to
    submit it; the second reader reports the inference it names."""
    log = EventLog(tmp_path / "log.jsonl")
    rec = _sealed(_as_v2)
    _receipt(log, rec)
    ing = _ingress(log, inference_check=check)
    assert [e.proposal_id for e in ing.pending(lambda pid: False)] == [
        rec["proposal_id"]]
    runs = _Runs()
    with pytest.raises(PR.ProposalRefused, match=why):
        ing.submit(rec["proposal_id"], runs, out_dir="out")
    assert runs.asked == []
    recon = rc.reconstruct_subsystems(log)
    assert any("never granted" in a for a in recon.anomalies)
    assert rec["proposal_id"] in recon.proposals


def test_a_v2_proposal_its_check_bears_out_is_submitted(tmp_path):
    """Control: the check finding nothing, the proposal runs as its
    agent's, under its id."""
    log = EventLog(tmp_path / "log.jsonl")
    rec = _sealed(_as_v2)
    _receipt(log, rec)
    ing = _ingress(log, inference_check=lambda env: [])
    runs = _Runs()
    assert ing.submit(rec["proposal_id"], runs, out_dir="out") == \
        "submitted"
    assert runs.asked[0]["submitter"] == AGENT
    assert runs.asked[0]["idempotency_key"] == rec["proposal_id"]


def _kind(kind, **over):
    """A request of ``kind`` the ingress reads, but for ``over``."""
    run = {"model_id": "thermal.slab_transient", "model_version": "1.0.0",
           "parameters": {}}
    base = {
        "MODEL_RUN": run,
        "SIMULATION_PLAN": {"steps": [run]},
        "RETRY": {"retry_of": "prop-" + "1" * 64},
        "DIAGNOSTIC": {"question": "q", "subject": "s"},
        "CODE_PATCH": {"patch_sha256": "d" * 64, "files": ["a.py"],
                       "summary": ""},
        "HYPOTHESIS": {"hypothesis_id": "h1", "statement": "s",
                       "prediction": {"q": 1.0}, "depends_on": []},
        "CONCLUDE": {"hypothesis_id": "h1", "summary": "s"},
        "ABSTAIN": {"reason": "r"},
    }[kind]

    def change(rec):
        rec["kind"], rec["request"] = kind, {**copy.deepcopy(base), **over}
    return change


_RUN = {"model_id": "thermal.slab_transient", "model_version": "1.0.0",
        "parameters": {}}
_CITE = {"path": "a.md", "line_start": 1, "line_end": 1,
         "source_sha256": "0" * 64}
_PARENT = "prop-" + "1" * 64
_SECRETS = ("sk-ant-api03-" + "a" * 40, "-----BEGIN RSA PRIVATE KEY-----",
            "Bearer " + "b" * 30, "AKIA" + "C" * 16, "ghp_" + "d" * 36,
            "xoxb-" + "1" * 20, "AIza" + "e" * 35)


def _pad(n):
    return _set("request", "parameters", "pad", value="x" * n)


def _fit() -> int:
    """The pad that brings the first proposal to the ingress's limit."""
    return PR.MAX_RECORD_BYTES - len(canonical_bytes(_sealed(_pad(0))))


def _nested(levels):
    """``levels`` objects nested in a model run's parameters: the deepest
    value sits at depth three more than that."""
    d: object = 1
    for _ in range(levels):
        d = {"n": d}
    return _set("request", "parameters", "nest", value=d)


def _cites(*cites):
    return _set("context", "retrieved", value=list(cites))


_V2 = (_as_v2,)
_UNREADABLE = [
    ("schema", [_set("schema", value="proposal-envelope/9")], "schema",
     "neither envelope schema"),
    ("size", [lambda r: _pad(_fit() + 1)(r)], "exceeds", "bytes, over"),
    ("depth", [_nested(PR.MAX_DEPTH - 2)], "deeper", "nested deeper"),
    ("list-credential", [_set("request", "parameters", "notes",
                              value=[f"use {_SECRETS[0]}"])],
     "credential", "a string carries"),
    ("agent", [_set("agent_id", value="not a name!")], "agent_id",
     "an agent_id that is no name"),
    ("agent-dot", [_set("agent_id", value=".agent")], "agent_id",
     "an agent_id that is no name"),
    ("agent-129", [_set("agent_id", value="a" * 129)], "agent_id",
     "an agent_id that is no name"),
    ("source-key", [_set("source", "secret", value="x")], "unknown",
     "a source whose keys"),
    ("adapter", [_set("source", "adapter", value="trusted-core")],
     "adapter", "none the ingress takes"),
    ("adapter-object", [_set("source", "adapter", value={"a": 1})],
     "adapter", "none the ingress takes"),
    ("v1-from-gateway", [_set("source", "adapter",
                              value=PR.GATEWAY_ADAPTER)],
     "only the inference gateway", "proposals are /2"),
    ("v2-from-fixture", [*_V2, _set("source", "adapter",
                                    value="recorded-fixture")],
     "only the inference gateway", "proposals are /2"),
    ("provider", [_set("source", "provider", value="not a name!")],
     "source.provider", "a source provider"),
    ("model", [_set("source", "model", value=7)], "source.model",
     "a source model"),
    ("inference-key", [*_V2, _set("inference", "extra", value=1)],
     "unknown", "an inference whose keys"),
    ("request-id", [*_V2, _set("inference", "request_id", value="infer-x")],
     "request id", "no request id"),
    ("attempt-0", [*_V2, _set("inference", "attempt", value=0)], "attempt",
     "outside 1 to 1000"),
    ("attempt-1001", [*_V2, _set("inference", "attempt", value=1001)],
     "attempt", "outside 1 to 1000"),
    ("attempt-bool", [*_V2, _set("inference", "attempt", value=True)],
     "attempt", "outside 1 to 1000"),
    ("response", [*_V2, _set("inference", "response_sha256", value="x")],
     "response_sha256", "its response or context by no digest"),
    ("manifest", [*_V2, _set("inference", "context_manifest_digest",
                             value="x")],
     "context_manifest_digest", "its response or context by no digest"),
    ("context-key", [_set("context", "extra", value=1)], "unknown",
     "a context whose keys"),
    ("context-digest", [_set("context", "digest", value="abc")],
     "context.digest", "a context named by no digest"),
    ("retrieved-object", [_set("context", "retrieved", value={})],
     "at most 64", "no 64 citations"),
    ("citations-65", [_cites(*[_CITE] * 65)], "at most 64",
     "no 64 citations"),
    ("citation-key", [_cites({k: v for k, v in _CITE.items()
                              if k != "source_sha256"})], "missing",
     "a citation whose keys"),
    ("citation-absolute", [_cites(dict(_CITE, path="/etc/passwd"))],
     "relative", "no relative path"),
    ("citation-dotdot", [_cites(dict(_CITE, path="a/../b"))], "relative",
     "no relative path"),
    ("citation-path-number", [_cites(dict(_CITE, path=7))], "relative",
     "no relative path"),
    ("citation-reversed", [_cites(dict(_CITE, line_start=3, line_end=1))],
     "line range", "no line range"),
    ("citation-line-0", [_cites(dict(_CITE, line_start=0))], "line range",
     "no line range"),
    ("citation-bool", [_cites(dict(_CITE, line_start=True,
                                   line_end=True))],
     "line range", "no line range"),
    ("citation-digest", [_cites(dict(_CITE, source_sha256="x"))],
     "source_sha256", "its source by no digest"),
    ("rationale", [_set("rationale_sha256", value="in clear")],
     "rationale_sha256", "a rationale carried by no digest"),
    ("parent", [_set("parent_proposal_id", value="prop-x"),
                _set("iteration", value=1)],
     "parent_proposal_id", "a parent that is no proposal id"),
    ("iteration-bool", [_set("iteration", value=True)], "iteration",
     "an iteration outside"),
    ("iteration-negative", [_set("iteration", value=-1)], "iteration",
     "an iteration outside"),
    ("iteration-10001", [_set("parent_proposal_id", value=_PARENT),
                         _set("iteration", value=10_001)],
     "iteration", "an iteration outside"),
    ("orphan", [_set("iteration", value=2)], "iteration 0",
     "iteration 0 without a parent"),
    ("parent-at-0", [_set("parent_proposal_id", value=_PARENT)],
     "iteration 0", "iteration 0 without a parent"),
    ("created-key", [_set("created_by", "extra", value=1)], "unknown",
     "a created_by whose keys"),
    ("adapter-version", [_set("created_by", "adapter_version", value="")],
     "adapter_version", "an adapter version that is no name"),
    ("input-digest", [_set("created_by", "input_digest", value="x")],
     "input_digest", "an input named by no digest"),
    ("request-key", [_set("request", "extra", value=1)], "unknown",
     "a MODEL_RUN request whose keys"),
    ("model-id", [_set("request", "model_id", value="../../etc")],
     "not a name", "a model run naming no model"),
    ("model-version", [_set("request", "model_version", value="")],
     "not a name", "a model run naming no model"),
    ("parameters", [_set("request", "parameters", value=[1, 2])],
     "parameters", "parameters are no object"),
    ("plan-empty", [_kind("SIMULATION_PLAN", steps=[])], "1..32",
     "a plan of no 1 to 32 runs"),
    ("plan-33", [_kind("SIMULATION_PLAN", steps=[_RUN] * 33)], "1..32",
     "a plan of no 1 to 32 runs"),
    ("plan-step", [_kind("SIMULATION_PLAN", steps=[1])], "not a run",
     "a MODEL_RUN request whose keys"),
    ("plan-step-model", [_kind("SIMULATION_PLAN",
                               steps=[dict(_RUN, model_id="")])],
     "not a name", "a model run naming no model"),
    ("retry", [_kind("RETRY", retry_of="prop-x")], "retry_of",
     "a retry of no proposal id"),
    ("retry-prefix", [_kind("RETRY", retry_of="prox-" + "1" * 64)],
     "retry_of", "a retry of no proposal id"),
    ("question", [_kind("DIAGNOSTIC", question="")], "1..2000",
     "a question or subject"),
    ("subject-2001", [_kind("DIAGNOSTIC", subject="s" * 2001)], "1..2000",
     "a question or subject"),
    ("patch-digest", [_kind("CODE_PATCH", patch_sha256="x")],
     "patch_sha256", "a patch not carried by its digest"),
    ("patch-absolute", [_kind("CODE_PATCH", files=["/etc/passwd"])],
     "relative paths", "a patch naming its files"),
    ("patch-dotdot", [_kind("CODE_PATCH", files=["a/../b"])],
     "relative paths", "a patch naming its files"),
    ("patch-empty-name", [_kind("CODE_PATCH", files=[""])],
     "relative paths", "a patch naming its files"),
    ("patch-files", [_kind("CODE_PATCH", files="a.py")], "relative paths",
     "a patch naming its files"),
    ("patch-summary", [_kind("CODE_PATCH", summary="s" * 2001)],
     "at most 2000", "a patch summary"),
    ("hypothesis-id", [_kind("HYPOTHESIS", hypothesis_id="")],
     "hypothesis_id", "a hypothesis named by no name"),
    ("statement", [_kind("HYPOTHESIS", statement="")], "statement",
     "a statement of no"),
    ("prediction", [_kind("HYPOTHESIS", prediction=[1])], "prediction",
     "a prediction that is no object"),
    ("depends-33", [_kind("HYPOTHESIS",
                          depends_on=[f"h{i}" for i in range(33)])],
     "depends_on", "depending on no 32 names"),
    ("depends-name", [_kind("HYPOTHESIS", depends_on=["not a name!"])],
     "depends_on", "depending on no 32 names"),
    ("conclude-id", [_kind("CONCLUDE", hypothesis_id="")], "hypothesis_id",
     "a conclusion naming no hypothesis"),
    ("conclude-summary", [_kind("CONCLUDE", summary="")], "1..2000",
     "a summary of no"),
    ("abstain", [_kind("ABSTAIN", reason="")], "1..2000", "a reason of no"),
] + [(f"a-number-{i}", [change], why, noted)
     for i, (change, why, noted) in enumerate((
         # a number stands where a text or a list does
         (_set("agent_id", value=7), "agent_id", "no name"),
         (_set("context", "digest", value=7), "context.digest", "digest"),
         (_cites(dict(_CITE, line_start="1")), "line range", "line range"),
         (_cites(dict(_CITE, source_sha256=7)), "source_sha256",
          "its source by no digest"),
         (_set("rationale_sha256", value=7), "rationale_sha256",
          "a rationale carried by no digest"),
         (_set("parent_proposal_id", value=7), "parent_proposal_id",
          "a parent that is no proposal id"),
         (_set("iteration", value="1"), "iteration", "an iteration outside"),
         (_set("created_by", "adapter_version", value=7), "adapter_version",
          "an adapter version that is no name"),
         (_set("created_by", "input_digest", value=7), "input_digest",
          "an input named by no digest"),
         (_set("request", "model_id", value=7), "not a name",
          "a model run naming no model"),
         (_kind("SIMULATION_PLAN", steps=7), "1..32",
          "a plan of no 1 to 32 runs"),
         (_kind("RETRY", retry_of=7), "retry_of", "a retry of no proposal"),
         (_kind("DIAGNOSTIC", question=7), "1..2000",
          "a question or subject"),
         (_kind("CODE_PATCH", patch_sha256=7), "patch_sha256",
          "a patch not carried by its digest"),
         (_kind("CODE_PATCH", files=[7]), "relative paths",
          "a patch naming its files"),
         (_kind("CODE_PATCH", summary=7), "at most 2000",
          "a patch summary"),
         (_kind("HYPOTHESIS", hypothesis_id=7), "hypothesis_id",
          "a hypothesis named by no name"),
         (_kind("HYPOTHESIS", statement=7), "statement",
          "a statement of no"),
         (_kind("HYPOTHESIS", depends_on=7), "depends_on",
          "depending on no 32 names"),
         (_kind("HYPOTHESIS", depends_on=[7]), "depends_on",
          "depending on no 32 names"),
         (_kind("CONCLUDE", hypothesis_id=7), "hypothesis_id",
          "a conclusion naming no hypothesis"),
         (_kind("CONCLUDE", summary=7), "1..2000", "a summary of no"),
         (_kind("ABSTAIN", reason=7), "1..2000", "a reason of no"),
     ))] + [(f"credential-{i}", [_set("request", "parameters", "note",
                                 value=f"use {s}")],
      "credential", "a string carries") for i, s in enumerate(_SECRETS)] \
  + [(f"credential-key-{i}", [_set("request", "parameters", s, value=1.0)],
      "credential", "a key carries") for i, s in enumerate(_SECRETS)]


@pytest.mark.parametrize("changes, why, noted",
                         [c[1:] for c in _UNREADABLE],
                         ids=[c[0] for c in _UNREADABLE])
def test_an_envelope_the_ingress_cannot_read_is_refused_by_both(
        tmp_path, changes, why, noted):
    """AUD-105. Each rule the ingress reads an envelope by, broken in a
    receipt past the gate: the ingress refuses the history, and the second
    reader reports, for the same rule, an envelope the ingress cannot read,
    and does not hold it."""
    log = EventLog(tmp_path / "log.jsonl")
    rec = _sealed(*changes)
    _receipt(log, rec)
    _refused_by_both(log, rec, why, "the ingress cannot read", noted)


_PARTS = ("sk-", "-----BEGIN ", "PRIVATE KEY-----", "RSA ", "Bearer", " ",
          "\t", "\u2003", "AKIA", "gh", "p", "u", "_", "xox", "b", "-",
          "AIza", "A", "z", "9", ".", "\u00e9", "\u0663", "x" * 16,
          "C" * 16, "d" * 20, "1" * 10, "e" * 30)


def test_the_second_reader_takes_for_a_credential_what_the_ingress_does():
    """AUD-105. The second reader restates the ingress's credential
    patterns as scans of their own, not as the same patterns run on the
    same engine. On strings made of the patterns' parts -- word boundaries,
    other scripts' letters and digits, and whitespace beyond the ASCII
    among them -- the two agree."""
    from hypothesis import given, settings
    from hypothesis import strategies as st

    @settings(max_examples=3000, deadline=None, derandomize=True,
              database=None)
    @given(st.lists(st.sampled_from(_PARTS), max_size=10).map("".join))
    def agree(text):
        assert rc._prop_credential(text) == bool(
            PR._CREDENTIAL.search(text)), repr(text)

    agree()
    for s in _SECRETS:
        assert rc._prop_credential(f"use {s}") and rc._prop_credential(s)


def test_an_unknown_kind_is_reported_and_the_envelope_read_on(tmp_path):
    """A kind no rule names is reported as such, and the reader goes on to
    the end of the envelope rather than failing on a request it has no
    rule for; the ingress refuses it."""
    log = EventLog(tmp_path / "log.jsonl")
    rec = _sealed(_set("kind", value="APPEND_TRANSITION"))
    _receipt(log, rec)
    _refused_by_both(log, rec, "kind", "is not one this reader knows")
    recon = rc.reconstruct_subsystems(log)
    assert not [a for a in recon.anomalies if "could not be read" in a], \
        recon.anomalies


_READABLE = [
    ("size-at-limit", [lambda r: _pad(_fit())(r)]),
    ("depth-at-limit", [_nested(PR.MAX_DEPTH - 3)]),
    ("citations-64", [_cites(*[_CITE] * 64)]),
    ("iteration-10000", [_set("parent_proposal_id", value=_PARENT),
                         _set("iteration", value=10_000)]),
    ("v2", [*_V2]),
    ("attempt-1000", [*_V2, _set("inference", "attempt", value=1000)]),
    ("named-source", [_set("source", "provider", value="acme"),
                      _set("source", "model", value="m-1")]),
    ("plan-32", [_kind("SIMULATION_PLAN", steps=[_RUN] * 32)]),
    ("text-2000", [_kind("DIAGNOSTIC", question="q" * 2000,
                         subject="s" * 2000)]),
    ("retry", [_kind("RETRY")]),
    ("patch-2000", [_kind("CODE_PATCH", summary="s" * 2000)]),
    ("hypothesis-32", [_kind("HYPOTHESIS",
                             depends_on=[f"h{i}" for i in range(32)])]),
    ("conclude-2000", [_kind("CONCLUDE", summary="s" * 2000)]),
    ("abstain-2000", [_kind("ABSTAIN", reason="r" * 2000)]),
    ("agent-128", [_set("agent_id", value="a" * 128)]),
    ("token-in-a-word", [_set("request", "parameters", "note",
                              value="x" + _SECRETS[4])]),
    ("key-id-in-a-word", [_set("request", "parameters", "note",
                               value=_SECRETS[3] + "x")]),
]


@pytest.mark.parametrize("changes", [c[1] for c in _READABLE],
                         ids=[c[0] for c in _READABLE])
def test_an_envelope_at_the_ingress_bounds_is_taken_by_both(
        tmp_path, changes):
    """Control: at each bound the ingress reads, both readers take the
    receipt. A /2 proposal's inference is in no record of this log: the
    second reader reports that, and holds it, as the ingress does."""
    log = EventLog(tmp_path / "log.jsonl")
    rec = _sealed(*changes)
    _receipt(log, rec)
    assert rec["proposal_id"] in PR.received(log)
    recon = rc.reconstruct_subsystems(log)
    assert [a for a in recon.anomalies if "never granted" not in a] == []
    assert rec["proposal_id"] in recon.proposals


# ------------------------------------------------- the governed submission

@pytest.fixture(scope="module")
def world():
    base = ROOT / WS
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True)
    log = EventLog(base / "log.jsonl")
    g = GovernedModelRuns(root=ROOT, log=log,
                          evidence=EvidenceStore(base / "evidence"))
    g.gov.agents.register(identity(agent_id=AGENT, instance_id=AGENT,
                                   kind=PrincipalKind.AGENT,
                                   roles={AgentRole.PROPOSER}), by="system")
    ing = _ingress(log)
    receipt = ing.receive(_record(0))
    diag = ing.receive(_record(2))
    run = ing.submit(receipt.envelope.proposal_id, g, out_dir=f"{WS}/run")
    chk = g.check(run, check_id="thermal.slab_series",
                  out_dir=f"{WS}/check")
    yield g, ing, log, receipt, diag, run, chk
    if base.exists():
        shutil.rmtree(base)


def test_a_received_proposal_runs_under_governance_as_its_agent(world):
    g, _, _, receipt, _, run, chk = world
    rec = g.authority.get(run.record_id)
    assert rec.proposer == AGENT
    assert rec.state is State.PROPOSED
    assert json.loads(g.evidence.get(chk.report_sha256))["status"] == "PASS"
    assert run.governed.task_id


def test_a_resubmitted_proposal_executes_nothing_twice(world):
    g, ing, log, receipt, _, run, _ = world
    again = ing.submit(receipt.envelope.proposal_id, g,
                       out_dir=f"{WS}/run")
    assert again.governed.task_id == run.governed.task_id
    assert again.record_id == run.record_id
    _, events = log.read_verified()
    creates = [e for e in events if e.action == "task.create"
               and e.target == run.governed.task_id]
    assert len(creates) == 1


def test_recovery_finds_a_received_but_unsubmitted_proposal(world, tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    ing = _ingress(log)
    r = ing.receive(_record(0))
    # the process died here; a new one reads the log
    pending = _ingress(log).pending(lambda pid: False)
    assert [e.proposal_id for e in pending] == [r.envelope.proposal_id]
    assert _ingress(log).pending(lambda pid: True) == []


def test_only_a_received_model_run_is_executed(world):
    g, ing, _, _, diag, _, _ = world
    with pytest.raises(PR.ProposalRefused, match="DIAGNOSTIC"):
        ing.submit(diag.envelope.proposal_id, g, out_dir=f"{WS}/d")
    with pytest.raises(PR.ProposalRefused, match="never received"):
        ing.submit("prop-" + "9" * 64, g, out_dir=f"{WS}/n")


def test_an_fmu_proposal_never_names_its_own_binary(world, tmp_path):
    g, _, _, _, _, _, _ = world
    log = EventLog(tmp_path / "log.jsonl")
    ing = _ingress(log)
    r = ing.receive(_record(1))
    with pytest.raises(PR.ProposalRefused, match="admitted"):
        ing.submit(r.envelope.proposal_id, g, out_dir=f"{WS}/f")


def test_the_agent_cannot_decide_its_own_result(world):
    g, _, _, _, _, run, chk = world
    with pytest.raises(ModelRunRefused, match="cannot decide"):
        g.decide(run, chk, reviewer=AGENT)


def test_the_agent_cannot_move_authority_through_the_store(world):
    g, _, _, _, _, run, _ = world
    # The one move there is from here is refused because the agent proposed
    # the record; the others nobody could make.
    for dst, why in ((State.UNDER_REVIEW, "^I4: .* proposed"),
                     (State.VERIFIED, "^no edge PROPOSED -> VERIFIED"),
                     (State.PROMOTED, "^no edge PROPOSED -> PROMOTED")):
        with pytest.raises((TransitionError, StoreError), match=why):
            g.authority.transition(record_id=run.record_id, dst=dst,
                                   actor=AGENT, role=Role.VERIFIER)


def test_the_agent_cannot_execute_the_check_or_act_as_verifier(world):
    g, _, _, _, _, run, _ = world
    with pytest.raises(ModelRunRefused, match="proposed or ran"):
        g.check(run, check_id="thermal.slab_series", out_dir=f"{WS}/x",
                worker=AGENT)
    for role in (AgentRole.EXECUTOR, AgentRole.VERIFIER):
        with pytest.raises(IdentityError,
                           match=f"may not act as {role.value}"):
            g.gov.agents.require(AGENT, role)


def test_the_decision_traces_to_governed_evidence_not_the_proposal(world):
    """Decided by a reviewer from governed evidence alone. The series check
    is an ANALYTIC_REFERENCE -- evidence, but not what the current admission
    policy admits on (an INDEPENDENT_IMPLEMENTATION; the FEniCSx check is
    one, exercised where its runtime exists) -- so the decision is REJECTED
    for exactly that reason, and nothing the proposal carried is cited."""
    g, _, _, receipt, _, run, chk = world
    rec = g.decide(run, chk)
    assert rec.state is State.REJECTED
    reason = json.loads(g.evidence.get(
        g.authority.get(run.record_id).evidence["rejection_reason"]))
    assert reason["problems"] == ["the report is not an independent check"]
    cited = set(g.authority.get(run.record_id).evidence.values())
    pid = receipt.envelope.proposal_id
    assert pid not in cited and receipt.envelope.digest() not in cited
    for h in receipt.envelope.citations:
        assert h["source_sha256"] not in cited
    report = json.loads(g.evidence.get(chk.report_sha256))
    assert report["verifier_id"] == CHECK_WORKER_ID != AGENT


# ------------------------------------------------------------ second reader

def test_the_second_reader_agrees_with_the_ingress(world):
    _, _, log, _, _, _, _ = world
    recon = rc.reconstruct_subsystems(log)
    mine = {pid: {"digest": r["digest"], "agent_id": r["agent_id"],
                  "kind": r["kind"]}
            for pid, r in PR.received(log).items()}
    assert rc.compare_subsystems({"proposals": mine}, recon) == ()
    assert not [a for a in recon.anomalies if "proposal" in a]


def _forge(tmp_path, mutate_payload, actor=PR.INGRESS_ID):
    log = EventLog(tmp_path / "log.jsonl")
    rec = _record()
    payload = {"envelope": rec, "envelope_digest": digest(rec),
               "received_by": PR.INGRESS_ID, "authority": PR.AUTHORITY}
    mutate_payload(payload)
    log.append(actor=actor, action=PR.ACT_PROPOSAL_RECEIVE,
               target=rec["proposal_id"], payload=payload)
    return rc.reconstruct_subsystems(log).anomalies


def test_a_receipt_in_another_writers_name_is_a_finding(tmp_path):
    found = _forge(tmp_path, lambda p: p.update(received_by="someone-else"))
    assert any("received_by" in a for a in found)
    found = _forge(tmp_path / "b", lambda p: p.update(received_by=AGENT),
                   actor=AGENT)
    assert any("wrote its own receipt" in a for a in found)


@pytest.mark.parametrize("mutate, finding", [
    (lambda p: p["envelope"].update(authority="VERIFIED"),
     "claiming authority"),
    (lambda p: p["envelope"]["request"]["parameters"].update(
        verdict="PASS"), "authority-bearing"),
    (lambda p: p.update(envelope_digest="0" * 64), "stated digest"),
    (lambda p: p["envelope"].update(extra=1), "fields differ"),
    (lambda p: p["envelope"].update(proposal_id="prop-" + "a" * 64),
     "not the digest"),
    (lambda p: p.pop("envelope"), "no envelope"),
])
def test_a_forged_receipt_is_a_finding_for_the_second_reader(
        tmp_path, mutate, finding):
    assert any(finding in a for a in _forge(tmp_path, mutate))


def test_a_receipt_whose_digest_is_not_its_envelopes_is_refused(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    rec = _record()
    log.append(actor=PR.INGRESS_ID, action=PR.ACT_PROPOSAL_RECEIVE,
               target=rec["proposal_id"],
               payload={"envelope": rec, "envelope_digest": "0" * 64,
                        "received_by": PR.INGRESS_ID,
                        "authority": PR.AUTHORITY})
    with pytest.raises(PR.ProposalRefused, match="digest mismatch"):
        PR.received(log)


def test_a_receipt_filed_under_another_id_is_refused(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    rec = _record()
    log.append(actor=PR.INGRESS_ID, action=PR.ACT_PROPOSAL_RECEIVE,
               target="prop-" + "b" * 64,
               payload={"envelope": rec, "envelope_digest": digest(rec),
                        "received_by": PR.INGRESS_ID,
                        "authority": PR.AUTHORITY})
    with pytest.raises(PR.ProposalRefused, match="target"):
        PR.received(log)


def test_the_second_reader_refuses_a_proposer_picking_up_its_own_claim(
        tmp_path):
    """D-2026-105, read the second time: a record.transition taking a claim
    PROPOSED -> UNDER_REVIEW by its own proposer, appended straight into the
    log past the store, is refused on replay."""
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor=AGENT, action="record.create", target="r1",
               payload={"record_id": "r1", "kind": "claim",
                        "proposer": AGENT, "state": "PROPOSED",
                        "evidence": {}, "depends_on": [],
                        "policy_id": None, "idempotency_key": None})
    log.append(actor=AGENT, action="record.transition", target="r1",
               payload={"record_id": "r1", "src": "PROPOSED",
                        "dst": "UNDER_REVIEW", "role": "VERIFIER",
                        "evidence": {}, "policy_id": None,
                        "stale_reason": None, "edge_reason": "",
                        "idempotency_key": None})
    recon = rc.reconstruct(log)
    assert any("I4" in u or "proposer" in u.lower()
               for u in recon.unauthorized), recon.unauthorized


def test_a_decision_interrupted_after_the_pickup_resumes(world):
    """A crash between the reviewer's pickup and the verdict leaves the
    record UNDER_REVIEW; deciding again goes on to the verdict instead of
    failing on a pickup that already happened."""
    import dataclasses
    g, _, _, _, _, run, chk = world
    rid = f"{run.record_id}-resume"
    g.authority.create(record_id=rid, kind="scientific_result",
                       proposer=AGENT,
                       evidence={"result_bundle": run.bundle_sha256})
    g.authority.transition(record_id=rid, dst=State.UNDER_REVIEW,
                           actor=REVIEWER_ID, role=Role.VERIFIER)
    rec = g.decide(dataclasses.replace(run, record_id=rid), chk)
    assert rec.state is State.REJECTED
