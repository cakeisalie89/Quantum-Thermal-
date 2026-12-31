"""NF-1T claim hygiene: the status vocabulary says what was done, and no
more.

A. The learned-model status is computed from the learned-model evidence and
   nothing else: no section reads another programme's results, and none of
   the retired programme's vocabulary appears in it.
C. Simulated distributed execution is software-path validation, never
   hardware validation, in every human-readable place it is reported.
D. Decision stability under numeric drift is never written as byte identity
   or as scientific equivalence, and the status claims no stored witness.

(B, E and F -- plain language, the learned-record refusal and the locked
architecture counts -- live with the suites they belong to.)
"""
from __future__ import annotations

import copy
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import repo_content_audit as RCA  # noqa: E402

from scientific_ai.neural import claims, status  # noqa: E402

NEURAL = ROOT / "docs" / "neural"


def _read(rel):
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


def _status_inputs(**change):
    base = dict(
        flagship_manifest=_read("docs/neural/flagship_model_manifest.json"),
        flagship_meta=_read("docs/neural/flagship_meta_validation.json"),
        dev_manifest=_read("docs/neural/development_model_manifest.json"),
        claims_doc=_read("docs/neural/claims.json"),
        training=_read("docs/neural/dev/training_manifest.json"),
        dataset=_read("docs/neural/dev/dataset_manifest.json"),
        evaluation=_read("docs/neural/dev/evaluation_report.json"),
        checkpoint=_read("docs/neural/dev/checkpoint_manifest.json"),
        distributed=_read("docs/neural/distributed_readiness.json"),
        family=_read("docs/neural/architecture_family.json"),
        equivalence="NOT_ESTABLISHED",
        sources={})
    base.update(change)
    return base


# ---- A. the status is the learned-model evidence's, and only its ----------

def test_the_status_derives_from_the_learned_model_evidence_only():
    """Every source the committed status names is a learned-model evidence
    document, by digest."""
    st = _read("docs/neural/current_status.json")
    assert set(st["derived_from"]) == {"neural_evidence"}
    for path in st["derived_from"]["neural_evidence"]:
        assert path.startswith("docs/neural/"), path


def test_the_status_carries_none_of_the_retired_vocabulary():
    """Read with the repository content audit's own patterns: the status
    and its rendering carry none of the retired programme's terms."""
    st = _read("docs/neural/current_status.json")
    md = (ROOT / "SCIENTIFIC_AI_STATUS.md").read_text(encoding="utf-8")
    for text in (json.dumps(st), md):
        hits = [m.group(0) for c, rx in RCA._TERMS for m in rx.finditer(text)]
        assert hits == [], hits


def test_the_learned_model_claims_read_no_foreign_document():
    """A document that is not learned-model evidence changes no claim."""
    evidence = [_read("docs/neural/distributed_readiness.json"),
                _read("docs/neural/flagship_model_manifest.json")]
    subject = evidence[1]["configuration_digest"]
    foreign = {"schema": "some-other-programme/1", "status": "PASS",
               "rows": [{"status": "PASS"}] * 83}
    assert claims.evaluate(subject, evidence) == \
        claims.evaluate(subject, evidence + [foreign])


def test_the_completion_matrix_disclaims_scientific_validity():
    doc = _read("docs/completion_matrix.json")
    assert "says nothing about scientific validity" in doc["does_not_mean"]


# ---- C. simulated is not hardware ------------------------------------------

def test_a_simulated_run_reads_as_software_path_validation_only():
    rep = _read("docs/neural/distributed_readiness.json")
    t = claims.evaluate("0" * 64, [rep])
    reason = t["DISTRIBUTED_SOFTWARE_READY"]["reason"]
    assert t["DISTRIBUTED_SOFTWARE_READY"]["holds"]
    assert "SOFTWARE-PATH VALIDATION ONLY" in reason
    assert "not distributed hardware validation" in reason
    assert "tensor and pipeline parallelism are PLAN_ONLY" in reason
    assert not t["DISTRIBUTED_HARDWARE_VALIDATED"]["holds"]


