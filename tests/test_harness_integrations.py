"""The independent verifiers and the FMI boundary, held to what they claim.

Most of this runs anywhere: the slab and RC models, the closed-form series
check, the FMU boundary reader against real and tampered archives, the
FEniCSx lock, the FMU build's determinism. The parts that need an external
runtime -- dolfinx for the finite-element check, fmpy to execute the FMU --
run when one is configured (HARNESS_FENICSX_PYTHON, HARNESS_FMI_PYTHON) and are
SKIPPED otherwise; the hosted harness-integrations workflow sets
HARNESS_INTEGRATIONS_REQUIRED, under which a missing runtime is a FAILURE, so
those jobs cannot pass by skipping.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import struct
import sys
import zipfile
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import fenicsx_env as FE  # noqa: E402
import fmi_build as FBUILD  # noqa: E402

import scientific.models.slab_transient as ST  # noqa: E402
from scientific import fmi_boundary as FB  # noqa: E402
from scientific.checks import fenicsx_slab as FX  # noqa: E402
from scientific.checks import slab_series as SS  # noqa: E402
from scientific.checks import slab_mol as MOL  # noqa: E402
from scientific.identity import digest  # noqa: E402
from scientific.models.thermal_rc2 import (  # noqa: E402
    FMI_VARIABLES, ThermalRC2Model, closed_form,
)
from scientific.result import ResultBundle  # noqa: E402
from scientific.verification import Status  # noqa: E402

SLAB = {"L_m": 0.05, "k_W_m_K": 15.0, "rho_c_J_m3_K": 3.6e6,
        "q_W_m3": 2.0e5, "h_W_m2_K": 50.0, "T_inf_K": 300.0, "T0_K": 300.0,
        "t_end_s": 600.0, "n_cells": 40, "n_steps": 120}


def _required(kind: str) -> bool:
    return kind in os.environ.get("HARNESS_INTEGRATIONS_REQUIRED", "").split(",")


def _runtime(kind: str, var: str) -> str:
    exe = os.environ.get(var, "")
    if exe and Path(exe).is_file():
        return exe
    if _required(kind):
        pytest.fail(f"{kind} is REQUIRED here and {var} names no interpreter")
    pytest.skip(f"no {kind} runtime ({var} unset)")


def _wrong(p, factor_k=1.0, factor_h=1.0):
    """A producer that computes with wrong properties and declares the
    right ones: a wrong result that looks right from outside."""
    orig = ST._solve
    ST._solve = lambda pp, n, m: orig(
        {**pp, "k_W_m_K": pp["k_W_m_K"] * factor_k,
         "h_W_m2_K": pp["h_W_m2_K"] * factor_h}, n, m)
    try:
        return ST.SlabTransientModel().run(p)
    finally:
        ST._solve = orig


@pytest.fixture(scope="module")
def slab_bundle():
    return ST.SlabTransientModel().run(SLAB)


# ---- the slab model ------------------------------------------------------

def test_the_slab_conserves_heat_and_states_its_resolution(slab_bundle):
    assert all(i.holds for i in slab_bundle.invariants)
    for name in ST.SAMPLE_NAMES:
        q = slab_bundle.output(name).quantity
        assert q.resolution_class.value == "DISCRETIZATION_ESTIMATE"
        assert q.resolution > 0


def test_the_slab_estimate_is_honest_against_the_exact_series(slab_bundle):
    xs = [f * SLAB["L_m"] for f in ST.SAMPLE_FRACTIONS]
    exact = SS.series_temperature(SLAB, xs)
    for name, ref in zip(ST.SAMPLE_NAMES, exact):
        q = slab_bundle.output(name).quantity
        assert abs(q.value - ref) <= 3.0 * q.resolution


def test_an_odd_resolution_is_refused():
    with pytest.raises(ValueError, match="even"):
        ST.SlabTransientModel().run({**SLAB, "n_cells": 41})


@pytest.mark.parametrize("n", range(8, 129, 2))
def test_the_stated_estimate_holds_on_every_admissible_grid(n):
    """D-2026-131. The estimate is a claim about the error; it must hold
    against the exact series on every grid the model accepts, and every
    grid on which it does not hold must be refused. Before the repair
    n_cells only had to be even, and on n = 12, 20, 82, 84, 100 ... the
    series check failed the model's own stated resolution by up to 16x."""
    params = {**SLAB, "n_cells": n, "n_steps": 240}
    if n % ST.SAMPLE_GRID_MULTIPLE:
        with pytest.raises(ValueError, match="multiple of 8"):
            ST.SlabTransientModel().run(params)
        return
    b = ST.SlabTransientModel().run(params)
    assert SS.run_check(b, verifier_id="t").status.value == "PASS", n


def test_the_slab_converges_at_second_order():
    xs = [0.0]
    ref = SS.series_temperature(SLAB, xs)[0]
    errs = []
    for n, m in ((24, 72), (48, 144), (96, 288)):
        b = ST.SlabTransientModel().run({**SLAB, "n_cells": n,
                                         "n_steps": m})
        errs.append(abs(b.output("T_at_0").quantity.value - ref))
    orders = [math.log(a / b) / math.log(2) for a, b in zip(errs, errs[1:])]
    assert all(o > 1.8 for o in orders), orders


# ---- the method-of-lines check -------------------------------------------

def test_the_mol_check_passes_the_correct_solver(slab_bundle):
    r = MOL.run_check(slab_bundle, verifier_id="test")
    assert r.status is Status.PASS
    assert r.measured.value <= 1.0
    assert r.check_type.value == "INDEPENDENT_IMPLEMENTATION"
    assert r.independence.value == "DIFFERENT_DISCRETIZATION"


@pytest.mark.parametrize("fk, fh", [(1.10, 1.0), (1.0, 1.5), (0.95, 1.0)])
def test_the_mol_check_rejects_a_wrong_solver(fk, fh):
    """CONTROL: a solver run with the wrong conductivity or film
    coefficient, labelled as the declared one, must FAIL -- the check is
    only as good as its ability to disagree."""
    bad = _wrong(SLAB, fk, fh)
    assert MOL.run_check(bad, verifier_id="test").status is Status.FAIL


