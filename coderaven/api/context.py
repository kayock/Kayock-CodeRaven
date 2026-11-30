"""Application context: shared services built once at startup."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from coderaven.config import Config, load_config
from coderaven.core.cache import ResultCache
from coderaven.core.events import EventBus
from coderaven.core.logging_setup import setup_logging
from coderaven.db.database import Database
from coderaven.repo.snapshot import SnapshotService

log = logging.getLogger("coderaven.app")


@dataclass
class AppContext:
    config: Config
    db: Database
    events: EventBus
    snapshots: SnapshotService
    cache: ResultCache
    started_at: float = field(default_factory=time.time)
    manager: object | None = None
    job_manager: object | None = None
    test_runner: object | None = None
    github: object | None = None
    repair: object | None = None

    def engine_factory(self):
        """Build a fresh AuditEngine bound to this context (called per job run)."""
        from coderaven.audit.engine import AuditEngine

        return AuditEngine(self.db, self.config, self.events, self.snapshots,
                           self.manager, self.cache, self.test_runner)


def build_context(config_path: str | None = None) -> AppContext:
    cfg = load_config(config_path)
    cfg.ensure_dirs()
    setup_logging(cfg.server.log_level, str(Path(cfg.data_dir) / "coderaven.log"))
    db = Database(cfg.database.path)
    events = EventBus(db)
    snapshots = SnapshotService(db, cfg.repos_dir, cfg.work_dir,
                                cfg.indexing.exclusions, cfg.indexing.max_file_size,
                                cfg.indexing.max_files, cfg.data_dir)
    cache = ResultCache(cfg.data_dir)
    ctx = AppContext(config=cfg, db=db, events=events, snapshots=snapshots, cache=cache)

    from coderaven.ai.manager import ProviderManager

    ctx.manager = ProviderManager(cfg, db, events)

    from coderaven.testing.runners import TestRunner

    ctx.test_runner = TestRunner(cfg.testing, str(Path(cfg.work_dir) / "snapshots"),
                                 cfg.work_dir, cfg.reports.output_dir, db=db)

    from coderaven.github.client import GitHubClient

    ctx.github = GitHubClient(db, cfg.github)

    from coderaven.audit.repair import RepairEngine

    ctx.repair = RepairEngine(db, snapshots, ctx.manager, events, cfg.work_dir)

    from coderaven.core.jobs import JobManager

    ctx.job_manager = JobManager(db, events, ctx.engine_factory,
                                 max_concurrent=cfg.audit.max_concurrent_jobs)
    return ctx


# Single shared context (FastAPI lifespan manages lifetime)
_CONTEXT: AppContext | None = None
_LOCK = threading.Lock()


def get_context() -> AppContext:
    global _CONTEXT
    with _LOCK:
        if _CONTEXT is None:
            raise RuntimeError("application context not initialized")
        return _CONTEXT


def set_context(ctx: AppContext) -> None:
    global _CONTEXT
    with _LOCK:
        _CONTEXT = ctx


def reset_context() -> None:
    global _CONTEXT
    with _LOCK:
        if _CONTEXT is not None:
            _CONTEXT.db.close()
        _CONTEXT = None