@pytest.mark.parametrize("kind, executed", [
    ("SIMULATED_MULTI_DEVICE", True), ("CPU_DEVELOPMENT", True),
    ("MULTI_GPU_NODE", False)])
def test_a_report_that_did_not_run_on_hardware_never_validates_hardware(
        kind, executed):
    rep = copy.deepcopy(_read("docs/neural/distributed_readiness.json"))
    rep["execution_profile"] = dict(rep["execution_profile"], kind=kind,
                                    hardware_executed=executed)
    t = claims.evaluate("0" * 64, [rep])
    assert not t["DISTRIBUTED_HARDWARE_VALIDATED"]["holds"]
    assert "SOFTWARE-PATH VALIDATION ONLY" in \
        t["DISTRIBUTED_SOFTWARE_READY"]["reason"]
    st = status.build(**_status_inputs(distributed=rep))
    assert st["distributed"]["hardware"] == "NOT_VALIDATED"
    # the rendered device description comes from the profile, never assumed
    row = status.render(st).split("| distributed software |")[1]
    assert ("simulated" in row.splitlines()[0]) == (
        kind in claims.SIMULATED_PROFILES)


def test_an_executed_tensor_check_is_no_longer_called_plan_only():
    rep = copy.deepcopy(_read("docs/neural/distributed_readiness.json"))
    rep["checks"].append({"check": "tensor_parallel_equivalence",
                          "passed": True})
    reason = claims.evaluate("0" * 64, [rep])[
        "DISTRIBUTED_SOFTWARE_READY"]["reason"]
    assert "pipeline parallelism is PLAN_ONLY" in reason
    assert "tensor" not in reason.split(";")[-1]


def test_the_status_never_reports_hardware_validation():
    st = _read("docs/neural/current_status.json")
    assert st["distributed"]["hardware_executed"] is False
    assert st["distributed"]["hardware"] == "NOT_VALIDATED"
    assert set(st["distributed"]["plan_only"]) == {"tensor", "pipeline"}
    md = (ROOT / "SCIENTIFIC_AI_STATUS.md").read_text(encoding="utf-8")
    assert "Distributed hardware: NOT_VALIDATED" in md
    assert not re.search(r"(?i)hardware[ -]validated(?! *=)", md
                         .replace("NOT_VALIDATED", ""))


# AUD-137: the status called distributed hardware VALIDATED, and simulated
# software paths validated, on the report's own result: a PASS whose checks
# had not all passed, or that had no checks, read as validated while the
# claims refused it. The committed report is simulated, and every check in
# it passed.

def _a_failed_check(rep):
    rep["checks"][0]["passed"] = False


def _no_checks(rep):
    rep["checks"] = []


@pytest.mark.parametrize("spoil", [_a_failed_check, _no_checks],
                         ids=["a failed check", "no checks"])
@pytest.mark.parametrize("kind, executed", [
    ("MULTI_GPU_NODE", True), ("SIMULATED_MULTI_DEVICE", False)],
    ids=["hardware", "simulated"])
def test_a_pass_over_checks_that_did_not_pass_validates_nothing(
        kind, executed, spoil):
    rep = copy.deepcopy(_read("docs/neural/distributed_readiness.json"))
    rep["execution_profile"] = dict(rep["execution_profile"], kind=kind,
                                    hardware_executed=executed)
    spoil(rep)
    assert rep["result"] == "PASS"
    t = claims.evaluate("0" * 64, [rep])
    assert not t["DISTRIBUTED_SOFTWARE_READY"]["holds"]
    assert not t["DISTRIBUTED_HARDWARE_VALIDATED"]["holds"]
    di = status.build(**_status_inputs(distributed=rep))["distributed"]
    assert di["hardware"] == "NOT_VALIDATED"
    assert di["software"] == "NOT_VALIDATED"


