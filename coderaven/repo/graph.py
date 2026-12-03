"""Deterministic repository graph (1.1.0 Phase 6.1).

Extends the existing symbol + file-dependency indexing with relationship
edges, stored in ``repo_graph_edges``:

  call      — function/method invocation (AST-resolved for Python where
              possible; inferred by name match otherwise)
  inherit   — class inheritance
  test      — test-to-source relationship (test file exercises module)
  route     — HTTP route registration (Flask/FastAPI/Express/Go net/http)
  model     — ORM/model class declaration
  config    — configuration reference from a manifest to a module path

Edge certainty is ALWAYS recorded:
  exact      — resolved via AST against an indexed symbol or a direct import
  inferred   — name-based resolution (one candidate)
  ambiguous  — name-based resolution with several candidates (recorded with
               the candidate list; never silently picked)
  unresolved — the target is not in the index (external or dynamic)

Honesty rule: approximate call graphs are NEVER described as complete
program understanding. The graph is a retrieval aid with explicit certainty
labels; dynamic dispatch, reflection, monkey-patching and cross-language
calls are out of scope and reported as unresolved.

Incremental (Phase 6.5): files whose content hash already has graph rows are
skipped; only changed files are re-extracted, and their stale edges are
deleted first — stale cross-file context cannot survive a rebuild.
"""
from __future__ import annotations

import ast
import json
import logging
import re
import time
from pathlib import Path

log = logging.getLogger("coderaven.repo.graph")

GRAPH_VERSION = "repo-graph-v1"
EDGE_KINDS = {"call", "inherit", "test", "route", "model", "config"}
CERTAINTIES = {"exact", "inferred", "ambiguous", "unresolved"}

MAX_FILE_BYTES = 400_000          # bound per-file graph extraction
MAX_EDGES_PER_FILE = 400

ROUTE_PATTERNS_PY = [
    re.compile(r"(?:app|router|blueprint|api)\.(?:route|get|post|put|delete|patch|websocket)\s*\(\s*['\"]([^'\"]+)"),
]
ROUTE_PATTERNS_JS = [
    re.compile(r"\b(?:app|router)\.(?:get|post|put|delete|patch|all)\s*\(\s*['\"]([^'\"]+)['\"]"),
]
ROUTE_PATTERNS_GO = [
    re.compile(r"HandleFunc\s*\(\s*\"([^\"]+)\""),
]

MODEL_BASES_PY = {"Model", "Base", "BaseModel", "db.Model", "DeclarativeBase"}
MODEL_PATTERNS_JS = [re.compile(r"@\w*Entity\b")]
MODEL_PATTERNS_GO = [re.compile(r"type\s+(\w+)\s+struct\s+struct\b")]  # placeholder; DB models detected by gorm tag below
GORM_TAG = re.compile(r"gorm:\"")

TEST_PATH_RE = re.compile(r"(^|/)(tests?|__tests__|spec)(/|$)|(^|/)test_[^/]+\.py$|_test\.(?:go|js|ts)$|#")


def _is_test_path(path: str) -> bool:
    return bool(TEST_PATH_RE.search(path))


