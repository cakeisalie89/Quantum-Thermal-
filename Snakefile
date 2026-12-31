# The governed scientific workflow of the Scientific AI Harness (Snakemake).
#
# The DEFAULT target, scientific_generic, runs the harness's own path:
#
#   harness_demo     the end-to-end demonstration, from a recorded proposal to
#                    a decided, restarted, reconstructed and packaged result,
#                    with its negative twin refused;
#   governed_model   a governed model run, checked by an independent
#                    implementation and decided by a reviewer, reused by its
#                    evidence, and a PASS the admission policy does not name
#                    refused;
#   governed_tasks   the governed artifact path: a job graph through the
#                    scheduler, policy, capability, bounded execution,
#                    evidence and a separated verifier;
#   governed_index   a second governed workflow over the real outputs of the
#                    rules below;
#   viz_vtk, viz_usd the slab model's solved field and domain as VTK and
#                    OpenUSD, round-tripped and byte-deterministic;
#   retrieval_index  the read-only retrieval index over reviewed documents;
#   tree_untouched   the tracked tree still matches its manifest.
#
# Snakemake ORDERS this; the authority store decides. Every rule writes under
# verification/ (the workspace is verification/stage10 -- a path recorded in
# capability scopes, kept as it is), never into the tracked tree.
# tests/test_workflow_generic.py holds the DAG to that. --cores 1 is the
# supported invocation.
#
#   snakemake --cores 1                    # the generic workflow
#   snakemake --cores 1 governed_model     # one governed model run
#   snakemake --cores 1 uq_sobol           # opt-in: OAT and Sobol cross-check
#   snakemake --cores 1 mdao_doe           # opt-in: OpenMDAO exploration

import hashlib, json, os, sys
from pathlib import Path

# One interpreter for every rule: sys.executable is whatever interpreter is
# running Snakemake, which is by construction the project environment.
PY = sys.executable

W10 = "verification/stage10"       # the governed workspace

def _sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def require(ok, why):
    """A rule's refusal. The rules below are their own checks, and python -O
    deletes an assert: under it, or under PYTHONOPTIMIZE, a governed run
    that did not verify reported success (AUD-173). So every rule refuses
    through this, never through assert."""
    if not ok:
        raise RuntimeError(why)

rule scientific_generic:
    # The default target. Its one input is the tree check, which names every
    # output of the workflow and so runs last: each rule enters the default
    # target at exactly one place, in tree_untouched's inputs.
    input:
        f"{W10}/tree_untouched.json",

rule harness_demo:
    # The generic end-to-end demonstration: a recorded proposal, governed
    # retrieval context, the ingress, a governed model run, its HDF5
    # representation, independent checks, the reviewer's decision, a restart
    # from a checkpoint, reconstruction and an RO-Crate -- and, where the
    # FEniCSx and FMI runtimes are given (HARNESS_FENICSX_PYTHON,
    # HARNESS_FMI_PYTHON), the FEniCSx check admitting the result and the FMU
    # leg with its negative twin, the fault FMU, which must be REJECTED.
    # The tool exits non-zero unless its judge accepts: no vacuous success.
    # Snakemake orders this; the store decides.
    output:
        report=f"{W10}/harness_demo_report.json",
        workspace=directory(f"{W10}/harness_demo"),
    shell:
        "{PY} tools/harness_demo.py run --out {output.report}"
        " ${{HARNESS_FENICSX_PYTHON:+--fenicsx-python $HARNESS_FENICSX_PYTHON}}"
        " ${{HARNESS_FMI_PYTHON:+--fmi-python $HARNESS_FMI_PYTHON}}"


# ---- representations of a solved model -------------------------------------
# The slab model run once, its temperature field exported as VTK cell data
# and its domain as an OpenUSD stage. Neither adds physics; each is read back
# by a reader that shares no code with its writer, and written twice to show
# the bytes do not move.

SLAB = {"L_m": 0.05, "k_W_m_K": 15.0, "rho_c_J_m3_K": 3.6e6,
        "q_W_m3": 2e5, "h_W_m2_K": 50.0, "T_inf_K": 300.0, "T0_K": 300.0,
        "t_end_s": 600.0}


def _slab_run():
    from scientific.model import run_model_with_artifacts
    from scientific.models.slab_transient import SlabTransientModel
    return run_model_with_artifacts(SlabTransientModel(), SLAB)


