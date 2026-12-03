"""Agent runtime: one audit agent bound to a role, provider and model.

Handles bookkeeping (agent_runs rows, token usage), streaming progress events,
cancellation, and structured output validation. Several agents can share the
same model sequentially — concurrency is managed by the ProviderManager.
"""
from __future__ import annotations

import asyncio
import logging
import time

from pydantic import BaseModel, Field, field_validator

from coderaven.ai.base import LLMResponse, Message, estimate_tokens
from coderaven.ai.manager import ProviderManager
from coderaven.core.events import EventBus

log = logging.getLogger("coderaven.agents")

SEVERITY_VALUES = {"critical", "high", "medium", "low", "info"}


class AgentFindingModel(BaseModel):
    title: str = Field(min_length=3, max_length=300)
    severity: str
    confidence: float = Field(ge=0.0, le=1.0, default=0.5)
    category: str = Field(default="logic", max_length=40)
    file_path: str = Field(max_length=500)
    line_start: int | None = None
    line_end: int | None = None
    evidence: str | None = None
    explanation: str | None = None
    impact: str | None = None
    reproduction: str | None = None
    repair_recommendation: str | None = None
    regression_test: str | None = None

    @field_validator("severity")
    @classmethod
    def _sev(cls, v: str) -> str:
        v = v.strip().lower()
        if v not in SEVERITY_VALUES:
            raise ValueError(f"severity must be one of {sorted(SEVERITY_VALUES)}")
        return v

    @field_validator("line_start", "line_end", mode="before")
    @classmethod
    def _lines(cls, v):
        if v in (None, "", "null"):
            return None
        try:
            iv = int(v)
        except (TypeError, ValueError):
            return None
        return iv if iv >= 1 else None


class ExaminedFileModel(BaseModel):
    path: str
    fully_examined: bool = False
    notes: str | None = None


class BatchReport(BaseModel):
    findings: list[AgentFindingModel] = Field(default_factory=list)
    examined: list[ExaminedFileModel] = Field(default_factory=list)
    summary: str = ""
    limitations: list[str] = Field(default_factory=list)


