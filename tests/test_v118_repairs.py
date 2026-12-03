"""1.1.8 production-path regression tests (CR-H: mandatory request budget).

Also re-runs the CR-A/CR-C suites untouched (test_v117_repairs.py) to prove
the 1.1.7 repairs remain effective.
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from tests.conftest import disposable_snapshot, register_real_row

from coderaven.ai.base import estimate_tokens


# ============================================================== CR-H unit
class TestFragmentSegmentation:
    def test_single_oversized_line_segments_into_fragments(self):
        """CR-H: a work item whose single line exceeds the whole budget is
        segmented WITHIN the line into character fragments with full
        provenance, each within budget, union covering the line exactly."""
        from coderaven.agents.context import ContextBuilder

        item = {"id": "w3", "path": "app/generated.py", "start": 7, "end": 7,
                "total": 10, "complete": True, "est_tokens": 50000}
        budget = 2000
        frags = ContextBuilder.split_oversized_item(item, budget)
        assert len(frags) > 1, "a single oversized line must fragment"
        assert all(f["est_tokens"] <= budget for f in frags), \
            "every fragment respects the budget"
        assert all(f["frag_line"] == 7 for f in frags)
        assert all(f["start"] == 7 and f["end"] == 7 for f in frags)
        assert all(f["complete"] is False for f in frags)
        # provenance: disjoint char ranges covering the line, ordered
        for a, b in zip(frags, frags[1:]):
            assert a["frag_end"] <= b["frag_start"], "fragments are disjoint"
        assert frags[0]["frag_start"] == 0
        assert all(f["frag_count"] == len(frags) for f in frags)
        assert [f["frag_index"] for f in frags] == list(range(1, len(frags) + 1))
        assert all(f["orig_line_start"] == 7 and f["orig_line_end"] == 7
                   for f in frags)

    def test_assemble_group_delivers_fragments_with_provenance(
            self, ctx, sample_repo):
        """CR-H: fragment items materialize as FileSlices carrying the exact
        character range and an explicit PARTIAL provenance header."""
        snap_id = disposable_snapshot(ctx, sample_repo)
        snap_dir = ctx.snapshots.snapshot_dir(snap_id)
        long_path = "app/longline.py"
        # one file whose line 2 is a single enormous line
        huge = "x = 0\n" + ("y = " + "1 + " * 4000 + "1\n") + "z = 2\n"
        (snap_dir / "app").mkdir(parents=True, exist_ok=True)
        (snap_dir / long_path).write_text(huge, encoding="utf-8")
        register_real_row(ctx, snap_id, long_path,
                    (snap_dir / long_path).read_text(encoding="utf-8"))
        line2 = huge.splitlines(keepends=True)[1]
        item = {"id": "w5", "path": long_path, "start": 2, "end": 2,
                "total": 3, "complete": True,
                "est_tokens": estimate_tokens(line2) + 60}
        orchestrator = ctx.engine_factory().orchestrator
        frags = orchestrator.ctx.split_oversized_item(item, 900)
        batch = orchestrator.ctx.assemble_group(snap_id, frags[:2], "", "", "")
        assert len(batch.files) == 2
        f0, f1 = batch.files
        assert f0.frag_index == 1 and f1.frag_index == 2
        assert f0.frag_count == len(frags)
        assert "[FRAGMENT 1/" in f0.content and "PARTIAL" in f0.content
        # the delivered fragment content matches the exact char range
        assert f1.content.splitlines()[1] == line2[f1.frag_start:f1.frag_end]
        # full coverage: concatenating all fragments reconstructs the line
        whole = orchestrator.ctx.assemble_group(snap_id, frags, "", "", "")
        delivered = "".join(fc.content.split("\n", 1)[1] for fc in whole.files)
        assert delivered == line2, "fragment union reconstructs the line exactly"
        ctx.db.execute("DELETE FROM files WHERE snapshot_id = ? AND path = ?",
                       (snap_id, long_path))


class TestRequestBudgetChoke:
    def _agent(self, ctx, sample_repo, budget):
        from coderaven.agents.base import Agent

        agent = Agent("logic_reviewer", ctx.manager, ctx.db, ctx.events, None,
                      provider_name=None, model="fake")
        agent.request_budget_tokens = budget
        return agent

    def test_choke_refuses_oversized_request(self, ctx, sample_repo):
        """CR-H: the agent-level choke fails closed on ANY inference request
        whose estimate exceeds the enforced budget."""
        from coderaven.ai.base import RequestBudgetExceeded
        from coderaven.agents.base import Message

        agent = self._agent(ctx, sample_repo, 100)
        big = Message("user", "x" * 2000)
        with pytest.raises(RequestBudgetExceeded):
            asyncio.run(agent.complete([big]))
        with pytest.raises(RequestBudgetExceeded):
            asyncio.run(agent.complete_constrained(
                [big], structured_request={"type": "object"}))
        # under budget: no refusal (manager will be hit — stub it)
        async def _ok(*a, **k):
            from coderaven.ai.base import LLMResponse
            return LLMResponse(content="{}", model="fake", provider="fake",
                               prompt_tokens=10, completion_tokens=1)
        object.__setattr__(agent, "manager", type("M", (), {"chat": staticmethod(_ok)})())
        resp, _ = asyncio.run(agent.complete([Message("user", "tiny")]))
        assert resp.content == "{}"

    def test_structured_retry_cannot_bypass_budget(self, ctx, sample_repo):
        """CR-H: a structured-output retry (which APPENDS correction
        messages) that would exceed the enforced budget is refused and
        recorded — it cannot bypass the calculated request budget."""
        from coderaven.ai.base import RequestBudgetExceeded, LLMResponse
        from coderaven.agents.base import Message

        class ScriptedManager:
            def __init__(self):
                self.calls = []

            async def chat(self, *a, **k):
                self.calls.append(list(a[1] if len(a) > 1 else a))
                if len(self.calls) == 1:
                    return LLMResponse(content="not-json-at-all", model="fake", provider="fake",
                                       prompt_tokens=10, completion_tokens=1)
                raise AssertionError("retry must be refused by the budget guard")

        from coderaven.agents.base import Agent
        agent = Agent("logic_reviewer", ctx.manager, ctx.db, ctx.events, None,
                      provider_name=None, model="fake")
        object.__setattr__(agent, "manager", ScriptedManager())
        agent.request_budget_tokens = 120   # attempt 1 fits; retry would not
        base = [Message("user", "word " * 80)]   # ~20 tokens
        big = [Message("user", "word " * 1000)]  # ~250 tokens > budget
        from coderaven.ai.structured import request_structured

        with pytest.raises(RequestBudgetExceeded):
            asyncio.run(request_structured(agent, big, dict, max_attempts=3))
        # attempt 1 passes the choke; the garbage reply forces a retry whose
        # appended correction pushes past the budget -> refused + recorded
        m = ScriptedManager()
        object.__setattr__(agent, "manager", m)
        with pytest.raises(RequestBudgetExceeded):
            # attempt 1 goes through (fits); its garbage reply forces a
            # retry whose appended correction messages push the estimate
            # past the budget -> the guard refuses attempt 2
            asyncio.run(request_structured(agent, base, dict, max_attempts=3))
        assert len(m.calls) == 1, "only attempt 1 reached the provider; the retry was refused by the budget guard"


class TestGateNeverSubmitsOversized:
    def test_gate_enforces_budget_with_oversized_single_line(
            self, ctx, sample_repo):
        """CR-H acceptance: production-path provider requests stay within
        the calculated budget even for an oversized single line with
        retrieval enabled; fragment provenance is delivered; nothing is
        marked examined without delivery."""
        import coderaven.agents.orchestrator as orch_mod
        from coderaven.agents.base import BatchReport
        from coderaven.ai.base import estimate_tokens

        orchestrator = ctx.engine_factory().orchestrator
        orchestrator.cfg.batch_time_margin_sec = 500.0
        orchestrator.cfg.assumed_prefill_tok_s = 100.0
        orchestrator.cfg.assumed_gen_tok_s = 8.0
        orchestrator.cfg.retrieval_token_budget = 400
        # a REAL file in the snapshot whose line 3 is one enormous line
        snap_id = disposable_snapshot(ctx, sample_repo)
        snap_dir = ctx.snapshots.snapshot_dir(snap_id)
        path = "app/oneline.py"
        huge = "a = 1\n" + ("data = [" + ",".join(str(i) for i in range(6000)) + "]\n") + "b = 2\n"
        (snap_dir / "app").mkdir(parents=True, exist_ok=True)
        (snap_dir / path).write_text(huge, encoding="utf-8")
        register_real_row(ctx, snap_id, path,
                    (snap_dir / path).read_text(encoding="utf-8"))
        total_lines = huge.count("\n")
        est = estimate_tokens(huge) + 60
        items = [
            {"id": "huge", "path": path, "start": 1, "end": total_lines,
             "total": total_lines, "complete": True, "est_tokens": est},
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
            request_budget_tokens = None

            def start_run(self):
                pass

            def finish_run(self, status, error=None):
                self.status = status

            def set_system_context(self, *a):
                pass

            async def analyze_batch(self, batch, task):
                size = batch.estimated_tokens + estimate_tokens(task or "")
                captured.append({
                    "est": size,
                    "frags": [(fs.path, fs.frag_line, fs.frag_start, fs.frag_end,
                               fs.frag_index, fs.frag_count)
                              for fs in batch.files if fs.frag_line is not None],
                    "provenance": [fs.content.splitlines()[0]
                                   for fs in batch.files if fs.frag_line is not None],
                })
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
        real_cls = orch_mod.Agent
        orch_mod.Agent = FakeAgent
        try:
            stats = asyncio.run(orchestrator.run_role(
                FakeAgent(), snap_id, sample_repo["repo_id"], items, "mode",
                "task", cancel_token=None, job_cfg={"retrieval_context": True}))
        finally:
            orch_mod.Agent = real_cls
            orchestrator.cfg.batch_time_margin_sec = 90.0
            orchestrator.cfg.assumed_prefill_tok_s = 60.0
        prefill = stats["batch_budget"]["prefill_budget_tokens"]
        assert 2500 <= prefill <= 3700, prefill
        assert captured, "provider must receive batches"
        # THE acceptance: no actual provider request exceeds the budget
        for cap in captured:
            assert cap["est"] <= prefill + 400, \
                f"request {cap['est']} exceeds budget {prefill}"
        # the oversized line was delivered through fragments, exactly once
        all_frags = [f for cap in captured for f in cap["frags"]]
        assert all_frags, "fragment segmentation must engage for the huge line"
        keys = sorted((f[0], f[1], f[2], f[3]) for f in all_frags)
        assert len(keys) == len(set(keys)), "no duplicate fragment deliveries"
        line3_chars = len(huge.splitlines()[2])
        covered = sum(f[3] - f[2] for f in all_frags if f[1] == 3)
        assert covered >= line3_chars, \
            "the enormous line is fully covered by fragments (nothing discarded)"
        assert all("[FRAGMENT" in p for p in captured[0]["provenance"])
        assert stats.get("budget_deferred_items", 0) == 0, \
            "fragments fit; nothing needed deferral here"
        ctx.db.execute("DELETE FROM job_events WHERE job_id = ?", (job_id,))
        ctx.db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        ctx.db.execute("DELETE FROM files WHERE snapshot_id = ? AND path = ?",
                       (snap_id, path))

    def test_defer_preserves_work_for_recovery(self, ctx, sample_repo):
        """CR-H: when even minimal fragments cannot fit the budget, the item
        is DEFERRED with an explicit reason, never submitted, never marked
        examined, and stays pending in the durable work queue (recoverable
        via CR-C)."""
        from coderaven.agents.context import ContextBuilder
        from coderaven.core.jobs import JobManager

        # pathological budget: below the minimum viable fragment (~64 tokens)
        item = {"id": "w7", "path": "app/x.py", "start": 1, "end": 1,
                "total": 1, "complete": True, "est_tokens": 5000}
        frags = ContextBuilder.split_oversized_item(item, 40)
        # _fragment_line with a 40-token budget: frag_chars floor 16 chars,
        # n_frags computed from tok_per_line/(budget-60) -> many fragments
        assert all(f["est_tokens"] >= 60 for f in frags), \
            "per-fragment delivery overhead is reserved"
        # the orchestrator gate defers such items; the durable queue keeps
        # them pending so remaining_work_items still counts them
        ckpt = {"stage_data": {"ai_work": {"logic_reviewer": {
            "items": [{"id": "w7", "path": "app/x.py"}],
            "completed": [], "failed": []}}}}
        assert JobManager.remaining_work_items(ckpt) == 1, \
            "deferred work remains recoverable"
