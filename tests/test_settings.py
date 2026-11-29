from pathlib import Path

import pytest
from pydantic import ValidationError

from downbeet.settings import CONFIG_FILE_ENV, LogFormat, LogLevel, Settings


def test_defaults() -> None:
    settings = Settings()

    assert settings.host == "127.0.0.1"
    assert settings.port == 8338
    assert settings.log_level is LogLevel.INFO
    assert settings.log_format is LogFormat.JSON


def test_reads_prefixed_environment_variables(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DOWNBEET_HOST", "0.0.0.0")  # noqa: S104
    monkeypatch.setenv("DOWNBEET_PORT", "9000")
    monkeypatch.setenv("DOWNBEET_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DOWNBEET_LOG_LEVEL", "DEBUG")

    settings = Settings()

    assert settings.host == "0.0.0.0"  # noqa: S104
    assert settings.port == 9000
    assert settings.data_dir == tmp_path
    assert settings.log_level is LogLevel.DEBUG


def test_reads_config_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = tmp_path / "downbeet.toml"
    config.write_text('port = 9100\nlog_format = "console"\n')
    monkeypatch.setenv(CONFIG_FILE_ENV, str(config))

    settings = Settings()

    assert settings.port == 9100
    assert settings.log_format is LogFormat.CONSOLE


def test_environment_overrides_config_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = tmp_path / "downbeet.toml"
    config.write_text("port = 9100\n")
    monkeypatch.setenv(CONFIG_FILE_ENV, str(config))
    monkeypatch.setenv("DOWNBEET_PORT", "9200")

    assert Settings().port == 9200


def test_rejects_unknown_keys_in_config_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = tmp_path / "downbeet.toml"
    config.write_text("prot = 9100\n")
    monkeypatch.setenv(CONFIG_FILE_ENV, str(config))

    with pytest.raises(ValidationError):
        Settings()


def test_missing_config_file_is_an_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(CONFIG_FILE_ENV, str(tmp_path / "missing.toml"))

    with pytest.raises(FileNotFoundError):
        Settings()


def test_rejects_out_of_range_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOWNBEET_PORT", "70000")

    with pytest.raises(ValidationError):
        Settings()
