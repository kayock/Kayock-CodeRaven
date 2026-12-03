"""Review profiles and adaptive orchestration (1.1.0 Phase 7).

Profiles give operators explicit, honestly-scoped review strategies; risk-
based agent selection chooses specialists appropriate to the work; adaptive
model routing may assign a smaller configured model to classification tasks
and the configured default model to hard reasoning — it NEVER switches to
external inference, downloads models or starts servers without explicit
authorization.

An Exhaustive Audit is never redefined as a targeted review: the profile
records its scope and omissions, and every profile discloses what it does
NOT examine.
"""
from __future__ import annotations

from dataclasses import dataclass

PROFILE_VERSION = "profiles-v1"


@dataclass
class ReviewProfile:
    key: str
    title: str
    description: str
    modes_hint: str
    agents: list[str]
    prioritizes: list[str]
    scope_disclosure: list[str]


PROFILES = {
    "quick_review": ReviewProfile(
        key="quick_review", title="Quick Review",
        description="Changed code, relevant dependencies and high-value "
                    "deterministic checks first.",
        modes_hint="quick_review",
        agents=["architect", "logic_reviewer", "security_reviewer"],
        prioritizes=["changed_files", "direct_dependencies",
                     "deterministic_analyzers"],
        scope_disclosure=["unmodified files are NOT examined",
                          "deep cross-file reasoning is limited",
                          "coverage is recorded honestly per file examined"]),
    "focused_investigation": ReviewProfile(
        key="focused_investigation", title="Focused Investigation",
        description="Investigate selected findings, symbols or suspicious "
                    "paths with retrieval and bounded follow-ups.",
        modes_hint="focused",
        agents=["logic_reviewer", "security_reviewer", "finding_verifier"],
        prioritizes=["affected_symbols", "callers_and_callees", "guards",
                     "associated_tests"],
        scope_disclosure=["only the selected scope is examined",
                          "investigative follow-ups are read-only and bounded"]),
    "intelligent_audit": ReviewProfile(
        key="intelligent_audit", title="Intelligent Audit",
        description="Risk-based targeting, repository retrieval and adaptive "
                    "specialist selection.",
        modes_hint="full_repository",
        agents=[],  # selected by risk-based plan
        prioritizes=["risk_targeting", "repository_retrieval",
                     "adaptive_specialists"],
        scope_disclosure=["coverage is measured and disclosed per file",
                          "retrieval context is NOT completed inspection"]),
    "exhaustive_audit": ReviewProfile(
        key="exhaustive_audit", title="Exhaustive Audit",
        description="Comprehensive review of ALL required source with every "
                    "explicitly selected role.",
        modes_hint="full_repository",
        agents=["architect", "logic_reviewer", "security_reviewer",
                "concurrency_reviewer", "dependency_reviewer",
                "database_reviewer", "api_reviewer", "frontend_reviewer",
                "test_reviewer", "performance_reviewer", "packaging_reviewer",
                "regression_reviewer", "documentation_reviewer",
                "finding_verifier", "adversarial_reviewer"],
        prioritizes=["complete_work_queue", "all_selected_roles"],
        scope_disclosure=["this is a comprehensive audit: the full work "
                          "queue must be processed or the audit reports "
                          "itself partial",
                          "never silently reduced to a targeted review"]),
}


import logging

log = logging.getLogger("coderaven.agents.profiles")


