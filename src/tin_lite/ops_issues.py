"""One problem, one issue: what ops_watch's checks see, kept until it passes (docs/ops-alerts.md).

A check returns the problems it sees now. `reconcile` turns them into rows of `ops_issues`: a new
problem opens an issue, one that lasts keeps its issue, and one whose check ran and no longer
sees it closes. `publish` keeps one Slack message per issue: posted when it opens, edited when
what it says changes, and turned into "Fixed after 3 h" when it closes. Nothing is posted again
because a day went by; the morning digest (ops_digest) lists what is still open.

A problem back within REOPEN_WITHIN keeps its number. Back within FLAP_WITHIN it keeps its Slack
message too, so a source that comes and goes doesn't fill the channel.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from tin_lite import intel_slack
from tin_lite.integrations import IntegrationDeliveryRefusedError

logger = logging.getLogger(__name__)

REOPEN_WITHIN = timedelta(days=7)
FLAP_WITHIN = timedelta(hours=2)
# Passes without the problem before it counts as gone: one odd answer closes nothing.
CLEAN_SWEEPS = 2
# A message whose words changed is edited at most this often, except when its state changed.
EDIT_EVERY = timedelta(minutes=30)
# Edits are for messages people may still look at.
EDIT_WITHIN = timedelta(days=30)
# New messages a pass may post, urgent first; the rest go out on the next passes.
POSTS_A_PASS = 10
DETAIL_KEPT = 2000
DETAIL_SHOWN = 700
CLIENTS_SHOWN = 12
SNOOZE_MOST = timedelta(days=90)
# Any number, the same in every process: one pass writes issues at a time.
LOCK = 7_330_133


@dataclass(frozen=True)
class Problem:
    """What a check sees wrong now. `check` and `subject` together name it for as long as it
    lasts, so neither holds a date or a count."""

    check: str
    subject: str
    title: str
    detail: str
    fix: str = ""
    clients: tuple[str, ...] = field(default=())
    level: str = "post"
    urgent: bool = False
    # Something that happened once. Its issue closes without a word when its check stops
    # reporting it.
    event: bool = False
    # Still true, but too old to be news: it keeps an open issue open and never opens one. With
    # an empty title the check couldn't tell this time, and the issue stays as it reads.
    opens: bool = True
    # No longer worth an open issue, though nothing shows it was fixed.
    stale: bool = False
    # How long it has to last before anyone is told.
    hold: timedelta = timedelta(0)

    @property
    def key(self) -> str:
        return f"{self.check}:{self.subject}"[:200]


def zone(settings: Any) -> ZoneInfo:
    return ZoneInfo(getattr(settings, "ops_timezone", None) or "Europe/Istanbul")


def when(at: datetime, tz: ZoneInfo) -> str:
    local = at.astimezone(tz)
    return f"{local:%b} {local.day}, {local:%H:%M}"


def lasted(delta: timedelta) -> str:
    minutes = max(int(delta.total_seconds() // 60), 1)
    if minutes < 90:
        return f"{minutes} min"
    hours = round(minutes / 60)
    return f"{hours} h" if hours < 48 else f"{round(hours / 24)} days"


# Keeping the issues.


async def reconcile(
    db, seen: dict[str, list[Problem]], *, now: datetime, known: Iterable[str] = ()
) -> None:
    """`seen` holds what each check that ran reports, by the check's name; one that crashed is
    left out, and its issues stay as they are. `known` names every check there is, so an issue
    whose check was removed closes."""

    async with db.pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock($1)", LOCK)
        live = {
            row["key"]: row
            for row in await conn.fetch("SELECT * FROM ops_issues WHERE state <> 'resolved'")
        }
        found: dict[str, tuple[str, Problem]] = {}
        for source, problems in seen.items():
            for problem in problems:
                found.setdefault(problem.key, (source, problem))
        for key, (source, problem) in found.items():
            row = live.get(key)
            if problem.stale:
                if row is not None:
                    await _close(conn, row, now, "quiet")
            elif row is not None:
                await _still(conn, row, source, problem, now)
            elif problem.opens:
                await _start(conn, source, problem, now)
        known = set(known) | set(seen)
        for key, row in live.items():
            if key in found:
                continue
            if row["source"] in seen:
                await _absent(conn, row, now)
            elif row["source"] not in known:
                await _close(conn, row, now, "quiet")


def _values(source: str, problem: Problem) -> tuple:
    return (
        source,
        problem.title[:300],
        problem.detail[:DETAIL_KEPT],
        problem.fix[:DETAIL_KEPT],
        list(problem.clients),
        problem.level,
        problem.urgent,
        problem.event,
    )


async def _start(conn, source: str, problem: Problem, now: datetime) -> None:
    # One that has to last first starts over with a new number: until then it isn't an issue.
    before = None
    if not problem.hold:
        before = await conn.fetchrow(
            """SELECT * FROM ops_issues WHERE key = $1 AND state = 'resolved' AND resolved_at > $2
               ORDER BY resolved_at DESC LIMIT 1""",
            problem.key,
            now - REOPEN_WITHIN,
        )
    if before is None:
        number = await conn.fetchval(
            """INSERT INTO ops_issues (key, source, title, detail, fix, clients, level, urgent,
                   event, state, first_seen_at, last_seen_at)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 'watching', $10, $10)
               RETURNING number""",
            problem.key,
            *_values(source, problem),
            now,
        )
    else:
        number = before["number"]
        await conn.execute(
            """UPDATE ops_issues SET source = $2, title = $3, detail = $4, fix = $5, clients = $6,
                   level = $7, urgent = $8, event = $9, state = 'watching', resolved_at = NULL,
                   resolution = NULL, clean_sweeps = 0, first_seen_at = $10, last_seen_at = $10
               WHERE number = $1""",
            number,
            *_values(source, problem),
            now,
        )
    if not problem.hold:
        await _open(conn, number, before["resolved_at"] if before else None, now)


async def _open(conn, number: int, gone_at: datetime | None, now: datetime) -> None:
    """Open an issue. One that was gone longer than a flap gets a new Slack message."""

    fresh = gone_at is None or now - gone_at > FLAP_WITHIN
    await conn.execute(
        """UPDATE ops_issues SET state = 'open', opened_at = $2, openings = openings + 1,
               posted_at = CASE WHEN $3 THEN NULL ELSE posted_at END,
               message_ts = CASE WHEN $3 THEN NULL ELSE message_ts END,
               shown_sha256 = CASE WHEN $3 THEN NULL ELSE shown_sha256 END
           WHERE number = $1""",
        number,
        now,
        fresh,
    )


async def _still(conn, row, source: str, problem: Problem, now: datetime) -> None:
    if not problem.title:
        await conn.execute(
            "UPDATE ops_issues SET last_seen_at = $2, clean_sweeps = 0 WHERE number = $1",
            row["number"],
            now,
        )
        return
    await conn.execute(
        """UPDATE ops_issues SET source = $2, title = $3, detail = $4, fix = $5, clients = $6,
               level = $7, urgent = $8, event = $9, last_seen_at = $10, clean_sweeps = 0
           WHERE number = $1""",
        row["number"],
        *_values(source, problem),
        now,
    )
    if row["state"] == "watching" and now - row["first_seen_at"] >= problem.hold:
        await _open(conn, row["number"], None, now)


async def _absent(conn, row, now: datetime) -> None:
    if row["state"] == "watching":
        await _forget(conn, row)
        return
    if row["clean_sweeps"] + 1 >= CLEAN_SWEEPS:
        await _close(conn, row, now, "quiet" if row["event"] else "fixed")
    else:
        await conn.execute(
            "UPDATE ops_issues SET clean_sweeps = clean_sweeps + 1 WHERE number = $1",
            row["number"],
        )


async def _forget(conn, row) -> None:
    """Drop one that never lasted long enough to be an issue: nobody was told of it."""

    await conn.execute("DELETE FROM ops_issues WHERE number = $1", row["number"])


async def _close(conn, row, now: datetime, resolution: str) -> None:
    if row["state"] == "watching":
        await _forget(conn, row)
        return
    await conn.execute(
        """UPDATE ops_issues SET state = 'resolved', resolved_at = $2, resolution = $3
           WHERE number = $1""",
        row["number"],
        now,
        resolution,
    )


# The Slack message.


def message(issue: Any, *, tz: ZoneInfo, now: datetime) -> dict:
    """An issue as its one Slack message, whatever its state. It holds nothing that changes on
    its own, such as how long it has been open, or it would be edited all day."""

    title = issue["title"]
    if issue["state"] == "resolved" and not issue["event"]:
        after = lasted(issue["resolved_at"] - issue["opened_at"])
        title = (
            f"Fixed after {after}: {title}"
            if issue["resolution"] == "fixed"
            else f"Closed, not seen again: {title}"
        )
    elif issue["urgent"]:
        title = f"Urgent: {title}"
    detail = intel_slack.cut(issue["detail"], DETAIL_SHOWN)
    blocks = [
        intel_slack.section(f"*{intel_slack.escape(title)}*\n{intel_slack.escape(detail)}"),
    ]
    clients = list(issue["clients"])
    if len(clients) > 1:
        shown = ", ".join(clients[:CLIENTS_SHOWN])
        more = f" and {len(clients) - CLIENTS_SHOWN} more" if len(clients) > CLIENTS_SHOWN else ""
        blocks.append(intel_slack.section(intel_slack.escape(f"Clients: {shown}{more}")))
    if issue["fix"] and issue["state"] != "resolved":
        blocks.append(intel_slack.context("To fix: " + intel_slack.escape(issue["fix"])))
    foot = [f"Issue {issue['number']}", f"since {when(issue['opened_at'], tz)}"]
    if issue["openings"] > 1:
        foot.append(f"opened {issue['openings']} times")
    if issue["snoozed_until"] and issue["snoozed_until"] > now and issue["state"] == "open":
        foot.append(f"snoozed until {when(issue['snoozed_until'], tz)}: {issue['snooze_reason']}")
    blocks.append(intel_slack.context(intel_slack.escape(" · ".join(foot))))
    text = intel_slack.cut(f"{title}: {issue['detail']}", intel_slack.TEXT_LIMIT)
    return {"text": intel_slack.plain(text), "blocks": blocks}


def _sha(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def message_key(issue: Any, now: datetime) -> str:
    """One message per opening, in every process. The day lets a message Slack kept refusing be
    tried again after intel_slack gives up on its key; one that may be in the channel isn't."""

    return f"ops:issue:{issue['number']}:{issue['openings']}:{now.astimezone(UTC):%Y-%m-%d}"


