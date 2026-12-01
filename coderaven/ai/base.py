"""AI provider abstractions: message types, responses, and provider errors.

Providers never fabricate responses. When an endpoint is unreachable or a
model missing, the failure is explicit and surfaced to the audit engine.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

log = logging.getLogger("coderaven.ai")

StreamCallback = Callable[[str], None]


@dataclass
class Message:
    role: str                 # system | user | assistant
    content: str

    def to_dict(self) -> dict:
        return {"role": self.role, "content": self.content}


@dataclass
class LLMResponse:
    content: str
    model: str
    provider: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    finish_reason: str | None = None
    reasoning: str | None = None      # thinking-model channel, kept separate
    raw_meta: dict = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class ProviderError(Exception):
    """Base provider failure (message is safe to surface to users)."""


class ProviderUnavailableError(ProviderError):
    """Endpoint unreachable / not running."""


class ProviderAuthError(ProviderError):
    """Authentication refused by the endpoint."""


class ModelNotFoundError(ProviderError):
    """Requested model is not offered by the endpoint."""


class ProviderRequestError(ProviderError):
    """Endpoint rejected the request (bad params, context overflow...)."""


def estimate_tokens(text: str) -> int:
    """Cheap token estimate (~4 chars/token). Used for context budgeting only;
    real usage comes from provider usage fields."""
    return max(1, (len(text) + 3) // 4)


class BaseProvider:
    """Contract implemented by every provider integration."""

    name: str = "base"
    type: str = "base"

    def __init__(self, cfg, timeout: float = 600.0):
        self.cfg = cfg
        self.timeout = timeout

    @property
    def base_url(self) -> str:
        return (self.cfg.base_url or "").rstrip("/")

    def _api_key(self) -> str | None:
        import os

        env_name = getattr(self.cfg, "api_key_env", None)
        if not env_name:
            return None
        key = os.environ.get(env_name)
        return key or None

    async def list_models(self) -> list[dict]:
        raise NotImplementedError

    async def chat(self, messages: list[Message], model: str, *,
                   temperature: float, max_tokens: int,
                   stream_cb: StreamCallback | None = None,
                   cancel_event: asyncio.Event | None = None,
                   structured_request: dict | None = None) -> LLMResponse:
        """``structured_request`` carries provider-native constrained-output
        payload keys (e.g. Ollama ``{"format": schema}`` or OpenAI-compatible
        ``{"response_format": {...}}``) shaped by capabilities.schema_to_
        provider_payload. Providers that do not recognize the keys MUST
        reject the request (the endpoint refuses — never a silent plain
        generation) — Phase 3.1."""
        raise NotImplementedError

    async def test_connection(self) -> dict:
        """Endpoint connectivity probe used by the Model Management UI."""
        import time as _time

        t0 = _time.monotonic()
        try:
            models = await self.list_models()
            return {"ok": True, "latency_ms": int((_time.monotonic() - t0) * 1000),
                    "models": [m.get("id") for m in models][:50]}
        except ProviderError as exc:
            return {"ok": False, "latency_ms": int((_time.monotonic() - t0) * 1000),
                    "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "latency_ms": int((_time.monotonic() - t0) * 1000),
                    "error": f"{type(exc).__name__}: {exc}"}


async def _sleep_backoff(attempt: int, base: float = 1.5, cap: float = 20.0,
                         cancel: asyncio.Event | None = None) -> None:
    delay = min(cap, base * (2 ** attempt))
    if cancel is not None:
        try:
            await asyncio.wait_for(cancel.wait(), timeout=delay)
        except TimeoutError:
            return
        raise asyncio.CancelledError("cancelled during backoff")
    await asyncio.sleep(delay)
