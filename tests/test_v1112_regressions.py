"""1.1.12 regression tests: CR-156..CR-165, adapted from the independent
reproduction harness (scripts/qualification/independent_checks_1112.py)
into permanent suite coverage. Every test asserts the REPAIRED behavior
through production paths."""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest


# ---------------------------------------------------------- CR-156
class TestGitHubReplayProtection:
    def test_authorized_action_executes_once(self, ctx, monkeypatch):
        from coderaven.config import GitHubConfig
        from coderaven.github.client import GitHubClient, GitHubError
        gh = GitHubClient(ctx.db, GitHubConfig(token_env="CR_REG_TEST_TOKEN"))
        sent: list[tuple] = []

        async def fake_request(method, path, **kw):
            sent.append((method, path))
            return httpx.Response(201, json={}, request=httpx.Request(
                method, "https://fixture.invalid"))

        monkeypatch.setenv("CR_REG_TEST_TOKEN", "reg-test-only")
        monkeypatch.setattr(gh, "_request", fake_request)
        aid = asyncio.run(gh.preview_action(
            None, "pr_summary", "fixture/repo",
            {"pull_number": 1, "body": "regression"}))
        first = asyncio.run(gh.execute_action(aid, True))
        assert first["executed"] is True
        assert len(sent) == 1, "first execution must transmit once"
        with pytest.raises(GitHubError) as exc:
            asyncio.run(gh.execute_action(aid, True))
        assert "not executable" in str(exc.value) or "replay" in str(exc.value).lower()
        assert len(sent) == 1, (
            "replayed action must be refused WITHOUT a second transmission "
            "(CR-156)")

    def test_conditional_transitions_use_rowcount(self, ctx):
        # audit-guard: any code claiming an UPDATE result and comparing it
        # must use execute_rowcount (CR-156 root cause class)
        from pathlib import Path
        offenders = []
        for py in Path("coderaven").rglob("*.py"):
            src = py.read_text(errors="replace")
            for i, line in enumerate(src.splitlines()):
                stripped = line.strip()
                if "= self.db.execute(" in line and "_rowcount" not in line:
                    # look ahead for a comparison against the captured value
                    var = stripped.split("=")[0].strip()
                    tail = "\n".join(src.splitlines()[i + 1:i + 6])
                    if var and f"{var} == 0" in tail:
                        offenders.append(f"{py}:{i + 1}")
        assert not offenders, (
            f"db.execute() result compared to 0 (lastrowid, never a row "
            f"count) — CR-156 class: {offenders}")


# ---------------------------------------------------------- CR-157
class TestPRPaginationCompleteness:
    def test_501_file_pr_is_disclosed_incomplete(self, ctx, monkeypatch):
        from coderaven.config import GitHubConfig
        from coderaven.github.client import GitHubClient
        gh = GitHubClient(ctx.db, GitHubConfig(token_env="CR_REG_TEST_TOKEN"))
        files = [{"filename": f"f{i}.py", "status": "modified"}
                 for i in range(501)]

        async def pr_request(method, path, **kw):
            if "/files?" in path:
                n = int(path.split("page=")[-1])
                value = files[(n - 1) * 100:n * 100]
            elif "/contents/" in path:
                return httpx.Response(200, text="x=1\n")
            else:
                value = {"head": {"sha": "h"}, "base": {"sha": "b"}}
            return httpx.Response(200, json=value)

        monkeypatch.setattr(gh, "_request", pr_request)
        r = asyncio.run(gh.get_pull_request_head_contents("f", "r", 1))
        assert r["changed_total"] == 501
        assert r["incomplete"] is True, (
            "a 501-file PR capped at 500 must be disclosed incomplete (CR-157)")
        assert r["fetched"] == 500 and len(r["omitted"]) == 1
        assert r["omitted"][0] == "f500.py"
        assert r["limitations"], "omission must be disclosed to the operator"

    @pytest.mark.parametrize("count,expected_incomplete", [
        (499, False), (500, False), (501, True), (1200, True)])
    def test_pagination_boundaries(self, ctx, monkeypatch, count,
                                   expected_incomplete):
        from coderaven.config import GitHubConfig
        from coderaven.github.client import GitHubClient
        gh = GitHubClient(ctx.db, GitHubConfig(token_env="CR_REG_TEST_TOKEN"))
        files = [{"filename": f"g{i}.py", "status": "modified"}
                 for i in range(count)]

        async def pr_request(method, path, **kw):
            if "/files?" in path:
                n = int(path.split("page=")[-1])
                value = files[(n - 1) * 100:n * 100]
            elif "/contents/" in path:
                return httpx.Response(200, text="x=1\n")
            else:
                value = {"head": {"sha": "h"}, "base": {"sha": "b"}}
            return httpx.Response(200, json=value)

        monkeypatch.setattr(gh, "_request", pr_request)
        r = asyncio.run(gh.get_pull_request_head_contents("f", "r", 1))
        assert r["incomplete"] is expected_incomplete, (
            f"count={count}: incomplete={r['incomplete']} (CR-157 boundaries)")


