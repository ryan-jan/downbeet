import json
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient
from pydantic import TypeAdapter
from signing_in import sign_in

from downbeet import cli
from downbeet.app import create_app
from downbeet.jobs import State
from downbeet.lidarr import ManualImportItem, TrackFile
from downbeet.lidarr.models import Rejection
from downbeet.proposals import (
    FolderOutcome,
    Proposer,
    ProposeReport,
    Skip,
    evaluate,
    proposer_runner,
)
from downbeet.settings import Settings
from downbeet.store import (
    Database,
    MappingRepository,
    NewMapping,
    Origin,
    ProposalRepository,
    ProposalStatus,
)

FIXTURE = Path(__file__).parent / "fixtures" / "lidarr" / "manualimport-artist-folder.json"
ARTIST_FOLDER = "/music/Portishead"
FOLDER = "/music/Portishead/Dummy (Japanese Edition)"
US = "8f468f36-8c7e-4fc1-9166-50664d267127"
JAPAN = "e9a123bd-711f-4e19-a06f-5aff5330daa8"
DUMMY = "48140466-cff6-3222-bd55-63c27e43190d"
PORTISHEAD = "8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11"


def recorded() -> list[ManualImportItem]:
    """Lidarr's real answer for the artist folder: 11 unmatched Dummy files and one stray."""
    return TypeAdapter(list[ManualImportItem]).validate_json(FIXTURE.read_text())


def album_files() -> list[ManualImportItem]:
    return [i for i in recorded() if i.path.startswith(FOLDER + "/")]


def edit(items: list[ManualImportItem], index: int, change: Callable[[ManualImportItem], None]):  # type: ignore[no-untyped-def]
    change(items[index])
    return items


class TestEvaluate:
    def test_proposes_from_lidarr_s_real_answer(self) -> None:
        proposal = evaluate(FOLDER, album_files())

        assert (proposal.source_id, proposal.release_id, proposal.album_id) == (
            "3064618",
            US,
            DUMMY,
        )
        assert (proposal.artist_id, proposal.artist_name, proposal.album_title) == (
            PORTISHEAD,
            "Portishead",
            "Dummy",
        )
        assert (proposal.file_count, proposal.score, proposal.reasons) == (
            11,
            79.6,
            "album, album id",
        )
        assert proposal.source == "unknown"

    @pytest.mark.parametrize(
        ("change", "reason"),
        [
            (lambda i: setattr(i, "album_release_id", 0), "same album and release"),
            (lambda i: setattr(i, "album", None), "same album and release"),
            (lambda i: setattr(i, "artist", None), "one artist"),
            (lambda i: setattr(i, "tracks", []), "exactly one track"),
            (lambda i: i.tracks.append(i.tracks[0]), "exactly one track"),
            (lambda i: setattr(i.audio_tags, "release_mb_id", None), "release tag"),
            (lambda i: setattr(i.audio_tags, "release_mb_id", "4921682"), "disagree"),
            (lambda i: setattr(i, "rejections", []), "import some of these files"),
            (
                lambda i: i.rejections.append(Rejection(reason="Has missing tracks")),
                "another reason",
            ),
            (
                lambda i: setattr(
                    i,
                    "rejections",
                    [Rejection(reason="Worst track match: 50.0 % vs 60 % [track title]")],
                ),
                "another reason",
            ),
        ],
        ids=[
            "other-release",
            "no-album",
            "no-artist",
            "no-track",
            "two-tracks",
            "missing-tag",
            "tags-disagree",
            "importable",
            "missing-tracks",
            "track-score",
        ],
    )
    def test_skips_when_one_file_breaks_a_condition(
        self, change: Callable[[ManualImportItem], None], reason: str
    ) -> None:
        items = edit(album_files(), 3, change)

        with pytest.raises(Skip, match=reason):
            evaluate(FOLDER, items)

    def test_skips_two_files_on_one_track(self) -> None:
        items = album_files()
        items[1].tracks = [items[0].tracks[0]]

        with pytest.raises(Skip, match="same track"):
            evaluate(FOLDER, items)

    def test_skips_when_album_id_is_not_a_factor(self) -> None:
        items = album_files()
        for item in items:
            item.rejections = [
                Rejection(reason="Album match is not close enough: 70.0 % vs 80 % [album, tracks]")
            ]

        with pytest.raises(Skip, match="album ID isn't among"):
            evaluate(FOLDER, items)

    @pytest.mark.parametrize(("tag", "reason"), [(US, "own ID"), (JAPAN, "another release")])
    def test_skips_tags_lidarr_can_already_place(self, tag: str, reason: str) -> None:
        items = album_files()
        for item in items:
            assert item.audio_tags is not None
            item.audio_tags.release_mb_id = tag

        with pytest.raises(Skip, match=reason):
            evaluate(FOLDER, items)

    def test_reads_scores_written_with_a_decimal_comma(self) -> None:
        items = album_files()
        for item in items:
            item.rejections = [
                Rejection(reason="Album match is not close enough: 79,6 % vs 80 % [album id]")
            ]

        assert evaluate(FOLDER, items).score == 79.6

    def test_skips_an_empty_folder(self) -> None:
        with pytest.raises(Skip, match="nothing to propose"):
            evaluate(FOLDER, [])


