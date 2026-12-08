"""The /work pages' HTTP routes: the hub (overview, a client, a tracker), its writes, and one
item's history.

Members go through `work.Work` and `work_hub.Hub`, the same services the MCP tools use.
"""

from __future__ import annotations

from datetime import date
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from tin_lite.auth import AuthContext, require_user
from tin_lite.work import Work, WorkError
from tin_lite.work_hub import Hub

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


def _hub(request: Request) -> Hub:
    runtime = request.app.state.runtime
    return Hub(
        runtime.database,
        runtime.storage,
        getattr(request.app.state, "auth", None),
        team_project_id=getattr(request.app.state.settings, "work_team_project_id", None),
    )


class HubWrite(BaseModel):
    """One change from the hub pages: a circle, a task, a stream's owner, or a new stream."""

    model_config = ConfigDict(extra="forbid")

    op: Literal["status", "task", "owner", "stream"]
    client: str = Field(max_length=60)
    stream: str | None = Field(default=None, max_length=60)
    key: str | None = Field(default=None, max_length=120)
    status: Literal["none", "yellow", "red", "green", "closed"] | None = None
    text: str | None = Field(default=None, max_length=400)
    tip: str | None = Field(default=None, max_length=8000)
    # A Tin user ID; "" for nobody.
    owner: str | None = Field(default=None, max_length=120)
    # The browser's own date, for a new task.
    day: str | None = Field(default=None, max_length=10)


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


# ---- the hub -----------------------------------------------------------------------------------


@router.get("/api/work/hub")
async def hub(
    request: Request,
    client: str | None = None,
    stream: str | None = None,
    export: str | None = None,
    user: AuthContext = USER,
):
    """The team overview; with client, that client's overview; with client and stream, the
    tracker; with export too, that list's full CSV."""

    service = _hub(request)
    viewer = user.clerk_user_id
    if client and stream and export:
        body = await _answer(service.export(viewer, client, stream, export))
        return Response(
            body,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{client}-{export}.csv"',
                "Cache-Control": "private, no-store",
            },
        )
    if client and stream:
        return await _answer(service.tracker(viewer, client, stream))
    return await _answer(service.overview(viewer, client or None))


@router.post("/api/work/hub")
async def hub_write(payload: HubWrite, request: Request, user: AuthContext = USER):
    service = _hub(request)
    viewer = user.clerk_user_id
    if payload.op == "status":
        if not payload.stream or not payload.key or payload.status is None:
            raise HTTPException(422, "status needs stream, key and status.")
        return await _answer(
            service.set_status(viewer, payload.client, payload.stream, payload.key, payload.status)
        )
    if payload.op == "task":
        return await _answer(
            service.save_task(
                viewer,
                payload.client,
                key=payload.key,
                text=payload.text,
                tip=payload.tip,
                owner=payload.owner,
                day=payload.day,
            )
        )
    if not payload.stream:
        raise HTTPException(422, f"{payload.op} needs stream.")
    if payload.op == "owner":
        return await _answer(
            service.set_owner(viewer, payload.client, payload.stream, payload.owner)
        )
    return await _answer(service.add_stream(viewer, payload.client, payload.stream))


@router.get("/api/work/logos/{client}")
async def logo(client: str, request: Request, user: AuthContext = USER):
    body, kind = await _answer(_hub(request).logo(user.clerk_user_id, client))
    return Response(
        body,
        media_type=kind,
        headers={
            # A logo is an image; an SVG never runs script or loads anything.
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=3600",
        },
    )
