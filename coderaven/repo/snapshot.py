"""Immutable audit snapshots.

A snapshot captures the exact tree audited: an index of files (path, hash,
language), a manifest hash over that index, the git commit when available, and
a materialized read-only copy under ``work/snapshots/<id>`` created with
hard links (copy fallback). Findings always reference snapshot_id + manifest,
so results stay attributable to the exact source examined.
"""
from __future__ import annotations

import logging
import subprocess
import shutil
import time
from pathlib import Path

from coderaven.db.database import Database
from coderaven.repo.index import PARSER_VERSION, Indexer, snapshot_manifest_hash
from coderaven.repo.ingest import find_git_commit, git_branch


def _git_run(root, *args):
    """CR-152: read-only git query against the user's repository (never
    modifies the working tree)."""
    try:
        out = subprocess.run(["git", "-C", str(root), *args],
                             capture_output=True, text=True, timeout=20)
        if out.returncode != 0:
            return None
        return out.stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _validate_revision_claim(root, commit) -> None:
    """CR-152: reject revision claims the tree cannot substantiate. A
    snapshot's identity is its materialized content; an unverifiable or
    mismatched claim is never published as truth."""
    if root is None or commit is None:
        return
    head = _git_run(root, "rev-parse", "HEAD")
    if head is None:
        raise ValueError(
            f"snapshot revision claim rejected: '{str(commit)[:12]}' was "
            f"claimed but {root} is not a readable git repository — a "
            "snapshot's identity is its materialized content, and an "
            "unverifiable revision claim cannot be published")
    dirty = _git_run(root, "status", "--porcelain")
    if (dirty is not None and dirty != "") or head != commit:
        raise ValueError(
            f"snapshot revision claim rejected: claimed '{str(commit)[:12]}' "
            f"but HEAD is '{(head or '?')[:12]}' and the working tree is "
            + ("dirty (the materialized content does not match any "
               "committed revision)" if dirty else "clean") +
            " — record the claim that matches the actual source or "
            "snapshot without a revision claim")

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
    @staticmethod
    def _git(root: Path, *args: str) -> str | None:
        try:
            out = subprocess.run(
                ["git", "-C", str(root), *args], capture_output=True,
                text=True, timeout=20)
            if out.returncode != 0:
                return None
            return out.stdout.strip() or None
        except (OSError, subprocess.TimeoutExpired):
            return None

    def verify_snapshot_integrity(self, snapshot_id: int,
                                  expected_files: int | None = None) -> dict | None:
        """CR-153/CR-150/CR-170/CR-171: compare the PUBLISHED materialized
        tree against the snapshot manifest in BOTH directions. Returns a
        disclosure dict when the published content is missing, incomplete,
        altered, extended (unregistered files) or structurally compromised
        (symlinks in the published tree); None when the tree matches the
        manifest exactly. Existing snapshots are NOT silently rewritten —
        callers disclose.

        CR-170: the 1.1.12 checker validated only the REGISTERED entries —
        an added unregistered file, or a file whose index row was deleted,
        passed validation (reproduced independently). The materialized set
        must correspond to the authoritative manifest as a WHOLE.
        CR-171: intentionally excluded entries (escaping symlinks, oversized
        files, unreadable paths) are recorded in the index but never
        materialized — they are not required on disk, but if they DO appear
        in the published tree that is unexpected content, not acceptance.
        Exclusions therefore never conceal modifications.
        CR-172: binary entries carry a content_hash and are content-
        verified; historical snapshots indexed before the fix have NULL
        binary hashes — those are disclosed as limitations (size-checked
        only) instead of being silently trusted or manufactured."""
        rows = self.db.query(
            "SELECT path, content_hash, size, language, excluded, binary, status "
            "FROM files WHERE snapshot_id = ?", (snapshot_id,))
        # CR-180: the ORIGINAL manifest identity is enforced, not just the
        # current filesystem<->index agreement. The manifest hash computed
        # at creation is recomputed from the live index rows and compared
        # with the stored snapshots.manifest_hash. Deleting a file+row pair
        # or rewriting a row hash (both reproduced independently) keeps
        # filesystem and index consistent but no longer describes the
        # original evidence — REFUSED. Historical manifests are never
        # rewritten; a compromised historical snapshot stays inspectable
        # but is disclosed and refused for auditing.
        stored_manifest = self.db.query_one(
            "SELECT manifest_hash FROM snapshots WHERE id = ?", (snapshot_id,))
        if stored_manifest and stored_manifest["manifest_hash"]:
            from coderaven.repo.index import canonical_manifest_rows
            recomputed = snapshot_manifest_hash(canonical_manifest_rows(rows))
            if recomputed != stored_manifest["manifest_hash"]:
                # CR-193: the identity refusal must STILL carry the
                # bidirectional content problems — the 1.1.15 disclosure
                # returned early with only the identity reason, so callers
                # keying on "problems" (deleted-row detection, operator
                # tooling) saw no diagnostic detail for a compromised
                # snapshot. The same content scan runs here and its
                # findings are merged into the identity disclosure.
                _problems, _limitations, _checked = self._content_scan(
                    snapshot_id, rows)
                _out = {"snapshot_id": snapshot_id,
                        "reason": "manifest identity mismatch — the current "
                                  "index no longer matches the original "
                                  "recorded manifest (deleted or rewritten "
                                  "entries); historical evidence is "
                                  "compromised",
                        "severity": "critical",
                        "stored_manifest": stored_manifest["manifest_hash"],
                        "recomputed_manifest": recomputed,
                        "problems": _problems[:20],
                        "problem_count": len(_problems)}
                if _limitations:
                    _out["limitations"] = _limitations
                return _out
        # 1.1.11 audit: a crash between publication (rename) and file-index
        # storage left a published snapshot with an EMPTY index — the empty
        # loop then "passed". An empty or short index is a disclosure.
        if expected_files is not None and len(rows) < expected_files:
            return {"snapshot_id": snapshot_id,
                    "reason": "file index incomplete (registration did not "
                              "finish — crash between publication and "
                              "indexing)",
                    "severity": "critical",
                    "indexed": len(rows), "expected": expected_files}
        if not rows:
            return {"snapshot_id": snapshot_id,
                    "reason": "no file index rows (snapshot published "
                              "without its index or genuinely empty — "
                              "requires operator confirmation before reuse)",
                    "severity": "critical"}
        root = Path(self.snapshot_dir(snapshot_id))
        if not root.is_dir():
            return {"snapshot_id": snapshot_id,
                    "reason": "materialized directory missing",
                    "severity": "critical"}
        problems: list[str] = []
        limitations: list[str] = []
        checked = 0
        import hashlib as _h
        registered: set[str] = set()
        for entry in rows:
            rel = entry["path"]
            registered.add(rel)
            f = root / rel
            if entry["excluded"]:
                # CR-171: excluded entries are deliberately absent — their
                # APPEARANCE in the published tree is unexpected content
                if f.exists() or f.is_symlink():
                    problems.append(f"excluded path materialized: {rel}")
                continue
            if not f.is_file():
                problems.append(f"missing: {rel}")
                continue
            if f.is_symlink():
                # a registered path replaced by a symlink in the published
                # tree is a containment hazard, not a legitimate state
                problems.append(f"symlink in published snapshot: {rel}")
                continue
            try:
                data = f.read_bytes()
            except OSError as exc:
                problems.append(f"unreadable: {rel}: {exc}")
                continue
            checked += 1
            want = entry["content_hash"]
            if want:
                if _h.sha256(data).hexdigest() != want:
                    problems.append(f"content mismatch: {rel}")
            elif entry["binary"]:
                # CR-172 historical: snapshots indexed before the fix carry
                # NO binary content hash. Size is still checked; the content
                # cannot be verified without manufacturing a hash — disclose
                # the limitation, do not silently pass it as verified content.
                if entry["size"] is not None and len(data) != int(entry["size"]):
                    problems.append(f"content mismatch: {rel}")
                else:
                    limitations.append(
                        f"binary {rel} has no recorded content hash "
                        "(indexed before CR-172 — size-checked only)")
        # CR-170: nothing may exist in the published tree beyond the
        # authoritative manifest (added files, deleted index rows, staging
        # leftovers). Directories are structural only.
        for f in root.rglob("*"):
            rel = f.relative_to(root).as_posix()
            if f.is_symlink():
                problems.append(f"symlink in published snapshot: {rel}")
                continue
            if f.is_dir():
                continue
            if rel not in registered:
                problems.append(f"unregistered: {rel}")
        if problems:
            out = {"snapshot_id": snapshot_id,
                   "reason": "published content does not match the manifest",
                   "severity": "critical",
                   "checked": checked,
                   "problems": problems[:20],
                   "problem_count": len(problems)}
            if limitations:
                out["limitations"] = limitations
            return out
        if limitations:
            # valid snapshot, historically unverifiable entries disclosed
            log.info("snapshot %s integrity OK with %d historical "
                     "limitation(s)", snapshot_id, len(limitations))
        return None

    def _content_scan(self, snapshot_id: int, rows) -> tuple:
        """CR-193: the bidirectional content check of
        verify_snapshot_integrity (registered rows vs the materialized
        tree) as a reusable scan. Returns (problems, limitations, checked).
        The main verification path keeps its inline loop; this copy exists
        so the manifest-identity refusal can merge the same diagnostic
        detail into its disclosure without reordering the primary check."""
        problems: list[str] = []
        limitations: list[str] = []
        checked = 0
        import hashlib as _h
        root = Path(self.snapshot_dir(snapshot_id))
        registered: set[str] = set()
        for entry in rows:
            rel = entry["path"]
            registered.add(rel)
            f = root / rel
            if entry["excluded"]:
                # CR-171: excluded entries are deliberately absent — their
                # APPEARANCE in the published tree is unexpected content
                if f.exists() or f.is_symlink():
                    problems.append(f"excluded path materialized: {rel}")
                continue
            if not f.is_file():
                problems.append(f"missing: {rel}")
                continue
            if f.is_symlink():
                # a registered path replaced by a symlink in the published
                # tree is a containment hazard, not a legitimate state
                problems.append(f"symlink in published snapshot: {rel}")
                continue
            try:
                data = f.read_bytes()
            except OSError as exc:
                problems.append(f"unreadable: {rel}: {exc}")
                continue
            checked += 1
            want = entry["content_hash"]
            if want:
                if _h.sha256(data).hexdigest() != want:
                    problems.append(f"content mismatch: {rel}")
            elif entry["binary"]:
                # CR-172 historical: see verify_snapshot_integrity
                if entry["size"] is not None and len(data) != int(entry["size"]):
                    problems.append(f"content mismatch: {rel}")
                else:
                    limitations.append(
                        f"binary {rel} has no recorded content hash "
                        "(indexed before CR-172 — size-checked only)")
        # CR-170: nothing may exist in the published tree beyond the
        # authoritative manifest. Directories are structural only.
        if root.is_dir():
            for f in root.rglob("*"):
                rel = f.relative_to(root).as_posix()
                if f.is_symlink():
                    problems.append(f"symlink in published snapshot: {rel}")
                    continue
                if f.is_dir():
                    continue
                if rel not in registered:
                    problems.append(f"unregistered: {rel}")
        return problems, limitations, checked

    def binary_integrity_limitations(self, snapshot_id: int) -> list[str]:
        """CR-172: disclose historical snapshots whose binary entries cannot
        be content-verified (indexed before the hash-field fix). Operators
        and qualification reports surface this instead of silently trusting
        unverifiable content. Never manufactures missing hashes."""
        rows = self.db.query(
            "SELECT path FROM files WHERE snapshot_id = ? AND binary = 1 "
            "AND content_hash IS NULL", (snapshot_id,))
        return [f"binary {r['path']} has no recorded content hash "
                "(indexed before CR-172 — size-checked only)" for r in rows]

    def publish_import(self, fields: dict, *, label: str) -> tuple[int, int]:
        """Publish a managed checkout and its initial snapshot together."""
        snap_id = None
        try:
            with self.db.transaction():
                repo_id = self.db.insert("repositories", fields)
                snap_id = self.create(repo_id, label=label)
        except BaseException:
            if snap_id is not None:
                shutil.rmtree(self.snapshot_dir(snap_id), ignore_errors=True)
            shutil.rmtree(fields["local_path"], ignore_errors=True)
            raise
        return repo_id, snap_id

    def create(self, repo_id: int, *, label: str | None = None,
               branch: str | None = None, tag: str | None = None,
               commit: str | None = None) -> int:
        repo = self.db.query_one("SELECT * FROM repositories WHERE id = ?", (repo_id,))
        if not repo:
            raise ValueError(f"repository {repo_id} not found")
        root = Path(repo["local_path"])
        if not root.is_dir():
            raise ValueError(f"repository path missing: {root}")

        explicit_claim = commit is not None
        commit = commit or find_git_commit(root)
        branch = branch or git_branch(root)
        manifest = self._index_tree(root)
        manifest_hash = snapshot_manifest_hash(manifest)
        # CR-152: a snapshot's identity is its CONTENT (manifest hash). An
        # EXPLICIT revision claim is validated against the actual tree — a
        # claim that does not describe the materialized source is rejected
        # instead of recorded as truth. The user's working repository is
        # only read (git status/rev-parse), never modified. Auto-discovered
        # HEAD on a dirty working tree keeps auditing legitimate dirty
        # trees while the manifest hash stays the binding identity.
        if explicit_claim:
            _validate_revision_claim(root, commit)

        # Reuse an identical snapshot when nothing changed (incremental path).
        existing = self.db.query_one(
            "SELECT id FROM snapshots WHERE repo_id = ? AND manifest_hash = ? ORDER BY id DESC LIMIT 1",
            (repo_id, manifest_hash),
        )
        if existing:
            # CR-153: never reuse a snapshot whose published content fails
            # manifest verification (historical hard-link compromise or
            # interrupted materialization). Disclosure, not silent rewrite.
            disclosure = self.verify_snapshot_integrity(
                int(existing["id"]), expected_files=len(manifest))
            if disclosure:
                log.warning(
                    "snapshot %s matches manifest %s but its published "
                    "content is compromised (%s) — NOT reused; creating a "
                    "fresh verified snapshot",
                    existing["id"], manifest_hash[:12], disclosure["reason"])
                existing = None
            else:
                log.info("snapshot %s identical to %s (manifest %s)", label,
                         existing["id"], manifest_hash[:12])
                sid = int(existing["id"])
                version = self.db.query_one("SELECT value FROM settings WHERE key = ?",
                                            (self._dependency_index_key(sid),))
                if not version or version["value"] != PARSER_VERSION:
                    self._extract_graph(sid, self.snapshot_dir(sid), manifest,
                                        dependencies_only=True)
                self.db.update("snapshots", existing["id"],
                               {"label": label or f"snapshot-{existing['id']}"})
                return int(existing["id"])

        # CR-153: atomic publication — nothing is registered until the
        # staged materialization is COMPLETE and verified against the
        # manifest. A failure at any point removes the staging directory and
        # never publishes a partial snapshot.
        import tempfile as _tempfile
        staging = Path(self.snapshots_root) / ".staging"
        staging.mkdir(parents=True, exist_ok=True)
        stage_dir = Path(_tempfile.mkdtemp(
            prefix=f"snap-{int(time.time())}-", dir=str(staging)))
        row_created = False
        final_dir = None
        snap_id = None
        try:
            self._materialize(root, stage_dir, manifest)
            # verify the STAGED tree against the manifest BEFORE publication
            problems = self._verify_materialized(stage_dir, manifest)
            if problems:
                raise OSError(
                    "materialization failed manifest verification: "
                    + "; ".join(problems[:5]))
            snap_id = self.db.insert("snapshots", {
                "repo_id": repo_id, "commit_hash": commit,
                "manifest_hash": manifest_hash,
                "label": label or f"snapshot-{time.strftime('%Y%m%d-%H%M%S')}",
                "branch": branch, "tag": tag, "created_at": time.time(),
            })
            # CR-188: from THIS point every failure path must remove the
            # row — between the insert and the directory rename the row is
            # an incomplete record visible to consumers (the 1.1.14
            # rollback ran only when `published`, reproduced by
            # TestSnapshotPublicationConsistency).
            row_created = True
            final_dir = Path(self.snapshot_dir(snap_id))
            if final_dir.exists():
                raise OSError(f"snapshot dir already exists: {final_dir}")
            stage_dir.rename(final_dir)
            self._store_files(snap_id, manifest)
            # CR-162: symbols/dependency graphs are extracted from the
            # PINNED snapshot copy, never the live working tree — a source
            # edit in the publication window must not produce symbols that
            # disagree with the snapshot content (reproduced: function
            # after() indexed while the snapshot pinned before()).
            self._extract_graph(snap_id, final_dir, manifest)
            log.info("snapshot %s created for repo %s (manifest %s)",
                     snap_id, repo_id, manifest_hash[:12])
        except BaseException:
            # never publish an incomplete snapshot: remove the staging
            # tree, and roll back EVERY trace of a failed publication —
            # the row (from the moment it was created, not only after the
            # rename), the published directory, and the staging tree.
            # A DB cleanup failure is retried once and otherwise logged
            # loudly; the missing directory keeps the row integrity-
            # refused for every consumer (verify_snapshot_integrity).
            shutil.rmtree(stage_dir, ignore_errors=True)
            if final_dir is not None:
                shutil.rmtree(final_dir, ignore_errors=True)
            if row_created and snap_id is not None:
                for attempt in (1, 2):
                    try:
                        self.db.execute("DELETE FROM snapshots WHERE id = ?",
                                        (snap_id,))
                        break
                    except Exception:
                        if attempt == 2:
                            log.exception(
                                "CR-188: failed snapshot row cleanup "
                                "(row %s retains no directory and stays "
                                "integrity-refused)", snap_id)
            raise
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

    @staticmethod
    def _dependency_index_key(snapshot_id: int) -> str:
        return f"snapshot.dependency_parser.{snapshot_id}"

    def _extract_graph(self, snap_id: int, root: Path, manifest: list[dict], *,
                       dependencies_only: bool = False) -> None:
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
            if not dependencies_only:
                symbols = self.indexer.extract_symbols(entry["path"], entry.get("grammar"), source)
                for s in symbols:
                    sym_rows.append((snap_id, s["file_path"], s["kind"], s["name"],
                                     s["name"], s["line_start"], s["line_end"], s["signature"]))
            for d in self.indexer.extract_dependencies(entry["path"], entry.get("grammar"), source):
                internal = self.indexer.dependency_targets(d, all_paths)
                if internal:
                    dep_rows.extend((snap_id, d["file_path"], target, d.get("kind", "import"), 0)
                                    for target in sorted(internal))
                elif d.get("module"):
                    dep_rows.append((snap_id, d["file_path"], d["module"], d.get("kind", "import"), 1))
        if sym_rows:
            self.db.executemany(
                "INSERT INTO symbols (snapshot_id, file_path, kind, name, qualified_name, "
                "line_start, line_end, signature) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", sym_rows)
        with self.db.transaction():
            if dependencies_only:
                self.db.execute("DELETE FROM file_deps WHERE snapshot_id = ?", (snap_id,))
            if dep_rows:
                self.db.executemany(
                    "INSERT INTO file_deps (snapshot_id, file_path, depends_on_path, kind, external) "
                    "VALUES (?, ?, ?, ?, ?)", dep_rows)
            self.db.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (self._dependency_index_key(snap_id), PARSER_VERSION))
        if dependencies_only:
            return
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

    def _materialize(self, source_root: Path, target: Path,
                     manifest: list[dict]) -> None:
        """CR-179: materialize EXACTLY the authoritative manifest's
        permitted entries — indexing and materialization are one inclusion
        rule. The 1.1.13 code copied the ENTIRE source tree (rglob) while
        the manifest permitted only indexed entries, so .git/config,
        node_modules/**, oversized sources and beyond-limit files were
        published unregistered and the integrity checker refused every
        ordinary Git repository (reproduced through the HTTP lifecycle).
        Excluded entries (escaping symlinks, oversized, unreadable, beyond
        the file limit) are never materialized. All CR-150 path protections
        are preserved: containment is validated per entry, every file is an
        independent copy."""
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)
        copied = skipped = 0
        for entry in manifest:
            rel = entry["path"]
            if entry.get("excluded"):
                skipped += 1
                continue  # CR-171: deliberately absent from the published tree
            src_path = source_root / rel
            dest = target / rel
            try:
                if not src_path.is_file():
                    skipped += 1
                    log.debug("materialize skip (absent) %s", rel)
                    continue
                if src_path.is_symlink():
                    resolved = src_path.resolve()
                    src_root = source_root.resolve()
                    # 1.1.11 audit: exact containment (is_relative_to), not
                    # a prefix check that accepted sibling directories
                    if not resolved.is_relative_to(src_root):
                        skipped += 1
                        continue  # escaping symlinks are never materialized
                dest.parent.mkdir(parents=True, exist_ok=True)
                # CR-150: every materialized file is an INDEPENDENT copy —
                # hard links share the inode and leak live-tree edits into
                # published snapshots.
                shutil.copy2(src_path, dest)
                copied += 1
            except (OSError, PermissionError) as exc:
                skipped += 1
                log.debug("materialize skip %s: %s", rel, exc)
        log.info("materialized snapshot at %s (%d files copied, %d skipped — "
                 "CR-179: manifest-driven, one inclusion rule)",
                 target, copied, skipped)

    def _verify_materialized(self, stage_dir: Path,
                             manifest: list[dict]) -> list[str]:
        """CR-153: staged content must match the manifest before publication.
        CR-179: verification is now BIDIRECTIONAL — every permitted entry
        must be present with its exact content, EXCLUDED entries must be
        absent, and NOTHING beyond the manifest may exist in the staged
        tree (the 1.1.13 check validated only manifest->disk, so extra
        staged content sailed through to publication). Binary entries are
        content-verified like every other registered file."""
        problems: list[str] = []
        import hashlib as _h
        permitted: set[str] = set()
        for entry in manifest:
            rel = entry.get("path")
            if not rel:
                continue
            if entry.get("excluded"):
                # CR-171: excluded entries are deliberately absent — their
                # appearance in the staged tree is unexpected content
                if (stage_dir / rel).exists() or (stage_dir / rel).is_symlink():
                    problems.append(f"excluded path materialized: {rel}")
                continue
            permitted.add(rel)
            f = stage_dir / rel
            if not f.is_file():
                problems.append(f"missing: {rel}")
                continue
            want = entry.get("content_hash")
            if want:
                try:
                    got = _h.sha256(f.read_bytes()).hexdigest()
                    if got != want:
                        problems.append(f"content mismatch: {rel}")
                except OSError as exc:
                    problems.append(f"unreadable: {rel}: {exc}")
        for f in stage_dir.rglob("*"):
            rel = f.relative_to(stage_dir).as_posix()
            if f.is_dir():
                continue
            if rel not in permitted:
                problems.append(f"unregistered: {rel}")
        return problems

    def _sweep_stale_staging(self, max_age_sec: float = 3600.0) -> int:
        """CR-153: remove staging directories left behind by interrupted
        materializations (no live snapshot references them)."""
        staging = Path(self.snapshots_root) / ".staging"
        if not staging.is_dir():
            return 0
        removed = 0
        now = time.time()
        for d in staging.iterdir():
            try:
                if d.is_dir() and now - d.stat().st_mtime > max_age_sec:
                    shutil.rmtree(d, ignore_errors=True)
                    removed += 1
            except OSError:
                continue
        return removed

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

    def _registered_file(self, snapshot_id: int, rel_path: str) -> Path:
        from coderaven.core.security import contained_path

        # containment FIRST: an unsafe path is rejected before any
        # registration information is consulted (preserves the 400-on-
        # traversal semantics of the API boundary)
        full = contained_path(self.snapshot_dir(snapshot_id), rel_path)
        # CR-170: source access is bounded by the REGISTERED manifest. The
        # 1.1.12 implementation read whatever existed in the materialized
        # directory, so an unregistered file planted in the snapshot (or an
        # excluded unsafe symlink target) was served to agents/retrieval.
        row = self.db.query_one(
            "SELECT excluded, status FROM files WHERE snapshot_id = ? AND path = ?",
            (snapshot_id, rel_path))
        if row is None:
            raise FileNotFoundError(
                f"{rel_path!r} is not part of snapshot {snapshot_id}'s "
                "registered manifest — unregistered content is never served")
        if row["excluded"]:
            raise FileNotFoundError(
                f"{rel_path!r} is intentionally excluded from snapshot "
                f"{snapshot_id} (status={row['status']!r}) — no source access")
        if not full.is_file():
            raise FileNotFoundError(f"{rel_path} not present in snapshot {snapshot_id}")
        return full

    def iter_file_lines(self, snapshot_id: int, rel_path: str):
        """Stream physical lines from a registered snapshot file."""
        full = self._registered_file(snapshot_id, rel_path)
        with full.open(encoding="utf-8", errors="replace") as stream:
            yield from stream

    def file_content(self, snapshot_id: int, rel_path: str, max_bytes: int | None = None) -> str:
        full = self._registered_file(snapshot_id, rel_path)
        if max_bytes is not None and max_bytes < 0:
            raise ValueError("max_bytes must be non-negative")
        with full.open("rb") as stream:
            data = stream.read() if max_bytes is None else stream.read(max_bytes)
        return data.decode("utf-8", "replace")

    def file_size(self, snapshot_id: int, rel_path: str) -> int:
        """CR-163: the pinned file's ACTUAL byte size (files-table authority,
        falling back to the materialized copy) — completeness checks must
        compare bytes to bytes, never decoded characters to a byte limit."""
        row = self.db.query_one(
            "SELECT size FROM files WHERE snapshot_id = ? AND path = ?",
            (snapshot_id, rel_path))
        if row and row["size"] is not None:
            return int(row["size"])
        from coderaven.core.security import contained_path
        full = contained_path(self.snapshot_dir(snapshot_id), rel_path)
        return full.stat().st_size if full.is_file() else 0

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
            a = e["from"].rpartition("/")[0].split("/", 1)[0] or "(root)"
            b = e["to"].rpartition("/")[0].split("/", 1)[0] or "(root)"
            if a in components:
                components[a]["edges_out"] += 1
            if b in components:
                components[b]["edges_in"] += 1
        return {"components": components, "edges": edges,
                "total_files": len(paths), "total_edges": len(edges)}
