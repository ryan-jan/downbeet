"""Checks for album folders that Downbeet may tag or put in its inbox."""

from collections.abc import Iterable
from pathlib import Path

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


class InvalidFolder(Exception):
    """A folder Downbeet won't use. The message is fit to show a user."""


def has_audio(path: Path) -> bool:
    return any(p.is_file() and p.suffix.lower() in AUDIO_SUFFIXES for p in path.iterdir())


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
    if not has_audio(path):
        raise InvalidFolder(f"{folder} has no audio files")
    return str(path)
