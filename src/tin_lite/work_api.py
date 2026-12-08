"""The /work page's HTTP routes: every project's open work, add an item, change one, its history.

Members go through `work.Work`, the same service the MCP tools use.
"""

from __future__ import annotations

from datetime import date
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from tin_lite.auth import AuthContext, require_user
from tin_lite.work import Work, WorkError

router = APIRouter()
USER = Depends(require_user)


class NewItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(max_length=400)
    detail: str | None = Field(default=None, max_length=8000)
    stream: str | None = Field(default=None, max_length=120)
    side: Literal["us", "client"] = "us"
    # A member's Tin user ID, or null for nobody.
    assignee: str | None = None
    state: Literal["open", "doing", "waiting", "done", "dropped"] = "open"
    due_on: date | None = None
    waiting_on: str | None = Field(default=None, max_length=400)
    result: str | None = Field(default=None, max_length=4000)
    result_url: str | None = Field(default=None, max_length=2000)
    note: str | None = Field(default=None, max_length=4000)


class ItemChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int | None = None
    title: str | None = Field(default=None, max_length=400)
    detail: str | None = Field(default=None, max_length=8000)
    stream: str | None = Field(default=None, max_length=120)
    side: Literal["us", "client"] | None = None
    assignee: str | None = None
    state: Literal["open", "doing", "waiting", "done", "dropped"] | None = None
    due_on: date | None = None
    waiting_on: str | None = Field(default=None, max_length=400)
    result: str | None = Field(default=None, max_length=4000)
    result_url: str | None = Field(default=None, max_length=2000)
    note: str | None = Field(default=None, max_length=4000)


def _work(request: Request) -> Work:
    runtime = request.app.state.runtime
    return Work(
        runtime.database,
        runtime.storage,
        getattr(request.app.state, "auth", None),
        team_project_id=getattr(request.app.state.settings, "work_team_project_id", None),
    )


async def _answer(call):
    try:
        return await call
    except WorkError as error:
        raise HTTPException(error.status, error.message) from None


@router.get("/api/work")
async def board(request: Request, user: AuthContext = USER):
    return await _answer(_work(request).board(user.clerk_user_id))


@router.get("/api/projects/{project_id}/work/members")
async def members(project_id: UUID, request: Request, user: AuthContext = USER):
    return await _answer(_work(request).project_members(project_id, user.clerk_user_id))


@router.post("/api/projects/{project_id}/work", status_code=201)
async def add_item(project_id: UUID, payload: NewItem, request: Request, user: AuthContext = USER):
    values = payload.model_dump()
    # The page names people by Tin user ID; nobody is null.
    values["assignee"] = values["assignee"] or "none"
    return await _answer(_work(request).add(project_id, user.clerk_user_id, via="web", **values))


@router.patch("/api/projects/{project_id}/work/{item_id}")
async def change_item(
    project_id: UUID,
    item_id: UUID,
    payload: ItemChange,
    request: Request,
    user: AuthContext = USER,
):
    given = payload.model_dump(exclude_unset=True)
    expected = given.pop("expected_version", None)
    note = given.pop("note", None)
    if "assignee" in given:
        given["assignee"] = given["assignee"] or "none"
    await _same_project(request, project_id, item_id)
    return await _answer(
        _work(request).update(
            item_id,
            user.clerk_user_id,
            via="web",
            expected_version=expected,
            note=note,
            **given,
        )
    )


@router.get("/api/projects/{project_id}/work/{item_id}/history")
async def item_history(project_id: UUID, item_id: UUID, request: Request, user: AuthContext = USER):
    await _same_project(request, project_id, item_id)
    return await _answer(_work(request).history(item_id, user.clerk_user_id))


async def _same_project(request: Request, project_id: UUID, item_id: UUID) -> None:
    """The path's project must be the item's; the service then checks the caller is a member."""

    owner = await request.app.state.runtime.database.pool.fetchval(
        "SELECT project_id FROM work_items WHERE id = $1", item_id
    )
    if owner != project_id:
        raise HTTPException(404, "work item not found")
