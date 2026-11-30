"""SQLite connection handling and schema migrations for Downbeet's own database."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import structlog

log = structlog.get_logger(__name__)

# Each entry upgrades the schema by one version. Append new ones; never edit a released entry.
MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE release_mappings (
        id          INTEGER PRIMARY KEY,
        -- NOCASE matches the ASCII case-insensitivity of the SQL LIKE Lidarr searches old IDs with.
        source_id   TEXT NOT NULL UNIQUE COLLATE NOCASE,
        source      TEXT NOT NULL,
        release_id  TEXT NOT NULL,
        album_id    TEXT NOT NULL,
        artist_id   TEXT NOT NULL,
        origin      TEXT NOT NULL CHECK (origin IN ('backfill', 'ui', 'manual', 'proposal')),
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL
    );
    CREATE INDEX release_mappings_album ON release_mappings (album_id);
    CREATE INDEX release_mappings_release ON release_mappings (release_id);

    -- One row per album touched by an add, replace or delete, so that "changed since" also sees
    -- removals, which Lidarr only drops after a refresh.
    CREATE TABLE mapping_changes (
        id          INTEGER PRIMARY KEY,
        artist_id   TEXT NOT NULL,
        album_id    TEXT NOT NULL,
        changed_at  TEXT NOT NULL
    );
    CREATE INDEX mapping_changes_changed_at ON mapping_changes (changed_at);
    """,
    """
    -- Mappings suggested from Lidarr's manual import proposals, waiting for someone to accept them.
    CREATE TABLE proposals (
        id           INTEGER PRIMARY KEY,
        source_id    TEXT NOT NULL COLLATE NOCASE,
        source       TEXT NOT NULL,
        release_id   TEXT NOT NULL,
        album_id     TEXT NOT NULL,
        artist_id    TEXT NOT NULL,
        artist_name  TEXT NOT NULL,
        album_title  TEXT NOT NULL,
        folder       TEXT NOT NULL,
        file_count   INTEGER NOT NULL,
        score        REAL,
        reasons      TEXT NOT NULL,
        status       TEXT NOT NULL CHECK (status IN ('pending', 'accepted', 'rejected')),
        created_at   TEXT NOT NULL,
        decided_at   TEXT,
        -- A decision sticks: a rejected pair is never proposed again.
        UNIQUE (source_id, release_id)
    );
    CREATE INDEX proposals_status ON proposals (status);
    """,
    """
    -- Albums waiting to be tagged. One folder is one item, whichever sources found it.
    CREATE TABLE inbox_items (
        id                INTEGER PRIMARY KEY,
        folder            TEXT NOT NULL UNIQUE,
        lidarr_folder     TEXT,
        state             TEXT NOT NULL
                          CHECK (state IN ('new', 'in_progress', 'tagged', 'skipped', 'matched')),
        sources           TEXT NOT NULL,
        file_count        INTEGER,
        artist_name       TEXT,
        album_title       TEXT,
        lidarr_artist_id  INTEGER,
        lidarr_album_id   INTEGER,
        guess_album_id    TEXT,
        guess_release_id  TEXT,
        guess_score       REAL,
        guess_reasons     TEXT,
        proposal_id       INTEGER,
        created_at        TEXT NOT NULL,
        updated_at        TEXT NOT NULL
    );
    CREATE INDEX inbox_items_state ON inbox_items (state);
    """,
    """
    CREATE TABLE library_albums (
        lidarr_album_id     INTEGER PRIMARY KEY,
        lidarr_artist_id    INTEGER NOT NULL,
        artist_name         TEXT NOT NULL,
        artist_id           TEXT NOT NULL,
        title               TEXT NOT NULL,
        album_id            TEXT NOT NULL,
        release_id          TEXT,
        release_title       TEXT,
        file_count          INTEGER NOT NULL,
        lidarr_folder       TEXT NOT NULL,
        folder              TEXT NOT NULL,
        release_tag         TEXT,
        source_tag          TEXT,
        other_source        INTEGER NOT NULL,
        read_error          TEXT,
        scanned_at          TEXT NOT NULL
    );
    CREATE INDEX library_albums_order
        ON library_albums (artist_name COLLATE NOCASE, title COLLATE NOCASE);
    """,
    """
    CREATE TABLE users (
        id             INTEGER PRIMARY KEY,
        username       TEXT NOT NULL UNIQUE COLLATE NOCASE,
        password_hash  TEXT NOT NULL,
        created_at     TEXT NOT NULL
    );
    CREATE TABLE sessions (
        token_hash     TEXT PRIMARY KEY,
        user_id        INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        created_at     TEXT NOT NULL,
        expires_at     TEXT NOT NULL
    );
    CREATE TABLE api_tokens (
        id             INTEGER PRIMARY KEY,
        user_id        INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        name           TEXT NOT NULL,
        token_hash     TEXT NOT NULL UNIQUE,
        prefix         TEXT NOT NULL,
        created_at     TEXT NOT NULL,
        last_used_at   TEXT
    );
    """,
    """
    CREATE TABLE extra_releases (
        id          INTEGER PRIMARY KEY,
        source_id   TEXT NOT NULL UNIQUE COLLATE NOCASE,
        source      TEXT NOT NULL,
        album_id    TEXT NOT NULL,
        artist_id   TEXT NOT NULL,
        release     TEXT NOT NULL,
        origin      TEXT NOT NULL,
        added_by    TEXT,
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL
    );
    CREATE INDEX extra_releases_album ON extra_releases (album_id);
    """,
)


class Database:
    """Opens short-lived connections to one SQLite file."""

    def __init__(self, path: Path, busy_timeout_ms: int = 5000):
        self.path = path
        self._busy_timeout_ms = busy_timeout_ms

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {int(self._busy_timeout_ms)}")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """A transaction that takes the write lock up front, so checks and writes are atomic."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.close()

    def migrate(self) -> int:
        """Bring the schema up to date and return its version."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            current = conn.execute("PRAGMA user_version").fetchone()[0]
            if current > len(MIGRATIONS):
                raise RuntimeError(
                    f"{self.path} has schema version {current}, newer than this Downbeet "
                    f"understands ({len(MIGRATIONS)})"
                )
            for version, script in enumerate(MIGRATIONS[current:], start=current + 1):
                # executescript commits any open transaction first, so wrap the script itself.
                conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {version};\nCOMMIT;")
                log.info("migrated database", path=str(self.path), version=version)
            return len(MIGRATIONS)
        finally:
            conn.close()
