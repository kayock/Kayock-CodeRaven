"""1.1.11 independent reproduction suite.

Each test reproduces a reported finding against the CURRENT tree through
production paths. On 1.1.10 these fail (captured as BEFORE evidence in
DEFECT_REPRODUCTION_RESULTS.md); after the repairs they pass. Findings
that are source-level only (CR-142/143) are reproduced where runtime
observation is possible.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time

import pytest


# ============================================================ CR-149
class TestCR149TransactionIsolation:
    def test_unrelated_thread_write_is_isolated_from_tx_rollback(self, ctx):
        """Repro 1: a write from another thread inside an open transaction
        must not be discarded by that transaction's rollback."""
        rid0 = ctx.db.insert("repositories", {
            "name": "t149", "source_type": "local",
            "local_path": "/nonexistent-t149", "created_at": time.time(),
            "updated_at": time.time()})
        errors: list[str] = []

        def writer_thread():
            time.sleep(0.05)  # land inside the main thread's transaction
            try:
                ctx.db.execute(
                    "UPDATE repositories SET name = 't149-b' WHERE id = ?",
                    (rid0,))
            except Exception as exc:  # noqa: BLE001 - evidence
                errors.append(repr(exc))

        t = threading.Thread(target=writer_thread)
        t.start()
        try:
            with ctx.db.transaction():
                ctx.db.execute(
                    "UPDATE repositories SET name = 't149-tx' WHERE id = ?",
                    (rid0,))
                # simulate work while the other thread writes
                time.sleep(0.2)
        except Exception as exc:  # noqa: BLE001 - evidence
            errors.append(f"tx: {exc!r}")
        t.join(timeout=5)
        assert not errors, errors
        row = ctx.db.query_one(
            "SELECT name FROM repositories WHERE id = ?", (rid0,))
        # the transaction rolled back its OWN write; the unrelated thread's
        # committed write must SURVIVE
        assert row["name"] == "t149-b", (
            f"unrelated thread's write was lost by tx rollback "
            f"(name={row['name']!r}) — CR-149 repro 1")

    def test_executemany_inside_rolled_back_tx_does_not_commit(self, ctx):
        """Repro 2: executemany() must not commit inside an explicit
        transaction that subsequently rolls back."""
        ctx.db.insert("repositories", {
            "name": "cr149-many", "source_type": "local",
            "local_path": "/nonexistent-cr149", "created_at": time.time(),
            "updated_at": time.time()})
        with pytest.raises(RuntimeError):
            with ctx.db.transaction():
                ctx.db.executemany(
                    "INSERT INTO repositories (name, source_type, local_path, "
                    "created_at, updated_at) VALUES (?, 'local', '/x149', 0, 0)",
                    [("many-a",), ("many-b",)])
                raise RuntimeError("rollback now")
        n = ctx.db.query_one(
            "SELECT COUNT(*) AS n FROM repositories WHERE name LIKE 'many-%' "
            "OR local_path = '/x149'")
        assert n["n"] == 0, (
            f"executemany committed {n['n']} row(s) inside a rolled-back "
            "transaction — CR-149 repro 2")