def test_the_mol_check_agrees_with_the_exact_series():
    """The check's own answer, against the closed form, inside its own
    stated estimate: a check that is wrong in the same direction as the
    producer would pass it, so the check is checked too."""
    xs = [f * SLAB["L_m"] for f in MOL.SAMPLE_FRACTIONS]
    exact = SS.series_temperature(SLAB, xs)
    coarse = MOL.mol_temperature(SLAB, MOL.NODES)
    fine = MOL.mol_temperature(SLAB, 2 * MOL.NODES)
    for e, c, f in zip(exact, coarse, fine):
        # the check answers with the fine solution and states |c - f| / 3
        # as its error; the exact series must sit inside that, with the
        # same factor of safety the criterion uses
        assert abs(f - e) <= MOL.GCI_SAFETY * abs(c - f) / 3.0


def test_the_mol_check_states_its_own_answer_as_its_agreement(slab_bundle):
    """AUD-025: what the MOL check states it agrees on is its fine solution
    at each sample, with the error its criterion credits it -- three times
    |coarse - fine| / 3, plus rounding -- which the test above holds
    against the exact series."""
    r = MOL.run_check(slab_bundle, verifier_id="test")
    coarse = MOL.mol_temperature(SLAB, MOL.NODES)
    fine = MOL.mol_temperature(SLAB, 2 * MOL.NODES)
    got = dict(r.agreement)
    assert set(got) == set(MOL.SAMPLE_NAMES)
    eps = sys.float_info.epsilon
    for name, c, f in zip(MOL.SAMPLE_NAMES, coarse, fine):
        q = got[name]
        assert q.value == f and q.unit == "K"
        assert q.resolution == MOL.GCI_SAFETY * (abs(c - f) / 3.0) \
            + 64 * eps * abs(f)


def _with_samples(bundle, values, resolution):
    """The bundle with its five sample outputs replaced: a producer whose
    answer is exactly ``values``, stating ``resolution`` as its error."""
    import dataclasses
    from scientific.quantity import Quantity, ResolutionClass
    by = dict(zip(MOL.SAMPLE_NAMES, values))
    outs = []
    for o in bundle.outputs:
        if o.name in by:
            q = Quantity(by[o.name], "K", resolution=resolution,
                         resolution_class=ResolutionClass
                         .DISCRETIZATION_ESTIMATE,
                         resolution_basis="test producer",
                         reporting_digits=12)
            o = dataclasses.replace(o, quantity=q)
        outs.append(o)
    return dataclasses.replace(bundle, outputs=tuple(outs))


def test_the_mol_check_passes_a_perfect_producer(slab_bundle):
    """A producer that returns the EXACT solution, claiming almost no
    error, must pass: the check answers with its fine solution, whose error
    its stated estimate covers. Answering with the coarse solution instead
    (four times the error, the same estimate) fails this producer -- which
    is how that defect in this check's first draft was caught."""
    xs = [f * SLAB["L_m"] for f in MOL.SAMPLE_FRACTIONS]
    exact = SS.series_temperature(SLAB, xs)
    perfect = _with_samples(slab_bundle, exact, 1e-12)
    r = MOL.run_check(perfect, verifier_id="test")
    assert r.status is Status.PASS, r.measured


def test_the_mol_check_fails_a_near_miss(slab_bundle):
    """CONTROL at the edge: the exact solution moved by five times the
    check's own tolerance must FAIL. A wrong solver off by a percent would
    fail almost any criterion; this one fails only if the check's own error
    estimate is the small one it states."""
    xs = [f * SLAB["L_m"] for f in MOL.SAMPLE_FRACTIONS]
    exact = SS.series_temperature(SLAB, xs)
    coarse = MOL.mol_temperature(SLAB, MOL.NODES)
    fine = MOL.mol_temperature(SLAB, 2 * MOL.NODES)
    tol = max(MOL.GCI_SAFETY * abs(c - f) / 3.0
              for c, f in zip(coarse, fine))
    near = _with_samples(slab_bundle, [e + 5.0 * tol for e in exact], 1e-12)
    assert MOL.run_check(near, verifier_id="test").status is Status.FAIL


def test_the_mol_check_refuses_another_model():
    b = ThermalRC2Model().run({"t_end_s": 10.0})
    with pytest.raises(ValueError, match="this check is for"):
        MOL.run_check(b, verifier_id="test")


def test_the_mol_check_shares_no_code_with_the_producer():
    assert MOL.check_digest() != ST.SlabTransientModel(
    ).implementation_digest()
    src = (ROOT / "scientific/checks/slab_mol.py").read_text()
    assert "slab_transient" not in src.split('"""', 2)[2].replace(
        'MODEL_ID = "thermal.slab_transient"', "")


# ---- the series check ----------------------------------------------------

def test_the_series_check_passes_the_correct_solver(slab_bundle):
    r = SS.run_check(slab_bundle, verifier_id="test")
    assert r.status is Status.PASS
    assert r.measured.value <= 1.0


@pytest.mark.parametrize("fk, fh", [(1.10, 1.0), (1.0, 1.5), (0.95, 1.0)])
def test_the_series_check_rejects_a_wrong_solver(fk, fh):
    bad = _wrong(SLAB, fk, fh)
    assert SS.run_check(bad, verifier_id="test").status is Status.FAIL


def test_the_series_check_states_the_series_as_its_agreement(slab_bundle):
    """AUD-025: the series check's agreement is the series at each sample,
    stated to the rounding its criterion credits it with."""
    r = SS.run_check(slab_bundle, verifier_id="test")
    xs = [f * SLAB["L_m"] for f in SS.SAMPLE_FRACTIONS]
    ref = SS.series_temperature(SLAB, xs)
    got = dict(r.agreement)
    assert set(got) == set(SS.SAMPLE_NAMES)
    for name, v in zip(SS.SAMPLE_NAMES, ref):
        assert (got[name].value, got[name].unit) == (v, "K")
        assert got[name].resolution == 64 * sys.float_info.epsilon * abs(v)


def test_the_series_check_refuses_another_model():
    b = ThermalRC2Model().run({"t_end_s": 10.0})
    with pytest.raises(ValueError, match="this check is for"):
        SS.run_check(b, verifier_id="test")


def test_the_series_is_steady_at_long_times():
    p = {**SLAB, "t_end_s": 1e9}
    x = [0.0, SLAB["L_m"]]
    got = SS.series_temperature(p, x)
    L, k, q, h, Ti = (p[n] for n in ("L_m", "k_W_m_K", "q_W_m3", "h_W_m2_K",
                                     "T_inf_K"))
    steady = [Ti + q * L / h + q * L * L / (2 * k), Ti + q * L / h]
    assert got == pytest.approx(steady, rel=1e-12)


