"""Immutable audit snapshots.

A snapshot captures the exact tree audited: an index of files (path, hash,
language), a manifest hash over that index, the git commit when available, and
a materialized read-only copy under ``work/snapshots/<id>`` created with
hard links (copy fallback). Findings always reference snapshot_id + manifest,
so results stay attributable to the exact source examined.
"""
from __future__ import annotations

import logging
import os
import shutil
import time
from pathlib import Path

from coderaven.db.database import Database
from coderaven.repo.index import Indexer, snapshot_manifest_hash
from coderaven.repo.ingest import find_git_commit, git_branch

log = logging.getLogger("coderaven.repo.snapshot")

SNAPSHOT_DIRECTIONS = ("snapshots",)


class SnapshotService:
    def __init__(self, db: Database, repos_dir: str, work_dir: str,
                 exclusions: list[str], max_file_size: int, max_files: int,
                 cache_dir: str):
        self.db = db
        self.repos_dir = Path(repos_dir)
        self.snapshots_root = Path(work_dir) / "snapshots"
        self.snapshots_root.mkdir(parents=True, exist_ok=True)
        self.indexer = Indexer(exclusions, max_file_size, max_files, cache_dir)

    # ------------------------------------------------------------- creation
    def create(self, repo_id: int, *, label: str | None = None,
               branch: str | None = None, tag: str | None = None,
               commit: str | None = None) -> int:
        repo = self.db.query_one("SELECT * FROM repositories WHERE id = ?", (repo_id,))
        if not repo:
            raise ValueError(f"repository {repo_id} not found")
        root = Path(repo["local_path"])
        if not root.is_dir():
            raise ValueError(f"repository path missing: {root}")

        commit = commit or find_git_commit(root)
        branch = branch or git_branch(root)
        manifest = self._index_tree(root)
        manifest_hash = snapshot_manifest_hash(manifest)

        # Reuse an identical snapshot when nothing changed (incremental path).
        existing = self.db.query_one(
            "SELECT id FROM snapshots WHERE repo_id = ? AND manifest_hash = ? ORDER BY id DESC LIMIT 1",
            (repo_id, manifest_hash),
        )
        if existing:
            log.info("snapshot %s identical to %s (manifest %s)", label, existing["id"], manifest_hash[:12])
            self.db.update("snapshots", existing["id"], {"label": label or f"snapshot-{existing['id']}"})
            return int(existing["id"])

        snap_id = self.db.insert("snapshots", {
            "repo_id": repo_id, "commit_hash": commit, "manifest_hash": manifest_hash,
            "label": label or f"snapshot-{time.strftime('%Y%m%d-%H%M%S')}",
            "branch": branch, "tag": tag, "created_at": time.time(),
        })
        self._store_files(snap_id, manifest)
        self._extract_graph(snap_id, root, manifest)
        self._materialize(root, self.snapshot_dir(snap_id))
        log.info("snapshot %s created for repo %s (manifest %s)", snap_id, repo_id, manifest_hash[:12])
        return snap_id

    def snapshot_dir(self, snapshot_id: int) -> Path:
        return self.snapshots_root / str(snapshot_id)

    def _index_tree(self, root: Path) -> list[dict]:
        return self.indexer.walk(root)

    def _store_files(self, snap_id: int, manifest: list[dict]) -> None:
        rows = [(snap_id, e["path"], e.get("content_hash"), e["size"], e.get("language"),
                 1 if e.get("excluded") else 0, 1 if e.get("binary") else 0, e["status"])
                for e in manifest]
        self.db.executemany(
            "INSERT INTO files (snapshot_id, path, content_hash, size, language, excluded, binary, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)

    def _extract_graph(self, snap_id: int, root: Path, manifest: list[dict]) -> None:
        """Symbols + dependency edges for indexable files (cached by hash)."""
        all_paths = {e["path"] for e in manifest if not e.get("excluded") and not e.get("binary")}
        sym_rows: list[tuple] = []
        dep_rows: list[tuple] = []
        for entry in manifest:
            if entry.get("excluded") or entry.get("binary") or not entry.get("grammar"):
                continue
            try:
                source = (root / entry["path"]).read_text(encoding="utf-8", errors="replace")
            except (OSError, PermissionError):
                continue
            symbols = self.indexer.extract_symbols(entry["path"], entry.get("grammar"), source)
            for s in symbols:
                sym_rows.append((snap_id, s["file_path"], s["kind"], s["name"],
                                 s["name"], s["line_start"], s["line_end"], s["signature"]))
            for d in self.indexer.extract_dependencies(entry["path"], entry.get("grammar"), source):
                internal = self.indexer.resolve_internal(d.get("module", ""), d["file_path"], all_paths)
                if internal:
                    dep_rows.append((snap_id, d["file_path"], internal, d.get("kind", "import"), 0))
                elif d.get("module"):
                    dep_rows.append((snap_id, d["file_path"], d["module"], d.get("kind", "import"), 1))
        if sym_rows:
            self.db.executemany(
                "INSERT INTO symbols (snapshot_id, file_path, kind, name, qualified_name, "
                "line_start, line_end, signature) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", sym_rows)
        if dep_rows:
            self.db.executemany(
                "INSERT INTO file_deps (snapshot_id, file_path, depends_on_path, kind, external) "
                "VALUES (?, ?, ?, ?, ?)", dep_rows)
        log.info("snapshot %s: %d symbols, %d dependency edges", snap_id, len(sym_rows), len(dep_rows))
        # Phase 6.1: relationship graph (call/inherit/test/route/model edges,
        # with explicit certainty labels). Non-fatal: indexing must never
        # fail because the graph builder hit an unsupported construct.
        try:
            from coderaven.repo.graph import GraphBuilder

            builder = GraphBuilder(self.db)
            graph_files = [{"path": e["path"], "content_hash": e.get("content_hash"),
                            "excluded": bool(e.get("excluded")),
                            "binary": bool(e.get("binary"))}
                           for e in manifest
                           if not e.get("excluded") and not e.get("binary")]
            accounting = builder.build(snap_id, root, graph_files)
            log.info("snapshot %s: graph %s", snap_id, accounting)
        except Exception as exc:
            log.warning("snapshot %s: graph extraction skipped: %s", snap_id, exc)

    @staticmethod
    def _materialize(source_root: Path, target: Path) -> None:
        """Hard-link tree copy (falls back to full copy). Original is never touched."""
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)
        linked = copied = 0
        for path in source_root.rglob("*"):
            rel = path.relative_to(source_root)
            dest = target / rel
            if path.is_symlink():
                try:
                    resolved = path.resolve()
                    src_root = source_root.resolve()
                    if not str(resolved).startswith(str(src_root)):
                        continue  # skip escaping symlinks in the materialized copy
                except OSError:
                    continue
            try:
                if path.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                    continue
                if path.is_file():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        os.link(path, dest)
                        linked += 1
                    except OSError:
                        shutil.copy2(path, dest)
                        copied += 1
            except (OSError, PermissionError) as exc:
                log.debug("materialize skip %s: %s", rel, exc)
        log.info("materialized snapshot at %s (%d linked, %d copied)", target, linked, copied)

    # -------------------------------------------------------------- queries
    def files(self, snapshot_id: int, include_excluded: bool = False) -> list[dict]:
        clause = "" if include_excluded else " AND excluded = 0 AND binary = 0"
        rows = self.db.query(
            # security-audit justification: only internal identifiers interpolated; user values always bound via '?' params
            f"SELECT path, content_hash, size, language, excluded, binary, status FROM files "  # nosec
            f"WHERE snapshot_id = ?{clause} ORDER BY path", (snapshot_id,))
        return [dict(r) for r in rows]

    def indexable_files(self, snapshot_id: int) -> list[dict]:
        return [f for f in self.files(snapshot_id) if f["status"] == "active" and not f["excluded"]]

    def get(self, snapshot_id: int) -> dict | None:
        row = self.db.query_one("SELECT * FROM snapshots WHERE id = ?", (snapshot_id,))
        return dict(row) if row else None

    def file_content(self, snapshot_id: int, rel_path: str, max_bytes: int | None = None) -> str:
        from coderaven.core.security import contained_path

        full = contained_path(self.snapshot_dir(snapshot_id), rel_path)
        if not full.is_file():
            raise FileNotFoundError(f"{rel_path} not present in snapshot {snapshot_id}")
        data = full.read_bytes()
        if max_bytes:
            data = data[:max_bytes]
        return data.decode("utf-8", "replace")

    def symbols_for_file(self, snapshot_id: int, rel_path: str) -> list[dict]:
        rows = self.db.query(
            "SELECT kind, name, line_start, line_end FROM symbols WHERE snapshot_id = ? AND file_path = ? "
            "ORDER BY line_start", (snapshot_id, rel_path))
        return [dict(r) for r in rows]

    def related_files(self, snapshot_id: int, rel_path: str, max_files: int = 6) -> list[str]:
        """Files directly related by imports: this file's dependencies and its
        dependents (importers)."""
        out: list[str] = []
        rows = self.db.query(
            "SELECT depends_on_path, external FROM file_deps WHERE snapshot_id = ? AND file_path = ?",
            (snapshot_id, rel_path))
        for r in rows:
            if not r["external"] and r["depends_on_path"] not in out:
                out.append(r["depends_on_path"])
        rows = self.db.query(
            "SELECT file_path FROM file_deps WHERE snapshot_id = ? AND depends_on_path = ? AND external = 0",
            (snapshot_id, rel_path))
        for r in rows:
            if r["file_path"] not in out:
                out.append(r["file_path"])
        return [p for p in out if p != rel_path][:max_files]

    def architecture(self, snapshot_id: int) -> dict:

        files = self.files(snapshot_id)
        deps = [dict(r) for r in self.db.query(
            "SELECT file_path, depends_on_path, external FROM file_deps WHERE snapshot_id = ?",
            (snapshot_id,))]
        paths = [f["path"] for f in files]
        edges = [{"from": d["file_path"], "to": d["depends_on_path"]}
                 for d in deps if not d["external"]]
        components = {}
        for p in paths:
            top = p.split("/", 1)[0] if "/" in p else "(root)"
            comp = components.setdefault(top, {"files": 0, "edges_out": 0, "edges_in": 0})
            comp["files"] += 1
        for e in edges:
            a = e["from"].split("/", 1)[0]
            b = e["to"].split("/", 1)[0]
            if a in components:
                components[a]["edges_out"] += 1
            if b in components:
                components[b]["edges_in"] += 1
        return {"components": components, "edges": edges,
                "total_files": len(paths), "total_edges": len(edges)}
