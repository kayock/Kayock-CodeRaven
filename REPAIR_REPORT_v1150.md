# REPAIR_REPORT_v1150.md — remaining experimental-integrity defects (1.1.5)

Architectural principle preserved: ONE authoritative qualification system
(`coderaven/benchmarks/qualification.py`) and the established production
workflows. 1.1.5 repairs three confirmed defects found during Station
inspection of 1.1.4. No new features or alternative qualification
implementations.

| ID | Severity | Root cause | Affected source | Production call chain | Reproduction evidence | Implemented correction | Negative regression | Positive regression | Final status | Remaining limitations |
|---|---|---|---|---|---|---|---|---|---|---|
| CR-139 | High | Behavioral regression used junit **failure counts**. A newly failing test identity could be concealed when an unrelated failure was corrected and the count stayed the same | `scripts/ablation.py` (`_run_behavioral_oracle`, `_evaluate_patch_side`) | run_ablation → production RepairEngine apply → before/after oracle | Station inspection of 1.1.4: equal `failed_tests` with a new identity was not credited as a regression | Parse failing junit **identities** (`classname::name`). `_is_behavioral_regression` is true iff after identities − before identities is nonempty. Counts remain diagnostic only | `test_new_failing_identity_not_concealed_by_count`; `test_identity_regression_through_production_workflow` (repair_rate 0, regression_rate 1 with equal counts) | genuine-repair path still credits only failed-before/passed-after | repaired | Identities require parseable junit; unparseable oracles stay unresolved rather than falling back to counts |
| CR-140 | High | Specialized provenance left `model_quantization`, `review_profile` and `containment_tier` as None even when the actual config/endpoint/executions supplied them. Missing evidence could still reach later consumers | `scripts/ablation.py` (`_specialized_provenance`); `coderaven/benchmarks/runner.py` (`_probe_model_digest`); `qualify_trial` | specialized evaluators → qualify_trial → qualify_experiment | Station inspection: `_specialized_provenance` initialized the three fields to None; incremental evaluator overwrote review_profile with None when the job config omitted it | Populate quantization from the existing Ollama digest probe (`details.quantization_level`); review profile from overrides or `config.audit.review_profile`; containment from `config.testing.sandbox` and oracle sandbox levels. `qualify_trial` refuses specialized trials missing any of the three | `test_missing_quantization_rejects_specialized_trial`; `test_missing_review_profile_rejects_specialized_trial`; `test_missing_containment_rejects_specialized_trial` | `test_specialized_provenance_records_available_evidence`; `test_complete_specialized_trial_accepted` | repaired | Backends that do not report quantization still record None and cannot establish a definitive specialized qualification (honest) |
| CR-141 | High | `_normalized_config` compared only keys present on **both** records. A configuration field on one record only was ignored | `coderaven/benchmarks/qualification.py` (`_normalized_config`) | equivalence_check (within-group and between-group) | Station inspection of the BOTH-records intersection; `test_new_config_field_cannot_bypass` only covered two-sided values | Union of non-null effective-config keys. A one-sided field is an unexplained difference and is refused | `test_one_sided_config_field_is_unexplained_difference` | existing complete-config tests remain green | repaired | Nested identity/diagnostic maps stay in `_NON_CONFIG_KEYS` (activation, analyzers, execution tier have their own branches) |

## Also corrected on the production provenance path

- `_probe_model_digest` now records `model_quantization` when the endpoint reports it.
- Benchmark `build_provenance` receives requested `containment_tier` and copies digest/quantization from the effective config when present.

## Version

Application, API, frontend fallback, VERSION file and packaging: **1.1.5**.
