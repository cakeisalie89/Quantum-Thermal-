# Deployment contract

What a deployment of the Scientific AI Harness must provide, what it gets,
and how to check both. This document makes no claim that a production
deployment exists. Nothing here has been deployed beyond the hosted CI
runners. `docs/security/readiness_matrix.json` records the state of each
capability: IMPLEMENTED, HOSTED_TESTED, DEPLOYMENT_REQUIRED,
EXTERNALLY_BLOCKED or UNVERIFIED.

## 1. Modes

| Mode | Entry point | Authority it can produce | Isolation it assumes |
|---|---|---|---|
| Governed batch | `snakemake governed_model` (the production caller), `GovernedModelRuns` | records in the authority store, promotions bound to the owner's published policy (D-2026-148) | §5 |
| Demonstration | `tools/harness_demo.py run` | none beyond its own throwaway history | §5 |
| Container | `Dockerfile` (non-root user `harness`), `container_verify.sh` | the same as governed batch, inside the image | §5 and §6 |
| Release build | `tools/supply_chain.py build` on a clean commit | a candidate and nothing else: no signature, no admission | none |
| Release verification | `tools/offline_verify.py` (a portable kit of three files), `tools/supply_chain.py admit` | ADMITTED only against an external release policy | §4 |
| AI agent | `.github/workflows/claude.yml` | none: it proposes through pull requests, and others review, sign and release | owner actions O-1 to O-7 |

## 2. Dependencies

* Python 3.12 with `uv sync --frozen`, from `uv.lock`.
* Separately locked runtimes, each installed from its lock by hash:
  * `integrations/fenicsx/environment.lock` — the FEniCSx check;
  * `integrations/fmi/runtime.lock` — FMPy;
  * `integrations/supply_chain/sigstore.lock` — sigstore 4.1.0;
  * `integrations/ro_crate/validator.lock` — the community RO-Crate
    validator.
* `git`, to build a release candidate from a commit's objects.
* `util-linux` `unshare` with `--kill-child` (2.32 or later), for tool
  containment (§5).
* The release verifier needs only Python 3.11 or later (standard library)
  plus the sigstore runtime above. It needs no repository checkout
  (`docs/security/reproducibility_contract.json`, `verifier_requirements`).

## 3. Trust configuration

Each item says where it comes from and what happens without it.

* **CI validation policy.** `docs/supply_chain_ci_policy.json`, labelled
  CI_VALIDATION_ONLY. It verifies the CI signer and never authorizes a
  release.
* **Release policy.** A `harness-release-policy/1` document. It **does not
  exist**: creating it is owner action O-8. It must be provisioned outside
  the bundle and outside the checkout, and `admit` refuses either location.
  It pins the trusted root by digest, names a tag ref and a workflow other
  than `supply-chain.yml` or `claude.yml`, and expires. A field that the
  verifier does not read is refused. Without it, nothing is admitted.
* **Sigstore trusted root.** A ClientTrustConfig provisioned by the
  verifier's operator through TUF, rooted in the `root.json` shipped in the
  hash-pinned wheel. The hosted jobs do this with
  `ClientTrustConfig.production()`. The verifier refuses offline
  verification without one, and refuses one found inside the bundle.
* **Actor key registry.** Supplied from outside the log. For production it
  is **EXTERNALLY_BLOCKED**: `production_registry()` refuses rather than
  authenticate nothing. An `AUTHENTICATED_REQUIRED` history is unreadable
  without it.
* **Signature provider (VETTED).** Must be injected by the deployment; none
  is configured. EXTERNALLY_BLOCKED.
* **Policy authorities.** The history's `authority.policy_binding`
  declaration names them. The governed path names `owner`, and only that
  principal's published, unwithdrawn and unexpired policies promote.

## 4. Secrets

* A tool's environment is **replaced**, never inherited (`run_bounded`
  `env=`). A secret reaches a tool only through a `SecretStore` grant, and
  every access is a log record.
* `ANTHROPIC_API_KEY` exists for the agent workflow only. Until the default
  branch carries the author gate, the owner should withdraw it (owner
  action O-2).
* No signing key exists anywhere. Signing is keyless, using a job's OIDC
  identity, and only the CI signer's job holds `id-token: write` besides the
  agent's.

## 5. Tool containment and limits

`run_bounded` applies these in every mode:

| Bound | Default | Enforced by |
|---|---|---|
| wall clock | per tool contract (`timeout_s`) | the executor: SIGTERM to the group, then SIGKILL |
| CPU seconds | 120 | `RLIMIT_CPU` |
| address space | 2 GiB | `RLIMIT_AS` |
| output bytes | 8 MiB | `RLIMIT_FSIZE` |
| additional tasks | 512 over current use | `RLIMIT_NPROC` |
| open descriptors | 256 | `RLIMIT_NOFILE` (D-2026-149) |
| core dumps | none | `RLIMIT_CORE` |
| environment | replaced | `Popen(env=...)` |

**Kernel namespaces (D-2026-149).** Where the host allows unprivileged user
namespaces, the tool also runs in its own user, PID, network and IPC
namespaces, under `_ns_init.py`:

