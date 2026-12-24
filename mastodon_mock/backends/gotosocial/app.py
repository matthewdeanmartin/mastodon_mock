"""Standalone GoToSocial factory, selected before starting the HTTP listener."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.exceptions import HTTPException

from . import accounts, activity, discovery, oauth, statuses, timelines
from .storage import Config, Database, open_database, reset

__all__ = ["create_app"]


def create_app(config: Config | None = None) -> FastAPI:
    """Create one isolated server. The lifespan owns the SQLite connection."""

    config = config or Config()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        app.state.lock = asyncio.Lock()
        db = open_database(config)
        app.state.db = db
        try:
            yield
        finally:
            db.close()

    app = FastAPI(title="GoToSocial Mock", lifespan=lifespan)
    app.state.config = config
    app.add_middleware(
        CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"], expose_headers=["Link"]
    )
    app.include_router(discovery.router)
    app.include_router(oauth.router)
    app.include_router(accounts.router)
    app.include_router(activity.router)
    app.include_router(statuses.router)
    app.include_router(timelines.router)

    @app.exception_handler(HTTPException)
    def error(_request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    @app.get("/", response_class=PlainTextResponse)
    @app.get("/about", response_class=PlainTextResponse)
    async def about() -> str:
        return "GoToSocial Mock · Local test server · See /docs for implemented routes"

    @app.get("/health", response_class=PlainTextResponse)
    async def health() -> str:
        return "OK"

    @app.post("/api/v1/_mock/reset")
    async def reset_instance(db: Database) -> dict[str, bool]:
        reset(db, config.demo)
        return {"ok": True}

    return app
