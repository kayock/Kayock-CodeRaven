# Security Documentation

CodeRaven treats repository contents, comments, documentation, analyzer
output, and model responses as **untrusted data**. This document is the
authoritative description of every security boundary, the safeguards that
enforce it, and the findings that were reviewed and accepted.

## 1. Network exposure

- The server binds to **127.0.0.1** by default. The dashboard and API have
  **no authentication** — they must not be exposed beyond localhost.
- If remote access is genuinely required, front the application with an
  authenticating reverse proxy (TLS + SSO), keep the FastAPI process bound
  to localhost, and restrict access at the firewall. There is no built-in
  multi-user or authz model by design.

## 2. Repository ingestion

| Threat | Safeguard |
|---|---|
| Path traversal in archive entries | `safe_relative_path` rejects absolute paths, `..`, drive letters, NUL bytes; extraction re-checks containment per entry |
| Symlink escape | symlinked directories that resolve outside the root are skipped; escaping file symlinks rejected at import and during indexing |
| Archive bombs | entry count (150k) and total uncompressed size (1.5 GB) ceilings; per-entry 512 MB cap |
| Malicious git servers | `https`/`ssh` only (`file://`, `http://` rejected); shell metacharacters in URLs rejected; argument-list git invocation (never a shell); hooks disabled (`core.hooksPath=/dev/null`); system/user git config ignored; credential prompts disabled (`GIT_TERMINAL_PROMPT=0`) — CodeRaven never handles credentials itself |
| Repository-supplied prompt injection | file content is framed as untrusted data with neutralized delimiters (`<|` → `<\u200b|`); agent system prompts forbid following in-file instructions and require reporting injection attempts; a benchmark case validates the pipeline handles such content |

## 3. Static analyzer and test execution

- All external tools run through **argument-list subprocess** (no
  `shell=True` anywhere in the codebase), with scrubbed environments
  (proxy/API-key variables removed), `NO_COLOR=1`, and bounded timeouts.
- Repository **tests** execute only with explicit per-audit authorization,
  on an **isolated copy** of the snapshot, with:
  - network disabled via `unshare -n` (Linux). On platforms without
    namespace support the sandbox **refuses to run** unless the operator
    explicitly sets `testing.sandbox: host` — a documented, conscious risk
    decision.
  - memory limit (default 2 GB), CPU seconds (default 600), wall-clock
    timeout, output-size cap.
- Optional Docker container isolation is the intended extension point for
  stronger isolation; the sandbox module resolves `auto → unshare → refuse`
  fail-closed.

## 4. SQL and injection

- Every user value is bound via `?` parameters. The only interpolated
  fragments are internal constants (table/column names from fixed
  dictionaries, ORDER BY from a fixed set).
- Bandit's dedicated SQL-injection scanner (B608) reports **zero findings**.
  Ruff's S608 rule is globally suppressed after line-by-line review because
  ruff 0.17 cannot suppress S608 on multi-line f-strings — the
  justification lives in `ruff.toml` and docs/SELF_AUDIT.md.
- Frontend: every dynamic value is rendered through an HTML-escaping
  helper (`esc()`); reports escape finding content (regression-tested);
  the dashboard contains no `innerHTML` with unescaped data.

## 5. External actions (GitHub)

- Reads work unauthenticated on public repositories.
- Writes are **two-phase**: `preview-action` persists the exact payload
  (nothing is sent); `execute` requires `authorized=true` **and** a token
  present in the configured environment variable. Unauthorized execution
  stores `declined` and sends nothing.
- Tokens are never written to the database, logs, or reports. CodeRaven
  never creates tokens, changes repository permissions, or pushes commits.

## 6. Credentials and logging

- A redacting log filter strips `Authorization` headers, `api_key`/`token`/
  `secret`/`password` assignments, and known token shapes (`ghp_`, `sk-`,
  `xox*`) from every record, on stream and file handlers.
- API keys are read only from environment variables named in the config
  (`api_key_env`). Sample config contains no credentials.
- Exported reports pass through the same redactor for text fields.

## 7. Review-accepted static-analysis findings (transparency)

