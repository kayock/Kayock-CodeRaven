"""Ollama provider: native /api/tags discovery and /api/chat streaming.

Context length is passed as ``num_ctx`` (Ollama's per-request context window).
Usage metrics come from the final streamed message (prompt_eval_count /
eval_count); when the endpoint does not report them they stay 0 — never
fabricated.
"""
from __future__ import annotations

import asyncio
import json
import logging

import httpx

from coderaven.ai.base import (
    BaseProvider,
    LLMResponse,
    Message,
    ModelNotFoundError,
    ProviderAuthError,
    ProviderRequestError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    StreamCallback,
    reported_token_count,
)

log = logging.getLogger("coderaven.ai.ollama")


class OllamaProvider(BaseProvider):
    type = "ollama"

    def __init__(self, cfg, timeout: float = 600.0):
        self.cfg = cfg
        self.timeout = timeout
        self.name = cfg.name
        self.base = (cfg.base_url or "").rstrip("/")

    def _map_error(self, exc: Exception) -> Exception:
        if isinstance(exc, httpx.TimeoutException):
            # P0.3: a connect timeout means the endpoint is unreachable
            # (outage-class, retryable); any other deadline expiry means the
            # model was still generating — that must NOT be retried as an
            # outage (job 65: three stacked 600s attempts ≈ 30 minutes).
            if isinstance(exc, httpx.ConnectTimeout):
                return ProviderUnavailableError(
                    f"{self.name}: connection to {self.base} timed out after "
                    f"{min(20.0, self.timeout)}s — endpoint unreachable")
            return ProviderTimeoutError(
                f"{self.name}: request timed out after {self.timeout}s "
                f"(deadline expiry, not retried — the model was still "
                f"generating; reduce prompt size or raise the timeout)")
        if isinstance(exc, httpx.ConnectError):
            return ProviderUnavailableError(
                f"{self.name}: Ollama not reachable at {self.base} — start it with 'ollama serve'")
        if isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            detail = exc.response.text[:300]
            if status in (401, 403):
                return ProviderAuthError(f"{self.name}: auth failed (HTTP {status}): {detail}")
            if status == 404:
                return ModelNotFoundError(f"{self.name}: model or route not found (HTTP 404): {detail}")
            return ProviderRequestError(f"{self.name}: HTTP {status}: {detail}")
        return ProviderRequestError(f"{self.name}: {type(exc).__name__}: {exc}")

    async def list_models(self) -> list[dict]:
        try:
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=False, trust_env=False,
                              proxy=getattr(self.cfg, "proxy", None) or None) as client:
                resp = await client.get(f"{self.base}/api/tags")
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            raise self._map_error(exc) from exc
        return [{"id": m.get("name"), "size_bytes": m.get("size"),
                 "modified": m.get("modified_at")} for m in data.get("models", []) if m.get("name")]

    async def chat(self, messages: list[Message], model: str, *,
                   temperature: float, max_tokens: int,
                   stream_cb: StreamCallback | None = None,
                   cancel_event: asyncio.Event | None = None,
                   structured_request: dict | None = None) -> LLMResponse:
        url = f"{self.base}/api/chat"
        # P3.1: keep_alive is operator-configurable (ProviderConfig.keep_alive).
        # The 1.1.5 hardcoded 0 unloaded weights after EVERY call, forcing a
        # disk reload between sequential specialists (7B -> critic) in the
        # same job. Default "5m" keeps the model resident between sequential
        # calls within a job; "0" restores the old unload-after-call behavior.
        keep_alive = getattr(self.cfg, "keep_alive", None)
        payload = {
            "model": model,
            "messages": [m.to_dict() for m in messages],
            "stream": stream_cb is not None,
            "keep_alive": keep_alive if keep_alive is not None else "5m",
            "options": {
                "temperature": temperature,
                "num_ctx": int(getattr(self.cfg, "context_length", 8192)),
                "num_predict": max_tokens,
            },
        }
        # Phase 3.1: native JSON-schema output ("format": {json schema}) when
        # the capability was probed as supported; the endpoint rejects an
        # unknown/unsupported format explicitly, which the caller treats as
        # "capability unsupported" — never a silent plain generation.
        if structured_request and "format" in structured_request:
            payload["format"] = structured_request["format"]
        content_parts: list[str] = []
        usage: dict = {}
        finish_reason: str | None = None
        # IR-022/IR-023/IR-024 (1.1.17): response COMPLETION is part of the
        # provider contract. An interrupted stream (no done chunk), an
        # Ollama protocol error line ({"error": ...}) or a 200 body that
        # carries an error field must be CLASSIFIED like any other provider
        # failure — 1.1.16 silently returned partial content or ignored
        # the error and the caller treated it as a completed response.
        saw_done = False
        timeout = httpx.Timeout(self.timeout, connect=min(20.0, self.timeout))
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False,
                              proxy=getattr(self.cfg, "proxy", None) or None) as client:
                if stream_cb is not None:
                    async with client.stream("POST", url, json=payload) as resp:
                        resp.raise_for_status()
                        async for line in resp.aiter_lines():
                            if cancel_event is not None and cancel_event.is_set():
                                raise asyncio.CancelledError("cancelled by user")
                            if not line.strip():
                                continue
                            try:
                                chunk = json.loads(line)
                            except json.JSONDecodeError:
                                continue
                            msg = chunk.get("message") or {}
                            piece = msg.get("content") or ""
                            if chunk.get("error"):
                                # IR-023: Ollama streams protocol errors as
                                # JSON lines with an "error" field — skipping
                                # them (1.1.16) silently swallowed failures
                                raise self._map_error(RuntimeError(
                                    f"ollama protocol error: "
                                    f"{chunk.get('error')}"))
                            if piece:
                                content_parts.append(piece)
                                stream_cb(piece)
                            if chunk.get("done"):
                                saw_done = True
                                usage = {
                                    "prompt_tokens": chunk.get("prompt_eval_count"),
                                    "completion_tokens": chunk.get("eval_count"),
                                    "total_duration_ns": chunk.get("total_duration"),
                                }
                                finish_reason = chunk.get("done_reason")
                else:
                    resp = await client.post(url, json=payload)
                    resp.raise_for_status()
                    data = resp.json()
                    if data.get("error"):
                        # IR-024: a 200 body carrying an error field is an
                        # error response, not an empty completion
                        raise self._map_error(RuntimeError(
                            f"ollama error response: {data.get('error')}"))
                    content_parts.append((data.get("message") or {}).get("content") or "")
                    usage = {
                        "prompt_tokens": data.get("prompt_eval_count"),
                        "completion_tokens": data.get("eval_count"),
                    }
                    finish_reason = data.get("done_reason")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise self._map_error(exc) from exc

        if stream_cb is not None and not saw_done:
            # IR-022: the stream ended WITHOUT the terminating done chunk —
            # the response is incomplete and must never be presented as a
            # completed inference (partial content biases downstream
            # verdicts). Classified through the standard error mapping.
            raise self._map_error(RuntimeError(
                "ollama stream ended without a done chunk — interrupted "
                "inference, response incomplete"))

        return LLMResponse(
            content="".join(content_parts), model=model, provider=self.name,
            prompt_tokens=reported_token_count(usage.get("prompt_tokens")),
            completion_tokens=reported_token_count(usage.get("completion_tokens")),
            finish_reason=finish_reason, reasoning=None,
            raw_meta={"endpoint_type": "ollama"},
        )
