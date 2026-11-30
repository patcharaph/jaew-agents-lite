"""FastAPI app factory, health endpoint, and worker lifecycle."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from jaew_lite import __version__
from jaew_lite.approvals import default_adapters
from jaew_lite.config import Settings, get_settings
from jaew_lite.db import connect, init_db, schema_version
from jaew_lite.media import MediaStore
from jaew_lite.routes_admin import router as admin_router
from jaew_lite.routes_chat import router as chat_router
from jaew_lite.runtime import review_before_send
from jaew_lite.worker import Workers


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        init_db(settings.database_path)
        workers = Workers(settings)
        app.state.workers = workers
        if settings.run_workers:
            workers.start()
        try:
            yield
        finally:
            workers.stop()

    app = FastAPI(title="jaew-agents-lite", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.media = MediaStore(settings.media_dir)
    app.state.outbound_adapters = default_adapters()
    app.include_router(chat_router)
    app.include_router(admin_router)

    @app.get("/healthz")
    def healthz() -> dict:
        conn = connect(settings.database_path)
        try:
            conn.execute("SELECT 1")
            version = schema_version(conn)
            queued = conn.execute("SELECT COUNT(*) FROM events WHERE status = 'QUEUED'").fetchone()[0]
            review = review_before_send(conn, settings)
        finally:
            conn.close()
        return {
            "status": "ok",
            "version": __version__,
            "db": "ok",
            "schema_version": version,
            "ai_provider": app.state.workers.providers.name,
            "review_before_send": review,
            "events_queued": queued,
        }

    return app


app = create_app()
