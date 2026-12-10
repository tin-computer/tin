from __future__ import annotations

from types import SimpleNamespace

import pytest

from tin_lite.auth import AuthContext
from tin_lite.mcp_public import SHARED_TOOLS
from tin_lite.mcp_server import create_mcp_app
from tin_lite.mcp_tool_annotations import TOOL_ANNOTATIONS


class NoTokens:
    async def authenticate_oauth_token(self, token: str) -> AuthContext | None:
        return None


async def _tools(public_plugin: bool):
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
    return await server.list_tools()


@pytest.mark.asyncio
async def test_every_tool_declares_all_four_hints() -> None:
    tools = await _tools(public_plugin=False)

    assert {tool.name for tool in tools} == set(TOOL_ANNOTATIONS)
    for tool in tools:
        hints = tool.annotations
        assert hints is not None, tool.name
        assert hints.read_only_hint is not None, tool.name
        assert hints.destructive_hint is not None, tool.name
        assert hints.idempotent_hint is not None, tool.name
        assert hints.open_world_hint is not None, tool.name
        if hints.read_only_hint:
            assert hints.destructive_hint is False, tool.name


@pytest.mark.asyncio
async def test_hints_follow_what_the_tool_does() -> None:
    hints = {tool.name: tool.annotations for tool in await _tools(public_plugin=False)}

    for name in ("list_work", "read_log", "list_people", "read_project_file", "list_projects"):
        assert hints[name].read_only_hint is True, name
    for name in (
        "delete_project",
        "forget_person",
        "delete_person_note",
        "remove_from_linkedin_queue",
        "commit_project_changes",
        "disconnect_integration",
        "update_person",
    ):
        assert hints[name].read_only_hint is False, name
        assert hints[name].destructive_hint is True, name
    for name in ("publish_x_post", "publish_linkedin_post", "send_connection_requests"):
        assert hints[name].read_only_hint is False, name
        assert hints[name].open_world_hint is True, name


@pytest.mark.asyncio
async def test_main_server_and_public_plugin_agree() -> None:
    main = {tool.name: tool.annotations for tool in await _tools(public_plugin=False)}
    public = {tool.name: tool.annotations for tool in await _tools(public_plugin=True)}

    for name, (read, destructive, world) in SHARED_TOOLS.items():
        assert (
            main[name].read_only_hint,
            main[name].destructive_hint,
            main[name].open_world_hint,
        ) == (read, destructive, world), name
        assert public[name].read_only_hint is read, name
