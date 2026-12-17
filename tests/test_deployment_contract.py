"""DEPLOYMENT.md held to the records it cites.

The deployment contract is what an operator reads before running the
harness. Its account of recovery said that every authority-bearing write
decides under the writer lock, and that the writers still outside the
lock were listed in finding T-2 (AUD-192). T-2 was fixed: the authority
inventory, which CI runs, finds every durable write and holds each
decision and each use to the lock, and none is outside it. The contract
had kept a fixed finding as the list of what was still open.

These tests hold each identifier the contract cites to the record that
defines it, hold a fixed finding to never being named as current, and hold
the account of interrupted writes to the inventory.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "DEPLOYMENT.md"

#: Words that say a thing is so now. A sentence naming a fixed finding
#: with one of them names it as current.
CURRENT = re.compile(r"\b(still|remains?|remaining|open|outstanding|"
                     r"pending|unfixed)\b", re.IGNORECASE)

#: The kinds of identifier the contract cites, each with what defines it.
LEDGER = re.compile(r"\bD-2026-(\d+)\b")
OWNER = re.compile(r"\bO-(\d+)\b")
READINESS = re.compile(r"\b(?:RUN|SUB|REL|DEMO)-\d+\b")
SECURITY = re.compile(r"\b(?:T|M|F|R)-\d+\b")


def _findings(root: Path = ROOT) -> dict:
    doc = json.loads((root / "docs/security/findings.json").read_text(
        encoding="utf-8"))
    return {f["id"]: f for f in doc.get("findings", doc)}


def _sentences(text: str) -> list:
    """The text as sentences, its line breaks read as spaces."""
    flat = re.sub(r"\s+", " ", text)
    return [s for s in re.split(r"(?<=[.;])\s+", flat) if s]


def undefined(text: str, root: Path = ROOT) -> list:
    """Each identifier ``text`` cites that no record defines."""
    ledger = (root / "docs/DEFECT_LEDGER.md").read_text(encoding="utf-8")
    owner = (root / "docs/security/owner_actions.md").read_text(
        encoding="utf-8")
    rows = {r["id"] for r in json.loads(
        (root / "docs/security/readiness_matrix.json").read_text(
            encoding="utf-8"))["rows"]}
    found = _findings(root)
    out = []
    for m in LEDGER.finditer(text):
        if f"\n## D-2026-{m.group(1)} " not in ledger:
            out.append(m.group(0))
    for m in OWNER.finditer(text):
        if f"\n### O-{m.group(1)}. " not in owner:
            out.append(m.group(0))
    out += [m.group(0) for m in READINESS.finditer(text)
            if m.group(0) not in rows]
    out += [m.group(0) for m in SECURITY.finditer(text)
            if m.group(0) not in found]
    return sorted(set(out))


def named_as_current(text: str, root: Path = ROOT) -> list:
    """(finding, sentence) for each fixed security finding ``text`` names
    in a sentence that says something is so now."""
    fixed = {k for k, f in _findings(root).items()
             if f.get("status") == "FIXED"}
    out = []
    for s in _sentences(text):
        for m in SECURITY.finditer(s):
            if m.group(0) in fixed and CURRENT.search(s):
                out.append((m.group(0), s))
    return out


def outside_the_lock(inventory: dict) -> list:
    """Each decision and each use the inventory does not hold to the
    writer lock."""
    return [f"{w['module']}:{w['function']}" for w in inventory["writes"]
            if w["class"] in ("DECISION", "USE") and w["mode"] != "DECIDED"]


def _inventory() -> dict:
    return json.loads((ROOT / "docs/security/authority_inventory.json")
                      .read_text(encoding="utf-8"))


# ---- AUD-192 ------------------------------------------------------------------

def test_every_identifier_the_contract_cites_is_defined():
    """A finding, a defect, an owner action or a readiness row the contract
    names is one its record holds."""
    assert undefined(CONTRACT.read_text(encoding="utf-8")) == []


def test_no_fixed_finding_is_named_as_current():
    """AUD-192. The contract named T-2, a fixed finding, as the list of the
    writers still outside the lock."""
    assert named_as_current(CONTRACT.read_text(encoding="utf-8")) == []


def test_every_decision_and_use_is_held_to_the_lock():
    """AUD-192. The contract says every authority-bearing write decides
    under the writer lock: the inventory CI runs holds each decision and
    each use there, and none is excused."""
    assert outside_the_lock(_inventory()) == []
    assert "tools/authority_inventory.py" in CONTRACT.read_text(
        encoding="utf-8")


def test_a_citation_nothing_defines_is_found():
    """CONTROL: an identifier of each kind that no record holds is found,
    and the contract's own citations are each of a kind read here."""
    text = "See D-2026-9999, O-99, RUN-99 and T-99; D-2026-147 and T-2 exist."
    assert undefined(text) == ["D-2026-9999", "O-99", "RUN-99", "T-99"]
    cited = CONTRACT.read_text(encoding="utf-8")
    for rx in (LEDGER, OWNER, READINESS, SECURITY):
        assert rx.search(cited), rx.pattern


def test_a_fixed_finding_named_as_current_is_found():
    """CONTROL: the sentence the contract had is found, and the same
    finding named as fixed is not."""
    was = ("D-2026-148). The writers still outside the lock are listed in "
           "finding\n  T-2.")
    assert [f for f, _ in named_as_current(was)] == ["T-2"]
    assert named_as_current("Finding T-2, which listed them, is fixed.") == []


def test_a_decision_outside_the_lock_is_found():
    """CONTROL: an inventory with one decision appended outside the lock
    is found."""
    inv = _inventory()
    first = next(w for w in inv["writes"] if w["class"] == "DECISION")
    first["mode"] = "APPEND"
    assert outside_the_lock(inv) == [f"{first['module']}:{first['function']}"]
