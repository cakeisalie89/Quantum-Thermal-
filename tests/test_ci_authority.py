"""Who may start the AI agent, what each job holds, and who may sign.

D-2026-146 (CI-4). The agent workflow's author gate was on this branch and
nothing in the repository held it there; the workflow contract checked
action pins but not the condition, the permission set, a PR-head checkout,
or that the identities able to sign -- the agent's and the CI signer's --
can never be a release identity. A system prompt is not a security
boundary, so each rule here is a check over the parsed workflows, each with
a negative control that breaks exactly that rule in a copy and requires it
reported.

What this does NOT do: a comment-triggered workflow runs from the DEFAULT
branch's file, and repository settings (branch protection, rulesets,
environments, the app's permissions) are not in any file. Those are owner
actions, listed in docs/security/owner_actions.md; the last test here
reads the default branch's workflows and records what is still wrong there
rather than claiming the controls deployed.
"""
from __future__ import annotations

import copy
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import offline_verify as OV  # noqa: E402
import workflow_contract as WC  # noqa: E402


@pytest.fixture(scope="module")
def tree():
    return WC._load_workflows()


def _problems(docs) -> tuple:
    return WC.ai_authority_problems(docs)


def test_the_tree_holds_every_authority_rule(tree):
    assert set(tree) >= {"claude.yml", "supply-chain.yml",
                         "agent-substrate.yml"}, "the scan would be vacuous"
    assert _problems(tree) == ()


def _broken(tree, edit):
    docs = copy.deepcopy(tree)
    edit(docs)
    return _problems(docs)


def _agent_job(docs):
    return docs["claude.yml"]["jobs"]["claude"]


def _agent_action(docs):
    return next(s for s in _agent_job(docs)["steps"]
                if str(s.get("uses", "")).startswith(
                    "anthropics/claude-code-action@"))


def _checkout(docs, wf="claude.yml", job="claude"):
    return next(s for s in docs[wf]["jobs"][job]["steps"]
                if str(s.get("uses", "")).startswith("actions/checkout@"))


@pytest.mark.parametrize("edit, why", [
    # who may start the agent
    (lambda d: _agent_job(d).update(
        {"if": "contains(github.event.comment.body, '@claude')"}),
     "OWNER, MEMBER or COLLABORATOR"),
    (lambda d: _agent_job(d).update({"if": _agent_job(d)["if"].replace(
        '"COLLABORATOR"', '"COLLABORATOR", "CONTRIBUTOR"')}),
     "OWNER, MEMBER or COLLABORATOR"),
    (lambda d: _agent_job(d).update({"if": _agent_job(d)["if"].replace(
        ") && (", ") || (")}),
     "not a conjunct"),
    (lambda d: _agent_action(d)["with"].update(allowed_bots="*"),
     "sets allowed_bots"),
    (lambda d: _agent_action(d)["with"].update(
        allowed_non_write_users="*"), "sets allowed_non_write_users"),
    # what it may reach
    (lambda d: _checkout(d)["with"].update(
        ref="${{ github.event.pull_request.head.sha }}"),
     "the checkout names a ref"),
    (lambda d: _agent_job(d)["permissions"].update(
        {"administration": "write"}), "claude.yml/claude: permissions"),
    (lambda d: _agent_job(d)["permissions"].update(
        {"actions": "write"}), "claude.yml/claude: permissions"),
    # what every other job may hold
    (lambda d: d["agent-substrate.yml"]["jobs"]["full-suite"].update(
        permissions={"contents": "write"}), "full-suite: permissions"),
    (lambda d: d["agent-substrate.yml"]["jobs"]["full-suite"].update(
        permissions={"contents": "read", "id-token": "write"}),
     "full-suite: permissions"),
    (lambda d: d["supply-chain.yml"]["jobs"]["offline-verify"].update(
        permissions={"contents": "read", "id-token": "write"}),
     "offline-verify: permissions"),
    (lambda d: d["agent-substrate.yml"].update(permissions="write-all"),
     "not default-deny"),
    (lambda d: d["agent-substrate.yml"].update(
        {True: {**d["agent-substrate.yml"][True],
                "pull_request_target": None}}),
     "triggered by pull_request_target"),
    (lambda d: d["stack-verify.yml"].update(
        {True: {**d["stack-verify.yml"][True], "workflow_run": None}}),
     "triggered by workflow_run"),
    (lambda d: _checkout(d, "stack-verify.yml", "stack-verify")[
        "with"].update({"persist-credentials": True}),
     "leaves its token in the workspace"),
    (lambda d: d["stack-verify.yml"]["jobs"]["stack-verify"]["steps"]
     .append({"run": "echo ${{ github.event.comment.body }}"}),
     "expands github.event"),
    (lambda d: d["stack-verify.yml"]["jobs"]["stack-verify"]["steps"]
     .append({"run": "x", "env": {"K": "${{ secrets.ANTHROPIC_API_KEY }}"}}),
     "names secrets.ANTHROPIC_API_KEY"),
    # the CI signer never signs on a release trigger
    (lambda d: d["supply-chain.yml"][True]["push"].update(tags=["v*"]),
     "runs on a tag push"),
])
def test_each_rule_reports_its_own_violation(tree, edit, why):
    found = _broken(tree, edit)
    assert any(why in f for f in found), found



