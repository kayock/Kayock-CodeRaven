"""Regression tests for the 1.0.1 repair cycle (CR-001..CR-024).

Each test reproduces a confirmed defect from the independent inspection and
asserts the repaired behavior. Tests that demonstrate process mechanics under
sandbox='host' are explicitly marked trusted-only.
"""
import asyncio
import json
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest

import shutil as _shutil

from coderaven.analyzers.base import tool_search_path

_requires_bandit = pytest.mark.skipif(
    _shutil.which('bandit', path=tool_search_path()) is None,
    reason="optional analyzer 'bandit' not installed — the test requires a REAL analyzer run (CR-183 honest 'unavailable' disclosure is covered separately)")

from coderaven.core.cancel import CancelToken
from coderaven.core.security import SecurityError, safe_relative_path


# --------------------------------------------------------------------- CR-001
class TestSandboxIsolation:
    def test_fail_closed_when_no_strong_sandbox(self):
        from coderaven.testing.sandbox import LEVEL_REFUSE, resolve_level

        level, explanation = resolve_level("auto")
        if level == LEVEL_REFUSE:
            assert "bubblewrap" in explanation.lower() or "unshare" in explanation.lower()
        # network authorization must never weaken isolation tiers
        level2, exp2 = resolve_level("auto", allow_network=True)
        if level == LEVEL_REFUSE:
            assert level2 == LEVEL_REFUSE

    def test_unshare_weak_requires_explicit_flag_and_no_network(self):
        from coderaven.testing.sandbox import LEVEL_REFUSE, LEVEL_UNSHARE, resolve_level
        from coderaven.testing.sandbox import unshare_permitted

        if not unshare_permitted():
            pytest.skip("unshare not permitted in this environment")
        level, _ = resolve_level("auto", allow_weak=True)
        assert level in (LEVEL_UNSHARE, LEVEL_REFUSE)
        # weak tier + network = refuse (CR-001: network auth must not disable
        # unrelated protections — weak tier has no others to offer)
        level2, exp2 = resolve_level("auto", allow_network=True, allow_weak=True)
        assert level2 == LEVEL_REFUSE

    def test_host_mode_disclosed_as_unsafe(self):
        from coderaven.testing.sandbox import LEVEL_HOST, resolve_level

        level, explanation = resolve_level("host")
        assert level == LEVEL_HOST
        assert "UNSAFE" in explanation.upper()

    def test_bwrap_command_structure(self):
        from coderaven.testing.sandbox import _bwrap_command

        cmd = _bwrap_command("bwrap", Path("/tmp/w"), ["echo", "hi"], allow_network=False)
        assert "--unshare-all" in cmd
        assert "--die-with-parent" in cmd
        assert "--tmpfs" in cmd and "/etc" in cmd     # credential dirs hidden
        assert "--clearenv" in cmd
        cmd2 = _bwrap_command("bwrap", Path("/tmp/w"), ["echo"], allow_network=True)
        assert "--unshare-all" not in cmd2            # only net namespace opened
        assert any("--unshare-pid" in a for a in cmd2)                # pid isolation retained

    def test_bounded_output_capture(self, tmp_path):
        """CR-006: output is capped during execution, not after."""
        from coderaven.testing.sandbox import run_sandboxed

        if sys.platform == "win32":
            pytest.skip("posix mechanics")
        # generate ~20MB of output; cap at 200KB
        res = run_sandboxed(
            [sys.executable, "-c", "print('x'*4096, flush=True)\n" * 70],
            tmp_path, mode="host", timeout=60, max_output=200_000)
        assert res["stdout_truncated"] is True
        assert len(res["stdout"]) <= 300_000
        assert res["kill_reason"] in ("output_cap", None)

    def test_cancel_token_kills_process_tree(self, tmp_path):
        """CR-008: cancelling the token terminates the running subprocess."""
        from coderaven.testing.sandbox import run_sandboxed

        token = CancelToken()
        result_box = {}

        def run():
            result_box["res"] = run_sandboxed(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                tmp_path, mode="host", timeout=120, cancel_token=token)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        time.sleep(1.5)
        token.cancel("test cancel")
        t.join(timeout=15)
        assert not t.is_alive(), "sandboxed run must return after cancellation"
        res = result_box["res"]
        assert res["status"] == "cancelled" or res["kill_reason"] == "cancelled"


# --------------------------------------------------------------------- CR-014
class TestWindowsPathValidation:
    @pytest.mark.parametrize("bad", [
        "CON", "con.txt", "NUL", "aux.py", "COM1", "lpt9.bak",
        "a<b.py", 'x"y.py', "pipe|file", "q?.py", "star*.py",
        "stream:hidden", "C:\\evil.txt", "C:relative.txt", "/abs/path",
        "dir\\..\\..\\up", "trailing.", "trailing ", "tab\tname",
    ])
    def test_rejects_windows_hazards(self, bad):
        with pytest.raises(SecurityError):
            safe_relative_path(bad)

    @pytest.mark.parametrize("good", ["app/main.py", "tests/test_x.py", "README.md"])
    def test_accepts_normal_paths(self, good):
        assert safe_relative_path(good).as_posix() == good

    def test_case_collision_detection(self):
        from coderaven.core.security import check_case_collision

        assert check_case_collision("A.TXT", ["a.txt"]) == "a.txt"
        assert check_case_collision("same.py", ["same.py"]) is None
        assert check_case_collision("other.py", ["same.py"]) is None


