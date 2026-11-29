"""#17 spike: build a Lidarr release from a Discogs release, for the proxy to add to an album.

Usage: uv run python dev/oldids/extra_release.py DISCOGS_ID [--status Official] [--clear]

Reads the release through beets' Discogs plugin with dev/beets-tagger/data/beets, then writes it
into data/inject.json under "extra", keyed by the MusicBrainz album (release group) it belongs to.
Track IDs are synthesised as UUIDv5s from the release ID and position, so they're stable. Recording
IDs are borrowed from the album's MusicBrainz releases where a track title matches, because it's
the same recording, and synthesised otherwise.
"""

import argparse
import json
import re
import sys
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "src"))

from downbeet.tagging import worker  # noqa: E402

ALBUM = json.loads((HERE / "album.json").read_text())
INJECT = HERE / "data" / "inject.json"
UPSTREAM = "https://api.lidarr.audio/api/v0.4"
# A fixed namespace, so the same Discogs release always gets the same track IDs.
NAMESPACE = uuid.UUID("5f1ad0b4-1a2c-4f43-9c0e-0d0b2e1f7a17")
COUNTRIES = {"UK": "United Kingdom", "US": "United States", "Europe": "Europe", "Japan": "Japan"}


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def recordings(album_id: str) -> dict[str, str]:
    """Normalised track title -> the MusicBrainz recording most of the album's releases use."""
    request = urllib.request.Request(
        f"{UPSTREAM}/album/{album_id}", headers={"User-Agent": "downbeet-research/0.8"}
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        album = json.load(response)
    votes: dict[str, dict[str, int]] = {}
    for release in album["Releases"]:
        for track in release["Tracks"]:
            counts = votes.setdefault(norm(track["TrackName"]), {})
            counts[track["RecordingId"]] = counts.get(track["RecordingId"], 0) + 1
    return {title: max(c, key=c.__getitem__) for title, c in votes.items()}


def build(discogs_id: str, status: str, own_recordings: bool = False) -> dict:
    worker.init(str(ROOT / "dev" / "beets-tagger" / "data" / "beets"))
    from beets.metadata_plugins import album_for_id

    info = album_for_id(discogs_id, "Discogs")
    if info is None:
        raise SystemExit(f"Discogs has no release {discogs_id}")
    album_id = ALBUM["musicbrainz"]["release_group_id"]
    artist_id = ALBUM["musicbrainz"]["artist_id"]
    known = {} if own_recordings else recordings(album_id)
    date = "-".join(f"{n:02d}" if i else f"{n:04d}" for i, n in enumerate(
        x for x in (info.year, info.month, info.day) if x))
    tracks = []
    for t in info.tracks:
        position = f"{t.medium or 1}-{t.medium_index or t.index}"
        recording = known.get(norm(t.title or "")) or str(
            uuid.uuid5(NAMESPACE, f"discogs:{discogs_id}:recording:{position}")
        )
        tracks.append({
            "Id": str(uuid.uuid5(NAMESPACE, f"discogs:{discogs_id}:track:{position}")),
            "OldIds": [],
            "ArtistId": artist_id,
            "RecordingId": recording,
            "OldRecordingIds": [],
            "TrackName": t.title,
            "TrackNumber": t.track_alt or str(t.medium_index or t.index),
            "TrackPosition": t.medium_index or t.index,
            "DurationMs": int(t.length * 1000) if t.length else 0,
            "MediumNumber": t.medium or 1,
        })
    mediums = sorted({t["MediumNumber"] for t in tracks})
    release = {
        "Id": discogs_id,
        "OldIds": [],
        "Title": info.album,
        "Status": status,
        "Disambiguation": f"Discogs {discogs_id}",
        "Country": [COUNTRIES.get(info.country or "", info.country)] if info.country else [],
        "Label": [info.label] if info.label else [],
        "Media": [{"Position": m, "Name": "", "Format": info.media or "Digital Media"} for m in mediums],
        "ReleaseDate": date or None,
        "TrackCount": len(tracks),
        "Tracks": tracks,
    }
    return {album_id: [release]}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("discogs_id", nargs="?")
    parser.add_argument("--status", default="Official")
    parser.add_argument("--clear", action="store_true")
    parser.add_argument(
        "--own-recordings", action="store_true", help="synthesise recording IDs too"
    )
    args = parser.parse_args()
    current = json.loads(INJECT.read_text()) if INJECT.exists() else {}
    current["extra"] = (
        {} if args.clear else build(args.discogs_id, args.status, args.own_recordings)
    )
    INJECT.write_text(json.dumps(current, indent=2))
    out = sys.__stdout__
    for releases in current["extra"].values():
        for r in releases:
            print(f"extra release {r['Id']}: {r['Title']} {r['Status']} {r['Country']} {r['Media']}", file=out)
            for t in r["Tracks"]:
                print(f"  {t['TrackNumber']:>3} {t['TrackName']} {t['DurationMs']}ms recording {t['RecordingId']}", file=out)
    if not current["extra"]:
        print("extra releases cleared", file=out)


if __name__ == "__main__":
    main()
