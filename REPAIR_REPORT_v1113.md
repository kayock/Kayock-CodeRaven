# Repair Report — Kayock CodeRaven 1.1.13

Release theme: **actual application correctness over additional functionality.**
Ten independently reproduced defects (CR-169 … CR-178) are resolved in this
release, the 1.1.12 order-dependent failures are root-caused, and the
qualification architecture was rebuilt to exercise the real production
workflows instead of bypassing them.

Every repair below lists the independent reproduction, the root cause and the
before/after evidence source. Machine evidence lives in
`regression_results_1_1_13_*.json` and the reproduction harnesses listed at
the end.

---

## CR-169 — Normal audit creation failed before preparation (Critical)

**Independent reproduction:** creating an audit through
`POST /api/audits` (the dashboard route) queued the job, then the job failed
at dispatch with
`ValueError: snapshot None failed integrity verification: no file index rows … audit refused`.

**Root cause (two layers):**
1. The CR-161 dispatch boundary integrity gate validated
   `job["snapshot_id"]` — which is legitimately `None` for a fresh
   dashboard/API job — before preparation had created anything.
2. `_stage_prepare` repeated the same premature validation **before** the
   `if not snapshot_id: create` block, so the freshly created snapshot was
   never the thing being validated.

**Repair (`coderaven/audit/engine.py`):**
- The dispatch gate runs only when a snapshot is already assigned (existing,
  resumed and recovered audits keep full mandatory validation).
- `_stage_prepare` now creates the snapshot FIRST (fail-safe: a creation
  failure is published and raises before any examination) and validates the
  REAL snapshot immediately after. Validation is deferred for fresh jobs —
  never bypassed.

**Evidence:** the uploaded independent harness now reports
`fresh_audit_public_route: job completed` with a persisted `snapshot_id`.
Formal acceptance: `tests/test_cr169_api_e2e.py` — the complete dashboard
equivalent lifecycle through the real FastAPI application
(`create_app()` + lifespan + JobManager):
HTTP import → HTTP audit creation → lifecycle snapshot creation → integrity
validation → specialists → verification → coverage → `completeness=complete`
→ report containing the seeded finding and its verification record. This test
inserts no job rows and pre-creates no snapshots.

## CR-170 — Integrity validation accepted incomplete/unexpected contents (Critical)

**Independent reproductions:** an unregistered file added to a materialized
snapshot passed validation; a file whose DB index row was deleted passed;
`file_content()` served the unregistered file.

**Root cause:** `verify_snapshot_integrity` validated only the REGISTERED
entries — it never proved the whole snapshot corresponds to its authoritative
manifest.

**Repair (`coderaven/repo/snapshot.py`):**
- Bidirectional comparison: every registered active entry must exist with a
  matching content hash AND every file in the materialized tree must be
  registered (added, modified, missing, unregistered files and deleted index
  rows are all detected). Symlinks inside a published tree are a containment
  hazard and are rejected.
- `file_content()` is bounded by the registered manifest: unregistered and
  excluded paths raise `FileNotFoundError` (source-access boundary).

**Evidence:** `tests/test_cr170_171_snapshot_integrity.py` (added file,
missing file, modified text, modified binary, deleted index row, planted
excluded path, symlink in published tree, incomplete registration,
historical identity preservation) — all pass; the independent harness reports
`extra_snapshot_file: integrity FAILS; readable: REFUSED`.

## CR-171 — Safely excluded symlinks invalidated legitimate snapshots (High)

**Independent reproduction:** a repository containing an escaping symlink was
correctly excluded at index/materialization, then integrity required it to
exist (`missing: outside_link.py`).

**Repair:** excluded entries (escaping symlinks, oversized, unreadable) are
recorded in the manifest and intentionally NOT materialized — the verifier
does not require them on disk, but their APPEARANCE in the published tree is
rejected (`excluded path materialized`), so exclusions never conceal
modifications. All symlink containment protections are preserved.

**Evidence:** independent harness `excluded_escaping_symlink: integrity PASS`;
qualification tests cover internal, external (escaping), broken and unsafe
symlinks.

## CR-172 — Binary hashes stored in the wrong database field (High)

**Independent reproduction:** `logo.png` recorded `content_hash=NULL`,
`language=<sha256>`; a modified binary passed integrity validation.

**Root cause:** `Indexer._rec(rel, size, bhash, binary=True)` passed the hash
into the third positional parameter, which is `language`.

**Repair:** `_rec` gained an explicit keyword-only `content_hash` argument;
both binary call sites pass it explicitly with `language=None`. The staged
pre-publication verifier now also content-verifies binaries (they are
materialized). Historical rows indexed before the fix (NULL binary hashes)
are NOT manufactured: they remain size-checked, and
`binary_integrity_limitations(snapshot_id)` discloses every unverifiable
historical binary for operators.

