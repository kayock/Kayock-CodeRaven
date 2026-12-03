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

from coderaven.repo.languages import physical_line_count, physical_lines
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
    total_lines: int | None  # None = truncated: true extent unknown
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
        if isinstance(snapshot_id, bool) or not isinstance(snapshot_id, int) or snapshot_id < 0:
            raise ValueError("snapshot id must be a non-negative integer")
        self._fts_table = f"source_fts_{snapshot_id}"
        if self.fts:
            self._ensure_fts_index()

    def _ensure_fts_index(self) -> None:
        """Build or repopulate an empty index atomically from registered text."""
        try:
            with self.db.transaction():
                self.db.execute(
                    f"CREATE VIRTUAL TABLE IF NOT EXISTS {self._fts_table} USING fts5(path UNINDEXED, body)"
                )
                if self._fts_row_count():
                    return
                rows = self.db.query(
                    "SELECT path, content_hash FROM files WHERE snapshot_id = ? "
                    "AND excluded = 0 AND binary = 0", (self.snapshot_id,))
                for row in rows:
                    if body := self._body(row["path"], row["content_hash"]):
                        self.db.execute(f"INSERT INTO {self._fts_table} (path, body) VALUES (?, ?)",  # nosec B608 - table name is source_fts_<int>; path and body are bound
                                        (row["path"], body))
        except Exception as exc:
            log.warning("FTS index unavailable, falling back to LIKE: %s", exc)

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
    def _fts_row_count(self) -> int:
        try:
            row = self.db.query_one(
                f"SELECT COUNT(*) AS n FROM {self._fts_table}")  # nosec: internal table name
            return int(row["n"]) if row else 0
        except Exception:
            return 0

    def fts_channel(self, query: str, k: int = 30) -> list[dict]:
        """BM25-ranked text hits via FTS5; falls back to substring scans."""
        out = []
        if self.fts and self._fts_row_count() == 0:
            self._ensure_fts_index()
        if self.fts and self._fts_row_count():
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
                # IR-053 (1.1.17): only INCOMING edges (callers) were
                # consulted — outgoing dependencies (callees) were omitted
                # from cross-file retrieval.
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
                rows = self.db.query(
                    "SELECT dst_path, kind, certainty FROM repo_graph_edges "
                    "WHERE snapshot_id = ? AND src_path = ? LIMIT 10",
                    (self.snapshot_id, p))
                for r in rows:
                    if r["dst_path"] not in seen:
                        seen.add(r["dst_path"])
                        out.append({"path": r["dst_path"], "rank": 0.0,
                                    "snippet": f"outgoing {r['kind']} edge ({r['certainty']})",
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
        # IR-048 (1.1.17): a channel returning the SAME path several times
        # (the symbol channel emits one row per matching symbol) contributed
        # RRF weight at every duplicate rank, inflating that path's fused
        # score. Each path contributes AT MOST ONCE per channel — its best
        # (first) rank — and carries the symbol line for window centering.
        fused: dict[str, float] = {}
        channel_hits: dict[str, list[str]] = {}
        symbol_lines: dict[str, int] = {}
        for name, results in channels.items():
            seen_in_channel: set[str] = set()
            rank = 0
            for r in results:
                path = r["path"]
                if path in seen_in_channel:
                    continue  # IR-048: duplicates do not distort the fusion
                seen_in_channel.add(path)
                contribution = 1.0 / (RRF_K + rank + 1)
                rank += 1
                fused[path] = fused.get(path, 0.0) + contribution
                channel_hits.setdefault(path, []).append(name)
                if r.get("line"):
                    symbol_lines.setdefault(path, int(r["line"]))
        ordered = sorted(fused.items(), key=lambda kv: -kv[1])[:k]
        chunks: list[RetrievedChunk] = []
        for path, score in ordered:
            chunk = self._whole_file_chunk(path, score, channel_hits[path])
            if chunk is None:
                continue
            # IR-054 (1.1.17): when the hit came from a SYMBOL line and the
            # file is too large to survive the per-section cap, a whole-file
            # chunk delivered the file TOP and the requested function was
            # never shown. Deliver a window centered on the symbol instead.
            line = symbol_lines.get(path)
            if line and not chunk.complete:
                centered = self._symbol_window(path, line, score,
                                               channel_hits[path])
                if centered:
                    chunks.append(centered)
                    continue
            chunks.append(chunk)
        return chunks

    def _symbol_window(self, path: str, line: int, score: float,
                       channels: list[str]) -> RetrievedChunk | None:
        """Window of +/-60 lines around a requested symbol (IR-054)."""
        if self.snap is None:
            return None
        lo = max(1, int(line) - 60)
        hi = int(line) + 60
        selected = []
        total = 0
        try:
            for total, text in enumerate(self.snap.iter_file_lines(self.snapshot_id, path), 1):
                if lo <= total <= hi:
                    selected.append(text.rstrip("\n"))
        except (OSError, ValueError):
            return None
        if line > total or not selected:
            return None
        return RetrievedChunk(path=path, start_line=lo, end_line=min(hi, total),
                              content="\n".join(selected), total_lines=total,
                              score=score, channels=channels, complete=(lo == 1 and hi >= total))

    def _whole_file_chunk(self, path: str, score: float,
                          channels: list[str]) -> RetrievedChunk | None:
        if self.snap is None:
            return None
        try:
            content = self.snap.file_content(self.snapshot_id, path,
                                             max_bytes=40_000)
            # CR-163: the read limit is BYTES while 1.1.11 compared the
            # decoded CHARACTER count against it — a multibyte file of
            # 50,012 bytes decodes to 25,012 characters, passed the char
            # check and was labelled complete although 25,007 characters
            # (half the source) were missing. Completeness is now judged
            # against the ACTUAL byte size of the pinned file.
            actual_bytes = self.snap.file_size(self.snapshot_id, path)
        except Exception:
            return None
        delivered_lines = physical_line_count(content)
        complete = actual_bytes <= 40_000
        body = content
        if not complete and body.endswith("\ufffd"):
            # byte-level cut decoded mid-character: drop the replacement
            # artifact so the excerpt boundary is honest source text
            body = body[:-1]
        # 1.1.12 audit: a truncated chunk claimed the file ENDS at the
        # delivered line (total_lines = delivered extent) — consumers doing
        # completeness math were told a 2,000-line file has 800 lines. The
        # delivered extent is honest; the file's true extent is UNKNOWN
        # without reading it, and we do not pretend otherwise.
        total_reported = delivered_lines if complete else None
        return RetrievedChunk(path=path, start_line=1,
                              end_line=delivered_lines,
                              content=body, total_lines=total_reported,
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
        delivered_sections: list[dict] = []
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
        # CA-Q3 + CR-164 (1.1.13 qualification): a section is delivered
        # in full ONLY when it fits BOTH the aggregate token budget AND the
        # per-section emission cap. The 1.1.12 code enforced neither bound
        # per section (reproduced: a 600-line section emitted complete with
        # no [PARTIAL] marker). The delivered range is recorded exactly —
        # header, manifest and content always agree (CR-174).
        per_section_char_cap = 4000
        for s in sections:
            tokens = estimate_tokens(s.content)
            remaining = max(0, token_budget - used)
            allowance = min(remaining, per_section_char_cap // 4)
            if tokens > allowance:
                if allowance < 200:
                    # IR-049 (1.1.17): nothing delivered must not be
                    # recorded as a reversed range (start=1, end=0) — an
                    # EMPTY range ends one line BEFORE it starts.
                    delivered.append({"path": s.path, "start_line": s.start_line,
                                      "end_line": max(0, s.start_line - 1),
                                      "complete": False,
                                      "note": "budget exhausted — not delivered"})
                    continue
                cut = s.content[:allowance * 4]
                # IR-051 (1.1.17): a byte cut ends mid-line; recording the
                # partial line as delivered overstated the manifest. The
                # excerpt is trimmed to the last COMPLETE newline so the
                # manifest end_line and the delivered content agree.
                nl = max(cut.rfind("\n"), cut.rfind("\r"))
                if nl != -1 and nl + 1 < len(cut):
                    cut = cut[:nl + 1]
                partial_last_line = not cut.endswith(("\r", "\n"))
                cut_lines = physical_line_count(cut)
                _cut_end = s.start_line + cut_lines - 1
                capped_only = remaining >= 200 and \
                    estimate_tokens(s.content) <= remaining
                delivered.append({"path": s.path, "start_line": s.start_line,
                                  "end_line": _cut_end,
                                  "complete": False,
                                  "partial_last_line": partial_last_line,
                                  "note": ("per-section emission cap"
                                           if capped_only else
                                           "truncated by token budget")})
                used += estimate_tokens(cut)
                # CR-164: the section list carries EXACTLY the delivered
                # excerpt. CR-174: the section METADATA carries the
                # DELIVERED range too — header, manifest and content all
                # state the delivered range; total_lines keeps the file's
                # true extent for provenance.
                delivered_sections.append(
                    s.to_dict() | {"content": cut, "complete": False,
                                   "end_line": _cut_end,
                                   "delivered_chars": len(cut),
                                   "partial_last_line": partial_last_line})
                continue
            delivered.append({"path": s.path, "start_line": s.start_line,
                              "end_line": s.end_line, "complete": s.complete})
            used += tokens
            delivered_sections.append(
                s.to_dict() | {"content": s.content})
        return {"budget_tokens": token_budget,
                "delivered_tokens": used,
                # CR-174: `delivered_tokens` is the SOURCE-CONTENT
                # allocation only. The rendered request section additionally
                # carries section headers and the delivery manifest
                # (framing) — that overhead is planned at request level via
                # the framing reserve inside fixed_overhead, never counted
                # as source content and never silently added to this budget.
                "source_content_accounting": {
                    "budget": token_budget,
                    "delivered": used,
                    "framing_overhead_policy": (
                        "section headers and the delivery manifest are "
                        "framing, reserved separately from this budget — "
                        "the rendered section may exceed `delivered` by "
                        "the framing reserve only")},
                # sections carry content for prompt assembly; the per-section
                # dict is the delivery manifest (ranges + completeness) and
                # every section here IS the budgeted delivery
                "sections": delivered_sections,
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
        lines = physical_lines(content)
        ls = int(affected.get("line_start") or 1)
        le = int(affected.get("line_end") or ls)
        lo = max(1, ls - 15)
        hi = min(len(lines), le + 15)
        body = "\n".join(lines[lo - 1:hi])
        return RetrievedChunk(path=path, start_line=lo, end_line=hi,
                              content=body, total_lines=len(lines),
                              score=10.0, channels=["affected"],
                              complete=(lo == 1 and hi >= len(lines)))
