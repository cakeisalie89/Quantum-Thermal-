"""Independent check of the slab: the closed-form eigenfunction series.

The producer (``scientific.models.slab_transient``) integrates the slab by
cell-centred finite volume with Crank-Nicolson. This check shares none of
that: it sums the exact solution. With xi = x / L, Bi = h L / k and
Fo = k t / (rho c L^2),

    T  = T_inf + (T0 - T_inf) G + (q L^2 / k) H
    G  = sum_n a_n exp(-z_n^2 Fo) cos(z_n xi)
    H  = 1 / Bi + (1 - xi^2) / 2
         - sum_n (a_n / z_n^2) exp(-z_n^2 Fo) cos(z_n xi)
    z_n tan z_n = Bi        (one root in ((n - 1) pi, (n - 1/2) pi))
    a_n = (-1)^(n-1) 2 Bi sqrt(Bi^2 + z_n^2) / (z_n (Bi^2 + Bi + z_n^2))

The roots are found by bisection; the coefficients are the projections of
the initial state, integrated in closed form.

HOW MANY TERMS. |a_n| < 2 / z_n and z_(n+1) > n pi. After N terms with
(N pi)^2 Fo >= ln(1 / eps), what is left of either sum is less than
(2 / (N pi)) eps / (1 - exp(-2 N pi^2 Fo)) < eps. The shorter the time, the
more terms that is: 60 at Fo = 1e-3, 19,000 at 1e-8. Where it is more than
MAX_TERMS this check has no answer, and says so: NOT_RUN, never a pass and
never a value.

ITS OWN ERROR is a bound, added up with the terms: of each, what the
rounding of its root, coefficient, decay and cosine can come to, with eps
for what is left out, and of the steady part, which can be far larger than
the temperature it is part of (a small Bi with a large q). ``series``
returns it beside each temperature, and the agreement states it.

(Until AUD-395 the coefficients were 64-point quadratures and the sum ended
after 400 terms, whatever the time, and the error was stated as 64 eps |T|:
below Fo of about 1e-3 it was wrong, by up to the whole difference between
T0 and T_inf.)

THE CRITERION. The producer states, per output, a Richardson estimate r of
its own discretization error (second order, fine against half resolution).
Roache's Grid Convergence Index for a two-level study multiplies such an
estimate by a factor of safety Fs = 3 (Roache 1998, "Verification and
Validation in Computational Science and Engineering", ch. 5); a disagreement
larger than GCI = 3 r means the producer is wrong by more than its own method
can explain. The series' own error is added; nothing else.

WHAT IT ESTABLISHES, AND WHAT IT DOES NOT. That the finite-volume solver
solves the stated slab equations to the accuracy it claims. It shares the
equations themselves and their boundary conditions with the producer, and
says so: a wrong model of the physics is invisible to it. It is not a
comparison with measurement.
"""
from __future__ import annotations

from typing import Any

import math
import sys

from ..identity import implementation_digest
from ..quantity import Quantity, ResolutionClass as RC
from ..result import OutputStatus, ResultBundle
from ..verification import (
    CheckType, Establishes, Independence, Status, VerificationResult,
)
from . import NoAnswer, agreement, own_answer, quantity, resolution

CHECK_ID = "thermal.slab_series"
#: the model this check was written for -- stated, not imported, so this
#: check's code identity covers none of the producer's code
MODEL_ID = "thermal.slab_transient"
MODEL_VERSION = "1.0.0"
IMPLEMENTATION_MODULES = ("scientific.checks.slab_series",)
SAMPLE_FRACTIONS = (0.0, 0.25, 0.5, 0.75, 1.0)
SAMPLE_NAMES = ("T_at_0", "T_at_quarter", "T_at_half", "T_at_three_quarter",
                "T_at_L")
PARAMETERS = ("L_m", "k_W_m_K", "rho_c_J_m3_K", "q_W_m3", "h_W_m2_K",
              "T_inf_K", "T0_K", "t_end_s")
GCI_SAFETY = 3.0
#: a sum of this many terms takes about half a second
MAX_TERMS = 20_000
_EPS = sys.float_info.epsilon

SHARED = ("the slab equations: rho c T_t = k T_xx + q, insulated at x = 0, "
          "convective at x = L",)
LIMITS = ("agreement of two solutions of one model, not of the model with "
          "measurement",
          "a wrong model of the physics is invisible to this check")


def check_digest() -> str:
    return implementation_digest(IMPLEMENTATION_MODULES)


def _root(n: int, bi: float) -> float:
    """The n-th root of z tan z = Bi, by bisection to the last representable
    digit: slow, unconditional, and a different root-finder from anything
    the producer uses. (-1)^(n-1) (z sin z - Bi cos z) rises from -Bi to z
    over its bracket, so the sign alone says on which side the root is."""
    sign = -1.0 if n % 2 == 0 else 1.0
    a, b = (n - 1) * math.pi, (n - 0.5) * math.pi
    for _ in range(200):
        m = 0.5 * (a + b)
        if m in (a, b):
            break
        if sign * (m * math.sin(m) - bi * math.cos(m)) < 0.0:
            a = m
        else:
            b = m
    return 0.5 * (a + b)


def terms_for(fo: float) -> int:
    """How many terms leave less than eps of either sum at ``fo``."""
    return max(1, math.ceil(math.sqrt(-math.log(_EPS) / fo) / math.pi))


