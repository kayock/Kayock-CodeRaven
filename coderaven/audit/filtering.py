"""Staged finding filtering (1.1.0 Phase 4.2).

Efficient filtering BEFORE expensive verification. The pipeline validates
source identity, source evidence and claim structure, detects duplicate
candidates, and prioritizes surviving findings for the (optionally capped)
verification budget.

Integrity rules:
- Filtering decisions are AUDITABLE: every decision (passed or excluded)
  carries a stage, a reason and the finding uid; decisions are persisted in
  the job checkpoint and published as events.
- Filtering NEVER erases findings: an excluded finding keeps its stored
  status (suspected_defect / requires_human_review) and stays visible in the
  findings interface and in release qualification (deferred work is
  disclosed, never hidden).
- Category-appropriate evidence requirements: an ordinary logic defect does
  not need security-specific source/sink fields — requiring them would just
  generate noise.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from coderaven.audit.classification import NON_DEFECT_STATUSES
from coderaven.audit.findings import SEVERITIES, validate_location

log = logging.getLogger("coderaven.audit.filtering")

FILTER_STAGES = ("location", "evidence", "malformed", "duplicate", "priority")


@dataclass
class FilterDecision:
    finding_uid: str
    stage: str
    passed: bool
    reason: str

    def to_dict(self) -> dict:
        return {"uid": self.finding_uid, "stage": self.stage,
                "passed": self.passed, "reason": self.reason}


@dataclass
class FilterResult:
    survivors: list[dict] = field(default_factory=list)
    deferred_budget: list[dict] = field(default_factory=list)  # {uid, id}
    decisions: list[FilterDecision] = field(default_factory=list)
    excluded_ids: set[int] = field(default_factory=set)

    def summary(self) -> dict:
        by_stage: dict[str, int] = {}
        for d in self.decisions:
            if not d.passed:
                by_stage[d.stage] = by_stage.get(d.stage, 0) + 1
        return {"input": len({d.finding_uid for d in self.decisions}),
                "survivors": len(self.survivors),
                "excluded_by_stage": by_stage,
                "deferred_budget": len(self.deferred_budget)}


def _has_content(f: dict, key: str) -> bool:
    v = f.get(key)
    return bool(v and str(v).strip())


def evidence_requirement(finding: dict) -> list[str]:
    """Category-appropriate evidence requirements (Phase 4.1). Returns the
    list of unmet requirement names; empty = satisfied."""
    category = (finding.get("category") or "").lower()
    problems: list[str] = []
    # universal: every meaningful hypothesis needs a location + explanation
    if not (finding.get("file_path") or "").strip():
        problems.append("missing location")
    if not _has_content(finding, "explanation") and not _has_content(finding, "evidence"):
        problems.append("neither evidence nor explanation present")
    # security-family findings additionally identify source/sink context
    security_family = {"security", "sql_injection", "path_traversal",
                       "xss", "authentication", "authorization"}
    if category in security_family:
        has_substantive = (_has_content(finding, "impact")
                           or len((finding.get("evidence") or "").strip()) >= 10
                           or len((finding.get("explanation") or "").strip()) >= 20)
        if not has_substantive:
            problems.append("security claim lacks impact, source evidence or "
                            "substantive context")
    return problems


class FindingFilterPipeline:
    """Staged pre-verification filter (Phase 4.2, recommended sequence)."""

    def __init__(self, snapshot_files: set[str], snapshot_root=None, *,
                 verification_budget: int | None = None):
        self.snapshot_files = snapshot_files
        self.snapshot_root = snapshot_root
        self.budget = verification_budget

    def run(self, findings: list[dict]) -> FilterResult:
        result = FilterResult()
        seen_fingerprints: dict[str, dict] = {}
        candidates: list[tuple[int, dict]] = []
        for f in findings:
            uid = f.get("uid") or f"finding-{f.get('id')}"
            # stage 0 (P1.4): non-defect classifications (style, hygiene,
            # modernization) never consume AI verification — the rows stay
            # stored and visible exactly as the analyzer reported them
            if (f.get("status") or "").lower() in NON_DEFECT_STATUSES:
                result.decisions.append(FilterDecision(
                    uid, "priority", False,
                    "non-defect classification (style/tool hygiene) — "
                    "retained and visible, not AI-verified"))
                result.excluded_ids.add(f["id"])
                continue
            # stage 1: source identity and location
            loc_err = None
            try:
                loc_err = validate_location(dict(f), self.snapshot_files,
                                            self.snapshot_root)
            except Exception as exc:
                loc_err = f"location validation error: {exc}"
            if loc_err:
                result.decisions.append(FilterDecision(uid, "location", False, loc_err))
                result.excluded_ids.add(f["id"])
                continue
            result.decisions.append(FilterDecision(uid, "location", True, "ok"))
            # stage 2: evidence validation (category-appropriate)
            unmet = evidence_requirement(f)
            if unmet:
                result.decisions.append(FilterDecision(
                    uid, "evidence", False, "; ".join(unmet)))
                result.excluded_ids.add(f["id"])
                continue
            result.decisions.append(FilterDecision(uid, "evidence", True, "ok"))
            # stage 3: malformed claims
            if (f.get("title") or "").strip() == "" or \
                    (f.get("severity") or "").lower() not in SEVERITIES:
                result.decisions.append(FilterDecision(
                    uid, "malformed", False,
                    f"title empty or severity {f.get('severity')!r} invalid"))
                result.excluded_ids.add(f["id"])
                continue
            result.decisions.append(FilterDecision(uid, "malformed", True, "ok"))
            # stage 4: duplicate candidates (stable fingerprint match)
            fp = f.get("finding_fingerprint")
            if fp and fp in seen_fingerprints:
                prior = seen_fingerprints[fp]
                result.decisions.append(FilterDecision(
                    uid, "duplicate", False,
                    f"same stable fingerprint as {prior.get('uid')}"))
                result.excluded_ids.add(f["id"])
                continue
            if fp:
                seen_fingerprints[fp] = f
            result.decisions.append(FilterDecision(uid, "duplicate", True, "ok"))
            candidates.append((self._priority(f), f))
        # stage 5: prioritization (and optional verification budget)
        candidates.sort(key=lambda pair: -pair[0])
        for rank, (_prio, f) in enumerate(candidates):
            if self.budget is not None and rank >= self.budget:
                result.deferred_budget.append({"uid": f.get("uid") or str(f.get("id")),
                                               "id": f.get("id")})
                result.decisions.append(FilterDecision(
                    f.get("uid") or str(f.get("id")), "priority", False,
                    "deferred: verification budget exhausted (finding retained, "
                    "stays suspected_defect and visible)"))
                continue
            result.survivors.append(f)
        return result

    # categories whose claims are security-relevant (prioritized for the
    # verification budget ahead of generic code-quality claims)
    _SECURITY_CATEGORIES = {"security", "sql_injection", "path_traversal",
                            "xss", "authentication", "authorization",
                            "injection", "crypto", "secrets", "code_execution",
                            "dangerous_api", "dependency_vulnerability"}

    @staticmethod
    def _priority(f: dict) -> int:
        from coderaven.audit.findings import SEVERITIES, SEVERITY_RANK

        # higher severity => higher priority (critical first, info last)
        score = 10 * (len(SEVERITIES) - 1
                      - SEVERITY_RANK.get((f.get("severity") or "low").lower(), 1))
        if f.get("origin_type") == "ai":
            score += 3  # AI claims always need independent verification
        if (f.get("category") or "").lower() in FindingFilterPipeline._SECURITY_CATEGORIES:
            # P1.4: meaningful security hypotheses outrank generic quality
            # claims when the budget is capped (job 65: 8 slots consumed by
            # style-family rows before any AI claim was considered)
            score += 4
        if _has_content(f, "evidence"):
            score += 2
        if _has_content(f, "reproduction"):
            score += 1
        return score
