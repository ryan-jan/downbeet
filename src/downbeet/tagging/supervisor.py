"""Runs functions in one worker process and replaces the process when it dies or hangs.

beets keeps global state, and a plugin can block or crash. Running it in a separate process keeps
the API and the metadata proxy responsive whatever beets does. `ProcessPoolExecutor` can't cancel a
hung task and stays broken after a crash, so this does the small amount of supervision needed
itself. Calls run one at a time.
"""

import asyncio
import contextlib
import multiprocessing
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from multiprocessing.connection import Connection
from typing import Any

import structlog

from downbeet.log import configure_logging
from downbeet.settings import LogFormat, LogLevel

log = structlog.get_logger(__name__)

POLL_SECONDS = 0.2
KILL_GRACE_SECONDS = 3.0


class WorkerState(StrEnum):
    STOPPED = "stopped"
    STARTING = "starting"
    READY = "ready"
    FAILED = "failed"


class WorkerError(Exception):
    """A call couldn't complete. The message is fit to show a user."""


class WorkerUnavailable(WorkerError):
    pass


class WorkerTimeout(WorkerError):
    pass


class WorkerCrashed(WorkerError):
    pass


@dataclass(frozen=True)
class WorkerInit:
    """How the child sets itself up before serving calls."""

    function: Callable[..., None]
    args: tuple[Any, ...] = ()
    log_level: LogLevel = LogLevel.INFO
    log_format: LogFormat = LogFormat.JSON


def _serve(conn: Connection, init: WorkerInit) -> None:
    """The child process: set up, then answer calls until the pipe closes."""
    configure_logging(init.log_level, init.log_format)
    try:
        init.function(*init.args)
    except Exception as exc:
        conn.send(("init_failed", f"{type(exc).__name__}: {exc}"))
        return
    conn.send(("ready", None))

    def progress(message: str) -> None:
        conn.send(("progress", message))

    while True:
        try:
            function, args, kwargs = conn.recv()
        except EOFError:
            return
        try:
            result = function(*args, progress=progress, **kwargs)
        except Exception as exc:
            structlog.get_logger("downbeet.tagging.worker").warning(
                "worker call failed", error=str(exc), traceback=traceback.format_exc()
            )
            conn.send(("error", f"{exc}" if str(exc) else type(exc).__name__))
        else:
            conn.send(("ok", result))


class WorkerSupervisor:
    def __init__(self, init: WorkerInit):
        self._init = init
        self._context = multiprocessing.get_context("spawn")
        self._process: Any = None
        self._conn: Connection | None = None
        self._lock = asyncio.Lock()
        self.state = WorkerState.STOPPED
        self.error: str | None = None
        self.restarts = 0

    async def start(self) -> None:
        """Start the worker and wait for it to finish setting up."""
        async with self._lock:
            await self._spawn()

    async def stop(self) -> None:
        async with self._lock:
            await self._kill()
            self.state = WorkerState.STOPPED

    async def call(
        self,
        function: Callable[..., Any],
        *args: Any,
        time_limit: float,
        on_progress: Callable[[str], None] | None = None,
        **kwargs: Any,
    ) -> Any:
        """Run `function(*args, progress=..., **kwargs)` in the worker and return its result.

        `time_limit` isn't an `asyncio.timeout()`, which would only stop waiting. When it passes,
        the hung worker is killed and replaced.
        """
        async with self._lock:
            if self.state is not WorkerState.READY:
                await self._spawn()
            if self.state is not WorkerState.READY or self._conn is None:
                raise WorkerUnavailable(self.error or "the tagging worker isn't running")
            self._conn.send((function, args, kwargs))
            deadline = asyncio.get_running_loop().time() + time_limit
            while True:
                message = await self._receive(deadline)
                if message is None:
                    await self._replace("timed out")
                    raise WorkerTimeout(f"the tagging worker took longer than {time_limit:.0f}s")
                kind, payload = message
                if kind == "progress":
                    if on_progress is not None:
                        on_progress(payload)
                elif kind == "ok":
                    return payload
                elif kind == "error":
                    raise WorkerError(payload)

    async def _receive(self, deadline: float) -> tuple[str, Any] | None:
        """The next message from the worker, or None when the deadline passes.

        Raises WorkerCrashed, after replacing the worker, if it dies first.
        """
        loop = asyncio.get_running_loop()
        if self._conn is None:
            raise WorkerUnavailable("the tagging worker isn't running")
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            if await asyncio.to_thread(self._conn.poll, min(POLL_SECONDS, remaining)):
                try:
                    message: tuple[str, Any] = self._conn.recv()
                    return message
                except (EOFError, OSError):
                    pass
            if not self._process.is_alive():
                code = self._process.exitcode
                await self._replace(f"exited with code {code}")
                raise WorkerCrashed(f"the tagging worker stopped unexpectedly (exit code {code})")

    async def _spawn(self) -> None:
        await self._kill()
        self.state = WorkerState.STARTING
        parent, child = self._context.Pipe()
        self._process = self._context.Process(
            target=_serve, args=(child, self._init), name="downbeet-tagger", daemon=True
        )
        self._process.start()
        child.close()
        self._conn = parent
        message = await self._receive(asyncio.get_running_loop().time() + 120)
        if message is None or message[0] != "ready":
            self.state = WorkerState.FAILED
            self.error = message[1] if message else "the tagging worker took too long to start"
            log.warning("tagging worker failed to start", error=self.error)
            await self._kill()
            return
        self.state = WorkerState.READY
        self.error = None
        log.info("tagging worker ready", pid=self._process.pid)

    async def _replace(self, reason: str) -> None:
        log.warning("replacing the tagging worker", reason=reason)
        self.restarts += 1
        await self._kill()
        self.state = WorkerState.STOPPED

    async def _kill(self) -> None:
        process, self._process = self._process, None
        if self._conn is not None:
            with contextlib.suppress(OSError):
                self._conn.close()
            self._conn = None
        if process is None or not process.is_alive():
            return
        process.terminate()
        await asyncio.to_thread(process.join, KILL_GRACE_SECONDS)
        if process.is_alive():
            process.kill()
            await asyncio.to_thread(process.join, KILL_GRACE_SECONDS)
