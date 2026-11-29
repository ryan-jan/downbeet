"""Tagging API. Candidate searches and applies run as jobs, with progress as Server-Sent Events."""

import json
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.status import (
    HTTP_202_ACCEPTED,
    HTTP_404_NOT_FOUND,
    HTTP_422_UNPROCESSABLE_CONTENT,
    HTTP_503_SERVICE_UNAVAILABLE,
)

from downbeet.folders import InvalidFolder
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


class ApplyRequest(BaseModel):
    folder: str
    source: str = Field(description="The candidate's source, for example Discogs.")
    album_id: str = Field(description="The candidate's release ID at that source.")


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


@router.post("/apply", status_code=HTTP_202_ACCEPTED, responses={422: {}, 503: {}})
async def start_apply(request: Request, body: ApplyRequest) -> TaggingJob:
    """Apply a chosen candidate through beets' import pipeline and write the tags in place."""
    service = _service(request)
    try:
        return await service.apply(body.folder, body.source, body.album_id)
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