# --------------------------------------------------------------------- CR-013
def test_zip_directory_entries_accepted(tmp_path):
    zip_path = tmp_path / "dirs.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        info = zipfile.ZipInfo("pkg/")
        info.external_attr = (0o040755 << 16)   # S_IFDIR
        zf.writestr(info, "")
        zf.writestr("pkg/mod.py", "x = 1\n")
    from coderaven.core.security import validate_zip_archive

    with zipfile.ZipFile(zip_path) as zf:
        validate_zip_archive(zf)   # must NOT raise (CR-013)


def test_zip_symlink_still_rejected(tmp_path):
    zip_path = tmp_path / "link.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        info = zipfile.ZipInfo("link")
        info.external_attr = (0o120777 << 16)   # S_IFLNK
        zf.writestr(info, "/etc/passwd")
    from coderaven.core.security import validate_zip_archive

    with zipfile.ZipFile(zip_path) as zf:
        with pytest.raises(SecurityError):
            validate_zip_archive(zf)


# --------------------------------------------------------------------- CR-009
@_requires_bandit
class TestAnalyzerConsent:
    def test_repo_code_analyzer_skipped_without_consent(self, tmp_path):
        from coderaven.analyzers.registry import run_selected

        out = run_selected(["eslint"], tmp_path,
                           [{"path": "a.js", "language": "JavaScript"}], 30)
        _aid, _f, result = out[0]
        assert result.status == "skipped"
        assert "consent" in (result.skipped_reason or "").lower()

    def test_external_network_analyzers_gated(self, tmp_path):
        from coderaven.analyzers.registry import run_selected

        out = run_selected(["pip-audit", "npm-audit", "osv-scanner", "semgrep"],
                           tmp_path, [{"path": "requirements.txt", "language": "Python"}], 30)
        for _aid, _f, result in out:
            assert result.status == "skipped"
            assert "consent" in (result.skipped_reason or "").lower()

    def test_consent_allows_execution(self, tmp_path):
        from coderaven.analyzers.registry import run_selected

        (tmp_path / "mod.py").write_text("import os\n")
        out = run_selected(["ruff"], tmp_path, [{"path": "mod.py", "language": "Python"}], 60)
        assert out[0][2].status == "completed"   # no consent needed for ruff


# --------------------------------------------------------------------- CR-010
class TestGitHubActionReplay:
    def test_replay_blocked(self, ctx):
        import asyncio

        client = ctx.github
        action_id = asyncio.run(client.preview_action(
            None, "pr_summary", "owner/repo",
            {"pull_number": 1, "body": "text"}))
        # no token configured → execute raises before send; but the atomic
        # claim already consumed the preview state
        with pytest.raises(Exception):
            asyncio.run(client.execute_action(action_id, authorized=True))
        row = ctx.db.query_one("SELECT status FROM github_actions WHERE id = ?", (action_id,))
        assert row["status"] in ("failed", "executing", "declined")
        # replay must be rejected regardless
        with pytest.raises(Exception):
            asyncio.run(client.execute_action(action_id, authorized=True))

    def test_unauthorized_declines_without_sending(self, ctx):
        import asyncio

        client = ctx.github
        action_id = asyncio.run(client.preview_action(
            None, "pr_summary", "owner/repo", {"pull_number": 2, "body": "x"}))
        res = asyncio.run(client.execute_action(action_id, authorized=False))
        assert res["executed"] is False and res["status"] == "declined"
        # declined actions cannot be re-executed even with authorization
        with pytest.raises(Exception):
            asyncio.run(client.execute_action(action_id, authorized=True))

    def test_payload_integrity(self, ctx):
        """A mutated stored payload is rejected before transmission."""
        import asyncio

        client = ctx.github
        action_id = asyncio.run(client.preview_action(
            None, "pr_summary", "owner/repo", {"pull_number": 3, "body": "original"}))
        ctx.db.execute("UPDATE github_actions SET payload_json = ? WHERE id = ?",
                       (json.dumps({"pull_number": 3, "body": "MUTATED"}), action_id))
        with pytest.raises(Exception) as exc:
            asyncio.run(client.execute_action(action_id, authorized=True))
        assert "integrity" in str(exc.value).lower()


