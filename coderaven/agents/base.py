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
                 inference_snapshot_id: int | None = None):
        from coderaven.agents.roles import ROLE_MAP

        self.role = ROLE_MAP[role_key]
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

    # ------------------------------------------------------------- inference
    async def complete(self, messages: list[Message], *,
                       stream_cb=None) -> tuple[LLMResponse, dict]:
        """One inference call through the provider manager."""
        self.calls += 1
        est_in = sum(estimate_tokens(m.content) for m in messages)
        response = await self.manager.chat(
            self.provider_name, messages, self.model,
            temperature=self.temperature, max_tokens=self.max_output_tokens,
            stream_cb=stream_cb, cancel_event=self.cancel_event,
            expected_job_key=self.inference_job_key,
            expected_snapshot_id=self.inference_snapshot_id)
        # prefer real usage; fall back to estimates (flagged in raw_meta)
        if response.prompt_tokens == 0:
            response.raw_meta["prompt_tokens_estimated"] = True
            response.prompt_tokens = est_in
        self.prompt_tokens += response.prompt_tokens
        self.completion_tokens += response.completion_tokens
        return response, {"prompt_tokens": response.prompt_tokens,
                          "completion_tokens": response.completion_tokens}

    def set_system_context(self, mode_description: str, repo_overview: str) -> None:
        self._system_context = (mode_description, repo_overview)

    async def analyze_batch(self, batch_messages, task_prompt: str) -> tuple[BatchReport | None, dict]:
        """Run one analysis call and validate structured output."""
        from coderaven.ai.structured import ask_json

        resolved = (batch_messages.to_messages(task_prompt)
                    if hasattr(batch_messages, "to_messages")
                    else list(batch_messages))
        messages = [Message("system", self._system()), *resolved]
        report, meta = await ask_json(self, messages, BatchReport, max_attempts=2)
        return report, meta

    def _system(self) -> str:
        from coderaven.agents.roles import system_prompt

        mode_desc, overview = self._system_context
        return system_prompt(self.role, mode_desc, overview)
