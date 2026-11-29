"""Survey for #18, part two: can unlinked Discogs releases be found in MusicBrainz another way?

Usage: uv run python dev/beets-tagger/mb_discogs_identifiers.py

For the same Discogs search results as mb_discogs_links.py, takes the ones MusicBrainz doesn't link
to, reads their barcode and catalogue numbers from Discogs, and searches MusicBrainz for a release
of the same album with that barcode, or failing that, that catalogue number.
"""

import re
import sys
import time
import urllib.parse
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from mb_discogs_links import ALBUMS, TOKEN, discogs_releases, get, mb_releases_for  # noqa: E402

DISCOGS = {"Authorization": f"Discogs token={TOKEN}"}
MB = {"Accept": "application/json"}


def normalise(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def mb_search(query: str, album: str) -> list[str]:
    url = f"https://musicbrainz.org/ws/2/release?query={urllib.parse.quote(query)}&limit=10&fmt=json"
    data = get(url, MB)
    time.sleep(1.5)
    return [
        r["id"]
        for r in data.get("releases", [])
        if normalise(r.get("title", "")).startswith(normalise(album)[:12])
    ]


def main() -> None:
    outcomes: Counter[str] = Counter()
    for artist, album in ALBUMS:
        for release in discogs_releases(artist, album):
            if mb_releases_for(release["id"]):
                outcomes["linked"] += 1
                continue
            detail = get(f"https://api.discogs.com/releases/{release['id']}", DISCOGS)
            time.sleep(1.1)
            barcodes = [
                i["value"].replace(" ", "")
                for i in detail.get("identifiers", [])
                if i.get("type") == "Barcode" and i.get("value")
            ]
            catnos = [
                lab["catno"] for lab in detail.get("labels", [])
                if lab.get("catno") and lab["catno"].lower() != "none"
            ]
            found, how = [], "nothing"
            for barcode in barcodes[:2]:
                if found := mb_search(f"barcode:{barcode}", album):
                    how = "barcode"
                    break
            if not found:
                for catno in catnos[:2]:
                    query = f'catno:"{catno}" AND artist:"{artist}"'
                    if found := mb_search(query, album):
                        how = "catalogue number"
                        break
            kind = f"by {how}, {'one' if len(found) == 1 else 'several'}" if found else "not found"
            outcomes[kind] += 1
            fmt = ", ".join(release.get("format", [])[:2])
            print(artist, album, release["id"], release.get("country"), fmt,
                  f"barcodes={len(barcodes)} catnos={len(catnos)}", kind, sep="\t", flush=True)
    total = sum(outcomes.values())
    print(f"\n{total} Discogs releases: "
          + ", ".join(f"{k} {v} ({v * 100 // total}%)" for k, v in outcomes.most_common()))


if __name__ == "__main__":
    main()