def test_the_header_says_where_the_gate_is(tree):
    """AUD-037. The header told a reader that the gate was in the action and
    not in this file, after D-2026-146 had put it in the job's condition.
    The header is where a maintainer reads what allowed_non_write_users
    would open, so it names the gate the job applies, association by
    association."""
    text = (ROOT / ".github" / "workflows" / "claude.yml").read_text(
        encoding="utf-8")
    header = text.split("\nname:", 1)[0]
    assert "not in this file" not in header
    admitted = set(re.findall(r'"([A-Z_]+)"',
                              _agent_job(tree)["if"].split("fromJSON", 1)[1]))
    assert admitted == {"OWNER", "MEMBER", "COLLABORATOR"}
    assert {a for a in admitted if a in header} == admitted, header

def test_the_agent_and_the_ci_signer_can_never_be_release_identities():
    for wf in (".github/workflows/claude.yml",
               ".github/workflows/supply-chain.yml"):
        assert wf in OV.NON_RELEASE_WORKFLOWS


def test_the_rule_reports_a_signer_a_release_policy_may_name(monkeypatch,
                                                            tree):
    """CONTROL for the test above, through the contract: drop the agent's
    workflow from the set and the contract says so."""
    monkeypatch.setattr(OV, "NON_RELEASE_WORKFLOWS",
                        OV.CI_VALIDATION_WORKFLOWS)
    assert any("claude.yml: a release policy may name it" in f
               for f in _problems(tree))


def test_the_contract_runs_the_authority_rules():
    """problems() -- what CI's workflow-contract step calls -- includes
    them, so deleting the call is a contract failure, not a quiet loss."""
    import inspect
    assert "ai_authority_problems()" in inspect.getsource(WC.problems)


def test_the_default_branch_is_judged_by_the_same_rules():
    """The deployed agent is the default branch's file, and the rule must
    read it right: its verdict on the gate is compared with an independent,
    crude reading of the raw file (does the condition mention
    author_association at all). Observed at the audit (main 096fb90): no
    gate, and two retired workflows minting OIDC tokens -- CI-1 and CI-3,
    owner actions in docs/security/owner_actions.md. This does not pass
    because the branch is fixed; it passes when the rule and the raw file
    agree, before and after the owner acts."""
    ok = subprocess.run(["git", "rev-parse", "--verify", "-q",
                         "origin/main^{commit}"], cwd=ROOT,
                        capture_output=True).returncode == 0
    if not ok:
        pytest.skip("the default branch's commit is not in this clone")
    raw = subprocess.run(["git", "show",
                          "origin/main:.github/workflows/claude.yml"],
                         cwd=ROOT, capture_output=True, text=True)
    if raw.returncode != 0:
        pytest.skip("the default branch carries no agent workflow")
    found = WC.ai_authority_problems(WC._load_workflows("origin/main"))
    rule_says_ungated = any("claude.yml: the job's condition" in f
                            for f in found)
    raw_mentions_gate = "author_association" in raw.stdout
    assert rule_says_ungated is (not raw_mentions_gate), found


