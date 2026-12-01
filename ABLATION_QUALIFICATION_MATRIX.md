# ABLATION_QUALIFICATION_MATRIX.md (1.1.4)

Lifecycle (CR-118): pending → running → {completed_comparable |
completed_incompatible | incomplete | failed | pending_live_model |
unsupported | statistically_insufficient}. `completed_comparable` = both
arms completed AND every trial qualified AND the between-group equivalence
validation PASSED AND the capability-specific ACTIVATION CONTRACTS are
satisfied by OBSERVED execution evidence (CR-133) — only that state
publishes aggregate deltas. Within-group enforcement covers the COMPLETE
normalized effective configuration: every supported switch with its
production default substituted when absent, plus any configuration key
both records carry — new fields cannot bypass enforcement (CR-132).
`execution_tier` uses the honest CR-137 vocabulary (genuine /
protocol_fixture / deterministic_only / mixed / not_applicable / unknown)
derived from trusted execution records; unknown tiers never qualify.
Raw measurements are always preserved for diagnostic inspection; rejected
trials are reported with explicit exclusion reasons and never enter
qualified aggregates, variance or deltas.

## Capability activation contracts (CR-133)

Every experiment declares what OBSERVED evidence establishes the arms'
difference; the authoritative evaluator refuses the capability comparison
without it (raw measurements remain as labelled diagnostics):

| Declared variable | Baseline arm must show | Modified arm must show | Evidence source |
|---|---|---|---|
| constrained_output | constrained_requests == 0 | constrained_requests >= 1 | structured_events (schema-bearing provider requests) |
| response_mode | compact_responses == 0 | compact_responses >= 1 | structured_events schema names |
| retrieval_context | retrieval_sections == 0 | retrieval_sections >= 1 | orchestrator role stats (delivered evidence) |
| graph_context | graph_channel false | graph_channel true | orchestrator retrieval.graph execution |
| review_profile | no persisted adaptive plan | adaptive plan persisted | checkpoint adaptive_plan (planning + role selection) |
| verification_mode | flat mode executed | focused mode executed | checkpoint verification stage data |
| patch_mode | production patch workflow executed >= 1 | workflow executed AND patch_strategies differ | patches rows + production workflow records |
| merge_strategy | legacy merge executed | layered merge executed | checkpoint dedup stage data |
| incremental_review | no incremental scope | incremental scope + historical comparison | checkpoint prepare/historical stage data |

Evidence must be BOUND to the trial's execution (job/snapshot identity);
evidence belonging to an unrelated job is rejected at trial level.

## Measurement contracts (CR-129)

| Contract | Required metrics | Optional metrics | Completion criteria | Activation evidence |
|---|---|---|---|---|
| general_detection | recall (union), precision components, coverage | duplicate findings, structured-output reliability, verification outcomes, token usage, runtime | all corpus cases completed in both arms; ≥ min accepted trials per arm | capability sections recorded per role by the orchestrator |
| patch_generation | proposal_validity, application_success, behavioral_repair_rate | valid_proposal_rate, regression_rate, unresolved_rate, behavioral_tests_executed, oracles_available, defects_demonstrated_before, stale_edits_rejected, runtime | immutable finding manifest bound; every arm ran the PRODUCTION repair workflow (CR-135) with an EXECUTED before/after behavioral oracle where an oracle exists (CR-134); no-oracle outcomes stay unresolved | production workflow records + per-finding oracle outcomes with applied containment tier (hash = identity only, never validity) |
| incremental_review | introduced-defect identification, resolved-defect identification, unchanged-preservation | affected-source coverage, historical-comparison correctness, missed required work, equivalence vs complete review, token usage, runtime | shared manifest with equivalent base/head revisions for both arms; per-arm jobs completed | manifest corpus content-hash ≠ runtime snapshot ids; per-job historical state |

## Qualification matrix

| Experiment | Objective | Baseline (arm A) | Modified (arm B) | Declared variable | Controlled constants | Production entry point | Observable difference | Activation evidence | Regression |
|---|---|---|---|---|---|---|---|---|---|
| constrained_generation | constrained vs prompt-only JSON | constrained_output False | True | constrained_output | COMPLETE normalized config (CR-132), model, sampling, corpus, profile | Agent.analyze_batch → manager.chat | disabled arm transmits NO schema; enabled arm schema-bearing | structured_events.constrained per job (`constrained_requests`; baseline ZERO) | TestCR116 + CR-133 contracts |
| compact_schemas | comprehensive vs narrow contracts | response_mode batch | compact | response_mode | constrained True both arms | analyze_batch compact path | batch: one BatchReport; compact: findings + ack request | compact_responses counts (baseline ZERO) | TestCR105/CR-111 |
| retrieval | sequential vs lexical retrieval | retrieval_context False, graph False | retrieval_context True, graph False | retrieval_context | graph off BOTH arms; profile; model | orchestrator.run_role → SourceRetriever | delivered focused evidence only in arm B | retrieval_sections (baseline ZERO) | TestCR108 + CR-133 |
| repository_graph | lexical-only vs graph-assisted | retrieval_context True, graph_context False | True, True | graph_context | lexical retrieval ON both arms | SourceRetriever include_graph | graph-tagged sections only in arm B | graph_channel flag (baseline false) | TestCR117 graph |
| agent_routing | fixed vs adaptive specialists | review_profile exhaustive_audit | intelligent_audit | review_profile | mode, corpus, model | engine `_stage_ai_analysis` → production_plan | persisted plans differ (scope, agents, reasons) | adaptive_plan persisted only in arm B | TestCR106 |
| adversarial_verification | flat vs focused verification | verification_mode flat | focused | verification_mode | same findings, model, authz | engine `_stage_verification` → verify_finding | flat: plain prompt; focused: pack + critique executed | verification stage mode + operations per arm | TestCR117 verification |
| patch_generation | unified diffs vs edit specs | patch_mode unified_diff | edit_spec | patch_mode | SAME immutable finding manifest (CR-128), corpus, revisions, authorization | `RepairEngine.propose` → authorized `apply` → disposable working copy → behavioral oracle (production workflow only; no alternative engine) | proposal validity / application / EXECUTED-oracle behavioral repair rates per strategy | patch_workflow_executions + differing patch_strategies + oracle records | TestCR128 evolved + TestCR134/135 |
| deduplication | exact-key-only vs layered merge | merge_strategy legacy | layered | merge_strategy | same findings corpus | engine `_stage_dedup` | layered merges family+overlap+similarity; legacy does not | dedup strategy executed per arm (baseline legacy) | TestCR117 dedup |
| incremental_review | full rerun vs changed-only scope | incremental_review absent | True (baseline=base revision) | incremental_review | SAME shared manifest, equivalent base/head revisions both arms (CR-130) | `coderaven.audit.sync` job lifecycle → engine `_stage_prepare` → changed scope → `_stage_historical` | incremental reviews changed paths only + historical comparison runs | incremental scope flag + changed files (baseline none) | TestCR130 + production-import scan |

Genuine-model status: ALL AI-dependent arms are `pending_live_model` in
this build environment (no local endpoint). Fixture-executor runs qualify
the HARNESS only (execution_tier "protocol_fixture" — CR-137 vocabulary;
containment is fixture-simulated and never labelled kernel enforcement).
No improvement is claimed. Every qualified improvement requires the
capability activation contracts above (CR-133): an experiment whose arms
did not observably EXECUTE different capability behavior refuses —
regardless of its measurements.
