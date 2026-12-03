"""Finding routes: filter, inspect, adjudicate, re-verify, patches, reports."""
from __future__ import annotations

import json
import time
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from coderaven.ai.base import ProviderError
from pydantic import BaseModel

from coderaven.api.context import get_context
from coderaven.audit.findings import FINDING_STATUSES, SEVERITIES, adjudicate_finding
from coderaven.audit.presentation import present_tier

router = APIRouter(prefix="/api", tags=["findings"])


@router.get("/findings")
def list_findings(job_id: int | None = None, snapshot_id: int | None = None,
                  severity: str | None = None, status: str | None = None,
                  agent: str | None = None, origin_type: str | None = None,
                  file: str | None = None, q: str | None = None,
                  sort: str = "severity", limit: int = 300, offset: int = 0,
                  tier: str | None = None):
    ctx = get_context()
    clauses, params = [], []
    if job_id:
        clauses.append("job_id = ?")
        params.append(job_id)
    if snapshot_id:
        clauses.append("snapshot_id = ?")
        params.append(snapshot_id)
    if severity:
        clauses.append("severity = ?")
        params.append(severity.lower())
    if status:
        clauses.append("status = ?")
        params.append(status)
    if agent:
        clauses.append("(origin_agent = ? OR origin_tool = ?)")
        params.extend([agent, agent])
    if origin_type:
        clauses.append("origin_type = ?")
        params.append(origin_type)
    if file:
        clauses.append("file_path LIKE ?")
        params.append(f"%{file}%")
    if q:
        clauses.append("(title LIKE ? OR explanation LIKE ?)")
        params.extend([f"%{q}%", f"%{q}%"])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order = ("CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 "
             "WHEN 'low' THEN 3 ELSE 4 END, id" if sort == "severity" else "id DESC")
    rows = ctx.db.query(
        # security-audit justification: only internal identifiers interpolated; user values always bound via '?' params
        f"SELECT id, uid, job_id, snapshot_id, title, severity, confidence, status, category, "  # nosec
        f"file_path, line_start, line_end, origin_type, origin_agent, origin_tool, merged_count, "
        f"created_at FROM findings {where} ORDER BY {order} LIMIT ? OFFSET ?",
        [*params, limit, offset])
    total = ctx.db.query_one(f"SELECT COUNT(*) AS n FROM findings {where}", params)["n"]  # nosec S608 - only internal identifiers interpolated; user values always bound via '?' params
    out = []
    for r in rows:
        item = dict(r)
        # Phase 4.4: presentation tier (presentation only — release
        # qualification reads the findings table directly, so a collapsed or
        # hidden finding can never silently drop out of a gate)
        pres = present_tier(item)
        item["presentation"] = pres.to_dict()
        out.append(item)
    if tier:
        # CA-Q8: the presentation tier is computed in Python AFTER the SQL
        # limit/offset, so counting the filtered page reports the page size
        # as the total and breaks pagination for filtered views. Count the
        # tier-matched total over ALL matching rows, then paginate.
        all_rows = ctx.db.query(
            # security-audit justification: only internal identifiers interpolated; user values always bound via '?' params
            f"SELECT id, uid, job_id, snapshot_id, title, severity, confidence, status, category, "  # nosec
            f"file_path, line_start, line_end, origin_type, origin_agent, origin_tool, merged_count, "
            f"created_at FROM findings {where} ORDER BY {order}",
            params)
        out = []
        for r in all_rows:
            item = dict(r)
            item["presentation"] = present_tier(item).to_dict()
            if item["presentation"]["tier"] == tier:
                out.append(item)
        total = len(out)
        out = out[offset:offset + limit]
    return {"total": total, "findings": out}


