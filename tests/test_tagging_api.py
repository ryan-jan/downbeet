import asyncio
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from downbeet.tagging import worker
from downbeet.tagging.models import ApplyResult, PluginStatus, PreviewResult
from downbeet.tagging.service import MAX_JOBS, JobState, TaggingService
from downbeet.tagging.supervisor import WorkerState, WorkerTimeout

AUDIO = Path(__file__).parent / "fixtures" / "audio" / "silence.flac"


class FakeWorker:
    """Answers tagging calls in-process, as the supervised worker would."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.fail: Exception | None = None
        self.gate: asyncio.Event | None = None
        self.state = WorkerState.READY
        self.error: str | None = None
        self.restarts = 0

    async def call(
        self,
        function: Callable[..., Any],
        *args: Any,
        time_limit: float,
        on_progress: Callable[[str], None] | None = None,
        **kwargs: Any,
    ) -> Any:
        self.calls.append((function.__name__, args))
        progress = on_progress or (lambda _: None)
        progress("step one")
        if self.gate is not None:
            await self.gate.wait()
        if self.fail is not None:
            raise self.fail
        if function is worker.preview:
            return PreviewResult(folder=args[0], files=[], recommendation="strong", candidates=[])
        if function is worker.apply:
            return ApplyResult(
                folder=args[0],
                source=args[1],
                album_id=args[2],
                album="Dummy",
                albumartist="Portishead",
                mb_albumid=args[2],
            )
        if function is worker.plugin_status:
            return PluginStatus(configured=["discogs", "fetchart"], loaded=["discogs"])
        raise AssertionError(function)

    async def stop(self) -> None:
        pass


@pytest.fixture
def library(tmp_path: Path) -> Path:
    root = tmp_path / "music"
    album = root / "Portishead" / "Dummy"
    album.mkdir(parents=True)
    shutil.copy(AUDIO, album / "01.flac")
    (root / "Empty").mkdir()
    return root


@pytest.fixture
def fake() -> FakeWorker:
    return FakeWorker()


@pytest.fixture
def tagging(
    app: FastAPI, client: httpx.AsyncClient, fake: FakeWorker, library: Path
) -> TaggingService:
    # Depends on client so the lifespan has run, then swaps in a service with the fake worker.
    service = TaggingService(fake, [library], preview_time_limit=5, apply_time_limit=5)
    app.state.tagging = service
    app.state.tagging_worker = fake
    return service


async def finished(client: httpx.AsyncClient, job_id: str) -> dict[str, Any]:
    for _ in range(200):
        job: dict[str, Any] = (await client.get(f"/api/tagging/jobs/{job_id}")).json()
        if job["state"] in ("completed", "failed"):
            return job
        await asyncio.sleep(0.01)
    raise AssertionError("job never finished")


class TestFolders:
    @pytest.mark.parametrize(
        ("folder", "reason"),
        [
            ("{tmp}/elsewhere", "doesn't exist"),
            ("{tmp}", "isn't inside a tagging root"),
            ("{root}/Empty", "no audio files"),
            ("{root}/Portishead/Dummy/01.flac", "isn't a folder"),
        ],
    )
    async def test_refuses_folders_it_may_not_tag(
        self,
        client: httpx.AsyncClient,
        tagging: TaggingService,
        library: Path,
        folder: str,
        reason: str,
    ) -> None:
        path = folder.format(tmp=library.parent, root=library)

        response = await client.post("/api/tagging/preview", json={"folder": path})

        assert response.status_code == 422
        assert reason in response.json()["detail"]

    async def test_a_symlink_out_of_the_roots_is_refused(
        self, client: httpx.AsyncClient, tagging: TaggingService, library: Path, tmp_path: Path
    ) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        shutil.copy(AUDIO, outside / "01.flac")
        (library / "sneaky").symlink_to(outside)

        response = await client.post(
            "/api/tagging/preview", json={"folder": str(library / "sneaky")}
        )

        assert response.status_code == 422
        assert "tagging root" in response.json()["detail"]

    async def test_no_roots_means_nothing_can_be_tagged(
        self, fake: FakeWorker, library: Path
    ) -> None:
        service = TaggingService(fake, [], preview_time_limit=5, apply_time_limit=5)

        with pytest.raises(Exception, match="no tagging roots"):
            service.check_folder(str(library / "Portishead" / "Dummy"))


class TestJobs:
    async def test_preview_runs_and_reports(
        self, client: httpx.AsyncClient, tagging: TaggingService, fake: FakeWorker, library: Path
    ) -> None:
        folder = str((library / "Portishead" / "Dummy").resolve())

        started = await client.post(
            "/api/tagging/preview",
            json={"folder": folder, "artist": "Portishead", "album": "Dummy", "source_ids": ["1"]},
        )

        assert started.status_code == 202
        job = await finished(client, started.json()["id"])
        assert job["state"] == "completed"
        assert job["kind"] == "preview"
        assert job["progress"] == ["step one"]
        assert job["result"]["recommendation"] == "strong"
        assert fake.calls == [("preview", (folder, "Portishead", "Dummy", ["1"]))]

    async def test_apply_runs_and_reports(
        self, client: httpx.AsyncClient, tagging: TaggingService, fake: FakeWorker, library: Path
    ) -> None:
        folder = str(library / "Portishead" / "Dummy")

        started = await client.post(
            "/api/tagging/apply",
            json={"folder": folder, "source": "Discogs", "album_id": "3064618"},
        )

        job = await finished(client, started.json()["id"])
        assert job["result"]["mb_albumid"] == "3064618"
        assert fake.calls[0][0] == "apply"

    @pytest.mark.parametrize(
        ("error", "message"),
        [
            (WorkerTimeout("the tagging worker took longer than 5s"), "longer than 5s"),
            (RuntimeError("boom"), "unexpected error: RuntimeError: boom"),
        ],
    )
    async def test_failures_end_the_job_with_a_reason(
        self,
        client: httpx.AsyncClient,
        tagging: TaggingService,
        fake: FakeWorker,
        library: Path,
        error: Exception,
        message: str,
    ) -> None:
        fake.fail = error

        started = await client.post(
            "/api/tagging/preview", json={"folder": str(library / "Portishead" / "Dummy")}
        )

        job = await finished(client, started.json()["id"])
        assert job["state"] == "failed"
        assert message in job["error"]

    async def test_events_stream_the_whole_job(
        self, client: httpx.AsyncClient, tagging: TaggingService, fake: FakeWorker, library: Path
    ) -> None:
        fake.gate = asyncio.Event()
        started = await client.post(
            "/api/tagging/preview", json={"folder": str(library / "Portishead" / "Dummy")}
        )
        job_id = started.json()["id"]

        async def release() -> None:
            await asyncio.sleep(0.05)
            assert fake.gate is not None
            fake.gate.set()

        releaser = asyncio.create_task(release())
        events = []
        async with client.stream("GET", f"/api/tagging/jobs/{job_id}/events") as response:
            assert response.headers["content-type"].startswith("text/event-stream")
            event = None
            async for line in response.aiter_lines():
                if line.startswith("event: "):
                    event = line.removeprefix("event: ")
                elif line.startswith("data: "):
                    events.append((event, json.loads(line.removeprefix("data: "))))
        await releaser

        assert [e for e, _ in events] == ["queued", "progress", "completed"]
        assert events[1][1] == {"message": "step one"}
        assert events[2][1]["result"]["recommendation"] == "strong"

    async def test_recent_jobs_for_a_folder_newest_first(
        self, client: httpx.AsyncClient, tagging: TaggingService, library: Path
    ) -> None:
        folder = str(library / "Portishead" / "Dummy")
        first = (await client.post("/api/tagging/preview", json={"folder": folder})).json()
        await finished(client, first["id"])
        second = (await client.post("/api/tagging/preview", json={"folder": folder})).json()
        await finished(client, second["id"])

        jobs = (
            await client.get("/api/tagging/jobs", params={"folder": folder, "kind": "preview"})
        ).json()
        other = (await client.get("/api/tagging/jobs", params={"folder": str(library)})).json()

        assert [j["id"] for j in jobs] == [second["id"], first["id"]]
        assert other == []

    async def test_unknown_job_is_404(
        self, client: httpx.AsyncClient, tagging: TaggingService
    ) -> None:
        assert (await client.get("/api/tagging/jobs/nope")).status_code == 404
        assert (await client.get("/api/tagging/jobs/nope/events")).status_code == 404

    async def test_old_jobs_are_forgotten(self, tagging: TaggingService, library: Path) -> None:
        folder = str(library / "Portishead" / "Dummy")
        first = await tagging.preview(folder)
        for _ in range(MAX_JOBS):
            await tagging.preview(folder)
        await asyncio.sleep(0.05)

        assert tagging.get(first.id) is None

    async def test_stopping_fails_unfinished_jobs(
        self, tagging: TaggingService, fake: FakeWorker, library: Path
    ) -> None:
        fake.gate = asyncio.Event()
        job = await tagging.preview(str(library / "Portishead" / "Dummy"))
        await asyncio.sleep(0.01)

        await tagging.stop()

        assert job.state is JobState.FAILED
        assert job.error == "stopped before it finished"


class TestStatus:
    async def test_tagging_off_is_503_and_reported(self, client: httpx.AsyncClient) -> None:
        response = await client.post("/api/tagging/preview", json={"folder": "/music/x"})

        assert response.status_code == 503
        assert "DOWNBEET_BEETS_CONFIG_DIR" in response.json()["detail"]
        assert (await client.get("/api/tagging/status")).json()["configured"] is False

    async def test_missing_plugins_are_a_health_warning(
        self, client: httpx.AsyncClient, tagging: TaggingService
    ) -> None:
        await tagging.refresh_plugin_status()

        status = (await client.get("/api/tagging/status")).json()
        health = (await client.get("/healthz")).json()

        assert status["worker"] == "ready"
        assert status["missing_plugins"] == ["fetchart"]
        assert health["status"] == "warning"
        assert any("fetchart" in w for w in health["warnings"])

    async def test_a_worker_that_cannot_start_is_a_health_warning(
        self, client: httpx.AsyncClient, tagging: TaggingService, fake: FakeWorker
    ) -> None:
        fake.state = WorkerState.FAILED
        fake.error = "TaggingError: The discogs plugin needs discogs.user_token"

        health = (await client.get("/healthz")).json()

        assert any("user_token" in w for w in health["warnings"])
