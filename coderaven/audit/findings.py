"""Finding schema constants, status transitions, validation and deduplication.

Statuses (product spec §7):
  suspected_defect, verified_defect, disputed_finding, false_positive,
  verified_repair, unverified_repair, accepted_risk, inconclusive,
  requires_human_review.

Rule: an AI-generated finding may only become verified_defect when an
independent verification pass confirmed it against actual source (see
agents.verifier). Analyzer findings are deterministic tool output; their status
remains suspected_defect until a human or the verifier adjudicates them.
"""
from __future__ import annotations

import hashlib
import json
import re
from difflib import SequenceMatcher

from coderaven.repo.languages import physical_lines
from coderaven.analyzers.base import Finding

# CR-042/050: ONE authoritative status vocabulary and transition model,
# shared by API, verifier, qualification, reports and UI. Repair lifecycle:
# verified_defect -> unverified_repair (patch proposed) -> verified_repair
# (repair verified with evidence) or back to verified_defect/suspected_defect
# on defect recurrence. The 1.0.3 table contained "repaired", a status that
# never existed in FINDING_STATUSES, and omitted the real repair statuses.
FINDING_STATUS_TRANSITIONS = {
    "suspected_defect": {"verified_defect", "false_positive", "accepted_risk",
                         "requires_human_review", "disputed_finding",
                         "inconclusive"},
    "verified_defect": {"unverified_repair", "accepted_risk", "false_positive",
                        "requires_human_review", "disputed_finding",
                        "inconclusive"},
    "false_positive": {"suspected_defect", "verified_defect",
                       "disputed_finding", "inconclusive", "accepted_risk"},
    "disputed_finding": {"suspected_defect", "verified_defect",
                         "false_positive", "accepted_risk",
                         "requires_human_review", "inconclusive",
                         "unverified_repair"},
    "inconclusive": {"suspected_defect", "verified_defect", "false_positive",
                     "accepted_risk", "requires_human_review",
                     "disputed_finding", "unverified_repair"},
    "requires_human_review": {"verified_defect", "false_positive",
                              "accepted_risk", "suspected_defect",
                              "disputed_finding", "inconclusive",
                              "unverified_repair"},
    "accepted_risk": {"suspected_defect", "verified_defect", "false_positive",
                      "requires_human_review"},
    # repair lifecycle (CR-050)
    "unverified_repair": {"verified_repair", "suspected_defect",
                          "verified_defect", "false_positive", "accepted_risk",
                          "requires_human_review", "disputed_finding",
                          "inconclusive"},
    "verified_repair": {"suspected_defect", "verified_defect",
                        "accepted_risk", "false_positive",
                        "requires_human_review", "inconclusive"},
}

# statuses whose manual assignment REQUIRES recorded authority + substantive
# evidence, and which release gates consult (CR-046). accepted_risk is a
# DECISION (risk acceptance), false_positive/verified_repair are PROOF
# claims — the evidence requirement differs deliberately.
GATE_RELEVANT_STATUSES = {"verified_defect", "false_positive",
                          "verified_repair", "accepted_risk"}
# decisions that CLAIM something is proven true/false — require supporting
# evidence; accepted_risk does not claim proof, only recorded responsibility
EVIDENCE_REQUIRED_STATUSES = {"verified_defect", "false_positive",
                              "verified_repair"}
# CR-046: explicit authority declarations. Self-declared local authority is
# recorded as such — clearly distinguishable from authenticated identity.
VALID_AUTHORITIES = {"declared_local_operator", "authenticated_identity"}


def _meaningful_text(text: str, *, min_chars: int, min_words: int) -> bool:
    """CR-046: a justification is meaningful only if it actually explains —
    minimum length alone accepted 'aaaaaaa' as adjudication rationale."""
    t = (text or "").strip()
    if len(t) < min_chars:
        return False
    words = {w.strip(".,;:()[]\"'").lower() for w in t.split() if w.strip(".,;:()[]\"'")}
    return len(words) >= min_words


