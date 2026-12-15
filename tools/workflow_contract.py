"""What the hosted workflows must still contain, checked locally.

WHY A ROW ABOUT CI NEEDS CODE

The completion matrix claims things about hosted verification: that every
mutation matrix runs, that the full pytest suite runs, that the substrate
is exercised on a second interpreter. Those claims live in YAML, and YAML
is not something a test suite notices changing. Delete the full-suite job
and every local check still passes; the row keeps claiming coverage that
no longer exists, and the only thing that would tell you is a hosted run
that no longer fails.

So the claims are written down as a CONTRACT and checked here. This is the
same discipline as the completion validator: a statement about the system
is worth having only if something refuses when it stops being true.

WHAT THIS IS NOT

It does not run the workflows, and it does not know whether a hosted run
passed -- that is read from the API, per SHA, and no local check can
substitute for it. It answers one narrower question: does the workflow
still SAY it does what the matrix says it does.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mutation_shards as MS  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
MUTATIONS = ROOT / "tools" / "mutations"

AGENT_WF = WORKFLOWS / "agent-substrate.yml"

#: Jobs agent-substrate.yml must define, and why the matrix leans on each.
REQUIRED_JOBS = {
    "agent-substrate": "the verifiers, the audits, the agent suites and the "
                       "governed runs",
    "full-suite": "the FULL pytest suite",
    "second-interpreter": "the substrate on a Python other than the pin",
    "dispatch-sensitivity": "the FULL suite on a NumPy without AVX-512. "
                            "GitHub's runners have it, so every other job "
                            "here measures one side of the dispatch and only "
                            "one. Required, so that deleting the job is a "
                            "contract failure rather than a quiet loss of "
                            "the only thing that looks there",
    "mutation-shards": "every mutation specification, in the deterministic "
                       "shards tools/mutation_shards.py plans; each spec "
                       "keeps its baseline, null control and restore check",
    "mutation-matrices": "the aggregate: green only when every shard's "
                         "result is success, so a lost or cancelled shard "
                         "is red rather than absent",
}

#: Commands a step of agent-substrate.yml must run: in a step's run:, not
#: merely somewhere in the file's text (AUD-120).
REQUIRED_COMMANDS = (
    ("uv run python tools/completion_matrix.py",
     "the matrix is self-consistent"),
    ("uv run python generate_manifest.py --check",
     "derived artifacts are in step with their sources"),
    ("uv run python ro_crate_tools.py validate",
     "the RO-Crate validates"),
    ("uv run python tools/repo_content_audit.py --check",
     "the tree carries none of the retired hardware programme, and the "
     "committed content audit is the one the tree produces"),
    ("uv run python tools/repo_inventory.py check --applied",
     "every baseline file is classified and its disposition applied"),
    ("uv run python tools/harness_status.py verify",
     "the completion status is the one the evidence derives"),
    ("uv run python tools/neural.py verify",
     "the learned-model evidence re-derives: exact counts, abstract "
     "validation of the ~1T configuration, the digest chain, the claims "
     "(NF-1T)"),
    ("uv run python tools/typecheck_scope.py check",
     "the active type-check scope"),
    ("uv run python -m pytest tests/ -q",
     "the complete pytest suite, in full-suite"),
    ("uv run python tools/corpus_allowlist.py",
     "the corpus allowlist still describes the committed corpus, so adding "
     "a governed document without reviewing it into the list fails here "
     "rather than at some later read"),
)


def _text() -> str:
    return AGENT_WF.read_text(encoding="utf-8")


def missing_jobs(text: str | None = None) -> tuple:
    body = _text() if text is None else text
    return tuple(sorted(
        f"{name}: {why}" for name, why in REQUIRED_JOBS.items()
        if not re.search(rf"^  {re.escape(name)}:\s*$", body, re.MULTILINE)))


def _run_commands(body: str) -> list:
    """Every line a workflow will actually EXECUTE, and nothing else.

    A first version of this scanned the whole file, and immediately reported
    two groups that do not exist -- both of them quoted inside COMMENTS
    explaining the defect it was written for. Matching the text of a file is
    not the same as matching what the file runs, which is the proxy error
    this repository keeps finding in its own instruments.

    So: ``run: <cmd>`` on one line, and the indented block under ``run: |``,
    with comment lines dropped. A ``#`` inside a quoted shell string would be
    dropped too; no command here has one, and the alternative is a shell
    parser.

    BACKSLASH CONTINUATIONS ARE JOINED. A command split over three lines is
    one command, and returning it as three was the same substitution one level
    down: it made the line ending in a continuation and the line carrying
    ``tests/test_agent_long_horizon.py`` two unrelated strings, so a check
    asking whether that suite runs with HARNESS_HORIZON_CYCLES set could never
    see both. It would have done the same to a continued ``uv sync --frozen``
    followed by its ``--group`` argument.
    """
    out, block_indent = [], None
    for line in body.splitlines():
        stripped = line.strip()
        if block_indent is not None:
            indent = len(line) - len(line.lstrip())
            if stripped and indent < block_indent:
                block_indent = None
            elif not stripped.startswith("#"):
                if out and out[-1].endswith("\\"):
                    out[-1] = out[-1][:-1].rstrip() + " " + stripped
                else:
                    out.append(stripped)
                continue
        m = re.match(r"^(\s*)-?\s*run:\s*(\|.*)?$", line)
        if m and m.group(2):
            block_indent = len(m.group(1)) + 1
            continue
        m = re.match(r"^\s*-?\s*run:\s+(\S.*)$", line)
        if m:
            block_indent = None
            out.append(m.group(1).strip())
    return out


def undefined_dependency_groups() -> tuple:
    """`--group NAME` in a command a workflow runs, where NAME is not a group.

    THE TRAP THIS CLOSES. The dispatch-sensitivity job shipped with
    ``uv sync --frozen --group stack``. There is no ``stack`` group -- the
    project defines ``dev`` and ``workflow`` -- and uv refused in one second
    with "Group `stack` is not defined in the project's `dependency-groups`
    table", taking the whole job with it on its first run.

    Nothing local could have caught it. A local run reuses an already-synced
    ``.venv`` and never executes the sync line at all, so the command was
    written, reviewed by eye, and first executed on a hosted runner. Reading
    what the sibling jobs use would have found it; so does this, and this does
    not depend on anyone remembering to look.
    """
    try:
        import tomllib
    except ModuleNotFoundError:                     # pragma: no cover
        return ()
    with open(ROOT / "pyproject.toml", "rb") as fh:
        groups = set(tomllib.load(fh).get("dependency-groups", {}))
    if not groups:
        return ("pyproject.toml defines no dependency-groups; a --group "
                "check against an empty set would pass everything",)
    bad, scanned = [], 0
    for wf in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        for cmd in _run_commands(wf.read_text(encoding="utf-8")):
            scanned += 1
            for name in re.findall(r"--group[= ]\s*([A-Za-z0-9_.-]+)", cmd):
                if name not in groups:
                    bad.append(f"{wf.name}: --group {name} in {cmd!r} "
                               f"(defined: {sorted(groups)})")
    if not scanned:
        return ("no run: command was found in any workflow; a --group check "
                "over nothing would pass everything",)
    return tuple(sorted(set(bad)))


def missing_commands(text: str | None = None) -> tuple:
    """A required command no step runs (AUD-120).

    The text of the file used to be asked, comments and all, so a step
    deleted with its command left in a comment above it still satisfied
    the contract: the proxy error _run_commands() was written against. The
    commands each step runs are asked now, one to a line, so a required
    command cannot be found across the boundary of two.
    """
    body = _text() if text is None else text
    flat = "\n".join(" ".join(c.split()) for c in _run_commands(body))
    return tuple(sorted(
        f"{cmd}: {why}" for cmd, why in REQUIRED_COMMANDS
        if " ".join(cmd.split()) not in flat))


def unrun_mutation_specs(text: str | None = None) -> tuple:
    """Mutation specs on disk that no workflow step runs.

    THE failure this catches: adding a matrix, running it locally, and
    never wiring it in. It then protects nothing on any push, and the row
    citing it is claiming hosted coverage it does not have.
    """
    body = _text() if text is None else text
    flat = " ".join(body.split())
    out = []
    for spec in sorted(MUTATIONS.glob("*.json")):
        rel = spec.relative_to(ROOT).as_posix()
        if rel not in flat:
            out.append(rel)
    return tuple(out)


def uses_unpinned_actions(text: str | None = None) -> tuple:
    """Any ``uses:`` that is not a 40-hex commit object.

    RELEASE_POLICY #3. A moving tag is a supply-chain hole: the workflow
    that verifies this repository would be running whatever that tag points
    at today.
    """
    body = _text() if text is None else text
    bad = []
    # Anchored to a real YAML key, and NOT to end-of-line. Both halves were
    # learned the hard way in one sitting.
    #
    # Unanchored, the pattern matched the workflow's own header comment --
    # "every `uses:` below is an immutable 40-hex commit object" -- and
    # reported that sentence's backtick as an unpinned action. A guard
    # whose first finding is its own documentation is a guard nobody
    # believes.
    #
    # Then anchoring it to `\s*$` was worse and quieter: every real `uses:`
    # in this repository carries a trailing `# v4` comment, so the pattern
    # matched NOTHING and the checker reported "every action pinned" having
    # examined zero actions. Its own test caught that, which is the whole
    # reason the negative cases are tested at all.
    for m in re.finditer(r"^\s*(?:-\s+)?uses:\s*(\S+)", body,
                         re.MULTILINE):
        ref = m.group(1)
        if ref.startswith("#"):                      # a bare comment line
            continue
        if "@" not in ref:
            bad.append(ref)
            continue
        _, _, sha = ref.rpartition("@")
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            bad.append(ref)
    return tuple(sorted(set(bad)))


def unturned_knobs(text: str | None = None) -> tuple:
    """A knob nobody turns is a comment.

    `tests/test_agent_long_horizon.py` compiles in a default cycle count and
    reads `HARNESS_HORIZON_CYCLES` to raise it. The workflow has a step called
    "long horizon at an elevated scale" that sets it, and nothing checked that
    the step still does: drop the assignment and the suite runs at its default,
    every assertion in it still passes, the step goes green, and its name is a
    claim the run does not support.

    The default is re-derived from the test's own source rather than repeated
    here, so raising it there cannot silently satisfy this.
    """
    src = (ROOT / "tests" / "test_agent_long_horizon.py")
    if not src.exists():
        return (f"{src.name} is gone; the long-horizon claim has no subject",)
    m = re.search(r'CYCLES\s*=\s*int\(os\.environ\.get\(\s*'
                  r'"HARNESS_HORIZON_CYCLES",\s*"(\d+)"\s*\)\)',
                  src.read_text(encoding="utf-8"))
    if not m:
        return ("cannot find the HARNESS_HORIZON_CYCLES default in "
                f"{src.name}; this check cannot say whether the knob is "
                "turned above it",)
    default = int(m.group(1))
    elevated = []
    for cmd in _run_commands(text if text is not None else _text()):
        if "test_agent_long_horizon.py" not in cmd:
            continue
        for value in re.findall(r"HARNESS_HORIZON_CYCLES=(\d+)", cmd):
            if int(value) > default:
                elevated.append(int(value))
    if not elevated:
        return (f"no workflow command runs test_agent_long_horizon.py with "
                f"HARNESS_HORIZON_CYCLES above its default of {default}; the "
                "elevated-scale step would run the default scale and pass",)
    return ()


def unset_required_flags(text: str | None = None,
                         tests: Path | None = None) -> tuple:
    """A required flag nobody sets is a skip that looks like a guard.

    A test that skips without a runtime, a namespace or history reads a
    HARNESS_..._REQUIRED flag and fails instead where CI sets it, so a job
    that synced the wrong environment, or fetched too little history, cannot
    go green by skipping (TESTING.md). The repository inventory's derivation
    test read a flag no workflow set, and its "absence FAILS" held nowhere
    (AUD-171). The flags are re-derived from the tests' own source; a flag
    counts as set only where a workflow assigns it, outside a comment, and
    not where a command reads it with a default.
    """
    root = tests if tests is not None else ROOT / "tests"
    read = set()
    for src in sorted(root.glob("*.py")):
        read |= set(re.findall(r"\bHARNESS_[A-Z0-9_]+_REQUIRED\b",
                               src.read_text(encoding="utf-8")))
    if not read:
        return ("no test reads a required flag; this check would pass over "
                "an empty set",)
    body = text if text is not None else _everywhere()
    lines = [ln for ln in body.splitlines()
             if not ln.lstrip().startswith("#")]
    assigned = set(re.findall(
        r"(?<![\w{$])(HARNESS_[A-Z0-9_]+_REQUIRED)\s*[:=](?!-)",
        "\n".join(lines)))
    return tuple(f"{flag} is read by a test and set by no workflow"
                 for flag in sorted(read - assigned))


#: Verifiers that are NOT expected to appear as a standalone workflow command,
#: each with the reason. Anything else carrying a mutation specification has to
#: be run against the real tree somewhere.
VERIFIER_EXEMPT = {
    "tools/attach_hosted_evidence.py":
        "a WRITER, not a verifier: it records a row's hosted evidence from "
        "runs the GitHub API shows green on one commit, run by hand in an "
        "evidence commit; the completion matrix validator, which is run, "
        "derives what that evidence covers",
    "tools/mutation_matrix.py":
        "it IS the harness; its invocation is `mutation_matrix.py <spec>` and "
        "unrun_mutation_specs() already requires every specification to be "
        "passed to it",
    "tools/independent_verify.py":
        "a subprocess verifier spawned by agent_substrate/separate_verify.py "
        "with a log path on argv, exercised by the agent suites; it is not a "
        "standalone gate and has no tree-wide verdict to report",
    "tools/grounding_bench/run.py":
        "a research benchmark, not a verifier: it reports a measurement of "
        "scripted agents over seeded worlds and has no verdict on the tree "
        "to take. Its suite runs the real code -- run(), main() and the "
        "protocol -- and re-derives a committed seed of its results "
        "(D-2026-159)",
    "tools/rc2_reference.py":
        "a reference computation, not a verifier: given a network's "
        "parameters it prints the closed form's temperatures and the rounding "
        "bound it states, and has no verdict on the tree to take. The RC "
        "family's judge loads it by path (tools/adversarial_eval.py), and "
        "tests/test_rc_counterfactuals.py holds temperatures() to the bound "
        "it states and checked() to the networks it refuses (AUD-034)",
}


def _everywhere() -> str:
    """Every committed workflow: a verifier whose runtime only one job
    installs (the RO-Crate validator, FEniCSx, FMI) is
    run there, and that counts."""
    return "\n".join([_text()] + [
        wf.read_text(encoding="utf-8")
        for wf in sorted(WORKFLOWS.glob("*.yml")) if wf != AGENT_WF])


def unwired_verifiers(text: str | None = None) -> tuple:
    """A verifier that exists, is tested, has a mutation matrix -- and that
    nothing requires the workflow to actually RUN.

    K1 of the repo-contract specification made this concrete one level down: a
    check can be deleted from `problems()` while every test still passes,
    because the tests called the function and nothing tested its use. The same
    hole exists one level out, for the tools themselves. Delete the workflow
    step that runs `tools/test_isolation.py` and keep its mutation step, and
    everything here is still satisfied -- the tool exists, its tests pass, its
    specification is wired -- while the 107 collections it performs never run
    again. A mutation matrix scores a tool's TESTS, never its verdict on the
    actual repository.

    Measured when this was written: 13 runnable verifiers carried a mutation
    specification and exactly one, completion_matrix.py, was named in
    REQUIRED_COMMANDS. Eleven were being run and nothing said they had to be.

    The candidate set is re-derived from the specifications on disk rather than
    listed here, so a verifier added with a matrix is covered without anyone
    remembering to add it.
    """
    candidates = set()
    for spec in sorted(MUTATIONS.glob("*.json")):
        for m in json.loads(spec.read_text(encoding="utf-8"))["mutations"]:
            path = m["path"]
            if (path.startswith("tools/") and path.endswith(".py")
                    and "/mutations/" not in path):
                candidates.add(path)
    if not candidates:
        return ("no mutation specification names a tools/*.py file; this "
                "check would pass over an empty set",)

    runnable = set()
    for path in candidates:
        src = (ROOT / path)
        if not src.exists():
            return (f"{path} is mutated by a specification and does not "
                    "exist",)
        body = src.read_text(encoding="utf-8")
        if "def main" in body and '__main__' in body:
            runnable.add(path)
    if not runnable:
        return ("no mutated tools/*.py is runnable; the set this check "
                "reasons about is empty",)

    # EXECUTED, not merely mentioned.
    #
    # The first version asked whether the path appeared in a command that was
    # not a mutation_matrix invocation. The matrix reported that mutation as a
    # SURVIVOR and it was right to: a specification is passed as
    # `tools/mutations/x.json`, which does not contain `tools/x.py`, so the
    # clause could never fire. An unfalsifiable guard, aimed at a risk that
    # does not exist in this configuration.
    #
    # The risk that DOES exist is the opposite one: `ruff check
    # tools/test_isolation.py` mentions the tool without running it, and a
    # substring test counts that as the verifier having reported on the tree.
    # So match the shape of execution.
    executed = set()
    cmds = _run_commands(text if text is not None else _everywhere())
    for cmd in cmds:
        # Interpreter flags (``python3 -I``) come before the script and are
        # not it: an isolated run is still a run.
        for m in re.finditer(
                r"(?:^|\s)(?:uv run )?python3?(?:\s+-[A-Za-z]+)*\s+(\S+)",
                cmd):
            executed.add(m.group(1))
    out = []
    for path in sorted(runnable - set(VERIFIER_EXEMPT)):
        if path not in executed:
            out.append(
                f"{path} carries a mutation specification and is never run "
                "directly by the workflow; its tests would keep passing and "
                "its verdict on the real tree would never be taken")
    return tuple(out)


# ---- who may act, and with what (CI-4, D-2026-146) -------------------------
#
# The checks above say what the workflows RUN. These say what each of them
# may DO: which job holds which token, who can start the one that runs an AI
# agent with write access, and that nothing the agent can reach signs a
# release. They are checked here, in the repository, because a system
# prompt is not a security boundary -- but a check in the repository is not
# one either until the platform enforces it: a workflow triggered by a
# comment runs from the DEFAULT branch's file, so none of this governs the
# deployed agent until the default branch carries it (owner action;
# docs/security/owner_actions.md).

#: The one workflow that runs an AI agent holding write access.
AGENT_WORKFLOW = "claude.yml"
#: Exactly what that job holds. Widening it is a decision, made here.
AGENT_PERMISSIONS = {"contents": "write", "pull-requests": "write",
                     "issues": "write", "id-token": "write",
                     "actions": "read"}
#: The author associations GitHub computes for people who already have
#: write access. Not settable by the commenter.
AGENT_ASSOCIATIONS = ("OWNER", "MEMBER", "COLLABORATOR")
#: The only other job that may mint an OIDC token: the CI signer, whose
#: identity no release policy may name (tools/offline_verify.py).
SIGNING_JOBS = {("supply-chain.yml", "sign-and-verify"):
                {"contents": "read", "id-token": "write"}}
#: Triggers that run with this repository's secrets on input from elsewhere.
FORBIDDEN_TRIGGERS = ("pull_request_target", "workflow_run")
#: Options of the agent action that admit untrusted principals.
AGENT_OPTIONS_FORBIDDEN = ("allowed_non_write_users", "allowed_bots")
#: The one secret any workflow may name, and the workflow that may.
AGENT_SECRET = "secrets.ANTHROPIC_API_KEY"
AGENT_SECRET_NAME = AGENT_SECRET.split(".", 1)[1].upper()
#: The fields whose author_association the gate may read, in the order it
#: must read them: each event's ACTOR first. An issue_comment event carries
#: the issue as well as the comment, so the issue's author read before the
#: commenter admits anyone's comment on an issue or pull request that an
#: owner opened. A review event carries no issue; an issues event only the
#: issue, whose author opened it.
AGENT_GATE_FIELDS = ("comment", "review", "issue")


# ---- GitHub's expression language, read as GitHub reads it (AUD-119) -------
#
# The rules below were first held over text: a substring for the author
# gate, a regex for a secret, another for event text in a shell. Each let
# through a form of what it refuses. `|| (true)` after the gate kept the
# gate's text; the issue's author read before the commenter's kept every
# field the check asked for; a second job was never asked; secrets['X'], a
# job's env and `secrets: inherit` named no `secrets.X` inside a step;
# format('{0}', github.event.comment.body) does not begin with github.event.
# So an expression is parsed, and each rule asks the parse.

class ExpressionError(ValueError):
    """An expression the rules cannot read: reported, never passed over."""


_TOKEN = re.compile(
    r"\s*(?:(?P<str>'(?:[^']|'')*')"
    r"|(?P<num>-?(?:0[xX][0-9a-fA-F]+|[0-9]+(?:\.[0-9]+)?"
    r"(?:[eE][+-]?[0-9]+)?))"
    r"|(?P<op>&&|\|\||==|!=|<=|>=|[<>!()\[\],.*])"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_-]*))")
_KEYWORDS = {"true": True, "false": False, "null": None}


def _tokenize(src: str) -> list:
    out, at = [], 0
    while src[at:].strip():
        m = _TOKEN.match(src, at)
        if m is None:
            raise ExpressionError(f"cannot read {src[at:].strip()[:24]!r}")
        kind = str(m.lastgroup)       # every alternative is a named group
        out.append((kind, m.group(kind)))
        at = m.end()
    return out


def parse_expression(src: str) -> tuple:
    """SRC, an expression without its ``${{ }}``, as a tree of tuples:
    ("lit", value), ("ctx", name), ("prop", of, name), ("index", of, key),
    ("call", name, args), ("not", x), ("cmp", op, a, b), ("and", terms),
    ("or", terms). && and || are flattened through parentheses, so a
    top-level ("and", terms) lists every conjunct. A function's name is
    lower-cased, as GitHub matches it; every other name is kept as written.
    """
    toks, at = _tokenize(src), 0

    def peek(*ops):
        return at < len(toks) and toks[at][0] == "op" and toks[at][1] in ops

    def take(op):
        nonlocal at
        if not peek(op):
            got = toks[at][1] if at < len(toks) else "the end"
            raise ExpressionError(f"expected {op!r}, found {got!r}")
        at += 1

    def junction(kind, op, sub):
        nonlocal at
        terms: list = []
        while True:
            t = sub()
            terms.extend(t[1] if t[0] == kind else (t,))
            if not peek(op):
                break
            at += 1
        return terms[0] if len(terms) == 1 else (kind, tuple(terms))

    def disjunction():
        return junction("or", "||", conjunction)

    def conjunction():
        return junction("and", "&&", equality)

    def binary(ops, sub):
        nonlocal at
        left = sub()
        while peek(*ops):
            op = toks[at][1]
            at += 1
            left = ("cmp", op, left, sub())
        return left

    def equality():
        return binary(("==", "!="), relation)

    def relation():
        return binary(("<", "<=", ">", ">="), unary)

    def unary():
        nonlocal at
        if peek("!"):
            at += 1
            return ("not", unary())
        return postfix()

    def postfix():
        nonlocal at
        node = primary()
        while True:
            if peek("."):
                at += 1
                if at < len(toks) and (toks[at][0] == "name"
                                       or toks[at] == ("op", "*")):
                    node = ("prop", node, toks[at][1])
                    at += 1
                else:
                    raise ExpressionError("a '.' with no name after it")
            elif peek("["):
                at += 1
                key = disjunction()
                take("]")
                node = ("index", node, key)
            else:
                return node

    def primary():
        nonlocal at
        if at >= len(toks):
            raise ExpressionError("the expression ends early")
        kind, text = toks[at]
        at += 1
        if kind == "str":
            return ("lit", text[1:-1].replace("''", "'"))
        if kind == "num":
            return ("lit", float(int(text, 16)) if "x" in text.lower()
                    else float(text))
        if kind == "name":
            if peek("("):
                at += 1
                args = []
                if not peek(")"):
                    args.append(disjunction())
                    while peek(","):
                        at += 1
                        args.append(disjunction())
                take(")")
                return ("call", text.lower(), tuple(args))
            if text.lower() in _KEYWORDS:
                return ("lit", _KEYWORDS[text.lower()])
            return ("ctx", text)
        if (kind, text) == ("op", "("):
            node = disjunction()
            take(")")
            return node
        raise ExpressionError(f"unexpected {text!r}")

    tree = disjunction()
    if at != len(toks):
        raise ExpressionError(f"unexpected {toks[at][1]!r}")
    return tree


def _expressions(text: str) -> list:
    """The body of every ``${{ ... }}`` in TEXT. A quote inside is read as
    GitHub reads it, so a '}}' within a string does not close one."""
    out: list = []
    at = 0
    while True:
        start = text.find("${{", at)
        if start < 0:
            return out
        end, quoted = start + 3, False
        while end < len(text):
            if text[end] == "'":
                quoted = not quoted
            elif not quoted and text.startswith("}}", end):
                break
            end += 1
        else:
            raise ExpressionError(
                f"an expression never closed: {text[start:start + 30]!r}")
        out.append(text[start + 3:end])
        at = end + 2


def _children(node: tuple) -> tuple:
    kind = node[0]
    if kind in ("lit", "ctx"):
        return ()
    if kind in ("prop", "not"):
        return (node[1],)
    if kind == "index":
        return (node[1], node[2])
    if kind == "call":
        return node[2]
    if kind == "cmp":
        return (node[2], node[3])
    return node[1]                                    # and, or


def _somewhere(node: tuple, pred) -> bool:
    return pred(node) or any(_somewhere(c, pred) for c in _children(node))


def _reads(node: tuple, context: str) -> set:
    """The names NODE reads from the context CONTEXT, as written; "*" when
    it reads the whole context, or a name known only when it runs."""
    kind = node[0]
    if kind in ("prop", "index") and node[1][0] == "ctx" \
            and node[1][1].lower() == context:
        if kind == "prop":
            return {node[2]}
        key = node[2]
        name = key[1] if key[0] == "lit" and isinstance(key[1], str) else "*"
        return {name} | _reads(key, context)
    if kind == "ctx" and node[1].lower() == context:
        return {"*"}
    found = set()
    for child in _children(node):
        found |= _reads(child, context)
    return found


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                yield key
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _conditions(value):
    """Every `if:` under VALUE: the one place GitHub reads a value as an
    expression without ``${{ }}``."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "if" and isinstance(item, str):
                yield item
            else:
                yield from _conditions(item)
    elif isinstance(value, list):
        for item in value:
            yield from _conditions(item)