# ---- the FEniCSx check without and with dolfinx --------------------------

# ---- a bundle that a check cannot compute from (AUD-040) ----

def _of_each_check() -> dict:
    """Each independent check, by name: ``(module, a bundle it is for, the
    parameters it computes from)``. The FMU's is the closed form's own, under
    the name and with the claim that the FMU's carries."""
    from scientific.checks import fmu_rc2, langmuir_rk4, rc2_rk4
    from scientific.models.surface_adsorption import SurfaceAdsorptionModel
    slab = ST.SlabTransientModel().run(SLAB)
    rc = ThermalRC2Model().run(ThermalRC2Model().validate({}))
    model = SurfaceAdsorptionModel()
    gas = model.run(model.validate({
        "pressure_Pa": 1e-4, "T_gas_K": 300.0, "mass_amu": 17.035,
        "sticking": 0.2, "capacity_per_m2": 1e19, "window_s": 50.0}))
    rec = rc.to_record()
    fmu = ResultBundle.from_record({
        **rec, "model_id": fmu_rc2.FMU_MODEL_ID,
        "model_version": fmu_rc2.FMU_MODEL_VERSION,
        "provenance": {**rec["provenance"], "fmi": {"claim_boundary": {
            "authority": FB.REQUIRED_AUTHORITY,
            "scientific_model": fmu_rc2.REF_MODEL_ID}}}})
    return {m.__name__.rsplit(".", 1)[-1]: (m, b, names) for m, b, names in (
        (SS, slab, SS.PARAMETERS), (MOL, slab, MOL.PARAMETERS),
        (FX, slab, FX.PARAMETERS),
        (rc2_rk4, rc, rc2_rk4.PARAMETERS),
        (langmuir_rk4, gas, langmuir_rk4.PARAMETERS),
        (fmu_rc2, fmu, tuple(rc.parameters)))}


@pytest.fixture(scope="module")
def each_check():
    return _of_each_check()


def _with_parameter(bundle, name, value):
    """``bundle`` read back from a record that has ``value`` there and is
    whole in every other way: its digest is of what it now says."""
    rec = json.loads(json.dumps(bundle.to_record()))
    rec["parameters"][name] = value
    rec["parameter_digest"] = digest(rec["parameters"])
    return ResultBundle.from_record(rec)


EACH = ["slab_series", "slab_mol", "fenicsx_slab", "rc2_rk4", "langmuir_rk4",
        "fmu_rc2"]


@pytest.mark.parametrize("value", [10 ** 400, "0.05", None, True],
                         ids=["too large", "text", "nothing", "a truth"])
@pytest.mark.parametrize("name", EACH)
def test_a_check_says_which_parameter_it_cannot_compute_from(
        name, value, each_check, monkeypatch):
    """A bundle read back may carry a parameter that is no number a float
    holds: its record's digest is of what it says, and that is all that is
    asked of it. Each check raised on it, so that a verification left no
    result at all, or read text and truth as numbers. It says NOT_RUN, and
    of which parameter; what it says it computes from is what it does."""
    monkeypatch.delenv(FX.ENV_VAR, raising=False)
    check, bundle, computed_from = each_check[name]
    for parameter in computed_from:
        got = check.run_check(_with_parameter(bundle, parameter, value),
                              verifier_id="v")
        assert got.status is Status.NOT_RUN, parameter
        assert got.measured is None and got.agreement == ()
        assert got.limitations[-1] == (
            f"the bundle's {parameter} is no number that a float holds; "
            "nothing to compute from")
    was = check.run_check(bundle, verifier_id="v")
    assert was.status is (Status.NOT_RUN if name == "fenicsx_slab"
                          else Status.PASS), "the control"


@pytest.mark.parametrize("name, parameter, value, why", [
    ("slab_series", "h_W_m2_K", 0.0, "ZeroDivisionError"),
    ("slab_series", "h_W_m2_K", 5e-324, "is no finite number"),
    ("slab_mol", "t_end_s", 0.0, "no time passes"),
    ("slab_mol", "T0_K", 0.0, "BDF did not start"),
    ("slab_mol", "rho_c_J_m3_K", 0.0, "ZeroDivisionError"),
    ("rc2_rk4", "C1_J_K", 0.0, "ZeroDivisionError"),
    ("rc2_rk4", "T1_0_K", 1e308, "is no finite number"),
    ("rc2_rk4", "t_end_s", 1e9, "too stiff for"),
    ("langmuir_rk4", "T_gas_K", -1.0, "ValueError"),
    ("langmuir_rk4", "capacity_per_m2", 0.0, "ZeroDivisionError"),
    ("fmu_rc2", "C1_J_K", -1.0, "ModelError: C1_J_K: -1.0 < "),
])
def test_a_check_with_no_answer_of_its_own_says_so(name, parameter, value,
                                                   why, each_check):
    """And a number can be one that the check's own arithmetic does not
    survive, where the producer's model would have refused it: the check has
    nothing to hold the bundle to, which is no verdict on it."""
    check, bundle, _ = each_check[name]
    got = check.run_check(_with_parameter(bundle, parameter, value),
                          verifier_id="v")
    assert got.status is Status.NOT_RUN and got.agreement == ()
    assert why in got.limitations[-1], got.limitations[-1]


def test_the_fenicsx_check_is_not_run_without_a_runtime(slab_bundle,
                                                        monkeypatch):
    monkeypatch.delenv(FX.ENV_VAR, raising=False)
    r = FX.run_check(slab_bundle, verifier_id="test")
    assert r.status is Status.NOT_RUN
    assert any("FEniCSx unavailable" in lim for lim in r.limitations)


def test_the_fenicsx_runner_is_identified_by_its_bytes():
    d = FX.check_digest()
    assert len(d) == 64
    assert FX.runner_sha256() == __import__("hashlib").sha256(
        FX.RUNNER.read_bytes()).hexdigest()


def test_fenicsx_agrees_with_the_solver_and_rejects_a_wrong_one(slab_bundle):
    exe = _runtime("fenicsx", FX.ENV_VAR)
    ok = FX.run_check(slab_bundle, verifier_id="test", exe=exe)
    assert ok.status is Status.PASS, ok.to_record()
    assert ok.evidence
    bad = FX.run_check(_wrong(SLAB, 1.10), verifier_id="test", exe=exe)
    assert bad.status is Status.FAIL


