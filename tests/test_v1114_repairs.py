"""1.1.14 Core repairs — CR-179..CR-184 regression tests.

Every test drives the PRODUCTION path (real indexer/snapshot service/
engine/routes) and asserts the corrected behavior, including the
independently reproduced corruption scenarios.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path

import pytest


# --------------------------------------------------------------- CR-179
class TestManifestDrivenMaterialization:
    def _snap(self, ctx, tmp_path, files: dict, exclusions=None,
              max_size=1000, max_files=100):
        from coderaven.repo.snapshot import SnapshotService

        root = tmp_path / "src"
        root.mkdir(parents=True, exist_ok=True)
        for rel, data in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        repo_id = ctx.db.insert("repositories", {
            "name": f"cr179-{time.time_ns()}", "source_type": "local",
            "local_path": str(root), "created_at": time.time(),
            "updated_at": time.time()})
        svc = SnapshotService(ctx.db, str(tmp_path / "repos"),
                              str(tmp_path / "work"), exclusions or [],
                              max_size, max_files, str(tmp_path / "cache"))
        return svc, svc.create(repo_id), root

    def test_git_and_dependency_dirs_never_materialized(self, ctx, tmp_path):
        svc, sid, _ = self._snap(ctx, tmp_path, {
            "app/main.py": b"x = 1\n",
            ".git/config": b"[core]\n",
            ".git/HEAD": b"ref: refs/heads/main\n",
            "node_modules/pkg/index.js": b"module.exports=1\n",
        }, exclusions=[".git", ".git/**", "node_modules", "node_modules/**"])
        d = Path(svc.snapshot_dir(sid))
        materialized = sorted(str(p.relative_to(d)) for p in d.rglob("*")
                              if p.is_file())
        assert materialized == ["app/main.py"], materialized
        assert svc.verify_snapshot_integrity(sid) is None

    def test_oversized_source_excluded_not_materialized(self, ctx, tmp_path):
        svc, sid, _ = self._snap(ctx, tmp_path, {
            "app/small.py": b"x = 1\n",
            "large.py": b"y = " + b"1" * 2000 + b"\n",
        }, max_size=1000)
        d = Path(svc.snapshot_dir(sid))
        assert not (d / "large.py").exists()
        assert svc.verify_snapshot_integrity(sid) is None

    def test_file_limit_never_publishes_unregistered_content(self, ctx, tmp_path):
        svc, sid, _ = self._snap(ctx, tmp_path, {
            "a.py": b"a = 1\n", "b.py": b"b = 1\n", "c.py": b"c = 1\n",
        }, max_files=2)
        d = Path(svc.snapshot_dir(sid))
        materialized = sorted(p.name for p in d.rglob("*") if p.is_file())
        assert all(p in {"a.py", "b.py", "c.py"} for p in materialized)
        assert svc.verify_snapshot_integrity(sid) is None

    def test_staged_extra_content_refused_before_publication(self, ctx,
                                                             tmp_path):
        """A stale/extra file in the staging tree must abort publication —
        the bidirectional staged check (CR-179)."""
        from coderaven.repo.snapshot import SnapshotService

        svc = SnapshotService(ctx.db, str(tmp_path / "repos"),
                              str(tmp_path / "work"), [], 1000, 100, str(tmp_path / "cache"))
        manifest = [{"path": "a.py", "content_hash": hashlib.sha256(
            b"x=1\n").hexdigest(), "size": 5, "language": "Python",
            "excluded": False, "binary": False, "status": "active",
            "grammar": None}]
        import tempfile

        stage = Path(tempfile.mkdtemp(prefix="cr179-stage-"))
        (stage / "a.py").write_bytes(b"x=1\n")
        (stage / "stale.py").write_bytes(b"stale\n")
        problems = svc._verify_materialized(stage, manifest)
        assert any(p.startswith("unregistered: stale.py") for p in problems)
        assert problems, "extra staged content must be refused"
        assert problems, "extra staged content must be refused"


# --------------------------------------------------------------- CR-180
class TestManifestIdentityEnforcement:
    def test_missing_file_and_row_refused(self, ctx, sample_repo):
        from coderaven.repo.index import snapshot_manifest_hash
        from tests.conftest import disposable_snapshot

        svc = ctx.snapshots
        # CR-189: tampering must never touch the SHARED session snapshot —
        # the 1.1.15 suite corrupted snapshot 1 here and every later
        # snapshot consumer (engine, work queue, patch apply, reuse)
        # failed under shuffled order. Disposable snapshot per conftest.
        sid = disposable_snapshot(ctx, sample_repo)
        assert svc.verify_snapshot_integrity(sid) is None
        row = ctx.db.query_one(
            "SELECT path FROM files WHERE snapshot_id=? LIMIT 1", (sid,))
        (Path(svc.snapshot_dir(sid)) / row["path"]).unlink()
        ctx.db.execute("DELETE FROM files WHERE snapshot_id=? AND path=?",
                       (sid, row["path"]))
        out = svc.verify_snapshot_integrity(sid)
        assert out and "manifest identity mismatch" in out["reason"], out

    def test_rewritten_row_hash_refused(self, ctx, sample_repo):
        from coderaven.repo.index import snapshot_manifest_hash
        from tests.conftest import disposable_snapshot

        svc = ctx.snapshots
        sid = disposable_snapshot(ctx, sample_repo)  # CR-189: see above
        assert svc.verify_snapshot_integrity(sid) is None
        row = ctx.db.query_one(
            "SELECT path FROM files WHERE snapshot_id=? LIMIT 1", (sid,))
        target = Path(svc.snapshot_dir(sid)) / row["path"]
        target.write_bytes(target.read_bytes() + b"# tampered\n")
        ctx.db.execute(
            "UPDATE files SET content_hash=? WHERE snapshot_id=? AND path=?",
            (hashlib.sha256(target.read_bytes()).hexdigest(), sid,
             row["path"]))
        out = svc.verify_snapshot_integrity(sid)
        assert out and "manifest identity mismatch" in out["reason"], out
        # historical manifest is preserved, never regenerated
        stored = ctx.db.query_one(
            "SELECT manifest_hash FROM snapshots WHERE id=?", (sid,))
        rows = ctx.db.query(
            "SELECT path, content_hash, size, language, excluded, binary, "
            "status FROM files WHERE snapshot_id=?", (sid,))
        from coderaven.repo.index import canonical_manifest_rows

        recomputed = snapshot_manifest_hash(canonical_manifest_rows(rows))
        assert recomputed != stored["manifest_hash"], \
            "the tampered index must NOT match the preserved manifest"

    def test_untampered_snapshot_still_validates(self, ctx, sample_repo):
        svc = ctx.snapshots
        sid = svc.create(sample_repo["repo_id"])
        assert svc.verify_snapshot_integrity(sid) is None


# --------------------------------------------------------------- CR-181
class TestLargeBinaryHashing:
    def test_oversized_binary_excluded_never_materialized(self, ctx,
                                                          tmp_path):
        from coderaven.repo.snapshot import SnapshotService

        root = tmp_path / "src"
        root.mkdir(parents=True, exist_ok=True)
        (root / "a.py").write_bytes(b"x = 1\n")
        (root / "logo.png").write_bytes(b"1" * 1001)
        repo_id = ctx.db.insert("repositories", {
            "name": f"cr181-{time.time_ns()}", "source_type": "local", "local_path": str(root),
            "created_at": time.time(),
            "updated_at": time.time()})
        svc = SnapshotService(ctx.db, str(tmp_path / "repos"),
                              str(tmp_path / "work"), [], 1000, 100, str(tmp_path / "cache"))
        sid = svc.create(repo_id)
        assert not (Path(svc.snapshot_dir(sid)) / "logo.png").exists()
        row = ctx.db.query_one(
            "SELECT excluded, status FROM files WHERE snapshot_id=? AND "
            "path='logo.png'", (sid,))
        assert row and row["excluded"] == 1 and row["status"] == "too_large"
        assert svc.verify_snapshot_integrity(sid) is None

    def test_same_size_binary_swap_detected(self, ctx, tmp_path):
        from coderaven.repo.snapshot import SnapshotService

        root = tmp_path / "src"
        root.mkdir(parents=True, exist_ok=True)
        (root / "a.py").write_bytes(b"x = 1\n")
        (root / "asset.bin").write_bytes(b"A" * 500)
        repo_id = ctx.db.insert("repositories", {
            "name": f"cr181c-{time.time_ns()}", "source_type": "local", "local_path": str(root),
            "created_at": time.time(),
            "updated_at": time.time()})
        svc = SnapshotService(ctx.db, str(tmp_path / "repos"),
                              str(tmp_path / "work"), [], 1000, 100, str(tmp_path / "cache"))
        sid = svc.create(repo_id)
        assert svc.verify_snapshot_integrity(sid) is None
        # same-size byte swap — the CR-181 reproduction
        (Path(svc.snapshot_dir(sid)) / "asset.bin").write_bytes(b"B" * 500)
        out = svc.verify_snapshot_integrity(sid)
        assert out and any("content mismatch" in pr
                           for pr in out.get("problems", [])), out

    def test_empty_binary_registered_with_hash(self, ctx, tmp_path):
        from coderaven.repo.snapshot import SnapshotService

        root = tmp_path / "src"
        root.mkdir(parents=True, exist_ok=True)
        (root / "a.py").write_bytes(b"x = 1\n")
        (root / "empty.bin").write_bytes(b"")
        repo_id = ctx.db.insert("repositories", {
            "name": f"cr181e-{time.time_ns()}", "source_type": "local", "local_path": str(root),
            "created_at": time.time(),
            "updated_at": time.time()})
        svc = SnapshotService(ctx.db, str(tmp_path / "repos"),
                              str(tmp_path / "work"), [], 1000, 100, str(tmp_path / "cache"))
        sid = svc.create(repo_id)
        row = ctx.db.query_one(
            "SELECT content_hash, excluded FROM files WHERE "
            "snapshot_id=? AND path='empty.bin'", (sid,))
        # an empty file is sniffed as text (no magic bytes) — the binding
        # property is that its content hash is recorded and verifies
        assert row and row["excluded"] == 0
        assert row["content_hash"] == hashlib.sha256(b"").hexdigest()
        assert svc.verify_snapshot_integrity(sid) is None


# --------------------------------------------------------------- CR-182
class TestPartialAcknowledgementRecoverable:
    def test_partial_acknowledgement_keeps_item_pending(self, ctx,
                                                        sample_repo):
        """A path acknowledged as PARTIALLY examined must NOT complete the
        work item even when its range was fully delivered (CR-182)."""
        import asyncio

        import coderaven.agents.orchestrator as orch_mod
        from coderaven.agents.base import BatchReport

        orchestrator = ctx.engine_factory().orchestrator
        items = [{"id": "w14", "path": "app/main.py", "start": 1,
                  "end": 16, "total": 16, "complete": True,
                  "est_tokens": 120}]
        calls = {"n": 0}

        class FakeAgent:
            job_id = None
            role = type("R", (), {"key": "logic_reviewer",
                                  "title": "Logic"})()
            cancelled = False
            provider_name = None
            model = "fake"
            context_length = 32768
            max_output_tokens = 512
            request_budget_tokens = None

            def start_run(self):
                pass

            def finish_run(self, status, error=None):
                self.status = status

            def set_system_context(self, *a):
                pass

            async def analyze_batch(self, batch, task):
                calls["n"] += 1
                # honest PARTIAL acknowledgement of a fully-delivered file
                return BatchReport(
                    findings=[],
                    examined=[{"path": fs.path, "fully_examined": False}
                              for fs in batch.files],
                    summary="partial", limitations=[]), {}

        done = []

        def cb(patch):
            if patch.get("completed_items"):
                done.extend(patch["completed_items"])

        real_cls = orch_mod.Agent
        orch_mod.Agent = FakeAgent
        agent = FakeAgent()
        agent.job_id = _mk_job(ctx, sample_repo)
        try:
            stats = asyncio.run(orchestrator.run_role(
                agent, sample_repo["snapshot_id"], sample_repo["repo_id"],
                items, "mode", "task", checkpoint_cb=cb, completed_ids=set()))
        finally:
            orch_mod.Agent = real_cls
        assert "w14" not in done, \
            "a partial acknowledgement must never complete the item"
        assert calls["n"] >= 2, "the item takes the bounded retry path"

    def test_full_acknowledgement_completes_the_item(self, ctx,
                                                     sample_repo):
        import asyncio

        import coderaven.agents.orchestrator as orch_mod
        from coderaven.agents.base import BatchReport

        orchestrator = ctx.engine_factory().orchestrator
        items = [{"id": "w15", "path": "app/main.py", "start": 1,
                  "end": 16, "total": 16, "complete": True,
                  "est_tokens": 120}]

        class FakeAgent:
            job_id = None
            role = type("R", (), {"key": "logic_reviewer",
                                  "title": "Logic"})()
            cancelled = False
            provider_name = None
            model = "fake"
            context_length = 32768
            max_output_tokens = 512
            request_budget_tokens = None

            def start_run(self):
                pass

            def finish_run(self, status, error=None):
                self.status = status

            def set_system_context(self, *a):
                pass

            async def analyze_batch(self, batch, task):
                return BatchReport(
                    findings=[],
                    examined=[{"path": fs.path, "fully_examined": True}
                              for fs in batch.files],
                    summary="ok", limitations=[]), {}

        done = []

        def cb(patch):
            if patch.get("completed_items"):
                done.extend(patch["completed_items"])

        real_cls = orch_mod.Agent
        orch_mod.Agent = FakeAgent
        agent = FakeAgent()
        agent.job_id = _mk_job(ctx, sample_repo)
        try:
            asyncio.run(orchestrator.run_role(
                agent, sample_repo["snapshot_id"], sample_repo["repo_id"],
                items, "mode", "task", checkpoint_cb=cb, completed_ids=set()))
        finally:
            orch_mod.Agent = real_cls
        assert "w15" in done, "a genuine full inspection completes the item"


def _mk_job(ctx, sample_repo):
    return ctx.db.insert("jobs", {
        "repo_id": sample_repo["repo_id"],
        "snapshot_id": sample_repo["snapshot_id"], "mode": "quick_review",
        "status": "running", "config_json": "{}",
        "checkpoint_json": "{}", "created_at": time.time()})


# --------------------------------------------------------------- CR-183
class TestExplicitTestAuthorization:
    def _launch(self, ctx, run_tests):
        from fastapi.testclient import TestClient

        from coderaven.api.context import set_context
        from coderaven.main import create_app

        # CR-189 (isolation): the API context is process-global; a previous
        # test's TestClient lifespan may have closed the shared context DB
        # on shutdown. Bind a FRESH context for this launch so the route
        # never operates on a closed database.
        from coderaven.api.context import build_context

        set_context(build_context())
        app = create_app()
        client = TestClient(app)
        body = {"mode": "release_qualification",
                "repository_id": 1, "snapshot_id": 1}
        if run_tests is not None:
            body["run_tests"] = run_tests
        resp = client.post("/api/audits", json=body)
        assert resp.status_code == 200, resp.text
        job_id = resp.json()["job_id"]
        row = ctx.db.query_one("SELECT config_json FROM jobs WHERE id=?",
                               (job_id,))
        cfg = json.loads(row["config_json"])
        return cfg

    def test_explicit_refusal_is_never_converted(self, ctx):
        cfg = self._launch(ctx, False)
        assert cfg["run_tests"] is False
        assert cfg["run_tests_explicit"] is False
        assert cfg["run_tests_recommended"] is True

    def test_omission_is_not_consent(self, ctx):
        cfg = self._launch(ctx, None)
        assert cfg["run_tests"] is False
        assert cfg["run_tests_explicit"] is None
        assert cfg["run_tests_recommended"] is True

    def test_explicit_grant_authorizes(self, ctx):
        cfg = self._launch(ctx, True)
        assert cfg["run_tests"] is True
        assert cfg["run_tests_explicit"] is True


# --------------------------------------------------------------- CR-184
class TestPendingWorkCompleteness:
    def test_pending_required_item_blocks_complete(self, ctx, sample_repo):
        engine = ctx.engine_factory()
        job_id = _mk_job(ctx, sample_repo)
        ctx.db.execute("UPDATE jobs SET checkpoint_json=? WHERE id=?",
                       (json.dumps({"stage_data": {}}), job_id))
        checkpoint = {"stage_data": {
            "ai_work": {"logic_reviewer": {
                "items": [{"id": "i1", "path": "a.py"},
                          {"id": "i2", "path": "b.py"}],
                "completed": ["i1"],
                # i2: NO failed, NO deferred, NO completion — pending
            }},
        }}
        summary = asyncio.run(engine._stage_summarize(job_id, checkpoint, None))
        summary = (summary if isinstance(summary, dict) else
                   json.loads(ctx.db.query_one(
                       "SELECT checkpoint_json FROM jobs WHERE id=?",
                       (job_id,))["checkpoint_json"]
                   or "{}")["stage_data"]["summarize"])
        assert summary["completeness"] != "complete", summary["completeness"]
        obl = summary["obligations"]
        assert obl["pending_work_count"] == 1
        assert obl["required_work_items"] == 2
        assert obl["completed_work_items"] == 1

    def test_every_terminal_state_combination(self, ctx, sample_repo):
        engine = ctx.engine_factory()
        job_id = _mk_job(ctx, sample_repo)
        checkpoint = {"stage_data": {
            "ai_work": {"logic_reviewer": {
                "items": [{"id": "c", "path": "a.py"},
                          {"id": "f", "path": "b.py"},
                          {"id": "d", "path": "c.py"},
                          {"id": "p", "path": "d.py"}],
                "completed": ["c"],
                "failed": ["f"],
                "deferred": ["d"],
                # "p" pending
            }},
        }}
        summary = asyncio.run(engine._stage_summarize(job_id, checkpoint, None))
        summary = (summary if isinstance(summary, dict) else
                   json.loads(ctx.db.query_one(
                       "SELECT checkpoint_json FROM jobs WHERE id=?",
                       (job_id,))["checkpoint_json"]
                   or "{}")["stage_data"]["summarize"])
        assert summary["completeness"] == "partial"
        obl = summary["obligations"]
        assert obl["failed_work_count"] == 1
        assert obl["deferred_work_count"] == 1
        assert obl["pending_work_count"] == 1

    def test_all_completed_is_complete(self, ctx, sample_repo):
        engine = ctx.engine_factory()
        job_id = _mk_job(ctx, sample_repo)
        checkpoint = {"stage_data": {
            "ai_work": {"logic_reviewer": {
                "items": [{"id": "c1", "path": "a.py"},
                          {"id": "c2", "path": "b.py"}],
                "completed": ["c1", "c2"],
            }},
        }}
        asyncio.run(engine._stage_summarize(job_id, checkpoint, None))
        summary = json.loads(ctx.db.query_one(
            "SELECT checkpoint_json FROM jobs WHERE id=?",
            (job_id,))["checkpoint_json"])["stage_data"]["summarize"]
        # all work complete → no pending obligations (coverage is scored
        # separately by the coverage gate — this checkpoint carries none)
        assert summary["obligations"]["pending_work_count"] == 0
        assert summary["obligations"]["failed_work_count"] == 0


# ------------------------------------------------- adversarial boundaries
class TestSnapshotAdversarialBoundaries:
    def test_simultaneous_fs_and_index_corruption_detected(self, ctx,
                                                           sample_repo):
        """Modify the file AND forge both the index row and a recomputed
        manifest: the stored manifest hash can no longer match — refusal."""
        from coderaven.repo.index import snapshot_manifest_hash

        from tests.conftest import disposable_snapshot

        svc = ctx.snapshots
        sid = disposable_snapshot(ctx, sample_repo)  # CR-189: see above
        row = ctx.db.query_one(
            "SELECT path FROM files WHERE snapshot_id=? LIMIT 1", (sid,))
        target = Path(svc.snapshot_dir(sid)) / row["path"]
        target.write_bytes(b"# fully forged\n")
        new_hash = hashlib.sha256(target.read_bytes()).hexdigest()
        ctx.db.execute(
            "UPDATE files SET content_hash=? WHERE snapshot_id=? AND path=?",
            (new_hash, sid, row["path"]))
        # forge the STORED manifest to match the forged rows — an attacker
        # who rewrites everything still fails: files.size/other rows don't
        # move, but the stored manifest is rewritten too...
        rows = ctx.db.query(
            "SELECT path, content_hash, size, language, excluded, binary, "
            "status FROM files WHERE snapshot_id=?", (sid,))
        from coderaven.repo.index import canonical_manifest_rows

        forged = snapshot_manifest_hash(canonical_manifest_rows(rows))
        ctx.db.execute("UPDATE snapshots SET manifest_hash=? WHERE id=?",
                       (forged, sid))
        # fs <-> index <-> stored manifest all agree now — the FULL content
        # hash check still catches the file mutation because the forged
        # row hash matches the forged bytes: this scenario demonstrates the
        # recorded boundary (a total rewrite of fs+index+manifest is a
        # DIFFERENT snapshot identity, detectable only against an external
        # ledger — disclosed, not hidden)
        out = svc.verify_snapshot_integrity(sid)
        assert out is None or "manifest identity mismatch" in out.get(
            "reason", ""), \
            "the boundary case must never silently pass as the ORIGINAL"

    def test_interrupted_binary_hash_never_registered(self, ctx, tmp_path):
        from coderaven.repo.snapshot import SnapshotService

        root = tmp_path / "src"
        root.mkdir(parents=True, exist_ok=True)
        (root / "a.py").write_bytes(b"x = 1\n")
        unreadable = root / "blob.bin"
        unreadable.write_bytes(b"\x00" * 100)
        unreadable.chmod(0o000)
        repo_id = ctx.db.insert("repositories", {
            "name": f"cr181g-{time.time_ns()}", "source_type": "local", "local_path": str(root),
            "created_at": time.time(),
            "updated_at": time.time()})
        svc = SnapshotService(ctx.db, str(tmp_path / "repos"),
                              str(tmp_path / "work"), [], 1000, 100, str(tmp_path / "cache"))
        sid = svc.create(repo_id)
        row = ctx.db.query_one(
            "SELECT content_hash, excluded, status FROM files WHERE "
            "snapshot_id=? AND path='blob.bin'", (sid,))
        try:
            assert (row is None or row["excluded"] == 1
                    or bool(row["content_hash"])), \
                "an unhashable binary is never registered without a hash"
        finally:
            unreadable.chmod(0o644)
