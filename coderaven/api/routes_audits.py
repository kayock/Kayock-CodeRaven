"""Audit job routes: create, list, control, events (SSE), coverage, agents, tests."""
from __future__ import annotations

import json
import time

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from coderaven.api.context import get_context
from coderaven.api.sse import event_stream
from coderaven.audit.modes import MODES

router = APIRouter(prefix="/api/audits", tags=["audits"])


class CreateAuditRequest(BaseModel):
    repository_id: int
    mode: str = "quick_review"
    label: str | None = None
    baseline_snapshot_id: int | None = None
    previous_job_id: int | None = None
    agents: list[str] | None = None
    analyzers: list[str] | None = None
    languages: list[str] | None = None
    objectives: list[str] | None = None
    max_files: int | None = Field(default=None, ge=1, le=20000)
    provider: str | None = None
    model: str | None = None
    run_tests: bool = False
    allow_network_for_tests: bool = False
    verification: bool | None = None
    analyzer_consent: list[str] = Field(default_factory=list)
    allow_external_inference: bool = False


@router.post("")
def create_audit(req: CreateAuditRequest):
    ctx = get_context()
    if req.mode not in MODES:
        raise HTTPException(400, f"unknown mode {req.mode!r}; available: {sorted(MODES)}")
    repo = ctx.db.query_one("SELECT * FROM repositories WHERE id = ?", (req.repository_id,))
    if not repo:
        raise HTTPException(404, "repository not found")
    if req.agents:
        from coderaven.agents.roles import ROLE_MAP

        unknown = [a for a in req.agents if a not in ROLE_MAP]
        if unknown:
            raise HTTPException(400, f"unknown agent roles: {unknown}")
    if req.analyzers:
        from coderaven.analyzers.registry import all_ids

        unknown = [a for a in req.analyzers if a not in all_ids()]
        if unknown:
            raise HTTPException(400, f"unknown analyzers: {unknown}")
    mode = MODES[req.mode]
    job_id = ctx.db.insert("jobs", {
        "repo_id": req.repository_id, "snapshot_id": None,
        "baseline_snapshot_id": req.baseline_snapshot_id,
        "mode": req.mode, "status": "queued",
        "config_json": json.dumps({
            "label": req.label, "agents": req.agents, "analyzers": req.analyzers,
            "requested_analyzers": req.analyzers, "languages": req.languages,
            "objectives": req.objectives, "max_files": req.max_files,
            "provider": req.provider, "model": req.model,
            "run_tests": req.run_tests or mode.run_tests,
            "allow_network": req.allow_network_for_tests,
            "verification": req.verification,
            "previous_job_id": req.previous_job_id,
            "analyzer_consent": req.analyzer_consent,
            "allow_external_inference": req.allow_external_inference,
        }),
        "checkpoint_json": "{}", "created_at": time.time(),
    })
    ctx.events.publish(job_id, "info", f"audit queued ({mode.name})", stage="queued")
    ctx.job_manager.enqueue(job_id)
    return {"job_id": job_id, "status": "queued", "mode": req.mode}


