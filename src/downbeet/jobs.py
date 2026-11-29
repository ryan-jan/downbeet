"""Background jobs that run one at a time inside the server and keep a report clients can poll."""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Generic, Protocol, TypeVar

import structlog
from pydantic import BaseModel

from downbeet.lidarr import LidarrError

log = structlog.get_logger(__name__)


class State(StrEnum):
    IDLE = "idle"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class JobReport(BaseModel):
    state: State = State.IDLE
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None


R = TypeVar("R", bound=JobReport)


async def run_reporting(report: JobReport, name: str, body: Callable[[], Awaitable[None]]) -> None:
    """Run `body` and record how it ended in `report`.

    Any failure, including a bug or cancellation on shutdown, ends the report as failed. Left as
    running, clients would poll it forever.
    """
    report.state = State.RUNNING
    report.started_at = datetime.now(UTC)
    try:
        await body()
        report.state = State.COMPLETED
    except LidarrError as exc:
        report.state = State.FAILED
        report.error = str(exc)
        log.warning(f"{name} failed", error=str(exc))
    except Exception as exc:
        report.state = State.FAILED
        report.error = f"unexpected error: {type(exc).__name__}: {exc}"
        log.exception(f"{name} failed unexpectedly")
    finally:
        if report.state is State.RUNNING:  # cancelled
            report.state = State.FAILED
            report.error = "stopped before it finished"
        report.finished_at = datetime.now(UTC)


class Job(Protocol[R]):  # type: ignore[misc]
    async def run(self, report: R) -> None: ...


class JobRunner(Generic[R]):
    """Runs at most one instance of a job in the background and keeps its last report."""

    def __init__(self, job: Job[R], make_report: Callable[..., R]):
        self._job = job
        self._make_report = make_report
        self.report: R = make_report()
        self._task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self, **options: Any) -> R:
        if self.running:
            raise RuntimeError("already running")
        self.report = self._make_report(**options, state=State.RUNNING)
        self._task = asyncio.get_running_loop().create_task(self._job.run(self.report))
        return self.report

    async def wait(self) -> R:
        if self._task is not None:
            await self._task
        return self.report

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
