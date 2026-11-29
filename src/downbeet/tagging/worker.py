"""beets, used as a tagger only. Everything here runs in the worker process.

beets keeps its config and plugin instances in module-level globals, so a worker process holds one
beets configuration, loaded once by `init`. `preview` asks the autotagger for candidates without
an import session. `apply` runs beets' own import pipeline for one folder, with the chosen release
as its only search ID, so plugins behave as in `beet import`, against a throwaway library that's
deleted afterwards. ADR 0001 in docs/decisions explains why.
"""

import io
import logging
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from downbeet.tagging.models import (
    ApplyResult,
    Candidate,
    FileTags,
    PluginStatus,
    PreviewResult,
    TrackChange,
)

AUDIO_SUFFIXES = {
    ".flac",
    ".mp3",
    ".m4a",
    ".mp4",
    ".ogg",
    ".oga",
    ".opus",
    ".wav",
    ".aiff",
    ".aif",
    ".wma",
    ".ape",
    ".wv",
    ".alac",
}

# Settings Downbeet forces, whatever the user's beets config says. beets is a tagger here: Lidarr
# owns paths, and there's no library to resume against or deduplicate in.
FORCED_IMPORT = {
    "write": True,
    "copy": False,
    "move": False,
    "link": False,
    "hardlink": False,
    "reflink": False,
    "delete": False,
    "resume": False,
    "incremental": False,
    "quiet": True,
    "search_ids": [],
}

# The supervisor passes every worker function a progress callback.
Progress = Callable[[str], None]

# Set by init, from beets' own rules for which plugins are enabled.
_configured_plugins: list[str] = []


class TaggingError(Exception):
    """A problem a user can act on, such as missing configuration."""


class _LogWriter(io.TextIOBase):
    """Sends what beets and its plugins print to the log, line by line."""

    def __init__(self, logger: logging.Logger, level: int):
        self._logger = logger
        self._level = level
        self._buffer = ""

    def write(self, text: str) -> int:
        self._buffer += text
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            if line.strip():
                self._logger.log(self._level, line)
        return len(text)


class _RedactSecrets(logging.Filter):
    """Masks credentials in log lines. The Discogs client sends its token as a query parameter."""

    PATTERN = re.compile(r"(token|key|secret)=[^&\s\"']+", re.IGNORECASE)

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        redacted = self.PATTERN.sub(r"\1=REDACTED", message)
        if redacted != message:
            record.msg, record.args = redacted, None
        return True


def _quieten_logs() -> None:
    # urllib3 logs whole request URLs at debug level, Discogs token included.
    logging.getLogger("urllib3").setLevel(logging.INFO)
    redact = _RedactSecrets()
    for handler in logging.getLogger().handlers:
        handler.addFilter(redact)


def _refuse_prompt(*args: Any, **kwargs: Any) -> Any:
    raise TaggingError(
        "beets asked an interactive question, which Downbeet can't answer. Check the beets config, "
        "for example discogs.user_token."
    )


def init(beetsdir: str) -> None:
    """Load the user's beets config from `beetsdir`, apply Downbeet's overrides and load plugins."""
    # beets reads BEETSDIR the first time its lazy config is touched.
    os.environ["BEETSDIR"] = beetsdir
    _quieten_logs()
    sys.stdout = _LogWriter(logging.getLogger("beets.output"), logging.INFO)

    import beets.ui
    from beets import config, plugins

    # A plugin that prompts would block the worker forever. Make it fail instead.
    beets.ui.input_ = _refuse_prompt
    beets.ui.input_options = _refuse_prompt
    beets.ui.input_yn = _refuse_prompt

    config.read(user=True, defaults=True)
    configured = config["plugins"].as_str_seq()
    if "discogs" in configured and not config["discogs"]["user_token"].get():
        raise TaggingError(
            "The discogs plugin needs discogs.user_token in the beets config. Without it, beets "
            "starts an interactive login. Create a token in Discogs under Settings > Developers."
        )
    config["threaded"].set(False)
    for key, value in FORCED_IMPORT.items():
        config["import"][key].set(value)
    # beets' own rules for which plugins are on, kept so missing ones can be reported later.
    _configured_plugins[:] = sorted(plugins.get_plugin_names())
    plugins.load_plugins()


def plugin_status(*, progress: Progress = lambda _: None) -> PluginStatus:
    from beets import plugins

    loaded = {p.name for p in plugins.find_plugins()}
    return PluginStatus(configured=list(_configured_plugins), loaded=sorted(loaded))


def _audio_paths(folder: str) -> list[Path]:
    paths = sorted(
        p for p in Path(folder).iterdir() if p.is_file() and p.suffix.lower() in AUDIO_SUFFIXES
    )
    if not paths:
        raise TaggingError(f"no audio files in {folder}")
    return paths


def _name(item: Any) -> str:
    path = item.path
    return Path(os.fsdecode(path)).name


