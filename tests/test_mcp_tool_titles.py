from __future__ import annotations

from types import SimpleNamespace

import pytest

from tin_lite.auth import AuthContext
from tin_lite.mcp_server import create_mcp_app
from tin_lite.mcp_tool_titles import TOOL_TITLES


class NoTokens:
    async def authenticate_oauth_token(self, token: str) -> AuthContext | None:
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize("public_plugin", [False, True])
async def test_every_tool_has_a_title_and_the_server_is_called_tin(public_plugin: bool) -> None:
    settings = SimpleNamespace(
        switchboard_public_url="https://tin.test",
        clerk_frontend_api_url="https://clerk.tin.test",
        billing_enabled=True,
    )
    server, _ = create_mcp_app(
        settings=settings,
        auth=NoTokens(),
        runtime=lambda: SimpleNamespace(),
        public_plugin=public_plugin,
    )

    tools = await server.list_tools()

    assert server.title == "Tin"
    assert tools
    assert all(tool.title and tool.title.strip() for tool in tools)
    if not public_plugin:
        # No stale entries: every title names a tool the server registers.
        assert set(TOOL_TITLES) == {tool.name for tool in tools}
