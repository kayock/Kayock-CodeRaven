"""Public-benchmark import adapters (1.1.0 Phase 2.2).

Currently provided:
- ``reviewbench``: adapter for GitHub's ReviewBench open benchmark for AI
  code review (https://github.com/review-bench/ReviewBench, MIT license).
  Verified available as of 2026-12; pin the upstream git commit you import
  from and record it — CodeRaven redistributes NO dataset content, the
  operator supplies the manifest files.

The adapter consumes the ReviewBench golden-finding JSON shape:
  {"instance_id": "...", "repo": "owner/repo", "pr_number": 123,
   "pr_commit": "<sha>", "title": "...", "diff": "...",
   "findings": [{"id": "f1", "file": "src/x.go", "start_line": 42,
                 "end_line": 45, "message": "...", "severity": "high",
                 "category": "correctness", "producer": "human"}]}

Conversion rules:
- each instance becomes one benchmark case; each golden finding becomes a
  ground-truth entry (file + line + semantic marker);
- ``producer: human`` findings form the ground truth; anything else is
  recorded separately as ``producer_meta`` and NEVER used for scoring —
  model-produced findings are not truth;
- instances whose repository content is available locally (the operator
  stages a checkout at ``repo_dir/<instance_id>``) are fully usable; instances
  without local content are imported as ``external`` cases and can only be
  scored when the operator supplies the checkout — this is disclosed, never
  guessed.

Where public ground truth is incomplete, unmatched findings require recorded
HUMAN adjudication (see adjudication_unmatched) — CodeRaven never
auto-classifies them as false.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ADAPTER_ID = "reviewbench"
ADAPTER_VERSION = "1.0.0"
REVIEWBENCH_LICENSE = "MIT"
REVIEWBENCH_URL = "https://github.com/review-bench/ReviewBench"

ALLOWED_SEVERITY = {"high", "medium", "low", "info", "critical"}
ALLOWED_PRODUCER = {"human", "model", "unknown"}


class BenchmarkImportError(ValueError):
    """The imported dataset does not match the adapter's explicit schema."""


def validate_reviewbench_manifest(data: object) -> list[dict]:
    """Explicit schema validation (fail-closed; no partial imports)."""
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise BenchmarkImportError("manifest must be a list of instances")
    problems: list[str] = []
    clean: list[dict] = []
    for i, inst in enumerate(data):
        where = f"instance[{i}]"
        if not isinstance(inst, dict):
            problems.append(f"{where}: not an object")
            continue
        for key in ("instance_id", "repo"):
            value = inst.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                problems.append(f"{where}: missing {key!r}")
            elif not isinstance(value, str):
                problems.append(f"{where}: {key!r} must be a string")
        findings = inst.get("findings")
        if findings is None:
            problems.append(f"{where}: missing 'findings' (empty list allowed)")
        elif not isinstance(findings, list):
            problems.append(f"{where}: 'findings' must be a list")
        else:
            for j, f in enumerate(findings):
                if not isinstance(f, dict):
                    problems.append(f"{where}.findings[{j}]: not an object")
                    continue
                location = f"{where}.findings[{j}]"
                file = f.get("file")
                if not isinstance(file, str) or not file.strip():
                    problems.append(f"{location}: 'file' must be a non-empty string")
                for field, allowed in (("severity", ALLOWED_SEVERITY),
                                       ("producer", ALLOWED_PRODUCER)):
                    value = f.get(field)
                    if value is not None and (not isinstance(value, str)
                                              or (value and value.lower() not in allowed)):
                        problems.append(f"{location}: invalid {field} {value!r}")
                for field in ("message", "category"):
                    value = f.get(field)
                    if value is not None and not isinstance(value, str):
                        problems.append(f"{location}: {field!r} must be a string")
                line = f.get("start_line")
                if line is not None and line != "":
                    try:
                        if isinstance(line, bool) or not isinstance(line, (int, str)):
                            raise ValueError
                        int(line)
                    except ValueError:
                        problems.append(f"{location}: 'start_line' must be an integer")
        clean.append(inst)
    if problems:
        raise BenchmarkImportError(
            "ReviewBench manifest rejected:\n" + "\n".join(problems[:20]))
    return clean


def _semantic_marker(message: str) -> str:
    """Derive the title_contains marker from the golden finding message:
    first four significant words, lowercased."""
    words = re.findall(r"[a-z0-9_]+", (message or "").lower())
    return " ".join(words[:4])