def test_a_hardware_run_whose_every_check_passed_validates_hardware():
    """Control: the rule refuses what the checks refuse, not hardware
    validation itself."""
    rep = copy.deepcopy(_read("docs/neural/distributed_readiness.json"))
    rep["execution_profile"] = dict(rep["execution_profile"],
                                    kind="MULTI_GPU_NODE",
                                    hardware_executed=True)
    assert rep["checks"] and all(c["passed"] is True for c in rep["checks"])
    t = claims.evaluate("0" * 64, [rep])
    assert t["DISTRIBUTED_HARDWARE_VALIDATED"]["holds"]
    di = status.build(**_status_inputs(distributed=rep))["distributed"]
    assert (di["hardware"], di["software"]) == ("VALIDATED", "PASS")

# ---- D. decision stability is not byte identity ---------------------------

def _current_texts():
    ledger = (ROOT / "docs" / "DEFECT_LEDGER.md").read_text(encoding="utf-8")
    return {
        "SCIENTIFIC_AI_STATUS.md": (ROOT / "SCIENTIFIC_AI_STATUS.md")
        .read_text(encoding="utf-8"),
        "NEURAL_SUBSTRATE.md": (ROOT / "NEURAL_SUBSTRATE.md").read_text(
            encoding="utf-8"),
        "ledger, D-2026-103 on": ledger[ledger.index("\n## D-2026-103"):],
    }


def test_decision_stability_is_never_written_as_identity_or_equivalence():
    for name, text in _current_texts().items():
        for line in text.splitlines():
            if "DECISION_STABLE_WITH_NUMERIC_DRIFT" in line:
                assert "SCIENTIFICALLY_EQUIVALENT" not in line, (name, line)
                assert not re.search(r"REPRODUCTION_STATUS=BYTE_IDENTICAL",
                                     line), (name, line)


def test_the_status_claims_no_stored_witness_and_no_equivalence():
    rp = _read("docs/neural/current_status.json")["reproduction"]
    assert rp["scientific_equivalence"] == "NOT_ESTABLISHED"
    assert "stored_witness" not in rp
    assert "per run" in rp["byte_reproduction"]


# ---- the ledger's own list of what is open ----------------------------------

def _rows_without_a_state(ledger: str) -> list:
    """The findings of the ledger's state table that name neither current
    state, or are called closed beside evidence still to come."""
    table = ledger.split("## The second reopening, finding by finding\n",
                         1)[1].split("\n---\n", 1)[0]
    rows = [[c.strip() for c in ln.strip("|").split("|")]
            for ln in table.splitlines()
            if ln.startswith("| ") and not ln.startswith("| finding |")]
    assert len(rows) > 15
    return [r[0] for r in rows
            if len(r) != 4 or r[2].strip("`") not in (
                "CURRENTLY_CLOSED", "CURRENTLY_OPEN_FINDING")
            or r[2] == "`CURRENTLY_CLOSED`" and "pending" in r[3]]


def test_every_row_of_the_ledgers_state_table_names_its_state():
    """AUD-238. Two rows named none, and ten said open, hosted pending, for
    long after their runs were green. That a run is green is read by a
    person; what is held here is that no row is silent, and none is closed
    on evidence it says is still to come."""
    ledger = (ROOT / "docs" / "DEFECT_LEDGER.md").read_text(encoding="utf-8")
    assert _rows_without_a_state(ledger) == []
    row = next(ln for ln in ledger.splitlines() if ln.startswith("| P0-R15 |"))
    for bad in (row.replace(" `CURRENTLY_CLOSED` |", ""),
                row.replace("`CURRENTLY_CLOSED`", "done"),
                row[:-1] + "hosted pending |"):
        assert bad != row
        assert _rows_without_a_state(ledger.replace(row, bad)) == ["P0-R15"]


