"""NEURAL_SUBSTRATE.md and the roadmap held to what they cite.

``SCIENTIFIC_AI_STATUS.md`` is generated from the learned-model evidence;
NEURAL_SUBSTRATE.md is written by hand and quotes the same evidence, so
nothing moved it when the evidence moved. After the re-identification it
still named the first generation's commit as every manifest's
``source_commit``; its routed-traffic figure was derived without the share
of choices that cross devices; it named a constraint the evaluation report
does not have; and it cited the distributed readiness record for a check
that record does not make (AUD-193). The roadmap in ``docs/neural/`` cited
a rule by an identifier nothing defines, and named the owner's decision on
inference budgets as the one on training compute (AUD-194). Each test reads
what a document says and what it names, and fails where the two part. No
test here needs JAX: the evidence is read as committed.
"""
from __future__ import annotations

import json
import re
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "NEURAL_SUBSTRATE.md"
DEV = ROOT / "docs" / "neural" / "dev"
READINESS = "(`docs/neural/distributed_readiness.json`)"
COMMIT = re.compile(r"`([0-9a-f]{7,40})`")
NUMBER_WORDS = {"two": 2, "four": 4, "eight": 8}


def _read(rel: str):
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


def _doc() -> str:
    return DOC.read_text(encoding="utf-8")


def _flat(text: str) -> str:
    """One line, single spaces, block-quote markers dropped: what the
    reader reads, whatever the wrapping."""
    return " ".join(re.sub(r"(?m)^> ?", "", text).split())


def _section(text: str, heading: str) -> str:
    start = text.index(f"\n## {heading}")
    end = text.find("\n## ", start + 1)
    return text[start:] if end < 0 else text[start:end]


def _bullet(text: str, lead: str) -> str:
    start = text.index(f"* **{lead}**")
    ends = [i for i in (text.find("\n* ", start + 1),
                        text.find("\n\n", start + 1)) if i >= 0]
    return _flat(text[start:min(ends)])


def _row(text: str, label: str) -> str:
    rows = [ln for ln in text.splitlines() if ln.startswith(f"| {label} |")]
    assert len(rows) == 1, (label, rows)
    return rows[0]


def _g(n: int) -> str:
    return f"{n:,}"


# ---- the commits the development result names -----------------------------

def _source_commits(node) -> set:
    found = set()
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "source_commit" and isinstance(value, str):
                found.add(value)
            else:
                found |= _source_commits(value)
    elif isinstance(node, list):
        for value in node:
            found |= _source_commits(value)
    return found


def _dev_commits() -> set:
    found = set()
    for path in sorted(DEV.glob("*.json")):
        found |= _source_commits(json.loads(path.read_text(encoding="utf-8")))
    with (DEV / "dataset.jsonl").open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                found |= _source_commits(json.loads(line))
    return found


def commit_problems(section: str, recorded: set) -> list:
    named = set(COMMIT.findall(section))
    out = [f"`{c}` is recorded by no development document"
           for c in sorted(named)
           if not any(r.startswith(c) for r in recorded)]
    out += [f"{r[:7]} is recorded but not named"
            for r in sorted(recorded)
            if not any(r.startswith(c) for c in named)]
    return out


def test_the_development_result_names_the_commits_its_evidence_records():
    """Every commit the section names is one its evidence records as
    ``source_commit``, and every commit recorded there is named."""
    recorded = _dev_commits()
    assert recorded, "the development evidence records no source commit"
    section = _section(_doc(), "The development result")
    assert commit_problems(section, recorded) == []


def test_a_commit_no_record_holds_is_caught():
    recorded = {"77a993a" + "0" * 33, "b916f24" + "0" * 33}
    assert commit_problems("at commit `8ee1e5b`", recorded) == [
        "`8ee1e5b` is recorded by no development document",
        "77a993a is recorded but not named",
        "b916f24 is recorded but not named"]


# ---- the declared invariants on the test split -----------------------------

def invariant_problems(bullet: str, report: dict) -> list:
    cons = report["constraints"]
    out = [f"`{n}`: the report has no such constraint"
           for n in re.findall(r"`([a-z_]+)`", bullet) if n not in cons]
    counted = {n: int(v)
               for n, v in re.findall(r"`([a-z_]+)` on (\d+)", bullet)}
    out += [f"`{n}`: {v} written, {cons[n]['violations']} in the report"
            for n, v in counted.items()
            if n in cons and cons[n]["violations"] != v]
    out += [f"`{n}` fails on {c['violations']} and is not written"
            for n, c in cons.items() if c["violations"] and n not in counted]
    held = re.search(r";([^;.]*) hold\b", bullet)
    clause = held.group(1) if held else ""
    out += [f"`{n}` is written as holding and fails"
            for n in re.findall(r"`([a-z_]+)`", clause)
            if n in cons and cons[n]["violations"]]
    if "every finiteness constraint" in clause:
        out += [f"`{n}` is a finiteness constraint that fails"
                for n, c in cons.items()
                if c["kind"] == "FINITE" and c["violations"]]
    rows = re.search(r"on \d+ of (\d+) samples", bullet)
    if rows is None or int(rows.group(1)) != report["rows"]:
        out.append(f"the report evaluates {report['rows']} rows")
    return out


