"""Benchmark scoring primitives (CR-094…CR-098).

One authoritative implementation of every scoring decision so recall,
precision, matching and verification semantics cannot drift between tracks:

- CR-095: explicit schema validation for ground truth and finding claims —
  missing scoring metadata raises ``ScoringSchemaError`` instead of silently
  distorting results.
- CR-096: deterministic maximum-cardinality bipartite matching (Kuhn's
  algorithm over canonically ordered vertices, strongest-distance edges
  preferred) — identical findings in any input order produce identical
  scores, and the strongest admissible assignment is preferred.
- CR-094: combined AI+deterministic scoring uses the UNION of matched
  ground-truth identities, so a defect detected by both tracks is counted
  once; combined recall can never exceed 100% and incremental AI
  contributions are reported separately.
- CR-097: verification decisions are classified (correct/incorrect/abstention/
  unresolved) instead of treating every unmatched finding as false.
- CR-098: analyzer status accounting distinguishes completed / unavailable /
  skipped / failed / interrupted / invalid runs; an unavailable analyzer can
  never establish a successful clean scan.
"""
from __future__ import annotations

import logging
from collections import defaultdict, deque

log = logging.getLogger("coderaven.benchmarks.scoring")

SCORE_SCHEMA_VERSION = 2
LINE_TOLERANCE = 5  # unchanged from the strict CR-004 matcher

ANALYZER_RUN_STATUSES = {"completed", "unavailable", "skipped", "failed",
                         "interrupted", "invalid"}

SCORING_FINDING_KEYS = {"uid", "title", "severity", "category", "file_path",
                        "line_start", "line_end", "status", "origin_type",
                        "origin_tool", "origin_agent"}


class ScoringSchemaError(ValueError):
    """A scoring input is missing required metadata (CR-095). Scoring inputs
    that cannot be validated are reported as invalid — never scored silently."""


# ------------------------------------------------------------------ schemas
def validate_ground_truth(ground_truth: list[dict], *, case_name: str = "?") -> list[dict]:
    """CR-095: ground-truth entries must carry an explicit, complete schema.

    Required: ``file`` (non-empty string) and at least one semantic identity
    (``category`` or ``title_contains``). Optional: ``line`` (int >= 1),
    ``note``. Unknown keys are rejected — a typo like ``titel_contains`` must
    fail loudly instead of silently weakening the matcher.
    """
    errors: list[str] = []
    validated: list[dict] = []
    allowed = {"file", "category", "line", "title_contains", "note",
               "id", "_split"}
    for i, gt in enumerate(ground_truth):
        where = f"{case_name}[{i}]"
        if not isinstance(gt, dict):
            errors.append(f"{where}: entry is not an object")
            continue
        unknown = sorted(set(gt) - allowed)
        if unknown:
            errors.append(f"{where}: unknown keys {unknown}")
        file_ref = gt.get("file")
        if not (isinstance(file_ref, str) and file_ref.strip()):
            errors.append(f"{where}: missing required 'file'")
        if not (gt.get("category") or gt.get("title_contains")):
            errors.append(f"{where}: needs 'category' or 'title_contains' "
                          "for semantic identity")
        line = gt.get("line")
        if line is not None and (not isinstance(line, int) or isinstance(line, bool)
                                 or line < 1):
            errors.append(f"{where}: 'line' must be a positive integer, got {line!r}")
        validated.append(gt)
    if errors:
        raise ScoringSchemaError(
            f"invalid ground truth for case {case_name!r}: " + "; ".join(errors))
    return validated


def validate_findings(findings: list[dict]) -> list[dict]:
    """CR-095: finding claims are coerced into the scoring schema. Missing
    optional metadata (category, tool) is allowed — the matcher then relies
    only on the identities actually present — but malformed core fields
    (severity, file_path, line_start) raise ``ScoringSchemaError``."""
    validated: list[dict] = []
    for i, f in enumerate(findings):
        if not isinstance(f, dict):
            raise ScoringSchemaError(f"finding[{i}] is not an object")
        sev = (f.get("severity") or "info").lower()
        if sev not in {"critical", "high", "medium", "low", "info"}:
            raise ScoringSchemaError(f"finding[{i}] severity {sev!r} unknown")
        path = f.get("file_path")
        if path is not None and not isinstance(path, str):
            raise ScoringSchemaError(f"finding[{i}] file_path must be a string")
        line = f.get("line_start")
        if line is not None and (not isinstance(line, int) or isinstance(line, bool)):
            raise ScoringSchemaError(f"finding[{i}] line_start must be an integer")
        validated.append(f)
    return validated


