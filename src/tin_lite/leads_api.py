"""The Leads and Campaigns views' HTTP routes.

Project members read and change leads and campaigns through `leads.Leads`, the same service
MCP uses. A lead is a person in People; `people_api` still serves the person's own panel.
"""

import json
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from tin_lite.auth import AuthContext, require_user
from tin_lite.leads import CHANGE_LIMIT, MAX_PAGE, PAGE, Leads, plain
from tin_lite.people_service import PeopleError

router = APIRouter(prefix="/api/projects/{project_id}")
USER = Depends(require_user)


class LeadsChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    people: list[UUID] = Field(min_length=1, max_length=CHANGE_LIMIT)
    status: Literal["open", "handed_over", "closed"] | None = None
    close_reason: str | None = Field(default=None, max_length=40)
    note: str = Field(default="", max_length=500)
    # A campaign's id, or "none" to take the leads out of theirs.
    campaign: str | None = Field(default=None, max_length=40)


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = Field(max_length=40)
    delay_days: int | None = Field(default=None, ge=0, le=365)
    body: str = Field(default="", max_length=4000)


class NewCampaign(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=200)
    sender: str = Field(max_length=200)
    steps: list[Step] | None = Field(default=None, max_length=20)
    # Which leads the daily run puts in it: sources, fit_min and daily (campaigns.checked_rule).
    rule: dict[str, Any] | None = None


class CampaignChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=200)
    status: Literal["active", "paused"] | None = None
    personalize: bool | None = None
    description: str | None = Field(default=None, max_length=4000)
    # {} takes the rule away.
    rule: dict[str, Any] | None = None


class Sequence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: list[Step] = Field(max_length=20)
    # Preview only: the lead to fill the words for.
    person: UUID | None = None


class Enrolled(BaseModel):
    model_config = ConfigDict(extra="forbid")

    people: list[UUID] = Field(min_length=1, max_length=CHANGE_LIMIT)
    reason: str = Field(default="", max_length=500)


def _leads(request: Request) -> Leads:
    runtime = request.app.state.runtime
    return Leads(runtime.database, runtime.storage, getattr(request.app.state, "auth", None))


async def _answer(call):
    try:
        found = await call
    except PeopleError as error:
        raise HTTPException(error.status, error.message) from None
    return Response(
        json.dumps(found, default=plain, ensure_ascii=False, separators=(",", ":")),
        media_type="application/json",
    )


def _steps(steps: list[Step]) -> list[dict]:
    return [step.model_dump() for step in steps]


@router.get("/leads")
async def list_leads(
    project_id: UUID,
    request: Request,
    user: AuthContext = USER,
    status: str = "open",
    query: str = "",
    campaign: str | None = None,
    fit_min: int | None = None,
    source: str | None = None,
    tag: str | None = None,
    engaged: bool = False,
    visited: bool = False,
    degree: int | None = None,
    intent_min: int | None = None,
    stage: str | None = None,
    company: str = "",
    visited_since: str | None = None,
    sort: str | None = None,
    descending: bool | None = None,
    group: str | None = None,
    limit: int = PAGE,
    offset: int = 0,
):
    filters = {
        "status": status,
        "query": query,
        "campaign": campaign,
        "fit_min": fit_min,
        "source": source,
        "tag": tag,
        "engaged": engaged,
        "visited": visited,
        "degree": degree,
        "intent_min": intent_min,
        "stage": stage,
        "company": company,
        "visited_since": visited_since,
    }
    return await _answer(
        _leads(request).list(
            project_id,
            user.clerk_user_id,
            filters=filters,
            sort=sort,
            descending=descending,
            group=group,
            limit=min(max(limit, 1), MAX_PAGE),
            offset=max(offset, 0),
        )
    )


@router.patch("/leads")
async def change_leads(
    project_id: UUID, change: LeadsChange, request: Request, user: AuthContext = USER
):
    return await _answer(
        _leads(request).change(
            project_id,
            user.clerk_user_id,
            change.people,
            status=change.status,
            close_reason=change.close_reason,
            note=change.note,
            campaign=change.campaign,
        )
    )


@router.get("/leads/{person_id}")
async def lead_card(project_id: UUID, person_id: UUID, request: Request, user: AuthContext = USER):
    return await _answer(_leads(request).card(project_id, person_id, user.clerk_user_id))


@router.get("/campaigns")
async def list_campaigns(
    project_id: UUID,
    request: Request,
    user: AuthContext = USER,
    sender: str | None = None,
    query: str = "",
):
    return await _answer(
        _leads(request).campaigns(project_id, user.clerk_user_id, sender=sender, query=query)
    )


@router.post("/campaigns")
async def create_campaign(
    project_id: UUID, new: NewCampaign, request: Request, user: AuthContext = USER
):
    return await _answer(
        _leads(request).create_campaign(
            project_id,
            user.clerk_user_id,
            name=new.name,
            sender=new.sender,
            steps=_steps(new.steps) if new.steps else None,
            rule=new.rule,
        )
    )


@router.get("/campaigns/{campaign_id}")
async def get_campaign(
    project_id: UUID, campaign_id: UUID, request: Request, user: AuthContext = USER
):
    return await _answer(_leads(request).campaign(project_id, campaign_id, user.clerk_user_id))


@router.patch("/campaigns/{campaign_id}")
async def change_campaign(
    project_id: UUID,
    campaign_id: UUID,
    change: CampaignChange,
    request: Request,
    user: AuthContext = USER,
):
    return await _answer(
        _leads(request).update_campaign(
            project_id,
            campaign_id,
            user.clerk_user_id,
            name=change.name,
            status=change.status,
            personalize=change.personalize,
            description=change.description,
            rule=change.rule,
        )
    )


@router.delete("/campaigns/{campaign_id}")
async def delete_campaign(
    project_id: UUID, campaign_id: UUID, request: Request, user: AuthContext = USER
):
    """Archive it: its people leave it, and what it already sent stays on their timelines."""

    return await _answer(
        _leads(request).update_campaign(
            project_id, campaign_id, user.clerk_user_id, status="archived"
        )
    )


@router.put("/campaigns/{campaign_id}/sequence")
async def save_sequence(
    project_id: UUID,
    campaign_id: UUID,
    sequence: Sequence,
    request: Request,
    user: AuthContext = USER,
):
    return await _answer(
        _leads(request).save_sequence(
            project_id, campaign_id, user.clerk_user_id, _steps(sequence.steps)
        )
    )


@router.post("/campaigns/{campaign_id}/sequence/preview")
async def preview_sequence(
    project_id: UUID,
    campaign_id: UUID,
    sequence: Sequence,
    request: Request,
    user: AuthContext = USER,
):
    return await _answer(
        _leads(request).preview(
            project_id, campaign_id, user.clerk_user_id, _steps(sequence.steps), sequence.person
        )
    )


@router.post("/campaigns/{campaign_id}/people")
async def enroll_people(
    project_id: UUID,
    campaign_id: UUID,
    enrolled: Enrolled,
    request: Request,
    user: AuthContext = USER,
):
    return await _answer(
        _leads(request).change(
            project_id,
            user.clerk_user_id,
            enrolled.people,
            campaign=str(campaign_id),
            reason=enrolled.reason,
        )
    )
