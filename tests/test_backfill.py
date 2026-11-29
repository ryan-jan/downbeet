import asyncio
import hashlib
import shutil
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import mediafile
import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient
from signing_in import sign_in

from downbeet import cli
from downbeet.app import create_app
from downbeet.backfill import Backfill, BackfillReport, Outcome, backfill_runner
from downbeet.jobs import State
from downbeet.lidarr import (
    Album,
    AlbumRelease,
    Artist,
    LidarrUnavailable,
    PathMapper,
    Track,
    TrackFile,
)
from downbeet.lidarr.models import AlbumStatistics
from downbeet.settings import Settings
from downbeet.store import Database, MappingRepository, NewMapping, Origin

AUDIO = Path(__file__).parent / "fixtures" / "audio"
LIDARR_ROOT = "/data/media/music"

PORTISHEAD = "8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11"
MASSIVE = "10adbe5e-a2c0-4bf3-8249-2b4cbf6e6ca8"
DUMMY = "48140466-cff6-3222-bd55-63c27e43190d"
JAPAN = "e9a123bd-711f-4e19-a06f-5aff5330daa8"
AUSTRALIA = "00163fb1-5ab7-4fec-b0dd-a915e2722340"


@dataclass
class FakeLidarr:
    """Just enough of Lidarr for a backfill, built from the real API models."""

    root: Path
    artist_list: list[Artist] = field(default_factory=list)
    album_list: dict[int, list[Album]] = field(default_factory=dict)
    files: dict[int, list[TrackFile]] = field(default_factory=dict)
    release_tracks: dict[int, list[Track]] = field(default_factory=dict)
    fail_on_album: int | None = None
    _next_id: int = 1

    def _id(self) -> int:
        self._next_id += 1
        return self._next_id

    def add_album(
        self,
        artist_mbid: str,
        artist_name: str,
        title: str,
        *,
        tags: Iterable[str | None],
        album_mbid: str = DUMMY,
        releases: Iterable[str] = (JAPAN, AUSTRALIA),
        selected: str = JAPAN,
        formats: Iterable[str] | None = None,
        files_on_other_release: bool = False,
    ) -> Album:
        artist = next((a for a in self.artist_list if a.foreign_artist_id == artist_mbid), None)
        if artist is None:
            artist = Artist(id=self._id(), foreign_artist_id=artist_mbid, artist_name=artist_name)
            self.artist_list.append(artist)
        release_models = [
            AlbumRelease(id=self._id(), foreign_release_id=r, monitored=(r == selected))
            for r in releases
        ]
        tags = list(tags)
        album = Album(
            id=self._id(),
            title=title,
            foreign_album_id=album_mbid,
            artist_id=artist.id,
            releases=release_models,
            statistics=AlbumStatistics(track_file_count=len(tags), track_count=len(tags)),
        )
        self.album_list.setdefault(artist.id, []).append(album)

        exts = list(formats) if formats else ["flac"] * len(tags)
        folder = self.root / artist_name / title
        folder.mkdir(parents=True, exist_ok=True)
        album_files = []
        for n, (tag, ext) in enumerate(zip(tags, exts, strict=True), start=1):
            local = folder / f"{n:02d}.{ext}"
            shutil.copy(AUDIO / f"silence.{ext}", local)
            f = mediafile.MediaFile(local)
            f.album, f.title = title, f"Track {n}"
            if tag is not None:
                f.mb_albumid = tag
            f.save()
            lidarr_path = f"{LIDARR_ROOT}/{artist_name}/{title}/{local.name}"
            album_files.append(TrackFile(id=self._id(), path=lidarr_path, album_id=album.id))
        self.files[album.id] = album_files

        on = release_models[0] if not files_on_other_release else release_models[-1]
        chosen = next(r for r in release_models if r.monitored)
        target = on if files_on_other_release else chosen
        self.release_tracks[target.id] = [
            Track(id=self._id(), album_id=album.id, track_file_id=f.id, has_file=True)
            for f in album_files
        ]
        return album

    async def artists(self) -> list[Artist]:
        return self.artist_list

    async def albums(self, artist_id: int) -> list[Album]:
        return self.album_list.get(artist_id, [])

    async def track_files(self, album_id: int) -> list[TrackFile]:
        if album_id == self.fail_on_album:
            raise LidarrUnavailable("Lidarr went away")
        return self.files.get(album_id, [])

    async def tracks(
        self, *, album_id: int | None = None, album_release_id: int | None = None
    ) -> list[Track]:
        return self.release_tracks.get(album_release_id or 0, [])