@router.get("/findings/{finding_id}/provenance")
def finding_provenance(finding_id: int):
    """Phase 4.4: full provenance for one finding — origin, stable
    fingerprint, merge history (which reports were merged, from which
    agents/tools) and the pre-filter decision recorded for it, so every
    filtering/suppression/prioritization reason is inspectable."""
    ctx = get_context()
    row = ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (finding_id,))
    if not row:
        raise HTTPException(404, "finding not found")
    data = dict(row)
    merges = ctx.db.query(
        "SELECT survivor_uid, merged_uid, origin_agent, origin_tool, origin_type, "
        "strategy, merged_at FROM finding_merges WHERE survivor_uid = ? OR merged_uid = ?",
        (data.get("uid"), data.get("uid")))
    job_id = data.get("job_id")
    prefilter_decisions = []
    if job_id:
        job = ctx.db.query_one("SELECT checkpoint_json FROM jobs WHERE id = ?",
                               (job_id,))
        if job and job["checkpoint_json"]:
            try:
                checkpoint = json.loads(job["checkpoint_json"])
                decisions = ((checkpoint.get("stage_data") or {})
                             .get("prefilter") or {}).get("decisions") or []
                prefilter_decisions = [d for d in decisions
                                       if d.get("uid") == data.get("uid")]
            except ValueError:
                pass
    return {"finding_uid": data.get("uid"),
            "finding_fingerprint": data.get("finding_fingerprint"),
            "origin": {"type": data.get("origin_type"),
                       "agent": data.get("origin_agent"),
                       "tool": data.get("origin_tool")},
            "merged_count": data.get("merged_count"),
            "merges": [dict(m) for m in merges],
            "prefilter_decisions": prefilter_decisions}


@router.get("/findings/{finding_id}")
def get_finding(finding_id: int):
    ctx = get_context()
    row = ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (finding_id,))
    if not row:
        raise HTTPException(404, "finding not found")
    data = dict(row)
    if data.get("verification_json"):
        data["verification"] = json.loads(data["verification_json"])
    # attach the actual snapshot evidence for validation transparency
    if data.get("snapshot_id") and data.get("file_path"):
        try:
            from coderaven.audit.findings import excerpt

            source = ctx.snapshots.file_content(data["snapshot_id"], data["file_path"])
            data["source_excerpt"] = excerpt(source, data.get("line_start"),
                                             data.get("line_end"), context=6)
        except (FileNotFoundError, OSError):
            data["source_excerpt"] = None
            data["source_note"] = "file no longer present in the materialized snapshot"
    return data


class FindingStatusUpdate(BaseModel):
    """CR-042/046: manual adjudication request. Gate-relevant statuses
    require adjudicator identity, explicitly DECLARED authority and (for
    proven-claim statuses) substantive supporting evidence — there is no
    anonymous local-operator fallback. `reason` is kept for backward
    compatibility and used as justification when justification is absent."""
    status: str
    reason: str | None = None
    justification: str | None = None
    adjudicator: str | None = None
    authority: str | None = None        # declared_local_operator | authenticated_identity
    evidence_note: str | None = None


@router.post("/findings/{finding_id}/status")
def update_finding_status(finding_id: int, req: FindingStatusUpdate):
    """CR-042: manual adjudication through the CENTRALIZED transition
    policy. Gate-relevant statuses (verified_defect / false_positive /
    accepted_risk) require an adjudicator identity and a meaningful
    justification; the transition is validated, persisted to the durable
    adjudications audit trail, and accepted_risk is recorded in the exact
    format the qualification gate consumes. Direct arbitrary status updates
    can no longer bypass release gates. No external authentication is
    introduced: the API stays local-only and the operator identity is
    explicitly declared per request."""
    ctx = get_context()
    if req.status not in FINDING_STATUSES:
        raise HTTPException(400, f"status must be one of {FINDING_STATUSES}")
    justification = (req.justification or req.reason or "").strip()
    adjudicator = (req.adjudicator or "").strip()
    # CR-046: gate-relevant decisions require explicitly DECLARED authority —
    # the 1.0.3 anonymous "local-operator (undisclosed)" fallback is gone
    try:
        row = adjudicate_finding(
            ctx.db, ctx.events, finding_id, req.status,
            adjudicator=adjudicator, justification=justification,
            authority=req.authority, evidence_note=req.evidence_note)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"finding_id": finding_id, "status": row["status"],
            "adjudicator": adjudicator,
            "authority": req.authority,
            "adjudication_recorded": True}


