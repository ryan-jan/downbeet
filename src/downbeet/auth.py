"""Who's making a request: a browser session, an API token, or a trusted reverse proxy's header.

The UI and admin API need one of them (#15). Lidarr's routes don't, because Lidarr can't sign in:
/metadata, /healthz and the webhook, which has its own shared secret.
"""

import secrets
import time
from collections import defaultdict, deque
from enum import StrEnum
from ipaddress import ip_address

import structlog
from fastapi import HTTPException, Request, Response
from pydantic import BaseModel
from starlette.status import HTTP_401_UNAUTHORIZED, HTTP_429_TOO_MANY_REQUESTS

from downbeet.settings import Settings
from downbeet.store.auth import AuthError, AuthRepository, User

log = structlog.get_logger(__name__)

SESSION_COOKIE = "downbeet_session"


class Via(StrEnum):
    SESSION = "session"
    TOKEN = "token"  # noqa: S105
    PROXY = "proxy"


class Principal(BaseModel):
    user: User
    via: Via


def _proxy_user(request: Request, settings: Settings, repo: AuthRepository) -> User | None:
    header = settings.auth_proxy_header
    if header is None or request.client is None:
        return None
    name = request.headers.get(header, "").strip()
    if not name:
        return None
    try:
        peer = ip_address(request.client.host)
    except ValueError:
        return None
    if not any(peer in network for network in settings.auth_proxy_networks):
        log.warning("ignored the auth proxy header from an untrusted address", peer=str(peer))
        return None
    found = next((u for u in repo.users() if u.username.casefold() == name.casefold()), None)
    if found is not None:
        return found
    # The proxy vouches for the user, but tokens need an account to belong to. Its password is
    # random and never shown, so it can only sign in through the proxy.
    try:
        return repo.add_user(name, secrets.token_urlsafe(32))
    except AuthError as exc:
        log.warning("couldn't create an account for a proxy user", user=name, error=str(exc))
        return None


def _bearer(request: Request) -> str | None:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value.strip() or None if scheme.lower() == "bearer" else None


def identify(request: Request) -> Principal | None:
    settings: Settings = request.app.state.settings
    repo: AuthRepository = request.app.state.auth
    if (user := _proxy_user(request, settings, repo)) is not None:
        return Principal(user=user, via=Via.PROXY)
    if (token := _bearer(request)) is not None:
        user = repo.token_user(token)
        return Principal(user=user, via=Via.TOKEN) if user else None
    if (session := request.cookies.get(SESSION_COOKIE)) is not None:
        user = repo.session_user(session)
        return Principal(user=user, via=Via.SESSION) if user else None
    return None


def require_user(request: Request) -> Principal:
    """The route dependency for everything that needs signing in."""
    principal = identify(request)
    if principal is None:
        raise HTTPException(
            HTTP_401_UNAUTHORIZED,
            "Sign in, or send an API token as Authorization: Bearer <token>.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    request.state.principal = principal
    return principal


def _secure(request: Request, settings: Settings) -> bool:
    if settings.cookie_secure is not None:
        return settings.cookie_secure
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or forwarded == "https"


def set_session_cookie(request: Request, response: Response, token: str) -> None:
    settings: Settings = request.app.state.settings
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_days * 86400,
        httponly=True,
        # Strict, so no other site can make a browser send it. The UI only calls its own origin.
        samesite="strict",
        secure=_secure(request, settings),
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="strict")


class LoginLimiter:
    """Refuses sign-ins from an address after too many failures in a short window."""

    def __init__(self, failures: int = 10, window: float = 300.0):
        self._failures = failures
        self._window = window
        self._seen: defaultdict[str, deque[float]] = defaultdict(deque)

    def _recent(self, key: str) -> deque[float]:
        times = self._seen[key]
        cutoff = time.monotonic() - self._window
        while times and times[0] < cutoff:
            times.popleft()
        return times

    def check(self, key: str) -> None:
        if len(self._recent(key)) >= self._failures:
            raise HTTPException(
                HTTP_429_TOO_MANY_REQUESTS,
                "Too many failed sign-ins. Wait a few minutes and try again.",
            )

    def failed(self, key: str) -> None:
        self._recent(key).append(time.monotonic())

    def succeeded(self, key: str) -> None:
        self._seen.pop(key, None)
