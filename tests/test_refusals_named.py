"""A refusal a test asserts is one it names (AUD-211).

``pytest.raises(Exception)`` is satisfied by anything, the test's own mistake
included. tests/test_agent_collusion.py asked an object for a ``store`` it
does not have, and the AttributeError passed as the store refusing fabricated
evidence for as long as the test had existed. So a test that would accept any
exception says which message it expects, or reads what it caught.

What this does not establish: that the refusal named is the rule the test is
about. A typed refusal can come from another rule, or from an earlier record;
the mutation specifications answer for that, by removing the rule and
requiring a test to notice.
"""
from __future__ import annotations

import ast
from pathlib import Path

HERE = Path(__file__).resolve().parent
ANYTHING = {"Exception", "BaseException"}


def _accepts_anything(node: ast.expr) -> bool:
    if isinstance(node, ast.Tuple):
        return any(map(_accepts_anything, node.elts))
    return isinstance(node, ast.Name) and node.id in ANYTHING


def unnamed(source: str) -> list:
    """The lines whose ``pytest.raises`` would accept any exception, with no
    message to match and without reading what was caught."""
    tree = ast.parse(source)
    read = {n.id for n in ast.walk(tree)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    kept = {id(item.context_expr) for n in ast.walk(tree)
            if isinstance(n, (ast.With, ast.AsyncWith)) for item in n.items
            if isinstance(item.optional_vars, ast.Name)
            and item.optional_vars.id in read}
    return sorted(
        n.lineno for n in ast.walk(tree)
        if isinstance(n, ast.Call) and n.args
        and ast.unparse(n.func) in ("pytest.raises", "raises")
        and _accepts_anything(n.args[0])
        and not any(k.arg == "match" for k in n.keywords)
        and id(n) not in kept)


def test_every_refusal_a_test_asserts_is_named():
    found = {p.name: lines for p in sorted(HERE.glob("*.py"))
             if (lines := unnamed(p.read_text(encoding="utf-8")))}
    assert found == {}, (
        "these accept any exception and say nothing of which: name the type "
        "and the message the rule gives")


def test_the_search_sees_each_form():
    """The control: what it must find, and what it must leave alone."""
    assert unnamed(
        "with pytest.raises(Exception):\n    f()\n"
        "with pytest.raises((StoreError, Exception)):\n    f()\n"
        "with pytest.raises(BaseException) as caught:\n    f()\n"
        "pytest.raises(Exception, f)\n") == [1, 3, 5, 7]
    assert unnamed(
        "with pytest.raises(StoreError):\n    f()\n"
        "with pytest.raises(Exception, match='no edge'):\n    f()\n"
        "with pytest.raises(Exception) as caught:\n    f()\n"
        "assert 'no edge' in str(caught.value)\n") == []
