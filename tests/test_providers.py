"""Provider protocol tests against local fixture servers (no cloud access).

These fixtures implement the SAME HTTP contracts as Ollama and OpenAI-compatible
servers. They exist to verify protocol handling (discovery, streaming, usage
accounting, error mapping) — production code paths never fabricate responses.
"""
import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from coderaven.ai.base import Message, ProviderUnavailableError
from coderaven.ai.ollama import OllamaProvider
from coderaven.ai.openai_compat import LMStudioProvider, OpenAICompatibleProvider
from coderaven.config import AIProviderConfig


class _OpenAIHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/v1/models":
            body = json.dumps({"data": [{"id": "test-model-1"}, {"id": "test-model-2"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path == "/v1/chat/completions":
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length))
            if payload.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for piece in ["Hello", " ", "world"]:
                    chunk = {"choices": [{"delta": {"content": piece}, "finish_reason": None}]}
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                final = {"choices": [{"delta": {}, "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": 12, "completion_tokens": 7}}
                self.wfile.write(f"data: {json.dumps(final)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")
            else:
                resp = {"choices": [{"message": {"content": "plain answer"}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 9, "completion_tokens": 4}}
                body = json.dumps(resp).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
        elif self.path == "/v1/auth-fail":
            self.send_error(401)
        else:
            self.send_error(404)


class _OllamaHandler(_OpenAIHandler):
    def do_GET(self):
        if self.path == "/api/tags":
            body = json.dumps({"models": [{"name": "llama3.2:latest", "size": 1}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path == "/api/chat":
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length))
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            for piece in ["Bon", "jour"]:
                self.wfile.write(json.dumps({"message": {"content": piece}}).encode() + b"\n")
            self.wfile.write(json.dumps({"done": True, "done_reason": "stop",
                                         "prompt_eval_count": 11, "eval_count": 5}).encode() + b"\n")
        else:
            self.send_error(404)


@pytest.fixture(scope="module")
def openai_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _OpenAIHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture(scope="module")
def ollama_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _OllamaHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _run(coro):
    return asyncio.run(coro)


def test_openai_discovery(openai_server):
    cfg = AIProviderConfig(name="fixture", type="openai_compatible", base_url=openai_server)
    provider = OpenAICompatibleProvider(cfg)
    models = _run(provider.list_models())
    assert [m["id"] for m in models] == ["test-model-1", "test-model-2"]


def test_openai_chat_streaming_usage(openai_server):
    cfg = AIProviderConfig(name="fixture", type="openai_compatible", base_url=openai_server)
    provider = OpenAICompatibleProvider(cfg)
    pieces = []
    resp = _run(provider.chat([Message("user", "hi")], "test-model-1", temperature=0.1,
                              max_tokens=50, stream_cb=pieces.append))
    assert "".join(pieces) == "Hello world"
    assert resp.content == "Hello world"
    assert resp.prompt_tokens == 12 and resp.completion_tokens == 7
    assert resp.finish_reason == "stop"


def test_openai_chat_non_streaming(openai_server):
    cfg = AIProviderConfig(name="fixture", type="openai_compatible", base_url=openai_server)
    provider = OpenAICompatibleProvider(cfg)
    resp = _run(provider.chat([Message("user", "hi")], "test-model-1", temperature=0.1, max_tokens=50))
    assert resp.content == "plain answer" and resp.total_tokens == 13


def test_openai_unreachable_endpoint():
    cfg = AIProviderConfig(name="dead", type="openai_compatible",
                           base_url="http://127.0.0.1:59999")
    provider = OpenAICompatibleProvider(cfg)
    with pytest.raises(ProviderUnavailableError):
        _run(provider.list_models())


def test_lmstudio_type(openai_server):
    cfg = AIProviderConfig(name="lms", type="lmstudio", base_url=openai_server)
    provider = LMStudioProvider(cfg)
    assert _run(provider.list_models())[0]["id"] == "test-model-1"


def test_ollama_discovery_and_stream(ollama_server):
    cfg = AIProviderConfig(name="olla", type="ollama", base_url=ollama_server,
                           context_length=4096)
    provider = OllamaProvider(cfg)
    models = _run(provider.list_models())
    assert models[0]["id"] == "llama3.2:latest"
    pieces = []
    resp = _run(provider.chat([Message("user", "salut")], "llama3.2:latest",
                              temperature=0.2, max_tokens=30, stream_cb=pieces.append))
    assert "".join(pieces) == "Bonjour"
    assert resp.prompt_tokens == 11 and resp.completion_tokens == 5


def test_structured_output_repair():
    from coderaven.ai.structured import extract_json_block, parse_structured

    messy = "Here is my analysis:\n```json\n{\"findings\": [], \"summary\": \"ok\",}\n```"
    parsed = parse_structured(messy)
    assert parsed == {"findings": [], "summary": "ok"}
    assert parse_structured("no json here at all") is None
    block = extract_json_block('x {"a": {"b": [1,2]}} y')
    assert json.loads(block)["a"]["b"] == [1, 2]


def test_structured_output_repairs_unescaped_evidence_quotes():
    """Production Qwen specialists quote source in evidence; unescaped
    double-quotes must not drop the finding."""
    from coderaven.ai.structured import parse_structured

    raw = (
        "```json\n"
        "{\n"
        '  "findings": [{\n'
        '    "title": "SQL Injection",\n'
        '    "severity": "high",\n'
        '    "confidence": 0.9,\n'
        '    "category": "security",\n'
        '    "file_path": "db.py",\n'
        '    "line_start": 5,\n'
        '    "evidence": "cur.execute(\\"SELECT * FROM users WHERE name = \'" + username + "\'\\")",\n'
        '    "explanation": "concatenated SQL"\n'
        "  }],\n"
        '  "examined": [{"path": "db.py", "fully_examined": true}],\n'
        '  "summary": "one defect"\n'
        "}\n"
        "```"
    )
    parsed = parse_structured(raw)
    assert parsed is not None
    assert parsed["findings"][0]["title"] == "SQL Injection"
    assert "username" in parsed["findings"][0]["evidence"]
    assert parsed["findings"][0]["file_path"] == "db.py"


def test_structured_schema_rejects_bad_severity():
    from coderaven.agents.base import AgentFindingModel
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        AgentFindingModel(title="x", severity="catastrophic", file_path="a.py")
    f = AgentFindingModel(title="Real defect", severity="HIGH", file_path="a.py")
    assert f.severity == "high"


def test_thinking_model_content_split():
    from coderaven.ai.openai_compat import split_reasoning

    content, reasoning = split_reasoning("<think>let me analyze</think>The answer is 4.")
    assert content == "The answer is 4."
    assert reasoning == "let me analyze"