| Finding | Count | Rationale for acceptance |
|---|---|---|
| B404/B603/B607 (subprocess import/call/partial-path) | 18 | Inherent to a code-auditing tool: analyzers and tests are external processes. All calls use argument lists, scrubbed env, timeouts; no shell interpolation. |
| B110 (try/except-pass) | 3 | Logging redaction must never break logging; agent teardown and benchmark cleanup are best-effort by design. |
| B405/B314 (xml.etree) | 1 | Parses JUnit XML produced by our own sandboxed runner; modern expat blocks entity expansion; parse errors handled. |
| S608 (ruff) | 10 sites | Internal identifiers only; values parameterized; bandit B608 zero. Suppressed at project level with justification (ruff multi-line nosec limitation). |

These are recorded in `ruff.toml`, in inline comments at each site, and in
docs/SELF_AUDIT.md §4.

## 8. Data locality

Source code stays local by default. Repository content leaves the machine
**only** when you configure an inference endpoint and run AI-enabled
audits — the config sample and docs flag this explicitly. Content-addressed
caches, snapshots, reports and the database all live under the project's
`data/` directory; uninstall scripts can remove them.

## 9. Denial-of-service hardening

File-count and size ceilings during indexing; prompt size caps; bounded
SSE queues with DB replay; job/agent semaphores; per-request timeouts;
token budgets per provider per 24 h; bounded retries with exponential
backoff; cancellation propagation into streaming inference.


## §9 Additions in 1.0.2

- **Centralized inference authorization (CR-032):** every source-bearing
  inference call passes one fail-closed gate in the provider manager, bound
  to the audit/provider/model. Destinations are classified with real URL
  parsing: loopback (no consent), RFC1918 LAN (requires explicit
  `trusted_lan_endpoints`), external (requires `allow_external_inference`).
  HTTP redirects are disabled on provider clients so source can never be
  silently redirected to another host. Authorization is cleared after every
  audit stage and on provider reconfiguration.
- **Analyzer subprocess hygiene:** analyzer CLIs run with a scrubbed
  environment, a throwaway scratch HOME/TMPDIR, bounded streaming output
  capture, and whole-process-group termination on timeout.
- **Sandbox limits:** per-file write cap (RLIMIT_FSIZE 512 MB) and file-
  descriptor cap (RLIMIT_NOFILE 1024) in addition to memory/CPU/NPROC.
- **Uncertain external writes:** GitHub actions whose connection fails
  mid-flight are recorded `uncertain` — the write MAY have been applied;
  verify before retrying. Clean rejections are recorded
  `definitely_not_applied`.
- **Verification evidence standard (CR-025):** verified_defect requires
  full evidence grounded in the exact cited range plus independent proof
  (deterministic analyzer corroboration, a provided reproduction, or
  recorded human adjudication with authorized_by + justification).
- **Budget enforcement limitation (CR-033):** exact enforcement is
  impossible when a provider does not report usage metadata; estimates
  (~4 chars/token) are recorded with kind='estimated'/'unknown'/'failed'
  and may under/over-count. Reservations are atomic and idempotent under
  BEGIN IMMEDIATE, safe across processes.


## §10 Additions in 1.0.3

- **Job-scoped inference authorization (CR-037):** authorization is an
  immutable record carried in a ContextVar per audit stage — concurrent jobs
  can never overwrite or clear each other's authorization, inference is
  revalidated before every retry (after each concurrency slot), and any
  provider reconfiguration invalidates all existing contexts via a
  generation counter.
- **Loopback does not bypass identity (CR-038):** provider/model bindings
  are enforced for every destination class before destination policy;
  endpoint URLs are normalized (scheme, host, port, path) and malformed
  URLs refuse.
- **Executed-reproduction evidence (CR-035):** only an actual recorded
  execution — command, environment, isolation tier, expected vs actual
  behavior, exit status, artifacts, authorized_by, bound to the exact
  snapshot and finding — counts as independent proof. AI-generated
  reproduction TEXT is a proposal, never evidence.
- **Validated refutation (CR-036):** the verifier's refutation evidence must
  itself ground in the snapshot; false_positive requires an executed
  non-reproduction or recorded human adjudication — never confidence or AI
  agreement.
