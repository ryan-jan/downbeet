"""Builds an extra release (ADR 0004) from a release on another source, such as Discogs.

The tagging worker reads the source release through beets and describes it as a SourceAlbum. This
module turns that into a ReleaseSnapshot in the shape Lidarr's metadata API uses, following ADR
0004's field table. It needs the album's MusicBrainz recordings, which come from the upstream
metadata server in Downbeet's own process, never from the source.

Track IDs are UUIDv5s under a fixed namespace, so rebuilding the same release gives the same IDs.
Recording IDs are borrowed from the album's MusicBrainz releases when a track's title matches,
because it's the same recording, and synthesised the same way otherwise. Lidarr matches files by
the recording ID in MUSICBRAINZ_TRACKID, where beets writes the source's own track ID, so that ID
goes into the recording's old IDs. Without it, Lidarr rejects a beets-tagged rip (#24).
"""

import json
import re
import statistics
import uuid
from collections import Counter, defaultdict
from typing import Any

from pydantic import BaseModel, Field

from downbeet.metadata.upstream import UpstreamClient, UpstreamResponse, UpstreamUnavailable
from downbeet.store.extra_releases import ReleaseMedium, ReleaseSnapshot, ReleaseTrack

# Never change this. Every stored extra release's track IDs depend on it.
NAMESPACE = uuid.UUID("5f1ad0b4-1a2c-4f43-9c0e-0d0b2e1f7a17")

# Discogs' short country names, as MusicBrainz names them. Discogs uses full names otherwise.
COUNTRIES = {
    "UK": "United Kingdom",
    "US": "United States",
    "USA": "United States",
    "USSR": "Soviet Union",
}


class SourceTrack(BaseModel):
    title: str
    # As printed on the release, such as B1. None when the source has only a position.
    number: str | None = None
    medium: int = 1
    position: int = Field(ge=1)
    length: float | None = None
    # The track ID beets writes into MUSICBRAINZ_TRACKID, such as 6016116-A1 for Discogs.
    track_id: str | None = None


class SourceAlbum(BaseModel):
    """What beets read about a release from a source other than MusicBrainz."""

    source: str
    # The ID beets writes into the MusicBrainz album ID tag, such as a Discogs release number.
    album_id: str
    title: str
    disambiguation: str | None = None
    label: str | None = None
    country: str | None = None
    media: str | None = None
    year: int | None = None
    month: int | None = None
    day: int | None = None
    tracks: list[SourceTrack]


class KnownRecording(BaseModel):
    id: str
    # Its usual length across the album's releases, 0 when none of them has one.
    duration_ms: int = 0


class AlbumRecordings(BaseModel):
    """An album's MusicBrainz recordings by normalised track title, to borrow from."""

    album_id: str
    artist_id: str
    by_title: dict[str, KnownRecording] = Field(default_factory=dict)

    def find(self, title: str) -> KnownRecording | None:
        found = self.by_title.get(normalise(title))
        if found is None:
            # "Glory Box (Remastered)" is still Glory Box.
            found = self.by_title.get(normalise(_PARENTHESES.sub("", title)))
        return found


class AlbumUnavailable(Exception):
    pass


_PARENTHESES = re.compile(r"\s*[(\[][^)\]]*[)\]]\s*")


def normalise(title: str) -> str:
    return re.sub(r"[^\w]", "", title.casefold())


def _get(obj: dict[str, Any], name: str) -> Any:
    # The upstream mixes key casing, and Lidarr reads keys case-insensitively.
    return next((v for k, v in obj.items() if k.lower() == name), None)


