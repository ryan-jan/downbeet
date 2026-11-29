"""Translate between the paths Lidarr reports and the paths Downbeet can open.

Lidarr and Downbeet usually run in different containers, which mount the music library at
different places. Lidarr's side is treated as POSIX, which is how Lidarr runs in a container.
"""

from pathlib import Path, PurePosixPath


class PathMapper:
    def __init__(self, mappings: dict[str, str]):
        # Longest prefix first, so /data/music/flac wins over /data/music.
        self._mappings = sorted(
            ((PurePosixPath(lidarr), Path(local)) for lidarr, local in mappings.items()),
            key=lambda pair: len(pair[0].parts),
            reverse=True,
        )

    def to_local(self, lidarr_path: str) -> Path:
        """Downbeet's path for a path Lidarr reported. Unmapped paths are returned as they are."""
        path = PurePosixPath(lidarr_path)
        for lidarr, local in self._mappings:
            if path.is_relative_to(lidarr):
                return local.joinpath(*path.relative_to(lidarr).parts)
        return Path(lidarr_path)

    def visible_to_lidarr(self, local_path: Path | str) -> bool:
        """Whether Lidarr can see one of Downbeet's paths. Without mappings, both see the same."""
        if not self._mappings:
            return True
        path = Path(local_path)
        return any(path.is_relative_to(local) for _, local in self._mappings)

    def to_lidarr(self, local_path: Path | str) -> str:
        """Lidarr's path for one of Downbeet's paths."""
        path = Path(local_path)
        for lidarr, local in sorted(
            self._mappings, key=lambda pair: len(pair[1].parts), reverse=True
        ):
            if path.is_relative_to(local):
                return str(lidarr.joinpath(*path.relative_to(local).parts))
        return path.as_posix()
