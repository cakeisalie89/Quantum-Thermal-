"""Manifest coverage-boundary tests: what final_manifest.json must cover.

Software-verification results only: a manifest records bytes, never whether
anything in them is correct.

These exist because the committed manifest was once internally consistent —
every hash it listed was correct — while silently omitting 30 tracked files
that had been added through the GitHub web UI after it was last written.
Nothing detected that, because nothing checked membership in the direction
that mattered. The audit and the decision are recorded in
``MANIFEST_BOUNDARY.md``; these tests are what keep the boundary from drifting
again.

Two kinds of test live here:

* **Hermetic generator tests** build a throwaway git repository, copy the
  generator into it, and exercise inclusion, ordering, hashing, determinism,
  new-file pickup, and drift detection against a tree whose contents the test
  controls exactly.
* **Repository invariant tests** assert the properties the real manifest must
  hold right now — in sync, self-exclusion, sorted order, and no field that
  no generator writes.
"""
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import pytest                                                    # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "generate_manifest.py"
MANIFEST = ROOT / "final_manifest.json"
HASHFILE = ROOT / "manifest_hash.txt"
DETACHED = {"final_manifest.json", "manifest_hash.txt"}

SEED_MANIFEST = {"files": []}


def _sha(path) -> str:
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def _git(repo, *args, check=True):
    return subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True, check=check)


def _run_generator(repo, *args):
    return subprocess.run([sys.executable, "generate_manifest.py", *args],
                          cwd=str(repo), capture_output=True, text=True)


@pytest.fixture
def fixture_repo(tmp_path):
    """A throwaway git repo carrying the real generator and a seed manifest."""
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "archive").mkdir()
    (repo / "alpha.py").write_text("alpha\n")
    (repo / "beta.csv").write_text("b,1\n")
    (repo / "pkg" / "mod.py").write_text("mod\n")
    (repo / "archive" / "old.bundle").write_bytes(b"\x00binary evidence\n")
    (repo / "final_manifest.json").write_text(
        json.dumps(SEED_MANIFEST, indent=2, ensure_ascii=True))
    (repo / "manifest_hash.txt").write_text("sha256: " + "0" * 64 + "\n")
    shutil.copy2(GENERATOR, repo / "generate_manifest.py")

    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "fixture@example.invalid")
    _git(repo, "config", "user.name", "fixture")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "fixture")
    return repo


def _listed(repo):
    doc = json.loads((repo / "final_manifest.json").read_text())
    return [e["filename"] for e in doc["files"]]


# ------------------------- inclusion / exclusion ---------------------------

def test_generator_covers_every_tracked_file(fixture_repo):
    assert _run_generator(fixture_repo).returncode == 0
    tracked = set(_git(fixture_repo, "ls-files").stdout.split())
    assert set(_listed(fixture_repo)) == tracked - DETACHED


def test_only_the_two_detached_files_are_excluded(fixture_repo):
    """The exclusion set is exactly two, and it is not open to extension."""
    _run_generator(fixture_repo)
    tracked = set(_git(fixture_repo, "ls-files").stdout.split())
    excluded = tracked - set(_listed(fixture_repo))
    assert excluded == DETACHED


def test_archive_and_binary_evidence_are_covered(fixture_repo):
    """Preservation and authority are separate: evidence is hashed too."""
    _run_generator(fixture_repo)
    assert "archive/old.bundle" in _listed(fixture_repo)


def test_manifest_never_lists_itself(fixture_repo):
    """No self-hash recursion: a manifest cannot contain its own digest."""
    _run_generator(fixture_repo)
    assert "final_manifest.json" not in _listed(fixture_repo)
    assert "manifest_hash.txt" not in _listed(fixture_repo)


def test_detached_hash_is_written_and_correct(fixture_repo):
    _run_generator(fixture_repo)
    text = (fixture_repo / "manifest_hash.txt").read_text()
    assert _sha(fixture_repo / "final_manifest.json") in text


# ------------------------------ correctness --------------------------------

def test_recorded_sha256_and_size_match_the_bytes(fixture_repo):
    _run_generator(fixture_repo)
    doc = json.loads((fixture_repo / "final_manifest.json").read_text())
    assert doc["files"], "expected a non-empty file list"
    for entry in doc["files"]:
        path = fixture_repo / entry["filename"]
        assert entry["sha256"] == _sha(path), entry["filename"]
        assert entry["size_bytes"] == path.stat().st_size, entry["filename"]
        assert len(entry["sha256"]) == 64


def test_path_ordering_is_stable_across_runs(fixture_repo):
    _run_generator(fixture_repo)
    first = _listed(fixture_repo)
    _run_generator(fixture_repo)
    assert _listed(fixture_repo) == first


