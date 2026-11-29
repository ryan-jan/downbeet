"""#11 prototype: tag an album with beets as a tagger only, from a worker process.

Usage (from the repository root):

  uv run --no-project --python 3.13 \\
    --with 'beets[discogs,fetchart,embedart,lastgenre]==2.14.1' \\
    python dev/beets-tagger/prototype.py

It writes a throwaway beets config into dev/beets-tagger/data/beets, with the Discogs token read from
~/.config/downbeet/discogs-token (never printed), makes a sample album, then previews, searches
again by query and by ID, applies a Discogs candidate and checks the result. An asyncio heartbeat
in this process shows the API side stays responsive while beets works.
"""

import asyncio
import json
import multiprocessing
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import mediafile

HERE = Path(__file__).parent
DATA = HERE / "data"
BEETSDIR = DATA / "beets"
SAMPLE = DATA / "music" / "Portishead" / "Dummy"
TOKEN_FILE = Path.home() / ".config" / "downbeet" / "discogs-token"
DISCOGS_JAPAN = "3064618"

sys.path.insert(0, str(HERE))
import worker  # noqa: E402

CONFIG = """\
# Throwaway config for the #11 prototype. Downbeet overrides library, directory, move and copy.
library: {library}
directory: {directory}
plugins: musicbrainz discogs fetchart embedart lastgenre
import:
  write: yes
fetchart:
  auto: yes
  sources: [coverart, itunes, amazon, albumart]
embedart:
  auto: yes
  remove_art_file: no
lastgenre:
  auto: yes
discogs:
  user_token: {token}
"""


def write_config() -> None:
    BEETSDIR.mkdir(parents=True, exist_ok=True)
    token = TOKEN_FILE.read_text().strip()
    config = BEETSDIR / "config.yaml"
    config.write_text(
        CONFIG.format(
            library=DATA / "unused-library.db",  # overridden per job, must never be created
            directory=DATA / "music",
            token=token,
        )
    )
    config.chmod(0o600)


def make_sample() -> None:
    if SAMPLE.exists():
        shutil.rmtree(SAMPLE)
    subprocess.run([sys.executable, str(HERE / "make_sample.py"), str(SAMPLE)], check=True,
                   capture_output=True)


def show(title: str, preview: dict) -> None:
    print(f"\n== {title} ({preview['seconds']}s, recommendation {preview['recommendation']})")
    for c in preview["candidates"][:8]:
        print(
            f"  {c['distance']:.3f} {c['source']:<11} {str(c['album_id']):<38} "
            f"{c['artist']} - {c['album']} ({c['year']}, {c['country']}, {c['media']}, "
            f"{c['label']} {c['catalognum']}) tracks={len(c['tracks'])}"
        )


async def heartbeat(stop: asyncio.Event, gaps: list[float]) -> None:
    last = time.monotonic()
    while not stop.is_set():
        await asyncio.sleep(0.05)
        now = time.monotonic()
        gaps.append(now - last)
        last = now


async def main() -> None:
    write_config()
    make_sample()
    loop = asyncio.get_running_loop()
    stop, gaps = asyncio.Event(), []
    beat = asyncio.create_task(heartbeat(stop, gaps))

    # spawn, not fork, so the worker starts clean and beets' globals live only there.
    pool = ProcessPoolExecutor(
        max_workers=1,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=worker.init,
        initargs=(str(BEETSDIR),),
    )
    try:
        plugins = await loop.run_in_executor(pool, worker.plugin_names)
        print("worker pid differs from ours:", (await loop.run_in_executor(pool, os.getpid)) != os.getpid())
        print("plugins loaded in the worker:", plugins)

        default = await loop.run_in_executor(pool, worker.preview, str(SAMPLE))
        show("preview from the files' own tags", default)
        sources = sorted({c["source"] for c in default["candidates"]})
        print("  sources among candidates:", sources)

        again = await loop.run_in_executor(
            pool, worker.preview, str(SAMPLE), "Portishead", "Dummy", None
        )
        show("search again by artist and album", again)

        by_id = await loop.run_in_executor(
            pool, worker.preview, str(SAMPLE), None, None, [DISCOGS_JAPAN]
        )
        show(f"search by Discogs release ID {DISCOGS_JAPAN}", by_id)
        chosen = next(c for c in by_id["candidates"] if c["source"] == "Discogs")
        print("  chosen track mapping:", [(t["file"][:12], t["title"], t["length"], t["file_length"])
                                        for t in chosen["tracks"][:3]], "...")

        result = await loop.run_in_executor(
            pool, worker.apply, str(SAMPLE), chosen["source"], str(chosen["album_id"])
        )
        print("\n== apply", json.dumps(result, indent=1, default=str))

        f = mediafile.MediaFile(next(SAMPLE.glob("01*.flac")))
        print("\n== tags on 01 after apply")
        print(f"  mb_albumid={f.mb_albumid!r} album={f.album!r} label={f.label!r} "
              f"catalognum={f.catalognum!r} country={f.country!r} genre={f.genre!r} "
              f"embedded art={'yes, %d bytes' % len(f.art) if f.art else 'no'}")
        print("  unused library created:", (DATA / "unused-library.db").exists())
    finally:
        pool.shutdown()
        stop.set()
        await beat
    print(f"\n== heartbeat in the API process: {len(gaps)} beats, longest gap {max(gaps):.3f}s")


if __name__ == "__main__":
    asyncio.run(main())
