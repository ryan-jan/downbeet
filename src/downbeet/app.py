"""The FastAPI application."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from downbeet import __version__, metadata
from downbeet.api import backfill as backfill_api
from downbeet.api import health
from downbeet.api import mappings as mappings_api
from downbeet.api import proposals as proposals_api
from downbeet.backfill import Backfill, backfill_runner
from downbeet.lidarr import LidarrClient, PathMapper, RefreshTrigger
from downbeet.proposals import Proposer, proposer_runner
from downbeet.settings import Settings
from downbeet.store import Database, MappingRepository, ProposalRepository


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = Database(settings.database_path)
        db.migrate()
        app.state.mappings = MappingRepository(db)
        app.state.proposals = ProposalRepository(db)
        app.state.upstream = metadata.UpstreamClient(
            str(settings.metadata_upstream_url),
            settings.metadata_upstream_timeout,
        )
        app.state.paths = PathMapper(settings.path_mappings)

        # The Lidarr side is optional. Without it, Downbeet still proxies and records mappings.
        app.state.lidarr = None
        app.state.refresh = None
        app.state.backfill = None
        app.state.propose = None
        if settings.lidarr_url is not None and settings.lidarr_api_key is not None:
            app.state.lidarr = LidarrClient(
                str(settings.lidarr_url), settings.lidarr_api_key, settings.lidarr_timeout
            )
            app.state.refresh = RefreshTrigger(app.state.lidarr, settings.refresh_debounce_seconds)
            app.state.refresh.start()
            app.state.backfill = backfill_runner(
                Backfill(app.state.lidarr, app.state.mappings, app.state.paths, app.state.refresh)
            )
            app.state.propose = proposer_runner(
                Proposer(app.state.lidarr, app.state.mappings, app.state.proposals)
            )
        try:
            yield
        finally:
            for runner in (app.state.backfill, app.state.propose):
                if runner is not None:
                    await runner.stop()
            if app.state.refresh is not None:
                await app.state.refresh.stop()
            if app.state.lidarr is not None:
                await app.state.lidarr.aclose()
            await app.state.upstream.aclose()

    app = FastAPI(title="Downbeet", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.include_router(health.router)
    app.include_router(metadata.router)
    app.include_router(mappings_api.router)
    app.include_router(backfill_api.router)
    app.include_router(proposals_api.router)
    return app
