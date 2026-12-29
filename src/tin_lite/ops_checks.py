"""Whether what clients should have got arrived, for ops_watch (docs/ops-alerts.md).

A run can succeed and deliver nothing: on December 2026 a week of blog posts sat in unmerged pull
requests, and Reddit gave the briefs nothing for five days, with every run green. So these checks
look for the result (a page that answers, a Slack message, a sent request), whatever the run's
status says, and then at what explains a missing one: a failed run, a schedule that didn't start,
a source or a worker that stopped.

A managed client (`work_clients`, the Work board's list) gets a Slack message; everyone else's
problems are lines in the morning digest. Each check takes `now`, so the same code can be run over
past days.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from statistics import median
from typing import Any
from urllib.parse import urljoin, urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

from tin_lite import linkedin_requests
from tin_lite.ops_issues import Problem, when, zone
from tin_lite.schedules import WorkflowSchedule, next_run_after

logger = logging.getLogger(__name__)

BLOG, BRIEF, WEEKLY = "content.blog_post", "intel.daily", "client.weekly_update"
# What a client reads or waits for: a failure of one is said to be urgent.
CLIENT_FACING = frozenset({BLOG, BRIEF, WEEKLY})
NEWS = timedelta(hours=24)
LINES = 8


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(UTC)


def _short(run_id: Any) -> str:
    return str(run_id)[:8]


def _document(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _lines(lines: list[str], limit: int = LINES) -> str:
    more = len(lines) - limit
    return "\n".join(lines[:limit] + ([f"and {more} more"] if more > 0 else []))


def _names(items: list) -> tuple[str, ...]:
    return tuple(dict.fromkeys(item["client"] for item in items))


# Failed runs.

# An automatic retry starts seconds after the failure it follows.
RETRY_STARTS = timedelta(minutes=2)
# A run nobody scheduled has no next one to show it works again.
FORGET_RUN = timedelta(days=3)
# Its reports are watched one by one (reports_unsent).
REPORT = "growth.channel_report"


async def runs_failed(db, settings, *, now: datetime | None = None) -> list[Problem]:
    """Failed runs nothing has made up for: no retry, later run of the same schedule, or later
    run with the same input went through. All of a managed client's, and the ones that failed on
    Tin's side elsewhere. A child run is its parent's to report, and one stopped by a lost
    LinkedIn session belongs to linkedin_dropped, which names the member once."""

    now = _now(now)
    rows = await db.pool.fetch(
        """WITH failed AS (
               SELECT DISTINCT ON (r.project_id, r.workflow_id,
                                   coalesce(r.project_workflow_id::text, md5(r.input::text)))
                      r.*, w.key, p.name AS project, c.name AS client,
                      coalesce(s.status = 'active' AND s.schedule IS NOT NULL, false) AS scheduled
               FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id
               JOIN projects p ON p.id = r.project_id AND p.deleted_at IS NULL
               LEFT JOIN work_clients c ON c.project_id = r.project_id
               LEFT JOIN project_workflows s ON s.id = r.project_workflow_id
               WHERE r.status = 'failed' AND r.finished_at > $1::timestamptz - interval '35 days'
                 AND r.finished_at <= $1::timestamptz - $2::interval
                 AND r.input->>'parent_run_id' IS NULL
                 AND (c.project_id IS NOT NULL OR r.error_kind = 'internal') AND w.key <> $3
                 AND NOT (coalesce(r.error_detail, r.error_message, '')
                              ILIKE '%LinkedIn session has expired%'
                          AND EXISTS (
                              SELECT 1 FROM integration_connections i
                              WHERE i.project_id = r.project_id AND i.status = 'connected'
                                AND i.provider_key = 'network.linkedin'
                                AND i.configuration->>'session_state' = 'reconnect'
                                AND i.configuration->>'session_lost_at' IS NOT NULL
                                AND i.configuration->'collection_permission'->>'mode'
                                    IN ('cloud_preferred', 'cloud_only')))
               ORDER BY r.project_id, r.workflow_id,
                        coalesce(r.project_workflow_id::text, md5(r.input::text)),
                        r.created_at DESC)
           SELECT f.id, f.key, f.project, f.client, f.scheduled, f.finished_at, f.error_kind,
                  coalesce(f.error_detail, f.error_message) AS why, later.busy,
                  (SELECT count(*) FROM workflow_runs b
                   WHERE b.project_workflow_id = f.project_workflow_id AND b.status = 'failed'
                     AND b.retry_of_run_id IS NULL AND b.created_at <= f.created_at
                     AND b.created_at > coalesce(
                         (SELECT max(o.created_at) FROM workflow_runs o
                          WHERE o.project_workflow_id = f.project_workflow_id
                            AND o.status = 'succeeded' AND o.created_at < f.created_at),
                         f.created_at - interval '60 days')) AS in_a_row
           FROM failed f CROSS JOIN LATERAL (
               SELECT coalesce(bool_or(l.status IN ('succeeded', 'needs_input') AND coalesce(
                          l.finished_at, l.review_requested_at, l.created_at) <= $1), false) AS ok,
                      coalesce(bool_or(coalesce(l.finished_at, 'infinity') > $1
                          AND l.status <> 'needs_input'), false) AS busy
               FROM workflow_runs l
               WHERE l.project_id = f.project_id AND l.workflow_id = f.workflow_id
                 AND l.created_at > f.created_at AND l.created_at <= $1
                 AND (l.retry_of_run_id = f.id OR l.input = f.input
                      OR (f.project_workflow_id IS NOT NULL
                          AND coalesce(l.project_workflow_id, f.project_workflow_id)
                              = f.project_workflow_id))) later
           WHERE NOT later.ok ORDER BY f.finished_at DESC""",
        now,
        RETRY_STARTS,
        REPORT,
    )
    groups: dict[tuple[str, bool], list[Any]] = defaultdict(list)
    for row in rows:
        groups[row["key"], row["client"] is not None].append(row)
    tz = zone(settings)
    problems = []
    for (key, managed), items in sorted(groups.items()):
        check = "run_failed" if managed else "run_failed_self_serve"
        live = [row for row in items if row["scheduled"] or now - row["finished_at"] <= FORGET_RUN]
        if not live:
            problems.append(Problem(check, key, key, "", stale=True))
            continue
        lines = []
        for row in live:
            again = f", {row['in_a_row']} in a row" if row["in_a_row"] > 1 else ""
            why = " ".join(str(row["why"] or "no reason kept").split())[:200]
            who = row["client"] or row["project"]
            ran = when(row["finished_at"], tz)
            lines.append(f"{who} ({ran}, run {_short(row['id'])}{again}): {why}")
        names = tuple(dict.fromkeys(row["client"] or row["project"] for row in live))
        whose = (
            names[0] if len(names) == 1 else f"{len(names)} {'clients' if managed else 'projects'}"
        )
        internal = any(row["error_kind"] == "internal" for row in live)
        problems.append(
            Problem(
                check,
                key,
                f"{key} failed for {whose}",
                _lines(lines),
                "read the run's error_detail and the journal, fix the cause, then start it again."
                if internal
                else "do what the reason asks for, then start the run again.",
                clients=names,
                level="post" if managed else "digest",
                urgent=managed and key in CLIENT_FACING,
                opens=any(now - row["finished_at"] <= NEWS and not row["busy"] for row in live),
            )
        )
    return problems


# Schedules.

SLOT_LATE = timedelta(minutes=30)


async def schedules(db, settings, *, now: datetime | None = None) -> list[Problem]:
    """Schedules that didn't start on time, wait behind a run nobody reviewed, or paused
    themselves; for projects Tin doesn't manage, also those that failed twice in a row."""

    now = _now(now)
    rows = await db.pool.fetch(
        """SELECT s.id, s.name, s.status, s.schedule, s.next_run_at, s.last_error, w.key,
                  p.name AS project, c.name AS client, held.id AS held_run,
                  held.status AS held_status, held.since,
                  (SELECT count(*) FROM (
                       SELECT r.status FROM workflow_runs r
                       WHERE r.project_workflow_id = s.id AND r.status IN ('succeeded', 'failed')
                         AND r.created_at > $1::timestamptz - interval '60 days'
                       ORDER BY r.created_at DESC LIMIT 2) t WHERE t.status = 'failed') AS failed
           FROM project_workflows s JOIN workflows w ON w.id = s.workflow_id
           JOIN projects p ON p.id = s.project_id AND p.deleted_at IS NULL
           LEFT JOIN work_clients c ON c.project_id = s.project_id
           LEFT JOIN LATERAL (
               SELECT r.id, r.status, coalesce(r.review_requested_at, r.created_at) AS since
               FROM workflow_runs r WHERE r.project_workflow_id = s.id
                 AND r.status IN ('pending', 'running', 'needs_input', 'paused')
               ORDER BY r.created_at LIMIT 1) held ON true
           WHERE s.schedule IS NOT NULL AND s.status <> 'archived'
           ORDER BY p.name, w.key""",
        now,
    )
    missed, held, paused, twice = [], [], [], []
    for row in rows:
        if row["status"] != "active":
            if row["last_error"]:
                paused.append(row)
            continue
        if row["held_run"] is not None:
            # weekly_updates says it about the weekly update, the same morning.
            if row["held_status"] in ("needs_input", "paused") and row["key"] != WEEKLY:
                schedule = WorkflowSchedule.model_validate(_document(row["schedule"]))
                skipped = next_run_after(schedule, row["since"])
                if skipped is not None and skipped < now:
                    held.append(row)
        elif row["next_run_at"] is not None and row["next_run_at"] < now - SLOT_LATE:
            missed.append(row)
        if row["failed"] == 2 and row["client"] is None:
            twice.append(row)
    tz = zone(settings)

    def named(row) -> str:
        return f"{row['client'] or row['project']}: {row['key']}"

    problems = []
    for managed in (True, False):
        mine = [row for row in missed if (row["client"] is not None) is managed]
        if mine:
            problems.append(
                Problem(
                    "slot_missed",
                    "clients" if managed else "self_serve",
                    f"{len(mine)} scheduled {'run' if len(mine) == 1 else 'runs'} didn't start",
                    _lines([f"{named(row)}, due {when(row['next_run_at'], tz)}" for row in mine]),
                    "check that the worker runs and reaches Temporal (/healthz/temporal, the "
                    "journal), then start what was missed.",
                    clients=_names(mine) if managed else (),
                    level="post" if managed else "digest",
                    urgent=managed,
                )
            )
    for row in held:
        if row["client"] is not None:
            problems.append(
                Problem(
                    "schedule_held",
                    str(row["id"]),
                    f"{row['client']}: {row['key']} is stopped by a run waiting for review",
                    f"Run {_short(row['held_run'])} has waited since {when(row['since'], tz)}, "
                    "and no new run starts until it is decided.",
                    "approve or discard it in the client's Decisions.",
                    clients=(row["client"],),
                )
            )
    others = [row for row in held if row["client"] is None]
    if others:
        kinds = Counter(row["key"] for row in others)
        problems.append(
            Problem(
                "schedule_held",
                "self_serve",
                "Self-serve schedules are stopped by a run waiting for review",
                f"{len(others)} schedules on {len({row['project'] for row in others})} projects: "
                + ", ".join(f"{key} {count}" for key, count in kinds.most_common()),
                level="digest",
            )
        )
    for row in paused:
        if row["client"] is not None:
            problems.append(
                Problem(
                    "schedule_paused",
                    str(row["id"]),
                    f"{row['client']}: the {row['key']} schedule paused itself",
                    str(row["last_error"])[:300],
                    "fix what it names, then resume the schedule in My system.",
                    clients=(row["client"],),
                    urgent=True,
                )
            )
    if twice:
        problems.append(
            Problem(
                "failed_twice",
                "self_serve",
                "Self-serve schedules failed twice in a row",
                _lines([named(row) for row in twice]),
                level="digest",
            )
        )
    return problems


