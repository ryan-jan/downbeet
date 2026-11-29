from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from signing_in import USERNAME, token_for

from downbeet.app import create_app
from downbeet.settings import Settings

UPSTREAM = "https://metadata.test/api/v0.4"
ALICE = {"username": "alice", "password": "correct horse battery"}


def cookie_flags(response: httpx.Response) -> str:
    return str(response.headers.get("set-cookie", "")).lower()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", metadata_upstream_url=UPSTREAM)


@pytest.fixture
def upstream() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=UPSTREAM, assert_all_called=False) as router:
        router.get("/recent/artist").respond(200, json={"count": 0, "items": []})
        yield router


class TestWhatNeedsSigningIn:
    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", "/api/inbox"),
            ("GET", "/api/inbox/next"),
            ("GET", "/api/mappings"),
            ("POST", "/api/mappings"),
            ("GET", "/api/proposals"),
            ("GET", "/api/library"),
            ("POST", "/api/library/queue"),
            ("GET", "/api/tagging/status"),
            ("GET", "/api/backfill"),
            ("GET", "/api/auth/tokens"),
            ("GET", "/api/auth/users"),
        ],
    )
    async def test_the_ui_and_admin_api_need_signing_in(
        self, anonymous: httpx.AsyncClient, method: str, path: str
    ) -> None:
        response = await anonymous.request(method, path, json={})

        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"

    async def test_lidarrs_routes_and_health_stay_open(
        self, anonymous: httpx.AsyncClient, upstream: respx.MockRouter
    ) -> None:
        assert (await anonymous.get("/healthz")).status_code == 200
        metadata = await anonymous.get("/metadata/recent/artist", params={"since": "0"})
        assert metadata.status_code == 200
        # Off without a secret, which is a 404 from the webhook itself, not a sign-in refusal.
        assert (await anonymous.post("/api/inbox/lidarr-webhook", json={})).status_code == 404
        assert (await anonymous.get("/api/auth/status")).status_code == 200

    async def test_a_wrong_token_is_refused(self, anonymous: httpx.AsyncClient) -> None:
        response = await anonymous.get(
            "/api/inbox", headers={"Authorization": "Bearer dbt_not-a-real-token"}
        )

        assert response.status_code == 401


class TestFirstRun:
    async def test_the_first_visitor_creates_the_account(
        self, anonymous: httpx.AsyncClient
    ) -> None:
        before = (await anonymous.get("/api/auth/status")).json()

        created = await anonymous.post("/api/auth/setup", json=ALICE)

        assert before["setup_needed"] is True
        assert before["user"] is None
        assert created.status_code == 201
        assert created.json()["username"] == "alice"
        flags = cookie_flags(created)
        assert "downbeet_session=" in flags
        assert "httponly" in flags
        assert "samesite=strict" in flags
        # Plain HTTP, so not Secure, or the browser would never send it back.
        assert "secure" not in flags.replace("samesite", "")
        after = (await anonymous.get("/api/auth/status")).json()
        assert after["setup_needed"] is False
        assert (after["user"]["username"], after["via"]) == ("alice", "session")
        assert (await anonymous.get("/api/inbox")).status_code == 200

    async def test_setup_is_refused_once_there_is_an_account(
        self, anonymous: httpx.AsyncClient
    ) -> None:
        await anonymous.post("/api/auth/setup", json=ALICE)
        anonymous.cookies.clear()

        again = await anonymous.post(
            "/api/auth/setup", json={"username": "mallory", "password": "also long enough"}
        )

        assert again.status_code == 409
        assert "Sign in instead" in again.text

    async def test_passwords_need_some_length(self, anonymous: httpx.AsyncClient) -> None:
        response = await anonymous.post(
            "/api/auth/setup", json={"username": "alice", "password": "short"}
        )

        assert response.status_code == 422
        assert "at least 10 characters" in response.text