def test_every_invariant_the_document_names_is_the_reports():
    report = _read("docs/neural/dev/evaluation_report.json")
    bullet = _bullet(_doc(), "Declared invariants, test split")
    assert invariant_problems(bullet, report["constraints"]["test"]) == []


def test_a_constraint_the_report_does_not_have_is_caught():
    report = {"rows": 4, "constraints": {
        "coverage_bounded": {"violations": 0, "kind": "RANGE"},
        "capture_only": {"violations": 1, "kind": "RELATION"}}}
    assert invariant_problems(
        "violate `capture_only` on 1 of 4 samples; `bounded` and every "
        "finiteness constraint hold.", report) == [
        "`bounded`: the report has no such constraint"]


# ---- what the distributed readiness record holds ---------------------------

def _singular(word: str) -> str:
    return word[:-1] if word.endswith("s") and not word.endswith("ss") \
        else word


def readiness_problems(section: str, record: dict) -> list:
    flat = _flat(section)
    at = flat.find(READINESS)
    if at < 0:
        return ["the section cites no readiness record"]
    out = []
    exact = re.search(r"On (\w+) simulated CPU devices it reproduces the "
                      r"single-device layer exactly", flat)
    if exact:
        n = NUMBER_WORDS.get(exact.group(1))
        hits = [c for c in record["checks"]
                if c["check"].startswith("expert_parallel_equivalence")
                and c.get("devices") == n and c["passed"] is True
                and c.get("max_abs_difference") == 0.0]
        if record["execution_profile"]["devices"] != n or not hits:
            out.append(f"no exact expert-parallel check on "
                       f"{exact.group(1)} devices")
    clause = flat[:at]
    clause = clause[clause.rfind(";") + 1:]
    listed = clause.split("agree with")[0]
    passed = [c["check"].split("_") for c in record["checks"]
              if c["passed"] is True]
    for item in (x.strip() for x in re.split(r",| and ", listed)):
        if not item:
            continue
        words = [_singular(w) for w in item.lower().split()]
        if not any(all(w in name for w in words) for name in passed):
            out.append(f"{item!r}: no passed check in the record")
    return out


def test_every_check_cited_to_the_readiness_record_is_in_it():
    record = _read("docs/neural/distributed_readiness.json")
    section = _section(_doc(), "Distributed readiness")
    assert readiness_problems(section, record) == []
    for cited in re.findall(r"\(`([^`]+)`\)", section):
        assert (ROOT / cited).is_file(), cited


def test_a_check_the_record_does_not_make_is_caught():
    record = {"execution_profile": {"devices": 2}, "checks": [
        {"check": "expert_parallel_equivalence_ep2", "devices": 2,
         "max_abs_difference": 0.0, "passed": True},
        {"check": "sharded_checkpoint_roundtrip", "passed": True}]}
    text = ("On two simulated CPU devices it reproduces the single-device "
            "layer exactly; activation checkpointing and sharded "
            "checkpoints agree with their single-device originals " +
            READINESS)
    assert readiness_problems(text, record) == [
        "'activation checkpointing': no passed check in the record"]


# ---- the estimates ---------------------------------------------------------

def routed_problems(row: str, estimates: dict) -> list:
    comm = estimates["communication"]
    want = Fraction(comm["routed_bytes_per_token_forward"])
    m = re.search(r"~(\d+) MB \(([^)]*)\)", row)
    if m is None:
        return ["no routed-traffic figure with its derivation"]
    out = []
    product = Fraction(1)
    for factor in re.findall(r"\d+(?:/\d+)?", m.group(2)):
        product *= Fraction(factor)
    if "there and back" in m.group(2):
        product *= 2
    if product != want:
        out.append(f"the derivation gives {int(product):,} bytes, the "
                   f"manifest {int(want):,}")
    if int(m.group(1)) != round(want / 10 ** 6):
        out.append(f"~{m.group(1)} MB written, {float(want):,.0f} bytes")
    ep = re.search(r"(\d+)-way expert parallel", row)
    if ep is None or int(ep.group(1)) != \
            estimates["assumptions"]["expert_parallel_degree"]:
        out.append("the expert-parallel degree is not the assumption's")
    return out


