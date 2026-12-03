"""SSE stream generator with Last-Event-ID replay and keep-alives."""
from __future__ import annotations

import asyncio
import json
import logging

from coderaven.core.events import EventBus, sse_format

log = logging.getLogger("coderaven.sse")

KEEPALIVE_SEC = 15


async def event_stream(ctx, job_id: int, after_id: int):
    """Yield SSE frames for a job; replays ALL missed events first.

    CR-146: the 1.1.10 stream replayed only the FIRST 500 persisted events
    before switching to the live queue — a reconnecting client lost every
    event past the 500-line horizon (reproduced: event 501 never
    delivered). Replay is now PAGINATED to completion with a consistent
    cursor, duplicate suppression and terminal-state handling."""
    bus: EventBus = ctx.events
    queue = bus.subscribe(job_id)

    def _current_status() -> str | None:
        # CR-177: termination is decided by the job's CURRENT row, never
        # by which historical events happened to be replayed
        _db = getattr(ctx, "db", None)
        row = _db.query_one(
            "SELECT status FROM jobs WHERE id = ?", (job_id,)) if _db else None
        return row["status"] if row else None

    try:
        cursor = int(after_id or 0)
        # complete paginated replay: drain until a short page.
        # CR-158: terminal DURING REPLAY does NOT close the stream by
        # itself — a historical pause/terminal event can be superseded by
        # later activity (pause → resume → running). The CURRENT job row
        # decides.
        while True:
            page = bus.replay(job_id, cursor, limit=500)
            for event in page:
                eid = int(event.get("id") or 0)
                if eid <= cursor:
                    continue  # duplicate suppression (consistent cursor)
                cursor = eid
                yield sse_format(event)
            if len(page) < 500:
                break
        # CR-177: the CURRENT-STATE termination check runs on EVERY entry
        # path — the 1.1.12 code checked the job row only when a terminal
        # event was part of the REPLAY, so a client reconnecting with the
        # terminal event's own ID (empty replay) entered the live waiting
        # loop forever on an already-completed audit (reproduced). A
        # completed/failed/cancelled audit closes now; a paused audit ends
        # the stream (the client reconnects with Last-Event-ID on resume);
        # a running/queued audit keeps streaming regardless of historical
        # terminal events (recovered execution generations).
        status = _current_status()
        if status in ("completed", "failed", "cancelled", "paused"):
            yield "event: stream-close\ndata: {}\n\n"
            return
        # IR-036 (1.1.17): a subscriber-queue overflow DROPS live
        # deliveries silently at the bus; the queue records each drop and
        # the stream self-heals by replaying the durable gap from its
        # cursor — no event is lost to a connected client just because
        # the queue overflowed.
        drops_seen = getattr(queue, "_crv_dropped", 0)
        while True:
            try:
                event = await asyncio.wait_for(queue.get(),
                                               timeout=KEEPALIVE_SEC)
                now_drops = getattr(queue, "_crv_dropped", 0)
                if now_drops > drops_seen:
                    drops_seen = now_drops
                    while True:
                        page = bus.replay(job_id, cursor, limit=500)
                        for ev in page:
                            eid2 = int(ev.get("id") or 0)
                            if eid2 <= cursor:
                                continue  # duplicate suppression
                            cursor = eid2
                            yield sse_format(ev)
                        if len(page) < 500:
                            break
                    continue
                eid = int(event.get("id") or 0)
                if eid <= cursor:
                    continue  # already replayed
                cursor = max(cursor, eid)
                yield sse_format(event)
                if event.get("stage") in ("done", "failed", "cancelled",
                                          "paused"):
                    # terminal stages end the stream; client can reconnect
                    yield "event: stream-close\ndata: {}\n\n"
                    return
            except TimeoutError:
                # CR-177: the live loop re-checks the CURRENT job state on
                # every keepalive tick — a job that reached a terminal or
                # paused state without its event reaching this queue must
                # not wait forever
                status = _current_status()
                if status in ("completed", "failed", "cancelled", "paused"):
                    yield "event: stream-close\ndata: {}\n\n"
                    return
                yield ": keepalive\n\n"
    except asyncio.CancelledError:
        return
    finally:
        bus.unsubscribe(job_id, queue)


def _json_safe(event: dict) -> str:
    return json.dumps(event, default=str)