**Evidence:** independent harness reports the hash in `content_hash`,
`language=None`, and a mutated binary REJECTED;
`tests/test_cr170_171_snapshot_integrity.py::test_historical_binary_limitations_disclosed`
documents the historical behavior explicitly.

## CR-173 — Mandatory unfinished inspection ignored by the completeness verdict (High)

**Independent reproductions:** (a) acknowledging ONE delivered line of a
100-line file produced `fully_examined`; (b) with logic-reviewer work failed
and deferred, the summary still returned `completeness=complete`.

**Root cause:** completeness was computed from delivery-relative
acknowledgements and aggregate file states only — neither the file's real
extent nor the audit's mandatory work obligations gated the verdict.

**Repair:**
- Schema migration 34 adds `coverage.total_lines`; `initialize()` records
  each file's real source extent.
- `record_agent_review` computes a role's completion against the FILE's
  extent (`_spans_cover_extent`), not against what happened to be delivered;
  segmented files need every segment; legacy rows without extents keep the
  old signal (nothing is fabricated).
- `_stage_summarize` gates `completeness=complete` on ALL of: full coverage
  of gateable files, zero failed/deferred mandatory work items (a work item
  failed-then-completed counts as recovered, historical failures preserved in
  events), required roles actually having work, and a completed (or honestly
  skipped) verification stage. The summary now exposes a full `obligations`
  block (failed/deferred items with roles and paths, required vs completed
  work counts, required specialist roles, roles without work, verification
  state) and the note names the specific unfinished obligations.

**Evidence:** `tests/test_cr173_coverage_completeness.py` (partial
acknowledgement, full extent, segmented files, cross-role partiality,
recovery improvement, obligation-gated summary, verification-partial
summary) — all pass; the independent harness reports
`coverage_excerpt_as_full: partially_examined` and
`summary_ignores_failed_required_work: partial (failed: 1)`.

## CR-174 — Contradictory retrieval ranges and framing budgets (Medium-High)

**Independent reproduction:** original range 1–100, delivered 92 lines,
manifest 1–92, section header 1–100.

**Repair:** the delivered section metadata now carries the DELIVERED end line
(`end_line` updated after truncation, plus `delivered_chars`), so the
model-facing header, the delivery manifest and the emitted content state the
same range; `total_lines` preserves the file's true extent as provenance. The
result explicitly distinguishes the SOURCE-CONTENT allocation
(`delivered_tokens ≤ budget`) from the rendered request section (headers and
the delivery manifest are framing, reserved separately at request level —
the orchestrator's `fixed_overhead` estimate includes the full rendered
retrieval section, so provider submissions comply with the planned budget).

**Evidence:** three-way agreement verified programmatically
(section 1-92 == manifest 1-92 == header 1-92, content 92 lines, source
tokens 200 ≤ budget 200).

## CR-175 — Ambiguous GitHub writes classified as definitely not applied (High)

**Independent reproduction:** a simulated HTTP read failure during an
external write recorded `status=failed, outcome_certainty=definitely_not_applied`.

**Repair (`coderaven/github/client.py` execute_action):** the exception
taxonomy now distinguishes:
- pre-transmission failure (`ConnectError`/`ConnectTimeout`) →
  `failed` / `definitely_not_applied` (provable);
- definitive server rejection (`GitHubError` 4xx semantics) →
  `failed` / `definitely_not_applied`;
- mid-flight transport/response failures (`ReadError`, `WriteError`,
  `ReadTimeout`, `RemoteProtocolError`, residual `httpx.HTTPError`) →
  `uncertain` / `unknown_outcome` — never a clean failure, never a success;
  automatic replay remains impossible (the atomic claim was consumed) and the
  disclosure directs the operator to verify external state before any retry.

**Evidence:** independent harness `ambiguous_github_read_failure: uncertain /
unknown_outcome`; authorization, preview integrity and atomic claiming are
unchanged (no real external writes; fixture endpoints only).

## CR-176 — Repository deletion failed with repair history (Medium-High)

**Independent reproduction:** a repository with snapshot + job + finding +
linked repair record → `IntegrityError: FOREIGN KEY constraint failed`; the
repair row survived.

**Root cause:** the 1.1.12 dynamic cleanup covered `job_id`/`snapshot_id`
references only; `repairs` references `finding_id` alone.

**Repair (`coderaven/api/routes_repos.py`):** the FK graph is walked
explicitly — finding-referencing tables are cleaned BEFORE the findings
themselves, inside the same transaction; active-job refusal, filesystem
coordination and the operator-facing removed-counts report are preserved.

**Evidence:** independent harness `delete_repository_with_repair: deleted,
repair_still_exists: False`.

## CR-177 — Completed-audit SSE connections stayed open (Medium)

**Root cause:** the current-state termination check ran only when a terminal
event was part of the REPLAY; a reconnecting client presenting the terminal
event's own ID (empty replay) entered the live waiting loop forever.

