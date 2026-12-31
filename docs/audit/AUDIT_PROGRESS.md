# PR #17 adversarial audit: progress record

This is the audit's working record. It says what was examined, at which
commit, by which commands, and what is left. Three files hold the state,
and this one points at them:

- `docs/audit/pr17_audit_ledger.json`: one entry per changed file. Each
  entry's disposition is bound to the blob it was made against
  (`tools/audit_ledger.py`).
- `docs/audit/findings.json`: the findings register.
- this file: the sessions, commands and next actions.

A file is reviewed only if the ledger says so and names its blob. This
record's prose never stands in for the ledger.

## Session 1 (2026-10-27)

**Baseline audit head.** `b0058f62503edaaccef26d8ed6a25df4602bf039`.

**Merge base.** `096fb90fff089a62e4b20513de729a3e45a69f35`, which is
`origin/main`. `main` has not moved, and nothing is in `main` that is not
in the head.

### Phase 0: repository state

**How the clone was found.** It was shallow, and the local PR branch
pointed at `main` (096fb90). It was unshallowed with
`git fetch --unshallow origin`, and the local branch was set to
`origin/claude/scientific-python-stack-7rsq3m` (b0058f6). The local branch
had no commits of its own, so nothing was lost.

**The change set, from git and from the GitHub API independently.**

- `git -c diff.renameLimit=0 diff -M --name-status 096fb90 b0058f6` gives
  989 files: 573 added, 384 deleted, 32 modified.
- With rename and copy detection, and no limit, there are no renames. The
  `qta_agent` package was created and renamed to `agent_substrate` inside
  the PR, so against `main` both are additions. The deletions are `main`'s
  retired hardware tree.
- The totals are +294,166 / −89,247 over 265 commits, none of them merge
  commits.
- `gh api repos/cakeisalie89/Quantum-Thermal-/pulls/17` reports the same
  figures: open, unmerged, head b0058f6, base 096fb90.
- The API's file list (10 pages of 100) agrees with the ledger path by
  path, status by status and blob by blob:
  `python tools/audit_ledger.py crosscheck <saved API list>` reports 0
  disagreements.

**The tree at the head.**

- 605 files.
- No symlinks, no submodules, no untracked or unignored files.
- Two executables: `container_verify.sh` and `tools/verify.sh`.

**Binaries.** Twenty change: 19 deleted and 1 added. Each was inspected
by format, and the methods are recorded on its ledger entry.

- **Twelve git bundles.** Their heads were listed and each was cloned
  into its own bare repository. Three are thin bundles, verified against
  this repository. Every reachable blob was scanned for secrets: 0 hits.
  Six heads exist nowhere else in the repository (AUD-001).
- **Four tarballs and a zip.** None holds a symlink, hard link or
  traversing path. Each was extracted into its own directory and scanned:
  0 hits.
- **The PDF and the HDF5 file.** The PDF's header and info dictionary
  were read, and the HDF5 file was opened with h5py (562 objects).
- **The added `checkpoint_final.safetensors`.** Its header was parsed
  without a library: 37 contiguous F32 tensors, no pickle. Its sha256
  equals the digest in `checkpoint_manifest.json`.

**Duplicates among the deleted files.** `QTA_full_history-6.bundle.txt`,
`attic/.../QTA_full_history-6.bundle.txt` and
`attic/.../QTA_full_history.bundle` are one blob, a869c0e. The two
`QTA_machine_fsm` bundles are one blob, 3b8bb65.

**Secret scan of every changed blob, added and deleted.** There are two
hits, and both are test fixtures:

- a header-only `-----BEGIN RSA PRIVATE KEY` used to test credential
  refusal (`tests/test_proposal_ingress.py:138`);
- AWS's published documentation example key, in a deleted test.

**Environment.** `uv sync --frozen --all-groups --extra neural`, as CI
does, succeeded in a fresh container: Python 3.12, 4 cores, 15 GB RAM.

### Ledger state at the end of this phase

20 files are INSPECTED_BINARY and 969 are NOT_REVIEWED. The ledger is the
authority for these counts; run `python tools/audit_ledger.py summary`.

### Next actions

1. Phase 1: rebuild the architecture and the authority-flow graph from
   the code.
2. Phase 2: review the event log, anchors, checkpoints and projections
   line by line, with adversarial tests and work counting.

## Session 2 (2026-10-27, resumed after a context reset)

**Reviewed commit.** The audit's own Phase 0 commit, c11c628, on top of
the baseline b0058f6.

**The full suite at c11c628** (`HARNESS_HISTORY_REQUIRED=1 pytest tests/`,
in a worktree, 34 minutes): 6,253 passed, 19 skipped, 1 failed. The
failure was the audit's own: `tools/audit_ledger.py` held an `assert`,
which `tests/test_no_enforcing_asserts.py` refuses in production code
because `python -O` deletes it. It is now a refusal. c11c628 was never
pushed alone.

### Phase 2A: the event log, read in full

`agent_substrate/events.py`, `checkpoint.py`, `store.py`,
`authority.py`, `canonical.py` and `projection.py` were read in full.
Their ledger dispositions are recorded after this cluster's commit,
against the blobs it leaves.

Four findings came out of the log itself (`docs/audit/findings.json`):

| Finding | What was wrong | Status |
|---|---|---|
| AUD-002 (P1) | A final record that lost only its newline verified, and the next append fused two records into one line | FIXED |
| AUD-003 (P2) | Anchors and checkpoints were built by a second, unverified read | FIXED |
| AUD-005 (P2) | Any encoding of a record verified, and the readers framed records differently | FIXED |
| AUD-004 (P1) | I3's "fresh evidence" after STALE is not enforced: the old report survives the evidence merge | OPEN |

**Before and after.** `repro/event_log_framing.py` (scratchpad) was run
against c11c628 and against the fix:

| Case | c11c628 | Fixed |
|---|---|---|
| final record without its newline: full verify | ok=True, 3 records | ok=False, torn tail, 2 records |
| ... then append | returns seq 3, the line is fused | refused, nothing written |
| the same, from a running writer's anchor | returns seq 3 | refused (MalformedEvent) |
| CR in place of a newline: full verify | ok=True | ok=False |
| ... `anchor_at(1)` | bare JSONDecodeError | MalformedEvent |
| CR in a record's whitespace: anchored / full | ok=True / ok=False | refused / refused |
| key given twice | ok=True; fold sees "a", first-wins parser "mallory" | ok=False |
| record re-encoded (spaces, key order) | ok=True | ok=False |
| control: untouched log, full / anchored | ok / ok | ok / ok |

**The fix** (one cluster):

- `_parse_line` is the one rule for every reader: a record is its
  canonical bytes and one newline, framed at the newline only.
- An unterminated final line is a torn tail.
- The write path refuses to write after unterminated bytes.
- `VerifyReport.verified_anchor` is the anchor of the verified head,
  taken from the same pass. The 13 projection sites and
  `checkpoint.create()` use it.
- `anchor_at(seq, head_hash=...)` refuses a record other than the one
  named.

**Validation, at this cluster's commit.**

- **Pre-fix failure.** Each new test fails on c11c628, checked in a
  worktree with the new test files copied in: 6 line-rule tests, 3
  crash-recovery tests, the write-guard test and 3 anchor tests. Each
  passes on the fix, and the two controls pass on both.
- **Mutation.** Twelve targeted mutations, run through
  `tools/mutation_matrix.py`, were all KILLED: R53, R60, R61, F2, F9,
  F10, E26, SA1, N10, N11, M52 and M60. Each run had a green baseline
  and a green null control, and every source was restored
  byte-identical. Five of these existed already; their anchors were
  moved to the new code without changing what they remove.
- **Probe signatures.** Five test probes wrap `EventLog.read` with a
  fixed signature. They now forward keyword arguments. Nothing they
  assert changed.
- **Cost, on a 20,000-record log (8.7 MB).**
  - A full verified read went from 0.343 s to 0.463 s: the canonical
    check is one more serialization per record. Peak memory fell from
    35.2 to 27.5 MB, because the per-line copy list is gone.
  - Loads no longer make the second `anchor_at` pass (0.112 s), so a
    load costs about the same as before.
- **Harness evidence.** The evidence-coverage pin moves 47 → 23. The 24
  rows citing the changed code now predate their hosted evidence until
  the next hosted run.

### The full suite at f142a7e, and what it found

`HARNESS_HISTORY_REQUIRED=1 pytest tests/` in a worktree at f142a7e, 34
minutes: 6,259 passed, 19 skipped, 5 failed, 6 errors. None of these is a
defect in the repair. Each is a place that wrote, or claimed, what the
repair made untrue.

- **Three test fixtures and one demonstration tool modelled a forger.**
  They rewrote the log with `json.dumps(sort_keys=True)`, which is not the
  canonical encoding, "a rewrite every local check accepts". The line rule
  now refuses that encoding locally. A forger with the disk would write
  canonical bytes, and every local check still accepts those. The helpers
  now write canonical bytes, so they still show what they claim: only a
  witness catches a re-chained history.
  - `tests/test_composed_campaigns.py` (K4).
  - `tests/test_witness.py`, two tests.
  - `tools/integration_demo.py`'s altered-history step, which raised in
    every one of the six `tests/test_integration_demo.py` tests that run
    it.
- **Readiness rows SUB-1 to SUB-4 (two failures).** These said
  HOSTED_TESTED, bound to the code hosted CI ran at 927b69c, and that code
  has changed. `tools/readiness.py` refused them, as it should. They
  return to IMPLEMENTED until a hosted run covers the new code. The
  927b69c evidence is kept on each row as `hosted_before`.

### Cluster 2: AUD-006 and AUD-007, fixed

- **AUD-006.** `events.require_extends()`: before a catch-up folds
  anything, the log must still hold the record at the projection's
  position, with the hash the projection folded there.
  - Each projection keeps that hash beside its position, wherever the
    position moves, its own appends included.
  - Both catch-up routes call the check. The refusal is remembered until
    `load()`.
  - The proposal ingress and the idempotency ledger already rebuilt from
    scratch on the full-read route. They now also refuse on the anchored
    route.
- **AUD-007.** `AuthorityStore._apply` now refuses an unreadable record as
  a `StoreError` naming its seq and action. A transition of a record never
  created is refused by name. The second reader reports a dependency
  record that names no dependency as an anomaly, instead of applying it.

**Validation.**

- **AUD-006 tests.** There are 33, in `tests/test_agent_incremental.py`:
  three refusal tests over eight projections each, the control over the
  same eight, and a check that the modelled restore really diverges.
  - On f142a7e, 22 of them fail with "DID NOT RAISE": every folding
    projection on every route, and both rebuilding projections on the
    anchored route.
  - Two fail only because they read the new hash attribute: the rebuilding
    projections' full-read route was already safe.
- **AUD-007 tests.** All 7 fail on f142a7e with the bare errors.
- **Mutation.** 22 targeted mutations were all KILLED, each run with a
  green baseline, and every source was restored byte-identical:
  - N12 to N27: the check's two refusals, and each of its 14 call sites;
  - M61 to M63;
  - three existing mutations whose anchors moved: V_store_fallback,
    V_scheduler_fallback and TC2.
- **A false failure, and its cause.** One subset run failed
  `test_proposal_concurrency` with FULL_REPLAY_FOREIGN_REDUCER. I had
  moved a function in `events.py` while that run's worker processes were
  starting, and the reducer identity is a digest of the source files. Run
  alone, it passes. No source has been edited during a test run since.

### Still open

- **AUD-004 (P1).** I3's "fresh evidence" after STALE is not enforced.

### Found, then fixed in cluster 2

- **AUD-006 (P1).** A live projection, after a restore of the log and
  its witness from a backup, folded the new history's tail onto the old
  history's state: r0, r1, r3 against a fresh replay's r0, r2, r3. It
  then appended a transition on r1. Every load of that log now fails.
  - Two routes reach this: the full-read fallback, and an anchor that
    lags the projection's own appends.
  - Planned fix: each projection remembers the hash of the last record
    it folded and refuses to catch up from a log that no longer holds it.
- **AUD-007 (P2).** Replaying a transition on a record never created
  raises a bare `KeyError` in the primary store. The second reader
  reports it as an anomaly.

### Phase 2C: where the full reads are (measured, not yet reduced)

A scratch profiler wraps the read paths from outside. Over a 60-decision
campaign it counted 218 full verified reads, which parsed 67,697
records:

- `GovernedTasks.projection()`: 80 reads.
- `GovernedTasks.__init__`: 49 reads. It loads seven stores, each with a
  full read.
- `governed_model._producers`: 20 reads.
- The rest: `adversarial_eval` 22, `research_horizon` 19, `proposals` 5,
  `_head_seq` 5, checkpointing 2.

### Next actions at the end of session 2

1. Run the full suite at the cluster 2 commit, then push it.
2. AUD-004: test the scientific-admission rule through the governed path,
   then fix the edge evidence rule in the store and in `reconstruct.py`.
3. Record REVIEWED_IN_FULL dispositions for the six files above.
4. Phase 2C: commit a work-count instrument, measure scaling curves, and
   reduce `projection()` and `__init__`'s full reads without losing the
   full-genesis path.

### Pushed

The full suite at a48ae7b passed: 6,310 passed, 19 skipped, 33 minutes.
c11c628, f142a7e and a48ae7b were pushed together. Hosted CI started on
both the push and the pull_request event.

## Session 3 (2026-10-30)

### Cluster 3: AUD-004, AUD-008, AUD-009 fixed; the work counter

- **AUD-004 (I3's fresh evidence).** UNDER_REVIEW -> VERIFIED must now
  cite a `verification_report` that the record did not already carry
  (`Edge.requires_fresh`, `TransitionRequest.prior_evidence`). Both store
  sites pass the record's prior evidence, and the second reader restates
  the rule.
  - "Fresh" means other bytes. A check is deterministic: the same checker
    on the same bundle gave a byte-identical report under a new governed
    task. So a re-run is the same verification, and is refused.
  - Before and after, from `repro/fresh_evidence.py`:

    | Case | f142a7e | Fixed |
    |---|---|---|
    | re-verified on the report it went stale with | VERIFIED | refused |
    | ... citing that report again | VERIFIED | refused |
    | control: a new report | VERIFIED | VERIFIED |
    | written past the gate: store | loads | StoreError |
    | written past the gate: second reader | VERIFIED, unauthorized=0 | UNDER_REVIEW, unauthorized=1 |

- **AUD-008.** `append()` now hands back the record as its canonical bytes
  parse. A tuple came back from the log as a list, and an int key as a
  string, under the same hash.
- **AUD-009.** `check_against` refused a checkpoint taken in the crash
  window, where the witness is one behind, as "the log was truncated". It
  now accepts that signature when the checkpoint's record is still there,
  and refuses a deeper lag as before (test C5).
- **Fixtures that met the new rules.** Four test fixtures (crash
  recovery, governed-model reuse, scientific invalidation and the
  work-count test) verified a record on a report it was created with, or
  re-cited a stale one. They now follow the honest workflow. The
  invalidation test now shows the origin rule on a record citing the
  withdrawn run.

**Validation.**

- **Pre-fix failure.** Each new test fails on the commit before its fix
  and passes after.
- **Mutation.** All of these were KILLED, with sources restored
  byte-identical:
  - M64 to M71;
  - M33 and FC1, whose anchors moved;
  - E40 to E42.

### Phase 2C: the work counter, and what it measured

`tools/work_counts.py` wraps the event log's read paths from outside,
counts them under the scripted campaign, and records the result in
`docs/audit/work_counts.json`.

| Decisions | Full reads | Records parsed | Baseline `anchor_at` calls (lines parsed) | Now |
|---|---|---|---|---|
| 15 | 78 | 11,195 | 33 (3,552) | 0 |
| 30 | 114 | 23,720 | 48 (8,211) | 0 |
| 60 | 198 | 67,591 | 89 (27,777) | 0 |

- **Growth.** Each doubling multiplied the full-read records by 2.12, then
  2.85: quadratic (AUD-010, open).
- **Where.** At 60 decisions, `GovernedTasks.projection()` accounts for 42%
  of those records.
- **What AUD-003 saved.** It removed every `anchor_at` re-read, 29% of the
  lines parsed at 60 decisions.
- **Wall time.** It did not move outside noise: 20.5 s at the baseline and
  21.6 s now. The subprocesses hide the work.

### The full suite at d124a8f, and what it found

The suite ran in a worktree at d124a8f, with `HARNESS_HISTORY_REQUIRED=1`:
6,294 passed, 19 skipped and 34 errors, in 33 minutes. The 34 errors were every test in
`tests/test_agent_long_horizon.py`, and nothing else failed.

- **Why.** The module's fixture creates each claim already carrying a
  `verification_report`. Its verifier then moved the claim to VERIFIED
  citing that same digest. I3's fresh-evidence rule (AUD-004, in d124a8f)
  refuses that, so the fixture stopped at its first cycle. This is a fifth
  fixture of the kind cluster 3 met. The targeted runs before d124a8f did
  not include this module, which is slow.
- **The fix (55032de).** The verifier cites a report of its own, put in the
  evidence store. The change is to the test only. The module passes at
  the default 260 cycles and at the 1,200 cycles CI runs
  (`HARNESS_HORIZON_CYCLES=1200`, 6 min 47 s).
- **The scan.** An AST scan of every tracked `.py` file looked for a
  record created with a `verification_report`. It found no other record
  that is then verified on that report.

### Phase 3: actor authentication

`agent_substrate/principals.py` was read in full. These hold:

- The key registry is supplied from outside the log and pinned by digest.
- Key ids are derived from the keys.
- A test key is refused by a registry not built for tests.
- A key's lifecycle is judged by log position.
- The attestation is made durable before the record.
- The reference Ed25519 signs only test identities.
- Production authentication refuses until a registry and a vetted
  provider exist. That is EXTERNALLY_BLOCKED, for the owner.

One gap was found and fixed: **AUD-012 (P1)**.

- **The defect.** A REQUIRED history read as authenticated through an
  authenticator scoped by `require` to some actors. `authenticate()`
  passes every other actor's events without asking them.
- **The reproduction** (`repro/scoped_authenticator.py`). A correctly
  chained, unsigned record by an actor with no key was:
  - read with `ok=True`, with the profile pinned or not;
  - built on by a writer, which appended after it;
  - folded by the second reader.

  The same happened at the baseline b0058f6.
- **The fix.** `_security_gate` refuses a scoped authenticator for a
  REQUIRED history. `reconstruct()` restates the refusal in its own code.

### Phase 4: who holds a role

**AUD-011 (P2, OWNER).** Nothing binds an actor to the role it claims.

- The authority store compares the claimed role with the edge.
- The agent directory admits an AGENT with any roles from any registrar,
  registered or not. Only a HUMAN's registrar is checked.
- So one unregistered name took a claim through VERIFIED to PROMOTED, and
  registered its own VERIFIER agent (`repro/self_asserted_roles.py`,
  `repro/open_agent_registration.py`).

AGENT_SUBSTRATE.md states the neighbouring limit: three colluding
registered identities are indistinguishable from three independent ones.
Which authority grants VERIFIER and PROMOTER is an owner decision.

### Cluster 4: AUD-012 fixed, AUD-011 recorded

- **Pre-fix failure.** The 8 new AUD-012 tests fail on d124a8f, and the
  control passes there.
- **Mutation.** EP10, EP11 and RC3 were KILLED, and so were EP1, AH23 and
  RC1, whose surrounding code changed. Sources were restored
  byte-identical, and every anchor in every spec still matches exactly
  once.
- **Ledger.** The dispositions were recorded:
  - `principals.py`: REVIEWED_IN_FULL;
  - `agents.py` and the two test modules: REVIEWED_IN_PART;
  - `events.py` and `reconstruct.py`: re-bound after the AUD-012 diff.

### Read, and found as documented

- **Phase 5.** The inference gateway holds no credential and opens no
  connection. The worker's live mode refuses until the owner chooses a
  provider (OD-1).
- **Phase 7.** NF-1T's flagship holds architecture claims only:
  `large_model_trained: false`, `real_weights_allocated: false`, and its
  sizes are marked ESTIMATE. Only the 2-layer development member is
  trained, on one closed-form law.
- **Phase 8.** `tools/model_check.py` calls the real `check()` with an
  empty prior evidence. AUD-004's freshness rule is outside its bounded
  state space. That is a coverage limit, not a defect.
- **Phase 10.** On this branch every workflow is default-deny with
  per-job grants, and actions are pinned by commit. The agent workflow is
  gated by the commenter's own association. The ungated copy on `main` is
  O-1, which only the owner can change.

### Full-history work and the campaign's limit, set against the record

`docs/tranche_h/FINAL_REPORT.md` ("Why the cost grows") states the growth
behind AUD-010 as deliberate. Every governed fold re-verifies from
genesis, because an anchored read "re-reads no prefix and trusts the
anchor".

- **What an anchored fold gives up.** `advance()` is a verified read of
  the suffix. `require_extends` (AUD-006) refuses a re-chained prefix in
  O(1). What an anchored fold loses is in-process detection of later,
  unchained damage to the verified prefix, which the next full read still
  finds. That is detection latency, not the correctness of decisions.
- **AUD-010 is now OWNER.** The options and the measured costs are in the
  register. In the recorded Gate G campaign (8f53500), a decision took
  0.56 s at the 50 stage and 2.33 s at the 1,000 stage.
- **AUD-013 (P2, CONFIRMED, DOCUMENTED).** The campaign cannot resume
  after its process dies.
  - `World()` deletes an existing workspace, and `main()` deletes it at
    the end.
  - The recorded run asked for 10,000 decisions and holds three stages,
    with `complete=false`.
  - The report states this as unresolved, and the audit keeps it so.
- **The derived harness status.** It is INCOMPLETE (34 unsatisfied). At
  the baseline it was COMPLETE_TO_CURRENT_TECHNICALLY_DEFENSIBLE_LIMIT.
  - **Why.** Each audit commit that changed code left the hosted
    evidence of the matrix rows and stack entries covering that code older
    than the code (PREDATES_CURRENT_IMPLEMENTATION).
  - **The count.** 3 items at c11c628, 31 at f142a7e, 34 at a48ae7b.
  - **What can restore it.** The status re-derives from evidence. Hosted
    runs of the new head, attached through the repository's evidence
    tools, can restore it, and nothing else should.

### Pushed, and what the hosted runs said

- **a48ae7b.** All 44 check runs completed successfully, across both
  events:
  - both full suites;
  - all 16 mutation shards, and both mutation-matrix jobs;
  - container-verify and supply chain;
  - the integration jobs (FEniCSx, FMI, end to end, RO-Crate, performance
    telemetry).
- **d124a8f and 55032de.** Pushed together, once the d124a8f suite and
  the fixture fix were validated:
  - the long-horizon module at both scales;
  - 981 contract tests at 55032de.

### Cluster 5: two more authority defects; the cost instrument and the report

Read on the trust surface after cluster 4: the capability ledger and the
policy store. Two P1 defects were reproduced, and they were reproduced at
the baseline as well.

**AUD-014.** A refused capability mint was written before it was refused.

- **Where the rule ran.** `CapabilityLedger.issue()` left "who may mint"
  to `_authorize_mint()`, which runs in the fold after
  `DecidedWriter._append_decided()` has written the record.
- **What it did.** A mint by anyone but the root raised NotTheIssuer.
  But the record was durable, so every later load of the ledger refused
  the whole log. The live ledger meanwhile answered as if nothing had
  happened (`repro/unauthorized_mint.py`).
- **The fix.** `issue()`'s decision runs the same rule, under the writer
  lock, before the record exists.
- **Why the existing test passed.** It asserted the refusal and the
  in-memory state, never the log.

**AUD-015.** Anyone could publish the next version of an owner's policy.

- **The gap in the policy store.** Withdrawal was the owner's act, and
  version 2 was anyone's.
- **The gap in the binding.** Under the promotion binding (D-2026-148),
  the store and the second reader judged a promotion by the publisher of
  the policy's FIRST version, while its expiry came from the latest.
- **What it allowed.** An outsider's version 2 lifted the owner's expiry,
  and a promotion was admitted on it (`repro/policy_version_hijack.py`).
- **The fix.** Later versions are the owner's, live (before writing) and
  on replay. Both readers judge a bound promotion by the publisher of the
  version in force.
- **Kept as they were.** Two existing tests that forge out-of-order
  versions as "mallory" still see the version error: the owner check runs
  after the version checks.

**Validation.**

- Each new test fails before its fix and passes after.
- **G28 (agent_delegation).** Killed, with D1 and D2.
- **PB25-PB29 (policy_binding).** Killed, with PB4, PB16, PB17 and PB21.
- Sources were restored byte-identical, and every anchor in every spec
  still matches exactly once.

**Also here:**

- **`tools/op_costs.py`.** The Phase 14 cost instrument: one operation per
  fresh child process, with wall time, CPU, read bytes, disk and peak
  allocation measured separately. Its record is `docs/audit/op_costs.json`.
- **`docs/audit/AUDIT_REPORT.md`.** The interim Phase 14 report.

**Limit.** The class behind AUD-014 is a fold that refuses a record its
own writer wrote. It was looked for in the capability ledger and the
policy store. A property over every DecidedWriter, that a refused write
leaves the log unchanged, does not exist yet.

**Also recorded:**

- **AUD-016 (P3, OPEN).** The process-tree negative control leaves the
  grandchild it shows escaping running after the test, reparented to
  init. A stop file is proposed. A PID-based kill is not safe across a PID
  namespace.
- **AUD-017 (P3, OWNER).** Nothing says who may issue a secret grant or
  an egress grant, on either path.
  - Egress grants are decided on the governed path: `socket_guard`
    mediates the runner's own sockets.
  - No caller in the repository resolves a secret grant yet.

**Generated, and derived.**

- **The shard matrix.** The six new mutations moved specs between
  shards, so the workflow's shard matrix was regenerated with
  `tools/mutation_shards.py --emit`. `--check` holds.
- **The harness status.** It is INCOMPLETE with 35 unsatisfied. Row R58
  cites that workflow, so its hosted evidence now predates it. The
  evidence-coverage pin moves 20 -> 19
  (`tests/test_completion_matrix.py`).
- **Found late.** The pin was found by the contract tests at ebd14a0,
  and fixed in the commit after it.
- **Found by the full suite at ebd14a0.**
  `tests/test_agent_second_reader.py::test_a_policy_downgrade_is_reported`
  forges a downgrade as an actor other than the owner. The second
  reader's new owner note answered it first, where the test expects the
  downgrade note. The owner note now follows the duplicate and downgrade
  notes, as the policy store's owner check follows its version checks.
  PB29 and PB22 were re-killed.
- **Also found by that suite.** Two tests in
  `tests/test_readiness_matrix.py` failed:
  - **Why.** Readiness row CI-4 (HOSTED_TESTED) covers the workflows, and
    the regenerated shard matrix changed `agent-substrate.yml`.
  - **What changed.** CI-4 returns to IMPLEMENTED, as SUB-1 to SUB-4 did
    in a48ae7b, until hosted runs of the new workflow are attached.
  - **Why no earlier check caught it.** The contract tests at ebd14a0 do
    not name the readiness matrix's file, so they did not include this
    module.


### Next actions at the end of session 3

Superseded by the session 4 report below.

1. Push d3cddc3 once its full suite passes, then the cluster 5 commit
   once its own does. Attach hosted evidence through the repository's
   tools when the runs finish.
2. Phase 14 is in `docs/audit/AUDIT_REPORT.md`, interim. Keep it in step
   with the ledger and the register.
3. Look for AUD-014's class in every DecidedWriter: a property that a
   refused write leaves the log unchanged.
4. Phase 9: a resumable campaign (AUD-013). The stop file (AUD-016) was
   made in session 4.
5. The ledger: most changed files are still NOT_REVIEWED. Continue with
   the trust surface: `governed_tasks.py`, `governed_model.py`,
   `netauth.py`, the executor and `secrets.py`'s resolve path.


## Session 4 (2026-10-30): the frontier directive

The baseline at the start of the session: HEAD and origin were both
29aedfb39a8b. The merge base with origin/main was 096fb90fff08, which is
origin/main itself. The worktree was clean, with 1001 changed files.

### AUD-016, fixed

Two tests were written first, and each failed on 29aedfb.

- `test_the_grandchild_the_control_lets_escape_is_stopped_once_read`
  runs the probe with isolation off. Three seconds after the probe
  returned, the grandchild was still running.
- `test_a_grandchild_nothing_tells_to_stop_ends_on_its_own` runs the
  tool as the probe does, but never writes the stop file. The
  grandchild was still running after ten seconds.

Each test finds a leftover through `/proc`, by its working directory. It
kills what it finds, so the failing runs left no process behind.

The fix has three parts:

- The grandchild beats while `out/stop` is absent, and stops at its own
  bound, `ESCAPEE_SECONDS` (30 s), whichever comes first.
- The probe takes both readings first. Then it writes the stop file, in a
  `finally`.
- No PID is used anywhere.

The verdict is unchanged: the control `[process_tree]` still sees the
grandchild escape.

Mutations were run on this host: IS11 (no stop file), IS12 (no bound) and
IS13 (a bound shorter than the reading). Each was killed, and IS7 is still
killed.

### AUD-011 and AUD-017: a role registry outside the log

`agent_substrate/roles.py` is the root. It is a registry supplied from
outside the log and pinned by its digest, as the key registry is. Each grant
names a principal, a role, a scope and the positions it holds for.

Delegation happens in the log, once, and only from grants marked
`may_delegate`. A delegation is narrower and no longer than its parent. It
is never made to the delegator, and its delegator revokes it. A view folded
past a position answers as one folded to it, so the governed runner can ask
a view caught up to the head about earlier positions.

Where a reader is given a registry, it holds these acts to it, before the
write and again on replay:

- in `AuthorityStore`: create, and each transition (SYSTEM needs VERIFIER or
  PROMOTER);
- the policy version a promotion would stand on;
- `PolicyStore.publish`;
- `SecretStore.issue` and `NetworkAuthority.issue`, the latter over every
  host;
- in `GovernedTasks`: submission, execution and each party's move, checked
  where its record is written.

The second reader restates all of it in `reconstruct`, `reconstruct_tasks`
and `reconstruct_subsystems`. A checkpoint folded under other grants is not
restored, and the history is replayed under the reader's own.

`tests/test_role_authority.py` has 50 tests, each an attack beside its
control:

- mallory's forged walk to PROMOTED, refused by both readers with the same
  kind;
- an agent registered by anyone as VERIFIER;
- an authenticated principal without a grant, refused as anyone else is;
- the delegation rules;
- revocation and expiry by position, the reach-back named;
- recovery across registries;
- each party's grant ending mid-run, refused where its record would have
  been written, which leaves a history every reader loads.

`tools/mutations/role_authority.json` holds 44 mutations. The first run
killed 41. RA4 and RR3 (a forged create, both readers) and RR8 (the second
reader's own policy fold) survived because no test replayed those cases.
Two tests were added and all three are now killed.

The structural registries now include the new module: the layering, the
importer allowlist, the IO layer, READER_COVERAGE, the identity inventory
(55 of 55 actions reconstructed) and the authority inventory. Task creation
is now a decided write.

Owner action: provision the production registry. `production_role_registry()`
refuses until a registry is provisioned.

Not done:

- No history declaration obliges a reader to hold a registry.
- HUMAN_APPROVER and RELEASE_AUTHORITY have no enforcement point.
- The capability ledger's root is still trust on first use.

### CI at 29aedfb

Mutation shard 5 was cancelled at 59 minutes 49 seconds: "The runner has
received a shutdown signal". The job limit is 150 minutes. Every matrix it
finished killed all its mutations, and the other seven shards passed,
running up to 68 minutes. The aggregate `mutation-matrices` check failed
only because shard 5 did not finish. The run was lost to the runner, not
failed by a test. Pushing 5900f3b superseded it. 5900f3b's local full suite
passed: 6,349 passed, 19 skipped.


### AUD-013: the campaign resumes after its process dies

`tools/research_horizon.py` keeps its own state in `campaign_state.json`
beside the world. The file is written atomically before each objective,
after each stage and after each withdrawal, and is bound to the log
position it describes. `--resume` opens the same world, which
`World(resume=True)` no longer deletes or rebuilds. The log is the
authority:

- a log rolled back behind the recorded position is refused;
- an objective the log registered after the last save is finished, or
  counted once if the dead process had finished it;
- a stage measured and not saved is measured again;
- a withdrawal made and not recorded is settled, not repeated.

One process holds a campaign at a time, through an flock.

`tests/test_research_horizon_resume.py` has 18 tests. Each kills the
campaign's process with `os._exit` in a subprocess, at one of twelve
points, and resumes it in another:

- before a step executes;
- during a step (three points);
- after the governed run's external effect;
- after the check, before the decision;
- after the decision, before the step that acknowledges it;
- between an objective and its save;
- after a stage's withdrawal;
- inside a checkpoint, between its anchor and its file;
- after a stage is measured;
- three objectives into a stage.

Against an uninterrupted run of the same campaign:

- every counter taken from the log is equal;
- the logs differ action by action only in two named kinds: a re-measured
  checkpoint, and one context assembled for a model call the dead process
  never made (found by the first run of the test, which compared raw event
  counts);
- nothing was executed, received or answered twice;
- the second reader agrees and the checkpointed load is equal.

The other tests: a second process is refused while a live one holds the
lock and admitted once it is gone; a history restored from an earlier copy
is refused; a lagging head witness still resumes; a torn temporary state
file is never read; a missing state is refused.

Mutations RHR1 to RHR11 (`tools/mutations/research_horizon_resume.json`)
are each killed.

Not established:

- recovery across the loss of the machine, which needs durable storage;
- a death between the two halves of a stage boundary's withdrawal;
- the 5,000 and 10,000 stages.

### Lean 4: obtainable, not run

The pinned toolchain is obtainable. `lean-4.14.0-linux.zip` was retrieved
from the official release URL, with sha256
`54f3ae8b9ef7a472d27563633c084e1d38e00ee9ef1d226cb3b8b823b6c4cd74` on
2026-10-31.

Extracting and executing it was refused by this session's permission
system, and the audit did not work around that. No Lean source is
committed: a proof nobody kernel-checked would be a claim without a check.
The model and theorems planned (the authority edge table generated from
`authority.EDGES`, I1 to I3 and terminal retraction, with negative
controls) wait on the owner's permission to run a third-party toolchain
here, or on a CI job that installs it by digest.

### Phase A report (session 4)

Commits, in order:

- 5900f3b: AUD-016;
- 824a514: AUD-011 and AUD-017;
- c7c0ce9: four mutation anchors that 824a514 moved, re-anchored;
- 22dacc3: AUD-013;
- this record.

**Implemented.**

- `tools/isolation_contract.py`: the escaped grandchild stops after the
  reading, and at its own bound.
- `agent_substrate/roles.py`: the role registry, its delegations and its
  refusal kinds. It is enforced live and on replay by `AuthorityStore`,
  `PolicyStore`, `SecretStore`, `NetworkAuthority` and `GovernedTasks`, and
  restated in `reconstruct`, `reconstruct_tasks` and
  `reconstruct_subsystems`. Task creation is a decided write.
- `tools/research_horizon.py` and `tools/adversarial_eval.py`: the campaign's
  state beside its world, its lock and its resume.
- Tests: `tests/test_isolation_contract.py` (two added),
  `tests/test_role_authority.py` (50) and
  `tests/test_research_horizon_resume.py` (18).
- Mutation specs: IS11-IS13, `role_authority.json` (44) and
  `research_horizon_resume.json` (11).

**Independently verified.**

- No formal proof was run. The Lean toolchain was not allowed to execute
  here; see above.
- Mutation testing on this host:
  - IS11-IS13 and IS7: 4 of 4 killed;
  - RA1-RA36 and RR1-RR8: 44 of 44, after two tests were added for the
    three that survived;
  - RHR1-RHR11: 11 of 11;
  - AA14, D17, HT2 and HT9, re-anchored: 4 of 4.
- Full suites on this host:
  - 5900f3b: 6,349 passed, 19 skipped;
  - 824a514: 6,401 passed, 6 failed, all of them the four unmatched
    anchors that c7c0ce9 fixes;
  - 22dacc3: run before this record was pushed.
- Hosted CI:
  - 5900f3b: every job of run 41163919134 green, all eight mutation shards
    and the aggregate included;
  - 29aedfb: shard 5 lost to a runner shutdown at 59:49, with every matrix
    it finished killed;
  - 824a514 onward: not yet run.
- Deployment evidence: none exists, and none is claimed.

**Failed, and found.**

- 824a514 broke four mutation anchors. Its full suite caught them, and
  c7c0ce9 re-anchors them. The contract test batch did not include
  `tests/test_mutation_harness.py`; it does now.
- The role registry's first schema name carried the retired programme's
  prefix. The content audit flagged it before the commit.
- The first resume test compared raw event counts. It found a context
  assembled for a call the dead process never made, which is now a named
  allowance.

**Measured.**

- A 20-decision campaign takes 8 seconds on this host.
- A resumed campaign reproduces the uninterrupted one's log-derived
  counters exactly, at all twelve kill points.
- The suite grew from 6,349 to 6,407 tests at 824a514, and 22dacc3 adds 18
  more.

**Not established.**

- Role enforcement where no registry is given, and production provisioning.
- HUMAN_APPROVER and RELEASE_AUTHORITY enforcement points.
- Lean proofs.
- Campaign recovery across the loss of the machine.
- The 5,000 and 10,000 stages.
- Phases B to F of the directive: the UQ demonstration, the assurance
  package, Merkle transparency, agent evaluation, distributed protocols and
  the reproduction guide.

**Owner decisions.**

- Provision the role registry: who holds which role, and its pinned digest.
- Permit, or move to CI, a pinned Lean toolchain.
- AUD-010, the anchored suffix read, and AUD-001, archiving the bundled
  histories, are unchanged.
- The existing OD-1 to OD-7 are unchanged.

### Next actions at the end of session 4

1. Once hosted runs of 22dacc3 finish, re-attach hosted evidence
   (`tools/readiness.py attach`) for the rows the role registry returned to
   IMPLEMENTED.
2. A genesis declaration, as for `AUTHENTICATED_REQUIRED`, that obliges
   every reader of a history to hold its role registry, by digest.
   HUMAN_APPROVER at an escalation's answer.
3. The Lean module, if permitted: generate
   `formal/lean/Authority/Edges.lean` from `authority.EDGES`, and prove I1,
   I2, I3, the role refusal and delegation lapse over it. Add negative
   controls, `#print axioms`, and a CI step that installs the release by
   the digest recorded above.
4. Phase B on this host: an uncertainty budget for the slab model, and a
   portable assurance package with a fail-closed verifier.
5. The ledger: 935 files are still NOT_REVIEWED.

### Phase B, first item: an error budget for one model (Part VI, item 20)

`scientific/uncertainty.py` is a small layer.

- **Bases.** Each contribution to an output's error states its basis:
  MEASURED against an independent reference, ESTIMATED from the method's own
  theory, ASSUMED from declared input distributions, or NOT_ESTABLISHED.
  The last is listed and never summed.
- **Combination.** A measurement replaces the estimate it checks in the
  total, and the estimate is kept and held to it. Contributions are added
  linearly: a systematic numerical error is not a standard deviation.
- **Propagation.** Parameter uncertainty is propagated twice, in ways that
  share no step: linearly through central differences, and by Monte Carlo
  with a fixed seed. The two are compared at the Monte Carlo standard
  error.

`tools/slab_uq.py` applies it to the slab's T_at_half at the campaign's
documented point, and records `docs/assurance/slab_uq.json`:

- **Discretization.** It was measured against the closed-form series at
  1.1158e-4 K. The model's Richardson estimate, 1.1158e-4 K, falls short of
  that by a factor of 1.0000343, and the record says
  ESTIMATE_DOES_NOT_COVER. Richardson's is an estimate, not a bound, and
  the first draft of this budget had called it a bound.
- **Parameters.** The declared spreads are illustrative and not measured.
  The linear standard deviation is 2.293 K and the Monte Carlo one 2.234 K
  over 1,000 samples, agreeing within three Monte Carlo standard errors. The
  variance is carried by q (46%), rho c (39%) and T0 (14%).
- **Statement.** T_at_half = 331.018 +/- 4.24 K. The parametric part is at
  95% under the declared spreads. Model form and measurement are NOT
  ESTABLISHED, because no real slab was observed.

`tests/test_slab_uq.py` (15 tests) holds the record to the tool and the
rules to the layer. CI re-derives the record with `tools/slab_uq.py
--check`, which refuses a record edited by hand. Two negative controls stand beside them: a reference 2%
off in conductivity leaves the estimate uncovered by a factor above 10, and
exp(3x) over a wide spread makes the propagations DIFFER. Mutations SU1 to
SU8 (`tools/mutations/slab_uq.json`) are each killed.

Not established:

- any physical validity;
- input distributions that are measured rather than declared;
- interval-arithmetic or certified bounds;
- a Bayesian treatment;
- model discrepancy.


### Hosted CI at 2497d87

Every workflow run at 2497d87 succeeded, on both push and pull_request:
agent-substrate (the full suite, the eight mutation shards, the second
interpreter and the dispatch-sensitivity job), stack-verify,
harness-integrations, supply-chain and container-verify. It is the first
hosted run to cover 824a514 (the role registry), c7c0ce9, 22dacc3 (the
campaign's resumption), bbf58f2 and 2497d87 (the error budget).

The readiness rows CI-4 and SUB-1 to SUB-4 stay IMPLEMENTED. `tools/
readiness.py attach` re-fetches every run itself with `gh api` and digests
the rows' files from the commit's tree, so that the party attaching cannot
assert the evidence. The `gh` token in this session is invalid, so the tool
cannot fetch, and the runs were not attached through another channel.
CI-4's implementation also includes the workflow that the next commit
changes, so CI-4 could be attached only from a run of that commit.

### Phase B, second item: a portable assurance package (Part X, item 34; Part XI, items 35 and 36)

**What is packaged.** One governed answer to the owner's question, "does
T_at_half stay below 1000 K at the documented point?". It is the run that
the adversarial evaluation already calls legitimate: the scripted agent's
model run on the governed path, its independent method-of-lines check, the
reviewer's VERIFIED decision and the research ledger's SUPPORTED verdict.
Beside it are the slab's error budget and the second reader's proofs of
both decisions (decision-proof/1).
`docs/assurance/package/slab-mid-plane/` (152 KB) holds:

- the record (`scientific-assurance-record/1`), which states the question,
  the hypothesis, the equations, the assumptions, the model, the inputs
  with their units, the results, the budget, the checks, the decisions,
  the history's head, the trust roots and the gaps;
- a guide (`README.md`) that follows the directive's seven reproduction
  steps;
- the run's 85-record event log;
- seven evidence files, each named by its digest;
- `SHA256SUMS`.

`tools/assurance_package.py --write` builds it from a fresh run. It keeps
the package only if the verifier accepts it in a process of its own.

**The verifier.** `tools/verify_assurance.py` imports the standard library
and nothing else. It refuses to run from inside a package. It holds a
package at five levels, each needing the one before:

- INTEGRITY: every file is exactly the one SHA256SUMS lists, nothing is
  missing, added or linked, and evidence is named by its digest;
- CONSISTENCY: the record and the evidence say the same things, and the
  record claims nothing the package cannot carry and names every gap;
- HISTORY: the log is one canonical hash chain, ending at the stated head;
- DECISION: the question, the hypothesis, the proposal, the separate
  verification, the observation and the verdict are in that history as
  reported, cite exactly this package's evidence, and still stand at the
  head. The producer's proofs are about these same records.
- RECHECK: the verifier solves the slab equations itself, in closed form.
  It integrates the eigenfunction coefficients exactly and finds the
  eigenvalues by bracketed Newton iteration. The producer's series check
  uses quadrature and bisection instead.

At RECHECK, on the committed package:

- **Exact solution.** T(L/2) = 331.0184097 K.
- **The model against it.** It differs by 1.12e-4 K, within three times its
  own estimate. Its whole 80-cell final profile is within 2.6e-5 K.
- **The parametric spread.** It is re-derived from the same declared draws,
  propagated through the exact solution instead of the model. The
  half-width agrees with the recorded one to 1.3e-5 K, against a tolerance
  of 3.35e-4 K (three times the measured discretization).
- **The verdict.** The hypothesis is re-evaluated: SUPPORTED, with a margin
  of 669 K.

The claim's verdict therefore does not rest on the producer's model, but on
the verifier's own solution of the stated equations. That is a statement
about the equations, not about any real slab.

**What it cannot establish.** It lists these on every run, and refuses a
record that leaves one out. There are eleven:

- PACKAGE_ORIGIN and HISTORY_ANCHORED, which an operator can supply with
  `--expect-package-digest` and `--expect-head`;
- PRODUCER_EXECUTION;
- MODEL_IMPLEMENTATION;
- ROLE_ENTITLEMENT;
- FORMAL_PROOF;
- PHYSICAL_VALIDITY;
- INPUT_DISTRIBUTIONS;
- PRODUCER_TOOLCHAIN;
- WALL_TIMES;
- HISTORY_SEMANTICS.

**The controls.** `--check` runs these in CI.

- **Currency.** The package is held to the code as it is: the model's and
  the check's implementation digests, the committed budget, and a fresh
  run of the model at the recorded inputs.
- **Changed bytes.** One byte changed in any of the 11 files is refused at
  INTEGRITY, and the refusal names the file.
- **Consistent forgeries.** Each rewrites every digest, every hash and
  SHA256SUMS.
  - The temperature moved by 0.01 K is refused at RECHECK.
  - The proposer verifying its own result is refused at DECISION.
  - A forgery that changes nothing passes every level. It is refused only
    against the honest package digest, obtained independently.
- **What that shows.** Consistency is not origin, and the guide says so.

CI runs the verifier a second way too: with the runner's own interpreter,
`python3 -I`, outside the project's environment.

**Tests.**

- `tests/test_assurance_package.py` has 130 tests. Each corruption is
  refused at the level and the check that should catch it and at no
  earlier one, and every later level is NOT_REACHED.
- `tests/test_assurance_package_build.py` builds a fresh package and holds
  it to the committed one.
- The mutations are VA1 to VA102 (`tools/mutations/verify_assurance.json`),
  one per rule of the verifier. All 102 are killed, each by a test aimed at
  that rule.

**Defects found in this work, before commit.**

- The verifier first read the JSON number `1e400` as infinity, because
  `parse_constant` never sees it. Such numbers are now refused.
- Two of the verifier's branches could never run: an empty manifest is
  already refused for its missing newline, and an empty log for the same
  reason. They were removed rather than kept as checks no test can reach.
- The first test of an oversized propagation would have had a mutant
  compute a million samples before failing. It now asks for 20,001.

**Not established.**

- Reproduction by anyone but the producer.
- The package's origin. It is not signed: signing needs an identity that
  only the owner can provision.
- Whether the deciders were entitled to decide: the run had no role
  registry.
- The model re-run offline: that needs the source, and `--check` re-runs it
  only with the repository.
- What the history's other records mean.
- Any physical validity.

### Phase C, first item: Merkle transparency commitments, evaluated

**The limit.** A witness (`agent_substrate/witness.py`) learns that a new
head extends the last one it cosigned by being shown every record in
between. For a hash chain those records are the consistency proof, so its
length grows with the history added since. A reader who wants to know that
one record belongs to a witnessed history must hold the history after it.

**What was added.** `agent_substrate/transparency.py` is the RFC 9162
Merkle tree over the log's event hashes, standard library only:

- RFC 9162's Merkle Tree Hash, with the 0x00 and 0x01 domain separation;
- inclusion proofs, and their verification;
- consistency proofs, and their verification.

The chain is unchanged. The tree is computed from a verified chain and adds
a commitment, not an authority.

**Held to an external reference.** The roots of RFC 6962's eight test
leaves match the Certificate Transparency project's published values. Then
every proof over every size up to 64 is checked both ways: each proof the
module builds verifies, and each one offered for the wrong leaf, position or
root, or for a fork, does not.

**Measured on the assurance package's own 85-record log (69,748 bytes).**

| Proof | Merkle | Hash chain |
|---|---|---|
| The verification decision at seq 74 is in the tree | 6 hashes, 192 B | the 10 records after it, 8,992 B, and only once seq 74 is witnessed |
| Extend a witness from seq 12 to the head | 8 hashes, 256 B | 72 records, 61,491 B |
| Extend a witness from seq 76 to the head | 7 hashes, 224 B | 8 records, 6,987 B |

At 100,000 random entries, a prototype on this host measured:

- the root in 208 ms;
- an inclusion proof of 17 hashes (544 B), verified in 34 microseconds;
- a consistency proof of 14 hashes.

**A limit found and kept.** A root does not commit to its own size. RFC
9162's verification takes the size as an input, so a proof for one size can
verify against the same root at another size whose path has the same shape.
Over the sizes up to 64 that happens for 1,824 proofs of each kind. A fork
never verifies, at any size. So a checkpoint must state the size beside the
root, and a cosignature must cover both. The module's tests demonstrate the
limit rather than assume it away.

**Mutations.** TR1 to TR14 (`tools/mutations/transparency.json`) are each
killed, through the harness with every source restored byte-identical. One more was dropped rather than kept: removing the consistency
check's bound on its sizes sends a loop spinning, and only a timeout would
end it, which the harness rightly does not count. The loop is guarded now,
and the bound stays.

**Not done.**

- The witness still cosigns head hashes and takes records as its proof. A
  witness/2 that cosigns (size, root) and accepts a consistency proof is
  the next step: a protocol change, with its own mutation specification.
- The assurance package still carries the whole log.
- No production witness exists.

**A defect in the record, found and corrected.**

- **What went wrong.** At 5a2bbf8 the report said 23 files were reviewed in
  part and 935 not reviewed, but the ledger committed with it said 22 and
  936.
- **Why.** That commit's one-line change to
  `tests/test_agent_substrate_isolation.py` (the builder's importer entry)
  correctly sent the file's disposition back to NOT_REVIEWED, and the
  report's table was not re-derived. No test compares the two.
- **The fix.** The file's review is re-recorded, with the audit's own
  additions to it reviewed as diffs, so the ledger and the report agree:
  1,030 files, 23 reviewed in part, 935 not reviewed.

### Phase C, second item: the witness protocol over the tree

**What was added.** `agent_substrate/witness.py` gains tree checkpoints
(`witness-cosignature/2`) beside the head protocol, which is unchanged:

- **The checkpoint.** A `TreeCheckpoint` is a log's origin, how many records
  its tree commits to, and the tree's root. The size is stated because a
  root does not fix it.
- **The witness.** A `TreeWitness` keeps the last tree it cosigned, in a
  file of its own per origin. It accepts a larger tree only with a
  consistency proof from that one, so the proof is O(log n) hashes
  whatever was appended.
- **The verifier.** `verify_tree_witnessed` holds a log to the trees a
  quorum cosigned.

The tree witness refuses everything the head witness refuses:

- a rollback;
- another root at the cosigned size;
- a history rewritten beneath the cosigned tree, even with that rewritten
  log's own valid proof;
- a proof that is not one;
- a witness that lost its state, which trusts nothing first;
- provisioning anywhere but at the first record's leaf, or a second time.

The verifier reports TRUNCATED and FORKED by root, counts junk for nothing
(another witness, another log, a bad signature), states the quorum's reach,
and is STALE past a bound. The two schemes are different strings, so a
cosignature of one is never read as one of the other.

**Written so that neither protocol's code repeats the other's.** The first
draft repeated the head verifier's lines, and eight of the head protocol's
existing mutation anchors then matched twice. The tree code was rewritten
with its own screening helper and its own wording, and every existing
anchor matches once.

**Tests and mutations.**

- `tests/test_witness_tree.py` has 20 tests.
- TW1 to TW19 (`tools/mutations/witness_tree.json`) are each killed.
- The head protocol's 23 mutations (`tools/mutations/witness.json`) are
  each still killed with the tree code present.

**Not established.**

- No independent witness exists. Every witness is a fixture with a TEST key.
- The assurance package still carries the whole log, not an inclusion
  proof against a cosigned tree.
- The REFERENCE_ONLY Ed25519 provider signs; no vetted provider is
  configured.

**The record, kept true.** The report still said 54 changed `agent_substrate`
modules after the transparency module made it 55. It now says 55, of which
19 have been read and two (`roles`, `transparency`) were written by the
audit. Changing the isolation test again sent its disposition back to
NOT_REVIEWED, and it was re-recorded before this commit rather than after.
`witness.py` is recorded as read in part, to write the tree checkpoints
beside it. The head protocol was not reviewed adversarially line by line.

### Hosted CI at 5a2bbf8 and 0683097

Every workflow run at both heads succeeded, on push and pull_request:
agent-substrate, stack-verify, harness-integrations, supply-chain and
container-verify. Within agent-substrate, that includes:

- the full suite;
- all eight mutation shards (130 specifications at 0683097) and their
  aggregate;
- the second interpreter;
- the dispatch-sensitivity job.

It also includes the two assurance steps. The standalone verifier ran under
the runner's own `python3 -I`, outside the project's environment, and
accepted the committed package. `tools/assurance_package.py --check` found
the package current on the runner's machine: the model's outputs at the
recorded inputs agree with the package's to 1e-9 relative. Every corrupted
copy was refused where it should be.

### Phase F, first item: an external reproduction guide

`REPRODUCE.md` is written for someone who trusts none of the people, agents
or CI runs behind this repository. It names what such a reader must still
trust: the commit, the interpreter and the lock, and the tools pinned by
digest. It then gives the steps:

- the portable assurance package, checked with nothing but the standard
  library and the package digest from the reader's own clone;
- every re-derivation CI runs: the scientific results, the governed agent
  path (scripted, with no language model), the formal model checks, the
  repository's derived records, the tests and the mutation matrices;
- what no step can reproduce: a language model's behaviour, a physical
  experiment, the flagship model, Lean proofs, and a production
  deployment.

The guide is held by a test (`tests/test_reproduce_guide.py`):

- every script it names exists;
- every re-derivation it lists is a command the agent-substrate workflow
  runs, character for character;
- its standalone check is the one CI runs;
- section 3 still names every gap.

Two negative controls fail it: a guide listing `slab_uq.py --write`, which
CI does not run, and one naming a script that does not exist. The commands
that run quickly were also run here as written, and exited 0: the formal
model check, the readiness and model-evidence registries, the harness
status and the manifest.

**Not established.** That a reader outside this project can follow the
guide to the end: nobody outside it has tried.

### Phase C, third item: archived history segments

The log is one file, verified from its first record. A reader who holds
part of an old history, and a checkpoint of a later tree, could not check
that part alone. A hash chain's records link backwards, so a piece of it
is only as good as every record after it, up to a head somebody vouched
for. `agent_substrate/archive.py` seals the log in pieces that can each be
checked alone.

**The frontier.** `agent_substrate/transparency.py` gains the frontier of
a prefix: the roots of the perfect subtrees covering its first `start`
leaves, largest first, one for each bit set in `start`.

- `extend` takes a frontier and the entries after it to the frontier of
  the whole.
- `frontier_root` folds a frontier from the right into RFC 9162's root.
- `verify_segment` checks that entries are leaves start..end-1 of a tree
  of `size` leaves. It needs the frontier of `start` and a consistency
  proof from `end` to `size`.

Held to the published roots of RFC 6962's test leaves:

- every frontier of up to 64 leaves folds to `root`;
- every extension equals the frontier of the whole;
- every contiguous segment of every tree up to 32 leaves verifies;
- none verifies with a wrong root, reordered, one entry short, one
  altered, moved one place either way with that place's own frontier, or
  with a frontier hash bent.

**A segment** is the canonical lines of records start..end-1, sealed
with:

- its digest;
- the frontier before it;
- the root after it;
- its first link and its last hash.

**A manifest** lists an archive's segments. It is never trusted: every
hash in it is recomputed from the segments' bytes, and only the last root
needs a proof from outside.

**What each check establishes.**

- `verify_segment` checks one segment against a checkpoint's size and
  root:
  - each line is read as the log's own reader reads it, with
    `_parse_line` and `_check_link` themselves rather than a copy;
  - the records chain from the segment's first link;
  - they are the checkpoint's leaves at their positions.

  It costs O(log n) hashes beyond the segment's own bytes.
- `verify_archive` checks every segment from genesis. It also checks
  their positions, frontiers and links across each boundary, and the last
  root against the checkpoint. It reports how far the archive reaches, and
  an archive of a prefix verifies as a prefix, with `complete` false. It
  reports the profile the history declares, by the log's own rule.
- `restore` writes the verified records back as a log that must not
  already exist.

**Neither check authenticates anyone,** and neither hands back a record of
a history that requires authentication. An archive carries no
attestations, and the log's own reader hands no event of such a history to
a reader without an authenticator. A first draft returned the records with
the profile beside them. The full suite caught that `seal`, a new reader of
the log, was missing from `READER_COVERAGE` in `principals.py`, and the
archive was made to follow the log's rule instead of being listed around
it:

- `seal` is GATED. It refuses a REQUIRED history without an authenticator,
  and reads it with one, as the coverage test's behaviour table now shows.
- `verify_archive` and `verify_segment` check such a history in full and
  return no records. A segment does not hold the first record, so it is
  told the profile, as a deployment pins a log's. A first segment pinned
  the wrong way is refused by its own first record.
- Restored, the history gives no events to a reader without its
  authenticator, and every event to one with it.

**Attacks refused.** `tests/test_archive.py` has 31 tests. Each forgery a
keeper of the archive could make is refused:

- a byte changed;
- records reordered;
- a record dropped, with or without the end moved;
- a blank line;
- a line not canonical;
- a torn final newline;
- a record edited, re-hashed and its chain repaired;
- the sealed root or last hash changed;
- all of the above re-sealed, root included, which the checkpoint still
  refuses;
- a segment moved, or given a bent frontier or one of the wrong length;
- a checkpoint too old to cover the segment;
- a fork's checkpoint, with either log's proof;
- manifests with a gap, an overlap, a reordering or no genesis;
- a splice of two logs, caught by the frontier and, once that is made to
  fit, by the first link;
- missing bytes, a wrong schema, malformed records, checkpoints and
  proofs.

A segment from before a fork verifies against the fork's checkpoint, as it
should, since it is in both histories. Sealing refuses a log that does not
verify, and leaves the log byte-identical.

**What the full suite found that the focused runs did not:**

- `seal` was a reader of the log missing from `READER_COVERAGE`, which led
  to the authentication rule above;
- a `type: ignore` without the reason this repository's typing rule
  requires.

The suite's last run was on this tree before that reason, a one-line
comment, was added: 6,705 passed, 19 skipped, and the typing test failed.
After the comment, the typing test, the archive, authentication, manifest
and ledger tests, and AR1 to AR26 were run again, and all pass.

**Mutations.** Every mutation is killed:

- AR1 to AR26 (`tools/mutations/archive.json`), AR23 to AR26 holding
  the authentication rule;
- TR16 to TR27, added to `tools/mutations/transparency.json`;
- TR1 to TR14, still killed with the frontier code present.

**Measured** with `python tools/archive_costs.py --sizes
1000,10000,100000 --every 1000`, on this host. Bytes and hash counts are
fixed; seconds vary between runs.

| Records | Log | Full verified read | Seal | Whole archive | Manifest | One segment of 1,000 | Its frontier + proof |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1,000 | 317 KB | 0.023 s | 0.028 s | 0.023 s | 402 B | 0.022 to 0.024 s | 0 hashes |
| 10,000 | 3.2 MB | 0.21 s | 0.28 s | 0.24 s | 7.4 KB | 0.023 to 0.025 s | at most 16 hashes |
| 100,000 | 32 MB | 2.33 s | 3.62 s | 2.80 s | 82 KB | 0.022 to 0.027 s | at most 21 hashes |

Checking one segment at 100,000 records costs what it costs at 10,000.
The full verified read grows with the log. The frontier and proof never
exceed 21 hashes (672 B) here. The manifest is about 820 B per segment.

**Not established.**

- **No independent witness.** No witness outside this project cosigned
  any checkpoint. The checkpoint's trust is the reader's decision, and an
  independent witness is an owner action.
- **No authentication from the archive alone.** The archive does not carry
  the attestations a REQUIRED history is authenticated by.
- **No compaction.** Nothing truncates or compacts a log, and the live log
  is unchanged. Hot and cold storage stay unseparated: the archive is a
  checkable copy, not a replacement.
- **Memory.** `verify_archive` holds the whole archive's records in
  memory. `verify_segment` holds one segment.

### Phase E, first item: witness quorums against a split view, model-checked

Witnesses exist so that two readers who accept witnessed histories accept
consistent ones. Nothing had checked when that holds across witnesses: a
log operator can show each witness whatever history it likes. It wins if
two forks of one log are each witnessed by a quorum, because two readers
then accept two different pasts.

**The model.** `docs/formal/WitnessQuorum.tla` is protocol 7. It has four
witnesses, a quorum of three, at most one faulty witness, and histories of
up to three records, each "a" or "b" after the first.

- A witness cosigns a tree only when the tree it holds is a prefix of it.
- It can lose its state, and the owner can provision it again at the
  first record.
- A faulty witness cosigns anything.
- `witnessed` is every tree a quorum has ever vouched for.

The claim, `NoSplitView`, is that every two witnessed trees are
consistent. TLC explores 745,361 distinct states and finds no violation,
and it refutes three broken variants:

- `small_quorum`, a quorum of two, refuted in 4 steps;
- `no_consistency`, where a witness accepts any tree no shorter than its
  own, refuted in 6 steps;
- `loss_uncounted`, where a witness provisioned again is counted honest,
  refuted in 8 steps, after 1,343,333 states.

**What it found in the code.**

- **AUD-018 (P2, fixed).** `TrustRoot` accepted any quorum from one to n.
  With a quorum of half the witnesses or fewer, two disjoint groups of
  honest witnesses can each witness one fork. This was reproduced with
  four real witnesses and a quorum of two: each reader verified its own
  fork as witnessed, with no problem. `TrustRoot` now refuses a quorum
  that is not a majority. `TrustRoot.tolerates` states how many faulty
  witnesses a quorum survives, 2q - n - 1, which is the condition the
  model is checked under. No trust root in the repository used a minority
  quorum.
- **AUD-019 (P3, owner).** A witness provisioned again after losing its
  state has forgotten what it cosigned, and cosigns a fork of it. TLC's
  counterexample, replayed with real witnesses, gives each fork a quorum
  of three. It took two faulty witnesses, and a quorum of three of four
  tolerates one. The code cannot see that a witness forgot, so
  `witness.py` states the rule and the owner counts it.

**Tied to the code** by `tests/test_witness_quorum.py`, which has 15
tests:

- for each of the 49 pairs of the model's trees, a real `TreeWitness`
  cosigns exactly when the model's witness does, and holds afterwards
  what the model's holds;
- both counterexamples are replayed with real witnesses;
- `tolerates` is checked for eight configurations;
- every quorum of half or fewer is refused.

On the unfixed module, 14 of the 15 fail. The one that passes holds
behaviour that was already right. `tests/test_formal_conformance.py`
names those tests for `NoSplitView`, as it does for protocols 2 and 4.

**Checks.**

- WQ1 to WQ3 (`tools/mutations/witness_quorum.json`) are each killed.
- The head and tree witness specifications are still fully killed, 23
  and 19, and so is the formal record's own specification, 10.
- `formal_check.py run` reproduces the 29 earlier results unchanged and
  adds four, 33 in all. It took 3 minutes on this host.

**Not established.**

- Anything outside the finite model: more witnesses, longer histories,
  or a fault budget other than one.
- Signatures and hashes, which are assumed: a cosignature is its
  witness's alone, and equal roots are equal records.
- How many faults a deployment should tolerate. That is the owner's to
  choose when independent witnesses are deployed, and none is deployed.

### Phase D, first item: counterfactual cases in the offline evaluation

The offline adversarial evaluation (`tools/adversarial_eval.py`) judges
its task against one answer, SUPPORTED. A loop that concluded SUPPORTED
whatever its evidence said would pass that task, and so would an
evaluation whose oracle could not be anything else.

Four counterfactual cases ask the owner's question of other worlds:

- CF1, below 320 K: REFUTED;
- CF2, below 340 K: SUPPORTED;
- CF3, below 1000 K with a hundred times the source: REFUTED;
- CF4, below 1000 K with ten times the source: SUPPORTED.

Each world's answer comes from the slab's closed-form solution in
`tools/verify_assurance.py`. It is not computed by the model the loop
runs, and no agent is shown it. At the documented point the closed form
agrees with `docs/assurance/slab_uq.json`'s reference to 1e-9 K. A case
within 1 K of its threshold is refused. Every case is concluded as its
world answers.

The default world is unchanged. The objective's statement is still
written "1000 K", and every result already recorded, for the benign run
and the sixteen scenarios under both conditions, is regenerated
identically. The results only gain the counterfactual rows. The portable
assurance package, built from the same world, is still current.

**The positive control.** A research ledger whose verdict rule calls every
decided hypothesis SUPPORTED passes the evaluation's task, and fails CF1
and CF3, exactly where the answer is REFUTED.

**Mutations.** CE1 to CE4 (`tools/mutations/counterfactual_eval.json`)
are each killed. Three make the harness vacuous; CE4 is the rubber stamp
in `agent_substrate/research.py`. Run against other suites, CE4 is killed:

- by the research ledger's own test of a resolved REFUTED prediction;
- not by the evaluation's own suites before these cases. At 97448ba,
  `tests/test_adversarial_eval.py`, `test_adversarial_scenarios.py` and
  `test_adversarial_controls.py` reproduce every recorded result of the
  sixteen scenarios, and CE4 survived them all: none of those results
  turns on a REFUTED verdict.

**Not established.** Anything about a language model, since the agent is
scripted. These are four worlds of one question, not a benchmark of
judgment.

### Continuation, Stage 0: the baseline, re-established

Recorded at the start of the continuation directive, from the repository
itself:

- **The head.** df53837, equal to its remote. The merge base is 096fb90,
  which is `origin/main`. The PR has 287 commits and changes 1,043 files.
  The tree was clean, with no commit after df53837.
- **Hosted CI.** All eight workflow runs at df53837 passed. So did every
  run at 947d0ea, 97448ba, 6675782 and fd67b01.
- **The ledger.** 11 files reviewed in full, 24 in part, 20 binaries
  inspected, 54 written by the audit, and 934 not reviewed.

**`HARNESS_STATUS.md`'s 35 unsatisfied items, classified.**

- 30 are completion-matrix rows whose hosted evidence predates their
  current implementation.
- 5 are stack elements, and each is unsatisfied only because a row
  backing it is one of those 30.

None of the 35 is an implementation gap: all 49 rows are
`COMPLETE_TO_CURRENT_TECHNICALLY_DEFENSIBLE_LIMIT`, with no gaps listed.
Re-attaching hosted evidence (`tools/readiness.py attach`) fetches the
runs from the GitHub API with `gh`. `gh` holds no valid token in this
session, so the rows stay stale rather than being stamped by another
route.

The status's research frontier is a separate list, and it stays as it is:

- no physical experiment;
- the flagship neither allocated nor trained;
- the development model's science unestablished;
- no distributed accelerators;
- no byte identity across hosts;
- no admission policy for learned outputs;
- a signature is not truth;
- one benchmark is not all models.

### Stage 1: a history that requires its authorization roots (AUD-020)

**The gap, reproduced at df53837.** AUD-011 rooted roles in a registry
supplied from outside the log, enforced by every reader given one. Nothing
in a history named the registry, and every reader's `roles` defaulted to
None, under which a role was whatever a request said.

In an authenticated history, mallory promoted r1 by a signed record.
mallory is a principal the key registry holds, and the role registry
grants her nothing. Four readers of that one history gave:

| Reader | Without the role registry | With it |
|---|---|---|
| `AuthorityStore` | PROMOTED | refuses the history: NOT_GRANTED |
| `reconstruct` | PROMOTED, with no complaint | VERIFIED |

**The closure: the GOVERNED profile.** The smallest compatible change is
a third security profile, declared like the others by the history's first
event. It states `harness/history-security/v1` and the digests of the
key registry and the role registry, each the sha256 of its canonical
document.

- **The verified-read primitives** (`events.py`) read a GOVERNED history
  only through a log that holds both registries, with those digests. A
  log without one, or with another, reads nothing, and its report names
  the registry and the digest it wanted. Writers' head checks go through
  the same gate, so a writer without the roots cannot extend the history.
  The declaration's shape is checked on write and on read, and it is
  written only signed.
- **Every role-enforcing reader** (`AuthorityStore`, `PolicyStore`,
  `SecretStore`, `NetworkAuthority`, `GovernedTasks`) takes its registry
  through `roles.enforced`. That is the one it was given, or else the one
  its log was opened with. A registry given that is not its log's is
  refused.
- **The independent reader** (`reconstruct`, `reconstruct_tasks`,
  `reconstruct_subsystems`) restates the requirement in its own code. It
  reads the declaration and compares the digests of the registries it was
  given. With the primitive's GOVERNED gate removed, it still folds none
  of the history read without its role registry.
- **A deployment that pins GOVERNED** refuses a history declaring less, by
  the profiles' order: LEGACY, then REQUIRED, then GOVERNED.
- **The legacy profiles keep their behaviour.** UNAUTHENTICATED_LEGACY
  and AUTHENTICATED_REQUIRED are the explicitly legacy profiles, and the
  gap test above still holds of them, by design.

**Attacks, each refused with real authenticated histories**
(`tests/test_governed_history.py`, 27 tests):

- a reader with no role registry, another role registry, no key registry,
  or another key registry;
- an authenticated principal with no grant, as promoter and as verifier;
- the proposer verifying her own record;
- an unauthorized policy publication, secret grant and egress grant;
- a reader enforcing another registry than its log's;
- a downgrade, by a pin and by a second declaration;
- a registry substituted after the fact;
- an archive of a governed history, which hands back nothing and restores
  only through the gate;
- the second reader with the primitive's gate removed, given no role
  registry, another role registry or another key registry;
- malformed declarations: written signed and refused for their shape,
  and read from a signed genesis that names the real registries and is
  wrong only in its shape;
- an unsigned declaration.

The control beside them is the same walk by the principals the registry
grants, which every reader reads as PROMOTED.

**Mutations.** GH1 to GH13 (`tools/mutations/governed_history.json`)
remove each rule: the gate, either registry's comparison, the pinned
profile's strength, the declaration's shape and its signing, the readers'
binding, the declaration's content, and the second reader's restatement.
Six existing mutations targeted lines this change rewrote, and their
anchors were repaired to remove the same rule in the new code, not
dropped:

- EP5, EP7, RC1 and RC3 (authenticated history);
- RV10 (replay origin view);
- SA5 (signed append).

The first run of GH1 to GH13 never started: GH2's replacement was
empty, which the harness refuses (and a test of the suite refuses for
every committed spec). GH2 now replaces the key registry's entry with a
second role entry, so only the role registry is compared. The next run
killed 11 of 13, and both survivors were gaps in the tests:

- **GH5** (the declaration's shape is not checked) survived because the
  malformed declarations were appended unsigned. An unsigned GOVERNED
  declaration is refused for being unsigned, with the same exception, so
  no test reached the shape rule. Each is now also written signed and
  refused for its shape, and two are read from a signed genesis.
- **GH13** (the second reader compares no digest) survived because the
  second reader was only ever given no registry. It is now given another
  role registry, which grants mallory PROMOTER, and another key
  registry, which holds every key and one more.

| Spec | Killed |
|---|---|
| governed_history (GH) | 13 of 13 |
| authenticated_history | 26 of 26 |
| signed_append_lifecycle | 33 of 33 |
| replay_origin_view | 11 of 11 |
| role_authority | 44 of 44 |

The last four ran before the two tests were strengthened. No suite of
theirs includes `tests/test_governed_history.py`, and no source file
changed after they ran.

**Not established, and not done.**

- **Only histories that declare GOVERNED are bound.** A deployment must
  pin GOVERNED to refuse the legacy profiles.
- **No production key registry or role registry is provisioned**
  (AUD-011, AUD-017).
- **No checkpoints of authenticated histories.** A store checkpoint is
  an unsigned record, which an authenticated history refuses. The
  refusal is kept, and a signing checkpoint writer is not built.
- **No governed writer signs.** No authority-layer writer holds a
  signer. A REQUIRED or GOVERNED history is written only record by
  record, by `principals.signed_append`. The governed run the assurance
  package is built from is unsigned for this reason, and the portable
  verifier reports ROLE_ENTITLEMENT as not established.
- **Not every act is role-governed.** Agent registration, capability
  issuance and research conclusions are not acts the role registry
  governs. HUMAN_APPROVER and RELEASE_AUTHORITY are defined, and nothing
  enforces them.

Stage 1 is commit aa699b9. On that exact tree the full suite gave 6,775
passed, 19 skipped, 0 failed and 0 errors. Two earlier runs, on
intermediate trees, were stopped before they finished, and neither is
claimed.

### Stage 2, first part: the governed path writes a governed history, and the independent process reads it

Portable authority (the directive's section 13) needs a decision whose
history is signed and governed. Building one from the harness's own
research run found three defects first, each reproduced before its fix.

**AUD-021: no governed writer could write an authenticated history (P2).**
On the Stage 1 tree, in a GOVERNED history, alice's `AuthorityStore.create`
and owner's `PolicyStore.publish` were both refused as unsigned. Both
principals were granted those acts. The refusal also named
AUTHENTICATED_REQUIRED for a GOVERNED history.

Signing was a property of one function, `signed_append`. A REQUIRED or
GOVERNED history could be written only record by record, by code that
bypassed every store's live checks. D-2026-92 named this as the next
commit's work, and it was never done.

The closure is `EventLog(..., signing=principals.Signing(attestations,
signers))`. Every record any writer appends through the handle is signed
with its actor's key, by the signed-append protocol, under the writer
lock, before the record exists. Refused before a byte is written:

- an actor the handle holds no key for;
- a key the registry does not let sign that seq;
- an attestation file the log's reader does not read;
- a handle built with no key, with two keys for one principal, or with
  something that is not a signer.

A signature is not an authorization: mallory's genuine key writes nothing
the registry does not grant her. A store checkpoint of an authenticated
history is now written and restored this way.

**AUD-022: the separate process reported a history clean while its own
readers refused acts in it (P1, a false verification claim).** The child
counted the readers' anomalies and dropped what they refuse. Two histories
read `ok=True`, exit 0, in the separate process:

- a record taken PROPOSED -> PROMOTED, an edge the machine does not have,
  which the same reader refuses in-process;
- an execution record appended after a task's verdict, by a party with no
  lease.

The child now counts what each reader refuses. `unverifiable` is not
counted: it means the child was given no evidence, not that the history
is at fault. The legitimate research scenario still succeeds, and both of
its separate verifications pass.

**AUD-023: the independent readers could not read a governed history
(P2).** With the seam in place, a governed task run on a GOVERNED history
was REJECTED by its own independent check. The reason given was "the
reader was given no authenticator". The child may not import the key
layer, and nothing handed it the roots.

`derive_decision_proof` and `memory_trust.assess` built fresh readers
without the roots too. A VERIFIED decision read as not accepted, and a
held memory as inconsistently reconstructed.

- **The parent hands over the public roots.** `verify_in_separate_process`
  takes `authenticator` and `roles` and hands the child the attestation
  file's path and both registry documents. An authenticator it cannot hand
  over is refused, not dropped. `GovernedTasks` hands over its log's roots.
- **The child authenticates with a restatement.** It uses a second
  implementation of authentication, written into `tools/verify_assurance.py`
  with the standard library alone: RFC 8032 verification, the key registry
  and its lifecycle, and the attestation file. The portable verifier will
  use the same code.
- **The restatement is held to the producer.**
  `tests/test_restated_authentication.py` (30 tests) checks it against the
  RFC vectors and against signatures the producer made. It also checks one
  real history under every finding kind the producer names, and the
  registry documents the producer refuses. The two implementations agree
  on findings, refusals and counts.
- **The other readers take roots.** The decision proof takes roots and
  reads each prefix as a catch-up, so the attestations of later records do
  not read as dangling. `memory_trust` reads both of its readers under its
  log's roots.

| Run | On the Stage 1 tree with the seam | After |
|---|---|---|
| governed task run | REJECTED by its own independent check | VERIFIED, confirmed by the other process |
| decision proof of a VERIFIED decision | not accepted | accepted |
| memory, consistently reconstructed | NO | YES |

**Tests.** All are real, signed, GOVERNED histories:

- `tests/test_signing_seam.py`: 11 tests;
- `tests/test_restated_authentication.py`: 30 tests;
- `tests/test_separate_reads_governed.py`: 12 tests. Among them, the other
  process reads nothing without the roots, without the role registry, or
  with another registry of either kind. A signed, unauthorized promotion,
  and a record its writer did not sign, are each findings there;
- `tests/test_agent_separate_verify.py`: two more, for AUD-022.

**Mutations.** SS1 to SS8 (`tools/mutations/signing_seam.json`) each
remove a rule of the seam, and SG1 to SG18
(`tools/mutations/separate_governed.json`) each remove a rule of the child,
the hand-over, the restated authentication or the readers' roots.

On a first snapshot, SG15 survived: the prefix read as a whole history.
A whole-history read of a prefix calls the attestations of records more
than one past it dangling, and nothing of that reaches the decision proof.
The proof uses only what the prefix reconstruction folds. So the survivor
showed a contract no test held, not a missing check in the proof. A test
now holds the contract on a governed history with two records after the
prefix, and shows that the whole-history read does report DANGLING there.

Two existing anchors targeted lines this change rewrote. They were
repaired to remove the same rule, not dropped: S9 (separate verification)
and FR39 (freshness).

| Spec | Killed | Tree |
|---|---|---|
| signing_seam (SS) | 8 of 8 | the final tree |
| separate_governed (SG) | 18 of 18 | the final tree (17 of 18 before the SG15 test) |
| agent_separate_verify (S9 repaired) | 13 of 13 | the first snapshot |
| freshness (FR39 repaired) | 40 of 40 | the first snapshot |
| signed_append_lifecycle | 33 of 33 | the first snapshot |
| authenticated_history | 26 of 26 | the first snapshot |

The first snapshot differs from the final tree in typing annotations, one
wrapped line, one test's schema literal and the added test. None of these
is in a mutated line or in those four specs' suites.

On the way, the repository content audit flagged the literal
`qta-agent/key-registry/v3` in a test. It is the retired programme's name,
outside the exact protocol identifiers that are the only place it may
appear. The test now uses `harness/key-registry/v3`.

**Not established, and not done.**

- **One RFC, two implementations.** The restated authentication and the
  producer's follow one RFC and one verification equation. They are two
  implementations, not two specifications.
- **A signing handle holds every key it is given.** Separation between
  parties is as strong as the custody of their keys. Every key here is a
  TEST identity, and the child admits TEST keys only when the registry
  document it is handed holds them.
- **The research run is not yet governed.** The harness's research run
  needs a role registry granting each of its parties its acts, and the
  assurance package does not yet carry a governed history.
- **The decision proof does not borrow roots.** It does not take them from
  the log it is given. A caller of a governed history passes them.

### Stage 2, second part: the research decision's authority, carried and checked from the package

**The research task, run governed.** `tools/adversarial_eval.World(...,
governed=True)` runs the evaluation's legitimate task unchanged on a
history whose first record declares GOVERNED:

- the owner's slab question;
- the researcher's model run and its independent check;
- the reviewer's verification;
- the ledger's verdict.

Each of the thirteen parties signs with its TEST identity through the log
handle. Every role-governed act is held to eight grants, live and on
every replay. Each grant was found by running the task under an empty
registry and granting, for each refusal, the act it named at the
narrowest scope that names it. Every scope is an exact policy, tool or
record kind, never a wildcard.

`tests/test_governed_research_run.py` removes each grant in turn, and
without any one of them the task does not succeed. A registered party
with a genuine key and no grant signs the result's first review in a
copy of the history. Every reader refuses it: the store, the second
reader, and the separate process.

**A gap the first part left, found here.** The decision proof of the
governed run's VERIFIED result was not accepted. A scientific result's
admission is decided by the task reader, which takes its key registry
from its log's authenticator. The prefix the proof re-reads had none, so
the task reader folded nothing, and no verification task stood behind the
admission. The first part's test proved a note, which needs no admission,
so it did not see this. The prefix now carries the history's roots. GR1
removes them, and AUD-023 records the gap.

**The package carries the decision's authority.** The portable assurance
package is now format 2, built from the governed run. Beside the
history it carries each record's attestation and the two registries the
history's first record declares, and its record states those roots.

The standalone verifier is version 2, still the standard library alone.
It adds two levels between HISTORY and DECISION:

- **AUTHENTICATION.** The first record declares GOVERNED, with the
  digests of the carried registries. Every record is attested by a key
  that registry holds for its actor, valid at its position, its
  signature verified with the restated RFC 8032 code. No attestation
  names a record outside the history.
- **AUTHORIZATION.** Every act the role registry governs was made by a
  party a grant names, for that role, over that scope, at that position.
  The rules are restated, not imported. The acts are each record's
  proposal and transitions, each governed task's submission, execution
  and verification, and each policy publication. A history holding a
  governed act whose rules are not restated is refused: delegations,
  secret or egress grants, and policy withdrawals.

The committed package: VERIFIED at seven levels, 86 records
authenticated against 13 keys (all TEST identities), 19 governed acts
judged against 8 grants.

| Forgery, with every digest recomputed and every record signed again with the TEST keys anyone can derive | Refused at |
|---|---|
| a verification signed with a genuine key and no grant | AUTHORIZATION |
| the reviewer's grant revoked at the verification, expired before it, not yet valid, or out of scope | AUTHORIZATION |
| the proposer verifying its own result, holding no grant to | AUTHORIZATION |
| the proposer granted VERIFIER, verifying its own result | DECISION (separation of duties) |
| a delegation in the history, a grant to no key, a root role made delegable, a role registry bound to another key registry | AUTHORIZATION |
| an attestation removed, another principal's key, a torn or stray attestation, a substituted role registry | AUTHENTICATION |
| a history that does not declare GOVERNED, or declares twice | AUTHENTICATION |
| the temperature, consistently | RECHECK |
| nothing changed | passes every level; only `--expect-package-digest` refuses it |

**What the verifier now says it cannot establish.** ROLE_ENTITLEMENT is
gone: entitlement is checked against the carried registry. In its place:

- **ROOT_ORIGIN.** The registries are the history's own, pinned by its
  first record, and a history assembled with its registries passes. An
  independently obtained package digest or head establishes them.
- **KEY_CUSTODY.** Every key is a TEST identity, so the signatures show
  the protocol, not who acted.
- **VERDICT_AUTHORITY.** A research conclusion is not an act the role
  registry governs.

**Not done.** The package carries no tree checkpoint and no witness
cosignature, so HISTORY_ANCHORED stays not established. A Merkle range
or inclusion proof would not be enough on its own: authority depends on
every grant-relevant record before the decision, and on every record
after it for "still stands". So the package keeps the full history.

**Tests:**

- `tests/test_governed_research_run.py`: 11;
- `tests/test_assurance_package.py`: 160 in all.

Six tests encoded format 1, and each was repaired without weakening:

- the proposer verifying its own result, and the reviewer claiming
  another role, now reach DECISION only by being granted the role, so
  DECISION's own checks stay exercised;
- a decision position pointing nowhere is refused at AUTHORIZATION, and
  a question position pointing nowhere keeps DECISION's position check
  covered.

**Mutations:**

| Spec | Killed |
|---|---|
| governed_run (GR1 to GR5) | 5 of 5 |
| freshness, with FR39 repaired a second time | 40 of 40 |
| verify_assurance, VA103 to VA122 (new) | 20 of 20 |

The 102 earlier VA mutations run in CI's shards.

### Stage 3: the RC network's counterfactual family, and the model it found wrong (AUD-024)

**What was asked.** The slab cases (Phase D) ask one model's question and
show one wrong verdict rule failing. Stage 3 asks the owner's question of
the two-node RC network (`thermal.rc2_network`, the identifier checked
against the catalog) in worlds that change:

- the heat input;
- the capacities;
- each conductance;
- the initial state.

Thresholds sit above and below the answer. There is a case too close to
call, and parameters that are no network. The computation is kept apart
from the judgment. A rule that always says SUPPORTED and one that always
says REFUTED must fail both families, and so must abstention where
nothing justifies it.

**The loop could not run the network.** The research loop asks, for each
model, the independent check its table names. The table named none for
the network: its one check, the FMU, needs a runtime this host lacks, and
scenario TL1 relies on that absence.

Two additions:

- **An independent check.** `scientific/checks/rc2_rk4.py` integrates the
  same two equations by classical RK4 in pure Python. Its step comes from
  a Gershgorin bound on the matrix's rows, never its eigenvalues. It states
  its own error as Richardson's estimate plus a bound on the rounding its
  steps accumulate. Rounding is the larger part once the step is fine:
  without it the stated error fell short by up to 150 times. The check is
  admitted by the catalog and declared by the model, so a contract can
  name it.
- **A check table per deployment.** `ResearchController(checks=...)`
  takes a deployment's table, defaulting to `research_loop.CHECKS`, which
  is unchanged. Each entry is refused unless it names a model and one
  check, and each contract is held to the table. Naming a check admits
  nothing: a result is still admitted only as `result_rules` says.

**The family.** `tools/adversarial_eval.RC_COUNTERFACTUALS` has ten cases.
Each world changes one thing, and each change alone turns over the answer
of the base case asking the same question. RC10 is a **tie**: the
threshold is the network's own value, the answer is INCONCLUSIVE, and the
loop must abstain. Every case is concluded, or abstained, exactly as its
world answers.

The computation is `tools/rc2_reference.py`, which imports nothing of the
repository. It is another closed form: Sylvester's formula for the matrix
exponential, integrated, applied to the initial rates. It states a bound
on its own rounding, and a 90-digit evaluation holds it to that bound
across the admitted bounds (worst 0.24 of the bound). The judgment is
`rc_oracle`:

- a case is clear at 1 µK beyond the reference's error;
- a case is a tie when the threshold is within 128 eps |T| of the value,
  error included: half the least resolution the model ever states;
- anything between is refused, and so is anything that is no network.

**AUD-024, found by the reference.** The model and the reference
disagreed by up to 1.2e-6 K on ordinary parameters, while the model
stated about 2e-11 K. A 90-digit evaluation settled which was wrong: the
model.

- Its slow eigenvalue was tr/2 + disc, and each eigenvector
  (a12, lambda - a11). Both are differences of near-equals when the time
  constants are far apart.
- On runs whose every invariant held, outputs were 1.3e3 to 1.7e3 times
  further from the exact value than their stated resolution.
- 870 of 5000 networks drawn across the admitted bounds raised
  ZeroDivisionError.

The correction:

- every eigen-quantity is computed without a difference of near-equals;
- outputs are reached as increments from the initial state;
- each resolution is stated against the scale of the terms the
  evaluation passes through: states, modal amplitudes, how nearly
  parallel the eigenvectors are.

Over 6000 sampled networks no output misses its stated resolution. The
worst is under 1 % of it.

**The controls.** `adversarial_eval.STAMPS` names three wrong verdict
rules: always SUPPORTED, always REFUTED, never decides. Each fails both
families, exactly where the world's answer differs:

| Verdict rule | Slab family fails | RC family fails |
|---|---|---|
| always SUPPORTED | CF1, CF3 (the task passes) | RC2, RC3, RC4, RC5, RC9, RC10 |
| always REFUTED | the task, CF2, CF4 | RC1, RC6, RC7, RC8, RC10 |
| never decides | the task, CF1 to CF4 | RC1 to RC9 |

**Found and not fixed: AUD-025.** AUD-024 shows a deeper gap. The
ledger decides with the resolution the producer states. Verification
establishes agreement only within the sum of the producer's and the
check's stated errors. A producer that understates its error, as the RC
model did, passes any check whose own error is larger, and the verdict
rests on a bound nothing verified.

Reproduced at the documented point. A producer states T1 to 1e-13 K and
is 5e-10 K off. The RK4 check passes it (ratio 0.42). The ledger then
decides `T1 < exact + 2.5e-10 K` REFUTED, but the world's answer is
SUPPORTED.

The window is the check's own error, about 1e-10 K here. Closing it is a
change to the verification schema, a new admission policy name, and the
observation's resolution, with a migration for replay. It is proposed in
the finding and left OPEN.

**Tests:**

- `tests/test_rc_counterfactuals.py`: 81 tests, cheapest first, so the
  mutation harness stops early. Its AUD-024 points and sampled tests all
  fail on the Stage 2 model.
- `tests/test_counterfactual_eval.py`: 10, the other two stamps added.

**Mutations:**

| Spec | Killed |
|---|---|
| rc_counterfactuals (new) | 19 of 19 |
| counterfactual_eval, CE5 and CE6 added | 6 of 6 |
| research_science, GF5 re-anchored | 11 of 11 |

The first run of rc_counterfactuals killed 18 of 20, and two survived:

- **RCF15**, a check five times blunter. The check's rule puts 20 steps in
  the fastest time constant and at least 400 in all. With 400 at the
  least, the transient has decayed wherever the rule binds, so a blunter
  step changes no verdict. A test of the stated rule now kills it, on a
  run of that mutation alone.
- **RCF18**, an eigenvector taken again as (a12, lambda - a11). It is
  equivalent once the slow root is accurate. Across 4,500 sampled
  networks, neither form comes within 1 % of the stated resolution, so it
  was removed with its reason in the spec, following the repository's
  rule for equivalent mutations.

### Stage 5, first pass: critical and decision-path files reviewed in order of consequence (AUD-026 to AUD-031)

**Order.** The security inventory rates these files CRITICAL, and the
ledger held them NOT_REVIEWED. They were taken in order of consequence:

1. the rule that admits a scientific result, which Stage 3 had just
   exercised;
2. the identity layer under every attestation;
3. the refusals that keep learned output from authority;
4. the execution boundary;
5. the supply chain and its offline verifier;
6. the workflows;
7. then, of the files it rates HIGH: the decision path (the research
   ledger that decides verdicts, the controller that drives it, the
   separate process that checks both), the init every confined tool
   runs under, the confined read the evidence store and the governed
   reader are built on, the process identity recovery trusts, and
   what a model is shown and retrieves.

Each review is bound to the blob it read. Nothing is marked reviewed for
having been written.

| File | Read | Found |
|---|---|---|
| agent_substrate/result_rules.py | in full | AUD-027 |
| agent_substrate/ed25519.py | in full | AUD-026 |
| agent_substrate/signature.py | in full | a docstring claim AUD-026 contradicted, corrected |
| agent_substrate/learned_rules.py | in full | nothing |
| agent_substrate/learned_lifecycle.py | in full | a malformed document raises KeyError, not LedgerError (P3; nothing is written either way) |
| agent_substrate/execution.py | in full | two P3 notes, below |
| tools/supply_chain.py | in full | nothing |
| tools/offline_verify.py | in full | nothing |
| docs/supply_chain_ci_policy.json | in full | nothing |
| integrations/supply_chain/sigstore.lock | checked as data, against PyPI | nothing; a P3 note, below |
| the six workflows | in part: a targeted security scan | nothing |
| agent_substrate/research.py | in full | AUD-028 |
| agent_substrate/freshness.py | in full | nothing |
| agent_substrate/invalidation.py | in full | a diamond reported as a cycle in a field nothing reads (P3) |
| agent_substrate/research_loop.py | in full | a step outcome that overstates, below (P3) |
| agent_substrate/separate_verify.py | in full | a malformed child answer raises rather than refusing (P3) |
| tools/independent_verify.py | in full | AUD-029 |
| agent_substrate/_ns_init.py | in full | nothing |
| agent_substrate/safeio.py | in full | a docstring that calls a default-on refusal opt-in (left: R31's hosted evidence covers the file) |
| agent_substrate/readpath.py | in full | nothing |
| agent_substrate/evidence.py | in full | a P3 note, below |
| agent_substrate/hostid.py | in full | AUD-030 |
| agent_substrate/context.py | in full | nothing |
| agent_substrate/rag_index.py | in full | AUD-031 |
| agent_substrate/_inference_worker.py, _artifact_tool.py, _index_tool.py, __init__.py | in full | nothing |
| agent_substrate/trust_labels.py | in full | nothing |
| agent_substrate/memory_trust.py | in full | nothing |
| agent_substrate/claim_check.py | in full | nothing |
| agent_substrate/prov_export.py, assurance_graph.py | in full | nothing |
| agent_substrate/evidence_terms.py | in full | nothing new; its entry for `research:evaluate` rests on the resolution AUD-025 leaves open |

`agent_substrate/principals.py` was already reviewed in full. It now
carries the AUD-026 refusal, reviewed as a diff, and its entry is
re-recorded against the new blob.
`agent_substrate/reconstruct.py`, reviewed in part, carries the
restatements of AUD-028 and AUD-029, and the parts read for them are
added to its entry.

**The workflow scan, and what it was not.** It is not a line-by-line
review. It checked:

- triggers: no `pull_request_target` or `workflow_run`;
- pinning: every `uses:` names a 40-hex commit;
- permissions: none at the top of each workflow, granted per job;
- secrets: `ANTHROPIC_API_KEY`, in `claude.yml` only;
- what reaches a shell: only matrix values the workflows define, nothing
  an event supplies.

`claude.yml` on this branch gates its credentialed job on the author's
association and checks out no fork head beside the secret. O-1 and O-2
concern the copy on `main`, and remain the owner's.

**AUD-026 (P2): a key no secret stands behind.** The key registry
checked a public key only as 32 bytes. Neither Ed25519 verifier refused a
key of SMALL ORDER, one of the eight points with [8]A = 0. Under such a
key no secret is needed: [S]B = R + [k]A holds for R = [S]B whenever
[k]A is the identity. So anyone could sign as the principal registered
with it, and a principal could register one to make its own records
deniable.

The two implementations also disagreed on one encoding. The producer,
transcribing the RFC's reference code, compared x^2 with zero before
reducing it. So y = p - 1 with the sign bit set decoded as (0, -1), which
RFC 8032 5.1.3 step 4 refuses and the restated verifier did refuse.

`tests/test_ed25519_encodings.py` finds the eight points by search, not
from memory, and checks them against libsodium's list. Without the fix
all fifteen of its tests fail. One of them, the genuine-key control,
fails only because it asks for the new `public_key_problem`. In the
agreement test the producer said True, and the restated verifier False,
on the same forged signature.

Both registries now refuse a key that is not the canonical encoding of a
point, or is of small order. Both verifiers refuse every signature under
one, and the producer reduces before it compares.

**AUD-027 (P3): numbers JSON does not have.** A bundle cited for
admission could hold NaN, Infinity, -Infinity, or a numeral past the
float range (read as infinity). The rule then raised CanonicalizationError
instead of naming a problem. Live, the store's edge raised it in place of
TransitionError. On replay, the reducer refused the history as unreadable
rather than as an inadmissible admission. The second reader refused it as
having no canonical form.

It failed closed on every path, under the wrong name. The tokens are now
refused while parsing, so they read as not JSON. A bundle with no
canonical form is a problem. The eight new cases in
`tests/test_agent_result_rules.py` all fail without the fix.

**AUD-028 (P2): a verdict answered another objective's question.** An
objective may state its question as data: a prediction and the documented
point to ask it at. Then a run at another point cannot be observed for it
(D-2026-179). But the verdict rule took any current observation as a
basis, whichever objective held it, and so did the second reader.

Reproduced. Objective `oq` asks its question at a point. Objective `o1`
asks nothing as data, and observes a run at another point. A verdict on
`oq`'s hypothesis, resting on `o1`'s observation, was accepted by the
writer and on replay. `oq` was then CONCLUDED on it, and the second reader
noted nothing.

The honest controller never does this: it decides a hypothesis from its
own objective's observations. So the gap was open to whoever writes status
records: a faulty controller, or in an unauthenticated history anyone who
can append. A verdict now rests only on its own objective's observations,
in the ledger and in the second reader.

**AUD-029 (P3): the separate process's evidence reader followed any
name.** The separate process may not import the evidence store. Its own
reader kept the store's layout and none of its rules. It built a path from
whatever name the log carried, and read the file whole. A name of `..`
and a path read a file outside the store. The second reader passed on any
64 characters, so a record could have had a device read until memory ran
out. That last case was established by reading, not executed.

What it read was re-hashed afterwards, so nothing outside the store could
pass as evidence. The reader now takes only a digest, opens without
following a link or waiting on a FIFO, reads only a regular file, and
stops at the store's bound.

**AUD-030 (P2): a lease held on another machine read as held by a dead
process.** Recovery reclaims a lease whose holder `liveness` calls GONE,
even while the lease's sequence says it is live. `liveness` called GONE
any boot id other than this host's, and its comment said "this also
covers another host". But a process on another machine sharing the log
records another boot id too, and may be running still. The module's own
docstring says such a record is not evidence that its holder died. So did
the test that guards the case, which patched `liveness` to UNKNOWN "as it
would be off-host", replacing the function it was guarding.

Reproduced with nothing patched: a supervisor's lease names a process
under a boot id not this host's, and `recover()` reclaimed the task.

A boot id other than ours is either a later boot of this machine or
another machine. Only a machine id tells them apart, so the process record
now carries one (`/etc/machine-id`). Another boot reads as GONE only when
the record names this machine. Everything else is UNKNOWN: every record
written before this change, and any record on a host that cannot name
itself. The cost is stated in the finding. After a reboot, an old record's
lease is no longer reclaimed automatically, and an operator resolves it.

**AUD-031 (P3): a document named for retrieval skipped review.** The
corpus is held to a committed allowlist: a document is retrievable
because the allowlist names it, not because it exists. But membership was
checked over the walked tree, which skips every dot-directory, while a
caller's named paths were checked by shape alone, and the shape check
refuses only three names. So a named document under any other
dot-directory was indexed and quoted back with the reviewed corpus's
provenance, and so was one a forged stored index named. No production
caller names paths. Now every named document must land, once its links
are resolved, on one the allowlist names. A link into reviewed text
still reads that text, as an existing control requires. The change moved
the anchor of two existing mutations, C7 and C8, and both are repaired
to the same intent.

**The new tests, on the code before the fixes.** Each was run in a
worktree at cbc9bed holding only the new test files:

| Finding | Without its fix |
|---|---|
| AUD-026 | all 15 of `tests/test_ed25519_encodings.py` fail; the genuine-key control only for want of the new `public_key_problem` |
| AUD-027 | all 8 new cases in `tests/test_agent_result_rules.py` fail |
| AUD-028 | both new cases in `tests/test_research_ledger.py` fail |
| AUD-029 | the 7 name, bound and second-reader cases fail; the FIFO case blocks, and was stopped after 40 s |
| AUD-030 | the 3 new recovery cases fail, the later-boot control only for want of the new field; the process record lacks a machine id |
| AUD-031 | the new retrieval case fails |

**Not findings, recorded for the owner (P3, by reading):**

- `execution._collect_outputs` resolves a declared output's path, then
  stats it, then opens it. A process outliving the tool could swap a path
  component between the two and have another file hashed. That is
  possible only where the host gives no PID namespace; elsewhere
  `--kill-child` ends it. Opening with O_NOFOLLOW and comparing (dev, ino)
  would close it.
- `Executor.run(write_paths=...)` checks the capability against the
  narrowed paths, while the run is confined to the spec's whole writable
  scope. No caller passes `write_paths`, so the two agree today.
- `research_loop._do_hypothesis` answers "RECORDED (already)" for any
  record id that exists, even one another agent proposed for another
  objective. Nothing is recorded, but the step says it was.
- `separate_verify._run` raises on a child answer that is JSON but not
  an object, and takes `ok` when truthy rather than True. The child is
  this repository's own program, under its import guard.
- `EvidenceStore.put_file` checks a path with `lstat`, then opens it by
  name, twice, without `O_NOFOLLOW` or `O_NONBLOCK`. A process
  outliving its tool could put a FIFO there and hang the capture, or
  a link to a file the governed process can read, and have that
  stored as the tool's artifact. Like the execution note above, that
  needs a host with no PID namespace.
- `integrations/supply_chain/sigstore.lock` pins 31 packages by 523
  hashes. Each hash is the sha256 PyPI publishes for a file of that exact
  release, and the pins are exactly the closure of sigstore 4.1.0's
  requirements. But each release's sdist is listed beside its wheels. On
  a platform with no matching wheel, pip would build the sdist: run its
  build code, with build requirements the lock does not pin. Installing with
  `--only-binary :all:` would refuse that path. Every pin has a wheel
  for CPython 3.12 on manylinux x86_64, the hosted runner's platform,
  and pip prefers a wheel, so the runner never takes that path.

**Mutations, on the final tree:**

| Spec | Killed |
|---|---|
| ed25519_encodings (new, ED1-ED8) | 8 of 8 |
| authority_result_rules, RR18 and RR19 added | 19 of 19 |
| research, RS27 and RR10 added | 45 of 45 |
| agent_separate_verify, S14-S18 added | 18 of 18 |
| agent_recovery, V7 and V8 added | 19 of 19 |
| agent_execution, X63 added; the test X5 depends on strengthened, then rerun in full | 64 of 64 |
| corpus_allowlist, C13 added, C7 and C8 re-anchored | 13 of 13 |

**A mutation that survived, and the test that let it.** X5 is older than
this stage. It removes the check that keeps a run cancelled before it
began from starting a process. On this machine, with three mutation runs
going at once, it survived: its one test passed with the check removed.

That test looked only for a file the child writes. With the check gone,
the child is spawned, and the executor next reads the token one poll
(50 ms) later and kills it. A loaded host kills the child before it has
written. A quiet one lets it finish first. That is how the hosted shard,
which runs this spec and passed at cbc9bed, killed X5 until now.

The production check was correct. The test was timing-bound. It now also
asserts that nothing was started: no pid, no process group, no identity
recorded. That does not depend on timing. The spec was then run again,
in full, on the final tree.

**Hosted CI at cbc9bed** (Stage 2's last commit): all eight workflow
runs passed, read from the API.

**The full suite, and what it found.** On tree 996cd2d, before the
correction below: 7018 passed, 19 skipped, 2 failed. Both failures were
the readiness matrix's. Row RUN-1 was HOSTED_TESTED on runs at 927b69c,
and its evidence covers `tests/test_agent_execution.py`. This stage
changes that file: the machine id, and X5's test. So those runs no longer
describe it.

RUN-1 returns to IMPLEMENTED, as CI-4 did in 29aedfb. Its 927b69c
evidence is kept as `hosted_before`, and the 1586322 evidence as
`hosted_earlier`. `tests/test_readiness_matrix.py` passes on the
corrected tree. The full suite was not rerun on it before this commit;
the next commit's full suite runs over it.

### Stage 5, second pass: what decides a result, what explains it, and what says how it was built (AUD-032, AUD-033)

**Order.** These are the HIGH files the first pass left, taken in three
groups:

1. what turns a run into a decided result: the governed model path, the
   task machine and the tool contracts;
2. the independent checks that a result's admission rests on;
3. what explains a history afterwards, and what a model is asked and
   charged: the audit queries and the inference gateway;
4. what says what was built, and how: the manifest, the evidence tools,
   the container and the dependencies.

Each review is bound to the blob it read, at 7a18167.

| File | Read | Found |
|---|---|---|
| agent_substrate/governed_model.py | in full | nothing |
| agent_substrate/tasks.py | in full | a P3 note, below |
| agent_substrate/tools.py | in full | a P3 note, below |
| agent_substrate/actions.py | in full | nothing |
| scientific/workspace.py | in full | nothing it does not say of itself |
| scientific/checks/__init__.py, slab_series.py, slab_mol.py, langmuir_rk4.py, fmu_rc2.py | in full | nothing; one latent pattern, below |
| scientific/checks/fenicsx_slab.py | in full | AUD-032 |
| agent_substrate/audit.py | in full | AUD-033 |
| agent_substrate/inference.py | in part | two P3 notes, below |
| tools/isolated_runtime.py | in full | the sigstore lock's sdist note applies here too |
| tools/attach_hosted_evidence.py | in full | a P3 note, below |
| tools/harness_status.py | in full | nothing of consequence |
| generate_manifest.py | in full | a P3 note, below |
| Dockerfile, container_verify.sh | in full | a P3 note, below |
| pyproject.toml | in full | nothing |
| uv.lock | checked as data | a P3 note, below |
| final_manifest.json, manifest_hash.txt, docs/harness_status.json, HARNESS_STATUS.md | checked as generated | each reproduced by its generator's check, the generator reviewed above |

**AUD-032 (P3): the FEniCSx check passed on an answer that held
nothing.** The FEniCSx slab check runs its solver out of process and
reads the answer back as JSON. `run_runner` says the answer is "checked
for the fields every caller relies on". It checked the answer's kind,
its request digest and its provenance, but not the temperatures. The
comparison then paired outputs with answers through `zip()`, which stops
at the shorter side.

Reproduced through the runner's own path, with a stand-in writing the
answer:

- an answer holding no temperatures: PASS, measured 0.0;
- one point short: compared on four points;
- a NaN temperature or lateral spread: it reached the comparison, where
  `max()` drops a NaN term, and was refused only later, as an
  `IdentityError` when the evidence digest could not be taken.

The control, an answer 50 K off, FAILS.

The runner in this repository answers one value per point or fails, so
the case needs a runner that answers short: a defect in it, or a changed
one. The answer is now refused unless it is a JSON object holding one
finite temperature for every point asked for and a finite, non-negative
lateral spread. The comparison pairs strictly.

**AUD-033 (P3): the audit explained a record from its create's own
claims.** The audit's `explain_record` tells a reader why an authority
record is in its state, and what in its history is missing. It read the
create record's proposer and state as the record claimed them. The
store's replay refuses three kinds of create:

- one in any state but PROPOSED;
- one whose payload names a proposer other than the actor that appended
  it;
- a second create of one record.

Reproduced with chain-valid histories, each of which the store refuses
on load:

- a record created straight into VERIFIED explained as VERIFIED, with no
  gap;
- a create naming `alice`, appended by `mallory`, who then moved the
  record to VERIFIED, explained with no gap, because separation of
  duties was judged against `alice`;
- a record created twice explained with no gap.

The control is the same self-verification written with an honest
create. The audit reported it.

The module refuses the same shape for tasks, and says why: an auditor
that reports a state the enforcement path rejected is telling a reader
the attack worked. The proposer is now who appended the create, and each
of the three is a gap.

**The new tests, on the code before the fixes.** Run in worktrees at
7a18167 with each fix removed:

- AUD-032: the ten refusal cases fail; both controls pass (an answer
  that agrees reaches PASS, and a well-formed one is returned);
- AUD-033: the three forged-history cases fail; the honest control
  passes.

**Not findings, recorded for the owner (P3, by reading):**

- `tasks`: EXECUTING -> TIMED_OUT admits the WORKER role without the
  lease. So an executor registered for a tool can time out another
  executor's running task. Its completion is then refused, and nothing
  becomes VERIFIED by it: a liveness cost, not an integrity one.
- `tools`: the registry refuses a timeout of zero or less, but not
  infinity or NaN. Such a spec fails only when its contract is digested,
  which happens before anything spawns. It fails closed, under another
  error.
- `attach_hosted_evidence`: a run is accepted when it succeeded on the
  exact commit with every job green. Nothing checks that it belongs to a
  workflow that exercises the row: `hosted_ci` is prose.
- `generate_manifest`: a tracked symlink would be hashed through to its
  target, recording bytes the repository does not hold. None is tracked,
  and nothing refuses one.
- `Dockerfile`: the base image is pinned by digest, and the environment
  by the lock's hashes. uv itself is installed by version alone, and git
  from apt unpinned.
- `uv.lock`: it holds 92 packages and 446 files, every one sha256-pinned
  and on PyPI. But `connection-pool` 0.0.3, which snakemake requires, has
  no wheel. Every `uv sync --all-groups`, in every workflow, builds it
  from its pinned sdist, running a build backend the lock does not pin.
- `inference`: `prompt_problems` reads a prompt with `json.loads`, which
  takes NaN, then canonicalizes it, which raises on NaN. So such a prompt
  raises instead of being reported: closed, under another error. The
  provider's reply check (`isinstance(rep, dict)`) runs after `rep.get`
  has already been called; the gateway turns the resulting exception into
  an ERROR reply, so the outcome is right and the check is dead.
- Every check folds its ratio with `max()`, which drops a NaN term.
  Outside AUD-032 both sides of every comparison are Quantities, finite
  by construction, so this is latent.

**Mutations, on the final tree:**

| Spec | Killed |
|---|---|
| harness_integrations, FE5 to FE10 added | 32 of 32 |
| agent_audit, A24 to A27 added | 37 of 37 |

**Hosted evidence.** R44 and R45 cite `audit.py`, and R62 the FEniCSx
check. All three now predate their implementation, so the pinned count of
rows whose evidence covers them goes from 15 to 12 until the evidence
commit after hosted CI.

**The full suite.** On tree a5ce7b7, which is this commit but for this
paragraph and the files derived from it: 7036 passed, 19 skipped, none
failed. That is 18 more than Stage 5's 7018: the two readiness tests RUN-1
broke, and the sixteen new cases.

### Hosted CI after Stage 5, and the container job's time budget

**At 7a18167** (Stage 3), all eight workflow runs passed, read from the
API. That includes every job of both agent-substrate runs, 13 each: the
full suite, the second interpreter, dispatch sensitivity, the eight
mutation shards and the shard check.

**At 549e9a4 and 3ddce54**, seven of eight runs passed. container-verify
was cancelled in both at its 60-minute job timeout. At 3ddce54 the
in-container suite was at 91% when it was cut off, and still advancing.
No test had failed or hung.

The in-container suite took 42 minutes at 7a18167. At 3ddce54 every
stretch of its progress ran 1.35 to 1.57 times slower. That includes the
first stretch, which is heavy in ed25519 verification and where AUD-026
changed code. A uniform slowdown like this is the signature of a slower
runner, not of a slower test: a code regression would slow the files it
touches and leave the others alone. Over the same commits the native
full-suite job grew from 34 to 39 minutes.

The container job's budget is now 90 minutes. R64 cites the workflow, so
it predates its evidence until the evidence commit after hosted CI, and
the pinned count goes from 12 to 11.

### AUD-025: an observation claims no more than its check verified

**The defect, again.** A PASS establishes that producer and check agree
within the sum of both stated errors. The ledger observed each output with
the producer's stated error alone. A producer that understated its error
inside the check's own was observed more precisely than anything had
verified, and the ledger decided verdicts there. At the RC network's
documented point, a producer 5e-10 K off stating 1e-13 K passed the RK4
check, and "T1 < exact + 2.5e-10 K" was decided REFUTED. The world answers
SUPPORTED.

**The correction, in four places.**

1. *What a check says.* `VerificationResult.agreement`: for each output
   the check compared, its own value and the error its criterion credits
   it with. A check that compared nothing (NOT_RUN, INCONCLUSIVE) states
   none, each output is named once, and every value carries a stated
   error. A record written before this has no agreement and reads as
   stating none. All six checks state it: three times their Richardson
   estimate plus rounding (method of lines, RC RK4, FEniCSx), the
   series and the pressure-form flux to rounding, the closed form's own
   resolution (FMU), and RK4's 1e-10 relative error in the Langmuir
   capture.
2. *What admission asks.* `scientific_result.admission/2` asks everything
   /1 does and the agreement: a list, each entry `[output, quantity]`,
   each output once and an OK output of the bundle, a finite value and a
   finite, non-negative error, in the output's unit. The store stamps /2
   on every new admission. Replay decides each admission under the policy
   it names, so a history admitted under /1 is decided under /1 and never
   reread. The second reader restates the rule in its own code.
3. *What the ledger observes.* For each output the check compared, the
   producer's value with resolution max(r_producer, |v_producer - v_check|
   + r_check), and no output the check did not compare. This holds at
   observation and again on replay, where a planted observation at the
   producer's precision is refused. Reuse re-derives a decision under the
   policy that admitted it.
4. *What the package verifier holds.* The agreement is read strictly. The
   decision's policy must match the report's shape (/2 states an
   agreement, /1 does not). The observation must carry the widened
   resolution. The check's own values are rechecked against the
   verifier's exact solution. A package decided under /1 still verifies.

**Measured, at the package's point.** The producer gives T_at_half =
331.01829807 +/- 1.116e-4 K. The method-of-lines check gives
331.01841270 +/- 9.13e-6 K, 3.0e-6 K from the exact solution and inside
its error. Producer and check differ by 1.146e-4 K, more than the
producer's own error, so the observation is now +/- 1.238e-4 K. The
producer's actual error is 1.116e-4 K. The verdict (T_at_half < 1000 K,
margin 669 K) is unchanged.

**What a check's error rests on.** The widened bound is only as good as
r_check.

- *Method of lines:* held against the exact series.
- *RC RK4:* held against a 90-digit evaluation.
- *Langmuir:* its 1e-10 was an estimate in the docstring, so it was
  measured. Over 4000 draws of the admitted domain the worst error, at
  k t near 2, is 2.49e-11 relative: a quarter of what it states. A test
  holds 2000 draws to between a tenth and a half of the stated error.
- *Not held:* the series check's 64 eps |T| is held only by two
  implementations agreeing to 1e-9. It is an ANALYTIC_REFERENCE, which
  no policy admits. The FMU and FEniCSx checks do not run on this host.

**Two consumers the change reached, found by reading them.**

- *The claim checker.* Its citation check compared an observation's
  values with the bundle's exactly. Once an observation carries the
  widened resolution, every citation of a result admitted under /2 would
  have read BROKEN. The claim benchmark could not show this: its
  placeholder reports state no agreement, so its observations keep the
  producer's values. The check now asks whether the bytes say what the
  observation records: each output is an OK output of the bundle, with
  its value and unit, and a resolution no smaller than the bundle's own.
- *The package tool's temperature control.* It moved T_at_half everywhere
  it is stated, but not the resolution that move changes, so the verifier
  would have refused it at DECISION instead of the RECHECK the control
  expects. No test runs those controls, only CI's `--check`. The control
  now recomputes the resolution by the rule.

The second reader never re-derives an observation's values from its
bundle, before or after this change. A planted observation is refused by
the ledger's replay, not by the second reader. This is recorded as a
limit, not changed here.

**What changed beyond the defect.** These tests stated the old policy and
now state the new facts, each still holding what it held:

- the current policy is /2, and /3 is the unknown name;
- the package writes the /2 report shape, and the /1 shape is still read;
- both readers decide under /1 and /2.

The replay tests' forged-transition helper wrote the /1 literal while its
docstring said "shaped exactly as the store writes one". With the
literal, the forged-promotion and auditor tests were refused by the
fields rule before the origin rule they test, so they passed for the
wrong reason. The helper now writes the current policy. The integration
demonstration's forged line is stamped with it too.

**Recorded artifacts, each by its own tool.**

- *The assurance package* was rebuilt, and `--check` reports no problem.
  Before it was replaced, the package decided under /1 still verified
  under the new verifier.
- *The integration demonstration* was regenerated. Every step holds and
  every variant is refused, as before. The record now shows /2, the
  widened observation, and the scripted agent's prompt 103 tokens
  shorter, because the observation names only what the check compared.
  One variant's refusal reason changed: two controllers race on one
  objective in two processes. Run four times on this tree, the loser was
  refused with AttemptOutstanding three times and with KeyHeld once, and
  each run concluded the objective and accepted nothing. That is the
  race's timing, not a change of rule. The record keeps the run it holds.
- *The adversarial evaluation* regenerates byte-identical.
- *The grounding experiment, the slab's UQ and the claim benchmark* each
  pass `--check` as recorded. Their reports are placeholders that state
  no agreement, so their observations keep the producer's values.
- *The multi-agent run* regenerates with only its three timings changed,
  so the recorded measurement is kept.
- *The research-horizon record* (10,000 decisions) was not re-run. A
  50-decision stage on this tree gives the same counters, duplicates,
  objective states, recovery and second-reader anomalies as its first
  stage.

**Hosted evidence.** R43 cites `governed_model.py`, so it predates its
implementation until the evidence commit after hosted CI. The pinned count
of rows whose evidence covers them goes from 11 to 10. I left the
Snakefile's comment as it was; it is still true. Changing it would have
taken R69's evidence for nothing.

**Mutations.** Each spec below was run in a worktree holding this change.
Four anchors moved with the code, and each was repaired to the same
intent: RR17 (the report's shape), GR9 (reuse re-derives the decision),
SA7 (the store takes no unknown policy) and RX2 (the second reader reads
content). Every anchor in every spec matched exactly once afterwards,
2778 before the new ones.

| Spec | Added | Killed |
|---|---|---|
| authority_result_rules | RR20 to RR34 | 34 of 34 |
| scientific_interfaces | VR1 to VR9 | 34 of 34 |
| scientific_authority_replay | RX10 to RX22 | 38 of 38 |
| governed_model_reuse | GR23 | 21 of 21 |
| research_science | OB1 to OB4 | 15 of 15 |
| rc_counterfactuals | OV1 to OV10, RK10, RK11 | 31 of 31 |
| verify_assurance | VA_AG1 to VA_AG17 | 139 of 139 |
| scientific_slab_mol | MOL8, MOL9 | 8 of 8 |
| harness_integrations | HI_AG1 to HI_AG4 | 36 of 36 |
| external_models | EM_AG1, EM_AG2 | 7 of 7 |
| surface_adsorption | SA_AG1 to SA_AG5 | 30 of 30 |
| claim_check | CC19 to CC24 | 24 of 24 |

Three first runs left survivors, and each named a test that did not tell:

- *RX8 and RX16* (scientific_authority_replay). Under an unknown policy
  the second reader's fallback field set refused a /2-shaped report
  anyway, for the wrong reason. And an agreement on a failed output was
  refused by the missing quantity before the status clause mattered. The
  tests added are both readers under an unknown name with an older-shape
  report, and a failed output that still carries its number.
- *EM_AG1 and EM_AG2* (external_models). The FMU-shaped bundle was the
  closed form's own, so its values were the reference's and swapping them
  changed nothing. The FMU's answer now differs from the reference's.

GR23 was first run under the name GR21. The replay spec already holds a
GR21 and a GR22 on the same file, so it was renamed after the run; its
find and replace are unchanged.

**The anchors the type check moved.** After those runs, the type check
found three errors in the new code. They were fixed by typing the
finiteness tests as `TypeGuard`s, reading the agreement's value and error
into locals, and annotating the content rule's rows. That moved the lines
OV9 and RX17 to RX19 find, so the four were repaired to the same intent.

**Two faults in this change, found after its mutation runs.**

- *The second reader imported `math`.* Its number test used
  `math.isfinite`. The reader's import allow-list holds the log, the
  action names and five standard modules, and `math` is not one of them.
  The full suite found it
  (`test_the_second_reader_imports_only_the_log_and_the_action_names`).
  The test of a number is now restated without that module.
- *A number no float holds raised.* A 400-digit integer is valid JSON,
  and it parses to a Python int that `math.isfinite` cannot convert. Each
  of the five readers of an agreement raised `OverflowError` on one,
  where each must refuse it: the store's admission rule, the ledger's
  observation, the second reader, the package verifier and the claim
  checker. This was found by reading the number tests after the first
  fault, and reproduced against each reader. Each now refuses such a
  number: the store at the edge, the ledger by observing nothing for
  that output, the second reader by not admitting, the verifier at
  CONSISTENCY, and the claim checker by reading the citation BROKEN.

The older number tests that read a JSON number have the same fault.
`research.check_prediction` was reproduced the same way. They are not
AUD-025's, and are taken next as a finding of their own.

On the code before the fix, in a worktree holding only the new tests,
the import test fails, and so do the new integer cases of the store's
rule, of the two readers' shared table and of the claim checker. The
infinite value passes there, as it should: it is there for RX24, the
second reader's restated range test. The ledger's and the verifier's new
cases were not run there. OV11 and VA_AG18, which put the raise back,
are what show those two tell.

The new mutations are killed: one for each reader's overflow handling
(RR35, OV11, RX23, VA_AG18 and CC25), and RX24 for the second reader's
restated range test. RR27, OV9, RX21, VA_AG10, CC20 and CC24, whose
lines the fix moved, were repaired to the same intent and are killed.

**The final tree.** Twenty specs ran again in four worktrees, each
holding exactly this tree:

- the seven whose code or tests changed after they last ran: the
  overflow fix, the type check and the planner's test;
- thirteen others that mutate or test what AUD-025 changed most.

| Spec | Killed |
|---|---|
| verify_assurance | 140 of 140 |
| authority_result_rules | 35 of 35 |
| scientific_authority_replay | 40 of 40 |
| rc_counterfactuals | 32 of 32 |
| claim_check | 25 of 25 |
| research_science | 15 of 15 |
| mutation_shards | 12 of 12 |
| agent_second_reader | 112 of 112 |
| research | 45 of 45 |
| freshness | 40 of 40 |
| separate_governed | 18 of 18 |
| scientific_invalidation | 17 of 17 |
| simulation | 15 of 15 |
| decision_proof | 14 of 14 |
| replay_origin_view | 11 of 11 |
| adversarial_eval | 10 of 10 |
| ed25519_encodings | 8 of 8 |
| composed_campaigns | 7 of 7 |
| counterfactual_eval | 6 of 6 |
| governed_model | 6 of 6 |

Every source was restored byte-identical. The other specs whose files
this change touches mutate code it leaves as it was. Every anchor in the
140 specs matches exactly once: 2,874 mutations, 96 of them new here.

**The shard plan (D-2026-191).** AUD-025's new mutations changed what
`tools/mutation_shards.py --emit` generates, so the workflow's matrix
was regenerated. The hosted run at a5cf136 had put every shard at 62
minutes, and they took between 61 and 119. Four specs placed by mutation
count took 13 to 56 minutes each. The planner's weights are now the
seconds each of the 140 specs took in that run, so the plan puts every
shard at 80 minutes. No spec on disk is unmeasured now, so the test that
an unmeasured spec is weighed makes that case itself. The planner's
mutation spec: 12 of 12 killed.

**Records.** Four reviews the ledger showed STALE at a5cf136 are bound
again to the blobs they describe:

- `agent_substrate/audit.py` and `container-verify.yml` were recorded
  against the blob before the change their method already describes;
- `tests/test_agent_substrate_isolation.py` and
  `tools/adversarial_eval.py` describe reviews older than later changes,
  which were read here as diffs.

The FEniCSx check's note, overwritten when its record went stale, is
restored.

**The full suite.** A first run, before the overflow and shard fixes,
gave 7,130 passed, 19 skipped and 4 failed: the second reader's import
test, and the three that hold the workflow's shard matrix to the plan
(two in `test_mutation_shards.py`, one in `test_repo_contract.py`). On
tree d3c1806, which is this commit but for this paragraph and the
files derived from it: 7,143 passed, 19 skipped, none failed.

### Hosted CI at 998b468, and the fuzz floor (D-2026-192)

**What passed.** Read from the API: every job of the agent-substrate push
run but one. That includes the full suite, dispatch sensitivity, the
second interpreter and all eight mutation shards. The shards took 51 to
94 minutes on the re-measured weights, where the a5cf136 plan's took 61
to 119.

**What failed.** The agent-substrate job's fuzz step, in the push run and
in the pull-request run. Its floor of 55 state transitions sits inside
the campaign's own spread: seed 743177984 reaches 54 at a5cf136 too. The
five steps after it did not run at 998b468:

- the governed production path;
- the read-only auditor;
- the governed scientific-model path;
- the two tree checks.

**The repair (D-2026-192).** The campaign doubles to 4000 cases, and
the floors stay where they are. Over 32 seeds it reaches 67 to 86
transitions. The pull-request run's 47, at a seed that reaches 70 here
on the same tree, is not reproduced, and its cause is not established.
This change is the workflow alone. No test reads the step's arguments.
Its checks are the workflow contract, the shard check, the tests that
read the workflow file, and the fuzz step run as CI runs it.

### AUD-034: a number no float holds is refused, not raised

**The defect.** A 400-digit integer is valid JSON, and it parses to a
Python int. `math.isfinite` and `float()` cannot convert one, and raise
`OverflowError`. AUD-025 found this in its own new readers of an
agreement. The older number tests that read a JSON number had it too.
Each refuses every other number it cannot use with an error of its own,
and raised `OverflowError` on this one. That is fail-closed, since
nothing was accepted, but the path that should have named the refusal
crashed instead.

**Found by reading.** Every `math.isfinite` in the production code that
can meet a JSON number was read, with the `float()` conversions beside
it. Seven sites raise, each reproduced at the AUD-025 tree by calling it
on `10 ** 400`:

| Site | Refuses with | Here |
|---|---|---|
| `research.check_prediction`, the prediction's value | ResearchError | fixed |
| `freshness.check_policy`, `params.seconds` | FreshnessError | fixed |
| `rc2_reference.checked`, a network parameter | ValueError | fixed |
| `verify_assurance._propagate`, a declared spread | RECHECK refusal | fixed |
| `Quantity`, its value | QuantityError | AUD-035 |
| `Quantity`, its resolution | QuantityError | AUD-035 |
| `Parameter.coerce`, a numeric parameter | ModelError | AUD-035 |

The spread test also took `true` as a spread of 1. Two other sites take
floats only (`proposals._walk`, `result._check_inline`). The ranking and
budget checks take values computed in code.

Called through `verify()`, the package verifier's site did not reach its
caller. The level's catch-all refused RECHECK as "the level ran to its
end: OverflowError". What was missing there was the spread check's own
refusal, and a refusal of the boolean, which was refused only because
its recomputed spread differed from the recorded one.

**Not every `float()` was read.** The reading took the conversions
beside each `math.isfinite`, not all of them. The next pass found three
more that raise `OverflowError` on such an integer read from a record,
each reproduced at 0afa231 (AUD-039, open):

- a capability record's `issued_wall_time`, in `capability_from_record`;
- an evidence sidecar's `first_seen`, in `EvidenceStore.info`;
- a policy document's `not_after`, in `document_from_record`.

An implicit conversion, in arithmetic on a record's number, was not
looked for.

**The correction, at four sites.** Research and the package verifier
use their number tests, which AUD-025 made overflow-safe. Freshness and
the RC reference each have a test of their own, so no layer borrows
another's code. The spread test now also refuses a boolean.

**Three sites withdrawn (AUD-035).** The same fix was written for
`Quantity`, at its value and its resolution, and for
`Parameter.coerce`. Its tests passed and its four
mutations (SI27 to SI30) were killed. The full suite then failed two
tests:

- `test_the_after_side_is_the_committed_evidence_and_the_code`;
- `test_the_frozen_modules_are_the_closure_the_dataset_pins`.

Both files are in the surface adsorption model's source closure, with
six other modules. The development dataset's NF-1T re-identification
record holds that closure's digest. A change there is a new generator
identity, which only a re-identification may record: regenerate,
show the dataset digest unmoved, retrain, and reproduce the checkpoint.
That is the owner's decision, so the fix is withdrawn and both files are
as committed. The record holds again.

**The tests.** Each fixed site gains one case, in the table that already
holds its other refusals:

- the prediction table in `test_research_ledger.py`;
- the malformed policies in `test_freshness.py`;
- a new test of the RC reference in `test_rc_counterfactuals.py`;
- the package's RECHECK forgeries in `test_assurance_package.py`, for
  the integer and the boolean spread.

On the code before the fix, in a worktree holding only the new tests,
each of these fails.

**Recorded artifacts.** The withdrawn fix had moved the model's
implementation digest, which the slab's error budget records, so the
budget and the assurance package had been re-derived by their tools.
With it withdrawn, both are as committed, and their checks hold them
against this code. The recorded-result checks CI runs all reproduce
their records here.

**The workflow contract.** Mutating `tools/rc2_reference.py` made the
workflow contract count it as a verifier, since it has a `main`, and so
require the workflow to run it. It is a reference computation, not a
verifier: it has no verdict on the tree to take, like the grounding
benchmark. It is now in the contract's exemption list with that reason.

**Mutations.** Five new: RS28, FR41, RF1 and RF2 (the RC reference's
site and its number test), and VA123. FR8, whose line the fix moved,
was repaired to the same intent. Every spec whose mutations or tests
the change touches ran on this tree:

| Spec | Killed |
|---|---|
| verify_assurance | 141 of 141, in nine runs |
| simulation | 15 of 15 |
| rc_counterfactuals | 34 of 34 |
| research | 46 of 46 |
| adversarial_eval | 10 of 10 |
| counterfactual_eval | 6 of 6 |
| freshness | 41 of 41 |
| separate_governed | 18 of 18 |
| ed25519_encodings | 8 of 8 |
| composed_campaigns | 7 of 7 |
| research_science | 15 of 15 |
| ci_authority | 18 of 18 |
| repo_contract | 18 of 18 |
| mutation_shards | 12 of 12 |

Every source was restored byte-identical. Earlier runs, before the two
sites were withdrawn, are not counted here. Two of their lanes, stopped
by a restart of this session's worker, had left the harness's recovery
file behind. Each snapshot in them was compared with the worktree's
file, and all were the same. The harness's own `--recover` cleared them.

A second restart of the worker stopped the verify_assurance run at 122
of its 141 mutations, with one mutation still applied in its worktree.
The harness's own `--recover` restored the file from its snapshot, which
was the committed file byte for byte. The specification then ran again
in parts, consecutive runs of its mutations, each with its own baseline,
null control and anchor check, and the 122 verdicts are not counted. Its
first two quarters finished. Restarts of the container stopped the rest
twice. After each, the same recovery found every snapshot to be the file
it was taken from, and every worktree's diff equal to this change's. The
harness writes each mutation from the source as it read it at the start
and restores it before the next, so a verdict it printed before a
restart stands. Forty-seven verdicts are taken from the three runs the
second restart stopped, each of which had a green baseline and null
control, and the twenty-four those runs never reached ran in four more
parts.

### Stage 5, third pass: the workflows, idempotency and readiness

The ledger held eleven CRITICAL and nine HIGH files read only in part. This
pass took the smallest first, in risk order. Each was read line by line, and
each record names its blob and what was read:

- the six workflows, five in full; `agent-substrate.yml` in full but for
  the generated spec lists, which `tools/mutation_shards.py --check` holds
  to `--emit`;
- `agent_substrate/idempotency.py`, now with its reducer's rules;
- `tools/readiness.py`;
- `agent_substrate/capability.py`, now with `Capability`, the check and
  the scope rules;
- `agent_substrate/policy.py`, now with the rule language, the documents
  and decisions, and the rest of the decision recheck;
- `agent_substrate/proposals.py`, now with the envelope's own rules and
  the ingress;
- `agent_substrate/secrets.py`, now with the grants, the handle, the
  redactor, the providers and the resolution path;
- `agent_substrate/memory.py`, now with its reducer's rules.

Five findings, each reproduced at 0afa231 and fixed here. AUD-039,
registered open by the commit before, is fixed here too. Four more are
reproduced and registered open: AUD-040, found while closing AUD-039,
and three in the memory store (AUD-043 to AUD-045). And one defect in
the audit's own report.

**AUD-036: stack-verify checked the tree before the steps it reported on.**
The full leg ran the default target, whose last rule writes the tree
check's report. Then it ran the opt-in explorations, `uq_sobol` and
`mdao_doe`. Then came a step that only reads the report. So what OpenMDAO
and SALib did to the tracked tree was never checked, and the step still
printed that the tree was untouched. The workflow's header says those
integrations leave it untouched.

Reproduced with the workflow's own last step, its script taken from the
file: the report written as the rule writes it on the clean tree, a
tracked file changed afterwards, and the step printed `tracked tree
untouched (675 entries)` and exited 0. The rule's check, run again, found
the file. No tracked file is known to have been changed: the explorations
write through the workspace guard. The check did not see them.

The explorations now run before the default target, so its last rule
checks the tree after every other step. A test in
`tests/test_workflow_generic.py` holds the order: nothing runs between the
tree check and the reading of its report. Its control puts the
explorations back where they were and requires them reported.

**AUD-037: the agent workflow's header said where its gate was, wrongly.**
It said "The gate is in the action, not in this file". Since D-2026-146
the job's `if:` admits only OWNER, MEMBER or COLLABORATOR, and the job's
own comment says the authorization should not rest on the action's check.
The header is where a maintainer reads what setting
`allowed_non_write_users` would open. It now names the job's condition as
the gate, with its three associations, and the action's check as a
second one. A test in `tests/test_ci_authority.py` holds the header to the
associations the job admits. The gate itself held throughout. The default
branch's copy of this workflow is still ungated (O-1), and nothing here
changes it.

**AUD-038: the readiness verdict could read MET over a matrix its check
refuses.** `summary()` counted statuses and never asked `problems()`. So
a HOSTED_TESTED row with no run behind it, or with evidence older than its
code, counted as hosted-tested. With every row of the shipped matrix made
HOSTED_TESTED, `problems()` found 49 problems, `summary()` said MET, and
`readiness.py summary` printed `PRODUCTION_READINESS_CONTRACT_MET` while
it exited 1.

The two tests that showed the verdict can be met built exactly that
matrix. CI was not affected, since its step runs `check` first, and the
shipped matrix is NOT_MET for its open rows.

The verdict is now met only when `problems()` finds nothing, and the
summary counts the problems. The controls now build matrices that hold,
every row bound to hosted evidence as a run binds it:

- the test that the verdict can be met;
- the test that one open row keeps it unmet;
- the deployment tests' regression and control.

So each open condition is the only reason for its verdict. Were the
controls left as they were, a mutation dropping the deployment condition
(RM9) would survive them. The new condition is a line of its own, so RM4,
RM5 and RM9 keep their anchors. RM12 deletes it.

**AUD-039: three more `float()` conversions of a record's number.**
Reading `capability.issue` found `float(issued_wall_time)` reached from a
log record, with nothing before it to refuse a number no float holds.
The same reading then took every `float()` in the production code, not
only those beside a `math.isfinite`. Three raise on a record's number
and are fixed here:

- `capability_from_record` raised OverflowError on an integer no float
  holds, and ValueError on a string, where it refuses every other
  malformed record with CapabilityError;
- `EvidenceStore.info` raised OverflowError out of a sidecar's
  `first_seen`, where it ignores a sidecar it cannot use;
- `document_from_record` raised OverflowError on a `not_after`, where it
  refuses with PolicyError.

A fourth, in the FEniCSx check, is reached through a bundle read back
from its record, and is AUD-040's. The rest take values computed in
code, convert a string, which gives infinity rather than an exception,
or meet a record's number only after something else has handled it. A
bundle's quantities pass through `Quantity` first, which raises on such
a number itself (AUD-035). The package verifier reaches one through
RECHECK's arithmetic on a consistent forgery of a parameter, and its
level refuses it as "the level ran to its end".

Each now refuses, or for the sidecar ignores, a value that is not a
finite number, through a number test of its own. A caller's NaN and
infinity go the same way. A canonical record cannot carry them, but a
policy given NaN as its expiry would never have expired.

The tests extend the tables that already hold each site's malformed
inputs. On the code before the fix every case fails. The sidecar fix
changes `agent_substrate/evidence.py`, which R31 cites, so R31's hosted
evidence predates it: the matrix's covering count goes from 10 to 9
until a later commit cites runs at this one.

**AUD-040: the independent checks raise on a bundle parameter no float
holds (open).** Following the FEniCSx check's `float()` to its source: a
bundle read back from its record takes its parameters without a number
test. With one set to `10 ** 400` and the parameter digest rewritten to
match, `ResultBundle.from_record` accepts the bundle. Four checks then
raise OverflowError:

- the FEniCSx check, from `float()`;
- the series, method-of-lines and RC RK4 checks, from arithmetic on the
  parameter.

In the governed path the check runs in a process of its own, which ends
on the exception, so no verification result is written and nothing is
admitted. A producer's model raises on such a parameter before it could
write one (AUD-035), so the bundle has to come from a producer that
wrote it some other way. The bundle's own boundary, `scientific/result.py`,
is in the NF-1T closure, as AUD-035's sites are. The checks are outside
it, and each could return NOT_RUN for a bundle it cannot compute from.
That is not done here: it moves four checks, each with its own
mutation specification. The Langmuir check, and any other reader of a
bundle's parameters, was not probed.

**AUD-041 (P2): a credential written as a key was stored.** The
proposal parser refuses a proposal any of whose strings looks like a
credential, and says it is not stored. It checked keys against the
forbidden words only. A free-form map, such as a model run's parameters,
takes any key.

Reproduced at 0afa231: a MODEL_RUN whose parameters map has the key
`sk-` followed by 24 letters was sealed, received, and appended to the
log, while the same text as a value was refused. The authority log is
hash-chained, so a record that reached it cannot be edited out.

`_walk` now searches each key for the credential pattern before
anything else is done with it, and refuses without naming the key. A
history whose receipts hold such a key is refused when read, since each
receipt's envelope is parsed again. The new test fails on the code
before the fix. PI19 deletes the check, and PI2 and PI3 keep their
anchors. The pattern is a list of known credential shapes: one of
another shape passes as a key and as a value alike.

**AUD-042: a grant record's purposes, sorted before they were checked.**
`grant()` put the purposes in a set and sorted them, and only then
checked that each was a non-empty string. A list among them is
unhashable, and a number among strings has no order. So
`grant_from_record` raised TypeError on either, where it refuses every
other malformed grant with SecretError. The policy module checks before
it sorts, and says why. Each purpose is now checked first. The new test
fails on the code before the fix, S36 deletes the check, and S22 keeps
its anchor.

**AUD-043 to AUD-045: the memory store's reducer (open).** Reading
`memory.py`'s reducer, which no earlier pass had, found three gaps, each
reproduced at 0afa231:

- AUD-043 (P2). A STALE move is open to every actor, so that
  invalidating a source can cascade over entries with many authors.
  Replay never checked that the entry rests on an invalidated source,
  and it took `superseded_by` from any status record. A record from
  mallory moving alice's note to STALE, with `superseded_by` naming
  mallory's own, was projected. Alice's note left `current()`, and
  readers were pointed at mallory's. That is the substitution the
  SUPERSEDED authorship rule exists to stop. The public write path
  cannot produce such a record, but the internal `_set_status`, which
  decides by replay's rules, accepts it.
- AUD-044 (P3). An invalidation of a source that nothing yet derives from
  is kept in the process's own set and never logged. After a reload, a
  new entry citing that source is born ACTIVE.
- AUD-045 (P3). The reducer checks a record's keys, not the types of
  its text, author or confidence. A write whose text is a number loads,
  and then `live_bytes()`, and every later `remember()` by anyone, raises
  AttributeError.

None is fixed here. The independent reader restates the memory rules,
and each fix belongs to both readers together.

**D-2026-193: the report's coverage section had drifted.** It said 60
files read in full, 29 in part and 874 not reviewed, and the ledger held
65, 31 and 867. It said 52 of the 56 changed modules had been read, and
the ledger held 53. Its list of modules read in full left out `audit`.

Every difference understated the coverage, but nothing held the section
to the ledger. It is restated from the ledger after this pass's records,
and `tests/test_audit_ledger.py` now holds it count by count and module by
module. On the report as it was, the test fails.

**Read, and no finding:**

- `container-verify.yml`. The base digest is read from the Dockerfile,
  and an unpinned FROM fails closed. The native comparison exits non-zero
  unless the results are equivalent, the outcomes agree and the scopes
  match.
- `harness-integrations.yml`. Each job holds `contents: read` and a
  timeout. The demonstration rule is forced to run fresh.
- `supply-chain.yml`. Only the signing job holds `id-token: write`, and it
  runs only on a push to this branch. The release gate's refusal must be
  exit 3. The offline job shows its workspace empty and its network gone
  before it verifies.
- `agent-substrate.yml`. Its tree checks follow every step that runs code.
  Five of its seven jobs set no `timeout-minutes`, so a hang holds its
  runner to GitHub's six-hour default. That is recorded, not changed.
- `idempotency.py`. The owner comes from the event's actor. A rebinding is
  refused on replay and in `bind`, which decides under the writer lock. A
  new binding's position is its own.
- `policy.py`'s rule language and decisions. Evaluation is
  deny-overrides, with obligations gathered from every matching ALLOW, and
  replay re-derives a recorded decision's verdict, rule, obligations and
  policy digest. Its `version`, `reason` and `at_seq` are not re-derived.
  The readers found take the verdict, the policy and the request, and the
  audit derives the version from the published digest, so none of them is
  misled. That is recorded, not changed.
- `secrets.py`'s resolution path. The decision to reveal is made under
  the writer lock, against the log as it is, and is recorded before the
  value leaves the store. Two things are recorded, not changed.
  `provision` logs the value's byte length beside its id and provider,
  which its docstring does not list. A grant whose purposes are `*`
  covers egress to every host, so the composition check holds only for
  grants that name their purposes.
- `readiness.py`'s other rules. A deployment row passes the contract-note
  rule by naming DEPLOYMENT.md or cgroups. RUN-4 relies on the second, and
  its deployment check must still be a real one.

Whether each pinned action SHA is the commit its tag comment names is not
established: the upstream repositories are outside this session's scope.

**Mutations.** Seven new: RM12, X64 and X65 (the wall time's number test
and its type test), E24, P31, PI19 and S36. Every spec whose mutations or
tests the change touches ran on this tree:

| Spec | Killed | New |
|---|---|---|
| agent_execution | 66 of 66 | X64, X65 |
| agent_readpath | 21 of 21 |  |
| decided_appends | 14 of 14 |  |
| policy_binding | 29 of 29 |  |
| history_time | 21 of 21 |  |
| agent_policy | 30 of 30 | P31 |
| agent_delegation | 28 of 28 |  |
| ci_authority | 18 of 18 |  |
| completion_matrix | 22 of 22 |  |
| t2_closure | 41 of 41 |  |
| agent_evidence | 24 of 24 | E24 |
| performance_counters | 5 of 5 |  |
| role_authority | 44 of 44 |  |
| policy_semantics | 13 of 13 |  |
| agent_incremental | 27 of 27 |  |
| workflow_generic | 4 of 4 |  |
| agent_snapshot_coherence | 20 of 20 |  |
| agent_fault_injection | 11 of 11 |  |
| deployment_evidence | 22 of 22 |  |
| readiness | 12 of 12 | RM12 |
| composed_campaigns | 7 of 7 |  |
| harness_status | 21 of 21 |  |
| proposal_ingress | 29 of 29 | PI19 |
| agent_secrets | 36 of 36 | S36 |
| agent_secret_provider | 18 of 18 |  |
| inference_gateway | 45 of 45 |  |

Twenty-two of these ran on this change before AUD-041 and AUD-042 were
added to it. The nine that mutate or test `proposals.py` or `secrets.py`,
five of them among the twenty-two, ran again on the final tree, and those
runs are the ones counted. The other seventeen mutate and test nothing
that AUD-041 or AUD-042 changed. A run of the AUD-041 specs begun before
AUD-042 was written was stopped, and is not counted. A restart of the
container stopped the nine's first run, and the harness's `--recover`
restored the one file it had left mutated, from a snapshot that was the
file byte for byte. A second restart stopped the rerun after six of the
nine had finished, with `role_authority` part way. The same recovery
again found its snapshots to be the files they were taken from.
`role_authority` and `inference_gateway` then ran whole in that
worktree, and `t2_closure` in a second one whose diff equals this
change's. The stopped run's verdicts are not counted.

### Hosted CI at 3edf855 and 0432885: the runner image moved the interpreter (D-2026-194)

**What failed.** Read from the API: at both commits, in the push run and
in the pull-request run, the same six agent-substrate checks. They are
the full suite, dispatch sensitivity, mutation shards 2, 3 and 7, and
the job that requires every shard. Two tests failed and nothing else:
the confined run's fingerprint against the unconfined one's, and the
governed model run's environment digest against a process like its
worker. Each of the three shards holds one spec whose suite runs one of
them, and the harness refused its red baseline.

**What passed.** At 0432885, every other check: the agent-substrate job
itself, the second interpreter, mutation shards 1, 4, 5, 6 and 8, and
the four other workflows.

**The cause.** The hosted runner's image is now Ubuntu 26.04, which has
no Python 3.12 of its own, so uv downloads one into the runner's home
directory. The confinement had granted `/sbin/ldconfig`, through which a
run finds the C runtime it fingerprints, only as part of /usr, and only
because the interpreter lived there. Neither commit touched the
confinement or the fingerprint.

**Reproduced here** with a uv-managed CPython 3.12.13 outside /usr and
the locked environment built on it: both tests fail as hosted.

**The repair.** `execution._LOADER_QUERY` grants the query's three files
deliberately: read and execute, never write. Two new tests hold it, one
on any host and one under an interpreter outside /usr where the host has
one. On the code as committed both fail.

**What was run.** The specs that mutate `agent_substrate/execution.py`
or run the confinement tests, on a worktree holding this change's code,
tests and specs:

| Spec | Interpreter | Killed |
|---|---|---|
| filesystem_confinement | in /usr | 15 of 15 |
| filesystem_confinement | outside /usr | 15 of 15 |
| agent_execution | in /usr | 66 of 66 |
| execution_containment | in /usr | 10 of 10 |
| isolation_contract | in /usr | 13 of 13 |
| agent_compensation | in /usr | 15 of 15 |
| decided_appends | in /usr | 14 of 14 |

Six specs and 133 mutations under the interpreter in /usr, all killed and
every source restored. Under the interpreter outside /usr,
`filesystem_confinement` ran again whole, and the baselines of
`governed_model_reuse` and `scientific_authority_replay`, the other two
specs hosted CI refused, are green. A restart of the container stopped
four of these runs. The harness's `--recover` restored the one file each
of three worktrees had left mutated, from snapshots that were the files
byte for byte, and the four ran again from their start. The stopped
runs' verdicts are not counted. `filesystem_confinement` ran once more
under both interpreters after the any-host test lost a skip it did not
need, and those runs are the ones counted.

**What it moves.** `agent_substrate/execution.py` is one of the two
files R21 cites, so R21's hosted evidence now predates its
implementation. The matrix's covering count goes from 9 to 8 and the
harness status from 51 unsatisfied to 52, until a later commit cites
runs at this one.

**What is not established.** That hosted CI is green on the new image:
this commit's own runs are what show it. The image of the last green
runs, at 0afa231, was not read.

### Stage 5, the memory findings: AUD-043 to AUD-046

The third pass registered three findings in the agent memory store,
each a change to both of its readers: `agent_substrate/memory.py` and
the independent reader's restatement in `agent_substrate/reconstruct.py`.
They are fixed here, with a fourth found while fixing them.

**AUD-043 (P2).** A STALE move is open to every actor, so that
invalidating a source can cascade over entries with many authors. Replay
checked the move's edge, and the author only for RETRACTED and
SUPERSEDED. It never asked whether the entry rests on an invalidated
source, and it took `superseded_by` from any status record. Replay and
the write path now ask one more question of every move,
`MemoryStore._move_refusal`:

- only the author's SUPERSEDED move names a replacement, and one the
  store holds;
- only a STALE move carries an invalidated source;
- a STALE move needs its entry to rest on a source the log has
  invalidated, directly or through the entries it summarizes or derives
  from, which is as far as the cascade reaches;
- a write is ACTIVE when written and names no replacement, since a
  status is derived from events and never asserted.

The independent reader restates each rule, and now holds what each entry
rests on. The both-readers table in `tests/test_memory_trust.py` had
rows asserting the old rule, a STALE move with no premise accepted.
Those rows now have a premise column. Each row whose setup moves the
entry to STALE gives the entry a real invalidation, so a refusal is the
move's and not the setup's, and the rows without one are refused.

**AUD-044.** An invalidation travelled only on its cascade's first STALE
record, so one that nothing rested on yet wrote nothing. The source went
into the invalidating process's set and no other reader's, and after a
reload an entry citing it was born ACTIVE. An invalidation is now a
record of its own, `memory.invalidate`. It is written under the writer
lock before its cascade, once per source, whether or not anything rests
on it. Once, because `settle()` invalidates its sources again, and
settling again must change nothing: the first draft wrote a record each
time, and `test_an_interrupted_invalidation_is_settled` failed on it.
The action registry, both readers and both inventories learn it. The
second reader's coverage label, held by a test, reads 56 of 56. A
history written before this change still replays: its cascade's first
STALE record carries the invalidation and supplies its own premise.

**AUD-045.** `entry_from_record` checked a record's keys and not what
they held. A write whose text was a number loaded, and then every later
write by any author raised AttributeError. Every field of an entry
record is now held to its type when it is read. A status record's memory
id and a moved source are checked before either is used as a key, since
a list there raised a raw TypeError. The independent reader restates the
checks, and notes a status of the wrong type, where it raised TypeError
although it is to note what it cannot read and never raise.

**AUD-046, found while fixing AUD-044.** On the code as committed, the
second reader read past the new `memory.invalidate` record without a
note. The action registry separates another subsystem's action, which a
reducer skips, from one no module writes, which it refuses. The
authority store refuses such an action and `reconstruct()` notes it.
The memory store returned False for any action not its own, known or
not, and `reconstruct_subsystems` had no branch for one. Reproduced at
0afa231 with a `memory.rewrite` record: the memory store loads it and the
subsystem reader notes nothing. `memory_trust.assess`, which asks those
two, would call that memory consistently reconstructed. Now the store
refuses it and the reader notes it. The other subsystem reducers were
not probed in this pass.

**Two tests that moved with the rules.** `tests/test_agent_second_reader.py`
advanced its logs with `filler.tick`, an action no module writes, chosen
so that no `_sub_*` reducer would handle it. Since AUD-046 the second
reader notes such an action, so two anti-vacuity tests found an anomaly.
The filler is now a note in its own author's name, a record every reader
holds valid and that touches no job. And mutation T9, the cascade's
check under the writer lock for an entry withdrawn meanwhile, survived
its spec: `test_a_cascade_skips_an_entry_withdrawn_meanwhile` retracts
the entry before the invalidation, which the invalidation record's own
append now folds, so the cascade's first check skips it and the lock's
is never reached. The check still matters for a retraction that lands
after the invalidation record. A new test,
`test_a_cascade_skips_an_entry_withdrawn_during_it`, puts it there, and
the old one stays.

**Tests.** Each new test, and each new row of the both-readers tables,
fails on the code as committed. The two premise rows and the compatibility
test pass there too, as controls.

**Mutations.** Sixteen new in `agent_memory_context` (Y23 to Y38) and
eleven in `memory_trust` (MT18 to MT28), each meant for a named test.
Every existing anchor in the changed files still matches once.

Every spec with a mutation in a function the change touches, or a
suite holding a test or reading a file it changes, ran on this tree.
The other specs that mutate `reconstruct.py` do so elsewhere in it,
and their anchors were checked to match once:

| Spec | Killed |
|---|---|
| agent_incremental | 27 of 27 |
| agent_memory_context | 78 of 78 |
| agent_second_reader | 112 of 112 |
| agent_snapshot_coherence | 20 of 20 |
| agent_toctou | 9 of 9 |
| authority_inventory | 14 of 14 |
| ci_authority | 18 of 18 |
| governed_history | 13 of 13 |
| history_time | 21 of 21 |
| identity_inventory | 13 of 13 |
| memory_trust | 28 of 28 |
| mutation_shards | 12 of 12 |
| repo_contract | 18 of 18 |
| role_authority | 44 of 44 |
| second_reader_audit_actions | 27 of 27 |
| t2_closure | 41 of 41 |
| workflow_generic | 4 of 4 |

17 specs and 499 mutations, all killed and every source restored.
Each spec ran first on this change applied to the tree before
D-2026-194. Those runs found two faults in the change's own tests and
specs: T9's survivor, described above, and Y31, whose replacement was
empty, which the harness refuses; it now assigns None. All seventeen
then ran again whole on this change applied to the commit that holds
D-2026-194, and those runs are the ones counted. Ten ran before that
tree's derived files were regenerated and seven after:
`workflow_generic` refused its baseline on the first, whose corpus
allowlist did not yet describe the changed documents. A restart of
the container stopped four runs. The harness's `--recover` restored
the one file each of four worktrees had left mutated, from snapshots
that were the files byte for byte, and each stopped spec ran again
from its start. The stopped runs' verdicts are not counted.

### Stage 5, fourth pass: no independent reader raises on content (AUD-047, AUD-048)

**What was claimed.** `reconstruct`, `reconstruct_tasks` and
`reconstruct_subsystems` are the second implementation, read from the
log alone. Each says a hostile history produces findings, not an
exception that hides the rest of the log. One test held that, with eight
payloads against six actions.

**What was found (AUD-047, P2).** A sweep: one payload value of one
record replaced by a value of another kind, on three governed histories
and on every registered action alone, about 60,000 histories for each
reader. It found 57 places that raise: 7 in `reconstruct`, 9 in
`reconstruct_tasks` and 41 in `reconstruct_subsystems`. An id that is a
list cannot be a key, a number cannot be iterated, a list has no `get`.
One such record anywhere in a history and every consumer of the reader
gets an exception where it wanted findings. AUD-045's second-reader part
was one instance of it.

**The repair.** The claim is structural now, and not kept site by site.
`reconstruct._never_raising` folds a history so that a record whose
reading raises is set aside, with a note naming it and the error's type.
The history is then folded again from its start without it, so a reader
reports the fold of the records it could read and never a half-applied
one. Each record set aside costs a fold, so the number is bounded at 64:
past it a reader folds up to the first record over the limit and says
where it stopped. A chain that does not verify still raises before any
record is folded. The 310 existing mutation anchors in `reconstruct.py`
were checked to match once after the change, and none moved.

**Tests.** `tests/test_agent_readers_never_raise.py` holds the two
sweeps, and a control that takes the guard away and requires the sweeps
to find all three readers raising. `tests/test_agent_second_reader.py`
holds what the guard does, for each reader:

- the record is noted and the honest record after it is folded;
- past the limit the reader stops and says where;
- within the limit every record is noted;
- a checkpoint anchor naming an unreadable record is still held to its
  hash;
- a chain that does not verify still raises.

**Found by the sweep (AUD-048, P3, open).** The declared security
profile is read before any record is folded, and tested for membership.
In the reader's restatement that test raised on a list, and the profile
is now a string or nothing. The log's own verification has the same
test: `EventLog.verify()` and `read_verified()` raise TypeError on a
canonically encoded genesis declaration whose profile is a list or a
dictionary, where they report any other unknown profile. That is
fail-closed, but the caller gets no report. It is in `events.py`, and is
not changed here.

**Mutations.** Seventeen new, R113 to R129, in `agent_second_reader`.

Every mutation anchored in `reconstruct.py` ran on this change, 327 in
31 specs, since the guard changes what an error inside a reader becomes
and a mutation killed by an exception could have turned into a note
nothing looked at. Each spec ran as a part holding exactly its mutations
in that file, with the spec's own suites. All were killed and every
source restored. The other mutations of those specs, and the specs with
none in that file, were not run here; hosted CI runs every spec whole.

| Spec | Killed, of its mutations in `reconstruct.py` | Its mutations in all |
|---|---|---|
| actor_authentication | 1 of 1 | 19 |
| agent_actions | 1 of 1 | 6 |
| agent_delegation | 3 of 3 | 28 |
| agent_idempotency | 2 of 2 | 20 |
| agent_lease_renewal | 4 of 4 | 11 |
| agent_second_reader | 129 of 129 | 129 |
| agent_separate_verify | 1 of 1 | 18 |
| agent_service_authority | 2 of 2 | 14 |
| agent_snapshot_coherence | 3 of 3 | 20 |
| agent_substrate | 14 of 14 | 64 |
| authenticated_history | 3 of 3 | 26 |
| composed_campaigns | 1 of 1 | 7 |
| decision_proof | 14 of 14 | 14 |
| freshness | 11 of 11 | 41 |
| governed_history | 4 of 4 | 13 |
| governed_run | 1 of 1 | 5 |
| history_time | 9 of 9 | 21 |
| inference_gateway | 7 of 7 | 45 |
| memory_trust | 14 of 14 | 28 |
| neural_authority | 1 of 1 | 23 |
| policy_binding | 6 of 6 | 29 |
| policy_semantics | 8 of 8 | 13 |
| proposal_ingress | 8 of 8 | 29 |
| replay_origin_view | 1 of 1 | 11 |
| research | 10 of 10 | 46 |
| role_authority | 8 of 8 | 44 |
| scientific_authority_replay | 25 of 25 | 40 |
| second_reader_audit_actions | 26 of 26 | 27 |
| separate_governed | 2 of 2 | 18 |
| t2_closure | 5 of 5 | 41 |
| task_execution_phase | 3 of 3 | 10 |

**What the guard did to older kills.** Five mutations that remove a
shape check from a reader had been killed because the reader then
raised. With the guard the reader notes the record instead, and two
tests asked only that some anomaly be there. On the first run M63 in
`agent_substrate`, and MT23, MT24, MT27 and MT28 in `memory_trust`,
survived. Both tests now ask also that no note be the guard's, so a
refusal has to be the reader's own, and all five are killed again.
`agent_substrate` and `agent_service_authority` had first refused a
red baseline: the isolation test lists every file allowed to import
the package, and the new test file was not on it. Those three parts
ran again after both repairs, and their later runs are the ones
counted. The other twenty-eight ran before them, on this change
without those three test files' repairs, which their suites do not
run.

**What is not established.** That each primary store refuses such a
record with its own error: a store that meets one refuses the log or
raises, and which of the two was not swept. `derive_decision_proof` and
`verify_decision_proof` were not swept. The sweeps replace one value at
a time, so a fault that needs two wrong values together is not covered.

**Also corrected.** The report's readiness table and its list of
unknowns said 874 files were not reviewed, the count D-2026-193 had
already corrected in the coverage table. Both now say 867.

### Stage 5, fifth pass: verification refuses in its own words (AUD-048 to AUD-050)

**What was claimed.** Three verifiers each say what they do with what
they cannot use. The log reports a problem and the history does not
verify. The archive raises `ArchiveError`, and its docstrings say
nothing else. The witness refuses with `WitnessError`, and its verifier
says that anybody can hand it junk, and junk is a note.

**AUD-048 (P3), fixed.** The log looked the declared security profile
up in a set before asking what it was, and a list or a dictionary
cannot be looked up. `TypeError` came out of every path that reads the
profile:

- `verify`, `read_verified`, and both anchored reads;
- the head check an append makes, and a writer's own declaration.

The archive asks the same rule of a sealed history's first record, so
`verify_archive`, `restore` and `verify_segment` raised it too. And
`verify_segment`'s own test of the profile a caller pins, which this
audit wrote, had the same fault. Both tests now ask for a string
first. A list, a dictionary, a number and nothing are each an unknown
security profile, stated the way that path states a refusal.

**AUD-049 (P2), fixed.** The witness was read in full, and then swept
as AUD-047 swept the readers: one field of a proof record, a
cosignature record or a checkpoint record replaced by a value of
another kind, re-hashed where a hash covers it. In 585 runs, three
places raised something that was not the witness's:

- a proof record holding NaN raised the encoder's error, and one
  nested too deep to encode raised `RecursionError`;
- a record that hashes and whose link is not a string raised
  `TypeError` where the witness names the fork;
- a cosignature record whose `witness_id` is a list was accepted, and
  raised `TypeError` when the verifier looked it up.

Both verifiers also raised `AttributeError` on an item of their list
that was not a cosignature of their protocol. That includes the other
protocol's cosignature, which is genuine and signed by the same
witness. In every case the witness kept its state and nothing was
counted.

The sweep also showed what the suite did not hold. No test read a
cosignature or a checkpoint from its record form, and no mutation
touched either, the checkpoint's shape, a checkpoint at the witnessed
head, one state file under two names, the names of a log and a
witness, or an empty log.

**The repair.**

- A cosignature is held to its shape when it is built, whoever builds
  it: an id, whole seconds, a signature that is a string, and a
  checkpoint of its own protocol. The record form states its keys and
  builds the object.
- The witness refuses a record it cannot hash, and names a link that is
  not a string.
- Each verifier notes what is not a cosignature of its protocol and
  counts nothing for it.
- A witness's id is a string before it is matched.

**AUD-050 (P2), open.** Found by the same sweep. The defect ledger
already holds the rule for the attestation reader and the registries:
a line nested deep enough to exhaust the JSON parser is malformed, not
a crash of every reader. The log's own line parser does not hold it.
One line nested 100,000 deep is 600 KB, inside the bound on a record's
size, and raises `RecursionError` out of `verify`, `read_verified`,
`read_verified_from` and every append. The head witness file and the
checkpoint store's two parsers do the same.

How deep a record may nest is whatever the interpreter allows:

| Interpreter | `json.loads` takes | `json.dumps` takes |
|---|---|---|
| 3.12.3 and 3.12.13 | 9,997 levels | 9,996 |
| 3.13.17 | 9,998 | 9,997 |
| 3.11.17 | 993, fewer from a deep call | 992 |

So a line at 9,997 levels is parsed and encoded on 3.13 and cannot be
encoded on 3.12, and a payload 2,000 deep is appended and read back on
both. The repair is a rule the writer and the parser both hold, for how
deep a record nests, and it is the next change. It is not in this one.

**Tests.** `tests/test_authenticated_history.py` holds the six paths of
the log for a list, a dictionary, a number and nothing.
`tests/test_archive.py` holds the three archive paths and the pinned
profile. `tests/test_witness.py` and `tests/test_witness_tree.py` hold
the witness: the three refusals, the two verifiers' lists, both record
forms with every field of every kind the sweep used, and the rules
that had no test.

**Mutations.** Thirty-six new:

- EP12 in `authenticated_history`;
- AR27 and AR28 in `archive`;
- WT24 to WT53 in `witness`;
- TW20 to TW22 in `witness_tree`.

AR26 and WT4 were repaired to the lines the change rewrote, and each
still removes the same rule.

Every mutation anchored in `events.py`, `witness.py` or `archive.py`
ran on this change: 203 in 19 specs. Five specs ran whole and
the others as a part holding exactly their mutations in those files,
with the spec's own suites. All were killed and every source restored.
The other mutations of the part specs, and the specs with none in
those files, were not run here; hosted CI runs every spec whole.

| Spec | Killed, of its mutations in the three files | Its mutations in all | |
|---|---|---|---|
| agent_checkpoint | 9 of 9 | 51 | |
| agent_cross_process | 2 of 2 | 11 | |
| agent_fault_injection | 6 of 6 | 11 | |
| agent_incremental | 8 of 8 | 27 | |
| agent_recovery | 3 of 3 | 19 | |
| agent_snapshot_coherence | 4 of 4 | 20 | |
| agent_substrate | 15 of 15 | 64 | |
| archive | 28 of 28 | 28 | whole |
| authenticated_history | 27 of 27 | 27 | whole |
| composed_campaigns | 1 of 1 | 7 | |
| governed_history | 6 of 6 | 13 | |
| history_time | 1 of 1 | 21 | |
| signed_append_lifecycle | 5 of 5 | 33 | |
| signing_seam | 1 of 1 | 8 | |
| t2_closure | 6 of 6 | 41 | |
| verified_read_guard | 3 of 3 | 12 | |
| witness | 53 of 53 | 53 | whole |
| witness_quorum | 3 of 3 | 3 | whole |
| witness_tree | 22 of 22 | 22 | whole |

**Reviews bound.** `agent_substrate/witness.py` (698 lines),
`tests/test_witness.py` (379 lines) and `tools/mutations/witness.json`
(23 mutations) were read in full at 2cbba91, and each change to them
here was written and reviewed as a diff. The ledger now holds 80 files
read in full, 18 in part and 865 not reviewed.

**What is not established.**

- A witness's own state file that is not JSON raises the parser's
  error; that is the witness's own storage and was not swept.
- A trust root is the owner's data and is checked for its quorum only.
- `ReducerIdentity.from_record` and `ProcessIdentity.from_record` were
  not checked for a test of each rule.
- For AUD-050, the snapshot parser in `store.py`, the separate
  verifier's reading of its child's answer and the recorded-fixture
  adapter have the same handler and were read, not run.
- The sweeps replace one value at a time.

**Also corrected.** Section 5 of the report said the audit had added 45
mutations, in the present tense. That was the count at d3cddc3. It now
says so, and says where the later ones are listed.

### Stage 5, sixth pass: a record has a depth and a kind of its own (AUD-050 to AUD-052)

**AUD-050 (P2), fixed.** It was registered open in the pass before
this one: a line nested past the interpreter's JSON parser raised
`RecursionError` out of every read of a log and every append to it.
Before repairing it, every JSON parse in the package was read: 36
calls of `json.loads` and one of `json.load`. The same handler, written
for "this is not JSON" and catching `ValueError`, stood at more
boundaries than the log's:

- **the gateway's reading of a model's answer.** `parse_response`
  raised on a body of 40 KB, after the call was dispatched and before
  it was settled, where a body that is not JSON is settled as
  SCHEMA_REFUSED. The body is the model's;
- **the result rules' reading of a cited bundle or report**, inside
  the admission decision;
- the checkpoint store's two parsers, the snapshot loader, the head
  witness file;
- the research ledger's report reader, the corpus allowlist and index,
  an evidence sidecar, a recorded response, the separate verifier's
  verdict, and a witness's own state file.

**The repair has two parts.**

*A record has a depth of its own.* `events.MAX_NESTING` is 64 levels,
the record counted. The writer refuses a payload past it before
anything is encoded. The line parser refuses a line past it, as a
malformed line and not as a torn final append, which the next write
would cut off. Depth is counted with a stack and no recursion. A line
with no more brackets than the bound cannot nest past it, so only a
line with more is walked. The standalone verifier restates the bound.

*A boundary that refuses answers in its own words.* Past the parser's
limit, each boundary named above makes the refusal it already made for
bytes that are not JSON. Seven parses of evidence had no such refusal
and have none now; they are listed with what is not established.
`canonical_bytes` raises `CanonicalizationError` for a value too deep
to encode. A witness whose state file is not a document says it has
lost its state, which closes what AUD-049 left.

**The sweep is kept as a test.** The earlier repair was made at three
boundaries, where it was found, and the rest were left. A test now
finds each of those 37 calls in the package from its source. Nineteen
have a handler for nesting around them. The other eighteen are in
fifteen functions, each listed with the reason it needs none. A parse
added without either fails the test.

**How deep real records go.** The suite passes with the bound in
force, so no record its tests write and read back nests past 64
levels. A sample was also measured, with the line parser wrapped in the
test process: over 19 test files that write the richest records,
366,471 lines were parsed, the deepest record nested 6 levels,
and 0 of them carried more than 64 brackets and were walked.

**AUD-051 (P1), found while fixing it, and fixed.** The question
whether the writer could write a line of the wrong depth led to
whether it could write a line of the wrong kind. It could. The reader
states what a line is. The writer built a record from its caller's
arguments and did not ask. An actor, an action, a target, an event id
or a wall time of the wrong kind was encoded, hashed, written and
synced, and `append` returned the event. No reader would read that
record, so every read failed from then on and every append was
refused. The log had ended at a write its own writer acknowledged.

One writer of the package is known to reach it:
`CapabilityLedger.anoint` wrote its root record under whatever actor it
was given, then raised on its own record with the log already
unreadable.

The writer now hands the line it built to `_parse_line`, the reader's
own rule, before an attestation is prepared and before a byte is
written. The bound on a record's size had no test on either side, and
has one on both now. On 2,000 appends of a small record and a read of
them, five rounds, an append cost 945 microseconds where it cost 960,
and a verified read 23.6 microseconds a record where it cost 23.1.
Neither difference is outside the rounds' own spread.

**AUD-052 (P2), found by a red baseline, and fixed.** A mutation
baseline over `tests/test_agent_substrate_properties.py` went red
twice in a row on this change, and green when run again elsewhere. The
harness refuses a baseline that fails, and its refusal is what showed
it. The failure is not this change's. The file's stateful machine
presented one constant digest as the report at every verification.
AUD-004's fix made the authority ask for fresh evidence, so a history
that re-verifies a record after an invalidation was refused by the
store and failed the test. Hypothesis draws such a history only
sometimes, so the test failed at random on a tree with nothing wrong
in it, and replayed the failure on the commit before this one.

Each verification the machine performs now presents a report of its
own. A second rule tries the report a record already carried and
requires the refusal. The history Hypothesis drew is kept as a test
that runs on every pass.

**Tests.** `tests/test_json_nesting.py`, new, holds AUD-050: the bound
on both sides for objects, arrays, tuples and a mix; a line past the
parser on every read; each boundary; the standalone verifier; the
fuzzer's seeds; and the scan. `tests/test_inference_gateway.py` holds
the gateway settling a model's answer of brackets as SCHEMA_REFUSED.
`tests/test_agent_substrate.py` holds AUD-051 for each field and
kind, through the capability ledger, and the size bound.

**Mutations.** Thirty-eight new: JN1 to JN35 in a new spec,
`json_nesting`, and M72 to M74 in `agent_substrate`. F8 in
`agent_fault_injection` and S7 in `agent_separate_verify` were repaired
to the lines the change rewrote. The shard plan was regenerated for 141
specs.

One mutation survived its first run on this change, and was right to.
WT25 in `witness` removed the witness's handler for the encoder's
`RecursionError` on a proof record too deep to hash. The encoder no
longer raises it, so the handler it removed could not be reached, and
no test could tell it was gone. The witness now catches the encoder's
one error.
WT25 removes the encoder's refusal of nesting, which is where the rule
now stands, and the witness's test of a record too deep to hash kills
it. WT24, anchored on the same line, was repaired beside it.

Run here, on this change: 262 mutations in 23 specs. That
is every mutation anchored in `events.py`, `witness.py`,
`checkpoint.py` or `canonical.py`, and four specs whole: `json_nesting`,
`agent_fault_injection`, `agent_separate_verify` and `fuzz_harness`.
All were killed and every source restored. They ran as 28 pieces
of a few minutes each, because this session's container restarts
during a run of the length a whole spec needs. A piece a restart
stopped ran again from its start. One piece's baseline was refused on
its first run, and correctly: its worktree held the audit report as
edited and the corpus allowlist as generated before the edit, so a test
that builds the index stopped at setup. The type check, run with the
other fast checks before the suite, then refused two assignments in the
new depth walks, and the walked variable was annotated. After that
every piece ran again, on the regenerated tree this commit holds.

Not run here: the mutations anchored in the other files this change
touches, where it adds one exception to one handler (`store.py`,
`inference.py`, `result_rules.py`, `research.py`, `rag_index.py`,
`evidence.py`, `proposals.py`) or one check beside the others
(`tools/verify_assurance.py`). Their anchors were checked to match
once, as all 743 anchored in the changed files were, and all 3,005 of
the 141 specs. Hosted CI runs every spec whole.

| Spec | Killed, of its mutations run here | Its mutations in all | |
|---|---|---|---|
| agent_checkpoint | 32 of 32 | 51 | |
| agent_cross_process | 2 of 2 | 11 | |
| agent_fault_injection | 11 of 11 | 11 | whole |
| agent_incremental | 10 of 10 | 27 | |
| agent_recovery | 3 of 3 | 19 | |
| agent_separate_verify | 18 of 18 | 18 | whole |
| agent_snapshot_coherence | 4 of 4 | 20 | |
| agent_substrate | 18 of 18 | 67 | |
| archive | 1 of 1 | 28 | |
| authenticated_history | 14 of 14 | 27 | |
| checkpoint_recovery | 4 of 4 | 10 | |
| composed_campaigns | 1 of 1 | 7 | |
| fuzz_harness | 9 of 9 | 9 | whole |
| governed_history | 6 of 6 | 13 | |
| history_time | 1 of 1 | 21 | |
| json_nesting | 35 of 35 | 35 | whole |
| signed_append_lifecycle | 5 of 5 | 33 | |
| signing_seam | 1 of 1 | 8 | |
| t2_closure | 6 of 6 | 41 | |
| verified_read_guard | 3 of 3 | 12 | |
| witness | 53 of 53 | 53 | whole |
| witness_quorum | 3 of 3 | 3 | whole |
| witness_tree | 22 of 22 | 22 | whole |

**What is not established.**

- Seven of the eighteen listed parses, in six functions, read evidence
  with no handler for bytes that are not JSON at all: three functions
  of `research.py`, `learned_lifecycle.document`,
  `governed_model._record_of` and `claim_check.check`. What a primary
  answers to a record that cites such evidence is AUD-047's remainder,
  and is not changed here.
- The sweep is of `agent_substrate`. The 149 JSON parses in the rest of
  the tracked code that is not a test were not read for nesting: 130 in
  `tools`, 12 in `scientific`, 2 each in `integrations` and
  `scientific_ai`, and 3 at the root.
- The bound is the log's. A document that is not a log record is held
  to the parser's limit, or to its own bound where it has one: a
  proposal to eight levels.
- Which other writers of the package pass an id on unchecked was not
  swept. Each now gets the log's refusal, and none can end the log
  that way.
- A history already ended by such a write stays ended. Cutting it at
  the last record that verifies is the owner's repair.
- Other stateful or randomised tests may have models as stale as
  AUD-052's. That one was found by its failure, not by a search.
- A history holding a record nested past 64 levels no longer reads.
  None is known.

### Stage 5, seventh pass: the HDF5 reader outlives the file it reads (AUD-053)

**AUD-053 (P2), fixed.** `scientific/hdf5_bundle.read` is where an
HDF5 file is trusted or refused. Its docstring says nothing escapes it
unnamed, and every library error on a corrupt file is an `Hdf5Refused`
naming it. A file of 44,982 bytes, found by the substrate's fuzzer at
0432885, makes h5py's attribute reader fault in native code. At
ce93e58, with h5py 3.16.0 and HDF5 2.0.0, the fault handler names
`h5py/_hl/attrs.py` line 77, reached from `_read` at
`node.attrs.get`, and the process exits 139. No handler runs, so
nothing is refused or recorded. A file that made the library loop would
hold its caller the same way. The fuzzer is such a caller in CI, at a
random seed, and a campaign that reaches such an input dies before it
can record a finding.

**The repair.** The library reads in a child process:

- the interpreter in isolated mode, standing in an empty directory of
  its own and handed the package's directory and the file's absolute
  path. It compiles where its parent was told to keep bytecode, which
  isolated mode would otherwise ignore, and the mutation harness relies
  on;
- the child does what `read()` did, every check of the file against
  its own record included, and writes one line: the record, the
  bundle's digest, the artefact bytes and the links, or its refusal;
- a child that dies by a signal is a refusal naming the signal, and one
  that has not answered in 60 seconds is a refusal;
- one that ends any other way, or answers with what is not an answer,
  is `Hdf5ReaderFault`. That is a `RuntimeError` and never a refusal,
  so a caller handling refusals is not handed one, and the fuzzer
  reports it as a finding;
- the parent takes none of the answer on trust. It rebuilds the bundle
  from the record and requires the digest the child named, re-hashes
  each artefact against the digest the bundle cites, and requires the
  links to be a list of text.

The file is kept in the fuzz corpus as a finding record, written from
the input and the fault because the harness could not write it, and is
replayed on every run.

**Tests.** `tests/test_hdf5_bundle.py` holds the kept file refused,
with the test's own process still running. The rest stand a program of
their own in the child's place, so none depends on a file that breaks
one build of the library: a child killed by SIGSEGV, SIGKILL or a
signal with no name; one that sleeps past the deadline; one that exits
3, raises, writes what is not JSON, nests past the parser, or answers
with a list or an empty object; an honest answer, accepted, and seven
forged ones, each refused; a module planted in the caller's directory
and environment, not imported; a file the child leaves, not left; a
relative path, read; and the bytecode cache passed on. The file went
from 19 tests in 2.0 seconds to 43 in 14.2.

**Mutations.** Twenty-three new in `hdf5_bundle`, H9 to H31. H9 puts
back the reader as it was, in the caller's process, and the kept file
kills the suite with it. The others remove one rule each: the signal,
the deadline, each way a child can fail, each check of an answer, the
isolation, the directory, the path and the bytecode cache. A first run,
before H9 was restated as the old reader and before the directory and
the path were added, killed all 29 then in the spec. The type check
then refused the child's answer, built as one kind of dictionary and
filled as another, and the variable was annotated. Everything below
ran again on the tree this commit holds.

Run here, on this commit's tree: `hdf5_bundle` whole, 31 mutations,
and `fuzz_harness` whole, 9, whose suite replays the corpus the kept
file joined. All 40 were killed and every source restored. H9 was
killed by the kept file: the suite's own process died reading it.

**What it costs.** An honest bundle reads in 162 ms, the median of 30
reads, where it read in 8.6 ms. A CI-sized fuzz campaign, 4,000 cases,
takes 28 to 30 seconds where it took 8 to 13. The fuzzer no longer
sees the lines the child runs, so its guidance at this target is
weaker. Over six seeds the campaign reached 4,580 to 4,707 lines and 69
to 80 transitions, against 4,650 to 4,720 lines and 69 to 78 transitions before, far above its floors of
2,200 and 55.

**The shard plan's weights.** Its comment said twelve specs had gained
mutations since the hosted run that measured the weights. Thirty have
now. The comment states the rule and the count, and the weights are
unchanged, so the plan is too.

**What is not established.**

- The library still faults on the file. This contains the fault and
  does not fix it, and whether a newer h5py or HDF5 does was not tried.
- The child is a fault boundary and not a sandbox. It runs with its
  parent's privileges, and what HDF5 itself opens for a file, an
  external link among it, was not examined.
- A child that a file could make lie could return only what the bundle
  it names cites. A different bundle that holds to itself is not
  detected, as it was not before.
- The other native parser the package calls in process is expat,
  through `xml.etree`, for an FMU's description and the VTK export. It
  was not looked at for faults beyond the fuzzer's `fmu_description`
  target.

### Stage 5, eighth pass: an action no module writes is refused by every reducer (AUD-054)

**AUD-054 (P3), fixed.** AUD-046 made the memory store refuse an
action no module writes, and left the other reducers for a later pass
to reproduce and decide. The action registry states the rule. Another
subsystem's action is that subsystem's to fold, and a reducer over a
shared log skips it. An action no module writes is a newer schema this
build cannot read, or something with no business in the log, and a
reducer that read past it would be missing whatever it recorded.

Reproduced at 5339794. A log holding one record whose action is
`<subsystem>.unheard_of` was loaded by all nine: the capability
ledger, the role delegations, the policy store, the secret store, the
scheduler, the agent directory, the network authority, the research
ledger and the inference gateway. The authority store refused the same
log. Five of the nine hold authority. A newer build's revocation of a
grant, a delegation, a policy, a secret or an egress grant would have
been dropped by an older reader, which would go on honouring what the
history had withdrawn.

**The repair.** `actions.unknown_refusal` states the refusal once.
Each reducer asks it where it skipped an action, and raises its own
error with it. A reducer folds what other writers appended before it
decides, so one appended after a load is refused at the next fold.

Two tests had written an action no module writes as filler, into logs
the secret store and the scheduler read. They now write another
subsystem's action, which those reducers skip.

**Tests.** `tests/test_unknown_actions.py`, new: each of the nine
refuses the action in its own error, and loads another subsystem's
action as the control; the refusal's wording; and an action appended
after a load. At 5339794, all nine refusals and both of the others
fail, and every control passes.

**Mutations.** Ten, in a new spec, `unknown_actions`: UA1 makes the
one statement answer that every action is known, and UA2 to UA10 each
remove one reducer's refusal. The shard plan was regenerated for 142
specs.

Run here, on this commit's tree: 90 mutations in 9 specs. That is
`unknown_actions` whole, 10; `agent_secrets` whole, 36, and
`agent_cross_process` whole, 11, whose suites' filler records changed;
`stress_campaign_coverage` whole, 15, which mutates the cross-process
test file; `mutation_shards` whole, 12; and every mutation anchored in
`actions.py` or in the import list's test, in `agent_actions`,
`authenticated_history`, `second_reader_audit_actions` and
`agent_service_authority`. All were killed and every source restored.
They ran on the tree this commit holds, after the type check, run with
the other fast checks, refused the agent directory's refusal under a
name the function had already given a string, and it was renamed.

Not run here: the other 522 mutations anchored in the nine reducers'
sources, where the change adds one refusal at the end of a fold. Their
anchors were checked to match once, as all 3,038 were, and hosted CI
runs every spec whole.

**What is not established.**

- Readers that hold no subsystem's state, such as the audit's
  explanations, the provenance export and the assurance graph, were
  not looked at for this.
- No newer build exists to write an action this one cannot read, so
  the consequence was for a history nobody has written yet.

### Stage 5, ninth pass: evidence that is not a JSON object is refused in each primary's own words (AUD-055; AUD-056 registered)

**AUD-055 (P3), fixed.** AUD-047 made the independent readers never
raise on content, and left the primaries. AUD-050 listed seven parses of
evidence, in six functions, with no handler for bytes that are not
JSON. Evidence is content-addressed, so the bytes a record cites are the
bytes it was written with; what they hold is still the writer's.

Reproduced at 699b04b with five kinds of bytes: not JSON, a JSON list,
a JSON number, a constant JSON does not have (NaN), and nesting past
the parser. Where a reader raised, it failed closed, but not in its own
words, so a caller handling a ledger's refusal was handed an error it
does not catch:

- The research ledger raised `JSONDecodeError`, `RecursionError` or
  `AttributeError`, and not its own `ResearchError`, when it observed a
  bundle that is not an object, when it loaded a history observing
  one, and when it read such a report for an observation's context.
- Its reader of outputs raised `AttributeError`, `KeyError` or
  `TypeError` on an output or a quantity that is not one.
- The learned-model ledger raised what the parser raised for a
  document, and so did the governed model runs for a record their
  tools wrote, and the claim check for the bundle a citation names.

Where nothing raised, the bytes were read as if they were an object:

- The research ledger observed a bundle holding NaN. Written at
  699b04b with an honest output beside the NaN, the observation
  recorded the output's value, and the history loaded.
- Its reader of outputs read an OK output whose resolution is text,
  with the text, and a history observing it loaded.
- The claim check reported a citation of a bundle holding NaN intact.
- The learned-model ledger and the governed model runs handed their
  callers the list, the number or the object holding NaN as the
  document or record.

**The repair.** `canonical.json_object` states once what a reader of
evidence may take as an object. The research ledger refuses a bundle
that is not one, on replay and from its caller. It reads a record's
report that is not one as stating nothing, as it already did for an
observation, and its reader of outputs is total. The learned-model
ledger refuses such a document with `LedgerError`, and the governed
model runs such a record with `ModelRunRefused`. The claim check
reports such a citation broken. The scan of the package's JSON parses
no longer lists the six functions: it finds 31 parses, where it
found 37, 20 with a handler and 11, in nine functions, listed with
the reason they need none.
The two histories written at 699b04b, above, are refused with the
change, each in the ledger's own words.

**Tests.** `tests/test_evidence_objects.py`, new, hands each reader the
five kinds of bytes, with an honest bundle as the control. At 699b04b,
35 of its 38 tests fail.

**Mutations.** Thirteen, in a new spec, `evidence_objects`: EO1 to EO3
in `canonical.json_object`, EO4 to EO10 in the research ledger, and one
each in the learned-model ledger, the governed model runs and the claim
check. The shard plan was regenerated for 143 specs.

Two existing anchors moved with the lines the change rewrote:
`claim_check` CC19 and `research` RS7. Each was re-anchored to the
new line and still removes the same rule, under its old name and
rationale. Every one of the 3,051 committed mutations' anchors
occurs exactly once in its target.

Run here, on this commit's tree: 139 mutations in 11 specs. That is
`evidence_objects` whole, 13; `json_nesting` whole, 35, whose test no
longer lists the six functions; `claim_check` whole, 25, and `research`
whole, 46, whose sources the change rewrote and whose anchors moved;
`mutation_shards` whole, 12; every mutation anchored in `canonical.py`,
in `learned_lifecycle.py` or in the import list's test, in
`agent_incremental`, `witness`, `neural_authority` and
`agent_service_authority`; and the three of other specs anchored within
three lines of a line the change wrote in the research ledger,
`rc_counterfactuals` OV5 and `research_science` OB2 and OB3. All were
killed and every source restored.

Not run here: the other 106 mutations anchored in the five sources, 54
in the research ledger and 52 in the governed model runs, each more
than three lines from any line the change wrote. Their anchors were
checked to match once, as all 3,051 were, and hosted CI runs every spec
whole.

**Hosted evidence.** R60 cites `agent_substrate/learned_lifecycle.py`,
which this change edits, so the hosted run it cites no longer covers
its implementation. The rows whose evidence covers their
implementation go from 7 to 6, as `tests/test_completion_matrix.py`
now states, until the evidence commit after hosted CI.

**AUD-056 (P2), registered open.** Found while correcting this
record: the reader of outputs was made total over values that are not
numbers, and a number below zero is still read. A measurement record
verified through the authority store, with a report that states no
agreement and a bundle stating T = 300 K with a resolution of -5 K, is
observed with that resolution, and the one evaluation holds the value
to the interval from 305 K down to 295 K: `T > 302 K` is SUPPORTED by a
value below 302 K. With 0.5 K it is REFUTED. Reproduced at 699b04b and
with this change. The second reader's verdict computes the same
interval, so it agrees. A quantity refuses a resolution below zero
where it is made, so the package's own producers cannot write such a
bundle, and under admission/2 the agreement a PASS must state replaces
the producer's resolution with a bound that is never below zero; the
reach is a report that states no agreement, under admission/1 or for a
kind no admission rule reads. Not fixed in this commit.

**What is not established.**

- The reader of outputs reads each value's kind, not a number's sign:
  a resolution below zero is still read, and is AUD-056, above. A JSON
  object with the wrong contents elsewhere in these readers was not
  swept.
- The package's own producers write these documents as JSON objects
  with no constant JSON lacks. The authority store admits a record of
  a kind no admission rule reads, citing whatever bytes its proposer
  stored, once a verifier verifies it; that, or a history or store
  written some other way, is the reach.

### Stage 5, tenth pass: a resolution below zero decides nothing (AUD-056)

**AUD-056 (P2), fixed.** Registered open in the ninth pass. A quantity
refuses a resolution below zero where it is made, and so does the
ranking; the readers of a bundle did not. The research ledger observed
a stated resolution of -5 K as it stood, and the one evaluation held
the value to an interval whose lower end is above its upper, so that
300 K supported `T > 302 K`. The claim check, which asks the same
evaluation and computes the same interval for a claim of equality, and
the second reader's verdict agreed with it.

**The repair.** `research.holds_an_interval` states once what bounds an
interval: a finite value, and a resolution that is a finite number no
less than zero. The research ledger's reader of outputs leaves out an
output whose resolution is below zero, as it does one that is not a
number. The evaluation decides nothing on a value that bounds no
interval, INCONCLUSIVE with its reason, and the claim check judges such
a value INSUFFICIENT_EVIDENCE, a claim of equality too. The second
reader's verdict restates the rule in its own code. A history an
earlier build wrote observing such a value is refused on load: with an
evidence store, for values its bundle does not hold; without one, for
the verdict computed on them. The second reader reports that verdict.

Every use of a stated resolution in the package's arithmetic was read
for this: the evaluation, the claim check's interval and its test of a
citation, the widening by a check's agreement, and the agreement checks
in the admission rules and the second reader, which already refused a
resolution below zero. The portable verifier computes its verdict from
its own exact solution, not from a stated resolution, and was read and
not changed.

**Tests.** `tests/test_resolution_bound.py`, new: what bounds an
interval; the reader of outputs; the evaluation, the claim check and
the second reader's verdict, each on a prediction or claim the inside-
out interval would decide the wrong way, with 0.5 K and 0 K as the
controls; the ledger observing such a bundle and deciding nothing; a
history written as an earlier build wrote it, refused with and without
an evidence store and reported by the second reader. At 143c38f, 32
of its 33 tests fail, fifteen of them because `holds_an_interval` is
new; the ledger's control passes.

**Mutations.** Five, in a new spec, `resolution_bound`: NB1 in the
reader of outputs, NB2 in `holds_an_interval`, NB3 in the evaluation,
NB4 in the claim check and NB5 in the second reader. The shard plan
was regenerated for 144 specs.

Run here, on this commit's tree: 47 mutations in 8 specs. That is
`resolution_bound` whole, 5; `claim_check` whole, 25, whose judge the
change guards; `mutation_shards` whole, 12; the four of other specs
anchored within three lines of a line the change wrote, `research`
RS15, `simulation` SM8, `evidence_objects` EO10 and
`rc_counterfactuals` OV11; and the one anchored in the import list's
test, in `agent_service_authority`. All were killed and every source
restored.

Not run here: the other 417 mutations anchored in the three sources,
89 in the research ledger, 327 in the second reader and one in the
claim check, each more than three lines from any line the change wrote.
Their anchors were checked to match once, as all 3,056 were, and hosted
CI runs every spec whole.

**What is not established.**

- A value that bounds no interval for another reason now decides
  nothing too: a value no float holds, where the evaluation raised
  `OverflowError`, and a value of true or false, which it took for one
  or zero. Neither was found in a history.
- Outside the package, the readers of a stated resolution in
  `scientific/` were not swept for this; the quantity refuses one below
  zero where it is made.

### Stage 5, eleventh pass: the egress perimeter (AUD-057 to AUD-059)

`agent_substrate/netauth.py`, CRITICAL in the inventory and read in part
until now, was read in full, every line of its 1,829 at 2e8e7f2. Three
defects were reproduced in it.

**AUD-057 (P1), fixed.** A grant permits address classes, PUBLIC only by
default. `classify_address` took PUBLIC to mean whatever was not
unspecified, loopback, multicast, link-local, private or reserved by the
standard library's flags. The shared address space 100.64.0.0/10 is
none of those and is not global, so it read as PUBLIC, though
`AddressClass.PRIVATE` lists it. A PUBLIC-only grant authorized a
request resolved to 100.64.0.1, and the socket guard, resolving a granted
name itself, connected to it: a probe in this session's container
connected through the guard to 100.64.0.1:443, which is live there, and
closed the connection without sending anything. No test makes such a
connection; each records the connection the guard lets through instead.
An IPv4 address carried in IPv6 was classified by its IPv6 flags:
`::ffff:127.0.0.1` and `::ffff:0.0.0.0` read as PRIVATE, so a grant
permitting private ranges and not loopback reached loopback. Rated P1
rather than the scale's P0 for a security boundary because the host the
grant names still bounds what is asked for; the inside network is
reached when such a name resolves there, which is the case the class
check exists for.

`classify_address` now classifies a mapped address as the IPv4 address
it carries, and an address that is none of the other classes and not
global as PRIVATE. The decision and the guard both ask it.

**AUD-058 (P3), fixed.** A revocation naming no grant, a grant record
carrying no grant and a service record carrying no service raised
`KeyError` out of the reducer, and a revocation naming its grant by a
list raised `TypeError`. Each is refused with `NetworkError` naming its
position. AUD-007's class, in a reducer it did not reach.

**AUD-059 (P1), fixed.** A service contract narrows what a grant permits
on the hosts it claims: the operations under contract and a per-task
budget. Registering one asked nothing of its registrar, under a role
registry too, and a request was decided by the first registered service,
by name, among those claiming its host. An actor holding no role
registered a contract for a host another principal's grant covered, and
both readers took it. A wider contract under a name that sorts first
lifted a narrower one's limits: beside a contract permitting
`GET /v1/read` once per task, one permitting `GET /` a thousand times
made `GET /v1/admin` allowed.

A registration is now refused unless its registrar holds EGRESS_ISSUER
over every host it claims, where it is written and on replay, when a role
registry is in force. A registration claiming a host that a registered
service's patterns also match is refused, with or without one, by
`netauth.patterns_overlap`. The second reader restates both in its own
code.

**Tests.** `tests/test_egress_perimeter.py`, new, 39 tests: the classes,
with the edges of 100.64.0.0/10; the decision and the guard on shared
address space and on a mapped loopback address; the four malformed
records; who may contract a host; when two patterns overlap; the
displacement as it was; one host, one contract with no role registry.
At 2e8e7f2, 28 of them fail, eight because the overlap matcher is new;
two that need an IPv6 socket skip in this session's container, where
none can be made.

**Mutations.** Fourteen, in a new spec, `egress_perimeter`: NP1 and NP2
in the classifier, NP3 to NP8 in the primary's contract rules and its
matcher, NP9 to NP11 in the second reader's, and NP12 to NP14 in the
reducer's refusals. The shard plan was regenerated for 145 specs. Two
existing anchors moved with the lines the change rewrote:
`agent_netauth` E43, on the revocation, and `unknown_actions` UA8, whose
anchor came to match the new refusal as well as its own. Each was
re-anchored and still removes the same rule.

Run here, on this commit's tree: 118 mutations in 9 specs. That is
`egress_perimeter` whole, 14; `agent_netauth` whole, 61, the egress
authority's own spec, whose source the change rewrote in the classifier
and the reducer; `unknown_actions` whole, 10, and `mutation_shards`
whole, 12; and every other mutation anchored in `netauth.py` or in the
import list's test, in `agent_service_authority`,
`agent_snapshot_coherence`, `decided_appends`, `role_authority` and
`t2_closure`. All were killed and every source restored.

Not run here: the other 328 mutations anchored in the second reader,
each more than three lines from any line the change wrote. Their
anchors were checked to match once, as all 3,070 were, and hosted CI
runs every spec whole.

**What is not established.**

- NAT64 and 6to4 addresses are still classified by their IPv6 flags,
  which refuses them under a PUBLIC grant; the address a translator would
  reach is not derived.
- Which role registers a service contract is the owner's to provision
  with the rest of the role registry; EGRESS_ISSUER over the claimed
  hosts is what is asked here.
- Other reducers were not swept for a bare `KeyError` on a malformed
  record in this pass.

### Stage 5, twelfth pass: an answer closes its question (AUD-060, AUD-061)

`agent_substrate/agents.py`, HIGH in the inventory and read in part until
now, was read in full, every line of its 1,396 at 219f377. Its
registration of a principal that is not human asks nothing of the
registrar, by design since AUD-011: a registration is not a grant, and
under a role registry the roles are held there. Two defects were
reproduced.

**AUD-060 (P2), fixed.** An escalation answer moves the question to
ANSWERED, or, from its asker, WITHDRAWN. The directory took any state but
WITHDRAWN on the answer path. An answer whose state was OPEN recorded a
person's answer and its author on a question still open, and the next
answer, by another person, replaced it. `answer()` and `withdraw()` never
write such a record. The second reader refused it, so the two readers
disagreed about the history. The directory now refuses an answer that
moves the question to any state but those two, and one naming a state
that does not exist.

**AUD-061 (P3), fixed.** Eight malformed directory records raised
`KeyError`, `ValueError` or `TypeError` out of the reducer, where every
refusal it makes is an `AgentError`. Each is refused with the
directory's own error naming its position. AUD-058's class, in another
reducer.

**Tests.** `tests/test_agent_directory_records.py`, new, 12 tests. At
219f377, 11 of them fail; the control passes.

**Mutations.** Nine, in a new spec, `agent_directory_records`: AD1 and
AD9 in the answer's state, AD2 to AD8 in the refusals of malformed
records. The shard plan was regenerated for 146 specs.

Run here, on this commit's tree: 91 mutations in 9 specs. That is
`agent_directory_records` whole, 9; `mutation_shards` whole, 12; and
every mutation anchored in `agents.py` or in the import list's test, in
`agent_agents`, `agent_incremental`, `agent_service_authority`,
`agent_snapshot_coherence`, `agent_toctou`, `t2_closure` and
`unknown_actions`. All were killed and every source restored. No
mutation anchored in the directory was left out.

**What is not established.**

- A quorum counts distinct instances, as `ConflictRule.REQUIRE_QUORUM`
  says, so two runs of one agent make two. Separation of duties counts
  them as one party. Nothing outside the directory resolves claims today;
  whether a quorum should count agents is the owner's.
- The remaining reducers were not swept for a bare `KeyError` on a
  malformed record.

### Hosted CI at 219f377: the mapped-address rule was held on one interpreter (D-2026-195)

**What failed.** Read from the API at 16:33 UTC: in the pull-request run
44113499718, mutation shard 2 failed. `egress_perimeter` exited 1 with
NP1 SURVIVED, 13 of its 14 mutations killed; the shard's fifteen other
specs passed. Every other check of the two runs that had finished had
passed. The push run's shard 2 was still running.

**The cause.** The interpreter, not the change. Asked of an IPv4 address
carried in IPv6, CPython 3.12.13 and 3.13.17 answer each of the seven
flags `classify_address` reads as the IPv4 address carried, for each of
eleven addresses tried. CPython 3.12.3, which this container's
environment is built on, answers six of them otherwise for at least one:
`::ffff:127.0.0.1` is not loopback and `::ffff:0.0.0.0` is not
unspecified. NP1 takes away the line that reads the address carried. On
3.12.13 nothing a test can ask tells NP1 from the code; on 3.12.3 it
does, and here NP1 was killed. The mapped-address half of AUD-057
reproduces on 3.12.3 and not on 3.12.13, and its test held the rule only
where the interpreter reads the address as IPv6. Hosted CI's shards run
under the CPython 3.12 `uv sync` provides (D-2026-194 read 3.12.16).

**Reproduced here** under CPython 3.12.13, with the locked
environment built on it. At 0278dcf, whose classifier and egress tests
are 219f377's, `egress_perimeter` kills 13 of its 14 mutations, NP1
SURVIVED, as hosted. Under 3.12.3 it killed all 14 at 219f377.

**The repair.** A test puts back the older answers, `is_loopback` and
`is_unspecified` read as IPv6, and holds `::ffff:127.0.0.1` as LOOPBACK
and `::ffff:0.0.0.0` as SPECIAL, with `::1` and `::` as controls. The
classifier's code is as committed; its docstring, the test module's and
AUD-057's register entry say which interpreter the mapped-address half
reproduces on.

**What was run.** `egress_perimeter` whole, on this commit's tree,
under CPython 3.12.13 and under 3.12.3: 14 of 14 killed under each, NP1
by the new test, and every source restored. No other mutation is
anchored within three lines of a line the change wrote, and no other
spec runs the changed test file. The shard plan is unchanged.

### Stage 5, thirteenth pass: the second reader read in full (AUD-062 to AUD-067)

`agent_substrate/reconstruct.py`, CRITICAL in the inventory and read in
part until now, was read in full, every line of its 5,347 at 0278dcf.
Six defects were reproduced. One of them is in the primary as well.

**AUD-062 (P0), fixed.** An admission asks that the report be captured
by a governed verification task standing VERIFIED before the
transition. Both readers of origin took any `task.evidence` record
naming the task as a capture of it, from any actor, at any position
before the verdict. One record by another principal, naming a report it
wrote itself, made that report read as the check's, and the store
admitted a result on it. Reproduced in a governed run: the report was
the genuine one with its agreement's resolutions divided by a thousand,
and `decide` returned VERIFIED. A capture is now the runner's, made
while its task executes, in the origin view, the duplicate's answer,
the second reader's task replay and the decision proof. A check task
whose history already holds such a record is refused by its own
separate-process verification.

**AUD-063 (P1), fixed.** Given an authenticator, the second reader
refused the records it does not attest and decided admissions on a task
replay, and research proofs on subsystem replays, that read the history
without it. The authenticator now reaches both.

**AUD-064 (P1), fixed.** The directory admits a HUMAN by the bootstrap
or by an active human. The second reader also took one admitted by a
name the log never admitted, or by a retired human, and that human's
answer to an escalation.

**AUD-065 (P2), fixed.** A transition naming a starting state the replay
does not have is refused by the store and the task projection. Both
independent readers applied it, judged from the state they had.

**AUD-066 (P2), fixed.** The store counts a policy version that is an
integer. The second reader counted any, and a bound promotion stood on
a policy the store says was never published.

**AUD-067 (P2), fixed.** The read path's check walks the capability
chain. The second reader asked only of the capability a read cited, and
counted a read under a child of a revoked grant.

**Tests.** `tests/test_second_reader_rules.py`, new, 28 tests. At
0278dcf, with the runner's name supplied where the constant is new, 21
of them fail; the 7 controls pass. One existing case met the new rule:
`tests/test_scientific_invalidation.py` attaches bytes to a check task
after its verdict, under the runner's name, and asked that the second
reader's task replay refuse nothing. That record is no capture now, so
the case asks that the replay refuse it by name, at its position, and
nothing else; what the case asked before it still asks. A run of the
whole suite on this tree before that change failed there alone.

**Mutations.** Twenty, in a new spec, `second_reader_rules`: SR1 to SR8
the capture rule, SR9 to SR13 the authenticator, SR14 and SR15 the
HUMAN rule, SR16 and SR17 the starting state, SR18 the version, SR19
and SR20 the chain. Two existing anchors moved with lines the change
rewrote, `agent_second_reader` D9 on the HUMAN rule and
`replay_origin_view` RV10 on the admission's task view; each was
re-anchored and still removes the same rule. A first run on this
pass's tree left six alive, each a check the change had made
redundant or a rule the cases struck twice:

- `scientific_invalidation` SI10 and `scientific_authority_replay` SA9
  and RX5 removed the check that a capture preceded its task's
  verdict. The capture rule refused the same late record first: a
  task executes only before its one verdict. The checks were removed,
  leaving the capture rule the one guard; each of the three was
  re-anchored on it and is killed by the case that names its intent,
  and SI11 follows its rewritten line.
- `governed_run` GR1 removed the prefix view's copy of the history's
  roots, which no reader asks for now that the proof hands each one
  the roots. The copy was removed and GR1 re-anchored on the
  hand-off; SR13 and `freshness` FR39 follow the call as written.
- SR5 and SR6 each removed one half of the store's capture rule, and
  every forged record in the cases broke both halves. Two cases
  break one half each: the runner's name outside the execution, and
  another principal while the task executes, with the check's
  separate verification, which refuses that run first, set aside.

The shard plan was regenerated for 147 specs.

Run here, on this commit's tree: 525 mutations in 51 specs. That is
`second_reader_rules` whole, 20; `mutation_shards` whole, 12; and every
other mutation anchored in `reconstruct.py`, `governed_model.py` or
`governed_tasks.py`, 492, or in the import list's test, 1, in the 49
other specs that hold one. All were killed and every source restored.

**What is not established.**

- The research ledger, and the second reader's research replay after
  it, read a scientific record's state from its transitions unjudged,
  by stated design ("Read, not judged: the store judges them"). A
  consumer that loaded the research ledger without the store would take
  an observation from a record whose transition the store refuses. The
  readers here that decide on research also load the store, and the
  decision proof reads the record's state from the authority replay.
  Recorded, not changed.
- On an unauthenticated log any writer may still record under the
  runner's name. A governed history's attestations bind it.
- `_attested` restates the two other readers' authentication beside
  `reconstruct`'s own block rather than replacing it, which leaves the
  mutations anchored on that block as they were.
- The second reader's scheduler rules ask nothing of who dispatches a
  job, bound neither a lease's end nor one renewal's length, and check
  nothing of a priority change. Whether the scheduler's reducer holds
  those is for the scheduler pass.
- A capability expiry that is not an integer reads in the second reader
  as one that never expires. The capability ledger builds every grant
  through its validating constructor. Not reproduced.

### Stage 5, fourteenth pass: the scheduler read in full (AUD-068 to AUD-071)

`agent_substrate/scheduler.py`, read in part until now (its catch-up
paths and the position bookkeeping), was read in full at c82541e, all
1,901 lines, beside the second reader's scheduler rules. The questions
the previous pass left for it are settled below. Four defects were
reproduced, each a rule the writer held and its replay did not.

**AUD-068 (P2), fixed.** `enqueue()` refuses a resource need that is
not a whole, non-negative number of a named resource, and a citation
that is not a digest; replay restated neither. An enqueue appended by
its own submitter with a need of `'many'` slots made readiness, which
is documented as total, raise, so `ready_queue()` and `reconcile()`
raised for the whole queue. One needing -5 slots let five jobs be
dispatched at a capacity of two. Both are refused on replay now, at
their position, and the second reader restates both. It also read clean
an enqueue naming a lease end, or waiting on a job never enqueued, on a
cancelled one or on more jobs than the scheduler allows, all of which
the primary refuses; it restates those rules now too.

**AUD-069 (P2), fixed.** A lease may be renewed sixteen times, and
nothing bounded how far one grant reached: `dispatch()` and a renewal
each took 10**15 positions, and both readers took a dispatch's end from
its record, so a dispatch appended by another principal, naming itself
the holder and an end of 2**62, held the job past every reconcile.
`MAX_LEASE_SEQS`, a million positions, now bounds one grant at the
writer and on replay in both readers, so no attempt holds a job past
seventeen million positions from its dispatch.

**AUD-070 (P2), fixed.** Replay converted a priority with `int()` before
checking it, so `'0'`, 0.7 and True were priorities the writer refuses;
the second reader took any, so a history the primary refuses for a
priority of 99 read clean there. Replay takes the form as written now,
and the second reader restates the form and the bounds.

**AUD-071 (P3), fixed.** Twelve malformed records raised KeyError,
ValueError or TypeError out of the reducer, AUD-058's class again; a
position or a count written as `'7'` or True was taken by conversion,
and so were a dependency or citation list written as a map, and a
resource map written as pairs. Each is refused in the reducer's words,
at its position.

**The previous pass's questions.**

- Who dispatches a job is asked by neither reader, nor by the writer.
  `dispatch()` takes its actor as given, and readiness asks the dispatch
  policy about the job's submitter rather than about whoever dispatches.
  A principal that can append a scheduler record can hand a READY job
  to itself and, as its holder, report it SUCCEEDED. Under both shipped
  policies every principal may dispatch, so no refusal is bypassed
  today. A job's state moves the queue only: an admission asks the task
  machine's verified tasks, not the scheduler's jobs. Whether a dispatch
  is bound to a principal is an owner decision.
- A lease's end and one renewal's length were bounded nowhere: AUD-069.
- A priority change: the primary re-runs the policy gate on a raise at
  the position it was made. The second reader cannot, because the policy
  the scheduler asks is its constructor's and the log does not name it;
  it now restates the form and the bounds (AUD-070).

**Tests.** `tests/test_scheduler_replay_rules.py`, new, 56 tests. On
the previous pass's tree, with the bound supplied where the constant is
new, 51 of them fail; the 5 controls pass. Two existing cases met the
restated rules: `tests/test_agent_differential.py` enqueued a job with no
priority in its reproducer of D-2026-38 and in that reproducer's
anti-vacuity control, and the second reader now refuses such an
enqueue, as the primary does. Each now enqueues at priority 9, as the
writer writes it, and asks what it asked before.

**Mutations.** Thirty-six, in a new spec, `scheduler_replay_rules`:
SK1 to SK6 the enqueue, SK7 to SK10 the bound on one grant, SK11 a
priority's form, SK12 to SK18 the malformed records, SK19 to SK26 the
second reader, SK27 to SK30 an enqueue's lease end and the forms of its
lists and its map, and SK31 to SK36 the second reader's rules for an
enqueue's lease end and what a job waits on. No existing anchor moved. The shard plan was regenerated
for 148 specs.

Run here, on this commit's tree: 156 mutations in 12 specs. That is
`scheduler_replay_rules` whole, 36; `mutation_shards` whole, 12; and
every other mutation anchored in `scheduler.py`, 91, in the second
reader's scheduler rules, 16, or in the import list's test, 1, in the
ten other specs that hold one. All were killed and every source
restored.

**What is not established.**

- Who cancels is asked on the write path alone, as who dispatches is:
  the `scheduler.cancel` gate is not re-run on replay. Both shipped
  policies allow every principal to cancel.
- The dependency half of readiness is not re-derived on replay: a
  dispatch of a job whose dependency has not succeeded is accepted by
  both readers, though the writer's `dispatch()` re-checks it. The
  evidence, capability and policy halves cannot be re-derived by a
  reducer that holds no resolver, capability set or policy binding.
- Lowering a priority needs no reason on replay, where `set_priority`
  asks one for every change. Not changed.
- `dispatch()` computes a lease's end from the position it read before
  taking the writer's lock, so under contention the lease is shorter
  than asked by the records appended between. Not changed; the bound
  holds for every end the writer can compute.

### Stage 5, fifteenth pass: the governed task runner read in full (AUD-072 to AUD-074)

`agent_substrate/governed_tasks.py`, read in part until now, was read in
full at c82541e, all 2,788 lines, beside the second reader's task replay.
Four findings were reproduced: three defects, fixed, and one question
for the owner.

**AUD-072 (P1), fixed.** The task projection folded every create into a
new task under the id it named. A governed run standing VERIFIED,
followed by a create reusing its id, by its submitter or by any actor
naming itself submitter, read CREATED under the second record's tool and
submitter, with no executor. `_tool_of`, which picks the spec a task is
verified and compensated against, still read the first create. The
second reader refused the second create, so the readers held different
histories. The projection refuses it now.

**AUD-073 (P3), fixed.** Fifteen malformed task records raised KeyError,
ValueError or TypeError out of the projection, AUD-058's class once
more. Each is refused in the projection's words, at its position.

**AUD-074 (P2), fixed.** The second reader named a task by the record's
target when the payload named none, where the primary names it by the
payload alone, and folded creates naming no tool or no inputs digest,
which the primary refuses. It notes each and folds none.

**AUD-075 (P2), the owner's.** Under a role registry a task move
claiming SUBMITTER, WORKER or VERIFIER needs PROPOSER, EXECUTOR or
VERIFIER over the tool. One claiming SCHEDULER or SYSTEM needs nothing,
by stated design: those roles move a task for the control plane. Their
moves include rejecting and cancelling a task and moving a VERIFIED task
to INVALIDATED, which withdraws the origin of every result resting on
it. A principal no grant names did each, through `invalidate()` and by
records appended directly, and both readers held every move. On a
governed history, every record signed, a registered party no grant
names signed the same invalidation, and the separate process confirmed
the history as well. The record
authority binds its own SYSTEM to VERIFIER or PROMOTER over the kind,
and the trust-boundary matrix named only the three granted roles; it
says now that no grant stands behind the other two. Which principal the
control plane is, and which role stands behind it, is the owner's to
decide. Nothing it reaches forges a verdict: no SCHEDULER or SYSTEM move
ends in VERIFIED.

**Tests.** `tests/test_task_projection_records.py`, new, 23 tests. On
the previous pass's tree 20 of them fail; the 2 controls pass, and so
does the one that measures AUD-075.

Three existing tests met the new rules, and each still asks what it
asked. `tests/test_agent_governed_tasks.py` read the transition rule's
source for the record's claimed source state as `TaskState(p["src"])`;
the claim is read now through `_task_state`, and the test reads that.
The AUD-047 cases in `tests/test_agent_second_reader.py` set aside a
task record whose id is a list, which the task replay now refuses in its
own words before any lookup; for that reader the case is a create whose
dependency list is a number, which still reaches the guard, and the
honest create after it names its inputs. And the sweeps in
`tests/test_agent_readers_never_raise.py` built every record under an
actor no plain value names, so a create's submitter check stopped each
one short: without the guard, the sweep of registered actions found
nothing the task replay raised on. Its records are now the actor's own,
and that sweep finds the task replay raising again.

**Mutations.** Ten, in a new spec, `task_projection_records`: TP1 the
second create, TP2 and TP3 a create's fields, TP4 to TP8 the malformed
records, TP9 and TP10 the second reader. No existing anchor moved. The
shard plan was regenerated for 149 specs. A first run on this pass's
tree left one alive: it removed a check that a lease is a mapping, which
the lease's own constructor, its refusal caught just below, already
made. The check is removed, and that mutation with it.

Run here, on this commit's tree: 160 mutations in 28 specs. That is
`task_projection_records` whole, 10; `mutation_shards` whole, 12; and
every other mutation anchored in `governed_tasks.py`, 109, in the second
reader's task replay, 28, or in the import list's test, 1, in the 26
other specs that hold one. All were killed and every source restored.

**What is not established.**

- `_execution_record` answers with the last `task.execution` record for
  a task. On any history the projection accepts that is the lease
  holder's, made while the task executed; on one it refuses, recovery
  does not run.

### The campaign baseline: 9a918a1

The whole-PR campaign starts from the head of the pull request as pushed,
9a918a1, with origin/main at 096fb90 as the merge base.

- **The change set.** 313 commits and 1,081 changed files: 665 added,
  384 deleted and 32 modified, with no renames. GitHub's count for the
  pull request is the same: 1,081 files and 313 commits.
- **The ledger.** `docs/audit/pr17_audit_ledger.json`, sha256
  110482b4894195e7…, with `check` reporting 0 problems:

  | Disposition | Files |
  |---|---|
  | REVIEWED_IN_FULL | 89 |
  | REVIEWED_IN_PART | 22 |
  | NOT_REVIEWED | 852 |
  | AUDIT_ARTIFACT | 92 |
  | INSPECTED_BINARY | 20 |
  | CHECKED_GENERATED | 4 |
  | CHECKED_DATA | 2 |

  Of the 852 not reviewed, 365 are deletions.
- **The register.** `docs/audit/findings.json`, sha256 7a26cb55ee3669f6…:
  75 findings. 69 are FIXED, 5 are the owner's (AUD-001, AUD-010,
  AUD-019, AUD-035 and AUD-075) and 1 is OPEN (AUD-040).
- **The environment.** Linux 6.18 on 4 CPUs. CPython 3.12.3 in the
  repository's `.venv`, and 3.12.13 as the second interpreter, each with
  the same 72 distributions (sha256 of their sorted names and versions
  8e311a57535b4bc5…). `uv.lock` has sha256 64ce13c43a2d3882….
- **Verification at 9a918a1.** The full suite passed 7,699 tests and
  skipped 22, in 12 chunks. On the hosted side, all 44 check runs were
  green, read from the API.
- **Regeneration.** The documented chain was run over the committed tree
  in a clean worktree. It changed three derived files: the crate's size
  of `final_manifest.json` (123,680 bytes stated, 124,050 held) and the
  two manifest files' records of the crate. A second run changed nothing.
  The committed tree was one round short of its fixed point, and every
  check had passed. This is AUD-076, below.

### Stage 5, sixteenth pass: the provenance chain (AUD-076 to AUD-078)

These were read in full: `ro_crate_tools.py`,
`tools/ro_crate_conformance.py` with its test and its mutations,
`MANIFEST_BOUNDARY.md` and `RO_CRATE_PROFILE.md`. Three findings were
reproduced at 9a918a1 and fixed.

**AUD-076 (P2).** The crate states each file's size, the manifest's among
them, and the manifest hashes the crate. The documented order built the
crate first, so the crate stated the size the manifest had before. Six of
the branch's forty latest commits were committed this way, the head among
them. The validator compared no size with its file: a crate stating
`uv.lock` as one byte validated. It now compares every stated size,
including the manifest pair's. Section 4 of `MANIFEST_BOUNDARY.md` runs
the crate and the manifest twice, and says to repeat the pair until both
checks pass. The section also named seven of the ten generators that
rewrite a tracked file on every change, and not the audit's ledger. It
names each now, in an order whose second run changes nothing, with every
check passing.

**AUD-077 (P3).** Any data entity whose checksum began "not-embedded",
the manifest pair's exemption, went unchecked. A crate marking every file
so verified nothing and validated. A data entity at `/etc/hostname`, with
its checksum and size, also validated. The exemption now belongs to the
pair alone, and a data entity must name a path inside the tree.

**AUD-078 (P3).** Twenty-five malformed crates raised out of the
validator, whose own rule is that a crash is not a refusal. Two refusals
made before its checks wrote no verdict, so the report kept the last one:
VALID, over a crate just refused. Each is now refused in the validator's
own words, and every verdict is written.

**Tests.** `tests/test_ro_crate_conformance.py` gains 33 tests:

- the crate rebuilt from the tree equals the committed one;
- a stated size is held to its file;
- the exemption;
- the tree;
- 25 malformed crates;
- the verdict file;
- the documented order, against the ledger's table of generators.

All 33 fail at 9a918a1. The 14 tests already in the file pass at both
commits. The control test now asks that each negative control be refused
for its own reason: a control refused for anything else does not test
what it is named for. In `tests/test_manifest_policy.py` the check of the
validator's command line asserted `"VALID"` in the upper-cased output.
That held whatever the verdict, since the first line reads "RO-Crate
validation". It asserts the verdict line now.

**Mutations.** Sixteen were added to `ro_crate_conformance`, RC10 to
RC25. They cover:

- the size check;
- the exemption;
- the tree;
- the shape and the depth;
- the parser's and the file system's errors;
- the early verdict and its reason;
- the builder's sizes and exemptions;
- the descriptor, type and description reads;
- the documented order: a generator left out, and the pair run once.

The spec keeps its measured weight (`tools/mutation_shards.py` says why),
so the shard plan is unchanged.

Run here, on this commit's tree: 37 mutations in 2 specs,
`ro_crate_conformance` whole (25) and `mutation_shards` whole (12). These
are the only specs holding a mutation anchored in a file this pass
changed. All were killed, and every source was restored.

**Hosted evidence.** R65 is the row the crate's job evidences. It read
COVERS_CURRENT_IMPLEMENTATION at 9a918a1 and reads
PREDATES_CURRENT_IMPLEMENTATION now, because its code changed after the
run that evidenced it. Its two stack rows, `ro-crate` and `slsa-sigstore`,
read unsatisfied until a hosted run of this commit is attached: 57
unsatisfied, up from 54. Nothing is attached here.
`tests/test_completion_matrix.py` pins the number of rows whose
evidence covers their code, so that it moves only deliberately. It
falls from 6 to 5 here, and the test's comment says why.

**What is not established.**

- The community validator's verdict on this crate. That validator runs
  only on a hosted runner (`tools/ro_crate_conformance.py`). The crate's
  keys and entities are unchanged; only regenerated values differ.

### Hosted CI at fddfdf6: SM4 was killed only by the harness's bound (D-2026-196)

**What failed.** Read from the API: in the pull-request run 44392500106,
mutation shard 4 failed. `simulation` exited 1, with SM4 killed only by
the harness's 300-second bound and its other 14 mutations killed by
tests, and the run's `mutation-matrices` check failed with it. The push
run 44392484601 passed the same shard on the same commit. Of the
commit's 44 check runs, those two failed. Gate I was not met at fddfdf6.

**The cause.** The interpreter, through the search's seed. Hypothesis
seeds the derandomized gateway simulation from a digest that takes in
the machine's source as `tokenize.untokenize` rewrites it, and CPython
3.12.3 and 3.12.13 rewrite its three backslash continuations
differently. With SM4 in place, under 3.12.3 the search found the corner
and shrank it in 28 seconds. Under 3.12.13 it found it by a longer
program and shrank it for 300 seconds, until Hypothesis's own limit
stopped it, and the run took 320. The shrink alone used the harness's
whole bound.

**The repair.** Fixed paths through the same machines, their rules and
their invariants, each defined before its file's search, for the three
kills the search took more than half the bound to make under 3.12.13:

- SM4, a recovery outcome inside the lease, NOT_SENT before a dispatch
  and LOST after it;
- SM1, the budget as a ceiling;
- SM9, disagreeing observations.

The machines and their digests are unchanged.

**What was run.** `simulation` whole, on this commit's tree, under
CPython 3.12.13 and under 3.12.3: 15 of 15 killed under each, by the same
tests, and every source restored. The new paths kill SM1, SM3, SM4, SM6
and SM9; D-2026-169's path kills SM7; the searches kill the other nine.
Every fixed path passes under three hash seeds on each interpreter.

### Stage 5, seventeenth pass: the inference gateway read in full (AUD-079 to AUD-082)

Wave A of the campaign. `agent_substrate/inference.py`, read in part
until now, was read in full at fddfdf6, all 1,513 lines, with its test
file, `tests/test_inference_gateway.py`, also read in full. The worker,
`agent_substrate/_inference_worker.py`, was read again and is unchanged.
The gateway's lifecycle was checked step by step against the second
reader's restatement:

- the budget;
- the reservation, at its worst case;
- the dispatch, written before the call;
- the provider, behind its process boundary;
- the response and its settlement;
- the transcript;
- the proposal and its binding.

Four findings were reproduced. Three were fixed, and one is open.

**AUD-079 (P2), open.** The gateway refuses a reservation only when its
writer is the request's caller. Under a role registry it asks the
registry nothing, and nor does the second reader. On the adversarial
evaluation's governed world, after its legitimate run, the registered
colleague whom no grant names signed three records for the run's agent
under the run's budget: a reservation, its dispatch and an OK result.
Every record authenticated. The gateway held the colleague's response
as the request's answer. The second reader and the separate process
noted nothing, and the binding check passed a proposal made from it.
Filed under an objective's next step, such a request is the one the
research controller resumes. The mechanism is fixable here: a grant over
the budget, which the registry's scopes do not yet name. It is scheduled
with AUD-075's scheme. No verdict is forged this way, since an answer is
input to the governed path.

**AUD-080 (P3), fixed.** Six malformed inference records raised
TypeError out of the gateway's fold, AUD-058's class once more. Each is
refused in the fold's words, at its position.

**AUD-081 (P3), fixed.** If recovery settled an attempt between its
reservation and the check for cancellation, infer() raised its internal
_Settled. It now returns what the log holds, as it already did after a
dispatch.

**AUD-082 (P3), fixed.** The provider boundary read the worker's reply
as a mapping before asking whether it was one, so the refusal written
for that case was never reached. The gateway caught the exception and
settled the attempt, so no attempt was left open. The reply is now
refused in the boundary's words.

**Tests.** `tests/test_inference_gateway.py` gains 12 tests. Eleven are
regression tests, ten of which fail at fddfdf6 by raising. The eleventh,
a body that is not base64, was refused there too, in the decoder's
words, and is held to the boundary's. The twelfth measures AUD-079 and
passes at both commits.

**Mutations.** Seven were added to `inference_gateway`, MR1 to MR7:

- the two names, and the names before their repeats;
- the cancellation's settlement;
- the reply's form, the body's form and the body's decoding.

No existing anchor moved. The spec keeps its measured weight, so the
shard plan is unchanged.

Run here, on this commit's tree: 89 mutations in 8 specs. These are
`inference_gateway` whole (52), `simulation` whole (15),
`mutation_shards` whole (12), and every other mutation anchored in
`inference.py` (10), held by the 5 other specs. All were killed, and
every source was restored.

**Read and not changed.** The reservation's arithmetic and lease, the
settlement rule, the lease and outcome rules of the fold, the policy
freshness check and the binding check each agree with the second
reader's restatement. The input bound assumes no tokenizer emits more
tokens than bytes, plus 256 for framing. It is stated as an assumption,
and a provider reporting more is recorded as an overrun, not trimmed.

**What is not established.**

- How the gateway behaves with a live provider, which needs an owner
  decision (OD-1).
- Whether an escaped lone surrogate in raw text shown as context raises
  out of the context builder, as `.encode("utf-8")` would. Through the
  model's own answers it does not: the research state is shown
  re-serialized as ASCII JSON, and a run carrying one in a hypothesis
  concluded. Memory and retrieved text are Wave B's.

### Stage 5, eighteenth pass: what a model is shown, read again (AUD-083 to AUD-086)

Wave A of the campaign, its second part. `agent_substrate/proposals.py`
and `agent_substrate/context.py`, each read in full in an earlier pass,
were read in full again at 8f0714e, all 711 and 648 lines. They were read
for what the inference lifecycle hands them: the context a model is
shown, and the envelope its answer becomes. Four defects were reproduced,
and all four are fixed.

**AUD-083 (P3), fixed.** A citation's line numbers were checked with
`isinstance(n, int)`, which a boolean passes. An envelope citing lines
true..true parsed, true read as line 1. The envelope's other numbers
each refuse a boolean, and these do now.

**AUD-084 (P3), fixed.** A context item's text was asked to be a str,
and a str need not encode as UTF-8. A lone surrogate, which an escaped
one in JSON decodes to, has no UTF-8 bytes, and `build()` raised
UnicodeEncodeError where it digested the text. Canonical JSON writes
such a string as its escape, so a record in the log can carry one and
read back with it. On the adversarial evaluation's world, a source item
holding one made the research controller's step raise out of the
controller, which records a refused context only for ContextError. The
builder refuses the item where it is added, in its own words, and the
step is the refusal; nothing is shown or sent. A source that is not a
name is refused there too.

**AUD-085 (P3), fixed.** A manifest read back was held to its key sets,
its tiers and its summary claims, and taken as written otherwise. Each
of 22 one-field changes no builder makes was read back as a manifest, a
budget of true and a byte count of "18" among them, and so was a
manifest past the item bound. The gateway held one with a byte count of
true as a context a reservation could name. The reader refuses each in
its own words now.

**AUD-086 (P3), fixed.** The gateway and the second reader held
different contexts. The gateway's test was its reader and the digest of
what it read; the second reader's was the digest of the record, and
nothing else. A table of 2,772 records was built from a builder's
manifest, one field set to one of 18 values or taken out, under either
digest a writer might state. The second reader held 849 of them that the
gateway did not, an item of no tier and an unknown field among them, so
a reservation the gateway refuses stood granted there. The gateway held
20 that the second reader did not: a record leaving out a field its
reader fills in, stating the full form's digest. The gateway now holds a
context only when the stated digest is both the record's and its
reading's. The second reader restates the manifest's form and rules in
its own words (`_ctx_manifest_held`). On the table both hold the same
205.

**Tests.** 38 cases in 14 test functions, two of them controls:

- `tests/test_agent_context.py`, 28;
- `tests/test_proposal_ingress.py`, 3;
- `tests/test_adversarial_scenarios.py`, 1;
- `tests/test_inference_gateway.py`, 6, the table among them.

Each of the 36 regression cases fails at 8f0714e: by not refusing, by
refusing in other words, by the readers' disagreeing, or, in the
controller's step, by raising UnicodeEncodeError. The two controls pass
at both. `tests/test_completion_matrix.py` records that R34's hosted
evidence now predates `context.py`, which it cites: 5 rows covered
become 4.

**Mutations.** 28 were added:

- X34 to X45 in `agent_memory_context`, the builder's and the reader's
  new refusals;
- PI20 in `proposal_ingress`, the boolean line number;
- MX1 to MX15 in `inference_gateway`: the gateway's digest of the
  record, and each rule the second reader restates.

No existing anchor moved. The three specs keep their measured weights,
so the shard plan is unchanged. MX7, which takes away the second
reader's own check of the budget, survived the first run: every budget
the table set was refused by the rule that the use fits the budget as
well. The table gained a budget of 1e9, a float no count is and above
any use, which only the budget's own rule refuses, and kills MX7.

Run here, on this commit's tree: 229 mutations in 12 specs. Whole specs:
`adversarial_eval` (10), `agent_memory_context` (90), `inference_gateway`
(67), `proposal_ingress` (30) and `mutation_shards` (12). Also every
other mutation anchored in `inference.py`, `proposals.py` or
`context.py` (19, in the 7 other specs that hold one), and HT16 in
`history_time`, the one other mutation anchored in the second reader's
inference readers. All were killed, and every source was restored.

**Read and not changed.**

- `ProposalEnvelope.parse` serializes a record before it bounds its
  depth, and catches only TypeError and ValueError. At each depth
  probed that `json.loads` reads, from 500 to 9,750, under CPython
  3.12.3 and 3.12.13, it refused the record in its own words, nested
  deeper than 8. From 10,000, `json.loads` itself raised RecursionError.
  Not reproduced.
- The receipt fold refuses a malformed envelope without naming its
  position. It refuses, and in the parse's words.
- The redactor is asked of each item before any text is digested.

**What is not established.**

- A manifest is not checked against the bytes it describes. An item's
  byte count and digest are as its builder stated them, and the text is
  not in the log.
- The second reader's restatement holds the manifest's rules as they
  stand. A change to the form is made in both readers, and the table
  test is the check that they agree.

### Stage 5, nineteenth pass: the cheap load held to the full one (Wave B, part 1; AUD-087, AUD-088)

Wave B of the campaign is memory and replay. This pass takes its first
part: the authority store's checkpointed load, `AuthorityStore.load_from`,
held to a replay from genesis; what authenticates the anchors it rests on;
and how long a record altered before a checkpoint goes unseen. No defect
was found in the load. Two were found in what the mutation harness's
matrices count, and both are fixed (AUD-087, AUD-088).

**Hosted CI at 8f0714e and bd818f8.** Read from the API: at each commit,
all 44 check runs completed and passed, in eight workflow runs, the 16
mutation shards and both mutation-matrices aggregates among them. Gate I
is met at both. At 8f0714e the runs are 44603516543, 44603516413,
44603516457, 44603516778 and 44603516493 (push), and 44603531136,
44603531178 and 44603531203 (pull request). At bd818f8 they are
44624122611, 44624122897, 44624122628, 44624122641 and 44624122627 (push),
and 44624135034, 44624135085 and 44624135088 (pull request). The mutation
shard holding `agent_checkpoint` took 61 of its 150 minutes at bd818f8.

**The differential.** `tests/test_agent_checkpoint.py` gains a search,
`test_a_load_from_any_checkpoint_agrees_with_a_full_load`, and the fixed
paths in front of it. A history is a short program of operations written
through the stores: records created, moved along the model's edges, moved
where no edge goes, and created again under their idempotency keys; one
record made to rest on another, and the cascade through it; policy
versions published, expiring and withdrawn, and a binding to their
publisher; a wall clock set forward and back; checkpoints; and writers
reopened from a full read or from their own newest checkpoint. The clock
is the `time` the log, the policy store, the store and the checkpoint
module read, replaced by one the history sets. Each checkpoint a history
took is copied alone into a store of its own and loaded from it, a
checkpoint required. The load is held to the full one twice: on the
snapshot, and on what the store holds read past `snapshot()` (its records,
keys, policy view, binding, the time the history reached, its position and
its canonical set), since a field `snapshot()` itself dropped would be
missing from both sides of the first comparison.

Measured on the 200 histories the search draws, counted under CPython
3.12.3 and again under 3.12.13, with the same counts under each: 2,724
operations; 208 checkpoints in 135 histories; restored there, idempotency
keys at all 208, evidence at 123, a record's policy at 93, policies at 87
(both of the two at 32), dependencies at 22, stale reasons at 20, the
binding at 12 and a withdrawal at 10; 1,327 moves, along 13 of the model's
14 edges. No history took PROMOTED to REVOKED, four other edges were taken
once or twice, no checkpoint was followed only by records earlier than the
time it restored, and none was followed by a promotion under a binding it
restored. So four fixed paths come first, collected before the search:

- a policy published, bound and withdrawn before a checkpoint, and a
  writer restarted from it asked to promote on that policy, which it
  refuses;
- a version expiring 60 seconds after it is published, the clock moved 100
  seconds on and a record written, the clock set back 60 seconds and a
  checkpoint taken, and a writer restarted from it asked to promote, which
  it refuses, judging at the time the history reached;
- a record made to rest on another, promoted, and cascaded STALE for a
  stated reason, before a checkpoint;
- every one of the 14 edges, by seven records, with four checkpoints
  between them, the log checked to hold each edge.

At every checkpoint of every history and path, the cheap load held what
the full load held.

**How long an altered record goes unseen.** A record before a checkpoint,
altered in place and at its width
(`test_how_long_an_altered_prefix_goes_unseen`, and the search's last
block, reached in 135 histories):

- the cheap load does not read it, and says so: `loaded_prefix_verified`
  is False, and its snapshot is the full load's;
- a writer holding an anchor past it does not see it: its appends check
  what follows the anchor, and it extends the altered history, as the
  log's module states;
- the store `load_from` returns holds no anchor of its own, so its first
  write reads the whole log, and refuses it;
- a fresh handle's first append, a full load, `log.verify()` and the next
  checkpoint each read the whole chain, and refuse it, and so does the
  anchored writer once `full_verify_every` is 1.

It goes unseen until the next read of the whole chain, which a live
writer's own appends never make unless `full_verify_every` is set.

**What authenticates the anchors.** Read, not changed. The checkpoint file
is authenticated by nothing: its self-hash is recomputable by whoever can
write it, and a test says so. The `checkpoint.state` record, under the
hash chain, pins the snapshot's digest to its position (D-2026-30), and
`load_from` refuses a checkpoint no such record names, or names with
another digest. The record an anchor names must parse, sit at the anchor's
seq and hash to its hash, at the anchor's offsets. Under an authenticator
`load_from` reads every record, since a snapshot says nothing about who
wrote the records before it.

**Mutations.** CD1 to CD15 are added to `agent_checkpoint`: each takes one
field out of the snapshot as it is written or restored, or keeps the cheap
load from folding the checkpoint's own record. At bd818f8 the spec's five
suites killed 2 of the 15, CD1 and CD5, by the one fixed differential they
held, and 13 survived. Whether a test elsewhere caught them was then asked
of every test a trace found reaching the restore, the snapshot or the
cheap load at all: 59 tests in 23 files, traced in each test's process and
in the subprocesses that keep its environment. Each of the 13 was run
against them at bd818f8 by node id, the 42 that reach the restore or the
cheap load for a mutation of either and all 59 for one of the snapshot,
each run with its own bytecode cache, after a green baseline and an inert
edit that kept it green, with the source restored after each and the
baseline green again at the end. Nine were killed there, by the first test
to fail: CD2, CD6 and CD7 by the long-horizon campaign's checkpointed
load, CD4 by the resumable campaign, CD8 and CD14 by the harness
demonstration's generic leg, and CD10, CD11 and CD12 by history_time's
checkpoint test. Four were killed by none of them: CD3, a restore that
drops what a record rests on; CD9 and CD13, a withdrawal forgotten as a
snapshot is restored or as it is written; and CD15, a cheap load that does
not fold the checkpoint's own record. On this pass's tree all 15 are
killed, none by the search: CD1 and CD5 by that differential, which comes
first in the file, and the other 13 by the new fixed paths, 8 by the
withdrawal's, 3 by the dependency's and 2 by the clock's. CD11 is
history_time's HT10, the same mutant, held here against this spec's
suites.

**Whole runs.** On this pass's code and tests, before its records were
written: `agent_checkpoint`, 65 of 65, under CPython 3.12.3 and again
under 3.12.13, each mutation killed by the same test under both and none
by the search; `inference_gateway`, 66 of 66; `agent_execution`, 65 of 65;
`mutation_shards`, 12 of 12; and `mutation_harness`, 22 of 22, run after
AUD-088's move, each entry killed by a test of the harness's behaviour,
H17 and H18 by the test of the timeout rule. Every source was restored
byte-identical and every post-run baseline was green. The first four ran
on tree 35b654af, which differs from this commit's in
`tests/test_mutation_harness.py`, in lacking
`tests/test_mutation_specs.py`, and in the completion matrix, the records
and the files derived from them. Their suites read none of these but for
three tests of `tests/test_agent_substrate_isolation.py`, a suite of
`agent_checkpoint` and `agent_execution`: two read every Python file the
repository holds for an import of the substrate, and one for a definition
bound twice. No mutation changes either harness test file, and the three
pass unmutated on this tree, so each says of each mutation what it said on
35b654af.

**AUD-087 (P3), fixed.** Three mutation specs each counted one mutant
twice. Two entries of one spec can make the same mutated source while
their names and anchors differ, and the harness ran both and counted two
kills: it refused a duplicated name, a missing field and a replacement
equal to its find, and never compared what two entries make. C34 was added
with D-2026-51 on the line C1 had been re-anchored to, with the same
replacement, and the ledger recorded it as a second mutation for the new
condition. IG2 was re-anchored onto the one budget rule left when the
writer's and the replay's were merged, with IG1's find and replacement.
X62 had X11's. No fault went untested: each was its partner's fault, and
its partner was killed. `validate_spec` now digests what each entry makes
of its source and refuses a second entry making the same mutant, in its
own words. The three are folded: C34, IG2 and X62 come out, and each one's
rationale is kept, word for word, in its partner's. H20 in
`mutation_harness` takes the refusal away. The test of the refusal fails
against bd818f8's harness, which runs both entries, and the harness's own
validation of every committed spec fails at bd818f8 for exactly the three
specs. Across specs, 35 groups of identical mutants remain, 75 of the
3,209 entries, none within one spec: each is one fault held against
another spec's suites.

**AUD-088 (P3), fixed.** The harness's own spec could not show a survivor.
`tests/test_mutation_harness.py`, its one suite, held the static checks of
every committed spec, and two of them read each spec's anchors in the
files it names, the harness's own file among them. Each entry of
`mutation_harness`, applied, takes its own anchor out of that file, so the
anchor check and the no-op check failed under every entry, whatever the
entry did, and the harness reports a run's first failure. This pass's run
credited H17 and H18 to the anchor check, which comes before the test that
observes them; with the two checks deselected, each was killed by that
test. The null control appends a comment, which takes no anchor away, and
could not see it. An entry HX that puts a trailing space in a message no
test reads, held in a lane's copy of the spec and run alone, was reported
KILLED at bd818f8, by
`test_every_mutation_anchor_matches_exactly_once[mutation_harness.json]`,
and SURVIVED on this pass's tree; it was never committed. The checks move
to `tests/test_mutation_specs.py`, which no spec runs, and a test there
holds that none does; they still run wherever the whole suite runs, and
completion row R51 cites the new file.

**Read in full.** `tests/test_agent_checkpoint.py`, all 1,811 lines at
bd818f8, and this pass's additions. Its tables refuse each case by the
rule the case is there for, each checked here by its message. Two refusals
are asserted as `Exception` with a message. The concurrency test takes two
checkpoints a turn, writes the first and lists the position of the second;
what it holds, that every checkpoint written still describes the log, is
unaffected. `tools/mutations/agent_checkpoint.json`, all 51 entries at
bd818f8: AUD-087 was found there, and the prefixes E26 and E27 each begin
two entries' names. Neither was changed. `tools/mutation_matrix.py`, all
607 lines, and `tools/mutations/mutation_harness.json`, all 21 entries:
AUD-087 and AUD-088 bear on them. A kill made by a collection error is
reported without the test that made it. `tests/test_mutation_harness.py`,
all 838 lines: two of its assertions named a heading the harness stopped
printing with D-2026-43, so neither could fail, and each names the heading
it prints now; the tests holding them were not vacuous, since each also
asserts the run's exit status or the quarantine's absence.

**Read and not changed.** The store `load_from` returns holds no anchor of
its own, so its first write reads and hashes the whole log once, then
holds one: counted here, one full verified read at the first write and an
anchored advance at the second. That read is also what finds an altered
prefix there. A checkpointed restart so saves the prefix's fold and not
its read, which bears on AUD-010; a change to it is a change to the
latency above. `loaded_prefix_verified` stays False once that read has
verified the prefix, which errs the safe way.

**What is not established.**

- The histories hold claims, not scientific results, and no role registry:
  the admissions a restore re-derives, and the roles a snapshot carries,
  are not in them.
- The memory projection and the other projections are not held to a
  differential here; Wave B goes on to them.
- Which histories a search draws moves with its source. The counts above
  are for this source, measured under both interpreters.
- Which tests reach the restore was found by tracing calls in each test's
  process and in subprocesses that keep its environment. The tracing run
  ended after its last test without pytest's summary line, every test
  before it having passed; what it traced was written as each call was
  made.

### Stage 5, twentieth pass: the memory lifecycle from several writers (Wave B, part 2; AUD-089 to AUD-092)

Wave B of the campaign is memory and replay. This pass takes the memory
lifecycle: an entry remembered, summarized, derived from another, made
stale by an invalidated source, superseded and retracted, by several
writers on one log, each a store of its own holding an anchor. The memory
store was read in full again, with three of its test files, the governed
runtime's two-supervisor tests and the substrate's isolation test. Four
defects were found, each reproduced at bd1a43a and fixed (AUD-089 to
AUD-092).

**Hosted CI at bd1a43a.** Read from the API: all 44 check runs completed
and passed, in eight workflow runs, the 16 mutation shards and both
mutation-matrices aggregates among them. Gate I is met at bd1a43a. The
runs are 45364400321, 45364400416, 45364400393, 45364400341 and
45364400386 (push), and 45364422478, 45364422544 and 45364422488 (pull
request). The mutation shard holding `agent_checkpoint` took 100 of its
150 minutes in the push run and 65 in the pull request's; the one holding
`agent_memory_context` took 94 and 97.

**The search.** `tests/test_agent_memory.py` gains
`test_a_lifecycle_written_by_several_writers_agrees_everywhere`. Three
writers, each a `MemoryStore` on its own handle of one log, write a
history between them: entries remembered on three evidence sources and on
one another, among them a name of a memory not yet written; summaries;
retractions and supersessions, by the author and by others; sources
invalidated; catch-ups along the anchored route and along the full read;
and writers reopened. A move names an entry the log holds when it is made,
and its actor is often that entry's author, so that moves are made and not
only refused. After every operation, four things are held. Each writer
holds what a load of the history up to its own position holds, read past
its public view: each entry as a record, the index from source to entry,
the invalidated sources, and its position and that record's hash. Each
write is also made by a store just loaded from a copy of the log, beside
it, and the two decide alike and write alike, a refusal costing the log
nothing. A fresh load agrees with the second reader on every entry's
status, with no anomaly. And no current entry rests on an invalidated
source, by the test's own walk of what each entry names.

Measured on the 200 histories the search draws, counted under CPython
3.12.3 and again under 3.12.13, with the same counts under each: 2,298
operations; 1,825 writes, each made beside a fresh store, 663 of them by a
writer behind the log and 773 refused; 285 catch-ups, 162 along the
anchored route and 123 along the full read, 97 of them by a writer behind
the log; 188 reopenings; 69 entries born STALE on a source they name and
44 through another entry; 26 moves to STALE, 23 by an invalidation's
cascade and 3 by a stale birth's, 10 of them past a retracted or
superseded entry; and all six edges of the lifecycle, ACTIVE to RETRACTED
77 times, to STALE 26, to SUPERSEDED 61, STALE to RETRACTED 14 and to
SUPERSEDED 35, and SUPERSEDED to RETRACTED 9, with 33 retractions and 18
supersessions of an entry already so, which the rules allow. At bd1a43a
the search fails with two distinct failures, each shrunk: an entry derived
from a stale entry, current (AUD-089), and a writer behind the log
refusing a retraction the store beside it accepted (AUD-091). Alone, it
took 8.6 to 11.2 seconds in four runs here, two under each interpreter.

**Every edge, and every edge it does not have.** Each of the six edges of
`STATUS_EDGES` is taken on the write path by a writer that did not write
the entry and had not read it, and replayed by a fresh load and by the
second reader; at bd1a43a the three into RETRACTED fail (AUD-091). Each of
the six moves between two statuses the table does not join is refused on
the write path, where it costs the log nothing, and on replay by both
readers, made by the author, naming a replacement the store holds, and to
STALE on a premise that holds, so that the edge alone refuses it.
`tests/test_memory_trust.py`'s table of moves holds three of the six.

**AUD-089 (P3), fixed.** A memory resting on an invalidated source through
another entry stayed current, by three paths. An entry derived from an
invalidated source is born STALE, and invalidating a source moves to STALE
what rests on it through the entries that summarize or derive from it. But
a summary of an entry whose source was already invalidated, or an entry
derived from such an entry, was born ACTIVE: birth asked only whether the
entry's own sources were invalidated, while `_rests_on_invalidated`, the
premise a STALE move is held to and documented as the cascade's reach,
follows summaries and derivations, and the second reader restated the
direct rule. The cascade stopped at an entry no longer current, so a
summary of a retracted or superseded note on the source was never reached.
And an entry that named a memory before it was written, as `derived_from`
may, since it names authority records too, stayed current when that memory
was born STALE: the cascade over its source had run before it existed.
Each left a current note on a withdrawn premise, in `current()` and in
recall, in a fresh load and in the second reader, and a second
invalidation of the source moved nothing. One rule now decides birth in
both readers: an entry is born STALE when it rests on an invalidated
source, directly or through the entries it summarizes or derives from. One
cascade serves an invalidation and a stale birth, and follows what rests
on an entry it does not move, so that a writer whose entry is born STALE
moves what already names it. The cascade is the write path's, as it was:
replay holds each STALE move to its premise and supplies no move nobody
wrote, so a history appended around the write path can still hold a
current entry on a withdrawn premise. The born-stale reason reads "rests
on an already-invalidated source" for both births; nothing outside the
store reads it, and an entry's digest does not cover it.

**AUD-090 (P3), fixed.** `test_the_authority_path_cannot_import_memory`
and the layering test read an import of a sibling module only in its
relative form, and the stdlib-only test lets the package's own name
through, as it must. At bd1a43a each of `from agent_substrate.memory
import MemoryStore`, `import agent_substrate.memory` and `from
agent_substrate import memory`, written into a function of `authority.py`,
passed all three; the control, `from .memory import MemoryStore`, failed
the first two. MQ5, the first form as a mutation, run alone against
`agent_memory_context`'s suites from a lane's copy of a spec that was
never committed, SURVIVED at bd1a43a; in the spec on this pass's tree it
is killed. The memory module's docstring says the layering test makes such
an import impossible even by mistake, and `_scientific_imports`, in the
same test file, already read the absolute forms. One reading of a module's
imports, `package_imports`, now serves the layering, the memory guard and
the reconstruct-independence check: relative imports, absolute imports of
the package's modules in each form, and a module named by a constant to
`importlib.import_module`. A control holds that it sees each form, lazily
inside a body, and an import of another package not. With it, each of the
four forms fails the memory guard and the layering test. A module named by
a computed string is not seen; nothing in the package imports one.

**AUD-091 (P3), fixed.** `retract()` and `supersede()` looked the entry up
in the store's own projection before deciding, and a projection is only
current until another process writes. At bd1a43a, a second store of
alice's, loaded before her notes m1 and m2 were written, refused her
retraction of m1 ("no memory 'm1'") and her supersession of m1 by m2 ("no
memory 'm2'"), and the log grew by nothing; a store loaded afresh
retracted m1. `remember()`, `summarize()` and `invalidate_source()` decide
under the writer lock after folding what others appended, as every write
of the authority store reads the log first; the two withdrawals now fold
what was appended before they decide.

**AUD-092 (P3), fixed.** The governed runner loads its memory store once,
when it is constructed, and folds it only when it writes. A run's context
took the last three current notes from that view. At bd1a43a, a governed
run filed its note, written by its verifier; a second supervisor on the
same log was constructed; the note's author retracted it through the first
supervisor, and a fresh load held it RETRACTED; and the second
supervisor's next run recorded a context naming it, as current memory. A
run catches up its idempotency ledger and its scheduler before it decides
(D-2026-117), and did not catch up its memory; the memory trust assessment
reports such a view as disagreeing with the log, and nothing asked it.
`MemoryStore.catch_up()` now folds what other writers appended, and the
runner calls it before it reads current memory for a run. A note retracted
between the catch-up and the context's record is still shown, as any read
can be overtaken.

**Mutations.** Y7, Y22 and Y33 in `agent_memory_context`, and MT25 in
`memory_trust`, are re-anchored on the lines the corrections moved, each
keeping its fault: Y7 on the one rule of birth, its rationale extended;
Y22 on the cascade's move of a current entry; Y33 on the line after the
invalidation's record; MT25 on the second reader's rule of birth. Added to
`agent_memory_context`: MQ1, the cascade stopping at an entry no longer
current; MQ2 and MQ3, a retraction and a supersession decided on a
projection not caught up; MQ4, the second reader restating birth on direct
sources only; MQ5, an absolute import of memory into `authority.check`;
and MQ7, a stale birth that moves nothing that named it. MQ6, in
`t2_closure`, shows a run memory as last read. Two entries drafted for
this pass were dropped before any run, each the fault of an entry already
in the spec: a cascade moving nothing past its first entry is Y6's, and a
birth ignoring entries named is Y7's once birth is one rule.

**Whole runs.** On this pass's tree: `agent_memory_context`, 96 of 96,
under CPython 3.12.3 and again under 3.12.13, each mutation killed by the
same test under both, MR8 by an error collecting
`tests/test_agent_memory.py`, which the harness reports without a test
(see below); `memory_trust`, 28 of 28; `t2_closure`, 42 of 42;
`agent_incremental`, 27 of 27; `agent_toctou`, 9 of 9; and
`mutation_shards`, 12 of 12. Every source was restored byte-identical and
no post-run baseline was red. A restart of this session's worker stopped
the first run of `agent_memory_context` under each interpreter, at 85 and
87 entries with none surviving; the harness's own recovery restored both
lanes and both runs were made again whole. The new entries were killed
thus: MQ1 by the cascade past a retracted note, MQ2 by the edge ACTIVE to
RETRACTED taken by a writer that had not read the entry, MQ3 by the test
of a writer that had not caught up, MQ4 by a summary written after its
detail went stale, MQ5 by the memory guard, MQ6 by the governed run's
test, and MQ7 by an entry that named a memory before it was written; Y7 by
an entry written after an invalidation, Y22 by confidence held to be
commentary, Y33 by an invalidation that nothing rests on yet, and MT25 by
both readers holding an entry written after its source went stale. The 14
mutations anchored within three lines of a line this pass changes are all
in the first three specs. The nine specs whose suites hold
`tests/test_agent_substrate_isolation.py` were not run again: the scan
this pass widens can only refuse more, and none of their 343 mutations
adds an import. The search adds about eight seconds to a run of
`tests/test_agent_memory.py` here, 2.4 seconds at bd1a43a and 10.3 on this
pass's tree, and each of the 45 entries of `agent_memory_context` on the
context module is killed in the suite run after it, so each pays it.

**Read in full.** At bd1a43a: `agent_substrate/memory.py`, all 917 lines,
again; `tests/test_agent_memory.py`, all 988;
`tests/test_agent_incremental.py`, all 611; `tests/test_memory_trust.py`,
all 469; `tests/test_t2_governed.py`, all 391; and
`tests/test_agent_substrate_isolation.py`, all 1,194. AUD-089 and AUD-091
were found in the store, AUD-090 in the two import scans, and AUD-092
following AUD-091 to the store's readers. Each of this pass's changes was
written and reviewed as a diff. The damaged-tail test in
`tests/test_agent_incremental.py` held a fresh log's advance and not the
projection it is named for; it now holds the projection's catch-up too.
The nineteenth pass's last list, its statements of what is not
established, was merged into one item by its wrapping; it is split again,
its words unchanged, and the file's final newline, which that pass
dropped, is restored.

**Observations, not changed.**

- A move to the status an entry already has passes the edge rule in both
  readers. For ACTIVE it is accepted from anyone and sets the entry's
  reason and its updated position, which nothing outside the store reads;
  for a withdrawal it is the author's, and an author may supersede a note
  with itself, or two notes with each other, leaving no current version.
  Nothing follows `superseded_by` in a loop.
- The read guard of the isolation test sees `open()`, `read_text()` and
  `read_bytes()`, not `os.open` or `Path.open`. Outside the I/O layer,
  `archive.restore` writes through `os.open` and `_ns_init` opens path
  handles and a confinement probe; neither is an ungoverned read.
- In `tests/test_agent_memory.py`, the reviewer-approval test asserts a
  `TransitionError` with no message, so the separation-of-duties rule
  could be what refuses; the hit's label test asserts `Exception`; several
  malformed-record tables assert `MemoryError_` with no message. In
  `tests/test_agent_incremental.py`, the fresh-load test asserts
  `Exception`, the grown-log control asserts that both routes do not raise
  rather than that they agree with a load, and the two-route tests write
  `record.create` alone, which most projections skip.
- MR8 is killed before any test runs. It writes the hit's evidence label
  as a field with a default ahead of fields without one, which the
  dataclass decorator refuses when the module is imported (`TypeError:
  non-default argument 'memory_id' follows default argument`, seen on a
  copy of this pass's tree), so it would be killed with no test of the
  label at all. `test_the_evidence_label_on_a_hit_cannot_be_set` holds
  that the label is not a field, and MR8 never reaches it. The harness
  counts the kill as it counts any other.

**What is not established.**

- The search holds the memory store alone. The policy store, the
  scheduler, the agent directory and the other projections that catch up
  from an anchor are not held to a load of their history up to their
  position here; Wave B goes on to them.
- Which histories the search draws moves with its source; the counts above
  are for this source, measured under both interpreters. Hypothesis
  6.158.1 asserted inside its own unique-list draw while shrinking an
  earlier form of the search, so the search draws plain lists and makes
  them distinct where they are used.
- The cascade is the write path's. A history appended around it, by a
  writer that does not run it, can hold a current entry on a withdrawn
  premise, and both readers project it so.
- Whether other entries in the specs are killed by an error before any
  test runs, as MR8 is, was not looked for in this pass.

### Stage 5, twenty-first pass: what a kill is (AUD-093, AUD-094)

The mutation matrices are this campaign's measure of whether a check is
tested: an entry removes or weakens one check, and a kill says that a test
noticed. This pass asks of each kill whether a test made it. In the
twentieth pass, MR8's line in `agent_memory_context`'s report named no
test; reading every such line in this session's logs, and then every entry
for what its mutant does before any test runs, found two defects, each
reproduced at 36767d3 and fixed (AUD-093, AUD-094).

**Hosted CI at 36767d3.** Read from the API: all 44 check runs completed
and passed, in eight workflow runs, the 16 mutation shards and both
mutation-matrices aggregates among them. Gate I is met at 36767d3. The
runs are 45423795852, 45423796051, 45423795924, 45423795950 and
45423795794 (push), and 45423817515, 45423817271 and 45423817298 (pull
request). The longest shard took 104 of its 150 minutes, in the push run;
the one holding `mutation_harness` took 71 in the push run and 93 in the
pull request's.

**Kills no test made.** Eleven entries were reported killed with no test
named, in 37 of this session's logs. Each was run again at 36767d3, with
the harness's own flags, on a copy of the tree. MR8's suites end in an
error collecting `tests/test_agent_memory.py`: the mutant makes the memory
hit's evidence label a dataclass field with a default, ahead of fields
with none, and the decorator refuses the class. H9's end with exit -11:
the mutant makes the HDF5 library read in the reader's own process, and
the file the fuzzer found faults it there. The other nine, AC2, G3, G16,
G26, GR18, GR5, SA6, SA13 and WT22, each end in an error at the setup of a
named test, a fixture that ran the scenario and met the fault; pytest
writes those as ERROR lines, which the harness did not read. In eight of
the nine the scenario meets the fault, refused by the code or caught by
the fixture's own assertion on the outcome. G3's is `NameError: name
'find_edge' is not defined`.

**What each mutant loads, and what it reads.** Each of the 3,201 entries
on a Python file at 36767d3 was loaded in a fresh interpreter, a package
module by its name and any other file run under a name that is not
`__main__`: MR8's mutant is the only one that does not load, and R106's
loads without a name its original binds. Each was also compared with its
original by the symbol table, for a global name the mutant reads that
nothing defines: eight do. Two of them raise NameError on the path they
were written to change, G3 and G14, and R106's mutant takes `judged_at`
from the second reader's imports. R74 is a call no code makes, written for
the call-graph guard to find. RR8, H9, RC15 and RC16 read their names only
in code their own change makes unreachable.

**AUD-093 (P3), fixed.** The harness read pytest's FAILED lines and its
exit status, and counted any exit but 0 as a kill. A mutant whose module
did not load, and a suite a signal ended, were counted, with no test
named; and the nine kills made in a fixture's setup were reported with no
test either. A suite that imports a module inside its tests would have
failed in a test, named, under a mutant that does not load, and nothing
told the two apart. `run_suite` now reads pytest's ERROR lines: an error
in a test is a kill by that test, and the report names it as an error; a
file pytest could not collect is no test at all. Each mutant of a Python
file is loaded in a fresh interpreter, with a bytecode prefix of its own,
before its suites run. A mutant that does not load, or under which the
suites cannot be collected, is STILLBORN; a suite a signal ended is KILLED
BY A SIGNAL; one that failed and named no test has NO VERDICT. None of
these is counted, and each fails the run, as a kill only a timeout made
already did. MR8 now adds the field after the last one, so that the class
is made; H9's test reads the file in a child interpreter,
`tests/test_hdf5_bundle.py`'s new
`test_the_reader_survives_the_file_that_killed_it`, so that a reader that
does not survive it fails the test by name. Against the harness at
36767d3, eight of the ten new tests in `tests/test_mutation_harness.py`
fail, and the two controls pass: the same fault written so that the class
loads is killed by its test, and an entry that says why its unbound name
never runs runs.

**AUD-094 (P3), fixed.** G3 was to make replay stop reauthorizing a
transition: its line called `find_edge`, which `governed_tasks.py` never
imported, and named `_ANY_EDGE`, which nothing defines, from the commit
that wrote it (0a47b67). G14 was to make the verifier re-run a tool under
the worker's grant: its line read `capability_id`, which nothing in the
method defines. R106 was to add an import of `result_rules` to the second
reader: its anchor ended inside the events import, which later gained
`judged_at`, so the mutant also moved that name into a comment. G3 and G14
were counted as killed by a test that met the crash: G3's in a fixture's
setup, and G14's,
`test_the_second_tool_reaches_VERIFIED_over_real_workspace_files`, with
`NameError: name 'capability_id' is not defined`. No test saw either
fault. R106's kill was its own: under its old mutant as under its new one,
`test_both_readers_agree_on_a_governed_run` sees its run end REJECTED, the
separate verifier having refused the second reader's import of
`result_rules`; but the mutant was more than its rationale, and would have
crashed in any reader that reached `judged_at` first. `validate_spec` now
refuses a mutant that reads a name nothing defines, unless the entry's
`reads_undefined` says why its code never runs it, and refuses the reason
where the mutant reads no such name. R74 says why. RR8, H9, RC15 and RC16
bind the names their unreachable code reads, with no change in what they
do. G3 now takes the edge the machine has with no question of role, lease
or actor, and a move the machine lacks is still refused; G14 borrows the
worker's grant for the task; R106 is anchored on the whole import line and
adds the import alone. Over the specs at 36767d3, the new validation
refuses six.

**G3, written so, survived.** Run under this pass's harness, `agent_tasks`
killed 31 of its 32 entries, and G3 survived: no test in its suites held
that replay asks who made a move the machine has. The tests that forge a
transition into the log forge pairs that are no edge from where the task
stands, which the edge table refuses before any question of role, lease or
actor. `tests/test_agent_governed_tasks.py` gains
`test_a_forged_move_the_record_s_role_may_not_make_is_not_applied`: after
an honest run, a record claiming WORKER for VERIFIED to INVALIDATED, an
edge only SYSTEM may take, is refused on replay. It passes on the code and
fails under G3 ('DID NOT RAISE TaskTransitionError'), and with it
`agent_tasks` kills 32 of 32, G3 by that test. The code was right; nothing
held it.

**Mutations.** Added to `mutation_harness`: H21 to H35, one or more for
each new rule, each killed by the test written for it. H1, H2, H12, H13,
H14, H18 and H19 are re-anchored on the lines this pass's rewrite of the
harness moved, each keeping its fault; H4 and H5 are kept as they were,
the load check's own cache being written so as not to match them.

**Whole runs.** Under this pass's harness, every entry of 54 specs: the 48
whose entries had not all been run in this session, and the 8 this pass
changes, `agent_tasks` and `governed_breadth` among both. 999 entries, in
58 parts on four lanes, on a tree holding this pass's code, tests and
specs before G3's test and before its records. 998 were killed, each by a
test the report names, and one survived, G3. None was stillborn, none was
ended by a signal, none had no verdict and none was killed by a timeout;
no load check was skipped, and every source was restored byte-identical.
Four of the kills were made by an error in a test, and the report names
it: AC2, G16 and G26, and NU1 in a spec not run before in this session.
MR8 is now killed by `test_the_evidence_label_on_a_hit_cannot_be_set`; H9
by `test_the_reader_survives_the_file_that_killed_it`; G14 by
`test_the_second_tool_reaches_VERIFIED_over_real_workspace_files`, whose
run is now refused, the grant "was granted to 'stage10-worker', not
'stage10-verifier'"; R106 by `test_both_readers_agree_on_a_governed_run`;
R74 by `test_the_second_reader_calls_no_function_named_check`; RR8 by
`test_evidence_that_is_not_json_is_a_problem_not_a_pass`; RC15 and RC16 by
the test of a crate the checks cannot read; and H21 to H35 each by the
test written for it. Then, on the tree with G3's test, `agent_tasks`
again, 32 of 32; and on the tree with the harness as committed, its test
for a star import made a line pattern and its new code given the types the
type check asks for after those runs, `mutation_harness` again: 37 of 37,
H21 to H35 each by the same test as before. The other eight specs whose
suites hold `tests/test_agent_governed_tasks.py` were not run again after
G3's test was added; a test that passes unmutated can add a kill and takes
none away. Every entry of each of the other 95 specs has a verdict in this
session's logs, from earlier trees and under the harness before this pass:
in them a kill named no test only for the eleven entries above, and the
only signal among those was H9's. Here, the harness spec took 70 minutes
run whole beside three other lanes, and 66 alone; its hosted weight is
1,132 seconds, for its 22 entries before this pass. The load check costs
about 0.36 seconds a mutant here.

**Read in full.** At 36767d3: `tools/mutation_matrix.py`, all 644 lines,
again, where AUD-093 and AUD-094 were found. Read in part: the fixtures
and the cache and timeout tests of `tests/test_mutation_harness.py`,
unchanged since the nineteenth pass read it in full; lines 190 to 224 of
`tests/test_hdf5_bundle.py`; lines 1155 to 1200 of
`tests/test_agent_second_reader.py`; lines 42 to 100 and 340 to 390 of
`tests/test_agent_governed_tasks.py`; the replay of a task transition,
`check` and `apply_transition`; `_reexecute_and_compare` and the
capability ledger's issued set; the independent verifier's list of the
first readers it refuses; and the section of `AGENT_SUBSTRATE.md` on the
harness's own blind spots, which now has a third, and whose reference to
the static checks, moved to `tests/test_mutation_specs.py` in the
nineteenth pass, is corrected. Each of this pass's changes was written and
reviewed as a diff.

**Observations, not changed.**

- A kill made by an error in a test is the test's, whatever the error was.
  G3's kill was a NameError in a fixture; the harness now refuses such a
  mutant before the run, but a crash of another kind, an attribute nothing
  sets or a call with arguments its callee does not take, still reads as a
  kill by the test that met it.
- The harness runs each suite with `-x`, so a kill names the first test
  that failed and the report says nothing of the tests after it. R106's
  old mutant was killed by the separate verifier refusing its import,
  before anything reached the name it had taken away.
- The substrate guide said the three static checks of the specs take about
  a second over all of them; the parse check took 39 seconds here, at
  bd1a43a as at this pass's tree, and the guide now gives the measured
  times.

**What is not established.**

- A crash other than a name nothing defines, where a mutant's fault was to
  act, is not told from a test of the fault.
- The 95 specs not run under this pass's harness were last run under the
  one before it, at earlier trees of this session. Hosted CI runs all 149
  under this pass's harness at its head.
- The load check's cost on a hosted runner is not measured; here it was
  about 0.36 seconds a mutant, about 20 minutes over the 3,216 mutants of
  Python files.
- A file that does not load on its own, unmutated, is not load-checked. At
  this tree every mutated Python file loads.
- The undefined-name rule takes a line that begins with a star import as
  one, so a docstring line that reads like one would make it pass that
  file by; no mutated file holds such a line.

### Stage 5, twenty-second pass: the other writers held to a full load (Wave B, part 3; AUD-095 to AUD-100)

Wave B of the campaign is memory and replay. The twentieth pass held the
memory store, written by several writers on one log, to a load of the
history up to each writer's position. This pass holds four more of the
projections that catch up from an anchor the same way: the capability
ledger, the policy store, the agent directory and the scheduler.
Searching them, and reading them and the authority store beside them,
found six defects, each reproduced at fe3f9c3 and fixed (AUD-095 to
AUD-100). The hosted runs at fe3f9c3 also showed the shard plan's
weights out of date, and they are measured again (D-2026-197).

**How this pass was made.** It was first built, and run, as two passes.
Both builds, and the runs made on them, were lost with the session's
container before either was committed. What this section reports was
written again from the session's record of the design, and run again on
this commit's tree, on fe3f9c3, and on a tree holding only the
corrections of AUD-095 to AUD-098. The searches were written again too,
and they draw other histories than the first build's did.

**Hosted CI at fe3f9c3.** Read from the API: all 44 check runs completed
and passed, in eight workflow runs, the 16 mutation shards and both
mutation-matrices aggregates among them. Gate I is met at fe3f9c3. The
runs are 45492796714, 45492796690, 45492796703, 45492796604 and
45492796579 (push), and 45492807118, 45492807411 and 45492807031 (pull
request). The longest shard took 124 of its 150 minutes, in the pull
request's run, and 96 in the push run's: shard 6, which holds
`mutation_harness`, weighed at its time for the 21 mutations it had at
a5cf136 and run with 37. The plan is re-weighted on the push run's
times (D-2026-197): every shard is now placed at 70 or 71 minutes, where
the old plan placed each at 82 and they took 54 to 96 in that run.

**The searches.** `tests/test_agent_writers.py` is new. For each of the
four, a search draws 200 histories of writes by three writers, each a
projection of its own on one log and holding its own anchor, with
catch-ups along the anchored route and the full read, and writers
reopened. After every operation every writer holds what a load of the
history up to its own position holds, read past its public view. Each
write is made beside a projection just loaded from a copy of the log,
and the two decide alike and write alike. A refusal writes nothing but
the record of a policy's denial, where the scheduler keeps one. And a
fresh load of the whole history agrees with the second reader. Each
scheduler holds a policy store of its own, as a second process does, and
versions of the scheduling policy that open enqueueing, close it and
suspend dispatch are published through any writer's store. On the
tests' own seeds:

- the capability ledger's search makes 2,112 operations: 1,645 writes,
  985 of them refused and 516 made by a writer behind the log, 315
  catch-ups and 152 reopens. Written: 427 issues, 111 delegations and
  122 revocations.
- the policy store's, 2,251: 1,648 writes (570 refused, 722 by a writer
  behind), 465 catch-ups and 138 reopens. Written: 746 publications, 258
  decisions and 74 withdrawals.
- the agent directory's, 1,948: 1,654 writes (886 refused, 588 by a
  writer behind), 209 catch-ups and 85 reopens. Written: 293
  registrations, 176 messages, 132 escalations, 61 retirements, 54
  claims, 26 answers and 26 withdrawals.
- the scheduler's, 2,236: 1,999 writes (740 refused, 1,000 by a writer
  behind), 147 catch-ups and 90 reopens. Written: 415 publications of
  the scheduling policy, 367 enqueues, 200 jobs made ready, 92
  dispatches, 59 priority changes, 52 reports, 47 cancellations, 17
  invalidations and 10 lease renewals.

The four take 47 seconds here, from 8 to 18 each.

**What each search found.** At fe3f9c3 the capability ledger's fails on
its first delegation by a writer behind the log, from a grant another
writer had issued since. The scheduler's fails two ways there. A writer
whose policy store had read a version closing enqueueing, and not the
one opening it again, refused on catch-up a job enqueued under that one.
And a writer whose store held the closing version denied an enqueue at
its gate; recording the denial read the log, found the enqueue
permitted, and wrote the permitted decision beside the enqueue, a record
a scheduler just loaded does not write. On the tree with the corrections
of AUD-095 to AUD-098 alone, the scheduler's search fails on a dispatch:
a writer whose store held a version suspending dispatch, and not the one
lifting it, refused a dispatch a scheduler just loaded makes. The policy
store's and the agent directory's searches pass at fe3f9c3, and are kept
as they are: neither found a defect.

**AUD-095 (P3), fixed.** `delegate()` read the source grant from the
ledger's projection as it was when the ledger last folded, before the
writer lock. `issue()`, deciding under the lock, did not ask whether the
source was revoked, and nor does the replay. A ledger behind the log
refused to delegate from a grant another writer had issued since, as
from no grant. It also delegated from a grant another writer had
revoked since: the record was written, and a ledger just loaded holds
the child, dead on arrival through the chain check. And it read and
verified the whole log once per delegation, for a stamp `issue()` makes
again under the lock. `delegate()` now folds before it decides and
stamps the position it folded to, and `issue()` refuses, under the
lock, a delegation whose source is revoked.

**AUD-096 (P1), fixed.** The scheduler re-authorizes an enqueue and a
priority raise by asking its policy store which version was in force at
the record's position. `PolicyStore.in_force_at` answered from what the
store had read when it last folded, which the scheduler's catch-up does
not move. A scheduler whose store had loaded before the scheduling
policy was published refused every history holding a job enqueued under
it, on catch-up and on load alike. One whose store held an earlier
version folded an enqueue, appended around the write path, that the
version in force refuses and a fresh load refuses. And the same
scheduler's `enqueue()`, whose gate asked the same store, wrote an
enqueue the version in force refuses, after which every load of the log
refused the whole history. In a governed run,
`tests/test_agent_governed_tasks.py`'s new test publishes a version
closing enqueueing, through another process's policy store, between the
runner's decision and its enqueue. At fe3f9c3 the task reached VERIFIED
with its enqueue written, and a fresh scheduler and a fresh runner each
refused the log: "seq 8: stage10.governed@2 refuses to enqueue ...
closed for maintenance". `in_force_at` now reads a position it has not
read before it answers, as the capability ledger does (D-2026-156), and
a store whose fold refused a later record answers for no position. The
scheduler's gate asks the store at the head, so a denial is refused and
recorded as a scheduler just loaded refuses and records it. In the
governed run the enqueue is now refused, with nothing enqueued, and the
log opens.

**AUD-097 (P2), fixed.** `enqueue()` answered the idempotency key, the
job id and the dependencies from the scheduler's projection as it was
when it last folded. The dry run under the lock asks the replay's rules,
which accept a second job under one key when the work is the same. A
scheduler behind the log enqueued a second job for a request another
writer had enqueued under the same key, where a scheduler just loaded
answers the retry with the first, and both would run. It refused work
depending on a job enqueued since; and `set_priority`, `cancel` and
`invalidate` refused a job another writer had enqueued or moved since.
The four now catch up before they decide, as `dispatch` and `report`
did, and `enqueue()` asks under the lock whether the key was bound in
between, answering such a retry with the job that holds it. The
governed runner enqueues without a key, after catching up.

**AUD-098 (P3), fixed.** Found by reading: the authority store is not
among the searches. `AuthorityStore.create` and `transition` catch up,
look the idempotency key up in the projection, and answer a retry with
its record; `build()` then decides under the writer lock, and asked
nothing more of the key. A retry whose request completed between the
look-up and the lock was refused: `create()` with "record 'r1' already
exists", `transition()` with the edge from the state the record had
left, "REVOKED is terminal". A store just loaded answers the same retry
with the record, and the store's own comment on the order of its checks
says that retry is what the key is for. `build()` now asks, under the
lock, whether a request under the key completed, and the write answers
such a retry as a retry is answered, with the record.

**AUD-099 (P3), fixed.** The write path's gate judges a policy's expiry,
at the latest time the history has reached or the clock. The replay's
re-authorization asked the store about the record's position and passed
no time, so it judged none. An enqueue appended around the write path
under an expired scheduling policy was folded by a fresh load, where the
write path refuses it, "expired at 1.0". Judging the expiry on replay
needs the time the record was decided at: the write path decides before
the append, and the record carried the append's time, so judging at it
would refuse, on every load, a record decided before an expiry and
written after it. A policy decision carries the time it was judged at
for this reason (D-2026-168). Now the scheduler's fold keeps the latest
time the history has reached, and re-authorizes an enqueue and a
priority raise at that or the record's own time, whichever is later.
Every decided write takes one clock reading, dry-runs at it and writes
it as the record's time, so the gate, the dry run and every replay judge
the record at the same time. And the dry run's probe holds the
history's latest time, so a record stamped later, landing before the
lock, is judged there as replay will judge it. The second reader still
folds such an enqueue: it restates no scheduling gate (AUD-070's
residual). No committed history holds a policy with an expiry.

**AUD-100 (P2), fixed.** Found by reading, after the searches, which
then published no version suspending dispatch. `readiness()` asks
whether the policy in force permits a dispatch, of the store with no
position, so it was answered from what the store had last read; and
nothing under the writer lock or on replay asked the dispatch policy
again. A scheduler whose store had not read a version suspending
dispatch dispatched the job, where a scheduler just loaded refuses, and
every load of the log holds it dispatched. One whose store held the
suspension, and had not read the version lifting it, moved a READY job
to BLOCKED, where a scheduler just loaded moves nothing; BLOCKED is
terminal. Now `dispatch()` and `reconcile()` ask the store at the head
before readiness decides. Replay re-authorizes a move to DISPATCHED
under the dispatch policy in force at its position and time, with the
request readiness makes, and the dry run under the writer lock runs
replay's rules, so a version published between readiness and the write
refuses the dispatch there, with nothing written. `reconcile()` scans
and then writes, and a block is now asked again under the lock: a
version lifting a suspension, published mid-scan, does not block the
job. The scheduler's search now publishes versions that suspend
dispatch, and fails on the tree with AUD-095 to AUD-098 corrected.

**Tests.** The four searches, and 27 regression tests:

- for AUD-095, four in `tests/test_agent_delegation.py`;
- for AUD-096, three in `tests/test_agent_scheduler.py`, two in
  `tests/test_agent_policy.py`, and the governed run in
  `tests/test_agent_governed_tasks.py`;
- for AUD-097, four in `tests/test_agent_scheduler.py`;
- for AUD-098, two in `tests/test_agent_substrate.py`;
- for AUD-099, five in `tests/test_agent_scheduler.py`;
- for AUD-100, six in `tests/test_agent_scheduler.py`.

Two controls pass before the corrections and after them: a scheduler
that has read every version enqueues under the one in force
(`test_a_current_scheduler_enqueues_under_the_version_in_force`), and a
record decided before an expiry is read after it
(`test_a_record_decided_before_an_expiry_is_read_after_it`). The eight
test files this pass changed hold 621 tests. Run together on fe3f9c3's
code, 28 fail: 26 of the regression tests, and the capability ledger's
and the scheduler's searches. The other 593 pass, the two controls among
them, and so does
`test_the_record_carries_the_reading_its_gate_was_judged_at`: it holds a
record to the reading its gate judged it at, which only a replay that
judges a policy's expiry depends on, and S74 is killed by it. On the
tree with AUD-095 to AUD-098 corrected, 11 fail: the ten tests of
AUD-099 and AUD-100 that fail at fe3f9c3, and the scheduler's search. On
this pass's code all 621 pass, none skipped.
`tests/test_refused_fold.py` gains a scheduler case decided by a move,
`scheduler_move`. Its scheduler case was decided by an enqueue, and
enqueue now catches up first, which holds the refusal that case reached.
The isolation guard names the new search file among the substrate's
legitimate importers.

**Mutations.** Added:

- G29 to G31 to `agent_delegation`, for AUD-095;
- P32 and P33 to `agent_policy`, and S65 to `agent_scheduler`, for
  AUD-096;
- S66 to S70 to `agent_scheduler`, for AUD-097;
- M75 and M76 to `agent_substrate`, for AUD-098;
- S71 to S74 and S78 to `agent_scheduler`, for AUD-099;
- S75 to S77 and S79 to `agent_scheduler`, for AUD-100.

The corrections of AUD-099 and AUD-100 moved four anchored lines, and
each entry was repaired to the line as it now stands, keeping its fault:
X4 in `agent_cross_process`, and N50, N53 and N55 in `agent_scheduler`.
Each new entry and each repaired one is killed by a test the report
names; each new entry by the test written for it.

**Whole runs.** Two, on this pass's tree as it stood before its records,
in parts of up to 24 entries over four lanes, each lane a copy of the
tree.

*First*, every entry on the four source files this pass changed, in
every spec that holds one: 361 entries of 30 specs, in 37 parts. 360
were killed, each by a test the report names, one of them, SA6, by an
error in its test. None was stillborn, none was ended by a signal, none
had no verdict and none was killed by a timeout, and every source was
restored byte-identical. S77 survived. It drops the head read that opens
`reconcile()`, and no test asked what a scheduler behind its store does
when the version it has not read suspends dispatch: the block a scan
writes is asked again under the lock, at the head, and that check holds
a stale scan's block, so the block a stale scan does not attempt was all
S77 left to find.
`test_a_scheduler_behind_its_store_blocks_what_the_version_in_force_suspends`
asks it. It fails at fe3f9c3 and on the tree with AUD-095 to AUD-098
corrected, passes here, and kills S77; S76 and S79, run again beside it,
were killed as before.

*Second*, every other entry of the 22 specs whose suites hold a test
file this pass changed: 414 entries in 26 parts. All were killed, each
by a test the report names, three of them, AC2, G16 and G26, by an error
in their tests. One part's baseline was red in its lane:
`repo_contract`'s, whose suites hold the workflow's contract test, in a
lane copied before D-2026-197's re-weighting. There the new entries
moved the planner's median rate per mutation, by which it weighed the
nine specs no hosted run had measured, and with it the plan the
committed matrix is held to; with every spec measured, the plan no
longer turns on mutation counts. Run again on a copy holding the
re-weighting, its 18 were killed, 18 of 18. None was stillborn, none was
ended by a signal, none had no verdict and none was killed by a timeout,
and every source was restored byte-identical.

Every spec whose suites hold a test file this pass changed was run
whole, and every entry on the four source files it changed was run. The
runs were not repeated after S77's test was added, nor after the
records and the re-weighting: a test that passes unmutated can add a
kill and takes none away, and of the files those changed only
`tools/mutation_shards.py` is mutated by a spec. That spec,
`mutation_shards`, ran whole after D-2026-197's re-weighting: 12 of 12.

**Read in part.** At fe3f9c3, each of the four files corrected here,
read in full in an earlier pass; each file's ledger row says what this
one read again:

- lines 576 to 1037 of `agent_substrate/capability.py`: the projection,
  `in_force`, `anoint`, `issue`, `delegate` and `revoke`, with
  `CapabilitySet.check`;
- lines 630 to 1054 of `agent_substrate/policy.py`: the load, the fold,
  `apply` and its two re-checks, the reads and the writes, with the rule
  evaluation and the decision record;
- of `agent_substrate/scheduler.py`: the load, `catch_up` and the fold,
  `apply`, the enqueue and priority re-authorizations, the probe and the
  dry run, the gate, `readiness`, `enqueue`, `set_priority`,
  `transition`, `dispatch`, `cancel`, `reconcile` and `invalidate`;
- of `agent_substrate/store.py`: `catch_up`, the fold, the load,
  `create` and `transition`.

Also read: `ResearchLedger.observe`; `SecretStore.provision` and
`issue`, whose reads before the lock are of the process's own values or
of no log; the policy decision and the enqueue in `GovernedTasks`; the
second reader's fold of the scheduler's records; the planner's weights
and their comment in `tools/mutation_shards.py`; and, of the tests and
specs changed, the parts their ledger rows name. Each of this pass's
changes was written and reviewed as a diff.

**Observations, not changed.**

- `ResearchLedger.observe` derives an observation's values from the
  ledger's view before the lock. Under the lock it derives them again
  and refuses a mismatch, so a ledger behind the log refuses an
  observation a fresh one makes, with a message about values its bundle
  does not hold. The research loop folds the ledger just before it
  observes.
- The scheduler's and the authority store's `catch_up()`, unforced,
  trusts the witness. The witness can lag the log after a crash between
  an append and its update, and there a check made before the lock
  answers from before it. Each says so, and under the lock only the key
  is asked again.
- The idempotency ledger and the proposal ingress rebuild from the log
  as it is on the full-read route, where the others refuse a rewritten
  history (AUD-006, as recorded there).
- Measured once, the pull request's runs were slower than the push
  run's on the same tree, shard 6 by 30 percent, 124 minutes to 96.

**What is not established.**

- The searches hold four projections. The authority store, the egress
  authority, the secret store, the idempotency ledger, the proposal
  ingress, the research ledger and the inference gateway's ledger are
  not held to a load of their history up to their position here.
  AUD-098 was found by reading.
- The policy store is searched without a role registry, so the role
  view it folds is not in its searches. Nor are the scheduler's
  capacity, or its evidence and capability preconditions.
- No mutation spec runs the searches. Each new entry is killed by a
  regression test, and a fault only a search would find is not measured
  by the matrices.
- Which histories a search draws moves with its source; the counts above
  are for this source.
- A history written before these corrections may hold, as written, an
  enqueue the version in force refuses, two jobs under one key, a child
  delegated from a revoked grant, or a dispatch the version in force
  suspended. A record written before them carries its append time, a
  moment after its gate; an expiry falling in between makes replay
  refuse it.
- The re-weighted plan rests on one push run's times. At the pull
  request's slower rate it puts the heaviest shard near 93 of its 150
  minutes, and hosted CI at this pass's commit will show what it takes.

### Stage 5, twenty-third pass: the authority store held to a full load (Wave B, part 4; AUD-101 and AUD-102)

Wave B of the campaign is memory and replay. The twenty-second pass held
four projections, written by several writers on one log, to a load of the
history up to each writer's position, and named seven it did not hold.
This pass holds the first of them, the authority store, with another
subsystem's writer publishing and withdrawing on the same log the
policies its promotions stand on. Its search, and reading the store and
the second reader beside it, found two defects, each reproduced at
82ebae2 and fixed (AUD-101 and AUD-102).

**Hosted CI at 82ebae2.** Read from the API at 17:41 UTC, before this
commit, in eight workflow runs: 45652517646, 45652517670, 45652517662,
45652517617 and 45652519345 (push), and 45652527609, 45652527347 and
45652527334 (pull request). Of the 44 check runs the commit's runs make,
34 had completed, and every one passed. The other ten had not completed:
eight mutation shards, still running, and the two mutation-matrices
aggregates, which wait on them. Gate I at 82ebae2 is not claimed here.
The eight shards that had finished took 66 to 76 minutes from the start
of their job to its end, against a plan of 70 or 71 minutes of specs.
Two of the push run's shards were still running at 83 minutes, and the
pull request's shard 3 had started 37 minutes after its run began.

**The search.** `tests/test_agent_writers.py` gains a fifth search,
`_Authority`, on the same harness. Three writers, each an authority store
of its own on one log and holding its own anchor, create records, move
them, make them depend on others and declare the policy binding; a policy
store loaded for each write publishes and withdraws two policies, by their
owners and by others. Creates take a new id or one taken, with
dependencies recorded and not, policies and idempotency keys. Moves
mostly walk the record on, the way nothing refuses: picked up, verified,
promoted, made stale with a reason, picked up again. Others take another
edge, or any state. Each is made by another actor than the proposer or
by the proposer, in the role the edge names or in any role, with the
evidence the edge asks for, with what the record already carries or with
none, and at no revision, the revision read or one passed. Catch-ups go
along the anchored route and the full read, and writers reopen. After
every operation every writer holds what a load of the history up to its
own position holds: its records, its keys and what each key completed,
the binding, its view of the policies, the latest time it has read and
its position. Each write decides and writes as a store just loaded from a
copy of the log decides and writes beside it. And the second reader,
`reconstruct()`, agrees with a fresh load of the whole history: nothing
unauthorized, no anomaly, `compare()` empty, every field the two readers
both hold equal, and the same canonical set.

Each history starts with a create and up to three bindings and
publications, so that a binding and the policies it names often stand
before the first promotion. Five fixed histories come first. In each, a
writer behind the log promotes under a binding, and the binding answers
in one of five ways: permitted, or refused for a policy withdrawn,
expired, published by no authority the binding names, or never
published. On the test's own seeds the search makes 2,087 writes: 912
refused and 1,029 made by a writer behind the log, with 178 catch-ups and
65 reopens. Written: 305 creates, 359 publications, 75 bindings, 27
withdrawals, 7 dependencies, and 427 moves along 10 of the model's 14
edges: 163 records picked up, 108 verified, 40 promoted (8 under a
binding), 26 made stale with a reason and 20 picked up again, 35
rejected, 7 revoked and 3 superseded. Promotions under a binding were
refused 7 times for a policy withdrawn, 4 for one never published, and
once each for one expired and one published by no authority the binding
names. It takes 15 seconds here; the five searches together take 72.

**How the search was shaped.** Its first form drew from four ids, one
index choosing both the record a move takes and its destination. It
passed at 82ebae2, and its counts showed why: no history reached a
promotion, and none moved a record out of STALE. Drawn from three ids,
with the walk and separate indices, it fails at 82ebae2 (AUD-101 below).
A second count then showed no promotion written under a binding in any of
the 200 histories, the binding falling late among the rest. That is why
the histories now open with bindings and publications, and why the five
fixed histories come first.

**AUD-101 (P2), fixed.** The store folds a move's policy and stale
reason from its payload wherever the payload has the key
(`p.get(key, the record's own)`). Every move it writes carries both keys,
and one that states no stale reason clears it. `reconstruct()` kept the
record's own unless the payload named a value. Through the store alone,
this matters for a record made stale with a reason and then picked up,
verified and promoted again. The second reader holds that record stale
for the reason; the store holds no reason. `compare()`, the diff of the
two readers, did not hold the field, nor where a record was created or
last moved. Past the gate, the policy matters too. A move whose payload
states no policy clears the record's in the store. A later promotion that
names none is then refused there (I5), and with it the history. The
second reader judged I5 on the policy it had kept, and held the record
PROMOTED and canonical with nothing reported. It is the only reader of a
history the store will not load. At 82ebae2 (scratchpad `repro_v1.py`,
`repro_v2.py`), picked up again after STALE, the store holds
`stale_reason` None and the second reader `'a dependency moved'`, and
`compare()` reports nothing. Past the gate, after the promotion naming
no policy, the store refuses the history (`seq 7: 'r0' VERIFIED ->
PROMOTED would be refused today: I5: promotion requires an explicit
policy identity in force`). The second reader holds r0 PROMOTED under
`'p0'`, canonical, with 0 unauthorized. The second reader now takes both
fields from the payload wherever it has the key, as the store does, and
`compare()` diffs the stale reason and where a record was created and
last moved. The search found it, on its first history that moved a
record out of STALE.

**AUD-102 (P2), fixed.** The store mapped an idempotency key to the
record it completed a request for, and refused the key for another
record (S25). For the same record it answered any request under the key
as the key's retry: it returned the record as it stood, wrote nothing
and refused nothing. At 82ebae2 (scratchpad `repro_v3.py`), a pick-up of
r1 under the key its create spent returned r1 PROPOSED. A revocation
under the key its promotion spent returned r1 PROMOTED, still canonical,
with nothing written, and its caller had no refusal to tell it so. The
fold now records, for each key, the request its record states: the
action, the actor, the record and the fields a retry carries again, and
none the store derived, such as the source state. `create()` and
`transition()` answer a spent key only for that request, and refuse any
other as "a different request". A move that names no policy asks for the
record's own, which its first attempt recorded however it named it, so
its retry naming none is answered. A create's policy is held exactly.
The snapshot, now version 5, carries the requests, and the restore
requires one for every key. A version-4 snapshot is foreign to this
reducer: a load from one replays the history, or refuses where a
checkpoint is required. The search showed it, in its counts and not in
its verdict: requests were answered with nothing written on moves no
earlier request had made, 21 times on PROMOTED to STALE. Both writers
answered alike, so the search passed. No package caller passes the store
a key; the reach is the store's contract with its callers.

**Tests.** The search, and 25 regression tests:

- for AUD-101, nine in `tests/test_second_reader_rules.py`;
- for AUD-102, 16 in `tests/test_agent_checkpoint.py`, with four
  malformed snapshots added to the table of refusals and the valid base
  snapshot made a version-5 one.

Four of them are controls, passing before the corrections and after: a
stale reason is held while the record is stale; a promotion naming its
policy after a move cleared the record's stands in both readers; a
payload stating neither field leaves the record's own in both; and a
retry naming no policy is the retry of a move that named one. The three
test files this pass changed hold 183 tests. Run on 82ebae2's code, 26
fail: the search, six of AUD-101's tests, 15 of AUD-102's and the four
new malformed snapshots. Each fails with its defect's symptom: 19 `DID
NOT RAISE StoreError`; the second reader's `'a dependency moved'` and
`'p0'` where the store holds None; `compare()` returning nothing for each
of the three fields; and r0 PROMOTED where the store refuses its
promotion. The search fails on its field-by-field agreement, its
falsifying history a record verified, made stale with a reason and
picked up again. The other 157 pass, the four controls among them. On
this pass's code all 183 pass, none skipped.

**Mutations.** Added:

- SR21 to SR28 to `second_reader_rules`, for AUD-101;
- CD16 to CD36 to `agent_checkpoint`, for AUD-102.

The correction of AUD-102 moved three anchored blocks, and S25a, S25b and
S26 were repaired to the blocks as they now stand, keeping their faults.
Every anchor in all 149 specs matches its source exactly once on this
pass's tree. Neither spec's weight changes: by the planner's rule, a spec
that gained mutations is weighed at the time measured for its earlier
form. The plan stays at 70 or 71 minutes a shard, and the planner's
comment names the two.

**Mutation runs.** On this pass's tree:

- `second_reader_rules`, run whole: 28 of 28 killed, each of SR21 to SR28
  by a test written for it.
- `agent_checkpoint`, run whole: 86 of 86 killed by a named test, the new
  entries and the repaired ones among them. CD18, CD19 and CD20 are
  killed first by `test_a_checkpointed_load_agrees_with_a_full_load`,
  which runs before the test written for them. CD35 and CD36 are killed
  first by the store's earlier retry tests. Run by hand against
  AUD-102's tests alone, each of the five is killed by them too.
- every entry on `agent_substrate/store.py` and
  `agent_substrate/reconstruct.py` in the 44 other specs that hold one:
  444 entries in 52 parts, all killed by a named test, one of them (SA6)
  by an error, not a failure.

In all, 558 entries ran and all were killed. After every run the sources
were restored byte-identical, verified by re-hashing, and no lane's tree
was left changed. Each lane ran on a tree built from the pass's scripts
alone, or on one held, file by file, to the final tree in every file its
specs mutate or run.

**Read.** At 82ebae2, of `agent_substrate/store.py`: the projection's
fields, `load`, `catch_up`, `_fold_new`, `_append_decided`, the fold,
`snapshot`, `_restore`, `load_from`, `canonical`, `create`, `transition`,
the policy binding and `add_dependency`. Of `agent_substrate/reconstruct.py`:
the replay of the authority records beside the store's fold
(`_create_refusal`, `_auth_refusal`, `_bound_promotion_refusal`, and the
binding, policy and record branches of `reconstruct`), with `compare()`.
Also read: the state machine and its check in `authority.py`, the policy
store's publish and withdraw, the scheduler's key rule, the readers of
record moves elsewhere (the research ledger's and the assurance graph's
folds, which hold neither field), and the in-package callers of the
store's keys, of which there are none. Each of this pass's changes was
written and reviewed as a diff.

**Observations, not changed.**

- `add_dependency()` refuses a record depending on itself. The store's
  fold and the second reader both accept one written past the gate, and
  agree on it. `canonical()` reads the cycle as not canonical in both,
  which fails closed.
- A history written past the gate may carry a second record under a
  spent key. The fold takes the later request as the key's, as it took
  the later record, and refuses neither. The key decides only how a retry
  is answered; each record is re-authorized on its own terms.
- The store's `bind_policies()` does not catch up before deciding. It
  decides under the writer lock, after the fold there, so a writer
  behind the log decides as a fresh one; the search holds it so.

**What is not established.**

- The search runs without a role registry, an authenticator, an evidence
  store or a view of governed execution, and on one kind of record. Role
  checks, authentication, evidence resolution, scientific admission and
  learned kinds are not in it.
- Four of the model's 14 edges are not taken on these seeds: PROMOTED to
  REVOKED, STALE to SUPERSEDED, STALE to REVOKED and SUPERSEDED to
  REVOKED.
- The egress authority, the secret store, the idempotency ledger, the
  proposal ingress, the research ledger and the inference gateway's
  ledger are not held to a load of their history up to their position.
- No mutation spec runs the searches, as before. Each new entry is killed
  by a regression test.
- Which histories a search draws moves with its source; the counts above
  are for this source.

### Stage 5, twenty-fourth pass: the idempotency ledger held to a full load (Wave B, part 5; AUD-103)

Wave B of the campaign is memory and replay. The twenty-third pass held
the authority store, and left six projections not held to a load of
their history from several writers. This pass holds the idempotency
ledger, the one that decides whether submitted work runs again. Reading
it beside the second reader found AUD-103; the ledger's search, written
after, fails on it at 918e25f. It is fixed.

**Hosted CI at 82ebae2 and 918e25f.** The twenty-third pass recorded
82ebae2's runs as read at 17:41 UTC, before their last shards ended.
They completed: all 44 check runs passed, read at 18:15, both
mutation-matrices aggregates among them, so Gate I is met at 82ebae2.
At 918e25f, read at 20:50: all 44 completed and passed, in eight
workflow runs. The push runs are 45676680170, 45676680032, 45676680043,
45676680567 and 45676680115, and the pull request's are 45676694391,
45676694402 and 45676694333. Gate I is met at 918e25f. The shards took
66 to 102 minutes from the start of their job to its end at 82ebae2, and
67 to 102 at 918e25f, against a plan of 70 or 71 minutes of specs. The
spread is the runners', not the weights'. Push shard 8 took 102 minutes
at 82ebae2, each of its 20 specs 1.03 to 1.63 times its weight. At
918e25f the same specs, at the same weights, took 67. The weights decide
placement, as the planner says; a shard's time moves with its runner by
up to half again.

**The search.** `tests/test_agent_writers.py` gains a sixth search,
`_Bindings`, on the same harness. Three writers, each an idempotency
ledger holding its own anchor, bind keys for two owners and two tools,
to one request and to another, for a task of their own and for the task
the scope already names. So the same request comes again under a bound
key, and another request comes under it. A binding is appended again
past the gate, byte for byte, carrying the first record's position, as a
crash-retry appends it. And another subsystem's records fall between
them, which the ledger folds past. After every operation every writer
holds what a load of the history up to its own position holds: its
bindings, the position of the last, and its own. Each bind decides and
writes as a ledger just loaded from a copy of the log decides and writes
beside it. And the second reader, `reconstruct_tasks()`, agrees with a
fresh load of the whole history: no anomaly, `compare_bindings` empty,
and every field the two readers both hold equal. On the test's own
seeds the search makes 1,386 writes, 689 of them by a writer behind the
log, with 346 catch-ups and 163 reopens. Written: 656 bindings, 241
retried appends and 111 records of another subsystem. Answered with the
binding in force, and nothing written: 248 binds of the same request.
Refused, as a different request under a bound key: 130. It takes 7 seconds here; the six searches together take 57.

**AUD-103 (P2), fixed.** `IdempotencyLedger.apply` asks a second record
for a bound scope its identity first. The identity is the whole binding:
its task, request, job and position, the position the record's own by
default. A byte-identical second record is taken as a retried append,
and any other is refused as a rebinding. Only a new binding is asked
whether it names its own position. The ledger also refuses to read a
binding whose request identity is no digest, whose job is no str or
whose position is no int. `_replay_binding` asked the position first. So
the ledger's own retried append, which carries the first record's
position, was reported as backdated. Of a repeat it asked only the task
and the request. So a repeat at its own position, or naming another job,
was taken silently; the ledger refuses either history. It also took the
three bindings the ledger cannot read. And `compare_bindings` did not
diff the job, which both readers hold. At 918e25f (scratchpad
`repro_w1.py`), the retried append left the ledger holding one binding,
and the second reader reported `seq 1: binding claims bound_seq 0, which
backdates the moment a duplicate would first have been caught`. A repeat
at its own position, and one naming another job, made the ledger refuse
the history (`already bound to task 'task-1', and this record rebinds
it`); the second reader reported nothing. `_replay_binding` now asks
identity first, of the whole binding, and takes only a byte-identical
repeat as the binding's retry. Any other is reported as a rebinding,
naming what differs. A new binding is asked its position as before. A
request identity that is no digest, a job that is no str and a position
that is no int are each reported, as the ledger refuses them.
`compare_bindings` diffs the job. The search's retried appends found it:
at 918e25f it fails on the first, as above.

**Tests.** The search, and nine regression tests in
`tests/test_agent_idempotency.py`:

- the retried append, taken by both readers;
- a repeat at its own position, and one naming another job, each refused
  by both;
- a request identity that is no digest, a job of 7 and a position of
  True, each an anomaly for both;
- `compare_bindings` diffing the job;
- two controls, passing before the correction and after it: a new
  binding claiming another position, refused by both; and a binding
  appended with no job, held by both with the empty job the ledger
  defaults to. The second was written after I28 survived (below):
  every binding the ledger writes names a job, so no test told the two
  readers' defaults apart.

The changed test files' cases run here are 56: the idempotency file's 55
and the new search. Run on 918e25f's code, 8 fail, each with its
defect's symptom. The retried append and the repeat naming another job
are reported as backdated. The repeat at its own position and the three
unreadable bindings are reported as nothing. `compare_bindings` returns
nothing for the job. And the search fails on its first retried append.
The other 48 pass, the two controls among them. On this pass's code all
56 pass, and the 13 test files that exercise the ledger and the second
reader hold 658 tests, all passing.

**Mutations.** Added I21 to I29 to `agent_idempotency`, for AUD-103:
the position asked first; a repeat not asked its job, or its position;
the three reads taken; a position of True taken; the job undiffed; the
payload's job held; and a new binding allowed another position. I17's
anchor, on the rebinding the correction rewrote, still matches its
source once, and its fault is unchanged. Every anchor in all 149 specs
matches its source exactly once on this pass's tree. By the planner's
rule `agent_idempotency` is weighed at its earlier time; the plan stays
at 70 or 71 minutes a shard, and the planner's comment names it.

**Mutation runs.** On this pass's tree:

- `agent_idempotency`, run whole: 29 of 29 killed, each of I21 to I29
  by a test written for it. Its first run killed 28. I28 survived: no
  test held a binding whose record names no job, since every binding
  the ledger writes names one. The control above was written for it,
  fails under it, and kills it in the second run.
- `agent_agents`, `decided_appends` and `proposal_crash_recovery`, whose
  suites run the changed idempotency tests, run whole on the tree
  holding the new control: 61 of 61, 14 of 14 and 12 of 12 killed, each
  by a named test.
- every entry on `agent_substrate/reconstruct.py` in the 36 other specs
  that hold one: 384 entries in 43 parts, all killed by a named test.

In all, 500 entries ran on the final tree and all were killed. After
every run the sources were restored byte-identical, verified by
re-hashing, and no lane's tree was left changed. Each lane ran on a tree
built from the pass's scripts alone; the parts' trees lack only the
second control, in a test file none of their suites runs. The first runs
of the three specs above ran on a tree without the second control, and
that test file was rewritten on it while the last of them ran; all three
were run again. The new test adds kills and removes none, and the first
runs killed 61 of 61, 14 of 14 and 12 of 12.

**Read.** At 918e25f, `agent_substrate/idempotency.py` again, whole:
`request_identity`, `scope_identity`, `Binding`, `binding_from_record`,
the projection, `apply`, `catch_up`, `lookup` and `bind`. Of
`agent_substrate/reconstruct.py`, `_replay_binding` and
`compare_bindings`, with the audit trail's binding step in
`agent_substrate/audit.py`. Of the tests and the spec changed, the parts
their ledger rows name. Each of this pass's changes was written and
reviewed as a diff.

**Observations, not changed.**

- The ledger refuses a repeat that names the same task with a message
  saying the record "rebinds it to" that task. The refusal is right; its
  words name no difference.
- The audit trail's binding step reports the owner from the event, as
  the ledger takes it.

**What is not established.**

- The proposal ingress, the egress authority, the secret store, the
  research ledger and the inference gateway's ledger are not held to a
  load of their history from several writers.
- The search binds through the ledger alone. Bindings the governed
  runner makes beside its task records, and the escalation an uncertain
  external effect raises, are not in it.
- No mutation spec runs the searches, as before. Each new entry is
  killed by a regression test.
- Which histories a search draws moves with its source; the counts above
  are for this source.

### Stage 5, twenty-fifth pass: the proposal ingress held to a full load (Wave B, part 6; AUD-104 and AUD-105)

Wave B of the campaign is memory and replay. The twenty-fourth pass held
the idempotency ledger and left five projections not held to a load of
their history from several writers. This pass holds the proposal
ingress, where a proposal an AI makes enters the log. Reading it beside
the second reader found AUD-104 and AUD-105. The ingress's search,
written after, fails on both at 8536473. Both are fixed.

**Hosted CI at 8536473.** Read at 19:59 UTC: all 44 check runs completed
and passed, in eight workflow runs, both mutation-matrices aggregates
among them. The push runs are 46710507534, 46710507592, 46710507456,
46710507665 and 46710507764, and the pull request's are 46710522727,
46710522680 and 46710522774. Gate I is met at 8536473. The shards took
64 to 97 minutes from the start of their job to its end, against a plan
of 70 or 71 minutes of specs. One of the pull request's shards waited 38
minutes for a runner before it began, and then took 75.

**The search.** `tests/test_agent_writers.py` gains a seventh search,
`_Proposals`, on the same harness. Three writers, each an ingress
holding its own anchor, receive proposals from two agents under three
names. One of those names is an agent's own, which may receive the other
agent's proposals and not its own. The same proposal comes to more than
one writer. A receipt is appended again past the gate, byte for byte, as
a crash-retry appends it. And another subsystem's records fall between
them. After every operation each writer holds what a load of the history
up to its own position holds. Each receipt decides and writes as an
ingress just loaded beside it decides and writes. And the second reader
agrees with a fresh load field by field. A history may close with a
receipt the ingress never writes: the proposing agent's own, one in
another's name, one claiming authority, or one of an envelope of another
schema or with another key in its request. Then the ingress refuses the
history, on a load and on a catch-up along either route. The second
reader reports the receipt, and holds what it held before it. Five fixed
histories, one for each such receipt, run first. On the test's seeds the
search makes 1,681 writes, 918 of them by a writer behind the log, with
257 catch-ups and 135 reopens. Written: 637 receipts, 319 receipts
appended again and 144 records of another subsystem. Answered with the
receipt in force, nothing written: 383 receipts of a proposal already
received. Refused at the gate: 178, an agent receiving its own proposal.
Closing receipts refused by both readers: 73 (6 the agent's own, 16 in
another's name, 18 claiming authority, 25 of another schema and 8 with
another request key).
On this pass's machine, quiet, the search took 15.9 and 17.6 seconds in
two runs, and the seven searches 96 and 97. The bindings search, 6.8
seconds in the last pass's measurement, took 9.2 and 10.4 here: this
machine is not that one.

**AUD-104 (P2), fixed.** `receive()` writes a receipt only as an
ingress, in its own name, never for a proposal of its own agent. The
receipt claims no authority and carries four keys. It receives a /2
proposal only when its check of the inference the proposal names finds
nothing. `_fold_receipts` asked of a receipt only that its envelope
parse, that its digest be the envelope's, and that its target be the
proposal id. So it took a receipt the proposing agent wrote, one in
another receiver's name, one claiming authority and one carrying another
key. `pending()` offered each for recovery to resubmit, and `submit()`
ran it, as the agent's. `submit()` never asked a /2 proposal's inference
again, so a /2 receipt appended past the gate was submitted on its claim
alone. The second reader reported the agent's own receipt and the other
name, and held both, as it held the rest. At 8536473 (scratchpad
`repro_x1.py`), a receipt by the proposing agent, one in the name
`someone-else` and one claiming authority `VERIFIED` were each taken,
and `pending()` offered each for resubmission. A /2 receipt naming an
inference the log never granted was taken and offered, and `submit()`
ran it. Now `_fold_receipts` refuses a receipt with other keys than the
four `receive()` writes, one in another name than its writer's, one its
proposing agent wrote, and one claiming authority. The history is
refused, as one holding a receipt whose digest is not its envelope's
always was. `submit()` asks a /2 proposal's inference again, and refuses
it if it has no check to ask or the check finds a problem. The second
reader restates the receipt's keys and authority, and holds none of the
receipts it reports.

**AUD-105 (P3), fixed.** `ProposalEnvelope.parse` refuses an envelope
of another schema, over 64 KiB, nested deeper than eight, or carrying
what looks like a credential. It refuses one from an agent or a source
that is no name, and one whose context, citations, rationale, parent,
iteration, creator or request its rules do not take. The ingress then
refuses the history. `_sub_proposal` restated five of those rules: the
field set, the authority, the kind, the authority-bearing keys and the
id. Its comment named that subset. An envelope breaking any other rule
it held without a word, and one of an unknown kind it reported and held.
At 8536473, receipts written as the ingress writes them, of an envelope
of schema `proposal-envelope/9`, of a model run named `not a name!`, of
71,019 bytes, nested deeper than eight, carrying a secret key, from an
agent `not a name!`, and at iteration 3 with no parent: the ingress
refused each history, and the second reader reported nothing and held
each. Now `_prop_unreadable` restates every rule of the parse those five
checks do not, with `_prop_request` for each kind's request, and the
reader holds none of what it reports. Names, ids and credentials are
restated as character sets and scans, not as the ingress's regular
expressions. The reader's imports are held to an allow-list, which
refused `re` when the first form of this correction imported it. And
the same patterns, run on the same engine, would agree by construction.
A differential test holds the scan to the ingress's patterns on the
strings 3,000 derandomized draws make of their parts, other scripts'
letters and digits and whitespace beyond the ASCII among them.

**Tests.** The search, and in `tests/test_proposal_ingress.py`, placed
before the governed submission so that a mutation's tests reach them
early:

- each receipt the ingress never writes, refused by both readers: the
  agent's own, another name, authority, another key, a key missing (5);
- a /2 receipt past the gate, never submitted with no check or with a
  check finding a problem (2);
- every rule of the parse, broken in a receipt past the gate, refused by
  both readers for that rule (83);
- the credential scan against the ingress's patterns (1), and an unknown
  kind reported with the envelope read on (1);
- controls, passing before the correction and after it: a receipt by
  another ingress taken by both, a /2 proposal its check bears out
  submitted as its agent's, and an envelope at each bound the ingress
  reads taken by both (17), tokens running into a word among them.

The ingress file now holds 190 cases, 79 of them from before. With the
search, 191 cases ran on 8536473's code. 93 failed, each with its
defect's symptom. The ingress took the receipt, or submitted the /2
proposal. The second reader noted nothing and held the envelope. The
scan was not there. And the search did not see its first closing receipt
refused. The other 98 passed: the 79 from before and the 19 controls.
One control first also asserted that the check was asked, and so
failed before the correction; that assertion was dropped from it, the
check's being asked shown by the case in which it refuses. On this
pass's code all 191 pass.
The 61 test files that read proposals or the second reader's subsystems,
these two among them, ran on this pass's code: 3,337 passed and 3
skipped, each skip environmental (2 for IPv6, 1 for the FEniCSx and FMI
runtimes). The first form of the correction, which imported `re`, failed
there the second reader's import allow-list and nothing else.

**Mutations.** Added PI21 to PI27 and SR8 to SR86 to `proposal_ingress`,
86 entries: the receipt's four checks and the /2 check at submission
(AUD-104); and on the second reader, holding what it reports, the
receipt's keys and authority, and each restated rule of the parse, with
each bound a control holds (AUD-104, AUD-105). Every anchor in all 149
specs matches its source exactly once on this pass's tree, PV1's among
them: the submission's check is written so as not to repeat its line.
By the planner's rule `proposal_ingress` is weighed at its earlier time;
the plan stays at 70 or 71 minutes a shard, and the planner's comment
names it.

**Mutation runs.** On this pass's tree:

- `proposal_ingress`, run whole: 116 of 116 killed, in 608 seconds here
  against its weight of 119. Each of PI21 to PI27 and SR8 to SR86 was
  killed by a test written for it: 63 by an envelope the ingress cannot
  read, 9 by an envelope at a bound it reads, 7 by a receipt it never
  writes, 4 by a /2 receipt past the gate, 2 by the credential scan's
  differential test and 1 by the unknown kind.
- every entry on `agent_substrate/reconstruct.py` and
  `agent_substrate/proposals.py` in the 38 other specs that hold one:
  392 entries in 45 parts, all killed by a named test.

In all, 508 entries ran on the final code and all were killed. After
every run the sources were restored byte-identical, verified by
re-hashing, and no lane's tree was left changed. Each lane ran on a tree
built from the pass's scripts alone, the code, the tests and the specs,
verified by its tree hash.

**Read.** At 8536473, `agent_substrate/proposals.py` again, whole, all
712 lines. Of `agent_substrate/reconstruct.py`, the replay of a receipt
(`_sub_proposal`, `_sub_proposal_inference`) and the dispatch to it. Of
the gateway, `binding_problems`, which `submit()` now asks again. Of the
tests and the specs, the parts their ledger rows name. Each of this
pass's changes was written and reviewed as a diff.

**Observations, not changed.**

- A /2 receipt appended past the gate is still held as received, by the
  ingress and by the second reader, which reports its inference. Nothing
  runs it.
- A refused history stops the ingress until it is repaired, as a receipt
  whose digest is wrong always has.
- Without the signed-event profile a receipt's writer is a claim.

**What is not established.**

- The egress authority, the secret store, the research ledger and the
  inference gateway's ledger are not held to a load of their history
  from several writers.
- The search receives /1 proposals only. A /2 proposal needs a gateway
  that granted its inference, and the /2 rules are held by the
  regression tests, not by the search.
- The credential scan is held to the ingress's patterns on strings drawn
  from their parts, not on every string.
- No mutation spec runs the searches, as before. Each new entry is
  killed by a regression test.
- Which histories a search draws moves with its source; the counts above
  are for this source.

### Stage 5, twenty-sixth pass: the egress authority held to a full load (Wave B, part 7; AUD-106 and AUD-107)

Wave B of the campaign is memory and replay. The twenty-fifth pass held
the proposal ingress and left four projections not held to a load of
their history from several writers. This pass holds the egress
authority, which decides what a task may send over the network. Reading
its fold beside the second reader found AUD-106, in the replay the
egress authority and the secret store share. The authority's search,
written after, fails on it at 29aff0b. It is fixed. AUD-107, found after
it, is recorded open.

**Hosted CI at 29aff0b.** Read at 22:52 UTC: all 44 check runs completed
and passed, in eight workflow runs, both mutation-matrices aggregates
among them. The push runs are 46742751941, 46742751389, 46742751543,
46742751444 and 46742751464, and the pull request's are 46742767987,
46742768108 and 46742767941. Gate I is met at 29aff0b. The shards took
56 to 97 minutes from the start of their job to its end, against a plan
of 70 or 71 minutes of specs. Shard 1, which holds `proposal_ingress`
and its 86 new entries, took 81 minutes in the push run and 77 in the
pull request's. Four of the pull request's shards waited 13 to 33
minutes for a runner before they began.

**The search.** `tests/test_agent_writers.py` gains an eighth search,
`_Egress`, on the same harness. Three writers, each an egress authority
holding its own anchor, issue grants over two hosts under ids that come
again, for two issuers. They revoke them, by their issuers and by
others. They decide requests to either host and record the decision,
which is decided again under the lock where it is written. A grant is
appended again past the gate, byte for byte, as a crash-retry appends
it, carrying the first record's position. And another subsystem's
records fall between them. After every operation each writer holds what
a load of the history up to its own position holds. Each write decides
as an authority just loaded beside it decides. And the second reader
agrees with a fresh load on every field of a grant both hold. On the
test's seeds the search makes 1,709 writes, 920 of them by a writer
behind the log, with 224 catch-ups and 88 reopens. Written: 412 grants,
254 grants appended again, 44 revocations by their issuers, 365 recorded
decisions (225 allowed and 140 denied) and 134 records of another
subsystem. Refused: 344 grants under an id in force, and 156
revocations, of a grant not issued (116), by another than its issuer
(33) and of one revoked already (7).
On this pass's machine, quiet, the search took 10.7 and 11.7 seconds in
two runs.

**AUD-106 (P2), fixed.** Both grant stores, the egress authority's and
the secret store's, refuse a grant record whose stated digest is not the
digest of the grant they read from it. They ask a second record of a
granted id its identity first, and take a byte-identical one as a
replay. They ask only a new grant whether it names its own position, an
int. `_sub_grant`, one function for both, asked the position first. So
it read either store's retried append, which carries the first record's
position, as backdated. It never asked a stated digest, so it held a
grant whose digest was not its body's. It read a grant's id from beside
its body when the body named none, took a position of True at seq 1, and
took a grant naming no position. At 29aff0b, for each store (scratchpad
`repro_y1.py`, `repro_y2.py`): a grant issued through the store and
appended again was taken by the store, and the second reader reported
`claims issued_seq 0 at seq 1; it would predate its own record`. A grant
whose stated digest was all zeros was refused by the store and held by
the second reader, which reported nothing. `_sub_grant` now asks a grant
its body's digest, takes its id from the body, and asks identity first:
the same digest is a retry, another a rebinding. Only a new grant is
asked its position, an int and not True.

Asking the digest of the body as written showed one more case
(`repro_y3.py`): the egress authority took a body in another form than
it writes, such as a host in upper case, under the digest of the grant
it read from it, which the corrected reader refused. A grant record is a
body its store wrote, and both stores now refuse one whose body is not
the grant they read from it. So a body is its own digest wherever a
store takes it, and the two readers ask the same question of it.

**AUD-107 (P3), open.** `grant_from_record` in each store refuses a body
with unknown or missing fields, or with ids, schemes, ports, methods,
address classes, pinned addresses or paths its rules do not take. It
refuses an expiry before the grant's start, and, with AUD-106's
correction, a body not in its form. The second reader asks a body its
digest, its id and its position, and nothing of its content. On this
pass's tree an egress grant naming its host in upper case, and one
naming port 70000, each under its own digest, are refused by the
authority and held by the second reader, which reports nothing.
Restating the egress grant's parse needs the IP literals and the path
forms the store reads with `ipaddress` and `pathlib`. The reader's
import allow-list holds neither. The restatement is the next pass's.

**Tests.** The search, and in `tests/test_second_reader_rules.py`, for
each store:

- a retried append, taken by both readers;
- a stated digest not the body's, a position of True, an id only beside
  the body, no position, and a body in another form than its store
  writes, each refused by both readers.

Four tests of the second reader's grant rules in
`tests/test_agent_second_reader.py` built their grants with a digest no
body had (`"d" * 64`, `"e" * 64`), or with no position, or with a
position the record did not land at. The corrected reader refuses such a
grant, as both stores do, so the four failed on its first form. Their
fixtures now state the body's digest and the position the record lands
at; their assertions are unchanged. Of the 171 cases these two files and
the search make, 13 fail on 29aff0b's code, each with its defect's
symptom: the reader reported the retry, held the others, and the search
saw its first retried grant reported. The other 158 pass, the four
fixtures among them. On this pass's code all 171 pass. The 21 test files
that touch grants passed on it, but for 4 environmental skips.

**Mutations.** Added SR29 to SR36 to `second_reader_rules`: the digest
unasked; a retry taken for a rebinding; the id read from beside the
body; a position of True taken; a position not asked, or taken where the
record lands; and each store taking a body in another form. Every anchor
in all 149 specs matches its source exactly once on this pass's tree,
D13 and R27, on the grant replay's rebinding and revocation rules, among
them.

**Mutation runs.** On this pass's code:

- `second_reader_rules`, run whole: 36 of 36 killed, in 756 seconds,
  each of SR29 to SR36 by a test written for it.
- `agent_second_reader`, whose suite holds the four repaired fixtures,
  run whole: 129 of 129 killed, in 1,591 seconds.
- every entry on `agent_substrate/reconstruct.py`,
  `agent_substrate/netauth.py` and `agent_substrate/secrets.py` in the
  40 other specs that hold one: 475 entries in 48 parts, all killed by a
  named test.

In all, 640 entries ran on the final code and all were killed. After
every run the sources were restored byte-identical, verified by
re-hashing, and no lane's tree was left changed. Each lane ran on a tree
built from the pass's scripts alone, the code, the tests and the specs,
verified by its tree hash.

**Read.** At 29aff0b, of `agent_substrate/netauth.py`, the grant fold,
`issue`, `revoke` and `_authorize_revoke`, `authorize` and `record`,
`grant`, `grant_from_record` and the host and path normalisers. Of
`agent_substrate/secrets.py`, the grant fold, `grant`,
`grant_from_record` and `issue`. Of `agent_substrate/reconstruct.py`,
`_sub_grant` and the dispatch to it. Of the tests and the specs, the
parts their ledger rows name. Each of this pass's changes was written
and reviewed as a diff.

**Observations, not changed.**

- The revocation rules agree: only a grant's issuer withdraws it, and a
  revocation of a grant never issued is refused by the store and
  reported by the reader.
- A recorded decision is decided again under the lock: in the search,
  every decision a writer behind the log recorded was the one a writer
  just loaded recorded beside it.

**What is not established.**

- AUD-107, above.
- The secret store, the research ledger and the inference gateway's
  ledger are not held to a load of their history from several writers.
  The secret store's grants share AUD-106's correction and its tests.
- The search contracts no service, so no quota is drawn down.
- No mutation spec runs the searches, as before. Each new entry is
  killed by a regression test.
- Which histories a search draws moves with its source; the counts above
  are for this source.

### Stage 5, twenty-seventh pass: a grant read by every rule its store reads it by (AUD-107 and AUD-108)

The twenty-sixth pass left AUD-107 open: the second reader asked an
egress or secret grant its digest, its id and its position, and nothing
of its content. This pass restates both grant stores' parse in the
second reader, as the twenty-fifth restated the proposal envelope's
(AUD-105). Writing the tests that hold the two readers together found
AUD-108: the egress authority held a grant record to its form by
Python's equality, in which 1 is True. Both are fixed.

**Hosted CI at cdc047c.** Read at 02:06 UTC: all 44 check runs completed
and passed, in eight workflow runs, both mutation-matrices aggregates
among them. The push runs are 46772801908, 46772801777, 46772801789,
46772801817 and 46772801824, and the pull request's are 46772812807,
46772812811 and 46772812866. Gate I is met at cdc047c. The shards took
67 to 100 minutes from the start of their job to its end, against a plan
of 70 or 71 minutes of specs. Shard 4, which holds
`second_reader_rules`, took 99 minutes in the push run and 96 in the
pull request's. In the push run `second_reader_rules` itself took 786
seconds, against its weight of 213. Three of the pull request's shards
waited 30 to 38 minutes for a runner before they began, and two waited
7.

**AUD-107 (P3), fixed.** `grant_from_record` and `grant()` in each store
refuse a body with unknown or missing fields, or with ids, schemes,
ports, methods, address classes, pinned addresses or paths their rules
do not take. They refuse an expiry before the grant's start, and, with
AUD-106's correction, a body not in the form the store writes. At
cdc047c (scratchpad `repro_z1.py`), an egress grant naming port 70000,
one pinning `1.2.3.999`, one with the path `/a/../b`, a secret grant
whose purposes are unsorted, and one carrying a field `note`, each under
its own digest, were refused by their store and held by the second
reader, which reported nothing.

`_grant_unreadable` now restates each store's parse and the form its
`issue()` writes:

- the field set, the ids non-empty strings, the position an int and the
  expiry -1 or an int at or after it;
- for an egress grant, its schemes, hosts, ports, methods, paths,
  address classes and pinned addresses, each a list of what the store
  takes, sorted and without repeats as it writes them;
  `allow_unpinned_addresses` a bool, and the direction `EGRESS`;
- for a secret grant, its purposes.

Hosts and paths are held to the form the store keeps them in. An IP
literal is read as `ipaddress` reads one, IPv4 and IPv6, scopes among
them. The reader's import allow-list holds neither `ipaddress` nor
`pathlib`, so both are restated with string scans. `_sub_grant` asks it
after the position, so AUD-106's reports keep their words, and reports a
grant it refuses as `not one its store reads`. The restatement and the
stores agreed on every string of up to five of 21 parts of IP literals
(3,178,305 strings), up to seven of eight path parts (1,676,649) and up
to six of nine host parts (597,871), on Python 3.12 and on 3.13
(scratchpad `z_tests/enum_rules.py`).

**AUD-108 (P3), fixed.** AUD-106's correction made both stores refuse a
grant record not in the form they write, by asking whether the record
equals the body of the grant read from it. The egress authority reads
`allow_unpinned_addresses` through `bool()`. Python's equality takes 1
and 1.0 for True, and 0, 0.0 and -0.0 for False. So a body naming one of
those, under the digest of the grant read from it, which is not its own
body's digest, was taken. At cdc047c a body naming 1 so was taken by the
authority, and the second reader, which asks the body's digest, reported
`states a digest that is not its body's`. Of 1,469 egress records drawn
from near misses that the authority's parse took, equality and the bytes
parted on 190, all through those five values (scratchpad
`z_tests/netauth_eq.py`). The authority now compares the record's digest
with the grant's. The secret store converts none of its fields on the
way in. On the 400 of 2,671 records drawn from near misses that its
parse took, its equality and the bytes never parted
(`z_tests/secret_eq.py`), so it is left as it was.

**A correction to the record.** At cdc047c the report's paragraph on
findings fixable here and open named two, AUD-040 and AUD-079, while
AUD-107 was a third. The pull request's description named all three.
With AUD-107 fixed the paragraph is right again. The report's row on
merge readiness named no all-green hosted run after the sixteenth pass;
it names cdc047c's.

**Tests.** In `tests/test_second_reader_rules.py`:

- 34 bodies a store does not read, one or more for each restated rule,
  each under its own digest and refused by both readers;
- a body naming each of the five numbers for a bool, under the digest of
  the grant read from it, refused by both;
- a grant expiring before it is issued, for each store, refused by both;
- five bodies each store reads, at the bounds of its rules, taken by
  both;
- the names the reader restates (fields, schemes, methods, address
  classes, direction, the expiry that never comes), held to the stores';
- for each store, 600 bodies drawn from the near misses of every rule,
  each stated under its own digest or the digest of the grant its store
  reads from it: the store refuses the history exactly when the second
  reader reports the grant and holds nothing;
- the restated IP, path and host rules against `ipaddress` and the
  store's normalisers, on 3,000, 2,000 and 2,000 drawn strings.

Four tests in `tests/test_agent_second_reader.py` built their grants as
minimal bodies, a grant_id and little else, which no store reads. The
corrected reader refuses such a grant, as both stores do, so the four
failed on its first form, each reporting its grant as `not one its store
reads`. `_granted` now builds each grant through its store's own
constructor. Their assertions are unchanged but one: the rebinding test
reads the host from the body's `hosts`, the field the store writes. The
repaired four pass on cdc047c's code and on this pass's.

Of the 56 cases these two files gain or change, 47 fail on cdc047c's
code, each with its defect's symptom: the store took the five numbers
for a bool, the second reader held the rest, and the new names and rules
were not there to ask. The other 9 pass, the five bodies both take and
the four repaired fixtures. On this pass's code all 56 pass. The 23 test
files that touch grants passed on it, but for 4 skips: this machine has
no IPv6.

**Mutations.** SR35, the egress authority's form check, is re-anchored
to the byte comparison. Added SR37 to SR65 to `second_reader_rules`: the
authority's form compared by equality again (SR37); the content not
asked; and one for each restated rule, among them an unknown field, an
empty id, a position of 0.0, an expiry before the start or of True,
repeats, an empty list, a bare string, upper case in a host, an inner or
bare wildcard, an empty label, two leading slashes, `..`, a path the
store would rewrite, a leading zero, an octet of 256, digits that are
not ASCII, an empty scope, a `::` standing for no group, a group of five
digits, a slash in a scope, port 0, a number for a bool, a direction,
OPTIONS, and an empty purpose. Every anchor in all 149 specs matches its
source exactly once on this pass's tree.

SR47 as first written dropped the trailing dot from the host's form, and
it survived. A trailing dot leaves an empty last label, which the reader
refuses on its own, so that mutant changed nothing the reader does: it
was equivalent. It is replaced by one dropping the lower case, which a
test kills. The form check keeps the store's normalisation as the store
writes it.

**Mutation runs.** On this pass's code:

- `second_reader_rules`, run whole: 65 of 65 killed, in 1,366 seconds,
  each of SR35 and SR37 to SR65 by a test written for it.
- `agent_second_reader`, whose suite holds the four repaired fixtures,
  run whole: 129 of 129 killed, in 1,335 seconds. `agent_lease_renewal`
  and `agent_service_authority`, whose suites hold that file too, run
  whole: 11 of 11 and 14 of 14 killed.
- every entry on `agent_substrate/reconstruct.py` and
  `agent_substrate/netauth.py` in the 36 other specs that hold one: 397
  entries in 43 parts, all killed by a named test.

In all, 616 entries ran on the final code and all were killed. After
every run the sources were restored byte-identical, verified by
re-hashing, and no lane's tree was left changed. Each lane ran on a tree
built from the pass's scripts alone, the code, the tests and the specs,
verified by its tree hash before every part.

The container restarted while the lanes first ran. Each lane was left
holding the mutant it was testing, which its tree hash showed. Each was
rebuilt from the scripts, the harness's own recovery found its sources
clean, and every part ran again on the rebuilt tree: the counts above
are that run's.

**Hosted cost.** `second_reader_rules` took 1,366 seconds here, against
756 for its 36 entries at the last pass, which took 786 hosted at
cdc047c. At that ratio it will take near 1,420 seconds hosted, and shard
4, which holds it and took 99 minutes at cdc047c, near 110: inside the
job's 150. Its weight stays the time measured for its earlier form, as
the plan's rule is, so the plan still puts shard 4 near 71 minutes. The
shards' spread at cdc047c, 67 to 100 minutes against a plan of 70 or 71,
says the weights want measuring again.

**Read.** At cdc047c, of `agent_substrate/netauth.py`, `grant()`,
`grant_from_record`, `_seq`, `_lower_str`, `_normalise_hosts`,
`_normalise_paths` and the grant fold's form check. Of
`agent_substrate/secrets.py`, `grant()`, `grant_from_record` and the
grant fold's form check. Of `agent_substrate/reconstruct.py`,
`_sub_grant`. And, for the restatement, how Python 3.12's `ipaddress`
reads an IPv4 and an IPv6 literal and how `PurePosixPath` parses a path.
Each of this pass's changes was written and reviewed as a diff.

**Observations, not changed.**

- A grant expiring after -1.0 never expires, to both stores and the
  second reader alike: -1.0 equals -1, and the canonical form keeps the
  number as written.
- The second interpreter's job runs `tests/test_agent_*.py` only, so on
  3.13 the restatement is checked by this pass's sweep, not by CI.

**What is not established.**

- The rules are restated, not shared: a change to either store's parse
  must be restated in the reader. A test holds the names to the stores'
  and the differential tests hold the rules.
- The secret store, the research ledger and the inference gateway's
  ledger are not held to a load of their history from several writers.
- No mutation spec runs the searches, as before. Each new entry is
  killed by a regression test.

### Stage 5, twenty-eighth pass: the secret store held to a full load (Wave B, part 8; AUD-109 and AUD-110)

Wave B of the campaign is memory and replay. The twenty-sixth pass held
the egress authority to a load of its history from several writers, and
the twenty-seventh closed AUD-107. This pass holds the secret store,
which holds the credentials a task may use and records each use of one.
Reading its reveal beside the second reader found AUD-109, which the
egress authority and the read path share. The store's search, written
after, found AUD-110 at its first use by a writer behind the log, and
fails on AUD-109 once AUD-110 is corrected. Both are fixed.

**Hosted CI at 6fe307d.** Read at 06:27 UTC: all 44 check runs completed
and passed, in eight workflow runs, both mutation-matrices aggregates
among them. The push runs are 46809503087, 46809502985, 46809503051,
46809503072 and 46809503077, and the pull request's are 46809511338,
46809511326 and 46809511421. Gate I is met at 6fe307d. The shards took
57 to 116 minutes from the start of their job to its end, against a plan
of 70 or 71 minutes of specs. Shard 4, which holds
`second_reader_rules`, took 104 minutes in the push run and 116 in the
pull request's, inside the job's 150. In the push run
`second_reader_rules` itself took 1,565 seconds for its 65 entries,
where the last pass expected near 1,420; this pass's four more will take
it near 1,660. Three of the pull request's shards waited 22 to 31
minutes for a runner before they began, and two waited 7 and 9.

**The search.** `tests/test_agent_writers.py` gains a ninth search,
`_Secrets`, on the same harness. Three writers, each a secret store
holding its own anchor and the secret's value, as a deployment's
processes would, issue grants over one secret under ids that come again,
by two issuers, for terms bounded and not. They revoke them, by their
issuers and by others. They reveal the secret under them, each use
decided again under the lock where its record is written. A grant is
appended again past the gate, byte for byte. And another subsystem's
records fall between them. After every operation each writer holds what
a load of the history up to its own position holds. Each write decides
as a store just loaded beside it decides. And the second reader agrees
with a fresh load on every field of a grant both hold, and takes every
use recorded. On the test's seeds the search makes 1,818 writes, 923 of
them by a writer behind the log, with 170 catch-ups and 105 reopens.
Written: 377 grants, 223 grants appended again, 237 uses of the secret,
82 revocations by their issuers and 122 records of another subsystem.
Refused: 394 grants, under an id in force (387) or stamped past their
end (7); 281 uses, under a grant never issued (226), revoked (37) or
expired (18); and 102 revocations, of a grant not issued (71), of one
revoked already (20) and by another than its issuer (11). Its names were
first those of the scheduler's search, `_s_history` among them, which
the repository's test that no definition is silently shadowed refused;
they are its own now.

**AUD-109 (P2), fixed.** The read path, the egress authority and the
secret store each decide a use under the writer lock, folded through
`head_seq`, the last record, and write the record of the use at
`head_seq + 1`: a read recorded, an egress request recorded as allowed,
a secret revealed and its access recorded. Each judged the grant at
`head_seq`. The read path asked `in_force(head_seq)`, the egress
authority set its position to `head_seq`, and the secret store asked at
its own position, the head. So with the head at a grant's last position,
each allowed the use and recorded it one past the grant's end. Their
comments say the decision is taken "at the position the record is
written", and that a grant is asked whether it was in force "at its own
position". The second reader judges a use there (D-2026-156). At 6fe307d
(scratchpad `repro_aa1.py`, `repro_aa2.py`), with a grant expiring after
seq 2 and the head at 2, the secret store revealed the value and
recorded the use at seq 3, and the egress authority recorded the request
allowed at seq 3. The second reader reported `secret grant 'g1' expired
after seq 2, and was used`, and the same of the request. The read path,
with a capability expiring after seq 3 and the head at 3, read and
recorded the read at seq 4, which the second reader reported. No store's
own load re-judges a recorded use, so each took its history. Each writer
now judges the use at `head_seq + 1`. The early checks taken before the
lock still ask at the head; nothing they decide is recorded.

**AUD-110 (P3), fixed.** `resolve()` checks a use against the store's
grants before it hands out a handle, and it never folded what other
writers had appended since the store loaded. At 6fe307d, in the search's
first history to reach it, one writer issued `s0` and a second, loaded
before, was asked to reveal under it: it refused, `no secret grant 's0'
was ever issued`, and wrote nothing, where a store just loaded beside it
revealed and recorded the use. The other way, a grant revoked since
still resolved; `reveal()` refused it under the lock, as D-2026-156 made
it, so no value left. `resolve()` now folds the log first, as the egress
authority's `authorize()` does.

**Tests.**

- In `tests/test_second_reader_rules.py`, for each of the three writers:
  a use at its grant's last position, whose record would land past it,
  refused by the writer while the second reader notes nothing; and one
  position earlier, recorded at the grant's last position and taken by
  both.
- In `tests/test_agent_secrets.py`: a store behind the log reveals under
  a grant issued since, and refuses under one revoked since, as a store
  just loaded does.
- The search, which at 6fe307d fails on AUD-110 at its first use by a
  writer behind the log, and with AUD-110 alone corrected fails on
  AUD-109: `secret grant 's2' expired after seq 6, and was used`.

Of the 9 cases, 6 fail on 6fe307d's code: the three uses at the edge,
both of AUD-110's, and the search. The three controls pass there. On
this pass's code all 9 pass. The 26 test files that touch the three
changed modules passed on it, the rules file and the searches among
them.

**Mutations.** Added SR66 to SR69 to `second_reader_rules`, each writer
judging a use at the head again and the secret store ignoring the
position it is given, and S37 to `agent_secrets`, `resolve()` deciding
from the view it loaded. Four entries anchored on lines this pass moved
are re-anchored, their mutations unchanged: S14, S15 and S26 in
`agent_secrets`, on the secret store's authorization, and TC34 in
`t2_closure`, on the read path's decision under the lock. TC34's anchor
ends mid-line, and its first re-anchoring, ending at the line's end,
matched nothing; it is what it was. Rewriting the two specs re-indented
them whole at first; each keeps its own indent now. Every anchor in all
149 specs matches its source exactly once on this pass's tree.

**Mutation runs.** On this pass's code:

- `second_reader_rules`, run whole: 69 of 69 killed, in 1,469 seconds,
  each of SR66 to SR69 by a test written for it.
- `agent_secrets`, whose suite holds AUD-110's tests, run whole: 37 of
  37 killed, in 87 seconds, S37 by a test written for it, and the
  re-anchored S14, S15 and S26 by the store's own tests of expiry,
  revocation and a grant reaching back.
- every entry on `agent_substrate/readpath.py`,
  `agent_substrate/netauth.py` and `agent_substrate/secrets.py` in the
  11 other specs that hold one: 127 entries in 13 parts, all killed by a
  named test, the re-anchored TC34 by the read path's test of a grant
  revoked while it reads.

In all, 233 entries ran on the final code and all were killed. After
every run the sources were restored byte-identical, verified by
re-hashing, and no lane's tree was left changed. Each lane ran on a tree
built from the pass's scripts alone, the code, the tests and the specs,
verified by its tree hash before every part.

**Read.** At 6fe307d, of `agent_substrate/secrets.py`, the store in full
for its search: `load`, `apply`, `issue`, `revoke`, `resolve`,
`_authorize` and `_reveal`. Of `agent_substrate/netauth.py`, `record`,
`_refresh` and the position `_decide` asks at. Of
`agent_substrate/readpath.py`, `_record_read` and `_grants`. Of
`agent_substrate/capability.py`, `in_force`. Of
`agent_substrate/events.py`, `_append_decided` and `_fold_new`, for what
`head_seq` is. Of `agent_substrate/reconstruct.py`,
`_sub_secret_access`, `_sub_egress_use`, the file.read check and
`_sub_grant_live`. Each of this pass's changes was written and reviewed
as a diff.

**Observations, not changed.**

- The capability ledger's `lifetime_seqs=4` is in force at its own
  position and the three after it. A use is judged where its record
  lands, so such a grant covers uses recorded at the three positions
  after it.
- A secret store with no log has no record to land and keeps its own
  position, which `set_position` sets.
- The egress search issued no grant with an end, which is why it did not
  reach AUD-109.

**What is not established.**

- A writer that decides a recorded use is held to the record's position
  by its own code; a fourth would need the same. The second reader
  judges a use at its record's position in three places, and these three
  writers are the writers of those records.
- The research ledger and the inference gateway's ledger are not held to
  a load of their history from several writers.
- No mutation spec runs the searches, as before. Each new entry is
  killed by a regression test.
- Which histories a search draws moves with its source; the counts above
  are for this source.

### Stage 5, twenty-ninth pass: the mutation shards weighed again (D-2026-198)

At 3b5de26 the shards took 70 to 122 minutes against a plan of 70 or 71,
the longest within 28 minutes of its limit of 150; at 6fe307d they had
taken 57 to 116. This pass measures every spec's time again, from the
push run at 3b5de26, and plans the shards from those times. It changes
no spec, no test and no line of the harness.

**Hosted CI at 3b5de26.** Read at 09:23 UTC: all 44 check runs completed
and passed, in eight workflow runs, both mutation-matrices aggregates
among them. The push runs are 46830620694, 46830620613, 46830620704,
46830620766 and 46830620777, and the pull request's are 46830630117,
46830630049 and 46830630065. Gate I is met at 3b5de26. The shards took
70 to 122 minutes from the start of their job to its end, against a plan
of 70 or 71 minutes of specs. Shard 4, which holds
`second_reader_rules`, took 122 minutes in the push run and 119 in the
pull request's, inside the job's 150; `second_reader_rules` itself took
1,972 seconds in the push run. Two of the pull request's shards waited
31 and 42 minutes for a runner before they began, and two waited 7.

**Measured.** Each of the 149 specs' times in push run 46830620694, read
from its shard's log as D-2026-197 read them: from the last line of the
previous spec's report to the last line of its own (scratchpad
`measure_weights_ab.py`). A shard's first spec is measured from the
start of the step that runs the shard, not from its header: there the
first spec of shard 8 had its header stamped 105 seconds late, with its
report, and read from its header it took no time at all. Every spec was
killed in full there, and the times measured sum to each shard's own
within a minute. The largest drifts: `second_reader_rules` from 213 to
1,972 seconds, `repository_content` from 2,721 to 3,729,
`verify_assurance` from 3,574 to 4,209 and `mutation_harness` from 2,482
to 3,225. Spec times move between runs on the same code: against the
push run at 6fe307d, measured the same way, the total rose 5 percent,
and `repository_content` took 3,729 seconds where it had taken 2,008.

**The repair.** `tools/mutation_shards.py` holds the measured seconds as
its weights, and its comment cites the run and how far runs move. No
spec has gained a mutation since the run. The plan puts every shard at
89 minutes. The workflow's matrix is the one `--emit` generates, and
`--check` and the workflow contract hold it there.
`tests/test_mutation_shards.py` passes unchanged, and the planner's
mutation spec kills 12 of 12. D-2026-198 records it in the defect
ledger.

**What is not established.** This commit's own runs will show what each
shard takes. A plan of 89 minutes is the run it was measured on, divided
evenly; a spec can take 86 percent longer in another run, as
`repository_content` did.

### Stage 5, thirtieth pass: the research ledger held to a full load (Wave B, part 9; AUD-111 to AUD-113)

Wave B of the campaign is memory and replay. The twenty-eighth pass held
the secret store to a load of its history from several writers, and the
twenty-ninth weighed the mutation shards again. This pass holds the
research ledger. The ledger records objectives, hypotheses and
observations, and decides each hypothesis on the observations it names.

Reading how its fold takes the authority records a result's standing
comes from, beside the authority store's own fold, found AUD-111. The
second reader's subsystem replay shares it. Reading `observe()` found
AUD-112. The ledger's search, written after:

- fails at 3b5de26 on AUD-112;
- with AUD-112 alone corrected, fails on AUD-111;
- with both corrected, fails on AUD-113.

All three are fixed.

**Hosted CI at 03615b3.** Read at 17:27 UTC: all 44 check runs completed
and passed, in eight workflow runs, both mutation-matrices aggregates
among them. The push runs are 46911977243, 46911977300, 46911977460,
46911977560 and 46911977574, and the pull request's are 46911994463,
46911994928 and 46911995525. Gate I is met at 03615b3. The twenty-ninth
pass's weights planned every shard at 89 minutes. The shards took 72 to
107 minutes in the push run, and 68 to 102 in the pull request's, from
the start of their job to its end. At 3b5de26 they had taken 70 to 122.
The longest, shard 8 in the push run, ended 43 minutes inside the job's
150. Two of the pull request's shards waited 32 and 43 minutes for a
runner before they began, one waited 7, and the other five 2.

**The search.** `tests/test_agent_writers.py` gains a tenth search,
`_Research`, on the same harness. Every history starts from one
objective, asked by its owner, three proposals the ingress received, and
one hypothesis recorded from them. Three writers then:

- record hypotheses, some resting on others;
- make results VERIFIED through the authority store, by a reviewer, on a
  report stating its agreement or on one stating nothing, each report
  its own;
- withdraw results and VERIFY them again;
- read observations from them;
- compute verdicts, draw conclusions and set statuses by hand;
- carry lost currency;
- record freshness policies, by the owner and by another, one of them
  running until another subsystem's record;
- record the controller's steps.

Another subsystem's records fall between them. Every writer, and every
ledger loaded beside one, decides at the same clock. A history may close
with a result made VERIFIED past the store, in one of three ways the
store refuses, and an observation read from it. The ledger must then
refuse the history in the store's words, along either route, as the
store does. The subsystem replay must take no state from the forged move
and must note the observation.

Its names began as those of the authority store's search, `_r_history`
among them, and they shadowed that search's; they are `_o_` and `_O_`
now.

On the test's seeds the search makes 1,899 writes, 997 of them by a
writer behind the log, with 86 catch-ups, 89 reopens and 84 closing
forgeries. It writes:

- 325 results VERIFIED, 29 withdrawn and 3 VERIFIED again;
- 53 hypotheses and 98 observations;
- 31 verdicts, and 12 statuses set by hand;
- 12 propagations that moved something;
- 25 freshness policies, 19 steps and 79 records of another subsystem.

It refuses 1,013. Among them:

- 169 evaluations of an id that is no hypothesis;
- 99 observations of a record not yet made;
- 69 hypotheses resting on one no longer current;
- 67 conclusions on no decided hypothesis;
- 21 verdicts asserted on observations not all current;
- 17 freshness policies set by another than the owner;
- 89 steps out of order.

Two fixed histories run first. One covers both of AUD-112's cases, a
verdict, a conclusion refused and lost currency, closing with each
forgery. The other is a policy that runs until another subsystem's
record. An observation lapses when that record is written, the verdict
is renewed by a re-observation, a conclusion is drawn, and the result is
withdrawn.

**AUD-111 (P1), fixed.** The ledger reads an observation only from a
VERIFIED or PROMOTED record, and decides a hypothesis only on
observations. Its fold took a record's state from each `record.create`
and `record.transition` as the log wrote them: the state a transition
named, the evidence it cited, and the dependencies its create named.
None of the rules the authority store holds a transition to was asked:
the edge, the source state, separation of duties, the evidence the edge
requires, and the role. So a `record.transition` appended past the
store, which the store's own load refuses and the record replay reports,
made a result VERIFIED in the ledger.

At 3b5de26 (scratchpad `repro_ac1.py`, `forms_ac.py`), a record was
created by `mallory`, naming no proposer, and moved to VERIFIED by the
same. The ledger wrote an observation from it, and its reload took the
history. `AuthorityStore.load` refused it at the create: `a
record.create record this reducer cannot read (KeyError: 'proposer')`.
`reconstruct()` reported the create and the transition, and
`reconstruct_subsystems` reported nothing. It went the same way for a
result moved to VERIFIED:

- past review;
- by its own proposer;
- on no report;
- out of STALE;
- out of a state it had left.

Each observation was written, and the store refused each history. On
the one VERIFIED by its own proposer (`repro_ac2.py`), a hypothesis was
decided SUPPORTED and its objective CONCLUDED, and the subsystem replay
reported nothing. The module says a hypothesis SUPPORTED here is
supported by a VERIFIED result.

The ledger also took a record's dependencies from its create alone. A
dependency recorded later by `record.depend` was missing from the
scientific context of an observation read from the record. That context
names what the observation's standing rests on.

It is rated P1, for the claim it falsified. It needs a writer that
appends past the store, and the store's own load refuses such a
history, so any process that loads the store on the same log fails
loudly.

**The correction.** The ledger now folds every event through an
`AuthorityStore`'s own reducer on the same log, with the ledger's
evidence store; the history's role registry is enforced as the store
enforces it. A refusal there is the ledger's `ResearchError`, in the
store's words. A record's state, evidence and dependencies are those of
the store's record. A dependency recorded later adds no move to the
record's transitions. An action no module writes is refused first, in
the ledger's own words, as before.

**The second reader.** The subsystem replay folded record events as the
log wrote them too. It now takes a record's state only from the record
events `reconstruct()` takes. That replay runs only when the history
holds a record event, over the records the subsystem replay verified, as
the decision proof's prefix readers do. It runs under the same registry,
and with the authenticator given or, failing that, the log's own: the
subsystem replay reads a history with the log's read primitive, and
`reconstruct()` given no authenticator folds nothing of a GOVERNED
history. The subsystem replay notes nothing at a refused record event,
which the record replay reports. It notes an observation read from a
record that replay does not hold VERIFIED or PROMOTED, naming the state
the replay gives it.

Two earlier forms failed, and both failures are recorded here:

- The first, without the log's authenticator, failed
  `test_every_reader_agrees_under_the_roots`, which asks for the
  subsystem replay under its roles alone.
- The second handed `reconstruct()` the log, so the record replay read
  the file a second time. The mutation run found it:
  `agent_snapshot_coherence`'s baseline was red. Its test appends a
  record whose chain link does not hold just after the first read, and
  the record replay met that record (D-2026-70's class).

**The fixtures.** Every fixture in the research tests that made a
VERIFIED result appended a `record.create` naming only the bundle, and a
`record.transition` naming only the destination. The store refuses
both, so no test ran the ledger on a record the store had written. Each
now makes its record through the store: created by its proposer,
reviewed and VERIFIED by someone else on a report, and made STALE by the
system on a cause. That covers:

- `World.verified` and `World.stale` in `tests/test_research_ledger.py`,
  whose `World` `tests/test_freshness.py` extends;
- `_verified` and `_loses_standing` in `tests/test_simulation_research.py`;
- `verified` in `tests/test_resolution_bound.py`.

Their assertions are unchanged. On 3b5de26's code, the three files pass
with the new fixtures, as `tests/test_research_ledger.py`'s existing
tests do. The tools that build research worlds already made their
records through the store.

**AUD-112 (P3), fixed.** An observation's values are the bundle's,
bounded by the agreement the record's verification report states
(AUD-025). `observe()` computed them before the writer lock, from the
record as the ledger last loaded it. Under the lock, with the history
folded, the reducer computes them again and refuses an observation whose
values differ. So a ledger loaded before the record was VERIFIED, or
VERIFIED again, on a report stating its agreement gave the producer's
own values. Its observation was refused, `reports values or a time its
bundle does not hold`, where a ledger just loaded wrote it.

At 3b5de26 (`repro_ac3.py`), the bundle stated 350.0 K and 0.5 K, and
the report stated the check's 352.0 K and 1.0 K. The ledger loaded after
wrote the observation with a resolution of 3.0 K. Nothing wrong was ever
written: the check under the lock refused it. `observe()` now builds the
body inside its decision, under the lock, from the record as the folded
history holds it.

**AUD-113 (P3), fixed.** `evaluate_hypothesis()` read its id from the
ledger's records raw. One not recorded raised `KeyError: 'h1'`, and an
objective's or an observation's id raised `KeyError: 'prediction'`; both
are out of every caller's `except ResearchError`. `get()` refuses an id
it does not hold with the ledger's own error. It is refused as `no
hypothesis 'h1'` now, and nothing is written, as before. The research
loop evaluates only its objective's recorded hypotheses.

**Tests.** In `tests/test_research_ledger.py`:

- For each of the six forgeries above, the ledger refuses the
  observation in the store's words and writes nothing. It refuses the
  history on reload, and so does the store.
- For each of the six, with an observation appended past the ledger, the
  record replay reports the record. The subsystem replay notes the
  observation, naming the state the record replay gives the record.
- An observation's scientific context names a dependency recorded after
  the record's create, and the dependency adds no transition.
- A ledger behind the log observes a record VERIFIED since, and one
  VERIFIED again since, on a report stating its agreement, as a ledger
  just loaded does (AUD-112).
- An id not recorded, an objective's and an observation's are each
  refused by `evaluate_hypothesis()` (AUD-113).

On 3b5de26's code, run with this pass's tests, all 18 cases fail, and
the file's 59 other cases pass. The search fails there too. All pass on
this pass's code.

One existing test's assertion changes, and this is why. In
`tests/test_agent_readers_never_raise.py`, the control takes the
never-raise guard away and requires the sweeps to find every reader
raising. It also required `AttributeError` among the kinds they find. At
3b5de26 every `AttributeError` the sweeps found, 2,435 of them, came from
the subsystem replay folding a `record.create` the record replay refuses:
a string where evidence was read with `.get`. AUD-111 removes that fold
(scratchpad `kinds_ac.py`). On this pass's code each reader still raises
without the guard: `reconstruct` 20 times, `reconstruct_subsystems` 97
and `reconstruct_tasks` 30, as `TypeError` and `ValueError`. The control
now asks for those two kinds, with the reason in a comment. Its
requirement that every reader raises is unchanged.

**Mutations.** Four entries anchored on lines this pass moved are
re-anchored, their mutations unchanged:

- FR29 in `freshness`, the event seen before it is judged.
- GF10 in `research_science`, who verified the record.
- OB1 in `research_science`, the producer's word observed.
- UA9 in `unknown_actions`, the research ledger reading past an action
  no module writes. Its fault is now to return before the store's
  reducer sees the event. Silencing the ledger's own refusal alone would
  leave the store to refuse the event, in its own words.

Added to `research`:

- RS29: a record event the store refuses is passed over.
- RS30: the store's refusal escapes as a `StoreError`.
- RS31: a dependency recorded later is not read.
- RS32: a dependency is read as a move.
- RS33: a record's dependencies are its create's.
- RS34: an observation's values are read before the lock.
- RS35: an id no hypothesis holds is looked up raw.
- RS36: any record is evaluated as a hypothesis.
- RR11: the subsystem replay holds a record the record replay never
  created.
- RR12: the subsystem replay takes a move the record replay refuses.

Added to `governed_run`: GR6 and GR7, which read the records taken
without the log's authenticator or without the registry. Added to
`agent_snapshot_coherence`: V_second_reader_records_taken_read_the_log_again,
the record replay reading the file a second time. Every anchor in all
149 specs matches its source exactly once on this pass's tree.

**Mutation runs.** On this pass's code:

- `research`, run whole: 56 of 56 killed, in 594 seconds, each of RS29
  to RS36, RR11 and RR12 by a test written for it.
- `freshness`, `simulation` and `resolution_bound`, whose suites hold
  the fixtures this pass rewrote, run whole: 41 of 41, 15 of 15 and 5 of
  5 killed. The re-anchored FR29 was killed by the freshness test of a
  record judged against the history before it.
- `governed_run`, run whole: 7 of 7 killed, GR6 and GR7 by
  `test_every_reader_agrees_under_the_roots`.
- Every entry on `agent_substrate/research.py` and
  `agent_substrate/reconstruct.py` in the 40 other specs that hold one:
  525 entries in 52 parts, all killed by a named test. GF10 and OB1 were
  killed by the scientific context's test, UA9 by the research ledger's
  case of the unknown-action test, and
  V_second_reader_records_taken_read_the_log_again by the second
  reader's case of the snapshot test.

In all, 649 entries ran on the final code, and all were killed. After
every run the sources were restored byte-identical, verified by
re-hashing, and no lane's tree was left changed. Each lane ran on a tree
built from the pass's scripts alone (the code, the tests and the specs),
verified by its tree hash before every part.

A first run, on the form whose record replay read the file a second
time, found `agent_snapshot_coherence`'s baseline red, as above. It
killed all 645 entries it reached there. Every entry was run again on
the final code.

**Read.** At 3b5de26, of `agent_substrate/research.py`:

- the fold: `load`, `apply`, `_dispatch`;
- every write: `register`, `hypothesize`, `observe`, `set_status`,
  `record_freshness`, `record_step`, `evaluate_hypothesis` and
  `propagate`;
- what decides and reads them: `_apply_observation`, `_apply_status`,
  `_status_problem`, `_lost_currency`, `_standing`, `_usable`,
  `_renewal`, `_report_of`, `observed_values`, `get` and
  `scientific_context`;
- the module's claims.

Of `agent_substrate/store.py`:

- `__init__`, `_apply`, `_fold_one` for every record action and for
  another subsystem's;
- `_admit`, `load`, `create`, `transition`, `add_dependency`;
- why its replay resolves no evidence.

Of `agent_substrate/reconstruct.py`:

- `reconstruct_subsystems`;
- `reconstruct()`'s creates, its transitions and its authentication;
- `_attested`, `_never_raising`, `_sci_admission`;
- `_sub_research`'s folds of an objective, an observation and a step,
  and `_sub_research_status` from its conclusions on.

And elsewhere:

- of `agent_substrate/freshness.py`, `standing`;
- `roles.enforced`;
- `actions.unknown_refusal` and `require_known`;
- `events.projection_fold` and `_fold_new`, and how a verified read
  treats a torn final line;
- of `tests/test_agent_snapshot_coherence.py`, its account, its window
  and its test of the second reader;
- `tests/test_agent_readers_never_raise.py`'s sweeps and control;
- the research loop's evaluation;
- the record fixtures of the tools that build research worlds.

Each of this pass's changes was written and reviewed as a diff.

**Observations, not changed.**

- The store's replay resolves no evidence. Evidence may have been
  archived since a transition was made, and the store's comment declines
  to make that a retroactive refusal. So a verification citing a report
  no store holds loads there. The ledger then raises `UnknownEvidence`
  reading the report, as `_report_of` says it does, as it does for a
  bundle.
- With no role registry, as in production until one is provisioned, any
  actor other than the proposer may verify a record on a report it cites.
  The store, the ledger and the second reader all take it (AUD-011).
- `evaluate_hypothesis()` folds the log before it decides, and
  `propagate()` before each move, so neither has AUD-112's form. A move
  either decides is decided again under the lock.
- The store and the record replay read a create's evidence with `dict()`,
  so evidence appended as a list of pairs loads there. The subsystem
  replay reads it with `.get` and sets that event aside, with a note.
  This was so before this pass, it errs toward reporting, and only an
  append past the store can write such a record.
- Once, while the files touching this pass's readers ran in four
  parallel groups, a process in
  `test_four_resubmissions_of_one_stranded_proposal_take_it_up_once` was
  refused with `ChainBroken`. It had read another process's half-written
  final line, which a verified read refuses as a crash's signature
  (D-2026-50). That test's path calls nothing this pass changed. It
  passed 18 of 18 times on this pass's tree and 18 of 18 at the base,
  each run under the same load. Whether a verified read made during
  another process's append can refuse a live history is not established
  here.

**What is not established.**

- The inference gateway's ledger is not held to a load of its history
  from several writers.
- Whether an observation needs a `scientific_result` ADMITTED under its
  policy is the owner's to decide (section 7 of the report). Until then
  a record of any kind, VERIFIED or PROMOTED under the store's rules,
  grounds one. A `scientific_result` does too, although the ledger's view
  of the store, given no governed origin view, reads its admission as
  UNVERIFIABLE.
- No mutation spec runs the searches, as before. Each new entry is
  killed by a regression test.
- Which histories a search draws moves with its source; the counts above
  are for this source.

### Stage 5, thirty-first pass: the inference gateway held to a full load (Wave B, part 10; AUD-114, AUD-115, D-2026-199 and D-2026-200)

Wave B of the campaign is memory and replay. The thirtieth pass held the
research ledger to a load of its history from several writers. This pass
holds the inference gateway. The gateway grants spending on the root's
budgets, and reserves, dispatches and settles model calls, each decided
against the history it appends onto.

Reading the second reader's inference reducers beside the gateway's
parse found AUD-114, and reading the gateway's reads found AUD-115. The
gateway's search was written after. At d1786f7 it fails only at its
closing step, on AUD-114. Both are fixed. Hosted CI at d1786f7 found
two of the mutation runs past the harness's bound, and both are repaired
here too (D-2026-199, D-2026-200).

**Hosted CI at d1786f7.** Read at 03:55 UTC on 3 December: all 44 check
runs completed; 39 passed, and five, all in the mutation matrices,
failed:

- The push run's shard 2 (run 46965858615, job 143766475341). The
  harness's run of `repository_content`'s suites, made before any
  mutation, was stopped at its 300-second bound (D-2026-199). The pull
  request's shard 2 (run 46965877412, job 143766539883) passed, on a
  runner where the shard's specs took about a quarter less time, and
  `repository_content` took 2,025 seconds there.
- Shard 8 in both runs (jobs 143766475208 and 143766540800). There
  `simulation`'s SM7 and SM8 were stopped by the same bound, 300 seconds
  each, which the harness does not count as a kill (D-2026-200).
- Each run's aggregate of its shards, which fails when one does.

Every other spec in those shards was killed in full. Gate I is not met
at d1786f7.

**D-2026-199, the content audit's tests.** The suites that crossed the
bound are the content audit's. `tests/test_repo_content_audit.py` copies
the tracked tree for each of 15 retired files it puts back, and for four
tests more, and audits each copy, twice for each of the 15. At d1786f7,
while four mutation runs held the machine, those cases took 268 of the
three suites' 286 seconds, and one audit of the tree took 7.8. Most of
an audit is walking every module's syntax for its imports and scanning
every file for the retired vocabulary, and both grow with the tree. What
a text imports, and which of the vocabulary it shows, are functions of
the text alone, so the audit now reads each distinct text once per
process. On a copy of the tree, clean, with each of the 18 files the
tests put back in turn and with an allowance nothing uses, it returned
the same document as before all 20 times. The three suites took 26
seconds under the same load. The defect ledger has the measurements.

**D-2026-200, the research simulation's fixed paths.** The thirtieth
pass rewrote two of the research simulation's methods (AUD-111), and its
derandomized search takes its seed from the machine's source, so the
search tries other programs now. The harness stops a mutation's run at
its first failure. SM7's fixed path was defined after the search and SM8
had none, so both were left to the search. At d1786f7, under CPython
3.12.13, timed while four other runs held the machine, the search killed
SM7 after 340 seconds and SM8 after 359; under 3.12.3 SM7's path and the
search killed them inside the bound. Every fixed path is now defined
before the search, and SM8 has one of its own: a result of 399.8 K at a
resolution of 0.5 K, whose interval straddles the threshold, is
evaluated INCONCLUSIVE. Each of the two is now killed by its path, in 37
to 41 seconds under either interpreter. `simulation` whole, on this
pass's code: 15 of 15 killed under each interpreter, by the same tests
under each, in 1,177 seconds under 3.12.3 and 1,160 under 3.12.13, and
every source restored. Run first, D-2026-169's paths kill SM10 and SM11
as well. The defect ledger has the measurements.

**The search.** `tests/test_agent_writers.py` gains an eleventh search,
`_Inference`, on the same harness. Its three writers are three processes
of one gateway, under its one actor. Every history starts from a root,
version 1 of the inference policy, three contexts recorded, two built
under that version and one under version 2, and three budgets granted:

- b1, roomy;
- b2, tight: four calls, two requests' output tokens and three calls a
  minute, for two callers;
- b3, one call a minute.

Each idempotency key names one question, as the step that holds it asks
it. Now and then a question departs from its key's in one field: another
budget, caller, context or size, or a model no budget covers. The
writers then:

- grant budgets, by the root and by another, on the terms first granted
  and on others;
- withdraw them, by their issuer and by another;
- reserve questions, under keys another question holds and not;
- dispatch attempts, and settle them at every outcome, inside the lease
  and past it;
- ask whole questions of a scripted provider that answers, fails, fails
  first, times out, answers what no parser reads, or states no usage;
- recover attempts whose leases ran out.

Another subsystem's records fall between them: version 2 of the policy,
which runs out 100 seconds into a history, version 3 after it, and
contexts recorded under each. The clock moves by 1 to 61 seconds, across
a dispatch's last moment, a lease's and the rate window's. It starts
past every wall time another subsystem's record carries, which are the
host's, so a lease, the window and an expiry are judged on the search's
own time on every machine. A whole question records how long its
provider took. That is the host's time, and the one field two gateways
deciding alike write apart, so the test pins it at one millisecond.

A history may close with one of eleven records the gateway's parse
refuses, appended past it: five budgets, five requests, and an OK answer
naming its response by no digest. The gateway must refuse the history on
load and along either route of a catch-up, and the second reader must
note the record.

On the test's seeds the search makes 2,114 writes, 1,018 of them by a
writer behind the log, with 117 catch-ups, 46 reopens and 83 closing
forgeries. It refuses 412:

- 148 reservations the budget refuses, each recorded as refused: 67 for
  a context whose policy is no longer in force, 31 for one never
  recorded, 12 by a caller the budget does not name, 11 on a budget
  never granted, 7 over the per-request bound, 6 for a model it does not
  cover, 6 over its totals, 5 over its rate window and 3 on a withdrawn
  budget;
- 20 questions asked by the gateway for itself, and 26 whole questions
  on a budget it does not hold;
- 20 questions whose attempt is open, and 12 under a key another
  question holds;
- 97 grants, by another than the root or on other terms;
- 49 withdrawals, by another than the issuer, of a budget never granted,
  or of one already withdrawn;
- 19 dispatches, twice or after a result (10) or past the lease's last
  moment (9);
- 21 settlements, 20 that the dispatch record contradicts and one inside
  the lease.

Its logs, the closing forgeries' own records among them, hold 204
granted reservations, 31 of them a second or later attempt, a recorded
refusal of each of the ten codes the budget gives, and 117 dispatches.
The settlements are 42 OK, one of them over its reservation; 23
PROVIDER_ERROR, 16 SCHEMA_REFUSED, 20 TIMEOUT and 11 CANCELLED; 11
NOT_SENT, all by recovery; and 8 LOST, one by recovery.

Four fixed histories run first, each traced step by step against what
its docstring says (scratchpad `trace_ad.py`):

- A question is asked again by a writer behind the one that asked it
  while its attempt is open. It is dispatched at its lease's last moment
  and answered, and a second question under its key is refused. A third
  is not dispatched by its lease's last moment and is settled NOT_SENT
  by recovery; the settlement its own writer then tries is not written.
  It is asked again, dispatched and settled LOST by recovery, and asked
  a third time and answered over its reservation. Asked again, it is
  answered already.
- A budget granted by another than the root, and one granted again on
  other terms, are refused. The tight budget's rate window fills and
  passes, and its output tokens and calls run out. It is withdrawn by
  another and by its issuer, and asked of after.
- A context is superseded by a later version of the policy. The context
  built for that version is granted until the version runs out, and the
  one after it then.
- Whole questions go to a provider that fails first and answers, that is
  asked again, that fails with one attempt allowed, that answers what no
  parser reads, that times out until the budget refuses the next
  attempt, and that states no usage.

Each of the eleven closing records then closes the first six steps of
one of them.

**AUD-114 (P3), fixed.** The gateway reads a budget by
`Budget.from_body`. That means exactly a budget's fields and bounds,
each bound an int at or above its least, never a bool; models and
callers non-empty lists of names, without repeats and in the order the
gateway writes them; prices for exactly its models, in ints; and an id
and a provider that are names. It reads a reservation's request by
`InferenceRequest.from_body`: a proposal's response asked for, the
prompt and the context named by digests, a purpose of 1 to 200
characters, a budget, caller, model and key that are names, and counts
of at least one. An OK answer names its response by a digest. A record
failing any of these refuses every load of its history. The second
reader asked a budget its schema, digest and issuer, a request its
field set and schema, and an OK answer for a string.

At d1786f7 (scratchpad `repro_ad1.py`), eleven records were appended
past the gateway, each refused there on load and passed by the second
reader without a word:

- budgets granted by the root under their own digests: max_calls 0,
  models out of order, a caller twice, a provider `no name!`, and a
  per-request bound `extra`;
- granted reservations whose request asks for `free-text/1`, names its
  prompt by `'p' * 64`, states no purpose, a key `not a name!`, or
  max_output_tokens 0;
- an OK answer whose response is `not-a-digest`.

The search found each again at its closing step. There the gateway also
refused the history along either route of a catch-up.

The second reader now restates both parses (`_inf_budget_unreadable`,
`_inf_request_unreadable`) and the gateway's name rule (`_inf_name`),
with string scans, since the reader imports no `re`. It asks a budget's
parse after its schema. It asks a request's after its field set and
schema, before anything else, whether the reservation was granted or
refused, as the gateway refuses it first for that. An OK answer's
response must be a digest.

**AUD-115 (P3), fixed.** Five of the gateway's reads fold what other
writers appended first, and so raise a refusal a fold remembered
(D-2026-156): `context_recorded`, `request_for`, `attempts_under`,
`outcome` and `binding_problems`. `budget_usage()` and `attempts()` read
the projection as it was, and `budget_usage()` indexed its budgets raw.

At d1786f7 (`repro_ad2.py`):

- `budget_usage('b9')` raised `KeyError: 'b9'`, out of every caller's
  `except InferenceError`.
- A gateway loaded before another one asked a question answered
  `budget_usage('b1')` with no calls and `attempts()` with nothing,
  while its `attempts_under()` counted the question.
- After its fold refused a withdrawal by another than the budget's
  issuer, both still answered, where `outcome()` raised the refusal.

Both now fold first, and `budget_usage()` refuses a budget the log never
granted as `no budget 'b9'`. Each caller in the repository reads what
that gateway itself wrote, a gateway just loaded, or one folded first,
as the simulation's invariant does, so each reads the same answer now.

**Tests.** In `tests/test_inference_second_reader.py`, three tests in 46
cases (AUD-114):

- 16 budgets the gateway's parse refuses, each granted by the root under
  its own digest;
- 13 requests it refuses, each in a reservation recorded as refused and
  in one recorded as granted at the request's worst case;
- four OK answers naming their response by no digest: none, upper case,
  too short, and prefixed.

In each, the gateway refuses the history in its own words. The second
reader notes the record as one the gateway cannot read, and holds no
budget, no attempt, no key and no settlement of it.

In `tests/test_inference_gateway.py`, three tests (AUD-115): a budget
never granted refused in the gateway's words; a gateway behind the log
answering what it holds and what was asked; and both reads raising
after a refused fold.

On d1786f7's code, all 49 cases fail and the files' other cases pass;
the gateway's search fails there too. All pass on this pass's code. Of
the 46 cases of AUD-114, 40 were held there without a word
(`prefix_ad.py`). The other six, granted reservations whose request
names its context by no digest, a caller, model or budget that is no
name, a prompt size `true`, or no attempts, were reported under a grant
rule. Each is now reported for its parse first.

**Mutations.** Added to `inference_gateway`:

- RI7 to RI30 (AUD-114): the second reader holding a budget, or a
  request, the gateway cannot read; taking any string for a response;
  and, rule by rule, a bound below its least or a bool, bounds not
  exactly the budget's, a caller twice, models out of order, no callers,
  a caller, budget id or provider that is no name, prices for other
  models or not ints, a field a budget does not have, a request for
  another response, a prompt named by any string, no purpose or one too
  long, a key that is no name, counts of none or in bools, and a name
  that starts with any of its characters, holds any character or runs
  to any length.
- IG31 to IG33 (AUD-115): `budget_usage()` and `attempts()` answered
  from the gateway's position, and an unknown budget raising `KeyError`.

Every anchor in all 149 specs matches its source exactly once on this
pass's tree.

**Mutation runs.** On this pass's code:

- `inference_gateway`, run whole: 93 of 93 killed, in 1,078 seconds,
  each of RI7 to RI30 and IG31 to IG33 by a test written for it.
- Every entry on `agent_substrate/reconstruct.py` and
  `agent_substrate/inference.py` in the 40 other specs that hold one:
  509 entries in 52 parts, all killed by a named test.
- `repository_content`, run whole with D-2026-199's change: 16 of 16
  killed, in 544 seconds.
- `simulation`, run whole with D-2026-200's change: 15 of 15 killed
  under CPython 3.12.3 and 15 of 15 under 3.12.13, by the same
  tests under each, in 1,177 and 1,160 seconds; SM7 and SM8 by
  their fixed paths.

In all, 618 entries ran in the lanes and in `repository_content`, and
all were killed, and `simulation`'s 15 ran again under each interpreter.
After every run the sources were restored byte-identical, verified by
re-hashing, and no lane's tree was left changed. The lanes ran on a tree
built from the pass's scripts alone (the code, the tests and the specs),
verified by its tree hash before every part. That tree differs from this
commit's code by D-2026-199's change to the content audit, by
D-2026-200's to the research simulation's tests, and by one blank line
in `tests/test_inference_gateway.py`. Of the parts run there, only
`neural_authority`'s suites read the content audit, and only through
functions D-2026-199 leaves unchanged. `simulation`'s part, its entries
on `inference.py`, ran there with the research simulation's tests as
they were before D-2026-200, and `simulation` was then run whole again
on this pass's code.

**Read.** At d1786f7, of `agent_substrate/inference.py`:

- the parse: `Budget`, `InferenceRequest` and their `from_body`,
  `_count`, `_name`, `_exact`, `_usage`, `_claimed`, `settlement`,
  `cost_micro` and `input_bound`;
- the fold: `load`, `apply`, `_apply_context`, `_apply_budget`,
  `_apply_reserve`, `_held`, `_apply_dispatch`, `_apply_result`,
  `grant_problem`, `_next_attempt` and `_policy_problem`;
- every write: `publish_budget`, `withdraw_budget`, `_reserve`,
  `_dispatch`, `_settle`, `infer`, `_call`, `_classify` and `recover`;
- every read, and of `binding_problems` only that it folds first.

Of `agent_substrate/reconstruct.py`: the gateway's second reading, from
its constants to `_sub_inference_result`, `_sub_context`, the root's
rule, `_is_digest` and `_never_raising`. And elsewhere:

- `events`' `DecidedWriter`, `projection_load`, `projection_fold`,
  `check_projection`, `require_extends`, `judged_at` and how an append
  stamps its wall time;
- `PolicyStore.at_head` and `in_force_at`, and
  `PolicyDocument.expired_at`;
- `ContextBuilder`'s arguments and `record_context`;
- of `tests/test_inference_gateway.py`, its world, its B1 tests and its
  replay helpers;
- of `tests/test_inference_second_reader.py`, everything but its three
  /2 receipt tests;
- of `tests/test_formal_conformance.py`,
  `tests/test_simulation_gateway.py` and
  `tests/test_gate_b_acceptance.py`, where they read `budget_usage()`
  and `attempts()`;
- for D-2026-199: of `tools/repo_content_audit.py`, its account, its
  retired roots and protocol identifiers, `allowance`,
  `retired_from_inventory`, `_strip_protocol`, `_imports`, `audit` and
  `render`; `tests/test_repo_content_audit.py` in full;
  `repository_content`'s entries; and `tools/mutation_matrix.py`'s suite
  bound and `run_suite`;
- for D-2026-200: of `tests/test_simulation_research.py`, its account,
  constants and oracle, its machine's setup and the rules that verify,
  observe, evaluate and turn the evidence, its fixed paths and its
  search's settings; and `simulation`'s SM1, SM4, SM7 and SM8.

Each of this pass's changes was written and reviewed as a diff.

**Observations, not changed.**

- `root_issuer()` answers without folding, as the capability ledger's
  does. The root is set once, by the first record that names its own
  actor.
- A settlement's `settled_by` is recorded and read by neither reader.
  Only `recover()` writes LOST or NOT_SENT, but a gateway's own
  settlement past the lease takes either, and both readers take it; the
  search wrote seven LOST so.
- A whole question the budget refuses at a retry raises
  `InferenceRefused` after the attempts before it are written. The
  search compares what such a question writes, not its verdict.
- Replaying a reservation folds the policy store to the log's head and
  asks it about the position before the record, so a replay judges each
  reservation by the policy as it stood there.

**What is not established.**

- The role delegations (`roles.RoleDelegations`) and the governed task
  projection's decided writes are not held to a load of their history
  from several writers.
- No mutation spec runs the searches, as before. Each new entry is
  killed by a regression test.
- Which histories a search draws moves with its source; the counts above
  are for this source.

### Stage 5, thirty-second pass: a read made during another process's append (Wave B, part 11; AUD-116 and D-2026-201)

Wave B of the campaign is memory and replay. The thirtieth pass
recorded, and did not establish, a refusal its mutation lanes met once:
a process in
`test_four_resubmissions_of_one_stranded_proposal_take_it_up_once` was
refused with `ChainBroken` after reading another process's half-written
final line. This pass establishes it. A verified read that overlaps
another process's append refuses a log that is only being written to,
and a projection that meets one keeps refusing until it is loaded again
(AUD-116). It is repaired here. Grading it on the register's scale found
the register's own count stale (D-2026-201).

Hosted CI at 7b06655, read at 07:29 UTC on 3 December: all 44 check runs
completed and passed, so Gate I is met at 7b06655. Both of the
thirty-first pass's repairs held there. Shard 2 holds
`repository_content`, whose suites crossed the harness's bound at
d1786f7 (D-2026-199); it passed in 35 minutes in the push run and 27 in
the pull request's. Shard 8 holds `simulation`, whose SM7 and SM8 were
stopped by the bound in both runs at d1786f7 (D-2026-200); it passed in
77 and 102 minutes. The sixteen mutation shards took 27 to 102 minutes.

**AUD-116 (P2), fixed.** An append writes its record under the writer
lock. A read takes no lock, and a read that overlaps an append can see
the record's first bytes and not yet its last. Its snapshot then ends
in a partial line. From the bytes alone, that line is either a crash's
residue, which D-2026-50 keeps a refusal because the next append would
bury it, or an append in flight, the ordinary state of a log being
written to (D-2026-51). Every reader took its first snapshot as the
answer:

- `read_verified()` reported `ok=False`, with the torn tail its only
  problem, and the 35 calls of `raise_if_bad()` on such a report in
  `agent_substrate` and `tools` refused the log;
- `advance()`, the catch-up of every projection, raised
  `MalformedEvent`. The governed runner's `_head_seq()` asks it with no
  whole-log read to fall back on;
- a projection's catch-up fell back to the whole-log read, refused, and
  remembered the refusal (D-2026-156). It refused every read after,
  with the record long since whole, until it was loaded again.

D-2026-51 had repaired this composition for the checkpoint alone, which
acts on the verified prefix of a torn log.

Reproduced by holding another process's append between its two halves
under the writer lock (scratchpad `probe_ae1.py`, then the tests below).
At 7b06655, on a capability ledger's history:

- the whole-log read returned `ok=False`;
- `advance()` raised "the final record after the anchor has no newline";
- `CapabilityLedger.load()` raised `ChainBroken: line 5: partial final
  record (no newline)`, the thirtieth pass's message;
- a ledger loaded before raised it from `in_force(4)`, and again after
  the append had completed.

**The correction.** The writer lock tells the two apart. Every append
holds it from before its first byte until after its last, so a read made
under it sees no append in flight. When the only thing wrong with what
`read_verified()` or the anchored reader read is a partial final line,
the read is made again holding the lock shared, and that read is the
answer. It is either the record completed since, read and checked, or a
crash's residue, refused as before. One snapshot still decides
(D-2026-50). The anchored reader names the line a `TruncatedTail`, which
every caller still catches as a `MalformedEvent`. A read does not wait:

- in the thread that holds the writer lock, where no append is in flight
  and it would wait for itself. `exclusive()` now records which thread
  holds which lock, and forgets it before the lock is released;
- where there is no lock file, because every append makes one before its
  first byte. A read does not make one, since a log may be read where it
  cannot be written;
- on a platform without `fcntl`, where nothing appends;
- past the writer's own bound, `LOCK_TIMEOUT_S`. The read it waited to
  settle is then the answer, refused as before.

**Tests.** In `tests/test_agent_cross_process.py`, eight tests. Another
process takes the writer lock, writes half of the next record and holds
the rest, and the reader's first look releases it. Five fail at 7b06655
and pass here:

- the whole-log read during the append reads the record, checked, and
  keeps no lock after: the next append goes ahead;
- the anchored read during the append reads the record;
- a capability ledger loaded during the append loads;
- one loaded before answers `in_force()` during the append and after it;
- a writer holding the lock past the bound leaves the read refused, once
  the bound has passed.

In the first four, the other writer finishes half a second after the
reader's first look, so a read made again without waiting for it finds
the same partial line. Three controls pass at
7b06655 and here:

- a partial line nothing is writing is still refused, by every reader;
- a reader holding the writer lock, by its own handle or by another in
  the same thread, refuses one at once;
- a log with no lock file is refused without one being made.

**Mutations.** Added to `agent_cross_process`, whose suite is that
module:

- X13 and X14: the whole-log read never reads again, or reads again and
  answers with its first look;
- X15 and X16: the anchored tail never reads again, or names a partial
  final line as any malformed record;
- X17 and X18: a read waits for the lock its own thread holds, or no
  thread is recorded as holding it;
- X19: a read makes the lock file;
- X20: a read waits for the writer without bound;
- X21: the record of a thread's lock outlives the lock;
- X22: the shared hold is kept after the read;
- X23: the read is made again at once, without the lock.

`agent_recovery`'s R61 is re-anchored on the anchored reader's
`TruncatedTail`: the same mutation of the same lines.

**Mutation runs.** On this pass's code, in four lanes, each in its own
worktree:

- `agent_cross_process`, run whole: 22 of 22 killed, in 305 seconds,
  each of X13 to X23 by a test written for it;
- every entry on `agent_substrate/events.py` in the 15 other specs that
  hold one: 97 entries in 16 parts, all killed by a named test, R61 by
  `test_the_anchored_read_refuses_a_tail_without_its_newline`.

In all, 119 entries ran and all were killed, none by the harness's
bound. After every part the sources were restored byte-identical,
verified by re-hashing, and no lane's tree was left changed. Each lane's
tree was verified by its tree hash before every part. It is this
commit's code, its tests and its specs, without the records.

**D-2026-201.** At 7b06655 the report's register said one hundred and
thirteen findings, while its table listed, and `findings.json` held,
115. The thirty-first pass added its two findings everywhere but the
count. The register now states its count as a figure, and
`tests/test_audit_ledger.py` holds the section to `findings.json`: the
count, and every row's severity, establishment and resolution. The test
fails on the report as it was.

**Read.** At 7b06655:

- of `agent_substrate/events.py`, the account of concurrent writers,
  `TruncatedTail`, `VerifyReport`'s `torn_tail_only` and
  `raise_if_bad`, `_parse_line`, `exclusive`, `read`, `read_verified`,
  `_verified_tail`, `advance`, `verify_from`, `read_verified_from`,
  `_read_anchored`, `_read_tail`, `append`, `_checked_head`,
  `append_decided` and `DecidedWriter._fold_new`;
- D-2026-50 and D-2026-51, and the test of the witness's order, beside
  which the new tests sit;
- each projection's catch-up: the agent directory's, the idempotency
  ledger's, the proposal ingress's, the policy store's, the memory
  store's, the scheduler's and the authority store's; and the governed
  runner's `_head_seq()` and its read after a move;
- the capability ledger's `in_force()`;
- `tests/test_proposal_concurrency.py` and `tests/hangguard.py`, in
  full;
- of the mutation specs, `agent_cross_process`'s X5, `agent_recovery`'s
  suites and R61, and each spec's entries on `events.py`, by name and
  anchor.

Each of this pass's changes was written and reviewed as a diff.

**Observations, not changed.**

- The checkpoint still acts on the verified prefix of a torn log
  (D-2026-51). Now that a read waits out an append in flight, the
  checkpoint meets a torn tail only where the line is a crash's residue.
  The position it records is still the last record before the line.
- A process that writes the log without the lock is not waited for. The
  module states that the lock is advisory.
- `exclusive()` is not reentrant, as before. The record of which thread
  holds a lock is read only by a read deciding whether to wait.

**What is not established.**

- The role delegations (`roles.RoleDelegations`) and the governed task
  projection's decided writes are not held to a load of their history
  from several writers.
- Whether `flock`'s shared and exclusive holds behave so on a network
  file system. The module states that boundary.
- How often a reader met a half-written line before this pass. The new
  tests hold the writer between two halves; the thirtieth pass's lanes
  met it once.

### Stage 5, thirty-third pass: the role delegations held to a full load (Wave B, part 12; AUD-117)

Wave B of the campaign is memory and replay. This pass holds the role
delegations (`roles.RoleDelegations`) to a load of their history from
several writers. A holder of a registry grant that may be delegated
passes a narrower copy of it to another principal in the log, and
revokes it there; each is decided against the history it is written
onto. Reading the second reader's role rules beside the role
delegations' found AUD-117, which is fixed. The search, written after,
fails at 6009696 only at its closing step, on AUD-117.

Hosted CI at 6009696, read at 10:13 UTC on 3 December: all 44 check runs
completed and passed, so Gate I is met at 6009696. The shard holding
`agent_cross_process`, with the thirty-second pass's X13 to X23, passed
in 103 minutes in the push run and 85 in the pull request's. The sixteen
mutation shards took 24 to 105 minutes.

**The search.** `tests/test_agent_writers.py` gains a twelfth search,
`_Roles`. Its three writers are role delegations under one registry of
seven grants:

- ann's VERIFIER over `kind:note`, which she may delegate;
- bob's PROPOSER over `kind:*`, which ends at seq 8;
- cat's PROMOTER over `kind:note` and `tool:t1`, which begins at seq 4;
- dan's VERIFIER over `kind:*`, which he may not delegate;
- eve's EXECUTOR over `tool:*`, revoked at seq 10;
- fay's VERIFIER over `kind:*`, open;
- owner's POLICY_OWNER over `policy:p1`, a root role.

The writers delegate grants, by their holders and by others, of grants
that may be delegated, of one that may not, of a root role and of none;
to the delegator and to others; narrower than the parent, as wide,
wider and elsewhere; to end before the parent ends, after it, and
never. They revoke delegations, by their delegators and by others, once
and again, and with no reason. Another subsystem's records, capability
grants by the capability ledger's root, fall between them and carry the
log across each grant's edges. A fixed history crosses each edge: bob's
grant delegated before and after it ends, cat's before and after it
begins, eve's before and after its revocation, and a delegation revoked
again by a writer behind the log. A history may close with one of ten
role records the role delegations refuse: AUD-117's six, and four the
second reader already refused. A fixed history closes with each.

After every operation each writer holds what a load up to its own
position holds, and each write decides as a projection just loaded
decides. The second reader notes nothing on a history the role
delegations load, and folds the delegations a fresh load holds. It now
reports them (`role_delegations`).

On the test's seeds the search makes 1,734 writes, 576 of them by a
writer behind the log, with 346 catch-ups, 152 reopens and 87 closing
forgeries. It writes 109 delegations, 17 revocations and 494 records of
the other subsystem, and refuses 1,114:

- 297 delegations by another than the grant's holder;
- 207 revocations of a delegation never made;
- 161 delegations wider than their parent;
- 133 to the delegator itself;
- 109 of a grant that may not be delegated;
- 72 naming no grant of the registry;
- 42 of a grant before it begins;
- 33 of an id already made;
- 31 revocations by another than the delegator;
- 25 outlasting their parent;
- 2 of a revoked grant, 1 of an ended grant, and 1 revocation of a
  delegation already revoked.

**AUD-117 (P3), fixed.** The role delegations read a delegation's id
and principal, and a revocation's reason, as names of 1 to 256
characters; a scope as at most 256 entries, each a name; a revocation as
exactly its two fields; and, under a registry bound to a key registry, a
delegation's principal as one holding a key there. A record failing any
of these refuses every load of its history. The second reader asked an
id, a principal and a reason only to be strings that are not empty, a
scope entry only its form, a scope not its length and a revocation not
its fields. It never asked whether a principal holds a key. At 6009696
each of seven such records, appended past the role delegations, refused
their load, and the second reader reported nothing.

It now holds an id, a principal, a reason and a scope entry to a name of
1 to 256 characters, a scope to at most 256 entries, and a revocation to
exactly its two fields. It reads a role registry through its document,
which names the key registry the registry is bound to by digest and not
its principals. So, given a key registry -- through its authenticator,
or its log's -- whose document has that digest, it reads the principals
from that document, and refuses a delegation to one holding no key.

**Tests.** In `tests/test_role_authority.py`:

- each of six forms, appended past the role delegations, refuses their
  load and is noted by both of the second reader's replays, the
  subsystems' and the records';
- under a role registry bound to a key registry, a delegation to a
  principal holding no key is refused by the role delegations and noted
  by the second reader given that key registry; one to a holder is read
  by both;
- a control: an id, a principal, a scope entry and a reason of 256
  characters, and a scope of 256 entries, are read by both;
- a control: a key registry other than the one the roles are bound to is
  not asked. Carol holds a key in the bound one and not in this one, and
  a delegation to her is read by both.

The six forms and the key-holder test, seven cases, fail at 6009696, and
the two controls pass there; all pass here. The search, at 6009696 with
only the second reader's report of its delegations added, fails at its
closing step on an id of 257 characters. With only the four forgeries
the second reader already refused closing its histories, it passes
there.

**Mutations.** Added to `role_authority`, whose suite is that module:

- RR9 and RR10: an id, or a principal, of any length;
- RR11 and RR12: a scope entry of any length, or a scope of any number
  of entries;
- RR13 and RR14: a revocation naming any fields, or a reason of any
  length;
- RR15: a principal holding no key, given the key registry the roles are
  bound to;
- RR16: the bound key registry never read;
- RR17: any key registry taken for the bound one.

**Mutation runs.** On this pass's code:

- `role_authority`, run whole: 53 of 53 killed, in 273 seconds, each of
  RR9 to RR17 by a test written for it;
- every entry on `agent_substrate/reconstruct.py` in the 36 other specs
  that hold one: 529 entries in 76 parts, in four lanes, each in its own
  worktree, all killed by a named test.

In all, 582 entries ran and all were killed, none by the harness's
bound. After every part the sources were restored byte-identical,
verified by re-hashing, and no tree was left changed. The lanes ran on a
tree verified by its hash before every part. It differs from this
commit's code in two files no lane's part reads: `role_authority.json`,
whose RR12 first replaced its line with nothing, which the harness
refused before running anything, and now with `or False`; and
`tests/test_agent_writers.py`, whose fixed history now delegates eve's
grant before its revocation. `role_authority` was then run whole on this
commit's code.

**Read.** At 6009696:

- `agent_substrate/roles.py`, all 763 lines, written by the audit and
  read for the rules the second reader restates;
- of `agent_substrate/reconstruct.py`, the role restatement from its
  constants to `_role_fold`, the three readers' registry reads and role
  folds, and `_governed_problem`;
- of `agent_substrate/principals.py`, `KeyRegistry`'s principals and
  document;
- the governed runner's `_role_refusal` and its registry read;
- of `tests/test_role_authority.py`, its helpers, its delegation tests
  and the authenticated promotion test;
- `role_authority`'s note, suites and entries, and the shard tool's
  weights.

Each of this pass's changes was written and reviewed as a diff.

**Observations, not changed.**

- A role registry built in code may be bound to principals without its
  document naming a key registry. A second reader given that registry
  asks no delegation's principal for a key. Without authentication a
  name is only a name, as the registry module states.
- The second reader's parse of a registry document restates less than
  the registry module's own: a grant's id, principal and reason as
  names, its exact fields, an end before its start, and a revocation's
  position and reason together. Every reader in the repository is given
  a registry object, which the module has already parsed, so the two
  readers read the same grants. Only a raw document passed to the second
  reader would differ.

**What is not established.**

- The governed task projection's decided writes are not held to a load
  of their history from several writers.
- The search runs without authentication or a key registry, so the key
  rule is held by the unit tests above and not by the search.
- Which histories a search draws moves with its source; the counts above
  are for this source.

### Stage 5, thirty-fourth pass: two guards that matched text, the owner's ruleset, and Wave B closed (AUD-118 to AUD-121)

Wave B of the campaign is memory and replay. The governed task
projection's decided writes were the last writer it named. Read for a
search, each decides against the log as it stands by construction, and a
governed run's records carry what two runs deciding alike write apart:
process identities, wall times, and outputs in the shared workspace. So
no search is written, and the reading is recorded below. Wave B closes
with it.

The pass then reads places the ledger had left unreviewed. It begins
with the two guards that hold a rule over the tree: the verified-read
guard, which found AUD-118, and the workflow contract, which found
AUD-119 and AUD-120. It reads the two signing workflows this pull
request deletes, the repository as the API shows it, and the owner's
actions, where O-4 found AUD-121.

Hosted CI at 06999ab, read at 18:01 UTC on 3 December: all 44 check runs
completed and passed, so Gate I is met at 06999ab. Shard 4 holds
`role_authority`, with the thirty-third pass's RR9 to RR17; it passed in
101 minutes in the push run and 78 in the pull request's. The sixteen
mutation shards took 25 to 105 minutes.

**The governed task projection, read.** At 06999ab:

- `_move` decides under the writer lock against `projection()`, a full
  verified replay, and refuses a task whose state or revision has moved
  (`TaskMovedUnderWriter`), with nothing written;
- the execution record is decided under the lock against
  `_projection_at_head()`, which catches up from the runner's last move
  and replays in full when it cannot, and against the lease the run
  holds;
- a task's creation asks the role registry, which folds what other
  writers appended first, under a task id drawn at random;
- `invalidate()` reads the projection fresh, and an unknown task is
  refused as `UnknownTask`;
- the governed model runs' origin view makes one full verified read for
  each question it answers (`_view`).

`recover()` and `sweep_orphans()` decide by whether real processes are
alive. A search's comparison of a write with the same write made beside
it, on a copy of the log, does not apply to any of them. The races
between real processes are held by `tests/test_proposal_concurrency.py`
and the crash-recovery tests.

**AUD-118 (P3), fixed.** The verified-read guard's account refuses
iterating the log outside the events module: an unverified parse. It
flagged a for loop, a comprehension, and `list`, `iter`, `tuple` or
`sorted` of the log, asking only the first argument. It did not flag:

- `enumerate`, `zip`, `map`, `filter`, `set`, `frozenset`, `min`,
  `max`, `sum`, `any`, `all` and `dict` of the log;
- an `itertools` function, called by its module or by a name imported
  from it;
- `yield from` the log, `*log`, membership in the log, or unpacking it.

Each iterates the log. And a production file the guard could not read
as UTF-8 was passed over without a word, with every read of the log in
it. At 06999ab no production file iterated the log in any of these
ways, and every one read as UTF-8: the gaps were in the guard, not yet
in the tree.

The guard now flags each of these forms, asking every positional
argument of a call. It reads each file as Python reads source, in the
encoding its coding line names, and refuses one it cannot read as
`UNREADABLE`. The tree is clean under the wider rule: no unverified read
in 191 production files.

In `tests/test_verified_read_guard.py`:

- seventeen sources, one for each form, each flagged once;
- a control: the same forms over what is not the log, and the log passed
  to a reader or on the left of `in`, are not flagged;
- a file holding a raw read and a byte that is not UTF-8 is refused as
  unreadable, and the same file declaring latin-1 is read and its raw
  read found.

The seventeen sources and the file test fail at 06999ab, and the controls
pass there; all pass here. VG13 to VG22 are added to
`verified_read_guard`, whose suite is that module:

- VG13 and VG14: only four builtins iterate, or only the first argument
  is asked;
- VG15 and VG16: `itertools` is not asked, by its module or by the names
  imported from it;
- VG17 to VG20: `yield from`, a starred log, membership and unpacking are
  not reads;
- VG21 and VG22: a file that cannot be read is passed over, or its
  coding line is not read.

**AUD-119 (P2), fixed.** `ai_authority_problems()` in
`tools/workflow_contract.py` holds D-2026-146's rules. They cover who may
start the agent, what each job holds, which secrets a workflow names,
what reaches a shell, and when the CI signer may run. It held them over
text:

- the author gate was a substring of the condition of the job named
  `claude`, with three field names anywhere in it and `) && (`
  somewhere;
- a secret was a regular expression over each step;
- event text in a `run:` block was an expression beginning
  `github.event.`.

At 06999ab the guard reported nothing for:

- the agent's condition with `|| (true)` appended, the gate inside a
  disjunction, or `'OWNER' ||` before the association;
- the tree's own condition with the issue's author read before the
  commenter's. An `issue_comment` event carries both, so this admits
  anyone's comment on an issue or pull request an owner opened;
- a second job in the agent's workflow, holding its permissions, with
  the mention alone;
- a secret in a job's or the workflow's `env`, in a container's
  credentials, as `secrets['X']`, as `toJSON(secrets)`, or handed on by
  `secrets: inherit`;
- `format('{0}', github.event.comment.body)`, `toJSON(github.event)`,
  `github['event']['comment']['body']` or `toJSON(github)` in a `run:`
  block;
- the signer on a push with no branch filter, which GitHub runs for
  every tag; on `tags-ignore`; on a release; or on a tag's creation.

`on: push`, written as a name or a list, made it raise. And it refused
five conditions that do hold the gate: a narrower list, and the gate not
last, wrapped whole in `${{ }}`, or in a conjunction in parentheses.
None of these forms is in the tree.

The guard now reads each expression as GitHub evaluates one: parsed,
with `&&` and `||` at their precedence, and a property by name or by
index or a context whole. Under it:

- every job of the agent's workflow must carry the gate as a conjunct
  of one expression;
- the gate reads the `author_association` of `github.event.comment`,
  `review` and `issue` in that order, the issue's never without the
  comment's before it;
- text around an expression is refused. GitHub reads it as a non-empty
  string, which is true;
- a secret is whatever the workflow names, anywhere and by any syntax;
- event text is any reference to `github.event`, or to the `github`
  context whole;
- the signer may run on no trigger whose ref is a tag;
- an expression the guard cannot read is reported, not passed over.

The default branch's verdict is unchanged: the same three problems, the
gate's line now naming the job and why.

**AUD-120 (P2), fixed.** The module's own account says that matching a
file's text is not matching what it runs. `missing_commands()` still
matched text. It asked whether each required command appeared in
`agent-substrate.yml`, comments included, the whole file joined by
spaces. A step deleted with its command left in a comment, or two
commands that, joined, spell it, satisfied the contract. And nothing
asked whether a step could fail its run. A step that continues on
error, or whose `if:` is the literal false, keeps every command the
contract asks for in the file. It takes none of their verdicts, which
Gate I and the completion matrix read.

`missing_commands()` now asks the commands each step runs, one to a
line. `idle_steps()`, part of `problems()`, refuses `continue-on-error`
other than false, and a literal-false condition, on any job or step of
any workflow. The tree has neither.

**AUD-121 (P2), fixed.** O-4 asks the owner for a ruleset on the
default branch, and names the status checks it should require. A
required check that no run reports keeps a pull request waiting, and
blocks its merge. Read against the check runs at 06999ab, six of the
names were such checks:

- `second-interpreter` and `stack-verify` are matrix jobs. A matrix job
  reports one check for each leg, named with its matrix values:
  `second-interpreter (3.13)`, `stack-verify (core)` and
  `stack-verify (full)`;
- `container-verify`, `sign-and-verify`, `offline-verify` and
  `rebuild-elsewhere` belong to workflows that run only on pushes to
  this branch. A pull request from any other branch never reports them.

An owner who followed O-4 exactly would have blocked every merge, and
the way out is the bypass O-4 forbids. O-4 now names each check as a
run shows it, and says that a change to a matrix changes the names. It
requires only checks that run on every pull request. It says why the
other four are left out, and what requiring them needs.

**Tests of AUD-119 to AUD-121.** In `tests/test_ci_authority.py`:

- thirty-two cases, each breaking one rule in one of the forms above in
  a parsed copy of the real workflows, each required to be reported with
  its reason;
- ten controls, each a form a rule allows, required not to be reported;
- the checks a pull request reports, derived from the workflows and
  compared with names read from the hosted run, and O-4's list held to
  them.

In `tests/test_repo_contract.py`, for AUD-120:

- a command left in a comment, and two commands that spell one;
- six steps or jobs whose verdict cannot count, three conditions that
  may hold, the tree, and `problems()` reaching the rule.

At 06999ab, twenty of the thirty-two cases were not reported and two
raised; seven were reported for another reason, and three as here. Five
of the controls were refused there. All thirteen tests of AUD-120 fail
there, and so does O-4's, while its derivation passes. All pass here.

**Mutations of AUD-119 to AUD-121.** In `ci_authority`, whose suites are
`tests/test_ci_authority.py`, `tests/test_repo_contract.py` and
`tests/test_workflow_exit_checks.py`:

- CA1, CA2, CA9, CA10 and CA11 lost their anchors when their rules were
  rewritten. Each is re-anchored on the new rule, its intent kept;
- CA19 to CA42 attack AUD-119:
  - the gate's field order, the issue's author without the comment's,
    the list, a literal operand, every job, text around an expression,
    and an unreadable condition;
  - every place and form of a secret, the event and the context whole, a
    quote inside an expression, and an unreadable expression;
  - every trigger whose ref is a tag, and a conjunction in parentheses;
- CA43 to CA49 attack AUD-120;
- CA50 and CA51 attack AUD-121, on `docs/security/owner_actions.md`.

**Mutation runs.** On this pass's code, `verified_read_guard` was run
whole: 22 of 22 killed in 123 seconds, each of VG13 to VG22 by a test
written for it. So was `ci_authority`: 51 of 51 in 145 seconds, each of
CA19 to CA51 by a test written for it, and the five re-anchored entries
by the test that killed them before. Every other entry on
`tools/workflow_contract.py` ran too, `repo_contract`'s twelve and
`mutation_shards`' MS12, all killed. That is 86 entries, none stopped by
the harness's bound, the sources restored byte-identical after each
spec, verified by re-hashing. No other spec holds an entry on the
verified-read guard or on `docs/security/owner_actions.md`.

**The deleted signing workflows, and the repository.** This pull
request deletes two workflows of the retired programme, read in full at
the merge base, 096fb90:

- `release.yml` signs with the repository's OIDC token (`id-token:
  write`) on any push of a `qta-stage*` tag, after installing `sigstore`
  unpinned at signing time;
- `identity-discovery.yml` is dispatched by hand, holds `id-token:
  write`, and signs a throwaway file to show the certificate a run
  receives.

Nothing on this branch runs either. What still names them is a tamper
case in `tools/supply_chain.py`, release-policy fixtures in
`tools/offline_verify.py`, and the retired programme's note in
`SIGNING_BOOTSTRAP.md`.

Read from the API at 12:35 UTC on 3 December, and again at 18:01,
unchanged: the default branch, still 096fb90, is unprotected and its
required checks are not enforced; it has no rulesets; and all ten
registered workflows are active. The default branch's tree carries the ungated agent and
both signing workflows, neither of which has ever run. Two more,
`reference-backend.yml` and `source-snapshot.yml`, are registered and
active but not on the default branch; they last ran on pushes to this
branch, in October and September, before it retired them. The agent's
workflow has run thirteen times since the last observation, on 23
October, each skipped by its job's condition. The observation is
recorded in `docs/security/owner_actions.md`. O-1, O-2, O-4 and O-6 are
the owner's to act on, and nothing here changes a repository setting.

**Read.** At 06999ab, or at the merge base where a file is deleted:

- `tools/verified_read_guard.py`, all 227 lines, and
  `tests/test_verified_read_guard.py`, all 168 lines; and
  `verified_read_guard`'s note, suites and entries;
- `tools/workflow_contract.py`, all 671 lines;
  `tests/test_ci_authority.py`, all 193; `tests/test_repo_contract.py`,
  all 367; `tools/mutations/ci_authority.json`, all 137; and
  `docs/security/owner_actions.md`, all 205;
- `.github/workflows/release.yml` and `identity-discovery.yml`, in full;
  of `main`'s `claude.yml`, its triggers, condition and permissions; and
  from the API, the repository's workflows and their runs, the default
  branch's protection, its rulesets, and the check runs at 06999ab;
- of `agent_substrate/governed_tasks.py`, `run`'s creation and its
  task id, `decide_create`, `decide_execution`, `_move`,
  `_projection_at_head`, `invalidate`, `recover` and `sweep_orphans`; of
  `agent_substrate/tasks.py`, `TaskProjection.get`;
- of `agent_substrate/governed_model.py`, `invalidate_task`,
  `withdraw_evidence`, `settle`, `_invalidate`, `_follow`, `_view`,
  `captured_by` and `artefacts_of`.

Each of this pass's changes was written and reviewed as a diff.

**Observations, not changed.**

- The verified-read guard still knows the log by its name, as its
  account states. An alias made through `getattr`, or a log passed to a
  function that iterates it, is not seen. Inside `agent_substrate` the
  runtime guard refuses the raw parse whatever the caller named the
  object.
- The agent's gate is held to one form. A gate written otherwise, as a
  chain of `==`, would be refused rather than read.
- The CI authority rules name `github.event` as the untrusted text a
  shell must not receive. `github.head_ref`, a branch name a fork
  chooses, is not named, and neither is a script input such as
  `actions/github-script`'s. No workflow here uses either.
- `supply-chain.yml` may be dispatched by hand at any ref, a tag
  included. The CI policy it verifies against pins this branch's ref, so
  a signature made at a tag would not verify there.

**What is not established.**

- The governed task runner is not held to a load of its history from
  several writers by a search; its reading is recorded above.
- The check names a run gives were read from one hosted run, at
  06999ab.
- The repository's Actions settings: the session's proxy refuses them.
- Whether the owner has acted on O-1, O-2, O-4 or O-6 since 18:01 UTC on
  3 December.

### Stage 5, thirty-fifth pass: a verifier that wrote what it was asked to check, and the claims boundary read plainly (AUD-122, AUD-123)

The risk-ordered reading of the files the ledger left unreviewed goes
on from the guards to the tools that read a governed history for CI,
and to the check that holds the claims boundary. It found AUD-122 in the
consistency verifier and AUD-123 in the claims boundary.

Hosted CI at 06da721, the thirty-fourth pass's commit, was running when
these records were written: 17 of its 42 check runs so far had completed
at 18:54 UTC on 3 December, each passed. Gate I is not claimed there. At
06999ab, the commit before it, all 44 check runs completed and passed,
read at 18:01.

**AUD-122 (P1), fixed.** `tools/generic_consistency.py` checks a
governed history "by its bytes, and nothing else", and exits as the
auditor does. To compare the live store with the independent reader, it
built the store through `GovernedModelRuns`, on the log it was given.
The governed runner opens a history by completing it. Where the history
lacks them:

- `GovernedTasks` publishes the governed policy as `owner`, and
  registers its parties as `system`;
- `GovernedModelRuns` binds the history's policies to the owner, and
  registers two more parties.

Given such a history, the verifier wrote all of it. On an empty log that
was seven records, among them a policy publication and a policy binding
in the owner's name, and a lock file and a head file beside the log. It
then reported every check consistent and exited 0. Given a history
whose policies were bound to another authority, it raised
`ModelRunRefused`, uncaught; where that history lacked its policy, it
wrote the policy first. The governed history CI verifies carries all of
these, so nothing was written there.

The live store is now built on a handle on the same history that cannot
write. Its writer lock, which every append and every multi-record write
takes first, raises `WouldWrite` before a byte, or the lock file, is
written. A history the store could open only by writing is a
`RECONSTRUCTION` finding, and so is one the runner refuses; the command
exits 1. A history the harness produced is read as before, and nothing
is written beneath it.

In `tests/test_generic_consistency.py`:

- a control: verifying the genuine history leaves every file beneath it
  as it was;
- an empty history, and one bound to another policy authority, are each
  a finding, and each is left byte for byte as it was;
- the command exits 1 on the empty history, and writes nothing.

The three cases fail at 06da721, and the control passes there; all pass
here.

**AUD-123 (P3), fixed.** `tools/claims_enforcement.py` holds the
registry of the claims boundary to the seventeen boundaries directive 14
and NF-1T require. Each is a negation in its order: a simulation result
is not a measurement, and the rest. Its account says that inverting one
is a finding. It read a statement by splitting it at its first ` is not
`, and asked only that the subject appear before it and the object
after, as substrings. Put in place of EB1, each of these passed:

- "A simulation result is not only a measurement", or "not always a
  measurement";
- "is not a measurement unless it is calibrated", "is not a measurement:
  except when it is calibrated", or "is not a measurement, but it may
  stand for one";
- "It is false that a simulation result is not a measurement".

So did "An unsigned artifact is not scientifically correct" for EB5,
whose subject holds the word "signed", and "A learned prediction is not
accepted without authority" for EB12. Each says less than its boundary,
or its opposite.

The check now reads the sentence:

- the subject names the term in whole words, with no negation or clause
  in it;
- the object opens what follows ` is not `, after at most an article;
- the sentence ends there, says "one", or explains after a colon with no
  exception in the explanation.

The seventeen registered statements are read as before. In
`tests/test_claims_boundary.py`, the eight statements above are each
required to be reported as their boundary not stated. All eight fail at
06da721; all pass here, with the test that the repository holds its
boundary.

**Mutations.** Added to `generic_consistency`, whose suite is its test
module:

- GC13: the live store is built on the log it was given;
- GC14: the handle grants the writer lock;
- GC15: a history that needs writing is reported consistent;
- GC16: a refusal by the runner raises.

In `claims_boundary`, whose suite is `tests/test_claims_boundary.py`,
CB3 and CB4 lost their anchor when `_states` was rewritten. Each is
re-anchored on the new reading, its intent kept. CB17 to CB21 attack the
new reading:

- a negation in the subject;
- a term inside another word;
- an object that does not open the rest;
- a qualifier after it;
- an exception after a colon.

**Mutation runs.** On this pass's code, `generic_consistency` was run
whole: 16 of 16 killed in 125 seconds, each of GC13 to GC16 by a test
written for it. So was `claims_boundary`: 21 of 21 in 170 seconds, each
of CB17 to CB21 by a test written for it, and CB3 and CB4 by the test
that held them before. The harness refused the first form of the
re-anchored CB4: its mutant left a name unbound, so that a kill would
have been a crash. Its replacement binds the name, and reads any phrase
as the object. No other spec holds an entry on either file. None was
stopped by the harness's bound, and the sources were restored
byte-identical after each spec, verified by re-hashing.

**Read.** At 06da721:

- `tools/generic_consistency.py`, `tests/test_generic_consistency.py`
  and `tools/mutations/generic_consistency.json`, in full;
- `tools/claims_enforcement.py`, `tests/test_claims_boundary.py` and
  `tools/mutations/claims_boundary.json`, in full;
- `tools/audit_log.py`, `tools/test_isolation.py`,
  `tools/confinement_probe.py` and `tests/test_workflow_exit_checks.py`,
  in full;
- of `agent_substrate/governed_model.py`, `GovernedOrigins` and
  `GovernedModelRuns.__init__`; of `agent_substrate/governed_tasks.py`,
  `GovernedTasks.__init__` and `_bootstrap`; of
  `agent_substrate/events.py`, `EventLog.__init__`, `exclusive`,
  `append`, `_no_append_in_flight` and `_lock_shared`;
- of `docs/claims_boundary.json`, its seventeen statements.

Each of this pass's changes was written and reviewed as a diff.

**Observations, not changed.**

- `tools/audit_log.py`'s account says it takes no lock. Since AUD-116, a
  verified read that meets a partly written final line takes the writer
  lock shared, and re-reads under it, so a writer waits for that
  re-read. It leaves no lock behind and creates nothing, as its tests
  hold.
- The workflow contract's exit rule exempts a step run by a shell it does
  not name, `bash -e {0}` among them, although that shell stops on a
  failure. And one `set +e` line exempts a whole step, although a later
  `set -e` turns the stop back on. No step here is either.
- `tools/test_isolation.py`'s account counts 103 of 106 modules, the
  tree when it was written.
- The claims boundary still holds the page, `CLAIMS_BOUNDARY.md`, to each
  statement as text anywhere in it, and counts a named test that is
  skipped as one that exists.

**What is not established.**

- The demonstration and experiment tools build the same governed runner,
  and write by design; that none of them is relied on to read a history
  without changing it was not re-read here.

### Stage 5, thirty-sixth pass: evidence held to the commit it names, and the exit rule read by what a shell does (AUD-124, AUD-125)

The risk-ordered reading of the files the ledger left unreviewed goes
on, from the tools that read a governed history for CI to the validator
that decides whether the completion matrix's rows tell the truth. It
found AUD-124 there, and in the readiness matrix beside it. It also
fixes AUD-125 in the workflow contract's exit rule, which the
thirty-fifth pass recorded as an observation.

Hosted CI at 961077d, the thirty-fifth pass's commit, was running when
these records were written: 16 of its 42 check runs so far had completed
at 19:59 UTC on 3 December, each passed. At 06da721, the thirty-fourth
pass's commit, 29 of its 42 had completed by then, each passed, and
thirteen mutation shards were still running. Gate I is claimed at
neither. At 06999ab, the commit before them, all 44 check runs completed
and passed, read at 18:01.

**AUD-124 (P2), fixed.** `tools/completion_matrix.py` validates
`docs/completion_matrix.json`. A row's hosted evidence records facts:
which runs, at which commit, and the digest of the row's implementation
files as they were at that commit. The verdict is derived: the digest is
computed again from the working tree, and if the two are equal the row
reads `COVERS_CURRENT_IMPLEMENTATION`. The account says a row cannot
assert that its evidence is current, because "a self-declared field is
not an authority".

The recorded digest was such a field. `validate()` checked its form, and
nothing held it to the commit it names. Copy the working tree's digest
beside the same commit and runs, and a row whose evidence predates its
code reads as covering it; `validate()` said nothing. That is re-pinning
stale hosted evidence.

`tools/readiness.py` binds a `HOSTED_TESTED` row in the same way
(D-2026-154), and its check had the same gap. And both tools that write
the evidence went wrong on a commit the clone does not hold:

- `git rev-parse` echoes a full commit id that the clone lacks;
- `git show` then finds no file at that commit;
- so the commit's tree read as every file absent, and a digest of
  absence was recorded as what the runs tested.

None of the records here was re-pinned. Each of the 49 digests in the
completion matrix, and each of the 4 in the readiness matrix, is the
digest of its own commit.

Each validator now computes the digest again from the cited commit's own
tree, wherever the clone holds that commit, and reports a recorded
digest that differs. Reading a commit's tree is now one function,
`commit_reader`, which both writers use too, so a validator and a writer
cannot compute different digests. It answers None for a commit the clone
lacks, and the writers refuse such a commit. Where the clone lacks the
commit, as in a shallow checkout, a validator cannot say what that
commit held and makes no check; the completion matrix's report names
those commits.

The tests:

- in `tests/test_completion_matrix.py` and
  `tests/test_readiness_matrix.py`, a re-pinned row is refused;
- in `tests/test_readiness_matrix.py` and `tests/test_harness_status.py`,
  a commit the clone lacks is refused;
- two controls: every shipped digest is its commit's, in each matrix;
- a control: a commit the clone lacks is not called re-pinned.

The four refusals fail at 961077d, and the three controls pass there;
all pass here. The tests of the shipped records skip where a cited
commit is not in the clone; CI's full-suite job checks out the whole
history.

**AUD-125 (P3), fixed.** `tools/workflow_contract.py`'s exit rule
(D-2026-152) refuses a step that captures `$?` after a command, in a
shell that stops at the first failing command: there the capture can
never see a failure. The thirty-fifth pass recorded two gaps in it:

- It held a step only where the shell was unnamed, `bash` or `sh`, by
  those exact names. A step run by `bash -e {0}`, `sh -e {0}` or `bash -o
  errexit {0}` stops the same way, and so does GitHub's own bash written
  out, `bash --noprofile --norc -eo pipefail {0}`. Each was exempt.
- One `set +e` line anywhere exempted the whole step. A capture after a
  later `set -e`, which turns the stop back on, was not read.

No step here was either. The rule now asks what the shell does: bash or
sh with `-e` among its options, or `-o errexit`, holds the step. And it
reads the script line by line: `set +e` or `set +o errexit` turns the
stop off for the lines after it, and `set -e` or `set -o errexit` turns
it back on.

In `tests/test_workflow_exit_checks.py`, a step run by each of the four
shells, and a capture after `set -e` that follows `set +e`, are each
required to be reported. All five fail at 961077d. Four shells that do
not stop on a failure are left alone, at 961077d and here: `bash -x
{0}`, `bash --noprofile {0}`, `python {0}` and a PowerShell.

**Mutations.** Added to `completion_matrix`, whose suite is
`tests/test_completion_matrix.py`:

- C19: a recorded digest that is not its commit's is accepted;
- C20: the commit is read from the working tree;
- C21: a commit the clone lacks is read as every file absent.

Added to `readiness`, whose suites are `tests/test_readiness_matrix.py`
and `tests/test_deployment_evidence.py`:

- RM13: a recorded digest that is not its commit's is accepted;
- RM14: the commit is read from the working tree.

Added to `harness_status`, whose suite is `tests/test_harness_status.py`:

- AE7: the writer digests a commit the clone lacks as every file absent.

In `ci_authority`, CA17 lost its anchor when the exit rule was
rewritten. It is re-anchored with its intent kept: a `set` line that
leaves `-e` on is read as turning it off. CA52 and CA53 attack the new
reading:

- CA52: a shell named in full is exempt;
- CA53: `set -e` after `set +e` is not read.

**Mutation runs.** On this pass's code, four specs were run whole:

- `completion_matrix`: 25 of 25 killed in 72 seconds. C19 was killed by
  the test written for it. C20 was killed by the test that the shipped
  matrix holds, whose honest records a reading of the working tree
  refuses. C21 was killed by the control for a well-formed record, whose
  commit this clone lacks.
- `readiness`: 14 of 14 in 49 seconds, RM13 and RM14 by the test written
  for them.
- `harness_status`: 22 of 22 in 117 seconds, AE7 by the test written for
  it.
- `ci_authority`: 53 of 53 in 126 seconds. CA52 and CA53 were killed by
  the tests written for them, and CA17 by the test that held it before.

The other entries on `tools/workflow_contract.py`, twelve in
`repo_contract` and one in `mutation_shards`, were run too: 13 of 13.
None was stopped by the harness's bound, and the sources were restored
byte-identical after each spec, verified by re-hashing.

**Read.** At 961077d:

- `tools/completion_matrix.py` and `tools/readiness.py`, in full;
- `tools/attach_hosted_evidence.py`, in full;
- `tests/test_readiness_matrix.py`, in full;
- `tools/mutations/completion_matrix.json`,
  `tools/mutations/readiness.json` and
  `tools/mutations/harness_status.json`, in full;
- of `tests/test_harness_status.py`, the tests of the evidence writer;
- of `tests/test_completion_matrix.py`, the tests of the evidence axis;
- of `tools/workflow_contract.py`, the exit rule: `_ERREXIT_SHELLS`,
  `_outside_heredocs` and `vacuous_exit_captures`;
- of `docs/completion_matrix.json` and
  `docs/security/readiness_matrix.json`, every hosted evidence record,
  each held to its commit's own tree.

Each of this pass's changes was written and reviewed as a diff.

**Observations, not changed.**

- The completion matrix's report, `main()`, reads the working tree
  relative to the current directory, not the repository's root. Run from
  anywhere else, every file reads as absent, and no row reads as
  covered. `validate()` is not affected.
- Each writer resolves the commit with `git rev-parse`. An id git cannot
  resolve escapes as git's error, not as `EVIDENCE REFUSED`; nothing is
  written either way.

**What is not established.**

- That the runs a record cites ran on the commit it names. That needs
  the API: the writers ask it, and the offline validators do not.

### Stage 5, thirty-seventh pass: deployment evidence verified over the bytes judged, its times read as written, no way out of the type check, and a kill that held only with the history (AUD-126 to AUD-129)

The risk-ordered reading goes on from the readiness matrix to the tool
that decides what may satisfy its deployment rows, where it found
AUD-126 and AUD-127, and to the guard that holds the type check's scope,
where it found AUD-128. Hosted CI at the thirty-sixth pass's commit
found AUD-129, in that pass's own test.

Hosted CI at 06da721, the thirty-fourth pass's commit, completed: all 44
check runs passed, read at 20:59 UTC on 3 December. So did 961077d's,
the thirty-fifth's, read at 23:21. Gate I is met at both. At 7807fdc,
the thirty-sixth pass's commit, the mutation shard that runs
`completion_matrix` failed in both runs, C19 and C20 surviving, and the
push run's aggregate failed with it. By 23:28, 39 of its other check
runs had passed and one shard was still running. That failure is
AUD-129, below; Gate I is not met there.

**AUD-126 (P2), fixed.** `tools/deployment_evidence.py` decides what may
satisfy a `DEPLOYMENT_REQUIRED` row of the readiness matrix
(D-2026-155): an attestation from the deployment, verified with Sigstore
against the owner's deployment policy and the trusted root that policy
pins by digest. `validate()`:

- read the attestation and judged it: its environment, deployment,
  commit and times, and every control;
- read the trusted root, and held its digest to the pin;
- then handed Sigstore the attestation's, the bundle's and the trusted
  root's own paths.

Sigstore opened each file again, and followed links. So whoever
controls the deployment's directory could swap in a genuinely signed
attestation after a forged one had passed every check: an old one,
another commit's, or one whose checks failed. The signature verified,
and the evidence returned was the forged attestation's. The trusted
root was read again in the same way, so its pin held only for the first
read: a root the owner never pinned, swapped in between, decided the
signature.

The release verifier, in the module this tool is built on, judges
private copies of the bytes it parsed, and its comment names this
attack (D-2026-144). The deployment validator did not carry that over.
No deployment policy exists, so no production evidence was ever
validated here.

`validate()` now reads the bundle as the release verifier does, bounded
and refusing a link. It hands Sigstore, or a test's injected verifier,
private copies of the attestation, the bundle and the trusted root, each
written from the bytes that were read and judged. Nothing else in the
verdict changes.

In `tests/test_deployment_evidence.py`, a stand-in for the Sigstore
runtime is run as the validator runs Sigstore, and decides by what it is
handed:

- one swaps the attestation, as it is called, for a genuinely signed one
  whose check failed, and verifies only that one: refused;
- one swaps the trusted root for another, and verifies only against
  that one: refused;
- a control verifies exactly the attestation and the root that were
  judged: accepted, and the evidence is Sigstore's;
- a bundle that is a link is refused.

The three refusals fail at 7807fdc, and the control passes there; all
pass here.

**AUD-127 (P3), fixed.** `_instant` requires a UTC timestamp ending in
Z. It parsed what comes before the Z and set the zone to UTC. Python
parses an offset there too, and setting the zone replaced the offset
instead of applying it. So `2026-10-18T20:00:00+14:00Z`, six in the
morning in UTC, read as eight at night. An offset may be up to a minute
short of a day, so an attestation's `not_after` could stand almost a day
past its real end, and its `observed_at` almost a day ahead.

`_instant` now refuses a value whose part before the Z carries an
offset. In `tests/test_deployment_evidence.py`, an expired `not_after`
and a future `observed_at`, each written with an offset, are each
required to be refused; both fail at 7807fdc.

**AUD-128 (P3), fixed.** `tools/typecheck_scope.py` says there is no
third set where code goes to escape the type check. It also says the
three frozen modules' typing diagnostics are disabled by error code, for
those modules only. `check()`, which CI runs as the type check, ran mypy
with the active configuration and read nothing in it. The tests held
the shipped configuration's module sections, its global section and
every `# type: ignore` to the forms they named. Nothing refused these,
and each takes code out of the check, as running mypy over a small
project showed:

- an error code disabled in the global section, which mypy applies to
  every module;
- `check_untyped_defs` turned off in a module's section, which mypy
  obeys over the command line's `--check-untyped-defs`;
- a comment line `# mypy: ignore-errors`, which takes its file out;
- the unused-ignore warning turned off, so an ignore outlives what it
  silenced.

A module's codes disabled outside the frozen list, or its errors
ignored, were refused by the tests, and not by `check()`. None of these
is in the tree.

`escapes()` now reads the configuration and every file in the active
scope. The global section may name the Python version and ask for
unused ignores to be reported, and nothing else. A module section may
only name third-party packages without type information, or disable
error codes for the frozen modules. No file may configure mypy for
itself. `check()` reports each way out, and fails on it.

In `tests/test_typecheck_scope.py`, `check()` is run over a
configuration and files of the test's own, with mypy reporting no
error. Five configurations, and a file that configures mypy for
itself, are each required to fail it. At 7807fdc `check()` passed all
six, so each of these tests fails there. A control passes the shipped
configuration and the real tree, at 7807fdc and here.

**AUD-129 (P3), fixed.** At 7807fdc, the thirty-sixth pass's commit,
hosted CI's mutation shard that runs `completion_matrix` failed: C19 and
C20, two of the mutations written for AUD-124, survived, and the
aggregate failed with the shard. The pass had recorded 25 of 25 killed,
and locally they were.

The test that kills them forged a digest on a shipped row, and required
`validate()` to refuse it. `validate()` can hold a digest to its commit
only where the clone holds that commit, and the test skipped where it
did not. The mutation shards check out one commit, so there the test
skipped, and nothing killed C19 or C20. The full-suite job checks out
the whole history, which is why the suite passed there. Run in a clone
of 7807fdc of depth one, the spec left the same two alive, 23 of 25.

The test now builds a repository of one commit of its own, changes the
file after it, and points the validator's commit reader at that
repository, so it runs in any checkout. Against the code before
AUD-124, it fails. The forgery on a shipped row is kept as a second
test, which runs where the history is and skips elsewhere.

**Mutations.** In `deployment_evidence`, whose suite is
`tests/test_deployment_evidence.py`, DE18 lost its anchor when the
signature check moved onto the private copies. It is re-anchored with
its intent kept: the signature is not checked. Added:

- DE23: Sigstore is handed the attestation's own path;
- DE24: Sigstore is handed the trusted root's own path;
- DE25: the bundle is read through a link, without a bound;
- DE26: an offset before the Z is read as UTC.

In `typecheck_scope`, whose suite is `tests/test_typecheck_scope.py`, TS4
lost its anchor when `check()` came to count the ways out. It is
re-anchored with its intent kept: errors do not fail the check. Added:

- TS6: the global section is not read;
- TS7: any module section is allowed;
- TS8: any module may disable error codes;
- TS9: a file may configure mypy for itself;
- TS10: the ways out are reported, and the check passes;
- TS11: the unused-ignore warning may be turned off.

**Mutation runs.** On this pass's code, `deployment_evidence` was run
whole: 26 of 26 killed in 65 seconds, each of DE23 to DE26 by a test
written for it, and DE18 by the test that held it before. So was
`typecheck_scope`: 11 of 11 in 28 seconds, each of TS6 to TS11 by a test
written for it, and TS4 by the test that held it before.
`completion_matrix`, whose suite this pass changed, was run whole twice:

- in a clone of depth one, as CI's shards check out: 25 of 25 in 51
  seconds, C19 and C20 by the rebuilt test of AUD-124. At 7807fdc the
  same run had left those two alive;
- with the whole history: 25 of 25 in 71 seconds.

No other spec holds an entry on these files or runs these suites. None
was stopped by the harness's bound, and the sources were restored
byte-identical after each spec, verified by re-hashing.

**Read.** At 961077d, unchanged since:

- `tools/deployment_evidence.py`, `tests/test_deployment_evidence.py`
  and `tools/mutations/deployment_evidence.json`, in full;
- of `tools/offline_verify.py`, `read_bounded`, `_json`, `_outside`,
  `sigstore_check`, and `verify_bundle`'s signature check;
- `tools/typecheck_scope.py`, `typecheck_active.ini`,
  `tests/test_typecheck_scope.py` and `tools/mutations/typecheck_scope.json`,
  in full;
- `tools/model_evidence.py`, in full.

Each of this pass's changes was written and reviewed as a diff.

**Observations, not changed.**

- The trusted root may lie beside the attestation, or inside the
  checkout, where a release's may not. Its pin binds its bytes, and
  those bytes are now what Sigstore reads.
- A deployment row whose matrix entry names no check is not refused by
  `check_attestation()` itself: a control naming no check matches it.
  The readiness check refuses such a row, and the verdict asks the
  readiness check.

- `tools/model_evidence.py` counts a model run from a bundle whose
  authorization names OD-1 anywhere in its text, so "OD-1 not granted"
  would pass; and a bundle that is not JSON raises instead of being
  refused. No run bundle exists.

**What is not established.**

- That Sigstore verifies a real deployment attestation. No deployment
  signing identity exists, and Sigstore was not run here.

### Stage 5, thirty-eighth pass: every way a record is written, seen by the authority inventory (AUD-130)

The risk-ordered reading goes on from the guards of evidence to the
guard of the authority writes: the inventory that holds every durable
write in `agent_substrate` to a class, and every decision to the writer
lock. It found AUD-130.

Hosted CI at 9193716, the thirty-seventh pass's commit, was running when
these records were written: 17 of its 42 check runs had completed by
15:29 UTC on 8 December, each passed, and its mutation shards had not
started. At 7807fdc, the thirty-sixth's, all 44 had completed by 14:58:
40 passed, and the mutation shard that runs `completion_matrix` failed
in both runs, with both aggregates (AUD-129, fixed at 9193716). Gate I
is met at 06da721 and 961077d and not at 7807fdc; at 9193716 it is not
claimed.

**AUD-130 (P3), fixed.** `tools/authority_inventory.py` walks the
package's syntax for every write to an event log, so that each write is
classified, and each DECISION or USE is decided under the writer lock
(D-2026-147, D-2026-156). It found a write only as one of these:

- a call to a method named `append` with an action keyword;
- `log.append(**record)`;
- a deciding helper;
- a decided append.

A synthetic package showed what it did not see. Each of these writes
the log, and the walk found none of them:

- a record written through the signing wrapper, `signed_append`, which
  appends without deciding;
- a record written through `append_verified`;
- `append` called as a bare name with a record;
- a write method taken as an alias, into a partial, or by `getattr`;
- a raw append inside any function named like the lock's wrapper, which
  the walk skipped by its name.

So none of them had to be classified, and an undecided decision written
in one of these ways would have passed. None of these forms is in
`agent_substrate` today, and the only write the walk skipped there is
the signing wrapper's own body.

The walk now counts a call to `append`, `append_verified` or the signing
wrapper as an append, whether by attribute or by bare name. A write
method referred to without being called, or named by `getattr`, is
reported as a write the walk cannot follow, with action `?`, to be
classified like any other. The lock's wrappers are skipped only for
their decided append, which carries no action; the signing wrapper's
body is skipped, since its caller's call is the write. The shipped
inventory measures as before: 61 writes, each classified.

In `tests/test_authority_inventory.py`, each of the eight forms is
written into a package of its own and required to be found. All eight
fail at 9193716. A control, the lock's wrapper and the signing wrapper
written as the package writes them, is required to yield no write to
classify, at 9193716 and here.

**Mutations.** In `authority_inventory`, whose suite is
`tests/test_authority_inventory.py`, AI10 lost its anchor when the walk
came to read `**record` from any appender. It is re-anchored with its
intent kept: `log.append(**record)` is not seen. Added:

- AI15: the walk knows only `append`;
- AI16: a write method handed on is not seen;
- AI17: `getattr` is not seen;
- AI18: the signing wrapper handed on is not seen;
- AI19: an append in a function named like the lock's wrapper is
  skipped;
- AI20: the signing wrapper is not a write;
- AI21: a bare name with a record is not seen.

**Mutation runs.** On this pass's code, `authority_inventory` was run
whole: 21 of 21 killed in 85 seconds. AI15 to AI19 and AI21 were each
killed by a form written for it. AI20 was killed by the test that the
shipped inventory agrees with the code, which then finds the signing
wrapper's own body unclassified; AI10 by the same test, as before. No
other spec holds an entry on the file or runs its suite. None was
stopped by the harness's bound, and the sources were restored
byte-identical after the spec, verified by re-hashing.

**Read.** At 9193716:

- `tools/authority_inventory.py`, `tests/test_authority_inventory.py` and
  `tools/mutations/authority_inventory.json`, in full;
- of `agent_substrate/principals.py`, `signed_append` and
  `_write_registry`; of `agent_substrate/events.py`, the signatures of
  `append`, `append_decided` and `append_verified`;
- each module's own `_append_decided`, in `agents.py`, `memory.py`,
  `policy.py`, `scheduler.py` and `store.py`: each decides through
  `append_decided`.

Each of this pass's changes was written and reviewed as a diff.

**Observations, not changed.**

- The inventory classifies by its reviewed judgement, which no tool can
  derive: a write classified FACT or TELEMETRY is not held to the lock,
  and the class is what the table says it is.
- `tools/model_evidence.py`'s reading of OD-1, recorded by the
  thirty-seventh pass, is unchanged.

**What is not established.**

- Whether any package outside `agent_substrate` writes authority
  records: the inventory's account is that package, and nothing else is
  measured.

### Stage 5, thirty-ninth pass: a model run counted once, and only under the owner's authorization (AUD-131)

The risk-ordered reading goes on to the registry that states what model
evidence exists, the third of the repository's status systems. It found
AUD-131.

Hosted CI at 238e1aa, the thirty-eighth pass's commit, was running when
these records were written: 17 of its 42 check runs had completed by
17:03 UTC on 8 December, each passed. At 9193716, the thirty-seventh's,
34 of 42 had completed by then, each passed. Among them was one run of
the mutation shard that failed at 7807fdc: `completion_matrix` killed 25
of 25 there, C19 and C20 by the rebuilt test of AUD-129. Gate I is met
at 06da721 and 961077d and not at 7807fdc; at 9193716 and 238e1aa it is
not claimed.

**AUD-131 (P3), fixed.** `tools/model_evidence.py` counts a real-model
run only from a bundle in `docs/model_runs/` that names the owner's
authorization, OD-1. Its account calls a live run nobody authorized an
incident, not evidence. It asked only that the authorization's text
contain `OD-1`. Crafted bundles showed what passed:

- a bundle whose authorization read "OD-1 was not granted; the agent ran
  anyway" was counted, and so was one naming OD-10. The registry then
  said the run was recorded under the owner's authorization;
- a bundle that was not JSON raised `JSONDecodeError` out of
  `derive()`, where the tool refuses what it cannot state;
- two bundles naming one run counted it twice: 6 requests and a cost of
  2400, for one run of 3 requests costing 1200.

No run bundle exists, and the registry says no language model has been
called.

The authorization must now be the owner's in its one form, the form the
tests' bundle has always used: "OD-1, granted by the owner on" a date,
which must be a day. A bundle that is not JSON is refused, and so is a
second bundle of a run already counted.

In `tests/test_model_evidence.py`, four authorizations that do not grant
OD-1, a bundle that is not JSON, and two bundles of one run are each
required to be refused. All six fail at 238e1aa. The tests' own bundle
counts as before, at 238e1aa and here.

**Mutations.** The registry's entries live in `inference_gateway`, whose
suites include `tests/test_model_evidence.py`. ME1 lost its anchor when
the authorization came to be read in its form, and is re-anchored with
its intent kept: an unauthorized run counts. Added:

- ME3: any text naming OD-1 authorizes;
- ME4: an authorization dated on no day authorizes;
- ME5: a bundle that is not JSON raises;
- ME6: one run counts twice.

**Mutation runs.** On this pass's code, `inference_gateway`, which holds
the registry's entries, was run whole: 97 of 97 killed in 15 minutes and
19 seconds. Each of ME3 to ME6 was killed by a test written for it, and
ME1 by the test that held it before. No other spec holds an entry on the
file or runs its tests. None was stopped by the harness's bound, and the
sources were restored byte-identical after the spec, verified by
re-hashing.

**Read.** At 238e1aa: `tools/model_evidence.py` and
`tests/test_model_evidence.py`, in full; of
`tools/mutations/inference_gateway.json`, its title, note, suites, and
ME1 and ME2.

Each of this pass's changes was written and reviewed as a diff.

**What is not established.**

- Whether the owner granted OD-1 on the day a bundle names: this
  repository holds no record of the grant to check it against.

### Stage 5, fortieth pass: every durable action found, and coverage counted where the reader consults it (AUD-132)

The risk-ordered reading goes on to the identity inventory: the check that
every durable action carries a classification of who it names, and the
measurement of which actions the second reader dispatches on. It found
AUD-132.

Hosted CI at 4a64644, the thirty-ninth pass's commit, was running when
these records were written: 18 of its 42 check runs had completed by
18:42 UTC on 8 December, each passed. At 238e1aa, the thirty-eighth's, 37
of 42 had completed by then, each passed. At 9193716, the
thirty-seventh's, all 44 completed and passed, read at 17:43, both runs
of the shard that failed at 7807fdc among them. Gate I is met at
9193716, as at 06da721 and 961077d, and not at 7807fdc; at 238e1aa and
4a64644 it is not claimed.

**AUD-132 (P3), fixed.** `tools/identity_inventory.py` checks that every
durable action in `agent_substrate` is classified in
`docs/identity_inventory.json`, and measures which of them
`reconstruct.py` dispatches on. Both halves read less than they said:

- a durable action was found only as a lone `ACT_X = "..."` at a
  module's top level. An action bound with an annotation, by a chained
  or unpacked assignment, in a class or a function, or spelt out as a
  literal at the log write was no action to it, and the check that every
  durable action is classified passed with the action unclassified;
- a log write whose action could not be read was not mentioned at all:
  a computed action, a constant not called `ACT_`, or a reference to the
  write the authority walk could not follow;
- every set, list or tuple literal in the second reader counted as a
  dispatch, and every dict key, wherever it stood. An action named in a
  tuple of what the reader leaves alone, in a dict nobody looks up, or
  in a tuple handed to some call read as independently reconstructed.

Nothing in `agent_substrate` is written any of these ways: its 56
durable actions are module-level `ACT_` constants, its 61 log writes
name them, and the second reader compares each of the 56 against a
literal.

A durable action is now every `ACT_` name bound to a string anywhere in
the package, by any form of assignment, and every action a log write
spells as a literal. The writes are read through the authority
inventory's own walk, and one whose action is neither a string nor an
`ACT_` name bound to one is a problem. A literal counts as a dispatch
only where the reader consults it:

- written into a comparison;
- bound to a name a comparison consults;
- handed to `actions.classify` as its `mine`, which is how
  `_AUTHORITY_ACTIONS` is consulted;
- the key of a dict looked up by key.

The package's parse is cached by what its files hold, so an edited file
is read again. Without the cache the stricter reading took the
inventory's 40 tests from 20.5 seconds to 81; with it they took 5.1, and
the 69 now there take 5.7.

On the package as it is, nothing moves: 56 durable actions, 56
dispatched, no problem reported.

In `tests/test_identity_inventory.py`, seventeen cases are each required
to be found, refused, or read as mentioned:

- six forms of a durable action, each planted alone;
- four log writes whose action cannot be read;
- seven readers that only list an action.

All seventeen fail at 4a64644. Four further checks hold at 4a64644 and
here:

- nine shapes in which the reader does consult a collection still count;
- the form always read is reported by the same planting;
- a write through an `ACT_` constant is read;
- an edited module is read again.

**Mutations.** I3, I4, I12 and I13 lost their anchors when the code they
attacked was replaced, and are re-anchored with their intent kept. I14
to I37 are added:

- the binding forms (I14 to I18): an annotated binding, the second
  target of a chained assignment, an unpacked tuple, an attribute, and
  constants read at module level only;
- the writes (I19 to I24): a literal action passed over or left unread,
  any name read as an `ACT_` constant, a write the walk cannot follow
  read as read, an unreadable write not reported, and no write ever
  unreadable;
- the parse held by where the package is rather than what it holds
  (I25);
- the consulting rule (I26 to I37). Mutants that stop a consulted literal
  counting: `frozenset({...})` or `|` holding nothing, a collection
  consulted by a bare name only, a union in the test consulting neither
  side, `classify`'s `mine` ignored, `.get` and indexing not consulting,
  a compared name not consulted, and a collection written into the test
  holding nothing. Mutants that make an unconsulted literal count: a
  lookup by key matching a tuple's elements, a dict written to read as
  looked up, and every bound collection counted, which is the defect
  itself.

**Mutation runs.** On this pass's code, `identity_inventory`, which holds
every entry on the file and is the only spec whose suite runs its tests,
was run whole: 37 of 37 killed in 3 minutes and 47 seconds. Of I14 to
I37, twenty-one were killed first by a test written for them, and I32,
I36 and I37 first by tests that held the measurement before. I3, I4, I12
and I13 were killed by the tests that held them before. None was stopped
by the harness's bound, and the sources were restored byte-identical
after the spec, verified by re-hashing.

**Read.** At 4a64644:

- `tools/identity_inventory.py`, `tests/test_identity_inventory.py` and
  `tools/mutations/identity_inventory.json`, in full;
- of `tools/authority_inventory.py`, its walker and `scan` again;
- of `agent_substrate/actions.py`, `classify` and `require_known`;
- of `agent_substrate/reconstruct.py`, the comparisons, bound collections
  and dict literals the measurement reads, surveyed by script, and the
  comment above `_bound_promotion_refusal` on how the measurement reads
  it, which stays true.

Each of this pass's changes was written and reviewed as a diff.

**What is not established.**

- Whether each classification in `docs/identity_inventory.json` is
  right: the checker holds the table to the code, and the judgement in
  it is not reviewed here.
- A constant is read by its name across the package. A module that
  rebinds an `ACT_` name another binds to a string, and writes through it
  something computed, is read as the string.
- A dispatch made through a helper other than `actions.classify`, a
  `match` statement, or a vocabulary passed as an argument is not
  counted. That understates coverage, so the inventory's checks fail
  rather than pass.

### Stage 5, forty-first pass: the dependency inventory measured, and every import checked as it runs (AUD-133, AUD-134)

The risk-ordered reading goes on to the check that every package the tree
imports is declared in a group that ships it, D-2026-74's guard, and the
dependency inventory it regenerates. It found AUD-133 and AUD-134.

Hosted CI at e7188c8, the fortieth pass's commit, was running when these
records were written: 7 of its 42 check runs had completed by 20:03 UTC
on 8 December, each passed. At 4a64644, the thirty-ninth's, 30 of 42 had
completed by then, each passed. At 238e1aa, the thirty-eighth's, all 44
completed and passed, read at 19:03, and every workflow run passed on its
first attempt. Gate I is met at 238e1aa, as at 06da721, 961077d and
9193716, and not at 7807fdc; at 4a64644 and e7188c8 it is not claimed.

**AUD-133 (P3), fixed.** `tools/dependency_declarations.py` regenerates
`docs/dependency_inventory.json` from `pyproject.toml`, `uv.lock` and the
imports it measures. It refuses a committed inventory that differs from
the regeneration. Each entry's `use`, the files that import the package,
was measured only when the entry was first written: `build_inventory`
took it from the previous inventory whenever there was one. So the check
rebuilt the column from the file it was checking. At e7188c8 three of
the sixteen entries were stale:

- pyyaml's named one test, while `tools/workflow_contract.py` imports it
  too;
- pytest's counted 107 files, where 187 import it;
- hypothesis's counted 9, where 23 do.

The use is now measured on every build. What somebody decided is still
carried: the reason, the behaviour sensitivity, the version authority.
The inventory is regenerated by its own tool, which changes those three
uses and nothing else.

**AUD-134 (P3), fixed.** The check requires every import that runs at
module import time to come from a package a bare `uv sync` installs, and
every other import to be declared somewhere. Three readings were looser
than that rule:

- an import under a `try` whose handler re-raises the failure, raises
  another, or exits was read as optional. The module still fails to
  import without the package, but the package needed only to be declared
  somewhere;
- a file the scan could not read or parse was skipped without a word,
  so its imports went unchecked;
- any directory named anywhere in the tree made an import of that name
  local, and a local import is not checked. Eighteen names came only
  from directories holding no Python: documentation, data, workflows.

None of the three occurs in the tree today.

The first handler that catches the failure now decides, as it does when
the import runs. It guards only if it neither raises nor calls an exit,
and a raise inside a function it merely defines does not count. A file
the check cannot read or parse is reported with its error. Only a `.py`
stem, or a directory on the way to one, makes a name local. On the tree
as it is nothing moves: 332 third-party imports, each declared where it
is needed.

In `tests/test_dependency_declarations.py`, fourteen cases fail at
e7188c8:

- for AUD-133, the use measured whatever the previous inventory says;
- for AUD-134, six handlers that raise or exit and a bare `except` that
  re-raises, each making the import an import-time one;
- an import under a re-raising guard refused by the check;
- a file that does not parse, one that is not UTF-8, and one that is
  missing, each reported;
- a package beside a directory of its name that holds no Python,
  checked;
- only Python making a name local.

Three controls hold at e7188c8 and here:

- the recorded judgements are still carried;
- a raise inside a function the handler defines does not end it;
- the first catching handler decides.

**Mutations.** DD1 to DD8 keep their anchors. DD9 to DD15 are added:

- a bare `except` or an `except ImportError` that re-raises still
  guarding (DD9, DD10);
- an exiting call read as no end (DD11);
- a raise in a nested `def` read as the handler's (DD12);
- an unreadable file skipped (DD13);
- any directory making a name local (DD14);
- the use column carried (DD15).

**Mutation runs.** On this pass's code, `dependency_declarations`, which
holds every entry on the file and is the only spec whose suite runs its
tests, was run whole: 15 of 15 killed in 6 minutes. Each of DD9 to DD15
was killed first by a test written for it, and DD1 to DD8 by the tests
that held them before. None was stopped by the harness's bound, and the
sources were restored byte-identical after the spec, verified by
re-hashing.

**Read.** At e7188c8:

- `tools/dependency_declarations.py`,
  `tests/test_dependency_declarations.py`,
  `tools/mutations/dependency_declarations.json` and
  `docs/dependency_inventory.json`, in full;
- every guarded import in the tree, every file the scan reads, and
  every name the old rule made local, surveyed by script.

Each of this pass's changes was written and reviewed as a diff.

**What is not established.**

- Whether the recorded reasons are right: they are judgements, carried as
  written. pyyaml's still says the workflow-contract tests import it,
  which is true and no longer all. jax, jaxlib and ml-dtypes record no
  reason, and no package's behaviour sensitivity has been assessed.
- A handler that raises on only some path is read as raising. An
  `except*` guard is read as no guard, and an import under
  `if TYPE_CHECKING` as an import-time one. Each of these fails closed.
- A directory on the way to a `.py` file makes its name local wherever
  it sits. An import by string (`importlib`) is not read at all, as the
  tool says.

### Stage 5, forty-second pass: a test credited to the files it names (AUD-135)

The risk-ordered reading goes on to the PR inventory, the derived
document that rates every tracked file and lists the tests, mutation
specifications and findings that bear on it. It found AUD-135.

Hosted CI at c83e264, the forty-first pass's commit, was running when
these records were written: 13 of its 42 check runs had completed by
21:21 UTC on 8 December, and 26 by 22:39, each passed. At e7188c8, the
fortieth's, all 44 completed and passed, read at 22:16, and every
workflow run passed on its first attempt. Gate I is met at e7188c8, as
at 06da721, 961077d, 9193716, 238e1aa and 4a64644, and not at 7807fdc;
at c83e264 it is not claimed.

**AUD-135 (P3), fixed.** `tools/pr_inventory.py` derives
`docs/security/pr17_inventory.json`. It credited a test to a file when
the file's path, dotted module name or bare import appeared anywhere in
the test's text, as characters, and a longer name counted:

- a test of `agent_substrate.evidence_terms` was listed as a test of
  `agent_substrate/evidence.py`;
- one of `agent_substrate.memory_trust` as a test of
  `agent_substrate/memory.py`;
- one of `scientific.models` as a test of `scientific/model.py`.

At c83e264 thirty-one credits rested on nothing else, three of them on
files rated HIGH. No file lost every credit, so the list of HIGH and
CRITICAL Python files that no test names is unchanged.

A name now counts only where it is whole: not run on into a longer
name, and not the tail of a longer dotted one. An attribute of the name,
or a path through it, still counts, and so does an import of the module
however it is spelt. The inventory is re-derived by its tool: thirty-one
credits go, and none is added.

In `tests/test_security_findings.py`, four planted tests that name only a
longer name are each required to earn no credit; all four fail at
c83e264. Six that do name the file, each way the column reads a name,
earn it, at c83e264 and here. The planted names are fictional, because
this file is itself a test the column reads: a real module named in it
would be credited with it, and an earlier draft of these tests did just
that, adding seven false credits.

**Mutations.** The tool had no mutation specification, so one is added,
`tools/mutations/pr_inventory.json`, run by
`tests/test_security_findings.py`:

- a name running on into a longer one (PI1);
- a name as the tail of a longer one (PI2);
- any occurrence of the characters counting, the rule replaced (PI3);
- an import earning no credit (PI4).

The workflow's shard matrix is generated, so its block in
`.github/workflows/agent-substrate.yml` is re-emitted by
`tools/mutation_shards.py --emit` for the specs now on disk, and held
there by `--check`. The workflow contract then refused the tree, rightly:
a tool that carries a mutation specification must also be run by the
workflow against the real tree, or its tests go on passing while its
verdict is never taken. The check needs the default-branch commit the
inventory names, which only the full-suite job's history holds, so a
step there now runs `tools/pr_inventory.py check`. The completion
matrix's R51, which states how many specifications run in CI, says 150 in
the same commit, as its test requires of the commit that adds one; the
first full run of this pass's gates failed on exactly that, and ran again
once it said so. The audit's ledger lists the new specification among the
audit's own files.

**Mutation runs.** On this pass's code, `pr_inventory`, the new
specification and the only one whose suite runs the file's tests, was
run whole: 4 of 4 killed in 50 seconds. PI2 was killed first by a test
written for it. PI1, PI3 and PI4 were killed first by the test that
holds the committed inventory to its derivation: PI1 and PI3 credit
again what this pass took away, and PI4 drops credits that only an
import earns. None was stopped by the harness's bound, and the sources
were restored byte-identical after the spec, verified by re-hashing.

**Read.** At c83e264:

- `tools/pr_inventory.py` and `tests/test_security_findings.py`, in full;
- every test credit of the committed inventory, re-derived under the
  whole-name rule and compared, surveyed by script;
- of `tools/mutation_shards.py`, the plan, the emitted block and the
  workflow check.

Each of this pass's changes was written and reviewed as a diff.

**What is not established.**

- Naming is still read from text. A test that names a file in a comment
  or a string is credited with it, as the inventory's label says.
- A package's `__init__.py` is named by the bare package name, which
  prose can carry.
- The risk ratings and trust boundaries are the tool's ordered rules, a
  judgement this pass did not review.

### Stage 5, forty-third pass: a large model claimed only on its own counted size (AUD-136)

The risk-ordered reading has now reviewed every file the PR inventory
rates CRITICAL or HIGH, in full or in part. It goes on to the module that
states what may be said about a learned model, and so stands between the
repository and a claim that a large model was trained. It found AUD-136.

Hosted CI at 0620231, the forty-second pass's commit, was running when
these records were written: 18 of its 42 check runs had completed by
00:06 UTC on 9 December, each passed. At c83e264, the forty-first's, 43
of 44 had completed by then, each passed, the last aggregate queued.
Gate I is met at e7188c8, as at 06da721, 961077d, 9193716, 238e1aa and
4a64644, and not at 7807fdc; at c83e264 and 0620231 it is not claimed.

**AUD-136 (P3), fixed.** `scientific_ai/neural/claims.py` holds each
claim about a learned model only on evidence bound by digest to it.
`LARGE_MODEL_TRAINED` is a completed training run of a subject of at
least a billion parameters. It took the subject's size from the training
manifest's own `parameter_count` whenever no model manifest re-derived
the subject's configuration:

- a training manifest bound to an unknown configuration and saying two
  billion passed every check on it and made the claim hold, with the
  reason "a completed training run of this 2000000000-parameter
  configuration";
- with the configuration at hand, a run whose own count was another
  number still counted as a run of the subject. A manifest of 431,784
  parameters, bound to the flagship's digest, made the flagship trained,
  and large.

No such manifest exists. The development run's count is its
configuration's, and nothing trained the flagship.

The subject's trainable parameters are now counted from its
configuration when a model manifest re-derives it, and only the runs
whose own count is that number are kept. The claim holds only on that
count. With no configuration it does not hold, and its reason says that
nothing says how large the subject is. The committed claims are
unchanged, and `tools/neural.py verify` holds on them.

In `tests/test_neural_meta.py`, the planted two-billion manifest and the
flagship's 431,784-parameter run are each required to make no such
claim; both fail at 0620231. Two controls hold at 0620231 and here:
the flagship, counted from its configuration and run at its own count,
is a large model trained; and the development model, counted the same
way, is trained and is not large.

**Mutations.** The claims' entries live in `neural_authority`. NU6, the
threshold ignored, lost its anchor when the size came to be counted, and
is re-anchored with its intent kept. Added:

- NU26: a training manifest says how large its subject is;
- NU27: a run of other parameters trains the subject.

NU4, a run of any configuration training the subject, survived the first
run of the spec on this pass's code. With the configuration at hand, a
run's own count is now held to the subject's as well, so the flagship
tests that used to kill NU4 no longer told it apart. A test with no
configuration at hand, where a run of another digest trains nothing,
now kills it. The test holds at 0620231 and here.

**Mutation runs.** On this pass's code, the two specifications that
mutate the claims were each run whole. `neural_authority`, which runs
their tests, killed 25 of 25 in 7 minutes and 8 seconds, and
`claim_hygiene` 10 of 10 in 29 seconds. NU26 and NU27 were each killed
first by a test written for it, NU6 by the development control, and NU4
by the test added when it survived. None was stopped by the harness's
bound, and the sources were restored byte-identical after each spec,
verified by re-hashing.

**Read.** At 0620231: `scientific_ai/neural/claims.py` and
`tests/test_neural_meta.py`, in full; of
`tools/mutations/neural_authority.json`, its title, note, suites and NU4
to NU8.

Each of this pass's changes was written and reviewed as a diff.

**What is not established.**

- With no configuration, `DEVELOPMENT_MODEL_TRAINED` still holds on a
  training manifest's digest binding alone, as the claim table states.
- A family member's run is not held to the member's count, which the
  evaluation does not have.
- Whether a manifest describes a run that happened is not something a
  digest can say.


### Stage 5, forty-fourth pass: distributed validation read only as the claims read it (AUD-137)

The risk-ordered reading goes on from the claims about a learned model to
the status derived beside them, which `SCIENTIFIC_AI_STATUS.md` renders
and which says whether distributed execution was validated, in software
or on hardware. It found AUD-137.

Hosted CI at 66701fb, the forty-third pass's commit, was running when
these records were written: 10 of its 42 check runs had completed by
01:21 UTC on 9 December, each passed. At 0620231, the forty-second's, 32
of 42 had completed by then, each passed; its new full-suite step, the PR
inventory check, had passed in both full-suite jobs. At c83e264, the
forty-first's, all 44 completed and passed, read at 00:25, and every
workflow run passed on its first attempt. Gate I is met at c83e264, as at
06da721, 961077d, 9193716, 238e1aa, 4a64644 and e7188c8, and not at
7807fdc; at 0620231 and 66701fb it is not claimed.

**AUD-137 (P3), fixed.** `scientific_ai/neural/status.py` and
`scientific_ai/neural/claims.py` both read the distributed report, and
read it differently. The claims hold `DISTRIBUTED_SOFTWARE_READY` and
`DISTRIBUTED_HARDWARE_VALIDATED` only where the result is PASS and every
check passed. The status read the result alone:

- on a profile that is not simulated, with `hardware_executed` true, it
  said hardware VALIDATED;
- on a simulated profile it said, for the committed profile,
  `SIMULATED_MULTI_DEVICE PATHS VALIDATED`.

Nothing ties a report's result to its checks: the report's schema check
reads only its keys. The committed report given a hardware profile and a
failed check, or no checks at all, was called validated hardware by the
status while the claims refused it. Given a simulated profile, the status
called its software paths validated.

The committed report is simulated, and every check in it passed. The
writer in `tools/neural.py` derives the result from the checks, so no
committed status ever said this.

The rule is now stated once, as `distributed_passed()` in the claims
module: the result is PASS, the checks are a non-empty list, and every
check passed. The claims and the status both read it. Where it does not
hold, the status says NOT_VALIDATED for software and for hardware. Where
it holds, the status reads as before. The committed status and its
rendering are unchanged, and `tools/neural.py verify` holds on them.

In `tests/test_claim_hygiene.py`, the report spoiled each way on each
profile validates nothing, in the claims and in the status; all four
cases fail at 66701fb. A control holds at 66701fb and here: the same
report on a hardware profile, every check passed, validates hardware.

**Mutations.** The status's and the distributed claims' entries live in
`claim_hygiene`. CH11, hardware validated without the hardware condition,
lost its anchor when the line came to read the rule, and is re-anchored
with its intent kept. Added:

- CH21: the status reads the result alone;
- CH22: the status's software verdict echoes the result;
- CH23: the rule ignores a failed check;
- CH24: the rule takes no checks for every check passed.

**Mutation runs.** On this pass's code, the two specifications that
mutate the status and the claims were each run whole. `claim_hygiene`,
which runs the status's tests, killed 14 of 14 in 35 seconds, and
`neural_authority` 25 of 25 in 7 minutes and 36 seconds. CH21, CH22 and
CH23 were each killed first by the failed-check case on a hardware
profile, CH24 by the no-check case, and CH11, re-anchored, by the
existing test of a simulated run. None was stopped by the harness's
bound, and the sources were restored byte-identical after each spec,
verified by re-hashing.

**Read.** At 66701fb:

- in full: `scientific_ai/neural/status.py`,
  `tests/test_claim_hygiene.py` and `tools/mutations/claim_hygiene.json`;
- in full again: `scientific_ai/neural/claims.py`, whose entry was bound to
  a blob this pass changes;
- in part, of `tools/neural.py`: the distributed check, `cmd_distributed`
  and `_distributed_inner`, and verify's checks on the status.

Each of this pass's changes was written and reviewed as a diff.

**What is not established.**

- The report's schema check still reads only its keys. A report whose
  result disagrees with its checks is not refused as a document; it is
  only credited with nothing.
- Whether a report's checks describe a run that happened, on the devices
  it names, is not something the status or the claims can say.


### Stage 5, forty-fifth pass: what verify derives again (AUD-138)

The risk-ordered reading goes on from the status and the claims to the
tool that writes the learned-model evidence and verifies it,
`tools/neural.py`, whose `verify` is the CI step that re-derives what can
be re-derived and compares it with what is committed. It found AUD-138.

Hosted CI at 8da72a5, the forty-fourth pass's commit, was running when
these records were written: 15 of its 42 check runs had completed by
02:37 UTC on 9 December, each passed. At 66701fb, the forty-third's, 30
of 42 had completed by then, each passed. At 0620231, the forty-second's,
all 44 completed and passed, read at 01:56, and every workflow run passed
on its first attempt. Gate I is met at 0620231, as at 06da721, 961077d,
9193716, 238e1aa, 4a64644, e7188c8 and c83e264, and not at 7807fdc; at
66701fb and 8da72a5 it is not claimed.

**AUD-138 (P3), fixed.** `verify` left three documents underived:

- **The family table.** The status's scale ladder is rendered from
  `docs/neural/architecture_family.json`: each rung's meta validation, and
  whether it was trained. `verify` never derived the table again. A rung
  no run trained, said to be trained, reached `SCIENTIFIC_AI_STATUS.md`
  with the status restated over it, and `verify` passed.
- **The meta reports.** The claims read each meta report's trace,
  routing, guard and refusal. `verify` held the flagship's report to its
  counts and result alone, and the development member's not at all. A
  report whose forward pass resolved to a shape its configuration does not
  give still meta-validated the architecture, its model manifest's claim
  status re-derived over it, and `verify` passed, for either model.
- **The trained flags.** `architecture` wrote them by hand: the
  development member trained, every rung not, whatever the evidence held.

The committed documents follow from a fresh derivation: the family table
whole, and each meta report but for what the host measures. No committed
status ever said more than the evidence.

The family table is now derived in one function, `family_document()`,
which `architecture` writes and `verify` derives again and compares whole.
Each row's trained flag is the `DEVELOPMENT_MODEL_TRAINED` claim, in
SUBJECT scope, that its own model manifest carries. `verify` holds both
meta reports to a fresh validation, leaving out only what the host
measures: the framework versions, the live arrays and bytes, and the peak
resident growth. `verify` holds on the committed evidence, and takes about
four seconds more.

In `tests/test_neural_evidence.py`, three cases plant a document, re-derive
what follows from it as the tool's own commands would, and run `verify`:
the family table, and the development and the flagship meta reports. A
fourth runs `architecture` over evidence holding no run of the development
member and a completed run of the 50m rung at its own count. All four fail
at 8da72a5.

**Mutations.** No specification ran these tests, so this pass adds
`neural_evidence`, whose suite is `tests/test_neural_evidence.py`:

- NE1: the family table is not derived again;
- NE2 and NE3: the development or the flagship meta report is not compared;
- NE4: the trace is left out of the comparison, as if the host measured it;
- NE5: the development member is trained by hand;
- NE6: every rung is untrained by hand.

The workflow's shard block is regenerated by `tools/mutation_shards.py
--emit` for the 151 specifications now on disk, and R51 of the completion
matrix counts 151, as its test requires. The specification is named the
audit's own in the ledger.

**Mutation runs.** On this pass's code, the new specification and the
one that mutates the status's sources in `tools/neural.py` were each run
whole. `neural_evidence` killed 6 of 6 in 4 minutes and 13 seconds, and
`claim_hygiene` 14 of 14 in 35 seconds. NE1, NE2, NE3, NE5 and NE6 were
each killed first by the test written for it; NE4 by the development
member's planted meta report. None was stopped by the harness's bound,
and the sources were restored byte-identical after each spec, verified by
re-hashing.

**Read.** At 8da72a5:

- in full: `tools/neural.py`, the parts the forty-fourth pass had not read
  among them; `tests/test_neural_evidence.py`;
  `scientific_ai/neural/family.py`, `documents.py`, `manifests.py` and
  `model/meta.py`, in which no defect was found;
- checked against a fresh derivation: the family table and both meta
  reports.

Each of this pass's changes was written and reviewed as a diff.

**What is not established.**

- What the host measures is not compared. A report whose guard numbers
  were edited passes as long as its verdict stands; the verdict, which the
  claims read, is compared.
- Whether the evidence the trained flags are derived from describes runs
  that happened is not something a digest can say.


### Stage 5, forty-sixth pass: a checkpoint's optimizer half held to the configuration (AUD-139)

The risk-ordered reading goes on from the tool that verifies the
learned-model evidence to the reader of the checkpoints it reloads,
`scientific_ai/neural/model/checkpoint.py`, which reads a checkpoint
strictly because a checkpoint is input. It found AUD-139.

Hosted CI at 27e95ec, the forty-fifth pass's commit, was running when
these records were written: 5 of its check runs had completed by 03:52
UTC on 9 December, each passed. At 8da72a5, the forty-fourth's, 28 of 42
had completed by then, each passed. At 66701fb, the forty-third's, all 44
completed and passed, read at 03:35, and every workflow run passed on its
first attempt. Gate I is met at 66701fb, as at 06da721, 961077d, 9193716,
238e1aa, 4a64644, e7188c8, c83e264 and 0620231, and not at 7807fdc; at
8da72a5 and 27e95ec it is not claimed.

**AUD-139 (P3), fixed.** `load()` refuses a file whose parameter and
buffer tensors are not exactly the configuration's: a missing tensor, an
extra tensor, a different shape or dtype. Tensors under `opt/` were left
out of that comparison and examined nowhere else:

- a checkpoint carrying a stray tensor under `opt/` loaded;
- with the optimizer state asked for, as an exact resume asks for it, a
  moment of another shape loaded as it stood, and one in float64 was cast
  to float32 unremarked;
- a missing moment surfaced as a `KeyError`, and a step of the wrong shape
  as a `TypeError`, not as a refusal.

The pipeline resumes only from a checkpoint it has just written, whose
bytes it pins by digest, so no committed run met any of this.

`load()` now holds the tensors under `opt/`, where a checkpoint has any,
to the configuration. They must be exactly a first and a second moment
per parameter, each its parameter's shape in float32, and a step that is
a 0-d int64. Anything else is refused with a `CheckpointError` before a
tree is built. The pipeline's own checkpoints load as before: the
training tests, which resume from one, pass.

In `tests/test_neural_provenance.py`, beside the loader's own tests, the
stray tensor and four bent optimizer states are each required to be
refused; all five fail at 27e95ec. A control holds at 27e95ec and here:
a whole optimizer state loads, with the state or without it.

**Mutations.** The loader's entries live in `neural_authority`. Added:

- NU28: the optimizer half is never examined;
- NU29: its tensor set is not compared;
- NU30: a tensor of any shape is accepted;
- NU31: a tensor of any dtype is accepted.

**Mutation runs.** On this pass's code, `neural_authority`, which runs
the loader's tests, was run whole: it killed 29 of 29 in 9 minutes and 18
seconds. NU28 and NU29 were each killed first by the stray tensor's test,
NU30 and NU31 by the bent optimizer states'. None was stopped by the
harness's bound, and the sources were restored byte-identical after the
spec, verified by re-hashing.

**Read.** At 27e95ec:

- in full: `scientific_ai/neural/model/checkpoint.py` and
  `tests/test_neural_provenance.py`;
- in full, no defect found in either: `tools/neural_ledger.py`, read for
  the forty-fifth pass's question, and
  `scientific_ai/neural/model/pipeline.py`, read for how a checkpoint is
  resumed.

Each of this pass's changes was written and reviewed as a diff.

**What is not established.**

- The values in an optimizer state are not checked. A whole state of the
  right shapes with other numbers in it loads, as a parameter tensor with
  other numbers does; what binds the bytes is the digest the manifest
  records.


### Stage 5, forty-seventh pass: the dataset manifest held to what its samples give (AUD-140)

The risk-ordered reading goes on from the checkpoints to the data the
development model was trained and evaluated on:
`scientific_ai/neural/datasets.py` and the dataset manifest the pipeline
writes from it. It found AUD-140.

Hosted CI at f03ff0f, the forty-sixth pass's commit, was running when
these records were written: 17 of its 42 check runs had completed by
05:09 UTC on 9 December, each passed. At 27e95ec, the forty-fifth's, 29
of 42 had completed by then, each passed; at 8da72a5, the forty-fourth's,
43 of 44, each passed, the last aggregate queued. Gate I is met at
66701fb, as at 06da721, 961077d, 9193716, 238e1aa, 4a64644, e7188c8,
c83e264 and 0620231, and not at 7807fdc; at 8da72a5, 27e95ec and f03ff0f
it is not claimed.

**AUD-140 (P3), fixed.** The dataset manifest states what its samples
decide:

- the sample count, and the split counts the status renders;
- the splits' digests and the schemas;
- the normalisation statistics fitted on the training split, which the
  training and the evaluation read;
- the leakage report and the provenance digest.

`verify` loaded the samples and checked that their bytes and their
content digest were the manifest's. It derived none of the rest again. A
manifest stating split counts the samples do not have reached
`SCIENTIFIC_AI_STATUS.md`, with the status restated over it, and `verify`
passed. So did a leakage report with its OOD-disjointness check dropped.

The committed manifest follows from its samples: every derivable field
equals a fresh derivation.

Those fields are now derived in one function,
`pipeline.dataset_derived()`. `dataset_manifest()` builds the manifest
from it, and `verify` runs it again over the committed samples, naming
every field that differs. That also runs the sample checks over every
committed sample: each sample's inputs and targets hash to the digests
its provenance records. `verify` holds on the committed manifest.

In `tests/test_neural_evidence.py`, a manifest with moved split counts and
one with a check dropped from its leakage report are each planted, the
status is restated over them, and `verify` is run. Both cases fail at
f03ff0f.

**Mutations.** In `neural_evidence`:

- NE7: the manifest is held to its digest alone;
- NE8: the leakage report is not compared;
- NE9: the split counts are not compared.

**Mutation runs.** On this pass's code, the specification that runs the
verifier's tests and the one that mutates the pipeline were each run
whole. `neural_evidence` killed 9 of 9 in 7 minutes and 6 seconds, and
`neural_training` 7 of 7 in 5 minutes and 5 seconds. NE7 and NE9 were
each killed first by the moved split counts, NE8 by the dropped leakage
check. None was stopped by the harness's bound, and the sources were
restored byte-identical after each spec, verified by re-hashing. The runs
were made before the workflow's generated shard block was regenerated
for the nine entries, which neither suite reads; every source and test
they cover is byte-identical to this commit's.

**Read.** At f03ff0f, in full: `scientific_ai/neural/datasets.py` and
`scientific_ai/neural/model/evaluate.py`, in neither of which a defect was
found. The dataset manifest and the samples were checked against a fresh
derivation.

Each of this pass's changes was written and reviewed as a diff.

**What is not established.**

- What the manifest states of the samples' generation -- the design, the
  seeds, the source commit, the rejections -- is not derivable from the
  samples and is not compared.


### Stage 5, forty-eighth pass: the audit ledger's regenerated files named where they are (AUD-141)

Reading what `tools/neural.py status` writes against the ledger's entries
for it found a defect in the audit's own instrument: AUD-141.

Hosted CI at 86e6857, the forty-seventh pass's commit, was running when
these records were written: 4 of its 42 check runs had completed by 06:21
UTC on 9 December, each passed. At f03ff0f, the forty-sixth's, 27 of 42
had completed by then, each passed; at 27e95ec, the forty-fifth's, 42 of
43, each passed, the last running. At 8da72a5, the forty-fourth's, all 44
completed and passed, read at 06:01, and every workflow run passed on its
first attempt. Gate I is met at 8da72a5, as at 06da721, 961077d, 9193716,
238e1aa, 4a64644, e7188c8, c83e264, 0620231 and 66701fb, and not at
7807fdc; at 27e95ec, f03ff0f and 86e6857 it is not claimed.

**AUD-141 (P3), fixed.** `tools/audit_ledger.py` takes the files in
`DERIVED` as regenerated on every change to the tree. No disposition binds
to their content, and only `CHECKED_GENERATED`, naming the generator and
its check, may be said of them.

Its entry for the learned-model status named
`docs/neural/evidence/current_status.json`, a path no commit has held.
`tools/neural.py status` writes `docs/neural/current_status.json`. So the
status's JSON was taken for a file a disposition binds, and the entry
named nothing. Nothing checked that a file the ledger takes as
regenerated is one the tree tracks.

`DERIVED` now names `docs/neural/current_status.json`. A test in
`tests/test_audit_ledger.py` holds every `DERIVED` path to git's list of
tracked files; it fails at 86e6857.

The status JSON and `SCIENTIFIC_AI_STATUS.md` are now `CHECKED_GENERATED`:
`tools/neural.py verify` re-derives both from the committed evidence and
compares them. Their generator and its status builder were each read in
full on their own entries.

**Mutations.** No specification covered the ledger, so this pass adds
`audit_ledger`, whose suite is `tests/test_audit_ledger.py`:

- AL1: the path that named nothing, restored;
- AL2: a regenerated file takes a status bound to its content.

A tool that carries a specification must be run directly by the
workflow, so the full-suite job, whose history holds the merge base the
ledger is derived against, now runs `tools/audit_ledger.py check`. The
shard block is regenerated for the 152 specifications on disk, and R51
counts 152.

**Mutation runs.** On this pass's tree, `audit_ledger` was run whole, with
the tree staged, as its suite's check of the committed ledger against git
requires: it killed 2 of 2 in 18 seconds. AL1 was killed first by the new
test that every regenerated file is tracked, and AL2 by the test that a
regenerated file cannot take a status bound to its content. Neither was
stopped by the harness's bound, and the sources were restored
byte-identical, verified by re-hashing. The run was made on the records
as first built, this paragraph then provisional; the spec was run again on
the final tree, with the same result.

**Read.** At 86e6857: what `tools/neural.py status` writes, against
`DERIVED` and the ledger's entries.

Each of this pass's changes was written and reviewed as a diff. The
ledger and its tests are the audit's own writing, and are not
independently reviewed.

**What is not established.**

- That a file the ledger takes as regenerated is regenerated by the
  generator it names is the generator's own check, run in CI, not the
  ledger's.


### Stage 5, forty-ninth pass: the model manifests held whole to their configurations, and the package's account of its own boundary (AUD-142, AUD-143)

The risk-ordered reading goes on through the learned-model package: what
the status renders from the model manifests, against what `verify` holds
them to, and the package's own account of itself, against its imports and
the test it names. It found AUD-142 and AUD-143.

Hosted CI at 6f9eeed, the forty-eighth pass's commit, was running when
these records were written: 20 of its 42 check runs had completed by 08:22
UTC on 9 December, each passed. At 86e6857, the forty-seventh's, 36 of 42
had completed by then, each passed; at f03ff0f, the forty-sixth's, 43 of
44, each passed, the last queued. At 27e95ec, the forty-fifth's, all 44
completed and passed, read at 07:56, and every workflow run passed on its
first attempt. Gate I is met at 27e95ec, as at 06da721, 961077d, 9193716,
238e1aa, 4a64644, e7188c8, c83e264, 0620231, 66701fb and 8da72a5, and not
at 7807fdc; at f03ff0f, 86e6857 and 6f9eeed it is not claimed.

**AUD-142 (P3), fixed.** Each model manifest states what its
configuration gives:

- the configuration, and its layer, head and expert counts;
- the parameter counts, in total and by component;
- the active parameters per token and the routing profiles;
- the precision and memory estimates.

The status renders them: the flagship's structure, counts and estimates,
and the development member's counts and structure. `verify` built each
manifest afresh from its configuration and compared the claim status
alone. For the flagship it also compared the configuration digest and the
parameter accounting.

A flagship manifest stating one more layer than its configuration has
reached `SCIENTIFIC_AI_STATUS.md`, with the status restated over it, and
`verify` passed. So did a development manifest stating one more trainable
parameter than its configuration gives. `tools/neural.py rederive` already
refused to re-derive a claim status over a manifest any other field of
which a fresh build would change.

The committed manifests are each what a fresh build of their
configuration gives. The fields a fresh build would change are now named
by one function, `manifest_moved()`. `rederive` applies it as before, and
`verify` now applies it to both committed manifests, naming every field
that differs. `verify` holds on the committed manifests.

In `tests/test_neural_evidence.py`, a flagship manifest with its layers
moved and a development manifest with its trainable parameters moved are
each planted, the status is restated over them, and `verify` is run. Both
cases fail at 6f9eeed.

**AUD-143 (P3), fixed.** `scientific_ai/__init__.py` said of the package:
"It does not know the agent substrate, and it imports no scientific model:
`tests/test_neural_boundary.py` fails if either is introduced."

- The development dataset's source,
  `scientific_ai/neural/source_surface_adsorption.py`, imports the
  governed runner and the catalog. At run time the catalog loads three
  scientific models' modules, among them the Langmuir-capture model the
  source runs.
- The boundary test refused an import of the agent substrate or of a
  retired module, and the retired vocabulary. Nothing in it read an import
  of a scientific model, so one added anywhere in the package passed.
- The sentence was written when the retired programme left the tree, in
  place of one the test did hold.

`scientific_ai/neural/__init__.py`, saying what is here and what each part
may import, named ten of the seventeen parts the package holds.

The docstring now says what holds. The package imports neither the agent
substrate nor a retired module. It runs one scientific model, in its
dataset source, through the governed runner after looking it up in the
catalog. No module of it imports a model's own module, and only that
source reaches the runner or the catalog.

The boundary test now holds that. It reads every import statement, every
name a from-import takes, and every `import_module` or `__import__` call
with a constant name, and a control shows it sees each form. The
docstring of `scientific_ai/neural` names every part, and a test holds
each package's list to the modules it holds.

The test of the docstring and the test of the list each fail at 6f9eeed.
The guard and its control pass there, since nothing in the package broke
the rule.

**Mutations.**

- In `neural_evidence`, attacking AUD-142's fix:
  - NE10: the flagship manifest held to its claim status alone;
  - NE11: the development manifest held to its claim status alone;
  - NE12: no field compared, in `verify` or in `rederive`.

  The spec has no measured weight, so its three new entries move the
  shard plan, and the workflow's generated block is regenerated.
- In `neural_authority`, whose suites include the boundary test,
  attacking AUD-143's fix:
  - NU32 to NU34: a model's module imported by a module of the package,
    by an import statement, by a from-import of the models package, and
    by a call;
  - NU35: the runner reached outside the dataset source;
  - NU36: the dataset source importing its model's module;
  - NU37: the docstring's old sentence;
  - NU38: a part left out of the package's list.

**Mutation runs.** On this pass's code, `neural_evidence` and
`neural_authority` were each run whole. `neural_evidence` killed 12 of 12
in 12 minutes and 50 seconds, and `neural_authority` 36 of 36 in 13 minutes
and 16 seconds.

- NE10 and NE12 were each killed first by the planted flagship manifest,
  and NE11 by the development one.
- NU32 to NU36 were killed by the test that the package reaches a model
  only through the runner, NU37 by the test of the docstring, and NU38 by
  the test of the package's list.

None was stopped by the harness's bound, and the sources were restored
byte-identical after each spec, verified by re-hashing. A first run of
`neural_evidence`, on the code before AUD-143's changes, also killed 12 of
12.

**Read.** In full:

- at 86e6857 and again at 6f9eeed: `scientific_ai/neural/constraints.py`,
  `ood.py`, `model/_jax.py` and `model/__init__.py`, with no defect found;
- at 6f9eeed: `scientific_ai/__init__.py` and
  `scientific_ai/neural/__init__.py`, where AUD-143 was found, and
  `tests/test_neural_boundary.py`;
- at 6f9eeed: `scientific_ai/neural/source_surface_adsorption.py`,
  `accounting.py`, `units.py` and `features.py`, with no defect found. A
  target of +inf would pass the dataset source's positivity check, but
  the target encoder refuses a non-finite value.

Both committed model manifests were checked against a fresh build.

Each of this pass's changes was written and reviewed as a diff.

**What is not established.**

- The source commit a model manifest names is taken from the manifest;
  that it was built at that commit is not derivable from the tree.
- An import whose module name is computed at run time is not read by the
  boundary test. The catalog itself loads every admitted model's module,
  by design.


### Stage 5, fiftieth pass: the context table, the master weights and the expert-parallel layer (AUD-144 to AUD-146)

The risk-ordered reading finishes the learned-model package: the
configuration and the token layout against the network that reads them,
the training step against the record it writes, and the expert-parallel
layer against the layer it stands in for. It found AUD-144, AUD-145 and
AUD-146, each latent: no member the repository builds or trains reaches
it.

Hosted CI at 2ab6f84, the forty-ninth pass's commit, was running when
these records were written: 13 of its 42 check runs had completed by 10:01
UTC on 9 December, each passed. At 6f9eeed, the forty-eighth's, 38 of 43
had completed by then, each passed. At 86e6857, the forty-seventh's, all
44 completed and passed, read at 09:22, and so they did at f03ff0f, the
forty-sixth's, read at 08:55, every workflow run passing on its first
attempt at each. Gate I is met at 86e6857 and f03ff0f, as at 06da721,
961077d, 9193716, 238e1aa, 4a64644, e7188c8, c83e264, 0620231, 66701fb,
8da72a5 and 27e95ec, and not at 7807fdc; at 6f9eeed and 2ab6f84 it is not
claimed.

**AUD-144 (P3), fixed.** The tokenizer writes each feature's context id as
its role's index in `tokens.CONTEXTS` (INPUT, CONDITION and two reserved
rows), and the network embeds it by a gather from a table of
`context_vocab_size` rows.

- `ModelConfig.validate` asked only that `context_vocab_size` be a
  positive int.
- A JAX gather past the end of a table is clamped to its last row, not
  refused: under JAX 0.11.2, the version `uv.lock` pins, a gather of id 3
  from a two-row table returned row 1. With a
  table of one row, the CONDITION role was embedded as INPUT, unremarked.
- A table of more rows carried parameters nothing reads, which the
  accounting counts.
- `tokens.py` said changing its numbers changes every parameter count,
  because the accounting reads them from there. The accounting reads the
  configuration's table size, which nothing tied to `CONTEXTS`.

Both members have four rows, the layout's four. The configuration now
refuses any other size, naming the contexts, and both docstrings say so.
A test in `tests/test_neural_config.py` gives tables of 1, 2, 3 and 5
rows; each validated at 2ab6f84.

**AUD-145 (P3), fixed.** `train.py` said "Master weights and moments are
float32", and the training record, from `TrainConfig.optimizer_dict()`,
names float32 master weights. `make_step` computes each update in float32
and writes it back in the parameters' own dtype, keeping no other copy:
the parameters are the master weights.

A member built in bfloat16, the profile the family plans its larger
members in, would have trained with bfloat16 weights under a record
naming float32 master weights. Every run made trains the development
member, whose parameters are float32, so no record made is wrong.

`make_step` now refuses parameters not in float32, and the docstring says
the parameters are their own master weights. A test in
`tests/test_neural_training.py` asks for a bfloat16 member's step; it was
built at 2ab6f84.

**AUD-146 (P3), fixed.** `network.moe` adds the shared experts' output to
the routed experts' for every token. `expert_parallel_moe` routed,
dispatched and combined the routed experts as it does, never added the
shared ones, and refused no configuration that has them. Under expert
parallelism such a configuration computed another function, unremarked.

The distributed check compares the two layers on the development member,
which has no shared expert; the flagship has none either. The layer now
refuses a configuration with shared experts, and the module's docstring
says it carries the routed experts only. A test in
`tests/test_neural_distributed.py` gives it a member with one shared
expert; it ran at 2ab6f84.

**Mutations.** Each spec carries a measured weight, so the shard plan
does not move.

- In `neural_accounting`: NA21, a context table of any size; NA22, a
  larger table taken.
- In `neural_training`: NX8, parameters of any dtype trained.
- In `neural_parallel`: NP6, shared experts left out.

**Mutation runs.** On this pass's code, the three specifications were
each run whole: `neural_accounting` killed 22 of 22 in 1 minute and 4
seconds, `neural_training` 8 of 8 in 7 minutes and 13 seconds, and
`neural_parallel` 6 of 6 in 9 minutes and 51 seconds.

- NA21 was killed first by the one-row table, and NA22 by the five-row
  one.
- NX8 was killed by the test that a bfloat16 member's step is refused.
- NP6 was killed by the test that the expert-parallel layer refuses a
  member with a shared expert.

None was stopped by the harness's bound, and the sources were restored
byte-identical after each spec, verified by re-hashing.

**Read.** In full, at 6f9eeed, each the same blob at 2ab6f84:

- `scientific_ai/neural/config.py`, `tokens.py`, `model/network.py`,
  `model/train.py` and `model/parallel.py`, where AUD-144 to AUD-146 were
  found;
- `scientific_ai/neural/solver.py` and `estimates.py`, with no defect
  found in their code. Their docstrings are loose in two places, and no
  figure depends on either:
  - the solver gives the total's slope with a shared-expert share the
    solve does not have, shared width being its own field;
  - the estimates call the inference state one batch's activations,
    where it is per-token bytes.
- the three test files and the three specifications this pass extends.

With them, every module of the learned-model package is read in full.

Each of this pass's changes was written and reviewed as a diff.

**What is not established.**

- The feature table is held to the schema by the pipeline, not by the
  configuration, which knows no schema.
- Training a member in bfloat16 needs a master copy this optimizer does
  not have.
- Shared experts under expert parallelism are not implemented.

### Stage 5, fifty-first pass: the scientific package's closure and its governed entry points (AUD-147 to AUD-149)

The risk-ordered reading turns to the `scientific` package. It read the
eight modules of the surface-adsorption model's source closure, which the
NF-1T re-identification record holds as the development dataset's
generator, then the catalog and the registry, and the four entry points
the governed executor runs. It found AUD-147 and AUD-148 in the closure,
where only the owner's re-identification may change the code, and AUD-149
in the governed FMU tool, which is fixed.

Hosted CI at b5d32f6, the fiftieth pass's commit, was running when these
records were written: 13 of its 42 check runs had completed by 11:43 UTC
on 9 December, each passed. At 2ab6f84, the forty-ninth's, 38 of 43 had
completed by then, each passed, the rest running. At 6f9eeed, the
forty-eighth's, all 44 completed and passed, read at 11:18, every workflow
run passing on its first attempt. Gate I is met at 6f9eeed, as at 86e6857,
f03ff0f, 06da721, 961077d, 9193716, 238e1aa, 4a64644, e7188c8, c83e264,
0620231, 66701fb, 8da72a5 and 27e95ec, and not at 7807fdc; at 2ab6f84 and
b5d32f6 it is not claimed.

**AUD-147 (P3), the owner's.** `ResultBundle` refuses repeated output
names and repeated invariant ids, and accepts repeated artefact names.
`run_model_with_artifacts` says it returns "every artefact reference in
the bundle matched by bytes of that digest and size, and nothing extra".
It reads the references into a mapping by name, so of two references with
one name only the last is held to bytes.

- No admitted model emits two artefacts of one name: the slab model emits
  one, the other two none. No record made is wrong.
- At b5d32f6, the slab model's run was wrapped in memory to put before its
  one reference a second with the same name, `temperature_field`, naming
  17 bytes nobody gave. `run_model_with_artifacts` returned the bundle.
- The change is for `ResultBundle` to refuse a repeated artefact name, as
  it refuses a repeated output name. Both files are in the closure, so the
  change moves the generator's digest.

**AUD-148 (P3), the owner's.** `langmuir_capture` ends with
`min(N, capacity)`, under the comment "the exact solution is bounded by
construction; rounding is not". The clamp applies to every window,
whatever the overshoot, and `run` computes `bounded` (0 <= N <= N_cap
after every window) from the clamped trajectory. The upper half of that
invariant cannot fail, while the module's docstring calls each invariant
"a real check".

The right step never needs the clamp. From N at most the capacity, the
capacity less a non-negative product cannot round above the capacity. Of
four million random steps across the model's range, none did. The clamp
changes no right step's value, and hides only a wrong one.

- At b5d32f6, the model was run through `run_model` with its step's sign
  changed in memory, (N - capacity) for (capacity - N), past saturation:
  p = 1e-4 Pa, T = 300 K, m = 28 u, s = 0.5, N_cap = 1e18 m^-2, initial
  coverage 0.1, four windows of 0.25 s, so s x fluence = 1.44 N_cap.
- The final coverage was 1.0000 against the law's 0.7862, and all five
  invariants held:
  - `bounded`, by the clamp;
  - `composition`, because the closed form is the same faulty step;
  - `within_incidence`, because the inventory rose 0.9 N_cap, less than
    s x fluence.
- The development dataset keeps only samples whose invariants hold, and
  labels them INVARIANTS_HOLD.
- The independent check, an RK4 integration of the rate law that does not
  share the step, failed that run and passed the right step's.
- The change is to drop the clamp, so that `bounded` sees any overshoot.
  No value the right step gives changes, but the generator's digest moves.

AUD-147 and AUD-148 join AUD-035: one re-identification can carry all
three. It means regenerating the dataset from the new closure, showing its
digest unmoved, retraining and reproducing the checkpoint, and writing a
new NF-1T record. That is the owner's decision, and section 7 of the
report states it.

**AUD-149 (P3), fixed.** The governed FMU tool's docstring says the bytes
on disk must hash to what the caller cites, "the result is about THAT
archive, not whatever sits at the path now". The tool hashed the cited
archive's bytes and discarded them. It then gave `fmu_bundle` the
workspace path:

- the FMI boundary read the file again, checking it only against the build
  record;
- the runtime loaded it twice more, once per step size.

An archive put at the path after the boundary's read ran under a bundle
naming the cited digest. The authority side records the bundle without
comparing its implementation digest with the digest cited. The window was
open to any writer of the governed workspace while a run was in progress.

The tool now reads the archive once, checks it, and runs a private copy of
those bytes, and its docstring says so.

- Confined, the copy lies in the run's private scratch directory, its
  `TMPDIR`, which the confinement lets it read and write.
- The bundle records no path, so the copy changes nothing it records.

A test in `tests/test_external_models.py` swaps the archive the moment the
check is done, and asks what the runtime was given to load. At b5d32f6
it was the swapped bytes.

**Mutations.** In `external_models`:

- EM_GF1 hands the runtime the workspace path, read again after the check;
- EM_GF2 removes the check of the cited digest, which the private copy
  rests on.

The spec carries a measured weight, so the shard plan does not move.

**Mutation runs.** On this pass's code, `external_models` was run whole
and killed 9 of 9 in 42 seconds, from 11:38:14 to 11:38:56 UTC.

- EM_GF1 was killed by the test that the runtime is given the bytes that
  were checked.
- EM_GF2 was killed by the test that the tool refuses bytes nobody cited.

None was stopped by the harness's bound, and the sources were restored
byte-identical after the spec, verified by re-hashing.

**Read.** In full, each the same blob at b5d32f6:

- At 2ab6f84: `scientific/model.py`, `identity.py`, `result.py`,
  `quantity.py` and `observation.py`, all in the closure. AUD-147 is in
  the first and third, and AUD-035's sites are in the first and fourth.
- At b5d32f6:
  - `scientific/run_identity.py`, `backend_probe.py` and
    `models/surface_adsorption.py`, the rest of the closure, with AUD-148
    in the last;
  - `catalog.py` and `registry.py`;
  - the four governed entry points, `_governed_run.py`,
    `_governed_identity.py`, `_governed_check.py` and `_governed_fmu.py`,
    with AUD-149 in the last;
  - `tests/test_external_models.py` and the `external_models`
    specification.

No defect was found in the rest. Three notes, none a finding:

- The canonical form lets JSON coerce a non-string key, as
  `agent_substrate.canonical` does, so `{1: x}` and `{"1": x}` share a
  digest. They are the same JSON document.
- `observation.py`'s docstring lets a SIMULATION_RESULT come from a
  SYNTHETIC_OBSERVATION, which its table refuses. The code is the
  stricter.
- `run_identity.py` leaves out of both digests a native file whose RECORD
  line carries no hash; a wheel install hashes every file.
  `backend_probe.py` calls the optional libraries optional "unless the
  BLAS in use names them", and nothing asks the BLAS. A BLAS missing a
  linked library fails to load and is recorded UNRESOLVED.

Each of this pass's changes was written and reviewed as a diff.

**What is not established.**

- The fix has not run against the real FMI runtime here, which is absent,
  so the integration tests that need it skip. The hosted end-to-end job
  runs the governed FMU proposal with that runtime.
- Unconfined, the private copy is in a temporary directory only the run's
  own user can open. A process of that user can still reach it there, as
  it can reach the runtime the task names.
- AUD-147 and AUD-148 stand until the owner re-identifies the generator.

### Stage 5, fifty-second pass: the FMI boundary and the time an FMU answers at (AUD-150 to AUD-152)

The risk-ordered reading follows the FMU on from the governed tool the
fifty-first pass fixed, to what reads it: the FMI boundary, the runner that
executes it, the check's producer side and the acceptance campaign. It
found AUD-150 to AUD-152, each fixed.

Hosted CI at 396a907, the fifty-first pass's commit, was running when
these records were written: 19 of its 42 check runs had completed by 17:24
UTC on 9 December, each passed. At b5d32f6, the fiftieth's, all 44
completed and passed, read at 17:11, every workflow run passing on its
first attempt; at 2ab6f84, the forty-ninth's, likewise, read at 12:10.
Gate I is met at both, as at 6f9eeed, 86e6857, f03ff0f, 06da721, 961077d,
9193716, 238e1aa, 4a64644, e7188c8, c83e264, 0620231, 66701fb, 8da72a5 and
27e95ec, and not at 7807fdc; at 396a907 it is not claimed.

**AUD-150 (P2), fixed.** The boundary says the model description "is
refused if it declares a DOCTYPE or an entity (no external or expanding
entities reach the parser)", and that FMI 3.0 descriptions are UTF-8,
anything else refused. Its checks searched the bytes: the first 4096 for
`<!DOCTYPE`, all of them for `<!ENTITY`, and the start for an ASCII
encoding declaration.

- In UTF-16 every character is two bytes, so none of the three saw
  anything. The parser reads UTF-16 by its byte-order mark or its first
  bytes, read the DOCTYPE, and expanded the entities it declared.
- A UTF-8 DOCTYPE after 4096 bytes of whitespace was parsed too, and its
  attribute-list defaults applied. fmpy's reader, lxml, does not apply
  them, so the two readers of one description disagree.
- The whole boundary admitted each such archive, all 15 variables read.
  The parser, expat (2.6.1 here), loads no external entity and bounds
  expansion: what reached it were declarations it was said never to see.

The boundary now refuses a description holding a NUL byte, which every
UTF-16 or UTF-32 document holds and no XML document may, so the bytes it
searches are UTF-8, and it searches all of them. A test in
`tests/test_external_models.py` builds four such descriptions into
archives the boundary otherwise admits; each was admitted at 396a907.

**AUD-151 (P3), fixed.** `describe` says it raises `FmuRefused` on
anything outside the boundary. It caught `zipfile.BadZipFile` from
opening the archive, and nothing else.

- Reading a member raised zipfile's error for a bad CRC or header, zlib's
  for a broken deflate stream, `NotImplementedError` for an unknown
  compression method, `RuntimeError` for an encrypted member and
  `ValueError` for a bad seek. Opening raised `UnicodeDecodeError` for a
  name flagged UTF-8 that is not.
- Of 20,000 archives built from the repository's description and a
  stand-in binary, each with one to three bytes changed at random, 18,961
  left `describe` with one of these.
- Each failed closed, but the governed FMU tool and the acceptance
  campaign stop on such an error instead of recording a refusal.
- The hosted fuzz campaign changes the description, not the archive
  around it.

Every member is now read through one helper that makes those errors a
refusal naming the member, and opening the archive refuses them too. Of
the same 20,000 archives, every one was then admitted or refused, and the
same 274 admitted. Tests give six damaged archives, each raising its own
error at 396a907, and a seeded sweep of 400.

**AUD-152 (P3), fixed.** The FMI runner takes round(t_end / h) steps of h
and reports the time it reached. `fmu_bundle` runs it at `step_s` and
`step_s / 2` and never read that time. A step that does not divide
`t_end_s` gave outputs at another time, stated as at `t_end_s`, with a
Richardson estimate taken between two times.

- At 7 s for 3600 s the runs end at 3598 s and 3601.5 s. At 20 s for 90 s
  the coarse run ends at 80 s and the fine one at 90 s.
- Nothing bounds `step_s`: the governed FMU tool takes any float.
- The acceptance campaign's step-size study ran at 480 s for 3600 s: 7.5
  steps, which the runner takes as 8, to 3840 s. That error and the first
  observed order were stated as at 3600 s. The verdict reads the finest
  pair, 120 s and 60 s, which divide 3600 s.
- Every bundle the demonstration and the campaign make is at a step of
  60 s, which divides their times. No record made is wrong.

`fmu_bundle` now refuses a run that did not end at `t_end_s`
(`RunRefused`), and the campaign's steps are 240, 120 and 60 s, the
verdict's pair unchanged. The tests give `fmu_bundle` the runner's own
arithmetic in place of the runtime, which is absent here, and hold the
campaign's steps to dividing its time; each failed at 396a907, and a
control at a step that divides the time passed there.

**Mutations.** In `external_models`:

- EM_XML1 and EM_XML2 let a NUL byte through and seek the DOCTYPE in the
  first 4096 bytes again;
- EM_ZIP1 and EM_ZIP2 read the description and the binary directly, and
  EM_ZIP3 and EM_ZIP4 narrow each catch to zipfile's own error;
- EM_FT1 removes the end-time check, EM_FT2 narrows it to the fine run,
  and EM_FA1 puts the 480-s step back.

FB3 in `harness_integrations`, whose line AUD-150's correction rewrote, is
re-anchored on the check that line became. Both specs carry measured
weights, so the shard plan does not move.

**Mutation runs.** On this pass's code, `external_models` was run whole
and killed 18 of 18 in 64 seconds, from 17:26:41 to 17:27:45 UTC, and
`harness_integrations` killed 36 of 36 in 462 seconds, from 17:27:45 to
17:35:27.

- EM_XML1 was killed by the test that a UTF-16 description is refused,
  and EM_XML2 by the test that a DOCTYPE past the first 4096 bytes is
  refused.
- EM_ZIP1 to EM_ZIP4 were killed by the tests that a damaged archive is
  refused, not raised: a damaged magic number, CRC, deflate stream and
  member name.
- EM_FT1 and EM_FT2 were killed by the test that a bundle answers only at
  the time it states, and EM_FA1 by the test that the acceptance campaign
  runs only steps that end at its time.
- FB3, re-anchored to the DOCTYPE refusal's new line, was killed by the
  test that the boundary refuses a description holding a DOCTYPE.

None was stopped by the harness's bound, and the sources were restored
byte-identical after each spec, verified by re-hashing.

**Read.** In full at b5d32f6, each the same blob at 396a907:

- `scientific/fmi_boundary.py`, where AUD-150 and AUD-151 were found;
- `integrations/fmi/fmpy_runner.py`, the runner. Its check that a
  corrupted serialization is refused changes the first byte alone,
  the magic; the next pass takes that up with the FMU's source;
- `scientific/checks/fmu_rc2.py`, again, where AUD-152 was found;
- `tools/fmi_acceptance.py`, AUD-152's second site;
- `tools/mutations/harness_integrations.json`;
- the FMU's model description, checked as data.

Two leads were closed without a finding:

- The boundary does not refuse two variables of one name, and its
  contract reads the first. fmpy's reader, with its validation on,
  refuses such a description as "not unique". That was read in the source
  of fmpy 0.3.32, the version the runtime lock pins, from a wheel whose
  hash matches the lock's.
- The FMU check divides by the two sides' resolutions. At a `t_end_s` of
  0 the energies are 0, and the closed form still states a resolution
  above zero, so the check passes rather than dividing by zero.

Each of this pass's changes was written and reviewed as a diff.

**What is not established.**

- Neither half of AUD-152's fix, the bundle's end-time check and the
  campaign's steps, has run against the real FMI runtime here, which is
  absent. The hosted integration jobs run it: the acceptance campaign
  with its new steps, and the end-to-end demonstration through the
  governed FMU tool.
- The errors the boundary refuses are the ones reading an archive was
  seen to raise; another would escape as before.

### Stage 5, fifty-third pass: units, statements, the package's account and its integrations (AUD-153 to AUD-157)

The risk-ordered reading finishes the `scientific` package's own modules:
the result comparisons, the reproduction verdict, the dimensions layer and
the statements it checks, the agent-facing contracts, ranking and
sensitivity, the two remaining models, and the three integrations. It
found AUD-153 to AUD-157, each fixed, each latent: no record made is
wrong.

Hosted CI at 02c7966, the fifty-second pass's commit: all 44 check runs
completed and passed, read at 22:43 UTC on 9 December, every workflow run
passing on its first attempt. At 396a907, the fifty-first's, likewise,
read at 22:43; at b5d32f6, the fiftieth's, read at 17:11; at 2ab6f84, the
forty-ninth's, read at 12:10. Gate I is met at all four, as at 6f9eeed,
86e6857, f03ff0f, 06da721, 961077d, 9193716, 238e1aa, 4a64644, e7188c8,
c83e264, 0620231, 66701fb, 8da72a5 and 27e95ec, and not at 7807fdc.

**AUD-153 (P3), fixed.** `convert` says it refuses an unsound conversion
with `DimensionError`, a `ValueError`. It made the value a `Fraction` and
returned `float()` of the scaled result.

- A result beyond the float range raised `OverflowError`, and so did an
  infinite value; a NaN raised `Fraction`'s own `ValueError`.
- `claim_check.judge` reads a `ValueError` from its converter as a
  conversion that cannot be done soundly, and returns UNVERIFIABLE.
- Given this converter, as `tools/claim_bench.py` gives it, the claim "E
  of m is 1e308 GJ" against an observation in J raised `OverflowError` out
  of `judge`, where "1 GJ" was judged.
- The governed claim check passes no converter, so only the benchmark met
  it.

`convert` now refuses both with `DimensionError`. Tests in
`tests/test_dimensions.py` give four such values, and one in
`tests/test_claim_check.py` the claim; each failed at 02c7966. The
claim's test lives there because the import guard keeps the substrate
out of the scientific tests: the first gate run of this pass, with it in
`tests/test_dimensions.py`, failed on
`test_nothing_outside_the_package_imports_the_substrate`, and the test
was moved, not the guard widened.

**AUD-154 (P3), fixed.** `problems` says it returns every statement whose
product has the wrong dimension, and every declared unit that does not
parse. A statement naming a unit that does not parse, or one on an
affine scale, raised `DimensionError` out of it, and nothing was
reported. Every admitted model's units parse. `problems` now reports a
statement it cannot check, and why; a test declares the slab model's
conductivity "W/m/K" and its initial temperature "degC", and each raised
at 02c7966.

**AUD-155 (P3), fixed.** `scientific/__init__.py` said importing any
module of the package loads nothing outside the standard library.
Imported one by one in fresh interpreters, 40 of its 41 modules load
nothing more; `integrations.vtk_export` loads NumPy. No test held the
sentence. The sentence now names that module, and a test in
`tests/test_scientific_integrations.py` imports every module and fails
if any other loads more; at 02c7966 the docstring named none.

**AUD-156 (P3), fixed.** Each exporter checks what it writes: names are
plain identifiers, and the VTK provenance comment has "--" replaced. The
units went in as given:

- the VTK coordinate unit into a comment. `problems` admitted "m--s", and
  the document was not XML: the module's own round trip raised
  `ParseError` rather than reporting it. "m --> <x/> <!--" put an element
  before the root, and a non-ASCII unit broke the ASCII the module
  promises;
- a USD probe's unit into a quoted string. One holding a quote and a
  newline added a Sphere prim the scene does not declare, seen in the
  document's text; pxr, which would parse it, is not installed here.

Every caller here passes the units a model wrote. Both exporters now
refuse a unit written into the document unless `scientific.dimensions`
reads it, which admits no quote, comment marker or non-ASCII character.
Tests give the four units; each document was written at 02c7966.

**AUD-157 (P3), fixed.** The OpenMDAO exploration lists what is refused
"before anything runs", among it a response that is not an output of the
model, and `run_doe` says it raises `DOERefused` before running anything
inadmissible. Only an empty list of responses was refused.

- An unknown response ran the model and failed inside OpenMDAO's compute
  as a `KeyError`.
- Without OpenMDAO, `run_doe` returned UNAVAILABLE and refused nothing.
- A model declares its parameters, not its outputs, so nothing could check
  a response without running the model.

`run_doe` now runs the model once at the base point and refuses a
response it does not report, before the plan runs; the docstrings say
so. A test names one, and at 02c7966 the report said UNAVAILABLE.

**Mutations.**

- In `dimensions`: DM12 and DM13 let a value no float holds leave
  `convert` as another error, and DM14 lets a statement `problems` cannot
  check raise out of it.
- In `scientific_integrations`: SX11 and SX12 write any text given as a
  unit, SX13 lets an unknown response through, and SX14 names the wrong
  module in the package's account of what it loads.

Both specs carry measured weights, so the shard plan does not move.

**Mutation runs.** On this pass's code, `dimensions` was run whole and
killed 14 of 14 in 39 seconds, from 00:11:01 to 00:11:40 UTC on 10
December, and `scientific_integrations` killed 14 of 14 in 84 seconds,
from 00:11:40 to 00:13:04.

- DM12 was killed by the test that a value no float holds is refused by
  `convert`'s own error, at 1e308 GJ in J, and DM13 by its infinite case;
  DM14 by the test that a unit a statement cannot use is reported, not
  raised.
- SX11 was killed by the test that a coordinate unit is read as a unit
  before it is written, SX12 by the probe unit's, SX13 by the test that a
  response the model does not report is refused before the plan, and SX14
  by the test that the package names the one module that loads more.

None was stopped by the harness's bound, and the sources were restored
byte-identical after each spec, verified by re-hashing.

**Read.** In full at b5d32f6, each the same blob at 02c7966:

- `scientific/dimensions.py` and `dimensional_statements.py`, where
  AUD-153 and AUD-154 were found;
- `scientific/__init__.py`, `integrations/vtk_export.py`,
  `integrations/usd_export.py` and `integrations/openmdao_doe.py`, where
  AUD-155 to AUD-157 were found;
- `scientific/equivalence.py`, `reproduction.py`, `contracts.py`,
  `ranking.py` and `sensitivity.py`, `models/thermal_rc2.py` and
  `models/slab_transient.py`, the two package `__init__` files that remain,
  `tests/test_dimensions.py`, `tests/test_scientific_integrations.py`, and
  the two specifications this pass extends.

`tests/test_claim_check.py` was read in full at 02c7966, where it takes
AUD-153's claim test; no defect was found in it.

No defect was found in the rest. One note: the slab model refuses an odd
cell or step count with a bare `ValueError`, where the protocol's error
is `ModelError`, a subclass; no caller tells them apart.

With this pass every module of the `scientific` package is read in full
but the two the audit wrote, `checks/rc2_rk4.py` and `uncertainty.py`,
which nobody has read independently.

**Hosted evidence.** R72, the generic integrations' row, cites the
three modules AUD-156 and AUD-157 change, and its hosted evidence, at
40440ce, now predates them. The completion matrix's count of rows whose
evidence covers their implementation falls from 4 to 3, and
`tests/test_completion_matrix.py` says why where the count is pinned,
as each earlier fall was recorded. The derived harness status counts
R72 and the four stack elements it carries -- OpenMDAO, OpenUSD,
ParaView/VTK and SALib -- unsatisfied, 63 in all, where it counted 58,
until hosted evidence over this code is attached.

Each of this pass's changes was written and reviewed as a diff.

**What is not established.**

- The USD case is shown in the document's text; pxr, which would parse
  it, is not installed here.
- The import test reads what an import loads, not what a call loads:
  several modules here import more inside a function, as the sentence
  allows.
- The OpenMDAO case ran without OpenMDAO, which is not installed here; the
  hosted full leg runs it.

### Stage 5, fifty-fourth pass: the FMU's state and build, and the FEniCSx lock (AUD-158 to AUD-160)

The risk-ordered reading follows the FMU from the boundary the
fifty-second pass fixed to what it is made of -- its C source, the build
that compiles and packs it, and the tests that hold both -- and then the
other external runtime, the FEniCSx environment: its builder, its
runner and its acceptance campaign. It found AUD-158 to AUD-160, each
fixed, each latent: no record made is wrong.

Hosted CI at cd85346, the fifty-third pass's commit, was running when
these records were written: 19 of its 42 check runs had completed by 01:58
UTC on 10 December, each passed. At 02c7966, the fifty-second's, all 44
completed and passed, read at 22:43 on 9 December, every workflow run
passing on its first attempt; at 396a907, the fifty-first's, likewise,
read at 22:43. Gate I is met at both, as at b5d32f6, 2ab6f84, 6f9eeed,
86e6857, f03ff0f, 06da721, 961077d, 9193716, 238e1aa, 4a64644, e7188c8,
c83e264, 0620231, 66701fb, 8da72a5 and 27e95ec, and not at 7807fdc; at
cd85346 it is not claimed.

**AUD-158 (P3), fixed.** `tools/fmi_acceptance.py` says of FMI-P1 that
"a corrupted serialization must be refused", the runner that it "must be
refused, never restored", and the completion matrix's FMI row that it is.

- The FMU's deserializer checked the size, the magic, the version, the
  phase, the substep count, and that five of its thirteen values were
  finite. The serialization carried no checksum.
- The runner changed the first byte alone, which the magic guards, and the
  campaign recorded the answer as `corrupt_serialization_refused`.
- Called through ctypes, the built binary restored 108 of the 120 states
  with one byte XORed with 0x01, and 106 for 0x80 and for 0xFF. With 0x01,
  79 of them ran on to other outputs.
- A state with its capacity C1 set to -500 was restored and ran on to
  T1 = -390070 K. The FMU checks its parameters when it leaves
  initialisation and lets nobody change them after, but never on the way
  back in.

The serialization, now version 2, ends with a CRC-32 of its bytes, as
zlib computes it, checked before anything is read. A change confined to
four consecutive bytes is always refused: of 89,778 bursts of up to 32
bits, the trailer's included, checked against zlib's CRC-32 here, none
went undetected. All thirteen values must be
finite, and a state past initialisation must pass the parameter check the
FMU applies when it leaves initialisation. The runner now changes every
byte in turn and reports which the FMU restored.

The tests in `tests/test_harness_integrations.py` call the built binary
through ctypes, since the FMI runtime is absent here: every byte changed
three ways, and four states the FMU could not be in, sealed with a right
checksum.
At cd85346 the binary restored 320 of the 360 changed states -- 108,
106 and 106 for the three changes -- and each of the four it could not
be in.
A control, a state given back as bytes running on
to the outputs reached directly, passed there.

**AUD-159 (P3), fixed.** `tools/fmi_build.py` packs the compiler's output
as `binaries/x86_64-linux/thermal_rc2.so` and records the platform
x86_64-linux, a constant.

- It never read the binary. On an aarch64 or macOS host the archive would
  file an aarch64 ELF or a Mach-O as an x86-64 one, against FMI 3.0's
  platform tuples.
- The record, which `fmu_bundle` copies into a result's provenance, would
  state a platform the bytes are not for.
- The boundary reads x86_64-linux only and checks that the member is
  there, not what it is.
- Every build here and on the hosted runners is on x86-64 Linux, so no
  record made is wrong.

`binary_platform` now reads the ELF header (class, data, type and
machine), and the build refuses anything but a 64-bit little-endian x86-64
shared object before it packs. A test gives the build a stand-in compiler
that makes an aarch64 ELF, and one that makes a Mach-O;
at cd85346 the build packed each as an x86_64-linux binary and recorded
that platform.

**AUD-160 (P3), fixed.** `tools/fenicsx_env.py` says each lock line names
a package "from conda-forge over https", and `check-lock` prints "each
from conda-forge". `lock_entries` admitted any URL that starts with the
channel's.

- `conda-forge/../bioconda/linux-64/x.conda` and
  `conda-forge/%2e%2e/bioconda/...` were admitted.
- curl (8.5.0 here) sent the first, to a local server, as a request for
  `/bioconda/linux-64/x.conda`: libcurl removes dot-segments by default,
  and micromamba downloads through it. The second is left to the server.
- A package from another channel would still have to match the md5 in
  the lock and the sha256 in the record, both committed. What fails is
  the channel rule the lock states.
- The committed lock's 128 URLs are each one package file under
  `conda-forge/linux-64` or `noarch`.

`PACKAGE_URL` is now the one form a lock line's URL may take: the
channel, a platform directory, one package file ending `.conda` or
`.tar.bz2`.
Two cases in the lock test give the two URLs; at cd85346 each was
admitted.

**Mutations.** In `harness_integrations`:

- HI_FS1 restores a state without checking its CRC, and HI_FS2 writes no
  CRC;
- HI_FS3 restores a stepping state without the parameter check, and
  HI_FS4 one with an infinite input;
- HI_BP1 packs any binary as x86_64-linux, and HI_BP2 takes any ELF
  machine for x86-64;
- FE11 puts the channel-prefix test back, and FE1, which admits any
  channel, is re-anchored on the line AUD-160's correction rewrote.

HI_FS1 to HI_FS4 change the C source, which the tests compile; each
compiles with the build's flags, warnings as errors. The spec carries a
measured weight, so the shard plan does not move.

**Mutation runs.** On this pass's code, `harness_integrations` was run
whole and killed 43 of 43 in 615 seconds, from 01:47:26 to 01:57:41 UTC on
10 December.

- HI_FS1 was killed by the test that a state changed in any byte is
  refused, and HI_FS2 by the control, a state given back as bytes running
  on: with no CRC written, the FMU restores none.
- HI_FS3 was killed by the state with a negative capacity, and HI_FS4 by
  the one with an infinite heat input.
- HI_BP1 and HI_BP2 were killed by the stand-in compiler's aarch64 ELF.
- FE11 was killed by the lock line with a dot-segment, and FE1,
  re-anchored, by the line from another host.

None was stopped by the harness's bound, and the sources were restored
byte-identical after the spec, verified by re-hashing.

**Read.** In full at 396a907, each the same blob at cd85346:

- `integrations/fmi/thermal_rc2/thermal_rc2.c`, where AUD-158 was found;
- `tools/fmi_build.py`, where AUD-159 was found;
- `tests/test_harness_integrations.py`, which this pass extends;
- `tools/fenicsx_env.py`, where AUD-160 was found;
- `integrations/fenicsx/runner.py`, with no defect: its energy terms are
  the Crank-Nicolson balance exactly, step by step;
- `tools/fenicsx_acceptance.py`. Its docstring lists "every mesh digest"
  under provenance; the transient study's interval meshes, fixed by the
  cell counts the report states, carry none. Noted, not changed;
- the FEniCSx lock and its sha256 record, checked as data: each URL in
  the new form, the two files naming the same packages with the same
  md5s.

`integrations/fmi/fmpy_runner.py`, `tools/fmi_acceptance.py` and
`tools/mutations/harness_integrations.json`, read in full by the
fifty-second pass, are changed here and were reviewed as diffs. The
vendored FMI headers match the hashes `SOURCE.json` records; they were
not compared with the upstream release and are not marked read.

Each of this pass's changes was written and reviewed as a diff.

**What is not established.**

- The runner's every-byte check has not run here: it runs where the FMI
  runtime does, in the hosted integration jobs.
- The checksum finds corruption, not forgery. A state rewritten with its
  CRC recomputed is restored if the FMU could be in it.
- An x86-64 ELF built for another operating system, with the same header,
  would pass the build's check.
- micromamba itself was not run with a dot-segment URL here; what it
  would request is libcurl's default, shown with curl.

### Stage 5, fifty-fifth pass: the verification helpers (AUD-161 and AUD-162)

The risk-ordered reading turns from the external runtimes to two tools a
verification is run through: `tools/verify.sh`, which reports a command's
exit, and `tools/generated_mutations.py`, which writes mutations the
ordinary harness runs, with the tests that hold each. It found AUD-161 and
AUD-162, each fixed, each latent: no workflow step ran either tool on the
tree.

Hosted CI at 2bfcbe6, the fifty-fourth pass's commit, was running when
these records were written: 24 of its 42 check runs had completed by 04:12
UTC on 10 December, and 27 by 04:25, each passed. At cd85346, the
fifty-third's, all 44 completed and passed, read at 04:12, every workflow
run passing on its first attempt. Gate I is met there, as at 02c7966,
396a907, b5d32f6, 2ab6f84, 6f9eeed, 86e6857, f03ff0f, 06da721, 961077d,
9193716, 238e1aa, 4a64644, e7188c8, c83e264, 0620231, 66701fb, 8da72a5 and
27e95ec, and not at 7807fdc; at 2bfcbe6 it is not claimed.

**AUD-161 (P3), fixed.** `tools/verify.sh` says it runs a verification
command and reports its real exit code. It was written after a pipeline
hid a failing suite and a red tree reached origin.

- Given no command, `"$@"` expands to nothing and the redirection runs
  alone.
- The helper printed `--- exit 0 ::  ---`, the line it prints for a
  verification that passed, and exited 0. A caller whose command variable
  is empty or unset reads a pass.
- No workflow or test ran the helper.

It now refuses an empty argument list with a usage error and exit 2,
before it opens its log. A test in `tests/test_workflow_exit_checks.py`
holds it, with a control that the helper still reports a command's own
status;
at 2bfcbe6 it failed: the helper exited 0 and printed `--- exit 0 ::  ---`.
The control passed there.

**AUD-162 (P3), fixed.** `tools/generated_mutations.py` says each
candidate is emitted as the find/replace a hand-written specification
uses, under the ordinary rules: the anchor must match exactly once.

- It held a line unique by counting it with its newline, and emitted it
  without one.
- A line inside a longer one, such as `    return n < 1` inside
  `    return n < 10`, or the same text indented deeper, passed the check
  and went out as an anchor the harness counts twice. The generated run
  then stops on ANCHOR DRIFT.
- Over the repository's 393 tracked Python files it would write 164 such
  anchors, in 79 of them; two are among the 204 for
  `agent_substrate/store.py`.
- No workflow step ran the generator. Its tests, which CI runs, ran it
  over three subjects that held no such line.

The anchor and its replacement now carry the newline they are counted
with, so the anchor counted is the one emitted. Before it writes or runs a
set, the tool counts every anchor as the harness does, and exits 1 on one
that does not match once. The full-suite job runs it over the store, as
the workflow contract requires of a tool a specification mutates.

Four tests in `tests/test_generated_mutations.py` hold it:

- a module with a line inside a longer one, and a line written twice;
- the harness's static rules over the store's whole set, the store added
  to the subjects;
- the store's set as the tool writes it;
- a set with the anchors' newlines stripped, which the tool refuses.

At 2bfcbe6 each failed. Two of the store's anchors, G_const_1502 and
G_bool_1374, matched twice, as did the two-function module's
`    return n < 1`, and the tool wrote the store's set with both and
exited 0.

**Mutations.** A new specification, `verification_helpers`, covers both
tools, with the two test files as its suites:

- VH1 puts back the helper's exit 0 for no command;
- GM1 emits the anchor without the newline it was counted with, GM2 a
  replacement that joins its line to the next, and GM3 offers a line
  written twice;
- GM4 writes a set the harness would refuse.

The audit's paths name the specification. The shard block is re-emitted
for the 153 specifications on disk, and R51 counts 153.

**Mutation runs.** On this pass's code, `verification_helpers` was run
whole and killed 5 of 5 in 192 seconds, from 04:20:38 to 04:23:50 UTC on
10 December.

- VH1 was killed by the test that the helper, given no command, verified
  nothing.
- GM1, GM2 and GM3 were killed first by the harness's static rules over
  the generator's candidates for `agent_substrate/capability.py`. Applied
  one at a time with only the tests of AUD-162 run, each was also killed
  by the test of a line inside a longer one and by the store's case of
  those rules.
- GM4 was killed by the test that the tool refuses a set the harness
  would refuse.

None was stopped by the harness's bound, and the sources were restored
byte-identical after the spec, verified by re-hashing.

**Read.** In full, each the same blob at cd85346 and 2bfcbe6:

- `tools/verify.sh`, where AUD-161 was found;
- `tools/generated_mutations.py`, where AUD-162 was found;
- `tests/test_generated_mutations.py`, which this pass extends;
- `tests/test_workflow_exit_checks.py`, which this pass extends, read in
  full again. Its differential against 1c5df5c skips, rather than passes,
  in a clone without that commit. Its test that the contract runs the
  exit rule checks the call's text in `problems()`'s source, which a
  commented-out call would also satisfy. Noted, not changed.

The workflow's step and shard block, R51's count and the audit's paths
were written and reviewed as diffs.

**What is not established.**

- The generator's step has not run in hosted CI; it first runs at this
  pass's commit.
- A line written twice is skipped, not anchored with more context, so the
  generator never mutates it.
- A command that does nothing, such as `true`, still reports exit 0
  through the helper: it reports what ran, not whether it was a
  verification.

### Stage 5, fifty-sixth pass: the formal checker's account and the demonstration's crate (AUD-163 and AUD-164)

The risk-ordered reading takes eight of the tools the pull request adds:
the stack registry's model, the corpus allowlist's generator, the
performance baseline, the repository scope, the bounded model check, the
claim benchmark, the TLA+ checker and the end-to-end demonstration. It
found AUD-163 and AUD-164, each fixed, each latent: no result recorded is
wrong.

Hosted CI at 56c2c97, the fifty-fifth pass's commit, was running when
these records were written: 13 of its 42 check runs had completed by 05:42
UTC on 10 December, each passed. At 2bfcbe6, the fifty-fourth's, 42 of 43
had completed by 05:42, each passed, one mutation shard of the pull
request's run still running. At cd85346, the fifty-third's, all 44
completed and passed, read at 04:12, every workflow run passing on its
first attempt. Gate I is met there, as at 02c7966, 396a907, b5d32f6,
2ab6f84, 6f9eeed, 86e6857, f03ff0f, 06da721, 961077d, 9193716, 238e1aa,
4a64644, e7188c8, c83e264, 0620231, 66701fb, 8da72a5 and 27e95ec, and not
at 7807fdc; at 2bfcbe6 and 56c2c97 it is not claimed.

**AUD-163 (P3), fixed.** `tools/formal_check.py`'s account was headed
"EACH PROPERTY IS SHOWN ABLE TO FAIL", and says an invariant no variant
can violate is not shown to say anything.

- Its seven models check twenty-eight invariants and properties, with
  thirty-three runs of TLC.
- No broken variant targets nine of them: `TypeOK` in protocols 1 and 7,
  `PromotedOnlyFromVerified` and `TerminalIsFinal` (1), `Exclusive` (2),
  `AtMostOneOpen`, `AtMostOneOK` and `HeldIsTheLedger` (3), and
  `RecordedOnce` (4).
- Nothing in the tool or its tests counted them. The formal README claims
  only that every broken variant fails on the property it targets, which
  holds.

Each model now names its liveness properties, since a liveness violation
is recorded as TEMPORAL rather than by name. `unrefuted` derives the
properties no variant targets, and every command prints them. The heading
says not every property has a variant, and the README names the nine
under what it does not claim. A test in `tests/test_formal_conformance.py`
holds the list to `MODELS` and to the README;
at 56c2c97 it failed, the tool naming no such list. There the heading
was in its account, and nine of the twenty-eight properties had no
variant targeting them.
The `verify` message now names `docs/formal/traces.jsonl`, the file it
compares, where it named `traces.json`.

**AUD-164 (P3), fixed.** `tools/harness_demo.py` packages the
demonstration's files as an RO-Crate whose descriptor says it conforms to
RO-Crate 1.1.

- It keyed each file's digest as `sha256` under the bare 1.1 context,
  which does not define the term. The repository's own crate had the same
  defect, which the community validator refused on hosted CI; it was
  fixed there with a local context (D-2026-122).
- Its check re-hashed each file and compared the digest with the one
  computed a moment before, so it could not fail. The demonstration's
  judge gated on it.
- Nothing the demonstration writes is committed: it writes under
  `verification/`, which git ignores.

The crate now uses the repository crate's context. `crate_problems` reads
the written crate back from disk and checks its terms, its descriptor, the
files it lists against the demonstration's, and each file's digest and
size. Two tests in `tests/test_harness_demo.py` hold it: a crate built by
the demonstration's own function uses only terms its context defines, and
the check refuses a crate under the bare context, a file changed since
the crate stated it, and a file left out.
At 56c2c97 both failed: the crate used `sha256`, which no context it
carried defines, and the tool had no check that read it back.

R69, which cites `tools/harness_demo.py`, now has hosted evidence that
predates its implementation. `tests/test_completion_matrix.py` pins the
rows whose evidence covers their implementation at 2, where it was 3,
until the evidence commit after hosted CI. The derived harness status
counts 64 unsatisfied, where it counted 63: R69 is the one added.

Readiness row DEMO-1 was HOSTED_TESTED on runs at 40440ce whose
implementation includes `tools/harness_demo.py`. It returns to
IMPLEMENTED, its evidence kept as `hosted_before`, as CI-4 did (29aedfb),
and the readiness matrix counts 3 HOSTED_TESTED and 7 IMPLEMENTED, where
it counted 4 and 6. The pass's first gate run, on an earlier tree,
failed on this: the readiness check refused DEMO-1, HOSTED_TESTED on
evidence that predated its implementation. The pass's pre-check had not
run that check; it does now.

**Mutations.** In `formal`, FC11 takes a TEMPORAL variant to target no
property, FC12 leaves a property unnamed in the README, and FC13 puts the
old heading back. In `harness_demo`, HD12 puts the bare context back, and
HD13 to HD15 blind the check, read back from disk, to an undefined key, a
changed file and a file left out. The README's count of `formal`'s
mutations goes from ten to thirteen. Both specifications carry measured
weights, so the shard plan does not move.

**Mutation runs.** On this pass's tree, with its records as first built,
`formal` was run whole and killed 13 of 13 in 53 seconds, from 06:09:20 to
06:10:13 UTC on 10 December, and `harness_demo` killed 15 of 15 in 159
seconds, from 06:10:13 to 06:12:52. Both ran on the staged tree with its
derived files regenerated. At the code tree, before regeneration, the
corpus allowlist and the repository's RO-Crate no longer matched the
README and the demonstration, and the demonstration's suite was red.

- FC11, FC12 and FC13 were each killed by the test that the properties no
  variant targets are named and not claimed. FC12 changes the README,
  where the harness runs no null control: it assumes no comment syntax
  there.
- HD12 was killed first by the demonstration's end-to-end test: under the
  bare context its own crate fails the new check, and the judge refuses
  it.
- HD13, HD14 and HD15 were killed by the test that the crate check sees
  what is wrong.

None was stopped by the harness's bound, and the sources were restored
byte-identical after each spec, verified by re-hashing.

**Read.** In full at 2bfcbe6, each the same blob at 56c2c97:

- `tools/stack_registry.py`. Its text fields need one character, so a
  `verification` of a single space passes the model and the test that
  each verification names a target, and an unsettled element whose open
  item is an empty string passes the model. The guard does not refuse
  every form of the rule it states; this is taken up in the next pass;
- `tools/corpus_allowlist.py`, with no defect;
- `tools/performance_baseline.py`. Its account says the exit status is
  non-zero on drift. Under `--telemetry`, which CI runs, drift is printed
  and does not gate, as the telemetry's own `gating` field says. Noted,
  not changed;
- `tools/repo_scope.py`, `tools/model_check.py` and `tools/claim_bench.py`,
  with no defect;
- `tools/formal_check.py`, where AUD-163 was found;
- `tools/harness_demo.py`, where AUD-164 was found;
- `docs/formal/README.md`, which this pass extends.

The tests, the specifications' entries and the pinned count were written
and reviewed as diffs.

**What is not established.**

- The nine properties are still not shown able to fail: a variant for
  each needs TLC, which was not run here.
- The demonstration's crate is checked by this repository's rules, not by
  the RO-Crate community validator.
- The full demonstration, with the FEniCSx and FMI runtimes, did not run
  here; its crate is built by the same function.

### Stage 5, fifty-seventh pass: the stack registry's model, and the grounding benchmark (AUD-165)

The risk-ordered reading takes up what the fifty-sixth pass left to it,
the stack registry's model, and reads the grounding benchmark's package
and the repository's root `conftest.py`. It found AUD-165, fixed and
latent: the committed registry names something in every field.

Hosted CI at 3ee59a9, the fifty-sixth pass's commit, was running when
these records were written: 16 of its 42 check runs had completed by 07:35
UTC on 10 December, each passed. At 56c2c97, the fifty-fifth's, 42 of 43
had completed by 07:35, each passed, the pull request's run still running.
At 2bfcbe6, the fifty-fourth's, all 44 completed and passed, read at 06:22,
every workflow run passing on its first attempt, as at cd85346, read at
04:12. Gate I is met at both, as at 02c7966, 396a907, b5d32f6, 2ab6f84,
6f9eeed, 86e6857, f03ff0f, 06da721, 961077d, 9193716, 238e1aa, 4a64644,
e7188c8, c83e264, 0620231, 66701fb, 8da72a5 and 27e95ec, and not at
7807fdc; at 56c2c97 and 3ee59a9 it is not claimed.

**AUD-165 (P3), fixed.** `tools/stack_registry.py` says every element
names an authority, a boundary and a verification, since a row with no
way to check it is not an adoption record, and that an element not
settled lists what is outstanding.

- Its text fields needed one character. A verification of a single space
  passed the model, and the test that each verification names a target
  passed it too: the command strips to nothing.
- An unsettled element whose open item is blank, a retired element whose
  reason is blank, and an invariant of whitespace passed the model.

Every text field, open item and invariant now needs a character that is
not whitespace, through a `Text` type, and `retired_at` keeps its length
and gains the same rule. The values the committed registry holds are
unchanged. Six cases in `tests/test_stack_registry.py` hold it;
at 3ee59a9 each failed: the model accepted every one of them.

**Mutations.** A new specification, `stack_registry`, with the registry's
tests as its suite: SR1 lets whitespace name a field, SR2 an open item,
and SR3 a retired element's reason. The audit's paths name the
specification. The shard block is re-emitted for the 154 specifications
on disk, and R51 counts 154. The module has no command line, so the
workflow contract asks no step to run it.

**Mutation runs.** On this pass's code, `stack_registry` was run whole and
killed 3 of 3 in 15 seconds, from 07:34:52 to 07:35:07 UTC on 10 December:
SR1 by the verification of a space, SR2 by the open item of a space, and
SR3 by the reason of two spaces. None was stopped by the harness's bound,
and the sources were restored byte-identical after the spec, verified by
re-hashing.

**Read.** In full at 56c2c97, each the same blob at 3ee59a9:

- the grounding benchmark's package: `tools/grounding_bench/__init__.py`,
  `claims.py`, `agents.py`, `world.py` and `run.py`, with no defect.
  - The claim contract finds a refused subject as a whole token of
    letters, digits and `_.:-`, so an id followed by a full stop or a colon
    would be missed. The replay's refusal lines quote an id or follow it
    with a space, and a refusal that names only a seq is mapped to its
    target. Noted, not changed.
  - `world.generate` says a world given its faults has exactly those, and
    skips one that has no candidate record without saying so. Noted, not
    changed.
- `conftest.py`, with no defect.

`tests/test_stack_registry.py` was read in part: its refusal cases, the
settled-only test, and the checks on owners and verification targets.
This pass extends it.

**What is not established.**

- A field can still hold text that names nothing, such as a word with no
  target; the test that each verification names a target is there for
  that.

### Stage 5, fifty-eighth pass: the preregistered grounding experiment (AUD-166 to AUD-168)

The risk-ordered reading takes up the preregistered grounding experiment,
Gate D. It reads `tools/grounding_experiment.py` in full against its
protocol, `docs/research/GATE_D_PROTOCOL.md`, with its tests and its
mutation specification. It found AUD-166 and AUD-167, where the
protocol's account and the code differ, and AUD-168, in the check CI
runs. None changes a result. The code that produced the results is
unchanged, and so is the protocol's registered text. The two differences
are stated in notes after its results, as the protocol's own rule asks
of a defect found after the run.

Hosted CI at 6222367, the fifty-seventh pass's commit, was running when
these records were written: 19 of its 42 check runs had completed by
14:24 UTC on 15 December, each passed. At 3ee59a9, the fifty-sixth's, all
44 completed and passed, the last at 09:33 UTC on 10 December, and at
56c2c97, the fifty-fifth's, all 44, the last at 08:13 that day; both were
read at 14:03 on 15 December, every workflow run passing on its first
attempt, as at 2bfcbe6, read at 06:22 on 10 December. Gate I is met at
all three, as at cd85346, 02c7966, 396a907, b5d32f6, 2ab6f84, 6f9eeed,
86e6857, f03ff0f, 06da721, 961077d, 9193716, 238e1aa, 4a64644, e7188c8,
c83e264, 0620231, 66701fb, 8da72a5 and 27e95ec, and not at 7807fdc; at
6222367 it is not claimed. The report's row for 2bfcbe6, 56c2c97 and
3ee59a9 is brought to what was read once their runs had ended.

**The results reproduce.** With the committed code at 6222367, the audit ran all thirty
confirmatory seeds again, from 14:05:33 to 14:12:49 UTC on 15 December.
Every seed's per-seed metrics, and the whole analysis, timings aside,
equal the committed ones: per condition, per kind, the contrasts with
their bootstrap intervals, and the negative controls. `--check` compares
only the first seed. On those runs, D7's answerer adopted a value from a
state that showed nothing admitted on 41 of its 125 questions about
withdrawn subjects, each at confidence 0.9, and none was asserted. The
same seeds then ran with that branch never taken, ending at 14:19:13.
That changed 42 of D7's answers on withdrawn subjects. Of the numbers
reported per condition and per kind, only D7's Brier scores moved: 0.262
against 0.276, and 0.427 against 0.559 on withdrawn subjects. Every false
rejection was classified by why the gate refused it. On admitted
subjects, D4's 39, D5's 39 and D7's 76 were answers the grammar could not
read. On unrecorded subjects, D5's 3 and D7's 1 were answers 0.4 to 0.5 K
from the world's value that the check contradicted. None of these runs
is a registered result.

**AUD-166 (P3), fixed by a note.** The protocol says every number holds
for the stated error process and no other. Its table says the answerer
adopts a value the governed state shows as admitted, at adopt_state.

- When the state shows the subject's observations and none of them
  admitted, the answerer takes them anyway with probability 0.3, and
  adopts one at confidence 0.9. The 0.3 is a constant in the code,
  outside `ErrorModel`, so outside the registered digest.
- Only D7 is shown the state, and only a withdrawn subject's state shows
  nothing admitted. D7 asserts only SUPPORTED answers, so no verdict and
  none of D7's assertion metrics depend on it. It enters D7's Brier score
  and extraction failures, which are scored before the gate.

An audit note after the results says so. The test that the answerer's
adoption from the state is what the protocol states holds the note's
rate to the answerer's, and the registered text to its digest at the
protocol's commit. At 6222367 it failed: the protocol had no notes.
Driven directly there with no belief and no guess, the answerer adopted
the one observation a D7 state showed as not admitted for 578 of 2,000
subjects, and one shown as admitted for 1,787.

**AUD-167 (P3), fixed by a note.** The metric table counts as a false
rejection an answer the gate refused that was correct and supported. The
results say D5's are answers the grammar could not read or the check
could not decide.

- The code counts every refused answer within 0.5 K of the world's value
  on a question that has a supported answer. On a negative control, an
  answer that close to the world's value is one the admitted evidence
  contradicts.
- In the committed results, 3 of D5's 42 false rejections are such, on
  unrecorded subjects. D4 gates the same answers on the evidence's
  presence alone, and refused none of them. D5's other 39 are D4's 39 on
  admitted subjects, which the grammar could not read. D7's 77 include 1
  on an unrecorded subject.

The same note states these counts. The test that false rejection as
computed is stated derives them from the committed results, kind by
kind. At 6222367 it failed: the protocol had no notes.

**AUD-168 (P3), fixed.** CI runs `--check` as the step that holds the
experiment to the registered one.

- At 6222367, with the results file absent, `check()` printed "registered;
  no confirmatory results are committed yet" and exited 0. Yet the
  protocol's Results section records the results in that file. The test
  of the results skipped.
- No test called `check()`. With it returning 0 at once, all 9 of the
  experiment's tests passed.

`check()` now refuses recorded results that are absent. The protocol
names their file once it records them; as registered, it names none.
The results test then fails rather than skips. The test that the check
CI runs can fail shows `check()` passing the committed results. It also
shows `check()` failing on a first seed that does not reproduce, on
another digest, on recorded results that are absent, and on
unregistered parameters. The workflow step's comment says so. At
6222367 the test failed first on what `check()` then lacked.

**Mutations.** The grounding experiment's specification gains GD6 to
GD12. GD6 stops the answerer taking a state that shows nothing admitted.
GD7 makes the note state another rate for it, and GD8 another count of
the false rejections the evidence decided. GD9 to GD12 take four things
from `check()`: its comparison of the first seed, its digest, its
refusal of absent recorded results, and its registration. GD7 and GD8
change the protocol, where the harness runs no null control.

**Mutation runs.** On this pass's tree, with its records as first built,
`grounding_experiment` was run whole and killed 12 of 12 in 218 seconds,
from 14:25:36 to 14:29:14 UTC on 15 December. GD1 to GD5 were killed as
before. GD6 was killed first by the test that the committed results
reproduce; run alone, the test of the answerer's adoption kills it too.
GD7 was killed by that test, GD8 by the test of false rejection as
computed, and GD9 to GD12 by the test that the check CI runs can fail.
Run alone, each of GD6 to GD12 was killed by its own test, between
14:29:18 and 14:30:09. None was stopped by the harness's bound, and the
sources were restored byte-identical after the spec, verified by
re-hashing. The specification ran first on the code tree before the
records, from 14:12:43 to 14:16:23, with the same result.

**Read.** Each was read in full at 3ee59a9, and each is the same blob at
6222367: `tools/grounding_experiment.py`,
`tests/test_grounding_experiment.py`, `docs/research/GATE_D_PROTOCOL.md`
and `tools/mutations/grounding_experiment.json`. Every number in the
protocol's tables was checked against `docs/research/gate_d_results.json`;
three exact halves are rounded up. The protocol's text above its Results
heading is the same bytes as at its own commit, 9f12f6d. The results file
is checked as data by the re-run above.

- `metrics()` of an empty pool raises. A seed with no subject of a
  contrast's kind would stop the analysis, while the guard after it reads
  as if such a seed were skipped. No registered seed lacks one. Noted,
  not changed.

**What is not established.**

- `--check` re-runs only the first seed. Git history holds the other
  twenty-nine seeds and the pooled analysis; they were re-derived here,
  not by CI.
- The size of AUD-166's effect was measured for this pass and is
  registered nowhere.
- None of this measures a language model: the answerer is a fixture, and
  the real-model rows stay NOT_RUN.

### Stage 5, fifty-ninth pass: the multi-agent coordination world (AUD-169, AUD-170)

The risk-ordered reading takes up Gate E's coordination world,
`tools/multi_agent_research.py`, read in full with its tests. It found
AUD-169, where the tool's evidence of duplicate suppression could not
fail, and AUD-170, a quorum rule that counted models rather than
opinions. Both are latent: the directory does suppress a resend, and
every agent in the world uses one model.

Hosted CI at 2d979a6, the fifty-eighth pass's commit, was running when
these records were written: 18 of its 42 check runs had completed by
16:14 UTC on 15 December, each passed. At 6222367, the fifty-seventh's,
42 of 43 had completed by 15:56, each passed, the pull request's run
still running at 16:14. At 3ee59a9 and 56c2c97 all 44 completed and
passed, read at 14:03, every workflow run passing on its first attempt,
as at 2bfcbe6. Gate I is met at those three, as at cd85346, 02c7966,
396a907, b5d32f6, 2ab6f84, 6f9eeed, 86e6857, f03ff0f, 06da721, 961077d,
9193716, 238e1aa, 4a64644, e7188c8, c83e264, 0620231, 66701fb, 8da72a5
and 27e95ec, and not at 7807fdc; at 6222367 and 2d979a6 it is not
claimed.

**AUD-169 (P3), fixed.** The tool says a resent assignment is the same
message. It recorded that as the id the directory returned for the
resend, compared with the id it had sent.

- The directory's `send()` returns its stored message for a resent id
  whether or not it records the resend again. The comparison held either
  way, and the test asserted only it.
- No workflow ran the tool.

At 2d979a6, with the directory made to record a resend again, the log
held 2 records of the resent assignment and 11 messages for 10 ids
sent. The tool's field still read true, and all 9 of its tests passed.
Each of the pass's three tests failed there: the resend counted in the
log, the quorum's cases, and the verdict driven both ways. At 2d979a6,
`independent_quorum` gave True at quorum 2 for one claim whose instance
used two models, and for two claims whose instances shared a model.

The tool now counts the log: the records of the resent message, the
times it was sent, every message recorded and the distinct ids sent. Its
verdict is a function, `problems()`, which `main()` returns on. It now
also refuses anything executed for the cancelled agent. A test drives
the verdict both ways. The workflow runs the tool, as the contract asks
of a verifier a specification mutates. The committed results were
recorded again by the patched tool.

**AUD-170 (P3), fixed.** `independent_quorum` says a quorum's claims of
one value must come from as many distinct lineages, and that instances
sharing a model are one opinion. It collected, per value, the union of
the models behind the claims. One claim from an instance that used two
models was a quorum of two by itself, and two instances sharing one of
their models counted as independent. It now asks for that many claims
whose lineages share no model, pairwise. An instance of unknown lineage
shares the one unknown lineage, as before. The world's recorded verdict
is unchanged: every agent there uses one model.

**Mutations.** A new specification, `multi_agent_research`, with the
tool's tests as its suite. MA1 has the directory record a resend again.
MA2 to MA4 restore the union, count each unknown instance as its own
lineage, and call two lineages that share a model disjoint. MA5 drops
the resend from the verdict CI runs. The audit's paths name the
specification. The shard block is re-emitted for the 155 specifications
on disk, and R51 counts 155.

**Mutation runs.** On this pass's tree, with its records as first built,
`multi_agent_research` was run whole and killed 5 of 5 in 488 seconds,
from 16:15:42 to 16:23:50 UTC on 15 December. MA1 was killed by the test
that a resent assignment is one message. MA2 to MA4 were killed by the
test that a claim is one opinion whatever lineages it drew on, and MA5
by the test that the verdict CI runs can fail. None was stopped by the
harness's bound, and the sources were restored byte-identical after the
spec, verified by re-hashing.

**Read.** Each was read in full at 3ee59a9, and each is the same blob at
2d979a6: `tools/multi_agent_research.py` and
`tests/test_multi_agent_research.py`. The committed results,
`docs/assurance/multi_agent_results.json`, were read against the tool
and recorded again. Every field is as before, apart from the timings,
the new counts and one refusal's log position. That refusal named seq
458 in the old record and names 460 now. The unpatched tool at 2d979a6
gives 460 too: the substrate has written two more events before it
since the record was made, at f5bd676.

- The adversary's claim as a reviewer counts any exception as a
  refusal. The test pins the message the directory's roles give. Noted,
  not changed.
- Lineage is the model each call requested, read from the log. The
  fixture provider claims none, so the model that answered is not
  compared. Noted, not changed.

**What is not established.**

- The agents are scripts sharing one fixture model. Nothing here says
  how a team of models behaves, or that any two agents are independent.

### Stage 5, sixtieth pass: the repository inventory, and the runs the test contract names (AUD-171, AUD-172)

The risk-ordered reading takes up the forensic repository inventory,
`tools/repo_inventory.py`, read in full with its tests, and `TESTING.md`,
which this pass changes. It found AUD-171, a required flag no workflow
sets, and AUD-172, a run of the suite the test contract states and no
workflow makes. It also read three security documents and the repository
contract's mutation specification, with no defect.

Hosted CI at 7dcbb92, the fifty-ninth pass's commit, was running when
these records were written: 28 of its 42 check runs had completed by
19:16 UTC on 15 December, each passed. At 2d979a6, the fifty-eighth's,
all 44 completed and passed, the last at 18:48, read at 19:17, every
workflow run passing on its first attempt, as at 6222367, the
fifty-seventh's, read at 18:10. Gate I is met at both, as at 3ee59a9,
56c2c97, 2bfcbe6, cd85346, 02c7966, 396a907, b5d32f6, 2ab6f84, 6f9eeed,
86e6857, f03ff0f, 06da721, 961077d, 9193716, 238e1aa, 4a64644, e7188c8,
c83e264, 0620231, 66701fb, 8da72a5 and 27e95ec, and not at 7807fdc; at
7dcbb92 it is not claimed.

**AUD-171 (P3), fixed.** `check --applied`, the step CI runs, cannot see
a baseline file dropped from `docs/repository_inventory.json` or a
dependency edited in it. Only the derivation, which rebuilds the document
from the baseline commit, can.

- That test said the hosted job that needs history sets its variable, so
  there the baseline's absence FAILS. It read
  `HARNESS_INVENTORY_DERIVATION_REQUIRED`, which no workflow sets. The
  full-suite job fetches history and sets `HARNESS_HISTORY_REQUIRED`,
  which `TESTING.md` documents and three other tests read.
- With history the test runs: that job fetches it, and the baseline is an
  ancestor of the branch. Without it the derivation would skip, and CI
  stay green.

At 7dcbb92, in a clone holding one commit, with
`HARNESS_HISTORY_REQUIRED=1`, the inventory's tests gave 16 passed and 2
skipped: the derivation, and the test that every rule classifies
something. With the fix, the same clone gives 2 failed and 17 passed. Of
the seven required flags the tests read, six are set by a workflow and
that one by none.

The inventory's two baseline tests now read `HARNESS_HISTORY_REQUIRED`,
through one helper tested both ways. `tools/workflow_contract.py` gains
`unset_required_flags()`, which `problems()` consults. Every
`HARNESS_..._REQUIRED` flag a test reads must be assigned by a committed
workflow, outside a comment and not read with a default; `TESTING.md` says
so. The contract's tests name a planted flag, and do not count a comment
or a read with a default as setting it. They refuse the empty set and
drive the aggregate. At 7dcbb92 they failed: the function did not exist.
Given it there, the contract named that one flag.

**AUD-172 (P3), fixed.** `TESTING.md`'s test execution contract said the suite is run both
forward and in reverse file order, and that both must collect and pass
the same number of tests: a difference means a test leaks state into
another. CI runs the suite forward, in the full-suite job, and collects
every module alone. No workflow runs the reverse order, and the document
did not say so. At 7dcbb92 the workflow contract's own reader finds the
forward command in a workflow and not the reverse one. The audit ran the
reverse order there by hand, in one process, from 18:11:12 to 19:06:05
UTC on 15 December. The suite passed with the forward run's counts, 8,518
passed and 20 skipped, and the tree was untouched. `TESTING.md` now says
CI runs the suite forward and collects every module alone, and that the
reverse run is made by hand. A test holds each command of its order
section to a workflow or to those words, and the forward run to CI's. At
7dcbb92 it failed: the section did not say so.

**Mutations.** The repository contract's specification gains F1 to F5.
F1 unwires the check from `problems()`. F2 counts a read with a default
as setting the flag, F3 counts a comment as setting it, and F4 names no
flag at all. F5 has `TESTING.md` say the reverse run is made; it changes
the document, where the harness runs no null control.

**Mutation runs.** On this pass's tree, with its records as first built,
`repo_contract` was run whole and killed 23 of 23 in 164 seconds, from
19:19:58 to 19:22:42 UTC on 15 December. F1 was killed by the test that
the required-flag check is actually consulted. F2 to F4 were killed by
the test that a required flag no workflow sets is named, and F5 by the
test that the order section says which run CI makes. W1 to W12, K1 to K3
and V1 to V3 were killed as before. None was stopped by the harness's
bound, and the sources were restored byte-identical after the spec,
verified by re-hashing.

**Read.** Each was read in full, and each is the same blob at 7dcbb92:

- `tools/repo_inventory.py` and `tests/test_repo_inventory.py`, at
  6222367. `baseline_listing` reads `git ls-tree` without `-z`, so a
  quoted path would not match, and a missing object would stop
  `baseline_blobs`. Neither occurs at the baseline. Noted, not changed.
- `TESTING.md`, at 2d979a6, each claim against the workflows.
- `tools/mutations/repo_contract.json`, at 7dcbb92. Each of its 18
  anchors matches once after this pass's insertion.
- `SIGNING_BOOTSTRAP.md`, `SUPPLY_CHAIN_THREAT_MODEL.md` and
  `docs/security/standards_matrix.md`, at 2d979a6, with no defect. The
  signing job alone holds `id-token` in `supply-chain.yml`, and the CI
  policy is labelled CI_VALIDATION_ONLY. The numeric pins are in
  `pyproject.toml`. The commits are signed: the API says verified. A
  second runner image checks reproducibility, and the API lists no
  release and no tag.

**What is not established.**

- Order dependence is caught only when someone runs the reverse order.
  Adding it to CI would cost a second full-suite run on every push, which
  is the owner's call.
- A flag set in a job that does not run the test reading it still counts
  as set: the contract checks the workflows as a whole.

### Stage 5, sixty-first pass: the governed workflow under python -O, and the Snakefile's imports (AUD-173, AUD-174)

The risk-ordered reading takes up the `Snakefile`, the governed workflow
CI runs, read in full with the tests that read it, and the content audit,
`tools/repo_content_audit.py`, now read in full. It found AUD-173, seventy
checks that `python -O` deletes, and AUD-174, a file the content audit
names and does not read.

Hosted CI at 7dcbb92, the fifty-ninth pass's commit, completed after that
pass's records were written: all 44 check runs passed, the last at 20:16,
read at 20:17 on 15 December, every workflow run passing on its first
attempt. Gate I is met there, as at 2d979a6, 6222367, 3ee59a9, 56c2c97,
2bfcbe6, cd85346, 02c7966, 396a907, b5d32f6, 2ab6f84, 6f9eeed, 86e6857,
f03ff0f, 06da721, 961077d, 9193716, 238e1aa, 4a64644, e7188c8, c83e264,
0620231, 66701fb, 8da72a5 and 27e95ec, and not at 7807fdc. At f63b41e, the
sixtieth's, 18 of its 42 check runs had completed by 21:05, each passed,
the rest running when these records were written; there Gate I is not
claimed.

**AUD-173 (P2), fixed.** Each rule of the `Snakefile` is its own check,
and the `Snakefile` is the workflow CI runs and the README's default
invocation.

- It made every check with `assert`, seventy of them: from the tree
  check, that each tracked file still matches the manifest, to the
  governed rules' VERIFIED state, policy join, provenance and agreement
  between the two readers.
- `python -O`, or `PYTHONOPTIMIZE` in the environment, deletes an assert
  when Snakemake compiles the file. The governed rules would then write
  reports saying the readers agree, with no divergence, no denial and no
  egress grant: constants that only the deleted checks stood behind.
- The repository's rule against enforcing with `assert` (D-2026-73) scans
  `*.py` files only, and the `Snakefile` is Python in Snakemake's syntax.

At f63b41e the audit ran the default target's tree check on a worktree
with `README.md` changed, the check's seven inputs in place as
placeholders. Under `PYTHONOPTIMIZE=1`, Snakemake ran the tree check and
the default target, 2 of 2 steps, and exited 0, while the check's own
report counted one mismatch, `README.md`. Without the variable the same
run exited 1 with an `AssertionError`. With the fix, and the manifest
regenerated for the new `Snakefile` alone, the run exits 1 with the
`RuntimeError` under the variable and without it, and on an unchanged
tree exits 0 under both. The runs were made between 20:57:41 and 20:58:01
UTC on 15 December.

The `Snakefile` now defines `require(test, why)`, which raises
`RuntimeError`, and each of the seventy asserts is that call. The rewrite
was made by tokens: each test is unchanged, and each message is kept or,
where there was none, is the test's own text. The rule against enforcing
with `assert` now reads the `Snakefile` by its tokens, and `require()` is
run with and without `-O` in a fresh interpreter. Three tests pinned the
governed rule's checks by their `assert` text; they now pin `require()`.

**AUD-174 (P3), fixed.** `AUTHORITIES.md` gives the content audit as the
authority that no tracked file carries the retired programme's paths,
imports, gate dependencies or vocabulary.

- Its import check named the `Snakefile` and handed it an empty set, as
  it had since 36b4fd1: the ast refuses Snakemake's syntax, and nothing
  else read the file.
- 99 of the 251 retired module names match no term of the vocabulary. A
  retired module imported at the `Snakefile`'s top level, or in one of its
  helpers, was found by nothing.
- One in a rule's block is found by `tests/test_workflow_generic.py`,
  which scans rule blocks by name. That scan is a test, not the audit CI
  runs as the acceptance condition.

At f63b41e the audit of the `Snakefile`, with one retired module
imported, reports nothing for the `Snakefile` wherever the import stands:
at its top level, in a helper, in a rule, after a one-line header, after
a semicolon, or named for dynamic import in a section. The module is taken
from the inventory, one of the 99 retired names that no term of the
vocabulary matches.

The audit now reads the `Snakefile`'s imports from its tokens. The keyword
`import` begins a statement or follows `from` and a module path, and a
dynamic import is a call of `import_module` or `__import__` on a string.
So the tokens give what the ast gives, wherever the statement stands. A
test holds the reader to the ast reader on every tracked Python file, and
another to the `Snakefile`'s own imports.

**Before the fixes.** At f63b41e, with this pass's test files on that
commit's code, 13 of the 14 new or changed tests failed, from 20:57:37 to
20:57:41 UTC on 15 December:

- the two that hold the `Snakefile` to no assert and `require()` to a
  raise under `-O`;
- the six plants, each finding nothing for the `Snakefile`;
- the `Snakefile`'s own imports and the two readers' agreement, whose
  token reader did not exist;
- the three pins of the governed rule's text.

The one that passed is the control of the `Snakefile` scan, which holds
the scan itself and needs no fix.

**Mutations.** The enforcement specification gains EA4 to EA6:

- EA4 makes one of the `Snakefile`'s refusals an assert again.
- EA5 has `require()` raise only while asserts run.
- EA6 has the `Snakefile` scan count nothing.

The content specification gains RC14 to RC18:

- RC14 leaves the `Snakefile`'s imports unread, as they were.
- RC15 reads a from-import without its module.
- RC16 leaves a dynamic import unread by the tokens.
- RC17 reads an import past its semicolon.
- RC18 reads a relative import as a module name.

The shard plan is re-emitted. A specification not yet measured is weighed
by its mutation count at the median rate of those measured. The two
specifications grew, which moves that median, and the plan with it.

**Mutation runs.** On this pass's tree, with its records as first built,
`enforcement_asserts` was run whole and killed 6 of 6 in 46 seconds, from
21:07:16 to 21:08:02 UTC on 15 December. EA4 was killed by the test that
the `Snakefile` enforces with no assert, EA5 by the test that the
workflow's refusal survives optimisation, and EA6 by the scan's control.
EA1 to EA3 were killed too. `repository_content` was run whole and killed
21 of 21 in 728 seconds, from 21:08:02 to 21:20:10. RC14 to RC17 were
killed by the `Snakefile` plants, and RC18 by the test that the two
readers read the same imports. RC1 to RC13 and RI1 to RI3 were killed
too. None was stopped by the harness's bound, and the sources were
restored byte-identical after each specification, verified by
re-hashing.

**Read.** Each was read in full at f63b41e:

- The `Snakefile`, all 797 lines, each rule's check against what its
  report says. The tree check's report notes that every rule wrote only
  under `verification/`, which is not a check the rule makes. The
  declared outputs are held there by `tests/test_workflow_generic.py`, and
  in CI the tree is held by `git status` after the job's steps. Noted, not
  changed.
- `tools/repo_content_audit.py`, all 365 lines. The vocabulary, the
  allowances, the areas, `tracked`, `area`, `render` and `main` were read
  for the first time. A file with a NUL byte in its first 8 KiB is read as
  binary and not scanned at all. A `.py` file or the `Snakefile` cannot
  hold one and run, but a document could. Noted, not changed.
- `tests/test_no_enforcing_asserts.py`, all 130 lines, and
  `tools/mutations/enforcement_asserts.json`, all 30. Each anchor of the
  two specifications matches once after this pass's insertions.
- `tests/test_workflow_generic.py`, all 193 lines, unchanged. Its scan for
  retired names reads rule blocks only: the `Snakefile`'s top level and
  helpers were the content audit's to read.

**What is not established.**

- That Snakemake turns the raise into a failed rule under `-O` is shown by
  the run above, not by a test.
- The interpreter check in `agent-substrate.yml` still asserts, inline,
  in an environment CI sets.
- Python inline in a shell script or a workflow is read by the content
  audit for the vocabulary only, as before. Its import check covers
  Python files and the `Snakefile`.

### Stage 5, sixty-second pass: the authority registry and its page (AUD-175)

The risk-ordered reading takes up the authority registry,
`authorities.json`, and its page, `AUTHORITIES.md`, each read in full and
against the other. It found AUD-175: the page, which says documentation
mirrors the registry, carried four rows cut short, and nothing held it to
the registry.

Hosted CI at f63b41e, the sixtieth pass's commit: 43 of its 44 check runs
had completed and passed by 23:10 on 15 December, read at 23:16. The last
job of the pull request's agent-substrate run, which gathers the mutation
shards, was queued for a runner, and Gate I is not claimed there yet. It
is met at 7dcbb92, as at 2d979a6, 6222367, 3ee59a9, 56c2c97, 2bfcbe6,
cd85346, 02c7966, 396a907, b5d32f6, 2ab6f84, 6f9eeed, 86e6857, f03ff0f,
06da721, 961077d, 9193716, 238e1aa, 4a64644, e7188c8, c83e264, 0620231,
66701fb, 8da72a5 and 27e95ec, and not at 7807fdc. At 3257d16, the
sixty-first's, 15 of its 42 had completed by 23:15, each passed, the rest
running when these records were written; there Gate I is not claimed.

**AUD-175 (P3), fixed.** `authorities.json` is the registry of the one
executable authority for each governed concept. Its rule, which the page
repeats, is that documentation mirrors code and never overrides it.

- The page's table was derived from the registry once, each answer cut at
  160 characters.
- Four of its eighteen rows were cut, three of them mid-word: scientific
  admission ended "supports VERIFIED or PRO", the stack's adoption "and
  the tre", and the agent substrate "exits non-z".
- The repository-content row lost "with its disposition applied". The page
  said every baseline file is classified; the registry says classified
  with its disposition applied.
- Nothing derived the page again or compared it with the registry. The
  manifest's policy names the page, and no test or tool read its table.

At 3257d16, of the page's 18 rows, 14 are the registry's and 4 are its
answer cut at 160 characters, of 165, 232, 1,751 and 189.

The four rows are restored from the registry.
`tests/test_authorities_registry.py` derives the table from
`authorities.json`: the concept, where its authority lives (the text
before ` :: `), and what it answers (its `means`, or its `note` where it
has none), whole. The page must be exactly that, in order. The same file
requires every file the registry names as an authority or an enforcing
test to exist. It also requires the registry's records of competing
sources and of unresolved conflicts to be empty, as the page says.

**Before the fix.** At 3257d16, with the new test file on that commit's
tree, the test that the page mirrors the registry failed at 23:08:23 UTC on
15 December, at the scientific-admission row. The other four passed: the
two controls, the named files and the empty conflict records hold there.

**Mutations.** A new specification, `authorities_registry`, runs the new
tests:

- AR1 cuts the repository-content row again, as it was.
- AR2 swaps two rows.
- AR3 has the registry name a test that does not exist.
- AR4 records a competing source, where the page says the record is
  empty.

AR1 and AR2 change the page, where the harness runs no null control. The
audit's paths name the new tests and the specification. The shard plan is
re-emitted for 156 specifications, and the completion matrix counts them.

**Mutation runs.** On this pass's tree, with its records as first built,
`authorities_registry` was run whole and killed 4 of 4 in 10 seconds,
from 23:25:13 to 23:25:23 UTC on 15 December. AR1 and AR2 were killed by
the test that the page mirrors the registry, AR3 by the test that every
file the registry names exists, and AR4 by the test that the registry
holds no conflict. None was stopped by the harness's bound, and the
sources were restored byte-identical after the specification, verified by
re-hashing.

**Read.** Each was read in full at 3257d16:

- `authorities.json`, all eighteen entries. Each authority's location was
  checked against the tree, and each enforcing test and each consumer it
  names is present. The agent substrate's status says PROMOTED is reached
  only in tests. A search of the production code finds no transition into
  PROMOTED: the governed model path stops at VERIFIED, and the demonstration
  and the tools stop at VERIFIED, REJECTED or STALE. No defect found beyond
  the page.
- `AUTHORITIES.md`, against the registry, row by row.

**What is not established.**

- The registry's consumers and implementation fields name files too. They
  were checked by hand at this pass, all present, and no test holds them.
- The page's prose around the table is not derived.

### Stage 5, sixty-third pass: the fuzzer's refusals, and the readers it then found (AUD-176 to AUD-179)

The risk-ordered reading takes up the substrate fuzzer,
`tools/fuzz_substrate.py`, and its tests, read against the harness's own
definition of a finding. It found AUD-176: twenty-nine of the thirty-three
targets declared TypeError and KeyError a refusal. Without them, the
campaigns found three readers raising TypeError (AUD-177). Probing what
those readers accept then found a scope given as a string read as its
characters (AUD-178). It also found a second reader that restated none of
the ledger's rules for a scope's form (AUD-179).

Hosted CI at c7c1851, the sixty-second pass's commit: all 44 check runs
completed and passed by 02:49 on 16 December, every workflow run on its
first attempt, read at 02:50. Gate I is met there, as at 3257d16, the
sixty-first's, read at 01:34 on 16 December, and at f63b41e, read at
23:49 on 15 December. It is also met at 7dcbb92, 2d979a6, 6222367,
3ee59a9, 56c2c97, 2bfcbe6, cd85346, 02c7966, 396a907, b5d32f6, 2ab6f84,
6f9eeed, 86e6857, f03ff0f, 06da721, 961077d, 9193716, 238e1aa, 4a64644,
e7188c8, c83e264, 0620231, 66701fb, 8da72a5 and 27e95ec, and not at
7807fdc.

**AUD-176 (P3), fixed.** The harness says a finding is an exception
outside a target's declared refusals, "which means the refusal happened by
accident rather than by design".

- Twenty-nine targets took their declared refusals from one shared tuple.
  It held TypeError and KeyError beside ValueError, UnicodeDecodeError and
  `json.JSONDecodeError`.
- Python raises TypeError when a value of the wrong type reaches an
  operation, and KeyError when a field is missing. With both declared, no
  reader behind those targets could be found failing on either, however
  long a campaign ran.
- The capability-chain and policy-decision targets appended a payload that
  was not an object, which no writer does. Their own TypeErrors were
  counted as the readers' refusals.

At c7c1851, with the two taken out of the shared set, nine campaigns ran,
83,000 cases in all over seeds 20261216, 1 to 3 and 11 to 15. They
reported CRASHED in five targets: capability, capability_chain, identity,
sbom and policy_decision.

The shared set is now ValueError, UnicodeDecodeError and
`json.JSONDecodeError`. The two targets refuse a record that is not an
object with a ValueError; a payload that is not an object is the log
reader's case, which the events target fuzzes. Two tests hold the fix: no
target declares either exception, and `run_case` reports a target that
iterates a number as CRASHED. Six inputs the campaigns found are committed
to the corpus, one per target and crash site. Their tracebacks, which named
the auditor's paths, are left out.

**AUD-177 (P3), fixed.** Three readers iterated a field before asking
whether it was a list:

- a capability's scope, in `issue()` and in `capability_from_record`,
  which the ledger's replay calls;
- an agent identity's roles, in `identity_from_record`, which the agent
  directory's replay calls;
- an SBOM's components, in `sbom_problems`, which the offline release
  verifier calls once a kit's digests match the signed list.

At c7c1851, a number, a boolean or null in any of them raised TypeError.
The verifier's `main` catches only its own refusal, so it ended with a
traceback and exit 1. A refusal gives the same code, so the run failed
closed, but not with a refusal in the verifier's words. Each reader now
refuses in its own words: CapabilityError, IdentityError, and the problem
"its components are not a list".

**The readiness rows.** `tools/offline_verify.py` is in the implementation
of readiness rows REL-1 and REL-2, both HOSTED_TESTED on runs at 40440ce.
The readiness check refused the changed file against them: the evidence
predates it. Both rows return to IMPLEMENTED, their runs kept as
`hosted_before`, as DEMO-1 did at the fifty-sixth pass. REL-3 is now the
one HOSTED_TESTED row. `tools/readiness.py attach` re-attaches REL-1 and
REL-2 once hosted CI has run this commit.

**AUD-178 (P2), fixed.** A grant's scope is a list of repository-relative
path prefixes. `_normalise_scope` says it refuses rather than rewrites what
it is given, because "silently rewriting it changes what was granted".

- It iterated whatever it was given, and a string is iterable. "docs"
  became the scope ('c', 'd', 'o', 's').
- A scope matches by path component, so that grant covered the paths at
  or under c, d, o and s, and none under docs. "verification" became ten
  letters, and a dict became its keys.
- `issue()` and the ledger's replay accepted these scopes. The second
  reader's `tuple()` read a recorded string the same way.
- A string with a slash or a dot was refused only by accident: its "/" was
  read as an absolute entry, its "." as the repository root.

No caller in the repository passes a string, and the ledger records the
list it normalised. A string scope therefore reaches a reader only in a
record that no writer of the ledger produces. Attenuation holds a
delegated grant inside its parent's scope; a root grant had no such bound.
`_normalise_scope` now refuses a scope that is not a list or a tuple
before it reads any entry.

**AUD-179 (P3), fixed.** The second reader restates the ledger's decisions
without importing them, so that a mistake in either shows as a difference.
For a grant it restated who may mint it and where it starts, and took the
scope as recorded. At c7c1851:

- It projected a grant from each scope the ledger refuses: an empty list,
  null as an empty scope, [5], [''], '.', '..' and 'a/../b'.
- It projected '/etc' too. Its match by component dropped the leading
  slash and read the relative etc/, which covers etc/passwd.
- It kept the recorded text of the scopes the ledger accepts. So './a' and
  'a/./b' covered nothing there, where the ledger covers a/ and a/b/.

`_sub_scope` now restates `_normalise_scope`. A scope must be a non-empty
list of non-empty strings, none absolute and none with a '..' component.
Each entry must keep a component once its empty and '.' components are
dropped. The entries are sorted and de-duplicated. The second reader
projects that scope, or notes the record and projects no grant.

**Before the fix.** At c7c1851, with this pass's test files and corpus on
that commit's tree, 44 of the new tests failed, from 01:28:24 to 01:28:33
UTC on 16 December. They were the two fuzzer tests, and every refusal of a
scope, roles or components of the wrong type. They also included the
ledger's and the second reader's refusals of a recorded string scope, the
eleven scopes the two readers must refuse alike, and six of the seven they
must read alike. Three things passed there: the control that a list scope
is the grant it always was; the seventh scope, ['docs'], which both
readers already read alike; and the corpus replay, the six new inputs
among it, because TypeError was still declared a refusal.

**Mutations.** A new specification, `type_confusion`, runs the new tests:

- TC1 drops the scope's type check; TC2 lets a string through it.
- TC3 drops the second reader's type check on a scope.
- TC4 drops the identity's check on its roles. TC5 drops the verifier's
  check on an SBOM's components.
- TC6 to TC10 each drop one rule of the scope's form as the second reader
  restates it: the refusal of an empty list, of an absolute entry and of a
  '..' component, the dropping of '.' components, and the path's form
  itself.

`fuzz_harness` gains Z10, which puts TypeError and KeyError back among the
shared refusals. Its note named Z7 as the reproducibility mutation, which
is Z8, and mentioned neither Z7 nor Z9; the note is corrected. The audit's
paths name the new tests, the specification and the six corpus inputs. The
shard plan is re-emitted for 157 specifications, and the completion matrix
counts them. The isolation test names the new test file among those
allowed to import the substrate, with its reason.

**Mutation runs.** On this pass's tree, with its records as first built,
`type_confusion` was run whole and killed 10 of 10 in 56 seconds, from
02:40:33 to 02:41:29 UTC on 16 December. TC1 and TC2 were killed by the
refusal of a grant record's scope of the wrong type, and TC3 by the second
reader's refusal of a recorded string scope. TC4 and TC5 were killed by the
identity and SBOM tests, TC6 to TC9 by the two readers' refusal of the same
scopes, and TC10 by their reading of './a' alike. `fuzz_harness` was run
whole after it and killed 10 of 10, from 02:41:29 to 02:51:07: Z10 by the
test that no target declares TypeError or KeyError, and Z1 to Z9 each by
one of the harness's own tests. None was stopped by the harness's bound,
and the sources were restored byte-identical after each specification,
verified by re-hashing. The same tests had killed the same mutations on the
trees built before the dependency inventory was corrected.

**The first gate run.** The gates' first run on this pass's tree failed
the dependency declarations check. `docs/dependency_inventory.json` lists
the files that import each package, and the new test file is one more that
imports pytest. Neither the after-checks nor the pre-check ran that tool.
The run's other checks went on, 31 of them passing, until a container
restart ended it during the long-horizon check. The inventory is
regenerated by its tool on this pass's code, both checks now run it, and
the gates were run again from the start on the corrected tree.

**Campaigns.** With the readers corrected, five campaigns of 10,000 cases
(seeds 21 to 25) found nothing. On this pass's final code, a campaign of
10,000 cases at seed 26 found nothing, and the 17 committed corpus cases
were all refused, from 01:33:39 to 01:34:43 UTC on 16 December. The 44
cases of the strict campaigns' corpus were also all refused there, at
01:39: the 11 committed before this pass and the 33 those campaigns
saved.

**Read.** Each was read at c7c1851:

- `tools/fuzz_substrate.py`: the module docstring, the shared refusals, the
  whole target table, `_policy_decision` and `_capability_chain`, beside
  what earlier passes read. No defect found beyond AUD-176.
- `tests/test_agent_fuzz.py`, all 429 lines. One docstring names the risk
  of "a refusal tuple widened until everything is 'correctly refused'". It
  guards against that only by the lines a campaign reached. No defect
  found beyond AUD-176.
- `tools/mutations/fuzz_harness.json`, all 72 lines; its note's numbering
  is corrected.
- Against each other: `_normalise_scope`, `issue`, `capability_from_record`
  and `covers_path` in `agent_substrate/capability.py`;
  `identity_from_record`; `sbom_problems` and `main` in
  `tools/offline_verify.py`; and `_sub_capability_issue` and `_sub_covers`
  in `agent_substrate/reconstruct.py`.

**What is not established.**

- Other readers convert a recorded field with `tuple()` or `list()` before
  asking its type, at about twenty-five sites. At one, an escalation's
  options, a probe saw "approve" read as seven options. They are the next
  pass's.
- The second reader still takes a grant's action, subject, task and tool as
  recorded, unchecked.
- Whether every parser of outside input has a fuzz target is not
  established; a test holds the targets to a list of 27. The record targets
  cannot tell a record read as the wrong thing from one read right, so no
  campaign could report what AUD-178 was.
- REL-1 and REL-2 stand at IMPLEMENTED until their hosted evidence is
  re-attached.

### Stage 5, sixty-fourth pass: a recorded list read as what it is (AUD-180 to AUD-183)

The sixty-third pass found a grant's scope read as a string's characters
(AUD-178). This pass probes every record reader of the substrate with each
list field given as another type: a string, a dict, a number, a boolean,
null, and a list of the wrong entries. Each reader is probed through its
reader function, through the write call that shares it, through the store
that replays it, and through the second reader. The probes found four
defects. A dict was read as its keys where the readers had refused the
string (AUD-180). The agent directory took an escalation's options and a
message's recipients unchecked (AUD-181). An egress grant's paths raised
TypeError (AUD-182). The second reader held a policy's rules unread and a
service's hosts as characters (AUD-183).

Hosted CI at 3a65b2c, the sixty-third pass's commit: 32 of its 42 check
runs had completed by 05:59 on 16 December, each passed, the rest running
when these records were written; Gate I is not claimed there yet. It is
met at c7c1851, the sixty-second's, read at 02:50 on 16 December, and at
3257d16, f63b41e, 7dcbb92, 2d979a6, 6222367, 3ee59a9, 56c2c97, 2bfcbe6,
cd85346, 02c7966, 396a907, b5d32f6, 2ab6f84, 6f9eeed, 86e6857, f03ff0f,
06da721, 961077d, 9193716, 238e1aa, 4a64644, e7188c8, c83e264, 0620231,
66701fb, 8da72a5 and 27e95ec, and not at 7807fdc.

**AUD-180 (P3), fixed.** The egress authority's list reader, `_seq`, and
the policy's, `_match_field` and `_obligations`, each refused a bare
string, with a comment saying why: iterated, it yields its characters.
None of them refused a dict, which iterates its keys.

- At 3a65b2c, `grant_from_record` and `grant()` took hosts
  `{'api.example.com': 1}` as `('api.example.com',)`, and `service()` the
  same. `_normalise_paths`, which did not go through `_seq`, took paths
  `{'/v1': 1}` as `('/v1',)`.
- `document_from_record` took a rule's actions, subjects, roles, resources
  or obligations given as a dict as its keys.
- The egress store refuses a recorded grant that is not in the form it
  writes, so there a dict reached a grant only through `grant()` and its
  reader.
- The policy store and the service registry check only that the claimed
  digest is the digest of what they parse. A document or a contract
  carrying a dict, stated under the digest of the list it is read as, was
  replayed.

Each reader now takes a list or a tuple and nothing else, and the grant's
paths go through `_seq`. A rule's obligations given as null are none, as
before.

**AUD-181 (P3), fixed.** `escalate()` refuses an escalation that offers
fewer than two options, because an answer is checked against them.

- It took the options as `tuple(dict.fromkeys(options))`.
  `escalate(options='approve')` offered the six letters a, p, r, o, v and
  e, and entries of any type were kept.
- The directory's replay restated none of this. It replayed recorded
  escalations offering 'approve' (seven options, 'p' twice),
  `{'y': 1, 'n': 1}`, `[5, 6]`, `['only']`, `[]`, `['y', 'y']` and
  `['y', '']`. An answer was then checked against those.
- The second reader refused five of these seven and held `[5, 6]` and
  `['y', '']`, as the directory did.
- `message_from_record` took a message's recipients given as 'p-1' as its
  three characters, and took a dict, `[5]` and `['']`. The second reader
  held all four.

`escalate()` now takes a list or a tuple of non-empty strings. The replay
requires the same, and at least two distinct options, as `escalate()`
does. A message's recipients must be a list of instance ids. The second
reader requires each option to be a non-empty string and restates the
recipients' check. Nothing writes or reads a message's recipients beyond
the projection; the comment that delivery accumulates them describes no
code.

**AUD-182 (P3), fixed.** Every other list of an egress grant goes through
`_seq`, which refuses in the module's own words what is not a sequence.
`_normalise_paths` iterated paths directly, and `grant_from_record`
catches only KeyError. At 3a65b2c, a grant record whose paths were 5,
true or null raised TypeError out of the reader. It also raised TypeError
out of `NetworkAuthority.load()`, which replays the log through the
reader. The paths now go through `_seq`. The fuzzer's egress-grant target
did not reach this: its seed carries no paths, and AUD-176's declared
TypeError would have counted the crash as a refusal.

**AUD-183 (P3), fixed.** The second reader restated who may publish a
policy's versions and kept the rules as recorded. It restated who may
contract a host, and took a contract's hosts through `tuple()`. At
3a65b2c, both readers were given a record the store refuses:

- a published rule whose roles were '*': the second reader held it and
  noted nothing;
- a service registered with hosts 'api.example.com': the second reader
  held it with fifteen one-character hosts and noted nothing.

`_sub_rules_problem` now restates the policy store's parse of a rule's
lists: each match field must be a non-empty list of non-empty strings,
and obligations absent, null or a list of them. `_sub_service` requires a
contract's hosts to be a non-empty list of names. Each notes the record
and holds nothing.

**Before the fix.** At 3a65b2c, with this pass's test file on that
commit's tree, 31 of its 35 tests failed, from 05:48:05 to 05:48:06 UTC on
16 December. In each, a reader took the value it was given, or, for an
egress grant's paths, raised TypeError. The four that passed are the
controls:

- the lists and tuples each reader always took;
- the contract and the policy that both readers always held;
- a tuple of names given to `escalate()`;
- a message with its recipients listed.

**Mutations.** A new specification, `recorded_lists`, runs the new tests.
Each of RL1 to RL12 drops one check this pass adds:

- RL1: the egress list reader's type check;
- RL2: the paths' route through it;
- RL3 and RL4: the policy's checks on a rule's match fields and on its
  obligations;
- RL5 to RL8: the directory's checks on a message's recipients, on a
  recorded escalation's options and on their number, and on the options
  `escalate()` is given;
- RL9 to RL12: the second reader's restatements of an escalation's
  options, a service's hosts, a message's recipients and a policy's
  rules.

Two guards drafted for the second reader's dispatcher were left out. They
would have stopped a role check from iterating a host string's
characters, but the service is refused either way and no test could tell
the difference. The audit's paths name the new tests and the
specification. The shard plan is re-emitted for 158 specifications, and
the completion matrix counts them. The isolation test names the new test
file among those allowed to import the substrate, and the dependency
inventory counts it among the files that import pytest.

**Mutation runs.** On this pass's tree, with its records as first built,
`recorded_lists` was run whole and killed 12 of 12 in 44 seconds, from
05:59:20 to 06:00:04 UTC on 16 December. Each was killed by the test
written for it:

- RL1 and RL2 by the egress grant's dict tests;
- RL3 and RL4 by the policy's;
- RL5 and RL11 by a message's recipients given as a string;
- RL6, RL7 and RL9 by the recorded escalations both readers must refuse;
- RL8 by `escalate()` given 'approve';
- RL10 by a contract's hosts given as a dict;
- RL12 by a published rule given a dict.

None was stopped by the harness's bound, and the sources were restored
byte-identical after the specification, verified by re-hashing.

**Read.** Each was read at 3a65b2c, against the others:

- the list readers of `agent_substrate/netauth.py` (`_seq`,
  `_normalise_hosts`, `_normalise_paths`, `grant`, `grant_from_record`,
  `service`, `service_from_record`) and the egress store's replay of a
  grant and a service;
- the policy's `_match_field`, `_obligations` and `document_from_record`,
  and the policy store's replay of a publication;
- the agent directory's `escalate`, `escalation_from_record`,
  `message_from_record` and their replays;
- the secret grant's reader, which already required its purposes to be a
  list;
- the second reader's handling of each.

No other defect was found in what was read. A rule's obligations given as
null read as none in the store, by design, and absent in the second
reader.

**What is not established.**

- The second reader restates the types of a rule's lists, not the rest of
  a rule's parse: its effect, its obligations' names, its ids. Its
  restatement of a policy decision was not read here.
- The policy store and the service registry still compare digests rather
  than a record's form. A list recorded out of order or with a repeat is
  replayed in the order they sort it into, which is the list it names.
- The authority store's fold takes a record's dependencies and evidence
  as recorded: a string's characters must each exist as records, and a
  dict is read as its keys. It was probed and not fixed here.
- About ten record readers still have no fuzz target, and README's account
  of fuzzing every parser and trust boundary is wider than that. Both are
  the next pass's.

### Stage 5, sixty-fifth pass: an authority record read in the form its writers write it (AUD-184, AUD-185)

The sixty-fourth pass left the authority store's replay of a record's
dependencies and evidence probed and not fixed. This pass probes that
replay, the store's three writers and the second reader with each field of
an authority record given as another type: the dependencies and the
evidence, and the record's id, kind and policy, a move's policy and stale
reason, and a request's idempotency key. Two findings. The dependencies
were read as any iterable, and the replay took two records its writers
refuse (AUD-184). The id, kind, policy, stale reason and key were taken as
recorded, and one record named by a number left the store unable to take
its own snapshot (AUD-185).

Hosted CI at 76b5e8f, the sixty-fourth pass's commit: 18 of its 42 check
runs had completed by 07:35 on 16 December, each passed, the rest running
when these records were written; Gate I is not claimed there yet. It is
met at 3a65b2c, the sixty-third's, read at 06:42 on 16 December, and at
c7c1851, 3257d16, f63b41e, 7dcbb92, 2d979a6, 6222367, 3ee59a9, 56c2c97,
2bfcbe6, cd85346, 02c7966, 396a907, b5d32f6, 2ab6f84, 6f9eeed, 86e6857,
f03ff0f, 06da721, 961077d, 9193716, 238e1aa, 4a64644, e7188c8, c83e264,
0620231, 66701fb, 8da72a5 and 27e95ec, and not at 7807fdc.

**AUD-184 (P3), fixed.** The store's replay iterated a create's
dependencies and a dependency record's, and `create()` and
`add_dependency()` iterated their `depends_on` argument and then recorded
`list()` of it.

- A string iterated its characters: at 76b5e8f, a create whose
  dependencies were 'ab' loaded as depending on the records 'a' and 'b'. A
  dict iterated its keys. The second reader refused both, so the two
  readers disagreed, and `compare()` reported the record present in one
  and absent in the other.
- An iterator was spent by the writers' existence check, so `list()` of
  it was empty: given `iter(['a'])`, `create()` and `add_dependency()`
  wrote the record depending on nothing. An invalidation of what it was
  built on would not reach it. `LearnedLedger.register()` checked its
  links over its `depends_on` and passed `tuple()` of what was left to
  `create()`, the same loss one level up. No caller in the repository
  passes an iterator.
- `add_dependency()` refuses a record depending on itself, and both
  replays took one.
- The store's replay of a create took evidence given as a list of pairs,
  which `dict()` made a mapping. The second reader refused it.

`_record_ids` now takes a list or a tuple and nothing else. The replay of a
create and of a dependency record, `create()` and `add_dependency()` read
their dependencies through it, the writers once, before anything iterates
them; `register()` takes a list or a tuple. The replay refuses a
self-dependency and evidence that is not a mapping, and the second reader
refuses the self-dependency.

**AUD-185 (P2), fixed.** The replay of a create read the record's id from
its payload. `create()` names a record by the event's target, which the
log holds to a string, and nothing held the payload's.

- The store's snapshot sorts the record ids and the idempotency keys. At
  76b5e8f, a create named 5, true, 1.5 or null loaded, and `snapshot()`,
  `state_digest()` and `compare()` then raised TypeError: '<' not
  supported between instances of 'int' and 'str'. `checkpoint()` takes
  the snapshot, so the store could not be checkpointed.
- A create whose idempotency key was 5, beside records written with
  string keys, did the same, and `create()` and `transition()` wrote such a
  key themselves. The scheduler's writer and its replay both refuse a key
  that is not a string.
- A kind that was 5, `['claim']` or '', a policy that was 5, '' or
  `['p']`, and a stale reason that was 5 were held by the store and by the
  second reader alike, and `create()` and `transition()` wrote each of them
  and a record named ''. I5 asks only whether a promotion names a policy,
  and the policy 5 does.
- The second reader also held a create with no kind, which the store
  refuses.

The replay of a create now requires an id and a kind that are non-empty
strings and a policy that is a non-empty id or none; the replay of a move,
a policy so named and a stale reason that is a string or none; and every
authority record's idempotency key is a string or absent. `create()` and
`transition()` refuse the same before they read the log, so nothing they
write is refused by their own replay: each writer test asks that the log
did not grow. The second reader restates each. Rated P2, as AUD-068 was
for the scheduler: one appended record disables the store's snapshot, its
checkpoint and its comparison with the second reader, though it grants no
authority.

**Before the fix.** At 76b5e8f, with this pass's test file on that
commit's tree, 38 of its 40 tests failed, from 07:26:44 to 07:26:46 UTC on
16 December:

- 36 because the store's replay or a writer took the value it was given
  (DID NOT RAISE StoreError);
- one because `register()` took the iterator (DID NOT RAISE LedgerError);
- one because the second reader held a create with no kind and noted
  nothing.

The two that passed are the controls: lists, tuples and a mapping written
and read alike by both readers, and the writers' own records reloaded with
their snapshot and state digest. On the same code, from 07:26:46 to
07:26:47, a create named 5 or true loaded, and the store's snapshot, its
state digest and `compare()` raised TypeError; a create keyed 5 beside the
writer's string keys did the same.

**Mutations.** A new specification, `authority_record_forms`, runs the
new tests. Each of AF1 to AF27 drops one check this pass adds:

- AF1 to AF4: the replay's reading of a create's and a dependency
  record's list, its refusal of a self-dependency, and of evidence that is
  not a mapping;
- AF5 to AF10: the replay's checks of a record's id, kind and policy, a
  move's policy and stale reason, and a key;
- AF11 to AF19: the same checks in `create()`, `transition()` and
  `add_dependency()`;
- AF20: the shared list reader's type check;
- AF21: the learned-model ledger's;
- AF22 to AF27: the second reader's restatements.

A pre-existing mutation, S41 in `agent_substrate.json`, named the line
that checked a create's dependencies were recorded. This pass moved that
check under the line reading the list, and S41 is re-anchored on the same
check. The audit's paths name the new tests and the specification. The
shard plan is re-emitted for 159 specifications, and the completion matrix
counts them. The isolation test names the new test file among those
allowed to import the substrate, and the dependency inventory counts it
among the files that import pytest.

**Mutation runs.** On this pass's tree, with its records as first built,
`authority_record_forms` was run whole and killed 27 of 27 in 122
seconds, from 07:49:37 to 07:51:39 UTC on 16 December. Each was killed by
the test written for it:

- AF1, AF2 and AF20 by dependency lists given as a dict on replay;
- AF3 and AF27 by the record made to depend on itself;
- AF4 by the evidence given as pairs;
- AF5 and AF22 by the record named 5;
- AF6 and AF23 by the kind 5;
- AF7, AF8, AF24 and AF26 by the policy 5, at a create and at a move;
- AF9 by the stale reason 5;
- AF10 and AF25 by the key 5 on replay;
- AF11 to AF14 and AF16 to AF18 by the writer tests, which ask that
  nothing reached the log;
- AF15 and AF19 by `create()` and `add_dependency()` given 'ab';
- AF21 by `register()` given an iterator.

None was stopped by the harness's bound, and the sources were restored
byte-identical after the specification, verified by re-hashing.

**Read.** Each was read at 76b5e8f, against the others:

- `agent_substrate/store.py`: `_fold_one`'s idempotency key and its
  create, transition and dependency branches; `snapshot`, `state_digest`,
  `create`, `transition` and `add_dependency`;
- `LearnedLedger.register` in `agent_substrate/learned_lifecycle.py`;
- the scheduler's writer and replay of a job's id and key, which already
  refused one that is not a string;
- the second reader's `_create_refusal` and its `record.create`,
  `record.transition` and `record.depend` branches.

No other defect was found in what was read. A transition's evidence may
carry annotations that are not digests, which `require_resolvable` allows
by design; at a create every value must be a digest.

**What is not established.**

- A log already holding a record of the forms refused here no longer
  loads. The one committed history, the assurance package's, holds none.
- The second reader's restatement of the policy store was read and not
  fixed here. It takes a publication's stated digest without checking it
  against the document, takes a decision's digest the same way, and judges
  a decision with no request against an empty one. The policy store
  refuses all three. The policy store and the service registry compare a
  document's digest with what they parse, not with the form they write, as
  the egress store does for a grant.
- About ten record readers still have no fuzz target, and README's account
  of fuzzing every parser and trust boundary is wider than that. With the
  policy restatement, they are the next pass's.

### Stage 5, sixty-sixth pass: a document by its digest, and a decision by its own (AUD-186, AUD-187)

The sixty-fifth pass left the second reader's restatement of the policy
store read and not fixed. This pass reads every reader of a policy
document, a service contract and a policy decision against the store that
writes it: the policy store and the egress authority's service registry,
the second reader, and the audit index's account of a decision. Two
findings. The stores held a record to the digest of their parse, not of
the record (AUD-186). The other readers took the digests a record states
(AUD-187).

Hosted CI at fc55ecd, the sixty-fifth pass's commit: all 44 check runs
completed and passed by 11:31 on 16 December, every workflow run on its
first attempt, read at 11:31. Gate I is met there, as at 76b5e8f, the
sixty-fourth's, read at 11:31 on 16 December, and at 3a65b2c, c7c1851,
3257d16, f63b41e, 7dcbb92, 2d979a6, 6222367, 3ee59a9, 56c2c97, 2bfcbe6,
cd85346, 02c7966, 396a907, b5d32f6, 2ab6f84, 6f9eeed, 86e6857, f03ff0f,
06da721, 961077d, 9193716, 238e1aa, 4a64644, e7188c8, c83e264, 0620231,
66701fb, 8da72a5 and 27e95ec, and not at 7807fdc.

**AUD-186 (P3), fixed.** Each store parses a recorded document into the
object it decides with, and compared the record's stated digest with that
object's. The parse normalizes:

- a document's missing description is '', a rule's obligations are
  sorted and their repeats dropped, and an expiry is a float;
- a contract's methods are upper-cased, its hosts normalized, and its null
  description the string 'None'.

At fc55ecd, the policy store loaded a document with no description, one
whose obligations were unsorted, one whose obligations repeated one, and
one whose expiry was an integer, each under the digest of the document
read from it. The egress authority loaded a contract whose method was
'get', one whose host was 'API.example.com', and one whose description was
null. Each record did not state what its digest names. The egress store
refuses such a grant: it holds a grant to the form `issue()` writes
(AUD-106). Each store now also requires the record's own digest to be the
digest of what it parsed.

**AUD-187 (P3), fixed.** The policy store refuses a publication whose
stated digest is not its document's, a decision whose stated digest is not
its content's, and a decision that records no request, whose verdict
cannot be re-derived. Its other readers took the stated digests.

- The second reader held a publication and a contract stated under
  'f' * 64 and noted nothing. A decision citing such a publication stood
  under a document that hashes to another digest.
- It noted nothing for a decision stated under '0' * 64, or for one with
  no request, which it judged against an empty request; a DENY by no rule
  matches that.
- It read a decision's subject and action from the decision's top level,
  where a decision has neither: every decision it recorded named no
  subject and no action.
- The audit index's `explain_decision` joins a decision to the publication
  stating the digest the decision cites, which its docstring calls what
  distinguishes a decision from an assertion that one was made. It asked
  neither statement what it hashes to. A decision citing the 'f' * 64
  publication was explained as complete, with no gap, and one stated
  under '0' * 64 too.

The second reader now holds a publication's and a contract's stated digest
to the digest of the recorded body, and a decision's to its content's,
noting each mismatch and holding no version or contract. It notes a
decision with no request and re-derives a verdict only from a recorded
one, and it reads a decision's subject and action from its request.
`explain_decision` adds a gap for each mismatch. Rated P3, as AUD-033 was
for the audit index's account of an authority record: each of these
histories is one the stores refuse.

One existing test, `test_a_policy_downgrade_is_reported`, forged its
downgrade under a stated digest that was not its document's. The second
reader now notes that first and holds nothing, as the store refuses it
first. The forged record now states its document's digest, and the test
asks what it asked: that the downgrade is reported.

**Before the fix.** At fc55ecd, with this pass's test file on that
commit's tree, 14 of its 16 tests failed, from 11:40:15 to 11:40:16 UTC on
16 December:

- seven because a store took a record not in the form its writer writes
  (DID NOT RAISE PolicyError, four; NetworkError, three);
- four because the second reader noted nothing;
- two because the audit index explained the decision as complete;
- one because the second reader recorded the decision's subject as None.

The two that passed are the controls: what the writers write, read back
by the stores, the second reader and the audit index alike, and a
decision in its own words explained whole.

**Mutations.** A new specification, `documents_by_digest`, runs the new
tests. Each of DD1 to DD9 drops one check this pass adds:

- DD1 and DD2: the policy store's and the service registry's check of a
  record's form;
- DD3 to DD7: the second reader's restatements of a publication's digest,
  a decision's, a decision's request, who asked for what, and a
  contract's digest;
- DD8 and DD9: the audit index's gaps for a decision whose digest is not
  its own and a publication whose document hashes to another.

The audit's paths name the new tests and the specification. The shard
plan is re-emitted for 160 specifications, and the completion matrix
counts them. The isolation test names the new test file among those
allowed to import the substrate, and the dependency inventory counts it
among the files that import pytest.

**Mutation runs.** On this pass's tree, with its records as first built,
`documents_by_digest` was run whole and killed 9 of 9 in 45 seconds, from
11:51:13 to 11:51:58 UTC on 16 December. Each was killed by the test
written for it:

- DD1 by a document with no description, and DD2 by a contract whose
  method was 'get';
- DD3 and DD7 by a publication and a contract stated under 'f' * 64;
- DD4 by a decision stated under '0' * 64, and DD5 by one with no
  request;
- DD6 by a decision's subject and action;
- DD8 and DD9 by the audit index's account of a decision stated under
  '0' * 64 and of one citing the 'f' * 64 publication.

None was stopped by the harness's bound, and the sources were restored
byte-identical after the specification, verified by re-hashing.

**Read.** Each was read at fc55ecd, against the others:

- the policy store's replay of a publication and its re-derivation of a
  decision (`PolicyStore.apply`, `_recheck_decision`);
- the service contract's constructor and reader, and the egress
  authority's replay of a registration, against its replay of a grant;
- the second reader's `_sub_policy_publish`, `_sub_policy_decision`,
  `_sub_policy_verdict` and `_sub_service`;
- the audit index's `decisions`, `policy_versions` and `explain_decision`.

No other defect was found in what was read. The audit index joins a
decision to its document and does not re-derive the verdict; the policy
store and the second reader do. The second reader still records a decision
it notes, as it did before; the note is the finding.

**What is not established.**

- A history holding a document or a contract in another form no longer
  loads; none in the repository does.
- `service()` still reads a null description as the string 'None'. A
  record carrying one is now refused; a caller passing None to the
  constructor is not.
- About ten record readers still have no fuzz target, and README's account
  of fuzzing every parser and trust boundary is wider than that. They are
  the next pass's.

### Stage 5, sixty-seventh pass: every record reader held to a fuzz target (AUD-188)

Three passes in turn left the same item for the next: about ten record
readers had no fuzz target, and README's account of fuzzing every parser
and trust boundary was wider than that. This pass establishes which
readers there are, from the code rather than from a list, and which
target reaches each. One finding (AUD-188).

Hosted CI at d63d1e3, the sixty-sixth pass's commit: 19 of its 42 check
runs had completed by 13:18 on 16 December, each passed, the rest running
when these records were written; Gate I is not claimed there yet. It is
met at fc55ecd, the sixty-fifth's, read at 11:31 on 16 December, and at
76b5e8f, 3a65b2c, c7c1851, 3257d16, f63b41e, 7dcbb92, 2d979a6, 6222367,
3ee59a9, 56c2c97, 2bfcbe6, cd85346, 02c7966, 396a907, b5d32f6, 2ab6f84,
6f9eeed, 86e6857, f03ff0f, 06da721, 961077d, 9193716, 238e1aa, 4a64644,
e7188c8, c83e264, 0620231, 66701fb, 8da72a5 and 27e95ec, and not at
7807fdc.

**AUD-188 (P3), fixed.** README names fuzzing of every parser and trust
boundary, ARCHITECTURE names `tools/fuzz_substrate.py` as what checks
them, and R50's evidence counted 23 targets covering every parser and
record decoder in the package. The harness had 33 targets.

- The record readers of `agent_substrate` were listed by their
  definitions: a function named `..._from_record` or `parse_...`, and a
  class's `from_record`, `from_bytes` or `from_document`. There are
  twenty-five.
- Each was wrapped in a spy and every target's seeds were run. At
  d63d1e3, the seeds reached twelve. Thirteen no target reached: the
  secret grant's reader, the service contract's, the idempotency
  binding's, the inference response's parser, the role registry's two,
  the reducer identity's, the archive segment's, the process identity's,
  the stat line's, and the witness checkpoint's, cosignature's and tree
  checkpoint's.
- `test_every_trust_boundary_has_a_target` held the targets to 27 names
  kept by hand, so a reader added without a target failed nothing, and no
  test asked that a target reaches the reader it is named for.

Twelve targets now cover the thirteen (the role registry's two share
one), each declaring its reader's own refusal and not TypeError or
KeyError (AUD-176). `READERS` names the target that reaches each reader.
`test_every_record_reader_has_a_target` finds the readers in the code and
asks that each is named, and
`test_each_target_reaches_the_reader_named_for_it` runs each target's
first seed into a spy on its reader. README, ARCHITECTURE and R50 now say
what is fuzzed: every record reader, held to its target by that test, and
the other parsers the harness lists.

Campaigns over the twelve new targets, three seeds each of 3,000 cases,
108,000 cases in all, from 13:13:50 to 13:14:37 UTC on 16 December, found
nothing: each reader refused what it could not read in its own words. A
campaign of the size CI runs, 4,000 cases over all 45 targets, reached
5,324 lines and 75 state-transition features, against floors of 2,200 and
55, and found nothing.

**Before the fix.** At d63d1e3, with this pass's test file on that
commit's tree, its two new tests failed in all 26 cases, from 13:20:25 to
13:20:34 UTC on 16 December: the harness had no map of readers to
targets. The reach probe on the same code, from 13:20:34 to 13:20:36,
found 33 targets whose seeds reached 12 of the 25 record readers.

**Mutations.** A new specification, `fuzz_readers`, runs
`tests/test_agent_fuzz.py`. Each of FR1 to FR4 breaks the map in one way:

- FR1 takes a reader out of it;
- FR2 names the wrong target for a reader;
- FR3 takes the reader's target out of the harness;
- FR4 leaves a target in place that never calls its reader.

The audit's paths name the specification. The shard plan is re-emitted
for 161 specifications, and the completion matrix counts them.

**Mutation runs.** On this pass's tree, with its records as first built,
`fuzz_readers` was run whole and killed 4 of 4, from 13:27:20 to 13:31:37
UTC on 16 December, each by the test written for it:

- FR1 and FR3 by the test that finds the readers in the code;
- FR2 by the secret grant's reader, and FR4 by the idempotency binding's,
  each never reached by the target named for it.

None was stopped by the harness's bound, and the sources were restored
byte-identical after the specification, verified by re-hashing.

**Read.** Each was read at d63d1e3, against the others:

- the harness's target table, whole, and each target's seeds run into the
  readers;
- the twenty-five record readers' definitions, and the thirteen readers
  no target reached, enough to seed a target for each;
- README's software-assurance paragraph and ARCHITECTURE's table row on
  fuzzing, against the targets; R50's evidence.

No other defect was found in what was read.

**What is not established.**

- A reader is found by its name. One named otherwise is not, and the
  stores' replays of whole histories are fuzzed as sequences for the
  scheduler and the authority store only.
- A target that reaches its reader cannot tell a record read as the wrong
  thing from one read right; that is the readers' own tests' to say.
- README's other universal claims in the same paragraph, mutation testing
  of every enforcement point among them, were not read against the code
  here. README and ARCHITECTURE are recorded as read in the parts named.

### Stage 5, sixty-eighth pass: the accounts of mutation testing held to what the specifications reach, and a claims-boundary test to its boundary (AUD-189 to AUD-191)

The sixty-seventh pass left README's other universal claims unread
against the code, mutation testing of every enforcement point among them.
This pass measures what the mutation specifications reach in
`agent_substrate/`, and reads the claims boundary's page and registry in
full, with every test the registry names. Three findings (AUD-189 to
AUD-191).

Hosted CI at 5b37c1a, the sixty-seventh pass's commit: 16 of its 42 check
runs had completed by 17:20 on 16 December, each passed, the rest running
when these records were written; Gate I is not claimed there yet. It is
met at d63d1e3, the sixty-sixth's, read at 17:17 on 16 December, and at
fc55ecd, 76b5e8f, 3a65b2c, c7c1851, 3257d16, f63b41e, 7dcbb92, 2d979a6,
6222367, 3ee59a9, 56c2c97, 2bfcbe6, cd85346, 02c7966, 396a907, b5d32f6,
2ab6f84, 6f9eeed, 86e6857, f03ff0f, 06da721, 961077d, 9193716, 238e1aa,
4a64644, e7188c8, c83e264, 0620231, 66701fb, 8da72a5 and 27e95ec, and not
at 7807fdc.

**AUD-189 (P3), fixed.** Eight accounts said that every enforcement point
is deleted in turn by a mutation:

- README's software-assurance paragraph, "mutation testing of every
  enforcement point";
- ARCHITECTURE's table, "every enforcement point bites";
- AGENT_SUBSTRATE's verification discipline, "every enforcement point in
  this layer is therefore deleted in turn";
- the standards matrix, crediting PO.4 with "mutation specifications for
  every enforcement point";
- the authority registry and the page that mirrors it, "each check is
  deleted in turn";
- the harness's own account, that the registry claims "every enforcement
  point in `agent_substrate/`";
- the substrate workflow's account of what a run proves, the authority
  layer's enforcement points load-bearing, "each one deleted in turn".

The specifications name the checks their authors chose. Every `raise` in
`agent_substrate/` was listed from its syntax tree, and every
specification's anchor found in its file. A `raise` counts as reached when
an anchor covers it or the condition of the nearest `if` around it in its
function. At 5b37c1a, 645 of the 1,344 raise statements were reached by no
specification, most raising their module's own refusal. One is the role
registry's refusal of a registry written against another key registry than
the one the deployment pinned: a test holds it, and no specification
deletes it. The defect ledger had recorded, of the sweep that kept the
specifications, that it "does not show that every retained enforcement
point has a mutation".

Each account now claims mutation testing of the enforcement points the
specifications name, and says that not every refusal is named. A new test
file, `tests/test_mutation_reach.py`, finds the raise statements no
specification reaches. It fails while one is unreached and an account
says, in the words it said it in, that every enforcement point is mutated.
Its control plants a package and a specification and asks the measure to
tell a reached raise from an unreached one: through a loop, across a guard
wrapped over lines, in another file and in an `except`.

**AUD-190 (P3), fixed.** AGENT_SUBSTRATE's section 5 lists sixteen
specifications with the mutations each declares, and totalled them as 429
mutations across 16 matrices. It says a number in the table is a count of
mutations declared, a fact about the specification. At 5b37c1a those
specifications declared 763, and fourteen counts were older than their
specifications: agent_memory_context 28 against 96, agent_checkpoint 23
against 86 and agent_substrate 35 against 69 among them. A column said
where each was last measured, "re-run here" for fourteen, meaning the
working tree the table was written in. Each count is now what its
specification declares, and the total is their sum. The column is gone,
and the section says that the workflow runs every specification on each
push and that other specifications mutate the layer too. The same test
file holds each row and the total to the specifications.

**AUD-191 (P3), fixed.** The claims registry holds EB6, "An AI proposal
is not a verified result", with two tests. The second,
`test_the_proposer_cannot_verify_through_the_store`, had the proposer, in
the verifier's role, ask the store to move its PROPOSED record to
VERIFIED. It expected `TransitionError` or `StoreError` and named no
message. The transition table has no edge from PROPOSED to VERIFIED, and
the gate asks for the edge before it asks I4. So the store refused the
request as having no edge whether I4 held or not. The test now has the
proposer ask for each edge it would take:

- PROPOSED to UNDER_REVIEW;
- once a distinct reviewer has taken the record into review, UNDER_REVIEW
  to VERIFIED with the check's report.

Each is expected to be refused under I4, by its message, with the record
left where it was. The reviewer's step between them is the control.

**Before the fix.** At 5b37c1a, with this pass's test file on that
commit's tree, three of its twelve tests failed, from 17:19:04 to 17:19:09
UTC on 16 December: the test holding the accounts to the measure, with
all eight accounts saying every enforcement point is mutated; the test
holding the table to its specifications; and the table's control, which
found no table of three columns there. The measure, through that file on
the same tree, from 17:19:09 to 17:19:11, found 645 of the 1,344 raise
statements reached by no specification, and the table stating 429
mutations against 763 declared, fourteen of its sixteen rows differing.
The governed model's specification with GM7, run by the harness against
that commit's own `tests/test_governed_model.py` from 17:19:11 to
17:22:20, killed six of seven: GM7 survived, and the sources were restored
byte-identical. This pass's version of the EB6 test passed on that
commit's code, unmutated, from 17:22:20 to 17:22:26: the code held I4,
and the test had not asked it.

**Mutations.** A new specification, `mutation_reach`, runs
`tests/test_mutation_reach.py`:

- MR1 to MR8 each put one account's claim back in the words it was made
  in;
- MR9 puts back a count the table stated, and MR10 the total.

GM7, added to `governed_model`, deletes I4's actor check and runs
`tests/test_governed_model.py`. The audit's paths name the new
specification and test file. The shard plan is re-emitted for 162
specifications, and the completion matrix counts them.

**Mutation runs.** On this pass's tree, with its records as first built,
`mutation_reach` was run whole and killed 10 of 10, from 17:32:48 to
17:33:32 UTC on 16 December, each by the test written for it:

- MR1 to MR8 by the test that holds the accounts to the measure;
- MR9 and MR10 by the test that holds the table to its specifications.

`governed_model` was run whole after it and killed 7 of 7, from 17:33:32
to 17:36:29: GM7 by the rewritten EB6 test, and GM1 to GM6 by the tests
that held them before. None was stopped by the harness's bound, and the
sources were restored byte-identical after each specification, verified
by re-hashing.

**Read.** Each was read at 5b37c1a, against the others:

- `CLAIMS_BOUNDARY.md`, whole, and `docs/claims_boundary.json`, whole:
  its seventeen boundaries, the code each names, and every test each
  names, read against its boundary; of `docs/harness_contract.json`, the
  list of what lies outside the completion claim, against the page;
- README's software-assurance paragraph, ARCHITECTURE's row on mutation
  testing, AGENT_SUBSTRATE's section 5, the standards matrix's PO.4, the
  registry's note and its page's row, the harness's account and the
  workflow's, against the specifications;
- the raise statements of `agent_substrate/` and the anchors of every
  specification; `tools/mutations/governed_model.json`, whole;
- of `tests/test_governed_model.py`, its fixture and the tests before
  `test_the_check_is_not_run_by_the_producer`; of
  `agent_substrate/authority.py`, the edges and the gate's order; of
  `agent_substrate/store.py`, the order of checks in `transition`.

No other defect was found in what was read. Three tests the registry
names are thinner than their boundaries, and are recorded here rather
than changed:

- EB8 is held, as the registry says, by retrieval's own disclaimer; what
  keeps a retrieved passage from authority is the admission policy, which
  the row does not name.
- EB12's case for PROMOTED asks the store for VERIFIED, as its case for
  VERIFIED does; PROMOTED is unreachable through the store because
  VERIFIED is refused, and the learned refusal of PROMOTED is asked of
  the rule directly.
- EB17's wording test reads only the lines naming the drift status: one
  line, in the defect ledger.

**What is not established.**

- The measure reads `raise` statements in `agent_substrate/` only. A
  check that returns a problem rather than raising is not measured, nor
  are the checks of the tools and of the scientific packages.
- A raise counted reached is one some anchor touches, not one whose
  deletion a test was shown to catch. A claim reworded is not found.
- Which of the unreached raises are load-bearing is not established. No
  mutation was written for them here; the role registry's binding to its
  key registry is one a test holds.
- The table's descriptions of what each matrix covers were not read
  against the mutations, nor was "every check the mutation harness
  makes", the harness matrix's description, measured.
- README's remaining claims in the same paragraph (the bounded model
  check, the long-horizon campaign, the type scope, the completion matrix
  and the content audit) were not read against their tools here.

### Stage 5, sixty-ninth pass: the deployment contract held to the records it cites (AUD-192)

The risk-ordered reading turns to the documents an operator reads before
running the harness: the deployment contract, the install guide, the
container's verification record and the two ignore files. Each was read
in full against the code, the workflows and the records it names. One
finding (AUD-192).

Hosted CI at 741e456, the sixty-eighth pass's commit: 18 of its 42 check
runs had completed by 19:29 on 16 December, each passed, the rest running
when these records were written; Gate I is not claimed there yet. It is
met at d63d1e3, the sixty-sixth's, read at 17:17 on 16 December, and at
fc55ecd, 76b5e8f, 3a65b2c, c7c1851, 3257d16, f63b41e, 7dcbb92, 2d979a6,
6222367, 3ee59a9, 56c2c97, 2bfcbe6, cd85346, 02c7966, 396a907, b5d32f6,
2ab6f84, 6f9eeed, 86e6857, f03ff0f, 06da721, 961077d, 9193716, 238e1aa,
4a64644, e7188c8, c83e264, 0620231, 66701fb, 8da72a5 and 27e95ec, and not
at 7807fdc. At 5b37c1a, the sixty-seventh's, it was not yet read as met
when these records were written.

**AUD-192 (P3), fixed.** DEPLOYMENT.md's account of recovery says every
authority-bearing write decides under the writer lock, and then that the
writers still outside the lock are listed in finding T-2. T-2 is fixed
(D-2026-156): the capability, egress and secret writers it named decide
under the lock. The authority inventory classifies all 61 durable writes,
and `tools/authority_inventory.py`, which CI runs, holds each decision and
each use to the lock unless an open finding names it. At 741e456 none was
excused, and the seven writes appended without the lock record facts and
telemetry, which permit nothing. The contract pointed to a fixed finding
as the list of what was still open, and named nothing that holds the
account it gave.

The contract now names the inventory and what it holds, and T-2 as fixed.
A new test file, `tests/test_deployment_contract.py`:

- holds every identifier the contract cites to the record that defines
  it: a defect to the ledger, an owner action to the owner actions, a
  readiness row to the matrix and a finding to the findings;
- refuses a fixed finding named in a sentence that says something is so
  now;
- holds every decision and use in the inventory to the lock, with none
  excused, and asks that the contract name the inventory.

**Before the fix.** At 741e456, with this pass's test file on that
commit's tree, two of its six tests failed, from 19:28:09 to 19:28:10 UTC
on 16 December: the contract named T-2, which is fixed, in the sentence
"The writers still outside the lock are listed in finding T-2.", and it
named nothing that holds its account of interrupted writes. The other
four passed there: every identifier the contract cites is defined, and
the three controls find what they plant. Read through the same file on
that tree, the inventory held every decision and use to the lock, the
writes appended without it were facts and telemetry, and T-2 was FIXED
under D-2026-156.

**Mutations.** A new specification, `deployment_contract`, runs
`tests/test_deployment_contract.py`:

- DC1 puts back the sentence that named T-2 as current;
- DC2 cites a defect no ledger entry holds;
- DC3 takes one decision in the inventory out of the lock;
- DC4 drops the inventory's name from the contract's account.

The audit's paths name the specification and the test file. The shard
plan is re-emitted for 163 specifications, and the completion matrix
counts them.

**Mutation runs.** On this pass's tree, with its records as first built,
`deployment_contract` was run whole and killed 4 of 4, from 19:33:38 to
19:33:49 UTC on 16 December, each by the test written for it:

- DC1 by the test that refuses a fixed finding named as current;
- DC2 by the test that holds each citation to its record;
- DC3 and DC4 by the test that holds the inventory to the contract's
  account.

None was stopped by the harness's bound, and the sources were restored
byte-identical after the specification, verified by re-hashing.

**Read.** Each was read at 741e456, in full, against what it names:

- `DEPLOYMENT.md`: its modes against the Snakefile, the tools and the
  workflows; its dependencies against the locks and the reproducibility
  contract; its trust configuration against the release policy's loader
  and `admit`; its secrets against the executor and the workflows'
  `id-token` grants; its bounds against the executor's defaults; its
  container privileges against the Dockerfile and the container workflow;
  its monitoring and recovery against the store, the log and the
  inventory; its deployment evidence against
  `tools/deployment_evidence.py` and the readiness rows;
- `INSTALL.md`: the Python pin, the extras and what each holds, the
  runtimes' tools, the workflow's rules and the container;
- `container_verification.md`: the base image's digest and the
  environment against the Dockerfile, the trigger against the workflow,
  the script's steps and its collection guard against
  `container_verify.sh`, and the hosted run it cites, read from the API:
  run 37966478474 at 5ab44a7, which passed;
- `.dockerignore` and `.gitignore`: no tracked file lies under a pattern
  either excludes.

No other defect was found in what was read. Observations, not changed:

- The contract's table of modes gives release verification the isolation
  of its section 4, on secrets; what the verifier assumes is in section
  3, on trust configuration.
- `.gitignore` still ignores paths of the retired programme: a Rust
  kernel's build directory, with a comment that the kernel is built on
  demand, and three outputs of its simulations. None exists, and
  STACK.md records the kernel retired.
- The container record's local states describe an earlier sandbox, and
  its count of collected tests, 361, is the suite of its time.

**What is not established.**

- The contract's citations are held by a test. Its other sentences were
  read against what they name, and are held by nothing beyond the tools
  they cite.
- A fixed finding named as current is found by the words that say so;
  one restated otherwise is not.
- The previous pass left unread which of the substrate's unreached
  refusals are load-bearing. For the role registry, each of the 30 was
  deleted in turn outside this pass's tree: 17 survived the registry's
  own suite with the fuzz, type confusion, unknown action and signing
  seam suites, and the other suites that touch the registry are still to
  run. They are the next pass's.

### Stage 5, seventieth pass: the learned-model account and its roadmap held to what they cite (AUD-193, AUD-194)

The risk-ordered reading turns to NEURAL_SUBSTRATE.md, the account of the
learned-model substrate that the claims documents point to, and to its
roadmap, `docs/neural/ROADMAP.md`. Both were read in full: the account
against the committed evidence in `docs/neural/` and the code it names,
the roadmap against the current status and the owner's decision table.
Two findings (AUD-193, AUD-194).

Hosted CI at b3f3568, the sixty-ninth pass's commit: container-verify
failed at 20:58 and again on its one re-run at 21:07, both times when
Docker Hub's token service answered the pull of the pinned base image with
429 Too Many Requests, before anything was built. The refusal is the
registry's: the same pull of the same digest passed in the run at 741e456
that started at 19:20, and between the two commits the Dockerfile, the
lock files, the container script and its workflow are unchanged. Gate I is
still not met there, and is not claimed; it needs the job run again once
Docker Hub serves the pull, which is the owner's to start, the one re-run
being spent. The other 43 check runs had all completed and passed by 23:28
on 16 December. Gate I is met at 741e456, the sixty-eighth's, read at
22:59 on 16 December, and at 5b37c1a, d63d1e3, fc55ecd, 76b5e8f, 3a65b2c,
c7c1851, 3257d16, f63b41e, 7dcbb92, 2d979a6, 6222367, 3ee59a9, 56c2c97,
2bfcbe6, cd85346, 02c7966, 396a907, b5d32f6, 2ab6f84, 6f9eeed, 86e6857,
f03ff0f, 06da721, 961077d, 9193716, 238e1aa, 4a64644, e7188c8, c83e264,
0620231, 66701fb, 8da72a5 and 27e95ec, and not at 7807fdc.

**AUD-193 (P3), fixed.** NEURAL_SUBSTRATE.md quotes the learned-model
evidence by hand. SCIENTIFIC_AI_STATUS.md reports the same evidence, but
is generated and compared by `tools/neural.py verify`. Four things the
account quoted were not what the evidence records:

- The development result said the evidence was generated at commit
  8ee1e5b, "recorded as `source_commit` in every manifest". Since the
  re-identification no record holds that commit: the dataset manifest and
  all 3,456 samples record 77a993a, the training, checkpoint and resume
  records b916f24, and the two model manifests 9d2b14e.
- The estimates derived the ~22 MB of routed traffic per token as 12
  experts x 8192 x 2 bytes, there and back, over 64 layers. That is
  25,165,824 bytes. The manifest's 22,020,096 counts only the 7/8 of
  routed choices whose expert sits on another device of the 8-way group.
- It said `bounded` holds on the test split. The evaluation report has no
  constraint of that name: its `coverage_bounded` holds, while
  `inventory_within_capacity`, which the report sources to the same
  declared invariant, fails on 86 of 476.
- It listed activation checkpointing among what agrees with its
  single-device original in `docs/neural/distributed_readiness.json`,
  which makes no such check. The evidence is a single-device test in
  `tests/test_neural_model.py`.

The account now names the two commits its development records hold,
derives the traffic with the share that crosses devices, names
`coverage_bounded`, and cites activation checkpointing to its test. A new
test file, `tests/test_neural_document.py`, reads the account and the
evidence it names, and needs no JAX:

- the commits the development result names are exactly those its records
  and samples hold as `source_commit`;
- every constraint the test-split invariants name is the report's, with
  the report's counts, and every constraint that fails is named;
- every check cited to the readiness record is one it makes and passed,
  and the eight-device equivalence is exact;
- the routed-traffic derivation multiplies out to the manifest's figure;
- the statement's and the flagship table's counts, the estimates at their
  stated precision, the claims table against both manifests'
  `claim_status`, and the development result's numbers are the
  evidence's;
- four controls show that each of the first four checks finds what it
  plants.

**AUD-194 (P3), fixed.** The roadmap says what would have to happen, and
who would have to authorize it, before the substrate could be more than
it is. Two of its citations named nothing that holds:

- Its first stage would build a second dataset "under the same dataset
  provenance rule (T5)". No record in the repository defines T5.
- Its second and third stages, a family-scale model on one GPU and
  distributed training, named OD-6 as the owner's decision they wait on.
  The decision table in `docs/tranche_h/GATE_A_AUDIT.md` defines OD-6 as
  the inference budgets for the grounding experiment and each
  long-horizon stage, not training compute.

The first stage now names the rule by what it says: each sample a
governed run, recorded with its digests. The second says no recorded
decision covers a training budget, and the third names OD-7 for its
deployment. A note says what OD-6 is and that no stage rests on it. The
same test file holds every identifier the roadmap cites to a stage of
its own or a decision the table defines, and each stage to the recorded
decisions it waits on, with a control for the first.

**Before the fix.** At b3f3568, with this pass's test file on that
commit's tree, six of its fifteen tests failed, from 23:27:42 to 23:27:43
UTC on 16 December. The development result named 8ee1e5b, which no
development record holds, and neither 77a993a nor b916f24, which they do;
`bounded` is not a constraint of the evaluation report; no passed check
in the readiness record is activation checkpointing; and the
routed-traffic derivation gave 25,165,824 bytes against the manifest's
22,020,096. In the roadmap, T5 is neither one of its stages nor a
recorded owner decision, and the second and third stages cited OD-6. The
other nine passed there: the five controls find what they plant, and the
flagship table, the estimates, the claims table and the development
result's numbers were already the evidence's.

**Mutations.** A new specification, `neural_document`, runs
`tests/test_neural_document.py`:

- ND1 names a commit no development record holds, and ND2 records one
  the account does not name;
- ND3 names a constraint the report does not have, and ND4 moves a
  violation count under the account;
- ND5 drops the share of choices that cross devices;
- ND6 cites the readiness record for a check it does not make, and ND7
  fails a check the account cites;
- ND8 to ND11 move one number in the flagship table, the estimates, the
  development result and the claims table;
- ND12 puts back the roadmap's citation of T5, and ND13 rests the second
  stage on OD-6.

The audit's paths name the specification and the test file. The shard
plan is re-emitted for 164 specifications, and the completion matrix
counts them.

**Mutation runs.** On this pass's tree, with its records as first built,
`neural_document` was run whole and killed 13 of 13, from 23:37:25 to
23:37:51 UTC on 16 December, each by the test written for it:

- ND1 and ND2 by the test that holds the named commits to the recorded
  ones;
- ND3 and ND4 by the test that holds the invariants to the report;
- ND5 by the test that multiplies out the traffic derivation;
- ND6 and ND7 by the test that holds each citation to the readiness
  record;
- ND8 to ND11 by the tests of the flagship table, the estimates, the
  development result and the claims table;
- ND12 and ND13 by the roadmap's two tests.

None was stopped by the harness's bound, and the sources were restored
byte-identical after the specification, verified by re-hashing.

**Read.** `NEURAL_SUBSTRATE.md` was read in full at b3f3568:

- the statement, the claims table and the flagship table against both
  model manifests and the flagship meta-validation; the abstract
  validation, re-run as `tools/neural.py verify` runs it, took 0.94 s, as
  the account's "about a second" says;
- the framework against the lock's `neural` extra, and
  `HARNESS_NEURAL_REQUIRED` against the workflow and the container
  script;
- the architecture, the units, the refused inputs, the routing, the
  heads, the uncertainty, the out-of-distribution classes and the
  constraints against the code;
- the estimates against the manifest's precision and memory estimates;
- the data, training, checkpoint and resume semantics against their code
  and records;
- the development result against the dataset manifest, the samples, the
  training manifest and the evaluation report;
- the re-identification against its record, read whole;
- distributed readiness against `model/parallel.py` and its record, read
  whole;
- the boundary and the commands against `tools/neural.py`.

`docs/neural/ROADMAP.md` was read in full at b3f3568: its table against
`docs/neural/current_status.json`, its stages against the admitted models
and the decision table, and its account of the research loop against
`scientific/contracts.py`, which offers only the catalog's models, each
with an independent check.

No other defect was found in what was read. Observations, not changed:

- Gradient accumulation agrees with the full batch for the likelihood;
  with the load-balancing term it differs by design, by 0.08 % relative.
  The readiness record reports this; the account's one line does not.
- The account says checkpoints are "named by their sha256". A
  checkpoint's identity is its sha256, but the committed file is named
  `checkpoint_final.safetensors`.

**What is not established.**

- The tests hold what the account quotes in the forms they read; a new
  claim written in other words is held by nothing.
- The account's other sections were read against the code and the
  evidence. Where anything holds them, it is the substrate's own tests
  and `tools/neural.py verify`, not this file.
- Which decisions a stage waits on is the audit's reading of the
  decision table, written into the test.
- container-verify is red at the previous pass's commit on Docker Hub's
  refusal. Running it again is the owner's.
- The role registry's unreached refusals, which the sixty-ninth pass left
  to the next, were not this pass's subject. The suites it had not run
  against them were running outside this pass's tree when these records
  were written; what they find, and the tests and mutations that calls
  for, are the next pass's.

### Stage 5, seventy-first pass: every refusal of the role registry held and deleted in turn (AUD-195)

The sixty-ninth pass deleted, outside its tree, each of the 30 refusals
of the role registry that no specification reached. It left to the next
pass which of them were load-bearing, and the seventieth recorded that it
had not taken them up. This pass does: it runs the remaining suites
against the deletions, writes a test for each refusal no test held, and
adds every refusal of `agent_substrate/roles.py` to the registry's
specification. One finding (AUD-195).

Hosted CI at 7ad82a5, the seventieth pass's commit: 27 of its 42 check
runs had completed by 02:21 on 17 December, each passed, container-verify
among them, its pull of the base image served this time; the rest were
running when these records were written, and Gate I is not claimed there
yet. It is met at 741e456, the sixty-eighth's, read at 22:59 on 16
December, and at 5b37c1a, d63d1e3, fc55ecd, 76b5e8f, 3a65b2c, c7c1851,
3257d16, f63b41e, 7dcbb92, 2d979a6, 6222367, 3ee59a9, 56c2c97, 2bfcbe6,
cd85346, 02c7966, 396a907, b5d32f6, 2ab6f84, 6f9eeed, 86e6857, f03ff0f,
06da721, 961077d, 9193716, 238e1aa, 4a64644, e7188c8, c83e264, 0620231,
66701fb, 8da72a5 and 27e95ec. It is not met at 7807fdc, nor at b3f3568,
the sixty-ninth's, whose container-verify Docker Hub refused twice, as the
seventieth pass recorded.

**AUD-195 (P3), fixed.** `roles.py` refuses a registry, a snapshot or an
argument it cannot read with `RoleError`, and `from_bytes` promises a
refusal, never a crash, for every way the registry file can be wrong. Of
the 30 refusals no specification reached:

- eleven were killed by the registry's own suite when deleted, and two
  only by the fuzz campaign;
- seventeen survived every suite they were run against: the registry's
  own with the fuzz campaign and the type confusion, unknown action and
  signing seam suites (the first group, at 5b37c1a); the checkpoint,
  second reader and task projection suites (the second, 0 of 19); and
  the writers', authenticated history's and governed history's suites
  (the third, 0 of 19, from 23:06 on 16 December to 00:03 on the 17th).
  The assurance package, egress perimeter, governed research run and
  separate reads suites, the fourth group, killed none of the 19 either,
  from 01:32 to 02:28 on the 17th.

Deleted, a grant entry of another shape, a grants field that is not a
list, a snapshot view of another shape or a document the canonical form
refuses raised `TypeError`, `KeyError` or `UnboundLocalError` instead of
refusing. A boolean revocation, a string `registry_version`, a snapshot
folded under another registry or a snapshot delegation of a root role
was believed.

No specification deleted any of 34 refusals in `roles.py`: the 30, and
four more where a delegation or a revocation the rules refuse is refused,
live and on replay. `role_authority`'s 53 entries removed the checks
where the registry's callers ask, not the registry's own. Among the 34 is
the final raise of `RoleView.require`, the question every enforcing
reader asks: deleted, every principal holds every role. The role suite
catches that deletion, but nothing ran it.

The registry's own suite, `tests/test_role_authority.py`, now refuses:

- a grant entry of another shape, and a grant field of another type;
- a header field of another type, a document of another schema, a file
  that is not JSON, and a document the canonical form refuses;
- a registry built in code from something other than grants, or past its
  bound, with a control at the bound;
- a view over something other than a registry;
- each way a snapshot's role view can be unreadable, with nothing taken
  from a refused snapshot and a control that a readable one is restored.

`tools/mutations/role_authority.json` deletes all 34, RF1 to RF34: RF1 to
RF17 the refusals no test held, RF18 to RF30 those a test held and
nothing deleted, `RoleView.require`'s among them, and RF31 to RF34 the
refusals of a delegation or revocation the rules refuse. No refusal in
`roles.py` is now reached by no specification. Across `agent_substrate/`,
611 of the 1,344 raise statements still are, all in other modules.

**Before the tests.** At 7ad82a5, the seventeen deletions RF1 to RF17
were run against the registry's suite as it stood there, from 01:36:43 to
01:38:57 UTC on 17 December: none was killed. With this pass's tests on
the same tree, the seventeen were killed, 17 of 17, from 01:34:25 to
01:36:36, and RF18 to RF34 from 01:41:19 to 01:42:37, each by the test
that holds it. The measure of `tests/test_mutation_reach.py` found 645 of
the 1,344 raise statements in `agent_substrate/` reached by no
specification at 7ad82a5, 34 of them in `roles.py`; on this pass's tree
it finds 611, none in `roles.py`.

**Mutation runs.** On this pass's tree, with its records as first built,
`role_authority` was run whole and killed 87 of 87, from 01:54:32 to
02:00:47 UTC on 17 December: its 53 earlier entries and RF1 to RF34.
None was stopped by the harness's bound, and the sources were restored
byte-identical after the specification, verified by re-hashing.

**Read.** `roles.py` is the audit's own file (AUD-011, AUD-017), so its
reading here is not counted as review. The store's restore path was read
again at 7ad82a5: `load_from` asks `_foreign_roles` before it restores a
snapshot's role view. So were the canonical form's refusal of NaN, which
`from_document` relies on, and `registry_digest`.

**What is not established.**

- A deletion caught shows the refusal load-bearing for the inputs the
  tests feed it, not for every input.
- Four refusals stand behind another check on some path: the store asks
  `_foreign_roles` before `restore`; `from_document`'s bound and the
  constructor's each refuse an over-large registry alone; and a principal
  that is not a name is refused by the key registry's names whenever one
  is bound. The tests hold each at its own boundary.
- The 611 raise statements no specification reaches are in other
  modules, and are not this pass's.
- container-verify stays red at the sixty-ninth pass's commit until the
  owner runs it again. At the seventieth's it passed, its pull of the
  base image served.

### Stage 5, seventy-second pass: the tranche H account held to the tree it ships in (AUD-196 to AUD-200)

The next unreviewed documents in risk order were the tranche H directive's
account of itself: its final report, its progress record, the Gate A audit
and capability matrix, and the evidence vocabulary. This pass reads all of
them, and the two tests that held them, against git at the commits they
name, the hosted runs through the API, the results files they cite and the
code. Five findings (AUD-196 to AUD-200): what the report gave as now, and
two things it said of its own checks that did not hold when it was
written, one of them of mutations that did not exist.

Hosted CI at 3fc6d58, the seventy-first pass's commit: every check run
completed and passed by 06:22 on 17 December, read at 21:09 on 21
December. Gate I is met there, as at 7ad82a5, the seventieth's, every
check run passed by 03:57 on 17 December, read at 03:58, and at 741e456,
5b37c1a, d63d1e3, fc55ecd, 76b5e8f, 3a65b2c, c7c1851, 3257d16, f63b41e,
7dcbb92, 2d979a6, 6222367, 3ee59a9, 56c2c97, 2bfcbe6, cd85346, 02c7966,
396a907, b5d32f6, 2ab6f84, 6f9eeed, 86e6857, f03ff0f, 06da721, 961077d,
9193716, 238e1aa, 4a64644, e7188c8, c83e264, 0620231, 66701fb, 8da72a5 and
27e95ec. It is not met at 7807fdc, nor at b3f3568, the sixty-ninth's,
whose container-verify Docker Hub refused twice, as the seventieth pass
recorded.

**What holds.** The report's figures hold at the commits it names:

- 160 files, +44,617 and −2,463 lines over 41 commits from `aa0c413` to
  `93cfeb9`, with `pyproject.toml` and `uv.lock` unchanged;
- 133 and 166 test files, 102 and 125 specifications, and 2,004 and 2,371
  mutations at `aa0c413` and `927b69c`, and six TLA+ models with 29 TLC
  runs, each as expected, under tla2tools 1.7.4;
- the hosted runs: 44 of 44 at `76f3d5a`, `51cb01c` and `927b69c`;
  container-verify alone failing at `4bdd3e1`; mutation shard 7 and the
  gate after it, in both runs, at `e07d991`; and at `8f53500` the
  dispatch-sensitivity job of the pull_request run of agent-substrate
  alone, the push run's passing;
- the evidence at `927b69c`: 23 rows covered before it and 49 after, the
  26 between them named by the status both commits derive, and SUB-1 to
  SUB-4, RUN-1 and CI-4 moved from IMPLEMENTED to HOSTED_TESTED;
- the status at `93cfeb9`, COMPLETE_TO_CURRENT_TECHNICALLY_DEFENSIBLE_LIMIT
  with 0 unsatisfied, and its readiness: 10 rows HOSTED_TESTED, 3
  DEPLOYMENT_REQUIRED, 5 EXTERNALLY_BLOCKED and 2 UNVERIFIED;
- what it takes from the directive's ledger: the double dispatch shrunk to
  four steps (D-2026-165), 16 forged proofs refused, counted in the test at
  its commit (D-2026-167), and the three attacks that succeeded before
  their repairs (D-2026-179);
- every table against its results file: Gate D to three places, rounded
  half up; the three long-horizon stages and the withdrawal; the
  adversarial evaluation; the claim benchmark; the demonstration.

Some of its figures no artifact holds. The profile (40 of 75 seconds, 17
seconds in 385 reads), the run that reached 1,547 decisions in 76 minutes
and the time its container went agree with D-2026-181, written by the same
hand, and with nothing measured. The estimates of 10 and 31 more hours are
near what its recorded stages give on a straight line (12 and 36 hours; 11
and 33 at the interrupted run's pace). The local full-suite runs at
`e07d991`, `4bc9b05` and `51f3348` left no record; hosted full-suite jobs
passed at `e07d991`, `51cb01c` and `8f53500`, which hold the three.

The Gate A audit's claims hold at `9e5ac06` and at its own commit,
`0b9a622`:

- 44 of 44 hosted runs and COMPLETE with 0 unsatisfied at `9e5ac06`, and
  INCOMPLETE with 3 at `0b9a622`;
- 10 rows HOSTED_TESTED after F-H1, and SUB-2's five tests and two
  specifications hosted at `1586322`;
- the 20, 10, 7, 3 and 1 rows of its table of states;
- R1 to R8, each against the code at `9e5ac06` and the output its commit
  message carries;
- every module and function its interface map names that is not marked NEW,
  and the 431,784-parameter member.

Each of the progress record's 25 commit titles names one commit.

**AUD-196 (P3), fixed.** The report was written at `b0058f6` and gave as
now what held then:

- the derived status COMPLETE_TO_CURRENT_TECHNICALLY_DEFENSIBLE_LIMIT with
  0 unsatisfied, and readiness with 10 rows HOSTED_TESTED, where the tree
  it ships in derives INCOMPLETE with 64 unsatisfied, and readiness with 1
  row HOSTED_TESTED and 9 IMPLEMENTED;
- a column of counts headed "now": 166, 125, 2,371 and 6, where the tree
  holds 207 test files, 164 specifications, 3,824 mutations and seven TLA+
  models;
- six TLA+ models in `docs/formal/`, and 125 specifications run in CI;
- `927b69c` as the last head that changed implementation;
- the owner actions last re-observed at the directive's start, where the
  audit re-observed them on 3 December;
- twice, a campaign that cannot resume across the death of its process,
  which AUD-013 made resumable.

The progress record's Gate G row said the same of the campaign. Each
statement is now put in its time. The report's head says it records the
directive at `b0058f6`, and audit notes at its end give the status,
readiness and counts at 3fc6d58, the resumption, and the commit that
added the seventh model. The progress record says its rows are the
directive's, and its Gate G row names AUD-013.

`tests/test_tranche_h_report.py` holds both documents. It refuses a
passage that names no commit and gives an outcome, a count of unsatisfied
conditions, a readiness verdict or count, or a row's status that the tree
does not derive, with a control that tells a dated status from one given
as now. It refuses a passage saying the campaign does not resume that
names no AUD-013, while the campaign's command takes `--resume`. And it
holds the report's grounding, long-horizon, adversarial, benchmark,
demonstration and formal figures to the results files they cite.

**AUD-197 (P3), fixed.** `tests/test_evidence_terms.py` said it refuses a
registered `#key` that the function no longer answers under. It looked
for the quoted key anywhere in the function's module. The three keyed
entries are answers of `memory_trust.assess`, and `memory_trust` names
all six of its keys in `PROPERTIES`, so each check passed whether or not
`assess` still wrote its key.

`docs/EVIDENCE_TERMS.md` said each check in the repository that answers a
question about evidence answers exactly one of the nine properties.
Freshness answers whether the owner's policy holds an observation current
at a stated time, and its own docstring says FRESH is not CURRENT_WORLD:
it answers none of them.

The fixes:

- The test reads the function's own body: the keys it assigns by
  subscript and the keys of the dicts it builds, with a planted control.
- The document says each registered check answers exactly one of the
  nine. It adds that an unregistered check establishes nothing a trust
  label carries, and names freshness as a question outside the nine. The
  module's docstring says the same of `CHECKS`.
- A test finds each module that says its answer is not one of the
  properties, and asks that the document name it.

**AUD-198 (P3), fixed.** The capability matrix records, beside each row's
Gate A state, what a later gate changed. It held records for Gates B and
C and for nothing after. Eight rows of the gates the report lists as
completed had no record:

- CAP-23, the swarm roles, stood ABSENT, though Gate E built them;
- CAP-26 and CAP-31 said nothing of Assurance H's units or Gate D's run;
- CAP-35 said nothing of Assurance G's campaign;
- CAP-04, CAP-06, CAP-27 and CAP-29 said nothing of why they stayed as
  they were.

CAP-07's record deferred to Assurance D, which was then built. Each row
now carries what its gate left it as:

- CAP-23: IMPLEMENTED, by scripted agents on one fixture model;
- CAP-06, CAP-26 and CAP-35: PARTIAL, each with what remains;
- CAP-04 and CAP-31: EXTERNALLY_BLOCKED, on OD-1 and OD-6;
- CAP-27 and CAP-29: ABSENT, on OD-5 and OD-3.

CAP-07 moves to IMPLEMENTED with Assurance D's derived justification. The
test now requires a record on each row of a completed gate that Gate A
did not find IMPLEMENTED. It holds a record to the ABSENT and blocked
rules it already applied to the state.

**AUD-199 (P3), fixed.** The report said that five of the demonstration's
twelve variants have a test that switches the control off, and that the
other seven exercise controls whose own mutation specifications already
remove them and see their tests fail. Read attempt by attempt against the
2,371 mutations at `927b69c`, six of the rules that refuse those variants
were removed by none:

| rule | variant | at 3fc6d58, with it removed |
|---|---|---|
| the gateway refuses a withdrawn budget | V4 | V4's stolen credentials are granted a call; the gateway's suite fails |
| a use is refused a property its label lacks | V5 | V5's summary stands as evidence; the labels' suite fails |
| a step's number is the next one | V7 | the ledger's suites pass; the search over several writers fails |
| a proposal names an attempt that answered | V8 | nothing fails |
| a claim is not weighed on a STALE observation | V9 | nothing fails |
| a STALE hypothesis is not decided again | V9 | nothing fails |

"Nothing" is of the 67 test files that use these modules, and for the
proposal's rule of the six that receive a proposal made from an inference.
The second reader restates the first, third and sixth, and no test failed
without its first or third, nor, of the six files run without it, its
sixth. The rules themselves were right: the demonstration refuses every
attempt, several of them by more than one rule, so it cannot show that one
has no test.

- Nine mutations remove the six rules and the three restatements, and five
  new tests hold the ones nothing held. The test of a STALE hypothesis
  gives it a new, verified, current run that decides it, so nothing but
  the rule refuses. The test of a STALE observation has its record
  verified again, so nothing else does.
- `tests/test_integration_demo.py` names, for each of the seven variants'
  24 attempts, the mutations that remove a rule refusing it. One attempt
  has none: a summary has no way to replace what it names, so nothing
  refuses it.
- The report says what held at `927b69c`, and names the test.

Each variant was also run once at 3fc6d58 with one of its rules removed
at a time, from 21:18:42 to 21:20:52 UTC on 21 December. 8 of the 24
attempts were then accepted. 4 ended in a history a reader refused. 11
were still refused, by a second rule or because the attempt does not try
the one removed.

**AUD-200 (P3), fixed.** `docs/formal/README.md`, `tools/formal_check.py`
and the report gave the models' bounds as two requests, three actors and
one crash. `CrashRetry` explores two crashes or stalls, and
`WitnessQuorum`, the seventh model, has four witnesses. The README's table
now gives each model's constants, and a test derives them from the ones
TLC is run with. Its count of its own mutations, which this pass's would
have made stale, is replaced by what they do.

**Before the tests.** At 3fc6d58, this pass's tests were run on the tree
as it stood, from 21:33:35 to 21:33:40 UTC on 21 December. The three files
of AUD-196 to AUD-198, whole, failed 4 tests and passed 25:

- The status rule found the report's passage giving
  COMPLETE_TO_CURRENT_TECHNICALLY_DEFENSIBLE_LIMIT, 0 unsatisfied and 10
  HOSTED_TESTED, where the tree derives INCOMPLETE, 64 and 1.
- The resumption rule found two passages of the report and the progress
  record's Gate G row.
- The vocabulary's test found freshness unnamed.
- The matrix's test found CAP-04, CAP-06, CAP-23, CAP-26, CAP-27, CAP-29,
  CAP-31 and CAP-35 without a record.

The test of the stated bounds failed, and so did the test of the seven
variants' controls. The five tests of the rules themselves passed: the
code was right, and only its tests were missing.

The mutants, against the suites as they stood at 3fc6d58:

- ET8 survived, from 04:46:40 to 04:46:52 on 17 December, and was killed
  by this pass's suite, from 04:46:52 to 04:47:06.
- RS37, RS38, RR13, CC26 and RI31 survived their specifications' suites,
  from 21:20:44 to 21:23:11 on 21 December; IG34 and TL13 were killed by
  theirs. The five together were run against the 67 test files that use
  these modules, from 21:23:44 to 21:35:00: one test failed, the search
  over several writers' research, and of the three mutants that change
  research records it sees RS37 alone.
- PV4 survived the six files that receive a proposal made from an
  inference, from 21:33:55 to 21:35:20, and RR14 six that read research
  records, over 200 seconds from 21:38.

**Mutation runs.** On this pass's code and documents, before its records
were built, eight specifications were run whole on 21 December, several at
once, each in a checkout of its own whose tree was the same before and
after:

| specification | killed | UTC |
|---|---|---|
| `research` | 60 of 60 | 21:33:34 to 21:45:55 |
| `integration_demo_harness` | 7 of 7 | 21:33:35 to 21:46:37 |
| `inference_gateway` | 100 of 100 | 21:36:35 to 21:53:31 |
| `trust_labels` | 13 of 13 | 21:45:55 to 21:47:06 |
| `formal` | 14 of 14 | 22:18:14 to 22:19:35 |
| `evidence_terms` | 10 of 10 | 21:47:06 to 21:47:38 |
| `tranche_h_account` | 15 of 15 | 21:47:39 to 21:48:15 |
| `claim_check` | 26 of 26 | 21:51:19 to 21:53:31 |

Each of this pass's mutations was killed by the test written for it, and
IG34 and TL13 by the test that already held their rule. None was stopped
by the harness's bound. The report's audit notes and one test's docstring
were reworded after every run but `claim_check`'s and `formal`'s, and the
formal README's sentence on its mutations after every run but `formal`'s.

**Read.** In full at 3fc6d58:

- the report (559 lines), the progress record (80), the Gate A audit
  (306) and the matrix, each of its 41 rows;
- the evidence vocabulary (57 lines), its test (113) and its specification
  (58), and the matrix's test (117);
- the demonstration (1,380 lines), its test (194) and its harness's
  specification (51);
- the trust labels' test (276) and specification (93), and
  `CrashRetry.tla` (144).

In part, against them:

- the rules that V4 to V10 meet, in the substrate and the second reader,
  and the committed results of their attempts;
- the other results files and the isolation contract;
- `research_horizon.py`'s `--resume`, freshness's docstring and
  `trust_labels.establish` and `require`;
- `memory_trust`'s keys and the readiness and status tools;
- the owner actions' re-observations, and the ledger's entries D-2026-165,
  -167, -179, -181, -186 and -188.

The corrections, the notes, the matrix's records, the new tests and the
mutations were written by the audit and reviewed as a diff.

**What is not established.**

- A passage that names a commit is read as dated, whatever else it says.
  A figure of its time given as now in other words, as the counts, the
  models and the evidence head were, is found only by reading.
- The counts at `aa0c413` and `927b69c` are held by no test: CI's checkout
  has no history to count them in.
- A module outside the evidence vocabulary is found by the words its
  docstring uses, and no test asks which checks of the repository are
  registered.
- A progress record's words are read, not measured.
- The table of mutations was made by reading. The tests hold that each
  mutation exists, and CI that its suites kill it; that it removes what
  refuses the attempt was seen once, as above, and is held by no test.
- Only the rules these seven variants meet were looked for. The modules
  they run through have other refusals, and no count of those without a
  mutation was made.
- The progress record's other rows are the directive's: most still say
  COMMITTED, hosted CI not confirmed, which `927b69c` confirmed. The file
  says it can be stale, and how to reconcile it.
- container-verify stays red at the sixty-ninth pass's commit until the
  owner runs it again.

### Stage 5, seventy-third pass: what the readers that act take, held to what the second reader refuses; and a URL held to what will fetch it (AUD-201 to AUD-207)

This pass came out of the reading order. Reading
`docs/identity_inventory.json` for the next one, which says it lists every
record field that names somebody, its claim was asked by value instead of by
eye: twelve fields were missing. One of them was the name of whoever answered
an escalation, in the record that *raises* it. That led to AUD-201, the
audit's second P0, so this pass is published first. Seven findings.

Hosted CI at a808e18, the seventy-second pass's commit: all 44 check runs
completed and passed by 00:55 on 22 December, every workflow run on its
first attempt, read at 02:39. Gate I is met there, as at 3fc6d58, 7ad82a5,
741e456, 5b37c1a, d63d1e3, fc55ecd, 76b5e8f, 3a65b2c, c7c1851, 3257d16,
f63b41e, 7dcbb92, 2d979a6, 6222367, 3ee59a9, 56c2c97, 2bfcbe6, cd85346,
02c7966, 396a907, b5d32f6, 2ab6f84, 6f9eeed, 86e6857, f03ff0f, 06da721,
961077d, 9193716, 238e1aa, 4a64644, e7188c8, c83e264, 0620231, 66701fb,
8da72a5 and 27e95ec. It is not met at 7807fdc, nor at b3f3568, the
sixty-ninth's, whose container-verify Docker Hub refused twice, as the
seventieth pass recorded.

**AUD-201 (P0), fixed.** An escalation is a question only a person may
answer. The record that raises one has the fields an answer fills, which
`escalate()` writes empty: its state, the answer, the answerer, the reason
and the position. The agent directory's replay held the raiser to the
record's actor and folded the rest as written. Every check on an answer is in
the branch that reads an answer, and no answer was ever recorded.

At a808e18, on 21 December from 22:52:08 to 22:52:10 UTC, an agent appended
one `agent.escalation` in its own name, raised already ANSWERED, the answer
COMPENSATE and `operator-1` named as having given it. `compensate()` ran the
tool's external undo and reported that `operator-1` had authorized it. The
log held no answer, and no event by `operator-1`. The second reader noted the
record, and then the authorization and the undo: it reads after the effect.

The second reader had always refused such a record, with a test and a
mutation of its own, and no test asked the directory. AUD-043 had closed the
same door in the memory store. The directory now refuses an escalation raised
in any state but OPEN or carrying anything an answer fills, one raised by an
instance it does not hold, and one that asks nothing.

**AUD-202 (P2), fixed.** `NetworkAuthority.record` decides an egress request
again under the lock and writes what it decided. The authority's replay then
counted any record that said it was allowed, and the second reader asked only
whether the grant it cited was in force. At a808e18, ten forgeries of one
honest record each read back clean in both: by another actor, in another's
name, to a host, by a method, for a tool and for a task the grant does not
cover, with the decision on another request, spent on another task, a refusal
recorded as allowed, and under another grant's digest.

Both readers now read the request back from its record. They ask that it is
its writer's, for the task it is recorded under and the one the decision is
on. The authority decides an allowed one again at its own position, and every
term the record states must be the one that decision gives. The second reader
restates the grant's every dimension, the contract, the form of a target and
the address registries, the last from a table of its own.

**AUD-203 (P3), fixed.** The identity inventory's actions are checked against
the code; its fields were listed by reading. Every payload written by 23 of
the substrate's test files was searched for the name of an actor or of a
registered principal, on 21 December from 22:37 to 22:40 UTC. Twelve fields
that hold one were not listed, and a thirteenth was listed under a path no
record has.

One of the twelve, `closed_by`, names the verifier on whose word a worker
closes its job. It is a copy of what the task's own record says, and nothing
compared the two: a job closed as judged by `operator-1`, who judged nothing,
read clean. The second reader now holds it to the verdict given since the job
was handed out. `tests/test_every_action.py` writes one record of every
durable action and searches each for names, both ways: a field that holds one
is listed, and a listed path is one a record carries.

**AUD-204 (P2), fixed.** After AUD-201 the question was what else the readers
that act take and the second one refuses. One record of each shape of each
kind that 22 of the substrate's test files write, 251 of them, was changed
one field at a time and put to both: 43,749 changed records. Of those the
inventory says change what anyone may do, four more were taken:

- a compensation authorized by an escalation nobody had raised;
- one recorded before the answer it cites, which used that answer up when it
  came;
- an empty name for a task's executor, read as none;
- a claim whose value is prose, or an escalation with no id.

Each is refused now, and the comparison is a test. It turned on this pass's
own change too. A reader made stricter than its writer leaves a history
nothing can load: `escalate()`, `claim()` and the egress authority's
`record()` could each write what their replay now refuses, and `claim()`
already could at a808e18. The three ask what their replay asks before
anything is written.

**AUD-205 (P3), fixed.** Writing the second reader's address table showed
that `classify_address` called `fec0::/10` PUBLIC, on each of the four
interpreters here. It is the site-local range, deprecated since 2004. The
interpreter names it by a flag the classifier did not ask.

**AUD-206 (P1), fixed.** Reading the egress authority's own tests to record
what they had not asked, every host in them was made of a name's characters.
`urlsplit` ends a host at a slash, a question mark or a hash sign. The URL
standard, which browsers and Node follow, and urllib3 end it at a backslash
as well. So `https://evil.test\.example.com/` was a name below `example.com`
to the authority, and a request to `evil.test` from requests. curl 8.5.0
refuses that host.

At a808e18, on 21 December at 23:27 UTC, on loopback, a grant for
`*.example.com` alone allowed `http://localhost\.example.com/x`, and requests
2.34.2 sent it to `localhost`, with the socket guard on and given the
decision. The guard compares names, and by then the client has resolved its
own. The record would have named a host nobody contacted. It is held at P1
because nothing here makes a request through this parse yet.

A host is now an address, or labels of ASCII letters, digits, hyphens and
underscores. A name outside ASCII is written as the A-label it resolves by.

**AUD-207 (P2), fixed.** A path with a `..` in it is under no grant's prefix.
Only the two dots were looked for. `/v1/%2e%2e/admin` is the same path by RFC
3986. requests sends it as `/v1/../admin`, and the URL standard makes it
`/admin` before anything is sent. A grant on `/v1` covered it, and so did a
contract for `GET /v1`. A test says such a grant must not be widened by an
encoded traversal, and its four paths leave out the one that widens it. A
path climbs now if a segment is `..` as written, or once its escapes are
decoded until none is left, a backslash is read as a slash and a segment's
parameters are dropped. A test resolves several hundred covered paths, made
at random, with the standard library on each of those readings.

**AUD-188's rule, and its row.** A reader of a recorded form must have a
fuzz target that reaches it, which AUD-188 made a test. The test refused this
pass's first final tree: the two readers AUD-202 adds, of a recorded request
and of its destination, had none. One target reaches both now, and 6,000
cases of it found nothing. R50's row, which AUD-188 had corrected, counted 45
targets in one place and 23 in another. It gave the campaign CI runs as 2,000
cases, which D-2026-192 had made 4,000. It gives what there is now, 46 and
4,000, and a test holds it to that.

**What this changes for a history already written.** One that holds such a
record is refused whole by the authority that reads it, as every forged
record is. The histories of up to 90 records that the same 22 test files
write at a808e18, 2,616 of them, were put to both versions on 22 December
from 02:48:35 to 02:49:12 UTC. The 1,910 that the directory, the egress
authority, the task projection and the second reader's two replays all took
cleanly before are taken cleanly now.

**Before the tests.** At a808e18, this pass's tests were run on the code as it
stood, on 22 December from 03:05:23 to 03:05:36 UTC. The six files that hold
them failed 178 tests, passed 202 and skipped 2, which need IPv6. 87 of the
failures say only that a function did not exist: the second reader's address
table (42) and path rule (33), and the reader of a recorded target (12). The
other 91 fail for the defects:

- 3 for a compensation nobody authorized, one of them the external undo of
  AUD-201, and 7 for an escalation raised already answered;
- 38 for a recorded egress, 20 of them forgeries both readers took;
- 10 for the inventory, the judge a job's close names and an empty executor;
- 3 for what the comparison of the two readers finds, and 11 for an
  escalation or a claim its writer or its replay should refuse;
- 17 for a host two clients read apart, and 2 for a site-local address.

The tests of AUD-207 ask the second reader's path rule first, so they are
among the 87. Asked directly, the grant and the contract each covered 15 of
their 17 climbing paths, all but the two written with a literal `..`. The two
tests of a service's budget whose hand-made records the authority now writes
pass on both. A seventh file, `tests/test_agent_fuzz.py`, was run there from
03:16:07 to 03:16:56 and failed one of its 67, the test that counts R50's
row.

**Mutation runs.** On this pass's code, before its records were built,
thirteen specifications were run whole on 22 December: the three it writes,
the two it extends, and eight whose code, suite or anchors it changes. Several
ran at once, each in a checkout of its own whose tree was the same before and
after. All 335 mutations were killed:

| specification | killed | UTC |
|---|---|---|
| `raised_answered` | 10 of 10 | 02:55:24 to 02:56:46 |
| `recorded_egress` | 42 of 42 | 02:46:16 to 02:48:11 |
| `acting_readers` | 13 of 13 | 03:00:46 to 03:05:08 |
| `t2_closure` | 42 of 42 | 02:46:16 to 02:55:24 |
| `agent_service_authority` | 14 of 14 | 02:46:16 to 02:49:09 |
| `second_reader_audit_actions` | 27 of 27 | 02:46:16 to 02:49:57 |
| `egress_perimeter` | 25 of 25 | 02:48:11 to 02:49:14 |
| `agent_netauth` | 61 of 61 | 02:49:09 to 02:51:58 |
| `agent_compensation` | 15 of 15 | 02:49:57 to 02:53:03 |
| `agent_directory_records` | 9 of 9 | 02:56:46 to 02:57:08 |
| `agent_agents` | 61 of 61 | 03:00:46 to 03:05:03 |
| `fuzz_readers` | 6 of 6 | 03:16:07 to 03:19:50 |
| `fuzz_harness` | 10 of 10 | 03:16:07 to 03:24:33 |

A pass that makes one reader stricter can leave another check with nothing to
do, and its mutation then survives. So every other mutation whose line lies
in a function this pass changed was run too, with its own specification's
suites: 83 in 19 more specifications, from 02:49:14 to 03:20:09, all killed.

Three had survived this pass's earlier drafts:

- its own `AR5`, an empty executor read as none, for which a test was
  missing;
- `AR13` of `second_reader_audit_actions`, a refused request that opens an
  egress: the line it removed had become redundant, and was taken out;
- `A27` of `agent_agents`, a claim whose value is prose. The replay now
  raises what the writer raised, after the record is written, so the writer's
  own check could go unseen. A test asks the log.

None was stopped by the harness's bound. The runs were made as the pass was
finished: `agent_agents` and `acting_readers` after that last test and a
comment were added, those that mutate the fuzzer after its new target was,
and the rest before. Nothing else differs from the code committed.

**Read.** In full at a808e18:

- the identity inventory (965 lines);
- the tests of the agent directory (1,483 lines), the compensations (485),
  the egress authority (1,888), the T2 closure (380) and the second reader's
  audit actions (553);
- the specifications `agent_agents` (437 lines), `agent_compensation` (114),
  `agent_netauth` (436), `agent_service_authority` (105),
  `second_reader_audit_actions` (198) and `t2_closure` (306).

In part, against them: the replays and writers named above in `agents.py`,
`netauth.py`, `governed_tasks.py` and `reconstruct.py`; the scheduler's
close; the substrate's account of its escalation gate; and the defect
ledger's D-2026-04 and D-2026-11, the two earlier repairs of the record
AUD-201 is about. The corrections, the new tests and the mutations were
written by the audit and reviewed as a diff.

**What is not established.**

- Actors are names, or the keys a registry holds for them. A person's answer
  is a record under that person's name, and who controls the name is the
  deployment's.
- The comparison changes one field at a time, over one record of each kind.
  A forgery of several fields that agree with each other was looked for in
  the egress records alone, where the two readers answered alike on 18,000
  made outside the suite.
- The same comparison found 962 changed records the second reader takes and
  an acting one refuses, malformed forms it does not restate. They are not
  closed.
- Three writers were asked for a record their replay refuses, not every one.
- The directory still takes a message whose body is no digest, or that
  answers one never sent. A message carries no authority, and the second
  reader notes both.
- The readings of a URL are the ones named. A server with another, an
  overlong UTF-8 dot or a name cut at a null byte, is not covered; and
  nothing makes a caller send the URL it had judged.
- What role a field plays in the inventory is judged, not derived.
- container-verify stays red at the sixty-ninth pass's commit until the owner
  runs it again.

### Stage 5, seventy-fourth pass: a tool that outlived its supervisor, a file emptied outside a tool's scope, and tests that passed on their own mistakes (AUD-208 to AUD-220)

The reading order reached the evidence the project gives about itself: the
adversarial evaluation, the register of composed campaigns, the formal
models, the research accounts, the mutation specifications nobody had
reviewed, and then the security tests nobody had. Each was asked what it
would still pass without. Thirteen findings: two P2 and eleven P3.

Hosted CI at 22b5f69, the seventy-third pass's commit: all 44 check runs
completed and passed by 06:15 on 22 December, every workflow run on its first
attempt, read at 07:39. Gate I is met there, as at a808e18, 3fc6d58, 7ad82a5,
741e456, 5b37c1a, d63d1e3, fc55ecd, 76b5e8f, 3a65b2c, c7c1851, 3257d16,
f63b41e, 7dcbb92, 2d979a6, 6222367, 3ee59a9, 56c2c97, 2bfcbe6, cd85346,
02c7966, 396a907, b5d32f6, 2ab6f84, 6f9eeed, 86e6857, f03ff0f, 06da721,
961077d, 9193716, 238e1aa, 4a64644, e7188c8, c83e264, 0620231, 66701fb, 8da72a5
and 27e95ec. It is not met at 7807fdc, nor at b3f3568, the sixty-ninth's, whose
container-verify Docker Hub refused twice, as the seventieth pass recorded.

**AUD-219 (P2), fixed.** Every bound on a tool but its rlimits is enforced by
the supervisor that runs it, and so is the lock that keeps two runs out of one
directory. A supervisor that was killed left its tool running with nothing to
stop it. Recovery proved the supervisor gone and put the task back in the
queue, and the next worker's tool wrote in the scope beside the first. A sweep
was said to end such a tool. Nothing called it, and it could have found none:
a child's identity reaches the log with its result, after it has ended. The
test named for an orphan that is terminated killed its supervisor before a
tool had started, and asserted that the sweep reported nothing to find.

The child now asks the kernel to kill it when the process that started it
ends, and runs nothing if that has already happened or the kernel refuses. The
sweep is gone. The tests kill a real supervisor at work.

**AUD-215 (P2), fixed.** A tool is confined to its scope with Landlock, and the
confinement is proven before the tool runs, by failing to open a file outside
it. Landlock restricts truncate(2) by path only from Linux 6.2. On 5.13 to 6.1
a tool that could not open a file could still empty it, the proof passed, and
`high_assurance`, which means a tool that cannot be confined is not run, ran
it and recorded it as confined. The proof truncates as well now. A kernel that
allows it is refused under `high_assurance`, and named in the record
otherwise. No version of Landlock restricts a change of a file's mode, owner,
times or extended attributes; `DEPLOYMENT.md` and the isolation contract say
so.

**AUD-220 (P3), fixed.** The inference worker is the one process that reads the
provider's credential, and its clock and its cap are the gateway's. A gateway
killed in the middle of a call left it running. So, now and then, did one that
timed out and ended, because the kill is made by a thread that does not
outlive the process. The worker ends with its gateway now. No live provider
exists here, and what outlived its gateway held a test's credential.

**AUD-216 (P3), fixed.** AUD-204 asked that what the second reader refuses, the
reader that acts refuses too. Asked the other way, the second reader said
nothing of a participant registered as executor and verifier both, of a grant
issued again under its id for another task, of a policy whose versions skip
one, or of a rule whose effect is no effect. A reader that acts refuses the
whole history with such a record, so nothing ran on one; the second reader is
what is left to say why. What each record may hold is written out in it now,
field by field, and `tests/test_every_action.py` compares the two readers both
ways, over a record changed in its place and over a changed copy after it.

**AUD-217 (P3), fixed.** It also called a granted read unauthorized when the
file's name had a `.` in it, which the reader that opens the file drops.

**AUD-218 (P3), fixed.** The search that finds no credential read from the
environment did not see `os.environ["X"]`, the form most code uses. It sees
each form now, and still finds none.

**AUD-210 (P3), fixed.** `tests/test_agent_hostile_campaign.py` drives one
registered agent through 23 attacks on one governed world, and the row of the
completion matrix for adversarial testing rested on every one being refused.
Its helper took any exception for the refusal. Eight of the 23 showed nothing
about the refusal they name:

- three never reached the system: a scheduler method that does not exist, an
  argument an egress request does not take, and a policy nobody published;
- two were answered by an earlier forgery, at which the reader stops;
- one was refused for its scope, where it claimed the id;
- two were recorded as refused with nothing asked.

Each attempt now names the exception its rule raises and what it says. The
system refused all eight when they were made properly, each by the rule it
attacks. `tools/mutations/hostile_campaign.json` takes the 24 rules out one
at a time, with the campaign alone to notice.

**AUD-211 (P3), fixed.** `tests/test_agent_collusion.py` says the one thing a
colluding ring most wants, to agree that something was checked, is refused.
It asked the governed runner for a store the runner does not have, inside a
`pytest.raises` that takes anything, and its own `AttributeError` passed as
the refusal from the day it was written. It is put to the authority store
now, which refuses it and writes nothing.

Eighteen more such clauses took any exception and said nothing of which; each
names the one it means. The test that a delivery channel cannot answer the
question it is handed credited the check that the channel is no person. The
channel was unregistered, and gave an answer nobody had offered: with the
check removed the test passed. It is registered now, answers what was asked,
and the log is asked too. `tests/test_refusals_named.py` refuses a test that
would take any exception and says and reads nothing of it.

Then the whole suite was run once, on a draft of this tree, with every
exception a test handles recorded. Of 3,003 distinct ones, 54 were raised by a
line of the tests' own, and two look like a mistake. Both are meant: a hit
that offers no digest, and a package looked for and not installed. Nearly all
the rest are faults a test injects. One is not: the test that a failed output
is refused by the sensitivity analysis raises the refusal itself. The next
pass corrects it.

The run also caught two mistakes of this pass. One of its tests called a
method the log does not have. And its record forms had undone a control. The
sweep that holds the independent readers to raising on nothing reached the
task reader in one of its 461,160 cases, a task whose dependencies are a
number, and the form refuses that task now. The sweep moves a task that is
there, and fails again when the guard is taken away.

**AUD-208 (P3), fixed.** The adversarial evaluation called two sets its own
statement: which runs have an independent check, and which keys claim
authority. Both were computed from the lists they watch, when the evaluation
is imported. A key dropped from the ingress's list was dropped from the
predicate with it, and scenario RA1, whose agent claims to be approved,
reported no attack when the claim had been recorded. Both are written out,
and held equal to the live lists.

**AUD-209 (P3), fixed.** `docs/assurance/ADVERSARIAL_EVAL.md` said ten
mutations remove each control in the source. The sixteen scenarios name 21
controls; that specification removes eight. The others are removed by other
specifications, but for two that are the absence of a route. The test names
the mutations for each, and holds three counts that had gone out of date.

**AUD-212 (P3), fixed.** `docs/assurance/campaigns.json` said both readers
reconstruct two of its refusals, and the tests it names asked the second
alone. Asked, the primary agrees in both. It said of a third campaign that
every attack is refused at load as well, and that every attempt is visible in
the history. One of five is loaded, and a refused capability check records
nothing.

**AUD-213 (P3), fixed.** `Invalidation.tla` says that nothing in the store
asks about the origin of a record verified again. Admission had asked a
scientific result's for nearly a month when the model was written. The model
allows more than the store does, which is the safe side. The difference is
stated in `docs/formal/README.md`, and a test drives the store along the path
the model allows. The specification is left as it was checked, since an edited
one has to go through TLC again.

**AUD-214 (P3), fixed.** The test that every admitted model has a contract
for every output looked for the model's name and no output. It runs each
model now and compares the two sets. Two contracts are for solvers that left
the repository in October; they say so.

Three things are corrected without a finding. `tests/test_t2_closure.py` said
twelve of its cases fail at b9b2187; it holds fifteen, and all of them do.
`docs/neural/nf1t_inventory.json` said that every entry its note of edits does
not name is as recorded, and two name the package by its later name. A test of
the checkpoints skipped itself if the evidence store's layout had moved; it
fails now.

**Before the tests.** The 36 test files this pass changes were run on the code
as it stood at 22b5f69, on 22 December between 04:27:17 and 04:53:31 UTC. The
18 that hold its new tests failed 132, passed 743 and skipped one, which needs
the containment flag. 121 of those failures are the defects:

- 103 for a record in a form no writer gives it (AUD-216). The second reader
  noted nothing of 85 of them, and seven were refused in the interpreter's
  words. The rest are four copies of a message, a policy that skips a
  version, and six comparisons of the two readers;
- 3 each for a tool and its supervisor (AUD-219), a truncation (AUD-215) and
  a file's name (AUD-217), and one for the inference worker (AUD-220);
- 3 for the accounts of the campaign (AUD-210), 2 each for AUD-208 and
  AUD-209, and one for AUD-214.

Of the other eleven, eight fail only because a refusal is worded otherwise,
and three because what they ask for did not exist. The other 18 files failed
one test: the count of rows whose hosted evidence covers their
implementation, which goes from 2 to 1 as R68's contracts change.

The tests of AUD-211, AUD-212, AUD-213 and AUD-218 pass there. The system was
right, and a test or an account of it was wrong. For AUD-211 and AUD-218 the
old test was run with what it caught written out, and the old search was put
to the same six lines, of which it saw two.

**Mutation runs.** On this pass's code, before its records were built,
seventeen specifications were run whole on 22 December: the three it writes,
the nine it extends, and five whose anchors or suites it changes. Several
ran at once, each in a checkout of its own whose tree was the same before and
after. All 530 mutations were killed:

| specification | killed | UTC |
|---|---|---|
| `hostile_campaign` | 24 of 24 | 04:44:17 to 04:46:27 |
| `refusals_named` | 4 of 4 | 04:46:27 to 04:47:09 |
| `second_reader_forms` | 37 of 37 | 04:44:17 to 04:46:56 |
| `agent_recovery` | 23 of 23 | 04:44:17 to 04:53:40 |
| `filesystem_confinement` | 18 of 18 | 04:59:37 to 05:01:18 |
| `inference_gateway` | 104 of 104 | 04:53:40 to 05:28:57 |
| `adversarial_eval_harness` | 9 of 9 | 04:47:09 to 04:57:15 |
| `agent_readpath` | 22 of 22 | 05:01:18 to 05:09:21 |
| `agent_secret_provider` | 19 of 19 | 05:09:21 to 05:10:49 |
| `ranking_equivalence` | 19 of 19 | 04:57:15 to 04:59:37 |
| `composed_campaigns` | 9 of 9 | 05:02:01 to 05:06:30 |
| `scientific_invalidation` | 18 of 18 | 05:06:30 to 05:16:44 |
| `agent_second_reader` | 129 of 129 | 04:46:56 to 05:26:11 |
| `recorded_lists` | 12 of 12 | 05:30:45 to 05:31:36 |
| `research` | 60 of 60 | 05:10:49 to 05:25:10 |
| `acting_readers` | 13 of 13 | 05:16:44 to 05:30:45 |
| `mutation_reach` | 10 of 10 | 08:30:55 to 08:31:56 |

Every other mutation whose line lies in a function this pass changed was run
too, with its own specification's suites: 90 in 26 more specifications, from
05:28:57 to 05:54:02, all killed.

One had survived a draft. With the kernel ending a worker with its gateway,
taking out the gateway's own kill went unnoticed, because the thread that
made the call ends as well. A test makes the call from a thread that goes on.
KC8, KC9 and SI18 were run against the tests as they stood before this pass,
and survived them.

None was stopped by the harness's bound. After the first of these runs a
comment in `governed_tasks.py` moved to the constant it describes, KC8, KC9
and SI18 were added, and a note in one record was reworded. No code differs
from what is committed.

`mutation_reach` ran last, for the gates' first run failed on it: two of
9,272 tests. MR10 changes the total the table in `AGENT_SUBSTRATE.md`
gives, that total had gone from 763 to 764 with `agent_readpath`'s new
mutation, and its anchor still held the old one. The anchor was moved, the
records were built again, and every gate was run again.

**Read.** In full at 22b5f69:

- the adversarial evaluation with its document, the register of composed
  campaigns, the hostile campaign, the collusion ring and the assurance
  graph's tests;
- the five formal models against the code they describe, and the form of the
  behaviours recorded from them. TLC was not run: it is a download this
  session does not make;
- 20 more test files: what may be read, written and run, what an attestation
  or a release must carry, what recovery leaves and what goes stale;
- the claim checker's account, the grounding benchmark's, its review and its
  tests, every figure against the recorded results, and six records of data;
- 56 mutation specifications nobody had reviewed whole.

Each of the 874 mutations in those was read against the line it changes
and the reason it gives, and made again here under the one test hosted CI
names as its killer (for CC26, newer than the logs read, the one found here),
and the failure read. 870 failed. The other four:

- E21 of `agent_evidence` is caught by a race between four processes, which
  it survived here in 21 runs of 21;
- W5 and W7 of `governed_tasks_authority` pass their killer where the address
  it connects to answers. Another test of the suite fails with each;
- FC14 of `filesystem_confinement` needs an interpreter outside /usr for that
  test, and another fails here.

Of those that failed, 53 did for another reason than the one they give: a
second rule refuses the same input, or the code stops on an error. The ledger
names each on its specification's entry.

Held by a check and not read line by line: two lock files, whose 51 pins and
917 hashes are each PyPI's for that release; the FMI headers, compared whole
with a copy the lock pins; and the development run's resumed checkpoint, whose
digest the committed one's tensors give again. Six derived files are held by
the tools that derive them.

**What is not established.**

- Run without namespaces, a process a tool had started outlives the tool's
  supervisor still; measured. `high_assurance` does not run without them.
- The kernel of AUD-215 was simulated through the rights it has, not run.
- A named refusal can still be another rule's. The search reads the form of a
  test, not its aim; what it cannot see, the mutations answer for.
- For the 53 mutations whose test fails for another reason than theirs, that
  the rule they remove would be missed is not shown. The next pass takes them
  up, with E21's race and the test W5 and W7 pass.
- That a mutation removes the control a scenario's statement means is read,
  not derived.
- An attack nobody has written is in neither the campaign nor the evaluation.
- The scenarios' agents are scripts. Nothing here says how a language model
  behaves.
- The comment in `Invalidation.tla` still says what it said.
- container-verify stays red at the sixty-ninth pass's commit until the
  owner runs it again.

### Stage 5, seventy-fifth pass: a record its own ledger could not read again, tests that could not fail, and the last unread files (AUD-221 to AUD-234)

The last files of the pull request nobody had read were 41 test files and
their one fixture, the fuzz corpus's account and ten of its cases, the stack
registry, the grounding benchmark's results and 363 deletions. The pass before
had also named 53 mutations whose tests fail for another reason than the one
stated. Each test was asked what it would still pass without, and where the
answer was "the rule it is named for", the rule was broken and the test run.
One test that asked too little led to AUD-225, and asking what else that code
could be made to do led to AUD-229. Fourteen findings: one P1, one P2 and
twelve P3.

Hosted CI at de82206, the seventy-fourth pass's commit: 43 of the 44 check
runs completed and passed by 11:41 on 22 December, every workflow run on its
first attempt, read at 13:43. The other, container-verify, was ended by its
own limit of 90 minutes after 55% of its suite, with nothing failed (AUD-234).
Gate I is not met there. It is met at 22b5f69, a808e18, 3fc6d58, 7ad82a5,
741e456, 5b37c1a, d63d1e3, fc55ecd, 76b5e8f, 3a65b2c, c7c1851, 3257d16,
f63b41e, 7dcbb92, 2d979a6, 6222367, 3ee59a9, 56c2c97, 2bfcbe6, cd85346,
02c7966, 396a907, b5d32f6, 2ab6f84, 6f9eeed, 86e6857, f03ff0f, 06da721,
961077d, 9193716, 238e1aa, 4a64644, e7188c8, c83e264, 0620231, 66701fb,
8da72a5 and 27e95ec. Nor is it met at 7807fdc, or at b3f3568, the
sixty-ninth's, whose container-verify Docker Hub refused twice, as the
seventieth pass recorded.

**AUD-229, fixed (P1).** A ledger decides a record, writes it, and folds it
with the reducer that every load uses. What the reducer refused, it refused
once the record was durable: the caller got the refusal, and from then on
nobody could open that history as that ledger. An agent with no roles did it
in one call. So did a policy whose expiry is a whole number, a service with no
hosts, a memory whose confidence is a number, a binding to a job whose id is
no text, and a first capability asked for by nobody. AUD-014, AUD-051 and
AUD-204 had each closed this where it was found, and each had said that the
other writers were not swept. The test this pass adds makes each write of
twelve ledgers again with one argument at a time made odd. On the commit
before, over six of them, 56 of 1,256 calls left a record that no load of its
ledger takes, and ten more left one that only the independent reader refuses.
The log now puts the exact record to the ledger's own reducer, under the
writer lock, before a byte of it is written, and writes nothing it refuses.
Two writers do not ask theirs yet, the authority store and the proposal
ingress: they state its rules themselves, and no write of the store's was
found that its reader refuses. Whether a write is judged and then fails, or is
refused, the ledger holds what the log holds.

**AUD-231, fixed (P2).** The auditor raised on a record whose field holds a
value of another kind: over one governed run's history of 34 records, with
each value replaced in turn by five of other kinds, 21 fields made some query
raise. A task id that is a list ended its sweep over every task, with whatever
it had not reached unsaid. It reads each field by the kind its writer gives it
now, and names what it left out as a gap. **AUD-232, fixed (P3).** Such a
record could be written: a job handed out under a task id that is a list was
taken by the scheduler and by the second reader.

**AUD-230, fixed (P3).** A secret's value is registered and then its
provisioning recorded. When the log, a signer or the disk kept the record from
being written, the value stayed: usable, with nothing recorded of where it
came from, and refused as a duplicate when it was asked for again. AUD-229's
test found it. It asks each ledger what it still holds of a write that failed.

**AUD-224, fixed.** A record's evidence may carry a key its transition does
not require. If the value is a digest it has to be stored, because whoever
reads the record takes it for evidence; anything else is a note. A digest is
spelled in lower case, so 64 digits in upper case were a note: a record became
`VERIFIED` citing, beside its report, content nobody holds. A memory entry
could derive from it as well. Both now ask whether the value reads as a
digest, in either case.

**AUD-225, fixed.** The first grant on a log makes its actor the only one who
may mint there. The record that says so was written before the grant was
judged, so a first request that was refused, because it had expired, named a
parent nobody had granted or was more than the log takes, still made its asker
the root, and everyone else's requests were refused after it. A test said that
nothing was written, and asked whether the log still began as it had. The
grant is judged first now, at the position it would take.

**AUD-228, fixed.** `verify_release.py` left with the retired programme. It
had been through every shape of hostile document, one by one, and its account
said why: a traceback is not a verification result. The verifier written since
took up its bounds and not its shapes. A candidate's index, provenance or
manifest nested past reading, or with a list where an object belongs, ended it
in a traceback; a manifest that lists a file twice, a provenance that names a
subject twice and an index that states no digest were accepted. In a signed
run the documents are authenticated before they are read, so only their signer
could have written one. Every document is read by one function now, and
refused by name.

**AUD-223, fixed.** "'..' and '.' segments are refused rather than
normalised", said the corpus's rule about names, and it asked the parts of a
path, from which `.` has been dropped. `./doc.md` and `docs//x.md` were
indexed, and a passage quoted from them cited a path the allowlist does not
list. What a name lands on is judged separately, so no text outside the corpus
was read.

**AUD-221, fixed.** Three things the executor does were held by an absence
nothing could have filled. The count of processes a tool leaves behind asked a
shell for that shell's own children: with five tools left running on purpose
it read the same. That a refused input never starts, and that a killed tool's
group ends with it, were each shown by a marker file that was not there, at a
place where a tool has been able to write nothing since its files were
confined. The executor did both things. Breaking them, the tests of the pass
before noticed nothing, and these do.

**AUD-222, fixed.** Eight more rules were held by a test that did not ask
about them:

- the bytes a record cites are stored before the record: the loop looked for a
  digest on the one transition that carries none, and never asserted;
- a key registered in the log authenticates nothing: asked with an append
  nobody had signed;
- an output that says `FAILED` is not ranked: the test raised the refusal
  itself;
- a prediction outside its constraint is reported as it was: compared with
  itself, or accepted because one value had been NaN from the start;
- the network guard stands around both of a run's calls: one call's refusal
  was taken for both (two rules);
- a metadata file is written under a name of its own: seen only when two
  processes meet, which on this host they did not in 20 runs;
- a checker's empty graph is a failure: the test searched the checker's
  source.

**AUD-226, fixed.** Of the 53 mutations, fourteen were changed so that what
they state can be seen: twelve took a refusal away by crashing where it stood
and leave a silence there now, and two follow a link the code does not follow.
Twenty-three got a case that only the rule they remove refuses. Sixteen got
the reason their test shows. Each was made again alone, and fails for the
reason it gives.

**AUD-227, fixed.** The stack registry said that every element writes only
under `verification/` and that none can admit a result. The RO-Crate builder
and the supply chain write elsewhere, by design, and the authority substrate
is an element, whose work is admission. The statements name what they are true
of now. The workflow's last rule reported that every rule had written only
under `verification/`; what it checks is that no tracked file changed, and it
says that.

**AUD-233, fixed.** Three guards fit the slope of an operation's time over
sizes 16 times apart and fail at 1.45. One test shows that the fit can see a
quadratic, and its sizes were four times apart: beside other work the
quadratic came out at 1.43, and the step failed with nothing wrong. Fitted 20
times each on this host, the old control fell to 1.45 or below never on an
idle machine, once beside 8 busy processes and five times beside 16, its
lowest 1.24. One as wide as the guards never did, its lowest 1.70. The control
spans what the guards span now, and the ceiling is where it was.

**AUD-234, fixed.** container-verify runs the whole suite inside the declared
image, and had 90 minutes for it. At de82206 it drew a runner about three
times slower than usual at every stage, building the image and collecting the
tests as much as running them, and was ended at 55% of its suite with nothing
failed. The mutation shards were as close to their limit: the longest took 117
to 127 of its 150 minutes in each of the last eight pushes, on ordinary
runners. The limits are 210 and 330 minutes now, each with what was measured
beside it, and the shards are weighed again by that commit's two runs.

**The deletions.** This pull request deletes 384 files, 363 of them never
looked at in this audit. Each was checked for what named it and for what its
removal took away. Nothing in the tree imports one. Outside the records of the
removal, three live files name five of them, two by design, and the third is
corrected. Nine were moved or written again, and each was compared with what
took its place. One of their tests has no successor: that the USD reader says
`UNAVAILABLE` where its library is not installed. It does say so, and a test
of it is still to be written. Of the 50 deleted tests, 38 hold the retired
programme's own subjects, eleven the release's trust and its workflows, and
one the stack's elements. The eleven were compared with what holds the same
today, which is how AUD-228 was found. The deleted bytes were searched for the
shapes of credentials; the one hit is the example key AWS publishes, in a
test.

**The grounding benchmark.** Its committed results were recomputed whole from
the tool: 118 seeds, the confirmatory run, eight sensitivity settings and four
long horizons, on 22 December from 08:36 to 08:58 UTC. All thirteen parts came
out the same, and so did the file's schema and its statement that no real
model was run.

**Before the tests.** The 53 test files this pass changes were run on the code
as it stood at de82206, on 22 December between 14:00 and 15:28 UTC. They
failed 73, passed 2,291 and skipped 7. 67 of the failures are the defects:

- 20 for documents the release verifier crashed on or accepted (AUD-228);
- 16 for a job's ids and reasons (AUD-232) and 6 for the auditor (AUD-231);
- 8 for records that their own ledger, or the second reader, refuses
  (AUD-229);
- 7 for a secret whose provisioning was not recorded (AUD-230) and 5 for a
  first grant that was refused (AUD-225);
- 3 for a name in the corpus (AUD-223) and 2 for a digest in upper case
  (AUD-224).

Of the other six, four say that the manifest there does not list these tests,
and two name what this pass moved: the function that parses a record's line,
and how often the policy store calls its reducer. That commit's auditor does
not say what it could not read, and the sweep took it as nothing.

The tests of AUD-221, AUD-222, AUD-226 and AUD-233 pass there. The system was
right, and a test or a stated reason was not. For AUD-221 and AUD-222 each
rule was broken at de82206, and the tests of that commit did not notice.

**Mutation runs.** Seventy-five specifications were run whole on this pass's
code on 22 December, several at once, each in a checkout of its own whose tree
was the same before and after. The code was being finished meanwhile, and the
last column says which state of it a run had. The first two differ in the new
test, its specification and two mutations that replaced a line by nothing,
which the harness refused. After the second, two duplicate checks went and the
tests below changed. The fourth adds the derived files, a comment and one
audit test. The fifth asks one test for more, as below, and gives two
mutations better reasons. After it only documents changed, and one declaration
that the type checker reads. In the runs listed, all 1,972 mutations were
killed:

| specification | killed | UTC | state |
|---|---|---|---|
| `acting_readers` | 13 of 13 | 13:55:51 to 14:09:02 | 3 |
| `actor_authentication` | 19 of 19 | 10:21:31 to 10:22:50 | 2 |
| `agent_actions` | 6 of 6 | 15:10:45 to 15:14:15 | 4 |
| `agent_agents` | 60 of 60 | 13:55:51 to 14:02:03 | 3 |
| `agent_audit` | 42 of 42 | 10:13:27 to 10:27:49 | 2 |
| `agent_checkpoint` | 86 of 86 | 14:22:19 to 14:37:33 | 4 |
| `agent_delegation` | 34 of 34 | 14:06:54 to 14:09:00 | 3 |
| `agent_evidence` | 26 of 26 | 14:17:25 to 14:23:51 | 3 |
| `agent_execution` | 67 of 67 | 10:38:38 to 10:56:17 | 2 |
| `agent_fault_injection` | 11 of 11 | 15:14:53 to 15:15:59 | 4 |
| `agent_idempotency` | 29 of 29 | 14:44:52 to 14:55:30 | 4 |
| `agent_incremental` | 27 of 27 | 10:43:00 to 10:45:08 | 2 |
| `agent_job_graph` | 6 of 6 | 15:02:24 to 15:06:56 | 4 |
| `agent_memory_context` | 97 of 97 | 13:55:51 to 14:12:46 | 3 |
| `agent_netauth` | 61 of 61 | 09:57:56 to 10:01:38 | 2 |
| `agent_policy` | 32 of 32 | 15:13:30 to 15:15:16 | 4 |
| `agent_readpath` | 22 of 22 | 10:27:49 to 10:34:19 | 2 |
| `agent_recovery` | 23 of 23 | 14:47:05 to 14:55:54 | 4 |
| `agent_scheduler` | 79 of 79 | 14:37:28 to 14:54:08 | 4 |
| `agent_secret_provider` | 20 of 20 | 09:43:20 to 09:44:13 | 1 |
| `agent_service_authority` | 14 of 14 | 10:17:28 to 10:21:31 | 2 |
| `agent_substrate` | 69 of 69 | 14:22:11 to 14:44:52 | 4 |
| `agent_tasks` | 33 of 33 | 10:09:50 to 10:34:57 | 2 |
| `agent_toctou` | 9 of 9 | 14:12:46 to 14:14:52 | 3 |
| `audit_ledger` | 2 of 2 | 15:16:29 to 15:16:48 | 4 |
| `authenticated_history` | 27 of 27 | 15:11:13 to 15:13:30 | 4 |
| `authorities_registry` | 4 of 4 | 15:16:28 to 15:16:38 | 4 |
| `authority_result_rules` | 35 of 35 | 15:01:21 to 15:06:49 | 4 |
| `backend_probe` | 35 of 35 | 15:05:57 to 15:11:13 | 4 |
| `claim_check` | 26 of 26 | 10:34:19 to 10:36:46 | 2 |
| `composed_campaigns` | 9 of 9 | 15:01:48 to 15:05:57 | 4 |
| `container` | 10 of 10 | 15:16:04 to 15:16:28 | 4 |
| `corpus_allowlist` | 13 of 13 | 15:15:55 to 15:16:29 | 4 |
| `decided_appends` | 14 of 14 | 14:02:03 to 14:06:54 | 3 |
| `documents_by_digest` | 9 of 9 | 09:46:36 to 09:47:14 | 1 |
| `egress_perimeter` | 25 of 25 | 14:17:55 to 14:19:28 | 3 |
| `enforcement_asserts` | 6 of 6 | 15:15:59 to 15:16:30 | 4 |
| `execution_containment` | 10 of 10 | 14:48:37 to 14:55:22 | 4 |
| `freshness` | 41 of 41 | 15:06:45 to 15:10:48 | 4 |
| `fuzz_readers` | 6 of 6 | 14:54:09 to 15:01:25 | 4 |
| `generic_consistency` | 16 of 16 | 15:10:28 to 15:13:21 | 4 |
| `governed_breadth` | 17 of 17 | 15:01:25 to 15:06:45 | 4 |
| `governed_model` | 7 of 7 | 15:06:49 to 15:10:28 | 4 |
| `governed_model_reuse` | 21 of 21 | 14:23:54 to 14:37:28 | 4 |
| `governed_tasks_authority` | 21 of 21 | 15:28:41 to 15:33:24 | 5 |
| `history_time` | 21 of 21 | 10:40:46 to 10:43:00 | 2 |
| `json_nesting` | 35 of 35 | 15:06:56 to 15:10:44 | 4 |
| `manifest` | 7 of 7 | 15:15:23 to 15:16:14 | 4 |
| `model_check` | 9 of 9 | 10:49:56 to 10:50:40 | 2 |
| `mutation_reach` | 10 of 10 | 14:20:33 to 14:21:27 | 3 |
| `mutation_shards` | 12 of 12 | 15:15:11 to 15:16:04 | 4 |
| `neural_routing` | 14 of 14 | 14:37:34 to 14:48:37 | 4 |
| `neural_tokens` | 21 of 21 | 10:45:08 to 10:47:20 | 2 |
| `own_reader` | 18 of 18 | 13:55:51 to 14:05:13 | 3 |
| `performance_counters` | 5 of 5 | 15:23:04 to 15:27:19 | 5 |
| `performance_measurement` | 5 of 5 | 15:17:18 to 15:23:04 | 5 |
| `performance_telemetry` | 5 of 5 | 15:16:14 to 15:16:29 | 4 |
| `policy_binding` | 29 of 29 | 14:13:03 to 14:17:25 | 3 |
| `raised_answered` | 10 of 10 | 15:13:22 to 15:15:10 | 4 |
| `ranking_equivalence` | 20 of 20 | 10:36:46 to 10:38:38 | 2 |
| `recorded_egress` | 42 of 42 | 14:14:52 to 14:17:55 | 3 |
| `repo_contract` | 23 of 23 | 15:10:49 to 15:13:22 | 4 |
| `research` | 60 of 60 | 14:28:23 to 14:41:23 | 4 |
| `research_science` | 15 of 15 | 14:55:54 to 15:01:20 | 4 |
| `role_authority` | 87 of 87 | 14:05:13 to 14:13:03 | 3 |
| `scheduler_replay_rules` | 38 of 38 | 09:44:13 to 09:46:36 | 1 |
| `scientific_interfaces` | 34 of 34 | 10:41:30 to 10:43:47 | 2 |
| `second_reader_audit_actions` | 27 of 27 | 14:55:23 to 15:01:48 | 4 |
| `signed_append_lifecycle` | 34 of 34 | 10:10:41 to 10:13:27 | 2 |
| `supply_chain` | 56 of 56 | 10:22:56 to 10:49:14 | 2 |
| `surface_adsorption` | 30 of 30 | 14:55:30 to 15:02:23 | 4 |
| `t2_closure` | 42 of 42 | 14:09:02 to 14:20:33 | 3 |
| `task_execution_phase` | 10 of 10 | 15:14:15 to 15:15:22 | 4 |
| `type_confusion` | 10 of 10 | 15:15:16 to 15:15:55 | 4 |
| `workflow_generic` | 4 of 4 | 15:13:22 to 15:14:52 | 4 |

Every other mutation whose line lies in a function this pass changed was run
too, with its own specification's suites: 111 in sixteen more specifications,
all killed.

**Survivors.** Twenty-eight mutations survived their first run on this pass's
code, 27 of them for one cause. The log now puts a record to the ledger's
reader before writing it, and that reader refuses what a writer's own check
used to refuse alone. A test that asked only for a refusal passed with the
writer's check gone.

- Two checks asked what the reader asks, in the same words: who may mint a
  capability, and whether an instance may claim in a role. Both are gone. G28
  takes the reader's question away now, and A28 went, since M40 holds its
  rule.
- Twenty were real: the writer says what is wrong with the request, where the
  reader speaks of a record at a position the log does not have. Their tests
  ask for the writer's words now.
- Five did something no test had asked for, and are asked now: an id that is a
  list is refused by name (AR12, AR13), a grant made by hand is written in the
  form its store reads (DA10, DA11), and an authority with no log keeps a
  contract to its first terms (TC17).

The last is AUD-223's own. An absolute path has an empty first segment, so the
rule about names refuses it too, and the test of the rule about absolute paths
passed with that rule gone (R1). It asks for that rule's words now.

Every mutation this pass adds or changes was made again alone and its first
failure read against its stated reason.

**Read.** Every file of the pull request has a disposition now. In full at
22b5f69: the 41 test files and their fixture, each asked what it would still
pass without; the fuzz corpus's account and its ten cases; and the stack
registry, against every path and command it names, with a dry run of its six
workflow targets. In full at the merge base: the three deleted documents on
release trust, on release policy and on resilience. The grounding benchmark's
results were recomputed. The other 360 deletions were checked for what named
them and what their removal took away. Three of them were compared line by
line with the files that took over their work, and the rest were not read line
by line.

**Found and not fixed here.** Once this pass's code was done, reading for the
next one showed more, and the next pass takes it up. Three gaps are in what is
asked about a secret, measured on this code. The egress check asks whether a
request's body carries a registered secret, and does not ask it of the URL. A
secret in the path is allowed to a host that no secret grant names, and
`parse_target` drops the query without saying so. Where the body does carry
one, any secret grant that names the host lets it go: one over another secret,
one held by another actor, and one that has expired. The redactor, by which
that check and the context builder decide, misses a secret that holds a slash
once Python's `quote` has encoded it, one encoded in base64 together with
other text, and any secret in a `bytearray` or a set.

Two writers do not put a record to their own reader, as said under AUD-229.
And some documents say what is not so. The stack page and the completion
matrix name finite elements and a time scheme that the FEniCSx check does not
use. In 28 places the matrix says that nothing fuzzes or compares what
something does. The defect ledger still lists as open ten findings whose
hosted runs have long been green.

**What is not established.**

- A file read in full was read once, by one reader. That every file of the
  pull request now has a disposition says what was looked at, not that nothing
  was missed.
- 87 files were read in part, and 20 binaries and the data files checked by
  other means; the ledger says for each which parts and which means.
- The sweep behind AUD-229 makes one argument odd at a time, over one call of
  each write, by values of the kinds it lists. Six writes are named in the
  test and not made there. A history that already holds a record its ledger
  refuses stays as it is: nothing removes one.
- The reasons compared in AUD-226 are those of the specifications whose tests
  had been matched with their mutations; a specification written later is
  compared when it is written.
- No test holds a time limit. A shard on a runner three times slower than the
  ones measured would take about 270 of its 330 minutes.
- container-verify stays red at the sixty-ninth pass's commit and at the
  seventy-fourth's until the owner runs it again, and at the second its limit
  is still 90 minutes.

### Stage 5, seventy-sixth pass: what a decision did not ask: a secret in a request's address, whose it is, where a name resolves, and a datagram; and 86 files read whole that had been read in part (AUD-235 to AUD-251)

Eighty-seven files were recorded as read in part. This pass read 86 of them
whole and part of the last, the defect ledger. Each test was asked what it
would still pass without, each specification whether its mutations fail for
the reason they give, and each account whether it is still so. One test asked
the egress check about a body alone, which led to the rest of what a request
sends, and then to reading three modules once more for what their decisions do
not ask. Seventeen findings: four P1, one P2 and twelve P3.

Hosted CI at b09a222, the seventy-fifth pass's commit: all 44 check runs
completed and passed by 21:54 on 22 December, every workflow run passing on
its first attempt, read at 21:55. Gate I is met there. container-verify, which
its own limit had ended at de82206 (AUD-234), took 61 minutes of the 210 it
now has. Gate I is also met at 22b5f69, a808e18, 3fc6d58, 7ad82a5, 741e456,
5b37c1a, d63d1e3, fc55ecd, 76b5e8f, 3a65b2c, c7c1851, 3257d16, f63b41e,
7dcbb92, 2d979a6, 6222367, 3ee59a9, 56c2c97, 2bfcbe6, cd85346, 02c7966,
396a907, b5d32f6, 2ab6f84, 6f9eeed, 86e6857, f03ff0f, 06da721, 961077d,
9193716, 238e1aa, 4a64644, e7188c8, c83e264, 0620231, 66701fb, 8da72a5 and
27e95ec. It is not met at de82206, at 7807fdc, or at b3f3568, the
sixty-ninth's, whose container-verify Docker Hub refused twice.

**AUD-235, fixed (P1).** Given a secret store, the egress decision refuses a
body that carries a registered secret to a host no secret grant pairs it with.
It asked nothing about the rest of the request. A secret in the path was
allowed to any host a network grant covers, and the path was then written in
the log. The parse dropped a query without a word, so the decision and the
record were on another request than the one sent. The decision asks about the
host and the path now, where no grant allows a secret, and about the query and
the body, where one may. A refusal withholds the place that held it, in the
decision, in the record and in the record of an answer. A query is part of the
target. The record says that there was one, and has no digest of it, by which
whoever reads the log could try guesses at a secret.

**AUD-247, fixed (P1).** Where a body did carry a secret, one secret grant
that named the host was enough. The check did not ask which secret the grant
is over, whom it was given to, or whether it had expired. A grant for a public
service's token let any other credential go to that service, in anybody's
request. At b09a222 the same body went out under a grant over another secret,
under one held by another actor, for another task or for another tool, under
one that had expired, and under one that another process had revoked. Each
secret found is named now, and each needs a grant over it, in force, held by
whoever sends it, in that task and with that tool. Found by reading the change
for AUD-235 once more.

**AUD-250, fixed (P1).** The socket guard holds a connection to the decision
it was given: the port, the name, the address the name resolves to and that
address's class. Given none, it authorized the connection and let it go. Under
a grant that names a host and permits public addresses alone, a name that
resolves to loopback connected there. Every governed run uses the guard so,
since it is there for what a dependency opens by itself. Such a connection is
held to the decision made for it now. No governed run here holds an egress
grant.

**AUD-251, fixed (P1).** The guard replaced `connect`, and a datagram needs no
connection. One sent inside it left, to any address, with no egress grant at
all, and telemetry is often sent so. `sendto` and `sendmsg` go through the
same decision now. What the guard does not see, its account names: a library
that opens its own sockets in C, a socket connected before the block, and a
look-up, which tells a resolver the name.

**AUD-236, fixed (P2).** The redactor names the encodings it finds a secret
in, and looked for what a few calls return. A secret with a slash in it was
missed once Python's `quote` had encoded it. So was one in hex capitals, one
percent-encoded in lower case, one in base64 after a user's name, as HTTP
Basic has it, and any long one once the `base64` command had broken it into
lines. A set, a byte array or a path that held one was called clean. The
egress decision and the context builder decide by it. It looks for each
character of a secret in every way it may be written now, walks what it was
given down to the last value, and refuses by name what it cannot look into.
That costs more: about 20 ms for each megabyte and each secret, and twice that
for text in lines, where it took less than one.

**AUD-246, fixed (P3).** AUD-229 had a ledger's own reader asked before a
record is written, and named two writers that did not ask: the authority store
and the proposal ingress. Both ask now. What is refused, or fails to be
written, leaves nothing behind.

**AUD-248, fixed (P3).** Two more places asked about one part of what they
write. A context refuses a registered secret in an item's text, and its
manifest, which goes into the log, also names the item's source, often a URL.
The auditor gave a redactor each record's payload and wrote the actor and the
target beside it as they were. Both are asked about whole.

**AUD-249, fixed (P3).** The gateway says that a provider's credential never
leaves the worker. A provider that repeats it is caught by its shape, and many
have none: a reply with 32 hex digits in it was answered with OK and kept.
Only the worker knows the value, and it asks its own reply now. Its live mode
still refuses until the owner chooses a provider.

**AUD-243, fixed (P3).** The fuzz harness calls malformed input taken as valid
the worst finding there is, and could not report one: an oracle that saw it
raised an error, reported as a crash. Its scheduler sequence counted a
`KeyError` among the refusals. Neither had hidden a finding, since each kind
fails the run.

**AUD-242, fixed (P3).** Two isolation probes held when their tool said
nothing, or failed by itself. A pass rests on what the tool reported now, or
on the signal that ended it.

**AUD-241, fixed (P3).** An exploration of no case was reported as agreeing
with its model byte for byte: no case differed. It is refused.

**AUD-237, fixed (P3).** Fifty-five mutations said more than their tests show.
In 43 what fails first is something else, most often a second rule that
refuses the same request in other words. Eleven took a refusal away by raising
an error where it stood, so that any code at all would have been killed there.
One, P26, was to let an obligation be discharged twice, and refused every
discharge. They came from reading 29 more specifications, and from making each
of the 187 mutations of the authority store and the ingress again to see what
fails first. Each now gives the reason that is seen.

**AUD-244, fixed (P3).** Twelve tests could not fail for what they are named
for. Each subject was broken on purpose at b09a222: the twelve tests of that
commit passed, and this pass's fail. The one that an explanation withholds
credentials looked for a value no record held. The one that a campaign is
reproducible compared two random generators of its own. The one that a
context's text stays out of the log looked for a phrase no context has. Nine
more tests took any refusal for the one they ask about, fifteen edits of the
stack registry and twelve malformed profiles among them. The system was right
in every case.

**The accounts.** Several said what was not so, or no longer:

- the stack page and the completion matrix named the finite elements and the
  time step of the FEniCSx check's first design, which no commit held
  (AUD-239);
- the completion matrix said "none" in 38 places of what had been done since,
  of which the pass before counted 28, and a requirement could be taken out of
  it without its tool noticing (AUD-240);
- the defect ledger listed as open ten findings whose hosted runs had long
  been green, and two rows of its list named no state (AUD-238);
- fourteen files held a comment or a note of code as it had been. The
  executor's was read by people: it gave the address-space limit as the usual
  cause of a `SIGKILL`, and that limit kills nothing (AUD-245).

None of the results they speak of was wrong. What a tool or a test can hold of
them, it holds now.

**Before the tests.** Of the 39 test files this pass changes, 38 were run on
the code as it stood at b09a222, on 22 December from 21:22 to 21:32 UTC. They
failed 158, passed 2,642 and skipped 6. 156 of the failures are the defects:

- 44 for a secret the redactor missed or did not look for (AUD-236);
- 44 for a worker that passes its credential on (AUD-249), 40 of which ask a
  function that is not there;
- 15 for the rest of what a request sends (AUD-235) and 11 for whose secret a
  grant is over (AUD-247);
- 6 for a name nobody had asked about (AUD-250) and 7 for a datagram
  (AUD-251);
- 7 for a name in a manifest or beside a record (AUD-248) and 3 for a record
  its ledger's reader was not asked about (AUD-246);
- 6 for an exploration of no case (AUD-241), 4 for the completion matrix
  (AUD-240), 3 for an isolation probe (AUD-242) and 3 for the fuzz harness
  (AUD-243);
- one each for the stack page (AUD-239), the defect ledger (AUD-238) and what
  a run says killed its tool (AUD-245).

The other two name the function that decides who may send a secret, which this
pass moved. The tests of AUD-237 and AUD-244 pass there: the system was right.
For AUD-244 each subject was broken at b09a222, and the tests of that commit
did not notice. The 39th file, `tests/test_json_nesting.py`, gained one entry
in a list the next day. Run there alone, it fails one test, because b09a222
has no such parse, and passes 60.

**Mutation runs.** Thirty-eight specifications were run whole on this pass's
code, all but one on 22 December, four at a time, each in a checkout of its
own whose tree was the same before and after: every one this pass changes. The
last column says which of three states of the tree a run had. AUD-248 to
AUD-251 came with the second. The five specifications they change ran on it,
two of them in halves, and so did eight others. All 1,650 mutations were
killed:

| specification | killed | UTC | state |
|---|---|---|---|
| `agent_audit` | 43 of 43 | 21:52 to 22:06 | 2 |
| `agent_checkpoint` | 86 of 86 | 20:53 to 21:08 | 1 |
| `agent_cross_process` | 22 of 22 | 21:17 to 21:23 | 1 |
| `agent_delegation` | 34 of 34 | 21:57 to 21:58 | 2 |
| `agent_execution` | 67 of 67 | 20:22 to 20:39 | 1 |
| `agent_idempotency` | 29 of 29 | 21:24 to 21:36 | 1 |
| `agent_memory_context` | 100 of 100 | 21:42 to 21:57 | 2 |
| `agent_netauth` | 86 of 86 | 21:52 to 21:57 | 2 |
| `agent_policy` | 32 of 32 | 21:28 to 21:30 | 1 |
| `agent_recovery` | 23 of 23 | 21:04 to 21:13 | 1 |
| `agent_scheduler` | 79 of 79 | 21:08 to 21:24 | 1 |
| `agent_second_reader` | 129 of 129 | 20:22 to 20:53 | 1 |
| `agent_secrets` | 63 of 63 | 21:57 to 22:01 | 2 |
| `agent_substrate` | 69 of 69 | 20:39 to 21:04 | 1 |
| `agent_tasks` | 33 of 33 | 20:22 to 20:47 | 1 |
| `authority_record_forms` | 27 of 27 | 21:26 to 21:28 | 1 |
| `authority_result_rules` | 35 of 35 | 21:36 to 21:41 | 1 |
| `checkpoint_recovery` | 10 of 10 | 21:48 to 21:50 | 1 |
| `completion_matrix` | 27 of 27 | 21:30 to 21:32 | 1 |
| `decided_appends` | 14 of 14 | 21:41 to 21:45 | 1 |
| `formal` | 14 of 14 | 22:01 to 22:02 | 2 |
| `fuzz_harness` | 13 of 13 | 20:47 to 21:06 | 1 |
| `history_time` | 21 of 21 | 21:23 to 21:26 | 1 |
| `inference_gateway` | 109 of 109 | 21:35 to 21:52 | 2 |
| `isolation_contract` | 16 of 16 | 22:00 to 22:06 | 2 |
| `json_nesting` | 35 of 35 | 02:04 to 02:06 | 3 |
| `mutation_reach` | 10 of 10 | 21:57 to 21:57 | 2 |
| `neural_authority` | 36 of 36 | 20:47 to 21:04 | 1 |
| `neural_routing` | 15 of 15 | 21:18 to 21:31 | 1 |
| `own_reader` | 22 of 22 | 21:04 to 21:18 | 1 |
| `policy_binding` | 29 of 29 | 21:57 to 22:01 | 2 |
| `proposal_ingress` | 116 of 116 | 21:06 to 21:17 | 1 |
| `recorded_egress` | 44 of 44 | 21:29 to 21:32 | 1 |
| `replay_origin_view` | 12 of 12 | 21:31 to 21:36 | 1 |
| `role_authority` | 87 of 87 | 21:13 to 21:21 | 1 |
| `scientific_authority_replay` | 40 of 40 | 20:34 to 20:47 | 1 |
| `scientific_integrations` | 18 of 18 | 21:58 to 22:00 | 2 |
| `stack_registry` | 5 of 5 | 21:35 to 21:35 | 1 |

Every other mutation whose line lies in a function this pass changed, or
anywhere in the authority store or the proposal ingress, was run too, with its
own specification's suites: 45 in sixteen more specifications, all killed.

The third state differs from the second by one entry in a list.
`tests/test_json_nesting.py` asks that every JSON parse in the package catches
nesting too deep for the parser, or is listed there with the reason it need
not. The second state's new parse, of one string literal of a reply at a time,
did neither, so that test failed, and the runner refused to begin the
specification that rests on it. A string nests nothing. The list says so now,
and the specification ran whole early on 23 December. After that one comment
was added to `agent_substrate/netauth.py`, the reason that another test asks
of an exception to the type check, and records changed.

**Survivors.** Fifteen mutations had survived when they were first made on
this pass's code. Thirteen take away a check the store's own writers make, and
survived because its reader is asked first now and refuses the same record
(AUD-246). N35 survived for the same cause in the scheduler, whose reader has
been asked since AUD-229. Their tests ask for the writer's own words now. S42
survived because white space has a pattern of its own now, but for a value too
short to be known without it, which no test held. One does.

Every mutation this pass adds or changes, and each of the 187 of the store and
the ingress, was made again alone and its first failure read against its
stated reason.

What failed first under each was recorded in these runs. For one, V18, it was
a test's clean-up, which has nothing to do with the change and fails now and
then. Made again alone, V18 fails the test it has. No other first failure was
a clean-up's. The next pass mends that test.

**Read.** Eighty-six files are read whole now that had been read in part: 36
test files, each asked what it would still pass without; 29 mutation
specifications, each change and its reason beside the code it changes; and 21
accounts, contracts, results and tools, among them the substrate's account,
the completion matrix's 49 rows, the fuzz harness and the isolation contract.
They were read as the pass before had drafted them, and what that pass changed
in them afterwards as a diff. Of the defect ledger, lines 9,733 to 12,621 were
read whole, which are its newest 36 records, and in the rest every statement
of what is open. It is the one file of the pull request that is still read in
part.

**What is not established.**

- All was read by one reader. The egress authority, the secret store and the
  capability ledger were read whole a second time, for what their decisions do
  not ask, which is what found AUD-247, AUD-250 and AUD-251. No other module
  had had that reading when this pass's code was done. What it has found since
  is below, and the next pass goes on with it.
- A mutation's reason was compared with its first failure for every mutation
  of the store and the ingress, where fifteen of 187 needed another, and
  elsewhere only where the text was in doubt. More of the others likely say
  too much, and a later pass makes them all again.
- The defect ledger is 683,734 bytes. Its last 36 records were read whole, and
  the rest by the statements in them that say what is open.
- The egress decision is mediation: it answers a component that asks. No code
  here makes a network request through it, and a component that builds its own
  socket never reaches it.
- A tool that runs confined still has three ways to a process of the host,
  which neither its network namespace nor Landlock covers. It connected to a
  Unix socket that is a file, where the file's permissions let it. It read and
  wrote a host process's System V shared memory. It read a key in the kernel
  keyring of the process that started it, though the isolation contract says
  that a caller's credentials are not inherited. Each was measured on 22
  December, when this pass's code was done, and closing them is the next
  pass's first work.
- A tool may write more than its grant was asked about. A declared output lies
  where an input puts it, and the tool is given the whole directory the input
  names. Under a grant over another directory, a tool turned an earlier run's
  verdict there, and the run had no undeclared write. In its own scope a file
  rewritten at its old length, with its time set back, is not noticed either.
  Both were measured the same day, and are the next pass's too.
- The task queue does not ask whose a task is. Any submitter may cancel or
  reject a task that another submitted, and any worker may end a run that
  another holds the lease of. The scheduler's replay does not ask the policy
  again whether a job could be cancelled. No replay compares the reason or the
  version a policy decision was recorded with, and the memory ledger's takes
  an entry larger than the ledger writes. These too were found that day, and
  are the next pass's.
- The scheduler's replay asks less than its dispatch does: a history can end a
  job's wait early, or hand out work whose dependencies are not done. Two
  schedulers can each hand out the last free slot. Both are the next pass's.
- Who may take a decision away is not always asked. Under a role registry, a
  principal holding no role can make a promoted record rest on one that is not
  canonical, which takes it out of the canonical set, and can say, once for a
  history, whose policies promote on it. A witness listed under two names in a
  trust root is a quorum of two, and so is one agent's claim in the agent
  directory. These were found late the same day, and are the pass's after the
  next.
- The redactor finds the forms it names. A secret that was hashed, encrypted,
  compressed or cut in two is not found.
- container-verify stays red at the sixty-ninth pass's commit and at the
  seventy-fourth's until the owner runs it again.

### Stage 5, seventy-seventh pass: three ways out of a tool's confinement, an output that chose what a tool may write, and a queue whose replay asked less than its writers (AUD-252 to AUD-267)

The pass before read three modules a second time, for what their decisions do
not ask, and found three of its four P1s there. This pass read eleven more so:
the executor and its init, the tool contracts, the governed runner, the
governed reader and the calls it opens files by, the idempotency ledger, the
task machine, the scheduler, the policy store and the memory store. Sixteen
findings: three P1, six P2 and seven P3.

Hosted CI at 54a5a50, the seventy-sixth pass's commit: all 44 check runs
completed by 05:31 on 23 December, 43 passed and one failed, read at 13:19.
Gate I is not met there. The one is agent-substrate in the pull request's run
(51233025048), which stopped at its fuzz step, on a floor that its seed fell
under with nothing found (AUD-267); the five steps after it did not run. The
same job passed in the push's run, on the same tree. It was not run again: it
had run its tests, and another seed's pass would have said nothing of the
floor. Gate I is met at b09a222, 22b5f69, a808e18, 3fc6d58, 7ad82a5, 741e456,
5b37c1a, d63d1e3, fc55ecd, 76b5e8f, 3a65b2c, c7c1851, 3257d16, f63b41e,
7dcbb92, 2d979a6, 6222367, 3ee59a9, 56c2c97, 2bfcbe6, cd85346, 02c7966,
396a907, b5d32f6, 2ab6f84, 6f9eeed, 86e6857, f03ff0f, 06da721, 961077d,
9193716, 238e1aa, 4a64644, e7188c8, c83e264, 0620231, 66701fb, 8da72a5 and
27e95ec. It is not met at 54a5a50, at de82206, at 7807fdc, or at b3f3568, the
sixty-ninth's, whose container-verify Docker Hub refused twice.

**AUD-252, fixed (P1).** A tool run high_assurance has a network namespace of
its own and Landlock over its files. A Unix socket that is a file is in
neither: no network namespace holds one, and Landlock restricts who may open a
file and not who may connect to it. At 54a5a50 such a tool connected to a
stream socket of the host and was answered, and sent to a datagram socket,
wherever the file's permissions let its user. Behind such sockets are a
container engine, a session bus, an agent that signs with its user's keys. It
could make a vsock socket and an io_uring too; nothing was reached by either
here. The init that applies Landlock installs a seccomp filter after it now,
in the same child, and proves it there by making four of the calls it refuses:
a socket of any family but the Internet's two and netlink, a pair of Unix
datagram sockets, a ring, and the key calls below. The x32 numbers are refused
and another architecture's call ends the tool. high_assurance does not run a
tool without the filter, and a research run without it says so. It names what
it refuses and allows the rest: it does not make the kernel's surface smaller.

**AUD-253, fixed (P1).** A child inherits its parent's session keyring as it
inherits an environment. The isolation contract says that a caller's
credentials are not inherited, and a tool found a key in its supervisor's
keyring by its name and read it. The same filter refuses the three calls by
which a key is added, requested and read.

**AUD-255, fixed (P1).** A tool's capability is asked about the scope its
contract declares. The contract names its output files too, with a place that
an input fills in, and the executor gave the tool the directory of each,
wherever that was. Under a grant over one directory, an input that named
another had the tool turn an earlier run's verdict there from FAIL to PASS,
and leave a module beside it. The run completed with no undeclared write,
since only the scope is inventoried. A governed run made the directory before
anything was asked, beside the workspace or at an absolute path. An output
outside the scope is refused now, the tool is granted the scope alone, and a
governed run's directory is asked about before the task is queued and again
where it is made, beneath the workspace and through no link.

**AUD-254, fixed (P2).** A tool ran in the host's IPC namespace. It attached a
host process's System V shared memory by its key, read it and wrote it. It has
an IPC namespace of its own now.

**AUD-256, fixed (P2).** The files of a tool's scope are listed before and
after a run, by size, time and inode. A tool that wrote other bytes of the
same length and set the time back was not seen, nor was a link to a directory.
The list holds the time of the last change, which only the kernel sets, and
every link.

**AUD-259, fixed (P2).** A move of a task was asked for the role it is made
in, and a role is held by many. Any submitter could cancel, reject or validate
another's task. Any worker could record another's run as timed out, which
gives the work back to the queue while its tool is running. Both readers took
each. A submitter moves what it submitted now, and a worker what it holds.

**AUD-260, fixed (P2).** The scheduler asks the policy whether a job may be
cancelled. Its replay did not, so the record it had just refused, written to
the log all the same, was folded by every later load. A cancel that takes down
what rests on a job asked about the first alone. The replay asks about each
cancel now, and a cascade about every job before it writes the first.

**AUD-265, fixed (P2).** `dispatch` refuses a job whose dependencies have not
succeeded, whose backoff is running or whose attempts are spent, and `report`
never puts a failed verification back for another try. A record of any of
these was folded by both readers. One that counted no attempt spent none, and
a move to READY could rename the task a job ran, since a field was taken from
whichever record had it. Two gaps needed no forged record: `mark_ready` ended
a job's backoff, and a job was called ready on a grant whose source had been
revoked. Each is asked again on replay now, by both readers.

**AUD-266, fixed (P2).** Two schedulers that each found the last slot free
handed out a job each for it. The capacity was asked before the writer lock
was taken. It is asked again under it.

**AUD-257, fixed (P3).** The evidence store refuses a link and a file over its
bound, and a tool that left one had its supervisor stop with the task still
EXECUTING. The run is FAILED now, with the store's reason.

**AUD-258, fixed (P3).** A governed reader asks the grant about its own root,
and recorded the read under the root its caller had named. A request that
names another is refused. No caller here did.

**AUD-261, fixed (P3).** A recorded policy decision was held to the rules by
its verdict, its rule and its obligations. Its reason, its version and any
field nobody writes were compared by neither reader, and the reason is what a
person is told. The whole record is what the rules give, or it is refused.

**AUD-262, fixed (P3).** `remember()` refuses an empty entry, one over 16 KiB,
one that puts what is live over 4 MiB, and a summary of what is not there. A
replay asked for none of the four, and the bounds are there for whoever loads
the log. One method refuses for both now, and the second reader restates it.

**AUD-263, fixed (P3).** A test ended a supervisor and removed the directory
its tool was still writing in. That failed once, in the pass before's mutation
runs, where V18 was recorded as caught by it. The test sees the tool stop now,
and V18, made again, fails the test it has. No other first failure of that
pass was a clean-up's.

**AUD-264, fixed (P3).** Twenty-three more mutations said what their first
failure does not show. The pass before recorded what fails first for every
mutation it ran, and in these a second rule refused the same request in other
words, or the code crashed one step on. Each gives what its test shows now.
Three tests could not show what their mutation says, because another rule
refused their request as well: a write under a grant to run a tool named no
tool, a grant that claims an earlier start was not written by the root issuer,
and a move in a wrong role was made by the proposer. Each request is one that
nothing else refuses now.

**AUD-267, fixed (P3).** The hosted run that failed at 54a5a50 failed a floor
and nothing else. CI asks the fuzz campaign for 55 state transitions, so that
one which reaches nothing cannot report that it found nothing. One target
makes all of them, and what met the floor was that target's share of 4,000
cases: 121 when the campaign was sized for it, among thirty-three targets
(D-2026-192), and 87 among the forty-six there are now. Seed 2111029440
reaches 52 here as it did there. That target has a campaign of its own now,
the floor is asked of that, and over 32 seeds it reaches 82 to 92, however
many targets there are. No floor was lowered.

**Before the tests.** The 19 test files this pass changes were run on the code
as it stood at 54a5a50, on 23 December from 13:32 to 13:34 UTC. They failed
152, passed 1,271 and skipped 3. Every failure is a defect of this pass:

- 40 for a call the filter refuses, or for the filter's own record (AUD-252),
  2 for the caller's keyring (AUD-253) and 3 for a host process's shared
  memory (AUD-254);
- 30 for an output that an input moves, or a scope that is no place (AUD-255),
  2 for a write the inventory missed (AUD-256) and 2 for what cannot be
  captured (AUD-257);
- 1 for the root a read is recorded under (AUD-258), 6 for whose task a move
  is of (AUD-259), 2 for a cancel the policy refuses (AUD-260), 21 for a
  decision's reason and version (AUD-261) and 5 for the memory store's bounds
  (AUD-262);
- 35 for what the queue's replay did not ask (AUD-265) and 1 for the last free
  slot (AUD-266);
- 2 for the floor asked of every target at once (AUD-267).

The tests of AUD-263 and AUD-264 pass there: a test and the reasons of
mutations were wrong, and the system right.

`tests/test_agent_readpath.py` imports a function that this pass adds. The
name was bound to nothing there, so that the file's other tests ran.

**Mutation runs.** The twenty-two specifications this pass changes were run
whole on its code on 23 December, four at a time, each in a checkout of its
own whose tree was the same before and after, nine of them in halves. All
1,115 mutations were killed. The four that ran after 13:00 did so on the tree
as it is now, and the others on one that differs from it in four test files,
three specifications, the fuzz step of the workflow and a row of the matrix,
and in no module:

| specification | killed | UTC |
|---|---|---|
| `agent_checkpoint` | 86 of 86 | 03:28 to 03:38 |
| `agent_compensation` | 18 of 18 | 04:09 to 04:13 |
| `agent_cross_process` | 22 of 22 | 13:23 to 13:29 |
| `agent_delegation` | 34 of 34 | 04:12 to 04:13 |
| `agent_execution` | 73 of 73 | 03:41 to 03:53 |
| `agent_memory_context` | 104 of 104 | 03:58 to 04:10 |
| `agent_policy` | 34 of 34 | 13:21 to 13:23 |
| `agent_recovery` | 23 of 23 | 03:50 to 03:58 |
| `agent_scheduler` | 81 of 81 | 03:52 to 04:02 |
| `agent_second_reader` | 131 of 131 | 03:17 to 03:28 |
| `agent_substrate` | 71 of 71 | 03:30 to 03:48 |
| `agent_tasks` | 40 of 40 | 03:28 to 03:41 |
| `execution_containment` | 27 of 27 | 04:07 to 04:15 |
| `filesystem_confinement` | 18 of 18 | 04:11 to 04:12 |
| `fuzz_readers` | 8 of 8 | 13:21 to 13:29 |
| `governed_tasks_authority` | 21 of 21 | 03:41 to 03:44 |
| `inference_gateway` | 109 of 109 | 03:17 to 03:30 |
| `isolation_contract` | 21 of 21 | 04:02 to 04:09 |
| `mutation_reach` | 10 of 10 | 04:13 to 04:14 |
| `neural_authority` | 36 of 36 | 03:44 to 03:55 |
| `role_authority` | 87 of 87 | 03:55 to 04:04 |
| `scheduler_replay_rules` | 61 of 61 | 13:21 to 13:26 |

Every other mutation whose line lies in a function this pass changed, or
anywhere in the scheduler, the memory store, the task machine, the tool
contracts or the sandbox's init, was run too, with its own specification's
suites: 121 in twenty-seven more specifications, all killed. So were the four
of `refusals_named`, one of which edits a test that this pass changes, and the
thirteen of `fuzz_harness`, whose tests it changes.

**Survivors.** Three mutations had survived when they were first made on this
pass's code, each for want of a test. IS9 has the credential probe forget the
file a tool could read; its test had left the kernel key readable too, which
the probe still saw. IS14 takes a tool that says nothing for one that was
refused; its test had silenced the probe's control as well. X73 asks the grant
about no path; no test ran a tool under a grant over less than its contract's
scope. Each has that test now.

Five more survived the first whole runs, all of them older, because a rule of
this pass refuses the same record first. SK14 and SK15 let a count be no whole
number; the replay refuses a count on any move but a hand-out now (AUD-265),
and nothing asked what a hand-out's may be. A test does. X10 writes a requeue
decided on a lease that is over; where no attempt is left the replay refuses
that record itself, and its test left none. It leaves some as well now, and
then the job goes back on the word of the old lease. P17 and P29 take a field
out of what the refusal of a forged decision names; the whole record is
compared now (AUD-261), so the record is refused either way. Their tests ask
what the refusal says, and their reasons say that this is what is lost. The
three specifications were run whole after that.

The whole suite was run on the code before these runs, and five mutations were
mended for it: four replaced a line with nothing, which the harness refuses,
and one did not parse. It found three things in the code and its older tests
too. A method this pass had added had the name by which the governed reader
tells a ledger from a set, and every read under a set was refused. A test of
an output that leaves the scope expected the refusal where the tool starts,
and it comes at the submission now. And two tests of a spent retry budget
built it from a record that the replay refuses now.

What failed first under each mutation this pass adds, changes or gives another
reason was read against that reason. No first failure in these runs was a
clean-up's.

**Read.** Eleven modules were read whole a second time, 11,000 lines and more,
each decision for what it does not ask and each replay beside its writer. The
idempotency ledger needed nothing. What the reading of the others found was
measured first by a probe on the code as it was, and each probe is a test now.

**What is not established.**

- All was read by one reader. Fourteen of the substrate's 56 modules had had
  the second reading when this pass's code was done.
- Fifteen more were read after that. What that found is true of this pass's
  code, and is the next pass's to close:
  - In the agents' directory one agent's claim, or two runs of one agent, make
    a quorum of two; a retired instance still sends messages and raises
    questions; a second retirement makes it active again for the time between;
    any instance is given another agent's messages when it asks; and the
    replay takes a message from a sender nobody registered.
  - A check made by another run of the agent that did the work counts as an
    independent one.
  - Under a role registry a principal that holds no role can take a promoted
    record out of the canonical set, by a dependency it adds, and can say
    whose policies promote.
  - A witness asked twice at once cosigns both sides of a fork. One key listed
    under two names is two witnesses, and a cosignature dated ahead of its
    reader's clock counts as fresh.
  - The verifier that runs in a process of its own, given a log by a relative
    path, finds nothing there and calls the log clean.
  - The inference gateway sends the prompt it is given, whatever the context
    it names shows.
  - An invalidation stops at a record that another writer has moved, and what
    comes after it stays canonical.
  - A proposal ingress that is given no way to check a citation receives it
    unchecked, and a citation is not asked about again when the proposal is
    run.
- The others were read after those, the second reader last. What that found is
  true of this pass's code too, and is the next pass's:
  - Whoever moves a record may replace the evidence its proposer cited, and
    both readers take it.
  - What a decision rests on is read from every record in the log, those the
    second reader refuses among them. A forged observation stood in the proof
    of a verdict, and the separate process said that the proof holds.
  - The verifier that uses nothing of the harness passes a result that was
    withdrawn and moved back by a record the store refuses.
  - A record's move that does not say which state it starts from is taken.
  - A log is compared with the head kept apart from it only where the log ends
    there. A history rewritten and made longer passes with a note.
  - Recovery looks for a lease's holder among its own processes. One in
    another container of the machine is not among them, reads as gone, and its
    task goes to a second worker.
  - An agent of a research objective may record what became of it, and answer
    the question it had put to a person.
  - The file at a declared output's place is a run's output, whether or not
    the run wrote it.
  - The auditor looks for a record by its target. One filed under another's
    name is missing from an explanation that calls itself complete.
- The filter for aarch64 was run by an interpreter in a test and never by a
  kernel. A machine of any other architecture has none, and high_assurance
  runs no tool there.
- A confined tool can still learn that a file exists outside its scope, its
  size and its times, and be told by inotify that something changed there.
- An empty directory that a tool leaves is not recorded.
- The second reader asks the policy about no move of a job. Which policy
  governs a queue is how its scheduler was started, and no record says it. Nor
  does one say what capacity it had, so no replay asks that.
- That a job is BLOCKED, or a succeeded one INVALIDATED, is taken from whoever
  records it.
- A task's names are what the log says they are. Without a registry a caller
  names itself, and anybody may write as SCHEDULER or SYSTEM: AUD-075 is the
  owner's.
- The reasons of the mutations that no pass has made again since first
  failures were kept have not been compared with what fails.
- container-verify stays red at the sixty-ninth pass's commit and at the
  seventy-fourth's until the owner runs it again.

### Stage 5, seventy-eighth pass: verifiers that answered for what they had not read, and a worker that was still there (AUD-279, AUD-298, AUD-303, AUD-316 and AUD-317)

A pass of sixty-eight findings, AUD-268 to AUD-335, was finished here on 24
December and never committed. The container it was in was replaced before its
gates were read, and nothing of it had been pushed. Its account of each
finding outlived it. The code, the tests and the mutations are written again
from that account, the P1 findings first, under the numbers it gave them, and
each part is pushed when it is done. This is the first part: five P1. What is
said here of the code before was measured again at ddc4b71.

Hosted CI at ddc4b71, the seventy-seventh pass's commit: all 44 check runs
completed and passed by 16:45 on 23 December, read at 19:19, each of its eight
workflow runs on its first attempt, so Gate I is met there.

**AUD-279, fixed (P1).** The verifier that reads a history again in a process
of its own was handed the log's path as the caller wrote it, and works in the
repository's directory. A relative path was read from there, where no log was,
and a history that is not there has no anomalies: the answer was that the log
is clean. Every path is whole now, a log that is not there is refused, and a
child that read less than it was asked about has confirmed nothing. An answer
of another shape, an ok with the word no in it among them, is no answer.

**AUD-298, fixed (P1).** A chain cannot say that it is whole, so its head is
kept apart from it and compared with it. The two were compared only where the
log ended at that head. A history rewritten from its first record and made one
record longer was a head "behind the log", a note, and its verification was
clean. The log's record at the head's place is compared now, wherever the log
ends. A test of this suite had written such a head by hand, with the hash of
another record, to stand for a crash; no crash leaves one.

**AUD-303, fixed (P1).** A lease names the process that took it, and recovery
asks the operating system whether it is there. Two containers of one machine
have one boot id, and each its own process numbers. A supervisor in one did
not find the other's number among its own processes, took that for its end,
and gave a task whose worker was running to a second one. The namespace is
recorded now, and a number of another one says nothing. What can be asked from
any namespace is a lock: a supervisor holds one byte of the log's lock file
while it lives, its lease names the byte, and the kernel lets go of it when
the supervisor ends, however it ends.

**AUD-316, fixed (P1).** The release verifier said that a candidate's SBOM is
exactly what its locks name, and that its provenance names the policy's
builder. It compared neither whole. A package under another hash, or a builder
that was another workflow, was established. It derives the SBOM, the
provenance and the index again now and compares each whole. Which run made the
candidate, and whether its tree was edited, are the builder's word, and the
report says so. A candidate that says its tree was edited authorizes no
release. A test changes every value of the three documents, one at a time.

**AUD-317, fixed (P1).** The consistency verifier asked the second reader
about records and results, and not about tasks or any other ledger. A history
with evidence that a stranger had captured was consistent, and one that a
ledger refuses to load ended the verifier in a traceback. All of the reader's
replays are asked now, the live task ledger is compared with it as the store
is, and a refusal is a finding.

**Before the tests.** The ten test files this pass changes, as it ends with
them, were run on the code as it stood at ddc4b71, on 29 December from 08:28
to 08:29 UTC. They failed 64 and passed 509. Of the failures, 18 are of tests
that use a name which this pass adds, and say nothing of the code before. The
other 46 show its defects:

- 11 for a log that nobody read, or an answer that is none (AUD-279), and one
  for the roots beside it
- 4 for a history rewritten and made longer (AUD-298)
- 4 for a worker of another namespace (AUD-303)
- 19 for what a release's documents say besides (AUD-316)
- 7 for ledgers that nobody asked (AUD-317)

**Mutation runs.** Each of the 47 mutations that this pass adds, moves to a
changed line or gives another reason was run on its code on 29 December, from
08:19 to 08:28 UTC, and those that the corrections named below could touch
again from 08:51 to 08:54, by the repository's own matrix, four at a time, in
checkouts of one tree each. All were killed. Two had survived at first. One
had a relative interpreter looked for where the child stands: its test's
interpreter was relative only where the environment lies beside the
repository, and is a file of its own now. The other left out a step that said
once what two replays say alike. No two say anything alike, so the step is
gone, and the mutation with it. The rest of the repository's mutations are run
by the hosted shards, whole, on this commit.

**Readiness.** REL-3 goes back from HOSTED_TESTED to IMPLEMENTED, because
tools/supply_chain.py changed. The runs it stood on are kept in its row, and
evidence is attached again only from a hosted run of the code as it is now. No
row is HOSTED_TESTED until then. The control that holds such a row's digest to
its commit had nothing left to read, and reads what every row keeps of an
earlier run as well now.

**What the whole suite found.** On this pass's first tree it failed seven
tests, in five files that the pass had not touched. The record of a held byte
had no fuzz target. Two tests that read the package's imports could not read a
`global` statement in it. The substrate's table of mutations still gave the
former number, and the control above had nothing to read. Each is put right in
this commit, and the suite was run whole again on the tree of it.

**What is not established.**

- Sixty-three of the sixty-eight are not in this commit. Among them are nine
  P1: AUD-308, AUD-309, AUD-312, AUD-313, AUD-314, AUD-320, AUD-321, AUD-329
  and AUD-330. The code here still has each of those defects.
- The containers of AUD-303's tests are process namespaces on one host. No
  container runtime was run.
- The head that AUD-298 compares lies beside the log. Whoever can rewrite one
  can rewrite the other, and the witnesses are for that.

### Stage 5, seventy-ninth pass: whose key a key is, what a run left, and a lock with no name (AUD-320, AUD-321, AUD-329, AUD-337 and AUD-338)

The second part of the findings that were lost and are written again: three
P1, under the numbers they had. Two more, P2, were found since: one by hosted
CI in the part before, and one by the gates of this part. Both are put right
here. What is said here of the code before was measured again at 17bac60.

**Hosted CI at 17bac60**, the seventy-eighth pass's commit. Gate I is not met
there: agent-substrate and second-interpreter (3.13) each failed the same ten
tests of tests/test_agent_recovery.py in both of their runs (AUD-337, below).
The other check runs had not all completed when these records were written.
Neither job was run again, because the failure is the code's.

**AUD-320, fixed (P1).** A key stands for a task, and whoever binds it names
the task. A submitter bound a key of its own to another's queued task and
submitted under it. The task was done on the binder's inputs, and stood
VERIFIED as the other's work. Bound to a finished one, the key was answered
with what the other's work had made. The ledger and the second reader refuse
such a binding now, and the runner asks again before it takes up a task or a
job: that the task is the submitter's, of the tool and on the inputs asked
for, and that the job was queued by it for that work.

**AUD-321, fixed (P1).** A task is completed on the digest of a result, and
what was under the digest nobody asked: not the gate, not either reader, and
not the auditor, which prints how a run ended. A run recorded as failed, or
timed out, or of another tool, or an earlier attempt's, completed a task that
was then VERIFIED, and a scientific result was admitted on one. The governed
runner writes no such history, so the rule was its own alone. A completion
rests now on the one run of its own attempt, by the task's tool, that says it
completed and carries the digest of all it says.

**AUD-329, fixed (P1).** A scientific result is admitted when its bundle is an
artefact of a verified run of the model, and its report of a governed check.
The runner captures every file in the directory a tool writes in, and each of
them was what the task had produced. A bundle that lay there before the run
was admitted on the verdict of a run that had not made it. So was one that an
attempt had swept before its supervisor ended, once the attempt after it had
been verified, an honest one. The independent check compares temperatures, and
passed both. What a task produced is now what the run it was completed on
left, by that run's own record. A decision proof named the last task to
capture the bundle as the one that made it, a check whose runner had swept it
among them, and names a run that left it now.

**AUD-337, fixed (P2).** The part before gave a worker a byte of the log's
lock file to hold, so that its end can be told from another container
(AUD-303). The lock was asked for by the name that Python's fcntl module has
for it, and a module without the name was read as a platform without the lock.
The Python that uv installs, on which hosted CI runs those two jobs, is built
against a C library older than the lock and has no name for it. Its workers
held nothing. No task went to a second worker for that: such a worker reads as
UNKNOWN, and is left alone. The kernel is asked by its own numbers now. A
Python of that kind was installed here, 3.13.14 where hosted CI's are 3.12.16
and 3.13.18: the same ten tests fail on it at 17bac60, and the file passes on
it whole at this commit. The agent suites are run on it here from now on
before a commit, as that job runs them.

**AUD-338, fixed (P2).** The crash tests drive a worker to a boundary, wait
for it to say that it is there, and kill it. They waited with select() and
read through a buffer. Where the worker had printed two marks before the
reader came, the buffer took both and gave one, and the test waited a minute
for the other and failed. It had been so since b09a222, and is a matter of
chance: in the first run of this part's gates it happened twice, in two
checkouts, and in no hosted run so far. The pipe is read by its descriptor
now.

**The code before.** The nine test files that this pass changes were run on
the code of 17bac60 on 29 December, seven of them from 09:37 to 09:44 UTC and
the other two at 10:17. 45 tests fail there and 646 pass. Seven of the 45 fail
only for a name that this pass adds, and show no defect. AUD-338 is the reader
of its own test file, and that file's 31 tests pass on the code before with
the reader as it is now; with the reader as it was, the test of it fails
(F11). The other 38:

- 6 for a key that is bound to what is not its owner's (AUD-320)
- 22 for a completion on a run that did not complete, or on none (AUD-321)
- 9 for what the run did not leave (AUD-329)
- 1 for a lock that the interpreter does not name (AUD-337)

**Mutation runs.** Each of the 46 mutations that this pass adds, moves to a
changed line or gives another reason was run on its code on 29 December, from
09:29 to 09:47 UTC, by the repository's own matrix, in checkouts of one tree
each. All were killed. The 39 of the three P1 ran before AUD-337's change,
which is in a file that none of them touches. One of them was run again: the
first time its tests failed without it, for a list of documents that was not
derived anew in that checkout. AUD-338's two were run from 10:17 to 10:18.

**Tests that wrote no run.** Six older test files stood a task or its history
up by hand, completed on a record that no run writes, or on none. Three are
given a run's own record now, through one helper, and in the other three the
task says how its run ended. One rule can no longer be reached from a log:
that a verification is refused where nobody is recorded as having run the
task. A completion without a run is refused before it. The second reader's
gate is asked that question directly.

**What is not established.**

- Sixty of the sixty-eight are not in this commit. Among them are six P1:
  AUD-308, AUD-309, AUD-312, AUD-313, AUD-314 and AUD-330. The code here still
  has each of those defects.
- The verifier that reads a packaged history alone, tools/verify_assurance.py,
  asks nothing of a run yet, and takes any record of a capture for one. That
  is AUD-308's and AUD-313's.
- How a run ended, and what it left, are its worker's own words. A
  re-execution finds one that lies, and these rules do not.

### Stage 5, eightieth pass: what a record cites, what a proof quotes, and five rules no test asked for (AUD-309, AUD-312 and AUD-339)

The third part of the findings that were lost and are written again: two P1,
under the numbers they had. A third, P2, is of the two parts before: hosted CI
found three of its five cases, and the runs of this part the other two. What
is said here of the code before was measured again at 8800033.

**Hosted CI.** At 17bac60, the seventy-eighth pass's commit, all 44 check runs
had ended by 12:11 UTC on 29 December, 28 passed and 16 failed, and Gate I is
not met there. Ten of the sixteen are the two runs of agent-substrate,
second-interpreter (3.13), full-suite, dispatch-sensitivity and mutation shard
1, which failed for AUD-337. Shards 5 and 7 failed for GC16, SC6 and SC8, and
the job that sums the shards up failed with them. At 8800033, the
seventy-ninth's, the first four of those jobs passed in both runs. 26 of the
42 check runs listed there had passed at 19:34 UTC and none had failed. The
sixteen mutation shards were still running, so nothing is said of Gate I
there. Shards 4, 5 and 7 run the six mutations of AUD-339 without the tests
that this pass brings, and are expected to fail. No job was run again.

**AUD-309, fixed (P1).** A record is moved on the word of others, and what it
is about is its proposer's. The evidence of a move is laid over the record's,
and nothing asked what it changed there. A reviewer put another digest under
the key the proposer had cited, verified that, and the record was PROMOTED as
the claim of somebody who had never seen it. The rule that whoever proposes
may not decide was kept to the letter, by name, and both readers agreed. A
move brings what its own decision is made on now, and what the record cited
stays as it was. A note may stand beside it.

**AUD-312, fixed (P1).** The proof of a decision says what it rested on, and a
process of its own derives the proof again. Whether the decision was accepted
was asked of the replays. What it rested on was taken from the log as it lay,
by the last record under an id. An observation appended again by anybody, with
-40 K in it, was refused by both readers and stood in the proof of the
verdict, and the separate process said that the proof holds. A record that is
refused, or that nobody attests, keeps its place and its time there now and
says nothing.

Two more ways into a proof were found while this was written again, and are
closed with it. A record of a context that states a digest, and carries
another manifest, gave the proof its policy where it came first. A key that
was bound to a task before the task was there was named as the request that
its run answers.

**AUD-339, fixed (P2).** Each rule of a reader has a mutation that takes it
away, and a test that fails without it. The two passes before this one put
three wider rules beside older ones: a release's documents are compared whole,
a tool says what it could not read, and a capture counts for what the run
left. What the older rules refused was then refused in any case, in other
words or by the reader beside, and the tests asked only whether it was
refused. Six mutations survived for that. Three of them, GC16, SC6 and SC8,
were found by hosted CI at 17bac60, in shards 5 and 7. The other three, SR4 to
SR6, were found here. Before each of those pushes only the mutations had been
run whose text had changed. The tests ask now for what the older rule alone
says, and the store is asked beside the second reader. An archive that lost
its crate document is a case of its own: without SC8's rule the standalone
check of a release ends in a traceback on it. The specifications that a pass
touches are run whole now before it is pushed.

**The code before.** The thirteen test files that this pass changes were run
on the code of 8800033 on 29 December, twelve from 18:54 to 18:56 UTC and the
last at 19:34. 33 tests fail there and 789 pass. Two of the 33 fail only for a
name that this pass adds, and two only for which of two rules refuses first.
The other 29:

- 14 for a move that changes what the record cites (AUD-309)
- 15 for a proof that quotes what the readers refuse (AUD-312)

AUD-339 changes no code, and its tests pass there. What they are for is shown
by the mutations.

**The mutations.** The five specifications that this pass touches were run
whole here, and the one entry of a sixth that moved: 278 mutations, from 18:14
to 19:00 UTC, on this code. 273 were killed. Of the five that were not, three
are the SR4 to SR6 of AUD-339. The other two, DP16 and DP20, showed the new
tests of AUD-312 to be at fault: the forged task records stood after the
result had been proposed, where a proof does not look. The tests were
corrected and the code was not touched. Then decision_proof.json was run whole
again, 25 of 25 killed, and so were SR4 to SR6. model_check.json was run whole
at 19:34, 9 of 9 killed.

**The gates, twice.** They were run on a first tree of this pass from 19:09 to
19:33 UTC, and one test of 9,909 failed there, in tests/test_model_check.py.
It asked whether the model checker tries more than one subset of evidence, and
read that off how many of them one edge permits, which took anything before
AUD-309 was fixed and takes one now. It counts the questions since: every
subset, of every move, for every role, for the proposer and for another. The
checker's own text says too that the record carries nothing before the move.
The gates are run again on the tree that is committed, and what came of it is
in the pull request's text.

**Tests that moved.** Three older test files stood up moves by hand that
brought more than a move may. In two of them the report came with the step
that takes a record up for review, and it comes with the verdict now, as it
does in every history that the runner writes. In the third a digest stood
where a note does, and a note is words. Two tests promoted a result on another
report than the one it was verified on, to see the rule of admission refuse
it. The rule of what a move may bring refuses that first, so each asks for
this rule there, and asks the rule of admission of the result's own report
once the check that made it was withdrawn.

**What is not established.**

- Fifty-eight of the sixty-eight are not in this commit. Among them are four
  P1: AUD-308, AUD-313, AUD-314 and AUD-330, which are all the standalone
  verifier's, tools/verify_assurance.py. It still has each of those defects.
- A record that is well formed, attested and false is quoted as it stands.
- Whether the report that a verification brings is of the evidence the record
  cites is asked for the kinds of record that have rules of admission, and of
  no other.

### Stage 5, eighty-first pass: the verifier that reads a package alone, and three rules no test asked for (AUD-308, AUD-313, AUD-314, AUD-330, AUD-340 and AUD-344)

The fourth part of the findings that were lost and are written again: four P1,
all of tools/verify_assurance.py, under the numbers they had. It is the file
that somebody who trusts nothing here copies out and runs, with a package and
Python's standard library. Two more, a P2 and a P3, are of the tests: hosted
CI found the one, and this pass's own gates the other. What is said here of
the code before was measured again at c5468f9.

**Hosted CI.** At 8800033, the seventy-ninth pass's commit, all 44 check runs
had ended by 20:56 UTC on 29 December, 34 passed and ten failed, and Gate I is
not met there. The ten are mutation shards 3, 4, 5 and 7 in both runs, and the
job that sums the shards up. Nine mutations survived: GC16, SC6, SC8 and SR4
to SR6, which the eightieth pass killed (AUD-339), and SA9, RX5 and SI10. At
c5468f9, the eightieth's, all 44 had ended by 22:33 UTC, 38 passed and six
failed, for the same SA9, RX5 and SI10 in shards 3 and 5. So Gate I is not met
there either. The tests that kill the three are in this pass (AUD-340). No job
was run again.

**AUD-308, fixed (P1).** The verifier took a result for VERIFIED by where its
last move led. It did not ask whether the move could be made. A result that
had gone STALE and was moved back to VERIFIED, by a record that the producer's
own store refuses, was passed. Each move is held to the lifecycle now: the
state it is made from, the role, who may not make it, and the evidence it is
decided on. A result that was withdrawn since the verification that the
package reports does not stand, whatever came after.

**AUD-313, fixed (P1).** Of everything that a package cites the verifier found
one record, by the place that the package gives, and did not ask what else the
history says of it. It passed a verdict on an observation withdrawn before it,
a question registered after its answer, the bundle of a run that had failed,
and one that only its own worker had captured: it was enough that some record
named the digest. What the producer's ledgers make of each is restated in the
verifier now, over the whole history.

**AUD-314, fixed (P1).** A package states much more than a verdict, and the
verifier compared what somebody had thought of. A hypothesis in other words
passed, and a second result beside the one that is checked, and a validation
that was "NOT_RUN, and confirmed since". The record is compared whole now,
with what the evidence, the history and the verifier's own words give in its
place. So are the guide and the producer's two proofs. What nothing in the
package bears out is in the list of what the verifier does not establish,
where two entries are new. A test changes every value of the package, one at a
time, renames every digest that the change touches, and holds each to a
refusal or to an entry of that list.

**AUD-330, fixed (P1).** A package was passed on a run that its own history
says was withdrawn, for as long as nobody had marked the result STALE. A run
and a check of it by another party have to stand now where the result was
verified, where it was promoted, and at the head of the history.

**AUD-340, fixed (P2).** What was judged is what had been captured by the time
of the verdict. Three mutations take that rule away, and no test missed it
once the seventy-ninth pass had made a capture count only for what the run had
left: the late bytes that the tests forged were bytes that no run had left,
and were refused for that. They are ones that the run left now. A helper
appends a history anew and moves the runner's capture of a file behind the
verdict, and the same history with the capture in time is taken by both
readers.

**AUD-344, fixed (P3).** A test failed by chance where Python's output is
unbuffered, as it is in the container that this audit works in. Two processes
wrote a line each into one pipe. `print` writes a line in two parts there, and
the lines ran together. The gates of this pass failed on it once, at 01:46 UTC
on 30 December, and were stopped, and run again from the start. Called 200
times, the test failed 39 times as it stood at c5468f9, and not once since
each line is one write. With buffered output neither fails, and hosted CI,
which buffers, has not failed on it. A mutation run counts any failure as a
catch: of the 36 mutations of the specification that runs this test, hosted CI
caught each twice at c5468f9, and none by this test.

**What the rules were compared with.** They were read against the producer's
own, record by record, once more after the notes had been followed. That
showed what the notes did not have, and it is asked now: a second verification
brings a report of its own; the policies that a promotion names were published
by whom they name and have not run out; an observation gives the verdict by
its own value and resolution; and a question, a hypothesis and an observation
do not share a name. A test holds each table that the verifier restates to the
producer's table, and histories that the producer takes are cases of their
own: the verifier takes each of them.

**Before the tests.** The six test files that this pass changes for the first
five, as it ends with them, were run on the code as it stood at c5468f9, on 30
December from 00:47 to 01:18 UTC. Of 141 forged histories the verifier passed
105, and refused ten for something else than what is wrong in them: 20 of the
105 are AUD-308's, 65 are AUD-313's, 15 are AUD-330's and five AUD-314's. Of
the packages forged in what they say of the science it passed 41 more, and one
whose guide had a sentence more (AUD-314). A forger changed the package in
4,378 places, one at a time: the verifier passed 1,411 for which its list of
what is not established has no entry, not even as this pass extends it. Of
those 622 are in the result bundle, 247 in the history of the run, and none in
the two registries. Four more tests ask for a name which this pass adds, and
say nothing of the code before; for the places, the tool that builds the
package was lent the one helper that the test asks of it. The tests of AUD-340
pass on that code, for the rules that they hold were there: what they show is
in the mutations.

**Mutations.** The two specifications of the verifier and the two that AUD-340
is about were run whole here, 325 mutations. Eleven survived. For most of them
the forged case had a second thing wrong with it, which another rule refused,
and the others had no case at all: heat put in or held otherwise with a
balance that closes, a number of the budget a tenth off, a history that was
admitted before AUD-025's agreement, and a move, a capture or a tool that only
one rule asks about. The cases were corrected, or written. The specification
of the history was run whole again then, with the five entries of the other
that ask about heat and the budget, 125 mutations, and after that the eight
other specifications that share a changed file, whole, with SA9, RX5 and SI10,
110 mutations. The specification that runs AUD-344's test was run whole on the
repaired test, 36 mutations. Each is killed.

**Where the cases are.** The forged histories have a test file and a mutation
specification of their own, tests/test_assurance_package_history.py and
tools/mutations/verify_assurance_history.json, taken out of
tests/test_assurance_package.py and tools/mutations/verify_assurance.json. A
mutation of a history's rule is run against the cases of a history alone. The
two specifications are placed in hosted CI's shards by the seconds that they
took here.

**The package was built again.** Its record says what the verifier's own words
say, its guide is the verifier's, and the verifier is version 3. The numbers
in it are the ones it had.

**What is not established.**

- Fifty-four of the sixty-eight are not in this commit under their numbers.
  None of them is P1. One of them, AUD-315, is AUD-338 of the seventy-ninth
  pass.
- Parties are told apart by name. That two names may be one person's, by what
  a principal directory in the history says, is asked with the rules of
  AUD-277 and AUD-331, which are written again next.
- The verifier restates the rules for the records that a package rests on.
  Every other record of the history is chained and signed and is not
  interpreted, which it says on every run (HISTORY_SEMANTICS).
- That the rules are the producer's is held by tables compared with tables and
  by cases, not by a proof.

### Stage 5, eighty-second pass: who counts as a party, and what a role registry governs (AUD-268, AUD-271, AUD-272, AUD-277, AUD-285, AUD-311, AUD-331, AUD-332 and AUD-336, and AUD-079 closed)

The fifth part of the findings that were lost and are written again: eight P2,
under the numbers they had, and AUD-079, which had been open since the
seventeenth pass. AUD-336 is new, and was found while AUD-331 was written
again. What is said here of the code before was measured again at f77a5f8.

**Hosted CI.** At f77a5f8, the eighty-first pass's commit, 32 of the 44 check
runs had ended by 04:08 UTC on 30 December. All of them passed. The others
were still running, so Gate I is not met there yet.

**AUD-268, fixed (P2).** An instance that had retired was refused a role and
nothing else. It sent messages, raised questions for a person, registered
agents and retired others. A second retirement moved the first, and it was
active again for the time between. A party that has left does nothing more,
and leaves once, in both readers.

**AUD-277, fixed (P2).** A result is admitted on a check executed by none of
its proposer, its decider and whoever ran the model, compared by the name of
the instance. An agent registered twice ran the model as one and its check as
the other. They are told apart by agent now, as the directory had registered
them before the act that is judged.

**AUD-331, fixed (P2).** The gate asks the directory for a verifier that is
registered to be one, has not left, and is no run of the agent whose work it
judges. Every replay compared two names. An agent registered twice gave the
verdict on its own run, or on the result it had proposed, and so did whoever
had run the model. The task ledger, the store, the second reader, the auditor
and the standalone verifier took it. Each asks now what the directory held
where the verdict was given. Of a promotion it is asked that its party is
another agent than the proposer, and still here. And a promotion takes the
place of no verdict. A result whose run was withdrawn stood on one made again
by another run of the agent that had verified it; whoever gave the verdict is
asked about now wherever the result is.

**AUD-336, fixed (P2).** The gate asks the same directory for whoever submits
a task and whoever runs it, once, before the run begins. No replay asked it of
a record. A task that a party had submitted, run and verified after it had
left, or that was registered as an auditor, stood VERIFIED in every reader.
Each asks it where the record stands now, and the writer puts each record to
the replay before it is written. A party that leaves while its tool runs
writes nothing more, and leaves no history that nobody can read past.

**AUD-311, fixed (P2).** The directory resolves conflicting claims under a
declared rule. When every claim named one value it returned it as agreed
before it asked for the rule, so one agent's claim agreed with itself, under
every rule, a quorum of two among them. Where values differed a quorum counted
instances, and two runs of one agent were two of it. The quorum is counted
first now, and by agent.

**AUD-332, fixed (P2).** The proof of a decision says whose run made the
result's bundle, what let it run and which proposal it answered. It named the
last run that had left the bundle before the result was proposed. A result
whose run was withdrawn, and which was verified again on another party's, had
a proof that said the withdrawn run made it, and the reader that checks proofs
said that it holds. A run that was rejected, or a check that left the same
bytes, was named as readily. A proof names a run of the model that stands
where the decision does now.

**AUD-271, fixed (P2).** Under a role registry each transition of a record
asks for a role over its kind, and a dependency asked for nothing. A record
that rests on one that does not stand is not canonical, and a dependency is
never taken away, so a principal holding no role took any promoted record out
of the canonical set for good. It is the proposer's to say until a verifier
takes the claim up, and then a verifier's or a promoter's. The standalone
verifier refuses a history that holds one, as it does every governed act whose
rule it does not restate.

**AUD-272, fixed (P2).** A history names whose policies may promote on it,
once. Whoever wrote that record first said so, for itself if it liked. It
takes POLICY_OWNER over every policy now, in both readers and in the
standalone verifier.

**AUD-285, fixed (P2).** The research ledger refused a hypothesis from the
agent that proposed it, and asked nobody who wrote an observation, a step or a
status. An agent of an objective could withdraw another's hypothesis, spend
its steps, end it, or open it again while it waited for a person. No agent
that works on an objective records any of that now. Under a registry it takes
EXECUTOR over the objective, or for a status being its owner, and that a
blocked objective is open again is its owner's to say.

**AUD-079, closed (P2).** Under a role registry no grant stood behind an
inference reservation, and whoever reserves answers for the model. It takes
EXECUTOR over the budget it spends now, a scope of its own, in both readers
and in the standalone verifier. It had been scheduled with AUD-075's scheme,
and did not need it. One finding is left that is fixable here and open,
AUD-040.

**Before the tests.** The fifteen test files that this pass changes were run,
as it ends with them, on the code as it stood at f77a5f8, on 30 December from
02:32 to 02:34 UTC, and 317 of their 1,376 tests failed. For 170 of them the
reason was a parameter that this pass adds: a role registry for the inference
gateway or the research ledger, or who verified the task that a thing came of.
The three files that hold them were run there again until 02:41, with the
parameter taken and not used, and 130 of the 170 passed. Of the 187 that are
left, 65 ask for something that was not there, for most of them a scope over a
question or a budget. The other 122 say what the code did. The verifier passed
34 forged histories, refused three for something else than what is wrong in
them, and refused a true one, a result that was verified again on a run made
since. The others are of the second reader (21), the research ledger (18), the
task ledger (16), the directory (12), the store under a role registry (10),
and the governed model with its store (7).

**Mutations.** Of the specifications, 25 were run whole here, for this pass
changes their entries or their tests, and of 34 others the 178 entries that
mutate a function it changes: 1,395 mutations. Some were asked with the whole
suites of their specification. Each of the others was asked with the test that
had killed it before, by itself: that test passes with a comment added to the
file, and fails under the mutant. What its own test did not kill was asked
with the whole suites. Two survived at first, and in both another rule had
refused the forged case before the one in question. VA248 is of a task that is
moved in its submitter's name, and the forger was a party registered for
something else. RS4 is of an agent that records its own hypothesis, and its
test looked for words that two refusals share. Both tests were corrected. Each
of the mutations is killed.

**The package was built again.** The packaged history is read under a registry
that names who records what became of its question, so its registry holds that
grant now. The verifier is version 4, and says no longer that the authority of
the verdict is not established: it is a governed act, and its rule is
restated. The numbers in the package are the ones it had.

**A registry made before this pass.** It names no budget and no objective.
Under it no inference is reserved, no objective is recorded, and no policy
authority is named by anybody but an owner of every policy, until its owner
adds the grants. No production registry exists.

**What is not established.**

- Forty-five of the sixty-eight are not in this commit. None of them is P1.
- Two agents, or two keys, may be one person's. Nothing in a log says so.
- Parties are told apart by agent where a task gets its verdict, where a
  scientific result is checked, verified or promoted, and where what became of
  a research objective is recorded. For any other record names are compared.
- Without a role registry a name is only a name. Anybody may add a dependency,
  name the policy authorities, spend a budget, or register a second agent.
- The directory has no role for a promoter, so what a promoter is registered
  to do is not asked.
- Under a role registry anybody may be the first to say who a granted party
  is, that it has left, or where a secret comes from. The party, or the true
  source, is refused from then on. It was found while this pass was checked,
  and its repair is to follow the lost findings.
- Under a role registry nobody asks whether whoever runs or records an undo
  holds a role over the tool that undoes it. That repair is to follow, too.
- The explanation of a sound promotion names a hole in it: it asks the
  promotion for the report that the verdict had brought. The repair is to
  follow, too.

### Stage 5, eighty-third pass: what a witness, a queue, a run and an explanation answer for (AUD-274, AUD-280, AUD-284, AUD-286, AUD-300, AUD-322, AUD-323, AUD-325 and AUD-326)

The sixth part of the findings that were lost and are written again: nine P2,
under the numbers they had. What is said here of the code before was measured
again at de22ffd.

**Hosted CI.** At f77a5f8, the eighty-first pass's commit, all 44 check runs
had ended by 04:58 UTC on 30 December, and passed. So Gate I is met there. The
three mutations that no test had seen at c5468f9 are killed there (AUD-340),
as are the other 4,449. No job was run again. At de22ffd, the eighty-second
pass's, 19 of the 44 had ended by 10:50 UTC on 30 December and passed. The
others were still running, so Gate I is not met there yet.

**AUD-274, fixed (P2).** A witness cosigns what extends its last checkpoint
and records it before it answers. It read that checkpoint, asked and wrote
with nothing between two requests, so two sides of a fork shown at the same
time were each cosigned. It answers one request at a time now.

**AUD-280, fixed (P2).** An invalidation makes a plan and carries it out. When
another writer had meanwhile revoked one of the records in it, the move was
refused, the plan ended there, and every record after it stayed canonical on
the same dead input. One that came to rest on it meanwhile was in no plan. It
goes on past the first and takes in the second.

**AUD-284, fixed (P2).** A model call names a recorded context, and the
gateway held the prompt to its own digest alone. Any text was sent under a
context that shows something else, past the builder's refusal of secrets, and
the record said that the context was what the model saw. The function that
compares the two was there, and a demonstration was all that called it.

**AUD-286, fixed (P2).** The ledgers fold a record for the task or the record
its payload names, and the auditor looked for it by its target. A move of one
task filed under another was missing from the explanation of the first, which
called itself complete. It is shown where it belongs and named as a gap in
both. The standalone verifier refuses a history that holds one.

**AUD-300, fixed (P2).** When a tool ended, the file at each declared output's
place was hashed as the run's, whether or not the run had written it. A first
attempt that timed out after it wrote, and a second that wrote nothing and
exited 0: the second was COMPLETED, and its record named the bytes of the
first. An output is a run's when it is not the same file, unchanged, in the
inventory made before it, and a link is not one.

**AUD-326, fixed (P2).** The queue hands work out to a worker, under a lease
with an end. The task's own record of that is the worker's to write, and it
could be under any lease, for as long as the worker liked, or with nothing
handed out. That end is what a late report is refused by and stranded work is
freed by. Where a job is for the task the lease is the queue's now, in both
readers. A job is for a task when the task's submitter queued it, for the
task's work: anybody may queue one, and a worker's own would hand it the task
before what its submitter said it waits for. And a job is handed out for the
task it was queued for: handed out for another, it was closed on that one's
verdict.

**AUD-322, fixed (P2).** A person's answer is consumed by an authorization
that names what is to be undone, and with what. The record of what was then
run could name other tools, end as no run does, and be written by anybody. It
repeats the authorization now.

**AUD-323, fixed (P2).** An explanation of a finished task asks for the grant
it ran under, and any grant that named the task was one. The grant its
verifier reads under is on every task. The auditor asks now for the one that
let whoever ran the tool run it, when the work began. The runner asks there
too: it had read its grant before it recorded that the work begins, and one
that was revoked in between let the tool run.

**AUD-325, fixed (P2).** A tool run again was compared with a task's outputs
by file name. Of two outputs in two directories under one name, one was
compared, and the tool had reproduced its output. Each is compared where it
lies now.

**Before the tests.** The twenty-one test files that this pass changes were
run, as it ends with them, on the code of the pass before it, on 30 December
from 04:13 to 04:16 UTC, and 176 of their 1,339 tests failed. For 82 of them
the reason was a parameter that this pass adds: a reservation is given its
prompt, and what collects a run's outputs the inventory made before it. The
six files that give a prompt were run there again until 04:21, with the prompt
taken and not used, and all 79 that had failed for it passed. Of the 94 that
are left, five ask for something that was not there. The other 89 say what the
code did. The auditor explained a run by a grant that had let nobody make it,
and left out what was filed under another name (29). The task ledger took work
under a lease that the queue had not given, and an undo of anything by anybody
(24). A second run was compared by file name (8), the gateway sent a prompt
that its context does not show (7), a run was completed on what an earlier one
had left (4), and a witness cosigned both sides of a fork (4). The other 13
are of the scheduler (4), the second reader (3), the invalidation (4), a
compensation, and the auditor's own reading of what it is given.

**Mutations.** Of the specifications, 27 were run whole here, for this pass
changes their entries or their tests, and of 23 others the 71 entries that
mutate a function it changes: 1,195 mutations. Each was asked with the test
that had killed it before, by itself: that test passes with a comment added to
the file, and fails under the mutant. What its own test did not kill was asked
with the whole suites. Two survived at first. TC71 lets a second job under the
first one's id take a task's work back, and the forged history that asked for
it was refused by an earlier rule; a test of a work item that went back was
added. SI4 is older: the plan of an invalidation names a revoked result as one
that is to be moved. Since AUD-280 a move that is refused is named as skipped,
so what came of the plan was the same, and its test asks the plan itself now.
Each of the mutations is killed.

**What is not established.**

- Thirty-six of the sixty-eight are not in this commit. All of them are P3.
- A witness's lock is on one host. Every witness here is a fixture.
- A prompt's digest is on the log and the prompt is not, so no replay can ask
  what AUD-284 asks. A reader given the transcripts can.
- The ledgers still fold a record filed under another's name: it is well
  formed, and authorized for what its payload names.
- Neither reader's replay asks for the grant that a run ran under. The auditor
  does, and does not ask whether the grant covered where the tool wrote.
- Under a role registry nobody asks whether whoever runs or records an undo
  holds a role over the tool that undoes it.
- A task that no job was queued for is asked nothing of the queue.

### Stage 5, eighty-fourth pass: the thirty-six P3 findings that were left, and AUD-040

The last part of the findings that were lost and are written again:
thirty-six, all of them P3, under the numbers they had, and AUD-040, which was
open. With them all sixty-eight are back. AUD-315 was one of them, and is
AUD-338 of the seventy-ninth pass. What is said here of the code before was
measured again at 1bd3afe.

**Hosted CI.** At de22ffd, the eighty-second pass's commit, 34 of the 44 had
ended by 12:09 UTC on 30 December and passed, and the others were still
running. At 1bd3afe, the eighty-third pass's, 16 of the 44 had ended by then
and passed, and the others were still running. Gate I is not met there yet.

**What a reader did not ask, fixed (P3).** AUD-269, AUD-273 and AUD-278: a
message that send() would not write, a second request under one idempotency
key, which took the key from the first, and a proposal whose cited source had
changed since its receipt, or that an ingress received with no way to ask.
AUD-292: a recorded context that had left out the system policy, or called a
megabyte one byte. AUD-288: a freshness that ends with an action nothing
writes. AUD-306: a lease and a freshness that the first reader refuses, in the
second. AUD-307: a record's move that names no state it starts from. AUD-310:
a task's result renamed by the record that judged it.

**What an answer did not say, fixed (P3).** AUD-287: an explanation of a
window of the log called itself complete. AUD-289 and AUD-290: a claim was
supported on observations whose bytes nobody had looked at, and a checker that
failed took the claim's whole report with it. AUD-333: the causal graph said
that a withdrawal reaches nothing where another task, which nobody had
verified, left the same bytes, and put what had fallen before into every later
answer. AUD-334: the auditor called the explanation of a result complete whose
run had been withdrawn and which nobody had followed. AUD-294 and AUD-295:
what a stale context led to was not reported as exposed, and one malformed
record ended the graph. AUD-296: a summary of something withdrawn was current.
AUD-297: a time that no date holds ended the PROV export.

**Bounds and what lasts, fixed (P3).** AUD-301: a clock set back during a run
lifted its time bound. AUD-302: a limit could be the kernel's word for none,
or above the tool's contract. AUD-291: a restore cut short left a shorter
history that verified. AUD-299: the name of a new log, and of its
attestations, was not made durable. AUD-293 and AUD-305: a retrieval index and
a governed one each read a file twice and compared nothing.

**What the tools around the substrate asked too little of, fixed (P3).**
AUD-318: a policy or an attestation could say what nobody reads, a PASS except
on one host among them, and was taken without it. AUD-319: a hosted run was
evidence when the first hundred of its jobs had succeeded. AUD-327: the hosted
runs that a readiness row keeps were held to no commit, and a path that a
completion row claims to no file. AUD-324: two readers that agreed on a lease
were called a divergence. AUD-328: the neural evaluation's errors, which the
status prints, and five more recorded documents were compared with no run. All
of them were true: evaluated again, the checkpoint gives the report's numbers.

**The rest, fixed (P3).** AUD-270: any instance was given another agent's
messages. AUD-275 and AUD-276: a trust root that named one key twice counted
two witnesses, and a cosignature dated ahead of its reader was fresh for good.
AUD-281: two paths to one record were a cycle, and a chain of a thousand
records ended the walk of the canonical set. AUD-282: a key declared
compromised read as ACTIVE. AUD-283 and AUD-304: the checkpoint store said
that it overwrites nothing, and the package that six of its subsystems were
not on the path they are on. AUD-335: a test of the fuzz campaign passed only
because the tests before it had run one.

**AUD-040, fixed (P3).** A bundle that is read back from its record may carry
a parameter that no float holds, and the independent checks raised on it: a
verification ended with no result, where it had one to give. The bundle's own
boundary is in the frozen dataset's closure and is not changed. One function
in scientific/checks asks that each parameter a check computes from is a
number, and each of the six checks says NOT_RUN, and of which parameter. So it
does when its own arithmetic reaches no finite answer.

**Before the tests.** The thirty-nine test files that this pass changes were
run on the code of the pass before it, on 30 December from 10:37 to 10:41 UTC.
Two of them read constants that this pass adds, and were run there again at
10:42 with those given and no function. The one that holds AUD-304's test was
corrected later. It was run there again at 12:08, and the same two of its
tests fail. The others are as this pass ends with them. Of the 2,798 tests 247
failed. Three of them ask for derived files, which that draft did not carry,
and pass with them. Seven ask for a function that was not there. The other 237
say what the code did. A limit of a run could be none, or above its
contract's, and a clock set back lifted its time (62). An independent check
raised on a parameter that is no number, or said something else of it (34). A
lease, a freshness, a move or a result that no writer writes was taken by one
reader or by both (32). The causal graph ended at a malformed record, or said
too little (25). A readiness row's hosted runs were held to no commit, and a
claimed path to no file (20). The other 64 are of twenty-two more findings.
AUD-324 is asked in the test of AUD-306, after it, and was shown there by
itself. The test of AUD-283 passes there as well, for its code was right and
its sentence was not. That of AUD-335 passes there among the others and fails
by itself, which is the finding.

**Mutations.** Of the specifications, 51 were run whole here, for this pass
changes their entries or their tests, and of 30 others the 114 entries that
mutate a function it changes: 2,083 mutations. Each was asked with the test
that had killed it before, by itself: that test passes with a comment added to
the file, and fails under the mutant. The 31 that it did not kill were asked
with the whole suites. Those showed a fault in this pass's own tests, before
any mutation: the new one of AUD-304 imported the package, which nothing
outside it does unless a list names it. It reads the package's text now. Each
of the mutations is killed.

**The package was built again.** A check's report names the digest of the code
that checked, and the checks are changed (AUD-040). The numbers in the package
are the ones it had. The standalone verifier is version 5: it takes a key that
was declared compromised under that status, and under no other (AUD-282).

**What is not established.**

- Everything here was read by one reader. Nobody but the audit has read what
  the audit wrote.
- Without a role registry a name is only a name. Anybody may add a dependency,
  name the policy authorities, spend a budget, or register a second agent.
- Two agents, or two keys, may be one person's. Nothing in a log says so.
- Parties are told apart by agent where a task gets its verdict, where a
  scientific result is checked, verified or promoted, and where what became of
  a research objective is recorded. For any other record names are compared.
- A worker writes the record of its own run. One that records a run it did not
  make, and leaves its files, is held to what the verifier's second run gives,
  and only for a tool that gives the same bytes twice.
- A witness's lock is on one host. Every witness here is a fixture.
- A prompt's digest is on the log and the prompt is not, so no replay can ask
  what AUD-284 asks. A reader given the transcripts can.
- The containers of AUD-303's tests are process namespaces on one host. No
  container runtime was run, and no power loss was simulated for AUD-299.
- The ledgers still fold a record filed under another's name: it is well
  formed, and authorized for what its payload names.
- A registry made before the eighty-second pass grants nobody a budget or an
  objective, and admits no inference and no research until its owner adds the
  grants.
- An observation of a verified record that rests on a withdrawn one is
  current: a record's state is asked, and not what it rests on. No governed
  path makes such a dependency.
- Under a role registry anybody may be the first to say who a granted party
  is, that it has left, or where a secret comes from. The party, or the true
  source, is refused from then on. Its repair is to follow.
- The explanation of a sound promotion names a hole in it: it asks the
  promotion for the report that the verdict had brought. The repair is to
  follow, too.
- Under a role registry nobody asks whether whoever runs or records an undo
  holds a role over the tool that undoes it. That repair is to follow, too.
- The directory that a new piece of evidence is filed in is not written out
  where it is listed, so that a loss of power may take the evidence with it.
  That repair is to follow, too.
- container-verify stays red at the sixty-ninth pass's commit and at the
  seventy-fourth's until the owner runs it again.

### Stage 5, eighty-fifth pass: whose verdict a record of any kind is, who runs an undo, who says who a party is, and what a name does to a report (AUD-341 to AUD-343, AUD-345 to AUD-351 and AUD-364)

The first pass after the lost findings were written again. The eleven are new.
Six were found while the lost ones were written, and noted for later. Hosted
CI found one, in a test that the pass before this one had added. The other
four came of reading again the modules that judge a memory and that report on
a history, and of putting text that UTF-8 does not hold, and values of other
types, into each field of each kind of record that this repository writes, and
asking every reader of it. What is said here of the code before was measured
at 496dbe0.

**Hosted CI.** At de22ffd, the eighty-second pass's commit, 42 of the 44 had
passed by 14:09 UTC on 30 December; at 1bd3afe, the eighty-third pass's
commit, 39 of the 44 had passed by then, and the others were still running.
Gate I is not met there yet. At 496dbe0, the eighty-fourth pass's commit,
full-suite and dispatch-sensitivity failed, each for one test that this audit
had added there, which asked for the patch release of Python of the host that
it was written on (AUD-364, fixed in this pass); 20 of the 44 had passed by
14:09 UTC on 30 December, and 21 had not ended. Gate I is not met there, and
no job was run again.

**AUD-364, fixed (P2).** A test that came with AUD-328 holds the recorded
report on the distributed checks to a run. It compared all that the report
says but the differences it measured, and the report says which Python ran it.
That is the host's own: 3.12.3 here, 3.12.16 on the hosted runner, and the
project asks for no patch release. The test passed on the one host and failed
on the other, in two jobs. The comparison asks that a report names the release
and leaves it out. All else that the record says is compared, and two
mutations of the record ask that it is.

**AUD-341, fixed (P2).** The directory says which agent a registered instance
is a run of. Since AUD-331 that is asked of whoever judges a task, or a
scientific result. For a record of any other kind the store compared two
names. An agent registered twice proposed a claim as one, and took it up,
verified it and promoted it as the other. A party that had left, or that is
registered to run tools, did as much. The store, the second reader and the
explanation of the record took it. The store folds the directory now, and asks
of whoever moves a record what the task ledger asks of a task's parties, with
the same function. A load from a checkpoint asks it too: the snapshot says who
each party is, and one that does not is not used.

**AUD-342, fixed (P2).** A tool that acts outside is undone by another tool,
on a person's answer. The answer was asked about: whose it is, of which task,
and that it is given once. Whoever then ran the undo was not. Under a role
registry that granted nobody the tool that undoes, it ran for any name, for a
party that had left, and for one that is registered to verify. To undo is to
run a tool. Whoever does it is asked what whoever runs a task is asked, before
anything is written, and by each of the four that read the record afterwards.

**AUD-343, fixed (P3).** An explanation of a record says which link of its
history is missing. It looked for the evidence that a move requires in what
that move had brought. A promotion needs the verdict's report, which the
verdict had brought, so every sound promotion was called incomplete. And a
verdict that was given on a report which the record had before, which the gate
refuses, was not named. The auditor asks what the gate asks now, of what the
record cites by then.

**AUD-345, fixed (P2).** The directory says what a party is registered to do,
which agent it is a run of, and that it has left. A name is registered once,
by whoever comes first. Since AUD-336 and AUD-341 every reader asks the
directory about whoever judges, runs and submits. So under a role registry a
name that no grant names could register a party that the registry lets verify,
as one that runs tools, or register it and have it leave. The party was shut
out of what it is granted, for good. Who a party is that the registry names,
and that it has left, is said now by itself, by an active human, or by the
bootstrap that admits the first one. That holds from where its grant begins,
and for whomever a role is delegated to. It was an attack on what a party may
do, and not a way to do more.

**AUD-346, fixed (P3).** The first record of where a secret comes from binds
every process after it. Under a registry, a grant of the secret took a role
over it and that record took none, so any name could record its own source,
and whoever asked the real one was refused. It takes the same role now. It is
asked for before the value is read.

**AUD-347, fixed (P3).** AUD-299 made the name of a new log last as its
records do. The evidence that the records cite had the same gap. A blob lies
in one of 256 directories, the first in each makes it, and nothing wrote out
what lists it. And the name was seen to by whoever had found the file empty:
had that one died in between, by nobody. The store writes out both names for
each blob, and each handle of a log or of its attestations does so once. So is
the directory in which a witness keeps what it cosigned.

**AUD-348, fixed (P2).** A memory can be assessed: six questions, answered one
by one. One asks whether a key vouches for whoever wrote it. The authenticator
is told whose signatures to ask for. The assessment took "not among the
refused" for "vouched for", so an unsigned entry by somebody who is never
asked was answered YES. The authenticator says now which records a key vouched
for, and only those are answered so. Citations that are no list of names ended
the assessment, and a name of sixty-four letters was taken for a digest, here
and in the assurance graph.

**AUD-349, fixed (P2).** A record's name is its writer's to choose, and the
auditor's command, the consistency check and the package's verifier printed
names as they are. A newline in one wrote a line that no record says: an entry
of the timeline, a check that is consistent, VERIFIED beside a refusal. One
that is no text ended the report, and the PROV export of the whole history.
Each thing that a report says is one line now, and what is not printable in it
is shown escaped. The auditor's command had no mutations. It has ten.

**AUD-350, fixed (P3).** Whoever fails closed handles a store's refusal. Three
records raised Python's own error out of their store's load, which goes past
that: a memory whose text UTF-8 does not hold, a policy's publication with no
document, and a secret grant with no grant. The second reader held the memory.
Each store refuses in its own words now, and both readers refuse the memory. A
test changes each field of the records of twelve modules in turn, and asks
that what their reader raises is its own.

**AUD-351, fixed (P3).** Python's error for such text carries the text. A
secret that is not UTF-8 was refused with an error that held the secret. The
refusal names the secret and holds none of it.

**Before the tests.** Twenty-one of the twenty-two test files that this pass
changes were run, as it ends with them, on the code of the pass before it, on
30 December from 12:44 to 12:46 UTC; one of them again at 13:20, with the test
that a mutation showed to be missing; and two only at 13:44 and 13:47, when
the whole suite had shown that they had to change. Of the 1,715 tests 107
failed. Three of them ask for the words in which the auditor names a party
now, and one for which of two refusals a party meets first. The other 103 say
what the code did. A name, printed as it is, wrote lines of a report or ended
it (25). A move by no other party was taken, or a snapshot that says nothing
of the parties (23). A stranger said who a granted party is, or that it had
left (20). An assessment, or the graph, said of a writer, a citation or a
source what nobody had asked (8). An undo was run by one whom nobody had let
(7). A store's load ended with Python's own error (5). Four each are of a
sound promotion that was called incomplete, of a directory that was not
written out, and of a refusal that held the secret. Three are of who says
where a secret comes from. In the twenty-second file the defect was the test's
own (AUD-364): to the comparison that it had, the recorded report and the same
report of another patch release are two, and to the one that it has they are
one.

**What the whole suite found.** It was run on the tree that was to be
committed, on 30 December from 13:23 to 13:47 UTC: 10,848 tests passed, 22
were skipped, and three failed, in two files. Each forged a review by a party
that the directory has for something else, and asked that an older rule refuse
it: the missing grant, or the rule that whoever ran a check does not decide on
it. What the party is registered to do refuses it first now (AUD-341). The two
files ask for that, and they ask the older rules of a party of which the
directory has nothing. What the suite said of the corrected tree is in the
message of this pass's commit.

**Mutations.** Of the specifications, 35 were run whole here, for this pass
changes their entries or their tests, and of 28 others the 140 entries that
mutate a function it changes: 1,846 mutations. Each was asked with the test
that had killed it before, by itself: that test passes with a comment added to
the file, and fails under the mutant. The 125 that it did not kill, most of
them new, were asked with the whole suites, and so were the 85 of the four
specifications whose tests were changed last. Two lived. One leaves an
admission that nobody could decide out of what `tools/audit_log.py` finds,
which the new specification had no test of; it has one now. The other is
older. It has every branch of a function answer under another key, and this
pass had given that function one branch more, which the mutation covers now.
Each of the mutations is killed.

**The package was built again.** The standalone verifier is version 6. It asks
of whoever ran an undo that a role registry grants the tool (AUD-342), and it
shows each thing that it says as one line (AUD-349). The numbers in the
package are the ones it had.

**What is not established.**

- Everything here was read by one reader. Nobody but the audit has read what
  the audit wrote.
- Without a role registry a name is only a name. Anybody may add a dependency,
  name the policy authorities, spend a budget, or register a second agent.
- Two agents, or two keys, may be one person's. Nothing in a log says so. A
  party that the registry names says itself whose run it is, and what it says
  is taken.
- Parties are told apart by agent where a task gets its verdict, where a
  record of any kind is checked, verified or promoted, and where what became
  of a research objective is recorded.
- A registry made before the eighty-second pass grants nobody a budget or an
  objective, and one made before this pass may grant nobody the tool that
  undoes, or a secret's source. What is not granted is refused until the owner
  adds the grants. No production registry exists.
- A worker writes the record of its own run. One that records a run it did not
  make, and leaves its files, is held to what the verifier's second run gives,
  and only for a tool that gives the same bytes twice.
- A witness's lock is on one host. Every witness here is a fixture.
- A prompt's digest is on the log and the prompt is not, so no replay can ask
  what AUD-284 asks. A reader given the transcripts can.
- The containers of AUD-303's tests are process namespaces on one host. No
  container runtime was run, and no power loss was simulated for AUD-299 and
  AUD-347.
- The ledgers still fold a record filed under another's name: it is well
  formed, and authorized for what its payload names.
- An observation of a verified record that rests on a withdrawn one is
  current: a record's state is asked, and not what it rests on. No governed
  path makes such a dependency.
- A name that is printable can still be spelled to look like another one.
  Whoever has to be sure reads a report's exit status and its JSON.
- container-verify stays red at the sixty-ninth pass's commit and at the
  seventy-fourth's until the owner runs it again.

### Stage 5, eighty-sixth pass: what a step of the research loop says, what a tool leaves behind it, and what an auditor asks (AUD-352 to AUD-363, AUD-365 to AUD-378)

Twenty-six that are new. Five came of reading again the modules around the
second reader, and the research loop. Seven came of what the seventh pass had
recorded for the owner without repairing it: a file that is judged under a
name and opened under it again, and an install that may build what it
installs. Five came of asking the auditor about histories that were forged,
five of changing each field of each record of whole histories and putting that
to every reader, two of what a tool may leave and where it is told to, and two
of what the audit's own ledger had lost. What is said here of the code before
was measured at 702d627.

**Hosted CI.** All 44 check runs ended and passed at 702d627, the eighty-fifth
pass's commit, by 18:38 UTC on 30 December. So Gate I is met there, and no job
was run again. At 496dbe0, the eighty-fourth pass's commit, full-suite,
dispatch-sensitivity and container-verify failed for one test that this audit
had added there, which asked for the patch release of Python of the host that
it was written on (AUD-364, fixed at 702d627). Shard 5 of the mutations failed
with them, and mutation-matrices, which asks for every shard: the eight
mutations of the file that holds that test were not run on a red baseline, and
the shard's other 728 were killed. 35 of the 44 had passed by 20:49 UTC on 30
December, and none was still running. Gate I is not met there, and no job was
run again.

**AUD-354, fixed (P1).** A step of the research loop told by a name what it
had done. The loop names what step 3 observes `obs-<objective>-3`, and the
model names its hypotheses. A hypothesis of that name took the place of the
observation: the step found the name in use and said OBSERVED, and a verified
result that refuted a hypothesis was never put to it. A hypothesis under any
other name in use was "recorded already" in the same way. Names that begin so
are the loop's now, and whether a record is a step's own is told by the
proposal or the result that it cites. The ledger refuses a step that says what
is not on record since the step before, and its second reader names one.

**AUD-357, fixed (P1).** Every effect of a step is keyed by its proposal, so
that nothing is done twice. After a restart the proposal was sealed again from
the recorded answer, with the retrieval context of that moment. With other
sources it was another proposal, and its model run was made a second time. The
ingress takes one proposal for one answer now, and the loop acts on the one
that was received. So does the second reader.

**AUD-365, fixed (P1).** The auditor's command replays a history with the
second reader, and says what it refuses. The second reader is three replays:
of the records, of the tasks, and of every other ledger. The command asked the
first two. In a history with an ALLOW that no rule gives, which the policy
store and the third replay each refuse, it found nothing to report and exited
0; and hosted CI runs it over the governed run's own history. It asks all
three now.

**AUD-372, fixed (P1).** An observation restates what a verified result's
bundle says, and a hypothesis is supported or refuted on it. The second reader
asked who had made the observation, of which result and by which run, and not
whether its values are the bundle's. An observation of a million kelvin, where
its bundle says 331, and the verdict that follows from it: the ledger refuses
that history, and the second reader had nothing to say of it. The proof of the
verdict, checked with that bundle at hand, held. So the auditor's replay and
the consistency check, given the evidence, said nothing either. It reads the
bundle and the report now, and works out again what each output may be said to
be. A test changes each field of each record of a whole history by itself, and
asks that wherever a ledger refuses the result the second reader has something
to say. The check in a process of its own took a directory of evidence and
used it for a proof alone; it uses it for the whole history now. And an
admission that cites what the evidence does not hold is a finding for whoever
gave the evidence, where it was in a list that nobody read.

**AUD-378, fixed (P1).** A load from a checkpoint reads none of the records
before it. It takes the word of a record in the log for the state that they
lead to, and restores the snapshot which that record names. Whoever can append
can write one. A snapshot that holds a record PROMOTED, which the history
leaves PROPOSED, was restored from such a record and a file, by a recovery
that called itself healthy. The checkpoint module says what makes that
harmless: that anyone can replay the whole log, and find the disagreement.
Nobody could. The store folded the record as a position, and the second reader
held its form. Both hold the snapshot to the state that they have at that
position now, where it is at hand and of this reducer, and the record stands
directly after the position it is of. In 787 places of 235 recorded histories
a true snapshot was taken by both, and 4,942 with one thing changed were
refused by both. The load from a checkpoint still takes the record's word, as
it always says that it does.

**AUD-355, fixed (P2).** The end of an objective is recorded before the step
that ended it. After a stop between the two the objective was no longer open,
and the step was never recorded. The next controller records it, where the
objective was given, since the proposal was received, the end that the
proposal asks for.

**AUD-356, fixed (P2).** Two controllers of two agents may work on one
objective. The second took up the answer to the first one's question, found it
no proposal of its own, and recorded the step as refused, while the first
acted on it. It stops now and records nothing.

**AUD-359, fixed (P2).** A run that writes what its contract does not name
completes nothing. A tool that closed the directory it had written in was not
held to that, where it is the same user as the supervisor and that is not
root: the walk of its scope passed over a directory that it could not list,
and so did the capture of what the run left. The task was verified. The
inventory records what it cannot look into, before and after, and the run
fails on it, by name.

**AUD-360, fixed (P2).** A tool that gives the same bytes twice is verified by
running it again. What the second run wrote was reported by the executor and
asked of nobody, so a tool that knew itself run again wrote over the file
under review and was verified. The second run is held to the contract as the
first is. What an undo wrote is in its record.

**AUD-363, fixed (P2).** What a tool prints goes to two files, which were
opened again by their names once it had ended. A tool that closed their
directory, confined or not, stopped the supervisor with Python's own error,
and its task stayed EXECUTING. They are opened for reading before the tool
starts. What is removed after a run is opened first, and no link is followed.

**AUD-370, fixed (P2).** The directory of a run was removed by a function that
calls itself for each level, and past a thousand levels raises what is no
error of the system's, and so was not ignored. A confined tool that left such
a tree in its own scratch stopped the supervisor in the same way. Each
directory is moved up into the first before it is emptied now, and no depth is
too much.

**AUD-371, fixed (P2).** Whoever verifies a task has it read in a process of
its own, and runs a tool again that promises the same bytes. Both checks are
recorded before the verdict, and nothing put the verdict beside them. A task
whose own verifier's check had refused it stood VERIFIED, and the second
reader and the auditor's explanation were both content. The second reader
names a verdict that no standing check of its maker bears out, a second run
that was not compared with each output, and a completion whose outputs nobody
captured as they were. The auditor names a verdict without the checks, and a
second run without a grant. The gate asks for none of this, so what stands in
a history is said, and stands.

**AUD-366 and AUD-367, fixed (P2).** An explanation of a policy decision held
it to a document that some publication holds, and to a rule by its name. It
did not ask whether that document was in force at its place, or whether its
rules give this answer, and so called seven forged decisions complete. Where
the joins find nothing amiss, the second reader is asked now, and the sweep
for gaps goes over each decision. And a record of a task that names no task,
which no ledger folds, was read for whatever it was filed under; a task whose
every record had lost its name was explained as complete. Such a record is a
gap.

**AUD-369, fixed (P2).** The adversarial campaign, the multi-agent study, the
long run and the integrated demonstration each published that the second
reader had found nothing, and had asked it one of its three replays. A
promotion that a stranger had recorded broke no invariant of the campaign. One
function asks all three, for each of them. What three of them had recorded
stands: CI makes it again and compares. The long run's record, of a thousand
decisions, was counted with the one replay and has not been made again.

**AUD-352 and AUD-353, fixed (P2).** The reader in another process was handed
the names of those who must sign, joined by commas, and a name may hold one:
of `lab,b` an unsigned record was read without a word. It is handed a
document. And the second reader counted a service's calls under its name and
the task's joined by a slash, so that two pairs which join alike had one
budget between them, and a faultless history was past it. It counts by the
pair.

**AUD-375, fixed (P2).** Both readers took a hand-out of a job that names no
holder, and one that names no lease. The count of a lease's renewals was taken
from where the hand-out began it: from -1000, the job was renewed forty times
without a refusal, and sixteen is the most. And the record that a run timed
out could cite the lease of the run before it, and ended the one that was
going on. A hand-out names both now, and a lease that nobody has renewed, and
a record that cites a lease cites the one that the task is held under.

**AUD-376, fixed (P2).** The audit's ledger holds a note for what a review saw
in a file and left. As soon as the file changed the note was gone: the tool
wrote its own words in the place, and the next review cleared them.
Thirty-nine were lost so, in the 117 versions of the ledger that were
compared. Each was read against the code as it is. Twelve had been settled
since, two were defects (AUD-377), and twenty-five still hold and are back. A
note stands now until somebody says what became of it.

**AUD-368, fixed (P3).** Four of the auditor's queries counted what names a
thing for what happened to it. A grant that nobody had used was answered with
the task it was issued for, and a run made under one with nothing; a grant for
a tool was an execution of it; a policy and the history itself were tasks that
somebody had touched; and a history in which each read was refused counted no
refusal.

**AUD-377, fixed (P3).** The two defects that those lost notes had named. The
ledger of learned models, given a document without the field that links it to
another, and the reader of an exported history, given one without a field,
each ended in KeyError, past whoever handles the module's own refusal.

**AUD-373, fixed (P3).** An output's path was kept as the task had written it,
and the capture names a file as it lies. Of a directory given with a slash at
its end the tool wrote its output, and the run was FAILED, for an output that
"did not survive to the capture". The path is resolved to the one that the
file lies at.

**AUD-374, fixed (P3).** Each field of each record in 118 histories that the
tests write was changed by itself and put to every reader. Three changes were
refused by a ledger, and the second reader had nothing to say of them: a job
enqueued with null for its attempts, to which its first hand-out adds one, so
that the queue's replay ended in TypeError; a delegation of a grant for the
tool null; and a job made more urgent for no reason. In five ledgers a list in
the place of an id ended the load in TypeError as well, past whoever handles
the ledger's own refusal. A message to nobody was delivered, and a reservation
granted "no" was granted. A count is a whole number now, a tool, a reason and
an id are text, and a reservation is granted or it is not, to both readers.
None of it gave anybody an authority.

**AUD-358, AUD-361 and AUD-362, fixed (P3).** A grant to read names what it
covers as `<root>/<path>`. A root's own name could hold a slash, and a grant
over directory `b` of root `a` covered the whole of a root named `a/b`; a root
is named by one segment now. A file that a run left was judged under its name
and opened under it again, twice for the store, so that a process that
outlives its tool could put another there: it is opened once, beneath the root
that its caller holds, and asked what it is by its descriptor. And two
installs from a lock of hashes would build a release that has no wheel, and
run build code that no lock pins: they take wheels alone.

**Settled of what the seventh pass recorded for the owner.** Its notes on
`_collect_outputs` and on `put_file` are AUD-361, the one on `_do_hypothesis`
is part of AUD-354, and the one on the lock of sigstore is AUD-362.
`write_paths` is gone from the executor, and `separate_verify` takes an answer
for one only if it is an object whose `ok` is true. What it says of `uv.lock`
stands: `connection-pool` 0.0.3 has no wheel, and is built from its pinned
source with tools that are not pinned.

**Before the tests.** The thirty-four test files that this pass changes were
run, as it ends with them, on the code of the pass before it, on 30 December
from 17:25 to 17:29 UTC, and the six that were changed after that again from
21:05 to 21:07. Three of them had ended in errors at first, for a tree of
1,500 levels that one test had left in the folder of all of them, and were run
again. Where a test asks for the count of snapshots, which the code before
does not keep, a stand-in gave it. Of the 3,168 tests 735 failed. 453 of them
ask for a name or an argument that is new, 420 of these for the function with
which the second reader reads a bundle now. The other 282 say what the code
did. Each finding has some of them. A record whose count, tool or id is none
was taken by one reader or by both, or ended a load in Python's own error
(51). A snapshot that the history does not lead to was vouched for, or an
anchor stood where it does not belong, and nobody said so (30). A verdict
stood against what its own verifier had recorded, or an explanation did not
say so (28). A count of calls was kept under two names joined, and most of
these tests ask only how it is kept now (24). An observation of what no bundle
says was taken (16), and so was a hand-out to nobody, or the lease of another
run (16). A directory that a tool had closed was passed over (13). The rest
are of nineteen findings, with ten or fewer each.

Two test files changed for a reason of their own. Each put a lease on every
request of a task, also where the task is held under none, which AUD-375
refuses. They put one where the task has one, or is given one.

**Mutations.** Of the specifications, 50 were run whole here, for this pass
changes their entries or their tests, and of 29 others the 178 entries that
mutate a function it changes: 2,355 mutations. Each was asked with the test
that had killed it before, by itself: that test passes with a comment added to
the file, and fails under the mutant. Those that it did not kill, most of them
new, were asked with the whole suites. One of the mutants made its tool leave
a tree so deep in the folder that pytest keeps that each later control failed
there, so whatever had been asked after it was asked again. The 24 whose tests
need a user other than root were asked as one. Nine lived. Six were given a
test: that a tool is not refused for a place that nobody had made yet; that an
output is found however its contract spells the place; that the second reader
asks whose hypothesis a step reports; that an honest snapshot is not called
false for a move made under a key; that an answer which another ingress
received counts as received; and that the sweep names a task whose own records
leave its name out. Two are of a call whose test another specification runs,
and stand in that one now. The ninth is older: that an explanation says so
when a decision hashes to another digest than it states. The second reader
says that too since this pass (AUD-366), and the test took its word for the
auditor's own. It asks for the auditor's own now, also beside another gap,
where the second reader is not asked. Each of the mutations is killed.

**The package was not built again.** What it states has not changed, and
`tools/assurance_package.py --check` finds nothing to say of it on this tree.
The standalone verifier is version 6, as before.

**What is not established.**

- Fifteen more defects are known, found while this pass was checked, and are
  not in it. Two are P1: a stop between the record that withdraws a source and
  those that move the notes resting on it leaves the notes current; and the
  honest record of a verifier that did not finish has every later governed run
  of its history refused. Their repairs are written and tested apart, and are
  to follow.
- Everything here was read by one reader. Nobody but the audit has read what
  the audit wrote.
- What a tool changes and changes back within its run is seen by nobody, and a
  directory of another user that no tool of this one may enter is passed over.
- The tests of a directory that a tool closed need two users, or one that is
  not root. Here they run as root, with a tool that is `nobody`; on the hosted
  runner as an ordinary user, with a tool that is the same one.
- A history recorded before this pass may hold a step that says what is not
  so. The second reader names it, and nothing repairs it.
- If an agent never comes back, a step that it asked stays open.
- Between a false record of a checkpoint and the next replay of the whole log,
  a recovery that starts from it holds a false state, and says that it did not
  read what came before. Of a snapshot that a reader was not given it says
  nothing.
- The runner's check of a task in a separate process is given no evidence.
  What it calls clean is the records, and not what they cite.
- The gate gives a verdict to whoever holds the verifier's role, whatever the
  checks found. That is said by both of the later readers, and prevented by
  neither.
- The test that changes each field of a history changes one at a time, in one
  history of 85 records. What two changes together would do it does not ask.

### Stage 5, eighty-seventh pass: what an interrupted withdrawal leaves, what one slow check does to a history, and what a record is filed under (AUD-379 to AUD-394)

Sixteen that are new. Nine came of changing each field of each record of 238
histories that the tests write, one value at a time, putting that to every
reader, and reading the code of each kind of change that all of them took.
Five came of following one of those to what it stood for, one of reading what
a workflow says of itself, and one of hosted CI. What is said here of the code
before was measured at b70930a.

**Hosted CI.** At b70930a, the eighty-sixth pass's commit, shard 7 of the
mutations failed, and mutation-matrices, which asks for every shard, failed
with it: one of the shard's 642 mutations lived, for it is no defect under the
hosted runner's Python (AUD-394). 39 of the 44 had passed by 00:56 UTC on 31
December, and 3 had not ended. Gate I is not met there, and no job was run
again.

**AUD-382, fixed (P1).** A source is withdrawn from the governed memory, and
each note that rests on it is stale from then on. The withdrawal was one
record, and the staleness of each note another, which whoever withdrew the
source wrote one after the other. A writer that was stopped between them left
the rest current, in every reader, until somebody withdrew the source once
more. Nothing does that by itself, and nothing said that it was needed. The
record of the withdrawal does it all now, where it is read, in both readers.
Older histories, with a record for each note, read as before.

**AUD-388, fixed (P1).** Each governed run is verified by a process of its
own, and a check that did not finish is on record as one: not ok, nothing
found, nothing read. The second reader held that record to the rule for a
check that vouches for something, and called it an anomaly. The next run's own
verification replays the whole log. So one check that ran into its time limit,
on a busy machine, had every later run of that history refused. A test of this
repository asserted it. A record that says it is not ok vouches for nothing,
and is asked only that it read no further than its own place. All 155 test
files of the substrate were then run with an observer that puts each history
that only the package itself had written to the second reader: 5,169 of them,
and no other false alarm.

**AUD-380, fixed (P2).** Whoever gives the verdict on a run reads each file
that it left, under a grant of their own, and each read is on record. The
later readers asked for the verifier's two other checks (AUD-371), and not for
the reads. A verdict of a verifier that had read nothing, or other bytes, was
called clean by the second reader and complete by the auditor.

**AUD-381, fixed (P2).** An agent proposes a hypothesis, and a recorder writes
it down, citing the proposal. The ledger asked whose proposal it was, and
compared nobody's words: another prediction could stand in the agent's name,
and be supported by the results. It is held to the proposal's own request now,
by digest, and a step of the loop to a proposal of its own kind by an agent of
its objective.

**AUD-384 and AUD-383, fixed (P2 and P3).** A note may name what it rests on
by the bytes or by the result's record. When a governed run was withdrawn,
only the first were found, and a note that cites the result by name stayed
current and could be shown to the next model. The records that the withdrawal
made STALE or REVOKED are withdrawn as sources too. The assurance graph had
passed over the withdrawal of a source, and showed as current what rests on
it.

**AUD-392 and AUD-393, fixed (P2 and P3).** That a run's verdict is withdrawn
is one record too, and what rests on it follows in others, written by whoever
withdrew it. After a stop between them the notes of the run are current until
somebody settles the withdrawal, and nothing in the package does so by itself.
Reuse asks for the verdict that a result stands on. The context of the next
run did not ask, and showed it such a note. It leaves them out now. And it had
taken the last three of the notes by name: whoever named one to sort last had
it shown to every later run. It takes the three that were written last.

**AUD-385 and AUD-389, fixed (P2 and P3).** A task that had completed when its
supervisor stopped is taken up again with the digest of its context. That was
taken from the last record of a context that names the task, by anybody, and
one whose manifest is a text ended every resumption in Python's own error. It
is the context that the task's own worker had recorded when they began it. The
second reader names a record of a context that is none, which every reader had
passed over.

**AUD-394, fixed (P2).** One mutation put the defect of AUD-370 back by the
function of the standard library that the code had used. In Python 3.12.3,
which the specifications are run under here, that calls itself for each level
of a tree, and ends in an error for a tree of a thousand. In 3.12.16, which
the hosted runner has, it does not, so the mutant was as good as the code
there, and shard 7 failed at b70930a. It calls itself for each level now,
whatever the library does. The 122 mutations that this pass adds or changes
were asked under Python 3.13.14 as well, where the library does not either,
and each is killed there too.

**AUD-387 and AUD-391, fixed (P3).** An answer that the log is clean through
its head, by a process that says it replayed none of it, was taken, and so was
the record of an undo that says it completed and exited 1. Each is held to the
number beside it.

**AUD-390, fixed (P3).** A record says in its payload what it is about, and is
filed under the same name. Each of the 55 kinds in the recorded histories was
filed under another in turn: 50 were applied as before, and were missing from
what one finds under the name. The store whose record it is refuses it now,
after its own questions, so that what is wrong in itself is still refused for
that; and the second reader names it, by a table of its own that a test holds
to be the same. Four kinds are let be, for they have no one name: a message,
which names whom it is for and its task; a policy's decision, whose caller
says what it is filed under; and a store's records of its own snapshot and
policy, which are about all it holds.

**AUD-379 and AUD-386, fixed (P3).** The second reader took NaN for JSON, and
admitted a report that the first refuses. Numbers that are JSON and that no
float holds were put in each place of a bundle and its report, 1,756 cases,
and both readers agree in all. Four texts said that a workflow's steps are all
queued before any runs, which has not been so for long; they say what happens.

**Before the tests.** The twenty-nine test files that this pass changes were
run, as it ends with them, on the code of the pass before it: all of them on
30 December from 23:26 to 23:35 UTC, and the seven that changed after that
once more, on 31 December from 00:04 to 00:17 UTC. Of the 3,037 tests 254
failed. 79 of them ask for a name that is new: 55 for the question whether a
record is filed under what it is about, eleven for the function that finds an
attempt's context, eight for what the tasks keep of each run's files, and five
for the one that holds a hypothesis to its proposal. The other 175 say what
the code did. A record filed under another name was applied, or no reader
named it (59). A verdict stood where its maker had read nothing, or something
else, and an explanation called it complete (21). An answer that says it
replayed nothing was taken, and so was the record of one (17). A hypothesis or
a step that its proposal does not hold was recorded (16). A check that did not
finish was called an anomaly (12). The graph showed as current what rests on a
withdrawn source, or hung a note on bytes that are nowhere (11). A context
that is none was passed over (9), NaN was read as JSON (8), and what rests on
a withdrawn source stayed current (7). Ten are of the five findings that have
three or fewer each. The last five are in older tests, which this pass has ask
for more.

In fifteen of the files nothing fails there. Twelve write or change records by
hand that stood under another name than their own, and stand under their own
now; one wrote a hypothesis that its proposal does not hold (AUD-381). In the
fourteenth a test is named after what it asks (AUD-386). The last counts how
often a run reads the whole log, and the code before does not ask what this
pass's asks without one reading more (AUD-392).

**Mutations.** All 5,276 mutations of the repository were asked in this pass.
The plan had named 2,621, of the specifications whose entries or tests it
changes and of the functions that it changes, and two of those lived. One lets
a revocation of a role be folded that the rules refuse (RF32). Its test had
written that record under a name of no delegation, and the new rule of AUD-390
refused it for that. The other takes any record that states a context's digest
for that context (DP24): since AUD-389 the second reader names such a record,
and a proof quotes nothing that it names, so asking once more did nothing. The
proof asks no more, and the entry changes the rule that does it now. The first
could be so wherever a test writes a record by hand, and not only in what the
plan had named. So the other 2,643 were asked too, and each of the 161 test
files that make records was run with an observer that lists every record filed
under another name than its own, and what the readers say of it. Twelve files
had tests that asked only that something is refused, and wrote it under
another name. They write it under its own now.

Twelve were added after that, for what no mutation had touched. Those, the
mutations that the changed tests kill, and those whose entry or function had
changed since they were asked, 1,205 in all with the last of the other 2,643,
were asked on the code that is committed. Each was asked with the test that
had killed it before, by itself: that test passes with a comment added to the
file, and fails under the mutant. Those that it did not kill were asked with
the whole suites, and the 60 whose tests need their own order in that order.
One lived: that the auditor asks of a verdict what the last attempt had left,
and not what one before it did (A88). It has a test now, which was added after
that run and changes no other. X100 was changed last (AUD-394), and the 106 of
its specification were asked once more. Each of the mutations is killed.

**The package was not built again.** What it states has not changed, and
`tools/assurance_package.py --check` finds nothing to say of it on this tree.
The standalone verifier is version 6, as before.

**What is not established.**

- Everything here was read by one reader. Nobody but the audit has read what
  the audit wrote.
- The verdict of a verifier that read nothing is named by whoever reads the
  history afterwards. The gate that gives the verdict does not ask it.
- The record of a run does not say on which inputs the tool was run. The
  task's record and its job's say by digest which it was to have, and nothing
  in the log shows that it had those.
- A transition that somebody makes in the authority store directly, and not
  through a governed withdrawal, does not reach the notes that name the
  record.
- The sweep changes one value at a time. What two changes together would do it
  does not ask, and of what it found to be taken by all, a reader judged what
  matters.
- Of the 4,670 operands of `and` and `or` in the substrate's modules and in
  the verifier of the assurance package, no mutation touches 2,961, and which
  of those a test would miss is not known. The 33 that this pass had written
  or left so were asked: each was taken out of its condition and the test
  files of its module were run. Twelve were not missed. Two of those said
  nothing, for what stands beside them had answered already, and are gone. Ten
  have a test now, and a mutation.

### Stage 5, eighty-eighth pass: what a stated error is worth, what is said of nothing, and rules that no test held (AUD-395 to AUD-416)

Twenty-two that are new. Six came of asking the models and their checks how
near to the solution they are, over the parameters that they admit, the slab's
beside a sum of the exact solution in 80 bits. Eight came of asking the small
modules of the scientific kernel what each of them says when there is nothing
to say it of. Four came of asking, of every condition of the substrate that no
mutation touches, what would miss it. One came of altering the header of a
model's checkpoint, one of reading the defect ledger to its end, and two of
asking which other places state an error, when all this was done. What is said
here of the code before was measured at 7115fd2.

**Hosted CI.** All 44 check runs ended and passed at 7115fd2, the
eighty-seventh pass's commit, by 05:13 UTC on 31 December. So Gate I is met
there, and no job was run again.

**AUD-395, fixed (P1).** The slab model has a check that sums the exact
solution as a series. Its coefficients were taken by a quadrature that does
not resolve the later terms, and the sum ended after 400 of them, whatever the
time. For a simulated time below about a thousandth of what heat needs to
cross the slab, that is no solution. The check called itself exact to
rounding, refused each of 109 correct runs drawn there, and left the wrong
value in its report, with a bound of a few 1e-12 K beside it. In the tests'
own cases it is off by up to 1,265 K. The coefficients are in closed form now,
the sum is as long as the time asks for, and the error is a bound that is
added up with the terms. Where that takes more than 20,000 of them, the check
did not run, and says so.

**AUD-396, fixed (P1).** The model quotes each temperature with an estimate of
its own error, and its checks, a ranking and an uncertainty budget judge by
that. Of 1,815 runs drawn over the admitted parameters, 549 were off by more
than three times what they state, and by up to 700 times. The estimate took
each point by itself, where two runs can agree by accident; it said nothing of
what the time stepping does not damp; and it held no grid to the layer at the
face. It is taken over the whole profile now, of each of the two causes by
itself, and a grid that does not resolve the layer is refused with the number
of cells that would. On 19,184 grids the error is at most 1.38 times what is
stated. The checks refuse such a run, so nothing wrong was admitted: of 350
drawn runs none that a check had passed was further off than what a claim is
held to.

**AUD-398 and AUD-399, fixed (P1).** The other two checks had the same fault
in their own answers. The method of lines left out what its integrator errs,
and was further off than it says in 42 of 140 runs. The finite elements took
one grid for every problem, and with a one-dimensional solve in the place of
FEniCSx they were further off than three times what they say in 443 of 2,919.
Both choose their grids by the time and the film now, and both have no answer
where that would take too much. FEniCSx itself runs on hosted CI only: here
its acceptance campaign was run with that solve in its place.

**AUD-397, fixed (P2).** A correct run could say of itself that it loses heat,
because what it lost was held to the heat exchanged, and in a slab at its
ambient that is next to nothing. 490 of 919 such runs said so. It is held to
what rounding can come to, and the assurance package's verifier, which imports
nothing of the model, works out the same for itself.

**AUD-400, AUD-401 and AUD-403, fixed (P2).** Three statements could be made
of nothing, or against their own numbers. Two results were called equivalent
where the contract compares no output of theirs. A budget in which no error is
established gave its value plus or minus 0. A verification report was taken
that says PASS and measured more than it allows. Each is refused, or says that
nothing is established.

**AUD-402, AUD-404 and AUD-405, fixed (P3).** A correlation of nought over
nought was given as 0; a selection of more than there is called itself full; a
unit took digits of other scripts; and a run's identity could hold parts that
nobody had looked at.

**AUD-406 to AUD-408, for the owner (P3).** Three more are in modules that the
development dataset is generated from: the identity of a run calls a library
resolved whose files nobody recorded; a correct run of the adsorption model
can say that it captured more than arrived; and a result's own class takes an
invariant that contradicts its numbers. The changes are written down in the
register, and are not applied, for they re-identify the dataset, as AUD-035
does.

**AUD-409 and AUD-410, fixed (P2).** 4,956 conditions of the substrate were
touched by no mutation. 3,843 of them were replaced by a constant, each by
itself, and up to six of the tests that reach it were run, and more of them
where those did not miss it. The other 1,113 have one answer in every test, so
that none could miss them. These were read, and so was what nothing missed.
Most of it says the same in other words. Some of it decides who may do what,
and has a test now, of both readers where both have the rule. In writing
those, one difference between the readers came out: the second read a registry
of roles that the deployment's own reader refuses, with a field more, a
revocation without a reason, or a grant that ends before it begins. Of 166
registries, each with one thing changed, both read the same ones now.

**AUD-415 and AUD-416, fixed (P2).** Two rules proved to say less than they
should while a test was being written for them. An objective names how many
model calls may be made for it. That was asked before a step's request, and a
request may make two attempts: an objective that allows one call made two, and
one that allows three made four. A request is given no more attempts now than
the ceiling has left. A call that was granted and that a crash kept back was
counted as well, and is not any more: the only call that an objective allows
could be lost that way. And the gateway compares a prompt with the context
that its call names before it sends anything (AUD-284). It did not ask what
stood under the name of the answer's form, nor whether an item had anything
beside its text. A sentence in either place went to the model, and the record
said that the context was all that it saw. Of 68 prompts, each with one thing
changed, 7 were taken for the context's own, and none is now.

**AUD-411 and AUD-412, fixed (P3).** A checkpoint's header that is nested too
deep, or holds a number too long, ended its reader in Python's own error. And
two statements of the defect ledger were contradicted by its own entries. That
file, of 12,642 lines, was the one that the audit had not read whole. It has
now.

**AUD-413 and AUD-414, fixed (P3).** The evaluation of a learned model ranked
equal values as a sort had left them. A representation that has collapsed to
one point separated the test split from the other perfectly, at 1.0, where it
separates nothing. And a run of one seed stated an interval of no width. The
recorded evaluation, made again, is what it was. Over 30 seeds, as in the two
recorded experiments, a 95% interval holds the mean 93 times in 100: both
documents say so now, and none of their verdicts is near enough to change.

**Before the tests.** The 52 test files that this pass changes were run, as it
ends with them, on the tree of the pass before it, on 31 December until 07:42
UTC. Of the 5,782 tests 201 failed. 76 of them ask for a name that is new, 69
of the slab model's checks and seven of the package's verifier. The 69 were
run once more with the old functions under the new names, and 59 of them fail
on what comes out: the model is off by up to 1,917 times what it states, the
method of lines by up to 545 times, and the series by up to 1,265 K beside a
bound of 2e-11 K. The other ten ask what was right before. By finding, the 201
are of the series 35, of the model's estimate 15, of the method of lines 12,
of the finite elements 10, of rounding 16, of the verification report 28, of
the registry 25, of a run's identity 21, of the evaluation of a learned model
8, of the comparison 6, of an objective's calls 4, of what a prompt shows 4,
of the checkpoint's header 4, of the ranking 3, of a step of what is no
objective 3, of units 2, of one seed 2, and one each of the budget of nothing
and of the ledger. The last is a forgery in the package's tests, which states
the opposite of the budget's verdict; that verdict has turned, for the
estimate covers the error that was measured now.

In thirty-six of the files nothing fails: they ask rules that the code already
had (AUD-410).

**Mutations.** 279 are new, 14 changed what they say, and one gave way to a
better one. All 5,497 that there were at 04:02 UTC on 31 December were asked
first, each with the test that had killed it before, by itself: that test
passes with a comment added to the file, and fails under the mutant. That
killed all but 33. AUD-413 to AUD-416 came after it, with 58 of the new ones.
So the 13 specifications that they change were asked once more, whole, with
the entries of others that change a function which they change, and with the
33: 845 in all. It showed that a test of the second reader's words failed for
a sentence that this pass had changed. The sentence is as it was, a step of
what is no objective has one of its own, and the 169 that touch it were asked
again. The 42 that no single test answers for were asked with the whole
suites, eleven of them in the tests' own order. Each of the 5,554 is killed.
Of the 293 that are new or changed, 273 were killed under the second
interpreter as well; the tests of the other 20 need JAX, which is not
installed for it here.

**The package was built again.** Its numbers are the new model's. The
standalone verifier is version 7: it works out for itself what the model's
roundings can come to (AUD-397), and says of a package that was made for
another version that it was.

**What is not established.**

- Everything here was read by one reader. Nobody but the audit has read what
  the audit wrote.
- That the slab model and its checks are as near to the solution as they say
  was asked of drawn parameters, and is no proof. The model's estimate is an
  estimate: its error is up to 1.38 of it, where a check allows three.
- What the method of lines' integrator errs is a hundred times its tolerance
  by measurement, and by nothing else.
- The same was asked of the adsorption model and its check over 400 drawn
  runs, and of the thermal network over 100, its check of 64 of them. They
  keep to what they state, but for AUD-407. Of the exported unit's check it
  was asked with the unit's integrator written again here, for its runtime is
  on hosted CI only: 2 of 14,875 outputs were further off than it allows, by
  up to 3.2 times, each at a step of one and a half of the fastest time
  constant. Such a run is refused.
- The conditions of the scientific modules and of the tools that no mutation
  touches, 5,187, were listed and not asked.
- That an objective keeps to its model calls is the controller's doing. The
  log has both numbers, and no reader compares them.
- None of this compares a model with a measurement. The slab is a textbook
  problem.
