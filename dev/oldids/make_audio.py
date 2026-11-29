"""Generate silent, tagged FLAC files that look like beets matched them through Discogs.

Usage: python make_audio.py OUT_DIR [--release-id ID] [--release-group-id ID] [--artist-id ID]
       python make_audio.py DIR --ids-only [--release-id ID] ...   retag existing files in place

Durations and names come from the MusicBrainz release in album.json. The MusicBrainz ID tags hold
whatever IDs are passed, which for this spike are Discogs numbers. Needs ffmpeg and metaflac.
"""

import argparse
import json
import subprocess
from pathlib import Path

ALBUM = json.loads((Path(__file__).parent / "album.json").read_text())


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--release-id", default=ALBUM["discogs"]["release_id"])
    parser.add_argument("--release-group-id", default=ALBUM["discogs"]["master_id"])
    parser.add_argument("--artist-id", default=ALBUM["discogs"]["artist_id"])
    parser.add_argument("--ids-only", action="store_true")
    parser.add_argument("--musicbrainz", action="store_true", help="use the MusicBrainz IDs")
    args = parser.parse_args()
    if args.musicbrainz:
        mb = ALBUM["musicbrainz"]
        args.release_id, args.release_group_id, args.artist_id = (
            args.release_id
            if args.release_id != ALBUM["discogs"]["release_id"]
            else mb["release_id"],
            mb["release_group_id"],
            mb["artist_id"],
        )
    ids = {
        "MUSICBRAINZ_ALBUMID": args.release_id,
        "MUSICBRAINZ_RELEASEGROUPID": args.release_group_id,
        "MUSICBRAINZ_ALBUMARTISTID": args.artist_id,
        "MUSICBRAINZ_ARTISTID": args.artist_id,
    }

    if args.ids_only:
        files = sorted(args.out.rglob("*.flac"))
        for path in files:
            subprocess.run(
                [
                    "metaflac",
                    *(f"--remove-tag={k}" for k in ids),
                    *(f"--set-tag={k}={v}" for k, v in ids.items()),
                    str(path),
                ],
                check=True,
            )
        print(f"retagged {len(files)} files under {args.out} with {ids}")
        return

    args.out.mkdir(parents=True, exist_ok=True)
    for number, (title, length_ms) in enumerate(ALBUM["tracks"], start=1):
        path = args.out / f"{number:02d} - {title}.flac"
        subprocess.run(
            [
                *("ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi"),
                *("-i", "anullsrc=r=44100:cl=stereo", "-t", f"{length_ms / 1000:.3f}"),
                *("-c:a", "flac", str(path)),
            ],
            check=True,
        )
        tags = {
            "ARTIST": ALBUM["artist"],
            "ALBUMARTIST": ALBUM["artist"],
            "ALBUM": ALBUM["title"],
            "TITLE": title,
            "TRACKNUMBER": str(number),
            "TRACKTOTAL": str(len(ALBUM["tracks"])),
            "DISCNUMBER": "1",
            "DATE": ALBUM["date"],
            **ids,
        }
        subprocess.run(
            [
                "metaflac",
                "--remove-all-tags",
                *(f"--set-tag={k}={v}" for k, v in tags.items()),
                str(path),
            ],
            check=True,
        )
    print(f"wrote {len(ALBUM['tracks'])} files to {args.out}")


if __name__ == "__main__":
    main()