# Blog posts.

BLOG_DUE = timedelta(hours=3)
BLOG_NEWS = timedelta(days=2)
BLOG_FORGET = timedelta(days=7)
# A page that didn't answer is asked for again this often; one that did, never.
PAGE_AGAIN_SECONDS = 600
# Answers that say nothing about whether the page is there: the site refuses robots.
REFUSED = frozenset({401, 403, 429})
SITEMAPS_READ = 12
SITEMAP_BYTES = 10 * 1024 * 1024
SITEMAP_SECONDS = 60


class BlogPosts:
    """Posts whose project publishes them without a review (delivery `main`) and that aren't on
    the site three hours after their slot, or are missing from its sitemap. Remembers the pages
    it found, so each is read once."""

    __name__ = "blog_posts"

    def __init__(self, reader=None) -> None:
        self._reader = reader
        # The runs whose page answered: False when the site has a sitemap that leaves it out.
        self.live: dict[UUID, bool] = {}
        self._asked: dict[UUID, tuple[float, str]] = {}

    async def __call__(self, db, settings, *, now: datetime | None = None) -> list[Problem]:
        now = _now(now)
        rows = await db.pool.fetch(
            """SELECT r.id, r.project_id, c.name AS client,
                      coalesce(r.scheduled_for, f.scheduled_for, r.created_at) AS slot,
                      m.result AS merge
               FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id AND w.key = $2
               JOIN projects p ON p.id = r.project_id AND p.deleted_at IS NULL
               JOIN work_clients c ON c.project_id = r.project_id
               LEFT JOIN workflow_runs f ON f.id = r.retry_of_run_id
               JOIN effect_receipts m ON m.execution_key = 'blog-post:' || r.id || ':merge'
                   AND m.status = 'completed'
               WHERE r.status = 'succeeded' AND r.input->>'delivery' = 'main'
                 AND r.created_at > $1::timestamptz - interval '9 days' AND r.finished_at <= $1
               ORDER BY slot""",
            now,
            BLOG,
        )
        due = [row for row in rows if now - row["slot"] > BLOG_DUE]
        missing: dict[UUID, list[tuple[Any, str]]] = defaultdict(list)
        unlisted: dict[UUID, list[tuple[Any, str]]] = defaultdict(list)
        for row in due:
            merge = _document(row["merge"]) or {}
            if "post_url" not in merge:
                continue  # Merged before Tin kept the page's address with the receipt.
            url, left_open = merge.get("post_url"), merge.get("status") != "merged"
            reason = await self._missing(row["id"], url) if url else None
            if reason is None and not url and left_open:
                reason = "it was not merged"
            if reason is not None:
                why = merge.get("reason") if left_open else None
                link = url or merge.get("pull_request") or f"run {_short(row['id'])}"
                missing[row["project_id"]].append((row, f"{link}: {why or reason}"))
            elif self.live.get(row["id"]) is False:
                unlisted[row["project_id"]].append((row, str(url)))
        problems = []
        for check, found, title, fix in (
            (
                "blog_not_live",
                missing,
                "a blog post isn't on the site",
                "open the pull request: merge it, or fix what stops it. Then see why Tin "
                "couldn't (blog_publish).",
            ),
            (
                "blog_not_in_sitemap",
                unlisted,
                "a new blog post is missing from the sitemap",
                "fix how the site builds its sitemap; Google finds the post later without it.",
            ),
        ):
            for project_id, items in found.items():
                client = items[0][0]["client"]
                fresh = [i for i in items if now - i[0]["slot"] <= BLOG_FORGET]
                problems.append(
                    Problem(
                        check,
                        str(project_id),
                        f"{client}: {title}" + (f" ({len(fresh)} posts)" if len(fresh) > 1 else ""),
                        _lines([line for _, line in fresh]),
                        fix,
                        clients=(client,),
                        urgent=check == "blog_not_live",
                        opens=any(now - row["slot"] <= BLOG_NEWS for row, _ in fresh),
                        stale=not fresh,
                    )
                )
        return problems

    async def _missing(self, run_id: UUID, url: str) -> str | None:
        """Why the post's page doesn't count as live, or None when it does."""

        if run_id in self.live:
            return None
        asked = self._asked.get(run_id)
        if asked is not None and time.monotonic() - asked[0] < PAGE_AGAIN_SECONDS:
            return asked[1] or None
        if self._reader is not None:
            reason = await self._read(self._reader, run_id, url)
        else:
            from tin_lite.blog_share import USER_AGENT
            from tin_lite.intel_fetch.http import PublicReader

            async with PublicReader(user_agent=USER_AGENT) as reader:
                reason = await self._read(reader, run_id, url)
        self._asked[run_id] = (time.monotonic(), reason or "")
        return reason

    async def _read(self, reader, run_id: UUID, url: str) -> str | None:
        try:
            page = await reader.get(url, retries=1)
        except Exception as exc:  # noqa: BLE001 - said on this post, so the others are still read
            return f"Tin couldn't read the page ({type(exc).__name__})"
        if page.status in REFUSED:
            return None  # Nothing to go on: asked again later, and never called missing.
        if page.status != 200:
            return f"the page answers {page.status}" if page.status else "the page doesn't answer"
        try:
            async with asyncio.timeout(SITEMAP_SECONDS):
                listed = await in_sitemap(reader, url)
        except Exception:  # noqa: BLE001 - one site's odd sitemap never stops the other clients' posts
            logger.warning("reading the sitemap for run %s failed", run_id, exc_info=True)
            listed = None
        self.live[run_id] = listed is not False
        return None