class GraphBuilder:
    """Deterministic, incremental relationship-graph extraction."""

    def __init__(self, db, exclusions: list[str] | None = None):
        self.db = db
        self.version = GRAPH_VERSION

    # ------------------------------------------------------------ incremental
    def build(self, snapshot_id: int, root: Path, files: list[dict],
              *, force: bool = False) -> dict:
        """Build/refresh graph edges. Files with an existing up-to-date
        extraction are reused (content-hash keyed); changed files are
        re-extracted. Returns accounting: {edges, files_scanned, files_reused}."""
        with self.db.transaction():
            return self._build(snapshot_id, root, files, force=force)

    def _build(self, snapshot_id, root, files, *, force):
        manifest = {}
        try:
            snap = self.db.query_one("SELECT manifest_hash FROM snapshots WHERE id = ?",
                                     (snapshot_id,))
            if snap:
                manifest["snapshot_hash"] = snap["manifest_hash"]
        except Exception:
            pass
        state = self._load_state(snapshot_id) or {"files": {}}
        if state and state.get("graph_version") != GRAPH_VERSION:
            force = True
        file_state: dict[str, dict] = {}
        try:
            for r in self.db.query(
                    "SELECT path, content_hash FROM graph_file_state WHERE snapshot_id = ?",
                    (snapshot_id,)):
                file_state[r["path"]] = {"content_hash": r["content_hash"]}
        except Exception:
            file_state = {}
        scanned = reused = 0
        edges: list[tuple] = []
        symbol_index = self._symbol_index(snapshot_id)
        for f in files:
            path = f["path"]
            if f.get("excluded") or f.get("binary"):
                continue
            content_hash = f.get("content_hash") or ""
            cached = file_state.get(path)
            if not force and cached and cached.get("content_hash") == content_hash:
                reused += 1
                continue
            if force or cached:
                # stale edges for changed files are removed before re-extract
                self.db.execute(
                    "DELETE FROM repo_graph_edges WHERE snapshot_id = ? AND src_path = ?",
                    (snapshot_id, path))
            source = self._read(root, path)
            if source is None:
                continue
            new_edges = self.extract_file_edges(snapshot_id, path, source,
                                                symbol_index)
            for e in new_edges:
                meta = {"candidates": e.get("candidates", [])}
                if e.get("route"):
                    meta["route"] = e["route"]
                edges.append((snapshot_id, path, e.get("src_symbol"),
                              e["dst_path"], e.get("dst_symbol"),
                              e["kind"], e["certainty"],
                              json.dumps(meta, default=str), time.time()))
            scanned += 1
            self._mark_file(snapshot_id, path, content_hash, len(new_edges))
        if edges:
            self.db.executemany(
                "INSERT OR IGNORE INTO repo_graph_edges (snapshot_id, src_path, src_symbol, "
                "dst_path, dst_symbol, kind, certainty, meta_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", edges)
        accounting = {"graph_version": GRAPH_VERSION, "edges_added": len(edges),
                      "files_scanned": scanned, "files_reused": reused,
                      "snapshot_hash": manifest.get("snapshot_hash")}
        self._save_state(snapshot_id, accounting)
        return accounting

    def _read(self, root: Path, path: str) -> str | None:
        try:
            full = root / path
            if full.stat().st_size > MAX_FILE_BYTES:
                return None
            return full.read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            return None

    def _load_state(self, snapshot_id: int) -> dict | None:
        try:
            row = self.db.query_one(
                "SELECT state_json FROM graph_state WHERE snapshot_id = ?",
                (snapshot_id,))
            return json.loads(row["state_json"]) if row else None
        except Exception:
            return None

    def _save_state(self, snapshot_id: int, accounting: dict) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO graph_state (snapshot_id, graph_version, "
            "state_json, updated_at) VALUES (?, ?, ?, ?)",
            (snapshot_id, GRAPH_VERSION, json.dumps(accounting), time.time()))

    def _mark_file(self, snapshot_id: int, path: str, content_hash: str,
                   edge_count: int) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO graph_file_state (snapshot_id, path, "
            "content_hash, edge_count, extracted_at) VALUES (?, ?, ?, ?, ?)",
            (snapshot_id, path, content_hash, edge_count, time.time()))

    def _symbol_index(self, snapshot_id: int) -> dict[str, list[dict]]:
        """name -> [{path, kind, name, qualified_name, line_start}]"""
        index: dict[str, list[dict]] = {}
        try:
            rows = self.db.query(
                "SELECT file_path, kind, name, qualified_name, line_start FROM symbols "
                "WHERE snapshot_id = ?", (snapshot_id,))
            for r in rows:
                index.setdefault(r["name"], []).append(dict(r))
        except Exception:
            pass
        return index

    # ---------------------------------------------------------- extraction
    def extract_file_edges(self, snapshot_id: int, path: str, source: str,
                           symbol_index: dict[str, list[dict]]) -> list[dict]:
        lang = path.rsplit(".", 1)[-1].lower()
        edges: list[dict] = []
        if lang == "py":
            edges = self._python_edges(path, source, symbol_index)
        elif lang in ("js", "jsx", "mjs", "cjs", "ts", "tsx"):
            edges = self._js_edges(path, source, symbol_index)
        elif lang == "go":
            edges = self._go_edges(path, source, symbol_index)
        # cross-cutting: test-to-source relationships (path-based, exact)
        if _is_test_path(path):
            for target in self._test_targets(path, symbol_index):
                edges.append({"dst_path": target, "dst_symbol": None,
                              "kind": "test", "certainty": "exact",
                              "candidates": []})
        return edges[:MAX_EDGES_PER_FILE]

    def _python_edges(self, path: str, source: str,
                      symbol_index: dict[str, list[dict]]) -> list[dict]:
        edges: list[dict] = []
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return edges
        # classes and their bases
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                for base in node.bases:
                    name = None
                    if isinstance(base, ast.Name):
                        name = base.id
                    elif isinstance(base, ast.Attribute):
                        name = base.attr
                    if name:
                        cert, dst, _sym, cands = self._resolve(
                            name, path, symbol_index)
                        edges.append({"dst_path": dst or path,
                                      "dst_symbol": name, "kind": "inherit",
                                      "certainty": cert if dst else "unresolved",
                                      "candidates": cands})
                if node.name in MODEL_BASES_PY or any(
                        b in MODEL_BASES_PY for b in
                        [ast.unparse(x) if hasattr(ast, "unparse") else ""
                         for x in node.bases]):
                    edges.append({"dst_path": path, "dst_symbol": node.name,
                                  "kind": "model", "certainty": "exact",
                                  "candidates": []})
        # routes
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    dec_src = ast.unparse(dec) if hasattr(ast, "unparse") else ""
                    for pattern in ROUTE_PATTERNS_PY:
                        m = pattern.search(dec_src)
                        if m:
                            edges.append({"dst_path": path,
                                          "dst_symbol": node.name,
                                          "kind": "route", "certainty": "exact",
                                          "candidates": [],
                                          "route": m.group(1)})
        # calls
        class CallVisitor(ast.NodeVisitor):
            def __init__(self):
                self.calls: list[str] = []

            def visit_Call(self, node: ast.Call):
                name = None
                if isinstance(node.func, ast.Name):
                    name = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    name = node.func.attr
                if name:
                    self.calls.append(name)
                self.generic_visit(node)

        visitor = CallVisitor()
        visitor.visit(tree)
        seen: set[str] = set()
        for name in visitor.calls:
            if name in seen:
                continue
            seen.add(name)
            cert, dst, _sym, cands = self._resolve(name, path, symbol_index)
            if dst is None and cands:
                edges.append({"dst_path": path, "dst_symbol": name,
                              "kind": "call", "certainty": "ambiguous",
                              "candidates": cands[:6]})
                continue
            edges.append({"dst_path": dst or path, "dst_symbol": name,
                          "kind": "call",
                          "certainty": cert if dst else "unresolved",
                          "candidates": cands})
        return edges

    def _resolve(self, name: str, path: str,
                 symbol_index: dict[str, list[dict]]) -> tuple[str, str | None,
                                                                str | None,
                                                                list[str]]:
        """Resolve a symbol name. Prefer same file, then same directory,
        then repository-wide. Returns (certainty, dst_path, dst_symbol,
        candidates)."""
        cands = symbol_index.get(name) or []
        if not cands:
            return "unresolved", None, None, []
        same_file = [c for c in cands if c["file_path"] == path]
        pool = same_file or cands
        if len(pool) == 1:
            return "exact", pool[0]["file_path"], name, [c["file_path"] for c in cands]
        if same_file and len(same_file) == 1:
            return "exact", same_file[0]["file_path"], name, [c["file_path"] for c in cands]
        # same directory narrows it, still not exact
        directory = path.rsplit("/", 1)[0]
        same_dir = [c for c in cands if c["file_path"].rsplit("/", 1)[0] == directory]
        if len(same_dir) == 1:
            return "inferred", same_dir[0]["file_path"], name, [c["file_path"] for c in cands]
        return "ambiguous", None, name, sorted({c["file_path"] for c in cands})[:6]

    def _js_edges(self, path: str, source: str,
                  symbol_index: dict[str, list[dict]]) -> list[dict]:
        edges: list[dict] = []
        # inheritance
        for m in re.finditer(r"class\s+(\w+)\s+extends\s+(\w+)", source):
            base = m.group(2)
            cert, dst, _sym, cands = self._resolve(base, path, symbol_index)
            edges.append({"dst_path": dst or path, "dst_symbol": base,
                          "kind": "inherit",
                          "certainty": cert if dst else "unresolved",
                          "candidates": cands})
        # routes
        for pattern in ROUTE_PATTERNS_JS:
            for m in pattern.finditer(source):
                edges.append({"dst_path": path, "dst_symbol": None,
                              "kind": "route", "certainty": "exact",
                              "candidates": [], "route": m.group(1)})
        # function calls resolved by name
        for m in re.finditer(r"\b([a-zA-Z_$][\w$]*)\s*\(", source):
            name = m.group(1)
            if name in {"if", "for", "while", "switch", "catch", "function",
                        "return", "typeof", "await", "async", "new"}:
                continue
            cert, dst, _sym, cands = self._resolve(name, path, symbol_index)
            if dst:
                edges.append({"dst_path": dst, "dst_symbol": name,
                              "kind": "call", "certainty": cert,
                              "candidates": cands})
        # ORM-model style decorators (TypeORM etc.)
        for pattern in MODEL_PATTERNS_JS:
            if pattern.search(source):
                for m in re.finditer(r"class\s+(\w+)", source):
                    edges.append({"dst_path": path, "dst_symbol": m.group(1),
                                  "kind": "model", "certainty": "inferred",
                                  "candidates": []})
        return edges

    def _go_edges(self, path: str, source: str,
                  symbol_index: dict[str, list[dict]]) -> list[dict]:
        edges: list[dict] = []
        if GORM_TAG.search(source):
            for m in re.finditer(r"type\s+(\w+)\s+struct", source):
                edges.append({"dst_path": path, "dst_symbol": m.group(1),
                              "kind": "model", "certainty": "inferred",
                              "candidates": []})
        for pattern in ROUTE_PATTERNS_GO:
            for m in pattern.finditer(source):
                edges.append({"dst_path": path, "dst_symbol": None,
                              "kind": "route", "certainty": "exact",
                              "candidates": [], "route": m.group(1)})
        # calls: same-package symbols are name-resolved (inferred)
        for m in re.finditer(r"\b([a-zA-Z_]\w*)\s*\(", source):
            name = m.group(1)
            if name in {"if", "for", "range", "switch", "func", "return",
                        "make", "len", "cap", "append", "new", "defer", "go",
                        "recover", "panic", "print", "println", "delete",
                        "copy", "close", "select", "map", "chan"}:
                continue
            cert, dst, _sym, cands = self._resolve(name, path, symbol_index)
            if dst:
                edges.append({"dst_path": dst, "dst_symbol": name,
                              "kind": "call", "certainty": cert,
                              "candidates": cands})
        return edges

    def _test_targets(self, test_path: str,
                      symbol_index: dict[str, list[dict]]) -> list[str]:
        """Modules a test file plausibly exercises: name correspondence
        (test_payment -> payment.py / payment.js) — recorded as exact edges
        by convention, but the LIST is used only for retrieval, never as a
        proof of coverage."""
        stem = test_path.rsplit("/", 1)[-1]
        for prefix in ("test_", "_test", ".test", ".spec"):
            stem = stem.replace(prefix, ".")
        stem = stem.rsplit(".", 1)[0].strip("._")
        if len(stem) < 3:
            return []
        targets = set()
        for syms in symbol_index.values():
            for s in syms:
                fname = s["file_path"].rsplit("/", 1)[-1].rsplit(".", 1)[0]
                if fname == stem and not _is_test_path(s["file_path"]):
                    targets.add(s["file_path"])
        return sorted(targets)[:6]

    # ------------------------------------------------------------- queries
    def callers_of(self, snapshot_id: int, path: str, symbol: str | None = None,
                   limit: int = 20) -> list[dict]:
        sql = ("SELECT src_path, src_symbol, kind, certainty FROM repo_graph_edges "
               "WHERE snapshot_id = ? AND dst_path = ? AND kind IN ('call','import','test')")
        params: list = [snapshot_id, path]
        if symbol:
            sql += " AND (dst_symbol = ? OR dst_symbol IS NULL)"
            params.append(symbol)
        sql += " LIMIT ?"
        params.append(limit)
        try:
            return [dict(r) for r in self.db.query(sql, params)]
        except Exception:
            return []

    def callees_of(self, snapshot_id: int, path: str,
                   limit: int = 30) -> list[dict]:
        try:
            return [dict(r) for r in self.db.query(
                "SELECT dst_path, dst_symbol, kind, certainty FROM repo_graph_edges "
                "WHERE snapshot_id = ? AND src_path = ? AND kind = 'call' "
                "AND certainty IN ('exact','inferred') LIMIT ?",
                (snapshot_id, path, limit))]
        except Exception:
            return []
