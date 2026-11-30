# CLAUDE.md

Downbeet is a web UI for tagging music with beets, with an optional bridge that teaches Lidarr
about the releases you chose. `README.md` is the design. Read it before starting any issue. Issue
#1 is the roadmap and lists the order of work.

## Running, testing and linting

The project uses [uv](https://docs.astral.sh/uv/). It needs Python 3.11.5 or later, below 3.16,
which matches beets.

```sh
uv sync                          # create .venv with runtime and dev dependencies
uv run downbeet serve            # run the app on 127.0.0.1:8338
curl localhost:8338/healthz      # {"status":"ok","version":"..."}

uv run pytest                    # tests
uv run ruff check                # lint (add --fix to apply fixes)
uv run ruff format               # format
uv run mypy src tests            # strict type checks

uv run pre-commit install        # once per clone
uv run pre-commit run --all-files
```

CI (`.github/workflows/ci.yml`) runs the linter, formatter check and mypy once, the tests on every
supported Python version, and builds and smoke-tests the image. It runs on pull requests, and on
pushes to `main` through the release workflow. It uses `uv sync --locked`, so commit `uv.lock`
whenever dependencies change. Add dependencies with `uv add` (or `uv add --dev`) rather than
editing `pyproject.toml` by hand.

## Frontend

The browser UI is a React app in `frontend/` (ADR 0003), built with Vite and npm, using shadcn/ui on
Tailwind, TanStack Router (file-based routes in `frontend/src/routes`) and TanStack Query. Its build
goes into `src/downbeet/web/dist`, which is gitignored, and FastAPI serves it at `/`
(`src/downbeet/web.py`).

```sh
cd frontend
npm ci
npm run dev        # Vite on :5173, proxying /api and /healthz to a Downbeet on :8338
npm test           # Vitest
npm run lint       # oxlint
npm run build      # vite build, then tsc type checks
npm run api        # regenerate openapi.json and src/api/schema.d.ts after changing the API
```

The API types in `src/api/schema.d.ts` are generated from the backend's OpenAPI schema
(`downbeet openapi`), never written by hand. Run `npm run api` after changing an endpoint or model and
commit both files. CI fails if they've drifted. `openapi-typescript` runs through `npx` because it
needs TypeScript 5 and the project uses TypeScript 7. Add shadcn/ui components with
`npx shadcn@latest add <name>`. They're Base UI based, so triggers take a `render` prop rather than
`asChild`.

## Releases

Releases are automatic, as in otterwiki-holt. Every push to `main` runs CI and then
[semantic-release](https://semantic-release.gitbook.io) (`release.config.mjs`,
`.github/workflows/release.yml`), which works out the next version from the Conventional Commits
since the last tag. `feat` gives a minor release, `fix` a patch, and `docs`, `chore`, `ci`, `test`
and `refactor` give no release. While Downbeet is 0.x, a breaking change also gives a minor release.

A release sets the version in `pyproject.toml` and `uv.lock` with `uv version`, commits them as
`chore(release): x.y.z [skip ci]`, tags `vx.y.z`, creates a GitHub release with notes, and publishes
the image to `ghcr.io/ryan-jan/downbeet` as `x.y.z`, `x.y` and `latest`. Never change the version by
hand. `package.json` holds the release tooling only, and the workflow runs it on Node 26.

A release pushes its `chore(release)` commit to `main` after yours, so a local `main` falls behind
after every `feat` or `fix`. Run `git pull --rebase origin main` before each push.

## Configuration

Settings live in `src/downbeet/settings.py`. Each field can be set by an environment variable
prefixed `DOWNBEET_` (for example `DOWNBEET_PORT=9000`) or by a key in a TOML file named by
`DOWNBEET_CONFIG_FILE` or `downbeet serve --config`. Environment variables win over the file.
Unknown keys in the file are an error, so typos fail loudly.

When an issue needs a new setting, add a field to `Settings` with a default and a description. Group
related settings in a nested model once there are several of them.

## Package layout

```text
src/downbeet/
  __init__.py   package version
  app.py        create_app(), the FastAPI app factory and its routes
  cli.py        the `downbeet` command (click). `mappings` calls /api/mappings, never the DB
  log.py        structlog setup, which also routes uvicorn and stdlib logging to stdout
  settings.py   pydantic-settings model
  metadata/     Lidarr's metadata API under /metadata
    proxy.py    the six routes Lidarr calls
    inject.py   adds recorded IDs to album OldIds, extra releases to albums, and changed albums
                and artists to the recent/artist and recent/album feeds
    upstream.py pooled httpx client for the upstream metadata server, created in the app lifespan
  store/        Downbeet's SQLite database in the data directory
    db.py       connections, write transactions (BEGIN IMMEDIATE) and versioned migrations
    mappings.py source ID -> Lidarr release mappings, their rules and the change log
    extra_releases.py  source-only pressings served as releases of their album (ADR 0004), as
                Lidarr-shaped snapshots. One ID, one role with mappings
    proposals.py proposals waiting for review. A rejected one is never proposed again
    inbox.py    inbox items. One folder is one item, with every source that found it. Pass order
    library.py  the library index the scan replaces, listed and filtered without Lidarr
    auth.py     accounts (argon2id), sessions and API tokens, stored as SHA-256 hashes
  lidarr/       Lidarr's v1 API, optional (on when DOWNBEET_LIDARR_URL is set). Never its database
    client.py   async client. Errors name the method and path only, never the API key
    models.py   pydantic models with only the fields Downbeet uses
    refresh.py  debounced, per-artist RefreshArtist after mapping changes
    paths.py    PathMapper between Lidarr's paths and Downbeet's
  backfill.py   records mappings from the release tags of files Lidarr already matched (read only)
  proposals.py  suggests mappings for unmatched albums from Lidarr's manual import answers
  jobs.py       JobRunner and run_reporting, shared by the backfill and the proposal scan
  inbox.py      fills the inbox: InboxFeed (Lidarr scan, rejected proposals, webhook), FolderWatcher
  folders.py    what an album folder is (audio in it and in disc folders such as CD1), and
                check_folder against the tagging roots, shared by tagging and the inbox
  auth.py       who's asking: session cookie, API token or trusted proxy header. require_user
  ports.py      PortSplit, which keeps /metadata on DOWNBEET_METADATA_PORT when that's set
  library.py    library scan (Lidarr albums with files, one file read each) and queueing to the inbox
  tags.py       custom tags such as DISCOGS_RELEASE_ID, readable without beets
  release_builder.py  builds an extra release (ADR 0004) from another source's release, with stable
                UUIDv5 IDs, borrowing recordings and lengths from the album's MusicBrainz releases
  handoff.py    after an apply, refreshes Lidarr or records a bridge mapping. Lidarr's view of matches
  tagging/      beets as a tagger (ADR 0001), optional (on when DOWNBEET_BEETS_CONFIG_DIR is set)
    worker.py   runs in the worker process: init, preview (tag_album), match_musicbrainz (ADR 0002),
                apply (ImportSession.run, then MusicBrainz IDs over another source's), extra_release
    supervisor.py spawns the worker, one call at a time, kills and replaces it on hang or crash
    service.py  folder checks against the tagging roots, in-memory jobs, events for SSE
    models.py   results shared by the worker and the API
  api/          Downbeet's own HTTP API. Everything but health, auth and the webhook needs signing in
    auth.py     /api/auth: status, first-run setup, sign in and out, password, users, API tokens
    health.py   /healthz. Lidarr problems are warnings with a 200, never a failed health check
    mappings.py /api/mappings, which asks for a refresh after each change
    extra_releases.py /api/extra-releases. Refuses to delete one Lidarr has files on
    backfill.py /api/backfill, which starts a backfill in the server and reports on it
    proposals.py /api/proposals: scan, list, accept and reject
    tagging.py  /api/tagging: preview, match, apply, jobs and their SSE events, status
    inbox.py    /api/inbox: list, next, add, skip, reopen, and the Lidarr webhook
    library.py  /api/library: list, artists, scan, queue
tests/
  conftest.py   shared fixtures (settings, app, client signed in with a token, anonymous) and env
                isolation. signing_in.py signs in clients a test builds itself
  fixtures/     recorded upstream responses, kept byte-for-byte (excluded from whitespace hooks)
deploy/         example compose.yaml and .env for running beside Lidarr (docs/deploy.md)
Dockerfile      multi-stage uv build, runs `downbeet serve` as UID 1000 by default
frontend/       the browser UI (see Frontend below)
  src/routes/   pages, as TanStack Router file routes
  src/components/  shared components, with shadcn/ui's in components/ui
  src/lib/      jobs (SSE), hotkeys, compare, ID and confirmation helpers, with Vitest tests
dev/            throwaway spike environments, excluded from ruff
tests/beets_sample.py and tests/fixtures/beets/  sample album and recorded MusicBrainz and Discogs
                responses. Re-record with dev/beets-tagger/record_fixtures.py (`extra` records
                only the Discogs vinyl the extra release tests use)
docs/spikes/    spike write-ups
```

New components from the README (metadata proxy, ID store, Lidarr client and so on) get their own
module or subpackage under `src/downbeet/`, with routers mounted in `create_app()`.

Schema changes are new entries appended to `MIGRATIONS` in `store/db.py`. Never edit a released
entry. Migrations run when the app starts and when a CLI command opens the database.

Log through `structlog.get_logger(__name__)` and pass data as key-value pairs rather than formatting
it into the message, e.g. `log.info("release recorded", source_id=..., release_id=...)`.

## Conventions

- British English in prose, comments and docs.
- Conventional Commits for commit messages and pull request titles, e.g. `feat: add ID store`.
- Commit and push straight to `main`. There are no feature branches or pull requests. This
  overrides any general preference for branching first. Run the checks below before every push,
  since CI only reports after the commit has landed.
- Close the issue a commit finishes by ending the commit body with `Closes #<number>.`
- Keep each commit to its issue's scope. Note anything that belongs elsewhere as a comment or a
  new issue.
- Test behaviour, not implementation. Exercise the app through HTTP with the `client` fixture
  where you can.
- Mock every HTTP call to Lidarr or its metadata server in unit tests, using `respx`. Unit tests
  never touch the network.
- No secrets in the repo, logs or test fixtures. Use obviously fake values such as
  `test-api-key` in tests, and never log API keys or tokens.
- Code passes `ruff check`, `ruff format --check` and `mypy --strict` before it is committed.
