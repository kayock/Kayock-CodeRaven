"""CR-124…CR-131: THE authoritative experimental qualification system.

Every consumer — direct benchmark comparisons, repeated-trial comparisons,
the equivalence matrix, the ablation runner, specialized experiment
evaluators, benchmark reporting, the API, the dashboard and the CLI — MUST
route its decision through this module. No competing validation
implementation exists; consumers present the structured qualification
outcome verbatim instead of re-deriving or re-interpreting it.

Structure:

A. Measurement identity   — build_manifest (immutable evaluation manifest)
B. Experimental policy    — ExperimentPolicy (declared variables, contracts,
                            minimum trials, activation requirements)
C. Trial qualification    — qualify_trial (per-trial acceptance)
D. Group qualification    — qualify_group (within-group equivalence)
E. Experiment qualification — qualify_experiment (between-group equivalence)
F. Authoritative outcome  — QualificationResult (structured, authoritative)
"""
from __future__ import annotations

import hashlib
import json
import math
import statistics
from dataclasses import dataclass

# ---------------------------------------------------------------- states
QUALIFICATION_STATES = (
    "pending", "running", "completed_comparable", "completed_incompatible",
    "statistically_insufficient", "incomplete", "failed",
    "pending_live_model", "unsupported",
)

# Terminal states that may carry a DEFINITIVE (qualified) improvement.
QUALIFIED_STATE = "completed_comparable"


class QualificationRefused(Exception):
    """The authoritative evaluator refused the comparison; consumers MUST
    NOT publish a delta. The message is the structured refusal reason."""


# ------------------------------------------- A. equivalence authority
# CR-119/CR-126: the SINGLE equivalence dimension list. Comparison,
# trials, the matrix, ablation and reports all use THIS list.
EQUIVALENCE_DIMENSIONS = [
    ("coderaven_version", "CodeRaven implementation version"),
    ("corpus_hash", "corpus hash"),
    ("corpus_version", "corpus version"),
    ("scorer_version", "scorer version"),
    ("prompt_template_hash", "prompt template hash"),
    ("provider", "provider"),
    ("provider_backend", "provider backend"),
    ("endpoint", "endpoint identity"),
    ("model", "model identity"),
    ("model_digest", "model digest"),
    ("model_quantization", "model quantization"),
    ("temperature", "temperature"),
    ("sampling", "sampling parameters"),
    ("context_length", "context limit"),
    ("output_limit", "output limit"),
    ("review_profile", "review profile"),
    ("retrieval_strategy", "retrieval strategy"),
    ("verification_config", "verification configuration"),
    ("containment_tier", "containment tier"),
    ("execution_tier", "execution tier"),
]

# A declared variable may legitimately drag dependent provenance fields
# with it (e.g. changing the model changes its digest/quantization).
VARIABLE_DEPENDENT_FIELDS = {
    "model": {"model", "model_digest", "model_quantization"},
    "retrieval_context": {"retrieval_strategy"},
    "graph_context": {"retrieval_strategy"},
    "review_profile": {"review_profile"},
    "verification_mode": {"verification_config"},
    "patch_mode": set(),
    "merge_strategy": set(),
    "incremental_review": set(),
    "constrained_output": set(),
    "response_mode": set(),
    "corpus": {"corpus_hash", "corpus_version"},
    "sampling": {"temperature"},
}

# Trial-level variation that a repeated-trial design may permit (a
# documented sampling seed). Anything else differs and is refused.
PERMITTED_TRIAL_VARIATION_FIELDS = {"sampling"}

# ---------------------------------------------------------------- CR-132
# EVERY supported experimental switch, with the PRODUCTION default each
# falls back to when a record omits it (defaults mirror coderaven/config.py
# and the engine/agent defaults). The equivalence validator compares the
# COMPLETE normalized effective configuration — never a hand-maintained
# subset — so a switch that differs inside a configuration group is refused
# and a newly introduced switch cannot silently bypass enforcement (its
# override key joins the comparison automatically).
EXPERIMENT_SWITCH_DEFAULTS: dict[str, object] = {
    "constrained_output": True,          # agents/base.py default
    "response_mode": "batch",            # config.audit.response_mode
    "merge_strategy": "layered",         # config.audit.merge_strategy
    "patch_mode": "edit_spec",           # RepairEngine proposal default
    "incremental_review": False,         # engine prepare-stage default
    "retrieval_context": False,          # config.audit.retrieval_context
    "graph_context": False,              # config.audit.graph_context
    "review_profile": "auto",            # config.audit.review_profile
    "verification_mode": "focused",      # config.audit.verification_mode
}