async def publish(db, slack, *, target, tz: ZoneInfo, now: datetime) -> dict[int, str]:
    """Post the issues nobody was told about and edit the messages that say something old.
    `target(check)` is the poster's project and the channel. Returns each number's outcome."""

    outcomes: dict[int, str] = {}
    fresh = await db.pool.fetch(
        """SELECT * FROM ops_issues
           WHERE state = 'open' AND level = 'post' AND posted_at IS NULL
             AND (snoozed_until IS NULL OR snoozed_until <= $1)
           ORDER BY urgent DESC, opened_at, number LIMIT $2""",
        now,
        POSTS_A_PASS,
    )
    for issue in fresh:
        poster, channel = target(issue["key"].split(":", 1)[0])
        body = message(issue, tz=tz, now=now)
        key = message_key(issue, now)
        try:
            outcome = await intel_slack.send(
                db,
                slack,
                poster_project_id=poster,
                project_id=None,
                key=key,
                channel_id=channel,
                body=body,
            )
            if outcome == "already":
                # Another process sent it or is sending it, or Slack refused it all morning.
                recorded = await db.pool.fetchval(
                    "SELECT status FROM intel_slack_posts WHERE post_key = $1 AND channel_id = $2",
                    key,
                    channel,
                )
                outcome = recorded if recorded in ("failed", "sending") else "already"
            if outcome not in ("failed", "sending"):
                ts = await intel_slack.message_ts(db, key=key, channel_id=channel)
                await db.pool.execute(
                    """UPDATE ops_issues SET posted_at = $2, channel_id = $3, message_ts = $4,
                           shown_sha256 = $5, shown_at = $2 WHERE number = $1""",
                    issue["number"],
                    now,
                    channel,
                    ts,
                    _sha(body),
                )
        except Exception:  # noqa: BLE001 - one alert never stops the next
            logger.exception("Ops issue %s could not be posted.", issue["number"])
            outcome = "failed"
        outcomes[issue["number"]] = outcome
        logger.warning("ops issue %s (%s): %s", issue["number"], outcome, issue["title"])
    shown = await db.pool.fetch(
        """SELECT * FROM ops_issues WHERE message_ts IS NOT NULL AND posted_at > $1
             AND (state = 'open' OR (state = 'resolved' AND NOT event))
           ORDER BY number""",
        now - EDIT_WITHIN,
    )
    for issue in shown:
        body = message(issue, tz=tz, now=now)
        sha = _sha(body)
        recent = issue["shown_at"] is not None and now - issue["shown_at"] < EDIT_EVERY
        if sha == issue["shown_sha256"] or (recent and issue["state"] == "open"):
            continue
        poster, _ = target(issue["key"].split(":", 1)[0])
        try:
            await slack.update(
                poster,
                channel_id=issue["channel_id"],
                ts=issue["message_ts"],
                text=body["text"],
                blocks=body["blocks"],
            )
        except IntegrationDeliveryRefusedError as exc:
            # Someone deleted the message, or it can't be edited: the same edit won't work later.
            logger.warning("Ops issue %s could not be edited: %s", issue["number"], exc)
        except Exception as exc:  # noqa: BLE001 - tried again on a later pass
            logger.warning(
                "Ops issue %s could not be edited: %s", issue["number"], type(exc).__name__
            )
            sha = issue["shown_sha256"]
        else:
            outcomes.setdefault(issue["number"], "edited")
        await db.pool.execute(
            "UPDATE ops_issues SET shown_sha256 = $2, shown_at = $3 WHERE number = $1",
            issue["number"],
            sha,
            now,
        )
    return outcomes


