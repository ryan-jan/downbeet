"""Ask Lidarr to refresh the artists whose mappings changed.

Lidarr only reads a release's old IDs when it refreshes the album, so a new mapping does nothing
until then. Changes are collected over a short window and then sent as one `RefreshArtist` per
artist. A refresh of every artist is never sent, because it's slow on a large library. Anything
dropped here is still picked up by Lidarr's scheduled refresh through `recent/artist`.
"""

import asyncio
import contextlib
from collections.abc import Iterable
from typing import Protocol

import structlog

from downbeet.lidarr.client import LidarrError
from downbeet.lidarr.models import Artist, Command

log = structlog.get_logger(__name__)


class RefreshClient(Protocol):
    async def artist_by_mbid(self, mbid: str) -> Artist | None: ...
    async def refresh_artist(self, artist_id: int) -> Command: ...


class RefreshTrigger:
    def __init__(self, client: RefreshClient, window: float):
        self._client = client
        self._window = window
        self._pending: set[str] = set()
        self._task: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stopped = False

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()

    async def stop(self) -> None:
        self._stopped = True
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        if self._pending:
            log.info("dropping queued refreshes on shutdown", artists=sorted(self._pending))

    def request(self, artist_mbids: Iterable[str]) -> None:
        """Queue refreshes for these MusicBrainz artist IDs. Safe to call from any thread."""
        if self._loop is None:
            raise RuntimeError("RefreshTrigger.start() was never called")
        mbids = {m for m in artist_mbids if m}
        if mbids:
            self._loop.call_soon_threadsafe(self._enqueue, mbids)

    def _enqueue(self, mbids: set[str]) -> None:
        # request() hands over through the loop, so this can run after stop() on shutdown.
        if self._stopped:
            log.info("dropping refresh requested during shutdown", artists=sorted(mbids))
            return
        self._pending |= mbids
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._flush_after_window())

    async def _flush_after_window(self) -> None:
        await asyncio.sleep(self._window)
        batch, self._pending = self._pending, set()
        # Anything requested from here on opens a new window rather than waiting for this one.
        self._task = None
        for mbid in sorted(batch):
            await self._refresh(mbid)

    async def _refresh(self, mbid: str) -> None:
        try:
            artist = await self._client.artist_by_mbid(mbid)
            if artist is None:
                log.info("artist not in Lidarr, nothing to refresh", artist_mbid=mbid)
                return
            command = await self._client.refresh_artist(artist.id)
            log.info(
                "asked Lidarr to refresh artist",
                artist=artist.artist_name,
                artist_mbid=mbid,
                command_id=command.id,
            )
        except LidarrError as exc:
            log.warning("could not refresh artist", artist_mbid=mbid, error=str(exc))
