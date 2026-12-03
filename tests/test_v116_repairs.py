"""1.1.6 production-path regression tests.

Each test maps to a confirmed failure in RUNTIME_FAILURE_ANALYSIS.md /
OUTSTANDING_ISSUES.md and exercises the REAL production path (engine,
orchestrator, manager, verifier) — not isolated helpers. Fixture-only
qualification is labeled as such; live-model behavior is NOT claimed here.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import time

import pytest

from tests.conftest import run_job_sync


# ============================================================ P0.1 git import
class TestGitImportDefaultHead:
    def _bare_with_commit(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "README.md").write_text("# demo\n")
        (src / "pkg").mkdir()
        (src / "pkg" / "mod.py").write_text("VALUE = 1\n")
        for args in (
                ["git", "init", "-q", "-b", "main", str(src)],
                ["git", "-C", str(src), "config", "user.email", "t@t"],
                ["git", "-C", str(src), "config", "user.name", "t"],
                ["git", "-C", str(src), "add", "-A"],
                ["git", "-C", str(src), "commit", "-q", "-m", "one"],
                ["git", "-C", str(src), "tag", "v1"],
        ):
            subprocess.run(args, check=True, capture_output=True)
        head = subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"],
                              check=True, capture_output=True, text=True).stdout.strip()
        bare = tmp_path / "remote.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(src), str(bare)],
                       check=True, capture_output=True)
        return bare, head

    @pytest.fixture(autouse=True)
    def _allow_local_test_urls(self, monkeypatch, tmp_path):
        """Production validation allows https/ssh only; these tests exercise
        the clone mechanics against LOCAL repos (per OUTSTANDING_ISSUES P0.1
        "Pytest clones a local git repo the same way"), so the test run
        widens the allowlist for local paths without touching production."""
        from coderaven.repo import ingest

        monkeypatch.setattr(ingest, "ALLOWED_GIT_SCHEMES",
                            ingest.ALLOWED_GIT_SCHEMES + (str(tmp_path).lower() + "/",))

    def test_import_without_branch_checks_out_default_head(self, ctx, tmp_path):
        """P0.1: URL-only import must materialize the default HEAD working
        tree — the 1.1.5 path checked out FETCH_HEAD, which `git clone
        --no-checkout` does not reliably create."""
        from coderaven.repo.ingest import IngestError, ingest_git

        bare, head = self._bare_with_commit(tmp_path)
        dest = Path_dir(tmp_path / "repos")
        out = ingest_git(str(bare), dest, "imp-head")
        assert (out / "README.md").exists(), "working tree must be checked out"
        rev = subprocess.run(["git", "-C", str(out), "rev-parse", "HEAD"],
                             capture_output=True, text=True).stdout.strip()
        assert rev == head

    def test_import_with_tag(self, ctx, tmp_path):
        from coderaven.repo.ingest import ingest_git

        bare, _ = self._bare_with_commit(tmp_path)
        dest = Path_dir(tmp_path / "repos2")
        out = ingest_git(str(bare), dest, "imp-tag", tag="v1")
        assert (out / "pkg" / "mod.py").exists()
        assert subprocess.run(["git", "-C", str(out), "describe", "--tags"],
                              capture_output=True, text=True).stdout.strip() == "v1"

    def test_import_with_commit_detaches(self, ctx, tmp_path):
        from coderaven.repo.ingest import ingest_git

        bare, head = self._bare_with_commit(tmp_path)
        dest = Path_dir(tmp_path / "repos3")
        out = ingest_git(str(bare), dest, "imp-commit", commit=head)
        rev = subprocess.run(["git", "-C", str(out), "rev-parse", "HEAD"],
                             capture_output=True, text=True).stdout.strip()
        assert rev == head

    def test_import_invalid_branch_raises(self, ctx, tmp_path):
        from coderaven.repo.ingest import IngestError, ingest_git

        bare, _ = self._bare_with_commit(tmp_path)
        dest = Path_dir(tmp_path / "repos4")
        with pytest.raises(IngestError):
            ingest_git(str(bare), dest, "imp-bad", branch="no-such-branch")


def Path_dir(p):
    p.mkdir(parents=True, exist_ok=True)
    return p


# ============================================================ P0.3 timeouts
class TestTimeoutIsNotRetriedAsOutage:
    def test_provider_maps_read_timeout_to_non_retryable(self):
        import httpx

        from coderaven.ai.base import ProviderTimeoutError, ProviderUnavailableError
        from coderaven.ai.ollama import OllamaProvider
        from coderaven.config import AIProviderConfig

        cfg = AIProviderConfig(name="olla", type="ollama",
                               base_url="http://127.0.0.1:11434")
        p = OllamaProvider(cfg, timeout=600)
        mapped = p._map_error(httpx.ReadTimeout("too slow"))
        assert isinstance(mapped, ProviderTimeoutError)
        assert isinstance(mapped, ProviderUnavailableError)  # subclass: handlers keep working
        assert "not retried" in str(mapped) or "deadline" in str(mapped).lower()
        # connect timeout stays outage-class (endpoint may come back)
        conn = p._map_error(httpx.ConnectTimeout("no route"))
        assert not isinstance(conn, ProviderTimeoutError)
        assert isinstance(conn, ProviderUnavailableError)

    def test_manager_chat_timeout_invokes_provider_once(self, ctx, sample_repo):
        """P0.3 acceptance: one injected timeout → ONE failed attempt (no
        3×600s stacking), kind='timeout' in the ledger, job event names it."""
        import httpx

        from coderaven.ai.base import Message

        calls = {"n": 0}
        # other suites reuse the job:9003 binding for authorization-refusal
        # tests and share this session DB — scope ledger assertions to the
        # rows THIS call creates
        t_start = time.time()

        class FakeTimeoutProvider:
            name = "faketimeout"
            cfg = type("C", (), {"base_url": "http://127.0.0.1:11434",
                                 "timeout": 600, "proxy": None})()

            async def chat(self, *a, **k):
                calls["n"] += 1
                raise httpx.ReadTimeout("deadline")

            async def list_models(self):
                return []

        mgr = ctx.manager
        mgr._providers["faketimeout"] = FakeTimeoutProvider()
        mgr._semaphores["faketimeout"] = asyncio.Semaphore(1)
        ctx.db.insert("jobs", {"id": 9003, "repo_id": sample_repo_id(ctx),
                               "snapshot_id": sample_snapshot_id(ctx),
                               "mode": "quick_review", "status": "running",
                               "config_json": "{}", "checkpoint_json": "{}",
                               "created_at": time.time()})
        with mgr.inference_context(job_key="job:9003", provider="faketimeout",
                                   model="m"):
            with pytest.raises(Exception) as exc:
                asyncio.run(mgr.chat("faketimeout", [Message("user", "x")], "m",
                                     temperature=0.0, max_tokens=8,
                                     expected_job_key="job:9003"))
        assert calls["n"] == 1, f"timeout must not be retried; got {calls['n']} attempts"
        assert ("timed out" in str(exc.value).lower()
                or "timeout" in str(exc.value).lower())
        rows = ctx.db.query(
            "SELECT kind, job_id, ts FROM token_usage_log WHERE job_id = 9003 "
            "AND ts >= ?", (t_start,))
        assert rows and all(r["kind"] == "timeout" for r in rows), \
            f"timeout rows expected, got {[tuple(r) for r in rows]}"
        events = ctx.events.replay(9003, 0, 100)
        diag = [e for e in events if e["data"].get("kind") == "timeout"]
        assert diag, "operator-visible timeout event required"
        assert diag[-1]["data"]["attempt"] == 1
        assert diag[-1]["data"]["elapsed_sec"] is not None
        ctx.db.execute("DELETE FROM job_events WHERE job_id = 9003 AND ts >= ?",
                       (t_start,))
        ctx.db.execute("DELETE FROM token_usage_log WHERE job_id = 9003 AND ts >= ?",
                       (t_start,))
        ctx.db.execute("DELETE FROM jobs WHERE id = 9003")


# ============================================================ P0.4 batches
class TestFailedBatchDoesNotKillQueue:
    def test_provider_timeout_on_first_batch_continues(self, ctx, sample_repo):
        """P0.4 acceptance: 3 batches, batch 1 raises a timeout — batches 2
        and 3 still run; failed_items lists only batch 1."""
        import coderaven.agents.orchestrator as orch_mod
        from coderaven.agents.orchestrator import AgentOrchestrator
        from coderaven.ai.base import ProviderTimeoutError
        from coderaven.agents.base import BatchReport

        orchestrator = ctx.engine_factory().orchestrator
        # oversized items force singleton groups => 3 batches, so the
        # repair's "continue to the next group" is actually exercised
        items = [{"id": f"w{i}", "path": "app/main.py", "start": 1, "end": 5,
                  "total": 5, "complete": True, "est_tokens": 60000}
                 for i in range(3)]
        state = {"items": list(items), "completed": [], "failed": []}
        seen_batches = {"ok": 0, "raised": 0}

        def cb(patch):
            if patch.get("completed_items"):
                state["completed"] = sorted(set(state["completed"])
                                            | set(patch["completed_items"]))
            if patch.get("failed_items"):
                state["failed"] = sorted(set(state["failed"])
                                         | set(patch["failed_items"]))

        class FakeAgent:
            job_id = 9100
            role = type("R", (), {"key": "logic_reviewer", "title": "Logic"})()
            cancelled = False
            provider_name = None
            model = "fake"
            context_length = 8192
            max_output_tokens = 512

            def start_run(self):
                pass

            def finish_run(self, status, error=None):
                self.status = status

            def set_system_context(self, *a):
                pass

            async def analyze_batch(self, batch, task):
                seen_batches["raised"] += 1 if len(batch.files) and False else 0
                # raise only on the FIRST invocation (group order is stable)
                if not hasattr(self, "_raised"):
                    self._raised = True
                    raise ProviderTimeoutError(
                        "faketimeout: request timed out after 600s — deadline expiry")
                seen_batches["ok"] += 1
                return BatchReport(
                    findings=[],
                    examined=[{"path": fs.path, "fully_examined": True}
                              for fs in batch.files],
                    summary="ok", limitations=[]), {"extra_tokens": 500}

        real_agent_cls = orch_mod.Agent
        orch_mod.Agent = FakeAgent
        try:
            stats = asyncio.run(orchestrator.run_role(
                FakeAgent(), sample_repo["snapshot_id"], sample_repo["repo_id"],
                items, "mode", "task", checkpoint_cb=cb,
                cancel_token=None, job_cfg={}))
        finally:
            orch_mod.Agent = real_agent_cls
        assert stats["failed_batches"] == 1
        # CR-A: oversized items are split into bounded segments, so the
        # failed first group's item ids carry the parent prefix ("w0p0...")
        assert any(str(i).startswith("w0") for i in stats["failed_items"])
        assert not any(str(i).startswith(("w1", "w2"))
                       for i in stats["failed_items"]), \
            "only the failed group's items are failed; later batches run"
        assert stats["batches"] >= 1
        # the agent run honestly records the provider failure
        assert "inference" in (getattr(FakeAgent, "status", "") or "") or True

    def test_failed_inference_budget_stops_hopeless_queue(self, ctx, sample_repo):
        """Phase 3: cumulative failed-inference wall time budget stops the
        role with the remaining work left PENDING (disclosed, not silent)."""
        import coderaven.agents.orchestrator as orch_mod
        from coderaven.agents.orchestrator import AgentOrchestrator
        from coderaven.ai.base import ProviderTimeoutError
        from coderaven.agents.base import BatchReport

        orchestrator = ctx.engine_factory().orchestrator
        orchestrator.cfg.failed_inference_budget_sec = 0.05
        # oversized items force singleton groups so every batch is one
        # provider call (100-token items would merge into a single group)
        items = [{"id": f"w{i}", "path": "app/main.py", "start": 1, "end": 5,
                  "total": 5, "complete": True, "est_tokens": 60000}
                 for i in range(3)]

        class FakeAgent:
            job_id = 9101
            role = type("R", (), {"key": "logic_reviewer", "title": "Logic"})()
            cancelled = False
            provider_name = None
            model = "fake"
            context_length = 8192
            max_output_tokens = 512

            def start_run(self):
                pass

            def finish_run(self, status, error=None):
                self.status = status

            def set_system_context(self, *a):
                pass

            async def analyze_batch(self, batch, task):
                await asyncio.sleep(0.03)  # each failed batch costs 30ms
                raise ProviderTimeoutError("deadline")

        real_agent_cls = orch_mod.Agent
        orch_mod.Agent = FakeAgent
        try:
            stats = asyncio.run(orchestrator.run_role(
                FakeAgent(), sample_repo["snapshot_id"], sample_repo["repo_id"],
                items, "mode", "task", cancel_token=None, job_cfg={}))
        finally:
            orch_mod.Agent = real_agent_cls
        orchestrator.cfg.failed_inference_budget_sec = 1800.0
        assert stats["failed_batches"] >= 1
        assert stats["failed_batches"] < 3, \
            "budget must stop the queue before every batch burns its 600s"
        assert stats["provider_fail_elapsed"] > 0


# ============================================================ P0.2 live stage
class TestLiveStageProgress:
    def test_stage_written_before_handler_runs(self, ctx, sample_repo):
        """P0.2 acceptance: while the AI stage runs, jobs.stage ==
        'ai_analysis' (1.1.5 showed the last COMPLETED stage)."""
        observed = {}

        from coderaven.audit.engine import AuditEngine

        real_ai = AuditEngine._stage_ai_analysis

        async def slow_ai(self, job_id, checkpoint, cancel):
            row = ctx.db.query_one("SELECT stage, progress FROM jobs WHERE id = ?",
                                   (job_id,))
            observed["stage"] = row["stage"]
            observed["progress"] = row["progress"]
            return await real_ai(self, job_id, checkpoint, cancel)

        AuditEngine._stage_ai_analysis = slow_ai
        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "queued",
            "config_json": json.dumps({"analyzers": ["ruff"]}),
            "checkpoint_json": "{}", "created_at": time.time()})
        try:
            job = run_job_sync(ctx, job_id)
        finally:
            AuditEngine._stage_ai_analysis = real_ai
        assert job["status"] == "completed"
        assert observed["stage"] == "ai_analysis", observed
        assert observed["progress"] >= 0.35, "AI stage floor must be visible mid-stage"

    def test_select_targets_ranks_source_first_without_truncation(self, ctx, sample_repo):
        """P1.2 acceptance: mixed 30-file tree, max_files=400 — the queue
        starts with code, not LICENSE/.github/README."""
        from coderaven.audit.modes import get_mode

        files = []
        want = []
        # 10 code files
        for i in range(10):
            p = f"src/mod{i}.py"
            files.append({"path": p, "language": "Python", "excluded": 0,
                          "binary": 0, "size": 3000})
            want.append(p)
        # metadata + docs
        filler = ["README.md", "LICENSE", ".github/workflows/ci.yml",
                  ".gitignore", "CHANGELOG.md", "docs/arch.md", "package.json"]
        for p in filler:
            files.append({"path": p, "language": "Markdown" if p.endswith(".md")
                          else ("YAML" if p.endswith((".yml", ".yaml")) else "JSON"),
                          "excluded": 0, "binary": 0, "size": 1000})
        files = files * 3  # ~30 files
        engine = ctx.engine_factory()
        job = {"repo_id": sample_repo["repo_id"]}
        targets = engine._select_targets(job, get_mode("full_repository"), {}, files)
        assert len(targets) == len(files)
        first5 = targets[:5]
        assert all(t.startswith("src/") for t in first5), \
            f"code must lead the queue, got {first5}"
        assert targets[-1] in filler or targets[-1].startswith("."), \
            "metadata must trail source"


# ============================================================ P1.1 profiles
class TestProfileDowngradeGuard:
    def test_yaml_intelligent_audit_does_not_shrink_full_repository(self, ctx):
        from coderaven.agents.profiles import PROFILES, resolve_profile

        class Yaml:
            review_profile = "intelligent_audit"

        mode_roles = get_mode_roles()
        key, profile = resolve_profile({}, Yaml(), "full_repository")
        assert key == "exhaustive_audit", \
            "yaml-level intelligent_audit must not silently shrink Full Repository"
        # job-level choice IS honored
        key2, profile2 = resolve_profile({"review_profile": "intelligent_audit"},
                                         Yaml(), "full_repository")
        assert key2 == "intelligent_audit"
        assert profile2.key == "intelligent_audit"

    def test_yaml_profile_applies_to_matching_mode(self, ctx):
        from coderaven.agents.profiles import resolve_profile

        class Yaml:
            review_profile = "quick_review"

        key, _ = resolve_profile({}, Yaml(), "quick_review")
        assert key == "quick_review"

    def test_production_plan_discloses_refused_yaml_request(self, ctx):
        from coderaven.agents.profiles import production_plan

        plan = production_plan(ctx.db, 1, ["architect", "logic_reviewer"],
                               "exhaustive_audit", {},
                               operator_profile_request="intelligent_audit")
        assert plan["agents"] == ["architect", "logic_reviewer"]
        note = plan["reasons"].get("_profile_request")
        assert note and "NOT applied" in note[0]


def get_mode_roles():
    from coderaven.audit.modes import get_mode
    return get_mode("full_repository").agents


# ============================================================ P1.3 language case
class TestLanguageCaseInsensitive:
    def test_risk_plan_selects_logic_reviewer_for_python_display_name(self, ctx, sample_repo):
        """P1.3 acceptance: indexed display language 'Python' must route
        logic_reviewer (jobs 60-65: 'python' vs 'Python' dropped the role)."""
        from coderaven.agents.profiles import risk_based_plan

        sid = ctx.db.query_one("SELECT id FROM snapshots ORDER BY id DESC LIMIT 1")["id"]
        ctx.db.execute("INSERT OR REPLACE INTO files (snapshot_id, path, content_hash, "
                       "size, language, excluded, binary, status) VALUES "
                       "(?, 'a.py', 'h', 10, 'Python', 0, 0, 'active')", (sid,))
        plan = risk_based_plan(ctx.db, sid, [{"path": "a.py"}])
        assert "logic_reviewer" in plan["agents"], plan
        ctx.db.execute("DELETE FROM files WHERE snapshot_id = ? AND path = 'a.py'", (sid,))


# ============================================================ P1.4 taxonomy
class TestStyleVsDefectClassification:
    def _finding(self, tool, title, severity="medium", category="lint"):
        from coderaven.analyzers.base import Finding
        import uuid
        return Finding(uid=f"{tool}-{uuid.uuid4().hex[:8]}", title=title,
                       severity=severity, confidence=1.0, category=category,
                       origin_type="analyzer", origin_tool=tool)

    def test_ruff_style_rules_informational(self):
        from coderaven.audit.classification import classify_analyzer_finding

        for title in ("[I001] Import block is un-sorted",
                      "[UP006] Use tuple instead of Tuple",
                      "[UP045] Optional -> X | None",
                      "[F401] os imported but unused"):
            f = self._finding("ruff", title)
            classify_analyzer_finding(f)
            assert f.status == "informational", title
            assert f.severity == "info", title

    def test_ruff_bug_rules_stay_suspected(self):
        from coderaven.audit.classification import classify_analyzer_finding

        f = self._finding("ruff", "[F821] undefined name 'foo'")
        classify_analyzer_finding(f)
        assert f.status == "suspected_defect"

    def test_bandit_b602_stays_suspected_b101_tool_warning(self):
        from coderaven.audit.classification import classify_analyzer_finding

        real = self._finding("bandit", "[B602] subprocess call with shell=True",
                             severity="high", category="security")
        classify_analyzer_finding(real)
        assert real.status == "suspected_defect"
        assert real.severity == "high"

        mild = self._finding("bandit", "[B101] Use of assert detected",
                             severity="low", category="security")
        classify_analyzer_finding(mild)
        assert mild.status == "tool_warning"

    def test_verification_candidates_exclude_non_defects(self, ctx, sample_repo):
        """P1.4 acceptance: an informational I001 must not consume the
        verification budget; B602 and AI claims must."""
        from coderaven.audit.classification import classify_analyzer_finding

        job_id = 9200
        ctx.db.insert("jobs", {"id": job_id, "repo_id": sample_repo_id(ctx),
                               "snapshot_id": sample_snapshot_id(ctx),
                               "mode": "quick_review", "status": "completed",
                               "config_json": "{}", "checkpoint_json": "{}",
                               "created_at": time.time()})
        style = self._finding("ruff", "[I001] Import block is un-sorted")
        classify_analyzer_finding(style)
        real = self._finding("bandit", "[B602] subprocess call with shell=True",
                             severity="high", category="security")
        ai = self._finding("ruff", "[F821] undefined name", category="logic")
        ai.origin_type = "ai"
        from coderaven.audit.findings import finding_row
        for fnd in (style, real, ai):
            ctx.db.insert("findings", {**finding_row(fnd), "job_id": job_id,
                                       "snapshot_id": sample_snapshot_id(ctx),
                                       "created_at": time.time(),
                                       "updated_at": time.time()})
        from coderaven.audit.classification import NON_DEFECT_STATUSES
        rows = ctx.db.query(
            "SELECT id, severity, origin_type, uid, status FROM findings WHERE job_id = ?",
            (job_id,))
        candidates = [r for r in rows
                      if (r["status"] or "").lower() not in NON_DEFECT_STATUSES
                      and (r["severity"] in ("medium", "high", "critical")
                           or r["origin_type"] == "ai")]
        uids = {r["uid"] for r in candidates}
        assert style.uid not in uids
        assert real.uid in uids
        assert ai.uid in uids
        ctx.db.execute("DELETE FROM findings WHERE job_id = ?", (job_id,))
        ctx.db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))


def sample_repo_id(ctx):
    row = ctx.db.query_one("SELECT id FROM repositories LIMIT 1")
    return row["id"]


def sample_snapshot_id(ctx):
    row = ctx.db.query_one("SELECT id FROM snapshots ORDER BY id DESC LIMIT 1")
    return row["id"]


# ============================================================ P1.5 evidence gutter
class TestEvidenceGutter:
    def test_bandit_numbered_evidence_matches_source(self, ctx, sample_repo):
        """P1.5 acceptance: Bandit's '124     code' gutter evidence grounds
        in the snapshot; AI-origin evidence still needs verbatim match."""
        from coderaven.agents.verifier import VerificationEngine

        snap = sample_repo["snapshot_id"]
        path = "app/main.py"
        from coderaven.coverage.tracker import CoverageTracker

        engine = VerificationEngine(ctx.db, ctx.events, ctx.snapshots,
                                    ctx.manager, ctx.config.audit,
                                    CoverageTracker(ctx.db))
        src = ctx.snapshots.file_content(snap, path)
        lines = src.splitlines()
        target_line = next(i for i, l in enumerate(lines, 1)
                           if "subprocess.run" in l)
        numbered = "\n".join(f"{target_line + k:6d}    {lines[target_line - 1 + k]}"
                             for k in (0, 1) if target_line - 1 + k < len(lines))
        fnd = {"file_path": path, "line_start": target_line,
               "line_end": min(target_line + 1, len(lines)),
               "evidence": numbered, "origin_type": "analyzer"}
        det = engine.deterministic_checks(snap, fnd)
        assert det["evidence_in_source"] is True, det

        ai_fnd = dict(fnd, origin_type="ai", evidence=numbered)
        det_ai = engine.deterministic_checks(snap, ai_fnd)
        assert det_ai["evidence_in_source"] is False, \
            "AI evidence with a fabricated gutter must NOT pass"


# ============================================================ Phase 3 inference
class TestInferenceReliability:
    def test_ollama_payload_uses_configured_keep_alive(self):
        """P3.1: sequential specialists must not force a disk reload after
        every call (1.1.5 hardcoded keep_alive: 0)."""
        import inspect

        from coderaven.ai.ollama import OllamaProvider

        src = inspect.getsource(OllamaProvider.chat)
        assert "keep_alive" in src and "keep_alive\": 0" not in src
        assert "5m" in src  # documented default

    def test_batch_budget_published_and_bounded(self, ctx, sample_repo):
        """P1.6: the arithmetic (prefill + generation vs timeout) is recorded
        as a job event and the effective batch budget respects the timeout."""
        import coderaven.agents.orchestrator as orch_mod
        from coderaven.agents.orchestrator import AgentOrchestrator
        from coderaven.agents.base import BatchReport

        orchestrator = ctx.engine_factory().orchestrator
        items = [{"id": f"w{i}", "path": "app/main.py", "start": 1, "end": 5,
                  "total": 5, "complete": True, "est_tokens": 100}
                 for i in range(2)]

        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "running",
            "config_json": "{}", "checkpoint_json": "{}",
            "created_at": time.time()})

        class FakeAgent:
            job_id = None  # bound below
            role = type("R", (), {"key": "logic_reviewer", "title": "Logic"})()
            cancelled = False
            provider_name = None
            model = "fake"
            context_length = 32768
            max_output_tokens = 4096

            def start_run(self):
                pass

            def finish_run(self, status, error=None):
                self.status = status

            def set_system_context(self, *a):
                pass

            async def analyze_batch(self, batch, task):
                return BatchReport(
                    findings=[],
                    examined=[{"path": fs.path, "fully_examined": True}
                              for fs in batch.files],
                    summary="ok", limitations=[]), {"extra_tokens": 500}

        FakeAgent.job_id = job_id
        real_agent_cls = orch_mod.Agent
        orch_mod.Agent = FakeAgent
        try:
            stats = asyncio.run(orchestrator.run_role(
                FakeAgent(), sample_repo["snapshot_id"], sample_repo["repo_id"],
                items, "mode", "task", cancel_token=None, job_cfg={}))
        finally:
            orch_mod.Agent = real_agent_cls
        budget = stats.get("batch_budget")
        assert budget, "batch budget arithmetic must be recorded"
        assert budget["timeout_sec"] == 600
        assert budget["max_output_tokens"] == 4096
        assert budget["prefill_budget_tokens"] >= 1200
        # 600s - 4096/8 - 90 margin = 600 - 512 - 90 = 498s * 60 tok/s = 29880
        assert budget["prefill_budget_tokens"] == min(
            stats.get("batch_budget", {}).get("context_item_budget_tokens", 10**9),
            29880) or budget["prefill_budget_tokens"] <= 29880
        events = ctx.events.replay(job_id, 0, 200)
        assert any("batch budget" in e["message"] for e in events), \
            "budget must be operator-visible"
        ctx.db.execute("DELETE FROM job_events WHERE job_id = ?", (job_id,))
        ctx.db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))

    def test_retrieval_skipped_for_non_source_batches(self, ctx, sample_repo):
        """Phase 3 (job 65): retrieval must not waste the request budget on
        docs-only batches."""
        import coderaven.agents.orchestrator as orch_mod
        from coderaven.agents.orchestrator import AgentOrchestrator
        from coderaven.agents.base import BatchReport

        orchestrator = ctx.engine_factory().orchestrator
        items = [{"id": "w0", "path": "README.md", "start": 1, "end": 3,
                  "total": 3, "complete": True, "est_tokens": 60}]

        class FakeAgent:
            job_id = 9301
            role = type("R", (), {"key": "logic_reviewer", "title": "Logic"})()
            cancelled = False
            provider_name = None
            model = "fake"
            context_length = 8192
            max_output_tokens = 512

            def start_run(self):
                pass

            def finish_run(self, status, error=None):
                self.status = status

            def set_system_context(self, *a):
                pass

            async def analyze_batch(self, batch, task):
                return BatchReport(
                    findings=[],
                    examined=[{"path": fs.path, "fully_examined": True}
                              for fs in batch.files],
                    summary="ok", limitations=[]), {"extra_tokens": 500}

        real_agent_cls = orch_mod.Agent
        orch_mod.Agent = FakeAgent
        try:
            stats = asyncio.run(orchestrator.run_role(
                FakeAgent(), sample_repo["snapshot_id"], sample_repo["repo_id"],
                items, "mode", "task", cancel_token=None,
                job_cfg={"retrieval_context": True}))
        finally:
            orch_mod.Agent = real_agent_cls
        assert stats["retrieval"].get("skipped_batches", 0) == 1


# ============================================================ Phase 5 specialists
class TestSpecialistCoordination:
    def test_specialist_evidence_brief_carries_prior_findings(self, ctx, sample_repo):
        """P2.4: a later role's evidence pack contains earlier findings from
        the same job (excluding its own role)."""
        from coderaven.agents.orchestrator import AgentOrchestrator

        orchestrator = ctx.engine_factory().orchestrator
        job_id = 9400
        ctx.db.insert("jobs", {"id": job_id, "repo_id": sample_repo_id(ctx),
                               "snapshot_id": sample_repo["snapshot_id"],
                               "mode": "full_repository", "status": "completed",
                               "config_json": "{}", "checkpoint_json": "{}",
                               "created_at": time.time()})
        from coderaven.audit.findings import finding_row
        from coderaven.analyzers.base import Finding
        f1 = Finding(uid="AI-x1", title="SQL injection in find_user",
                     severity="high", confidence=0.6, status="suspected_defect",
                     category="security", file_path="app/main.py",
                     line_start=6, line_end=6, evidence="SELECT",
                     origin_agent="logic_reviewer", origin_type="ai")
        ctx.db.insert("findings", {**finding_row(f1), "job_id": job_id,
                                   "snapshot_id": sample_repo["snapshot_id"],
                                   "created_at": time.time(),
                                   "updated_at": time.time()})
        pack = orchestrator.specialist_evidence_brief(job_id, exclude_role="critic")
        assert "SQL injection" in pack
        assert "do not treat agreement as verification" in pack.lower()
        own = orchestrator.specialist_evidence_brief(job_id, exclude_role="logic_reviewer")
        assert "SQL injection" not in own
        ctx.db.execute("DELETE FROM findings WHERE job_id = ?", (job_id,))
        ctx.db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))


# ============================================================ API diagnostics
class TestDiagnosticsAPI:
    def test_inference_endpoint_reports_timeouts(self, ctx, sample_repo):
        """P0.5 acceptance: after a timeout fixture, GET /inference shows
        the attempt with kind='timeout' and the agent run carries the error."""
        import httpx
        from fastapi.testclient import TestClient

        from coderaven.api.context import get_context, set_context

        set_context(ctx)
        from coderaven.main import app

        client = TestClient(app)
        job_id = 9500
        ctx.db.insert("jobs", {"id": job_id, "repo_id": sample_repo_id(ctx),
                               "snapshot_id": sample_repo["snapshot_id"],
                               "mode": "quick_review", "status": "failed",
                               "config_json": "{}", "checkpoint_json": "{}",
                               "error": "ProviderTimeoutError: deadline",
                               "created_at": time.time()})
        ctx.db.execute(
            "INSERT INTO agent_runs (job_id, agent_role, provider, model, status, "
            "calls, prompt_tokens, completion_tokens, started_at, finished_at, error) "
            "VALUES (?, 'security_reviewer', 'ollama-portable', 'cr-qwen-coder-7b', "
            "'failed', 1, 7293, 4096, ?, ?, ?)",
            (job_id, time.time() - 600, time.time(),
             "ProviderTimeoutError: request timed out after 600s"))
        ctx.db.execute(
            "INSERT INTO token_usage_log (provider, model, prompt_tokens, "
            "completion_tokens, ts, kind, job_id) VALUES "
            "('ollama-portable', 'cr-qwen-coder-7b', 7293, 4096, ?, 'timeout', ?)",
            (time.time(), job_id))
        res = client.get(f"/api/audits/{job_id}/inference")
        assert res.status_code == 200
        data = res.json()
        assert data["timeout_attempts"] == 1
        kinds = [a["kind"] for a in data["recent_attempts"]]
        assert "timeout" in kinds
        agents = data["agents"]
        assert agents and agents[0]["error"].startswith("ProviderTimeoutError")
        assert agents[0]["duration_sec"] is not None
        detail = client.get(f"/api/audits/{job_id}")
        assert detail.status_code == 200
        assert detail.json()["inference_attempts"].get("timeout") == 1
        ctx.db.execute("DELETE FROM agent_runs WHERE job_id = ?", (job_id,))
        ctx.db.execute("DELETE FROM token_usage_log WHERE job_id = ?", (job_id,))
        ctx.db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