def _secrets_named(part) -> set:
    """Every secret PART names, by any syntax: secrets.X, secrets['X'],
    every secret at once (toJSON(secrets), a name computed when it runs, or
    `secrets: inherit`, which hands a called workflow all of them). What
    GitHub evaluates is asked: every ``${{ }}``, and every bare `if:`."""
    named = set()
    for text in _strings(part):
        for body in _expressions(text):
            named |= _reads(parse_expression(body), "secrets")
    for cond in _conditions(part):
        if "${{" not in cond:
            named |= _reads(parse_expression(cond), "secrets")
    if isinstance(part, dict) and part.get("secrets") == "inherit":
        named.add("*")
    return named


def _expands_event(run: str) -> bool:
    """RUN expands github.event, in any form: a path into it, an index,
    or the github context whole (toJSON(github) holds the event)."""
    return any({r.lower() for r in _reads(parse_expression(body), "github")}
               & {"event", "*"} for body in _expressions(run))


def _tag_triggers(doc: dict) -> list:
    """How DOC can run with a tag as its ref: a push with tags, or with no
    branch filter (GitHub runs it for tags too, and evaluates no path
    filter on a tag); a release; a tag's creation."""
    on = doc.get(True, doc.get("on"))
    if isinstance(on, str):
        on = {on: None}
    elif isinstance(on, list):
        on = dict.fromkeys(str(t) for t in on)
    elif not isinstance(on, dict):
        return []
    found = []
    if "push" in on:
        push = on["push"]
        if not isinstance(push, dict):
            found.append("on a tag push (push, unfiltered)")
        elif "tags" in push or "tags-ignore" in push:
            found.append("on a tag push (push: tags)")
        elif "branches" not in push and "branches-ignore" not in push:
            found.append("on a tag push (push, with no branch filter)")
    if "release" in on:
        found.append("on a release, whose ref is its tag")
    if "create" in on:
        found.append("on a tag's creation (create)")
    return found


