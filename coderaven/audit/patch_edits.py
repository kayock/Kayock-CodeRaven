"""Structured patch proposals and safe edit matching (1.1.0 Phase 8).

Small models frequently produce malformed unified diffs. This module accepts
STRUCTURED search-and-replace edit specifications instead, validates them
strictly against the authorized immutable snapshot, and generates the
unified diff deterministically INSIDE CodeRaven.

Integrity rules (preserving every 1.0.x patch-safety repair):
- model-supplied paths are NEVER trusted: the target must exist in the
  snapshot and match the validated canonical path
- unambiguous matching required: exactly one occurrence of the exact original
  source; zero or multiple matches are rejected (explicit conservative
  fuzzing must be separately validated — none is enabled by default)
- stale snapshot identity, empty changes, unsafe paths, unsupported
  operations: rejected
- the generated diff is computed from the ACTUAL snapshot content, so the
  patch pipeline's existing approval gates, staging, manifests and exit
  validation continue to apply unchanged
"""
from __future__ import annotations

import difflib

from pydantic import BaseModel
import hashlib
import json
import re
from dataclasses import dataclass, field

EDIT_SPEC_VERSION = "edit-spec-v1"


class EditSpecModel(BaseModel):
    """CR-107: the model-facing edit specification schema (validated by the
    production repair workflow before any snapshot matching)."""
    file_path: str
    original: str
    replacement: str
    explanation: str = ""
    expected_behavior_change: str = ""
    symbol: str | None = None


class EditSpecError(ValueError):
    """The edit specification is invalid, ambiguous or unsafe."""


@dataclass
class EditProposal:
    file_path: str
    original: str
    replacement: str
    explanation: str = ""
    expected_behavior_change: str = ""
    symbol: str | None = None

    def to_dict(self) -> dict:
        return {"version": EDIT_SPEC_VERSION, "file_path": self.file_path,
                "original": self.original, "replacement": self.replacement,
                "explanation": self.explanation,
                "expected_behavior_change": self.expected_behavior_change,
                "symbol": self.symbol}


def parse_edit_spec(data: dict) -> EditProposal:
    """Validate the model-supplied edit specification (fail-closed)."""
    if not isinstance(data, dict):
        raise EditSpecError("edit spec must be an object")
    if data.get("version") not in (None, EDIT_SPEC_VERSION):
        raise EditSpecError(f"unsupported edit spec version {data.get('version')!r}")
    path = (data.get("file_path") or "").replace("\\", "/").strip()
    if not path or path.startswith("/") or ".." in path.split("/") or "\x00" in path:
        raise EditSpecError(f"unsafe or missing file_path {path!r}")
    original = data.get("original")
    replacement = data.get("replacement")
    if not isinstance(original, str) or not original.strip():
        raise EditSpecError("original source is required (empty changes rejected)")
    if not isinstance(replacement, str):
        raise EditSpecError("replacement source is required")
    if original == replacement:
        raise EditSpecError("empty change: replacement equals original")
    return EditProposal(file_path=path, original=original,
                        replacement=replacement,
                        explanation=str(data.get("explanation") or "")[:2000],
                        expected_behavior_change=str(
                            data.get("expected_behavior_change") or "")[:2000],
                        symbol=data.get("symbol"))


@dataclass
class MatchResult:
    matched: bool
    count: int
    positions: list[int] = field(default_factory=list)
    reason: str | None = None


def match_edit(content: str, proposal: EditProposal) -> MatchResult:
    """Unambiguous source matching (Phase 8.2). Tolerant matching is NOT
    enabled by default; any future fuzzy strategy must be explicit,
    conservative and independently validated."""
    needle = proposal.original
    positions = []
    start = 0
    while True:
        idx = content.find(needle, start)
        if idx == -1:
            break
        positions.append(content.count("\n", 0, idx) + 1)
        start = idx + 1
    count = len(positions)
    if count == 0:
        # whitespace-normalized compatibility check is DIAGNOSTIC ONLY — it
        # never applies the edit; it just explains the rejection
        norm_content = re.sub(r"\s+", " ", content)
        norm_needle = re.sub(r"\s+", " ", needle)
        reason = ("original source not found verbatim in the snapshot"
                  + (" (a whitespace-normalized form exists — matching stays "
                     "strict; re-submit with exact source)" if norm_needle in norm_content else ""))
        return MatchResult(matched=False, count=0, reason=reason)
    if count > 1:
        return MatchResult(matched=False, count=count, positions=positions,
                           reason=f"ambiguous: {count} matches at lines {positions[:5]}")
    return MatchResult(matched=True, count=1, positions=positions)


