---
status: "accepted"
date: 2026-11-29
decision-makers: Ryan Kowalewski
consulted: Claude Code (research and prototype)
informed: contributors, through issue #11
---

# Drive beets as a tagger from a supervised worker process

## Context and Problem Statement

Downbeet's tagging UI (phase 2) needs beets' autotagger in a web service. A user should get
candidates for a folder from every enabled source, search again by query or by a source's release
ID, choose one, and have it applied with the usual import plugins (artwork, genres and so on), all
without beets' terminal UI.

Downbeet is a Lidarr sidecar first, so Lidarr is the library. beets-flask already provides a full web
front end for beets and its library, and Downbeet works alongside it rather than replacing it. How
should Downbeet drive beets?

## Decision Drivers

* The metadata proxy must keep answering Lidarr while beets works, however slow or broken a beets
  plugin is.
* Plugins should behave exactly as in `beet import`, without Downbeet copying beets internals that
  then need maintaining.
* There should be no beets library to keep consistent, lock or migrate, because Lidarr owns the
  library and its paths.
* beets keeps its config and plugin instances in module-level globals, and its SQLite connections
  are per thread.
* Deployment should stay one container with no extra services for a small self-hosted tool.

## Considered Options

* Preview with the autotagger, apply through beets' own pipeline, in a supervised worker process
* Copy beets' pipeline into an async pipeline of our own, with an RQ queue on Redis
* Call the autotagger, metadata and plugins directly, in threads inside the API process
* Run `beet import` as a subprocess and script its prompts

## Decision Outcome

Chosen option: "Preview with the autotagger, apply through beets' own pipeline, in a supervised
worker process", because it runs every plugin exactly as `beet import` does without copying any
beets code, it keeps beets' global state and any misbehaving plugin away from the proxy, and the
prototype in `dev/beets-tagger/` showed it working end to end with no beets library left behind.

The approach has five parts.

* **Preview.** `beets.autotag.tag_album(Source.from_items(items), search_artist, search_name,
  search_ids)` gives ranked candidates without an import session. Searching again passes an artist
  and album, which beets only uses when both are set, or one or more source release IDs.
* **Apply.** A small `ImportSession` subclass runs beets' own `run()` for one folder, single-threaded
  (`threaded: no`), with `import.search_ids` set to the chosen release. The lookup stage then
  returns only that candidate, and `choose_match` returns the one whose `data_source` and
  `album_id` match the user's choice. `choose_item` skips, `should_resume` is false, and
  `get_duplicate_action` keeps. Every import stage and event fires as in `beet import`.
* **Library.** Each apply gets a throwaway beets library in a temporary file, deleted afterwards.
  It's a file, not `:memory:`, because beets opens one SQLite connection per thread and each
  `:memory:` connection is a separate empty database.
* **Config.** The worker reads the user's beets `config.yaml` (sources, plugins, weights, tokens)
  through `BEETSDIR`, then overrides it. It forces `threaded`, `write`, `copy`, `move`, the link
  options, `resume`, `incremental` and `quiet`, and the library path is set per job. Moving and
  copying are always off while the Lidarr bridge is on.
* **Process.** beets runs in a worker process that Downbeet starts with `spawn` and supervises, never
  in the API process. One process holds one beets configuration. A config change restarts the
  worker.

### Consequences

* Good, because plugins run exactly as in `beet import`, including fetchart, embedart and lastgenre,
  with no copy of beets' stages to keep in step with upstream.
* Good, because there's no shared beets database, so concurrent applies on different folders don't
  need a single writer, and the user's own beets library is never touched.
* Good, because a stuck, slow or crashing plugin, or an interactive prompt such as Discogs' OAuth
  flow, can't hold up the metadata proxy. The prototype's API-side heartbeat never paused for more
  than 0.11 s while beets worked.
* Good, because the worker process gives beets' globals a clean home. A config change is a worker
  restart, which took 1.5 to 1.7 s in the prototype, instead of beets-flask's reload and
  `sys.modules` patching.
* Bad, because applying looks the chosen release up again by ID. That cost 0.4 to 1.4 s in the
  prototype, against 13 s or so for a full preview, so it's a small price.
* Bad, because Downbeet must supervise the worker. `ProcessPoolExecutor` reports a dead worker as
  `BrokenProcessPool` and stays broken until replaced, and it can't cancel a hung task. #12 needs a
  small supervisor with job timeouts that kills and replaces the process.
* Bad, because each fresh library runs beets' schema migrations, which print "Created database
  backup" lines. Plugins also print to stdout, for example lastgenre's coloured genre diff. The
  worker has to send its output to Downbeet's logs.
* Neutral, because one worker means one beets configuration at a time, which suits a tool with one
  library.

### Confirmation

The prototype (`dev/beets-tagger/prototype.py` and `checks.py`, run against beets 2.14.1) confirms
the approach.

* It got candidates from MusicBrainz and Discogs for a sample rip of Portishead's *Dummy*, searched
  again by artist and album, and found Discogs release 3064618 by ID.
* It applied that Discogs candidate. The files gained `mb_albumid=3064618`, the Japanese catalogue
  number `POCD-1153` and the genre Trip Hop. fetchart saved `cover.jpg`, and embedart embedded
  216 KB of art in every file.
* It also applied a MusicBrainz candidate (`e9a123bd-…`), with the same result.
* In both cases the lookup at apply time saw only the chosen candidate, the files kept their inodes,
  and the throwaway library was deleted. The library path in the user's config was never created.

#12 confirms it again with automated tests against recorded source responses.

