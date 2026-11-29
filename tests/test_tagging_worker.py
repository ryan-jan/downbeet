"""The beets worker against recorded MusicBrainz and Discogs responses.

beets keeps global config and plugins, so the worker is set up once for this module, in this
process, and put back afterwards. The recordings come from dev/beets-tagger/record_fixtures.py.
"""

import gzip
import logging
import os
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import beets_sample
import mediafile
import pytest
import responses

from downbeet.tagging import worker
from downbeet.tagging.supervisor import WorkerInit, WorkerState, WorkerSupervisor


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


@pytest.mark.usefixtures("beets")
class TestSafety:
    def test_interactive_prompts_fail_instead_of_waiting(self) -> None:
        import beets.ui

        with pytest.raises(worker.TaggingError, match="interactive"):
            beets.ui.input_("Enter the code:")

    def test_tokens_are_redacted_from_logs(self) -> None:
        record = logging.LogRecord(
            "urllib3", logging.INFO, __file__, 1,
            "GET /database/search?q=dummy&token=%s HTTP/1.1", ("abc123",), None,
        )  # fmt: skip

        worker._RedactSecrets().filter(record)

        assert record.getMessage() == "GET /database/search?q=dummy&token=REDACTED HTTP/1.1"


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