class TestSessions:
    @pytest.fixture
    async def alice(self, anonymous: httpx.AsyncClient) -> httpx.AsyncClient:
        await anonymous.post("/api/auth/setup", json=ALICE)
        anonymous.cookies.clear()
        return anonymous

    async def test_sign_in_and_out(self, alice: httpx.AsyncClient) -> None:
        wrong = await alice.post("/api/auth/login", json={**ALICE, "password": "not it at all"})
        assert wrong.status_code == 401
        assert (await alice.get("/api/inbox")).status_code == 401

        signed_in = await alice.post("/api/auth/login", json=ALICE)
        assert signed_in.status_code == 200
        assert (await alice.get("/api/inbox")).status_code == 200
        session = alice.cookies["downbeet_session"]

        out = await alice.post("/api/auth/logout")
        assert out.status_code == 204
        assert "downbeet_session" not in alice.cookies
        # The old cookie is no good either, even if a browser kept it.
        alice.cookies.set("downbeet_session", session)
        stale = await alice.get("/api/inbox")
        assert stale.status_code == 401

    async def test_usernames_ignore_case_and_unknown_ones_fail_the_same(
        self, alice: httpx.AsyncClient
    ) -> None:
        assert (await alice.post("/api/auth/login", json={**ALICE, "username": "ALICE"})).is_success
        unknown = await alice.post("/api/auth/login", json={**ALICE, "username": "bob"})
        assert unknown.status_code == 401
        assert unknown.json()["detail"] == "Wrong username or password."

    async def test_too_many_failures_are_refused_for_a_while(
        self, alice: httpx.AsyncClient
    ) -> None:
        for _ in range(10):
            await alice.post("/api/auth/login", json={**ALICE, "password": "guessing wrong"})

        locked = await alice.post("/api/auth/login", json=ALICE)

        assert locked.status_code == 429

    async def test_changing_the_password_signs_everyone_out(self, alice: httpx.AsyncClient) -> None:
        await alice.post("/api/auth/login", json=ALICE)
        wrong = await alice.post(
            "/api/auth/password", json={"current": "not it", "new": "a brand new password"}
        )
        changed = await alice.post(
            "/api/auth/password",
            json={"current": ALICE["password"], "new": "a brand new password"},
        )

        assert wrong.status_code == 422
        assert changed.status_code == 204
        assert (await alice.get("/api/inbox")).status_code == 401
        old = await alice.post("/api/auth/login", json=ALICE)
        new = await alice.post(
            "/api/auth/login", json={**ALICE, "password": "a brand new password"}
        )
        assert (old.status_code, new.status_code) == (401, 200)

    async def test_the_cookie_is_secure_over_https(self, alice: httpx.AsyncClient) -> None:
        behind_proxy = await alice.post(
            "/api/auth/login", json=ALICE, headers={"X-Forwarded-Proto": "https"}
        )

        assert "; secure" in cookie_flags(behind_proxy)


class TestTokensAndUsers:
    async def test_tokens_work_until_deleted(
        self, app: FastAPI, client: httpx.AsyncClient, anonymous: httpx.AsyncClient
    ) -> None:
        created = (await client.post("/api/auth/tokens", json={"name": "cron"})).json()
        value = created["value"]
        listed = (await client.get("/api/auth/tokens")).json()
        headers = {"Authorization": f"Bearer {value}"}
        works = await anonymous.get("/api/inbox", headers=headers)

        await client.delete(f"/api/auth/tokens/{created['token']['id']}")

        assert value.startswith("dbt_")
        assert created["token"]["prefix"] == value[:8]
        assert "cron" in [t["name"] for t in listed]
        # The value is shown once, when it's made, and never listed.
        assert value not in str(listed)
        assert works.status_code == 200
        assert (await anonymous.get("/api/inbox", headers=headers)).status_code == 401

    async def test_users_can_add_others_but_not_delete_themselves(
        self, client: httpx.AsyncClient, anonymous: httpx.AsyncClient
    ) -> None:
        added = await client.post("/api/auth/users", json=ALICE)
        duplicate = await client.post("/api/auth/users", json={**ALICE, "username": "Alice"})
        users = {u["username"]: u["id"] for u in (await client.get("/api/auth/users")).json()}

        assert added.status_code == 201
        assert duplicate.status_code == 422
        assert set(users) == {"alice", USERNAME}
        mine = await client.delete(f"/api/auth/users/{users[USERNAME]}")
        assert mine.status_code == 422
        assert (await client.delete(f"/api/auth/users/{users['alice']}")).status_code == 204
        login = await anonymous.post("/api/auth/login", json=ALICE)
        assert login.status_code == 401


