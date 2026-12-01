"""Phase 3 — structured-output reliability (1.1.0).

Protocol qualification with fixture agents (no live model is available in
this environment; live-model measurements stay pending by design — Phase 12).
Covers: compact schemas, safe assembly (never manufactures acknowledgements),
staged recovery (first-pass / recovered / failed outcomes), reliability
accounting persistence, semantic validation and provider capability probing.
"""
import asyncio
import json

import pytest
from pydantic import ValidationError

from coderaven.ai.base import LLMResponse, Message
from coderaven.ai.capabilities import CapabilityRegistry, schema_to_provider_payload
from coderaven.ai.compact_schemas import (
    BatchAssembler,
    DefectHypothesis,
    EvidenceRequest,
    ExaminationReport,
    VerifierContribution,
)
from coderaven.ai.structured import (
    request_structured,
    reliability_stats,
    semantic_validate,
    validate_model,
)


class FakeAgent:
    """Fixture agent returning scripted responses (protocol fixture only)."""

    def __init__(self, responses, prompts_seen=None):
        self.responses = list(responses)
        self.prompts_seen = prompts_seen if prompts_seen is not None else []
        self.role = type("R", (), {"key": "fixture_agent"})()

    async def complete(self, messages, *, stream_cb=None):
        self.prompts_seen.append([m.content for m in messages])
        text = self.responses.pop(0)
        return LLMResponse(content=text, model="fixture", provider="fixture",
                           prompt_tokens=10, completion_tokens=5), {}


class RoleObj:
    key = "fixture_agent"


def _agent(responses):
    a = FakeAgent(responses)
    a.role = RoleObj()
    return a


GOOD_REPORT = {"findings": [], "examined": [
    {"path": "src/app.py", "fully_examined": True}], "summary": "done",
    "limitations": []}


class TestCompactSchemas:
    def test_bad_severity_rejected(self):
        with pytest.raises(ValidationError):
            DefectHypothesis(title="x issue", severity="catastrophic",
                             file_path="a.py")

    def test_evidence_request_whitelists_operations(self):
        req = EvidenceRequest(operation="find_callers", target="app.find_user")
        assert req.operation == "find_callers"
        with pytest.raises(ValidationError):
            EvidenceRequest(operation="run_shell", target="rm -rf /")

    def test_verifier_contribution_verdict_vocabulary(self):
        ok = VerifierContribution(verdict="inconclusive", reasoning="not enough evidence")
        assert ok.verdict == "inconclusive"
        with pytest.raises(ValidationError):
            VerifierContribution(verdict="probably_fine", reasoning="looks ok")

    def test_assembler_rejects_undelivered_paths(self):
        asm = BatchAssembler(delivered_paths={"src/app.py"})
        hyp = DefectHypothesis(title="SQL injection in query", severity="high",
                               file_path="other/file.py")
        assert asm.add_hypothesis(hyp) is False
        assert asm.rejected_claims == 1
        assert asm.build() is None, "no validated fragment => failed batch"

    def test_assembler_accepts_delivered_findings_and_acks(self):
        asm = BatchAssembler(delivered_paths={"src/app.py"})
        assert asm.add_hypothesis(DefectHypothesis(
            title="SQL injection in query", severity="high",
            file_path="src/app.py")) is True
        accepted = asm.add_examinations(ExaminationReport.model_validate({
            "examined": [{"path": "src/app.py", "fully_examined": True,
                          "notes": "checked"},
                         {"path": "not/delivered.py", "fully_examined": True}],
            "limitations": ["big file skipped"]}))
        assert accepted == 1
        assert asm.rejected_claims == 1
        report = asm.build(summary="assembled")
        assert report is not None
        assert len(report.findings) == 1
        assert len(report.examined) == 1
        assert report.limitations == ["big file skipped"]

    def test_assembler_deduplicates_path_acks(self):
        asm = BatchAssembler(delivered_paths={"a.py"})
        asm.add_examinations(ExaminationReport.model_validate({
            "examined": [{"path": "a.py"}, {"path": "a.py"}]}))
        assert len(asm.examined) == 1

    def test_semantic_validate_flags_duplicate_paths(self):
        assert semantic_validate({"examined": [{"path": "a.py"}, {"path": "a.py"}]},
                                 "ExaminationReport")

    def test_constrained_payload_shapes(self):
        assert "format" in schema_to_provider_payload({"type": "object"},
                                                     flavor="ollama")
        rf = schema_to_provider_payload({"type": "object"}, name="r",
                                        flavor="openai")["response_format"]
        assert rf["type"] == "json_schema" and rf["json_schema"]["name"] == "r"


