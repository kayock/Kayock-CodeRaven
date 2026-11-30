# Evidence Provenance and Trust Boundaries — Kayock CodeRaven 1.0.5

This document defines the trust boundaries enforced by CodeRaven's evidence
chain and names the code points where each boundary is enforced. The core
invariant (CR-056, "Mandatory architectural correction"):

> **An untrusted component can never create the trusted evidence that
> establishes its own correctness.**

## Trust domains

| Domain | Components | Why untrusted / trusted |
|---|---|---|
| **Untrusted — AI suggestions** | agent finding text, reproduction text, patch proposals, verifier verdicts, `assertion_results` offered by any caller | LLM output; no inherent ground truth |
| **Untrusted — repository contents** | source code, symbols, manifests | attacker-controllable input |
| **Untrusted — repository-produced output** | anything the executed command prints or writes | produced by untrusted code |
| **Trusted — authorized execution specifications** | `assertion_specs` rows (approved before execution, hash-pinned) | persisted by the application after validation; immutable after approval |
| **Trusted — runner metadata** | `test_runs` rows: status, exit code, sandbox provenance (`runner_id`), snapshot binding, duration | written ONLY by `TestRunner.persist` from the runner's own observations |
| **Trusted — independently evaluated assertion results** | outputs of `coderaven.agents.evidence` evaluators | computed by application-controlled, versioned evaluators from trusted records |
| **Trusted — immutable evidence artifacts** | runner-captured stdout/stderr under the managed run directory + `artifact_hashes_json` manifest | hash-recorded at execution time by the runner; re-verified at proof time |
| **Trusted — explicit human adjudication** | `adjudications` rows (declared authority + evidence), `risk_acceptance` records | atomic, authority- and evidence-gated (CR-046/047) |
| **Trusted — final qualification decisions** | `ReleaseQualification` checks | derived exclusively from trusted records above |

## Enforcement points

| Boundary | Enforced at |
|---|---|
| AI suggestions → findings | `agents/orchestrator.persist_finding` (quarantine/validation), `agents/verifier.apply_verdict` (independent proof requirement) |
| AI reproduction text | never evidence — only executed, runner-recorded runs qualify (`agents/verifier.record_reproduction_execution`) |
| Caller-supplied assertion outcomes | **rejected outright** — `record_reproduction_execution` accepts `(finding_id, spec_id, run_id, authorized_by)` only; outcomes are computed by `agents/evidence.evaluate_spec` (CR-056) |
| Assertion specifications | `agents/verifier.save_assertion_spec` → `agents/evidence.validate_assertion_spec`; only trusted evaluators; spec persisted BEFORE execution and hash-pinned (`spec_hash` verified at proof time) |
| Execution provenance | `test_runs.runner_id` / `job_id` / `snapshot_id` written by the runner; `record_reproduction_execution` and `_validate_execution_evidence_v3` cross-check ALL bindings against the database (CR-057) |
| Artifact authenticity | runner manifest `artifact_hashes_json` (sha256+size, managed run directory); `_artifact_hash` verifies ownership, regular-file, symlink and integrity at record AND proof time (CR-058) |
| Absent / refused executions | `evidence.EXECUTION_STATUSES_SUITABLE` — refused/skipped/cancelled/interrupted executions never produce evidence; NULL exits never mean success (CR-065) |
| Inference authorization | `ai/manager._authorize_inference` — immutable per-job record binding manager instance, provider, model, normalized destination, explicit proxy, snapshot; every request carries its job identity (CR-048/060) |
| Standalone transmission consent | `api/routes_findings.reverify_finding` — binds the ORIGINAL audit's provider/model/destination; changed configurations refused unless freshly re-authorized with declared authority (CR-064) |
| Patch proposals | `audit/repair._validate_diffs` (every diff section, declared-path agreement, operation semantics, genuine per-hunk applicability, CR-061/062) and `RepairEngine.apply` (integrity revalidation, per-result checking, scope verification, transactional staging, CR-063) |
| Coverage completion | `coverage/tracker` per-role delivered-vs-acknowledged spans; `qualification._role_done` consumes ONLY per-role evidence — aggregate signals never manufacture completion (CR-051/066) |
| Human adjudication | `audit/findings.adjudicate_finding` — atomic transaction, declared authority, substantive evidence for proven claims, append-only history (CR-046/047) |

## Data flow (reproduction evidence, end to end)

