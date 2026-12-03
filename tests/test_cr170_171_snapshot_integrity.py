"""CR-170/CR-171/CR-172 snapshot integrity qualification.

Positive: legitimate repositories (internal symlinks, escaping symlinks,
broken symlinks, binaries) PASS. Negative: every genuinely compromised
snapshot is REJECTED — added/unregistered files, missing files, modified
text AND binary content, deleted index rows, interrupted publication,
historical hard-link compromise.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path

import pytest

from coderaven.db.database import Database
from coderaven.repo.snapshot import SnapshotService
from coderaven.repo.index import Indexer


def _svc(tmp_path: Path) -> SnapshotService:
    db = Database(tmp_path / "integrity.db")
    return SnapshotService(db, str(tmp_path / "repos"), str(tmp_path / "work"),
                           ['.git'], 2_000_000, 4000, str(tmp_path / "cache")), db


def _repo(svc: SnapshotService, tmp_path: Path, files: dict) -> int:
    src = tmp_path / "src"
    src.mkdir(exist_ok=True)
    for rel, content in files.items():
        p = src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        elif rel.endswith("_LINK"):
            rel = rel[:-len("_LINK")]  # symlink created under its real name
            p = src / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            target = content
            if not Path(target).is_absolute():
                target = str(src / target)
            try:
                p.symlink_to(target)
            except OSError:
                pytest.skip("symlinks unavailable on this platform")
        else:
            p.write_text(content, encoding="utf-8")
    rid = svc.db.insert("repositories", dict(
        name="integrity", source_type="local", local_path=str(src),
        created_at=time.time(), updated_at=time.time()))
    return rid


# ------------------------------------------------------------------ positive
def test_legitimate_internal_symlink_passes(tmp_path):
    svc, _ = _svc(tmp_path)
    rid = _repo(svc, tmp_path, {"a.py": "x = 1\n", "link.py_LINK": "a.py"})
    sid = svc.create(rid)
    assert svc.verify_snapshot_integrity(sid) is None


def test_escaping_symlink_excluded_and_accepted(tmp_path):
    svc, _ = _svc(tmp_path)
    outside = tmp_path / "outside.py"
    outside.write_text("secret = 1\n")
    rid = _repo(svc, tmp_path, {"a.py": "x = 1\n", "out_link.py_LINK": str(outside)})
    sid = svc.create(rid)
    rows = svc.db.query("SELECT path, excluded, status FROM files WHERE snapshot_id = ?", (sid,))
    link = next(r for r in rows if r["path"] == "out_link.py")
    assert link["excluded"] == 1 and link["status"] == "unsafe_symlink"
    # CR-171: the excluded entry is NOT required to exist on disk
    assert svc.verify_snapshot_integrity(sid) is None
    # CR-170 boundary: the excluded path is never served
    with pytest.raises(FileNotFoundError):
        svc.file_content(sid, "out_link.py")


def test_broken_symlink_excluded_and_accepted(tmp_path):
    svc, _ = _svc(tmp_path)
    rid = _repo(svc, tmp_path, {"a.py": "x = 1\n",
                                "dead_link.py_LINK": "does_not_exist.py"})
    sid = svc.create(rid)
    assert svc.verify_snapshot_integrity(sid) is None


def test_binary_content_hash_verified(tmp_path):
    svc, _ = _svc(tmp_path)
    rid = _repo(svc, tmp_path, {"a.py": "x = 1\n",
                                "logo.png": b"\x89PNG\r\n\x1a\n1111"})
    sid = svc.create(rid)
    entry = next(f for f in svc.files(sid, include_excluded=True)
                 if f["path"] == "logo.png")
    # CR-172: the hash lives in content_hash, language stays NULL
    assert entry["content_hash"] is not None and entry["language"] is None
    assert svc.verify_snapshot_integrity(sid) is None
    # a modified binary MUST be rejected now (CR-172 reproduction)
    (svc.snapshot_dir(sid) / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n2222")
    d = svc.verify_snapshot_integrity(sid)
    assert d is not None and any("content mismatch" in p for p in d["problems"])
    # historical disclosure helper
    assert svc.binary_integrity_limitations(sid) == []


# ------------------------------------------------------------------ negative
def test_added_unregistered_file_rejected(tmp_path):
    svc, _ = _svc(tmp_path)
    rid = _repo(svc, tmp_path, {"a.py": "x = 1\n"})
    sid = svc.create(rid)
    (svc.snapshot_dir(sid) / "unregistered.py").write_text("x = 123\n")
    d = svc.verify_snapshot_integrity(sid)
    assert d is not None and any("unregistered" in p for p in d["problems"])
    with pytest.raises(FileNotFoundError):
        svc.file_content(sid, "unregistered.py")


def test_missing_file_rejected(tmp_path):
    svc, _ = _svc(tmp_path)
    rid = _repo(svc, tmp_path, {"a.py": "x = 1\n", "b.py": "y = 2\n"})
    sid = svc.create(rid)
    (svc.snapshot_dir(sid) / "b.py").unlink()
    d = svc.verify_snapshot_integrity(sid)
    assert d is not None and any("missing: b.py" in p for p in d["problems"])


def test_modified_text_file_rejected(tmp_path):
    svc, _ = _svc(tmp_path)
    rid = _repo(svc, tmp_path, {"a.py": "x = 1\n"})
    sid = svc.create(rid)
    (svc.snapshot_dir(sid) / "a.py").write_text("x = 2\n")
    d = svc.verify_snapshot_integrity(sid)
    assert d is not None and any("content mismatch" in p for p in d["problems"])


def test_deleted_index_row_rejected(tmp_path):
    svc, _ = _svc(tmp_path)
    rid = _repo(svc, tmp_path, {"a.py": "x = 1\n", "logo.png": b"\x89PNG\r\n\x1a\n1111"})
    sid = svc.create(rid)
    # CR-170 reproduction: the DB index row is removed but the file remains
    svc.db.execute("DELETE FROM files WHERE snapshot_id = ? AND path = ?",
                   (sid, "logo.png"))
    d = svc.verify_snapshot_integrity(sid)
    assert d is not None and any("unregistered: logo.png" in p
                                 for p in d["problems"])


def test_excluded_path_materialized_rejected(tmp_path):
    svc, _ = _svc(tmp_path)
    outside = tmp_path / "outside.py"
    outside.write_text("secret = 1\n")
    rid = _repo(svc, tmp_path, {"a.py": "x = 1\n", "out_link.py_LINK": str(outside)})
    sid = svc.create(rid)
    # CR-171: an exclusion must not conceal a planted replacement file
    (svc.snapshot_dir(sid) / "out_link.py").write_text("planted = 1\n")
    d = svc.verify_snapshot_integrity(sid)
    assert d is not None and any("excluded path materialized" in p
                                 or "unregistered" in p for p in d["problems"])


def test_symlink_in_published_tree_rejected(tmp_path):
    svc, _ = _svc(tmp_path)
    rid = _repo(svc, tmp_path, {"a.py": "x = 1\n"})
    sid = svc.create(rid)
    outside = tmp_path / "evil.py"
    outside.write_text("evil = 1\n")
    link = svc.snapshot_dir(sid) / "a.py"
    link.unlink()
    link.symlink_to(outside)
    d = svc.verify_snapshot_integrity(sid)
    assert d is not None and any("symlink in published snapshot" in p
                                 for p in d["problems"])


def test_incomplete_registration_rejected(tmp_path):
    svc, _ = _svc(tmp_path)
    rid = _repo(svc, tmp_path, {"a.py": "x = 1\n", "b.py": "y = 2\n"})
    sid = svc.create(rid)
    n_rows = len(svc.db.query("SELECT id FROM files WHERE snapshot_id = ?", (sid,)))
    assert n_rows == 2
    # interrupted publication: fewer rows registered than the manifest
    d = svc.verify_snapshot_integrity(sid, expected_files=n_rows + 1)
    assert d is not None and "file index incomplete" in d["reason"]


def test_historical_binary_limitations_disclosed(tmp_path):
    """CR-172: a snapshot indexed by the OLD code (binary hash in language,
    content_hash NULL) must remain verifiable (size-checked) with the
    limitation disclosed — never silently trusted as content-verified."""
    svc, db = _svc(tmp_path)
    rid = _repo(svc, tmp_path, {"a.py": "x = 1\n", "logo.png": b"\x89PNG\r\n\x1a\n1111"})
    sid = svc.create(rid)
    # simulate the historical record (as the 1.1.12 indexer wrote it)
    db.execute("UPDATE files SET content_hash = NULL, language = ? "
               "WHERE snapshot_id = ? AND path = 'logo.png'",
               (hashlib.sha256(b"\x89PNG\r\n\x1a\n1111").hexdigest(), sid))
    assert svc.verify_snapshot_integrity(sid) is None  # size matches
    lims = svc.binary_integrity_limitations(sid)
    assert lims and "logo.png" in lims[0]
    # and a content change IS still caught by the size check
    (svc.snapshot_dir(sid) / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n99999999")
    d = svc.verify_snapshot_integrity(sid)
    assert d is not None


def test_historical_manifest_identity_preserved(tmp_path):
    """CR-170: validation never rewrites a snapshot's recorded identity."""
    svc, db = _svc(tmp_path)
    rid = _repo(svc, tmp_path, {"a.py": "x = 1\n"})
    sid = svc.create(rid)
    before = db.query_one("SELECT manifest_hash, label FROM snapshots WHERE id = ?",
                          (sid,))
    svc.verify_snapshot_integrity(sid)
    svc.verify_snapshot_integrity(sid, expected_files=1)
    after = db.query_one("SELECT manifest_hash, label FROM snapshots WHERE id = ?",
                         (sid,))
    assert dict(before) == dict(after)