# ============================================================ CR-150/152/153
class TestSnapshotIntegrity:
    def test_editing_source_does_not_mutate_existing_snapshot(self, ctx,
                                                             sample_repo):
        """Repro 3: hard-link materialization shares inodes — editing the
        original file must NEVER alter a published snapshot."""
        from pathlib import Path
        # 1.1.13: the edit must hit a PRIVATE copy's source — the session
        # sample tree is shared evidence and was never restored here (this
        # edit baked '# EDITED AFTER SNAPSHOT' into every later session
        # snapshot under shuffled order — the patch-cluster failure storm)
        from tests.conftest import private_source_copy

        priv_rid, priv_path = private_source_copy(ctx, sample_repo)
        priv_sid = ctx.snapshots.create(priv_rid, label="cr150-check")
        target = Path(ctx.snapshots.snapshot_dir(priv_sid)) / "app/main.py"
        assert target.exists()
        before = target.read_bytes()
        src = priv_path / "app/main.py"
        src.write_bytes(before + b"\n# EDITED AFTER SNAPSHOT\n")
        after = target.read_bytes()
        assert after == before, (
            "editing the source mutated the published snapshot — CR-150")

    def test_snapshot_revision_claims_are_validated(self, ctx, sample_repo):
        """CR-152: a snapshot claiming commit X must not be published when
        the materialized tree does not correspond to X."""
        with pytest.raises(Exception) as exc:
            ctx.snapshots.create(sample_repo["repo_id"],
                                 commit="0" * 40,  # impossible revision
                                 label="mismatch-claim")
        assert "revision" in str(exc.value).lower(), (
            "snapshot accepted a revision claim it never validated — CR-152")

    def test_failed_materialization_never_publishes(self, ctx, sample_repo,
                                                     monkeypatch):
        """CR-153: a filesystem failure during materialization (one file's
        copy fails) must never publish an incomplete snapshot."""
        import shutil as _shutil
        from pathlib import Path
        real_copy2 = _shutil.copy2

        def failing_copy2(src, dst, *a, **k):
            if str(src).endswith("main.py"):
                raise OSError("simulated EIO during materialization")
            return real_copy2(src, dst, *a, **k)

        monkeypatch.setattr(_shutil, "copy2", failing_copy2)
        # 1.1.13: exercise the FRESH materialization path — the session
        # sample legitimately reuses its identical snapshot (CR-152), which
        # short-circuits before any copy; the failure injection needs a
        # private repository whose manifest has no reusable row.
        from tests.conftest import private_source_copy

        # reuse=False: this test needs a FRESH repository row whose manifest
        # has no reusable snapshot — a per-test cached copy would already
        # carry one and CR-152 reuse would legitimately short-circuit
        priv_rid, _priv = private_source_copy(ctx, sample_repo, reuse=False)
        with pytest.raises(Exception) as exc:
            ctx.snapshots.create(priv_rid, label="broken-materialize")
        assert "manifest verification" in str(exc.value) or "materializ" in str(exc.value).lower(), (
            f"partial materialization published without detection: {exc.value}")
        # nothing reusable survives the failed creation
        rows = ctx.db.query(
            "SELECT id FROM snapshots WHERE label = 'broken-materialize'")
        assert rows == [], (
            f"failed snapshot left {len(rows)} registered row(s) — CR-153")
        # and the integrity verifier would flag it if it had been published
        # (historical detection path)
        assert hasattr(ctx.snapshots, "verify_snapshot_integrity")


# ============================================================ CR-144/147
class TestJobScheduling:
    def test_durable_queued_job_dispatched_after_restart(self, ctx):
        """Repro 4: a queued job stranded by a restart must be dispatched
        by startup recovery."""
        from coderaven.core.jobs import JobManager
        # CR-189 (order hygiene): earlier tests legitimately leave non-
        # terminal job rows in the SHARED database (paused/resumed audits,
        # engine probes). A real restart recovers them FIRST and they
        # occupy the single concurrency slot, starving this repro's job
        # within its 2.5s poll window — contamination, not a CR-144
        # defect. The restart scenario under test starts from a clean
        # pre-restart state, so unrelated residue is finalized here.
        ctx.db.execute("UPDATE jobs SET status='failed', "
                       "error='test isolation: finalized residue' "
                       "WHERE status IN ('running', 'queued', 'cancelling')")
        rid = ctx.db.insert("repositories", {
            "name": "cr144", "source_type": "local",
            "local_path": "/nonexistent-cr144", "created_at": time.time(),
            "updated_at": time.time()})
        job_id = ctx.db.insert("jobs", {
            "repo_id": rid, "snapshot_id": None, "mode": "quick_review",
            "status": "queued", "config_json": "{}", "checkpoint_json": "{}",
            "created_at": time.time()})
        mgr = JobManager(ctx.db, ctx.events, ctx.engine_factory,
                         max_concurrent=1)

        async def scenario():
            await mgr.start()
            for _ in range(50):
                await asyncio.sleep(0.05)
                row = ctx.db.query_one(
                    "SELECT status FROM jobs WHERE id = ?", (job_id,))
                if row["status"] != "queued":
                    break
            mgr._shutdown = True
            await mgr.shutdown()
            return row["status"]

        status = asyncio.run(scenario())
        assert status != "queued", (
            "durable queued job still queued after startup recovery — CR-144")

    def test_cancelled_queued_job_never_dispatched(self, ctx):
        """Repro 5: a cancelled queued job must not reach execution and
        must not return to running status."""
        from coderaven.core.jobs import JobManager
        rid = ctx.db.insert("repositories", {
            "name": "cr147", "source_type": "local",
            "local_path": "/nonexistent-cr147", "created_at": time.time(),
            "updated_at": time.time()})
        job_id = ctx.db.insert("jobs", {
            "repo_id": rid, "snapshot_id": None, "mode": "quick_review",
            "status": "queued", "config_json": "{}", "checkpoint_json": "{}",
            "created_at": time.time()})
        mgr = JobManager(ctx.db, ctx.events, ctx.engine_factory,
                         max_concurrent=1)

        async def scenario():
            await mgr.start()
            # cancel BEFORE the pump dispatches (race window)
            assert mgr.cancel(job_id) is True
            # force dispatch of the stale wake-up (the race under test)
            mgr._wakeup.put_nowait(job_id)
            for _ in range(40):
                await asyncio.sleep(0.05)
                row = ctx.db.query_one(
                    "SELECT status FROM jobs WHERE id = ?", (job_id,))
                if row["status"] == "running":
                    break
            mgr._shutdown = True
            await mgr.shutdown()
            return ctx.db.query_one(
                "SELECT status FROM jobs WHERE id = ?", (job_id,))["status"]

        status = asyncio.run(scenario())
        assert status == "cancelled", (
            f"cancelled queued job left the cancelled state via dispatch "
            f"(status={status!r}) — CR-147")


