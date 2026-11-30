"""Extra releases: pressings from another source that Lidarr is shown as releases of an album.

When a source release has no MusicBrainz equivalent, the user can add it to its Lidarr album as a
release of its own (ADR 0004). Downbeet stores a snapshot of it in the shape Lidarr's metadata API
uses, and the proxy serves the snapshot as part of the album. Its `Id` is the source ID exactly as
beets writes it into the MusicBrainz album ID tag, so files tagged from the source match it.
"""

import json
import sqlite3
from datetime import datetime
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_pascal

from downbeet.store.db import Database
from downbeet.store.mappings import (
    MBID,
    Origin,
    Source,
    SourceId,
    log_change,
    utc_timestamp,
)


class LidarrShape(BaseModel):
    """Fields named as Lidarr's metadata API names them, such as `TrackName`."""

    model_config = ConfigDict(alias_generator=to_pascal, populate_by_name=True, extra="forbid")


class ReleaseMedium(LidarrShape):
    position: int = Field(ge=1)
    name: str = ""
    format: str = "Digital Media"


class ReleaseTrack(LidarrShape):
    id: MBID
    old_ids: list[str] = Field(default_factory=list)
    artist_id: MBID
    recording_id: MBID
    old_recording_ids: list[str] = Field(default_factory=list)
    track_name: str = Field(min_length=1)
    # As printed, such as 3 or B1.
    track_number: str = Field(min_length=1)
    track_position: int = Field(ge=1)
    duration_ms: int = Field(default=0, ge=0)
    medium_number: int = Field(ge=1)


class ReleaseSnapshot(LidarrShape):
    """One release, as the proxy adds it to an `album/{id}` response."""

    id: SourceId
    old_ids: list[str] = Field(default_factory=list)
    title: str = Field(min_length=1)
    status: str = "Official"
    disambiguation: str = ""
    country: list[str] = Field(default_factory=list)
    label: list[str] = Field(default_factory=list)
    media: list[ReleaseMedium] = Field(min_length=1)
    # As precise as the source is: 2014, 2014-08 or 2014-08-25.
    release_date: str | None = Field(default=None, pattern=r"^\d{4}(-\d{2}(-\d{2})?)?$")
    track_count: int = Field(ge=1)
    tracks: list[ReleaseTrack] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.track_count != len(self.tracks):
            raise ValueError(f"TrackCount is {self.track_count} but there are {len(self.tracks)}")
        positions = {m.position for m in self.media}
        if missing := sorted({t.medium_number for t in self.tracks} - positions):
            raise ValueError(f"tracks are on media {missing}, which Media doesn't list")
        ids = [t.id for t in self.tracks]
        if len(set(ids)) != len(ids):
            raise ValueError("track IDs must be unique")
        return self

    def to_lidarr(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True)