@router.get("")
def list_audits(repository_id: int | None = None, status: str | None = None,
                limit: int = 100):
    ctx = get_context()
    clauses, params = [], []
    if repository_id:
        clauses.append("j.repo_id = ?")
        params.append(repository_id)
    if status:
        clauses.append("j.status = ?")
        params.append(status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = ctx.db.query(
        # security-audit justification: only internal identifiers interpolated; user values always bound via '?' params
        f"SELECT j.id, j.repo_id, j.snapshot_id, j.mode, j.status, j.stage, j.progress, "  # nosec
        f"j.error, j.created_at, j.started_at, j.finished_at, r.name AS repo_name, "
        f"(SELECT COUNT(*) FROM findings f WHERE f.job_id = j.id) AS finding_count "
        f"FROM jobs j JOIN repositories r ON r.id = j.repo_id {where} "
        f"ORDER BY j.id DESC LIMIT ?", [*params, limit])
    return [dict(r) for r in rows]


@router.get("/active")
def active_audits():
    ctx = get_context()
    rows = ctx.db.query(
        "SELECT j.id, j.repo_id, j.mode, j.status, j.stage, j.progress, j.started_at, "
        "r.name AS repo_name FROM jobs j JOIN repositories r ON r.id = j.repo_id "
        "WHERE j.status IN ('queued','running','cancelling','paused') ORDER BY j.id DESC")
    return [dict(r) for r in rows]


@router.get("/{job_id}")
def get_audit(job_id: int):
    ctx = get_context()
    job = ctx.db.query_one(
        "SELECT j.*, r.name AS repo_name FROM jobs j JOIN repositories r ON r.id = j.repo_id "
        "WHERE j.id = ?", (job_id,))
    if not job:
        raise HTTPException(404, "audit not found")
    data = dict(job)
    checkpoint = json.loads(data["checkpoint_json"] or "{}")
    data["checkpoint"] = {k: v for k, v in checkpoint.items() if k != "completed_stages"}
    data["completed_stages"] = checkpoint.get("completed_stages", [])
    counts = ctx.db.query_one(
        "SELECT COUNT(*) AS total, SUM(CASE WHEN status='verified_defect' THEN 1 ELSE 0 END) AS verified "
        "FROM findings WHERE job_id = ?", (job_id,))
    data["findings_total"] = counts["total"] if counts else 0
    data["findings_verified"] = (counts["verified"] or 0) if counts else 0
    return data


def _control(job_id: int, action: str):
    ctx = get_context()
    fn = getattr(ctx.job_manager, action, None)
    if fn is None:
        raise HTTPException(400, f"unknown action {action}")
    ok = fn(job_id)
    if not ok:
        raise HTTPException(409, f"cannot {action} job {job_id} in its current state")
    return {"job_id": job_id, "action": action, "accepted": True}


@router.post("/{job_id}/pause")
def pause_audit(job_id: int):
    return _control(job_id, "pause")


@router.post("/{job_id}/resume")
def resume_audit(job_id: int):
    return _control(job_id, "resume")


@router.post("/{job_id}/cancel")
def cancel_audit(job_id: int):
    return _control(job_id, "cancel")


@router.post("/{job_id}/retry")
def retry_audit(job_id: int):
    return _control(job_id, "retry")


@router.get("/{job_id}/events")
async def audit_events(job_id: int, last_event_id: str = "0"):
    ctx = get_context()
    job = ctx.db.query_one("SELECT id FROM jobs WHERE id = ?", (job_id,))
    if not job:
        raise HTTPException(404, "audit not found")
    try:
        after = int(last_event_id)
    except ValueError:
        after = 0
    return StreamingResponse(
        event_stream(ctx, job_id, after),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                 "Connection": "keep-alive"})


@router.get("/{job_id}/events/recent")
def recent_events(job_id: int, after: int = 0, limit: int = 200):
    ctx = get_context()
    return {"events": ctx.events.replay(job_id, after, limit)}


@router.get("/{job_id}/coverage")
def coverage(job_id: int):
    ctx = get_context()
    job = ctx.db.query_one("SELECT id FROM jobs WHERE id = ?", (job_id,))
    if not job:
        raise HTTPException(404, "audit not found")
    from coderaven.coverage.tracker import CoverageTracker

    return CoverageTracker(ctx.db).summary(job_id)


@router.get("/{job_id}/coverage/matrix")
def coverage_matrix(job_id: int, limit: int = 500):
    ctx = get_context()
    from coderaven.coverage.tracker import CoverageTracker

    return CoverageTracker(ctx.db).matrix(job_id, limit)


@router.get("/{job_id}/agents")
def agent_runs(job_id: int):
    ctx = get_context()
    rows = ctx.db.query("SELECT * FROM agent_runs WHERE job_id = ? ORDER BY id", (job_id,))
    return [dict(r) for r in rows]


@router.get("/{job_id}/tests")
def test_runs(job_id: int):
    ctx = get_context()
    rows = ctx.db.query("SELECT * FROM test_runs WHERE job_id = ? ORDER BY id", (job_id,))
    return [dict(r) for r in rows]


@router.get("/{job_id}/summary")
def audit_summary(job_id: int):
    ctx = get_context()
    job = ctx.db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    if not job:
        raise HTTPException(404, "audit not found")
    checkpoint = json.loads(job["checkpoint_json"] or "{}")
    return {"summary": checkpoint.get("stage_data", {}).get("summarize"),
            "qualification": checkpoint.get("stage_data", {}).get("qualification"),
            "compare": checkpoint.get("stage_data", {}).get("compare"),
            "static_analysis": checkpoint.get("stage_data", {}).get("static_analysis"),
            "verification": checkpoint.get("stage_data", {}).get("verification")}