def test_the_routed_traffic_derivation_gives_the_manifests_figure():
    est = _read("docs/neural/flagship_model_manifest.json")[
        "precision_memory_estimates"]
    row = _row(_doc(), "routed traffic per token, forward, 8-way expert "
                       "parallel")
    assert routed_problems(row, est) == []


def test_a_derivation_short_of_its_figure_is_caught():
    est = {"communication": {"routed_bytes_per_token_forward": 22020096.0},
           "assumptions": {"expert_parallel_degree": 8}}
    row = ("| routed traffic, 8-way expert parallel | ~22 MB (12 experts "
           "x 8192 x 2 bytes, there and back, 64 layers) |")
    assert routed_problems(row, est) == [
        "the derivation gives 25,165,824 bytes, the manifest 22,020,096"]


def test_the_estimates_are_the_manifests_at_their_stated_precision():
    est = _read("docs/neural/flagship_model_manifest.json")[
        "precision_memory_estimates"]
    ps, ts, fl = (est["parameter_storage"], est["training_state"],
                  est["flops"])
    text = _doc()
    tb = 10 ** 12
    want = {
        "parameter-only storage, bfloat16":
            f"{ps['bfloat16_bytes'] / tb:.2f} TB",
        "parameter-only storage, FP8 e4m3 (+ block scales)":
            f"{ps['float8_e4m3_bytes'] / tb:.2f} TB",
        "parameter-only storage, float32":
            f"{ps['float32_bytes'] / tb:.2f} TB",
        "mixed-precision Adam training state":
            f"{ts['total_bytes'] / tb:.1f} TB "
            f"({ts['bytes_per_parameter']:g} bytes/parameter",
        "forward FLOPs per token":
            f"~{fl['forward_flops_per_token'] / 10 ** 9:.0f} GFLOP",
        "training FLOPs per token":
            f"~{fl['training_flops_per_token'] / tb:.1f} TFLOP",
    }
    for label, value in want.items():
        assert f"| {label} | {value}" in _row(text, label), (label, value)
    ratio = Fraction(fl["training_flops_per_token_with_checkpointing"],
                     fl["training_flops_per_token"])
    assert ratio == Fraction(4, 3)
    assert "(x 4/3 with activation checkpointing)" in _row(
        text, "training FLOPs per token")


# ---- the flagship and the claims -------------------------------------------

def test_the_flagship_numbers_are_the_manifests():
    m = _read("docs/neural/flagship_model_manifest.json")
    dev = _read("docs/neural/development_model_manifest.json")
    pa, solve, prof = (m["parameter_accounting"], m["solve"],
                       m["routing_profiles"])
    flat = _flat(_doc())
    per = m["expert_parameters_per_expert"]
    want = [
        f"({_g(m['trainable_parameters'])} trainable parameters; "
        f"{_g(m['estimated_active_parameters_per_token'])} active per "
        "token, exact counts)",
        f"({_g(dev['trainable_parameters'])} trainable parameters)",
        f"| trainable parameters | {_g(m['trainable_parameters'])} "
        f"({100 * solve['total_relative_deviation']:.3f} % of target) |",
        f"| non-trainable | {_g(m['non_trainable_parameters'])} |",
        f"| expert parameters | {_g(m['expert_parameters'])} "
        f"({m['moe_layers']} layers x {m['experts_per_moe_layer']} experts "
        f"x {_g(per)}) |",
        f"| shared parameters | {_g(m['shared_parameters'])} |",
        f"| attention parameters | {_g(m['attention_parameters'])} |",
        f"| router parameters | {_g(m['router_parameters'])} |",
        "| embedding parameters (all input encoders) | "
        f"{_g(m['embedding_parameters'])} |",
        f"| output / uncertainty heads | {_g(m['output_parameters'])} / "
        f"{_g(m['uncertainty_head_parameters'])} |",
        f"| expert hidden width | {_g(m['expert_hidden_size'])} |",
        f"| experts per MoE layer / selected per token | "
        f"{m['experts_per_moe_layer']} / {m['experts_selected_per_token']} |",
        f"| shared active parameters per token | "
        f"{_g(m['shared_active_parameters'])} |",
        f"| expert active parameters per token | "
        f"{_g(m['expert_active_parameters'])} ({m['moe_layers']} x "
        f"{m['experts_selected_per_token']} x {_g(per)}) |",
        f"| **active parameters per token** | "
        f"**{_g(pa['estimated_total_active_parameters_per_token'])} "
        f"({100 * solve['active_relative_deviation']:+.3f} %)** |",
        "| routing profiles economical / standard / deep | top_k "
        + " / ".join(str(prof[k]["top_k"])
                     for k in ("economical", "standard", "deep"))
        + " = " + " / ".join(
            f"{prof[k]['active_parameters_per_token'] / 10 ** 9:.1f}B"
            for k in ("economical", "standard", "deep")) + " active |",
    ]
    for line in want:
        assert line in flat, line


