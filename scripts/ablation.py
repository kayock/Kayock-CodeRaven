"""Genuine ablation experiments (1.1.1 CR-111).

An ablation is NOT "a capability is configured" — it is TWO RUNS of the SAME
corpus under configurations that differ ONLY in the declared experimental
variable, with raw results, deltas, run identities and observed variance
recorded. A capability is labelled `measured` only when both configurations
actually executed to completion; otherwise it is `pending_live_model` or
`failed` — never silently measured.

Real executor (default): full ai_inference benchmark runs through the
PRODUCTION audit engine, with the capability toggles passed as real job
configuration overrides. Non-AI capabilities (patch mode, dedup strategy,
incremental review) require an audit with findings — they execute through
the same real path when inference is available and are honestly pending
otherwise. Fixture executors (tests) must only be used to establish that
both configurations EXECUTE and DIFFER in the intended capability.

Usage:
  python scripts/ablation.py --corpus expanded --provider NAME --model NAME
                             [--trials N] [--only capability_key]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

ABLATIONS = [
    {"key": "constrained_generation",
     "question": "provider-native constrained output vs prompt-only JSON",
     "a": {"_label": "prompt_only",
           "_overrides": {"response_mode": "batch", "constrained_output": False}},
     "b": {"_label": "constrained",
           "_overrides": {"response_mode": "batch", "constrained_output": True}},
     "variable": "constrained_output",
     "requires_ai": True},
    {"key": "compact_schemas",
     "question": "single large BatchReport vs narrow compact responses",
     "a": {"_label": "batch_report",
           "_overrides": {"response_mode": "batch", "constrained_output": True}},
     "b": {"_label": "compact",
           "_overrides": {"response_mode": "compact", "constrained_output": True}},
     "variable": "response_mode",
     "requires_ai": True},
    {"key": "retrieval",
     "question": "sequential related-file context vs lexical relevance-ranked retrieval",
     "a": {"_label": "sequential_context",
           "_overrides": {"retrieval_context": False, "graph_context": False}},
     "b": {"_label": "lexical_retrieval",
           "_overrides": {"retrieval_context": True, "graph_context": False}},
     "variable": "retrieval_context",
     "requires_ai": True},
    {"key": "repository_graph",
     "question": "lexical retrieval only vs graph-assisted retrieval",
     "a": {"_label": "lexical_only",
           "_overrides": {"retrieval_context": True, "graph_context": False}},
     "b": {"_label": "graph_assisted",
           "_overrides": {"retrieval_context": True, "graph_context": True}},
     "variable": "graph_context",
     "requires_ai": True},
    {"key": "agent_routing",
     "question": "fixed exhaustive multi-agent vs adaptive profile routing",
     "a": {"_label": "fixed_roles",
           "_overrides": {"review_profile": "exhaustive_audit"}},
     "b": {"_label": "adaptive",
           "_overrides": {"review_profile": "intelligent_audit"}},
     "variable": "review_profile",
     "requires_ai": True},
    {"key": "adversarial_verification",
     "question": "flat verification prompt vs focused investigation pack + adversarial critique",
     "a": {"_label": "flat_verification",
           "_overrides": {"verification_mode": "flat"}},
     "b": {"_label": "focused_critique",
           "_overrides": {"verification_mode": "focused"}},
     "variable": "verification_mode",
     "requires_ai": True},
    {"key": "patch_generation",
     "question": "model-generated unified diffs vs structured edit specs",
     "a": {"_label": "unified_diff", "_overrides": {"patch_mode": "unified_diff"}},
     "b": {"_label": "edit_spec", "_overrides": {"patch_mode": "edit_spec"}},
     "variable": "patch_mode",
     "contract": "patch",
     "requires_ai": True,
     "evaluator": "patch"},
    {"key": "deduplication",
     "question": "legacy exact-key-only merge vs layered conservative merge",
     "a": {"_label": "legacy_merge", "_overrides": {"merge_strategy": "legacy"}},
     "b": {"_label": "layered_merge", "_overrides": {"merge_strategy": "layered"}},
     "variable": "merge_strategy",
     "requires_ai": True},
    {"key": "incremental_review",
     "question": "full rerun vs dependency-aware incremental review (equivalent base/head revisions)",
     "a": {"_label": "full_rerun", "_overrides": {}},
     "b": {"_label": "incremental", "_overrides": {"incremental_review": True}},
     "variable": "incremental_review",
     "contract": "incremental",
     "requires_ai": True,
     "evaluator": "incremental"},
]



# CR-118: explicit experiment lifecycle. "measured" no longer exists —
# the honest terminal state is completed_comparable, and ONLY that state
# may publish aggregate deltas.
LIFECYCLE = ("pending", "running", "completed_comparable",
             "completed_incompatible", "incomplete", "failed",
             "pending_live_model", "unsupported")

# CR-119: an experiment's declared variable may drag dependent provenance
# fields with it (e.g. changing the model changes its digest).
EXPERIMENT_VARIABLE_FIELDS = {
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
}


def _recall_of(record: dict) -> float | None:
    agg = (record.get("results") or {}).get("aggregate") or {}
    return agg.get("combined_recall", agg.get("recall"))


def _activation_of(record: dict) -> dict:
    agg = (record.get("results") or {}).get("aggregate") or {}
    return agg.get("activation_summary") or {}


def _patch_setup(ctx, provider, model, corpus) -> dict:
    """CR-128: establish the immutable patch-evaluation manifest BEFORE any
    arm executes. ONE qualifying audit produces the findings; both arms
    receive EXACTLY these findings, bound to case identities, repository
    revision and snapshot. The manifest records content hashes, never
    runtime identities as corpus identity."""
    import asyncio as _asyncio

    from coderaven.benchmarks.qualification import build_manifest
    from coderaven.benchmarks.runner import run_benchmark

    run = _asyncio.run(run_benchmark(ctx, "ai_inference", provider=provider,
                                     model=model, corpus=corpus,
                                     job_config_overrides={
                                         "response_mode": "batch",
                                         "constrained_output": True}))
    if run.get("error"):
        raise RuntimeError(run["error"][:200])
    run_id = run["results"]["run_id"]
    cases = []
    for r in ctx.db.query(
            "SELECT id, name FROM repositories WHERE name LIKE ? ORDER BY id",
            (f"b-{run_id}-%",)):
        case_name = r["name"][len(f"b-{run_id}-"):]
        job = ctx.db.query_one(
            "SELECT id, snapshot_id FROM jobs WHERE repo_id = ? "
            "ORDER BY id DESC LIMIT 1", (r["id"],))
        if job is None:
            continue
        repo = ctx.db.query_one(
            "SELECT local_path FROM repositories WHERE id = ?", (r["id"],))
        frows = ctx.db.query(
            "SELECT id, uid, file_path, line_start, line_end, severity, "
            "evidence FROM findings WHERE job_id = ? ORDER BY id",
            (job["id"],))
        cases.append({"case_id": case_name, "job_id": job["id"],
                      "snapshot_id": job["snapshot_id"],
                      "repo_id": r["id"],
                      "repo_path": repo["local_path"] if repo else None,
                      "findings": [dict(f) for f in frows]})
    if not cases or not any(c["findings"] for c in cases):
        raise RuntimeError("audit produced no eligible findings to patch")
    prov = run.get("provenance") or {}
    from coderaven.benchmarks.provenance import _read_version

    manifest = build_manifest(
        experiment_type="patch",
        corpus_version=prov.get("corpus_version"),
        corpus_hash=prov.get("corpus_hash"),
        case_ids=[c["case_id"] for c in cases],
        scorer_version="patch-eval-1",
        provider=provider, model=model,
        repo_snapshot_ids={c["case_id"]: c["snapshot_id"] for c in cases},
        execution_conditions={"audit_run": run_id})
    manifest["cases"] = cases
    manifest["provider"] = provider
    manifest["model"] = model
    manifest["coderaven_version"] = _read_version(
        Path(__file__).resolve().parent.parent)
    return manifest


def _run_behavioral_oracle(work_dir, test_file: str) -> dict:
    """CR-134: execute the case's behavioral oracle through the PRODUCTION
    sandbox path (coderaven.testing.sandbox.run_sandboxed — the same
    executor the repository test runners use), with honest outcome
    classification (CR-002 semantics) and the containment tier actually
    applied recorded per execution."""
    import xml.etree.ElementTree as ET

    from coderaven.testing.sandbox import SandboxRefused, run_sandboxed

    junit = work_dir / "_oracle_junit.xml"
    args = [sys.executable, "-m", "pytest", test_file, "-q",
            f"--junitxml={junit}"]
    try:
        res = run_sandboxed(args, work_dir, timeout=300, allow_network=False)
    except SandboxRefused as exc:
        return {"outcome": "refused", "containment": None,
                "error": str(exc)[:200], "failed_tests": None,
                "failed_identities": None}
    level = res.get("sandbox_level")
    out = {"outcome": None, "containment": level,
           "exit_code": res.get("exit_code"),
           "failed_tests": None, "passed_tests": None,
           "failed_identities": None}
    code = res.get("exit_code")
    if junit.exists():
        try:
            root = ET.parse(junit).getroot()  # nosec B314 - junit XML produced by our own sandboxed runner (see ruff.toml S314)
            suites = root.findall(".//testsuite") or [root]
            failures = sum(int(s.get("failures") or 0) + int(
                s.get("errors") or 0) for s in suites)
            passed = sum(int(s.get("tests") or 0) for s in suites) - failures
            out["failed_tests"] = failures
            out["passed_tests"] = max(0, passed)
            out["failed_identities"] = _junit_failed_identities(root)
        except ET.ParseError:
            pass
    if code == 0:
        out["outcome"] = "passed"
    elif code == 1:
        out["outcome"] = "failed_tests"
    elif code == 2:
        out["outcome"] = "collection_error"
    elif code in (3, 4):
        out["outcome"] = "no_tests_collected" if code == 4 \
            else "interrupted"
    elif code == 5:
        out["outcome"] = "no_tests_collected"
    else:
        out["outcome"] = f"exit_{code}"
    return out


def _junit_failed_identities(root) -> list[str]:
    """Stable identities of failing/erroring junit testcases. Counts are
    diagnostic only — regression detection compares these identities."""
    ids: list[str] = []
    for case in root.findall(".//testcase"):
        if case.find("failure") is None and case.find("error") is None:
            continue
        cls = case.get("classname") or ""
        name = case.get("name") or ""
        ids.append(f"{cls}::{name}" if cls else name)
    return sorted(ids)


def _is_behavioral_regression(before: dict | None, after: dict | None) -> bool:
    """A newly failing test identity is a regression even when the failure
    COUNT is unchanged because an unrelated failure was corrected."""
    if not before or not after:
        return False
    if after.get("outcome") == "passed":
        return False
    before_ids = before.get("failed_identities")
    after_ids = after.get("failed_identities")
    if before_ids is None or after_ids is None:
        return False
    return bool(set(after_ids) - set(before_ids))


def _evaluate_patch_side(ctx, manifest: dict, ablation, side: str,
                         spec: dict) -> dict:
    """CR-128/CR-134/CR-135/CR-136: one arm executes the PRODUCTION repair
    workflow per finding — RepairEngine.propose (structured validation +
    integrity hash) → authorized RepairEngine.apply into the disposable
    working copy (integrity revalidation, git-apply with result checking)
    → syntax check → REAL before/after behavioral oracle execution through
    the production sandbox → regression comparison. The original repository
    is never modified; a patch hash establishes IDENTITY, never validity;
    source-text change, evidence disappearance or syntax validity NEVER
    establish behavioral repair — only an executed oracle does. Without a
    behavioral oracle the repair outcome stays explicitly unresolved."""
    import shutil as _shutil
    import tempfile as _tempfile
    import time as _time
    import uuid as _uuid
    from pathlib import Path

    mode = spec["_overrides"]["patch_mode"]
    m = {"findings_selected": 0, "proposals": 0, "valid_proposals": 0,
         "applied": 0, "behavioral_repair": 0, "behavioral_tests_executed": 0,
         "regressions": 0, "unresolved": 0, "stale_edits_rejected": 0,
         "oracles_available": 0, "defects_demonstrated_before": 0}
    execution_records: list = []
    t0 = _time.time()
    for case in manifest["cases"]:
        oracle_file = None
        repo_dir = Path(case["repo_path"] or "")
        for candidate in ("tests.py", "test_app.py"):
            if (repo_dir / candidate).exists():
                oracle_file = candidate
                break
        if oracle_file:
            m["oracles_available"] += 1
        for f in case["findings"]:
            m["findings_selected"] += 1
            rec: dict = {"finding_uid": f["uid"], "case": case["case_id"],
                         "job_id": case["job_id"],
                         "snapshot_id": case["snapshot_id"]}
            try:
                # ---- 1. production proposal workflow (validation + hash)
                patch_id = asyncio.run(ctx.repair.propose(
                    f["id"], case["job_id"], manifest["provider"],
                    patch_mode=mode))
                prow = dict(ctx.db.query_one(
                    "SELECT * FROM patches WHERE id = ?", (patch_id,)) or {})
                rec["patch_id"] = patch_id
                rec["patch_hash"] = prow.get("patch_hash")
                m["proposals"] += 1
                # identity never counts as validity: a VALID proposal is one
                # that carries the production validation-time integrity hash
                if prow.get("patch_hash") and \
                        (prow.get("patch_text") or prow.get("diff")):
                    m["valid_proposals"] += 1
                else:
                    m["unresolved"] += 1
                    rec["outcome"] = "no_valid_proposal"
                    execution_records.append(rec)
                    continue
                # ---- 2. BEFORE oracle: demonstrate the defect on a
                # disposable copy of the ORIGINAL source
                before = None
                if oracle_file:
                    before_dir = Path(_tempfile.mkdtemp(prefix="patchbefore-"))
                    _shutil.copytree(repo_dir, before_dir, dirs_exist_ok=True)
                    before = _run_behavioral_oracle(before_dir, oracle_file)
                    _shutil.rmtree(before_dir, ignore_errors=True)
                    rec["oracle_before"] = before
                    m["behavioral_tests_executed"] += 1
                    if before["outcome"] == "failed_tests":
                        m["defects_demonstrated_before"] += 1
                # ---- 3. production application: authorized, disposable,
                # integrity-revalidated, result-checked
                apply_res = ctx.repair.apply(patch_id, approve=True)
                rec["apply_status"] = apply_res.get("status")
                if not apply_res.get("applied"):
                    if apply_res.get("status") == "failed":
                        m["stale_edits_rejected"] += 1
                    else:
                        m["unresolved"] += 1
                    execution_records.append(rec)
                    continue
                m["applied"] += 1
                work_copy = Path(apply_res.get("working_copy") or "")
                if not work_copy.exists():
                    m["unresolved"] += 1
                    execution_records.append(rec)
                    continue
                # ---- 4. syntax check on the production working copy
                import py_compile

                target = work_copy / (f["file_path"] or "")
                try:
                    if target.exists():
                        py_compile.compile(str(target), doraise=True)
                except py_compile.PyCompileError:
                    m["unresolved"] += 1
                    rec["outcome"] = "syntax_invalid_after_apply"
                    execution_records.append(rec)
                    continue
                # ---- 5. AFTER oracle through the production sandbox
                after = None
                if oracle_file and work_copy.exists():
                    after = _run_behavioral_oracle(work_copy, oracle_file)
                    rec["oracle_after"] = after
                    m["behavioral_tests_executed"] += 1
                    if after["outcome"] == "passed" and before and \
                            before["outcome"] in ("failed_tests",
                                                  "collection_error"):
                        # CR-134: behavioral repair = the executed oracle
                        # FAILED before (defect demonstrated) and PASSES
                        # after the production application. Nothing else
                        # — not a diff, not a hash, not a rename — counts.
                        m["behavioral_repair"] += 1
                    elif _is_behavioral_regression(before, after):
                        # a newly failing test identity is a regression even
                        # when an unrelated failure was corrected (counts
                        # must never conceal a new failure)
                        m["regressions"] += 1
                elif not oracle_file:
                    m["unresolved"] += 1
                    rec["outcome"] = "no_behavioral_oracle"
                    execution_records.append(rec)
                    continue
                rec["outcome"] = "behavioral_repair" if (
                    after and after["outcome"] == "passed") else \
                    (after or {}).get("outcome") or "applied_oracle_missing"
            except Exception as exc:
                m["unresolved"] += 1
                rec["outcome"] = f"error: {str(exc)[:120]}"
            execution_records.append(rec)
    runtime = _time.time() - t0
    sel = max(1, m["findings_selected"])
    mode_label = ablation[side]["_label"]
    # CR-136: the execution tier comes from TRUSTED records — the
    # production proposals ran through real provider inference for these
    # jobs (agent_runs exist), else the tier is unknown.
    tier = "genuine"
    job_ids = [c["job_id"] for c in manifest["cases"]]
    try:
        ph = ",".join("?" * len(job_ids))
        row = ctx.db.query_one(
            "SELECT COUNT(DISTINCT job_id) AS n FROM agent_runs "  # nosec B608 - only the placeholder count is interpolated; values are bound via ?
            f"WHERE job_id IN ({ph})", tuple(job_ids))
        if not (row and row["n"]):
            tier = "unknown"
    except Exception:
        tier = "unknown"
    return {
        "run_id": f"patch-{mode_label}-{_uuid.uuid4().hex[:8]}",
        "experiment_type": "patch",
        "evaluation_manifest_hash": manifest.get("manifest_hash"),
        "evaluation_manifest": {"manifest_hash": manifest.get("manifest_hash"),
                                "case_ids": manifest.get("case_ids")},
        "activation_binding": {"jobs": job_ids,
                               "snapshots": [c["snapshot_id"]
                                             for c in manifest["cases"]]},
        "execution_tier": tier,
        "completion_status": "completed" if m["unresolved"] == 0
        else "completed_with_unresolved_outcomes",
        "provenance": _specialized_provenance(
            ctx, manifest, {"patch_mode": mode},
            scorer="patch-eval-1", tier=tier,
            execution_records=execution_records),
        "corpus_cases": [c["case_id"] for c in manifest["cases"]],
        "experimental_overrides": {"patch_mode": mode},
        "results": {"aggregate": {
            "proposal_rate": m["proposals"] / sel,
            "valid_proposal_rate": m["valid_proposals"] / sel,
            "application_rate": m["applied"] / sel,
            "behavioral_repair_rate": m["behavioral_repair"] / sel,
            "behavioral_tests_executed": m["behavioral_tests_executed"],
            "oracles_available": m["oracles_available"],
            "defects_demonstrated_before": m["defects_demonstrated_before"],
            "regression_rate": m["regressions"] / sel,
            "unresolved_rate": m["unresolved"] / sel,
            "stale_edits_rejected": m["stale_edits_rejected"],
            "runtime": runtime,
            "completeness": 1.0,
            "activation_summary": {
                "patch_workflow_executions": m["applied"],
                "patch_strategies": [mode] if m["proposals"] else [],
                "proposals_attempted": m["proposals"],
                "binding": {"jobs": job_ids}}},
            "partial_run": False,
            "execution_records": execution_records},
        "note": ("production repair workflow exercised end-to-end; "
                 "behavioral repair requires an executed before/after "
                 "oracle; hash = identity only")}


def _specialized_provenance(ctx, manifest: dict, overrides: dict,
                            *, scorer: str, tier: str,
                            execution_records: list | None = None) -> dict:
    """CR-136: complete provenance for a specialized trial — every
    equivalence dimension populated from the ACTUAL configuration and
    execution records (provider settings, prompt identity, containment),
    plus the immutable evaluation-manifest identity. Missing required
    evidence stays None and cannot establish definitive qualification."""
    from coderaven.benchmarks.provenance import (
        PROMPT_TEMPLATE_VERSION,
        _prompt_template_hash,
    )

    prov: dict = {
        "coderaven_version": manifest.get("coderaven_version"),
        "corpus_hash": manifest.get("corpus_hash"),
        "corpus_version": manifest.get("corpus_version"),
        "scorer_version": scorer,
        "prompt_template_hash": _prompt_template_hash(),
        "provider": manifest.get("provider"),
        "provider_backend": None,
        "endpoint": None,
        "model": manifest.get("model"),
        "model_digest": None,
        "model_quantization": None,
        "temperature": None,
        "sampling": None,
        "context_length": None,
        "output_limit": None,
        "review_profile": None,
        "retrieval_strategy": "sequential",
        "verification_config": "focused",
        "containment_tier": None,
        "analyzers": [],
        "experimental_overrides": dict(overrides),
        "evaluation_manifest_hash": manifest.get("manifest_hash"),
        "repo_snapshot_ids": manifest.get("repo_snapshot_ids"),
        "execution_tier": tier,
    }
    # populate the provider-bound fields from the ACTUAL provider config
    try:
        pcfg = ctx.manager.get(manifest.get("provider")).cfg
        prov["provider_backend"] = getattr(pcfg, "type", None)
        prov["endpoint"] = (getattr(pcfg, "base_url", "") or ""
                            ).rstrip("/") or None
        prov["context_length"] = getattr(pcfg, "context_length", None)
        prov["output_limit"] = getattr(pcfg, "max_tokens_per_call", None)
        prov["temperature"] = getattr(pcfg, "temperature", None)
        prov["sampling"] = {"temperature": getattr(pcfg, "temperature", None)}
        prov["prompt_template_version"] = PROMPT_TEMPLATE_VERSION
    except Exception:
        pass
    # review profile: experimental override, else the actual audit config
    profile = overrides.get("review_profile")
    if not profile:
        try:
            profile = getattr(getattr(ctx.config, "audit", None),
                              "review_profile", None)
        except Exception:
            profile = None
    prov["review_profile"] = profile or None
    # requested containment from the actual testing config (never invented)
    try:
        requested = getattr(getattr(ctx.config, "testing", None),
                            "sandbox", None)
    except Exception:
        requested = None
    if requested:
        prov["containment_tier"] = requested
        prov["containment_requested"] = requested
    observed: list[str] = []
    for rec in execution_records or []:
        for key in ("oracle_before", "oracle_after"):
            level = (rec.get(key) or {}).get("containment")
            if level:
                observed.append(level)
    if observed:
        prov["containment_observed"] = sorted(set(observed))
        if not prov.get("containment_tier"):
            unique = sorted(set(observed))
            prov["containment_tier"] = (unique[0] if len(unique) == 1
                                        else "mixed")
    # model digest + quantization from the endpoint when it reports them
    try:
        from coderaven.benchmarks.runner import _probe_model_digest

        digest = _probe_model_digest(ctx, manifest.get("provider"),
                                     manifest.get("model"))
        prov["model_digest"] = digest.get("model_digest")
        prov["model_quantization"] = digest.get("model_quantization")
        if digest.get("digest_note"):
            prov["digest_note"] = digest["digest_note"]
        prov["effective_config"] = {
            "model_digest": digest.get("model_digest"),
            "model_quantization": digest.get("model_quantization"),
            "digest_available": digest.get("digest_available"),
        }
    except Exception:
        pass
    return prov


def _incremental_setup(ctx, provider, model, corpus) -> dict:
    """CR-130: shared immutable incremental manifest — ONE repository,
    equivalent base/head revisions for BOTH arms, content-hash corpus
    identity (snapshot ids are runtime identities, not corpus identity)."""
    import hashlib as _hashlib
    import time as _time
    import uuid as _uuid
    from pathlib import Path

    from coderaven.benchmarks.qualification import build_manifest
    from coderaven.repo import ingest

    if corpus == "expanded":
        from coderaven.benchmarks.corpus_expanded import EXPANDED_DIR
        case_name = "py_payment_defects"
        case_dir = EXPANDED_DIR / case_name
    else:
        from coderaven.benchmarks.corpus import CORPUS_DIR
        case_name = "logic_defect"
        case_dir = CORPUS_DIR / case_name
    if not case_dir.exists():
        raise RuntimeError(f"corpus case {case_name!r} not staged")
    local = ingest.ingest_local(str(case_dir), Path(ctx.config.repos_dir),
                                f"incr-{_uuid.uuid4().hex[:8]}")
    rid = ctx.db.insert("repositories", {
        "name": f"incr-{_uuid.uuid4().hex[:6]}", "source_type": "local",
        "local_path": str(local), "created_at": _time.time(),
        "updated_at": _time.time()})
    base_snap = ctx.snapshots.create(rid, label="base")
    py_files = sorted(local.glob("*.py"))
    if not py_files:
        raise RuntimeError("no python files in corpus case")
    target = py_files[0]
    original = target.read_text(encoding="utf-8")
    target.write_text(original + "\n\n# head revision touch\n",
                      encoding="utf-8")
    head_snap = ctx.snapshots.create(rid, label="head")
    base_files = {f["path"]: f.get("content_hash") or f.get("hash")
                  for f in ctx.snapshots.indexable_files(base_snap)}
    head_files = {f["path"]: f.get("content_hash") or f.get("hash")
                  for f in ctx.snapshots.indexable_files(head_snap)}
    changed = sorted(p for p, h in head_files.items()
                     if base_files.get(p) != h)
    content_hash = _hashlib.sha256(
        json.dumps(sorted(head_files.items()), sort_keys=True,
                   default=str).encode()).hexdigest()
    manifest = build_manifest(
        experiment_type="incremental",
        corpus_version=f"{corpus}:{case_name}",
        corpus_hash=content_hash,
        case_ids=[case_name],
        scorer_version="incremental-eval-1",
        provider=provider, model=model,
        repo_snapshot_ids={"base": base_snap, "head": head_snap},
        execution_conditions={"changed_paths": changed})
    manifest.update({"repo_id": rid, "base_snapshot": base_snap,
                     "head_snapshot": head_snap, "changed_paths": changed,
                     "provider": provider, "model": model,
                     "repo_path": str(local)})
    from coderaven.benchmarks.provenance import _read_version

    manifest["coderaven_version"] = _read_version(
        Path(__file__).resolve().parent.parent)
    return manifest


def _evaluate_incremental_side(ctx, manifest: dict, ablation, side: str,
                               spec: dict) -> dict:
    """CR-130/CR-136: one arm audits the SAME head revision; arm b
    additionally declares the baseline and reviews only changed paths.
    Historical state is established independently per job — no leakage
    between arms. The record carries the COMPLETE measurement contract
    metadata (manifest identity, experiment type, execution tier from
    trusted inference records, binding, provenance)."""
    import json as _json
    import time as _time
    import uuid as _uuid

    from coderaven.audit.sync import run_job_sync

    incremental = side == "b"
    cfg = {"provider": manifest["provider"], "model": manifest["model"],
           "analyzers": [], "max_files": 50, "response_mode": "batch",
           "constrained_output": True}
    if incremental:
        cfg["incremental_review"] = True
    job_id = ctx.db.insert("jobs", {
        "repo_id": manifest["repo_id"],
        "snapshot_id": manifest["head_snapshot"],
        "mode": "quick_review", "status": "queued",
        "config_json": _json.dumps(cfg), "checkpoint_json": "{}",
        "created_at": _time.time()})
    t0 = _time.time()
    job = run_job_sync(ctx, job_id, timeout=240.0)
    runtime = _time.time() - t0
    cp = _json.loads(job.get("checkpoint_json") or "{}")
    sd = cp.get("stage_data") or {}
    prep = sd.get("prepare") or {}
    incr = prep.get("incremental") or {}
    job_cfg = prep.get("job_cfg") or {}
    changed_findings = ctx.db.query(
        "SELECT COUNT(*) AS n FROM findings WHERE job_id = ? AND "  # nosec B608 - only the placeholder count is interpolated; values are bound via ?
        "file_path IN (" + ",".join("?" * len(manifest["changed_paths"]))
        + ")", (job_id, *manifest["changed_paths"])) if manifest[
        "changed_paths"] else [{"n": 0}]
    findings_total = sum(
        r["n"] for r in ctx.db.query(
            "SELECT COUNT(*) AS n FROM findings WHERE job_id = ?",
            (job_id,)))
    # CR-136: execution tier from TRUSTED records — the audit actually ran
    # model inference for this job (agent_runs exist), else unknown.
    tier = "genuine"
    try:
        row = ctx.db.query_one(
            "SELECT COUNT(*) AS n FROM agent_runs WHERE job_id = ?",
            (job_id,))
        if not (row and row["n"]):
            tier = "unknown"
    except Exception:
        tier = "unknown"
    label = ablation[side]["_label"]
    manifest_prov = _specialized_provenance(
        ctx, manifest, {"incremental_review": incremental},
        scorer="incremental-eval-1", tier=tier)
    if job_cfg.get("review_profile"):
        manifest_prov["review_profile"] = job_cfg["review_profile"]
    return {
        "run_id": f"incr-{label}-{_uuid.uuid4().hex[:8]}",
        "experiment_type": "incremental",
        "evaluation_manifest_hash": manifest.get("manifest_hash"),
        "evaluation_manifest": {"manifest_hash": manifest.get("manifest_hash"),
                                "case_ids": manifest.get("case_ids"),
                                "base_snapshot": manifest["base_snapshot"],
                                "head_snapshot": manifest["head_snapshot"]},
        "activation_binding": {"jobs": [job_id],
                               "snapshots": [manifest["head_snapshot"]]},
        "execution_tier": tier,
        "completion_status": ("completed" if job["status"] == "completed"
                              else f"incomplete ({job['status']})"),
        "failure_reasons": [] if job["status"] == "completed"
        else [f"job status {job['status']}"],
        "provenance": manifest_prov,
        "corpus_cases": manifest["case_ids"],
        "experimental_overrides": {"incremental_review": incremental},
        "results": {"aggregate": {
            "changed_scope": (incr.get("changed_files")
                              if incremental else
                              prep.get("target_count")),
            "total_files": incr.get("total_files") or
            prep.get("target_count"),
            "historical_comparison": 1 if incr else 0,
            "introduced_detection": (changed_findings[0]["n"]
                                     if changed_findings else 0),
            "findings_total": findings_total,
            "runtime": runtime,
            "completeness": 1.0 if job["status"] == "completed" else 0.0,
            "activation_summary": {
                "incremental_scope": 1 if incremental else 0,
                "changed_files": incr.get("changed_files", 0),
                "binding": {"jobs": [job_id],
                            "snapshots": [manifest["head_snapshot"]]}}},
            "partial_run": job["status"] != "completed"},
        "note": ("equivalent base/head revisions shared across both arms; "
                 "corpus identity is the content hash, snapshot ids are "
                 "runtime identities only")}



def run_ablation(ctx, *, provider: str, model: str, corpus: str = "expanded",
                 trials: int = 1, only: str | None = None,
                 executor=None, min_accepted_trials: int | None = None) -> dict:
    """CR-124/CR-129: execute BOTH configurations of every capability and
    qualify the experiment through the ONE authoritative qualification
    system (coderaven.benchmarks.qualification):

    - EVERY trial is qualified before its measurements enter an aggregate.
    - Rejected trials are reported with reasons and never contaminate
      qualified means, variance or deltas; they remain available as
      diagnostic-only statistics.
    - Specialized experiments (patch / incremental) qualify on their OWN
      measurement contracts — recall is never manufactured for them.
    - Sufficient accepted trials are required by the configured design.
    - Capability activation evidence must exist; identical arms cannot
      establish an improvement.

    ``executor(ablation, side, spec, trial) -> run record`` qualifies the
    execution path (execution_tier "fixture"); genuine runs use the
    production benchmark / evaluators.
    """
    from coderaven.benchmarks.comparison import ComparisonError
    from coderaven.benchmarks.provenance import SCORER_VERSION
    from coderaven.benchmarks.qualification import (
        QUALIFIED_STATE,
        ExperimentPolicy,
        build_manifest,
        qualify_experiment,
        qualify_group,
    )
    from coderaven.benchmarks.runner import run_benchmark

    results: list[dict] = []
    provider_live = bool(provider and ctx.manager.providers)
    setup_cache: dict[str, dict] = {}
    for ablation in ABLATIONS:
        if only and ablation["key"] != only:
            continue
        eval_kind = ablation.get("evaluator")
        experiment_type = ablation.get("contract", "detection")
        if min_accepted_trials is not None:
            min_trials = min_accepted_trials
        else:
            # the configured design: a single trial per arm is a legitimate
            # single-shot qualification; repeated trials demand that EVERY
            # repeated trial qualify (CR-124)
            min_trials = max(1, min(2, max(1, trials)))
        policy = ExperimentPolicy(
            experiment_type=experiment_type,
            declared_variable=ablation["variable"],
            controlled_variables=("model, sampling, corpus, scorer, prompt, "
                                  "profile, analyzers, containment, "
                                  "execution tier — all but the declared "
                                  "variable"),
            # CR-137: honest tier vocabulary — a fixture executor qualifies
            # the protocol path only; production runs record genuine
            execution_tier="protocol_fixture" if executor is not None
            else "genuine",
            min_accepted_trials=min_trials,
            require_arm_difference=True)
        entry = {"capability": ablation["key"],
                 "objective": ablation["question"],
                 "question": ablation["question"],
                 "requires_ai": ablation["requires_ai"],
                 "experiment_type": experiment_type,
                 "measurement_contract": policy.contract["completion"],
                 "required_metrics": policy.contract["required_metrics"],
                 "config_a": ablation["a"]["_label"],
                 "config_b": ablation["b"]["_label"],
                 "baseline_config": ablation["a"]["_overrides"],
                 "modified_config": ablation["b"]["_overrides"],
                 "declared_variable": ablation["variable"],
                 "controlled_variables": policy.controlled_variables,
                 "execution_tier": policy.execution_tier,
                 "status": "running",
                 "runs": {"a": [], "b": []},
                 "raw_measurements": {"a": [], "b": []},
                 "trials_requested": max(1, trials),
                 "min_accepted_trials": min_trials}
        reason = None
        status: str | None = None  # lifecycle decided after both arms
        sides: dict[str, list] = {"a": [], "b": []}
        for side in ("a", "b"):
            spec = ablation[side]
            for trial in range(max(1, trials)):
                try:
                    if executor is not None:
                        record = executor(ablation, side, spec, trial)
                    elif eval_kind == "patch":
                        if not provider_live:
                            raise RuntimeError("genuine inference required")
                        setup = setup_cache.setdefault(
                            "patch", _patch_setup(ctx, provider, model,
                                                  corpus))
                        record = _evaluate_patch_side(ctx, setup, ablation,
                                                      side, spec)
                    elif eval_kind == "incremental":
                        if not provider_live:
                            raise RuntimeError("genuine inference required")
                        setup = setup_cache.setdefault(
                            "incremental", _incremental_setup(
                                ctx, provider, model, corpus))
                        record = _evaluate_incremental_side(
                            ctx, setup, ablation, side, spec)
                    else:
                        record = asyncio.run(run_benchmark(
                            ctx, "ai_inference", provider=provider,
                            model=model, corpus=corpus,
                            job_config_overrides=spec.get("_overrides")))
                    if isinstance(record, dict) and record.get("error"):
                        # CR-124: an interrupted/failed TRIAL is a rejected
                        # trial (reported with its reason), not a silent
                        # success; whole-arm failure is classified below.
                        reason = record["error"][:200]
                        if ablation["requires_ai"] and not provider_live:
                            status = "pending_live_model"
                        sides[side].append(record)
                        continue
                    sides[side].append(record)
                except Exception as exc:
                    if ablation["requires_ai"] and not provider_live \
                            and "genuine inference" in str(exc):
                        status = "pending_live_model"
                    else:
                        status = "failed"
                    reason = f"{side} trial {trial}: {str(exc)[:200]}"
        entry["runs"] = {s: [r.get("run_id") for r in runs]
                         for s, runs in sides.items()}
        entry["raw_measurements"] = {
            s: [((r.get("results") or {}).get("aggregate") or {})
                .get(policy.contract["required_metrics"][0])
                for r in runs] for s, runs in sides.items()}
        # ---- lifecycle classification (authoritative) ----
        if status is None:
            status = "completed"
        if status == "pending_live_model":
            entry["status"] = "pending_live_model"
            entry["reason"] = reason or \
                "genuine local inference required for both arms"
        elif status == "failed":
            entry["status"] = "failed"
            entry["reason"] = reason
        else:
            manifest = build_manifest(
                experiment_type=experiment_type,
                corpus_version=corpus,
                corpus_hash=_manifest_corpus_hash(sides, provider, model,
                                                  corpus),
                case_ids=sorted({c for runs in sides.values()
                                 for r in runs
                                 for c in (r.get("corpus_cases") or [])}),
                scorer_version=SCORER_VERSION,
                provider=provider, model=model)
            ga = qualify_group(sides["a"], policy, manifest)
            gb = qualify_group(sides["b"], policy, manifest)
            entry["groups"] = {
                "a": {"accepted_ids": ga["accepted_ids"],
                      "rejected": ga["rejected"]},
                "b": {"accepted_ids": gb["accepted_ids"],
                      "rejected": gb["rejected"]}}
            entry["excluded_trials"] = {
                "a": ga["rejected"], "b": gb["rejected"]}
            metric = policy.contract["required_metrics"][0]
            entry["qualified_measurements"] = {
                "a": ga["qualified_means"][metric],
                "b": gb["qualified_means"][metric]}
            entry["diagnostic_measurements"] = {
                "a": ga["diagnostic_means"][metric],
                "b": gb["diagnostic_means"][metric]}
            try:
                exp = qualify_experiment(
                    ga, gb, policy,
                    record_a=(ga["accepted"][0]["record"]
                              if ga["accepted"] else None),
                    record_b=(gb["accepted"][0]["record"]
                              if gb["accepted"] else None))
                entry["status"] = exp["status"]
                entry["reason"] = exp.get("reason")
                if exp["status"] == QUALIFIED_STATE:
                    entry["improvement"] = exp.get("improvement")
                    entry["improvement_metric"] = exp.get("improvement_metric")
                    entry["capability_activation_evidence"] = \
                        exp.get("capability_activation_evidence")
                else:
                    entry["improvement"] = None
                    entry["comparison"] = {
                        "equivalence": "refused", "reason": exp.get("reason")}
                entry["limitations"] = exp.get("limitations") or []
            except ComparisonError as exc:
                entry["status"] = "completed_incompatible"
                entry["comparison"] = {"equivalence": "refused",
                                       "reason": str(exc)[:300]}
                entry["improvement"] = None
        entry.setdefault("improvement", None)
        results.append(entry)
    out = {"corpus": corpus, "provider": provider, "model": model,
           "scorer_version": SCORER_VERSION,
           "lifecycle_states": list(LIFECYCLE),
           "qualification_authority": "coderaven.benchmarks.qualification",
           "ablations": results,
           "note": ("Statuses and improvements are the AUTHORITATIVE "
                    "qualification outcomes; improvement is published only "
                    "for completed_comparable experiments. Rejected trials "
                    "never enter qualified aggregates. Diagnostic "
                    "statistics are labelled and never upgraded.")}
    try:
        out_path = Path(ctx.config.work_dir) / "ablation_results.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(out, indent=2, default=str),
                            encoding="utf-8")
        out["persisted_to"] = str(out_path)
    except Exception:
        pass
    return out


def _manifest_corpus_hash(sides, provider, model, corpus) -> str:
    """Corpus identity for the experiment manifest: the DISTINCT corpus
    hashes recorded by accepted-trial provenance; a mix means the arms or
    trials saw different corpora (the qualification rejects it later)."""
    hashes = {((r.get("provenance") or {}).get("corpus_hash"))
              for runs in sides.values() for r in runs}
    hashes.discard(None)
    if len(hashes) == 1:
        return next(iter(hashes))
    return "mixed-corpus:" + ",".join(sorted(str(h) for h in hashes)[:3])




def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default="expanded", choices=["v1", "expanded"])
    ap.add_argument("--provider", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--trials", type=int, default=1)
    ap.add_argument("--only", default=None)
    args = ap.parse_args()
    from coderaven.api.context import build_context

    ctx = build_context()
    out = run_ablation(ctx, provider=args.provider, model=args.model,
                       corpus=args.corpus, trials=args.trials, only=args.only)
    print(json.dumps({k: v for k, v in out.items() if k != "ablations"},
                     indent=1, default=str))
    for r in out["ablations"]:
        line = f"  {r['capability']}: {r['status']}"
        if r["status"] == "completed_comparable" and \
                r.get("delta_b_minus_a") is not None:
            line += f" delta={r['delta_b_minus_a']}"
        if r.get("reason"):
            line += f" ({r['reason'][:80]})"
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
