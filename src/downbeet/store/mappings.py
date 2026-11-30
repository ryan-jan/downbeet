"""Mappings from source IDs to the Lidarr releases they belong to.

A source ID is the value beets wrote into a file's MusicBrainz album ID tag, such as a Discogs
release number. The proxy adds it to the release's OldIds, and Lidarr then matches the file.
"""

import re
import sqlite3
import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints

from downbeet.store.db import Database


class Origin(StrEnum):
    BACKFILL = "backfill"
    UI = "ui"
    MANUAL = "manual"
    PROPOSAL = "proposal"


# Lidarr stores old IDs as a JSON array and finds one with `LIKE '%"<id>"%'`, unescaped. A double
# quote would break the quoting, `%` and `_` are LIKE wildcards, and backslashes and control
# characters are escaped in the JSON so the search would never match them.
_FORBIDDEN = re.compile(r'["%_\\\x00-\x1f\x7f]')


def _check_source_id(value: str) -> str:
    if value != value.strip():
        raise ValueError("must not start or end with whitespace")
    if match := _FORBIDDEN.search(value):
        raise ValueError(
            f"must not contain {match.group()!r}, because Lidarr could not match it reliably"
        )
    return value


def _check_mbid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise ValueError("must be a MusicBrainz ID (a UUID)") from None


SourceId = Annotated[
    str, StringConstraints(min_length=1, max_length=512), AfterValidator(_check_source_id)
]
Source = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]
MBID = Annotated[str, AfterValidator(_check_mbid)]