class RecordingRefresh:
    def __init__(self) -> None:
        self.requested: list[set[str]] = []

    def request(self, artist_mbids: Iterable[str]) -> None:
        self.requested.append(set(artist_mbids))


@pytest.fixture
def library(tmp_path: Path) -> Path:
    return tmp_path / "music"


@pytest.fixture
def lidarr(library: Path) -> FakeLidarr:
    return FakeLidarr(library)


@pytest.fixture
def repo(tmp_path: Path) -> MappingRepository:
    db = Database(tmp_path / "downbeet.db")
    db.migrate()
    return MappingRepository(db)


@pytest.fixture
def refresh() -> RecordingRefresh:
    return RecordingRefresh()


@pytest.fixture
def backfill(
    lidarr: FakeLidarr, repo: MappingRepository, library: Path, refresh: RecordingRefresh
) -> Backfill:
    return Backfill(lidarr, repo, PathMapper({LIDARR_ROOT: str(library)}), refresh)


async def run(backfill: Backfill, *, dry_run: bool = False) -> BackfillReport:
    report = BackfillReport(dry_run=dry_run)
    await backfill.run(report)
    return report


def outcomes(report: BackfillReport) -> list[tuple[str, Outcome, str | None]]:
    return [(r.album, r.outcome, r.source_id) for r in report.results]


