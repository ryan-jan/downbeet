import asyncio
import shutil
from pathlib import Path
from typing import Any

import httpx
import mediafile
import pytest
from fastapi import FastAPI

from downbeet.library import LibraryScan, library_scan_runner
from downbeet.lidarr import (
    Album,
    AlbumRelease,
    Artist,
    LidarrUnavailable,
    PathMapper,
    TrackFile,
)
from downbeet.lidarr.models import AlbumStatistics
from downbeet.store import InboxRepository, InboxSource, InboxState, NewInboxItem
from downbeet.tags import source_release_field

AUDIO = Path(__file__).parent / "fixtures" / "audio" / "silence.flac"
LIDARR_ROOT = "/data/music"

PORTISHEAD = "8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11"
MASSIVE = "10adbe5e-a2c0-4bf3-8249-2b4cbf6e6ca8"
JAPAN = "e9a123bd-711f-4e19-a06f-5aff5330daa8"


class FakeLidarr:
    """Lidarr's artists, albums and files, built up by `add`, counting every call."""

    def __init__(self, root: Path):
        self.root = root
        self.artist_list: list[Artist] = []
        self.album_list: dict[int, list[Album]] = {}
        self.files: dict[int, list[TrackFile]] = {}
        self.calls = 0
        self.fail = False
        self._next = 100

    def _id(self) -> int:
        self._next += 1
        return self._next

    def add(
        self,
        artist_name: str,
        artist_mbid: str,
        title: str,
        *,
        release_tag: str | None = None,
        discogs_tag: str | None = None,
        files: int = 2,
        unreadable: bool = False,
    ) -> Album:
        artist = next((a for a in self.artist_list if a.artist_name == artist_name), None)
        if artist is None:
            artist = Artist(id=self._id(), foreign_artist_id=artist_mbid, artist_name=artist_name)
            self.artist_list.append(artist)
        album = Album(
            id=self._id(),
            title=title,
            foreign_album_id=f"00000000-0000-0000-0000-{self._next:012d}",
            artist_id=artist.id,
            releases=[
                AlbumRelease(id=self._id(), foreign_release_id=JAPAN, title=title, monitored=True)
            ],
            statistics=AlbumStatistics(track_file_count=files),
        )
        self.album_list.setdefault(artist.id, []).append(album)
        folder = self.root / artist_name / title
        folder.mkdir(parents=True)
        track_files = []
        for n in range(1, files + 1):
            path = folder / f"{n:02d}.flac"
            if unreadable:
                path.write_bytes(b"not audio")
            else:
                shutil.copy(AUDIO, path)
                tags = mediafile.MediaFile(path)
                tags.mb_albumid = release_tag
                setattr(tags, source_release_field("Discogs"), discogs_tag)
                tags.save()
            lidarr_path = f"{LIDARR_ROOT}/{artist_name}/{title}/{path.name}"
            track_files.append(TrackFile(id=self._id(), path=lidarr_path, album_id=album.id))
        self.files[album.id] = track_files
        return album

    async def artists(self) -> list[Artist]:
        self.calls += 1
        if self.fail:
            raise LidarrUnavailable("can't reach Lidarr for GET /artist: ConnectError")
        return self.artist_list

    async def albums(self, artist_id: int) -> list[Album]:
        self.calls += 1
        return self.album_list.get(artist_id, [])

    async def track_files(self, album_id: int) -> list[TrackFile]:
        self.calls += 1
        return self.files.get(album_id, [])


@pytest.fixture
def music(tmp_path: Path) -> Path:
    return tmp_path / "music"


@pytest.fixture
def lidarr(music: Path) -> FakeLidarr:
    fake = FakeLidarr(music)
    fake.add("Portishead", PORTISHEAD, "Dummy", release_tag="3064618")
    fake.add("Portishead", PORTISHEAD, "Third", release_tag="b6f9ad1f-2a5d-4c1e-9b8c-0e7a1d2f3a4b")
    fake.add("Massive Attack", MASSIVE, "Mezzanine", release_tag=JAPAN, discogs_tag="1234")
    fake.add("Massive Attack", MASSIVE, "Blue Lines")
    fake.add("Massive Attack", MASSIVE, "Protection", unreadable=True)
    # Lidarr knows the album but has no files for it, so it isn't in the library.
    empty = fake.add("Portishead", PORTISHEAD, "Roseland NYC Live", files=0)
    assert empty.statistics is not None
    return fake


@pytest.fixture
def scanning(app: FastAPI, client: httpx.AsyncClient, lidarr: FakeLidarr, music: Path) -> None:
    # Depends on client so the lifespan has run, then swaps in a scan against the fake Lidarr.
    scan = LibraryScan(lidarr, app.state.library, PathMapper({LIDARR_ROOT: str(music)}))
    app.state.library_scan = library_scan_runner(scan)


