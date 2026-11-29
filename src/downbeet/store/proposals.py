"""Mappings suggested from Lidarr's manual import proposals, held until someone decides on them."""

import sqlite3
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel

from downbeet.store.db import Database
from downbeet.store.mappings import utc_timestamp


class ProposalStatus(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class NewProposal(BaseModel):
    source_id: str
    source: str
    release_id: str
    album_id: str
    artist_id: str
    artist_name: str
    album_title: str
    folder: str
    file_count: int
    score: float | None
    reasons: str


class Proposal(NewProposal):
    id: int
    status: ProposalStatus
    created_at: datetime
    decided_at: datetime | None = None


class ProposalNotFound(Exception):
    def __init__(self, proposal_id: int):
        super().__init__(f"no proposal {proposal_id}")


class ProposalDecided(Exception):
    def __init__(self, proposal: Proposal):
        self.proposal = proposal
        super().__init__(f"proposal {proposal.id} is already {proposal.status}")


def _row(row: sqlite3.Row) -> Proposal:
    return Proposal.model_validate(dict(row))


class ProposalRepository:
    def __init__(self, db: Database):
        self._db = db

    def add(self, new: NewProposal) -> tuple[Proposal, bool]:
        """Record a pending proposal. Returns it and whether it's new.

        A pair proposed before keeps its row and status, so a rejection is never undone by a later
        scan.
        """
        with self._db.write() as conn:
            row = conn.execute(
                "SELECT * FROM proposals WHERE source_id = ? AND release_id = ?",
                (new.source_id, new.release_id),
            ).fetchone()
            if row is not None:
                return _row(row), False
            cursor = conn.execute(
                "INSERT INTO proposals (source_id, source, release_id, album_id, artist_id, "
                "artist_name, album_title, folder, file_count, score, reasons, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                (
                    new.source_id,
                    new.source,
                    new.release_id,
                    new.album_id,
                    new.artist_id,
                    new.artist_name,
                    new.album_title,
                    new.folder,
                    new.file_count,
                    new.score,
                    new.reasons,
                    utc_timestamp(),
                ),
            )
            saved = conn.execute(
                "SELECT * FROM proposals WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
        return _row(saved), True

    def get(self, proposal_id: int) -> Proposal:
        with self._db.read() as conn:
            row = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
        if row is None:
            raise ProposalNotFound(proposal_id)
        return _row(row)

    def find(self, status: ProposalStatus | None = ProposalStatus.PENDING) -> list[Proposal]:
        with self._db.read() as conn:
            if status is None:
                rows = conn.execute("SELECT * FROM proposals ORDER BY id").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM proposals WHERE status = ? ORDER BY id", (status,)
                ).fetchall()
        return [_row(r) for r in rows]

    def decide(self, proposal_id: int, status: ProposalStatus) -> Proposal:
        """Mark a pending proposal accepted or rejected."""
        with self._db.write() as conn:
            row = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
            if row is None:
                raise ProposalNotFound(proposal_id)
            current = _row(row)
            if current.status is not ProposalStatus.PENDING:
                raise ProposalDecided(current)
            conn.execute(
                "UPDATE proposals SET status = ?, decided_at = ? WHERE id = ?",
                (status, utc_timestamp(), proposal_id),
            )
            saved = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
        return _row(saved)
