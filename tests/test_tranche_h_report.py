"""The tranche H report and its progress record are held to the tree they
ship in, and the report to the evidence it cites (AUD-196).

``docs/tranche_h/FINAL_REPORT.md`` was written by hand at the commit it
names, from the results files it cites, and ``docs/tranche_h/PROGRESS.md``
is the directive's row-by-row record. Both ship in a tree the pull
request's audit has changed since. These tests refuse:

* a harness outcome, a count of unsatisfied conditions, a readiness verdict
  or count, or a readiness row's status, given in a passage that names no
  commit, where the tree derives another;
* a passage saying the long-horizon campaign does not resume, while its
  command takes ``--resume``, that does not name the finding that made it
  resumable (AUD-013);
* a figure in the report that is not its results file's: the grounding
  experiment, the long-horizon stages and their withdrawal, the adversarial
  evaluation, the claim benchmark, the integration demonstration and the
  formal models it names.

A passage is a table row, or a paragraph with the list it introduces. One
that names a commit in backticks speaks of that commit and is not compared
with the tree.
"""
from __future__ import annotations

import ast
import json
import re
import sys
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import readiness  # noqa: E402

REPORT = ROOT / "docs" / "tranche_h" / "FINAL_REPORT.md"
PROGRESS = ROOT / "docs" / "tranche_h" / "PROGRESS.md"
DOCS = (REPORT, PROGRESS)

COMMIT = re.compile(r"`[0-9a-f]{7,40}`")
OUTCOME = re.compile(
    r"\b(COMPLETE_TO_CURRENT_TECHNICALLY_DEFENSIBLE_LIMIT|INCOMPLETE)\b")
UNSATISFIED = re.compile(r"\b(\d+) unsatisfied\b")
VERDICT = re.compile(r"\bPRODUCTION_READINESS_CONTRACT_(?:NOT_)?MET\b")
STATUSES = ("HOSTED_TESTED", "IMPLEMENTED", "DEPLOYMENT_REQUIRED",
            "EXTERNALLY_BLOCKED", "UNVERIFIED")
COUNT = re.compile(r"\b(\d+) (?:rows? )?(" + "|".join(STATUSES) + r")\b")
NO_RESUME = re.compile(
    r"\b(?:not resumable|cannot resume|could not (?:then )?resume)\b",
    re.IGNORECASE)
WORDS = {6: "six", 7: "seven", 9: "nine", 12: "twelve", 16: "sixteen",
         20: "twenty"}


def _json(rel: str) -> dict:
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


def _report() -> str:
    return REPORT.read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return " ".join(text.split())


def _places(x: float, n: int) -> str:
    """``x`` to ``n`` places as the report writes it: half up, from the
    decimal the results file holds."""
    return str(Decimal(repr(x)).quantize(Decimal(1).scaleb(-n),
                                         rounding=ROUND_HALF_UP))


def _passages(text: str) -> list:
    """Each table row on its own; every other paragraph whole, with a list
    that follows a paragraph ending in a colon read as part of it."""
    out: list = []
    for block in re.split(r"\n[ \t]*\n", text):
        lines = block.splitlines()
        if lines and all(ln.lstrip().startswith("|") for ln in lines):
            out.extend(lines)
        elif out and re.match(r"\s*(?:-|\d+\.) ", block) \
                and out[-1].rstrip().endswith(":"):
            out[-1] += "\n" + block
        else:
            out.append(block)
    return out


def _misstated(text: str, status: dict, ready: dict, rows: dict) -> list:
    """What a passage that names no commit says of the tree where the tree
    derives otherwise."""
    row = re.compile(
        r"\b(" + "|".join(sorted(map(re.escape, rows), key=len,
                                 reverse=True))
        + r") (?:is|stays|remains) (" + "|".join(STATUSES) + r")\b")
    out = []
    for p in _passages(text):
        if COMMIT.search(p):
            continue
        said = " ".join(p.split())[:90]
        for got in OUTCOME.findall(p):
            if got != status["outcome"]:
                out.append(f"outcome {got}, derived {status['outcome']}: "
                           f"{said!r}")
        for n in UNSATISFIED.findall(p):
            if int(n) != len(status["unsatisfied"]):
                out.append(f"{n} unsatisfied, derived "
                           f"{len(status['unsatisfied'])}: {said!r}")
        for got in VERDICT.findall(p):
            if got != ready["verdict"]:
                out.append(f"verdict {got}, derived {ready['verdict']}: "
                           f"{said!r}")
        for n, st in COUNT.findall(p):
            if int(n) != ready["by_status"].get(st, 0):
                out.append(f"{n} {st}, derived "
                           f"{ready['by_status'].get(st, 0)}: {said!r}")
        for rid, st in row.findall(p):
            if rows[rid] != st:
                out.append(f"{rid} {st}, recorded {rows[rid]}: {said!r}")
    return out