def resolve_profile(job_cfg: dict, cfg_audit, mode: str) -> tuple[str, ReviewProfile]:
    """CR-106 (rev. 1.1.6): resolve the review profile for THIS audit.

    Precedence, with a hard anti-downgrade rule (P1.1):
      1. An explicit JOB-level ``review_profile`` is always honored — it is
         the operator's per-audit decision (the New Audit form can request
         intelligent_audit for a full-repository run and get risk targeting).
      2. An operator YAML ``review_profile`` applies only when the profile's
         ``modes_hint`` matches the audit mode (quick_review -> quick_review,
         focused -> focused_investigation). A YAML default must NEVER shrink
         a comprehensive mode: job 65 ran Full Repository Audit with the
         Station yaml ``intelligent_audit`` and silently scheduled ONE
         specialist instead of the mode's reviewer list. Comprehensive modes
         keep their mode default unless the JOB asks otherwise; the
         refusal is disclosed in the adaptive plan (production_plan).
      3. Otherwise the mode default applies (quick_review -> quick_review,
         everything else -> exhaustive_audit).
    """
    job_profile = (job_cfg or {}).get("review_profile")
    if job_profile and job_profile != "auto" and job_profile in PROFILES:
        return job_profile, PROFILES[job_profile]
    operator_profile = getattr(cfg_audit, "review_profile", "auto") or "auto"
    if operator_profile != "auto" and operator_profile in PROFILES:
        hint = PROFILES[operator_profile].modes_hint
        if operator_profile == "intelligent_audit":
            # P1.1: risk-targeted selection is a JOB-LEVEL decision only. Its
            # modes_hint names full_repository, so a hint-match test would
            # let the yaml default shrink every Full Repository Audit — the
            # exact job-65 failure. Comprehensive modes keep their specialist
            # list; the New Audit form applies intelligent_audit per job.
            pass
        elif operator_profile == "exhaustive_audit":
            return operator_profile, PROFILES[operator_profile]
        elif hint == mode:
            return operator_profile, PROFILES[operator_profile]
        elif mode == "custom_audit":
            # a custom audit is operator-specified end to end; honoring the
            # yaml preference here cannot silently reduce a fixed contract
            return operator_profile, PROFILES[operator_profile]
        # P1.1: refuse the yaml override for a different (comprehensive)
        # mode. The mode default stands; production_plan records why.
    if mode == "quick_review":
        return "quick_review", PROFILES["quick_review"]
    if mode == "focused":
        return "focused_investigation", PROFILES["focused_investigation"]
    return "exhaustive_audit", PROFILES["exhaustive_audit"]


def production_plan(db, snapshot_id: int, mode_roles: list[str], profile_key: str,
                    job_cfg: dict | None = None, files: list[dict] | None = None,
                    operator_profile_request: str | None = None) -> dict:
    """CR-106: the ADAPTIVE work plan persisted with the audit.
    - exhaustive_audit: complete required scope (every mode role, full work
      queue) — never silently reduced.
    - intelligent_audit: risk-based specialist selection from languages and
      graph signals, intersected with the mode's allowed roles.
    - explicit job_cfg agents are ALWAYS preserved (recorded as such).
    ``operator_profile_request`` (P1.1) records — verbatim in the plan — an
    operator YAML profile preference that was NOT applied as a downgrade of
    a comprehensive mode, so nothing about the scope decision is silent."""
    job_cfg = job_cfg or {}
    profile = PROFILES.get(profile_key, PROFILES["exhaustive_audit"])
    explicit = [a for a in (job_cfg.get("agents") or []) if a in set(mode_roles)]
    plan_agents: list[str]
    scope = "complete_queue"
    reasons: dict[str, list[str]] = {}
    if explicit:
        plan_agents = list(mode_roles)
        reasons["_explicit"] = ["operator explicitly selected agents: "
                                + ", ".join(explicit)]
    elif profile_key == "intelligent_audit":
        risk = risk_based_plan(db, snapshot_id, files or [])
        allowed = set(mode_roles)
        plan_agents = [a for a in risk["agents"] if a in allowed] or list(mode_roles)
        scope = "risk_targeted"
        reasons = risk.get("reasons", {})
        reasons["_constraint"] = ["adaptive selection restricted to the "
                                  "audit mode's permitted roles"]
    else:
        plan_agents = list(mode_roles)
        reasons["_profile"] = [f"{profile.title}: {profile.description}"]
    if (operator_profile_request
            and operator_profile_request not in ("auto", profile_key)
            and operator_profile_request in PROFILES):
        reasons["_profile_request"] = [
            f"operator yaml review_profile={operator_profile_request!r} was "
            f"NOT applied to this audit: it would shrink the mode's "
            f"specialist list below {len(mode_roles)} role(s). Set "
            "review_profile on the JOB (New Audit form or config_json) to "
            "apply risk-targeted selection deliberately."]
    return {"profile_version": PROFILE_VERSION,
            "profile": profile_key,
            "profile_title": profile.title,
            "scope": scope,
            "scope_disclosure": list(profile.scope_disclosure),
            "agents": plan_agents,
            "explicit_agents_preserved": bool(explicit),
            "explicit_agents": explicit,
            "reasons": reasons}