# Reading and snoozing, for the team's agents (ops_mcp).


async def listed(db, *, state: str = "open", limit: int = 100) -> list[Any]:
    return await db.pool.fetch(
        """SELECT * FROM ops_issues
           WHERE CASE $1 WHEN 'open' THEN state = 'open'
                         WHEN 'resolved' THEN state = 'resolved' AND opened_at IS NOT NULL
                         ELSE opened_at IS NOT NULL END
           ORDER BY state = 'resolved', level = 'digest', urgent DESC,
                    CASE WHEN state = 'resolved' THEN resolved_at END DESC, opened_at, number
           LIMIT $2""",
        state,
        limit,
    )


async def one(db, number: int) -> Any:
    return await db.pool.fetchrow(
        "SELECT * FROM ops_issues WHERE number = $1 AND opened_at IS NOT NULL", number
    )


async def snooze(db, number: int, *, until: datetime | None, reason: str | None) -> Any:
    """Keep an open issue out of Slack until a date, or wake it with `until` None. Returns the
    issue, or None when it isn't open."""

    return await db.pool.fetchrow(
        """UPDATE ops_issues SET snoozed_until = $2, snooze_reason = $3
           WHERE number = $1 AND state = 'open' RETURNING *""",
        number,
        until,
        reason,
    )


