"""Asking Google to index a page.

Search Console's Request indexing button has no API (the Indexing API only covers job postings
and livestreams), so an operator-run worker (`infra/gsc-indexer`) clicks it in a Chrome signed
in to the operator's Google account. Tin keeps the queue and the receipts: a member asks over
MCP or the operator CLI, Tin writes a waiting row, and the worker pulls rows one at a time over
`/api/search-indexing/worker/*` and reports what Search Console said.

An operator opens a project's Search Console properties to it first
(`tin-lite search-indexing property`); only URLs inside one of them are accepted, so a project
can't spend the operator's account on a site it doesn't own.

Google allows roughly ten requests a day per property. When the worker meets the limit, the
row and every other waiting row of that property wait for midnight Pacific time, when Google
resets it.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, time, timedelta
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

MAX_URLS = 20
LEASE = timedelta(minutes=6)
MAX_ATTEMPTS = 3
GIVE_UP_AFTER = timedelta(days=7)
RECENT = timedelta(hours=24)
PACIFIC = ZoneInfo("America/Los_Angeles")
OUTCOMES = {
    "requested",
    "already_indexed",
    "quota_exceeded",
    "not_indexable",
    "no_access",
    "failed",
}
# Who asked: a member over MCP, an operator on the CLI, or Tin itself for a blog post it merged.
SOURCES = {"mcp", "cli", "blog"}
QUOTA_DETAIL = (
    "Google allows about ten requests a day per property; Tin asks again after midnight "
    "Pacific time"
)
_DOMAIN = re.compile(r"^sc-domain:([a-z0-9-]+(?:\.[a-z0-9-]+)+)$")
_PREFIX = re.compile(r"^https?://[^\s/?#]+(?:/[^\s?#]*)?/$")


class SearchIndexingError(ValueError):
    """A request Tin refuses, in words the caller can act on."""


def normalize_property(value: str) -> str:
    """`sc-domain:example.com` or a URL-prefix property such as `https://www.example.com/`."""
    text = value.strip()
    if text.lower().startswith("sc-domain:"):
        text = text.lower()
        if not _DOMAIN.fullmatch(text) or len(text) > 263:
            raise SearchIndexingError(
                f"{value} is not a domain property like sc-domain:example.com"
            )
        return text
    parts = urlsplit(text)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise SearchIndexingError(
            f"{value} is not a Search Console property (sc-domain:example.com or "
            "https://www.example.com/)"
        )
    path = parts.path if parts.path.endswith("/") else f"{parts.path}/"
    text = urlunsplit((parts.scheme, parts.netloc.lower(), path, "", ""))
    if not _PREFIX.fullmatch(text) or len(text) > 500:
        raise SearchIndexingError(f"{value} is not a URL-prefix property")
    return text


def normalize_url(value: str) -> str:
    """A public http(s) page address without credentials or a fragment."""
    text = value.strip() if isinstance(value, str) else ""
    parts = urlsplit(text)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or any(ord(c) < 33 or ord(c) == 127 for c in text)
        or len(text) > 2000
    ):
        raise SearchIndexingError(f"{value!r} is not a page address (https://…)")
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path or "/", parts.query, ""))


def property_for(url: str, properties: list[str]) -> str | None:
    """The property a URL belongs to: the longest URL-prefix match, else a domain property
    whose domain is the URL's host or one of its parents."""
    host = (urlsplit(url).hostname or "").lower()
    prefixes = sorted((p for p in properties if not p.startswith("sc-domain:")), key=len)
    for prefix in reversed(prefixes):
        if url.startswith(prefix) or f"{url}/" == prefix:
            return prefix
    for prop in properties:
        if prop.startswith("sc-domain:"):
            domain = prop.removeprefix("sc-domain:")
            if host == domain or host.endswith(f".{domain}"):
                return prop
    return None


def next_pacific_midnight(now: datetime) -> datetime:
    local = now.astimezone(PACIFIC)
    midnight = datetime.combine(local.date() + timedelta(days=1), time(0, 5), tzinfo=PACIFIC)
    return midnight.astimezone(UTC)


