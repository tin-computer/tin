"""The Search Console worker's two endpoints (search_indexing.py): claim the next page, and
report what Search Console said about it. Both need the worker's bearer secret and are off
(404) until one is configured."""

from __future__ import annotations

import secrets
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from tin_lite.search_indexing import SearchIndexing

router = APIRouter()


class ClaimRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    signed_in: bool
    account: str | None = Field(default=None, max_length=320)


class FinishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: Literal[
        "requested", "already_indexed", "quota_exceeded", "not_indexable", "no_access", "failed"
    ]
    verdict: str | None = Field(default=None, max_length=2000)
    detail: str | None = Field(default=None, max_length=2000)


def _service(request: Request, authorization: str | None) -> SearchIndexing:
    token = getattr(request.app.state.settings, "search_indexing_worker_token", None)
    if token is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    expected = f"Bearer {token.get_secret_value()}"
    if not authorization or not secrets.compare_digest(authorization.encode(), expected.encode()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    return SearchIndexing(request.app.state.runtime.database.pool)


@router.post("/api/search-indexing/worker/claim", include_in_schema=False)
async def claim(
    payload: ClaimRequest, request: Request, authorization: str | None = Header(default=None)
) -> dict[str, Any]:
    job = await _service(request, authorization).claim(
        signed_in=payload.signed_in, account=payload.account
    )
    return {"job": job}


@router.post("/api/search-indexing/worker/requests/{request_id}", include_in_schema=False)
async def finish(
    request_id: UUID,
    payload: FinishRequest,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    recorded = await _service(request, authorization).finish(
        request_id, outcome=payload.outcome, verdict=payload.verdict, detail=payload.detail
    )
    if not recorded:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="not claimed")
    return {"recorded": True}


@router.post("/api/search-indexing/worker/requests/{request_id}/release", include_in_schema=False)
async def release(
    request_id: UUID, request: Request, authorization: str | None = Header(default=None)
) -> dict[str, Any]:
    if not await _service(request, authorization).release(request_id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="not claimed")
    return {"released": True}
