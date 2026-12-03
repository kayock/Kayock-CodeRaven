"""Regression tests for the 1.0.2 repair cycle (CR-025..CR-034 + follow-ups).

Several tests are constructed to FAIL against the 1.0.1 implementation and
pass against 1.0.2 (noted per test where the 1.0.1 behavior differed).
"""
import asyncio
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

import pytest

from coderaven.ai.base import LLMResponse, ProviderError

_LAST_MANAGER = {}


def _cleanup_stubs(added):
    """Session-scoped ctx hygiene: remove stub providers + authorization so
    later tests see the pristine manager."""
    try:
        mgr = _LAST_MANAGER["m"]
    except KeyError:
        return
    for name in list(added):
        mgr._providers.pop(name, None)
        mgr._semaphores.pop(name, None)
    added.clear()

# --------------------------------------------------------------------- CR-026
class TestBwrapCommand:
    def test_network_mode_flags_are_separate_argv_elements(self):
        """1.0.1 DEFECT: four flags combined into ONE argument (bwrap would
        fail); the 1.0.1 test used substring matching and missed it."""
        from coderaven.testing.sandbox import _bwrap_command

        cmd = _bwrap_command("bwrap", Path("/tmp/w"), ["echo"], allow_network=True)
        assert "--unshare-pid" in cmd            # exact list member
        assert "--unshare-ipc" in cmd
        assert "--unshare-uts" in cmd
        assert "--unshare-cgroup" in cmd
        combined = [a for a in cmd if a.count("--unshare") > 1]
        assert not combined, "multiple flags must never share one argv element"

    def test_network_mode_retains_other_isolation(self):
        from coderaven.testing.sandbox import _bwrap_command

        cmd = _bwrap_command("bwrap", Path("/tmp/w"), ["echo"], allow_network=True)
        assert "--unshare-all" not in cmd
        assert "--die-with-parent" in cmd and "--new-session" in cmd
        assert "--tmpfs" in cmd and "/etc" in cmd      # credential dirs hidden
        assert "--clearenv" in cmd

    def test_default_mode_full_unshare(self):
        from coderaven.testing.sandbox import _bwrap_command

        cmd = _bwrap_command("bwrap", Path("/tmp/w"), ["echo"], allow_network=False)
        assert "--unshare-all" in cmd


# --------------------------------------------------------------------- CR-027
@pytest.mark.skipif(sys.platform == "win32", reason="posix process groups")
class TestDescendantCleanup:
    HOST = {"mode": "host"}

    def _run(self, tmp_path, code, **kw):
        from coderaven.testing.sandbox import run_sandboxed

        return run_sandboxed([sys.executable, "-c", code], tmp_path,
                             mode="host", timeout=kw.pop("timeout", 60), **kw)

    def test_parent_exits_before_children(self, tmp_path):
        """1.0.1 DEFECT: pgid looked up AFTER reaping → orphaned grandchild
        escaped cleanup (kept the pipe open, delaying completion)."""
        res = self._run(tmp_path, (
            "import subprocess, sys\n"
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],\n"
            "                 stdout=sys.stdout, stderr=sys.stderr)\n"
            "print('parent done', flush=True)\n"), timeout=45)
        assert res["exit_code"] == 0
        # the orphaned 30s sleeper must have been killed with the group —
        # the whole run completes long before 30s
        assert res["duration"] < 20, f"orphan survived: {res['duration']}s"
        assert res["process_group_killed"] is True

    def test_timeout_kills_group(self, tmp_path):
        res = self._run(tmp_path, "import time; print('x', flush=True); time.sleep(60)",
                        timeout=2)
        assert res["status"] == "interrupted" and res["kill_reason"] == "timeout"
        assert res["process_group_killed"] is True

    def test_cancel_kills_group(self, tmp_path):
        from coderaven.core.cancel import CancelToken
        from coderaven.testing.sandbox import run_sandboxed

        token = CancelToken()
        box = {}

        def run():
            box["res"] = run_sandboxed(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                tmp_path, mode="host", timeout=120, cancel_token=token)

        import threading
        th = threading.Thread(target=run, daemon=True)
        th.start()
        time.sleep(1.2)
        token.cancel("test")
        th.join(timeout=15)
        assert box["res"]["kill_reason"] == "cancelled"

    def test_output_cap_kills_group(self, tmp_path):
        # sustained runaway output (sleep-loop) so the supervisor must act —
        # a command that finishes on its own before the poll window needs no kill
        res = self._run(tmp_path,
                        "import time\n"
                        "for _ in range(200):\n"
                        "    print('y'*8192, flush=True)\n"
                        "    time.sleep(0.01)\n",
                        max_output=50_000, timeout=60)
        assert res["kill_reason"] == "output_cap"
        assert res["process_group_killed"] is True

    def test_normal_completion_metadata(self, tmp_path):
        res = self._run(tmp_path, "print('ok')")
        assert res["exit_code"] == 0 and res["status"] == "completed"
        assert res["capture_incomplete"] is False
        assert res["stdout"].strip() == "ok"

    def test_windows_honesty(self):
        """No tree-kill is claimed on Windows — only immediate-process kill."""
        from coderaven.testing.sandbox import _kill_group

        class FakeProc:
            pid = 4242
            killed = False

            def kill(self):
                self.killed = True

        fake = FakeProc()
        meta = _kill_group(fake, "reason", pgid=4242)
        assert meta["windows_limitation"] == (sys.platform == "win32")
        if sys.platform == "win32":
            assert meta["process_group_killed"] is False


