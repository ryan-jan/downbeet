"""Tells Lidarr about albums Downbeet tagged, and shows Lidarr's view of MusicBrainz matches.

After an apply, files with real MusicBrainz IDs only need Lidarr to look again. Files tagged from
another source with no MusicBrainz equivalent go through the bridge instead, with a mapping from the
source ID to the Lidarr release the user chose (ADR 0002). Either way Lidarr refreshes the artist,
so it has the release and any old IDs, and then rescans the album's folder. Lidarr queues rescans
of its own, after a refresh that changes metadata and when it sees files change, so Downbeet waits
for those and only rescans when files are still unmatched. A refresh alone doesn't rescan files
whose metadata didn't change.
"""

import asyncio
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath
from typing import Protocol

import structlog
from pydantic import BaseModel

from downbeet.lidarr.client import LidarrError
from downbeet.lidarr.models import Album, Artist, Command, ManualImportItem
from downbeet.lidarr.paths import PathMapper
from downbeet.metadata.upstream import UpstreamClient
from downbeet.release_builder import AlbumRecordings, AlbumUnavailable, fetch_album_recordings
from downbeet.store.extra_releases import (
    ExtraReleaseError,
    ExtraReleaseRepository,
    NewExtraRelease,
)
from downbeet.store.mappings import MappingError, MappingRepository, NewMapping, Origin
from downbeet.tagging.models import (
    ApplyResult,
    LidarrAlbum,
    MatchHow,
    MatchResult,
    MusicBrainzRelease,
)

log = structlog.get_logger(__name__)


class HandoffClient(Protocol):
    async def album(self, album_id: int) -> Album | None: ...
    async def album_by_mbid(self, release_group_id: str) -> Album | None: ...
    async def artist(self, artist_id: int) -> Artist | None: ...
    async def artist_by_mbid(self, mbid: str) -> Artist | None: ...
    async def refresh_artist(self, artist_id: int) -> Command: ...
    async def wait_for_command(self, command_id: int, *, poll: float = 1.0) -> Command: ...
    async def rescan_folders(
        self, folders: Iterable[str], *, unmatched_too: bool = False
    ) -> Command: ...
    async def commands(self) -> list[Command]: ...
    async def manual_import(self, folder: str) -> list[ManualImportItem]: ...


# How long to wait for Lidarr to refresh an artist before rescanning anyway.
REFRESH_TIME_LIMIT = 120.0

Progress = Callable[[str], None]


class BridgeTarget(BaseModel):
    """The Lidarr release a source ID should be matched to, when MusicBrainz has no equivalent."""

    lidarr_album_id: int
    release_id: str


class ExtraTarget(BaseModel):
    """The Lidarr album a release with no MusicBrainz equivalent is added to (ADR 0004)."""

    lidarr_album_id: int
    album_id: str
    artist_id: str
    title: str
    recordings: AlbumRecordings
    # The source ID is already an extra release of this album, so its snapshot is rebuilt.
    replace: bool = False
    added_by: str | None = None


class HandoffRefused(Exception):
    """A choice the handoff can't carry out, refused before any tags are written."""