def test_generation_is_byte_deterministic(fixture_repo):
    """Same tree in, same manifest bytes out — no timestamps, no host paths."""
    _run_generator(fixture_repo)
    first = (fixture_repo / "final_manifest.json").read_bytes()
    first_hash = (fixture_repo / "manifest_hash.txt").read_bytes()
    _run_generator(fixture_repo)
    assert (fixture_repo / "final_manifest.json").read_bytes() == first
    assert (fixture_repo / "manifest_hash.txt").read_bytes() == first_hash


def test_newly_tracked_files_are_picked_up_in_sorted_position(fixture_repo):
    """The exact failure that produced the 30-file gap must now be caught."""
    _run_generator(fixture_repo)
    before = _listed(fixture_repo)
    assert "gamma.md" not in before

    (fixture_repo / "gamma.md").write_text("gamma\n")
    _git(fixture_repo, "add", "gamma.md")
    assert _run_generator(fixture_repo).returncode == 0
    after = _listed(fixture_repo)
    assert "gamma.md" in after
    assert after == sorted(after)


def test_untracked_files_are_not_covered(fixture_repo):
    """Coverage follows git membership, not the filesystem."""
    (fixture_repo / "scratch.tmp").write_text("not tracked\n")
    _run_generator(fixture_repo)
    assert "scratch.tmp" not in _listed(fixture_repo)


# --------------------------- drift detection -------------------------------

def test_check_mode_passes_on_a_synchronised_tree(fixture_repo):
    _run_generator(fixture_repo)
    result = _run_generator(fixture_repo, "--check")
    assert result.returncode == 0, result.stderr
    assert "in sync" in result.stdout


def test_check_mode_detects_a_tracked_but_unlisted_file(fixture_repo):
    _run_generator(fixture_repo)
    (fixture_repo / "late.py").write_text("late\n")
    _git(fixture_repo, "add", "late.py")
    result = _run_generator(fixture_repo, "--check")
    assert result.returncode == 1
    assert "tracked but not listed: late.py" in result.stderr


def test_check_mode_detects_a_listed_but_untracked_file(fixture_repo):
    """The other direction: a manifest that names a file the repository no
    longer carries describes a tree that does not exist. The file is ignored
    once it leaves the index, so the report of untracked files is silent."""
    (fixture_repo / ".gitignore").write_text("beta.csv\n")
    _git(fixture_repo, "add", ".gitignore")
    _run_generator(fixture_repo)
    _git(fixture_repo, "rm", "--cached", "-q", "beta.csv")
    result = _run_generator(fixture_repo, "--check")
    assert result.returncode == 1
    assert "listed but not tracked: beta.csv" in result.stderr
    assert "untracked and not ignored" not in result.stderr


def test_check_mode_detects_changed_bytes(fixture_repo):
    """An edit that keeps the size: only the hash can tell."""
    _run_generator(fixture_repo)
    (fixture_repo / "alpha.py").write_text("ALPHA\n")
    result = _run_generator(fixture_repo, "--check")
    assert result.returncode == 1
    assert "sha256 mismatch: alpha.py" in result.stderr
    assert "size mismatch" not in result.stderr


def test_check_mode_detects_a_broken_detached_hash(fixture_repo):
    _run_generator(fixture_repo)
    (fixture_repo / "manifest_hash.txt").write_text("sha256: " + "1" * 64 + "\n")
    result = _run_generator(fixture_repo, "--check")
    assert result.returncode == 1
    assert "manifest_hash.txt does not match" in result.stderr


# --------------------- invariants of the real repository -------------------

def test_repository_manifest_excludes_exactly_the_detached_pair():
    listed = {e["filename"]
              for e in json.loads(MANIFEST.read_text())["files"]}
    tracked = set(subprocess.run(["git", "-C", str(ROOT), "ls-files"],
                                 capture_output=True,
                                 text=True).stdout.split("\n")) - {""}
    assert tracked - listed == DETACHED
    assert not listed - tracked


def test_repository_detached_hash_matches():
    assert _sha(MANIFEST) in HASHFILE.read_text()


def test_coverage_policy_is_declared_and_says_provenance_not_authority():
    policy = json.loads(MANIFEST.read_text())["coverage_policy"]
    assert policy["record_type"] == "PROVENANCE"
    assert sorted(policy["exclusions"]) == sorted(DETACHED)
    assert "AUTHORITIES.md" in policy["authority_register"]
    assert "--check" in policy["drift_check"]


def test_every_field_is_one_the_generator_writes():
    """A narrative field with no generator is a claim nothing re-derives:
    the manifest carries paths, sizes, hashes and its own policy only."""
    doc = json.loads(MANIFEST.read_text())
    assert set(doc) == {"schema", "package", "coverage_policy", "files",
                        "self_hash_policy"}
    assert all(set(e) == {"filename", "size_bytes", "sha256"}
               for e in doc["files"])