def convert_instance(inst: dict, *, repo_dir: Path | None = None) -> dict:
    """Convert one validated ReviewBench instance into a CodeRaven case spec.

    Returns a dict with keys: name, external (bool), ground_truth,
    producer_meta, source metadata. When ``repo_dir/<instance_id>`` exists the
    case points at that checkout for staging; otherwise the case is marked
    external and documents what the operator must supply."""
    instance_id = inst["instance_id"]
    findings = inst.get("findings") or []
    gt = []
    producer_meta = []
    for f in findings:
        entry = {
            "id": f.get("id") or f"rb-{len(gt) + 1}",
            "file": (f.get("file") or "").replace("\\", "/"),
            "line": int(f.get("start_line") or 0) or None,
            "title_contains": _semantic_marker(f.get("message") or ""),
            "category": (f.get("category") or "review_finding").lower(),
            "note": (f.get("message") or "")[:400],
        }
        if (f.get("producer") or "human").lower() == "human":
            gt.append(entry)
        else:
            producer_meta.append(entry)
    local = (repo_dir / instance_id) if repo_dir else None
    return {
        "name": f"reviewbench-{instance_id}",
        "adapter": ADAPTER_ID,
        "adapter_version": ADAPTER_VERSION,
        "external": not (local and local.is_dir()),
        "repo": inst.get("repo"),
        "pr_number": inst.get("pr_number"),
        "pr_commit": inst.get("pr_commit"),
        "upstream_pin_required": True,
        "ground_truth": gt,
        "producer_meta": producer_meta,
        "content_dir": (str(local) if local and local.is_dir() else None),
    }


def import_reviewbench(manifest_path: Path, *,
                       repo_dir: Path | None = None,
                       upstream_commit: str | None = None) -> dict:
    """Import a ReviewBench manifest. ``upstream_commit`` records the exact
    upstream revision the operator imported from — REQUIRED, because an
    unpinned import is not reproducible."""
    if not upstream_commit or not upstream_commit.strip():
        raise BenchmarkImportError(
            "a pinned upstream commit is required for a reproducible import "
            f"({REVIEWBENCH_URL}); pass the git SHA of the ReviewBench "
            "checkout the manifest came from")
    raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    instances = validate_reviewbench_manifest(raw)
    cases = [convert_instance(i, repo_dir=repo_dir) for i in instances]
    return {
        "adapter": ADAPTER_ID,
        "adapter_version": ADAPTER_VERSION,
        "license": REVIEWBENCH_LICENSE,
        "upstream_url": REVIEWBENCH_URL,
        "upstream_commit": upstream_commit.strip(),
        "instances": len(cases),
        "external_cases": sum(1 for c in cases if c["external"]),
        "ground_truth_findings": sum(len(c["ground_truth"]) for c in cases),
        "producer_meta_findings": sum(len(c["producer_meta"]) for c in cases),
        "cases": cases,
    }


def adjudication_unmatched_template() -> dict:
    """Template for recorded HUMAN adjudication of findings unmatched by the
    imported ground truth. Every unmatched finding must either be adjudicated
    by a human or reported as unresolvable — never auto-falsified."""
    return {
        "finding_ref": "<case>/<finding id>",
        "decision": "true_positive | false_positive | duplicate | unclear",
        "adjudicator": "<human identity>",
        "justification": "<why>",
        "reviewed_commit": "<sha>",
    }


def known_benchmarks() -> list[dict]:
    """Public benchmarks investigated in Phase 2.2 with verification status.
    Dataset contents are NOT bundled; only this documentation ships."""
    return [
        {"name": "ReviewBench", "status": "adapter-implemented",
         "license": "MIT", "url": REVIEWBENCH_URL,
         "adapter": ADAPTER_ID,
         "notes": "219 real PRs with human-reviewed golden findings; "
                  "import requires operator-supplied manifest + pinned commit"},
        {"name": "SWE-CARE (CodeFuse-CR-Bench)", "status": "verified-available",
         "license": "Apache-2.0",
         "url": "https://github.com/codefuse-ai/SWE-CARE",
         "notes": "601 Python review instances, JSONL; import adapter not "
                  "implemented in 1.1.0 — documented as future work"},
        {"name": "SWE-bench Verified", "status": "verified-available",
         "license": "MIT",
         "url": "https://github.com/SWE-bench/SWE-bench",
         "notes": "500 Python instances with executable tests; designed for "
                  "patch generation rather than review precision"},
        {"name": "HumanEvalPack (HumanEvalFix)", "status": "verified-available",
         "license": "MIT",
         "url": "https://github.com/bigcode-project/octopack",
         "notes": "small synthetic repair tasks in 6 languages"},
        {"name": "CR-Bench (Pereira et al.)", "status": "not-importable",
         "license": None, "url": "https://arxiv.org/abs/2603.11078",
         "notes": "no public dataset release found (checked paper + HF page); "
                  "cannot be imported without fabricating content"},
    ]
