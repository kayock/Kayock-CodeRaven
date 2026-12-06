# 1.1.19

## Release qualification additions

- Dependency audit (`pip-audit` 2.10.1) of the installed environment and of
  `requirements.txt`: no vulnerabilities in any runtime dependency. The only
  findings were in the virtualenv's bundled `pip` 25.1.1, which is upgraded
  during installation (`pip install --upgrade pip`).
- `constraints.txt` pins the exact dependency closure 1.1.19 was qualified
  against, so a fresh install is reproducible: `pip install -r
  requirements.txt -c constraints.txt`.
- Analyzer `unavailable` messages say "not found in the application
  environment or on PATH" — CR-180 made discovery venv-aware, so the old
  "not found on PATH" wording was inaccurate.
- Installation documentation updated for 1.1.19 (archive name, constraints,
  pip upgrade, and the fact that analyzer CLIs are optional and are found in
  the virtualenv when installed there).

## Fixed — CR-180: analyzer discovery depended on the caller's shell

- `coderaven/analyzers/base.py` resolved analyzer CLIs (`bandit`, `ruff`) with
  `shutil.which()` against the AMBIENT `PATH`, although the installation ships
  them inside its own virtualenv. Started as `.venv/bin/python -m
  coderaven.main` (as the systemd unit does) from an unactivated shell, the
  same tree reported every external analyzer `unavailable`, produced zero
  findings, and failed 27 tests — including the harness-claim, fingerprint and
  report suites. `tool_search_path()` now searches the running interpreter's
  bin directory first and then `PATH`, de-duplicated, and both detection and
  execution use it (`run_tool` exports it to the analyzer).
- The version probe executed the bare command name instead of the binary it had
  just resolved, so a venv-provided tool degraded to `installed (version
  unknown)` — enough to fail tool-version-pin enforcement — or silently probed
  a different installation. It now executes the resolved path.
- Analyzer-dependent test markers used the same ambient-PATH probe and skipped
  their real `bandit`/`ruff` runs in exactly the deployment where the defect
  occurred, which kept the suite green: 24 skipped before, 10 after. The
  markers now ask the application's own resolver.
- Regression coverage: `tests/test_cr180_analyzer_tool_path.py` (discovery,
  de-duplication, detection and execution under an empty `PATH`, real version
  parse). The suite passes with `PATH` stripped of the virtualenv:
  1151 passed, 0 failed, 10 skipped, versus 1147/27/24 before.

# 1.1.18 release candidate

- Installed on Ubuntu Station over the existing 1.1.9 service. Schema migrated 33 → 35 with operator repositories, jobs, and findings retained. Health reports 1.1.18.
- Station live checks used a disposable known-defect fixture. Bandit detected the four seeded defects. Sandboxed Ruff reported none. Logic review was partial, security review timed out, and verification ran on the configured Portable endpoint. Reports exported in all six formats. Deterministic benchmark recall was 0.3. Patch proposals were rejected by diff validation and were not applied. Cancel and recover both worked. Specialist security assessment was not repeated and has not passed.
- Preserved continuation repairs for benchmark F1 and false-alarm accounting, language indexing, bounded source reads, context retrieval, and analyzer path handling.
- Corrected patch generation and parsing for header-shaped lines, mixed line endings and missing final newlines.
- Published cache results atomically so interrupted writes preserve the previous entry.
- Restored dashboard active-audit polling initialization and repaired bounded SSE reconnect and terminal closure.
- Updated dashboard version display, checkpoint integration documentation and release qualification fixtures.
- Handle error-only OpenAI-compatible responses, leave F1 undefined for incomplete inputs, reuse split source lines within context assembly, and recognize UTF-8 text during binary detection.

# 1.1.17

## Fixed — IR-076 (third corrective pass; discovered by the 7-order matrix)

- IR-076 (two-part fix, reproduced by the 7-order matrix on seeds
  5678/2026/9999): provider requests attributed to the wrong audit
  window.
  (a) Production: a failing role task no longer leaves SIBLING role
  tasks running — `run_roles` uses a fail-fast gather with explicit
  sibling cancellation (bare `asyncio.gather` let surviving roles keep
  issuing requests after the job went terminal). Regression test
  TestIR076FailFastGather pins the contract.
  (b) Harness isolation: startup recovery (CR-144) sweeps EVERY queued
  job row, so a stale queued job left by an earlier test was dispatched
  DURING a later test's capture window and its schema-bearing requests
  were attributed to that test's arm. `run_job_sync` now cancels stale
  non-terminal jobs before starting the manager (CR-189's module
  teardown already covered the module boundary; this closes the
  within-module window).