class TestRecoveryPipeline:
    def test_first_pass_success(self):
        agent = _agent([json.dumps(GOOD_REPORT)])
        model, meta = asyncio.run(request_structured(
            agent, [Message("user", "go")], validate_schema(),
            schema_name="ExaminationReport"))
        assert model is not None and meta["outcome"] == "first_pass"
        assert meta["attempts"] == 1

    def test_recovery_after_parse_failure(self):
        agent = _agent(["not json at all", json.dumps(GOOD_REPORT)])
        model, meta = asyncio.run(request_structured(
            agent, [Message("user", "go")], validate_schema(),
            schema_name="ExaminationReport"))
        assert model is not None and meta["outcome"] == "recovered"
        assert meta["attempts"] == 2
        assert meta["raw_responses"][0] == "not json at all"
        # the correction prompt is targeted at the parse stage
        correction = agent.prompts_seen[1][-1]
        assert "not parseable JSON" in correction

    def test_recovery_after_schema_failure_uses_schema_correction(self):
        bad = {"findings": [], "examined": [{"path": "src/app.py",
                                             "fully_examined": "yes-please"}]}
        agent = _agent([json.dumps(bad), json.dumps(GOOD_REPORT)])
        model, meta = asyncio.run(request_structured(
            agent, [Message("user", "go")], validate_schema(),
            schema_name="ExaminationReport"))
        assert meta["outcome"] == "recovered"
        correction = agent.prompts_seen[1][-1]
        assert "did NOT match the required schema" in correction

    def test_semantic_correction_prompt(self):
        bad = {"examined": [{"path": "a.py"}, {"path": "a.py"}]}
        good = {"examined": [{"path": "a.py"}]}
        agent = _agent([json.dumps(bad), json.dumps(good)])
        model, meta = asyncio.run(request_structured(
            agent, [Message("user", "go")], validate_schema(),
            schema_name="ExaminationReport"))
        assert meta["outcome"] == "recovered"
        assert "semantic validation" in agent.prompts_seen[1][-1]

    def test_bounded_failure_preserves_responses(self, ctx):
        agent = _agent(["nope", "still nope", "and again not json"])
        model, meta = asyncio.run(request_structured(
            agent, [Message("user", "go")], validate_schema(),
            schema_name="ExaminationReport", max_attempts=3,
            db=ctx.db, job_id=None))
        assert model is None and meta["outcome"] == "failed"
        assert len(meta["raw_responses"]) == 3
        assert len(agent.prompts_seen) == 3

    def test_constrained_request_path(self):
        agent = _agent([json.dumps(GOOD_REPORT)])
        seen = {}

        async def fake_constrained(messages, *, structured_request):
            seen["payload"] = structured_request
            agent.prompts_seen.append([m.content for m in messages])
            text = agent.responses.pop(0)
            return LLMResponse(content=text, model="fixture", provider="fixture",
                               prompt_tokens=10, completion_tokens=5)

        agent.complete_constrained = fake_constrained  # type: ignore
        model, meta = asyncio.run(request_structured(
            agent, [Message("user", "go")], validate_schema(),
            schema_name="ExaminationReport", constrained=True,
            constrained_payload={"response_format": {"type": "json_schema"}}))
        assert meta["outcome"] == "first_pass"
        assert meta["constrained"] is True
        assert "response_format" in seen["payload"]

    def test_events_persisted_and_aggregated(self, ctx):
        from coderaven.ai.structured import record_structured_event

        record_structured_event(ctx.db, job_id=None, agent_role="a",
                                schema_name="BatchReport", attempt=1,
                                outcome="first_pass", constrained=True,
                                attempts_used=1, extra_tokens=0, error=None)
        record_structured_event(ctx.db, job_id=None, agent_role="a",
                                schema_name="BatchReport", attempt=2,
                                outcome="recovered", constrained=False,
                                attempts_used=2, extra_tokens=120, error=None)
        record_structured_event(ctx.db, job_id=None, agent_role="a",
                                schema_name="BatchReport", attempt=3,
                                outcome="failed", constrained=False,
                                attempts_used=3, extra_tokens=60,
                                error="unparseable")
        stats = reliability_stats(ctx.db, schema_name="BatchReport")
        assert stats["events"] >= 3
        assert stats["failed"] >= 1
        assert stats["first_pass_rate"] is not None
        assert stats["recovery_success_rate"] is not None
        assert stats["extra_recovery_tokens"] >= 180

    def test_reliability_stats_empty_is_none(self, ctx):
        stats = reliability_stats(ctx.db, schema_name="NeverRequested")
        assert stats["events"] == 0
        assert stats.get("first_pass_rate") is None


