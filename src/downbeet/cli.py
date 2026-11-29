"""The `downbeet` command."""

import json
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol, TypeVar, cast
from urllib.parse import quote

import click
import httpx
import structlog
import uvicorn
from starlette.status import (
    HTTP_201_CREATED,
    HTTP_401_UNAUTHORIZED,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from downbeet import __version__
from downbeet.app import create_app
from downbeet.log import configure_logging
from downbeet.settings import CONFIG_FILE_ENV, Settings

DEFAULT_URL = "http://127.0.0.1:8338"
# An API token from the UI's settings page. The admin API needs one (#15).
TOKEN_ENV = "DOWNBEET_TOKEN"  # noqa: S105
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
        "starting",
        version=__version__,
        host=settings.host,
        port=settings.port,
        metadata_port=settings.metadata_port,
    )

    def uvicorn_config(port: int) -> uvicorn.Config:
        return uvicorn.Config(
            app,
            host=settings.host,
            port=port,
            log_config=None,
            log_level=settings.log_level.value.lower(),
        )

    app = create_app(settings)
    main_config = uvicorn_config(settings.port)
    # One server on both ports, so the app starts once. PortSplit decides what each port serves.
    sockets = [main_config.bind_socket()]
    if settings.metadata_port is not None:
        sockets.append(uvicorn_config(settings.metadata_port).bind_socket())
    uvicorn.Server(main_config).run(sockets=sockets)


@main.command()
def openapi() -> None:
    """Print the API's OpenAPI schema, which the UI's types are generated from."""
    app = create_app(Settings())
    schema = app.openapi()
    # The committed copy must not change when a release bumps the version, or CI's drift check
    # fails on the next push. The live /openapi.json keeps the real version.
    schema["info"]["version"] = "unversioned"
    click.echo(json.dumps(schema, indent=2, sort_keys=True))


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


class ApiResponse(Protocol):
    status_code: int
    text: str

    @property
    def is_error(self) -> bool: ...
    def json(self) -> Any: ...


class ApiClient(Protocol):
    """What the commands need from an HTTP client. Tests pass FastAPI's TestClient instead."""

    def get(self, url: str, **kwargs: Any) -> ApiResponse: ...
    def post(self, url: str, **kwargs: Any) -> ApiResponse: ...
    def delete(self, url: str, **kwargs: Any) -> ApiResponse: ...


@contextmanager
def _api(url: str) -> Iterator[ApiClient]:
    """A client for the admin API, or the one a test put in the context object."""
    ctx = click.get_current_context()
    if ctx.obj is not None:
        yield ctx.obj
        return
    token = os.environ.get(TOKEN_ENV, "").strip()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    with httpx.Client(base_url=url, timeout=30, headers=headers) as client:
        try:
            # httpx's keyword-only parameters don't match the protocol's **kwargs for mypy.
            yield cast(ApiClient, client)
        except httpx.TransportError as exc:
            raise click.ClickException(f"can't reach Downbeet at {url}: {exc}") from exc


def _fail(response: ApiResponse) -> None:
    """Print the server's reason for refusing a request and exit."""
    if response.status_code == HTTP_401_UNAUTHORIZED:
        click.echo(
            "Downbeet needs an API token. Create one under Settings in the UI and set "
            f"{TOKEN_ENV}.",
            err=True,
        )
        raise SystemExit(1)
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


def _checked(response: ApiResponse) -> Any:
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

        report = _follow(api, "/api/backfill", poll, "albums_total", "albums_seen")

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


def _follow(api: ApiClient, path: str, poll: float, total: str, seen: str) -> Any:
    """Poll a job's report until it stops running, printing progress to stderr."""
    last = None
    while True:
        report = _checked(api.get(path))
        progress = (report[seen], report[total])
        if progress != last:
            click.echo(f"{progress[0]}/{progress[1]}", err=True)
            last = progress
        if report["state"] != "running":
            return report
        time.sleep(poll)