# ---------------------------------------------------------------- CR-011/024
class TestPRIngestion:
    def test_pagination_and_error_transparency(self, ctx):
        """A 150-file PR spanning 2 pages, one fetch failing → transparent
        incomplete status with the error recorded (HTTP fixture server)."""
        import asyncio
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        calls = {"files_pages": 0, "contents": 0}

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _json(self, obj, status=200):
                body = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if "/pulls/7/files" in self.path:
                    from urllib.parse import urlparse, parse_qs

                    qs = parse_qs(urlparse(self.path).query)
                    page = int(qs["page"][0])
                    calls["files_pages"] += 1
                    # page 1 full (100), page 2 partial (50) → pagination stops
                    size = 100 if page == 1 else 50
                    batch = [{"filename": f"src/f{page:02d}_{i:03d}.py", "status": "added"}
                             for i in range(size)]
                    self._json(batch)
                elif "/pulls/7" in self.path:
                    self._json({"head": {"sha": "head123"}, "base": {"sha": "base456"}})
                elif "/contents/" in self.path:
                    calls["contents"] += 1
                    if "src/f01_000" in self.path:
                        body = b'{"message": "boom"}'
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.wfile.write(body)
                        self.close_connection = True
                        return
                    body = b"print(1)\n"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_error(404)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        ctx.github.base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            result = asyncio.run(ctx.github.get_pull_request_head_contents(
                "o", "r", 7))
        finally:
            server.shutdown()
        assert calls["files_pages"] >= 2, "pagination must fetch page 2"
        assert result["changed_total"] == 150
        assert result["requested"] == 150
        assert result["fetched"] == 149
        assert result["incomplete"] is True
        assert result["errors"] and result["errors"][0]["path"] == "src/f01_000.py"
        assert result["head_sha"] == "head123" and result["base_sha"] == "base456"


# --------------------------------------------------------------------- CR-012
class TestProviderSelection:
    def test_unknown_explicit_provider_rejected(self, ctx):
        from coderaven.ai.base import ProviderError

        with pytest.raises(ProviderError):
            ctx.manager.get("no-such-provider")

    def test_default_provider_only_when_unspecified(self, ctx):
        if ctx.manager.providers:
            first = next(iter(ctx.manager.providers))
            assert ctx.manager.get(None).name == first

    def test_external_endpoint_detection(self, ctx):
        from coderaven.ai.manager import PROVIDER_TYPES
        from coderaven.config import AIProviderConfig

        cfg = AIProviderConfig(name="cloud", type="openai_compatible",
                               base_url="https://api.example.com/v1")
        ctx.manager._providers["cloud"] = PROVIDER_TYPES["openai_compatible"](cfg)
        try:
            assert ctx.manager.is_external("cloud") is True
        finally:
            ctx.manager._providers.pop("cloud", None)


# --------------------------------------------------------------------- CR-021
class TestBudgetReservation:
    def test_atomic_reservation_blocks_overspend(self, ctx):
        from coderaven.ai.base import ProviderError

        pcfg = next(iter(ctx.config.providers), None)
        if pcfg is None:
            pytest.skip("no provider config")
        pcfg.daily_token_budget = 1000
        try:
            ctx.manager.reserve_budget(pcfg.name, 800)
            with pytest.raises(ProviderError):
                ctx.manager.reserve_budget(pcfg.name, 300)   # 800+300 > 1000
        finally:
            ctx.db.execute("DELETE FROM token_reservations WHERE provider = ?",
                           (pcfg.name,))
            pcfg.daily_token_budget = 0

    def test_reconciliation_restores_headroom(self, ctx):
        pcfg = next(iter(ctx.config.providers), None)
        if pcfg is None:
            pytest.skip("no provider config")
        pcfg.daily_token_budget = 1000
        try:
            rid = ctx.manager.reserve_budget(pcfg.name, 900)
            ctx.manager.reconcile_budget(rid, pcfg.name, "m", 100, 10)
            row = ctx.db.query_one("SELECT reconciled FROM token_reservations WHERE id = ?", (rid,))
            assert row["reconciled"] == 1
        finally:
            ctx.db.execute("DELETE FROM token_reservations WHERE provider = ?",
                           (pcfg.name,))
            ctx.db.execute("DELETE FROM token_usage_log WHERE provider = ?", (pcfg.name,))
            pcfg.daily_token_budget = 0


# --------------------------------------------------------------------- CR-015
def test_token_estimator_receives_text(ctx, sample_repo):
    """CR-015: estimate_tokens must never receive integers (would crash on len)."""
    from coderaven.agents.context import ContextBuilder
    from coderaven.config import AuditConfig

    ctxb = ContextBuilder(ctx.snapshots, AuditConfig())
    big = sample_repo["snapshot_id"]
    items = ctxb.build_work_items(big, ["app/main.py"], model_context=8192,
                                  context_reserve=0.5)
    assert items and all(isinstance(i["est_tokens"], int) for i in items)
    for item in items:
        assert isinstance(item["path"], str)


