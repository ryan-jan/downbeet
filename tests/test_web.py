from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from downbeet.web import mount_ui


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><div id=root></div>")
    (tmp_path / "assets" / "app.js").write_text("console.log('downbeet')")
    return tmp_path


@pytest.fixture
def client(dist: Path) -> TestClient:
    app = FastAPI()

    @app.get("/api/inbox")
    def inbox() -> list[str]:
        return ["an item"]

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    assert mount_ui(app, dist)
    return TestClient(app)


def test_serves_the_app_and_its_assets(client: TestClient) -> None:
    assert "id=root" in client.get("/").text
    assert client.get("/assets/app.js").text == "console.log('downbeet')"


@pytest.mark.parametrize("path", ["/inbox", "/albums/12", "/inbox?state=skipped"])
def test_client_side_routes_get_the_app(client: TestClient, path: str) -> None:
    response = client.get(path)

    assert response.status_code == 200
    assert "id=root" in response.text


def test_api_routes_keep_priority(client: TestClient) -> None:
    assert client.get("/api/inbox").json() == ["an item"]
    assert client.get("/healthz").json() == {"status": "ok"}
    assert "paths" in client.get("/openapi.json").json()


@pytest.mark.parametrize("path", ["/api/nothing", "/api", "/metadata", "/metadata/album/x"])
def test_unknown_backend_paths_are_404_not_the_app(client: TestClient, path: str) -> None:
    response = client.get(path)

    assert response.status_code == 404
    assert "id=root" not in response.text


@pytest.mark.parametrize("path", ["/assets/missing.js", "/favicon.ico", "/robots.txt"])
def test_missing_files_are_404_not_the_app(client: TestClient, path: str) -> None:
    # A stale asset path mustn't quietly get the app back as JavaScript.
    assert client.get(path).status_code == 404


def test_nothing_is_mounted_without_a_build(tmp_path: Path) -> None:
    assert mount_ui(FastAPI(), tmp_path) is False
