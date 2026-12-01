# EXPERIMENTAL_QUALIFICATION_ARCHITECTURE.md (1.1.4)

## The defect class

CR-112 through CR-131 repeatedly showed the same failure shape:
authoritative validation existed, but a downstream consumer bypassed it,
re-implemented a weaker version of it, or applied it to only part of the
data (first trial only; within-group only; two dimensions instead of
thirteen). 1.1.3 removes the class: **one authoritative qualification
implementation, every consumer routed through it.**

## The authority: coderaven/benchmarks/qualification.py

| Layer | Implementation | Enforced rules |
|---|---|---|
| A. Measurement identity | `build_manifest` | immutable evaluation manifest: corpus identity + content hash (NOT runtime snapshot ids — CR-130), exact case ids, scorer/metric contract, effective inference config, prompt identity, provider/model, analyzer config, execution conditions, repo/snapshot bindings; manifest_hash |
| B. Experimental policy | `ExperimentPolicy` + `EXPERIMENT_CONTRACTS` | experiment type, declared variable, controlled variables, permitted trial-level variation (documented sampling seed only), justified dependent fields (`VARIABLE_DEPENDENT_FIELDS`), required/optional metrics, minimum accepted trials, capability activation requirements, completeness requirements |
| C. Trial qualification | `qualify_trial` | execution completed; required cases completed; required metrics exist (undefined stays undefined); provenance sufficient for equivalence; activation evidence present; execution tier consistent |
| D. Group qualification | `qualify_group` | EVERY trial validated (referent = first ACCEPTED trial); declared variables fixed within the group; accepted and rejected identities preserved; minimum accepted trials enforced; aggregates only from accepted measurements |
| E. Experiment qualification | `qualify_experiment` | between-group equivalence over controlled variables; differences only in declared variables + justified dependent fields; the intended experimental difference must actually exist (identical arms refuse capability claims; repeatability designs exempt); improvements only from qualified aggregates |
| F. Authoritative outcome | structured result | status (QUALIFICATION_STATES), accepted/rejected trial identities, exclusion reasons, effective-config differences, capability activation evidence, missing evidence, qualified measurements, diagnostic-only measurements, applicable improvements, limitations |

## Single equivalence validator

`equivalence_check` is THE validator (the 1.1.2 `EQUIVALENCE_DIMENSIONS`
list moved here). It checks implementation version, corpus hash/version,
scorer, prompt hash, provider/backend/endpoint, model/digest/quantization,
temperature, sampling, context/output limits, review profile, retrieval
strategy, verification config, containment, execution tier, analyzer
identity/availability, case identity, completeness and partial-run flags.
Missing provenance refuses.

CR-132: after the fixed dimensions, the validator compares the COMPLETE
NORMALIZED effective experimental configuration (`_normalized_config`):
every supported switch (`EXPERIMENT_SWITCH_DEFAULTS`, with the production
default substituted when a record omits it) plus every additional
provenance/override key both records carry. A switch that drifts inside a
configuration group is refused; a newly introduced configuration field
cannot silently bypass enforcement.

CR-137: the execution tier is normalized into the honest vocabulary
(`EXECUTION_TIERS`: genuine / protocol_fixture / deterministic_only /
mixed / not_applicable / unknown; legacy labels mapped). A present
mismatch refuses, and an UNKNOWN tier refuses definitively — unknown
execution can never establish a comparison.
`comparison.ComparisonError` subclasses the authority's
`QualificationRefused`, so refusal reasons propagate verbatim.

## Consumers (all verified routed)

| Consumer | Routing | Regression |
|---|---|---|
| Direct comparison (`compare_runs`) | `equivalence_check` (delegated `_equivalence_checks`) | TestCR112/CR-125/CR-126 suites |
| Repeated trials (`compare_trials`) | `qualify_group` ×2 + `qualify_experiment` | TestCR125 two-boundary tests |
| Equivalence matrix (`equivalence_matrix`) | `equivalence_check` per pair, reasons verbatim | test_matrix_matches_authoritative_validator |
| Ablation runner (`scripts/ablation.py::run_ablation`) | manifest → `qualify_group` ×2 → `qualify_experiment` | TestCR124 four-trial regression |
| Specialized evaluators (patch / incremental) | contract-driven records → same qualification path | TestCR128/TestCR129 tests |
| Benchmark reporting / API | `/api/ablations` presents authoritative statuses verbatim; improvements stripped for non-qualified statuses | test_cross_consumer_api_guard |
| Dashboard / CLI | consume the persisted authoritative results JSON (ablation_results.json) | manual + status wording |

Search confirmation: no other aggregation/averaging/comparison/qualification
implementation remains in `coderaven/` or `scripts/` (repository-wide scan
in TestCR130NoTestDependencies).

## Status semantics

`completed_comparable` (and only it) carries a definitive improvement.
`statistically_insufficient` distinguishes "not enough accepted trials"
from a measured negative result. `completed_incompatible` refuses with the
validator's structured reason. Diagnostic statistics are always labelled
and never upgraded by any consumer.

## 1.1.4 additions (CR-132…CR-138)

| Layer | Addition | Enforcement |
|---|---|---|
| B. Policy | `ACTIVATION_CONTRACTS` — capability-specific activation contracts per declared variable (constrained generation, compact schemas, retrieval, repository graph, adaptive orchestration, adversarial verification, patch generation, deduplication, incremental review) | `qualify_experiment` verifies the arms' OBSERVED activation summaries satisfy the baseline ("capability executed ZERO times") and modified ("capability actually executed ≥ n") predicates before ANY improvement is published; identical behavior, zero-execution arms and unbound/unrelated evidence refuse the capability comparison (CR-133) |
| C. Trial | activation binding + identity cross-check | evidence must carry job/snapshot/execution identity and reference THIS trial's job; unrelated-job evidence is rejected (CR-133) |
| C. Trial | complete specialized contracts | patch/incremental trials must carry manifest identity, experiment type and an execution tier derived from trusted records (CR-136) |
| E. Experiment | activation-difference gate | refusal reason names the metric and observed values; raw measurements preserved as labelled diagnostics |
| Runner | `EXECUTION_TIERS` derived from trusted records | deterministic track → deterministic_only; AI track → genuine ONLY when agent inference records exist for the run's jobs, else unknown (CR-137) |
| Runner | `_observe_containment` run-bound | observations query ONLY the current run's jobs (`execution_job_ids`), carry per-analyzer bindings (job/case/status/tier), and the deterministic track reports its actual in-process tier — never registry resolution or unrelated historical records (CR-138) |
| Patch evaluator | production RepairEngine workflow + real oracles | `RepairEngine.propose` → `RepairEngine.apply` (authorized, disposable, integrity-revalidated) → before/after behavioral oracle through the production sandbox (`run_sandboxed`); no `_apply_patch_text` alternative engine exists; cosmetic renames, deletions, valid-but-wrong patches and hash identity never count as repair; no-oracle cases stay unresolved (CR-134/135) |