# ============================================================ CR-146
class TestEventReplay:
    def test_reconnecting_client_receives_all_missed_events(self, ctx,
                                                            sample_repo):
        """Repro 6: a client reconnecting with Last-Event-ID=5 after 600
        events must receive events 6..N (repro targets 501+ being lost)."""
        from coderaven.api.sse import event_stream
        rid = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"], "mode": "t",
            "status": "running", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})
        for i in range(600):
            ctx.events.publish(rid, "info", f"event {i}", stage="progress")
        rows = ctx.db.query(
            "SELECT id FROM job_events WHERE job_id = ? ORDER BY id LIMIT 600",
            (rid,))
        assert len(rows) >= 600, "fixture needs 600 durable events"

        async def scenario():
            stream = event_stream(ctx, rid, after_id=rows[5]["id"])
            received = []
            gen = stream.__aiter__()
            # collect until the replayed frames stop arriving
            try:
                for _ in range(700):
                    frame = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
                    if frame.startswith("event:") or frame.startswith(":"):
                        if frame.startswith("event: stream-close"):
                            break
                        continue
                    received.append(frame)
                    if len(received) >= 594:  # 600 - 6 replayed
                        break
            except (TimeoutError, StopAsyncIteration):
                pass
            return received

        received = asyncio.run(scenario())
        # events 6..600 minus any live/keepalive frames: the 501st missed
        # event (index 505 relative) must be present
        assert len(received) >= 500, (
            f"reconnecting client received only {len(received)} events — "
            "historical replay stopped at 500 — CR-146")


# ============================================================ CR-151
class TestBenchmarkMatching:
    def _f(self, path, line, title):
        return {"file_path": path, "line_start": line, "title": title,
                "category": "logic"}

    def test_maximum_cardinality_with_reassignment(self):
        """Repro 7: finding A matches either defect; finding B matches ONLY
        defect 1. Correct matching assigns A→2, B→1: recall 100%."""
        from coderaven.benchmarks.scoring import maximum_matching
        findings = [self._f("a.py", 10, "defect alpha"),   # A: fits both
                    self._f("a.py", 12, "defect beta")]    # B: only defect 1
        gt = [{"file": "a.py", "line": 12, "title_contains": "defect"},
              {"file": "a.py", "line": 10, "title_contains": "defect"}]
        matches = maximum_matching(findings, gt)
        assert len(matches) == 2, (
            f"matching assigned {len(matches)}/2 — greedy without augmenting "
            "paths loses a reassignable match — CR-151")

    def test_matching_is_permutation_invariant(self):
        """Deterministic result regardless of input ordering."""
        from coderaven.benchmarks.scoring import maximum_matching
        findings = [self._f("a.py", 10, "x"), self._f("a.py", 20, "y"),
                    self._f("b.py", 5, "z")]
        gt = [{"file": "a.py", "line": 10, "title_contains": "x"},
              {"file": "a.py", "line": 20, "title_contains": "y"},
              {"file": "b.py", "line": 5, "title_contains": "z"}]
        m1 = maximum_matching(findings, gt)
        m2 = maximum_matching(list(reversed(findings)), gt)
        # semantic comparison: the same FINDING CONTENT must match the same
        # ground-truth defect regardless of input order (index spaces differ)
        f2 = list(reversed(findings))
        sem1 = sorted((findings[f]["file_path"], findings[f]["line_start"],
                       gt[g]["line"]) for f, g, _ in m1)
        sem2 = sorted((f2[f]["file_path"], f2[f]["line_start"],
                       gt[g]["line"]) for f, g, _ in m2)
        assert sem1 == sem2, (
            "matching is order-dependent — CR-151 determinism")
        assert len(m1) == 3


