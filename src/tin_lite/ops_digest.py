"""The ops channel's morning message (docs/ops-alerts.md): what clients got in the last day, what
is still open and what ended. It goes out every morning at nine, on quiet days too, so a missing
one is a sign in itself (/healthz/ops)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from tin_lite import intel_slack, ops_issues, outreach_numbers
from tin_lite.ops_checks import BLOG, BRIEF, WEEKLY

DAY = timedelta(days=1)
LISTED = 15


async def results(db, *, now: datetime, live: Collection[UUID] = ()) -> list[str]:
    """One line per managed client: its blog post, brief and weekly update of the last day,
    LinkedIn requests sent, and how many of its other scheduled runs finished. `live` holds the
    blog runs whose page answered."""

    runs = await db.pool.fetch(
        """SELECT DISTINCT ON (r.id) c.name AS client, w.key, coalesce(t.id, r.id) AS id,
                  coalesce(t.status, r.status) AS status, r.input->>'delivery' AS delivery,
                  m.result->>'status' AS merge,
                  EXISTS (SELECT 1 FROM intel_slack_posts s WHERE s.status IN ('sent', 'unknown')
                          AND s.post_key IN ('brief:' || coalesce(t.id, r.id),
                                             'weekly:' || coalesce(t.id, r.id) || ':top'))
                      AS posted
           FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id
           JOIN work_clients c ON c.project_id = r.project_id
           LEFT JOIN workflow_runs t ON t.retry_of_run_id = r.id
           LEFT JOIN effect_receipts m
               ON m.execution_key = 'blog-post:' || coalesce(t.id, r.id) || ':merge'
           WHERE r.scheduled_for > $1::timestamptz - interval '24 hours' AND r.scheduled_for <= $1
           ORDER BY r.id, t.created_at DESC""",
        now,
    )
    clients = await db.pool.fetch(
        "SELECT project_id, name FROM work_clients ORDER BY position, slug"
    )
    sent = {}
    async with db.pool.acquire() as conn:
        for row in clients:
            reached = await outreach_numbers.contacts(conn, row["project_id"])
            sent[row["name"]] = outreach_numbers.period(reached, [], now - DAY, now)["sent"]
    mine: dict[str, list[Any]] = defaultdict(list)
    for run in runs:
        mine[run["client"]].append(run)
    lines, idle = [], []
    for client in (row["name"] for row in clients):
        words, other = [], []
        for run in mine[client]:
            if run["key"] == BLOG:
                words.append(_blog(run, live))
            elif run["key"] in (BRIEF, WEEKLY):
                name = "brief" if run["key"] == BRIEF else "weekly update"
                words.append(f"{name} {_posted(run)}")
            else:
                other.append(run)
        if sent.get(client):
            words.append(f"{sent[client]} LinkedIn requests sent")
        if other:
            done = sum(run["status"] == "succeeded" for run in other)
            noun = "run" if len(other) == 1 else "runs"
            words.append(f"{done} of {len(other)} other {noun} finished")
        if words:
            lines.append(f"{client}: {', '.join(words)}")
        else:
            idle.append(client)
    if idle:
        lines.append(f"Nothing scheduled: {', '.join(idle)}")
    return lines


def _blog(run: Any, live: Collection[UUID]) -> str:
    if run["status"] == "failed":
        return "blog post failed"
    if run["status"] != "succeeded":
        return "blog post still being written"
    if run["delivery"] != "main":
        return "blog post waits in its pull request"
    if run["id"] in live or run["merge"] == "merged":
        return "blog post published"
    return "blog post NOT published"


def _posted(run: Any) -> str:
    if run["posted"]:
        return "posted"
    return {
        "failed": "failed",
        "needs_input": "waits in Decisions",
        "succeeded": "NOT posted",
    }.get(run["status"], "still being written")


async def recovered(db, *, now: datetime) -> int:
    """Failed runs of the last day whose automatic retry went through, so no issue was made."""

    return await db.pool.fetchval(
        """SELECT count(DISTINCT f.id) FROM workflow_runs r
           JOIN workflow_runs f ON f.id = r.retry_of_run_id
           WHERE r.status = 'succeeded' AND r.finished_at > $1::timestamptz - interval '24 hours'
             AND r.finished_at <= $1 AND r.start_idempotency_key LIKE 'auto-retry:%'""",
        now,
    )


async def build(db, *, tz: ZoneInfo, now: datetime, live: Collection[UUID] = ()) -> dict:
    still = await ops_issues.listed(db, state="open", limit=500)
    awake = [i for i in still if not (i["snoozed_until"] and i["snoozed_until"] > now)]
    asleep = [i for i in still if i["snoozed_until"] and i["snoozed_until"] > now]
    main = [i for i in awake if i["level"] == "post" and not i["event"]]
    minor = [i for i in awake if i["level"] == "digest"]
    fixed = [
        i
        for i in await ops_issues.listed(db, state="resolved", limit=200)
        if i["resolution"] == "fixed" and i["level"] == "post" and now - i["resolved_at"] <= DAY
    ]
    local = now.astimezone(tz)
    count = f"{len(main)} open" if main else "nothing open"
    title = f"Tin on {local:%A} {local.day} {local:%B}: {count}"

    def line(issue: Any) -> str:
        words = f"{issue['number']}. {'Urgent: ' if issue['urgent'] else ''}{issue['title']}"
        link = f", {ops_issues.lasted(now - issue['opened_at'])}"
        return "• " + intel_slack.escape(intel_slack.cut(words, 180) + link)

    def listed(head: str, issues: list[Any], limit: int = LISTED) -> None:
        if not issues:
            return
        lines = [line(issue) for issue in issues[:limit]]
        if len(issues) > limit:
            lines.append(f"and {len(issues) - limit} more (list_ops_issues)")
        blocks.append(intel_slack.section(f"*{head}*\n" + "\n".join(lines)))

    blocks = [intel_slack.header(title)]
    got = await results(db, now=now, live=live)
    if got:
        blocks.append(
            intel_slack.section(
                "*What clients got in the last day*\n"
                + "\n".join("• " + intel_slack.escape(text) for text in got)
            )
        )
    listed("Still open", main)
    listed("Smaller, only listed here", minor, 10)
    if fixed:
        lines = [
            "• "
            + intel_slack.escape(
                f"{i['number']}. {intel_slack.cut(i['title'], 180)}, after "
                f"{ops_issues.lasted(i['resolved_at'] - i['opened_at'])}"
            )
            for i in fixed[:LISTED]
        ]
        blocks.append(intel_slack.section("*Ended in the last day*\n" + "\n".join(lines)))
    foot = []
    retried = await recovered(db, now=now)
    if retried:
        foot.append(f"{retried} failed runs went through on their automatic retry")
    if asleep:
        foot.append(
            "Snoozed: "
            + ", ".join(
                f"{i['number']} until {ops_issues.when(i['snoozed_until'], tz)}" for i in asleep[:8]
            )
        )
    if foot:
        blocks.append(intel_slack.context(intel_slack.escape(". ".join(foot) + ".")))
    return {"text": intel_slack.plain(title), "blocks": blocks}


async def post_due(
    db, slack, settings, *, now: datetime, live: Collection[UUID] = ()
) -> str | None:
    """Send this morning's digest once it is nine o'clock. None when it isn't due or is sent."""

    tz = ops_issues.zone(settings)
    local = now.astimezone(tz)
    if local.hour < ops_issues.DIGEST_HOUR:
        return None
    day = local.date()
    if await db.pool.fetchval("SELECT digest_day = $1 FROM ops_watch_state", day):
        return None
    poster, channel = ops_issues.target(settings)
    outcome = await intel_slack.send(
        db,
        slack,
        poster_project_id=poster,
        project_id=None,
        key=f"ops:digest:{day.isoformat()}",
        channel_id=channel,
        body=await build(db, tz=tz, now=now, live=live),
    )
    if outcome == "already":
        outcome = await db.pool.fetchval(
            "SELECT status FROM intel_slack_posts WHERE post_key = $1 AND channel_id = $2",
            f"ops:digest:{day.isoformat()}",
            channel,
        )
    if outcome in ("sent", "unknown"):
        await db.pool.execute("UPDATE ops_watch_state SET digest_day = $1 WHERE id", day)
    return outcome
