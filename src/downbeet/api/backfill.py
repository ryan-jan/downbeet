"""Admin endpoints that start a backfill and report on it."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from starlette.status import HTTP_202_ACCEPTED, HTTP_409_CONFLICT, HTTP_503_SERVICE_UNAVAILABLE

from downbeet.backfill import BackfillReport
from downbeet.jobs import JobRunner

router = APIRouter(prefix="/api/backfill", tags=["backfill"])


def _runner(request: Request) -> JobRunner[BackfillReport]:
    runner: JobRunner[BackfillReport] | None = request.app.state.backfill
    if runner is None:
        raise HTTPException(
            HTTP_503_SERVICE_UNAVAILABLE,
            "Backfill needs Lidarr. Set DOWNBEET_LIDARR_URL and DOWNBEET_LIDARR_API_KEY.",
        )
    return runner


@router.post(
    "",
    status_code=HTTP_202_ACCEPTED,
    response_model=BackfillReport,
    responses={409: {"description": "A backfill is already running"}, 503: {}},
)
async def start_backfill(
    request: Request,
    dry_run: Annotated[bool, Query(description="Report what would be recorded only")] = False,
) -> BackfillReport | JSONResponse:
    runner = _runner(request)
    if runner.running:
        return JSONResponse(
            {
                "detail": "a backfill is already running",
                "report": runner.report.model_dump(mode="json"),
            },
            status_code=HTTP_409_CONFLICT,
        )
    return runner.start(dry_run=dry_run)


@router.get("", responses={503: {}})
async def backfill_status(request: Request) -> BackfillReport:
    """The running backfill's progress, or the last one's report."""
    return _runner(request).report