def album_recordings(album: dict[str, Any]) -> AlbumRecordings:
    """The recordings an upstream `album/{id}` response's releases use, by track title.

    When releases disagree about a title's recording, most of them win. Its length is the median
    across the tracks that use it and have one.
    """
    votes: dict[str, Counter[str]] = defaultdict(Counter)
    lengths: dict[str, list[int]] = defaultdict(list)
    for release in _get(album, "releases") or []:
        for track in _get(release, "tracks") or []:
            title, recording = _get(track, "trackname"), _get(track, "recordingid")
            if not isinstance(title, str) or not isinstance(recording, str):
                continue
            votes[normalise(title)][recording] += 1
            if (duration := _get(track, "durationms")) and isinstance(duration, int):
                lengths[recording].append(duration)
    by_title = {}
    for title, counts in votes.items():
        recording = counts.most_common(1)[0][0]
        found = lengths.get(recording)
        by_title[title] = KnownRecording(
            id=recording, duration_ms=int(statistics.median(found)) if found else 0
        )
    return AlbumRecordings(
        album_id=str(_get(album, "id") or ""),
        artist_id=str(_get(album, "artistid") or ""),
        by_title=by_title,
    )


async def fetch_album_recordings(upstream: UpstreamClient, album_id: str) -> AlbumRecordings:
    """Ask the upstream metadata server for an album's releases. Never calls the source."""
    try:
        response: UpstreamResponse = await upstream.get(f"album/{album_id}", b"", None)
    except UpstreamUnavailable as exc:
        raise AlbumUnavailable(f"the metadata server is unavailable: {exc}") from exc
    if response.status_code != 200:
        raise AlbumUnavailable(
            f"the metadata server answered {response.status_code} for album {album_id}"
        )
    try:
        album = json.loads(response.content)
    except ValueError as exc:
        raise AlbumUnavailable(f"the metadata server's album {album_id} isn't JSON") from exc
    if not isinstance(album, dict):
        raise AlbumUnavailable(f"the metadata server's album {album_id} isn't an object")
    return album_recordings(album)


def _uuid(source: str, album_id: str, kind: str, medium: int, position: int) -> str:
    return str(uuid.uuid5(NAMESPACE, f"{source.lower()}:{album_id}:{kind}:{medium}-{position}"))


def _countries(country: str | None) -> list[str]:
    if not country:
        return []
    # Discogs joins regions, as in "UK & Europe".
    return [COUNTRIES.get(part.strip(), part.strip()) for part in country.split("&")]


def _date(album: SourceAlbum) -> str | None:
    if not album.year:
        return None
    parts = [f"{album.year:04d}"]
    if album.month:
        parts.append(f"{album.month:02d}")
        if album.day:
            parts.append(f"{album.day:02d}")
    return "-".join(parts)


def build_release(album: SourceAlbum, recordings: AlbumRecordings) -> ReleaseSnapshot:
    """The extra release for a source album, as ADR 0004's field table describes it."""
    label = f"{album.source} {album.album_id}"
    tracks = []
    for track in album.tracks:
        known = recordings.find(track.title)
        # The source's length, then the recording's usual one. Lidarr shows 0 as 0:00.
        borrowed = known.duration_ms if known else 0
        duration = round(track.length * 1000) if track.length else borrowed
        tracks.append(
            ReleaseTrack(
                id=_uuid(album.source, album.album_id, "track", track.medium, track.position),
                artist_id=recordings.artist_id,
                recording_id=known.id
                if known
                else _uuid(album.source, album.album_id, "recording", track.medium, track.position),
                old_recording_ids=[track.track_id] if track.track_id else [],
                track_name=track.title,
                track_number=track.number or str(track.position),
                track_position=track.position,
                duration_ms=duration,
                medium_number=track.medium,
            )
        )
    return ReleaseSnapshot(
        id=album.album_id,
        title=album.title,
        status="Official",
        disambiguation=f"{album.disambiguation}, {label}" if album.disambiguation else label,
        country=_countries(album.country),
        label=[album.label] if album.label else [],
        media=[
            ReleaseMedium(position=medium, format=album.media or "Digital Media")
            for medium in sorted({t.medium for t in album.tracks})
        ],
        release_date=_date(album),
        track_count=len(tracks),
        tracks=tracks,
    )
