"""1.1.9 Core Application Qualification regression tests (CA-Q1..CA-Q8).

Production-path tests for the eight confirmed functional defects found by
the independent source audit. All previous repair modules must keep
passing alongside this one.
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from tests.conftest import disposable_snapshot, register_real_row
from tests.conftest import disposable_snapshot as _disposable_snapshot
from tests.conftest import register_real_row as _register_real_row


# ================================================================ CA-Q1
class TestQualificationStability:
    def test_empty_outcomes_with_mandatory_runner_no_crash(self, ctx, sample_repo):
        """CA-Q1: a detected-but-unrun mandatory runner must produce an
        honest 'no evidence' check — not an UnboundLocalError — and the
        per-run evidence lines must not be duplicated."""
        from coderaven.audit.qualification import ReleaseQualification

        snap_id = _disposable_snapshot(ctx, sample_repo)
        snap_dir = ctx.snapshots.snapshot_dir(snap_id)
        (snap_dir / "pyproject.toml").write_text(
            "[project]\nname = 'demo'\n", encoding="utf-8")
        _register_real_row(ctx, snap_id, "pyproject.toml",
                           (snap_dir / "pyproject.toml").read_text(encoding="utf-8"),
                           language="TOML")
        # repo with a mandatory runner that never ran -> outcomes empty
        rq = ReleaseQualification(ctx.db, ctx.snapshots)
        report = rq.evaluate(
            snap_id, sample_repo["repo_id"], {"runs": []},
            targets=["all"], scope="all", exclusions=[])
        checks = {c.get("id") or c.get("title"): c for c in report.get("checks", [])}
        text = json.dumps(report)
        assert "Mandatory runner evidence" in text or \
            "never produced a run" in text or "no evidence" in text.lower(), \
            "honest no-evidence check present (previously: UnboundLocalError)"
        # no duplicated evidence lines from the removed leaked block
        assert text.count("Mandatory runner evidence") == 1
        ctx.db.execute("DELETE FROM files WHERE snapshot_id = ? AND path = ?",
                       (snap_id, "pyproject.toml")) if ctx.db.query_one(
            "SELECT 1 FROM files WHERE snapshot_id = ? AND path = ?",
            (snap_id, "pyproject.toml")) else None


# ================================================================ CA-Q2
class TestBoundedRetryActuallyRetries:
    def test_unacknowledged_item_reenters_batch_queue(self, ctx, sample_repo):
        """CA-Q2: a batch whose report acknowledges nothing must be retried
        within the same run (analyze_batch called again for the item), and
        the second attempt that DOES acknowledge completes the item."""
        import coderaven.agents.orchestrator as orch_mod
        from coderaven.agents.base import BatchReport

        orchestrator = ctx.engine_factory().orchestrator
        items = [{"id": "w9", "path": "app/main.py", "start": 1, "end": 2,
                  "total": 2, "complete": True, "est_tokens": 120}]
        calls = {"n": 0}

        class FakeAgent:
            job_id = sample_repo["repo_id"]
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
                calls["n"] += 1
                if calls["n"] == 1:
                    # acknowledges NOTHING — CR-053 keeps the item pending
                    return BatchReport(findings=[], examined=[],
                                       summary="no acks", limitations=[]), {}
                return BatchReport(
                    findings=[],
                    examined=[{"path": fs.path, "fully_examined": True}
                              for fs in batch.files],
                    summary="ok", limitations=[]), {}

        completed = []
        real_cls = orch_mod.Agent
        orch_mod.Agent = FakeAgent
        try:
            stats = asyncio.run(orchestrator.run_role(
                FakeAgent(), sample_repo["snapshot_id"], sample_repo["repo_id"],
                items, "mode", "task", checkpoint_cb=lambda p: completed.append(p),
                completed_ids=set()))
        finally:
            orch_mod.Agent = real_cls
        assert calls["n"] == 2, (
            f"the unacknowledged item must be retried in the same run "
            f"(analyze_batch calls: {calls['n']})")
        assert stats.get("retried_items") == ["w9"], "retry disclosed in stats"
        assert any("completed_items" in p and "w9" in p["completed_items"]
                   for p in completed), "second attempt completed the item"


# ================================================================ CA-Q3
class TestFocusedEvidenceHonesty:
    def test_oversized_section_marked_partial(self, ctx, sample_repo):
        """CA-Q3: a section longer than the per-section emission cap is
        explicitly marked PARTIAL and the token line reports what was
        actually emitted; manifest-excluded content is never presented."""
        snap_id = _disposable_snapshot(ctx, sample_repo)
        snap_dir = ctx.snapshots.snapshot_dir(snap_id)
        (snap_dir / "app").mkdir(parents=True, exist_ok=True)
        big = "app/bigmod.py"
        (snap_dir / big).write_text(
            "".join(f"value_{i} = {i}\n" for i in range(600)), encoding="utf-8")
        _register_real_row(ctx, snap_id, big,
                    (snap_dir / big).read_text(encoding="utf-8"))
        orchestrator = ctx.engine_factory().orchestrator
        out = orchestrator.ctx.focused_evidence(
            snap_id, query="bigmod value", affected={"path": big},
            token_budget=6000, include_graph=False)
        assert "ACTUALLY emitted" in out, "honest emitted-token accounting present"
        if big in out:  # section delivered → honesty invariants must hold
            assert "[PARTIAL" in out, \
                "a >4000-char section emitted as an excerpt must be PARTIAL"
            # the last source line must NOT be presented (it was never emitted)
            assert "value_599" not in out.split("=== delivered ranges")[0], \
                "truncated tail content must not appear as if delivered"
        ctx.db.execute("DELETE FROM files WHERE snapshot_id = ? AND path = ?",
                       (snap_id, big))


# ================================================================ CA-Q4
class TestSymbolAwareSplitLive:
    def test_split_snaps_to_symbol_boundaries(self, ctx, sample_repo):
        """CA-Q4: the symbol-aware splitter queries the real symbols table
        (file_path) so oversized items snap to symbol starts instead of
        blindly cutting at proportional line boundaries."""
        from coderaven.agents.context import ContextBuilder

        snap_id = _disposable_snapshot(ctx, sample_repo)
        snap_dir = ctx.snapshots.snapshot_dir(snap_id)
        path = "app/functions.py"
        body = "".join(
            f"def fun_{i}():\n" + "    x = 1\n" * 19 for i in range(6))
        (snap_dir / "app").mkdir(parents=True, exist_ok=True)
        (snap_dir / path).write_text(body, encoding="utf-8")
        _register_real_row(ctx, snap_id, path,
                    (snap_dir / path).read_text(encoding="utf-8"))
        for i in range(6):
            ctx.db.execute(
                "INSERT INTO symbols (snapshot_id, file_path, kind, name, "
                "qualified_name, line_start, line_end, signature) "
                "VALUES (?, ?, 'function', ?, ?, ?, ?, NULL)",
                (snap_id, path, f"fun_{i}", f"fun_{i}", i * 20 + 1, i * 20 + 20))
        item = {"id": "sym1", "path": path, "start": 1, "end": 120,
                "total": 120, "complete": True,
                "est_tokens": 1200}  # honest: 120 lines x ~10 tok
        orchestrator = ctx.engine_factory().orchestrator
        segments = orchestrator._symbol_aware_split(snap_id, item, 110)
        assert len(segments) > 1
        starts = [s["start"] for s in segments]
        assert starts[0] == 1
        assert all((st - 1) % 20 == 0 for st in starts[1:]), \
            f"segments snap to symbol starts (got {starts})"
        assert segments[-1]["end"] == 120, "coverage preserved exactly"
        for a, b in zip(segments, segments[1:]):
            assert a["end"] + 1 == b["start"], "disjoint, no gaps"
        ctx.db.execute("DELETE FROM symbols WHERE snapshot_id = ? AND file_path = ?",
                       (snap_id, path))
        ctx.db.execute("DELETE FROM files WHERE snapshot_id = ? AND path = ?",
                       (snap_id, path))


# ================================================================ CA-Q5
class TestInvestigationHonesty:
    def _iface(self, ctx, sample_repo, snap_id=None):
        from coderaven.repo.investigate import InvestigationInterface

        return InvestigationInterface(ctx.db, ctx.snapshots,
                                      snap_id or sample_repo["snapshot_id"])

    def test_read_range_of_large_file_is_not_complete(self, ctx, sample_repo):
        """CA-Q5: reading a file larger than the result window reports the
        TRUE total line count and complete=False — never a capped read
        presented as a complete inspection."""
        snap_id = _disposable_snapshot(ctx, sample_repo)
        snap_dir = ctx.snapshots.snapshot_dir(snap_id)
        (snap_dir / "app").mkdir(parents=True, exist_ok=True)
        big = "app/huge_impl.py"
        n_lines = 900
        (snap_dir / big).write_text(
            "".join(f"line_{i} = {i}\n" for i in range(n_lines)),
            encoding="utf-8")
        _register_real_row(ctx, snap_id, big,
                    (snap_dir / big).read_text(encoding="utf-8"))
        iface = self._iface(ctx, sample_repo, snap_id)
        outs = iface.execute([
            {"operation": "read_range", "path": big, "target": "read",
             "start_line": 1, "end_line": n_lines}])
        r = outs[0].results[0]
        assert r["total_lines"] == n_lines, "TRUE line count, not the capped one"
        assert r["complete"] is False, \
            "a window-capped read must never claim complete inspection"
        assert "line_899" not in r["content"], "cap-clipped tail not delivered"
        ctx.db.execute("DELETE FROM files WHERE snapshot_id = ? AND path = ?",
                       (snap_id, big))

    def test_search_text_finds_matches_beyond_result_window(self, ctx, sample_repo):
        """CA-Q5: text search scans the FULL file — a needle far beyond the
        old 12KB window is found, not silently missed."""
        snap_id = _disposable_snapshot(ctx, sample_repo)
        snap_dir = ctx.snapshots.snapshot_dir(snap_id)
        (snap_dir / "app").mkdir(parents=True, exist_ok=True)
        big = "app/deep_hits.py"
        pad = "filler = 0\n" * 1200            # ~13KB of filler
        (snap_dir / big).write_text(pad + "needle_marker = 'X'\n",
                                    encoding="utf-8")
        ctx.db.execute(
            "INSERT OR REPLACE INTO files (snapshot_id, path, content_hash, size, "
            "language, excluded, binary, status) VALUES (?, ?, 'h', ?, 'Python', 0, 0, 'active')",
            (snap_id, big, len(pad) + 22))
        iface = self._iface(ctx, sample_repo, snap_id)
        outs = iface.execute([
            {"operation": "search_text", "target": "needle_marker"}])
        paths = [h["path"] for h in outs[0].results]
        assert big in paths, "matches beyond the old window must be found"
        ctx.db.execute("DELETE FROM files WHERE snapshot_id = ? AND path = ?",
                       (snap_id, big))


# ================================================================ CA-Q6
class TestLimitationsReachReports:
    def test_stage_summarize_aggregates_role_limitations(self, ctx, sample_repo):
        """CA-Q6: the orchestrator's disclosed per-role limitations are
        aggregated into the summarize record the report builders read."""
        ctx.engine_factory()  # bind app context
        from coderaven.audit.engine import AuditEngine

        engine = ctx.engine_factory()
        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "running",
            "config_json": "{}", "checkpoint_json": "{}",
            "created_at": time.time()})
        checkpoint = {"stage_data": {"coverage_finalize": {"total_files": 3},
                                     "ai_analysis": {"roles": {
                                         "logic_reviewer": {
                                             "limitations": [
                                                 "2 file(s) never reached a model",
                                                 "retrieval excerpts delivered"]}}}}}
        asyncio.run(engine._stage_summarize(job_id, checkpoint, None))
        summary = checkpoint["stage_data"]["summarize"]
        assert "2 file(s) never reached a model" in summary["limitations"], \
            "disclosed limitations must reach the report source"
        ctx.db.execute("DELETE FROM job_events WHERE job_id = ?", (job_id,))
        ctx.db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))


# ================================================================ CA-Q7
class TestAdaptiveRoutingGate:
    def test_routing_disabled_no_specialist_override(self):
        """CA-Q7: with audit.adaptive_routing disabled, no specialist model
        is injected — the engine's authorization context binds only the job
        model, so routing anyway would fail closed on every request."""
        from coderaven.agents.profiles import overlay_specialist_model

        class Pcfg:
            default_model = "base-m"
            specialist_models = {"logic_reviewer": "specialist-m"}

        class AuditCfg:
            adaptive_routing = False

        class AppCfg:
            audit = AuditCfg()

        class Manager:
            cfg = AppCfg()

        out = overlay_specialist_model(Manager(), "logic_reviewer",
                                       {"provider_name": "fakeprov"})
        assert "model" not in out, "documented-off routing must not reroute"

    def test_routing_enabled_still_routes(self):
        from coderaven.agents.profiles import overlay_specialist_model

        class Provider:
            name = "fakeprov"
            default_model = "base-m"
            specialist_models = {"logic_reviewer": "specialist-m"}

        class AuditCfg:
            adaptive_routing = True

        class AppCfg:
            audit = AuditCfg()
            providers = [Provider()]

        class Manager:
            config = AppCfg()

        out = overlay_specialist_model(Manager(), "logic_reviewer",
                                       {"provider_name": "fakeprov"})
        assert out.get("model") == "specialist-m", \
            "routing stays real when the gate is enabled"


# ================================================================ CA-Q8
class TestTierPagination:
    def test_tier_total_counts_all_matching_rows(self, ctx, sample_repo):
        """CA-Q8: a tier-filtered listing reports the FULL matching total
        (not the page size) and paginates the filtered set correctly."""
        import coderaven.api.context as api_ctx

        api_ctx.set_context(ctx)
        from coderaven.api.routes_findings import list_findings

        base = {"job_id": None, "snapshot_id": sample_repo["snapshot_id"],
                "title": "t", "severity": "high", "confidence": 0.9,
                "category": "logic", "file_path": "app/main.py",
                "line_start": 1, "line_end": 2, "origin_type": "ai",
                "origin_agent": "logic_reviewer", "origin_tool": None,
                "merged_count": 1, "created_at": time.time(),
                "updated_at": time.time()}
        ids = []
        for i, status in enumerate(["verified_defect", "verified_defect",
                                    "verified_defect", "suspected_defect",
                                    "suspected_defect"]):
            f = dict(base, status=status, title=f"f{i}", uid=f"uid-{i}")
            ids.append(ctx.db.insert("findings", f))
        try:
            # limit=1: the OLD code returned total == page size (1).
            # The expected total is computed independently from the DB via
            # present_tier so unrelated findings from other tests in the
            # same session cannot change the expected value.
            from coderaven.audit.presentation import present_tier

            rows = ctx.db.query(
                "SELECT id, uid, title, severity, confidence, status, category, "
                "file_path, line_start, line_end, origin_type, origin_agent, "
                "origin_tool, merged_count, created_at FROM findings "
                "WHERE snapshot_id = ?", (sample_repo["snapshot_id"],))
            expected = sum(1 for r in rows
                           if present_tier(dict(r)).tier == "verified_blocking")
            assert expected >= 3
            page = list_findings(
                snapshot_id=sample_repo["snapshot_id"],
                tier="verified_blocking", limit=1, offset=0)
            assert page["total"] == expected, (
                f"tier total must count ALL matching rows "
                f"(got {page['total']}, expected {expected})")
            assert len(page["findings"]) == 1
            page2 = list_findings(
                snapshot_id=sample_repo["snapshot_id"],
                tier="verified_blocking", limit=2, offset=1)
            assert len(page2["findings"]) == 2 and page2["total"] == expected, \
                "filtered pagination covers the whole tier set"
        finally:
            for fid in ids:
                ctx.db.execute("DELETE FROM findings WHERE id = ?", (fid,))
