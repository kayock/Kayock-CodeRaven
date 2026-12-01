# STRUCTURED_OUTPUT.md (Phase 3)

## Provider-native constrained generation
- Ollama: `format: <json schema>` on /api/chat.
- OpenAI-compatible (LM Studio, llama.cpp server, vLLM…):
  `response_format: {"type": "json_schema", ...}`.
- Capability is PROBED live (one trivial conformant request) and cached per
  (provider, model); a rejected request marks the capability unsupported;
  an unreachable endpoint leaves it unknown (never cached as unsupported).
- Unsupported capability → prompt-based path with identical strict
  validation. The selected provider/model is never silently changed.

## Compact schemas (`coderaven/ai/compact_schemas.py`)
DefectHypothesis, ExaminationReport (+SourceExaminationAck), EvidenceRequest,
VerifierContribution (+VerificationObservation). `BatchAssembler` combines
validated fragments into a BatchReport-equivalent result; it accepts only
delivered paths, never manufactures findings or acknowledgements, and
returns None (failed batch) when nothing validated.

## Recovery pipeline (`coderaven/ai/structured.py::request_structured`)
Per attempt: safe JSON extraction → syntax validation → schema validation
→ semantic validation → TARGETED correction prompt (distinct instructions
for parse/schema/semantic failures) → bounded retries (default 3).
Original model responses are preserved (truncated) in meta. Outcomes
(first_pass / recovered / failed) plus extra tokens are persisted to
`structured_events`; `reliability_stats()` aggregates first-pass rate,
recovery rate, invalid rate and token overhead.

## Acceptance criteria
≥ 90% valid structured responses on representative small-model tasks is a
measured TARGET under live qualification; in this build environment the
protocol behavior is fixture-qualified (tests/test_phase3_structured.py) and
live-model numbers remain honestly pending (LIVE_QUALIFICATION.md).
