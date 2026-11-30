"""Async client for Lidarr's v1 API."""

import asyncio
from collections.abc import Iterable
from typing import Any, TypeVar

import httpx
import structlog
from pydantic import BaseModel, SecretStr, TypeAdapter

from downbeet import __version__
from downbeet.lidarr.models import (
    Album,
    Artist,
    Command,
    ManualImportItem,
    MetadataProviderConfig,
    Track,
    TrackFile,
)

log = structlog.get_logger(__name__)

M = TypeVar("M", bound=BaseModel)


class LidarrError(Exception):
    """Lidarr refused a request or answered with something unexpected.

    Messages name the method and path only. They never carry headers, so never the API key.
    """


class LidarrUnavailable(LidarrError):
    """Lidarr could not be reached or did not answer in time."""


class LidarrAuthError(LidarrError):
    """Lidarr rejected the API key."""


class LidarrClient:
    def __init__(self, base_url: str, api_key: SecretStr, timeout: float = 30.0):
        self._client = httpx.AsyncClient(
            base_url=f"{base_url.rstrip('/')}/api/v1",
            headers={
                "X-Api-Key": api_key.get_secret_value(),
                "User-Agent": f"downbeet/{__version__}",
                "Accept": "application/json",
            },
            timeout=httpx.Timeout(timeout, connect=min(timeout, 10.0)),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        allow_404: bool = False,
    ) -> Any:
        try:
            response = await self._client.request(method, path, params=params, json=json)
        except httpx.TimeoutException as exc:
            raise LidarrUnavailable(f"Lidarr timed out on {method} {path}") from exc
        except httpx.TransportError as exc:
            raise LidarrUnavailable(
                f"can't reach Lidarr for {method} {path}: {type(exc).__name__}"
            ) from exc
        if response.status_code == httpx.codes.NOT_FOUND and allow_404:
            return None
        if response.status_code in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN):
            raise LidarrAuthError(f"Lidarr rejected the API key on {method} {path}")
        if response.is_error:
            raise LidarrError(f"Lidarr answered {response.status_code} to {method} {path}")
        try:
            return response.json()
        except ValueError as exc:
            raise LidarrError(f"Lidarr sent a non-JSON response to {method} {path}") from exc

    @staticmethod
    def _one(model: type[M], data: Any) -> M | None:
        return None if data is None else model.model_validate(data)

    @staticmethod
    def _many(model: type[M], data: Any) -> list[M]:
        return TypeAdapter(list[model]).validate_python(data)  # type: ignore[valid-type]

    # Artists

    async def artists(self) -> list[Artist]:
        return self._many(Artist, await self._request("GET", "/artist"))

    async def artist(self, artist_id: int) -> Artist | None:
        return self._one(Artist, await self._request("GET", f"/artist/{artist_id}", allow_404=True))

    async def artist_by_mbid(self, mbid: str) -> Artist | None:
        found = self._many(Artist, await self._request("GET", "/artist", params={"mbId": mbid}))
        return found[0] if found else None

    # Albums

    async def albums(self, artist_id: int) -> list[Album]:
        data = await self._request("GET", "/album", params={"artistId": artist_id})
        return self._many(Album, data)

    async def album(self, album_id: int) -> Album | None:
        return self._one(Album, await self._request("GET", f"/album/{album_id}", allow_404=True))

    async def album_by_mbid(self, release_group_id: str) -> Album | None:
        data = await self._request("GET", "/album", params={"foreignAlbumId": release_group_id})
        found = self._many(Album, data)
        return found[0] if found else None

    # Files and tracks

    async def track_files(self, album_id: int) -> list[TrackFile]:
        data = await self._request("GET", "/trackfile", params={"albumId": album_id})
        return self._many(TrackFile, data)

    async def unmapped_track_files(self) -> list[TrackFile]:
        data = await self._request("GET", "/trackfile", params={"unmapped": "true"})
        return self._many(TrackFile, data)

    async def tracks(
        self, *, album_id: int | None = None, album_release_id: int | None = None
    ) -> list[Track]:
        """Tracks of an album, or of one of its releases. Lidarr needs one or the other."""
        params = {
            name: value
            for name, value in (("albumId", album_id), ("albumReleaseId", album_release_id))
            if value is not None
        }
        if not params:
            raise ValueError("pass album_id or album_release_id")
        return self._many(Track, await self._request("GET", "/track", params=params))

    async def manual_import(self, folder: str) -> list[ManualImportItem]:
        """What Lidarr would do with the files under `folder`, without importing anything.

        Lidarr scans the folder recursively and leaves out files it has already matched.
        """
        data = await self._request(
            "GET", "/manualimport", params={"folder": folder, "filterExistingFiles": "true"}
        )
        return self._many(ManualImportItem, data)

    # Commands

    async def refresh_artist(self, artist_id: int) -> Command:
        body = {"name": "RefreshArtist", "artistIds": [artist_id]}
        return Command.model_validate(await self._request("POST", "/command", json=body))

    async def rescan_folders(
        self, folders: Iterable[str], *, unmatched_too: bool = False
    ) -> Command:
        """Scan folders for new or changed files.

        Lidarr's default skips files it has seen before and that haven't changed. With
        `unmatched_too`, it looks again at every file it hasn't matched, as after retagging.
        """
        body: dict[str, object] = {"name": "RescanFolders", "folders": list(folders)}
        if unmatched_too:
            body["filter"] = "matched"
        return Command.model_validate(await self._request("POST", "/command", json=body))

    async def commands(self) -> list[Command]:
        """Commands queued, running or recently finished, including those Lidarr queued itself."""
        return self._many(Command, await self._request("GET", "/command"))

    async def command(self, command_id: int) -> Command:
        return Command.model_validate(await self._request("GET", f"/command/{command_id}"))

    async def wait_for_command(self, command_id: int, *, poll: float = 1.0) -> Command:
        """Poll until the command finishes. Wrap the call in `asyncio.timeout()` to bound it."""
        # Lidarr's state is external, so there's no event to wait on, only polling.
        while not (cmd := await self.command(command_id)).finished:  # noqa: ASYNC110
            await asyncio.sleep(poll)
        return cmd

    # Configuration

    async def metadata_provider(self) -> MetadataProviderConfig:
        data = await self._request("GET", "/config/metadataprovider")
        return MetadataProviderConfig.model_validate(data)
