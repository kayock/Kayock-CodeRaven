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
from coderaven.api.context import build_context, set_context

log = logging.getLogger("coderaven.main")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    ctx = build_context()
    set_context(ctx)
    await ctx.job_manager.start()
    log.info("%s %s ready — serving on %s:%s", APP_NAME, __version__,
             ctx.config.server.host, ctx.config.server.port)
    try:
        yield
    finally:
        from coderaven.core.jobs import JobManager

        if isinstance(ctx.job_manager, JobManager):
            await ctx.job_manager.shutdown()
        ctx.db.close()
        log.info("shutdown complete")
def create_app() -> FastAPI:
    app = FastAPI(title=APP_NAME, version=__version__, lifespan=lifespan,
                  docs_url="/api/docs", openapi_url="/api/openapi.json")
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
