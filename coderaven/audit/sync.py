"""CR-130: production-safe synchronous job execution. The benchmark and
ablation paths use THIS module — production qualification must never
import test-suite helpers (tests/conftest.py)."""
from __future__ import annotations

import asyncio
import time


def run_job_sync(ctx, job_id: int, timeout: float = 300.0) -> dict:
    """Run one audit job to completion synchronously through the REAL job
    lifecycle (queue start -> engine.run_job -> shutdown). Raises on
    unknown jobs; returns the durable job row."""
    row = ctx.db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    if not row:
        raise ValueError(f"job {job_id} does not exist")

    async def _run() -> None:
        started = time.time()
        await ctx.job_manager.start()
        try:
            engine = ctx.engine_factory()
            await asyncio.wait_for(engine.run_job(job_id), timeout=timeout)
        finally:
            await ctx.job_manager.shutdown()
        if time.time() - started > timeout:
            raise TimeoutError(f"job {job_id} exceeded {timeout}s")

    asyncio.run(_run())
    row = ctx.db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    if row is None:
        raise RuntimeError(f"job {job_id} vanished during execution")
    return dict(row)
