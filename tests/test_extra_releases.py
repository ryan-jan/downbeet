"""Extra releases (ADR 0004): the store's rules, the admin API and what the proxy serves."""

import json
import sqlite3
from collections.abc import AsyncIterator, Iterable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from signing_in import sign_in

from downbeet.settings import Settings

UPSTREAM = "https://metadata.test/api/v0.4"
LIDARR = "http://lidarr.test:8686"
FIXTURES = Path(__file__).parent / "fixtures" / "metadata"

PORTISHEAD = "8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11"
DUMMY = "48140466-cff6-3222-bd55-63c27e43190d"
JAPAN = "e9a123bd-711f-4e19-a06f-5aff5330daa8"
COWBOYS_ALBUM = "952da497-62da-4409-ae43-9f822e200927"
MYSTERONS = "2a5d4a1c-0b3d-4c2a-9b1e-1f5c2d8e9a01"
SOUR_TIMES = "6b0f3c7e-8d2a-4f1b-a3c9-5e7d1b2a4c60"
TRACK_1 = "0d8b4a52-1f7e-5c39-9a61-3e2b7c4d5f80"
TRACK_2 = "7c1e9f30-2b6d-5a48-8e17-4d3a2c1b0f9e"


def snapshot(**changes: Any) -> dict[str, Any]:
    """Discogs 6016116, the 2014 UK vinyl of Dummy, cut down to two tracks."""
    track = {
        "ArtistId": PORTISHEAD,
        "MediumNumber": 1,
        "DurationMs": 0,
    }
    return {
        "Id": "6016116",
        "Title": "Dummy",
        "Disambiguation": "Discogs 6016116",
        "Country": ["United Kingdom"],
        "Label": ["Go! Beat"],
        "Media": [{"Position": 1, "Format": "Vinyl"}],
        "ReleaseDate": "2014-08",
        "TrackCount": 2,
        "Tracks": [
            track
            | {
                "Id": TRACK_1,
                "RecordingId": MYSTERONS,
                "TrackName": "Mysterons",
                "TrackNumber": "A1",
                "TrackPosition": 1,
            },
            track
            | {
                "Id": TRACK_2,
                "RecordingId": SOUR_TIMES,
                "TrackName": "Sour Times",
                "TrackNumber": "A2",
                "TrackPosition": 2,
            },
        ],
    } | changes


def body(**changes: Any) -> dict[str, Any]:
    return {
        "source": "discogs",
        "album_id": DUMMY,
        "artist_id": PORTISHEAD,
        "release": snapshot(),
    } | changes


def mapping(source_id: str = "6016116", release_id: str = JAPAN) -> dict[str, Any]:
    return {
        "source_id": source_id,
        "source": "discogs",
        "release_id": release_id,
        "album_id": DUMMY,
        "artist_id": PORTISHEAD,
    }


class RecordingTrigger:
    def __init__(self) -> None:
        self.requested: list[list[str]] = []

    def request(self, artist_ids: Iterable[str]) -> None:
        self.requested.append(sorted(artist_ids))

    async def stop(self) -> None:
        pass


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", metadata_upstream_url=UPSTREAM)


@pytest.fixture
def refresh(app: FastAPI, client: httpx.AsyncClient) -> RecordingTrigger:
    # Depends on client so the lifespan has run and set app.state.refresh to None first.
    trigger = RecordingTrigger()
    app.state.refresh = trigger
    return trigger


@pytest.fixture
def upstream() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=UPSTREAM, assert_all_called=False) as router:
        yield router


