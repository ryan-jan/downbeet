import json
import logging
from collections.abc import Iterator

import pytest
import structlog

from downbeet.log import configure_logging
from downbeet.settings import LogFormat, LogLevel


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers, root.level = handlers, level
    structlog.reset_defaults()


def test_json_format_writes_one_object_per_line(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(LogLevel.INFO, LogFormat.JSON)

    structlog.get_logger("downbeet.test").info("hello", album="Blue Lines")
    logging.getLogger("uvicorn.error").info("from %s", "uvicorn")

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[0]["event"] == "hello"
    assert lines[0]["album"] == "Blue Lines"
    assert lines[0]["level"] == "info"
    assert "timestamp" in lines[0]
    assert lines[1]["event"] == "from uvicorn"
    assert lines[1]["logger"] == "uvicorn.error"


def test_level_filters_lower_records(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(LogLevel.WARNING, LogFormat.JSON)

    structlog.get_logger("downbeet.test").info("quiet")
    structlog.get_logger("downbeet.test").warning("loud")

    events = [json.loads(line)["event"] for line in capsys.readouterr().out.splitlines()]
    assert events == ["loud"]


def test_credentials_in_urls_are_redacted(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(LogLevel.INFO, LogFormat.JSON)

    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/1.1" %d',
        "127.0.0.1", "POST", "/api/inbox/lidarr-webhook?secret=hunter2&x=1", 202,
    )  # fmt: skip
    structlog.get_logger("downbeet.test").info(
        "fetched", url="https://api.discogs.com/database/search?q=dummy&token=abc123"
    )

    out = capsys.readouterr().out
    assert "hunter2" not in out
    assert "abc123" not in out
    lines = [json.loads(line) for line in out.splitlines()]
    assert "secret=REDACTED&x=1" in lines[0]["event"]
    assert lines[1]["url"].endswith("token=REDACTED")
