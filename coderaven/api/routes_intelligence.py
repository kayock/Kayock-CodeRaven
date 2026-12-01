"""Repository-intelligence API (1.1.0 Phase 6/9): graph exploration,
retrieval diagnostics, investigation history and agent contribution.

Read-only endpoints; every path is validated against the authorized
snapshot; no source leaves the deployment."""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from coderaven.api.context import get_context

router = APIRouter(prefix="/api", tags=["intelligence"])


@router.get("/snapshots/{snapshot_id}/graph")
def snapshot_graph(snapshot_id: int, kind: str | None = None,
                   limit: int = 500):
    ctx = get_context()
    if not ctx.snapshots.get(snapshot_id):
        raise HTTPException(404, "snapshot not found")
    clauses, params = ["snapshot_id = ?"], [snapshot_id]
    if kind:
        clauses.append("kind = ?")
        params.append(kind)
    rows = ctx.db.query(
        f"SELECT src_path, src_symbol, dst_path, dst_symbol, kind, certainty "  # nosec: internal constants + bound params
        f"FROM repo_graph_edges WHERE {' AND '.join(clauses)} "
        "ORDER BY certainty, src_path LIMIT ?", (*params, min(limit, 2000)))
    from collections import Counter

    counts = Counter((r["kind"], r["certainty"]) for r in rows)
    return {"snapshot_id": snapshot_id,
            "edges": [dict(r) for r in rows],
            "summary": {f"{k}/{c}": n for (k, c), n in counts.items()},
            "note": ("approximate relationship graph — retrieval aid with "
                     "certainty labels, NOT complete program understanding")}


class RetrievalRequest(BaseModel):
    query: str
    affected_path: str | None = None
    affected_line: int | None = None
    token_budget: int = 4000


@router.post("/snapshots/{snapshot_id}/retrieve")
def retrieve(snapshot_id: int, req: RetrievalRequest):
    """Retrieval diagnostics: the ranked, budgeted context CodeRaven would
    deliver for this query (Phase 9 dashboard transparency)."""
    ctx = get_context()
    if not ctx.snapshots.get(snapshot_id):
        raise HTTPException(404, "snapshot not found")
    from coderaven.repo.retrieval import SourceRetriever

    retriever = SourceRetriever(ctx.db, snapshot_id, ctx.snapshots)
    affected = None
    if req.affected_path:
        affected = {"file_path": req.affected_path,
                    "line_start": req.affected_line or 1}
    return retriever.build_focused_context(query=req.query, affected=affected,
                                           token_budget=req.token_budget)


class InvestigateRequest(BaseModel):
    requests: list[dict]


@router.post("/snapshots/{snapshot_id}/investigate")
def investigate(snapshot_id: int, req: InvestigateRequest):
    """Bounded read-only investigative follow-ups (Phase 6.4) exposed to the
    dashboard's investigation view."""
    ctx = get_context()
    if not ctx.snapshots.get(snapshot_id):
        raise HTTPException(404, "snapshot not found")
    from coderaven.repo.investigate import InvestigationInterface

    iface = InvestigationInterface(ctx.db, ctx.snapshots, snapshot_id)
    outcomes = iface.execute(req.requests[:16])
    return {"snapshot_id": snapshot_id,
            "outcomes": [o.to_dict() for o in outcomes],
            "history": iface.history,
            "budget": {"requests": iface.request_budget,
                       "used": iface.requests_used}}


@router.get("/jobs/{job_id}/agent-contribution")
def agent_contribution(job_id: int):
    ctx = get_context()
    from coderaven.agents.profiles import agent_contribution as _contrib

    return {"job_id": job_id, "contribution": _contrib(ctx.db, job_id)}


@router.get("/snapshots/{snapshot_id}/callers")
def callers(snapshot_id: int, path: str, symbol: str | None = None):
    ctx = get_context()
    from coderaven.repo.graph import GraphBuilder

    builder = GraphBuilder(ctx.db)
    return {"snapshot_id": snapshot_id, "path": path, "symbol": symbol,
            "callers": builder.callers_of(snapshot_id, path, symbol)}