# ---------------------------------------------------------------- CR-137
# Execution tiers: an HONEST classification of what actually executed,
# derived from trusted execution records (never from configuration
# labels). "unknown" can never establish a definitive measurement.
EXECUTION_TIERS = (
    "genuine",            # real model inference executed and is recorded
    "protocol_fixture",   # protocol-conformant fixture executed the path
    "deterministic_only", # no model involvement by construction
    "mixed",              # some operations genuine, some fixture/deterministic
    "not_applicable",     # the experiment type defines no model execution
    "unknown",            # evidence missing — never a definitive comparison
)

# Legacy labels produced before the CR-137 vocabulary.
_TIER_ALIASES = {
    "fixture": "protocol_fixture",
    "protocol-fixture": "protocol_fixture",
    "real": "genuine",
    "none": "not_applicable",
    "": "unknown",
}


def normalize_execution_tier(value) -> str:
    """CR-137: normalize a recorded tier into the honest vocabulary.
    Missing/unrecognized values become "unknown" — never silently genuine."""
    if value is None:
        return "unknown"
    v = str(value).strip().lower()
    if v in EXECUTION_TIERS:
        return v
    return _TIER_ALIASES.get(v, "unknown")


def _prov(record: dict) -> dict:
    prov = record.get("provenance") or {}
    merged = dict(prov)
    merged.update(prov.get("effective_config") or {})
    # CR-131: declared experimental variables are exposed from the
    # NORMALIZED override map (never by substring-matching a JSON string)
    merged.update(prov.get("experimental_overrides") or {})
    merged.update(record.get("experimental_overrides") or {})
    # CR-137: the record-level tier participates when the provenance does
    # not carry it (specialized evaluators set it at record level)
    if record.get("execution_tier") is not None:
        merged.setdefault("execution_tier", record["execution_tier"])
    # activation evidence doubles as identity for specialized experiments
    act = record.get("results", {}).get("aggregate", {}).get(
        "activation_summary")
    if act:
        merged.setdefault("activation_summary", act)
    return merged


# effective_config keys that are noisy diagnostics, not configuration
# identity (they never participate in the CR-132 normalized comparison)
_NON_CONFIG_KEYS = {"experimental_switches", "provider_error",
                    "digest_note", "digest_available", "model_digest_note",
                    "prompt_template_version",
                    # nested maps are flattened into merged keys by _prov
                    "experimental_overrides", "effective_config",
                    # execution identity — compared via activation binding
                    "job_id", "evaluation_manifest_hash", "repo_snapshot_ids",
                    "git", "resources", "benchmark_kind", "audit_config_hash",
                    "containment_observed", "containment_requested",
                    # behavioral evidence is compared by the CR-133
                    # activation contracts, never as identity configuration
                    "activation_summary", "capability_activation",
                    # CR-137: the execution tier has its own strict branch
                    "execution_tier",
                    # analyzer inventory has its own dedicated strict branch
                    # (identity/availability/execution mode)
                    "analyzers"}

_MISSING = object()


def _normalized_config(pa: dict, pb: dict) -> dict[str, tuple]:
    """CR-132: the COMPLETE normalized effective experimental configuration
    of two records, computed FROM the records (never from a hand-maintained
    incomplete list):

    - every supported switch participates, with its PRODUCTION default
      substituted when a record omits it — so a switch that differs inside
      a configuration group is refused and legacy records compare honestly;
    - every additional provenance/effective-config key present on EITHER
      record participates — a field present in only one record is an
      unexplained configuration difference and cannot be ignored.
    """
    keys = set(EXPERIMENT_SWITCH_DEFAULTS)
    present = ({k for k, v in pa.items()
                if v is not None and k not in _NON_CONFIG_KEYS}
               | {k for k, v in pb.items()
                  if v is not None and k not in _NON_CONFIG_KEYS})
    keys |= present
    out: dict[str, tuple] = {}
    for k in sorted(keys):
        default = EXPERIMENT_SWITCH_DEFAULTS.get(k, _MISSING)
        if default is _MISSING:
            va, vb = pa.get(k), pb.get(k)
        else:
            va = pa.get(k, default)
            vb = pb.get(k, default)
        out[k] = (va, vb)
    return out


def _analyzers(record: dict):
    inv = (record.get("provenance") or {}).get("analyzers") or []
    return sorted((i.get("analyzer_id"), i.get("available"), i.get("version"))
                  for i in inv)


