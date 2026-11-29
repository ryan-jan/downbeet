import sqlite3
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from downbeet.store import (
    Database,
    InvalidMapping,
    MappingConflict,
    MappingNotFound,
    MappingRepository,
    NewMapping,
    Origin,
)
from downbeet.store.db import MIGRATIONS

ARTIST = "8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11"
ALBUM = "48140466-cff6-3222-bd55-63c27e43190d"
JAPAN = "e9a123bd-711f-4e19-a06f-5aff5330daa8"
AUSTRALIA = "00163fb1-5ab7-4fec-b0dd-a915e2722340"
OTHER_ALBUM = "46b38f09-e90b-39eb-b04f-002da20f7f96"
OTHER_RELEASE = "78f3870c-dee3-4566-8bd9-ac4fe32fc393"


def mapping(source_id: str = "3064618", **overrides: Any) -> NewMapping:
    fields: dict[str, Any] = {
        "source_id": source_id,
        "source": "discogs",
        "release_id": JAPAN,
        "album_id": ALBUM,
        "artist_id": ARTIST,
        **overrides,
    }
    return NewMapping(**fields)


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "downbeet.db")
    database.migrate()
    return database


@pytest.fixture
def repo(db: Database) -> MappingRepository:
    return MappingRepository(db)


class TestAdd:
    def test_records_a_mapping(self, repo: MappingRepository) -> None:
        saved, changed = repo.add(mapping())

        assert changed
        assert saved.source_id == "3064618"
        assert saved.origin is Origin.MANUAL
        assert repo.get("3064618") == saved

    def test_same_pair_again_is_a_no_op(self, repo: MappingRepository) -> None:
        first, _ = repo.add(mapping())

        again, changed = repo.add(mapping(origin=Origin.BACKFILL))

        assert not changed
        assert again == first

    def test_same_id_for_another_release_is_a_conflict(self, repo: MappingRepository) -> None:
        repo.add(mapping())

        with pytest.raises(MappingConflict) as exc:
            repo.add(mapping(release_id=AUSTRALIA))

        assert exc.value.existing.release_id == JAPAN
        assert repo.get("3064618").release_id == JAPAN  # type: ignore[union-attr]

    def test_replace_moves_the_id(self, repo: MappingRepository) -> None:
        repo.add(mapping())

        moved, changed = repo.add(mapping(release_id=AUSTRALIA), replace=True)

        assert changed
        assert moved.release_id == AUSTRALIA
        assert moved.created_at < moved.updated_at

    def test_uniqueness_ignores_case(self, repo: MappingRepository) -> None:
        # Lidarr searches old IDs with SQLite LIKE, which ignores ASCII case.
        repo.add(mapping("abc123", source="deezer"))

        with pytest.raises(MappingConflict):
            repo.add(mapping("ABC123", source="deezer", release_id=AUSTRALIA))
        with pytest.raises(MappingConflict):
            repo.add(mapping("ABC123", source="deezer"))
        assert repo.get("ABC123").source_id == "abc123"  # type: ignore[union-attr]

    def test_source_id_cannot_be_a_mapped_release_id(self, repo: MappingRepository) -> None:
        repo.add(mapping())

        with pytest.raises(InvalidMapping):
            repo.add(mapping(JAPAN.upper(), source="musicbrainz", release_id=AUSTRALIA))

    def test_release_cannot_be_a_recorded_source_id(self, repo: MappingRepository) -> None:
        repo.add(mapping(OTHER_RELEASE, source="musicbrainz"))

        with pytest.raises(InvalidMapping):
            repo.add(mapping("3064618", release_id=OTHER_RELEASE))

    def test_source_id_cannot_be_its_own_release(self, repo: MappingRepository) -> None:
        with pytest.raises(InvalidMapping):
            repo.add(mapping(JAPAN, source="musicbrainz"))


class TestValidation:
    @pytest.mark.parametrize(
        "source_id",
        ['30"64', "30%64", "30_64", "30\\64", "30\n64", " 3064618", "3064618 ", ""],
        ids=["quote", "percent", "underscore", "backslash", "newline", "lead", "trail", "empty"],
    )
    def test_rejects_ids_lidarr_cannot_match(self, source_id: str) -> None:
        with pytest.raises(ValidationError):
            mapping(source_id)

    def test_accepts_urls_and_unicode(self) -> None:
        assert mapping("https://artist.bandcamp.com/album/dummy").source_id
        assert mapping("Dummy-é").source_id

    def test_normalises_mbids(self) -> None:
        assert mapping(release_id=JAPAN.upper()).release_id == JAPAN

    @pytest.mark.parametrize("field", ["release_id", "album_id", "artist_id"])
    def test_rejects_non_mbid_ids(self, field: str) -> None:
        with pytest.raises(ValidationError):
            mapping(**{field: "3064618"})

    def test_rejects_unknown_origin(self) -> None:
        with pytest.raises(ValidationError):
            mapping(origin="guess")


class TestDelete:
    def test_removes_the_mapping(self, repo: MappingRepository) -> None:
        repo.add(mapping())

        deleted = repo.delete("3064618")

        assert deleted.release_id == JAPAN
        assert repo.get("3064618") is None

    def test_missing_is_an_error(self, repo: MappingRepository) -> None:
        with pytest.raises(MappingNotFound):
            repo.delete("nope")