## Fixed — groups G-L (second corrective session; 41 additional findings)

- IR-048: RRF fusion deduplicates per channel (duplicate symbol hits no
  longer distort the fused ranking).
- IR-049/051: focused-retrieval coordinates are always valid (empty ranges
  end before start; excerpts cut at complete lines so manifest and content
  agree).
- IR-050: malformed cache envelopes behave as misses (any envelope defect).
- IR-052: an empty FTS index rebuilds lazily instead of persisting empty.
- IR-053: cross-file retrieval consults outgoing dependencies too.
- IR-054: symbol hits in large files deliver a window centered on the
  requested function.
- IR-056: dedup keys use the EXACT line (the 5-line bucket merged distinct
  defects).
- IR-057/059: identity is case-preserving and canonical (no lowercase
  merging of case-distinct files; ./a.py == a.py).
- IR-058: invalid coordinates (fractional/reversed/non-positive) are marked
  location_valid=0 (new migration 35).
- IR-060: the similarity dedup layer compares across DIFFERENT fingerprints.
- IR-061/062: the verification-cache key carries the full provider identity
  and hashes evidence/explanation.
- IR-063: evidence grounding requires token-boundary matches (partial token
  matches no longer credited).
- IR-064: unmatched legacy findings are legacy_unresolved, never resolved.
- IR-065: one historical defect matches at most one current finding.
- IR-066: classification totals are exclusive (recurring no longer
  double-counted as existing/moved).
- IR-067 already in the first session; this session adds:
- IR-011/013: zero-executed passes and negative counts are invalid
  qualification evidence.
- IR-012: qualification framework detection mirrors the runner exactly
  (the literal "test_*.py" suffix bug fixed).
- IR-014: static coverage no longer upgrades to fully_examined on one
  unspecified analyzer completion.
- IR-015: extent credit uses acknowledged ∩ delivered spans.
- IR-016: clean-control false-alarm rate divides by the control count.
- IR-017: matching minimizes total localization distance among
  maximum-cardinality assignments.
- IR-018: absent ground truth is unresolvable, not "confirmed clean".
- IR-033: job completion gates on every mandatory stage completing or
  recording an explicit skip.
- IR-034: a cancellation arriving during the final stage is honored before
  the completion write.
- IR-035/037: the dashboard reconciles added/removed jobs and keeps
  monitoring through empty collections.
- IR-068: baseline comparison reads ALL previous findings (the silent
  LIMIT 500 is gone).
- IR-069/070: comparison identity is the authoritative fingerprint (not
  truncated titles); silent [:200] caps removed.
- IR-075: routing treats unknown parameter counts as unknown (no invented
  10**9 default).
- IR-009: regression harnesses select findings deterministically (explicit
  ordering + identity filter).
- IR-010: analyzer-dependent tests validate their prerequisite.
- Residuals: CR-104..CR-115 integration annotation restored; the IR-031
  parser guard refined (satisfied hunks restart sections, unsatisfied hunks
  keep header-shaped lines as content).


## Fixed — IR-006..IR-067 (comprehensive corrective release; every confirmed defect reproduced on the untouched 1.1.16 baseline before repair)

Shared contracts introduced (not 65 isolated patches): database ownership
and transaction lifecycle (db/database.py); job scheduling and
terminal-state transitions (core/jobs.py); provider response completion
and error classification (ai/ollama.py, ai/openai_compat.py); JSON
extraction/repair with evidence integrity (ai/structured.py); report
completeness (reports/); diff generation and application agreement
(audit/patch_edits.py + audit/repair.py); event delivery with overflow
recovery (core/events.py + api/sse.py); repository intelligence cache
identity (repo/index.py); context work contracts and budgeting
(agents/context.py, agents/budget.py).

- IR-006: closure during an open transaction ROLLS BACK (1.1.16 committed).
- IR-007: closed handles are terminal; DatabaseClosedError replaces the
  1.1.16 CR-195 silent reconnection; the error carries closer diagnostics.
- IR-008: open/close diagnostics with caller fingerprints + counters.
- IR-019: startup recovery schedules each job exactly once (the re-queued
  'running' rows no longer also match the queued sweep — double dispatch
  reproduced).
