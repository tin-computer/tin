"""The "post needs your merge" message in a managed client's main channel.

While `blog_waiting` is on for a project (main_channel), a blog post that ends as an open pull
request gets no "Blog ready for review" note in the daily brief channel. Tin keeps it here
instead (`waiting_blog_posts`), and at most once a week one message names every post that still
waits, with buttons for the newest. A post that still waits the next week is named again.

Before it posts, Tin asks GitHub about each kept post. The merge Tin recorded
(blog_publish.merge_result) isn't enough: it covers only the merges Tin made, and these posts
wait for a person's. A merged post is dropped, and so is one whose pull request was closed.
A post GitHub can't tell us about now stays kept but isn't named, so nobody is asked to merge
a post that is already live.

The message goes on a weekday from 9:00 in the project's time zone (daily_clock), because it
tags a person. A merged post never comes here: its own note or the daily post carries it.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from tin_lite import blog_publish, daily_clock, intel_slack, main_channel, rb2b_slack

logger = logging.getLogger(__name__)
# Titles listed before "and N more".
LISTED = 5
TITLE, SUMMARY = 150, 300


def message(posts: list[dict], *, tag: str | None) -> dict:
    """The message for the posts that wait, newest first."""

    newest = posts[0]
    linked = [
        intel_slack.link(post["pull_request_url"], rb2b_slack._cut(post["title"], TITLE))
        for post in posts[:LISTED]
    ]
    if len(posts) == 1:
        said = "One post needs your merge:"
        lines = [f"{main_channel.mention(tag)}*{said}* {linked[0]}"]
        if newest["summary"]:
            # The agent's words, shown as written: nothing in them becomes a link.
            lines.append(intel_slack.plain(newest["summary"]))
    else:
        said = f"{len(posts)} posts need your merge:"
        lines = [f"{main_channel.mention(tag)}*{said}*", *linked]
        if len(posts) > LISTED:
            lines.append(f"and {len(posts) - LISTED} more")
    buttons = [rb2b_slack._button("Approve on GitHub", newest["pull_request_url"], "blog_pr")]
    if newest["preview_url"]:
        buttons.insert(
            0, rb2b_slack._button("Read the preview", newest["preview_url"], "blog_preview")
        )
    return {
        "text": intel_slack.plain(f"{said} {rb2b_slack._cut(newest['title'], TITLE)}"),
        "blocks": [
            rb2b_slack._section("\n".join(lines)),
            {"type": "actions", "elements": buttons},
        ],
    }


async def waits(db, settings: Any, *, run_id: UUID, project_id: UUID, result: dict) -> bool:
    """Whether this run's post belongs in the weekly message: the project has it on, and the
    post's pull request is open. `result` is the run's published result."""

    if await main_channel.enabled(db, settings, project_id, main_channel.BLOG_WAITING) is None:
        return False
    if (
        not isinstance(result.get("repository"), str)
        or type(result.get("pull_request_number")) is not int
    ):
        return False  # Tin couldn't check this one again, so its own note asks for the merge.
    return (await blog_publish.merge_result(db, run_id) or {}).get("status") != "merged"


async def keep(
    db, *, run_id: UUID, project_id: UUID, title: str, result: dict, preview: str | None
) -> None:
    """Keep a post that waits for the client's merge. A second try of the same run adds none."""

    title = " ".join(title.split())
    summary = " ".join(str(result.get("summary") or "").split())
    await db.pool.execute(
        """INSERT INTO waiting_blog_posts (project_id, run_id, title, summary, repository,
               pull_request_number, pull_request_url, preview_url)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8) ON CONFLICT DO NOTHING""",
        project_id,
        run_id,
        rb2b_slack._cut(title, 300) or "Today's blog post",
        "" if summary == title else rb2b_slack._cut(summary, SUMMARY),
        result["repository"],
        result["pull_request_number"],
        result["external_url"],
        preview,
    )


async def _still_waiting(runtime: Any, project_id: UUID) -> list[dict]:
    """The kept posts whose pull request is open now, newest first. Drops the settled ones."""

    pool = runtime.database.pool
    waiting = []
    for row in await pool.fetch(
        """SELECT run_id, title, summary, repository, pull_request_number, pull_request_url,
                  preview_url
           FROM waiting_blog_posts WHERE project_id = $1 ORDER BY created_at DESC, run_id""",
        project_id,
    ):
        try:
            state = await runtime.integrations.github_pull_request_state(
                project_id=project_id,
                repository=row["repository"],
                number=row["pull_request_number"],
            )
        except Exception as exc:  # noqa: BLE001 - one unreadable post never hides the others
            logger.warning("A waiting blog post could not be checked: %s", type(exc).__name__)
            continue
        if state["merged"] or state["state"] == "closed":
            await pool.execute(
                "DELETE FROM waiting_blog_posts WHERE project_id = $1 AND run_id = $2",
                project_id,
                row["run_id"],
            )
        elif state["state"] == "open":
            waiting.append(dict(row))
    return waiting


async def _post_project(runtime: Any, settings: Any, project_id: UUID, now: datetime) -> bool:
    db = runtime.database
    name = await db.pool.fetchval("SELECT timezone FROM projects WHERE id = $1", project_id)
    zone = daily_clock.zone(name)
    if daily_clock.window(now, zone) is None:
        return False
    week = now.astimezone(zone).isocalendar()
    key = f"blog-waiting:{week.year}-W{week.week:02d}"
    if await db.pool.fetchval(
        """SELECT 1 FROM rb2b_slack_posts WHERE project_id = $1 AND post_key = $2
             AND NOT (status = 'failed' AND created_at > now() - make_interval(hours => $3))""",
        project_id,
        key,
        rb2b_slack.RETRY_HOURS,
    ):
        return False  # This week's message went out: no need to ask GitHub.
    where = await main_channel.enabled(db, settings, project_id, main_channel.BLOG_WAITING)
    posts = await _still_waiting(runtime, project_id) if where else []
    if not posts:
        return False
    outcome = await main_channel.post(
        runtime,
        settings,
        project_id=project_id,
        kind=main_channel.BLOG_WAITING,
        key=key,
        body=message(posts, tag=where.tag),
    )
    return outcome == "sent"


async def post_waiting(runtime: Any, settings: Any, *, now: datetime | None = None) -> int:
    """Post this week's message in every project where a blog post waits for a merge. Returns
    how many were posted."""

    now = now or datetime.now(UTC)
    posted = 0
    for project_id in await main_channel.projects(
        runtime.database, settings, main_channel.BLOG_WAITING
    ):
        try:
            posted += await _post_project(runtime, settings, project_id, now)
        except Exception:  # noqa: BLE001 - one project's trouble never stops the next
            logger.exception("The waiting blog posts could not be posted for one project.")
    return posted
