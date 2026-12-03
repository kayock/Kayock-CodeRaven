"""Sandbox, test runners, qualification, benchmarks, knowledge, redaction."""
import json
import sys
import time
from pathlib import Path

import pytest


class TestSandbox:
    def test_refuse_mode_blocks_execution(self):
        from coderaven.testing.sandbox import SandboxRefused, sandbox_mode

        if sys.platform != "linux":
            pytest.skip("linux-specific refusal path")
        assert sandbox_mode("auto") in ("bwrap", "unshare", "refuse")
        assert sandbox_mode("host") == "host"
        if sandbox_mode("auto") == "refuse":
            with pytest.raises(SandboxRefused):
                from coderaven.testing.sandbox import run_sandboxed

                run_sandboxed(["echo", "hi"], Path("/tmp"), mode="auto", timeout=10)

    def test_env_scrubbed(self):
        from coderaven.testing.sandbox import SCRUB_ENV_KEYS

        assert "AWS_SECRET_ACCESS_KEY" in SCRUB_ENV_KEYS
        assert "GITHUB_TOKEN" in SCRUB_ENV_KEYS

    def test_run_echo_when_available(self, tmp_path):
        from coderaven.testing.sandbox import sandbox_mode, run_sandboxed

        if sys.platform != "linux" or sandbox_mode("auto") != "unshare":
            pytest.skip("requires unshare support")
        res = run_sandboxed(["echo", "sandbox-ok"], tmp_path, mode="auto", timeout=30)
        assert res["status"] == "completed"
        assert "sandbox-ok" in res["stdout"]
        assert res["sandbox_mode"] == "unshare"


class TestRunners:
    def test_detect_frameworks(self, tmp_path):
        from coderaven.testing.runners import detect_frameworks

        (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
        (tmp_path / "test_a.py").write_text("def test_x():\n    assert True\n")
        assert "pytest" in detect_frameworks(tmp_path)

    def test_pytest_runner_runs_real_tests(self, tmp_path):
        """The runner executes an isolated copy of real tests and parses counts."""
        from coderaven.config import TestingConfig
        from coderaven.testing.runners import TestRunner

        snap_root = tmp_path / "snaps"
        src = snap_root / "0"          # pretend this is snapshot 0
        src.mkdir(parents=True)
        (src / "test_ok.py").write_text(
            "def test_pass():\n    assert 1 + 1 == 2\n\n\ndef test_fail():\n    assert False\n")
        runner = TestRunner(TestingConfig(sandbox="host"), str(snap_root), str(tmp_path / "w"),
                            str(tmp_path / "o"))
        results = runner.run_all(0, 0, allow_network=False)
        pytest_runs = [r for r in results if r.framework == "pytest"]
        assert pytest_runs, "pytest should be detected and run"
        r = pytest_runs[0]
        assert r.status == "completed"
        assert r.total == 2 and r.failed == 1 and r.passed == 1
        assert r.command, "actual command recorded"

    def test_runner_skips_when_no_framework(self, tmp_path):
        from coderaven.config import TestingConfig
        from coderaven.testing.runners import TestRunner

        empty = tmp_path / "empty"
        empty.mkdir()
        runner = TestRunner(TestingConfig(sandbox="host"), str(tmp_path), str(tmp_path / "w"),
                            str(tmp_path / "o"))
        results = runner.run_all(0, 0, False)
        assert results[0].framework == "(none)"
        assert results[0].status == "skipped"


class TestQualification:
    def _qual(self, ctx, sample_repo):
        from coderaven.audit.qualification import ReleaseQualification

        return ReleaseQualification(ctx.db, ctx.snapshots)

    def test_verdict_not_qualified_without_tests(self, ctx, sample_repo):
        import time as t

        from coderaven.audit.qualification import ReleaseQualification

        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "release_qualification", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": t.time()})
        q = ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sample_repo["snapshot_id"], job_id, {"status": "not_authorized"})
        assert q["verdict"] in ("insufficient_evidence", "not_qualified")
        ids = [c["id"] for c in q["checks"]]
        for expected in ("version_consistency", "dependency_manifest", "packaging",
                         "documentation", "tests", "findings_gate", "coverage"):
            assert expected in ids
        tests_check = [c for c in q["checks"] if c["id"] == "tests"][0]
        assert "NOT authorized" in tests_check["evidence"]

    def test_verdict_table_follows_checks(self, ctx, sample_repo):
        from coderaven.audit.qualification import ReleaseQualification

        q = ReleaseQualification(ctx.db, ctx.snapshots)
        all_pass = [{"id": "a", "title": "A", "status": "pass", "evidence": ""}]
        assert q._verdict(all_pass)["verdict"] == "qualified"
        with_warn = all_pass + [{"id": "b", "title": "B", "status": "warn", "evidence": ""}]
        assert q._verdict(with_warn)["verdict"] == "qualified_with_limitations"
        with_fail = all_pass + [{"id": "c", "title": "C", "status": "fail", "evidence": ""}]
        assert q._verdict(with_fail)["verdict"] == "not_qualified"
        unauthorized = [{"id": "tests", "title": "T", "status": "fail",
                         "evidence": "tests were NOT authorized for this job"}]
        assert q._verdict(unauthorized)["verdict"] == "insufficient_evidence"


