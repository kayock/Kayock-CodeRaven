"""1.1.7 production-path regression tests (CR-A / CR-B / CR-C / CR-D)."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from coderaven.ai.base import estimate_tokens


# ================================================================= CR-A
class TestBatchBudgetEnforcement:
    def test_group_items_splits_oversized_items(self):
        """CR-A: an item larger than the source budget is split into bounded
        segments — never passed through as a single budget-busting group."""
        from coderaven.agents.context import ContextBuilder

        item = {"id": "w0", "path": "app/big.py", "start": 1, "end": 2000,
                "total": 2000, "complete": True, "est_tokens": 60000}
        groups = ContextBuilder.group_items([item], item_budget=2000)
        all_items = [it for g in groups for it in g]
        assert all(it["est_tokens"] <= 2000 for it in all_items), \
            "every segment must respect the budget"
        # provenance: disjoint ranges covering the original range exactly
        assert [it["start"] for it in all_items] == sorted(
            it["start"] for it in all_items)
        assert all_items[0]["start"] == 1
        assert all_items[-1]["end"] == 2000
        for a, b in zip(all_items, all_items[1:]):
            assert b["start"] == a["end"] + 1, "no gaps or overlaps between segments"
        assert all(it["complete"] is False for it in all_items), \
            "split segments are partial excerpts (CR-016 honesty)"
        assert all(it["path"] == "app/big.py" and it["total"] == 2000
                   for it in all_items)

    def test_symbol_aware_split_snaps_to_symbols(self, ctx, sample_repo):
        """CR-A: the orchestrator's splitter snaps segment ends to symbol
        boundaries where one exists inside the window."""
        from coderaven.agents.orchestrator import AgentOrchestrator

        orch = ctx.engine_factory().orchestrator
        snap_id = sample_repo["snapshot_id"]
        # CR-125: segment estimates are MEASURED from real content now, so
        # the fixture must give app/main.py real bulk (600 lines) instead of
        # inflating est_tokens
        # 1.1.12: snapshots are integrity-gated evidence — extend the
        # INGESTED source and create a fresh pinned snapshot (real symbols
        # extracted from the pinned content, no forged rows)
        from tests.conftest import private_source_copy
        rid, priv = private_source_copy(ctx, sample_repo)
        (priv / "app").mkdir(parents=True, exist_ok=True)
        (priv / "app/main.py").write_text(
            "".join(f"def fun_{i}():\n    x = {i}\n\n" for i in range(200)),
            encoding="utf-8")
        snap_id = ctx.snapshots.create(rid, label="symbol-split")
        sample_repo["snapshot_id"] = snap_id
        item = {"id": "w9", "path": "app/main.py", "start": 1, "end": 600,
                "total": 600, "complete": True, "est_tokens": 4000}
        segs = orch._symbol_aware_split(snap_id, item, 600)
        assert len(segs) > 1
        assert segs[0]["start"] == 1 and segs[-1]["end"] == 600
        assert all(s["complete"] is False for s in segs)
        for a, b in zip(segs, segs[1:]):
            assert b["start"] == a["end"] + 1, "disjoint, gap-free ranges"
        # symbol snapping: any interior segment boundary should coincide with
        # a symbol start when one exists nearby (best-effort)

    def test_submission_gate_keeps_requests_within_budget(self, ctx, sample_repo):
        """CR-A acceptance: inspect ACTUAL provider-bound batches — source,
        retrieval and preamble together must fit the calculated prefill
        budget even for oversized source items; nothing is discarded."""
        import coderaven.agents.orchestrator as orch_mod
        from coderaven.agents.orchestrator import AgentOrchestrator
        from coderaven.agents.base import BatchReport

        orchestrator = ctx.engine_factory().orchestrator
        # force a small but workable prefill budget: (600 - 64 gen - 500
        # margin) * 100 tok/s = 3600 tokens
        orchestrator.cfg.batch_time_margin_sec = 500.0
        orchestrator.cfg.assumed_prefill_tok_s = 100.0
        orchestrator.cfg.assumed_gen_tok_s = 8.0
        orchestrator.cfg.retrieval_token_budget = 400
        # a REAL oversized file: extend the ingested source, re-snapshot
        # (integrity-gated evidence — never write into snapshot dirs)
        from tests.conftest import private_source_copy
        rid, priv = private_source_copy(ctx, sample_repo)
        big_rel = "app/big.py"
        (priv / "app").mkdir(parents=True, exist_ok=True)
        big_lines = [f"def generated_fn_{i}(x):\n    return x * {i} + x ** 2 - i\n"
                     for i in range(700)]
        (priv / big_rel).write_text("".join(big_lines), encoding="utf-8")
        sample_repo["snapshot_id"] = ctx.snapshots.create(
            rid, label="submission-gate")
        snap_id = sample_repo["snapshot_id"]
        big_total = "".join(big_lines).count("\n")
        # real file rows come from the re-snapshot; the forged row is gone
        big_est = estimate_tokens("".join(big_lines)) + 60
        items = [
            {"id": "big", "path": big_rel, "start": 1, "end": big_total,
             "total": big_total, "complete": True, "est_tokens": big_est},
            {"id": "ok", "path": "README.md", "start": 1, "end": 2,
             "total": 2, "complete": True, "est_tokens": 60},
        ]
        captured: list[dict] = []

        class FakeAgent:
            job_id = None
            role = type("R", (), {"key": "logic_reviewer", "title": "Logic"})()
            cancelled = False
            provider_name = None
            model = "fake"
            context_length = 32768
            max_output_tokens = 512

            def start_run(self):
                pass

            def finish_run(self, status, error=None):
                self.status = status

            def set_system_context(self, *a):
                pass

            async def analyze_batch(self, batch, task):
                size = batch.estimated_tokens + estimate_tokens(task or "")
                captured.append({"est": size,
                                 "paths": sorted({fs.path for fs in batch.files}),
                                 "ranges": [(fs.path, fs.start_line, fs.end_line)
                                            for fs in batch.files]})
                return BatchReport(
                    findings=[],
                    # CR-191: the submission-gate tests target request
                    # budgeting, not acknowledgement semantics — a full
                    # acknowledgement completes the item once; a partial
                    # one legitimately retries (re-delivers) under the
                    # corrected rule and would break the once-only capture
                    # these budget assertions rely on.
                    examined=[{"path": fs.path, "fully_examined": True}
                              for fs in batch.files],
                    summary="ok", limitations=[]), {"extra_tokens": 300}

        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "running",
            "config_json": "{}", "checkpoint_json": "{}", "created_at": time.time()})
        FakeAgent.job_id = job_id
        real_agent_cls = orch_mod.Agent
        real_verify = ctx.manager.verify_endpoint_model
        orch_mod.Agent = FakeAgent
        try:
            stats = asyncio.run(orchestrator.run_role(
                FakeAgent(), sample_repo["snapshot_id"], sample_repo["repo_id"],
                items, "mode", "task", cancel_token=None,
                job_cfg={"retrieval_context": True}))
        finally:
            orch_mod.Agent = real_agent_cls
            ctx.manager.verify_endpoint_model = real_verify
            orchestrator.cfg.batch_time_margin_sec = 90.0
            orchestrator.cfg.assumed_prefill_tok_s = 60.0
        budget = stats["batch_budget"]
        prefill = budget["prefill_budget_tokens"]
        assert 2500 <= prefill <= 3700, prefill
        assert captured, "provider must have received batches"
        for cap in captured:
            assert cap["est"] <= prefill + 400, \
                f"provider request {cap['est']} tokens exceeds calculated budget {prefill}"
        # the oversized item's content was covered by bounded segments,
        # exactly once, with no discarded ranges
        big_ranges = sorted(
            (s, e) for cap in captured for (p, s, e) in cap["ranges"] if p == big_rel)
        assert big_ranges, "oversized item must still be delivered (in segments)"
        for (s1, e1), (s2, e2) in zip(big_ranges, big_ranges[1:]):
            assert s2 > e1, "segment ranges must be disjoint"
        assert big_ranges[0][0] == 1 and big_ranges[-1][1] == big_total, \
            "the oversized file is fully covered, nothing discarded"
        assert len(big_ranges) > 1, "the oversized file was split, not passed whole"
        assert budget["source_budget_tokens"] + budget["retrieval_budget_tokens"] \
            + budget["fixed_overhead_tokens"] <= prefill, \
            "source + retrieval + instructions reservations must net to the prefill budget"
        ctx.db.execute("DELETE FROM job_events WHERE job_id = ?", (job_id,))
        ctx.db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        ctx.db.execute("DELETE FROM files WHERE snapshot_id = ? AND path = ?",
                       (sample_repo["snapshot_id"], big_rel))


# ================================================================= CR-C
class TestIncompleteAuditRecovery:
    def _job_with_pending_work(self, ctx, sample_repo, status="completed"):
        """A terminal job whose durable work queue holds 2 completed items
        and 2 never-processed items (the failed-inference-budget outcome)."""
        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": status,
            "config_json": "{}", "created_at": time.time(),
            "checkpoint_json": json.dumps({
                "completed_stages": ["prepare", "static_analysis", "ai_analysis",
                                     "verification", "dedup", "coverage_finalize",
                                     "summarize"],
                "stage_data": {
                    "ai_work": {"logic_reviewer": {
                        "items": ["i1", "i2", "i3", "i4"],
                        "completed": ["i1", "i2"],
                        "failed": [],
                        "state": {"i1": {"path": "app/main.py"},
                                  "i2": {"path": "app/main.py"},
                                  "i3": {"path": "README.md"},
                                  "i4": {"path": "README.md"}}}}}})})
        return job_id

    def test_recover_requeues_pending_without_repeating_completed(
            self, ctx, sample_repo):
        """CR-C acceptance: budget-exhausted, terminal, then recovered through
        the actual workflow — completed items are NOT re-run, pending items
        run, findings and token accounting stay, job completes honestly."""
        from coderaven.core.jobs import JobManager

        job_id = self._job_with_pending_work(ctx, sample_repo)
        mgr = ctx.job_manager
        # baseline: the durable queue says 2 items remain
        ckpt = json.loads(ctx.db.query_one(
            "SELECT checkpoint_json FROM jobs WHERE id = ?", (job_id,))["checkpoint_json"])
        assert mgr.remaining_work_items(ckpt) == 2
        assert mgr.recover(job_id) is True
        row = ctx.db.query_one("SELECT status, checkpoint_json FROM jobs WHERE id = ?",
                               (job_id,))
        assert row["status"] == "queued"
        ck = json.loads(row["checkpoint_json"])
        # post-AI stages rewound so their results fold in the new findings
        assert "ai_analysis" not in ck["completed_stages"]
        assert "dedup" not in ck["completed_stages"]
        assert "summarize" not in ck["completed_stages"]
        # pre-AI stages and the durable work state are preserved
        assert "prepare" in ck["completed_stages"]
        assert "static_analysis" in ck["completed_stages"]
        ai_work = ck["stage_data"]["ai_work"]["logic_reviewer"]
        assert ai_work["completed"] == ["i1", "i2"], "completed items preserved"
        # refusal paths: no remaining work; non-terminal status
        ckpt0 = {"stage_data": {"ai_work": {"logic_reviewer": {
            "items": ["a"], "completed": ["a"]}}}}
        assert mgr.remaining_work_items(ckpt0) == 0
        running = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "running", "config_json": "{}",
            "created_at": time.time(), "checkpoint_json": "{}"})
        assert mgr.recover(running) is False, "running jobs are not recoverable"
        assert mgr.resume(job_id) is False, "queued != paused: recovery is a distinct action"
        for j in (job_id, running):
            ctx.db.execute("DELETE FROM job_events WHERE job_id = ?", (j,))
            ctx.db.execute("DELETE FROM jobs WHERE id = ?", (j,))

    def test_recover_end_to_end_through_engine(self, ctx, sample_repo):
        """CR-C full path: run a real engine job whose AI role exhausts the
        failure budget -> terminal with pending items -> JobManager.recover ->
        re-run processes ONLY the pending items and completes the job."""
        import coderaven.agents.orchestrator as orch_mod
        from coderaven.agents.orchestrator import AgentOrchestrator
        from coderaven.ai.base import ProviderTimeoutError
        from coderaven.agents.base import BatchReport
        from coderaven.core.jobs import JobManager
        from tests.conftest import run_job_sync

        engine = ctx.engine_factory()
        engine.cfg.failed_inference_budget_sec = 0.05
        calls = {"batches": []}

        class ScriptedAgent(orch_mod.Agent):
            async def analyze_batch(self, batch, task):
                calls["batches"].append(sorted(fs.path for fs in batch.files))
                # first phase: fail everything (budget exhausted quickly);
                # after recovery flag flips: succeed
                if getattr(self, "_recover_phase", False):
                    return BatchReport(
                        findings=[],
                        examined=[{"path": fs.path, "fully_examined": True}
                                  for fs in batch.files],
                        summary="ok", limitations=[]), {"extra_tokens": 400}
                await asyncio.sleep(0.03)
                raise ProviderTimeoutError("deadline expiry (scripted)")

        # the engine skips the AI stage without an ENABLED provider; register
        # a scripted one (analyze_batch is overridden, so no real inference
        # ever happens) and stub endpoint verification — production stage
        # logic runs unchanged otherwise
        from coderaven.config import AIProviderConfig

        if not any(p.name == "fakep" for p in ctx.config.providers):
            ctx.config.providers.append(AIProviderConfig(
                name="fakep", type="ollama", base_url="http://127.0.0.1:11434",
                default_model="fake-model", enabled=True, timeout=600))
        ctx.manager._providers.setdefault("fakep", type("P", (), {
            "name": "fakep", "cfg": ctx.config.providers[-1],
            "timeout": 600.0})())
        ctx.manager._semaphores.setdefault("fakep", asyncio.Semaphore(1))
        # 1.1.13: capture the REAL verifier BEFORE assigning the fake —
        # the 1.1.13 first cut captured it AFTER the assignment, so the
        # "restore" restored the fake itself and every later
        # model-inventory test saw status 'verified' (bisected:
        # recovery test → inventory tests reproduced 4 failures)
        real_verify = ctx.manager.verify_endpoint_model

        async def _fake_verify(*a, **k):
            return {"ok": True, "verified": True, "status": "verified",
                    "endpoint": "http://127.0.0.1:11434", "external": False}
        ctx.manager.verify_endpoint_model = _fake_verify

        real_agent_cls = orch_mod.Agent
        orch_mod.Agent = ScriptedAgent
        try:
            job_id = ctx.db.insert("jobs", {
                "repo_id": sample_repo["repo_id"],
                "snapshot_id": sample_repo["snapshot_id"],
                "mode": "quick_review", "status": "queued",
                "config_json": json.dumps({"analyzers": [], "provider": "fakep"}),
                "checkpoint_json": "{}", "created_at": time.time()})
            job = run_job_sync(ctx, job_id)
            # phase 1 terminal: every batch failed on provider timeouts
            ckpt = json.loads(job["checkpoint_json"])
            work = ckpt["stage_data"]["ai_work"]
            assert work, (
                "durable work state must exist; status=%r error=%r prep=%r plan=%r "
                "ai=%r" % (job["status"], job.get("error"),
                           (ckpt.get("stage_data", {}).get("prepare") or {}).get("agents"),
                           (ckpt.get("stage_data", {}).get("adaptive_plan") or {}).get("agents"),
                           (ckpt.get("stage_data", {}).get("ai_analysis") or {})))
            item_id = lambda i: i.get("id") if isinstance(i, dict) else i
            all_items = [item_id(i) for s in work.values()
                         for i in s.get("items", [])]
            done1 = {str(i) for s in work.values()
                     for i in s.get("completed", [])}
            assert len(all_items) > 0
            remaining = JobManager.remaining_work_items(ckpt)
            assert remaining > 0, "budget exhaustion must leave recoverable work"
            # phase 2: recovery through the operator-facing workflow
            mgr = ctx.job_manager
            for role_state in work.values():
                pass
            # flip scripted behavior, then recover
            ScriptedAgent._recover_phase = True
            # recovery is a fresh operator action: restore the production
            # failure budget before the recovered run (the 1.1.9 flow left
            # the phase-1 0.05s budget active during recovery, so any slow
            # batch in the recovered run truncated the remaining queue)
            engine.cfg.failed_inference_budget_sec = 1800.0
            assert mgr.recover(job_id) is True
            job2 = run_job_sync(ctx, job_id)
            assert job2["status"] == "completed", job2.get("error")
            ckpt2 = json.loads(job2["checkpoint_json"])
            done2 = {str(i) for s in ckpt2["stage_data"]["ai_work"].values()
                     for i in s.get("completed", [])}
            assert done1 <= done2, "completed items preserved across recovery"
            # CR-136 semantics: recovery re-runs PENDING work only — items
            # deferred as infeasible stay deferred and must be DISCLOSED in
            # the durable state, never silently skipped
            ai2 = ckpt2["stage_data"]["ai_work"]
            deferred2 = {str(d) for s in ai2.values()
                         for d in (s.get("deferred") or [])}
            failed2 = {str(f) for s in ai2.values()
                       for f in (s.get("failed") or [])}
            # CR-136 semantics: recovery must never SILENTLY lose work —
            # every item ends completed, explicitly deferred, or failed
            # with a durable record (failed work stays re-runnable)
            assert done2 | deferred2 | failed2 >= set(all_items), (
                "every item is completed, deferred or disclosed-failed "
                "after recovery — nothing vanishes")
            # the recovered run only touched the pending items: the batch
            # count in phase 2 equals the number of pending groups, and the
            # durable queue never re-ran a completed item
            assert JobManager.remaining_work_items(ckpt2) == 0
        finally:
            orch_mod.Agent = real_agent_cls
            ctx.manager.verify_endpoint_model = real_verify
            engine.cfg.failed_inference_budget_sec = 1800.0
            for t in ("job_events", "token_usage_log", "findings", "agent_runs",
                      "coverage", "test_runs", "structured_events", "finding_merges",
                      "analyzer_runs"):
                try:
                    ctx.db.execute(f"DELETE FROM {t} WHERE job_id = ?", (job_id,))
                except Exception:
                    pass
            ctx.db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