class TestProxyHeader:
    @pytest.fixture
    async def proxied(self, tmp_path: Path) -> AsyncIterator[Any]:
        async def make(**settings: Any) -> httpx.AsyncClient:
            app = create_app(Settings(data_dir=tmp_path / "data", **settings))
            stack.append(app.router.lifespan_context(app))
            await stack[-1].__aenter__()
            # ASGITransport connects from 127.0.0.1 unless told otherwise.
            client = httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://downbeet.test"
            )
            clients.append(client)
            return client

        stack: list[Any] = []
        clients: list[httpx.AsyncClient] = []
        yield make
        for c in clients:
            await c.aclose()
        for ctx in reversed(stack):
            await ctx.__aexit__(None, None, None)

    async def test_off_by_default(self, proxied: Any) -> None:
        client = await proxied()

        response = await client.get("/api/inbox", headers={"Remote-User": "alice"})

        assert response.status_code == 401

    async def test_signs_in_as_the_header_from_a_trusted_proxy(self, proxied: Any) -> None:
        client = await proxied(auth_proxy_header="Remote-User")

        inbox = await client.get("/api/inbox", headers={"Remote-User": "alice"})
        status = (await client.get("/api/auth/status", headers={"Remote-User": "alice"})).json()

        assert inbox.status_code == 200
        assert (status["user"]["username"], status["via"], status["proxy"]) == (
            "alice",
            "proxy",
            True,
        )

    async def test_ignores_the_header_from_anywhere_else(self, proxied: Any) -> None:
        client = await proxied(auth_proxy_header="Remote-User", auth_proxy_networks=["10.0.0.0/8"])

        response = await client.get("/api/inbox", headers={"Remote-User": "alice"})

        assert response.status_code == 401


class TestMetadataPort:
    @pytest.fixture
    def settings(self, tmp_path: Path) -> Settings:
        return Settings(
            data_dir=tmp_path / "data",
            metadata_upstream_url=UPSTREAM,
            port=8338,
            metadata_port=8339,
        )

    async def test_metadata_only_answers_on_its_own_port(
        self, app: FastAPI, anonymous: httpx.AsyncClient, upstream: respx.MockRouter
    ) -> None:
        main = "http://downbeet.test:8338"
        meta = "http://downbeet.test:8339"
        token = {"Authorization": f"Bearer {token_for(app)}"}

        on_meta = await anonymous.get(f"{meta}/metadata/recent/artist", params={"since": "0"})
        api_on_meta = await anonymous.get(f"{meta}/api/inbox", headers=token)
        health_on_meta = await anonymous.get(f"{meta}/healthz")
        meta_on_main = await anonymous.get(f"{main}/metadata/recent/artist", params={"since": "0"})
        api_on_main = await anonymous.get(f"{main}/api/inbox", headers=token)

        assert on_meta.status_code == 200
        assert api_on_meta.status_code == 404
        assert health_on_meta.status_code == 200
        assert meta_on_main.status_code == 404
        assert api_on_main.status_code == 200

    def test_the_ports_must_differ(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="must differ"):
            Settings(data_dir=tmp_path, port=8338, metadata_port=8338)