def test_the_claims_table_is_what_both_manifests_hold():
    flag = _read("docs/neural/flagship_model_manifest.json")[
        "claim_status"]["claims"]
    dev = _read("docs/neural/development_model_manifest.json")[
        "claim_status"]["claims"]
    rows = [ln.split("|")[1:-1] for ln in _doc().splitlines()
            if re.match(r"\| [A-Z_]+ \|", ln)]
    assert sorted(r[0].strip() for r in rows) == sorted(flag) == sorted(dev)
    scope = {"yes": "SUBJECT", "family member": "FAMILY_MEMBER",
             "(family)": "FAMILY"}
    for name, f_cell, d_cell in ((r[0].strip(), r[1].strip(), r[2].strip())
                                 for r in rows):
        assert flag[name]["holds"] is (f_cell != "no"), (name, f_cell)
        assert dev[name]["holds"] is (d_cell != "no"), (name, d_cell)
        if f_cell != "no":
            want = [s for k, s in scope.items() if k in f_cell]
            assert want == [flag[name]["scope"]], (name, f_cell)


# ---- the development result ------------------------------------------------

def _sci(x: float) -> str:
    mantissa, exponent = f"{x:e}".split("e")
    return f"{float(mantissa):g}e{int(exponent)}"


def test_the_development_numbers_are_the_evidence():
    ds = _read("docs/neural/dev/dataset_manifest.json")
    tr = _read("docs/neural/dev/training_manifest.json")
    ev = _read("docs/neural/dev/evaluation_report.json")
    section = _section(_doc(), "The development result")
    flat = _flat(section)
    gm, sp = ds["generation_method"], ds["splits"]
    t_in = gm["regions"]["in_distribution"]["T_gas_K"]
    t_ood = gm["regions"]["ood"]["T_gas_K"]
    digest = re.search(r"digest `([0-9a-f]+)\.\.\.`", flat)
    assert digest and ds["dataset_digest"].startswith(digest.group(1))
    assert ds["leakage"]["passed"] is True
    assert "every leakage check passed" in flat
    opt, sch = tr["optimizer_configuration"], tr["scheduler_configuration"]
    rep = tr["reproducibility"]
    assert tr["completion_state"] == "COMPLETED"
    assert rep["evidence"]["fresh_run_tensor_digests_equal"] is True
    assert rep["evidence"]["exact_resume_bitwise_equal_to_uninterrupted"]
    assert {"BITWISE_REPRODUCIBLE",
            "CHECKPOINT_REPRODUCIBLE"} <= set(rep["claimed"])
    assert ev["reload"]["outputs_equal"] is True
    test = ev["per_target"]["test"]
    targets = ("admitted_fluence", "final_coverage", "final_inventory",
               "impingement_flux")
    med = [100 * test[t]["median_relative_error"] for t in targets]
    cov = [100 * test[t]["interval_coverage"]["0.9"] for t in targets]
    ood = ev["ood"]
    ratios = ood["rmse_ratio_ood_over_test"].values()
    far = ood["coverage90_test_vs_ood"]
    fluence_flux = {round(100 * far[t][1]) for t in
                    ("admitted_fluence", "impingement_flux")}
    assert len(fluence_flux) == 1
    router = ev["router"]
    experts = {len(r["expert_counts"]) for r in router}
    assert len(experts) == 1 and len(router) == 2
    assert all(r["unused_experts"] == 0 and r["dropped"] == 0
               and r["collapse_flag"] is False for r in router)
    want = [
        f"Dataset** `{ds['dataset_id']}`",
        f"{_g(ds['sample_count'])} governed runs of "
        f"`{gm['source_model']}`, {ds['rejected_sample_count']} rejected",
        f"train {_g(sp['train'])}, validation {_g(sp['validation'])}, test "
        f"{_g(sp['test'])}",
        f"OOD {_g(sp['ood'])} (gas temperature {t_ood[1]:g}-{t_ood[2]:g} K "
        f"against {t_in[1]:g}-{t_in[2]:g} K)",
        f"{_g(tr['steps']['stop'])} steps, batch {tr['batch_size']}, Adam "
        f"(global-norm clip {opt['clip_global_norm']}), warmup "
        f"{sch['warmup_steps']} then cosine to "
        f"{100 * sch['min_lr_ratio']:.0f} % of "
        f"{_sci(sch['peak_learning_rate'])}; {tr['completion_state']}.",
        "tensor for tensor at step "
        f"{_g(rep['evidence']['fresh_runs_bitwise_equal_at_step'])}",
        f"median relative error {med[0]:.1f} % (admitted fluence), "
        f"{med[1]:.3f} % (final coverage), {med[2]:.1f} % (final "
        f"inventory), {med[3]:.1f} % (impingement flux)",
        f"90 % intervals cover {cov[0]:.1f} %, {cov[1]:.1f} % and "
        f"{cov[2]:.1f} % for the first three targets, and **{cov[3]:.1f} % "
        "for impingement flux**",
        "against error "
        f"{test['impingement_flux']['std_vs_error_spearman']:.2f})",
        f"RMSE grows {min(ratios):.1f}-{max(ratios):.1f}x and 90 % coverage "
        f"falls to {fluence_flux.pop()} % for fluence and flux",
        f"classes all {_g(sp['ood'])} OOD samples as "
        f"{'/'.join(ood['input_classes']['ood'])}",
        "AUROC "
        f"{ood['representation_mahalanobis_auroc_test_vs_ood']:.2f}",
        f"both MoE layers use all {experts.pop()} experts (largest share "
        f"{100 * router[0]['max_load_share']:.1f} % and "
        f"{100 * router[1]['max_load_share']:.1f} % on the test split), "
        "no token dropped, no collapse flagged",
    ]
    assert ood["input_classes"]["ood"] == {"EXTRAPOLATION": sp["ood"]}
    for line in want:
        assert line in flat, line


