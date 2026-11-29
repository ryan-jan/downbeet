import asyncio
import base64
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import TypeAdapter
from signing_in import sign_in

from downbeet.app import create_app
from downbeet.inbox import FolderWatcher, InboxFeed, guess_from, mark_from_tagging
from downbeet.lidarr import ManualImportItem, PathMapper, TrackFile
from downbeet.lidarr.models import Rejection
from downbeet.proposals import Proposer, ProposeReport
from downbeet.settings import Settings
from downbeet.store import (
    Database,
    InboxRepository,
    InboxSource,
    InboxState,
    MappingRepository,
    NewInboxItem,
    NewMapping,
    ProposalRepository,
    ProposalStatus,
)

FIXTURE = Path(__file__).parent / "fixtures" / "lidarr" / "manualimport-artist-folder.json"
AUDIO = Path(__file__).parent / "fixtures" / "audio" / "silence.flac"
ARTIST_FOLDER = "/music/Portishead"
ALBUM_FOLDER = "/music/Portishead/Dummy (Japanese Edition)"
US = "8f468f36-8c7e-4fc1-9166-50664d267127"
DUMMY = "48140466-cff6-3222-bd55-63c27e43190d"
PORTISHEAD = "8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11"


def recorded() -> list[ManualImportItem]:
    return TypeAdapter(list[ManualImportItem]).validate_json(FIXTURE.read_text())


class FakeLidarr:
    def __init__(self, items: list[ManualImportItem]):
        self.items = items

    async def unmapped_track_files(self) -> list[TrackFile]:
        return [TrackFile(id=n, path=i.path) for n, i in enumerate(self.items, start=1)]

    async def manual_import(self, folder: str) -> list[ManualImportItem]:
        return [i for i in self.items if i.path.startswith(folder + "/")]


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "downbeet.db")
    database.migrate()
    return database


@pytest.fixture
def inbox(db: Database) -> InboxRepository:
    return InboxRepository(db)


@pytest.fixture
def local(tmp_path: Path) -> Path:
    return tmp_path / "library"


@pytest.fixture
def feed(inbox: InboxRepository, local: Path) -> InboxFeed:
    return InboxFeed(inbox, PathMapper({"/music": str(local)}))


def new(folder: str, source: InboxSource = InboxSource.MANUAL, **guess: Any) -> NewInboxItem:
    return NewInboxItem(folder=folder, source=source, **guess)


class TestRepository:
    def test_one_folder_is_one_item_with_every_source(self, inbox: InboxRepository) -> None:
        first, created = inbox.upsert(new("/m/a", InboxSource.FOLDER))
        second, again = inbox.upsert(new("/m/a", InboxSource.LIDARR_UNMATCHED, album_title="A"))

        assert (created, again) == (True, False)
        assert second.id == first.id
        assert second.sources == [InboxSource.FOLDER, InboxSource.LIDARR_UNMATCHED]
        assert second.album_title == "A"
        assert len(inbox.find(None)) == 1

    def test_a_newer_guess_replaces_an_older_one(self, inbox: InboxRepository) -> None:
        inbox.upsert(new("/m/a", guess_score=70.0, album_title="Old"))
        item, _ = inbox.upsert(new("/m/a", guess_score=79.6))

        assert (item.guess_score, item.album_title) == (79.6, "Old")

    @pytest.mark.parametrize("state", [InboxState.SKIPPED, InboxState.TAGGED])
    def test_decisions_survive_later_findings(
        self, inbox: InboxRepository, state: InboxState
    ) -> None:
        item, _ = inbox.upsert(new("/m/a"))
        inbox.set_state(item.id, state)

        again, _ = inbox.upsert(new("/m/a", InboxSource.LIDARR_UNMATCHED), reopen_matched=True)

        assert again.state is state

    def test_a_matched_item_comes_back_only_when_asked(self, inbox: InboxRepository) -> None:
        item, _ = inbox.upsert(new("/m/a", InboxSource.LIDARR_UNMATCHED))
        inbox.set_state(item.id, InboxState.MATCHED)

        assert inbox.upsert(new("/m/a"))[0].state is InboxState.MATCHED
        assert inbox.upsert(new("/m/a"), reopen_matched=True)[0].state is InboxState.NEW

    def test_only_items_lidarr_knows_can_be_matched(self, inbox: InboxRepository) -> None:
        inbox.upsert(new("/m/lidarr", InboxSource.LIDARR_UNMATCHED))
        inbox.upsert(new("/m/watched", InboxSource.FOLDER))
        inbox.upsert(new("/m/still", InboxSource.LIDARR_UNMATCHED))

        matched = inbox.mark_matched({"/m/still"})

        assert [i.folder for i in matched] == ["/m/lidarr"]
        assert {i.folder for i in inbox.find()} == {"/m/watched", "/m/still"}

    def test_filters(self, inbox: InboxRepository) -> None:
        a, _ = inbox.upsert(new("/m/a", InboxSource.FOLDER))
        inbox.upsert(new("/m/b", InboxSource.LIDARR_UNMATCHED))
        inbox.set_state(a.id, InboxState.SKIPPED)

        assert [i.folder for i in inbox.find()] == ["/m/b"]
        assert [i.folder for i in inbox.find([InboxState.SKIPPED])] == ["/m/a"]
        assert [i.folder for i in inbox.find(None, InboxSource.FOLDER)] == ["/m/a"]