def _path(url: str) -> str | None:
    try:
        return urlsplit(url).path.rstrip("/")
    except ValueError:
        return None


def _read_sitemap(body: bytes, wanted: str | None) -> tuple[list[str] | None, bool]:
    """An index's sitemaps, or None for a plain sitemap and whether it lists the path."""

    from tin_lite.growth_report_evidence import sitemap_locs
    from tin_lite.intel_fetch.http import sitemap_body

    locs, is_index = sitemap_locs(sitemap_body(body))
    if not is_index:
        return None, any(_path(loc) == wanted for loc in locs)
    # The post's own section first, so a big site's index is rarely read whole. One more than
    # may be read, so that a longer index still counts as not read whole.
    ordered = sorted(dict.fromkeys(locs), key=lambda loc: "blog" not in loc and "post" not in loc)
    return ordered[: SITEMAPS_READ + 1], False


async def in_sitemap(reader, url: str) -> bool | None:
    """Whether the site's sitemap lists a page; None when no sitemap could be read whole."""

    wanted = _path(url)
    robots = await reader.get(urljoin(url, "/robots.txt"), retries=0)
    named = (
        re.findall(r"(?im)^[ \t]*+sitemap:[ \t]*+(\S+)", robots.body.decode("utf-8", "replace"))
        if robots.status == 200
        else []
    )
    queue = list(dict.fromkeys([*named[:5], urljoin(url, "/sitemap.xml")]))
    seen: set[str] = set()
    read = 0
    whole = True
    while queue:
        address = queue.pop(0)
        if address in seen:
            continue
        if len(seen) >= SITEMAPS_READ:
            return None
        seen.add(address)
        answer = await reader.get(address, retries=0, max_bytes=SITEMAP_BYTES)
        if answer.status != 200:
            whole = whole and answer.status == 404
            continue
        try:
            # In a thread: a big sitemap must not hold up everything else this process serves.
            children, found = await asyncio.to_thread(_read_sitemap, answer.body, wanted)
        except Exception:  # noqa: BLE001 - an unreadable sitemap proves nothing either way
            whole = False
            continue
        if found:
            return True
        if children is None:
            read += 1
        else:
            queue = children + queue
    return False if read and whole else None


