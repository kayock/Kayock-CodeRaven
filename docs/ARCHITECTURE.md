# Architecture

## System shape

```
┌────────────────────────────────────────────────────────────────────┐
│ Browser dashboard (web/) — vanilla JS, no build step               │
│ hash router · SSE subscription · SVG charts · esc() everywhere     │
└────────────────────────────▲───────────────────────────────────────┘
                             │ REST + SSE (127.0.0.1:8420 default)
┌────────────────────────────┴───────────────────────────────────────┐
│ FastAPI app (coderaven/main.py)                                    │
│   routes_system · routes_repos · routes_audits · routes_findings    │
│   routes_integrations                                              │
└───────┬───────────────┬───────────────┬────────────────────────────┘
        │               │               │
┌───────┴──────┐ ┌──────┴───────┐ ┌─────┴─────────────┐
│ JobManager   │ │ AppContext   │ │ EventBus          │
│ core/jobs.py │ │ api/context  │ │ core/events.py    │
│ queue+sem    │ │ wiring       │ │ durable + fanout  │
└───────┬──────┘ └──────┬───────┘ └─────┬─────────────┘
        │               │               │
┌───────┴───────────────────────────────┴──────────────────────┐
│ AuditEngine (audit/engine.py) — 11 checkpointed stages        │
│ prepare → static_analysis → ai_analysis → tests →             │
│ verification → dedup → coverage_finalize → knowledge_update → │
│ compare → qualification → summarize                           │
└──┬──────────┬──────────┬──────────┬──────────┬────────────────┘
   │          │          │          │          │
┌──┴───┐ ┌────┴────┐ ┌───┴────┐ ┌───┴─────┐ ┌──┴──────────┐
│repo/ │ │analyzers│ │agents/ │ │coverage/│ │reports/     │
│ingest│ │registry │ │orchestr│ │tracker  │ │6 formats    │
│index │ │+16 tools│ │verifier│ │         │ │             │
│snaps │ └─────────┘ └───┬────┘ └─────────┘ └─────────────┘
└──────┘                 │
                   ┌─────┴──────┐
                   │ ai/manager │→ Ollama · llama.cpp · LM Studio ·
                   │ + providers│  OpenAI-compatible endpoints
                   └────────────┘
SQLite (db/database.py) underlies everything: repositories, snapshots,
files, symbols, deps, jobs, events, findings, coverage, agent_runs,
test_runs, knowledge, patches, qualifications, benchmarks, reports,
github_actions, token_usage_log.
```

## Key design decisions

1. **Snapshots are immutable and manifest-addressed.** Every audit reads a
   hard-linked copy of the tree plus a sha256 manifest of all file hashes.
   Findings reference `snapshot_id` + manifest, so results stay attributable
   even as the working tree changes. Identical manifests reuse snapshots
   (incremental path).

2. **Checkpoints are the resume unit.** `jobs.checkpoint_json` records
   `completed_stages` plus stage payloads (analyzer results, AI role
   results, coverage summaries). Pause stops at a stage boundary; retry and
   startup recovery resume from the last completed stage.

3. **Honesty is enforced structurally.** `AnalyzerResult.status` can only be
   one of completed/unavailable/skipped/failed/interrupted — there is no
   code path that turns a missing tool into findings. AI batches that
   produce invalid JSON are not counted as examined. The coverage tracker
   only advances states from real work.

4. **Verification is two-tier.** Deterministic checks (location validity,
   evidence-in-source, guard-pattern search, test lookup) always run; the
   AI verifier challenges the claim with actual source, callers, and tests.
   Status transitions are centralized in `VerificationEngine.apply_verdict`,
   and an AI finding can only become `verified_defect` when the verifier
   confirmed it AND the location is grounded.

5. **Context packing, not truncation-by-silence.** `ContextBuilder` packs
   whole files into batches under a token budget, slices oversized files as
   explicitly-labeled partial excerpts, and agents must declare limitations
   (schema-validated). Multiple batches cover large targets; coverage keeps
   the difference between "fully included" and "excerpt".

6. **Untrusted data boundaries.** Repository content reaches prompts through
   `sanitize_for_prompt` (control-char stripping, delimiter neutralization,
   size caps) and untrusted-data framing. Analyzer/test subprocesses get
   scrubbed environments, argument lists (never a shell), and resource
   limits. Repository tests additionally run on an isolated copy, offline
   via network namespaces where available.

## Data flow of an audit job

1. `POST /api/audits` validates mode/agents/analyzers and enqueues the job.
2. `JobManager` pump acquires a semaphore slot and spawns the engine task.
3. `prepare` creates/reuses the snapshot, selects target files by mode scope
   (all / changed / tests / findings-files), initializes coverage rows.
4. `static_analysis` runs applicable analyzers in a thread pool; results are
   persisted as findings with tool provenance; per-file analyzer coverage is
   recorded; unavailable/skipped tools are published as events.
5. `ai_analysis` runs each role over context batches through the provider
   manager (bounded by `max_concurrent_agents`); structured outputs are
   schema-validated; findings + coverage + agent_runs recorded.
6. `tests` (only when authorized) executes detected frameworks in the
   sandbox on an isolated copy; counts parsed from JUnit XML; run artifacts
   persisted.
7. `verification` re-examines significant findings (severity ≥ threshold or
   AI-origin) sequentially, honoring pause/cancel between findings.
8. `dedup` merges overlapping findings by content key + title similarity.
9. `coverage_finalize`, `knowledge_update` (invalidate stale, add
   architecture + finding history), `compare` (baseline diffs),
   `qualification` (release mode), `summarize` (status/severity matrix,
   completeness statement).
10. Frontend follows live via SSE; reports are generated on demand with
    SHA256 recorded per artifact.

## Scaling and limits

- SQLite WAL + busy timeout handles the single-writer dashboard workload.
- Token budgets: per-provider daily budget, per-call `max_tokens_per_call`,
  context reserve fraction; usage persisted per call in `token_usage_log`.
- Backpressure: bounded SSE subscriber queues (drop + DB replay), job
  semaphore, agent semaphore — runaway recursive agent loops are impossible
  because agents never spawn agents.
