"""What the mutation specifications reach, and what the accounts say of it.

A mutation specification deletes one check at a time and requires the
suite to fail, so a check it names is shown to be load-bearing. The
accounts said more: that every enforcement point was deleted in turn --
the README, ARCHITECTURE's table, AGENT_SUBSTRATE's verification
discipline, the standards matrix, the authority registry and its page,
the harness's own account and the substrate workflow's (AUD-189). The
specifications name the checks their authors chose. At the commit that
found it, about half the `raise` statements in `agent_substrate/` were
reached by none of them, among them the role registry's refusal of a
registry written against a key registry the deployment did not pin,
which a test holds and no mutation deletes.

These tests find, for each `raise` in the package, whether a
specification's anchor covers it or the condition of the nearest `if`
around it, and hold the accounts to what they find: while one is
unreached, none of them says every enforcement point is mutated, in the
words it said it in. AGENT_SUBSTRATE's table of matrices is held to the
counts its specifications declare (AUD-190).
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "agent_substrate"

#: The accounts that said every enforcement point was mutated.
ACCOUNTS = (
    "README.md",
    "ARCHITECTURE.md",
    "AGENT_SUBSTRATE.md",
    "AUTHORITIES.md",
    "authorities.json",
    "docs/security/standards_matrix.md",
    "tools/mutation_matrix.py",
    ".github/workflows/agent-substrate.yml",
)

#: The words they said it in. A sentence restored in them is found; one
#: reworded is not.
UNIVERSAL = (
    re.compile(r"(?<!not )\bevery enforcement point\b", re.IGNORECASE),
    re.compile(r"\beach (?:one|check) is (?:deleted|removed) in turn\b",
               re.IGNORECASE),
    re.compile(r"\benforcement points are load-bearing\b", re.IGNORECASE),
)


def _prose(text: str) -> str:
    """The text with each line break, and a comment mark that opens the
    next line, read as one space, so a sentence wrapped over lines is
    read whole."""
    return re.sub(r"\s+", " ", re.sub(r"\n[ \t]*#?[ \t]*", " ", text))


def claims(text: str) -> list:
    """Each place the text says every enforcement point is mutated."""
    prose = _prose(text)
    return [m.group(0) for rx in UNIVERSAL for m in rx.finditer(prose)]


def anchor_spans(root: Path) -> dict:
    """{path: [(first line, last line)]}: where each mutation's anchor
    lies in its file. An anchor its file does not hold reaches nothing."""
    spans: dict = {}
    for spec in sorted((root / "tools" / "mutations").glob("*.json")):
        doc = json.loads(spec.read_text(encoding="utf-8"))
        for m in doc.get("mutations", []):
            path, find = m.get("path"), m.get("find")
            if not path or not find or not (root / path).is_file():
                continue
            src = (root / path).read_text(encoding="utf-8")
            at = src.find(find)
            if at < 0:
                continue
            first = src.count("\n", 0, at) + 1
            spans.setdefault(path, []).append(
                (first, first + find.count("\n")))
    return spans


def refusals(source: str):
    """(line, lines) for each `raise` in a module: the lines a mutation
    must touch to reach it, its own and the condition of the nearest `if`
    around it in its function. A `raise` in an `except` is reached only by
    its own lines."""
    tree = ast.parse(source)
    parent = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    stop = (ast.If, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
            ast.ExceptHandler, ast.Module)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Raise):
            continue
        lines = set(range(node.lineno, node.end_lineno + 1))
        up = parent.get(node)
        while up is not None and not isinstance(up, stop):
            up = parent.get(up)
        if isinstance(up, ast.If):
            lines.update(range(up.test.lineno, up.test.end_lineno + 1))
        yield node.lineno, lines


def unreached(root: Path = ROOT) -> list:
    """(path, line) of each `raise` in the package no anchor reaches."""
    spans = anchor_spans(root)
    out = []
    for f in sorted((root / PACKAGE).glob("*.py")):
        rel = f.relative_to(root).as_posix()
        mine = spans.get(rel, [])
        for line, lines in refusals(f.read_text(encoding="utf-8")):
            if not any(lo <= n <= hi for lo, hi in mine for n in lines):
                out.append((rel, line))
    return sorted(out)


# ---- AUD-189: the accounts say what the specifications reach --------------

def test_no_account_says_every_enforcement_point_is_mutated():
    """AUD-189. While one `raise` in the package is reached by no
    specification, no account says every enforcement point is deleted in
    turn."""
    missed = unreached()
    said = {rel: claims((ROOT / rel).read_text(encoding="utf-8"))
            for rel in ACCOUNTS}
    said = {rel: words for rel, words in said.items() if words}
    assert not (missed and said), (
        f"{len(missed)} raise statements in {PACKAGE}/ are reached by no "
        f"specification, {missed[:3]} among them, and the accounts say "
        f"every one is mutated: {said}")


def test_the_measure_tells_a_reached_raise_from_an_unreached_one(tmp_path):
    """CONTROL: an anchor on a guard's condition reaches the `raise` under
    it, through a loop and across a condition wrapped over lines; an
    anchor reaches only its own file; a `raise` under another guard, and
    one in an `except`, are reached only by anchors of their own."""
    pkg = tmp_path / PACKAGE
    pkg.mkdir()
    body = ("def f(x, y):\n"
            "    for v in x:\n"
            "        if (v < 0\n"
            "                or v > 9):\n"
            "            raise ValueError(v)\n"
            "    if y is None:\n"
            "        raise TypeError(y)\n"
            "    try:\n"
            "        return int(y)\n"
            "    except ValueError:\n"
            "        raise KeyError(y)\n")
    (pkg / "m.py").write_text(body, encoding="utf-8")
    (pkg / "n.py").write_text(body, encoding="utf-8")
    specs = tmp_path / "tools" / "mutations"
    specs.mkdir(parents=True)

    def write(*anchors):
        (specs / "s.json").write_text(json.dumps({"mutations": [
            {"name": f"X{i}", "path": path, "find": find, "replace": "x"}
            for i, (path, find) in enumerate(anchors)]}), encoding="utf-8")

    write(("agent_substrate/m.py", "                or v > 9):"),
          ("agent_substrate/n.py", "        raise TypeError(y)"),
          ("agent_substrate/m.py", "        return int(y)"))
    assert unreached(tmp_path) == [
        ("agent_substrate/m.py", 7), ("agent_substrate/m.py", 11),
        ("agent_substrate/n.py", 5), ("agent_substrate/n.py", 11)]
    write(("agent_substrate/m.py", "                or v > 9):"),
          ("agent_substrate/n.py", "        raise TypeError(y)"),
          ("agent_substrate/m.py", "        raise KeyError(y)"),
          ("agent_substrate/m.py", "    if y is None:"))
    assert unreached(tmp_path) == [
        ("agent_substrate/n.py", 5), ("agent_substrate/n.py", 11)]


@pytest.mark.parametrize("said", [
    "Mutation testing of every\nenforcement point, fuzzing of every",
    "| every enforcement point bites | `tools/mutation_matrix.py` over",
    "line were deleted. Every enforcement point in this layer is therefore "
    "deleted\nin turn, and the suite must fail:",
    "| Mutation specifications for every enforcement point, run in CI; a",
    "rather than by coverage: each check is deleted in turn and the suite "
    "must fail.",
    "`authorities.json` claims that every enforcement point in "
    "`agent_substrate/` is\nverified by mutation testing.",
    "# What this proves: the authority layer's enforcement points are "
    "load-bearing\n# -- each one is deleted in turn and the suite must fail",
])
def test_each_claim_is_found_in_the_words_it_was_made_in(said):
    """CONTROL: each sentence as an account had it is found."""
    assert claims(said)


def test_a_sentence_that_denies_the_claim_is_not_it():
    """CONTROL: a sentence saying not every enforcement point is named is
    not read as saying every one is."""
    assert claims("not every enforcement point is named here") == []


# ---- AUD-190: the substrate's table of matrices -----------------------------

ROW = re.compile(
    r"^\| [^|\n]+ \| `(tools/mutations/[\w.]+\.json)` \| (\d+) \|$", re.M)
TOTAL = re.compile(r"\*\*([\d,]+) mutations across these (\d+) matrices")


def _declared(spec: str) -> int:
    return len(json.loads((ROOT / spec).read_text(encoding="utf-8"))
               ["mutations"])


def table_problems(text: str) -> list:
    """Where AGENT_SUBSTRATE's table of matrices and its total differ from
    what the specifications declare."""
    rows = ROW.findall(text)
    total = TOTAL.search(text)
    if not rows or total is None:
        return ["no table of matrices, or no total"]
    problems = [f"{spec}: the table says {n}, the specification declares "
                f"{_declared(spec)}"
                for spec, n in rows if int(n) != _declared(spec)]
    if int(total.group(1).replace(",", "")) != sum(int(n) for _, n in rows):
        problems.append(f"the total {total.group(1)} is not the rows' sum")
    if int(total.group(2)) != len(rows):
        problems.append(f"{total.group(2)} matrices, {len(rows)} rows")
    return problems


def test_the_substrate_account_counts_each_matrix_as_declared():
    """AUD-190. The table stated 429 mutations across 16 matrices, and
    fourteen of its counts were older than their specifications. Each
    count is now what its specification declares, and the total is their
    sum."""
    text = (ROOT / "AGENT_SUBSTRATE.md").read_text(encoding="utf-8")
    assert table_problems(text) == []


def test_a_count_or_a_total_that_differs_is_found():
    """CONTROL: a row's count one off, and a total one off, are found."""
    text = (ROOT / "AGENT_SUBSTRATE.md").read_text(encoding="utf-8")
    spec, n = ROW.findall(text)[0]
    row = text.replace(f"`{spec}` | {n} |", f"`{spec}` | {int(n) + 1} |", 1)
    assert any(p.startswith(spec) for p in table_problems(row))
    whole = TOTAL.search(text)
    stated = int(whole.group(1).replace(",", ""))
    off = text.replace(whole.group(0), f"**{stated + 1} mutations across "
                       f"these {whole.group(2)} matrices", 1)
    assert table_problems(off) == [
        f"the total {stated + 1} is not the rows' sum"]
