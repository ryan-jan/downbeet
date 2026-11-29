"""The beets side of the #11 prototype. Everything here runs in the worker process.

beets keeps its config and plugins in module-level globals, so one process holds one beets
configuration. `init` loads it once when the worker starts. `preview` asks the autotagger for
candidates without any import session. `apply` runs beets' own import pipeline for one folder with
the chosen release as its only search ID, so plugins behave as in `beet import`, against a
throwaway library that's deleted afterwards.
"""

import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

AUDIO = {".flac", ".mp3", ".m4a", ".ogg", ".opus", ".wav", ".aiff"}


def init(beetsdir: str) -> None:
    # BEETSDIR must be set before beets' lazy config is first read.
    os.environ["BEETSDIR"] = beetsdir
    from beets import config, plugins

    config.read(user=True, defaults=True)
    # The tagger-only overrides, whatever the user's config says.
    config["threaded"].set(False)
    config["import"]["write"].set(True)
    config["import"]["copy"].set(False)
    config["import"]["move"].set(False)
    config["import"]["link"].set(False)
    config["import"]["hardlink"].set(False)
    config["import"]["reflink"].set(False)
    config["import"]["resume"].set(False)
    config["import"]["incremental"].set(False)
    config["import"]["quiet"].set(True)
    plugins.load_plugins()


def plugin_names() -> list[str]:
    from beets import plugins

    return sorted(p.name for p in plugins.find_plugins())


def _items(folder: str) -> list[Any]:
    from beets.library import Item

    paths = sorted(p for p in Path(folder).iterdir() if p.suffix.lower() in AUDIO)
    return [Item.from_path(str(p)) for p in paths]


def _candidate(match: Any) -> dict[str, Any]:
    info = match.info
    return {
        "source": info.data_source,
        "album_id": info.album_id,
        "artist": info.artist,
        "album": info.album,
        "year": info.year,
        "label": info.label,
        "catalognum": info.catalognum,
        "country": info.country,
        "media": info.media,
        "mediums": info.mediums,
        "distance": round(float(match.distance), 4),
        "penalties": {k: round(v, 3) for k, v in match.distance.items() if v},
        "tracks": [
            {
                "file": os.path.basename(item.path.decode() if isinstance(item.path, bytes)
                                         else item.path),
                "title": track.title,
                "length": round(track.length or 0, 1),
                "file_length": round(item.length or 0, 1),
            }
            for item, track in match.mapping.items()
        ],
        "extra_items": len(match.extra_items),
        "extra_tracks": len(match.extra_tracks),
    }


def preview(
    folder: str,
    artist: str | None = None,
    album: str | None = None,
    search_ids: list[str] | None = None,
) -> dict[str, Any]:
    from beets.autotag import tag_album
    from beets.autotag.source import Source

    started = time.monotonic()
    items = _items(folder)
    proposal = tag_album(
        Source.from_items(items),
        # beets only uses the search terms when both are given, and treats "" as a real term.
        search_artist=artist or None,
        search_name=album or None,
        search_ids=search_ids or [],
    )
    return {
        "seconds": round(time.monotonic() - started, 1),
        "recommendation": proposal.recommendation.name,
        "candidates": [_candidate(m) for m in proposal.candidates],
    }


class ChoiceNotFound(Exception):
    pass


def apply(folder: str, source: str, album_id: str) -> dict[str, Any]:
    from beets import config
    from beets.importer import Action, DuplicateAction, ImportSession
    from beets.library import Library

    class ChosenSession(ImportSession):
        """Answers beets' prompts with a choice made earlier in the browser."""

        seen: list[tuple[str, str]] = []

        def should_resume(self, path: Any) -> bool:
            return False

        def choose_match(self, task: Any) -> Any:
            for match in task.candidates:
                self.seen.append((match.info.data_source, match.info.album_id))
                if match.info.data_source == source and str(match.info.album_id) == album_id:
                    return match
            raise ChoiceNotFound(f"{source} {album_id} not among {self.seen}")

        def choose_item(self, task: Any) -> Any:
            return Action.SKIP

        def get_duplicate_action(self, task: Any, found: Any) -> Any:
            # The library is empty and thrown away, so there are never real duplicates.
            return DuplicateAction.KEEP

    started = time.monotonic()
    before = {p.name: p.stat().st_ino for p in Path(folder).iterdir()}
    scratch = tempfile.mkdtemp(prefix="downbeet-beets-")
    config["import"]["search_ids"].set([album_id])
    try:
        lib = Library(os.path.join(scratch, "library.db"), directory=os.path.dirname(folder))
        session = ChosenSession(lib, None, [os.fsencode(folder)])
        session.run()
        album = lib.albums().get()
        result = {
            "seconds": round(time.monotonic() - started, 1),
            "candidates_seen_at_apply": session.seen,
            "album": album and {
                "album": album.album,
                "albumartist": album.albumartist,
                "mb_albumid": album.mb_albumid,
                "data_source": album.get("data_source"),
                "genre": album.get("genre"),
                "genres": album.get("genres"),
                "artpath": album.artpath and os.fsdecode(album.artpath),
            },
        }
    finally:
        config["import"]["search_ids"].set([])
        shutil.rmtree(scratch)
    result["library_removed"] = not os.path.exists(scratch)
    after = {p.name: p.stat().st_ino for p in Path(folder).iterdir()}
    result["files_stayed"] = all(after.get(name) == ino for name, ino in before.items())
    result["new_files"] = sorted(set(after) - set(before))
    return result