async def scan(client: httpx.AsyncClient) -> dict[str, Any]:
    started = await client.post("/api/library/scan")
    assert started.status_code == 202
    for _ in range(200):
        report: dict[str, Any] = (await client.get("/api/library/scan")).json()
        if report["state"] in ("completed", "failed"):
            return report
        await asyncio.sleep(0.01)
    raise AssertionError("scan never finished")


def titles(listing: dict[str, Any]) -> list[str]:
    return [a["title"] for a in listing["albums"]]


@pytest.mark.usefixtures("scanning")
class TestScan:
    async def test_indexes_albums_with_files_and_their_release_ids(
        self, client: httpx.AsyncClient, music: Path
    ) -> None:
        report = await scan(client)

        assert report["state"] == "completed"
        assert (report["albums_total"], report["albums_seen"], report["unreadable"]) == (5, 5, 1)
        listing = (await client.get("/api/library")).json()
        assert listing["total"] == 5
        assert listing["scanned_at"] is not None
        # By artist, then title.
        assert titles(listing) == ["Blue Lines", "Mezzanine", "Protection", "Dummy", "Third"]
        dummy = listing["albums"][3]
        assert {k: dummy[k] for k in ("artist_name", "release_id", "file_count")} == {
            "artist_name": "Portishead",
            "release_id": JAPAN,
            "file_count": 2,
        }
        assert dummy["lidarr_folder"] == f"{LIDARR_ROOT}/Portishead/Dummy"
        assert dummy["folder"] == str(music / "Portishead" / "Dummy")
        assert (dummy["release_tag"], dummy["other_source"]) == ("3064618", True)
        mezzanine = listing["albums"][1]
        assert (mezzanine["source_tag"], mezzanine["other_source"]) == ("1234", True)
        protection = listing["albums"][2]
        assert protection["read_error"] is not None
        assert protection["other_source"] is False

    async def test_listing_asks_lidarr_nothing(
        self, client: httpx.AsyncClient, lidarr: FakeLidarr
    ) -> None:
        await scan(client)
        calls = lidarr.calls

        await client.get("/api/library")
        await client.get("/api/library/artists")

        assert lidarr.calls == calls

    async def test_filters(self, client: httpx.AsyncClient) -> None:
        await scan(client)
        artists = (await client.get("/api/library/artists")).json()
        massive = next(a for a in artists if a["name"] == "Massive Attack")

        async def listed(**params: Any) -> list[str]:
            return titles((await client.get("/api/library", params=params)).json())

        assert [(a["name"], a["albums"], a["other_source"]) for a in artists] == [
            ("Massive Attack", 3, 1),
            ("Portishead", 2, 1),
        ]
        assert await listed(other_source="false") == ["Blue Lines", "Protection", "Third"]
        assert await listed(other_source="true") == ["Mezzanine", "Dummy"]
        assert await listed(artist_id=massive["id"], other_source="false") == [
            "Blue Lines",
            "Protection",
        ]
        assert await listed(q="dum") == ["Dummy"]
        assert await listed(q="100%") == []
        page = (await client.get("/api/library", params={"offset": 1, "limit": 2})).json()
        assert (page["total"], titles(page)) == (5, ["Mezzanine", "Protection"])

    async def test_a_failed_scan_keeps_the_last_index(
        self, client: httpx.AsyncClient, lidarr: FakeLidarr
    ) -> None:
        await scan(client)
        lidarr.fail = True

        report = await scan(client)

        assert report["state"] == "failed"
        assert "can't reach Lidarr" in report["error"]
        assert (await client.get("/api/library")).json()["total"] == 5

    async def test_a_rescan_drops_albums_that_lost_their_files(
        self, client: httpx.AsyncClient, lidarr: FakeLidarr
    ) -> None:
        await scan(client)
        massive = next(a for a in lidarr.artist_list if a.artist_name == "Massive Attack")
        lidarr.album_list[massive.id] = []

        await scan(client)

        assert titles((await client.get("/api/library")).json()) == ["Dummy", "Third"]


