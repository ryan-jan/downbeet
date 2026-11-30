"""The FastAPI application."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import structlog
from fastapi import Depends, FastAPI

from downbeet import __version__, metadata
from downbeet.api import auth as auth_api
from downbeet.api import backfill as backfill_api
from downbeet.api import extra_releases as extra_releases_api
from downbeet.api import health
from downbeet.api import inbox as inbox_api
from downbeet.api import library as library_api
from downbeet.api import mappings as mappings_api
from downbeet.api import proposals as proposals_api
from downbeet.api import tagging as tagging_api
from downbeet.auth import LoginLimiter, require_user
from downbeet.backfill import Backfill, backfill_runner
from downbeet.handoff import LidarrHandoff
from downbeet.inbox import FolderWatcher, InboxFeed, mark_from_tagging
from downbeet.library import LibraryScan, library_scan_runner
from downbeet.lidarr import LidarrClient, PathMapper, RefreshTrigger
from downbeet.ports import PortSplit
from downbeet.proposals import Proposer, proposer_runner
from downbeet.settings import Settings
from downbeet.store import (
    Database,
    ExtraReleaseRepository,
    InboxRepository,
    MappingRepository,
    ProposalRepository,
)
from downbeet.store.auth import AuthRepository
from downbeet.store.library import LibraryRepository
from downbeet.tagging import worker as tagging_worker
from downbeet.tagging.service import JobState, TaggingJob, TaggingService
from downbeet.tagging.supervisor import WorkerInit, WorkerSupervisor
from downbeet.web import mount_ui

log = structlog.get_logger(__name__)

# The first scheduled Lidarr scan waits this long, so startup isn't a burst of requests to Lidarr.
FIRST_SCAN_DELAY_SECONDS = 60.0


async def _every(seconds: float, first_delay: float, action: Callable[[], Awaitable[None]]) -> None:
    """Run `action` on a schedule until cancelled. A failing run is logged, not fatal."""
    await asyncio.sleep(first_delay)
    while True:
        try:
            await action()
        except Exception:
            log.exception("scheduled task failed")
        await asyncio.sleep(seconds)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = Database(settings.database_path)
        db.migrate()
        app.state.mappings = MappingRepository(db)
        app.state.extra_releases = ExtraReleaseRepository(db)
        app.state.proposals = ProposalRepository(db)
        app.state.inbox = InboxRepository(db)
        app.state.library = LibraryRepository(db)
        app.state.auth = AuthRepository(db)
        app.state.login_limiter = LoginLimiter()
        app.state.upstream = metadata.UpstreamClient(
            str(settings.metadata_upstream_url),
            settings.metadata_upstream_timeout,
        )
        app.state.paths = PathMapper(settings.path_mappings)
        app.state.inbox_feed = InboxFeed(app.state.inbox, app.state.paths)
        background: list[asyncio.Task[None]] = []

        # The Lidarr side is optional. Without it, Downbeet still proxies and records mappings.
        app.state.lidarr = None
        app.state.refresh = None
        app.state.backfill = None
        app.state.propose = None
        app.state.library_scan = None
        if settings.lidarr_url is not None and settings.lidarr_api_key is not None:
            app.state.lidarr = LidarrClient(
                str(settings.lidarr_url), settings.lidarr_api_key, settings.lidarr_timeout
            )
            app.state.refresh = RefreshTrigger(app.state.lidarr, settings.refresh_debounce_seconds)
            app.state.refresh.start()
            app.state.backfill = backfill_runner(
                Backfill(app.state.lidarr, app.state.mappings, app.state.paths, app.state.refresh)
            )
            app.state.library_scan = library_scan_runner(
                LibraryScan(app.state.lidarr, app.state.library, app.state.paths)
            )
            # The scan that makes proposals also fills the inbox with what Lidarr can't match.
            app.state.propose = proposer_runner(
                Proposer(
                    app.state.lidarr, app.state.mappings, app.state.proposals, app.state.inbox_feed
                )
            )
            if settings.lidarr_scan_interval_minutes > 0:
                runner = app.state.propose

                async def scan_lidarr() -> None:
                    # Skip this turn if someone started a scan by hand.
                    if not runner.running:
                        runner.start()
                        await runner.wait()

                background.append(
                    asyncio.create_task(
                        _every(
                            settings.lidarr_scan_interval_minutes * 60,
                            FIRST_SCAN_DELAY_SECONDS,
                            scan_lidarr,
                        )
                    )
                )

        if settings.watch_folders:
            watcher = FolderWatcher(
                settings.watch_folders, app.state.inbox, settings.watch_stable_seconds
            )

            async def watch() -> None:
                await asyncio.to_thread(watcher.poll)

            background.append(asyncio.create_task(_every(settings.watch_poll_seconds, 0, watch)))

        # Tagging is optional too. The worker starts in the background, so a slow or broken beets
        # config never holds up the metadata proxy.
        app.state.tagging = None
        app.state.tagging_worker = None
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
                handoff=(
                    LidarrHandoff(
                        app.state.lidarr,
                        app.state.mappings,
                        app.state.paths,
                        extra_releases=app.state.extra_releases,
                        upstream=app.state.upstream,
                    )
                    if app.state.lidarr is not None
                    else None
                ),
            )
            inbox = app.state.inbox

            def follow_inbox(job: TaggingJob) -> None:
                mark_from_tagging(inbox, job.kind, job.folder, job.state is JobState.COMPLETED)

            service.listeners.append(follow_inbox)
            app.state.tagging_worker = supervisor
            app.state.tagging = service

            async def start_tagging() -> None:
                await supervisor.start()
                await service.refresh_plugin_status()

            background.append(asyncio.create_task(start_tagging()))
        try:
            yield
        finally:
            for task in background:
                task.cancel()
            for task in background:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            if app.state.tagging is not None:
                await app.state.tagging.stop()
                await app.state.tagging_worker.stop()
            for job_runner in (app.state.backfill, app.state.propose, app.state.library_scan):
                if job_runner is not None:
                    await job_runner.stop()
            if app.state.refresh is not None:
                await app.state.refresh.stop()
            if app.state.lidarr is not None:
                await app.state.lidarr.aclose()
            await app.state.upstream.aclose()

    app = FastAPI(title="Downbeet", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    # Open: Lidarr can't sign in, and the UI asks who's signed in before anything else.
    app.include_router(health.router)
    app.include_router(metadata.router)
    app.include_router(inbox_api.webhook_router)
    app.include_router(auth_api.router)
    # Everything else needs a session, an API token or a trusted proxy's header (#15).
    signed_in = [Depends(require_user)]
    for router in (
        mappings_api.router,
        extra_releases_api.router,
        backfill_api.router,
        proposals_api.router,
        inbox_api.router,
        library_api.router,
        tagging_api.router,
    ):
        app.include_router(router, dependencies=signed_in)
    # Last, so every API route above keeps priority over the UI's fallback.
    mount_ui(app)
    if settings.metadata_port is not None:
        app.add_middleware(PortSplit, metadata_port=settings.metadata_port)
    return app