# ---------------------------------------------------------- CR-158
class TestSSEGenerationAwareTerminal:
    def test_historical_pause_does_not_close_active_stream(self, ctx):
        from coderaven.api.sse import event_stream
        repo_id = ctx.db.insert("repositories", {
            "name": f"sse-{time.time_ns()}", "source_type": "local",
            "local_path": "/nonexistent-sse", "created_at": time.time(),
            "updated_at": time.time()})
        rid = ctx.db.insert("jobs", {
            "repo_id": repo_id,
            "snapshot_id": None, "mode": "t", "status": "running",
            "config_json": "{}", "checkpoint_json": "{}",
            "created_at": time.time()})
        # historical terminal/pause events followed by resumed work
        ctx.events.publish(rid, "info", "old pause", stage="paused")
        ctx.events.publish(rid, "info", "resumed work", stage="ai_analysis")

        async def scenario():
            stream = event_stream(SimpleNamespace(events=ctx.events, db=ctx.db),
                                  rid, 0)
            frames = []
            for _ in range(3):
                try:
                    frames.append(await asyncio.wait_for(
                        stream.__anext__(), 1.0))
                except (asyncio.TimeoutError, StopAsyncIteration):
                    frames.append("<open>")
                if frames and "stream-close" in str(frames[-1]):
                    break
            await stream.aclose()
            return frames

        frames = asyncio.run(scenario())
        assert not any("stream-close" in str(f) for f in frames[:2]), (
            "a historical pause must not close the stream while the job runs "
            "(CR-158)")

    def test_genuinely_terminal_job_closes_after_replay(self, ctx):
        from coderaven.api.sse import event_stream
        repo_id = ctx.db.insert("repositories", {
            "name": f"sse-done-{time.time_ns()}", "source_type": "local",
            "local_path": "/nonexistent-sse2", "created_at": time.time(),
            "updated_at": time.time()})
        rid = ctx.db.insert("jobs", {
            "repo_id": repo_id,
            "snapshot_id": None, "mode": "t", "status": "completed",
            "config_json": "{}", "checkpoint_json": "{}",
            "created_at": time.time()})
        ctx.events.publish(rid, "info", "done", stage="done")

        async def scenario():
            stream = event_stream(SimpleNamespace(events=ctx.events, db=ctx.db),
                                  rid, 0)
            frames = []
            for _ in range(5):
                try:
                    frames.append(await asyncio.wait_for(
                        stream.__anext__(), 2.0))
                except (asyncio.TimeoutError, StopAsyncIteration):
                    frames.append("<open>")
                if frames and "stream-close" in str(frames[-1]):
                    break
            await stream.aclose()
            return frames

        frames = asyncio.run(scenario())
        assert any("stream-close" in str(f) for f in frames), (
            "a genuinely completed job's stream must close after replay")


