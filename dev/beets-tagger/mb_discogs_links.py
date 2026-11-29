"""Survey for #18: how often does a Discogs release have exactly one linked MusicBrainz release?

Usage: uv run python dev/beets-tagger/mb_discogs_links.py

Takes the top Discogs search results for a spread of albums, then asks MusicBrainz which releases
link to each Discogs release URL. Needs the Discogs token in ~/.config/downbeet/discogs-token. It's
a rough picture of the "pick a Discogs pressing" case, not a rigorous sample.
"""

import json
import time
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

TOKEN = (Path.home() / ".config" / "downbeet" / "discogs-token").read_text().strip()
AGENT = "downbeet-research/0.4 ( https://github.com/ryan-jan/downbeet )"
ALBUMS = [
    ("Portishead", "Dummy"),
    ("Massive Attack", "Mezzanine"),
    ("Radiohead", "OK Computer"),
    ("Björk", "Homogenic"),
    ("Boards of Canada", "Music Has the Right to Children"),
    ("Burial", "Untrue"),
    ("The Cinematic Orchestra", "Every Day"),
    ("Nina Simone", "Wild Is the Wind"),
    ("Aphex Twin", "Selected Ambient Works 85-92"),
    ("DJ Shadow", "Endtroducing....."),
]
PER_ALBUM = 6


def get(url: str, headers: dict[str, str]) -> dict:
    for attempt in range(10):
        request = urllib.request.Request(url, headers={"User-Agent": AGENT, **headers})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {}
            if exc.code in (429, 503):
                time.sleep(3 + attempt * 3)
                continue
            raise
    raise RuntimeError(f"gave up on {url}")


def discogs_releases(artist: str, album: str) -> list[dict]:
    query = urllib.parse.urlencode(
        {"artist": artist, "release_title": album, "type": "release", "per_page": PER_ALBUM}
    )
    data = get(f"https://api.discogs.com/database/search?{query}",
               {"Authorization": f"Discogs token={TOKEN}"})
    time.sleep(1.1)
    return data.get("results", [])[:PER_ALBUM]


def mb_releases_for(discogs_id: int) -> list[str]:
    resource = urllib.parse.quote(f"https://www.discogs.com/release/{discogs_id}", safe="")
    data = get(f"https://musicbrainz.org/ws/2/url?resource={resource}&inc=release-rels&fmt=json",
               {"Accept": "application/json"})
    time.sleep(1.5)
    return [r["release"]["id"] for r in data.get("relations", []) if "release" in r]


def main() -> None:
    outcomes: Counter[str] = Counter()
    rows = []
    for artist, album in ALBUMS:
        for release in discogs_releases(artist, album):
            linked = mb_releases_for(release["id"])
            kind = "none" if not linked else "one" if len(linked) == 1 else "several"
            outcomes[kind] += 1
            fmt = ", ".join(release.get("format", [])[:2])
            row = (artist, album, release["id"], release.get("country"), fmt, kind, len(linked))
            rows.append(row)
            print(*row, sep="\t", flush=True)
    total = sum(outcomes.values())
    print(f"\n{total} Discogs releases: "
          + ", ".join(f"{k} {v} ({v * 100 // total}%)" for k, v in outcomes.most_common()))


if __name__ == "__main__":
    main()
