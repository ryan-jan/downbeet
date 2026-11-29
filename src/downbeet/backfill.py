"""Record the tagging choices already in a library.

For every album Lidarr has files for, read the release tag on those files. Where the files agree on
a value that isn't the release Lidarr matched them to, the pair is exactly the mapping Downbeet
needs. Files are only ever read.

beets writes the chosen release's ID into `mb_albumid` (MUSICBRAINZ_ALBUMID) whatever the source,
for example a Discogs release number. That's also the tag Lidarr reads, so it's the only one that
matters here. beets keeps `discogs_albumid` in its own database, not in files.
"""

import asyncio
import contextlib
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol

import mediafile
import structlog
from pydantic import BaseModel, Field, ValidationError

from downbeet.lidarr import Album, Artist, LidarrError, PathMapper, Track, TrackFile
from downbeet.store import (
    InvalidMapping,
    MappingConflict,
    MappingRepository,
    NewMapping,
    Origin,
)

log = structlog.get_logger(__name__)


class BackfillLidarr(Protocol):
    async def artists(self) -> list[Artist]: ...
    async def albums(self, artist_id: int) -> list[Album]: ...
    async def track_files(self, album_id: int) -> list[TrackFile]: ...
    async def tracks(
        self, *, album_id: int | None = None, album_release_id: int | None = None
    ) -> list[Track]: ...


class Refresher(Protocol):
    def request(self, artist_mbids: Iterable[str]) -> None: ...


class Outcome(StrEnum):
    ADDED = "added"
    WOULD_ADD = "would_add"
    ALREADY_RECORDED = "already_recorded"
    MATCHES_RELEASE = "matches_release"
    SKIPPED = "skipped"
    CONFLICT = "conflict"


class AlbumResult(BaseModel):
    artist: str
    album: str
    album_id: str
    release_id: str | None = None
    source_id: str | None = None
    outcome: Outcome
    reason: str | None = None


class State(StrEnum):
    IDLE = "idle"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class BackfillReport(BaseModel):
    state: State = State.IDLE
    dry_run: bool = False
    started_at: datetime | None = None
    finished_at: datetime | None = None
    albums_total: int = 0
    albums_seen: int = 0
    counts: dict[Outcome, int] = Field(default_factory=lambda: dict.fromkeys(Outcome, 0))
    # Albums whose files already carry their release's own ID are only counted, not listed.
    results: list[AlbumResult] = Field(default_factory=list)
    error: str | None = None

    def record(self, result: AlbumResult) -> None:
        self.albums_seen += 1
        self.counts[result.outcome] += 1
        if result.outcome is not Outcome.MATCHES_RELEASE:
            self.results.append(result)


def _read_release_tag(path: Path) -> str | None:
    value = mediafile.MediaFile(path).mb_albumid
    return value.strip() or None if isinstance(value, str) else None


def _source_for(source_id: str) -> str:
    # Files don't say which database beets used. A UUID is MusicBrainz, and the rest (Discogs,
    # Deezer, Tidal and so on) can't be told apart from the value alone.
    try:
        uuid.UUID(source_id)
    except ValueError:
        return "unknown"
    return "musicbrainz"


