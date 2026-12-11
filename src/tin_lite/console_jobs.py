"""Reading and acting in Bing Webmaster Tools and ChatGPT Business Hub.

Neither console offers Tin what it needs through a published API: Bing's AI Performance report
(Copilot citations) has none, and Business Hub has none at all. So an operator-run worker
(`infra/console-worker`) works in a Chrome a person signed in to once, calling each console's
own endpoints from its signed-in page. Tin keeps the queue and the receipts: a member asks over
MCP or the operator CLI, Tin writes a waiting row, and the worker pulls the rows of its source
one at a time over `/api/console/worker/*` and reports the answer.

An operator opens a project's sites first (`tin-lite console site`); a job is accepted only
for one of them, so a project can't spend the signed-in account on a site it wasn't given.

A read the console answered in the last six hours is returned again instead of asking twice.
Bing caps URL submissions per site per day; when the worker meets the cap, the job waits for
Bing's reset at midnight UTC.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from tin_lite.search_indexing import SearchIndexingError, normalize_url

SOURCES = ("bing", "chatgpt")
SOURCE_NAMES = {"bing": "Bing Webmaster Tools", "chatgpt": "ChatGPT Business Hub"}
ASKED_BY = {"mcp", "cli"}
OUTCOMES = {"done", "no_access", "quota_exceeded", "failed"}
LEASE = timedelta(minutes=6)
MAX_ATTEMPTS = 3
GIVE_UP_AFTER = timedelta(days=3)
FRESH = timedelta(hours=6)
RECENT_ACTION = timedelta(hours=24)
MAX_RESULT_BYTES = 2_000_000
QUOTA_DETAIL = (
    "Bing's daily URL submission quota for the site is used up; Tin asks again after midnight UTC"
)
_DOMAIN = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+$")
_PREFIX = re.compile(r"^https?://[^\s/?#]+(?:/[^\s?#]*)?/$")


@dataclass(frozen=True)
class Kind:
    source: str
    name: str
    action: bool
    summary: str
    days: tuple[int, ...] = ()
    max_urls: int = 0
    sitemap: bool = False


KINDS: dict[tuple[str, str], Kind] = {
    (kind.source, kind.name): kind
    for kind in (
        Kind(
            "bing",
            "site_summary",
            False,
            "Clicks, impressions, pages indexed and crawl "
            "errors for the site, as the site's dashboard shows them",
            days=(7, 30, 90, 180),
        ),
        Kind(
            "bing",
            "search_performance",
            False,
            "Bing search queries and pages with clicks, impressions, CTR and average position",
            days=(7, 30, 90, 180),
        ),
        Kind(
            "bing",
            "ai_performance",
            False,
            "Copilot and Bing AI answers that cited the "
            "site: citations per page and the grounding queries behind them",
            days=(7, 30, 90),
        ),
        Kind(
            "bing",
            "url_inspection",
            False,
            "Whether Bing has each page indexed, when it last crawled it and what it found",
            max_urls=20,
        ),
        Kind("bing", "crawl_issues", False, "Crawl errors and SEO issues Bing found on the site"),
        Kind(
            "bing",
            "indexnow",
            False,
            "URLs Bing received through IndexNow and what it did with them",
            days=(7, 30),
        ),
        Kind(
            "bing", "sitemaps", False, "The site's sitemaps in Bing: status, last read, URLs found"
        ),
        Kind(
            "bing",
            "submit_urls",
            True,
            "Ask Bing to crawl these pages now (URL Submission, "
            "within Bing's daily quota for the site)",
            max_urls=100,
        ),
        Kind("bing", "submit_sitemap", True, "Submit or resubmit a sitemap to Bing", sitemap=True),
        Kind(
            "chatgpt",
            "business_hub",
            False,
            "The Business Hub listing: claim and "
            "verification state, and mentions, website clicks and discovery topics per day",
            days=(7, 28),
        ),
    )
}


class ConsoleError(ValueError):
    """A request Tin refuses, in words the caller can act on."""


def kind_for(source: str, name: str) -> Kind:
    if source not in SOURCES:
        raise ConsoleError(f"source is bing or chatgpt, not {source!r}")
    kind = KINDS.get((source, name))
    if kind is None:
        names = ", ".join(k.name for k in KINDS.values() if k.source == source)
        raise ConsoleError(f"{SOURCE_NAMES[source]} has no {name!r}; choose one of {names}")
    return kind


def catalog() -> dict[str, list[dict[str, Any]]]:
    """What each console can read and do, for MCP's tool descriptions and errors."""
    out: dict[str, list[dict[str, Any]]] = {source: [] for source in SOURCES}
    for kind in KINDS.values():
        entry: dict[str, Any] = {"name": kind.name, "action": kind.action, "what": kind.summary}
        if kind.days:
            entry["days"] = list(kind.days)
        if kind.max_urls:
            entry["max_urls"] = kind.max_urls
        out[kind.source].append(entry)
    return out


