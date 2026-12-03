"""Station-faithful recording protocol fixtures (CR-166/CR-167).

Two independent recording servers reproducing the Station backend
architecture from the handoff documentation (config.sample.yaml +
LIVE_QUALIFICATION.md):

- ``station_ollama_fixture``   — Ollama protocol (POST /api/chat with
  options{temperature, num_predict}, GET /api/tags discovery, POST
  /api/show). Specialists route here (Ollama specialist routing).
- ``station_llamacpp_fixture`` — OpenAI-compatible protocol (POST
  /v1/chat/completions, GET /v1/models). The shared llama.cpp backend
  that serves the Bryce ALS model.

Behaviour contract (CR-166):
- capability probe requests are answered with exactly {"ok": true}
  (PROBE_SCHEMA-conformant — the 1.1.11 fixture answered with a batch
  report, the probe correctly classified the endpoint as unsupported and
  every real request degraded to prompt-only, which this fixture then
  answered with prose: every reviewer failed, zero AI coverage, and the
  delivered test still passed);
- structured (constrained) requests get schema-conformant JSON;
- unconstrained batch prompts (which ask for JSON) get valid
  BatchReport/CompactBatchResponse JSON acknowledging EXACTLY the paths
  delivered in that request (real framing: "=== BEGIN FILE (untrusted
  data) ===\\npath: {path}");
- verification prompts get verdict JSON with verbatim evidence when a
  seeded finding is under verification;
- NEGATIVE MODES deliberately break specific links so the qualification
  tests can prove they fail (all-fail, partial-success, malformed JSON,
  missing acknowledgements, missing findings, missing verification).
"""
from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BEGIN_MARKER = re.compile(r"=== BEGIN FILE \(untrusted data\) ===\npath: (.+)")
PROBE_RE = re.compile(r'Reply with exactly this JSON object', re.I)
VERDICT_RE = re.compile(r'"verdict"|confirmed|refuted|inconclusive', re.I)
ROLES = ("Repository Architect", "Logic Reviewer", "Security Reviewer",
         "Concurrency Reviewer", "Dependency Reviewer", "Database Reviewer",
         "API Reviewer", "Frontend Reviewer", "Test Reviewer",
         "Performance Reviewer", "Packaging Reviewer",
         "Regression Reviewer", "Documentation Reviewer",
         "Adversarial Reviewer", "Independent Finding Verifier")

DEFAULT_SEED = {
    "role": "security_reviewer",
    "path": "app/auth.py",
    "title": "Shell injection in run_tool",
    "severity": "high",
    "category": "security",
    "line_start": 5,
    "line_end": 5,
    "evidence": "    return subprocess.run(cmd, shell=True)",
    "explanation": "Command built from untrusted input is executed through a shell.",
}