class NewMapping(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: SourceId
    source: Source
    release_id: MBID
    album_id: MBID
    artist_id: MBID
    origin: Origin = Origin.MANUAL


class Mapping(NewMapping):
    created_at: datetime
    updated_at: datetime


class MappingError(Exception):
    """Base class for rule violations, each with a message fit to show a user."""


class MappingConflict(MappingError):
    def __init__(self, existing: Mapping):
        self.existing = existing
        super().__init__(
            f"{existing.source_id!r} already maps to release {existing.release_id}, and source IDs "
            "are unique regardless of case. Replace it explicitly to change it."
        )


class MappingNotFound(MappingError):
    def __init__(self, source_id: str):
        super().__init__(f"no mapping for {source_id!r}")


class InvalidMapping(MappingError):
    pass


def utc_timestamp() -> str:
    # Fixed-width UTC timestamps sort correctly as text.
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _format(ts: datetime) -> str:
    if ts.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def log_change(conn: sqlite3.Connection, artist_id: str, album_id: str, at: str) -> None:
    """Record that an artist's album changed, for the `recent/artist` and `recent/album` feeds."""
    conn.execute(
        "INSERT INTO mapping_changes (artist_id, album_id, changed_at) VALUES (?, ?, ?)",
        (artist_id, album_id, at),
    )


def _row(row: sqlite3.Row) -> Mapping:
    data = dict(row)
    del data["id"]  # internal row ID, not part of the mapping
    return Mapping.model_validate(data)


class MappingRepository:
    def __init__(self, db: Database):
        self._db = db

    def get(self, source_id: str) -> Mapping | None:
        with self._db.read() as conn:
            row = conn.execute(
                "SELECT * FROM release_mappings WHERE source_id = ?", (source_id,)
            ).fetchone()
        return _row(row) if row else None

    def find(
        self,
        *,
        album_id: str | None = None,
        artist_id: str | None = None,
        release_id: str | None = None,
        source: str | None = None,
    ) -> list[Mapping]:
        filters = {
            "album_id": album_id,
            "artist_id": artist_id,
            "release_id": release_id,
            "source": source,
        }
        clauses = [f"{column} = ?" for column, value in filters.items() if value is not None]
        params = [value for value in filters.values() if value is not None]
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._db.read() as conn:
            rows = conn.execute(
                f"SELECT * FROM release_mappings {where} ORDER BY source_id",  # noqa: S608
                params,
            ).fetchall()
        return [_row(r) for r in rows]

    def find_by_releases(self, release_ids: list[str]) -> list[Mapping]:
        """Mappings for any of these releases, in a single query."""
        if not release_ids:
            return []
        marks = ", ".join("?" for _ in release_ids)
        with self._db.read() as conn:
            rows = conn.execute(
                f"SELECT * FROM release_mappings WHERE release_id IN ({marks}) "  # noqa: S608
                "ORDER BY created_at, source_id",
                [r.lower() for r in release_ids],
            ).fetchall()
        return [_row(r) for r in rows]

    def list_by_album(self, album_id: str) -> list[Mapping]:
        return self.find(album_id=album_id)

    def add(self, new: NewMapping, *, replace: bool = False) -> tuple[Mapping, bool]:
        """Record a mapping. Returns it and whether anything changed.

        Adding the same pair again changes nothing. Adding a source ID against a different release
        raises MappingConflict unless `replace` is set.
        """
        now = utc_timestamp()
        with self._db.write() as conn:
            self._check_not_a_release_id(conn, new)
            row = conn.execute(
                "SELECT * FROM release_mappings WHERE source_id = ?", (new.source_id,)
            ).fetchone()
            if row is not None:
                existing = _row(row)
                same = (
                    existing.source_id == new.source_id
                    and existing.release_id == new.release_id
                    and existing.album_id == new.album_id
                    and existing.artist_id == new.artist_id
                    and existing.source == new.source
                )
                if same:
                    return existing, False
                if not replace:
                    raise MappingConflict(existing)
                conn.execute(
                    "UPDATE release_mappings SET source_id = ?, source = ?, release_id = ?, "
                    "album_id = ?, artist_id = ?, origin = ?, updated_at = ? WHERE id = ?",
                    (
                        new.source_id,
                        new.source,
                        new.release_id,
                        new.album_id,
                        new.artist_id,
                        new.origin,
                        now,
                        row["id"],
                    ),
                )
                log_change(conn, existing.artist_id, existing.album_id, now)
            else:
                conn.execute(
                    "INSERT INTO release_mappings (source_id, source, release_id, album_id, "
                    "artist_id, origin, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        new.source_id,
                        new.source,
                        new.release_id,
                        new.album_id,
                        new.artist_id,
                        new.origin,
                        now,
                        now,
                    ),
                )
            log_change(conn, new.artist_id, new.album_id, now)
            saved = conn.execute(
                "SELECT * FROM release_mappings WHERE source_id = ?", (new.source_id,)
            ).fetchone()
        return _row(saved), True

    def delete(self, source_id: str) -> Mapping:
        with self._db.write() as conn:
            row = conn.execute(
                "SELECT * FROM release_mappings WHERE source_id = ?", (source_id,)
            ).fetchone()
            if row is None:
                raise MappingNotFound(source_id)
            existing = _row(row)
            conn.execute("DELETE FROM release_mappings WHERE id = ?", (row["id"],))
            log_change(conn, existing.artist_id, existing.album_id, utc_timestamp())
        return existing

    def artists_changed_since(self, since: datetime) -> list[str]:
        """Artists with a mapping added, moved or removed after `since`, for `recent/artist`."""
        return self._changed_since("artist_id", since)

    def albums_changed_since(self, since: datetime) -> list[str]:
        """Albums with a mapping added, moved or removed after `since`, for `recent/album`."""
        return self._changed_since("album_id", since)

    def _changed_since(self, column: str, since: datetime) -> list[str]:
        with self._db.read() as conn:
            rows = conn.execute(
                f"SELECT DISTINCT {column} FROM mapping_changes "  # noqa: S608
                f"WHERE changed_at > ? ORDER BY {column}",
                (_format(since),),
            ).fetchall()
        return [r[0] for r in rows]

    @staticmethod
    def _check_not_a_release_id(conn: sqlite3.Connection, new: NewMapping) -> None:
        # Lidarr matches a release's own ID before it looks at old IDs, so a source ID equal to a
        # release ID would be shadowed, and a release ID mapped as a source ID would be ambiguous.
        # Only releases this store knows are checked here. Lidarr's full release list needs its
        # API, which arrives with the Lidarr client.
        if new.source_id.lower() == new.release_id:
            raise InvalidMapping("a source ID can't be the release's own ID")
        clash = conn.execute(
            "SELECT 1 FROM release_mappings WHERE release_id = ? COLLATE NOCASE LIMIT 1",
            (new.source_id,),
        ).fetchone()
        if clash:
            raise InvalidMapping(
                f"{new.source_id!r} is already a mapped release's own ID, so it can't also be a "
                "source ID"
            )
        clash = conn.execute(
            "SELECT 1 FROM release_mappings WHERE source_id = ? AND source_id != ? LIMIT 1",
            (new.release_id, new.source_id),
        ).fetchone()
        if clash:
            raise InvalidMapping(
                f"release {new.release_id} is already recorded as a source ID, so it can't also "
                "be a release"
            )
        # One ID, one role (ADR 0004). Lidarr can't tell a release's own ID from an old ID.
        clash = conn.execute(
            "SELECT source_id FROM extra_releases WHERE source_id IN (?, ?) LIMIT 1",
            (new.source_id, new.release_id),
        ).fetchone()
        if clash:
            raise InvalidMapping(
                f"{clash[0]!r} is already an extra release in Lidarr, so it can't also be part of "
                "a mapping"
            )
