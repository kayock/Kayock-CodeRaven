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
from coderaven.analyzers.base import Finding
from coderaven.audit.findings import finding_row, make_uid
from coderaven.audit.findings import validate_location
from coderaven.ai.base import estimate_tokens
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

    def _symbol_aware_split(self, snapshot_id: int, item: dict,
                            budget: int) -> list[dict]:
        """CR-A split, REPAIRED by CR-125: segment estimates are MEASURED
        from the actual slice content (never derived from the budget
        constant), segment ends snap to symbol boundaries, and every
        segment is strictly smaller than the item it came from — the
        gate's shrink check depends on this invariant."""
        start, end = item["start"], item["end"]
        span = max(1, end - start + 1)
        lines: list[str] = []
        try:
            content = self.snap.file_content(snapshot_id, item["path"])
            lines = content.splitlines(keepends=True)
        except Exception:
            lines = []
        seg_text = "".join(lines[start - 1:end]) if lines else ""
        real_est = (estimate_tokens(seg_text) if seg_text.strip()
                    else int(item["est_tokens"]))
        tok_per_line = max(0.1, real_est / span)
        if (budget - 60) < tok_per_line:
            # a line larger than the whole piece budget: character
            # fragments, measured from the actual line content
            return self._fragment_item(snapshot_id, item, budget)
        max_lines = max(20, int((budget - 60) / tok_per_line))
        starts: list[int] = []
        try:
            rows = self.db.query(
                "SELECT line_start FROM symbols WHERE snapshot_id = ? AND file_path = ? "
                "AND line_start > ? AND line_start <= ? ORDER BY line_start",
                (snapshot_id, item["path"], start, end))
            starts = [r["line_start"] for r in rows or []]
        except Exception:
            starts = []
        segments: list[dict] = []
        seg_start = start
        idx = 0
        while seg_start <= end:
            hard_end = min(end, seg_start + max_lines - 1)
            floor = seg_start + int(max_lines * 0.6)
            cand = [s for s in starts if floor <= s <= hard_end]
            seg_end = (cand[-1] - 1) if cand else hard_end
            if seg_end < seg_start:
                seg_end = hard_end
            lines_n = seg_end - seg_start + 1
            seg_slice = "".join(lines[seg_start - 1:seg_end]) if lines else ""
            est = (estimate_tokens(seg_slice) + 60 if seg_slice.strip()
                   else max(60, int(lines_n * tok_per_line)))
            segments.append({
                "id": f"{item['id']}p{idx}", "path": item["path"],
                "start": seg_start, "end": seg_end,
                "total": item["total"], "complete": False,
                "est_tokens": est,
                "parent_item": item["id"],
                # CR-143: children inherit the lineage attempt counter so
                # the per-lineage segmentation bound cannot be reset by
                # re-splitting
                "split_attempts": item.get("split_attempts", 0),
            })
            idx += 1
            seg_start = seg_end + 1
        return segments

    def _fragment_item(self, snapshot_id: int, item: dict,
                       budget: int) -> list[dict]:
        """CR-125: character-fragment segmentation measured from the ACTUAL
        file content. Fragments tile the real line (or the remaining
        fragment range), never a budget-derived estimate, so re-splitting
        either shrinks the delivered range or produces no pieces — the
        caller defers. No phantom fragments beyond the real content."""
        try:
            content = self.snap.file_content(snapshot_id, item["path"])
            lines = content.splitlines(keepends=True)
        except Exception:
            lines = []
        if item.get("frag_line") is not None:
            lo, hi = item["start"], item["end"]
            base = item.get("frag_start", 0)
            stop = item.get("frag_end")
            line_texts = lines[lo - 1:hi] if lines else None
            if line_texts and stop is not None:
                # re-fragmenting an existing fragment: tile the REMAINING
                # range only, so pieces never duplicate sibling fragments
                line_texts = [t[base:stop] for t in line_texts]
        else:
            lo, hi = item["start"], item["end"]
            line_texts = lines[lo - 1:hi] if lines else None
        est = item["est_tokens"]
        if line_texts:
            est = estimate_tokens("".join(line_texts))
        return ContextBuilder._fragment_line(
            item, budget, lo, hi, est_tokens=est, line_texts=line_texts)

    def _bump_progress(self, job_id: int, delta: float,
                       force: bool = False) -> None:
        """P0.2: move the job progress bar. No-op when the job row is gone
        (fixtures and ad-hoc runs pass non-job ids; the 1.1.5 code crashed
        those paths instead of skipping the bookkeeping).

        CR-126: throttled — at most one DB write per 2s per job unless the
        accumulated delta is meaningful. Suppressed deltas are ACCUMULATED
        (never dropped) and flushed by ``force=True`` at run end, so the
        final progress always reflects all completed work."""
        try:
            if not hasattr(self, "_progress_writes"):
                self._progress_writes = {}
                self._progress_pending = {}
            _now = time.monotonic()
            pending = self._progress_pending.get(job_id, 0.0) + delta
            if (not force and pending < 0.02
                    and _now - self._progress_writes.get(job_id, 0.0) < 2.0):
                self._progress_pending[job_id] = pending
                return
            self._progress_pending[job_id] = 0.0
            self._progress_writes[job_id] = _now
            if pending <= 0 and not force:
                return
            row = self.db.query_one("SELECT progress FROM jobs WHERE id = ?", (job_id,))
            if row is None:
                return
            self.db.update("jobs", job_id, {
                "progress": min(0.99, (row["progress"] or 0) + pending)})
        except Exception:
            pass

    async def run_role(self, agent: Agent, snapshot_id: int, repo_id: int,
                       work_items: list[dict], mode_description: str,
                       task_prompt: str, extra_preamble: str = "",
                       checkpoint_cb=None, completed_ids: set[str] | None = None,
                       cancel_token: CancelToken | None = None, job_cfg: dict | None = None,
                       deferred_ids: set[str] | None = None,
                       progress_share: float | None = None) -> dict:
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
        # CR-125/126: deferred items are excluded from the run and
        # disclosed — they are NOT examined and NOT silently retried by
        # recovery (an already-identified infeasible workload is not
        # re-executed without the operator seeing why).
        deferred_ids = set(deferred_ids or set())
        pending = [it for it in work_items
                   if it["id"] not in completed_ids
                   and it["id"] not in deferred_ids]
        stats["deferred_skipped"] = len(
            [it for it in work_items if it["id"] in deferred_ids])
        deferred_ids_run: list[str] = []

        def _defer_item(it: dict, reason: str) -> None:
            stats.setdefault("deferred_items", []).append({
                "id": it["id"], "path": it["path"], "start": it["start"],
                "end": it["end"], "reason": str(reason)[:300]})
            stats["budget_deferred_items"] = \
                stats.get("budget_deferred_items", 0) + 1
            if it["id"] not in deferred_ids_run:
                deferred_ids_run.append(it["id"])
            if checkpoint_cb:
                checkpoint_cb({"deferred_items": [it["id"]]})

        def _defer_group(group: list[dict], reason: str) -> None:
            for it in group:
                _defer_item(it, reason)

        if not work_items:
            agent.finish_run("skipped", "no target files in scope")
            return stats
        if not pending:
            if deferred_ids or deferred_ids_run:
                agent.finish_run(
                    "partial",
                    f"{stats['deferred_skipped']} work item(s) deferred — "
                    "infeasible for the request budget; disclosed in audit "
                    "events, NOT examined")
            else:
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

        # Phase 3 (P1.6) adaptive sizing, REPAIRED by CR-124. Capacity
        # (the model context) is the HARD bound; timeout feasibility is an
        # ESTIMATE. The fixed overhead is MEASURED from the strings this
        # role actually assembles (specialist brief + standards +
        # manifests) instead of an assumed constant. No minimum-value
        # clamps: when the numbers do not fit, the plan says so and the
        # workload is deferred with an actionable reason — the queue never
        # splits against an infeasible budget.
        provider = None
        try:
            provider = self.manager.get(agent.provider_name)
        except Exception:
            provider = None
        timeout_s = float(getattr(getattr(provider, "cfg", None),
                                  "timeout", 600) or 600)
        max_output = int(getattr(agent, "max_output_tokens", None) or 2048)
        margin_s = float(getattr(self.cfg, "batch_time_margin_sec", 90))
        gen_rate_default = float(getattr(self.cfg, "assumed_gen_tok_s", 8.0))
        prefill_rate_default = float(getattr(
            self.cfg, "assumed_prefill_tok_s", 60.0))
        measured = getattr(self, "_provider_gen_tok_s", {})
        gen_rate = float(measured.get(agent.provider_name) or gen_rate_default)
        from coderaven.agents.budget import compute_request_budget
        # CR-142: the measured overhead must cover EVERYTHING assembled
        # before generation: role system prompt, task prompt framing,
        # specialist brief, standards, manifests, structured-output schema
        # and provider message framing (framing_reserve). The character/
        # 4 estimate is an approximation — the plan treats it as such and
        # never claims tokenizer-exact guarantees.
        _agent_system = ""
        try:
            _agent_system = agent._system() or ""
        except Exception:
            _agent_system = ""
        _preamble_full = (
            f"{_agent_system}\n\n{task_prompt or ''}\n\n"
            f"{extra_preamble or ''}\n\nRepository standards & known false positives:\n"
            f"{standards}\n\nDependency manifests:\n{manifests}\n")
        _schema_overhead = 700 if getattr(agent, "constrained_output", True) else 0
        fixed_overhead = (estimate_tokens(_preamble_full)
                          + _schema_overhead)
        plan = compute_request_budget(
            item_capacity=item_budget, fixed_overhead=fixed_overhead,
            timeout_s=timeout_s, max_output=max_output,
            gen_rate_tok_s=gen_rate,
            prefill_rate_tok_s=prefill_rate_default,
            margin_s=margin_s,
            retrieval_max=int(getattr(self.cfg, "retrieval_token_budget", 2500)))
        effective_budget = plan.effective_prefill
        retrieval_budget = plan.retrieval_budget
        source_budget = plan.source_budget
        stats["batch_budget"] = plan.to_dict() | {
            "timeout_sec": timeout_s, "max_output_tokens": max_output,
            "gen_rate_assumed_tok_s": gen_rate,
            "gen_rate_measured": bool(measured.get(agent.provider_name)),
            "gen_time_sec": round(max_output / max(1.0, gen_rate), 1),
            "margin_sec": margin_s,
        }
        for _note in plan.notes:
            self.events.publish(
                agent.job_id, "warning", f"{agent.role.title}: {_note}",
                stage="ai_analysis", agent=agent.role.key,
                data=stats["batch_budget"])
        self.events.publish(
            agent.job_id, "info",
            f"{agent.role.title}: batch budget — request (prefill) "
            f"≤{effective_budget} tokens = source ≤{source_budget} + "
            f"retrieval ≤{retrieval_budget} + measured instructions "
            f"≤{fixed_overhead}; output ≤{max_output}; generation rate "
            f"{gen_rate:.1f} tok/s ("
            + ("measured" if measured.get(agent.provider_name) else "assumed")
            + f"), timeout {timeout_s:.0f}s — context stays "
            f"{agent.context_length}",
            stage="ai_analysis", agent=agent.role.key,
            data=stats["batch_budget"])
        if not plan.feasible:
            # CR-124: the workload cannot fit its effective constraints.
            # Do not split, do not submit, do not manufacture progress:
            # defer every pending item with the actionable reason. Items
            # stay PENDING in the durable work queue, recorded as deferred
            # so recovery discloses them instead of blindly retrying the
            # same infeasible workload. No inference is attempted.
            _reason = plan.reason or "workload infeasible for request budget"
            for it in pending:
                _defer_item(it, _reason)
            self.events.publish(
                agent.job_id, "error",
                f"{agent.role.title}: {_reason} — {len(pending)} work "
                "item(s) DEFERRED, none examined, no inference attempted; "
                "work stays pending in the durable queue",
                stage="ai_analysis", agent=agent.role.key,
                data=stats["batch_budget"])
            if checkpoint_cb:
                checkpoint_cb({"deferred_items": list(deferred_ids_run)})
            agent.finish_run("partial",
                             f"workload infeasible: {_reason[:220]}")
            stats["limitations"].append(
                "request budget infeasible: " + _reason[:260])
            stats["batches"] = 0
            return stats
        agent.request_budget_tokens = effective_budget + 128

        def _split_item(item, budget):
            return self._symbol_aware_split(snapshot_id, item, budget)

        # CR-125: hard bounds for segmentation — attempts per item, total
        # split operations per run, and maximum queue length. Every bound
        # defers work with an explicit reason instead of looping forever.
        _max_item_splits = 24
        _split_cap = 8 * max(1, len(work_items)) + 128
        _queue_cap = 16 * max(1, len(work_items)) + 256
        _budget_mod = __import__(
            "coderaven.agents.budget", fromlist=["MIN_SOURCE_TOKENS"])
        groups = self.ctx.group_items(pending, source_budget, max_items=4,
                                      split_fn=_split_item)
        # CR-125 bookkeeping: segments carry new ids (parent_item); credit a
        # parent item as completed ONLY when every one of its segments
        # completes, so recovery never re-runs fully-inspected work and
        # never marks a partially-inspected parent as done.
        segment_children: dict[str, set[str]] = {}
        seg_parent: dict[str, str] = {}
        for _g in groups:
            for _it in _g:
                _par = _it.get("parent_item")
                if _par:
                    segment_children.setdefault(_par, set()).add(_it["id"])
                    seg_parent[_it["id"]] = _par

        def _register_segments(sub_groups: list[list[dict]]) -> None:
            for _g in sub_groups:
                for _it in _g:
                    _par = _it.get("parent_item")
                    if _par:
                        segment_children.setdefault(_par, set()).add(_it["id"])
                        seg_parent[_it["id"]] = _par
        total_groups = len(groups)
        batch_idx = 0
        total_groups = len(groups)
        provider_fail_elapsed = 0.0
        provider_fail_budget = float(getattr(
            self.cfg, "failed_inference_budget_sec", 1800))
        try:
            from collections import deque

            # CR-A: a deque worklist so the submission gate can split an
            # over-budget batch into corrected sub-groups pushed to the
            # front — ranges are preserved exactly, nothing is discarded.
            queue = deque(groups)
            while queue:
                group = queue.popleft()
                if agent.cancelled or (cancel_token is not None and cancel_token.cancelled):
                    agent.finish_run("interrupted", "cancelled by user")
                    stats["cancelled"] = True
                    return stats
                batch_idx += 1
                # CR-126: the job bar moves when inspection WORK
                # completes, never on batch starts or segmentation. The
                # stage floor (published before the stage handler runs)
                # already shows ai_analysis as in progress; bumping per
                # batch start was what drove Job 66 to a false 99%.
                batch = self.ctx.assemble_group(
                    snapshot_id, group, extra_preamble, standards, manifests)
                self.events.publish(
                    agent.job_id, "info",
                    f"{agent.role.title}: analyzing batch {batch_idx}/{total_groups} "
                    f"({len(batch.files)} delivery units, model "
                    f"{agent.model or 'provider default'})", stage="ai_analysis",
                    agent=agent.role.key,
                    data={"batch": batch_idx, "batches": total_groups,
                          "model": agent.model,
                          "provider": agent.provider_name,
                          "batch_paths": [fs.path for fs in batch.files][:8]})
                # CR-108: relevance-ranked retrieval context for THIS batch
                # (affected symbols, graph callers, config, tests) — bounded
                # by the configured token budget; delivered ranges recorded.
                # Phase 3 (job 65): retrieval attaches to SOURCE batches only.
                # A docs/yaml batch that received 13k chars of retrieval
                # wasted the request budget on the very batch that timed out.
                _retrieval_skipped = None
                _retrieval_attached = False
                batch._preamble_before_retrieval = batch.preamble
                if _retrieval_enabled and batch.files:
                    _first_path = batch.files[0].path.lower()
                    _source_ext = (".py", ".js", ".jsx", ".ts", ".tsx", ".go",
                                   ".rs", ".java", ".rb", ".php", ".c", ".cc",
                                   ".cpp", ".h", ".hpp", ".cs", ".kt", ".swift",
                                   ".scala", ".sh", ".bash", ".sql", ".vue",
                                   ".svelte", ".dart", ".lua", ".pl")
                    if not _first_path.endswith(_source_ext):
                        _retrieval_skipped = (
                            "batch leads with a non-source file — retrieval "
                            "attached to source batches only")
                        stats["retrieval"]["skipped_batches"] = \
                            stats["retrieval"].get("skipped_batches", 0) + 1
                    else:
                        try:
                            from coderaven.repo.retrieval import SourceRetriever

                            if self._retriever is None:
                                # CR-133: first construction builds the FTS
                                # index over EVERY snapshot file — a
                                # multi-second synchronous scan that stalled
                                # the event loop (SSE, progress, API) and
                                # could not be cancelled. Run it in a thread.
                                _sr_cls = SourceRetriever
                                self._retriever = await asyncio.to_thread(
                                    _sr_cls, self.db, snapshot_id, self.snap)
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
                                token_budget=retrieval_budget,
                                include_graph=_graph_on)
                            stats["retrieval"]["graph"] = _graph_on
                            if focused:
                                batch.preamble = (batch.preamble or "") + "\n" + focused
                                _retrieval_attached = True
                                stats["retrieval"]["sections_delivered"] += focused.count("--- ")
                                stats["retrieval"]["delivered_chars"] += len(focused)
                                # CR-130: re-measure the REAL request size
                                # after attachment. The stale source-only
                                # estimate let retrieval-heavy batches pass
                                # this gate and die deterministically at the
                                # CR-H provider guard (RequestBudgetExceeded),
                                # re-failing on every resume.
                                batch.estimated_tokens = (
                                    estimate_tokens(batch.preamble or "")
                                    + sum(estimate_tokens(fs.content) + 40
                                          for fs in batch.files))
                        except Exception as exc:
                            stats["retrieval"]["error"] = str(exc)[:200]
                if _retrieval_skipped:
                    stats["retrieval"]["last_skip_reason"] = _retrieval_skipped
                # CR-A: enforce the calculated request budget BEFORE the
                # provider is called — actual batch accounting (preamble +
                # delivered source + attached retrieval) vs the prefill
                # budget. Over budget: remove retrieval first (recorded),
                # then split the group into corrected sub-groups pushed back
                # onto the worklist. Ranges are preserved exactly; no source
                # content is discarded and nothing is marked examined.
                _preamble_before_retrieval = getattr(
                    batch, "_preamble_before_retrieval", None)
                # CR-A gate: measure the SOURCE-only request first. Retrieval
                # is a bounded addition (retrieval_budget_tokens was reserved
                # out of the prefill budget); it is trimmed only when the
                # source alone (or source + retrieval) genuinely exceeds the
                # calculated budget — never unconditionally.
                if _preamble_before_retrieval is not None:
                    _source_est = (estimate_tokens(_preamble_before_retrieval or "")
                                   + sum(estimate_tokens(fs.content) + 40
                                         for fs in batch.files))
                else:
                    _source_est = batch.estimated_tokens
                if _source_est > effective_budget:
                    batch.preamble = _preamble_before_retrieval or batch.preamble
                    batch.estimated_tokens = _source_est
                elif _retrieval_attached and (
                        _source_est + retrieval_budget > effective_budget
                        or batch.estimated_tokens > effective_budget):
                    batch.preamble = _preamble_before_retrieval
                    batch.estimated_tokens = _source_est
                    _retrieval_attached = False
                    stats["retrieval"]["budget_trimmed_batches"] = \
                        stats["retrieval"].get("budget_trimmed_batches", 0) + 1
                    self.events.publish(
                        agent.job_id, "warning",
                        f"{agent.role.title}: batch {batch_idx} retrieval "
                        "trimmed by budget enforcement (source + overhead "
                        f"already fill {_source_est}/{effective_budget} tokens)",
                        stage="ai_analysis", agent=agent.role.key,
                        data={"batch": batch_idx,
                              "estimated_tokens": _source_est,
                              "prefill_budget_tokens": effective_budget})
                if batch.estimated_tokens > effective_budget:
                    # CR-125: bounded, provably-shrinking segmentation.
                    # Every split must produce pieces that estimate
                    # STRICTLY smaller than the piece they came from
                    # (estimates measured from the actual delivered
                    # content); attempts per item are capped, identical
                    # results defer immediately, global split and queue
                    # caps bound the whole loop, and cancellation is
                    # honoured before any split work.
                    if agent.cancelled or (cancel_token is not None
                                           and cancel_token.cancelled):
                        agent.finish_run("interrupted", "cancelled by user")
                        stats["cancelled"] = True
                        self._bump_progress(agent.job_id, 0.0, force=True)
                        return stats
                    if stats.get("budget_enforced_splits", 0) >= _split_cap:
                        _defer_group(
                            group,
                            f"global segmentation bound reached "
                            f"({_split_cap} splits) — workload cannot fit "
                            f"the {effective_budget}-token request budget")
                        batch_idx -= 1
                        continue
                    if len(queue) >= _queue_cap:
                        _defer_group(
                            group,
                            "work-queue bound reached — requeueing more "
                            "split pieces would grow the queue without "
                            "bound; items stay pending, disclosed, NOT "
                            "examined")
                        batch_idx -= 1
                        continue
                    corrected = max(_budget_mod.MIN_SOURCE_TOKENS, min(
                        source_budget,
                        int(source_budget * effective_budget
                            / max(1, batch.estimated_tokens))))

                    def _shrank(new_pieces: list[dict], src: dict) -> bool:
                        return bool(new_pieces) and all(
                            p["est_tokens"] < src["est_tokens"]
                            for p in new_pieces)

                    pieces: list[dict] = []
                    for it in group:
                        if it.get("split_attempts", 0) >= _max_item_splits:
                            _defer_item(
                                it, "irreducible after "
                                f"{_max_item_splits} segmentation attempts")
                            continue
                        new_pieces = self._symbol_aware_split(
                            snapshot_id, it, corrected)
                        if _shrank(new_pieces, it):
                            it["split_attempts"] = \
                                it.get("split_attempts", 0) + 1
                            pieces.extend(new_pieces)
                            continue
                        # line-level segmentation made no progress —
                        # try character-fragment segmentation (measured
                        # from actual content) before deferring
                        frag_pieces = self._fragment_item(
                            snapshot_id, it, corrected)
                        if _shrank(frag_pieces, it):
                            it["split_attempts"] = \
                                it.get("split_attempts", 0) + 1
                            pieces.extend(frag_pieces)
                            continue
                        _defer_item(
                            it, "irreducible: no smaller piece than "
                            f"{it['est_tokens']} tokens fits the "
                            f"{corrected}-token piece budget")
                    if not pieces:
                        batch_idx -= 1
                        continue
                    sub_groups = self.ctx.group_items(
                        pieces, corrected, max_items=4,
                        split_fn=lambda i, b: [i])
                    _register_segments(sub_groups)
                    same_coverage = (
                        len(sub_groups) == 1
                        and sorted(
                            (i["path"], i["start"], i["end"],
                             i.get("frag_start"), i.get("frag_end"))
                            for i in sub_groups[0])
                        == sorted(
                            (i["path"], i["start"], i["end"],
                             i.get("frag_start"), i.get("frag_end"))
                            for i in group))
                    if same_coverage:
                        # CR-125: splitting reproduced the identical batch —
                        # no progress is possible; defer instead of looping
                        _defer_group(
                            group,
                            "segmentation reproduced the identical batch — "
                            "no progress possible")
                        batch_idx -= 1
                        continue
                    queue.extendleft(reversed(sub_groups))
                    total_groups += len(sub_groups)
                    stats["budget_enforced_splits"] = \
                        stats.get("budget_enforced_splits", 0) + len(sub_groups)
                    # CR-126: aggregated split events — one per 25 splits,
                    # not one per split (Job 66 published 13k events)
                    _splits = stats["budget_enforced_splits"]
                    if _splits == 1 or _splits % 25 == 0:
                        self.events.publish(
                            agent.job_id, "warning",
                            f"{agent.role.title}: batch {batch_idx} exceeded "
                            f"the request budget ({batch.estimated_tokens} > "
                            f"{effective_budget} tokens) — split into "
                            f"{len(sub_groups)} bounded sub-batches "
                            f"(split #{_splits} this run; ranges and "
                            "provenance preserved, nothing discarded)",
                            stage="ai_analysis", agent=agent.role.key,
                            data={"batch": batch_idx,
                                  "estimated_tokens": batch.estimated_tokens,
                                  "prefill_budget_tokens": effective_budget,
                                  "split_into": len(sub_groups),
                                  "splits_so_far": _splits})
                    batch_idx -= 1  # re-counted when sub-batches run
                    continue
                agent._investigation = self._investigation
                _batch_t0 = time.monotonic()
                try:
                    report, meta = await agent.analyze_batch(batch, task_prompt)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    # P0.4: ONE failed batch must not abandon the remaining
                    # queue. The 1.1.5 path let a ProviderError from batch 1/10
                    # escape run_role, so batches 2-10 were never attempted
                    # (job 65: batches=0, failed_batches=0). Provider failures
                    # are recorded per batch, the group stays failed/PENDING,
                    # and the loop continues. A disclosed wall-clock budget
                    # stops a hopeless queue of dead batches without any
                    # silent context shrink.
                    _elapsed = time.monotonic() - _batch_t0
                    provider_fail_elapsed += _elapsed
                    failed_ids = [it["id"] for it in group]
                    _failed_durable = [i for i in failed_ids
                                       if i not in seg_parent]
                    stats["failed_batches"] += 1
                    stats["failed_items"].extend(failed_ids)
                    stats["provider_fail_elapsed"] = round(provider_fail_elapsed, 1)
                    stats.setdefault("provider_failures", []).append({
                        "batch": batch_idx, "elapsed_sec": round(_elapsed, 1),
                        "error": f"{type(exc).__name__}: {exc}"[:300]})
                    if checkpoint_cb:
                        checkpoint_cb({"failed_items": _failed_durable})
                    self.events.publish(
                        agent.job_id, "error",
                        f"{agent.role.title}: batch {batch_idx}/{total_groups} "
                        f"failed after {int(_elapsed)}s — "
                        f"{type(exc).__name__}: {str(exc)[:220]}"
                        + (f" — remaining {total_groups - batch_idx} batch(es) "
                           "still queued" if batch_idx < total_groups else ""),
                        stage="ai_analysis", agent=agent.role.key,
                        data={"failed_items": failed_ids,
                              "batch": batch_idx, "batches": total_groups,
                              "model": agent.model,
                              "provider": agent.provider_name,
                              "error_kind": type(exc).__name__,
                              "elapsed_sec": round(_elapsed, 1)})
                    if (provider_fail_budget > 0
                            and provider_fail_elapsed >= provider_fail_budget):
                        self.events.publish(
                            agent.job_id, "warning",
                            f"{agent.role.title}: stopping after "
                            f"{int(provider_fail_elapsed)}s of failed inference "
                            f"(failed_inference_budget_sec="
                            f"{int(provider_fail_budget)}) — remaining "
                            f"{total_groups - batch_idx} batch(es) stay PENDING "
                            "in the durable work queue; resume the audit to "
                            "retry them",
                            stage="ai_analysis", agent=agent.role.key,
                            data={"failed_inference_budget_exhausted": True})
                        break
                    continue
                _batch_dt = time.monotonic() - _batch_t0
                # Phase 3: measure generation throughput for adaptive batch
                # sizing (completion tokens observed / batch wall time).
                try:
                    _comp = int((meta or {}).get("extra_tokens") or 0)
                    if _comp > 200 and _batch_dt > 5:
                        _rate = _comp / _batch_dt
                        if not hasattr(self, "_provider_gen_tok_s"):
                            self._provider_gen_tok_s = {}
                        prev = self._provider_gen_tok_s.get(agent.provider_name)
                        # first measurement wins; later successful batches
                        # only update when they ran longer (more stable)
                        if prev is None or _batch_dt > 60:
                            self._provider_gen_tok_s[agent.provider_name] = \
                                round(_rate, 2) if prev is None else \
                                max(1.0, (0.5 * prev + 0.5 * _rate))
                except Exception:
                    pass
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
                # CR-182: the delivered record carries the slice's TRUE file
                # extent — a work item's planned end line is an ESTIMATE that
                # may exceed the actual file length, and completion must be
                # judged against what really exists, not the estimate.
                delivered: dict[str, list[tuple[int, int, bool, int]]] = {}
                for fs in batch.files:
                    delivered.setdefault(fs.path, []).append(
                        (fs.start_line, fs.end_line, fs.fully_included,
                         fs.total_lines))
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
                        # CR-133: full-file scans per request ran
                        # synchronously on the event loop — offload
                        outs = await asyncio.to_thread(
                            self._investigation.execute,
                            [{"operation": "find_callers", "target": fm.file_path},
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
                fully_acked_paths: set[str] = set()
                # CR-191: the agent's own examination claim for delivered
                # paths — distinct from the all-chunks-complete file gate
                # below; item completion uses this + the item-range span.
                claimed_examined_paths: set[str] = set()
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
                        inc for (_s, _e, inc, _t) in delivered[ex.path])
                    # CR-051: persist the ACTUAL delivered chunks this role
                    # acknowledged, so per-role completion is evidence-based
                    self.coverage.record_agent_review(
                        agent.job_id, ex.path, agent.role.key, fully, ex.notes,
                        ranges=[(c[0], c[1], c[2]) for c in delivered[ex.path]])
                    acknowledged_paths.add(ex.path)
                    if bool(ex.fully_examined):
                        claimed_examined_paths.add(ex.path)
                    if fully:
                        stats["files_examined"][ex.path] = "fully_examined"
                        fully_acked_paths.add(ex.path)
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
                # CR-182: completion is bound to the item's REQUIRED source
                # range, not to a path-level acknowledgement. The 1.1.13 rule
                # credited every item whose file was merely NAMED in the
                # report's examined list — a partially-examined file (no full
                # range acknowledged) still completed the item, the coverage
                # stayed partially_examined, recovery refused because the
                # queue showed 0 remaining (reproduced through the HTTP
                # route). An item is completed ONLY when the batch delivered
                # its full range as complete chunks AND the agent
                # acknowledged the path; a partial acknowledgement leaves the
                # item PENDING (recoverable) with successful findings, token
                # accounting and coverage untouched.
                def _range_covered(it: dict, delivered=delivered) -> bool:
                    # default-arg binding (ruff B023): `delivered` is
                    # rebound every batch; the closure must see THIS
                    # batch's delivery record
                    s = int(it.get("start") or 1)
                    e = int(it.get("end") or it.get("total") or s)
                    chunks = delivered.get(it["path"], [])
                    if not chunks:
                        return False
                    # the obligation is capped by the file's REAL extent
                    # (c[3] — a work item's planned end is an ESTIMATE that
                    # can exceed the actual length: the sample fixture
                    # declares 20 lines for a 16-line file, reproduced).
                    # Coverage sweeps ALL delivered chunks: the builder
                    # always records the exact delivered range (CR-016), so
                    # a sub-range work item is complete when its range is
                    # fully spanned, while a window-capped whole-file
                    # delivery stops short of the real extent and stays
                    # pending (recoverable).
                    real_extent = max(c[3] for c in chunks)
                    if real_extent == 0:
                        return s == 1 and it.get("total") == 0 and (1, 0, True, 0) in chunks
                    e = min(e, real_extent)
                    if e < s:
                        e = s
                    span = s
                    for (cs, ce, _inc, _t) in sorted(chunks,
                                                     key=lambda c: c[0]):
                        if cs <= span < ce + 1:
                            span = ce + 1
                        if span > e:
                            break
                    return span > e

                # CR-182: the acknowledgment itself must establish
                # successful inspection — a path acknowledged as PARTIALLY
                # examined does not complete the item even when its range
                # was fully delivered (the recording-fixture reproduction
                # showed coverage partially_examined while the queue
                # credited completion and recovery refused). Completion
                # requires a full-examination acknowledgement AND full
                # range delivery.
                # CR-191: completion checks SEPARATELY (a) that the agent
                # acknowledged examination of the delivered source and (b)
                # that the delivered chunks span the ITEM's range or
                # fragment (_range_covered). The 1.1.15 rule additionally
                # required every delivered chunk to be fully_included —
                # but segment batches are window-capped BY DESIGN (a
                # fragment must not claim the whole file, CR-016), so a
                # segment item could NEVER complete: it retried, was
                # re-delivered identically, and the 1.1.15 re-splitting
                # retry turned that into the reproduced unbounded queue
                # hang. The item-range rule still refuses window-capped
                # WHOLE-FILE work: _range_covered caps the obligation at
                # the chunks' real extent, so a delivery that stops short
                # of the file leaves the item pending (recoverable). The
                # file-level evidence ledger below still records
                # fully/partially examined per the batch chunks.
                done_ids = [it["id"] for it in group
                            if it["path"] in claimed_examined_paths
                            and _range_covered(it)]
                # CR-182: every item that did not COMPLETE (no
                # acknowledgement, partial acknowledgement, or incomplete
                # range) takes the same bounded-retry path — a partial
                # acknowledgement is unfinished inspection, not a settled
                # credit.
                incomplete = [it for it in group if it["id"] not in done_ids]
                retry_bound = 2
                retried, failed_now = [], []
                for it in incomplete:
                    item_retries = stats.setdefault("item_retries", {})
                    if item_retries.get(it["id"], 0) < retry_bound:
                        item_retries[it["id"]] = item_retries.get(it["id"], 0) + 1
                        retried.append(it)
                    else:
                        failed_now.append(it)
                # CR-138: parent crediting must CASCADE through nested
                # splits — a re-split segment's parent is another segment,
                # and a one-level credit loop left the ORIGINAL item
                # uncredited (invisible to the durable queue → silent loss)
                _credit_queue = list(done_ids)
                while _credit_queue:
                    _did = _credit_queue.pop()
                    _par = seg_parent.get(_did)
                    if _par and _par in segment_children:
                        segment_children[_par].discard(_did)
                        if not segment_children[_par]:
                            del segment_children[_par]
                            if _par not in done_ids:
                                done_ids.append(_par)
                                _credit_queue.append(_par)
                completed_ids.update(done_ids)
                # CR-139: progress counts ORIGINAL work items only —
                # done_ids mixes segment ids with credited parents, and
                # len(done_ids)/len(work_items) double-counted a split item
                # (segments + parent in the same collection, original-count
                # denominator). One split item earns exactly one credit.
                _orig_done = [i for i in done_ids if i not in seg_parent]
                if _orig_done:
                    # CR-126/CR-128: progress == completed inspection share
                    # of the WHOLE AI stage — the per-role share is divided
                    # across roles, so 11 sequential roles can no longer
                    # each push the bar 40% (false 99% after two roles)
                    self._bump_progress(
                        agent.job_id,
                        len(_orig_done) / max(1, len(work_items))
                        * float(progress_share if progress_share is not None
                                else getattr(self.cfg, "ai_progress_share",
                                             0.40)))
                if retried:
                    # CA-Q2: the bounded retry must ACTUALLY re-run —
                    # `pending` was already consumed by group_items before
                    # the loop, so extending it was dead code and the item
                    # was never attempted a second time.
                    # CR-191: the retry regroup must NOT re-split. The
                    # 1.1.15 branch regrouped through the splitter, which
                    # assigns NEW segment ids while the retry counter is
                    # keyed by the ORIGINAL id — re-split segments re-enter
                    # the queue with a fresh retry budget and the batch
                    # loop never terminates (reproduced hang in
                    # test_checkpoint_resume_no_duplicates, faulthandler
                    # stack at run_role). Retry groups keep the SAME work
                    # items and identities; an item whose estimate exceeds
                    # the batch budget is queued ALONE (never re-split) and
                    # stays subject to the submission-budget gate, which
                    # defers rather than re-splits. Acknowledgement
                    # validation separately checks that the acknowledged
                    # source spans the item's range or fragment
                    # (_range_covered); the whole-file coverage credit and
                    # explicit-partial-acknowledgement handling are
                    # unchanged.
                    retry_groups: list[list[dict]] = []
                    retry_current: list[dict] = []
                    retry_used = 0
                    for _rit in sorted(retried, key=lambda x: x["id"]):
                        _rest = int(_rit.get("est_tokens") or 0)
                        if (_rest > source_budget
                                or retry_used + _rest > source_budget
                                or len(retry_current) >= 4):
                            if retry_current:
                                retry_groups.append(retry_current)
                            retry_current, retry_used = [_rit], max(_rest, 0)
                        else:
                            retry_current.append(_rit)
                            retry_used += _rest
                    if retry_current:
                        retry_groups.append(retry_current)
                    queue.extend(retry_groups)
                    total_groups += len(retry_groups)
                    stats["retried_items"] = sorted(
                        set(stats.get("retried_items", [])) | {it["id"] for it in retried})
                if failed_now:
                    stats["failed_items"].extend([it["id"] for it in failed_now])
                    # CR-137: persist retry-exhausted items to the DURABLE
                    # work state. They were recorded only in run stats, so
                    # recovery never re-ran them — silent work loss across
                    # recovery (one item vanished per audit in the exact
                    # Job 66 shape).
                    # CR-191: retry-exhausted SEGMENTS must fail their
                    # PARENT durably. The 1.1.15 filter dropped segment ids
                    # from the checkpoint and nothing re-attributed the
                    # failure, so a parent whose EVERY segment exhausted
                    # retries was neither completed nor failed — incomplete
                    # inspection silently vanished from the durable queue
                    # accounting. When all remaining children of a parent
                    # exhaust, the parent itself is recorded failed.
                    _exhausted = {it["id"] for it in failed_now}
                    _fail_durable = {i for i in _exhausted
                                     if i not in seg_parent}
                    for _fid in _exhausted:
                        _par = seg_parent.get(_fid)
                        if _par:
                            _kids = segment_children.get(_par, set())
                            if _kids and _kids <= _exhausted:
                                _fail_durable.add(_par)
                                stats["failed_items"].append(_par)
                    if checkpoint_cb:
                        checkpoint_cb({"failed_items":
                                       sorted(_fail_durable)})
                    self.events.publish(
                        agent.job_id, "warning",
                        f"{agent.role.title}: {len(failed_now)} work item(s) never "
                        "acknowledged examination after bounded retries — reported "
                        "as UNRESOLVED, not completed; recorded durably for recovery",
                        stage="ai_analysis", agent=agent.role.key,
                        data={"unresolved_items": [it["id"] for it in failed_now]})
                stats["completed_items"] = sorted(completed_ids)
                if checkpoint_cb:
                    # segments are run-local: the durable work queue holds
                    # original ids only (parents credited on full coverage)
                    checkpoint_cb({"completed_items": [
                        i for i in done_ids if i not in seg_parent]})
                # CR-126: the legacy per-batch bump (+0.005 flat) is gone —
                # it advanced the bar without any completed inspection
                # (Job 66 reached 99% with zero inference through this path)
            # CR-135: the verdict counts items that never completed —
            # failed/retried lists are historical disclosure and MUST NOT
            # mislabel a fully-completed run as partial
            unresolved = len(
                (set(stats.get("failed_items", []))
                 | set(stats.get("retried_items", [])))
                - completed_ids)
            if stats["failed_batches"] == 0 and unresolved == 0:
                # CR-140: deferred (unexamined) work prevents an
                # unconditional "completed" — the run is partial with the
                # deferral disclosed
                if deferred_ids_run or deferred_ids:
                    agent.finish_run(
                        "partial",
                        f"{stats.get('budget_deferred_items', 0) or len(deferred_ids_run or deferred_ids)} "
                        "work item(s) deferred (unexamined) — disclosed, "
                        "recoverable under a changed budget")
                else:
                    agent.finish_run("completed")
            elif stats["batches"] > 0:
                # CR-053: unacknowledged/unresolved work makes the run
                # honestly partial — successful JSON parsing alone is not
                # completed required work
                agent.finish_run("partial",
                                 f"{stats['failed_batches']} batch(es) failed; "
                                 "failed items remain in the durable work queue")
            elif stats.get("provider_failures"):
                # P0.4/P0.5: name the real cause — provider failures, not
                # structured-output validation
                last = stats["provider_failures"][-1]["error"]
                agent.finish_run(
                    "failed",
                    f"every batch failed on inference ({len(stats['provider_failures'])} "
                    f"provider failure(s), {int(stats.get('provider_fail_elapsed') or 0)}s "
                    f"cumulative); last error: {last[:400]}")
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
        # CR-126: flush throttled progress so the final bar always reflects
        # every completed inspection, even when writes were suppressed
        self._bump_progress(agent.job_id, 0.0, force=True)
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
        # CR-C root-cause fix: `work_state or {}` silently DISCARDED the
        # engine's durable work-queue dict whenever it was empty — which is
        # ALWAYS the case on a fresh audit ({} is falsy). Roles then ran
        # against a detached dict, and CR-018's checkpoint persistence never
        # carried the per-role work state, so resuming an incomplete audit
        # re-ran everything. Identity-preserving replacement:
        work_state = work_state if work_state is not None else {}

        async def _one(role_key: str) -> None:
            if cancel_token is not None and cancel_token.cancelled:
                return
            paths = (per_role_paths or {}).get(role_key, target_paths)
            state = work_state.setdefault(
                role_key, {"items": [], "completed": [], "failed": [],
                           "deferred": []})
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
                if patch.get("deferred_items"):
                    state["deferred"] = sorted(
                        set(state.get("deferred", []))
                        | set(patch["deferred_items"]))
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
                    job_cfg=job_cfg,
                    deferred_ids=set(state.get("deferred") or []),
                    progress_share=float(getattr(
                        self.cfg, "ai_progress_share", 0.40))
                    / max(1, len(role_keys)))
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

            # IR-076 (1.1.17): a bare asyncio.gather does NOT cancel its
            # siblings when one task raises — the failing role propagated
            # the stage error, the engine wrote the terminal job state,
            # and the SURVIVING role tasks (e.g. test_reviewer) kept
            # issuing provider requests AFTER the job was terminal (the
            # CR-116 disabled-arm test captured a constrained schema
            # request from a role of an already-finished audit). The
            # gather is fail-fast with explicit sibling cancellation:
            # the first exception cancels every remaining role task and
            # awaits their cancellation before propagating.
            tasks = [asyncio.ensure_future(_bounded(rk)) for rk in role_keys]
            try:
                await asyncio.gather(*tasks)
            except BaseException:
                for t in tasks:
                    if not t.done():
                        t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise
        return overall

    def _role_context(self, provider_name: str | None, model: str | None) -> int:
        try:
            provider = self.manager.get(provider_name)
            return int(getattr(provider.cfg, "context_length", 8192))
        except Exception:
            return 8192
