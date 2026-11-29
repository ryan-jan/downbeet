"""Admin endpoints for proposals: start a scan, review the list, accept or reject.

Accepting records a mapping with origin `proposal` and asks Lidarr to refresh the artist. Lidarr's
rescan after that refresh is what matches the files. Nothing here imports anything.
"""

from enum import StrEnum
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.status import (
    HTTP_202_ACCEPTED,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
    HTTP_503_SERVICE_UNAVAILABLE,
)

from downbeet.inbox import InboxFeed
from downbeet.jobs import JobRunner
from downbeet.lidarr import RefreshTrigger
from downbeet.proposals import ProposeReport
from downbeet.settings import Settings
from downbeet.store import (
    InvalidMapping,
    MappingConflict,
    MappingRepository,
    NewMapping,
    Origin,
    Proposal,
    ProposalDecided,
    ProposalNotFound,
    ProposalRepository,
    ProposalStatus,
)

router = APIRouter(prefix="/api/proposals", tags=["proposals"])


class ProposalOut(Proposal):
    lidarr_album_url: str | None = None


def _out(request: Request, proposal: Proposal) -> ProposalOut:
    settings: Settings = request.app.state.settings
    return ProposalOut(
        **proposal.model_dump(), lidarr_album_url=settings.lidarr_album_url(proposal.album_id)
    )


class StatusFilter(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    ALL = "all"


class Selection(BaseModel):
    ids: list[int] = []
    all: bool = False


class Decision(BaseModel):
    id: int
    ok: bool
    detail: str | None = None
    proposal: Proposal | None = None


def _runner(request: Request) -> JobRunner[ProposeReport]:
    runner: JobRunner[ProposeReport] | None = request.app.state.propose
    if runner is None:
        raise HTTPException(
            HTTP_503_SERVICE_UNAVAILABLE,
            "Proposals need Lidarr. Set DOWNBEET_LIDARR_URL and DOWNBEET_LIDARR_API_KEY.",
        )
    return runner


def _proposals(request: Request) -> ProposalRepository:
    repo: ProposalRepository = request.app.state.proposals
    return repo


@router.post("/scan", status_code=HTTP_202_ACCEPTED, response_model=ProposeReport)
async def start_scan(request: Request) -> ProposeReport | JSONResponse:
    runner = _runner(request)
    if runner.running:
        return JSONResponse(
            {
                "detail": "a scan is already running",
                "report": runner.report.model_dump(mode="json"),
            },
            status_code=HTTP_409_CONFLICT,
        )
    return runner.start()


@router.get("/scan")
async def scan_status(request: Request) -> ProposeReport:
    """The running scan's progress, or the last one's report."""
    return _runner(request).report


@router.get("")
def list_proposals(
    request: Request, status: Annotated[StatusFilter, Query()] = StatusFilter.PENDING
) -> list[ProposalOut]:
    wanted = None if status is StatusFilter.ALL else ProposalStatus(status.value)
    return [_out(request, p) for p in _proposals(request).find(wanted)]


def _decide(request: Request, proposal_id: int, accept: bool) -> Proposal:
    """Accept or reject one proposal, raising an HTTPException that explains a refusal."""
    proposals = _proposals(request)
    try:
        proposal = proposals.get(proposal_id)
        if proposal.status is not ProposalStatus.PENDING:
            raise ProposalDecided(proposal)
        if accept:
            mappings: MappingRepository = request.app.state.mappings
            mappings.add(
                NewMapping(
                    source_id=proposal.source_id,
                    source=proposal.source,
                    release_id=proposal.release_id,
                    album_id=proposal.album_id,
                    artist_id=proposal.artist_id,
                    origin=Origin.PROPOSAL,
                )
            )
        decided = proposals.decide(
            proposal_id, ProposalStatus.ACCEPTED if accept else ProposalStatus.REJECTED
        )
    except ProposalNotFound as exc:
        raise HTTPException(HTTP_404_NOT_FOUND, str(exc)) from exc
    except (ProposalDecided, MappingConflict) as exc:
        raise HTTPException(HTTP_409_CONFLICT, str(exc)) from exc
    except InvalidMapping as exc:
        raise HTTPException(HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    if accept:
        trigger: RefreshTrigger | None = request.app.state.refresh
        if trigger is not None:
            trigger.request([decided.artist_id])
    else:
        # Someone decided Lidarr's guess was wrong, so the album needs tagging by hand.
        feed: InboxFeed = request.app.state.inbox_feed
        feed.proposal_rejected(decided)
    return decided


def _bulk(request: Request, selection: Selection, accept: bool) -> list[Decision]:
    ids = (
        [p.id for p in _proposals(request).find(ProposalStatus.PENDING)]
        if selection.all
        else selection.ids
    )
    decisions = []
    for proposal_id in ids:
        try:
            decisions.append(
                Decision(id=proposal_id, ok=True, proposal=_decide(request, proposal_id, accept))
            )
        except HTTPException as exc:
            decisions.append(Decision(id=proposal_id, ok=False, detail=str(exc.detail)))
    return decisions


# The bulk routes come before /{proposal_id} so "accept" is never read as an ID.
@router.post("/accept")
def accept_many(request: Request, selection: Selection) -> list[Decision]:
    """Accept the listed pending proposals, or all of them with `{"all": true}`."""
    return _bulk(request, selection, accept=True)


@router.post("/reject")
def reject_many(request: Request, selection: Selection) -> list[Decision]:
    """Reject the listed pending proposals, or all of them with `{"all": true}`."""
    return _bulk(request, selection, accept=False)


@router.get("/{proposal_id}")
def get_proposal(request: Request, proposal_id: int) -> Proposal:
    try:
        return _proposals(request).get(proposal_id)
    except ProposalNotFound as exc:
        raise HTTPException(HTTP_404_NOT_FOUND, str(exc)) from exc


@router.post("/{proposal_id}/accept")
def accept_one(request: Request, proposal_id: int) -> Proposal:
    return _decide(request, proposal_id, accept=True)


@router.post("/{proposal_id}/reject")
def reject_one(request: Request, proposal_id: int) -> Proposal:
    return _decide(request, proposal_id, accept=False)