class TestQueries:
    def test_lists_by_album(self, repo: MappingRepository) -> None:
        repo.add(mapping("1"))
        repo.add(mapping("2", release_id=AUSTRALIA))
        repo.add(mapping("3", release_id=OTHER_RELEASE, album_id=OTHER_ALBUM))

        found = repo.list_by_album(ALBUM)

        assert [m.source_id for m in found] == ["1", "2"]

    def test_filters_combine(self, repo: MappingRepository) -> None:
        repo.add(mapping("1"))
        repo.add(mapping("2", source="deezer"))

        assert [m.source_id for m in repo.find(album_id=ALBUM, source="deezer")] == ["2"]
        assert repo.find(release_id=AUSTRALIA) == []

    def test_changed_since_sees_adds_moves_and_deletes(self, repo: MappingRepository) -> None:
        before = datetime.now(UTC) - timedelta(seconds=1)
        repo.add(mapping("1"))
        checkpoint = datetime.now(UTC)
        assert repo.artists_changed_since(checkpoint) == []

        other_artist = "a74b1b7f-71a5-4011-9441-d0b5e4122711"
        repo.add(
            mapping("1", release_id=OTHER_RELEASE, album_id=OTHER_ALBUM, artist_id=other_artist),
            replace=True,
        )

        # A move touches the album it left as well as the one it joined.
        assert repo.albums_changed_since(checkpoint) == sorted([ALBUM, OTHER_ALBUM])
        assert repo.artists_changed_since(checkpoint) == sorted([ARTIST, other_artist])

        after_move = datetime.now(UTC)
        repo.delete("1")
        assert repo.albums_changed_since(after_move) == [OTHER_ALBUM]
        assert repo.artists_changed_since(before) == sorted([ARTIST, other_artist])

    def test_no_op_add_is_not_a_change(self, repo: MappingRepository) -> None:
        repo.add(mapping())
        checkpoint = datetime.now(UTC)

        repo.add(mapping())

        assert repo.albums_changed_since(checkpoint) == []

    def test_changed_since_needs_an_aware_timestamp(self, repo: MappingRepository) -> None:
        with pytest.raises(ValueError, match="timezone"):
            repo.artists_changed_since(datetime(2026, 1, 1))


class TestPersistence:
    def test_mappings_survive_reopening(self, tmp_path: Path) -> None:
        path = tmp_path / "downbeet.db"
        first = Database(path)
        first.migrate()
        MappingRepository(first).add(mapping())

        second = Database(path)
        second.migrate()

        assert MappingRepository(second).get("3064618") is not None

    def test_migrate_is_idempotent_and_versioned(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "sub" / "downbeet.db")

        assert db.migrate() == len(MIGRATIONS)
        assert db.migrate() == len(MIGRATIONS)
        with sqlite3.connect(db.path) as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"

    def test_refuses_a_newer_schema(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "downbeet.db")
        db.migrate()
        with sqlite3.connect(db.path) as conn:
            conn.execute(f"PRAGMA user_version = {len(MIGRATIONS) + 1}")

        with pytest.raises(RuntimeError, match="newer"):
            db.migrate()

    def test_a_failed_write_leaves_nothing_behind(self, repo: MappingRepository) -> None:
        repo.add(mapping())
        checkpoint = datetime.now(UTC)

        with pytest.raises(MappingConflict):
            repo.add(mapping(release_id=AUSTRALIA))

        assert repo.albums_changed_since(checkpoint) == []


def _race(workers: int, task: Callable[[int], object]) -> list[object]:
    barrier = threading.Barrier(workers)
    results: list[object] = [None] * workers

    def run(i: int) -> None:
        barrier.wait()
        try:
            results[i] = task(i)
        except Exception as exc:
            results[i] = exc

    threads = [threading.Thread(target=run, args=(i,)) for i in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


class TestConcurrency:
    def test_one_id_racing_for_different_releases_has_one_winner(self, db: Database) -> None:
        releases = [JAPAN, AUSTRALIA, OTHER_RELEASE, "8f468f36-8c7e-4fc1-9166-50664d267127"] * 3

        results = _race(
            len(releases),
            lambda i: MappingRepository(db).add(mapping(release_id=releases[i])),
        )

        winners = [r for r in results if isinstance(r, tuple)]
        losers = [r for r in results if isinstance(r, MappingConflict)]
        # Workers that picked the winning release see a no-op, the rest a conflict.
        assert len(winners) + len(losers) == len(releases)
        winning_release = MappingRepository(db).get("3064618").release_id  # type: ignore[union-attr]
        assert all(m.release_id == winning_release for m, _ in winners)
        assert sum(1 for _, changed in winners if changed) == 1

    def test_concurrent_distinct_ids_are_all_recorded(self, db: Database) -> None:
        results = _race(16, lambda i: MappingRepository(db).add(mapping(str(1000 + i))))

        assert all(isinstance(r, tuple) for r in results)
        assert len(MappingRepository(db).find()) == 16
