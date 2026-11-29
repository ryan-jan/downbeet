"""Talking to Lidarr through its API. Downbeet never touches Lidarr's database."""

from downbeet.lidarr.client import LidarrAuthError, LidarrClient, LidarrError, LidarrUnavailable
from downbeet.lidarr.models import (
    Album,
    AlbumRelease,
    Artist,
    Command,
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
    "MetadataProviderConfig",
    "PathMapper",
    "RefreshTrigger",
    "Track",
    "TrackFile",
]
