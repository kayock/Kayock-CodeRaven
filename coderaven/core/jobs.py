"""Persistent, resumable job orchestration.

Jobs run as asyncio tasks with staged checkpoints persisted in the database.
Pause finishes the current stage, saves the checkpoint and yields. Resume
continues from the checkpoint. Cancel is cooperative and propagates into
inference calls. On server startup, jobs left 'running' by a crash are
re-queued and resumed from their last checkpoint automatically.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from coderaven.core.events import EventBus

if TYPE_CHECKING:
    from coderaven.audit.engine import AuditEngine

log = logging.getLogger("coderaven.jobs")


@contextmanager
def scheduler_ownership(database_path):
    """One running application scheduler per local SQLite database.

    The OS releases the lock on process exit, including abrupt termination.
    Keep the lock file in place so all starters contend on the same inode.
    """
    path = Path(database_path).resolve()
    lock_path = path.with_name(path.name + ".scheduler.lock")
    with lock_path.open("a+b") as lock:
        try:
            if sys.platform == "win32":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError) as exc:
            raise RuntimeError("a scheduler already owns this database") from exc
        yield


class JobManager:
    """Owns running audit tasks. Throttles concurrency via a worker queue."""

    def __init__(self, db, events: EventBus, engine_factory: Callable[[], AuditEngine],
                 max_concurrent: int = 2):
        self.db = db
        self.events = events
        self.engine_factory = engine_factory
        self.max_concurrent = max(1, int(max_concurrent))
        self._tasks: dict[int, asyncio.Task] = {}
        self._sem = asyncio.Semaphore(self.max_concurrent)
        self._shutdown = False
        self._wakeup: asyncio.Queue = asyncio.Queue()

    # ------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        self._shutdown = False
        requeued = self._recover()
        # asyncio primitives bind to the running loop; recreate them so the
        # manager can be (re)started safely, including across test loops.
        self._wakeup: asyncio.Queue = asyncio.Queue()
        self._sem = asyncio.Semaphore(self.max_concurrent)
        self._pump_task = asyncio.create_task(self._pump(), name="coderaven-job-pump")
        # CR-127: schedule the re-queued jobs — re-queuing the row without
        # waking the pump left interrupted audits dead on arrival
        for _jid in requeued:
            self._wakeup.put_nowait(_jid)
            log.info("recovery: job %s scheduled for resume", _jid)

    def _recover(self) -> list[int]:
        """Requeue interrupted jobs. Returns the re-queued job ids so
        start() can actually SCHEDULE them (CR-127: 1.1.9 re-queued the
        rows but never woke the pump — the audit sat 'queued' forever and
        resume/retry/recover all refused it).

        IR-019 (1.1.17): a row recovered from 'running' becomes 'queued'
        BEFORE the queued sweep runs, so it used to appear TWICE in the
        schedule list — the pump dispatched it twice and two engine runs
        executed concurrently for one job (reproduced). The schedule is
        now deduplicated by job id: each job is scheduled exactly once."""
        requeued: list[int] = []
        scheduled: set[int] = set()
        cancelling = self.db.query(
            "SELECT id, stage FROM jobs WHERE status = 'cancelling'")
        for row in cancelling:
            self.db.update("jobs", row["id"], {
                "status": "cancelled", "pause_requested": 0, "finished_at": time.time(),
            })
            self.events.publish(row["id"], "warning",
                                "server restarted while cancellation was in "
                                "progress; job marked cancelled (history preserved, "
                                "not re-queued)",
                                stage="recovery")
        rows = self.db.query("SELECT id, status, stage FROM jobs WHERE status = 'running'")
        for row in rows:
            self.db.update("jobs", row["id"], {"status": "queued", "error": None})
            scheduled.add(row["id"])
            requeued.append(row["id"])
            self.events.publish(row["id"], "warning",
                                f"server restarted during stage '{row['stage']}'; job re-queued "
                                f"and will resume from its last checkpoint",
                                stage="recovery")
        # CR-144: durable QUEUED jobs stranded by a restart are dispatched
        # too (1.1.10 only recovered 'running' rows) — eligible means not
        # cancel-requested and not already live; the pump + semaphore
        # enforce the configured concurrency without duplicate scheduling
        queued = self.db.query(
            "SELECT id FROM jobs WHERE status = 'queued' AND "
            "COALESCE(cancel_requested, 0) = 0 ORDER BY id")
        for row in queued:
            if row["id"] in scheduled:
                continue  # IR-019: already scheduled once from 'running'
            scheduled.add(row["id"])
            requeued.append(row["id"])
            self.events.publish(row["id"], "info",
                                "job was queued when the server restarted; "
                                "dispatched by startup recovery",
                                stage="recovery")
        log.info("recovery: %d interrupted job(s) re-queued, %d cancellation(s) finalized",
                 len(rows), len(cancelling))
        return requeued

    async def shutdown(self) -> None:
        self._shutdown = True
        for job_id, task in list(self._tasks.items()):
            if not task.done():
                self.cancel(job_id)
        for _job_id, task in list(self._tasks.items()):
            try:
                await asyncio.wait_for(task, timeout=10)
            except (TimeoutError, asyncio.CancelledError):
                task.cancel()
        self._tasks.clear()
        pump = getattr(self, "_pump_task", None)
        if pump is not None and not pump.done():
            pump.cancel()
            try:
                await pump
            except (asyncio.CancelledError, RuntimeError):
                pass

    async def _pump(self) -> None:
        while not self._shutdown:
            try:
                job_id = await self._wakeup.get()
                if job_id is None:
                    continue
                # IR-021 (1.1.17): dispatch is IDEMPOTENT per job id — a
                # duplicate wakeup must never start a second engine run
                # for a job that is already executing (the overwrite left
                # one live task untracked: invisible to shutdown/cancel).
                existing = self._tasks.get(job_id)
                if existing is not None and not existing.done():
                    continue
                await self._sem.acquire()
                if self._shutdown:
                    self._sem.release()
                    continue
                task = asyncio.create_task(self._run_wrapped(job_id), name=f"coderaven-job-{job_id}")
                self._tasks[job_id] = task
            except asyncio.CancelledError:
                return

    async def _run_wrapped(self, job_id: int) -> None:
        # IR-020 (1.1.17): EVERY failure path — including engine
        # INITIALIZATION, which used to raise outside the try/finally —
        # must release the worker slot and finalize the job row. A raising
        # factory permanently consumed capacity: after max_concurrent
        # failures the pump never dispatched again (reproduced: 2 init
        # failures on capacity 2 left 0/3 jobs run, semaphore 0/3).
        try:
            try:
                engine = self.engine_factory()
            except Exception as exc:
                log.exception("job %s: engine initialization failed", job_id)
                self.db.update("jobs", job_id,
                               {"status": "failed",
                                "error": f"engine init failed: "
                                         f"{type(exc).__name__}: {exc}",
                                "finished_at": time.time()})
                self.events.publish(job_id, "error",
                                    f"engine initialization failed: "
                                    f"{type(exc).__name__}: {exc}",
                                    stage="failed")
                return
            try:
                await engine.run_job(job_id)
            except asyncio.CancelledError:
                self.db.update("jobs", job_id, {"status": "cancelled", "pause_requested": 0, "finished_at": time.time()})
                self.events.publish(job_id, "warning", "job cancelled", stage="cancelled")
            except Exception as exc:
                log.exception("job %s failed", job_id)
                self.db.update("jobs", job_id, {"status": "failed", "error": f"{type(exc).__name__}: {exc}",
                                                "finished_at": time.time()})
                self.events.publish(job_id, "error", f"job failed: {type(exc).__name__}: {exc}",
                                    stage="failed")
        finally:
            self._tasks.pop(job_id, None)
            self._sem.release()

    # ------------------------------------------------------------- controls
    def enqueue(self, job_id: int) -> None:
        self.db.update("jobs", job_id, {"status": "queued"})
        self._wakeup.put_nowait(job_id)

    def running_ids(self) -> list[int]:
        return [jid for jid, t in self._tasks.items() if not t.done()]

    def pause(self, job_id: int) -> bool:
        changed = self.db.execute_rowcount(
            "UPDATE jobs SET pause_requested = 1 WHERE id = ? AND status = 'running'",
            (job_id,))
        if not changed:
            return False
        self.events.publish(job_id, "info", "pause requested — remaining stages will wait",
                            stage="pause")
        return True

    def resume(self, job_id: int) -> bool:
        changed = self.db.execute_rowcount(
            "UPDATE jobs SET pause_requested=0, status='queued' WHERE id=? AND status='paused'",
            (job_id,))
        if not changed:
            return False
        self.events.publish(job_id, "info", "job resumed from checkpoint", stage="resume")
        self._wakeup.put_nowait(job_id)
        return True

    def cancel(self, job_id: int) -> bool:
        row = self.db.query_one("SELECT status FROM jobs WHERE id = ?", (job_id,))
        if not row or row["status"] in ("cancelled", "completed", "failed"):
            return False
        task = self._tasks.get(job_id)
        live = task is not None and not task.done()
        finish_now = not live and row["status"] in ("queued", "paused", "cancelling")
        if finish_now:
            changed = self.db.execute_rowcount(
                "UPDATE jobs SET cancel_requested=1, pause_requested=0, "
                "status='cancelled', finished_at=? WHERE id=? AND status=?",
                (time.time(), job_id, row["status"]))
        else:
            changed = self.db.execute_rowcount(
                "UPDATE jobs SET cancel_requested=1, pause_requested=0, "
                "status='cancelling' WHERE id=? AND status=?",
                (job_id, row["status"]))
        if not changed:
            return False
        self.events.publish(
            job_id, "warning", "job cancelled" if finish_now else "cancellation requested",
            stage="cancelled" if finish_now else "cancel")
        if live:
            task.get_loop().call_soon_threadsafe(task.cancel)
        return True

    # stages that must re-run when unprocessed AI work is recovered; the
    # stages BEFORE ai_analysis (prepare/static_analysis/tests) are kept —
    # analyzer findings are unchanged by inference failures
    RECOVERY_STAGES = ("ai_analysis", "verification", "historical", "dedup",
                       "coverage_finalize", "knowledge_update", "compare",
                       "qualification", "summarize")

    @staticmethod
    def remaining_work_items(checkpoint: dict) -> int:
        """CR-C: count durable work items that are not completed — pending
        (budget-stopped) and failed alike are recoverable work. Items may be
        stored as dicts ({"id": ...}) or plain id strings; completed lists
        hold item ids."""
        ai_work = (checkpoint.get("stage_data") or {}).get("ai_work") or {}
        remaining = 0
        for _role, state in ai_work.items():
            items = state.get("items") or []
            completed = set(str(c) for c in (state.get("completed") or []))
            deferred = set(str(d) for d in (state.get("deferred") or []))
            ids = {str(i.get("id") if isinstance(i, dict) else i) for i in items}
            # CR-136: deferred items stay deferred by design (infeasible for
            # the request budget) — counting them as "will run" manufactured
            # an expectation recovery cannot fulfil
            remaining += len(ids - completed - deferred)
        return remaining

    def recover(self, job_id: int) -> bool:
        """CR-C: recovery of an INCOMPLETE terminal audit (completed with
        pending work, failed, or cancelled mid-queue). Distinct from
        ``resume`` (a paused running job) and from a new audit: the SAME job
        row, snapshot and effective configuration continue; completed items,
        findings, verification records and token accounting are preserved;
        only unprocessed work re-runs, and post-AI stages re-run to fold the
        new findings in. Duplicate execution is prevented by the durable
        work queue (completed items are never re-run), and duplicate
        findings by the re-run dedup stage."""
        row = self.db.query_one(
            "SELECT id, status, checkpoint_json FROM jobs WHERE id = ?", (job_id,))
        if not row or row["status"] not in ("completed", "failed", "cancelled"):
            return False
        if job_id in self.running_ids():
            return False
        try:
            checkpoint = json.loads(row["checkpoint_json"] or "{}")
        except ValueError:
            checkpoint = {}
        remaining = self.remaining_work_items(checkpoint)
        deferred_count = sum(
            len((state or {}).get("deferred") or [])
            for state in ((checkpoint.get("stage_data") or {})
                          .get("ai_work") or {}).values())
        if remaining == 0:
            self.events.publish(
                job_id, "info",
                "recovery refused: no unprocessed work remains — completed "
                "batches and findings are already final; launch a NEW audit "
                "for additional scope",
                stage="recovery")
            return False
        stages = checkpoint.get("completed_stages") or []
        checkpoint["completed_stages"] = [s for s in stages
                                          if s not in self.RECOVERY_STAGES]
        stage_data = checkpoint.setdefault("stage_data", {})
        for s in self.RECOVERY_STAGES:
            if s in stage_data and s != "ai_analysis":
                stage_data.pop(s, None)
        self.db.update("jobs", job_id, {
            "status": "queued", "error": None, "cancel_requested": 0,
            "pause_requested": 0, "finished_at": None,
            "checkpoint_json": json.dumps(checkpoint, default=str),
        })
        self.events.publish(
            job_id, "info",
            f"incomplete-audit recovery: re-queueing {remaining} unprocessed "
            "work item(s) — completed batches, findings, verification "
            "records and token accounting are preserved"
            + (f"; {deferred_count} item(s) remain deferred (infeasible for "
               "the request budget — disclosed, not counted)"
               if deferred_count else ""),
            stage="recovery",
            data={"remaining_items": remaining,
                  "deferred_items": deferred_count})
        self._wakeup.put_nowait(job_id)
        return True

    def retry(self, job_id: int) -> bool:
        row = self.db.query_one("SELECT status FROM jobs WHERE id = ?", (job_id,))
        if not row or row["status"] not in ("failed", "cancelled"):
            return False
        self.db.update("jobs", job_id, {
            "status": "queued", "error": None, "cancel_requested": 0,
            "pause_requested": 0, "finished_at": None,
        })
        self.events.publish(job_id, "info", "job re-queued (retry) — completed stages are skipped via checkpoint",
                            stage="retry")
        self._wakeup.put_nowait(job_id)
        return True
