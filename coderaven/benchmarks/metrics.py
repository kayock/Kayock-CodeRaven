"""Benchmark metrics with exact formulas and denominator definitions
(1.1.0 Phase 2.3).

Every metric documents WHAT it measures, its EXACT formula, and its
denominator. A metric whose inputs are unavailable remains ``None`` —
undefined metrics are never replaced by zero or a guess.

Distinctions this module enforces:
- ``lint_observations``: analyzer/linter claims that do not reach the defect
  decision level are counted separately and never silently folded into
  false positives.
- ``unmatched_findings``: non-info claims that match no ground-truth defect.
  On complete ground truth these are false positives; on INCOMPLETE ground
  truth they are ``unresolvable`` and are excluded from precision penalties.
- ``adjudicated_false_positives``: only human adjudication (finding status
  ``false_positive`` recorded with authority + justification) converts an
  unmatched finding into an adjudicated false positive.

All functions are pure and side-effect free.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class MetricInputs:
    """Everything a metric computation may consume. Missing inputs stay None.

    Attributes and their provenance:
      ground_truth_count    -- number of seeded defects in the case/corpus
      matched_count         -- distinct ground-truth defects matched (union
                               semantics, CR-094)
      claims_total          -- non-info findings reported
      false_positives       -- unmatched claims under COMPLETE ground truth
      unresolvable          -- unmatched claims when ground truth is incomplete
      lint_observations     -- info-severity or tool-observation entries
      duplicates            -- claims compatible with an already-matched defect
      duplicated_claims     -- claims_total minus unique claim identities
      correctly_localized   -- matched defects whose reported location falls
                               inside the seeded source range
      verification          -- output of scoring.score_verification
      structured_attempts   -- total structured-output requests
      structured_first_pass -- requests valid on the first attempt
      structured_recovered  -- requests valid after bounded recovery
      structured_invalid    -- requests never valid
      cases_intended        -- corpus cases the run intended to execute
      cases_completed       -- cases that completed with a valid score
      clean_claims          -- non-info claims on genuinely-clean controls
      clean_full_scan_cases -- clean controls where every analyzer completed
      clean_claims_full     -- claims on full-scan clean controls only
      loc_total             -- total lines of code audited (denominator for
                               false alarms per KLOC)
      patches_proposed      -- patch proposals generated
      patches_valid         -- proposals that passed validation
      patches_applied       -- patches actually applied to staging
      patches_behavioral    -- patches verified behaviorally correct
      tokens_in / tokens_out-- token consumption
      runtime_sec           -- wall-clock runtime
      peak_memory_mb        -- peak resident memory when measurable
    """
    ground_truth_count: int | None = None
    matched_count: int | None = None
    claims_total: int | None = None
    false_positives: int | None = None
    unresolvable: int | None = None
    lint_observations: int | None = None
    duplicates: int | None = None
    duplicated_claims: int | None = None
    correctly_localized: int | None = None
    verification: dict | None = None
    structured_attempts: int | None = None
    structured_first_pass: int | None = None
    structured_recovered: int | None = None
    structured_invalid: int | None = None
    cases_intended: int | None = None
    cases_completed: int | None = None
    clean_claims: int | None = None
    clean_full_scan_cases: int | None = None
    clean_claims_full: int | None = None
    loc_total: int | None = None
    patches_proposed: int | None = None
    patches_valid: int | None = None
    patches_applied: int | None = None
    patches_behavioral: int | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    runtime_sec: float | None = None
    peak_memory_mb: float | None = None
    notes: list[str] = field(default_factory=list)


def _ratio(numerator, denominator):
    """Exact ratio; None when the denominator is missing or zero — an
    undefined metric is never replaced by 0.0."""
    if numerator is None or not denominator:
        return None
    return numerator / denominator


def compute_metrics(inp: MetricInputs) -> dict:
    """Compute every defined metric with its formula and denominator."""
    m: dict[str, object] = {}

    def define(name, value, formula, denominator):
        m[name] = {"value": value, "formula": formula,
                   "denominator": denominator, "defined": value is not None}

    # -- detection ---------------------------------------------------------
    define("seeded_defect_recall", _ratio(inp.matched_count, inp.ground_truth_count),
           "matched_count / ground_truth_count", "seeded ground-truth defects")
    define("strict_precision",
           _ratio(inp.matched_count,
                  (inp.matched_count or 0) + inp.false_positives
                  if inp.false_positives is not None else None),
           "matched / (matched + false_positives)",
           "matched + false positives (COMPLETE ground truth only)")
    define("adjudicated_precision",
           _ratio(inp.matched_count,
                  (inp.matched_count or 0) + (inp.false_positives or 0)
                  + (inp.unresolvable or 0)
                  if inp.false_positives is not None else None),
           "matched / (matched + false_positives + unresolvable)",
           "all unmatched claims adjudicated false under incomplete ground truth")
    define("false_positive_count", inp.false_positives,
           "unmatched non-info claims on complete ground truth", "constant 1")
    define("false_positive_rate_on_claims",
           _ratio(inp.false_positives, inp.claims_total),
           "false_positives / claims_total", "all non-info claims")
    # IR-016 (1.1.17): the clean-control false-alarm RATE divides by the
    # number of controls — 1.1.16 divided by the constant 1, which made a
    # raw claim COUNT masquerade as a rate and could not be compared
    # across differently-sized control sets.
    clean_full = inp.clean_claims_full if inp.clean_full_scan_cases else None
    define("false_positive_rate_clean_controls",
           _ratio(clean_full, inp.clean_full_scan_cases or None),
           "claims_on_full_scan_clean_controls / clean_full_scan_cases",
           "clean controls with FULL analyzer scans (CR-098)")
    if inp.clean_full_scan_cases:
        fp_per_kloc_clean = _ratio(inp.clean_claims_full,
                                   inp.clean_full_scan_cases)
        define("false_alarms_per_clean_control", fp_per_kloc_clean,
               "clean_claims_full / clean_full_scan_cases",
               "full-scan clean controls")
    else:
        define("false_alarms_per_clean_control", None,
               "clean_claims_full / clean_full_scan_cases",
               "full-scan clean controls (none completed — undefined)")
    define("false_alarms_per_kloc", _ratio(inp.false_positives, inp.loc_total / 1000.0
                                           if inp.loc_total else None),
           "false_positives / (loc_total / 1000)", "thousands of lines audited")
    tp = inp.matched_count
    fp = inp.false_positives
    total = inp.ground_truth_count
    f1 = None
    if tp is not None and fp is not None and total is not None:
        fn = max(0, total - tp)
        f1 = _ratio(2 * tp, 2 * tp + fp + fn)
    define("f1", f1,
           "2*matched / (2*matched + false_positives + false_negatives)",
           "2*matched + false positives + false negatives")
    define("duplicate_finding_rate",
           _ratio(inp.duplicates, inp.claims_total),
           "duplicates / claims_total", "all non-info claims")
    define("source_localization_accuracy",
           _ratio(inp.correctly_localized, inp.matched_count),
           "correctly_localized / matched_count", "matched defects with a location")

    # -- verification (CR-097 semantics) ------------------------------------
    v = inp.verification or {}
    graded = (v.get("correct") or 0) + (v.get("incorrect") or 0)
    define("verification_correctness", _ratio(v.get("correct"), graded),
           "correct_decisions / (correct + incorrect decisions)",
           "graded verification decisions only (abstentions excluded)")
    define("verification_abstention_rate",
           _ratio(v.get("abstentions"),
                  (v.get("decisions_total") or 0) + (v.get("abstentions") or 0)),
           "abstentions / (decisions + abstentions)",
           "all verification engagements")
    define("unresolved_findings", v.get("unresolved"),
           "count of findings never brought to a graded decision", "constant 1")

    # -- structured output reliability -------------------------------------
    define("first_pass_structured_success",
           _ratio(inp.structured_first_pass, inp.structured_attempts),
           "first_pass_valid / attempts", "structured-output requests")
    define("structured_output_recovery_success",
           _ratio(inp.structured_recovered,
                  (inp.structured_attempts or 0) - (inp.structured_first_pass or 0)
                  if inp.structured_attempts is not None and inp.structured_first_pass is not None else None),
           "recovered / (attempts - first_pass)", "failed first attempts")
    define("invalid_response_rate",
           _ratio(inp.structured_invalid, inp.structured_attempts),
           "invalid / attempts", "structured-output requests")

    # -- completeness -------------------------------------------------------
    define("benchmark_completion_rate",
           _ratio(inp.cases_completed, inp.cases_intended),
           "cases_completed / cases_intended", "intended corpus cases")
    define("incomplete_cases",
           (inp.cases_intended - inp.cases_completed)
           if (inp.cases_intended is not None and inp.cases_completed is not None)
           else None,
           "cases_intended - cases_completed", "intended corpus cases")

    # -- patches ------------------------------------------------------------
    define("patch_proposal_validity", _ratio(inp.patches_valid, inp.patches_proposed),
           "patches_valid / patches_proposed", "proposals generated")
    define("patch_application_success", _ratio(inp.patches_applied, inp.patches_proposed),
           "patches_applied / patches_proposed", "proposals generated")
    define("patch_behavioral_correctness",
           _ratio(inp.patches_behavioral, inp.patches_applied),
           "patches_behavioral / patches_applied", "patches actually applied")

    # -- cost ---------------------------------------------------------------
    define("token_consumption_in", inp.tokens_in, "reported input tokens", "constant 1")
    define("token_consumption_out", inp.tokens_out, "reported completion tokens", "constant 1")
    define("runtime_seconds", inp.runtime_sec, "wall-clock", "constant 1")
    define("peak_memory_mb", inp.peak_memory_mb, "peak RSS when measurable", "constant 1")

    m["lint_observations_note"] = (
        "lint_observations are reported separately and are NOT counted as "
        "false positives; unmatched findings on incomplete ground truth are "
        "'unresolvable', not false.")
    m["inputs_used"] = {k: getattr(inp, k) for k in
                        ("ground_truth_count", "matched_count", "claims_total",
                         "false_positives", "unresolvable", "loc_total")
                        if getattr(inp, k) is not None}
    return m


def aggregate_metrics(per_case: list[dict]) -> dict:
    """Macro mean for ratios, sum for counts/costs, max for peak memory.

    Micro recall pools the underlying matched and seeded counts. Unknown
    contributing values propagate instead of substituting zeros.
    """
    if not per_case:
        return {}
    out: dict[str, object] = {}
    for name, first in per_case[0].items():
        if not isinstance(first, dict) or "value" not in first:
            continue
        values = [case.get(name, {}).get("value") for case in per_case]
        if not all(isinstance(value, (int, float)) for value in values):
            out[name] = None
        elif name == "peak_memory_mb":
            out[name] = max(values)
        elif "/" in first.get("formula", ""):
            out[name] = sum(values) / len(values)
        else:
            out[name] = sum(values)

    inputs = [case.get("inputs_used", {}) for case in per_case]
    matched = [item.get("matched_count") for item in inputs]
    seeded = [item.get("ground_truth_count") for item in inputs]
    out["micro_seeded_defect_recall"] = (
        _ratio(sum(matched), sum(seeded))
        if all(value is not None for value in matched + seeded) else None)
    return out