# ---------------------------------------------------------------------
# CR-059: the PRODUCTION reproduction workflow. Steps: (1) select finding,
# (2) define + approve defect-specific assertion specifications, (3) preview
# the execution plan, (4) obtain explicit authorization, (5) execute against
# the EXACT snapshot in the sandbox runner, (6) persist genuine runner
# results, (7) evaluate the approved assertions independently, (8) record
# evidence with authenticated provenance, (9) re-evaluate the finding,
# (10) qualification consumes the updated status. AI-proposed commands are
# never executed without recorded authorization and sandbox isolation.
# ---------------------------------------------------------------------
class ReproductionSpecRequest(BaseModel):
    spec: dict
    approved_by: str
    authority: str | None = None


class ReproductionPlanRequest(BaseModel):
    """CR-070: a COMPLETE execution plan, persisted and approved BEFORE
    execution. The exact command arguments, environment, isolation policy,
    resource limits and network authorization are frozen at approval time;
    execution consumes the approved plan exactly."""
    spec_id: int
    command: str
    approved_by: str
    authority: str                      # declared_local_operator | authenticated_identity
    allow_network: bool = False


class ReproductionExecuteRequest(BaseModel):
    """CR-070: execution consumes an APPROVED PLAN — the command is not
    accepted here, so a substituted or modified command can never run.
    Re-verification is deterministic-only by default (CR-074); AI
    verification requires the SAME standalone authorization chain as /verify
    (1.0.7: one shared service — external-transmission consent applies only
    where the resolved destination is actually external)."""
    plan_id: int
    authorized_by: str
    authority: str                      # declared_local_operator | authenticated_identity
    verify_with_ai: bool = False
    # fresh re-authorization for a changed provider configuration (CR-064)
    reauthorize_changed_provider: bool = False


@contextmanager
def _verification_authorization(ctx, row, reauthorize_changed_provider: bool = False):
    """THE single standalone verification authorization service (CR-049/064/
    074 + the 1.0.7 consistency repair): resolves and binds the audit's
    recorded provider, model and destination identity, classifies the
    RESOLVED destination with the centralized endpoint classifier, and
    applies external-transmission consent ONLY where the destination is
    actually external — loopback and trusted-LAN inference never requires
    historical external consent. Both /findings/{id}/verify and the
    reproduction workflow use THIS service; no endpoint duplicates the
    authorization logic."""
    from coderaven.ai.manager import classify_endpoint

    job_cfg = {}
    try:
        job_cfg = json.loads((ctx.db.query_one(
            "SELECT config_json FROM jobs WHERE id = ?", (row["job_id"],))
            or {"config_json": "{}"})["config_json"] or "{}")
    except (ValueError, TypeError):
        job_cfg = {}
    recorded_provider = job_cfg.get("provider")
    recorded_model = job_cfg.get("model")
    recorded_destination = job_cfg.get("inference_destination")
    if not any((recorded_provider, recorded_model, recorded_destination)):
        try:
            cp = json.loads((ctx.db.query_one(
                "SELECT checkpoint_json FROM jobs WHERE id = ?",
                (row["job_id"],)) or {"checkpoint_json": "{}"})["checkpoint_json"]
                or "{}")
            prep = (cp.get("prepare") or {}).get("job_cfg") or cp.get("prepare") or {}
            recorded_provider = recorded_provider or prep.get("provider")
            recorded_model = recorded_model or prep.get("model")
            recorded_destination = (recorded_destination
                                    or prep.get("inference_destination"))
        except (ValueError, TypeError, KeyError):
            pass
    # resolve the DESTINATION identity that this audit actually recorded:
    # the provider's current endpoint when a provider was recorded and
    # resolves, else the recorded destination. When the audit recorded NO
    # destination identity at all, there is nothing to pre-classify — the
    # centralized per-request gate still classifies the actual endpoint at
    # request time (loopback/lan permitted; external requires consent), so
    # authorization is never duplicated and never bypassed.
    resolved_url = None
    if recorded_provider:
        target = ctx.manager._providers.get(recorded_provider)
        if target is not None:
            resolved_url = getattr(target.cfg, "base_url", "") or None
    if not resolved_url:
        resolved_url = recorded_destination or None
    consent_recorded = bool(job_cfg.get("allow_external_inference"))
    if resolved_url:
        dest_class = classify_endpoint(resolved_url)
        if dest_class == "external" and not consent_recorded:
            raise HTTPException(
                403, "the resolved inference destination is EXTERNAL and this "
                "audit has no recorded external-transmission consent — AI "
                "verification refused (CR-032/064/074); deterministic-only "
                "verification remains available")
        if dest_class == "invalid":
            raise HTTPException(422,
                                "the audit's recorded inference destination is "
                                "not a usable endpoint")
    fresh_external = False
    if reauthorize_changed_provider:
        fresh_external = True
        ctx.events.publish(row["job_id"], "info",
                           "standalone verification: operator re-authorized a "
                           "changed provider configuration",
                           stage="verification", agent="user")
    # trusted-LAN endpoints: prefer those recorded on the audit job; fall
    # back to the operator's configured audit.trusted_lan_endpoints so
    # standalone verification honors the same LAN trust as in-audit
    # verification (fail-closed when neither is set).
    trusted_lan = list(job_cfg.get("inference_trusted_lan") or [])
    if not trusted_lan:
        trusted_lan = list(
            getattr(ctx.manager.config.audit, "trusted_lan_endpoints", []) or [])
    yield (recorded_provider, recorded_model, recorded_destination,
           fresh_external, list(trusted_lan))


