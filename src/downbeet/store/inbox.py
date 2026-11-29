"""Albums waiting to be tagged."""

import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from downbeet.store.db import Database
from downbeet.store.mappings import utc_timestamp


class InboxState(StrEnum):
    NEW = "new"
    IN_PROGRESS = "in_progress"
    TAGGED = "tagged"
    SKIPPED = "skipped"
    # Lidarr matched the files, so the item has left the inbox.
    MATCHED = "matched"


OPEN_STATES = (InboxState.NEW, InboxState.IN_PROGRESS)


class InboxSource(StrEnum):
    LIDARR_UNMATCHED = "lidarr-unmatched"
    PROPOSAL = "proposal"
    FOLDER = "folder"
    WEBHOOK = "webhook"
    MANUAL = "manual"
    # An album Lidarr has matched, queued from the library to be tagged again (#19).
    LIBRARY = "library"


# Sources that mean Lidarr knows the folder, so a Lidarr scan can tell when it's been matched.
LIDARR_SOURCES = (InboxSource.LIDARR_UNMATCHED, InboxSource.PROPOSAL, InboxSource.WEBHOOK)


class Guess(BaseModel):
    """What Lidarr thinks the album is, where it has an opinion."""

    artist_name: str | None = None
    album_title: str | None = None
    lidarr_artist_id: int | None = None
    lidarr_album_id: int | None = None
    guess_album_id: str | None = None
    guess_release_id: str | None = None
    guess_score: float | None = None
    guess_reasons: str | None = None


class NewInboxItem(Guess):
    folder: str
    source: InboxSource
    lidarr_folder: str | None = None
    file_count: int | None = None
    proposal_id: int | None = None


class InboxItem(Guess):
    id: int
    folder: str
    lidarr_folder: str | None = None
    state: InboxState
    sources: list[InboxSource] = Field(default_factory=list)
    file_count: int | None = None
    proposal_id: int | None = None
    created_at: datetime
    updated_at: datetime


class InboxItemNotFound(Exception):
    def __init__(self, item_id: int):
        super().__init__(f"no inbox item {item_id}")


GUESS_FIELDS = tuple(Guess.model_fields)


def _row(row: sqlite3.Row) -> InboxItem:
    data = dict(row)
    data["sources"] = json.loads(data["sources"])
    return InboxItem.model_validate(data)


def pass_order(item: InboxItem) -> tuple[bool, str, str, str, int]:
    """Artist then album, so a pass through the inbox goes down the library in order.

    Items with no artist, such as watched folders Lidarr hasn't seen, come last by folder.
    """
    return (
        item.artist_name is None,
        (item.artist_name or "").casefold(),
        (item.album_title or "").casefold(),
        item.folder,
        item.id,
    )