def equivalence_check(a: dict, b: dict, *,
                      allowed_differences: set[str] | None = None) -> None:
    """THE comprehensive equivalence validator (CR-119/CR-125/CR-132).
    Raises QualificationRefused with the structured reason on any difference
    that is not declared."""
    allowed = set(allowed_differences or set())
    dependent: set[str] = set()
    for v in allowed:
        dependent |= VARIABLE_DEPENDENT_FIELDS.get(v, set())
    pa, pb = _prov(a), _prov(b)
    for key, label in EQUIVALENCE_DIMENSIONS:
        if key in allowed or key in dependent:
            continue
        va, vb = pa.get(key), pb.get(key)
        if key == "execution_tier":
            # CR-137: tiers are normalized and STRICT. A present mismatch is
            # refused; an unknown/absent tier can never establish a
            # definitive comparison at all.
            ta = normalize_execution_tier(va)
            tb = normalize_execution_tier(vb)
            if ta != tb:
                raise QualificationRefused(
                    f"runs differ in execution tier: {ta} vs {tb} "
                    "(not a declared experimental variable)")
            if ta == "unknown":
                raise QualificationRefused(
                    "execution tier unknown (no trusted execution record "
                    "classifies it); unknown execution can never establish "
                    "a definitive comparison")
            continue
        if va is None or vb is None:
            raise QualificationRefused(
                f"cannot prove equivalence: {label} missing from provenance")
        if va != vb:
            raise QualificationRefused(
                f"runs differ in {label}: {va!r} vs {vb!r} "
                "(not a declared experimental variable)")
    # CR-132: the COMPLETE normalized effective configuration must match.
    for key, (va, vb) in _normalized_config(pa, pb).items():
        if key in allowed or key in dependent:
            continue
        if va != vb:
            raise QualificationRefused(
                f"runs differ in effective experimental configuration "
                f"({key}): {va!r} vs {vb!r} (not a declared experimental "
                "variable); configuration drift inside a comparison group "
                "is refused")
    if "analyzer_availability" not in allowed and \
            _analyzers(a) != _analyzers(b):
        raise QualificationRefused(
            "runs differ in analyzer identity/availability/execution mode; "
            "comparisons require identical tool conditions")
    cases_a = set(a.get("corpus_cases") or [])
    cases_b = set(b.get("corpus_cases") or [])
    if cases_a != cases_b:
        raise QualificationRefused(
            "runs cover different case identities "
            f"(A-only: {sorted(cases_a - cases_b)[:5]}, "
            f"B-only: {sorted(cases_b - cases_a)[:5]})")
    # completeness gate: only equivalent, sufficiently complete runs are
    # ever compared (CR-112/CR-120 semantics preserved in the authority)
    for name, record in (("A", a), ("B", b)):
        agg = (record.get("results") or {}).get("aggregate") or {}
        completeness = _finite_measurement(agg.get("completeness"))
        if completeness is None or completeness < 1.0:
            raise QualificationRefused(
                f"run {name} is not complete (completeness={completeness}); "
                "only equivalent, sufficiently complete runs are compared")
        if record.get("results", {}).get("partial_run"):
            raise QualificationRefused(
                f"run {name} is flagged partial; not comparable")


def refusal_reason(fn, *args, **kwargs) -> str | None:
    """Run a check; return the structured refusal reason, or None."""
    try:
        fn(*args, **kwargs)
        return None
    except QualificationRefused as exc:
        return str(exc)


# ------------------------------------------- B. measurement contracts
# CR-129: experiment-specific measurement contracts. Undefined or
# nonapplicable metrics stay None — no experiment manufactures recall.
EXPERIMENT_CONTRACTS: dict[str, dict] = {
    "detection": {
        "required_metrics": ["combined_recall"],
        "optional_metrics": ["precision", "false_positives", "duplicates",
                             "verification_accuracy", "tokens",
                             "structured_reliability", "runtime",
                             "completeness"],
        "activation_required": True,
        "min_accepted_trials": 2,
        "completion": "all required metrics present and non-None",
    },
    "patch": {
        "required_metrics": ["behavioral_repair_rate", "application_rate",
                             "proposal_rate"],
        "optional_metrics": ["valid_proposal_rate", "regression_rate",
                             "unresolved_rate", "tokens", "runtime",
                             "stale_edits_rejected"],
        "activation_required": True,
        "min_accepted_trials": 1,
        "completion": ("proposal, application and behavioral metrics "
                       "present; hash identity never counts as validity"),
    },
    "incremental": {
        "required_metrics": ["changed_scope", "historical_comparison"],
        "optional_metrics": ["introduced_detection", "resolved_detection",
                             "preserved_findings", "affected_coverage",
                             "missed_required_work", "tokens", "runtime",
                             "equivalence_with_full_review"],
        "activation_required": True,
        "min_accepted_trials": 1,
        "completion": ("changed-scope evidence and the historical "
                       "comparison record present"),
    },
}


