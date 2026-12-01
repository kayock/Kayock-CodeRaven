# Changelog

## 1.1.5 — remaining experimental-integrity repairs

Station qualification of 1.1.4 confirmed three remaining defects in the
existing production architecture. No new features or alternative
qualification implementations were introduced.

- Behavioral patch regression detection now compares **failing test
  identities**, not failure counts. A newly failing test cannot be
  concealed by an unrelated corrected failure.
- Specialized experiment provenance records model quantization (when the
  endpoint reports it), the actual review profile, and containment from
  the testing configuration and oracle executions. Missing required
  evidence refuses definitive qualification.
- Experimental configuration comparison uses the **union** of effective
  configuration keys. A field present in only one record is an
  unexplained difference and is refused.

## 1.1.4 — final experimental integrity repairs (CR-132…CR-138)

Stabilization release: no new features, agents, algorithms or
infrastructure. The authoritative qualification architecture from 1.1.3 is
preserved and hardened.

- CR-132: equivalence now compares the COMPLETE normalized effective
  experimental configuration — every supported switch (constrained_output,
  response_mode, merge_strategy, patch_mode, incremental_review,
  retrieval_context, graph_context, review_profile, verification_mode)
  with its production default substituted when absent, plus every
  additional provenance key both records carry. New configuration fields
  cannot silently bypass enforcement. The reproduced four-trial scenario
  now rejects the incompatible baseline trial and reports
  statistically_insufficient with improvement None — never a qualified
  0.70 baseline mean.
- CR-133: capability-specific activation contracts (ACTIVATION_CONTRACTS).
  The arms' OBSERVED execution summaries must establish the experimental
  difference — baseline arm recorded the capability ZERO times, modified
  arm actually executed it, strategies/modes differ where applicable.
  Evidence must be bound to the trial's execution; unrelated-job evidence
  is rejected. Zero-execution arms, identical behavior and
  config-only differences refuse the capability comparison; raw
  measurements stay as labelled diagnostics.
- CR-134: behavioral repair now requires an EXECUTED before/after
  behavioral oracle through the production sandbox (run_sandboxed), with
  honest outcome classification and the applied containment tier recorded
  per execution. Source-text disappearance, evidence removal, diffs, hash
  identity, application success or syntax validity NEVER establish
  repair. Cosmetic renames keep the oracle failing; deletions break
  collection; regressions are detected by failure-count comparison; cases
  without an oracle stay explicitly unresolved.
- CR-135: the evaluator-private patch engine (_apply_patch_text /
  str.replace) is REMOVED. The evaluation path exercises the PRODUCTION
  RepairEngine workflow: propose (structured validation + integrity hash)
  → authorized apply (integrity revalidation, disposable staging,
  git-apply with result checking) → syntax check → behavioral oracle.
  Ambiguous anchors are refused by the production snapshot validation;
  the original repository is never modified.
- CR-136: complete specialized measurement contracts — patch/incremental
  trials carry the immutable manifest identity, experiment type,
  completed-case identities, effective configuration, corpus content
  hash, repo/snapshot bindings, scorer version, execution tier from
  trusted records, activation binding, completion status and failure
  reasons. Execution tier is derived from agent-run records (genuine)
  or honestly "unknown" — never hardcoded.