class TestAdding:
    async def test_add_get_and_list(self, client: httpx.AsyncClient) -> None:
        added = await client.post("/api/extra-releases", json=body())

        assert added.status_code == 201
        saved = added.json()
        assert (saved["source_id"], saved["album_id"], saved["origin"]) == (
            "6016116",
            DUMMY,
            "manual",
        )
        assert saved["added_by"] == "test-user"
        assert saved["release"]["Tracks"][0]["TrackNumber"] == "A1"
        assert saved["release"]["Status"] == "Official"
        fetched = (await client.get("/api/extra-releases/6016116")).json()
        assert fetched["release"] == saved["release"]
        listed = (await client.get("/api/extra-releases", params={"album_id": DUMMY})).json()
        assert [r["source_id"] for r in listed] == ["6016116"]
        assert (await client.get("/api/extra-releases", params={"album_id": JAPAN})).json() == []

    async def test_adding_the_same_again_changes_nothing(
        self, client: httpx.AsyncClient, refresh: RecordingTrigger
    ) -> None:
        await client.post("/api/extra-releases", json=body())

        again = await client.post("/api/extra-releases", json=body())

        assert again.status_code == 200
        assert refresh.requested == [[PORTISHEAD]]

    async def test_a_different_snapshot_needs_replace(
        self, client: httpx.AsyncClient, refresh: RecordingTrigger
    ) -> None:
        await client.post("/api/extra-releases", json=body())
        rebuilt = body(release=snapshot(Title="Dummy (Remastered)"))

        refused = await client.post("/api/extra-releases", json=rebuilt)
        replaced = await client.post(
            "/api/extra-releases", params={"replace": "true"}, json=rebuilt
        )

        assert refused.status_code == 409
        assert refused.json()["existing"]["release"]["Title"] == "Dummy"
        assert replaced.status_code == 201
        assert replaced.json()["release"]["Title"] == "Dummy (Remastered)"
        assert refresh.requested == [[PORTISHEAD], [PORTISHEAD]]

    @pytest.mark.parametrize(
        "release",
        [
            pytest.param(snapshot(TrackCount=3), id="track count"),
            pytest.param(snapshot(Id='60"16116'), id="quote in the ID"),
            pytest.param(snapshot(Media=[{"Position": 2}]), id="medium not listed"),
            pytest.param(snapshot(ReleaseDate="August 2014"), id="date"),
            pytest.param(snapshot(Tracks=[]), id="no tracks"),
            pytest.param(snapshot(Extra="field"), id="unknown field"),
        ],
    )
    async def test_invalid_snapshots_are_refused(
        self, client: httpx.AsyncClient, release: dict[str, Any]
    ) -> None:
        response = await client.post("/api/extra-releases", json=body(release=release))

        assert response.status_code == 422

    async def test_duplicate_track_ids_are_refused(self, client: httpx.AsyncClient) -> None:
        release = snapshot()
        release["Tracks"][1]["Id"] = TRACK_1

        response = await client.post("/api/extra-releases", json=body(release=release))

        assert response.status_code == 422

    async def test_source_ids_are_unique_regardless_of_case(
        self, client: httpx.AsyncClient
    ) -> None:
        await client.post("/api/extra-releases", json=body(release=snapshot(Id="abc")))

        response = await client.post("/api/extra-releases", json=body(release=snapshot(Id="ABC")))

        assert response.status_code == 409


class TestOneIdOneRole:
    async def test_a_mapped_source_id_cant_become_an_extra_release(
        self, client: httpx.AsyncClient
    ) -> None:
        await client.post("/api/mappings", json=mapping())

        response = await client.post("/api/extra-releases", json=body())

        assert response.status_code == 422
        assert "already mapped" in response.json()["detail"]

    async def test_an_extra_release_cant_also_be_mapped(self, client: httpx.AsyncClient) -> None:
        await client.post("/api/extra-releases", json=body())

        response = await client.post("/api/mappings", json=mapping())

        assert response.status_code == 422
        assert "already an extra release" in response.json()["detail"]
        assert (await client.get("/api/mappings")).json() == []

    async def test_a_mapped_release_id_cant_become_an_extra_release(
        self, client: httpx.AsyncClient
    ) -> None:
        await client.post("/api/mappings", json=mapping(source_id="3064618"))

        response = await client.post("/api/extra-releases", json=body(release=snapshot(Id=JAPAN)))

        assert response.status_code == 422


def upstream_album(*release_ids: str, statuses: list[str] | None = None) -> dict[str, Any]:
    return {
        "id": DUMMY,
        "oldids": [],
        "title": "Dummy",
        "Releases": [{"Id": r, "OldIds": [], "Title": "Dummy"} for r in release_ids],
        "releasestatuses": statuses if statuses is not None else ["Official"],
    }