# ---- AUD-119: each rule asks what GitHub evaluates, not the file's text ----
#
# The rules above were first held over text, and each let through a form of
# what it refuses. The author gate kept its text beside `|| (true)`, inside
# a disjunction or over a literal; a second job in the agent's workflow was
# never asked; and the issue's author could be read before the commenter's,
# which on an issue_comment event admits anyone's comment on an issue or a
# pull request an owner opened. A secret named outside a step, by index or
# all at once passed; so did event text in a function's argument, and a
# signer on a push with no branch filter. At 06999ab most of these cases
# were not reported and two made the guard raise; the controls after them
# are what each rule allows, and the text check refused four of those.

_MENTION = "contains(github.event.comment.body, '@claude')"
_GATE = ("contains(fromJSON('[\"OWNER\", \"MEMBER\", \"COLLABORATOR\"]'), "
         "github.event.comment.author_association || "
         "github.event.review.author_association || "
         "github.event.issue.author_association)")
_KEY = "secrets.DEPLOY_KEY"
_ALL = '["OWNER", "MEMBER", "COLLABORATOR"]'


def _if(text):
    return lambda d: _agent_job(d).update({"if": text})


def _gate_over(*fields, admitted=_ALL):
    """A gate admitting ADMITTED, reading the author_association of FIELDS
    in that order."""
    who = " || ".join(f"github.event.{f}.author_association" for f in fields)
    return f"contains(fromJSON('{admitted}'), {who})"


def _issue_first(d):
    """The tree's own condition, the issue's author read before the
    commenter's: every field and the list are still there."""
    cond = _agent_job(d)["if"]
    comment = "github.event.comment.author_association"
    issue = "github.event.issue.author_association"
    assert cond.count(comment) == 1 and cond.count(issue) == 1
    _agent_job(d)["if"] = cond.replace(comment, "@@").replace(
        issue, comment).replace("@@", issue)


def _steps(d, wf="stack-verify.yml", job="stack-verify"):
    return d[wf]["jobs"][job]["steps"]


def _second_agent_job(d):
    job = copy.deepcopy(_agent_job(d))
    job["if"] = _MENTION
    d["claude.yml"]["jobs"]["claude-quick"] = job


def _signer_on(on):
    return lambda d: d["supply-chain.yml"].update({True: on})


