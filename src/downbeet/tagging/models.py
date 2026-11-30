"""What the tagging worker sends back. Shared by the worker process and the API."""

from enum import StrEnum

from pydantic import BaseModel, Field

from downbeet.store.extra_releases import ReleaseSnapshot


class FileTags(BaseModel):
    """A file's current tags, before anything is applied."""

    file: str
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    track: int | None = None
    disc: int | None = None
    length: float | None = None
    mb_albumid: str | None = None


class TrackChange(BaseModel):
    """One file against the candidate track it would become."""

    file: str
    current_title: str | None
    current_track: int | None
    new_title: str
    new_track: int | None
    new_disc: int | None
    file_length: float | None
    track_length: float | None


class Candidate(BaseModel):
    source: str
    album_id: str
    artist: str
    album: str
    year: int | None = None
    label: str | None = None
    catalognum: str | None = None
    country: str | None = None
    media: str | None = None
    mediums: int | None = None
    albumdisambig: str | None = None
    artwork_url: str | None = None
    distance: float
    penalties: dict[str, float] = Field(default_factory=dict)
    tracks: list[TrackChange] = Field(default_factory=list)
    unmatched_files: list[str] = Field(default_factory=list)
    missing_tracks: list[str] = Field(default_factory=list)


class PreviewResult(BaseModel):
    folder: str
    files: list[FileTags]
    recommendation: str
    candidates: list[Candidate]


class ApplyResult(BaseModel):
    folder: str
    source: str
    album_id: str
    album: str
    albumartist: str
    mb_albumid: str
    genres: list[str] = Field(default_factory=list)
    artpath: str | None = None
    new_files: list[str] = Field(default_factory=list)
    # The MusicBrainz IDs the files ended up with, when they're real MusicBrainz IDs (ADR 0002).
    musicbrainz_release_id: str | None = None
    musicbrainz_release_group_id: str | None = None
    musicbrainz_artist_id: str | None = None
    # The ID beets wrote into the MusicBrainz album ID tag, which is what a bridge mapping records.
    source_album_id: str | None = None
    # The tag that keeps the other source's release ID once MusicBrainz IDs replace it, such as
    # DISCOGS_RELEASE_ID.
    source_release_tag: str | None = None
    # With no MusicBrainz equivalent, the release to add to Lidarr as its own (ADR 0004), built
    # from the same source data the files were tagged from.
    extra_release: ReleaseSnapshot | None = None


class MatchHow(StrEnum):
    LINK = "link"
    BARCODE = "barcode"
    CATALOGUE_NUMBER = "catalogue_number"
    LIDARR = "lidarr"


class MusicBrainzRelease(BaseModel):
    """A MusicBrainz release that may be the same pressing as another source's release."""

    id: str
    title: str = ""
    artist: str = ""
    date: str | None = None
    country: str | None = None
    label: str | None = None
    catalognum: str | None = None
    barcode: str | None = None
    media: str | None = None
    track_count: int | None = None
    release_group_id: str | None = None
    how: MatchHow
    in_lidarr: bool = False
    selected_in_lidarr: bool = False


class LidarrAlbum(BaseModel):
    """The Lidarr album a match belongs to, so the user can pick any of its releases."""

    lidarr_album_id: int
    album_id: str
    title: str
    artist: str = ""
    releases: list[MusicBrainzRelease] = Field(default_factory=list)


class MatchResult(BaseModel):
    source: str
    album_id: str
    matches: list[MusicBrainzRelease] = Field(default_factory=list)
    lidarr_album: LidarrAlbum | None = None
    # Set when Lidarr couldn't be asked, so the matches lack its view.
    lidarr_error: str | None = None


class PluginStatus(BaseModel):
    configured: list[str]
    loaded: list[str]

    @property
    def missing(self) -> list[str]:
        return sorted(set(self.configured) - set(self.loaded))
