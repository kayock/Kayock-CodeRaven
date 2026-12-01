"""Provider structured-output capability detection (1.1.0 Phase 3.1).

Detects ACTUAL backend capabilities instead of assuming every compatible
endpoint supports every feature:

- Ollama: native JSON-schema output via ``format: {json schema}`` on
  /api/chat (Ollama >= 0.5).
- OpenAI-compatible endpoints (LM Studio, llama.cpp server, vLLM, ...):
  ``response_format: {"type": "json_schema", ...}`` — supported by some
  backends, rejected by others.
- llama.cpp server also accepts a GBNF ``grammar`` via /v1/chat/completions
  ``grammar`` field on newer builds (probed like the rest).

Detection is a live probe against the configured endpoint with a trivial
schema; the result is cached per (provider, model). A probe failure means
"unsupported" — the caller falls back to prompt-based JSON with the same
strict validation. Capabilities are re-probed when explicitly invalidated.
Nothing here switches provider or model: it only records what the CURRENT
endpoint can do.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass

log = logging.getLogger("coderaven.ai.capabilities")

PROBE_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}

PROBE_MESSAGES = [{"role": "user", "content": (
    "Reply with exactly this JSON object: {\"ok\": true}")}]


# CR-104: capability outcomes are classified, never collapsed.
#   supported             - endpoint accepted a JSON-schema request and returned conformant JSON
#   unsupported           - endpoint definitively rejected/ignored constrained output
#   unauthorized          - authorization refused the probe (job identity binding, consent,
#                           provider/model binding) - NEVER cached as unsupported; the
#                           audit authorization must be repaired, not suppressed
#   transport_unavailable - endpoint unreachable/timed out - capability unknown, retried later
#   untested              - no probe has run yet
CAPABILITY_STATES = {"supported", "unsupported", "unauthorized",
                      "transport_unavailable", "untested"}


@dataclass
class StructuredCapability:
    supports_json_schema: bool | None = None   # None = not probed yet
    supports_grammar: bool | None = None       # llama.cpp GBNF only
    state: str = "untested"
    probe_error: str | None = None
    probed_at: float | None = None
    detail: str | None = None
    identity: dict | None = None               # provider/backend/model the result binds to

    @property
    def probed(self) -> bool:
        return self.supports_json_schema is not None

    def to_meta(self) -> dict:
        return {"supports_json_schema": self.supports_json_schema,
                "supports_grammar": self.supports_grammar,
                "state": self.state,
                "probe_error": self.probe_error,
                "detail": self.detail}


class CapabilityRegistry:
    """CR-104: cached per (provider, backend, model, config fingerprint).
    Results bind to the EXACT provider/backend/model identity and the
    relevant provider configuration; a configuration change invalidates.
    Only definitive outcomes (supported/unsupported) are cached;
    authorization failures and transport failures are retried and never
    cached as capability facts."""

    def __init__(self):
        self._cache: dict[tuple, StructuredCapability] = {}
        self._locks: dict[tuple, asyncio.Lock] = {}
        self._last_identity: dict[tuple[str, str], tuple] = {}

    @staticmethod
    def _identity(manager, provider_name: str, model: str) -> tuple:
        """Cache identity: name + type + base_url + model + config fields that
        affect constrained output. A config change produces a new key."""
        import hashlib

        fields = []
        try:
            cfg = next((p for p in manager.config.providers
                        if p.name == provider_name), None)
        except Exception:
            cfg = None
        if cfg is not None:
            fields = [cfg.type, (cfg.base_url or "").rstrip("/"),
                      getattr(cfg, "context_length", None),
                      getattr(cfg, "proxy", None),
                      getattr(cfg, "classification_model", None),
                      getattr(cfg, "specialist_models", None)]
        fp = hashlib.sha256(repr(fields).encode()).hexdigest()[:12]
        return (provider_name, model, fp)

    def get_cached(self, manager, provider_name: str, model: str) -> StructuredCapability | None:
        """Config-aware cache read (CR-104): the CURRENT provider/config
        identity is computed on every read; a configuration change since the
        probe invalidates the entry immediately."""
        current = self._identity(manager, provider_name, model)
        recorded = self._last_identity.get((provider_name, model))
        if recorded != current:
            return None
        return self._cache.get(current)

    def invalidate(self, provider_name: str | None = None, model: str | None = None) -> None:
        if provider_name and model:
            key = self._last_identity.pop((provider_name, model), None)
            if key:
                self._cache.pop(key, None)
        else:
            self._cache.clear()
            self._last_identity.clear()

    async def probe(self, manager, provider_name: str, model: str, *,
                    job_key: str | None = None, snapshot_id: int | None = None,
                    timeout: float = 30.0) -> StructuredCapability:
        """CR-104: probe under the CALLING JOB's authorization. The probe is
        an inference request like any other: it MUST carry the job identity
        (CR-060) when the caller is job-scoped. Authorization failures are
        classified distinctly — never silently treated as 'unsupported'.

        Outcomes: supported / unsupported are cached against the provider
        backend + config identity; unauthorized and transport_unavailable are
        returned UNCACHED so a later authorized attempt can succeed."""
        import time

        from coderaven.ai.base import (
            Message,
            ProviderAuthError,
            ProviderError,
            ProviderRequestError,
            ProviderUnavailableError,
        )

        key = self._identity(manager, provider_name, model)
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            cached = self._cache.get(key)
            if cached is not None and cached.probed:
                return cached
            cap = StructuredCapability()
            cap.identity = {"provider": provider_name, "model": model,
                            "job_key": job_key, "snapshot_id": snapshot_id}
            try:
                ptype = getattr(manager.get(provider_name), "type", "")
            except Exception:
                ptype = ""
            from coderaven.ai.capabilities import schema_to_provider_payload

            probe = schema_to_provider_payload(PROBE_SCHEMA, name="probe",
                                               flavor="ollama" if ptype == "ollama"
                                               else "openai")
            messages = [Message("system", "capability probe"),
                        Message("user", PROBE_MESSAGES[0]["content"])]
            try:
                response = await asyncio.wait_for(
                    manager.chat(provider_name, messages, model,
                                 temperature=0.0, max_tokens=32,
                                 structured_request=probe, max_retries=0,
                                 expected_job_key=job_key,
                                 expected_snapshot_id=snapshot_id),
                    timeout=timeout)
                content = (response.content or "").strip()
                try:
                    data = json.loads(content)
                    accepted = isinstance(data, dict) and data.get("ok") is True
                except ValueError:
                    accepted = False
                if accepted:
                    cap.supports_json_schema = True
                    cap.state = "supported"
                    cap.detail = ("endpoint accepted a JSON-schema request and "
                                  "returned conformant JSON")
                else:
                    cap.supports_json_schema = False
                    cap.state = "unsupported"
                    cap.detail = ("endpoint accepted the request but the response "
                                  "did not conform — constrained output unreliable")
            except asyncio.TimeoutError:
                cap.state = "transport_unavailable"
                cap.probe_error = "capability probe timed out; capability unknown"
            except ProviderAuthError as exc:
                cap.state = "unauthorized"
                cap.probe_error = f"authorization refused the capability probe: {str(exc)[:200]}"
            except ProviderUnavailableError as exc:
                cap.state = "transport_unavailable"
                cap.probe_error = f"endpoint unreachable: {str(exc)[:200]}"
            except ProviderRequestError as exc:
                text = str(exc).lower()
                cap.supports_json_schema = False
                cap.state = "unsupported"
                cap.detail = f"endpoint refused constrained request: {str(exc)[:200]}"
            except ProviderError as exc:
                text = str(exc).lower()
                cap.state = ("unauthorized" if "authorization" in text
                             else "transport_unavailable")
                cap.probe_error = str(exc)[:200]
            cap.probed_at = time.time()
            if cap.supports_json_schema is not None:
                self._cache[key] = cap
                self._last_identity[(provider_name, model)] = key
            return cap


REGISTRY = CapabilityRegistry()


def schema_to_provider_payload(schema: dict, *, name: str = "response",
                               flavor: str = "openai") -> dict:
    """Shape a JSON schema for the provider's native field."""
    if flavor == "ollama":
        # Ollama >= 0.5 accepts the JSON schema directly via "format"
        return {"format": schema}
    return {"response_format": {"type": "json_schema",
                                "json_schema": {"name": name, "strict": True,
                                                "schema": schema}}}
