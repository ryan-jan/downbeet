"""Routes that serve Lidarr's metadata API.

Lidarr requests `{metadataSource}/{route}`, so with `metadataSource` set to
`http://<downbeet>/metadata` these routes receive exactly the paths Lidarr's SkyHookProxy builds.
"""

import re

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.status import HTTP_404_NOT_FOUND, HTTP_503_SERVICE_UNAVAILABLE

from downbeet.metadata.upstream import UpstreamClient, UpstreamUnavailable

router = APIRouter(prefix="/metadata", tags=["metadata"])

# Upstream IDs are GUIDs, but anything else is passed on so that upstream can answer 400 for it as
# Lidarr expects. Only characters that could change the upstream path are refused.
_ID = re.compile(r"[A-Za-z0-9_~-][A-Za-z0-9._~-]*")


async def _forward(request: Request, route: str) -> Response:
    upstream: UpstreamClient = request.app.state.upstream
    try:
        result = await upstream.get(
            route, request.scope["query_string"], request.headers.get("user-agent")
        )
    except UpstreamUnavailable:
        return Response(
            "Metadata server unavailable",
            status_code=HTTP_503_SERVICE_UNAVAILABLE,
            media_type="text/plain",
        )
    return Response(result.content, status_code=result.status_code, headers=result.headers)


def _checked(entity_id: str) -> str:
    if not _ID.fullmatch(entity_id):
        raise HTTPException(HTTP_404_NOT_FOUND)
    return entity_id


@router.get("/artist/{artist_id}")
async def artist(request: Request, artist_id: str) -> Response:
    return await _forward(request, f"artist/{_checked(artist_id)}")


@router.get("/album/{album_id}")
async def album(request: Request, album_id: str) -> Response:
    return await _forward(request, f"album/{_checked(album_id)}")


@router.get("/search")
async def search(request: Request) -> Response:
    return await _forward(request, "search")


@router.get("/search/fingerprint")
async def search_fingerprint(request: Request) -> Response:
    return await _forward(request, "search/fingerprint")


@router.get("/recent/artist")
async def recent_artist(request: Request) -> Response:
    return await _forward(request, "recent/artist")


@router.get("/recent/album")
async def recent_album(request: Request) -> Response:
    return await _forward(request, "recent/album")
