"""Multi-agent orchestration: run agent roles over a durable work queue,
persist findings, update coverage, and record every agent run.

CR-018: work items are enumerated once and tracked across checkpoints —
completed, pending and failed item ids are persisted after every batch, so
resume never loses or duplicates work. CR-022: model-reported paths and
findings are validated against the actual batch/snapshot before any coverage
or persistence happens; invalid claims are rejected (findings quarantined for
human review, never counted as verified). CR-023: agent runs end with an
honest outcome — completed only when every batch succeeded.
"""
from __future__ import annotations

import asyncio
import logging
import time

from coderaven.agents.base import Agent
from coderaven.agents.context import ContextBuilder
from coderaven.agents.profiles import (
    overlay_specialist_model,
    provider_config,
    resolve_specialist_model,
)
from coderaven.agents.roles import ROLE_MAP
from coderaven.analyzers.base import Finding
from coderaven.audit.findings import finding_row, make_uid
from coderaven.audit.findings import validate_location
from coderaven.core.cancel import CancelToken
from coderaven.core.events import EventBus
from coderaven.coverage.tracker import CoverageTracker

log = logging.getLogger("coderaven.agents.orchestrator")


class AgentOrchestrator:
    def __init__(self, db, events: EventBus, snapshot_service, ctx: ContextBuilder,
                 manager, cfg_audit, coverage: CoverageTracker):
        self.db = db
        self.events = events
        self.snap = snapshot_service
        self.ctx = ctx
        self.manager = manager
        self.cfg = cfg_audit
        self.coverage = coverage

    # ------------------------------------------------------------- findings
    def persist_finding(self, job_id: int, snapshot_id: int, agent_key: str,
                        fm, valid_files: set[str],
                        snapshot_root=None) -> int | None:
        """CR-022: validate the finding's location against the snapshot BEFORE
        persistence. Invalid locations are quarantined with status
        requires_human_review — never silently accepted, never verified."""
        note = None
        try:
            loc_err = validate_location(
                {"file_path": fm.file_path, "line_start": fm.line_start,
                 "line_end": fm.line_end}, valid_files, snapshot_root)
        except Exception as exc:
            loc_err = f"validation error: {exc}"
        if loc_err:
            note = f"QUARANTINED (invalid location: {loc_err})"
        finding = Finding(
            uid=make_uid("AI"), title=fm.title, severity=fm.severity,
            confidence=fm.confidence, status="suspected_defect",
            category=fm.category, file_path=fm.file_path,
            line_start=fm.line_start, line_end=fm.line_end,
            evidence=fm.evidence, explanation=fm.explanation, impact=fm.impact,
            reproduction=fm.reproduction, repair_recommendation=fm.repair_recommendation,
            regression_test=fm.regression_test,
            origin_agent=agent_key, origin_type="ai",
        )
        if note:
            finding.status = "requires_human_review"
            finding.explanation = f"{note} | {finding.explanation or ''}"[:1900]
        # CR-101: stable fingerprint (path + symbol + family + rule + evidence)
        fingerprint = None
        try:
            from coderaven.audit.fingerprint import finding_fingerprint

            sym_row = None
            if fm.file_path:
                sym_line = fm.line_start or 10**9
                sym_row = self.db.query_one(
                    "SELECT name, qualified_name, kind, line_start, line_end FROM symbols "
                    "WHERE snapshot_id = ? AND file_path = ? AND line_start IS NOT NULL "
                    "AND line_start <= ? ORDER BY line_start DESC LIMIT 1",
                    (snapshot_id, fm.file_path.replace("\\", "/"), sym_line))
            fingerprint = finding_fingerprint(
                {"file_path": fm.file_path, "category": fm.category,
                 "evidence": fm.evidence, "origin_tool": None},
                dict(sym_row) if sym_row else None)
        except Exception:
            fingerprint = None
        fid = self.db.insert("findings", {**finding_row(finding),
                                          "job_id": job_id, "snapshot_id": snapshot_id,
                                          "dedup_key": None,
                                          "finding_fingerprint": fingerprint,
                                          "created_at": time.time(),
                                          "updated_at": time.time()})
        self.events.publish(job_id, "warning",
                            f"{'[quarantined] ' if note else 'Finding '}"
                            f"[{fm.severity}] {fm.title[:90]}",
                            stage="ai_analysis", agent=agent_key,
                            data={"finding_id": fid, "file": fm.file_path,
                                  "severity": fm.severity, "kind": "finding",
                                  "quarantined": bool(note)})
        return fid

    # ----------------------------------------------------------------- run
    async def run_role(self, agent: Agent, snapshot_id: int, repo_id: int,
                       work_items: list[dict], mode_description: str,
                       task_prompt: str, extra_preamble: str = "",
                       checkpoint_cb=None, completed_ids: set[str] | None = None,
                       cancel_token: CancelToken | None = None, job_cfg: dict | None = None) -> dict:
        """Run one agent role over its durable work queue.

        checkpoint_cb(stats_patch) is invoked after every batch so the engine
        can persist completed/failed item ids and coverage ranges (CR-018).
        An agent run finishes 'completed' only when zero batches failed
        (CR-023); partial failures produce 'partial' with recoverable state.
        """
        agent.start_run()
        completed_ids = set(completed_ids or [])
        stats = {"findings": 0, "batches": 0, "failed_batches": 0,
                 "failed_items": [], "limitations": [],
                 "files_examined": {}, "rejected_claims": 0, "quarantined": 0}
        # CR-108: production retrieval + bounded investigation. Both are
        # read-only over the authorized snapshot, budget-bounded, and every
        # delivery is recorded — retrieval is never counted as examination.
        self._retriever = None
        try:
            from coderaven.repo.investigate import InvestigationInterface

            self._investigation = InvestigationInterface(
                self.db, self.snap, snapshot_id,
                request_budget=int(getattr(self.cfg, "investigation_budget", 6)))
        except Exception:
            self._investigation = None
        _retrieval_enabled = bool((job_cfg or {}).get(
            "retrieval_context", getattr(self.cfg, "retrieval_context", False)))
        stats["retrieval"] = {"enabled": _retrieval_enabled,
                              "sections_delivered": 0, "delivered_chars": 0}
        stats["investigations"] = []
        item_budget = max(800, int(agent.context_length
                                   * (1.0 - self.cfg.context_token_reserve)) - 1400)
        pending = [it for it in work_items if it["id"] not in completed_ids]
        if not work_items:
            agent.finish_run("skipped", "no target files in scope")
            return stats
        if not pending:
            agent.finish_run("completed", None)
            stats["batches"] = 0
            return stats
        agent.set_system_context(mode_description, self.ctx.repo_overview(snapshot_id))
        standards = self.ctx.standards_context(repo_id)
        manifests = self.ctx.dependency_manifests(
            snapshot_id, self.snap.snapshot_dir(snapshot_id),
            [it["path"] for it in work_items[:50]])
        valid_files = {f["path"] for f in self.snap.files(snapshot_id)}
        snapshot_root = self.snap.snapshot_dir(snapshot_id)

        # Keep 32K context; still bound files-per-call so 600s timeout can
        # cover prefill+generation on CPU/P2000 (job 58: 8 files / 17k prompt
        # exhausted 600s before a closed JSON object).
        groups = self.ctx.group_items(pending, item_budget, max_items=4)
        total_groups = len(groups)
        batch_idx = 0
        try:
            for group in groups:
                if agent.cancelled or (cancel_token is not None and cancel_token.cancelled):
                    agent.finish_run("interrupted", "cancelled by user")
                    stats["cancelled"] = True
                    return stats
                batch_idx += 1
                batch = self.ctx.assemble_group(
                    snapshot_id, group, extra_preamble, standards, manifests)
                self.events.publish(
                    agent.job_id, "info",
                    f"{agent.role.title}: analyzing batch {batch_idx}/{total_groups} "
                    f"({len(batch.files)} delivery units)", stage="ai_analysis",
                    agent=agent.role.key,
                    data={"batch": batch_idx, "batches": total_groups})
                # CR-108: relevance-ranked retrieval context for THIS batch
                # (affected symbols, graph callers, config, tests) — bounded
                # by the configured token budget; delivered ranges recorded.
                if _retrieval_enabled and batch.files:
                    try:
                        from coderaven.repo.retrieval import SourceRetriever

                        if self._retriever is None:
                            self._retriever = SourceRetriever(
                                self.db, snapshot_id, self.snap)
                        first = batch.files[0]
                        _graph_on = bool((job_cfg or {}).get(
                            "graph_context",
                            getattr(self.cfg, "graph_context", False)))
                        focused = self.ctx.focused_evidence(
                            snapshot_id,
                            query=" ".join(fs.path for fs in batch.files[:3])
                                  + " " + agent.role.title,
                            affected={"file_path": first.path,
                                      "line_start": first.start_line},
                            token_budget=int(getattr(
                                self.cfg, "retrieval_token_budget", 2500)),
                            include_graph=_graph_on)
                        stats["retrieval"]["graph"] = _graph_on
                        if focused:
                            batch.preamble = (batch.preamble or "") + "\n" + focused
                            stats["retrieval"]["sections_delivered"] += focused.count("--- ")
                            stats["retrieval"]["delivered_chars"] += len(focused)
                    except Exception as exc:
                        stats["retrieval"]["error"] = str(exc)[:200]
                agent._investigation = self._investigation
                report, meta = await agent.analyze_batch(batch, task_prompt)
                if report is None:
                    stats["failed_batches"] += 1
                    failed_ids = [it["id"] for it in group]
                    stats["failed_items"].extend(failed_ids)
                    if meta.get("als_used"):
                        stats["als_failed"] = True
                        why = (meta.get("stage_errors") or ["ALS loop produced no report"])[-1]
                        msg = (f"{agent.role.title}: ALS investigation failed "
                               f"({meta.get('outcome')}: {why}); "
                               f"calls={meta.get('als_calls')} "
                               f"refused={meta.get('als_refused')} "
                               f"tools={len(meta.get('als_steps') or [])} — items "
                               f"{failed_ids} remain PENDING")
                    else:
                        msg = (
                            f"{agent.role.title}: batch {batch_idx} produced invalid JSON "
                            f"after {meta.get('attempts', 0)} attempts — items "
                            f"{failed_ids} remain PENDING in the work queue and are "
                            "not counted as examined")
                    self.events.publish(
                        agent.job_id, "error", msg,
                        stage="ai_analysis", agent=agent.role.key,
                        data={"failed_items": failed_ids, "als": meta.get("als_used"),
                              "als_steps": meta.get("als_steps")})
                    if checkpoint_cb:
                        checkpoint_cb({"failed_items": failed_ids})
                    continue
                stats["batches"] += 1
                delivered: dict[str, list[tuple[int, int, bool]]] = {}
                for fs in batch.files:
                    delivered.setdefault(fs.path, []).append(
                        (fs.start_line, fs.end_line, fs.fully_included))
                for fm in report.findings:
                    fid = self.persist_finding(agent.job_id, snapshot_id,
                                               agent.role.key, fm,
                                               valid_files, snapshot_root)
                    if fid:
                        stats["findings"] += 1
                        if fid and self.db.query_one(
                                "SELECT status FROM findings WHERE id = ?",
                                (fid,))["status"] == "requires_human_review":
                            stats["quarantined"] += 1
                # CR-108: bounded investigative follow-ups for fresh findings
                # (find_callers / find_tests) — read-only, budgeted, recorded.
                if self._investigation is not None:
                    for fm in report.findings[:3]:
                        if not fm.file_path:
                            continue
                        outs = self._investigation.execute([
                            {"operation": "find_callers", "target": fm.file_path},
                            {"operation": "find_tests", "target": fm.file_path}])
                        summary = [{"op": o.request.operation,
                                    "ok": o.ok,
                                    "hits": len(o.results or []),
                                    "error": o.error} for o in outs]
                        stats["investigations"].append(
                            {"finding": fm.title[:80], "ops": summary})
                        self.events.publish(
                            agent.job_id, "info",
                            f"investigation for '{fm.title[:60]}': "
                            + ", ".join(f"{s['op']}={'ok' if s['ok'] else 'refused'}({s['hits']})"
                                        for s in summary),
                            stage="ai_analysis", agent=agent.role.key,
                            data={"investigations": summary})
                batch_paths = set(delivered)
                acknowledged_paths: set[str] = set()
                for ex in report.examined:
                    # CR-022: claims about files not delivered in this batch
                    # are rejected outright — no out-of-scope coverage.
                    if ex.path not in batch_paths:
                        stats["rejected_claims"] += 1
                        continue
                    # CR-053: duplicate acknowledgements of the same path are
                    # harmless — one acknowledgement per path per batch
                    if ex.path in acknowledged_paths:
                        stats["rejected_claims"] += 1
                        continue
                    fully = bool(ex.fully_examined) and all(
                        inc for (_s, _e, inc) in delivered[ex.path])
                    # CR-051: persist the ACTUAL delivered chunks this role
                    # acknowledged, so per-role completion is evidence-based
                    self.coverage.record_agent_review(
                        agent.job_id, ex.path, agent.role.key, fully, ex.notes,
                        ranges=delivered[ex.path])
                    acknowledged_paths.add(ex.path)
                    if fully:
                        stats["files_examined"][ex.path] = "fully_examined"
                    else:
                        stats["files_examined"][ex.path] = "partially_examined"
                for lim in report.limitations:
                    stats["limitations"].append(lim[:300])
                # CR-053: an item is completed ONLY when its required
                # inspection criteria are satisfied — the agent acknowledged
                # examining the item's file in this batch (empty but
                # schema-valid reports, omitted files and unacknowledged
                # chunks satisfy nothing). Unacknowledged items stay PENDING
                # for a bounded retry; after the retry bound they are
                # reported honestly as unresolved instead of silently
                # counting as examined work.
                done_ids = [it["id"] for it in group if it["path"] in acknowledged_paths]
                unacknowledged = [it for it in group if it["path"] not in acknowledged_paths]
                retry_bound = 2
                retried, failed_now = [], []
                for it in unacknowledged:
                    item_retries = stats.setdefault("item_retries", {})
                    if item_retries.get(it["id"], 0) < retry_bound:
                        item_retries[it["id"]] = item_retries.get(it["id"], 0) + 1
                        retried.append(it)
                    else:
                        failed_now.append(it)
                completed_ids.update(done_ids)
                if retried:
                    pending.extend(retried)
                    stats["retried_items"] = sorted(
                        set(stats.get("retried_items", [])) | {it["id"] for it in retried})
                if failed_now:
                    stats["failed_items"].extend([it["id"] for it in failed_now])
                    self.events.publish(
                        agent.job_id, "warning",
                        f"{agent.role.title}: {len(failed_now)} work item(s) never "
                        "acknowledged examination after bounded retries — reported "
                        "as UNRESOLVED, not completed",
                        stage="ai_analysis", agent=agent.role.key,
                        data={"unresolved_items": [it["id"] for it in failed_now]})
                stats["completed_items"] = sorted(completed_ids)
                if checkpoint_cb:
                    checkpoint_cb({"completed_items": done_ids})
                self.db.update("jobs", agent.job_id, {
                    "progress": min(0.99, self.db.query_one(
                        "SELECT progress FROM jobs WHERE id = ?", (agent.job_id,))["progress"]
                        + 0.5 / max(1, total_groups) / max(1, len(ROLE_MAP)) + 0.005)
                })
            unresolved = len(stats.get("failed_items", [])) + len(stats.get("retried_items", []))
            if stats["failed_batches"] == 0 and unresolved == 0:
                agent.finish_run("completed")
            elif stats["batches"] > 0:
                # CR-053: unacknowledged/unresolved work makes the run
                # honestly partial — successful JSON parsing alone is not
                # completed required work
                agent.finish_run("partial",
                                 f"{stats['failed_batches']} batch(es) failed; "
                                 "failed items remain in the durable work queue")
            else:
                if stats.get("als_failed"):
                    agent.finish_run("failed", "ALS investigation produced no report")
                else:
                    agent.finish_run("failed", "every batch failed structured-output validation")
        except asyncio.CancelledError:
            agent.finish_run("interrupted", "cancelled")
            stats["cancelled"] = True
            raise
        except Exception as exc:
            log.exception("agent %s crashed", agent.role.key)
            agent.finish_run("failed", f"{type(exc).__name__}: {exc}")
            stats["error"] = f"{type(exc).__name__}: {exc}"
            for path in sorted({it["path"] for it in work_items})[:50]:
                self.coverage.record_analysis_failed(agent.job_id, path, "ai",
                                                     f"agent {agent.role.key} failed")
        return stats

    def specialist_evidence_brief(self, job_id: int, exclude_role: str | None = None,
                                  limit: int = 24) -> str:
        """Compact prior-finding pack for later specialists.

        Sequential roles receive analyzer + earlier AI claims as evidence to
        challenge or extend. This is not independent proof and is not a
        substitute for reading source.
        """
        rows = self.db.query(
            "SELECT origin_type, origin_tool, origin_agent, title, severity, "
            "file_path, line_start, substr(evidence, 1, 180) AS ev "
            "FROM findings WHERE job_id = ? ORDER BY id DESC LIMIT ?",
            (job_id, limit * 3))
        lines: list[str] = []
        for r in rows or []:
            if exclude_role and r["origin_agent"] == exclude_role:
                continue
            src = r["origin_agent"] or r["origin_tool"] or r["origin_type"]
            loc = f"{r['file_path']}:{r['line_start'] or '?'}"
            lines.append(
                f"- [{r['severity']}] ({src}) {loc} {r['title'][:120]} | {r['ev'] or ''}")
            if len(lines) >= limit:
                break
        if not lines:
            return ""
        return (
            "Prior findings in this job (challenge or extend; do not treat "
            "agreement as verification):\n" + "\n".join(lines)
        )

    async def run_roles(self, role_keys: list[str], job_id: int, snapshot_id: int,
                        repo_id: int, target_paths: list[str], mode_description: str,
                        task_prompt: str, cancel_token: CancelToken | None,
                        per_role_paths: dict[str, list[str]] | None = None,
                        provider_name: str | None = None,
                        model: str | None = None,
                        work_state: dict | None = None,
                        checkpoint_cb=None, job_cfg: dict | None = None) -> dict:
        """Run several roles. ``work_state`` carries the durable per-role work
        queues ({role: {"items": [...], "completed": [...], "failed": [...]}})
        so resumed audits continue exactly where they stopped (CR-018)."""
        overall = {"roles": {}, "findings": 0}
        max_conc = max(1, int(self.cfg.max_concurrent_agents))
        work_state = work_state or {}

        async def _one(role_key: str) -> None:
            if cancel_token is not None and cancel_token.cancelled:
                return
            paths = (per_role_paths or {}).get(role_key, target_paths)
            state = work_state.setdefault(
                role_key, {"items": [], "completed": [], "failed": []})
            role_kwargs = overlay_specialist_model(
                self.manager, role_key,
                {"provider_name": provider_name, "model": model},
                task="review")
            role_model = role_kwargs.get("model") or model
            pcfg = provider_config(self.manager, provider_name)
            routing = resolve_specialist_model(pcfg, role_key=role_key, task="review")
            if not state["items"]:
                state["items"] = self.ctx.build_work_items(
                    snapshot_id, paths,
                    model_context=self._role_context(provider_name, role_model),
                    context_reserve=self.cfg.context_token_reserve)
            agent = Agent(role_key, self.manager, self.db, self.events, job_id,
                          provider_name=provider_name, model=role_model,
                          inference_snapshot_id=snapshot_id,
                          response_mode=(job_cfg or {}).get("response_mode"),
                          constrained_output=(job_cfg or {}).get(
                              "constrained_output"))
            if routing.get("reason"):
                agent.routing_reason = routing["reason"]

            def _cb(patch: dict) -> None:
                # CR-018: durable progress — run_role emits single-arg patches;
                # the engine's checkpoint_cb also receives the role key.
                if patch.get("completed_items"):
                    state["completed"] = sorted(
                        set(state["completed"]) | set(patch["completed_items"]))
                    state["failed"] = [f for f in state["failed"]
                                       if f not in set(patch["completed_items"])]
                if patch.get("failed_items"):
                    state["failed"] = sorted(set(state["failed"]) | set(patch["failed_items"]))
                if checkpoint_cb:
                    checkpoint_cb(role_key, state)

            try:
                pack = ""
                if max_conc <= 1:
                    pack = self.specialist_evidence_brief(job_id, exclude_role=role_key)
                stats = await self.run_role(
                    agent, snapshot_id, repo_id, state["items"],
                    mode_description, task_prompt,
                    extra_preamble=pack,
                    completed_ids=set(state["completed"]),
                    checkpoint_cb=_cb, cancel_token=cancel_token,
                    job_cfg=job_cfg)
                overall["roles"][role_key] = stats
                overall["findings"] += stats.get("findings", 0)
            except asyncio.CancelledError:
                raise

        if max_conc <= 1:
            for rk in role_keys:
                if cancel_token is not None and cancel_token.cancelled:
                    break
                await _one(rk)
        else:
            sem = asyncio.Semaphore(max_conc)

            async def _bounded(rk):
                async with sem:
                    await _one(rk)

            await asyncio.gather(*[_bounded(rk) for rk in role_keys])
        return overall

    def _role_context(self, provider_name: str | None, model: str | None) -> int:
        try:
            provider = self.manager.get(provider_name)
            return int(getattr(provider.cfg, "context_length", 8192))
        except Exception:
            return 8192
