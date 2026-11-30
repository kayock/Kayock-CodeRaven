"""SSE stream generator with Last-Event-ID replay and keep-alives."""
from __future__ import annotations

import asyncio
import json
import logging

from coderaven.core.events import EventBus, sse_format

log = logging.getLogger("coderaven.sse")

KEEPALIVE_SEC = 15


async def event_stream(ctx, job_id: int, after_id: int):
    """Yield SSE frames for a job; replays events after after_id first."""
    bus: EventBus = ctx.events
    queue = bus.subscribe(job_id)
    try:
        # replay persisted events the client missed
        for event in bus.replay(job_id, after_id):
            yield sse_format(event)
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=KEEPALIVE_SEC)
                if event.get("id", 0) <= after_id:
                    continue
                after_id = max(after_id, event.get("id", 0))
                yield sse_format(event)
                if event.get("stage") in ("done", "failed", "cancelled", "paused"):
                    # terminal stages end the stream; client can reconnect
                    yield "event: stream-close\ndata: {}\n\n"
                    return
            except TimeoutError:
                yield ": keepalive\n\n"
    except asyncio.CancelledError:
        return
    finally:
        bus.unsubscribe(job_id, queue)


def _json_safe(event: dict) -> str:
    return json.dumps(event, default=str)
