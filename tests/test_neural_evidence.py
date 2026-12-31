"""NF-1T s.57-60: the committed learned-model evidence re-derives.

``docs/neural/`` holds what ``tools/neural.py all`` wrote at a clean commit:
the governed development dataset, the training, resume and checkpoint
manifests, the final checkpoint's bytes, the evaluation, the architecture
manifests and meta validations, the distributed report and the claims.
Nothing here trusts those files: ``verify`` re-solves the budget, re-traces
the ~1T configuration and the development member abstractly, re-derives the
family table, re-checks every digest link, reloads the checkpoint and
recomputes the claims in a fresh authority history -- the same command the
CI runs. The tests below then pin what the evidence must never say.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "tools"))

from neural_support import require_jax  # noqa: E402

jax = require_jax()

import neural  # noqa: E402

from scientific_ai.neural import manifests  # noqa: E402


def _read(key):
    return json.loads((ROOT / neural.F[key]).read_text(encoding="utf-8"))


def test_the_committed_evidence_re_derives(capsys):
    rc = neural.cmd_verify(None)
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "neural evidence: PASS" in out


def test_every_evidence_document_is_well_formed():
    for key in ("dataset_manifest", "training", "training_resume_a",
                "training_resume_b", "checkpoint", "checkpoint_resume_a",
                "checkpoint_resume_b", "evaluation", "distributed",
                "dev_meta", "dev_manifest", "flagship_meta",
                "flagship_manifest"):
        assert manifests.problems(_read(key)) == [], key


def test_the_evidence_was_generated_at_a_commit():
    for key in ("training", "flagship_manifest", "dev_manifest"):
        sc = _read(key)["source_commit"]
        assert isinstance(sc, str) and len(sc) == 40, (key, sc)


def test_the_checkpoint_bytes_are_the_recorded_ones():
    raw = (ROOT / neural.F["checkpoint_bytes"]).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == \
        _read("checkpoint")["checkpoint_digest"]


def test_the_dataset_file_is_the_manifest_s():
    dman = _read("dataset_manifest")
    lines = (ROOT / neural.F["dataset"]).read_text(
        encoding="utf-8").splitlines()
    assert len(lines) == dman["sample_count"]


def test_the_flagship_is_counted_meta_validated_and_never_trained():
    man = _read("flagship_manifest")
    assert 950_000_000_000 <= man["trainable_parameters"] \
        <= 1_050_000_000_000
    assert 150_000_000_000 <= man["estimated_active_parameters_per_token"] \
        <= 250_000_000_000
    held = {c for c, v in man["claim_status"]["claims"].items()
            if v["holds"] and v["scope"] == "SUBJECT"}
    assert {"ARCHITECTURE_PARAMETER_VERIFIED",
            "ARCHITECTURE_META_VALIDATED"} <= held
    assert not held & {"DEVELOPMENT_MODEL_TRAINED", "LARGE_MODEL_TRAINED",
                       "DISTRIBUTED_HARDWARE_VALIDATED",
                       "SCIENTIFIC_PERFORMANCE_ESTABLISHED"}
    meta = _read("flagship_meta")
    assert meta["real_allocation_refused"] is True
    assert meta["allocation_guard"]["live_arrays_after"] == 0


def test_no_learned_record_was_accepted():
    claims = _read("claims")
    assert claims["acceptance_attempt"]["refused"] is True
    assert claims["semantics"] == list(manifests.PREDICTION_SEMANTICS)


@pytest.mark.parametrize("key", ["evaluation"])
def test_every_learned_output_is_a_non_authoritative_prediction(key):
    assert _read(key)["semantics"] == list(manifests.PREDICTION_SEMANTICS)


# ---- AUD-138: what verify derives again --------------------------------------
#
# The status's scale ladder is rendered from the family table, and the
# claims read each meta report's trace, routing, guard and refusal. verify
# derived neither the table nor the development member's report again, and
# held the flagship's report to its counts and result alone; the table's
# trained flags were written by hand. Each case below plants a document,
# re-derives what follows from it as the tool's own commands would, and
# runs verify. The committed documents follow from a fresh derivation:
# test_the_committed_evidence_re_derives holds them.

def _plant(monkeypatch, tmp_path, key, doc):
    """``doc`` in place of the committed document ``key``, for this test."""
    p = tmp_path / Path(neural.F[key]).name
    p.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n",
                 encoding="utf-8")
    monkeypatch.setitem(neural.F, key, p)


def _restate_status(monkeypatch, tmp_path):
    """The status written again from the documents as they now stand, as
    ``tools/neural.py status`` writes it, so that it follows from them."""
    from scientific_ai.neural import status
    st = neural.build_status()
    _plant(monkeypatch, tmp_path, "status", st)
    md = tmp_path / "SCIENTIFIC_AI_STATUS.md"
    md.write_text(status.render(st), encoding="utf-8")
    monkeypatch.setitem(neural.F, "status_md", md)
    return st


def _verify(capsys):
    rc = neural.cmd_verify(None)
    out = capsys.readouterr().out
    return rc, [line.strip()[len("PROBLEM: "):] for line in out.splitlines()
                if line.strip().startswith("PROBLEM: ")]


def test_verify_refuses_a_family_table_a_fresh_derivation_does_not_give(
        monkeypatch, tmp_path, capsys):
    """A rung no run trained, said to be trained in the family table, with
    the status restated over it: the status's ladder said the rung was
    trained, and verify passed."""
    fam = _read("family")
    assert fam["rungs"][0]["trained"] is False
    fam["rungs"][0]["trained"] = True
    _plant(monkeypatch, tmp_path, "family", fam)
    st = _restate_status(monkeypatch, tmp_path)
    assert st["scale_ladder"][0]["trained"] is True
    rc, problems = _verify(capsys)
    assert (rc, problems) == (1, [
        "docs/neural/architecture_family.json does not follow from the "
        "evidence: tools/neural.py architecture"])


@pytest.mark.parametrize("meta_key, manifest_key", [
    ("dev_meta", "dev_manifest"), ("flagship_meta", "flagship_manifest")],
    ids=["development", "flagship"])
def test_verify_refuses_a_meta_report_a_fresh_validation_does_not_give(
        meta_key, manifest_key, monkeypatch, tmp_path, capsys):
    """A meta report whose forward pass resolved to a shape its
    configuration does not give, the model manifest's claim status
    re-derived over it as ``rederive`` does and the status restated: the
    report still made the architecture meta-validated, and verify passed."""
    from scientific_ai.neural import family, solver
    rep = _read(meta_key)
    assert rep["forward"]["traced"] is True
    rep["forward"]["mean"] = [rep["forward"]["batch"], 99]
    _plant(monkeypatch, tmp_path, meta_key, rep)
    dev = family.development()
    if manifest_key == "dev_manifest":
        cfg, solve, members = dev, None, ()
    else:
        solve = family.solve_flagship()
        cfg, members = solver.config_from(solve), (dev.digest(),)
    man = neural._rederived_manifest(manifest_key, cfg, solve, members)
    assert man["claim_status"]["claims"]["ARCHITECTURE_META_VALIDATED"][
        "holds"] is True
    _plant(monkeypatch, tmp_path, manifest_key, man)
    _restate_status(monkeypatch, tmp_path)
    rc, problems = _verify(capsys)
    which = "development" if meta_key == "dev_meta" else "flagship"
    assert rc == 1 and len(problems) == 1, problems
    assert problems[0].startswith(
        f"the committed {which} meta report differs from a fresh one")


def test_the_family_table_says_trained_only_where_a_run_of_it_completed(
        monkeypatch, tmp_path):
    """``architecture`` wrote the development member as trained and every
    rung as not, by hand. Over evidence holding no run of the development
    member and a completed run of the 50m rung at its own count, the table
    still said the member was trained and the rung was not."""
    rung = _read("family")["rungs"][0]
    run = dict(_read("training"),
               model_configuration_digest=rung["config_digest"],
               parameter_count=rung["trainable_parameters"])
    assert manifests.problems(run) == [] and run["completion_state"] == \
        "COMPLETED"
    for key in ("dev_meta", "flagship_meta", "dev_manifest",
                "flagship_manifest", "family"):
        monkeypatch.setitem(neural.F, key, tmp_path / Path(neural.F[key]).name)
    for key in ("training_resume_a", "training_resume_b"):
        monkeypatch.setitem(neural.F, key, tmp_path / f"absent_{key}.json")
    _plant(monkeypatch, tmp_path, "training", run)
    assert neural.cmd_architecture(None) == 0
    fam = json.loads(neural.F["family"].read_text(encoding="utf-8"))
    assert fam["development"]["trained"] is False
    assert [r["trained"] for r in fam["rungs"]] == \
        [r["rung"] == rung["rung"] for r in fam["rungs"]]


# ---- AUD-140: what the dataset manifest states of its samples ---------------
#
# verify held the dataset manifest to its samples' bytes and digest alone:
# its counts, which the status renders, its splits, its normalisation and
# its leakage report were derived from the samples when it was written and
# never again. The committed manifest follows from its samples.

@pytest.mark.parametrize("spoil", ["split counts", "leakage report"])
def test_verify_refuses_a_dataset_manifest_its_samples_do_not_give(
        spoil, monkeypatch, tmp_path, capsys):
    """Split counts the samples do not have -- rendered by the status -- or
    a leakage report with a check dropped, the status restated over it:
    verify passed."""
    man = _read("dataset_manifest")
    if spoil == "split counts":
        man["splits"] = dict(man["splits"], train=man["splits"]["train"] - 1,
                             test=man["splits"]["test"] + 1)
    else:
        assert any(c["check"] == "ood_region_disjoint"
                   for c in man["leakage"]["checks"])
        man["leakage"]["checks"] = [c for c in man["leakage"]["checks"]
                                    if c["check"] != "ood_region_disjoint"]
    _plant(monkeypatch, tmp_path, "dataset_manifest", man)
    st = _restate_status(monkeypatch, tmp_path)
    assert st["development"]["dataset"]["splits"] == man["splits"]
    rc, problems = _verify(capsys)
    which = "splits" if spoil == "split counts" else "leakage"
    assert (rc, problems) == (1, [
        f"the dataset manifest does not follow from its samples ({which}): "
        "tools/neural.py dataset"])


# ---- AUD-142: the model manifests derived again whole ---------------------
#
# verify held each model manifest to its claim status, and the flagship's
# also to its configuration digest and its accounting; the status renders
# their structure, counts and estimates. The committed manifests are each
# what a fresh build of their configuration gives.

@pytest.mark.parametrize("key, field, which", [
    ("flagship_manifest", "num_layers", "flagship"),
    ("dev_manifest", "trainable_parameters", "development")],
    ids=["flagship", "development"])
def test_verify_refuses_a_model_manifest_its_configuration_does_not_give(
        key, field, which, monkeypatch, tmp_path, capsys):
    """A field its configuration does not give -- the flagship's layers, the
    development member's trainable parameters, each rendered by the
    status -- with the claim status as it was and the status restated over
    it: verify passed."""
    man = _read(key)
    man[field] = man[field] + 1
    _plant(monkeypatch, tmp_path, key, man)
    st = _restate_status(monkeypatch, tmp_path)
    shown = (st["flagship"]["layers"] if which == "flagship"
             else st["development"]["trainable_parameters"])
    assert shown == man[field]
    rc, problems = _verify(capsys)
    assert (rc, problems) == (1, [
        f"the {which} manifest does not follow from its configuration "
        f"({field}): tools/neural.py architecture"])


# ---- AUD-328: the evaluation, made again -------------------------------------
#
# The status prints the evaluation's errors. The report was bound to its
# checkpoint by a digest, and verify reloaded the checkpoint and looked only
# whether it gave numbers. The committed report is what the checkpoint gives:
# test_the_committed_evidence_re_derives evaluates it again.

@pytest.fixture(scope="module")
def evaluated_again():
    """What the stored checkpoint gives on the committed samples."""
    from scientific_ai.neural.model import checkpoint, pipeline
    _, samples, norm = neural.load_dataset()
    cfg = neural.family.development()
    params, buffers, _, _ = checkpoint.load(
        cfg, (ROOT / neural.F["checkpoint_bytes"]).read_bytes(),
        expected_digest=_read("checkpoint")["checkpoint_digest"])
    body, _ = pipeline.evaluation_body(cfg, params, buffers,
                                       neural.SRC.SCHEMA, norm, samples)
    return json.loads(json.dumps(body))


def _with(doc, path, change):
    """``doc`` with ``change`` made to what is at ``path``."""
    doc = json.loads(json.dumps(doc))
    node = doc
    for k in path[:-1]:
        node = node[k]
    was = node[path[-1]]
    node[path[-1]] = change(was)
    assert node[path[-1]] != was
    return doc


@pytest.mark.parametrize("path, change", [
    (("per_target", "test", "final_inventory", "rmse"), lambda x: x / 2),
    (("per_target", "ood", "final_coverage", "interval_coverage", "0.9"),
     lambda x: 0.9),
    (("ood", "input_classes", "ood", "EXTRAPOLATION"), lambda x: x - 1),
    (("constraints", "test", "constraints", "capture_only", "violations"),
     lambda x: 0),
    (("router", 0, "unused_experts"), lambda x: x + 1),
    (("limitations",), lambda x: x[1:]),
], ids=lambda x: "/".join(map(str, x)) if isinstance(x, tuple) else "")
def test_what_an_evaluation_says_is_what_its_checkpoint_gives(
        path, change, evaluated_again):
    """Every kind of thing it says, and the control: the report as it is
    committed, all six hundred and sixty-nine values of it."""
    eva = _read("evaluation")
    said = {k: eva[k] for k in evaluated_again}
    assert set(eva) - set(said) == {
        "schema", "model_config_digest", "checkpoint_digest",
        "checkpoint_manifest_digest", "dataset_digest",
        "normalization_digest", "reload"}
    assert neural.not_as_run(said, evaluated_again) == []
    assert neural.not_as_run(_with(said, path, change), evaluated_again) == [
        "/" + "/".join(map(str, path))]


def test_verify_refuses_an_evaluation_that_the_checkpoint_does_not_give(
        monkeypatch, tmp_path, capsys):
    """An error halved, and everything that follows from the report derived
    again as ``rederive`` and ``status`` do: verify passed, and the status
    printed it."""
    from scientific_ai.neural import solver
    path = ("per_target", "test", "final_inventory", "rmse")
    eva = _with(_read("evaluation"), path, lambda x: x / 2)
    _plant(monkeypatch, tmp_path, "evaluation", eva)
    dev, solve = neural.family.development(), neural.family.solve_flagship()
    for key, cfg, how, members in (
            ("dev_manifest", dev, None, ()),
            ("flagship_manifest", solver.config_from(solve), solve,
             (dev.digest(),))):
        _plant(monkeypatch, tmp_path, key,
               neural._rederived_manifest(key, cfg, how, members))
    _plant(monkeypatch, tmp_path, "family",
           neural.family_document(neural._evidence_docs()))
    _restate_status(monkeypatch, tmp_path)
    rc, problems = _verify(capsys)
    assert (rc, problems) == (1, [
        "the evaluation report is not what its checkpoint gives, evaluated "
        "again (/" + "/".join(path) + "): tools/neural.py pipeline"])


def test_two_evaluations_differ_by_no_more_than_rounding():
    """What verify calls the same: a number moved as another processor moves
    it, and nothing else."""
    was = {"a": [1.0, {"n": 3, "ok": True, "who": "x"}], "b": None,
           "c": 1e-6}
    assert neural.not_as_run(was, json.loads(json.dumps(was))) == []
    assert neural.not_as_run(was, {**was, "a": [1.004, was["a"][1]],
                                   "c": 2e-6}) == []
    for change, where in (
            ({"a": [1.02, was["a"][1]]}, ["/a/0"]),
            ({"a": [1, was["a"][1]]}, ["/a/0"]),
            ({"a": [1.0]}, ["/a"]),
            ({"a": [1.0, {"n": 4, "ok": 1, "who": "y"}]},
             ["/a/1/n", "/a/1/ok", "/a/1/who"]),
            ({"b": 0}, ["/b"]), ({"d": 1}, ["/d"])):
        assert neural.not_as_run(was, {**was, **change}) == where
        assert neural.not_as_run({**was, **change}, was) == where


# ---- AUD-413: ranks of equal values ------------------------------------------
#
# Two of the evaluation's numbers are of ranks, and equal values were ranked
# as the sort had left them. A representation that had collapsed to one point
# separated test from OOD perfectly, at 1.0, and a model that stated one
# deviation for every prediction was given a correlation with its errors.

@pytest.mark.parametrize("neg, pos, auroc", [
    ([1.0] * 5, [1.0] * 5, 1 / 2), ([1.0] * 3, [1.0], 1 / 2),
    ([1.0, 2.0], [2.0, 3.0], 7 / 8), ([2.0, 3.0], [1.0, 2.0], 1 / 8),
    ([1.0, 1.0, 2.0], [2.0], 5 / 6), ([1.0, 2.0], [3.0, 4.0], 1.0),
    ([3.0, 4.0], [1.0, 2.0], 0.0), ([], [1.0], None), ([1.0], [], None)])
def test_a_pair_at_one_distance_is_half_separated(neg, pos, auroc):
    """The AUROC is the share of the pairs that are in order, and an equal
    pair is half of one."""
    from scientific_ai.neural.model import evaluate
    got = evaluate._auroc(neg, pos)
    assert got is None if auroc is None else got == pytest.approx(auroc)


@pytest.mark.parametrize("a, b, rho", [
    ([1.0] * 4, [1.0, 2.0, 3.0, 4.0], None),
    ([1.0, 2.0, 3.0, 4.0], [5.0] * 4, None),
    ([1.0, 1.0, 2.0, 2.0], [1.0, 2.0, 3.0, 4.0], 2 / 5 ** 0.5),
    ([1.0, 2.0, 3.0], [1.0, 4.0, 9.0], 1.0),
    ([1.0, 2.0, 3.0], [9.0, 4.0, 1.0], -1.0),
    ([1.0, 2.0], [1.0, 2.0], None)])
def test_what_is_the_same_everywhere_goes_with_nothing(a, b, rho):
    """Spearman's correlation, equal values sharing the mean of their places,
    and none where one side puts nothing in an order."""
    from scientific_ai.neural.model import evaluate
    got = evaluate._spearman(a, b)
    assert got is None if rho is None else got == pytest.approx(rho)