class TestServing:
    async def test_the_album_response_gains_the_release(
        self, client: httpx.AsyncClient, upstream: respx.MockRouter
    ) -> None:
        upstream.get(f"/album/{DUMMY}").respond(200, json=upstream_album(JAPAN))
        await client.post("/api/extra-releases", json=body())

        served = (await client.get(f"/metadata/album/{DUMMY}")).json()

        japan, extra = served["Releases"]
        assert japan["Id"] == JAPAN
        assert extra == {
            "Id": "6016116",
            "OldIds": [],
            "Title": "Dummy",
            "Status": "Official",
            "Disambiguation": "Discogs 6016116",
            "Country": ["United Kingdom"],
            "Label": ["Go! Beat"],
            "Media": [{"Position": 1, "Name": "", "Format": "Vinyl"}],
            "ReleaseDate": "2014-08",
            "TrackCount": 2,
            "Tracks": [
                {
                    "Id": TRACK_1,
                    "OldIds": [],
                    "ArtistId": PORTISHEAD,
                    "RecordingId": MYSTERONS,
                    "OldRecordingIds": [],
                    "TrackName": "Mysterons",
                    "TrackNumber": "A1",
                    "TrackPosition": 1,
                    "DurationMs": 0,
                    "MediumNumber": 1,
                },
                {
                    "Id": TRACK_2,
                    "OldIds": [],
                    "ArtistId": PORTISHEAD,
                    "RecordingId": SOUR_TIMES,
                    "OldRecordingIds": [],
                    "TrackName": "Sour Times",
                    "TrackNumber": "A2",
                    "TrackPosition": 2,
                    "DurationMs": 0,
                    "MediumNumber": 1,
                },
            ],
        }
        assert served["releasestatuses"] == ["Official"]

    async def test_a_status_the_album_lacks_is_added(
        self, client: httpx.AsyncClient, upstream: respx.MockRouter
    ) -> None:
        upstream.get(f"/album/{DUMMY}").respond(200, json=upstream_album(JAPAN))
        await client.post("/api/extra-releases", json=body(release=snapshot(Status="Bootleg")))

        served = (await client.get(f"/metadata/album/{DUMMY}")).json()

        assert served["releasestatuses"] == ["Official", "Bootleg"]

    async def test_it_works_alongside_mappings(
        self, client: httpx.AsyncClient, upstream: respx.MockRouter
    ) -> None:
        upstream.get(f"/album/{DUMMY}").respond(200, json=upstream_album(JAPAN))
        await client.post("/api/extra-releases", json=body())
        await client.post("/api/mappings", json=mapping(source_id="3064618"))

        served = (await client.get(f"/metadata/album/{DUMMY}")).json()

        assert [(r["Id"], r["OldIds"]) for r in served["Releases"]] == [
            (JAPAN, ["3064618"]),
            ("6016116", []),
        ]

    async def test_an_id_the_album_already_uses_isnt_served_twice(
        self, client: httpx.AsyncClient, upstream: respx.MockRouter
    ) -> None:
        album = upstream_album(JAPAN)
        album["Releases"][0]["OldIds"] = ["6016116"]
        recorded = json.dumps(album).encode()
        upstream.get(f"/album/{DUMMY}").respond(200, content=recorded)
        await client.post("/api/extra-releases", json=body())

        response = await client.get(f"/metadata/album/{DUMMY}")

        assert response.content == recorded

    async def test_a_stored_row_is_served_as_it_is(
        self, client: httpx.AsyncClient, upstream: respx.MockRouter, app: FastAPI
    ) -> None:
        # Written by another Downbeet version, say, and no longer valid here.
        upstream.get(f"/album/{DUMMY}").respond(200, json=upstream_album(JAPAN))
        await client.post("/api/extra-releases", json=body())
        settings: Settings = app.state.settings
        odd = snapshot(Tracks=[{"Id": "not-a-uuid", "Future": True}])
        with sqlite3.connect(settings.database_path) as conn:
            conn.execute("UPDATE extra_releases SET release = ?", (json.dumps(odd),))

        served = (await client.get(f"/metadata/album/{DUMMY}")).json()

        assert served["Releases"][1]["Tracks"] == [{"Id": "not-a-uuid", "Future": True}]

    async def test_other_albums_are_untouched(
        self, client: httpx.AsyncClient, upstream: respx.MockRouter
    ) -> None:
        recorded = (FIXTURES / f"album-{COWBOYS_ALBUM}.json").read_bytes()
        upstream.get(f"/album/{COWBOYS_ALBUM}").respond(200, content=recorded)
        await client.post("/api/extra-releases", json=body())

        response = await client.get(f"/metadata/album/{COWBOYS_ALBUM}")

        assert response.content == recorded

    async def test_the_album_and_artist_go_into_the_change_feeds(
        self, client: httpx.AsyncClient, upstream: respx.MockRouter
    ) -> None:
        empty = {"count": 0, "limited": False, "items": []}
        upstream.get("/recent/album").respond(200, json=empty)
        upstream.get("/recent/artist").respond(200, json=empty)
        since = int((datetime.now(UTC) - timedelta(minutes=1)).timestamp())
        await client.post("/api/extra-releases", json=body())

        albums = (await client.get("/metadata/recent/album", params={"since": since})).json()
        artists = (await client.get("/metadata/recent/artist", params={"since": since})).json()

        assert albums["items"] == [DUMMY]
        assert artists["items"] == [PORTISHEAD]

    async def test_serving_never_calls_a_source(
        self, client: httpx.AsyncClient, upstream: respx.MockRouter
    ) -> None:
        upstream.get(f"/album/{DUMMY}").respond(200, json=upstream_album(JAPAN))
        await client.post("/api/extra-releases", json=body())

        response = await client.get(f"/metadata/album/{DUMMY}")

        # respx refuses requests nobody mocked, so a call to Discogs would have failed this.
        assert response.status_code == 200
        assert [c.request.url.path for c in upstream.calls] == [f"/api/v0.4/album/{DUMMY}"]


