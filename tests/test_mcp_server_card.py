from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from tin_lite.auth import AuthContext
from tin_lite.mcp_server import create_mcp_app
from tin_lite.mcp_server_card import CARD_PATHS, install_server_card
from tin_lite.ops_mcp import OPS_TOOLS
from tin_lite.work_mcp import WORK_TOOLS


class NoTokens:
    async def authenticate_oauth_token(self, token: str) -> AuthContext | None:
        return None


@pytest.mark.asyncio
async def test_card_lists_the_signed_in_tools_while_mcp_still_asks_for_sign_in() -> None:
    settings = SimpleNamespace(
        switchboard_public_url="https://tin.test",
        clerk_frontend_api_url="https://clerk.tin.test",
        billing_enabled=True,
    )
    server, mcp_app = create_mcp_app(
        settings=settings, auth=NoTokens(), runtime=lambda: SimpleNamespace()
    )
    app = FastAPI()
    install_server_card(app, server, "https://tin.test/")
    app.mount("/", mcp_app)

    async with mcp_app.router.lifespan_context(mcp_app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://tin.test"
        ) as client:
            cards = [await client.get(path) for path in CARD_PATHS]
            preflight = await client.options(CARD_PATHS[0])
            initialize = await client.post(
                "/mcp",
                headers={"Accept": "application/json, text/event-stream"},
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )

    # The sign-in challenge is what makes coding agents open the browser; the card never
    # replaces it.
    assert initialize.status_code == 401
    assert "oauth-protected-resource/mcp" in initialize.headers["www-authenticate"]

    assert all(card.status_code == 200 for card in cards)
    assert cards[0].json() == cards[1].json()
    assert cards[0].headers["access-control-allow-origin"] == "*"
    assert preflight.status_code == 204
    card = cards[0].json()
    assert card["serverUrl"] == "https://tin.test/mcp"
    assert card["transport"] == {"type": "streamable-http", "endpoint": "/mcp"}
    assert card["authentication"] == {"required": True, "schemes": ["oauth2"]}
    assert card["authorization"]["metadata"] == (
        "https://tin.test/.well-known/oauth-protected-resource/mcp"
    )
    assert card["serverInfo"]["name"] == server.name
    assert card["instructions"] == server.instructions

    listed = {tool.name for tool in await server.list_tools()}
    # The card shows what anyone signed in can use: the Tin team's own tools stay off it.
    assert {tool["name"] for tool in card["tools"]} == listed - WORK_TOOLS - OPS_TOOLS
    assert "list_work" in listed
    by_name = {tool["name"]: tool for tool in card["tools"]}
    # Wire names, the same JSON a signed-in tools/list returns.
    assert by_name["list_projects"]["inputSchema"]["type"] == "object"
    assert "input_schema" not in by_name["list_projects"]
