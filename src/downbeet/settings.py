"""Runtime settings, read from the environment and an optional TOML file."""

import os
from enum import StrEnum
from pathlib import Path

from platformdirs import user_data_path
from pydantic import Field, HttpUrl
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

ENV_PREFIX = "DOWNBEET_"
CONFIG_FILE_ENV = f"{ENV_PREFIX}CONFIG_FILE"


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class LogFormat(StrEnum):
    JSON = "json"
    CONSOLE = "console"


class Settings(BaseSettings):
    """Downbeet's settings.

    Environment variables take precedence over the config file, which takes precedence over the
    defaults. The config file is only read when `DOWNBEET_CONFIG_FILE` points at one.
    """

    model_config = SettingsConfigDict(env_prefix=ENV_PREFIX, extra="forbid")

    host: str = Field(default="127.0.0.1", description="Address to listen on.")
    port: int = Field(default=8338, ge=1, le=65535, description="Port to listen on.")
    data_dir: Path = Field(
        default_factory=lambda: user_data_path("downbeet"),
        description="Directory for Downbeet's own state.",
    )
    log_level: LogLevel = Field(default=LogLevel.INFO, description="Minimum level to log.")
    log_format: LogFormat = Field(
        default=LogFormat.JSON, description="`json` for machines, `console` for people."
    )
    metadata_upstream_url: HttpUrl = Field(
        default=HttpUrl("https://api.lidarr.audio/api/v0.4"),
        description="Lidarr metadata server that the proxy forwards to.",
    )
    metadata_upstream_timeout: float = Field(
        default=30.0, gt=0, description="Seconds to wait for the metadata server."
    )
    metadata_inject: bool = Field(
        default=True,
        description="Add recorded IDs to metadata responses. Off makes the proxy a pure "
        "pass-through, which helps when debugging.",
    )

    @property
    def database_path(self) -> Path:
        return self.data_dir / "downbeet.db"

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources: list[PydanticBaseSettingsSource] = [init_settings, env_settings]
        config_file = os.environ.get(CONFIG_FILE_ENV)
        if config_file:
            path = Path(config_file)
            if not path.is_file():
                raise FileNotFoundError(f"{CONFIG_FILE_ENV} points at {path}, which is not a file")
            sources.append(TomlConfigSettingsSource(settings_cls, toml_file=path))
        return tuple(sources)
