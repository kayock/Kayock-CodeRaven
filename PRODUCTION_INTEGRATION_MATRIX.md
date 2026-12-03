# PRODUCTION_INTEGRATION_MATRIX.md (1.1.1)

Trace key: **EP** = production entry point, **CC** = calling component,
**Path** = actual execution path, **Cfg** = configuration control,
**Auth** = authorization boundary, **State** = persisted state,
**API** = API exposure, **UI** = dashboard exposure, **RT** = regression test,
**E2E** = end-to-end evidence, **Lim** = remaining limitations.

1. **Constrained generation** — coderaven/ai/base.py+providers. EP: Agent.complete_constrained. CC: Agent.analyze_batch. Path: analyze_batch → request_structured → complete_constrained → manager.chat(structured_request). Cfg: audit.response_mode. Auth: job-scoped inference_context (CR-037/060). State: structured_events.constrained. API: /api/jobs/{id}/structured-reliability. UI: Intelligence Hub. RT: TestCR104/105 suites. E2E: fixture audit transmits schema. Lim: only Ollama `format` + OpenAI `response_format` flavors.
2. **Capability probing** — coderaven/ai/capabilities.py. EP: Agent.structured_capability. CC: analyze_batch. Path: probe → manager.chat(expected_job_key, expected_snapshot_id). Cfg: provider cfg (base_url/type/classification_model). Auth: probe = inference request under job identity. State: registry cache keyed by provider+backend+model+config hash. API: /api/providers/{name}/capabilities (cached state only). UI: Intelligence Hub. RT: TestCR104. E2E: fixture audit. Lim: one probe per identity; transport failures retry later.
3. **Compact schemas** — coderaven/ai/compact_schemas.py. EP: analyze_batch(compact). CC: orchestrator run_role. Path: CompactBatchResponse (findings) + ExaminationReport (acks) → BatchAssembler → BatchReport. Cfg: audit.response_mode=compact (job override). Auth: unchanged pipeline. State: findings/coverage/structured_events. API: standard findings+coverage. UI: standard views. RT: TestCR105. E2E: fixture audit persists findings+acks. Lim: heavy narrative fields optional in compact mode.
4. **Structured-output recovery** — coderaven/ai/structured.py. EP: request_structured. CC: analyze_batch/verifier. Path: parse→schema→semantic→targeted corrections→bounded retries. Cfg: max_attempts. Auth: unchanged. State: structured_events (first_pass/recovered/failed, extra tokens). API: /api/jobs/{id}/structured-reliability. UI: Intelligence Hub. RT: phase-3 suite. E2E: recovery visible in events. Lim: live-model success-rate target pending.
5. **Finding evidence validation** — coderaven/audit/filtering.py (evidence_requirement). EP: engine._prefilter. CC: _stage_verification. Path: severity filter → pipeline(location→evidence→malformed→duplicate→priority). Cfg: audit.verification_budget. Auth: n/a (deterministic). State: checkpoint prefilter decisions. API: /api/findings/{id}/provenance. UI: Provenance view. RT: phase-4 suite. E2E: audit events publish decisions. Lim: none known.
6. **Staged pre-verification filtering** — same module. EP: _stage_verification → _prefilter. CC: engine. Path: auditable non-destructive exclusion; budget deferral keeps findings visible. State: checkpoint + events. RT: phase-4 suite. E2E: audit logs. Lim: deferred findings skip AI verification by design.
7. **Enhanced deduplication** — coderaven/audit/findings.py + engine._stage_dedup. EP: STAGES dedup. Path: exact-key OR family-compatible+overlap+similarity merge; finding_merges provenance. RT: cr_repairs11 suite. E2E: merge provenance endpoint. Lim: cross-language title similarity thresholds conservative.
8. **Focused verification** — coderaven/verification/investigation.py. EP: verifier._ai_verify. Path: build_investigation_pack → focused prompt. State: verification_json. RT: phase-5 suite. Lim: pack bounded to indexed symbols/deps.
9. **Adversarial critique** — verifier.py VERIFIER_TASK checklist + de-anchored claim. RT: phase-5 suite. Lim: live-model precision gain pending.
10. **Verification caching** — verifier._cache_key/_lookup/_store + verification_cache. Path: verify_finding → cache → skip AI when identical. RT: phase-5 suite. Lim: cache key binds file+manifest+criteria+model.
11. **Repository graph** — coderaven/repo/graph.py. EP: snapshot._extract_graph → GraphBuilder.build (incremental). State: repo_graph_edges + graph_state. API: /api/snapshots/{id}/graph, /callers. UI: Relationship Graph view. RT: phase-6 suite. E2E: browser graph render. Lim: approximate; certainty labels mandatory.
12. **FTS5/BM25 retrieval** — coderaven/repo/retrieval.py. EP: SourceRetriever.search. Path: FTS5 bm25 + symbol + graph channels → RRF. State: source_fts_{snapshot}. API: /retrieve. UI: Retrieval Diagnostics. RT: phase-6 suite. E2E: browser retrieval delivery. Lim: LIKE fallback when FTS5 unavailable.
13. **Graph-assisted context selection** — retrieval.build_focused_context. EP: orchestrator.run_role per batch. Cfg: audit.retrieval_context + job override + token budget. State: role stats retrieval. RT: TestCR108. E2E: cross-file evidence in real request. Lim: retrieval ≠ examination (enforced).
14. **Bounded investigative follow-ups** — coderaven/repo/investigate.py. EP: orchestrator auto-investigation + POST /investigate. Cfg: audit.investigation_budget. Auth: snapshot-validated read-only. State: interface history + events. API/UI: investigate view. RT: phase-6 + TestCR108. E2E: browser console run. Lim: 8 operations only.
15. **Adaptive agent planning** — profiles.resolve_profile/production_plan. EP: engine._stage_ai_analysis. State: checkpoint adaptive_plan. API: /api/jobs/{id}/plan. UI: Intelligence Hub. RT: TestCR106. E2E: plan visible for fixture audit. Lim: risk signals = languages+routes+models today.
16. **Adaptive model routing** — profiles.route_task_for_agent + manager allowed_models. EP: Agent (task classification) → manager.chat(model_override). Auth: engine pre-declares same-provider models in inference_context; undeclared switch refused. State: meta.routing in structured events/meta. RT: compact e2e ack routed to classification model. Lim: classification-only; no cross-provider routing by design.
17. **Review profiles** — profiles.PROFILES. EP: resolve_profile (job cfg > operator cfg > mode default). API: /api/profiles. UI: Intelligence Hub. RT: TestCR106. Lim: intelligent_audit is explicit-only (never a silent downgrade).
18. **Agent contribution metrics** — profiles.agent_contribution. EP: /api/jobs/{id}/agent-contribution. UI: Intelligence Hub. RT: phase-7 suite. Lim: reflects recorded runs only.
19. **Structured patch generation** — audit/patch_edits.py + repair.py. EP: RepairEngine.propose (audit.patch_mode). State: patches.patch_strategy + patch_hash. RT: TestCR107 (real propose+apply). E2E: full workflow incl. approval+staging. Lim: strict matching (diagnostic-only whitespace hints).
20. **Stable historical comparison** — audit/historical.py. EP: engine._stage_historical. State: checkpoint historical. API: /api/jobs/{id}/historical. UI: Intelligence Hub. RT: TestCR114. Lim: pre-1.1.0 findings fingerprint-less → conservative.
21. **Incremental review** — snapshot reuse (manifest hash) + graph incremental extraction + historical classification. RT: phase-6 (graph reuse) + TestCR114. Lim: full job-level incremental review planning remains roadmap (ablation arm exists).
22. **Expanded benchmark corpus** — corpus_expanded.py. EP: run_benchmark(corpus="expanded"). State: benchmark_case_results + manifests. RT: phase-2 + TestCR110. Lim: synthetic; not equivalent to a secret external benchmark.
23. **Benchmark resume** — runner.run_id + benchmark_runs + resume validation. RT: TestCR113. Lim: standalone track functions retain legacy id generation (documented).
24. **Real-world benchmark adapter** — external_adapters.py (ReviewBench, MIT, pinned commit). RT: phase-2 suite. Lim: operator supplies manifest; no dataset redistribution.
25. **Comparative evaluation** — comparison.py. EP: compare_runs/compare_trials. API/UI: benchmark compare panel. RT: TestCR112. Lim: conservative significance heuristic.
26. **Genuine ablation experiments** — scripts/ablation.py + runner overrides. API/UI: /api/ablations + Benchmarks view. RT: TestCR111. E2E: fixture-executor arms. Lim: AI arms pending live inference.
27. **Dashboard integration** — web/js/views3.js + main.js NAV + index.html. EP: Intelligence Hub, Relationship Graph, Retrieval Diagnostics, Focused Investigation, Benchmarks & Ablations, Finding Provenance. Path: fetch() → production endpoints → esc()-rendered. E2E: agent-browser run (nav 25 items, profiles/plan/benchmarks/graph/retrieval/provenance render live data, zero page errors). Lim: SSE live-audit panels unchanged (pre-existing).


