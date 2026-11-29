import asyncio
import os
from collections.abc import AsyncIterator

import pytest
import tagging_fake_worker as fake

from downbeet.tagging.supervisor import (
    WorkerCrashed,
    WorkerError,
    WorkerInit,
    WorkerState,
    WorkerSupervisor,
    WorkerTimeout,
    WorkerUnavailable,
)


@pytest.fixture
async def supervisor() -> AsyncIterator[WorkerSupervisor]:
    s = WorkerSupervisor(WorkerInit(fake.init_ok))
    await s.start()
    yield s
    await s.stop()


async def test_runs_calls_in_another_process(supervisor: WorkerSupervisor) -> None:
    assert supervisor.state is WorkerState.READY
    assert await supervisor.call(fake.echo, {"a": [1, 2]}, time_limit=10) == {"a": [1, 2]}
    assert await supervisor.call(fake.pid, time_limit=10) != os.getpid()


async def test_passes_progress_back(supervisor: WorkerSupervisor) -> None:
    seen: list[str] = []

    result = await supervisor.call(fake.steps, 3, time_limit=10, on_progress=seen.append)

    assert result == "done"
    assert seen == ["step 1", "step 2", "step 3"]


async def test_a_failing_call_keeps_the_worker(supervisor: WorkerSupervisor) -> None:
    before = await supervisor.call(fake.pid, time_limit=10)

    with pytest.raises(WorkerError, match="bad folder"):
        await supervisor.call(fake.fails, time_limit=10)

    assert await supervisor.call(fake.pid, time_limit=10) == before
    assert supervisor.restarts == 0


async def test_a_hung_call_is_killed_and_the_worker_replaced(
    supervisor: WorkerSupervisor,
) -> None:
    before = await supervisor.call(fake.pid, time_limit=10)

    with pytest.raises(WorkerTimeout, match="longer than 1s"):
        await supervisor.call(fake.hangs, time_limit=1)

    after = await supervisor.call(fake.pid, time_limit=30)
    assert after != before
    assert supervisor.restarts == 1


async def test_a_crash_fails_the_call_and_the_next_one_works(
    supervisor: WorkerSupervisor,
) -> None:
    with pytest.raises(WorkerCrashed, match="exit code 3"):
        await supervisor.call(fake.crashes, time_limit=10)

    assert await supervisor.call(fake.echo, "still here", time_limit=30) == "still here"
    assert supervisor.restarts == 1


async def test_calls_run_one_at_a_time(supervisor: WorkerSupervisor) -> None:
    results = await asyncio.gather(
        *(supervisor.call(fake.echo, n, time_limit=10) for n in range(5))
    )

    assert results == [0, 1, 2, 3, 4]


async def test_a_worker_that_cannot_start_reports_why() -> None:
    s = WorkerSupervisor(WorkerInit(fake.init_fails))
    await s.start()
    try:
        assert s.state is WorkerState.FAILED
        assert s.error == "RuntimeError: no beets config"
        with pytest.raises(WorkerUnavailable, match="no beets config"):
            await s.call(fake.echo, 1, time_limit=10)
    finally:
        await s.stop()


async def test_stop_ends_the_process(supervisor: WorkerSupervisor) -> None:
    await supervisor.stop()

    assert supervisor.state is WorkerState.STOPPED