class FakeLidarr:
    def __init__(self, items: list[ManualImportItem]):
        self.items = items
        self.asked: list[str] = []

    async def unmapped_track_files(self) -> list[TrackFile]:
        return [TrackFile(id=n, path=i.path) for n, i in enumerate(self.items, start=1)]

    async def manual_import(self, folder: str) -> list[ManualImportItem]:
        # Like Lidarr, answer for everything under the folder.
        self.asked.append(folder)
        return [i for i in self.items if i.path.startswith(folder + "/")]


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "downbeet.db")
    database.migrate()
    return database


@pytest.fixture
def mappings(db: Database) -> MappingRepository:
    return MappingRepository(db)


@pytest.fixture
def proposals(db: Database) -> ProposalRepository:
    return ProposalRepository(db)


@pytest.fixture
def proposer(mappings: MappingRepository, proposals: ProposalRepository) -> Proposer:
    return Proposer(FakeLidarr(recorded()), mappings, proposals)


async def scan(proposer: Proposer) -> ProposeReport:
    report = ProposeReport()
    await proposer.run(report)
    return report


def by_folder(report: ProposeReport) -> dict[str, tuple[FolderOutcome, str | None]]:
    return {r.folder: (r.outcome, r.reason) for r in report.results}


class TestScan:
    async def test_proposes_and_records_nothing_else(
        self, proposer: Proposer, mappings: MappingRepository, proposals: ProposalRepository
    ) -> None:
        report = await scan(proposer)

        assert report.state is State.COMPLETED
        assert report.folders_total == 2
        results = by_folder(report)
        assert results[FOLDER][0] is FolderOutcome.PROPOSED
        # The stray file sits in the artist folder, and the album's files under it aren't counted
        # there again.
        assert results[ARTIST_FOLDER] == (
            FolderOutcome.SKIPPED,
            "Lidarr doesn't map every file to the same album and release",
        )
        (pending,) = proposals.find()
        assert (pending.source_id, pending.release_id, pending.status) == (
            "3064618",
            US,
            ProposalStatus.PENDING,
        )
        assert mappings.find() == []

    async def test_a_second_scan_proposes_nothing_new(
        self, proposer: Proposer, proposals: ProposalRepository
    ) -> None:
        await scan(proposer)

        again = await scan(proposer)

        assert by_folder(again)[FOLDER][0] is FolderOutcome.ALREADY_PROPOSED
        assert len(proposals.find(None)) == 1

    async def test_a_rejected_proposal_stays_rejected(
        self, proposer: Proposer, proposals: ProposalRepository
    ) -> None:
        await scan(proposer)
        proposals.decide(proposals.find()[0].id, ProposalStatus.REJECTED)

        again = await scan(proposer)

        assert by_folder(again)[FOLDER] == (
            FolderOutcome.ALREADY_PROPOSED,
            "proposed before, now rejected",
        )
        assert proposals.find() == []

    @pytest.mark.parametrize(
        ("release", "reason"), [(US, "already mapped to this release"), (JAPAN, "left as it is")]
    )
    async def test_existing_mappings_are_not_proposed(
        self, proposer: Proposer, mappings: MappingRepository, release: str, reason: str
    ) -> None:
        mappings.add(
            NewMapping(
                source_id="3064618",
                source="discogs",
                release_id=release,
                album_id=DUMMY,
                artist_id=PORTISHEAD,
            )
        )

        report = await scan(proposer)

        outcome, why = by_folder(report)[FOLDER]
        assert outcome is FolderOutcome.SKIPPED
        assert reason in (why or "")


class RecordingRefresh:
    def __init__(self) -> None:
        self.requested: list[list[str]] = []

    def request(self, artist_mbids: Iterable[str]) -> None:
        self.requested.append(sorted(artist_mbids))

    async def stop(self) -> None:
        pass