def adjudicate_finding(db, events, finding_id: int, new_status: str, *,
                       adjudicator: str, justification: str,
                       authority: str | None = None,
                       evidence_note: str | None = None) -> dict:
    """CR-042/046/047: THE single enforcement point for finding status
    transitions — atomic and concurrency-safe.

    - validates the transition against FINDING_STATUS_TRANSITIONS, re-reading
      the current status INSIDE the transaction (no stale-state races)
    - gate-relevant statuses require an explicitly DECLARED authority
      (declared_local_operator or authenticated_identity — recorded verbatim
      so self-declared local authority stays distinguishable); there is no
      anonymous default
    - proven-claim statuses (verified_defect, false_positive,
      verified_repair) additionally require substantive supporting evidence;
      accepted_risk requires justification + authority but not proof evidence
      (accepting a risk is not proving a finding false)
    - finding update + append-only adjudication row happen in ONE atomic
      transaction; a failure rolls back BOTH
    - events are published only after the transaction commits
    """
    import time as _t

    if new_status not in FINDING_STATUSES:
        raise ValueError(f"unknown status {new_status!r}")
    if not _meaningful_text(justification, min_chars=20, min_words=5):
        raise ValueError(
            "adjudication requires a meaningful justification "
            "(>= 20 chars, >= 5 distinct words) — a length-only or "
            "content-free rationale is rejected")
    if not (adjudicator or "").strip():
        raise ValueError(
            "adjudication requires a recorded adjudicator identity — "
            "anonymous gate decisions are not accepted")
    if new_status in GATE_RELEVANT_STATUSES:
        if authority not in VALID_AUTHORITIES:
            raise ValueError(
                f"gate-relevant status {new_status!r} requires explicitly "
                f"declared authority (one of {sorted(VALID_AUTHORITIES)}) — "
                "no implicit local-operator fallback exists")
    if new_status in EVIDENCE_REQUIRED_STATUSES:
        if not _meaningful_text(evidence_note or "", min_chars=15, min_words=3):
            raise ValueError(
                f"status {new_status!r} claims a verified fact and requires "
                "substantive supporting evidence (evidence_note)")
    now = _t.time()
    # CR-047: ONE atomic transaction — validation re-reads the committed
    # state, so concurrent adjudications serialize instead of racing
    with db.transaction():
        row = db.query_one("SELECT * FROM findings WHERE id = ?", (finding_id,))
        if not row:
            raise ValueError(f"finding {finding_id} not found")
        old_status = row["status"] or "suspected_defect"
        if new_status != old_status and new_status not in FINDING_STATUS_TRANSITIONS.get(
                old_status, set()):
            raise ValueError(
                f"invalid transition {old_status!r} -> {new_status!r} — allowed: "
                f"{sorted(FINDING_STATUS_TRANSITIONS.get(old_status, set()))}")
        updates = {"status": new_status, "updated_at": now}
        verification = {}
        try:
            verification = json.loads(row["verification_json"] or "{}")
            if not isinstance(verification, dict):
                verification = {}
        except (ValueError, TypeError):
            verification = {}
        if new_status == "accepted_risk":
            verification["risk_acceptance"] = {
                "authorized_by": adjudicator.strip(),
                "authority": authority,
                "justification": justification.strip(),
                "evidence_note": evidence_note,
                "adjudicated_at": now,
            }
            updates["verification_json"] = json.dumps(verification, default=str)
        elif new_status in GATE_RELEVANT_STATUSES:
            verification["manual_adjudication"] = {
                "adjudicator": adjudicator.strip(), "authority": authority,
                "justification": justification.strip(),
                "evidence_note": evidence_note, "adjudicated_at": now}
            updates["verification_json"] = json.dumps(verification, default=str)
        db.update("findings", finding_id, updates)
        # durable, append-only audit trail — rolled back together with the
        # status update if this insert fails (CR-047)
        db.insert("adjudications", {
            "finding_id": finding_id, "finding_uid": row["uid"],
            "job_id": row["job_id"] if "job_id" in row.keys() else None,
            "old_status": old_status, "new_status": new_status,
            "adjudicator": adjudicator.strip(),
            "authority": authority,
            "justification": justification.strip(),
            "evidence_note": evidence_note, "created_at": now})
    # events only after successful commit (CR-047)
    events.publish(row["job_id"] if "job_id" in row.keys() else None, "info",
                   f"adjudication: finding {row['uid']} {old_status} -> {new_status} "
                   f"by {adjudicator.strip()} ({authority})",
                   stage="adjudication", agent="user",
                   data={"finding_id": finding_id, "new_status": new_status,
                         "authority": authority})
    return dict(db.query_one("SELECT * FROM findings WHERE id = ?", (finding_id,)))