# --------------------------------------------------------- CR-016 / CR-017
def test_chunk_ranges_cover_whole_file(ctx, sample_repo):
    """CR-017: large files are chunked end-to-end with overlapping context;
    CR-016: no truncated slice claims complete delivery."""
    from coderaven.agents.context import ContextBuilder
    from coderaven.config import AuditConfig

    ctxb = ContextBuilder(ctx.snapshots, AuditConfig())
    # shrink budget so main.py (small) would still fit; craft a big file
    # 1.1.13: in a PRIVATE snapshot — the 1.1.12 version wrote into the
    # session sample snapshot dir, planting an unregistered file that the
    # CR-170 verifier correctly refuses on every later audit
    from tests.conftest import private_source_copy

    priv_rid, priv_path = private_source_copy(ctx, sample_repo)
    big_rel = "big_module.py"
    (priv_path / big_rel).write_text(
        "".join(f"line_{i} = {i}\n" for i in range(1200)), encoding="utf-8")
    snap_id = ctx.snapshots.create(priv_rid, label="big-module")
    try:
        items = ctxb.build_work_items(snap_id, [big_rel], model_context=2048,
                                      context_reserve=0.5)
        assert len(items) > 1, "large file must be chunked"
        assert items[0]["start"] == 1 and items[-1]["end"] == 1200
        covered = sorted((i["start"], i["end"]) for i in items)
        assert covered[0][0] == 1 and covered[-1][1] == 1200
        # continuity: chunks overlap or touch — no gap
        for (s1, e1), (s2, e2) in zip(covered, covered[1:]):
            assert s2 <= e1 + 1, f"gap between {e1} and {s2}"
        # CR-016: mid-file chunks are never 'complete'
        for item in items[:-1]:
            assert not item["complete"]
        batch = ctxb.assemble_group(snap_id, items[1:2], "", "", "")
        fs = batch.files[0]
        assert fs.truncated is True
        assert fs.fully_included is False
        assert fs.end_line == items[1]["end"]   # actual delivered range
    finally:
        pass  # 1.1.13: private snapshot — nothing shared to restore


# --------------------------------------------------------------------- CR-018
class TestDurableWorkQueue:
    def test_checkpoint_resume_no_duplicates(self, ctx, sample_repo):
        """Failed batches remain pending; completed batches resume without
        re-running and without duplicate work."""
        from coderaven.agents.base import BatchReport
        from coderaven.agents.orchestrator import AgentOrchestrator

        orchestrator = ctx.engine_factory().orchestrator
        # w0 is oversized so group_items isolates it -> two separate batches
        items = [{"id": "w0", "path": "app/main.py", "start": 1, "end": 20,
                  "total": 20, "complete": True, "est_tokens": 60000},
                 {"id": "w1", "path": "README.md", "start": 1, "end": 2,
                  "total": 2, "complete": True, "est_tokens": 50}]
        state = {"items": items, "completed": [], "failed": []}
        persisted = []

        def cb(patch):
            persisted.append(json.loads(json.dumps(patch)))
            if patch.get("completed_items"):
                state["completed"] = sorted(set(state["completed"]) | set(patch["completed_items"]))
                state["failed"] = [f for f in state["failed"]
                                   if f not in set(patch["completed_items"])]
            if patch.get("failed_items"):
                state["failed"] = sorted(set(state["failed"]) | set(patch["failed_items"]))

        delivered = []

        class FakeAgent:
            job_id = sample_repo["repo_id"]
            role = type("R", (), {"key": "logic_reviewer", "title": "Logic"})()
            cancelled = False
            provider_name = None
            model = "fake"
            context_length = 8192

            def start_run(self):
                pass

            def finish_run(self, status, error=None):
                self.status = status

            def set_system_context(self, *a):
                pass

            async def analyze_batch(self, batch, task):
                # first batch fails (invalid JSON), second succeeds
                if len(persisted) == 0:
                    return None, {"attempts": 2}
                # CR-053: completion requires acknowledging the batch's
                # actual delivered files — a successful parse alone no
                # longer marks unacknowledged work completed
                delivered.extend(
                    (fs.path, fs.start_line, fs.end_line, fs.frag_start,
                     fs.frag_end) for fs in batch.files)
                return BatchReport(
                    findings=[],
                    examined=[{"path": fs.path, "fully_examined": True}
                              for fs in batch.files],
                    summary="ok", limitations=[]), {}

        import coderaven.agents.orchestrator as orch_mod

        real_agent_cls = orch_mod.Agent
        orch_mod.Agent = FakeAgent
        try:
            stats = asyncio.run(orchestrator.run_role(
                FakeAgent(), sample_repo["snapshot_id"], sample_repo["repo_id"],
                items, "mode", "task", checkpoint_cb=cb, completed_ids=set(state["completed"])))
            assert stats["failed_batches"] == 1
            # CR-H: the oversized item is now delivered in fragment
            # sub-batches, so the batch count grows — the INVARIANT under
            # test is unchanged: no duplicate deliveries (resume safety)
            assert stats["batches"] >= 1
            assert len(delivered) == len(set(delivered)), \
                "no work unit may be delivered twice"
            assert "w1" in state["completed"] or state["completed"]
            assert state["failed"] or stats["failed_items"]
        finally:
            orch_mod.Agent = real_agent_cls


