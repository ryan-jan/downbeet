"""Structured logging to stdout for Downbeet and the libraries it runs on."""

import logging
import re
import sys
from collections.abc import MutableMapping
from typing import Any

import structlog

from downbeet.settings import LogFormat, LogLevel

# Credentials that can turn up in URLs: the webhook secret in uvicorn's access log, or the Discogs
# token the Discogs client sends as a query parameter.
SECRET_PATTERN = re.compile(
    r"((?:token|secret|password|apikey|api_key|key)=)[^&\s\"']+", re.IGNORECASE
)


def redact_secrets(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    for name, value in event_dict.items():
        if isinstance(value, str) and "=" in value:
            event_dict[name] = SECRET_PATTERN.sub(r"\1REDACTED", value)
    return event_dict


_SHARED_PROCESSORS: list[structlog.types.Processor] = [
    structlog.contextvars.merge_contextvars,
    structlog.stdlib.add_log_level,
    structlog.stdlib.add_logger_name,
    structlog.processors.TimeStamper(fmt="iso", utc=True),
]


def configure_logging(level: LogLevel, fmt: LogFormat) -> None:
    """Send structlog and stdlib logging, uvicorn's included, through one stdout handler."""
    renderer: structlog.types.Processor = (
        structlog.processors.JSONRenderer()
        if fmt is LogFormat.JSON
        else structlog.dev.ConsoleRenderer()
    )

    structlog.configure(
        processors=[
            *_SHARED_PROCESSORS,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.StackInfoRenderer(),
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=_SHARED_PROCESSORS,
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.format_exc_info,
                redact_secrets,
                renderer,
            ],
        )
    )

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.value)

    # Uvicorn attaches its own handlers unless told otherwise. Hand its records to the root.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers = []
        uvicorn_logger.propagate = True