class TestDeletingWithoutLidarr:
    async def test_needs_force(self, client: httpx.AsyncClient) -> None:
        await client.post("/api/extra-releases", json=body())

        refused = await client.delete("/api/extra-releases/6016116")
        forced = await client.delete("/api/extra-releases/6016116", params={"force": "true"})

        assert refused.status_code == 409
        assert "isn't connected to Lidarr" in refused.json()["detail"]
        assert forced.status_code == 200
        assert (await client.get("/api/extra-releases")).json() == []

    async def test_missing_is_404(self, client: httpx.AsyncClient) -> None:
        response = await client.delete("/api/extra-releases/nope", params={"force": "true"})

        assert response.status_code == 404


def lidarr_album(*releases: tuple[int, str]) -> list[dict[str, Any]]:
    return [
        {
            "id": 7,
            "title": "Dummy",
            "foreignAlbumId": DUMMY,
            "artistId": 3,
            "releases": [
                {"id": rid, "foreignReleaseId": foreign, "title": "Dummy"}
                for rid, foreign in releases
            ],
        }
    ]


def lidarr_tracks(with_files: int, total: int = 2) -> list[dict[str, Any]]:
    return [
        {"id": n, "albumId": 7, "hasFile": n <= with_files, "trackFileId": n * (n <= with_files)}
        for n in range(1, total + 1)
    ]


class TestDeletingWithLidarr:
    @pytest.fixture
    def settings(self, tmp_path: Path) -> Settings:
        return Settings(
            data_dir=tmp_path / "data",
            metadata_upstream_url=UPSTREAM,
            lidarr_url=LIDARR,
            lidarr_api_key="test-api-key",
        )

    @pytest.fixture
    def lidarr(self) -> Iterator[respx.MockRouter]:
        with respx.mock(base_url=f"{LIDARR}/api/v1", assert_all_called=False) as router:
            router.post("/command").respond(201, json={"id": 1, "name": "x", "status": "queued"})
            yield router

    @pytest.fixture
    async def admin(
        self, app: FastAPI, lidarr: respx.MockRouter
    ) -> AsyncIterator[httpx.AsyncClient]:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://downbeet.test"
            ) as client,
        ):
            sign_in(app, client)
            app.state.refresh = RecordingTrigger()
            await client.post("/api/extra-releases", json=body())
            yield client

    async def test_refused_while_lidarr_has_files_on_it(
        self, admin: httpx.AsyncClient, lidarr: respx.MockRouter
    ) -> None:
        lidarr.get("/album", params={"foreignAlbumId": DUMMY}).respond(
            200, json=lidarr_album((70, JAPAN), (71, "6016116"))
        )
        tracks = lidarr.get("/track", params={"albumReleaseId": 71}).respond(
            200, json=lidarr_tracks(with_files=1)
        )

        refused = await admin.delete("/api/extra-releases/6016116")
        forced = await admin.delete("/api/extra-releases/6016116", params={"force": "true"})

        assert tracks.called
        assert refused.status_code == 409
        assert "files on 1 of this release's tracks" in refused.json()["detail"]
        assert forced.status_code == 409
        assert (await admin.get("/api/extra-releases/6016116")).status_code == 200

    async def test_allowed_once_no_files_are_on_it(
        self, admin: httpx.AsyncClient, lidarr: respx.MockRouter, app: FastAPI
    ) -> None:
        lidarr.get("/album", params={"foreignAlbumId": DUMMY}).respond(
            200, json=lidarr_album((70, JAPAN), (71, "6016116"))
        )
        lidarr.get("/track", params={"albumReleaseId": 71}).respond(
            200, json=lidarr_tracks(with_files=0)
        )

        response = await admin.delete("/api/extra-releases/6016116")

        assert response.status_code == 200
        assert app.state.refresh.requested[-1] == [PORTISHEAD]

    @pytest.mark.parametrize(
        "albums",
        [pytest.param([], id="no album"), pytest.param(lidarr_album((70, JAPAN)), id="no release")],
    )
    async def test_allowed_when_lidarr_doesnt_have_it(
        self, admin: httpx.AsyncClient, lidarr: respx.MockRouter, albums: list[dict[str, Any]]
    ) -> None:
        lidarr.get("/album", params={"foreignAlbumId": DUMMY}).respond(200, json=albums)

        response = await admin.delete("/api/extra-releases/6016116")

        assert response.status_code == 200

    async def test_lidarr_unreachable_needs_force(
        self, admin: httpx.AsyncClient, lidarr: respx.MockRouter
    ) -> None:
        lidarr.get("/album").mock(side_effect=httpx.ConnectError("refused"))

        refused = await admin.delete("/api/extra-releases/6016116")
        forced = await admin.delete("/api/extra-releases/6016116", params={"force": "true"})

        assert refused.status_code == 503
        assert forced.status_code == 200
