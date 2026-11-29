"""The parts of Lidarr's v1 API resources that Downbeet uses. Other fields are ignored."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class LidarrModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")


class Artist(LidarrModel):
    id: int
    foreign_artist_id: str
    artist_name: str
    path: str | None = None
    monitored: bool = False


class AlbumRelease(LidarrModel):
    id: int
    foreign_release_id: str
    title: str = ""
    monitored: bool = False
    track_count: int = 0
    country: list[str] = Field(default_factory=list)


class AlbumStatistics(LidarrModel):
    track_file_count: int = 0
    track_count: int = 0
    total_track_count: int = 0


class Album(LidarrModel):
    id: int
    title: str
    foreign_album_id: str
    artist_id: int
    monitored: bool = False
    releases: list[AlbumRelease] = Field(default_factory=list)
    statistics: AlbumStatistics | None = None

    @property
    def selected_release(self) -> AlbumRelease | None:
        """The release Lidarr matches files against. After an import it's the one they matched."""
        return next((r for r in self.releases if r.monitored), None)


class TrackFile(LidarrModel):
    id: int
    path: str
    album_id: int = 0
    artist_id: int = 0
    size: int = 0


class Track(LidarrModel):
    id: int
    album_id: int
    track_file_id: int = 0
    has_file: bool = False
    title: str = ""
    track_number: str = ""
    medium_number: int = 0
    foreign_track_id: str | None = None
    foreign_recording_id: str | None = None


class Command(LidarrModel):
    id: int
    name: str
    status: str
    message: str | None = None
    body: dict[str, Any] = Field(default_factory=dict)

    @property
    def finished(self) -> bool:
        return self.status in {"completed", "failed", "aborted", "cancelled", "orphaned"}


class MetadataProviderConfig(LidarrModel):
    id: int
    metadata_source: str = ""