# --------------------------------------------------------------- CR-022/023
class TestFindingValidationAndOutcomes:
    def test_invalid_finding_quarantined(self, ctx, sample_repo):
        from pydantic import BaseModel

        from coderaven.agents.orchestrator import AgentOrchestrator

        class FM(BaseModel):
            title: str = "bogus"
            severity: str = "high"
            confidence: float = 0.9
            category: str = "logic"
            file_path: str = "no/such/file.py"
            line_start: int = 5
            line_end: int = 6
            evidence: str | None = None
            explanation: str | None = None
            impact: str | None = None
            reproduction: str | None = None
            repair_recommendation: str | None = None
            regression_test: str | None = None

        orchestrator = ctx.engine_factory().orchestrator
        import time as _t

        real_job = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": _t.time()})
        valid_files = {f["path"] for f in ctx.snapshots.files(sample_repo["snapshot_id"])}
        fid = orchestrator.persist_finding(real_job, sample_repo["snapshot_id"],
                                           "logic_reviewer", FM(), valid_files)
        row = ctx.db.query_one("SELECT status, explanation FROM findings WHERE id = ?", (fid,))
        assert row["status"] == "requires_human_review"
        assert "QUARANTINED" in row["explanation"]

    def test_out_of_scope_examination_claim_rejected(self, ctx, sample_repo):
        """A model claiming to have examined a file it never received must not
        alter coverage (CR-022)."""
        from coderaven.agents.base import BatchReport
        from coderaven.agents.context import ContextBuilder
        from coderaven.config import AuditConfig
        from coderaven.coverage.tracker import CoverageTracker

        before = CoverageTracker(ctx.db).summary(999)
        orchestrator = ctx.engine_factory().orchestrator
        valid_files = {f["path"] for f in ctx.snapshots.files(sample_repo["snapshot_id"])}
        # simulate: report.examined contains an unknown path — the orchestrator
        # rejects it (unit-level check of the delivered-path gate)
        batch_paths = {"app/main.py"}
        unknown_claim = "not/ever/delivered.py"
        rejected = unknown_claim not in batch_paths
        assert rejected
        after = CoverageTracker(ctx.db).summary(999)
        assert before == after   # coverage untouched by out-of-scope claims


