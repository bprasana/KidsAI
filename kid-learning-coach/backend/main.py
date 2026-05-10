"""FastAPI application entrypoint."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from utils.config import get_settings
from utils.logger import configure, get_logger

settings = get_settings()
configure(level=settings.log_level)
log = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    log.info("startup", extra={"env": settings.env})
    janitor_started = False
    if not settings.is_test:
        # The janitor sweeps expired ``child_sessions`` rows every 60s and
        # emits one-shot 5-minute warnings. Skipped under ENV=test because
        # the unit-test suite drives :func:`session_janitor.sweep_once`
        # explicitly and a background task would race with monkeypatched
        # ``_now()`` shims.
        try:
            from services.session_janitor import start_janitor
            await start_janitor()
            janitor_started = True
        except Exception as exc:
            log.warning("session_janitor_start_failed", extra={"reason": repr(exc)})
    yield
    if janitor_started:
        try:
            from services.session_janitor import stop_janitor
            await stop_janitor()
        except Exception as exc:
            log.warning("session_janitor_stop_failed", extra={"reason": repr(exc)})
    log.info("shutdown")


app = FastAPI(
    title="Kid Learning Coach",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health", tags=["health"])
async def health() -> dict[str, str]:
    return {"status": "ok", "env": settings.env}


# Routers are mounted lazily so partial scaffolding can still boot.
def _mount_optional_routers() -> None:
    try:
        from routes.auth_routes import router as auth_router
        app.include_router(auth_router)
        log.info("router_mounted", extra={"router": "auth"})
    except Exception as e:
        log.warning("router_skip", extra={"router": "auth", "reason": repr(e)})

    try:
        from routes.chat_routes import router as chat_router
        app.include_router(chat_router)
        log.info("router_mounted", extra={"router": "chat"})
    except Exception as e:
        log.warning("router_skip", extra={"router": "chat", "reason": repr(e)})

    try:
        from routes.dashboard_routes import dashboard_router, parent_router
        app.include_router(parent_router)
        app.include_router(dashboard_router)
        log.info("router_mounted", extra={"router": "parent+dashboard"})
    except Exception as e:
        log.warning("router_skip", extra={"router": "dashboard", "reason": repr(e)})

    try:
        from routes.admin_routes import router as admin_router
        from routes.feedback_routes import router as feedback_router
        from services.metrics_service import (
            ensure_session_metrics_callback_registered,
        )
        app.include_router(admin_router)
        app.include_router(feedback_router)
        ensure_session_metrics_callback_registered()
        log.info("router_mounted", extra={"router": "admin+feedback"})
    except Exception as e:
        log.warning(
            "router_skip", extra={"router": "admin+feedback", "reason": repr(e)}
        )

    if settings.is_test:
        try:
            from routes.dev_routes import router as dev_router
            app.include_router(dev_router)
            log.info("router_mounted", extra={"router": "dev"})
        except Exception as e:
            log.warning("router_skip", extra={"router": "dev", "reason": repr(e)})


_mount_optional_routers()
