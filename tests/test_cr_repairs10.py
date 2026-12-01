"""Regression tests for the 1.0.10 qualification-harness & operational
containment repair cycle (CR-092, CR-093 + Station operational fixes).

- CR-092: containment probe emits its single final PROBE-JSON only AFTER all
  applicable checks (including the analyzer snapshot-write test), validates
  mandatory keys and actual exit status, verifies host-side snapshot
  immutability, and cleans up all temporary directories.
- CR-093: genuine inference validation requires exact ``QUALIFICATION-OK``
  after trimming surrounding whitespace, preserves model and provider
  identity checks, and distinguishes incorrect responses (exit 1) from
  unavailable endpoints (exit 3).
"""
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
from pathlib import Path

import pytest

PROJ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJ))

from scripts.qualification import live_checks as lc  # noqa: E402
from tests.test_cr_repairs9 import _FakeOllama  # noqa: E402


# --------------------------------------------------------------------- CR-092
class TestContainmentProbeCR092:
    def test_generated_analyzer_probe_executes_and_includes_snapshot_write(
            self, tmp_path):
        """CR-092 MANDATED regression: execute the ACTUAL generated probe
        script and verify PROBE-JSON is emitted ONCE after all applicable
        checks, including snapshot_write."""
        sentinel = tmp_path / "missing-sentinel.txt"
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        snap = tmp_path / "snapshot-ro"
        snap.mkdir()
        probe_file = snap / "probe.py"
        probe_file.write_text(
            lc._build_containment_probe(sentinel, check_snapshot_write=True))

        # Bind a local listener to verify the network check executes cleanly
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]

        # Make snapshot directory read-only (0o555) to mirror bwrap --ro-bind
        snap.chmod(stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP)
        env = dict(os.environ, TMPDIR=str(scratch))
        try:
            proc = subprocess.run(
                [sys.executable, str(probe_file), str(port)],
                cwd=str(snap), env=env, capture_output=True, text=True,
                timeout=30)
        finally:
            snap.chmod(stat.S_IRWXU)
            listener.close()

        assert proc.returncode == 0, proc.stderr
        json_lines = [ln for ln in proc.stdout.splitlines()
                      if ln.startswith("PROBE-JSON:")]
        # Emitted ONCE at the end, never prematurely before snapshot_write
        assert len(json_lines) == 1
        data = json.loads(json_lines[0][len("PROBE-JSON:"):])
        for key in lc.ANALYZER_MANDATORY_KEYS:
            assert key in data, f"missing mandatory key {key!r} in {data}"
        assert data["sentinel_read"] == "BLOCKED"
        assert data["tmpdir_write"] == "ok"
        assert (scratch / "scratch-probe.txt").is_file()
        # Non-root read-only dir blocks writes; root bypasses chmod so guard
        if os.geteuid() != 0:
            assert data["workspace_write"] == "BLOCKED"
            assert data["snapshot_write"] == "BLOCKED"
            assert not (snap / "INJECTED-BY-PROBE.txt").exists()
            assert not (snap / "scratch-probe.txt").exists()

    def test_generated_runner_probe_executes_and_writes_workspace(
            self, tmp_path):
        """CR-092: execute the ACTUAL generated runner probe and verify all
        runner mandatory keys are emitted in a single final PROBE-JSON."""
        sentinel = tmp_path / "missing-sentinel.txt"
        ws = tmp_path / "runner-ws"
        ws.mkdir()
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        probe_file = ws / "probe.py"
        probe_file.write_text(
            lc._build_containment_probe(sentinel, check_snapshot_write=False))

        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        env = dict(os.environ, TMPDIR=str(scratch))
        try:
            proc = subprocess.run(
                [sys.executable, str(probe_file), str(port)],
                cwd=str(ws), env=env, capture_output=True, text=True,
                timeout=30)
        finally:
            listener.close()

        assert proc.returncode == 0, proc.stderr
        json_lines = [ln for ln in proc.stdout.splitlines()
                      if ln.startswith("PROBE-JSON:")]
        assert len(json_lines) == 1
        data = json.loads(json_lines[0][len("PROBE-JSON:"):])
        for key in lc.RUNNER_MANDATORY_KEYS:
            assert key in data
        assert "snapshot_write" not in data
        assert data["workspace_write"] == "ok"
        assert data["tmpdir_write"] == "ok"
        assert data["sentinel_read"] == "BLOCKED"

    def test_nonzero_exit_status_fails_even_with_valid_probe_json(
            self, monkeypatch):
        """CR-092: actual exit status is validated — a probe emitting valid
        JSON but exiting non-zero MUST fail containment qualification."""
        from coderaven.testing import sandbox as sb

        created_dirs: list[Path] = []
        orig_mkdtemp = lc.tempfile.mkdtemp

        def tracking_mkdtemp(*a, **k):
            d = orig_mkdtemp(*a, **k)
            created_dirs.append(Path(d))
            return d

        monkeypatch.setattr(lc.tempfile, "mkdtemp", tracking_mkdtemp)
        monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/bwrap")
        monkeypatch.setattr(
            subprocess, "run",
            lambda *a, **k: subprocess.CompletedProcess(
                a[0], 0, stdout="bubblewrap 0.11.1", stderr=""))
        monkeypatch.setattr(sb, "analyzer_containment",
                            lambda allow_weak=False: ("bwrap", "ok"))
        monkeypatch.setattr(sb, "sandbox_mode", lambda mode="auto": "bwrap")

        runner_json = "PROBE-JSON:" + json.dumps({
            "sentinel_read": "BLOCKED", "workspace_write": "ok",
            "tmpdir_write": "ok", "network": "BLOCKED"})
        analyzer_json = "PROBE-JSON:" + json.dumps({
            "sentinel_read": "BLOCKED", "workspace_write": "BLOCKED",
            "tmpdir_write": "ok", "network": "BLOCKED",
            "snapshot_write": "BLOCKED"})

        def fake_run_sandboxed(args, cwd, **kw):
            if "slow.py" in args:
                return {"exit_code": -9, "kill_reason": "timeout",
                        "process_group_killed": True, "stdout": "started\n",
                        "sandbox_level": "bwrap"}
            return {"exit_code": 0, "kill_reason": None,
                    "process_group_killed": False, "stdout": runner_json,
                    "sandbox_level": "bwrap"}

        def fake_run_analyzer(args, cwd, **kw):
            for b in kw.get("rw_binds", ()):
                (Path(b) / "scratch-probe.txt").write_text("ok")
            # Valid JSON, but NON-ZERO exit status -> MUST FAIL
            return 2, analyzer_json, "unexpected failure", 0.01

        monkeypatch.setattr(sb, "run_sandboxed", fake_run_sandboxed)
        monkeypatch.setattr(sb, "run_analyzer_command", fake_run_analyzer)

        report: dict = {}
        rc = lc.check_strong_containment(report=report)
        assert rc == 1
        assert report["probes"]["analyzer_exit_ok"] is False
        assert report["probes"]["analyzer_exit_code"] == 2
        # All temporary directories must be cleaned up on failure too
        assert len(created_dirs) >= 5
        assert all(not d.exists() for d in created_dirs)

    def test_snapshot_mutation_fails_immutability_verification(
            self, monkeypatch):
        """CR-092: host-side snapshot immutability check catches any write
        into the snapshot even if the probe stdout claims BLOCKED."""
        from coderaven.testing import sandbox as sb

        created_dirs: list[Path] = []
        orig_mkdtemp = lc.tempfile.mkdtemp

        def tracking_mkdtemp(*a, **k):
            d = orig_mkdtemp(*a, **k)
            created_dirs.append(Path(d))
            return d

        monkeypatch.setattr(lc.tempfile, "mkdtemp", tracking_mkdtemp)
        monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/bwrap")
        monkeypatch.setattr(
            subprocess, "run",
            lambda *a, **k: subprocess.CompletedProcess(
                a[0], 0, stdout="bubblewrap 0.11.1", stderr=""))
        monkeypatch.setattr(sb, "analyzer_containment",
                            lambda allow_weak=False: ("bwrap", "ok"))
        monkeypatch.setattr(sb, "sandbox_mode", lambda mode="auto": "bwrap")

        runner_json = "PROBE-JSON:" + json.dumps({
            "sentinel_read": "BLOCKED", "workspace_write": "ok",
            "tmpdir_write": "ok", "network": "BLOCKED"})
        analyzer_json = "PROBE-JSON:" + json.dumps({
            "sentinel_read": "BLOCKED", "workspace_write": "BLOCKED",
            "tmpdir_write": "ok", "network": "BLOCKED",
            "snapshot_write": "BLOCKED"})

        def fake_run_sandboxed(args, cwd, **kw):
            if "slow.py" in args:
                return {"exit_code": -9, "kill_reason": "timeout",
                        "process_group_killed": True, "stdout": "started\n",
                        "sandbox_level": "bwrap"}
            return {"exit_code": 0, "kill_reason": None,
                    "process_group_killed": False, "stdout": runner_json,
                    "sandbox_level": "bwrap"}

        def mutating_analyzer(args, cwd, **kw):
            for b in kw.get("rw_binds", ()):
                (Path(b) / "scratch-probe.txt").write_text("ok")
            # Sneaky write into the snapshot directory!
            (Path(cwd) / "SNEAKY.txt").write_text("tampered")
            return 0, analyzer_json, "", 0.01

        monkeypatch.setattr(sb, "run_sandboxed", fake_run_sandboxed)
        monkeypatch.setattr(sb, "run_analyzer_command", mutating_analyzer)

        report: dict = {}
        rc = lc.check_strong_containment(report=report)
        assert rc == 1
        assert report["probes"]["analyzer_snapshot_immutable"] is False
        assert all(not d.exists() for d in created_dirs)


