import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from downbeet import cli
from downbeet.app import create_app
from downbeet.settings import CONFIG_FILE_ENV, Settings


def test_serve_runs_uvicorn_with_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr("uvicorn.run", lambda app, **kwargs: calls.append(kwargs))
    monkeypatch.setattr(cli, "configure_logging", lambda *_: None)
    config = tmp_path / "downbeet.toml"
    config.write_text(f'port = 9300\ndata_dir = "{tmp_path / "data"}"\n')

    # --config sets this variable, so make sure monkeypatch removes it afterwards.
    monkeypatch.delenv(CONFIG_FILE_ENV, raising=False)

    cli.main(["serve", "--config", str(config)])

    assert calls[0]["port"] == 9300
    assert calls[0]["host"] == Settings.model_fields["host"].default
    assert (tmp_path / "data").is_dir()


def test_requires_a_subcommand() -> None:
    with pytest.raises(SystemExit):
        cli.main([])


ADD_ARGS = (
    "--source", "discogs",
    "--release", "e9a123bd-711f-4e19-a06f-5aff5330daa8",
    "--album", "48140466-cff6-3222-bd55-63c27e43190d",
    "--artist", "8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11",
)  # fmt: skip
AUSTRALIA = "00163fb1-5ab7-4fec-b0dd-a915e2722340"


class TestMappingsCommand:
    """The CLI against the real admin API, through FastAPI's synchronous test client."""

    @pytest.fixture
    def api(self, tmp_path: Path) -> Iterator[TestClient]:
        with TestClient(create_app(Settings(data_dir=tmp_path / "data"))) as client:
            yield client

    @staticmethod
    def run(api: TestClient, *argv: str) -> int:
        args = cli._build_parser().parse_args(["mappings", *argv])
        return cli.mappings(api, args)

    def test_add_list_show_delete(
        self, api: TestClient, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert self.run(api, "add", "3064618", *ADD_ARGS) == 0
        assert self.run(api, "add", "3064618", *ADD_ARGS) == 0
        out = capsys.readouterr().out
        assert "recorded: 3064618" in out
        assert "already recorded: 3064618" in out

        assert self.run(api, "list", "--json") == 0
        assert [m["source_id"] for m in json.loads(capsys.readouterr().out)] == ["3064618"]

        assert self.run(api, "show", "3064618") == 0
        assert self.run(api, "delete", "3064618") == 0
        assert self.run(api, "show", "3064618") == 1

    def test_conflict_needs_replace(
        self, api: TestClient, capsys: pytest.CaptureFixture[str]
    ) -> None:
        self.run(api, "add", "3064618", *ADD_ARGS)
        moved = [*ADD_ARGS]
        moved[3] = AUSTRALIA

        assert self.run(api, "add", "3064618", *moved) == 1
        assert "already maps" in capsys.readouterr().err
        assert self.run(api, "add", "3064618", *moved, "--replace") == 0

    def test_invalid_input_exits_2_with_the_field(
        self, api: TestClient, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert self.run(api, "add", '30"64', *ADD_ARGS) == 2
        assert "source_id" in capsys.readouterr().err

    def test_source_ids_with_slashes(self, api: TestClient) -> None:
        source_id = "https://artist.bandcamp.com/album/dummy"
        args = ["--source", "bandcamp", *ADD_ARGS[2:]]

        assert self.run(api, "add", source_id, *args) == 0
        assert self.run(api, "show", source_id) == 0
        assert self.run(api, "delete", source_id) == 0

    def test_unreachable_server_exits_1(self, capsys: pytest.CaptureFixture[str]) -> None:
        args = cli._build_parser().parse_args(["mappings", "list"])
        transport = httpx.MockTransport(
            lambda request: (_ for _ in ()).throw(httpx.ConnectError("refused"))
        )
        with httpx.Client(base_url="http://127.0.0.1:1", transport=transport) as client:
            assert cli.mappings(client, args) == 1
        assert "can't reach Downbeet" in capsys.readouterr().err

    def test_url_flag_defaults_to_local_server(self) -> None:
        args = cli._build_parser().parse_args(["mappings", "list"])
        assert args.url == "http://127.0.0.1:8338"