## 1.1.3 — CR-124…CR-131 (benchmark experimental integrity)

| CR | Summary | Status |
|---|---|---|
| CR-124 | every ablation trial qualified; rejected trials excluded from aggregates with reasons; minimum-trial policy; activation evidence required | repaired |
| CR-125 | within-group + between-group validation boundaries; declared variables fixed within groups; identical arms refuse capability claims | repaired |
| CR-126 | equivalence matrix routed through the single authoritative validator; API guard strips unqualified improvements | repaired |
| CR-127 | observed containment from execution records (migration 35); requested/required/available/attempted/observed/refused/failed/nonapplicable separated | repaired |
| CR-128 | manifest-driven patch evaluation: identical bound findings, disposable application, behavioral validation, hash = identity | repaired |
| CR-129 | experiment-specific measurement contracts; no manufactured recall | repaired |
| CR-130 | production sync runner (no tests.conftest); shared incremental manifest; content-hash corpus identity | repaired |
| CR-131 | normalized retrieval switches (explicit false/true/unspecified/unsupported); requested vs executed recorded separately | repaired |

Architectural: single authoritative qualification implementation
(coderaven/benchmarks/qualification.py) consumed by all comparison,
matrix, trial, ablation, reporting, API and CLI paths.


---

# 1.1.6 additions (Z.ai repair cycle)