@dataclass
class ExperimentPolicy:
    """B. Experimental policy for one experiment type."""
    experiment_type: str                       # detection | patch | incremental
    declared_variable: str
    controlled_variables: tuple = ()
    permitted_trial_variation: tuple = ()      # e.g. ("sampling",) for seeds
    min_accepted_trials: int | None = None     # None -> contract default
    activation_required: bool | None = None    # None -> contract default
    execution_tier: str | None = None          # None: no tier gating
    require_arm_difference: bool = True        # repeatability sets False

    @property
    def contract(self) -> dict:
        return EXPERIMENT_CONTRACTS[self.experiment_type]

    @property
    def effective_min_trials(self) -> int:
        if self.min_accepted_trials is not None:
            return self.min_accepted_trials
        return int(self.contract.get("min_accepted_trials", 1))

    @property
    def activation_required_effective(self) -> bool:
        if self.activation_required is not None:
            return self.activation_required
        return bool(self.contract.get("activation_required", True))

    @property
    def dependent_fields(self) -> set:
        return set(VARIABLE_DEPENDENT_FIELDS.get(self.declared_variable, set()))

    def between_group_allowed(self) -> set:
        return {self.declared_variable} | self.dependent_fields

    def within_group_allowed(self) -> set:
        # CR-125: declared variables are FIXED within a group; only
        # explicitly permitted trial-level parameters may vary.
        return set(self.permitted_trial_variation) & \
            PERMITTED_TRIAL_VARIATION_FIELDS


# ------------------------------------------- A. measurement identity
def build_manifest(*, experiment_type: str, corpus_version, corpus_hash,
                   case_ids, scorer_version, effective_config=None,
                   prompt_identity=None, provider=None, model=None,
                   analyzer_config=None, repo_snapshot_ids=None,
                   execution_conditions=None) -> dict:
    """Immutable evaluation manifest (A). Identity binds corpus CONTENT
    hashes separately from runtime snapshot identifiers (CR-130)."""
    manifest = {
        "experiment_type": experiment_type,
        "corpus_version": corpus_version,
        "corpus_hash": corpus_hash,
        "case_ids": sorted(set(case_ids)),
        "scorer_version": scorer_version,
        "effective_config": dict(effective_config or {}),
        "prompt_identity": prompt_identity,
        "provider": provider,
        "model": model,
        "analyzer_config": analyzer_config,
        "repo_snapshot_ids": repo_snapshot_ids or {},
        "execution_conditions": execution_conditions or {},
    }
    payload = json.dumps(manifest, sort_keys=True, default=str)
    manifest["manifest_hash"] = hashlib.sha256(payload.encode()).hexdigest()
    return manifest


def _finite_measurement(value):
    if type(value) not in (int, float):
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None


def _measurements(record: dict, contract: dict) -> tuple[dict, list[str]]:
    """Extract required + optional measurements; missing required metrics
    are reported as reasons (CR-129: undefined stays undefined)."""
    agg = (record.get("results") or {}).get("aggregate") or {}
    got: dict = {}
    missing: list[str] = []
    for m in contract["required_metrics"]:
        v = _finite_measurement(agg.get(m))
        if v is None:
            missing.append(m)
        else:
            got[m] = v
    for m in contract.get("optional_metrics", []):
        value = _finite_measurement(agg.get(m))
        if value is not None:
            got[m] = value
    return got, missing


# ---------------------------------------------------------------- CR-133
# Capability-specific ACTIVATION CONTRACTS, keyed by the declared
# experimental variable. Activation evidence must establish that the
# arms actually EXECUTED DIFFERENT capability behavior — a nonempty
# dictionary, a configuration value, or identical behavior on both arms
# can never establish an intelligence improvement. Expectations are
# evaluated against the trial's aggregate activation_summary (observed
# execution evidence from trusted production records).
#
# predicate forms:
#   ("count_zero", metric)   arm recorded ZERO executions of the capability
#   ("count_positive", metric, n)  arm recorded >= n executions
#   ("flag", metric, value)  boolean observed flag equals value
#   ("mode", metric, value)  observed mode/strategy equals value
ACTIVATION_CONTRACTS: dict[str, dict] = {
    "constrained_output": {   # constrained generation
        "baseline": ("count_zero", "constrained_requests"),
        "modified": ("count_positive", "constrained_requests", 1),
        "evidence": "schema-bearing provider requests vs unconstrained",
    },
    "response_mode": {        # compact schemas
        "baseline": ("count_zero", "compact_responses"),
        "modified": ("count_positive", "compact_responses", 1),
        "evidence": "compact response contracts vs comprehensive batch",
    },
    "retrieval_context": {    # retrieval
        "baseline": ("count_zero", "retrieval_sections"),
        "modified": ("count_positive", "retrieval_sections", 1),
        "evidence": "relevance-ranked retrieval sections delivered",
    },
    "graph_context": {        # repository graph
        "baseline": ("flag", "graph_channel_any", False),
        "modified": ("flag", "graph_channel_any", True),
        "evidence": "graph-channel execution vs lexical-only retrieval",
    },
    "review_profile": {       # adaptive orchestration
        "baseline": ("flag", "adaptive_plan_any", False),
        "modified": ("flag", "adaptive_plan_any", True),
        "evidence": "actual planning + role-selection behavior",
    },
    "verification_mode": {    # adversarial verification
        "baseline": ("mode", "verification_modes", "flat"),
        "modified": ("mode", "verification_modes", "focused"),
        "evidence": "focused investigation pack + critique executed",
    },
    "patch_mode": {           # patch generation
        "baseline": ("count_positive", "patch_workflow_executions", 1),
        "modified": ("count_positive", "patch_workflow_executions", 1),
        "also_differ": "patch_strategies",
        "evidence": "production patch workflow executed per strategy",
    },
    "merge_strategy": {       # deduplication
        "baseline": ("mode", "merge_strategies", "legacy"),
        "modified": ("mode", "merge_strategies", "layered"),
        "evidence": "actual merge algorithm selection + execution",
    },
    "incremental_review": {   # incremental review
        "baseline": ("flag", "incremental_any", False),
        "modified": ("flag", "incremental_any", True),
        "evidence": "changed-scope selection + historical comparison",
    },
}