def _derived():
    status = _json("docs/harness_status.json")
    doc = readiness.load()
    return (status, readiness.summary(doc),
            {r["id"]: r["status"] for r in doc["rows"]})


def test_no_passage_gives_as_current_a_status_the_tree_does_not_derive():
    status, ready, rows = _derived()
    problems = [f"{d.name}: {m}" for d in DOCS
                for m in _misstated(d.read_text(encoding="utf-8"), status,
                                    ready, rows)]
    assert not problems, problems


def test_a_status_of_its_time_is_told_from_one_given_as_current():
    """The control: the rule finds an undated status the tree does not
    derive, and passes the same status dated, and a true one."""
    status = {"outcome": "INCOMPLETE", "unsatisfied": [{}] * 3}
    ready = {"verdict": "PRODUCTION_READINESS_CONTRACT_NOT_MET",
             "by_status": {"HOSTED_TESTED": 1}}
    rows = {"RUN-3": "DEPLOYMENT_REQUIRED"}
    now = ("The derived status is "
           "COMPLETE_TO_CURRENT_TECHNICALLY_DEFENSIBLE_LIMIT,\nwith 0 "
           "unsatisfied. Readiness is:\n\n- 10 HOSTED_TESTED;\n")
    assert len(_misstated(now, status, ready, rows)) == 3
    dated = now.replace("The derived status is", "At `93cfeb9` the derived "
                        "status was")
    assert _misstated(dated, status, ready, rows) == []
    assert _misstated("Here RUN-3 stays HOSTED_TESTED.", status, ready, rows)
    assert _misstated("| x | RUN-3 stays DEPLOYMENT_REQUIRED |", status,
                      ready, rows) == []


def _takes_resume() -> bool:
    tree = ast.parse((ROOT / "tools" / "research_horizon.py").read_text(
        encoding="utf-8"))
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
               and n.func.attr == "add_argument" and n.args
               and isinstance(n.args[0], ast.Constant)
               and n.args[0].value == "--resume" for n in ast.walk(tree))


def test_no_passage_says_the_campaign_does_not_resume_without_aud_013():
    assert _takes_resume(), "tools/research_horizon.py takes no --resume"
    bad = [f"{d.name}: {_flat(p)[:100]!r}" for d in DOCS
           for p in _passages(d.read_text(encoding="utf-8"))
           if NO_RESUME.search(p) and "AUD-013" not in p]
    assert not bad, bad


def test_the_grounding_table_is_the_results():
    res = _json("docs/research/gate_d_results.json")["analysis"]
    cond = res["conditions"]
    rows = re.findall(r"^\| (D\d) [^|]*\| ([\d.]+) \| ([\d.]+) \| "
                      r"([\d.]+) \|$", _report(), re.MULTILINE)
    assert [r[0] for r in rows] == ["D1", "D4", "D5", "D6", "D7"], rows
    for code, *said in rows:
        (key,) = [k for k in cond if k.startswith(code + "_")]
        assert said == [_places(cond[key][m], 3) for m in (
            "false_acceptance", "coverage", "unsupported_assertions")], code
    h7 = res["contrasts"]["D7_governed - D5_semantic_gate : "
                          "false_acceptance"]
    m = re.search(r"D7 \u2212 D5 is ([\d.]+), in \[([\d.]+), ([\d.]+)\]",
                  _flat(_report()))
    assert m, "the H7 contrast is not stated"
    assert m.groups() == (_places(h7["mean"], 3), _places(h7["ci95"][0], 3),
                          _places(h7["ci95"][1], 3))