def _association_field(term: tuple):
    """X for github.event.X.author_association; None for anything else."""
    if (term[0] == "prop" and term[2].lower() == "author_association"
            and term[1][0] == "prop"
            and term[1][1][0] == "prop"
            and term[1][1][2].lower() == "event"
            and term[1][1][1][0] == "ctx"
            and term[1][1][1][1].lower() == "github"):
        return term[1][2].lower()
    return None


def _is_author_gate(node: tuple) -> bool:
    """NODE is contains(fromJSON('[...]'), A || B || C): the list a string
    literal naming a non-empty subset of AGENT_ASSOCIATIONS; A, B, C
    github.event.<field>.author_association for fields of AGENT_GATE_FIELDS
    in its order, and the issue's never read without the comment's first."""
    if node[0] != "call" or node[1] != "contains" or len(node[2]) != 2:
        return False
    listed, who = node[2]
    if not (listed[0] == "call" and listed[1] == "fromjson"
            and len(listed[2]) == 1 and listed[2][0][0] == "lit"
            and isinstance(listed[2][0][1], str)):
        return False
    try:
        admitted = json.loads(listed[2][0][1])
    except ValueError:
        return False
    if not (isinstance(admitted, list) and admitted
            and all(isinstance(a, str) and a in AGENT_ASSOCIATIONS
                    for a in admitted)):
        return False
    fields = []
    for term in (who[1] if who[0] == "or" else (who,)):
        field = _association_field(term)
        if field is None:
            return False
        fields.append(field)
    in_order = [f for f in AGENT_GATE_FIELDS if f in fields]
    return fields == in_order and ("issue" not in fields
                                   or "comment" in fields)


