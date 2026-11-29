"""The FastAPI application."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from pydantic import BaseModel

from downbeet import __version__, metadata
from downbeet.api import mappings as mappings_api
from downbeet.settings import Settings
from downbeet.store import Database, MappingRepository


class Health(BaseModel):
    status: str
    version: str


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = Database(settings.database_path)
        db.migrate()
        app.state.mappings = MappingRepository(db)
        app.state.upstream = metadata.UpstreamClient(
            str(settings.metadata_upstream_url),
            settings.metadata_upstream_timeout,
        )
        try:
            yield
        finally:
            await app.state.upstream.aclose()

    app = FastAPI(title="Downbeet", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.include_router(metadata.router)
    app.include_router(mappings_api.router)

    @app.get("/healthz", tags=["meta"])
    async def healthz() -> Health:
        return Health(status="ok", version=__version__)

    return app
