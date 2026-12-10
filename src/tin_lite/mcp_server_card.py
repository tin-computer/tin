"""A public card describing Tin's MCP server, for directories that cannot sign in.

`/mcp` answers 401 to every unauthenticated request, `initialize` and `tools/list` included:
that 401 is what makes Claude Code, Codex and Cursor open the browser sign-in. Directories
that scan a server's tools (Smithery, Glama, agent-readiness checks) stop there. They read
this card instead: the server's name, where to connect, that it signs in with OAuth, and the
tool list any signed-in user sees (tools only the Tin team can use are left out). It holds no
project data and changes nothing on /mcp.

The shape follows the MCP Server Card draft (SEP-1649) and the fields Smithery reads.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from mcp.server.mcpserver import MCPServer
from mcp.types import LATEST_PROTOCOL_VERSION

CARD_PATHS = ("/.well-known/mcp/server-card.json", "/.well-known/mcp.json")
WEBSITE_URL = "https://tin.computer"
DOCUMENTATION_URL = "https://github.com/tin-computer/tin#readme"
REPOSITORY_URL = "https://github.com/tin-computer/tin"
DESCRIPTION = "Open-source marketing system, designed for coding agents."
CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, OPTIONS"}


def _version() -> str:
    try:
        return package_version("tin-lite")
    except PackageNotFoundError:  # pragma: no cover - a source checkout without install
        return "0.1.0"


async def server_card(server: MCPServer, public_url: str) -> dict[str, Any]:
    origin = public_url.rstrip("/")
    restricted = getattr(server, "restricted_tool_names", frozenset)()
    tools = [
        tool.model_dump(mode="json", by_alias=True, exclude_none=True)
        for tool in await server.list_tools()
        if tool.name not in restricted
    ]
    return {
        "version": "1.0",
        "protocolVersion": LATEST_PROTOCOL_VERSION,
        "serverInfo": {"name": server.name, "title": server.title, "version": _version()},
        "description": DESCRIPTION,
        "iconUrl": f"{origin}/assets/tin-favicon.svg",
        "websiteUrl": WEBSITE_URL,
        "documentationUrl": DOCUMENTATION_URL,
        "repository": {"url": REPOSITORY_URL, "source": "github"},
        "serverUrl": f"{origin}/mcp",
        "transport": {"type": "streamable-http", "endpoint": "/mcp"},
        "capabilities": {"tools": {"listChanged": False}},
        "authentication": {"required": True, "schemes": ["oauth2"]},
        "authorization": {
            "type": "oauth2",
            "metadata": f"{origin}/.well-known/oauth-protected-resource/mcp",
        },
        "instructions": server.instructions,
        "tools": tools,
        "resources": [],
        "prompts": [],
    }


def install_server_card(app: FastAPI, server: MCPServer, public_url: str) -> None:
    """Serve the card on its well-known paths. Tools are fixed when the process starts, so
    the card is built on the first request and kept."""
    cache: dict[str, dict[str, Any]] = {}

    async def card(request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=CORS)
        if "card" not in cache:
            cache["card"] = await server_card(server, public_url)
        return JSONResponse(
            cache["card"], headers={**CORS, "Cache-Control": "public, max-age=3600"}
        )

    for path in CARD_PATHS:
        app.add_api_route(path, card, methods=["GET", "OPTIONS"], include_in_schema=False)
