"""A sample album for the tagging tests, and the beets config they run with.

dev/beets-tagger/record_fixtures.py uses the same helpers to record the metadata source responses
the tests replay, so the files and config must stay identical between the two.
"""

import shutil
from pathlib import Path

import mediafile

AUDIO = Path(__file__).parent / "fixtures" / "audio"
RECORDED = Path(__file__).parent / "fixtures" / "beets" / "dummy.yaml.gz"

TRACKS = [
    "Mysterons",
    "Sour Times",
    "Strangers",
    "It Could Be Sweet",
    "Wandering Star",
    "It's a Fire",
    "Numb",
    "Roads",
    "Pedestal",
    "Biscuit",
    "Glory Box",
]
DISCOGS_JAPAN = "3064618"
MUSICBRAINZ_JAPAN = "e9a123bd-711f-4e19-a06f-5aff5330daa8"
# Recorded Discogs URLs carry this in place of the real token.
DISCOGS_TOKEN = "test-discogs-token"  # noqa: S105


def make_album(folder: Path) -> Path:
    """Eleven short silent FLACs tagged like a rip of Portishead's Dummy, with no IDs."""
    folder.mkdir(parents=True, exist_ok=True)
    for number, title in enumerate(TRACKS, start=1):
        path = folder / f"{number:02d} - {title}.flac"
        shutil.copy(AUDIO / "silence.flac", path)
        f = mediafile.MediaFile(path)
        f.artist = f.albumartist = "Portishead"
        f.album = "Dummy"
        f.title = title
        f.track = number
        f.year = 1994
        f.save()
    return folder


def write_config(beetsdir: Path, discogs_token: str, *, ratelimit: int) -> Path:
    beetsdir.mkdir(parents=True, exist_ok=True)
    config = beetsdir / "config.yaml"
    config.write_text(
        "library: /nonexistent/never-used.db\n"
        "plugins: [musicbrainz, discogs]\n"
        f"musicbrainz:\n  ratelimit: {ratelimit}\n"
        f"discogs:\n  user_token: {discogs_token}\n"
    )
    return config
