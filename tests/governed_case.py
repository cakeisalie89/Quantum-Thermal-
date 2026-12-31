"""The generic case the governed-path tests run: the transient slab, checked
by a method-of-lines solve. FIXTURES, NOT DATA.

One definition, so every suite that drives a scientific result from proposal
to authority drives the same model the same way, and a change of case is one
edit. The check is an INDEPENDENT_IMPLEMENTATION -- a different grid,
boundary closure, time integrator and linear solver -- the check type the
admission policies (``scientific_result.admission/1`` and ``/2``) admit, and
it needs no runtime beyond this repository's. The run writes a temperature-field
artefact, which the artefact-resolution rules need something to resolve.
The physical parameters are declared (the slab has no defaults for them);
the resolution is left to the model's defaults (80 cells, 240 steps), so a
validated parameter set differs from the one proposed -- which the
run-identity tests rely on.
"""
from __future__ import annotations

MODEL = {"model_id": "thermal.slab_transient", "model_version": "1.0.0"}
CHECK = "thermal.slab_method_of_lines"
#: A 5 cm steel-like slab heated for ten minutes.
PARAMS = {"L_m": 0.05, "k_W_m_K": 15.0, "rho_c_J_m3_K": 3.6e6,
          "q_W_m3": 2e5, "h_W_m2_K": 50.0, "T_inf_K": 300.0,
          "T0_K": 300.0, "t_end_s": 600.0}
#: A second, different run of the same model: a coarser grid.
OTHER = {**PARAMS, "n_cells": 40, "n_steps": 120}
#: Parameters the model refuses: a grid on which its estimate does not hold
#: (D-2026-131).
INVALID = {**PARAMS, "n_cells": 12}
RUN_TOOL = "model.thermal.slab_transient.run"


def captured_late(open_log, path, task_id: str, late=lambda rel: True,
                  at_head: bool = False) -> int:
    """The history at ``path``, appended anew, with the runner's capture of
    what ``task_id`` left written once the task has its verdict, or
    ``at_head`` once all is done, for the files that ``late`` names. The
    record made while the task ran keeps its place and the rest of them: a
    grant names its own position, and nothing before the late record moves.
    ``open_log`` is the substrate's EventLog, which this file does not import.
    Returns how many files were late."""
    events = open_log(path).read()
    path.unlink()
    log, kept = open_log(path), []

    def again(ev, **over):
        log.append(actor=ev.actor, action=ev.action, target=ev.target,
                   payload={**ev.payload, **over}, wall_time=ev.wall_time)
    for ev in events:
        of = ev.payload.get("task_id") == task_id
        if of and ev.action == "task.evidence":
            files = ev.payload["artifacts"]
            kept.append((ev, {r: s for r, s in files.items() if late(r)}))
            again(ev, artifacts={r: s for r, s in files.items()
                                 if not late(r)})
            continue
        again(ev)
        if ev is events[-1] if at_head else (
                of and ev.action == "task.transition"
                and ev.payload["dst"] == "VERIFIED"):
            for held, files in kept:
                if files:
                    again(held, artifacts=files)
    return sum(len(files) for _, files in kept)