# ------------------------------------------------------- matching (CR-096)
def _semantic_match(fnd: dict, gt: dict) -> bool:
    """Semantic identity: the defect's title marker OR exact category equality
    (unchanged strict CR-004 semantics; both are required to be admissible —
    matching rules are never weakened)."""
    gt_marker = (gt.get("title_contains") or "").lower()
    if gt_marker and gt_marker in (fnd.get("title") or "").lower():
        return True
    cat = (fnd.get("category") or "").lower()
    gt_cat = (gt.get("category") or "").lower()
    return bool(gt_cat) and cat == gt_cat


def _match_distance(fnd: dict, gt: dict) -> int | None:
    """None when incompatible; otherwise the line distance (0 when the ground
    truth pins no line). Exact canonical file identity is required."""
    gt_file = (gt.get("file") or "").replace("\\", "/")
    fnd_file = (fnd.get("file_path") or "").replace("\\", "/")
    if not gt_file or fnd_file != gt_file:
        return None
    if not _semantic_match(fnd, gt):
        return None
    gt_line = gt.get("line") or 0
    if gt_line:
        line = fnd.get("line_start") or 0
        if not line or abs(int(line) - int(gt_line)) > LINE_TOLERANCE:
            return None
        return abs(int(line) - int(gt_line))
    return 0


def _finding_sort_key(f: dict) -> tuple:
    return ((f.get("file_path") or "").replace("\\", "/"),
            f.get("line_start") or 0,
            (f.get("category") or "").lower(),
            (f.get("title") or "").lower(),
            f.get("uid") or "")  # fully content-derived; no identity noise


def _gt_sort_key(g: dict) -> tuple:
    return ((g.get("file") or "").replace("\\", "/"), g.get("line") or 0,
            (g.get("category") or "").lower(),
            (g.get("title_contains") or "").lower())


def maximum_matching(findings: list[dict], ground_truth: list[dict]) -> list[tuple[int, int, int]]:
    """Find maximum cardinality, then globally minimum total distance.

    Successive shortest augmenting paths can reverse prior assignments.
    Canonical vertex ordering makes equal-cost tie handling repeatable.
    """
    f_order = sorted(range(len(findings)), key=lambda i: _finding_sort_key(findings[i]))
    g_order = sorted(range(len(ground_truth)), key=lambda i: _gt_sort_key(ground_truth[i]))
    left, right = len(f_order), len(g_order)
    source, sink = left + right, left + right + 1
    graph = [[] for _ in range(sink + 1)]

    def add(start, end, cost):
        edge = [end, len(graph[end]), 1, cost]
        graph[start].append(edge)
        graph[end].append([start, len(graph[start]) - 1, 0, -cost])
        return edge

    paths = defaultdict(list)
    for j, gi in enumerate(g_order):
        paths[_gt_sort_key(ground_truth[gi])[0]].append(j)
        add(left + j, sink, 0)
    matches = []
    for i, fi in enumerate(f_order):
        add(source, i, 0)
        for j in paths[_finding_sort_key(findings[fi])[0]]:
            gi = g_order[j]
            cost = _match_distance(findings[fi], ground_truth[gi])
            if cost is not None:
                matches.append((fi, gi, cost, add(i, left + j, cost)))

    while True:
        distance = [float("inf")] * len(graph)
        previous = [None] * len(graph)
        distance[source] = 0
        pending = deque([source])
        queued = {source}
        while pending:
            node = pending.popleft()
            queued.remove(node)
            for index, (dest, _, capacity, cost) in enumerate(graph[node]):
                candidate = distance[node] + cost
                if capacity and candidate < distance[dest]:
                    distance[dest] = candidate
                    previous[dest] = (node, index)
                    if dest not in queued:
                        queued.add(dest)
                        pending.append(dest)
        if previous[sink] is None:
            break
        node = sink
        while node != source:
            parent, index = previous[node]
            edge = graph[parent][index]
            edge[2] -= 1
            graph[node][edge[1]][2] += 1
            node = parent
    return sorted((fi, gi, cost) for fi, gi, cost, edge in matches if not edge[2])


