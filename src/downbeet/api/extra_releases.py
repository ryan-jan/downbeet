"""Admin endpoints for extra releases (ADR 0004).

Deleting one with files on it would make Lidarr drop the release and scatter its files, so a
delete first asks Lidarr whether any of its tracks have files.
"""

from typing import Annotated

import structlog
from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.status import (
    HTTP_200_OK,
    HTTP_201_CREATED,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
    HTTP_503_SERVICE_UNAVAILABLE,
)

from downbeet.auth import Principal
from downbeet.lidarr import LidarrClient, LidarrError, RefreshTrigger
from downbeet.settings import Settings
from downbeet.store import (
    ExtraRelease,
    ExtraReleaseConflict,
    ExtraReleaseNotFound,
    ExtraReleaseRepository,
    InvalidExtraRelease,
    NewExtraRelease,
)

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/api/extra-releases", tags=["extra releases"])


class ExtraReleaseOut(ExtraRelease):
    lidarr_album_url: str | None = None


class Conflict(BaseModel):
    detail: str
    existing: ExtraRelease


def _out(request: Request, release: ExtraRelease) -> ExtraReleaseOut:
    settings: Settings = request.app.state.settings
    return ExtraReleaseOut(
        **release.model_dump(), lidarr_album_url=settings.lidarr_album_url(release.album_id)
    )


def _repo(request: Request) -> ExtraReleaseRepository:
    repo: ExtraReleaseRepository = request.app.state.extra_releases
    return repo


def _refresh(request: Request, *artist_ids: str) -> None:
    trigger: RefreshTrigger | None = request.app.state.refresh
    if trigger is not None:
        trigger.request(artist_ids)


@router.get("")
def list_extra_releases(
    request: Request, album_id: str | None = None, artist_id: str | None = None
) -> list[ExtraReleaseOut]:
    found = _repo(request).find(album_id=album_id, artist_id=artist_id)
    return [_out(request, r) for r in found]


@router.get("/{source_id:path}", responses={404: {}})
def get_extra_release(request: Request, source_id: str) -> ExtraReleaseOut:
    release = _repo(request).get(source_id)
    if release is None:
        raise HTTPException(HTTP_404_NOT_FOUND, str(ExtraReleaseNotFound(source_id)))
    return _out(request, release)


@router.post(
    "",
    status_code=HTTP_201_CREATED,
    response_model=ExtraRelease,
    responses={200: {"description": "Already recorded"}, 409: {"model": Conflict}, 422: {}},
)
def add_extra_release(
    request: Request,
    response: Response,
    new: NewExtraRelease,
    replace: Annotated[bool, Query(description="Replace an existing snapshot")] = False,
) -> ExtraRelease | JSONResponse:
    repo = _repo(request)
    previous = repo.get(new.source_id) if replace else None
    principal: Principal | None = getattr(request.state, "principal", None)
    try:
        release, changed = repo.add(
            new, replace=replace, added_by=principal.user.username if principal else None
        )
    except ExtraReleaseConflict as exc:
        return JSONResponse(
            Conflict(detail=str(exc), existing=exc.existing).model_dump(mode="json", by_alias=True),
            status_code=HTTP_409_CONFLICT,
        )
    except InvalidExtraRelease as exc:
        raise HTTPException(HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    if not changed:
        response.status_code = HTTP_200_OK
        return release
    log.info(
        "extra release recorded",
        source_id=release.source_id,
        album_id=release.album_id,
        replaced=previous is not None,
    )
    moved_from = [previous.artist_id] if previous else []
    _refresh(request, *dict.fromkeys([release.artist_id, *moved_from]))
    return release


async def _tracks_with_files(lidarr: LidarrClient, release: ExtraRelease) -> int:
    """How many of the release's tracks have files in Lidarr. 0 when Lidarr doesn't have it."""
    album = await lidarr.album_by_mbid(release.album_id)
    if album is None:
        return 0
    wanted = release.source_id.lower()
    found = next((r for r in album.releases if r.foreign_release_id.lower() == wanted), None)
    if found is None:
        return 0
    tracks = await lidarr.tracks(album_release_id=found.id)
    return sum(1 for t in tracks if t.has_file)


@router.delete("/{source_id:path}", responses={404: {}, 409: {}, 503: {}})
async def delete_extra_release(
    request: Request,
    source_id: str,
    force: Annotated[
        bool,
        Query(
            description="Delete without asking Lidarr, when Downbeet can't reach it. Never "
            "overrides Lidarr reporting files on the release."
        ),
    ] = False,
) -> ExtraRelease:
    repo = _repo(request)
    release = await run_in_threadpool(repo.get, source_id)
    if release is None:
        raise HTTPException(HTTP_404_NOT_FOUND, str(ExtraReleaseNotFound(source_id)))
    lidarr: LidarrClient | None = request.app.state.lidarr
    if lidarr is None and not force:
        raise HTTPException(
            HTTP_409_CONFLICT,
            "Downbeet isn't connected to Lidarr, so it can't check that no files are on this "
            "release. Deleting one with files makes Lidarr scatter them. Delete with force if "
            "you're sure.",
        )
    if lidarr is not None:
        try:
            with_files = await _tracks_with_files(lidarr, release)
        except LidarrError as exc:
            if not force:
                raise HTTPException(
                    HTTP_503_SERVICE_UNAVAILABLE,
                    f"Couldn't ask Lidarr whether files are on this release: {exc}",
                ) from exc
            with_files = 0
        if with_files:
            raise HTTPException(
                HTTP_409_CONFLICT,
                f"Lidarr has files on {with_files} of this release's tracks. Deleting it would "
                "make Lidarr drop the release and scatter them. Retag the files or delete them "
                "in Lidarr first.",
            )
    try:
        deleted = await run_in_threadpool(repo.delete, release.source_id)
    except ExtraReleaseNotFound as exc:
        raise HTTPException(HTTP_404_NOT_FOUND, str(exc)) from exc
    log.info("extra release deleted", source_id=deleted.source_id, forced=force)
    _refresh(request, deleted.artist_id)
    return deleted
