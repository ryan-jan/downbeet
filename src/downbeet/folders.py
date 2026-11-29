"""Checks for album folders that Downbeet may tag or put in its inbox.

An album is the audio files directly in its folder, plus any in disc subfolders one level down,
such as `CD1` and `CD2` (#20).
"""

import os
import re
from collections.abc import Iterable
from pathlib import Path, PurePath
from typing import TypeVar

# Formats beets' mediafile can tag.
AUDIO_SUFFIXES = frozenset(
    {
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
)


# beets' multi-disc markers, but only at the start of the name. "CD1", "Disc 2" and "Disc 1 - Live"
# are discs. "Greatest Hits CD1" is more often an album of its own, so it isn't.
DISC_FOLDER = re.compile(r"^(?:dis[ck]|cd|cassette|digital[\s_]+media|vinyl)[\W_]*\d+\b", re.I)

P = TypeVar("P", bound=PurePath)


class InvalidFolder(Exception):
    """A folder Downbeet won't use. The message is fit to show a user."""


def is_disc_folder(name: str) -> bool:
    return DISC_FOLDER.match(name) is not None


def album_folder_of(folder: P) -> P:
    """The album folder for a folder of audio files: its parent if it's a disc folder."""
    return folder.parent if is_disc_folder(folder.name) else folder


def _is_audio(name: str) -> bool:
    return not name.startswith(".") and Path(name).suffix.lower() in AUDIO_SUFFIXES


def album_files(folder: Path) -> list[Path]:
    """The album's audio files: in the folder, and in disc subfolders one level down.

    Raises InvalidFolder for audio anywhere else under it, which is probably another album and
    would otherwise be tagged as part of this one.
    """
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(folder):
        # Hidden folders, as beets ignores them by default.
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        audio = sorted(f for f in filenames if _is_audio(f))
        if not audio:
            continue
        here = Path(dirpath)
        relative = here.relative_to(folder)
        nested = len(relative.parts) > 1 or (
            len(relative.parts) == 1 and not is_disc_folder(relative.name)
        )
        if nested:
            raise InvalidFolder(
                f"{folder} has audio files in {relative}, which isn't a disc folder such as CD1. "
                "If it's another album, open it on its own."
            )
        found += [here / f for f in audio]
    return found


def has_audio(path: Path) -> bool:
    return any(p.is_file() and _is_audio(p.name) for p in path.iterdir())


def check_folder(folder: str, roots: Iterable[Path]) -> str:
    """The folder's resolved path, if it's an album folder inside one of `roots`.

    Resolving first means a symlink can't lead outside the roots.
    """
    resolved_roots = [Path(r).resolve() for r in roots]
    if not resolved_roots:
        raise InvalidFolder(
            "no tagging roots are configured. Set DOWNBEET_TAGGING_ROOTS or DOWNBEET_PATH_MAPPINGS."
        )
    try:
        path = Path(folder).resolve(strict=True)
    except (OSError, RuntimeError):
        raise InvalidFolder(f"{folder} doesn't exist") from None
    if not any(path.is_relative_to(root) for root in resolved_roots):
        raise InvalidFolder(f"{folder} isn't inside a tagging root")
    if not path.is_dir():
        raise InvalidFolder(f"{folder} isn't a folder")
    if not album_files(path):
        raise InvalidFolder(f"{folder} has no audio files")
    return str(path)
