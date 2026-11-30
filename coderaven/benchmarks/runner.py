"""Benchmark runner (product spec §18).

Two separated tracks:
  deterministic — analyzers only; measures analyzer recall/precision against
                  ground truth. Runs without any AI provider.
  ai_inference  — full audit jobs with a configured model; measures detection
                  recall, false-positive rate on clean controls, verification
                  accuracy, runtime and token consumption.

Held-out cases are audited like the others but their ground truth is NEVER
placed into agent prompts; scoring happens after the audit completes.
Results are persisted to the benchmarks table and are reproducible.
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
from pathlib import Path

from coderaven.benchmarks.corpus import generate_corpus, load_ground_truth

log = logging.getLogger("coderaven.benchmarks")

DETERMINISTIC_ANALYZERS = ["ruff", "bandit", "debug-statements", "task-markers"]
BENCHMARK_CONSENT: set[str] = set()  # benchmarks never consent to repo-code or external transmission


def _match(finding: dict, gt: dict) -> bool:
    """DEPRECATED in favor of score_findings' strict matcher (CR-004). Kept
    only as a compatibility shim for external callers; do not use for scoring."""
    return _strict_match(finding, gt)


def _strict_match(finding: dict, gt: dict) -> bool:
    """CR-004: a finding matches a seeded defect only when ALL hold:
    - exact canonical file identity (no suffix matching),
    - semantic identity (category equality OR the defect's title marker),
    - the finding's line falls within the defect's source range ± tolerance,
      and the finding actually has a line when ground truth specifies one.
    """
    gt_file = (gt.get("file") or "").replace("\\", "/")
    fnd_file = (finding.get("file_path") or "").replace("\\", "/")
    if fnd_file != gt_file:                       # exact identity only
        return False
    category = (finding.get("category") or "").lower()
    gt_marker = (gt.get("title_contains") or "").lower()
    semantic_ok = gt_marker and gt_marker in (finding.get("title") or "").lower()
    if not semantic_ok and gt.get("category"):
        semantic_ok = category == gt["category"].lower()
    if not semantic_ok:
        return False
    gt_line = gt.get("line") or 0
    if gt_line:
        line = finding.get("line_start") or 0
        if not line or abs(int(line) - int(gt_line)) > 5:
            return False
    return True


def score_findings(findings: list[dict], ground_truth: list[dict],
                   clean_case: bool = False) -> dict:
    """CR-004: strict one-to-one scoring.

    - exact file identity + semantic/rule identity + source-range match
    - one-to-one greedy matching (a finding consumes its defect)
    - duplicate detections of the same defect counted explicitly
    - false positives = unmatched non-info findings
    - empty result sets defined: recall 0.0 when defects exist, precision None
    """
    claims = [f for f in findings if (f.get("severity") or "info").lower() != "info"]
    if clean_case or not ground_truth:
        duplicates = 0
        seen_titles: set[str] = set()
        for f in claims:
            key = (f.get("file_path"), (f.get("title") or "")[:40])
            if key in seen_titles:
                duplicates += 1
            seen_titles.add(key)
        fp_rate = None
        return {"expected_defects": len(ground_truth), "detected": 0,
                "false_positives": len(claims), "duplicates": duplicates,
                "recall": 0.0 if ground_truth else None,
                "precision": None,
                "false_positive_rate": None,
                "matched_findings": [], "missed": [g.get("file") for g in ground_truth]}
    remaining = list(ground_truth)
    matched: list[dict] = []
    unmatched: list[dict] = []
    for fnd in claims:
        hit = None
        for i, gt in enumerate(remaining):
            if _strict_match(fnd, gt):
                hit = i
                break
        if hit is None:
            unmatched.append(fnd)
            continue
        g = remaining.pop(hit)
        matched.append({"finding": fnd, "ground_truth": g})
    # CR-004: unmatched claims that still hit an already-matched defect are
    # DUPLICATE detections; only the rest are false positives.
    duplicates = 0
    false_positives: list[dict] = []
    for fnd in unmatched:
        if any(_strict_match(fnd, m["ground_truth"]) for m in matched):
            duplicates += 1
        else:
            false_positives.append(fnd)
    detected = len(matched)
    recall = detected / len(ground_truth) if ground_truth else None
    precision = detected / (detected + len(false_positives)) if (detected + len(false_positives)) else None
    fp_rate = len(false_positives) / len(claims) if claims else 0.0
    return {"expected_defects": len(ground_truth), "detected": detected,
            "false_positives": len(false_positives), "duplicates": duplicates,
            "recall": recall, "precision": precision,
            "false_positive_rate": fp_rate,
            "matched": [(m["finding"].get("uid") or m["finding"].get("title", "")[:30],
                         m["ground_truth"].get("file")) for m in matched],
            "missed": [g.get("file") for g in remaining]}


async def run_benchmark(ctx, kind: str, *, provider: str | None = None,
                        model: str | None = None, regenerate: bool = False,
                        holdout: bool = True) -> dict:
    corpus = generate_corpus(force=regenerate)
    truth = load_ground_truth(corpus)
    started = time.time()
    if kind == "deterministic":
        results = await asyncio.to_thread(_run_deterministic, ctx, corpus, truth)
    elif kind == "ai_inference":
        if not ((ctx.manager.providers and ctx.manager.has_usable_model()) or model):
            return {"error": "ai_inference benchmark requires a configured provider with a "
                             "default_model; run the deterministic benchmark instead",
                    "kind": kind}
        results = await _run_ai(ctx, corpus, truth, provider, model)
    else:
        raise ValueError(f"unknown benchmark kind: {kind!r}")
    record = {
        "kind": kind, "started_at": started, "finished_at": time.time(),
        "duration_sec": round(time.time() - started, 1),
        "corpus_cases": sorted(truth.keys()),
        "held_out_excluded_from_prompts": bool(holdout),
        "results": results,
    }
    ctx.db.insert("benchmarks", {
        "name": f"{kind}-{time.strftime('%Y%m%d-%H%M%S')}", "kind": kind,
        "started_at": started, "finished_at": record["finished_at"],
        "results_json": json.dumps(record, default=str),
    })
    return record


def stage_corpus_without_answers(corpus: Path, work_root: Path) -> Path:
    """CR-019: copy corpus for audit staging EXCLUDING every ground-truth
    artifact (manifest.json). Held-out answers must be physically
    inaccessible to agents — isolation is enforced by construction, not by a
    configuration flag."""
    staging = work_root / "staging"
    staging.mkdir(parents=True, exist_ok=True)
    for case_dir in corpus.iterdir():
        if not case_dir.is_dir():
            continue
        dest = staging / case_dir.name
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(case_dir, dest,
                        ignore=shutil.ignore_patterns("manifest.json"))
    # defense in depth: no staged file may contain the word 'ground_truth'
    for f in staging.rglob("*"):
        if f.is_file():
            try:
                head = f.read_bytes()[:4096]
                if b"ground_truth" in head:
                    raise RuntimeError(
                        f"ground-truth leak in staged corpus: {f}")
            except OSError:
                continue
    return staging


def _run_deterministic(ctx, corpus: Path, truth: dict) -> dict:
    from coderaven.analyzers.registry import run_selected

    work_root = Path(ctx.config.work_dir) / "benchmarks"
    work_root.mkdir(parents=True, exist_ok=True)
    staging_dir = stage_corpus_without_answers(corpus, work_root)
    per_case = {}
    totals = {"detected": 0, "expected": 0, "false_positives": 0, "duplicates": 0}
    for case_name, gts in truth.items():
        work_copy = work_root / f"det-{case_name}"
        if work_copy.exists():
            shutil.rmtree(work_copy)
        shutil.copytree(staging_dir / case_name, work_copy)
        files = []
        from coderaven.repo.languages import detect_language

        for p in work_copy.rglob("*"):
            if p.is_file():
                lang, _grammar = detect_language(p)
                files.append({"path": p.relative_to(work_copy).as_posix(),
                              "language": lang, "excluded": False, "binary": False})
        out = run_selected(DETERMINISTIC_ANALYZERS, work_copy, files, 300,
                           consent=BENCHMARK_CONSENT)
        findings = []
        for analyzer_id, fnds, result in out:
            if result.status == "completed":
                for f in fnds:
                    d = f.to_dict()
                    d["analyzer"] = analyzer_id
                    findings.append(d)
        score = score_findings(findings, gts, clean_case=not gts)
        per_case[case_name] = {"score": score, "findings": findings[:50],
                               "status": "completed"}
        totals["detected"] += score["detected"]
        totals["expected"] += score["expected_defects"]
        totals["false_positives"] += score["false_positives"]
        totals["duplicates"] += score.get("duplicates", 0)
    totals["recall"] = totals["detected"] / totals["expected"] if totals["expected"] else None
    return {"per_case": per_case, "aggregate": totals,
            "holdout_isolation": "ground-truth manifests excluded from staging",
            "note": "deterministic track: no AI involved; scores reflect the selected "
                    f"analyzers only ({', '.join(DETERMINISTIC_ANALYZERS)})"}


async def _run_ai(ctx, corpus: Path, truth: dict, provider: str | None,
                  model: str | None) -> dict:
    from coderaven.repo import ingest

    work_root = Path(ctx.config.work_dir) / "benchmarks"
    work_root.mkdir(parents=True, exist_ok=True)
    # CR-019: agents audit a staging copy WITHOUT ground-truth manifests
    staging_dir = stage_corpus_without_answers(corpus, work_root)
    intended = sorted(truth.keys())
    per_case: dict = {}
    counts = {"intended": len(intended), "completed": 0, "failed": 0,
              "timed_out": 0, "skipped": 0}
    totals = {"intended": counts["intended"], "completed": 0, "failed": 0,
              "timed_out": 0, "skipped": 0, "detected": 0, "expected": 0,
              "false_positives": 0, "duplicates": 0, "tokens": 0,
              "ai_detected": 0, "analyzer_detected": 0,
              "verification_correct": 0, "verification_incorrect": 0,
              "verifications": 0}
    for case_name, gts in sorted(truth.items()):
        import time as _t
        import uuid as _uuid


        # CR-020: run-scoped, collision-safe identifiers. User repositories,
        # audit histories, findings, snapshots and reports are never deleted.
        run_id = _uuid.uuid4().hex[:8]
        name = f"b-{run_id}-{case_name}"
        try:
            local = ingest.ingest_local(str(staging_dir / case_name),
                                        Path(ctx.config.repos_dir), name)
        except Exception as exc:
            per_case[case_name] = {"error": f"ingest failed: {exc}", "status": "failed"}
            counts["failed"] += 1
            continue
        rid = ctx.db.insert("repositories", {
            "name": name, "source_type": "local", "local_path": str(local),
            "created_at": _t.time(), "updated_at": _t.time()})
        snap_id = ctx.snapshots.create(rid, label=f"bench-{case_name}")
        job_id = ctx.db.insert("jobs", {
            "repo_id": rid, "snapshot_id": snap_id, "mode": "full_repository",
            "status": "queued",
            "config_json": json.dumps({"provider": provider, "model": model,
                                       "analyzers": DETERMINISTIC_ANALYZERS,
                                       "max_files": 200}),
            "checkpoint_json": "{}", "created_at": _t.time()})
        ctx.job_manager.enqueue(job_id)
        timed_out = False
        for _ in range(600):
            await asyncio.sleep(1.0)
            row = ctx.db.query_one("SELECT status FROM jobs WHERE id = ?", (job_id,))
            if row["status"] in ("completed", "failed", "cancelled"):
                break
        else:
            timed_out = True
        if timed_out or row["status"] != "completed":
            status = "timed_out" if timed_out else f"failed ({row['status']})"
            per_case[case_name] = {"error": f"audit job {status}", "status":
                                   "timed_out" if timed_out else "failed"}
            if timed_out:
                counts["timed_out"] += 1
            else:
                counts["failed"] += 1
            continue
        counts["completed"] += 1
        findings = [dict(r) for r in ctx.db.query(
            "SELECT uid, title, severity, file_path, line_start, status, origin_type "
            "FROM findings WHERE job_id = ?", (job_id,))]
        # CR-019: AI-generated and deterministic findings scored SEPARATELY
        ai_findings = [f for f in findings if f.get("origin_type") == "ai"]
        det_findings = [f for f in findings if f.get("origin_type") != "ai"]
        ai_score = score_findings(ai_findings, gts, clean_case=not gts)
        det_score = score_findings(det_findings, gts, clean_case=not gts)
        usage = ctx.db.query_one(
            "SELECT COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS tokens "
            "FROM agent_runs WHERE job_id = ?", (job_id,))
        tokens = usage["tokens"] if usage else 0
        # CR-019: verification correctness measured against ground truth —
        # verified_defect on a true defect is CORRECT; a false_positive verdict
        # on a true defect is INCORRECT; a false_positive on a clean case is a
        # CORRECT rejection; verified_defect on a clean case is INCORRECT.
        ver_correct = ver_incorrect = ver_total = 0
        for f in findings:
            if f.get("status") in ("verified_defect", "false_positive"):
                ver_total += 1
                if not gts:
                    ok = f["status"] == "false_positive"
                else:
                    ok = (f["status"] == "verified_defect"
                          and any(_strict_match(f, g) for g in gts))
                if ok:
                    ver_correct += 1
                else:
                    ver_incorrect += 1
        per_case[case_name] = {"status": "completed", "tokens": tokens,
                               "ai": ai_score, "analyzer": det_score,
                               "verification": {"total": ver_total, "correct": ver_correct,
                                                "incorrect": ver_incorrect}}
        totals["tokens"] += tokens
        totals["ai_detected"] += ai_score["detected"]
        totals["analyzer_detected"] += det_score["detected"]
        totals["detected"] += ai_score["detected"] + det_score["detected"]
        totals["expected"] += ai_score["expected_defects"]
        totals["false_positives"] += (ai_score["false_positives"]
                                      + det_score["false_positives"])
        totals["duplicates"] += ai_score.get("duplicates", 0) + det_score.get("duplicates", 0)
        totals["verification_correct"] += ver_correct
        totals["verification_incorrect"] += ver_incorrect
        totals["verifications"] += ver_total
    totals.update(counts)
    totals["expected"] = totals.get("expected", 0)
    totals["recall"] = totals["detected"] / totals["expected"] if totals["expected"] else None
    ai_expected = totals["expected"]
    totals["ai_recall"] = totals["ai_detected"] / ai_expected if ai_expected else None
    tot_claims = totals["detected"] + totals["false_positives"]
    totals["precision"] = totals["detected"] / tot_claims if tot_claims else None
    totals["false_positive_rate"] = (totals["false_positives"] / tot_claims) if tot_claims else 0.0
    totals["duplicate_finding_rate"] = (totals["duplicates"] / tot_claims) if tot_claims else 0.0
    totals["verification_accuracy"] = (totals["verification_correct"] / totals["verifications"]
                                       if totals["verifications"] else None)
    totals["verification_conclusion_rate"] = (totals["verifications"] /
                                              max(1, totals["expected"] + totals["false_positives"]))
    totals["completeness"] = (totals["completed"] / totals["intended"]
                              if totals["intended"] else None)
    return {"per_case": per_case, "aggregate": totals,
            "holdout_isolation": ("ground-truth manifests excluded from staging "
                                  "(CR-019); isolation enforced by construction"),
            "note": ("ai_inference track: ground truth used only for post-hoc "
                     "scoring; benchmark completeness "
                     f"{totals['completeness']} — an incomplete run is NOT reported "
                     "as a successful complete run")}
