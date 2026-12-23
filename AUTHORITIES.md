# Authorities -- single sources of truth

`authorities.json` is the machine-readable registry: every governed concept of
the harness, the one executable authority for it, what that authority means
and does not mean, and the tests that hold it. Code is the authority;
documentation mirrors it and never overrides it. A concept with two sources
is a conflict to resolve, not a choice (`authorities.json ->
competing_sources_record`, empty today).

| Concept | Authority | What it answers |
|---|---|---|
| event history | `agent_substrate/events.py` | what happened, in order, tamper-evident: every other state below is a projection of it |
| authority fsm | `agent_substrate/authority.py` | which claims are PROPOSED, VERIFIED, PROMOTED or withdrawn, and who moved them |
| scientific admission | `agent_substrate/result_rules.py` | that a scientific_result's evidence -- a PASS from an independent implementation about this exact bundle, captured by governed tasks -- supports VERIFIED or PROMOTED |
| task fsm | `agent_substrate/tasks.py` | whether a governed tool run was executed under lease and verified by an actor other than its executor |
| scheduler fsm | `agent_substrate/scheduler.py` | which work is ready, running, finished or failed, across process deaths |
| memory fsm | `agent_substrate/memory.py` | what an agent was told and still holds |
| evidence store | `agent_substrate/evidence.py` | the exact bytes a cited digest names (artifact integrity) |
| model registry | `scientific/registry.py` | which models exist, at which version, with which declared inputs |
| scientific result schema | `scientific/result.py` | what a model run produced, with its invariants, provenance and run identity |
| verification schema | `scientific/verification.py` | what a bounded check established, and how independent it was |
| observation schema | `scientific/observation.py` | what kind of thing a value is -- raw, processed, synthetic, simulated, derived, calibrated -- and what it may be derived from |
| run identity | `scientific/run_identity.py` | what counts as 'the same run' for reuse: a RESOLVED backend, identical in every recorded part (D-2026-94) |
| claims boundary | `CLAIMS_BOUNDARY.md (prose) + docs/claims_boundary.json + tools/claims_enforcement.py` | which kinds of result may never be presented as which others |
| release trust policy | `docs/supply_chain_ci_policy.json + tools/supply_chain.py` | who built which bytes in CI, and that they are the bytes signed |
| provenance records | `final_manifest.json (every git-tracked file except the two detached ones, per-file SHA-256) + manifest_hash.txt (detached SHA-256 of the manifest); generator generate_manifest.py (reads the git index). The file count is not restated here: it is whatever the git index holds, and generate_manifest.py --check is the authority on membership.` | these bytes were present at this SHA-256 |
| scientific stack adoption | `STACK.md (narrative) + stack.json (machine-readable, schema 2.0.0, validated by tools/stack_registry.py)` | additive and workspace-only: no scientific model imports an integration, every governed tool refuses to write outside verification/, authority_effect=NONE, and the tree_untouched rule re-verifies final_manifest.json after the workflow runs |
| agent authority substrate | `agent_substrate/authority.py` | Enforcement is verified by mutation testing rather than by coverage: each check a mutation specification names is deleted in turn and the suite must fail, and not every check is named (tests/test_mutation_reach.py finds the refusals in agent_substrate/ that none reaches). tools/mutation_matrix.py exits non-zero on a survivor, on an anchor that no longer matches its source, on a source not restored byte-identically, on collateral damage to a tracked file, or on a post-run baseline that no longer passes; it refuses to start against a red baseline OR a non-deterministic one. The harness is itself mutated by tools/mutations/mutation_harness.json, after a defect was found in it: it could run a mutation against the PREVIOUS mutation's cached bytecode whenever both changed the file by the same number of bytes within one mtime second, which reported kills for mutations nothing had tested. A second harness defect was found the same way: its collateral-damage restore is 'git checkout HEAD --', which cannot tell a suite-damaged file from an uncommitted edit, and it destroyed real work twice in one session; the restore still happens and the discarded bytes are now kept under .mutation-quarantine/. A surviving mutation means a check is unprotected, not that it is redundant. Mutation testing asks whether a check that EXISTS is load-bearing; it cannot ask whether one is MISSING, because there is nothing to delete. Two techniques cover that: Hypothesis state machines over the authority, task and job machines, and a hostile-agent campaign against the governed path. Each found defects the other could not -- the campaign found the task replay re-authorizing a forged record against the starting state the record itself declared, which let one appended line move a task out of the sealed VERIFIED state. Narrative form: AGENT_SUBSTRATE.md; per-requirement status: docs/completion_matrix.json. |
| repository content | `tools/repo_content_audit.py + docs/repo_content_audit.json` | that no tracked file carries the retired hardware programme -- its paths, imports, gate dependencies or vocabulary -- and that every baseline file is classified with its disposition applied |