def _file_tags(item: Any) -> FileTags:
    return FileTags(
        file=_name(item),
        title=item.title or None,
        artist=item.artist or None,
        album=item.album or None,
        track=item.track or None,
        disc=item.disc or None,
        length=round(item.length, 1) if item.length else None,
        mb_albumid=item.mb_albumid or None,
    )


def _artwork_url(info: Any) -> str | None:
    url = info.get("cover_art_url")
    if url:
        return str(url)
    if info.data_source == "MusicBrainz" and info.album_id:
        return f"https://coverartarchive.org/release/{info.album_id}/front-250"
    return None


def _candidate(match: Any) -> Candidate:
    info = match.info
    return Candidate(
        source=str(info.data_source),
        # Discogs IDs come back as ints and MusicBrainz IDs as strings.
        album_id=str(info.album_id),
        artist=info.artist or "",
        album=info.album or "",
        year=info.year or None,
        label=info.label or None,
        catalognum=info.catalognum or None,
        country=info.country or None,
        media=info.media or None,
        mediums=info.mediums or None,
        albumdisambig=info.albumdisambig or None,
        artwork_url=_artwork_url(info),
        distance=round(float(match.distance), 4),
        penalties={k: round(v, 3) for k, v in match.distance.items() if v},
        tracks=[
            TrackChange(
                file=_name(item),
                current_title=item.title or None,
                current_track=item.track or None,
                new_title=track.title or "",
                new_track=track.medium_index or track.index or None,
                new_disc=track.medium or None,
                file_length=round(item.length, 1) if item.length else None,
                track_length=round(track.length, 1) if track.length else None,
            )
            for item, track in sorted(match.mapping.items(), key=lambda pair: _name(pair[0]))
        ],
        unmatched_files=sorted(_name(i) for i in match.extra_items),
        missing_tracks=[t.title or "" for t in match.extra_tracks],
    )


def preview(
    folder: str,
    artist: str | None = None,
    album: str | None = None,
    search_ids: list[str] | None = None,
    *,
    progress: Progress = lambda _: None,
) -> PreviewResult:
    """Candidates for the files in `folder` from every enabled source."""
    from beets.autotag import tag_album
    from beets.autotag.source import Source
    from beets.library import Item

    progress("reading files")
    items = [Item.from_path(str(p)) for p in _audio_paths(folder)]
    progress("searching metadata sources")
    proposal = tag_album(
        Source.from_items(items),
        # beets treats "" as a real search term, and only uses artist and album together.
        search_artist=artist or None,
        search_name=album or None,
        search_ids=[i for i in (search_ids or []) if i],
    )
    return PreviewResult(
        folder=folder,
        files=[_file_tags(i) for i in items],
        recommendation=proposal.recommendation.name,
        candidates=[_candidate(m) for m in proposal.candidates],
    )


def apply(
    folder: str, source: str, album_id: str, *, progress: Progress = lambda _: None
) -> ApplyResult:
    """Apply the chosen release to the files in `folder` through beets' import pipeline."""
    from beets import config
    from beets.importer import Action, DuplicateAction, ImportSession
    from beets.library import Library

    class ChosenSession(ImportSession):
        """Answers beets' prompts with the choice made in the browser."""

        def should_resume(self, path: Any) -> bool:
            return False

        def choose_match(self, task: Any) -> Any:
            for match in task.candidates:
                if match.info.data_source == source and str(match.info.album_id) == album_id:
                    progress("applying metadata and running plugins")
                    return match
            found = [f"{m.info.data_source} {m.info.album_id}" for m in task.candidates]
            raise TaggingError(
                f"{source} release {album_id} wasn't found again (found: {found or 'nothing'})"
            )

        def choose_item(self, task: Any) -> Any:
            return Action.SKIP

        def get_duplicate_action(self, task: Any, found: Any) -> Any:
            # The library is empty and thrown away, so there are never real duplicates.
            return DuplicateAction.KEEP

    paths = _audio_paths(folder)
    before = {p.name for p in Path(folder).iterdir()}
    scratch = tempfile.mkdtemp(prefix="downbeet-beets-")
    config["import"]["search_ids"].set([album_id])
    progress("looking the release up again")
    try:
        lib = Library(str(Path(scratch) / "library.db"), directory=str(Path(folder).parent))
        ChosenSession(lib, None, [os.fsencode(folder)]).run()
        album = lib.albums().get()
        if album is None or len(album.items()) != len(paths):
            raise TaggingError("beets didn't import every file in the folder")
        result = ApplyResult(
            folder=folder,
            source=source,
            album_id=album_id,
            album=album.album,
            albumartist=album.albumartist,
            mb_albumid=album.mb_albumid,
            genres=list(album.get("genres") or []),
            artpath=os.fsdecode(album.artpath) if album.artpath else None,
        )
    finally:
        config["import"]["search_ids"].set([])
        shutil.rmtree(scratch, ignore_errors=True)
    result.new_files = sorted({p.name for p in Path(folder).iterdir()} - before)
    return result
