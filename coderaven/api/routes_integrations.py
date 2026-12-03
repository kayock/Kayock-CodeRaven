"""Model management, analyzer management, GitHub, benchmarks routes."""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from coderaven.api.context import get_context
from coderaven.core.security import SecurityError, safe_relative_path

router = APIRouter(prefix="/api", tags=["integrations"])


# ------------------------------------------------------------------- models
@router.get("/models/providers")
def list_providers():
    ctx = get_context()
    providers = []
    for name, provider in ctx.manager.providers.items():
        pcfg = provider.cfg
        providers.append({
            "name": name, "type": pcfg.type, "base_url": pcfg.base_url,
            "default_model": pcfg.default_model, "context_length": pcfg.context_length,
            "temperature": pcfg.temperature, "timeout": pcfg.timeout,
            "max_tokens_per_call": pcfg.max_tokens_per_call,
            "daily_token_budget": pcfg.daily_token_budget,
            "api_key_env": pcfg.api_key_env, "enabled": pcfg.enabled,
        })
    return {"providers": providers,
            "note": "API keys are read only from the configured environment variable; "
                    "they are never stored by CodeRaven"}


@router.post("/models/providers/{name}/test")
async def test_provider(name: str):
    ctx = get_context()
    result = await ctx.manager.test_provider(name)
    return result


@router.get("/models/providers/{name}/models")
async def discover_models(name: str):
    ctx = get_context()
    try:
        models = await ctx.manager.discover_models(name)
    except Exception as exc:
        raise HTTPException(502, f"model discovery failed: {exc}") from exc
    return {"provider": name, "models": models}


@router.get("/models/usage")
def token_usage():
    ctx = get_context()
    rows = ctx.db.query(
        "SELECT provider, model, SUM(prompt_tokens) AS prompt, SUM(completion_tokens) AS completion, "
        "COUNT(*) AS calls FROM token_usage_log GROUP BY provider, model ORDER BY prompt DESC")
    by_day = ctx.db.query(
        "SELECT DATE(ts, 'unixepoch') AS day, SUM(prompt_tokens + completion_tokens) AS tokens "
        "FROM token_usage_log GROUP BY day ORDER BY day DESC LIMIT 30")
    return {"by_model": [dict(r) for r in rows], "by_day": [dict(r) for r in by_day]}


# ---------------------------------------------------------------- analyzers
@router.get("/analyzers")
def analyzer_status():
    from coderaven.analyzers.registry import detect_all

    return {"analyzers": detect_all()}


class AnalyzerProbeRequest(BaseModel):
    analyzer_consent: list[str] = Field(default_factory=list)
    repository_id: int
    analyzers: list[str]
    snapshot_id: int | None = None


@router.post("/analyzers/probe")
def analyzer_probe(req: AnalyzerProbeRequest):
    """Run selected analyzers on a repository snapshot immediately (no audit job)."""
    ctx = get_context()
    from coderaven.analyzers.registry import run_selected

    snapshot_id = req.snapshot_id
    if snapshot_id is None:
        row = ctx.db.query_one(
            "SELECT id FROM snapshots WHERE repo_id = ? ORDER BY id DESC LIMIT 1",
            (req.repository_id,))
        if not row:
            raise HTTPException(404, "repository has no snapshots")
        snapshot_id = row["id"]
    root = ctx.snapshots.snapshot_dir(snapshot_id)
    files = ctx.snapshots.files(snapshot_id)
    results = run_selected(req.analyzers, root, files, 600,
                           consent=set(req.analyzer_consent or []))
    return {"snapshot_id": snapshot_id, "results": [
        {"analyzer": aid, "findings": [f.to_dict() for f in fnds][:100],
         "result": res.to_dict()} for aid, fnds, res in results]}


# -------------------------------------------------------------------- github
@router.get("/github/status")
def github_status():
    ctx = get_context()
    import os

    token_env = ctx.config.github.token_env
    token_present = bool(token_env and os.environ.get(token_env))
    return {"token_env": token_env, "token_present": token_present,
            "write_consent_required": ctx.config.github.require_explicit_write_consent,
            "note": "reads work without auth on public repositories; writes require a token AND explicit consent"}


class GitHubRepoRequest(BaseModel):
    owner: str
    repo: str


@router.post("/github/repo")
async def github_repo(req: GitHubRepoRequest):
    ctx = get_context()
    try:
        return await ctx.github.get_repository(req.owner, req.repo)
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


class GitHubPRRequest(BaseModel):
    owner: str
    repo: str
    pr_number: int
    name: str | None = None