FINDING_STATUSES = [
    "suspected_defect", "verified_defect", "disputed_finding", "false_positive",
    "verified_repair", "unverified_repair", "accepted_risk", "inconclusive",
    "requires_human_review",
]

SEVERITIES = ["critical", "high", "medium", "low", "info"]
SEVERITY_RANK = {s: i for i, s in enumerate(SEVERITIES)}

AI_STATUSES = {"suspected_defect"}
VERIFIED_ALLOWED = {"verified_defect", "disputed_finding", "false_positive", "inconclusive"}


def make_uid(prefix: str) -> str:
    import uuid

    return f"{prefix}-{uuid.uuid4().hex[:12]}"


FINDING_DB_COLUMNS = (
    "uid", "title", "severity", "confidence", "status", "category", "file_path",
    "line_start", "line_end", "evidence", "explanation", "impact", "reproduction",
    "repair_recommendation", "regression_test", "origin_agent", "origin_type",
    "origin_tool", "dedup_key", "merged_count",
)


def finding_row(finding: Finding) -> dict:
    """DB-safe projection of a Finding (drops non-column fields like verification)."""
    data = finding.to_dict()
    return {k: v for k, v in data.items() if k in FINDING_DB_COLUMNS}


def dedup_key(finding: Finding) -> str:
    """Content-based dedup key: category + case-preserving canonical path +
    EXACT line + title shape.

    IR-056 (1.1.17): the 5-line bucket merged DISTINCT defects that merely
    sat in the same window. IR-057: lowercasing the path gave
    case-SENSITIVE source files (Linux) a shared identity. IR-059: the key
    now uses the canonical path (separators + ./ normalization) so the
    same file under two spellings deduplicates consistently."""
    from coderaven.audit.fingerprint import canonical_path
    path = canonical_path(finding.file_path or "")
    line_exact = int(finding.line_start or 0)
    title_sig = re.sub(r"[^a-z0-9]+", " ", (finding.title or "").lower())[:120]
    payload = f"{finding.category or ''}|{path}|{line_exact}|{title_sig}"
    return hashlib.blake2b(payload.encode(), digest_size=16).hexdigest()  # non-crypto fingerprint


def validate_finding_coordinates(finding: dict) -> str | None:
    """IR-058 (1.1.17): reject INVALID finding coordinates.

    Returns a problem note when the coordinates are unusable — fractional
    line numbers, reversed ranges, or non-positive starts. The engine
    marks such findings location_valid=0 instead of silently accepting
    them (downstream consumers must not ground evidence in coordinates
    that cannot exist)."""
    try:
        ls = finding.get("line_start")
        le = finding.get("line_end", ls)
        if isinstance(ls, bool) or isinstance(le, bool):
            return "boolean line coordinate"
        if ls is None:
            return "missing line_start"
        if isinstance(ls, float) and not ls.is_integer():
            return f"fractional line_start {ls!r}"
        if isinstance(le, float) and not le.is_integer():
            return f"fractional line_end {le!r}"
        ls_i, le_i = int(ls), int(ls if le is None else le)
        if ls_i < 1:
            return f"non-positive line_start {ls_i}"
        if le_i < ls_i:
            return f"reversed range {ls_i}..{le_i}"
        return None
    except (TypeError, ValueError, OverflowError) as exc:
        return f"non-numeric coordinates: {exc}"


