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
