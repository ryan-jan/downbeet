"""Inbox API: albums waiting to be tagged, and the Lidarr webhook that adds to them."""

import base64
import hmac
from enum import StrEnum
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Query, Request, Response
from pydantic import BaseModel, SecretStr
from starlette.status import (
    HTTP_200_OK,
    HTTP_201_CREATED,
    HTTP_202_ACCEPTED,
    HTTP_401_UNAUTHORIZED,
    HTTP_404_NOT_FOUND,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from downbeet.folders import InvalidFolder, check_folder
from downbeet.inbox import InboxFeed
from downbeet.settings import Settings
from downbeet.store import (
    OPEN_STATES,
    InboxItem,
    InboxItemNotFound,
    InboxRepository,
    InboxSource,
    InboxState,
    NewInboxItem,
)

router = APIRouter(prefix="/api/inbox", tags=["inbox"])
# Lidarr can't sign in, so its webhook has a router of its own, outside authentication, and is
# checked against its shared secret instead.
webhook_router = APIRouter(prefix="/api/inbox", tags=["inbox"])

# Lidarr's import events with files worth tagging. "test" is Lidarr's "Test" button.
WEBHOOK_EVENTS = {"download", "importfailure"}


class StateFilter(StrEnum):
    OPEN = "open"
    NEW = "new"
    IN_PROGRESS = "in_progress"
    TAGGED = "tagged"
    SKIPPED = "skipped"
    MATCHED = "matched"
    ALL = "all"


class InboxItemOut(InboxItem):
    lidarr_album_url: str | None = None


class AddFolder(BaseModel):
    folder: str


def _repo(request: Request) -> InboxRepository:
    repo: InboxRepository = request.app.state.inbox
    return repo


def _out(request: Request, item: InboxItem) -> InboxItemOut:
    settings: Settings = request.app.state.settings
    url = settings.lidarr_album_url(item.guess_album_id)
    return InboxItemOut(**item.model_dump(), lidarr_album_url=url)


@router.get("")
def list_items(
    request: Request,
    state: Annotated[StateFilter, Query()] = StateFilter.OPEN,
    source: Annotated[InboxSource | None, Query()] = None,
) -> list[InboxItemOut]:
    """Open items (new or in progress) by default."""
    states: Any
    if state is StateFilter.OPEN:
        states = OPEN_STATES
    elif state is StateFilter.ALL:
        states = None
    else:
        states = [InboxState(state.value)]
    return [_out(request, i) for i in _repo(request).find(states, source)]


@router.post("", status_code=HTTP_201_CREATED, responses={200: {}, 422: {}})
def add_folder(request: Request, response: Response, body: AddFolder) -> InboxItemOut:
    settings: Settings = request.app.state.settings
    try:
        folder = check_folder(body.folder, settings.effective_tagging_roots)
    except InvalidFolder as exc:
        raise HTTPException(HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    item, created = _repo(request).upsert(NewInboxItem(folder=folder, source=InboxSource.MANUAL))
    if not created:
        response.status_code = HTTP_200_OK
    return _out(request, item)


@webhook_router.post("/lidarr-webhook", status_code=HTTP_202_ACCEPTED, responses={401: {}, 404: {}})
def lidarr_webhook(
    request: Request,
    payload: Annotated[dict[str, Any], Body()],
    secret: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """Lidarr's Webhook connection. Off unless DOWNBEET_WEBHOOK_SECRET is set."""
    settings: Settings = request.app.state.settings
    expected: SecretStr | None = settings.webhook_secret
    if expected is None:
        raise HTTPException(HTTP_404_NOT_FOUND)
    given = secret or _basic_password(request.headers.get("authorization"))
    if given is None or not hmac.compare_digest(given, expected.get_secret_value()):
        raise HTTPException(HTTP_401_UNAUTHORIZED, "wrong webhook secret")

    event = str(payload.get("eventType", "")).lower()
    if event == "test":
        return {"ok": True, "event": event}
    if event not in WEBHOOK_EVENTS:
        return {"ok": True, "event": event, "ignored": True}
    feed: InboxFeed = request.app.state.inbox_feed
    item = feed.webhook(payload)
    return {"ok": True, "event": event, "item_id": item.id if item else None}


def _basic_password(header: str | None) -> str | None:
    if not header or not header.lower().startswith("basic "):
        return None
    try:
        decoded = base64.b64decode(header[6:]).decode()
    except (ValueError, UnicodeDecodeError):
        return None
    return decoded.partition(":")[2] or None


@router.get("/next")
def next_item(
    request: Request,
    after: Annotated[int | None, Query(description="The item being left.")] = None,
) -> InboxItemOut | None:
    """The next open item in pass order (artist, then album), wrapping round. Null when none.

    Without `after`, the first open item, which is where a pass left off.
    """
    item = _repo(request).next_open(after)
    return _out(request, item) if item else None


@router.get("/{item_id}", responses={404: {}})
def get_item(request: Request, item_id: int) -> InboxItemOut:
    try:
        return _out(request, _repo(request).get(item_id))
    except InboxItemNotFound as exc:
        raise HTTPException(HTTP_404_NOT_FOUND, str(exc)) from exc


def _set(request: Request, item_id: int, state: InboxState) -> InboxItemOut:
    try:
        return _out(request, _repo(request).set_state(item_id, state))
    except InboxItemNotFound as exc:
        raise HTTPException(HTTP_404_NOT_FOUND, str(exc)) from exc


@router.post("/{item_id}/skip", responses={404: {}})
def skip_item(request: Request, item_id: int) -> InboxItemOut:
    """Leave an album out of the inbox. Scans won't bring it back."""
    return _set(request, item_id, InboxState.SKIPPED)


@router.post("/{item_id}/reopen", responses={404: {}})
def reopen_item(request: Request, item_id: int) -> InboxItemOut:
    return _set(request, item_id, InboxState.NEW)
