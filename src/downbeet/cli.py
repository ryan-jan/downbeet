"""The `downbeet` command."""

import json
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import quote

import click
import httpx
import structlog
import uvicorn
from starlette.status import (
    HTTP_201_CREATED,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from downbeet import __version__
from downbeet.app import create_app
from downbeet.log import configure_logging
from downbeet.settings import CONFIG_FILE_ENV, Settings

DEFAULT_URL = "http://127.0.0.1:8338"
ORIGINS = ("backfill", "ui", "manual", "proposal")

F = TypeVar("F", bound=Callable[..., Any])


@click.group()
@click.version_option(__version__, prog_name="downbeet")
def main() -> None:
    """Downbeet, a web UI for tagging music with beets."""


@main.command()
@click.option(
    "--config",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help=f"TOML config file. Same as setting {CONFIG_FILE_ENV}.",
)
def serve(config: Path | None) -> None:
    """Run the web server."""
    if config is not None:
        os.environ[CONFIG_FILE_ENV] = str(config)
    settings = Settings()
    configure_logging(settings.log_level, settings.log_format)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    structlog.get_logger(__name__).info(
        "starting", version=__version__, host=settings.host, port=settings.port
    )
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_config=None,
        log_level=settings.log_level.value.lower(),
    )


@main.group()
def mappings() -> None:
    """List, add and delete release mappings on a running Downbeet.

    These commands call Downbeet's admin API. They never open the database.
    """


def _url_option(func: F) -> F:
    return click.option(
        "--url",
        default=DEFAULT_URL,
        show_default=True,
        help="Address of a running Downbeet.",
    )(func)


@contextmanager
def _api(url: str) -> Iterator[httpx.Client]:
    """A client for the admin API. Tests put their own in the context object instead."""
    ctx = click.get_current_context()
    if isinstance(ctx.obj, httpx.Client):
        yield ctx.obj
        return
    with httpx.Client(base_url=url, timeout=30) as client:
        try:
            yield client
        except httpx.TransportError as exc:
            raise click.ClickException(f"can't reach Downbeet at {url}: {exc}") from exc


def _fail(response: httpx.Response) -> None:
    """Print the server's reason for refusing a request and exit."""
    try:
        detail = response.json().get("detail", response.text)
    except ValueError:
        detail = response.text
    if isinstance(detail, list):  # FastAPI's validation errors
        for error in detail:
            field = ".".join(str(part) for part in error.get("loc", [])[1:])
            click.echo(f"{field}: {error.get('msg')}", err=True)
    else:
        click.echo(str(detail), err=True)
    raise SystemExit(2 if response.status_code == HTTP_422_UNPROCESSABLE_CONTENT else 1)


def _checked(response: httpx.Response) -> Any:
    if response.is_error:
        _fail(response)
    return response.json()


def _print(found: list[dict[str, Any]], as_json: bool) -> None:
    if as_json:
        click.echo(json.dumps(found, indent=2))
        return
    for m in found:
        click.echo(
            f"{m['source_id']}\t{m['source']}\trelease={m['release_id']}\t"
            f"album={m['album_id']}\tartist={m['artist_id']}\t{m['origin']}"
        )


def _path(source_id: str) -> str:
    return f"/api/mappings/{quote(source_id, safe='')}"


@mappings.command("list")
@click.option("--album", "album_id", help="MusicBrainz release group ID.")
@click.option("--artist", "artist_id", help="MusicBrainz artist ID.")
@click.option("--release", "release_id", help="MusicBrainz release ID.")
@click.option("--source", help="For example discogs.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON.")
@_url_option
def list_mappings(url: str, as_json: bool, **filters: str | None) -> None:
    """List mappings."""
    params = {name: value for name, value in filters.items() if value is not None}
    with _api(url) as api:
        _print(_checked(api.get("/api/mappings", params=params)), as_json)


@mappings.command("show")
@click.argument("source_id")
@click.option("--json", "as_json", is_flag=True, help="Print JSON.")
@_url_option
def show_mapping(url: str, source_id: str, as_json: bool) -> None:
    """Show one mapping."""
    with _api(url) as api:
        _print([_checked(api.get(_path(source_id)))], as_json)


@mappings.command("add")
@click.argument("source_id")
@click.option("--source", required=True, help="For example discogs.")
@click.option("--release", "release_id", required=True, help="Lidarr release MBID.")
@click.option("--album", "album_id", required=True, help="Release group MBID.")
@click.option("--artist", "artist_id", required=True, help="Artist MBID.")
@click.option("--origin", type=click.Choice(ORIGINS), default="manual", show_default=True)
@click.option("--replace", is_flag=True, help="Move an existing source ID.")
@_url_option
def add_mapping(url: str, replace: bool, **fields: str) -> None:
    """Add a mapping. SOURCE_ID is the value in the file's MusicBrainz album ID tag."""
    with _api(url) as api:
        response = api.post(
            "/api/mappings", params={"replace": "true"} if replace else None, json=fields
        )
        m = _checked(response)
    verb = "recorded" if response.status_code == HTTP_201_CREATED else "already recorded"
    click.echo(f"{verb}: {m['source_id']} -> release {m['release_id']}")


@mappings.command("delete")
@click.argument("source_id")
@_url_option
def delete_mapping(url: str, source_id: str) -> None:
    """Delete a mapping."""
    with _api(url) as api:
        m = _checked(api.delete(_path(source_id)))
    click.echo(f"deleted: {m['source_id']} -> release {m['release_id']}")


@main.command()
@click.option("--dry-run", is_flag=True, help="Report what would be recorded, record nothing.")
@click.option("--json", "as_json", is_flag=True, help="Print the final report as JSON.")
@click.option("--poll", default=1.0, show_default=True, help="Seconds between progress checks.")
@_url_option
def backfill(url: str, dry_run: bool, as_json: bool, poll: float) -> None:
    """Record the release tags of files Lidarr has already matched.

    Runs inside Downbeet, which reads the files and asks Lidarr. Files are never written.
    """
    with _api(url) as api:
        response = api.post("/api/backfill", params={"dry_run": "true"} if dry_run else None)
        if response.status_code == HTTP_409_CONFLICT:
            click.echo("A backfill is already running. Following it.", err=True)
        else:
            _checked(response)

        last = None
        while True:
            report = _checked(api.get("/api/backfill"))
            progress = (report["albums_seen"], report["albums_total"])
            if progress != last:
                click.echo(f"{progress[0]}/{progress[1]} albums", err=True)
                last = progress
            if report["state"] != "running":
                break
            time.sleep(poll)

    if as_json:
        click.echo(json.dumps(report, indent=2))
    else:
        for r in report["results"]:
            line = f"{r['outcome']}\t{r['artist']} - {r['album']}"
            if r.get("source_id"):
                line += f"\t{r['source_id']}"
            if r.get("reason"):
                line += f"\t{r['reason']}"
            click.echo(line)
        counts = ", ".join(f"{name} {n}" for name, n in report["counts"].items() if n)
        mode = "dry run" if report["dry_run"] else "backfill"
        summary = f"{mode} {report['state']}: {report['albums_seen']} albums"
        click.echo(f"{summary}. {counts}" if counts else summary)
    if report["state"] == "failed":
        raise click.ClickException(report.get("error") or "backfill failed")