def apply_edit(content: str, proposal: EditProposal) -> str:
    """Apply the edit to snapshot content; raises on any ambiguity."""
    result = match_edit(content, proposal)
    if not result.matched:
        raise EditSpecError(result.reason or "edit did not match")
    return content.replace(proposal.original, proposal.replacement, 1)


NOEOL_MARKER = "\\ No newline at end of file\n"


def _git_lines(text: str) -> list[str]:
    """Split on LF, retaining CR and other characters as source bytes."""
    *terminated, tail = text.split("\n")
    lines = [line + "\n" for line in terminated]
    if tail:
        lines.append(tail)
    return lines


def generate_unified_diff(path: str, before: str, after: str, *,
                          from_label: str | None = None,
                          to_label: str | None = None) -> str:
    """Deterministic in-application unified diff (Phase 8.1).

    IR-030/IR-032 (1.1.17): difflib does not emit GNU ``\\ No newline at
    end of file`` markers, so a diff for a file WITHOUT a trailing newline
    was malformed for `git apply` (the application path) while validation
    still accepted it — the two EOF-newline semantics disagreed. The
    generator now appends the marker after every diff line whose source
    line has no terminating newline, exactly as GNU diff does, making the
    validation diff and the applied diff agree byte-for-byte."""
    from_label = from_label or "a/" + path
    to_label = to_label or "b/" + path
    diff = difflib.unified_diff(
        _git_lines(before), _git_lines(after),
        fromfile=from_label, tofile=to_label)
    out: list[str] = []
    for index, raw in enumerate(diff):
        # Only the first two records are file headers. A changed source
        # line can also start with three hyphens or plus signs.
        if index >= 2 and not raw.endswith("\n"):
            # no-EOL file line: GNU diff writes the payload WITH a newline
            # followed by the marker line (IR-030)
            out.append(raw + "\n")
            out.append(NOEOL_MARKER)
        else:
            out.append(raw if raw.endswith("\n") else raw + "\n")
    return "".join(out)


def validate_proposal_against_snapshot(proposal: EditProposal, snapshot_files: set[str],
                                       file_content: str | None,
                                       snapshot_manifest_hash: str) -> dict:
    """Full proposal validation: path in snapshot, unambiguous match, and a
    validation-time integrity hash binding the exact snapshot + content
    (consumed later by the existing approval gate)."""
    if proposal.file_path not in snapshot_files:
        raise EditSpecError(f"file_path {proposal.file_path!r} is not in the "
                            "authorized snapshot")
    if file_content is None:
        raise EditSpecError("snapshot content unavailable — refusing to "
                            "validate against assumed content")
    match = match_edit(file_content, proposal)
    if not match.matched:
        raise EditSpecError(match.reason or "no unambiguous match")
    after = apply_edit(file_content, proposal)
    diff = generate_unified_diff(proposal.file_path, file_content, after)
    validation_hash = hashlib.sha256(json.dumps({
        "manifest_hash": snapshot_manifest_hash,
        "file_path": proposal.file_path,
        "content_sha": hashlib.sha256(file_content.encode("utf-8", "replace")).hexdigest(),
        "original_sha": hashlib.sha256(proposal.original.encode("utf-8", "replace")).hexdigest(),
        "replacement_sha": hashlib.sha256(proposal.replacement.encode("utf-8", "replace")).hexdigest(),
    }, sort_keys=True).encode()).hexdigest()
    return {"validated": True, "match_line": match.positions[0],
            "unified_diff": diff, "validation_hash": validation_hash,
            "snapshot_manifest_hash": snapshot_manifest_hash,
            "before_sha256": hashlib.sha256(file_content.encode("utf-8", "replace")).hexdigest(),
            "after_sha256": hashlib.sha256(after.encode("utf-8", "replace")).hexdigest()}
