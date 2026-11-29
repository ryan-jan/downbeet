import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI

from downbeet.app import create_app
from downbeet.metadata.inject import AlbumDocument, add_recent_items
from downbeet.settings import Settings
from downbeet.store import MappingRepository, NewMapping

UPSTREAM = "https://metadata.test/api/v0.4"
FIXTURES = Path(__file__).parent / "fixtures" / "metadata"

COWBOYS_ALBUM = "952da497-62da-4409-ae43-9f822e200927"
COWBOYS_RELEASE = "0f710c8f-5ea6-4424-9add-584d3f527675"
PORTISHEAD = "8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11"
DUMMY = "48140466-cff6-3222-bd55-63c27e43190d"
JAPAN = "e9a123bd-711f-4e19-a06f-5aff5330daa8"
AUSTRALIA = "00163fb1-5ab7-4fec-b0dd-a915e2722340"


def album_json(*releases: dict[str, Any], album_old_ids: list[str] | None = None) -> bytes:
    """The upstream's shape: lowercase album keys, `Releases`, PascalCase release keys."""
    return json.dumps(
        {
            "id": DUMMY,
            "oldids": album_old_ids or [],
            "title": "Dummy",
            "Releases": list(releases),
        },
        separators=(",", ":"),
    ).encode()


def release(rid: str, old_ids: list[str] | None = None) -> dict[str, Any]:
    return {"Id": rid, "OldIds": old_ids or [], "Title": "Dummy"}


def old_ids_by_release(body: bytes) -> dict[str, list[str]]:
    return {r["Id"]: r["OldIds"] for r in json.loads(body)["Releases"]}


class TestAlbumDocument:
    def test_adds_ids_to_the_mapped_release_only(self) -> None:
        doc = AlbumDocument.parse(album_json(release(JAPAN), release(AUSTRALIA)))
        assert doc is not None

        doc.add_old_ids({JAPAN: ["3064618"]})

        result = json.loads(doc.to_bytes())
        assert old_ids_by_release(doc.to_bytes()) == {JAPAN: ["3064618"], AUSTRALIA: []}
        assert result["oldids"] == []
        assert doc.added == {JAPAN: ["3064618"]}

    def test_keeps_existing_ids_and_their_order(self) -> None:
        doc = AlbumDocument.parse(album_json(release(JAPAN, ["b", "a"])))
        assert doc is not None

        doc.add_old_ids({JAPAN: ["3064618", "A", "3064618"]})

        # "A" is already there as "a" as far as Lidarr's case-insensitive LIKE is concerned.
        assert old_ids_by_release(doc.to_bytes()) == {JAPAN: ["b", "a", "3064618"]}

    def test_nothing_to_add_leaves_added_empty(self) -> None:
        doc = AlbumDocument.parse(album_json(release(JAPAN, ["3064618"])))
        assert doc is not None

        doc.add_old_ids({JAPAN: ["3064618"], AUSTRALIA: ["999"]})

        assert doc.added == {}

    def test_skips_an_id_another_release_already_uses(self) -> None:
        doc = AlbumDocument.parse(album_json(release(JAPAN), release(AUSTRALIA, ["3064618"])))
        assert doc is not None

        doc.add_old_ids({JAPAN: ["3064618"]})

        assert doc.added == {}

    def test_skips_an_id_that_is_another_release_s_own_id(self) -> None:
        doc = AlbumDocument.parse(album_json(release(JAPAN), release(AUSTRALIA)))
        assert doc is not None

        doc.add_old_ids({JAPAN: [AUSTRALIA.upper()]})

        assert doc.added == {}

    def test_never_adds_one_id_to_two_releases(self) -> None:
        doc = AlbumDocument.parse(album_json(release(JAPAN), release(AUSTRALIA)))
        assert doc is not None

        doc.add_old_ids({JAPAN: ["3064618"], AUSTRALIA: ["3064618"]})

        assert sum(len(v) for v in doc.added.values()) == 1

    @pytest.mark.parametrize("old_ids", [None, "missing"])
    def test_creates_old_ids_when_absent_or_null(self, old_ids: str | None) -> None:
        r: dict[str, Any] = {"Id": JAPAN}
        if old_ids is None:
            r["OldIds"] = None
        doc = AlbumDocument.parse(album_json(r))
        assert doc is not None

        doc.add_old_ids({JAPAN: ["3064618"]})

        assert old_ids_by_release(doc.to_bytes()) == {JAPAN: ["3064618"]}

    @pytest.mark.parametrize("body", [b"not json", b"[]", b'{"id": "x"}', b'{"Releases": 3}'])
    def test_odd_shapes_have_no_release_ids(self, body: bytes) -> None:
        doc = AlbumDocument.parse(body)
        assert doc is None or doc.release_ids() == []


