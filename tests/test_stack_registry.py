"""The stack registry as a live authority, and the documents held to it.

``stack.json`` is validated by a strict model (``tools/stack_registry.py``);
``STACK.md`` and ``README.md`` state the same statuses in prose and tables,
and each document check is a function over TEXT run twice: on the shipped
document, which must pass, and on a stale control, which must fail. A
mutation of a governed document is refused first by the retrieval corpus
allowlist, which would be a kill for the wrong reason, so these carry their
own controls (D-2026-130).
"""
from __future__ import annotations

import ast
import importlib
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import stack_registry as REG  # noqa: E402

STACK_JSON = json.loads((ROOT / "stack.json").read_text())
STACK_MD = (ROOT / "STACK.md").read_text()
REGISTRY = REG.load_registry()


def _doc(**changes):
    doc = json.loads((ROOT / "stack.json").read_text())
    doc.update(changes)
    return doc


def test_registry_validates_against_its_strict_model():
    assert REGISTRY.schema_version == REG.REGISTRY_SCHEMA_VERSION
    assert REGISTRY.label == REG.LABEL
    assert REGISTRY.authority_effect == "NONE"
    assert len(REGISTRY.elements) == len(STACK_JSON["elements"])


BLANK = "String should match pattern"


@pytest.mark.parametrize("edit,at,why", [
    (lambda d: d.update(label="anything else"), "", "label must be"),
    (lambda d: d.update(authority_effect="ADVISORY"), "authority_effect",
     "Input should be 'NONE'"),
    (lambda d: d.update(surprise="value"), "surprise",
     "Extra inputs are not permitted"),
    (lambda d: d["elements"][0].update(status="MOSTLY_ADOPTED"),
     "elements.0.status", "Input should be 'ADOPTED'"),
    (lambda d: d["elements"][0].update(verification=""),
     "elements.0.verification", "at least 1 character"),
    (lambda d: d["elements"].append(dict(d["elements"][0])), "",
     "duplicate element ids"),
    (lambda d: d["adoption_levels"].pop("ADOPTED"), "",
     "statuses not defined in adoption_levels"),
    (lambda d: next(e for e in d["elements"] if e["id"] == "fmi").update(
        status="STAGED", open_items=[]), "elements.15",
     "status STAGED with no open items"),
    (lambda d: d["retired"].append({"id": d["elements"][0]["id"],
                                    "retired_at": "0000000",
                                    "why": "both at once"}), "",
     "retired and live at once"),
    # AUD-165: a value of whitespace alone names nothing, as an empty one
    (lambda d: d["elements"][0].update(verification=" "),
     "elements.0.verification", BLANK),
    (lambda d: d["elements"][0].update(authority="\t"),
     "elements.0.authority", BLANK),
    (lambda d: d["elements"][0].update(boundary=" \n "),
     "elements.0.boundary", BLANK),
    (lambda d: next(e for e in d["elements"] if e["id"] == "fmi").update(
        status="STAGED", open_items=[" "]), "elements.15.open_items.0",
     BLANK),
    (lambda d: d["retired"][0].update(why="  "), "retired.0.why", BLANK),
    (lambda d: d["invariants"].append(" "), "invariants.5", BLANK),
])
def test_registry_rejects_edits_that_would_weaken_it(edit, at, why):
    """Each for what the edit does, and for nothing else."""
    from pydantic import ValidationError
    doc = _doc()
    edit(doc)
    with pytest.raises(ValidationError) as refused:
        REG.StackRegistry.model_validate(doc)
    (error,) = refused.value.errors()
    assert (".".join(map(str, error["loc"])), why in error["msg"]) == (
        at, True), error


def test_every_declared_element_is_documented():
    for element in REGISTRY.elements:
        assert f"| {element.doc_key} |" in STACK_MD, element.id


def _ladder_mismatches(stack_md: str) -> list:
    lines = stack_md.splitlines()
    out = []
    for element in REGISTRY.elements:
        row = next((ln for ln in lines
                    if ln.startswith(f"| {element.doc_key} |")), None)
        if row is None:
            out.append((element.id, "no row"))
            continue
        stated = re.sub(r"[*¹²³]", "",
                        row.split("|")[2]).strip()
        if stated != element.status:
            out.append((element.id, stated, element.status))
    return out


def test_the_ladder_table_states_each_elements_registered_status():
    assert _ladder_mismatches(STACK_MD) == []
    row = next(ln for ln in STACK_MD.splitlines()
               if ln.startswith("| FEniCSx |"))
    stale = STACK_MD.replace(row, row.replace("ADOPTED", "STAGED", 1))
    assert stale != STACK_MD
    assert _ladder_mismatches(stale) == [("fenicsx", "STAGED", "ADOPTED")]


def _stated_status(text: str, name: str):
    m = re.search(re.escape(name) + r"[^()]*\((ADOPTED|RESOLVED|STAGED|"
                  r"DEFERRED|RETIRED)", text)
    return m.group(1) if m else None


@pytest.mark.parametrize("eid, name", [("fenicsx", "FEniCSx"),
                                       ("fmi", "FMI 3.0"),
                                       ("openmdao", "OpenMDAO")])
def test_the_readme_states_each_integrations_registered_status(eid, name):
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert _stated_status(readme, name) == REGISTRY.by_id(eid).status
    other = "DEFERRED" if REGISTRY.by_id(eid).status != "DEFERRED" \
        else "ADOPTED"
    assert _stated_status(f"the {name} element ({other}, said here)",
                          name) == other


