"""No production code enforces anything with ``assert``: ``python -O``
deletes them.

WHY. ``assert`` is a debugging construct whose documented contract is that
it may vanish. This repository once enforced a governed invariant with three
of them, and under ``-O`` the refusal became a silent write (D-2026-45); a
schema check failed open the same way. Those modules are retired; the rule
outlived them because it was never about them.

THE RULE. Every tracked production Python file -- everything but the tests
-- contains no ``assert`` statement at all, and neither does the Snakefile,
the governed workflow CI runs, which is Python in Snakemake's syntax and so
is read by its tokens (AUD-173). Not a list of directories, which
is what once missed a root module: the scope is the repository's own file
list. And because a scan is a claim about text, one real enforcement of the
agent substrate is also run under ``-O`` in a fresh interpreter, where the
assert would be gone, and must still refuse.
"""
from __future__ import annotations

import ast
import io
import re
import subprocess
import sys
import tokenize
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _asserts_in(paths, root=ROOT) -> dict:
    found = {}
    for rel in paths:
        try:
            tree = ast.parse((Path(root) / rel).read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        n = sum(isinstance(node, ast.Assert) for node in ast.walk(tree))
        if n:
            found[rel] = n
    return found


def _production_python():
    sys.path.insert(0, str(ROOT / "tools"))
    from repo_scope import assert_scope_is_plausible, repository_files
    files = repository_files("*.py", include_tests=False)
    assert_scope_is_plausible(files)
    return files


def _refuse_any(found: dict) -> None:
    """The rule itself, so it can be handed a tree that breaks it."""
    assert found == {}, (
        "asserts that `python -O` deletes; make each a real refusal: "
        f"{found}")


def test_no_production_module_contains_an_assert():
    _refuse_any(_asserts_in(_production_python()))


def test_the_rule_refuses_a_tree_with_an_assert(tmp_path):
    """ANTI-VACUITY for the verdict: on a clean tree the rule never fires,
    so a rule that counted asserts and then accepted them would pass above.
    Handed a planted assert, it must refuse."""
    (tmp_path / "m.py").write_text("def f(x):\n    assert x\n",
                                   encoding="utf-8")
    with pytest.raises(AssertionError, match="python -O"):
        _refuse_any(_asserts_in(["m.py"], root=tmp_path))


def test_the_scan_covers_every_layer():
    """ANTI-VACUITY for the scope: a file from each layer, and a root
    module, is scanned."""
    files = set(_production_python())
    for rel in ("agent_substrate/store.py", "scientific/model.py",
                "scientific_ai/neural/config.py", "tools/mutation_matrix.py",
                "generate_manifest.py"):
        assert rel in files, f"{rel} is not scanned"


def test_the_scan_finds_an_assert_where_there_is_one(tmp_path):
    """ANTI-VACUITY for the rule: a planted assert is found, with its
    count."""
    (tmp_path / "m.py").write_text("def f(x):\n    assert x\n    "
                                   "assert x > 1\n", encoding="utf-8")
    assert _asserts_in(["m.py"], root=tmp_path) == {"m.py": 2}


PROBE = """
import sys
sys.path.insert(0, {root!r})
from agent_substrate.authority import (Role, State, TransitionError,
                                      TransitionRequest, check)
try:
    # the proposer verifying its own record: I4 forbids it
    check(TransitionRequest(record_id="r", src=State.UNDER_REVIEW,
                            dst=State.VERIFIED, actor="p",
                            role=Role.VERIFIER, proposer="p"))
except TransitionError as e:
    print("REFUSED")
else:
    print("ALLOWED")
"""


@pytest.mark.parametrize("optimize", [False, True], ids=["normal", "-O"])
def test_an_authority_refusal_survives_optimisation(optimize):
    """The authority gate's refusal of an illegal edge, in a fresh
    interpreter with and without ``-O``: the same answer, because it is a
    raise and not an assert."""
    argv = [sys.executable] + (["-O"] if optimize else []) + [
        "-c", PROBE.format(root=str(ROOT))]
    r = subprocess.run(argv, cwd=str(ROOT), capture_output=True, text=True,
                       timeout=120)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "REFUSED", r.stdout + r.stderr


def test_the_two_builds_are_actually_different():
    """CONTROL: under -O an assert really is gone, so the probe above is a
    test of the build and not of nothing."""
    code = "assert False, 'kept'\nprint('STRIPPED')"
    normal = subprocess.run([sys.executable, "-c", code],
                            capture_output=True, text=True)
    opt = subprocess.run([sys.executable, "-O", "-c", code],
                         capture_output=True, text=True)
    assert normal.returncode != 0 and "kept" in normal.stderr
    assert opt.returncode == 0 and opt.stdout.strip() == "STRIPPED"


# ---- AUD-173: the governed workflow refuses with a raise -------------------

def _snakefile_asserts(text: str) -> int:
    """Assert statements in a Snakefile, by its tokens: Snakemake's rule
    syntax is not Python the ast parses, and its run blocks are Python.
    ``assert`` is a keyword, so every NAME token spelling it is a statement,
    wherever it stands; the word in a string or a comment is not a NAME."""
    n = 0
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.NAME and tok.string == "assert":
            n += 1
    return n


def test_the_snakefile_enforces_with_no_assert():
    """AUD-173. The governed workflow CI runs is production code, and the
    scan above reads *.py only: its rules enforced with seventy asserts,
    which python -O deletes."""
    n = _snakefile_asserts((ROOT / "Snakefile").read_text(encoding="utf-8"))
    _refuse_any({"Snakefile": n} if n else {})


def test_the_snakefile_scan_finds_an_assert():
    """ANTI-VACUITY: an assert in a run block is counted, after a one-line
    header too, and the word in a string or a comment is not."""
    text = ('rule r:\n    run:\n        x = "assert y"  # assert z\n'
            '        assert x\n        if x: assert x\n')
    assert _snakefile_asserts(text) == 2


def test_the_workflow_s_refusal_survives_optimisation():
    """AUD-173. require(), as the Snakefile defines it, refuses in a fresh
    interpreter with and without -O: it is a raise."""
    text = (ROOT / "Snakefile").read_text(encoding="utf-8")
    m = re.search(r"^def require\(.*?(?=^\S)", text, re.S | re.M)
    assert m, "the Snakefile defines no require()"
    code = (m.group(0) + "\ntry:\n    require(False, 'refused')\n"
            "except RuntimeError as e:\n    print('REFUSED', e)\n"
            "else:\n    print('ALLOWED')\n")
    for flags in ([], ["-O"]):
        r = subprocess.run([sys.executable, *flags, "-c", code],
                           capture_output=True, text=True, timeout=60)
        assert r.stdout.strip() == "REFUSED refused", (
            flags, r.stdout, r.stderr)
