"""Signing in and out, first-run setup, accounts and API tokens.

The handlers are plain functions, so argon2 and SQLite run in FastAPI's thread pool.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from starlette.status import (
    HTTP_201_CREATED,
    HTTP_204_NO_CONTENT,
    HTTP_401_UNAUTHORIZED,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from downbeet.auth import (
    SESSION_COOKIE,
    LoginLimiter,
    Principal,
    Via,
    clear_session_cookie,
    identify,
    require_user,
    set_session_cookie,
)
from downbeet.settings import Settings
from downbeet.store.auth import (
    MIN_PASSWORD_LENGTH,
    ApiToken,
    AuthError,
    AuthRepository,
    SetupDone,
    User,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])

Signed = Annotated[Principal, Depends(require_user)]


class Credentials(BaseModel):
    username: str
    password: str


class AuthStatus(BaseModel):
    setup_needed: bool = Field(description="No account exists yet, so the first visitor makes one.")
    user: User | None = None
    via: Via | None = None
    proxy: bool = Field(description="A reverse proxy's header can sign users in.")
    min_password_length: int = MIN_PASSWORD_LENGTH


class NewToken(BaseModel):
    name: str


class CreatedToken(BaseModel):
    token: ApiToken
    value: str = Field(description="The token itself. It's only shown this once.")


class PasswordChange(BaseModel):
    current: str
    new: str


def _repo(request: Request) -> AuthRepository:
    repo: AuthRepository = request.app.state.auth
    return repo


def _limiter(request: Request) -> LoginLimiter:
    limiter: LoginLimiter = request.app.state.login_limiter
    return limiter


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _refuse(exc: AuthError) -> HTTPException:
    code = HTTP_409_CONFLICT if isinstance(exc, SetupDone) else HTTP_422_UNPROCESSABLE_CONTENT
    return HTTPException(code, str(exc))


@router.get("/status")
def status(request: Request) -> AuthStatus:
    """Whether setup is needed and who's signed in. Needs no sign-in, so the UI can ask first."""
    settings: Settings = request.app.state.settings
    principal = identify(request)
    return AuthStatus(
        setup_needed=not _repo(request).has_users(),
        user=principal.user if principal else None,
        via=principal.via if principal else None,
        proxy=settings.auth_proxy_header is not None,
    )


@router.post("/setup", status_code=HTTP_201_CREATED, responses={409: {}, 422: {}})
def setup(request: Request, response: Response, body: Credentials) -> User:
    """Create the first account and sign in as it. Refused once any account exists."""
    settings: Settings = request.app.state.settings
    repo = _repo(request)
    try:
        user = repo.add_user(body.username, body.password, first=True)
    except AuthError as exc:
        raise _refuse(exc) from exc
    set_session_cookie(request, response, repo.start_session(user, settings.session_lifetime))
    return user


@router.post("/login", responses={401: {}, 429: {}})
def login(request: Request, response: Response, body: Credentials) -> User:
    settings: Settings = request.app.state.settings
    limiter, key = _limiter(request), _client(request)
    limiter.check(key)
    repo = _repo(request)
    user = repo.verify(body.username.strip(), body.password)
    if user is None:
        limiter.failed(key)
        raise HTTPException(HTTP_401_UNAUTHORIZED, "Wrong username or password.")
    limiter.succeeded(key)
    set_session_cookie(request, response, repo.start_session(user, settings.session_lifetime))
    return user


@router.post("/logout", status_code=HTTP_204_NO_CONTENT)
def logout(request: Request, response: Response) -> None:
    if (token := request.cookies.get(SESSION_COOKIE)) is not None:
        _repo(request).end_session(token)
    clear_session_cookie(response)


@router.post("/password", status_code=HTTP_204_NO_CONTENT, responses={422: {}})
def change_password(request: Request, principal: Signed, body: PasswordChange) -> None:
    """Change your password. Every browser signed in as you, this one included, signs out."""
    try:
        _repo(request).change_password(principal.user, body.current, body.new)
    except AuthError as exc:
        raise _refuse(exc) from exc


@router.get("/users")
def list_users(request: Request, principal: Signed) -> list[User]:
    return _repo(request).users()


@router.post("/users", status_code=HTTP_201_CREATED, responses={422: {}})
def add_user(request: Request, principal: Signed, body: Credentials) -> User:
    try:
        return _repo(request).add_user(body.username, body.password)
    except AuthError as exc:
        raise _refuse(exc) from exc


@router.delete("/users/{user_id}", status_code=HTTP_204_NO_CONTENT, responses={422: {}})
def delete_user(request: Request, principal: Signed, user_id: int) -> None:
    try:
        _repo(request).delete_user(user_id, acting=principal.user)
    except AuthError as exc:
        raise _refuse(exc) from exc


@router.get("/tokens")
def list_tokens(request: Request, principal: Signed) -> list[ApiToken]:
    return _repo(request).tokens()


@router.post("/tokens", status_code=HTTP_201_CREATED, responses={422: {}})
def create_token(request: Request, principal: Signed, body: NewToken) -> CreatedToken:
    """A token for the CLI or a script, sent as Authorization: Bearer <token>."""
    try:
        token, value = _repo(request).create_token(principal.user, body.name)
    except AuthError as exc:
        raise _refuse(exc) from exc
    return CreatedToken(token=token, value=value)


@router.delete("/tokens/{token_id}", status_code=HTTP_204_NO_CONTENT, responses={422: {}})
def delete_token(request: Request, principal: Signed, token_id: int) -> None:
    try:
        _repo(request).delete_token(token_id)
    except AuthError as exc:
        raise _refuse(exc) from exc
