"""Runtime settings, read from the environment and an optional TOML file."""

import os
from datetime import timedelta
from enum import StrEnum
from ipaddress import IPv4Network, IPv6Network
from pathlib import Path

from platformdirs import user_data_path
from pydantic import Field, HttpUrl, IPvAnyNetwork, SecretStr, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

ENV_PREFIX = "DOWNBEET_"
CONFIG_FILE_ENV = f"{ENV_PREFIX}CONFIG_FILE"


def _loopback() -> list[IPv4Network | IPv6Network]:
    return [IPv4Network("127.0.0.0/8"), IPv6Network("::1/128")]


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
    metadata_port: int | None = Field(
        default=None,
        ge=1,
        le=65535,
        description="Serve Lidarr's metadata API (/metadata) on this port of its own instead of "
        "the main one, so it can be restricted to Lidarr's network. Lidarr can't sign in.",
    )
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
    lidarr_url: HttpUrl | None = Field(
        default=None,
        description="Lidarr's address, such as http://lidarr:8686. Unset leaves the Lidarr "
        "client and refresh trigger off.",
    )
    lidarr_api_key: SecretStr | None = Field(
        default=None, description="Lidarr's API key, from Settings > General in Lidarr."
    )
    lidarr_timeout: float = Field(default=30.0, gt=0, description="Seconds to wait for Lidarr.")
    refresh_debounce_seconds: float = Field(
        default=5.0,
        ge=0,
        description="How long to collect mapping changes before asking Lidarr to refresh the "
        "artists they belong to.",
    )
    beets_config_dir: Path | None = Field(
        default=None,
        description="The folder holding your beets config.yaml, as BEETSDIR would. Unset turns "
        "tagging off.",
    )
    tagging_roots: list[Path] = Field(
        default_factory=list,
        description="Folders Downbeet may tag. Defaults to the local side of the path mappings.",
    )
    tagging_preview_time_limit: float = Field(
        default=180.0, gt=0, description="Seconds a candidate search may take before it's stopped."
    )
    tagging_apply_time_limit: float = Field(
        default=600.0,
        gt=0,
        description="Seconds applying a candidate may take before it's stopped.",
    )
    watch_folders: list[Path] = Field(
        default_factory=list,
        description="Folders whose new album folders go into the inbox, for use without Lidarr.",
    )
    watch_stable_seconds: float = Field(
        default=300.0, ge=0, description="How long a folder must stay unchanged before it's added."
    )
    watch_poll_seconds: float = Field(
        default=30.0, gt=0, description="How often to look in the watched folders."
    )
    lidarr_scan_interval_minutes: float = Field(
        default=0.0,
        ge=0,
        description="How often to ask Lidarr about its unmatched files, filling the inbox and "
        "proposals. Off (0) by default, because each scan asks Lidarr about every folder of "
        "unmatched files, which is slow on a large library.",
    )
    webhook_secret: SecretStr | None = Field(
        default=None,
        description="Turns on the Lidarr webhook. Lidarr sends it as ?secret= in the URL or as the "
        "password.",
    )
    path_mappings: dict[str, str] = Field(
        default_factory=dict,
        description="Lidarr's paths and the paths Downbeet sees them at, such as "
        '{"/data/media/music": "/music"}.',
    )
    session_days: int = Field(
        default=30, ge=1, description="Days a browser stays signed in before signing in again."
    )
    cookie_secure: bool | None = Field(
        default=None,
        description="Mark the session cookie Secure. By default it is whenever the request came "
        "over HTTPS, including through a proxy that says so in X-Forwarded-Proto.",
    )
    auth_proxy_header: str | None = Field(
        default=None,
        description="Trust this request header, such as Remote-User, as the signed-in user, for a "
        "reverse proxy that does single sign-on. Off by default.",
    )
    auth_proxy_networks: list[IPvAnyNetwork] = Field(
        default_factory=_loopback,
        description="Addresses the reverse proxy connects from. The header is ignored from "
        "anywhere else, so nobody can claim to be signed in by sending it themselves.",
    )

    @model_validator(mode="after")
    def _ports_differ(self) -> "Settings":
        if self.metadata_port is not None and self.metadata_port == self.port:
            raise ValueError("metadata_port must differ from port")
        return self

    @model_validator(mode="after")
    def _lidarr_needs_a_key(self) -> "Settings":
        if self.lidarr_url is not None and self.lidarr_api_key is None:
            raise ValueError("lidarr_api_key is required when lidarr_url is set")
        return self

    @property
    def session_lifetime(self) -> timedelta:
        return timedelta(days=self.session_days)

    @property
    def database_path(self) -> Path:
        return self.data_dir / "downbeet.db"

    def lidarr_album_url(self, album_id: str | None) -> str | None:
        """The album's page in Lidarr's own UI, from its MusicBrainz release group ID."""
        if self.lidarr_url is None or not album_id:
            return None
        return f"{str(self.lidarr_url).rstrip('/')}/album/{album_id}"

    @property
    def effective_tagging_roots(self) -> list[Path]:
        if self.tagging_roots:
            return self.tagging_roots
        return [Path(local) for local in self.path_mappings.values()] + list(self.watch_folders)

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
