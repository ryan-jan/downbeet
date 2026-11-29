---
status: "accepted"
date: 2026-11-29
decision-makers: Ryan Kowalewski
consulted: Claude Code (research and prototype)
informed: contributors, through issue #18
---

# Write MusicBrainz IDs alongside another source's metadata when a matching release exists

## Context and Problem Statement

When beets tags an album from Discogs, it writes Discogs numbers into the MusicBrainz tags.
`MUSICBRAINZ_ALBUMID` gets the Discogs release ID, `MUSICBRAINZ_RELEASEGROUPID` the Discogs master,
the artist ID tags Discogs artist IDs, and the recording IDs are left empty.

Downbeet's bridge depends on that. Lidarr reads `MUSICBRAINZ_ALBUMID`, and Downbeet maps the Discogs
number onto a Lidarr release through `OldIds`. But it has two costs.

* Other software that reads MusicBrainz IDs, such as Navidrome, Jellyfin, Plex or ListenBrainz,
  loses its links.
* Lidarr depends on Downbeet for every such album. Without Downbeet, those albums still match by
  names and track lengths, but onto whichever release Lidarr prefers.

When someone tags an album from Discogs in Downbeet, what should go into the MusicBrainz ID tags?

## Decision Drivers

* Keep the metadata the user chose: Discogs' titles, label, catalogue number, country, artwork and
  so on.
* Let Lidarr match without Downbeet wherever possible, so the bridge isn't a single point of
  failure for most of a library.
* Keep MusicBrainz links working for other software.
* Never record a wrong pressing silently.
* Still handle pressings MusicBrainz doesn't have at all.

## Considered Options

* Keep beets' behaviour
* Discogs metadata with MusicBrainz IDs where a matching release exists
* A setting that chooses between the two

## Decision Outcome

Chosen option: "Discogs metadata with MusicBrainz IDs where a matching release exists", because it
keeps the user's chosen metadata, lets Lidarr match natively (at distance 0 in the prototype, against
0.014 through the bridge), and keeps MusicBrainz links for other software. It falls back to beets'
behaviour, and the bridge, only for pressings MusicBrainz doesn't have.

How it works:

* **Find the matching MusicBrainz release.** Look first for a MusicBrainz release linked to the
  chosen Discogs release (`/ws/2/url?resource=https://www.discogs.com/release/<id>&inc=release-rels`),
  then for releases of the same album with the Discogs release's barcode, then its catalogue number.
  The album's releases in Lidarr are offered too, so the user can pick any of them.
* **Always confirm.** The suggested release, or a short list when there are several, is shown on the
  compare page. Nothing is written until the user confirms it or picks another. That's one extra
  click, and it rules out a silently wrong pressing.
* **Apply, then write the IDs.** beets applies the Discogs candidate through its import pipeline, as
  ADR 0001 describes. The worker then fetches the confirmed release through beets' MusicBrainz plugin,
  maps the files to its tracks by disc and position, and writes `mb_albumid`, `mb_releasegroupid`,
  the album artist and artist IDs, `mb_trackid` (the recording) and `mb_releasetrackid`. It refuses,
  and offers the fallback, when the track counts differ or a track's length is more than 15 s out.
* **Keep the Discogs choice.** The Discogs release ID goes into a `DISCOGS_RELEASE_ID` tag (a Vorbis
  comment, an ID3 `TXXX` frame or an MP4 freeform atom), registered with `mediafile`, so the choice
  survives and can be shown or used to retag later.
* **Fall back when there's no match.** If the user confirms that no MusicBrainz release corresponds,
  the files keep beets' Discogs IDs, and Downbeet records a mapping so the bridge handles them.

### Consequences

* Good, because Lidarr matches these albums natively, at distance 0 with exact recording IDs, and
  keeps matching them if Downbeet is stopped or removed.
* Good, because Navidrome, Jellyfin, Plex and ListenBrainz keep their MusicBrainz links.
* Good, because the user still gets Discogs' metadata, and the Discogs release is recorded in its
  own tag.
