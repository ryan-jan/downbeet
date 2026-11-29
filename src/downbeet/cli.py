"""The `downbeet` command."""

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import structlog
import uvicorn
from starlette.status import HTTP_201_CREATED, HTTP_422_UNPROCESSABLE_CONTENT

from downbeet import __version__
from downbeet.app import create_app
from downbeet.log import configure_logging
from downbeet.settings import CONFIG_FILE_ENV, Settings

DEFAULT_URL = "http://127.0.0.1:8338"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="downbeet", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subcommands = parser.add_subparsers(dest="command", required=True)

    serve = subcommands.add_parser("serve", help="Run the web server.")
    serve.add_argument(
        "--config",
        type=Path,
        help=f"TOML config file. Same as setting {CONFIG_FILE_ENV}.",
    )

    remote = argparse.ArgumentParser(add_help=False)
    remote.add_argument(
        "--url",
        default=DEFAULT_URL,
        help=f"address of a running Downbeet (default {DEFAULT_URL})",
    )

    mappings = subcommands.add_parser(
        "mappings",
        help="List, add and delete release mappings on a running Downbeet.",
    )
    actions = mappings.add_subparsers(dest="action", required=True)

    list_ = actions.add_parser("list", parents=[remote], help="List mappings.")
    list_.add_argument("--album", dest="album_id", help="MusicBrainz release group ID")
    list_.add_argument("--artist", dest="artist_id", help="MusicBrainz artist ID")
    list_.add_argument("--release", dest="release_id", help="MusicBrainz release ID")
    list_.add_argument("--source", help="for example discogs")
    list_.add_argument("--json", action="store_true", help="print JSON")

    show = actions.add_parser("show", parents=[remote], help="Show one mapping.")
    show.add_argument("source_id")
    show.add_argument("--json", action="store_true", help="print JSON")

    add = actions.add_parser("add", parents=[remote], help="Add a mapping.")
    add.add_argument("source_id", help="the value in the file's MusicBrainz album ID tag")
    add.add_argument("--source", required=True, help="for example discogs")
    add.add_argument("--release", dest="release_id", required=True, help="Lidarr release MBID")
    add.add_argument("--album", dest="album_id", required=True, help="release group MBID")
    add.add_argument("--artist", dest="artist_id", required=True, help="artist MBID")
    add.add_argument("--origin", choices=["backfill", "ui", "manual", "proposal"], default="manual")
    add.add_argument("--replace", action="store_true", help="move an existing source ID")

    delete = actions.add_parser("delete", parents=[remote], help="Delete a mapping.")
    delete.add_argument("source_id")
    return parser


def serve(settings: Settings) -> None:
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


def _out(text: str) -> None:
    sys.stdout.write(text + "\n")


def _print_mappings(mappings: list[dict[str, Any]], as_json: bool) -> None:
    if as_json:
        _out(json.dumps(mappings, indent=2))
        return
    for m in mappings:
        _out(
            f"{m['source_id']}\t{m['source']}\trelease={m['release_id']}\t"
            f"album={m['album_id']}\tartist={m['artist_id']}\t{m['origin']}"
        )


def _err(text: str) -> None:
    sys.stderr.write(text + "\n")


def _report_error(response: httpx.Response) -> int:
    """Print the server's reason for refusing a request and return the exit code."""
    try:
        detail = response.json().get("detail", response.text)
    except ValueError:
        detail = response.text
    if isinstance(detail, list):  # FastAPI's validation errors
        for error in detail:
            field = ".".join(str(part) for part in error.get("loc", [])[1:])
            _err(f"{field}: {error.get('msg')}")
    else:
        _err(str(detail))
    return 2 if response.status_code == HTTP_422_UNPROCESSABLE_CONTENT else 1


def mappings(client: httpx.Client, args: argparse.Namespace) -> int:
    """Run a `downbeet mappings` action against the admin API and return the exit code."""
    try:
        match args.action:
            case "list":
                params = {
                    name: value
                    for name in ("album_id", "artist_id", "release_id", "source")
                    if (value := getattr(args, name)) is not None
                }
                response = client.get("/api/mappings", params=params)
                if response.is_error:
                    return _report_error(response)
                _print_mappings(response.json(), args.json)
            case "show":
                response = client.get(f"/api/mappings/{quote(args.source_id, safe='')}")
                if response.is_error:
                    return _report_error(response)
                _print_mappings([response.json()], args.json)
            case "add":
                response = client.post(
                    "/api/mappings",
                    params={"replace": "true"} if args.replace else None,
                    json={
                        "source_id": args.source_id,
                        "source": args.source,
                        "release_id": args.release_id,
                        "album_id": args.album_id,
                        "artist_id": args.artist_id,
                        "origin": args.origin,
                    },
                )
                if response.is_error:
                    return _report_error(response)
                m = response.json()
                verb = (
                    "recorded" if response.status_code == HTTP_201_CREATED else "already recorded"
                )
                _out(f"{verb}: {m['source_id']} -> release {m['release_id']}")
            case "delete":
                response = client.delete(f"/api/mappings/{quote(args.source_id, safe='')}")
                if response.is_error:
                    return _report_error(response)
                m = response.json()
                _out(f"deleted: {m['source_id']} -> release {m['release_id']}")
    except httpx.TransportError as exc:
        _err(f"can't reach Downbeet at {client.base_url}: {exc}")
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)
    if args.command == "serve":
        if args.config is not None:
            os.environ[CONFIG_FILE_ENV] = str(args.config)
        serve(Settings())
    elif args.command == "mappings":
        with httpx.Client(base_url=args.url, timeout=30) as client:
            sys.exit(mappings(client, args))