- IR-020: engine-init failures finalize the job and release the worker
  slot (2 failures on capacity 2 left 0/3 jobs run — reproduced).
- IR-021: dispatch is idempotent per job id (overwritten _tasks entries
  orphaned live jobs — reproduced).
- IR-022/023/024: provider responses are COMPLETE or CLASSIFIED — no done
  chunk, protocol error lines and error bodies raise classified errors.
- IR-025: JSON extraction keeps whole arrays (first-element truncation
  reproduced).
- IR-026: repair never modifies valid JSON (smart quotes corrupted
  evidence — reproduced).
- IR-027: recovery tokens count attempts beyond the first; stats sum
  recovery rows only (first-pass inflation reproduced).
- IR-028: silent findings caps removed from md/html/pdf reports.
- IR-029: HTML reports render audit-specific limitations.
- IR-030/032: generated diffs carry GNU no-EOL markers; validation diff ==
  applied diff (git apply --check verified).
- IR-031: header-shaped hunk content no longer parsed as new sections.
- IR-036: subscriber-queue overflow is recorded (queue+bus) and the SSE
  stream self-heals by replaying the durable gap.
- IR-038/043: duplicate detection counts all pairs (first-path map missed
  B<->C) and scans windows lazily.
- IR-039/040/041: relative Python imports resolve; JS side-effect and
  single-line Go imports extracted.
- IR-042: bounded inspection reads stream bytes (no whole-file allocation).
- IR-044: unreadable mandatory sources become explicit omissions in the
  work contract (1.1.16 dropped them silently).
- IR-045: segmentation shrinks windows until they respect the item budget.
- IR-047: architecture map populates component languages.
- IR-055: PARSER_VERSION participates in intelligence cache fingerprints.
- IR-067: retrieval allocations clamped to >= 0 (negative allocations
  manufactured source capacity).
- IR-002/003: stale continuation/qualification docs archived under
  docs/archive-1.1.16/; this CHANGELOG and CONTINUE-FROM-HERE.md are the
  only current documents.
- Dashboard banner now displays v1.1.17 (version consistency).

# 1.1.16

## Fixed — CR-189..CR-194 (corrective release; every defect reproduced before repair)

- CR-191: durable work-queue retry preserves work-item identity and completes
  segment work. The 1.1.15 retry branch re-grouped retried items through the
  splitter, which assigns NEW segment ids while the retry counter stays keyed
  by the original id — re-split segments re-entered the queue with a fresh
  retry budget and the batch loop never terminated (reproduced hang in
  test_checkpoint_resume_no_duplicates, faulthandler stack at run_role). Retry
  groups now keep the same work items and identities; an item whose estimate
  exceeds the batch budget is queued alone and stays subject to the
  submission-budget gate. Completion additionally required every delivered
  chunk to be fully_included, but segment batches are window-capped BY DESIGN
  (a fragment must not claim the whole file, CR-016), so a segment item could
  never complete: it retried, was re-delivered identically, and the old
  re-splitting turned that into the unbounded hang. Completion now checks
  SEPARATELY that the agent acknowledged examination of the delivered source
  AND that the delivered chunks span the item's range or fragment
  (_range_covered caps the obligation at the real file extent, so window-capped
  WHOLE-FILE work still stays pending). Retry-exhausted SEGMENTS now fail
  their PARENT durably — previously the checkpoint filter dropped segment ids
  and nothing re-attributed the failure, so a fully-exhausted parent was
  neither completed nor failed (silent work loss).
- CR-192: request-budget source floor restored. The planner let the retrieval
  budget consume everything above the 64-token source minimum (reproduced:
  source_budget_tokens=64 beside 1853 retrieval tokens inside a 2696-token
  effective prefill) — every real work item then fragmented into 1-line
  segments that can never complete. SOURCE_FLOOR_TOKENS=600 (the planner's
  documented contract) now outranks retrieval: retrieval shrinks, drops to
  zero, and only then may the plan go infeasible.
- CR-193: snapshot manifest-identity refusals carry the bidirectional content
  problems. The identity check returned early with only the identity reason,
  so callers keying on "problems" (deleted-row detection, operator tooling)
  saw no diagnostic detail for a compromised snapshot. The same content scan
  now runs in the identity branch and its findings merge into the disclosure.
