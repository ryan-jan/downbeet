"""Tagging jobs: previews and applies, run in the worker, with progress clients can follow."""

import asyncio
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

import structlog
from pydantic import BaseModel, Field, PrivateAttr

from downbeet.folders import check_folder
from downbeet.handoff import BridgeTarget, ExtraTarget
from downbeet.tagging import worker
from downbeet.tagging.models import ApplyResult, MatchResult, PluginStatus, PreviewResult
from downbeet.tagging.supervisor import WorkerError

log = structlog.get_logger(__name__)

MAX_JOBS = 200


class JobKind(StrEnum):
    PREVIEW = "preview"
    MATCH = "match"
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
    result: PreviewResult | MatchResult | ApplyResult | None = None
    error: str | None = None
    # What happened after the worker finished, such as asking Lidarr to refresh.
    notes: list[str] = Field(default_factory=list)
    created_at: datetime
    finished_at: datetime | None = None

    _events: list[JobEvent] = PrivateAttr(default_factory=list)
    _changed: asyncio.Event = PrivateAttr(default_factory=asyncio.Event)

    @property
    def finished(self) -> bool:
        return self.state in (JobState.COMPLETED, JobState.FAILED)

    def report(self, message: str) -> None:
        """Records a progress message and tells followers."""
        if self.state is JobState.QUEUED:
            self.state = JobState.RUNNING
        self.progress.append(message)
        self.emit("progress", {"message": message})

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


class Worker(Protocol):
    async def call(
        self,
        function: Callable[..., Any],
        *args: Any,
        time_limit: float,
        on_progress: Callable[[str], None] | None = None,
        **kwargs: Any,
    ) -> Any: ...


class Handoff(Protocol):
    async def annotate(self, result: MatchResult, lidarr_album_id: int | None) -> None: ...
    async def after_apply(
        self,
        result: ApplyResult,
        bridge: BridgeTarget | None,
        progress: Callable[[str], None],
        extra: ExtraTarget | None = None,
    ) -> list[str]: ...
    async def prepare_extra(
        self, lidarr_album_id: int, source: str, source_id: str, added_by: str | None
    ) -> ExtraTarget: ...


Result = PreviewResult | MatchResult | ApplyResult
After = Callable[[TaggingJob], Awaitable[None]]


class TaggingService:
    def __init__(
        self,
        worker_supervisor: Worker,
        roots: Iterable[Path],
        *,
        preview_time_limit: float,
        apply_time_limit: float,
        handoff: Handoff | None = None,
    ):
        self._worker = worker_supervisor
        # Lidarr's part, when Downbeet is connected to Lidarr.
        self.handoff = handoff
        self.roots = [Path(r).resolve() for r in roots]
        self._preview_limit = preview_time_limit
        self._apply_limit = apply_time_limit
        # Told when a job starts and when it finishes, which is how the inbox follows along.
        self.listeners: list[Callable[[TaggingJob], None]] = []
        self._jobs: OrderedDict[str, TaggingJob] = OrderedDict()
        self._tasks: set[asyncio.Task[None]] = set()
        # Cached so the health check never waits behind a long candidate search.
        self.plugins: PluginStatus | None = None

    def check_folder(self, folder: str) -> str:
        return check_folder(folder, self.roots)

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

    async def match(
        self, folder: str, source: str, album_id: str, lidarr_album_id: int | None = None
    ) -> TaggingJob:
        """MusicBrainz releases that may match a candidate, with Lidarr's view where it has one.

        The folder only files the job with the album's others, so a page can find it again.
        """
        path = await asyncio.to_thread(self.check_folder, folder)
        handoff = self.handoff

        async def annotate(job: TaggingJob) -> None:
            if handoff is not None and isinstance(job.result, MatchResult):
                await handoff.annotate(job.result, lidarr_album_id)

        return self._submit(
            JobKind.MATCH,
            path,
            worker.match_musicbrainz,
            (source, album_id),
            self._preview_limit,
            MatchResult,
            after=annotate,
        )

    async def apply(
        self,
        folder: str,
        source: str,
        album_id: str,
        musicbrainz_release_id: str | None = None,
        bridge: BridgeTarget | None = None,
        extra: ExtraTarget | None = None,
    ) -> TaggingJob:
        path = await asyncio.to_thread(self.check_folder, folder)
        handoff = self.handoff

        async def hand_over(job: TaggingJob) -> None:
            if handoff is not None and isinstance(job.result, ApplyResult):
                job.notes += await handoff.after_apply(job.result, bridge, job.report, extra)

        return self._submit(
            JobKind.APPLY,
            path,
            worker.apply,
            (
                path,
                source,
                album_id,
                musicbrainz_release_id,
                extra.recordings if extra is not None else None,
            ),
            self._apply_limit,
            ApplyResult,
            after=hand_over,
        )

    def get(self, job_id: str) -> TaggingJob | None:
        return self._jobs.get(job_id)

    def find(self, folder: str | None = None, kind: JobKind | None = None) -> list[TaggingJob]:
        """Recent jobs, newest first."""
        jobs = reversed(self._jobs.values())
        return [
            j
            for j in jobs
            if (folder is None or j.folder == folder) and (kind is None or j.kind is kind)
        ]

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

    @staticmethod
    async def _after(job: TaggingJob, after: After) -> None:
        # The worker's part succeeded and the files may already be written, so a failure here
        # is a note on the job, never a failed job.
        try:
            await after(job)
        except Exception as exc:
            log.exception("a step after a tagging job failed", job_id=job.id)
            job.notes.append(f"Something went wrong afterwards: {type(exc).__name__}: {exc}")

    def _notify(self, job: TaggingJob) -> None:
        for listener in self.listeners:
            try:
                listener(job)
            except Exception:
                log.exception("a tagging job listener failed", job_id=job.id)

    def _submit(
        self,
        kind: JobKind,
        folder: str,
        function: Callable[..., Any],
        args: tuple[Any, ...],
        time_limit: float,
        result_type: type[Result],
        after: After | None = None,
    ) -> TaggingJob:
        job = TaggingJob(
            id=uuid.uuid4().hex, kind=kind, folder=folder, created_at=datetime.now(UTC)
        )
        self._jobs[job.id] = job
        while len(self._jobs) > MAX_JOBS:
            self._jobs.popitem(last=False)
        job.emit("queued", {"id": job.id})
        self._notify(job)

        async def run() -> None:
            try:
                raw = await self._worker.call(
                    function, *args, time_limit=time_limit, on_progress=job.report
                )
                job.result = result_type.model_validate(raw)
                if after is not None:
                    await self._after(job, after)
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
                self._notify(job)
                log.info("tagging job finished", job_id=job.id, kind=kind, state=job.state)

        task = asyncio.get_running_loop().create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return job
