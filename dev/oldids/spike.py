"""Drive Lidarr's API for the OldIds spike (issue #3). Standard library only.

Usage: python spike.py COMMAND [ARGS]

  setup                    root folder and the test artist, unmonitored
  source default|proxy|URL point Lidarr's metadata source at the upstream, the proxy or a URL
  inject RELEASE=ID ...    write data/inject.json (no arguments clears it)
  refresh                  refresh the test artist and wait for it
  proposals DIR            show what manual import would do with /incoming/DIR
  import DIR               auto-import /incoming/DIR and wait for it
  rescan                   rescan /music the way the scheduled task does
  status                   which release of the album has files, and its stored old IDs
  reset                    delete the album's track files so the next run starts clean
"""

import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from urllib.parse import quote

HERE = Path(__file__).parent
DATA = HERE / "data"
ALBUM = json.loads((HERE / "album.json").read_text())
BASE = "http://127.0.0.1:18686/api/v1"
PROXY_FOR_LIDARR = "http://proxy:8080"


def api_key() -> str:
    return ET.parse(DATA / "lidarr" / "config.xml").getroot().findtext("ApiKey") or ""


def call(method: str, path: str, body: Any = None) -> Any:
    req = urllib.request.Request(
        BASE + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Api-Key": api_key(), "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else None


def sql(query: str) -> list[list[Any]]:
    """Query a consistent copy of Lidarr's database.

    Never open lidarr.db while Lidarr runs. SQLite's WAL locks don't work across the Docker
    Desktop bind mount, so an outside reader can checkpoint a stale WAL over Lidarr's writes. This
    stops Lidarr cleanly, copies the database and starts Lidarr again.
    """
    subprocess.run(
        ["docker", "compose", "stop", "lidarr"], cwd=HERE, check=True, capture_output=True
    )
    try:
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copy(DATA / "lidarr" / "lidarr.db", tmp)
            with sqlite3.connect(Path(tmp) / "lidarr.db") as db:
                rows = db.execute(query).fetchall()
    finally:
        subprocess.run(
            ["docker", "compose", "start", "lidarr"], cwd=HERE, check=True, capture_output=True
        )
        wait_ready()
    return [
        [json.loads(v) if isinstance(v, str) and v.startswith("[") else v for v in row]
        for row in rows
    ]


def wait_ready() -> None:
    for _ in range(90):
        try:
            call("GET", "/system/status")
            return
        except (OSError, FileNotFoundError):
            time.sleep(2)
    sys.exit("Lidarr did not come up")


def wait_for(command: dict[str, Any]) -> dict[str, Any]:
    cmd = call("POST", "/command", command)
    while cmd["status"] not in ("completed", "failed", "aborted"):
        time.sleep(1)
        cmd = call("GET", f"/command/{cmd['id']}")
    print(f"{command['name']}: {cmd['status']} {cmd.get('message', '')}")
    return cmd


def artist() -> dict[str, Any]:
    mbid = ALBUM["musicbrainz"]["artist_id"]
    return next(a for a in call("GET", "/artist") if a["foreignArtistId"] == mbid)


def album() -> dict[str, Any]:
    rg = ALBUM["musicbrainz"]["release_group_id"]
    albums = call("GET", f"/album?artistId={artist()['id']}&includeAllArtistAlbums=true")
    return next(a for a in albums if a["foreignAlbumId"] == rg)


def setup() -> None:
    host = call("GET", "/config/host")
    if host["logLevel"] != "trace":
        host["logLevel"] = "trace"
        call("PUT", f"/config/host/{host['id']}", host)
    if not call("GET", "/rootfolder"):
        call(
            "POST",
            "/rootfolder",
            {
                "name": "music",
                "path": "/music",
                "defaultQualityProfileId": call("GET", "/qualityprofile")[0]["id"],
                "defaultMetadataProfileId": call("GET", "/metadataprofile")[0]["id"],
                "defaultMonitorOption": "none",
                "defaultNewItemMonitorOption": "none",
            },
        )
    mbid = ALBUM["musicbrainz"]["artist_id"]
    if not any(a["foreignArtistId"] == mbid for a in call("GET", "/artist")):
        found = call("GET", f"/artist/lookup?term=lidarr:{mbid}")[0]
        found.update(
            qualityProfileId=call("GET", "/qualityprofile")[0]["id"],
            metadataProfileId=call("GET", "/metadataprofile")[0]["id"],
            rootFolderPath="/music",
            monitored=False,
            addOptions={"monitor": "none", "searchForMissingAlbums": False},
        )
        call("POST", "/artist", found)
    for _ in range(120):
        try:
            print(f"artist ready, album id {album()['id']}")
            return
        except StopIteration:
            time.sleep(2)
    sys.exit("artist never finished its first refresh")


def source(which: str) -> None:
    cfg = call("GET", "/config/metadataprovider")
    sources = {"proxy": PROXY_FOR_LIDARR, "default": ""}
    cfg["metadataSource"] = sources.get(which, which)
    call("PUT", f"/config/metadataprovider/{cfg['id']}", cfg)
    print(f"metadataSource = {cfg['metadataSource']!r}")


def inject(pairs: list[str]) -> None:
    rules: dict[str, list[str]] = {}
    for pair in pairs:
        release, extra = pair.split("=", 1)
        rules.setdefault(release, []).append(extra)
    (DATA / "inject.json").write_text(json.dumps({"releases": rules}, indent=2))
    print(f"inject rules: {rules}")


def proposals(folder: str) -> None:
    items = call(
        "GET", f"/manualimport?folder={quote('/incoming/' + folder)}&filterExistingFiles=false"
    )
    for item in items:
        release = item.get("albumReleaseId")
        reasons = [r["reason"] for r in item.get("rejections", [])]
        print(
            f"{Path(item['path']).name}: album={item.get('album', {}).get('title')} "
            f"releaseId={release} rejections={reasons}"
        )


def status() -> None:
    a = call("GET", f"/album/{album()['id']}")
    print(f"album {a['title']}: trackFileCount={a['statistics']['trackFileCount']}")
    for r in a["releases"]:
        if r["monitored"] or r["foreignReleaseId"] in ALBUM["musicbrainz"].values():
            print(f"  {r['foreignReleaseId']} {r['country']} monitored={r['monitored']}")
    rows = sql(
        "SELECT 'old', ForeignReleaseId, OldForeignReleaseIds FROM AlbumReleases "
        "WHERE OldForeignReleaseIds != '[]' UNION ALL "
        "SELECT 'files', r.ForeignReleaseId, COUNT(*) FROM Tracks t "
        "JOIN AlbumReleases r ON t.AlbumReleaseId = r.Id "
        "JOIN TrackFiles f ON t.TrackFileId = f.Id GROUP BY r.ForeignReleaseId"
    )
    with_files = [r[1:] for r in rows if r[0] == "files"]
    rows = [r[1:] for r in rows if r[0] == "old"]
    print(f"  stored old release IDs: {rows or 'none'}")
    print(f"  tracks with files, by release: {with_files or 'none'}")


def reset() -> None:
    files = call("GET", f"/trackfile?albumId={album()['id']}")
    if files:
        call("DELETE", "/trackfile/bulk", {"trackFileIds": [f["id"] for f in files]})
    print(f"deleted {len(files)} track files")


def main() -> None:
    cmd, *args = sys.argv[1:] or ["help"]
    match cmd:
        case "setup":
            setup()
        case "source":
            source(args[0])
        case "inject":
            inject(args)
        case "refresh":
            wait_for({"name": "RefreshArtist", "artistId": artist()["id"]})
        case "proposals":
            proposals(args[0])
        case "import":
            wait_for(
                {
                    "name": "DownloadedAlbumsScan",
                    "path": f"/incoming/{args[0]}",
                    "importMode": "Copy",
                }
            )
        case "rescan":
            wait_for(
                {
                    "name": "RescanFolders",
                    "folders": ["/music"],
                    "filter": "known",
                    "addNewArtists": True,
                }
            )
        case "status":
            status()
        case "reset":
            reset()
        case _:
            print(__doc__)


if __name__ == "__main__":
    main()