def _activation_value(summary: dict, spec: tuple):
    """Extract the observed value a predicate talks about. Count metrics
    live as {min, max} summaries; flags as *_any; modes as sorted lists."""
    kind = spec[0]
    metric = spec[1]
    if kind in ("count_zero", "count_positive"):
        m = summary.get(metric)
        if isinstance(m, dict):
            return m.get("max")
        return m
    if kind == "flag":
        return summary.get(metric)
    if kind == "mode":
        modes = summary.get(metric)
        if modes is None:
            return None
        return modes if isinstance(modes, list) else [modes]
    return None


def activation_refusal(declared_variable: str, act_a: dict,
                       act_b: dict) -> str | None:
    """CR-133: verify the activation evidence ESTABLISHES the experimental
    difference. Returns the structured refusal reason, or None."""
    contract = ACTIVATION_CONTRACTS.get(declared_variable)
    if not contract:
        # generic capability: identical observed behavior on both arms can
        # never establish a capability improvement
        if (act_a or {}) == (act_b or {}):
            return ("capability activation evidence is identical on both "
                    "arms — the arms executed the same capability behavior, "
                    "which cannot establish an improvement")
        return None

    def _check(summary: dict, spec: tuple, arm: str) -> str | None:
        if not summary:
            return (f"arm {arm} recorded no activation evidence at all "
                    f"(expected {spec[0]} {spec[1]})")
        kind = spec[0]
        observed = _activation_value(summary, spec)
        if kind == "count_zero":
            if observed:
                return (f"arm {arm} recorded {observed} {spec[1]} — "
                        "baseline arm must have executed the capability "
                        "ZERO times")
            return None
        if kind == "count_positive":
            n = spec[2]
            if observed is None:
                return (f"arm {arm} recorded no {spec[1]} evidence")
            if observed < n:
                return (f"arm {arm} recorded {observed} {spec[1]} "
                        f"(expected >= {n}) — the capability never "
                        "actually executed")
            return None
        if kind == "flag":
            if observed is None:
                return (f"arm {arm} recorded no {spec[1]} evidence")
            if bool(observed) != bool(spec[2]):
                return (f"arm {arm} recorded {spec[1]}={observed!r} "
                        f"(expected {spec[2]!r})")
            return None
        if kind == "mode":
            if not observed:
                return (f"arm {arm} recorded no {spec[1]} evidence — the "
                        "capability never executed")
            if spec[2] not in observed:
                return (f"arm {arm} executed {spec[1]}={sorted(observed)!r} "
                        f"(expected {spec[2]!r})")
            return None
        return None

    reason = _check(act_a or {}, contract["baseline"], "A")
    if reason:
        return ("capability activation evidence does not establish the "
                f"experimental difference: {reason}")
    reason = _check(act_b or {}, contract["modified"], "B")
    if reason:
        return ("capability activation evidence does not establish the "
                f"experimental difference: {reason}")
    also = contract.get("also_differ")
    if also:
        va, vb = (act_a or {}).get(also), (act_b or {}).get(also)
        if va is None or vb is None or set(va or []) == set(vb or []):
            return ("capability activation evidence does not establish "
                    f"the experimental difference: {also} identical or "
                    "missing across arms")
    return None


def _activation_binding_missing(record: dict) -> bool:
    """CR-133: activation evidence must be BOUND to the trial's execution
    (job/snapshot/execution identity). Unbound evidence cannot be trusted
    to describe THIS trial."""
    agg = (record.get("results") or {}).get("aggregate") or {}
    act = agg.get("activation_summary") or {}
    binding = (record.get("activation_binding")
               or (record.get("provenance") or {}).get("job_id")
               or act.get("bound_jobs") or act.get("binding"))
    return not binding


def _activation(record: dict) -> dict:
    agg = (record.get("results") or {}).get("aggregate") or {}
    act = agg.get("activation_summary") or {}
    per_case = agg.get("capability_activation") or {}
    if not act and per_case:
        # degrade gracefully to per-case evidence
        vals = list(per_case.values())
        act = {"constrained_requests": sum(
            v.get("constrained_requests") or 0 for v in vals)}
    return act


