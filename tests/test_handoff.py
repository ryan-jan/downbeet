"""The handoff to Lidarr after an apply, against a mocked Lidarr API."""

import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from pydantic import SecretStr

from downbeet.handoff import LidarrHandoff
from downbeet.lidarr import LidarrClient, PathMapper
from downbeet.store.db import Database
from downbeet.store.mappings import MappingRepository
from downbeet.tagging.models import ApplyResult

BASE = "http://lidarr.test:8686"
API = f"{BASE}/api/v1"
FIXTURES = Path(__file__).parent / "fixtures" / "lidarr"
PORTISHEAD = "8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11"
JAPAN = "e9a123bd-711f-4e19-a06f-5aff5330daa8"
FOLDER = "/music/Portishead/Dummy"
REFRESH = 50


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


def command(id: int, name: str, status: str, **body: Any) -> dict[str, Any]:
    return {"id": id, "name": name, "status": status, "body": {"name": name, **body}}


def lidarrs_rescan(status: str = "started", **body: Any) -> dict[str, Any]:
    """The rescan Lidarr queues itself after a refresh that changed an album's metadata."""
    return command(
        REFRESH + 1,
        "RescanFolders",
        status,
        **({"folders": ["/music"], "filter": "matched", "artistIds": [1]} | body),
    )


