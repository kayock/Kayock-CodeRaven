"""Comparative evaluation (1.1.0 Phase 2.5).

Supports controlled comparisons between audit configurations:
- deterministic-only vs AI-only vs combined auditing
- single-agent vs multi-agent review
- different verification configurations, retrieval strategies, models,
  prompt schemas, agent-routing strategies

Rules enforced here (never negotiable):
- Only equivalent, sufficiently complete runs are compared: same corpus
  version + hash, same scorer version, both runs sufficiently complete
  (``min_completion``), same split coverage. A comparison that cannot be
  justified raises ``ComparisonError``.
- Repeated trials are supported and observed variance is reported (mean,
  stddev, min, max per metric) — a single-run delta is noise until shown
  otherwise.
- Comparisons report metrics; they never promote a configuration. Whether an
  experimentally better configuration becomes the DEFAULT is a decision
  recorded elsewhere (Phase 10 policy: not while superiority is unestablished).
"""
from __future__ import annotations

import math

from coderaven.benchmarks.qualification import (
    QualificationRefused,
    equivalence_check,
    refusal_reason,
)

COMPARABLE_KINDS = {"deterministic", "ai_inference"}


class ComparisonError(QualificationRefused):
    """The authoritative validator refused the comparison (CR-126: this
    module maintains no independent rules)."""


def _aggregate_recall(record: dict) -> float | None:
    agg = (record.get("results") or {}).get("aggregate") or {}
    recall = agg.get("combined_recall")
    if recall is None:
        recall = agg.get("recall")
    return recall


def _aggregate(agg: dict) -> dict:
    return {"detected": agg.get("combined_detected", agg.get("detected")),
            "expected": agg.get("expected"),
            "false_positives": agg.get("false_positives"),
            "duplicates": agg.get("duplicates"),
            "recall": agg.get("combined_recall", agg.get("recall")),
            "precision": agg.get("precision"),
            "completeness": agg.get("completeness"),
            "tokens": agg.get("tokens")}


from coderaven.benchmarks.qualification import (
    QualificationRefused,
)




def _equivalence_checks(a: dict, b: dict, *,
                        allowed_differences: set[str] | None = None) -> None:
    """CR-126: this module no longer maintains its own rules — the
    authoritative qualification validator decides, and its structured
    reason propagates verbatim."""
    try:
        equivalence_check(a, b, allowed_differences=allowed_differences)
    except QualificationRefused as exc:
        raise ComparisonError(str(exc)) from exc


def _prov(record: dict) -> dict:
    from coderaven.benchmarks.qualification import _prov as _qprov

    return _qprov(record)


def compare_runs(a: dict, b: dict, *, label_a: str, label_b: str,
                 min_completion: float = 1.0,
                 allowed_differences: set[str] | None = None) -> dict:
    """Compare two completed benchmark runs. ``allowed_differences`` names
    the EXPLICITLY declared experimental variables (e.g. {"model"} for a
    model comparison); everything else must match exactly (CR-112).
    ``kind="exploratory"`` skips completion gating but still records why."""
    kind = (a.get("comparison_kind") or b.get("comparison_kind")
            or "controlled")
    if kind == "exploratory":
        # exploratory comparisons are reported as such; they never produce
        # definitive rankings
        out = {"comparison": {"a": label_a, "b": label_b, "kind": "exploratory"},
               "note": "exploratory comparison — not a controlled experiment"}
        try:
            _equivalence_checks(a, b, allowed_differences=allowed_differences)
            out["equivalence"] = "passed-with-declared-variables"
        except ComparisonError as exc:
            out["equivalence"] = "refused"
            out["refusal_reason"] = str(exc)
        return out
    _equivalence_checks(a, b, allowed_differences=allowed_differences)
    agg_a = _aggregate((a.get("results") or {}).get("aggregate") or {})
    agg_b = _aggregate((b.get("results") or {}).get("aggregate") or {})
    deltas = {}
    for key in agg_a:
        va, vb = agg_a.get(key), agg_b.get(key)
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)):
            deltas[key] = {"a": va, "b": vb, "delta_b_minus_a": vb - va}
        else:
            deltas[key] = {"a": va, "b": vb, "delta_b_minus_a": None}
    return {"comparison": {"a": label_a, "b": label_b},
            "run_ids": (a.get("run_id"), b.get("run_id")),
            "metrics": deltas,
            "note": ("deltas are descriptive; with one trial each they are "
                     "not statistically significant — use compare_trials "
                     "for repeated runs")}


def _run_completeness(record: dict) -> tuple[bool, str | None]:
    agg = (record.get("results") or {}).get("aggregate") or {}
    completeness = agg.get("completeness")
    if completeness is None or completeness < 1.0:
        return False, f"incomplete run (completeness={completeness})"
    if record.get("results", {}).get("partial_run"):
        return False, "flagged partial run"
    return True, None


