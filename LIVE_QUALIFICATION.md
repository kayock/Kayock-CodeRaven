# LIVE_QUALIFICATION.md (1.1.1)

Qualification tiers (unchanged policy — negative results are never
overridden):

1. **Package readiness** — clean extract, checksums, import + startup.
2. **Static qualification** — ruff + bandit + full pytest suite.
3. **Functional qualification** — deterministic benchmark tracks, protocol
   fixture qualification for structured output, graph/retrieval end-to-end.
4. **Genuine intelligence qualification** — REQUIRES a real local model
   endpoint. PENDING in this build environment.
5. **Production qualification** — operator Station with strong containment.

## Verified components (symbols verified against source, CR-089)

- `ProviderManager` — job-scoped inference authorization (CR-037/060) and
  CR-104 capability probing under the SAME authorization.
- `AIProviderConfig` — provider identity, context length, timeouts,
  optional `classification_model` for CR-106 same-provider routing.
- `generate_corpus` (v1) and the expanded corpus generator — ground truth
  isolation enforced by staging (CR-019) and leakage validation (CR-110).
- Audit control routes: `/api/audits/{job_id}/pause`, resume, cancel.
- Review profiles, adaptive plan, retrieval context, bounded investigation,
  structured edit patches — all wired into the production audit workflow
  (see PRODUCTION_INTEGRATION_MATRIX.md).

## Gates pending live models (do NOT mark passed without real inference)
- >= 90% valid structured responses (small-model benchmark tasks)
- combined AI-track recall improvement on the expanded corpus
- adversarial-pass precision gain vs token cost
- duplicate reduction >= 40% without losing unique valid findings
- valid patch proposal rate improvement (edit specs vs raw diffs)
- ablation matrix AI columns (CR-111: capability-on vs capability-off runs)

## How to qualify (operator)

```bash
./scripts/install.sh
python scripts/qualification/local_checks.py            # tiers 1/2/3
python scripts/qualification/live_checks.py inference \
    --endpoint http://127.0.0.1:11434 --provider-type ollama --model <model>
python scripts/qualification/live_checks.py containment  # tier: bwrap
python scripts/ablation.py --corpus expanded --provider ollama-local \
    --model <model>            # CR-111: runs BOTH configurations per capability
# dashboard: Intelligence section exposes profiles, graph, retrieval,
# contribution, structured-output reliability, benchmark history, ablations.
```

Record results in BENCHMARK_RESULTS.md with the run provenance block.


## 1.1.3 live-qualification additions

- scripts/ablation.py executes every supported experiment through the
  authoritative qualification system; with a live endpoint the arms record
  actual activation evidence and the qualification verdicts are genuine.
- Patch-generation qualification: propose → validate → disposable apply →
  syntax → behavioral repair → regression assessment, per arm, on shared
  immutable manifests. Protocol fixtures qualify the path only.
- Incremental-review qualification: shared base/head revisions, changed-
  only scope, historical comparison, equivalence vs complete-review
  baseline. Production-safe synchronous execution (coderaven/audit/sync.py).
- Containment gates: strong containment claims require per-operation
  evidence; requested-but-unavailable stays negative. Negative machine
  verdicts are never overridden.


## 1.1.4 live-qualification additions

- All live gates remain honestly pending; the 1.1.4 repairs make the
  FUTURE genuine measurements stricter, not weaker: patch-generation
  qualification will require executed behavioral oracles (production
  sandbox before/after runs), capability experiments require observed
  activation evidence establishing the arms' difference, and execution
  tiers are derived from trusted records (unknown tiers can never pass
  as genuine).
- The patch-evaluator integration path is production-only: genuine local
  model testing exercises RepairEngine propose → authorized apply →
  behavioral oracle exactly as an operator workflow would (CR-135).
- Qualification tiers remain: package readiness / static / functional /
  genuine intelligence / production qualification. Negative machine
  verdicts are never overridden.

## 1.1.5 Station live-qualification

- `live_checks.py inference --endpoint http://127.0.0.1:11434 --provider-type ollama --model qwen2.5:3b` → PASS.
- `live_checks.py containment` → PASS (bubblewrap 0.11.1, strong probes).
- Expanded deterministic benchmark completed (see BENCHMARK_RESULTS.md).
- Full expanded AI benchmark and 90% structured-output target: **not
  completed**. Incomplete genuine jobs are not published as
  `completed_comparable` intelligence.


---

