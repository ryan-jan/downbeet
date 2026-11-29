import asyncio
import json
import logging
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from pydantic import SecretStr

from downbeet.lidarr import (
    LidarrAuthError,
    LidarrClient,
    LidarrError,
    LidarrUnavailable,
)

BASE = "http://lidarr.test:8686"
API = f"{BASE}/api/v1"
KEY = "test-api-key-0123456789"
FIXTURES = Path(__file__).parent / "fixtures" / "lidarr"
PORTISHEAD = "8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11"
DUMMY = "48140466-cff6-3222-bd55-63c27e43190d"
JAPAN = "e9a123bd-711f-4e19-a06f-5aff5330daa8"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture
def lidarr() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=API, assert_all_called=False) as router:
        yield router


@pytest.fixture
async def client() -> AsyncIterator[LidarrClient]:
    c = LidarrClient(BASE, SecretStr(KEY), timeout=5)
    yield c
    await c.aclose()


class TestReads:
    async def test_sends_the_api_key_header(
        self, client: LidarrClient, lidarr: respx.MockRouter
    ) -> None:
        route = lidarr.get("/artist").respond(200, json=fixture("artists.json"))

        await client.artists()

        assert route.calls.last.request.headers["x-api-key"] == KEY

    async def test_artists(self, client: LidarrClient, lidarr: respx.MockRouter) -> None:
        lidarr.get("/artist").respond(200, json=fixture("artists.json"))

        (artist,) = await client.artists()

        assert (artist.id, artist.foreign_artist_id, artist.artist_name) == (
            1,
            PORTISHEAD,
            "Portishead",
        )
        assert artist.path == "/music/Portishead"

    async def test_artist_by_id_and_missing(
        self, client: LidarrClient, lidarr: respx.MockRouter
    ) -> None:
        lidarr.get("/artist/1").respond(200, json=fixture("artist.json"))
        lidarr.get("/artist/9").respond(404, json={"message": "NotFound"})

        assert (await client.artist(1)).artist_name == "Portishead"  # type: ignore[union-attr]
        assert await client.artist(9) is None

    async def test_artist_by_mbid(self, client: LidarrClient, lidarr: respx.MockRouter) -> None:
        route = lidarr.get("/artist", params={"mbId": PORTISHEAD}).respond(
            200, json=fixture("artist-by-mbid.json")
        )
        lidarr.get("/artist", params={"mbId": DUMMY}).respond(200, json=[])

        found = await client.artist_by_mbid(PORTISHEAD)

        assert found is not None and found.id == 1
        assert route.called
        assert await client.artist_by_mbid(DUMMY) is None

    async def test_albums_by_artist(self, client: LidarrClient, lidarr: respx.MockRouter) -> None:
        lidarr.get("/album", params={"artistId": "1"}).respond(
            200, json=fixture("albums-by-artist.json")
        )

        albums = await client.albums(1)

        assert DUMMY in {a.foreign_album_id for a in albums}
        assert all(a.artist_id == 1 for a in albums)

    async def test_album_with_its_selected_release(
        self, client: LidarrClient, lidarr: respx.MockRouter
    ) -> None:
        lidarr.get("/album/2").respond(200, json=fixture("album.json"))

        album = await client.album(2)

        assert album is not None
        assert album.foreign_album_id == DUMMY
        assert len(album.releases) == 20
        assert album.selected_release is not None
        assert album.selected_release.foreign_release_id == JAPAN
        assert album.statistics is not None and album.statistics.track_file_count == 11

    async def test_album_by_mbid(self, client: LidarrClient, lidarr: respx.MockRouter) -> None:
        lidarr.get("/album", params={"foreignAlbumId": DUMMY}).respond(
            200, json=fixture("album-by-mbid.json")
        )
        lidarr.get("/album", params={"foreignAlbumId": PORTISHEAD}).respond(200, json=[])

        assert (await client.album_by_mbid(DUMMY)).id == 2  # type: ignore[union-attr]
        assert await client.album_by_mbid(PORTISHEAD) is None

    async def test_track_files(self, client: LidarrClient, lidarr: respx.MockRouter) -> None:
        lidarr.get("/trackfile", params={"albumId": "2"}).respond(
            200, json=fixture("trackfiles-by-album.json")
        )
        lidarr.get("/trackfile", params={"unmapped": "true"}).respond(
            200, json=fixture("trackfiles-unmapped.json")
        )

        files = await client.track_files(2)
        (stray,) = await client.unmapped_track_files()

        assert len(files) == 11
        assert files[0].path.startswith("/music/Portishead/")
        assert (stray.path, stray.album_id) == ("/music/Portishead/stray.flac", 0)

    async def test_tracks(self, client: LidarrClient, lidarr: respx.MockRouter) -> None:
        by_album = lidarr.get("/track", params={"albumId": "2"}).respond(
            200, json=fixture("tracks-by-album.json")
        )
        by_release = lidarr.get("/track", params={"albumReleaseId": "21"}).respond(
            200, json=fixture("tracks-by-album.json")
        )

        tracks = await client.tracks(album_id=2)
        await client.tracks(album_release_id=21)

        assert len(tracks) == 11
        assert all(t.has_file and t.track_file_id for t in tracks)
        assert by_album.called and by_release.called

    async def test_tracks_needs_a_filter(self, client: LidarrClient) -> None:
        with pytest.raises(ValueError, match="album_id"):
            await client.tracks()

    async def test_metadata_provider(self, client: LidarrClient, lidarr: respx.MockRouter) -> None:
        lidarr.get("/config/metadataprovider").respond(200, json=fixture("metadataprovider.json"))

        config = await client.metadata_provider()

        assert (config.id, config.metadata_source) == (1, "")


