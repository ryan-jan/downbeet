"""Stand-ins for the beets worker, used to test the supervisor. They run in spawned processes."""

import os
import time
from collections.abc import Callable
from typing import Any


def init_ok() -> None:
    pass


def init_fails() -> None:
    raise RuntimeError("no beets config")


def echo(value: Any, *, progress: Callable[[str], None]) -> Any:
    return value


def pid(*, progress: Callable[[str], None]) -> int:
    return os.getpid()


def steps(count: int, *, progress: Callable[[str], None]) -> str:
    for n in range(count):
        progress(f"step {n + 1}")
    return "done"


def fails(*, progress: Callable[[str], None]) -> None:
    raise ValueError("bad folder")


def hangs(*, progress: Callable[[str], None]) -> None:
    progress("starting to hang")
    time.sleep(3600)


def crashes(*, progress: Callable[[str], None]) -> None:
    os._exit(3)
