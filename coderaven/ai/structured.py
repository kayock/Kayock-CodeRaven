"""Structured-output handling: JSON extraction, repair, validation.

Model JSON is repaired with bounded, deterministic strategies before a retry
with explicit error feedback. Validation is schema-driven (pydantic) so a
malformed agent answer can never flow into the findings database unvalidated.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from coderaven.ai.base import Message

log = logging.getLogger("coderaven.ai.structured")

T = TypeVar("T", bound=BaseModel)


def extract_json_block(text: str) -> str | None:
    """Find the outermost JSON object/array in a model response, tolerating
    markdown fences and stray prose.

    Fenced bodies are returned as a whole so later repair can fix unescaped
    quotes inside evidence strings. A balanced-brace walk is used only when
    there is no fence; a last-brace fallback preserves truncated walks.
    """
    if not text:
        return None
    fence = re.search(r"```(?:json)?\s*(.+?)```", text, re.DOTALL)
    if fence:
        body = fence.group(1).strip()
        if body[:1] in "{[":
            return body
        text = body
    else:
        text = text.strip()

    def _walk(src: str) -> str | None:
        for opener, closer in (("{", "}"), ("[", "]")):
            start = src.find(opener)
            if start == -1:
                continue
            depth = 0
            in_str = False
            esc = False
            for i in range(start, len(src)):
                ch = src[i]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                    continue
                if ch == '"':
                    in_str = True
                elif ch == opener:
                    depth += 1
                elif ch == closer:
                    depth -= 1
                    if depth == 0:
                        return src[start:i + 1]
        return None

    # IR-025 (1.1.17): the walk used to try '{' FIRST, so a response whose
    # payload is an ARRAY was truncated to its first element — every
    # sibling element was silently discarded. Both opener walks are now
    # computed and the LONGEST parseable candidate wins (arrays keep all
    # elements; objects still win when the array walk only caught a
    # fragment).
    candidates: list[str] = []
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        if start == -1:
            continue
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    candidates.append(text[start:i + 1])
                    break
    parseable = []
    for cand in candidates:
        try:
            json.loads(cand)
            parseable.append(cand)
        except json.JSONDecodeError:
            continue
    if parseable:
        return max(parseable, key=len)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return text[start:end + 1]
    start = text.find("[")
    end = text.rfind("]")
    if start != -1 and end > start:
        return text[start:end + 1]
    # last resort: the first balanced walk (as 1.1.16's fallback did)
    return candidates[0] if candidates else None


def _escape_inner_quotes(candidate: str) -> str:
    """Escape unescaped double quotes that sit inside JSON string values.

    Models quoting source code in ``evidence`` often emit a literal ``"``
    that is not JSON-escaped. That must not discard the finding: the
    characters already produced by the model are preserved, only the
    surrounding JSON syntax is repaired. A quote is treated as a real
    string terminator only when the next non-space character is a JSON
    delimiter (``,``, ``}``, ``]``, or ``:``).
    """
    out: list[str] = []
    in_str = False
    esc = False
    i = 0
    n = len(candidate)
    while i < n:
        ch = candidate[i]
        if not in_str:
            out.append(ch)
            if ch == '"':
                in_str = True
            i += 1
            continue
        if esc:
            out.append(ch)
            esc = False
            i += 1
            continue
        if ch == "\\":
            out.append(ch)
            esc = True
            i += 1
            continue
        if ch == '"':
            j = i + 1
            while j < n and candidate[j] in " \t\r\n":
                j += 1
            if j >= n or candidate[j] in ",}]:":
                out.append(ch)
                in_str = False
                i += 1
                continue
            out.append("\\")
            out.append('"')
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def repair_json(candidate: str) -> str | None:
    """Deterministic repairs: trailing commas, inner quotes, single quotes.

    IR-026 (1.1.17): a candidate that ALREADY parses is returned
    UNCHANGED — syntax repair must never modify string VALUES. 1.1.16
    unconditionally rewrote smart quotes ("\u201c" -> '"'), silently
    altering evidence content such as quoted source code; raw unicode
    quotes inside a JSON string are legal content, not syntax damage."""
    try:
        json.loads(candidate)
        return candidate
    except json.JSONDecodeError:
        pass
    # Lexical tokens protect complete JSON strings, including escapes.
    # Apply punctuation and comma repairs only outside string tokens.
    tokens = re.compile(r'"(?:[^"\\]|\\.)*"|//[^\r\n]*|,\s*(?=[}\]])', re.DOTALL)
    for source in (candidate, _escape_inner_quotes(candidate)):
        fixed = tokens.sub(lambda match: match[0] if match[0].startswith('"') else "", source)
        try:
            json.loads(fixed)
            return fixed
        except json.JSONDecodeError:
            continue
    # Python-style quoted containers are accepted only when the literal
    # parser can identify their values without rewriting their characters.
    import ast

    try:
        value = ast.literal_eval(candidate)
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (SyntaxError, ValueError, TypeError, RecursionError):
        pass
    return None


def parse_structured(text: str) -> object | None:
    """Parse a model response into Python data; None when unrepairable."""
    block = extract_json_block(text)
    if not block:
        return None
    for attempt in (block, repair_json(block) or ""):
        if not attempt:
            continue
        try:
            return json.loads(attempt)
        except json.JSONDecodeError:
            continue
    return None


def validate_model[T: BaseModel](data: object, schema: type[T]) -> T | None:
    if data is None:
        return None
    try:
        return schema.model_validate(data)
    except ValidationError as exc:
        log.debug("schema validation failed: %s", str(exc)[:400])
        return None


RETRY_INSTRUCTION = (
    "Your previous response was not valid JSON matching the requested schema.\n"
    "Schema error: {error}\n"
    "Respond again with ONLY a valid JSON object that matches the schema exactly. "
    "No prose, no markdown fences."
)


async def ask_json[T: BaseModel](agent, prompt_messages: list, schema: type[T], *,
                   max_attempts: int = 2) -> tuple[T | None, dict]:
    """Request a JSON object from an agent, repair and validate it.

    ``agent`` must expose ``complete(messages, stream_cb=None)`` returning
    (LLMResponse, usage_delta). Returns (validated_model, meta) — the model is
    None when the provider or schema failed after all attempts.
    """
    meta = {"attempts": 0, "repair_used": False, "parse_ok": False}
    last_error = None
    for attempt in range(max_attempts):
        meta["attempts"] = attempt + 1
        msgs = list(prompt_messages)
        if attempt > 0 and last_error:
            msgs.append(Message("assistant", "(previous invalid response omitted)"))
            msgs.append(Message("user", RETRY_INSTRUCTION.format(error=last_error)))
        try:
            response, _usage = await agent.complete(msgs)
        except Exception as exc:
            meta["provider_error"] = str(exc)
            raise
        meta["parse_ok"] = False
        data = parse_structured(response.content)
        if data is None:
            last_error = "response was not parseable JSON"
            continue
        model_obj = validate_model(data, schema)
        if model_obj is None:
            try:
                # surface the first pydantic error for the retry prompt
                schema.model_validate(data)
            except ValidationError as exc:
                last_error = str(exc.errors()[:3])[:500]
            continue
        meta["parse_ok"] = True
        meta["repair_used"] = attempt > 0
        return model_obj, meta
    return None, meta


# ============================================================================
# 1.1.0 Phase 3.3: staged structured-output recovery with reliability
# accounting. Pipeline per attempt: safe JSON extraction -> syntax
# validation -> schema validation -> semantic validation -> TARGETED
# correction prompt (distinct instructions for parse/schema/semantic
# failures) -> bounded retries. Provider-native constrained decoding is used
# when the capability probe established support. Original model responses
# are preserved (truncated) for diagnostics. Nothing in the pipeline ever
# invents code evidence or defect claims: a response that cannot be
# validated stays failed.
# ============================================================================

CORRECTION_PARSE = (
    "Your previous response was not parseable JSON.\n"
    "Respond again with ONLY one valid JSON object matching the schema. "
    "No prose, no markdown fences, no trailing commas. "
    "If evidence quotes source code, JSON-escape every double-quote and "
    "backslash inside string values (use \\\" and \\\\)."
)
CORRECTION_SCHEMA = (
    "Your previous response was valid JSON but did NOT match the required "
    "schema.\nSchema error: {error}\n"
    "Respond again with ONLY a valid JSON object that matches the schema "
    "exactly. Keep the same top-level keys."
)
CORRECTION_SEMANTIC = (
    "Your previous response matched the schema but failed semantic "
    "validation: {error}\n"
    "Correct ONLY the noted problem; do not invent new content."
)

SEMANTIC_MAX_LEN = 500


def semantic_validate(data: object, schema_name: str) -> str | None:
    """Semantic validation beyond pydantic. Returns an error string or None.
    Conservative: only check what is objectively checkable, never 'smell'."""
    if not isinstance(data, dict):
        return None
    if schema_name == "BatchReport":
        findings = data.get("findings")
        if isinstance(findings, list):
            for f in findings[:50]:
                if isinstance(f, dict):
                    cat = f.get("category")
                    if isinstance(cat, str) and cat != cat.strip().lower():
                        f["category"] = cat.strip().lower()
            return None
    if schema_name == "ExaminationReport":
        examined = data.get("examined")
        if isinstance(examined, list):
            paths = [e.get("path") for e in examined if isinstance(e, dict)]
            if len(paths) != len(set(paths)):
                return "duplicate examined paths — one acknowledgement per path"
    return None


def record_structured_event(db, *, job_id, agent_role, schema_name, attempt,
                            outcome, constrained, attempts_used, extra_tokens,
                            error) -> None:
    if db is None:
        return
    try:
        db.insert("structured_events", {
            "job_id": job_id, "agent_role": agent_role,
            "schema_name": schema_name, "attempt": attempt,
            "outcome": outcome, "constrained": 1 if constrained else 0,
            "attempts_used": attempts_used,
            "extra_tokens": int(extra_tokens or 0),
            "error": (error or "")[:500], "created_at": time.time()})
    except Exception:
        pass


def reliability_stats(db, *, job_id: int | None = None,
                      schema_name: str | None = None) -> dict:
    """Aggregate reliability metrics from structured_events (Phase 3.3 /
    Phase 10). Undefined stays None when no events exist."""
    where, params = [], []
    if job_id is not None:
        where.append("job_id = ?")
        params.append(job_id)
    if schema_name:
        where.append("schema_name = ?")
        params.append(schema_name)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    try:
        rows = db.query(
            f"SELECT outcome, COUNT(*) AS n, COALESCE(SUM(extra_tokens), 0) AS tokens "  # nosec: internal constants + bound params
            f"FROM structured_events {clause} GROUP BY outcome", params)
    except Exception:
        return {"events": 0}
    counts = {r["outcome"]: r["n"] for r in rows}
    total = sum(counts.values())
    first = counts.get("first_pass", 0)
    recovered = counts.get("recovered", 0)
    failed = counts.get("failed", 0)
    # IR-027 (1.1.17): recovery-token totals come from rows that actually
    # consumed RECOVERY budget (recovered/failed) — first_pass rows carry
    # no extra tokens by construction, and 1.1.16 summed every outcome.
    tokens = sum(r["tokens"] for r in rows if r["outcome"] in ("recovered", "failed"))
    valid = first + recovered
    return {"events": total,
            "first_pass": first,
            "recovered": recovered,
            "failed": failed,
            "first_pass_rate": (first / total) if total else None,
            "recovery_success_rate": (recovered / (total - first)) if total > first else None,
            "final_failure_rate": (failed / total) if total else None,
            "valid_rate": (valid / total) if total else None,
            "extra_recovery_tokens": tokens}


async def request_structured[T: BaseModel](agent, messages: list, schema: type[T], *,
                             schema_name: str = "response",
                             max_attempts: int = 3,
                             constrained: bool = False,
                             constrained_payload: dict | None = None,
                             db=None, job_id: int | None = None,
                             ) -> tuple[T | None, dict]:
    """Staged structured-output request with bounded recovery.

    Returns (validated_model | None, meta). meta carries: attempts, outcome
    (first_pass/recovered/failed), constrained, extra_tokens, raw responses
    (truncated), per-stage errors. The event is persisted to
    structured_events when ``db`` is supplied."""
    meta: dict = {"attempts": 0, "outcome": "failed", "constrained": constrained,
                  "parse_ok": False, "raw_responses": [], "stage_errors": [],
                  "extra_tokens": 0}
    last_error: str | None = None
    correction = None
    outcome = "failed"
    for attempt in range(max_attempts):
        meta["attempts"] = attempt + 1
        msgs = list(messages)
        if attempt > 0 and last_error:
            msgs.append(Message("assistant", "(previous invalid response omitted)"))
            msgs.append(Message("user", correction or RETRY_INSTRUCTION.format(
                error=last_error)))
        try:
            if constrained and constrained_payload:
                response = await agent.complete_constrained(
                    msgs, structured_request=constrained_payload)
            else:
                response, _u = await agent.complete(msgs)
        except Exception as exc:
            from coderaven.ai.base import RequestBudgetExceeded
            if isinstance(exc, RequestBudgetExceeded):
                # CR-H: a retry whose appended correction messages would push
                # the request past the enforced budget is REFUSED — recorded
                # and re-raised so the unit of work fails honestly (nothing
                # is marked examined; recovery can retry it later).
                meta["outcome"] = "failed_budget_guard"
                meta["stage_errors"].append("retry refused: " + str(exc))
            meta["provider_error"] = str(exc)
            raise
        text = (response.content or "")
        meta["raw_responses"].append(text[:2000])
        # IR-027 (1.1.17): "extra" tokens are the cost of RECOVERY —
        # attempt 0's completion tokens are the base cost of the request,
        # not extra. 1.1.16 counted them, inflating extra_recovery_tokens
        # for every first-pass success.
        if attempt > 0:
            meta["extra_tokens"] += int(response.completion_tokens or 0)
        data = parse_structured(text)
        if data is None:
            last_error = "response was not parseable JSON"
            meta["stage_errors"].append(last_error)
            correction = CORRECTION_PARSE
            continue
        model_obj = validate_model(data, schema)
        if model_obj is None:
            try:
                schema.model_validate(data)
            except ValidationError as exc:
                last_error = str(exc.errors()[:3])[:500]
            meta["stage_errors"].append(f"schema: {last_error}")
            correction = CORRECTION_SCHEMA.format(error=last_error)
            continue
        sem_err = semantic_validate(data, schema_name)
        if sem_err:
            last_error = sem_err[:SEMANTIC_MAX_LEN]
            meta["stage_errors"].append(f"semantic: {sem_err[:200]}")
            correction = CORRECTION_SEMANTIC.format(error=last_error)
            continue
        meta["parse_ok"] = True
        outcome = "first_pass" if attempt == 0 else "recovered"
        meta["outcome"] = outcome
        record_structured_event(db, job_id=job_id,
                                agent_role=getattr(getattr(agent, "role", None),
                                                   "key", None),
                                schema_name=schema_name, attempt=meta["attempts"],
                                outcome=outcome, constrained=constrained,
                                attempts_used=meta["attempts"],
                                extra_tokens=meta["extra_tokens"],
                                error=None)
        return model_obj, meta
    record_structured_event(db, job_id=job_id,
                            agent_role=getattr(getattr(agent, "role", None),
                                               "key", None),
                            schema_name=schema_name, attempt=meta["attempts"],
                            outcome=outcome, constrained=constrained,
                            attempts_used=meta["attempts"],
                            extra_tokens=meta["extra_tokens"],
                            error=(meta["stage_errors"] or ["unspecified"])[-1])
    return None, meta


# imported late to avoid a circular import at module load
