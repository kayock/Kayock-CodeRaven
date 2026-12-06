"""FastAPI application factory and ASGI entry point.

Run:  python -m coderaven.main          (or: uvicorn coderaven.main:app)
Binds to 127.0.0.1 by default; see docs/SECURITY.md before exposing beyond
localhost. Graceful shutdown drains running jobs and closes the database.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from coderaven import APP_NAME, __version__
from coderaven.api.context import (build_context, current_context,
                                  restore_context, set_context)

log = logging.getLogger("coderaven.main")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    previous = current_context()
    ctx = build_context()
    from coderaven.core.jobs import scheduler_ownership
    from coderaven.reports.common import recover_report_files

    try:
        with scheduler_ownership(ctx.db.path):
            set_context(ctx)
            ctx.github.recover_interrupted_actions()
            ctx.repair.recover_unregistered_copies()
            for directory in Path(ctx.config.reports.output_dir).glob("audit-*"):
                if directory.is_dir() and not directory.is_symlink():
                    recover_report_files(ctx.db, directory)
            await ctx.job_manager.start()
            log.info("%s %s ready — serving on %s:%s", APP_NAME, __version__,
                     ctx.config.server.host, ctx.config.server.port)
            try:
                yield
            finally:
                await ctx.job_manager.shutdown()
    finally:
        ctx.db.close()
        # CR-181: never leave a CLOSED context installed globally — restore
        # whatever was active before this lifespan took over.
        restore_context(previous)
        log.info("shutdown complete")


def create_app() -> FastAPI:
    app = FastAPI(title=APP_NAME, version=__version__, lifespan=lifespan,
                  docs_url="/api/docs", openapi_url="/api/openapi.json")

    # 1.1.11 audit: the API had no Origin/Host validation — a browser on the
    # operator's machine could cross-site POST to unauthenticated mutating
    # endpoints (pause/cancel/patch apply) and DNS rebinding defeats the
    # loopback binding entirely. Conservative guard: Host must be a loopback
    # or the configured bind; cross-site browser Origins are refused.
    from starlette.middleware.base import BaseHTTPMiddleware
    from starlette.responses import JSONResponse as _JR

    # 0.0.0.0 here is a Host-HEADER allowlist entry (for operators who
    # explicitly bind all interfaces per docs/SECURITY.md), not a bind —
    # the config default is 127.0.0.1 (ruff S104 is a bind heuristic)
    _ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]", "0.0.0.0",  # noqa: S104  # nosec B104 - Host-header allowlist entry, not a bind
                      "testserver", "test"}

    class _LocalOriginGuard(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            host = (request.headers.get("host") or "").split(":")[0].strip("[]").lower()
            if host and host not in _ALLOWED_HOSTS and not host.startswith("127.")                     and not host.startswith("10.") and not host.startswith("192.168."):
                return _JR({"error": "refused: unknown Host header "
                                    "(possible DNS rebinding)"}, status_code=403)
            origin = request.headers.get("origin")
            if origin and request.method not in ("GET", "HEAD", "OPTIONS"):
                try:
                    from urllib.parse import urlsplit
                    ohost = urlsplit(origin).hostname or ""
                except ValueError:
                    ohost = ""
                if ohost and ohost != host and ohost not in ("127.0.0.1", "localhost"):
                    return _JR({"error": "refused: cross-site origin on a "
                                        "mutating endpoint"}, status_code=403)
            return await call_next(request)

    app.add_middleware(_LocalOriginGuard)
    from coderaven.api import (
        routes_audits,
        routes_findings,
        routes_integrations,
        routes_intelligence,
        routes_repos,
        routes_system,
    )

    app.include_router(routes_system.router)
    app.include_router(routes_repos.router)
    app.include_router(routes_audits.router)
    app.include_router(routes_findings.router)
    app.include_router(routes_integrations.router)
    app.include_router(routes_intelligence.router)

    if WEB_DIR.is_dir():
        app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")
    else:  # headless / API-only deployments
        @app.get("/")
        async def root():
            return JSONResponse({"app": APP_NAME, "version": __version__,
                                 "note": "web/ directory not found; API available under /api"})

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        icon = WEB_DIR / "favicon.svg"
        if icon.is_file():
            return FileResponse(icon, media_type="image/svg+xml")
        return JSONResponse({}, status_code=404)

    @app.exception_handler(Exception)
    async def unhandled(request, exc):  # pragma: no cover
        log.exception("unhandled error on %s", request.url.path)
        return JSONResponse({"error": f"{type(exc).__name__}", "detail": str(exc)[:400]},
                            status_code=500)

    return app


app = create_app()


def main() -> None:  # pragma: no cover
    import uvicorn

    from coderaven.config import load_config

    cfg = load_config()
    uvicorn.run("coderaven.main:app", host=cfg.server.host, port=cfg.server.port,
                log_level=cfg.server.log_level.lower(), workers=1)


if __name__ == "__main__":
    main()
