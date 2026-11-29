"""The `downbeet` command."""

import argparse
import os
from collections.abc import Sequence
from pathlib import Path

import structlog
import uvicorn

from downbeet import __version__
from downbeet.app import create_app
from downbeet.log import configure_logging
from downbeet.settings import CONFIG_FILE_ENV, Settings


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


def main(argv: Sequence[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)
    if args.command == "serve":
        if args.config is not None:
            os.environ[CONFIG_FILE_ENV] = str(args.config)
        serve(Settings())
