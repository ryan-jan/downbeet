"""Routes that serve Lidarr's metadata API.

Lidarr requests `{metadataSource}/{route}`, so with `metadataSource` set to
`http://<downbeet>/metadata` these routes receive exactly the paths Lidarr's SkyHookProxy builds.
"""

import re
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime

import structlog
from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.status import HTTP_200_OK, HTTP_404_NOT_FOUND, HTTP_503_SERVICE_UNAVAILABLE

from downbeet.metadata.inject import AlbumDocument, add_recent_items
from downbeet.metadata.upstream import UpstreamClient, UpstreamResponse, UpstreamUnavailable
from downbeet.settings import Settings
from downbeet.store import ExtraReleaseRepository, MappingRepository

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/metadata", tags=["metadata"])

# Upstream IDs are GUIDs, but anything else is passed on so that upstream can answer 400 for it as
# Lidarr expects. Only characters that could change the upstream path are refused.
_ID = re.compile(r"[A-Za-z0-9_~-][A-Za-z0-9._~-]*")


async def _fetch(request: Request, route: str) -> UpstreamResponse | Response:
    upstream: UpstreamClient = request.app.state.upstream
    try:
        return await upstream.get(
            route, request.scope["query_string"], request.headers.get("user-agent")
        )
    except UpstreamUnavailable:
        return Response(
            "Metadata server unavailable",
            status_code=HTTP_503_SERVICE_UNAVAILABLE,
            media_type="text/plain",
        )


def _respond(result: UpstreamResponse, content: bytes | None = None) -> Response:
    body = result.content if content is None else content
    return Response(body, status_code=result.status_code, headers=result.headers)


def _injecting(request: Request, result: UpstreamResponse | Response) -> bool:
    settings: Settings = request.app.state.settings
    return (
        settings.metadata_inject
        and isinstance(result, UpstreamResponse)
        and result.status_code == HTTP_200_OK
    )


def _repo(request: Request) -> MappingRepository:
    repo: MappingRepository = request.app.state.mappings
    return repo


def _extra(request: Request) -> ExtraReleaseRepository:
    repo: ExtraReleaseRepository = request.app.state.extra_releases
    return repo


def _checked(entity_id: str) -> str:
    if not _ID.fullmatch(entity_id):
        raise HTTPException(HTTP_404_NOT_FOUND)
    return entity_id


async def _passthrough(request: Request, route: str) -> Response:
    result = await _fetch(request, route)
    return _respond(result) if isinstance(result, UpstreamResponse) else result


@router.get("/artist/{artist_id}")
async def artist(request: Request, artist_id: str) -> Response:
    # Artist responses list albums without releases, so there's nothing to add.
    return await _passthrough(request, f"artist/{_checked(artist_id)}")


@router.get("/album/{album_id}")
async def album(request: Request, album_id: str) -> Response:
    result = await _fetch(request, f"album/{_checked(album_id)}")
    if not isinstance(result, UpstreamResponse):
        return result
    if not _injecting(request, result):
        return _respond(result)

    doc = AlbumDocument.parse(result.content)
    if doc is None:
        return _respond(result)
    if doc.album_id is not None:
        extra = await run_in_threadpool(_extra(request).find, album_id=doc.album_id)
        doc.add_releases(e.release.to_lidarr() for e in extra)
    # Mappings are found by release rather than by the album ID in the path, which may be an old ID
    # that upstream redirected.
    mappings = await run_in_threadpool(_repo(request).find_by_releases, doc.release_ids())
    ids_by_release: dict[str, list[str]] = defaultdict(list)
    for mapping in mappings:
        ids_by_release[mapping.release_id].append(mapping.source_id)
    doc.add_old_ids(ids_by_release)
    if not doc.changed:
        return _respond(result)
    log.debug(
        "added to an album", album_id=album_id, old_ids=doc.added, releases=doc.added_releases
    )
    return _respond(result, doc.to_bytes())


def _since(request: Request) -> datetime | None:
    raw = request.query_params.get("since")
    try:
        return datetime.fromtimestamp(int(raw), UTC) if raw is not None else None
    except (ValueError, OverflowError, OSError):
        return None


async def _recent(
    request: Request, route: str, changed: Callable[[MappingRepository, datetime], list[str]]
) -> Response:
    result = await _fetch(request, route)
    if not isinstance(result, UpstreamResponse):
        return result
    since = _since(request)
    if not _injecting(request, result) or since is None:
        return _respond(result)
    extra = await run_in_threadpool(changed, _repo(request), since)
    return _respond(result, add_recent_items(result.content, extra))


@router.get("/search")
async def search(request: Request) -> Response:
    return await _passthrough(request, "search")


@router.get("/search/fingerprint")
async def search_fingerprint(request: Request) -> Response:
    return await _passthrough(request, "search/fingerprint")


@router.get("/recent/artist")
async def recent_artist(request: Request) -> Response:
    """Upstream's changed artists, plus artists whose mappings changed since `since`.

    Lidarr's scheduled refresh only refreshes artists listed here.
    """
    return await _recent(request, "recent/artist", MappingRepository.artists_changed_since)


@router.get("/recent/album")
async def recent_album(request: Request) -> Response:
    """Upstream's changed albums, plus albums whose mappings or extra releases changed.

    Within a scheduled artist refresh, Lidarr only refreshes the albums listed here.
    """
    return await _recent(request, "recent/album", MappingRepository.albums_changed_since)
