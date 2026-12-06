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


# Serialize the database commit and publication of settings within this process.
SETTINGS_LOCK = threading.RLock()
AUDIT_SETTING_TYPES = {
    "max_concurrent_agents": int,
    "max_concurrent_jobs": int,
    "enable_verification": bool,
    "verify_min_severity": str,
}


RESTART_AUDIT_SETTINGS = frozenset({"max_concurrent_agents", "max_concurrent_jobs"})


def read_audit_settings(config, db) -> dict:
    """Read one committed snapshot of the operator's requested settings."""
    values = {name: getattr(config.audit, name) for name in AUDIT_SETTING_TYPES}
    for row in db.query("SELECT key, value FROM settings WHERE key LIKE 'audit.%'"):
        name = row["key"].removeprefix("audit.")
        converter = AUDIT_SETTING_TYPES.get(name)
        text = row["value"]
        try:
            if converter is bool and text.casefold() in {"true", "false"}:
                value = text.casefold() == "true"
            elif converter is int and int(text) >= 1:
                value = int(text)
            elif converter is str and text:
                value = text
            else:
                continue
        except (TypeError, ValueError):
            continue
        values[name] = value

    return values


def load_audit_settings(config, db) -> None:
    """Initialize settings, including pool sizes that take effect at restart."""
    for name, value in read_audit_settings(config, db).items():
        setattr(config.audit, name, value)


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
    load_audit_settings(cfg, db)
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


def current_context() -> AppContext | None:
    """The context installed right now, if any (no side effects)."""
    with _LOCK:
        return _CONTEXT


def restore_context(previous: AppContext | None) -> None:
    """Reinstall ``previous`` without closing anything.

    CR-181: an application shutdown closes ITS OWN database. The global
    slot must then go back to whatever was installed before that lifespan
    started, because leaving the closed context installed makes every
    later ``get_context()`` consumer — an embedded harness, a qualification
    script, a second app instance in the same process — hit a terminal
    ``DatabaseClosedError`` for a handle it never owned.
    """
    global _CONTEXT
    with _LOCK:
        _CONTEXT = previous


def reset_context() -> None:
    global _CONTEXT
    with _LOCK:
        if _CONTEXT is not None:
            _CONTEXT.db.close()
        _CONTEXT = None