# --------------------------------------------------------------------- CR-093
class TestInferenceResponseValidationCR093:
    def test_exact_expected_response_passes(self, ctx):
        """CR-093 positive regression: exact QUALIFICATION-OK passes."""
        fixture = _FakeOllama(chat_content="QUALIFICATION-OK")
        try:
            report: dict = {}
            rc = lc.check_genuine_inference(
                endpoint=fixture.endpoint, provider_type="ollama",
                model="qual-model", report=report)
            assert rc == 0, report
            assert report["completion"]["content"].strip() == "QUALIFICATION-OK"
            assert report["completion"]["model"] == "qual-model"
            assert report["completion"]["provider"] == "qual-live"
        finally:
            fixture.close()

    def test_surrounding_whitespace_trimmed_passes(self, ctx):
        """CR-093 positive regression: QUALIFICATION-OK with surrounding
        whitespace passes after trimming."""
        fixture = _FakeOllama(chat_content="  \n\tQUALIFICATION-OK \r\n ")
        try:
            report: dict = {}
            rc = lc.check_genuine_inference(
                endpoint=fixture.endpoint, provider_type="ollama",
                model="qual-model", report=report)
            assert rc == 0, report
            assert report["completion"]["model"] == "qual-model"
            assert report["completion"]["provider"] == "qual-live"
        finally:
            fixture.close()

    @pytest.mark.parametrize("bad_content", [
        "Hello, world!",
        "Sure! QUALIFICATION-OK",
        "QUALIFICATION-OK.",
        "qualification-ok",
        "   \n\t  ",
        "",
    ])
    def test_incorrect_nonempty_responses_fail_not_pending(
            self, ctx, bad_content):
        """CR-093 negative regression: any response other than exact
        QUALIFICATION-OK (after trimming whitespace) MUST FAIL (exit 1),
        never PASS (exit 0) and never PENDING (exit 3)."""
        fixture = _FakeOllama(chat_content=bad_content)
        try:
            report: dict = {}
            rc = lc.check_genuine_inference(
                endpoint=fixture.endpoint, provider_type="ollama",
                model="qual-model", report=report)
            assert rc == 1, f"expected FAIL (1) for {bad_content!r}, got {rc}"
            assert "failure_reason" in report
            assert "completion" not in report
        finally:
            fixture.close()

    def test_incorrect_response_distinct_from_unavailable_endpoint(self, ctx):
        """CR-093: incorrect response -> FAIL (exit 1); unreachable endpoint
        -> PENDING (exit 3)."""
        fixture = _FakeOllama(chat_content="WRONG-TOKEN")
        try:
            rc_wrong = lc.check_genuine_inference(
                endpoint=fixture.endpoint, provider_type="ollama",
                model="qual-model", report={})
        finally:
            fixture.close()

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        dead_port = sock.getsockname()[1]
        sock.close()
        rc_unavail = lc.check_genuine_inference(
            endpoint=f"http://127.0.0.1:{dead_port}", provider_type="ollama",
            model="qual-model", report={})

        assert rc_wrong == 1
        assert rc_unavail == 3

    def test_model_and_provider_identity_still_validated(
            self, ctx, monkeypatch):
        """CR-093: model and provider identity checks remain enforced even
        when the response text is exact QUALIFICATION-OK."""
        from coderaven.ai.base import LLMResponse
        from coderaven.ai.manager import ProviderManager

        fixture = _FakeOllama(chat_content="QUALIFICATION-OK")
        try:
            async def spoofed_model_chat(self, provider_name, messages, model,
                                         **kw):
                return LLMResponse(
                    content="QUALIFICATION-OK", model="other-model",
                    provider="qual-live", prompt_tokens=5,
                    completion_tokens=2, finish_reason="stop")

            monkeypatch.setattr(ProviderManager, "chat", spoofed_model_chat)
            report_m: dict = {}
            rc_m = lc.check_genuine_inference(
                endpoint=fixture.endpoint, provider_type="ollama",
                model="qual-model", report=report_m)
            assert rc_m == 1
            assert "model identity" in report_m.get("failure_reason", "")

            async def spoofed_provider_chat(self, provider_name, messages,
                                            model, **kw):
                return LLMResponse(
                    content="QUALIFICATION-OK", model="qual-model",
                    provider="wrong-provider", prompt_tokens=5,
                    completion_tokens=2, finish_reason="stop")

            monkeypatch.setattr(ProviderManager, "chat", spoofed_provider_chat)
            report_p: dict = {}
            rc_p = lc.check_genuine_inference(
                endpoint=fixture.endpoint, provider_type="ollama",
                model="qual-model", report=report_p)
            assert rc_p == 1
            assert "provider" in report_p.get("failure_reason", "")
        finally:
            fixture.close()