@router.post("/findings/{finding_id}/reproduction/spec")
async def reproduction_spec(finding_id: int, req: ReproductionSpecRequest):
    """Steps 1-2: select the finding and approve the immutable assertion
    specification (hash-pinned at approval time, CR-077). Nothing executes."""
    ctx = get_context()
    try:
        engine = ctx.engine_factory()
        saved = engine.verifier.save_assertion_spec(
            finding_id, req.spec, req.approved_by, req.authority)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"spec_id": saved["spec_id"], "finding_uid": saved["finding_uid"],
            "spec_hash": saved["spec_hash"], "preview": saved["preview"],
            "note": "specification approved and hash-pinned — no execution yet"}


@router.post("/findings/{finding_id}/reproduction/plan")
async def reproduction_plan(finding_id: int, req: ReproductionPlanRequest):
    """Step 3: persist and approve the COMPLETE execution plan (CR-070):
    finding UID, snapshot, audit job, specification (pinned hash), exact
    command, environment, isolation policy, resource limits and network
    authorization — hashed and frozen. Execution later consumes THIS plan
    exactly; any other command or policy is rejected. Nothing executes."""
    import hashlib as _hashlib
    import json as _json

    ctx = get_context()
    row = ctx.db.query_one(
        "SELECT id, job_id, snapshot_id, uid FROM findings WHERE id = ?", (finding_id,))
    if not row:
        raise HTTPException(404, "finding not found")
    if not row["job_id"]:
        raise HTTPException(422, "reproduction requires the finding's originating audit job")
    if req.authority not in ("declared_local_operator", "authenticated_identity"):
        raise HTTPException(422,
                            "plan approval requires explicitly declared authority")
    if not (req.approved_by or "").strip():
        raise HTTPException(422, "plan approval requires a recorded approver identity")
    if not (req.command or "").strip():
        raise HTTPException(422, "a non-empty execution command is required")
    spec = ctx.db.query_one("SELECT * FROM assertion_specs WHERE id = ?",
                            (req.spec_id,))
    if not spec or spec["finding_id"] != finding_id:
        raise HTTPException(422, "specification is not bound to this finding")
    if (spec["status"] if "status" in spec.keys() else None) != "approved":
        raise HTTPException(422, "specification is not approved")
    spec_hash = spec["spec_hash"] if "spec_hash" in spec.keys() else None
    if not spec_hash:
        raise HTTPException(422,
                            "specification carries no approval-time hash (CR-077)")
    cfg = ctx.config.testing
    # CR-080: resolve and freeze the COMPLETE EFFECTIVE isolation policy at
    # approval time — the resolved sandbox tier (strong/weak/host), weak-tier
    # authorization, network policy, environment and resource limits. A tier
    # that cannot be delivered NOW cannot be approved (honest refusal).
    from coderaven.testing.sandbox import resolve_level

    required_tier, tier_explanation = resolve_level(
        cfg.sandbox, allow_network=bool(req.allow_network),
        allow_weak=getattr(cfg, "allow_weak_sandbox", False))
    if required_tier == "refuse":
        raise HTTPException(422,
                            "the requested isolation tier cannot be delivered "
                            f"on this host right now: {tier_explanation}")
    isolation_json = _json.dumps({
        "required_tier": required_tier,
        "requested": cfg.sandbox,
        "tier_explanation": tier_explanation,
        "allow_weak_sandbox": bool(getattr(cfg, "allow_weak_sandbox", False)),
        "allow_network": bool(req.allow_network),
        "env": {},
        "limits": {"timeout": cfg.timeout, "memory_limit_mb": cfg.memory_limit_mb,
                   "cpu_seconds": cfg.cpu_seconds,
                   "max_output_bytes": cfg.max_output_bytes},
    }, sort_keys=True)
    plan_hash = _hashlib.sha256(_json.dumps({
        "finding_uid": row["uid"], "snapshot_id": row["snapshot_id"],
        "job_id": row["job_id"], "spec_id": req.spec_id, "spec_hash": spec_hash,
        "command": req.command, "env_json": "{}",
        "isolation_policy": required_tier,
        "isolation_json": isolation_json,
        "resource_limits_json": _json.dumps({
            "timeout": cfg.timeout, "memory_limit_mb": cfg.memory_limit_mb,
            "cpu_seconds": cfg.cpu_seconds,
            "max_output_bytes": cfg.max_output_bytes}),
        # stored (and therefore re-verified) as the INTEGER 0/1 row form —
        # the verifier recomputes the hash FROM the persisted row (CR-070)
        "allow_network": 1 if req.allow_network else 0}, sort_keys=True).encode()
    ).hexdigest()
    plan_id = ctx.db.insert("reproduction_plans", {
        "finding_id": finding_id, "finding_uid": row["uid"],
        "snapshot_id": row["snapshot_id"], "job_id": row["job_id"],
        "spec_id": req.spec_id, "spec_hash": spec_hash,
        "command": req.command, "env_json": "{}",
        "isolation_policy": required_tier,
        "isolation_json": isolation_json,
        "resource_limits_json": _json.dumps({
            "timeout": cfg.timeout, "memory_limit_mb": cfg.memory_limit_mb,
            "cpu_seconds": cfg.cpu_seconds,
            "max_output_bytes": cfg.max_output_bytes}),
        "allow_network": 1 if req.allow_network else 0,
        "plan_hash": plan_hash, "status": "approved",
        "approved_by": req.approved_by.strip(), "authority": req.authority,
        "created_at": time.time()})
    return {"plan_id": plan_id, "plan_hash": plan_hash,
            "spec_id": req.spec_id, "command": req.command,
            "isolation_policy": required_tier,
            "isolation_policy_explanation": tier_explanation,
            "network_allowed": bool(req.allow_network),
            "resource_limits": {"timeout_sec": cfg.timeout,
                                "memory_limit_mb": cfg.memory_limit_mb,
                                "cpu_seconds": cfg.cpu_seconds},
            "note": "plan approved and frozen — execute only THIS exact plan"}