- CR-137: honest execution-tier vocabulary (genuine / protocol_fixture /
  deterministic_only / mixed / not_applicable / unknown) with
  normalization of legacy labels; benchmark records derive the tier from
  execution records (AI track "genuine" only when agent inference records
  exist for the run's jobs). Unknown tiers never qualify or compare.
- CR-138: containment observations bind to THIS benchmark run's execution
  records only (execution_job_ids), with per-analyzer bindings
  (job/case/status/tier); the unbounded `ORDER BY id DESC LIMIT 200`
  query is gone. The deterministic track reports its actual in-process
  tier — never the registry resolution. Concurrent runs and resumed runs
  cannot see each other's evidence; requested containment without
  execution stays unknown.
- Fixed: fixture provider leak in the CR-135 integration tests (the
  session-scoped manager must be restored after each test — a leaked
  provider made later benchmark tests execute real AI jobs against the
  dead fixture endpoint).
- 1.1.3 test updates: three obsolete evaluator-private patch-engine tests
  removed with the engine; 1.1.3-era records updated to arm-honest
  activation evidence and the strict tier semantics; new
  tests/test_cr132_138.py covers every mandated regression.

## 1.1.3 — experimental integrity and final stabilization
- New: coderaven/benchmarks/qualification.py — the single authoritative
  experimental qualification system (manifest, policy, trial, group,
  experiment, outcome).
- New: coderaven/audit/sync.py — production-safe synchronous job
  execution; production no longer imports tests.conftest (CR-130).
- CR-124: every ablation trial qualified; rejected trials never enter
  aggregates; statistically_insufficient distinguished from negative
  results; activation evidence required.
- CR-125: within-group + between-group validation boundaries; identical
  arms cannot establish improvements; documented seed variation supported.
- CR-126: equivalence matrix and all consumers route through the single
  validator; API guard strips unqualified improvements.
- CR-127: observed containment from execution records (migration 35);
  requested/observed/refused/failed/nonapplicable separated; fixture never
  labelled kernel enforcement.
- CR-128: manifest-driven patch evaluation with disposable application,
  behavioral validation and regression assessment; original repos never
  modified; patch hash = identity only.
- CR-129: experiment-specific measurement contracts (detection / patch /
  incremental); undefined metrics stay undefined.
- CR-131: normalized retrieval switches; disabled switches can no longer
  be recorded as enabled; requested vs executed recorded separately.
- Fixed: 1.1.2 archive omitted corpus fixture sources (restored).
- Fixed: `coderaven/__init__.py` still declared `__version__ = "1.0.10"`
  while VERSION said 1.1.3 — caught by the package-readiness gate (health
  endpoint reported the stale version); now consistent.
- Fixed: test-isolation defect in single-run order (lifespan-entering
  tests left the global context closed; bare-TestClient API tests then
  served a stale connection) — the affected tests drive the real lifespan.
- Lint baseline: intentionally-defective corpus fixtures are exempt from
  lint mutation (content hashes are benchmark identity).
- Full regression, single uninterrupted run: 756 collected / 746 passed /
  10 skipped / 0 failed / 0 error.

## 1.1.2 — benchmark integrity and stabilization

## 1.0.10 — 2026-11-30 (qualification harness + Station operational)

Fixes CR-092…CR-093 from the tenth independent inspection plus operational
defects confirmed under genuine Bubblewrap 0.11.1 and authorized local
inference on Ubuntu Station. Cumulative CR-001…093 matrix in
REPAIR_REPORT_v110.md. No new features or architectural layers.

### Containment qualification (CR-092)
- Containment probe emits a single final `PROBE-JSON` only AFTER all
  applicable checks (including analyzer snapshot-write).
- Validates mandatory keys, actual exit status, and host-side snapshot
  immutability; cleans all temporary directories; execution-owned analyzer
  scratch is the writable bind under test.
- Mandated regression executes the ACTUAL generated probe scripts.

### Inference response validation (CR-093)
- Live inference requires exact `QUALIFICATION-OK` after trimming
  surrounding whitespace; preserves model and provider identity checks;
  incorrect responses FAIL (exit 1) while unreachable endpoints stay
  PENDING (exit 3). Positive and negative protocol-fixture regressions.

### Station operational repairs
- Real bwrap operational probe binds `/usr` (and friends); venv prefix
  RO-bound when under `/home`; per-UID `RLIMIT_NPROC` headroom; providers
  inherit `BaseProvider`; audit consent fields fail-closed; agent batch
  uses `to_messages`; trusted LAN honored; verifier uses job provider from
  `config_json`; Vulture exit 3 → completed; packaging excludes runtime
  artifacts; dashboard `#/new-audit` camelCase route fix.

### Genuine Station qualification
- Live inference + strong containment PASSED; deterministic contained
  benchmark executed (recall 0.40); pause/resume/cancel, large-file,
  clean-repo FP control, and browser functional QA exercised with real
  endpoints. Outstanding gates (GitHub writes, optional analyzers,
  small-model structured-output limits) disclosed honestly.

## 1.0.9 — 2026-11-30 (qualification harness correction)

Fixes CR-090…CR-091 from the ninth independent inspection plus the
benchmark-reporting clarification; cumulative CR-001…091 matrix in
REPAIR_REPORT_v109.md. Independent archive verification of 1.0.8 passed
(all 337 internal source checksum entries correct); the corrected
packaging workflow is preserved. No new features or architectural layers.

### Live inference qualification (CR-090)
- scripts/qualification/live_checks.py rewritten against VERIFIED
  production interfaces: explicitly supplied endpoint/provider/model (no
  hardcoded endpoint), genuine model discovery + model-existence
  verification via `verify_endpoint_model()`, the mandatory request
  identity (`expected_job_key`, CR-060) inside the job-scoped
  `inference_context`, a real completion through
  `chat(provider_name, messages, model, ...)`, response VALIDATION before
  any PASS, and honest reporting of model identity, response, latency and
  token usage (provider-reported or disclosed estimates) against the
  configured daily budget. Unavailable infrastructure → PENDING;
  application errors → FAIL. Context lengths and timeouts preserved; no
  credentials or paid APIs. MANDATED end-to-end protocol-fixture
  regression drives the script's actual completion path against a real
  local Ollama-protocol endpoint (no import/syntax-only check).

### Containment qualification (CR-091)
- The containment check now exercises the PRODUCTION sandboxes
  (`run_sandboxed`, `run_analyzer_command(containment="bwrap")`): host
  sentinel invisible, analyzer snapshot strictly read-only, execution-
  owned scratch writable, network restriction probed with a controlled
  LOCAL connection (no `ip` dependency), timeout process-group cleanup
  verified through production kill metadata, actual containment tier
  reported. FAIL CLOSED: missing binary or test stub → PENDING; weak
  containment or host execution never claims strong containment passed.
  Command construction and classification are fixture-tested; actual
  kernel enforcement stays PENDING until genuinely exercised.

### Benchmark reporting clarification
- The historical 0.4 deterministic recall is documented as a HISTORICAL
  measurement (pre-containment), not a validated measurement of 1.0.8 or
  1.0.9 under strong containment; the current contained benchmark is
  UNVERIFIED until executed successfully; unavailable analyzers are
  distinguished from executed-but-missed (corrected in the report
  generator so every regenerated benchmark report carries it).

## 1.0.8 — 2026-11-30 (final stabilization + live qualification preparation)

Fixes CR-085…CR-089 from the eighth independent inspection; cumulative
CR-001…089 matrix in REPAIR_REPORT_v108.md. No new features, agents,
evidence categories or architectural layers.

### Verified packaging (CR-085)
- The 1.0.7 release shipped a STALE SHA256SUMS.sources (23 checksum
  failures on clean extraction). The mandated ordered flow is now
  executable code (`scripts/package_release.py`): manifest after content
  finalization, manifest/runtime artifacts excluded, archive built, fresh
  extraction, ZERO `sha256sum -c` failures required, outer checksum
  computed only after verification — regression-tested against the
  stale-manifest failure mode and EXECUTED for this release.

### Analyzer containment (CR-086)
- Consent and containment are separate, both enforced: every external
  analyzer execution (audits, probes, benchmarks, trusted-harness) runs
  under the bwrap strong tier (snapshot READ-ONLY, tmpfs scratch, network
  denied unless the analyzer's external-network consent authorized it,
  scrubbed env) or the explicitly-authorized weak unshare tier;
  repository-code executors always demand strong isolation; no containment
  → FAIL CLOSED (honest refusal, no unrestricted fallback). The enforced
  tier is recorded on every analyzer result; native in-process inspection
  is unaffected.

### Snapshot immutability (CR-087)
- Analyzer reports go to execution-owned directories OUTSIDE the immutable
  snapshot (gitleaks' in-repo `.coderaven-gitleaks.json` write+delete is
  gone); the registry fingerprints the snapshot before/after every
  external-analyzer batch and invalidates any batch that modified it.

### Analyzer output contracts (CR-088)
- `completed` requires a contract-valid exit code AND valid structured
  output for all 11 external analyzers; malformed/missing/truncated
  output is `failed` with an accurate error — never a fake clean result;
  tool-reported scan errors surfaced; failed analyzers are inconclusive in
  evidence verification.

### Live qualification executability (CR-089)
- LIVE_QUALIFICATION.md now names only source-verified symbols and routes
  (regression-enforced): ProviderManager(config, db, events), AIProviderConfig,
  generate_corpus, /api/audits/{job_id}/pause, indexing.max_file_size;
  discovery actually requests a completion (native Ollama type or
  OpenAI-compatible /v1); the bwrap probe demonstrates confidentiality
  (HOME//etc tmpfs, network down); large-file uses a context-challenge file
  or documented temporary indexing-limit authorization; clean-repo testing
  uses a deliberately constructed fixture; ground truth never exposed to
  reviewing agents. Executable scripts: scripts/qualification/
  {local_checks.py (5/5 PASSED here), package_readiness.py (executed at
  packaging), live_checks.py (honestly PENDING)}.

## 1.0.7 — 2026-11-30 (seventh independent audit repair — stabilization)

Fixes CR-078…CR-084 and the local-inference authorization inconsistency,
plus re-audit defects; matrix in REPAIR_REPORT_v107.md. No new evidence
categories, agent roles or architectural layers — existing policy
centralized and enforced.

### Analyzer authorization (CR-078/079)
- ONE authoritative execution-policy boundary for every analyzer execution
  (audits, probes, benchmarks, trusted-harness evaluations, proof-time
  revalidation); fail-closed `evidence_safe` allowlist; harness runs under
  the audit job's recorded consent; unauthorized evidence is inconclusive.
- Claim binding: automatic defect proof restricted to analyzer-origin
  findings with exact rule token, canonical path (omitted paths rejected),
  intersecting range and optional version pin; broader AI claims keep
  supporting-evidence status.

### Reproduction plan integrity (CR-080/081)
- The complete effective isolation policy is frozen at approval
  (`isolation_json`, migration 28), enforced by the runner, revalidated
  before process creation and validated after execution; weakened runtime
  configurations can never downgrade an approved plan.
- Complete plan validation + atomic claiming in ONE transaction BEFORE any
  side effect; tampered/revoked/stale/mismatched plans refuse before
  process creation (sentinel-proven).

### Artifact security (CR-082/083)
- Root-identity binding (device+inode) + descriptor-relative traversal
  (openat, O_NOFOLLOW at every component) + bounded reads + fail-closed on
  unsupported platforms.
- Proof-time validation is unconditional: required artifacts derive from
  the authoritative manifest (both captures mandatory); record/manifest
  set equality enforced; complete plan hash revalidated at proof time.

### Evaluation semantics (CR-084)
- Every approved assertion is mandatory: `harness_established`/
  `behavior_observed` require full completion; unsupported/unavailable
  mandatory assertions keep the specification inconclusive.

### Inference authorization consistency
- ONE shared standalone authorization service for both verification
  endpoints; external consent applies only to genuinely external
  destinations; loopback and recorded trusted-LAN endpoints verify without
  historical external consent; changed destinations need fresh declared
  re-authorization.

### Also fixed (re-audit)
- Restored the manifest SHA comparison lost in the containment rewrite
  (caught by the new regressions before release).
- Preserved intended HTTP statuses through the rewritten verify paths.

## 1.0.6 — 2026-11-30 (sixth independent audit repair release)

Fixes CR-067…CR-077 plus five defects found in the integrated re-audit;
cumulative matrix in REPAIR_REPORT_v106.md; conservative classification
specification in docs/EVIDENCE_CLASSIFICATION.md.

### Conservative evidence classification (architectural correction)
- CR-067: observed execution facts vs proven claims — generic output/exit
  matches are supporting evidence (`behavior_observed` → human review);
  the trusted-harness `analyzer_rule` evaluator is the only automatic
  defect-proof path.
- CR-068: no automatic refutation — ordinary non-reproduction, missing
  markers and empty output are inconclusive; dismissal only via recorded
  human adjudication.
- CR-069: syntax-aware Python symbol resolution (AST); unsound resolution
  inconclusive; unrelated missing symbols never dismiss.

### Reproduction workflow integrity
- CR-070: immutable, hash-bound execution plans approved before execution;
  atomic claiming with replay/concurrency prevention; the API accepts no
  command — only the approved plan runs; network policy frozen.
- CR-071: evidence requires completed executions with observed exits;
  infrastructure failures never satisfy generic assertions.
- CR-073: intended HTTP outcomes preserved; internal details no longer
  leak; execution records preserved on failure.
- CR-074: deterministic-only re-verification by default; AI verification
  through the authorized standalone chain; authorization failures surfaced.
- CR-077: approval-time specification hashes; chronology enforced
  (spec → plan → execution start → completion); same-job substitution and
  revoked/modified specifications rejected.

### Patch lifecycle
- CR-075: complete before/after manifests — created/modified/deleted
  verified separately against the approved operations.
- CR-076: proposal-time validation hash binding text, targets, operations
  and snapshot; missing hashes and rejected/stale patches refused;
  authoritative state reloads under the application lock.

### Also fixed (integrated re-audit)
- Multi-section diff parsing (section splitting + hunk accounting).
- `Database.execute_rowcount` for atomic transition guards.
- Manifest sorting for 3+ file patches; approved plan resource limits now
  enforced by the runner.

## 1.0.5 — 2026-11-30 (fifth independent audit repair release)

Fixes CR-056…CR-066 plus four defects found in the integrated re-audit;
cumulative matrix in REPAIR_REPORT_v105.md; trust-boundary model in
docs/EVIDENCE_PROVENANCE.md.

### Evidence provenance (architectural correction)
- CR-056: trusted assertion evaluation — outcomes computed by application-
  controlled evaluators from runner records; caller-supplied outcomes
  structurally inexpressible; pre-approved hash-pinned specifications;
  contradiction and unsupported-evaluator handling.
- CR-057: execution provenance binding (job, snapshot, runner identity from
  authoritative records); legacy evidence unverified.
- CR-058: artifact integrity (runner-owned managed directory, sha256+size
  manifests, no symlinks, disclosure of every integrity problem).
- CR-059: complete production reproduction workflow via the API (approve →
  preview → authorize → execute → evaluate → record → re-evaluate).

### Inference authorization
- CR-060: mandatory request identity through Agent.complete and all
  production callers; missing bindings refused.
- CR-064: fresh standalone consent bound to the recorded audit identity;
  changed provider/model/destination refused without explicit
  re-authorization.

### Repair machinery
- CR-061: robust multi-section unified-diff parsing (all targets, git
  metadata, per-hunk accounting).
- CR-062: genuine per-hunk applicability at declared positions.
- CR-063: honest application results, transactional staging, integrity
  revalidation, scope verification, concurrency serialization (+ the
  previously missing patches lifecycle columns, migration 26).

### Execution records and coverage truth
- CR-065: authoritative execution status/diagnostics/provenance persisted;
  NULL exits preserved; conservative legacy backfill.
- CR-066: per-role evidence required; aggregate fallback removed; missing
  mandatory work matrices block qualification.

## 1.0.4 — 2026-11-30 (fourth independent audit repair release)

Fixes CR-044…CR-055 plus four defects found in the integrated re-audit;
cumulative matrix in REPAIR_REPORT_v104.md.

### Evidence integrity
- CR-044/045: one trusted execution-evidence validator (test_runs-bound,
  assertion-based, artifact-checked) governs confirmation AND refutation;
  phrase heuristics ("ok", matching strings) removed; ordinary
  non-reproduction is inconclusive, only verified absence refutes.
- CR-046: adjudication requires declared authority + substantive evidence
  for proven-claim statuses; anonymous fallback removed.
- CR-047: atomic, concurrency-safe adjudication transactions with rollback.

### Inference authorization
- CR-048: authorization binds manager instance, normalized destination,
  explicit proxy routing and repository snapshot; per-request job identity
  validated; endpoint/proxy mutation refused.
- CR-049: standalone verification/repair establish explicit scoped contexts,
  surface authorization refusals as 403, and preserve prior adjudication
  evidence (the 1.0.3 route also crashed on a double-call bug).

### Coverage and completion honesty
- CR-051: per-role inspection states (delivered-vs-acknowledged chunk
  spans); role completion never inferred from another reviewer's work.
- CR-052: verification progress separated from inspection coverage —
  verification can never raise inspection completeness.
- CR-053: work completes only on required acknowledgements; bounded retries
  and honest unresolved reporting.

### Repair lifecycle
- CR-050: consistent status vocabulary with modeled repair lifecycle;
  qualification accounts every status (verified repairs resolve only with
  evidence).
- CR-054/055: repair proposals reach real inference through the configured
  agent under their own authorization; agent-run records close honestly;
  invalid patches rejected before persistence.

## 1.0.3 — 2026-11-30 (third independent audit repair release)

Fixes CR-035…CR-043 (several incomplete repairs of earlier findings) plus
two defects found in the cumulative re-audit; cumulative matrix in
REPAIR_REPORT_v103.md.

### Verification integrity
- CR-035: AI-proposed reproduction procedures are no longer evidence —
  verification requires an executed, snapshot-bound reproduction record
  (command, environment, isolation, expected/actual, exit status,
  artifacts, authorization).
- CR-036: refutation evidence is independently validated; false_positive
  requires executed non-reproduction or recorded human adjudication — never
  confidence scores or AI agreement.
- CR-041: analyzer corroboration requires proven execution (analyzer_runs),
  matching rule semantics, same job/snapshot, and a non-invalidated finding.
- CR-042: centralized adjudication with transition policy, justification,
  adjudicator identity and an append-only audit trail; the API can no longer
  bypass release gates.

### Inference authorization
- CR-037: immutable job-scoped authorization (ContextVar) replaces the
  shared mutable dict — no cross-job contamination, revalidation before
  every retry, generation-counter invalidation on provider reconfiguration.
- CR-038: loopback destinations no longer bypass provider/model identity;
  URLs normalized; malformed URLs refuse.
- CR-043: `trust_env=False` on all provider clients — environmental proxies
  can never route source; explicit per-provider proxy documented.

### Ledger and qualification
- CR-040: exception-safe reconciliation (no leaked reservations on
  unexpected errors) + documented crash-recovery policy for abandoned
  reservations.
- CR-039: persisted role-by-file work-unit matrix validated as an
  independent qualification check; partial/failed specialist work cannot
  satisfy role completion.

### Re-audit fixes
- Verification-stage authorization context no longer leaks on exceptions.
- Test-suite stub-provider contamination eliminated (session hygiene).

## 1.0.2 — 2026-11-30 (second independent audit repair release)

Fixes CR-025…CR-034 plus three additional defects found re-examining the
1.0.1 repairs; cumulative matrix in REPAIR_REPORT_v102.md.

### Verification integrity (CR-025)
- Full evidence must ground in the EXACT cited range (the 80-char prefix
  check is gone); strict rejection of missing/malformed/reversed/out-of-
  bounds ranges; verified_defect requires INDEPENDENT proof (deterministic
  analyzer corroboration, a provided reproduction, or recorded human
  adjudication) — AI-supplied booleans are reasoning, never evidence;
  refutation evidence must ground in real source too.

### Sandbox (CR-026/027/028)
- bwrap network mode emits each namespace flag as its own argv element
  (the 1.0.1 repair had silently regressed; tests now exact-match argv).
- Process-group identity captured at spawn; cleanup effective even when the
  parent exits before its children; Windows honestly reports no tree kill.
- Deterministic bounded reader shutdown with capture_incomplete disclosure;
  RLIMIT_FSIZE/NOFILE cap disk exhaustion; bwrap capability probe (presence
  ≠ capability).

### Qualification (CR-029/030/031)
- Mandatory/optional runner policy: every framework detected in the snapshot
  must produce genuine passing evidence; unavailable/skipped mandatory
  runners fail; unknown/inconsistent outcomes rejected; optional runner
  gaps become documented limitations.
- Coverage gate is positive-validation only (fully_examined/
  verification_completed); scope derives from the immutable snapshot;
  exclusions need recorded authorization; empty scope cannot pass vacuously;
  required role coverage is checked separately.
- Findings gate is risk-aware across EVERY status: disputed and inconclusive
  critical/high findings block; accepted_risk resolves only with recorded
  authority (authorized_by + justification).

### Inference authorization and ledger (CR-032/033/034)
- ONE centralized fail-closed gate in manager.chat for all source-bearing
  inference, bound to audit/provider/model; loopback vs trusted-LAN vs
  external classification with robust URL parsing; redirects disabled on all
  provider HTTP clients; authorization cleared on provider reconfiguration.
- Atomic idempotent token-ledger reconciliation (BEGIN IMMEDIATE, safe
  across separate connections); usage kinds reported/estimated/unknown/
  failed; cancellations and transport failures accounted conservatively.
- Empty model inventories are never "verified"; consented unverified
  endpoints are announced as UNVERIFIED.

### Re-audit follow-ups
- Analyzer subprocesses: bounded capture, group kill, scratch HOME (was
  unbounded capture + real $HOME).
- GitHub write actions record UNCERTAIN outcomes when a connection fails
  mid-flight — never a clean failure that invites a double-post.

## 1.0.1 — 2026-11-30 (security and integrity repair release)

Fixes all 24 findings (CR-001…CR-024) from the independent source
inspection; full matrix in REPAIR_REPORT_v101.md.

### Security (Priority 0)
- CR-001: tiered fail-closed sandbox — bubblewrap strong isolation (RO system
  binds, tmpfs /etc,/run,/var,/tmp,/home, clearenv, PID/net namespaces),
  weak network-only unshare behind an explicit flag, fail-closed refusal when
  no adequate tier exists; network authorization no longer disables other
  isolation layers.
- CR-006: bounded streaming output capture; process groups killed on cap,
  timeout and cancellation (CR-008).
- CR-009: analyzer execution-risk policy — ESLint (repo-controlled JS
  config) and dependency scanners (external transmission) require explicit
  consent; honored by audits, probes and benchmarks.
- CR-010: GitHub write actions are atomically claimed, replay-proof,
  payload-hash protected.
- CR-014: Windows path validation (reserved names, ADS, invalid chars,
  trailing dot/space, drive-relative, case collisions) applied to ingestion
  and PR imports; CR-013: valid zip directory entries accepted.

### Audit and qualification integrity (Priority 1)
- CR-002: test evidence requires exit 0 + valid artifacts + nonzero executed
  counts; nine outcome classes; failed runners can no longer hide behind a
  passing secondary runner.
- CR-003: verified_defect requires grounded evidence (evidence-in-source,
  complete range validation, demonstrated execution path) — AI agreement
  alone is never proof; refutations need evidence too.
- CR-005: scope-driven coverage policy — missing coverage records fail;
  partial coverage fails full-scope qualification; verdict precedence fixed.
- CR-007: verifier test-discovery query corrected (was silently failing on a
  wrong column).
- CR-015/016/017: token estimation fixed; truncated excerpts can never claim
  full inspection; large files chunked end-to-end with overlapping context.
- CR-018: durable per-role work queues persisted per batch; resume without
  lost or duplicated work.
- CR-022: model-reported paths and finding locations validated against the
  snapshot; invalid findings quarantined for human review.
- CR-023: honest agent outcomes (completed/partial/failed/interrupted).

### Benchmark integrity (Priority 2)
- CR-004: strict one-to-one scorer (exact file identity, semantic identity,
  range match, duplicate accounting); 1.0.0 benchmark results invalidated.
- CR-019: full case accounting (intended/completed/failed/timed-out/skipped),
  verification accuracy measured against ground truth, AI-vs-analyzer split,
  holdout isolation enforced by construction (manifests excluded and scanned).
- CR-020: run-scoped benchmark identifiers; user data never deleted.

### Provider and integration reliability (Priority 3)
- CR-012: explicit unknown providers rejected (no silent fallback); model and
  endpoint identity verified before any source transmission; external
  (non-loopback) endpoints require explicit consent.
- CR-021: atomic token-budget reservations reconciled against the usage
  ledger (concurrency-safe).
- CR-011/024: complete PR pagination, base/head identity, transparent fetch
  failures — incomplete ingestions are refused.
- CR-008: genuine end-to-end cancellation via CancelToken across jobs,
  inference, analyzers, test runners and subprocess trees.

## 1.0.0 — 2026-11-30

Initial release.

### Core
- FastAPI backend with SQLite persistence (21 migrations) and WAL mode.
- Async job orchestration: persistent queue, staged checkpoints, pause /
  resume / cancel / retry, startup recovery of interrupted jobs, bounded
  concurrency with backpressure.
- SSE event bus with durable replay (Last-Event-ID) and keep-alives.
- Content-addressed caching keyed on content + tool version + model config.

### Repository intelligence
- Ingestion: local directories, ZIP archives, public/authorized git URLs
  with branch/tag/commit checkout.
- Indexing: language detection (40+ types), Python AST + Tree-sitter symbol
  extraction, import/dependency graphs, duplicate-code detection,
  architecture mapping, incremental snapshots with content manifests.
- Immutable audit snapshots materialized via hard links; findings always
  attributable to snapshot id + manifest hash.

### Auditing
- 10 audit modes; 16 agent roles with bounded, configurable inference
  concurrency (sequential single-model mode included).
- Context management: batch packing with token budgets, related-file
  expansion, dependency-manifest injection, standards injection; partial
  analysis is disclosed in agent output and coverage.
- Independent verification engine: deterministic pre-checks + AI challenge
  pass; nine finding statuses enforced; AI findings can never become
  verified without grounded evidence.
- Coverage tracking across AI / static / test dimensions with 8 states and
  a per-agent × file matrix.
- Release qualification with a published four-verdict decision table.
- Repair recommendations: validated AI patch proposals, .patch export,
  approval-gated application to an isolated working copy.

### Integrations
- 16 static analyzers with plugin registry, honest status reporting, and
  install guidance (Ruff, Bandit, Semgrep, ESLint, tsc, Pyright, Gitleaks,
  ShellCheck, Hadolint, OSV-Scanner, pip-audit, npm audit, Radon, Vulture,
  debug-statements, task-markers).
- Test runners: pytest, unittest, jest, vitest, playwright; sandboxed
  execution (offline by default, memory/CPU/wall limits, isolated copy).
- GitHub: public read/PR ingestion without auth; two-phase consent-gated
  write actions; SARIF-compatible payloads for check-runs.
- Reports: Markdown, HTML, PDF, JSON, CSV, SARIF 2.1.0; SHA256 recorded.

### Platform
- 19-section responsive dashboard (dark graphite/purple) with live SSE
  progress and genuine backend data only.
- Benchmarks: seeded-defect corpus (logic, security, cross-file, race,
  state-machine, regression, dependency, incorrect tests, clean controls,
  false-positive candidates, prompt injection, large-repo) with ground
  truth kept out of agent prompts; deterministic + AI tracks.
- Security hardening: path traversal / zip-bomb / symlink defenses, prompt
  injection framing, credential redaction in logs and reports, localhost
  binding by default, two-phase external actions.
- Test suite: 105 tests covering security boundaries, ingestion, analyzers,
  provider protocols, audit lifecycle, coverage, reports, API, sandbox,
  qualification, benchmarks, and GitHub consent gates.


# Changelog — 1.1.1 (2026-12-01)

## Production integration and correctness (CR-104…CR-115)
- CR-104 capability probing under job authorization; classified outcomes;
  config-aware cache. Integration: real-audit fixture tests.
- CR-105 compact schemas wired into production agents (response_mode), safe
  assembly, reliability recording; comprehensive mode preserved.
- CR-106 adaptive profiles/plans persisted per audit; same-provider
  classification routing pre-authorized; explicit agents preserved.
- CR-107 structured edit specs drive RepairEngine.propose; per-request and
  config fallback; strategy + validation hash persisted.
- CR-108 retrieval context + bounded investigation in reviewer workflow.
- CR-109 union aggregate recall everywhere; legacy double counting removed.
- CR-110 corpus sanitization + automated leakage checks (both corpora).
- CR-111 genuine ablation runner: both arms execute; honest statuses.
- CR-112 strict comparison equivalence with declared variables + reasons.
- CR-113 immutable benchmark run configuration + resume binding (migration 33).
- CR-114 fingerprint-based historical comparison stage + API.
- CR-115 checkpoints/progress docs updated from source.
- Dashboard: six new Intelligence views wired to production endpoints.
- Independent audit finding fixed: bipartite matcher used-left invariant
  (one claim can no longer satisfy two ground-truth defects).

Migrations 29-33. No security boundary weakened; no new external dependency.