def _agent_gate(cond) -> str:
    """Why COND, a job's `if:`, does not start the job only for an author
    AGENT_ASSOCIATIONS names; "" when it does. The gate must be a conjunct
    of one expression: text around an expression is a non-empty string to
    GitHub, which is true."""
    if not isinstance(cond, str) or not cond.strip():
        return "it has no condition"
    src = cond.strip()
    try:
        if "${{" in src:
            bodies = _expressions(src)
            if not (len(bodies) == 1 and src.startswith("${{")
                    and src.endswith("}}")):
                return ("it is text around an expression, which GitHub "
                        "reads as a non-empty string: always true")
            src = bodies[0]
        tree = parse_expression(src)
    except ExpressionError as exc:
        return f"it cannot be read ({exc})"
    terms = tree[1] if tree[0] == "and" else (tree,)
    if any(_is_author_gate(t) for t in terms):
        return ""
    if _somewhere(tree, _is_author_gate):
        return "the author gate is not a conjunct of the condition"
    return ("no conjunct of it holds the actor's author_association to "
            "the list")


def _load_workflows(ref: str | None = None) -> dict:
    """name -> parsed workflow, from the tree or from ``ref``'s objects."""
    import subprocess

    import yaml
    if ref is None:
        return {p.name: yaml.safe_load(p.read_text(encoding="utf-8"))
                for p in sorted(WORKFLOWS.glob("*.yml"))}
    names = subprocess.run(
        ["git", "ls-tree", "--name-only", f"{ref}:.github/workflows"],
        cwd=ROOT, check=True, capture_output=True, text=True).stdout.split()
    return {n: yaml.safe_load(subprocess.run(
        ["git", "show", f"{ref}:.github/workflows/{n}"], cwd=ROOT,
        check=True, capture_output=True, text=True).stdout)
            for n in sorted(names) if n.endswith(".yml")}


