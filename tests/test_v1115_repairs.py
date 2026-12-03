"""1.1.15 corrective-release reproduction tests (CR-185..CR-188 + termination).

Every test reproduces the audited 1.1.14 defect BEFORE the repair; after the
repair each asserts the corrected behavior. These are production-path tests:
real DB rows, real filesystem, real orchestrator loop.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest


# --------------------------------------------------------------- CR-185
class TestVersionConsistency:
    def test_package_version_matches_version_file(self):
        from coderaven import __version__

        vfile = Path(__file__).resolve().parent.parent / "VERSION"
        assert vfile.exists(), "VERSION file missing"
        assert __version__ == vfile.read_text().strip(), (
            f"coderaven.__version__ ({__version__}) does not match "
            f"VERSION ({vfile.read_text().strip()}) — one authoritative "
            "source required (CR-185)")

    def test_dashboard_marks_the_release_version(self):
        vfile = Path(__file__).resolve().parent.parent / "VERSION"
        expect = vfile.read_text().strip()
        html = (Path(__file__).resolve().parent.parent / "web" /
                "index.html").read_text()
        assert f"v{expect}" in html, (
            f"dashboard does not display v{expect} — stale fallback "
            "version (CR-185)")

    def test_health_endpoint_reports_release_version(self):
        from fastapi.testclient import TestClient

        from coderaven import __version__
        from coderaven.main import create_app

        with TestClient(create_app()) as c:
            health = c.get("/api/health").json()
            assert health["version"] == __version__


# --------------------------------------------------------------- CR-187
class TestLegacyExecutionAuthorization:
    def _mk_job(self, ctx, sample_repo, cfg):
        return ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"],
            "mode": "release_qualification", "status": "failed",
            "config_json": json.dumps(cfg), "checkpoint_json": "{}",
            "created_at": time.time()})

    def _run_stage(self, ctx, job_id):
        engine = ctx.engine_factory()
        checkpoint = {"stage_data": {"prepare": {
            "job_cfg": json.loads(ctx.db.query_one(
                "SELECT config_json FROM jobs WHERE id=?",
                (job_id,))["config_json"]),
            "run_tests_hint": True}}}
        asyncio.run(engine._stage_tests(job_id, checkpoint, None))
        return checkpoint["stage_data"]["tests"]

    def test_legacy_run_tests_true_cannot_authorize(self, ctx, sample_repo):
        """A 1.1.13-upgraded job carries run_tests=true that may be an
        artifact of the old `req.run_tests or mode.run_tests` merge —
        consent is NOT establishable → tests must not run."""
        jid = self._mk_job(ctx, sample_repo, {"run_tests": True})
        stage = self._run_stage(ctx, jid)
        assert stage["status"] != "completed", stage
        assert stage.get("legacy_authorization_unestablished") is True

    def test_explicit_authorization_still_runs(self, ctx, sample_repo):
        jid = self._mk_job(ctx, sample_repo,
                           {"run_tests": True, "run_tests_explicit": True,
                            "run_tests_recommended": True})
        stage = self._run_stage(ctx, jid)
        assert stage["status"] in ("completed", "no_tests_collected"), stage

    def test_explicit_refusal_refuses(self, ctx, sample_repo):
        jid = self._mk_job(ctx, sample_repo,
                           {"run_tests": True, "run_tests_explicit": False,
                            "run_tests_recommended": True})
        stage = self._run_stage(ctx, jid)
        assert stage["status"] == "not_authorized", stage


# --------------------------------------------------------------- CR-188
class TestSnapshotPublicationConsistency:
    def test_rename_failure_leaves_no_snapshot_row(self, ctx, tmp_path):
        """A failure between the snapshots INSERT and the directory rename
        must not leave an orphaned (incomplete) snapshot row visible to
        consumers."""
        from coderaven.repo.snapshot import SnapshotService

        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "a.py").write_bytes(b"x = 1\n")
        rid = ctx.db.insert("repositories", {
            "name": f"cr188-{time.time_ns()}", "source_type": "local",
            "local_path": str(tmp_path / "src"),
            "created_at": time.time(), "updated_at": time.time()})
        svc = SnapshotService(ctx.db, str(tmp_path / "repos"),
                              str(tmp_path / "work"), [], 1000, 100,
                              str(tmp_path / "cache"))
        real_rename = Path.rename
        calls = {"n": 0}

        def boom(self, target):
            calls["n"] += 1
            raise OSError("simulated filesystem failure (CR-188)")

        import pathlib
        before = ctx.db.query_one("SELECT COUNT(*) AS n FROM snapshots")["n"]
        pathlib.Path.rename = boom
        try:
            with pytest.raises(OSError):
                svc.create(rid)
        finally:
            pathlib.Path.rename = real_rename
        after = ctx.db.query_one("SELECT COUNT(*) AS n FROM snapshots")["n"]
        assert after == before, \
            f"an orphaned incomplete snapshot row survived (+{after - before})"

    def test_store_files_failure_rolls_back(self, ctx, tmp_path):
        from coderaven.repo.snapshot import SnapshotService

        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "a.py").write_bytes(b"x = 1\n")
        rid = ctx.db.insert("repositories", {
            "name": f"cr188b-{time.time_ns()}", "source_type": "local",
            "local_path": str(tmp_path / "src"),
            "created_at": time.time(), "updated_at": time.time()})
        svc = SnapshotService(ctx.db, str(tmp_path / "repos"),
                              str(tmp_path / "work"), [], 1000, 100,
                              str(tmp_path / "cache"))
        orig = svc._store_files

        def boom(snap_id, manifest):
            raise OSError("simulated index-write failure (CR-188)")

        before = ctx.db.query_one("SELECT COUNT(*) AS n FROM snapshots")["n"]
        svc._store_files = boom
        with pytest.raises(OSError):
            svc.create(rid)
        after = ctx.db.query_one("SELECT COUNT(*) AS n FROM snapshots")["n"]
        assert after == before, "failed publication left a snapshot row"
        svc._store_files = orig


# --------------------------------------------------------------- CR-186
class TestDurableQueueTermination:
    def test_always_malformed_responses_terminate_bounded(self, ctx,
                                                          sample_repo):
        """An agent that NEVER produces a valid report must terminate in
        bounded time (no uncontrolled retry loop / queue hang), leave the
        items durably unresolved, and disclose the failure."""
        import coderaven.agents.orchestrator as orch_mod
        from coderaven.agents.base import BatchReport

        orchestrator = ctx.engine_factory().orchestrator
        items = [{"id": "w20", "path": "app/main.py", "start": 1,
                  "end": 16, "total": 16, "complete": True,
                  "est_tokens": 120}]
        calls = {"n": 0}

        class FakeAgent:
            job_id = None
            role = type("R", (), {"key": "logic_reviewer",
                                  "title": "Logic"})()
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
                # ALWAYS malformed: a report with a path outside the batch
                return BatchReport(findings=[], examined=[{"path": "x/../y",
                                                           "fully_examined": True}],
                                   summary="bad", limitations=[]), {}

        failed_seen = []

        def cb(patch):
            if patch.get("failed_items"):
                failed_seen.extend(patch["failed_items"])

        real_cls = orch_mod.Agent
        orch_mod.Agent = FakeAgent
        agent = FakeAgent()
        agent.job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "running",
            "config_json": "{}", "checkpoint_json": "{}",
            "created_at": time.time()})
        try:
            async def _run():
                return await asyncio.wait_for(
                    orchestrator.run_role(
                        agent, sample_repo["snapshot_id"],
                        sample_repo["repo_id"], items, "mode", "task",
                        checkpoint_cb=cb, completed_ids=set()),
                    timeout=60.0)
            stats = asyncio.run(_run())
        except asyncio.TimeoutError:
            orch_mod.Agent = real_cls
            pytest.fail("run_role did not terminate under permanently "
                        "malformed responses — uncontrolled retry loop")
        finally:
            orch_mod.Agent = real_cls
        assert calls["n"] <= 6, \
            f"unbounded retry attempts: {calls['n']}"
        assert "w20" in failed_seen or stats.get("failed_items"), \
            "malformed-response exhaustion must be disclosed durably"

    def test_cancelled_job_stops_promptly_and_is_recoverable(self, ctx,
                                                             sample_repo):
        import coderaven.agents.orchestrator as orch_mod
        from coderaven.agents.base import BatchReport

        orchestrator = ctx.engine_factory().orchestrator
        items = [{"id": f"w{i}", "path": "app/main.py", "start": 1,
                  "end": 16, "total": 16, "complete": True,
                  "est_tokens": 500} for i in range(12)]
        state = {"batches": 0}

        class FakeAgent:
            job_id = None
            role = type("R", (), {"key": "logic_reviewer",
                                  "title": "Logic"})()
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
                state["batches"] += 1
                if state["batches"] >= 2:
                    self.cancelled = True  # operator interruption
                return BatchReport(
                    findings=[],
                    examined=[{"path": fs.path, "fully_examined": True}
                              for fs in batch.files],
                    summary="ok", limitations=[]), {}

        real_cls = orch_mod.Agent
        orch_mod.Agent = FakeAgent
        agent = FakeAgent()
        agent.job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "running",
            "config_json": "{}", "checkpoint_json": "{}",
            "created_at": time.time()})
        try:
            async def _run2():
                return await asyncio.wait_for(
                    orchestrator.run_role(
                        agent, sample_repo["snapshot_id"],
                        sample_repo["repo_id"], items, "mode", "task",
                        checkpoint_cb=lambda p: None, completed_ids=set()),
                    timeout=60.0)
            stats = asyncio.run(_run2())
        except asyncio.TimeoutError:
            orch_mod.Agent = real_cls
            pytest.fail("cancelled run_role did not stop promptly")
        finally:
            orch_mod.Agent = real_cls
        assert state["batches"] < len(items) or not agent.cancelled, \
            "cancellation must stop the batch loop"
        assert stats is not None

    def test_regrouping_preserves_retry_budget(self, ctx, sample_repo):
        """A retried item that is regrouped (split/re-grouped by the queue)
        must NOT get a fresh retry budget."""
        import coderaven.agents.orchestrator as orch_mod
        from coderaven.agents.base import BatchReport

        orchestrator = ctx.engine_factory().orchestrator
        items = [{"id": "w30", "path": "app/main.py", "start": 1,
                  "end": 16, "total": 16, "complete": True,
                  "est_tokens": 120}]
        calls = {"n": 0}

        class FakeAgent:
            job_id = None
            role = type("R", (), {"key": "logic_reviewer",
                                  "title": "Logic"})()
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
                if calls["n"] <= 2:
                    # acknowledge a path OUTSIDE the batch — never completes
                    return BatchReport(findings=[],
                                       examined=[{"path": "nope.py",
                                                  "fully_examined": True}],
                                       summary="no", limitations=[]), {}
                return BatchReport(
                    findings=[],
                    examined=[{"path": fs.path, "fully_examined": True}
                              for fs in batch.files],
                    summary="ok", limitations=[]), {}

        real_cls = orch_mod.Agent
        orch_mod.Agent = FakeAgent
        agent = FakeAgent()
        agent.job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "running",
            "config_json": "{}", "checkpoint_json": "{}",
            "created_at": time.time()})
        try:
            stats = asyncio.run(orchestrator.run_role(
                agent, sample_repo["snapshot_id"], sample_repo["repo_id"],
                items, "mode", "task", checkpoint_cb=lambda p: None,
                completed_ids=set()))
        finally:
            orch_mod.Agent = real_cls
        # w30: attempts 1 and 2 fail → budget 2 consumed; attempt 3 succeeds
        # — the budget must be EXHAUSTED-THEN-COMPLETED across regroupings
        assert calls["n"] == 3, (
            f"retry budget must survive regrouping (attempts={calls['n']})")
        retries = stats.get("item_retries", {})
        assert retries.get("w30", 0) == 2, retries


# ------------------------------------------- historical database upgrade
class TestHistoricalDatabaseUpgrade:
    def _make_113_db(self, tmp_path):
        """A GENUINE 1.1.13-shaped database: only the tables/rows 1.1.13
        wrote — legacy run_tests:true from the old route merge, no
        run_tests_explicit anywhere."""
        import sqlite3

        from coderaven.db.database import Database

        dbp = tmp_path / "legacy113.db"
        conn = sqlite3.connect(dbp)
        conn.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, repo_id INTEGER, "
                     "snapshot_id INTEGER, mode TEXT, status TEXT, config_json TEXT, "
                     "checkpoint_json TEXT, created_at REAL)")
        conn.execute("INSERT INTO jobs (repo_id, snapshot_id, mode, status, "
                     "config_json, checkpoint_json, created_at) VALUES (1, 1, "
                     "'release_qualification', 'failed', ?, '{}', ?)",
                     (json.dumps({"run_tests": True}), time.time()))
        conn.commit()
        conn.close()
        return dbp

    def test_legacy_db_migrates_and_refuses_ambiguous_authorization(
            self, ctx, sample_repo, tmp_path):
        dbp = self._make_113_db(tmp_path)
        # upgrade: open with the current engine and apply migrations
        from coderaven.db.database import Database

        db = Database(dbp)
        db.migrate()
        ver = db.query_one("SELECT MAX(version) AS v FROM schema_version")["v"]
        assert ver and ver >= 1, "migration did not record schema_version"
        # the upgraded legacy row carries the AMBIGUOUS flag into 1.1.15
        cfg = json.loads(db.query_one(
            "SELECT config_json FROM jobs")["config_json"])
        assert cfg.get("run_tests") is True
        assert "run_tests_explicit" not in cfg
        # the engine must NOT treat it as consent (CR-187)
        engine = ctx.engine_factory()
        # CR-189 (order hygiene): the stage machinery needs a REAL job row
        # (events/queries bind to it) — job id 1 was assumed from earlier
        # tests, which under shuffled order may not exist yet.
        from tests.cr_helpers import mk_job
        _job = mk_job(ctx, sample_repo)
        checkpoint = {"stage_data": {"prepare": {
            "job_cfg": cfg, "run_tests_hint": True}}}
        asyncio.run(engine._stage_tests(_job, checkpoint, None))
        stage = checkpoint["stage_data"]["tests"]
        assert stage["status"] != "completed", stage
        assert stage.get("legacy_authorization_unestablished") is True

    def test_upgraded_db_preserves_explicit_consent(self, ctx, sample_repo, tmp_path):
        dbp = self._make_113_db(tmp_path)
        import sqlite3

        conn = sqlite3.connect(dbp)
        conn.execute("UPDATE jobs SET config_json=?",
                     (json.dumps({"run_tests": True,
                                  "run_tests_explicit": True}),))
        conn.commit()
        conn.close()
        from coderaven.db.database import Database

        db = Database(dbp)
        db.migrate()
        cfg = json.loads(db.query_one(
            "SELECT config_json FROM jobs")["config_json"])
        engine = ctx.engine_factory()
        # CR-189 (order hygiene): the stage machinery needs a REAL job row
        # (events/queries bind to it) — job id 1 was assumed from earlier
        # tests, which under shuffled order may not exist yet.
        from tests.cr_helpers import mk_job
        _job = mk_job(ctx, sample_repo)
        checkpoint = {"stage_data": {"prepare": {
            "job_cfg": cfg, "run_tests_hint": True}}}
        asyncio.run(engine._stage_tests(_job, checkpoint, None))
        stage = checkpoint["stage_data"]["tests"]
        assert stage["status"] in ("completed", "no_tests_collected"), stage
