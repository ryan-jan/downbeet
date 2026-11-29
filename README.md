# Downbeet

A sidecar for [Lidarr](https://lidarr.audio) that brings [beets](https://beets.io)' tagger to it.
Downbeet teaches Lidarr about the releases you chose, whichever database they came from, and gives
you a browser page for the albums Lidarr couldn't match. Search MusicBrainz, Discogs and any other
beets source at once, pick the right pressing, and Downbeet writes the tags and tells Lidarr.

Without Lidarr, the same page works as a simple tagger for a folder of music. Downbeet isn't a
library manager. If you want a full web front end for a beets library, use
[beets-flask](https://github.com/pSpitzner/beets-flask), which works well alongside Downbeet.

> **Status:** phase 1, the Lidarr bridge, is done. [`docs/deploy.md`](docs/deploy.md) sets it up
> beside Lidarr and explains how to turn it off again. Phase 2 is under way. The browser UI can take
> an album from the inbox to tagged, writing real MusicBrainz IDs alongside Discogs metadata where a
> matching MusicBrainz release exists (#16). It can queue any album Lidarr has matched for a pass
> through the whole library (#19), and review proposals and mappings. The UI and API need signing
> in (#15). Disc subfolders (#20) come next.
> [`CLAUDE.md`](CLAUDE.md) explains how to run, test and lint the code.

## Why

beets is the best music tagger around. It matches against several databases, writes full artist
credits, catalogue numbers and anything its plugins add, and gives you the final say on every album.
Its interactive import is a terminal session, though, and that gets tiring across a large library.

Lidarr is good at finding, downloading and organising music, but it only knows MusicBrainz. A file
that beets tagged from Discogs carries a Discogs release number where Lidarr expects a MusicBrainz
ID. Lidarr can't find the release from that tag, so it falls back to comparing names and track
lengths against every release of the album, and it penalises the mismatched ID. A clean, complete
album usually still matches, but onto whichever release Lidarr prefers rather than the pressing you
chose. An album with any other difference, such as a changed title, a bonus track or a different
year, can tip over the match threshold and be left unmatched. Running both tools means fixing those
albums by hand, one at a time.

Downbeet bridges the two. It records every tagging choice, whether you made it in Downbeet, in
beets' terminal or in beets-flask, and hands Lidarr the IDs it needs to match those files. For the
albums Lidarr still can't place, it uses beets' autotagger to fix them in a browser.

## How it works

### Tagging

Downbeet uses beets as a tagger only, through its Python API in a worker process of its own.

1. An album lands in Downbeet's inbox, usually because Lidarr couldn't match it, or because you
   pointed Downbeet at a folder.
2. Downbeet asks beets' autotagger for candidates from every enabled source, such as MusicBrainz,
   Discogs, Deezer or Bandcamp.
3. The UI shows the candidates with their track listings, durations, labels, catalogue numbers and
   artwork, and how well each one matches your files.
4. You choose one, or search again with a different query or a release ID.
5. Downbeet applies it through beets' own import pipeline, so the plugins you've enabled (artwork,
   lyrics, genres and so on) run as they would in `beet import`, and the tags are written in place.
6. When the choice came from Discogs or another source and MusicBrainz has the same pressing, you
   confirm the matching MusicBrainz release, and Downbeet writes its IDs into the MusicBrainz tags.
   You keep the metadata you chose, Lidarr matches natively, and other software keeps its
   MusicBrainz links. The Discogs release goes in a `DISCOGS_RELEASE_ID` tag. Only pressings
   MusicBrainz doesn't have keep the Discogs IDs and rely on the bridge
   ([ADR 0002](docs/decisions/0002-write-musicbrainz-ids-with-another-source-s-metadata.md)).

Your beets configuration, sources, plugins and tokens work as they do now. Your beets library
doesn't come into it. Each tagging job gets a throwaway beets library that's deleted afterwards,
because Lidarr is the library.

### With Lidarr

Lidarr gets its metadata from a server of its own, and it has a setting to point at a different
one. Downbeet uses that setting. It sits between Lidarr and Lidarr's metadata server, passes every
response through and adds one thing.

```mermaid
flowchart LR
    L[Lidarr] -- metadata requests --> D[Downbeet proxy]
    D -- passed through --> M[Lidarr metadata server]
    D -. adds your recorded IDs .-> L
    L -- unmatched albums --> W[Downbeet inbox]
    W --> U[Tagging UI]
    U -- tags written by beets --> F[(Music files)]
    U -- records chosen ID --> S[(ID store)]
    F -- backfill reads existing tags --> S
    S --> D
```

1. Tags already in your library are learned first. The backfill reads the release ID beets wrote on
   every album Lidarr has matched, and records the pair.
2. Albums Lidarr couldn't match appear in Downbeet's inbox. Where Lidarr's own guess is close, a
   proposal may already settle it.
3. You tag the rest in the UI, choosing whichever source has the right release. Downbeet records the
   ID beets wrote and the Lidarr release it belongs to.
4. On every metadata response, the proxy adds your recorded IDs to that release's `OldIds`, and
   Downbeet asks Lidarr to refresh the artist.

From then on, Lidarr matches files tagged from either source to the same release.

#### Why `OldIds`

Every artist, album, release and track in Lidarr's metadata has an `Id` and a list of `OldIds`.
They exist so that Lidarr survives MusicBrainz merging duplicate entries. Lidarr honours them in
both places it uses a file's release ID.

- **Finding the release.** The candidate lookup checks `ForeignReleaseId` first, then searches each
  release's `OldForeignReleaseIds`
  ([`CandidateService.cs`](https://github.com/Lidarr/Lidarr/blob/develop/src/NzbDrone.Core/MediaFiles/TrackImport/Identification/CandidateService.cs),
  [`ReleaseRepository.cs`](https://github.com/Lidarr/Lidarr/blob/develop/src/NzbDrone.Core/Music/Repositories/ReleaseRepository.cs)).
- **Scoring the match.** The `album_id` distance accepts a release whose ID or old IDs contain the
  tag's value
  ([`DistanceCalculator.cs`](https://github.com/Lidarr/Lidarr/blob/develop/src/NzbDrone.Core/MediaFiles/TrackImport/Identification/DistanceCalculator.cs)).

So a release can carry its MusicBrainz ID as its `Id` and the Discogs number you chose in
`OldIds`, and files tagged either way will match it. Lidarr needs no fork or plugin, only its
existing metadata source setting. A [spike against Lidarr 3.1.6](docs/spikes/oldids.md) confirmed
this, including for files retagged after Lidarr had already matched them.

Downbeet doesn't need a database linking MusicBrainz to Discogs, or heuristics to guess which
releases are the same. You make that link each time you tag an album. That's also why it works
with any beets source, not only Discogs.

## Components

| Component | Job |
|---|---|
| Metadata proxy | Implements Lidarr's metadata API by passing requests through and adding `OldIds` |
| ID store | Maps a source ID that beets wrote to a Lidarr release |
| Backfill job | Reads the tags on files Lidarr has already matched and records their IDs |
| Proposals | Suggests IDs for unmatched albums from Lidarr's own manual import guesses |
| Tagging service | Runs beets' autotagger and import pipeline in a worker process, with a throwaway library per job |
| Inbox | Albums waiting to be tagged, mostly Lidarr's unmatched ones, optionally a watched folder |
| Web UI | Inbox, candidate search and comparison, choosing, track-level detail |

Downbeet talks to Lidarr when `DOWNBEET_LIDARR_URL` and `DOWNBEET_LIDARR_API_KEY` are set. After
a mapping changes, it waits a few seconds (`DOWNBEET_REFRESH_DEBOUNCE_SECONDS`) to collect other
changes, then asks Lidarr to refresh each affected artist, never every artist at once. `GET /healthz`
warns when Lidarr can't be reached or isn't using Downbeet as its metadata source.
`DOWNBEET_PATH_MAPPINGS` translates Lidarr's paths into Downbeet's when the two mount the library
in different places, for example `{"/data/media/music": "/music"}`.

The proxy, ID store, backfill and proposals are the Lidarr bridge, and they're done. The tagging
service, inbox and UI are phase 2. Without Lidarr, they make a simple standalone tagger.

### The metadata API

Lidarr's metadata client
([`SkyHookProxy.cs`](https://github.com/Lidarr/Lidarr/blob/develop/src/NzbDrone.Core/MetadataSource/SkyHook/SkyHookProxy.cs))
calls six routes. The proxy passes all of them through and changes only album responses and the
two change feeds.

| Route | Proxy behaviour |
|---|---|
| `GET artist/{id}` | Pass through. Its albums carry no releases, so there's nothing to add. |
| `GET album/{id}` | Pass through, add recorded IDs to each release's `OldIds` |
| `GET search?type=artist\|album\|all` | Pass through |
| `GET search/fingerprint` | Pass through |
| `GET recent/artist` | Pass through, plus artists with newly recorded IDs |
| `GET recent/album` | Pass through, plus albums with newly recorded IDs |

Lidarr's scheduled refresh only refreshes artists listed in `recent/artist`, and within those, only
albums listed in `recent/album`, so both feeds need the additions. Lidarr replaces a release's old
IDs on every refresh, so the proxy adds them to every album response, not just the first. Upstream
redirects for merged IDs (308) must keep Lidarr on the proxy.

Downbeet serves these routes under `/metadata`. To use it, set Lidarr's metadata source to
`http://<downbeet>:8338/metadata` with Lidarr's API (`PUT /api/v1/config/metadataprovider`).
Downbeet forwards to `https://api.lidarr.audio/api/v0.4` unless
`DOWNBEET_METADATA_UPSTREAM_URL` says otherwise. It follows upstream redirects itself, passes
upstream status codes through, and answers 503 when the upstream can't be reached. Setting
`DOWNBEET_METADATA_INJECT=false` turns the additions off, which makes it a pure pass-through for
debugging. It never adds an ID that the album already uses on another release.

#3 found that Lidarr only uses the release group tag to search for new artists, and only accepts a
GUID there, so there are no album-level mappings.

The response schema is in Lidarr's
[`SkyHook/Resource`](https://github.com/Lidarr/Lidarr/tree/develop/src/NzbDrone.Core/MetadataSource/SkyHook/Resource)
directory, and the server Lidarr normally talks to is
[LidarrAPI.Metadata](https://github.com/Lidarr/LidarrAPI.Metadata).

## Design rules

- **One source ID maps to exactly one release.** Lidarr's lookup by old ID expects a single match.
  If two releases share one, it throws and aborts the whole import task, not just that album. The
  ID store enforces this, and the proxy refuses to add an ID to more than one release. Lidarr finds
  old IDs with an unescaped SQL `LIKE`, so uniqueness ignores ASCII case, and IDs can't contain
  `"`, `%`, `_`, backslashes or control characters.
- **Talk to Lidarr through its API only.** Never read or write Lidarr's database. Lidarr keeps it in
  SQLite's WAL mode, and an outside reader can lose Lidarr's writes.
- **Lidarr owns paths when the bridge is on.** beets runs with `move` and `copy` off and only writes
  tags. Lidarr's own tag writing stays off, so the two never fight over files.
- **beets is a tagger, not a library.** Downbeet never keeps a beets library. Each tagging job gets a
  throwaway one, so there's no shared beets database to lock, and your own beets library, if you
  have one, is never touched. beets runs in a worker process, so a slow or stuck plugin can't hold
  up the metadata proxy Lidarr depends on.
- **The proxy only adds IDs.** It never removes or rewrites anything from Lidarr's metadata server,
  so a proxy bug can't corrupt Lidarr's view of an artist. Phase 3 is the one planned exception.
- **Pin Lidarr's version.** The metadata API is internal to Lidarr and not published. It has been
  stable for years, but test Downbeet before upgrading Lidarr.

## Roadmap

| Phase | Scope |
|---|---|
| 1. Bridge | Metadata proxy, ID store, `OldIds` injection, artist refresh, backfill from existing tags. No UI yet. |
| 2. Tagging UI | Fix Lidarr's unmatched albums in a browser: an inbox fed by Lidarr, multi-source candidate search through beets, choosing, writing tags in place with plugin steps, then recording the ID and refreshing Lidarr. Also works on a folder without Lidarr. |
| 3. Source-only releases | Turn a beets candidate that MusicBrainz doesn't have into an extra release of the right Lidarr album, so a pressing that only Discogs knows about becomes selectable in Lidarr. |

The backfill runs inside Downbeet (`downbeet backfill`, or `POST /api/backfill`). For every album
Lidarr has files for, it reads the release tag on those files through the path mapping. Where the
files agree on a value other than the release Lidarr matched, it records the pair. It never writes to
files and never overwrites an existing mapping, and `--dry-run` only reports. beets writes the chosen
release's ID into `MUSICBRAINZ_ALBUMID` whatever the source, which is also the tag Lidarr reads, so
that's the only tag that matters.

For albums Lidarr hasn't matched at all, `downbeet propose` asks Lidarr what it would import from
each folder of unmatched files. Where Lidarr picks an album but rejects it only on the album score,
with the album ID among the reasons, the files' tag value against Lidarr's chosen release becomes a
proposal. Proposals wait in a review list until accepted with `downbeet proposals accept`, and
nothing is ever imported by Downbeet. Lidarr's own rescan after the refresh does the matching.

Phase 1 is useful on its own for a library that beets has already tagged. Once the backfill has run,
Lidarr matches every album whose tags carry a Discogs or other non-MusicBrainz ID to the release
you recorded, including albums whose names or track lists differ too much to match on their own.

## Open questions

- **Driving beets.** Decided in
  [ADR 0001](docs/decisions/0001-drive-beets-as-a-tagger-from-a-supervised-worker-process.md).
  Candidates come from beets' autotagger directly. A choice is applied through beets' own
  `ImportSession`, run for one folder with the chosen release as its only search ID, so plugins
  behave exactly as in `beet import`. All of it runs in a supervised worker process.
- **Stack.** Decided. The backend is Python with FastAPI, because beets is Python. The frontend is a
  React single-page app with shadcn/ui, served by FastAPI, talking to a JSON API with Server-Sent
  Events for progress ([ADR 0003](docs/decisions/0003-build-the-ui-as-a-react-single-page-app-with-shadcn-ui.md)).
- **Authentication.** Downbeet will usually sit behind a reverse proxy on a home network, but it
  should still have some form of login.

## Prior art

- [beets](https://github.com/beetbox/beets) does all the tagging.
- [beets-flask](https://github.com/pSpitzner/beets-flask) is a complete web front end for beets and
  its library. Downbeet doesn't try to replace it. The two work together, because Downbeet's backfill
  learns from the tags whatever wrote them.
- [Lidarr](https://github.com/Lidarr/Lidarr) and
  [LidarrAPI.Metadata](https://github.com/Lidarr/LidarrAPI.Metadata) define the metadata API the
  proxy implements.
- [Tubifarry](https://github.com/TypNull/Tubifarry) adds other metadata sources inside Lidarr
  through its plugin system. Downbeet takes the opposite route and leaves Lidarr unmodified.

## Name

The downbeat is the first beat of the bar, where everything lines up. Downbeet is where your
library lines up.
