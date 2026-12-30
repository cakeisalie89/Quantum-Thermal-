"""Every direct import is declared in a group that ships it (D-2026-74).

CI syncs every dependency group, so CI cannot see a package that arrives only
transitively. This checks the declaration instead of the environment, and
proves -- on the pyproject.toml this commit replaced -- that it would have
caught the case that happened.
"""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

import dependency_declarations as dd  # noqa: E402
import isolated_runtime  # noqa: E402


@pytest.fixture(scope="module")
def pyproject():
    return tomllib.loads((ROOT / "pyproject.toml").read_text())


def test_the_tree_declares_every_import(pyproject):
    problems, seen = dd.check(ROOT, pyproject)
    assert len(seen) > 50, f"only {len(seen)} imports seen"
    assert not problems, "\n".join(problems)


def test_the_scan_sees_the_imports_that_broke(pyproject):
    """ANTI-VACUITY for scope: tests/ is scanned, and yaml is seen there as
    an import-time import."""
    _, seen = dd.check(ROOT, pyproject)
    yaml_users = {p for p, name, eager in seen if name == "yaml" and eager}
    assert yaml_users == {"tests/test_container_workflow_contract.py"}


def test_the_check_refuses_the_pyproject_before_the_repair(pyproject):
    """The anti-vacuity control: the same tree against a pyproject without
    PyYAML reports exactly the sites that import yaml (two when D-2026-74
    was found; one left with the retired release workflow's tests; and,
    since D-2026-146, the workflow contract's authority rules, which parse
    the workflows rather than pattern-match them)."""
    before = json.loads(json.dumps(pyproject))
    before["dependency-groups"]["dev"] = [
        r for r in before["dependency-groups"]["dev"]
        if not r.startswith("pyyaml")]
    problems, _ = dd.check(ROOT, before)
    assert len(problems) == 2, problems
    assert all("imports yaml" in p for p in problems)
    assert any("tests/test_container_workflow_contract.py" in p
               and "minimal environment" in p for p in problems)
    assert any("tools/workflow_contract.py" in p for p in problems)


def test_pyyaml_is_dev_and_not_runtime(pyproject):
    """Declared where it is used -- two tests -- and not promoted."""
    d = dd.declared(pyproject)
    assert "pyyaml" in d["dev"]
    assert "pyyaml" not in d["runtime"]
    assert "pyyaml" in dd.minimal(pyproject)


def test_the_workflow_group_is_not_minimal(pyproject):
    """The group that used to supply yaml is not in a bare sync; if it were,
    the check could not have seen D-2026-74."""
    assert "snakemake" not in dd.minimal(pyproject)


@pytest.mark.parametrize("src,eager", [
    ("import numpy\n", True),
    ("from numpy import linalg\n", True),
    ("if True:\n    import numpy\n", True),
    ("def f():\n    import numpy\n", False),
    ("try:\n    import numpy\nexcept ImportError:\n    pass\n", False),
    ("try:\n    import numpy\nexcept Exception:\n    pass\n", False),
    ("try:\n    import numpy\nexcept (OSError, ModuleNotFoundError):\n"
     "    pass\n", False),
    # a try that does not catch the import failure does not guard it
    ("try:\n    import numpy\nexcept KeyError:\n    pass\n", True),
    # the else branch of a guard runs only when the body succeeded, but the
    # import there is not itself guarded
    ("try:\n    pass\nexcept ImportError:\n    pass\nelse:\n"
     "    import numpy\n", True),
])
def test_eagerness_is_decided_by_structure(src, eager):
    assert [(n, e) for _, _, n, e in dd.scan_source(src, "x.py")] == [
        ("numpy", eager)]


def test_relative_imports_are_not_packages():
    assert dd.scan_source("from . import x\nfrom .y import z\n", "x.py") == []


def test_an_eager_import_from_a_non_minimal_group_is_refused(
        pyproject, tmp_path):
    (tmp_path / "t.py").write_text("import snakemake\n")
    problems, _ = dd.check(tmp_path, pyproject, files=["t.py"])
    assert len(problems) == 1 and "minimal environment" in problems[0]


def test_a_lazy_import_must_still_be_declared_somewhere(pyproject, tmp_path):
    (tmp_path / "t.py").write_text(
        "def f():\n    import pytest_nonexistent_pkg_xyz\n")
    problems, _ = dd.check(tmp_path, pyproject, files=["t.py"])
    assert len(problems) == 1 and "no known distribution" in problems[0]


