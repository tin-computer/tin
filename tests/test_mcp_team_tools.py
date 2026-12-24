from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from tin_lite.auth import AuthContext
from tin_lite.mcp_server import MCP_SCOPE, create_mcp_app
from tin_lite.ops_mcp import OPS_TOOLS
from tin_lite.work_mcp import WORK_TOOLS

TEAM_PROJECT = uuid4()
TEAM_TOOLS = WORK_TOOLS | OPS_TOOLS
USERS = {"team-token": "user_team", "outside-token": "user_outside", "broken-token": "user_db"}


class Tokens:
    async def authenticate_oauth_token(self, token: str) -> AuthContext | None:
        if token not in USERS:
            return None
        return AuthContext(
            clerk_user_id=USERS[token],
            token_type="oauth_token",  # noqa: S106
            scopes=frozenset({MCP_SCOPE}),
            client_id="client_claude",
            expires_at=1_800_000_000,
            resource="https://tin.test/mcp",
        )


async def has_project_access(*, project_id, clerk_user_id, conn=None) -> bool:
    if clerk_user_id == "user_db":
        raise RuntimeError("database unavailable")
    return project_id == TEAM_PROJECT and clerk_user_id == "user_team"


async def listed(token: str, *, team_project=TEAM_PROJECT) -> set[str]:
    settings = SimpleNamespace(
        switchboard_public_url="https://tin.test",
        clerk_frontend_api_url="https://clerk.tin.test",
        billing_enabled=True,
        work_team_project_id=team_project,
    )
    db = SimpleNamespace(
        has_project_access=AsyncMock(side_effect=has_project_access),
        record_tin_user=AsyncMock(return_value=False),
    )
    _, app = create_mcp_app(
        settings=settings, auth=Tokens(), runtime=lambda: SimpleNamespace(database=db)
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://tin.test"
        ) as client:
            response = await client.post(
                "/mcp",
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {token}",
                },
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            )
    assert response.status_code == 200, response.text
    return {tool["name"] for tool in response.json()["result"]["tools"]}


@pytest.mark.asyncio
async def test_only_the_tin_team_sees_the_work_tools() -> None:
    team = await listed("team-token")
    outside = await listed("outside-token")

    assert TEAM_TOOLS <= team
    assert not TEAM_TOOLS & outside
    assert team - outside == TEAM_TOOLS
    assert "list_projects" in outside


@pytest.mark.asyncio
async def test_work_tools_stay_hidden_when_membership_cannot_be_read_or_work_is_off() -> None:
    assert not TEAM_TOOLS & await listed("broken-token")
    assert not TEAM_TOOLS & await listed("team-token", team_project=None)