# Operator specialist_models keys (same provider only) plus role aliases.
ROLE_SPECIALIST_ALIASES: dict[str, tuple[str, ...]] = {
    "logic_reviewer": ("logic", "debug", "python_review", "general"),
    "security_reviewer": ("security", "vulnerability", "investigation", "general"),
    "adversarial_reviewer": ("adversarial", "false_positive", "general"),
    "finding_verifier": ("false_positive", "adversarial", "general"),
    "repository_architect": ("cross_file", "complex_reasoning", "general"),
    "architect": ("cross_file", "complex_reasoning", "general"),
    "concurrency_reviewer": ("logic", "debug", "general"),
    "dependency_reviewer": ("vulnerability", "general"),
    "database_reviewer": ("security", "vulnerability", "general"),
    "api_reviewer": ("security", "general"),
    "frontend_reviewer": ("security", "general"),
    "test_reviewer": ("python_review", "logic", "general"),
    "performance_reviewer": ("logic", "general"),
    "packaging_reviewer": ("general",),
    "regression_reviewer": ("patch", "general"),
    "documentation_reviewer": ("general",),
    "audit_coordinator": ("general",),
}

TASK_SPECIALIST_ALIASES: dict[str, tuple[str, ...]] = {
    "classification": ("classification",),
    "review": (),
    "python_review": ("python_review", "general"),
    "security": ("security", "vulnerability", "investigation", "general"),
    "vulnerability": ("vulnerability", "security", "investigation", "general"),
    "investigation": ("investigation", "security", "general"),
    "logic": ("logic", "debug", "general"),
    "debug": ("debug", "logic", "general"),
    "cross_file": ("cross_file", "complex_reasoning", "general"),
    "adversarial": ("adversarial", "false_positive", "general"),
    "false_positive": ("false_positive", "adversarial", "general"),
    "patch": ("patch", "general"),
    "complex_reasoning": ("complex_reasoning", "cross_file", "general"),
}


def provider_config(manager, provider_name: str | None):
    cfg = getattr(manager, "config", None)
    if cfg is None:
        return None
    name = provider_name or (
        manager.default_provider_name() if hasattr(manager, "default_provider_name") else None)
    return next((p for p in getattr(cfg, "providers", []) or [] if p.name == name), None)


def declared_routing_models(pcfg) -> list[str]:
    """Same-provider models the operator explicitly configured for routing."""
    if pcfg is None:
        return []
    seen: list[str] = []
    for value in (
            getattr(pcfg, "classification_model", None),
            *list((getattr(pcfg, "specialist_models", None) or {}).values())):
        if value and value not in seen:
            seen.append(value)
    return seen


def resolve_specialist_model(pcfg, *, role_key: str | None = None,
                             task: str | None = None) -> dict:
    """Pick a configured same-provider specialist. Never invents a model."""
    mapping = dict(getattr(pcfg, "specialist_models", None) or {}) if pcfg else {}
    default = getattr(pcfg, "default_model", "") if pcfg else ""
    cls_model = getattr(pcfg, "classification_model", None) if pcfg else None
    keys: list[str] = []
    if role_key:
        keys.append(role_key)
        keys.extend(ROLE_SPECIALIST_ALIASES.get(role_key, ()))
    if task:
        keys.append(task)
        keys.extend(TASK_SPECIALIST_ALIASES.get(task, ()))
    if task == "classification" and cls_model:
        if cls_model != default:
            return {"model": cls_model,
                    "reason": (f"classification task routed to configured "
                               f"same-provider model {cls_model!r}")}
    for key in keys:
        model = mapping.get(key)
        if not model:
            continue
        if model == default:
            return {"model": None,
                    "reason": f"configured specialist {key!r} is the provider default"}
        return {"model": model,
                "reason": (f"task/role {role_key or task!r} routed to configured "
                           f"same-provider specialist {model!r} (key {key!r})")}
    return {"model": None, "reason": "task uses the provider default model"}


def overlay_specialist_model(manager, role_key: str, kwargs: dict,
                             task: str | None = None) -> dict:
    """Return Agent kwargs with a specialist model when one is configured.

    An explicit non-default job model is an operator override (qualification,
    single-model audits) and is not replaced. The provider default is not an
    override — specialists still apply so production routing is real.
    """
    out = dict(kwargs or {})
    # CA-Q7: adaptive routing is a documented feature gate. When it is
    # disabled, the engine's authorization context binds only the job
    # model — routing anyway would have every request refused by the
    # model-switch guard (fail closed with zero findings). Respect the
    # operator's configuration: no routing when the gate is off.
    _app_cfg = getattr(manager, "config", None)
    if _app_cfg is None:
        _app_cfg = getattr(manager, "cfg", None)
    _audit_cfg = getattr(_app_cfg, "audit", None)
    if not bool(getattr(_audit_cfg, "adaptive_routing", False)):
        return out
    pcfg = provider_config(manager, out.get("provider_name"))
    default = getattr(pcfg, "default_model", "") if pcfg else ""
    if out.get("model") and default and out["model"] != default:
        return out
    routed = resolve_specialist_model(pcfg, role_key=role_key, task=task)
    model = routed.get("model")
    if model:
        out["model"] = model
    return out


