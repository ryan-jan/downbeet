"""Tagging API. Candidate searches and applies run as jobs, with progress as Server-Sent Events."""

import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Self

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator, model_validator
from starlette.status import (
    HTTP_202_ACCEPTED,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
    HTTP_503_SERVICE_UNAVAILABLE,
)

from downbeet.auth import Principal
from downbeet.folders import InvalidFolder
from downbeet.handoff import BridgeTarget, HandoffRefused
from downbeet.tagging.models import PluginStatus
from downbeet.tagging.service import JobKind, TaggingJob, TaggingService
from downbeet.tagging.supervisor import WorkerState, WorkerSupervisor

router = APIRouter(prefix="/api/tagging", tags=["tagging"])


class PreviewRequest(BaseModel):
    folder: str
    artist: str | None = Field(default=None, description="Search again by artist, with album.")
    album: str | None = Field(default=None, description="Search again by album, with artist.")
    source_ids: list[str] = Field(
        default_factory=list, description="Search again by release IDs from any source."
    )


class MatchRequest(BaseModel):
    folder: str
    source: str = Field(description="The candidate's source. Only Discogs is supported.")
    album_id: str = Field(description="The candidate's release ID at that source.")
    lidarr_album_id: int | None = Field(
        default=None, description="The Lidarr album the folder probably is, to list its releases."
    )


