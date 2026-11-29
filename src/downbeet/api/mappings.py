"""Admin endpoints for release mappings.

The handlers are plain functions, so FastAPI runs them in its thread pool and SQLite never blocks
the event loop.
"""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.status import (
    HTTP_200_OK,
    HTTP_201_CREATED,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from downbeet.lidarr import RefreshTrigger
from downbeet.settings import Settings
from downbeet.store import (
    InvalidMapping,
    Mapping,
    MappingConflict,
    MappingNotFound,
    MappingRepository,
    NewMapping,
)

router = APIRouter(prefix="/api/mappings", tags=["mappings"])


class MappingOut(Mapping):
    lidarr_album_url: str | None = None


def _out(request: Request, mapping: Mapping) -> MappingOut:
    settings: Settings = request.app.state.settings
    return MappingOut(
        **mapping.model_dump(), lidarr_album_url=settings.lidarr_album_url(mapping.album_id)
    )


class Conflict(BaseModel):
    detail: str
    existing: Mapping


def _repo(request: Request) -> MappingRepository:
    repo: MappingRepository = request.app.state.mappings
    return repo


def _refresh(request: Request, *artist_ids: str) -> None:
    """Ask Lidarr to pick up the change, when Downbeet is connected to Lidarr."""
    trigger: RefreshTrigger | None = request.app.state.refresh
    if trigger is not None:
        trigger.request(artist_ids)


@router.get("")
def list_mappings(
    request: Request,
    album_id: str | None = None,
    artist_id: str | None = None,
    release_id: str | None = None,
    source: str | None = None,
) -> list[MappingOut]:
    found = _repo(request).find(
        album_id=album_id, artist_id=artist_id, release_id=release_id, source=source
    )
    return [_out(request, m) for m in found]


@router.get("/{source_id:path}", responses={404: {}})
def get_mapping(request: Request, source_id: str) -> MappingOut:
    mapping = _repo(request).get(source_id)
    if mapping is None:
        raise HTTPException(HTTP_404_NOT_FOUND, str(MappingNotFound(source_id)))
    return _out(request, mapping)


@router.post(
    "",
    status_code=HTTP_201_CREATED,
    response_model=Mapping,
    responses={200: {"description": "Already recorded"}, 409: {"model": Conflict}, 422: {}},
)
def add_mapping(
    request: Request,
    response: Response,
    new: NewMapping,
    replace: Annotated[bool, Query(description="Move an existing source ID")] = False,
) -> Mapping | JSONResponse:
    repo = _repo(request)
    previous = repo.get(new.source_id) if replace else None
    try:
        mapping, changed = repo.add(new, replace=replace)
    except MappingConflict as exc:
        return JSONResponse(
            Conflict(detail=str(exc), existing=exc.existing).model_dump(mode="json"),
            status_code=HTTP_409_CONFLICT,
        )
    except InvalidMapping as exc:
        raise HTTPException(HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    if not changed:
        response.status_code = HTTP_200_OK
        return mapping
    # A move also has to drop the ID from the artist it left.
    _refresh(request, mapping.artist_id, *([previous.artist_id] if previous else []))
    return mapping


@router.delete("/{source_id:path}", responses={404: {}})
def delete_mapping(request: Request, source_id: str) -> Mapping:
    try:
        deleted = _repo(request).delete(source_id)
    except MappingNotFound as exc:
        raise HTTPException(HTTP_404_NOT_FOUND, str(exc)) from exc
    _refresh(request, deleted.artist_id)
    return deleted