def test_fenicsx_reduces_to_the_one_dimensional_slab():
    exe = _runtime("fenicsx", FX.ENV_VAR)
    fem = FX.fem_solution(SLAB, exe=exe)
    assert fem["lateral_max_abs_K"] <= FX.LATERAL_MAX_K
    assert abs(fem["fine"]["energy"]["residual_rel"]) <= 1e-9


# ---- the runner's answer, checked before it is compared (AUD-032) ---------

def _answering(monkeypatch, answer):
    """The runner replaced by a stand-in that writes ``answer(request)`` as
    its result, in the place and with the request digest the real one
    would: the check meets an answer of any shape without dolfinx. Written
    as the runner writes, so a NaN arrives as the token ``NaN``."""
    import hashlib
    import subprocess

    def run(argv, **kw):
        raw = Path(argv[-2]).read_bytes()
        request = json.loads(raw)
        body = answer(request)
        if isinstance(body, dict):
            body = {"kind": request["kind"],
                    "request_sha256": hashlib.sha256(raw).hexdigest(),
                    "provenance": {"dolfinx": "stand-in", "petsc": "-",
                                   "mpi": "-"}, **body}
        Path(argv[-1]).write_text(json.dumps(body), encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(FX.subprocess, "run", run)


def _producer_values(bundle) -> list:
    return [bundle.output(n).quantity.value for n in FX.SAMPLE_NAMES]


def test_an_answer_that_agrees_reaches_a_verdict(slab_bundle, monkeypatch):
    """Control: through the stand-in, an answer holding the producer's own
    values at every point PASSES, and one 50 K off FAILS. The refusals
    below are refusals of a shape, not of the stand-in."""
    vals = _producer_values(slab_bundle)
    _answering(monkeypatch, lambda r: {"T": vals, "lateral_max_abs_K": 0.0})
    ok = FX.run_check(slab_bundle, verifier_id="test", exe=sys.executable)
    assert ok.status is Status.PASS, ok.to_record()
    _answering(monkeypatch, lambda r: {"T": [v + 50.0 for v in vals],
                                       "lateral_max_abs_K": 0.0})
    bad = FX.run_check(slab_bundle, verifier_id="test", exe=sys.executable)
    assert bad.status is Status.FAIL


def test_the_fenicsx_check_states_the_answer_it_compared(slab_bundle,
                                                         monkeypatch):
    """AUD-025: through the stand-in, the agreement is the fine solve's
    answer at each sample, with three times the Richardson estimate
    |T_h - T_2h| / 3 plus rounding -- the check's side of its criterion.
    The stand-in answers the coarse solve (half the cells) 3e-5 K warmer
    at each successive point."""
    vals = _producer_values(slab_bundle)
    fine = [v + 1e-4 for v in vals]
    coarse = [t + 3e-5 * (i + 1) for i, t in enumerate(fine)]
    _answering(monkeypatch, lambda r: {
        "T": fine if r["nx"] == FX.NX else coarse,
        "lateral_max_abs_K": 0.0})
    r = FX.run_check(slab_bundle, verifier_id="test", exe=sys.executable)
    got = dict(r.agreement)
    assert set(got) == set(FX.SAMPLE_NAMES)
    for name, t, c in zip(FX.SAMPLE_NAMES, fine, coarse):
        assert (got[name].value, got[name].unit) == (t, "K")
        assert got[name].resolution == FX.GCI_SAFETY * (abs(t - c) / 3.0) \
            + 64 * sys.float_info.epsilon * abs(t)


def test_an_answer_with_no_samples_is_refused_not_passed(slab_bundle,
                                                         monkeypatch):
    """AUD-032. The comparison paired outputs with answers and stopped at
    the shorter side, so an answer holding no temperatures compared nothing
    and PASSED with measured 0.0."""
    _answering(monkeypatch, lambda r: {"T": [], "lateral_max_abs_K": 0.0})
    with pytest.raises(RuntimeError, match="holds 0 temperature"):
        FX.run_check(slab_bundle, verifier_id="test", exe=sys.executable)


@pytest.mark.parametrize("answer,why", [
    (lambda r: {"T": [300.0] * (len(r["x_samples"]) - 1),
                "lateral_max_abs_K": 0.0}, "temperature.s. for 5 sample"),
    (lambda r: {"T": {"0.0": 300.0}, "lateral_max_abs_K": 0.0},
     "no list of"),
    (lambda r: {"T": [300.0, math.nan, 300.0, 300.0, 300.0],
                "lateral_max_abs_K": 0.0}, "no finite number"),
    (lambda r: {"T": [300.0, 300.0, True, 300.0, 300.0],
                "lateral_max_abs_K": 0.0}, "no finite number"),
    (lambda r: {"T": [300.0] * 5, "lateral_max_abs_K": math.nan},
     "lateral spread"),
    (lambda r: {"T": [300.0] * 5, "lateral_max_abs_K": -1.0},
     "lateral spread"),
    (lambda r: {"T": [300.0] * 5}, "lateral spread"),
    (lambda r: ["not", "an", "object"], "not an object"),
], ids=["one-point-short", "not-a-list", "nan", "bool", "lateral-nan",
        "lateral-negative", "lateral-missing", "not-an-object"])
def test_a_slab_answer_unfit_to_compare_is_refused(monkeypatch, answer, why):
    _answering(monkeypatch, answer)
    request = FX.slab_request(SLAB, 8, 2, 4)
    with pytest.raises(RuntimeError, match=why):
        FX.run_runner(request, exe=sys.executable)


def test_a_well_formed_slab_answer_is_returned(monkeypatch):
    """Control for the refusals above: the same stand-in, well formed."""
    _answering(monkeypatch, lambda r: {"T": [300.0] * len(r["x_samples"]),
                                       "lateral_max_abs_K": 0.0})
    res = FX.run_runner(FX.slab_request(SLAB, 8, 2, 4), exe=sys.executable)
    assert res["T"] == [300.0] * 5


def test_the_comparison_refuses_rather_than_shortens(slab_bundle,
                                                     monkeypatch):
    """Behind the runner's refusal, the pairing itself: a FEM solution
    shorter than the outputs, however it arrived, is not compared on fewer
    points."""
    vals = _producer_values(slab_bundle)[:2]
    prov = {"dolfinx": "stand-in", "petsc": "-", "mpi": "-"}
    run = {"T": vals, "lateral_max_abs_K": 0.0, "provenance": prov}
    monkeypatch.setattr(FX, "fem_solution", lambda params, exe=None: {
        "T": vals, "estimate": [0.0] * len(vals), "lateral_max_abs_K": 0.0,
        "fine": run, "coarse": run})
    with pytest.raises(ValueError):
        FX.run_check(slab_bundle, verifier_id="test", exe=sys.executable)


# ---- the FEniCSx environment lock ----------------------------------------

def test_the_committed_lock_and_its_sha256_record_agree():
    n = FE.check_lock(FE.LOCK.read_text(), FE.SHA_RECORD.read_text())
    assert n > 100


@pytest.mark.parametrize("line, why", [
    ("https://example.org/linux-64/x-1-0.conda#" + "0" * 32, "conda-forge"),
    # AUD-160: each starts with the channel; curl sends the first to
    # /bioconda/linux-64/x-1-0.conda, and the second is the server's to read
    ("https://conda.anaconda.org/conda-forge/../bioconda/linux-64/"
     "x-1-0.conda#" + "0" * 32, "conda-forge"),
    ("https://conda.anaconda.org/conda-forge/%2e%2e/bioconda/linux-64/"
     "x-1-0.conda#" + "0" * 32, "conda-forge"),
    ("https://conda.anaconda.org/conda-forge/linux-64/x-1-0.conda",
     "explicit, hashed"),
    ("https://conda.anaconda.org/conda-forge/linux-64/x-1-0.conda#xyz",
     "32 hex"),
])
def test_a_lock_line_outside_the_policy_is_refused(line, why):
    with pytest.raises(FE.EnvError, match=why):
        FE.lock_entries("@EXPLICIT\n" + line + "\n")


def test_a_package_only_in_the_lock_is_refused():
    """Installed but never given a sha256: it would enter unverified."""
    lock = FE.LOCK.read_text() + (
        "https://conda.anaconda.org/conda-forge/linux-64/extra-1-0.conda#"
        + "0" * 32 + "\n")
    with pytest.raises(FE.EnvError, match="only in lock"):
        FE.check_lock(lock, FE.SHA_RECORD.read_text())


def test_a_package_only_in_the_record_is_refused():
    """The record vouches for something the environment does not have: the
    two files have stopped describing one environment."""
    rec = json.loads(FE.SHA_RECORD.read_text())
    extra = dict(rec["packages"][0])
    extra["url"] = extra["url"].replace(".conda", "-extra.conda")
    rec["packages"].append(extra)
    with pytest.raises(FE.EnvError, match="only in record"):
        FE.check_lock(FE.LOCK.read_text(), json.dumps(rec))


def test_a_lock_that_disagrees_with_its_record_is_refused():
    lock = FE.LOCK.read_text()
    first = next(ln for ln in lock.splitlines() if ln.startswith("https://"))
    url, _, md5 = first.partition("#")
    bad = lock.replace(first, url + "#" + ("0" if md5[0] != "0" else "1")
                       + md5[1:])
    with pytest.raises(FE.EnvError, match="md5 differs"):
        FE.check_lock(bad, FE.SHA_RECORD.read_text())


def test_the_cache_check_finds_a_missing_and_a_wrong_package(tmp_path):
    rec = json.loads(FE.SHA_RECORD.read_text())
    rec["packages"] = rec["packages"][:2]
    text = json.dumps(rec)
    pkgs = tmp_path / "pkgs"
    pkgs.mkdir()
    (pkgs / rec["packages"][0]["url"].rsplit("/", 1)[1]).write_bytes(b"x")
    with pytest.raises(FE.EnvError) as exc:
        FE.verify_cache(tmp_path, text)
    assert "missing" in str(exc.value) and "mismatch" in str(exc.value)


# ---- the RC network closed form ------------------------------------------

def test_the_closed_form_starts_at_the_initial_state_and_ends_steady():
    p = ThermalRC2Model().validate({"T1_0_K": 290.0, "T2_0_K": 310.0})
    r0 = closed_form(p, 0.0)
    assert r0["T1"] == pytest.approx(290.0, abs=1e-9)
    assert r0["T2"] == pytest.approx(310.0, abs=1e-9)
    rinf = closed_form(p, 1e9)
    s2 = p["Tamb_K"] + p["Q_W"] / p["G2a_W_K"]
    assert rinf["T2"] == pytest.approx(s2, rel=1e-12)
    assert rinf["T1"] == pytest.approx(s2 + p["Q_W"] / p["G12_W_K"],
                                       rel=1e-12)


def test_the_closed_form_conserves_heat():
    b = ThermalRC2Model().run({"t_end_s": 1234.5})
    assert all(i.holds for i in b.invariants)


# ---- the FMU build and the FMI boundary ----------------------------------

needs_cc = pytest.mark.skipif(shutil.which("cc") is None and
                              shutil.which("gcc") is None,
                              reason="no C compiler")


@pytest.fixture(scope="module")
def fmu_build(tmp_path_factory):
    if shutil.which("cc") is None and shutil.which("gcc") is None:
        pytest.skip("no C compiler")
    out = tmp_path_factory.mktemp("fmu")
    return FBUILD.build(out), FBUILD.build(out / "fault", fault=True), out


@needs_cc
def test_the_fmu_build_is_deterministic_on_one_host(fmu_build, tmp_path):
    rec, fault, _ = fmu_build
    again = FBUILD.build(tmp_path)
    assert again["fmu_sha256"] == rec["fmu_sha256"]
    assert fault["fmu_sha256"] != rec["fmu_sha256"]


def test_a_modified_vendored_header_stops_the_build(tmp_path, monkeypatch):
    hdr = tmp_path / "fmi3"
    shutil.copytree(FBUILD.HEADERS, hdr)
    (hdr / "fmi3Functions.h").write_text("/* changed */\n")
    monkeypatch.setattr(FBUILD, "HEADERS", hdr)
    with pytest.raises(FBUILD.BuildError, match="fmi3Functions.h"):
        FBUILD.check_headers()


@pytest.mark.parametrize("made", [
    b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x03\x00\xb7\x00" + bytes(44),
    b"\xcf\xfa\xed\xfe" + bytes(60),
], ids=["an_aarch64_elf", "a_mach_o"])
def test_a_binary_for_another_platform_is_not_packed_as_x86_64_linux(
        tmp_path, monkeypatch, made):
    """AUD-159: the build filed whatever the host's compiler made under
    binaries/x86_64-linux and recorded that platform, so on another host
    the archive and its record would say what the bytes are not. A
    stand-in compiler makes another platform's binary; the real one makes
    an x86-64 ELF, which the test above packs."""
    made_file = tmp_path / "made.bin"
    made_file.write_bytes(made)
    cc = tmp_path / "bin" / "cc"
    cc.parent.mkdir()
    cc.write_text('#!/bin/sh\n'
                  'if [ "$1" = --version ]; then echo stand-in; exit 0; fi\n'
                  'while [ $# -gt 0 ] && [ "$1" != -o ]; do shift; done\n'
                  f'cat "{made_file}" > "$2"\n')
    cc.chmod(0o755)
    monkeypatch.setenv("PATH", f"{cc.parent}{os.pathsep}{os.environ['PATH']}")
    with pytest.raises(FBUILD.BuildError, match="no x86-64 ELF"):
        FBUILD.build(tmp_path / "fmu")
    assert not (tmp_path / "fmu" / "thermal_rc2.fmu").exists()


@needs_cc
def test_the_boundary_reads_the_real_fmu(fmu_build):
    rec, _, _ = fmu_build
    d = FB.describe(rec["fmu"])
    assert d.archive_sha256 == rec["fmu_sha256"]
    assert d.claim["observation_kind"] == "SIMULATION_RESULT"
    assert d.claim["authority"] == "NON_AUTHORITATIVE"
    assert FB.contract_differences(d, FMI_VARIABLES) == []


def _copy(src, dst, md=None, extra=(), drop_binary=False, link=None):
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if drop_binary and info.filename.startswith("binaries/"):
                continue
            if info.filename == "modelDescription.xml" and md:
                data = md(data)
            zout.writestr(info, data)
        for name, data in extra:
            zout.writestr(name, data)
        if link:
            zi = zipfile.ZipInfo(link)
            zi.external_attr = (0o120777 << 16)
            zout.writestr(zi, b"/etc/passwd")
    return dst


@needs_cc
@pytest.mark.parametrize("case, kw, why", [
    ("no_annotation", dict(md=lambda d: d.replace(
        b"org.scientific-ai-harness.claim-boundary", b"other")),
     "claim-boundary"),
    ("measured", dict(md=lambda d: d.replace(
        b'"SIMULATION_RESULT"', b'"RAW_OBSERVATION"')), "SIMULATION_RESULT"),
    ("authority", dict(md=lambda d: d.replace(
        b'"NON_AUTHORITATIVE"', b'"AUTHORITATIVE"')), "no authority"),
    ("fmi2", dict(md=lambda d: d.replace(b'fmiVersion="3.0"',
                                         b'fmiVersion="2.0"')), "3.0"),
    ("undefined_unit", dict(md=lambda d: d.replace(
        b'unit="K" min="0"/>', b'unit="degC" min="0"/>')), "not defined"),
    # D-2026-128: a unit is admitted by its definition, not by its name.
    ("celsius_named_kelvin", dict(md=lambda d: d.replace(
        b'<Unit name="K"><BaseUnit K="1"/></Unit>',
        b'<Unit name="K"><BaseUnit K="1" offset="273.15"/></Unit>')),
     "offset 273.15"),
    ("energy_named_watt", dict(md=lambda d: d.replace(
        b'<Unit name="W"><BaseUnit kg="1" m="2" s="-3"/></Unit>',
        b'<Unit name="W"><BaseUnit kg="1" m="2" s="-2"/></Unit>')),
     "the harness's 'W'"),
    ("scaled_kelvin", dict(md=lambda d: d.replace(
        b'<Unit name="K"><BaseUnit K="1"/></Unit>',
        b'<Unit name="K"><BaseUnit K="1" factor="0.001"/></Unit>')),
     "factor 0.001"),
    ("unit_without_definition", dict(md=lambda d: d.replace(
        b'<Unit name="K"><BaseUnit K="1"/></Unit>', b'<Unit name="K"/>')),
     "no BaseUnit"),
    ("unit_the_harness_does_not_hold", dict(md=lambda d: d.replace(
        b'<Unit name="s"><BaseUnit s="1"/></Unit>',
        b'<Unit name="s"><BaseUnit s="1"/></Unit>'
        b'<Unit name="mK"><BaseUnit K="1" factor="0.001"/></Unit>').replace(
        b'unit="K" min="0"/>', b'unit="mK" min="0"/>')),
     "no definition of unit 'mK'"),
    ("unit_defined_twice", dict(md=lambda d: d.replace(
        b'<Unit name="s"><BaseUnit s="1"/></Unit>',
        b'<Unit name="s"><BaseUnit s="1"/></Unit>'
        b'<Unit name="K"><BaseUnit K="1" offset="273.15"/></Unit>')),
     "defined twice"),
    # D-2026-129: an unknown codec raised LookupError and a multi-byte one
    # ValueError -- crashes, not refusals; ISO-8859-1 parsed, though FMI 3.0
    # model descriptions are UTF-8.
    ("unknown_encoding", dict(md=lambda d: d.replace(
        b'encoding="UTF-8"', b'encoding="UTF-x"', 1)), "requires UTF-8"),
    ("multibyte_encoding", dict(md=lambda d: d.replace(
        b'encoding="UTF-8"', b'encoding="EUC-JP"', 1)), "requires UTF-8"),
    ("latin1_encoding", dict(md=lambda d: d.replace(
        b'encoding="UTF-8"', b'encoding="ISO-8859-1"', 1)), "requires UTF-8"),
    ("float32_output_with_no_unit", dict(md=lambda d: d.replace(
        b'<Float64 name="E_stored" valueReference="13" causality="output" '
        b'variability="continuous" declaredType="Energy"',
        b'<Float32 name="E_stored" valueReference="13" causality="output" '
        b'variability="continuous"')), "a output with no unit"),
    ("doctype", dict(md=lambda d: d.replace(
        b"<fmiModelDescription", b"<!DOCTYPE a>\n<fmiModelDescription", 1)),
     "DOCTYPE"),
    ("escape", dict(extra=(("../x", b"x"),)), "escapes"),
    ("absolute", dict(extra=(("/abs", b"x"),)), "escapes"),
    ("link", dict(link="binaries/x86_64-linux/evil.so"), "link"),
    ("no_binary", dict(drop_binary=True), "no binary"),
])
def test_the_boundary_refuses_a_tampered_fmu(fmu_build, tmp_path, case, kw,
                                             why):
    rec, _, _ = fmu_build
    dst = _copy(rec["fmu"], tmp_path / f"{case}.fmu", **kw)
    with pytest.raises(FB.FmuRefused, match=why):
        FB.describe(dst)


def test_a_non_archive_is_refused(tmp_path):
    p = tmp_path / "x.fmu"
    p.write_bytes(b"not a zip")
    with pytest.raises(FB.FmuRefused, match="zip"):
        FB.describe(p)


@needs_cc
def test_a_unit_changed_to_another_defined_unit_is_a_contract_difference(
        fmu_build, tmp_path):
    rec, _, _ = fmu_build
    dst = _copy(rec["fmu"], tmp_path / "u.fmu", md=lambda d: d.replace(
        b'name="T2" valueReference="10" causality="output" '
        b'variability="continuous" declaredType="Temperature"',
        b'name="T2" valueReference="10" causality="output" '
        b'variability="continuous" declaredType="Energy"'))
    diffs = FB.contract_differences(FB.describe(dst), FMI_VARIABLES)
    assert diffs == ["T2: unit 'J', declared 'K'"]


# ---- the FMU executed by fmpy --------------------------------------------

@needs_cc
def test_the_fmu_agrees_with_the_closed_form_and_the_fault_does_not(
        fmu_build):
    from scientific.checks import fmu_rc2 as F
    exe = _runtime("fmi", F.ENV_VAR)
    rec, fault, _ = fmu_build
    b = F.fmu_bundle(rec["fmu"], {"t_end_s": 3600.0}, step_s=60.0,
                     build_record=rec, exe=exe)
    assert b.provenance["fmi"]["claim_boundary"]["authority"] == \
        "NON_AUTHORITATIVE"
    assert F.run_check(b, verifier_id="test").status is Status.PASS
    bf = F.fmu_bundle(fault["fmu"], {"t_end_s": 3600.0}, step_s=60.0,
                      build_record=fault, exe=exe)
    assert F.run_check(bf, verifier_id="test").status is Status.FAIL


@needs_cc
def test_the_fmu_state_restores_exactly_and_refuses_bad_steps(fmu_build):
    from scientific.checks import fmu_rc2 as F
    exe = _runtime("fmi", F.ENV_VAR)
    rec, _, _ = fmu_build
    st = F.run_runner({"kind": "state", "fmu": rec["fmu"],
                       "start": {"Q": 10.0}, "n_sub": 2, "step": 30.0,
                       "t_split": 600.0, "t_end": 1200.0}, exe=exe)
    assert st["direct"] == st["from_memory"] == st["from_bytes"]
    assert st["corrupt_serialization_refused"]
    ref = F.run_runner({"kind": "refusals", "fmu": rec["fmu"]}, exe=exe)
    assert all(ref["refused"].values()), ref["refused"]


# ---- the FMU's serialized state, called through ctypes (AUD-158) ---------
# fmpy runs the FMU in a runtime of its own, absent here; these tests call
# the built binary's FMI 3.0 functions directly, so what the FMU itself
# restores is held without it.

_FMI_OUTPUTS = (0, 9, 10, 11, 12)  # time, T1, T2, E_in, E_out


class _Binary:
    """One instance of the built thermal_rc2 binary under the model's
    defaults, stepped at 60 s from t = 0."""

    def __init__(self, so: Path, token: bytes):
        import ctypes as C
        self.C = C
        lib = self.lib = C.CDLL(str(so))
        B, D, U32, SZ, P = (C.c_bool, C.c_double, C.c_uint32, C.c_size_t,
                            C.c_void_p)
        U8 = C.POINTER(C.c_uint8)
        for name, res, args in (
                ("fmi3InstantiateCoSimulation", P,
                 [C.c_char_p, C.c_char_p, C.c_char_p, B, B, B, B,
                  C.POINTER(U32), SZ, P, P, P]),
                ("fmi3EnterInitializationMode", C.c_int, [P, B, D, D, B, D]),
                ("fmi3ExitInitializationMode", C.c_int, [P]),
                ("fmi3DoStep", C.c_int, [P, D, D, B, C.POINTER(B),
                                          C.POINTER(B), C.POINTER(B),
                                          C.POINTER(D)]),
                ("fmi3GetFloat64", C.c_int,
                 [P, C.POINTER(U32), SZ, C.POINTER(D), SZ]),
                ("fmi3GetFMUState", C.c_int, [P, C.POINTER(P)]),
                ("fmi3SetFMUState", C.c_int, [P, P]),
                ("fmi3FreeFMUState", C.c_int, [P, C.POINTER(P)]),
                ("fmi3SerializedFMUStateSize", C.c_int,
                 [P, P, C.POINTER(SZ)]),
                ("fmi3SerializeFMUState", C.c_int, [P, P, U8, SZ]),
                ("fmi3DeserializeFMUState", C.c_int,
                 [P, U8, SZ, C.POINTER(P)]),
                ("fmi3FreeInstance", None, [P])):
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = res, args
        self.i = lib.fmi3InstantiateCoSimulation(
            b"test", token, None, False, False, False, False, None, 0, None,
            None, None)
        assert self.i
        assert lib.fmi3EnterInitializationMode(self.i, False, 0.0, 0.0,
                                               False, 0.0) == 0
        assert lib.fmi3ExitInitializationMode(self.i) == 0

    def outputs(self) -> list:
        C, n = self.C, len(_FMI_OUTPUTS)
        vr, v = (C.c_uint32 * n)(*_FMI_OUTPUTS), (C.c_double * n)()
        assert self.lib.fmi3GetFloat64(self.i, vr, n, v, n) == 0
        return list(v)

    def step(self, n: int, h: float = 60.0) -> None:
        C = self.C
        for _ in range(n):
            flags, last = [C.c_bool() for _ in range(3)], C.c_double()
            assert self.lib.fmi3DoStep(
                self.i, self.outputs()[0], h, False,
                *(C.byref(f) for f in flags), C.byref(last)) == 0

    def serialize(self) -> bytes:
        C, lib = self.C, self.lib
        state, size = C.c_void_p(), C.c_size_t()
        assert lib.fmi3GetFMUState(self.i, C.byref(state)) == 0
        assert lib.fmi3SerializedFMUStateSize(self.i, state,
                                              C.byref(size)) == 0
        buf = (C.c_uint8 * size.value)()
        assert lib.fmi3SerializeFMUState(self.i, state, buf,
                                         size.value) == 0
        lib.fmi3FreeFMUState(self.i, C.byref(state))
        return bytes(buf)

    def restore(self, blob: bytes) -> bool:
        """Deserialize the bytes and set the state; False if the FMU
        refused them."""
        C, lib = self.C, self.lib
        state = C.c_void_p()
        buf = (C.c_uint8 * len(blob)).from_buffer_copy(blob)
        if lib.fmi3DeserializeFMUState(self.i, buf, len(blob),
                                       C.byref(state)) != 0:
            return False
        assert lib.fmi3SetFMUState(self.i, state) == 0
        lib.fmi3FreeFMUState(self.i, C.byref(state))
        return True


@pytest.fixture
def fmu_binary(fmu_build):
    rec, _, out = fmu_build
    so = out / "thermal_rc2_called.so"
    if not so.exists():
        with zipfile.ZipFile(rec["fmu"]) as zf:
            so.write_bytes(
                zf.read(f"binaries/{FBUILD.PLATFORM}/thermal_rc2.so"))
    b = _Binary(so, FB.describe(rec["fmu"]).instantiation_token.encode())
    yield b
    b.lib.fmi3FreeInstance(b.i)


@needs_cc
def test_a_restored_fmu_state_runs_on_as_the_state_it_was(fmu_binary):
    """The control: a state saved at 1800 s and given back as bytes runs on
    to the outputs the instance reached directly."""
    fmu_binary.step(30)
    blob = fmu_binary.serialize()
    fmu_binary.step(30)
    direct = fmu_binary.outputs()
    assert fmu_binary.restore(blob)
    fmu_binary.step(30)
    assert fmu_binary.outputs() == direct


@needs_cc
def test_an_fmu_state_changed_in_any_byte_is_refused(fmu_binary):
    """AUD-158: the FMU checked a serialized state's magic, version, phase
    and substep count and five of its thirteen values. Of the 120 states
    with one byte changed, 108 were restored, 79 running on to other
    outputs; the runner's corruption, the first byte, was among the 12
    refused. The state now ends with a CRC-32 of its bytes."""
    fmu_binary.step(30)
    blob = fmu_binary.serialize()
    restored = [(k, flip) for flip in (0x01, 0x80, 0xFF)
                for k in range(len(blob))
                if fmu_binary.restore(blob[:k] + bytes([blob[k] ^ flip])
                                      + blob[k + 1:])]
    assert restored == []
    assert fmu_binary.restore(blob)


@needs_cc
@pytest.mark.parametrize("offset, value", [
    (16, -500.0), (32, 0.0), (48, math.nan), (64, math.inf)],
    ids=["a_negative_C1", "a_zero_G12", "a_nan_T1_0", "an_infinite_Q"])
def test_an_fmu_state_the_fmu_could_not_be_in_is_refused(fmu_binary, offset,
                                                         value):
    """AUD-158: past initialisation the parameters have passed the FMU's own
    check and cannot change, and its inputs are finite. A state with a
    negative capacity was restored and ran on to T1 = -390070 K. Sealed
    with its checksum, such a state is still refused."""
    fmu_binary.step(30)
    body = bytearray(fmu_binary.serialize()[:-4])

    def sealed(b: bytearray) -> bytes:
        return bytes(b) + struct.pack("<I", zlib.crc32(b))

    assert fmu_binary.restore(sealed(body))
    body[offset:offset + 8] = struct.pack("<d", value)
    assert not fmu_binary.restore(sealed(body))


@needs_cc
def test_a_sha_mismatch_with_the_build_record_is_refused(fmu_build):
    from scientific.checks import fmu_rc2 as F
    rec, fault, _ = fmu_build
    with pytest.raises(FB.FmuRefused, match="build recorded"):
        F.fmu_bundle(fault["fmu"], {"t_end_s": 10.0}, step_s=5.0,
                     build_record=rec, exe=sys.executable)


def test_the_fmi_runner_refuses_a_relative_fmu_path():
    """The runner works in a scratch directory of its own, so a relative
    path names nothing there. Refused by name before any runtime is asked
    (D-2026-112: the hosted acceptance job passed --work fmi_work and the
    runtime answered FileNotFoundError from inside fmpy)."""
    from scientific.checks import fmu_rc2 as F
    with pytest.raises(ValueError, match="relative"):
        F.run_runner({"kind": "describe", "fmu": "fmi_work/thermal_rc2.fmu"},
                     exe="/nonexistent/python")


# ---- MPI transports for one process (D-2026-124) --------------------------
def test_the_probe_and_the_runner_offer_mpi_the_same_transports():
    """One process needs no network: self and shared memory only, in the
    environment builder's import probe and in every check run alike. The
    builder restates the constant so it imports nothing from the repo."""
    import fenicsx_env as FE

    from scientific.checks import fenicsx_slab as FS
    assert FE.MPI_ENV == FS.MPI_ENV == {"UCX_TLS": "self,sm"}


def test_the_runner_runs_with_the_single_process_transports(monkeypatch):
    from scientific.checks import fenicsx_slab as FS
    seen: dict = {}

    def capture(argv, **kw):
        seen.update(kw["env"])
        raise RuntimeError("captured")

    monkeypatch.setattr(FS.subprocess, "run", capture)
    with pytest.raises(RuntimeError, match="captured"):
        FS.run_runner({"kind": "probe"}, exe=sys.executable)
    assert seen["UCX_TLS"] == "self,sm"


def test_the_import_probe_runs_with_the_single_process_transports(tmp_path):
    """The probe that aborted on hosted runners -- MPI_Init failing in UCX's
    network probe -- runs with the same restriction. A stand-in interpreter
    reports the environment it was given."""
    import fenicsx_env as FE
    fake = tmp_path / "python"
    fake.write_text('#!/bin/sh\necho "transports=$UCX_TLS"\n')
    fake.chmod(0o755)
    assert FE.probe_imports(fake) == "transports=self,sm"
    bad = tmp_path / "bad"
    bad.write_text('#!/bin/sh\necho "MPI_Init_thread failed" >&2\nexit 143\n')
    bad.chmod(0o755)
    with pytest.raises(FE.EnvError, match="exit 143.*MPI_Init_thread"):
        FE.probe_imports(bad)
