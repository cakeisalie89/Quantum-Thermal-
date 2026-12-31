# Agent Authority Substrate — how a claim becomes canonical

Infrastructure for governed scientific agents. Nothing in it is a
measurement, and nothing in it is a scientific result.

`agent_substrate/` is the authority for how claims *about* this project become
canonical. It is infrastructure, not science. Read §6 before reading anything
else into it.

The machine-readable form of this document is
`authorities.json → authorities.agent_authority_substrate`; the code is the
authority and this document mirrors it.

## 1. Why this exists

The scientific tree answers *what did the model compute?* Nothing in it
answers the questions that surround a long-running process and that such a
process cannot be trusted to answer about itself:

- what is canonical right now, and who made it so?
- what evidence supports that, and has the evidence changed since?
- if a parameter moved, what silently stopped being true?
- if the process died mid-promotion, what is the state?
- can any of it be rebuilt without trusting the running agent?

Each of those is a question about *authority*, and each has a failure mode
where the system keeps working and quietly stops being correct. That is the
class of failure this layer exists to make loud.

## 2. Layering

Each layer depends only on those above it, so the dependency graph is a line
rather than a web:

| Module | Answers |
|---|---|
| `canonical.py` | one byte representation, therefore one digest |
| `projection.py` | which reducer produced a projection; a snapshot from other code is replayed, never restored |
| `safeio.py` | confined reads: symlink-refusing, descriptor-relative, bound to an inode rather than a name |
| `hostid.py` | whether a process that held a lease is still there: boot id, pid and start ticks in its own process namespace, and from any other a byte of the log's lock file that it holds while it lives |
| `actions.py` | every durable action name, which reducer owns it, and where a record says what it is about: a store refuses a record of its own that is filed under another name (AUD-390) |
| `result_rules.py` | what a `scientific_result` must show before its record is VERIFIED or PROMOTED -- the named, versioned admission policy `scientific_result.admission/2` (a history admitted under `/1` is decided under `/1`, never reread): a PASS from independent code about that exact bundle, every invariant holding, the check's own value and error for each output it compared (AUD-025), and ORIGIN: both documents captured by governed tasks before their verdicts, the check run by none of the proposer, the decider and the run's executor. Decided by the store on the live edge, again on replay and on snapshot restore (unreadable evidence: UNVERIFIABLE, never silently VERIFIED), and again by `reconstruct.py` in its own code |
| `learned_rules.py` | no `learned_*` record becomes VERIFIED or PROMOTED (NF-1T): no admission policy for learned models exists, and every learned output is `LEARNED_PREDICTION`, `NON_AUTHORITATIVE`, `REQUIRES_EXTERNAL_VERIFICATION`. Refused by the store on the live edge before the append and again on replay; restated, not imported, by `reconstruct.py` |
| `governed_model.py` | a scientific-model result from proposal to authority: the model run and its independent check as two governed tasks by different executors, and the authority decision by a reviewer who did neither (Phase 2); a proposal reuses a VERIFIED or PROMOTED result with the same run identity only when that result's evidence re-derives intact; what is withdrawn takes with it the notes that name the result by its record (AUD-384). Each model runs under its own governed tool: the transient slab, the RC network, its FMU and Langmuir capture. Its production caller is the Snakemake rule `governed_model` |
| `events.py` | append-only hash-chained log; the authority history. State is folded only from `read_verified()` / `read_verified_from()`: the raw `read()` refuses any other `agent_substrate` module, and `tools/verified_read_guard.py` refuses it tree-wide (D-2026-76). A `GOVERNED` history (AUD-020) is read only by a log holding the key registry and the role registry its first event declares. A log opened with `signing=` signs every record its writers append with the key of the record's actor (AUD-021), and refuses an actor it holds no key for before writing |
| `authority.py` | the transition table: what may become canonical |
| `evidence.py` | content-addressed store: what a cited digest resolves to. A file that it takes in is asked about and read through one descriptor, beneath the root its caller holds open (AUD-361) |
| `ed25519.py` | Ed25519 signatures (RFC 8032), standard library only: a REFERENCE implementation -- an oracle, and the signer of test identities. Not the production trust provider: one unaudited transcription, not constant time, and a review surface nobody else maintains |
| `signature.py` | the signature-provider seam: a provider states its scheme and its ASSURANCE. `REFERENCE_ONLY` verifies and signs only test identities; production authentication needs a provider the deployment injects that states `VETTED` and passes the conformance gate (RFC 8032's vectors, and every refusal a conforming Ed25519 makes). None is configured here: EXTERNALLY_BLOCKED |
| `principals.py` | who wrote an event, when a key registry supplied from OUTSIDE the log is given: attestations beside the log bind each event hash to a registered key, and `authenticate` refuses a missing, unknown, mis-assigned or non-verifying one. The store and the independent reader refuse an unauthenticated history when handed an authenticator. Production keys are PENDING external provisioning: none exists here and `production_registry()` refuses rather than authenticating nothing. A history declared `AUTHENTICATED_REQUIRED` (`begin_history`) is enforced in the verified-read primitives of `events.py`, so no reader of it can skip authentication by omission; `READER_COVERAGE` says, reader by reader, what each does. A history declared `GOVERNED` (AUD-020) also names the digests of its key registry and its role registry: a log opened on it without both, or with others, reads nothing; every role-enforcing reader enforces the registry its log was opened with (`roles.enforced`); the independent reader restates the requirement; and a deployment pinning `GOVERNED` refuses a history declaring less. `Signing` is what a log handle writes with (AUD-021): every store, ledger and runner appending through it signs by the signed-append protocol, so a governed history is written by the governed path rather than record by record |
| `capability.py` | authority as a bounded object, not an ambient flag |
| `idempotency.py` | durable request identity, scoped to (owner, tool, key) so a guessed string reaches nothing |
| `readpath.py` | who may read what: default-deny, capability-checked, every attempt recorded |
| `tools.py` | tool contracts and a default-deny registry |
| `execution.py` | kernel-bounded execution; a timeout is not a success. When the host allows unprivileged namespaces a tool runs in its own user, PID, network and IPC namespaces, and each run records the isolation it actually got (D-2026-149). One run at a time in a writable scope: a run holds its scope directories from its first inventory to its last, so a concurrent run is never charged with another's writes (D-2026-185). An output is a run's when the file is not the one that lay there, unchanged, before the run began: what an earlier attempt left completes no later one (AUD-300). How long a run has taken is asked of a clock that nobody sets (AUD-301), and each limit is one the kernel takes for a bound, no longer than the tool's contract gives (AUD-302). A directory in its scope that nobody can look into is named, since what was written there is not known (AUD-359), and what a tool prints is read through files that were opened before it began (AUD-363) |
| `_ns_init.py` | PID 1 of a tool's namespaces: runs the tool as an ordinary process, reports its exit or signal through a pipe, and its exit takes every process left in the namespace with it |
| `checkpoint.py` | a cached verification result, never a second truth |
| `proposals.py` | the AI proposal ingress: a proposal is a content-addressed envelope with a closed schema, received NON_AUTHORITATIVE (`proposal.receive`, idempotent by id) and submittable only as a governed model run whose result starts PROPOSED; it reads the log through `read_verified` and refuses what it cannot verify, asks of each source it cites whether it is still what it was, at the receipt and at the submission (AUD-278), and it can reach no authority of its own -- a proposer cannot even take its own claim into review (D-2026-105) |
| `inference.py` | the inference gateway (Gate B): spending authority granted by the root issuer (`inference.budget`), and each model call reserved at its worst case under the writer lock (`inference.reserve`), dispatched inside its lease (`inference.dispatch`) and settled once at a rule-given cost (`inference.result`); a context built under a policy no longer in force is refused, a prompt is sent only if the recorded context that its call names shows it, item by item (AUD-284) and with nothing beside its items (AUD-416), responses go to a transcript store that is never the evidence store, a provider's claimed identity is recorded as a claim, and a model's answer becomes a proposal only as a `proposal-envelope/2` that an ingress checks against the record; an idempotency key names one question, and another request under a held key is refused with nothing recorded (D-2026-184); it holds no credential |
| `_inference_worker.py` | the provider side of the gateway's process boundary: a standalone script, run under `python -I` with an empty environment, that alone reads the provider credential from a file root outside the repository, and passes on no reply that repeats it; its live mode refuses until the owner chooses a provider (OD-1) |
| `research.py` | research records (Gate C), none of them authority: objectives registered by their owners, hypotheses with structured predictions recorded as the proposing agent's, observations read only from VERIFIED or PROMOTED result bundles, and statuses whose verdicts the ledger COMPUTES from current observations, numerical resolution included; lost currency propagates from a result to its observations, hypotheses and conclusions; a verdict or conclusion rests only on observations usable at its own time under their source's freshness policy, a lapsed one is appended EXPIRED and carried like any other loss, and a re-observation renews a verdict rather than ending it (Assurance F, D-2026-169); an objective may state its question as data -- the prediction and the documented point -- and is then observed only at that point and concluded only on that prediction (D-2026-179); `scientific_context` reads back, from the bundle an observation cites and its record's transitions, everything the run and its check stated (Gate F, D-2026-180); an objective may name its assignees, and a hypothesis from any other agent is refused (Gate E, D-2026-183); no agent that works on an objective records what became of it, and only its owner opens it again (AUD-285); a hypothesis says what the proposal that it cites asked for, and a step cites a proposal of its own kind (AUD-381) |
| `assurance_graph.py` | the causal assurance graph (section 6.1, D-2026-171): a disposable projection of the verified history with typed edges taken only from recorded fields (evidence, verification, derivation, dependency, context, authorization, summary, supersession, and, kept apart, a model's output and an agent's request); answers an auditor's questions about any node and predicts what a withdrawal makes stale and what it merely exposes, with all that came of it since (AUD-294); bytes that two tasks left stand while one of them stands VERIFIED (AUD-333), and a note does not once its source is withdrawn (AUD-383). It decides nothing; the governed system's own cascades are held to its prediction |
| `prov_export.py` | a read-only, versioned (`qt-prov/1`) W3C PROV-JSON export of a verified history (Assurance J): one activity per event, associated with its actor; the causal graph's recorded edges as PROV relations -- evidence edges are derivations, a model's output, a request, a citation and a context's contents only influence, verification and promotion are attributed to who did them, a superseded memory is invalidated. Reads back to the graph and the events it came from; says what it does not represent; refuses a history that does not verify; writes nothing, and nothing imports it (D-2026-175) |
| `transparency.py` | Merkle transparency commitments over the log (Phase C): RFC 9162's Merkle Tree Hash over the event hashes in order, with its leaf and node domain separation, and its inclusion and consistency proofs, each verified as the RFC states. A proof is O(log n) hashes where the witness's extension proof is every record since its last head. Held to the Certificate Transparency project's published roots for RFC 6962's test leaves. A root binds records and does not judge them, and it does not fix its own size: a checkpoint must state the size beside the root. Imports nothing internal. The witness's tree checkpoints are built on it, and so are archived segments: a prefix's FRONTIER, the roots of the perfect subtrees covering it, extends to the root after a segment, which a consistency proof carries to a checkpoint |
| `witness.py` | independent witnesses to the log's head (Assurance E, D-2026-170): a checkpoint names a log's origin, position and head; a witness cosigns only a head whose records extend the last one it cosigned, refuses rollback and fork, answers one request at a time (AUD-274), persists before it answers, and trusts nothing first after losing its state; `verify_witnessed` reports TRUNCATED and FORKED against a trust root and states how far the witnessing reaches; a cosignature dated further ahead than the reader's own age says nothing of that age (AUD-276), and a root that names one key twice is no root (AUD-275). Closes M-3 in protocol. Its tree checkpoints (Phase C, `witness-cosignature/2`) cosign a log's origin, size and Merkle root, and accept a larger tree only with a consistency proof of O(log n) hashes; `verify_tree_witnessed` reports TRUNCATED and FORKED by root. A trust root's quorum must be a majority of its witnesses (AUD-018), and `TrustRoot.tolerates` states how many faulty witnesses it survives; a witness provisioned again after losing its state counts as faulty (AUD-019). TLC checks both in protocol 7 (`docs/formal/WitnessQuorum.tla`). Every witness here is a fixture with a TEST key; an independent witness is the owner's to deploy |
| `archive.py` | archived segments of the log (Phase C): the canonical lines of records start..end-1, sealed with their digest, the frontier of the records before them and the tree root after them. `verify_segment` checks one segment alone against a tree checkpoint: every line as the log's reader reads it, the chain from its first link, and its records as the tree's leaves at their positions, at O(log n) hashes beyond its own bytes. `verify_archive` checks every segment from genesis, their continuity, and the last root against the checkpoint, and says how far the archive reaches. Neither authenticates, and neither hands back a record of a history that requires authentication: those are read after `restore`, by the log's own reader with its authenticator, and a restore leaves the whole history at the path or nothing (AUD-291); sealing is GATED in `READER_COVERAGE`. Sealing reads a verified log and leaves it as it was; nothing here truncates or compacts a log |
| `freshness.py` | freshness (Assurance F): whether an observation still holds is judged, never written onto it. Typed policies an objective's owner records per source (HISTORICAL by default, SOURCE_WITHDRAWAL, UNTIL_EVENT, INTERVAL, PERIODIC; no universal TTL), and what an observation is at a stated time: FRESH, HISTORICAL, UNKNOWN, SUPERSEDED or WITHDRAWN. FRESH is the owner's stated assumption about how fast the world changes, not a measurement of it now (D-2026-169) |
| `research_loop.py` | the bounded research controller (Gate C): one model request per step through the inference gateway, each proposal acted on through the one route its kind has (only MODEL_RUN executes, through the governed path with an independent check), within the objective's step and call ceilings, each attempt of a request being a call unless it was never sent (AUD-415); a crash anywhere in a step resumes from the log without doing anything twice. An answer that is no proposal is a refused step, and a conclusion's reason is the record's verdict (D-2026-178). A deployment's sources may add retrieved text, tool output or memory, each in its own tier and never as the owner, the policy or the state; a registered secret or anything credential-shaped refuses the context before anything is sent (D-2026-179). The model contracts a deployment offers are shown beside the policy and enforced: a run of a model no contract offers is refused (D-2026-180). Two controllers on one step ask one question between them, and the one refused stops without recording anything (D-2026-184); the gateway's transcript store is a supervisor store of the governed path (D-2026-185). Which independent check is asked for each model is the controller's check table: `CHECKS`, or the table a deployment states (`checks=`), each entry a model and one check, and each contract held to it; naming a check admits nothing, since the result is still admitted only as `result_rules` says (Stage 3). A record is the step's own by the proposal or the result that it cites, never by its name (AUD-354); the step that ended an objective is recorded after a restart too (AUD-355), another agent's step is left to its controller (AUD-356), and one answer makes one proposal, whatever the sources say since (AUD-357) |
| `policy.py` | versioned rule documents, deny-overrides, dated decisions; a document's expiry is judged at the latest time the history has reached (`events.judged_at`), so a clock set back revives nothing (D-2026-168) |
| `secrets.py` | references that travel, values that do not, redaction at the surface |
| `netauth.py` | egress as a bounded grant; default deny, label-wise hosts |
| `store.py` | live projection, transactional through the log |
| `learned_lifecycle.py` | a learned model's documents -- architecture, meta validation, dataset, training run, checkpoint, evaluation, distributed report -- as records through the existing `record.create` / `record.depend` actions, each digest link checked before anything is written; an upstream that is REVOKED, REJECTED or STALE is refused (NF-1T) |
| `invalidation.py` | transitive consequence of a change: it goes on past a record that another writer has moved meanwhile, and takes in what came to rest on the origin since it was planned (AUD-280) |
| `reconstruct.py` | a *second* implementation, for differential verification; it also derives a decision's justification from the verified history as it stood at the decision -- proposal, model call and budget, context and policy in force, proposer and decider, evidence held and re-hashed, dependencies, what changed -- and verifies a presented proof by recomputing every field and condition, never using the proof's own claims (Assurance D, D-2026-167); it names a task completed on what nobody captured, and one VERIFIED against the checks that its own verifier recorded (AUD-371) or by a verifier that read nothing of what the run left (AUD-380); and, given the evidence, it asks whether an observation says what its bundle does (AUD-372) |
| `separate_verify.py` | runs that second reading in another PROCESS, under an import guard that admits only the five modules the reader needs (the package, `events`, `canonical`, `actions`, `reconstruct`) and refuses every other `agent_substrate` module -- an allow-list since D-2026-126, when the deny-list it replaced was found never to have named `authority` or `tasks`. The child reports what its readers REFUSE as well as their anomalies (AUD-022), and reads an authenticated or GOVERNED history under the public roots the parent hands it, with the authentication restated in `tools/verify_assurance.py` rather than imported (AUD-023). Which records must be signed is handed over as a document, so that a name may hold a comma (AUD-352). An answer that vouches for the log says that it replayed it (AUD-387), and one that did not finish vouches for nothing, and spoils nothing after it (AUD-388) |
| `tasks.py` | durable work: state that survives the process that started it |
| `scheduler.py` | the durable queue: readiness, leases, retry, cancellation; a job is handed out for the task it was queued for (AUD-326) |
| `memory.py` | what the agent remembers, kept structurally apart from evidence; the record that withdraws a source withdraws every note that rests on it, through other notes too (AUD-382) |
| `memory_trust.py` | six questions about a remembered statement, answered separately: does the chain hold, did a key vouch for its writer, does a policy govern it, does its evidence resolve, do two readers agree, is it a fact (never, for a memory). Both readers read under the roots of the log it is given (AUD-023) |
| `evidence_terms.py` | the evidence vocabulary: nine properties a check can establish (a citation exists, its bytes verify, it is relevant, it supports the claim, a result passed its verification, a decision was authorized, a claim holds of the world now, a history is intact, a history records a state) and, for each registered check, the one it establishes and what it is mistaken for; it decides nothing and imports nothing internal (D-2026-162) |
| `trust_labels.py` | trust labels (Assurance C): what is known of a piece of content -- its origin, the properties registered checks established for it and where each answer is recorded, what it was made from and how, and whether it is still current; what is made from something withdrawn is not (AUD-296). No transformation (summary, paraphrase, retrieval, relay, citation, index, explanation, agreement) grants or keeps a property; only a registered deterministic check adds one, with its prerequisites and a reference. Labels are derived from what the system records and decide nothing; tests/test_noninterference.py holds the system's authority outcomes still under untrusted content (D-2026-166) |
| `claim_check.py` | semantic claim verification (section 6.3): for one claim, three answers never merged -- whether its citations hold (the observations exist and their bytes re-hash and say what was recorded), whether its evidence is admitted (ledger status, freshness standing, the store's re-derived admission), and what the admitted evidence says (SUPPORTED, CONTRADICTED, INSUFFICIENT_EVIDENCE, UNVERIFIABLE, CONFLICTING_EVIDENCE), judged against every admitted observation, cited or not, each with its bytes read again (AUD-289). A closed grammar reads a sentence only in full and `research.evaluate` judges it (DETERMINISTIC); a checker's opinion of anything else is reported as ASSESSED and never established. Writes nothing; nothing in the package imports it (D-2026-173) |
| `context.py` | what the agent was shown, recorded apart from what is true; a recorded manifest that leaves out what no context may, or whose bytes are not those of its items, is none (AUD-292), and the context of an attempt is the one that its own worker recorded (AUD-385) |
| `agents.py` | several agents, role separation, and a human that cannot be simulated |
| `audit.py` | turning the log into answers, and finding provenance holes: a record is read for the task or the record that its payload names, and one filed under another name is a gap in both (AUD-286); a run is explained by a grant that let whoever made it run that tool (AUD-323); an explanation from a window of the log has the window for a gap (AUD-287), and one of a result says when no task that left its bundle stands any more (AUD-334); a decision that these joins find nothing amiss in is put to the second reader, which comes to it again from the document in force (AUD-366); a task or a record whose own records do not name it is not explained as complete (AUD-367); what a grant was used for is the reads it allowed and the runs made under it, not its own record (AUD-368); and a verdict is explained by the checks that whoever gave it made once the task had completed, and by their own grant to run the tool again (AUD-371) |
| `tools/audit_log.py` | those answers as a COMMAND: read-only, fail-closed, and run by CI over the governed run's own log; its replay asks all three of the second reader's, of the records, the tasks and every other ledger (AUD-365), and its sweep for gaps goes over each policy decision as well (AUD-366) |
| `_artifact_tool.py` | the subprocess entry point a governed run executes |
| `_index_tool.py` | the second tool: it hashes declared workspace files, so its result depends on the workspace rather than on its request — and it needs a READ guard a write allowlist cannot supply |
| `governed_tasks.py` | **the production caller** — a real workflow, mediated end to end: policy, queue, identities, capability, context, network guard, evidence, independent verification, note. What a tool leaves is captured whole or its run fails (AUD-359), and a second run that writes what its contract does not name verifies nothing (AUD-360). A run is shown the notes that were written last, and none that rests on a run whose verdict was withdrawn (AUD-392, AUD-393); an undo is on record as completed only where it exited 0 (AUD-391) |
| `rag_index.py` | read-only retrieval over the reviewed corpus: an offline BM25 index over the documents a reviewed commit allowlisted, returning verbatim cited spans stamped `RETRIEVED_TEXT_NOT_EVIDENCE`; it generates nothing, reaches no network and decides nothing, and its one crossing is the workspace guard's read side |

**The log is the truth and everything else is derived from it.** A lost
projection costs time, never authority.

## 3. The invariants

`authority.py` is specified as an explicit transition table rather than
scattered conditionals, so the reachable states are enumerable and the
forbidden ones are provably unreachable rather than merely unwritten.

| | Invariant | Why |
|---|---|---|
| **I1** | `PROMOTED` is reachable only from `VERIFIED` | promotion is the moment a claim becomes canonical; allowing it from `PROPOSED` makes verification optional in practice |
| **I2** | `REVOKED` and `REJECTED` are terminal | withdrawn authority that can be re-promoted is not withdrawn; recovery requires a NEW record, which leaves a trail |
| **I3** | `STALE` cannot return to `PROMOTED` directly | a dependency changed, so the prior verification no longer describes the current inputs; the path back runs through `VERIFIED` |
| **I4** | the proposer may not verify their own record | an agent that can propose and verify has no verification, only a more expensive way to assert |
| **I5** | policy cannot self-authorize | a transition is evaluated against the policy recorded when it was requested; changing policy does not retroactively bless past transitions |
| **I6** | every transition requires the evidence its edge declares, **and that evidence must resolve** | see §4 |

## 4. I6 was half a guarantee until the evidence store existed

`check()` originally enforced I6 by requiring each evidence value to be a
SHA-256 digest. That check is *syntactic*. An agent could promote a record by
citing `"a" * 64`: a perfectly well-formed digest of nothing at all.

`evidence.py` closes it. A digest is a *name*; the store is what turns a name
into bytes, and it refuses unless the bytes hash back to the name. With a
resolver attached, a fabricated citation is rejected at the gate:

```python
check(req, resolve=store.contains)                  # transition gate
AuthorityStore(log, evidence=store)                 # also at record creation
```

Creation-time enforcement matters independently: the log is append-only and
hash-chained, so a fabricated citation caught only at promotion would already
be a permanent, unremovable fact.

The resolver is *optional* rather than mandatory, for two reasons that are
not convenience:

1. the state machine must stay testable without a filesystem;
2. a replay verifying historical transitions may legitimately run against a
   store that no longer holds long-expired evidence, and forcing resolution
   there would turn an archival policy into a retroactive authority failure.

**The store does not trust its own layout.** A blob's path is derived from its
digest, but the filesystem is not a party to the integrity claim — files can
be renamed, replaced, or symlinked by anything with write access. Every read
re-hashes and compares. `contains()` verifies by default; the cheap
present-but-unchecked answer is available only as an explicit
`verify=False`, because an unverified containment check answers "is there a
file at that path", which is the question a tamperer wants asked.

## 5. Verification discipline

Coverage says a line ran. It does not say anything would have noticed if the
line were deleted. Each enforcement point a mutation specification names is
therefore deleted in turn, and the suite must fail. Not every refusal in this
layer is named: one that no specification reaches is not shown by them to be
load-bearing, and `tests/test_mutation_reach.py` finds those. Sixteen of the
specifications:

| Matrix | Spec | Mutations |
|---|---|---:|
| Shared-log action ownership: FOREIGN is skipped, UNKNOWN is refused | `tools/mutations/agent_actions.json` | 6 |
| Several agents: identity that cannot be borrowed, a human that cannot be simulated | `tools/mutations/agent_agents.json` | 82 |
| Audit queries and provenance-gap detection | `tools/mutations/agent_audit.json` | 126 |
| Checkpointing, incremental verification, and the projection snapshot | `tools/mutations/agent_checkpoint.json` | 129 |
| Evidence store, and the authority gate wired to it | `tools/mutations/agent_evidence.json` | 32 |
| Capabilities, tool contracts, and bounded execution | `tools/mutations/agent_execution.json` | 117 |
| Memory and context: influence without authority, and a view that is not state | `tools/mutations/agent_memory_context.json` | 114 |
| Network authority: default deny, label-wise hosts, pinned addresses | `tools/mutations/agent_netauth.json` | 86 |
| Governed reads: confinement at the open, and who may perform one | `tools/mutations/agent_readpath.json` | 28 |
| Versioned policy: rules that decide, and decisions that survive | `tools/mutations/agent_policy.json` | 35 |
| Durable scheduling: readiness, ownership, retry, cancellation | `tools/mutations/agent_scheduler.json` | 83 |
| Secrets: references that travel, values that do not | `tools/mutations/agent_secrets.json` | 63 |
| Agent substrate: state machine, log, projection, invalidation, reconstruction | `tools/mutations/agent_substrate.json` | 104 |
| Durable task lifecycle and the governed production path | `tools/mutations/agent_tasks.json` | 40 |
| The instrument itself: every check the mutation harness makes | `tools/mutations/mutation_harness.json` | 37 |
| workspace write authority and retrieval trust (recovered defects) | `tools/mutations/governed_tasks_authority.json` | 23 |

**1,105 mutations across these 16 matrices**, each count the number its
specification declares, as `tests/test_mutation_reach.py` holds. Other
specifications mutate this layer too, and
`.github/workflows/agent-substrate.yml` runs every specification in
`tools/mutations/` on each push, in shards; a single survivor fails the
workflow. A number in this table is a count of MUTATIONS DECLARED, which is a
fact about the specification; whether they were killed is a fact about a run,
and the workflow is the place that keeps asserting it.

Re-run any of them with:

```
python3 tools/mutation_matrix.py tools/mutations/agent_substrate.json
```

The harness exits non-zero on a survivor, on an anchor that no longer matches
its source (a silently skipped mutation is a mutation that tested nothing),
and on a source it failed to restore byte-identically. It refuses to start
against a red baseline: all N mutations would "fail the suite" for the
pre-existing reason and the report would read as a perfect score. It also
refuses to start when a previous run died mid-mutation, because a leftover
mutation is a DISABLED SAFETY GUARD that no test is currently reporting; and
when it reverts a tracked file a mutated build damaged, it keeps a copy of
what it discarded under `.mutation-quarantine/`, because `git checkout` cannot
tell damage from an uncommitted edit and it destroyed real work twice before
that copy existed.

A surviving mutation means a check is unprotected — not that it is redundant.

### One anti-pattern, found in four reducers

The hostile campaign found that the task replay re-authorized a forged record
against the starting state the RECORD declared. The fix was local; the lesson
was not. An event may state what it claims occurred — the replay must decide
what state actually existed immediately before it, and never let the event
choose the authority context it is judged against.

Auditing every reducer for the same shape found three more, two of them worse
than the original:

- **The authority store checked nothing at all.** Not the edge, not the role,
  not separation of duties, not even the `src` it wrote into its own payload.
  One appended line moved a record from `UNDER_REVIEW` straight to `PROMOTED`
  — the state carrying canonical authority, reachable only from `VERIFIED` by
  I1 — and `store.canonical()` reported it. `reconstruct.py` refused the same
  log correctly, and that is exactly what hid it: the test asserting "an
  unauthorized transition in the log is not applied" asked the *independent*
  reader, while the live projection every caller consults applied it. A second
  reader is a detector, not a substitute for the first reader being right.

- **An agent could answer its own escalation.** "No arrangement of roles
  substitutes for a person" is the strongest claim the multi-agent layer
  makes, and every check enforcing it lived on the write path. The reducer
  assigned the record's own fields, so one appended line recorded a decision
  no human made, by the party that raised the question.

  Its other door stayed open until the audit found it (AUD-201). The record
  that *raises* a question has the fields an answer fills, and the directory
  took them as written: an agent appended one, in its own name, raised already
  `ANSWERED` with a person named as the answerer, and `compensate()` ran an
  external undo on it. It was the authority store's mistake again: the second
  reader had always refused the record, with a test and a mutation of its own,
  and nothing had asked the directory. `tests/test_every_action.py` now
  changes each field of each kind of record that carries authority, and
  requires the acting reader to refuse whatever the second one does. It
  requires the other way too (AUD-216). A reader that acts refuses a record it
  cannot read, and the whole history with it, so the second reader is what is
  left to say why; and of a participant registered as proposer and verifier
  both, or a grant issued again under its id for another task, it said nothing.

- **A retracted memory note could be un-retracted.** A statement its author
  had withdrawn, presented as current again, in the store that feeds context.

The audit has found more since:

- **A recorded egress request was taken at its word** (AUD-202). The network
  authority decides a request under the lock and writes what it decided, and
  its replay counted any record that said it was allowed: by anybody, in
  anybody's name, to a host no grant covered. An allowed request is decided
  again where it stands, by both readers.

- **A URL was judged as one parser reads it and fetched by another** (AUD-206,
  AUD-207). A backslash inside a host ends it for `requests` and not for
  `urlsplit`, so a grant on `*.allowed.example` covered a request that went to
  another host; and a grant on `/v1` covered `/v1/%2e%2e/admin`. A host is now
  made of a name's characters, and a path that climbs on any common reading is
  under no prefix.

- **A credential in a URL was asked about by nobody** (AUD-235). Given a
  secret store, the egress decision refused a body that carried a registered
  secret to a host no secret grant pairs it with. It asked nothing about the
  path, which it then wrote in its own log, nor about the query, which its
  parse dropped without a word; and a body percent-encoded as `quote()` does
  it, broken into lines, or held in a set or a bytearray, was called clean
  (AUD-236). The decision asks all four places now, a refusal withholds the
  place that held the secret, and what the redactor cannot look into it no
  longer calls clean. Nor was it asked whose secret it is (AUD-247): one grant
  over any secret, held by anybody, let every secret go to the host it named.
  Each secret found needs a grant over it now, held by whoever sends it, in
  that task, with that tool, and in force.

- **A connection nobody had asked about went wherever its name resolved, and a
  datagram went anywhere** (AUD-250, AUD-251). A governed run works inside a
  socket guard that is given no decision, for what a dependency opens by
  itself. The guard authorized such a connection and let it go at once: under
  a grant that names a host and permits public addresses alone, it reached
  loopback where the name resolved there. It is held to the decision made for
  it now, as a connection under a given decision always was. And the guard
  asked about connections only: a datagram needs none, and left with no grant
  at all. `sendto` and `sendmsg` are asked about too.

- **A role was asked for, and not whose the task was** (AUD-259). Any
  submitter could cancel or reject another's task. Any worker could time out a
  run whose lease somebody else held, which puts the work back in the queue
  while its tool is still running. Both readers took it: they had the same
  table of roles, and nothing beside it. A submitter moves what it submitted
  now, and a worker what it holds.

- **Three more refusals lived on the write path alone** (AUD-260, AUD-261,
  AUD-262). A cancel that the scheduling policy had refused was folded once it
  was written. So was a policy decision giving a reason that no rule gives, and
  a memory entry past the bounds its store sets for whoever loads it. Each is
  asked again on replay. And a read is recorded under the root it was made
  from, where it was recorded under whichever its caller named (AUD-258).

- **The queue's replay asked less than the queue** (AUD-265). `dispatch`
  refuses a job whose dependencies have not succeeded, whose backoff is running
  or whose attempts are spent. `report` never puts a failed verification back
  for another try. A record of any of these was folded, and so was a field that
  no writer of that move writes. Each is asked again on replay now. Two things
  the writers did not ask either: `mark_ready` ended a job's backoff, and two
  schedulers that each found the last slot free both handed out work for it
  (AUD-266). Capacity is asked once more under the lock.

- **A ledger wrote what it could not read again** (AUD-229). Each writer asked
  what somebody had thought to ask, wrote the record and folded it; what the
  reducer then refused was already durable, and every load refused it from
  then on. An agent with no roles was enough. The reducer is asked before the
  record's bytes are written now, under the writer lock, the authority store's
  and the proposal ingress's last (AUD-246), and
  `tests/test_own_reader.py` makes the writes of twelve ledgers with one
  argument at a time wrong, and names those it does not make.

`scheduler.apply` and `reconstruct` already did it correctly, which is where
the corrected shape came from rather than being invented.

**A note on what defence-in-depth costs.** Adding the replay checks made seven
write-path mutations survive — the two layers now catch each other. They are
not redundant: the write path refuses *before* the append, so a forged
decision never becomes a permanent hash-chained fact, while the replay path
refuses records that were never offered to the write path at all. Each now has
a test that provokes it with the other unable to fire, and two of those tests
were themselves wrong on the first attempt: they used one actor that was both
an agent and the asker, so the two rules masked each other again.

### What separation of duties assumes

The state machine refuses a transition whose actor is the record's own
proposer, and `agents.py` refuses to register one identity holding both
EXECUTOR and VERIFIER. Both compare IDENTITIES, which is the only thing a
process can compare — and it is worth being explicit about what that leaves
open.

For a governed task, a record of any kind and a research objective, the
identity compared is the AGENT, not the name it acted under (AUD-277,
AUD-331, AUD-341, AUD-285). The directory says which agent each registered
instance is a run of, and another run of the agent that did the work is no
second party. A party that nobody registered is an agent of its own, and an
unregistered name equal to an agent's id is that agent. Every reader asks it
of the directory as it stood at the act.

Three registered identities, each holding one role, all operated by the same
adversary drive a task to VERIFIED. Three colluding service accounts are
indistinguishable from three independent ones, because distinguishing
genuinely independent principals from cooperating ones needs an external
identity authority and this repository deliberately contains none.

What that failure does NOT reach is everything content-addressed: the
artifact is still the bytes the record names, cited evidence still has to
exist and hash correctly, the write allowlist still binds the path, egress
from this process is still refused without a grant (mediation, not child
containment — see R21/R32/R54), and the history still says which identity
did which part — so an investigator who later learns the three accounts were
one person can find every record they touched. The assumption fails with a
trail rather than silently, and its blast radius is bounded by every other
guard. `tests/test_agent_collusion.py` is that case, written out.

### Who may hold a role (AUD-011, AUD-017)

Separation of duties compares identities. Until `roles.py`, nothing said
which identity may hold which role:

- A transition's role was whatever its request or record named, held only
  to the edge.
- An agent registered by anyone could hold VERIFIER.
- A secret grant or an egress grant had no issuer authority.

A **role registry** is now the root. It is a document supplied from outside
the log and pinned by its digest, like the key registry. Each grant names a
principal, a role, a scope and the positions it holds for. Scopes are
`kind:`, `tool:`, `budget:`, `objective:`, `policy:`, `secret:`, `egress:`,
`approval:` and `release:`, each followed by a value or `*`.

A reader given a registry holds every governed act to it, before the record
is written and again on every replay:

| Act | Role | Scope | Held by |
|---|---|---|---|
| propose a record | PROPOSER | `kind:<kind>` | `AuthorityStore`, `reconstruct` |
| a record transition | the role it claims; SYSTEM needs VERIFIER or PROMOTER | `kind:<kind>` | `AuthorityStore`, `reconstruct` |
| say what a record rests on | PROPOSER, being its proposer, until a verifier takes it up; then VERIFIER or PROMOTER | `kind:<kind>` | `AuthorityStore`, `reconstruct` |
| name whose policies promote | POLICY_OWNER, over every policy | `policy:*` | `AuthorityStore`, `reconstruct` |
| publish a policy version | POLICY_OWNER | `policy:<id>` | `PolicyStore`, `AuthorityStore`, `reconstruct`, `reconstruct_subsystems` |
| issue a secret grant, or say where the secret comes from | SECRET_ISSUER | `secret:<id>` | `SecretStore`, `reconstruct_subsystems` |
| issue an egress grant | EGRESS_ISSUER, over every host it names | `egress:<host>` | `NetworkAuthority`, `reconstruct_subsystems` |
| submit, execute and verify a governed task | PROPOSER, EXECUTOR, VERIFIER | `tool:<tool id>` | `GovernedTasks`, `reconstruct_tasks` |
| undo what a governed task did | EXECUTOR of the tool that undoes | `tool:<tool id>` | `GovernedTasks`, `reconstruct_subsystems` |
| reserve spending | EXECUTOR | `budget:<budget id>` | `InferenceGateway`, `reconstruct_subsystems` |
| record a hypothesis, an observation, a step or a status | EXECUTOR; for a status, its owner needs no grant | `objective:<objective id>` | `ResearchLedger`, `reconstruct_subsystems` |

The other rules:

- **Delegation.** A holder may pass a narrower copy of a grant marked
  `may_delegate` to another principal, once, in the log. Only PROPOSER,
  EXECUTOR, VERIFIER and PROMOTER may be delegated. The issuing roles,
  policy ownership, human approval and release authority are the root's to
  give. A delegation holds only while its parent does, and only its
  delegator revokes it.
- **Positions.** Revocation and expiry are positions, as for keys, so
  earlier acts stand.
- **Recovery.** A checkpoint folded under other grants is not restored: the
  history is replayed under the reader's own.
- **Registration.** Under a registry, agent registration confers nothing. It
  takes nothing away either. Who a party is that the registry names, and that
  it has left, is said by itself, by an active human or by the bootstrap, from
  where its grant begins (AUD-345).
- **Signatures.** A signature is not an authorization: an authenticated
  principal holding no grant is refused like any other name.

`tests/test_role_authority.py` holds each of these as an attack beside its
control, and `tools/mutations/role_authority.json` removes each check.

What it does not do:

- **No production registry exists.** `production_role_registry()` refuses
  until the owner provisions one and pins its digest. Who holds each role in
  production is the owner's decision.
- **Enforcement is a reader's option until the history says otherwise.** A
  reader given no registry reads roles as it always did. A history declared
  `GOVERNED` (AUD-020) names its role registry by digest, and a log opened on
  it without that registry reads nothing.
- **Two roles have no enforcement point yet.** HUMAN_APPROVER and
  RELEASE_AUTHORITY can be granted, and nothing consumes them. An escalation's
  answer still rests on the directory's HUMAN principal, and there is no
  release path.
- **The capability ledger's root issuer** is still the first issuer on a log.
- **SCHEDULER and SYSTEM task moves** are the control plane's, held to the
  edge alone.
- **Without authentication, a name is a name.** A writer able to append
  under any name can append under a holder's.

### The same question, asked about identity instead of state

The sweep above asked, of every reducer: *what decides the state this event is
judged against?* The follow-up asked it of the other thing a payload names —
**who**. Separation of duties, lease ownership, and every "was this permitted"
answer rest on identity fields, and a field the acting party writes is not an
answer to a question about the acting party.

`scheduler.apply` and `reconstruct` are named above as having already got the
*state* invariant right. They had, and both were wrong about identity. That is
the point of asking the second question separately.

- **A task that never ran could name its own executor.** The earlier fix
  compared a completion's `executed_by` claim against the execution record —
  *when there was one*. With no `task.execution` event at all there was
  nothing to disagree with, and the `or claimed_by` fallback supplied the
  claim. So the cheapest forgery was not to fake an execution but to omit
  one: a single actor created, leased, "executed", completed and **VERIFIED**
  its own task, naming a ghost as executor. The production projection, the
  independent reconstruction and the audit index all agreed with it, and none
  of them reported anything. Three readers, one hole, because all three read
  the same field.

- **The audit asked the forger whether the forgery happened.** `_gaps` checks
  that executor and verifier differ. It exists *only* for a log that did not
  go through the gate — the state machine forbids it otherwise — and it read
  the executor from `detail["executed_by"]`. Over a history in which one actor
  did both jobs, it reported a clean separation of duties. That is worse than
  no audit: it converts "nobody checked" into "checked and fine".

- **The scheduler's replay never looked at who was reporting.** `report()`
  refuses an outcome from anyone but the lease holder, and refuses a late one
  from a holder whose lease has lapsed. Both refusals lived on the write path
  alone, so they were advice: the rejected worker appends the identical record
  to the log, and the next process to load the queue folds it in and calls the
  job SUCCEEDED. The replay now re-derives ownership, lease liveness, the
  attempt count, and whether a requeue's "the lease lapsed" is *true* — the
  last one because the requeue edge is the one edge out of `DISPATCHED` that
  somebody else is meant to take, so it cannot be guarded by actor at all.

- **A recorded policy decision was folded in unread.** The record names its own
  verdict, its own rule and its own policy version — and carries the whole
  request, so the verdict is recomputable. It was not recomputed. A forged
  `policy.decision` claiming `ALLOW` under a rule that does not exist loaded
  cleanly, and the audit index repeated it verbatim as the reason something
  was permitted. It is now re-evaluated against the document in force *at that
  position*, which is the version the decision was made under, not the one
  written since.

- **Every grant had a window with one end.** Capabilities, egress grants and
  secret grants all checked expiry and none checked issuance. A grant recorded
  at seq 90 answered "was this permitted at seq 20?" with yes — and that is
  precisely the question an incident review asks. A grant written after the
  fact retroactively covered it. Worse, `issued_seq` was the record's to name:
  content-binding by digest catches tampering, not a self-consistent lie. The
  ledgers now **stamp** the start from the log and refuse a record that names
  its own, and the check is closed at both ends.

Two further findings came out of the same pass rather than from the identity
question directly: a second egress grant under a live `grant_id` used to
*overwrite* the first on replay (`issue()` refuses a duplicate id, so that path
was reachable only by a record written around it — which is the record it
mattered for), and `capability_id`/`task_id`/`evidence_digest` were checked
carefully everywhere and needed nothing.

**What this does not establish.** The log's `actor` field is an assertion by
whoever wrote the record. Checking it raises the bar from "any string in a
payload" to "the right name, at the right log position, inside a live lease" —
it is not authentication, and the log file remains the trust boundary it always
was. Who may *issue* a grant is asked apart from this. A capability is issued
by its log's one root issuer, or delegated by its holder and no wider; a
secret or an egress grant is issued by a holder of SECRET_ISSUER or
EGRESS_ISSUER, where a role registry is held. A log's first issuer is its
root because it wrote first, which is again an assertion.

### Reads had the write side's old defect, and kept it longer

The write side learned this the expensive way: a guard that validated an
output directory and then let the caller call `write_bytes` on whatever it
liked was advisory, and a recovered adversarial test proved it by overwriting
`README.md` and writing `{"status": "PASS"}` into a tracked output during
an ordinary test run. The fix was to move the allowlist to the point of
the write.

Reads had exactly the same shape and had not been fixed. Every governed read
was `validate a path string` … later … `open(that string)`, and the gap
between those two lines is where the file becomes a symlink to somewhere
else, or a FIFO that never returns, or a different inode entirely. The
evidence store and the governed *verification* step — the one place whose
whole job is to be harder to fool than the code that produced the result —
were both built that way.

`safeio.py` is the primitive. The authorized root is opened once as a
directory descriptor; every component is opened descriptor-relative with
`O_NOFOLLOW`, so a symlink anywhere on the path is refused rather than
followed; `O_NONBLOCK` on the final open means a substituted FIFO is refused
instead of turning a bounded read into an indefinite hang; the *opened object*
is `fstat`-ed and must be a regular file within bounds; and an expected digest
binds the result to content rather than to a name. Once the descriptor exists
the kernel has bound the operation to an inode, so renaming or replacing the
name afterwards cannot redirect the read.

`readpath.py` is the authority above it: default-deny, capability-checked,
with every attempt recorded — permitted or refused — naming the actor, task,
capability, the resource requested, the `(device, inode)` actually opened and
the digest of the bytes. Never the bytes: a read is exactly how a secret would
reach an audit trail.

The split matters. The primitive has to be usable by the evidence store and
the event log, which read their own storage and have no subject to authorize;
the capability check belongs above it. That is the same division the write
side already makes.

**What it does not do** is contain. A process that calls `open()` itself is
unaffected. `openat2(RESOLVE_BENEATH)` would make confinement a single atomic
kernel decision rather than a per-component walk, and this Python exposes
neither it nor `os.RESOLVE_BENEATH` — an unavailable platform primitive, and
the module says so rather than implying a guarantee it cannot make.

### The instrument's own blind spots

Two failure modes of the harness itself came out of a red hosted run, and
neither was a wrong answer -- both were the harness reporting a kill that had
not happened:

- **A drifted anchor tests nothing.** An anchor whose text no longer appears
  in the source mutates nothing at all. The harness reports `ANCHOR DRIFT`
  and exits non-zero, which is right and expensive: it is found after the
  matrix has spent its minutes, and only for the spec that was run. Four
  mutations were silently broken across the committed specs at once -- two
  matching nothing, one that no longer parsed, one a no-op. Every committed
  spec is now checked STATICALLY in `tests/test_mutation_specs.py`, a file no
  spec runs (AUD-088): each anchor must match exactly once, each replacement
  must change something, and each mutated source must still parse. Over the
  149 specs of that day, the first two took a tenth of a second and the third, which
  parses every mutated source, 39 seconds; the harness's own validation of
  every spec, which reads each mutant's symbol table (AUD-094), took 34.

- **A mutation "killed by timeout" is a badly written test.** Two mutations
  -- an unbounded lock wait and a leaked lock descriptor -- were killed only
  by the harness's 300-second backstop. That counts as a kill while saying
  nothing about which check was lost, and it cost 600 seconds of wall clock
  on every hosted run. The cause was on the test side: `pool.map` has no
  timeout, and nothing bounded a single blocked append. `tests/hangguard.py`
  now provides one deadline for the whole suite (a second copy is where two
  deadlines drift), and the two mutations fail in 6 and 31 seconds with a
  named error instead of 300 with none.

A third came out of reading the kills the harness reported with no test
(AUD-093, AUD-094):

- **A kill is a test's.** The harness read pytest's FAILED lines and its
  exit status, so every way a run can fail without a test failing read as a
  kill. A mutant whose module did not load, a class attribute made a
  dataclass field ahead of fields with no default, was counted; so was a
  suite the HDF5 library ended by faulting in its own process; and two
  entries raised NameError on the path they were written to change, calling
  or reading what their module never defined, so that each kill was the
  crash, while a third had outgrown its anchor and did more than it said. The
  harness now loads each mutant of a Python file in a fresh interpreter
  before its suites run, reads pytest's ERROR lines as well as its FAILED
  ones, and counts none of these: a mutant that does not load or cannot be
  collected under is STILLBORN, a suite a signal ended is KILLED BY A SIGNAL,
  one that failed naming no test has NO VERDICT, and each fails the run. A
  mutant that reads a name nothing defines is refused before the run,
  unless its entry says in `reads_undefined` why its code never runs. A
  kill a fixture's setup made now names its test.

### What a hostile campaign found that isolated tests could not

Every subsystem here already had adversarial tests, and they all passed. What
they could not answer is the question an operator actually has: given a
participant that is TRYING, in one world, across a whole run, does anything
accumulate? `tests/test_agent_hostile_campaign.py` drives one hostile agent
through 24 attempts against a single shared log, each of which must be refused
by the rule it attacks, then asks what the whole history shows.

It found the most serious defect in this package to date.

**The replay re-authorized against a starting state the WRITER supplied.**
`projection()` says, in its own comment, that it re-authorizes so "a forged
log entry cannot become state simply by being present". It called `check()`
with `src` read out of the record. That authorizes nothing: every pair in the
transition table is available to a forger who names a convenient starting
state. One appended record claiming `EXECUTING -> TIMED_OUT` moved a task out
of `VERIFIED` — a SEALED state, the thing the machine exists to make
unreachable.

The existing forgery test missed it by choosing `EXECUTING -> VERIFIED`, which
is not an edge at all, so the record was refused for a reason that had nothing
to do with the property being claimed. That is the "passes for the wrong
reason" shape, sitting in the test guarding the property that matters most.

`scheduler.apply` and `reconstruct.reconstruct` both already compare the
claimed `src` against the state THEY replayed. The task projection was the odd
one out, and it is the one on the production path. It now refuses a record
whose starting state the replay disagrees with, naming the tampering rather
than silently correcting it.

**And the auditor disagreed with the enforcement path.** With the forged
record present, `explain_task` reported the task as `TIMED_OUT` and raised no
complaint, because it took the last `dst` it saw — while `projection()` was
refusing the same records. An auditor that answers with the forged outcome
tells a reader the attack worked. `explain_task` now makes the same connected-
walk check `explain_record` already made.

### The separation-of-duties bypass

The second reader found this within minutes of existing, and nothing else
had.

Separation of duties is the central claim of this package — "an agent that
verifies its own work has not verified anything" — and it is checked against
`task.executed_by`. The projection took that value from a transition PAYLOAD:
a field written by the same actor whose independence was being checked.

So the worker holding the lease could complete its own task while naming a
fictitious executor, and then verify it as VERIFIER. It worked. One string in
a payload defeated the property the whole layer exists to hold.

Nothing found it by reading the code, and no isolated test could: every
individual step was legitimate. The independent replay reads the executor
from the EXECUTION record, the projection read it from the payload, and
comparing the two disagreed at exactly the prefix between them — with the
bypass underneath.

The execution record is the durable statement of who ran the tool. The
projection now learns the executor from it, and refuses a transition whose
claim disagrees rather than preferring the claim.

### Three mutations were removed as EQUIVALENT, not because they survived

After that fix, two mutations of the resulting expressions survived. They are
unreachable-difference changes: the guards immediately above refuse any
transition whose claimed src or claimed executor disagrees with the replay,
so by the time either expression evaluates, its operands are equal. An
equivalent mutation surviving is not evidence of an unprotected check, and
leaving one in the matrix would be a permanent false finding.

They were removed, and the equivalence is asserted by a test that enumerates
every combination rather than by a comment nobody re-derives. The checks those
expressions actually rest on are separate mutations, and both are killed.

A third joined them later, for a reason worth separating from the first two.
`_recheck_decision` asks `in_force_at(policy_id, ev.seq)` for the document
that decided; swapping it for `in_force(policy_id)` is a no-op, because
`apply` is only ever reached in log order — `load` replays oldest-first and
both write paths apply the event they just appended — so only versions
published at or before `ev.seq` have been folded when the re-check runs.

That is a fact about the CALL SITES rather than about the expression, so the
call sites are what the test asserts: five of them, in `load`, in the two
branches of `_fold_new`, and in `_append_decided`, which judges the record it
is about to write at the head and folds it once it is written. Add a caller
that folds out of order and the test fails, and the mutation becomes
meaningful again and belongs back in the spec. The
non-retroactivity property itself is P4's, which mutates `in_force_at`
internally and is killed.

A fourth was removed for a different reason again. `V11` deletes recovery's
branch for an in-flight task carrying **no lease record at all**. That branch
is defensive, and the state it defends against cannot occur: the edge into
`EXECUTING` carries `requires_lease`, and replay re-authorizes every
transition, so no projection this code produces can hold one. The mutation
could not differ, so it was removed rather than left as a permanent false
finding — and what makes the removal re-checkable is a test that asserts the
edge refuses a lease-less task. Weaken that edge and the test fails, and the
mutation becomes meaningful again and belongs back in the spec.

### Survived is not one finding

Re-running the extended matrices left four mutations alive, and they had four
different causes. Treating "survived" as a single verdict is how a matrix
becomes a score to improve rather than a question to answer:

| | Cause | Answer |
|---|---|---|
| `S27` | **Reachable, untested.** The secret grant's stamp runs only when the store has a log, and every test used a log-less one. | A log-backed test. |
| `G18` | **Reachable, untested.** Both projections pass `executed_by=task.executed_by`, so the guard in `check()` is unreachable through either — but `check` is a pure public function and a third caller may pass anything. | A direct test of the gate's own contract. |
| `A22` | **Undetectable at its anchor.** The `task.execution` step's `detail` is built from a fixed key list with no `executed_by`, so preferring it over the actor could not differ. | Re-anchored where the same defect IS observable — and the key list, the only reason the original line was safe, is now asserted. |
| `P18` | **Equivalent**, as above. | Removed, with the reasoning pinned by a test. |

Two more survived and were neither: `N6` and `N7`, the write-path lease checks
the new replay checks now also cover. Those are the defence-in-depth cost
described above, and the isolating tests assert on the LOG rather than the
exception — with the write-path check gone, `report()` still raises, but only
after the record is a permanent hash-chained fact and the queue can never be
loaded again.

### A second reader, because one reader with a hole says nothing

`reconstruct.py` was already a second implementation of the authority-record
replay, written in plain dictionaries and sharing no reducer with
`AuthorityStore`. It now does the same for the TASK lifecycle, and that
addition is not symmetry: the task projection is the one on the production
path, and it is the one that turned out to re-authorize forged records against
a starting state the record itself declared. Every one of its own tests passed
over that hole. A second reader is the defence against the class — not because
it is more careful, but because two readers that disagree say so.

Writing it found a defect in the new reader immediately: it dropped the lease
at the step after `LEASED`, so it refused every completion and diverged from
the live projection on every healthy run. The comparison caught that in its
first execution, which is the point.

The two differ in what they do about a refusal, deliberately.
`governed_tasks.projection` is ENFORCEMENT and raises, because a reader that
cannot tell which records went through the gate must not hand back a state.
`reconstruct_tasks` is DIAGNOSIS and records the problem and keeps going, so
one bad record does not hide the twenty after it. The governed Snakemake rule
asserts both, so a divergence fails the build.

### What property testing found that mutation testing could not

Mutation testing asks whether a check that EXISTS is load-bearing. It cannot
ask whether a check is MISSING, because there is nothing to delete. The
Hypothesis state machines in `tests/test_agent_substrate_properties.py` and
`tests/test_agent_machine_properties.py` drive the real objects through
generated histories and assert the invariants after every step, which is the
question mutation testing structurally cannot pose.

Two scheduler defects came out of the second one, both in three steps, both
asymmetries rather than crashes:

- **A job could be enqueued onto a dependency that can never succeed.**
  `enqueue` already refused work that would wait forever twice over — for
  capacity it could never have, and for a dependency nothing had recorded.
  A parent already `CANCELLED` is the same condition with the same
  consequence, and was accepted. The set of states from which `SUCCEEDED` is
  still reachable is now derived from the edge table by backward search, for
  the same reason `SEALED` is: a list written beside the table is a second
  place to forget.

- **A terminal failure did not cascade.** `cancel` cascades and says why —
  "the alternative is a dependent that waits on work nobody will ever do" —
  and `invalidate` cascades for the same reason. A permanently `FAILED`
  parent left its dependents `WAITING` until somebody happened to run
  `reconcile`. That is not a timing detail: a job waiting on a dead parent is
  indistinguishable from one waiting on a slow parent, so nothing alerts and
  nobody looks, and a process that dies before the next tick leaves a queue
  on disk describing work as pending when it is not.

Neither was reachable from any example a person had thought to write, and both
now have example-based regression tests and mutations of their own.

Five mutations survived the first run of the first matrix. Every one survived
for the same reason: the tests provoked corruptions that tripped *two* checks
at once, so deleting either left the other to fail the test. That is the
"passes for the wrong reason" failure — the suite proved that *something*
rejected the input, not that the *specific rule* did. The isolating tests at
the end of `tests/test_agent_substrate.py` each disable exactly one
invariant's worth of input, leaving every adjacent check satisfied.

Two of those five (the terminal-state guard, and the evidence-presence check)
turned out to be genuinely redundant with an adjacent check *under the current
edge table*, and cannot be killed by outcome alone. They are killed by
asserting **which rule** rejected the request, plus a structural test that
injects a hypothetical edge out of a terminal state and shows the guard still
holds. That is the property the guard actually buys: I2 stays true if the
table grows.

Three mutations survived the first run of the evidence matrix, and none of
those was redundant:

- re-putting bytes that are already stored **must not silently overwrite what
  is on disk**. With an intact store both branches write identical bytes, so
  the idempotency test could not see the difference. With a *tampered* store
  they differ completely: the guard reports the corruption, while overwriting
  erases the only evidence that anything was tampered with — during a call
  the caller believes is a no-op. Silent repair is worse than the corruption,
  because the corruption is detectable and a self-healing store is not.
- `list_digests` **must not yield a name that is not a digest**. A stray
  filename yielded from there would be passed straight back into `get`, where
  it raises — but the caller would already have reported it as evidence held.
- the pre-read size check and the streaming one both raise the same
  exception, so the outcome could not tell them apart. Their *messages*
  differ, and the streaming one says the file "grew while being read", which
  for a file that was always too large is false and sends an operator after a
  race that never happened.

Four survived the first run of the checkpoint matrix, all masked the same way
— an adjacent check fired on the same fixture. The isolating fixtures each
leave every other precondition satisfied: a rolled-back head witness on a log
whose bytes are all still present, an anchor naming a real record's real hash
at the real offsets and lying only about its position, and an anchor pointing
at a record whose *stored* hash it faithfully repeats while the record's
contents no longer produce it.

One further defect surfaced from the matrix rather than from a test: removing
the store's file-type check made the suite **hang** on a FIFO instead of
failing, so the mutation was "killed" by a forty-minute harness timeout that
said nothing about which check was lost. The FIFO tests now bound themselves
with `SIGALRM` and fail in five seconds, and the harness reports a
timeout-kill as a defect in the test rather than as a clean result.

The harness also earns its keep on refactors. Extracting the shared
per-record checks out of `verify()` moved five mutation anchors, and the run
reported **ANCHOR DRIFT — tested nothing** for each rather than quietly
scoring them. A mutation whose anchor no longer matches is not a passing
mutation; it is an absent one.

Beyond the matrices, `reconstruct.py` is a deliberately separate
implementation — different data structures, and it does not import
`AuthorityStore` — replayed and compared against the live projection, and
`tests/test_agent_substrate_properties.py` drives the whole machine under
Hypothesis with the invariants asserted on every reachable state.

## 6. What this layer does **not** mean

`authority_effect = NONE`.

**Agent execution cannot directly mutate authoritative scientific state,
evidence, or acceptance state except through the governed interfaces and
event-derived authority machinery.** No solver or scientific model imports
`agent_substrate/`; evidence is content-addressed and append-only; a scientific
result becomes authority only through an admission the store decides live
and re-decides on replay.

A record reaching `PROMOTED` here means a claim was proposed, independently
verified, and promoted under a recorded policy. It does **not** mean:

- a gate passed;
- anything was measured;
- hardware exists, or was validated;
- an external party certified anything.

The substrate governs the *provenance of assertions*. It has no opinion about
whether an assertion is physically true, and it never acquires one.

## 6a. Checkpoints cache a verification result, never trust

`EventLog.append` verified the whole chain before every append and
`AuthorityStore.load` verified it again, so N appends cost O(N²) hashing.
That is not an abstract concern: verification that grows without bound is
verification that someone eventually switches off, and the switch-off is
recorded nowhere. Measured at 400 records, the incremental path is 6.6× faster,
and the gap widens quadratically.

A checkpoint says: *at seq K the head hash was H, and a full verification
passed when this was written.* Using it means checking only K+1..N and taking
0..K on faith. Five rules keep that from becoming a second source of truth:

1. **Every use is recorded as weaker.** `EventLog.verify_from` returns a
   report with `prefix_verified=False` and `unverified_through=K`;
   `AuthorityStore.loaded_prefix_verified` says the same about a projection.
   Nothing in this layer can produce a report claiming a full verification it
   did not perform.
2. **The anchor is re-checked, never trusted.** The record at the anchor's
   byte offset must parse, sit at the claimed seq, carry the claimed hash, and
   re-hash to it. Byte offsets are a seek shortcut, not a trust input.
3. **Nothing here authenticates a checkpoint.** Its self-hash catches a
   truncated write or a bad disk. It catches nothing an adversary does —
   anyone who can rewrite the file can recompute the hash. A test asserts this
   *limit* rather than dressing the self-hash up as authentication. Against a
   hostile filesystem, use `EventLog.verify`, which needs no checkpoint and
   trusts nothing.

Tampering inside the checkpointed prefix is therefore invisible to the
incremental check — by construction — and found by the full one. Both halves
are asserted in one test so the limit cannot be read as a bug in one or a
guarantee in the other.

The projection snapshot is stored as **evidence**: canonical bytes in the
content-addressed store, pinned by digest from the checkpoint. The two cannot
drift, because a snapshot whose bytes changed no longer resolves to the digest
the checkpoint names.

4. **A snapshot names the reducer that made it (D-2026-71).** Same event log
   plus changed reducer semantics does not imply an old projection remains
   valid. The snapshot carries `projection_kind`, `reducer_id`,
   `reducer_version`, `reducer_digest` -- sha256 over the source closure of
   every class in the projection's MRO and every in-package module those
   import, lazily or not -- and `projection_schema_version`. It is inside the
   pinned bytes, so the `checkpoint.state` record covers it. A load that
   finds a different reducer, an older schema, or no digest on either side
   replays from genesis (or refuses, under `require_checkpoint`) and says why
   in `checkpoint_refusal`. The digest over-approximates -- a comment edit
   invalidates -- which is the only direction a proxy for semantics may err
   in. It cannot see a behaviour change arriving through a dependency outside
   the package; `REDUCER_VERSION` is the declaration for that.
5. **What the log says of a snapshot is held to the replay (AUD-378).** A load
   from a checkpoint takes the `checkpoint.state` record's word for what 0..K
   replay to, and whoever can append can write one: a snapshot that somebody
   wrote restored a record PROMOTED that the history leaves PROPOSED, and a
   full load of the same log had nothing to say. Such a record names the
   position directly before its own and the record there, and a full load and
   the second reader each compare the snapshot with the state they have there.
   What each decides for itself, a result's admission, is left out. A snapshot
   of another reducer is not restored, and not refused; of one that is not at
   hand nothing is said, and `anchors_asked` counts the others. Each costs a
   replay about what taking the snapshot did. The cheap load still takes the
   record as said: that is what `loaded_prefix_verified = False` means.

### The records folded are the records verified (D-2026-70)

`log.verify().raise_if_bad()` followed by `for ev in log.read()` verifies one
read of a shared file and folds another; a record appended between the two is
folded with its chain link unchecked. D-2026-41 closed it in
`governed_tasks.projection` and nowhere else. It stood in fifteen more
reducers, in `EventLog.advance` -- the O(new) path every live projection's
catch-up takes -- and in `AuthorityStore.load_from`, whose comment said the
tail it re-read was the tail "this load already reads and already verified".
Three helpers in `governed_tasks` read the log with no verification at all,
one of them choosing which tool spec checks a task.

Every one now takes `(report, events)` from ONE pass: `read_verified()` for
the whole chain, `read_verified_from(anchor)` for a tail, and
`checkpoint.read_verified_with()` for a checkpointed load. The events are the
verified PREFIX: a failed report no longer comes back holding the records it
refused. `read_from`, an unverified tail parse meant to be "paired with"
`verify_from`, is gone: a primitive whose correct use needs a second primitive
and a promise is the window with an API. `tests/test_agent_snapshot_coherence.py`
opens the window deliberately and compares every folded record, byte for
byte, with the snapshot the verification read.

## 6b. Authority is an object, and execution is bounded by the kernel

A boolean `may_write` answers the wrong question. The ones that matter are
*who*, *for which task*, *with which tool*, *over which paths*, and *until
when* — and a flag answers none of them. Worse, a flag is ambient: once a
component holds it, everything that component does inherits it. That is the
confused deputy in its purest form.

`capability.py` makes a grant a specific bounded object, checked against the
*request* rather than against the caller's identity. A grant for task T and
tool X gives nothing for task U or tool Y, so a component tricked into acting
on someone else's behalf fails closed instead of succeeding.

Three things it deliberately is **not**:

- **Not authentication.** `subject` is a name the issuer chose. What it gives
  you is that a grant issued *to* that name cannot be used *as* another.
- **Not a secret.** The digest is derived from public fields; anyone who can
  read a grant can recompute it. Unforgeability comes from the issuing record
  in the log — a grant that was never issued does not appear there. A test
  pins this as a limit so nobody later treats the digest as a bearer token.
- **Not expressed in wall time.** Expiry is in sequence numbers. A grant that
  expired "at 10:03" has a different answer depending on whose clock you ask;
  one that expires after seq 41 reads identically for every reader.

Scope matching is by path **component**. `stage10/probe2` is a string prefix of
`stage10/probe` and a different directory; a `startswith` check grants the
sibling. Writing this test found a second, sharper case: a scope of `"."` has
*empty* `.parts`, so it slips a traversal check and is the parent of every
relative path — the one scope value that looks narrow and is total.

`tools.py` is default-deny. An unregistered tool does not run — not "runs with
reduced privileges", not "runs and is logged". The registry is frozen after
construction, so what may run cannot depend on import order. Determinism and
side-effect class are *declared*, because whether a re-run difference means
tampering or just means the tool never promised reproducibility is not
something a verifier can work out afterwards.

`execution.py` runs tools in a subprocess, because an in-process call cannot be
bounded: it shares the caller's memory, descriptors, environment and lifetime.
CPU, address space, output size, process count, open descriptors and wall
clock are enforced by the kernel against a process the caller does not share,
`setsid` puts it in its own group so a timeout signals the whole group, and the
environment is **replaced** rather than inherited — inheritance is how a tool
acquires credentials nobody granted it.

The group is not the tree. A grandchild that calls `setsid()` itself leaves
the group, and outlived the timeout (D-2026-149). Where the host allows
unprivileged user namespaces, the tool therefore runs in its own PID
namespace under `_ns_init.py`, whose exit kills every process in it, and in
its own network namespace, where no address answers, not even the host's
loopback. Where the host does not allow them, the run says so in
`ExecutionResult.isolation` and the bounds are the group and the rlimits
alone. In its namespaces the tool opens only what a Landlock policy grants it
(D-2026-157), where the kernel has Landlock. Where it does not, or has one that
does not reach truncation (AUD-215), `research` runs the tool and the record
says so, and `high_assurance` refuses. What Landlock never covers is in
`DEPLOYMENT.md`.

"Nothing to connect to" was said here of the network namespace, and it is not
so of a socket that is a file. A confined tool connected to a process of the
host by one (AUD-252), read a key in the keyring it inherited (AUD-253), and
wrote a host process's shared memory (AUD-254). The last is a namespace's to
bound, and the tool has one of its own now. The others are in none, and
Landlock restricts neither, so a seccomp filter refuses the calls, under the
same two modes.

A tool writes its declared scope and nothing else, and the scope is what its
capability is asked about, what is locked while it runs and what is
inventoried before and after. A declared output was outside all of that
(AUD-255). Its place may come from an input, the tool was given the whole
directory the input named, and a run turned another run's verdict there with
nobody asked and nothing noticed. An output outside the scope is refused
before the run now. The inventory asked for a file's length, its time and its
inode, all of which a tool can give back. It asks for the ctime too, which
only the kernel sets (AUD-256).

Output is capped with `RLIMIT_FSIZE` on real files rather than by a counter on
a pipe. A counter caps what you *keep*; the kernel caps what is *produced*, and
the difference is the whole point when the producer is hostile.

Three outcomes are not success, and collapsing any of them into `COMPLETED`
would be the failure that matters most:

| | |
|---|---|
| `TIMED_OUT` | it may have finished one instruction before the deadline; nothing observed it finish |
| `CANCELLED` | it stopped when asked — retryable, where a rejection is not |
| `DENIED` | it never ran, and must never be reported as a failed run |

`COMPLETED` means the process exited 0. That is a statement about the process,
not about the result; whether the output is acceptable is a verification
question answered elsewhere, deliberately by someone else.

### A lease expires in sequence numbers, and a dead process stops the clock

`hostid.py` exists because of a deadlock that only appears after a crash.

Lease expiry is measured in **sequence numbers**, which is what makes the
queue reproducible: replay the log and every deadline falls in the same
place. The consequence is easy to miss. The thing that advances the sequence
is the log; the thing that writes the log is the supervisor; and the
supervisor is the thing that died. So a lease held by a dead process never
lapses, `expired_leases()` returns nothing, and the work is stranded
forever in `EXECUTING`.

Wall-clock expiry would fix that and break replay. The alternative is
**evidence**: ask the operating system whether the process holding the lease
still exists. A bare pid cannot answer, because pids are reused and a reused
pid is a different program wearing a dead one's name. Three facts together
can: the **boot id** (a reboot invalidates every pid at once), the **pid**,
and the process's **start time in clock ticks** (reuse gives a different
one).

They are facts of one process namespace. Two containers of a machine have one
boot id and each its own numbers, and a supervisor in one did not find the
other's number among its own processes, took that for its end, and gave a
task whose worker was running to a second one (AUD-303). The lease names the
**namespace** now, and a number is looked up only in its own. What can be
asked from any namespace of the machine is a lock: a supervisor holds one
**byte** of the log's lock file from its first lease until it ends, the lease
names the byte, and the kernel lets go of it however the supervisor ends. The
lock is the open file's and not the process's, because the log's writer opens
and closes that file at every append, which would end the other kind. A lease
written before names no namespace: it is reclaimed when it lapses, and not on
its holder's end.

`liveness()` returns `ALIVE`, `GONE` or `UNKNOWN`, and the third is
load-bearing. A record from another host, or a kernel that does not publish
`/proc`, is not evidence that the holder is dead. Treating "I cannot tell"
as "it is gone" is how two workers end up running one task — the exact
failure a lease exists to prevent — so only `GONE` authorises a reclaim.

Whose the work is, and until when, is the queue's to say (AUD-326). The
queue hands a job out under a lease with an end, and the task's own record
of that lease is written by the worker. It was taken as it came: under any
lease, with any end, or with nothing handed out, so a late report was in
time by a deadline of the worker's own. Where the task's submitter has queued
a job for the task's work, the task's lease is held to the one that the queue
has it out under, until the end that the queue gave it or extended it to, in
the ledger and in the second reader. A job that anybody else queued is not
the task's, and a task that no job was queued for is asked nothing here.

`GONE` is said of the supervisor, and its tool used to outlive it (AUD-219).
Every bound but the rlimits is the supervisor's to enforce, and the lock on a
tool's scope is released when its holder ends, so a killed supervisor's tool
wrote on beside the next worker's, in one directory. The kernel is now asked
to kill the child when the process that started it ends, however it ends, and
the child's namespaces go with it. The sweep that was meant to find such a
child had no caller and could have found none: a child's identity reaches the
log with its result, after it has ended.

`GovernedTasks.recover()` is the caller. It runs at the start of every
governed run, appends nothing when nothing is stranded, and moves a
recovered task to `QUEUED` rather than forward. It does **not** complete a
task from its own execution record, even when that record says the process
exited 0: the `COMPLETED` edge requires a live lease and the `WORKER` role,
and a recovery process finishing another party's work under a lease nobody
holds is the ownership bypass the lease exists to prevent. The execution
record survives as evidence of the attempt; what it does not do is authorise
a transition on behalf of an actor that is no longer there.

A task sitting in `COMPLETED` is left alone. It is not stuck — it is waiting
for an independent verifier, and inventing that verdict is the one thing
this system exists to refuse.

### A key is a namespace, so it needs an owner

`idempotency.py` exists because the obvious implementation of "don't run this
twice" has an authority hole in it. One dictionary from key to task means
whoever guesses the string reads the result — and a caller that resends a
request after a lost response is exactly the caller who cannot tell whether
the string is still secret.

The binding is scoped to `(owner, tool_id, key)`, and the owner comes from the
**event's actor**, never from the payload. Two submitters using the key
`nightly` therefore have two unrelated bindings; one submitter using it
against two tools has two unrelated bindings; and there is no lookup an actor
can perform that reaches another actor's task. The cross-actor case is not
"refused with a message" — a refusal saying *that key is taken* has already
told the caller something they had no right to learn — it does not collide at
all.

Request identity is a digest of the canonical serialization of the tool id
and the inputs. Not `repr`, not insertion order: two structurally identical
requests must hash the same in any process, or "the same request" means
nothing across a restart, which is the only time this subsystem does
anything.

What it provides is **duplicate suppression and durable request identity**.
It is not exactly-once execution against anything outside this system, and
nothing in it should be read that way. A tool declaring
`SideEffect.EXTERNAL` may have changed state nobody here owns; if the
supervisor died between that happening and the record of it happening, no
local bookkeeping recovers the fact. That case is reported as `UNCERTAIN`
with the tool's declared compensating action quoted, and the work is neither
re-run nor called successful.

A person's answer to that is consumed by an authorization that names the tool
to be undone, the tool that undoes it, and the contract of that one. The
record of what was then run repeats all three, is written by whom it was
authorized to, and ends as a run does (AUD-322). Whoever runs it is asked what
whoever runs a task is asked (AUD-342): it has not left, the directory does
not have it registered for something else, and under a role registry it is an
EXECUTOR of the tool that undoes. A grant to run the task's own tool is not
one to undo it.

## 6c. The production caller

Everything above was, until now, a mechanism with no consumer. A governance
layer that governs nothing is a library, and a library cannot be wrong in the
way a control plane can — none of these guarantees had ever met a workflow that
does real work and produces real artifacts.

`governed_tasks.py` puts one through the whole chain:

```
intent → task record → validation → capability grant → lease
       → bounded subprocess execution → output capture
       → content-addressed evidence → provenance binding
       → independent verification → authority → durable state
```

all of it appended to the hash-chained log, so "what was this task doing when
the machine died" is answered by **replay rather than by inference**.

The workflow is governed artifact generation: real (the Snakefile runs it, it
writes files somebody reads), safe (`authority_effect` is NONE, and it
writes only inside `verification/stage10`), and touching no scientific
authority.

What keeps it from being cosmetic:

- work runs as a bounded **subprocess**, not an in-process call — the execution
  record carries a real exit status, which a function call does not have;
- the capability is minted for *that* task and *that* tool and expires with the
  lease; the executor refuses without it;
- every produced file is hashed into the evidence store, and the completion
  cites those digests — not a summary, not a log line;
- verification is done by a **different actor** and re-derives the digests from
  the files on disk, so a completion citing bytes that are no longer there
  cannot be verified;
- a tool that promises the same bytes twice is run again beside its outputs, and
  each output is compared at the place where the contract puts it (AUD-325);
- replay **re-authorizes** every transition, so a forged log entry becomes a
  permanent record that it was attempted and never becomes state.

### The boundary this crosses, and the one it does not

The bridge imports `scientific.workspace`. That direction is
required — governing a workflow means calling it — and it is allowed only for
three named modules reaching one named thing, enforced by
`tests/test_agent_substrate_isolation.py`.

The other direction stays absolutely forbidden. Nothing in the scientific tree
imports `agent_substrate`, and no module here may reach a scientific model or
anything that computes — because that is the direction in which an
authority verdict could change a computed result.

The bridge writes **through** the workspace write guard rather than around it, so
a governed run is subject to exactly the same allowlist as an ungoverned one.
The substrate adds authority; it does not replace the guard already there.

### What a VERIFIED task means, and what it does not

It means a declared tool ran under a bounded environment, produced the bytes it
says it produced, and a second actor confirmed those bytes are still there.
That is a statement about **provenance and nothing else**. It is not a claim
that the result is scientifically correct, that anything was measured, or that
any acceptance decision moved. A scientific result's authority is the
admission in `result_rules.py`, and nothing on this path reaches it without
one.

### Three meanings of "verified", and a scientific result's admission

They are kept apart because each is easy to mistake for the next:

* **artifact integrity** -- the same declared bytes; a digest, established
  on every evidence read;
* **scientific verification** -- a VerificationResult: a bounded numerical
  check that passed, produced by a governed verification task;
* **authority** -- a record's state: evidence judged sufficient for a
  declared purpose by a reviewer who is none of the parties above.

A VERIFIED *task* is the first. A `scientific_result` record reaches
VERIFIED (the third) only through the second, under the admission policy of
`agent_substrate/result_rules.py`, and the policy is re-decided wherever authority
is read back: the live edge refuses what it cannot establish; replay and
snapshot restore re-decide under the policy the transition recorded, refuse
what the evidence refutes, and mark UNVERIFIABLE what they cannot read --
never silently VERIFIED; `reconstruct.py` decides it a third time in its own
code, and `compare()` names any disagreement. The policy admits a
simulation result on independent numerical agreement. It cannot establish
experimental validation, and a report claiming to is refused.

## 7. Status: what calls this, and what does not

Five Snakemake rules call `agent_substrate`, and what a governed run did
survives the process that did it. `governed_tasks` and `governed_index` take
artifact generation and a workspace index through the task lifecycle,
capability, bounded execution, evidence and independent verification.
`governed_model` takes a model run and its independent check through the same
line, and a reviewer's decision under the policy of `result_rules.py`.
`harness_demo` takes a recorded proposal the whole way, to a restart, a second
reading and a package, and `retrieval_index` builds the offline index of the
reviewed corpus.

No rule reaches `PROMOTED`. `governed_model` stops at VERIFIED, and what is
promoted is promoted in tests and in the histories the benchmarks generate. No
existing scientific claim, gate, document or canonical output has been
re-derived under this layer.

The machine-readable status is `docs/completion_matrix.json`, validated on
every test run by `tools/completion_matrix.py`. It is the authority for what is
done and what is not. A row it calls complete meets the software requirement to
the limit that can be defended here and lists the boundaries it stops at; no
row is a measurement, an experimental validation or a physical result.