class TestGuess:
    def test_reads_lidarr_s_pick_and_score(self) -> None:
        album_files = [i for i in recorded() if i.path.startswith(ALBUM_FOLDER + "/")]

        guess = guess_from(album_files)

        assert (guess.artist_name, guess.album_title) == ("Portishead", "Dummy")
        assert (guess.guess_album_id, guess.guess_release_id) == (DUMMY, US)
        assert (guess.guess_score, guess.guess_reasons) == (79.6, "album, album id")

    def test_no_album_still_names_the_artist(self) -> None:
        stray = [i for i in recorded() if i.path.endswith("stray.flac")]

        guess = guess_from(stray)

        assert guess.artist_name == "Portishead"
        assert guess.guess_release_id is None


class TestLidarrScan:
    def proposer(
        self, db: Database, feed: InboxFeed, items: list[ManualImportItem] | None = None
    ) -> tuple[Proposer, FakeLidarr]:
        lidarr = FakeLidarr(recorded() if items is None else items)
        return Proposer(lidarr, MappingRepository(db), ProposalRepository(db), feed), lidarr

    async def scan(self, proposer: Proposer) -> ProposeReport:
        report = ProposeReport()
        await proposer.run(report)
        return report

    async def test_unproposable_folders_join_the_inbox_and_proposals_wait(
        self, db: Database, feed: InboxFeed, inbox: InboxRepository, local: Path
    ) -> None:
        proposer, _ = self.proposer(db, feed)

        await self.scan(proposer)

        (item,) = inbox.find()
        assert item.folder == str(local / "Portishead")
        assert item.lidarr_folder == ARTIST_FOLDER
        assert item.sources == [InboxSource.LIDARR_UNMATCHED]
        assert item.artist_name == "Portishead"
        # The album folder became a pending proposal, so it waits there instead.
        assert ProposalRepository(db).find()[0].folder == ALBUM_FOLDER

    async def test_a_folder_lidarr_has_a_guess_for_carries_it(
        self, db: Database, feed: InboxFeed, inbox: InboxRepository, local: Path
    ) -> None:
        items = recorded()
        for i in items:
            i.rejections.append(Rejection(reason="Has missing tracks"))
        proposer, _ = self.proposer(db, feed, items)

        await self.scan(proposer)

        item = inbox.by_folder(str(local / "Portishead" / "Dummy (Japanese Edition)"))
        assert item is not None
        assert (item.album_title, item.guess_release_id, item.guess_score) == ("Dummy", US, 79.6)
        assert item.file_count == 11

    async def test_a_settled_folder_stays_out_and_a_conflict_comes_in(
        self, db: Database, feed: InboxFeed, inbox: InboxRepository, local: Path
    ) -> None:
        album = str(local / "Portishead" / "Dummy (Japanese Edition)")
        mappings = MappingRepository(db)
        mapping = NewMapping(
            source_id="3064618", source="discogs", release_id=US, album_id=DUMMY,
            artist_id=PORTISHEAD,
        )  # fmt: skip
        mappings.add(mapping)
        proposer, _ = self.proposer(db, feed)

        await self.scan(proposer)
        assert inbox.by_folder(album) is None

        mappings.delete("3064618")
        mappings.add(
            mapping.model_copy(update={"release_id": "e9a123bd-711f-4e19-a06f-5aff5330daa8"})
        )
        await self.scan(proposer)
        assert inbox.by_folder(album) is not None

    async def test_items_leave_once_matched_and_return_if_unmatched_again(
        self, db: Database, feed: InboxFeed, inbox: InboxRepository, local: Path
    ) -> None:
        proposer, lidarr = self.proposer(db, feed)
        await self.scan(proposer)
        folder = str(local / "Portishead")

        everything = lidarr.items
        lidarr.items = []
        await self.scan(proposer)
        assert inbox.find() == []
        assert inbox.by_folder(folder).state is InboxState.MATCHED  # type: ignore[union-attr]

        lidarr.items = everything
        await self.scan(proposer)
        assert inbox.by_folder(folder).state is InboxState.NEW  # type: ignore[union-attr]

    async def test_a_rejected_proposal_joins_the_inbox_on_the_next_scan(
        self, db: Database, feed: InboxFeed, inbox: InboxRepository, local: Path
    ) -> None:
        proposer, _ = self.proposer(db, feed)
        await self.scan(proposer)
        proposals = ProposalRepository(db)
        proposals.decide(proposals.find()[0].id, ProposalStatus.REJECTED)

        await self.scan(proposer)

        item = inbox.by_folder(str(local / "Portishead" / "Dummy (Japanese Edition)"))
        assert item is not None
        assert InboxSource.PROPOSAL in item.sources
        assert item.guess_release_id == US


