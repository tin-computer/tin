"""HTTP reads and decisions for website change rows, and the project's protected pages;
MCP shares the same service calls."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from tin_lite import website_change
from tin_lite.auth import AuthContext, require_user
from tin_lite.failures import public_error_text
from tin_lite.hidden_files import project_reader

router = APIRouter(prefix="/api/projects/{project_id}/website-changes")
settings_router = APIRouter(prefix="/api/projects/{project_id}/protected-paths")
profiles_router = APIRouter(prefix="/api/projects/{project_id}/official-profiles")
USER = Depends(require_user)


class ChangeDecision(BaseModel):
    """The founder's decision on one change row, bound to the content they read."""

    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


async def _authorized(request, project_id, user):
    database = request.app.state.runtime.database
    if not await database.has_project_access(
        project_id=project_id, clerk_user_id=user.clerk_user_id
    ):
        raise HTTPException(status_code=404, detail="project not found")
    return database


@router.get("")
async def list_changes(
    project_id: UUID,
    request: Request,
    status: Literal["pending", "approved", "declined"] | None = None,
    user: AuthContext = USER,
):
    database = await _authorized(request, project_id, user)
    return await website_change.list_changes(database, project_id=project_id, status=status)


@router.get("/questions")
async def judgment_calls(project_id: UUID, request: Request, user: AuthContext = USER):
    """The judgment calls the latest previews left open, for the Decisions page. The coding
    agent answers them with the next run, asking the founder when unsure."""
    from tin_lite import website_change_audit

    database = await _authorized(request, project_id, user)
    return {"questions": await website_change_audit.judgment_calls(database, project_id)}


@router.get("/{change_id}")
async def get_change(project_id: UUID, change_id: str, request: Request, user: AuthContext = USER):
    database = await _authorized(request, project_id, user)
    change = await website_change.get_change(database, project_id=project_id, change_id=change_id)
    if change is None:
        raise HTTPException(status_code=404, detail="change not found")
    return change