# Daily briefs and weekly updates.

BRIEF_DUE = timedelta(hours=2)
WEEKLY_DUE = timedelta(hours=3)


async def briefs_unposted(db, settings, *, now: datetime | None = None) -> list[Problem]:
    """Daily briefs that didn't reach the client's channel two hours after their slot though the
    run didn't fail. A run told not to post (`post_brief` off) has nothing to miss. A post Slack
    refused is slack_refused's."""

    now = _now(now)
    rows = await db.pool.fetch(
        """SELECT * FROM (
               SELECT DISTINCT ON (r.project_id) r.id, c.name AS client, r.finished_at,
                      r.result_summary, r.status,
                      r.input->>'post_brief' IS DISTINCT FROM 'false' AS posts,
                      coalesce(r.scheduled_for, f.scheduled_for, r.created_at) AS slot,
                      EXISTS (SELECT 1 FROM intel_slack_posts s
                              WHERE s.post_key = 'brief:' || r.id AND s.created_at <= $1) AS posted
               FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id AND w.key = $2
               JOIN work_clients c ON c.project_id = r.project_id
               JOIN intel_projects i ON i.project_id = r.project_id
                   AND i.slack_channel_id IS NOT NULL
               LEFT JOIN workflow_runs f ON f.id = r.retry_of_run_id
               WHERE r.created_at BETWEEN $1::timestamptz - interval '3 days' AND $1
               ORDER BY r.project_id, r.created_at DESC) latest
           WHERE status IN ('running', 'pending', 'succeeded') AND posts AND NOT posted""",
        now,
        BRIEF,
    )
    problems = []
    for row in rows:
        if now - row["slot"] < BRIEF_DUE:
            continue
        done = row["finished_at"] is not None and row["finished_at"] <= now
        said = (
            f"Run {_short(row['id'])} finished without posting. {row['result_summary'] or ''}"
            if done
            else f"Run {_short(row['id'])} is still going."
        )
        problems.append(
            Problem(
                "brief_unposted",
                row["client"],
                f"{row['client']}: today's brief hasn't reached Slack",
                said.strip()[:400],
                "read the run's steps, fix the cause, then start intel.daily again for them.",
                clients=(row["client"],),
                urgent=True,
                opens=now - row["slot"] <= NEWS,
            )
        )
    return problems