def _bounded(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text[:limit] or None


def request_view(row: Any) -> dict[str, Any]:
    """A receipt as MCP and the CLI show it."""
    status = row["status"]
    outcome = row["outcome"]
    if status == "done":
        state = outcome
    elif outcome == "quota_exceeded":
        state = "waiting_for_quota"
    else:
        state = status
    view = {
        "request_id": str(row["id"]),
        "url": row["url"],
        "property": row["property"],
        "state": state,
        "recrawl": row["recrawl"],
        "asked_by": row["source"],
        "asked_at": row["created_at"].isoformat(),
    }
    if row["finished_at"] is not None:
        view["finished_at"] = row["finished_at"].isoformat()
    if status != "done" and row["not_before"] > datetime.now(UTC):
        view["next_try_at"] = row["not_before"].isoformat()
    if row["verdict"]:
        view["google_says"] = row["verdict"]
    if row["detail"]:
        view["detail"] = row["detail"]
    return view


_COLUMNS = (
    "id, project_id, url, property, recrawl, source, status, not_before, outcome, verdict, "
    "detail, created_at, finished_at"
)


class SearchIndexing:
    def __init__(self, pool):
        self.pool = pool

    async def properties(self, project_id: UUID) -> list[str]:
        rows = await self.pool.fetch(
            "SELECT property FROM search_indexing_properties WHERE project_id = $1 "
            "ORDER BY property",
            project_id,
        )
        return [row["property"] for row in rows]

    async def set_property(self, project_id: UUID, value: str, *, remove: bool = False) -> str:
        prop = normalize_property(value)
        if remove:
            await self.pool.execute(
                "DELETE FROM search_indexing_properties WHERE project_id = $1 AND property = $2",
                project_id,
                prop,
            )
        else:
            await self.pool.execute(
                """INSERT INTO search_indexing_properties (project_id, property) VALUES ($1, $2)
                   ON CONFLICT DO NOTHING""",
                project_id,
                prop,
            )
        return prop

    async def request(
        self,
        project_id: UUID,
        urls: list[str],
        *,
        requested_by: str,
        source: str,
        recrawl: bool = False,
        delay: timedelta = timedelta(0),
    ) -> list[dict[str, Any]]:
        """Queue each URL once. A URL already waiting, or requested in the last day, returns
        its existing receipt instead of a second request. `delay` holds a new row back, for a
        page whose site is still deploying it."""
        if source not in SOURCES:
            raise SearchIndexingError(f"unknown source {source}")
        if not urls:
            raise SearchIndexingError("give at least one page address")
        if len(urls) > MAX_URLS:
            raise SearchIndexingError(f"ask for at most {MAX_URLS} pages at a time")
        properties = await self.properties(project_id)
        if not properties:
            raise SearchIndexingError(
                "Tin can't ask Google to index this project's pages yet: a Tin operator "
                "turns it on for the project's Search Console property"
            )
        normalized = list(dict.fromkeys(normalize_url(url) for url in urls))
        results: list[dict[str, Any]] = []
        async with self.pool.acquire() as conn, conn.transaction():
            # One request at a time per project, so two callers can't queue the same page twice.
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"sidx:{project_id}")
            for url in normalized:
                prop = property_for(url, properties)
                if prop is None:
                    results.append(
                        {
                            "url": url,
                            "state": "outside_properties",
                            "detail": "this page isn't in the project's Search Console "
                            f"properties ({', '.join(properties)})",
                        }
                    )
                    continue
                existing = await conn.fetchrow(
                    f"""SELECT {_COLUMNS} FROM search_indexing_requests
                        WHERE project_id = $1 AND url = $2
                          AND (status <> 'done'
                               OR (outcome = 'requested' AND finished_at > now() - $3::interval))
                        ORDER BY created_at DESC LIMIT 1""",  # noqa: S608 - static column list
                    project_id,
                    url,
                    RECENT,
                )
                if existing is not None:
                    results.append({**request_view(existing), "repeat": True})
                    continue
                row = await conn.fetchrow(
                    f"""INSERT INTO search_indexing_requests
                          (id, project_id, url, property, recrawl, requested_by, source,
                           not_before)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, GREATEST(COALESCE(
                          (SELECT max(not_before) FROM search_indexing_requests
                           WHERE property = $4 AND status = 'waiting'
                             AND outcome = 'quota_exceeded'), now()), now() + $8::interval))
                        RETURNING {_COLUMNS}""",  # noqa: S608 - static column list
                    uuid4(),
                    project_id,
                    url,
                    prop,
                    recrawl,
                    requested_by[:200],
                    source,
                    delay,
                )
                results.append(request_view(row))
        return results

    async def recent(
        self, project_id: UUID, urls: list[str] | None = None, *, limit: int = 50
    ) -> list[dict[str, Any]]:
        """The latest receipt of each URL asked about, or the project's latest receipts."""
        if urls:
            wanted = [normalize_url(url) for url in urls[:MAX_URLS]]
            rows = await self.pool.fetch(
                f"""SELECT DISTINCT ON (url) {_COLUMNS} FROM search_indexing_requests
                    WHERE project_id = $1 AND url = ANY($2::text[])
                    ORDER BY url, created_at DESC""",  # noqa: S608 - static column list
                project_id,
                wanted,
            )
        else:
            rows = await self.pool.fetch(
                f"""SELECT {_COLUMNS} FROM search_indexing_requests WHERE project_id = $1
                    ORDER BY created_at DESC LIMIT $2""",  # noqa: S608 - static column list
                project_id,
                max(1, min(limit, 200)),
            )
        return [request_view(row) for row in rows]

    async def worker_status(self) -> dict[str, Any]:
        row = await self.pool.fetchrow(
            "SELECT seen_at, signed_in, account FROM search_indexing_worker WHERE id"
        )
        if row is None:
            return {"state": "never_seen"}
        stale = row["seen_at"] < datetime.now(UTC) - timedelta(minutes=10)
        state = "offline" if stale else ("ready" if row["signed_in"] else "sign_in_needed")
        return {"state": state, "seen_at": row["seen_at"].isoformat(), "account": row["account"]}

    async def claim(self, *, signed_in: bool, account: str | None) -> dict[str, Any] | None:
        """The worker asks for its next page. A worker whose Google sign-in is gone gets none,
        so waiting rows keep waiting rather than failing."""
        async with self.pool.acquire() as conn, conn.transaction():
            await conn.execute(
                """INSERT INTO search_indexing_worker (id, seen_at, signed_in, account)
                   VALUES (true, now(), $1, $2)
                   ON CONFLICT (id) DO UPDATE SET seen_at = now(), signed_in = $1,
                     account = COALESCE($2, search_indexing_worker.account)""",
                signed_in,
                _bounded(account, 320),
            )
            # Rows that waited too long, or whose worker kept dying on them, end here.
            await conn.execute(
                """UPDATE search_indexing_requests
                   SET status = 'done', finished_at = now(), lease_until = NULL,
                       outcome = CASE WHEN outcome = 'quota_exceeded' THEN outcome
                                      ELSE 'failed' END,
                       detail = CASE
                         WHEN created_at < now() - $1::interval
                           THEN 'Google could not be asked within a week'
                         ELSE 'the worker stopped before Search Console answered, three times'
                       END
                   WHERE status <> 'done'
                     AND (created_at < now() - $1::interval
                          OR (status = 'working' AND lease_until < now() AND attempts >= $2))""",
                GIVE_UP_AFTER,
                MAX_ATTEMPTS,
            )
            if not signed_in:
                return None
            row = await conn.fetchrow(
                """UPDATE search_indexing_requests SET status = 'working',
                     lease_until = now() + $1::interval, attempts = attempts + 1
                   WHERE id = (
                     SELECT id FROM search_indexing_requests
                     WHERE (status = 'waiting' OR (status = 'working' AND lease_until < now()))
                       AND not_before <= now()
                     ORDER BY not_before, created_at
                     LIMIT 1 FOR UPDATE SKIP LOCKED)
                   RETURNING id, url, property, recrawl""",
                LEASE,
            )
        if row is None:
            return None
        return {
            "id": str(row["id"]),
            "url": row["url"],
            "property": row["property"],
            "recrawl": row["recrawl"],
        }

    async def release(self, request_id: UUID) -> bool:
        """The worker gives a claimed row back without an answer (its Google sign-in ran out
        mid-way, or it is shutting down); the try doesn't count."""
        status = await self.pool.execute(
            """UPDATE search_indexing_requests
               SET status = 'waiting', lease_until = NULL, attempts = greatest(attempts - 1, 0)
               WHERE id = $1 AND status = 'working'""",
            request_id,
        )
        return status.endswith(" 1")

    async def finish(
        self, request_id: UUID, *, outcome: str, verdict: str | None, detail: str | None
    ) -> bool:
        """Record what Search Console answered for a claimed row. A full daily quota sends the
        row, and every other waiting row of its property, back to wait for Google's reset."""
        if outcome not in OUTCOMES:
            raise SearchIndexingError(f"unknown outcome {outcome}")
        verdict, detail = _bounded(verdict, 300), _bounded(detail, 500)
        async with self.pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                "SELECT property FROM search_indexing_requests WHERE id = $1 AND status = 'working'"
                " FOR UPDATE",
                request_id,
            )
            if row is None:
                return False
            if outcome == "quota_exceeded":
                resume = next_pacific_midnight(datetime.now(UTC))
                await conn.execute(
                    """UPDATE search_indexing_requests
                       SET status = 'waiting', lease_until = NULL, attempts = 0,
                           not_before = $3, outcome = 'quota_exceeded', verdict = $4,
                           detail = $5
                       WHERE (id = $1 OR (property = $2 AND status = 'waiting'))""",
                    request_id,
                    row["property"],
                    resume,
                    verdict,
                    QUOTA_DETAIL,
                )
                return True
            await conn.execute(
                """UPDATE search_indexing_requests
                   SET status = 'done', lease_until = NULL, finished_at = now(),
                       outcome = $2, verdict = $3, detail = $4
                   WHERE id = $1""",
                request_id,
                outcome,
                verdict,
                detail,
            )
        return True
