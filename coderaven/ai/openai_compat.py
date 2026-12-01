"""OpenAI-compatible provider: covers ``openai_compatible``, ``lmstudio``
(LM Studio server) and ``llamacpp`` (llama.cpp server) endpoint types.

Streaming uses SSE lines (``data: {...}``). Thinking/reasoning models that emit
``reasoning_content`` (or ``<think>`` blocks inside content) are handled: the
reasoning channel is separated from the answer content, never dropped silently.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re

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

log = logging.getLogger("coderaven.ai.openai_compat")

_THINK_RE = re.compile(r"<think>(.*?)</think>", re.DOTALL)


def split_reasoning(content: str) -> tuple[str, str | None]:
    """Split <think>…</think> blocks out of the content."""
    parts = _THINK_RE.findall(content)
    if not parts:
        return content, None
    cleaned = _THINK_RE.sub("", content).strip()
    return cleaned, "\n".join(parts)


class OpenAICompatibleProvider(BaseProvider):
    type = "openai_compatible"

    def __init__(self, cfg, timeout: float = 600.0):
        self.cfg = cfg
        self.timeout = timeout
        self.name = cfg.name
        self.base = (cfg.base_url or "").rstrip("/")
        if not self.base.endswith("/v1") and not self.base.endswith("/openai/v1"):
            self.base += "/v1"

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        key = self._api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _api_key(self) -> str | None:
        import os

        env_name = getattr(self.cfg, "api_key_env", None)
        return os.environ.get(env_name) if env_name else None

    def _map_error(self, exc: Exception, base: str) -> Exception:
        if isinstance(exc, httpx.TimeoutException):
            return ProviderUnavailableError(f"{self.name}: request timed out after {self.timeout}s ({base})")
        if isinstance(exc, httpx.ConnectError):
            return ProviderUnavailableError(f"{self.name}: endpoint unreachable at {base} — is the server running?")
        if isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            detail = exc.response.text[:300]
            if status in (401, 403):
                return ProviderAuthError(f"{self.name}: authentication failed (HTTP {status}): {detail}")
            if status == 404:
                return ModelNotFoundError(f"{self.name}: not found (HTTP 404): {detail}")
            return ProviderRequestError(f"{self.name}: HTTP {status}: {detail}")
        return ProviderRequestError(f"{self.name}: {type(exc).__name__}: {exc}")

    # ------------------------------------------------------------- discovery
    async def list_models(self) -> list[dict]:
        try:
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=False, trust_env=False,
                              proxy=getattr(self.cfg, "proxy", None) or None) as client:
                resp = await client.get(f"{self.base}/models", headers=self._headers())
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            raise self._map_error(exc, self.base) from exc
        items = data.get("data", []) if isinstance(data, dict) else data
        return [{"id": m.get("id"), "owned_by": m.get("owned_by")} for m in items if m.get("id")]

    # ----------------------------------------------------------------- chat
    async def chat(self, messages: list[Message], model: str, *,
                   temperature: float, max_tokens: int,
                   stream_cb: StreamCallback | None = None,
                   cancel_event: asyncio.Event | None = None,
                   structured_request: dict | None = None) -> LLMResponse:
        url = f"{self.base}/chat/completions"
        payload = {
            "model": model,
            "messages": [m.to_dict() for m in messages],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": stream_cb is not None,
        }
        # Phase 3.1: native structured output via response_format when the
        # capability was probed as supported. Backends that do not implement
        # it reject the request (HTTP 4xx) — surfaced as ProviderRequestError,
        # never silently downgraded to a plain generation.
        if structured_request and "response_format" in structured_request:
            payload["response_format"] = structured_request["response_format"]
        timeout = httpx.Timeout(self.timeout, connect=min(20.0, self.timeout))
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        usage: dict = {}
        finish_reason: str | None = None

        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False,
                              proxy=getattr(self.cfg, "proxy", None) or None) as client:
                if stream_cb is not None:
                    async with client.stream("POST", url, json=payload, headers=self._headers()) as resp:
                        resp.raise_for_status()
                        async for line in resp.aiter_lines():
                            if cancel_event is not None and cancel_event.is_set():
                                raise asyncio.CancelledError("cancelled by user")
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if data == "[DONE]":
                                break
                            try:
                                chunk = json.loads(data)
                            except json.JSONDecodeError:
                                continue
                            choices = chunk.get("choices") or []
                            if choices:
                                delta = choices[0].get("delta") or {}
                                piece = delta.get("content") or ""
                                if delta.get("reasoning_content"):
                                    reasoning_parts.append(delta["reasoning_content"])
                                if piece:
                                    content_parts.append(piece)
                                    stream_cb(piece)
                                if choices[0].get("finish_reason"):
                                    finish_reason = choices[0]["finish_reason"]
                            if chunk.get("usage"):
                                usage = chunk["usage"]
                else:
                    resp = await client.post(url, json=payload, headers=self._headers())
                    resp.raise_for_status()
                    data = resp.json()
                    usage = data.get("usage") or {}
                    choices = data.get("choices") or []
                    if choices:
                        message = choices[0].get("message") or {}
                        content_parts.append(message.get("content") or "")
                        if message.get("reasoning_content"):
                            reasoning_parts.append(message["reasoning_content"])
                        finish_reason = choices[0].get("finish_reason")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise self._map_error(exc, self.base) from exc

        content, embedded_reason = split_reasoning("".join(content_parts))
        reasoning = "\n".join(reasoning_parts) or embedded_reason
        return LLMResponse(
            content=content, model=model, provider=self.name,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            finish_reason=finish_reason, reasoning=reasoning,
            raw_meta={"endpoint_type": self.type},
        )


class LMStudioProvider(OpenAICompatibleProvider):
    """LM Studio local server (OpenAI-compatible /v1 API)."""
    type = "lmstudio"


class LlamaCppProvider(OpenAICompatibleProvider):
    """llama.cpp server (OpenAI-compatible /v1 API)."""
    type = "llamacpp"
