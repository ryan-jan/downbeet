"""HTTP client for Lidarr's upstream metadata server."""

from dataclasses import dataclass

import httpx
import structlog

from downbeet import __version__

log = structlog.get_logger(__name__)

# Headers worth handing back to Lidarr. Transport headers (Content-Length, Content-Encoding,
# Transfer-Encoding, Connection) describe the upstream hop, not ours, so they are left out.
FORWARDED_RESPONSE_HEADERS = (
    "content-type",
    "cache-control",
    "expires",
    "etag",
    "last-modified",
    "retry-after",
)


class UpstreamUnavailable(Exception):
    """The upstream could not be reached or did not answer in time."""


@dataclass(frozen=True)
class UpstreamResponse:
    status_code: int
    content: bytes
    headers: dict[str, str]


class UpstreamClient:
    """Forwards metadata requests to the upstream over one pooled connection set."""

    def __init__(self, base_url: str, timeout: float) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=min(timeout, 10.0)),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            # Upstream answers merged IDs with a 308. Following it here keeps every response,
            # and the IDs #6 adds to it, under Downbeet's control.
            follow_redirects=True,
        )

    async def get(self, route: str, query: bytes, user_agent: str | None) -> UpstreamResponse:
        # An empty query would still add a trailing "?", which upstream's CDN caches separately
        # and can answer with different content.
        url = httpx.URL(f"{self._base_url}/{route}", query=query or None)
        agent = f"downbeet/{__version__}"
        headers = {
            "Accept": "application/json",
            "User-Agent": f"{user_agent} {agent}" if user_agent else agent,
        }
        try:
            response = await self._client.get(url, headers=headers)
        except httpx.RequestError as exc:
            log.warning("upstream request failed", route=route, error=type(exc).__name__)
            raise UpstreamUnavailable(route) from exc

        if response.history:
            log.debug(
                "followed upstream redirect",
                route=route,
                chain=[r.status_code for r in response.history],
                final=str(response.url.path),
            )
        return UpstreamResponse(
            status_code=response.status_code,
            content=response.content,
            headers={
                name: response.headers[name]
                for name in FORWARDED_RESPONSE_HEADERS
                if name in response.headers
            },
        )

    async def aclose(self) -> None:
        await self._client.aclose()