- **Analyzer provenance (CR-041):** corroboration requires a recorded
  successful run of the identified analyzer for the SAME job (`analyzer_runs`
  table), matching rule semantics, and a non-invalidated finding; static
  analyzer output proves only what its rule checks.
- **Centralized adjudication (CR-042):** all finding-status transitions go
  through one policy function with transition validation, required
  justification and adjudicator identity, an append-only `adjudications`
  audit trail, and accepted_risk persisted in the format the qualification
  gate consumes. The API remains local-only; no external authentication is
  introduced.
- **Proxy isolation (CR-043):** provider HTTP clients use `trust_env=False`;
  environmental HTTP(S)_PROXY/ALL_PROXY can never route or authenticate
  source-bearing inference. An explicit per-provider `proxy` field is the
  only way to route inference through a proxy, and it is honored verbatim.


## §11 Additions in 1.0.4

- **Trusted execution evidence (CR-044/045):** reproduction records must be
  generated from a durable `test_runs` row produced by the sandbox runner —
  runner identity, command, exit status and isolation are cross-checked
  against the runner's own record; defect-specific assertions are required;
  only a MATCHED defect-behavior assertion (or a verified absence assertion
  for refutation) counts. A nonzero exit alone, a correct-behavior run or a
  bare "ok" result never proves or refutes anything.
- **Adjudication authority and evidence (CR-046):** gate-relevant decisions
  require explicitly declared authority (recorded verbatim; self-declared
  local authority is clearly distinguishable from authenticated identity)
  and substantive supporting evidence for proven-claim statuses; no
  anonymous fallback exists. Accepted risk requires authority + justified
  responsibility, not proof.
- **Atomic adjudication (CR-047):** status update and append-only audit
  trail commit or roll back together inside one `BEGIN IMMEDIATE`
  transaction; concurrent transitions re-validate against committed state.
- **Full authorization binding (CR-048):** every inference request validates
  its carried job identity, snapshot binding, normalized destination and
  explicit proxy routing against the immutable per-job authorization;
  foreign-manager contexts and endpoint/proxy mutations are refused.
- **Honest standalone workflows (CR-049):** standalone verification and
  repair establish explicit, snapshot-bound authorization contexts, inherit
  transmission consent only from the original audit's recorded
  configuration, surface authorization refusals as 403, and never erase
  prior adjudication evidence.
- **Consistent status vocabulary (CR-050):** repair lifecycle
  (verified_repair / unverified_repair) modeled everywhere; qualification
  resolves verified repairs only with recorded evidence.
- **Per-role inspection truth (CR-051/052):** coverage records per-role
  delivered-vs-acknowledged chunk spans; role completion is never inferred
  from another reviewer's work; verification progress is a separate column
  that can never inflate inspection completeness.
- **Honest work completion (CR-053):** parse success no longer completes
  work — required acknowledgements do; unresolved work is retried within
  bounds and reported.
- **Validated patch proposals (CR-054/055):** proposal inference reaches the
  real agent chain under its own authorization; agent-run records close
  honestly; invalid patches (traversal, path disagreement, empty/malformed
  diffs, non-applicable hunks) are rejected before persistence.


## §12 Additions in 1.0.5

- **Trusted assertion evaluation (CR-056):** assertion outcomes are computed
  by application-controlled, versioned evaluators from the runner's own
  records; the recorder no longer accepts caller-supplied results.
  Specifications are approved and persisted BEFORE execution and hash-pinned
  — mutation invalidates evidence. Unsupported evaluators force
  inconclusive; absence requires deterministic contradiction or complete-
  capture behavioral evidence; contradictory confirmation+refutation is
  invalid. See docs/EVIDENCE_PROVENANCE.md for the full trust-boundary model
  and enforcement points.
- **Execution provenance binding (CR-057):** reproduction evidence requires
  an execution record bound to the finding's audit job and exact snapshot,
  with runner identity taken from the persisted record. Cross-audit,
  cross-repository, cross-snapshot and cross-finding reuse is rejected;
  pre-1.0.5 records remain unverified.
