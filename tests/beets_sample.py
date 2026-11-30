"""A sample album for the tagging tests, and the beets config they run with.

dev/beets-tagger/record_fixtures.py uses the same helpers to record the metadata source responses
the tests replay, so the files and config must stay identical between the two.
"""

import shutil
from pathlib import Path

import mediafile

AUDIO = Path(__file__).parent / "fixtures" / "audio"
RECORDED = Path(__file__).parent / "fixtures" / "beets" / "dummy.yaml.gz"
RECORDED_EXTRA = Path(__file__).parent / "fixtures" / "beets" / "discogs-6016116.yaml.gz"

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
# The UK CD, which MusicBrainz doesn't link to from Discogs but has under the same barcode. It has
# ten tracks, so it can't lend its IDs to the eleven-track Japanese pressing.
DISCOGS_UK_CD = "11178006"
MUSICBRAINZ_UK_CD = "87888070-1b25-4830-aebc-dee490058b74"
# The 2014 UK vinyl reissue, which has no MusicBrainz equivalent. It drops It's a Fire, numbers its
# tracks A1 to B5 and gives no lengths, so it's the extra release tests' case (#23).
DISCOGS_UK_VINYL = "6016116"
PORTISHEAD = "8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11"
DUMMY = "48140466-cff6-3222-bd55-63c27e43190d"
# Recorded Discogs URLs carry this in place of the real token.
DISCOGS_TOKEN = "test-discogs-token"  # noqa: S105


# The Japanese pressing's track lengths in seconds, from MusicBrainz.
LENGTHS = [306.2, 254.0, 238.0, 260.0, 296.4, 227.7, 238.0, 309.6, 221.0, 304.1, 306.3]


def make_album(folder: Path) -> Path:
    """Eleven silent FLACs tagged like a rip of Portishead's Dummy, with no IDs.

    Each file holds a fraction of a second of audio but claims the real track's length, which is
    what beets reads, so the length checks behave as they would on a real rip.
    """
    folder.mkdir(parents=True, exist_ok=True)
    for number, (title, length) in enumerate(zip(TRACKS, LENGTHS, strict=True), start=1):
        path = folder / f"{number:02d} - {title}.flac"
        shutil.copy(AUDIO / "silence.flac", path)
        f = mediafile.MediaFile(path)
        info = f.mgfile.info
        info.total_samples = round(length * info.sample_rate)
        f.artist = f.albumartist = "Portishead"
        f.album = "Dummy"
        f.title = title
        f.track = number
        f.year = 1994
        f.save()
    return folder


def make_two_disc_album(folder: Path) -> Path:
    """The sample album split across CD1 and CD2, with a cover.jpg beside them (#20)."""
    make_album(folder)
    for number, path in enumerate(sorted(folder.glob("*.flac")), start=1):
        disc = 1 if number <= 6 else 2
        target = folder / f"CD{disc}" / path.name
        target.parent.mkdir(exist_ok=True)
        path.rename(target)
        tags = mediafile.MediaFile(target)
        tags.disc, tags.disctotal = disc, 2
        tags.track = number if disc == 1 else number - 6
        tags.save()
    (folder / "cover.jpg").write_bytes(b"\xff\xd8\xff\xd9")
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