# The watcher's own pulse.

SWEEP_LATE = timedelta(minutes=20)
SLACK_LATE = timedelta(minutes=15)
DIGEST_HOUR = 9
DIGEST_LATE = timedelta(minutes=30)


async def beat(db, *, now: datetime, posted: Iterable[str] = ()) -> None:
    """A pass finished. `posted` holds the outcomes of what it tried to post: Slack counts as
    refusing from the first refusal until something gets through."""

    outcomes = set(posted)
    through = bool(outcomes & {"sent", "already", "edited"})
    await db.pool.execute(
        """UPDATE ops_watch_state SET swept_at = $1,
               slack_failing_since = CASE WHEN $2 THEN NULL
                   WHEN $3 THEN coalesce(slack_failing_since, $1)
                   ELSE slack_failing_since END
           WHERE id""",
        now,
        through,
        "failed" in outcomes,
    )


async def pulse(db, settings, *, now: datetime) -> str:
    """ok, or what is wrong with the watcher itself: late (no pass lately), slack (its posts
    don't arrive) or digest (this morning's is missing)."""

    row = await db.pool.fetchrow("SELECT * FROM ops_watch_state")
    if row is None or row["swept_at"] is None or now - row["swept_at"] > SWEEP_LATE:
        return "late"
    if row["slack_failing_since"] and now - row["slack_failing_since"] > SLACK_LATE:
        return "slack"
    local = now.astimezone(zone(settings))
    due = local.replace(hour=DIGEST_HOUR, minute=0, second=0, microsecond=0) + DIGEST_LATE
    if local >= due and row["digest_day"] != local.date():
        return "digest"
    return "ok"


def target(settings, check: str | None = None) -> tuple[UUID, str] | None:
    """Tin's Slack and the channel a check posts to; None when alerts are off, which the ops
    channel alone decides."""
    poster = getattr(settings, "intel_host_project_id", None)
    channel = getattr(settings, "ops_slack_channel", None)
    if poster is None or not channel:
        return None
    if check == "linkedin_dropped":
        channel = getattr(settings, "linkedin_drops_slack_channel", None) or channel
    return poster, channel