class StationState:
    """Records every request + response for evidence-based assertions."""

    def __init__(self, protocol: str, mode: str = "positive", seed: dict | None = None):
        self.protocol = protocol          # "ollama" | "openai"
        self.mode = mode                  # positive | all_fail | partial_success |
        # malformed_json | no_acks | missing_findings | no_verification |
        # partial_coverage
        self.seed = dict(DEFAULT_SEED | (seed or {}))
        self.requests: list[dict] = []
        self.lock = threading.Lock()
        self.schema_names: set[str] = set()
        # CR-178: ALS investigation-lifecycle observability — the fixture
        # counts its native investigation tool calls and captures the
        # returned snapshot evidence so the qualification can prove the
        # full lifecycle (tool request → permitted execution → evidence →
        # reasoning → report), not report-only execution.
        self.als_investigations = 0
        self.als_evidence_seen: str | None = None

    def record(self, entry: dict) -> None:
        with self.lock:
            self.requests.append(entry)

    def role_of(self, messages: list) -> str:
        for m in messages:
            if (m.get("role") or "").lower() in ("system", "developer"):
                text = m.get("content") or ""
                for r in ROLES:
                    if r.lower() in text.lower():
                        return r
                break
        # ollama puts the system message inline in /api/chat messages too
        for m in messages:
            text = m.get("content") or ""
            for r in ROLES:
                if r.lower() in text.lower():
                    return r
        # verification prompts do not repeat the role title: classify by
        # their verdict contract so token accounting can bind the calls
        content = "\n".join((m.get("content") or "") for m in messages)
        if VERDICT_RE.search(content) and "finding" in content.lower():
            return "Independent Finding Verifier"
        return ""

    def _delivered_paths(self, content: str) -> list[str]:
        return list(dict.fromkeys(
            m.group(1).strip() for m in BEGIN_MARKER.finditer(content)))

    ACK_RE = re.compile(r"Examination acknowledgement task.*?file ranges:\n"
                        r"(.+?)\n\n", re.S)

    def _ack_json(self, messages: list) -> str:
        """Answer the examination-acknowledgement classification request:
        acknowledge EXACTLY the file ranges the prompt lists."""
        content = "\n".join((m.get("content") or "") for m in messages)
        m = self.ACK_RE.search(content)
        paths = [ln.strip() for ln in (m.group(1).splitlines()
                                       if m else []) if ln.strip()]
        acks = []
        for pth in paths:
            fully = not (self.mode == "partial_coverage"
                         and pth == paths[0])
            acks.append({"path": pth, "fully_examined": fully,
                         "notes": "acknowledged delivered range"})
        if self.mode == "no_acks":
            acks = []
        return json.dumps({"examined": acks,
                           "limitations": ["protocol fixture"]})

    def _batch_json(self, messages: list) -> str:
        content = "\n".join((m.get("content") or "") for m in messages)
        delivered = self._delivered_paths(content)
        mode = self.mode
        if mode == "malformed_json":
            return '{"findings": [ oops'
        if mode == "no_acks":
            return json.dumps({"findings": [], "examined": [],
                               "limitations": [], "summary": "no acks"})
        if mode == "all_fail":
            return "I reviewed the code but cannot produce JSON."
        acks = []
        for p in delivered:
            fully = not (mode == "partial_coverage" and p == delivered[0])
            acks.append({"path": p, "fully_examined": fully,
                         "notes": "acknowledged delivered content"})
        findings = []
        if mode != "missing_findings" and self.seed.get("emitted") is not True:
            role = self.role_of(messages)
            want = (self.seed.get("role") or "").lower()
            key = (self.seed.get("role") or "").replace("_", " ").lower()
            if mode == "positive" and (role == self.seed.get("role")
                                       or key in role.lower()
                                       or (want == "security_reviewer"
                                           and role == "Security Reviewer")):
                s = self.seed
                findings.append({
                    "title": s["title"], "severity": s["severity"],
                    "confidence": 0.9, "category": s.get("category", "security"),
                    "file_path": s["path"], "line_start": s["line_start"],
                    "line_end": s["line_end"], "evidence": s["evidence"],
                    "explanation": s["explanation"],
                    "impact": "arbitrary command execution",
                    "repair_recommendation": "use shell=False with an argument list",
                })
                with self.lock:
                    self.seed["emitted"] = True
        if mode == "partial_success" and self.role_of(messages) != "Security Reviewer":
            return "prose only — this reviewer failed"
        return json.dumps({"findings": findings, "examined": acks,
                           "limitations": ["protocol fixture — not a live model"],
                           "summary": "protocol fixture batch report"})

    def _verdict_json(self) -> str:
        if self.mode == "no_verification":
            return "I cannot verify this."
        return json.dumps({
            "verdict": "confirmed", "confidence": 0.9,
            "reasoning": "the cited code passes untrusted input to a shell",
            "evidence": self.seed.get("evidence"),
            "execution_path_possible": True,
            "protections_found": None, "tests_checked": None})

    def _als_report_json(self, messages: list) -> str:
        """ALS protocol: either a tool call or the final report tool call.
        CR-178: in the positive scenario the model follows the COMPLETE
        investigation lifecycle — the first call requests a REAL
        investigation tool (read_range over the seeded file); the report
        tool call is emitted only AFTER the executed investigation's
        snapshot evidence is present in the transcript. Report-only
        execution is not investigation qualification."""
        content = "\n".join((m.get("content") or "") for m in messages)
        delivered = self._delivered_paths(content)
        mode = self.mode
        if mode == "malformed_json":
            return '{"tool": "report", "args": {findings: oops'
        if mode == "all_fail":
            return "I cannot do that."
        if mode == "positive" \
                and '"tool": "read_range"' not in content:
            # first call: the model requests a REAL investigation tool.
            # Detection uses the model's OWN prior tool-call text (which
            # the app appends to the transcript after executing the tool) —
            # the ALS system instruction legitimately mentions tool names,
            # so tool-name presence alone cannot distinguish the rounds.
            with self.lock:
                self.als_investigations += 1
            return json.dumps({"tool": "read_range",
                               "args": {"path": "app/auth.py",
                                        "start_line": 1, "end_line": 10}})
        if mode == "positive":
            # the executed investigation's evidence reached the model —
            # capture it so the qualification can assert REAL snapshot
            # content (not a canned fixture string) was returned and used
            with self.lock:
                self.als_evidence_seen = content[:6000]
        acks = [{"path": p, "fully_examined": True,
                 "notes": "ALS acknowledged delivered content"}
                for p in delivered]
        findings = []
        role = self.role_of(messages)
        if (mode == "positive" and not self.seed.get("emitted")
                and "security" in role.lower()):
            s = self.seed
            findings.append({
                "title": s["title"], "severity": s["severity"],
                "confidence": 0.9, "category": s.get("category", "security"),
                "file_path": s["path"], "line_start": s["line_start"],
                "line_end": s["line_end"], "evidence": s["evidence"],
                "explanation": s["explanation"],
                "impact": "arbitrary command execution",
                "repair_recommendation": "use shell=False with an argument list",
            })
            with self.lock:
                self.seed["emitted"] = True
        if mode == "no_acks":
            acks = []
        if mode == "missing_findings":
            findings = []
        return json.dumps({"tool": "report",
                           "args": {"findings": findings, "examined": acks,
                                    "summary": "ALS protocol fixture report",
                                    "limitations": ["protocol fixture"]}})

    def respond(self, body: dict) -> str:
        # ALS models speak the native tool protocol
        if (body.get("model") or "").lower().startswith("als-"):
            if self.mode in ("all_fail", "malformed_json"):
                return ("sure, here is my analysis" if self.mode == "all_fail"
                        else self._als_report_json(body.get("messages") or []))
            return self._als_report_json(body.get("messages") or [])
        messages = body.get("messages") or []
        content = "\n".join((m.get("content") or "") for m in messages)
        rf = body.get("response_format") or {}
        js = rf.get("json_schema") or {}
        schema_name = js.get("name") or str(js.get("schema", {}).get("title") or "")
        ollama_format = body.get("format")
        if isinstance(ollama_format, dict):
            schema_name = str(ollama_format.get("title") or "structured")
        if self.mode == "all_fail":
            return "total failure response"
        if PROBE_RE.search(content):
            return json.dumps({"ok": True})
        if VERDICT_RE.search(content) and len(content) > 2500 \
                and "finding" in content.lower():
            return self._verdict_json()
        if schema_name:
            with self.lock:
                self.schema_names.add(schema_name)
        if schema_name and "verdict" in schema_name.lower():
            return self._verdict_json()
        if schema_name and "examination" in schema_name.lower():
            return self._ack_json(messages)
        if "Examination acknowledgement task" in content:
            return self._ack_json(messages)
        if schema_name:
            return self._batch_json(messages)
        if "verdict" in content.lower() and len(content) > 2500:
            return self._verdict_json()
        return self._batch_json(messages)