@router.post("/findings/{finding_id}/reproduction/execute")
async def reproduction_execute(finding_id: int, req: ReproductionExecuteRequest):
    """Steps 4-9: atomic plan claiming, sandboxed execution of the APPROVED
    command against the exact snapshot, genuine runner persistence,
    independent evaluation of the approved specification, evidence recording
    with authenticated provenance, and finding re-evaluation.

    CR-073: intended HTTP statuses are preserved (refusals stay 4xx, not
    500). CR-074: re-verification is DETERMINISTIC-ONLY by default; AI
    verification runs through the same authorized standalone chain as
    /verify — authorization failures are surfaced, never suppressed or
    silently transmitted.
    """
    from fastapi import HTTPException as _HTTPException

    from coderaven.ai.base import ProviderError

    ctx = get_context()
    row = ctx.db.query_one(
        "SELECT id, job_id, snapshot_id, uid FROM findings WHERE id = ?", (finding_id,))
    if not row:
        raise HTTPException(404, "finding not found")
    if not row["job_id"]:
        raise HTTPException(422, "reproduction requires the finding's originating audit job")
    if req.authority not in ("declared_local_operator", "authenticated_identity"):
        raise HTTPException(422,
                            "reproduction execution requires explicitly declared "
                            "authority — it can produce gate-relevant evidence")
    if not (req.authorized_by or "").strip():
        raise HTTPException(422, "authorization requires a recorded operator identity")
    # CR-081: COMPLETE plan integrity is validated and the plan claimed in
    # ONE atomic transaction BEFORE any side effect — a tampered, revoked,
    # stale or mismatched plan is refused before process creation
    try:
        engine_pre = ctx.engine_factory()
        with ctx.db.transaction():
            plan = engine_pre.verifier.authorize_plan_execution(finding_id, req.plan_id)
            claimed = ctx.db.execute_rowcount(
                "UPDATE reproduction_plans SET status = 'claimed', claimed_at = ? "
                "WHERE id = ? AND status = 'approved'", (time.time(), req.plan_id))
            if claimed == 0:
                raise ValueError(
                    "execution plan could not be claimed — already claimed or "
                    "voided (CR-070/081)")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    try:
        runner = ctx.test_runner
        result = runner.run_command(
            row["snapshot_id"], row["job_id"], plan["command"],
            allow_network=bool(plan["allow_network"]), plan_id=req.plan_id,
            resource_limits=json.loads(plan["resource_limits_json"] or "{}"),
            approved_policy=json.loads(plan["isolation_json"] or "{}") or None)
        if result.status != "completed":
            # CR-071: refused/cancelled/skipped/failed executions are
            # recorded honestly but can never produce evidence — surface
            # the runner's reason
            raise _HTTPException(
                422, f"reproduction execution did not complete "
                f"({result.status}): {(result.error or '')[:300]}")
        engine = ctx.engine_factory()
        record = engine.verifier.record_reproduction_execution(
            finding_id, plan["spec_id"], result.run_row_id,
            authorized_by=req.authorized_by, authority=req.authority)
        # step 9: re-evaluate the finding with the new evidence.
        # CR-074 + 1.0.7 consistency fix: deterministic-only by default; AI
        # verification runs through THE SAME shared standalone authorization
        # service as /verify — external-transmission consent applies only to
        # genuinely external destinations; loopback/trusted-LAN providers
        # verify without historical external consent
        if req.verify_with_ai:
            with _verification_authorization(
                    ctx, row,
                    reauthorize_changed_provider=bool(
                        req.reauthorize_changed_provider
                        and req.authority in ("declared_local_operator",
                                              "authenticated_identity")
                        and (req.authorized_by or "").strip())) as authz:
                (recorded_provider, recorded_model, recorded_destination,
                 fresh_external, trusted_lan) = authz
                with ctx.manager.inference_context(
                        job_key=f"job:{row['job_id']}", scope="verification",
                        provider=recorded_provider, model=recorded_model,
                        repo_snapshot_id=row["snapshot_id"],
                        required_destination=recorded_destination,
                        allow_changed_destination=fresh_external,
                        trusted_lan=trusted_lan,
                        allow_external=bool(json.loads(
                            (ctx.db.query_one(
                                "SELECT config_json FROM jobs WHERE id = ?",
                                (row["job_id"],))
                             or {"config_json": "{}"})["config_json"] or "{}"
                        ).get("allow_external_inference"))):
                    status = await engine.verifier.verify_finding(
                        finding_id, propagate_authorization_errors=True)
            verification_mode = "ai_verified"
        else:
            status = await engine.verifier.verify_finding(finding_id, allow_ai=False)
            verification_mode = "deterministic_only"
    except _HTTPException:
        raise
    except ProviderError as exc:
        # CR-074: authorization failures are surfaced accurately — never
        # suppressed as "engine unavailable" and never silently transmitted
        raise HTTPException(403, f"inference authorization refused: {exc}") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except Exception as exc:
        # preserve the authoritative execution record; avoid exposing
        # internal details beyond the exception class name
        raise HTTPException(
            500, f"reproduction workflow failed ({type(exc).__name__})") from exc
    ctx.events.publish(row["job_id"], "info",
                       f"reproduction evidence recorded for {row['uid']} "
                       f"(classification: {record['classification']})",
                       stage="reproduction", agent="reproduction_workflow",
                       data={"finding_id": finding_id,
                             "classification": record["classification"]})
    return {"finding_id": finding_id, "classification": record["classification"],
            "reasons": record["classification_reasons"],
            "execution_id": record["execution_id"], "plan_id": req.plan_id,
            "verification_mode": verification_mode, "status": status,
            "note": "qualification consumes this status on the next release "
                    "evaluation (step 10)"}