# --------------------------------------------------------------------- CR-028
@pytest.mark.skipif(sys.platform == "win32", reason="posix mechanics")
class TestCaptureDeterminism:
    def test_repeated_short_lived_commands(self, tmp_path):
        """Stress: 20 short-lived runs must all return COMPLETE summaries."""
        from coderaven.testing.sandbox import run_sandboxed

        for i in range(20):
            res = run_sandboxed([sys.executable, "-c", f"print('run-{i}-end')"],
                                tmp_path, mode="host", timeout=30)
            assert res["capture_incomplete"] is False, f"iteration {i}"
            assert res["stdout"].strip() == f"run-{i}-end"

    def test_high_volume_output_complete_and_capped(self, tmp_path):
        from coderaven.testing.sandbox import run_sandboxed

        res = run_sandboxed([sys.executable, "-c",
                             "print('z'*1024, flush=True)\n" * 3000],  # ~3 MB
                            tmp_path, mode="host", timeout=60, max_output=1_000_000)
        assert res["stdout_truncated"] is True
        assert res["capture_incomplete"] is False
        assert len(res["stdout"]) <= 1_100_000
        assert res["stdout"].startswith("zzz")


# --------------------------------------------------------------------- CR-025
class TestEvidenceStandard:
    def _mk(self, ctx, sample_repo, **over):
        import time as t

        row = {
            "uid": "E1", "title": "claim", "severity": "medium", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "line_end": 3, "category": "logic",
            "origin_type": "ai", "origin_agent": "logic_reviewer",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": t.time(), "updated_at": t.time(),
        }
        row.update(over)
        return ctx.db.insert("findings", row)

    def test_prefix_evidence_no_longer_verifies(self, ctx, sample_repo):
        """1.0.1 DEFECT: 80-char first-line prefix of ANY evidence matched the
        whole file. Full evidence must ground in the EXACT cited range."""
        from pydantic import BaseModel

        engine = ctx.engine_factory()
        # realistic-but-irrelevant excerpt: evidence exists in the file but
        # the cited range (line 3) does not contain it
        class V(BaseModel):
            verdict: str = "confirmed"
            confidence: float = 0.95
            reasoning: str = "r"
            evidence: str = "return render_template"   # lives elsewhere in file
            execution_path_possible: bool = True

        fid = self._mk(ctx, sample_repo)
        det = engine.verifier.deterministic_checks(sample_repo["snapshot_id"], {
            "file_path": "app/main.py", "line_start": 3, "line_end": 3,
            "evidence": "return render_template"})
        status = engine.verifier.apply_verdict(
            fid, dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,))),
            det, V())
        assert status == "suspected_defect"

    def test_truncated_prefix_attempt_blocked(self, ctx, sample_repo):
        """A LONG evidence string whose first 80 chars exist in source but
        whose tail is fabricated must NOT verify (1.0.1 prefix check passed)."""
        engine = ctx.engine_factory()
        src = ctx.snapshots.file_content(sample_repo["snapshot_id"], "app/main.py")
        first_line = next(l for l in src.splitlines() if l.strip())[:60]
        det = engine.verifier.deterministic_checks(sample_repo["snapshot_id"], {
            "file_path": "app/main.py", "line_start": 1, "line_end": 1,
            "evidence": first_line + " FABRICATED_NONEXISTENT_TAIL xyzzy"})
        assert det["evidence_in_source"] is False

    def test_reversed_range_rejected(self, ctx, sample_repo):
        engine = ctx.engine_factory()
        det = engine.verifier.deterministic_checks(sample_repo["snapshot_id"], {
            "file_path": "app/main.py", "line_start": 10, "line_end": 4})
        assert det["range_valid"] is False and det["location_valid"] is False

    def test_missing_range_rejected(self, ctx, sample_repo):
        engine = ctx.engine_factory()
        det = engine.verifier.deterministic_checks(sample_repo["snapshot_id"], {
            "file_path": "app/main.py", "line_start": None, "line_end": None})
        assert det["location_valid"] is False

    def test_malformed_range_rejected(self, ctx, sample_repo):
        engine = ctx.engine_factory()
        det = engine.verifier.deterministic_checks(sample_repo["snapshot_id"], {
            "file_path": "app/main.py", "line_start": "abc", "line_end": "x"})
        assert det["location_valid"] is False