rule viz_vtk:
    output: f"{W10}/viz/vtk/slab_vtk_report.json"
    run:
        from scientific import workspace as WS
        from scientific.integrations import vtk_export as V
        bundle, arts = _slab_run()
        field = V.slab_field(arts["temperature_field"])
        prov = {"model": bundle.model_id, "bundle_digest": bundle.digest()}
        doc = V.vtr_document(field, time_s=SLAB["t_end_s"], provenance=prov)
        out = WS.guard_output_dir(f"{W10}/viz/vtk")
        first = WS.write_text_deterministic(out / "slab_T.vtr", doc)
        again = WS.write_text_deterministic(
            out / "slab_T.vtr",
            V.vtr_document(V.slab_field(_slab_run()[1]["temperature_field"]),
                           time_s=SLAB["t_end_s"], provenance=prov))
        report = V.export_report(field, doc, prov)
        report["byte_identical_on_reexport"] = first == again
        require(report["round_trip"]["problems"] == [], report["round_trip"])
        require(first == again, 'first == again')
        WS.write_json_deterministic(output[0], report)

rule viz_usd:
    output: f"{W10}/viz/usd/slab_usd_report.json"
    run:
        from scientific import workspace as WS
        from scientific.integrations import usd_export as U
        bundle, _ = _slab_run()
        outs = {o.name: (o.quantity.value, o.quantity.unit)
                for o in bundle.outputs if o.quantity is not None}
        scene = U.slab_scene(SLAB, outs)
        doc = U.usda_document(scene)
        out = WS.guard_output_dir(f"{W10}/viz/usd")
        WS.write_text_deterministic(out / "slab.usda", doc)
        validation = U.validate(doc)
        # usd-core is optional: UNAVAILABLE is reported, never recorded as a
        # pass; where it is installed the stage must open with its domain
        if validation["availability"] == "AVAILABLE":
            require(validation["problems"] == [], validation)
        WS.write_json_deterministic(output[0], U.export_report(
            scene, doc, validation,
            {"model": bundle.model_id, "bundle_digest": bundle.digest()}))

rule retrieval_index:
    output: f"{W10}/rag/rag_index.json"
    run:
        from agent_substrate import rag_index as R
        info = R.write_index(f"{W10}/rag")
        idx = R.load_index(output[0])
        require(idx.stale_files() == [], idx.stale_files())
        require(info["n_chunks"] > 0, 'info["n_chunks"] > 0')

rule tree_untouched:
    # After every rule has run, every tracked file still matches
    # final_manifest.json byte for byte.
    input:
        f"{W10}/viz/vtk/slab_vtk_report.json",
        f"{W10}/viz/usd/slab_usd_report.json",
        f"{W10}/rag/rag_index.json",
        f"{W10}/governed/governed_run.json",
        f"{W10}/governed_index/index_run.json",
        f"{W10}/governed_model/governed_model_run.json",
        f"{W10}/harness_demo_report.json",
    output: f"{W10}/tree_untouched.json"
    run:
        man = json.loads(Path("final_manifest.json").read_text())
        bad = [e["filename"] for e in man["files"]
               if not Path(e["filename"]).exists()
               or _sha(e["filename"]) != e["sha256"]]
        stored = Path("manifest_hash.txt").read_text().split(
            "sha256:")[1].split()[0].strip()
        rep = {"entries": len(man["files"]), "mismatches": len(bad),
               "mismatch_names": bad,
               "detached_hash_ok": stored == _sha("final_manifest.json"),
               "note": "no rule changed a tracked file; a file written "
                       "outside verification/ and not tracked is not looked "
                       "for"}
        Path(output[0]).write_text(json.dumps(rep, indent=1, sort_keys=True))
        require(not bad and rep["detached_hash_ok"], rep)

# ---- governed artifact production ---------------------------------
# The agent substrate's production path. It goes through agent_substrate, so
# the artifact it
# produces carries a task record, a capability grant, a bounded execution
# record, content-addressed evidence and an independent verification -- all in
# a hash-chained log that replays to the same state.
#
# It is part of the default target deliberately. A governed path nobody runs
# is not a production path, and the point of this rule is that the ordinary
# workflow exercises the control plane rather than merely being able to.
#
# authority_effect = NONE. It writes JSON artifacts into the governed
# workspace and cannot reach a result, a threshold or a tracked file.

