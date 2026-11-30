---
status: "accepted"
date: 2026-11-30
decision-makers: Ryan Kowalewski
consulted: Claude Code (research and spike)
informed: contributors, through issue #17
---

# Add source-only pressings to Lidarr as extra releases chosen in the UI

## Context and Problem Statement

ADR 0002 writes MusicBrainz IDs whenever a Discogs pick has a MusicBrainz equivalent. When it
doesn't, the files keep the Discogs ID and the bridge maps it to a Lidarr release the user picks,
which is a different pressing. Lidarr then shows the album as, say, the Japanese CD while the files
are the UK vinyl, and an LP that drops a track never fits any MusicBrainz release cleanly. About a
third of Discogs releases have no MusicBrainz equivalent (#18's survey).

Downbeet's metadata proxy could add the pressing itself to the album as an extra release, so Lidarr
offers it and matches the files to it. That's the first time Downbeet would add data to Lidarr's
view rather than IDs. When should it add one, what should it look like, and what keeps it safe?

## Decision Drivers

* Lidarr's view should match the files on disk, pressing and all.
* Nothing may orphan or scatter files, including when Downbeet changes its mind or goes away.
* No clutter. Albums without such a pressing shouldn't change at all.
* The proxy must stay fast and must never wait on Discogs, which allows about 60 requests a minute.
* It has to work with Lidarr as it is, through its metadata API only.

## Considered Options

* Extra releases the user chooses in the UI, stored as snapshots
* Speculative extra releases for every source release of an album
* The bridge alone, mapping the source ID to the closest MusicBrainz release
* Extra releases built from the source on each request

## Decision Outcome

Chosen option: "Extra releases the user chooses in the UI, stored as snapshots", because it's the
only option that shows the true pressing without cluttering every album or tying the proxy to
Discogs. The spike (`docs/spikes/extra-releases.md`) showed that Lidarr stores such a release, matches
a beets-tagged rip of it with no rejections and selects it.

The answers to #17's questions follow.

**When to add one.** Only when the user chooses it. On ADR 0002's "no MusicBrainz equivalent" path,
the UI offers "add it to Lidarr as its own release" beside "match it to one of Lidarr's releases".
Nothing is added speculatively.

**IDs.** The release's `Id` is the source ID exactly as beets writes it into `MUSICBRAINZ_ALBUMID`,
such as `6016116`, so files tagged from it match directly. Track IDs are UUIDv5s of the source, the
release ID and the medium and position, under a fixed Downbeet namespace, so they're stable across
rebuilds. Recording IDs are borrowed from the album's MusicBrainz releases where a track's title
matches, by majority, because it's the same recording. Otherwise they're UUIDv5s too. The spike
found that both work.

Each recording's `OldRecordingIds` holds the track ID beets writes into `MUSICBRAINZ_TRACKID`, such
as `6016116-A1` for Discogs. Lidarr matches files by that tag, and a real beets-tagged rip was
rejected at under 60 % without it (#24). The spike's rip had no track IDs, so it didn't show this.

**One ID, one role.** A source ID is either an old ID mapping or an extra release, never both. The
store enforces it as it does for mappings, because a duplicate ID breaks Lidarr's imports (#3).

**Mapping beets' album format to Lidarr's release schema.** Downbeet builds the release from beets'
`AlbumInfo` when the user chooses it, and stores that snapshot. The proxy only serves snapshots.

| Lidarr field | From |
|---|---|
| `Title`, `Label` | `album`, `label` |
| `Status` | `Official`. Discogs has no status, and statuses don't filter releases anyway |
| `Disambiguation` | `albumdisambig`, then the source and ID, such as "Discogs 6016116" |
| `Country` | `country`, mapped to the names MusicBrainz uses, such as United Kingdom for UK |
| `Media` | One entry per medium, with `media` as its format |
| `ReleaseDate` | `year`, `month` and `day`, as precise as the source is |
| `TrackNumber`, `TrackPosition`, `MediumNumber` | `track_alt` (such as A1) or `medium_index`, `medium_index`, `medium` |
| `DurationMs` | The track's length. Failing that, the borrowed recording's usual length on MusicBrainz. Failing that, 0 |
| `OldRecordingIds` | The track ID beets writes, such as `6016116-A1` |

Missing durations don't stop Lidarr matching, but they show as 0:00, so borrowing a recording's
length is worth doing.

**Removal.** An extra release with files on it is never dropped. In the spike, dropping one made
Lidarr delete it, switch the album to another release and scatter the files, some onto that release
mixed with unrelated files and the rest unmapped. Serving it again recovered them. So Downbeet only
deletes an extra release once Lidarr reports no files on it, and the deployment guide's rollback
section warns that switching Lidarr back to its own metadata server drops them all.

**Metadata profiles and release selection.** Lidarr stores releases of every status, so the profile
doesn't hide an extra release. It only decides which albums Lidarr wants. Lidarr selects an extra
release only when files match it, so other albums and other files are untouched.

**Reaching Lidarr.** Lidarr only fetches `artist/{id}` and `album/{id}`. It never looks an extra
release up on its own, so the proxy adds it to the album response, and Downbeet asks Lidarr to
refresh the artist, as it does for mappings. The album goes into the `recent/album` feed as well, so
Lidarr's scheduled refresh picks it up even if that request is lost.

### Consequences

* Good, because Lidarr shows and selects the pressing the files really are, track count included.
* Good, because albums nobody chose an extra release for are unchanged.
* Good, because the proxy serves stored snapshots and never calls Discogs.
* Bad, because Downbeet now owns data Lidarr depends on. Losing Downbeet's database, or rolling Lidarr
  back to its own metadata server, drops the extra releases and scatters their files.
* Bad, because a snapshot doesn't follow later corrections on Discogs unless it's rebuilt.
* Neutral, because the bridge stays for users who'd rather match a MusicBrainz release.

### Confirmation

The implementation repeats the spike's checks against `dev/oldids` before it merges: an extra
release appears in Lidarr, a beets-tagged rip matches and selects it, and Downbeet refuses to delete
one with files. Unit tests cover building a release from recorded Discogs responses, the stable IDs
and the one-role rule.

## Pros and Cons of the Options

### Extra releases the user chooses in the UI, stored as snapshots

* Good, because each one is a deliberate choice, and only the albums concerned change.
* Good, because the proxy stays fast and independent of Discogs' rate limits.
* Bad, because a snapshot can go stale.

### Speculative extra releases for every source release of an album

* Good, because any pressing would be there before anyone asks.
* Bad, because Dummy alone has hundreds of Discogs releases, which would bury Lidarr's release list.
* Bad, because building them needs Discogs requests on every album, far past its rate limit.

### The bridge alone, mapping the source ID to the closest MusicBrainz release

* Good, because it already works and adds nothing new to Lidarr's view.
* Bad, because Lidarr shows the wrong pressing, and a release that drops or adds tracks never fits.

### Extra releases built from the source on each request

* Good, because they'd always follow the source.
* Bad, because every album request from Lidarr would wait on Discogs and its rate limit.
* Bad, because a Discogs outage or a deleted release would drop the release and scatter its files.

## More Information

* The spike, its data and how to reproduce it: `docs/spikes/extra-releases.md`.
* ADR 0002 decided to write MusicBrainz IDs when an equivalent exists. This ADR covers the case where
  it doesn't.
* The spike also found a rescan race in #16's handoff, recorded in the spike notes and raised as #21.
* Implementation is tracked in #22 (storing and serving), #23 (building a release from a candidate)
  and #24 (the UI and apply flow).