# ------------------------------------------- C. trial qualification
def _merge_activation(summaries: list) -> dict:
    """Merge per-trial activation summaries into one group-level summary
    (counts -> max, flags -> any, modes -> union)."""
    out: dict = {}
    for s in summaries or []:
        for k, v in (s or {}).items():
            if isinstance(v, dict) and ("min" in v or "max" in v):
                cur = out.get(k) or {}
                out[k] = {"min": min(x for x in (cur.get("min"), v.get("min"))
                                     if x is not None),
                          "max": max(x for x in (cur.get("max"), v.get("max"))
                                     if x is not None)} \
                    if (cur.get("min") is not None
                        or cur.get("max") is not None
                        or v.get("min") is not None
                        or v.get("max") is not None) else v
            elif isinstance(v, list):
                out[k] = sorted(set(out.get(k) or []) | set(v))
            elif isinstance(v, bool):
                out[k] = bool(out.get(k)) or v
            elif isinstance(v, (int, float)):
                out[k] = {"min": v, "max": v} if k not in out else \
                    {"min": min(out[k].get("min", v), v),
                     "max": max(out[k].get("max", v), v)} \
                    if isinstance(out.get(k), dict) else out.get(k, v)
            else:
                out.setdefault(k, v)
    return out


def qualify_trial(record: dict, policy: ExperimentPolicy,
                  manifest: dict | None = None) -> dict:
    """C. Determine whether ONE trial record is accepted for qualified
    aggregation. Returns a structured verdict; rejections always carry
    explicit reasons."""
    reasons: list[str] = []
    rid = record.get("run_id") or "?"
    results = record.get("results") or {}
    agg = results.get("aggregate") or {}
    # execution completed?
    completeness = _finite_measurement(agg.get("completeness"))
    if completeness is None or completeness < 1.0:
        reasons.append(f"incomplete execution (completeness={completeness})")
    if results.get("partial_run"):
        reasons.append("flagged partial run")
    if record.get("error"):
        reasons.append(f"execution error: {str(record['error'])[:160]}")
    # required cases completed?
    if manifest is not None:
        got = set(record.get("corpus_cases") or [])
        need = set(manifest.get("case_ids") or [])
        if need and not need.issubset(got):
            reasons.append(
                f"missing required cases: {sorted(need - got)[:5]}")
    # required metrics exist?
    measurements, missing = _measurements(record, policy.contract)
    if missing:
        reasons.append("missing required measurements: " + ", ".join(missing))
    # provenance sufficient for equivalence?
    prov = _prov(record)
    for key, label in EQUIVALENCE_DIMENSIONS:
        if key == "execution_tier":
            continue  # strict tier rules below (CR-137)
        if prov.get(key) is None:
            reasons.append(f"provenance insufficient: {label} missing")
    # specialized experiments: missing quantization, review profile or
    # containment evidence can never establish a definitive qualification
    if policy.experiment_type in ("patch", "incremental"):
        for key, label in (("model_quantization", "model quantization"),
                           ("review_profile", "review profile"),
                           ("containment_tier", "containment")):
            if prov.get(key) is None:
                msg = (f"specialized trial missing required {label} "
                       "evidence; missing required evidence cannot "
                       "establish a definitive qualification")
                if msg not in reasons:
                    reasons.append(msg)
    # intended capability actually executed? (CR-124: empty activation
    # records can never establish a successful experiment; CR-133: the
    # evidence must be BOUND to this trial's execution)
    if policy.activation_required_effective:
        act = _activation(record)
        if not act:
            reasons.append("no capability activation evidence recorded")
        elif _activation_binding_missing(record):
            reasons.append(
                "activation evidence is not bound to an execution record "
                "(no job/snapshot/execution identity)")
        else:
            # CR-133: the binding must reference THIS trial's execution —
            # evidence belonging to an unrelated job cannot qualify it
            pj = (record.get("provenance") or {}).get("job_id")
            if pj is not None:
                b = act.get("bound_jobs") or act.get("binding") or {}
                jobs = b.get("jobs") if isinstance(b, dict) else b
                if jobs and pj not in jobs:
                    reasons.append(
                        "activation evidence belongs to an unrelated "
                        f"execution (bound {list(jobs)[:3]}, trial job "
                        f"{pj})")
    # CR-137: execution tier from trusted records — unknown tiers never
    # qualify; mixed tiers only when the policy explicitly investigates mix
    tier = normalize_execution_tier(
        record.get("execution_tier") or prov.get("execution_tier"))
    if tier == "unknown":
        reasons.append(
            "execution tier unknown (no trusted execution record "
            "classifies it); unknown execution can never qualify")
    elif tier == "mixed" and policy.execution_tier != "mixed":
        reasons.append(
            "mixed execution tiers with this policy cannot establish a "
            "definitive capability comparison")
    elif policy.execution_tier and \
            tier != normalize_execution_tier(policy.execution_tier):
        reasons.append(
            f"mixed execution tiers: record {tier!r} vs policy "
            f"{policy.execution_tier!r}")
    # CR-136: specialized experiments must carry their complete measurement
    # contract metadata — identity, type, manifest binding, completion.
    if policy.experiment_type in ("patch", "incremental"):
        manifest_hash = (record.get("evaluation_manifest_hash")
                         or (record.get("provenance") or {}).get(
                             "evaluation_manifest_hash")
                         or (record.get("evaluation_manifest") or {}).get(
                             "manifest_hash"))
        if not manifest_hash:
            reasons.append(
                "specialized trial missing its immutable evaluation "
                "manifest identity")
        rtype = record.get("experiment_type")
        if rtype and rtype != policy.experiment_type:
            reasons.append(
                f"experiment type mismatch: record {rtype!r} vs policy "
                f"{policy.experiment_type!r}")
        if not record.get("experiment_type"):
            reasons.append("specialized trial missing experiment_type")
    return {"run_id": rid, "accepted": not reasons, "reasons": reasons,
            "measurements": measurements, "activation": _activation(record),
            "recall": _finite_measurement(agg.get("combined_recall", agg.get("recall")))}


