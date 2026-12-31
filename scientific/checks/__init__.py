"""Independent checks: code that verifies a ResultBundle without calling
the implementation that produced it."""
from __future__ import annotations

import math

from ..quantity import Quantity


class NoAnswer(RuntimeError):
    """A check's own method reached no answer, and why."""


def own_answer(compute, parameters: dict, names) -> tuple:
    """``(what compute gives of parameters, "")``; or ``(None, why)``, of
    parameters a check has no answer to: one of ``names`` that is not there,
    or is no number, or is one that no float holds, and any that take its own
    arithmetic past what a float holds.

    A producer's model refuses such a parameter before it runs. A bundle read
    back carries what whoever wrote it put there, and each check raised on
    it, in a process of its own: it left no result at all, where it had one
    to give, NOT_RUN (AUD-040)."""
    def held(v) -> bool:
        try:
            return isinstance(v, (int, float)) and not isinstance(v, bool) \
                and math.isfinite(v)
        except OverflowError:             # an integer past the last float
            return False
    bad = [n for n in names if not held(parameters.get(n))]
    if bad:
        return None, (f"the bundle's {', '.join(bad)} is no number that a "
                      "float holds; nothing to compute from")
    try:
        got = compute(parameters)
    except (ArithmeticError, ValueError, NoAnswer) as exc:
        return None, ("this check has no answer at the bundle's parameters: "
                      f"{type(exc).__name__}: {exc}")
    parts = [got]
    for v in parts:                       # it grows while it is walked
        if isinstance(v, (tuple, list)):
            parts.extend(v)
        elif isinstance(v, float) and not math.isfinite(v):
            return None, ("this check's own answer at the bundle's "
                          "parameters is no finite number")
    return got, ""


def quantity(output):
    """The Quantity of an output a check has decided is usable, or a
    refusal: a value is never read from a FAILED or UNDEFINED output."""
    q = output.quantity
    if q is None:
        raise ValueError(f"output {output.name} carries no value "
                         f"({output.status.value}); nothing to check")
    return q


def agreement(output, value, error, *, resolution_class,
              basis: str) -> tuple:
    """``(output name, Quantity)``: the check's own value for ``output``
    and the error it states for that value, in the output's unit -- one
    entry of a verification result's agreement (AUD-025). The error is the
    one the check's criterion credits it with, so a reader bounding the
    producer's value by ``|v_producer - v_check| + r_check`` uses no more
    precision than the check claimed."""
    return (output.name, Quantity(float(value), quantity(output).unit,
                                  resolution=float(error),
                                  resolution_class=resolution_class,
                                  resolution_basis=basis))


def resolution(q) -> float:
    """A quantity's stated resolution, or a refusal: a check cannot hold a
    value to a bound nobody stated."""
    if q.resolution is None:
        raise ValueError("a quantity with no stated resolution cannot be "
                         "held to one")
    return float(q.resolution)