```
finding ──▶ (1) approve assertion_spec          [trusted, persisted, hash-pinned]
        ──▶ (2) preview execution plan          [no execution]
        ──▶ (3) explicit authorization          [declared authority recorded]
        ──▶ (4) TestRunner.run_command          [exact snapshot, sandbox tier]
        ──▶ (5) TestRunner.persist              [status/exit/sandbox/snapshot/manifest]
        ──▶ (6) evidence.evaluate_spec          [trusted evaluators, computed here]
        ──▶ (7) verifier.record_reproduction_execution
                [binding validation, artifact verification, classification]
        ──▶ (8) verifier.verify_finding         [re-evaluation with proof]
        ──▶ (9) ReleaseQualification            [status consumed by the gate]
```

At proof time (confirmation or refutation) the chain is re-validated
independently: bindings re-checked, artifacts re-hashed, specification
re-evaluated. Stored results are advisory; the trusted evaluator always
recomputes.

## 1.0.6 additions (CR-067 … CR-077)

- **Conservative classification** (docs/EVIDENCE_CLASSIFICATION.md): the
  evidence chain distinguishes observed execution facts from proven defect
  claims. Generic output/exit matches classify `behavior_observed` —
  supporting evidence requiring human adjudication; the trusted-harness
  `analyzer_rule` evaluator is the only automatic defect-proof path; no
  executed evidence ever refutes.
- **Approved execution plans** (CR-070): the exact command, environment,
  isolation policy, resource limits and network authorization are frozen in
  an approved, hash-bound plan (`reproduction_plans`) BEFORE execution;
  execution claims the plan atomically (replay/concurrency-safe) and
  consumes it exactly. Enforcement: `api/routes_findings.reproduction_plan`
  / `.execute`, `verifier.record_reproduction_execution`.
- **Chronology** (CR-077): specification approval → plan approval →
  execution start → completion must be ordered; every identity is
  persisted (`spec_hash` at approval, `plan_id`/`started_at` on the run
  row) and re-validated at proof time. Same-job/same-snapshot records
  without plan binding are rejected as substitutes.
- **Harness completion** (CR-071): only a completed execution with an
  observed exit is evidence-suitable; infrastructure failures, timeouts,
  signals and refusals are never suitable for generic assertions.
- **Artifact containment** (CR-072): artifacts are consumed through one
  safely opened descriptor (O_NOFOLLOW) after full-path symlink-component
  checks within the execution-owned artifact directory recorded in the
  runner manifest; every integrity problem is disclosed.
- **Patch integrity chronology** (CR-075/076): the validation hash binds
  the exact patch text, target manifest, operation types and snapshot at
  PROPOSAL time; application requires it, reloads authoritative state
  under the lock, refuses rejected/stale proposals, and verifies the
  result against complete before/after manifests (created/modified/deleted
  computed separately).


## 1.0.7 additions (CR-080…084)

- **Frozen isolation:** the complete effective execution policy (resolved
  tier, weak-tier authorization, network, environment, limits) is frozen in
  the approved plan (`isolation_json`, migration 28) and enforced by the
  runner; the actual tier is validated against the approved policy and
  refusals are recorded — never silently downgraded.
- **Pre-execution authorization:** plan integrity (specification hash,
  bindings, content hash, chronology) is validated and the plan atomically
  claimed in one transaction BEFORE any side effect; proof-time revalidation
  remains an additional check.
- **Artifact containment:** root identity (device+inode) recorded by the
  runner and verified at access; full descriptor-relative traversal
  (openat, O_NOFOLLOW at every component); bounded reads; platforms without
  descriptor-relative support fail closed. Honest limitation: a directory
  replaced between two openat calls remains a kernel-level race outside
  this layer.
- **Unconditional proof-time validation:** required artifacts derive from
  the authoritative manifest (both captures mandatory); the evidence
  record's artifact set must equal the manifest set; the complete plan hash
  is revalidated at proof time.


## 1.0.8 additions (CR-086/087)

- **Analyzer provenance under containment:** external analyzer execution
  runs under the bwrap strong tier (snapshot READ-ONLY) or the authorized
  weak tier; the enforced tier is recorded in the analyzer result and in
  trusted-harness identity (`analyzer_identity.containment`), alongside the
  snapshot fingerprint validity (`snapshot_fingerprint_valid`).
- **Snapshot integrity:** the registry fingerprints the snapshot before and
  after every external-analyzer batch; a batch that modified the immutable
  snapshot is invalidated wholesale.