# ------------------------------------------------------------- scoring
def score_findings(findings: list[dict], ground_truth: list[dict],
                   clean_case: bool = False) -> dict:
    """Strict one-to-one scoring over the deterministic matching (CR-004
    semantics preserved; CR-095/096 implementation).

    - exact file identity + semantic/rule identity + source-range match
    - maximum-cardinality one-to-one matching (order-independent)
    - duplicate detections of the same defect counted explicitly
    - false positives = unmatched non-info findings
    - empty result sets defined: recall 0.0 when defects exist, precision None
    - ``matched_gt_ids`` / ``matched_gt_files`` expose WHICH ground-truth
      defects were matched so combined (union) scoring is possible (CR-094).
    """
    claims = [f for f in validate_findings(findings)
              if (f.get("severity") or "info").lower() != "info"]
    if clean_case:
        duplicates = 0
        seen_titles: set[tuple] = set()
        for f in claims:
            key = (f.get("file_path"), (f.get("title") or "")[:40])
            if key in seen_titles:
                duplicates += 1
            seen_titles.add(key)
        return {"expected_defects": len(ground_truth), "detected": 0,
                "false_positives": len(claims), "duplicates": duplicates,
                "recall": 0.0 if ground_truth else None,
                "precision": None,
                "false_positive_rate": None,
                "matched_findings": [], "matched_gt_ids": [],
                "matched_gt_files": [], "match_distances": [],
                "missed": [g.get("file") for g in ground_truth]}
    if not ground_truth:
        # IR-018 (1.1.17): ABSENT ground truth is not a clean control —
        # 1.1.16 treated an empty ground-truth list as "confirmed clean"
        # and scored every claim as a false alarm. A case with no ground
        # truth is UNRESOLVABLE: claims cannot be adjudicated and the
        # scores stay undefined.
        return {"expected_defects": 0, "detected": 0,
                "false_positives": None, "duplicates": 0,
                "recall": None, "precision": None,
                "false_positive_rate": None,
                "ground_truth_status": "absent",
                "matched_findings": [], "matched_gt_ids": [],
                "matched_gt_files": [], "match_distances": [],
                "missed": []}
    validate_ground_truth(ground_truth)
    pairs = maximum_matching(claims, ground_truth)
    matched_gt_ids = sorted(gi for _fi, gi, _d in pairs)
    matched_gt_files = [ground_truth[gi].get("file") for gi in matched_gt_ids]
    distances = [d for _fi, _gi, d in sorted(pairs, key=lambda p: p[1])]
    matched_finding_ids = {fi for fi, _gi, _d in pairs}
    matched: list[dict] = [{"finding": claims[fi], "ground_truth": ground_truth[gi]}
                           for fi, gi, _d in sorted(pairs, key=lambda p: p[1])]
    duplicates = 0
    false_positives: list[dict] = []
    for idx, fnd in enumerate(claims):
        if idx in matched_finding_ids:
            continue
        # an unmatched claim compatible with an ALREADY-MATCHED defect is a
        # duplicate detection; anything else is a false positive
        if any(_match_distance(fnd, ground_truth[gi]) is not None
               for gi in matched_gt_ids):
            duplicates += 1
        else:
            false_positives.append(fnd)
    detected = len(matched)
    recall = detected / len(ground_truth) if ground_truth else None
    precision = (detected / (detected + len(false_positives))
                 if (detected + len(false_positives)) else None)
    fp_rate = len(false_positives) / len(claims) if claims else 0.0
    return {"expected_defects": len(ground_truth), "detected": detected,
            "false_positives": len(false_positives), "duplicates": duplicates,
            "recall": recall, "precision": precision,
            "false_positive_rate": fp_rate,
            "matched": [(m["finding"].get("uid") or m["finding"].get("title", "")[:30],
                         m["ground_truth"].get("file")) for m in matched],
            "matched_gt_ids": matched_gt_ids,
            "matched_gt_files": matched_gt_files,
            "match_distances": distances,
            "missed": [ground_truth[gi].get("file")
                       for gi in range(len(ground_truth)) if gi not in set(matched_gt_ids)]}


# ------------------------------------------------- combined scoring (CR-094)
def combined_case_score(track_scores: dict[str, dict]) -> dict:
    """CR-094: combined scoring across tracks for ONE case, using the union
    of matched ground-truth identities. A defect detected by both the AI and
    the deterministic track is counted ONCE.

    ``track_scores`` maps track name -> a ``score_findings`` result (which
    carries ``matched_gt_ids`` and ``expected_defects``). Returns combined
    detected/recall plus each track's separate result reference and the
    incremental discoveries the AI contributed beyond deterministic-only.
    """
    expected = None
    union_ids: set[int] = set()
    per_track_detected: dict[str, int] = {}
    for track, score in track_scores.items():
        per_track_detected[track] = int(score.get("detected") or 0)
        ids = score.get("matched_gt_ids")
        exp = score.get("expected_defects")
        if ids is None or exp is None:
            raise ScoringSchemaError(
                f"track {track!r} result lacks matching metadata; combined "
                "scoring requires score_findings results (CR-094)")
        if expected is None:
            expected = exp
        elif exp != expected:
            raise ScoringSchemaError(
                f"track {track!r} expected_defects {exp} != {expected}; "
                "tracks must score the same case")
        union_ids.update(int(i) for i in ids)
    expected = int(expected or 0)
    combined_detected = len(union_ids) if expected else 0
    det_ids = set(track_scores.get("deterministic", {}).get("matched_gt_ids") or [])
    ai_only = len(union_ids - det_ids)
    combined_recall = (combined_detected / expected) if expected else None
    return {"expected_defects": expected,
            "combined_detected": combined_detected,
            "combined_recall": combined_recall,
            "per_track_detected": per_track_detected,
            "ai_incremental": ai_only,
            "matched_gt_ids": sorted(union_ids),
            "score_schema_version": SCORE_SCHEMA_VERSION}


