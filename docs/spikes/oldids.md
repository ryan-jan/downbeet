# Spike: OldIds matching against a real Lidarr

Issue #3. Run on 29 November 2026.

## Summary

The bridge works. Once the proxy had added a Discogs release number to one release's `OldIds` and
Lidarr had refreshed the artist, files tagged with that number imported onto exactly that release.
Lidarr went straight to it through the old ID, compared one candidate instead of twenty, and scored
the match at 0.014 instead of 0.141.

Three findings change the design or the README, and are raised on #1.

1. **The control imported anyway.** A complete album whose names and durations match is accepted
   even with the `album_id` penalty. Lidarr picks a release of its own choosing rather than the one
   the tags name. The README overstates the problem when it says Lidarr leaves such albums
   unmatched.
2. **A scheduled refresh only picks up new IDs if `recent/album` lists the album.** Adding the
   artist to `recent/artist` isn't enough.
3. **A duplicated old ID takes down the whole import task**, not just the album that carries it.

## Environment

| Item | Value |
|---|---|
| Lidarr | 3.1.6.5079, image `lscr.io/linuxserver/lidarr:3.1.6.5079-ls50` |
| Source read | `Lidarr/Lidarr` at tag `v3.1.6.5079` |
| Upstream | `https://api.lidarr.audio/api/v0.4` |
| Album | Portishead, *Dummy*, release group `48140466-cff6-3222-bd55-63c27e43190d` (20 releases) |
| Target release | `e9a123bd-711f-4e19-a06f-5aff5330daa8`, Japan 1994 CD, 11 tracks |
| Discogs IDs | release `3064618`, master `5542`, artist `2774` |

The Japanese CD was chosen because it isn't the release Lidarr prefers. A match onto it can only
come from the tag.

The environment is in [`dev/oldids/`](../../dev/oldids/). It has a Compose file with Lidarr and a
proxy, the proxy itself (`proxy.py`, standard library only), a generator for silent tagged FLAC
files (`make_audio.py`) and a driver for Lidarr's API (`spike.py`). The test files carry the
MusicBrainz names and track lengths, with Discogs IDs in the MusicBrainz ID tags, which is what
beets writes when it matches through Discogs. To rerun it, see the docstrings in those scripts.

```sh
cd dev/oldids
docker compose up -d
python3 spike.py setup
python3 make_audio.py "data/incoming/Portishead - Dummy (1994) run1"
python3 spike.py import "Portishead - Dummy (1994) run1"
python3 spike.py status
```

## Results

Every run used the same 11 files, tagged `MUSICBRAINZ_ALBUMID=3064618`.

| Run | Metadata source | Injected | Outcome | Release | Distance |
|---|---|---|---|---|---|
| 1. Control | upstream | nothing | Imported | `8f468f36` (US CD) | 0.141 `[album id]` |
| 2. Proxied | proxy | `3064618` on `e9a123bd` | Imported | `e9a123bd` (Japan CD) | 0.014 `[country]` |
| 3. Duplicate | proxy | `3064618` on `e9a123bd` and `00163fb1` | Task crashed | none | n/a |

### Run 1, control

The issue expected the control to fail to auto-import. It didn't. Lidarr found no release by the
tag, searched every release of the artist's albums and accepted the US CD at 0.141, under the 0.2
threshold. The `album_id` penalty (weight 5.0) accounts for about 0.07 of that.

So on a clean, complete album Lidarr still matches, just to a release it picks. The tag's release is
ignored. The penalty does cost headroom. In a side test with two tracks removed, the best match
without the injection scored 0.190, just under the threshold, and 0.052 with it. Both were then
rejected for a different reason, because Lidarr never auto-imports an album with missing tracks.
An album with other small differences, such as a changed title, an extra track or a different year,
is far more likely to be rejected without the injected ID.

### Run 2, proxied

After switching the metadata source to the proxy and refreshing the artist, the release's
`OldForeignReleaseIds` held `["3064618"]`. The import logged

```text
Selecting release from consensus ForeignReleaseId [3064618]
album_id: 3064618 vs e9a123bd-711f-4e19-a06f-5aff5330daa8 or 3064618
Best release: [e9a123bd-…][Dummy] Distance 0.014084507042253521 found in 123ms
```

Identification took 123 ms against 1820 ms for the control, because only one candidate was scored.
Lidarr then made `e9a123bd` the album's monitored release.

### Run 3, duplicate ID

With the same ID on two releases, `ReleaseRepository.FindByForeignReleaseId` threw as predicted.

```text
System.InvalidOperationException: Sequence contains more than one element
   at NzbDrone.Core.Music.ReleaseRepository.FindByForeignReleaseId(...) line 32
   at NzbDrone.Core.MediaFiles.TrackImport.Identification.CandidateService.GetDbCandidatesFromTags(...)
```