rule governed_tasks:
    output:
        # NAMED, not positional. The report used to be written to output[1],
        # and adding a second artifact in the middle silently redirected it
        # to the artifact's path -- the rule "succeeded" and its report was
        # never written. A name cannot be shifted by an insertion.
        artifact=f"{W10}/governed/out/governed_artifact.json",
        summary=f"{W10}/governed/out/governed_summary.json",
        report=f"{W10}/governed/governed_run.json",
    run:
        import json
        from pathlib import Path

        from agent_substrate.events import EventLog
        from agent_substrate.evidence import EvidenceStore
        from agent_substrate.governed_tasks import GovernedTasks
        from agent_substrate.tasks import TaskState

        root = Path(".").resolve()
        base = root / W10 / "governed"
        base.mkdir(parents=True, exist_ok=True)

        gov = GovernedTasks(
            root=root,
            log=EventLog(base / "task_log.jsonl"),
            evidence=EvidenceStore(base / "evidence"))

        # A GRAPH, not one job. The scheduler enqueued a single job per run
        # until now, so dependency graphs and multi-job scheduling were
        # exercised only in tests -- and a scheduler feature only tests reach
        # is one nobody is relying on.
        #
        # The second step declares the first as a dependency AND requires the
        # evidence digest it produced. run_graph submits it when the first is
        # VERIFIED, whatever order this rule writes the steps in, and the
        # scheduler asks both of the log before it dispatches the job.
        graph = gov.run_graph([
            ("artifact", "stage10.emit_artifact", {
                "out_dir": f"{W10}/governed/out",
                "name": "governed_artifact.json",
                "payload": {
                    "label": "PROVENANCE_ONLY NOT_EVIDENCE",
                    "authority_effect": "NONE",
                    "produced_by": "agent_substrate governed path",
                    "does_not_mean": (
                        "a governed run proves provenance, not scientific "
                        "validity; no result is admitted from here"),
                },
            }, ()),
            ("summary", "stage10.emit_artifact", {
                "out_dir": f"{W10}/governed/out",
                "name": "governed_summary.json",
                "payload": {
                    "label": "PROVENANCE_ONLY NOT_EVIDENCE",
                    "authority_effect": "NONE",
                    "summarises": "governed_artifact.json",
                    "does_not_mean": (
                        "a summary of a governed run is still provenance"),
                },
            }, ("artifact",)),
        ])
        by_step = dict(graph)
        require(set(by_step) == {"artifact", "summary"}, (
            f"the graph did not run both steps: {sorted(by_step)}"))
        run = by_step["artifact"]
        summary = by_step["summary"]

        require(summary.state is TaskState.VERIFIED, (
            f"the dependent step ended {summary.state.value}: "
            f"{summary.reason}"))

        # The scheduler holds the job to it. The summary's job must record
        # the artifact's job as a prerequisite and the artifact's evidence as
        # required -- if it did not, the ordering above was run_graph's
        # convention and not the queue's rule as well.
        enqueues = {ev.payload["job"]["job_id"]: ev.payload["job"]
                    for ev in gov.log.read()
                    if ev.action == "scheduler.enqueue"}
        summary_job = enqueues[summary.job_id]
        require(summary_job["depends_on"] == [run.job_id], (
            "the dependent step was enqueued without naming its parent; the "
            "scheduler would have dispatched it whatever became of that"))
        require(summary_job["requires_evidence"], (
            "the dependent step required no evidence from its parent, so it "
            "would have been ready even if the parent produced nothing"))

        # The rule FAILS if the chain did not complete. A governed path that
        # reports success on an unverified run is worse than no governed path,
        # because it launders the absence of verification into a green build.
        require(run.state is TaskState.VERIFIED, (
            f"governed run ended {run.state.value}: {run.reason}"))
        require(run.artifacts, "a verified run with no artifacts proves nothing")
        require(gov.log.verify().ok, "the task log does not verify")

        # Each of these is a subsystem that is ON the path rather than beside
        # it. If any were merely available, the run would still have reached
        # VERIFIED and these assertions would not.
        from agent_substrate.scheduler import JobState

        require(run.job_state == JobState.SUCCEEDED.value, (
            f"the queue record ended {run.job_state}, not SUCCEEDED; the "
            "work did not go through the scheduler"))
        require(run.policy_identity and run.policy_digest, (
            "no policy decision was recorded for this run"))
        require(run.context_digest, "no context manifest was recorded")
        require(run.memory_id, "no note was filed for this run")

        actions_seen = {ev.action for ev in gov.log.read()}
        required = {"policy.publish", "policy.decision", "agent.register",
                    "scheduler.enqueue", "scheduler.transition",
                    "task.create", "capability.issue", "task.execution",
                    "task.evidence", "context.build", "memory.write"}
        missing = sorted(required - actions_seen)
        require(not missing, (
            f"the governed run's history is missing {missing}; a subsystem "
            "that leaves no record was not on the path"))

        # No egress grant was ever issued, and the default is no network.
        require(not [ev for ev in gov.log.read()
                     if ev.action == "network.grant"], (
            "a governed artifact run needs no network and must hold no "
            "egress grant"))

        # The note this run filed is a note. Its digest must not resolve as
        # evidence, or a remembered statement could support a transition.
        note = gov.memory.get(run.memory_id)
        require(not gov.evidence.contains(note.digest()), (
            "the run's memory entry resolves as evidence; nothing checked it"))

        # The audit is part of the production path, not a separate tool. A
        # chain with a provenance hole fails the build: the transitions were
        # all permitted, but a hole is indistinguishable from a fabrication
        # nobody noticed, and a green build must not certify one.
        from agent_substrate.audit import AuditIndex

        index = AuditIndex.from_log(gov.log)
        explanation = index.explain_task(run.task_id)
        require(explanation.complete, (
            "the governed run has provenance gaps:\n"
            + "\n".join(f"  - {g}" for g in explanation.gaps)))

        # The decision that permitted the run must JOIN to a document this
        # log published. A decision naming a policy digest nobody published
        # is an assertion that a policy allowed it, and asserting that is
        # exactly what an unauthorized run would do.
        permitting = [d for d in index.decisions(allowed=True)
                      if d.detail["policy_digest"] == run.policy_digest]
        require(permitting, (
            "no recorded policy decision matches the digest this run "
            "reports; the run claims a policy permitted it and the history "
            "does not show one"))
        decision = index.explain_decision(permitting[0].seq)
        require(decision.complete, (
            "the permitting decision does not join to a published policy:\n"
            + "\n".join(f"  - {g}" for g in decision.gaps)))
        require(not index.denials(), (
            "a governed run recorded a policy denial and still reported "
            f"success: {[d.summary for d in index.denials()]}"))

        # A SECOND reader of the same bytes, sharing no reducer with the
        # projection above. Two implementations that agree is differential
        # evidence; one implementation with a hole says nothing at all, and
        # the task projection is where a hole was actually found.
        from agent_substrate.reconstruct import compare_tasks, reconstruct_tasks

        recon = reconstruct_tasks(gov.log)
        divergences = compare_tasks(gov.projection(), recon)
        require(not divergences, (
            "the live projection and an independent replay disagree:\n"
            + "\n".join(f"  - {d}" for d in divergences)))
        require(not recon.unauthorized, recon.unauthorized)
        require(not recon.anomalies, recon.anomalies)

        # And the same for every OTHER authority subsystem. Until this
        # existed, the scheduler, policy, capability, agent, memory,
        # network, secret and context projections were compared only
        # against a fresh replay of THEMSELVES -- which shares their
        # reducer, and so cannot see a mistake the two would make together.
        from agent_substrate.reconstruct import (compare_subsystems,
                                           reconstruct_subsystems)

        subs = reconstruct_subsystems(gov.log)
        require(not subs.anomalies, (
            "the second reader found authority anomalies the projections "
            "did not:\n" + "\n".join(f"  - {a}" for a in subs.anomalies)))
        primary_state = {
            "jobs": {j.job_id: {"state": j.state.value,
                                "attempts": j.attempts}
                     for j in gov.scheduler.all_jobs().values()},
            "agents": {i.instance_id: {"kind": i.kind.value}
                       for i in gov.agents.instances()},
            "memory": {e.memory_id: {"author": e.author,
                                     "status": e.status.value}
                       for e in gov.memory.all_entries()},
        }
        sub_divergences = compare_subsystems(primary_state, subs)
        require(not sub_divergences, (
            "a subsystem projection and its independent reader disagree:\n"
            + "\n".join(f"  - {d}" for d in sub_divergences)))

        # Authority records, if this history holds any, must be whole too.
        record_gaps = [e for e in index.audit_records() if not e.complete]
        require(not record_gaps, (
            "authority records with provenance gaps:\n"
            + "\n".join(f"  - {e.subject}: {g}"
                         for e in record_gaps for g in e.gaps)))

        Path(output.report).write_text(json.dumps({
            "task_id": run.task_id,
            "state": run.state.value,
            "outcome": run.outcome,
            "result_digest": run.result_digest,
            "artifacts": run.artifacts,
            "log_head_seq": run.log_head_seq,
            "verification": run.reason,
            "job_id": run.job_id,
            "job_state": run.job_state,
            "policy": {"identity": run.policy_identity,
                       "digest": run.policy_digest},
            "context_manifest_digest": run.context_digest,
            "memory_id": run.memory_id,
            "egress_grants": 0,
            "authority_effect": "NONE",
            "does_not_mean": (
                "a VERIFIED task means a declared tool ran bounded, produced "
                "the bytes it claims, and a separated actor confirmed they "
                "are still there. That is provenance. It is not scientific "
                "validity and not a measurement."),
            "provenance": explanation.to_record(),
            "policy_decision": decision.to_record(),
            "policy_denials": 0,
            "authority_records_audited": len(index.records()),
            "independent_replay": {
                "agrees": True, "divergences": 0,
                "events_replayed": recon.events_replayed,
                "tasks_verified": list(recon.verified_ids()),
                "subsystems_agree": True,
                "subsystems_covered": sorted(
                    k for k, v in {
                        "jobs": subs.jobs, "policies": subs.policies,
                        "decisions": subs.decisions,
                        "capabilities": subs.capabilities,
                        "agents": subs.agents, "memory": subs.memory,
                        "net_grants": subs.net_grants,
                        "secret_grants": subs.secret_grants,
                        "contexts": subs.contexts}.items() if v),
            },
        }, indent=2, sort_keys=True) + "\n", encoding="utf-8")