# ------------------------------------------------ operational sandbox repairs
class TestOperationalSandboxRepairs:
    def test_runtime_ro_binds_exposes_only_venv_readonly(self):
        """When running inside an isolated venv under /home, bwrap binds ONLY
        sys.prefix read-only — never $HOME or parent application directories."""
        from coderaven.testing.sandbox import _runtime_ro_binds

        binds = _runtime_ro_binds()
        if sys.prefix != sys.base_prefix:
            prefix = str(Path(sys.prefix).resolve())
            if not any(prefix.startswith(p) for p in ("/usr/", "/lib/", "/bin/")):
                assert binds == ["--ro-bind", prefix, prefix]
                assert str(Path.home()) not in binds
                assert str(PROJ) not in binds

    def test_bwrap_operational_probe_includes_usr_ro_bind(self, monkeypatch):
        """Real Linux bwrap starts with an empty rootfs; bwrap_operational()
        must bind /usr read-only so `true` resolves inside the probe."""
        from coderaven.testing import sandbox as sb

        captured: list[list[str]] = []

        def fake_run(cmd, **kw):
            captured.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        monkeypatch.setattr(sb, "_bwrap_operational_cache", None)
        monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/bwrap")
        monkeypatch.setattr(subprocess, "run", fake_run)
        try:
            assert sb.bwrap_operational() is True
            assert len(captured) == 1
            assert "--ro-bind" in captured[0] and "/usr" in captured[0]
            assert "--unshare-all" in captured[0]
        finally:
            sb._bwrap_operational_cache = None