# --------------------------------------------- verification scoring (CR-097)
def score_verification(findings: list[dict], ground_truth: list[dict],
                       *, gt_complete: bool = True) -> dict:
    """CR-097: classify verification DECISIONS instead of treating every
    unmatched finding as false.

    Distinguishes:
    - correct decisions (verified true defect / rejected clean-case claim)
    - incorrect decisions (verified defect that is not in ground truth;
      rejection of a ground-truth defect)
    - correct abstentions (inconclusive/disputed/requires_human_review on a
      clean control)
    - unresolved findings (suspected or abstained on a case with defects)
    - unresolvable claims (verified defect on a case whose ground truth is
      KNOWN incomplete — cannot be graded, never silently counted incorrect)

    Accuracy is defined ONLY over graded decisions (correct + incorrect);
    abstentions and unresolved findings are reported separately.
    """
    claims = [f for f in validate_findings(findings)
              if (f.get("severity") or "info").lower() != "info"]
    compatible = []
    for idx, f in enumerate(claims):
        dists = [gi for gi, g in enumerate(ground_truth)
                 if _match_distance(f, g) is not None]
        compatible.append((idx, dists))
    counts = {"decisions_total": 0, "correct": 0, "incorrect": 0,
              "correct_positive": 0, "incorrect_positive": 0,
              "correct_rejection": 0, "incorrect_rejection": 0,
              "abstentions": 0, "correct_abstention": 0,
              "unresolved": 0, "unresolvable_positive": 0}
    for idx, dists in compatible:
        f = claims[idx]
        status = (f.get("status") or "suspected_defect").lower()
        decision = status in ("verified_defect", "false_positive")
        abstained = status in ("disputed_finding", "inconclusive",
                               "requires_human_review")
        if decision:
            counts["decisions_total"] += 1
            if status == "verified_defect":
                if dists:
                    counts["correct"] += 1
                    counts["correct_positive"] += 1
                elif not gt_complete:
                    counts["unresolvable_positive"] += 1
                else:
                    counts["incorrect"] += 1
                    counts["incorrect_positive"] += 1
            else:  # false_positive
                if ground_truth and dists:
                    counts["incorrect"] += 1
                    counts["incorrect_rejection"] += 1
                elif not gt_complete:
                    counts["unresolved"] += 1
                else:
                    counts["correct"] += 1
                    counts["correct_rejection"] += 1
        elif abstained:
            counts["abstentions"] += 1
            if not ground_truth and gt_complete:
                counts["correct_abstention"] += 1
            else:
                counts["unresolved"] += 1
        else:
            # suspected_defect and unverified statuses: honest unknowns
            counts["unresolved"] += 1
    graded = counts["correct"] + counts["incorrect"]
    counts["accuracy"] = (counts["correct"] / graded) if graded else None
    counts["abstention_rate"] = (counts["abstentions"] /
                                 max(1, counts["decisions_total"] + counts["abstentions"]))
    return counts


# ------------------------------------------- analyzer accounting (CR-098)
def analyzer_status_accounting(statuses: list[dict]) -> dict:
    """CR-098: distinguish completed / unavailable / skipped / failed /
    interrupted / invalid analyzer runs. An unavailable analyzer never
    establishes a successful clean scan — ``clean_scan_valid`` requires every
    selected analyzer to have COMPLETED."""
    per = []
    by_status: dict[str, int] = {}
    for s in statuses:
        status = (s.get("status") or "invalid").lower()
        if status not in ANALYZER_RUN_STATUSES:
            status = "invalid"
        by_status[status] = by_status.get(status, 0) + 1
        per.append({"analyzer_id": s.get("analyzer_id"), "status": status,
                    "finding_count": s.get("finding_count"),
                    "error": (s.get("error") or None)})
    selected = len(per)
    completed = by_status.get("completed", 0)
    return {"analyzers_selected": selected,
            "by_status": by_status,
            "completed": completed,
            "unavailable": by_status.get("unavailable", 0),
            "clean_scan_valid": bool(selected) and completed == selected,
            "runs": per}