# ---- the SECOND governed workflow ------------------------------------------
# Until this rule existed the matrix's honest description of R55 was "ONE
# workflow, of the safest available kind": a single rule, running a single
# tool, whose output was a function of a payload the rule itself had written
# into the request. Re-execution could not disagree with it, a missing file
# could not fail it, and the registry's default-deny set had one member.
#
# This is a different workflow, running a DIFFERENT tool, over the real
# outputs of the visualization, USD, RAG and governed-artifact rules. Its
# result is a function of bytes on disk, so:
#
#   * the verifier's re-execution is a real comparison rather than a constant
#     computed twice;
#   * a named file that is missing, unreadable or outside the workspace fails
#     the run, and a failed run never reaches verification;
#   * the read guard is on the path, not beside it.
#
# authority_effect = NONE, and this rule is where that is most worth saying:
# it READS the artifacts of five other rules and writes an index of what it
# found. An index is provenance. It is not a manifest, no tracked file is
# among its inputs -- the read guard refuses them -- and nothing downstream of
# it can admit a result.

rule governed_index:
    input:
        artifact=f"{W10}/governed/out/governed_artifact.json",
        summary=f"{W10}/governed/out/governed_summary.json",
        vtk=f"{W10}/viz/vtk/slab_vtk_report.json",
        usd=f"{W10}/viz/usd/slab_usd_report.json",
        rag=f"{W10}/rag/rag_index.json",
    output:
        index=f"{W10}/governed_index/out/stage10_index.json",
        report=f"{W10}/governed_index/index_run.json",
    run:
        import json
        from pathlib import Path

        from agent_substrate.events import EventLog
        from agent_substrate.evidence import EvidenceStore
        from agent_substrate.governed_tasks import (ACT_REEXECUTION,
                                                GovernedTasks)
        from agent_substrate.tasks import TaskState

        root = Path(".").resolve()
        base = root / W10 / "governed_index"
        base.mkdir(parents=True, exist_ok=True)

        # Its OWN log and evidence store. Sharing the first workflow's would
        # make "two workflows" one history with two entry points, and the
        # question this rule exists to answer is whether the governed path
        # works for a caller that is not the one it was written for.
        gov = GovernedTasks(
            root=root,
            log=EventLog(base / "task_log.jsonl"),
            evidence=EvidenceStore(base / "evidence"))

        files = sorted(str(Path(f).as_posix())
                       for f in (input.artifact, input.summary, input.vtk,
                                 input.usd, input.rag))
        run = gov.run(tool_id="stage10.digest_index", inputs={
            "out_dir": f"{W10}/governed_index/out",
            "name": "stage10_index.json",
            "files": files,
        })

        require(run.state is TaskState.VERIFIED, (
            f"the governed index run ended {run.state.value}: {run.reason}"))
        require(run.artifacts, "a verified run with no artifacts proves nothing")
        require(gov.log.verify().ok, "the index task log does not verify")

        # THE RE-EXECUTION IS THE POINT OF THIS RULE. Verification that only
        # re-derives digests from disk confirms the bytes did not move; it
        # does not confirm the tool would produce them again. Here it can,
        # because the tool is BYTE_IDENTICAL and its inputs are files.
        reexec = [ev for ev in gov.log.read() if ev.action == ACT_REEXECUTION]
        require(reexec, (
            "the verified run recorded no re-execution; verification fell "
            "back to re-deriving digests and the rule must not report that "
            "as the stronger check"))
        require(reexec[-1].payload["tool_id"] == "stage10.digest_index", 'reexec[-1].payload["tool_id"] == "stage10.digest_index"')
        require("reproduced byte-for-byte" in run.reason, run.reason)

        indexed = json.loads(Path(output.index).read_text(encoding="utf-8"))
        require(indexed["n_files"] == len(files), (
            f"the index covers {indexed['n_files']} of {len(files)} declared "
            "files; a partial index that reports success is the vacuous "
            "shape this repository has shipped once already"))
        require(indexed["authority_effect"] == "NONE", 'indexed["authority_effect"] == "NONE"')

        # No tracked file is reachable from here, and that is checked
        # rather than asserted in prose: every indexed path is inside the
        # governed workspace, which is where the read guard confines it.
        for entry in indexed["files"]:
            require(entry["path"].startswith(W10 + "/"), (
                f"the index names {entry['path']}, which is outside the "
                "governed workspace; the substrate does not mediate "
                "tracked files and an index entry naming one would say "
                "it did"))

        # The provenance of THIS workflow, audited by the same index the
        # first one uses. A second caller with a provenance hole is a second
        # caller nobody checked.
        from agent_substrate.audit import AuditIndex

        idx = AuditIndex.from_log(gov.log)
        explanation = idx.explain_task(run.task_id)
        require(explanation.complete, (
            "the governed index run has provenance gaps:\n"
            + "\n".join(f"  - {g}" for g in explanation.gaps)))
        require(not idx.denials(), (
            "a governed run recorded a policy denial and still reported "
            f"success: {[d.summary for d in idx.denials()]}"))

        from agent_substrate.reconstruct import compare_tasks, reconstruct_tasks

        recon = reconstruct_tasks(gov.log)
        divergences = compare_tasks(gov.projection(), recon)
        require(not divergences, (
            "the live projection and an independent replay disagree:\n"
            + "\n".join(f"  - {d}" for d in divergences)))
        require(not recon.unauthorized, recon.unauthorized)
        require(not recon.anomalies, recon.anomalies)

        Path(output.report).write_text(json.dumps({
            "task_id": run.task_id,
            "state": run.state.value,
            "tool_id": "stage10.digest_index",
            "outcome": run.outcome,
            "result_digest": run.result_digest,
            "artifacts": run.artifacts,
            "log_head_seq": run.log_head_seq,
            "verification": run.reason,
            "job_id": run.job_id,
            "job_state": run.job_state,
            "reexecution_records": len(reexec),
            "indexed_files": indexed["n_files"],
            "workflow": "second governed workflow; independent log and "
                        "evidence store from governed_tasks",
            "authority_effect": "NONE",
            "does_not_mean": (
                "an index of governed artifacts records which bytes were "
                "present when a governed run read them. It is provenance, "
                "not scientific validity; no tracked file is indexed and no "
                "result is admitted"),
            "provenance": explanation.to_record(),
            "independent_replay": {
                "agrees": True, "divergences": 0,
                "events_replayed": recon.events_replayed,
                "tasks_verified": list(recon.verified_ids()),
            },
        }, indent=2, sort_keys=True) + "\n", encoding="utf-8")



