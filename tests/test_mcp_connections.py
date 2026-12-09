"""Only a person's first MCP session with an agent is marked a new connection."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from disposable_db import migrated_database

from tin_lite import analytics
from tin_lite.mcp_connections import MCPConnections, client_key
from tin_lite.mcp_server import analytics_middleware


def test_client_key_ignores_case_padding_and_missing_names() -> None:
    assert client_key(" Claude-Code ") == "claude-code"
    assert client_key(None) == client_key("") == client_key(7) == "unknown"
    assert len(client_key("x" * 500)) == 100


@pytest.mark.asyncio
async def test_first_connection_per_person_and_agent_survives_a_restart() -> None:
    async with migrated_database(max_size=2) as database:
        connections = MCPConnections(lambda: database.pool)
        assert await connections.first("user_1", "claude-code") is True
        assert await connections.first("user_1", "Claude-Code") is False
        assert await connections.first("user_1", "codex") is True
        assert await connections.first("user_2", "claude-code") is True
        # A new process knows nothing in memory; Postgres still remembers.
        restarted = MCPConnections(lambda: database.pool)
        assert await restarted.first("user_1", "claude-code") is False
        assert await database.pool.fetchval("SELECT count(*) FROM mcp_connections") == 3


@pytest.mark.asyncio
async def test_an_unreachable_database_sends_no_alert_and_does_not_block() -> None:
    class Broken:
        async def fetchrow(self, *args):
            raise OSError("connection refused")

    connections = MCPConnections(lambda: Broken())
    assert await connections.first("user_1", "codex") is None


@pytest.mark.asyncio
async def test_session_started_carries_first_connection(monkeypatch) -> None:
    client = analytics.configure("phc_test", "https://ph.example", source="test")
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(client, "capture", lambda event, **kw: calls.append((event, kw)))
    monkeypatch.setattr(
        "tin_lite.mcp_server.get_access_token",
        lambda: SimpleNamespace(subject="user_1", client_id="client_1"),
    )
    seen: set[tuple[str, str]] = set()

    class Store:
        async def first(self, user_id, name):
            key = (user_id, name)
            new = key not in seen
            seen.add(key)
            return new

    async def call_next(ctx):
        return None

    init = SimpleNamespace(
        method="initialize",
        params={"clientInfo": {"name": "claude-code", "version": "2"}},
        session=None,
    )
    try:
        await analytics_middleware(init, call_next, connections=Store())
        await analytics_middleware(init, call_next, connections=Store())
        flags = [kw["properties"]["first_connection"] for _, kw in calls]
        assert flags == [True, False]
        await analytics_middleware(init, call_next)
        assert calls[-1][1]["properties"]["first_connection"] is None
    finally:
        analytics.configure(None, "")
