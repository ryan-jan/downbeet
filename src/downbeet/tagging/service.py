"""Tagging jobs: previews and applies, run in the worker, with progress clients can follow."""

import asyncio
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Iterable
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

import structlog
from pydantic import BaseModel, Field, PrivateAttr

from downbeet.tagging import worker
from downbeet.tagging.models import ApplyResult, PluginStatus, PreviewResult
from downbeet.tagging.supervisor import WorkerError

log = structlog.get_logger(__name__)

MAX_JOBS = 200


class JobKind(StrEnum):
    PREVIEW = "preview"
    APPLY = "apply"


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class JobEvent(BaseModel):
    event: str
    data: dict[str, Any]


class TaggingJob(BaseModel):
    id: str
    kind: JobKind
    folder: str
    state: JobState = JobState.QUEUED
    progress: list[str] = Field(default_factory=list)
    result: PreviewResult | ApplyResult | None = None
    error: str | None = None
    created_at: datetime
    finished_at: datetime | None = None

    _events: list[JobEvent] = PrivateAttr(default_factory=list)
    _changed: asyncio.Event = PrivateAttr(default_factory=asyncio.Event)

    @property
    def finished(self) -> bool:
        return self.state in (JobState.COMPLETED, JobState.FAILED)

    def emit(self, event: str, data: dict[str, Any]) -> None:
        self._events.append(JobEvent(event=event, data=data))
        # Wake every follower, then arm the next wait.
        self._changed.set()
        self._changed = asyncio.Event()

    async def events(self) -> AsyncIterator[JobEvent]:
        """Every event so far, then new ones as they happen, until the job finishes."""
        sent = 0
        while True:
            while sent < len(self._events):
                yield self._events[sent]
                sent += 1
            if self.finished:
                return
            await self._changed.wait()


class InvalidFolder(Exception):
    """A folder the API won't tag. The message is fit to show a user."""


class Worker(Protocol):
    async def call(
        self,
        function: Callable[..., Any],
        *args: Any,
        time_limit: float,
        on_progress: Callable[[str], None] | None = None,
        **kwargs: Any,
    ) -> Any: ...


class TaggingService:
    def __init__(
        self,
        worker_supervisor: Worker,
        roots: Iterable[Path],
        *,
        preview_time_limit: float,
        apply_time_limit: float,
    ):
        self._worker = worker_supervisor
        self.roots = [Path(r).resolve() for r in roots]
        self._preview_limit = preview_time_limit
        self._apply_limit = apply_time_limit
        self._jobs: OrderedDict[str, TaggingJob] = OrderedDict()
        self._tasks: set[asyncio.Task[None]] = set()
        # Cached so the health check never waits behind a long candidate search.
        self.plugins: PluginStatus | None = None

    def check_folder(self, folder: str) -> str:
        """The folder's resolved path, if it's somewhere Downbeet may tag."""
        if not self.roots:
            raise InvalidFolder(
                "no tagging roots are configured. Set DOWNBEET_TAGGING_ROOTS or "
                "DOWNBEET_PATH_MAPPINGS."
            )
        try:
            path = Path(folder).resolve(strict=True)
        except (OSError, RuntimeError):
            raise InvalidFolder(f"{folder} doesn't exist") from None
        if not any(path.is_relative_to(root) for root in self.roots):
            raise InvalidFolder(f"{folder} isn't inside a tagging root")
        if not path.is_dir():
            raise InvalidFolder(f"{folder} isn't a folder")
        if not any(
            p.is_file() and p.suffix.lower() in worker.AUDIO_SUFFIXES for p in path.iterdir()
        ):
            raise InvalidFolder(f"{folder} has no audio files")
        return str(path)

    async def preview(
        self,
        folder: str,
        artist: str | None = None,
        album: str | None = None,
        source_ids: list[str] | None = None,
    ) -> TaggingJob:
        # Off the event loop, because the library may be on a slow network share.
        path = await asyncio.to_thread(self.check_folder, folder)
        return self._submit(
            JobKind.PREVIEW,
            path,
            worker.preview,
            (path, artist, album, source_ids),
            self._preview_limit,
            PreviewResult,
        )

    async def apply(self, folder: str, source: str, album_id: str) -> TaggingJob:
        path = await asyncio.to_thread(self.check_folder, folder)
        return self._submit(
            JobKind.APPLY,
            path,
            worker.apply,
            (path, source, album_id),
            self._apply_limit,
            ApplyResult,
        )

    def get(self, job_id: str) -> TaggingJob | None:
        return self._jobs.get(job_id)

    async def refresh_plugin_status(self) -> PluginStatus | None:
        try:
            result = await self._worker.call(worker.plugin_status, time_limit=30)
        except WorkerError as exc:
            log.warning("couldn't read beets plugin status", error=str(exc))
            return None
        self.plugins = PluginStatus.model_validate(result)
        if self.plugins.missing:
            log.warning("beets plugins configured but not loaded", missing=self.plugins.missing)
        return self.plugins

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    def _submit(
        self,
        kind: JobKind,
        folder: str,
        function: Callable[..., Any],
        args: tuple[Any, ...],
        time_limit: float,
        result_type: type[PreviewResult] | type[ApplyResult],
    ) -> TaggingJob:
        job = TaggingJob(
            id=uuid.uuid4().hex, kind=kind, folder=folder, created_at=datetime.now(UTC)
        )
        self._jobs[job.id] = job
        while len(self._jobs) > MAX_JOBS:
            self._jobs.popitem(last=False)
        job.emit("queued", {"id": job.id})

        async def run() -> None:
            def on_progress(message: str) -> None:
                if job.state is JobState.QUEUED:
                    job.state = JobState.RUNNING
                job.progress.append(message)
                job.emit("progress", {"message": message})

            try:
                raw = await self._worker.call(
                    function, *args, time_limit=time_limit, on_progress=on_progress
                )
                job.result = result_type.model_validate(raw)
                job.state = JobState.COMPLETED
            except WorkerError as exc:
                job.error = str(exc)
                job.state = JobState.FAILED
            except asyncio.CancelledError:
                job.error = "stopped before it finished"
                job.state = JobState.FAILED
                raise
            except Exception as exc:
                log.exception("tagging job failed unexpectedly", job_id=job.id)
                job.error = f"unexpected error: {type(exc).__name__}: {exc}"
                job.state = JobState.FAILED
            finally:
                job.finished_at = datetime.now(UTC)
                job.emit(job.state.value, job.model_dump(mode="json"))
                log.info("tagging job finished", job_id=job.id, kind=kind, state=job.state)

        task = asyncio.get_running_loop().create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return job
