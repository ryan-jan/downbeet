from typing import Any

import httpx
import pytest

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
    assert fetched.json() == created.json()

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
