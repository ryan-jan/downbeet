import gzip
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import respx

from downbeet import __version__
from downbeet.settings import Settings

UPSTREAM = "https://metadata.test/api/v0.4"
FIXTURES = Path(__file__).parent / "fixtures" / "metadata"
COWBOYS = "952da497-62da-4409-ae43-9f822e200927"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", metadata_upstream_url=UPSTREAM)


@pytest.fixture
def upstream() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=UPSTREAM, assert_all_called=False) as router:
        yield router


@pytest.mark.parametrize(
    ("path", "upstream_path"),
    [
        (f"/metadata/artist/{COWBOYS}", f"/api/v0.4/artist/{COWBOYS}"),
        (f"/metadata/album/{COWBOYS}", f"/api/v0.4/album/{COWBOYS}"),
        (
            "/metadata/search?type=album&query=dummy&artist=portishead&includeTracks=1",
            "/api/v0.4/search",
        ),
        ("/metadata/search/fingerprint", "/api/v0.4/search/fingerprint"),
        ("/metadata/recent/artist?since=1795938726", "/api/v0.4/recent/artist"),
        ("/metadata/recent/album?since=1795938726", "/api/v0.4/recent/album"),
    ],
)
async def test_forwards_route_and_query(
    client: httpx.AsyncClient, upstream: respx.MockRouter, path: str, upstream_path: str
) -> None:
    route = upstream.get(url__regex=r".*").respond(200, json={"ok": True})

    response = await client.get(path)

    assert response.status_code == 200
    sent = route.calls.last.request
    assert sent.url.path == upstream_path
    assert sent.url.query == httpx.URL(path).query


async def test_no_query_means_no_trailing_question_mark(
    client: httpx.AsyncClient, upstream: respx.MockRouter
) -> None:
    route = upstream.get(f"/album/{COWBOYS}").respond(200, json={})

    await client.get(f"/metadata/album/{COWBOYS}")

    assert str(route.calls.last.request.url) == f"{UPSTREAM}/album/{COWBOYS}"


async def test_body_is_byte_for_byte_the_upstream_response(
    client: httpx.AsyncClient, upstream: respx.MockRouter
) -> None:
    recorded = (FIXTURES / f"album-{COWBOYS}.json").read_bytes()
    upstream.get(f"/album/{COWBOYS}").respond(
        200,
        content=recorded,
        headers={"Content-Type": "application/json", "Cache-Control": "public, max-age=2592000"},
    )

    response = await client.get(f"/metadata/album/{COWBOYS}")

    assert response.content == recorded
    assert response.headers["content-type"] == "application/json"
    assert response.headers["cache-control"] == "public, max-age=2592000"


async def test_decompresses_upstream_responses(
    client: httpx.AsyncClient, upstream: respx.MockRouter
) -> None:
    body = b'{"id": "compressed"}'
    upstream.get("/album/x").respond(
        200,
        content=gzip.compress(body),
        headers={"Content-Type": "application/json", "Content-Encoding": "gzip"},
    )

    response = await client.get("/metadata/album/x")

    assert response.content == body
    assert "content-encoding" not in response.headers
    assert response.headers["content-length"] == str(len(body))


async def test_drops_headers_that_are_not_metadata(
    client: httpx.AsyncClient, upstream: respx.MockRouter
) -> None:
    upstream.get("/album/x").respond(
        200, json={}, headers={"Set-Cookie": "session=abc", "Server": "upstream"}
    )

    response = await client.get("/metadata/album/x")

    assert "set-cookie" not in response.headers
    assert response.headers.get("server") != "upstream"


@pytest.mark.parametrize(
    "location", ["./new-id", f"{UPSTREAM}/album/new-id"], ids=["relative", "absolute"]
)
async def test_follows_redirects_server_side(
    client: httpx.AsyncClient, upstream: respx.MockRouter, location: str
) -> None:
    upstream.get("/album/old-id").respond(308, headers={"Location": location})
    upstream.get("/album/new-id").respond(200, json={"id": "new-id"})

    response = await client.get("/metadata/album/old-id")

    assert response.status_code == 200
    assert response.json() == {"id": "new-id"}
    assert "location" not in response.headers


@pytest.mark.parametrize("status", [400, 404, 503])
async def test_passes_upstream_errors_through(
    client: httpx.AsyncClient, upstream: respx.MockRouter, status: int
) -> None:
    upstream.get("/album/x").respond(status, text="upstream says no")

    response = await client.get("/metadata/album/x")

    assert response.status_code == status
    assert response.text == "upstream says no"


@pytest.mark.parametrize(
    "error", [httpx.ConnectTimeout("slow"), httpx.ReadTimeout("slow"), httpx.ConnectError("down")]
)
async def test_unreachable_upstream_becomes_503(
    client: httpx.AsyncClient, upstream: respx.MockRouter, error: Exception
) -> None:
    upstream.get("/album/x").mock(side_effect=error)

    response = await client.get("/metadata/album/x")

    assert response.status_code == 503


async def test_sends_lidarr_user_agent_with_downbeet_appended(
    client: httpx.AsyncClient, upstream: respx.MockRouter
) -> None:
    route = upstream.get("/album/x").respond(200, json={})

    await client.get("/metadata/album/x", headers={"User-Agent": "Lidarr/3.1.6.5079"})

    assert route.calls.last.request.headers["user-agent"] == (
        f"Lidarr/3.1.6.5079 downbeet/{__version__}"
    )


@pytest.mark.parametrize(
    "path", ["/metadata/unknown", "/metadata/artist", "/metadata/album/.hidden", "/metadata"]
)
async def test_unknown_routes_are_404_and_not_forwarded(
    client: httpx.AsyncClient, upstream: respx.MockRouter, path: str
) -> None:
    route = upstream.get(url__regex=r".*").respond(200)

    response = await client.get(path)

    assert response.status_code == 404
    assert not route.called
