"""System routes: health, status, settings, audit modes, resource monitoring."""
from __future__ import annotations

import platform
import sys
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from coderaven import APP_NAME, __version__
from coderaven.api.context import (
    AUDIT_SETTING_TYPES,
    RESTART_AUDIT_SETTINGS,
    SETTINGS_LOCK,
    get_context,
    read_audit_settings,
)

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/health")
def health():
    ctx = get_context()
    counts = ctx.db.query_one(
        "SELECT (SELECT COUNT(*) FROM repositories) AS repos, "
        "(SELECT COUNT(*) FROM jobs) AS jobs, (SELECT COUNT(*) FROM findings) AS findings")
    return {"status": "ok", "app": APP_NAME, "version": __version__,
            "uptime_sec": round(time.time() - ctx.started_at, 1),
            "counts": dict(counts) if counts else {}}


@router.get("/system/status")
def system_status():
    ctx = get_context()
    import shutil

    total, _used, free = shutil.disk_usage(ctx.config.data_dir)
    running = ctx.job_manager.running_ids() if ctx.job_manager else []
    usage = ctx.db.query_one(
        "SELECT COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS tokens FROM token_usage_log")
    providers = list(ctx.manager.providers.keys()) if ctx.manager else []
    jobs_running = ctx.db.query_one("SELECT COUNT(*) AS n FROM jobs WHERE status = 'running'")
    return {
        "app": APP_NAME, "version": __version__,
        "python": sys.version.split()[0], "platform": platform.platform(),
        "uptime_sec": round(time.time() - ctx.started_at, 1),
        "disk": {"total_gb": round(total / 1e9, 2), "free_gb": round(free / 1e9, 2)},
        "memory": _memory_info(),
        "jobs_running": jobs_running["n"] if jobs_running else 0,
        "active_job_ids": running,
        "providers": providers,
        "tokens_used_total": usage["tokens"] if usage else 0,
        "db_path": ctx.config.database.path,
        "bound_to": f"{ctx.config.server.host}:{ctx.config.server.port}",
    }


def _memory_info() -> dict:
    try:
        import resource

        rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return {"max_rss_mb": round(rss_kb / 1024, 1)}
    except Exception:
        return {}


class SettingsUpdate(BaseModel):
    server_host: str | None = None
    server_port: int | None = None
    max_concurrent_agents: int | None = None
    max_concurrent_jobs: int | None = None
    enable_verification: bool | None = None
    verify_min_severity: str | None = None
    testing_sandbox: str | None = None
    testing_allow_network: bool | None = None


@router.get("/settings")
def get_settings():
    ctx = get_context()
    cfg = ctx.config
    with SETTINGS_LOCK:
        audit = read_audit_settings(cfg, ctx.db)
    return {
        "server": {"host": cfg.server.host, "port": cfg.server.port,
                   "note": "localhost binding is the safe default; see docs/SECURITY.md before exposing"},
        "audit": audit,
        "effective_audit_concurrency": {
            name: getattr(cfg.audit, name) for name in sorted(RESTART_AUDIT_SETTINGS)},
        "restart_required": [
            name for name in sorted(RESTART_AUDIT_SETTINGS) if audit[name] != getattr(cfg.audit, name)],
        "testing": {"sandbox": cfg.testing.sandbox, "allow_network": cfg.testing.allow_network},
        "providers": [{"name": p.name, "type": p.type, "base_url": p.base_url,
                       "default_model": p.default_model, "context_length": p.context_length,
                       "enabled": p.enabled} for p in cfg.providers],
        "config_file_searched": ["$CODERAVEN_CONFIG", "./coderaven.yaml"],
    }


@router.put("/settings")
def put_settings(update: SettingsUpdate):
    """Runtime-adjustable subset; persisted to the settings table and applied live
    where safe. Full config lives in coderaven.yaml (no credentials in DB)."""
    ctx = get_context()
    changes = {}
    for name, kind in AUDIT_SETTING_TYPES.items():
        value = getattr(update, name)
        if value is None or (kind is int and value < 1) or (kind is str and not value):
            continue
        changes[name] = value
    if not changes:
        raise HTTPException(400, "no recognized settings supplied (host/port require an app restart)")
    with SETTINGS_LOCK:
        ctx.db.executemany(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            [(f"audit.{name}", str(value)) for name, value in changes.items()],
        )
        for name, value in changes.items():
            if name not in RESTART_AUDIT_SETTINGS:
                setattr(ctx.config.audit, name, value)
    return {"updated": [f"audit.{name}" for name in changes],
            "restart_required": [name for name in changes if name in RESTART_AUDIT_SETTINGS]}


@router.get("/audit-modes")
def audit_modes():
    from coderaven.agents.roles import ROLES
    from coderaven.audit.modes import MODES

    return {"modes": [
        {"key": m.key, "name": m.name, "description": m.description, "agents": m.agents,
         "analyzers": m.analyzers, "scope": m.scope, "requires_baseline": m.requires_baseline,
         "requires_previous_job": m.requires_previous_job, "run_tests_hint": m.run_tests}
        for m in MODES.values()],
        "roles": [{"key": r.key, "title": r.title, "focus": r.focus} for r in ROLES]}