@pytest.mark.parametrize("edit, why", [
    # the gate: a conjunct of one expression, reading each event's actor
    (lambda d: _agent_job(d).update(
        {"if": _agent_job(d)["if"].rstrip() + " || (true)"}),
     "not a conjunct"),
    (_if(f"{_MENTION} && ({_GATE} || github.event_name == 'issues')"),
     "not a conjunct"),
    (_if(f"{_MENTION} && !{_GATE}"), "not a conjunct"),
    (lambda d: _agent_job(d).update({"if": _agent_job(d)["if"].replace(
        "github.event.comment.author_association ||",
        "'OWNER' || github.event.comment.author_association ||")}),
     "(claude: no conjunct"),
    (_issue_first, "(claude: no conjunct"),
    (_if(f"{_MENTION} && " + _gate_over("issue")), "(claude: no conjunct"),
    (_if(f"{_MENTION} && " + _gate_over("review", "issue")),
     "(claude: no conjunct"),
    (_if(f"{_MENTION} && " + _gate_over("pull_request", "comment")),
     "(claude: no conjunct"),
    (_if("${{ " + _GATE + " && " + _MENTION
         + " }} && ${{ github.event_name != '' }}"),
     "text around an expression"),
    (_if(f"{_MENTION} && {_GATE} &&"), "(claude: it cannot be read"),
    (lambda d: _agent_job(d).pop("if"), "(claude: it has no condition)"),
    (_second_agent_job, "(claude-quick: no conjunct"),
    # a secret, wherever and however it is named
    (lambda d: d["stack-verify.yml"]["jobs"]["stack-verify"].update(
        env={"K": "${{ " + _KEY + " }}"}),
     "stack-verify.yml/stack-verify: names secrets.DEPLOY_KEY"),
    (lambda d: d["stack-verify.yml"].update(
        env={"K": "${{ " + _KEY + " }}"}),
     "stack-verify.yml: names secrets.DEPLOY_KEY"),
    (lambda d: _steps(d).append(
        {"run": "x", "env": {"K": "${{ secrets['DEPLOY_KEY'] }}"}}),
     "names secrets.DEPLOY_KEY"),
    (lambda d: _steps(d).append(
        {"run": "x", "env": {"K": "${{ toJSON(secrets) }}"}}),
     "names every secret"),
    (lambda d: d["stack-verify.yml"]["jobs"]["stack-verify"].update(
        container={"image": "x", "credentials": {
            "username": "u", "password": "${{ secrets.REGISTRY }}"}}),
     "names secrets.REGISTRY"),
    (lambda d: d["stack-verify.yml"]["jobs"].update(call={
        "uses": "o/r/.github/workflows/w.yml@" + "0" * 40,
        "secrets": "inherit", "permissions": {"contents": "read"}}),
     "stack-verify.yml/call: names every secret"),
    (lambda d: _steps(d).append({"run": "x", "if": _KEY + " != ''"}),
     "names secrets.DEPLOY_KEY"),
    (lambda d: _steps(d).append(
        {"run": "x", "env": {"K": "${{ " + _KEY}}),
     "cannot read (an expression never closed"),
    (lambda d: _steps(d, "claude.yml", "claude").append(
        {"run": "x", "env": {"K": "${{ secrets.GITHUB_TOKEN }}"}}),
     "claude.yml/claude: names secrets.GITHUB_TOKEN"),
    # event text into a shell, in any form
    (lambda d: _steps(d).append(
        {"run": "echo ${{ format('{0}', github.event.comment.body) }}"}),
     "expands github.event"),
    (lambda d: _steps(d).append(
        {"run": "echo '${{ toJSON(github.event) }}'"}),
     "expands github.event"),
    (lambda d: _steps(d).append(
        {"run": "echo ${{ github['event']['comment']['body'] }}"}),
     "expands github.event"),
    (lambda d: _steps(d).append({"run": "echo '${{ toJSON(github) }}'"}),
     "expands github.event"),
    (lambda d: _steps(d).append({"run": "echo ${{ github.sha"}),
     "a run: block holds an expression this check cannot read"),
    # the CI signer, on any trigger whose ref is a tag
    (_signer_on({"push": {"paths": ["**"]}}), "push, with no branch filter"),
    (_signer_on({"push": {"tags-ignore": ["x"]}}),
     "runs on a tag push (push: tags)"),
    (_signer_on("push"), "push, unfiltered"),
    (_signer_on(["push", "workflow_dispatch"]), "push, unfiltered"),
    (lambda d: d["supply-chain.yml"][True].update(
        release={"types": ["published"]}), "runs on a release"),
    (lambda d: d["supply-chain.yml"][True].update(create=None),
     "runs on a tag's creation"),
])
def test_each_form_of_a_broken_rule_is_reported(tree, edit, why):
    """AUD-119. Every form of each rule's violation, not only the one the
    rule was written against."""
    found = _broken(tree, edit)
    assert any(why in f for f in found), found


@pytest.mark.parametrize("edit", [
    _if(f"{_MENTION} && " + _gate_over("comment", "review", "issue",
                                         admitted='["OWNER"]')),
    _if(f"{_MENTION} && {_GATE} && github.event_name != 'issues'"),
    _if("${{ " + _MENTION + " && " + _GATE + " }}"),
    _if(f"({_GATE}) && ({_MENTION})"),
    _if(f"({_MENTION} && {_GATE}) && github.event_name != ''"),
    _if(f"{_MENTION} && " + _gate_over("comment", "issue")),
    lambda d: _steps(d).append({"run": "echo ${{ github.event_name }} "
                                "${{ github.sha }} ${{ env.X }} "
                                "${{ github.event_path }}"}),
    lambda d: _agent_action(d)["with"].update(
        anthropic_api_key="${{ secrets['ANTHROPIC_API_KEY'] }}"),
    lambda d: _steps(d).append(
        {"run": "echo ${{ format('}}{0}', github.sha) }}"}),
    lambda d: d["supply-chain.yml"][True].update(
        push={"branches-ignore": ["x"]}),
])
def test_what_each_rule_allows_is_not_reported(tree, edit):
    """CONTROLS for AUD-119: a narrower list; the gate among other
    conjuncts, wrapped whole, first, or in a conjunction in parentheses;
    the comment's association read
    before the issue's; context that is not the event in a shell; the
    agent's own key by index; '}}' inside a string; a signer on branches
    only. A rule refusing these would refuse what it does not state."""
    assert _broken(tree, edit) == ()