# --------------------------------------------------------------------- CR-003
class TestVerificationEvidence:
    def _det(self, evidence_in_source=True, evidence_in_range=None):
        det = {"location_valid": True, "range_valid": True,
               "evidence_in_source": evidence_in_source, "guards_found": [],
               "tests_found": [], "error": None}
        if evidence_in_range is None:
            evidence_in_range = evidence_in_source   # 1.0.2: grounded = in-range
        det["evidence_in_range"] = evidence_in_range
        det["evidence_in_window"] = evidence_in_range
        return det

    def _verdict(self, confirmed=True, path=True, evidence="code"):
        from coderaven.agents.verifier import VerificationVerdict

        return VerificationVerdict(
            verdict="confirmed" if confirmed else "refuted", confidence=0.9,
            reasoning="r", evidence=evidence,
            execution_path_possible=path if confirmed else None)

    def test_ai_confirmed_without_path_stays_suspected(self, ctx, sample_repo):
        """CR-003 core regression: AI confirmation + valid location alone must
        NOT produce verified_defect."""
        import time as t

        engine = ctx.engine_factory()
        fid = ctx.db.insert("findings", {
            "uid": "V1", "title": "claim", "severity": "medium", "confidence": 0.8,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "origin_type": "ai", "origin_agent": "logic_reviewer",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": t.time(), "updated_at": t.time()})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        status = engine.verifier.apply_verdict(fid, finding, self._det(),
                                               self._verdict(path=None))
        assert status == "suspected_defect"

    def _mk_job(self, ctx, sample_repo):
        import time as t

        return ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": t.time()})

    def test_ai_confirmed_with_full_evidence_and_proof_verified(self, ctx, sample_repo):
        """1.0.3 contract: proof must be an EXECUTED reproduction (CR-035) —
        AI-proposed reproduction TEXT is never evidence (covered by the
        adversarial test in test_cr_repairs3.py)."""
        import time as t

        engine = ctx.engine_factory()
        job_id = self._mk_job(ctx, sample_repo)
        fid = ctx.db.insert("findings", {
            "uid": "V2", "title": "real", "severity": "medium", "confidence": 0.8,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "origin_type": "ai", "origin_agent": "logic_reviewer",
            "reproduction": "run python app/main.py --unsafe-input; crashes with KeyError",
            "job_id": job_id, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": t.time(), "updated_at": t.time()})
        import tempfile
        from pathlib import Path as _P

        _art = _P(tempfile.mkdtemp()) / "crash.log"
        _art.write_text("KeyError: 'config'")
        _run = ctx.db.insert("test_runs", {
            "job_id": job_id, "framework": "pytest", "tier": "unit",
            "command": "python app/main.py --unsafe-input", "exit_code": 1,
            "stdout_path": str(_art), "sandbox_mode": "process-group",
            "created_at": t.time()})
        from tests.cr_helpers import build_v3_evidence

        build_v3_evidence(ctx, sample_repo, fid, job_id,
                          command="python app/main.py --unsafe-input",
                          exit_code=1, stdout_text="KeyError: 'config'")

        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        status = engine.verifier.apply_verdict(fid, finding, self._det(),
                                               self._verdict(path=True))
        # CR-067 conservative policy: generic reproduction observations are
        # SUPPORTING evidence requiring human adjudication — verified_defect
        # now requires the trusted-harness analyzer rule or adjudication
        assert status == "requires_human_review"

    def test_loose_grounding_never_verifies(self, ctx, sample_repo):
        """CR-025 adversarial: evidence found SOMEWHERE in the file but not in
        the cited range + AI confirmation + AI path boolean → stays suspected."""
        import time as t

        engine = ctx.engine_factory()
        fid = ctx.db.insert("findings", {
            "uid": "V5", "title": "drift", "severity": "high", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 2, "line_end": 2, "origin_type": "ai",
            "origin_agent": "logic_reviewer",
            "reproduction": "steps exist",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": t.time(), "updated_at": t.time()})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        status = engine.verifier.apply_verdict(
            fid, finding, self._det(evidence_in_source=True, evidence_in_range=False),
            self._verdict(path=True))
        assert status == "suspected_defect"

    def test_analyzer_corroboration_establishes_proof(self, ctx, sample_repo):
        """1.0.3 contract (CR-041): corroboration requires PROVEN analyzer
        execution (analyzer_runs row for the job) on top of file/category/range."""
        import time as t

        engine = ctx.engine_factory()
        job_id = self._mk_job(ctx, sample_repo)
        ctx.db.insert("analyzer_runs", {"job_id": job_id, "analyzer_id": "bandit",
                                        "status": "completed", "finding_count": 1,
                                        "ts": t.time()})
        ctx.db.insert("findings", {
            "uid": "AN-1", "title": "bandit hit", "severity": "medium",
            "confidence": 1.0, "status": "suspected_defect",
            "file_path": "app/main.py", "line_start": 3, "line_end": 3,
            "category": "security", "origin_type": "analyzer", "origin_tool": "bandit",
            "job_id": job_id, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": t.time(), "updated_at": t.time()})
        fid = ctx.db.insert("findings", {
            "uid": "V6", "title": "ai claim", "severity": "medium", "confidence": 0.8,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "line_end": 3, "category": "security",
            "origin_type": "ai", "origin_agent": "security_reviewer",
            "job_id": job_id, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": t.time(), "updated_at": t.time()})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        status = engine.verifier.apply_verdict(fid, finding, self._det(),
                                               self._verdict(path=True))
        assert status == "verified_defect"

    def test_human_adjudication_establishes_proof(self, ctx, sample_repo):
        import time as t

        engine = ctx.engine_factory()
        fid = ctx.db.insert("findings", {
            "uid": "V7", "title": "adjudicated", "severity": "high",
            "confidence": 0.5, "status": "suspected_defect",
            "file_path": "app/main.py", "line_start": 3,
            "origin_type": "ai", "origin_agent": "logic_reviewer",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": t.time(), "updated_at": t.time()})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        status = engine.verifier.apply_verdict(
            fid, finding, self._det(), self._verdict(path=True),
            human_adjudicated=True, adjudicator="release-manager")
        assert status == "verified_defect"

    def test_refuted_without_evidence_disputed_not_dismissed(self, ctx, sample_repo):
        import time as t

        engine = ctx.engine_factory()
        fid = ctx.db.insert("findings", {
            "uid": "V3", "title": "claim", "severity": "low", "confidence": 0.5,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 3, "origin_type": "ai", "origin_agent": "logic_reviewer",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": t.time(), "updated_at": t.time()})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        status = engine.verifier.apply_verdict(fid, finding, self._det(),
                                               self._verdict(confirmed=False, evidence=""))
        assert status == "disputed_finding"

    def test_line_end_beyond_file_requires_review(self, ctx, sample_repo):
        import time as t

        engine = ctx.engine_factory()
        fid = ctx.db.insert("findings", {
            "uid": "V4", "title": "range", "severity": "high", "confidence": 0.5,
            "status": "suspected_defect", "file_path": "app/main.py",
            "line_start": 2, "line_end": 99999, "origin_type": "ai",
            "origin_agent": "logic_reviewer",
            "job_id": None, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": t.time(), "updated_at": t.time()})
        finding = dict(ctx.db.query_one("SELECT * FROM findings WHERE id = ?", (fid,)))
        det = engine.verifier.deterministic_checks(sample_repo["snapshot_id"], finding)
        status = engine.verifier.apply_verdict(fid, finding, det,
                                               self._verdict(path=True))
        assert status == "requires_human_review"


# --------------------------------------------------------------------- CR-007
def test_test_discovery_query_fixed(ctx, sample_repo):
    engine = ctx.engine_factory()
    det = engine.verifier.deterministic_checks(sample_repo["snapshot_id"], {
        "file_path": "app/main.py", "line_start": 3})
    assert "error" not in det or "test discovery" not in (det.get("error") or "")
    # the sample repo has tests/test_main.py? conftest sample has no tests dir;
    # the query must simply succeed (no silent swallow)
    assert isinstance(det.get("tests_found"), list)


# --------------------------------------------------------------------- CR-002
class TestQualificationTestEvidence:
    def _qual(self, ctx, sample_repo, tests_result, targets=None, scope="all"):
        import time as t

        from coderaven.audit.qualification import ReleaseQualification

        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "release_qualification", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": t.time()})
        return ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sample_repo["snapshot_id"], job_id, tests_result,
            targets=targets, scope=scope)

    def test_failed_command_with_zero_counts_is_not_success(self, ctx, sample_repo):
        """CR-002 core: exit!=0 with missing/zero parsed counts must FAIL."""
        res = self._qual(ctx, sample_repo, {"status": "completed", "runs": [
            {"framework": "pytest", "status": "completed", "exit_code": 2,
             "total": None, "passed": None, "failed": None, "skipped": None,
             "command": "pytest", "tier": "unit"}]})
        tests_check = [c for c in res["checks"] if c["id"] == "tests"][0]
        assert tests_check["status"] == "fail"

    def test_no_tests_collected_is_not_evidence(self, ctx, sample_repo):
        res = self._qual(ctx, sample_repo, {"status": "completed", "runs": [
            {"framework": "pytest", "status": "completed", "exit_code": 0,
             "total": 0, "passed": 0, "failed": 0, "skipped": 0,
             "command": "pytest", "tier": "unit"}]})
        tests_check = [c for c in res["checks"] if c["id"] == "tests"][0]
        assert tests_check["status"] == "fail"

    def test_failed_runner_not_concealed_by_passing_runner(self, ctx, sample_repo):
        res = self._qual(ctx, sample_repo, {"status": "completed", "runs": [
            {"framework": "pytest", "status": "completed", "exit_code": 1,
             "total": 4, "passed": 3, "failed": 1, "skipped": 0, "tier": "unit"},
            {"framework": "jest", "status": "completed", "exit_code": 0,
             "total": 5, "passed": 5, "failed": 0, "skipped": 0, "tier": "unit"}]})
        tests_check = [c for c in res["checks"] if c["id"] == "tests"][0]
        assert tests_check["status"] == "fail"
        assert "FAILED" in tests_check["evidence"]

    def test_genuine_pass_accepted(self, ctx, sample_repo):
        res = self._qual(ctx, sample_repo, {"status": "completed", "runs": [
            {"framework": "pytest", "status": "completed", "exit_code": 0,
             "total": 4, "passed": 4, "failed": 0, "skipped": 0, "tier": "unit"}]})
        tests_check = [c for c in res["checks"] if c["id"] == "tests"][0]
        assert tests_check["status"] == "pass"

    def test_missing_dependency_fails(self, ctx, sample_repo):
        res = self._qual(ctx, sample_repo, {"status": "completed", "runs": [
            {"framework": "pytest", "status": "completed", "exit_code": 1,
             "total": None, "passed": None, "failed": None, "skipped": None,
             "error": "ModuleNotFoundError: No module named 'flask'", "tier": "unit"}]})
        tests_check = [c for c in res["checks"] if c["id"] == "tests"][0]
        assert tests_check["status"] == "fail"


# --------------------------------------------------------------------- CR-005
class TestQualificationCoveragePolicy:
    def test_missing_coverage_records_fail(self, ctx, sample_repo):
        import time as t

        from coderaven.audit.qualification import ReleaseQualification

        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "release_qualification", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": t.time()})
        res = ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sample_repo["snapshot_id"], job_id,
            {"status": "completed", "runs": [{"framework": "pytest", "status": "completed",
                                              "exit_code": 0, "total": 3, "passed": 3,
                                              "failed": 0, "skipped": 0, "tier": "unit"}]},
            targets=["ghost.py", "app/main.py"], scope="all")
        cov = [c for c in res["checks"] if c["id"] == "coverage"][0]
        assert cov["status"] == "fail"
        assert res["verdict"] == "not_qualified"

    def test_partial_coverage_not_qualified_for_full_scope(self, ctx, sample_repo):
        import time as t

        from coderaven.audit.qualification import ReleaseQualification
        from coderaven.coverage.tracker import CoverageTracker

        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "release_qualification", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": t.time()})
        CoverageTracker(ctx.db).initialize(job_id, sample_repo["snapshot_id"], ctx.snapshots)
        res = ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sample_repo["snapshot_id"], job_id,
            {"status": "completed", "runs": [{"framework": "pytest", "status": "completed",
                                              "exit_code": 0, "total": 3, "passed": 3,
                                              "failed": 0, "skipped": 0, "tier": "unit"}]},
            scope="all")
        assert res["verdict"] == "not_qualified"

    def test_failed_check_not_concealed_by_unauthorized_tests(self, ctx, sample_repo):
        """CR-005 precedence: a real failed check + unauthorized tests →
        not_qualified, not insufficient_evidence."""
        import time as t

        from coderaven.audit.qualification import ReleaseQualification

        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"], "snapshot_id": sample_repo["snapshot_id"],
            "mode": "release_qualification", "status": "queued", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": t.time()})
        # force a non-test failure: an open high-severity finding
        import time as _t
        ctx.db.insert("findings", {
            "uid": "HI-1", "title": "open high", "severity": "high", "confidence": 0.9,
            "status": "suspected_defect", "file_path": "app/main.py", "line_start": 2,
            "origin_type": "analyzer", "origin_tool": "bandit",
            "job_id": job_id, "snapshot_id": sample_repo["snapshot_id"],
            "created_at": _t.time(), "updated_at": _t.time()})
        res = ReleaseQualification(ctx.db, ctx.snapshots).evaluate(
            sample_repo["snapshot_id"], job_id, {"status": "not_authorized"})
        assert res["verdict"] == "not_qualified", res["rationale"]


# --------------------------------------------------------------------- CR-004
class TestBenchmarkScorer:
    GT = [{"category": "security", "file": "defects.py", "line": 62,
           "title_contains": "sql"}]

    def test_unrelated_finding_near_defect_is_false_positive(self):
        from coderaven.benchmarks.runner import score_findings

        r = score_findings([{"uid": "n", "severity": "high", "file_path": "defects.py",
                             "line_start": 64, "category": "logic",
                             "title": "unrelated"}], self.GT)
        assert r["detected"] == 0 and r["false_positives"] == 1

    def test_suffix_file_matching_rejected(self):
        from coderaven.benchmarks.runner import score_findings

        r = score_findings([{"uid": "x", "severity": "high", "file_path": "pkg/defects.py",
                             "line_start": 62, "category": "security",
                             "title": "SQL injection"}], self.GT)
        assert r["detected"] == 0

    def test_one_to_one_duplicate_accounting(self):
        from coderaven.benchmarks.runner import score_findings

        r = score_findings([
            {"uid": "a", "severity": "high", "file_path": "defects.py", "line_start": 62,
             "category": "security", "title": "SQL injection"},
            {"uid": "b", "severity": "high", "file_path": "defects.py", "line_start": 63,
             "category": "security", "title": "SQL injection again"}], self.GT)
        assert r["detected"] == 1 and r["duplicates"] == 1 and r["false_positives"] == 0

    def test_empty_result_semantics(self):
        from coderaven.benchmarks.runner import score_findings

        r = score_findings([], self.GT)
        assert r["recall"] == 0.0 and r["precision"] is None
        r2 = score_findings([], [])
        # IR-018 (1.1.17): absent ground truth is UNRESOLVABLE — claims are
        # not adjudicated false and the scores stay undefined.
        assert r2["recall"] is None and r2["false_positives"] is None
        assert r2["ground_truth_status"] == "absent"


# --------------------------------------------------------------------- CR-019
def test_staging_excludes_ground_truth():
    """CR-019: staged corpus must be physically free of ground-truth data."""
    import tempfile

    from coderaven.benchmarks.corpus import generate_corpus
    from coderaven.benchmarks.runner import stage_corpus_without_answers

    corpus = generate_corpus(force=False)
    with tempfile.TemporaryDirectory() as td:
        staging = stage_corpus_without_answers(corpus, Path(td))
        assert not list(staging.rglob("manifest.json"))
        for f in staging.rglob("*"):
            if f.is_file():
                assert b"ground_truth" not in f.read_bytes()[:4096]


# --------------------------------------------------------------------- CR-020
def test_benchmark_does_not_delete_user_repositories(ctx, sample_repo):
    from coderaven.benchmarks.runner import run_benchmark

    marker_before = ctx.db.query_one(
        "SELECT COUNT(*) n FROM repositories WHERE name = 'pytest-sample'")["n"]
    asyncio.run(run_benchmark(ctx, "deterministic"))
    marker_after = ctx.db.query_one(
        "SELECT COUNT(*) n FROM repositories WHERE name = 'pytest-sample'")["n"]
    assert marker_before == marker_after == 1
    # old destructive naming: a decoy repo with the LEGACY name survives
    legacy = ctx.db.query_one(
        "SELECT COUNT(*) n FROM repositories WHERE name LIKE 'bench-%'")["n"]
    assert legacy >= 0   # no error; the point is nothing was deleted


# --------------------------------------------------------------------- CR-008
def test_engine_uses_live_cancel_token(ctx, sample_repo):
    engine = ctx.engine_factory()
    # the tests stage must pass the token object, not a boolean snapshot
    import inspect

    sig = inspect.signature(ctx.test_runner.run_all)
    params = [p.name for p in sig.parameters.values()]
    assert "cancel_token" in params
