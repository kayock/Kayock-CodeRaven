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
    ProviderUnavailableError,
    StreamCallback,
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
            return ProviderUnavailableError(f"{self.name}: request timed out after {self.timeout}s")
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
        payload = {
            "model": model,
            "messages": [m.to_dict() for m in messages],
            "stream": stream_cb is not None,
            "keep_alive": 0,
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
                            if piece:
                                content_parts.append(piece)
                                stream_cb(piece)
                            if chunk.get("done"):
                                usage = {
                                    "prompt_tokens": chunk.get("prompt_eval_count") or 0,
                                    "completion_tokens": chunk.get("eval_count") or 0,
                                    "total_duration_ns": chunk.get("total_duration"),
                                }
                                finish_reason = chunk.get("done_reason")
                else:
                    resp = await client.post(url, json=payload)
                    resp.raise_for_status()
                    data = resp.json()
                    content_parts.append((data.get("message") or {}).get("content") or "")
                    usage = {
                        "prompt_tokens": data.get("prompt_eval_count") or 0,
                        "completion_tokens": data.get("eval_count") or 0,
                    }
                    finish_reason = data.get("done_reason")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise self._map_error(exc) from exc

        return LLMResponse(
            content="".join(content_parts), model=model, provider=self.name,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            finish_reason=finish_reason, reasoning=None,
            raw_meta={"endpoint_type": "ollama"},
        )
