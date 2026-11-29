"""Serving the built browser UI.

The UI is a single-page app built by Vite into downbeet/web/dist. FastAPI serves it at /, with any
path it doesn't know falling back to index.html so client-side routes work on reload. Routes
registered before it, such as /api, /metadata, /healthz and /docs, keep priority.
"""

from pathlib import Path, PurePosixPath

from fastapi import FastAPI
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

DIST = Path(__file__).parent / "web" / "dist"

# Paths that belong to the backend, which must 404 rather than return the app.
BACKEND_ROOTS = frozenset({"api", "metadata", "healthz", "docs", "redoc", "openapi.json"})


def _is_client_route(path: str) -> bool:
    """Whether a path the files don't have should get the app, so the router can handle it."""
    first, _, _ = path.partition("/")
    if first in BACKEND_ROOTS:
        return False
    # A missing file, such as a stale asset, is a real 404, not the app served as JavaScript.
    return "." not in PurePosixPath(path).name


class SinglePageApp(StaticFiles):
    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404 or not _is_client_route(path):
                raise
            return await super().get_response("index.html", scope)


def mount_ui(app: FastAPI, dist: Path = DIST) -> bool:
    """Serve the UI if it has been built. Returns whether it was."""
    if not (dist / "index.html").is_file():
        return False
    app.mount("/", SinglePageApp(directory=dist, html=True), name="ui")
    return True
