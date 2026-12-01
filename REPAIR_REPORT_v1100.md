# REPAIR_REPORT_v1100.md — CR-094…CR-103 (1.1.0 Phase 1)

Every finding from the independent AI research reviews was verified against
the actual v1.0.10 source before repair; each repair ships adversarial
regression tests (tests/test_cr_repairs11.py and phase suites) that FAIL
against the pristine v1.0.10 behavior they replace.

| ID | Verdict | Evidence in v1.0.10 | Repair (1.1.0) |
|---|---|---|---|
| CR-094 combined-recall double counting | CONFIRMED | `benchmarks/runner.py` summed `ai_score.detected + det_score.detected` while expected defects counted once | `benchmarks/scoring.py::combined_case_score` — union of matched ground-truth identities; combined recall ≤ 1.0; `ai_incremental` separate |
| CR-095 missing scoring metadata | CONFIRMED | AI-track query omitted `category`/`origin_tool` used by the matcher; no input schema | query fixed; `validate_ground_truth`/`validate_findings`; invalid inputs → `invalid_scoring` case results, never silent scores |
| CR-096 order-dependent matching | CONFIRMED | greedy first-compatible matcher loses assignable pairs (constructible case, tested) | `scoring.maximum_matching`: deterministic max-cardinality bipartite matching, canonical order, strongest-distance preference |
| CR-097 verification scoring | CONFIRMED | every unmatched finding graded incorrect; no abstentions | `scoring.score_verification`: correct/incorrect decisions, correct abstentions, unresolved, unresolvable (incomplete GT); accuracy over graded decisions only |
| CR-098 misleading analyzer completion | CONFIRMED | unavailable analyzers indistinguishable from completed-missed | `scoring.analyzer_status_accounting` + per-case `scan_state`; clean-control FPs only meaningful on full scans |
| CR-099 incomplete aggregation / no resume | CONFIRMED | interrupted runs lost; failed cases left denominators | migration 29 `benchmark_case_results`; per-case durable persistence at scoring time; `resume_run_id` resume without double scoring; intended/completed/incomplete reported; `partial_run` flag |
| CR-100 invalid clean controls | CONFIRMED | every case — including clean_control — copied `defects.py` (real SQLi, traversal, race) | corpus rebuilt per-case: clean_control / clean_control_hard / false_positive_candidate contain only clean files; ruff+bandit verified zero findings; corpus versioned + hashed |
| CR-101 unstable finding identity | CONFIRMED | dedup_key used 5-line buckets + generated titles | `audit/fingerprint.py`: stable fingerprint (canonical path + symbol + family + rule + normalized evidence); persisted for all findings (migration 29) |
| CR-102 incomplete dedup integration | CONFIRMED | merge discarded originating agents; proximity+similar-title could merge distinct defects | layered conservative merge (exact key OR family-compatible + range-overlap + similar title); `finding_merges` append-only provenance; merged evidence + origins retained |
| CR-103 silent batch truncation | CONFIRMED (compat path) | `build_batches` sliced `groups[:24]` silently | `BatchSet`/`BatchAccounting` with omitted item ids/paths + `complete` flag; `max_batches=None` materializes everything; production work queue unaffected |

No finding was rejected; one refinement: CR-103 affects the documented
compatibility path only — production audits already used the durable work
queue (CR-018), which is unchanged.
