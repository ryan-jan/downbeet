"""#18 prototype: Discogs metadata with MusicBrainz IDs in the tags.

Usage: uv run python dev/beets-tagger/mbids_prototype.py OUT_DIR DISCOGS_RELEASE_ID

Applies the Discogs release through Downbeet's beets worker as #12 does, finds the matching
MusicBrainz release (Discogs link, then barcode, then catalogue number), and writes that release's
IDs back into the MusicBrainz tags, track by track. The Discogs release ID goes into a
DISCOGS_RELEASE_ID tag of its own. Uses dev/beets-tagger/data/beets, which prototype.py writes.
"""

import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import mediafile

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))

from downbeet.tagging import worker  # noqa: E402

TOKEN = (Path.home() / ".config" / "downbeet" / "discogs-token").read_text().strip()
AGENT = "downbeet-research/0.4 ( https://github.com/ryan-jan/downbeet )"
MAX_LENGTH_GAP = 15.0

DISCOGS_FIELD = mediafile.MediaField(
    mediafile.MP3DescStorageStyle("DISCOGS_RELEASE_ID"),
    mediafile.MP4StorageStyle("----:com.apple.iTunes:DISCOGS_RELEASE_ID"),
    mediafile.StorageStyle("DISCOGS_RELEASE_ID"),
    mediafile.ASFStorageStyle("DISCOGS_RELEASE_ID"),
)
mediafile.MediaFile.add_field("discogs_release_id", DISCOGS_FIELD)


def fetch(url: str, headers: dict[str, str] | None = None) -> dict:
    for attempt in range(10):
        request = urllib.request.Request(url, headers={"User-Agent": AGENT, **(headers or {})})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {}
            if exc.code in (429, 503):
                time.sleep(3 + 3 * attempt)
                continue
            raise
    raise RuntimeError(f"gave up on {url}")


def find_musicbrainz_release(discogs_id: str, album: str) -> tuple[str | None, str]:
    """The MusicBrainz release matching a Discogs release, and how it was found."""
    resource = urllib.parse.quote(f"https://www.discogs.com/release/{discogs_id}", safe="")
    linked = fetch(f"https://musicbrainz.org/ws/2/url?resource={resource}&inc=release-rels&fmt=json",
                   {"Accept": "application/json"})
    releases = [r["release"]["id"] for r in linked.get("relations", []) if "release" in r]
    if len(releases) == 1:
        return releases[0], "Discogs link"
    detail = fetch(f"https://api.discogs.com/releases/{discogs_id}",
                   {"Authorization": f"Discogs token={TOKEN}"})
    barcodes = [i["value"].replace(" ", "") for i in detail.get("identifiers", [])
                if i.get("type") == "Barcode"]
    for barcode in barcodes:
        found = fetch(f"https://musicbrainz.org/ws/2/release?query=barcode:{barcode}&fmt=json",
                      {"Accept": "application/json"})
        same = [r["id"] for r in found.get("releases", []) if r.get("title") == album]
        if len(same) == 1:
            return same[0], "barcode"
    return None, "not found"


def write_musicbrainz_ids(folder: Path, mbid: str, discogs_id: str) -> list[str]:
    from beets.library import Item
    from beets.metadata_plugins import album_for_id

    release = album_for_id(mbid, "MusicBrainz")
    if release is None:
        raise SystemExit(f"MusicBrainz has no release {mbid}")
    by_position = {(t.medium or 1, t.medium_index or t.index): t for t in release.tracks}
    items = [Item.from_path(str(p)) for p in sorted(folder.glob("*.flac"))]
    if len(items) != len(by_position):
        raise SystemExit(f"{len(items)} files but {len(by_position)} MusicBrainz tracks, refusing")

    report = []
    for item in items:
        track = by_position.get((item.disc or 1, item.track))
        if track is None:
            raise SystemExit(f"no MusicBrainz track at disc {item.disc} track {item.track}")
        if track.length and abs(track.length - item.length) > MAX_LENGTH_GAP:
            raise SystemExit(f"{item.title}: lengths differ by more than {MAX_LENGTH_GAP}s")
        item.mb_albumid = release.album_id
        item.mb_releasegroupid = release.releasegroup_id
        item.mb_albumartistid = release.artist_id
        item.mb_artistid = track.artist_id or release.artist_id
        item.mb_trackid = track.track_id
        item.mb_releasetrackid = track.release_track_id
        item.write()
        f = mediafile.MediaFile(item.path)
        f.discogs_release_id = discogs_id
        f.save()
        report.append(f"{item.track:02d} {item.title!r} -> {track.title!r} "
                      f"recording {track.track_id}")
    return report


def say(*parts: object) -> None:
    # worker.init sends sys.stdout to the log, which this script doesn't configure.
    print(*parts, file=sys.__stdout__, flush=True)


def main() -> None:
    folder, discogs_id = Path(sys.argv[1]), sys.argv[2]
    worker.init(str(HERE / "data" / "beets"))

    applied = worker.apply(str(folder), "Discogs", discogs_id)
    say(f"applied Discogs {discogs_id}: album {applied.album!r}, mb_albumid={applied.mb_albumid}")

    mbid, how = find_musicbrainz_release(discogs_id, applied.album)
    say(f"MusicBrainz release: {mbid} ({how})")
    if mbid is None:
        say("no MusicBrainz equivalent, so the files keep the Discogs IDs (option 1)")
        return
    for line in write_musicbrainz_ids(folder, mbid, discogs_id):
        say(" ", line)

    f = mediafile.MediaFile(next(folder.glob("01*.flac")))
    say(f"\ntags on 01: mb_albumid={f.mb_albumid} mb_releasegroupid={f.mb_releasegroupid}\n"
          f"  mb_trackid={f.mb_trackid} discogs_release_id={f.discogs_release_id}\n"
          f"  album={f.album!r} label={f.label!r} catalognum={f.catalognum!r} "
          f"country={f.country!r} genre={f.genre!r} art={'yes' if f.art else 'no'}")


if __name__ == "__main__":
    main()