class ReverifyRequest(BaseModel):
    """CR-064: standalone verification request. External transmission to a
    CHANGED provider configuration requires a fresh explicit authorization
    with declared authority — historical consent alone never covers it."""
    reauthorize_changed_provider: bool = False
    authority: str | None = None
    authorized_by: str | None = None


@router.post("/findings/{finding_id}/verify")
async def reverify_finding(finding_id: int, req: ReverifyRequest | None = None):
    """Run (or re-run) the independent verification engine for one finding.

    CR-049: standalone verification establishes its OWN explicitly scoped
    inference authorization (bound to the finding's snapshot; transmission
    consent inherited ONLY from the original audit's recorded job
    configuration — never ambient). Prior verification/adjudication evidence
    is PRESERVED if verification fails (the 1.0.3 code wiped
    verification_json up front, destroying recorded risk acceptance even on
    failure). Authorization failures surface as 403, not misleading 500s."""
    ctx = get_context()
    row = ctx.db.query_one(
        "SELECT id, job_id, snapshot_id FROM findings WHERE id = ?", (finding_id,))
    if not row:
        raise HTTPException(404, "finding not found")
    if not row["job_id"]:
        # agent-run records are job-scoped; standalone verification applies
        # to audit findings, which always carry their originating job
        raise HTTPException(422, "verification requires the finding's originating audit job")
    req = req or ReverifyRequest()
    # 1.0.7: route through THE shared standalone verification authorization
    # service (identical to the reproduction workflow's AI path — no
    # duplicated authorization logic). The prior verification/adjudication
    # evidence is PRESERVED on failure; authorization failures surface as
    # 403, never misleading 500s.
    try:
        engine = ctx.engine_factory()
        with _verification_authorization(
                ctx, row,
                reauthorize_changed_provider=bool(
                    req.reauthorize_changed_provider
                    and req.authority in ("declared_local_operator",
                                          "authenticated_identity")
                    and (req.authorized_by or "").strip())) as authz:
            (recorded_provider, recorded_model, recorded_destination,
             fresh_external, trusted_lan) = authz
            with ctx.manager.inference_context(
                    job_key=f"job:{row['job_id']}", scope="verification",
                    provider=recorded_provider, model=recorded_model,
                    repo_snapshot_id=row["snapshot_id"],
                    required_destination=recorded_destination,
                    allow_changed_destination=fresh_external,
                    trusted_lan=trusted_lan,
                    allow_external=bool(json.loads(
                        (ctx.db.query_one("SELECT config_json FROM jobs WHERE id = ?",
                                          (row["job_id"],))
                         or {"config_json": "{}"})["config_json"] or "{}"
                    ).get("allow_external_inference"))):
                status = await engine.verifier.verify_finding(
                    finding_id, propagate_authorization_errors=True)
    except HTTPException:
        raise
    except ProviderError as exc:
        raise HTTPException(403, f"inference authorization refused: {exc}") from exc
    except Exception as exc:
        # prior verification_json intact — the failure never erases history
        raise HTTPException(500, f"verification failed: {exc}") from exc
    return {"finding_id": finding_id, "status": status}