def _statements_the_ledger_contradicts(ledger: str) -> list:
    """Entries it sends the reader to on the wrong side of the statement, and
    entries it says are open that their own text or row has closed."""
    text = re.sub(r"\s+", " ", ledger)
    at = {m[1]: m.start() for m in re.finditer(r"## (D-\d{4}-\d+)\b", text)}
    ends = sorted(at.values()) + [len(text)]
    closed = {name for name, start in at.items()
              if "**WHAT CLOSED IT" in text[start:min(
                  e for e in ends if e > start)]}
    closed |= set(re.findall(
        r"\| (D-\d{4}-\d+) \|[^|]*\| `CURRENTLY_CLOSED` \|", text))
    wrong = [m[1] for m in re.finditer(
        r"see (?:the )?(D-\d{4}-\d+)(?: tombstone| entry)? (above|below)",
        text) if (at[m[1]] < m.start()) is not (m[2] == "above")]
    return wrong + [m[1] for m in re.finditer(
        r"(D-\d{4}-\d+)(?: also)? (?:remains|is still) OPEN", text)
        if m[1] in closed]


def test_the_ledger_says_of_its_own_entries_what_they_say():
    """AUD-412. A row sent the reader below for an entry that stands above,
    and one entry's closing words called another open that its own text had
    closed. Read whole; what is held here is that kind of statement."""
    ledger = (ROOT / "docs" / "DEFECT_LEDGER.md").read_text(encoding="utf-8")
    assert _statements_the_ledger_contradicts(ledger) == []
    for now, was in (
            ("the D-2026-45 tombstone above", "the D-2026-45 tombstone below"),
            ("D-2026-51 was\nstill open", "D-2026-51 also\nremains OPEN")):
        assert ledger.count(now) == 1
        assert _statements_the_ledger_contradicts(
            ledger.replace(now, was)) == [now[now.index("D-"):][:9]]


# ---- the status builder derives, it does not assert ------------------------

def test_the_status_derives_plan_only_axes_from_what_ran():
    st = status.build(**_status_inputs())
    assert st["distributed"]["plan_only"] == ["tensor", "pipeline"]
    rep = copy.deepcopy(_read("docs/neural/distributed_readiness.json"))
    rep["checks"].append({"check": "tensor_parallel_equivalence",
                          "passed": True})
    st = status.build(**_status_inputs(distributed=rep))
    assert st["distributed"]["plan_only"] == ["pipeline"]


def test_the_status_reports_the_equivalence_it_is_given():
    st = status.build(**_status_inputs(equivalence="NOT_ESTABLISHED"))
    assert st["reproduction"]["scientific_equivalence"] == "NOT_ESTABLISHED"
    st = status.build(**_status_inputs(equivalence="ESTABLISHED_ELSEWHERE"))
    assert st["reproduction"]["scientific_equivalence"] == \
        "ESTABLISHED_ELSEWHERE"


def test_unallocated_weights_are_asserted_only_on_a_refused_allocation():
    st = status.build(**_status_inputs())
    assert st["flagship"]["real_weights_allocated"] is False
    meta = dict(_read("docs/neural/flagship_meta_validation.json"),
                real_allocation_refused=False)
    st = status.build(**_status_inputs(flagship_meta=meta))
    assert st["flagship"]["real_weights_allocated"] is None
    assert "NOT EXECUTED" not in status.render(st).split(
        "flagship real-weight allocation")[1].splitlines()[0]


def test_the_committed_status_is_what_the_evidence_gives():
    """``SCIENTIFIC_AI_STATUS.md`` and its JSON are recomputed from the
    committed documents -- the same check ``tools/neural.py verify`` makes,
    held here so the status builder cannot drift from what is committed."""
    import neural
    st = neural.build_status()
    assert st == _read("docs/neural/current_status.json")
    assert status.render(st) == (ROOT / "SCIENTIFIC_AI_STATUS.md").read_text(
        encoding="utf-8")