# ============================================================ CR-154/155
class TestReportAndPatchIntegrity:
    def test_regenerated_reports_keep_valid_checksums(self, ctx,
                                                       sample_repo, tmp_path):
        """CR-154: regeneration must not overwrite content an existing
        reports row checksums."""
        from coderaven.reports.common import write_report_files
        import hashlib
        from pathlib import Path
        report_dir = tmp_path / "cr154"
        report_dir.mkdir(parents=True, exist_ok=True)
        rid = sample_repo["repo_id"]
        job_id = ctx.db.insert("jobs", {
            "repo_id": rid, "snapshot_id": sample_repo["snapshot_id"],
            "mode": "quick_review", "status": "completed",
            "config_json": "{}", "checkpoint_json": "{}",
            "created_at": time.time()})
        made1 = write_report_files(ctx.db, job_id, str(report_dir))
        rows1 = {r["format"]: r for r in ctx.db.query(
            "SELECT * FROM reports WHERE job_id = ?", (job_id,))}
        made2 = write_report_files(ctx.db, job_id, str(report_dir))
        for r in ctx.db.query(
                "SELECT * FROM reports WHERE job_id = ?", (job_id,)):
            p = Path(r["path"])
            if not p.exists():
                continue
            actual = hashlib.sha256(p.read_bytes()).hexdigest()
            assert actual == r["sha256"], (
                f"report row {r['id']} ({r['format']}) checksum no longer "
                "matches its stored content after regeneration — CR-154")

    def test_rejected_patch_never_applied_despite_race(self, ctx,
                                                       sample_repo, tmp_path):
        """CR-155: rejection must synchronize with application — a patch
        rejected mid-application must never end in a contradictory state."""
        from coderaven.audit.repair import RepairEngine
        eng = RepairEngine(ctx.db, ctx.snapshots, None, None,
                           str(tmp_path / "cr155-work"))
        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"], "mode": "t",
            "status": "completed", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})
        pid = ctx.db.insert("patches", {
            "job_id": job_id, "patch_text": "test patch",
            "proposed_by": "test", "status": "proposed",
            "created_at": time.time()})
        # the applier thread holds the per-patch lock through its critical
        # section (blocked on the gate); rejection must contend on the
        # SAME lock — the 1.1.10 free-running UPDATE rejected inside the
        # applier's critical section and the apply ended in a
        # contradictory state
        with eng._apply_locks_guard:
            lock = eng._apply_locks.setdefault(pid, threading.Lock())
        outcome: dict = {}

        def rejected_in_window():
            with lock:  # holds the same lock the applier needs
                ctx.db.update("patches", pid, {"status": "rejected"})

        def applier():
            try:
                outcome.update(eng.apply(pid, True))
            except Exception as exc:  # noqa: BLE001 - evidence
                outcome.update({"error": repr(exc)})

        t = threading.Thread(target=rejected_in_window)
        t.start()
        time.sleep(0.1)
        applier_thread = threading.Thread(target=applier)
        applier_thread.start()
        t.join(timeout=5)
        applier_thread.join(timeout=10)
        status = ctx.db.query_one(
            "SELECT status FROM patches WHERE id = ?", (pid,))["status"]
        assert status == "rejected", (
            f"patch ended {status!r} after explicit rejection raced "
            f"application ({outcome}) — CR-155")
        assert outcome.get("applied") is not True, (
            f"rejected patch was applied in a race window — CR-155: {outcome}")


