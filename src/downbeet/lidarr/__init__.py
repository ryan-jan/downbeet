"""Talking to Lidarr through its API. Downbeet never touches Lidarr's database."""

from downbeet.lidarr.client import LidarrAuthError, LidarrClient, LidarrError, LidarrUnavailable
from downbeet.lidarr.models import (
    Album,
    AlbumRelease,
    Artist,
    Command,
    ManualImportItem,
    MetadataProviderConfig,
    Track,
    TrackFile,
)
from downbeet.lidarr.paths import PathMapper
from downbeet.lidarr.refresh import RefreshTrigger

__all__ = [
    "Album",
    "AlbumRelease",
    "Artist",
    "Command",
    "LidarrAuthError",
    "LidarrClient",
    "LidarrError",
    "LidarrUnavailable",
    "ManualImportItem",
    "MetadataProviderConfig",
    "PathMapper",
    "RefreshTrigger",
    "Track",
    "TrackFile",
]
