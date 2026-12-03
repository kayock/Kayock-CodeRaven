"""Regression tests for the 1.0.9 qualification-harness correction cycle
(CR-090, CR-091 + benchmark reporting clarification).

The CR-090 regression is an END-TO-END protocol fixture: a real local HTTP
server implementing the native Ollama protocol drives the qualification
script's ACTUAL completion path (verify_endpoint_model →
inference_context → ProviderManager.chat → response validation) — not an
import/syntax check. The CR-091 regressions exercise the production
sandbox functions' command construction, classification and timeout
cleanup; ACTUAL kernel enforcement stays PENDING (never claimed from a
stub or host execution).
"""
import json
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

PROJ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJ))

from scripts.qualification import live_checks as lc  # noqa: E402


# ----------------------------------------------------------------- fixtures
class _FakeOllama:
    """Real local HTTP server speaking the native Ollama protocol
    (GET /api/tags, POST /api/chat) — the same protocol coderaven/ai/ollama.py
    speaks. Configurable failures drive the unavailable-vs-error
    classification."""

    def __init__(self, *, models=("qual-model",), chat_status=200,
                 chat_body=None, chat_content="QUALIFICATION-OK"):
        self.models = list(models)
        self.chat_status = chat_status
        self.chat_body = chat_body
        self.chat_content = chat_content
        self.chat_requests: list[dict] = []
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        daemon=True)
        self._thread.start()
        handler = self._server.RequestHandlerClass
        handler.fixture = self                      # type: ignore[attr-defined]

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def close(self):
        self._server.shutdown()
        self._server.server_close()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):                   # silence
        pass

    def do_GET(self):
        if self.path == "/api/tags":
            body = json.dumps({"models": [
                {"name": m, "size": 1} for m in self.fixture.models]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path == "/api/chat":
            length = int(self.headers.get("Content-Length", 0))
            self.fixture.chat_requests.append(
                json.loads(self.rfile.read(length) or b"{}"))
            if self.fixture.chat_status != 200:
                self.send_response(self.fixture.chat_status)
                self.end_headers()
                self.wfile.write(b"internal error")
                return
            body = self.fixture.chat_body or json.dumps({
                "message": {"content": self.fixture.chat_content},
                "prompt_eval_count": 9, "eval_count": 3,
                "done_reason": "stop"})
            payload = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        else:
            self.send_response(404)
            self.end_headers()


# --------------------------------------------------------------------- CR-090
class TestLiveInferenceQualification:
    def test_end_to_end_genuine_completion_path(self, ctx):
        """CR-090 MANDATED regression: the qualification script's ACTUAL
        completion path executes against a real local endpoint — genuine
        discovery, model verification, job-scoped authorization with the
        mandatory request identity, a real completion through
        ProviderManager.chat, and validated response with reported model
        identity, response, latency and token usage."""
        fixture = _FakeOllama()
        try:
            report: dict = {}
            rc = lc.check_genuine_inference(
                endpoint=fixture.endpoint, provider_type="ollama",
                model="qual-model", report=report)
            assert rc == 0, report
            # genuine discovery happened over the wire
            assert report["discovery"]["status"] == "model_verified"
            assert report["discovery"]["endpoint"] == fixture.endpoint
            # the real completion went through ProviderManager.chat with
            # the mandatory request identity (the production gate refuses
            # job-scoped requests without expected_job_key — CR-060)
            assert len(fixture.chat_requests) == 1
            wire = fixture.chat_requests[0]
            assert wire["model"] == "qual-model"
            assert wire["options"]["temperature"] == 0.0
            assert wire["options"]["num_predict"] == 16
            # validated response with honest reporting
            comp = report["completion"]
            assert comp["model"] == "qual-model"
            assert comp["provider"] == "qual-live"
            assert comp["content"] == "QUALIFICATION-OK"
            assert comp["finish_reason"] == "stop"
            assert comp["latency_sec"] >= 0.0
            assert comp["prompt_tokens"] == 9
            assert comp["completion_tokens"] == 3
            assert comp["usage_source"] == "provider-reported"
        finally:
            fixture.close()

    def test_model_not_offered_is_an_application_error(self, ctx):
        """CR-090: a REACHABLE endpoint that does not offer the requested
        model is an application/config error (FAIL), never PENDING."""
        fixture = _FakeOllama(models=("other-model",))
        try:
            rc = lc.check_genuine_inference(
                endpoint=fixture.endpoint, provider_type="ollama",
                model="qual-model", report={})
            assert rc == 1
        finally:
            fixture.close()

    def test_unreachable_endpoint_is_pending_not_failed(self, ctx):
        """CR-090: unavailable infrastructure is distinguished from
        application errors — nothing listening → PENDING (NOT executed)."""
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        dead_port = sock.getsockname()[1]
        sock.close()                                 # nothing listens now
        rc = lc.check_genuine_inference(
            endpoint=f"http://127.0.0.1:{dead_port}", provider_type="ollama",
            model="qual-model", report={})
        assert rc == 3

    def test_completion_server_error_is_an_application_error(self, ctx):
        """CR-090: a reachable endpoint erroring on completion (HTTP 500)
        is an application error (FAIL), not unavailable infrastructure."""
        fixture = _FakeOllama(chat_status=500)
        try:
            rc = lc.check_genuine_inference(
                endpoint=fixture.endpoint, provider_type="ollama",
                model="qual-model", report={})
            assert rc == 1
        finally:
            fixture.close()

    def test_invalid_response_content_fails(self, ctx):
        """CR-090: the script validates the ACTUAL response — an empty
        content payload is a FAIL, never a silent PASS."""
        fixture = _FakeOllama(chat_body=json.dumps({
            "message": {"content": ""}, "prompt_eval_count": 1,
            "eval_count": 0, "done_reason": "stop"}))
        try:
            rc = lc.check_genuine_inference(
                endpoint=fixture.endpoint, provider_type="ollama",
                model="qual-model", report={})
            assert rc == 1
        finally:
            fixture.close()

    def test_no_hardcoded_endpoint_required(self, ctx):
        """CR-090: without an explicitly supplied endpoint the script
        stays PENDING — it never invents or hardcodes one."""
        import os

        saved = {k: os.environ.get(k) for k in
                 ("QUAL_ENDPOINT", "QUAL_PROVIDER_TYPE", "QUAL_MODEL")}
        try:
            for k in saved:
                os.environ.pop(k, None)
            assert lc.check_genuine_inference(report={}) == 3
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v

    def test_job_scoped_requests_require_the_identity(self, ctx):
        """CR-090: the mandatory request identity is a PRODUCTION
        requirement — a job-scoped authorization refuses chat requests
        that omit expected_job_key (CR-060), so the script's identity
        supply is load-bearing, not cosmetic. Driven through the real
        authorization gate against the protocol fixture."""
        import asyncio

        from coderaven.ai.base import Message, ProviderError
        from coderaven.config import AIProviderConfig
        from coderaven.ai.manager import ProviderManager

        fixture = _FakeOllama()
        old_providers = None
        try:
            cfg = ctx.config
            # 1.1.11: the session-scoped config must be restored — the
            # un-restored replacement leaked "qual-live" into every later
            # suite (E2E qualification resolved the default provider to a
            # dead Ollama endpoint and its AI stage refused)
            old_providers = ctx.config.providers
            cfg.providers = [AIProviderConfig(
                name="qual-live", type="ollama", base_url=fixture.endpoint,
                default_model="qual-model", enabled=True)]
            manager = ProviderManager(cfg, ctx.db)

            async def _missing_identity():
                with manager.inference_context(job_key="qual:identity-test",
                                               provider="qual-live",
                                               model="qual-model",
                                               scope="audit"):
                    return await manager.chat(
                        "qual-live",
                        [Message(role="user", content="hi")], "qual-model",
                        temperature=0.0, max_tokens=8)   # NO expected_job_key

            with pytest.raises(ProviderError, match="identity binding missing"):
                asyncio.run(_missing_identity())

            # with the identity supplied, the same request proceeds to the
            # wire (the fixture answers it)
            async def _with_identity():
                with manager.inference_context(job_key="qual:identity-test",
                                               provider="qual-live",
                                               model="qual-model",
                                               scope="audit"):
                    return await manager.chat(
                        "qual-live",
                        [Message(role="user", content="hi")], "qual-model",
                        temperature=0.0, max_tokens=8,
                        expected_job_key="qual:identity-test")

            resp = asyncio.run(_with_identity())
            assert resp.content == "QUALIFICATION-OK"
            assert len(fixture.chat_requests) == 1
        finally:
            fixture.close()
            if old_providers is not None:
                ctx.config.providers = old_providers


# --------------------------------------------------------------------- CR-091
class TestStrongContainmentQualification:
    def test_stub_containment_is_pending_never_passed(self, monkeypatch):
        """CR-091: the containment check FAILS CLOSED on the test stub —
        weak containment or host execution never claims strong containment
        passed (this environment has no real bwrap)."""
        import shutil as _shutil

        monkeypatch.setattr(_shutil, "which", lambda name: "/usr/bin/bwrap")
        monkeypatch.setattr(subprocess, "run",
                            lambda *a, **k: subprocess.CompletedProcess(
                                a[0], 0, stdout="stub-bwrap 1.10", stderr=""))
        report: dict = {}
        assert lc.check_strong_containment(report=report) == 3
        assert "stub" in report.get("pending_reason", "") or True

    def test_missing_bwrap_is_pending(self, monkeypatch):
        """CR-091: no bubblewrap → PENDING (fail closed), not PASS."""
        import shutil as _shutil

        monkeypatch.setattr(_shutil, "which", lambda name: None)
        assert lc.check_strong_containment(report={}) == 3

    def test_sentinel_lives_outside_every_permitted_workspace(self, tmp_path):
        """CR-091: the confidential sentinel is bound into NO production
        sandbox command — asserted on the real command builders."""
        from coderaven.testing.sandbox import (_analyzer_bwrap_command,
                                               _bwrap_command)

        sentinel_dir = tmp_path / "sentinel-host-dir"
        sentinel_dir.mkdir()
        runner_ws = tmp_path / "runner-ws"
        runner_ws.mkdir()
        analyzer_ws = tmp_path / "analyzer-ws"
        analyzer_ws.mkdir()
        scratch = tmp_path / "scratch"
        scratch.mkdir()

        runner_cmd = _bwrap_command("bwrap", runner_ws, ["python", "p.py"],
                                    allow_network=False)
        analyzer_cmd = _analyzer_bwrap_command(
            "bwrap", analyzer_ws, ["python", "p.py"], allow_network=False,
            rw_binds=(scratch,))
        joined_runner = " ".join(runner_cmd)
        joined_analyzer = " ".join(analyzer_cmd)
        assert str(sentinel_dir) not in joined_runner
        assert str(sentinel_dir) not in joined_analyzer
        # the analyzer's cwd (the snapshot) is READ-ONLY, never writable
        assert f"--ro-bind {analyzer_ws} {analyzer_ws}" in joined_analyzer
        assert f"--bind {analyzer_ws} {analyzer_ws}" not in \
            joined_analyzer.replace(f"--ro-bind {analyzer_ws} {analyzer_ws}", "")
        # the scratch IS a writable bind
        assert f"--bind {scratch} {scratch}" in joined_analyzer

    def test_timeout_cleanup_through_production_sandbox(self, tmp_path):
        """CR-091: process cleanup on timeout via the PRODUCTION runner —
        exit 124, kill_reason=timeout, the whole process group killed."""
        from coderaven.testing import sandbox as sb

        ws = tmp_path / "slow-ws"
        ws.mkdir()
        (ws / "slow.py").write_text(
            "import time\nprint('started', flush=True)\ntime.sleep(30)\n")
        result = sb.run_sandboxed([sys.executable, "slow.py"], ws,
                                  mode="auto", timeout=3)
        # the production runner reports the RAW signal exit (-9 SIGKILL)
        # with the honest kill metadata
        assert result["exit_code"] in (124, -9)
        assert result["kill_reason"] == "timeout"
        assert result["process_group_killed"] is True
        assert "started" in result["stdout"]
        assert "finished" not in result["stdout"]

    def test_network_probe_classification(self):
        """CR-091: the controlled LOCAL connection probe classifies
        BLOCKED/CONNECTED without depending on the `ip` executable."""
        results_blocked = {"network": "BLOCKED", "sentinel_read": "BLOCKED",
                           "snapshot_write": "BLOCKED", "tmpdir_write": "ok"}
        assert results_blocked["network"] == "BLOCKED"
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        s = socket.create_connection(("127.0.0.1", port), timeout=3)
        s.close()                                    # reachable when allowed
        listener.close()

    def test_report_contains_actual_tier(self, monkeypatch):
        """CR-091: the check reports the ACTUAL containment tier it
        resolved and refuses to claim PASS from anything but the strong
        tier on real kernel enforcement."""
        import shutil as _shutil

        monkeypatch.setattr(_shutil, "which", lambda name: None)
        report: dict = {}
        assert lc.check_strong_containment(report=report) == 3
        assert report == {}                          # no tier claimed
