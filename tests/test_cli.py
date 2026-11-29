import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from click.testing import CliRunner, Result
from fastapi.testclient import TestClient
from signing_in import sign_in

from downbeet import cli
from downbeet.app import create_app
from downbeet.settings import CONFIG_FILE_ENV, Settings

ADD_ARGS = (
    "--source", "discogs",
    "--release", "e9a123bd-711f-4e19-a06f-5aff5330daa8",
    "--album", "48140466-cff6-3222-bd55-63c27e43190d",
    "--artist", "8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11",
)  # fmt: skip
AUSTRALIA = "00163fb1-5ab7-4fec-b0dd-a915e2722340"


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """What `serve` would have run, without binding sockets or starting a server."""
    runs: list[dict[str, Any]] = []
    monkeypatch.setattr(uvicorn.Config, "bind_socket", lambda config: ("socket", config.port))
    monkeypatch.setattr(
        uvicorn.Server,
        "run",
        lambda server, sockets=None: runs.append({"config": server.config, "sockets": sockets}),
    )
    monkeypatch.setattr(cli, "configure_logging", lambda *_: None)
    # --config sets this variable, so make sure monkeypatch removes it afterwards.
    monkeypatch.delenv(CONFIG_FILE_ENV, raising=False)
    return runs


def test_serve_runs_uvicorn_with_settings(served: list[dict[str, Any]], tmp_path: Path) -> None:
    config = tmp_path / "downbeet.toml"
    config.write_text(f'port = 9300\ndata_dir = "{tmp_path / "data"}"\n')

    result = CliRunner().invoke(cli.main, ["serve", "--config", str(config)])

    assert result.exit_code == 0, result.output
    [run] = served
    assert run["config"].host == Settings.model_fields["host"].default
    assert run["sockets"] == [("socket", 9300)]
    assert (tmp_path / "data").is_dir()


def test_serve_listens_on_the_metadata_port_too(
    served: list[dict[str, Any]], tmp_path: Path
) -> None:
    config = tmp_path / "downbeet.toml"
    config.write_text(f'port = 9300\nmetadata_port = 9301\ndata_dir = "{tmp_path / "data"}"\n')

    result = CliRunner().invoke(cli.main, ["serve", "--config", str(config)])

    assert result.exit_code == 0, result.output
    # One server, so the app and its lifespan are shared between the two ports.
    [run] = served
    assert run["sockets"] == [("socket", 9300), ("socket", 9301)]


def test_serve_rejects_a_missing_config_file(tmp_path: Path) -> None:
    result = CliRunner().invoke(cli.main, ["serve", "--config", str(tmp_path / "nope.toml")])

    assert result.exit_code == 2
    assert "does not exist" in result.stderr


def test_without_a_subcommand_shows_usage() -> None:
    result = CliRunner().invoke(cli.main, [])

    assert result.exit_code == 2
    assert "serve" in result.output


class TestMappingsCommand:
    """The CLI against the real admin API, through FastAPI's synchronous test client."""

    @pytest.fixture
    def api(self, tmp_path: Path) -> Iterator[TestClient]:
        app = create_app(Settings(data_dir=tmp_path / "data"))
        with TestClient(app) as client:
            yield sign_in(app, client)

    @staticmethod
    def run(api: TestClient, *argv: str) -> Result:
        return CliRunner().invoke(cli.main, ["mappings", *argv], obj=api)

    def test_add_list_show_delete(self, api: TestClient) -> None:
        assert "recorded: 3064618" in self.run(api, "add", "3064618", *ADD_ARGS).stdout
        assert "already recorded" in self.run(api, "add", "3064618", *ADD_ARGS).stdout

        listed = self.run(api, "list", "--json")
        assert [m["source_id"] for m in json.loads(listed.stdout)] == ["3064618"]

        assert self.run(api, "show", "3064618").exit_code == 0
        assert self.run(api, "delete", "3064618").exit_code == 0
        missing = self.run(api, "show", "3064618")
        assert missing.exit_code == 1
        assert "no mapping" in missing.stderr

    def test_conflict_needs_replace(self, api: TestClient) -> None:
        self.run(api, "add", "3064618", *ADD_ARGS)
        moved = [*ADD_ARGS]
        moved[3] = AUSTRALIA

        conflict = self.run(api, "add", "3064618", *moved)
        assert conflict.exit_code == 1
        assert "already maps" in conflict.stderr
        assert self.run(api, "add", "3064618", *moved, "--replace").exit_code == 0

    def test_invalid_input_exits_2_with_the_field(self, api: TestClient) -> None:
        result = self.run(api, "add", '30"64', *ADD_ARGS)

        assert result.exit_code == 2
        assert "source_id" in result.stderr

    def test_source_ids_with_slashes(self, api: TestClient) -> None:
        source_id = "https://artist.bandcamp.com/album/dummy"
        args = ["--source", "bandcamp", *ADD_ARGS[2:]]

        assert self.run(api, "add", source_id, *args).exit_code == 0
        assert self.run(api, "show", source_id).exit_code == 0
        assert self.run(api, "delete", source_id).exit_code == 0

    def test_list_filters(self, api: TestClient) -> None:
        self.run(api, "add", "3064618", *ADD_ARGS)

        assert self.run(api, "list", "--source", "deezer").stdout == ""
        assert "3064618" in self.run(api, "list", "--source", "discogs").stdout

    def test_unreachable_server_exits_1(self) -> None:
        result = CliRunner().invoke(cli.main, ["mappings", "list", "--url", "http://127.0.0.1:9"])

        assert result.exit_code == 1
        assert "can't reach Downbeet" in result.stderr


def test_openapi_prints_the_schema() -> None:
    result = CliRunner().invoke(cli.main, ["openapi"])

    assert result.exit_code == 0, result.output
    schema = json.loads(result.stdout)
    assert "/api/inbox" in schema["paths"]
    assert "/api/tagging/jobs/{job_id}/events" in schema["paths"]
    # A release bumping the version mustn't change the committed copy the UI's types come from.
    assert schema["info"]["version"] == "unversioned"