async def weekly_updates(db, settings, *, now: datetime | None = None) -> list[Problem]:
    """Weekly updates that aren't in the client's channel three hours after they started: waiting
    in Decisions, or finished without posting. One set to post on its own is said to wait at
    once. Only a client's latest counts, and one that failed is runs_failed's."""

    now = _now(now)
    rows = await db.pool.fetch(
        """SELECT * FROM (
               SELECT DISTINCT ON (r.project_id) r.id, r.status, r.created_at, r.finished_at,
                      c.name AS client, r.input->>'posting' = 'automatic' AS automatic,
                      r.review_requested_at, d.explanation,
                      EXISTS (SELECT 1 FROM project_workflows s
                              WHERE s.project_id = r.project_id AND s.workflow_id = r.workflow_id
                                AND s.status = 'active' AND s.schedule IS NOT NULL) AS scheduled,
                      EXISTS (SELECT 1 FROM intel_slack_posts k
                              WHERE k.post_key = 'weekly:' || r.id || ':top'
                                AND k.created_at <= $1) AS posted
               FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id AND w.key = $2
               JOIN work_clients c ON c.project_id = r.project_id
               LEFT JOIN run_decisions d ON d.run_id = r.id AND d.status = 'pending'
               WHERE r.created_at BETWEEN $1::timestamptz - interval '14 days' AND $1
               ORDER BY r.project_id, r.created_at DESC) latest
           WHERE status IN ('needs_input', 'succeeded', 'running') AND NOT posted""",
        now,
        WEEKLY,
    )
    tz = zone(settings)
    problems = []
    for row in rows:
        waits = row["status"] == "needs_input"
        due = timedelta(0) if waits and row["automatic"] else WEEKLY_DUE
        if now - row["created_at"] < due:
            continue
        if waits:
            title = f"{row['client']}: the weekly update waits in Decisions"
            detail = (
                f"Since {when(row['review_requested_at'] or row['created_at'], tz)}. "
                # Why it held one that posts on its own; otherwise it only sums the update up.
                + (str(row["explanation"] or "") if row["automatic"] else "Nobody approved it.")
            )
            fix = "open the client's Decisions, fix update.md if it needs it, and approve."
        else:
            title = f"{row['client']}: the weekly update hasn't reached Slack"
            detail = f"Run {_short(row['id'])} " + (
                "finished without posting." if row["finished_at"] else "is still going."
            )
            fix = "read the run's steps, fix the cause, then start the weekly update again."
        problems.append(
            Problem(
                "weekly_unposted",
                row["client"],
                title,
                detail.strip()[:400],
                fix,
                clients=(row["client"],),
                # A client with no weekly schedule running gets one by hand, or is paused.
                level="post" if row["scheduled"] else "digest",
                urgent=bool(row["scheduled"]),
            )
        )
    return problems


# LinkedIn requests.

# Fewer waiting than this is the end of a list, not a line that stands still.
WAITING_LEAST = 5
# The longest wait between two requests is 40 minutes: a window fits at least this many.
SLOWEST = timedelta(minutes=30)


