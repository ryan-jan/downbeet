"""The library index: every album Lidarr has files for, and the release ID those files carry.

A scan asks Lidarr for its albums with files and reads one file of each for its release tag, then
replaces the index in one go. A whole-library pass lists and filters the index and queues albums
into the inbox from it, which costs no Lidarr, file or metadata source requests (#19).
"""

import asyncio
import posixpath
from pathlib import PurePosixPath
from typing import Protocol

import mediafile
import structlog

from downbeet.folders import album_folder_of
from downbeet.jobs import JobReport, JobRunner, run_reporting
from downbeet.lidarr import Album, Artist, PathMapper, TrackFile
from downbeet.store.inbox import InboxRepository, InboxSource, NewInboxItem
from downbeet.store.library import LibraryAlbum, LibraryRepository, NewLibraryAlbum
from downbeet.tags import read_release_tags

log = structlog.get_logger(__name__)


class LibraryLidarr(Protocol):
    async def artists(self) -> list[Artist]: ...
    async def albums(self, artist_id: int) -> list[Album]: ...
    async def track_files(self, album_id: int) -> list[TrackFile]: ...


class LibraryScanReport(JobReport):
    albums_total: int = 0
    albums_seen: int = 0
    unreadable: int = 0


def album_folder(files: list[TrackFile]) -> str:
    """The folder holding an album's files, as Lidarr sees it: the deepest one they share.

    An album whose files are all in one disc folder still gets the folder above it.
    """
    shared = posixpath.commonpath([posixpath.dirname(f.path) for f in files])
    return str(album_folder_of(PurePosixPath(shared)))


class LibraryScan:
    def __init__(self, lidarr: LibraryLidarr, repo: LibraryRepository, paths: PathMapper):
        self._lidarr = lidarr
        self._repo = repo
        self._paths = paths

    async def run(self, report: LibraryScanReport) -> None:
        async def body() -> None:
            work: list[tuple[Artist, Album]] = []
            for artist in await self._lidarr.artists():
                for album in await self._lidarr.albums(artist.id):
                    if album.statistics and album.statistics.track_file_count > 0:
                        work.append((artist, album))
            report.albums_total = len(work)
            log.info("library scan started", albums=len(work))
            found: list[NewLibraryAlbum] = []
            for artist, album in work:
                entry = await self._album(artist, album)
                report.albums_seen += 1
                if entry is None:
                    continue
                if entry.read_error:
                    report.unreadable += 1
                found.append(entry)
            # Only a finished scan replaces the index, so a failed one leaves the last good one.
            await asyncio.to_thread(self._repo.replace, found)

        await run_reporting(report, "library scan", body)
        log.info(
            "library scan finished",
            state=report.state,
            albums=report.albums_seen,
            unreadable=report.unreadable,
        )

    async def _album(self, artist: Artist, album: Album) -> NewLibraryAlbum | None:
        files = await self._lidarr.track_files(album.id)
        if not files:
            return None
        lidarr_folder = album_folder(files)
        release = album.selected_release
        first = self._paths.to_local(sorted(f.path for f in files)[0])
        release_tag = source_tag = error = None
        try:
            release_tag, source_tag = await asyncio.to_thread(read_release_tags, first)
        except (OSError, mediafile.UnreadableFileError) as exc:
            error = f"{type(exc).__name__}: {exc}"
        return NewLibraryAlbum(
            lidarr_album_id=album.id,
            lidarr_artist_id=artist.id,
            artist_name=artist.artist_name,
            artist_id=artist.foreign_artist_id,
            title=album.title,
            album_id=album.foreign_album_id,
            release_id=release.foreign_release_id if release else None,
            release_title=release.title if release else None,
            file_count=len(files),
            lidarr_folder=lidarr_folder,
            folder=str(self._paths.to_local(lidarr_folder)),
            release_tag=release_tag,
            source_tag=source_tag,
            read_error=error,
        )


def library_scan_runner(scan: LibraryScan) -> "JobRunner[LibraryScanReport]":
    return JobRunner(scan, LibraryScanReport)


def queue(inbox: InboxRepository, albums: list[LibraryAlbum]) -> tuple[int, int, int]:
    """Puts albums in the inbox with the `library` source. Looks nothing up.

    Returns how many were added, how many were already open, and how many kept an earlier decision
    (tagged or skipped), which a repeated bulk add never undoes.
    """
    added = already = kept = 0
    for album in albums:
        item, created = inbox.upsert(
            NewInboxItem(
                folder=album.folder,
                source=InboxSource.LIBRARY,
                lidarr_folder=album.lidarr_folder,
                file_count=album.file_count,
                artist_name=album.artist_name,
                album_title=album.title,
                lidarr_artist_id=album.lidarr_artist_id,
                lidarr_album_id=album.lidarr_album_id,
                guess_album_id=album.album_id,
                guess_release_id=album.release_id,
            ),
            reopen_matched=True,
        )
        if created:
            added += 1
        elif item.state in ("tagged", "skipped"):
            kept += 1
        else:
            already += 1
    return added, already, kept