# ------------------------------------------- D. group qualification
def qualify_group(records: list[dict], policy: ExperimentPolicy,
                  manifest: dict | None = None) -> dict:
    """D. Validate EVERY trial within one configuration group. Rejected
    trials never contribute to qualified aggregates; the referent is the
    first ACCEPTED trial."""
    verdicts = [qualify_trial(r, policy, manifest) for r in records]
    accepted: list[tuple[dict, dict]] = []
    rejected: list[dict] = []
    for rec, verdict in zip(records, verdicts, strict=False):
        if verdict["accepted"]:
            if accepted:
                # within-group equivalence against the group referent;
                # declared variables are FIXED inside the group (CR-125)
                reason = refusal_reason(
                    equivalence_check, accepted[0][0], rec,
                    allowed_differences=policy.within_group_allowed())
                if reason:
                    verdict = dict(verdict, accepted=False,
                                   reasons=[reason])
                    rejected.append(verdict)
                    continue
            accepted.append((rec, verdict))
        else:
            rejected.append(verdict)
    required = policy.contract["required_metrics"]
    qualified_means: dict = {}
    for m in required:
        vals = [v["measurements"][m] for _, v in accepted
                if v["measurements"].get(m) is not None]
        qualified_means[m] = {
            "mean": statistics.fmean(vals) if vals else None,
            "stdev": statistics.stdev(vals) if len(vals) > 1 else None,
            "n": len(vals)}
    # diagnostic-only statistics over EVERY recorded trial (labelled)
    diagnostic: dict = {}
    for m in required:
        vals = [( (r.get("results") or {}).get("aggregate") or {}).get(m)
                for r in records]
        vals = [v for raw in vals if (v := _finite_measurement(raw)) is not None]
        diagnostic[m] = {"mean": statistics.fmean(vals) if vals else None,
                         "n_recorded": len(vals)}
    min_met = len(accepted) >= policy.effective_min_trials
    if not accepted:
        group_status = "incomplete"
    elif not min_met:
        group_status = "statistically_insufficient"
    else:
        group_status = "qualified"
    return {
        "status": group_status,
        "accepted": [{"run_id": v["run_id"],
                      "measurements": v["measurements"],
                      "record": rec}
                     for rec, v in accepted],
        "accepted_ids": [v["run_id"] for _, v in accepted],
        "rejected": [{"run_id": v["run_id"], "reasons": v["reasons"]}
                     for v in rejected],
        "qualified_means": qualified_means,
        "diagnostic_means": diagnostic,
        "min_accepted_trials": policy.effective_min_trials,
        "min_trials_met": min_met,
        "activation": [v["activation"] for _, v in accepted],
    }


