"""Splits Lidarr's metadata API onto a port of its own, when DOWNBEET_METADATA_PORT is set.

One server listens on both ports, so the app and its state are shared. This middleware decides
which routes each port may serve. Lidarr can't sign in, so the metadata port can be restricted to
Lidarr's network while the main port, with the UI and admin API, needs signing in.
"""

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

METADATA_PREFIX = "/metadata"
SHARED_PATHS = frozenset({"/healthz"})


def _is_metadata(path: str) -> bool:
    return path == METADATA_PREFIX or path.startswith(f"{METADATA_PREFIX}/")


class PortSplit:
    def __init__(self, app: ASGIApp, metadata_port: int):
        self.app = app
        self.metadata_port = metadata_port

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            server = scope.get("server") or (None, None)
            path: str = scope["path"]
            on_metadata_port = server[1] == self.metadata_port
            allowed = (
                _is_metadata(path) or path in SHARED_PATHS
                if on_metadata_port
                else not _is_metadata(path)
            )
            if not allowed:
                await PlainTextResponse("Not Found", status_code=404)(scope, receive, send)
                return
        await self.app(scope, receive, send)
