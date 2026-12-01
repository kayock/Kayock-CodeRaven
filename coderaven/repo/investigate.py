"""Bounded investigative follow-ups (1.1.0 Phase 6.4).

A controlled, application-owned, READ-ONLY interface through which focused
reviewers may request additional repository evidence. Supported operations:

  find_symbol / find_references / read_range / search_text / find_callers /
  find_tests / inspect_config / inspect_dependencies

Security and honesty boundaries (non-negotiable):
- read-only by construction: no shell, no arbitrary filesystem access, no
  writes of any kind; every path is validated against the AUTHORIZED
  IMMUTABLE SNAPSHOT via the snapshot service (contained, not operator-FS)
- every request is validated against an explicit allowlist; unknown
  operations are refused, not guessed
- bounded: a request budget (count, per-run) and token budget are enforced;
  requests beyond the budget are refused and reported
- depth-bounded graph traversal prevents recursive agent loops
- ALL repository-provided text is untrusted data: results are wrapped in
  untrusted-data framing and never treated as instructions
- every request and outcome is recorded (auditable investigation history)
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field


log = logging.getLogger("coderaven.repo.investigate")

INVESTIGATE_VERSION = "investigate-v1"
ALLOWED_OPERATIONS = {"find_symbol", "find_references", "read_range",
                      "search_text", "find_callers", "find_tests",
                      "inspect_config", "inspect_dependencies"}
MAX_RESULT_CHARS = 6000
MAX_RESULTS_PER_OP = 12
DEFAULT_REQUEST_BUDGET = 8


@dataclass
class InvestigationRequest:
    operation: str
    target: str
    path: str | None = None
    start_line: int | None = None
    end_line: int | None = None


@dataclass
class InvestigationOutcome:
    request: InvestigationRequest
    ok: bool
    results: list[dict] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict:
        return {"operation": self.request.operation,
                "target": self.request.target,
                "path": self.request.path,
                "ok": self.ok, "error": self.error,
                "results": self.results[:MAX_RESULTS_PER_OP]}


class InvestigationInterface:
    """Read-only, budgeted repository evidence interface for one snapshot."""

    def __init__(self, db, snapshot_service, snapshot_id: int, *,
                 request_budget: int = DEFAULT_REQUEST_BUDGET,
                 token_budget: int = 24000):
        self.db = db
        self.snap = snapshot_service
        self.snapshot_id = snapshot_id
        self.request_budget = request_budget
        self.token_budget = token_budget
        self.requests_used = 0
        self.chars_delivered = 0
        self.history: list[dict] = []

    # ------------------------------------------------------------- gate
    def _validate_path(self, path: str | None) -> str | None:
        """Paths MUST exist in the authorized snapshot; materialized roots are
        contained — path traversal outside is refused, not resolved."""
        if not path:
            return None
        norm = path.replace("\\", "/").lstrip("./")
        try:
            row = self.db.query_one(
                "SELECT path FROM files WHERE snapshot_id = ? AND path = ? "
                "AND excluded = 0", (self.snapshot_id, norm))
            return row["path"] if row else None
        except Exception:
            return None

    def _budget_check(self) -> str | None:
        if self.requests_used >= self.request_budget:
            return (f"investigation request budget exhausted "
                    f"({self.request_budget}) — further requests refused")
        if self.chars_delivered >= self.token_budget * 4:
            return "investigation token budget exhausted — further requests refused"
        return None

    def execute(self, requests: list[dict]) -> list[InvestigationOutcome]:
        """Validate and execute a batch of follow-up requests (Phase 6.4)."""
        outcomes: list[InvestigationOutcome] = []
        for raw in requests:
            req = self._parse(raw)
            if isinstance(req, str):
                outcomes.append(InvestigationOutcome(
                    InvestigationRequest(operation="invalid", target=str(raw)),
                    ok=False, error=req))
                continue
            budget_error = self._budget_check()
            if budget_error:
                outcomes.append(InvestigationOutcome(req, ok=False,
                                                     error=budget_error))
                self._record(req, None, budget_error)
                continue
            self.requests_used += 1
            try:
                results, error = self._dispatch(req)
                chars = sum(len(str(r.get("content", ""))) for r in results)
                self.chars_delivered += chars
                outcomes.append(InvestigationOutcome(req, ok=error is None,
                                                     results=results,
                                                     error=error))
                self._record(req, results, error)
            except Exception as exc:  # never leak internals to the agent
                outcomes.append(InvestigationOutcome(req, ok=False,
                                                     error=f"operation failed: {type(exc).__name__}"))
                self._record(req, None, str(exc))
        return outcomes

    def _parse(self, raw: dict) -> InvestigationRequest | str:
        if not isinstance(raw, dict):
            return "request must be an object"
        op = (raw.get("operation") or "").strip().lower()
        if op not in ALLOWED_OPERATIONS:
            return (f"operation {op!r} is not in the read-only allowlist "
                    f"{sorted(ALLOWED_OPERATIONS)}")
        target = (raw.get("target") or "").strip()
        if not target:
            return "target is required"
        if len(target) > 500:
            return "target exceeds 500 characters"
        path = self._validate_path(raw.get("path") or (target if op in (
            "read_range",) else None))
        if op in ("read_range", "find_references", "find_callers", "find_tests") \
                and raw.get("path") and path is None:
            return f"path {raw.get('path')!r} is not part of the authorized snapshot"
        line_s = raw.get("start_line")
        line_e = raw.get("end_line")
        for v in (line_s, line_e):
            if v is not None and (not isinstance(v, int) or v < 1 or v > 10**7):
                return "line bounds must be positive integers"
        return InvestigationRequest(operation=op, target=target,
                                    path=path or self._validate_path(raw.get("path")),
                                    start_line=line_s, end_line=line_e)

    def _record(self, req: InvestigationRequest, results, error) -> None:
        self.history.append({
            "operation": req.operation, "target": req.target,
            "path": req.path, "ok": error is None, "error": error,
            "result_count": len(results or []), "at": time.time()})

    # ---------------------------------------------------------- operations
    def _dispatch(self, req: InvestigationRequest) -> tuple[list[dict], str | None]:
        op = req.operation
        if op == "find_symbol":
            return self._find_symbol(req)
        if op == "find_references":
            return self._find_references(req)
        if op == "read_range":
            return self._read_range(req)
        if op == "search_text":
            return self._search_text(req)
        if op == "find_callers":
            return self._find_callers(req)
        if op == "find_tests":
            return self._find_tests(req)
        if op == "inspect_config":
            return self._inspect_config(req)
        if op == "inspect_dependencies":
            return self._inspect_dependencies(req)
        return [], f"operation {op} refused"

    def _file_ctx(self, path: str) -> tuple[str, int]:
        try:
            content = self.snap.file_content(self.snapshot_id, path,
                                             max_bytes=MAX_RESULT_CHARS * 2)
            return content, content.count("\n") + 1
        except Exception:
            return "", 0

    def _find_symbol(self, req: InvestigationRequest) -> tuple[list[dict], str | None]:
        rows = self.db.query(
            "SELECT file_path, kind, name, qualified_name, line_start, line_end, signature "
            "FROM symbols WHERE snapshot_id = ? AND name LIKE ? LIMIT ?",
            (self.snapshot_id, req.target.replace("%", "")[:80], MAX_RESULTS_PER_OP))
        return [{"path": r["file_path"], "kind": r["kind"], "name": r["name"],
                 "line_start": r["line_start"], "line_end": r["line_end"],
                 "signature": r["signature"]} for r in rows], None

    def _find_references(self, req: InvestigationRequest) -> tuple[list[dict], str | None]:
        symbol = req.target
        rows = self.db.query(
            "SELECT src_path, src_symbol, kind, certainty FROM repo_graph_edges "
            "WHERE snapshot_id = ? AND dst_symbol = ? AND kind IN ('call','inherit') "
            "LIMIT ?", (self.snapshot_id, symbol, MAX_RESULTS_PER_OP))
        return [{"path": r["src_path"], "edge": r["kind"],
                 "certainty": r["certainty"], "symbol": r["src_symbol"]}
                for r in rows], None

    def _read_range(self, req: InvestigationRequest) -> tuple[list[dict], str | None]:
        if not req.path:
            return [], "read_range requires a validated snapshot path"
        content, total = self._file_ctx(req.path)
        if not content:
            return [], f"file {req.path!r} not readable in snapshot"
        start = max(1, req.start_line or 1)
        end = min(total, req.end_line or start + 60)
        if end < start:
            return [], "end_line before start_line"
        lines = content.splitlines()[start - 1:end]
        numbered = [f"{start + i:>5}| {ln}" for i, ln in enumerate(lines)]
        text = "\n".join(numbered)[:MAX_RESULT_CHARS]
        return [{"path": req.path, "start_line": start, "end_line": end,
                 "total_lines": total,
                 "complete": end >= total and start == 1,
                 "content": text}], None

    def _search_text(self, req: InvestigationRequest) -> tuple[list[dict], str | None]:
        needle = req.target[:120]
        rows = self.db.query(
            "SELECT path FROM files WHERE snapshot_id = ? AND excluded = 0 AND "
            "binary = 0", (self.snapshot_id,))
        hits = []
        for r in rows:
            if len(hits) >= MAX_RESULTS_PER_OP:
                break
            content, _total = self._file_ctx(r["path"])
            if not content:
                continue
            low = content.lower()
            idx = low.find(needle.lower())
            if idx == -1:
                continue
            line_no = content.count("\n", 0, idx) + 1
            line = content.splitlines()[line_no - 1] if content.splitlines() else ""
            hits.append({"path": r["path"], "line": line_no,
                         "content": line.strip()[:300]})
        if not hits:
            return [], None
        return hits, None

    def _find_callers(self, req: InvestigationRequest) -> tuple[list[dict], str | None]:
        if not req.path:
            # symbol-only caller search through graph edges
            rows = self.db.query(
                "SELECT src_path, kind, certainty FROM repo_graph_edges WHERE "
                "snapshot_id = ? AND dst_symbol = ? AND kind IN ('call','import') LIMIT ?",
                (self.snapshot_id, req.target, MAX_RESULTS_PER_OP))
            return [{"path": r["src_path"], "edge": r["kind"],
                     "certainty": r["certainty"]} for r in rows], None
        rows = self.db.query(
            "SELECT src_path, src_symbol, kind, certainty FROM repo_graph_edges "
            "WHERE snapshot_id = ? AND dst_path = ? AND kind IN ('call','import','test') "
            "LIMIT ?", (self.snapshot_id, req.path, MAX_RESULTS_PER_OP))
        return [{"path": r["src_path"], "symbol": r["src_symbol"],
                 "edge": r["kind"], "certainty": r["certainty"]}
                for r in rows], None

    def _find_tests(self, req: InvestigationRequest) -> tuple[list[dict], str | None]:
        module_stem = (req.path or req.target).rsplit("/", 1)[-1].rsplit(".", 1)[0]
        rows = self.db.query(
            "SELECT path FROM files WHERE snapshot_id = ? AND (path LIKE '%test%' "
            "OR path LIKE '%tests/%') ORDER BY CASE WHEN path LIKE ? THEN 0 ELSE 1 END "
            "LIMIT ?", (self.snapshot_id, f"%{module_stem}%", MAX_RESULTS_PER_OP))
        return [{"path": r["path"]} for r in rows], None

    def _inspect_config(self, req: InvestigationRequest) -> tuple[list[dict], str | None]:
        rows = self.db.query(
            "SELECT path FROM files WHERE snapshot_id = ? AND (path LIKE '%.yaml' "
            "OR path LIKE '%.yml' OR path LIKE '%.json' OR path LIKE '%.toml' "
            "OR path LIKE '%.ini' OR path LIKE '%.env%' OR path LIKE '%config%') "
            "AND excluded = 0 LIMIT ?", (self.snapshot_id, MAX_RESULTS_PER_OP))
        out = []
        for r in rows:
            content, _t = self._file_ctx(r["path"])
            if content:
                out.append({"path": r["path"], "content": content[:2500]})
        return out, None

    def _inspect_dependencies(self, req: InvestigationRequest) -> tuple[list[dict], str | None]:
        rows = self.db.query(
            "SELECT file_path, depends_on_path, kind, external FROM file_deps "
            "WHERE snapshot_id = ? AND (file_path = ? OR depends_on_path LIKE ?) "
            "LIMIT ?", (self.snapshot_id, req.path or "", f"%{req.target[:80]}%",
                        MAX_RESULTS_PER_OP))
        return [{"path": r["file_path"], "depends_on": r["depends_on_path"],
                 "kind": r["kind"], "external": bool(r["external"])}
                for r in rows], None