class NewExtraRelease(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Source
    # The Lidarr album (MusicBrainz release group) and artist it's a release of.
    album_id: MBID
    artist_id: MBID
    release: ReleaseSnapshot
    origin: Origin = Origin.MANUAL

    @property
    def source_id(self) -> str:
        return self.release.id


class ExtraRelease(BaseModel):
    source_id: str
    source: str
    album_id: str
    artist_id: str
    release: ReleaseSnapshot
    origin: Origin
    added_by: str | None = None
    created_at: datetime
    updated_at: datetime


class ExtraReleaseError(Exception):
    """Base class for rule violations, each with a message fit to show a user."""


class ExtraReleaseConflict(ExtraReleaseError):
    def __init__(self, existing: ExtraRelease):
        self.existing = existing
        super().__init__(
            f"{existing.source_id!r} is already an extra release of album {existing.album_id}. "
            "Replace it explicitly to change it."
        )


class ExtraReleaseNotFound(ExtraReleaseError):
    def __init__(self, source_id: str):
        super().__init__(f"no extra release {source_id!r}")


class InvalidExtraRelease(ExtraReleaseError):
    pass


def _row(row: sqlite3.Row) -> ExtraRelease:
    data = dict(row)
    del data["id"]
    data["release"] = json.loads(data["release"])
    return ExtraRelease.model_validate(data)


class ExtraReleaseRepository:
    def __init__(self, db: Database):
        self._db = db

    def get(self, source_id: str) -> ExtraRelease | None:
        with self._db.read() as conn:
            row = conn.execute(
                "SELECT * FROM extra_releases WHERE source_id = ?", (source_id,)
            ).fetchone()
        return _row(row) if row else None

    def find(
        self, *, album_id: str | None = None, artist_id: str | None = None
    ) -> list[ExtraRelease]:
        filters = {"album_id": album_id, "artist_id": artist_id}
        clauses = [f"{column} = ?" for column, value in filters.items() if value is not None]
        params = [value.lower() for value in filters.values() if value is not None]
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._db.read() as conn:
            rows = conn.execute(
                f"SELECT * FROM extra_releases {where} ORDER BY created_at, source_id",  # noqa: S608
                params,
            ).fetchall()
        return [_row(r) for r in rows]

    def snapshots_for_album(self, album_id: str) -> list[dict[str, Any]]:
        """The album's releases as stored, for the proxy.

        Not validated again, so a row an older or newer Downbeet wrote can't break Lidarr's
        album requests.
        """
        with self._db.read() as conn:
            rows = conn.execute(
                "SELECT release FROM extra_releases WHERE album_id = ? "
                "ORDER BY created_at, source_id",
                (album_id.lower(),),
            ).fetchall()
        found = []
        for (raw,) in rows:
            try:
                release = json.loads(raw)
            except ValueError:
                continue
            if isinstance(release, dict):
                found.append(release)
        return found

    def add(
        self, new: NewExtraRelease, *, replace: bool = False, added_by: str | None = None
    ) -> tuple[ExtraRelease, bool]:
        """Record an extra release. Returns it and whether anything changed.

        Adding the same release again changes nothing. Adding a different snapshot for a source ID
        that's already an extra release raises ExtraReleaseConflict unless `replace` is set, as
        when a snapshot is rebuilt.
        """
        now = utc_timestamp()
        release = json.dumps(new.release.to_lidarr(), ensure_ascii=False, sort_keys=True)
        with self._db.write() as conn:
            self._check_one_role(conn, new.source_id)
            row = conn.execute(
                "SELECT * FROM extra_releases WHERE source_id = ?", (new.source_id,)
            ).fetchone()
            if row is not None:
                existing = _row(row)
                same = (
                    existing.source_id == new.source_id
                    and existing.source == new.source
                    and existing.album_id == new.album_id
                    and existing.artist_id == new.artist_id
                    and existing.release == new.release
                )
                if same:
                    return existing, False
                if not replace:
                    raise ExtraReleaseConflict(existing)
                conn.execute(
                    "UPDATE extra_releases SET source_id = ?, source = ?, album_id = ?, "
                    "artist_id = ?, release = ?, origin = ?, added_by = ?, updated_at = ? "
                    "WHERE id = ?",
                    (
                        new.source_id,
                        new.source,
                        new.album_id,
                        new.artist_id,
                        release,
                        new.origin,
                        added_by,
                        now,
                        row["id"],
                    ),
                )
                # A move also changes the album it left.
                log_change(conn, existing.artist_id, existing.album_id, now)
            else:
                conn.execute(
                    "INSERT INTO extra_releases (source_id, source, album_id, artist_id, release, "
                    "origin, added_by, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        new.source_id,
                        new.source,
                        new.album_id,
                        new.artist_id,
                        release,
                        new.origin,
                        added_by,
                        now,
                        now,
                    ),
                )
            log_change(conn, new.artist_id, new.album_id, now)
            saved = conn.execute(
                "SELECT * FROM extra_releases WHERE source_id = ?", (new.source_id,)
            ).fetchone()
        return _row(saved), True

    def delete(self, source_id: str) -> ExtraRelease:
        """Forget an extra release. Callers check first that Lidarr has no files on it."""
        with self._db.write() as conn:
            row = conn.execute(
                "SELECT * FROM extra_releases WHERE source_id = ?", (source_id,)
            ).fetchone()
            if row is None:
                raise ExtraReleaseNotFound(source_id)
            existing = _row(row)
            conn.execute("DELETE FROM extra_releases WHERE id = ?", (row["id"],))
            log_change(conn, existing.artist_id, existing.album_id, utc_timestamp())
        return existing

    @staticmethod
    def _check_one_role(conn: sqlite3.Connection, source_id: str) -> None:
        # One ID, one role (ADR 0004). An ID that's both a release and an old ID gives Lidarr two
        # releases for one tag, which aborts its imports (#3).
        clash = conn.execute(
            "SELECT release_id FROM release_mappings WHERE source_id = ? LIMIT 1", (source_id,)
        ).fetchone()
        if clash:
            raise InvalidExtraRelease(
                f"{source_id!r} is already mapped to release {clash[0]}. Delete the mapping first "
                "to add it as a release of its own."
            )
        clash = conn.execute(
            "SELECT 1 FROM release_mappings WHERE release_id = ? COLLATE NOCASE LIMIT 1",
            (source_id,),
        ).fetchone()
        if clash:
            raise InvalidExtraRelease(f"{source_id!r} is already a mapped release's own ID")