def _triggers(doc: dict) -> set:
    on = doc.get(True, doc.get("on"))      # PyYAML reads a bare `on:` as True
    if isinstance(on, dict):
        return set(on)
    if isinstance(on, str):
        return {on}
    return set(on or ())


def ai_authority_problems(workflows: dict | None = None) -> tuple:
    """Every way a workflow holds more than its job needs, lets an untrusted
    principal start the agent, or lets the agent's identity sign a release.

    Each rule asks the parsed workflow, and an expression in it is read as
    GitHub reads one (AUD-119): the gate, the secrets, the event text.
    """
    docs = _load_workflows() if workflows is None else workflows
    out: list = []
    if AGENT_WORKFLOW not in docs:
        out.append(f"{AGENT_WORKFLOW}: absent; nothing here says who may "
                   "invoke the agent")
    for name, doc in sorted(docs.items()):
        if not isinstance(doc, dict):
            out.append(f"{name}: not a workflow mapping")
            continue
        for t in FORBIDDEN_TRIGGERS:
            if t in _triggers(doc):
                out.append(f"{name}: triggered by {t}, which runs with this "
                           "repository's secrets on input from elsewhere")
        if doc.get("permissions") != {}:
            out.append(f"{name}: top-level permissions are "
                       f"{doc.get('permissions')!r}, not default-deny {{}}")
        if name in {wf for wf, _ in SIGNING_JOBS}:
            for how in _tag_triggers(doc):
                out.append(f"{name}: runs {how}; the CI signer must never "
                           "sign on the trigger a release uses")
        parts = [(name, {k: v for k, v in doc.items() if k != "jobs"})]
        parts += [(f"{name}/{j}", job) for j, job
                  in sorted((doc.get("jobs") or {}).items())]
        for where, part in parts:
            try:
                named = _secrets_named(part)
            except ExpressionError as exc:
                out.append(f"{where}: an expression this check cannot read "
                           f"({exc}); a secret named in it would pass unseen")
                continue
            for ref in sorted(named):
                if ref == "*":
                    out.append(f"{where}: names every secret (the context "
                               "whole, a name computed when it runs, or "
                               "secrets: inherit)")
                elif not (name == AGENT_WORKFLOW
                          and ref.upper() == AGENT_SECRET_NAME):
                    out.append(f"{where}: names secrets.{ref}")
        for jname, job in sorted((doc.get("jobs") or {}).items()):
            where = f"{name}/{jname}"
            perms = job.get("permissions")
            if name == AGENT_WORKFLOW:
                want = AGENT_PERMISSIONS
            else:
                want = SIGNING_JOBS.get((name, jname), {"contents": "read"})
            if perms != want:
                out.append(f"{where}: permissions {perms!r}, not {want!r}")
            for step in job.get("steps") or []:
                uses = str(step.get("uses", ""))
                w = step.get("with") or {}
                if uses.startswith("actions/checkout@"):
                    if w.get("persist-credentials") is not False:
                        out.append(f"{where}: a checkout leaves its token in "
                                   "the workspace (persist-credentials)")
                    if name == AGENT_WORKFLOW and "ref" in w:
                        out.append(f"{where}: the checkout names a ref; a PR "
                                   "head at the workspace root runs untrusted "
                                   "code beside the secret")
                if name == AGENT_WORKFLOW and \
                        uses.startswith("anthropics/claude-code-action@"):
                    for opt in AGENT_OPTIONS_FORBIDDEN:
                        if opt in w:
                            out.append(f"{where}: sets {opt}, which admits "
                                       "principals without write access")
                run = step.get("run")
                if isinstance(run, str):
                    try:
                        expanded = _expands_event(run)
                    except ExpressionError as exc:
                        out.append(f"{where}: a run: block holds an "
                                   f"expression this check cannot read "
                                   f"({exc})")
                        expanded = False
                    if expanded:
                        out.append(f"{where}: a run: block expands "
                                   "github.event.*; untrusted text becomes "
                                   "shell")
    agent = docs.get(AGENT_WORKFLOW)
    if isinstance(agent, dict):
        for jname, job in sorted((agent.get("jobs") or {}).items()):
            why = _agent_gate(job.get("if") if isinstance(job, dict)
                              else None)
            if why.startswith("the author gate is not a conjunct"):
                out.append(f"{AGENT_WORKFLOW}: {why} ({jname})")
            elif why:
                out.append(f"{AGENT_WORKFLOW}: the job's condition does not "
                           "require the author to be OWNER, MEMBER or "
                           f"COLLABORATOR ({jname}: {why}); any account can "
                           "start a job holding write access and the API "
                           "key")
    import offline_verify as OV
    for wf in (f".github/workflows/{AGENT_WORKFLOW}",
               ".github/workflows/supply-chain.yml"):
        if wf not in OV.NON_RELEASE_WORKFLOWS:
            out.append(f"{wf}: a release policy may name it; the agent's "
                       "and the CI signer's identities must never sign a "
                       "release")
    return tuple(out)