class TestCommands:
    async def test_refresh_one_artist(self, client: LidarrClient, lidarr: respx.MockRouter) -> None:
        route = lidarr.post("/command").respond(201, json=fixture("command-queued.json"))

        command = await client.refresh_artist(1)

        assert json.loads(route.calls.last.request.content) == {
            "name": "RefreshArtist",
            "artistIds": [1],
        }
        assert (command.id, command.status, command.finished) == (48, "started", False)

    async def test_rescan_folders(self, client: LidarrClient, lidarr: respx.MockRouter) -> None:
        route = lidarr.post("/command").respond(201, json=fixture("command-queued.json"))

        await client.rescan_folders(["/music/Portishead"])

        assert json.loads(route.calls.last.request.content) == {
            "name": "RescanFolders",
            "folders": ["/music/Portishead"],
        }

    async def test_rescan_unmatched_files_too(
        self, client: LidarrClient, lidarr: respx.MockRouter
    ) -> None:
        route = lidarr.post("/command").respond(201, json=fixture("command-queued.json"))

        await client.rescan_folders(["/music/Portishead/Dummy"], unmatched_too=True)

        assert json.loads(route.calls.last.request.content) == {
            "name": "RescanFolders",
            "folders": ["/music/Portishead/Dummy"],
            "filter": "matched",
        }

    async def test_wait_for_command_polls_until_finished(
        self, client: LidarrClient, lidarr: respx.MockRouter
    ) -> None:
        lidarr.get("/command/48").mock(
            side_effect=[
                httpx.Response(200, json=fixture("command-queued.json")),
                httpx.Response(200, json=fixture("command-queued.json")),
                httpx.Response(200, json=fixture("command-completed.json")),
            ]
        )

        command = await client.wait_for_command(48, poll=0)

        assert command.status == "completed"
        assert command.finished

    async def test_wait_for_command_can_be_bounded(
        self, client: LidarrClient, lidarr: respx.MockRouter
    ) -> None:
        lidarr.get("/command/48").respond(200, json=fixture("command-queued.json"))

        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await client.wait_for_command(48, poll=0.01)


class TestErrors:
    @pytest.mark.parametrize(
        ("response", "error"),
        [
            (httpx.Response(401), LidarrAuthError),
            (httpx.Response(403), LidarrAuthError),
            (httpx.Response(500, text="boom"), LidarrError),
            (httpx.Response(200, text="<html>"), LidarrError),
        ],
    )
    async def test_http_failures(
        self,
        client: LidarrClient,
        lidarr: respx.MockRouter,
        response: httpx.Response,
        error: type[Exception],
    ) -> None:
        lidarr.get("/artist").mock(return_value=response)

        with pytest.raises(error):
            await client.artists()

    @pytest.mark.parametrize(
        "exc",
        [httpx.ConnectError("refused"), httpx.ReadTimeout("slow")],
        ids=["connect", "timeout"],
    )
    async def test_unreachable(
        self, client: LidarrClient, lidarr: respx.MockRouter, exc: Exception
    ) -> None:
        lidarr.get("/artist").mock(side_effect=exc)

        with pytest.raises(LidarrUnavailable):
            await client.artists()

    @pytest.mark.parametrize(
        "response",
        [httpx.Response(401), httpx.Response(500), httpx.ConnectError("refused")],
        ids=["401", "500", "connect"],
    )
    async def test_the_key_never_reaches_messages_or_logs(
        self,
        client: LidarrClient,
        lidarr: respx.MockRouter,
        caplog: pytest.LogCaptureFixture,
        response: httpx.Response | Exception,
    ) -> None:
        caplog.set_level(logging.DEBUG)
        route = lidarr.get("/artist")
        if isinstance(response, Exception):
            route.mock(side_effect=response)
        else:
            route.mock(return_value=response)

        with pytest.raises(LidarrError) as exc:
            await client.artists()

        assert KEY not in str(exc.value)
        assert KEY not in repr(exc.value)
        assert KEY not in caplog.text