def _mbid(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise ValueError("must be a MusicBrainz ID (a UUID)") from None


class ApplyRequest(BaseModel):
    folder: str
    source: str = Field(description="The candidate's source, for example Discogs.")
    album_id: str = Field(description="The candidate's release ID at that source.")
    musicbrainz_release_id: str | None = Field(
        default=None,
        description="The MusicBrainz release confirmed as the same pressing. Its IDs are written "
        "over the other source's.",
    )
    no_musicbrainz_release: bool = Field(
        default=False, description="Confirms MusicBrainz has no equivalent of the release."
    )
    lidarr_album_id: int | None = Field(
        default=None, description="With no MusicBrainz equivalent, the Lidarr album to bridge to."
    )
    lidarr_release_id: str | None = Field(
        default=None, description="The release of that Lidarr album the files should match."
    )
    extra_release: bool = Field(
        default=False,
        description="With no MusicBrainz equivalent, add the release to the Lidarr album as a "
        "release of its own (ADR 0004) instead of matching one of its releases.",
    )

    _check_ids = field_validator("musicbrainz_release_id", "lidarr_release_id")(_mbid)

    @model_validator(mode="after")
    def _confirmed(self) -> Self:
        # ADR 0002. Another source's release only goes on the files once the user has said
        # which MusicBrainz release it is, or that there isn't one.
        if self.source == "MusicBrainz":
            if (
                self.musicbrainz_release_id
                or self.no_musicbrainz_release
                or self.bridge
                or self.extra_release
            ):
                raise ValueError("a MusicBrainz release needs no MusicBrainz confirmation")
            return self
        if bool(self.musicbrainz_release_id) == self.no_musicbrainz_release:
            raise ValueError(
                "confirm the matching MusicBrainz release with musicbrainz_release_id, or that "
                "there's none with no_musicbrainz_release"
            )
        if self.extra_release:
            if not self.no_musicbrainz_release or self.lidarr_album_id is None:
                raise ValueError(
                    "extra_release needs no_musicbrainz_release and the lidarr_album_id to add "
                    "it to"
                )
            if self.lidarr_release_id is not None:
                raise ValueError("choose a Lidarr release or extra_release, not both")
            return self
        if (self.lidarr_album_id is None) != (self.lidarr_release_id is None):
            raise ValueError("lidarr_album_id and lidarr_release_id go together")
        if self.bridge and not self.no_musicbrainz_release:
            raise ValueError("the bridge is only for releases with no MusicBrainz equivalent")
        return self

    @property
    def bridge(self) -> BridgeTarget | None:
        if self.lidarr_album_id is None or self.lidarr_release_id is None:
            return None
        return BridgeTarget(lidarr_album_id=self.lidarr_album_id, release_id=self.lidarr_release_id)


class TaggingStatus(BaseModel):
    configured: bool
    worker: WorkerState | None = None
    error: str | None = None
    restarts: int = 0
    roots: list[str] = Field(default_factory=list)
    plugins: PluginStatus | None = None
    missing_plugins: list[str] = Field(default_factory=list)


def _service(request: Request) -> TaggingService:
    service: TaggingService | None = request.app.state.tagging
    if service is None:
        raise HTTPException(
            HTTP_503_SERVICE_UNAVAILABLE,
            "Tagging is off. Set DOWNBEET_BEETS_CONFIG_DIR to the folder holding your beets "
            "config.yaml.",
        )
    return service


def status(request: Request) -> TaggingStatus:
    service: TaggingService | None = request.app.state.tagging
    supervisor: WorkerSupervisor | None = request.app.state.tagging_worker
    if service is None or supervisor is None:
        return TaggingStatus(configured=False)
    return TaggingStatus(
        configured=True,
        worker=supervisor.state,
        error=supervisor.error,
        restarts=supervisor.restarts,
        roots=[str(r) for r in service.roots],
        plugins=service.plugins,
        missing_plugins=service.plugins.missing if service.plugins else [],
    )


@router.get("/status")
def tagging_status(request: Request) -> TaggingStatus:
    return status(request)


@router.post("/preview", status_code=HTTP_202_ACCEPTED, responses={422: {}, 503: {}})
async def start_preview(request: Request, body: PreviewRequest) -> TaggingJob:
    """Search every enabled source for candidates. Follow the job for its progress and result."""
    service = _service(request)
    try:
        return await service.preview(body.folder, body.artist, body.album, body.source_ids)
    except InvalidFolder as exc:
        raise HTTPException(HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


@router.post("/match", status_code=HTTP_202_ACCEPTED, responses={422: {}, 503: {}})
async def start_match(request: Request, body: MatchRequest) -> TaggingJob:
    """Look for MusicBrainz releases that are the same pressing as a candidate (ADR 0002).

    Tries the release's Discogs link in MusicBrainz, then its barcode, then its catalogue number.
    With Lidarr connected, the result also lists the releases of the matching Lidarr album.
    """
    service = _service(request)
    try:
        return await service.match(body.folder, body.source, body.album_id, body.lidarr_album_id)
    except InvalidFolder as exc:
        raise HTTPException(HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


@router.post("/apply", status_code=HTTP_202_ACCEPTED, responses={409: {}, 422: {}, 503: {}})
async def start_apply(request: Request, body: ApplyRequest) -> TaggingJob:
    """Apply a chosen candidate through beets' import pipeline and write the tags in place.

    A release from a source other than MusicBrainz needs the matching MusicBrainz release
    confirmed, or confirmation that there isn't one. Afterwards Lidarr, when connected, is asked
    to refresh the artist. A bridge mapping is recorded if a Lidarr release was given, or the
    release is added to the Lidarr album as its own with extra_release.
    """
    service = _service(request)
    if (body.bridge is not None or body.extra_release) and service.handoff is None:
        raise HTTPException(
            HTTP_422_UNPROCESSABLE_CONTENT,
            "Choosing a Lidarr release needs Lidarr. Set DOWNBEET_LIDARR_URL and "
            "DOWNBEET_LIDARR_API_KEY.",
        )
    extra = None
    if body.extra_release and service.handoff is not None and body.lidarr_album_id is not None:
        principal: Principal | None = getattr(request.state, "principal", None)
        try:
            # Checked before any tags are written, so a refusal leaves the files alone.
            extra = await service.handoff.prepare_extra(
                body.lidarr_album_id,
                body.source,
                body.album_id,
                principal.user.username if principal else None,
            )
        except HandoffRefused as exc:
            raise HTTPException(HTTP_409_CONFLICT, str(exc)) from exc
    try:
        return await service.apply(
            body.folder,
            body.source,
            body.album_id,
            body.musicbrainz_release_id,
            body.bridge,
            extra,
        )
    except InvalidFolder as exc:
        raise HTTPException(HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


@router.get("/jobs")
def list_jobs(
    request: Request, folder: str | None = None, kind: JobKind | None = None
) -> list[TaggingJob]:
    """Recent jobs, newest first, so a page can show a folder's last search again."""
    resolved = folder
    if folder is not None:
        try:
            resolved = str(Path(folder).resolve())
        except (OSError, RuntimeError):
            return []
    return _service(request).find(resolved, kind)


def _job(request: Request, job_id: str) -> TaggingJob:
    job = _service(request).get(job_id)
    if job is None:
        raise HTTPException(HTTP_404_NOT_FOUND, f"no tagging job {job_id}")
    return job


@router.get("/jobs/{job_id}", responses={404: {}})
def get_job(request: Request, job_id: str) -> TaggingJob:
    return _job(request, job_id)


@router.get("/jobs/{job_id}/events", responses={404: {}})
async def job_events(request: Request, job_id: str) -> StreamingResponse:
    """The job's events as Server-Sent Events: queued, progress, then completed or failed."""
    job = _job(request, job_id)

    async def stream() -> AsyncIterator[str]:
        async for event in job.events():
            yield f"event: {event.event}\ndata: {json.dumps(event.data)}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