def _window(day: date, settings: Any, tz: ZoneInfo) -> tuple[datetime, datetime]:
    return (
        linkedin_requests._at(day, settings["start_minute"], tz),
        linkedin_requests._at(day, settings["end_minute"], tz),
    )


async def requests_unsent(db, settings, *, now: datetime | None = None) -> list[Problem]:
    """Members whose connection requests waited through a whole sending day and none went out, or
    under half of what the day allows on two days running."""

    now = _now(now)
    senders = await db.pool.fetch(
        """SELECT s.*, c.name AS client,
                  (SELECT (e.detail->>'target')::int FROM linkedin_sending_events e
                   WHERE e.member = s.member AND e.kind = 'target_changed' AND e.at <= $1
                     AND e.detail->>'target' ~ '^[0-9]+$'
                   ORDER BY e.at DESC LIMIT 1) AS target
           FROM linkedin_sending s JOIN work_clients c ON c.project_id = s.project_id
           JOIN projects p ON p.id = s.project_id AND p.deleted_at IS NULL
           WHERE s.enabled AND s.paused_reason IS NULL ORDER BY c.name, s.member""",
        now,
    )
    problems = []
    for sender in senders:
        async with db.pool.acquire() as conn:
            tz = ZoneInfo(await linkedin_requests.founder_timezone(conn, sender["project_id"]))
        day = now.astimezone(tz).date()
        if _window(day, sender, tz)[1] > now:
            day -= timedelta(days=1)
        subject = f"{_short(sender['project_id'])}:{sender['member']}"
        days = []
        for back in (0, 1):
            start, end = _window(day - timedelta(days=back), sender, tz)
            days.append(
                await db.pool.fetchrow(
                    """SELECT count(*) FILTER (WHERE q.attempted_at >= $3
                                               AND q.attempted_at < $4) AS sent,
                              count(*) FILTER (WHERE q.project_id = $1
                                  AND q.queued_at < $3
                                  AND coalesce(q.attempted_at, 'infinity') >= $4
                                  AND coalesce(q.settled_at, 'infinity') >= $4) AS waiting,
                              $5::timestamptz >= $3 OR EXISTS (
                                  SELECT 1 FROM linkedin_sending_events e
                                  WHERE e.member = $2 AND e.at >= $3 AND e.at < $4
                                    AND e.kind <> 'target_changed') AS changed
                       FROM linkedin_requests q WHERE q.member = $2""",
                    sender["project_id"],
                    sender["member"],
                    start,
                    end,
                    sender["updated_at"],
                )
            )
        today, before = days
        if today["changed"] and not today["sent"]:
            # Someone changed or paused sending that day, so none sent proves nothing.
            problems.append(Problem("requests_unsent", subject, "", "", opens=False))
            continue
        fits = (sender["end_minute"] - sender["start_minute"]) * 60 // SLOWEST.total_seconds()
        weekly = min(sender["target"] or sender["weekly_cap"], sender["weekly_cap"])
        allowed = int(min(sender["daily_cap"], math.ceil(weekly / 7), fits))
        slow = all(
            not d["changed"] and d["sent"] < allowed / 2 and d["waiting"] >= WAITING_LEAST
            for d in days
        )
        none = today["sent"] == 0 and today["waiting"] >= WAITING_LEAST
        if not none and not slow:
            continue
        from tin_lite.ops_watch import _member
        from tin_lite.ops_watch import _names as first_names

        found = await first_names(settings, {sender["member"]})
        who = found.get(sender["member"]) or _member(sender["member"])
        problems.append(
            Problem(
                "requests_unsent",
                subject,
                f"{sender['client']}: "
                + (
                    f"no LinkedIn requests went out for {who}"
                    if none
                    else f"LinkedIn requests go out too slowly for {who}"
                ),
                f"On {day:%b} {day.day} {today['sent']} went out of the {allowed} the day allows, "
                f"with {today['waiting']} still waiting. The day before: {before['sent']}.",
                "read the member's latest social.linkedin_requests run: whether one is running, "
                "and what it waits for.",
                clients=(sender["client"],),
                urgent=none,
            )
        )
    return problems


# Growth Channel Reports.

REPORT_DUE = timedelta(hours=1)
REPORT_PROMISE = timedelta(hours=6)
REPORT_FORGET = timedelta(days=3)


async def reports_unsent(db, settings, *, now: datetime | None = None) -> list[Problem]:
    """Growth Channel Reports someone asked for on the site and hasn't been sent within the
    hour, whatever the reason. A later one to the same address or site settles it."""

    now = _now(now)
    rows = await db.pool.fetch(
        """SELECT g.id, g.domain, g.status, g.reason, g.created_at FROM growth_reports g
           WHERE g.status <> 'sent' AND g.created_at BETWEEN $1::timestamptz - interval '7 days'
                                                         AND $1::timestamptz - $2::interval
             AND NOT EXISTS (SELECT 1 FROM growth_reports l
                             WHERE l.status = 'sent' AND l.created_at > g.created_at
                               AND (l.domain = g.domain OR l.email = g.email))
           ORDER BY g.created_at""",
        now,
        REPORT_DUE,
    )
    problems = []
    tz = zone(settings)
    for row in rows:
        age = now - row["created_at"]
        problems.append(
            Problem(
                "report_unsent",
                str(row["id"]),
                f"The growth report for {row['domain']} wasn't sent",
                f"Asked for {when(row['created_at'], tz)}. It is {row['status']}: "
                f"{str(row['reason'] or 'no reason kept')[:200]}",
                "open the site: if it loads, start the report again. The form promises it "
                "within 12 hours.",
                # Skipped: Tin couldn't read the site, which is often the address's fault.
                level="digest" if row["status"] == "skipped" else "post",
                urgent=row["status"] != "skipped" and age <= timedelta(hours=12),
                opens=age <= NEWS,
                stale=age > REPORT_FORGET,
            )
        )
    return problems


