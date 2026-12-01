"""Persistent, resumable job orchestration.

Jobs run as asyncio tasks with staged checkpoints persisted in the database.
Pause finishes the current stage, saves the checkpoint and yields. Resume
continues from the checkpoint. Cancel is cooperative and propagates into
inference calls. On server startup, jobs left 'running' by a crash are
re-queued and resumed from their last checkpoint automatically.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from coderaven.core.events import EventBus

if TYPE_CHECKING:
    from coderaven.audit.engine import AuditEngine

log = logging.getLogger("coderaven.jobs")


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
        self._recover()
        # asyncio primitives bind to the running loop; recreate them so the
        # manager can be (re)started safely, including across test loops.
        self._wakeup: asyncio.Queue = asyncio.Queue()
        self._sem = asyncio.Semaphore(self.max_concurrent)
        self._pump_task = asyncio.create_task(self._pump(), name="coderaven-job-pump")

    def _recover(self) -> None:
        cancelling = self.db.query(
            "SELECT id, stage FROM jobs WHERE status = 'cancelling'")
        for row in cancelling:
            self.db.update("jobs", row["id"], {
                "status": "cancelled", "finished_at": time.time(),
            })
            self.events.publish(row["id"], "warning",
                                "server restarted while cancellation was in "
                                "progress; job marked cancelled (history preserved, "
                                "not re-queued)",
                                stage="recovery")
        rows = self.db.query("SELECT id, status, stage FROM jobs WHERE status = 'running'")
        for row in rows:
            self.db.update("jobs", row["id"], {"status": "queued", "error": None})
            self.events.publish(row["id"], "warning",
                                f"server restarted during stage '{row['stage']}'; job re-queued "
                                f"and will resume from its last checkpoint",
                                stage="recovery")
        log.info("recovery: %d interrupted job(s) re-queued, %d cancellation(s) finalized",
                 len(rows), len(cancelling))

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
                await self._sem.acquire()
                if self._shutdown:
                    self._sem.release()
                    continue
                task = asyncio.create_task(self._run_wrapped(job_id), name=f"coderaven-job-{job_id}")
                self._tasks[job_id] = task
            except asyncio.CancelledError:
                return

    async def _run_wrapped(self, job_id: int) -> None:
        engine = self.engine_factory()
        try:
            await engine.run_job(job_id)
        except asyncio.CancelledError:
            self.db.update("jobs", job_id, {"status": "cancelled", "finished_at": time.time()})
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
        row = self.db.query_one("SELECT status FROM jobs WHERE id = ?", (job_id,))
        if not row or row["status"] != "running":
            return False
        self.db.update("jobs", job_id, {"pause_requested": 1})
        self.events.publish(job_id, "info", "pause requested — job will pause after the current stage",
                            stage="pause")
        return True

    def resume(self, job_id: int) -> bool:
        row = self.db.query_one("SELECT status FROM jobs WHERE id = ?", (job_id,))
        if not row or row["status"] != "paused":
            return False
        self.db.update("jobs", job_id, {"pause_requested": 0, "status": "queued"})
        self.events.publish(job_id, "info", "job resumed from checkpoint", stage="resume")
        self._wakeup.put_nowait(job_id)
        return True

    def cancel(self, job_id: int) -> bool:
        row = self.db.query_one("SELECT status FROM jobs WHERE id = ?", (job_id,))
        if not row or row["status"] in ("cancelled", "completed", "failed"):
            return False
        task = self._tasks.get(job_id)
        live = task is not None and not task.done()
        if row["status"] in ("queued", "paused") and not live:
            self.db.update("jobs", job_id, {
                "cancel_requested": 1, "status": "cancelled",
                "finished_at": time.time(),
            })
            self.events.publish(job_id, "warning",
                                "job cancelled before execution (history preserved)",
                                stage="cancelled")
            return True
        self.db.update("jobs", job_id, {"cancel_requested": 1, "status": "cancelling"})
        self.events.publish(job_id, "warning", "cancellation requested", stage="cancel")
        if live:
            task.cancel()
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