class TestEndpointsAndCli:
    @pytest.fixture
    def refresh(self) -> RecordingRefresh:
        return RecordingRefresh()

    @pytest.fixture
    def api(self, tmp_path: Path, refresh: RecordingRefresh) -> Iterator[TestClient]:
        app = create_app(Settings(data_dir=tmp_path / "data"))
        with TestClient(app) as client:
            sign_in(app, client)
            app.state.propose = proposer_runner(
                Proposer(FakeLidarr(recorded()), app.state.mappings, app.state.proposals)
            )
            app.state.refresh = refresh
            yield client

    def scanned(self, api: TestClient) -> dict[str, Any]:
        assert api.post("/api/proposals/scan").status_code == 202
        for _ in range(200):
            report: dict[str, Any] = api.get("/api/proposals/scan").json()
            if report["state"] != "running":
                return report
            time.sleep(0.01)
        raise AssertionError("scan never finished")

    def test_scan_needs_lidarr_but_review_does_not(self, tmp_path: Path) -> None:
        app = create_app(Settings(data_dir=tmp_path / "bare"))
        with TestClient(app) as client:
            sign_in(app, client)
            assert client.post("/api/proposals/scan").status_code == 503
            assert client.get("/api/proposals").json() == []

    def test_accepting_records_a_proposal_mapping_and_refreshes(
        self, api: TestClient, refresh: RecordingRefresh
    ) -> None:
        self.scanned(api)
        (proposal,) = api.get("/api/proposals").json()
        assert api.get("/api/mappings").json() == []

        accepted = api.post(f"/api/proposals/{proposal['id']}/accept")

        assert accepted.status_code == 200
        assert accepted.json()["status"] == "accepted"
        (mapping,) = api.get("/api/mappings").json()
        assert (mapping["source_id"], mapping["release_id"], mapping["origin"]) == (
            "3064618",
            US,
            Origin.PROPOSAL,
        )
        assert refresh.requested == [[PORTISHEAD]]
        assert api.post(f"/api/proposals/{proposal['id']}/accept").status_code == 409
        assert api.get("/api/proposals").json() == []
        assert len(api.get("/api/proposals", params={"status": "all"}).json()) == 1

    def test_rejecting_records_nothing(self, api: TestClient, refresh: RecordingRefresh) -> None:
        self.scanned(api)
        (proposal,) = api.get("/api/proposals").json()

        rejected = api.post(f"/api/proposals/{proposal['id']}/reject")

        assert rejected.json()["status"] == "rejected"
        assert api.get("/api/mappings").json() == []
        assert refresh.requested == []

    def test_a_conflicting_mapping_leaves_the_proposal_pending(self, api: TestClient) -> None:
        self.scanned(api)
        (proposal,) = api.get("/api/proposals").json()
        api.post(
            "/api/mappings",
            json={
                "source_id": "3064618",
                "source": "discogs",
                "release_id": JAPAN,
                "album_id": DUMMY,
                "artist_id": PORTISHEAD,
            },
        )

        response = api.post(f"/api/proposals/{proposal['id']}/accept")

        assert response.status_code == 409
        assert api.get("/api/proposals").json()[0]["status"] == "pending"

    def test_bulk_accept_reports_each_one(self, api: TestClient) -> None:
        self.scanned(api)
        (proposal,) = api.get("/api/proposals").json()

        decisions = api.post("/api/proposals/accept", json={"ids": [proposal["id"], 999]}).json()

        assert [(d["id"], d["ok"]) for d in decisions] == [(proposal["id"], True), (999, False)]
        assert "no proposal 999" in decisions[1]["detail"]

    def test_unknown_proposal_is_404(self, api: TestClient) -> None:
        assert api.get("/api/proposals/999").status_code == 404
        assert api.post("/api/proposals/999/reject").status_code == 404

    def test_cli_propose_then_accept_all(self, api: TestClient) -> None:
        runner = CliRunner()

        scanned = runner.invoke(cli.main, ["propose", "--poll", "0.01"], obj=api)
        assert scanned.exit_code == 0, scanned.output
        assert f"proposed\t{FOLDER}\t#1 3064618 -> Portishead - Dummy" in scanned.stdout
        assert "scan completed: 2 folders" in scanned.stdout

        listed = runner.invoke(cli.main, ["proposals", "list", "--json"], obj=api)
        assert [p["source_id"] for p in json.loads(listed.stdout)] == ["3064618"]

        accepted = runner.invoke(cli.main, ["proposals", "accept", "--all"], obj=api)
        assert accepted.exit_code == 0, accepted.output
        assert f"#1 accepted: 3064618 -> release {US}" in accepted.stdout

        again = runner.invoke(cli.main, ["proposals", "reject", "1"], obj=api)
        assert again.exit_code == 1
        assert "already accepted" in again.stderr

    def test_cli_needs_ids_or_all(self, api: TestClient) -> None:
        result = CliRunner().invoke(cli.main, ["proposals", "accept"], obj=api)

        assert result.exit_code == 2
        assert "--all" in result.stderr