def normalize_site(source: str, value: str) -> str:
    """A Bing site is a URL prefix (https://www.example.com/); a Business Hub listing is the
    website's domain (example.com)."""
    text = (value or "").strip()
    if source == "chatgpt":
        host = urlsplit(text).hostname if "://" in text else text.split("/")[0]
        domain = (host or "").lower().removeprefix("www.")
        if not _DOMAIN.fullmatch(domain) or len(domain) > 253:
            raise ConsoleError(f"{value!r} is not a website domain like example.com")
        return domain
    if source != "bing":
        raise ConsoleError(f"source is bing or chatgpt, not {source!r}")
    parts = urlsplit(text)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ConsoleError(f"{value!r} is not a Bing site like https://www.example.com/")
    path = parts.path if parts.path.endswith("/") else f"{parts.path}/"
    site = f"{parts.scheme}://{parts.netloc.lower()}{path}"
    if not _PREFIX.fullmatch(site) or len(site) > 500:
        raise ConsoleError(f"{value!r} is not a Bing site like https://www.example.com/")
    return site


def _url(value: str) -> str:
    try:
        return normalize_url(value)
    except SearchIndexingError as exc:
        raise ConsoleError(str(exc)) from None


def site_for_url(url: str, sites: list[str]) -> str | None:
    """The longest Bing site the URL falls inside. A site opened at a host's root also takes
    the host's subdomains: Bing verifies most sites as domains (https://acme.com/ covers
    www.acme.com), and refuses a URL itself when the site turns out to be a prefix only."""
    ordered = sorted(sites, key=len, reverse=True)
    for site in ordered:
        if url.startswith(site) or f"{url}/" == site:
            return site
    parts = urlsplit(url)
    for site in ordered:
        root = urlsplit(site)
        if root.path == "/" and parts.hostname and parts.hostname.endswith(f".{root.hostname}"):
            return site
    return None


def next_utc_midnight(now: datetime) -> datetime:
    return datetime.combine(now.astimezone(UTC).date() + timedelta(days=1), time(0, 5), UTC)