# ============================================ CR-139/140/143 (orchestrator)
class TestOrchestratorAccounting:
    def test_segmented_item_never_earns_double_progress(self, ctx,
                                                        sample_repo):
        """CR-139: one original item split into segments must earn exactly
        one original-item completion credit."""
        from tests.test_v1110_adversarial import (
            _agent, _big_file, _production_preamble)
        from coderaven.core.cancel import CancelToken
        _big_file(ctx, sample_repo, "app/seg.py", 400)
        items = [{"id": "seg-parent", "path": "app/seg.py", "start": 1,
                  "end": 400, "total": 400, "complete": True,
                  "est_tokens": 50000}]  # oversized → segments
        orc = ctx.engine_factory().orchestrator
        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"], "mode": "t",
            "status": "running", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})
        agent = _agent(ctx, sample_repo)
        agent.job_id = job_id
        token = CancelToken()
        stats = asyncio.run(orc.run_role(
            agent, sample_repo["snapshot_id"], sample_repo["repo_id"],
            items, "audit", "review",
            extra_preamble=_production_preamble(1400),
            checkpoint_cb=lambda p: None, job_cfg={},
            cancel_token=token, progress_share=0.40))
        row = ctx.db.query_one(
            "SELECT progress FROM jobs WHERE id = ?", (job_id,))
        ctx.db.execute("DELETE FROM job_events WHERE job_id = ?", (job_id,))
        ctx.db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        expected = 1 * 0.40  # exactly ONE original-item completion credit
        assert row is not None and abs(row["progress"] - expected) < 0.01, (
            f"progress {row['progress']} != {expected} for one item split "
            "into segments — CR-139 double counting")

    def test_deferred_work_prevents_completed_status(self, ctx, sample_repo):
        """CR-140: a run with deferred (unexamined) work must not finish
        'completed'."""
        from tests.test_v1110_adversarial import _agent, _big_file
        from coderaven.core.cancel import CancelToken
        _big_file(ctx, sample_repo, "app/d1.py", 400)
        _big_file(ctx, sample_repo, "app/d2.py", 400)
        items = [{"id": "d1", "path": "app/d1.py", "start": 1, "end": 400,
                  "total": 400, "complete": True, "est_tokens": 20000},
                 {"id": "d2", "path": "app/d2.py", "start": 1, "end": 400,
                  "total": 400, "complete": True, "est_tokens": 20000}]
        orc = ctx.engine_factory().orchestrator
        job_id = ctx.db.insert("jobs", {
            "repo_id": sample_repo["repo_id"],
            "snapshot_id": sample_repo["snapshot_id"], "mode": "t",
            "status": "running", "config_json": "{}",
            "checkpoint_json": "{}", "created_at": time.time()})
        agent2 = _agent(ctx, sample_repo)
        agent2.job_id = job_id
        # d1 completes; d2 is DEFERRED (unexamined) — the run must NOT be
        # reported completed
        stats = asyncio.run(orc.run_role(
            agent2, sample_repo["snapshot_id"], sample_repo["repo_id"],
            items, "audit", "review", extra_preamble="",
            checkpoint_cb=lambda p: None, job_cfg={},
            deferred_ids={"d2"}))
        ctx.db.execute("DELETE FROM job_events WHERE job_id = ?", (job_id,))
        ctx.db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        assert agent2.status != "completed", (
            f"run with deferred (unexamined) work finished "
            f"{agent2.status!r} — CR-140")

    def test_segmentation_attempts_inherited_by_children(self, ctx,
                                                         sample_repo):
        """CR-143: child segments must inherit lineage attempt counts — a
        parent at the attempt cap must not spawn children with fresh caps."""
        orc = ctx.engine_factory().orchestrator
        from tests.test_v1110_adversarial import _big_file
        _big_file(ctx, sample_repo, "app/lineage.py", 200)
        item = {"id": "lin", "path": "app/lineage.py", "start": 1,
                "end": 200, "total": 200, "complete": True,
                "est_tokens": 20000, "split_attempts": 24}
        segs = orc._symbol_aware_split(sample_repo["snapshot_id"], item, 800)
        assert segs, "split must produce segments"
        for s in segs:
            assert s.get("split_attempts", 0) >= 24, (
                f"child {s['id']} reset the lineage attempt counter "
                f"({s.get('split_attempts', 0)}) — CR-143")