class RepairRequest(BaseModel):
    provider: str | None = None
    patch_mode: str | None = None  # CR-107: per-request fallback selection (unified_diff)


@router.post("/findings/{finding_id}/repair")
async def propose_repair(finding_id: int, req: RepairRequest):
    """Generate an AI patch proposal for a finding (requires a provider)."""
    ctx = get_context()
    row = ctx.db.query_one("SELECT id, job_id FROM findings WHERE id = ?", (finding_id,))
    if not row:
        raise HTTPException(404, "finding not found")
    try:
        patch_id = await ctx.repair.propose(finding_id, row["job_id"], req.provider,
                                            patch_mode=req.patch_mode)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        # CR-055: invalid proposals surface as validation errors
        raise HTTPException(422, str(exc)) from exc
    except ProviderError as exc:
        # CR-049: authorization failures surface accurately
        raise HTTPException(403, f"inference authorization refused: {exc}") from exc
    except Exception as exc:
        raise HTTPException(500, f"patch proposal failed: {exc}") from exc
    return {"patch_id": patch_id}


@router.get("/patches/{patch_id}")
def get_patch(patch_id: int):
    ctx = get_context()
    row = ctx.db.query_one("SELECT * FROM patches WHERE id = ?", (patch_id,))
    if not row:
        raise HTTPException(404, "patch not found")
    return {**dict(row), "diff": row["patch_text"]}