def similar(a: str, b: str, threshold: float = 0.82) -> bool:
    ratio = SequenceMatcher(None, (a or "").lower(), (b or "").lower()).ratio()
    return ratio >= threshold


def merge_duplicate(existing: dict, incoming: Finding) -> bool:
    """True when the incoming finding is a duplicate worth merging into existing.

    CR-102: merging is layered and conservative —
    1. exact deterministic dedup-key equality, OR
    2. same file + OVERLAPPING source ranges (not merely nearby lines) +
       compatible defect family (same category, neither blank) + similar
       title.
    Distinct defects that merely sit close together or share a similar
    description are NOT merged: family mismatch or disjoint ranges veto the
    merge even when titles look alike."""
    if existing.get("dedup_key") and incoming.dedup_key:
        if existing["dedup_key"] == incoming.dedup_key:
            return True
    from coderaven.audit.fingerprint import canonical_path
    if canonical_path(existing.get("file_path") or "") != \
            canonical_path(incoming.file_path or ""):
        # IR-057/IR-059 (1.1.17): canonical (case-PRESERVING) comparison —
        # 1.1.16 compared raw spellings (./a.py vs a.py) and 1.1.15
        # lowercased (merging distinct files on case-insensitive match)
        return False
    existing_cat = (existing.get("category") or "").strip().lower()
    incoming_cat = (incoming.category or "").strip().lower()
    # family compatibility: same category, and not two uncategorized guesses
    if not existing_cat or not incoming_cat or existing_cat != incoming_cat:
        return False
    # source-range overlap, not proximity: [a1,a2] and [b1,b2] intersect
    a1, a2 = sorted((existing.get("line_start") or 0, existing.get("line_end")
                     or existing.get("line_start") or 0))
    b1, b2 = sorted((incoming.line_start or 0, incoming.line_end
                     or incoming.line_start or 0))
    if not a1 or not b1:
        return False
    if a2 < b1 or b2 < a1:
        return False
    return similar(existing.get("title", ""), incoming.title)


def validate_location(finding: dict, snapshot_files: set[str], snapshot_root=None) -> str | None:
    """Validate that file/line references exist in the snapshot.

    Returns an error string when invalid, None when the location checks out.
    """
    path = finding.get("file_path")
    if not path:
        return "missing file_path"
    path = path.replace("\\", "/")
    norm = path.removeprefix("./")
    if norm not in snapshot_files:
        # tolerate tool-style absolute paths by suffix match
        candidates = [p for p in snapshot_files if p.endswith(("/" + norm, norm))]
        if len(candidates) != 1:
            return f"file_path {path!r} not present in snapshot"
        norm = candidates[0]
        finding["file_path"] = norm
    line_start = finding.get("line_start")
    if line_start is not None:
        try:
            if problem := validate_finding_coordinates(finding):
                return problem
            line_start = int(line_start)
            line_end = int(finding.get("line_end") or line_start)
        except (TypeError, ValueError):
            return f"line_start {line_start!r} is not an integer"
        if line_start < 1:
            return f"line_start {line_start} is invalid"
        if snapshot_root is not None:
            try:
                from coderaven.core.security import contained_path

                full = contained_path(snapshot_root, norm)
                with full.open(encoding="utf-8", errors="replace") as stream:
                    line_count = sum(1 for _ in stream)
                if line_end > line_count:
                    return f"line {line_end} beyond end of file ({line_count} lines)"
            except (OSError, ValueError):
                return f"file {norm} unreadable in snapshot"
    return None


def excerpt(source: str, line_start: int | None, line_end: int | None,
            context: int = 3, max_chars: int = 1200) -> str:
    """Extract code evidence with line numbers."""
    if not line_start:
        return (source[:max_chars] if source else "")
    lines = physical_lines(source)
    start = max(0, int(line_start) - 1 - context)
    end = min(len(lines), (line_end or line_start) + context)
    chosen = lines[start:end]
    numbered = [f"{start + i + 1:>5}| {ln}" for i, ln in enumerate(chosen)]
    return "\n".join(numbered)[:max_chars]
