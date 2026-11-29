"""Filling the inbox from Lidarr's unmatched albums, rejected proposals, folders and webhooks."""

import os
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import structlog

from downbeet.folders import AUDIO_SUFFIXES, album_folder_of
from downbeet.lidarr import ManualImportItem, PathMapper
from downbeet.proposals import ALBUM_SCORE
from downbeet.store import (
    Guess,
    InboxItem,
    InboxRepository,
    InboxSource,
    InboxState,
    NewInboxItem,
    Proposal,
)

log = structlog.get_logger(__name__)


def guess_from(items: list[ManualImportItem]) -> Guess:
    """Lidarr's most common answer for a folder's files, if it has one."""
    picks = Counter(
        (i.album.id, i.album_release_id)
        for i in items
        if i.album is not None and i.album_release_id
    )
    if not picks:
        artists = {i.artist.artist_name for i in items if i.artist is not None}
        return Guess(artist_name=artists.pop() if len(artists) == 1 else None)
    (album_id, release_id), _ = picks.most_common(1)[0]
    item = next(i for i in items if i.album is not None and i.album.id == album_id)
    album = item.album
    if album is None:  # narrows the type, the loop above only picks items with an album
        return Guess()
    release = next((r for r in album.releases if r.id == release_id), None)
    score = reasons = None
    for rejection in item.rejections:
        if match := ALBUM_SCORE.match(rejection.reason):
            score = float(match["score"].replace(",", "."))
            reasons = match["reasons"]
            break
    return Guess(
        artist_name=item.artist.artist_name if item.artist else None,
        album_title=album.title,
        lidarr_artist_id=album.artist_id,
        lidarr_album_id=album.id,
        guess_album_id=album.foreign_album_id,
        guess_release_id=release.foreign_release_id if release else None,
        guess_score=score,
        guess_reasons=reasons,
    )


class InboxFeed:
    """Turns what Downbeet learns from Lidarr into inbox items."""

    def __init__(self, repo: InboxRepository, paths: PathMapper):
        self._repo = repo
        self._paths = paths

    def _local(self, lidarr_folder: str) -> str:
        return str(self._paths.to_local(lidarr_folder))

    def lidarr_unmatched(
        self, lidarr_folder: str, items: list[ManualImportItem], file_count: int
    ) -> InboxItem:
        guess = guess_from(items)
        item, created = self._repo.upsert(
            NewInboxItem(
                folder=self._local(lidarr_folder),
                lidarr_folder=lidarr_folder,
                source=InboxSource.LIDARR_UNMATCHED,
                file_count=file_count,
                **guess.model_dump(),
            ),
            reopen_matched=True,
        )
        if created:
            log.info("inbox: Lidarr can't match", folder=item.folder, album=guess.album_title)
        return item

    def proposal_rejected(self, proposal: Proposal) -> InboxItem:
        item, _ = self._repo.upsert(
            NewInboxItem(
                folder=self._local(proposal.folder),
                lidarr_folder=proposal.folder,
                source=InboxSource.PROPOSAL,
                file_count=proposal.file_count,
                proposal_id=proposal.id,
                artist_name=proposal.artist_name,
                album_title=proposal.album_title,
                guess_album_id=proposal.album_id,
                guess_release_id=proposal.release_id,
                guess_score=proposal.score,
                guess_reasons=proposal.reasons,
            ),
            reopen_matched=True,
        )
        log.info("inbox: proposal rejected", folder=item.folder, proposal_id=proposal.id)
        return item

    def webhook(self, payload: dict[str, Any]) -> InboxItem | None:
        """An item for a Lidarr webhook's files, or None when the event carries none."""
        files = [f.get("path") for f in payload.get("trackFiles") or [] if isinstance(f, dict)]
        paths = [p for p in files if isinstance(p, str) and p]
        if not paths:
            return None
        lidarr_folder = str(album_folder_of(PurePosixPath(paths[0]).parent))
        artist = payload.get("artist") or {}
        album = payload.get("album") or {}
        item, _ = self._repo.upsert(
            NewInboxItem(
                folder=self._local(lidarr_folder),
                lidarr_folder=lidarr_folder,
                source=InboxSource.WEBHOOK,
                file_count=len(paths),
                artist_name=artist.get("name"),
                album_title=album.get("title"),
                lidarr_artist_id=artist.get("id"),
                lidarr_album_id=album.get("id"),
                guess_album_id=album.get("mbId"),
            ),
            reopen_matched=True,
        )
        log.info("inbox: Lidarr webhook", folder=item.folder, lidarr_event=payload.get("eventType"))
        return item

    def lidarr_scan_finished(self, unmatched_lidarr_folders: Iterable[str]) -> list[InboxItem]:
        still = {self._local(f) for f in unmatched_lidarr_folders}
        matched = self._repo.mark_matched(still)
        for item in matched:
            log.info("inbox: Lidarr matched it", folder=item.folder)
        return matched


@dataclass
class _Seen:
    signature: tuple[int, int, float]
    since: float
    added: bool = False


class FolderWatcher:
    """Adds album folders under watched directories once they've stopped changing.

    A folder counts as stable when its audio files' count, total size and newest modification time
    stay the same for `stable_seconds`, so half-copied albums wait.
    """

    def __init__(
        self,
        roots: Iterable[Path],
        repo: InboxRepository,
        stable_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.roots = [Path(r) for r in roots]
        self._repo = repo
        self._stable = stable_seconds
        self._clock = clock
        self._seen: dict[str, _Seen] = {}

    def poll(self) -> list[InboxItem]:
        now = self._clock()
        current: dict[str, tuple[int, int, float]] = {}
        for root in self.roots:
            # Disc folders count towards the album folder above them, so CD1 and CD2 make one item.
            albums: dict[Path, list[os.stat_result]] = defaultdict(list)
            for dirpath, _dirnames, filenames in os.walk(root):
                audio = [f for f in filenames if Path(f).suffix.lower() in AUDIO_SUFFIXES]
                if not audio:
                    continue
                try:
                    stats = [(Path(dirpath) / f).stat() for f in audio]
                except OSError:
                    continue  # changed under us, try again next poll
                album = album_folder_of(Path(dirpath))
                if album == root or not album.is_relative_to(root):
                    album = Path(dirpath)
                albums[album] += stats
            for album, stats in albums.items():
                current[str(album.resolve())] = (
                    len(stats),
                    sum(s.st_size for s in stats),
                    max(s.st_mtime for s in stats),
                )

        added = []
        for folder, signature in current.items():
            seen = self._seen.get(folder)
            if seen is None or seen.signature != signature:
                self._seen[folder] = _Seen(signature, now)
                continue
            if not seen.added and now - seen.since >= self._stable:
                item, created = self._repo.upsert(
                    NewInboxItem(folder=folder, source=InboxSource.FOLDER, file_count=signature[0])
                )
                seen.added = True
                if created:
                    log.info("inbox: new folder", folder=folder)
                    added.append(item)
        for folder in set(self._seen) - set(current):
            del self._seen[folder]
        return added


def mark_from_tagging(repo: InboxRepository, kind: str, folder: str, succeeded: bool) -> None:
    """Moves an inbox item along when a tagging job runs on its folder."""
    item = repo.by_folder(folder)
    if item is None:
        return
    if kind == "preview" and item.state is InboxState.NEW:
        repo.set_state(item.id, InboxState.IN_PROGRESS)
    elif kind == "apply" and succeeded and item.state in (InboxState.NEW, InboxState.IN_PROGRESS):
        repo.set_state(item.id, InboxState.TAGGED)