* every process it starts dies with it, including any that called
  `setsid()`;
* it can reach no network, not even the host's loopback;
* System V shared memory, semaphores and queues, and POSIX queues, are its
  own: it finds none of the host's.

Each run records what it got in `ExecutionResult.isolation`. **Check the
host** before relying on it:

    uv run python -c "from agent_substrate.execution import namespace_isolation; print(namespace_isolation()[1])"

If the answer is `{"namespaces": [], ...}`, the bounds are the process
group and the rlimits alone. Provide the missing isolation at the
deployment layer:

* a container with no network for tool workers;
* a PID limit;
* a cgroup that is killed as a unit.

Hosts known to refuse unprivileged namespaces:

* Ubuntu 24.04 with `kernel.apparmor_restrict_unprivileged_userns=1`. The
  CI jobs relax this on their throwaway runners; a production host should
  instead provide an AppArmor profile for `unshare`, or the container
  isolation above.
* Container runtimes whose seccomp profile denies `unshare(CLONE_NEWUSER)`.

**Filesystem confinement (D-2026-157).** Inside its namespaces, the tool
runs under a Landlock ruleset. The namespace's init applies the ruleset in
the forked child before the tool executes. The tool, and everything it
starts, can open only what the ruleset grants:

* **Read:** the interpreter's trees, the runtime files a dynamically linked
  program needs, its own `/proc/self`, and the Python packages under its
  working directory. Also anything the caller grants in
  `Limits.read_paths`.
* **List:** the working directory.
* **Write:** the tool's declared writable scope, `/dev/null`, and a temporary
  directory private to the run. The executor sets `TMPDIR` to that directory.
  A contract's outputs lie within its scope, so what a tool may write is what
  its capability was asked about.

Everything else is refused by the kernel when it is opened. That includes
the host's configuration, other users' files, other mounts, and a symbolic
link from inside the scope to outside it.

The init then tries to open a probe path that nothing grants, and to
truncate it to the length it has. If either succeeds, the confinement is not
in force, whatever the ruleset said.

Landlock leaves two kinds of change open. Truncating a file by its path is
restricted only since Linux 6.2 (Landlock ABI 3). A file's mode, owner,
times and extended attributes are restricted by no version: a tool can
change them on any file its user owns.

**Refused calls.** Three ways out are in no namespace, and Landlock
restricts none of them: a Unix socket that is a file, a socket of a family no
network namespace divides, and the kernel keyring that a child inherits from
the process that started it. After Landlock the init has the kernel refuse
the calls that use them, with a seccomp filter:

* a socket of any family but IPv4, IPv6 and netlink;
* a pair of Unix datagram sockets, each of which can send to any address;
* `add_key`, `request_key` and `keyctl`;
* `io_uring_setup`, since a ring makes sockets where no filter sees them.

It then tries a Unix socket, such a pair, the keyring and a ring, and each has
to be refused. A pair of connected stream sockets is allowed, which is what
`asyncio` and `subprocess` use. A tool that needs a listening Unix socket of
its own does not run confined: `multiprocessing.Manager` is one, and so is
the `forkserver` start method. The filter names what it refuses and allows the
rest, so it does not make the kernel's surface smaller.

`Limits.confine` chooses what happens when confinement cannot be put in
force: no namespaces, no Landlock, a kernel that does not restrict
truncation, no seccomp, a machine other than x86_64 and aarch64, or a probe
that succeeded.

* `research` (the default) runs the tool and records it as unconfined, with
  the reason. Where only truncation is open, the record says that beside the
  confinement it got.
* `high_assurance` does not run the tool.

Neither mode downgrades without saying so in
`ExecutionResult.isolation`, under `"filesystem"` and `"calls"`. A deployment that relies on
confinement constructs its runner as
`GovernedTasks(..., confine="high_assurance")`, and **checks the host**:

    uv run python tools/confinement_probe.py

Landlock grants and never subtracts. A supervisor store kept beneath a
tool's writable scope can be reached by the tool: an authority log inside
the workspace, for example. Keep the log and the evidence store outside
every tool's scope.

**Not provided by this code. These are DEPLOYMENT_REQUIRED:**

* GPU, disk-space and network-bandwidth quotas;
* memory accounting beyond `RLIMIT_AS`, by cgroup `memory.max`.

## 6. Container privileges

The image runs as the non-root user `harness`. `container-verify.yml`
asserts this and mounts no host virtualenv. It needs no capabilities.
Kernel containment of tools inside the container needs unprivileged user
namespaces available to that user (see §5). Do not grant `CAP_SYS_ADMIN`
to obtain them; use container-level isolation instead.

## 7. Monitoring