**Repair (`coderaven/api/sse.py`):** the job's CURRENT row decides on every
entry path (completed/failed/cancelled/paused close the stream; running or
queued keeps streaming regardless of historical terminal events — recovered
execution generations stay connected), and the live loop re-checks the
current state on every keepalive tick.

**Evidence:** the SSE matrix test proves terminal-cursor close, replay-with-
terminal close, running-job streaming, and close-without-published-event on
completion.

## CR-178 — Ineffective end-to-end qualification assertions (High)

**Reproductions:** `assert cfg.providers[0].timeout == 600.0 or True` cannot
fail; verification records were not bound to the seeded finding; token
accounting proved only that some tokens exist; ALS qualification accepted
report-only execution; the normal HTTP audit-creation path was bypassed
(pre-populated job rows).

**Repair (`tests/test_station_qualification.py`, `tests/station_fixture.py`,
new `tests/test_cr169_api_e2e.py`):**
- Both station scenarios now create the audit through the actual
  `POST /api/audits` route with `snapshot_id=None` — the lifecycle must
  create and integrity-validate the snapshot (no pre-populated jobs).
- The vacuous assertion is replaced by assertions on the EFFECTIVE
  configuration captured from the run (timeout 600.0, context 32768,
  generation budget 4096).
- The gate requires a verification record associated with the seeded finding,
  and per-specialist prompt-token accounting to agree with the recorded HTTP
  volume (generous retry tolerance) — "some tokens exist" fails.
- ALS qualification requires the COMPLETE lifecycle on the wire: a native
  investigation tool call (`read_range`), a persisted ALS tool step event
  (the app EXECUTED the investigation), real snapshot evidence framed back
  into the transcript (asserted to contain the seeded file's actual content),
  and only then the report tool call. The fixture now drives this lifecycle
  in the positive mode instead of completing in one report step.
- A new negative control proves the creation link refuses unknown
  repositories; the existing nine broken-link negative controls and the
  1.1.11-mutation check all still pass.

**Evidence:** the full station file passes 12/12; the API E2E qualification
passes; `QUALIFICATION_NEGATIVE_CONTROLS.md` records every control.

---

## Regression-suite failures (task item 11) — root causes and resolution

Independent execution observed 877 passing / 33 failing in the delivered
1.1.12, plus six order-dependent failures disclosed in the 1.1.12 report.
Investigation (full detail in `REGRESSION_FAILURE_ANALYSIS.md`):

1. **Shared-fixture mutation storm (root cause of the majority, including the
   six 1.1.12 order-dependent failures).** Several harnesses mutated the
   session-scoped sample working copy (`sample_repo["path"]`), the session
   sample snapshot directory, or the session `sample_repo` dict itself:
   `test_v117_repairs` (600-line `fun_N` main.py; 700-line big.py),
   `test_v1110_adversarial._big_file`, `test_v1111_reproductions` (CR-150
   source edit), `test_cr_repairs` (big_module.py planted into the sample
   snapshot). Any later snapshot creation or audit inherited the mutation;
   under shuffled order this produced content corruption (`def fun_5():`
   instead of `return a / b`), integrity refusals, work-matrix and symbol
   mismatches. **Fix:** a `private_source_copy` helper (private tree copy +
   own repository row) used by every such harness, an autouse fixture that
   restores the session `sample_repo` view after each test, and honest
   re-targeting of the tamper-detection tests to private snapshots. No
   assertion was weakened — the tamper-detection tests still tamper, with
   their own evidence.
2. **Tests asserting the pre-CR-170 lenient verifier or pre-CR-173
   delivery-relative completeness** were re-targeted to private snapshots or
   to the honest semantics (no product behavior was weakened).
3. **Environment-dependent failures in the independent environment** (missing
   static-analysis tools) are unchanged product behavior and are excluded
   from product-defect classification, as instructed.

## Static analysis and security

- `ruff check coderaven/`: 0 findings (10 findings fixed this release,
  including a latent `NameError: job` in the verification-gate disclosure
  path and a 6×-repeated dictionary key in the segmentation manifest).
- `python -m compileall coderaven/`: OK.
- `bandit -r coderaven/`: no HIGH-severity findings; the flagged items are
  LOW-severity intentional fail-soft paths (`try/except/pass` disclosure
  handlers, shell-less subprocess) and the annotated Host-header allowlist
  entry (not a bind; config default 127.0.0.1).

## Reproduction harnesses

- Uploaded independent harness (all 11 checks) — verified line-by-line
  post-repair; retained at `scripts/cr112_checks_fixed.py` (wraps the now-
  refusing `file_content` boundary so every check still emits).
- `tests/test_cr169_api_e2e.py` — dashboard-equivalent HTTP lifecycle.
- `tests/test_cr170_171_snapshot_integrity.py` — snapshot integrity matrix.
- `tests/test_cr173_coverage_completeness.py` — completeness obligations.
- `tests/test_station_qualification.py` + `tests/station_fixture.py` — the
  rebuilt positive/negative/mutation qualification.
