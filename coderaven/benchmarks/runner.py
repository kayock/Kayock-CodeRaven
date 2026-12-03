"""Benchmark runner (product spec §18).

Two separated tracks:
  deterministic — analyzers only; measures analyzer recall/precision against
                  ground truth. Runs without any AI provider.
  ai_inference  — full audit jobs with a configured model; measures detection
                  recall, false-positive rate on clean controls, verification
                  accuracy, runtime and token consumption.

Held-out cases are audited like the others but their ground truth is NEVER
placed into agent prompts; scoring happens after the audit completes.
Results are persisted to the benchmarks table and are reproducible.

CR-094…CR-099: scoring semantics live in benchmarks.scoring (one authoritative
implementation). Combined AI+deterministic results use the UNION of matched
ground-truth identities so a defect detected by both tracks counts once;
combined recall can never exceed 100%. Every case outcome — completed, failed,
timed out, skipped or invalid — is persisted durably (benchmark_case_results)
the moment it is scored, so an interrupted run can resume without double
scoring, and interrupted cases can never silently disappear from the
denominators.
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
import uuid as _uuid
from pathlib import Path

from coderaven.benchmarks.corpus import generate_corpus, load_ground_truth
from coderaven.benchmarks.scoring import (
    ScoringSchemaError,
    analyzer_status_accounting,
    combined_case_score,
    score_findings,
    score_verification,
)

log = logging.getLogger("coderaven.benchmarks")

DETERMINISTIC_ANALYZERS = ["ruff", "bandit", "debug-statements", "task-markers"]
BENCHMARK_CONSENT: set[str] = set()  # benchmarks never consent to repo-code or external transmission

CORPUS_KINDS = {"v1", "expanded"}


def _load_corpus(corpus: str, force: bool) -> tuple[Path, dict[str, list[dict]], dict]:
    """Load the requested corpus with its version + hash metadata."""
    if corpus == "v1":
        from coderaven.benchmarks.corpus import CORPUS_VERSION, corpus_hash

        directory = generate_corpus(force=force)
        truth = load_ground_truth(directory)
        meta = {"corpus_version": CORPUS_VERSION, "corpus_hash": corpus_hash(directory),
                "corpus_kind": "v1"}
    elif corpus == "expanded":
        from coderaven.benchmarks.corpus_expanded import (
            EXPANDED_VERSION,
            expanded_case_splits,
            expanded_corpus_hash,
            generate_expanded_corpus,
            load_expanded_ground_truth,
        )

        directory = generate_expanded_corpus()  # validated at generation
        truth = load_expanded_ground_truth(directory)
        meta = {"corpus_version": EXPANDED_VERSION,
                "corpus_hash": expanded_corpus_hash(directory),
                "corpus_kind": "expanded",
                "splits": expanded_case_splits(directory)}
    else:
        raise ValueError(f"unknown corpus {corpus!r}; expected one of {sorted(CORPUS_KINDS)}")
    return directory, truth, meta


def _match(finding: dict, gt: dict) -> bool:
    """DEPRECATED compatibility shim for external callers; do not use for
    scoring — the authoritative matcher is scoring.maximum_matching (CR-096)."""
    from coderaven.benchmarks.scoring import _match_distance

    return _match_distance(finding, gt) is not None


def _strict_match(finding: dict, gt: dict) -> bool:
    """DEPRECATED shim (CR-004 semantics, now implemented by the scoring
    module). Kept only for external callers; runner scoring is bipartite."""
    return _match(finding, gt)


def _case_score(findings: list[dict], ground_truth: list[dict],
                clean_case: bool) -> dict:
    """Score one case; invalid ground truth is reported, never silently
    scored (CR-095)."""
    try:
        return score_findings(findings, ground_truth, clean_case=clean_case)
    except ScoringSchemaError as exc:
        return {"invalid_scoring": True, "error": str(exc), "detected": 0,
                "false_positives": None, "duplicates": None, "recall": None,
                "precision": None, "expected_defects": len(ground_truth),
                "matched_gt_ids": [], "matched_gt_files": [],
                "match_distances": [], "missed": []}


class BenchmarkResumeError(ValueError):
    """CR-113: a resume request does not match the persisted run
    configuration — mixing measurements from different configurations is
    refused."""


async def run_benchmark(ctx, kind: str, *, provider: str | None = None,
                        model: str | None = None, regenerate: bool = False,
                        holdout: bool = True,
                        resume_run_id: str | None = None,
                        corpus: str = "v1",
                        profile: str | None = None,
                        job_config_overrides: dict | None = None) -> dict:
    """Run a benchmark. ``resume_run_id`` resumes a previously persisted run:
    cases already scored (any status) are loaded from durable storage and
    skipped — never double-scored (CR-099). ``corpus`` selects the seeded
    corpus ("v1" original, "expanded" 1.1.0 multi-language corpus)."""
    directory, truth, corpus_meta = _load_corpus(corpus, regenerate)
    started = time.time()
    # CR-113: immutable run configuration persisted BEFORE execution; the
    # resume path validates compatibility against this record.
    from coderaven.benchmarks.provenance import SCORER_VERSION

    analyzer_cfg = ",".join(sorted(DETERMINISTIC_ANALYZERS))
    overrides_key = json.dumps(sorted((job_config_overrides or {}).items()),
                               default=str)
    effective = _effective_benchmark_config(ctx, kind, corpus_meta, provider,
                                            model, SCORER_VERSION,
                                            analyzer_cfg, profile,
                                            overrides_key)
    config_hash = _hash_text(json.dumps(effective, sort_keys=True, default=str))
    if resume_run_id:
        _validate_resume(ctx, resume_run_id, kind, config_hash, effective)
    run_id = (resume_run_id
              or f"{kind.split('_')[0]}-{_uuid.uuid4().hex[:10]}")
    _persist_run_config(ctx, run_id, kind, effective, config_hash)
    if kind == "deterministic":
        results = await asyncio.to_thread(_run_deterministic, ctx, directory, truth,
                                          run_id)
    elif kind == "ai_inference":
        if not ((ctx.manager.providers and ctx.manager.has_usable_model()) or model):
            return {"error": "ai_inference benchmark requires a configured provider with a "
                             "default_model; run the deterministic benchmark instead",
                    "kind": kind}
        results = await _run_ai(ctx, directory, truth, provider, model, run_id,
                                job_config_overrides=job_config_overrides)
    else:
        raise ValueError(f"unknown benchmark kind: {kind!r}")
    # CR-137: honest execution-tier classification from TRUSTED execution
    # records. The deterministic track involves no model by construction;
    # the AI track is "genuine" only when agent inference records exist for
    # THIS run's jobs — otherwise the tier stays unknown and the record can
    # never establish a definitive intelligence measurement.
    execution_tier = None
    if kind == "deterministic":
        execution_tier = "deterministic_only"
    elif kind == "ai_inference":
        execution_tier = ("genuine" if results.get("agent_inference_executed")
                          else "unknown")
    record = {
        "kind": kind, "started_at": started, "finished_at": time.time(),
        "duration_sec": round(time.time() - started, 1),
        "corpus_cases": sorted(truth.keys()),
        "corpus": corpus_meta,
        "held_out_excluded_from_prompts": bool(holdout),
        "execution_tier": execution_tier,
        "results": results,
    }
    # Phase 2.4: reproducibility provenance — recorded for every run
    provenance: dict = {}
    try:
        from coderaven.benchmarks.provenance import attach_provenance, build_provenance

        # CR-127: containment provenance derived EXCLUSIVELY from trusted
        # execution outcomes. Requested, required, available, observed,
        # refused, failed, nonapplicable and fixture-simulated tiers are
        # separate; mixed tiers are recorded per operation; missing
        # evidence stays unknown. Requested containment NEVER establishes
        # observed enforcement.
        retrieval_norm = _normalize_retrieval_switches(overrides_key)
        containment_observed = _observe_containment(
            ctx, kind, effective, retrieval_norm,
            execution_job_ids=results.get("execution_job_ids"),
            analyzer_executions=results.get("execution_analyzer_statuses"))
        prov = build_provenance(ctx, kind=kind,
                                corpus_version=corpus_meta["corpus_version"],
                                corpus_hash=corpus_meta["corpus_hash"],
                                provider=provider, model=model,
                                containment_tier=effective.get(
                                    "containment_required"),
                                review_profile=effective.get("profile"),
                                retrieval_strategy=retrieval_norm["strategy"],
                                retrieval_configuration=retrieval_norm,
                                verification_config="focused",
                                containment_observed=containment_observed,
                                temperature=effective.get("temperature"),
                                context_length=effective.get("context_length"),
                                output_limit=effective.get("output_limit"),
                                prompt_template_hash_override=effective.get(
                                    "prompt_template_hash"),
                                experimental_overrides=retrieval_norm.get(
                                    "overrides", {}),
                                effective_config=dict(effective),
                                execution_tier=execution_tier)
        provenance = prov
        attach_provenance(record, provenance)
    except Exception as exc:  # provenance failure never invalidates scoring
        log.warning("provenance collection failed: %s", exc)
        provenance = {"error": str(exc)}
    try:
        from coderaven.benchmarks.provenance import export_results

        export_results(ctx, record, fmt="json")
    except Exception as exc:
        log.warning("benchmark export failed: %s", exc)
    ctx.db.insert("benchmarks", {
        "name": f"{kind}-{time.strftime('%Y%m%d-%H%M%S')}", "kind": kind,
        "started_at": started, "finished_at": record["finished_at"],
        "results_json": json.dumps(record, default=str),
    })
    try:
        ctx.db.execute("UPDATE benchmark_runs SET status = ? WHERE run_id = ?",
                       ("completed" if not results.get("partial_run")
                        else "partial", results.get("run_id")))
    except Exception:
        pass
    return record


def _hash_text(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode()).hexdigest()


def _normalize_retrieval_switches(overrides_key: str) -> dict:
    """CR-131: NORMALIZED experimental overrides. Explicit False, explicit
    True, unspecified and unsupported are distinct states — a disabled
    switch can never be interpreted as enabled because the JSON string
    contains its name. Retrieval EXECUTION is recorded separately from
    requested configuration (activation evidence)."""
    try:
        overrides = dict(json.loads(overrides_key)) if overrides_key else {}
    except ValueError:
        overrides = {}
    norm: dict = {"overrides": overrides}

    def _state(key: str) -> str:
        if key not in overrides:
            return "unspecified"
        v = overrides[key]
        if v is True:
            return "explicit_true"
        if v is False:
            return "explicit_false"
        return "unsupported_value"

    norm["retrieval_state"] = _state("retrieval_context")
    norm["graph_state"] = _state("graph_context")
    retrieval_on = {"explicit_true": True, "explicit_false": False}.get(
        norm["retrieval_state"], False)   # default: retrieval disabled
    graph_on = {"explicit_true": True, "explicit_false": False}.get(
        norm["graph_state"], False)       # default: graph disabled
    norm["retrieval_requested"] = retrieval_on
    norm["graph_requested"] = graph_on
    if not retrieval_on:
        strategy = "sequential"
    elif graph_on:
        strategy = "lexical+graph"
    else:
        strategy = "lexical"
    norm["strategy"] = strategy
    return norm


def _observe_containment(ctx, kind: str, effective: dict,
                         retrieval_norm: dict | None = None,
                         execution_job_ids: dict | None = None,
                         analyzer_executions: list | None = None) -> dict:
    """CR-127/CR-138: derive observed containment from TRUSTED EXECUTION
    OUTCOMES bound to THIS benchmark run. Every observation carries the
    job/snapshot/case/analyzer/execution identity it came from; records
    from unrelated historical executions can never contaminate the current
    run's provenance. Strong containment is claimed only when EVERY
    applicable operation of THIS run executed strongly contained;
    refused/failed/unavailable operations are recorded separately; missing
    evidence stays unknown. The deterministic track reports the tier its
    in-process executions actually ran at ("in_process" — no kernel
    enforcement), never the registry's hypothetical resolution. Fixture/
    harness execution never establishes kernel enforcement."""
    import shutil as _shutil

    requested = effective.get("containment_required")
    allow_weak = bool(getattr(getattr(ctx.config, "testing", None),
                              "allow_weak_sandbox", False))
    bwrap = _shutil.which("bwrap") is not None
    available = "bwrap" if bwrap else ("weak-capable" if allow_weak
                                       else "none")
    observed: dict = {}
    bindings: dict = {}
    refused: list = []
    failed: list = []
    nonapplicable: list = []
    unknown: list = []
    bound_jobs: list = []
    if kind == "ai_inference" and execution_job_ids:
        # CR-138: query ONLY this run's analyzer executions (the record
        # itself carries job identity, status and the tier the executor
        # actually applied for THAT execution).
        job_ids = sorted({int(j) for j in execution_job_ids.values()
                          if j is not None})
        bound_jobs = job_ids
        if job_ids:
            placeholders = ",".join("?" * len(job_ids))
            try:
                rows = ctx.db.query(
                    "SELECT ar.job_id, ar.analyzer_id, ar.status, "
                    "ar.containment FROM analyzer_runs ar "
                    # nosec B608 - only the placeholder count is interpolated; values are bound via ?
                    f"WHERE ar.job_id IN ({placeholders}) ORDER BY ar.id",
                    tuple(job_ids))
            except Exception:
                rows = []
            for row in rows:
                r = dict(row)
                aid = r["analyzer_id"]
                if r.get("containment"):
                    observed[aid] = r["containment"]
                elif r["status"] == "refused":
                    refused.append(aid)
                elif r["status"] == "failed":
                    failed.append(aid)
                else:
                    unknown.append(aid)
                bindings.setdefault(aid, []).append({
                    "job_id": r["job_id"],
                    "case": next((c for c, j in execution_job_ids.items()
                                  if j == r["job_id"]), None),
                    "status": r["status"],
                    "containment": r.get("containment")})
    elif kind == "deterministic" and analyzer_executions:
        # CR-138: the deterministic track reports what its ACTUAL in-process
        # executions did — never the registry's hypothetical resolution.
        bound_jobs = ["deterministic-track"]
        for ex in analyzer_executions:
            aid = ex["analyzer_id"]
            status = ex.get("status")
            if status == "completed":
                observed[aid] = "in_process"
            elif status == "refused":
                refused.append(aid)
            elif status == "failed":
                failed.append(aid)
            else:
                unknown.append(aid)
            bindings.setdefault(aid, []).append({
                "case": ex.get("case"), "status": status,
                "containment": "in_process" if status == "completed"
                else None})
    applicable = set(observed) | set(refused) | set(failed)
    strong = {"bwrap"}
    strong_only = bool(applicable) and all(
        v in strong for v in observed.values()) and not refused
    if not applicable:
        claim = "unknown"
    elif strong_only:
        claim = "strong_all_applicable"
    elif observed:
        claim = "mixed"
    else:
        claim = "none_observed"
    return {
        "requested": requested,
        "required": requested,
        "available": available,
        "attempted": sorted(set(observed) | set(refused) | set(failed)),
        "observed": observed,
        "refused": sorted(set(refused)),
        "failed": sorted(set(failed)),
        "nonapplicable": sorted(set(nonapplicable)),
        "unknown": sorted(set(unknown)),
        # CR-138: per-operation evidence bindings — analyzer -> execution
        # records (job/snapshot/case/status/tier) this observation came from
        "bindings": bindings,
        "bound_execution_jobs": bound_jobs,
        "strong_containment_claim": claim,
        "fixture_execution": False,
        "disclosure": (
            "observed tiers derive ONLY from trusted execution records "
            "bound to THIS benchmark run's jobs/snapshots (CR-138); "
            "unrelated historical executions cannot contribute; the "
            "deterministic track reports its actual in-process tier, not "
            "the registry resolution; requested configuration is recorded "
            "separately and never substitutes for enforcement. A whole-run "
            "'strong' claim requires every applicable operation of THIS "
            "run to have executed strongly contained. Missing evidence "
            "remains unknown. Fixture execution is never reported as "
            "kernel enforcement.")}


def _probe_model_digest(ctx, provider: str | None, model: str | None) -> dict:
    """CR-121: best-effort model digest from the endpoint. Ollama reports
    digests via /api/tags; other backends disclose the limitation. NEVER
    includes credentials."""
    out = {"model_digest": None, "model_quantization": None,
           "digest_available": False}
    if not provider or not model:
        return out
    try:
        cfg = ctx.manager.get(provider).cfg
        if getattr(cfg, "type", "") != "ollama":
            out["digest_note"] = "backend does not expose a model digest"
            return out
        import httpx

        resp = httpx.get((cfg.base_url or "").rstrip("/") + "/api/tags",
                         timeout=5.0, trust_env=False)
        for m in (resp.json() or {}).get("models", []):
            if m.get("name") == model or m.get("model") == model:
                out["model_digest"] = m.get("digest")
                out["digest_available"] = bool(m.get("digest"))
                details = m.get("details") or {}
                out["model_quantization"] = (
                    details.get("quantization_level")
                    or m.get("quantization"))
                return out
        out["digest_note"] = "model not listed by endpoint"
    except Exception as exc:
        out["digest_note"] = f"digest probe failed: {str(exc)[:120]}"
    return out


def _effective_benchmark_config(ctx, kind, corpus_meta, provider, model,
                                scorer_version, analyzer_cfg, profile,
                                overrides_key) -> dict:
    """CR-121: the NORMALIZED EFFECTIVE configuration — what the benchmark
    actually executes with, not merely what was requested. Secret-free:
    provider auth is referenced by env-var NAME only, never by value."""
    from coderaven.benchmarks.provenance import (
        PROMPT_TEMPLATE_VERSION,
        _prompt_template_hash,
        _read_version,
    )

    app_root = Path(__file__).resolve().parent.parent.parent
    cfg = {
        "coderaven_version": _read_version(app_root),
        "kind": kind,
        "corpus_version": corpus_meta.get("corpus_version"),
        "corpus_hash": corpus_meta.get("corpus_hash"),
        "scorer_version": scorer_version,
        "prompt_template_version": PROMPT_TEMPLATE_VERSION,
        "prompt_template_hash": _prompt_template_hash(),
        "profile": profile,
        "experimental_switches": overrides_key or "",
        "analyzer_config": analyzer_cfg,
        "containment_required": getattr(
            getattr(ctx.config, "testing", None), "sandbox", None),
    }
    if provider:
        try:
            pcfg = ctx.manager.get(provider).cfg
            cfg["provider_type"] = getattr(pcfg, "type", None)
            cfg["endpoint"] = (getattr(pcfg, "base_url", "") or "").rstrip("/")
            cfg["proxy_authorized"] = bool(getattr(pcfg, "proxy", None))
            cfg["model"] = model or getattr(pcfg, "default_model", None)
            cfg["context_length"] = getattr(pcfg, "context_length", None)
            cfg["output_limit"] = getattr(pcfg, "max_tokens_per_call", None)
            cfg["temperature"] = getattr(pcfg, "temperature", None)
            cfg["top_p"] = getattr(pcfg, "top_p", None)
            cfg["api_key_env"] = getattr(pcfg, "api_key_env", None)
        except Exception as exc:
            cfg["provider_error"] = str(exc)[:200]
    else:
        cfg["model"] = None
    cfg.update(_probe_model_digest(ctx, provider, cfg.get("model")))
    return cfg


def _run_config_hash(kind, corpus_meta, provider, model, scorer_version,
                     analyzer_cfg, profile, overrides_key="") -> str:
    import hashlib

    payload = json.dumps({
        "kind": kind, "corpus_version": corpus_meta.get("corpus_version"),
        "corpus_hash": corpus_meta.get("corpus_hash"),
        "provider": provider, "model": model,
        "scorer_version": scorer_version, "analyzers": analyzer_cfg,
        "profile": profile, "overrides": overrides_key}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def _persist_run_config(ctx, run_id, kind, effective, config_hash) -> None:
    """CR-121: persist the immutable EFFECTIVE configuration BEFORE
    execution; first record wins (the manifest never mutates)."""
    try:
        existing = ctx.db.query_one(
            "SELECT config_hash FROM benchmark_runs WHERE run_id = ?",
            (run_id,))
        if existing:
            return  # immutable configuration: first record wins
        ctx.db.insert("benchmark_runs", {
            "run_id": run_id, "kind": kind,
            "corpus_version": effective.get("corpus_version"),
            "corpus_hash": effective.get("corpus_hash"),
            "provider": None, "model": effective.get("model"),
            "provider_backend": effective.get("provider_type"),
            "scorer_version": effective.get("scorer_version"),
            "profile": effective.get("profile"),
            "analyzer_config": effective.get("analyzer_config"),
            "sampling_json": json.dumps(
                {"temperature": effective.get("temperature"),
                 "top_p": effective.get("top_p")}),
            "config_hash": config_hash,
            "effective_config_json": json.dumps(effective, sort_keys=True,
                                                default=str),
            "status": "running", "created_at": time.time()})
    except Exception as exc:
        log.warning("benchmark run-config persistence failed: %s", exc)


def _validate_resume(ctx, run_id, kind, config_hash, effective) -> None:
    """CR-121: resume continues ONLY under the identical EFFECTIVE
    configuration (endpoint, digest, sampling, prompts, profile, switches,
    analyzers, containment). Refusals name the changed keys; model
    replacement under an unchanged name is caught by the digest check."""
    row = ctx.db.query_one("SELECT * FROM benchmark_runs WHERE run_id = ?",
                           (run_id,))
    if not row:
        raise BenchmarkResumeError(
            f"resume_run_id {run_id!r} has no persisted run configuration; "
            "start a new benchmark instead of inventing compatibility")
    if row["kind"] != kind:
        raise BenchmarkResumeError(
            f"resume refused: run {run_id!r} is kind {row['kind']!r}, not {kind!r}")
    if row["config_hash"] != config_hash:
        try:
            old_cfg = json.loads(row["effective_config_json"] or "{}")
        except ValueError:
            old_cfg = {}
        changed = [k for k in sorted(set(old_cfg) | set(effective))
                   if old_cfg.get(k) != effective.get(k)]
        raise BenchmarkResumeError(
            f"resume refused: run {run_id!r} was configured differently "
            f"(changed effective settings: {changed}); start a NEW benchmark "
            "run — results from different configurations are never mixed "
            "(CR-113/CR-121)")


def _persist_case(ctx, run_id: str, kind: str, case_name: str, result: dict) -> None:
    """CR-099: durable per-case result. Insert-or-ignore keeps the FIRST
    scoring of a case authoritative — a resumed run can never double-score."""
    try:
        existing = ctx.db.query_one(
            "SELECT id FROM benchmark_case_results WHERE run_id = ? AND kind = ? "
            "AND case_name = ?", (run_id, kind, case_name))
        if existing:
            return
        ctx.db.insert("benchmark_case_results", {
            "run_id": run_id, "kind": kind, "case_name": case_name,
            "status": result.get("status", "unknown"),
            "result_json": json.dumps(result, default=str),
            "created_at": time.time()})
    except Exception as exc:  # persistence must not corrupt scoring flow
        log.warning("benchmark case persistence failed for %s: %s", case_name, exc)


def _load_case_results(ctx, run_id: str, kind: str) -> dict[str, dict]:
    rows = ctx.db.query(
        "SELECT case_name, result_json FROM benchmark_case_results "
        "WHERE run_id = ? AND kind = ? ORDER BY id", (run_id, kind))
    out = {}
    for r in rows:
        try:
            out[r["case_name"]] = json.loads(r["result_json"])
        except ValueError:
            continue
    return out


def stage_corpus_without_answers(corpus: Path, work_root: Path) -> Path:
    """CR-019: copy corpus for audit staging EXCLUDING every ground-truth
    artifact (manifest.json). Held-out answers must be physically
    inaccessible to agents — isolation is enforced by construction, not by a
    configuration flag."""
    staging = work_root / "staging"
    staging.mkdir(parents=True, exist_ok=True)
    for case_dir in corpus.iterdir():
        if not case_dir.is_dir():
            continue
        dest = staging / case_dir.name
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(case_dir, dest,
                        ignore=shutil.ignore_patterns("manifest.json"))
    # defense in depth: no staged file may contain the word 'ground_truth'
    for f in staging.rglob("*"):
        if f.is_file():
            try:
                with f.open("rb") as stream:
                    head = stream.read(4096)
                if b"ground_truth" in head:
                    raise RuntimeError(
                        f"ground-truth leak in staged corpus: {f}")
            except OSError:
                continue
    return staging


def _job_analyzer_accounting(ctx, job_id: int) -> dict:
    """CR-098: analyzer run statuses straight from the durable analyzer_runs
    table for this audit job."""
    rows = ctx.db.query(
        "SELECT analyzer_id, status, finding_count, error FROM analyzer_runs "
        "WHERE job_id = ?", (job_id,))
    return analyzer_status_accounting([dict(r) for r in rows])


def _run_deterministic(ctx, corpus: Path, truth: dict,
                       resume_run_id: str | None = None) -> dict:
    from coderaven.analyzers.registry import run_selected

    run_id = resume_run_id or f"det-{_uuid.uuid4().hex[:10]}"  # standalone callers
    work_root = Path(ctx.config.work_dir) / "benchmarks"
    work_root.mkdir(parents=True, exist_ok=True)
    staging_dir = stage_corpus_without_answers(corpus, work_root)
    per_case = _load_case_results(ctx, run_id, "deterministic")
    resumed = sorted(per_case.keys())
    # CR-138: ACTUAL per-analyzer execution outcomes of THIS run — the
    # containment observations derive from these, never from registry
    # resolution or unrelated historical records.
    execution_statuses: list = []
    totals = {"detected": 0, "expected": 0, "false_positives": 0, "duplicates": 0}
    measured_false_positives = []
    for case_name, gts in truth.items():
        if case_name in per_case:
            # CR-099: durable resume — this case was already scored
            score = per_case[case_name].get("score") or {}
            totals["detected"] += score.get("detected") or 0
            totals["expected"] += score.get("expected_defects") or 0
            if score.get("false_positives") is not None:
                measured_false_positives.append(score["false_positives"])
            totals["duplicates"] += score.get("duplicates") or 0
            continue
        work_copy = work_root / f"det-{case_name}"
        if work_copy.exists():
            shutil.rmtree(work_copy)
        shutil.copytree(staging_dir / case_name, work_copy)
        files = []
        from coderaven.repo.languages import detect_language

        for p in work_copy.rglob("*"):
            if p.is_file():
                lang, _grammar = detect_language(p)
                files.append({"path": p.relative_to(work_copy).as_posix(),
                              "language": lang, "excluded": False, "binary": False})
        out = run_selected(DETERMINISTIC_ANALYZERS, work_copy, files, 300,
                           consent=BENCHMARK_CONSENT)
        findings = []
        statuses = []
        for analyzer_id, fnds, result in out:
            statuses.append({"analyzer_id": analyzer_id, "status": result.status,
                             "finding_count": result.finding_count,
                             "error": result.error})
            if result.status == "completed":
                for f in fnds:
                    d = f.to_dict()
                    d["analyzer"] = analyzer_id
                    findings.append(d)
        accounting = analyzer_status_accounting(statuses)
        execution_statuses.extend(
            {"case": case_name, "analyzer_id": s["analyzer_id"],
             "status": s["status"]} for s in statuses)
        score = _case_score(findings, gts, clean_case=not gts)
        # CR-098: an unavailable analyzer never establishes a clean scan —
        # a "no findings" case with missing analyzers is a PARTIAL scan.
        scan_state = ("full" if accounting["clean_scan_valid"]
                      else "partial" if accounting["analyzers_selected"] else "none")
        per_case[case_name] = {"score": score, "findings": findings[:50],
                               "status": "completed",
                               "scan_state": scan_state,
                               "analyzer_accounting": accounting}
        _persist_case(ctx, run_id, "deterministic", case_name, per_case[case_name])
        totals["detected"] += score["detected"]
        totals["expected"] += score["expected_defects"]
        if score.get("false_positives") is not None:
            measured_false_positives.append(score["false_positives"])
        totals["duplicates"] += score.get("duplicates") or 0
    totals["false_positive_cases_measured"] = len(measured_false_positives)
    totals["false_positive_cases_expected"] = len(truth)
    totals["false_positives"] = (sum(measured_false_positives)
                                 if truth and len(measured_false_positives) == len(truth) else None)
    totals["recall"] = totals["detected"] / totals["expected"] if totals["expected"] else None
    clean_cases = {c: r for c, r in per_case.items() if not truth.get(c)}
    clean_full_scans = [c for c, r in clean_cases.items() if r.get("scan_state") == "full"]
    full_scan_counts = [clean_cases[case].get("score", {}).get("false_positives")
                        for case in clean_full_scans]
    full_scan_total = (sum(full_scan_counts)
                       if full_scan_counts and all(value is not None for value in full_scan_counts)
                       else None)
    return {"per_case": per_case, "aggregate": totals,
            "run_id": run_id, "resumed_cases": resumed,
            "execution_analyzer_statuses": execution_statuses,
            "clean_controls": {"cases": sorted(clean_cases),
                               "full_scans": sorted(clean_full_scans),
                               "false_positives_on_full_scans": full_scan_total,
                               "full_scans_with_false_positive_count": sum(
                                   value is not None for value in full_scan_counts),
                               "note": ("false-positive totals on clean controls are only "
                                        "meaningful for full scans (CR-098): a partial "
                                        "scan cannot support a clean verdict")},
            "holdout_isolation": "ground-truth manifests excluded from staging",
            "note": "deterministic track: no AI involved; scores reflect the selected "
                    f"analyzers only ({', '.join(DETERMINISTIC_ANALYZERS)})"}


def _hash_text(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode()).hexdigest()


def _aggregate_ai(per_case: dict, truth: dict, counts: dict) -> dict:
    """CR-123: THE authoritative ai-track aggregation. Both uninterrupted
    and resumed execution reconstruct every aggregate from the durable
    per-case records through THIS function — scoring semantics are
    identical by construction. Undefined metrics stay explicitly None."""
    totals = {"intended": counts["intended"], "completed": 0, "failed": 0,
              "timed_out": 0, "skipped": 0, "detected": 0, "expected": 0,
              "false_positives": 0, "duplicates": 0, "tokens": 0,
              "ai_detected": 0, "analyzer_detected": 0,
              "combined_detected": 0, "ai_incremental": 0,
              "verification_correct": 0, "verification_incorrect": 0,
              "verification_abstentions": 0, "verification_unresolved": 0,
              "verification_unresolvable": 0, "verifications": 0,
              "verification_decisions": 0}
    measured_false_positives = []
    for case_name in sorted(truth.keys()):
        prev = per_case.get(case_name) or {}
        st = prev.get("status", "unknown")
        if st == "completed":
            totals["completed"] += 1
        elif st in totals:
            totals[st] += 1
        score = prev.get("ai", prev.get("score")) or {}
        combined = prev.get("combined") or {}
        det = prev.get("analyzer") or {}
        totals["tokens"] += prev.get("tokens") or 0
        totals["ai_detected"] += score.get("detected") or 0
        totals["analyzer_detected"] += det.get("detected") or 0
        # CR-109: the aggregate detection count IS the union of matched
        # ground-truth identities — a defect seen by both tracks counts
        # ONCE, so recall can never exceed 100%.
        combined_n = combined.get("combined_detected") or 0
        totals["detected"] += combined_n
        totals["combined_detected"] += combined_n
        totals["ai_incremental"] += combined.get("ai_incremental") or 0
        totals["expected"] += score.get("expected_defects") or 0
        ai_fp, analyzer_fp = score.get("false_positives"), det.get("false_positives")
        if ai_fp is not None and analyzer_fp is not None:
            measured_false_positives.append(ai_fp + analyzer_fp)
        totals["duplicates"] += ((score.get("duplicates") or 0)
                                 + (det.get("duplicates") or 0))
        ver = prev.get("verification") or {}
        # CR-123: verification abstentions, unresolved outcomes and decision
        # counts are preserved on resume exactly as in uninterrupted runs.
        totals["verification_correct"] += ver.get("correct") or 0
        totals["verification_incorrect"] += ver.get("incorrect") or 0
        totals["verification_abstentions"] += ver.get("abstentions") or 0
        totals["verification_unresolved"] += ver.get("unresolved") or 0
        totals["verification_unresolvable"] += ver.get("unresolvable_positive") or 0
        totals["verification_decisions"] += ver.get("decisions_total") or 0
        totals["verifications"] += ((ver.get("decisions_total") or 0)
                                    + (ver.get("abstentions") or 0))
    totals["false_positive_cases_measured"] = len(measured_false_positives)
    totals["false_positive_cases_expected"] = len(truth)
    totals["false_positives"] = (sum(measured_false_positives)
                                 if truth and len(measured_false_positives) == len(truth) else None)
    return totals


def _capability_activation(ctx, job_id: int) -> dict:
    """CR-116/117/133: ACTUAL production capability activation for one audit
    job — observed evidence (structured requests sent — schema-bearing or
    not, retrieval sections delivered, graph channel, verification
    workflow, merge algorithm, incremental scope, adaptive plan), recorded
    per job from durable execution records, never from requested
    configuration."""
    act: dict = {}
    try:
        row = ctx.db.query_one(
            "SELECT COALESCE(SUM(constrained), 0) AS used, COUNT(*) AS total "
            "FROM structured_events WHERE job_id = ?", (job_id,))
        if row:
            act["constrained_requests"] = row["used"] or 0
            act["structured_requests"] = row["total"] or 0
    except Exception:
        pass
    # CR-133: compact-schemas activation — compact per-role response
    # contracts actually delivered vs the comprehensive BatchReport contract
    try:
        row = ctx.db.query_one(
            "SELECT SUM(CASE WHEN schema_name = 'BatchReport' THEN 1 "
            "ELSE 0 END) AS batch, SUM(CASE WHEN schema_name != "
            "'BatchReport' THEN 1 ELSE 0 END) AS compact "
            "FROM structured_events WHERE job_id = ?", (job_id,))
        if row:
            act["batch_reports"] = row["batch"] or 0
            act["compact_responses"] = row["compact"] or 0
    except Exception:
        pass
    try:
        _row = ctx.db.query_one(
            "SELECT checkpoint_json FROM jobs WHERE id = ?", (job_id,))
        cp = json.loads((dict(_row) if _row else {}).get(
            "checkpoint_json") or "{}")
        sd = cp.get("stage_data") or {}
        ai = sd.get("ai_analysis") or {}
        roles = ai.get("roles") or {}
        act["retrieval_sections"] = sum(
            (s.get("retrieval") or {}).get("sections_delivered", 0)
            for s in roles.values())
        act["graph_channel"] = any(
            (s.get("retrieval") or {}).get("graph") for s in roles.values())
        act["investigations"] = sum(
            len(s.get("investigations") or []) for s in roles.values())
        ver = sd.get("verification") or {}
        act["verification_mode"] = ver.get("mode")
        act["verification_operations"] = sum(
            ver.get(k) or 0 for k in ("confirmed", "refuted",
                                      "inconclusive", "unavailable"))
        act["merge_strategy"] = (sd.get("dedup") or {}).get("strategy")
        act["incremental"] = bool((sd.get("prepare") or {}).get("incremental"))
        act["changed_files"] = ((sd.get("prepare") or {}).get("incremental")
                                or {}).get("changed_files")
        # CR-133: adaptive-orchestration activation — an actual persisted
        # plan with role selection, not the profile configuration
        act["adaptive_plan"] = bool(sd.get("adaptive_plan"))
    except Exception:
        pass
    return act


def _activation_summary(activation: dict) -> dict:
    """CR-117/CR-133: run-level activation evidence (did the arms actually
    differ?). Counts collapse to {min, max}; flags/modes aggregate."""
    if not activation:
        return {}
    vals = list(activation.values())
    out: dict = {}
    for k in ("constrained_requests", "structured_requests",
              "retrieval_sections", "investigations", "changed_files",
              "compact_responses", "batch_reports",
              "verification_operations"):
        vs = [v.get(k) for v in vals if v.get(k) is not None]
        out[k] = {"min": min(vs) if vs else None, "max": max(vs) if vs else None}
    out["graph_channel_any"] = any(bool(v.get("graph_channel")) for v in vals)
    modes = {v.get("verification_mode") for v in vals}
    strategies = {v.get("merge_strategy") for v in vals}
    out["verification_modes"] = sorted(m for m in modes if m)
    out["merge_strategies"] = sorted(s for s in strategies if s)
    out["incremental_any"] = any(bool(v.get("incremental")) for v in vals)
    # CR-133: adaptive-orchestration activation evidence
    out["adaptive_plan_any"] = any(bool(v.get("adaptive_plan"))
                                   for v in vals)
    return out


async def _run_ai(ctx, corpus: Path, truth: dict, provider: str | None,
                  model: str | None, resume_run_id: str | None = None,
                  job_config_overrides: dict | None = None) -> dict:
    from coderaven.repo import ingest

    run_id = resume_run_id or f"ai-{_uuid.uuid4().hex[:10]}"  # standalone callers
    work_root = Path(ctx.config.work_dir) / "benchmarks"
    work_root.mkdir(parents=True, exist_ok=True)
    # CR-019: agents audit a staging copy WITHOUT ground-truth manifests
    staging_dir = stage_corpus_without_answers(corpus, work_root)
    intended = sorted(truth.keys())
    per_case = _load_case_results(ctx, run_id, "ai_inference")
    resumed = sorted(per_case.keys())
    counts = {"intended": len(intended), "completed": 0, "failed": 0,
              "timed_out": 0, "skipped": 0, "invalid_scoring": 0}
    for _case, prev in per_case.items():
        st = prev.get("status", "unknown")
        if st in counts:
            counts[st] += 1
        if prev.get("score", {}).get("invalid_scoring"):
            counts["invalid_scoring"] += 1
    # CR-123: NO inline totals here — the single authoritative aggregation
    # below reconstructs EVERY aggregate from the durable per-case records,
    # so resumed and uninterrupted runs share identical scoring semantics.
    activation: dict = {}
    # CR-138: the jobs THIS run created — containment and activation
    # evidence must bind to exactly these, never to historical records.
    execution_job_ids: dict = {}
    for case_name, gts in sorted(truth.items()):
        if case_name in per_case:
            # CR-099: durable resume — previously scored case, never re-run
            continue
        try:
            local = ingest.ingest_local(str(staging_dir / case_name),
                                        Path(ctx.config.repos_dir), f"b-{run_id}-{case_name}")
        except Exception as exc:
            per_case[case_name] = {"error": f"ingest failed: {exc}", "status": "failed"}
            counts["failed"] += 1
            _persist_case(ctx, run_id, "ai_inference", case_name, per_case[case_name])
            continue
        name = f"b-{run_id}-{case_name}"
        rid = ctx.db.insert("repositories", {
            "name": name, "source_type": "local", "local_path": str(local),
            "created_at": time.time(), "updated_at": time.time()})
        snap_id = ctx.snapshots.create(rid, label=f"bench-{case_name}")
        job_id = ctx.db.insert("jobs", {
            "repo_id": rid, "snapshot_id": snap_id, "mode": "full_repository",
            "status": "queued",
            "config_json": json.dumps({**{"provider": provider, "model": model,
                                          "analyzers": DETERMINISTIC_ANALYZERS,
                                          "max_files": 200},
                                       **(job_config_overrides or {})}),
            "checkpoint_json": "{}", "created_at": time.time()})
        execution_job_ids[case_name] = job_id
        ctx.job_manager.enqueue(job_id)
        # Outer poll is independent of the provider per-request timeout
        # (config ``timeout``, 600s). A 600s waiter previously cancelled
        # still-running authorized requests and recorded timed_out while
        # the job continued. Wait for a terminal status up to 4h; do not
        # treat cancelled/incomplete jobs as successful.
        timed_out = False
        row = None
        for _ in range(14400):
            await asyncio.sleep(1.0)
            row = ctx.db.query_one("SELECT status FROM jobs WHERE id = ?", (job_id,))
            if row["status"] in ("completed", "failed", "cancelled"):
                break
        else:
            timed_out = True
        if timed_out or row["status"] != "completed":
            status = "timed_out" if timed_out else f"failed ({row['status']})"
            per_case[case_name] = {"error": f"audit job {status}", "status":
                                   "timed_out" if timed_out else "failed"}
            if timed_out:
                counts["timed_out"] += 1
            else:
                counts["failed"] += 1
            # CR-099: failed and timed-out cases are PERSISTED — they stay
            # in the denominators and never silently disappear
            _persist_case(ctx, run_id, "ai_inference", case_name, per_case[case_name])
            continue
        counts["completed"] += 1
        # CR-095: the scoring query includes category + origin_tool — the
        # matcher's semantic identity needs them; omitting them previously
        # distorted results silently.
        findings = [dict(r) for r in ctx.db.query(
            "SELECT uid, title, severity, category, file_path, line_start, "
            "status, origin_type, origin_tool FROM findings WHERE job_id = ?",
            (job_id,))]
        # CR-019: AI-generated and deterministic findings scored SEPARATELY
        ai_findings = [f for f in findings if f.get("origin_type") == "ai"]
        det_findings = [f for f in findings if f.get("origin_type") != "ai"]
        ai_score = _case_score(ai_findings, gts, clean_case=not gts)
        det_score = _case_score(det_findings, gts, clean_case=not gts)
        # CR-094: combined scoring = UNION of matched ground-truth identities
        try:
            combined = combined_case_score({"ai": ai_score,
                                            "deterministic": det_score})
        except ScoringSchemaError as exc:
            combined = {"error": str(exc), "combined_detected": 0,
                        "combined_recall": None, "ai_incremental": 0}
        usage = ctx.db.query_one(
            "SELECT COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS tokens "
            "FROM agent_runs WHERE job_id = ?", (job_id,))
        tokens = usage["tokens"] if usage else 0
        # CR-097: verification decisions classified, not flattened —
        # abstentions and unresolved findings are reported separately and
        # never silently graded as incorrect.
        ver = score_verification(findings, gts, gt_complete=True)
        accounting = _job_analyzer_accounting(ctx, job_id)
        act = _capability_activation(ctx, job_id)
        activation[case_name] = act
        per_case[case_name] = {"status": "completed", "tokens": tokens,
                               "ai": ai_score, "analyzer": det_score,
                               "combined": combined,
                               "verification": ver,
                               "analyzer_accounting": accounting,
                               "capability_activation": act}
        _persist_case(ctx, run_id, "ai_inference", case_name, per_case[case_name])
    totals = _aggregate_ai(per_case, truth, counts)
    totals["capability_activation"] = activation
    totals["activation_summary"] = _activation_summary(activation)
    # CR-099: denominators are explicit. completed + failed + timed_out +
    # skipped = intended; incomplete cases are reported and can never
    # silently vanish from the aggregate.
    totals["incomplete"] = (totals["intended"] - totals["completed"])
    totals["expected"] = totals.get("expected", 0)
    totals["recall"] = totals["detected"] / totals["expected"] if totals["expected"] else None
    # CR-094: combined recall uses the union of matched identities and can
    # never exceed 100%.
    totals["combined_recall"] = (totals["combined_detected"] / totals["expected"]
                                 if totals["expected"] else None)
    ai_expected = totals["expected"]
    totals["ai_recall"] = totals["ai_detected"] / ai_expected if ai_expected else None
    fp = totals["false_positives"]
    tot_claims = totals["detected"] + fp if fp is not None else None
    totals["precision"] = totals["detected"] / tot_claims if tot_claims else None
    totals["note_precision"] = ("detected is the union of matched ground-truth "
                               "identities (CR-109); false_positives count "
                               "unmatched non-info claims per track")
    totals["false_positive_rate"] = (totals["false_positives"] / tot_claims) if tot_claims else None
    totals["duplicate_finding_rate"] = (totals["duplicates"] / tot_claims) if tot_claims else None
    graded = (totals["verification_correct"] + totals["verification_incorrect"])
    totals["verification_accuracy"] = (totals["verification_correct"] / graded
                                       if graded else None)
    totals["verification_conclusion_rate"] = (
        totals["verifications"] / max(1, totals["expected"] + fp) if fp is not None else None)
    precision, recall = totals["precision"], totals["recall"]
    totals["f1"] = (2 * precision * recall / (precision + recall) if precision + recall else 0.0
                    ) if precision is not None and recall is not None else None
    totals["completeness"] = (totals["completed"] / totals["intended"]
                              if totals["intended"] else None)
    partial = totals["incomplete"] > 0
    # CR-137: trusted evidence that actual model inference executed for
    # THIS run's jobs (agent_runs are the durable inference records). A
    # run without inference evidence is classified "unknown", never
    # "genuine".
    agent_inference_executed = False
    job_ids = sorted(execution_job_ids.values())
    if job_ids:
        try:
            placeholders = ",".join("?" * len(job_ids))
            row = ctx.db.query_one(
                "SELECT COUNT(DISTINCT job_id) AS n FROM agent_runs "  # nosec B608 - only the placeholder count is interpolated; values are bound via ?
                f"WHERE job_id IN ({placeholders})", tuple(job_ids))
            agent_inference_executed = bool(row and row["n"])
        except Exception:
            agent_inference_executed = False
    # CR-133: activation evidence carries its execution binding.
    if isinstance(totals.get("activation_summary"), dict):
        totals["activation_summary"]["bound_jobs"] = job_ids
    return {"per_case": per_case, "aggregate": totals,
            "run_id": run_id, "resumed_cases": resumed,
            "partial_run": partial,
            "execution_job_ids": execution_job_ids,
            "agent_inference_executed": agent_inference_executed,
            "holdout_isolation": ("ground-truth manifests excluded from staging "
                                  "(CR-019); isolation enforced by construction"),
            "note": ("ai_inference track: ground truth used only for post-hoc "
                     "scoring; benchmark completeness "
                     f"{totals['completeness']} — an incomplete run is NOT reported "
                     "as a successful complete run"
                     + ("; PARTIAL RUN — diagnostic metrics only" if partial else ""))}
