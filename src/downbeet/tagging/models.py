"""What the tagging worker sends back. Shared by the worker process and the API."""

from pydantic import BaseModel, Field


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


class PluginStatus(BaseModel):
    configured: list[str]
    loaded: list[str]

    @property
    def missing(self) -> list[str]:
        return sorted(set(self.configured) - set(self.loaded))
