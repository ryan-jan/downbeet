"""The beets worker against recorded MusicBrainz and Discogs responses.

beets keeps global config and plugins, so the worker is set up once for this module, in this
process, and put back afterwards. The recordings come from dev/beets-tagger/record_fixtures.py.
"""

import gzip
import json
import os
import re
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import beets_sample
import mediafile
import pytest
import responses

from downbeet.release_builder import AlbumRecordings, KnownRecording
from downbeet.tagging import worker
from downbeet.tagging.models import MatchHow
from downbeet.tagging.supervisor import WorkerInit, WorkerState, WorkerSupervisor

PORTISHEAD = "8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11"
DUMMY = "48140466-cff6-3222-bd55-63c27e43190d"


@pytest.fixture(scope="module")
def beets(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    beetsdir = tmp_path_factory.mktemp("beets")
    beets_sample.write_config(beetsdir, beets_sample.DISCOGS_TOKEN, ratelimit=1000)
    saved_stdout, saved_env = sys.stdout, os.environ.get("BEETSDIR")
    worker.init(str(beetsdir))
    yield
    sys.stdout = saved_stdout
    if saved_env is None:
        os.environ.pop("BEETSDIR", None)
    else:
        os.environ["BEETSDIR"] = saved_env


@pytest.fixture
def recorded(tmp_path: Path) -> Iterator[responses.RequestsMock]:
    plain = tmp_path / "recorded.yaml"
    plain.write_bytes(gzip.decompress(beets_sample.RECORDED.read_bytes()))
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        mock._add_from_file(file_path=plain)
        yield mock


@pytest.fixture
def album(tmp_path: Path) -> Path:
    return beets_sample.make_album(tmp_path / "Portishead" / "Dummy")


def leftover_libraries() -> set[str]:
    return {p.name for p in Path(tempfile.gettempdir()).glob("downbeet-beets-*")}


@pytest.mark.usefixtures("beets", "recorded")
class TestPreview:
    def test_finds_candidates_from_both_sources(self, album: Path) -> None:
        steps: list[str] = []

        result = worker.preview(str(album), progress=steps.append)

        assert steps == ["reading files", "searching metadata sources"]
        assert [f.title for f in result.files] == beets_sample.TRACKS
        assert {c.source for c in result.candidates} == {"MusicBrainz", "Discogs"}
        japan = next(c for c in result.candidates if c.album_id == beets_sample.MUSICBRAINZ_JAPAN)
        assert (japan.country, japan.catalognum, japan.media) == ("JP", "POCD-1153", "CD")
        assert japan.artwork_url == (
            f"https://coverartarchive.org/release/{beets_sample.MUSICBRAINZ_JAPAN}/front-250"
        )
        assert len(japan.tracks) == 11
        first = japan.tracks[0]
        assert (first.file, first.current_title, first.new_title, first.new_track) == (
            "01 - Mysterons.flac",
            "Mysterons",
            "Mysterons",
            1,
        )
        assert japan.unmatched_files == []

    def test_searches_again_by_artist_and_album(self, album: Path) -> None:
        result = worker.preview(str(album), "Portishead", "Dummy")

        assert any(c.album == "Dummy" for c in result.candidates)

    def test_finds_a_discogs_release_by_id(self, album: Path) -> None:
        result = worker.preview(str(album), search_ids=[beets_sample.DISCOGS_JAPAN])

        (discogs,) = [c for c in result.candidates if c.source == "Discogs"]
        # Discogs IDs come back as ints from beets. Downbeet always hands them on as strings.
        assert discogs.album_id == beets_sample.DISCOGS_JAPAN
        assert (discogs.country, discogs.catalognum) == ("Japan", "POCD-1153")

    def test_blank_search_terms_are_ignored(self, album: Path) -> None:
        # beets treats "" as a real term, which would search for an empty artist.
        assert worker.preview(str(album), "", "").candidates

    def test_a_folder_without_audio_is_an_error(self, tmp_path: Path) -> None:
        with pytest.raises(worker.TaggingError, match="no audio files"):
            worker.preview(str(tmp_path))


@pytest.mark.usefixtures("beets", "recorded")
class TestApply:
    @pytest.mark.parametrize(
        ("source", "album_id"),
        [("Discogs", beets_sample.DISCOGS_JAPAN), ("MusicBrainz", beets_sample.MUSICBRAINZ_JAPAN)],
    )
    def test_writes_tags_in_place_and_keeps_no_library(
        self, album: Path, source: str, album_id: str
    ) -> None:
        names = sorted(p.name for p in album.iterdir())
        inodes = {p.name: p.stat().st_ino for p in album.iterdir()}
        before = leftover_libraries()

        result = worker.apply(str(album), source, album_id)

        assert (result.source, result.album_id, result.mb_albumid) == (source, album_id, album_id)
        assert result.source_album_id == album_id
        # Only a MusicBrainz release gives real MusicBrainz IDs without being asked to.
        native = source == "MusicBrainz"
        assert result.musicbrainz_release_id == (album_id if native else None)
        assert result.musicbrainz_artist_id == (PORTISHEAD if native else None)
        assert sorted(p.name for p in album.iterdir()) == names
        assert {p.name: p.stat().st_ino for p in album.iterdir()} == inodes
        tags = mediafile.MediaFile(album / "01 - Mysterons.flac")
        assert (tags.mb_albumid, tags.catalognum, tags.album) == (album_id, "POCD-1153", "Dummy")
        assert leftover_libraries() == before
        assert not Path("/nonexistent/never-used.db").exists()

    def test_a_choice_that_isnt_found_again_is_an_error(self, album: Path) -> None:
        before = leftover_libraries()

        with pytest.raises(worker.TaggingError, match="wasn't found again"):
            worker.apply(str(album), "Bandcamp", beets_sample.DISCOGS_JAPAN)

        assert mediafile.MediaFile(album / "01 - Mysterons.flac").mb_albumid is None
        assert leftover_libraries() == before

    def test_writes_musicbrainz_ids_over_another_sources(self, album: Path) -> None:
        result = worker.apply(
            str(album),
            "Discogs",
            beets_sample.DISCOGS_JAPAN,
            beets_sample.MUSICBRAINZ_JAPAN,
        )

        assert (result.mb_albumid, result.source_album_id) == (
            beets_sample.MUSICBRAINZ_JAPAN,
            beets_sample.DISCOGS_JAPAN,
        )
        assert (result.musicbrainz_release_group_id, result.musicbrainz_artist_id) == (
            DUMMY,
            PORTISHEAD,
        )
        assert result.source_release_tag == "DISCOGS_RELEASE_ID"
        files = [mediafile.MediaFile(p) for p in sorted(album.glob("*.flac"))]
        assert {f.mb_albumid for f in files} == {beets_sample.MUSICBRAINZ_JAPAN}
        assert {f.mb_releasegroupid for f in files} == {DUMMY}
        assert {f.mb_albumartistid for f in files} == {PORTISHEAD}
        assert {f.mb_artistid for f in files} == {PORTISHEAD}
        assert {f.discogs_release_id for f in files} == {beets_sample.DISCOGS_JAPAN}
        # Every file gets its own recording and release track.
        assert len({f.mb_trackid for f in files}) == len({f.mb_releasetrackid for f in files}) == 11
        assert None not in {f.mb_trackid for f in files}
        # The rest of the metadata is still Discogs'.
        assert (files[0].title, files[0].catalognum) == ("Mysterons", "POCD-1153")

    def test_a_different_pressing_writes_nothing(self, album: Path) -> None:
        before = leftover_libraries()

        with pytest.raises(
            worker.TaggingError, match="11 tracks but the MusicBrainz release has 10"
        ):
            worker.apply(
                str(album),
                "Discogs",
                beets_sample.DISCOGS_JAPAN,
                beets_sample.MUSICBRAINZ_UK_CD,
            )

        tags = mediafile.MediaFile(album / "01 - Mysterons.flac")
        assert (tags.mb_albumid, tags.catalognum) == (None, None)
        assert leftover_libraries() == before

    def test_builds_its_own_release_from_the_same_data(self, album: Path) -> None:
        recordings = AlbumRecordings(album_id=DUMMY, artist_id=PORTISHEAD)

        result = worker.apply(str(album), "Discogs", beets_sample.DISCOGS_JAPAN, None, recordings)

        release = result.extra_release
        assert release is not None
        assert release.id == result.source_album_id == beets_sample.DISCOGS_JAPAN
        assert release.track_count == len(beets_sample.TRACKS)
        # Discogs capitalises It's A Fire.
        assert [t.track_name.casefold() for t in release.tracks] == [
            t.casefold() for t in beets_sample.TRACKS
        ]
        # Discogs has lengths for this one, so nothing needed borrowing.
        assert all(t.duration_ms > 0 for t in release.tracks)

    def test_its_own_release_is_only_for_releases_without_an_equivalent(self, album: Path) -> None:
        recordings = AlbumRecordings(album_id=DUMMY, artist_id=PORTISHEAD)

        with pytest.raises(worker.TaggingError, match="no MusicBrainz equivalent"):
            worker.apply(
                str(album),
                "Discogs",
                beets_sample.DISCOGS_JAPAN,
                beets_sample.MUSICBRAINZ_JAPAN,
                recordings,
            )

    def test_a_musicbrainz_release_needs_no_musicbrainz_ids(self, album: Path) -> None:
        with pytest.raises(worker.TaggingError, match="already has MusicBrainz IDs"):
            worker.apply(
                str(album),
                "MusicBrainz",
                beets_sample.MUSICBRAINZ_JAPAN,
                beets_sample.MUSICBRAINZ_JAPAN,
            )


@pytest.mark.usefixtures("beets", "recorded")
class TestMatchMusicBrainz:
    def test_finds_the_release_linked_from_discogs(self) -> None:
        steps: list[str] = []

        result = worker.match_musicbrainz(
            "Discogs", beets_sample.DISCOGS_JAPAN, progress=steps.append
        )

        assert len(steps) == 1
        [match] = result.matches
        assert (match.id, match.how, match.release_group_id) == (
            beets_sample.MUSICBRAINZ_JAPAN,
            MatchHow.LINK,
            DUMMY,
        )
        assert (match.artist, match.country, match.catalognum, match.media, match.track_count) == (
            "Portishead",
            "JP",
            "POCD-1153",
            "CD",
            11,
        )

    def test_falls_back_to_the_barcode(self) -> None:
        result = worker.match_musicbrainz("Discogs", beets_sample.DISCOGS_UK_CD)

        found = {m.id: m for m in result.matches}
        assert beets_sample.MUSICBRAINZ_UK_CD in found
        assert {m.how for m in result.matches} == {MatchHow.BARCODE}
        assert found[beets_sample.MUSICBRAINZ_UK_CD].track_count == 10

    def test_only_discogs_releases_can_be_matched(self) -> None:
        with pytest.raises(worker.TaggingError, match="can't look for MusicBrainz releases"):
            worker.match_musicbrainz("Bandcamp", "123")


@pytest.mark.usefixtures("beets")
def test_falls_back_to_the_catalogue_number_with_title_and_artist() -> None:
    queries: list[str] = []

    def search(request: Any) -> tuple[int, dict[str, str], str]:
        queries.append(request.params["query"])
        release = {
            "id": beets_sample.MUSICBRAINZ_UK_CD,
            "title": "Dummy",
            "label-info": [{"catalog-number": "828 522-2", "label": {"name": "Go! Beat"}}],
            "media": [{"format": "CD", "track-count": 10}],
        }
        return 200, {}, json.dumps({"releases": [release]})

    with responses.RequestsMock() as mock:
        mock.get(re.compile(r"https://musicbrainz\.org/ws/2/url.*"), status=404)
        mock.get(
            re.compile(r"https://api\.discogs\.com/releases/123.*"),
            json={
                "id": 123,
                "title": "Dummy",
                "artists": [{"name": "Portishead (2)"}],
                "labels": [{"name": "Go! Beat", "catno": "828 522-2"}],
                "identifiers": [],
            },
        )
        mock.add_callback("GET", re.compile(r"https://musicbrainz\.org/ws/2/release\?.*"), search)

        result = worker.match_musicbrainz("Discogs", "123")

    assert queries == ['catno:"828 522-2" AND release:"Dummy" AND artist:"Portishead"']
    [match] = result.matches
    assert (match.how, match.catalognum, match.label, match.track_count) == (
        MatchHow.CATALOGUE_NUMBER,
        "828 522-2",
        "Go! Beat",
        10,
    )


@pytest.mark.usefixtures("beets", "recorded")
class TestDiscFolders:
    @pytest.fixture
    def two_discs(self, tmp_path: Path) -> Path:
        return beets_sample.make_two_disc_album(tmp_path / "Portishead" / "Dummy")

    def test_previews_every_file_in_every_disc_folder(self, two_discs: Path) -> None:
        result = worker.preview(str(two_discs), search_ids=[beets_sample.DISCOGS_JAPAN])

        assert [f.file for f in result.files][:1] == ["CD1/01 - Mysterons.flac"]
        assert len(result.files) == 11
        [candidate] = [c for c in result.candidates if c.album_id == beets_sample.DISCOGS_JAPAN]
        assert len(candidate.tracks) == 11
        assert candidate.unmatched_files == []
        assert {t.file.split("/")[0] for t in candidate.tracks} == {"CD1", "CD2"}

    def test_applies_to_every_disc_as_one_album(self, two_discs: Path) -> None:
        result = worker.apply(str(two_discs), "Discogs", beets_sample.DISCOGS_JAPAN)

        files = sorted(two_discs.glob("CD*/*.flac"))
        assert len(files) == 11
        assert result.mb_albumid == beets_sample.DISCOGS_JAPAN
        assert {mediafile.MediaFile(f).mb_albumid for f in files} == {beets_sample.DISCOGS_JAPAN}
        assert {mediafile.MediaFile(f).catalognum for f in files} == {"POCD-1153"}

    def test_musicbrainz_ids_pair_across_discs(self, two_discs: Path) -> None:
        worker.apply(
            str(two_discs),
            "Discogs",
            beets_sample.DISCOGS_JAPAN,
            beets_sample.MUSICBRAINZ_JAPAN,
        )

        files = [mediafile.MediaFile(f) for f in sorted(two_discs.glob("CD*/*.flac"))]
        assert {f.mb_albumid for f in files} == {beets_sample.MUSICBRAINZ_JAPAN}
        assert len({f.mb_trackid for f in files}) == 11
        assert {f.discogs_release_id for f in files} == {beets_sample.DISCOGS_JAPAN}

    def test_another_album_inside_is_refused_before_anything_is_written(
        self, two_discs: Path
    ) -> None:
        (two_discs / "Bonus").mkdir()
        (two_discs / "CD1" / "01 - Mysterons.flac").rename(two_discs / "Bonus" / "01.flac")

        with pytest.raises(worker.TaggingError, match="isn't a disc folder"):
            worker.apply(str(two_discs), "Discogs", beets_sample.DISCOGS_JAPAN)

        assert mediafile.MediaFile(two_discs / "Bonus" / "01.flac").mb_albumid is None


@pytest.fixture
def recorded_vinyl(tmp_path: Path) -> Iterator[responses.RequestsMock]:
    plain = tmp_path / "vinyl.yaml"
    plain.write_bytes(gzip.decompress(beets_sample.RECORDED_EXTRA.read_bytes()))
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        mock._add_from_file(file_path=plain)
        yield mock


MYSTERONS = "b5d7d380-f43a-4c1f-a5de-694150b093ac"


@pytest.mark.usefixtures("beets", "recorded_vinyl")
class TestExtraRelease:
    """Discogs 6016116, the 2014 UK vinyl: no MusicBrainz equivalent, sides A and B, no lengths."""

    recordings = AlbumRecordings(
        album_id=DUMMY,
        artist_id=PORTISHEAD,
        by_title={"mysterons": KnownRecording(id=MYSTERONS, duration_ms=306_200)},
    )

    def test_builds_the_release_lidarr_is_shown(self) -> None:
        steps: list[str] = []

        release = worker.extra_release(
            "Discogs", beets_sample.DISCOGS_UK_VINYL, self.recordings, progress=steps.append
        )

        assert steps == ["reading the Discogs release"]
        assert (release.id, release.title, release.country, release.label) == (
            "6016116",
            "Dummy",
            ["United Kingdom"],
            ["Go! Beat"],
        )
        assert [(m.position, m.format) for m in release.media] == [(1, "Vinyl")]
        assert release.release_date is not None
        assert release.release_date.startswith("2014")
        assert release.track_count == 10
        assert [t.track_number for t in release.tracks] == [
            *(f"A{n}" for n in range(1, 6)),
            *(f"B{n}" for n in range(1, 6)),
        ]
        assert [t.track_position for t in release.tracks] == list(range(1, 11))
        assert "It's a Fire" not in [t.track_name for t in release.tracks]
        assert {t.medium_number for t in release.tracks} == {1}

    def test_borrows_what_discogs_doesnt_have(self) -> None:
        release = worker.extra_release("Discogs", beets_sample.DISCOGS_UK_VINYL, self.recordings)

        mysterons, *rest = release.tracks
        assert (mysterons.recording_id, mysterons.duration_ms) == (MYSTERONS, 306_200)
        # What beets writes into MUSICBRAINZ_TRACKID, so Lidarr matches the files (#24).
        assert [t.old_recording_ids for t in release.tracks[:2]] == [
            ["6016116-A1"],
            ["6016116-A2"],
        ]
        # No lengths on Discogs, and nothing to borrow for these.
        assert {t.duration_ms for t in rest} == {0}
        assert all(t.artist_id == PORTISHEAD for t in release.tracks)

    def test_the_same_release_gets_the_same_ids(self) -> None:
        first = worker.extra_release("Discogs", beets_sample.DISCOGS_UK_VINYL, self.recordings)
        again = worker.extra_release("Discogs", beets_sample.DISCOGS_UK_VINYL, self.recordings)

        assert [t.id for t in first.tracks] == [t.id for t in again.tracks]

    def test_a_musicbrainz_release_needs_none(self) -> None:
        with pytest.raises(worker.TaggingError, match="already in Lidarr"):
            worker.extra_release("MusicBrainz", beets_sample.MUSICBRAINZ_JAPAN, self.recordings)


@pytest.mark.usefixtures("beets")
class TestSafety:
    def test_interactive_prompts_fail_instead_of_waiting(self) -> None:
        import beets.ui

        with pytest.raises(worker.TaggingError, match="interactive"):
            beets.ui.input_("Enter the code:")


class TestRealWorkerProcess:
    async def test_without_a_discogs_token_the_worker_refuses_to_start(
        self, tmp_path: Path
    ) -> None:
        beets_sample.write_config(tmp_path, "", ratelimit=1)
        supervisor = WorkerSupervisor(WorkerInit(worker.init, (str(tmp_path),)))
        await supervisor.start()
        try:
            assert supervisor.state is WorkerState.FAILED
            assert "discogs.user_token" in (supervisor.error or "")
        finally:
            await supervisor.stop()

    async def test_a_ready_worker_reports_its_plugins(self, tmp_path: Path) -> None:
        beets_sample.write_config(tmp_path, beets_sample.DISCOGS_TOKEN, ratelimit=1)
        supervisor = WorkerSupervisor(WorkerInit(worker.init, (str(tmp_path),)))
        await supervisor.start()
        try:
            status = await supervisor.call(worker.plugin_status, time_limit=30)
        finally:
            await supervisor.stop()

        assert status.loaded == ["discogs", "musicbrainz"]
        assert status.missing == []

    async def test_a_plugin_that_fails_to_load_is_reported_missing(self, tmp_path: Path) -> None:
        # The #11 spike found beets skips a misconfigured plugin and carries on without it.
        (tmp_path / "config.yaml").write_text(
            "library: /nonexistent/never-used.db\n"
            "plugins: [musicbrainz, fetchart]\n"
            "fetchart:\n  sources: coverart itunes\n"
        )
        supervisor = WorkerSupervisor(WorkerInit(worker.init, (str(tmp_path),)))
        await supervisor.start()
        try:
            status = await supervisor.call(worker.plugin_status, time_limit=30)
        finally:
            await supervisor.stop()

        assert status.configured == ["fetchart", "musicbrainz"]
        assert status.missing == ["fetchart"]