async def _decide(project_id, change_id, action, payload, request, user):
    database = await _authorized(request, project_id, user)
    try:
        row = await website_change.decide(
            database,
            project_id=project_id,
            change_id=change_id,
            action=action,
            actor=user.clerk_user_id,
            request_id=payload.request_id,
            content_sha256=payload.content_sha256,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="change not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=public_error_text(exc)) from exc
    if action == "approve" and row["source"] == "feedback":
        from tin_lite import website_change_feedback

        # Nothing else applies a copy fix, so its approval starts website.change.
        run, reason = await website_change_feedback.start_after_approval(
            runtime=request.app.state.runtime,
            settings=request.app.state.settings,
            project_id=project_id,
            change=row,
            actor=user.clerk_user_id,
        )
        row["next"] = {"run_id": str(run.id) if run else None, "reason": reason}
    if action == "approve" and row["source"] == "analytics":
        from tin_lite import website_change_analytics

        # Approving the pieces starts the run that writes them in the repository.
        run, reason = await website_change_analytics.start_after_approval(
            runtime=request.app.state.runtime,
            settings=request.app.state.settings,
            project_id=project_id,
            change=row,
            actor=user.clerk_user_id,
        )
        row["next"] = {"run_id": str(run.id) if run else None, "reason": reason}
    return row


@router.post("/{change_id}/approve")
async def approve_change(
    project_id: UUID,
    change_id: str,
    payload: ChangeDecision,
    request: Request,
    user: AuthContext = USER,
):
    """Approve one change row. website.change then publishes it, unless it is protected."""
    return await _decide(project_id, change_id, "approve", payload, request, user)


@router.post("/{change_id}/decline")
async def decline_change(
    project_id: UUID,
    change_id: str,
    payload: ChangeDecision,
    request: Request,
    user: AuthContext = USER,
):
    """Decline one change row. Tin never makes it, and later runs do not propose it again."""
    return await _decide(project_id, change_id, "decline", payload, request, user)


class TechnicalPreflight(BaseModel):
    """What to preview: the latest audit's fixes, the planned URL changes, or the copy fix."""

    model_config = ConfigDict(extra="forbid")
    source: Literal["audit", "planned", "feedback"] = "audit"
    expected_repository: str = Field(min_length=3, max_length=140)
    repository_serves_site: bool
    finding_ids: list[str] = Field(default_factory=list, max_length=30)
    decisions: list[str] = Field(default_factory=list, max_length=30)
    protected_paths: list[str] = Field(default_factory=list, max_length=20)


@router.post("/preflight")
async def preflight_changes(
    project_id: UUID, payload: TechnicalPreflight, request: Request, user: AuthContext = USER
):
    """Record a source's change rows and preview the next run.

    Starts nothing: no run, compute, branch or pull request.
    """
    from tin_lite import website_change_audit
    from tin_lite.integrations import IntegrationError
    from tin_lite.technical_fix_sources import TechnicalFixError

    database = await _authorized(request, project_id, user)
    runtime = request.app.state.runtime
    inputs = payload.model_dump()
    try:
        return await website_change_audit.preview(
            database=database,
            storage=await project_reader(
                runtime, request.app.state.settings, project_id, user.clerk_user_id
            ),
            integrations=getattr(runtime, "integrations", None),
            project_id=project_id,
            source=inputs.pop("source"),
            inputs=inputs,
        )
    except TechnicalFixError as exc:
        raise HTTPException(status_code=exc.status_code, detail=public_error_text(exc)) from exc
    except (ValueError, IntegrationError) as exc:
        raise HTTPException(status_code=409, detail=public_error_text(exc)) from exc


class ProtectedPaths(BaseModel):
    """The project's protected pages, saved over the revision the caller read."""

    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    expected_revision: int = Field(ge=0)
    paths: list[str] = Field(max_length=website_change.MAX_PROTECTED_PATHS * 2)


@settings_router.get("")
async def read_protected_paths(project_id: UUID, request: Request, user: AuthContext = USER):
    """The pages whose changes always wait for the founder's merge, and who changed them."""
    try:
        return await website_change.read_protected_paths(
            request.app.state.runtime.database, project_id=project_id, actor=user.clerk_user_id
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="project not found") from exc


@settings_router.put("")
async def save_protected_paths(
    project_id: UUID, payload: ProtectedPaths, request: Request, user: AuthContext = USER
):
    """Replace the project's protected pages. /sign-in, /sign-up and /auth-complete stay."""
    try:
        return await website_change.save_protected_paths(
            request.app.state.runtime.database,
            project_id=project_id,
            actor=user.clerk_user_id,
            paths=payload.paths,
            expected_revision=payload.expected_revision,
            request_id=payload.request_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="project not found") from exc
    except website_change.WebsiteChangeConflict as exc:
        raise HTTPException(status_code=409, detail=public_error_text(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=public_error_text(exc)) from exc


class OfficialProfiles(BaseModel):
    """The business's confirmed profiles and parent company, saved over the read revision."""

    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    expected_revision: int = Field(ge=0)
    profiles: list[str] = Field(max_length=20)
    parent_organization: dict[str, str] | None = None


@profiles_router.get("")
async def read_official_profiles(project_id: UUID, request: Request, user: AuthContext = USER):
    """The profiles and parent company website.change may write, and who confirmed them."""
    from tin_lite import official_profiles

    try:
        return await official_profiles.read_official_profiles(
            request.app.state.runtime.database, project_id=project_id, actor=user.clerk_user_id
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="project not found") from exc


@profiles_router.put("")
async def save_official_profiles(
    project_id: UUID, payload: OfficialProfiles, request: Request, user: AuthContext = USER
):
    """Replace the confirmed profiles and parent company."""
    from tin_lite import official_profiles

    try:
        return await official_profiles.save_official_profiles(
            request.app.state.runtime.database,
            project_id=project_id,
            actor=user.clerk_user_id,
            profiles=payload.profiles,
            parent_organization=payload.parent_organization,
            expected_revision=payload.expected_revision,
            request_id=payload.request_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="project not found") from exc
    except website_change.WebsiteChangeConflict as exc:
        raise HTTPException(status_code=409, detail=public_error_text(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=public_error_text(exc)) from exc