- CR-194: binary manifest identity spans the historical record shapes. The
  modern indexer records a binary digest in content_hash with language NULL;
  the 1.1.12 indexer stashed it in language with content_hash NULL. The
  canonical recompute maps the digest into content_hash whichever column
  carries it and pins language='' for binary rows — a genuine historical
  record keeps its manifest identity while any digest change (either column)
  is still refused; the CR-172 size check continues to guard historical
  content.
- CR-189: test-suite isolation (fixture defect, not production code). The
  1.1.15 tamper tests corrupted the SHARED session snapshot (deleted a file +
  its index row from snapshot 1) — every later snapshot consumer (engine
  audits, work queue, patch apply, reuse) then failed, 22/22/33/10/7/16
  failures per execution order. Tamper scenarios now use disposable
  snapshots; CONTINUE-FROM-HERE.md re-annotates the CR-104..CR-115
  production-integration state (checkpoint documentation consistency).
  Final qualification added two further isolation repairs: the CR-144
  dispatch-after-restart repro and the job-manager lifecycle probe finalize
  non-terminal residue from earlier tests (a zombie "running" row occupies
  the single concurrency slot and starves the repro under shuffled order —
  production recovery semantics are unchanged and correct), and the CR-116
  constrained-switch assertions now scope to the AUDIT arm's requests,
  excluding the capability registry's own probe requests (the probe is
  trivial-schema constrained provider discovery that fires after an
  explicit invalidate(); whether it had already run was order luck, not a
  constrained-output leak).

## Added

- tests/test_v1116_repairs.py: 13 tests — the twelve §4 segmented-work
  correctness scenarios (complete/explicitly-partial/missing-malformed
  acknowledgements, repeated+overlapping segments, oversized items, retry
  exhaustion, request-budget deferral, interrupted audits, checkpoint
  recovery without duplicate delivery, accurate coverage accounting,
  deterministic termination) plus genuine 1.1.15→1.1.16 database upgrade
  tests (legacy schema migration, ambiguous run_tests refusal, explicit
  consent survival).

# 1.1.15

## Fixed — CR-185..CR-190 (corrective release; every defect reproduced on 1.1.14 before repair)

- CR-185: one authoritative version source — the runtime version is derived
  from the VERSION file (1.1.14 hardcoded "1.1.10" in coderaven/__init__.py
  while VERSION said 1.1.14); the dashboard banner no longer shows a stale
  "v1.1.5" fallback. Automated consistency tests now assert that the package
  version, the health endpoint and the dashboard banner agree with VERSION.
- CR-186: durable work-queue termination verified — permanently malformed
  responses terminate within the bounded retry path and are disclosed
  durably; cancelled runs stop promptly with recoverable state; regrouping
  preserves retry budgets (attempt lineage keyed by item identity survives
  queue re-grouping). Segment crediting, overlapping-range delivery and the
  bounded-retry machinery pass dedicated tests.
- CR-187: legacy execution authorization — a job recovered from a 1.1.13-era
  database carries an ambiguous run_tests flag (the pre-CR-183 route merged
  mode recommendations into consent). The engine now authorizes test
  execution ONLY on an explicitly recorded grant; ambiguous legacy flags
  skip with a durable disclosure instead of executing. Genuine 1.1.13-shaped
  database upgrade tests verify both refusal (ambiguous) and preserved
  execution (explicit consent).
- CR-188: snapshot publication consistency — a failure in ANY window of
  publication (row insert → directory rename → index storage) now rolls
  back the snapshots row, the published directory and the staging tree;
  the 1.1.14 code rolled back only after the rename, leaving an orphaned
  incomplete row visible to consumers (reproduced with controlled
  filesystem and index failures).
- CR-189: regression isolation — ambient proxy environment variables are
  scrubbed for every test (provider clients honored launcher-environment
  proxies), and API-context lifecycle isolation is enforced (a prior
  TestClient lifespan closed the shared context database; API launches now
  bind a fresh context).
- CR-190: all production ruff diagnostics resolved (coderaven/ now passes
  clean; bandit: zero high-severity findings). Regression runs in normal
  order and shuffle seeds recorded in the release qualification report.

## Qualification
- Reproduction suite: tests/test_v1115_repairs.py (14 tests) — all pass on
  1.1.15, and the CR-185/187/188 subsets FAIL on 1.1.14 (documented before/
  after evidence).
- Historical database upgrade: genuine 1.1.13-shaped DB migrates and the
  engine refuses ambiguous legacy test authorization; explicit consent is
  preserved.
- Production lint: ruff coderaven/ = 0 diagnostics (was 9 in production
  paths); bandit high = 0.