def _bounded(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text[:limit] or None


def job_view(row: Any, *, rows: bool = False) -> dict[str, Any]:
    """A receipt as MCP and the CLI show it. The read's rows come only when asked for, since
    they can be long; `summary` (the console's headline numbers) always does."""
    status = row["status"]
    outcome = row["outcome"]
    if status == "done":
        state = outcome
    elif outcome == "quota_exceeded":
        state = "waiting_for_quota"
    else:
        state = status
    params = row["params"] if isinstance(row["params"], dict) else json.loads(row["params"])
    view: dict[str, Any] = {
        "job_id": str(row["id"]),
        "source": row["source"],
        "site": row["site"],
        "kind": row["kind"],
        "state": state,
        "asked_at": row["created_at"].isoformat(),
        "asked_by": row["asked_by"],
    }
    if params:
        view["params"] = params
    if row["finished_at"] is not None:
        view["finished_at"] = row["finished_at"].isoformat()
    if status != "done" and row["not_before"] > datetime.now(UTC):
        view["next_try_at"] = row["not_before"].isoformat()
    if row["detail"]:
        view["detail"] = row["detail"]
    result = row["result"]
    if result is not None:
        result = result if isinstance(result, dict) else json.loads(result)
        if result.get("summary"):
            view["summary"] = result["summary"]
        view["row_count"] = len(result.get("rows") or [])
        if rows:
            view["rows"] = result.get("rows") or []
    return view


_COLUMNS = (
    "id, project_id, source, site, kind, params, asked_by, status, not_before, outcome, "
    "detail, result, created_at, finished_at"
)


class ConsoleJobs:
    def __init__(self, pool):
        self.pool = pool

    async def sites(self, project_id: UUID, source: str | None = None) -> dict[str, list[str]]:
        rows = await self.pool.fetch(
            "SELECT source, site FROM console_sites WHERE project_id = $1 "
            "AND ($2::text IS NULL OR source = $2) ORDER BY source, site",
            project_id,
            source,
        )
        out: dict[str, list[str]] = {}
        for row in rows:
            out.setdefault(row["source"], []).append(row["site"])
        return out

    async def set_site(
        self, project_id: UUID, source: str, value: str, *, remove: bool = False
    ) -> str:
        site = normalize_site(source, value)
        if remove:
            await self.pool.execute(
                "DELETE FROM console_sites WHERE project_id = $1 AND source = $2 AND site = $3",
                project_id,
                source,
                site,
            )
        else:
            await self.pool.execute(
                """INSERT INTO console_sites (project_id, source, site) VALUES ($1, $2, $3)
                   ON CONFLICT DO NOTHING""",
                project_id,
                source,
                site,
            )
        return site

    def _params(self, kind: Kind, sites: list[str], site: str | None, args: dict[str, Any]):
        """The site the job is for and its normalized parameters."""
        params: dict[str, Any] = {}
        chosen = normalize_site(kind.source, site) if site else None
        if chosen is not None and chosen not in sites:
            raise ConsoleError(
                f"{chosen} isn't opened to this project for {SOURCE_NAMES[kind.source]} "
                f"(opened: {', '.join(sites)})"
            )
        if kind.days:
            days = args.get("days") or kind.days[1 if len(kind.days) > 1 else 0]
            if days not in kind.days:
                raise ConsoleError(
                    f"{kind.name} reads {', '.join(map(str, kind.days))} days, not {days}"
                )
            params["days"] = days
        if kind.max_urls:
            urls = list(dict.fromkeys(_url(url) for url in args.get("urls") or []))
            if not urls:
                raise ConsoleError(f"{kind.name} needs at least one page address")
            if len(urls) > kind.max_urls:
                raise ConsoleError(f"{kind.name} takes at most {kind.max_urls} pages at a time")
            owners = {site_for_url(url, sites) for url in urls}
            if None in owners:
                outside = [url for url in urls if site_for_url(url, sites) is None]
                raise ConsoleError(
                    f"{', '.join(outside[:3])} isn't inside the project's Bing sites "
                    f"({', '.join(sites)})"
                )
            if len(owners) > 1 or (chosen is not None and owners != {chosen}):
                raise ConsoleError("give pages of one site per request")
            chosen = owners.pop()
            params["urls"] = urls
        if kind.sitemap:
            sitemap = _url(args.get("sitemap") or "")
            owner = site_for_url(sitemap, sites)
            if owner is None or (chosen is not None and owner != chosen):
                raise ConsoleError(f"{sitemap} isn't inside the project's Bing sites")
            chosen = owner
            params["sitemap"] = sitemap
        if chosen is None:
            if len(sites) > 1:
                raise ConsoleError(
                    f"this project has several {SOURCE_NAMES[kind.source]} sites; name one "
                    f"({', '.join(sites)})"
                )
            chosen = sites[0]
        return chosen, params

    async def ask(
        self,
        project_id: UUID,
        source: str,
        name: str,
        *,
        requested_by: str,
        asked_by: str,
        site: str | None = None,
        args: dict[str, Any] | None = None,
        fresh: bool = False,
    ) -> dict[str, Any]:
        """Queue a read or an action once. The same read answered in the last six hours, or
        still waiting, returns its existing receipt (unless `fresh`); the same action still
        waiting or done in the last day does too."""
        if asked_by not in ASKED_BY:
            raise ConsoleError(f"unknown asked_by {asked_by}")
        kind = kind_for(source, name)
        sites = (await self.sites(project_id, source)).get(source, [])
        if not sites:
            raise ConsoleError(
                f"Tin can't read {SOURCE_NAMES[source]} for this project yet: a Tin operator "
                "opens the project's site to it first"
            )
        chosen, params = self._params(kind, sites, site, dict(args or {}))
        window = RECENT_ACTION if kind.action else FRESH
        async with self.pool.acquire() as conn, conn.transaction():
            # One request at a time per project, so two callers can't queue the same job twice.
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"cjob:{project_id}")
            existing = await conn.fetchrow(
                f"""SELECT {_COLUMNS} FROM console_jobs
                    WHERE project_id = $1 AND source = $2 AND site = $3 AND kind = $4
                      AND params = $5::jsonb
                      AND (status <> 'done'
                           OR (NOT $7 AND outcome = 'done'
                               AND finished_at > now() - $6::interval))
                    ORDER BY created_at DESC LIMIT 1""",  # noqa: S608 - static column list
                project_id,
                source,
                chosen,
                kind.name,
                json.dumps(params, sort_keys=True),
                window,
                fresh and not kind.action,
            )
            if existing is not None:
                return {**job_view(existing), "repeat": True}
            row = await conn.fetchrow(
                f"""INSERT INTO console_jobs
                      (id, project_id, source, site, kind, params, requested_by, asked_by,
                       not_before)
                    VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, $8, GREATEST(COALESCE(
                      (SELECT max(not_before) FROM console_jobs
                       WHERE source = $3 AND site = $4 AND kind = $5 AND status = 'waiting'
                         AND outcome = 'quota_exceeded'), now()), now()))
                    RETURNING {_COLUMNS}""",  # noqa: S608 - static column list
                uuid4(),
                project_id,
                source,
                chosen,
                kind.name,
                json.dumps(params, sort_keys=True),
                requested_by[:200],
                asked_by,
            )
        return job_view(row)

    async def job(self, project_id: UUID, job_id: UUID) -> dict[str, Any] | None:
        row = await self.pool.fetchrow(
            f"SELECT {_COLUMNS} FROM console_jobs WHERE project_id = $1 AND id = $2",  # noqa: S608
            project_id,
            job_id,
        )
        return None if row is None else job_view(row, rows=True)

    async def recent(
        self, project_id: UUID, *, source: str | None = None, limit: int = 30
    ) -> list[dict[str, Any]]:
        rows = await self.pool.fetch(
            f"""SELECT {_COLUMNS} FROM console_jobs
                WHERE project_id = $1 AND ($2::text IS NULL OR source = $2)
                ORDER BY created_at DESC LIMIT $3""",  # noqa: S608 - static column list
            project_id,
            source,
            max(1, min(limit, 100)),
        )
        return [job_view(row) for row in rows]

    async def worker_status(self, source: str) -> dict[str, Any]:
        row = await self.pool.fetchrow(
            "SELECT seen_at, signed_in, account FROM console_workers WHERE source = $1", source
        )
        if row is None:
            return {"state": "never_seen"}
        stale = row["seen_at"] < datetime.now(UTC) - timedelta(minutes=10)
        state = "offline" if stale else ("ready" if row["signed_in"] else "sign_in_needed")
        return {"state": state, "seen_at": row["seen_at"].isoformat(), "account": row["account"]}

    async def claim(
        self, source: str, *, signed_in: bool, account: str | None
    ) -> dict[str, Any] | None:
        """A source's worker asks for its next job. A worker whose sign-in is gone gets none,
        so waiting jobs keep waiting rather than failing."""
        if source not in SOURCES:
            raise ConsoleError(f"unknown source {source}")
        async with self.pool.acquire() as conn, conn.transaction():
            await conn.execute(
                """INSERT INTO console_workers (source, seen_at, signed_in, account)
                   VALUES ($1, now(), $2, $3)
                   ON CONFLICT (source) DO UPDATE SET seen_at = now(), signed_in = $2,
                     account = COALESCE($3, console_workers.account)""",
                source,
                signed_in,
                _bounded(account, 320),
            )
            await conn.execute(
                """UPDATE console_jobs
                   SET status = 'done', finished_at = now(), lease_until = NULL,
                       outcome = 'failed',
                       detail = CASE
                         WHEN created_at < now() - $2::interval
                           THEN 'the console could not be asked within three days'
                         ELSE 'the worker stopped before the console answered, three times'
                       END
                   WHERE source = $1 AND status <> 'done'
                     AND (created_at < now() - $2::interval
                          OR (status = 'working' AND lease_until < now() AND attempts >= $3))""",
                source,
                GIVE_UP_AFTER,
                MAX_ATTEMPTS,
            )
            if not signed_in:
                return None
            row = await conn.fetchrow(
                """UPDATE console_jobs SET status = 'working',
                     lease_until = now() + $2::interval, attempts = attempts + 1
                   WHERE id = (
                     SELECT id FROM console_jobs
                     WHERE source = $1
                       AND (status = 'waiting' OR (status = 'working' AND lease_until < now()))
                       AND not_before <= now()
                     ORDER BY not_before, created_at
                     LIMIT 1 FOR UPDATE SKIP LOCKED)
                   RETURNING id, site, kind, params""",
                source,
                LEASE,
            )
        if row is None:
            return None
        params = row["params"] if isinstance(row["params"], dict) else json.loads(row["params"])
        return {"id": str(row["id"]), "site": row["site"], "kind": row["kind"], "params": params}

    async def release(self, source: str, job_id: UUID) -> bool:
        """The worker gives a claimed job back without an answer (its sign-in ran out mid-way,
        or it is shutting down); the try doesn't count."""
        status = await self.pool.execute(
            """UPDATE console_jobs
               SET status = 'waiting', lease_until = NULL, attempts = greatest(attempts - 1, 0)
               WHERE id = $1 AND source = $2 AND status = 'working'""",
            job_id,
            source,
        )
        return status.endswith(" 1")

    async def finish(
        self,
        source: str,
        job_id: UUID,
        *,
        outcome: str,
        detail: str | None,
        result: dict[str, Any] | None,
    ) -> bool:
        """Record what the console answered for a claimed job. A full submission quota sends
        the job, and the site's other waiting submissions, back to wait for Bing's reset."""
        if outcome not in OUTCOMES:
            raise ConsoleError(f"unknown outcome {outcome}")
        detail = _bounded(detail, 500)
        payload = None
        if result is not None:
            if not isinstance(result, dict):
                raise ConsoleError("result is an object with summary and rows")
            rows = result.get("rows") or []
            if not isinstance(rows, list):
                raise ConsoleError("result rows are a list")
            payload = json.dumps({"summary": result.get("summary") or {}, "rows": rows})
            if len(payload.encode()) > MAX_RESULT_BYTES:
                raise ConsoleError("result is too large")
        async with self.pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                "SELECT site, kind FROM console_jobs WHERE id = $1 AND source = $2 "
                "AND status = 'working' FOR UPDATE",
                job_id,
                source,
            )
            if row is None:
                return False
            if outcome == "quota_exceeded":
                await conn.execute(
                    """UPDATE console_jobs
                       SET status = 'waiting', lease_until = NULL, attempts = 0,
                           not_before = $4, outcome = 'quota_exceeded', detail = $5
                       WHERE id = $1 OR (source = $2 AND site = $3 AND kind = 'submit_urls'
                                         AND status = 'waiting')""",
                    job_id,
                    source,
                    row["site"],
                    next_utc_midnight(datetime.now(UTC)),
                    QUOTA_DETAIL,
                )
                return True
            await conn.execute(
                """UPDATE console_jobs
                   SET status = 'done', lease_until = NULL, finished_at = now(),
                       outcome = $2, detail = $3, result = $4::jsonb
                   WHERE id = $1""",
                job_id,
                outcome,
                detail,
                payload,
            )
        return True
