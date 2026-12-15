"""Two questions this repository kept answering wrongly, asked in one place.

WHAT FILES ARE IN THE REPOSITORY  -- three red pushes came from asking git
grep, which sees tracked files only, so a file one commit away from
existing was invisible to every structural guard.

WHAT DOES CI ACTUALLY RUN  -- the matrix makes claims about hosted
coverage, those claims live in YAML, and nothing local notices YAML
changing. Delete the full-suite job and every local check still passes.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import repo_scope as RS  # noqa: E402
import workflow_contract as WC  # noqa: E402


# --- repository scope -------------------------------------------------------

def test_a_file_one_commit_away_from_existing_is_in_scope():
    """THE defect. An untracked, unignored file will be in the next commit."""
    probe = ROOT / "tools" / "_scope_probe_a.py"
    assert not probe.exists()
    probe.write_text("# probe\n")
    try:
        assert probe.relative_to(ROOT).as_posix() in RS.repository_files("*.py")
    finally:
        probe.unlink()


def test_an_ignored_file_is_not_in_scope():
    """The invariant the tracked-only version was protecting.

    A quarantined mutation copy cannot make the import graph wrong, and
    sweeping it in would fail these guards for reasons unrelated to code.
    """
    d = ROOT / ".mutation-quarantine" / "_scope_probe"
    d.mkdir(parents=True, exist_ok=True)
    probe = d / "b.py"
    probe.write_text("import agent_substrate.store  # probe\n")
    try:
        r = subprocess.run(["git", "-C", str(ROOT), "check-ignore", "-q",
                            str(probe)], capture_output=True)
        assert r.returncode == 0, "the probe is not actually ignored"
        assert probe.relative_to(ROOT).as_posix() not in \
            RS.repository_files("*.py")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_content_search_and_file_set_agree():
    """files_matching reads in Python rather than shelling to git grep.

    Two tools with two ideas of which files exist is the disagreement this
    module exists to remove.

    The marker is ASSEMBLED rather than written literally: a literal would
    appear in this test file, which is itself in the repository, so the
    search would find two files and the assertion would be about the test
    rather than about the probe.
    """
    marker = "MARKER" + "_" + "a1b2c3d4"
    probe = ROOT / "tools" / "_scope_probe_c.py"
    probe.write_text(f"{marker} = 1\n")
    try:
        hits = RS.files_matching(marker)
        assert hits == (probe.relative_to(ROOT).as_posix(),), hits
    finally:
        probe.unlink()


def test_non_test_references_excludes_tests_and_finds_production():
    """The 'does this defence have a caller that is not its own test'
    question, which this project has had to ask three times."""
    prod = RS.non_test_references("check_egress_composition")
    assert "agent_substrate/netauth.py" in prod, (
        "the production caller added for the confused-deputy fix is gone")
    assert not [f for f in prod if f.startswith("tests/")]


def test_expired_leases_now_has_a_production_caller():
    """It had ZERO callers -- not even a test -- while being documented as
    the scheduler's input for returning stranded work to the queue. That is
    why a crashed supervisor stranded a task forever."""
    prod = RS.non_test_references("expired_leases")
    assert "agent_substrate/governed_tasks.py" in prod


def test_the_scope_helper_skips_nothing_git_lists():
    """Every skipped prefix is a hole every structural guard inherits.

    The helper once skipped a TRACKED retired corpus; that corpus left the
    tree, and a skip for it would now only hide its return. So the property
    is exact: the helper's scope is what git lists, tracked and untracked
    but not ignored, with nothing dropped.
    """
    listed = set(subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "--cached", "--others",
         "--exclude-standard"],
        capture_output=True, text=True).stdout.split("\n")) - {""}
    assert len(listed) > 300, "premise: git lists the tree"
    assert set(RS.repository_files("*")) == listed


def test_a_symbol_with_regex_metacharacters_is_searched_literally():
    """non_test_references takes a SYMBOL, not a pattern.

    Unescaped, a name like ``run(`` searches for a group that matches
    something else entirely, and a caller that is missing reads as present
    -- which is the direction that matters for a guard whose whole job is
    to notice an absent caller.
    """
    probe = ROOT / "tools" / "_scope_probe_d.py"
    literal = "zz" + "_probe(x)"
    probe.write_text(f"# {literal}\n")
    try:
        assert RS.non_test_references(literal) == (
            probe.relative_to(ROOT).as_posix(),)
        # The same string treated as a pattern matches a DIFFERENT thing:
        # "zz_probe(x)" as a regex is "zz_probe" followed by a group "x".
        assert RS.files_matching("zz" + "_probex") == ()
    finally:
        probe.unlink()


# --- workflow contract ------------------------------------------------------

def test_the_live_workflow_satisfies_its_contract():
    assert WC.problems() == ()


def test_a_missing_job_is_reported():
    body = WC.AGENT_WF.read_text(encoding="utf-8").replace(
        "\n  full-suite:\n", "\n  removed-suite:\n")
    assert any("full-suite" in x for x in WC.missing_jobs(body))


def test_a_removed_command_is_reported():
    body = WC.AGENT_WF.read_text(encoding="utf-8").replace(
        "uv run python -m pytest tests/ -q", "echo skipped")
    assert any("pytest tests/" in x for x in WC.missing_commands(body))


def _verify_line(body):
    line = next(ln for ln in body.splitlines()
                if "tools/harness_status.py verify" in ln)
    return line, line[:len(line) - len(line.lstrip())]


def test_a_command_left_in_a_comment_is_reported():
    """AUD-120. The step deleted and its command left in a comment where it
    was: the file's text still holds it, and the contract asked the text.
    A required command is one a step runs."""
    body = WC.AGENT_WF.read_text(encoding="utf-8")
    line, indent = _verify_line(body)
    body = body.replace(line, indent + "# " + line.strip(), 1)
    assert any("harness_status.py verify" in x
               for x in WC.missing_commands(body))


def test_two_commands_that_spell_a_required_one_are_not_it():
    """AUD-120. Two commands that, joined, spell a required one: neither
    runs it."""
    body = WC.AGENT_WF.read_text(encoding="utf-8")
    line, indent = _verify_line(body)
    body = body.replace(line, f"{indent}run: |\n{indent}  echo uv run python"
                        f"\n{indent}  tools/harness_status.py verify", 1)
    assert any("harness_status.py verify" in x
               for x in WC.missing_commands(body))


def test_a_mutation_spec_that_no_step_runs_is_reported():
    """Adding a matrix, running it locally and never wiring it in.

    It then protects nothing on any push, and the row citing it is claiming
    hosted coverage it does not have.
    """
    body = WC.AGENT_WF.read_text(encoding="utf-8").replace(
        "tools/mutations/agent_recovery.json", "tools/mutations/nothing.json")
    assert "tools/mutations/agent_recovery.json" in \
        WC.unrun_mutation_specs(body)


def test_every_mutation_spec_on_disk_runs_in_ci():
    assert WC.unrun_mutation_specs() == ()


def test_an_unpinned_action_is_reported():
    body = WC.AGENT_WF.read_text(encoding="utf-8").replace(
        "actions/checkout@11d5960a326750d5838078e36cf38b85af677262",
        "actions/checkout@v4")
    assert "actions/checkout@v4" in WC.uses_unpinned_actions(body)


def test_the_workflows_own_comment_is_not_reported_as_an_action():
    """A guard whose first finding is its own documentation is a guard
    nobody will believe. The header says "every `uses:` below is an
    immutable 40-hex commit object", and a loose pattern flagged it."""
    assert WC.uses_unpinned_actions() == ()


@pytest.mark.parametrize("job", sorted(WC.REQUIRED_JOBS))
def test_each_required_job_is_present_with_its_reason(job):
    assert job not in " ".join(WC.missing_jobs())
    assert WC.REQUIRED_JOBS[job]


# ---- a knob nobody turns is a comment ------------------------------------

def test_the_long_horizon_knob_is_turned_in_the_real_workflow():
    """The positive control. A check that refused every workflow is useless."""
    assert WC.unturned_knobs() == ()


def test_a_workflow_that_never_raises_the_cycle_count_is_refused():
    """The defect this closes.

    Drop `HARNESS_HORIZON_CYCLES=1200` and the suite runs at its compiled-in
    default, every assertion in it still passes, the step goes green, and the
    step's name -- "long horizon at an elevated scale" -- is a claim the run
    does not support.
    """
    body = """jobs:
  x:
    steps:
      - name: long horizon at an elevated scale
        run: |
          uv run python -m pytest tests/test_agent_long_horizon.py -q
"""
    problems = WC.unturned_knobs(body)
    assert problems, "a workflow that never sets the variable must be refused"
    assert "above its default" in problems[0]


def test_a_cycle_count_at_or_below_the_default_is_not_elevated():
    """Setting the variable is not raising it."""
    body = """jobs:
  x:
    steps:
      - run: |
          HARNESS_HORIZON_CYCLES=10 uv run python -m pytest \\
            tests/test_agent_long_horizon.py -q
"""
    assert WC.unturned_knobs(body), "10 is below the default and not elevated"


def test_the_knob_check_is_actually_consulted(monkeypatch):
    """THE TEST THE MUTATION MATRIX ASKED FOR, and the reason it exists.

    K1 deletes the one line that wires `unturned_knobs()` into `problems()`
    and SURVIVED: every other test here calls the function directly, so the
    function was covered and its *use* was not. A check that exists and is
    never consulted is D-2026-56's shape -- rules present, 5 of 24 wired --
    and it is the defect one level up from the one this check closes.

    So this drives the aggregate. `problems()` reads the workflow through
    `_text()`; give it a body that never raises the cycle count and require
    the refusal to come back from `problems()`, not from the function.
    """
    body = """jobs:
  x:
    steps:
      - name: long horizon at an elevated scale
        run: |
          uv run python -m pytest tests/test_agent_long_horizon.py -q
"""
    monkeypatch.setattr(WC, "_text", lambda: body)
    found = WC.problems()
    assert any("knob is never turned" in p for p in found), (
        "unturned_knobs() is not reached from problems(); the check can be "
        f"deleted from the aggregate with every test still passing: {found}")


def test_a_continued_command_is_read_as_one_command():
    """The sub-defect found on the way.

    `_run_commands` returned one line per line, so a command split over a
    backslash was two unrelated strings and no check could see both halves.
    This is the shape that made the knob check fail against a workflow that
    turns it.
    """
    body = """jobs:
  x:
    steps:
      - run: |
          HARNESS_HORIZON_CYCLES=9000 uv run python -m pytest \\
            tests/test_agent_long_horizon.py -q -p no:randomly
"""
    cmds = WC._run_commands(body)
    assert any("HARNESS_HORIZON_CYCLES=9000" in c
               and "test_agent_long_horizon.py" in c for c in cmds), cmds
    assert WC.unturned_knobs(body) == ()


# ---- a verifier that exists, is tested, and is never run -----------------

def test_every_verifier_with_a_matrix_is_run_against_the_real_tree():
    """The positive control, against the committed workflow."""
    assert WC.unwired_verifiers() == ()


def test_a_workflow_that_never_runs_a_verifier_is_refused():
    """The defect. Delete the step, keep the matrix, lose the verdict.

    Measured when this was written: 13 runnable verifiers carried a mutation
    specification and exactly one -- completion_matrix.py -- was named in
    REQUIRED_COMMANDS. Eleven were being run and nothing said they had to be.
    """
    body = """jobs:
  x:
    steps:
      - run: uv run python tools/completion_matrix.py
"""
    problems = WC.unwired_verifiers(body)
    assert any("tools/test_isolation.py" in p for p in problems), problems
    assert any("tools/repo_content_audit.py" in p for p in problems)


def test_mentioning_a_verifier_is_not_running_it():
    """THE DISTINCTION THIS CHECK EXISTS FOR, and the second version of it.

    The first asserted that passing a tool to the mutation harness did not
    count as running it -- and the matrix reported the corresponding operator
    as a SURVIVOR, correctly: a specification is passed as
    `tools/mutations/x.json`, which does not contain `tools/x.py`, so the
    clause guarding against it could never fire. An unfalsifiable guard
    against a risk that does not exist here.

    The risk that does exist is this one. A lint command names the file and
    runs nothing in it, and a substring test would count that as the verifier
    having reported on the tree.
    """
    body = """jobs:
  x:
    steps:
      - run: uv run ruff check tools/test_isolation.py tools/
"""
    problems = WC.unwired_verifiers(body)
    assert any("tools/test_isolation.py" in p for p in problems), (
        "a file that was linted was counted as a verifier that ran")


def test_a_verifier_that_is_executed_counts():
    """The control for the test above: matching execution, not any mention."""
    body = """jobs:
  x:
    steps:
      - run: uv run python tools/test_isolation.py
"""
    problems = WC.unwired_verifiers(body)
    assert not any("tools/test_isolation.py" in p for p in problems), problems


def test_the_harness_itself_is_exempt_and_says_why():
    """The control for the exemption: it is stated, not silent."""
    assert "tools/mutation_matrix.py" in WC.VERIFIER_EXEMPT
    assert "tools/independent_verify.py" in WC.VERIFIER_EXEMPT
    for path, why in WC.VERIFIER_EXEMPT.items():
        assert why and len(why) > 30, f"{path} is exempt without a reason"


def test_an_empty_candidate_set_is_refused(tmp_path, monkeypatch):
    """"Every verifier is run" is trivially true of no verifiers."""
    monkeypatch.setattr(WC, "MUTATIONS", tmp_path)
    problems = WC.unwired_verifiers()
    assert problems and "empty set" in problems[0]


def test_the_unwired_check_is_actually_consulted(monkeypatch):
    """K1's lesson, applied before the matrix has to teach it again.

    Every test above calls unwired_verifiers() directly. That is exactly how
    the knob check came to be deletable from problems() with a green suite.
    This one drives the aggregate.
    """
    body = """jobs:
  x:
    steps:
      - run: uv run python tools/completion_matrix.py
"""
    monkeypatch.setattr(WC, "_text", lambda: body)
    found = WC.problems()
    assert any("verifier is never run" in p for p in found), (
        f"unwired_verifiers() is not reached from problems(): {found}")


# ---- AUD-120: a verdict switched off takes none ----------------------------

def _workflows_with(edit):
    import copy
    docs = copy.deepcopy(WC._load_workflows())
    edit(docs)
    return docs


def _verify_step(docs):
    steps = docs["agent-substrate.yml"]["jobs"]["agent-substrate"]["steps"]
    return next(s for s in steps
                if "harness_status.py verify" in str(s.get("run", "")))


def test_no_workflow_switches_a_verdict_off():
    assert WC.idle_steps() == ()


@pytest.mark.parametrize("edit, why", [
    (lambda d: _verify_step(d).update({"continue-on-error": True}),
     "continue-on-error: True"),
    (lambda d: _verify_step(d).update({"if": False}), "if: False"),
    (lambda d: _verify_step(d).update({"if": "${{ false }}"}),
     "if: ${{ false }}"),
    (lambda d: d["agent-substrate.yml"]["jobs"]["full-suite"].update(
        {"continue-on-error": True}),
     "agent-substrate.yml/full-suite: continue-on-error"),
    (lambda d: d["agent-substrate.yml"]["jobs"]["full-suite"].update(
        {"if": "false"}), "agent-substrate.yml/full-suite: if: false"),
    (lambda d: d["agent-substrate.yml"]["jobs"]["mutation-shards"].update(
        {"continue-on-error": "${{ matrix.shard == 3 }}"}),
     "mutation-shards: continue-on-error"),
])
def test_a_step_or_job_whose_verdict_cannot_count_is_reported(edit, why):
    """AUD-120. A step that continues on error is green when its command
    fails; one whose condition is a literal false never runs. Either keeps
    every command and job the contract asks for in the file and takes none
    of their verdicts, which Gate I and the completion matrix read."""
    found = WC.idle_steps(_workflows_with(edit))
    assert any(why in f for f in found), found


@pytest.mark.parametrize("edit", [
    lambda d: _verify_step(d).update({"continue-on-error": False}),
    lambda d: _verify_step(d).update({"if": "always()"}),
    lambda d: _verify_step(d).update({"if": "${{ success() && true }}"}),
])
def test_a_condition_that_may_hold_is_not_reported(edit):
    """CONTROLS: continue-on-error false, and a condition that is not a
    literal false, are neither decided here nor refused."""
    assert WC.idle_steps(_workflows_with(edit)) == ()


def test_the_contract_asks_whether_a_verdict_can_count(monkeypatch):
    """problems(), what CI runs, reaches idle_steps(): deleting the call is
    a contract failure, not a quiet loss."""
    broken = _workflows_with(
        lambda d: _verify_step(d).update({"continue-on-error": True}))
    monkeypatch.setattr(WC, "_load_workflows", lambda ref=None: broken)
    assert any("a verdict that cannot count" in p for p in WC.problems())


# ---- AUD-171: a required flag a test reads is one a workflow sets ----------

#: A flag no workflow sets, spelled so this file's own text never reads it.
_PLANTED = "HARNESS_" + "PLANTED" + "_REQUIRED"


def _planted_tests(tmp_path):
    (tmp_path / "test_planted.py").write_text(
        f'import os\nREQUIRED = os.environ.get("{_PLANTED}")\n',
        encoding="utf-8")
    return tmp_path


def test_every_required_flag_a_test_reads_is_set_by_a_workflow():
    """The positive control, on the real tests and workflows."""
    assert WC.unset_required_flags() == ()


def test_a_required_flag_no_workflow_sets_is_named(tmp_path):
    """AUD-171. A flag a test reads and no workflow assigns is named; one
    that a comment mentions, or a command reads with a default, is not
    set."""
    tests = _planted_tests(tmp_path)
    assert WC.unset_required_flags("jobs: {}\n", tests) == (
        f"{_PLANTED} is read by a test and set by no workflow",)
    for unset in (f"        # the job would set {_PLANTED}=1\n",
                  f'        run: test "${{{_PLANTED}:-0}}" = 1\n'):
        assert WC.unset_required_flags(unset, tests), unset
    for assigned in (f'          {_PLANTED}: "1"\n',
                     f'          echo "{_PLANTED}=1" >> "$GITHUB_ENV"\n'):
        assert WC.unset_required_flags(assigned, tests) == (), assigned


def test_an_empty_flag_set_is_refused(tmp_path):
    """"Every flag a test reads is set" is trivially true of none."""
    problems = WC.unset_required_flags("jobs: {}\n", tmp_path)
    assert problems and "empty set" in problems[0]


def test_the_required_flag_check_is_actually_consulted(monkeypatch):
    """K1's lesson: drive the aggregate. With the agent-substrate workflow
    reduced to nothing, the flags only it sets are unset, and problems()
    must say so."""
    monkeypatch.setattr(WC, "_text", lambda: "jobs: {}\n")
    found = WC.problems()
    assert any("required flag is never set" in p for p in found), (
        f"unset_required_flags() is not reached from problems(): {found}")


# ---- AUD-172: TESTING.md says which run of the suite CI makes ---------------

def test_the_order_section_says_which_run_ci_makes():
    """AUD-172. TESTING.md said the suite is run forward and in reverse,
    and no workflow ran the reverse order. Each command of its order
    section is one a workflow runs, or the section says it is made by
    hand; and the forward run is CI's."""
    text = (ROOT / "TESTING.md").read_text(encoding="utf-8")
    section = text.split("## Order independence", 1)[1].split("\n## ", 1)[0]
    block = section.split("```sh", 1)[1].split("```", 1)[0]
    commands = [" ".join(c.split()) for c in block.strip().splitlines()]
    assert len(commands) == 2, commands
    ran = {" ".join(c.split()) for c in WC._run_commands(WC._everywhere())}
    unrun = [c for c in commands if c not in ran]
    assert unrun == [commands[1]], (
        f"the forward run is CI's and the reverse run is not: {unrun}")
    assert "made by hand" in " ".join(section.split()), (
        "the order section names a run no workflow makes and does not say "
        f"it is made by hand: {unrun}")