class TestFolderWatcher:
    @pytest.fixture
    def watched(self, tmp_path: Path) -> Path:
        root = tmp_path / "incoming"
        album = root / "Portishead" / "Dummy"
        album.mkdir(parents=True)
        shutil.copy(AUDIO, album / "01.flac")
        (root / "notes").mkdir()
        (root / "notes" / "readme.txt").write_text("not music")
        return root

    def test_adds_a_folder_once_it_has_been_stable(
        self, watched: Path, inbox: InboxRepository
    ) -> None:
        now = [0.0]
        watcher = FolderWatcher([watched], inbox, stable_seconds=300, clock=lambda: now[0])

        assert watcher.poll() == []
        now[0] = 100
        assert watcher.poll() == []
        now[0] = 301
        (item,) = watcher.poll()

        assert item.folder == str((watched / "Portishead" / "Dummy").resolve())
        assert item.sources == [InboxSource.FOLDER]
        now[0] = 1000
        assert watcher.poll() == []
        assert len(inbox.find()) == 1

    def test_a_folder_still_changing_waits(self, watched: Path, inbox: InboxRepository) -> None:
        now = [0.0]
        watcher = FolderWatcher([watched], inbox, stable_seconds=300, clock=lambda: now[0])
        album = watched / "Portishead" / "Dummy"

        watcher.poll()
        now[0] = 250
        shutil.copy(AUDIO, album / "02.flac")
        watcher.poll()
        now[0] = 400

        assert watcher.poll() == []
        now[0] = 551
        assert len(watcher.poll()) == 1

    def test_disc_folders_make_one_album(self, tmp_path: Path, inbox: InboxRepository) -> None:
        root = tmp_path / "incoming"
        album = root / "Portishead" / "Roseland NYC Live"
        for disc in ("CD1", "CD2"):
            (album / disc).mkdir(parents=True)
            shutil.copy(AUDIO, album / disc / "01.flac")
        now = [0.0]
        watcher = FolderWatcher([root], inbox, stable_seconds=10, clock=lambda: now[0])

        watcher.poll()
        now[0] = 11
        (item,) = watcher.poll()

        assert item.folder == str(album.resolve())
        assert item.file_count == 2