def test_every_element_is_settled():
    """The software-only contract requires every element in an accepted
    state; an element that is not is visible here before it is visible in
    the derived status."""
    unsettled = [e.id for e in REGISTRY.elements
                 if e.status not in REG.SETTLED]
    assert unsettled == []


def test_every_owner_exists():
    """An owner that is neither a file of this tree nor an importable module
    is a registry row about nothing."""
    for element in REGISTRY.elements:
        owner = element.owner_module
        if (ROOT / owner).exists():
            continue
        assert re.fullmatch(r"[a-z_][a-z0-9_.]*", owner), owner
        importlib.import_module(owner)


def test_every_element_adopted_on_hosted_evidence_says_where_it_ran():
    """On a hosted runner, and a job it names is a job of that workflow.
    None gives a run's number, which this test asked for or the word
    "hosted" and was named for."""
    named = 0
    for eid in ("containers", "fenicsx", "fmi", "slsa-sigstore"):
        said = REGISTRY.by_id(eid).boundary
        assert "on a hosted runner" in said, eid
        for flow, first, second in re.findall(
                r"the ([a-z-]+) ([a-z-]+) and ([a-z-]+) jobs", said):
            jobs = (ROOT / f".github/workflows/{flow}.yml").read_text(
                encoding="utf-8").split("\njobs:\n")[1]
            assert f"\n  {second}:\n" in jobs, (eid, second)
            assert f"  {first}:\n" in jobs, (eid, first)
            named += 1
    assert named == 2


def test_registry_verification_targets_exist():
    """A verification command names a Snakemake target that exists, or a
    test file that exists."""
    snakefile = (ROOT / "Snakefile").read_text()
    for element in REGISTRY.elements:
        command = element.verification.split("#")[0].strip()
        if command.startswith("snakemake"):
            target = command.split()[-1]
            if target.startswith("verification/"):
                assert target.split("/")[-1] in snakefile, target
            else:
                assert f"rule {target}:" in snakefile, target
        for path in re.findall(r"tests/test_\w+\.py", command):
            assert (ROOT / path).is_file(), path


def test_the_retired_element_is_recorded_and_not_live():
    retired = {r.id: r for r in REGISTRY.retired}
    assert "rust-selective" in retired
    assert "REJECTED" in retired["rust-selective"].why
    assert "rust-selective" not in {e.id for e in REGISTRY.elements}
    assert not (ROOT / "rust").exists()


def test_the_container_claims_no_more_than_its_runs():
    c = REGISTRY.by_id("containers")
    assert c.status == "ADOPTED"
    assert "never a scientific result" in c.boundary
    assert "| Reproducible container | ADOPTED |" in STACK_MD
    assert "@sha256:" in (ROOT / "Dockerfile").read_text(encoding="utf-8")


def test_fenicsx_is_a_verifier_never_a_producer():
    fx = REGISTRY.by_id("fenicsx")
    assert fx.status == "ADOPTED"
    assert "a verifier, never a producer" in fx.boundary
    assert fx.open_items, "the models it does not cover are outstanding"


def _unlike_the_fenicsx_solve(stack_md: str) -> list:
    """What the FEniCSx paragraph says of the solve that the solve is not."""
    said = stack_md.split("### FEniCSx", 1)[1].split("\n### ", 1)[0]
    module = ast.parse((ROOT / "integrations/fenicsx/runner.py").read_text(
        encoding="utf-8"))
    slab = next(n for n in module.body
                if isinstance(n, ast.FunctionDef) and n.name == "slab")
    (space,) = [n for n in ast.walk(slab) if isinstance(n, ast.Call)
                and ast.unparse(n.func) == "fem.functionspace"]
    family, degree = ast.literal_eval(space.args[1])
    assert family == "Lagrange"
    (step,) = [n.value for n in ast.walk(slab) if isinstance(n, ast.Assign)
               and ast.unparse(n.targets[0]) == "a"]
    # half of the conduction and of the loss at the new time, so half at the
    # old: Crank-Nicolson. All of it at the new time would be backward Euler.
    half = ast.unparse(step).count("0.5 * dt") == 2
    out = [] if set(re.findall(r"\bP(\d)\b", said)) == {str(degree)} else [
        "the elements"]
    if half is not ("Crank-Nicolson" in said) or "Euler" in said:
        out.append("the time scheme")
    return out


def test_the_stack_page_names_the_solve_the_fenicsx_check_runs():
    """It said P1/P2 elements and backward Euler, which the check never ran."""
    assert _unlike_the_fenicsx_solve(STACK_MD) == []
    for true, false, what in (
            ("P1 elements", "P1/P2 elements", "the elements"),
            ("Crank-Nicolson", "backward Euler", "the time scheme")):
        assert STACK_MD.count(true) == 1
        assert _unlike_the_fenicsx_solve(
            STACK_MD.replace(true, false)) == [what]


@pytest.mark.parametrize("eid", ["paraview-vtk", "openusd", "openmdao"])
def test_the_reimplemented_integrations_name_their_new_owner(eid):
    """The three integrations rebuilt over the generic layer are owned by
    scientific.integrations, and each says what it is not."""
    e = REGISTRY.by_id(eid)
    assert e.owner_module.startswith("scientific.integrations."), eid
    assert "not" in e.boundary.lower()
