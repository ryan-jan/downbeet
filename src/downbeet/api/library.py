"""Library API: Lidarr's albums with files, from Downbeet's index, and queueing them for tagging."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from starlette.status import (
    HTTP_202_ACCEPTED,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
    HTTP_503_SERVICE_UNAVAILABLE,
)

from downbeet.jobs import JobRunner
from downbeet.library import LibraryScanReport, queue
from downbeet.store import InboxRepository
from downbeet.store.library import LibraryAlbum, LibraryArtist, LibraryRepository

router = APIRouter(prefix="/api/library", tags=["library"])

MAX_PAGE = 500


class LibraryListing(BaseModel):
    total: int
    albums: list[LibraryAlbum]
    scanned_at: datetime | None = None


class QueueRequest(BaseModel):
    album_ids: list[int] | None = Field(
        default=None, description="Lidarr album IDs to queue. Leave out to queue the filter."
    )
    matching: bool = Field(
        default=False,
        description="Queue every album matching the filters below. Guards against queueing the "
        "whole library by accident.",
    )
    artist_id: int | None = None
    q: str | None = None
    other_source: bool | None = None


class QueueResult(BaseModel):
    added: int
    already_open: int
    kept_decision: int = Field(description="Albums already tagged or skipped, left as they were.")


def _repo(request: Request) -> LibraryRepository:
    repo: LibraryRepository = request.app.state.library
    return repo


def _runner(request: Request) -> "JobRunner[LibraryScanReport]":
    runner: JobRunner[LibraryScanReport] | None = request.app.state.library_scan
    if runner is None:
        raise HTTPException(
            HTTP_503_SERVICE_UNAVAILABLE,
            "The library comes from Lidarr. Set DOWNBEET_LIDARR_URL and DOWNBEET_LIDARR_API_KEY.",
        )
    return runner


@router.get("")
def list_albums(
    request: Request,
    artist_id: int | None = None,
    q: Annotated[str | None, Query(description="Part of an artist or album name.")] = None,
    other_source: Annotated[
        bool | None,
        Query(
            description="true for albums tagged from a source other than MusicBrainz, false for "
            "the rest."
        ),
    ] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 100,
) -> LibraryListing:
    """Albums from the last library scan, by artist then title. Reads no files and asks no one."""
    repo = _repo(request)
    page = repo.find(
        artist_id=artist_id, search=q, other_source=other_source, offset=offset, limit=limit
    )
    return LibraryListing(total=page.total, albums=page.albums, scanned_at=repo.last_scanned())


@router.get("/artists")
def list_artists(request: Request) -> list[LibraryArtist]:
    return _repo(request).artists()


@router.get("/scan", responses={503: {}})
def scan_status(request: Request) -> LibraryScanReport:
    return _runner(request).report


@router.post("/scan", status_code=HTTP_202_ACCEPTED, responses={409: {}, 503: {}})
async def start_scan(request: Request) -> LibraryScanReport:
    """Rebuild the index from Lidarr, reading one file of each album for its release ID."""
    runner = _runner(request)
    if runner.running:
        raise HTTPException(HTTP_409_CONFLICT, "a library scan is already running")
    return runner.start()


@router.post("/queue", responses={422: {}})
def queue_albums(request: Request, body: QueueRequest) -> QueueResult:
    """Put albums in the inbox to be tagged again. Nothing is looked up until one is opened."""
    repo = _repo(request)
    albums: list[LibraryAlbum]
    if body.album_ids is not None:
        albums = repo.by_ids(body.album_ids)
    elif body.matching:
        page = repo.find(artist_id=body.artist_id, search=body.q, other_source=body.other_source)
        albums = page.albums
    else:
        raise HTTPException(
            HTTP_422_UNPROCESSABLE_CONTENT, "give album_ids, or matching: true to queue the filter"
        )
    inbox: InboxRepository = request.app.state.inbox
    added, already, kept = queue(inbox, albums)
    return QueueResult(added=added, already_open=already, kept_decision=kept)
