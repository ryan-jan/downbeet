from pathlib import Path
from typing import Any

import pytest

from downbeet import cli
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