#: The shells GitHub runs a ``run:`` block with when it names none, or names
#: ``bash`` or ``sh``: each stops at the first command that exits non-zero.
_ERREXIT_SHELLS = (None, "bash", "sh")
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


def _outside_heredocs(script: str) -> list:
    """The script's own lines: a heredoc's body is text written to a file,
    run (if at all) by whatever the script hands it to."""
    out, end = [], None
    for line in script.splitlines():
        if end is not None:
            if line.strip() == end:
                end = None
            continue
        out.append(line)
        m = _HEREDOC.search(line)
        if m:
            end = m.group(2)
    return out


def _stops_on_failure(shell) -> bool:
    """Whether a step run by SHELL stops at its first failing command: an
    unnamed shell, ``bash`` or ``sh``, and a shell named in full that is
    bash or sh with ``-e`` among its options -- ``bash -e {0}``, or
    GitHub's own ``bash --noprofile --norc -eo pipefail {0}`` written out.
    Those were exempt as custom shells (AUD-125)."""
    if shell in _ERREXIT_SHELLS:
        return True
    if not isinstance(shell, str) or not shell.split():
        return False
    words = shell.split()
    if Path(words[0]).name not in ("bash", "sh"):
        return False
    opts = words[1:]
    return (any(re.fullmatch(r"-[A-Za-z]*e[A-Za-z]*", w) for w in opts)
            or any(a == "-o" and b == "errexit"
                   for a, b in zip(opts, opts[1:])))