@router.get("/patches/{patch_id}/raw")
def patch_raw(patch_id: int):
    ctx = get_context()
    row = ctx.db.query_one("SELECT patch_text FROM patches WHERE id = ?", (patch_id,))
    if not row:
        raise HTTPException(404, "patch not found")
    return PlainTextResponse(row["patch_text"], media_type="text/x-diff")


@router.post("/patches/{patch_id}/export")
def patch_export(patch_id: int):
    ctx = get_context()
    try:
        path = ctx.repair.export(patch_id, ctx.config.reports.output_dir)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"exported": True, "path": path}


@router.post("/patches/{patch_id}/apply")
def patch_apply(patch_id: int, approve: bool = False):
    """Apply a patch to an ISOLATED working copy. Requires approve=true —
    the original repository is never modified."""
    ctx = get_context()
    try:
        return ctx.repair.apply(patch_id, approve)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


# ------------------------------------------------------------------ reports
@router.post("/audits/{job_id}/reports")
def generate_reports(job_id: int):
    ctx = get_context()
    from coderaven.reports.common import write_report_files

    try:
        made = write_report_files(ctx.db, job_id, ctx.config.reports.output_dir)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"generated": made}


@router.get("/audits/{job_id}/reports")
def list_reports(job_id: int):
    ctx = get_context()
    rows = ctx.db.query("SELECT * FROM reports WHERE job_id = ? ORDER BY id", (job_id,))
    return [dict(r) for r in rows]


@router.get("/reports/{report_id}/download")
def download_report(report_id: int):
    ctx = get_context()
    row = ctx.db.query_one("SELECT * FROM reports WHERE id = ?", (report_id,))
    if not row:
        raise HTTPException(404, "report not found")
    from pathlib import Path

    path = Path(row["path"])
    if not path.is_file():
        raise HTTPException(410, "report file missing on disk")
    media = {"pdf": "application/pdf", "html": "text/html", "json": "application/json",
             "csv": "text/csv", "markdown": "text/markdown",
             "sarif": "application/json"}.get(row["format"], "application/octet-stream")
    return FileResponse(path, media_type=media, filename=path.name)


@router.get("/meta/finding-vocab")
def finding_vocab():
    return {"statuses": FINDING_STATUSES, "severities": SEVERITIES}