# ---- the governed SCIENTIFIC-MODEL path ------------------------------------
# The production caller of agent_substrate.governed_model: the transient slab
# at declared inputs, run as a governed task, checked by an independent
# implementation (a method-of-lines solve) as a second governed task by a
# different executor, and decided by a reviewer through the authority store
# -- which enforces the content rule on the edge itself. Then the SAME
# proposal again: it must reuse the verified result (no second model run),
# and a proposal with other parameters must not. Then a second model by the
# same line (Langmuir capture, RK4 check), VERIFIED; and the slab's
# exact-series check, which PASSES and is still not admission, because the
# policy admits independent implementations and the series is an analytic
# reference.
#
# A VERIFIED scientific_result is a checked simulation result. It is not a
# measurement, not experimental validation and not PROMOTED.

rule governed_model:
    output:
        report=f"{W10}/governed_model/governed_model_run.json",
    run:
        import json
        import shutil
        from pathlib import Path

        from agent_substrate.authority import State
        from agent_substrate.events import EventLog
        from agent_substrate.evidence import EvidenceStore
        from agent_substrate.governed_model import (TOOL_RUN_SLAB,
                                                    GovernedModelRuns)
        from agent_substrate.tasks import TaskState

        root = Path(".").resolve()
        base = root / W10 / "governed_model"
        # One history per invocation. A history left by an earlier
        # invocation would let the first proposal reuse, and the rule would
        # no longer show both halves.
        if base.exists():
            shutil.rmtree(base)
        base.mkdir(parents=True)
        log = EventLog(base / "task_log.jsonl")
        g = GovernedModelRuns(root=root, log=log,
                              evidence=EvidenceStore(base / "evidence"))
        model = {"model_id": "thermal.slab_transient",
                 "model_version": "1.0.0"}
        params = {"L_m": 0.05, "k_W_m_K": 15.0, "rho_c_J_m3_K": 3.6e6,
                  "q_W_m3": 2e5, "h_W_m2_K": 50.0, "T_inf_K": 300.0,
                  "T0_K": 300.0, "t_end_s": 600.0}

        def model_runs():
            report, events = log.read_verified()
            require(report.ok, "the model task log does not verify")
            return sum(1 for e in events if e.action == "task.create"
                       and e.payload.get("tool_id") == TOOL_RUN_SLAB)

        first = g.propose(**model, parameters=params,
                          out_dir=f"{W10}/governed_model/first")
        require(first.reused_from == "", (
            "a fresh history had something to reuse"))
        require(first.governed.state is TaskState.VERIFIED, 'first.governed.state is TaskState.VERIFIED')
        check = g.check(first, check_id="thermal.slab_method_of_lines",
                        out_dir=f"{W10}/governed_model/check")
        decided = g.decide(first, check)
        require(decided.state is State.VERIFIED, (
            f"the result was {decided.state.value}: "
            f"{decided.evidence.get('rejection_reason')}"))
        require(first.record_id not in g.authority.canonical(), (
            "nothing on this path promotes; VERIFIED is not canonical"))
        runs = model_runs()

        again = g.propose(**model, parameters=params,
                          out_dir=f"{W10}/governed_model/again")
        require(again.reused_from == first.record_id, (
            "an identical proposal did not reuse the verified result"))
        require(model_runs() == runs, "reuse ran the model anyway")

        other = g.propose(**model, parameters={**params, "n_cells": 40,
                                               "n_steps": 120},
                          out_dir=f"{W10}/governed_model/other")
        require(other.reused_from == "", (
            "a proposal with other parameters reused a result"))
        require(model_runs() == runs + 1, 'model_runs() == runs + 1')

        # The SECOND model, by the same line: Langmuir surface capture,
        # checked by an RK4 integration of its pressure form.
        model2 = {"model_id": "surface.langmuir_capture",
                  "model_version": "1.0.0"}
        params2 = {"pressure_Pa": 1e-4, "T_gas_K": 300.0, "mass_amu": 17.035,
                   "sticking": 0.55, "capacity_per_m2": 1e19,
                   "window_s": 1.0, "n_windows": 3}
        second = g.propose(**model2, parameters=params2,
                           out_dir=f"{W10}/governed_model/second")
        check2 = g.check(second,
                         check_id="surface_adsorption.rk4_pressure_form",
                         out_dir=f"{W10}/governed_model/check2")
        decided2 = g.decide(second, check2)
        require(decided2.state is State.VERIFIED, (
            f"the second result was {decided2.state.value}: "
            f"{decided2.evidence.get('rejection_reason')}"))

        # A PASS the policy does not name: the slab's exact-series check is
        # an ANALYTIC_REFERENCE, and scientific_result.admission/2 admits an
        # INDEPENDENT_IMPLEMENTATION. The rule shows the refusal rather than
        # widening the policy.
        third = g.propose(**model, parameters={**params, "n_cells": 48},
                          out_dir=f"{W10}/governed_model/third")
        check3 = g.check(third, check_id="thermal.slab_series",
                         out_dir=f"{W10}/governed_model/check3")
        require(json.loads(g.evidence.get(check3.report_sha256))[
            "status"] == "PASS", 'json.loads(g.evidence.get(check3.report_sha256))[ "status"] == "PASS"')
        decided3 = g.decide(third, check3)
        require(decided3.state is State.REJECTED, decided3.state.value)

        require(log.verify().ok, "the model task log does not verify")
        from agent_substrate.audit import AuditIndex
        from agent_substrate.reconstruct import compare_tasks, reconstruct_tasks

        index = AuditIndex.from_log(log)
        record_gaps = [e for e in index.audit_records() if not e.complete]
        require(not record_gaps, (
            "authority records with provenance gaps:\n"
            + "\n".join(f"  - {e.subject}: {gap}"
                         for e in record_gaps for gap in e.gaps)))
        require(not index.denials(), [d.summary for d in index.denials()])
        recon = reconstruct_tasks(log)
        divergences = compare_tasks(g.gov.projection(), recon)
        require(not divergences, divergences)
        require(not recon.unauthorized and not recon.anomalies, 'not recon.unauthorized and not recon.anomalies')
        # The authority records too, by the second reader WITH the evidence:
        # it re-decides each scientific admission in its own code, and must
        # admit both results and agree with the store field by field.
        from agent_substrate.reconstruct import compare, reconstruct
        authority = reconstruct(log, evidence=g.evidence)
        require(not authority.unauthorized and not authority.anomalies, (
            authority.unauthorized + authority.anomalies))
        require(not authority.unverifiable, authority.unverifiable)
        require(compare(g.authority, authority) == (), 'compare(g.authority, authority) == ()')
        for rid in (first.record_id, second.record_id):
            require(authority.records[rid]["admission"] == "ADMITTED", rid)
            require(g.authority.get(rid).admission == "ADMITTED", rid)
        require(g.authority.get(third.record_id).state is State.REJECTED, 'g.authority.get(third.record_id).state is State.REJECTED')

        bundle = json.loads(g.evidence.get(first.bundle_sha256))
        verification = json.loads(g.evidence.get(check.report_sha256))
        Path(output.report).write_text(json.dumps({
            "model": model,
            "parameters": params,
            "record_id": first.record_id,
            "record_state": decided.state.value,
            "bundle_sha256": first.bundle_sha256,
            "bundle_digest": first.bundle_digest,
            "run_identity": decided.evidence["run_identity"],
            "invariants": {i["invariant_id"]: i["holds"]
                           for i in bundle["invariants"]},
            "independent_check": {
                "check_id": verification["check_id"],
                "status": verification["status"],
                "independence": verification["independence"],
                "report_sha256": check.report_sha256},
            "reuse": {"identical_proposal_reused": again.reused_from,
                      "other_parameters_recomputed": other.record_id,
                      "model_runs": model_runs()},
            "second_model": {
                "model": model2, "parameters": params2,
                "record_id": second.record_id,
                "record_state": decided2.state.value,
                "bundle_digest": second.bundle_digest,
                "independent_check": json.loads(
                    g.evidence.get(check2.report_sha256))["check_id"]},
            "observation_kind": bundle["observation_kind"],
            "promoted": False,
            "authority_effect": "NONE",
            "does_not_mean": (
                "a VERIFIED scientific_result is a simulation result whose "
                "bundle holds its invariants and which an independent "
                "implementation agreed with within a borrowed criterion. It "
                "is a simulation at assumed inputs: not a measurement, not "
                "experimental validation, and not promoted"),
        }, indent=2, sort_keys=True) + "\n", encoding="utf-8")



