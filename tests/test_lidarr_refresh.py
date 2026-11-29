import asyncio
import threading
from collections.abc import AsyncIterator

import pytest

from downbeet.lidarr import Artist, Command, LidarrUnavailable, RefreshTrigger

WINDOW = 0.05


class FakeLidarr:
    def __init__(self, artists: dict[str, int], failing: set[str] | None = None):
        self.artists = artists
        self.failing = failing or set()
        self.refreshed: list[int] = []

    async def artist_by_mbid(self, mbid: str) -> Artist | None:
        if mbid in self.failing:
            raise LidarrUnavailable("down")
        if mbid not in self.artists:
            return None
        return Artist(id=self.artists[mbid], foreign_artist_id=mbid, artist_name=mbid)

    async def refresh_artist(self, artist_id: int) -> Command:
        self.refreshed.append(artist_id)
        return Command(id=len(self.refreshed), name="RefreshArtist", status="queued")


@pytest.fixture
def lidarr() -> FakeLidarr:
    return FakeLidarr({"a": 1, "b": 2, "c": 3})


@pytest.fixture
async def trigger(lidarr: FakeLidarr) -> AsyncIterator[RefreshTrigger]:
    t = RefreshTrigger(lidarr, WINDOW)
    t.start()
    yield t
    await t.stop()


async def settle() -> None:
    await asyncio.sleep(WINDOW * 3)


async def test_debounces_into_one_refresh_per_artist(
    trigger: RefreshTrigger, lidarr: FakeLidarr
) -> None:
    trigger.request(["a", "b"])
    trigger.request(["a"])
    await asyncio.sleep(WINDOW / 5)
    trigger.request(["b", "c", "a"])

    await settle()

    assert sorted(lidarr.refreshed) == [1, 2, 3]


async def test_nothing_is_sent_before_the_window_closes(
    trigger: RefreshTrigger, lidarr: FakeLidarr
) -> None:
    trigger.request(["a"])
    await asyncio.sleep(WINDOW / 5)

    assert lidarr.refreshed == []


async def test_a_later_request_opens_a_new_window(
    trigger: RefreshTrigger, lidarr: FakeLidarr
) -> None:
    trigger.request(["a"])
    await settle()
    trigger.request(["a"])
    await settle()

    assert lidarr.refreshed == [1, 1]


async def test_never_asks_for_a_refresh_of_everything(
    trigger: RefreshTrigger, lidarr: FakeLidarr
) -> None:
    trigger.request([])
    trigger.request([""])
    await settle()

    assert lidarr.refreshed == []


async def test_skips_artists_lidarr_does_not_have(
    trigger: RefreshTrigger, lidarr: FakeLidarr
) -> None:
    trigger.request(["a", "unknown"])
    await settle()

    assert lidarr.refreshed == [1]


async def test_one_failure_does_not_stop_the_rest() -> None:
    lidarr = FakeLidarr({"a": 1, "c": 3}, failing={"b"})
    trigger = RefreshTrigger(lidarr, WINDOW)
    trigger.start()

    trigger.request(["a", "b", "c"])
    await settle()
    await trigger.stop()

    assert lidarr.refreshed == [1, 3]


async def test_can_be_called_from_worker_threads(
    trigger: RefreshTrigger, lidarr: FakeLidarr
) -> None:
    threads = [threading.Thread(target=trigger.request, args=([m],)) for m in "abcabc"]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    await settle()

    assert sorted(lidarr.refreshed) == [1, 2, 3]


async def test_stop_cancels_a_pending_window(trigger: RefreshTrigger, lidarr: FakeLidarr) -> None:
    trigger.request(["a"])

    await trigger.stop()
    await settle()

    assert lidarr.refreshed == []


def test_request_before_start_is_an_error(lidarr: FakeLidarr) -> None:
    with pytest.raises(RuntimeError, match="start"):
        RefreshTrigger(lidarr, WINDOW).request(["a"])
