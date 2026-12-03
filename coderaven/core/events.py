"""In-process SSE event bus with durable replay.

Every job event is persisted to ``job_events`` first, then fanned out to
subscribers. Reconnecting clients replay missed events using Last-Event-ID.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from coderaven.db.database import Database

log = logging.getLogger("coderaven.events")


class EventBus:
    def __init__(self, db: Database, max_queue: int = 2000):
        self._db = db
        self._subscribers: dict[int, set[asyncio.Queue]] = {}
        self._global: set[asyncio.Queue] = set()
        self._max_queue = max_queue
        self._counter = 0
        # IR-036 (1.1.17): overflow must never be silent — every dropped
        # live delivery is counted per subscriber queue (the queue object
        # itself carries _crv_dropped, read by the SSE stream to trigger a
        # DB replay of the gap) and globally on the bus.
        self.dropped_events = 0

    # ------------------------------------------------------------------ emit
    def publish(self, job_id: int | None, level: str, message: str, *,
                stage: str | None = None, agent: str | None = None,
                data: dict | None = None) -> int:
        """Persist an event and wake subscribers. Thread-safe (sync) core;
        loop wakeups are scheduled safely from any thread. Events without a
        job (system/user actions) broadcast live only — there is no job to
        replay them from."""
        row_id = 0
        if job_id is not None:
            try:
                row_id = self._db.insert("job_events", {
                    "job_id": job_id,
                    "ts": time.time(),
                    "level": level,
                    "stage": stage,
                    "agent": agent,
                    "message": message[:4000],
                    "data_json": json.dumps(data, default=str) if data else None,
                })
            except Exception:
                # event persistence must never kill a running audit (whole-source
                # audit fix: FK edge cases surface as lost events, not crashes)
                log.debug("event persistence failed for job %s", job_id, exc_info=True)
        event = {
            "id": row_id, "job_id": job_id, "ts": time.time(), "level": level,
            "stage": stage, "agent": agent, "message": message,
            "data": data or {},
        }
        self._dispatch(job_id, event)
        return row_id

    def _dispatch(self, job_id: int | None, event: dict) -> None:
        targets: list[asyncio.Queue] = list(self._global)
        if job_id is not None:
            targets.extend(self._subscribers.get(job_id, ()))
        for q in targets:
            self._offer(q, event)

    def _offer(self, q: asyncio.Queue, event: dict) -> None:
        try:
            loop = q._loop if hasattr(q, "_loop") else asyncio.get_event_loop()
        except RuntimeError:
            loop = None
        if loop and loop.is_running():
            loop.call_soon_threadsafe(self._put_nowait, q, event)
        else:
            self._put_nowait(q, event)

    def _put_nowait(self, q: asyncio.Queue, event: dict) -> None:
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            # IR-036 (1.1.17): the drop is RECORDED on the queue object so
            # the SSE stream can detect the gap and replay the missing
            # durable events from the database — 1.1.16 dropped silently
            # and the live stream never learned an event was missing.
            try:
                q._crv_dropped = getattr(q, "_crv_dropped", 0) + 1
            except Exception:
                pass
            self.dropped_events += 1
            log.debug("subscriber queue overflow: dropped event %s "
                      "(queue total %d)", event.get("id"),
                      getattr(q, "_crv_dropped", 0))

    # ------------------------------------------------------------ subscribing
    def subscribe(self, job_id: int | None) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=self._max_queue)
        if job_id is None:
            self._global.add(q)
        else:
            self._subscribers.setdefault(job_id, set()).add(q)
        return q

    def unsubscribe(self, job_id: int | None, q: asyncio.Queue) -> None:
        if job_id is None:
            self._global.discard(q)
        else:
            self._subscribers.get(job_id, set()).discard(q)
            if not self._subscribers.get(job_id):
                self._subscribers.pop(job_id, None)

    def replay(self, job_id: int, after_id: int = 0, limit: int = 500) -> list[dict]:
        rows = self._db.query(
            "SELECT * FROM job_events WHERE job_id = ? AND id > ? ORDER BY id LIMIT ?",
            (job_id, after_id, limit),
        )
        events = []
        for r in rows:
            events.append({
                "id": r["id"], "job_id": job_id, "ts": r["ts"], "level": r["level"],
                "stage": r["stage"], "agent": r["agent"], "message": r["message"],
                "data": json.loads(r["data_json"]) if r["data_json"] else {},
            })
        return events


def sse_format(event: dict) -> str:
    payload = json.dumps(event, default=str)
    return f"id: {event.get('id', '')}\nevent: audit\ndata: {payload}\n\n"