class TestAddRecentItems:
    def test_merges_without_duplicates_and_updates_count(self) -> None:
        body = b'{"since":"x","count":2,"limited":false,"items":["a","b"]}'

        merged = add_recent_items(body, ["B", "c", "c"])

        assert merged is not None
        assert json.loads(merged) == {
            "since": "x",
            "count": 3,
            "limited": False,
            "items": ["a", "b", "c"],
        }

    @pytest.mark.parametrize("extra", [[], ["a"]])
    def test_nothing_new_returns_none(self, extra: list[str]) -> None:
        assert add_recent_items(b'{"count":1,"items":["a"]}', extra) is None

    @pytest.mark.parametrize("body", [b"oops", b"[]", b'{"count":0}'])
    def test_unexpected_shape_returns_none(self, body: bytes) -> None:
        assert add_recent_items(body, ["a"]) is None


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", metadata_upstream_url=UPSTREAM)


@pytest.fixture
def upstream() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=UPSTREAM, assert_all_called=False) as router:
        yield router


def record(app: FastAPI, source_id: str, release_id: str, album_id: str = DUMMY) -> None:
    repo: MappingRepository = app.state.mappings
    repo.add(
        NewMapping(
            source_id=source_id,
            source="discogs",
            release_id=release_id,
            album_id=album_id,
            artist_id=PORTISHEAD,
        )
    )


def set_changed_at(settings: Settings, at: datetime) -> None:
    with sqlite3.connect(settings.database_path) as conn:
        conn.execute(
            "UPDATE mapping_changes SET changed_at = ?",
            (at.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),),
        )


class TestAlbumRoute:
    async def test_adds_recorded_ids_to_a_real_response(
        self, client: httpx.AsyncClient, app: FastAPI, upstream: respx.MockRouter
    ) -> None:
        recorded = (FIXTURES / f"album-{COWBOYS_ALBUM}.json").read_bytes()
        upstream.get(f"/album/{COWBOYS_ALBUM}").respond(
            200, content=recorded, headers={"Content-Type": "application/json"}
        )
        record(app, "1234567", COWBOYS_RELEASE, COWBOYS_ALBUM)

        response = await client.get(f"/metadata/album/{COWBOYS_ALBUM}")

        expected = json.loads(recorded)
        expected["Releases"][0]["OldIds"] = ["1234567"]
        assert response.json() == expected
        assert response.headers["content-length"] == str(len(response.content))
        assert response.headers["content-type"] == "application/json"

    async def test_unmapped_response_is_byte_identical(
        self, client: httpx.AsyncClient, app: FastAPI, upstream: respx.MockRouter
    ) -> None:
        recorded = (FIXTURES / f"album-{COWBOYS_ALBUM}.json").read_bytes()
        upstream.get(f"/album/{COWBOYS_ALBUM}").respond(200, content=recorded)
        record(app, "3064618", JAPAN)

        response = await client.get(f"/metadata/album/{COWBOYS_ALBUM}")

        assert response.content == recorded

    async def test_finds_mappings_after_a_redirect(
        self, client: httpx.AsyncClient, app: FastAPI, upstream: respx.MockRouter
    ) -> None:
        upstream.get("/album/old-album-id").respond(308, headers={"Location": f"./{DUMMY}"})
        upstream.get(f"/album/{DUMMY}").respond(200, content=album_json(release(JAPAN)))
        record(app, "3064618", JAPAN)

        response = await client.get("/metadata/album/old-album-id")

        assert old_ids_by_release(response.content) == {JAPAN: ["3064618"]}

    async def test_injection_off_is_pure_pass_through(
        self, tmp_path: Path, upstream: respx.MockRouter
    ) -> None:
        settings = Settings(
            data_dir=tmp_path / "off",
            metadata_upstream_url=UPSTREAM,
            metadata_inject=False,
        )
        app = create_app(settings)
        body = album_json(release(JAPAN))
        upstream.get(f"/album/{DUMMY}").respond(200, content=body)
        recent = b'{"count":0,"items":[]}'
        upstream.get("/recent/artist").respond(200, content=recent)

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c,
        ):
            record(app, "3064618", JAPAN)
            album = await c.get(f"/metadata/album/{DUMMY}")
            changed = await c.get("/metadata/recent/artist", params={"since": "0"})

        assert album.content == body
        assert changed.content == recent

    @pytest.mark.parametrize("status", [404, 503])
    async def test_errors_pass_through(
        self, client: httpx.AsyncClient, app: FastAPI, upstream: respx.MockRouter, status: int
    ) -> None:
        upstream.get(f"/album/{DUMMY}").respond(status, text="no")
        record(app, "3064618", JAPAN)

        response = await client.get(f"/metadata/album/{DUMMY}")

        assert (response.status_code, response.text) == (status, "no")


