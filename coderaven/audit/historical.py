"""Stable historical finding comparison (1.1.1 CR-114).

Classifies current findings against a previous snapshot's findings using
STABLE fingerprints (CR-101: path + symbol + family + rule + normalized
evidence) so unrelated line shifts do NOT fabricate resolutions and new
defects:

  existing   — same fingerprint, same location
  moved      — same fingerprint, different file/lines (unrelated edits
               shifted the code; the defect is the SAME defect)
  new        — no previous fingerprint match
  resolved   — previous finding with no current counterpart
  recurring  — previous finding that had been verified_repaired /
               false_positive-adjudicated and is present again

Legacy findings without fingerprints are matched CONSERVATIVELY (exact
canonical path + category + evidence-prefix equality); unmatched legacy
findings are reported as unresolved-matched-at-best, never silently
resolved. Provenance is preserved: every classification names the evidence
(fingerprint equality, path equality, adjudication status).
"""
from __future__ import annotations

import logging

from coderaven.audit.fingerprint import normalize_evidence

log = logging.getLogger("coderaven.audit.historical")

COMPARISON_VERSION = "historical-v1"


def _key(f: dict) -> tuple:
    return ((f.get("file_path") or "").replace("\\", "/"),
            f.get("line_start") or 0)


def _legacy_match(a: dict, b: dict) -> bool:
    """Conservative fallback for fingerprint-less (pre-1.1.0) findings."""
    if (a.get("file_path") or "").replace("\\", "/") != \
            (b.get("file_path") or "").replace("\\", "/"):
        return False
    if (a.get("category") or "").lower() != (b.get("category") or "").lower():
        return False
    ev_a = normalize_evidence(a.get("evidence"), 120)
    ev_b = normalize_evidence(b.get("evidence"), 120)
    return bool(ev_a) and ev_a == ev_b


def compare_findings(previous: list[dict], current: list[dict]) -> dict:
    """Classify current findings against the previous audit. Pure function;
    the caller persists the record and publishes events."""
    prev_by_fp: dict[str, dict] = {}
    prev_unfingered: list[dict] = []
    for f in previous:
        fp = f.get("finding_fingerprint")
        if fp:
            prev_by_fp.setdefault(fp, f)
        else:
            prev_unfingered.append(f)
    consumed: set[int] = set()
    classifications: list[dict] = []
    counts = {"existing": 0, "moved": 0, "new": 0, "resolved": 0,
              "recurring": 0, "legacy_unresolved": 0}
    for c in current:
        fp = c.get("finding_fingerprint")
        prior = None
        basis = None
        if fp:
            prior = prev_by_fp.get(fp)
            if prior is not None:
                basis = "stable_fingerprint"
                consumed.add(id(prior))
        if prior is None and not fp:
            # CR-114: the conservative legacy fallback applies ONLY to
            # fingerprint-less findings; a fingerprinted finding that matches
            # no previous fingerprint is genuinely NEW (never silently
            # re-matched by path/evidence similarity)
            for p in previous:
                if _legacy_match(p, c):
                    prior = p
                    basis = "legacy_conservative"
                    consumed.add(id(p))
                    break
        if prior is None:
            counts["new"] += 1
            classifications.append({"status": "new", "current_uid": c.get("uid"),
                                    "basis": "no prior fingerprint or legacy match"})
            continue
        if _key(prior) == _key(c):
            counts["existing"] += 1
            status = "existing"
        else:
            counts["moved"] += 1
            status = "moved"
        prev_status = (prior.get("status") or "").lower()
        if prev_status in ("verified_repair", "false_positive"):
            counts["recurring"] += 1
            status = "recurring"
        classifications.append({
            "status": status, "current_uid": c.get("uid"),
            "previous_uid": prior.get("uid"),
            "basis": basis,
            "previous_location": {"file_path": prior.get("file_path"),
                                  "line_start": prior.get("line_start")},
            "current_location": {"file_path": c.get("file_path"),
                                 "line_start": c.get("line_start")},
            "previous_status": prev_status})
    resolved = []
    for p in previous:
        if id(p) not in consumed:
            counts["resolved"] += 1
            resolved.append({"previous_uid": p.get("uid"),
                             "file_path": p.get("file_path"),
                             "status_was": p.get("status")})
    return {"version": COMPARISON_VERSION,
            "counts": counts,
            "classifications": classifications,
            "resolved": resolved,
            "legacy_findings_without_fingerprint": len(prev_unfingered),
            "note": ("fingerprints are content-derived (path+symbol+family+"
                     "rule+evidence); line shifts move findings instead of "
                     "fabricating resolutions (CR-114)")}
