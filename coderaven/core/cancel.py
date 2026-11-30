"""Cancellation token bridging asyncio tasks and worker threads (CR-008).

The audit engine runs in asyncio while analyzers, tests and inference occupy
worker threads and subprocesses. A boolean snapshot cannot propagate
cancellation into those operations; a CancelToken is continuously observable
from both worlds:

  - ``token.cancelled`` / ``token.check()`` — cheap synchronous poll
  - ``token.thread_event`` — a threading.Event for blocking watchers
    (subprocess supervisors, bounded readers)
  - ``token.wait_async()`` — await inside coroutines
"""
from __future__ import annotations

import asyncio
import threading
from typing import Optional


class CancelledError(RuntimeError):
    """Raised by check() when cancellation was requested."""


class CancelToken:
    def __init__(self, loop: Optional[asyncio.AbstractEventLoop] = None):
        self._cancelled = threading.Event()
        self.thread_event = self._cancelled          # alias for clarity
        self._loop = loop
        self._reason: Optional[str] = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------- control
    def cancel(self, reason: str = "cancelled") -> None:
        with self._lock:
            if not self._cancelled.is_set():
                self._reason = reason
            self._cancelled.set()
        loop = self._loop
        if loop is not None and loop.is_running():
            try:
                loop.call_soon_threadsafe(self._set_async_event)
            except RuntimeError:
                pass

    def _set_async_event(self) -> None:
        if self._async_event is not None:
            self._async_event.set()

    # ------------------------------------------------------------- queries
    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    @property
    def reason(self) -> Optional[str]:
        with self._lock:
            return self._reason

    def check(self, message: str = "operation cancelled") -> None:
        if self._cancelled.is_set():
            raise CancelledError(f"{message}: {self._reason or 'requested'}")

    def wait(self, timeout: Optional[float] = None) -> bool:
        return self._cancelled.wait(timeout)

    # ------------------------------------------------------------- asyncio
    _async_event: Optional[asyncio.Event] = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Attach the running loop; already-set state is propagated."""
        self._loop = loop
        if self._async_event is None:
            self._async_event = asyncio.Event()
        if self._cancelled.is_set():
            self._async_event.set()

    async def wait_async(self) -> None:
        if self._async_event is None:
            self.bind_loop(asyncio.get_running_loop())
        if self._async_event is None:  # pragma: no cover - bind guarantees it
            raise RuntimeError("cancel token not bound to a loop")
        await self._async_event.wait()


class NullCancelToken(CancelToken):
    """Never-cancelled token for code paths without a job owner."""

    def __init__(self):
        super().__init__()