## Pros and Cons of the Options

### Preview with the autotagger, apply through beets' own pipeline, in a supervised worker process

* Good, because previews need no import session and no library.
* Good, because applies use beets' real pipeline, so plugin behaviour matches `beet import`.
* Good, because the proxy is isolated from beets' failures and globals.
* Bad, because Downbeet has to write a worker supervisor.
* Bad, because of the extra lookup by ID at apply time.

### Copy beets' pipeline into an async pipeline of our own, with an RQ queue on Redis

This is beets-flask's approach. It subclasses `ImportSession`, runs copies of beets' stages through
its own async pipeline, and runs previews and imports in RQ workers on Redis.

* Good, because it's proven in a working project, with persistent jobs.
* Good, because previews and imports can be resumed from stored state.
* Bad, because the copied stages drift from beets. beets-flask still overrides `resolve_duplicate`,
  which beets 2.14 replaced with `get_duplicate_action`, and forces copy mode.
* Bad, because its own docs call the async pipeline temporary and an antipattern.
* Bad, because it needs a Redis container, and a single import worker to protect a shared library
  database.

### Call the autotagger, metadata and plugins directly, in threads inside the API process

* Good, because it's the simplest to build, with no worker or library.
* Bad, because every plugin's import-time behaviour has to be wired up by hand, one plugin at a time,
  and plugins added later won't run.
* Bad, because a hung plugin, an interactive prompt or beets' global state can affect the metadata
  proxy that Lidarr depends on.

### Run `beet import` as a subprocess and script its prompts

* Good, because it's beets exactly as users run it.
* Bad, because candidates and choices would come from parsing terminal output, which is fragile and
  loses the structured candidate data the UI needs.
* Bad, because each call pays beets' start-up cost and can't share a loaded configuration.

## More Information

Answers to the questions in #11, from the prototype and from reading beets 2.14.1 and beets-flask.

* **Candidates from every source, and searching again.** `tag_album` asks every metadata source
  plugin. `search_artist` and `search_name` are only used together, and beets treats an empty string
  as a real search term, so blanks must be passed as `None`. `search_ids` overrides the text search.
  The default Discogs search returned only three vinyl pressings for *Dummy*, and the Japanese CD
  appeared only when searched by ID, so the UI needs a prominent "search by ID".
* **Applying without moving files.** `import.copy`, `move`, `link`, `hardlink` and `reflink` are
  forced off and `import.write` on. In the prototype the files kept their inodes, and the only new
  file was fetchart's `cover.jpg`.
* **Import plugins outside the CLI.** They run through beets' own `ImportSession.run()`, not through
  direct calls. fetchart, embedart and lastgenre can also be called on an `Album` directly
  (`art_for_album` with `_set_art`, `Album.set_art`, which sends `art_set` to embedart, and
  `_process`), which may be useful for a later "fetch art again" button.
* **Sharing a beets library safely.** There's nothing to share, because each apply gets its own
  throwaway library. beets' own locking only covers one `Library` object in one process.
* **Plugins that fail to load are skipped silently.** A badly formed fetchart `sources` setting made
  beets log an error and carry on without fetchart. Downbeet should compare the configured plugins
  with the loaded ones and report the difference, for example on `/healthz`.
* **Whether the lookup by ID returns the same candidate.** It does for both MusicBrainz and Discogs.
  Discogs IDs come back as integers and MusicBrainz IDs as strings, so Downbeet compares them as
  strings, together with `data_source`.
* **beets versions.** Support `>=2.14,<2.15` to start. 2.14 replaced `resolve_duplicate` with
  `get_duplicate_action`, so older versions need different hooks. Widen the range as releases are
  tested.
* **The Discogs plugin.** It needs `discogs.user_token`. Without one it starts an interactive OAuth
  prompt in its constructor, which would hang a worker. It writes the Discogs release ID into
  `album_id`, which becomes `mb_albumid` (`MUSICBRAINZ_ALBUMID`), the tag Lidarr reads. It also sets
  `discogs_albumid`, but only in beets' database, not in files.
* **Plugin dependencies in the image.** beets with the `discogs`, `fetchart`, `embedart` and
  `lastgenre` extras adds about 51 MB to a 22 MB environment, mostly numpy (22 MB, a core beets
  dependency) and Pillow (12 MB). Ship those four. Plugins with system dependencies, such as
  `replaygain`, `chroma` or ImageMagick-backed resizing, are left to a custom image for now.
* **Restarting the worker when the config changes.** Spawn a fresh process. Start-up and plugin
  loading took 1.5 to 1.7 s. A worker that dies mid-job breaks the pool, so the supervisor replaces
  it and fails the job.
* **Cover files when Lidarr owns the folder.** fetchart writes `cover.jpg` next to the files. Lidarr
  only writes album art when its Kodi metadata writer is enabled, which it isn't by default, and
  names it `folder.jpg`, so the names don't clash. But that writer's pattern for existing album
  images matches `cover.(jpg|png)`, so with Kodi metadata on, Lidarr may treat beets' file as one of
  its own. The deployment guide should mention it. Users who want no extra files can set embedart's
  `remove_art_file`.
* **The prototype** is in `dev/beets-tagger/`. `prototype.py` runs the preview, search and apply
  flow in a spawned worker process with an API-side heartbeat, and `checks.py` covers a MusicBrainz
  apply, a crashing worker and start-up time. They run with
  `uv run --no-project --python 3.13 --with 'beets[discogs,fetchart,embedart,lastgenre]==2.14.1'`.
