"""Make a sample album that looks like a fresh rip: real track lengths, basic tags, no IDs.

Usage: python make_sample.py OUT_DIR

Uses the track list from ../oldids/album.json (Portishead, Dummy). Needs ffmpeg and metaflac.
"""

import json
import subprocess
import sys
from pathlib import Path

ALBUM = json.loads((Path(__file__).parent.parent / "oldids" / "album.json").read_text())


def main() -> None:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    for number, (title, length_ms) in enumerate(ALBUM["tracks"], start=1):
        path = out / f"{number:02d} - {title}.flac"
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
            "DATE": ALBUM["date"],
        }
        subprocess.run(
            ["metaflac", "--remove-all-tags", *(f"--set-tag={k}={v}" for k, v in tags.items()),
             str(path)],
            check=True,
        )
    print(f"wrote {len(ALBUM['tracks'])} files to {out}")


if __name__ == "__main__":
    main()
