"""Lidarr's metadata API, served by passing requests through to the upstream metadata server."""

from downbeet.metadata.proxy import router
from downbeet.metadata.upstream import UpstreamClient, UpstreamResponse, UpstreamUnavailable

__all__ = ["UpstreamClient", "UpstreamResponse", "UpstreamUnavailable", "router"]