def route_task_for_agent(manager, provider_name: str | None, task: str,
                         role_key: str | None = None) -> dict:
    """CR-106: resolve task routing among CONFIGURED same-provider models.
    Refuses (never routes) when the task would change provider or when
    routing is disabled — the refusal reason is recorded, not silent."""
    audit_cfg = getattr(getattr(manager, "config", None), "audit", None)
    if audit_cfg is None or not getattr(audit_cfg, "adaptive_routing", False):
        return {"model": None, "reason": "adaptive routing disabled"}
    provider = None
    try:
        provider = manager.get(provider_name)
    except Exception:
        pass
    if provider is None:
        return {"model": None, "reason": "provider unavailable — no routing"}
    pcfg = next((p for p in manager.config.providers if p.name == provider.name), None)
    return resolve_specialist_model(pcfg, role_key=role_key, task=task)


def risk_based_plan(db, snapshot_id: int, files: list[dict], *,
                    analyzers_findings: list[dict] | None = None,
                    previous_findings: list[dict] | None = None) -> dict:
    """Risk-based specialist selection (Phase 7.1). Reads languages, routes,
    models, security-sensitive constructs and prior findings; returns an
    agent plan with the REASON each specialist was selected."""
    langs: set[str] = set()
    has_routes = has_models = False
    try:
        rows = db.query("SELECT DISTINCT language FROM files WHERE snapshot_id = ?",
                        (snapshot_id,))
        # P1.3: the files table stores DISPLAY names ("Python", "Go");
        # matching is case-insensitive so operator language filters and the
        # risk plan cannot silently miss them (jobs 60-65: "python" vs
        # "Python" selected zero targets and dropped logic_reviewer).
        langs = {str(r["language"]).strip().lower() for r in rows
                 if r["language"]}
        route_rows = db.query(
            "SELECT COUNT(*) AS n FROM repo_graph_edges WHERE snapshot_id = ? "
            "AND kind = 'route'", (snapshot_id,))
        model_rows = db.query(
            "SELECT COUNT(*) AS n FROM repo_graph_edges WHERE snapshot_id = ? "
            "AND kind = 'model'", (snapshot_id,))
        has_routes = bool(route_rows and route_rows[0]["n"])
        has_models = bool(model_rows and model_rows[0]["n"])
    except Exception as exc:
        # IR-074 (1.1.17): a planning-database failure used to masquerade
        # as ABSENCE of risk signals (empty languages, no routes) and the
        # plan degraded silently. The failure is recorded on the plan.
        plan_error = f"risk-signal query failed: {type(exc).__name__}: {exc}"
        log.warning("risk_based_plan: %s", plan_error)
    plan: dict[str, list[str]] = {}
    if {"python", "javascript", "typescript", "jsx", "tsx"} & langs:
        plan["logic_reviewer"] = ["languages present"]
    if has_routes:
        plan["api_reviewer"] = ["HTTP routes detected in the dependency graph"]
    if has_models:
        plan["database_reviewer"] = ["ORM/model declarations detected"]
    if {"python", "go", "rust", "java", "csharp", "c#"} & langs:
        plan["concurrency_reviewer"] = ["threading/async-capable language present"]
    if langs:
        plan["security_reviewer"] = ["default for any audited codebase"]
    if not plan:
        plan["architect"] = ["fallback: no risk signals available"]
    # IR-072 (1.1.17): the supplied analyzer and historical findings were
    # ACCEPTED but NEVER USED — planning ignored exactly the information it
    # was given. High-severity prior findings now strengthen the security
    # specialist; any analyzer defect record adds a targeted note.
    analyzer_count = len(analyzers_findings or [])
    prior_high = sum(1 for f in (previous_findings or [])
                     if str(f.get("severity", "")).lower()
                     in ("critical", "high"))
    if prior_high and "security_reviewer" not in plan:
        plan["security_reviewer"] = [
            f"{prior_high} high-severity finding(s) in previous audits"]
    reasons = {agent: why for agent, why in plan.items()}
    plan_error = locals().get("plan_error")
    if plan_error:
        reasons["_db_error"] = [plan_error]
    if analyzer_count:
        reasons["_analyzer_input"] = [
            f"{analyzer_count} analyzer finding(s) supplied to planning"]
    if prior_high:
        reasons["_historical_input"] = [
            f"{prior_high} high-severity historical finding(s) consumed"]
    return {"profile_version": PROFILE_VERSION, "languages": sorted(langs),
            "signals": {"routes": has_routes, "models": has_models,
                        "analyzer_findings": analyzer_count,
                        "prior_high_severity": prior_high},
            "agents": sorted(plan), "reasons": reasons}