# Workers on another machine, and the indexing requests that wait for one.

WORKER_SILENT = timedelta(minutes=15)
SIGNED_OUT = timedelta(hours=1)
INDEXING_WAITS = timedelta(hours=24)
# search_indexing gives a request up after this long.
INDEXING_EXPIRES = timedelta(days=7)
INDEXING_LATE = timedelta(days=5)


async def workers(db, settings, *, now: datetime | None = None) -> list[Problem]:
    """The machines that ask Google to index pages and read Bing and ChatGPT: signed out for an
    hour, or not heard from. And indexing requests that wait although theirs works."""

    now = _now(now)
    waiting = await db.pool.fetch(
        """SELECT coalesce(c.name, p.name) AS client, count(*) AS requests,
                  min(s.created_at) AS oldest
           FROM search_indexing_requests s JOIN projects p ON p.id = s.project_id
           LEFT JOIN work_clients c ON c.project_id = s.project_id
           WHERE s.status <> 'done' GROUP BY 1 ORDER BY 2 DESC"""
    )
    total = sum(row["requests"] for row in waiting)
    oldest = min((row["oldest"] for row in waiting), default=None)
    tz = zone(settings)
    line = ""
    if total:
        line = (
            f"{total} pages wait to be indexed ("
            + ", ".join(f"{row['client']} {row['requests']}" for row in waiting)
            + f"). The first is given up {when(oldest + INDEXING_EXPIRES, tz)}."
        )
    late = oldest is not None and now - oldest > INDEXING_LATE
    names = {
        "google": "Google Search Console",
        "bing": "Bing Webmaster Tools",
        "chatgpt": "ChatGPT",
    }
    rows = await db.pool.fetch(
        """SELECT 'google' AS source, seen_at, signed_in FROM search_indexing_worker
           UNION ALL SELECT source, seen_at, signed_in FROM console_workers ORDER BY source"""
    )
    problems = []
    google_down = False
    for row in rows:
        silent = now - row["seen_at"] > WORKER_SILENT
        if not silent and row["signed_in"]:
            continue
        name = names.get(row["source"], row["source"])
        google = row["source"] == "google"
        google_down = google_down or google
        problems.append(
            Problem(
                "worker_down",
                f"{row['source']}:{'silent' if silent else 'signed_out'}",
                f"The {name} worker {'stopped answering' if silent else 'is signed out'}",
                (f"Last heard from {when(row['seen_at'], tz)}. " if silent else "")
                + (line if google else ""),
                "check the worker's service on its machine."
                if silent
                else f"sign in to {name} in the worker's Chrome.",
                clients=tuple(r["client"] for r in waiting) if google else (),
                urgent=google and late,
                hold=timedelta(0) if silent else SIGNED_OUT,
            )
        )
    if oldest is not None and now - oldest > INDEXING_WAITS and not google_down:
        problems.append(
            Problem(
                "indexing_waits",
                "google",
                "Pages have waited over a day to be indexed",
                line,
                "read the oldest request's detail (get_indexing_requests): Google's daily limit "
                "passes on its own, anything else doesn't.",
                clients=tuple(row["client"] for row in waiting),
                urgent=late,
            )
        )
    return problems


# Model providers.

REFUSALS = 10
# At a spending cap a call still gets through now and then.
WORKS_AGAIN = 3


async def providers_refusing(db, settings, *, now: datetime | None = None) -> list[Problem]:
    """A kind of model call that failed ten times in an hour, by the provider's answer. It ends
    once three calls went through since the last failure, or after a day without one."""

    now = _now(now)
    calls = await db.pool.fetch(
        """SELECT f.*, (SELECT count(*) FROM model_call_logs k
                        WHERE k.route = f.route AND k.error IS NULL
                          AND k.created_at > f.last AND k.created_at <= $1) AS worked
           FROM (SELECT l.route, l.error, count(*) AS calls, max(l.created_at) AS last,
                        count(*) FILTER (WHERE l.created_at > $1::timestamptz - interval '1 hour')
                            AS lately, array_agg(DISTINCT p.name) AS projects
                 FROM model_call_logs l JOIN projects p ON p.id = l.project_id
                 WHERE l.created_at BETWEEN $1::timestamptz - interval '24 hours' AND $1
                   AND l.error IS NOT NULL
                 GROUP BY l.route, l.error HAVING count(*) >= $2) f
           ORDER BY f.calls DESC""",
        now,
        REFUSALS,
    )
    problems = []
    for row in calls:
        if row["lately"] < REFUSALS and row["worked"] >= WORKS_AGAIN:
            continue
        problems.append(
            Problem(
                "provider_refusing",
                f"{row['route']}:{row['error']}",
                f"Model calls for {row['route']} keep failing",
                f"{row['calls']} failed in the last 24 hours: {row['error']}. What they rate or "
                "write is missing until this ends.",
                "429 is a spending cap or quota: check the provider's console. 401 or 403 is the "
                "key; 404 is a model they retired. Then run the work again.",
                clients=tuple(row["projects"]),
                urgent=True,
                opens=row["lately"] >= REFUSALS,
            )
        )
    return problems