Trace key as above. New/changed production paths in 1.1.6:

5. **Timeout policy** — coderaven/ai/{base,ollama,openai_compat,manager}.py. EP: manager.chat. CC: every inference caller. Path: provider maps deadline expiry → ProviderTimeoutError; chat refuses retry on timeout (connect errors still retry); reconcile records kind='timeout'. Cfg: provider timeout (600 s, unchanged). Auth: unchanged. State: token_usage_log.kind/job_id. API: /api/audits/{id}/inference. UI: inference diagnostics panel. RT: TestTimeoutIsNotRetriedAsOutage. E2E: live drill pending. Lim: no per-request GPU traces.
6. **Per-batch failure recovery** — coderaven/agents/orchestrator.py. EP: run_role. CC: engine ai_analysis. Path: per-batch catch → failed_items via checkpoint_cb → continue; failed-inference budget (audit.failed_inference_budget_sec) stops hopeless queues with disclosure event. State: checkpoint work_state. RT: TestFailedBatchDoesNotKillQueue. E2E: live drill pending.
7. **Live stage/progress** — coderaven/audit/engine.py + web/js. EP: run_job. Path: stage+floor written before handler; batch-start increments; 4 s active-card poll. State: jobs.stage/progress. API: /api/audits (unchanged shape). UI: Active Audits, audit detail. RT: TestLiveStageProgress. E2E: live drill pending.
8. **Batch time budget** — orchestrator.run_role. Path: prefill budget = (timeout − max_output/gen_rate − margin) × prefill_rate, capped by context budget; event discloses arithmetic; measured rate updates after successful batches. Cfg: batch_time_margin_sec, assumed_gen_tok_s, assumed_prefill_tok_s. RT: TestInferenceReliability. Lim: conservative 8 tok/s until measured.
9. **Classification taxonomy** — coderaven/audit/classification.py. EP: engine._stage_static_analysis ingest. Path: rule maps → status informational/tool_warning vs suspected_defect; severity floor; prefilter/verification exclusion. State: findings.status. UI: presentation informational tier. RT: TestStyleVsDefectClassification.
10. **Evidence gutter normalization** — verifier.deterministic_checks. Path: analyzer-origin evidence strips '^\s*\d+\s?' gutters pre-CR-025; AI-origin unchanged strict. RT: TestEvidenceGutter.
11. **Job-level review profile** — api/routes_audits.CreateAuditRequest.review_profile + agents/profiles.resolve_profile. Path: job override honored; YAML intelligent_audit refused for comprehensive modes; production_plan discloses refusals. RT: TestProfileDowngradeGuard.
12. **Ingest default HEAD** — repo/ingest.py ingest_git. Path: clone default checkout; branch/tag via --branch; commit detaches. RT: TestGitImportDefaultHead. E2E: live import pending.
