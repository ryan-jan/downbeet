"""Building extra releases (ADR 0004) from another source's release, without beets or a network."""

import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
import respx

from downbeet.metadata.upstream import UpstreamClient
from downbeet.release_builder import (
    NAMESPACE,
    AlbumRecordings,
    AlbumUnavailable,
    KnownRecording,
    SourceAlbum,
    SourceTrack,
    album_recordings,
    build_release,
    fetch_album_recordings,
)

UPSTREAM = "https://metadata.test/api/v0.4"
PORTISHEAD = "8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11"
DUMMY = "48140466-cff6-3222-bd55-63c27e43190d"
MYSTERONS = "b5d7d380-f43a-4c1f-a5de-694150b093ac"
MYSTERONS_REMASTER = "0c3a3b1e-6a54-4bb0-9d0e-1c8f3b2a7d10"
SOUR_TIMES = "1234a7ae-2af2-4291-aa84-bd0bafe291a1"
GLORY_BOX = "5f6c1e1d-2b7a-4d8e-9f30-6a1b2c3d4e5f"


def track(title: str, recording: str, duration: int = 0) -> dict[str, Any]:
    return {"TrackName": title, "RecordingId": recording, "DurationMs": duration}


def upstream_album() -> dict[str, Any]:
    """The upstream's shape, cut down. Two releases agree on Mysterons, one disagrees."""
    return {
        "id": DUMMY,
        "artistid": PORTISHEAD,
        "Releases": [
            {
                "Tracks": [
                    track("Mysterons", MYSTERONS, 306_000),
                    track("Sour Times", SOUR_TIMES, 254_000),
                ]
            },
            {"Tracks": [track("Mysterons", MYSTERONS, 302_000), track("Glory Box", GLORY_BOX)]},
            {"Tracks": [track("MYSTERONS", MYSTERONS_REMASTER, 299_000)]},
        ],
    }


def vinyl(**changes: Any) -> SourceAlbum:
    """Discogs 6016116 as beets reads it, cut down: vinyl sides, no lengths."""
    return SourceAlbum(
        source="Discogs",
        album_id="6016116",
        title="Dummy",
        label="Go! Beat",
        country="UK",
        media="Vinyl",
        year=2014,
        month=8,
        tracks=[
            SourceTrack(title="Mysterons", number="A1", position=1, track_id="6016116-A1"),
            SourceTrack(title="Sour Times", number="A2", position=2),
            SourceTrack(title="Glory Box (Remastered)", number="B5", position=10),
            SourceTrack(title="Untitled Bonus", number="B6", position=11),
        ],
    ).model_copy(update=changes)


@pytest.fixture
def recordings() -> AlbumRecordings:
    return album_recordings(upstream_album())


class TestAlbumRecordings:
    def test_most_releases_win_and_lengths_are_the_median(
        self, recordings: AlbumRecordings
    ) -> None:
        assert (recordings.album_id, recordings.artist_id) == (DUMMY, PORTISHEAD)
        assert recordings.find("Mysterons") == KnownRecording(id=MYSTERONS, duration_ms=304_000)
        assert recordings.find("sour times!") == KnownRecording(id=SOUR_TIMES, duration_ms=254_000)

    def test_a_recording_with_no_length_has_0(self, recordings: AlbumRecordings) -> None:
        assert recordings.find("Glory Box") == KnownRecording(id=GLORY_BOX, duration_ms=0)

    def test_a_suffix_in_brackets_still_matches(self, recordings: AlbumRecordings) -> None:
        found = recordings.find("Glory Box (Remastered)")
        assert found is not None
        assert found.id == GLORY_BOX

    def test_an_unknown_title_matches_nothing(self, recordings: AlbumRecordings) -> None:
        assert recordings.find("It's a Fire") is None

    def test_odd_shapes_are_ignored(self) -> None:
        recordings = album_recordings({"id": DUMMY, "Releases": [{"Tracks": [{"TrackName": 1}]}]})

        assert recordings.by_title == {}


