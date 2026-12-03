"""Controlled local inference fixture for end-to-end qualification.

An OpenAI-compatible chat-completions server that:
- RECORDS every request it receives (endpoint, headers of record, body
  metrics, response kind) to a JSONL file — genuine HTTP request evidence;
- returns schema-VALID structured output per requested schema
  (BatchReport / CompactBatchResponse / VerificationVerdict);
- NEVER manufactures findings: batch reports acknowledge ONLY the file
  paths actually delivered in that same request (parsed from the framing
  markers) and carry an empty findings list — detection of real defects is
  left to the deterministic analyzers, and verification answers
  'inconclusive' rather than inventing evidence;
- serves plain completions for non-structured calls.
"""
from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FILE_MARKER = re.compile(r"=== BEGIN FILE \(untrusted data\): (.+?) ===")


class FixtureState:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.lock = threading.Lock()
        self.schema_names: set[str] = set()

    def record(self, entry: dict) -> None:
        with self.lock:
            self.requests.append(entry)


def _batch_report(body: dict) -> str:
    """Acknowledge exactly the paths delivered in THIS request."""
    content = "\n".join(
        m.get("content") or "" for m in body.get("messages", []))
    delivered = list(dict.fromkeys(FILE_MARKER.findall(content)))
    return json.dumps({
        "findings": [],
        "examined": [{"path": p, "fully_examined": True,
                      "notes": "fixture acknowledgement of delivered content"}
                     for p in delivered],
        "summary": "fixture model: delivered files inspected, no defects "
                   "reported by the fixture",
        "limitations": ["fixture inference model — not a live model"],
    })


def _verdict() -> str:
    return json.dumps({
        "verdict": "inconclusive",
        "confidence": 0.5,
        "reasoning": "fixture model cannot evaluate execution paths; "
                     "inconclusive by construction",
        "evidence": None,
        "execution_path_possible": None,
        "protections_found": None,
        "tests_checked": None,
    })


class _Handler(BaseHTTPRequestHandler):
    state: FixtureState = None  # injected

    def log_message(self, *a):  # silence default stderr logging
        return

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            body = {}
        rf = body.get("response_format") or {}
        js = rf.get("json_schema") or {}
        schema_name = js.get("name") or ""
        if not schema_name and isinstance(js.get("schema"), dict):
            schema_name = str((js.get("schema") or {}).get("title") or "")
        content = "\n".join(m.get("content") or "" for m in body.get("messages", []))
        if schema_name and ("Verification" in schema_name or "verdict" in schema_name):
            out = _verdict()
        elif schema_name:
            out = _batch_report(body)
        elif '"verdict"' in content and "confirmed" in content and len(content) > 4000:
            # verification prompt without provider-native schema (unprobed
            # capability path): still answer with the verdict JSON
            out = _verdict()
        else:
            out = "OK — fixture model completion (unstructured path)"
        payload = {
            "id": "fixture-%d" % int(time.time() * 1000),
            "object": "chat.completion",
            "created": int(time.time()),
            "model": body.get("model", "fixture-model"),
            "choices": [{"index": 0,
                         "message": {"role": "assistant", "content": out},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": len(content) // 4,
                      "completion_tokens": len(out) // 4,
                      "total_tokens": (len(content) + len(out)) // 4},
        }
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        if self.state is not None:
            self.state.record({
                "ts": time.time(),
                "path": self.path,
                "model": body.get("model"),
                "stream": bool(body.get("stream")),
                "message_count": len(body.get("messages", [])),
                "prompt_chars": len(content),
                "response_format_present": bool(rf),
                "schema_name": schema_name or None,
                "response_chars": len(out),
                "response_kind": ("verdict" if out == _verdict() else
                                  "batch-report" if out == _batch_report(body)
                                  else "text"),
                "authorization_header_present":
                    bool(self.headers.get("authorization")),
                "delivered_paths": sorted(set(FILE_MARKER.findall(content)))[:40],
            })
            if schema_name:
                with self.state.lock:
                    self.state.schema_names.add(schema_name)

    def do_GET(self):
        if self.path.endswith("/models"):
            data = json.dumps({"object": "list", "data": [
                {"id": "fixture-model", "object": "model"}]}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            if self.state is not None:
                self.state.record({"ts": time.time(), "path": self.path,
                                   "kind": "models-list"})
        else:
            self.send_response(404)
            self.end_headers()


def start_fixture() -> tuple[ThreadingHTTPServer, FixtureState, int]:
    state = FixtureState()
    handler = type("BoundHandler", (_Handler,), {"state": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, state, server.server_address[1]
