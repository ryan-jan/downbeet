import asyncio
import json
import shutil
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI

from downbeet.handoff import LidarrHandoff
from downbeet.lidarr import (
    Album,
    AlbumRelease,
    Artist,
    Command,
    LidarrUnavailable,
    ManualImportItem,
    PathMapper,
)
from downbeet.release_builder import SourceAlbum, SourceTrack, build_release
from downbeet.tagging import worker
from downbeet.tagging.models import (
    ApplyResult,
    MatchHow,
    MatchResult,
    MusicBrainzRelease,
    PluginStatus,
    PreviewResult,
)
from downbeet.tagging.service import MAX_JOBS, JobState, TaggingService
from downbeet.tagging.supervisor import WorkerState, WorkerTimeout

AUDIO = Path(__file__).parent / "fixtures" / "audio" / "silence.flac"

PORTISHEAD = "8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11"
DUMMY = "48140466-cff6-3222-bd55-63c27e43190d"
JAPAN = "e9a123bd-711f-4e19-a06f-5aff5330daa8"
AUSTRALIA = "00163fb1-5ab7-4fec-b0dd-a915e2722340"
UK_VINYL = "f3f1fbda-df20-4ee3-af8b-b64ebf9605cf"


class FakeWorker:
    """Answers tagging calls in-process, as the supervised worker would."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.fail: Exception | None = None
        self.gate: asyncio.Event | None = None
        self.state = WorkerState.READY
        self.error: str | None = None
        self.restarts = 0

    async def call(
        self,
        function: Callable[..., Any],
        *args: Any,
        time_limit: float,
        on_progress: Callable[[str], None] | None = None,
        **kwargs: Any,
    ) -> Any:
        self.calls.append((function.__name__, args))
        progress = on_progress or (lambda _: None)
        progress("step one")
        if self.gate is not None:
            await self.gate.wait()
        if self.fail is not None:
            raise self.fail
        if function is worker.preview:
            return PreviewResult(folder=args[0], files=[], recommendation="strong", candidates=[])
        if function is worker.match_musicbrainz:
            return MatchResult(
                source=args[0],
                album_id=args[1],
                matches=[
                    MusicBrainzRelease(
                        id=release, title="Dummy", release_group_id=DUMMY, how=MatchHow.BARCODE
                    )
                    for release in (JAPAN, UK_VINYL)
                ],
            )
        if function is worker.apply:
            folder, source, album_id, musicbrainz_release_id, recordings = args
            native = source == "MusicBrainz"
            confirmed = musicbrainz_release_id or (album_id if native else None)
            extra = None
            if recordings is not None:
                tracks = [SourceTrack(title="Mysterons", number="A1", position=1)]
                extra = build_release(
                    SourceAlbum(source=source, album_id=album_id, title="Dummy", tracks=tracks),
                    recordings,
                )
            return ApplyResult(
                extra_release=extra,
                folder=folder,
                source=source,
                album_id=album_id,
                album="Dummy",
                albumartist="Portishead",
                mb_albumid=confirmed or album_id,
                source_album_id=album_id,
                musicbrainz_release_id=confirmed,
                musicbrainz_artist_id=PORTISHEAD if confirmed else None,
            )
        if function is worker.plugin_status:
            return PluginStatus(configured=["discogs", "fetchart"], loaded=["discogs"])
        raise AssertionError(function)

    async def stop(self) -> None:
        pass


@pytest.fixture
def library(tmp_path: Path) -> Path:
    root = tmp_path / "music"
    album = root / "Portishead" / "Dummy"
    album.mkdir(parents=True)
    shutil.copy(AUDIO, album / "01.flac")
    (root / "Empty").mkdir()
    return root


@pytest.fixture
def fake() -> FakeWorker:
    return FakeWorker()


@pytest.fixture
def tagging(
    app: FastAPI, client: httpx.AsyncClient, fake: FakeWorker, library: Path
) -> TaggingService:
    # Depends on client so the lifespan has run, then swaps in a service with the fake worker.
    service = TaggingService(fake, [library], preview_time_limit=5, apply_time_limit=5)
    app.state.tagging = service
    app.state.tagging_worker = fake
    return service


async def finished(client: httpx.AsyncClient, job_id: str) -> dict[str, Any]:
    for _ in range(200):
        job: dict[str, Any] = (await client.get(f"/api/tagging/jobs/{job_id}")).json()
        if job["state"] in ("completed", "failed"):
            return job
        await asyncio.sleep(0.01)
    raise AssertionError("job never finished")


class TestFolders:
    @pytest.mark.parametrize(
        ("folder", "reason"),
        [
            ("{tmp}/elsewhere", "doesn't exist"),
            ("{tmp}", "isn't inside a tagging root"),
            ("{root}/Empty", "no audio files"),
            ("{root}/Portishead/Dummy/01.flac", "isn't a folder"),
        ],
    )
    async def test_refuses_folders_it_may_not_tag(
        self,
        client: httpx.AsyncClient,
        tagging: TaggingService,
        library: Path,
        folder: str,
        reason: str,
    ) -> None:
        path = folder.format(tmp=library.parent, root=library)

        response = await client.post("/api/tagging/preview", json={"folder": path})

        assert response.status_code == 422
        assert reason in response.json()["detail"]

    async def test_a_symlink_out_of_the_roots_is_refused(
        self, client: httpx.AsyncClient, tagging: TaggingService, library: Path, tmp_path: Path
    ) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        shutil.copy(AUDIO, outside / "01.flac")
        (library / "sneaky").symlink_to(outside)

        response = await client.post(
            "/api/tagging/preview", json={"folder": str(library / "sneaky")}
        )

        assert response.status_code == 422
        assert "tagging root" in response.json()["detail"]

    async def test_no_roots_means_nothing_can_be_tagged(
        self, fake: FakeWorker, library: Path
    ) -> None:
        service = TaggingService(fake, [], preview_time_limit=5, apply_time_limit=5)

        with pytest.raises(Exception, match="no tagging roots"):
            service.check_folder(str(library / "Portishead" / "Dummy"))


class TestJobs:
    async def test_preview_runs_and_reports(
        self, client: httpx.AsyncClient, tagging: TaggingService, fake: FakeWorker, library: Path
    ) -> None:
        folder = str((library / "Portishead" / "Dummy").resolve())

        started = await client.post(
            "/api/tagging/preview",
            json={"folder": folder, "artist": "Portishead", "album": "Dummy", "source_ids": ["1"]},
        )

        assert started.status_code == 202
        job = await finished(client, started.json()["id"])
        assert job["state"] == "completed"
        assert job["kind"] == "preview"
        assert job["progress"] == ["step one"]
        assert job["result"]["recommendation"] == "strong"
        assert fake.calls == [("preview", (folder, "Portishead", "Dummy", ["1"]))]

    async def test_apply_runs_and_reports(
        self, client: httpx.AsyncClient, tagging: TaggingService, fake: FakeWorker, library: Path
    ) -> None:
        folder = str(library / "Portishead" / "Dummy")

        started = await client.post(
            "/api/tagging/apply",
            json={
                "folder": folder,
                "source": "Discogs",
                "album_id": "3064618",
                "musicbrainz_release_id": JAPAN.upper(),
            },
        )

        job = await finished(client, started.json()["id"])
        assert job["result"]["mb_albumid"] == JAPAN
        assert fake.calls == [("apply", (folder, "Discogs", "3064618", JAPAN, None))]
        # Without Lidarr there's nothing to hand over to.
        assert job["notes"] == []

    async def test_match_runs_and_reports(
        self, client: httpx.AsyncClient, tagging: TaggingService, fake: FakeWorker, library: Path
    ) -> None:
        folder = str(library / "Portishead" / "Dummy")

        started = await client.post(
            "/api/tagging/match",
            json={"folder": folder, "source": "Discogs", "album_id": "3064618"},
        )

        job = await finished(client, started.json()["id"])
        assert job["kind"] == "match"
        assert [m["id"] for m in job["result"]["matches"]] == [JAPAN, UK_VINYL]
        assert job["result"]["lidarr_album"] is None
        assert fake.calls == [("match_musicbrainz", ("Discogs", "3064618"))]
        listed = await client.get("/api/tagging/jobs", params={"folder": folder, "kind": "match"})
        assert [j["id"] for j in listed.json()] == [job["id"]]

    @pytest.mark.parametrize(
        ("body", "reason"),
        [
            ({"source": "Discogs"}, "confirm the matching MusicBrainz release"),
            (
                {
                    "source": "Discogs",
                    "musicbrainz_release_id": JAPAN,
                    "no_musicbrainz_release": True,
                },
                "confirm the matching MusicBrainz release",
            ),
            (
                {"source": "Discogs", "musicbrainz_release_id": "3064618"},
                "must be a MusicBrainz ID",
            ),
            (
                {"source": "MusicBrainz", "musicbrainz_release_id": JAPAN},
                "needs no MusicBrainz confirmation",
            ),
            (
                {"source": "Discogs", "no_musicbrainz_release": True, "lidarr_album_id": 7},
                "go together",
            ),
            (
                {
                    "source": "Discogs",
                    "musicbrainz_release_id": JAPAN,
                    "lidarr_album_id": 7,
                    "lidarr_release_id": AUSTRALIA,
                },
                "only for releases with no MusicBrainz equivalent",
            ),
        ],
    )
    async def test_another_sources_release_needs_musicbrainz_confirmed(
        self,
        client: httpx.AsyncClient,
        tagging: TaggingService,
        fake: FakeWorker,
        library: Path,
        body: dict[str, Any],
        reason: str,
    ) -> None:
        folder = str(library / "Portishead" / "Dummy")

        response = await client.post(
            "/api/tagging/apply", json={"folder": folder, "album_id": "3064618", **body}
        )

        assert response.status_code == 422
        assert reason in response.text
        assert fake.calls == []

    async def test_choosing_a_lidarr_release_needs_lidarr(
        self, client: httpx.AsyncClient, tagging: TaggingService, library: Path
    ) -> None:
        response = await client.post(
            "/api/tagging/apply",
            json={
                "folder": str(library / "Portishead" / "Dummy"),
                "source": "Discogs",
                "album_id": "3064618",
                "no_musicbrainz_release": True,
                "lidarr_album_id": 7,
                "lidarr_release_id": AUSTRALIA,
            },
        )

        assert response.status_code == 422
        assert "needs Lidarr" in response.text

    @pytest.mark.parametrize(
        ("error", "message"),
        [
            (WorkerTimeout("the tagging worker took longer than 5s"), "longer than 5s"),
            (RuntimeError("boom"), "unexpected error: RuntimeError: boom"),
        ],
    )
    async def test_failures_end_the_job_with_a_reason(
        self,
        client: httpx.AsyncClient,
        tagging: TaggingService,
        fake: FakeWorker,
        library: Path,
        error: Exception,
        message: str,
    ) -> None:
        fake.fail = error

        started = await client.post(
            "/api/tagging/preview", json={"folder": str(library / "Portishead" / "Dummy")}
        )

        job = await finished(client, started.json()["id"])
        assert job["state"] == "failed"
        assert message in job["error"]

    async def test_events_stream_the_whole_job(
        self, client: httpx.AsyncClient, tagging: TaggingService, fake: FakeWorker, library: Path
    ) -> None:
        fake.gate = asyncio.Event()
        started = await client.post(
            "/api/tagging/preview", json={"folder": str(library / "Portishead" / "Dummy")}
        )
        job_id = started.json()["id"]

        async def release() -> None:
            await asyncio.sleep(0.05)
            assert fake.gate is not None
            fake.gate.set()

        releaser = asyncio.create_task(release())
        events = []
        async with client.stream("GET", f"/api/tagging/jobs/{job_id}/events") as response:
            assert response.headers["content-type"].startswith("text/event-stream")
            event = None
            async for line in response.aiter_lines():
                if line.startswith("event: "):
                    event = line.removeprefix("event: ")
                elif line.startswith("data: "):
                    events.append((event, json.loads(line.removeprefix("data: "))))
        await releaser

        assert [e for e, _ in events] == ["queued", "progress", "completed"]
        assert events[1][1] == {"message": "step one"}
        assert events[2][1]["result"]["recommendation"] == "strong"

    async def test_recent_jobs_for_a_folder_newest_first(
        self, client: httpx.AsyncClient, tagging: TaggingService, library: Path
    ) -> None:
        folder = str(library / "Portishead" / "Dummy")
        first = (await client.post("/api/tagging/preview", json={"folder": folder})).json()
        await finished(client, first["id"])
        second = (await client.post("/api/tagging/preview", json={"folder": folder})).json()
        await finished(client, second["id"])

        jobs = (
            await client.get("/api/tagging/jobs", params={"folder": folder, "kind": "preview"})
        ).json()
        other = (await client.get("/api/tagging/jobs", params={"folder": str(library)})).json()

        assert [j["id"] for j in jobs] == [second["id"], first["id"]]
        assert other == []

    async def test_unknown_job_is_404(
        self, client: httpx.AsyncClient, tagging: TaggingService
    ) -> None:
        assert (await client.get("/api/tagging/jobs/nope")).status_code == 404
        assert (await client.get("/api/tagging/jobs/nope/events")).status_code == 404

    async def test_old_jobs_are_forgotten(self, tagging: TaggingService, library: Path) -> None:
        folder = str(library / "Portishead" / "Dummy")
        first = await tagging.preview(folder)
        for _ in range(MAX_JOBS):
            await tagging.preview(folder)
        await asyncio.sleep(0.05)

        assert tagging.get(first.id) is None

    async def test_stopping_fails_unfinished_jobs(
        self, tagging: TaggingService, fake: FakeWorker, library: Path
    ) -> None:
        fake.gate = asyncio.Event()
        job = await tagging.preview(str(library / "Portishead" / "Dummy"))
        await asyncio.sleep(0.01)

        await tagging.stop()

        assert job.state is JobState.FAILED
        assert job.error == "stopped before it finished"


class TestStatus:
    async def test_tagging_off_is_503_and_reported(self, client: httpx.AsyncClient) -> None:
        response = await client.post("/api/tagging/preview", json={"folder": "/music/x"})

        assert response.status_code == 503
        assert "DOWNBEET_BEETS_CONFIG_DIR" in response.json()["detail"]
        assert (await client.get("/api/tagging/status")).json()["configured"] is False

    async def test_missing_plugins_are_a_health_warning(
        self, client: httpx.AsyncClient, tagging: TaggingService
    ) -> None:
        await tagging.refresh_plugin_status()

        status = (await client.get("/api/tagging/status")).json()
        health = (await client.get("/healthz")).json()

        assert status["worker"] == "ready"
        assert status["missing_plugins"] == ["fetchart"]
        assert health["status"] == "warning"
        assert any("fetchart" in w for w in health["warnings"])

    async def test_a_worker_that_cannot_start_is_a_health_warning(
        self, client: httpx.AsyncClient, tagging: TaggingService, fake: FakeWorker
    ) -> None:
        fake.state = WorkerState.FAILED
        fake.error = "TaggingError: The discogs plugin needs discogs.user_token"

        health = (await client.get("/healthz")).json()

        assert any("user_token" in w for w in health["warnings"])


class FakeLidarr:
    """The parts of Lidarr the handoff uses, with Dummy on two releases, the Japanese selected."""

    def __init__(self) -> None:
        self.artist_model = Artist(id=3, foreign_artist_id=PORTISHEAD, artist_name="Portishead")
        self.album_model = Album(
            id=7,
            title="Dummy",
            foreign_album_id=DUMMY,
            artist_id=3,
            releases=[
                AlbumRelease(
                    id=70, foreign_release_id=JAPAN, title="Dummy", monitored=True, track_count=11
                ),
                AlbumRelease(
                    id=71, foreign_release_id=AUSTRALIA, title="Dummy", country=["Australia"]
                ),
            ],
        )
        self.refreshed: list[int] = []
        self.rescanned: list[str] = []
        self.down = False
        self.on_refresh: Callable[[], None] = lambda: None
        # A release Lidarr matches the files to, and selects, when it rescans.
        self.selects_on_rescan: str | None = None
        self.unmatched: list[ManualImportItem] = []

    def _check(self) -> None:
        if self.down:
            raise LidarrUnavailable("can't reach Lidarr for GET /album: ConnectError")

    async def album(self, album_id: int) -> Album | None:
        self._check()
        return self.album_model if album_id == self.album_model.id else None

    async def album_by_mbid(self, release_group_id: str) -> Album | None:
        self._check()
        return self.album_model if release_group_id == DUMMY else None

    async def artist(self, artist_id: int) -> Artist | None:
        return self.artist_model if artist_id == self.artist_model.id else None

    async def artist_by_mbid(self, mbid: str) -> Artist | None:
        return self.artist_model if mbid == PORTISHEAD else None

    async def refresh_artist(self, artist_id: int) -> Command:
        self.on_refresh()
        self.refreshed.append(artist_id)
        return Command(id=len(self.refreshed), name="RefreshArtist", status="queued")

    async def wait_for_command(self, command_id: int, *, poll: float = 1.0) -> Command:
        return Command(id=command_id, name="RefreshArtist", status="completed")

    async def rescan_folders(
        self, folders: Iterable[str], *, unmatched_too: bool = False
    ) -> Command:
        assert unmatched_too, "a retagged folder needs its unmatched files looked at again"
        self.rescanned += folders
        if self.selects_on_rescan is not None:
            for release in self.album_model.releases:
                release.monitored = False
            self.album_model.releases.append(
                AlbumRelease(id=72, foreign_release_id=self.selects_on_rescan, monitored=True)
            )
        return Command(id=99, name="RescanFolders", status="queued")

    async def commands(self) -> list[Command]:
        return []

    async def manual_import(self, folder: str) -> list[ManualImportItem]:
        return self.unmatched


@pytest.fixture
def lidarr() -> FakeLidarr:
    return FakeLidarr()


@pytest.fixture
def with_lidarr(
    app: FastAPI, tagging: TaggingService, lidarr: FakeLidarr, library: Path
) -> TaggingService:
    # Lidarr mounts the library at /music.
    paths = PathMapper({"/music": str(library)})
    tagging.handoff = LidarrHandoff(
        lidarr,
        app.state.mappings,
        paths,
        extra_releases=app.state.extra_releases,
        upstream=app.state.upstream,
        poll=0,
    )
    return tagging


UPSTREAM = "https://api.lidarr.audio/api/v0.4"
MYSTERONS = "b5d7d380-f43a-4c1f-a5de-694150b093ac"


@pytest.fixture
def upstream() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=UPSTREAM, assert_all_called=False) as router:
        router.get(f"/album/{DUMMY}").respond(
            200,
            json={
                "id": DUMMY,
                "artistid": PORTISHEAD,
                "Releases": [
                    {
                        "Tracks": [
                            {
                                "TrackName": "Mysterons",
                                "RecordingId": MYSTERONS,
                                "DurationMs": 306_000,
                            }
                        ]
                    }
                ],
            },
        )
        yield router


def own_release(**changes: Any) -> dict[str, Any]:
    return {
        "source": "Discogs",
        "album_id": "3064618",
        "no_musicbrainz_release": True,
        "lidarr_album_id": 7,
        "extra_release": True,
    } | changes


@pytest.mark.usefixtures("with_lidarr", "upstream")
class TestAddingItsOwnRelease:
    async def test_stores_it_before_lidarr_refreshes_and_reports_the_match(
        self, client: httpx.AsyncClient, library: Path, lidarr: FakeLidarr, app: FastAPI
    ) -> None:
        stored_at_refresh: list[bool] = []
        lidarr.on_refresh = lambda: stored_at_refresh.append(
            app.state.extra_releases.get("3064618") is not None
        )
        lidarr.selects_on_rescan = "3064618"

        started = await client.post(
            "/api/tagging/apply",
            json=own_release(folder=str(library / "Portishead" / "Dummy")),
        )

        job = await finished(client, started.json()["id"])
        assert job["state"] == "completed"
        assert stored_at_refresh == [True]
        assert job["notes"] == [
            "Added Discogs 3064618 to Dummy in Lidarr as a release of its own.",
            "Asked Lidarr to refresh Portishead and rescan /music/Portishead/Dummy, so it matches "
            "the files.",
            "Lidarr matched the files to Discogs 3064618 and selected it.",
        ]
        saved = (await client.get("/api/extra-releases/3064618")).json()
        assert (saved["album_id"], saved["artist_id"], saved["origin"], saved["added_by"]) == (
            DUMMY,
            PORTISHEAD,
            "ui",
            "test-user",
        )
        (track,) = saved["release"]["Tracks"]
        assert (track["RecordingId"], track["DurationMs"]) == (MYSTERONS, 306_000)
        assert (await client.get("/api/mappings")).json() == []

    async def test_says_why_lidarr_didnt_match_the_files(
        self, client: httpx.AsyncClient, library: Path, lidarr: FakeLidarr
    ) -> None:
        lidarr.unmatched = [
            ManualImportItem.model_validate(
                {
                    "path": "/music/Portishead/Dummy/01.flac",
                    "rejections": [{"reason": "Has missing tracks"}],
                }
            )
        ]

        started = await client.post(
            "/api/tagging/apply",
            json=own_release(folder=str(library / "Portishead" / "Dummy")),
        )

        job = await finished(client, started.json()["id"])
        assert job["notes"][-1] == (
            "Lidarr hasn't matched 1 file to Discogs 3064618 yet. It says: Has missing tracks. "
            "Check its manual import for the album's folder."
        )

    async def test_selecting_it_isnt_enough_while_files_are_unmatched(
        self, client: httpx.AsyncClient, library: Path, lidarr: FakeLidarr
    ) -> None:
        # Lidarr can select the release for files from somewhere else and leave these unmatched.
        lidarr.selects_on_rescan = "3064618"
        lidarr.unmatched = [
            ManualImportItem.model_validate({"path": f"/music/Portishead/Dummy/0{n}.flac"})
            for n in (1, 2)
        ]

        started = await client.post(
            "/api/tagging/apply",
            json=own_release(folder=str(library / "Portishead" / "Dummy")),
        )

        job = await finished(client, started.json()["id"])
        assert job["notes"][-1].startswith("Lidarr hasn't matched 2 files to Discogs 3064618 yet.")

    async def test_says_when_lidarr_selected_another_release(
        self, client: httpx.AsyncClient, library: Path
    ) -> None:
        started = await client.post(
            "/api/tagging/apply",
            json=own_release(folder=str(library / "Portishead" / "Dummy")),
        )

        job = await finished(client, started.json()["id"])
        assert job["notes"][-1] == (
            "Lidarr matched the files, but selected another release of Dummy. Check the album in "
            "Lidarr."
        )

    async def test_tagging_it_again_rebuilds_it(
        self, client: httpx.AsyncClient, library: Path
    ) -> None:
        folder = str(library / "Portishead" / "Dummy")
        first = await client.post("/api/tagging/apply", json=own_release(folder=folder))
        await finished(client, first.json()["id"])

        again = await client.post("/api/tagging/apply", json=own_release(folder=folder))

        job = await finished(client, again.json()["id"])
        assert job["notes"][0] == "Discogs 3064618 was already a release of Dummy in Lidarr."

    async def test_a_mapped_source_id_is_refused_before_tagging(
        self, client: httpx.AsyncClient, library: Path, fake: FakeWorker
    ) -> None:
        await client.post(
            "/api/mappings",
            json={
                "source_id": "3064618",
                "source": "discogs",
                "release_id": JAPAN,
                "album_id": DUMMY,
                "artist_id": PORTISHEAD,
            },
        )

        response = await client.post(
            "/api/tagging/apply",
            json=own_release(folder=str(library / "Portishead" / "Dummy")),
        )

        assert response.status_code == 409
        assert "already mapped" in response.json()["detail"]
        assert fake.calls == []

    async def test_an_album_lidarr_doesnt_have_is_refused(
        self, client: httpx.AsyncClient, library: Path, fake: FakeWorker
    ) -> None:
        response = await client.post(
            "/api/tagging/apply",
            json=own_release(folder=str(library / "Portishead" / "Dummy"), lidarr_album_id=8),
        )

        assert response.status_code == 409
        assert response.json()["detail"] == "Lidarr has no album 8."
        assert fake.calls == []

    async def test_the_metadata_server_being_down_is_refused(
        self, client: httpx.AsyncClient, library: Path, upstream: respx.MockRouter
    ) -> None:
        upstream.get(f"/album/{DUMMY}").mock(side_effect=httpx.ConnectError("refused"))

        response = await client.post(
            "/api/tagging/apply",
            json=own_release(folder=str(library / "Portishead" / "Dummy")),
        )

        assert response.status_code == 409
        assert "Couldn't read Dummy's releases" in response.json()["detail"]

    @pytest.mark.parametrize(
        "changes",
        [
            pytest.param({"lidarr_album_id": None}, id="no album"),
            pytest.param({"lidarr_release_id": JAPAN}, id="with a Lidarr release"),
            pytest.param(
                {"no_musicbrainz_release": False, "musicbrainz_release_id": JAPAN},
                id="with a MusicBrainz release",
            ),
        ],
    )
    async def test_contradictory_choices_are_refused(
        self, client: httpx.AsyncClient, library: Path, changes: dict[str, Any]
    ) -> None:
        response = await client.post(
            "/api/tagging/apply",
            json=own_release(folder=str(library / "Portishead" / "Dummy")) | changes,
        )

        assert response.status_code == 422


@pytest.mark.usefixtures("with_lidarr")
class TestLidarrHandoff:
    async def test_matches_show_lidarrs_releases(
        self, client: httpx.AsyncClient, library: Path
    ) -> None:
        started = await client.post(
            "/api/tagging/match",
            json={
                "folder": str(library / "Portishead" / "Dummy"),
                "source": "Discogs",
                "album_id": "3064618",
            },
        )

        result = (await finished(client, started.json()["id"]))["result"]
        japan, vinyl = result["matches"]
        assert (japan["in_lidarr"], japan["selected_in_lidarr"]) == (True, True)
        assert (vinyl["in_lidarr"], vinyl["selected_in_lidarr"]) == (False, False)
        album = result["lidarr_album"]
        assert (album["lidarr_album_id"], album["title"], album["artist"]) == (
            7,
            "Dummy",
            "Portishead",
        )
        assert [(r["id"], r["country"], r["how"]) for r in album["releases"]] == [
            (JAPAN, None, "lidarr"),
            (AUSTRALIA, "Australia", "lidarr"),
        ]

    async def test_lidarr_being_down_leaves_the_matches_alone(
        self, client: httpx.AsyncClient, library: Path, lidarr: FakeLidarr
    ) -> None:
        lidarr.down = True

        started = await client.post(
            "/api/tagging/match",
            json={
                "folder": str(library / "Portishead" / "Dummy"),
                "source": "Discogs",
                "album_id": "3064618",
                "lidarr_album_id": 7,
            },
        )

        job = await finished(client, started.json()["id"])
        assert job["state"] == "completed"
        assert len(job["result"]["matches"]) == 2
        assert "can't reach Lidarr" in job["result"]["lidarr_error"]

    async def test_musicbrainz_ids_mean_a_refresh(
        self, client: httpx.AsyncClient, library: Path, lidarr: FakeLidarr
    ) -> None:
        started = await client.post(
            "/api/tagging/apply",
            json={
                "folder": str(library / "Portishead" / "Dummy"),
                "source": "Discogs",
                "album_id": "3064618",
                "musicbrainz_release_id": JAPAN,
            },
        )

        job = await finished(client, started.json()["id"])
        assert job["state"] == "completed"
        assert job["notes"] == [
            "Asked Lidarr to refresh Portishead and rescan /music/Portishead/Dummy, so it matches "
            "the files."
        ]
        assert job["progress"][-2:] == [
            "asking Lidarr to refresh the artist",
            "asking Lidarr to rescan the folder",
        ]
        assert (lidarr.refreshed, lidarr.rescanned) == ([3], ["/music/Portishead/Dummy"])
        assert (await client.get("/api/mappings")).json() == []

    async def test_no_equivalent_records_a_bridge_mapping(
        self, client: httpx.AsyncClient, library: Path, lidarr: FakeLidarr
    ) -> None:
        started = await client.post(
            "/api/tagging/apply",
            json={
                "folder": str(library / "Portishead" / "Dummy"),
                "source": "Discogs",
                "album_id": "3064618",
                "no_musicbrainz_release": True,
                "lidarr_album_id": 7,
                "lidarr_release_id": AUSTRALIA,
            },
        )

        job = await finished(client, started.json()["id"])
        assert job["notes"][0] == "Recorded Discogs 3064618 as a release of Dummy in Lidarr."
        assert "rescan /music/Portishead/Dummy" in job["notes"][1]
        mapping = (await client.get("/api/mappings/3064618")).json()
        assert {k: mapping[k] for k in ("source", "release_id", "album_id", "artist_id")} == {
            "source": "discogs",
            "release_id": AUSTRALIA,
            "album_id": DUMMY,
            "artist_id": PORTISHEAD,
        }
        assert mapping["origin"] == "ui"
        assert (lidarr.refreshed, lidarr.rescanned) == ([3], ["/music/Portishead/Dummy"])

    async def test_a_release_lidarr_doesnt_have_records_nothing(
        self, client: httpx.AsyncClient, library: Path, lidarr: FakeLidarr
    ) -> None:
        started = await client.post(
            "/api/tagging/apply",
            json={
                "folder": str(library / "Portishead" / "Dummy"),
                "source": "Discogs",
                "album_id": "3064618",
                "no_musicbrainz_release": True,
                "lidarr_album_id": 7,
                "lidarr_release_id": UK_VINYL,
            },
        )

        job = await finished(client, started.json()["id"])
        assert job["state"] == "completed"
        assert job["notes"] == [f"Dummy in Lidarr has no release {UK_VINYL}."]
        assert (await client.get("/api/mappings")).json() == []
        assert lidarr.rescanned == []

    async def test_no_equivalent_and_no_release_tells_the_user(
        self, client: httpx.AsyncClient, library: Path, lidarr: FakeLidarr
    ) -> None:
        started = await client.post(
            "/api/tagging/apply",
            json={
                "folder": str(library / "Portishead" / "Dummy"),
                "source": "Discogs",
                "album_id": "3064618",
                "no_musicbrainz_release": True,
            },
        )

        job = await finished(client, started.json()["id"])
        assert "Lidarr won't match them" in job["notes"][0]
        assert lidarr.refreshed == []

    async def test_a_folder_lidarr_cant_see_isnt_rescanned(
        self, client: httpx.AsyncClient, tmp_path: Path, tagging: TaggingService, lidarr: FakeLidarr
    ) -> None:
        elsewhere = tmp_path / "incoming" / "Dummy"
        elsewhere.mkdir(parents=True)
        shutil.copy(AUDIO, elsewhere / "01.flac")
        tagging.roots.append(elsewhere.parent.resolve())

        started = await client.post(
            "/api/tagging/apply",
            json={
                "folder": str(elsewhere),
                "source": "Discogs",
                "album_id": "3064618",
                "musicbrainz_release_id": JAPAN,
            },
        )

        job = await finished(client, started.json()["id"])
        assert "isn't in a folder Lidarr can see" in job["notes"][0]
        assert (lidarr.refreshed, lidarr.rescanned) == ([], [])