class Agent:
    def __init__(self, role_key: str, manager: ProviderManager, db, events: EventBus,
                 job_id: int, *, provider_name: str | None = None,
                 model: str | None = None, temperature: float | None = None,
                 max_output_tokens: int | None = None,
                 inference_snapshot_id: int | None = None,
                 task_kind: str = "review",
                 response_mode: str | None = None,
                 constrained_output: bool | None = None):
        from coderaven.agents.roles import ROLE_MAP

        self.role = ROLE_MAP[role_key]
        # CR-106: task-specific routing among the operator's CONFIGURED
        # models for THIS provider only — routing never changes provider,
        # endpoint or destination (authorization boundary preserved).
        self.task_kind = task_kind
        self.routing_reason = None
        if (model is None and task_kind == "classification"
                and getattr(getattr(manager, "config", None), "audit", None) is not None
                and getattr(manager.config.audit, "adaptive_routing", False)):
            pcfg = next((p for p in manager.config.providers
                         if p.name == (provider_name or manager.default_provider_name())), None)
            cls_model = getattr(pcfg, "classification_model", None) if pcfg else None
            if cls_model and cls_model != manager.default_model_for(provider_name):
                model = cls_model
                self.routing_reason = (
                    f"classification task routed to configured same-provider "
                    f"model {cls_model!r}")
        # CR-105: response contract selection ("batch" comprehensive mode is
        # preserved; "compact" uses narrow small-model schemas)
        audit_cfg = getattr(getattr(manager, "config", None), "audit", None)
        self.response_mode = (response_mode
                              or getattr(audit_cfg, "response_mode", None)
                              or "batch")
        # CR-116: the constrained-generation experimental switch — None/True
        # uses provider-native constrained output when the capability probe
        # supports it; False genuinely disables it for this agent (prompt-only
        # path) so ablation arms differ in ACTUAL provider requests.
        self.constrained_output = True if constrained_output is None \
            else bool(constrained_output)
        self.manager = manager
        self.db = db
        self.events = events
        self.job_id = job_id
        # CR-060: every source-bearing inference request CARRIES its identity
        # (job + snapshot). The job binding is mandatory whenever the agent
        # belongs to a job; the snapshot binding is supplied by production
        # callers that know the audited snapshot.
        self.inference_job_key = f"job:{job_id}" if job_id else None
        self.inference_snapshot_id = inference_snapshot_id
        self.provider_name = provider_name or manager.default_provider_name()
        self.model = model or manager.default_model_for(self.provider_name)
        pcfg = next((p for p in manager.config.providers if p.name == self.provider_name), None)
        self.temperature = temperature if temperature is not None else (pcfg.temperature if pcfg else 0.2)
        self.max_output_tokens = max_output_tokens or (pcfg.max_tokens_per_call if pcfg else 2048)
        self.context_length = pcfg.context_length if pcfg else 8192
        self.cancel_event = asyncio.Event()
        self.run_id: int | None = None
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.calls = 0
        self._system_context = ("AUDIT MODE: (unset)", "REPOSITORY OVERVIEW: (unset)")

    # ------------------------------------------------------------ lifecycle
    def start_run(self) -> None:
        self.run_id = self.db.insert("agent_runs", {
            "job_id": self.job_id, "agent_role": self.role.key,
            "provider": self.provider_name, "model": self.model,
            "status": "running", "started_at": time.time(),
        })
        self.events.publish(self.job_id, "info", f"{self.role.title} started ({self.provider_name}/{self.model})",
                            stage="ai_analysis", agent=self.role.key)

    def finish_run(self, status: str, error: str | None = None) -> None:
        if self.run_id is None:
            return
        billed = self.db.query_one(
            "SELECT prompt_tokens, completion_tokens FROM agent_runs WHERE id = ?", (self.run_id,))
        if billed and isinstance(self.manager, ProviderManager):
            self.prompt_tokens, self.completion_tokens = billed
        self.db.update("agent_runs", self.run_id, {
            "status": status, "finished_at": time.time(), "error": error[:2000] if error else None,
            "calls": self.calls, "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
        })
        msg = f"{self.role.title} finished: {status} ({self.calls} calls, " \
              f"{self.prompt_tokens}+{self.completion_tokens} tokens)"
        self.events.publish(self.job_id, "warning" if status != "completed" else "info",
                            msg, stage="ai_analysis", agent=self.role.key,
                            data={"status": status, "calls": self.calls,
                                  "prompt_tokens": self.prompt_tokens,
                                  "completion_tokens": self.completion_tokens})

    def cancel(self) -> None:
        self.cancel_event.set()

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    # ------------------------------------------------- constrained decoding
    async def structured_capability(self) -> dict:
        """CR-104: probe (cached) whether THIS provider+model supports native
        JSON-schema output — UNDER THIS JOB'S AUTHORIZATION (the probe is an
        inference request and carries the job identity, CR-060). Never
        switches provider or model; authorization failures are surfaced in
        the result state instead of silently degrading the capability."""
        from coderaven.ai.capabilities import REGISTRY

        try:
            cap = await REGISTRY.probe(self.manager, self.provider_name,
                                       self.model,
                                       job_key=self.inference_job_key,
                                       snapshot_id=self.inference_snapshot_id)
            return cap.to_meta()
        except Exception as exc:
            return {"supports_json_schema": None, "state": "untested",
                    "probe_error": str(exc)[:200]}

    def _constrained_payload(self, schema: dict, *, name: str = "response") -> dict | None:
        """Shaped payload for the configured provider type, or None when the
        capability is not (yet) established as supported."""
        try:
            from coderaven.ai.capabilities import REGISTRY, schema_to_provider_payload

            cached = REGISTRY.get_cached(self.manager, self.provider_name,
                                         self.model)
            if cached is None or cached.supports_json_schema is not True:
                return None
            ptype = getattr(self.manager.get(self.provider_name), "type", "")
            flavor = "ollama" if ptype == "ollama" else "openai"
            return schema_to_provider_payload(schema, name=name, flavor=flavor)
        except Exception:
            return None

    def _assert_request_budget(self, est_in: int) -> None:
        """CR-H: mandatory request-budget enforcement (fail closed). When
        ``request_budget_tokens`` is set (the orchestrator sets it per role
        from the calculated prefill budget; the verifier sets it from the
        model context), ANY inference request — batch, structured-output
        retry with its appended correction messages, investigation followup
        or refine — is refused if its full message estimate exceeds the
        budget. The caller must segment or defer; an oversized request can
        never bypass the calculated budget."""
        budget = getattr(self, "request_budget_tokens", None)
        if budget is None:
            return
        if est_in > int(budget):
            from coderaven.ai.base import RequestBudgetExceeded

            raise RequestBudgetExceeded(
                f"request estimate {est_in} tokens exceeds the enforced "
                f"request budget {int(budget)} "
                f"(role={getattr(self.role, 'key', '?')})")

    async def complete_constrained(self, messages: list[Message], *,
                                   structured_request: dict,
                                   model_override: str | None = None) -> LLMResponse:
        """One inference call carrying provider-native constrained output.
        Tokens and bookkeeping mirror ``complete``."""
        self.calls += 1
        est_in = sum(estimate_tokens(m.content) for m in messages)
        self._assert_request_budget(est_in)
        response = await self.manager.chat(
            self.provider_name, messages, model_override or self.model,
            temperature=self.temperature, max_tokens=self.max_output_tokens,
            stream_cb=None, cancel_event=self.cancel_event,
            expected_job_key=self.inference_job_key,
            expected_snapshot_id=self.inference_snapshot_id,
            structured_request=structured_request, agent_run_id=getattr(self, "run_id", None))
        if response.prompt_tokens is None:
            response.raw_meta["prompt_tokens_estimated"] = True
            response.prompt_tokens = est_in
        self.prompt_tokens += response.prompt_tokens
        self.completion_tokens += response.completion_tokens or 0
        return response

    # ------------------------------------------------------------- inference
    async def complete(self, messages: list[Message], *,
                       stream_cb=None,
                       model_override: str | None = None,
                       max_tokens: int | None = None) -> tuple[LLMResponse, dict]:
        """One inference call through the provider manager. ``model_override``
        serves CR-106 task routing (same provider only, decision recorded)."""
        self.calls += 1
        est_in = sum(estimate_tokens(m.content) for m in messages)
        self._assert_request_budget(est_in)
        response = await self.manager.chat(
            self.provider_name, messages, model_override or self.model,
            temperature=self.temperature,
            max_tokens=self.max_output_tokens if max_tokens is None else max_tokens,
            stream_cb=stream_cb, cancel_event=self.cancel_event,
            expected_job_key=self.inference_job_key,
            expected_snapshot_id=self.inference_snapshot_id, agent_run_id=getattr(self, "run_id", None))
        # prefer real usage; fall back to estimates (flagged in raw_meta)
        if response.prompt_tokens is None:
            response.raw_meta["prompt_tokens_estimated"] = True
            response.prompt_tokens = est_in
        self.prompt_tokens += response.prompt_tokens
        self.completion_tokens += response.completion_tokens or 0
        return response, {"prompt_tokens": response.prompt_tokens,
                          "completion_tokens": response.completion_tokens}

    def set_system_context(self, mode_description: str, repo_overview: str) -> None:
        self._system_context = (mode_description, repo_overview)

    async def analyze_batch(self, batch_messages, task_prompt: str) -> tuple[BatchReport | None, dict]:
        """Run one analysis call and validate structured output.

        CR-104/105: the capability probe runs under this job's authorization;
        the response contract follows ``self.response_mode`` —
        "batch" (comprehensive BatchReport, preserved) or "compact" (narrow
        small-model schemas assembled by BatchAssembler, which accepts only
        delivered paths and never manufactures findings or acknowledgements).
        The provider-native constrained request transmits the schema that
        MATCHES the selected contract."""
        from coderaven.ai.structured import request_structured, parse_structured
        from coderaven.ai.als_protocol import (
            ALS_INSTRUCTION,
            als_tool_to_investigation,
            frame_untrusted_result,
            is_als_model,
            parse_als_tool_call,
        )

        resolved = (batch_messages.to_messages(task_prompt)
                    if hasattr(batch_messages, "to_messages")
                    else list(batch_messages))
        messages = [Message("system", self._system()), *resolved]
        if is_als_model(self.model):
            als_report, als_meta = await self._analyze_batch_als(
                messages, batch_messages, ALS_INSTRUCTION,
                parse_als_tool_call, als_tool_to_investigation,
                frame_untrusted_result, parse_structured)
            if als_report is not None or als_meta.get("als_used"):
                return als_report, als_meta
        compact = getattr(self, "response_mode", "batch") == "compact"
        schema = None
        schema_name = "BatchReport"
        if compact:
            from coderaven.ai.compact_schemas import CompactBatchResponse

            schema = CompactBatchResponse
            schema_name = "CompactBatchResponse"
        constrained = False
        payload = None
        constrained_requested = getattr(self, "constrained_output", True)
        cap_state = "untested"
        if not constrained_requested:
            # CR-116: the disabled arm genuinely sends NO schema-bearing
            # request; requested-vs-actual recorded honestly.
            cap_state = "disabled_by_configuration"
        else:
            try:
                cap = await self.structured_capability()
                cap_state = cap.get("state", "untested")
                constrained = cap.get("supports_json_schema") is True
                if cap.get("state") == "unauthorized":
                    # CR-104: never silently suppress an authorization failure
                    if getattr(self, "events", None) is not None:
                        self.events.publish(self.job_id, "warning",
                                            "capability probe unauthorized: "
                                            f"{cap.get('probe_error')}",
                                            stage="ai_analysis", agent=self.role.key)
            except Exception:
                cap_state = "probe_error"
        # WhiteRabbitNeo fills Compact JSON under unconstrained decoding but
        # routinely exhausts 2k constrained tokens without a closed object.
        # Keep evidence requirements; do not use provider-native schema.
        if "whiterabbit" in (self.model or "").lower():
            constrained = False
            payload = None
            cap_state = "disabled_for_wrn_protocol"
            messages = [*list(messages), Message(
                "user",
                "You may request CodeRaven investigation tools via "
                "followups: [{\"operation\": \"search_text\", "
                "\"target\": \"...\"}]. Allowed operations: find_symbol, "
                "find_references, read_range, search_text, find_callers, "
                "find_tests, inspect_config, inspect_dependencies. "
                "These are not ALS tool calls. After evidence is returned, "
                "update findings with quoted source. Empty followups is valid "
                "only when no further repository lookup is needed. Empty "
                "findings is valid only when the delivered files contain no "
                "groundable security defect.")]
        if constrained:
            payload = self._constrained_payload(
                (schema or BatchReport).model_json_schema(),
                name="batch_report" if not compact else "compact_batch_response")
            constrained = payload is not None
        model_used = self.model
        routing = {"task": "review" if not compact else "classification",
                   "model": self.model,
                   "reason": getattr(self, "routing_reason", None)
                   or "role default model (no routing change)"}
        report, meta = await request_structured(
            self, messages, schema or BatchReport, schema_name=schema_name,
            max_attempts=3, constrained=constrained,
            constrained_payload=payload,
            db=getattr(self, "db", None), job_id=getattr(self, "job_id", None))
        meta["structured_capability"] = {"requested": constrained_requested,
                                         "used": constrained,
                                         "state": cap_state}
        meta["response_mode"] = getattr(self, "response_mode", "batch")
        meta["routing"] = routing
        meta["model"] = model_used
        if compact and schema is not None:
            # CR-105/106: the compact production path. Findings come from the
            # DEFAULT model; the examination-acknowledgement request is a
            # CLASSIFICATION task and is routed to the operator-configured
            # same-provider model when adaptive routing resolves one — the
            # routing decision is recorded and NEVER changes provider.
            from coderaven.agents.profiles import route_task_for_agent
            from coderaven.ai.compact_schemas import (
                BatchAssembler,
                ExaminationReport,
            )

            delivered = set()
            if hasattr(batch_messages, "files"):
                delivered = {fs.path for fs in batch_messages.files}
            assembler = BatchAssembler(delivered)
            if report is not None:
                iface = getattr(self, "_investigation", None)
                followups = list(getattr(report, "followups", None) or [])
                meta["model_followups"] = len(followups)
                if iface is not None and followups:
                    from coderaven.ai.als_protocol import frame_untrusted_result
                    executed = 0
                    framed: list[str] = []
                    for fu in followups[: max(1, int(getattr(iface, "request_budget", 4)))]:
                        req = {"operation": fu.operation, "target": fu.target}
                        if fu.operation == "read_range":
                            req["path"] = fu.target
                        outs = iface.execute([req])
                        executed += 1
                        framed.extend(frame_untrusted_result(o.to_dict()) for o in outs)
                    meta["followups_executed"] = executed
                    if framed:
                        refine_msgs = [*list(messages),
                                       Message("assistant", (getattr(report, "summary", "") or "followups")[:1500]),
                                       Message("user", "\n".join(framed)
                                               + "\nUsing only this evidence, respond with CompactBatch JSON. "
                                               "Do not invent paths. followups must be [].")]
                        try:
                            refined, rmeta = await request_structured(
                                self, refine_msgs, schema,
                                schema_name=schema_name, max_attempts=2,
                                constrained=False, constrained_payload=None,
                                db=getattr(self, "db", None),
                                job_id=getattr(self, "job_id", None))
                        except Exception as exc:
                            from coderaven.ai.base import RequestBudgetExceeded
                            if not isinstance(exc, RequestBudgetExceeded):
                                raise
                            # CR-H: the refine request (original messages +
                            # tool evidence) exceeds the enforced request
                            # budget — the batch report stands as-is with its
                            # already-collected findings; the refine is
                            # skipped with an explicit, recorded reason.
                            meta["followup_refine"] = "skipped_budget_guard"
                            meta["followup_refine_reason"] = str(exc)
                        else:
                            meta["followup_refine"] = rmeta.get("outcome")
                            if refined is not None:
                                report = refined
                for f in report.findings:
                    assembler.add_compact_finding(f)
                meta["routing_findings"] = {
                    "task": "review", "model": self.model,
                    "reason": getattr(self, "routing_reason", None)
                    or "findings use the provider default model"}
                # ---- classification request (acknowledgements) ----
                routing = route_task_for_agent(self.manager,
                                               self.provider_name,
                                               "classification")
                meta["routing_acks"] = routing
                ack_model = routing.get("model")

                class _Bound:  # routes THIS request only; same provider
                    def __init__(self, outer, model):
                        self._outer = outer
                        self._model = model

                    async def complete(self, msgs, stream_cb=None):
                        return await self._outer.complete(msgs,
                                                          model_override=self._model)

                    async def complete_constrained(self, msgs, *, structured_request):
                        return await self._outer.complete_constrained(
                            msgs, structured_request=structured_request,
                            model_override=self._model)

                bound = _Bound(self, ack_model) if ack_model else self
                ack_messages = [
                    Message("system", self._system()),
                    Message("user",
                            "Examination acknowledgement task. You were given "
                            "these file ranges:\n"
                            + "\n".join(sorted(delivered))
                            + "\n\nReport which of them you actually examined, "
                              "with notes. Respond ONLY with JSON matching the "
                              "examination schema."),
                ]
                ack_report, ack_meta = await request_structured(
                    bound, ack_messages, ExaminationReport,
                    schema_name="ExaminationReport", max_attempts=2,
                    db=getattr(self, "db", None),
                    job_id=getattr(self, "job_id", None))
                meta["ack_meta"] = {"outcome": ack_meta.get("outcome"),
                                    "attempts": ack_meta.get("attempts")}
                if ack_report is not None:
                    assembler.add_examinations(ack_report)
                    for lim in (report.limitations or [])[:10]:
                        assembler.limitations.append(lim[:300])
                report = assembler.build(summary=report.summary)
                meta["assembler"] = {"accepted_findings": len(assembler.findings),
                                     "accepted_acks": len(assembler.examined),
                                     "rejected_claims": assembler.rejected_claims}
            else:
                meta["assembler"] = {"failed": True}
        return report, meta

    async def _analyze_batch_als(self, messages, batch_messages, instruction,
                                 parse_als_tool_call, als_tool_to_investigation,
                                 frame_untrusted_result, parse_structured):
        """Native ALS investigation loop. Never treats ALS tool JSON as
        CompactBatch findings. Constrained OpenAI-style schemas are not used."""
        from coderaven.ai.compact_schemas import BatchAssembler, CompactBatchResponse
        from coderaven.ai.structured import validate_model

        meta = {"als_used": True, "als_calls": 0, "als_refused": 0,
                "outcome": "failed", "protocol": "als_text_helper",
                "constrained": False}
        iface = getattr(self, "_investigation", None)
        transcript = list(messages)
        transcript.append(Message("user", instruction))
        delivered = set()
        if hasattr(batch_messages, "files"):
            delivered = {fs.path for fs in batch_messages.files}
        assembler = BatchAssembler(delivered)
        budget = 6
        if iface is not None:
            budget = max(1, int(getattr(iface, "request_budget", 6)))
        # P2.2: thinking models can spend the whole generation budget inside
        # <think> with no closed block and no tool JSON (job 56: 7x1024
        # think-fill, zero tools). Track consecutive non-tool responses; once
        # the model looks stuck in its reasoning channel, explicitly ask for
        # the JSON object ONLY — never keep paying for more silent think.
        consecutive_no_tool = 0
        think_exhausted = False
        json_only_instruction = (
            "THINKING BUDGET EXHAUSTED: stop reasoning now. Do not open a "
            "thinking block. Respond with EXACTLY one JSON object and "
            "nothing else — either one tool call "
            "{\"tool\": \"search_text\", \"args\": {...}} or the final "
            "report {\"tool\": \"report\", \"args\": {\"findings\": [...], "
            "\"examined\": [...], \"summary\": \"...\"}}. No prose, no "
            "markdown, no <think>.")
        for _step in range(budget + 1):
            # Use the provider generation budget. A 1024-token cap left Bryce
            # stuck in <think> (job 56: 7x1024, empty post-think content).
            response, _usage = await self.complete(
                transcript,
                max_tokens=2048 if think_exhausted else None)
            meta["als_calls"] += 1
            text = (response.content or "").strip()
            if not text:
                text = (getattr(response, "reasoning", None) or "").strip()
            tool, args, err = parse_als_tool_call(text)
            if err or not tool:
                meta["als_refused"] += 1
                consecutive_no_tool += 1
                meta.setdefault("als_steps", []).append(
                    {"step": _step, "ok": False, "error": err or "no tool",
                     "chars": len(text),
                     "think_channel_only": not (response.content or "").strip()})
                if consecutive_no_tool >= 2 and not think_exhausted:
                    think_exhausted = True
                    meta["think_exhausted"] = True
                    self.events.publish(
                        self.job_id, "warning",
                        f"{self.role.title}: ALS responses show reasoning-channel "
                        "exhaustion (no tool JSON after "
                        f"{consecutive_no_tool} generations) — switching to "
                        "JSON-only prompts at a reduced generation budget",
                        stage="ai_analysis", agent=self.role.key,
                        data={"consecutive_no_tool": consecutive_no_tool})
                if getattr(self, "events", None) is not None:
                    self.events.publish(
                        self.job_id, "warning",
                        f"ALS response not a tool call ({err or 'no tool'}); "
                        f"chars={len(text)}",
                        stage="ai_analysis", agent=self.role.key,
                        data={"step": _step, "error": err or "no tool",
                              "chars": len(text), "preview": text[:240]})
                transcript.append(Message("assistant", text[:2000]))
                transcript.append(Message(
                    "user",
                    (json_only_instruction if think_exhausted else
                     (err or "unrecognized ALS response")
                     + "\nClose any thinking block, then emit one ALS JSON "
                       "object {\"tool\",\"args\"} with no markdown.")))
                continue
            if tool == "report":
                consecutive_no_tool = 0
                payload = {"findings": args.get("findings") or [],
                           "examined": args.get("examined") or [],
                           "limitations": args.get("limitations") or [],
                           "summary": args.get("summary") or ""}
                report = validate_model(payload, CompactBatchResponse)
                if report is None:
                    data = parse_structured(text)
                    report = validate_model(data, CompactBatchResponse) if data else None
                if report is None:
                    meta["outcome"] = "failed"
                    meta["stage_errors"] = ["ALS report did not match CompactBatchResponse"]
                    return None, meta
                for f in report.findings:
                    assembler.add_compact_finding(f)
                assembler.add_examinations(report)
                built = assembler.build(summary=report.summary)
                meta["outcome"] = "first_pass"
                meta["parse_ok"] = True
                return built, meta
            req = als_tool_to_investigation(tool, args)
            consecutive_no_tool = 0
            if iface is None or req is None:
                meta["als_refused"] += 1
                transcript.append(Message("assistant", text[:2000]))
                transcript.append(Message(
                    "user", "investigation interface unavailable; call report."))
                continue
            outcomes = iface.execute([req])
            framed = [frame_untrusted_result(o.to_dict()) for o in outcomes]
            hits = sum(len(o.results or []) for o in outcomes)
            meta.setdefault("als_steps", []).append(
                {"step": _step, "ok": True, "tool": tool,
                 "target": req.get("target"), "hits": hits,
                 "errors": [o.error for o in outcomes if o.error]})
            if getattr(self, "events", None) is not None:
                self.events.publish(
                    self.job_id, "info",
                    f"ALS tool {tool} target={req.get('target')!r} "
                    f"hits={hits} ok={all(o.ok for o in outcomes)}",
                    stage="ai_analysis", agent=self.role.key,
                    data={"tool": tool, "target": req.get("target"),
                          "hits": hits})
            transcript.append(Message("assistant", text[:2000]))
            transcript.append(Message("user", "\n".join(framed) + "\n" + instruction))
        meta["outcome"] = "failed"
        meta["stage_errors"] = ["ALS investigation budget exhausted without report"]
        return None, meta

    def _system(self) -> str:
        from coderaven.agents.roles import system_prompt

        mode_desc, overview = self._system_context
        return system_prompt(self.role, mode_desc, overview)
