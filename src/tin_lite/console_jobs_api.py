"""The console worker's endpoints (console_jobs.py): claim the next job of a source, report
what the console answered, or give a job back. All need the worker's bearer secret and are off
(404) until one is configured."""

from __future__ import annotations

import secrets
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from tin_lite.console_jobs import ConsoleError, ConsoleJobs

router = APIRouter()
Source = Literal["bing", "chatgpt"]


class ClaimRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    signed_in: bool
    account: str | None = Field(default=None, max_length=320)


class FinishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: Literal["done", "no_access", "quota_exceeded", "failed"]
    detail: str | None = Field(default=None, max_length=2000)
    result: dict[str, Any] | None = None


def _service(request: Request, authorization: str | None) -> ConsoleJobs:
    token = getattr(request.app.state.settings, "console_worker_token", None)
    if token is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    expected = f"Bearer {token.get_secret_value()}"
    if not authorization or not secrets.compare_digest(authorization.encode(), expected.encode()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    return ConsoleJobs(request.app.state.runtime.database.pool)


@router.post("/api/console/worker/{source}/claim", include_in_schema=False)
async def claim(
    source: Source,
    payload: ClaimRequest,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    job = await _service(request, authorization).claim(
        source, signed_in=payload.signed_in, account=payload.account
    )
    return {"job": job}


@router.post("/api/console/worker/{source}/jobs/{job_id}", include_in_schema=False)
async def finish(
    source: Source,
    job_id: UUID,
    payload: FinishRequest,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    try:
        recorded = await _service(request, authorization).finish(
            source, job_id, outcome=payload.outcome, detail=payload.detail, result=payload.result
        )
    except ConsoleError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from None
    if not recorded:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="not claimed")
    return {"recorded": True}


@router.post("/api/console/worker/{source}/jobs/{job_id}/release", include_in_schema=False)
async def release(
    source: Source,
    job_id: UUID,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    if not await _service(request, authorization).release(source, job_id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="not claimed")
    return {"released": True}