def test_a_lazy_import_from_an_extra_is_accepted(pyproject, tmp_path):
    """Control: the stack adapters import their extras lazily, and that is
    what the extras are for."""
    (tmp_path / "t.py").write_text("def f():\n    import SALib\n")
    assert dd.check(tmp_path, pyproject, files=["t.py"])[0] == []


def test_the_environmental_list_is_pinned_and_reasoned():
    # Pinned: widening it is a decision. The FEniCSx runner's five (its
    # own conda environment) and the FMI runner's fmpy (its own hash-locked
    # runtime) -- each imported only by a runner that executes in that
    # environment, never by the harness. sigstore left the list with the
    # retired release verifier: tools/supply_chain.py runs it as a module in
    # its own runtime and imports nothing from it.
    assert set(dd.ENVIRONMENTAL) == {"dolfinx", "mpi4py", "petsc4py",
                                     "basix", "ufl", "fmpy"}
    for name, why in dd.ENVIRONMENTAL.items():
        assert len(why) >= 40, f"{name}: say why"


def test_the_inventory_is_regenerated_from_pyproject_and_lock():
    """The committed inventory is exactly what pyproject + uv.lock give; it
    said 71 packages and omitted h5py before it was derived."""
    path = ROOT / dd.INVENTORY
    committed = json.loads(path.read_text())
    assert path.read_text() == dd._render(dd.build_inventory(ROOT, committed))
    names = {e["package"] for e in committed["direct_dependencies"]}
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    declared = set().union(*dd.declared(
        tomllib.loads((ROOT / "pyproject.toml").read_text())).values())
    assert names == declared
    assert f"({len(lock['package'])} packages" in committed["transitive"]