@router.get("/profiles")
def list_profiles():
    """CR-106/§13: review profiles with scope disclosures for the dashboard."""
    from coderaven.agents.profiles import PROFILES

    return {"profiles": [
        {"key": p.key, "title": p.title, "description": p.description,
         "agents": p.agents, "prioritizes": p.prioritizes,
         "scope_disclosure": p.scope_disclosure}
        for p in PROFILES.values()]}


@router.get("/jobs/{job_id}/plan")
def job_plan(job_id: int):
    """CR-106: the persisted adaptive plan for one audit."""
    ctx = get_context()
    job = ctx.db.query_one("SELECT checkpoint_json FROM jobs WHERE id = ?", (job_id,))
    if not job:
        raise HTTPException(404, "job not found")
    try:
        checkpoint = json.loads(job["checkpoint_json"] or "{}")
    except ValueError:
        checkpoint = {}
    plan = checkpoint.get("adaptive_plan") or \
        (checkpoint.get("stage_data") or {}).get("adaptive_plan")
    return {"job_id": job_id, "plan": plan,
            "available": plan is not None}


@router.get("/jobs/{job_id}/historical")
def job_historical(job_id: int):
    """CR-114: stable-fingerprint historical comparison for one audit."""
    ctx = get_context()
    job = ctx.db.query_one("SELECT checkpoint_json FROM jobs WHERE id = ?", (job_id,))
    if not job:
        raise HTTPException(404, "job not found")
    try:
        checkpoint = json.loads(job["checkpoint_json"] or "{}")
    except ValueError:
        checkpoint = {}
    comparison = (checkpoint.get("stage_data") or {}).get("historical") or \
        checkpoint.get("historical")
    return {"job_id": job_id, "comparison": comparison,
            "available": comparison is not None}


@router.get("/providers/{name}/capabilities")
def provider_capabilities(name: str, model: str | None = None):
    """CR-104/§13: cached capability state ONLY (no probe here — probing is
    an inference request and requires job authorization). Untested
    capabilities are reported as untested, never assumed."""
    ctx = get_context()
    from coderaven.ai.capabilities import REGISTRY

    resolved = model or next(
        (p.default_model for p in ctx.manager.config.providers if p.name == name),
        None)
    cap = REGISTRY.get_cached(ctx.manager, name, resolved) if resolved else None
    return {"provider": name, "model": resolved,
            "capability": cap.to_meta() if cap else {"state": "untested"},
            "note": ("cached probe result; a live probe runs under audit "
                     "authorization and is cached against the exact "
                     "provider/backend/model identity (CR-104)")}


@router.get("/jobs/{job_id}/structured-reliability")
def job_structured_reliability(job_id: int):
    """§13: measured structured-output reliability for one audit."""
    ctx = get_context()
    from coderaven.ai.structured import reliability_stats

    return {"job_id": job_id,
            "stats": reliability_stats(ctx.db, job_id=job_id)}


@router.get("/ablations")
def ablation_results():
    """CR-124/CR-126: the API presents the AUTHORITATIVE qualification
    outcome verbatim; improvements are stripped unless the authoritative
    evaluator marked the experiment completed_comparable (defense in
    depth — the runner already refuses)."""
    """§13/CR-111: genuine ablation results from the last real ablation run.
    Missing file = no ablation executed — reported honestly as pending."""
    ctx = get_context()
    from pathlib import Path

    path = Path(ctx.config.work_dir) / "ablation_results.json"
    if not path.exists():
        return {"ablations": [], "reason": "no ablation run recorded — execute "
                "scripts/ablation.py with a live endpoint; capability status "
                "is pending, never assumed measured"}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {"ablations": [], "reason": "ablation results file unreadable"}
    # CR-124/CR-126: authoritative-outcome guard (defense in depth) — a
    # consumer can never present a delta the evaluator did not qualify.
    for _e in (payload.get("ablations") or []):
        if _e.get("status") != "completed_comparable":
            _e["improvement"] = None
    return payload
    