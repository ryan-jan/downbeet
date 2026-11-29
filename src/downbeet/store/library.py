"""An index of the albums Lidarr has files for, to list the library without Lidarr or files.

A library scan (downbeet.library) fills it through Lidarr's API and reads one file per album for
the release ID it carries. Listing and filtering then only touch this table.
"""

import sqlite3
import uuid
from collections.abc import Iterable
from datetime import datetime

from pydantic import BaseModel, computed_field

from downbeet.store.db import Database
from downbeet.store.inbox import InboxState
from downbeet.store.mappings import utc_timestamp


def is_other_source(release_tag: str | None, source_tag: str | None) -> bool:
    """Whether the files were tagged from a source other than MusicBrainz.

    Either their release tag isn't a MusicBrainz ID, as beets writes for a Discogs release, or
    they keep another source's release ID beside real MusicBrainz IDs (ADR 0002).
    """
    if source_tag:
        return True
    if not release_tag:
        return False
    try:
        uuid.UUID(release_tag)
    except ValueError:
        return True
    return False


class NewLibraryAlbum(BaseModel):
    lidarr_album_id: int
    lidarr_artist_id: int
    artist_name: str
    artist_id: str
    title: str
    album_id: str
    release_id: str | None = None
    release_title: str | None = None
    file_count: int
    lidarr_folder: str
    folder: str
    release_tag: str | None = None
    source_tag: str | None = None
    read_error: str | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def other_source(self) -> bool:
        return is_other_source(self.release_tag, self.source_tag)


class LibraryAlbum(NewLibraryAlbum):
    scanned_at: datetime
    inbox_item_id: int | None = None
    inbox_state: InboxState | None = None


class LibraryArtist(BaseModel):
    id: int
    name: str
    albums: int
    # How many of the artist's albums were tagged from a source other than MusicBrainz.
    other_source: int


class LibraryPage(BaseModel):
    total: int
    albums: list[LibraryAlbum]


COLUMNS = (
    "lidarr_album_id",
    "lidarr_artist_id",
    "artist_name",
    "artist_id",
    "title",
    "album_id",
    "release_id",
    "release_title",
    "file_count",
    "lidarr_folder",
    "folder",
    "release_tag",
    "source_tag",
    "other_source",
    "read_error",
    "scanned_at",
)

SELECT = """
    SELECT l.*, i.id AS inbox_item_id, i.state AS inbox_state
    FROM library_albums l LEFT JOIN inbox_items i ON i.folder = l.folder
"""
ORDER = " ORDER BY l.artist_name COLLATE NOCASE, l.title COLLATE NOCASE, l.lidarr_album_id"


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class LibraryRepository:
    def __init__(self, db: Database):
        self._db = db

    def replace(self, albums: Iterable[NewLibraryAlbum]) -> int:
        """Make the index exactly these albums, as a finished scan found them."""
        now = utc_timestamp()
        rows = [[*(a.model_dump()[c] for c in COLUMNS[:-1]), now] for a in albums]
        marks = ", ".join("?" for _ in COLUMNS)
        with self._db.write() as conn:
            conn.execute("DELETE FROM library_albums")
            conn.executemany(
                f"INSERT INTO library_albums ({', '.join(COLUMNS)}) VALUES ({marks})",  # noqa: S608
                rows,
            )
        return len(rows)

    def _where(
        self, *, artist_id: int | None, search: str | None, other_source: bool | None
    ) -> tuple[str, list[object]]:
        clauses: list[str] = []
        params: list[object] = []
        if artist_id is not None:
            clauses.append("l.lidarr_artist_id = ?")
            params.append(artist_id)
        if search:
            clauses.append("(l.artist_name LIKE ? ESCAPE '\\' OR l.title LIKE ? ESCAPE '\\')")
            params += [_like(search), _like(search)]
        if other_source is not None:
            clauses.append("l.other_source = ?")
            params.append(int(other_source))
        return (" WHERE " + " AND ".join(clauses)) if clauses else "", params

    def find(
        self,
        *,
        artist_id: int | None = None,
        search: str | None = None,
        other_source: bool | None = None,
        offset: int = 0,
        limit: int | None = None,
    ) -> LibraryPage:
        where, params = self._where(artist_id=artist_id, search=search, other_source=other_source)
        page = f" LIMIT {int(limit)} OFFSET {int(offset)}" if limit is not None else ""
        with self._db.read() as conn:
            total = conn.execute(
                f"SELECT count(*) FROM library_albums l{where}",  # noqa: S608
                params,
            ).fetchone()[0]
            rows = conn.execute(SELECT + where + ORDER + page, params).fetchall()
        return LibraryPage(total=total, albums=[_row(r) for r in rows])

    def by_ids(self, album_ids: Iterable[int]) -> list[LibraryAlbum]:
        wanted = list(album_ids)
        if not wanted:
            return []
        marks = ", ".join("?" for _ in wanted)
        with self._db.read() as conn:
            rows = conn.execute(
                SELECT + f" WHERE l.lidarr_album_id IN ({marks})" + ORDER, wanted
            ).fetchall()
        return [_row(r) for r in rows]

    def artists(self) -> list["LibraryArtist"]:
        with self._db.read() as conn:
            rows = conn.execute(
                "SELECT lidarr_artist_id AS id, artist_name AS name, count(*) AS albums,"
                " sum(other_source) AS other_source"
                " FROM library_albums GROUP BY lidarr_artist_id"
                " ORDER BY artist_name COLLATE NOCASE"
            ).fetchall()
        return [LibraryArtist.model_validate(dict(r)) for r in rows]

    def last_scanned(self) -> datetime | None:
        with self._db.read() as conn:
            value = conn.execute("SELECT max(scanned_at) FROM library_albums").fetchone()[0]
        return datetime.fromisoformat(value) if value else None


def _row(row: sqlite3.Row) -> LibraryAlbum:
    data = dict(row)
    data.pop("other_source", None)
    return LibraryAlbum.model_validate(data)