* Good, because the bridge's job narrows to pressings MusicBrainz doesn't have and to libraries beets
  has already tagged with Discogs IDs. The backfill (#8) and proposals (#10) still cover those.
* Bad, because the user has to confirm a MusicBrainz release for every Discogs pick. Expect about a
  third of picks to have one clear suggestion, a third a short list, and a third none.
* Bad, because Downbeet now writes tags beets didn't, after beets' pipeline has run. That's a step
  of its own to maintain, with its own tests.
* Neutral, because tracks that differ between Discogs and MusicBrainz, such as bonus tracks, send the
  album down the fallback rather than mixing two releases' IDs.

### Confirmation

The prototype `dev/beets-tagger/mbids_prototype.py` applied Discogs release 3064618, the Japanese CD
of Portishead's *Dummy*, to a sample rip.

* It found MusicBrainz release `e9a123bd-711f-4e19-a06f-5aff5330daa8` through its Discogs link and
  mapped all 11 tracks by position.
* The files ended up with Discogs' metadata (label Go! Beat, catalogue number `POCD-1153`, country
  Japan, Discogs' track titles, genre and artwork), the MusicBrainz release, release group and
  recording IDs, and `DISCOGS_RELEASE_ID=3064618`.
* The #3 Lidarr, using its own metadata server with no injected old IDs, imported the files onto
  release `e9a123bd` at distance 0, through `Selecting release from consensus ForeignReleaseId`.

#16 confirms it again end to end once it's built.

## Pros and Cons of the Options

### Keep beets' behaviour

* Good, because it's what beets already does, so there's nothing extra to build or maintain.
* Good, because it works the same for every pressing, whether MusicBrainz has it or not.
* Bad, because other software loses its MusicBrainz links.
* Bad, because every Discogs-tagged album depends on Downbeet to match in Lidarr.

### Discogs metadata with MusicBrainz IDs where a matching release exists

* Good, because Lidarr matches natively and other software keeps its links.
* Good, because the user's metadata choice is kept, and the Discogs release is recorded too.
* Bad, because each pick needs a confirmed MusicBrainz release.
* Bad, because it adds a step after beets' pipeline.

### A setting that chooses between the two

* Good, because people who want beets' exact behaviour could have it.
* Bad, because it doubles the paths to build and test, for a preference nobody has asked for yet.
  It can be added later without changing this decision.

## More Information

Answers to the questions in #18.

* **How reliable MusicBrainz's Discogs links are.** `dev/beets-tagger/mb_discogs_links.py` took the
  top six Discogs search results for each of ten albums. Only 12 of the 60 Discogs releases (20%)
  were linked from exactly one MusicBrainz release, and none from several.
  `mb_discogs_identifiers.py` then searched MusicBrainz for the other 48 by barcode, then catalogue
  number. Across all 60:
  * 20 (33%) resolved to exactly one release, by link (12) or by barcode or catalogue number (8);
  * 20 (33%) narrowed to a short list, usually because a barcode is shared by reissues or countries;
  * 20 (33%) found nothing, mostly cassettes, regional pressings, CD-R promos and bootlegs.

  Discogs search ranks obscure pressings highly, so a typical CD library will probably do better.
  Either way, the result is a suggestion for the user to confirm, never a silent choice.
* **Applying one candidate's metadata and another's IDs.** It works as a step after beets' import
  pipeline, inside the worker. `beets.metadata_plugins.album_for_id(mbid, "MusicBrainz")` returns the
  release with every track's recording and release-track IDs, and setting the item fields then
  calling `item.write()` writes them. No beets internals need changing.
* **Where the Discogs ID goes.** A `DISCOGS_RELEASE_ID` tag, the name other Discogs taggers commonly
  use, registered with `mediafile.MediaFile.add_field`. beets' own `discogs_albumid` lives only in
  its database, so it isn't an option.
* **What this means for the backfill and proposals.** Hybrid-tagged files carry their release's own
  MusicBrainz ID, so the backfill counts them as `matches_release` and records nothing, and Lidarr
  never needs a proposal for them. The backfill and proposals keep their job for Discogs-only
  pressings and for libraries tagged by beets before Downbeet. The backfill could also read
  `DISCOGS_RELEASE_ID` to show where an album's metadata came from, but it doesn't need to.
* **Other sources.** MusicBrainz also links releases to Bandcamp, Deezer and others, and barcodes
  work whatever the source, so the same approach extends beyond Discogs. Discogs comes first.
