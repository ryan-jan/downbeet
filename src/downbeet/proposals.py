"""Suggest mappings for albums Lidarr hasn't matched at all.

For each folder of Lidarr's unmapped files, ask Lidarr what it would import there. Where Lidarr
picks the right album and release but turns it down only on the album score, partly because of the
album ID, the files' tag value against that release is a likely mapping. It goes into a review list,
never straight into the store, and nothing is imported. Once a proposal is accepted, Lidarr's
refresh adds the ID and its rescan of unmatched files does the matching.
"""

import asyncio
import re
import uuid
from collections import defaultdict
from collections.abc import Iterable
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Any, Protocol

import structlog
from pydantic import BaseModel, Field, ValidationError

from downbeet.folders import album_folder_of
from downbeet.jobs import JobReport, JobRunner, run_reporting
from downbeet.lidarr import ManualImportItem, TrackFile
from downbeet.store import (
    MappingRepository,
    NewMapping,
    NewProposal,
    Proposal,
    ProposalRepository,
    ProposalStatus,
)

log = structlog.get_logger(__name__)

# Lidarr's CloseAlbumMatchSpecification, for example
# "Album match is not close enough: 79.6 % vs 80 % [album, album id]".
ALBUM_SCORE = re.compile(
    r"^Album match is not close enough: (?P<score>[\d.,]+) ?% vs [\d.,]+ ?% "
    r"\[(?P<reasons>[^\]]*)\]$"
)


class ProposeLidarr(Protocol):
    async def unmapped_track_files(self) -> list[TrackFile]: ...
    async def manual_import(self, folder: str) -> list[ManualImportItem]: ...


class FolderOutcome(StrEnum):
    PROPOSED = "proposed"
    ALREADY_PROPOSED = "already_proposed"
    SKIPPED = "skipped"


class FolderResult(BaseModel):
    folder: str
    outcome: FolderOutcome
    reason: str | None = None
    proposal_id: int | None = None
    source_id: str | None = None
    album: str | None = None


class ProposeReport(JobReport):
    folders_total: int = 0
    folders_seen: int = 0
    counts: dict[FolderOutcome, int] = Field(
        default_factory=lambda: dict.fromkeys(FolderOutcome, 0)
    )
    results: list[FolderResult] = Field(default_factory=list)

    def record(self, result: FolderResult) -> None:
        self.folders_seen += 1
        self.counts[result.outcome] += 1
        self.results.append(result)


class Skip(Exception):
    """A folder that doesn't qualify for a proposal, with the reason."""


class Settled(Skip):
    """A folder that needs nothing more, because its mapping already exists."""


class ScanListener(Protocol):
    """Told what a scan found, which is how the inbox fills from Lidarr's unmatched albums."""

    def lidarr_unmatched(
        self, lidarr_folder: str, items: list[ManualImportItem], file_count: int
    ) -> Any: ...
    def proposal_rejected(self, proposal: Proposal) -> Any: ...
    def lidarr_scan_finished(self, unmatched_lidarr_folders: Iterable[str]) -> Any: ...


def _score(items: list[ManualImportItem]) -> tuple[float | None, str]:
    """The album score and reasons, if the only rejections are on the album score with album id."""
    scores: set[str] = set()
    reasons: set[str] = set()
    for item in items:
        if not item.rejections:
            raise Skip("Lidarr would import some of these files as they are")
        for rejection in item.rejections:
            match = ALBUM_SCORE.match(rejection.reason)
            if match is None:
                raise Skip(f"Lidarr also rejects them for another reason: {rejection.reason}")
            scores.add(match["score"])
            reasons.add(match["reasons"])
    if len(reasons) != 1:
        raise Skip("the files' album scores disagree")
    (reason,) = reasons
    if "album id" not in [r.strip() for r in reason.split(",")]:
        raise Skip(f"the album ID isn't among the score's factors: [{reason}]")
    (score,) = scores if len(scores) == 1 else (None,)
    return (float(score.replace(",", ".")) if score else None), reason


