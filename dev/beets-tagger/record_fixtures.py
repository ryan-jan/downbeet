"""Record the MusicBrainz and Discogs responses the tagging tests replay.

Usage, from the repository root: uv run python dev/beets-tagger/record_fixtures.py

Needs network access and a Discogs token in ~/.config/downbeet/discogs-token. The Discogs client
sends the token as a query parameter, so the recording is written to a temporary file first and the
token replaced with the placeholder the tests use before it's saved. The script checks that.
"""

import gzip
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

from responses import _recorder

ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "tests"))
import beets_sample  # noqa: E402

from downbeet.tagging import worker  # noqa: E402

TOKEN = (Path.home() / ".config" / "downbeet" / "discogs-token").read_text().strip()
PLACEHOLDER = "test-discogs-token"


def main() -> None:
    work = Path(tempfile.mkdtemp(prefix="downbeet-record-"))
    beets_sample.write_config(work / "beets", TOKEN, ratelimit=1)
    worker.init(str(work / "beets"))
    raw = work / "raw.yaml"

    def pause() -> None:
        # MusicBrainz answers 503 when it's busy. Give it room between searches.
        time.sleep(10)

    def both_sources(result: worker.PreviewResult) -> None:
        # beets logs a failed search and carries on, which would record a broken fixture.
        sources = {c.source for c in result.candidates}
        if sources != {"MusicBrainz", "Discogs"}:
            sys.exit(f"only {sorted(sources)} answered, so nothing was saved. Try again later")

    @_recorder.record(file_path=raw)
    def record() -> None:
        album = beets_sample.make_album(work / "Portishead" / "Dummy")
        both_sources(worker.preview(str(album)))
        pause()
        both_sources(worker.preview(str(album), "Portishead", "Dummy"))
        pause()
        worker.preview(str(album), search_ids=[beets_sample.DISCOGS_JAPAN])
        pause()
        worker.preview(str(album), search_ids=[beets_sample.MUSICBRAINZ_JAPAN])
        pause()
        worker.apply(str(album), "Discogs", beets_sample.DISCOGS_JAPAN)
        pause()
        second = beets_sample.make_album(work / "Portishead" / "Dummy again")
        worker.apply(str(second), "MusicBrainz", beets_sample.MUSICBRAINZ_JAPAN)
        pause()
        worker.match_musicbrainz("Discogs", beets_sample.DISCOGS_JAPAN)
        pause()
        worker.match_musicbrainz("Discogs", beets_sample.DISCOGS_UK_CD)
        pause()
        third = beets_sample.make_album(work / "Portishead" / "Dummy with MusicBrainz IDs")
        worker.apply(
            str(third), "Discogs", beets_sample.DISCOGS_JAPAN, beets_sample.MUSICBRAINZ_JAPAN
        )
        pause()
        fourth = beets_sample.make_album(work / "Portishead" / "Dummy mismatched")
        try:
            worker.apply(
                str(fourth), "Discogs", beets_sample.DISCOGS_JAPAN, beets_sample.MUSICBRAINZ_UK_CD
            )
        except worker.TaggingError:
            pass
        else:
            sys.exit("the UK CD's IDs went onto the Japanese pressing")

    try:
        record()
        text = raw.read_text().replace(TOKEN, PLACEHOLDER)
        if TOKEN in text:
            sys.exit("the token is still in the recording, so nothing was saved")
        # beets logs a throttled search and carries on, which would record a broken fixture.
        if re.search(r"status: 5\d\d", text):
            sys.exit("a server error was recorded, so nothing was saved. Try again later")
        beets_sample.RECORDED.parent.mkdir(parents=True, exist_ok=True)
        # Gzipped, because MusicBrainz's release JSON makes the YAML about 2 MB.
        beets_sample.RECORDED.write_bytes(gzip.compress(text.encode(), mtime=0))
        size = beets_sample.RECORDED.stat().st_size // 1024
        # worker.init sends stdout to the log.
        print(f"recorded {text.count('url:')} responses, {size} KiB gzipped", file=sys.__stdout__)
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