class TestRecentRoutes:
    SINCE = datetime(2026, 11, 29, 8, 0, 0, tzinfo=UTC)

    async def test_adds_artists_changed_after_since(
        self,
        client: httpx.AsyncClient,
        app: FastAPI,
        settings: Settings,
        upstream: respx.MockRouter,
    ) -> None:
        recorded = (FIXTURES / "recent-artist.json").read_bytes()
        upstream.get("/recent/artist").respond(200, content=recorded)
        record(app, "3064618", JAPAN)
        set_changed_at(settings, self.SINCE.replace(microsecond=1))

        response = await client.get(
            "/metadata/recent/artist", params={"since": int(self.SINCE.timestamp())}
        )

        data = json.loads(response.content)
        original = json.loads(recorded)
        assert data["items"] == [*original["items"], PORTISHEAD]
        assert data["count"] == original["count"] + 1
        assert data["limited"] is False

    async def test_changes_at_or_before_since_are_left_out(
        self,
        client: httpx.AsyncClient,
        app: FastAPI,
        settings: Settings,
        upstream: respx.MockRouter,
    ) -> None:
        recorded = (FIXTURES / "recent-artist.json").read_bytes()
        upstream.get("/recent/artist").respond(200, content=recorded)
        record(app, "3064618", JAPAN)
        set_changed_at(settings, self.SINCE)

        response = await client.get(
            "/metadata/recent/artist", params={"since": int(self.SINCE.timestamp())}
        )

        assert response.content == recorded

    async def test_adds_albums_to_recent_album(
        self,
        client: httpx.AsyncClient,
        app: FastAPI,
        settings: Settings,
        upstream: respx.MockRouter,
    ) -> None:
        upstream.get("/recent/album").respond(200, content=b'{"count":1,"items":["x"]}')
        record(app, "3064618", JAPAN)
        set_changed_at(settings, self.SINCE.replace(second=30))

        response = await client.get(
            "/metadata/recent/album", params={"since": int(self.SINCE.timestamp())}
        )

        assert json.loads(response.content) == {"count": 2, "items": ["x", DUMMY]}

    async def test_already_listed_artist_is_byte_identical(
        self,
        client: httpx.AsyncClient,
        app: FastAPI,
        settings: Settings,
        upstream: respx.MockRouter,
    ) -> None:
        body = json.dumps({"count": 1, "items": [PORTISHEAD]}).encode()
        upstream.get("/recent/artist").respond(200, content=body)
        record(app, "3064618", JAPAN)

        response = await client.get("/metadata/recent/artist", params={"since": "0"})

        assert response.content == body

    @pytest.mark.parametrize("query", [{}, {"since": "yesterday"}, {"since": "99999999999999"}])
    async def test_missing_or_bad_since_passes_through(
        self,
        client: httpx.AsyncClient,
        app: FastAPI,
        upstream: respx.MockRouter,
        query: dict[str, str],
    ) -> None:
        body = b'{"count":0,"items":[]}'
        upstream.get("/recent/artist").respond(200, content=body)
        record(app, "3064618", JAPAN)

        response = await client.get("/metadata/recent/artist", params=query)

        assert response.content == body