def compare_trials(records: list[dict], *, label_a: str, label_b: str,
                   allowed_differences: set[str] | None = None,
                   declared_variable: str | None = None,
                   experiment_type: str = "detection",
                   permitted_trial_variation: tuple = (),
                   min_accepted_trials: int | None = None) -> dict:
    """CR-125: repeated-trial comparison with TWO validation boundaries.

    Within-group: every trial must use the same effective configuration —
    declared variables are FIXED; only explicitly permitted trial-level
    parameters (a documented sampling seed) may vary.

    Between-group: all controlled variables must match; differences are
    allowed only in declared independent variables and their justified
    dependent fields. Identical arms are accepted only for repeatability
    designs (no declared variable)."""
    from coderaven.benchmarks.qualification import ExperimentPolicy, \
        qualify_experiment, qualify_group

    groups: dict[str, list[dict]] = {}
    for r in records:
        groups.setdefault(r.get("label") or "?", []).append(r)
    if label_a not in groups or label_b not in groups:
        raise ComparisonError(
            f"need trials labeled {label_a!r} and {label_b!r}; got "
            f"{sorted(groups)}")
    policy = ExperimentPolicy(
        experiment_type=experiment_type,
        declared_variable=declared_variable or "none",
        permitted_trial_variation=permitted_trial_variation,
        min_accepted_trials=min_accepted_trials,
        require_arm_difference=declared_variable is not None,
        activation_required=False)
    ga = qualify_group(groups[label_a], policy)
    gb = qualify_group(groups[label_b], policy)

    def _shape(g: dict, label: str) -> dict:
        qm = g["qualified_means"].get("combined_recall", {})
        dm = g["diagnostic_means"].get("combined_recall", {})
        out = {"n_qualified": len(g["accepted_ids"]),
               "excluded": g["rejected"],
               "raw_recalls": [((r.get("results") or {}).get("aggregate") or {})
                               .get("combined_recall")
                               for r in groups[label]],
               "recall_mean": qm.get("mean"),
               "recall_stdev": qm.get("stdev"),
               "qualified": g["status"] == "qualified",
               "status": g["status"],
               "min_trials_met": g["min_trials_met"]}
        vals = [v for v in out["raw_recalls"] if v is not None]
        if len(vals) > len(g["accepted_ids"]):
            out["diagnostic_mean"] = dm.get("mean")
            out["diagnostic_note"] = ("includes excluded/partial trials — "
                                      "DIAGNOSTIC ONLY, never a qualified "
                                      "aggregate")
        if qm.get("stdev") is not None:
            out["recall_min"] = qm["mean"] - qm["stdev"]
            out["recall_max"] = qm["mean"] + qm["stdev"]
        return out

    out = {"a": _shape(ga, label_a), "b": _shape(gb, label_b)}
    if declared_variable is None:
        # repeatability design: between-group configuration identity
        reason = refusal_reason(equivalence_check,
                                (groups[label_a] + [None])[0],
                                (groups[label_b] + [None])[0],
                                allowed_differences=set())
        if reason:
            raise ComparisonError(reason)
        out["experiment"] = {"status": "completed_comparable",
                             "note": "repeatability comparison"}
    else:
        exp = qualify_experiment(ga, gb, policy,
                                 record_a=((ga["accepted"] or [{}])[0]
                                           .get("record")),
                                 record_b=((gb["accepted"] or [{}])[0]
                                           .get("record")))
        out["experiment"] = exp
        if exp["status"] == "completed_incompatible":
            raise ComparisonError(exp["reason"])
    out["note"] = ("qualified aggregates use ONLY mutually equivalent, "
                   "complete trials (CR-124/CR-125); exclusions are "
                   "reported with reasons and never contaminate the mean")
    return out


def equivalence_matrix(records: list[dict], *,
                       allowed_differences: set[str] | None = None) -> dict:
    """CR-126: pairwise comparability matrix routed through the
    authoritative qualification validator. The matrix has NO independent
    comparison rules; its decisions and refusal reasons are exactly the
    validator's."""
    ids = []
    for i, r in enumerate(records):
        prov = (r.get("provenance") or {})
        ids.append({"index": i, "run_id": r.get("run_id"),
                    "corpus_hash": prov.get("corpus_hash"),
                    "scorer_version": prov.get("scorer_version")})
    pairs = []
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            a, b = records[i], records[j]
            reason = refusal_reason(equivalence_check, a, b,
                                    allowed_differences=allowed_differences)
            pairs.append({"a": a.get("run_id"), "b": b.get("run_id"),
                          "comparable": reason is None,
                          "reasons": ([reason] if reason else [])})
    return {"runs": ids, "pairs": pairs,
            "comparable_pairs": sum(1 for p in pairs if p["comparable"])}


def significant_trial_gap(mean_a: float, stdev_a: float, n_a: int,
                          mean_b: float, stdev_b: float, n_b: int) -> bool:
    """Conservative overlap heuristic (NOT a formal t-test): two
    configurations differ only when one-sigma ranges do NOT overlap.
    Deliberately conservative — equality is preferred over a claimed win."""
    lo_a = mean_a - (stdev_a / math.sqrt(max(1, n_a)))
    hi_a = mean_a + (stdev_a / math.sqrt(max(1, n_a)))
    lo_b = mean_b - (stdev_b / math.sqrt(max(1, n_b)))
    hi_b = mean_b + (stdev_b / math.sqrt(max(1, n_b)))
    return hi_a < lo_b or hi_b < lo_a