# ---------------------------------------------------------- CR-159
class TestCoverageRecoveryRecompute:
    def test_failed_then_successful_review_improves_aggregate(self, ctx,
                                                              sample_repo):
        from coderaven.coverage.tracker import CoverageTracker
        cov = CoverageTracker(ctx.db)
        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"], "mode": "t",
            "status": "running", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})
        cov.initialize(job_id, sample_repo["snapshot_id"], ctx.snapshots)
        cov.record_analysis_failed(job_id, "app/main.py", "ai", "fixture failure")
        row = ctx.db.query_one(
            "SELECT ai_state FROM coverage WHERE job_id = ? AND file_path = ?",
            (job_id, "app/main.py"))
        assert row["ai_state"] == "analysis_failed"
        # 1.1.13: the recovery acknowledgement must cover the file's REAL
        # extent (CR-173) — the old (1, 2) excerpt now correctly stays partial
        _ext = dict(ctx.db.query_one(
            "SELECT total_lines FROM coverage WHERE job_id = ? AND "
            "file_path = 'app/main.py'", (job_id,)))["total_lines"]
        cov.record_agent_review(job_id, "app/main.py", "security_reviewer",
                                True, ranges=[(1, int(_ext), True)])
        row = ctx.db.query_one(
            "SELECT ai_state, notes FROM coverage WHERE job_id = ? AND "
            "file_path = ?", (job_id, "app/main.py"))
        assert row["ai_state"] == "fully_examined", (
            f"recovery must improve the aggregate from authoritative records "
            f"(got {row['ai_state']}) — CR-159")
        assert "fixture failure" in (row["notes"] or ""), (
            "historical failure must remain disclosed in notes (CR-159)")
        ctx.db.execute("DELETE FROM job_events WHERE job_id = ?", (job_id,))
        ctx.db.execute("DELETE FROM coverage WHERE job_id = ?", (job_id,))
        ctx.db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))


# ---------------------------------------------------------- CR-160
class TestSummarizeCompleteness:
    def test_partial_only_file_is_not_complete(self, ctx, sample_repo):
        from coderaven.audit.engine import AuditEngine
        cfg = ctx.config
        engine = AuditEngine(ctx.db, cfg, ctx.events, ctx.snapshots,
                             ctx.manager, ctx.cache, None)
        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"], "mode": "t",
            "status": "running", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})
        checkpoint = {"stage_data": {"coverage_finalize": {
            "total_files": 1, "ai": {"partially_examined": 1}}}}
        asyncio.run(engine._stage_summarize(job_id, checkpoint,
                                            asyncio.Event()))
        summary = checkpoint["stage_data"]["summarize"]
        assert summary["completeness"] == "partial", (
            f"one partially examined file, zero fully examined: "
            f"completeness={summary['completeness']} — CR-160")
        detail = summary["coverage_detail"]
        assert detail["fully_inspected"] == 0
        assert detail["partially_inspected"] == 1
        ctx.db.execute("DELETE FROM job_events WHERE job_id = ?", (job_id,))
        ctx.db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))

    def test_unexamined_file_is_incomplete(self, ctx, sample_repo):
        from coderaven.audit.engine import AuditEngine
        engine = AuditEngine(ctx.db, ctx.config, ctx.events, ctx.snapshots,
                             ctx.manager, ctx.cache, None)
        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"], "mode": "t",
            "status": "running", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})
        checkpoint = {"stage_data": {"coverage_finalize": {
            "total_files": 2, "ai": {"fully_examined": 1,
                                     "not_examined": 1}}}}
        asyncio.run(engine._stage_summarize(job_id, checkpoint,
                                            asyncio.Event()))
        s = checkpoint["stage_data"]["summarize"]
        assert s["completeness"] == "partial", (
            "one fully + one unexamined must be partial, not complete (CR-160)")
        ctx.db.execute("DELETE FROM job_events WHERE job_id = ?", (job_id,))
        ctx.db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))