class Backfill:
    def __init__(
        self,
        lidarr: BackfillLidarr,
        repo: MappingRepository,
        paths: PathMapper,
        refresh: Refresher | None,
    ):
        self._lidarr = lidarr
        self._repo = repo
        self._paths = paths
        self._refresh = refresh

    async def run(self, report: BackfillReport) -> None:
        """Work through every album with files, updating `report` as it goes."""
        report.state = State.RUNNING
        report.started_at = datetime.now(UTC)
        gained: set[str] = set()
        try:
            work: list[tuple[Artist, Album]] = []
            for artist in await self._lidarr.artists():
                for album in await self._lidarr.albums(artist.id):
                    if album.statistics and album.statistics.track_file_count > 0:
                        work.append((artist, album))
            report.albums_total = len(work)
            log.info("backfill started", albums=len(work), dry_run=report.dry_run)

            for artist, album in work:
                result = await self._album(artist, album, report.dry_run)
                report.record(result)
                if result.outcome is Outcome.ADDED:
                    gained.add(artist.foreign_artist_id)
                if result.outcome in (Outcome.ADDED, Outcome.CONFLICT, Outcome.WOULD_ADD):
                    log.info("backfill", **result.model_dump(exclude_none=True))
            report.state = State.COMPLETED
        except LidarrError as exc:
            report.state = State.FAILED
            report.error = str(exc)
            log.warning("backfill failed", error=str(exc))
        except Exception as exc:
            # A bug must end the run as failed. Left running, clients would poll forever.
            report.state = State.FAILED
            report.error = f"unexpected error: {type(exc).__name__}: {exc}"
            log.exception("backfill failed unexpectedly")
        finally:
            if report.state is State.RUNNING:  # cancelled on shutdown
                report.state = State.FAILED
                report.error = "stopped before it finished"
            report.finished_at = datetime.now(UTC)
            # Refresh whatever gained mappings, even if the run stopped part way.
            if gained and self._refresh is not None:
                self._refresh.request(gained)
            log.info("backfill finished", state=report.state, counts=report.counts)

    async def _album(self, artist: Artist, album: Album, dry_run: bool) -> AlbumResult:
        release = album.selected_release
        about = {
            "artist": artist.artist_name,
            "album": album.title,
            "album_id": album.foreign_album_id,
            "release_id": release.foreign_release_id if release else None,
        }
        if release is None:
            return AlbumResult(
                **about, outcome=Outcome.SKIPPED, reason="Lidarr has no selected release"
            )

        files = await self._lidarr.track_files(album.id)
        if not files:
            return AlbumResult(**about, outcome=Outcome.SKIPPED, reason="Lidarr lists no files")
        on_release = await self._lidarr.tracks(album_release_id=release.id)
        if {t.track_file_id for t in on_release if t.has_file} != {f.id for f in files}:
            return AlbumResult(
                **about,
                outcome=Outcome.SKIPPED,
                reason="the files don't all belong to the selected release",
            )

        try:
            values = await asyncio.to_thread(
                lambda: [_read_release_tag(self._paths.to_local(f.path)) for f in files]
            )
        except (OSError, mediafile.UnreadableFileError) as exc:
            return AlbumResult(
                **about,
                outcome=Outcome.SKIPPED,
                reason=f"can't read the files ({type(exc).__name__}: {exc}). "
                "Check DOWNBEET_PATH_MAPPINGS.",
            )

        present = {v for v in values if v}
        if not present:
            return AlbumResult(
                **about, outcome=Outcome.SKIPPED, reason="the files have no release tag"
            )
        if None in values:
            return AlbumResult(
                **about, outcome=Outcome.SKIPPED, reason="some files have no release tag"
            )
        if len({v.lower() for v in present}) > 1:
            return AlbumResult(
                **about,
                outcome=Outcome.SKIPPED,
                reason=f"the files disagree: {', '.join(sorted(present))}",
            )

        (source_id,) = present
        about["source_id"] = source_id
        if source_id.lower() == release.foreign_release_id.lower():
            return AlbumResult(**about, outcome=Outcome.MATCHES_RELEASE)
        others = {r.foreign_release_id.lower() for r in album.releases if r.id != release.id}
        if source_id.lower() in others:
            return AlbumResult(
                **about,
                outcome=Outcome.SKIPPED,
                reason="the tag names another release of this album, which Lidarr finds itself",
            )

        try:
            new = NewMapping(
                source_id=source_id,
                source=_source_for(source_id),
                release_id=release.foreign_release_id,
                album_id=album.foreign_album_id,
                artist_id=artist.foreign_artist_id,
                origin=Origin.BACKFILL,
            )
        except ValidationError as exc:
            why = "; ".join(e["msg"] for e in exc.errors())
            return AlbumResult(**about, outcome=Outcome.SKIPPED, reason=why)

        recorded: tuple[Outcome, str | None] = await asyncio.to_thread(self._record, new, dry_run)
        outcome, reason = recorded
        return AlbumResult(**about, outcome=outcome, reason=reason)

    def _record(self, new: NewMapping, dry_run: bool) -> tuple[Outcome, str | None]:
        existing = self._repo.get(new.source_id)
        if existing is not None and existing.release_id != new.release_id:
            return Outcome.CONFLICT, f"already mapped to release {existing.release_id}, left as is"
        if existing is not None:
            return Outcome.ALREADY_RECORDED, None
        if dry_run:
            return Outcome.WOULD_ADD, None
        try:
            _, changed = self._repo.add(new)
        except MappingConflict as exc:  # recorded by someone else since the check above
            return Outcome.CONFLICT, str(exc)
        except InvalidMapping as exc:
            return Outcome.SKIPPED, str(exc)
        return (Outcome.ADDED if changed else Outcome.ALREADY_RECORDED), None


class BackfillRunner:
    """Runs at most one backfill at a time in the background and keeps the last report."""

    def __init__(self, backfill: Backfill):
        self._backfill = backfill
        self.report = BackfillReport()
        self._task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self, *, dry_run: bool) -> BackfillReport:
        if self.running:
            raise RuntimeError("a backfill is already running")
        self.report = BackfillReport(dry_run=dry_run, state=State.RUNNING)
        self._task = asyncio.get_running_loop().create_task(self._backfill.run(self.report))
        return self.report

    async def wait(self) -> BackfillReport:
        if self._task is not None:
            await self._task
        return self.report

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
