"""Stable finding fingerprints (CR-101).

A finding's identity must survive unrelated source edits: inserting lines
above a defect must not change which historical finding refers to it. The
fingerprint therefore NEVER depends on absolute line numbers or generated
titles alone. It combines:

- canonical repository path (normalized separators, ``./`` stripped)
- symbol identity (nearest enclosing function/class/method qualified name,
  when the snapshot index has one)
- defect family (category)
- analyzer rule identity (origin_tool / rule id) when present
- normalized source evidence (whitespace/case/line-number stripped)

Two findings of the same defect reported by different agents produce the
same fingerprint; the same finding shifted by unrelated edits keeps its
fingerprint because only relative source content and symbol identity enter
the hash.
"""
from __future__ import annotations

import hashlib
import re


def canonical_path(path: str | None) -> str:
    p = (path or "").replace("\\", "/").strip()
    while p.startswith("./"):
        p = p[2:]
    return p


def normalize_evidence(text: str | None, max_chars: int = 240) -> str:
    """Normalize source evidence: strip leading line-number rulers (``123| ``),
    collapse whitespace, lowercase, drop blank segments."""
    if not text:
        return ""
    cleaned = re.sub(r"^\s*\d+\s*\|\s?", "", text, flags=re.MULTILINE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    return cleaned[:max_chars]


def symbol_identity(symbol: dict | None, finding: dict | None = None) -> str:
    """Qualified symbol name when known; else a best-effort fallback derived
    from the finding itself (empty string — never a line-derived proxy)."""
    if symbol:
        q = (symbol.get("qualified_name") or symbol.get("name") or "").strip()
        if q:
            return q
    return ""


def finding_fingerprint(finding: dict, symbol: dict | None = None) -> str:
    """Deterministic fingerprint (blake2b-128, non-crypto). Components that
    are absent contribute an explicit marker rather than being skipped, so
    component presence itself is part of the identity."""
    comps = [
        "path=" + canonical_path(finding.get("file_path")),
        "sym=" + symbol_identity(symbol, finding),
        "family=" + (finding.get("category") or "").strip().lower(),
        "rule=" + (finding.get("origin_tool") or finding.get("analyzer") or "").strip().lower(),
        "ev=" + normalize_evidence(finding.get("evidence")),
    ]
    payload = "\x1f".join(comps)
    return hashlib.blake2b(payload.encode("utf-8", "replace"), digest_size=16).hexdigest()


def fingerprints_equal(a: str | None, b: str | None) -> bool:
    """Fingerprint equality treats legacy NULL fingerprints as incompatible
    (never equal) — pre-1.1.0 findings cannot silently match new ones."""
    return bool(a) and bool(b) and a == b
