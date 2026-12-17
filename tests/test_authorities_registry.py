"""AUTHORITIES.md mirrors authorities.json, and the registry names files
that exist.

``authorities.json`` is the machine-readable registry of the one executable
authority for each governed concept, and its rule is that documentation
mirrors code and never overrides it. ``AUTHORITIES.md``'s table was derived
from it once, each answer cut at 160 characters -- four of eighteen rows,
three of them mid-word -- and nothing held the page to the registry after
that (AUD-175). These tests derive the table from the registry and require
the page to be exactly that, and require every file the registry names to
exist.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = ROOT / "authorities.json"
PAGE = ROOT / "AUTHORITIES.md"


def derived_rows(reg: dict) -> list:
    """The table's rows as the registry gives them, in its order: the
    concept, where its authority lives (the text before ``' :: '``), and
    what it answers (its ``means``, or its ``note`` where it has none),
    whole."""
    rows = []
    for key, e in reg["authorities"].items():
        answer = e.get("means") or e["note"]
        assert "|" not in answer and "\n" not in answer, key
        rows.append(f"| {key.replace('_', ' ')} | "
                    f"`{e['authority'].split(' :: ')[0]}` | {answer} |")
    return rows


def page_rows(text: str) -> list:
    """The table's rows on the page, its header and rule left out."""
    return [line for line in text.splitlines()
            if line.startswith("| ") and not line.startswith("| Concept ")]


def _registry() -> dict:
    return json.loads(REGISTRY.read_text(encoding="utf-8"))


def test_the_page_mirrors_the_registry():
    """AUD-175. Every row whole, in the registry's order: a row cut short is
    a statement the registry does not make."""
    page = page_rows(PAGE.read_text(encoding="utf-8"))
    want = derived_rows(_registry())
    assert page == want, [p for p, w in zip(page, want) if p != w][:4]


def test_a_row_cut_short_is_found():
    """CONTROL: the comparison above sees a row cut at 160 characters, the
    form the page had, and a row missing."""
    want = derived_rows(_registry())
    assert len(want) == 18
    longest = max(range(len(want)), key=lambda i: len(want[i]))
    cut = want[:longest] + [want[longest][:160] + " |"] + want[longest + 1:]
    assert page_rows("\n".join(cut)) != want
    assert page_rows("\n".join(want[1:])) != want


def _missing(reg: dict) -> list:
    """(concept, path) for each file the registry names that does not
    exist: the tests that enforce a concept, and the files its authority
    names."""
    missing = []
    for key, e in reg["authorities"].items():
        named = list(e.get("enforced_by", []))
        named += re.findall(r"[\w./-]+\.(?:py|json|md)\b", e["authority"])
        missing += [(key, n) for n in named if not (ROOT / n).is_file()]
    return missing


def test_every_file_the_registry_names_exists():
    """A registry that names a test or a module nobody has is a claim with
    nothing behind it."""
    assert _missing(_registry()) == []


def test_a_missing_file_is_found():
    """CONTROL: a registry naming a test that does not exist, or an
    authority in a module that does not exist, is found."""
    reg = _registry()
    reg["authorities"]["memory_fsm"]["enforced_by"] = ["tests/test_nowhere.py"]
    reg["authorities"]["evidence_store"]["authority"] = (
        "agent_substrate/nowhere.py :: EvidenceStore")
    assert _missing(reg) == [("memory_fsm", "tests/test_nowhere.py"),
                             ("evidence_store", "agent_substrate/nowhere.py")]


def test_the_registry_holds_no_conflict():
    """One executable authority per concept: the registry's record of
    competing sources, and of unresolved conflicts, is empty, as the page
    says."""
    reg = _registry()
    assert reg["competing_sources_record"] == []
    assert reg["unresolved_conflicts"] == []
    assert "empty today" in PAGE.read_text(encoding="utf-8")
