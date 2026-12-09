"""Whether an MCP `initialize` is a person's first with that agent, kept in Postgres.

A person is the Clerk user and an agent is the client name it reports (claude-code, codex),
lowercased; versions don't count, so an update is not a new connection. Known pairs are also
kept in memory, so an agent that comes back costs no write.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

_WAIT = 1.0
_KNOWN_MAX = 20_000
_UNNAMED = "unknown"


def client_key(name: Any) -> str:
    """The client name as stored: trimmed, lowercased and at most 100 characters."""
    text = name.strip().lower()[:100] if isinstance(name, str) else ""
    return text or _UNNAMED


class MCPConnections:
    """Records each (person, agent) pair once and says whether this was its first time."""

    def __init__(self, pool: Callable[[], Any]) -> None:
        """`pool` returns the asyncpg pool when called; the runtime starts after the app."""
        self._pool = pool
        self._known: set[tuple[str, str]] = set()

    async def first(self, clerk_user_id: str, client_name: Any) -> bool | None:
        """True on the first connection, False after it, None when Postgres could not say
        (analytics then sends no alert rather than a wrong one)."""
        key = (clerk_user_id, client_key(client_name))
        if key in self._known:
            return False
        try:
            async with asyncio.timeout(_WAIT):
                row = await self._pool().fetchrow(
                    """
                    INSERT INTO mcp_connections (clerk_user_id, client_name)
                    VALUES ($1, $2)
                    ON CONFLICT DO NOTHING
                    RETURNING 1
                    """,
                    *key,
                )
        except Exception:
            logger.warning("MCP connection could not be recorded", exc_info=True)
            return None
        if len(self._known) >= _KNOWN_MAX:
            self._known.clear()
        self._known.add(key)
        return row is not None