async def test_scanning_needs_lidarr(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/library/scan")

    assert response.status_code == 503
    assert "DOWNBEET_LIDARR_URL" in response.text
    assert (await client.get("/api/library")).json() == {
        "total": 0,
        "albums": [],
        "scanned_at": None,
    }


@pytest.mark.usefixtures("scanning")
class TestQueue:
    async def test_queues_albums_without_asking_anyone(
        self, client: httpx.AsyncClient, lidarr: FakeLidarr, music: Path
    ) -> None:
        await scan(client)
        calls = lidarr.calls
        dummy = (await client.get("/api/library", params={"q": "Dummy"})).json()["albums"][0]

        result = await client.post(
            "/api/library/queue", json={"album_ids": [dummy["lidarr_album_id"]]}
        )

        assert result.json() == {"added": 1, "already_open": 0, "kept_decision": 0}
        assert lidarr.calls == calls
        [item] = (await client.get("/api/inbox")).json()
        assert item["folder"] == str(music / "Portishead" / "Dummy")
        assert item["sources"] == ["library"]
        assert (item["artist_name"], item["album_title"]) == ("Portishead", "Dummy")
        assert (item["lidarr_album_id"], item["guess_release_id"]) == (
            dummy["lidarr_album_id"],
            JAPAN,
        )
        listed = (await client.get("/api/library", params={"q": "Dummy"})).json()["albums"][0]
        assert (listed["inbox_item_id"], listed["inbox_state"]) == (item["id"], "new")

    async def test_a_repeated_bulk_add_keeps_decisions(
        self, app: FastAPI, client: httpx.AsyncClient
    ) -> None:
        await scan(client)
        body = {"matching": True, "other_source": False}
        first = (await client.post("/api/library/queue", json=body)).json()
        items = {i["album_title"]: i for i in (await client.get("/api/inbox")).json()}
        inbox: InboxRepository = app.state.inbox
        inbox.set_state(items["Blue Lines"]["id"], InboxState.SKIPPED)
        inbox.set_state(items["Third"]["id"], InboxState.TAGGED)

        again = (await client.post("/api/library/queue", json=body)).json()

        assert first == {"added": 3, "already_open": 0, "kept_decision": 0}
        assert again == {"added": 0, "already_open": 1, "kept_decision": 2}
        states = {i.album_title: i.state for i in inbox.find(None)}
        assert states == {"Blue Lines": "skipped", "Protection": "new", "Third": "tagged"}

    async def test_queueing_everything_needs_saying_so(self, client: httpx.AsyncClient) -> None:
        response = await client.post("/api/library/queue", json={})

        assert response.status_code == 422
        assert "matching" in response.text

    async def test_a_lidarr_scan_leaves_queued_albums_alone(
        self, app: FastAPI, client: httpx.AsyncClient, music: Path
    ) -> None:
        inbox: InboxRepository = app.state.inbox
        folder = str(music / "Portishead" / "Dummy")
        # Lidarr once couldn't match the album, then did, and it was queued from the library.
        inbox.upsert(NewInboxItem(folder=folder, source=InboxSource.LIDARR_UNMATCHED))
        inbox.mark_matched(set())
        await scan(client)
        await client.post("/api/library/queue", json={"matching": True, "q": "Dummy"})

        inbox.mark_matched(set())

        item = inbox.by_folder(folder)
        assert item is not None
        assert item.state is InboxState.NEW
        assert item.sources == [InboxSource.LIDARR_UNMATCHED, InboxSource.LIBRARY]


class TestNext:
    @pytest.fixture
    def items(self, app: FastAPI, client: httpx.AsyncClient) -> dict[str, int]:
        inbox: InboxRepository = app.state.inbox
        made = {}
        for folder, artist, album in [
            ("/m/c", "Portishead", "Third"),
            ("/m/a", "massive attack", "Mezzanine"),
            ("/m/x", None, None),
            ("/m/b", "Portishead", "Dummy"),
        ]:
            item, _ = inbox.upsert(
                NewInboxItem(
                    folder=folder, source=InboxSource.MANUAL, artist_name=artist, album_title=album
                )
            )
            made[folder] = item.id
        return made

    async def next_folder(self, client: httpx.AsyncClient, after: int | None = None) -> Any:
        params = {"after": after} if after is not None else {}
        item = (await client.get("/api/inbox/next", params=params)).json()
        return item and item["folder"]

    async def test_goes_by_artist_then_album(
        self, client: httpx.AsyncClient, items: dict[str, int]
    ) -> None:
        listed = [i["folder"] for i in (await client.get("/api/inbox")).json()]

        assert listed == ["/m/a", "/m/b", "/m/c", "/m/x"]
        assert await self.next_folder(client) == "/m/a"
        assert await self.next_folder(client, items["/m/a"]) == "/m/b"
        assert await self.next_folder(client, items["/m/x"]) == "/m/a"

    async def test_carries_on_after_an_item_that_was_just_tagged(
        self, app: FastAPI, client: httpx.AsyncClient, items: dict[str, int]
    ) -> None:
        inbox: InboxRepository = app.state.inbox
        inbox.set_state(items["/m/b"], InboxState.TAGGED)

        assert await self.next_folder(client, items["/m/b"]) == "/m/c"
        # Where the pass left off, with the tagged item gone.
        inbox.set_state(items["/m/a"], InboxState.SKIPPED)
        assert await self.next_folder(client) == "/m/c"

    async def test_null_when_nothing_is_open(self, client: httpx.AsyncClient) -> None:
        assert (await client.get("/api/inbox/next")).json() is None