# --------------------------------------------------------------------- CR-029
class TestRunnerPolicy:
    def _eval(self, ctx, sample_repo, runs, snapshot_id=None, **kw):
        import time as t

        from coderaven.audit.qualification import ReleaseQualification

        sid = snapshot_id or sample_repo["snapshot_id"]
        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sid,
            "mode": "release_qualification", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": t.time()})
        return ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sid, job_id, {"status": "completed", "runs": runs},
            **kw)

    def test_unavailable_mandatory_runner_not_concealed(self, ctx, sample_repo):
        """1.0.1 DEFECT: an unavailable runner was a non-failure if another
        runner passed. Detected frameworks are mandatory."""
        # 1.1.13: the pyproject.toml probe lives in a PRIVATE snapshot
        # (the session sample snapshot is integrity-gated shared evidence);
        # the evaluation below runs against that private snapshot.
        from tests.conftest import private_source_copy

        priv_rid, priv_path = private_source_copy(ctx, sample_repo)
        (priv_path / "pyproject.toml").write_text(
            '[project]\nname = "sample"\n', encoding="utf-8")
        priv_sid = ctx.snapshots.create(priv_rid, label="inventory")
        try:
            res = self._eval(ctx, sample_repo, [
                {"framework": "pytest", "status": "skipped", "exit_code": None,
                 "outcome": "runner_unavailable", "error": "sandbox refused"},
                {"framework": "jest", "status": "completed", "exit_code": 0,
                 "total": 5, "passed": 5, "failed": 0, "skipped": 0, "outcome": "passed"},
            ], snapshot_id=priv_sid)
            assert res["verdict"] == "not_qualified"
        finally:
            pass  # private snapshot — no shared state to restore

    def test_unknown_outcome_rejected(self, ctx, sample_repo):
        res = self._eval(ctx, sample_repo, [
            {"framework": "pytest", "status": "completed", "exit_code": 0,
             "total": 3, "passed": 3, "failed": 0, "skipped": 0,
             "outcome": "totally_made_up"}])
        tests = [c for c in res["checks"] if c["id"] == "tests"][0]
        assert tests["status"] == "fail"
        assert "artifact" in tests["evidence"] or "invalid" in tests["evidence"]

    def test_inconsistent_counts_rejected(self, ctx, sample_repo):
        res = self._eval(ctx, sample_repo, [
            {"framework": "pytest", "status": "completed", "exit_code": 0,
             "total": 10, "passed": 3, "failed": 0, "skipped": 0, "outcome": "passed"}])
        tests = [c for c in res["checks"] if c["id"] == "tests"][0]
        assert tests["status"] == "fail"

    def test_exit_zero_with_failed_tests_rejected(self, ctx, sample_repo):
        res = self._eval(ctx, sample_repo, [
            {"framework": "pytest", "status": "completed", "exit_code": 0,
             "total": 4, "passed": 2, "failed": 2, "skipped": 0, "outcome": "passed"}])
        tests = [c for c in res["checks"] if c["id"] == "tests"][0]
        assert tests["status"] == "fail"

    def test_optional_runner_unavailable_is_limitation_only(self, ctx, sample_repo):
        res = self._eval(ctx, sample_repo, [], optional_runners=["jest"])
        checks = {c["id"]: c for c in res["checks"]}
        assert "runner_limitations" in checks
        assert checks["runner_limitations"]["status"] == "warn"