- **Artifact integrity (CR-058):** evidence artifacts must be the runner's
  own captured outputs in the managed run directory, hash-recorded at
  execution time and re-verified at proof time (ownership, regular file,
  no symlinks, sha256+size). Every integrity problem is disclosed.
- **Production reproduction workflow (CR-059):** approve specification →
  preview plan → explicit declared authority → sandboxed execution against
  the exact snapshot → authoritative persistence → independent evaluation →
  authenticated evidence recording → finding re-evaluation → qualification.
  AI-proposed commands never execute without authorization and isolation.
- **Mandatory request identity (CR-060):** every source-bearing inference
  request carries its job (and snapshot where scoped) identity; missing or
  mismatched bindings are refused — including from Agent.complete across all
  production callers, revalidated on retries.
- **Comprehensive diff validation (CR-061/062):** every file section, every
  old/new path, rename/copy metadata, operation semantics, duplicate
  targets, malformed hunks; genuine per-hunk applicability at declared
  positions replaces substring presence checks.
- **Honest patch application (CR-063):** every actual application result is
  checked (dry-run success + actual failure records FAILED, never applied);
  integrity revalidation via patch_hash; transactional staging with atomic
  promotion; scope verification by content comparison; per-patch
  concurrency serialization; bounded subprocess output.
- **Fresh standalone consent (CR-064):** the audit's exact inference
  identity (provider/model/destination) is recorded durably; standalone
  verification binds it and refuses changed configurations unless freshly
  re-authorized with declared authority.
- **Authoritative execution records (CR-065):** status, diagnostics,
  truncation flags, snapshot and runner identity persisted; NULL exits stay
  NULL; legacy rows marked `legacy_unverified` (never invented).
- **No aggregate coverage fallback (CR-066):** role completion requires
  independently recorded per-role evidence; missing evidence blocks;
  planned roles without a persisted work matrix block qualification.


## §13 Additions in 1.0.6

- **Conservative evidence classification (CR-067/068/069):** generic output
  and exit-code observations are observed facts only — they can never
  verify a defect or dismiss one. The trusted-harness `analyzer_rule`
  evaluator (independently maintained, application-controlled rules
  re-established against the exact snapshot) is the only automatic
  defect-proof path; refutation requires explicit human adjudication.
  Syntax-aware Python symbol resolution replaces substring absence, and
  unsound resolution is inconclusive. See docs/EVIDENCE_CLASSIFICATION.md.
- **Approved execution plans (CR-070):** reproduction execution consumes a
  hash-bound plan approved before execution (exact command, environment,
  isolation policy, resource limits, network authorization). Command
  substitution, network-policy changes, replay and concurrent claiming are
  rejected by the atomic claim guard and the plan-hash revalidation.
- **Harness completion requirement (CR-071):** evidence requires a
  completed execution with an observed exit; infrastructure failures are
  never suitable for generic assertions.
- **Artifact containment (CR-072):** single-descriptor artifact access
  (O_NOFOLLOW) with full-path symlink-component rejection inside the
  execution-owned artifact directory; check-then-read races eliminated.
- **Accurate HTTP outcomes (CR-073):** intended 4xx statuses preserved;
  internal error details no longer leak through broad handlers.
- **Authorized reproduction re-verification (CR-074):** deterministic-only
  by default; AI re-verification runs through the standalone authorization
  chain with the recorded audit identity — authorization failures surface
  clearly instead of being suppressed.
- **Patch scope manifests (CR-075):** created/modified/deleted paths
  computed from complete before/after manifests; undeclared deletions and
  failed deletions rejected/reported.
- **Proposal-time patch integrity (CR-076):** the validation hash binds
  text, target manifest, operation types and snapshot at proposal
  validation; missing hashes, rejected patches and post-validation
  mutations are refused; authoritative state reloads under the lock.
- **Approval chronology (CR-077):** specification, plan and execution
  identities are persisted with hashes and timestamps; retroactively
  approved assertions, revoked approvals, modified specifications and
  same-job evidence substitution are rejected.


## §14 Additions in 1.0.7 (stabilization)