| Signal | Command or API | What a failure means |
|---|---|---|
| completion and evidence state | `uv run python tools/harness_status.py verify` | a requirement's hosted evidence predates its implementation |
| history consistency | `tools/generic_consistency.py`, `tools/independent_verify.py` (separate process) | the second reader refuses something in a ledger of the history, or disagrees with the live store or the task ledger |
| head witness | `EventLog.head()` against the external witness | the log was cut short, or its record at the witnessed position is another one, however long it is now |
| checkpoint audit | `AuthorityStore.recover` (reports `mode`, `healthy`, `prefix_verified`) | a checkpoint the log does not pin, or from another reducer |
| what the log vouches for | `tools/audit_log.py LOG replay --evidence DIR` | a snapshot that a record of the log vouches for, and that its records do not lead to (AUD-378); a recovery from that checkpoint holds a false state |
| undelivered escalations | `AgentDirectory.undelivered()` | a person was not told about a decision only they can make |
| containment achieved | `ExecutionResult.isolation` in each execution record | tools ran without kernel namespaces |
| workflow authority | `uv run python tools/workflow_contract.py --ref origin/main` | the deployed agent or a job holds more than its stated authority |

## 8. Recovery

* **Process restart.** `AuthorityStore.recover` loads from the newest usable
  checkpoint, or replays from genesis and says why. From a checkpoint it
  takes the log's record of the snapshot at its word and says so
  (`prefix_verified` is false); a replay of the whole log, given the
  evidence, holds that record to what it replays to (section 7). Stranded
  durable requests resume under their idempotency keys.
* **Interrupted writes.** Every authority-bearing write decides under the
  writer lock (`append_decided`). A crash leaves either the record or
  nothing, and never a record that a later load refuses (D-2026-147,
  D-2026-148). `tools/authority_inventory.py`, which CI runs, finds every
  durable write and holds each decision and each use to the lock unless an
  open finding names it; none does. The writes appended without the lock
  record facts and telemetry, which permit nothing. Finding T-2, which
  listed the writers that were outside the lock, is fixed.
* **Trust services down.**
  * With the TUF or Rekor endpoints unreachable, online verification fails
    closed.
  * Offline verification still works from the bundle's inclusion proof
    against a previously provisioned trust configuration.
  * With the key registry unavailable, an authenticated history cannot be
    read; it is not read as unauthenticated.
* **Revoking a policy.** The owner calls `PolicyStore.withdraw`. Promotions
  under the policy stop at the next write and on every replay. Earlier
  promotions stand.
* **Revoking a release.** Not implemented: there is no release yet, and no
  revocation channel. It is part of owner action O-8's trust root.

## 9. Deployment evidence

A DEPLOYMENT_REQUIRED row in `docs/security/readiness_matrix.json` counts
toward production readiness only when the deployment itself attests that the
row's check passed there (D-2026-155). A passing hosted CI job is not a
deployment. A JSON file in this repository is not evidence about one, and
`tools/deployment_evidence.py check` refuses any committed attestation or
deployment policy.

**The checks.** Each DEPLOYMENT_REQUIRED row names one in `deployment_check`.

| Check | Row | What the deployment observes |
|---|---|---|
| `namespace_isolation` | RUN-2 | A tool run under `run_bounded` records user, PID, network and IPC namespaces in `ExecutionResult.isolation`. A descendant that calls `setsid()` dies with the run, and a connection to the host's loopback is refused. |
| `filesystem_confinement` | RUN-3 | `uv run python tools/confinement_probe.py`, run on the deployment host with the deployment's interpreter, reports `PASS`. It runs a tool in `high_assurance` mode and observes five things: a sentinel outside the granted paths is refused, directly and through a symbolic link; the host's configuration is refused; a write outside the declared scope is refused; and a write inside it lands. The runner the deployment uses is constructed with `confine="high_assurance"`. |
| `resource_quotas` | RUN-4 | The deployment bounds a tool's memory, task count, disk and network bandwidth below the host's, through cgroups or the container runtime. |

**The attestation** (`harness-deployment-attestation/1`) is a JSON object
with these fields:

* `deployment_id`.
* `environment`, which must be `production`.
* `source_commit`, the full commit id the deployment runs.
* `observed_at` and `not_after`, as UTC timestamps.
* `controls`, mapping each row id to its `check`, its `result` (`PASS`)
  and the observation.

The deployment signs the attestation's exact bytes with Sigstore under its
own identity.

**The policy** (`harness-deployment-policy/1`, label
`DEPLOYMENT_TRUST_ROOT`) is provisioned by the owner, outside the
repository and away from the attestation. It names:

* the exact attester identity and OIDC issuer;
* the `deployment_ids` it covers;
* `max_validity_days`, at most 90;
* the trusted root by `trust_config_sha256`;
* `issued_by` and `not_after`.

It may not name this repository's CI or agent workflow as attester. **No
deployment policy exists. Creating one is the owner's action.**

**Validation.** Run:

    uv run python tools/readiness.py summary --attestation A \
        --bundle A.sigstore.json --policy P --trust-config T --commit SHA

A refusal is printed with its reason, and the rows stay unattested.

Validation refuses:

* a missing piece, and a field that is none of these, in the policy too: a
  condition that nothing reads would be one that nothing keeps;
* a test or staging environment;
* another deployment or another commit;
* an expired, not-yet-valid or over-long attestation;
* a check for a row that is not DEPLOYMENT_REQUIRED, or the wrong check for
  its row;
* any result other than PASS;
* a signature that does not verify against the policy's identity.

A signature checked by anything but Sigstore is marked and never counts.