def series(p: dict, x_positions) -> list:
    """``(T, error)`` at each position after ``t_end_s``: the sum, and the
    bound this check states on its own error in it."""
    L, k, rc = p["L_m"], p["k_W_m_K"], p["rho_c_J_m3_K"]
    q, h, Tinf = p["q_W_m3"], p["h_W_m2_K"], p["T_inf_K"]
    apart = p["T0_K"] - Tinf
    bi = h * L / k
    fo = k * p["t_end_s"] / (rc * L * L)
    count = terms_for(fo)
    if count > MAX_TERMS:
        raise NoAnswer(f"at Fo = {fo:.3g} the series needs {count} terms, "
                       f"more than {MAX_TERMS}")
    heat = q * L * L / k
    xi = [x / L for x in x_positions]
    G: list = [[] for _ in xi]
    H: list = [[] for _ in xi]
    g_err = h_err = _EPS                      # what is left out of each sum
    for n in range(1, count + 1):
        z = _root(n, bi)
        y = z * z * fo
        rho = math.hypot(bi, z)
        a = 2.0 * (bi / rho) * (rho * rho / (rho * rho + bi)) / z \
            * math.exp(-y)
        # a root to 4 eps of itself; the coefficient, the decay, the cosine
        # and their products to what that and their own roundings make
        off = _EPS * a * (25.0 + 11.0 * y + 6.0 * z)
        g_err += off
        h_err += off / (z * z)
        if n % 2 == 0:
            a = -a
        for i, f in enumerate(xi):
            c = a * math.cos(z * f)
            G[i].append(c)
            H[i].append(c / (z * z))
    out = []
    for i, f in enumerate(xi):
        steady = q * L / h + heat * (1.0 - f * f) / 2.0
        T = math.fsum((Tinf, apart * math.fsum(G[i]), steady,
                       -heat * math.fsum(H[i])))
        out.append((T, 4.0 * _EPS * (abs(T) + Tinf + abs(apart) + steady)
                    + abs(apart) * g_err + heat * h_err))
    return out


def series_temperature(p: dict, x_positions) -> list:
    """The temperatures alone."""
    return [T for T, _ in series(p, x_positions)]


def run_check(bundle: ResultBundle, *, verifier_id: str) -> VerificationResult:
    if (bundle.model_id, bundle.model_version) != (MODEL_ID, MODEL_VERSION):
        raise ValueError(f"this check is for {MODEL_ID}@{MODEL_VERSION}, "
                         f"not {bundle.model_id}@{bundle.model_version}")
    common: dict[str, Any] = dict(
        check_id=CHECK_ID, check_type=CheckType.ANALYTIC_REFERENCE,
        subject_digest=bundle.digest(),
        subject_model=f"{bundle.model_id}@{bundle.model_version}",
        criterion=f"max over the five sample points of |T_producer - "
                  f"T_series| / (GCI + r_series) <= 1, GCI = "
                  f"{GCI_SAFETY:g} x the producer's stated Richardson "
                  "estimate, r_series the bound the series states on its "
                  "own error",
        criterion_derivation="Roache's two-level Grid Convergence Index "
                             "(factor of safety 3) on the producer's own "
                             "second-order estimate; the series is exact "
                             "but for its rounding and the terms it leaves "
                             "out, and bounds both",
        verifier_id=verifier_id,
        verifier_implementation_digest=check_digest(),
        producer_implementation_digest=bundle.implementation_digest,
        independence=Independence.DIFFERENT_IMPLEMENTATION,
        establishes=Establishes.INDEPENDENT_NUMERICAL_AGREEMENT,
        shared_components=SHARED, limitations=LIMITS)
    outs = [bundle.output(n) for n in SAMPLE_NAMES]
    if any(o.status is not OutputStatus.OK for o in outs) or any(
            quantity(o).resolution_class is not RC.DISCRETIZATION_ESTIMATE
            for o in outs):
        return VerificationResult(
            **{**common, "limitations": LIMITS + (
                "the producer's sample outputs are not OK or state no "
                "discretization estimate; nothing to compare",)},
            status=Status.NOT_RUN, measured=None, threshold=None)
    own, why = own_answer(
        lambda p: series(p, [f * p["L_m"] for f in SAMPLE_FRACTIONS]),
        bundle.parameters, PARAMETERS)
    if why:
        return VerificationResult(
            **{**common, "limitations": LIMITS + (why,)},
            status=Status.NOT_RUN, measured=None, threshold=None)
    ratio = 0.0
    agree = []
    for o, (T, r_series) in zip(outs, own):
        q = quantity(o)
        ratio = max(ratio, abs(q.value - T)
                    / (GCI_SAFETY * resolution(q) + r_series))
        agree.append(agreement(
            o, T, r_series, resolution_class=RC.ACCUMULATED_BOUND,
            basis="the eigenfunction series: a bound on the rounding of the "
                  "terms summed and on the terms left out"))
    status = Status.PASS if ratio <= 1.0 else Status.FAIL
    return VerificationResult(
        **common, status=status, agreement=tuple(agree),
        measured=Quantity(ratio if math.isfinite(ratio) else 1e300, "1",
                          resolution=1e-6,
                          resolution_class=RC.SINGLE_EVALUATION,
                          resolution_basis="a ratio of two stated values",
                          reporting_digits=6),
        threshold=Quantity(1.0, "1", exact=True))