def evaluate(folder: str, items: list[ManualImportItem]) -> NewProposal:
    """The proposal these files support, or Skip with the reason they don't."""
    if not items:
        raise Skip("Lidarr has nothing to propose for these files")
    albums = {(i.album.id if i.album else None, i.album_release_id) for i in items}
    if len(albums) != 1 or None in {a for a, _ in albums} or 0 in {r for _, r in albums}:
        raise Skip("Lidarr doesn't map every file to the same album and release")
    if len({i.artist.id if i.artist else None for i in items} - {None}) != 1 or any(
        i.artist is None for i in items
    ):
        raise Skip("Lidarr doesn't give one artist for every file")
    first = items[0]
    if first.album is None or first.artist is None:  # narrows the types; checked above
        raise Skip("Lidarr doesn't map every file to the same album and release")
    release = next((r for r in first.album.releases if r.id == first.album_release_id), None)
    if release is None:
        raise Skip("Lidarr's proposed release isn't one of the album's releases")

    if any(len(i.tracks) != 1 for i in items):
        raise Skip("not every file maps to exactly one track")
    if len({i.tracks[0].id for i in items}) != len(items):
        raise Skip("two files map to the same track")

    values = [(i.audio_tags.release_mb_id or "").strip() if i.audio_tags else "" for i in items]
    if not all(values):
        raise Skip("not every file has a release tag")
    if len({v.lower() for v in values}) != 1:
        raise Skip(f"the files' release tags disagree: {', '.join(sorted(set(values)))}")
    source_id = values[0]
    if source_id.lower() == release.foreign_release_id.lower():
        raise Skip("the files already carry the proposed release's own ID")
    if source_id.lower() in {r.foreign_release_id.lower() for r in first.album.releases}:
        raise Skip("the tag names another release of this album, which Lidarr finds itself")

    score, reasons = _score(items)
    try:
        uuid.UUID(source_id)
        source = "musicbrainz"
    except ValueError:
        source = "unknown"
    return NewProposal(
        source_id=source_id,
        source=source,
        release_id=release.foreign_release_id,
        album_id=first.album.foreign_album_id,
        artist_id=first.artist.foreign_artist_id,
        artist_name=first.artist.artist_name,
        album_title=first.album.title,
        folder=folder,
        file_count=len(items),
        score=score,
        reasons=reasons,
    )


class Proposer:
    def __init__(
        self,
        lidarr: ProposeLidarr,
        mappings: MappingRepository,
        proposals: ProposalRepository,
        listener: ScanListener | None = None,
    ):
        self._lidarr = lidarr
        self._mappings = mappings
        self._proposals = proposals
        self._listener = listener

    async def run(self, report: ProposeReport) -> None:
        async def body() -> None:
            folders: dict[str, int] = defaultdict(int)
            for f in await self._lidarr.unmapped_track_files():
                # A disc folder's files belong to the album folder above it.
                folders[str(album_folder_of(PurePosixPath(f.path).parent))] += 1
            report.folders_total = len(folders)
            log.info("proposal scan started", folders=len(folders))
            for folder in sorted(folders):
                result = await self._folder(folder, folders[folder])
                report.record(result)
                if result.outcome is FolderOutcome.PROPOSED:
                    log.info("proposed a mapping", **result.model_dump(exclude_none=True))
            if self._listener is not None:
                await asyncio.to_thread(self._listener.lidarr_scan_finished, list(folders))

        await run_reporting(report, "proposal scan", body)
        log.info("proposal scan finished", state=report.state, counts=report.counts)

    async def _folder(self, folder: str, file_count: int) -> FolderResult:
        # Lidarr scans the folder recursively, so keep only the album's own files, directly inside
        # it or in its disc folders. Other subfolders have their own turn.
        items = [
            i
            for i in await self._lidarr.manual_import(folder)
            if str(album_folder_of(PurePosixPath(i.path).parent)) == folder
        ]
        try:
            new = evaluate(folder, items)
            self._check_store(new)
        except Skip as exc:
            # Anything Lidarr can't match and no proposal settles needs a person, so it goes to
            # the inbox, with Lidarr's guess.
            if self._listener is not None and not isinstance(exc, Settled):
                await asyncio.to_thread(self._listener.lidarr_unmatched, folder, items, file_count)
            return FolderResult(folder=folder, outcome=FolderOutcome.SKIPPED, reason=str(exc))

        proposal, created = await asyncio.to_thread(self._proposals.add, new)
        if self._listener is not None and proposal.status is ProposalStatus.REJECTED:
            await asyncio.to_thread(self._listener.proposal_rejected, proposal)
        return FolderResult(
            folder=folder,
            outcome=FolderOutcome.PROPOSED if created else FolderOutcome.ALREADY_PROPOSED,
            reason=None if created else f"proposed before, now {proposal.status}",
            proposal_id=proposal.id,
            source_id=new.source_id,
            album=f"{new.artist_name} - {new.album_title}",
        )

    def _check_store(self, new: NewProposal) -> None:
        try:
            NewMapping(
                source_id=new.source_id,
                source=new.source,
                release_id=new.release_id,
                album_id=new.album_id,
                artist_id=new.artist_id,
            )
        except ValidationError as exc:
            raise Skip("; ".join(e["msg"] for e in exc.errors())) from None
        existing = self._mappings.get(new.source_id)
        if existing is not None and existing.release_id == new.release_id:
            raise Settled(
                "already mapped to this release, so Lidarr should match it on its next refresh"
            )
        if existing is not None:
            raise Skip(f"already mapped to release {existing.release_id}, left as it is")


def proposer_runner(proposer: Proposer) -> "JobRunner[ProposeReport]":
    return JobRunner(proposer, ProposeReport)