# ---- opt-in explorations (not part of the default target) -----------------
# Each evaluation is a model run: run them deliberately.

rule uq_sobol:
    output: f"{W10}/uq/sensitivity_cross_check.json"
    run:
        from scientific import workspace as WS
        from scientific import sensitivity as S
        from scientific.models.slab_transient import SlabTransientModel
        # The response is evaluated around the full base point; the
        # cross-check varies three parameters about their base values.
        base = {k: SLAB[k] for k in ("k_W_m_K", "h_W_m2_K", "q_W_m3")}
        resp = S.model_response(SlabTransientModel(), "T_at_0",
                                {**SLAB, "n_cells": 40, "n_steps": 120})
        rep = S.cross_check(resp, base, n_base=16)
        require(rep["authority"] == "NON_AUTHORITATIVE", 'rep["authority"] == "NON_AUTHORITATIVE"')
        WS.guard_output_dir(f"{W10}/uq")
        WS.write_json_deterministic(output[0], rep)

rule mdao_doe:
    output: f"{W10}/mdao/openmdao_doe.json"
    run:
        from scientific import workspace as WS
        from scientific.integrations import openmdao_doe as D
        from scientific.models.slab_transient import SlabTransientModel
        rep = D.run_doe(SlabTransientModel(),
                        {**SLAB, "n_cells": 40, "n_steps": 120},
                        {"k_W_m_K": (5.0, 50.0), "h_W_m2_K": (10.0, 200.0)},
                        ("T_at_0", "T_at_L"), n_samples=8)
        require(rep["label"] == "EXPLORATION_ONLY NOT_A_RECOMMENDATION", 'rep["label"] == "EXPLORATION_ONLY NOT_A_RECOMMENDATION"')
        if rep["availability"] == "AVAILABLE":
            require(rep["cross_check"]["verdict"] == "BITWISE_IDENTITY", rep)
        WS.guard_output_dir(f"{W10}/mdao")
        WS.write_json_deterministic(output[0], rep)
