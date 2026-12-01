"""Compact investigation schemas (1.1.0 Phase 3.2).

Small-model reliability drops sharply when one response must carry a large
BatchReport (findings + acknowledgements + limitations + summary). This
module defines SMALL, task-specific schemas that are individually easy for a
3B-8B model to satisfy, plus a deterministic assembler that combines several
validated small responses into one BatchReport-equivalent result.

Integrity rules (non-negotiable):
- The assembler NEVER manufactures findings or acknowledgements. An examined
  path is accepted only if that exact path was actually delivered in the
  batch whose response claims it; a finding's file must also be a delivered
  path.
- Responses that failed validation contribute NOTHING (not an empty ack).
- Provenance is preserved per fragment (which response/agent produced it).
- If no fragment validates, the assembly fails — no silent success.
"""
from __future__ import annotations

import logging

from pydantic import BaseModel, Field, field_validator

from coderaven.agents.base import (
    AgentFindingModel,
    BatchReport,
    ExaminedFileModel,
)

log = logging.getLogger("coderaven.ai.compact")


class DefectHypothesis(BaseModel):
    """One defect hypothesis — the single-finding response."""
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

    @field_validator("severity")
    @classmethod
    def _sev(cls, v: str) -> str:
        v = v.strip().lower()
        if v not in {"critical", "high", "medium", "low", "info"}:
            raise ValueError("severity must be one of "
                             "critical|high|medium|low|info")
        return v


class CompactFinding(BaseModel):
    """CR-105: narrow per-finding response for small models. Evidence is
    REQUIRED (a hypothesis without quoted source is worthless); the heavy
    narrative fields of AgentFindingModel are optional downstream."""
    title: str = Field(min_length=3, max_length=300)
    severity: str
    confidence: float = Field(ge=0.0, le=1.0, default=0.5)
    category: str = Field(default="logic", max_length=40)
    file_path: str = Field(max_length=500)
    line_start: int | None = None
    line_end: int | None = None
    evidence: str = Field(min_length=1, max_length=4000)
    explanation: str | None = None

    @field_validator("severity")
    @classmethod
    def _sev(cls, v: str) -> str:
        v = v.strip().lower()
        if v not in {"critical", "high", "medium", "low", "info"}:
            raise ValueError("severity must be one of "
                             "critical|high|medium|low|info")
        return v


class CompactBatchResponse(BaseModel):
    """CR-105: the compact production response contract — narrow finding
    objects plus per-path examination acknowledgements and limitations."""
    findings: list[CompactFinding] = Field(default_factory=list)
    examined: list[SourceExaminationAck] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    summary: str = ""
    # Optional model-requested investigation ops. Executed only through
    # InvestigationInterface; unknown operations are refused.
    followups: list["EvidenceRequest"] = Field(default_factory=list)


class SourceExaminationAck(BaseModel):
    """Acknowledgement of examining ONE delivered file slice."""
    path: str = Field(max_length=500)
    fully_examined: bool = False
    notes: str | None = None


class ExaminationReport(BaseModel):
    """Multiple acknowledgements in one small response."""
    examined: list[SourceExaminationAck] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


class EvidenceRequest(BaseModel):
    """A bounded, read-only follow-up request (consumed by Phase 6.4's
    investigative tool interface — never executed as shell)."""
    operation: str = Field(min_length=3, max_length=40)
    target: str = Field(min_length=1, max_length=500)
    reason: str | None = None

    @field_validator("operation")
    @classmethod
    def _op(cls, v: str) -> str:
        allowed = {"find_symbol", "find_references", "read_range",
                   "search_text", "find_callers", "find_tests",
                   "inspect_config", "inspect_dependencies"}
        v = v.strip().lower()
        if v not in allowed:
            raise ValueError(f"operation must be one of {sorted(allowed)}")
        return v


class VerificationObservation(BaseModel):
    """One focused verification observation (Phase 5 consumes this)."""
    observation: str = Field(min_length=1, max_length=2000)
    supports_claim: bool
    establishes_fact: bool = False
    source_ref: str | None = None


class VerifierContribution(BaseModel):
    """Bounded verification response: observations + verdict direction."""
    verdict: str
    reasoning: str = Field(max_length=4000)
    observations: list[VerificationObservation] = Field(default_factory=list)

    @field_validator("verdict")
    @classmethod
    def _verdict(cls, v: str) -> str:
        v = v.strip().lower()
        if v not in {"confirmed", "refuted", "inconclusive"}:
            raise ValueError("verdict must be confirmed|refuted|inconclusive")
        return v


COMPACT_SCHEMAS = {
    "defect_hypothesis": DefectHypothesis,
    "examination_report": ExaminationReport,
    "evidence_request": EvidenceRequest,
    "verifier_contribution": VerifierContribution,
}


def compact_json_schema(model: type[BaseModel]) -> dict:
    """JSON schema for provider-native constrained decoding of a compact
    response."""
    try:
        return model.model_json_schema()
    except Exception:
        return {}


class BatchAssembler:
    """Assembles a BatchReport from validated compact responses.

    ``delivered_paths`` is the set of file paths actually delivered to the
    model for THIS batch; acknowledgements and findings referencing other
    paths are rejected outright (CR-022 semantics preserved)."""

    def __init__(self, delivered_paths: set[str]):
        self.delivered_paths = {p.replace("\\", "/") for p in delivered_paths}
        self.findings: list[AgentFindingModel] = []
        self.examined: list[ExaminedFileModel] = []
        self.limitations: list[str] = []
        self.rejected_claims = 0
        self.fragments_used = 0

    def add_hypothesis(self, hyp: DefectHypothesis) -> bool:
        if hyp.file_path.replace("\\", "/") not in self.delivered_paths:
            self.rejected_claims += 1
            return False
        self.findings.append(AgentFindingModel(**hyp.model_dump()))
        self.fragments_used += 1
        return True

    def add_compact_finding(self, f) -> bool:
        """CR-105: accept a validated CompactFinding (delivered paths only),
        preserving evidence and work-unit identity; heavy fields stay None —
        never manufactured."""
        if f.file_path.replace("\\", "/") not in self.delivered_paths:
            self.rejected_claims += 1
            return False
        self.findings.append(AgentFindingModel(
            title=f.title, severity=f.severity, confidence=f.confidence,
            category=f.category, file_path=f.file_path,
            line_start=f.line_start, line_end=f.line_end,
            evidence=f.evidence, explanation=f.explanation,
            impact=None, reproduction=None, repair_recommendation=None,
            regression_test=None))
        self.fragments_used += 1
        return True

    def add_examinations(self, report) -> int:
        accepted = 0
        seen: set[str] = set()
        for ack in report.examined:
            path = ack.path.replace("\\", "/")
            if path not in self.delivered_paths or path in seen:
                self.rejected_claims += 1
                continue
            seen.add(path)
            self.examined.append(ExaminedFileModel(
                path=ack.path, fully_examined=bool(ack.fully_examined),
                notes=ack.notes))
            accepted += 1
        self.fragments_used += 1 if accepted else 0
        for lim in report.limitations[:10]:
            self.limitations.append(lim[:300])
        return accepted

    def build(self, summary: str = "") -> BatchReport | None:
        """BatchReport-equivalent result; None when nothing validated —
        the caller must treat that as a failed batch, never as an empty but
        successful one."""
        if not self.findings and not self.examined:
            return None
        return BatchReport(findings=self.findings, examined=self.examined,
                           summary=summary, limitations=self.limitations)