class TestBuildRelease:
    def test_follows_the_adrs_field_table(self, recordings: AlbumRecordings) -> None:
        release = build_release(vinyl(), recordings).to_lidarr()

        assert {k: v for k, v in release.items() if k != "Tracks"} == {
            "Id": "6016116",
            "OldIds": [],
            "Title": "Dummy",
            "Status": "Official",
            "Disambiguation": "Discogs 6016116",
            "Country": ["United Kingdom"],
            "Label": ["Go! Beat"],
            "Media": [{"Position": 1, "Name": "", "Format": "Vinyl"}],
            "ReleaseDate": "2014-08",
            "TrackCount": 4,
        }
        first = release["Tracks"][0]
        assert first == {
            "Id": str(uuid.uuid5(NAMESPACE, "discogs:6016116:track:1-1")),
            "OldIds": [],
            "ArtistId": PORTISHEAD,
            "RecordingId": MYSTERONS,
            "OldRecordingIds": ["6016116-A1"],
            "TrackName": "Mysterons",
            "TrackNumber": "A1",
            "TrackPosition": 1,
            "DurationMs": 304_000,
            "MediumNumber": 1,
        }

    def test_borrows_recordings_and_their_lengths(self, recordings: AlbumRecordings) -> None:
        tracks = build_release(vinyl(), recordings).tracks

        assert [(t.track_number, t.recording_id, t.duration_ms) for t in tracks[:3]] == [
            ("A1", MYSTERONS, 304_000),
            ("A2", SOUR_TIMES, 254_000),
            ("B5", GLORY_BOX, 0),
        ]

    def test_the_track_id_beets_writes_is_an_old_recording_id(
        self, recordings: AlbumRecordings
    ) -> None:
        # Lidarr matches files by MUSICBRAINZ_TRACKID, which beets fills with the source's ID.
        mysterons, sour_times, *_ = build_release(vinyl(), recordings).tracks

        assert mysterons.old_recording_ids == ["6016116-A1"]
        assert sour_times.old_recording_ids == []

    def test_a_title_that_matches_nothing_gets_its_own_recording(
        self, recordings: AlbumRecordings
    ) -> None:
        bonus = build_release(vinyl(), recordings).tracks[3]

        assert bonus.recording_id == str(uuid.uuid5(NAMESPACE, "discogs:6016116:recording:1-11"))
        assert bonus.duration_ms == 0

    def test_the_sources_own_length_wins(self, recordings: AlbumRecordings) -> None:
        album = vinyl(tracks=[SourceTrack(title="Mysterons", position=1, length=301.4)])

        (only,) = build_release(album, recordings).tracks

        assert (only.duration_ms, only.track_number) == (301_400, "1")

    def test_building_twice_gives_identical_ids(self, recordings: AlbumRecordings) -> None:
        assert build_release(vinyl(), recordings) == build_release(vinyl(), recordings)

    def test_other_releases_get_other_ids(self, recordings: AlbumRecordings) -> None:
        first = build_release(vinyl(), recordings).tracks[0]
        other = build_release(vinyl(album_id="1234567"), recordings).tracks[0]

        assert first.id != other.id

    @pytest.mark.parametrize(
        ("country", "expected"),
        [
            ("US", ["United States"]),
            ("UK & Europe", ["United Kingdom", "Europe"]),
            ("Japan", ["Japan"]),
            (None, []),
        ],
    )
    def test_countries_use_musicbrainz_names(
        self, recordings: AlbumRecordings, country: str | None, expected: list[str]
    ) -> None:
        assert build_release(vinyl(country=country), recordings).country == expected

    @pytest.mark.parametrize(
        ("year", "month", "day", "expected"),
        [(2014, 8, 25, "2014-08-25"), (2014, None, None, "2014"), (None, 8, 1, None)],
    )
    def test_dates_are_as_precise_as_the_source(
        self,
        recordings: AlbumRecordings,
        year: int | None,
        month: int | None,
        day: int | None,
        expected: str | None,
    ) -> None:
        album = vinyl(year=year, month=month, day=day)

        assert build_release(album, recordings).release_date == expected

    def test_keeps_the_sources_disambiguation(self, recordings: AlbumRecordings) -> None:
        release = build_release(vinyl(disambiguation="180g"), recordings)

        assert release.disambiguation == "180g, Discogs 6016116"

    def test_one_medium_per_disc(self, recordings: AlbumRecordings) -> None:
        album = vinyl(
            media=None,
            tracks=[
                SourceTrack(title="Mysterons", number="A1", medium=1, position=1),
                SourceTrack(title="Sour Times", number="C1", medium=2, position=1),
            ],
        )

        release = build_release(album, recordings)

        assert [(m.position, m.format) for m in release.media] == [
            (1, "Digital Media"),
            (2, "Digital Media"),
        ]
        assert len({t.id for t in release.tracks}) == 2


@pytest.fixture
def upstream() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=UPSTREAM, assert_all_called=False) as router:
        yield router


@pytest.fixture
async def client() -> AsyncIterator[UpstreamClient]:
    c = UpstreamClient(UPSTREAM, timeout=5)
    yield c
    await c.aclose()


class TestFetchAlbumRecordings:
    async def test_reads_the_album_from_the_metadata_server(
        self, client: UpstreamClient, upstream: respx.MockRouter
    ) -> None:
        upstream.get(f"/album/{DUMMY}").respond(200, json=upstream_album())

        recordings = await fetch_album_recordings(client, DUMMY)

        assert recordings.find("Mysterons") == KnownRecording(id=MYSTERONS, duration_ms=304_000)

    @pytest.mark.parametrize(
        "response",
        [
            pytest.param(httpx.Response(404), id="missing"),
            pytest.param(httpx.Response(200, content=b"<html>"), id="not JSON"),
            pytest.param(httpx.Response(200, json=[]), id="not an object"),
        ],
    )
    async def test_a_bad_answer_is_an_error(
        self, client: UpstreamClient, upstream: respx.MockRouter, response: httpx.Response
    ) -> None:
        upstream.get(f"/album/{DUMMY}").mock(return_value=response)

        with pytest.raises(AlbumUnavailable):
            await fetch_album_recordings(client, DUMMY)

    async def test_an_unreachable_server_is_an_error(
        self, client: UpstreamClient, upstream: respx.MockRouter
    ) -> None:
        upstream.get(f"/album/{DUMMY}").mock(side_effect=httpx.ConnectError("refused"))

        with pytest.raises(AlbumUnavailable, match="unavailable"):
            await fetch_album_recordings(client, DUMMY)
