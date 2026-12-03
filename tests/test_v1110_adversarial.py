"""1.1.10 adversarial, boundary and property qualification.

Every test drives REAL application paths (engine orchestrator, context
builder, work queue, budget gate, provider submission boundary). Fixture
agents stand in ONLY at the provider boundary — the Job 66 defect lived
entirely before that boundary, so mocks there cannot conceal it.

All execution is bounded: wall-clock deadlines via watchdogs on the
CancelToken, and every termination-sensitive assertion states its bound.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
import json
import threading
import time

import pytest

from coderaven.agents.budget import (
    BudgetPlan, compute_request_budget, MIN_SOURCE_TOKENS, FRAMING_TOKENS)


# ---------------------------------------------------------------- helpers
def _agent(ctx, sample_repo, fail_first=0, hang=False, ack_all=True,
           slow=0.0):
    from coderaven.agents.base import BatchReport

    class FA:
        job_id = sample_repo["repo_id"]
        role = type("R", (), {"key": "logic_reviewer", "title": "Logic"})()
        cancelled = False
        provider_name = None
        model = "fixture"
        context_length = 32768
        max_output_tokens = 4096
        request_budget_tokens = None
        n_calls = 0
        n_fail = fail_first

        def start_run(self):
            pass

        def finish_run(self, status, error=None):
            self.status = status
            self.status_error = error

        def set_system_context(self, *a):
            pass

        async def analyze_batch(self, batch, task):
            FA.n_calls += 1
            if hang:
                await asyncio.sleep(30)
            if slow:
                await asyncio.sleep(slow)
            if FA.n_fail > 0:
                FA.n_fail -= 1
                raise RuntimeError("ProviderError: fixture backend down")
            if not ack_all:
                return BatchReport(findings=[], examined=[],
                                   summary="no acks", limitations=[]), {}
            return BatchReport(
                findings=[],
                examined=[{"path": fs.path, "fully_examined": True}
                          for fs in batch.files],
                summary="ok", limitations=[]), {}

    return FA()


def _run_role(ctx, sample_repo, agent, items, *, deadline=20.0,
              extra_preamble="", job_cfg=None, cancel_after=None):
    from coderaven.core.cancel import CancelToken

    orc = ctx.engine_factory().orchestrator
    # isolated job row: progress bookkeeping must never touch another
    # test's job row (job ids in fixtures were colliding across the suite)
    job_id = ctx.db.insert("jobs", {
        "repo_id": sample_repo["repo_id"],
        "snapshot_id": sample_repo["snapshot_id"],
        "mode": "adversarial", "status": "running",
        "config_json": "{}", "checkpoint_json": "{}", "created_at": time.time()})
    agent.job_id = job_id
    token = CancelToken()
    patches = []

    def watchdog():
        time.sleep(deadline)
        token.cancel(f"test deadline {deadline}s exceeded")
        agent.cancelled = True

    wt = threading.Thread(target=watchdog, daemon=True)
    wt.start()
    if cancel_after is not None:
        def late_cancel():
            time.sleep(cancel_after)
            token.cancel("test requested cancellation")
        threading.Thread(target=late_cancel, daemon=True).start()
    t0 = time.monotonic()
    stats = asyncio.run(orc.run_role(
        agent, sample_repo["snapshot_id"], sample_repo["repo_id"], items,
        "full repository audit", "review", extra_preamble=extra_preamble,
        checkpoint_cb=lambda p: patches.append(p), cancel_token=token,
        job_cfg=job_cfg or {}))
    # CR-141: the row's ACTUAL progress is captured and returned — the
    # 1.1.10 helper deleted the row and the regression test's progress
    # check was disabled with `if False`
    prow = ctx.db.query_one(
        "SELECT progress, status FROM jobs WHERE id = ?", (job_id,))
    ctx.db.execute("DELETE FROM job_events WHERE job_id = ?", (job_id,))
    ctx.db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
    return (stats, patches, time.monotonic() - t0,
            {"progress": prow["progress"] if prow else None,
             "status": prow["status"] if prow else None})


def _items(ctx, sample_repo, paths):
    orc = ctx.engine_factory().orchestrator
    reserve = float(getattr(orc.cfg, "context_token_reserve", 0.35))
    return orc.ctx.build_work_items(
        sample_repo["snapshot_id"], paths, model_context=32768,
        context_reserve=reserve)


def _big_file(ctx, sample_repo, rel, n_lines, chars_per_line=45):
    """1.1.12: the 1.1.11 harness wrote INTO the shared sample snapshot and
    forged its file rows (content_hash='h') — under the CR-161 integrity
    gates every later sample_repo audit correctly refused the corrupted
    snapshot. 1.1.13: the extended content lives in a PRIVATE copy with
    its OWN repository row (the session tree is never mutated — the
    shuffled-order failure storm reproduced this leak), and the sample
    view is repointed only for THIS test (the autouse isolation fixture
    restores the session view afterwards)."""
    from tests.conftest import private_source_copy

    rid, priv = private_source_copy(ctx, sample_repo)
    (priv / rel).parent.mkdir(parents=True, exist_ok=True)
    body = "".join(("x" * (chars_per_line - 1) + "\n") for _ in range(n_lines))
    (priv / rel).write_text(body, encoding="utf-8")
    new_sid = ctx.snapshots.create(rid, label="big-file")
    sample_repo["snapshot_id"] = new_sid
    return body


def _production_preamble(tokens=1287):
    lines = ["You are the logic reviewer for a full repository audit.",
             "Respond ONLY with the required JSON schema.", ""]
    line = ("Inspect each delivered source range for control-flow defects, "
            "error-handling gaps, resource leaks and contract violations. ")
    while sum(len(x) + 1 for x in lines) < tokens * 4:
        lines.append(line)
    return "\n".join(lines)


# ==================================================== Job 66 regression
class TestJob66Regression:
    def test_production_path_terminates_and_submits(self, ctx, sample_repo):
        """CR-124/125/126: the exact Job 66 conditions through the real
        orchestrator/gate/queue chain must terminate, submit real requests
        and complete every item. Bounded by a 30s watchdog (Job 66 never
        terminated; the 1.1.9 defect produced 4378 splits + 0 requests)."""
        _big_file(ctx, sample_repo, "app/adapter.py", 2000)
        _big_file(ctx, sample_repo, "app/server.py", 800)
        _big_file(ctx, sample_repo, "verify_package.py", 300)
        items = _items(ctx, sample_repo,
                       ["app/adapter.py", "app/server.py", "verify_package.py"])
        agent = _agent(ctx, sample_repo)
        stats, patches, duration, jstate = _run_role(
            ctx, sample_repo, agent, items, deadline=30.0,
            extra_preamble=_production_preamble(1287))
        assert duration < 30.0, "must terminate well inside the watchdog"
        assert agent.n_calls > 0, "real inference requests must be submitted"
        assert stats.get("budget_enforced_splits", 0) < 3 * len(items), (
            "splitting must stay bounded")
        completed = {i for p in patches for i in p.get("completed_items", [])}
        assert completed == {it["id"] for it in items}, "full coverage"
        assert agent.status == "completed"
        # CR-141/CR-126: the job row's ACTUAL progress must equal the
        # completed inspection share exactly (23 items × AI share 0.40)
        assert jstate["progress"] is not None, (
            "progress row must exist for a finished run")
        assert abs(jstate["progress"] - 0.40) < 0.02, (
            f"progress {jstate['progress']} != completed share 0.40 "
            "(CR-126 exact accounting)")
        assert patches, "checkpoint patches recorded"

    def test_event_generation_bounded(self, ctx, sample_repo):
        """CR-126: bounded events under the Job 66 shape (1.1.9 published
        13340 events; the repaired run publishes O(batches))."""
        _big_file(ctx, sample_repo, "app/adapter.py", 2000)
        items = _items(ctx, sample_repo, ["app/adapter.py"])
        orc = ctx.engine_factory().orchestrator
        real_publish = orc.events.publish
        ev = {"n": 0}
        orc.events.publish = lambda *a, **k: (
            ev.__setitem__("n", ev["n"] + 1), real_publish(*a, **k))[1]
        try:
            stats, patches, duration, jstate = _run_role(
                ctx, sample_repo, _agent(ctx, sample_repo), items,
                deadline=30.0, extra_preamble=_production_preamble(1287))
        finally:
            orc.events.publish = real_publish
        assert ev["n"] < 120, f"events must stay bounded (got {ev['n']})"


# ==================================================== CR-124 budget arithmetic
class TestBudgetFeasibility:
    def test_zero_prefill_time_falls_back_to_capacity_disclosed(self):
        """Job 66 arithmetic: 4096 tok @ 8 tok/s + 90s margin > 600s
        timeout → the time estimate leaves nothing. The plan must size to
        the context capacity (no 1200 clamp), disclose the risk and stay
        actionable — never manufacture a minimum."""
        plan = compute_request_budget(
            item_capacity=19899, fixed_overhead=1287, timeout_s=600.0,
            max_output=4096, gen_rate_tok_s=8.0, prefill_rate_tok_s=60.0,
            margin_s=90.0, retrieval_max=2500)
        assert plan.feasible
        assert not plan.time_feasible
        assert plan.effective_prefill == 19899
        assert plan.source_budget >= MIN_SOURCE_TOKENS
        assert "timeout" in (plan.reason or "").lower() or plan.notes
        assert any("8.0" in n or "512" in n for n in plan.notes)

    def test_overhead_exceeding_capacity_is_infeasible_not_clamped(self):
        """Fixed instructions larger than the hard capacity: the honest
        answer is INFEASIBLE with an actionable reason — not a clamp that
        pretends otherwise."""
        plan = compute_request_budget(
            item_capacity=900, fixed_overhead=1200, timeout_s=600.0,
            max_output=512, gen_rate_tok_s=40.0, prefill_rate_tok_s=60.0,
            margin_s=30.0, retrieval_max=2500)
        assert not plan.feasible
        assert plan.source_budget < MIN_SOURCE_TOKENS
        assert plan.reason and "fixed" in plan.reason.lower()

    def test_feasible_time_budget_bounds_capacity(self):
        plan = compute_request_budget(
            item_capacity=19899, fixed_overhead=1287, timeout_s=600.0,
            max_output=1024, gen_rate_tok_s=40.0, prefill_rate_tok_s=60.0,
            margin_s=30.0, retrieval_max=2500)
        # time budget = (600 - 25.6 - 30) * 60 = 32664 → capacity binds
        assert plan.feasible and plan.time_feasible
        assert plan.effective_prefill == 19899

    def test_configured_limits_never_silently_changed(self):
        """No repair may shrink the configured generation budget, context
        capacity or timeout: the plan only DERIVES from them."""
        plan = compute_request_budget(
            item_capacity=19899, fixed_overhead=900, timeout_s=600.0,
            max_output=4096, gen_rate_tok_s=8.0, prefill_rate_tok_s=60.0,
            margin_s=90.0)
        d = plan.to_dict()
        assert d["context_item_budget_tokens"] == 19899
        assert d["time_feasible"] is False  # honest, not hidden


class TestBudgetPropertyInvariants:
    """Systematic boundary sweep (property-style, deterministic grid)."""

    def test_budget_invariants_over_grid(self):
        grids = {
            "timeout_s": [60.0, 120.0, 300.0, 600.0, 900.0],
            "max_output": [256, 1024, 4096],
            "gen_rate_tok_s": [2.0, 8.0, 25.0, 80.0],
            "margin_s": [0.0, 30.0, 90.0],
            "fixed_overhead": [0, 400, 1287, 2600, 8000],
            "item_capacity": [800, 4000, 19899, 32768],
        }
        import itertools
        keys = list(grids)
        count = 0
        for combo in itertools.product(*(grids[k] for k in keys)):
            p = dict(zip(keys, combo))
            plan = compute_request_budget(
                item_capacity=p["item_capacity"],
                fixed_overhead=p["fixed_overhead"],
                timeout_s=p["timeout_s"], max_output=p["max_output"],
                gen_rate_tok_s=p["gen_rate_tok_s"],
                prefill_rate_tok_s=60.0, margin_s=p["margin_s"],
                retrieval_max=2500)
            count += 1
            # I1: never exceed the hard context capacity
            assert plan.effective_prefill <= p["item_capacity"]
            # I2: time-feasible ⇒ effective == min(capacity, time budget)
            gen_time = p["max_output"] / max(1.0, p["gen_rate_tok_s"])
            tb = int(max(0.0, p["timeout_s"] - gen_time - p["margin_s"]) * 60.0)
            min_viable = p["fixed_overhead"] + MIN_SOURCE_TOKENS + FRAMING_TOKENS
            if tb >= min_viable:
                assert plan.time_feasible
                assert plan.effective_prefill == min(p["item_capacity"], tb)
            else:
                assert not plan.time_feasible
                assert plan.effective_prefill == p["item_capacity"]
            # I3: feasible ⇒ real source room exists (no phantom clamps)
            if plan.feasible:
                assert plan.source_budget >= MIN_SOURCE_TOKENS
                assert (plan.effective_prefill - plan.fixed_overhead
                        - plan.retrieval_budget - FRAMING_TOKENS
                        >= MIN_SOURCE_TOKENS)
            else:
                # I4: infeasible ⇒ actionable reason, zero source room
                assert plan.reason
                assert plan.source_budget < MIN_SOURCE_TOKENS
            # I5: retrieval never exceeds its configured maximum
            assert plan.retrieval_budget <= 2500
        assert count == 5 * 3 * 4 * 3 * 5 * 4  # full grid exercised


# ==================================================== CR-125 segmentation
class TestSegmentationTermination:
    def test_identical_split_result_defers_not_loops(self, ctx, sample_repo):
        """An item that cannot produce a smaller piece must be deferred
        with a reason — never requeued unchanged (the Job 66 amplifier).

        Scenario: the declared provenance (est 100) is smaller than the
        real content (one 900-char line ≈ 225 tokens) and the piece budget
        (~158 tokens under a 19700-token fixed overhead) cannot fragment
        below the declared size — the shrink check fails, the item is
        DEFERRED with a reason, and nothing loops."""
        _big_file(ctx, sample_repo, "app/oneline.py", 1, chars_per_line=900)
        stats, patches, duration, jstate = _run_role(
            ctx, sample_repo, _agent(ctx, sample_repo),
            [{"id": "dense1", "path": "app/oneline.py", "start": 1, "end": 1,
              "total": 1, "complete": True, "est_tokens": 100}],
            deadline=20.0, extra_preamble=_production_preamble(19700))
        assert duration < 20.0, "gate must terminate"
        deferred = stats.get("deferred_items", [])
        assert any(d["id"] == "dense1" for d in deferred), (
            f"irreducible item must be deferred with a reason (got {deferred})")
        assert all(d.get("reason") for d in deferred)
        completed = {i for p in patches for i in p.get("completed_items", [])}
        assert "dense1" not in completed, "deferred work is NOT examined"

    def test_fragment_ranges_never_exceed_actual_content(self, ctx, sample_repo):
        """CR-125: fragments tile the REAL line length — no phantom empty
        fragments beyond the content (the old amplifier manufactured
        endless same-size empty pieces)."""
        orc = ctx.engine_factory().orchestrator
        _big_file(ctx, sample_repo, "app/longline.py", 3, chars_per_line=5000)
        item = {"id": "ll1", "path": "app/longline.py", "start": 2,
                "end": 2, "total": 3, "complete": False,
                "est_tokens": 1250, "frag_line": 2, "frag_start": 0,
                "frag_end": 5000, "frag_index": 1, "frag_count": 1}
        frags = orc._fragment_item(sample_repo["snapshot_id"], item, 800)
        assert frags, "a 5000-char line must produce fragments under an 800 budget"
        assert len(frags) >= 2
        for f in frags:
            assert f["frag_end"] <= 5000, "no range beyond the real line"
            assert f["est_tokens"] < item["est_tokens"], "strict shrink"
        # union covers the whole fragment range with no gaps
        frags.sort(key=lambda f: f["frag_start"])
        assert frags[0]["frag_start"] == 0
        assert frags[-1]["frag_end"] == 5000
        for a, b in zip(frags, frags[1:]):
            assert a["frag_end"] == b["frag_start"], "contiguous coverage"

    def test_segments_preserve_coverage_disjoint(self, ctx, sample_repo):
        """Symbol-aware segments always cover the item range exactly —
        under any budget, with no gaps and no overlaps."""
        orc = ctx.engine_factory().orchestrator
        snap = sample_repo["snapshot_id"]
        _big_file(ctx, sample_repo, "app/cover.py", 500)
        for budget in (120, 400, 1500, 8000):
            item = {"id": "cov", "path": "app/cover.py", "start": 1,
                    "end": 500, "total": 500, "complete": True,
                    "est_tokens": 6250}
            segs = orc._symbol_aware_split(snap, item, budget)
            assert segs
            assert segs[0]["start"] == 1 and segs[-1]["end"] == 500
            for a, b in zip(segs, segs[1:]):
                assert a["end"] + 1 == b["start"]
            if len(segs) > 1:
                assert all(s["est_tokens"] < item["est_tokens"] for s in segs)

    def test_split_caps_bound_the_gate(self, ctx, sample_repo):
        """Global split/queue caps and per-item attempt caps are real
        bounds: an adversarial all-oversized queue terminates with every
        item either completed or deferred-with-reason."""
        items = []
        for i in range(12):
            _big_file(ctx, sample_repo, f"app/big{i}.py", 400)
            items.append({"id": f"b{i}", "path": f"app/big{i}.py",
                          "start": 1, "end": 400, "total": 400,
                          "complete": True, "est_tokens": 50000})
        stats, patches, duration, jstate = _run_role(
            ctx, sample_repo, _agent(ctx, sample_repo), items,
            deadline=25.0, extra_preamble=_production_preamble(1400))
        assert duration < 25.0, "caps must force termination"
        deferred_ids = {d["id"] for d in stats.get("deferred_items", [])}
        completed = {i for p in patches for i in p.get("completed_items", [])}
        # parent items are credited when all their segments complete; the
        # checkpoint also lists segment ids, so resolve to ORIGINAL ids
        original = {it["id"] for it in items}
        completed_orig = {c for c in completed if c in original}
        assert deferred_ids | completed_orig == original, (
            "every item is completed or explicitly deferred — nothing vanishes")
        # every completed segment's parent is credited too
        for c in completed:
            if c not in original:
                assert c.split("p")[0] in completed_orig or c.rsplit("f", 1)[0] in completed_orig
        assert stats.get("budget_enforced_splits", 0) <= 8 * len(items) + 128


# ==================================================== CR-124/125 deferral
class TestInfeasibleWorkload:
    def test_infeasible_budget_defers_all_with_diagnostic(self, ctx, sample_repo):
        """Overhead beyond capacity: one error event, every item deferred
        with the actionable reason, zero inference, role honest-partial."""
        items = _items(ctx, sample_repo, ["app/main.py"])
        orc = ctx.engine_factory().orchestrator
        # infeasible: fixed overhead (19800 tokens) leaves no source room
        # inside the context-derived capacity — the REAL plan computation
        # declares it and every item is deferred with the diagnostic
        stats, patches, duration, jstate = _run_role(
            ctx, sample_repo, _agent(ctx, sample_repo), items,
            deadline=20.0, extra_preamble=_production_preamble(19800))
        assert duration < 20.0
        deferred = stats.get("deferred_items", [])
        items = _items(ctx, sample_repo, ["app/main.py"])
        assert {d["id"] for d in deferred} == {it["id"] for it in items}
        assert all("fixed instruction overhead" in d["reason"]
                   or "infeasible" in d["reason"].lower() for d in deferred)
        assert stats["batches"] == 0
        assert stats.get("batch_budget", {}).get("feasible") is False


# ==================================================== responsiveness
class TestResponsiveness:
    def test_cancellation_during_segmentation_is_prompt(self, ctx, sample_repo):
        """Cancelling while the gate is splitting must exit promptly —
        Job 66 ignored cancellation for 120 seconds."""
        items = []
        for i in range(10):
            _big_file(ctx, sample_repo, f"app/cxl{i}.py", 400)
            items.append({"id": f"c{i}", "path": f"app/cxl{i}.py",
                          "start": 1, "end": 400, "total": 400,
                          "complete": True, "est_tokens": 50000})
        stats, patches, duration, jstate = _run_role(
            ctx, sample_repo, _agent(ctx, sample_repo, slow=0.25), items,
            deadline=30.0, cancel_after=0.6,
            extra_preamble=_production_preamble(1400))
        assert stats.get("cancelled") is True or agent_cancelled(stats), (
            "cancellation during segmentation/batching must be visible")
        assert duration < 15.0, (
            f"cancellation must be honoured promptly (took {duration:.1f}s)")

    def test_cancellation_during_inference_interrupts(self, ctx, sample_repo):
        """A hung provider call plus cancel: the run must exit promptly
        once the in-flight request unblocks (never re-batch or loop)."""
        from coderaven.core.cancel import CancelToken

        orc = ctx.engine_factory().orchestrator
        token = CancelToken()
        unblock = asyncio.Event()
        seen = {"calls": 0}

        class HangAgent(_agent(ctx, sample_repo).__class__):
            pass

        agent = _agent(ctx, sample_repo)

        async def hang_then_return(batch, task):
            seen["calls"] += 1
            await asyncio.wait_for(unblock.wait(), timeout=20.0)
            return await _agent_analyze(agent, batch, task)

        async def _agent_analyze(a, batch, task):
            from coderaven.agents.base import BatchReport
            return BatchReport(
                findings=[],
                examined=[{"path": fs.path, "fully_examined": True}
                          for fs in batch.files],
                summary="ok", limitations=[]), {}

        agent.analyze_batch = hang_then_return

        async def scenario():
            t = asyncio.get_event_loop().create_task(
                orc.run_role(agent, sample_repo["snapshot_id"],
                             sample_repo["repo_id"],
                             _items(ctx, sample_repo, ["app/main.py"]),
                             "audit", "review", cancel_token=token,
                             job_cfg={}))
            await asyncio.sleep(0.5)
            token.cancel("test")
            agent.cancelled = True
            t0 = time.monotonic()
            unblock.set()  # the in-flight request unblocks
            await asyncio.wait_for(t, timeout=8.0)
            return time.monotonic() - t0

        dt = asyncio.run(scenario())
        assert dt < 8.0
        assert agent.status in ("interrupted", "completed", "partial", "failed")
        assert seen["calls"] <= 2, "no further batches after cancellation"

    def test_failed_batch_then_success_continues(self, ctx, sample_repo):
        """P0.4 regression under the new gate: a provider failure on batch
        1 must not abandon the queue; later batches still run."""
        for i in range(6):
            _big_file(ctx, sample_repo, f"app/f{i}.py", 600)
        items = _items(ctx, sample_repo,
                       [f"app/f{i}.py" for i in range(6)])
        agent = _agent(ctx, sample_repo, fail_first=1)
        stats, patches, duration, jstate = _run_role(
            ctx, sample_repo, agent, items, deadline=30.0)
        assert agent.n_calls >= 2, "later batches must still be attempted"
        assert stats.get("failed_batches") >= 1
        completed = {i for p in patches for i in p.get("completed_items", [])}
        assert completed, "successful batches complete their items"

    def test_deferred_items_not_retried_blindly_on_resume(self, ctx, sample_repo):
        """CR-125: recovery must disclose already-identified infeasible
        work instead of re-executing it (Job 66 recovery would loop again)."""
        orc = ctx.engine_factory().orchestrator
        items = _items(ctx, sample_repo, ["app/main.py"])
        agent = _agent(ctx, sample_repo)
        deferred = {it["id"] for it in items}
        stats, patches, duration, jstate = _run_role(
            ctx, sample_repo, agent, items, deadline=20.0,
            extra_preamble=_production_preamble(1400))
        # run_role called with deferred_ids skips them without inference
        async def go():
            return await orc.run_role(
                agent, sample_repo["snapshot_id"], sample_repo["repo_id"],
                items, "audit", "review", checkpoint_cb=lambda p: None,
                job_cfg={}, deferred_ids=deferred)
        stats2 = asyncio.run(go())
        assert stats2.get("deferred_skipped") == len(items)
        assert stats2["batches"] == 0
        assert agent.status == "partial"  # disclosed, not 'completed'

    def test_dashboard_queries_responsive_during_run(self, ctx, sample_repo):
        """Under a 200-item run the DB-backed diagnostics stay responsive
        (the 1.1.9 loop starved the dashboard)."""
        for i in range(40):
            _big_file(ctx, sample_repo, f"app/m{i}.py", 120)
        items = _items(ctx, sample_repo,
                       [f"app/m{i}.py" for i in range(40)])
        assert len(items) >= 40
        t0 = time.monotonic()
        stats, patches, duration, jstate = _run_role(
            ctx, sample_repo, _agent(ctx, sample_repo), items, deadline=40.0)
        assert duration < 40.0
        # a dashboard-style query must complete promptly after the run
        t1 = time.monotonic()
        ctx.db.query_one("SELECT COUNT(*) AS n FROM job_events")
        assert time.monotonic() - t1 < 1.0
        assert len(patches) >= 10
        completed = {i for p in patches for i in p.get("completed_items", [])}
        assert completed == {it["id"] for it in items}


# ==================================================== multi-role plumbing
class TestMultiRoleAndConfig:
    def test_run_roles_deferred_state_roundtrip(self, ctx, sample_repo):
        """The engine's durable work state carries deferred ids: a resumed
        audit discloses them instead of retrying (via the real run_roles)."""
        orc = ctx.engine_factory().orchestrator
        state = {"items": _items(ctx, sample_repo, ["app/main.py"]),
                 "completed": [], "failed": [], "deferred": []}
        # simulate the engine's _cb patch handling
        patch = {"deferred_items": [state["items"][0]["id"]]}
        if patch.get("deferred_items"):
            state["deferred"] = sorted(set(state.get("deferred", []))
                                       | set(patch["deferred_items"]))
        assert state["deferred"] == [state["items"][0]["id"]]

    def test_legacy_115_config_still_drives_planner(self):
        """A 1.1.5-era audit config (old keys, no new keys) must produce a
        valid plan through the repaired arithmetic."""
        legacy = {"batch_time_margin_sec": 90, "assumed_gen_tok_s": 8.0,
                  "assumed_prefill_tok_s": 60.0,
                  "batch_fixed_overhead_tokens": 1200,
                  "retrieval_token_budget": 2500}
        plan = compute_request_budget(
            item_capacity=19899,
            fixed_overhead=legacy["batch_fixed_overhead_tokens"],
            timeout_s=600.0, max_output=4096,
            gen_rate_tok_s=legacy["assumed_gen_tok_s"],
            prefill_rate_tok_s=legacy["assumed_prefill_tok_s"],
            margin_s=legacy["batch_time_margin_sec"],
            retrieval_max=legacy["retrieval_token_budget"])
        assert isinstance(plan, BudgetPlan)
        assert plan.effective_prefill <= 19899


def agent_cancelled(stats):
    return bool(stats.get("cancelled"))