# ------------- semantic verification, distinct from byte coverage -----------

def _rehash(repo):
    digest = hashlib.sha256(
        (repo / "final_manifest.json").read_bytes()).hexdigest()
    (repo / "manifest_hash.txt").write_text(f"sha256: {digest}\n")


def test_check_refuses_a_field_no_generator_writes(fixture_repo):
    """Bytes all correct, detached hash correct, and an added narrative
    field: still drift."""
    _run_generator(fixture_repo)
    doc = json.loads((fixture_repo / "final_manifest.json").read_text())
    doc["verdict"] = "everything passed"
    (fixture_repo / "final_manifest.json").write_text(
        json.dumps(doc, indent=2, ensure_ascii=True))
    _rehash(fixture_repo)
    result = _run_generator(fixture_repo, "--check")
    assert result.returncode == 1, "an unwritten field passed --check"
    assert "fields no generator writes" in result.stderr


def test_check_refuses_an_out_of_order_list(fixture_repo):
    _run_generator(fixture_repo)
    doc = json.loads((fixture_repo / "final_manifest.json").read_text())
    doc["files"].reverse()
    (fixture_repo / "final_manifest.json").write_text(
        json.dumps(doc, indent=2, ensure_ascii=True))
    _rehash(fixture_repo)
    result = _run_generator(fixture_repo, "--check")
    assert result.returncode == 1
    assert "sorted path order" in result.stderr


def test_documented_ordering_policy_matches_the_generator(fixture_repo):
    """Sorted by path, as the docstring and the coverage policy say."""
    (fixture_repo / "aaa_new.py").write_text("new\n")
    (fixture_repo / "zzz_new.py").write_text("new\n")
    _git(fixture_repo, "add", "-A")
    _git(fixture_repo, "commit", "-qm", "add two")
    _run_generator(fixture_repo)
    listed = _listed(fixture_repo)
    assert listed == sorted(listed)
    assert listed[0] == "aaa_new.py" and listed[-1] == "zzz_new.py"
    src = GENERATOR.read_text(encoding="utf-8")
    assert "sorted path order" in src.split('"""')[1]


# ---------------------------------------------------------------------------
# RO-Crate CLI: `ro_crate_tools.py build` used to create a stray build/ tree,
# because the positional argument is a destination, not a subcommand.
# ---------------------------------------------------------------------------

def test_ro_crate_cli_refuses_subcommand_shaped_directory(tmp_path):
    import subprocess as _sp
    import sys as _sys
    r = _sp.run([_sys.executable, "ro_crate_tools.py", "build"],
                cwd=str(ROOT), capture_output=True, text=True, timeout=120)
    assert r.returncode == 2, r.stdout
    assert "reads as a subcommand" in r.stdout
    assert not (ROOT / "build").exists(), \
        "the mistaken invocation must not create a stray directory"


@pytest.mark.parametrize("flag", ["--validate", "--check", "--build", "-x"])
def test_ro_crate_cli_refuses_an_unknown_option_as_a_directory(flag):
    """An unknown OPTION must not become an output path.

    The subcommand guard covered word-shaped typos only, so `--validate`
    (there is no such flag -- the subcommand is `validate`) fell through to
    the positional branch and created a directory literally named
    "--validate" in the repository root.
    """
    import subprocess as _sp
    import sys as _sys
    r = _sp.run([_sys.executable, "ro_crate_tools.py", flag],
                cwd=str(ROOT), capture_output=True, text=True, timeout=120)
    assert r.returncode == 2, r.stdout
    assert "unknown option" in r.stdout
    assert not (ROOT / flag).exists(), \
        f"the mistaken invocation created a stray {flag!r} directory"


def test_ro_crate_cli_validate_subcommand_works():
    """The real spelling still has to work, or the guard is just a wall."""
    import subprocess as _sp
    import sys as _sys
    r = _sp.run([_sys.executable, "ro_crate_tools.py", "validate"],
                cwd=str(ROOT), capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr
    # The verdict line itself: "VALID" in the upper-cased output held
    # whatever the verdict, since the first line reads "RO-Crate
    # validation".
    assert "RESULT: VALID" in r.stdout, r.stdout


def test_ro_crate_cli_still_accepts_an_explicit_directory(tmp_path):
    import subprocess as _sp
    import sys as _sys
    dest = tmp_path / "crate-out"
    r = _sp.run([_sys.executable, "ro_crate_tools.py", "--output", str(dest)],
                cwd=str(ROOT), capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (dest / "ro-crate-metadata.json").exists()
