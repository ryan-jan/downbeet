from collections.abc import Iterable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from signing_in import sign_in

from downbeet.app import create_app
from downbeet.settings import Settings

ARTIST = "8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11"
ALBUM = "48140466-cff6-3222-bd55-63c27e43190d"
JAPAN = "e9a123bd-711f-4e19-a06f-5aff5330daa8"
AUSTRALIA = "00163fb1-5ab7-4fec-b0dd-a915e2722340"


def body(source_id: str = "3064618", **overrides: Any) -> dict[str, Any]:
    return {
        "source_id": source_id,
        "source": "discogs",
        "release_id": JAPAN,
        "album_id": ALBUM,
        "artist_id": ARTIST,
        **overrides,
    }


async def test_add_list_get_delete(client: httpx.AsyncClient) -> None:
    created = await client.post("/api/mappings", json=body())
    assert created.status_code == 201
    assert created.json()["release_id"] == JAPAN

    listed = await client.get("/api/mappings", params={"album_id": ALBUM})
    assert [m["source_id"] for m in listed.json()] == ["3064618"]

    fetched = await client.get("/api/mappings/3064618")
    assert fetched.json() == {**created.json(), "lidarr_album_url": None}

    deleted = await client.delete("/api/mappings/3064618")
    assert deleted.status_code == 200
    assert (await client.get("/api/mappings/3064618")).status_code == 404


async def test_repeat_add_is_200(client: httpx.AsyncClient) -> None:
    await client.post("/api/mappings", json=body())

    again = await client.post("/api/mappings", json=body())

    assert again.status_code == 200


async def test_conflict_is_409_with_the_existing_mapping(client: httpx.AsyncClient) -> None:
    await client.post("/api/mappings", json=body())

    conflict = await client.post("/api/mappings", json=body(release_id=AUSTRALIA))

    assert conflict.status_code == 409
    assert conflict.json()["existing"]["release_id"] == JAPAN
    assert "Replace" in conflict.json()["detail"]


async def test_replace_moves_it(client: httpx.AsyncClient) -> None:
    await client.post("/api/mappings", json=body())

    moved = await client.post(
        "/api/mappings", params={"replace": "true"}, json=body(release_id=AUSTRALIA)
    )

    assert moved.status_code == 201
    assert moved.json()["release_id"] == AUSTRALIA


@pytest.mark.parametrize(
    "bad",
    [body('30"64'), body("30_64"), body(release_id="nope"), body(origin="guess"), body(extra=1)],
    ids=["quote", "underscore", "release", "origin", "extra"],
)
async def test_invalid_input_is_422(client: httpx.AsyncClient, bad: dict[str, Any]) -> None:
    response = await client.post("/api/mappings", json=bad)

    assert response.status_code == 422


async def test_rule_violations_are_422(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/mappings", json=body(JAPAN, source="musicbrainz"))

    assert response.status_code == 422
    assert "own ID" in response.json()["detail"]


async def test_source_ids_with_slashes_round_trip(client: httpx.AsyncClient) -> None:
    source_id = "https://artist.bandcamp.com/album/dummy"
    await client.post("/api/mappings", json=body(source_id, source="bandcamp"))

    fetched = await client.get(f"/api/mappings/{source_id}")
    deleted = await client.delete(f"/api/mappings/{source_id}")

    assert fetched.status_code == 200
    assert deleted.status_code == 200


async def test_delete_missing_is_404(client: httpx.AsyncClient) -> None:
    assert (await client.delete("/api/mappings/nope")).status_code == 404


class RecordingTrigger:
    def __init__(self) -> None:
        self.requested: list[list[str]] = []

    def request(self, artist_ids: Iterable[str]) -> None:
        self.requested.append(sorted(artist_ids))

    async def stop(self) -> None:
        pass


@pytest.fixture
def refresh(app: FastAPI, client: httpx.AsyncClient) -> RecordingTrigger:
    # Depends on client so the lifespan has run and set app.state.refresh to None first.
    trigger = RecordingTrigger()
    app.state.refresh = trigger
    return trigger


OTHER_ARTIST = "a74b1b7f-71a5-4011-9441-d0b5e4122711"


async def test_adding_asks_for_a_refresh(
    client: httpx.AsyncClient, refresh: RecordingTrigger
) -> None:
    await client.post("/api/mappings", json=body())
    await client.post("/api/mappings", json=body())

    # The repeat add changed nothing, so it asks for nothing.
    assert refresh.requested == [[ARTIST]]


async def test_moving_refreshes_both_artists(
    client: httpx.AsyncClient, refresh: RecordingTrigger
) -> None:
    await client.post("/api/mappings", json=body())

    await client.post(
        "/api/mappings",
        params={"replace": "true"},
        json=body(release_id=AUSTRALIA, artist_id=OTHER_ARTIST),
    )

    assert refresh.requested[-1] == sorted([ARTIST, OTHER_ARTIST])


async def test_deleting_asks_for_a_refresh(
    client: httpx.AsyncClient, refresh: RecordingTrigger
) -> None:
    await client.post("/api/mappings", json=body())

    await client.delete("/api/mappings/3064618")

    assert refresh.requested == [[ARTIST], [ARTIST]]


async def test_rejected_changes_ask_for_nothing(
    client: httpx.AsyncClient, refresh: RecordingTrigger
) -> None:
    await client.post("/api/mappings", json=body())
    await client.post("/api/mappings", json=body(release_id=AUSTRALIA))
    await client.delete("/api/mappings/nope")

    assert refresh.requested == [[ARTIST]]


async def test_links_to_the_album_in_lidarr(tmp_path: Path) -> None:
    settings = Settings(
        data_dir=tmp_path, lidarr_url="http://lidarr:8686/", lidarr_api_key="test-api-key"
    )
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://downbeet.test"
        ) as client,
    ):
        sign_in(app, client)
        await client.post("/api/mappings", json=body())

        [listed] = (await client.get("/api/mappings")).json()

    assert listed["lidarr_album_url"] == f"http://lidarr:8686/album/{ALBUM}"