def _handler_for(state: StationState, protocol: str):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            return

        def _reply(self, payload: dict, path: str, body: dict | None,
                   content: str = ""):
            data = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            state.record({
                "ts": time.time(), "protocol": protocol, "path": path,
                "model": (body or {}).get("model"),
                "message_count": len((body or {}).get("messages") or []),
                "prompt_chars": sum(len((m.get("content") or ""))
                                    for m in (body or {}).get("messages") or []),
                "options": (body or {}).get("options"),
                "response_format_present": bool((body or {}).get("response_format")),
                "format_present": bool((body or {}).get("format")),
                "schema_name": (body or {}).get("response_format", {})
                .get("json_schema", {}).get("name"),
                "response_chars": len(json.dumps(payload)),
                "role": state.role_of((body or {}).get("messages") or []),
                "response_preview": content[:220],
                "format_kind": ("schema" if isinstance((body or {}).get("format"), dict)
                                else "json" if (body or {}).get("format") else None),
                "tail": ((body or {}).get("messages") or [{}])[-1].get("content", "")[:160],
                "probe": bool(PROBE_RE.search(
                    "\n".join((m.get("content") or "")
                              for m in (body or {}).get("messages") or []))),
            })

        def do_GET(self):
            if self.path.startswith("/api/tags") or self.path.endswith("/models"):
                if protocol == "ollama":
                    payload = {"models": [
                        {"name": "qwen2.5:7b", "model": "qwen2.5:7b"},
                        {"name": "qwen2.5:3b", "model": "qwen2.5:3b"}]}
                else:
                    payload = {"object": "list", "data": [
                        {"id": "als-bryce", "object": "model"}]}
                self._reply(payload, self.path, None)
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self):
            length = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(length)
            try:
                body = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                body = {}
            if self.path.startswith("/api/chat"):
                content = state.respond(body)
                payload = {"model": body.get("model", "qwen2.5:7b"),
                           "created_at": "fixture",
                           "message": {"role": "assistant", "content": content},
                           "done": True,
                           "prompt_eval_count": sum(len((m.get("content") or ""))
                                                    for m in body.get("messages") or []) // 4,
                           "eval_count": len(content) // 4}
                self._reply(payload, self.path, body, content)
            elif self.path.endswith("/chat/completions"):
                content = state.respond(body)
                payload = {
                    "id": "fixture", "object": "chat.completion",
                    "created": int(time.time()),
                    "model": body.get("model", "als-bryce"),
                    "choices": [{"index": 0,
                                 "message": {"role": "assistant",
                                             "content": content},
                                 "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": sum(len((m.get("content") or ""))
                                                   for m in body.get("messages") or []) // 4,
                              "completion_tokens": len(content) // 4,
                              "total_tokens": 0}}
                self._reply(payload, self.path, body, content)
            elif self.path.startswith("/api/show"):
                self._reply({"license": "fixture", "modelfile": "fixture",
                             "details": {"family": "qwen2"}}, self.path, body)
            else:
                self.send_response(404)
                self.end_headers()

    return Handler


def start_station_fixture(protocol: str, mode: str = "positive",
                          seed: dict | None = None):
    state = StationState(protocol, mode, seed)
    handler = _handler_for(state, protocol)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state, server.server_address[1]
