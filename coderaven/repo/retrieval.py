"""Lightweight local retrieval (1.1.0 Phase 6.2/6.3).

Local-first source retrieval combining:
- SQLite FTS5 full-text index (BM25 ranking) with an honest LIKE fallback
  when FTS5 is unavailable in the host SQLite build
- exact identifier search via the symbols index
- dependency-graph expansion (callers / importers of relevant files)
- source-path relevance (path/component matching against the query)
- Reciprocal Rank Fusion to combine channels without tuned weights

NO vector databases, embedding services or additional model servers are
required; optional local embeddings may be added later behind the same
interface without changing callers.

Budgeted context construction (6.3): ``build_focused_context`` ranks source
ranges for a task (exact affected functions first, then direct callers and
callees, guards, configuration, tests, types) under an explicit token
budget, and returns the EXACT delivered ranges — retrieval is never
represented as completed inspection.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from coderaven.ai.base import estimate_tokens

log = logging.getLogger("coderaven.repo.retrieval")

RETRIEVAL_VERSION = "retrieval-v1"
RRF_K = 60  # standard RRF constant


@dataclass
class RetrievedChunk:
    path: str
    start_line: int
    end_line: int
    content: str
    total_lines: int
    score: float
    channels: list[str] = field(default_factory=list)
    complete: bool = False

    def to_dict(self) -> dict:
        return {"path": self.path, "start_line": self.start_line,
                "end_line": self.end_line, "total_lines": self.total_lines,
                "score": round(self.score, 4), "channels": self.channels,
                "complete": self.complete}


def fts5_available(db) -> bool:
    try:
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS _fts5_probe USING fts5(x)")
        db.execute("DROP TABLE IF EXISTS _fts5_probe")
        return True
    except Exception:
        return False


class SourceRetriever:
    """Channel-combining local source retrieval for one snapshot."""

    def __init__(self, db, snapshot_id: int, snapshot_service=None):
        self.db = db
        self.snapshot_id = snapshot_id
        self.snap = snapshot_service
        self.fts = fts5_available(db)
        self._fts_table = f"source_fts_{snapshot_id}"
        if self.fts:
            self._ensure_fts_index()

    # ------------------------------------------------------------ FTS index
    def _ensure_fts_index(self) -> None:
        try:
            exists = self.db.query_one(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (self._fts_table,))
            if exists:
                return
            # external-content FTS over the snapshot's text files
            self.db.execute(
                f"CREATE VIRTUAL TABLE {self._fts_table} USING fts5(path UNINDEXED, body)"  # nosec: table name is f"source_fts_{snapshot_id}" (int only)
            )
            rows = self.db.query(
                "SELECT path, content_hash FROM files WHERE snapshot_id = ? "
                "AND excluded = 0 AND binary = 0", (self.snapshot_id,))
            for r in rows:
                body = self._body(r["path"], r["content_hash"])
                if body:
                    self.db.execute(
                        f"INSERT INTO {self._fts_table} (path, body) VALUES (?, ?)",  # nosec: internal table name
                        (r["path"], body))
        except Exception as exc:
            log.warning("FTS index unavailable, falling back to LIKE: %s", exc)
            self.fts = False

    def _body(self, path: str, content_hash: str) -> str | None:
        """Cached file body for the FTS index (bounded)."""
        if self.snap is None:
            return None
        try:
            content = self.snap.file_content(self.snapshot_id, path,
                                             max_bytes=200_000)
            return content[:200_000]
        except Exception:
            return None

    # ------------------------------------------------------------ channels
    def fts_channel(self, query: str, k: int = 30) -> list[dict]:
        """BM25-ranked text hits via FTS5; falls back to substring scans."""
        out = []
        if self.fts:
            try:
                terms = re.findall(r"[\w_]+", query)[:8]
                match = " OR ".join(f'"{t}"' for t in terms if len(t) > 1)
                if not match:
                    return out
                rows = self.db.query(
                    f"SELECT path, bm25({self._fts_table}) AS rank, "  # nosec: internal table name
                    "snippet(" + self._fts_table + ", 1, '', '', '…', 12) AS snip "
                    f"FROM {self._fts_table} WHERE body MATCH ? "
                    "ORDER BY rank LIMIT ?", (match, k))
                for r in rows:
                    out.append({"path": r["path"], "rank": r["rank"],
                                "snippet": r["snip"], "line": None})
                return out
            except Exception as exc:
                log.debug("fts channel failed: %s", exc)
        # LIKE fallback (honest, lower quality)
        terms = [t for t in re.findall(r"[\w_]+", query) if len(t) > 3][:4]
        if not terms:
            return out
        try:
            rows = self.db.query(
                "SELECT path FROM files WHERE snapshot_id = ? AND excluded = 0 "
                "AND binary = 0", (self.snapshot_id,))
            scored = []
            if self.snap is not None:
                for r in rows[:4000]:
                    try:
                        content = self.snap.file_content(self.snapshot_id,
                                                         r["path"],
                                                         max_bytes=200_000)
                    except Exception as _io_err:
                        log.debug("retrieval LIKE body read skipped: %s", _io_err)
                        continue
                    hits = sum(content.lower().count(t.lower()) for t in terms)
                    if hits:
                        scored.append({"path": r["path"], "rank": -float(hits),
                                       "snippet": "", "line": None})
            scored.sort(key=lambda d: d["rank"])
            return scored[:k]
        except Exception:
            return out

    def symbol_channel(self, query: str, k: int = 15) -> list[dict]:
        """Exact identifier search over the symbols index."""
        out = []
        terms = re.findall(r"[\w_]+", query)
        try:
            for t in terms:
                if len(t) < 3:
                    continue
                rows = self.db.query(
                    "SELECT file_path, name, kind, line_start FROM symbols "
                    "WHERE snapshot_id = ? AND name = ? LIMIT ?",
                    (self.snapshot_id, t, 5))
                for r in rows:
                    out.append({"path": r["file_path"],
                                "rank": 0.0,
                                "snippet": f"{r['kind']} {r['name']}",
                                "line": r["line_start"]})
        except Exception:
            pass
        return out[:k]

    def graph_channel(self, seed_paths: list[str], k: int = 20) -> list[dict]:
        """Dependency-graph neighbors of seed paths (callers first)."""
        out = []
        seen: set[str] = set()
        try:
            for p in seed_paths[:6]:
                rows = self.db.query(
                    "SELECT src_path, kind, certainty FROM repo_graph_edges "
                    "WHERE snapshot_id = ? AND dst_path = ? LIMIT 10",
                    (self.snapshot_id, p))
                for r in rows:
                    if r["src_path"] not in seen:
                        seen.add(r["src_path"])
                        out.append({"path": r["src_path"], "rank": 0.0,
                                    "snippet": f"{r['kind']} edge ({r['certainty']})",
                                    "line": None})
        except Exception:
            pass
        return out[:k]

    # ------------------------------------------------------------- fusion
    def search(self, query: str, *, seed_paths: list[str] | None = None,
               k: int = 12, include_graph: bool = True) -> list[RetrievedChunk]:
        """RRF-fused retrieval across text, symbol and graph channels."""
        channels: dict[str, list[dict]] = {
            "fts": self.fts_channel(query),
            "symbol": self.symbol_channel(query),
        }
        if seed_paths:
            if include_graph:
                channels["graph"] = self.graph_channel(seed_paths)
        fused: dict[str, float] = {}
        channel_hits: dict[str, list[str]] = {}
        for name, results in channels.items():
            for rank, r in enumerate(results):
                path = r["path"]
                contribution = 1.0 / (RRF_K + rank + 1)
                fused[path] = fused.get(path, 0.0) + contribution
                channel_hits.setdefault(path, []).append(name)
        ordered = sorted(fused.items(), key=lambda kv: -kv[1])[:k]
        chunks: list[RetrievedChunk] = []
        for path, score in ordered:
            chunk = self._whole_file_chunk(path, score, channel_hits[path])
            if chunk:
                chunks.append(chunk)
        return chunks

    def _whole_file_chunk(self, path: str, score: float,
                          channels: list[str]) -> RetrievedChunk | None:
        if self.snap is None:
            return None
        try:
            content = self.snap.file_content(self.snapshot_id, path,
                                             max_bytes=40_000)
        except Exception:
            return None
        total = content.count("\n") + (0 if content.endswith("\n") else 1)
        complete = len(content) < 40_000
        return RetrievedChunk(path=path, start_line=1, end_line=total,
                              content=content[:40_000], total_lines=total,
                              score=score, channels=channels,
                              complete=complete)

    # ------------------------------------------------- budgeted context (6.3)
    def build_focused_context(self, *, query: str,
                              affected: dict | None = None,
                              token_budget: int = 6000,
                              include_graph: bool = True) -> dict:
        """Relevance-ranked, budgeted context (Phase 6.3).

        Priority order: exact affected functions (from ``affected`` =
        {file_path, line_start, line_end, symbol}), direct callers and
        callees (dependency graph), retrieval hits, configuration/manifests,
        associated tests. Never silently truncates essential source: the
        returned manifest records every delivered range and whether each is
        complete.
        """
        sections: list[RetrievedChunk] = []
        delivered: list[dict] = []
        used = 0
        seed_paths = []
        if affected and affected.get("file_path"):
            seed_paths.append(affected["file_path"])
            chunk = self._affected_chunk(affected)
            if chunk:
                sections.append(chunk)
            if include_graph:
                # CR-117: the graph channel is INDEPENDENT of lexical
                # retrieval so ablation arms change only the declared
                # variable (graph-assisted vs lexical-only).
                for caller in self.graph_channel([affected["file_path"]], k=4):
                    c = self._whole_file_chunk(caller["path"], 1.0, ["graph"])
                    if c:
                        sections.append(c)
        for hit in self.search(query, seed_paths=seed_paths, k=6,
                               include_graph=include_graph):
            if all(hit.path != s.path for s in sections):
                sections.append(hit)
        for s in sections:
            tokens = estimate_tokens(s.content)
            if used + tokens > token_budget:
                # partial delivery, recorded honestly
                allowance = max(0, token_budget - used)
                if allowance < 200:
                    delivered.append({"path": s.path, "start_line": s.start_line,
                                      "end_line": 0, "complete": False,
                                      "note": "budget exhausted — not delivered"})
                    continue
                cut = s.content[:allowance * 4]
                cut_lines = cut.count("\n") + 1
                delivered.append({"path": s.path, "start_line": s.start_line,
                                  "end_line": s.start_line + cut_lines - 1,
                                  "complete": False,
                                  "note": "truncated by token budget"})
                used += estimate_tokens(cut)
                continue
            delivered.append({"path": s.path, "start_line": s.start_line,
                              "end_line": s.end_line, "complete": s.complete})
            used += tokens
        return {"budget_tokens": token_budget,
                "delivered_tokens": used,
                # sections carry content for prompt assembly; the per-section
                # dict is the delivery manifest (ranges + completeness)
                "sections": [s.to_dict() | {"content": s.content}
                             for s in sections],
                "delivered_ranges": delivered,
                "note": ("retrieval is NOT completed inspection: ranges are "
                         "delivered for review, coverage only counts what "
                         "the agent acknowledges examining")}

    def _affected_chunk(self, affected: dict) -> RetrievedChunk | None:
        path = (affected.get("file_path") or "").replace("\\", "/")
        if not path or self.snap is None:
            return None
        try:
            content = self.snap.file_content(self.snapshot_id, path)
        except Exception:
            return None
        lines = content.splitlines()
        ls = int(affected.get("line_start") or 1)
        le = int(affected.get("line_end") or ls)
        lo = max(1, ls - 15)
        hi = min(len(lines), le + 15)
        body = "\n".join(lines[lo - 1:hi])
        return RetrievedChunk(path=path, start_line=lo, end_line=hi,
                              content=body, total_lines=len(lines),
                              score=10.0, channels=["affected"],
                              complete=(lo == 1 and hi >= len(lines)))