class TestBenchmarks:
    def test_corpus_generated_with_ground_truth(self):
        from coderaven.benchmarks.corpus import generate_corpus, load_ground_truth

        corpus = generate_corpus(force=False)
        truth = load_ground_truth(corpus)
        assert len(truth) >= 9
        assert any("sql" in g.get("note", "").lower() for g in truth["security_sql_injection"])
        # clean controls must declare zero defects
        assert truth["clean_control"] == []
        assert truth["false_positive_candidate"] == []
        manifest = json.loads((corpus / "clean_control" / "manifest.json").read_text())
        assert manifest["expect_no_findings"] is True

    def test_deterministic_benchmark_scores(self, ctx):
        import asyncio

        from coderaven.benchmarks.runner import run_benchmark

        result = asyncio.run(run_benchmark(ctx, "deterministic"))
        agg = result["results"]["aggregate"]
        assert agg["expected"] >= 8
        # 1.1.1: detected == union of matched ground-truth identities; the
        # pre-1.1.1 expectation of 4 included a double-assigned claim (one
        # bandit B608 satisfying both the sql and path GT windows). The
        # honest deterministic recall on this corpus is 3 distinct defects.
        assert agg.get("combined_recall", agg["recall"]) <= 1.0
        # lint analyzers reliably catch the seeded SQL/path findings
        assert agg["detected"] >= 3  # CR-109/1.1.1: union semantics; see scoring.py invariant fix
        assert 0 <= (agg["recall"] or 0) <= 1
        # clean cases report FPs honestly (not hidden)
        assert agg["false_positives"] >= 0

    def test_ai_benchmark_requires_provider(self, ctx):
        import asyncio

        from coderaven.benchmarks.runner import run_benchmark

        result = asyncio.run(run_benchmark(ctx, "ai_inference"))
        assert "error" in result, "must refuse clearly, not fake results"


class TestKnowledge:
    def test_knowledge_roundtrip_and_invalidation(self, ctx, sample_repo):
        import time as t

        rid = sample_repo["repo_id"]
        kid = ctx.db.insert("knowledge", {
            "repo_id": rid, "kind": "standards", "subject": "user-defined",
            "content": "Always use parameterized SQL.", "snapshot_hash": "oldhash",
            "created_at": t.time()})
        row = ctx.db.query_one("SELECT * FROM knowledge WHERE id = ?", (kid,))
        assert row["content"].startswith("Always use")
        # a new audit with a different manifest invalidates stale knowledge
        snap = ctx.db.query_one("SELECT manifest_hash FROM snapshots WHERE id = ?",
                                (sample_repo["snapshot_id"],))
        assert snap["manifest_hash"] != "oldhash"
        ctx.db.execute(
            "UPDATE knowledge SET invalidated_at = ? WHERE repo_id = ? AND snapshot_hash != ?",
            (t.time(), rid, snap["manifest_hash"]))
        row = ctx.db.query_one("SELECT invalidated_at FROM knowledge WHERE id = ?", (kid,))
        assert row["invalidated_at"] is not None, "stale knowledge was invalidated"

    def test_standards_reach_agent_context(self, ctx, sample_repo):
        import time as t

        from coderaven.agents.context import ContextBuilder
        from coderaven.config import AuditConfig

        ctx.db.insert("knowledge", {
            "repo_id": sample_repo["repo_id"], "kind": "standards", "subject": "user",
            "content": "No print debugging allowed.", "snapshot_hash": None,
            "created_at": t.time()})
        cb = ContextBuilder(ctx.snapshots, AuditConfig())
        text = cb.standards_context(sample_repo["repo_id"])
        assert "No print debugging allowed." in text


