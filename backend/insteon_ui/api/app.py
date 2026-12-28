"""FastAPI application factory + lifespan wiring."""

from __future__ import annotations

import contextlib
import importlib.metadata
import os
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from loguru import logger

from ..config import AppConfig
from ..services.aldb_service import StaleList
from ..services.hub_access import HubBusy
from ..services.manager import InsteonManager
from .routes import router
from .ws import ws_router


def _version() -> str:
    """The installed package version (pyproject), shown in /docs and the API."""
    try:
        return importlib.metadata.version("insteon-ui")
    except importlib.metadata.PackageNotFoundError:  # running from a bare checkout
        return "0.0.0+unknown"


def create_app(manager: InsteonManager, *, connect_on_startup: bool = True,
               static_dir: str | None = None) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if connect_on_startup:
            try:
                await manager.connect()
            except Exception as e:  # best-effort: UI still loads; reconnect via Settings
                logger.warning("hub connect on startup failed: {}", e)
        try:
            yield
        finally:
            await manager.disconnect()

    app = FastAPI(title="insteon-ui", version=_version(), lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
    app.state.manager = manager
    app.include_router(router)
    app.include_router(ws_router)

    async def _locked(request: Request, exc: PermissionError) -> JSONResponse:
        return JSONResponse(status_code=423, content={"detail": str(exc)})

    app.add_exception_handler(PermissionError, _locked)

    async def _busy(request: Request, exc: HubBusy) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    app.add_exception_handler(HubBusy, _busy)

    async def _not_found(request: Request, exc: FileNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    app.add_exception_handler(FileNotFoundError, _not_found)

    async def _stale(request: Request, exc: StaleList) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    app.add_exception_handler(StaleList, _stale)

    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        # Surface the real error to the UI (LAN single-user debug tool) instead of a
        # generic "Internal Server Error", and log it server-side with a traceback.
        logger.exception("request failed: {} {}", request.method, request.url.path)
        return JSONResponse(status_code=500,
                            content={"detail": f"{type(exc).__name__}: {exc}"})

    app.add_exception_handler(Exception, _unhandled)

    if static_dir:
        _mount_spa(app, static_dir)
    return app


def _mount_spa(app: FastAPI, static_dir: str) -> None:
    """Serve the built Quasar SPA, with client-side-routing fallback to index.html.

    The catch-all path is untrusted: it is resolved and served only when it stays
    inside the static root (before v0.4.3, ``/..%2f..%2fconfig/config.yaml`` read
    any file, hub password included)."""
    root = Path(os.path.realpath(static_dir))
    root_prefix = str(root) + os.sep
    index = root / "index.html"
    if (root / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=root / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa(full_path: str):  # noqa: ANN202
        candidate = os.path.realpath(os.path.join(root, full_path))
        if full_path and candidate.startswith(root_prefix) and os.path.isfile(candidate):
            return FileResponse(candidate)
        return FileResponse(index)


def create_app_from_config(config: AppConfig, static_dir: str | None = None) -> FastAPI:
    return create_app(InsteonManager(config),
                      static_dir=static_dir or os.environ.get("INSTEON_UI_STATIC"))