## 1.1.6 addendum (2026-12-01, Z.ai) — fixture-qualified, live pending

1.1.6's repairs were developed WITHOUT access to the Station/Portable
inference hardware. Everything above for 1.1.5 remains the last genuine
live record. For 1.1.6:

- **Fixture qualification: COMPLETE** (851 tests incl. 24 new
  production-path regressions; ruff clean; packaging verified).
- **Live qualification: PENDING.** The following must run on Station +
  Portable before publishing the release; each has an explicit pass
  criterion and needs no paid API:

  1. Import `https://github.com/kayock/Kayock-CodeRaven` with an EMPTY
     branch field → working tree materializes (P0.1).
  2. Full Repository audit on Kayock-Voice with 7B discovery:
     - during the first batch, `GET /api/audits/{id}` shows
       `stage=ai_analysis` and progress ≥ 0.35 (P0.2);
     - `GET /api/audits/{id}/inference` shows per-attempt rows (P0.5);
     - the `batch budget` event's arithmetic is visible (P1.6).
  3. Injected-timeout drill (temporary 5 s provider timeout):
     exactly ONE failed attempt, kind='timeout' row, remaining batches
     still run, agent run names the provider failure (P0.3/P0.4).
  4. 1.1.5 → 1.1.6 upgrade in place (upgrade script); DB migration 33
     applied; pre-existing jobs/findings intact (Phase 7 migration case).
  5. One Bryce ALS job: if reasoning exhausts, `think_exhausted` is
     recorded and a bounded JSON-only retry follows (P2.2); a full
     tool→evidence→report lifecycle remains P2.1 evidence.
  6. security_audit on sec-eval-corpus: `sql_vuln.py` and
     `subprocess_vuln.py` appear in AI coverage (P2.3).

Do NOT publish the release until items 1-4 pass on Station. Record
results in this file as a 1.1.6 live section; keep jobs 56-65 as the
1.1.5 baseline.


---

## 1.1.7 addendum (2026-12-01, Z.ai) — fixture-qualified, live pending

CR-A…CR-D are fixture-qualified only. The 1.1.6 live drill list is
unchanged and still gates publication. Two additional live observations
are now worth recording when the drills run:

- The `batch budget` event should show the NETTED arithmetic
  (source + retrieval + instructions ≤ prefill) and any
  `budget_enforced_splits` / `budget_trimmed_batches` events (CR-A).
- After a failed-inference-budget stop, use the dashboard's
  "Recover remaining work" action (CR-C) and confirm only pending items
  run and post-AI stages re-run.


---

## 1.1.8 addendum (Z.ai) — fixture-qualified, live pending

CR-E…CR-I are fixture-qualified only. Live drill list updated:

- LQ-4b (new): upgrade drill on the Station with the REAL systemd user
  unit — successful upgrade and a deliberately induced health failure
  with verified automatic rollback (the fixture equivalents passed; see
  UPGRADE_ROLLBACK_QUALIFICATION.md).
- LQ-7 (new): confirm the request-budget choke events in a real audit —
  any `RequestBudgetExceeded` / deferred-items events must correspond to
  honestly failed or deferred work, never truncated content.
- LQ-1…LQ-6 from earlier addenda remain unchanged and still gate
  publication. Nothing live is claimed in this release.


---

## 1.1.9 addendum (Z.ai) — application qualification

Eight application defects (CA-Q1..CA-Q8) repaired and fixture-qualified;
live requirements updated:

- LQ-8 (new): on the Station, run one real end-to-end audit with a live
  local model and verify: (a) qualification-stage reports render for a
  repo with a detected but unrun mandatory runner (no crash — CA-Q1);
  (b) an oversized source file appears in the dashboard's evidence with
  explicit PARTIAL disclosure (CA-Q3/CA-Q5); (c) the generated report's
  "Exclusions and limitations" section is non-empty whenever the audit
  disclosed limitations (CA-Q6); (d) the findings list paginates correctly
  with a tier filter (CA-Q8).
- LQ-9 (new): with `audit.adaptive_routing: false` and configured
  specialist models, a real audit must produce findings normally (CA-Q7 —
  previously every request was refused); with routing enabled, specialist
  routing must still engage.
- LQ-1..LQ-7 from earlier addenda remain unchanged and still gate
  publication. Nothing live is claimed in this release.


---

## 1.1.9 addendum (Z.ai) — application qualification

Eight application defects (CA-Q1..CA-Q8) repaired and fixture-qualified;
live requirements updated:

- LQ-8 (new): on the Station, run one real end-to-end audit with a live
  local model and verify: (a) qualification-stage reports render for a
  repo with a detected but unrun mandatory runner (no crash — CA-Q1);
  (b) an oversized source file appears in the dashboard's evidence with
  explicit PARTIAL disclosure (CA-Q3/CA-Q5); (c) the generated report's
  "Exclusions and limitations" section is non-empty whenever the audit
  disclosed limitations (CA-Q6); (d) the findings list paginates correctly
  with a tier filter (CA-Q8).
- LQ-9 (new): with `audit.adaptive_routing: false` and configured
  specialist models, a real audit must produce findings normally (CA-Q7 —
  previously every request was refused); with routing enabled, specialist
  routing must still engage.
- LQ-1..LQ-7 from earlier addenda remain unchanged and still gate
  publication. Nothing live is claimed in this release.


---

## 1.1.9 addendum (Z.ai) — application qualification

Eight application defects (CA-Q1..CA-Q8) repaired and fixture-qualified;
live requirements updated:

- LQ-8 (new): on the Station, run one real end-to-end audit with a live
  local model and verify: (a) qualification-stage reports render for a
  repo with a detected but unrun mandatory runner (no crash — CA-Q1);
  (b) an oversized source file appears in the dashboard's evidence with
  explicit PARTIAL disclosure (CA-Q3/CA-Q5); (c) the generated report's
  "Exclusions and limitations" section is non-empty whenever the audit
  disclosed limitations (CA-Q6); (d) the findings list paginates correctly
  with a tier filter (CA-Q8).
- LQ-9 (new): with `audit.adaptive_routing: false` and configured
  specialist models, a real audit must produce findings normally (CA-Q7 —
  previously every request was refused); with routing enabled, specialist
  routing must still engage.
- LQ-1..LQ-7 from earlier addenda remain unchanged and still gate
  publication. Nothing live is claimed in this release.


---

## 1.1.10 addendum (Z.ai) — production-failure qualification

Job 66 demonstrated that fixture-green regression suites are not
deployment evidence. Before ANY deployment claim on the Station:

- LQ-8 (from 1.1.9) unchanged: real end-to-end audit with a live local
  model — report renders, PARTIAL disclosures visible, limitations section
  non-empty when disclosed, tier pagination correct.
- LQ-9 (from 1.1.9) unchanged: adaptive_routing off/on both produce
  findings; no refusals when the gate is off.
- LQ-10 (new — Job 66 replay): import the Kayock Voice repository, run
  Full Repository Audit (exhaustive_audit / complete_queue, 7 specialist
  roles, sequential execution) with the SAME settings that failed
  (timeout 600 s, generation 4096, shared Ollama 11434 / llama.cpp 11435)
  and verify: inference requests ARE submitted within the first 120
  seconds (watch `analyzing batch` events followed by completion or an
  honest per-batch failure — never an unbroken split stream); progress
  tracks completed inspection (it must NOT reach 99% while batches are
  pending); the batch-budget event shows `time_feasible` and the
  capacity-fallback note; the dashboard stays responsive; cancellation
  during the run completes within seconds.
- LQ-11 (new — recovery): restart the Station service mid-audit; the job
  must resume automatically from its checkpoint (CR-127), and a deferred
  workload must be disclosed in the recovery event, not silently skipped.
- Do NOT deploy on a green regression suite alone: LQ-10 is the gate that
  would have caught Job 66.


## 1.1.11 addendum (2026-12-02, Z.ai) — fixture-qualified, live PENDING

1.1.11 adds genuine end-to-end qualification WITHOUT live inference hardware:
a controlled local OpenAI-compatible fixture server records every HTTP request
and never manufactures outcomes; the real engine, job manager, database,
context builder, orchestrator, Agent implementation, provider adapter,
structured-output validation, verification engine, coverage accounting and
report generation run end to end (END_TO_END_QUALIFICATION.md). This is NOT
live-model qualification: all 1.1.5 Station items above remain PENDING and
must pass on Station + Portable before publication. Live checks:
`scripts/qualification/live_checks.py inference|containment` (unchanged; its
qual-live provider registration now restores session state after tests).


## 1.1.13 addendum

No live model was contacted in this cycle (recording fixtures only; no
fabricated live qualification). Genuine local-model performance remains
separately unqualified until executed on actual hardware; the procedure
below is unchanged and applicable.