def validate_schema():
    from coderaven.ai.compact_schemas import ExaminationReport as ER

    return ER


class TestCapabilityProbing:
    def _manager(self, chat_impl, ptype="ollama"):
        class M:
            Message = Message

            async def chat(self, provider_name, messages, model, **kw):
                return await chat_impl(self, provider_name, messages, model, **kw)

            def get(self, name):
                p = type("P", (), {"type": ptype, "name": name})()
                return p

        return M()

    def test_supported_endpoint_cached(self):
        calls = []

        async def chat(mgr, p, msgs, model, **kw):
            calls.append(kw)
            assert kw.get("structured_request", {}).get("format") or \
                kw.get("structured_request", {}).get("response_format")
            return LLMResponse(content='{"ok": true}', model=model,
                               provider="fake", prompt_tokens=1,
                               completion_tokens=1)

        reg = CapabilityRegistry()
        cap = asyncio.run(reg.probe(self._manager(chat), "p", "m"))
        assert cap.supports_json_schema is True
        cached = reg.get_cached(self._manager(chat), "p", "m")
        assert cached is not None and cached.probed

    def test_rejecting_endpoint_marked_unsupported(self):
        from coderaven.ai.base import ProviderRequestError

        async def chat(mgr, p, msgs, model, **kw):
            raise ProviderRequestError("HTTP 400: response_format unsupported")

        reg = CapabilityRegistry()
        cap = asyncio.run(reg.probe(self._manager(chat, ptype="lmstudio"),
                                    "p", "m"))
        assert cap.supports_json_schema is False
        assert cap.state == "unsupported"      # CR-104 classified outcome
        assert cap.probed

    def test_unreachable_endpoint_stays_unknown(self):
        from coderaven.ai.base import ProviderUnavailableError

        async def chat(mgr, p, msgs, model, **kw):
            raise ProviderUnavailableError("endpoint unreachable")

        reg = CapabilityRegistry()
        cap = asyncio.run(reg.probe(self._manager(chat), "p", "m"))
        assert cap.supports_json_schema is None, "unknown must not cache as False"
        assert reg.get_cached(self._manager(chat), "p", "m") is None

    def test_nonconforming_response_not_trusted(self):
        async def chat(mgr, p, msgs, model, **kw):
            return LLMResponse(content='{"ok": "sure"}', model=model,
                               provider="fake", prompt_tokens=1,
                               completion_tokens=1)

        reg = CapabilityRegistry()
        cap = asyncio.run(reg.probe(self._manager(chat), "p", "m"))
        assert cap.supports_json_schema is False