def fingerprint(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


class TestRecording:
    async def test_dry_run_lists_mappings_and_writes_nothing(
        self, backfill: Backfill, lidarr: FakeLidarr, repo: MappingRepository, library: Path
    ) -> None:
        lidarr.add_album(PORTISHEAD, "Portishead", "Dummy", tags=["3064618"] * 3)
        before = fingerprint(library)

        report = await run(backfill, dry_run=True)

        assert outcomes(report) == [("Dummy", Outcome.WOULD_ADD, "3064618")]
        assert repo.find() == []
        assert fingerprint(library) == before

    async def test_real_run_records_and_refreshes_the_artist(
        self,
        backfill: Backfill,
        lidarr: FakeLidarr,
        repo: MappingRepository,
        refresh: RecordingRefresh,
        library: Path,
    ) -> None:
        lidarr.add_album(PORTISHEAD, "Portishead", "Dummy", tags=["3064618"] * 3)
        lidarr.add_album(
            MASSIVE,
            "Massive Attack",
            "Blue Lines",
            album_mbid="aaaaaaaa-0000-4000-8000-000000000001",
            releases=["aaaaaaaa-0000-4000-8000-000000000002"],
            selected="aaaaaaaa-0000-4000-8000-000000000002",
            tags=["aaaaaaaa-0000-4000-8000-000000000002"] * 2,
        )
        before = fingerprint(library)

        report = await run(backfill)

        (mapping,) = repo.find()
        assert (mapping.source_id, mapping.release_id, mapping.album_id, mapping.artist_id) == (
            "3064618",
            JAPAN,
            DUMMY,
            PORTISHEAD,
        )
        assert (mapping.origin, mapping.source) == (Origin.BACKFILL, "unknown")
        assert report.state is State.COMPLETED
        assert report.counts[Outcome.ADDED] == 1
        assert report.counts[Outcome.MATCHES_RELEASE] == 1
        # Only the artist that gained a mapping is refreshed, once, after the run.
        assert refresh.requested == [{PORTISHEAD}]
        assert fingerprint(library) == before

    async def test_running_again_adds_nothing(
        self,
        backfill: Backfill,
        lidarr: FakeLidarr,
        repo: MappingRepository,
        refresh: RecordingRefresh,
    ) -> None:
        lidarr.add_album(PORTISHEAD, "Portishead", "Dummy", tags=["3064618"] * 2)
        await run(backfill)

        again = await run(backfill)

        assert outcomes(again) == [("Dummy", Outcome.ALREADY_RECORDED, "3064618")]
        assert len(repo.find()) == 1
        assert refresh.requested == [{PORTISHEAD}]

    async def test_mixed_formats_that_agree_are_recorded(
        self, backfill: Backfill, lidarr: FakeLidarr, repo: MappingRepository
    ) -> None:
        lidarr.add_album(
            PORTISHEAD, "Portishead", "Dummy", tags=["3064618"] * 3, formats=["flac", "mp3", "m4a"]
        )

        await run(backfill)

        assert [m.source_id for m in repo.find()] == ["3064618"]

    async def test_a_musicbrainz_id_outside_the_album_is_labelled(
        self, backfill: Backfill, lidarr: FakeLidarr, repo: MappingRepository
    ) -> None:
        elsewhere = "bbbbbbbb-0000-4000-8000-000000000001"
        lidarr.add_album(PORTISHEAD, "Portishead", "Dummy", tags=[elsewhere] * 2)

        await run(backfill)

        assert repo.get(elsewhere).source == "musicbrainz"  # type: ignore[union-attr]


class TestSkipping:
    @pytest.mark.parametrize(
        ("tags", "reason"),
        [
            (["3064618", "4921682"], "disagree"),
            ([None, None], "no release tag"),
            (["3064618", None], "some files have no release tag"),
            (["30_64", "30_64"], "must not contain"),
        ],
        ids=["disagree", "none", "some-missing", "unmatchable"],
    )
    async def test_skips_and_reports(
        self,
        backfill: Backfill,
        lidarr: FakeLidarr,
        repo: MappingRepository,
        tags: list[str | None],
        reason: str,
    ) -> None:
        lidarr.add_album(PORTISHEAD, "Portishead", "Dummy", tags=tags)

        report = await run(backfill)

        (result,) = report.results
        assert result.outcome is Outcome.SKIPPED
        assert reason in (result.reason or "")
        assert repo.find() == []

    async def test_another_release_of_the_album_is_left_to_lidarr(
        self, backfill: Backfill, lidarr: FakeLidarr, repo: MappingRepository
    ) -> None:
        lidarr.add_album(PORTISHEAD, "Portishead", "Dummy", tags=[AUSTRALIA] * 2)

        (result,) = (await run(backfill)).results

        assert result.outcome is Outcome.SKIPPED
        assert "another release" in (result.reason or "")
        assert repo.find() == []

    async def test_files_on_another_release_are_skipped(
        self, backfill: Backfill, lidarr: FakeLidarr
    ) -> None:
        lidarr.add_album(
            PORTISHEAD, "Portishead", "Dummy", tags=["3064618"] * 2, files_on_other_release=True
        )

        (result,) = (await run(backfill)).results

        assert result.outcome is Outcome.SKIPPED
        assert "selected release" in (result.reason or "")

    async def test_unreadable_files_point_at_path_mappings(
        self, lidarr: FakeLidarr, repo: MappingRepository, library: Path
    ) -> None:
        lidarr.add_album(PORTISHEAD, "Portishead", "Dummy", tags=["3064618"])
        unmapped = Backfill(lidarr, repo, PathMapper({}), None)

        (result,) = (await run(unmapped)).results

        assert result.outcome is Outcome.SKIPPED
        assert "DOWNBEET_PATH_MAPPINGS" in (result.reason or "")

    async def test_albums_without_files_are_not_visited(
        self, backfill: Backfill, lidarr: FakeLidarr
    ) -> None:
        album = lidarr.add_album(PORTISHEAD, "Portishead", "Dummy", tags=["3064618"])
        album.statistics = AlbumStatistics(track_file_count=0)

        report = await run(backfill)

        assert report.albums_total == 0
        assert report.results == []


class TestConflicts:
    async def test_existing_mappings_are_reported_and_left_alone(
        self, backfill: Backfill, lidarr: FakeLidarr, repo: MappingRepository
    ) -> None:
        repo.add(
            NewMapping(
                source_id="3064618",
                source="discogs",
                release_id=AUSTRALIA,
                album_id=DUMMY,
                artist_id=PORTISHEAD,
            )
        )
        lidarr.add_album(PORTISHEAD, "Portishead", "Dummy", tags=["3064618"] * 2)

        for dry_run in (True, False):
            (result,) = (await run(backfill, dry_run=dry_run)).results
            assert result.outcome is Outcome.CONFLICT
            assert AUSTRALIA in (result.reason or "")

        assert repo.get("3064618").release_id == AUSTRALIA  # type: ignore[union-attr]


class TestFailure:
    async def test_lidarr_failing_part_way_still_refreshes_what_was_gained(
        self, backfill: Backfill, lidarr: FakeLidarr, refresh: RecordingRefresh
    ) -> None:
        lidarr.add_album(PORTISHEAD, "Portishead", "Dummy", tags=["3064618"])
        broken = lidarr.add_album(
            MASSIVE,
            "Massive Attack",
            "Mezzanine",
            album_mbid="aaaaaaaa-0000-4000-8000-000000000003",
            tags=["1234"],
        )
        lidarr.fail_on_album = broken.id

        report = await run(backfill)

        assert report.state is State.FAILED
        assert "went away" in (report.error or "")
        assert refresh.requested == [{PORTISHEAD}]

    async def test_an_unexpected_error_ends_the_run_as_failed(
        self, backfill: Backfill, lidarr: FakeLidarr
    ) -> None:
        lidarr.add_album(PORTISHEAD, "Portishead", "Dummy", tags=["3064618"])

        async def broken(**_: object) -> list[Track]:
            raise ValueError("a bug")

        lidarr.tracks = broken  # type: ignore[method-assign]

        report = await run(backfill)

        assert report.state is State.FAILED
        assert "ValueError: a bug" in (report.error or "")
        assert report.finished_at is not None


class TestRunner:
    async def test_only_one_runs_at_a_time(self, backfill: Backfill, lidarr: FakeLidarr) -> None:
        lidarr.add_album(PORTISHEAD, "Portishead", "Dummy", tags=["3064618"])
        runner = backfill_runner(backfill)

        runner.start(dry_run=True)
        with pytest.raises(RuntimeError, match="already running"):
            runner.start(dry_run=True)
        report = await runner.wait()

        assert report.state is State.COMPLETED
        assert not runner.running

    async def test_stopping_marks_the_run_failed(
        self, backfill: Backfill, lidarr: FakeLidarr
    ) -> None:
        lidarr.add_album(PORTISHEAD, "Portishead", "Dummy", tags=["3064618"])
        gate = asyncio.Event()
        original = lidarr.track_files

        async def stalled(album_id: int) -> list[TrackFile]:
            await gate.wait()
            return await original(album_id)

        lidarr.track_files = stalled  # type: ignore[method-assign]
        runner = backfill_runner(backfill)

        runner.start(dry_run=True)
        await asyncio.sleep(0)
        await runner.stop()

        assert runner.report.state is State.FAILED
        assert runner.report.error == "stopped before it finished"


class TestEndpointsAndCli:
    @pytest.fixture
    def api(self, tmp_path: Path, lidarr: FakeLidarr, library: Path) -> Iterator[TestClient]:
        app = create_app(Settings(data_dir=tmp_path / "data"))
        with TestClient(app) as client:
            sign_in(app, client)
            app.state.backfill = backfill_runner(
                Backfill(lidarr, app.state.mappings, PathMapper({LIDARR_ROOT: str(library)}), None)
            )
            yield client

    def test_without_lidarr_is_503(self, tmp_path: Path) -> None:
        app = create_app(Settings(data_dir=tmp_path / "bare"))
        with TestClient(app) as client:
            sign_in(app, client)
            assert client.post("/api/backfill").status_code == 503
            assert client.get("/api/backfill").status_code == 503

    def test_start_then_report(self, api: TestClient, lidarr: FakeLidarr) -> None:
        lidarr.add_album(PORTISHEAD, "Portishead", "Dummy", tags=["3064618"])

        started = api.post("/api/backfill", params={"dry_run": "true"})
        assert started.status_code == 202

        report = started.json()
        for _ in range(100):
            report = api.get("/api/backfill").json()
            if report["state"] != "running":
                break
            time.sleep(0.01)
        assert report["state"] == "completed"
        assert report["counts"]["would_add"] == 1

    def test_cli_dry_run_then_real_run(self, api: TestClient, lidarr: FakeLidarr) -> None:
        lidarr.add_album(PORTISHEAD, "Portishead", "Dummy", tags=["3064618"])
        lidarr.add_album(
            MASSIVE,
            "Massive Attack",
            "Mezzanine",
            album_mbid="aaaaaaaa-0000-4000-8000-000000000003",
            tags=["1", "2"],
        )
        runner = CliRunner()

        dry = runner.invoke(cli.main, ["backfill", "--dry-run", "--poll", "0.01"], obj=api)
        assert dry.exit_code == 0, dry.output
        assert "would_add\tPortishead - Dummy\t3064618" in dry.stdout
        assert "skipped\tMassive Attack - Mezzanine" in dry.stdout
        assert "dry run completed: 2 albums" in dry.stdout
        assert api.get("/api/mappings").json() == []

        real = runner.invoke(cli.main, ["backfill", "--poll", "0.01"], obj=api)
        assert real.exit_code == 0, real.output
        assert "added\tPortishead - Dummy\t3064618" in real.stdout
        assert [m["source_id"] for m in api.get("/api/mappings").json()] == ["3064618"]

    def test_cli_reports_a_failed_run(self, api: TestClient, lidarr: FakeLidarr) -> None:
        broken = lidarr.add_album(PORTISHEAD, "Portishead", "Dummy", tags=["3064618"])
        lidarr.fail_on_album = broken.id

        result = CliRunner().invoke(cli.main, ["backfill", "--poll", "0.01"], obj=api)

        assert result.exit_code == 1
        assert "went away" in result.stderr
