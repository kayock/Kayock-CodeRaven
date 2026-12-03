# Repair Report — Kayock CodeRaven 1.1.14

Baseline: Kayock-CodeRaven-1.1.13.zip, outer SHA256 `59074f59e6a8dbacad26ec915c6ddadb38843901a00c25421578ba91ece17c2f`.
All six defects (CR-179..CR-184) were first reproduced on the ORIGINAL 1.1.13 source with the supplied independent harness (`upload/coderaven_1113_independent_checks.py`), then repaired, then re-run against the corrected implementation (`scripts/coderaven_1113_independent_checks.py`, raw results in `download/`).

---

## CR-179 — Snapshot materialization contradicts indexing exclusions (Critical)

**Root cause.** Two different inclusion rules decided what a published snapshot contains: `Indexer.walk()` pruned excluded directories (.git, node_modules), oversized files and beyond-limit files, while `SnapshotService._materialize()` copied the ENTIRE source tree with `rglob("*")` and its own symlink logic. Published trees therefore contained unregistered content (.git/config, node_modules/**, oversized sources, beyond-limit files), and the post-publication integrity checker — correctly — refused every ordinary Git repository. A genuine Git clone failed its HTTP audit before any inference request (independent `http_git_import_audit`).

**Call chain.** `POST /api/audits` → engine prepare → `snapshots.create()` → `_index_tree()` (walk, authoritative) → `_materialize(root, stage)` (rglob, divergent) → `_verify_materialized()` (manifest→disk only) → publish → `verify_snapshot_integrity()` refuses.

**Repair.** One authoritative manifest: `_materialize(root, target, manifest)` materializes EXACTLY the manifest's non-excluded entries with per-entry containment validation and independent copies (CR-150 preserved). `_verify_materialized()` is now BIDIRECTIONAL: every permitted entry present with exact content, excluded entries absent, nothing unregistered in the staged tree — publication aborts otherwise. `verify_snapshot_integrity()` unchanged in spirit (CR-170/171 semantics preserved — the checker was NOT weakened).

**Post-repair evidence.** Harness: excluded_git_directory, excluded_dependency_directory, oversized_source, index_file_limit → integrity OK (null disclosure), stored manifest == recomputed manifest; `http_git_import_audit` → import 200, audit completed, 2 model calls through the recording fixture. New tests: TestManifestDrivenMaterialization ×4 (including retained-.git Git repositories with nested sources, node_modules, .venv, build artifacts and limits).

## CR-180 — Original manifest identity not enforced (Critical)

**Root cause.** `verify_snapshot_integrity()` compared filesystem↔index only. Deleting a file AND its index row (case A) or rewriting a row hash together with the file (case B) kept that agreement while the ORIGINAL recorded manifest no longer described the snapshot.

**Repair.** Canonical manifest serialization (`canonical_manifest_rows()`) recomputes `snapshot_manifest_hash()` from the live index rows and compares it with the stored `snapshots.manifest_hash` at every integrity validation. Missing, unexpected and changed entries all break the identity. Historical manifests are never rewritten; a compromised historical snapshot is disclosed and refused (still inspectable). All consumers (auditing dispatch, recovery, verification, investigation, benchmarking, patch validation) inherit the check through the single `verify_snapshot_integrity()` gate.

**Post-repair evidence.** Harness: `paired_index_and_file_loss` and `manifest_hash_not_checked` → `manifest identity mismatch — the current index no longer matches the original recorded manifest`. Untampered snapshots still validate; the manifest hash is never regenerated.

## CR-181 — Newly created large binaries remain unverifiable (High)

**Root cause.** `walk()`'s binary branch hashed binaries only WITHIN the size cap; a binary ABOVE the cap was registered (excluded=False) and materialized with `content_hash=NULL` — a same-size byte swap passed validation (reproduced).

**Repair.** Oversized binaries are now EXCLUDED disclosures (`status=too_large`) exactly like oversized text — never materialized, never registered as verifiable content. In-cap binaries are streamed-hashed (bounded 1 MiB chunks, empty binaries included). A hashing failure (interrupted/unreadable) excludes the file with disclosure instead of registering an unverifiable entry. Historical pre-CR-172 snapshots keep the size-checked limitation disclosure; the exception can no longer occur for newly created snapshots.

**Post-repair evidence.** Harness `large_binary_has_no_hash` → mutation rejected. New tests: oversized binary excluded, same-size swap detected, empty binary hash-bound, interrupted hashing never registered.

## CR-182 — Partial examination permanently credited as completed work (High)

**Root cause.** `run_role()` credited `done_ids = [it for it in group if it["path"] in acknowledged_paths]` — a path NAMED in the report's examined list completed every item of that file, even when the agent acknowledged only a PARTIAL examination and the coverage stayed `partially_examined`. Recovery then refused (0 remaining work) while completeness read partial (HTTP-route reproduction).

**Repair.** Completion is bound to the required source range AND a full-examination acknowledgement: the batch's delivered ranges carry the file's REAL extent (the plan's end line is an estimate that can exceed the actual file length — reproduced), an item completes only when its whole range is spanned by delivered chunks AND the agent asserted `fully_examined`; a partial acknowledgement leaves the item PENDING on the bounded-retry path (then disclosed unresolved/durable). Segmented aggregation: each segment completes when its own range is delivered and fully acknowledged; parent crediting cascades (CR-138 preserved); no child/parent double-crediting (CR-139 preserved). Successful findings, token accounting and coverage are untouched.

**Post-repair evidence.** New tests: partial acknowledgement keeps the item pending + retries (≥2 analyze calls); full acknowledgement completes. Harness `http_partial_ack_recovery` re-run — see RECOVERY_COMPLETENESS_QUALIFICATION.md for the recovery flow.

## CR-183 — Explicit test-execution refusal overridden (Critical)

**Root cause.** `routes_audits.py`: `"run_tests": req.run_tests or mode.run_tests` converted an explicit refusal (or an omission, which the schema made indistinguishable from refusal) into authorization when the mode recommended tests — reproduced on the production path: persisted `run_tests: true`, test stage entered, recording runner invoked.

**Repair.** The schema field is tri-state (`bool | None`); only an explicit `True` authorizes (`run_tests: req.run_tests is True`). The mode recommendation is recorded separately (`run_tests_recommended`) and can never become consent. The engine's tests stage records the full authorization provenance (`not_authorized` + recommended + explicit choice + disclosure), and Release Qualification reports INSUFFICIENT EVIDENCE with the provenance when mandatory tests were refused/omitted. Sweep of the config merge found no other `explicit_value or default_value` authorization merges.

**Post-repair evidence.** Harness `release_test_consent_override`: explicit False → persisted run_tests False, runner_calls 0, stage `not_authorized` with provenance. New tests via the real API route: refusal preserved, omission is not consent, grant authorizes.

## CR-184 — Pending mandatory work still permits a complete verdict (High)

**Root cause.** The summary's obligations gate checked failed and deferred counts and roles-without-work, but never required items that remain PENDING (required − completed): 2 required, 1 completed, 0 failed, 0 deferred → `completeness: complete` (reproduced through the actual summary stage).

**Repair.** The work-accounting loop now derives terminal states from the REQUIRED item identities: every required item without a completed/failed/deferred terminal state is PENDING; pending items block `obligations_clean` exactly like failed and deferred ones; `coverage_detail.pending_work_items`, `obligations.pending_work_items/count` and the incompleteness reasons all disclose them. Absence of recorded failures is never proof of completion.

**Post-repair evidence.** Harness `pending_mandatory_work_summary` → completeness `partial`, `pending_work_count: 1` (required 2, completed 1). New tests drive the REAL `_stage_summarize`: pending blocks complete; the full terminal-state matrix (completed/failed/deferred/pending) discloses each count; all-completed yields zero pending obligations.

---

## Regression and packaging

`test_v1114_repairs.py` adds 20 production-path acceptance tests (all six defects + adversarial boundaries: staged extra content, simultaneous fs+index corruption boundary, large-binary modification, mixed terminal states, explicit-refusal matrix). The 33 independent-environment failures are individually classified as analyzer-dependency gaps (REGRESSION_FAILURE_ANALYSIS.md); the tool-dependent tests now carry reasoned skipif preconditions. Version 1.1.14; no new features, no installer development, containment/authorization/evidence safeguards unchanged.
