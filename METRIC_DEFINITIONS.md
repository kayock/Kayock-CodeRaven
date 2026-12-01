# METRIC_DEFINITIONS.md

Authoritative formulas live in `coderaven/benchmarks/metrics.py`
(`compute_metrics`); every value carries its formula and denominator.
Undefined metrics stay `None` — never zero, never guessed.

- seeded_defect_recall = matched / ground_truth_count (matched = union of
  matched GT identities across tracks, CR-094)
- strict_precision = matched / (matched + false_positives); false positives
  are unmatched non-info claims under COMPLETE ground truth only
- adjudicated_precision additionally counts `unresolvable` unmatched claims
  (incomplete ground truth) in the denominator
- false_positive_rate_on_claims = false_positives / claims_total
- false_alarms_per_kloc = false_positives / (loc_total / 1000)
- false_alarms_per_clean_control = clean_claims_full / clean_full_scan_cases
  (defined ONLY for full analyzer scans, CR-098)
- f1 = 2*matched / (2*matched + false_positives)
- duplicate_finding_rate = duplicates / claims_total
- source_localization_accuracy = correctly_localized / matched
- verification_correctness = correct / (correct + incorrect decisions);
  abstentions and unresolved findings are reported separately (CR-097)
- verification_abstention_rate = abstentions / (decisions + abstentions)
- first_pass_structured_success = first_pass_valid / attempts
- structured_output_recovery_success = recovered / (attempts - first_pass)
- invalid_response_rate = invalid / attempts
- benchmark_completion_rate = cases_completed / cases_intended
- patch_proposal_validity / application_success / behavioral_correctness:
  per Phase 8 denominators (proposals / proposals / applied)
- lint_observations are reported separately and NEVER counted as false
  positives; unmatched findings under incomplete ground truth are
  `unresolvable`, never auto-falsified


## 1.1.1 scoring-integrity correction

Independent audit finding: `maximum_matching` could assign ONE finding to
TWO ground-truth defects (missing used-left invariant), inflating detected
counts (observed: 4 where the honest value is 3 on the v1 corpus).
Repaired; recall/precision are now strictly one-to-one per claim. See
tests/test_cr104_115.py::TestScoringMatcherInvariant.


## 1.1.2 metric-integrity corrections

- One authoritative aggregation (`_aggregate_ai`) for fresh and resumed
  runs; verification abstentions/unresolved/decision counts survive resume.
- Repeated-trial qualified means use ONLY mutually equivalent complete
  trials; exclusions reported with reasons; diagnostic means labelled.
- Comparison equivalence covers effective execution settings; missing
  provenance refuses rather than passing.
- Graph channel is separable from lexical retrieval (`include_graph`), so
  retrieval and graph ablations change one variable each.
- Distinct measurement tracks preserved: AI-only, deterministic-only,
  combined (union), strict seeded precision, adjudicated precision,
  unmatched findings (never auto-classified as false positives),
  verification correctness/abstention, completeness. Combined recall
  cannot exceed 100% (union semantics, CR-109/CR-123 invariant).


## 1.1.3 metric-contract corrections

- Measurement contracts per experiment type (detection / patch /
  incremental) with required, optional and explicitly-undefined metrics.
- Patch experiments measure proposal validity, application success,
  behavioral repair success, regressions, unresolved outcomes, runtime and
  tokens; a stored patch hash establishes identity, never validity.
- Incremental experiments measure changed-scope evidence, historical
  comparison correctness, introduced/resolved detection, preservation,
  affected coverage, missed required work and equivalence with a complete
  review baseline.
- Repeated-trial qualified means use ONLY accepted trials; rejected
  measurements remain available as labelled diagnostics.
- Observed containment is per-operation evidence; a whole-run strong claim
  requires every applicable operation strongly contained.


## 1.1.4 metric-contract corrections

- behavioral_repair_rate counts ONLY findings whose executed behavioral
  oracle FAILED before the patch (defect demonstrated) and PASSES after
  the authorized production application — through the production sandbox,
  with the applied containment tier recorded per execution (CR-134).
  Text disappearance, diffs, hashes, application success and syntax
  validity are NOT repair.
- regression_rate counts patches after which MORE oracle tests fail than
  before (introduced regressions).
- oracles_available / defects_demonstrated_before / unresolved_rate
  expose oracle coverage honestly; cases without an executable oracle
  remain unresolved, never repaired.
- valid_proposal_rate counts proposals carrying the production
  validation-time integrity hash (CR-076) — identity is not validity.
- execution_tier is a recorded classification (genuine / protocol_fixture
  / deterministic_only / mixed / not_applicable / unknown) derived from
  trusted execution records; unknown never qualifies (CR-137).
