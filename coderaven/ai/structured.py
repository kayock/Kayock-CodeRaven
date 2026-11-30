"""Structured-output handling: JSON extraction, repair, validation.

Model JSON is repaired with bounded, deterministic strategies before a retry
with explicit error feedback. Validation is schema-driven (pydantic) so a
malformed agent answer can never flow into the findings database unvalidated.
"""
from __future__ import annotations

import json
import logging
import re
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from coderaven.ai.base import Message

log = logging.getLogger("coderaven.ai.structured")

T = TypeVar("T", bound=BaseModel)


def extract_json_block(text: str) -> str | None:
    """Find the outermost JSON object/array in a model response, tolerating
    markdown fences and stray prose."""
    if not text:
        return None
    fence = re.search(r"```(?:json)?\s*(.+?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    else:
        text = text.strip()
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
                    return text[start:i + 1]
    return None


def repair_json(candidate: str) -> str | None:
    """Deterministic repairs: trailing commas, smart quotes, single quotes."""
    fixed = candidate.replace("\u201c", '"').replace("\u201d", '"').replace("\u2019", "'")
    fixed = re.sub(r",\s*([}\]])", r"\1", fixed)
    # single-quoted keys/strings -> double quotes (best effort, ASCII only)
    if not re.search(r':\s*"', fixed) and "'" in fixed:
        fixed = fixed.replace("'", '"')
    # strip line comments
    fixed = re.sub(r"^\s*//.*$", "", fixed, flags=re.MULTILINE)
    try:
        json.loads(fixed)
        return fixed
    except json.JSONDecodeError:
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


# imported late to avoid a circular import at module load