The exception escapes identification. The whole `DownloadedAlbumsScan` command failed, and
`GET /api/v1/manualimport` for the folder returned HTTP 500. A folder or rescan containing other
albums would fail with it. Removing the duplicate from the proxy and refreshing the artist cleared
it, because Lidarr replaces a release's old IDs on every refresh rather than merging them.

## Other findings

### Lidarr needs a refresh to see new or changed IDs

Lidarr matches against old IDs stored in its database, never against the metadata server at
import time. Moving the ID from the Japanese release to the Australian one in the proxy, without a
refresh, left imports going to the Japanese release. After a refresh they went to the Australian
one.

How the refresh is triggered matters.

- **`RefreshArtist` with an artist ID** forces a refresh of every album of that artist. It picked up
  injected IDs immediately in every run.
- **The scheduled refresh of all artists** only refreshes artists that `recent/artist` reports as
  changed, if the last run was within 14 days. Within each of those artists, it only refreshes
  albums that `recent/album` reports as changed
  (`RefreshArtistService.Execute`, `RefreshAlbumService.RefreshAlbumInfo`). The proxy has to add
  newly mapped albums to `recent/album` as well as their artists to `recent/artist`.
- **`RefreshAlbum`** also exists and refreshes a single album, which is cheaper than a whole artist.

Because refreshes replace old IDs, the proxy must add them to every response, not once. If Lidarr
is ever pointed back at the upstream, the next refresh of each album drops the recorded IDs.

### Response format

The upstream mixes key casing. Albums use lowercase keys (`oldids`, `id`) apart from `Releases`,
and releases use PascalCase (`Id`, `OldIds`). Lidarr deserialises case-insensitively, so the proxy
must match keys the same way. Responses carry `Cache-Control: public, max-age=2592000`, but Lidarr
doesn't cache metadata responses, so every refresh reaches the proxy.

## Answers to "also find out"

### Does `CandidateService` look up albums by the release group tag?

Not for files of artists already in the library, which is the only case Downbeet cares about.
`GetDbCandidatesFromTags` reads only the release tag (`ReleaseMBId`). The release group tag
(`AlbumMBId`) is used in one place, `GetRemoteCandidates`, which only runs when an import may add
new artists. It searches for `mbid:<tag>`, and `SkyHookProxy.SearchForNewAlbum` returns an empty
list for anything that isn't a GUID. So a Discogs master ID there finds nothing, and Lidarr doesn't
fall back to a name search either. There's no redirect check on that path, so adding master IDs to
an album's `oldIds` would achieve nothing. The practical effect is that Lidarr can't add a new
artist from Discogs-tagged files. That's outside the bridge's scope.

### How do the upstream's redirects behave?

Old album and artist IDs get `308 Permanent Redirect` to the current ID. Unknown IDs get 404, and
non-GUID IDs get 400. The `Location` header is relative (`./48140466-…`), so Lidarr resolves it
against whatever base it called, which keeps it on the proxy even if the proxy passes the redirect
through unchanged. A real proxy should still rewrite absolute upstream URLs in `Location` in case
that changes. Lidarr made no requests that redirected during these runs. Redirects happen when
MusicBrainz merges entities and Lidarr still holds the old ID.

### What happens to an already-matched file whose release tag changes?

A rescan re-identifies any file whose size or modification time has changed, which retagging
always does. Files first imported with the US CD's MusicBrainz ID were retagged in place with the
Discogs IDs and rescanned the way the scheduled task does (`RescanFolders`, filter `Known`).

| Injected | After rescan |
|---|---|
| `3064618` on `e9a123bd` | Moved to `e9a123bd` (Japan CD), which became the monitored release |
| nothing | Stayed on `8f468f36` (US CD) at 0.141 `[album id]` |

Retagging is safe either way for a clean album. With the injected ID, Lidarr follows the tags to
the chosen release. Without it, the files stay where they were, with the same penalty as the
control.

## Notes for later issues

- **Never read Lidarr's SQLite database while Lidarr runs.** An early version of `spike.py` opened
  `lidarr.db` from the host. SQLite's WAL locking doesn't work across the Docker Desktop bind mount,
  so the outside connection checkpointed a stale WAL over Lidarr's own writes and lost them. The
  environment had to be rebuilt. `spike.py` now stops Lidarr before it copies the database. The
  backfill (#8) and everything else in Downbeet should use Lidarr's API only.
- **Lidarr's API doesn't expose old IDs or the release a track belongs to.** After an import, the
  album's monitored release is the one the files matched. That's the most reliable signal through
  the API, and #7 and #8 can use it.
- **`DownloadedAlbumsScan` parses the artist from the folder name** when no download client is
  involved. A folder named `control` failed with "Unknown Artist". Name test folders
  `Artist - Album (Year)`.
- **Auto-import rejects incomplete albums** (`NoMissingOrUnmatchedTracksSpecification`), whatever
  the distance.