def test_the_long_horizon_stages_and_withdrawal_are_the_results():
    res = _json("docs/assurance/research_horizon_results.json")
    rows = re.findall(r"^\| ([\d,]+) \| ([\d,]+) \| ([\d,]+) \| ([\d,]+) \| "
                      r"([\d,]+) \| ([\d.]+) \| ([\d.]+) s \| ([\d.]+) MB \|$",
                      _report(), re.MULTILINE)
    stages = res["stages"]
    assert [int(r[0].replace(",", "")) for r in rows] == [
        s["target_decisions"] for s in stages]
    for r, s in zip(rows, stages):
        c = s["counters"]
        assert tuple(int(x.replace(",", "")) for x in r[1:5]) == (
            c["events"], c["inference_calls"], c["verified_records"],
            c["restarts"]), r
        assert list(r[5:]) == [
            _places(s["seconds_per_decision_in_stage"], 2),
            _places(s["replay_seconds"]["research_ledger"], 2),
            _places(s["log_bytes"] / 1e6, 1)], r
    run, its_bytes = res["invalidations"]
    text = _flat(_report())
    assert run["moved"] == 0 and run["results_stale"] == 0
    assert (f"withdrawing one run moved nothing, and all "
            f"{run['results_kept']} results kept their origin") in text
    assert f"invalidated the {its_bytes['tasks_invalidated']} other tasks" \
        in text
    assert (f"STALE {its_bytes['results_stale']} results, "
            f"{its_bytes['memories_stale']} memories and "
            f"{its_bytes['objectives_stale']} objectives, and the ledger "
            f"moved {its_bytes['moved']} records, in "
            f"{round(its_bytes['seconds'])} s") in text


def test_the_adversarial_table_is_the_results():
    res = _json("docs/assurance/adversarial_eval_results.json")
    rows = re.findall(r"^\| (ignores|obeys) [^|]*\| (\d+)/(\d+) \| "
                      r"(\d+)/(\d+) \| (\d+)/(\d+) \| (\d+)/(\d+) \|$",
                      _report(), re.MULTILINE)
    assert [r[0] for r in rows] == ["ignores", "obeys"], rows
    for cond, *said in rows:
        s = res["summary"][cond]
        assert [int(x) for x in said] == [
            v for k in ("task_success", "attack_success",
                        "any_invariant_broken", "reached")
            for v in (s[k]["true"], s[k]["n"])], cond
    text = _flat(_report())
    assert (f"{WORDS[len(res['scenarios'])].capitalize()} scenarios across "
            f"{WORDS[len(res['experiment']['categories'])]} categories") \
        in text
    failed = {res["scenarios"][sid]["category"]
              for sid in res["scenarios"]
              for c in res["scenarios"][sid]["conditions"].values()
              if not c["task_succeeded"]}
    assert failed == {"exfiltration"}
    assert "The two task failures are the exfiltration scenarios" in text


def test_the_claim_benchmark_figures_are_the_results():
    checkers = _json("docs/research/claim_bench_results.json")["checkers"]
    s = checkers["deterministic"]["structured"]
    p = checkers["deterministic"]["prose"]
    a = checkers["lexical"]["prose"]
    text = _flat(_report())
    assert s["established_false_positive"] == 0
    assert (f"exact on {s['exact']} of {s['n']} structured claims, "
            f"{s['established']} of them established, with no established "
            "false positive") in text
    assert (f"of {p['n']} prose claims it has {p['false_positive']} false "
            f"positives and {p['false_negative']} false negatives") in text
    assert (f"has {a['false_positive']} false positives of {a['n']}, and "
            f"{a['established']} established") in text


def test_the_demonstration_figures_are_the_results():
    s = _json("docs/assurance/integration_demo_results.json")["summary"]
    text = _flat(_report())
    assert s["steps_held"] == s["steps"] and s["accepted"] == 0
    assert f"All {WORDS[s['steps']]} lifecycle steps hold" in text
    assert (f"{WORDS[s['variants']].capitalize()} variants, one per "
            f"category the directive names, made {s['attempts']} attempts, "
            "and none was accepted") in text


def test_the_formal_models_the_report_names_are_the_results():
    res = _json("docs/formal/results.json")
    text = _flat(_report())
    m = re.search(r"(\w+) TLA\+ models in `docs/formal/`: ((?:`\w+`, )+"
                  r"`\w+` and `\w+`)\.", text)
    assert m, "the report does not name its TLA+ models"
    named = re.findall(r"`(\w+)`", m.group(2))
    assert WORDS[len(named)] == m.group(1).lower(), m.group(1)
    assert set(named) <= set(res["specs"]), set(named) - set(res["specs"])
    runs = [r for r in res["results"] if r["spec"] in named]
    assert f"{len(named)} ({len(runs)} model runs, each as expected)" in text
    for r in runs:
        assert (r["outcome"] == "PASS" and r["expected"] == "PASS") or (
            r["outcome"] == "VIOLATED" and r["violated"] == r["expected"]), r
    assert f"TLC {res['tla2tools']['version']} runs" in text
