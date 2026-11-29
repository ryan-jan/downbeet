"""The health endpoint.

Problems with Lidarr are reported as warnings with a 200, so a container health check doesn't
restart Downbeet because Lidarr is down or misconfigured.
"""

import asyncio
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from pydantic import BaseModel

from downbeet import __version__
from downbeet.api.tagging import TaggingStatus
from downbeet.api.tagging import status as tagging_status
from downbeet.lidarr import LidarrClient, LidarrError
from downbeet.settings import Settings
from downbeet.tagging.supervisor import WorkerState

router = APIRouter(tags=["meta"])

LIDARR_CHECK_TIMEOUT = 5.0


class LidarrHealth(BaseModel):
    configured: bool
    reachable: bool | None = None
    metadata_source: str | None = None
    points_at_downbeet: bool | None = None


class Health(BaseModel):
    status: Literal["ok", "warning"]
    version: str
    warnings: list[str]
    lidarr: LidarrHealth
    tagging: TaggingStatus


def _points_at_downbeet(metadata_source: str) -> bool:
    # Downbeet can't know the address Lidarr uses for it, so this checks the shape: Downbeet serves
    # the metadata API under /metadata, and Lidarr's default is an empty setting.
    return metadata_source.rstrip("/").endswith("/metadata")


async def _check_lidarr(
    client: LidarrClient | None, settings: Settings
) -> tuple[LidarrHealth, list[str]]:
    if client is None:
        return LidarrHealth(configured=False), []
    try:
        async with asyncio.timeout(LIDARR_CHECK_TIMEOUT):
            config = await client.metadata_provider()
    except (LidarrError, TimeoutError) as exc:
        message = str(exc) or "Lidarr did not answer in time"
        return LidarrHealth(configured=True, reachable=False), [message]

    points = _points_at_downbeet(config.metadata_source)
    health = LidarrHealth(
        configured=True,
        reachable=True,
        metadata_source=config.metadata_source,
        points_at_downbeet=points,
    )
    port = settings.metadata_port or settings.port
    if points:
        # With its own port, /metadata no longer answers on the main one.
        try:
            source_port = urlsplit(config.metadata_source).port
        except ValueError:
            source_port = None
        if settings.metadata_port is not None and source_port != settings.metadata_port:
            return health, [
                f"Lidarr's metadata source is {config.metadata_source}, but Downbeet serves the "
                f"metadata API on port {settings.metadata_port}. Set it to "
                f"http://<downbeet>:{settings.metadata_port}/metadata."
            ]
        return health, []
    current = config.metadata_source or "Lidarr's default"
    return health, [
        f"Lidarr's metadata source is {current}, not Downbeet. Set it to "
        f"http://<downbeet>:{port}/metadata so recorded IDs reach Lidarr."
    ]


@router.get("/healthz")
async def healthz(request: Request) -> Health:
    lidarr, warnings = await _check_lidarr(request.app.state.lidarr, request.app.state.settings)
    tagging = tagging_status(request)
    if tagging.configured and tagging.worker is WorkerState.FAILED:
        warnings.append(f"The tagging worker couldn't start: {tagging.error}")
    if tagging.missing_plugins:
        warnings.append(
            "beets plugins in the config didn't load, so beets runs without them: "
            + ", ".join(tagging.missing_plugins)
        )
    return Health(
        status="warning" if warnings else "ok",
        version=__version__,
        warnings=warnings,
        lidarr=lidarr,
        tagging=tagging,
    )