# ---- AUD-121: the ruleset O-4 asks for names checks a pull request reports --
#
# A required check that no run reports keeps every pull request waiting:
# GitHub blocks the merge until the check is reported, and it never is.
# O-4 named six such checks. Two named a matrix job without its leg, and a
# matrix job reports one check per leg, named with its matrix values
# ("stack-verify (core)"). Four came from workflows that run only on pushes
# to this branch, so no pull request from another branch reports them.

def _pull_request_checks(tree) -> set:
    """The check names a pull request to the default branch reports: each
    job of every workflow that runs on pull_request, a matrix job once per
    leg, named with its matrix values, as a run shows them."""
    import itertools
    names = set()
    for doc in tree.values():
        on = doc.get(True, doc.get("on")) or {}
        if isinstance(on, str):
            on = {on: None}
        elif isinstance(on, list):
            on = dict.fromkeys(on)
        if "pull_request" not in on:
            continue
        only = (on["pull_request"] or {}).get("branches")
        if only is not None and "main" not in only and "**" not in only:
            continue
        for jid, job in (doc.get("jobs") or {}).items():
            name = job.get("name") or jid
            matrix = (job.get("strategy") or {}).get("matrix")
            if not matrix:
                names.add(name)
                continue
            keys = [k for k in matrix if k not in ("include", "exclude")]
            legs = [list(vs) for vs in itertools.product(
                *(matrix[k] for k in keys))] if keys else [
                list(inc.values()) for inc in matrix.get("include") or []]
            for leg in legs:
                names.add(f"{name} ({', '.join(str(v) for v in leg)})")
    return names


def _o4_required_checks() -> list:
    """The checks O-4 asks the default branch's ruleset to require: the
    backquoted names of the list under its status-check item."""
    text = (ROOT / "docs" / "security" / "owner_actions.md").read_text(
        encoding="utf-8")
    o4 = text.split("### O-4.", 1)[1].split("### O-5.", 1)[0]
    names, inside = [], False
    for line in o4.splitlines():
        if re.match(r"^  \* [a-z-]+: ", line):
            inside = True
        elif not line.startswith("    "):
            inside = False
        if inside:
            names += re.findall(r"`([^`]+)`", line)
    return names


def test_the_checks_a_pull_request_reports_are_derived_as_a_run_shows_them(
        tree):
    """CONTROL for the derivation below, against names read from a hosted
    run at 06999ab: a matrix leg carries its values, and a workflow that
    runs only on pushes reports nothing on a pull request."""
    checks = _pull_request_checks(tree)
    assert {"agent-substrate", "full-suite", "second-interpreter (3.13)",
            "stack-verify (core)", "stack-verify (full)",
            "mutation-matrices", "fenicsx"} <= checks
    assert not {"second-interpreter", "stack-verify", "sign-and-verify",
                "container-verify"} & checks


def test_every_check_o4_requires_is_one_a_pull_request_reports(tree):
    """AUD-121. Each check O-4 asks the ruleset to require is one every
    pull request to the default branch reports, by the name it carries.
    Otherwise the owner who follows O-4 exactly blocks every merge, and
    the way out is the bypass O-4 forbids."""
    required = _o4_required_checks()
    assert len(required) >= 10, f"the parse would be vacuous: {required}"
    reported = _pull_request_checks(tree)
    assert [n for n in required if n not in reported] == []