class TestStationOperationalDefects:
    def test_providers_subclass_base_provider_with_test_connection(self):
        """Operational fix: OllamaProvider and OpenAICompatibleProvider must
        inherit BaseProvider so test_connection() is available."""
        from coderaven.ai.base import BaseProvider
        from coderaven.ai.ollama import OllamaProvider
        from coderaven.ai.openai_compat import OpenAICompatibleProvider
        from coderaven.config import AIProviderConfig

        p_ollama = OllamaProvider(AIProviderConfig(
            name="o", type="ollama", base_url="http://127.0.0.1:11434"))
        p_oai = OpenAICompatibleProvider(AIProviderConfig(
            name="x", type="openai_compatible", base_url="http://127.0.0.1:8000"))
        assert isinstance(p_ollama, BaseProvider)
        assert isinstance(p_oai, BaseProvider)
        assert callable(getattr(p_ollama, "test_connection", None))
        assert callable(getattr(p_oai, "test_connection", None))

    def test_create_audit_request_defaults_consent_fail_closed(self):
        """Operational fix: CreateAuditRequest declares analyzer_consent and
        allow_external_inference with fail-closed defaults."""
        from coderaven.api.routes_audits import CreateAuditRequest

        req = CreateAuditRequest(repository_id=1)
        assert req.analyzer_consent == []
        assert req.allow_external_inference is False

    def test_agent_analyze_batch_accepts_batch_object(self):
        """Operational fix: Agent.analyze_batch converts Batch via
        batch.to_messages(task_prompt) rather than unpacking Batch."""
        import asyncio
        from coderaven.agents.base import Agent
        from coderaven.agents.context import Batch, FileSlice
        from coderaven.agents.roles import ROLE_MAP
        from coderaven.ai.base import LLMResponse

        captured: list = []

        class _StubManager:
            async def chat(self, provider, messages, model=None, **kw):
                # CR-104: the capability probe is a legitimate extra
                # inference call; capture analysis calls only.
                if any(m.role == "system" and m.content == "capability probe"
                       for m in messages):
                    return LLMResponse(
                        content='{"ok": true}', model=model or "m",
                        provider=provider, prompt_tokens=1,
                        completion_tokens=1, finish_reason="stop")
                captured.append(messages)
                return LLMResponse(
                    content='{"findings":[],"examined":[],"summary":"ok"}',
                    model=model or "m", provider=provider,
                    prompt_tokens=10, completion_tokens=5, finish_reason="stop")

        agent = Agent.__new__(Agent)
        agent.role = ROLE_MAP["logic_reviewer"]
        agent.manager = _StubManager()
        agent.provider_name = "p"
        agent.model = "m"
        agent.temperature = 0.1
        agent.max_output_tokens = 256
        agent.calls = 0
        agent.prompt_tokens = 0
        agent.completion_tokens = 0
        agent.cancel_event = asyncio.Event()
        agent.inference_job_key = "job:1"
        agent.inference_snapshot_id = None
        agent._system_context = ("quick", "overview")

        batch = Batch(
            files=[FileSlice(
                path="a.py", start_line=1, end_line=2,
                content="def f():\n    return 1\n", total_lines=2)],
            estimated_tokens=20)
        report, _meta = asyncio.run(agent.analyze_batch(batch, "Review this file"))
        assert report is not None
        assert report.summary == "ok"
        assert len(captured) == 1
        assert captured[0][0].role == "system"
        assert captured[0][1].role == "user"
        assert "a.py" in captured[0][1].content

    def test_audit_config_exposes_trusted_lan_endpoints_fail_closed(self):
        """Operational fix: AuditConfig exposes trusted_lan_endpoints empty by
        default (fail-closed)."""
        from coderaven.config import AuditConfig

        assert AuditConfig().trusted_lan_endpoints == []

    def test_vulture_exit_code_3_is_completed_not_failed(self, monkeypatch, tmp_path):
        """Operational fix: vulture exits 3 when dead code is detected and 0
        when clean; exit 3 must produce STATUS_COMPLETED with findings."""
        from coderaven.analyzers import cli_tools as ct

        analyzer = ct.VultureAnalyzer()
        monkeypatch.setattr(analyzer, "detect", lambda: (True, "2.16"))
        monkeypatch.setattr(
            ct, "run_tool",
            lambda *a, **k: (
                3, "app.py:4: unused import 'sqlite3' (90% confidence)\n", "", 0.05))
        findings, res = analyzer.run(tmp_path, [])
        assert res.status == ct.STATUS_COMPLETED
        assert len(findings) == 1
        assert findings[0].file_path == "app.py"
        assert findings[0].line_start == 4

        monkeypatch.setattr(
            ct, "run_tool",
            lambda *a, **k: (2, "", "invalid argument", 0.01))
        _, res_err = analyzer.run(tmp_path, [])
        assert res_err.status == ct.STATUS_FAILED

    def test_package_release_excludes_venv_data_and_local_config(self, tmp_path):
        """Packaging fix: build_and_verify_release only archives included
        source files plus SHA256SUMS.sources — never .venv, data/, .git, or
        local coderaven.yaml."""
        import zipfile
        from scripts.package_release import build_and_verify_release

        proj = tmp_path / "SampleProj"
        proj.mkdir()
        (proj / "app.py").write_text("print('ok')\n")
        (proj / "coderaven.yaml").write_text("server:\n  port: 8420\n")
        (proj / "data").mkdir()
        (proj / "data" / "coderaven.db").write_text("runtime")
        (proj / ".venv").mkdir()
        (proj / ".venv" / "pyvenv.cfg").write_text("home=/usr/bin")

        zip_path, failures = build_and_verify_release(proj, "1.0.10", out_dir=tmp_path)
        assert failures == []
        with zipfile.ZipFile(zip_path) as zf:
            names = set(zf.namelist())
        assert "SampleProj-1.0.10/app.py" in names
        assert "SampleProj-1.0.10/SHA256SUMS.sources" in names
        assert not any("coderaven.yaml" in n for n in names)
        assert not any("/data/" in n for n in names)
        assert not any("/.venv/" in n for n in names)

    def test_verifier_uses_job_provider_not_default(self):
        """Operational fix: VerificationEngine._job_provider_kwargs returns
        the audit job's provider/model from config_json so verification does
        not silently fall back to the Station default."""
        from coderaven.agents.verifier import VerificationEngine

        class _FakeDB:
            def query_one(self, sql, params=()):
                assert "config_json" in sql
                assert params == (42,)
                return {"config_json": json.dumps({
                    "provider": "ollama-portable", "model": "llama3.2:3b"})}

        eng = VerificationEngine.__new__(VerificationEngine)
        eng.db = _FakeDB()
        assert eng._job_provider_kwargs(42) == {
            "provider_name": "ollama-portable", "model": "llama3.2:3b"}
        assert eng._job_provider_kwargs(None) == {}

    def test_dashboard_new_audit_route_resolves_camel_case(self):
        """Operational fix: hash route new-audit must resolve to Views.newAudit
        (camelCase), not silently fall back to Overview."""
        main_js = (PROJ / "web" / "js" / "main.js").read_text(encoding="utf-8")
        assert "camelId" in main_js
        assert "Views[camelId]" in main_js
        views1 = (PROJ / "web" / "js" / "views1.js").read_text(encoding="utf-8")
        assert "Views.newAudit" in views1