# ---- the roadmap's citations -----------------------------------------------

ROADMAP = ROOT / "docs" / "neural" / "ROADMAP.md"
DECISIONS = ROOT / "docs" / "tranche_h" / "GATE_A_AUDIT.md"
IDENT = re.compile(r"\b([A-Z]{1,3}-?\d+)\b")
#: The recorded owner decisions each stage waits on, as the decision table
#: defines them: only S3's multi-host deployment is one (OD-7). The compute
#: and budgets of S2 to S4 and the policy of S5 are the owner's, with no
#: decision recorded; OD-6 is the inference budget of the grounding
#: experiment and the long-horizon stages, not training compute.
STAGE_DECISIONS = {"S1": set(), "S2": set(), "S3": {"OD-7"}, "S4": set(),
                   "S5": set()}


def _decisions() -> dict:
    """The owner decisions the decision table in GATE_A_AUDIT.md defines:
    id -> what is to be decided."""
    out = {}
    for line in DECISIONS.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\| (?:\*\*)?(OD-\d+)(?:\*\*)? \| (.+?) \| [^|]+ \|$",
                     line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def _stages(text: str) -> dict:
    """The roadmap's stages: id -> (what it would take, who decides)."""
    out = {}
    for line in text.splitlines():
        m = re.match(r"\| (S\d+)\. ", line)
        if m:
            cells = [c.strip() for c in line.split("|")[1:-1]]
            out[m.group(1)] = (cells[1], cells[2])
    return out


def roadmap_problems(text: str, decisions: dict) -> list:
    stages = _stages(text)
    return [f"{i}: neither a stage of the roadmap nor a recorded owner "
            "decision" for i in sorted(set(IDENT.findall(text)))
            if i not in decisions and i not in stages]


def test_every_identifier_the_roadmap_cites_is_defined():
    decisions = _decisions()
    assert {f"OD-{n}" for n in range(1, 8)} <= set(decisions)
    text = ROADMAP.read_text(encoding="utf-8")
    assert roadmap_problems(text, decisions) == []


def test_an_identifier_nothing_defines_is_caught():
    text = ("| S1. A second law | a dataset under the same rule (T5) | "
            "the owner (OD-6) | a model |")
    assert roadmap_problems(text, {"OD-6": "budgets"}) == [
        "T5: neither a stage of the roadmap nor a recorded owner decision"]


def test_each_stage_names_the_recorded_decisions_it_waits_on():
    decisions = _decisions()
    stages = _stages(ROADMAP.read_text(encoding="utf-8"))
    assert sorted(stages) == sorted(STAGE_DECISIONS)
    for sid, (_, who) in stages.items():
        cited = set(re.findall(r"\bOD-\d+\b", who))
        assert cited <= set(decisions), (sid, who)
        assert cited == STAGE_DECISIONS[sid], (sid, who)
    assert decisions["OD-6"].startswith("Inference budgets")
