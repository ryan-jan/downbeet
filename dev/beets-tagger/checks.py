"""Extra checks for the #11 decision record. Run like prototype.py, after it has run once.

1. Applying a MusicBrainz candidate, to see search_ids work for a UUID as well as a Discogs number.
2. A worker that dies mid-job, and how long a replacement takes to start and load plugins.
"""

import multiprocessing
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

import mediafile

HERE = Path(__file__).parent
DATA = HERE / "data"
BEETSDIR = DATA / "beets"
SAMPLE = DATA / "music" / "Portishead" / "Dummy MB"
MB_JAPAN = "e9a123bd-711f-4e19-a06f-5aff5330daa8"

sys.path.insert(0, str(HERE))
import worker  # noqa: E402


def pool() -> ProcessPoolExecutor:
    return ProcessPoolExecutor(
        max_workers=1,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=worker.init,
        initargs=(str(BEETSDIR),),
    )


def die() -> None:
    os._exit(1)


def main() -> None:
    if SAMPLE.exists():
        shutil.rmtree(SAMPLE)
    subprocess.run([sys.executable, str(HERE / "make_sample.py"), str(SAMPLE)], check=True,
                   capture_output=True)

    started = time.monotonic()
    p = pool()
    print("plugins:", p.submit(worker.plugin_names).result())
    print(f"worker start and plugin load: {time.monotonic() - started:.1f}s")

    result = p.submit(worker.apply, str(SAMPLE), "MusicBrainz", MB_JAPAN).result()
    f = mediafile.MediaFile(next(SAMPLE.glob("01*.flac")))
    print("MusicBrainz apply: seen", result["candidates_seen_at_apply"],
          "| files stayed", result["files_stayed"], "| library removed", result["library_removed"],
          f"| mb_albumid={f.mb_albumid} catalognum={f.catalognum} art={'yes' if f.art else 'no'}")

    try:
        p.submit(die).result()
    except BrokenProcessPool as exc:
        print("a worker that dies raises:", type(exc).__name__)
    try:
        p.submit(worker.plugin_names).result()
    except BrokenProcessPool:
        print("and the pool stays broken until it's replaced")
    p.shutdown(wait=False)

    started = time.monotonic()
    p = pool()
    p.submit(worker.plugin_names).result()
    print(f"a replacement worker was ready in {time.monotonic() - started:.1f}s")
    p.shutdown()


if __name__ == "__main__":
    main()