# ------------------------------------------- E. experiment qualification
def qualify_experiment(group_a: dict, group_b: dict,
                       policy: ExperimentPolicy, *,
                       record_a: dict | None = None,
                       record_b: dict | None = None) -> dict:
    """E. Between-group equivalence + authoritative experiment outcome (F).

    ``record_a``/``record_b`` are the groups' REFERENT records. Refusals
    produce completed_incompatible with structured reasons. Insufficient
    accepted trials produce statistically_insufficient — never a delta."""
    out: dict = {
        "declared_variable": policy.declared_variable,
        "experiment_type": policy.experiment_type,
        "controlled_variables": list(policy.controlled_variables),
        "execution_tier": policy.execution_tier,
        "groups": {
            "a": {"accepted_ids": group_a["accepted_ids"],
                  "rejected": group_a["rejected"],
                  "min_trials_met": group_a["min_trials_met"]},
            "b": {"accepted_ids": group_b["accepted_ids"],
                  "rejected": group_b["rejected"],
                  "min_trials_met": group_b["min_trials_met"]},
        },
    }
    for name, g in (("a", group_a), ("b", group_b)):
        if not g["accepted"]:
            out["status"] = "incomplete"
            out["reason"] = f"group {name} has no accepted trials"
            return out
    if not (group_a["min_trials_met"] and group_b["min_trials_met"]):
        out["status"] = "statistically_insufficient"
        out["reason"] = (
            f"minimum accepted trials not met "
            f"(A: {len(group_a['accepted_ids'])}/"
            f"{policy.effective_min_trials}, "
            f"B: {len(group_b['accepted_ids'])}/"
            f"{policy.effective_min_trials})")
        out["qualified_measurements"] = None
        out["diagnostic_measurements"] = _diagnostic_delta(group_a, group_b)
        out["improvement"] = None
        out["limitations"] = [
            "diagnostic statistics include unqualified trials; they are "
            "NOT a qualified result"]
        return out
    if record_a is None or record_b is None:
        record_a = record_a or _referent_of(group_a)
        record_b = record_b or _referent_of(group_b)
    # between-group equivalence (CR-125): declared variables + justified
    # dependent fields only; unrelated drift is refused.
    reason = refusal_reason(equivalence_check, record_a, record_b,
                            allowed_differences=policy.between_group_allowed())
    if reason:
        out["status"] = "completed_incompatible"
        out["reason"] = reason
        out["qualified_measurements"] = None
        out["improvement"] = None
        out["diagnostic_measurements"] = _diagnostic_delta(group_a, group_b)
        return out
    # the intended experimental difference must actually differ
    pa, pb = _prov(record_a), _prov(record_b)
    va = pa.get(policy.declared_variable)
    vb = pb.get(policy.declared_variable)
    differs = (va is not None and vb is not None and va != vb) or \
        bool(policy.dependent_fields and
             any(pa.get(d) != pb.get(d)
                 for d in policy.dependent_fields if pa.get(d) is not None
                 and pb.get(d) is not None))
    if not differs and policy.require_arm_difference:
        out["status"] = "completed_incompatible"
        out["reason"] = (
            "identical experimental arms cannot establish a capability "
            f"improvement ({policy.declared_variable} does not differ "
            "between groups)")
        out["qualified_measurements"] = None
        out["improvement"] = None
        out["diagnostic_measurements"] = _diagnostic_delta(group_a, group_b)
        return out
    # CR-133: the activation evidence must establish that the arms actually
    # EXECUTED different capability behavior — capability-specific
    # contracts, evaluated against OBSERVED execution summaries.
    merged_a = _merge_activation(group_a.get("activation"))
    merged_b = _merge_activation(group_b.get("activation"))
    act_reason = activation_refusal(policy.declared_variable, merged_a,
                                    merged_b)
    if act_reason:
        out["status"] = "completed_incompatible"
        out["reason"] = act_reason
        out["qualified_measurements"] = None
        out["improvement"] = None
        out["capability_activation_evidence"] = {"a": merged_a,
                                                 "b": merged_b}
        out["diagnostic_measurements"] = _diagnostic_delta(group_a, group_b)
        out["limitations"] = [
            "raw measurements are preserved for diagnostics; a definitive "
            "capability comparison requires activation evidence that "
            "establishes the arms actually executed differently"]
        return out
    # authoritative outcome
    metric = policy.contract["required_metrics"][0]
    qa = group_a["qualified_means"][metric]["mean"]
    qb = group_b["qualified_means"][metric]["mean"]
    out["status"] = QUALIFIED_STATE
    out["qualified_measurements"] = {metric: {"a": qa, "b": qb}}
    out["improvement"] = (qb - qa) if (qa is not None and qb is not None) \
        else None
    out["improvement_metric"] = metric
    out["capability_activation_evidence"] = {"a": merged_a, "b": merged_b}
    out["limitations"] = []
    return out


def _referent_of(group: dict) -> dict:
    acc = group.get("accepted") or []
    return (acc[0].get("record") or acc[0]) if acc else {}


def _diagnostic_delta(group_a: dict, group_b: dict) -> dict:
    metric_keys = set(group_a.get("diagnostic_means") or {}) | \
        set(group_b.get("diagnostic_means") or {})
    out = {}
    for m in metric_keys:
        ma = (group_a.get("diagnostic_means") or {}).get(m, {}).get("mean")
        mb = (group_b.get("diagnostic_means") or {}).get(m, {}).get("mean")
        if ma is not None and mb is not None:
            out[m] = {"a": ma, "b": mb, "delta": mb - ma,
                      "note": "diagnostic only — NOT a qualified result"}
    return out
