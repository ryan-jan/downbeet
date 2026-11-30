# Spike: extra releases for source-only pressings (#17)

Run on 2026-11-29 against the environment from #3 (`dev/oldids`), with Lidarr
3.1.6.5079-ls50 pointed at the spike proxy. The proxy now also appends whole releases to
`album/{id}` responses, from `extra` in `data/inject.json`. `dev/oldids/extra_release.py` builds one
from a Discogs release through beets' Discogs plugin.

## The pressing

Discogs [6016116](https://www.discogs.com/release/6016116), the 2014 UK vinyl reissue of Portishead's
Dummy. #16's matcher finds no MusicBrainz equivalent for it, by Discogs link, barcode or catalogue
number. It's a real case, not a contrived one.

* It has 10 tracks. "It's a Fire" is missing, so no MusicBrainz release of Dummy fits it track for
  track.
* Discogs gives no durations for any track.
* Positions are vinyl sides, A1 to A5 and B1 to B5, on one medium.

## The release served

| Field | Value | Where it came from |
|---|---|---|
| `Id` | `6016116` | The Discogs ID, exactly as beets writes it into `MUSICBRAINZ_ALBUMID` |
| `Title`, `Label` | Dummy, Go! Beat | beets' `AlbumInfo` |
| `Status` | Official | Fixed, since Discogs has no status |
| `Disambiguation` | Discogs 6016116 | So the release is recognisable in Lidarr's UI |
| `Country` | United Kingdom | Discogs' `UK`, mapped to the name Lidarr shows |
| `Media` | one medium, Vinyl | beets' `media` and track mediums |
| `ReleaseDate` | 2014-08 | Year and month, as Discogs has them |
| Track `Id` | UUIDv5 of `discogs:6016116:track:1-1` and so on | Synthesised, stable |
| Track `RecordingId` | Borrowed from the album's MusicBrainz releases by title, or a UUIDv5 | Both tried |
| `TrackNumber` | A1 to B5 | beets' `track_alt` |
| `DurationMs` | 0 | Discogs has none |

## Results

| Experiment | Result |
|---|---|
| 1. Serve the extra release and refresh the artist | Lidarr stored it as a 21st release of Dummy, with all 10 tracks, the Discogs ID as its foreign release ID and the synthesised track IDs. Not selected. |
| 2. Rescan a beets-style Discogs rip of the LP (`MUSICBRAINZ_ALBUMID=6016116`, 10 tracks) | Manual import picked release 6016116 with no rejections. The rescan imported all 10 files onto it, and Lidarr made it the album's selected release. Durations of 0 didn't stop the match. |
| 2b. The same with synthesised recording IDs | Same result. Borrowed and synthesised recording IDs both work. |
| 3. Drop the extra release while files are on it, then refresh | Lidarr deleted the release and switched the album to another release, a 12-track US CD. It rematched some of the LP's files to that release, mixed with unrelated loose files in the artist folder, and left the rest unmapped. |
| 3b. Serve it again, refresh and rescan | Lidarr recreated the release (with a new internal ID), moved all 10 files back onto it and selected it again. |
| 4. Mark it Bootleg, with and without files | Lidarr kept it either way. It stores Promotion and Bootleg releases even though the default metadata profile allows only Official. The profile picks albums, not releases. |
| 5. Which metadata routes Lidarr called | Only `artist/{id}` and `album/{id}`. It never looked up `6016116` on its own. |

## A correction from #24

The rip in experiment 2 was made by the spike script, with the release ID tag but no track IDs. A
rip that beets really tagged also carries `MUSICBRAINZ_TRACKID` and `MUSICBRAINZ_RELEASETRACKID`,
both set to Discogs-style IDs such as `6016116-A1`. Lidarr rejected that rip against the release as
built here, with "Album match is not close enough: 57.6 % vs 80 % [country, tracks]".

| Variant | Files left unmatched |
|---|---|
| UUIDv5 track IDs, borrowed recording IDs | 10 of 10 |
| beets' track ID added to each track's `OldIds` | 10 of 10 |
| beets' track ID added to each track's `OldRecordingIds` | 0, and the release was selected |

Lidarr matches files by recording ID, so the built release keeps the borrowed recording and lists
beets' track ID among its old recording IDs. ADR 0004 records this.

## A rescan race, which affects #16

When a refresh changes an album's metadata, as adding a release does, Lidarr follows it with its own
`RescanFolders` with the `matched` filter, which imports the files by itself. A second
`RescanFolders` straight after it, as Downbeet's #16 handoff sends, can then fail with
`UNIQUE constraint failed: TrackFiles.Path`. The files are imported correctly either way, but Lidarr
logs an error and shows a failed task. The same happened when the spike script wrote files while
Lidarr's own rescan was walking the folder. Lidarr's command history (`GET /api/v1/command`) shows
the overlap. The handoff should wait for Lidarr's own rescan and only send one when files are still
unmatched. Tracked in #21.

Working on #21 showed that Lidarr runs rescans side by side, and that its root folder watcher queues
another one (the `known` filter, no artist) when files change. Any two rescans of the same new files
can collide, not only the one after a refresh. The fix waits until no rescan covering the album's
folder is queued or running. A folder-scoped rescan can also fail the same way when two folders hold
files tagged with the same release, which is a Lidarr bug that Downbeet can't avoid.

## Reproducing

```sh
docker compose up -d                                       # in dev/oldids
python3 spike.py source proxy
uv run python dev/oldids/extra_release.py 6016116           # from the repository root
python3 spike.py refresh                                    # in dev/oldids
uv run python dev/oldids/extra_release.py --clear           # serve nothing extra again
```