# ---------------------------------------------------------- CR-161
class TestSnapshotIntegrityGates:
    def test_corrupted_snapshot_refused_at_dispatch(self, ctx, sample_repo):
        from coderaven.audit.engine import AuditEngine
        # 1.1.13: tamper with an INDEPENDENT DISPOSABLE snapshot — the
        # session sample snapshot is shared evidence and must never be
        # written to, even with a restore (a mid-test failure previously
        # leaked the corruption into every later suite)
        from tests.conftest import private_source_copy

        priv_rid, _priv = private_source_copy(ctx, sample_repo)
        priv_sid = ctx.snapshots.create(priv_rid, label="corrupt-me")
        job_id = ctx.db.insert("jobs", {
            "repo_id": priv_rid,
            "snapshot_id": priv_sid, "mode": "quick_review",
            "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})
        # corrupt the materialized snapshot (simulates historical hard-link
        # mutation or tampering) — the disposable snapshot needs no restore
        target = Path(ctx.snapshots.snapshot_dir(priv_sid)) / "app/main.py"
        target.write_text("# corrupted\n")
        engine = AuditEngine(ctx.db, ctx.config, ctx.events, ctx.snapshots,
                             ctx.manager, ctx.cache, None)

        async def scenario():
            from coderaven.core.cancel import CancelToken
            token = CancelToken()
            token.bind_loop(asyncio.get_running_loop())
            await engine.run_job(job_id)

        with pytest.raises(Exception) as exc:
            asyncio.run(scenario())
        assert "integrity" in str(exc.value).lower(), (
            f"corrupted snapshot accepted for auditing: {exc.value} — CR-161")
        row = ctx.db.query_one("SELECT status FROM jobs WHERE id = ?",
                               (job_id,))
        # the dispatch gate refuses BEFORE any examination: no agent work
        # exists and the job never completed (production _run_wrapped marks
        # the raised refusal as a failed job)
        runs = ctx.db.query("SELECT id FROM agent_runs WHERE job_id = ?",
                            (job_id,))
        assert runs == [], "no examination may happen on a corrupted snapshot"
        assert row["status"] != "completed"
        # disposable snapshot — no shared evidence to restore
        ctx.db.execute("DELETE FROM job_events WHERE job_id = ?", (job_id,))
        ctx.db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))


# ---------------------------------------------------------- CR-162
class TestGraphProvenance:
    def test_symbols_extracted_from_pinned_snapshot(self, ctx, tmp_path):
        from coderaven.repo.snapshot import SnapshotService
        src = tmp_path / "gr-src"
        src.mkdir(parents=True)
        (src / "m.py").write_text("def before():\n    return 1\n")
        rid = ctx.db.insert("repositories", {
            "name": "cr162", "source_type": "local", "local_path": str(src),
            "created_at": time.time(), "updated_at": time.time()})
        # create() with a source mutation in the publication window
        service = ctx.snapshots
        original = service._extract_graph

        def edit_then_extract(snap_id, root, manifest):
            (src / "m.py").write_text("def after():\n    return 2\n")
            return original(snap_id, root, manifest)

        with patch.object(service, "_extract_graph", edit_then_extract):
            sid = service.create(rid)
        pinned = service.file_content(sid, "m.py")
        syms = service.symbols_for_file(sid, "m.py")
        assert pinned.startswith("def before():"), (
            "snapshot content should be the pre-edit materialization")
        assert syms and syms[0]["name"] == "before", (
            f"symbols {syms} disagree with the pinned snapshot — CR-162")
        assert service.verify_snapshot_integrity(sid) is None


# ---------------------------------------------------------- CR-163
class TestRetrievalByteAccounting:
    def test_truncated_multibyte_file_not_complete(self, ctx, tmp_path):
        from coderaven.repo.retrieval import SourceRetriever
        src = tmp_path / "r-src"
        src.mkdir(parents=True)
        (src / "m.py").write_text('needle = "' + ("é" * 25000) + '"\n')
        rid = ctx.db.insert("repositories", {
            "name": "cr163", "source_type": "local", "local_path": str(src),
            "created_at": time.time(), "updated_at": time.time()})
        sid = ctx.snapshots.create(rid)
        rt = SourceRetriever(ctx.db, sid, ctx.snapshots)
        chunk = rt._whole_file_chunk("m.py", 1, ["fixture"])
        actual_chars = len(ctx.snapshots.file_content(sid, "m.py"))
        assert chunk is not None
        assert chunk.complete is False, (
            f"50012-byte multibyte file truncated at the byte limit labelled "
            f"complete (returned {len(chunk.content)} of {actual_chars} "
            "chars) — CR-163")
        assert len(chunk.content) < actual_chars


