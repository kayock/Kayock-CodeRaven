"""Findings presentation (1.1.0 Phase 4.4).

Distinguishes presentation tiers WITHOUT inventing unsupported numerical
confidence scores: tiers follow from recorded status, severity, evidence
presence and merge provenance. Every retained finding stays inspectable;
hidden or collapsed findings are never excluded from release qualification —
the qualification gate reads the findings table directly, not the
presentation layer.
"""
from __future__ import annotations

from dataclasses import dataclass

TIER_ORDER = ("verified_blocking", "review_worthy", "suspected",
              "inconclusive", "informational", "recommendation",
              "duplicate_absorbed")

GATE_STATUSES = {"verified_defect", "false_positive", "verified_repair",
                 "accepted_risk"}
INCONCLUSIVE_STATUSES = {"inconclusive", "disputed_finding",
                         "requires_human_review"}
RECOMMENDATION_CATEGORIES = {"lint", "style", "maintainability", "documentation"}


@dataclass
class Presentation:
    tier: str
    reasons: list[str]

    def to_dict(self) -> dict:
        return {"tier": self.tier, "reasons": self.reasons}


def present_tier(finding: dict) -> Presentation:
    """Map a finding row to its presentation tier with explicit reasons."""
    status = (finding.get("status") or "suspected_defect").lower()
    severity = (finding.get("severity") or "low").lower()
    category = (finding.get("category") or "").lower()
    has_evidence = bool((finding.get("evidence") or "").strip())
    merged = int(finding.get("merged_count") or 0)
    reasons: list[str] = []

    if status in GATE_STATUSES:
        reasons.append(f"status {status} is gate-relevant")
        if status == "verified_defect":
            return Presentation("verified_blocking", [*reasons, "repair verified"])
        if status == "false_positive":
            return Presentation("duplicate_absorbed", reasons)
        reasons.append("non-blocking proof-claim status")
    if status == "verified_repair":
        return Presentation("verified_blocking", [*reasons, "repair verified"])
    if status in INCONCLUSIVE_STATUSES:
        reasons.append(f"status {status}: unresolved uncertainty kept visible")
        return Presentation("inconclusive", reasons)
    if status in ("informational", "tool_warning"):
        reasons.append(f"status {status}: analyzer observation retained from "
                       "the tool, not a defect claim and not AI-verified")
        return Presentation("informational", reasons)
    if severity == "info" or category in RECOMMENDATION_CATEGORIES:
        reasons.append(f"informational ({category or severity}) — not a defect claim")
        return Presentation("informational", reasons)
    if merged > 0:
        reasons.append(f"{merged} duplicate report(s) merged into this finding "
                       "(evidence and origins preserved in finding_merges)")
    if status == "suspected_defect" and has_evidence and severity in ("critical", "high", "medium"):
        reasons.append(f"evidence-backed {severity} claim supports human review")
        return Presentation("review_worthy", reasons)
    if status == "suspected_defect":
        reasons.append("suspected claim without complete evidence "
                       "(unverified, retained and inspectable)")
        return Presentation("suspected", reasons)
    reasons.append(f"status {status}")
    return Presentation("suspected", reasons)


def prioritize(findings: list[dict]) -> list[dict]:
    """Stable presentation ordering: gate-relevant first, then tiers in
    TIER_ORDER, then severity rank, then id. Presentation only — the release
    qualification gate consumes the full set independently."""
    from coderaven.audit.findings import SEVERITY_RANK

    def key(f: dict):
        tier = present_tier(f).tier
        status = (f.get("status") or "").lower()
        gate = 0 if status in GATE_STATUSES else 1
        return (gate, TIER_ORDER.index(tier),
                SEVERITY_RANK.get((f.get("severity") or "low").lower(), 1),
                f.get("id") or 0)

    return sorted(findings, key=key)
