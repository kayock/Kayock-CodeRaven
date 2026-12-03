"""Provider manager: registry, connectivity tests, bounded retries, token
budgets, and per-provider concurrency (sequential when max 1).

Retries are bounded (default 2 retries with exponential backoff) and honour
cancellation. Token budgets are enforced per provider per 24h window using
persisted counters.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
import urllib.parse
from contextvars import ContextVar
from contextlib import contextmanager
from dataclasses import dataclass

import httpx

from coderaven.ai.base import (
    BaseProvider,
    LLMResponse,
    Message,
    ProviderError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    StreamCallback,
    estimate_tokens,
    is_timeout_error,
    reported_token_count,
)
from coderaven.ai.ollama import OllamaProvider
from coderaven.ai.openai_compat import (
    LlamaCppProvider,
    LMStudioProvider,
    OpenAICompatibleProvider,
)

log = logging.getLogger("coderaven.ai.manager")

PROVIDER_TYPES = {
    "ollama": OllamaProvider,
    "openai_compatible": OpenAICompatibleProvider,
    "lmstudio": LMStudioProvider,
    "llamacpp": LlamaCppProvider,
}


def model_inventory_contains(offered: set[str], requested: str) -> bool:
    """Ollama lists ``name:latest`` while config often uses the bare tag.

    Matching is exact plus the Ollama default-tag equivalence
    ``foo`` ↔ ``foo:latest``. Other explicit tags are not aliases.
    """
    if not requested:
        return False
    if requested in offered:
        return True
    aliases = {requested}
    if requested.endswith(":latest"):
        aliases.add(requested[: -len(":latest")])
    elif ":" not in requested:
        aliases.add(requested + ":latest")
    return bool(aliases & offered)


@dataclass(frozen=True)
class InferenceAuthorization:
    """CR-037/048: immutable inference authorization bound to its issuing
    manager instance, the job identity, the provider, model, NORMALIZED
    destination, explicit proxy routing and the repository snapshot; the
    generation counter invalidates it after provider configuration changes.
    Chat requests validate the carried job identity against this record —
    ambient context alone never authorizes unrelated work."""
    manager_id: str
    job_key: str | None
    provider: str | None
    model: str | None
    allow_external: bool
    trusted_lan: frozenset
    scope: str
    generation: int
    destination: str | None = None      # normalized scheme://host:port/base
    proxy: str | None = None            # explicit proxy routing, if authorized
    repo_snapshot_id: int | None = None
    allowed_models: frozenset = frozenset()  # CR-106: declared same-provider routing models


_authz_var: ContextVar["InferenceAuthorization | None"] = ContextVar(
    "coderaven_inference_authz", default=None)


def _normalize_destination(url: str) -> str:
    """CR-048: normalized, comparable destination identity
    (scheme://host:port + base path without trailing slash)."""
    try:
        p = urllib.parse.urlparse(str(url or ""))
    except (ValueError, AttributeError):
        return str(url or "")
    host = (p.hostname or "").lower()
    if p.port:
        netloc = f"{host}:{p.port}"
    elif p.scheme == "https":
        netloc = host
    else:
        netloc = f"{host}:80"
    path = (p.path or "").rstrip("/")
    return f"{p.scheme}://{netloc}{path}"


def _endpoint_host(url: str) -> str:
    """CR-032: robust URL parsing — returns the host or '' when invalid."""
    try:
        parsed = urllib.parse.urlparse(url)
        return (parsed.hostname or "").lower()
    except (ValueError, AttributeError):
        return ""


def classify_endpoint(url: str) -> str:
    """CR-032: classify an inference destination with REAL URL parsing.

    loopback  — localhost / 127.0.0.0/8 / ::1 (local-first, no consent needed)
    lan       — RFC1918 / link-local IPs (explicitly trusted LAN endpoints)
    external  — everything else (requires allow_external consent)
    invalid   — missing host or non-http(s) scheme (always refused)
    """
    if not url or not str(url).strip():
        return "invalid"
    try:
        parsed = urllib.parse.urlparse(str(url))
    except (ValueError, AttributeError):
        return "invalid"
    if parsed.scheme not in ("http", "https"):
        return "invalid"
    host = (parsed.hostname or "").lower()
    if not host:
        return "invalid"
    if host in ("localhost", "::1", "[::1]") or host.endswith(".localhost"):
        return "loopback"
    try:
        import ipaddress

        ip = ipaddress.ip_address(host)
    except ValueError:
        return "external"          # named host that is not loopback → external
    if ip.is_loopback:
        return "loopback"
    if ip.is_private or ip.is_link_local:
        return "lan"
    return "external"


class ProviderManager:
    def __init__(self, config, db, events=None):
        self.config = config
        self.db = db
        self.events = events
        self._providers: dict[str, BaseProvider] = {}
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._usage_lock = asyncio.Lock()
        # CR-037: authorization generation MUST exist before provider loading
        # (loading itself bumps it)
        self._authz_generation = 0
        # CR-048: authorization is scoped to the ISSUING manager instance —
        # a context created by another manager never authorizes here
        self.instance_id = uuid.uuid4().hex
        for pcfg in config.providers:
            if not pcfg.enabled:
                continue
            cls = PROVIDER_TYPES.get(pcfg.type)
            if not cls:
                log.warning("unknown provider type %r for provider %r — skipped", pcfg.type, pcfg.name)
                continue
            provider = cls(pcfg, timeout=pcfg.timeout)
            self._providers[pcfg.name] = provider
            self._semaphores[pcfg.name] = asyncio.Semaphore(
                max(1, int(getattr(config.audit, "max_concurrent_agents", 2))))
        try:
            self.recover_abandoned_reservations()
        except Exception:  # never block startup on ledger recovery
            log.exception("token reservation recovery failed")
        # CR-032/037: any provider reconfiguration bumps the authorization
        # generation — every EXISTING context becomes stale and is refused
        # until the engine re-authorizes. Nothing shared is mutated, so
        # concurrent jobs cannot clobber each other.
        self._authz_generation += 1

    # -------------------------------------------------------------- registry
    @property
    def providers(self) -> dict[str, BaseProvider]:
        return self._providers

    def get(self, name: str | None) -> BaseProvider:
        """Resolve a provider. CR-012: an EXPLICITLY requested unknown provider
        raises — silently falling back to the first configured provider would
        transmit source to an unintended endpoint. The default provider is
        used only when the caller requested none."""
        if name:
            if name in self._providers:
                return self._providers[name]
            raise ProviderError(
                f"provider {name!r} is not configured (available: "
                f"{sorted(self._providers) or 'none'}) — refusing to fall back to "
                "another endpoint; source would leave for an unintended provider")
        if self._providers:
            return next(iter(self._providers.values()))
        raise ProviderUnavailableError("no AI providers configured")

    def is_external(self, name: str | None) -> bool:
        """CR-012: True when the provider endpoint is NOT local-first."""
        try:
            provider = self.get(name)
        except ProviderError:
            return False
        return classify_endpoint(getattr(provider.cfg, "base_url", "")) != "loopback"

    # ------------------------- CR-032/CR-037 authorization ----------------
    @contextmanager
    def inference_context(self, *, job_key: str | None = None,
                          provider: str | None = None, model: str | None = None,
                          allow_external: bool = False,
                          trusted_lan: list[str] | None = None,
                          scope: str = "audit",
                          repo_snapshot_id: int | None = None,
                          required_destination: str | None = None,
                          allow_changed_destination: bool = False,
                          allowed_models: list[str] | None = None):
        """CR-037: IMMUTABLE, JOB-SCOPED authorization carried in a ContextVar.

        Replaces the 1.0.2 shared mutable `self._authorization` dict, which
        allowed concurrent jobs to overwrite or clear each other's
        authorization. Each audit stage now runs inside this context manager:
        every task it spawns (specialist agents, verification, structured
        repair, benchmarks, resumed jobs) inherits exactly ITS OWN
        authorization; no job's completion, cancellation or stage change can
        touch another job's context. Authorization is bound to the exact
        provider, model, destination policy and permitted scope.
        """
        destination = proxy = None
        if provider:
            target = self._providers.get(provider)
            if target is not None:
                # CR-048/064: bind the NORMALIZED destination and explicit
                # proxy routing at authorization time. A REQUIRED destination
                # (recorded by the original audit) overrides the current
                # configuration binding: if the provider now points elsewhere,
                # every request is refused unless freshly re-authorized.
                current = _normalize_destination(
                    getattr(target.cfg, "base_url", "") or "")
                if required_destination and not allow_changed_destination:
                    required_norm = _normalize_destination(required_destination)
                    if current != required_norm:
                        raise ProviderError(
                            f"provider {provider!r} configuration changed: the "
                            f"original audit authorized destination "
                            f"{required_norm!r} but it now targets {current!r} — "
                            "fresh explicit authorization required (CR-064)")
                    destination = required_norm
                elif required_destination:
                    # the operator explicitly re-authorized the change (CR-064):
                    # bind the NEW current destination so it is immutable for
                    # this context (further mutations are still refused)
                    destination = current
                else:
                    destination = current
                proxy = getattr(target.cfg, "proxy", None) or None
        elif required_destination:
            # no named provider: a recorded destination still binds the policy
            destination = _normalize_destination(required_destination)
        authz = InferenceAuthorization(
            manager_id=self.instance_id,
            job_key=job_key, provider=provider, model=model,
            allow_external=bool(allow_external),
            trusted_lan=frozenset(trusted_lan or ()),
            scope=scope, generation=self._authz_generation,
            destination=destination, proxy=proxy,
            repo_snapshot_id=repo_snapshot_id,
            allowed_models=frozenset(allowed_models or ()))
        token = _authz_var.set(authz)
        try:
            yield authz
        finally:
            _authz_var.reset(token)

    def _authorize_inference(self, provider, model: str, *,
                             expected_job_key: str | None = None,
                             expected_snapshot_id: int | None = None) -> None:
        """CR-032/037/038: centralized, fail-closed gate for EVERY
        source-bearing inference request — specialist agents, verification,
        structured-output repair, retries, benchmarks and resumed audits all
        funnel through manager.chat, so this is the one enforcement point.

        CR-038: authorization IDENTITY (provider, model, context validity) is
        enforced FIRST for every destination class — a loopback destination
        must not bypass explicit provider/model restrictions. Only after
        identity does destination-specific transmission policy apply.
        """
        authz = _authz_var.get()
        if authz is None:
            raise ProviderError(
                "no inference authorization context — source-bearing inference must "
                "run inside manager.inference_context for a specific job (fail closed)")
        if authz.manager_id != self.instance_id:
            # CR-048: a context issued by a DIFFERENT manager instance must
            # never authorize inference here (shared ContextVar across
            # managers in one process would otherwise leak authorization)
            raise ProviderError(
                "inference authorization was issued by a different manager "
                "instance — refusing (fail closed)")
        if authz.generation != self._authz_generation:
            # CR-037: provider configuration changed after this context was
            # created — stale authorization is refused everywhere
            raise ProviderError(
                "inference authorization is stale: provider configuration changed "
                "after this job's context was created — re-authorize (fail closed)")
        # CR-048/060: the REQUEST carries its identity — and it MUST. A
        # context that binds a job or snapshot refuses requests that do not
        # carry the corresponding binding (missing identity is a refusal,
        # not a silent pass), so inherited or stale contexts cannot
        # authorize unrelated work and production callers cannot forget it
        if authz.job_key and not expected_job_key:
            raise ProviderError(
                "inference request identity binding missing: this authorization "
                "is job-scoped and every request must declare its job (CR-060)")
        if expected_job_key and authz.job_key and expected_job_key != authz.job_key:
            raise ProviderError(
                f"inference authorized for job {authz.job_key!r} but the request "
                f"declares job {expected_job_key!r} — refusing cross-job misuse")
        if authz.repo_snapshot_id is not None and expected_snapshot_id is None:
            raise ProviderError(
                "inference request snapshot binding missing: this authorization "
                "is snapshot-scoped and every request must declare its snapshot "
                "(CR-060)")
        if (expected_snapshot_id is not None and authz.repo_snapshot_id is not None
                and int(expected_snapshot_id) != int(authz.repo_snapshot_id)):
            raise ProviderError(
                f"inference authorized for snapshot {authz.repo_snapshot_id} but the "
                f"request targets snapshot {expected_snapshot_id} — refusing "
                "cross-snapshot misuse")
        # ---- identity checks (ALL destination classes, CR-038) ----
        if authz.provider and provider.name != authz.provider:
            raise ProviderError(
                f"inference authorized for provider {authz.provider!r} but request "
                f"targets {provider.name!r} — refusing silent provider switch")
        if authz.model and model and model != authz.model:
            # CR-106: an EXPLICITLY DECLARED same-provider model set
            # (persisted in the authorization BEFORE execution) may be
            # targeted for classification routing — anything else remains a
            # refused silent model switch.
            declared = set(getattr(authz, "allowed_models", None) or [])
            if model not in declared:
                raise ProviderError(
                    f"inference authorized for model {authz.model!r} but request "
                    f"targets {model!r} — refusing silent model switch")
        # ---- normalized destination validation (CR-038) ----
        raw_url = getattr(provider.cfg, "base_url", "") or ""
        try:
            parsed = urllib.parse.urlparse(str(raw_url))
        except (ValueError, AttributeError):
            parsed = None
        if (parsed is None or parsed.scheme not in ("http", "https")
                or not (parsed.hostname or "").strip()):
            raise ProviderError(
                f"provider {provider.name!r} has a malformed endpoint URL "
                f"({raw_url!r}) — refusing to send source (fail closed)")
        endpoint_class = classify_endpoint(raw_url)
        # ---- CR-048: destination and proxy routing must match the ----
        # ---- authorization binding exactly ----
        actual_destination = _normalize_destination(raw_url)
        if authz.destination is not None and actual_destination != authz.destination:
            raise ProviderError(
                f"endpoint mutated after authorization: authorized destination "
                f"{authz.destination!r} but provider now targets "
                f"{actual_destination!r} — refusing unauthorized endpoint change")
        actual_proxy = getattr(provider.cfg, "proxy", None) or None
        if actual_proxy != authz.proxy:
            # proxy routing is part of the authorization policy: enabling,
            # disabling or CHANGING a proxy without re-authorization is
            # refused (CR-043/048)
            raise ProviderError(
                f"proxy routing does not match the authorization: authorized "
                f"proxy {authz.proxy!r} but provider routes via "
                f"{actual_proxy!r} — refusing unauthorized routing change")
        # ---- destination transmission policy (identity already proven) ----
        if endpoint_class == "loopback":
            # convenient locally, but identity restrictions above still held
            return
        if endpoint_class == "lan":
            host = (parsed.hostname or "").lower()
            if authz.allow_external or host in authz.trusted_lan:
                return
            raise ProviderError(
                f"provider {provider.name!r} targets LAN endpoint {host!r} which is "
                "not explicitly trusted (trusted_lan_endpoints) and external inference "
                "is not authorized — refusing to transmit source")
        if endpoint_class == "invalid":
            raise ProviderError(
                f"provider {provider.name!r} endpoint classifies as invalid "
                f"({raw_url!r}) — refusing to send source")
        # external
        if not authz.allow_external:
            raise ProviderError(
                f"provider {provider.name!r} is an EXTERNAL endpoint "
                f"({raw_url}) and the current authorization lacks allow_external "
                "consent — refusing to transmit source (fail closed)")

    def default_provider_name(self) -> str | None:
        return next(iter(self._providers), None)

    def default_model_for(self, provider_name: str | None) -> str | None:
        for pcfg in self.config.providers:
            if pcfg.name == provider_name and pcfg.default_model:
                return pcfg.default_model
        return None

    def has_usable_model(self) -> bool:
        """True when at least one enabled provider has a model configured."""
        return any(p.enabled and p.default_model for p in self.config.providers)

    async def verify_endpoint_model(self, provider_name: str | None,
                                    model: str | None,
                                    allow_unverified_discovery: bool = False) -> dict:
        """CR-012: verify model and endpoint identity BEFORE an audit transmits
        any source. Discovery is best-effort (an endpoint may not implement it);
        when discovery works and the model is absent, auditing is refused."""
        provider = self.get(provider_name)
        resolved_model = model or self.default_model_for(provider.name) or ""
        if not resolved_model:
            raise ProviderError(f"no model configured for provider {provider.name!r}")
        try:
            models = await provider.list_models()
        except ProviderError as exc:
            # CR-034: failed discovery is NOT successful verification
            return {"ok": False, "verified": False, "status": "discovery_failed",
                    "model": resolved_model, "endpoint": getattr(provider.cfg, "base_url", ""),
                    "external": self.is_external(provider.name),
                    "error": f"model discovery failed: {exc}"}
        ids = {m.get("id") for m in (models or []) if isinstance(m, dict) and m.get("id")}
        if not ids:
            # CR-034: an EMPTY inventory is never "verified". Endpoints that
            # cannot advertise models may proceed only with explicit consent,
            # and the result says UNVERIFIED — never verified.
            if allow_unverified_discovery:
                return {"ok": True, "verified": False, "status": "empty_inventory_accepted",
                        "model": resolved_model, "endpoint": getattr(provider.cfg, "base_url", ""),
                        "external": self.is_external(provider.name),
                        "note": "endpoint advertises no models; proceeding under explicit "
                                "allow_unverified_model_discovery consent — identity UNVERIFIED"}
            return {"ok": False, "verified": False, "status": "empty_inventory",
                    "model": resolved_model, "endpoint": getattr(provider.cfg, "base_url", ""),
                    "external": self.is_external(provider.name),
                    "error": "endpoint returned an EMPTY model inventory — model identity "
                             "cannot be verified; pass allow_unverified_model_discovery "
                             "consent to proceed with an explicitly unverified model"}
        if not model_inventory_contains(ids, resolved_model):
            return {"ok": False, "verified": False, "status": "model_not_offered",
                    "model": resolved_model, "endpoint": getattr(provider.cfg, "base_url", ""),
                    "external": self.is_external(provider.name),
                    "error": f"model {resolved_model!r} not offered by {provider.name!r} "
                             f"(available: {sorted(ids)[:8]})"}
        return {"ok": True, "verified": True, "status": "model_verified",
                "model": resolved_model, "endpoint": getattr(provider.cfg, "base_url", ""),
                "external": self.is_external(provider.name)}

    # ----------------------------------------------------------- connectivity
    async def test_provider(self, name: str) -> dict:
        try:
            provider = self.get(name)
        except ProviderError as exc:
            return {"ok": False, "error": str(exc)}
        return await provider.test_connection()

    async def discover_models(self, name: str) -> list[dict]:
        return await self.get(name).list_models()

    # ------------------------------------------------------------------ budget
    def _budget(self, provider_name: str) -> int:
        pcfg = next((p for p in self.config.providers if p.name == provider_name), None)
        return int(getattr(pcfg, "daily_token_budget", 0) or 0)

    def _usage_24h(self, provider_name: str) -> int:
        """CR-021: authoritative ledger = actual usage + outstanding (unreconciled)
        reservations from token_usage_log / token_reservations. agent_runs is a
        reporting view, not the enforcement ledger."""
        row = self.db.query_one(
            "SELECT COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS used "
            "FROM token_usage_log WHERE provider = ? AND ts > ?",
            (provider_name, time.time() - 86400))
        used = int(row["used"] or 0) if row else 0
        res = self.db.query_one(
            "SELECT COALESCE(SUM(estimated_tokens), 0) AS n FROM token_reservations "
            "WHERE provider = ? AND reconciled = 0 AND ts > ?",
            (provider_name, time.time() - 86400))
        return used + int(res["n"] or 0) if res else used

    def reserve_budget(self, provider_name: str, estimated_tokens: int) -> int | None:
        """CR-021/CR-033: atomic reservation under BEGIN IMMEDIATE — safe
        across SEPARATE database connections, not just async tasks sharing
        one manager. Check + insert happen inside one write transaction, so
        concurrent processes cannot collectively overspend.
        Returns the reservation id (or None when no budget applies)."""
        budget = self._budget(provider_name)
        if budget <= 0:
            return None
        # 1.1.11 audit: the raw BEGIN IMMEDIATE under db._lock bypassed the
        # CR-149 transaction architecture — on the shared connection it
        # collided with any open owned transaction ("cannot start a
        # transaction within a transaction") and let concurrent writes
        # join/commit its transaction. Routed through the owned
        # transaction: atomic, thread-safe, no premature commits.
        with self.db.transaction():
            used = self._usage_24h(provider_name)
            if used + max(0, estimated_tokens) > budget:
                raise ProviderError(
                    f"provider {provider_name!r} daily token budget exhausted "
                    f"({used} used + {estimated_tokens} estimated > {budget} in 24h)")
            rid = self.db.execute(
                "INSERT INTO token_reservations (provider, estimated_tokens, reconciled, state, ts) "
                "VALUES (?, ?, 0, 'open', ?)",
                (provider_name, max(0, estimated_tokens), time.time()))
        return int(rid)

    def reconcile_budget(self, reservation_id: int | None, provider_name: str,
                         model: str, usage_state: str,
                         prompt_tokens: int = 0, completion_tokens: int = 0,
                         est_prompt: int = 0, est_completion: int = 0,
                         job_id: int | None = None,
                         agent_run_id: int | None = None) -> None:
        """CR-033: ATOMIC and IDEMPOTENT reconciliation — the reservation
        release and the usage record happen in ONE transaction guarded by
        `state='open'`, so crashes/retries/concurrent calls can never
        double-count or lose a reservation.

        usage_state (conservative accounting):
          reported        — provider reported actual usage
          estimated       — provider reported nothing; recorded estimates
          unknown         — cancelled mid-request; consumption uncertain
          failed_possible — request may have been processed despite the error
          timeout         — deadline expiry (P0.3): recorded with kind='timeout'
                            so timeout rows are distinguishable from failures
          none            — request never sent (no usage recorded)
        Documented limitation: exact budget enforcement is impossible when a
        provider does not report usage metadata; estimates (~4 chars/token)
        are recorded with kind='estimated' and may under/over-count.
        ``job_id`` (P0.5) binds the usage row to its audit job for operator
        diagnostics; it is advisory bookkeeping, not authorization."""
        # 1.1.11 audit: same lock-bypass defect as reserve_budget — the
        # reconcile runs inside the owned transaction now (atomic +
        # idempotent under the CR-149 architecture).
        with self.db.transaction():
            if reservation_id is not None:
                changed = self.db.execute_rowcount(
                    "UPDATE token_reservations SET state = 'reconciled', reconciled = 1 "
                    "WHERE id = ? AND state = 'open'", (reservation_id,))
                if changed == 0:
                    # already reconciled (crash retry / concurrent call) —
                    # idempotent no-op, never double-count
                    return
            if usage_state == "none":
                return
            if usage_state in {"reported", "partial"}:
                p, c, kind = prompt_tokens, completion_tokens, usage_state
            elif usage_state == "estimated":
                p, c, kind = est_prompt, est_completion, "estimated"
            elif usage_state == "unknown":
                p, c, kind = est_prompt, est_completion, "unknown"
            elif usage_state == "timeout":
                p, c, kind = est_prompt, est_completion, "timeout"
            elif usage_state == "failed_possible":
                p, c, kind = est_prompt, est_completion, "failed"
            else:
                p, c, kind = est_prompt, est_completion, "unknown"
            self.db.execute(
                "INSERT INTO token_usage_log (provider, model, prompt_tokens, "
                "completion_tokens, ts, kind, reservation_id, job_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (provider_name, model, max(0, p), max(0, c), time.time(), kind,
                 reservation_id, job_id))
            if agent_run_id is not None:
                self.db.execute(
                    "UPDATE agent_runs SET prompt_tokens = COALESCE(prompt_tokens, 0) + ?, "
                    "completion_tokens = COALESCE(completion_tokens, 0) + ? WHERE id = ?",
                    (max(0, p), max(0, c), agent_run_id))

    def _record_usage_sync(self, provider_name: str, model: str,
                           prompt_tokens: int, completion_tokens: int) -> None:
        self.db.execute(
            "INSERT INTO token_usage_log (provider, model, prompt_tokens, completion_tokens, ts) "
            "VALUES (?, ?, ?, ?, ?)",
            (provider_name, model, max(0, prompt_tokens), max(0, completion_tokens), time.time()))

    async def _record_usage(self, provider_name: str, model: str,
                            prompt_tokens: int, completion_tokens: int) -> None:
        async with self._usage_lock:
            self._record_usage_sync(provider_name, model, prompt_tokens, completion_tokens)

    # -------------------------------------------------------------------- chat
    def _job_id_for_events(self, expected_job_key: str | None) -> int | None:
        """P0.5: parse the numeric job id from a ``job:<id>`` binding so the
        provider layer can publish inference diagnostics onto the job's SSE
        stream (the manager itself has no job context)."""
        if not expected_job_key or not expected_job_key.startswith("job:"):
            return None
        try:
            return int(expected_job_key[4:])
        except ValueError:
            return None

    def _publish_inference_event(self, job_id: int | None, level: str,
                                 message: str, data: dict | None = None) -> None:
        if job_id is None or self.events is None:
            return
        try:
            self.events.publish(job_id, level, message, stage="ai_analysis",
                                data=data or {})
        except Exception:
            pass

    async def chat(self, provider_name: str | None, messages: list[Message],
                   model: str | None, *, temperature: float,
                   max_tokens: int, stream_cb: StreamCallback | None = None,
                   cancel_event: asyncio.Event | None = None,
                   max_retries: int = 2,
                   expected_job_key: str | None = None,
                   expected_snapshot_id: int | None = None,
                   structured_request: dict | None = None,
                   agent_run_id: int | None = None) -> LLMResponse:
        provider = self.get(provider_name)
        if not model:
            model = self.default_model_for(provider.name) or ""
        if not model:
            raise ProviderError(f"no model configured for provider {provider.name!r}")
        # CR-032/037: THE centralized, fail-closed authorization gate is
        # revalidated before EVERY attempt below (after the concurrency slot
        # is acquired and before each retry) — a configuration change or
        # stale context mid-audit is refused immediately.
        # CR-021: reserve estimated tokens atomically BEFORE acquiring the
        # inference slot; reconcile with actuals afterwards. Estimation limit:
        # input size ~4 chars/token, output bounded by max_tokens — disclosed
        # in the ledger, never used to silently shrink configured limits.
        est_in = sum(estimate_tokens(m.content) for m in messages)
        reservation = self.reserve_budget(provider.name, est_in + max_tokens)
        sem = self._semaphores[provider.name]
        last_error: ProviderError | None = None
        event_job_id = self._job_id_for_events(expected_job_key)
        attempts_used = 0
        t0 = time.monotonic()
        for attempt in range(max_retries + 1):
            if cancel_event is not None and cancel_event.is_set():
                self.reconcile_budget(reservation, provider.name, model, "none")
                raise asyncio.CancelledError("cancelled before inference")
            attempts_used = attempt + 1
            dispatched = False
            try:
                async with sem:
                    if cancel_event is not None and cancel_event.is_set():
                        self.reconcile_budget(reservation, provider.name, model, "none")
                        raise asyncio.CancelledError("cancelled during acquisition")
                    # CR-037: revalidate AFTER acquiring the concurrency slot
                    # and before EVERY retry — fail closed on stale/absent
                    # authorization or provider/model/destination drift
                    self._authorize_inference(provider, model,
                                              expected_job_key=expected_job_key,
                                              expected_snapshot_id=expected_snapshot_id)
                    dispatched = True
                    response = await provider.chat(
                        messages, model, temperature=temperature,
                        max_tokens=max_tokens, stream_cb=stream_cb,
                        cancel_event=cancel_event,
                        structured_request=structured_request)
                reported_in = reported_token_count(response.prompt_tokens)
                reported_out = reported_token_count(response.completion_tokens)
                actuals = (reported_in is not None) + (reported_out is not None)
                kind = ("estimated", "partial", "reported")[actuals]
                response.prompt_tokens = est_in if reported_in is None else reported_in
                response.completion_tokens = max_tokens if reported_out is None else reported_out
                self.reconcile_budget(
                    reservation, provider.name, model, kind,
                    response.prompt_tokens, response.completion_tokens,
                    est_prompt=est_in, est_completion=max_tokens,
                    job_id=event_job_id, agent_run_id=agent_run_id)
                response.raw_meta.update(usage_kind=kind, reported_prompt_tokens=reported_in,
                                         reported_completion_tokens=reported_out,
                                         prompt_tokens_estimated=reported_in is None,
                                         completion_tokens_estimated=reported_out is None)
                return response
            except asyncio.CancelledError:
                # CR-033: cancellation mid-request → consumption UNKNOWN;
                # conservative estimate recorded, reservation released once
                self.reconcile_budget(reservation, provider.name, model,
                                      "unknown" if dispatched else "none",
                                      est_prompt=est_in, est_completion=max_tokens,
                                      job_id=event_job_id, agent_run_id=agent_run_id)
                raise
            except ProviderError as exc:
                # P0.3: deadline expiry is NOT an outage. Retrying a
                # 600-second timeout up to three times produced job 65's
                # 30-minute silent stall (3 x 7293+4096 'failed' rows at
                # 600s intervals). Timeouts surface immediately with
                # diagnostics; only outage-class failures (endpoint
                # unreachable / connection refused / connect timeout) retry.
                timeout_kind = is_timeout_error(exc)
                usage_state = ("timeout" if timeout_kind else "failed_possible") if dispatched else "none"
                self.reconcile_budget(reservation, provider.name, model, usage_state,
                                      est_prompt=est_in, est_completion=max_tokens,
                                      job_id=event_job_id, agent_run_id=agent_run_id)
                last_error = exc
                retryable = (isinstance(exc, ProviderUnavailableError)
                             and not timeout_kind)
                elapsed = int(time.monotonic() - t0)
                diag = {"provider": provider.name, "model": model,
                        "attempt": attempts_used, "max_attempts": max_retries + 1,
                        "elapsed_sec": elapsed,
                        "prompt_tokens_estimate": est_in,
                        "max_tokens": max_tokens,
                        "error": str(exc)[:300],
                        "kind": "timeout" if timeout_kind else "provider_error"}
                self._publish_inference_event(
                    event_job_id, "warning",
                    f"inference failure: attempt {attempts_used}/"
                    f"{max_retries + 1} ({diag['kind']}) after {elapsed}s — "
                    f"{str(exc)[:220]}",
                    diag)
                if attempt < max_retries and retryable:
                    self._publish_inference_event(
                        event_job_id, "info",
                        f"retrying {provider.name}/{model} (outage-class "
                        f"failure {attempts_used}/{max_retries + 1}) after "
                        "backoff",
                        {"provider": provider.name, "model": model,
                         "attempt": attempts_used})
                    await _backoff_sleep(attempt, cancel_event)
                    reservation = self.reserve_budget(provider.name, est_in + max_tokens)
                    continue
                raise
            except httpx.HTTPError as exc:  # transport layer failure
                # CR-033: the provider may have processed the request despite
                # the transport error — record conservative 'failed' usage.
                # P0.3: an unmapped raw timeout (a provider that did not run
                # its own error mapping) is still a deadline expiry: recorded
                # as kind='timeout' and NOT retried.
                timeout_kind = is_timeout_error(exc)
                self.reconcile_budget(reservation, provider.name, model,
                                      "timeout" if timeout_kind else "failed_possible",
                                      est_prompt=est_in, est_completion=max_tokens,
                                      job_id=event_job_id, agent_run_id=agent_run_id)
                last_error = (ProviderTimeoutError(
                    f"{provider.name}: request timed out after "
                    f"{getattr(provider, 'timeout', 0)}s ({type(exc).__name__}) "
                    "— deadline expiry, not retried")
                    if timeout_kind else
                    ProviderUnavailableError(f"{provider.name}: {type(exc).__name__}: {exc}"))
                self._publish_inference_event(
                    event_job_id, "warning",
                    f"inference failure: attempt {attempts_used}/{max_retries + 1} "
                    f"({'timeout' if timeout_kind else 'transport error'}) — "
                    f"{str(last_error)[:200]}",
                    {"provider": provider.name, "model": model,
                     "attempt": attempts_used, "max_attempts": max_retries + 1,
                     "elapsed_sec": int(time.monotonic() - t0),
                     "prompt_tokens_estimate": est_in,
                     "error": str(last_error)[:300],
                     "kind": "timeout" if timeout_kind else "transport_error"})
                if attempt < max_retries and not timeout_kind:
                    await _backoff_sleep(attempt, cancel_event)
                    reservation = self.reserve_budget(provider.name, est_in + max_tokens)
                    continue
                raise last_error from None
            except Exception:
                # CR-040: unexpected exceptions (provider parsing, callbacks,
                # streaming implementation paths) must NOT leave the
                # reservation open. Consumption is UNKNOWN (the provider may
                # have processed the request); reconcile idempotently, then
                # re-raise the ORIGINAL failure untouched.
                self.reconcile_budget(reservation, provider.name, model,
                                      "unknown" if dispatched else "none",
                                      est_prompt=est_in, est_completion=max_tokens,
                                      job_id=event_job_id, agent_run_id=agent_run_id)
                raise
        self.reconcile_budget(reservation, provider.name, model, "failed_possible",
                              est_prompt=est_in, est_completion=max_tokens,
                              job_id=event_job_id, agent_run_id=agent_run_id)
        raise last_error or ProviderError("inference failed")

    def recover_abandoned_reservations(self, max_age: float = 3600.0) -> int:
        """CR-040: crash-recovery policy for reservations left 'open' by a
        process that died between reserve and reconcile. Conservative and
        idempotent: an open reservation with NO usage record older than
        max_age is reconciled with an ESTIMATED 'unknown'-certainty usage
        record (the request may have consumed tokens — assume it did, at the
        reserved estimate). A reservation that already has a usage record is
        marked reconciled without recording again (no double charge; the
        state='open' guard in reconcile_budget keeps this atomic across
        processes). Returns the number of recovered reservations."""
        cutoff = time.time() - max_age
        recovered = 0
        for r in self.db.query(
                "SELECT r.id, r.provider, r.estimated_tokens FROM token_reservations r "
                "WHERE r.state = 'open' AND r.ts <= ? AND NOT EXISTS ("
                "  SELECT 1 FROM token_usage_log u WHERE u.reservation_id = r.id)",
                (cutoff,)):
            self.reconcile_budget(r["id"], r["provider"], "", "unknown",
                                  est_prompt=int(r["estimated_tokens"]),
                                  est_completion=0)
            recovered += 1
        for r in self.db.query(
                "SELECT r.id FROM token_reservations r WHERE r.state = 'open' AND "
                "EXISTS (SELECT 1 FROM token_usage_log u WHERE u.reservation_id = r.id)"):
            self.db.execute(
                "UPDATE token_reservations SET state = 'reconciled', reconciled = 1 "
                "WHERE id = ? AND state = 'open'", (r["id"],))
            recovered += 1
        if recovered:
            log.warning("recovered %d abandoned token reservation(s)", recovered)
        return recovered

    # ------------------------------------------------------------- estimation
    def fits_context(self, provider_name: str | None, text: str) -> tuple[bool, int]:
        """Whether text fits the configured context window (estimated tokens)."""
        provider = self.get(provider_name)
        ctx = int(getattr(provider.cfg, "context_length", 8192))
        reserve = float(self.config.audit.context_token_reserve)
        budget = int(ctx * (1 - reserve))
        est = estimate_tokens(text)
        return est <= budget, est


async def _backoff_sleep(attempt: int, cancel_event: asyncio.Event | None) -> None:
    await asyncio.sleep(min(20.0, 1.5 * (2 ** attempt)))
    if cancel_event is not None and cancel_event.is_set():
        raise asyncio.CancelledError("cancelled during backoff")
