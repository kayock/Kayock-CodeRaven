# MODEL_COMPARISON_GUIDE.md

## How to compare models fairly
1. Pin the corpus: run benchmarks with `corpus="expanded"` and record the
   corpus hash from the run record (automatic via provenance).
2. One variable at a time: same corpus hash, same scorer version, same
   analyzer availability; change only the model (or the capability under
   test).
3. Complete runs only: `comparison.compare_runs` refuses comparisons when
   completeness < 1.0 or the partial_run flag is set, or when provenance
   corpora/scorer versions differ.
4. Repeat: ≥ 3 trials per configuration; `compare_trials` reports
   mean/stdev/min/max; a "win" requires non-overlapping one-sigma ranges
   (`significant_trial_gap`), otherwise the result is "not established".
5. Report honestly: recall, strict precision, false positives, duplicate
   rate, verification correctness, first-pass/recovery structured-output
   rates, tokens, runtime — plus every metric that stayed None.

## Small-model guidance (protocol-level, pending live confirmation)
- Prefer instruction-following coder models for full_repository audits
  (consistent with the 1.0.10 Station finding on phi4-mini).
- Structured reliability: enable provider-native constrained output when the
  capability probe reports support; compact schemas (per-hypothesis,
  examination acknowledgements) exist exactly for the 3B–8B range.
- Route classification/acknowledgement traffic to a smaller configured
  model via `route_task`; keep reasoning on the default model.