class Lidarr:
    """A mocked Lidarr whose command history and unmatched files a test can change."""

    def __init__(self, router: respx.MockRouter):
        self.history: list[dict[str, Any]] = []
        self.unmatched: list[dict[str, Any]] = []
        self.rescans: list[dict[str, Any]] = []
        self.stuck = False
        # Rescans Lidarr queues once the one with the given ID finishes.
        self.then: dict[int, dict[str, Any]] = {}
        self.manual_import = router.get("/manualimport").mock(
            side_effect=lambda _: httpx.Response(200, json=self.unmatched)
        )
        router.get("/artist", params={"mbId": PORTISHEAD}).respond(
            200, json=fixture("artist-by-mbid.json")
        )
        router.post("/command").mock(side_effect=self._post)
        router.get("/command").mock(side_effect=lambda _: httpx.Response(200, json=self.history))
        router.get(url__regex=r"/command/(?P<id>\d+)$").mock(side_effect=self._get)

    def _post(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["name"] == "RescanFolders":
            self.rescans.append(body)
            return httpx.Response(
                201, json=command(90, "RescanFolders", "queued", folders=body["folders"])
            )
        return httpx.Response(201, json=command(REFRESH, body["name"], "started"))

    def _get(self, request: httpx.Request, id: str) -> httpx.Response:
        if int(id) == REFRESH:
            return httpx.Response(200, json=command(REFRESH, "RefreshArtist", "completed"))
        # Lidarr's own rescans finish when they're waited on, unless they're stuck.
        found = next(c for c in self.history if c["id"] == int(id))
        if not self.stuck:
            found["status"] = "completed"
            if (queued := self.then.pop(int(id), None)) is not None:
                self.history.append(queued)
        return httpx.Response(200, json=found)


@pytest.fixture
def lidarr() -> Iterator[Lidarr]:
    with respx.mock(base_url=API, assert_all_called=False) as router:
        yield Lidarr(router)


@pytest.fixture
async def handoff(tmp_path: Path) -> AsyncIterator[LidarrHandoff]:
    db = Database(tmp_path / "downbeet.db")
    db.migrate()
    client = LidarrClient(BASE, SecretStr("test-api-key"), timeout=5)
    yield LidarrHandoff(
        client, MappingRepository(db), PathMapper({}), poll=0, refresh_time_limit=0.5
    )
    await client.aclose()


def applied() -> ApplyResult:
    return ApplyResult(
        folder=FOLDER,
        source="Discogs",
        album_id="3064618",
        album="Dummy",
        albumartist="Portishead",
        mb_albumid=JAPAN,
        musicbrainz_release_id=JAPAN,
        musicbrainz_artist_id=PORTISHEAD,
    )


class TestRescanAfterApply:
    async def test_lidarrs_own_rescan_is_enough_when_it_matched_everything(
        self, handoff: LidarrHandoff, lidarr: Lidarr
    ) -> None:
        lidarr.history = [lidarrs_rescan(), command(REFRESH, "RefreshArtist", "completed")]
        progress: list[str] = []

        notes = await handoff.after_apply(applied(), None, progress.append)

        assert lidarr.rescans == []
        assert lidarr.manual_import.calls.last.request.url.params["folder"] == FOLDER
        assert notes == [
            f"Asked Lidarr to refresh Portishead. Its own rescan matched the files in {FOLDER}."
        ]
        assert progress == [
            "asking Lidarr to refresh the artist",
            "waiting for Lidarr's own rescan",
            "checking for files Lidarr hasn't matched",
        ]

    async def test_files_still_unmatched_after_lidarrs_rescan_get_another(
        self, handoff: LidarrHandoff, lidarr: Lidarr
    ) -> None:
        lidarr.history = [lidarrs_rescan()]
        lidarr.unmatched = fixture("manualimport-artist-folder.json")[1:2]

        notes = await handoff.after_apply(applied(), None)

        assert lidarr.rescans == [
            {"name": "RescanFolders", "folders": [FOLDER], "filter": "matched"}
        ]
        assert notes == [
            f"Asked Lidarr to refresh Portishead and rescan {FOLDER}, so it matches the files."
        ]

    async def test_no_rescan_of_lidarrs_own_means_downbeet_sends_one(
        self, handoff: LidarrHandoff, lidarr: Lidarr
    ) -> None:
        progress: list[str] = []

        await handoff.after_apply(applied(), None, progress.append)

        assert len(lidarr.rescans) == 1
        assert not lidarr.manual_import.called
        assert progress == [
            "asking Lidarr to refresh the artist",
            "asking Lidarr to rescan the folder",
        ]

    @pytest.mark.parametrize(
        "theirs",
        [
            pytest.param(lidarrs_rescan(status="completed"), id="finished"),
            pytest.param(lidarrs_rescan(folders=["/other"]), id="another folder"),
            pytest.param(lidarrs_rescan(artistIds=[2]), id="another artist"),
        ],
    )
    async def test_rescans_that_dont_cover_the_album_are_ignored(
        self, handoff: LidarrHandoff, lidarr: Lidarr, theirs: dict[str, Any]
    ) -> None:
        lidarr.history = [theirs]

        await handoff.after_apply(applied(), None)

        assert len(lidarr.rescans) == 1
        assert not lidarr.manual_import.called

    async def test_the_folder_watchers_rescan_is_waited_for_too(
        self, handoff: LidarrHandoff, lidarr: Lidarr
    ) -> None:
        # Lidarr's root folder watcher queues one when the apply writes the files.
        watchers = lidarrs_rescan(filter="known") | {"id": REFRESH - 1}
        del watchers["body"]["artistIds"]
        lidarr.history = [watchers]

        await handoff.after_apply(applied(), None)

        assert lidarr.rescans == []
        assert watchers["status"] == "completed"

    async def test_a_rescan_queued_after_lidarrs_first_is_waited_for(
        self, handoff: LidarrHandoff, lidarr: Lidarr
    ) -> None:
        later = lidarrs_rescan(filter="known") | {"id": REFRESH + 2}
        lidarr.history = [lidarrs_rescan()]
        lidarr.then = {REFRESH + 1: later}
        lidarr.unmatched = fixture("manualimport-artist-folder.json")[1:2]

        await handoff.after_apply(applied(), None)

        assert later["status"] == "completed"
        assert len(lidarr.rescans) == 1

    async def test_a_rescan_of_every_folder_covers_the_album(
        self, handoff: LidarrHandoff, lidarr: Lidarr
    ) -> None:
        theirs = lidarrs_rescan()
        del theirs["body"]["folders"], theirs["body"]["artistIds"]
        lidarr.history = [theirs]

        await handoff.after_apply(applied(), None)

        assert lidarr.rescans == []

    async def test_lidarrs_rescan_still_running_isnt_raced(
        self, handoff: LidarrHandoff, lidarr: Lidarr
    ) -> None:
        lidarr.history = [lidarrs_rescan()]
        lidarr.stuck = True

        notes = await handoff.after_apply(applied(), None)

        assert lidarr.rescans == []
        assert notes == [
            "Asked Lidarr to refresh Portishead. It's still rescanning, and should match the "
            f"files in {FOLDER} when it's done."
        ]