class InboxRepository:
    def __init__(self, db: Database):
        self._db = db

    def upsert(self, new: NewInboxItem, *, reopen_matched: bool = False) -> tuple[InboxItem, bool]:
        """Add a folder, or merge another source's findings into it.

        Returns the item and whether it's new.

        A guess with something to say replaces an older one. A skipped or tagged item keeps its
        state, because that's someone's decision. A matched item comes back only when
        `reopen_matched` is set, which a Lidarr scan does when it finds the folder unmatched again.
        """
        now = utc_timestamp()
        guess = {k: getattr(new, k) for k in GUESS_FIELDS if getattr(new, k) is not None}
        with self._db.write() as conn:
            row = conn.execute(
                "SELECT * FROM inbox_items WHERE folder = ?", (new.folder,)
            ).fetchone()
            if row is None:
                values = {
                    "folder": new.folder,
                    "lidarr_folder": new.lidarr_folder,
                    "state": InboxState.NEW,
                    "sources": json.dumps([new.source]),
                    "file_count": new.file_count,
                    "proposal_id": new.proposal_id,
                    "created_at": now,
                    "updated_at": now,
                    **guess,
                }
                columns = ", ".join(values)
                marks = ", ".join("?" for _ in values)
                cursor = conn.execute(
                    f"INSERT INTO inbox_items ({columns}) VALUES ({marks})",  # noqa: S608
                    list(values.values()),
                )
                saved = conn.execute(
                    "SELECT * FROM inbox_items WHERE id = ?", (cursor.lastrowid,)
                ).fetchone()
                return _row(saved), True

            existing = _row(row)
            sources = list(existing.sources)
            if new.source not in sources:
                sources.append(new.source)
            changes: dict[str, object] = {"sources": json.dumps(sources), **guess}
            for field in ("lidarr_folder", "file_count", "proposal_id"):
                if getattr(new, field) is not None:
                    changes[field] = getattr(new, field)
            if reopen_matched and existing.state is InboxState.MATCHED:
                changes["state"] = InboxState.NEW
            changes["updated_at"] = now
            assignments = ", ".join(f"{column} = ?" for column in changes)
            conn.execute(
                f"UPDATE inbox_items SET {assignments} WHERE id = ?",  # noqa: S608
                [*changes.values(), existing.id],
            )
            saved = conn.execute(
                "SELECT * FROM inbox_items WHERE id = ?", (existing.id,)
            ).fetchone()
        return _row(saved), False

    def get(self, item_id: int) -> InboxItem:
        with self._db.read() as conn:
            row = conn.execute("SELECT * FROM inbox_items WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            raise InboxItemNotFound(item_id)
        return _row(row)

    def by_folder(self, folder: str) -> InboxItem | None:
        with self._db.read() as conn:
            row = conn.execute("SELECT * FROM inbox_items WHERE folder = ?", (folder,)).fetchone()
        return _row(row) if row else None

    def find(
        self, states: Iterable[InboxState] | None = OPEN_STATES, source: InboxSource | None = None
    ) -> list[InboxItem]:
        with self._db.read() as conn:
            if states is None:
                rows = conn.execute("SELECT * FROM inbox_items ORDER BY id").fetchall()
            else:
                wanted = list(states)
                marks = ", ".join("?" for _ in wanted)
                rows = conn.execute(
                    f"SELECT * FROM inbox_items WHERE state IN ({marks}) ORDER BY id",  # noqa: S608
                    wanted,
                ).fetchall()
        items = [_row(r) for r in rows]
        return sorted((i for i in items if source is None or source in i.sources), key=pass_order)

    def next_open(self, after: int | None = None) -> InboxItem | None:
        """The open item after `after` in pass order, wrapping round, or the first one.

        With no `after`, that's where a pass left off, because tagged and skipped items leave the
        open set. `after` needn't be open itself, such as an item that was just tagged.
        """
        items = self.find(OPEN_STATES)
        if after is None:
            return items[0] if items else None
        try:
            current = pass_order(self.get(after))
        except InboxItemNotFound:
            return items[0] if items else None
        others = [i for i in items if i.id != after]
        return next((i for i in others if pass_order(i) > current), others[0] if others else None)

    def set_state(self, item_id: int, state: InboxState) -> InboxItem:
        with self._db.write() as conn:
            cursor = conn.execute(
                "UPDATE inbox_items SET state = ?, updated_at = ? WHERE id = ?",
                (state, utc_timestamp(), item_id),
            )
            if cursor.rowcount == 0:
                raise InboxItemNotFound(item_id)
            row = conn.execute("SELECT * FROM inbox_items WHERE id = ?", (item_id,)).fetchone()
        return _row(row)

    def mark_matched(self, still_unmatched: set[str]) -> list[InboxItem]:
        """Items Lidarr knows about whose folder is no longer unmatched leave the inbox."""
        matched = []
        for item in self.find(states=(InboxState.NEW, InboxState.IN_PROGRESS)):
            from_lidarr = any(s in LIDARR_SOURCES for s in item.sources)
            # Albums queued from the library are matched on purpose, to be tagged again.
            queued = InboxSource.LIBRARY in item.sources
            if from_lidarr and not queued and item.folder not in still_unmatched:
                matched.append(self.set_state(item.id, InboxState.MATCHED))
        return matched
