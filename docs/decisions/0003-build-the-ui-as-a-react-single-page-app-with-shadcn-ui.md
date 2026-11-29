---
status: "accepted"
date: 2026-11-29
decision-makers: Ryan Kowalewski
consulted: Claude Code
informed: contributors, through issue #14
---

# Build the UI as a React single-page app with shadcn/ui, served by FastAPI

## Context and Problem Statement

Downbeet needs a browser UI for the albums Lidarr couldn't match and for working through a library one
album at a time (#14). Its pages are interactive:

* candidate lists that update as a search streams progress over Server-Sent Events;
* a track-by-track compare view with highlighted differences;
* a confirmation step for the matching MusicBrainz release (ADR 0002);
* filter-heavy lists for the inbox and the library;
* keyboard shortcuts for beets-style choices and for moving to the next album.

It's a small, self-hosted tool with one or a few users, shipped as a single container. What should
the frontend be built with, and how should it reach the backend?

## Decision Drivers

* A responsive, keyboard-driven tagging flow, where the page reacts to streamed progress and
  selections without full reloads.
* Accessible components that work on a phone and in light and dark mode, without designing them from
  scratch.
* Types shared with the backend, so a changed API is caught at build time rather than in a browser.
* One container and one process to run. No separate frontend server in production.
* Familiar tools for the maintainer, who works in TypeScript and likes shadcn/ui.

## Considered Options

* React single-page app with shadcn/ui, Tailwind, TanStack Router and TanStack Query, built with Vite
* htmx with server-rendered Jinja templates
* Svelte or Vue single-page app

## Decision Outcome

Chosen option: "React single-page app with shadcn/ui, Tailwind, TanStack Router and TanStack Query,
built with Vite", because it suits an interactive, streaming, keyboard-driven flow best, shadcn/ui
gives accessible, themeable components the maintainer already likes, and generated types keep the UI
and API in step. Built to static files, it ships inside the existing container, and FastAPI serves it.

The details:

* **Layout.** The app lives in `frontend/`, a Vite project in TypeScript, with its own `package.json`
  managed by npm. The repository root's `package.json` stays release tooling only.
* **Components and styling.** shadcn/ui components, copied into `frontend/src/components/ui`, on
  Tailwind CSS v4. Dark mode follows the system by default, with a toggle.
* **Routing.** TanStack Router with file-based routes. Its type-safe search params suit the inbox and
  library filters.
* **Data.** TanStack Query for server state. Job progress comes from `EventSource` on the existing
  `/api/tagging/jobs/{id}/events` stream.
* **API types.** Generated from FastAPI's OpenAPI schema with `openapi-typescript`, and called through
  `openapi-fetch`. The schema and generated types are committed, and CI fails when they drift from the
  backend.
* **Serving.** `npm run build` writes static files that FastAPI serves at `/`, with a fallback to
  `index.html` for client-side routes. `/api`, `/metadata`, `/healthz` and `/docs` keep priority. In
  development, Vite's dev server proxies those paths to a running Downbeet.
* **Shipping.** The Dockerfile gains a Node build stage, and CI builds, lints and type-checks the
  frontend.

### Consequences

* Good, because the tagging flow can react instantly to streamed progress, selections and keyboard
  shortcuts.
* Good, because shadcn/ui's components are accessible and themeable, and live in the repository, so
  they can be changed freely.
* Good, because generated types turn an API change into a type error in the frontend.
* Good, because production stays one container and one process.
* Bad, because the project now has a JavaScript toolchain and dependencies to keep up to date,
  alongside Python's.
* Bad, because the image build gets a Node stage, which makes it slower. The final image only gains
  the built static files.
* Neutral, because the UI runs entirely in the browser, so authentication (#15) has to protect the API
  rather than individual pages.

### Confirmation

Increment 1 of #14 confirms it: the inbox, album, compare, search and apply pages built this way,
served by FastAPI from the container, with CI building the frontend and checking the generated types.

## Pros and Cons of the Options

### React single-page app with shadcn/ui, Tailwind, TanStack Router and TanStack Query, built with Vite

* Good, because it handles streamed updates, local selection state and keyboard shortcuts naturally.
* Good, because shadcn/ui gives accessible components that work at phone width and in dark mode.
* Good, because TanStack Router types routes and search params, and TanStack Query handles caching and
  refetching.
* Good, because it's the maintainer's preferred stack.
* Bad, because it adds a JavaScript build and toolchain.

### htmx with server-rendered Jinja templates

* Good, because it needs no JavaScript build, and keeps one language.
* Good, because it's light for simple, form-driven pages.
* Bad, because the compare view, streamed candidates and keyboard-driven selection mean a lot of
  client-side state, which htmx would push into ad hoc scripts.
* Bad, because there's no component library on the level of shadcn/ui, so accessible dialogs, menus and
  tables would be hand-built.
* Bad, because templates and API responses could drift with nothing to catch it.

### Svelte or Vue single-page app

* Good, because both are capable and produce small bundles.
* Neutral, because shadcn-style ports exist for both, but they trail the React original.
* Bad, because neither is the maintainer's preferred stack, which matters for a project with one
  maintainer.

## More Information

* The backend stays a JSON API with Server-Sent Events, as #12 set out, so the frontend can change
  without the backend changing.
* beets-flask, which Downbeet works alongside, also uses React with TanStack Router and Query, which is
  some evidence the combination suits a beets front end.