# Sources of the daily briefs.

SOURCES = {
    "reddit": "Reddit",
    "hn": "Hacker News",
    "google_news": "Google News",
    "x_list": "X",
    "rss": "News feeds",
}
USUAL_LEAST = 10
USUAL_DAYS = 3
# Trade press stops over a holiday: feeds that load with nothing new are quiet, not broken, this
# long. Past it, something may be frozen.
FEEDS_LULL = timedelta(days=7)


async def sources_quiet(db, settings, *, now: datetime | None = None) -> list[Problem]:
    """Kinds of source that gave a client's latest brief nothing though they usually give ten
    items or more. What is usual comes from the days that had any, so a source that stays broken
    doesn't become the new normal. News feeds that load and have nothing new get a week."""

    now = _now(now)
    rows = await db.pool.fetch(
        """SELECT DISTINCT ON (f.project_id, f.day) c.name AS client, f.day, f.created_at,
                  f.source_status
           FROM intel_fetches f JOIN work_clients c ON c.project_id = f.project_id
           WHERE f.scope = 'client' AND f.source_status IS NOT NULL
             AND f.created_at BETWEEN $1::timestamptz - interval '30 days' AND $1
           ORDER BY f.project_id, f.day DESC, f.created_at DESC""",
        now,
    )
    history: dict[str, list[Any]] = defaultdict(list)
    for row in rows:
        history[row["client"]].append(row)
    quiet: dict[str, list[tuple[str, date, str]]] = defaultdict(list)
    opens: dict[str, bool] = defaultdict(bool)
    for client, fetches in history.items():
        if now - fetches[0]["created_at"] > timedelta(days=3):
            continue  # Their briefs stopped, which is another check's to say.
        days = []
        for fetch in fetches:
            totals: Counter[str] = Counter()
            errors: dict[str, Counter[str]] = defaultdict(Counter)
            feeds = loaded = 0
            for source in _document(fetch["source_status"]) or []:
                if isinstance(source, dict) and source.get("method") in SOURCES:
                    method = source["method"]
                    totals[method] += int(source.get("items_in_window") or 0)
                    if method == "rss":
                        feeds += 1
                        loaded += not source.get("error") and bool(source.get("items_seen"))
                    if source.get("error"):
                        errors[method][" ".join(str(source["error"]).split())[:120]] += 1
                    elif source.get("status") == "skipped":
                        errors[method]["Tin skipped it"] += 1
            days.append((fetch["day"], totals, errors, loaded * 2 > feeds))
        today, latest, errors, feeds_load = days[0]
        for method in latest:
            if latest[method]:
                continue
            usual = [totals[method] for _, totals, *_ in days[1:] if totals[method]][:7]
            if len(usual) < USUAL_DAYS or median(usual) < USUAL_LEAST:
                continue
            last = next(day for day, totals, *_ in days if totals[method])
            if method == "rss" and feeds_load:
                if today - last <= FEEDS_LULL:
                    continue
                reason = "Most feeds load but have nothing new"
            else:
                why = errors[method].most_common(1)
                reason = why[0][0] if why else "it answers with nothing"
            quiet[method].append((client, last, reason))
            opens[method] = True
    problems = []
    for method, items in quiet.items():
        name = SOURCES[method]
        since = min(last for _, last, _ in items)
        why = Counter(reason for _, _, reason in items).most_common(1)[0][0]
        problems.append(
            Problem(
                "source_quiet",
                method,
                f"{name} gives the daily briefs nothing",
                f"Nothing in the latest brief of {len(items)} "
                f"{'client' if len(items) == 1 else 'clients'}; last items {since:%b} {since.day}. "
                f"{why}",
                "read the fetcher's errors on the run (intel_fetches.source_status), then fix the "
                "source or its fetcher (intel_fetch/).",
                clients=tuple(client for client, _, _ in items),
                # X's own alert (x_reader) says it first and says what to do. One client's
                # usually is one site refusing for a day.
                level="digest" if method == "x_list" or len(items) == 1 else "post",
            )
        )
    return problems


CHECKS = (
    runs_failed,
    schedules,
    BlogPosts(),
    briefs_unposted,
    weekly_updates,
    requests_unsent,
    reports_unsent,
    workers,
    providers_refusing,
    sources_quiet,
)