# --------------------------------------------------------------------- CR-030
class TestCoveragePositiveValidation:
    def _job(self, ctx, sample_repo):
        import time as t

        return ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "release_qualification", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": t.time()})

    def _init_cov(self, ctx, job_id, snapshot_id):
        from coderaven.coverage.tracker import CoverageTracker

        CoverageTracker(ctx.db).initialize(job_id, snapshot_id, ctx.snapshots)

    def test_unauthorized_exclusion_fails(self, ctx, sample_repo):
        """1.0.1 accepted any state not in the incomplete-list; 'excluded'
        escaped the gate without authorization."""
        from coderaven.audit.qualification import ReleaseQualification

        job_id = self._job(ctx, sample_repo)
        self._init_cov(ctx, job_id, sample_repo["snapshot_id"])
        ctx.db.execute(
            "UPDATE coverage SET ai_state = 'excluded' WHERE job_id = ?", (job_id,))
        res = ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sample_repo["snapshot_id"], job_id,
            {"status": "not_authorized"}, scope="all")
        cov = [c for c in res["checks"] if c["id"] == "coverage"][0]
        assert cov["status"] == "fail"

    def test_authorized_exclusion_removes_scope(self, ctx, sample_repo):
        from coderaven.audit.qualification import ReleaseQualification

        job_id = self._job(ctx, sample_repo)
        self._init_cov(ctx, job_id, sample_repo["snapshot_id"])
        paths = [f["path"] for f in ctx.snapshots.files(sample_repo["snapshot_id"])]
        # mark every file excluded-with-authorization except one left unexamined
        target = paths[0]
        res = ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sample_repo["snapshot_id"], job_id, {"status": "not_authorized"},
            scope="all",
            exclusions=[{"path_pattern": p, "reason": "generated assets",
                         "authorized_by": "release-manager"} for p in paths
                        if p != target])
        cov = [c for c in res["checks"] if c["id"] == "coverage"][0]
        assert cov["status"] == "fail"   # the one remaining file is unexamined

    def test_unknown_state_fails(self, ctx, sample_repo):
        from coderaven.audit.qualification import ReleaseQualification

        job_id = self._job(ctx, sample_repo)
        self._init_cov(ctx, job_id, sample_repo["snapshot_id"])
        ctx.db.execute(
            "UPDATE coverage SET ai_state = 'brand_new_future_state' WHERE job_id = ?",
            (job_id,))
        res = ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sample_repo["snapshot_id"], job_id, {"status": "not_authorized"}, scope="all")
        cov = [c for c in res["checks"] if c["id"] == "coverage"][0]
        assert cov["status"] == "fail"

    def test_vacuous_empty_scope_fails(self, ctx, sample_repo):
        from coderaven.audit.qualification import ReleaseQualification

        job_id = self._job(ctx, sample_repo)
        self._init_cov(ctx, job_id, sample_repo["snapshot_id"])
        paths = [f["path"] for f in ctx.snapshots.files(sample_repo["snapshot_id"])]
        res = ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sample_repo["snapshot_id"], job_id, {"status": "not_authorized"},
            scope="all",
            exclusions=[{"path_pattern": p, "reason": "r", "authorized_by": "m"}
                        for p in paths])
        cov = [c for c in res["checks"] if c["id"] == "coverage"][0]
        assert cov["status"] == "fail" and "EMPTY" in cov["evidence"]

    def test_role_coverage_checked_separately(self, ctx, sample_repo):
        from coderaven.audit.qualification import ReleaseQualification

        job_id = self._job(ctx, sample_repo)
        self._init_cov(ctx, job_id, sample_repo["snapshot_id"])
        ctx.db.execute(
            "UPDATE coverage SET ai_state = 'fully_examined', agents_json = ? "
            "WHERE job_id = ?", (json.dumps(["logic_reviewer"]), job_id))
        res = ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sample_repo["snapshot_id"], job_id, {"status": "not_authorized"},
            scope="all", required_roles=["security_reviewer", "logic_reviewer"])
        cov = [c for c in res["checks"] if c["id"] == "coverage"][0]
        assert cov["status"] == "fail" and "security_reviewer" in cov["evidence"]