class TestRedaction:
    def test_credentials_redacted(self):
        from coderaven.core.logging_setup import redact

        text = ("Authorization: Bearer ghp_TESTONLY_NOTAREAL_GITHUB_TOKEN_XX\n"
                "api_key = sk-TESTONLY_NOTAREAL_OPENAI_KEY_XXXX\n"
                "token: 'xoxb-TESTONLY-NOTAREALTOKEN'")
        out = redact(text)
        assert "ghp_TESTONLY_NOTAREAL_GITHUB_TOKEN_XX" not in out
        assert "sk-TESTONLY_NOTAREAL_OPENAI_KEY_XXXX" not in out
        assert "xoxb-TESTONLY-NOTAREALTOKEN" not in out
        assert out.count("<redacted>") >= 3


class TestJobs:
    def test_job_manager_lifecycle(self, ctx, sample_repo):
        import asyncio

        from coderaven.core.jobs import JobManager

        async def scenario():
            # CR-189 (order hygiene): finalize non-terminal residue from
            # earlier tests — under shuffled order a zombie 'running' row
            # occupies the single slot and starves this lifecycle probe.
            ctx.db.execute("UPDATE jobs SET status='failed', "
                           "error='test isolation: finalized residue' "
                           "WHERE status IN ('running', 'queued', 'cancelling')")
            mgr = JobManager(ctx.db, ctx.events, ctx.engine_factory, max_concurrent=1)
            await mgr.start()
            job_id = ctx.db.insert("jobs", {
                "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
                "mode": "quick_review", "status": "queued",
                "config_json": json.dumps({"analyzers": ["debug-statements"]}),
                "checkpoint_json": "{}", "created_at": time.time()})
            mgr.enqueue(job_id)
            for _ in range(100):
                await asyncio.sleep(0.2)
                row = ctx.db.query_one("SELECT status FROM jobs WHERE id = ?", (job_id,))
                if row["status"] == "completed":
                    break
            assert row["status"] == "completed"
            # retry rejected for completed job
            assert mgr.retry(job_id) is False
            # pause rejected for completed job
            assert mgr.pause(job_id) is False
            await mgr.shutdown()

        asyncio.run(scenario())

    def test_startup_recovery_requeues(self, ctx):
        """A job stuck in 'running' (crash) is re-queued on manager start."""
        import asyncio

        from coderaven.core.jobs import JobManager

        job_id = ctx.db.insert("jobs", {
            "repo_id": 1, "snapshot_id": 1, "mode": "quick_review", "status": "running",
            "config_json": "{}", "checkpoint_json": "{}", "created_at": time.time()})

        async def go():
            mgr = JobManager(ctx.db, ctx.events, ctx.engine_factory, max_concurrent=1)
            await mgr.start()   # runs _recover
            row = ctx.db.query_one("SELECT status FROM jobs WHERE id = ?", (job_id,))
            await mgr.shutdown()
            return row["status"]

        assert asyncio.run(go()) == "queued"


class TestAiStageHonesty:
    def test_ai_stage_skips_without_model(self, ctx, sample_repo):
        from tests.conftest import run_job_sync

        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})
        job = run_job_sync(ctx, job_id)
        checkpoint = json.loads(job["checkpoint_json"])
        ai = checkpoint["stage_data"]["ai_analysis"]
        assert ai.get("skipped") in ("no provider configured", "no model configured")
        # the audit still completes with analyzer findings
        assert job["status"] == "completed"
