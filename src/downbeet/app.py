"""The FastAPI application."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from downbeet import __version__, metadata
from downbeet.api import backfill as backfill_api
from downbeet.api import health
from downbeet.api import mappings as mappings_api
from downbeet.api import proposals as proposals_api
from downbeet.api import tagging as tagging_api
from downbeet.backfill import Backfill, backfill_runner
from downbeet.lidarr import LidarrClient, PathMapper, RefreshTrigger
from downbeet.proposals import Proposer, proposer_runner
from downbeet.settings import Settings
from downbeet.store import Database, MappingRepository, ProposalRepository
from downbeet.tagging import worker as tagging_worker
from downbeet.tagging.service import TaggingService
from downbeet.tagging.supervisor import WorkerInit, WorkerSupervisor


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
        # Tagging is optional too. The worker starts in the background, so a slow or broken beets
        # config never holds up the metadata proxy.
        app.state.tagging = None
        app.state.tagging_worker = None
        starting: asyncio.Task[None] | None = None
        if settings.beets_config_dir is not None:
            supervisor = WorkerSupervisor(
                WorkerInit(
                    tagging_worker.init,
                    (str(settings.beets_config_dir),),
                    settings.log_level,
                    settings.log_format,
                )
            )
            service = TaggingService(
                supervisor,
                settings.effective_tagging_roots,
                preview_time_limit=settings.tagging_preview_time_limit,
                apply_time_limit=settings.tagging_apply_time_limit,
            )
            app.state.tagging_worker = supervisor
            app.state.tagging = service

            async def start_tagging() -> None:
                await supervisor.start()
                await service.refresh_plugin_status()

            starting = asyncio.get_running_loop().create_task(start_tagging())
        try:
            yield
        finally:
            if starting is not None:
                starting.cancel()
            if app.state.tagging is not None:
                await app.state.tagging.stop()
                await app.state.tagging_worker.stop()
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
    app.include_router(tagging_api.router)
    return app