@router.post("/github/pr/ingest")
async def github_pr_ingest(req: GitHubPRRequest):
    """Ingest a PR's changed files into a managed repository for auditing.
    Public PRs work without authentication. CR-011/CR-024: full pagination,
    explicit base/head identity, transparent fetch failures — incomplete
    ingestion is REFUSED rather than presented as a complete repository."""
    ctx = get_context()
    try:
        result = await ctx.github.get_pull_request_head_contents(
            req.owner, req.repo, req.pr_number)
    except Exception as exc:
        raise HTTPException(502, f"PR ingestion failed: {exc}") from exc
    contents = result["contents"]
    if not contents:
        raise HTTPException(400, "no file contents could be fetched for this PR")
    if result["incomplete"]:
        raise HTTPException(
            502, "PR ingestion incomplete: "
                 f"{len(result['errors'])} of {result['requested']} changed files could "
                 f"not be fetched ({[e['path'] for e in result['errors'][:5]]}). "
                 "Refusing to create a partial repository that would be mistaken for "
                 "complete input — retry, or audit the full repository instead.")
    import shutil as _shutil
    import tempfile
    from pathlib import Path

    from coderaven.repo import ingest

    name = req.name or f"{req.owner}-{req.repo}-pr{req.pr_number}"
    tmp = Path(tempfile.mkdtemp(prefix="coderaven-pr-"))
    try:
        for rel_path, content in contents.items():
            try:
                safe = safe_relative_path(rel_path)
            except SecurityError:
                continue  # CR-014: validate every imported path
            dest = tmp / safe
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8", errors="replace")
        local_path = ingest.ingest_local(str(tmp), Path(ctx.config.repos_dir), name)
    finally:
        _shutil.rmtree(tmp, ignore_errors=True)
    import time as _time

    provenance = (
        f"PR #{req.pr_number} head {result['head_sha'][:12]} "
        f"(base {result['base_sha'][:12]}); changed files {result['changed_total']}; "
        f"fetched {result['fetched']}/{result['requested']}; "
        f"removed {len(result['removed'])}"
    )
    rid, snap_id = ctx.snapshots.publish_import({
        "name": name, "source_type": "github",
        "source_url": f"https://github.com/{req.owner}/{req.repo}/pull/{req.pr_number}",
        "local_path": str(local_path), "notes": provenance,
        "created_at": _time.time(), "updated_at": _time.time(),
    }, label=f"pr-{req.pr_number}-{result['head_sha'][:8]}")
    return {"repository_id": rid, "snapshot_id": snap_id, "files": len(contents),
            "head_sha": result["head_sha"], "base_sha": result["base_sha"],
            "changed_total": result["changed_total"], "removed": len(result["removed"]),
            "incomplete": False, "errors": []}


class GitHubActionRequest(BaseModel):
    job_id: int | None = None
    kind: str                 # review_comment | pr_summary | check_run
    target: str               # owner/repo
    payload: dict


@router.post("/github/preview-action")
async def github_preview_action(req: GitHubActionRequest):
    """Record the exact external action that WOULD be performed. Nothing is sent."""
    ctx = get_context()
    if req.kind not in ("review_comment", "pr_summary", "check_run"):
        raise HTTPException(400, "kind must be review_comment|pr_summary|check_run")
    action_id = await ctx.github.preview_action(req.job_id, req.kind, req.target, req.payload)
    return {"action_id": action_id, "status": "preview",
            "note": "nothing has been sent to GitHub; execute with explicit authorization"}


@router.post("/github/actions/{action_id}/execute")
async def github_execute_action(action_id: int, authorized: bool = False):
    """Execute a previewed action. Requires authorized=true AND a token."""
    ctx = get_context()
    try:
        return await ctx.github.execute_action(action_id, authorized)
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


@router.get("/github/actions")
def github_actions(job_id: int | None = None):
    ctx = get_context()
    clause, params = "", []
    if job_id:
        clause, params = "WHERE job_id = ?", [job_id]
    # security-audit justification: only internal identifiers interpolated; user values always bound via '?' params
    rows = ctx.db.query(f"SELECT * FROM github_actions {clause} ORDER BY id DESC LIMIT 100", params)  # nosec
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- benchmarks
@router.get("/benchmarks")
def list_benchmarks():
    ctx = get_context()
    rows = ctx.db.query("SELECT * FROM benchmarks ORDER BY id DESC LIMIT 50")
    out = []
    for r in rows:
        item = dict(r)
        if item.get("results_json"):
            item["results"] = json.loads(item["results_json"])
        out.append(item)
    return out


class BenchmarkRequest(BaseModel):
    kind: str = "deterministic"     # deterministic | ai_inference
    provider: str | None = None
    model: str | None = None
    regenerate_corpus: bool = False
    holdout: bool = True
    corpus: str = "v1"              # v1 | expanded (1.1.0 multi-language corpus)
    resume_run_id: str | None = None


@router.post("/benchmarks/run")
async def run_benchmark(req: BenchmarkRequest):
    ctx = get_context()
    from coderaven.benchmarks.runner import run_benchmark as _run

    try:
        result = await _run(ctx, req.kind, provider=req.provider, model=req.model,
                            regenerate=req.regenerate_corpus, holdout=req.holdout,
                            corpus=req.corpus, resume_run_id=req.resume_run_id)
    except Exception as exc:
        raise HTTPException(500, f"benchmark failed: {exc}") from exc
    return result