def vacuous_exit_captures(workflows: dict | None = None) -> tuple:
    """Every ``$?`` a step reads after a command that would already have
    ended the step.

    D-2026-152. GitHub runs an unnamed or ``bash`` shell with ``-e``, so in
    ``cmd; code=$?`` a non-zero exit stops the step before ``code`` is
    set, and a zero one makes the check that follows test nothing. A step
    that must observe a failure writes ``code=0; cmd || code=$?``, sets
    ``+e``, or names another shell.
    """
    docs = _load_workflows() if workflows is None else workflows
    out: list = []
    for name, doc in sorted(docs.items()):
        if not isinstance(doc, dict):
            continue
        top = ((doc.get("defaults") or {}).get("run") or {}).get("shell")
        for jname, job in sorted((doc.get("jobs") or {}).items()):
            jshell = ((job.get("defaults") or {}).get("run") or {}).get(
                "shell", top)
            for i, step in enumerate(job.get("steps") or []):
                run = step.get("run")
                if not isinstance(run, str) or not _stops_on_failure(
                        step.get("shell", jshell)):
                    continue
                # Read line by line: set +e turns the stop off for the lines
                # after it, and set -e turns it back on. One set +e used to
                # exempt the whole step, a later set -e included (AUD-125).
                stops = True
                for line in _outside_heredocs(run):
                    if re.match(r"\s*set\s+\+[A-Za-z]*e", line) or \
                            re.match(r"\s*set\s+\+o\s+errexit\b", line):
                        stops = False
                    elif re.match(r"\s*set\s+-[A-Za-z]*e", line) or \
                            re.match(r"\s*set\s+-o\s+errexit\b", line):
                        stops = True
                    if not stops:
                        continue
                    for m in re.finditer(r"(\|\|\s*)?(?:\w+=)?\$\?", line):
                        if not m.group(1):
                            label = step.get("name") or f"step {i + 1}"
                            out.append(f"{name}/{jname}/{label}: reads $? "
                                       f"under bash -e ({line.strip()!r}); "
                                       "a failing command ends the step "
                                       "first")
    return tuple(out)