class TestMarkFromTagging:
    def test_follows_a_preview_and_an_apply(self, inbox: InboxRepository) -> None:
        item, _ = inbox.upsert(new("/m/a"))

        mark_from_tagging(inbox, "preview", "/m/a", succeeded=False)
        assert inbox.get(item.id).state is InboxState.IN_PROGRESS
        mark_from_tagging(inbox, "apply", "/m/a", succeeded=False)
        assert inbox.get(item.id).state is InboxState.IN_PROGRESS
        mark_from_tagging(inbox, "apply", "/m/a", succeeded=True)
        assert inbox.get(item.id).state is InboxState.TAGGED

    def test_ignores_folders_not_in_the_inbox(self, inbox: InboxRepository) -> None:
        mark_from_tagging(inbox, "apply", "/m/unknown", succeeded=True)

        assert inbox.find(None) == []


class TestApi:
    @pytest.fixture
    def settings(self, tmp_path: Path, library: Path) -> Settings:
        return Settings(
            data_dir=tmp_path / "data",
            tagging_roots=[library],
            webhook_secret="test-webhook-secret",  # noqa: S106
            path_mappings={"/data/media/music": str(library)},
        )

    @pytest.fixture
    def library(self, tmp_path: Path) -> Path:
        album = tmp_path / "music" / "Portishead" / "Dummy"
        album.mkdir(parents=True)
        shutil.copy(AUDIO, album / "01.flac")
        return tmp_path / "music"

    async def test_add_skip_reopen(self, client: httpx.AsyncClient, library: Path) -> None:
        folder = str(library / "Portishead" / "Dummy")

        added = await client.post("/api/inbox", json={"folder": folder})
        again = await client.post("/api/inbox", json={"folder": folder})
        assert (added.status_code, again.status_code) == (201, 200)
        item_id = added.json()["id"]
        assert added.json()["sources"] == ["manual"]

        assert (await client.post(f"/api/inbox/{item_id}/skip")).json()["state"] == "skipped"
        assert (await client.get("/api/inbox")).json() == []
        skipped = (await client.get("/api/inbox", params={"state": "skipped"})).json()
        assert [i["id"] for i in skipped] == [item_id]
        assert (await client.post(f"/api/inbox/{item_id}/reopen")).json()["state"] == "new"
        assert (await client.get(f"/api/inbox/{item_id}")).json()["folder"] == folder

    async def test_folders_outside_the_roots_are_refused(
        self, client: httpx.AsyncClient, tmp_path: Path
    ) -> None:
        response = await client.post("/api/inbox", json={"folder": str(tmp_path)})

        assert response.status_code == 422

    async def test_unknown_item_is_404(self, client: httpx.AsyncClient) -> None:
        assert (await client.get("/api/inbox/99")).status_code == 404
        assert (await client.post("/api/inbox/99/skip")).status_code == 404

    async def test_rejecting_a_proposal_adds_it_to_the_inbox(
        self, client: httpx.AsyncClient, app: FastAPI, library: Path
    ) -> None:
        proposals: ProposalRepository = app.state.proposals
        from downbeet.store import NewProposal

        proposal, _ = proposals.add(
            NewProposal(
                source_id="3064618", source="unknown", release_id=US, album_id=DUMMY,
                artist_id=PORTISHEAD, artist_name="Portishead", album_title="Dummy",
                folder="/data/media/music/Portishead/Dummy", file_count=1, score=79.6,
                reasons="album, album id",
            )
        )  # fmt: skip

        await client.post(f"/api/proposals/{proposal.id}/reject")

        (item,) = (await client.get("/api/inbox")).json()
        assert item["folder"] == str(library / "Portishead" / "Dummy")
        assert item["sources"] == ["proposal"]
        assert item["proposal_id"] == proposal.id

    async def test_webhook_needs_the_secret(self, client: httpx.AsyncClient) -> None:
        url = "/api/inbox/lidarr-webhook"
        payload = {"eventType": "Test"}

        assert (await client.post(url, json=payload)).status_code == 401
        assert (await client.post(url, json=payload, params={"secret": "wrong"})).status_code == 401
        ok = await client.post(url, json=payload, params={"secret": "test-webhook-secret"})
        assert ok.status_code == 202
        basic = base64.b64encode(b"lidarr:test-webhook-secret").decode()
        assert (
            await client.post(url, json=payload, headers={"Authorization": f"Basic {basic}"})
        ).status_code == 202

    async def test_webhook_import_events_add_the_folder(
        self, client: httpx.AsyncClient, library: Path
    ) -> None:
        payload = {
            "eventType": "ImportFailure",
            "artist": {"id": 1, "name": "Portishead"},
            "album": {"id": 2, "title": "Dummy", "mbId": DUMMY},
            "trackFiles": [{"path": "/data/media/music/Portishead/Dummy/01.flac"}],
        }

        response = await client.post(
            "/api/inbox/lidarr-webhook", json=payload, params={"secret": "test-webhook-secret"}
        )
        ignored = await client.post(
            "/api/inbox/lidarr-webhook",
            json={"eventType": "Grab"},
            params={"secret": "test-webhook-secret"},
        )

        assert response.json()["event"] == "importfailure"
        assert ignored.json()["ignored"] is True
        (item,) = (await client.get("/api/inbox")).json()
        assert item["folder"] == str(library / "Portishead" / "Dummy")
        assert (item["sources"], item["album_title"], item["guess_album_id"]) == (
            ["webhook"],
            "Dummy",
            DUMMY,
        )

    async def test_webhook_files_in_disc_folders_are_one_album(
        self, client: httpx.AsyncClient, library: Path
    ) -> None:
        payload = {
            "eventType": "ImportFailure",
            "trackFiles": [
                {"path": "/data/media/music/Portishead/Dummy/CD1/01.flac"},
                {"path": "/data/media/music/Portishead/Dummy/CD2/01.flac"},
            ],
        }

        await client.post(
            "/api/inbox/lidarr-webhook", json=payload, params={"secret": "test-webhook-secret"}
        )

        (item,) = (await client.get("/api/inbox")).json()
        assert item["folder"] == str(library / "Portishead" / "Dummy")

    async def test_webhook_is_off_without_a_secret(self, tmp_path: Path) -> None:
        app = create_app(Settings(data_dir=tmp_path / "off"))
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c,
        ):
            response = await c.post("/api/inbox/lidarr-webhook", json={"eventType": "Test"})

        assert response.status_code == 404


class TestWatchLoop:
    @pytest.fixture
    def app_with_watch(self, tmp_path: Path) -> Iterator[TestClient]:
        incoming = tmp_path / "incoming" / "Album"
        incoming.mkdir(parents=True)
        shutil.copy(AUDIO, incoming / "01.flac")
        settings = Settings(
            data_dir=tmp_path / "data",
            watch_folders=[tmp_path / "incoming"],
            watch_stable_seconds=0,
            watch_poll_seconds=0.05,
        )
        app = create_app(settings)
        with TestClient(app) as client:
            yield sign_in(app, client)

    def test_new_folders_show_up_in_the_inbox(self, app_with_watch: TestClient) -> None:
        for _ in range(100):
            items = app_with_watch.get("/api/inbox").json()
            if items:
                break
            asyncio.run(asyncio.sleep(0.02))

        assert [i["sources"] for i in items] == [["folder"]]
        assert items[0]["folder"].endswith("incoming/Album")