class LidarrHandoff:
    def __init__(
        self,
        client: HandoffClient,
        mappings: MappingRepository,
        paths: PathMapper,
        *,
        extra_releases: ExtraReleaseRepository | None = None,
        upstream: UpstreamClient | None = None,
        refresh_time_limit: float = REFRESH_TIME_LIMIT,
        poll: float = 1.0,
    ):
        self._client = client
        self._mappings = mappings
        self._paths = paths
        self._extra = extra_releases
        self._upstream = upstream
        self._refresh_time_limit = refresh_time_limit
        self._poll = poll

    async def annotate(self, result: MatchResult, lidarr_album_id: int | None) -> None:
        """Mark which matches Lidarr knows, and list the releases of the album they belong to."""
        try:
            album = await self._find_album(result, lidarr_album_id)
            artist = None
            if album is not None:
                artist = album.artist or await self._client.artist(album.artist_id)
        except LidarrError as exc:
            log.warning("couldn't ask Lidarr about MusicBrainz matches", error=str(exc))
            result.lidarr_error = str(exc)
            return
        if album is None:
            return
        releases = {r.foreign_release_id: r for r in album.releases}
        for match in result.matches:
            known = releases.get(match.id)
            match.in_lidarr = known is not None
            match.selected_in_lidarr = known is not None and known.monitored
        result.lidarr_album = LidarrAlbum(
            lidarr_album_id=album.id,
            album_id=album.foreign_album_id,
            title=album.title,
            artist=artist.artist_name if artist else "",
            releases=[
                MusicBrainzRelease(
                    id=r.foreign_release_id,
                    title=r.title,
                    country=", ".join(r.country) or None,
                    track_count=r.track_count or None,
                    release_group_id=album.foreign_album_id,
                    how=MatchHow.LIDARR,
                    in_lidarr=True,
                    selected_in_lidarr=r.monitored,
                )
                for r in album.releases
            ],
        )

    async def _find_album(self, result: MatchResult, lidarr_album_id: int | None) -> Album | None:
        if lidarr_album_id is not None:
            album = await self._client.album(lidarr_album_id)
            if album is not None:
                return album
        groups = dict.fromkeys(m.release_group_id for m in result.matches if m.release_group_id)
        for group in groups:
            if (album := await self._client.album_by_mbid(group)) is not None:
                return album
        return None

    async def prepare_extra(
        self, lidarr_album_id: int, source: str, source_id: str, added_by: str | None = None
    ) -> ExtraTarget:
        """Check that a release can be added to a Lidarr album as its own, before tagging.

        Raises HandoffRefused with a message for the user when it can't.
        """
        if self._extra is None or self._upstream is None:
            raise HandoffRefused("Adding a release to Lidarr needs Downbeet's metadata proxy.")
        mapped = await asyncio.to_thread(self._mappings.get, source_id)
        if mapped is not None:
            raise HandoffRefused(
                f"{source} {source_id} is already mapped to release {mapped.release_id}. Delete "
                "the mapping first to add it as a release of its own."
            )
        try:
            album = await self._client.album(lidarr_album_id)
            artist = None
            if album is not None:
                artist = album.artist or await self._client.artist(album.artist_id)
        except LidarrError as exc:
            raise HandoffRefused(f"Couldn't ask Lidarr about the album: {exc}") from exc
        if album is None or artist is None:
            raise HandoffRefused(f"Lidarr has no album {lidarr_album_id}.")
        existing = await asyncio.to_thread(self._extra.get, source_id)
        if existing is not None and existing.album_id != album.foreign_album_id:
            raise HandoffRefused(
                f"{source} {source_id} is already a release of another album in Lidarr "
                f"({existing.album_id})."
            )
        try:
            recordings = await fetch_album_recordings(self._upstream, album.foreign_album_id)
        except AlbumUnavailable as exc:
            raise HandoffRefused(f"Couldn't read {album.title}'s releases: {exc}") from exc
        # Every track is credited to the album's artist, as Lidarr knows it.
        recordings.artist_id = artist.foreign_artist_id
        return ExtraTarget(
            lidarr_album_id=album.id,
            album_id=album.foreign_album_id,
            artist_id=artist.foreign_artist_id,
            title=album.title,
            recordings=recordings,
            replace=existing is not None,
            added_by=added_by,
        )

    async def after_apply(
        self,
        result: ApplyResult,
        bridge: BridgeTarget | None,
        progress: Progress = lambda _: None,
        extra: ExtraTarget | None = None,
    ) -> list[str]:
        """Hand the tagged files over to Lidarr. Returns notes for the user on what happened."""
        if extra is not None:
            return await self._extra_release(result, extra, progress)
        if result.musicbrainz_artist_id:
            return await self._rescan(result.musicbrainz_artist_id, result.folder, progress)
        if bridge is None:
            return [
                "The files have no MusicBrainz IDs and no Lidarr release was chosen, so Lidarr "
                "won't match them."
            ]
        notes, artist_id = await self._bridge(result, bridge)
        if artist_id is not None:
            notes += await self._rescan(artist_id, result.folder, progress)
        return notes

    async def _extra_release(
        self, result: ApplyResult, extra: ExtraTarget, progress: Progress
    ) -> list[str]:
        """Store the release, then have Lidarr refresh, rescan and, with luck, select it."""
        if self._extra is None or result.extra_release is None:
            return ["The release wasn't built, so it wasn't added to Lidarr."]
        new = NewExtraRelease(
            source=result.source.lower(),
            album_id=extra.album_id,
            artist_id=extra.artist_id,
            release=result.extra_release,
            origin=Origin.UI,
        )
        name = f"{result.source} {new.source_id}"
        try:
            saved, changed = await asyncio.to_thread(
                self._extra.add, new, replace=extra.replace, added_by=extra.added_by
            )
        except ExtraReleaseError as exc:
            return [f"{name} wasn't added to Lidarr: {exc}"]
        log.info("extra release recorded", source_id=saved.source_id, album_id=saved.album_id)
        if not changed:
            notes = [f"{name} was already a release of {extra.title} in Lidarr."]
        elif extra.replace:
            notes = [f"Rebuilt {name}, a release of {extra.title} in Lidarr."]
        else:
            notes = [f"Added {name} to {extra.title} in Lidarr as a release of its own."]
        notes += await self._rescan(extra.artist_id, result.folder, progress, wait=True)
        if self._paths.visible_to_lidarr(result.folder):
            notes.append(await self._selected(extra, saved.source_id, result.folder, name))
        return notes

    async def _selected(self, extra: ExtraTarget, source_id: str, folder: str, name: str) -> str:
        """Whether Lidarr matched every file in the folder to the new release, and if not, why."""
        try:
            unmatched = await self._client.manual_import(self._paths.to_lidarr(Path(folder)))
            album = await self._client.album(extra.lidarr_album_id)
        except LidarrError as exc:
            return f"Couldn't check which release Lidarr matched the files to: {exc}"
        if unmatched:
            reasons = dict.fromkeys(r.reason for item in unmatched for r in item.rejections)
            why = f" It says: {next(iter(reasons)).rstrip('.')}." if reasons else ""
            files = "1 file" if len(unmatched) == 1 else f"{len(unmatched)} files"
            return (
                f"Lidarr hasn't matched {files} to {name} yet.{why} Check its manual import for "
                "the album's folder."
            )
        selected = album.selected_release if album is not None else None
        if selected is not None and selected.foreign_release_id.lower() == source_id.lower():
            return f"Lidarr matched the files to {name} and selected it."
        return (
            f"Lidarr matched the files, but selected another release of {extra.title}. Check the "
            "album in Lidarr."
        )

    async def _rescan(
        self, artist_mbid: str, folder: str, progress: Progress, *, wait: bool = False
    ) -> list[str]:
        if not self._paths.visible_to_lidarr(folder):
            return [
                f"{folder} isn't in a folder Lidarr can see, so Lidarr will only match the files "
                "once they're moved into its library."
            ]
        lidarr_folder = self._paths.to_lidarr(Path(folder))
        try:
            artist = await self._client.artist_by_mbid(artist_mbid)
            if artist is None:
                return ["Lidarr doesn't have the artist, so it wasn't asked to match the files."]
            progress("asking Lidarr to refresh the artist")
            refresh = await self._client.refresh_artist(artist.id)
            lidarr_rescanned = False
            try:
                async with asyncio.timeout(self._refresh_time_limit):
                    refresh = await self._client.wait_for_command(refresh.id, poll=self._poll)
                    lidarr_rescanned = await self._wait_for_lidarrs_rescans(
                        artist.id, lidarr_folder, progress
                    )
            except TimeoutError:
                if refresh.finished:
                    # Another rescan now would race Lidarr's, which is still walking the folder.
                    log.warning("Lidarr's own rescan is taking a while", folder=lidarr_folder)
                    return [
                        f"Asked Lidarr to refresh {artist.artist_name}. It's still rescanning, "
                        f"and should match the files in {lidarr_folder} when it's done."
                    ]
                log.warning("Lidarr's artist refresh is taking a while", artist=artist.artist_name)
            if lidarr_rescanned:
                progress("checking for files Lidarr hasn't matched")
                if not await self._client.manual_import(lidarr_folder):
                    log.info(
                        "Lidarr's own rescan matched the files",
                        artist=artist.artist_name,
                        folder=lidarr_folder,
                    )
                    return [
                        f"Asked Lidarr to refresh {artist.artist_name}. Its own rescan matched "
                        f"the files in {lidarr_folder}."
                    ]
            progress("asking Lidarr to rescan the folder")
            # Lidarr may have scanned the files before, unmatched, so it must look again.
            rescan = await self._client.rescan_folders([lidarr_folder], unmatched_too=True)
            if wait:
                try:
                    async with asyncio.timeout(self._refresh_time_limit):
                        await self._client.wait_for_command(rescan.id, poll=self._poll)
                except TimeoutError:
                    log.warning("Lidarr's rescan is taking a while", folder=lidarr_folder)
        except LidarrError as exc:
            log.warning("couldn't hand an album over to Lidarr", folder=folder, error=str(exc))
            return [f"Couldn't ask Lidarr to match the files: {exc}"]
        log.info(
            "asked Lidarr to refresh and rescan",
            artist=artist.artist_name,
            folder=lidarr_folder,
            refresh=refresh.status,
        )
        return [
            f"Asked Lidarr to refresh {artist.artist_name} and rescan {lidarr_folder}, so it "
            "matches the files."
        ]

    async def _wait_for_lidarrs_rescans(
        self, artist_id: int, lidarr_folder: str, progress: Progress
    ) -> bool:
        """Wait until no rescan of Lidarr's own covers the folder. Returns whether one ran.

        Lidarr queues its own rescans, after a refresh that changes an album's metadata and when
        its root folder watcher sees files change. It runs rescans side by side, and two scanning
        the same new files both try to add them, which fails on Lidarr's unique track file paths.
        """
        waited = False
        while running := await self._rescans_covering(artist_id, lidarr_folder):
            if not waited:
                progress("waiting for Lidarr's own rescan")
            waited = True
            for command in running:
                await self._client.wait_for_command(command.id, poll=self._poll)
            # One rescan finishing can be followed by another, so look again after a moment.
            await asyncio.sleep(self._poll)
        return waited

    async def _rescans_covering(self, artist_id: int, lidarr_folder: str) -> list[Command]:
        folder = PurePosixPath(lidarr_folder)
        return [
            c
            for c in await self._client.commands()
            if c.name == "RescanFolders"
            and not c.finished
            and (
                not (folders := c.body.get("folders"))
                or any(folder.is_relative_to(f) for f in folders)
            )
            and (not (artists := c.body.get("artistIds")) or artist_id in artists)
        ]

    async def _bridge(
        self, result: ApplyResult, bridge: BridgeTarget
    ) -> tuple[list[str], str | None]:
        """Records the mapping. Returns notes, and the artist to refresh when it was recorded."""
        source_id = result.source_album_id or result.mb_albumid
        try:
            album = await self._client.album(bridge.lidarr_album_id)
            if album is None:
                return [
                    f"Lidarr has no album {bridge.lidarr_album_id}, so no mapping was recorded."
                ], None
            if not any(r.foreign_release_id == bridge.release_id for r in album.releases):
                return [f"{album.title} in Lidarr has no release {bridge.release_id}."], None
            artist = album.artist or await self._client.artist(album.artist_id)
        except LidarrError as exc:
            log.warning("couldn't record a bridge mapping", source_id=source_id, error=str(exc))
            return [f"Couldn't ask Lidarr about the album, so no mapping was recorded: {exc}"], None
        if artist is None:
            return [f"Lidarr has no artist for {album.title}, so no mapping was recorded."], None
        new = NewMapping(
            source_id=source_id,
            source=result.source.lower(),
            release_id=bridge.release_id,
            album_id=album.foreign_album_id,
            artist_id=artist.foreign_artist_id,
            origin=Origin.UI,
        )
        try:
            mapping, changed = await asyncio.to_thread(self._mappings.add, new)
        except MappingError as exc:
            return [f"No mapping was recorded: {exc}"], None
        log.info(
            "bridge mapping recorded",
            source_id=mapping.source_id,
            release_id=mapping.release_id,
            changed=changed,
        )
        return [
            f"Recorded {result.source} {source_id} as a release of {album.title} in Lidarr."
        ], mapping.artist_id