def test_the_verifier_passes_on_the_tree():
    r = subprocess.run([sys.executable, "tools/dependency_declarations.py"],
                       cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_a_stale_inventory_fails_the_verifier(tmp_path, monkeypatch):
    """The committed file said 71 packages and omitted h5py; --check must
    refuse exactly that kind of drift, not only pass on a fresh one."""
    stale = json.loads((ROOT / dd.INVENTORY).read_text())
    stale["transitive"] = "see uv.lock (71 packages; lockfile is the " \
                          "resolution authority)"
    p = tmp_path / "dependency_inventory.json"
    p.write_text(dd._render(stale))
    monkeypatch.setattr(dd, "INVENTORY", str(p))
    assert dd.main([]) == 1


def test_a_lazy_import_of_an_undeclared_real_package_is_refused(
        pyproject, tmp_path):
    """A distribution that IS installed -- transitively -- but declared
    nowhere: lazy or not, that is the D-2026-74 shape."""
    before = json.loads(json.dumps(pyproject))
    before["dependency-groups"]["dev"] = [
        r for r in before["dependency-groups"]["dev"]
        if not r.startswith("pyyaml")]
    (tmp_path / "t.py").write_text("def f():\n    import yaml\n")
    problems, _ = dd.check(tmp_path, before, files=["t.py"])
    assert len(problems) == 1 and "declared nowhere" in problems[0]


# ---------------------------------------------------------------------------
# AUD-133: the inventory's use column was carried from the committed file
# rather than measured, so the check -- which rebuilds the inventory and
# compares -- rebuilt it from itself. It said pyyaml was used by one test
# while tools/workflow_contract.py imported it too.
#
# AUD-134: three ways an import went unchecked. A guard whose handler
# raises was read as making the import optional; a file the scan could not
# read or parse was skipped without a word; and any directory named
# anywhere in the tree, Python or not, made an import of that name local.
# None is in the tree today.
# ---------------------------------------------------------------------------

def test_the_use_column_is_measured_on_every_build():
    committed = json.loads((ROOT / dd.INVENTORY).read_text())
    stale = json.loads(json.dumps(committed))
    for e in stale["direct_dependencies"]:
        e["use"] = "a use somebody recorded once"
    fresh = dd.build_inventory(ROOT, None)["direct_dependencies"]
    again = dd.build_inventory(ROOT, stale)["direct_dependencies"]
    assert [e["use"] for e in again] == [e["use"] for e in fresh]


def test_a_recorded_judgement_is_still_carried():
    """Control: what somebody decided -- the reason, the behaviour
    sensitivity, the version authority -- is carried; only the measurement
    is not."""
    committed = json.loads((ROOT / dd.INVENTORY).read_text())
    judged = json.loads(json.dumps(committed))
    judged["direct_dependencies"][0].update(
        reason="a reason somebody wrote", behavior_sensitive=True,
        version_authority="a pin somebody chose")
    built = dd.build_inventory(ROOT, judged)["direct_dependencies"][0]
    assert (built["reason"], built["behavior_sensitive"],
            built["version_authority"]) == (
        "a reason somebody wrote", True, "a pin somebody chose")


@pytest.mark.parametrize("handler", [
    "    raise\n",
    "    raise RuntimeError('numpy is required') from None\n",
    "    raise SystemExit('numpy is required')\n",
    "    sys.exit('numpy is required')\n",
    "    print('numpy is required')\n    raise\n",
    "    if True:\n        raise\n",
])
def test_a_guard_that_raises_does_not_make_an_import_optional(handler):
    """The handler ends the import anyway: where the package is missing,
    the module fails to import exactly as if the try were not there."""
    src = "try:\n    import numpy\nexcept ImportError:\n" + handler
    assert [(n, e) for _, _, n, e in dd.scan_source(src, "x.py")] == [
        ("numpy", True)]


def test_a_bare_except_that_raises_does_not_make_an_import_optional():
    src = "try:\n    import numpy\nexcept:\n    raise\n"
    assert [(n, e) for _, _, n, e in dd.scan_source(src, "x.py")] == [
        ("numpy", True)]


@pytest.mark.parametrize("src", [
    # a raise inside a function the handler defines does not run with it
    "try:\n    import numpy\nexcept ImportError:\n"
    "    def need():\n        raise RuntimeError('numpy is required')\n",
    # the first handler that catches the failure is the one that runs
    "try:\n    import numpy\nexcept ModuleNotFoundError:\n"
    "    numpy = None\nexcept ImportError:\n    raise\n",
])
def test_a_guard_that_lets_the_failure_pass_still_guards(src):
    """Control for the rule above: it reads what the handler that runs
    does, not every raise in sight."""
    assert [(n, e) for _, _, n, e in dd.scan_source(src, "x.py")] == [
        ("numpy", False)]


def test_a_raising_guard_is_checked_as_an_import_time_import(pyproject,
                                                             tmp_path):
    (tmp_path / "t.py").write_text(
        "try:\n    import snakemake\nexcept ImportError:\n    raise\n")
    problems, _ = dd.check(tmp_path, pyproject, files=["t.py"])
    assert len(problems) == 1 and "minimal environment" in problems[0], \
        problems


@pytest.mark.parametrize("name,content", [
    ("broken.py", b"def broken(:\n    import snakemake\n"),
    ("latin.py", b"import snakemake  # caf\xe9\n"),
    ("gone.py", None),
])
def test_a_file_the_check_cannot_read_is_a_problem(pyproject, tmp_path,
                                                   name, content):
    """A file the scan cannot parse is a file whose imports nobody
    checked."""
    if content is not None:
        (tmp_path / name).write_bytes(content)
    problems, _ = dd.check(tmp_path, pyproject, files=[name])
    assert len(problems) == 1 and name in problems[0] \
        and "could not be read" in problems[0], problems


def test_a_directory_with_no_python_does_not_make_a_name_local(pyproject,
                                                              tmp_path):
    (tmp_path / "t.py").write_text("import snakemake\n")
    problems, _ = dd.check(tmp_path, pyproject,
                           files=["t.py", "docs/snakemake/notes.md"])
    assert len(problems) == 1 and "minimal environment" in problems[0], \
        problems


def test_only_python_makes_a_name_local():
    names = dd.local_names(["tools/grounding_bench/run.py",
                            "docs/yaml/notes.md"])
    assert {"tools", "grounding_bench", "run"} <= names
    assert "yaml" not in names and "docs" not in names


# --- a runtime is installed from wheels, and from nothing else (AUD-362) -----

_META = "Metadata-Version: 2.1\nName: left-alone\nVersion: 1.0\n"


def _sdist(at: Path, marker: Path) -> Path:
    """A release's source, whose build leaves ``marker``."""
    files = {
        "PKG-INFO": _META,
        "pyproject.toml": (
            '[build-system]\nrequires = []\nbuild-backend = "backend"\n'
            'backend-path = ["."]\n[project]\nname = "left-alone"\n'
            'version = "1.0"\n'),
        "backend.py": f"open({str(marker)!r}, 'w').write('it ran')\n"}
    made = at / "left_alone-1.0.tar.gz"
    with tarfile.open(made, "w:gz") as tf:
        for name, text in files.items():
            info = tarfile.TarInfo(f"left_alone-1.0/{name}")
            info.size = len(text.encode())
            tf.addfile(info, io.BytesIO(text.encode()))
    return made


def _wheel(at: Path) -> Path:
    info = "left_alone-1.0.dist-info"
    files = {"left_alone.py": "", f"{info}/METADATA": _META,
             f"{info}/WHEEL": ("Wheel-Version: 1.0\nGenerator: by hand\n"
                               "Root-Is-Purelib: true\nTag: py3-none-any\n")}
    made = at / "left_alone-1.0-py3-none-any.whl"
    with zipfile.ZipFile(made, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
        zf.writestr(f"{info}/RECORD", "".join(
            f"{name},,\n" for name in (*files, f"{info}/RECORD")))
    return made


@pytest.fixture()
def release(tmp_path, monkeypatch):
    """What may be had of a release, and a lock that lists all of it, for
    the runtime called ``fmi``. No index is asked."""
    if shutil.which("uv") is None:
        pytest.skip("uv is not on PATH")
    links = tmp_path / "links"
    links.mkdir()
    for name, value in (("UV_FIND_LINKS", links), ("UV_OFFLINE", "1"),
                        ("UV_CACHE_DIR", tmp_path / "cache")):
        monkeypatch.setenv(name, str(value))

    def locked(*made: Path) -> Path:
        lock = tmp_path / "runtime.lock"
        lock.write_text("left-alone==1.0" + "".join(
            f" \\\n    --hash=sha256:"
            f"{hashlib.sha256(m.read_bytes()).hexdigest()}"
            for m in made) + "\n")
        monkeypatch.setitem(isolated_runtime.RUNTIMES, "fmi",
                            (lock, "left-alone"))
        return lock
    return links, locked


def test_a_release_with_no_wheel_is_not_built(release, tmp_path, capfd):
    """A lock lists each release's sdist as well, with its hash. An installer
    that found no wheel for its platform built one: it ran that release's
    build code, and build tools that no lock names."""
    links, locked = release
    ran = tmp_path / "ran"
    locked(_sdist(links, ran))
    with pytest.raises(subprocess.CalledProcessError):
        isolated_runtime.create("fmi", tmp_path / "runtime")
    assert not ran.exists(), "the release's build code ran"
    assert "left-alone" in capfd.readouterr().err


def test_a_release_with_a_wheel_is_installed_from_it(release, tmp_path):
    links, locked = release
    ran = tmp_path / "ran"
    lock = locked(_sdist(links, ran), _wheel(links))
    made = isolated_runtime.create("fmi", tmp_path / "runtime")
    assert made == {
        "runtime": "fmi", "left-alone": "1.0",
        "python": str(tmp_path / "runtime" / "bin" / "python"),
        "lock_sha256": hashlib.sha256(lock.read_bytes()).hexdigest()}
    assert not ran.exists()


@pytest.mark.parametrize("listed", [True, False],
                         ids=["with-another-hash", "with-no-hash"])
def test_a_wheel_that_the_lock_does_not_vouch_for_is_refused(
        release, tmp_path, listed):
    links, locked = release
    wheel = _wheel(links)
    locked(*[wheel] * listed)
    with zipfile.ZipFile(wheel, "a") as zf:
        zf.writestr("left_alone_too.py", "")
    with pytest.raises(subprocess.CalledProcessError):
        isolated_runtime.create("fmi", tmp_path / "runtime")


def test_no_workflow_builds_what_it_installs_from_a_lock_of_hashes():
    """The verification job has no uv, and installs with pip."""
    seen = []
    for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        for line in path.read_text().replace("\\\n", " ").splitlines():
            if "--require-hashes" in line and not line.lstrip().startswith(
                    "#"):
                seen.append(path.name)
                assert "--only-binary :all:" in " ".join(line.split()), line
    assert seen == ["supply-chain.yml"]
