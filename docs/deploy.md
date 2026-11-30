# Deploying Downbeet beside Lidarr

This guide sets up phase 1, the Lidarr bridge. When it's done, Lidarr matches files that beets
tagged from Discogs or any other source to the release you chose, and you can turn it off again in
one step.

Downbeet sits between Lidarr and Lidarr's metadata server. It passes every response through and adds
the IDs it has recorded to each release's `OldIds`. See the README for why that works.

## What you need

- Lidarr 3.1.6.5079. Other versions probably work, but see [Upgrading Lidarr](#upgrading-lidarr).
- Docker with Compose.
- Lidarr's API key, from Lidarr's Settings > General.
- A library that beets has tagged. beets writes the chosen release's ID into the
  `MUSICBRAINZ_ALBUMID` tag whatever the source, for example a Discogs release number. That's the
  tag Lidarr reads and the one Downbeet learns from.

## 1. Run the container

The image is `ghcr.io/ryan-jan/downbeet`, tagged with each release's version (`0.1.0`), its minor
version (`0.1`) and `latest`. Pin a version, such as `DOWNBEET_VERSION=0.1` in `.env`, and read the
[release notes](https://github.com/ryan-jan/downbeet/releases) before moving to a new one.
[`deploy/compose.yaml`](../deploy/compose.yaml) runs it beside a new Lidarr.

```sh
cd deploy
cp .env.example .env    # set MUSIC_DIR, PUID, PGID and LIDARR_API_KEY
docker compose up -d
```

With a Lidarr you already run, copy only the `downbeet` service into its Compose file, so both share
a network, and set `LIDARR_API_KEY` to Lidarr's existing key.

### Settings

Downbeet reads environment variables prefixed `DOWNBEET_`.

| Variable | Default | Purpose |
|---|---|---|
| `DOWNBEET_LIDARR_URL` | unset | Lidarr's address from Downbeet's container, such as `http://lidarr:8686`. Unset turns the Lidarr features off. |
| `DOWNBEET_LIDARR_API_KEY` | unset | Lidarr's API key. Required with the URL. Never logged. |
| `DOWNBEET_PATH_MAPPINGS` | `{}` | Lidarr's library path and where Downbeet sees it, as JSON, such as `{"/data/media/music": "/music"}`. |
| `DOWNBEET_DATA_DIR` | `/data` | Where Downbeet keeps its database. Mount a volume here. |
| `DOWNBEET_PORT` | `8338` | The port to listen on. |
| `DOWNBEET_METADATA_PORT` | unset | Serve Lidarr's metadata API on this port instead of the main one. See below. |
| `DOWNBEET_SESSION_DAYS` | `30` | How long a browser stays signed in. |
| `DOWNBEET_COOKIE_SECURE` | automatic | Force the session cookie's Secure flag on or off. By default it's on over HTTPS, including behind a proxy that sends `X-Forwarded-Proto`. |
| `DOWNBEET_AUTH_PROXY_HEADER` | unset | Trust this header, such as `Remote-User`, as the signed-in user. Off by default. |
| `DOWNBEET_AUTH_PROXY_NETWORKS` | loopback | The addresses that header is trusted from, as a JSON list, such as `["172.18.0.0/16"]`. |
| `DOWNBEET_TOKEN` | unset | An API token for the `downbeet` command. |
| `DOWNBEET_REFRESH_DEBOUNCE_SECONDS` | `5` | How long to collect mapping changes before asking Lidarr to refresh the artists. |
| `DOWNBEET_METADATA_UPSTREAM_URL` | `https://api.lidarr.audio/api/v0.4` | Lidarr's metadata server. |
| `DOWNBEET_METADATA_INJECT` | `true` | `false` makes Downbeet a pure pass-through, for debugging. |
| `DOWNBEET_BEETS_CONFIG_DIR` | unset | The folder holding your beets `config.yaml`. Unset turns tagging off. |
| `DOWNBEET_TAGGING_ROOTS` | path mappings | Folders Downbeet may tag, as a JSON list, such as `["/music"]`. |
| `DOWNBEET_TAGGING_PREVIEW_TIME_LIMIT` | `180` | Seconds a candidate search may take before it's stopped. |
| `DOWNBEET_TAGGING_APPLY_TIME_LIMIT` | `600` | Seconds an apply may take before it's stopped. |
| `DOWNBEET_LIDARR_SCAN_INTERVAL_MINUTES` | `0` (off) | How often to ask Lidarr about unmatched files for the inbox and proposals. |
| `DOWNBEET_WATCH_FOLDERS` | `[]` | Folders whose new album folders join the inbox, as a JSON list. |
| `DOWNBEET_WATCH_STABLE_SECONDS` | `300` | How long a new folder must stay unchanged before it's added. |
| `DOWNBEET_WEBHOOK_SECRET` | unset | Turns on the Lidarr webhook. Never logged. |
| `DOWNBEET_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. Logs are JSON on stdout. |

### Users and volumes

The container runs as UID and GID 1000 unless you set `user:` in Compose, or `--user`. Use the user
that owns your music, which matters for NFS shares where root has no access. For the Lidarr bridge
alone, mount the music read-only, because the bridge never writes to it. Tagging writes tags in
place, so it needs the music mounted read-write. The `/data` volume must be writable by that user.
A bind mount to a directory that user owns is simplest.


### Check it's running

```sh
curl -s localhost:8338/healthz
```

Expect `"lidarr": {"configured": true, "reachable": true, ...}`. The status is `warning` until the
next step, because Lidarr still uses its own metadata server.

### Sign in

The UI and admin API need signing in, because Downbeet writes tags to your library and holds
Lidarr's API key. Open `http://<host>:8338` straight away. With no accounts yet, the first visitor
creates one, so do it before anyone else on your network can. That account can add others under
Settings. Everyone with an account can do everything.

The `downbeet` command needs an API token. Create one under Settings, put it in `.env` as
`DOWNBEET_TOKEN`, and run `docker compose up -d` again so the container picks it up. Scripts send a
token as `Authorization: Bearer <token>`.

Lidarr's routes stay open, because Lidarr can't sign in. They're `/metadata`, `/healthz` and the
webhook, which checks its own secret.

#### Behind a reverse proxy with single sign-on

If a proxy such as Authelia or oauth2-proxy already signs people in, Downbeet can trust the user
header it sends. Set `DOWNBEET_AUTH_PROXY_HEADER` to the header's name, such as `Remote-User`, and
`DOWNBEET_AUTH_PROXY_NETWORKS` to the addresses the proxy connects from. Downbeet ignores the header
from anywhere else, so nobody can sign in by sending it themselves. Make sure Downbeet's port is only
reachable through the proxy. A user the proxy signs in gets an account the first time, for their
API tokens, and can't sign in without the proxy.

## 2. Point Lidarr at Downbeet

Lidarr 3.1.6's UI doesn't show the metadata source setting, so set it through Lidarr's API. Use the
address Lidarr uses to reach Downbeet, which on a shared Compose network is the service name.

```sh
LIDARR=http://localhost:8686
KEY=your-lidarr-api-key

set_metadata_source() {
  curl -fsS -H "X-Api-Key: $KEY" "$LIDARR/api/v1/config/metadataprovider" \
    | jq --arg src "$1" '.metadataSource = $src' \
    | curl -fsS -X PUT -H "X-Api-Key: $KEY" -H "Content-Type: application/json" \
        -d @- "$LIDARR/api/v1/config/metadataprovider/1"
}

set_metadata_source http://downbeet:8338/metadata
```

Check it worked.

```sh
curl -s localhost:8338/healthz | jq '{status, lidarr}'
```

The status should be `ok` with `"points_at_downbeet": true`. Searching for an artist in Lidarr should
then show `GET /metadata/search` in `docker compose logs downbeet`.

### A separate port for Lidarr

Lidarr calls `/metadata` without credentials, so it's open whatever else needs signing in. It only
passes Lidarr's metadata through with your mappings added, but you may still want it reachable from
Lidarr alone. Set `DOWNBEET_METADATA_PORT`, such as `8339`, and point Lidarr at
`http://downbeet:8339/metadata` instead. `/metadata` then only answers on that port, and the port
serves nothing else but `/healthz`. Don't publish it at all if Lidarr shares Downbeet's Compose
network, or restrict it to Lidarr's address with a firewall. `/healthz` warns if Lidarr still points
at the main port.

## 3. Run the backfill

The backfill reads the release tag on every album Lidarr has files for. Where the files agree on a
value other than the release Lidarr matched, it records the pair. It never writes to files and never
overwrites a mapping. Start with a dry run.

```sh
docker compose exec downbeet downbeet backfill --dry-run
```

Each line shows an outcome, the album and the ID. `would_add` lines are what a real run records.
`skipped` lines give a reason, such as files that disagree or have no tag. If every album is skipped
with "can't read the files", check `DOWNBEET_PATH_MAPPINGS`.

```sh
docker compose exec downbeet downbeet backfill
docker compose exec downbeet downbeet mappings list
```

Downbeet then asks Lidarr to refresh each artist that gained a mapping, a few seconds after the run.
Lidarr's Activity > Tasks shows them as "Refresh Artist".

You can also add a mapping by hand, for example for a release you know.

```sh
docker compose exec downbeet downbeet mappings add 3064618 --source discogs \
  --release e9a123bd-711f-4e19-a06f-5aff5330daa8 \
  --album 48140466-cff6-3222-bd55-63c27e43190d \
  --artist 8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11
```

## 4. Confirm an album imports

Pick an album whose files carry a Discogs release number in `MUSICBRAINZ_ALBUMID`, which now has a
mapping. Import a copy of it. Put the copy in a folder Lidarr can see, named `Artist - Album (Year)`,
and ask Lidarr to scan it.

```sh
curl -fsS -X POST -H "X-Api-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"name": "DownloadedAlbumsScan", "path": "/downloads/Portishead - Dummy (1994)", "importMode": "Copy"}' \
  "$LIDARR/api/v1/command"
```

It should import onto the release you mapped. In Lidarr, the album's selected release becomes that
one. With Lidarr's log level at Debug (Settings > General > Logging), Lidarr's log shows
`Selecting release from consensus ForeignReleaseId [<your ID>]` followed by the mapped release.
Without Downbeet, the same files import onto whichever release Lidarr prefers, or not at all if
anything else about them differs.

## 5. Albums Lidarr hasn't matched

The backfill only covers albums Lidarr has matched. For the files it couldn't place, Downbeet asks
Lidarr what it would import from each folder. Where Lidarr picks an album and release but turns it
down only on the album score, partly because of the album ID, Downbeet proposes the files' tag value
as a mapping for that release. Nothing is recorded or imported until you accept a proposal. The
browser UI's Proposals page does the same as these commands, with "Scan Lidarr" and checkboxes to
accept or reject several at once. Its Mappings page lists every recorded ID, with a link to the album
in Lidarr.

```sh
docker compose exec downbeet downbeet propose
docker compose exec downbeet downbeet proposals list
docker compose exec downbeet downbeet proposals accept 3 7    # or --all
docker compose exec downbeet downbeet proposals reject 5      # never proposed again
```

Check each proposal's album and release before accepting it. A proposal is Lidarr's best guess at
the release, which may be a different pressing of the same album from the one you tagged. Accepting
records the mapping and asks Lidarr to refresh the artist. Lidarr then rescans its unmatched files
and imports the album, as long as its "Rescan Artist Folder after Refresh" setting isn't Never.

## 6. Tagging with beets

Downbeet can tag albums with beets' autotagger, in the browser at `http://<downbeet>:8338/` or through
its API. It uses beets as a tagger only, and never keeps a beets library.

1. Put a beets `config.yaml` in a folder and mount it read-only, as the example does at
   `/config/beets`. Your existing beets config works. Downbeet reads its sources, plugins, matching
   weights and tokens, and ignores `library`, `directory`, `move` and `copy`.
2. Set `DOWNBEET_BEETS_CONFIG_DIR` to that folder inside the container.
3. Mount the music read-write, because tagging writes tags in place. Downbeet only tags folders
   inside `DOWNBEET_TAGGING_ROOTS`, which defaults to the Downbeet side of
   `DOWNBEET_PATH_MAPPINGS`.

The image includes beets with the `discogs`, `fetchart`, `embedart` and `lastgenre` plugins, plus
`musicbrainz`, which beets enables by default. A minimal config looks like this.

```yaml
plugins: [musicbrainz, discogs, fetchart, embedart, lastgenre]
discogs:
  user_token: your-discogs-token   # Discogs > Settings > Developers
fetchart:
  auto: yes
embedart:
  auto: yes
```

The Discogs plugin needs `user_token`. Without it, beets starts an interactive login that would never
finish, so Downbeet refuses to start tagging and says why on `/healthz`. `/healthz` also warns about
any plugin in the config that failed to load, because beets otherwise carries on without it.

```sh
curl -s localhost:8338/api/tagging/status | jq '{worker, missing_plugins}'
```

An album is the audio files in its folder, plus any in disc folders one level down whose names start
with a disc marker, such as `CD1`, `Disc 2` or `Disc 1 - Live`. Downbeet tags them together as one
album. Audio anywhere else in the folder, such as a `Bonus` folder or a disc folder's own
subfolder, is probably another album, so Downbeet refuses the folder and says where. Open that album
on its own instead.

beets runs in a worker process of its own, so a slow or stuck plugin can't hold up the metadata proxy
Lidarr depends on. A search that takes longer than `DOWNBEET_TAGGING_PREVIEW_TIME_LIMIT` (180 s), or
an apply longer than `DOWNBEET_TAGGING_APPLY_TIME_LIMIT` (600 s), is stopped and the worker replaced.

fetchart saves `cover.jpg` next to the files. Lidarr only writes its own album art when its Kodi
metadata writer is on, which it isn't by default, and names it `folder.jpg`. With Kodi metadata on,
though, Lidarr counts `cover.jpg` as one of its own album images. To keep art only inside the files,
set `embedart: remove_art_file: yes`.

## 7. The inbox

The inbox lists albums waiting to be tagged, in the browser UI and at `GET /api/inbox`. Open an album
from it to search for candidates, compare them with your files, and apply one. Keyboard shortcuts
work like beets' prompts: `j` and `k` choose a candidate, `a` applies it, `/` searches by release ID,
`s` skips the album and `n` moves to the next open one. The inbox is in artist then album order, and
"Continue" opens the first open album, which is where you left off. One folder is one item,
whichever of these found it.

A Discogs candidate needs one more decision before it can be applied, which ADR 0002 explains.
Downbeet looks for the MusicBrainz release that's the same pressing, first through the release's
Discogs link in MusicBrainz, then its barcode, then its catalogue number. Choose one of the releases
it finds (`1` to `9`), or say MusicBrainz has none (`0`). Nothing is chosen for you, even when there's
only one. With a MusicBrainz release, the files get Discogs' metadata and that release's MusicBrainz
IDs, the Discogs release ID goes into a `DISCOGS_RELEASE_ID` tag, and Downbeet asks Lidarr to refresh
the artist so it matches the files itself. Downbeet refuses a release whose track count or track
lengths don't fit the files, before it writes anything. With no MusicBrainz equivalent, the files
keep the Discogs ID in the MusicBrainz tags. If Lidarr has the album, either add the release to it as
a release of its own (see section 9), or choose which of its releases they should match, and
Downbeet records a mapping for the bridge. Then it refreshes the artist. Either way it waits
for the rescans Lidarr queues itself, and only asks for one of the album's folder if files are still
unmatched afterwards, because two rescans of the same new files make Lidarr fail one of them.

* **Lidarr's unmatched albums.** Whenever you run `downbeet propose`, and every
  `DOWNBEET_LIDARR_SCAN_INTERVAL_MINUTES` if you set it, Downbeet asks Lidarr what it would do with
  each folder of unmatched files. The schedule is off by default, because each scan asks Lidarr about
  every such folder, which is slow on a large library. Run one by hand first to see how long it
  takes. Folders that make a good proposal wait in the proposals list. The rest go into the
  inbox with Lidarr's guess at the album and release, where it has one. An item leaves the inbox once
  Lidarr matches its files, and comes back if they become unmatched again.
* **Rejected proposals.** Rejecting a proposal puts its album in the inbox, because Lidarr's guess
  was wrong.
* **A watched folder,** for use without Lidarr. Set `DOWNBEET_WATCH_FOLDERS`, for example
  `["/music/incoming"]`. A new album folder is added once its files have stopped changing for
  `DOWNBEET_WATCH_STABLE_SECONDS` (300). Watched folders count as tagging roots.
* **Lidarr's webhook,** off unless `DOWNBEET_WEBHOOK_SECRET` is set. In Lidarr, add a Webhook
  connection (Settings > Connect) with the URL
  `http://downbeet:8338/api/inbox/lidarr-webhook?secret=<your secret>`, or put the secret in its
  password field instead, and tick "On Release Import" and "On Import Failure". Import failures are
  the useful ones, since they're downloads Lidarr couldn't match. Downbeet redacts the secret from its
  logs.
* **By hand,** with `POST /api/inbox` and a folder inside a tagging root.
* **The library,** for tagging albums Lidarr has already matched again, for example to move them onto
  Discogs pressings. See below.

Skipping an item (`POST /api/inbox/{id}/skip`) keeps it out of the inbox for good, and reopening it
(`POST /api/inbox/{id}/reopen`) brings it back. Starting a candidate search for an item's folder
marks it in progress, and applying a candidate marks it tagged.

## 8. A pass through the library

The library page lists every album Lidarr has files for, with the release ID its files carry. It
reads from an index, so listing it never touches Lidarr or your files. "Scan library" (or
`POST /api/library/scan`) rebuilds the index. It asks Lidarr for its albums and files and reads one
file of each album, so it takes a while on a large library. Run it again after big changes.

Filter by artist, by name, or by whether an album was tagged from a source other than MusicBrainz.
"Not from another source yet" finds the albums a move to Discogs hasn't reached. Queue one album, or
every album matching the filters, and they go into the inbox in artist and album order. Queueing
asks no metadata source anything. Candidates are only searched when you open an album, because
Discogs allows about 60 requests a minute. An album you've already tagged or skipped stays as it is,
however often it's queued again.

## 9. Extra releases

Some pressings have no MusicBrainz equivalent, such as a vinyl reissue that drops a track. Downbeet
can add one to its Lidarr album as a release of its own (ADR 0004), so Lidarr shows the pressing your
files really are and matches them to it. Downbeet stores a snapshot of the release and serves it
from its own database, so Lidarr never waits on Discogs. Albums without one are unchanged.

To add one, tag the album from the pressing, say MusicBrainz has no equivalent, and choose "Add it to
Lidarr as its own release". Downbeet checks the choice before writing any tags, builds the release
from the same Discogs data it tags the files with, and stores it before Lidarr refreshes. Recordings
and missing track lengths are borrowed from the album's MusicBrainz releases where titles match. The
job's notes say whether Lidarr matched the files to the new release and selected it, or why not.

The mappings page lists extra releases, and `/api/extra-releases` lists, adds and deletes them.
Downbeet asks Lidarr to refresh the artist after each change. A source ID is either an extra release
or a mapping, never both.

Downbeet refuses to delete an extra release while Lidarr has files on any of its tracks. Lidarr would
drop the release, switch the album to another one and scatter the files, some onto the wrong release
and the rest unmapped. Retag the files or delete them in Lidarr first. Without a connection to Lidarr,
Downbeet can't check, so deleting needs `force=true`. Forcing never overrides Lidarr reporting files.

## Rolling back

Clear Lidarr's metadata source.

```sh
set_metadata_source ""
```

Lidarr returns to its own metadata server straight away. You can then stop Downbeet. Lidarr keeps the
old IDs it has already stored until it next refreshes each artist, and then drops them. Nothing
breaks in between. Those releases just keep matching the extra IDs for a while. Mappings stay in
Downbeet's database, so pointing Lidarr back at Downbeet later restores them on the next refresh.

Extra releases don't survive a rollback. Lidarr's own metadata server doesn't know them, so the next
refresh of each artist drops them and scatters the files on them, as deleting one would. Before
rolling back, retag those albums to a MusicBrainz release, or accept that Lidarr will show their
files as unmapped. Pointing Lidarr back at Downbeet and refreshing recovers them, as long as
Downbeet's database still has them, so back up the data directory too.

## Upgrading Lidarr

Downbeet implements Lidarr's metadata API, which is internal to Lidarr and not published. It has been
stable for years, but a Lidarr release could change it. Pin Lidarr's image to an exact version, as the
example does, and before upgrading:

1. Run the new Lidarr version beside a copy of your configuration, pointed at Downbeet.
2. Refresh an artist with a mapping and check that the release's old IDs reach Lidarr, by importing an
   album as in step 4.
3. Watch `docker compose logs downbeet` for upstream errors during the refresh.

If something breaks after an upgrade, roll back as above. Lidarr then works as it did before
Downbeet.
