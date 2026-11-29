from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from pydantic import ValidationError

from downbeet import __version__
from downbeet.app import create_app
from downbeet.settings import Settings

LIDARR = "http://lidarr.test:8686"
KEY = "test-api-key-0123456789"


async def test_healthz_without_lidarr_is_ok(client: httpx.AsyncClient) -> None:
    response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "version": __version__,
        "warnings": [],
        "lidarr": {
            "configured": False,
            "reachable": None,
            "metadata_source": None,
            "points_at_downbeet": None,
        },
        "tagging": {
            "configured": False,
            "worker": None,
            "error": None,
            "restarts": 0,
            "roots": [],
            "plugins": None,
            "missing_plugins": [],
        },
    }


def test_lidarr_url_needs_a_key(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="lidarr_api_key"):
        Settings(data_dir=tmp_path, lidarr_url=LIDARR)


def test_the_key_is_masked_when_settings_are_printed(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path, lidarr_url=LIDARR, lidarr_api_key=KEY)

    assert KEY not in repr(settings)
    assert KEY not in str(settings.model_dump())


class TestHealthWithLidarr:
    @pytest.fixture
    def lidarr(self) -> Iterator[respx.MockRouter]:
        with respx.mock(base_url=f"{LIDARR}/api/v1", assert_all_called=False) as router:
            yield router

    @pytest.fixture
    async def lidarr_client(self, tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
        app: FastAPI = create_app(
            Settings(data_dir=tmp_path, lidarr_url=LIDARR, lidarr_api_key=KEY)
        )
        transport = httpx.ASGITransport(app=app)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=transport, base_url="http://downbeet.test") as client,
        ):
            yield client

    async def health(self, client: httpx.AsyncClient) -> dict[str, Any]:
        response = await client.get("/healthz")
        assert response.status_code == 200
        assert KEY not in response.text
        body: dict[str, Any] = response.json()
        return body

    async def test_ok_when_lidarr_points_at_downbeet(
        self, lidarr_client: httpx.AsyncClient, lidarr: respx.MockRouter
    ) -> None:
        lidarr.get("/config/metadataprovider").respond(
            200, json={"id": 1, "metadataSource": "http://downbeet:8338/metadata/"}
        )

        body = await self.health(lidarr_client)

        assert body["status"] == "ok"
        assert body["lidarr"]["reachable"] is True
        assert body["lidarr"]["points_at_downbeet"] is True

    @pytest.mark.parametrize(
        ("source", "warned"),
        [("http://downbeet:8339/metadata", False), ("http://downbeet:8338/metadata", True)],
    )
    async def test_warns_when_lidarr_misses_the_metadata_port(
        self, tmp_path: Path, lidarr: respx.MockRouter, source: str, warned: bool
    ) -> None:
        settings = Settings(
            data_dir=tmp_path, lidarr_url=LIDARR, lidarr_api_key=KEY, metadata_port=8339
        )
        app = create_app(settings)
        lidarr.get("/config/metadataprovider").respond(
            200, json={"id": 1, "metadataSource": source}
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://downbeet.test:8338"
            ) as client,
        ):
            body = await self.health(client)

        assert (body["status"] == "warning") is warned
        if warned:
            assert "port 8339" in body["warnings"][0]

    async def test_warns_when_lidarr_uses_its_default(
        self, lidarr_client: httpx.AsyncClient, lidarr: respx.MockRouter
    ) -> None:
        lidarr.get("/config/metadataprovider").respond(200, json={"id": 1, "metadataSource": ""})

        body = await self.health(lidarr_client)

        assert body["status"] == "warning"
        assert body["lidarr"]["points_at_downbeet"] is False
        assert "Lidarr's default" in body["warnings"][0]

    @pytest.mark.parametrize(
        "failure",
        [httpx.Response(401), httpx.ConnectError("refused")],
        ids=["bad-key", "unreachable"],
    )
    async def test_warns_when_lidarr_cannot_be_asked(
        self,
        lidarr_client: httpx.AsyncClient,
        lidarr: respx.MockRouter,
        failure: httpx.Response | Exception,
    ) -> None:
        route = lidarr.get("/config/metadataprovider")
        if isinstance(failure, Exception):
            route.mock(side_effect=failure)
        else:
            route.mock(return_value=failure)

        body = await self.health(lidarr_client)

        assert body["status"] == "warning"
        assert body["lidarr"]["reachable"] is False
        assert body["warnings"]