# --------------------------------------------------------------------- CR-031
class TestFindingsGateMatrix:
    STATUSES = ["verified_defect", "suspected_defect", "requires_human_review",
                "disputed_finding", "inconclusive", "false_positive", "accepted_risk",
                "inconclusive_but_never_fp"]

    def _eval(self, ctx, sample_repo, severity, status, verification=None):
        import time as t

        from coderaven.audit.qualification import ReleaseQualification

        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "release_qualification", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": t.time()})
        ctx.db.insert("findings", {
            "uid": f"G-{status}-{severity}", "title": "gate", "severity": severity,
            "confidence": 0.9, "status": status, "file_path": "app/main.py",
            "line_start": 2, "origin_type": "analyzer", "origin_tool": "bandit",
            "verification_json": json.dumps(verification or {}),
            "job_id": job_id, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": t.time(), "updated_at": t.time()})
        return job_id, ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sample_repo["snapshot_id"], job_id, {"status": "not_authorized"})

    @pytest.mark.parametrize("status", ["verified_defect", "suspected_defect",
                                        "requires_human_review", "disputed_finding",
                                        "inconclusive"])
    def test_unresolved_critical_blocks(self, ctx, sample_repo, status):
        """1.0.1 DEFECT: disputed/inconclusive criticals escaped the gate."""
        _job, res = self._eval(ctx, sample_repo, "critical", status)
        gate = [c for c in res["checks"] if c["id"] == "findings_gate"][0]
        assert gate["status"] == "fail", (status, gate["evidence"])

    def test_inconclusive_is_not_false_positive(self, ctx, sample_repo):
        _job, res = self._eval(ctx, sample_repo, "high", "inconclusive")
        gate = [c for c in res["checks"] if c["id"] == "findings_gate"][0]
        assert gate["status"] == "fail"

    def test_false_positive_does_not_block(self, ctx, sample_repo):
        _job, res = self._eval(ctx, sample_repo, "critical", "false_positive")
        gate = [c for c in res["checks"] if c["id"] == "findings_gate"][0]
        assert gate["status"] == "pass"

    def test_accepted_risk_without_authority_blocks(self, ctx, sample_repo):
        _job, res = self._eval(ctx, sample_repo, "high", "accepted_risk", {})
        gate = [c for c in res["checks"] if c["id"] == "findings_gate"][0]
        assert gate["status"] == "fail" and "authority" in gate["evidence"]

    def test_accepted_risk_with_authority_warns(self, ctx, sample_repo):
        _job, res = self._eval(ctx, sample_repo, "high", "accepted_risk", {
            "risk_acceptance": {"authorized_by": "release-manager",
                                "justification": "documented control compensates"}})
        gate = [c for c in res["checks"] if c["id"] == "findings_gate"][0]
        assert gate["status"] == "warn"

    @pytest.mark.parametrize("status", ["verified_defect", "suspected_defect",
                                        "disputed_finding", "inconclusive"])
    def test_low_severity_same_statuses(self, ctx, sample_repo, status):
        """Matrix completeness: low/medium severities never block."""
        _job, res = self._eval(ctx, sample_repo, "low", status)
        gate = [c for c in res["checks"] if c["id"] == "findings_gate"][0]
        assert gate["status"] == "pass"


# --------------------------------------------------------------------- CR-032
class TestCentralInferenceAuthorization:
    _added: list = []

    @pytest.fixture(autouse=True)
    def _clean_providers(self):
        yield
        _cleanup_stubs(self._added)

    def _mk_provider(self, ctx, name, base_url):
        from coderaven.ai.manager import PROVIDER_TYPES
        from coderaven.config import AIProviderConfig

        cfg = AIProviderConfig(name=name, type="openai_compatible",
                               base_url=base_url, default_model="m1")
        provider = PROVIDER_TYPES["openai_compatible"](cfg)
        ctx.manager._providers[name] = provider
        ctx.manager._semaphores.setdefault(name, __import__("asyncio").Semaphore(1))
        _LAST_MANAGER["m"] = ctx.manager
        self._added.append(name)
        return provider

    def test_endpoint_classification(self):
        from coderaven.ai.manager import classify_endpoint

        assert classify_endpoint("http://127.0.0.1:11434") == "loopback"
        assert classify_endpoint("http://localhost:1234") == "loopback"
        assert classify_endpoint("http://192.168.1.10:8000/v1") == "lan"
        assert classify_endpoint("http://10.0.0.5") == "lan"
        assert classify_endpoint("https://api.openai.com/v1") == "external"
        assert classify_endpoint("ftp://x") == "invalid"
        assert classify_endpoint("notaurl") == "invalid"
        assert classify_endpoint("") == "invalid"

    def test_chat_fails_closed_without_authorization(self, ctx):
        """1.0.3: authorization is a ContextVar — no context means fail closed."""
        provider = self._mk_provider(ctx, "cloud1", "https://api.example.com/v1")
        with pytest.raises(ProviderError) as exc:
            asyncio.run(ctx.manager.chat(
                "cloud1", [__import__("coderaven.ai.base", fromlist=["Message"]).Message(
                    role="user", content="SOURCE")], "m1",
                temperature=0.0, max_tokens=10))
        assert "authorization" in str(exc.value).lower()

    def test_chat_loopback_without_context_fails_closed(self, ctx):
        provider = self._mk_provider(ctx, "local1", "http://127.0.0.1:11434")
        with pytest.raises(ProviderError):
            asyncio.run(ctx.manager.chat(
                "local1", [__import__("coderaven.ai.base", fromlist=["Message"]).Message(
                    role="user", content="SOURCE")], "m1",
                temperature=0.0, max_tokens=10))

    def test_authorized_loopback_chat_succeeds(self, ctx):
        provider = self._mk_provider(ctx, "local2", "http://127.0.0.1:11434")

        async def fake_chat(*a, **kw):
            return LLMResponse(content="ok", model="m1", provider="local2",
                               prompt_tokens=5, completion_tokens=2)

        async def fake_models():
            return [{"id": "m1"}]

        provider.chat = fake_chat
        provider.list_models = fake_models
        with ctx.manager.inference_context(job_key="job:1", provider="local2",
                                           model="m1", allow_external=False):
            resp = asyncio.run(ctx.manager.chat(
                "local2", [__import__("coderaven.ai.base", fromlist=["Message"]).Message(
                    role="user", content="SOURCE")], "m1",
                temperature=0.0, max_tokens=10, expected_job_key="job:1"))
        assert resp.content == "ok"

    def test_provider_switch_refused(self, ctx):
        """CR-038: identity checks apply to EVERY destination class — even a
        loopback destination cannot bypass provider binding."""
        self._mk_provider(ctx, "authp", "https://api.example.com/v1")
        self._mk_provider(ctx, "otherp", "https://api.other.com/v1")
        with ctx.manager.inference_context(job_key="job:1", provider="authp",
                                           allow_external=True):
            with pytest.raises(ProviderError) as exc:
                asyncio.run(ctx.manager.chat(
                    "otherp", [__import__("coderaven.ai.base", fromlist=["Message"]).Message(
                        role="user", content="SOURCE")], "m1",
                    temperature=0.0, max_tokens=10, expected_job_key="job:1"))
            assert "provider" in str(exc.value).lower()

    def test_lan_requires_explicit_trust(self, ctx):
        self._mk_provider(ctx, "lanp", "http://192.168.1.10:8000/v1")
        with ctx.manager.inference_context(job_key="job:1", provider="lanp",
                                           allow_external=False, trusted_lan=[]):
            with pytest.raises(ProviderError):
                asyncio.run(ctx.manager.chat(
                    "lanp", [__import__("coderaven.ai.base", fromlist=["Message"]).Message(
                        role="user", content="SOURCE")], "m1",
                    temperature=0.0, max_tokens=10, expected_job_key="job:1"))

        async def fake_chat(*a, **kw):
            return LLMResponse(content="ok", model="m1", provider="lanp")

        ctx.manager._providers["lanp"].chat = fake_chat
        with ctx.manager.inference_context(job_key="job:1", provider="lanp",
                                           allow_external=False,
                                           trusted_lan=["192.168.1.10"]):
            resp = asyncio.run(ctx.manager.chat(
                "lanp", [__import__("coderaven.ai.base", fromlist=["Message"]).Message(
                    role="user", content="SOURCE")], "m1",
                temperature=0.0, max_tokens=10, expected_job_key="job:1"))
        assert resp.content == "ok"

    def test_providers_disable_redirects(self):
        """CR (follow-up): silent redirect to another host must be impossible."""
        import inspect

        import coderaven.ai.ollama as oll
        import coderaven.ai.openai_compat as oai

        for mod in (oai, oll):
            source = inspect.getsource(mod)
            assert "follow_redirects=False" in source


# --------------------------------------------------------------------- CR-033
class TestLedgerAccounting:
    def test_reconcile_idempotent(self, ctx):
        """1.0.1: reconcile was two separate ops — a retry double-counted."""
        pcfg = next(iter(ctx.config.providers), None)
        if pcfg is None:
            pytest.skip("no provider config")
        pcfg.daily_token_budget = 100000
        try:
            rid = ctx.manager.reserve_budget(pcfg.name, 500)
            ctx.manager.reconcile_budget(rid, pcfg.name, "m", "reported",
                                         prompt_tokens=100, completion_tokens=20)
            ctx.manager.reconcile_budget(rid, pcfg.name, "m", "reported",
                                         prompt_tokens=100, completion_tokens=20)
            row = ctx.db.query_one(
                "SELECT COUNT(*) n FROM token_usage_log WHERE provider = ?", (pcfg.name,))
            assert row["n"] == 1, "idempotent: exactly one usage record"
        finally:
            ctx.db.execute("DELETE FROM token_usage_log WHERE provider = ?", (pcfg.name,))
            ctx.db.execute("DELETE FROM token_reservations WHERE provider = ?", (pcfg.name,))
            pcfg.daily_token_budget = 0

    def test_failed_possible_records_estimate(self, ctx):
        pcfg = next(iter(ctx.config.providers), None)
        if pcfg is None:
            pytest.skip("no provider config")
        pcfg.daily_token_budget = 100000
        try:
            rid = ctx.manager.reserve_budget(pcfg.name, 400)
            ctx.manager.reconcile_budget(rid, pcfg.name, "m", "failed_possible",
                                         est_prompt=400, est_completion=50)
            row = ctx.db.query_one(
                "SELECT kind, prompt_tokens FROM token_usage_log WHERE provider = ?",
                (pcfg.name,))
            assert row["kind"] == "failed" and row["prompt_tokens"] == 400
        finally:
            ctx.db.execute("DELETE FROM token_usage_log WHERE provider = ?", (pcfg.name,))
            ctx.db.execute("DELETE FROM token_reservations WHERE provider = ?", (pcfg.name,))
            pcfg.daily_token_budget = 0

    def test_none_state_records_nothing(self, ctx):
        pcfg = next(iter(ctx.config.providers), None)
        if pcfg is None:
            pytest.skip("no provider config")
        pcfg.daily_token_budget = 100000
        try:
            rid = ctx.manager.reserve_budget(pcfg.name, 300)
            ctx.manager.reconcile_budget(rid, pcfg.name, "m", "none")
            row = ctx.db.query_one(
                "SELECT COUNT(*) n FROM token_usage_log WHERE provider = ?", (pcfg.name,))
            assert row["n"] == 0
            res = ctx.db.query_one(
                "SELECT state FROM token_reservations WHERE id = ?", (rid,))
            assert res["state"] == "reconciled"
        finally:
            ctx.db.execute("DELETE FROM token_usage_log WHERE provider = ?", (pcfg.name,))
            ctx.db.execute("DELETE FROM token_reservations WHERE provider = ?", (pcfg.name,))
            pcfg.daily_token_budget = 0

    def test_cross_connection_concurrency(self, ctx, tmp_path):
        """CR-033: budget enforcement must hold across SEPARATE database
        connections (two processes), not only one shared manager."""
        db_path = Path(ctx.db.path)
        from coderaven.db.database import Database

        db2 = Database(db_path)          # independent connection

        class FakeManager:
            pass

        import coderaven.ai.manager as mm

        pcfg = next(iter(ctx.config.providers), None)
        if pcfg is None:
            pytest.skip("no provider config")
        pcfg.daily_token_budget = 1000
        try:
            m1 = ctx.manager
            m2 = mm.ProviderManager(ctx.config, db2)
            r1 = m1.reserve_budget(pcfg.name, 600)
            with pytest.raises(ProviderError):
                m2.reserve_budget(pcfg.name, 600)   # 600 outstanding + 600 > 1000
            m1.reconcile_budget(r1, pcfg.name, "m", "reported", 10, 5)
            r2 = m2.reserve_budget(pcfg.name, 600)  # headroom restored
            assert r2 is not None
        finally:
            for db in (ctx.db, db2):
                db.execute("DELETE FROM token_usage_log WHERE provider = ?", (pcfg.name,))
                db.execute("DELETE FROM token_reservations WHERE provider = ?", (pcfg.name,))
            pcfg.daily_token_budget = 0


# --------------------------------------------------------------------- CR-034
class TestModelInventoryVerification:
    _added: list = []

    @pytest.fixture(autouse=True)
    def _clean_providers2(self):
        yield
        _cleanup_stubs(self._added)

    def test_empty_inventory_rejected_without_consent(self, ctx):
        """1.0.1 DEFECT: `if ids and ...` let an EMPTY inventory pass as
        verified identity."""
        provider = TestCentralInferenceAuthorization._mk_provider(
            self, ctx, "emptyinv", "http://127.0.0.1:9999")
        self._added.append("emptyinv")

        async def fake_models():
            return []

        provider.list_models = fake_models
        res = asyncio.run(ctx.manager.verify_endpoint_model("emptyinv", "m1"))
        assert res["ok"] is False and res["status"] == "empty_inventory"
        assert res["verified"] is False

    def test_empty_inventory_accepted_only_with_consent_and_unverified_flag(self, ctx):
        provider = TestCentralInferenceAuthorization._mk_provider(
            self, ctx, "emptyinv2", "http://127.0.0.1:9999")
        self._added.append("emptyinv2")

        async def fake_models():
            return []

        provider.list_models = fake_models
        res = asyncio.run(ctx.manager.verify_endpoint_model(
            "emptyinv2", "m1", allow_unverified_discovery=True))
        assert res["ok"] is True and res["verified"] is False
        assert res["status"] == "empty_inventory_accepted"

    def test_verified_model_status(self, ctx):
        provider = TestCentralInferenceAuthorization._mk_provider(
            self, ctx, "goodinv", "http://127.0.0.1:9999")
        self._added.append("goodinv")

        async def fake_models():
            return [{"id": "m1"}, {"id": "m2"}]

        provider.list_models = fake_models
        res = asyncio.run(ctx.manager.verify_endpoint_model("goodinv", "m1"))
        assert res["ok"] is True and res["verified"] is True
        assert res["status"] == "model_verified"

    def test_failed_discovery_not_verified(self, ctx):
        provider = TestCentralInferenceAuthorization._mk_provider(
            self, ctx, "badinv", "http://127.0.0.1:9999")
        self._added.append("badinv")

        async def boom():
            raise ProviderError("connection refused")

        provider.list_models = boom
        res = asyncio.run(ctx.manager.verify_endpoint_model("badinv", "m1"))
        assert res["ok"] is False and res["status"] == "discovery_failed"


# ---------------------------------------------------------------- follow-ups
class TestFollowUpReAudit:
    def test_analyzer_env_scrubbed_and_bounded(self, tmp_path):
        """CR (follow-up): run_tool must use bounded capture, group kill, and
        a scrubbed environment with a scratch HOME (never the operator's)."""
        from coderaven.analyzers.base import run_tool

        code, out, err, dur = run_tool(
            [sys.executable, "-c",
             "import os; print(os.environ.get('HOME','')); print('x'*100)"],
            tmp_path, timeout=30)
        assert code == 0
        home = out.splitlines()[0]
        assert home and "coderaven-analyzer-env" in home
        assert os.environ.get("HOME", "") not in (home, home + "/")

    def test_analyzer_timeout_kills_descendants(self, tmp_path):
        from coderaven.analyzers.base import run_tool

        t0 = time.time()
        code, out, err, dur = run_tool(
            [sys.executable, "-c",
             "import subprocess, sys, time\n"
             "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
             "time.sleep(60)"],
            tmp_path, timeout=2)
        assert code == 124
        assert dur < 10, "timeout must not wait for descendants"

    def test_bwrap_probe_honest(self):
        from coderaven.testing.sandbox import bwrap_operational, which_sandbox_binary

        probe = bwrap_operational()
        binary = which_sandbox_binary()
        if probe:
            assert binary
        else:
            assert binary is None   # presence without capability is refused
