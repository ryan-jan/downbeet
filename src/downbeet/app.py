"""The FastAPI application."""

from fastapi import FastAPI
from pydantic import BaseModel

from downbeet import __version__
from downbeet.settings import Settings


class Health(BaseModel):
    status: str
    version: str


def create_app(settings: Settings | None = None) -> FastAPI:
    app = FastAPI(title="Downbeet", version=__version__)
    app.state.settings = settings or Settings()

    @app.get("/healthz", tags=["meta"])
    async def healthz() -> Health:
        return Health(status="ok", version=__version__)

    return app