def route_task(profile: str, task: str, configured_models: list[dict]) -> dict:
    """Adaptive model routing (Phase 7.3). Picks from the operator's
    CONFIGURED models only — never starts servers or downloads models.
    Classification/retrieval tasks prefer a smaller model when one is
    explicitly configured; reasoning tasks use the default model."""
    if not configured_models:
        return {"model": None, "reason": "no configured models"}
    default = configured_models[0]
    # IR-075 (1.1.17): routing no longer invents a size for models with an
    # UNKNOWN parameter count — 1.1.16 treated the default's unknown
    # params_b as 10**9 (huge), so ANY model with a known count was
    # "smaller" and grabbed classification traffic on an unsupported
    # assumption. Size-based routing applies only when BOTH counts are
    # known positive numbers.
    default_params = default.get("params_b")
    smaller = None
    if isinstance(default_params, (int, float)) and default_params > 0:
        for m in configured_models:
            mp = m.get("params_b")
            if isinstance(mp, (int, float)) and mp > 0 and \
                    mp < default_params:
                if smaller is None or mp < smaller[0]:
                    smaller = (mp, m)
    classification = task in {"classification", "examination_ack",
                              "evidence_request", "retrieval"}
    if classification and smaller is not None:
        return {"model": smaller[1].get("model"),
                "reason": ("classification task routed to the configured "
                           f"smaller model {smaller[1].get('model')!r} "
                           f"({smaller[0]}B < {default_params}B)")}

    return {"model": default.get("model"),
            "reason": "reasoning task uses the configured default model"}


def agent_contribution(db, job_id: int) -> dict:
    """Per-agent contribution metrics (Phase 7.4): unique findings, merged
    duplicates, verification outcomes, tokens, runtime, structured-output
    reliability — measured from recorded runs, never estimated."""
    out: dict[str, dict] = {}
    try:
        runs = db.query("SELECT agent_role, status, calls, prompt_tokens, "
                        "completion_tokens, started_at, finished_at, error "
                        "FROM agent_runs WHERE job_id = ?", (job_id,))
        for r in runs:
            entry = out.setdefault(r["agent_role"], {
                "runs": 0, "status": [], "calls": 0,
                "prompt_tokens": 0, "completion_tokens": 0, "runtime_sec": 0.0,
                "findings": 0, "merged": 0, "verified": 0, "refuted": 0})
            entry["runs"] += 1
            entry["status"].append(r["status"])
            entry["calls"] += r["calls"] or 0
            entry["prompt_tokens"] += r["prompt_tokens"] or 0
            entry["completion_tokens"] += r["completion_tokens"] or 0
            if r["started_at"] and r["finished_at"]:
                entry["runtime_sec"] += max(0.0, r["finished_at"] - r["started_at"])
    except Exception as exc:
        # IR-073 (1.1.17): a contribution-database failure used to silently
        # produce EMPTY results indistinguishable from "no contributions".
        out["error"] = f"contribution query failed: {type(exc).__name__}: {exc}"
        log.warning("agent_contribution: %s", out["error"])
    try:
        rows = db.query("SELECT origin_agent, origin_tool, status, merged_count, "
                        "title FROM findings WHERE job_id = ?", (job_id,))
        for r in rows:
            key = r["origin_agent"] or r["origin_tool"] or "unknown"
            entry = out.setdefault(key, {
                "runs": 0, "status": [], "calls": 0, "prompt_tokens": 0,
                "completion_tokens": 0, "runtime_sec": 0.0, "findings": 0,
                "merged": 0, "verified": 0, "refuted": 0})
            entry["findings"] += 1
            entry["merged"] += r["merged_count"] or 0
            if r["status"] == "verified_defect":
                entry["verified"] += 1
            # IR-071 (1.1.17): INCONCLUSIVE is not REFUTED — the verdicts
            # are distinct outcomes and 1.1.16 counted inconclusive as
            # refuted, inflating refutation metrics.
            if r["status"] == "disputed_finding":
                entry["refuted"] += 1
            elif r["status"] == "inconclusive":
                entry["inconclusive"] = entry.get("inconclusive", 0) + 1
    except Exception:
        pass
    return out
