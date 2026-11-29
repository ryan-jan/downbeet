"""Signs test clients in with a real account and API token, as the CLI would."""

from typing import Any, Protocol, TypeVar

from fastapi import FastAPI

from downbeet.store.auth import AuthRepository

USERNAME = "test-user"
PASSWORD = "test-password-1"  # noqa: S105


def token_for(app: FastAPI) -> str:
    """An API token for the test account, creating the account on first use. Needs the lifespan."""
    repo: AuthRepository = app.state.auth
    user = next((u for u in repo.users() if u.username == USERNAME), None)
    if user is None:
        user = repo.add_user(USERNAME, PASSWORD)
    _, value = repo.create_token(user, "tests")
    return value


class HasHeaders(Protocol):
    @property
    def headers(self) -> Any: ...


C = TypeVar("C", bound=HasHeaders)


def sign_in(app: FastAPI, client: C) -> C:
    """Sends the test account's token with every request `client` makes. Returns the client."""
    client.headers["Authorization"] = f"Bearer {token_for(app)}"
    return client