# ---------------------------------------------------------- CR-164
class TestRetrievalBudget:
    def test_emitted_content_matches_budgeted_manifest(self, ctx, tmp_path):
        from coderaven.repo.retrieval import SourceRetriever
        from coderaven.agents.context import ContextBuilder
        src = tmp_path / "b-src"
        src.mkdir(parents=True)
        (src / "m.py").write_text(
            'x = "' + ("é" * 12000) + '"\nneedle = 1\n')
        rid = ctx.db.insert("repositories", {
            "name": "cr164", "source_type": "local", "local_path": str(src),
            "created_at": time.time(), "updated_at": time.time()})
        sid = ctx.snapshots.create(rid)
        cb = ContextBuilder(ctx.snapshots, ctx.config.audit)
        text = cb.focused_evidence(sid, query="needle",
                                   affected={"file_path": "m.py",
                                             "line_start": 1},
                                   token_budget=200)
        # the honest footer must show ACTUALLY emitted ≈ the budget
        import re
        m = re.search(r"retrieval budget (\d+) tokens; (\d+) tokens "
                      r"ACTUALLY emitted", text)
        assert m, "the honesty footer is missing"
        budget, emitted = int(m.group(1)), int(m.group(2))
        assert emitted <= budget * 1.35, (
            f"retrieval emitted {emitted} tokens against a {budget} budget "
            "— CR-164")
        # the manifest ranges must match what was emitted: no section marked
        # "not delivered" appears with content
        assert "budget exhausted — not delivered" in text or \
            len(text) < (budget + 200) * 4, (
            "emitted text exceeds the manifest (CR-164)")


# ---------------------------------------------------------- CR-165
class TestRepositoryDeletion:
    def test_delete_with_audit_history_succeeds(self, ctx, tmp_path):
        from coderaven.api.routes_repos import delete_repository
        from coderaven.api.context import set_context, get_context
        set_context(ctx)
        src = tmp_path / "d-src"
        src.mkdir(parents=True)
        (src / "m.py").write_text("x = 1\n")
        rid = ctx.db.insert("repositories", {
            "name": "cr165", "source_type": "local", "local_path": str(src),
            "created_at": time.time(), "updated_at": time.time()})
        sid = ctx.snapshots.create(rid)
        job_id = ctx.db.insert("jobs", {
            "repo_id": rid, "snapshot_id": sid, "mode": "t",
            "status": "completed", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})
        ctx.events.publish(job_id, "info", "event", stage="start")
        ctx.db.insert("findings", {
            "job_id": job_id, "snapshot_id": sid, "uid": "cr165-f1",
            "title": "t", "severity": "low", "status": "suspected_defect",
            "origin_type": "analyzer", "file_path": "m.py",
            "created_at": time.time(), "updated_at": time.time()})
        result = delete_repository(rid, delete_files=True)
        assert result["deleted"] == rid
        assert result["removed"]["jobs"] == 1
        assert result["removed"]["snapshots"] == 1
        assert result["removed"].get("findings", 0) == 1, (
            "the operator confirmation must disclose removed findings (CR-165)")
        assert ctx.db.query_one(
            "SELECT id FROM repositories WHERE id = ?", (rid,)) is None
        assert ctx.db.query_one(
            "SELECT id FROM jobs WHERE id = ?", (job_id,)) is None
        assert ctx.db.query_one(
            "SELECT id FROM snapshots WHERE id = ?", (sid,)) is None

    def test_delete_refused_while_job_active(self, ctx, tmp_path):
        from fastapi import HTTPException
        from coderaven.api.routes_repos import delete_repository
        from coderaven.api.context import set_context
        set_context(ctx)
        src = tmp_path / "a-src"
        src.mkdir(parents=True)
        (src / "m.py").write_text("x = 1\n")
        rid = ctx.db.insert("repositories", {
            "name": "cr165-active", "source_type": "local",
            "local_path": str(src), "created_at": time.time(),
            "updated_at": time.time()})
        sid = ctx.snapshots.create(rid)
        ctx.db.insert("jobs", {
            "repo_id": rid, "snapshot_id": sid, "mode": "t",
            "status": "running", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})
        with pytest.raises(HTTPException) as exc:
            delete_repository(rid, False)
        assert exc.value.status_code == 409, (
            "deletion must be refused while relevant jobs are active (CR-165)")
        assert ctx.db.query_one(
            "SELECT id FROM repositories WHERE id = ?", (rid,)) is not None