@main.command()
@click.option("--json", "as_json", is_flag=True, help="Print the final report as JSON.")
@click.option("--poll", default=1.0, show_default=True, help="Seconds between progress checks.")
@_url_option
def propose(url: str, as_json: bool, poll: float) -> None:
    """Suggest mappings for albums Lidarr hasn't matched, for review.

    Asks Lidarr what it would import from each folder of unmapped files. Nothing is recorded or
    imported. Review the results with `downbeet proposals list`.
    """
    with _api(url) as api:
        response = api.post("/api/proposals/scan")
        if response.status_code == HTTP_409_CONFLICT:
            click.echo("A scan is already running. Following it.", err=True)
        else:
            _checked(response)
        report = _follow(api, "/api/proposals/scan", poll, "folders_total", "folders_seen")

    if as_json:
        click.echo(json.dumps(report, indent=2))
    else:
        for r in report["results"]:
            line = f"{r['outcome']}\t{r['folder']}"
            if r.get("proposal_id"):
                line += f"\t#{r['proposal_id']} {r['source_id']} -> {r['album']}"
            if r.get("reason"):
                line += f"\t{r['reason']}"
            click.echo(line)
        counts = ", ".join(f"{name} {n}" for name, n in report["counts"].items() if n)
        summary = f"scan {report['state']}: {report['folders_seen']} folders"
        click.echo(f"{summary}. {counts}" if counts else summary)
    if report["state"] == "failed":
        raise click.ClickException(report.get("error") or "scan failed")


@main.group()
def proposals() -> None:
    """Review the mappings `downbeet propose` suggested."""


def _print_proposals(found: list[dict[str, Any]], as_json: bool) -> None:
    if as_json:
        click.echo(json.dumps(found, indent=2))
        return
    for p in found:
        score = f"{p['score']}%" if p["score"] is not None else "?"
        click.echo(
            f"#{p['id']}\t{p['status']}\t{p['source_id']} -> release {p['release_id']}\t"
            f"{p['artist_name']} - {p['album_title']}\t{p['file_count']} files, {score} "
            f"[{p['reasons']}]\t{p['folder']}"
        )


@proposals.command("list")
@click.option(
    "--status",
    type=click.Choice(["pending", "accepted", "rejected", "all"]),
    default="pending",
    show_default=True,
)
@click.option("--json", "as_json", is_flag=True, help="Print JSON.")
@_url_option
def list_proposals(url: str, status: str, as_json: bool) -> None:
    """List proposals."""
    with _api(url) as api:
        _print_proposals(_checked(api.get("/api/proposals", params={"status": status})), as_json)


def _decide_many(url: str, ids: tuple[int, ...], all_: bool, verb: str) -> None:
    if bool(ids) == all_:
        raise click.UsageError("give proposal IDs or --all, not both or neither")
    with _api(url) as api:
        decisions = _checked(
            api.post(f"/api/proposals/{verb}", json={"ids": list(ids), "all": all_})
        )
    failed = False
    for d in decisions:
        if d["ok"]:
            p = d["proposal"]
            click.echo(f"#{d['id']} {p['status']}: {p['source_id']} -> release {p['release_id']}")
        else:
            failed = True
            click.echo(f"#{d['id']} not changed: {d['detail']}", err=True)
    if not decisions:
        click.echo("no pending proposals", err=True)
    if failed:
        raise SystemExit(1)


@proposals.command("accept")
@click.argument("ids", nargs=-1, type=int)
@click.option("--all", "all_", is_flag=True, help="Accept every pending proposal.")
@_url_option
def accept_proposals(url: str, ids: tuple[int, ...], all_: bool) -> None:
    """Accept proposals, recording their mappings and refreshing their artists in Lidarr."""
    _decide_many(url, ids, all_, "accept")


@proposals.command("reject")
@click.argument("ids", nargs=-1, type=int)
@click.option("--all", "all_", is_flag=True, help="Reject every pending proposal.")
@_url_option
def reject_proposals(url: str, ids: tuple[int, ...], all_: bool) -> None:
    """Reject proposals. A rejected proposal is never suggested again."""
    _decide_many(url, ids, all_, "reject")
