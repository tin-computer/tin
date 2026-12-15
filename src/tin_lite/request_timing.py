"""Where an API request spent its time, for the browser's network panel and the service log.

Every signed-in /api/ response carries
`Server-Timing: db;dur=…;desc="N queries, M resets", app;dur=…`: Postgres time against the
request, with the queries the code sent and the resets asyncpg sends as each pooled connection
goes back (a round trip of its own). A request slower than SLOW_REQUEST_SECONDS also writes one
log line with its route template (never its path, which holds ids), so slow endpoints can be
found in production without a browser.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
from dataclasses import dataclass

logger = logging.getLogger(__name__)

SLOW_REQUEST_SECONDS = 1.0
# asyncpg's Connection.get_reset_query, run when a pooled connection is released.
RESET_PREFIX = "SELECT pg_advisory_unlock_all();"


@dataclass
class RequestTiming:
    db_seconds: float = 0.0
    queries: int = 0
    resets: int = 0


_current: contextvars.ContextVar[RequestTiming | None] = contextvars.ContextVar(
    "tin_request_timing", default=None
)


def record_query(record) -> None:
    """asyncpg query logger: count the query against the request that ran it, if any.

    asyncpg calls this with call_soon, which carries the querying task's context, so a
    worker's or timer's queries (no request) are ignored.
    """
    timing = _current.get()
    if timing is None:
        return
    timing.db_seconds += record.elapsed
    if record.query.startswith(RESET_PREFIX):
        timing.resets += 1
    else:
        timing.queries += 1


async def watch_queries(conn) -> None:
    """Pool `init`: time every query on each new connection."""
    conn.add_query_logger(record_query)


def server_timing(timing: RequestTiming, elapsed: float) -> bytes:
    desc = f"{timing.queries} queries, {timing.resets} resets"
    db = f'db;dur={timing.db_seconds * 1000:.1f};desc="{desc}"'
    return f"{db}, app;dur={elapsed * 1000:.1f}".encode()


class RequestTimingMiddleware:
    """Pure ASGI, so streaming responses and context variables pass through untouched."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return
        timing = RequestTiming()
        token = _current.set(timing)
        started = time.perf_counter()
        status = 0

        async def timed_send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                # The last query's logger was scheduled with call_soon; let it run first.
                await asyncio.sleep(0)
                # Only a signed-in person sees the numbers (require_user sets tin_auth); a
                # refused or anonymous request still has its slow-request line in the log.
                if (scope.get("state") or {}).get("tin_auth") is not None:
                    elapsed = time.perf_counter() - started
                    headers = list(message.get("headers", []))
                    headers.append((b"server-timing", server_timing(timing, elapsed)))
                    message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, timed_send)
        finally:
            _current.reset(token)
            elapsed = time.perf_counter() - started
            if elapsed >= SLOW_REQUEST_SECONDS:
                route = getattr(scope.get("route"), "path", None) or "unmatched"
                logger.warning(
                    "slow request %s %s status=%s total_ms=%.0f db_ms=%.0f queries=%d resets=%d",
                    scope["method"],
                    route,
                    status,
                    elapsed * 1000,
                    timing.db_seconds * 1000,
                    timing.queries,
                    timing.resets,
                )