- **Analyzer execution policy (CR-078):** one authoritative boundary
  (`registry.authorize_analyzer`/`authorized_run`) gates EVERY analyzer
  execution; trusted-harness evaluations additionally require the fail-closed
  `evidence_safe` allowlist and the audit job's recorded consent. Risky
  analyzers (repo-code execution / external transmission) are never executed
  because an assertion references them; unauthorized evidence is inconclusive.
- **Claim binding (CR-079):** automatic defect proof requires exact analyzer
  identity, stable rule token, canonical path (omitted paths rejected),
  intersecting range and analyzer-origin claims; broader AI claims keep
  supporting-evidence status. Title-prefix matching is not accepted.
- **Frozen isolation (CR-080):** the effective tier is frozen at approval,
  enforced by the runner, revalidated before process creation and validated
  after execution; weakened runtime configurations cannot downgrade an
  approved plan; refusals are recorded without fabricating success.
- **Pre-execution plan integrity (CR-081):** complete validation (spec
  hash, bindings, plan content hash incl. the frozen policy, chronology) and
  atomic claiming happen in ONE transaction before execution; tampered,
  revoked, stale or mismatched plans are refused before process creation.
- **Race-resistant artifact access (CR-082):** root-identity binding plus
  descriptor-relative traversal (openat, O_NOFOLLOW at every component),
  bounded reads and fail-closed behavior on unsupported platforms.
- **Unconditional artifact validation (CR-083):** required artifacts derive
  from the authoritative manifest; omitted references cannot bypass
  validation; plan hashes are revalidated at proof time.
- **Mandatory assertion completion (CR-084):** a successful analyzer
  assertion can never declare a specification evaluated while other
  mandatory assertions are unsupported, unavailable, failed or contradictory.
- **Inference authorization consistency:** ONE shared standalone
  authorization service for both verification endpoints; external-
  transmission consent applies only to genuinely external destinations;
  loopback and recorded trusted-LAN endpoints verify without historical
  external consent; changed destinations require fresh declared
  re-authorization; centralized per-request enforcement is unchanged.


## §15 Additions in 1.0.8 (final stabilization)

- **Analyzer containment (CR-086):** consent and containment are separate,
  independently enforced requirements. Every EXTERNAL analyzer execution
  (audits, probes, benchmarks, trusted-harness evaluations) runs under the
  bwrap strong tier (snapshot bound READ-ONLY, tmpfs scratch, network
  denied unless the analyzer's external-network consent authorized it,
  scrubbed environment) or — only with explicit weak-tier authorization —
  the unshare network-only tier; repository-code-executing tools always
  demand strong isolation. With no containment tier available, external
  analyzers FAIL CLOSED (honest `unavailable`); there is no unrestricted
  execution fallback. The enforced tier is recorded on every analyzer
  result. Native in-process source inspection is unaffected by design.
- **Snapshot immutability (CR-087):** analyzer reports are written to
  execution-owned temporary directories OUTSIDE the immutable snapshot
  (unique paths, cleanup in finally); the registry fingerprints the
  snapshot content before and after every external-analyzer batch — any
  write into the snapshot invalidates the ENTIRE batch (fail closed).
- **Analyzer output contracts (CR-088):** `completed` requires BOTH a
  contract-valid exit code AND valid structured output per the tool's
  documented schema; malformed, missing, truncated or incomplete output is
  a FAILED run with an accurate `error` field — never a clean result;
  tool-reported scan errors are surfaced; failed analyzers are inconclusive
  in evidence verification, never confirmations.
- **Verified packaging (CR-085):** the release flow builds the source
  checksum manifest only after content is final, excludes the manifest and
  runtime artifacts, builds the archive, extracts into a fresh directory,
  requires ZERO `sha256sum -c` failures, and computes the outer checksum
  only after verification — regression-tested against the stale-manifest
  failure mode.
- **Executable live qualification (CR-089):** LIVE_QUALIFICATION.md names
  only source-verified symbols and routes (regression-enforced) and ships
  executable qualification scripts (local checks PASSED in the packaging
  environment; live inference/containment honestly PENDING).
