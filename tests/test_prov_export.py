"""The W3C PROV export (Assurance J): read-only, versioned, and a faithful
rendering of the fields it represents.

The history is the Gate C objective run end to end -- a fixture model's
proposals, a governed model run, an independent check, a reviewer's
verification, research records and a conclusion -- with analysts' notes,
one superseded. Its export must be well formed, read back to exactly the
causal graph and the events it came from, keep a model's output out of
the derivations, attribute verification to who did it, disclose what it
does not represent, and change nothing.
"""
from __future__ import annotations

import ast
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
for _p in (str(ROOT), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_research_loop as RL  # noqa: E402

from agent_substrate import assurance_graph as AG  # noqa: E402
from agent_substrate import prov_export as PX  # noqa: E402
from agent_substrate import research as R  # noqa: E402
from agent_substrate import research_loop as L  # noqa: E402
from agent_substrate.events import EventLog  # noqa: E402
from agent_substrate.evidence import EvidenceStore  # noqa: E402
from agent_substrate.memory import MemoryStore  # noqa: E402


@pytest.fixture(scope="module")
def world():
    w = RL.World("prov-export", L.scripted_agent(
        hypothesis=RL.hypothesis(), run=RL.SLAB["request"]))
    assert w.controller().run("slab-q").status == "CONCLUDED"
    led = R.ResearchLedger(w.log).load()
    (obs,) = led.of("slab-q", "observation")
    bundle = led.get(obs).body["result_bundle"]
    mem = MemoryStore(w.log, evidence=EvidenceStore(w.base / "evidence"))
    mem = mem.load()
    mem.remember(memory_id="note-1", author="analyst",
                 derived_from=(bundle,), text="T_at_half came out low")
    mem.remember(memory_id="note-2", author="analyst",
                 derived_from=(bundle,), text="T_at_half came out low, "
                 "with the resolution counted")
    mem.supersede(old_id="note-1", new_id="note-2", actor="analyst",
                  reason="the second note is the better statement")
    yield w
    w.clean()


@pytest.fixture(scope="module")
def doc(world):
    return PX.export_log(world.log, origin="gate-c")


def _events(world):
    report, events = world.log.read_verified()
    report.raise_if_bad()
    return events


def test_the_export_is_well_formed(doc):
    assert PX.problems(doc) == []
    assert doc["qt:history"]["schema"] == PX.SCHEMA
    json.dumps(doc)                                  # plain JSON throughout


def test_it_reads_back_to_the_graph_and_the_events_it_came_from(world, doc):
    events = _events(world)
    g = AG.build(events)
    assert PX.edges(doc) == {(x.src, x.dst, x.kind, x.seq, x.note)
                             for x in g.links}
    assert PX.activities(doc) == {
        e.seq: (e.action, e.actor, datetime.fromtimestamp(
            e.wall_time, timezone.utc).isoformat()) for e in events}
    head = events[-1]
    assert (doc["qt:history"]["head_seq"], doc["qt:history"]["head_hash"],
            doc["qt:history"]["events"]) == (head.seq, head.hash,
                                              len(events))


def test_every_kind_the_history_holds_is_represented(doc):
    kinds = {v["prov:type"] for v in doc["entity"].values()}
    assert {"qt:record", "qt:observation", "qt:hypothesis", "qt:objective",
            "qt:memory", "qt:context", "qt:proposal", "qt:inference",
            "qt:task", "qt:bytes", "qt:policy"} <= kinds
    for rel in ("wasAssociatedWith", "wasDerivedFrom", "wasInfluencedBy",
                "wasAttributedTo", "hadMember", "wasInvalidatedBy"):
        assert doc[rel], rel


def test_a_model_s_output_is_never_a_derivation(doc):
    derived = {r["qt:edge"] for r in doc["wasDerivedFrom"].values()}
    assert not derived & {e.value for e in AG.EXPOSES}
    outputs = [r for r in doc["wasInfluencedBy"].values()
               if r["qt:edge"] == "MODEL_OUTPUT"]
    assert outputs and all(r["prov:influencer"].startswith("qt:inference/")
                           and r["prov:influencee"].startswith("qt:proposal/")
                           for r in outputs)


def test_verification_is_attributed_to_who_did_it(world, doc):
    verified = [r for r in doc["wasAttributedTo"].values()
                if r["qt:edge"] == "SCIENTIFIC_VERIFICATION"]
    assert verified
    events = _events(world)
    for r in verified:
        seq = int(r["qt:activity"].rsplit("/", 1)[1])
        assert r["prov:agent"] == f"qt:actor/{events[seq].actor}"
        assert events[seq].payload.get("dst") == "VERIFIED"


def test_a_superseded_memory_is_invalidated_by_the_activity_that_did_it(doc):
    (inv,) = [r for r in doc["wasInvalidatedBy"].values()
              if r["prov:entity"] == "qt:memory/note-1"]
    assert doc["activity"][inv["prov:activity"]]["qt:action"] == \
        "memory.status"
    assert doc["entity"]["qt:memory/note-1"]["qt:state"] == "SUPERSEDED"


def test_what_is_not_represented_is_said(world, doc):
    g = AG.build(_events(world))
    gap = doc["qt:notRepresented"]
    assert gap["unread_actions"] == dict(sorted(g.unread.items()))
    assert gap["unread_actions"], "the Gate C history has actions the " \
                                  "graph does not read"
    assert "does not verify the history" in gap["chain"]
    assert "times" not in gap, "every time of this history has a date"


def test_exporting_changes_nothing_and_is_deterministic(world):
    before = world.log.path.read_bytes()
    a = PX.export_log(world.log, origin="gate-c")
    b = PX.export_log(world.log, origin="gate-c")
    assert world.log.path.read_bytes() == before
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


@pytest.mark.parametrize("wall", [1e20, -1e12, 10**30],
                         ids=["far-ahead", "before-year-one", "no-float"])
def test_a_time_no_date_holds_ends_no_export(tmp_path, wall):
    """AUD-297. The log takes any number for the time of a record, and one
    outside the years a date has ended the export of all of them. It is
    carried as recorded, and the document says which have no date."""
    log = EventLog(tmp_path / "log.jsonl")
    for i, t in enumerate((5.0, wall, 7.5)):
        log.append(actor="writer", action="note.fixture", target=f"t{i}",
                   payload={"i": i}, wall_time=t)
    doc = json.loads(json.dumps(PX.export_log(log)))
    assert PX.problems(doc) == []
    assert PX.activities(doc) == {
        0: ("note.fixture", "writer", "1970-01-01T00:00:05+00:00"),
        1: ("note.fixture", "writer", wall),
        2: ("note.fixture", "writer", "1970-01-01T00:00:07.500000+00:00")}
    assert doc["qt:notRepresented"]["times"]["seqs"] == [1]
    assert "prov:startTime" not in doc["activity"]["qt:event/1"]


def test_a_name_that_is_no_text_ends_no_export(tmp_path):
    """AUD-349. JSON carries a lone surrogate and UTF-8 does not. One in a
    name ended the export of the whole history. It reads back as itself."""
    log = EventLog(tmp_path / "log.jsonl")
    for who in ("writer", "wri\ud800ter", "wri/t%er"):
        log.append(actor=who, action="note.fixture", target="t", payload={})
    doc = json.loads(json.dumps(PX.export_log(log)))
    assert PX.problems(doc) == []
    assert [who for _, who, _ in PX.activities(doc).values()] == [
        "writer", "wri\ud800ter", "wri/t%er"]


@pytest.mark.parametrize("part, field", [
    ("activity", "qt:seq"), ("activity", "qt:action"),
    ("activity", "prov:startTime"),
    ("wasAssociatedWith", "prov:agent"),
    ("wasAssociatedWith", "prov:activity")])
def test_a_document_without_a_field_is_refused_by_its_reader(
        tmp_path, part, field):
    """AUD-377. The reader of the relations says so in this module's own
    refusal, and the reader of the activities ended in KeyError."""
    log = EventLog(tmp_path / "log.jsonl")
    log.append(actor="writer", action="note.fixture", target="t",
               payload={})
    doc = json.loads(json.dumps(PX.export_log(log)))
    assert list(PX.activities(doc)) == [0]
    for r in doc[part].values():
        del r[field]
    with pytest.raises(PX.ProvExportError, match="^activity: KeyError"):
        PX.activities(doc)


def test_a_history_that_does_not_verify_is_not_exported(tmp_path):
    log = EventLog(tmp_path / "log.jsonl")
    for i in range(3):
        log.append(actor="writer", action="note.fixture", target=f"t{i}",
                   payload={"i": i})
    lines = log.path.read_text(encoding="utf-8").splitlines(keepends=True)
    rec = json.loads(lines[1])
    rec["payload"] = {"i": "rewritten"}
    lines[1] = json.dumps(rec, sort_keys=True) + "\n"
    log.path.write_text("".join(lines), encoding="utf-8")
    with pytest.raises(PX.ProvExportError, match="does not verify"):
        PX.export_log(log)


def test_an_edited_document_no_longer_reads_back_to_the_history(world, doc):
    """The round trip is the check: a document whose relations were
    edited -- a model's output re-typed as evidence, or a relation pointed
    at something never declared -- is told apart from the export."""
    g = AG.build(_events(world))
    want = {(x.src, x.dst, x.kind, x.seq, x.note) for x in g.links}
    forged = json.loads(json.dumps(doc))
    qid, rel = next((k, r) for k, r in forged["wasInfluencedBy"].items()
                    if r["qt:edge"] == "MODEL_OUTPUT")
    del forged["wasInfluencedBy"][qid]
    forged["wasDerivedFrom"][qid] = {
        "prov:generatedEntity": rel["prov:influencee"],
        "prov:usedEntity": rel["prov:influencer"],
        "prov:activity": rel["qt:activity"], "qt:edge": "DIRECT_EVIDENCE",
        "qt:activity": rel["qt:activity"]}
    assert PX.problems(forged) == []                 # well formed, and wrong
    assert PX.edges(forged) != want
    dangling = json.loads(json.dumps(doc))
    next(iter(dangling["wasDerivedFrom"].values()))["prov:usedEntity"] = \
        "qt:record/nobody"
    assert PX.problems(dangling)


def test_nothing_in_the_package_reads_it():
    """An export, not an input: nothing that decides imports it."""
    users = []
    for path in sorted((ROOT / "agent_substrate").glob("*.py")):
        if path.name == "prov_export.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = [a.name for a in getattr(node, "names", ())] + \
                [getattr(node, "module", "") or ""]
            if any("prov_export" in n for n in names):
                users.append(path.name)
    assert users == []


@settings(max_examples=300, deadline=None, derandomize=True, database=None)
@given(st.sampled_from(["record", "memory", "bytes", "proposal", "actor"]),
       st.text(min_size=1, max_size=20))
def test_any_identifier_survives_the_name_it_is_given(kind, ident):
    """Ids are the history's, and may hold anything: '/', '%', '#', spaces,
    non-ASCII. Each maps to one qt: name and back."""
    qn = PX._qn(f"{kind}:{ident}")
    assert qn.startswith(f"qt:{kind}/")
    assert all(c.isascii() and not c.isspace() for c in qn)
    assert PX._node(qn) == f"{kind}:{ident}"