def _never_counts(part) -> str:
    """Why a job or step takes no verdict, or "": it continues on error,
    so its failure is its run's success; or its condition is a literal
    false, so it never runs. A condition that is not a literal is not
    decided here."""
    if not isinstance(part, dict):
        return ""
    coe = part.get("continue-on-error")
    if coe not in (None, False, "false"):
        return f"continue-on-error: {coe}"
    cond = part.get("if")
    if cond is not None and not isinstance(cond, str) and not cond:
        return f"if: {cond}"
    if isinstance(cond, str) and cond.strip():
        src = cond.strip()
        if src.startswith("${{") and src.endswith("}}"):
            src = src[3:-2]
        try:
            tree = parse_expression(src)
        except ExpressionError:
            return ""
        if tree[0] == "lit" and not tree[1]:
            return f"if: {cond.strip()}"
    return ""


def idle_steps(workflows: dict | None = None) -> tuple:
    """Every job or step, in every workflow, whose verdict cannot count
    (AUD-120).

    The contract says what the workflows run, and the completion matrix and
    Gate I read their results. A step that continues on error is green when
    its command fails, and one whose condition is a literal false never
    runs; either keeps every command and job this contract asks for in the
    file, and takes none of their verdicts. Nothing here needs either, so
    each is refused wherever it appears.
    """
    docs = _load_workflows() if workflows is None else workflows
    out = []
    for name, doc in sorted(docs.items()):
        if not isinstance(doc, dict):
            continue
        for jname, job in sorted((doc.get("jobs") or {}).items()):
            off = _never_counts(job)
            if off:
                out.append(f"{name}/{jname}: {off}")
            steps = job.get("steps") if isinstance(job, dict) else None
            for i, step in enumerate(steps or []):
                off = _never_counts(step)
                if off:
                    label = (step.get("name") if isinstance(step, dict)
                             else None) or f"step {i + 1}"
                    out.append(f"{name}/{jname}/{label}: {off}")
    return tuple(out)


def problems() -> tuple:
    body = _text()
    out = []
    out += [f"missing job -- {x}" for x in missing_jobs(body)]
    out += [f"undefined dependency group -- {x}"
            for x in undefined_dependency_groups()]
    out += [f"missing command -- {x}" for x in missing_commands(body)]
    out += [f"mutation spec never runs in CI -- {x}"
            for x in unrun_mutation_specs(body)]
    out += [f"action is not pinned to a commit -- {x}"
            for x in uses_unpinned_actions(body)]
    out += [f"knob is never turned -- {x}" for x in unturned_knobs(body)]
    # A verifier executed by ANY hosted workflow has its verdict taken on the
    # tree; the harness-integrations jobs run the ones that need a runtime
    # this matrix job does not install (the RO-Crate validator, FEniCSx,
    # FMI).
    everywhere = "\n".join([body] + [
        wf.read_text(encoding="utf-8")
        for wf in sorted(WORKFLOWS.glob("*.yml")) if wf != AGENT_WF])
    out += [f"verifier is never run -- {x}"
            for x in unwired_verifiers(everywhere)]
    out += [f"required flag is never set -- {x}"
            for x in unset_required_flags(everywhere)]
    out += [f"mutation shards -- {x}" for x in MS.check_workflow(body)]
    out += [f"AI/CI authority -- {x}" for x in ai_authority_problems()]
    out += [f"vacuous exit check -- {x}" for x in vacuous_exit_captures()]
    out += [f"a verdict that cannot count -- {x}" for x in idle_steps()]
    return tuple(out)


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["--ref"] and len(args) == 2:
        # The authority rules over ANOTHER ref's workflows -- the default
        # branch's, which are the ones a comment-triggered job runs.
        found = ai_authority_problems(_load_workflows(args[1]))
        print(f"AI/CI authority at {args[1]}: "
              + ("holds" if not found else f"{len(found)} problem(s)"))
        for f in found:
            print(f"  - {f}")
        return 1 if found else 0
    found = problems()
    if not found:
        specs = len(list(MUTATIONS.glob("*.json")))
        # "{n} jobs" used to read as a census of the workflow and is a
        # count of the REQUIRED set -- the workflow may hold more. Saying
        # which is the same repair as D-2026-54's.
        print(f"workflow contract holds: {len(REQUIRED_JOBS)} required jobs "
              f"all present, every --group defined, "
              f"{len(REQUIRED_COMMANDS)} commands, {specs} mutation specs "
              "all wired in, every action pinned, the long-horizon knob "
              "turned above its default, every verifier with a matrix also "
              "run against the real tree, every required flag a test "
              "reads set by a workflow, every job holding no more "
              "than its stated authority, and no job or step whose verdict "
              "cannot count")
        return 0
    print(f"WORKFLOW CONTRACT BROKEN ({len(found)} problem(s)):")
    for f in found:
        print(f"  - {f}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
