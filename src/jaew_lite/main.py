"""FastAPI app factory and health endpoint."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from jaew_lite import __version__
from jaew_lite.config import Settings, get_settings
from jaew_lite.db import connect, init_db, schema_version


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        init_db(settings.database_path)
        yield

    app = FastAPI(title="jaew-agents-lite", version=__version__, lifespan=lifespan)
    app.state.settings = settings

    @app.get("/healthz")
    def healthz() -> dict:
        conn = connect(settings.database_path)
        try:
            conn.execute("SELECT 1")
            version = schema_version(conn)
        finally:
            conn.close()
        return {
            "status": "ok",
            "version": __version__,
            "db": "ok",
            "schema_version": version,
            "ai_provider": settings.ai_provider,
            "review_before_send": settings.review_before_send,
        }

    return app


app = create_app()
