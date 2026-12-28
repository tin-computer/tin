"""A managed client's main channel in Tin's own Slack workspace (tin-<client>).

The main channel is where the client's team talks with Tin's, so Tin posts there only what a
person should act on: a new lead, a lead's reply, and a booked call or a question from the
website (main_channel_leads). Counts and routine activity go to the notifications channel
(notifications_daily).

Every message is off until an operator names it:

    tin-lite main-channel <project> <channel> --name tin-acme --tag U0AAAAAAAAA \
        --posts new_lead,asked

`--tag` is the Slack user a message is addressed to (the founder, as a rule). A message about
a lead that came through one sender's connection request tags that sender when the visitor
alerts know their Slack user (rb2b_hooks.alert_slack_user_id).

Posts go through rb2b_slack.send, so each is recorded before Slack is called and never sent
twice. Tin's Slack connection is the one RB2B posts use (settings.rb2b_slack_project_id);
without it nothing posts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from tin_lite import rb2b_slack

# The messages an operator can turn on, as `--posts` and the table's CHECK name them.
NEW_LEAD = "new_lead"
ASKED = "asked"
KINDS = (NEW_LEAD, ASKED)


@dataclass(frozen=True)
class Setting:
    place: rb2b_slack.Destination
    tag: str | None
    posts: frozenset[str]
    # When the messages were last chosen: nothing older is posted.
    since: datetime


def mention(tag: str | None) -> str:
    """The start of a message addressed to someone: '<@U…> ', or nothing without a valid ID."""

    if tag and rb2b_slack.SLACK_USER.fullmatch(tag):
        return f"<@{tag}> "
    return ""


async def enabled(db, settings: Any, project_id: UUID, kind: str) -> Setting | None:
    """The project's main channel when this message is on there; None when it isn't, or when
    this deployment posts nothing."""

    poster = getattr(settings, "rb2b_slack_project_id", None)
    if poster is None:
        return None
    row = await db.pool.fetchrow(
        """SELECT channel_id, channel_name, tag_slack_user, posts, posts_since
           FROM main_channels WHERE project_id = $1 AND $2 = ANY(posts)""",
        project_id,
        kind,
    )
    if row is None:
        return None
    return Setting(
        place=rb2b_slack.Destination(poster, row["channel_id"], row["channel_name"]),
        tag=row["tag_slack_user"],
        posts=frozenset(row["posts"]),
        since=row["posts_since"],
    )


async def projects(db, settings: Any, kind: str) -> list[UUID]:
    """The projects whose main channel has this message on, for a pass over all of them."""

    if getattr(settings, "rb2b_slack_project_id", None) is None:
        return []
    rows = await db.pool.fetch(
        "SELECT project_id FROM main_channels WHERE $1 = ANY(posts) ORDER BY project_id", kind
    )
    return [row["project_id"] for row in rows]


async def folds_visits(conn, project_id: UUID) -> bool:
    """Whether a strong or good fit's visit goes without a post of its own: the project has the
    daily post, which lists the visit, and `new_lead`, which names them once they are a lead.
    `conn` is a pool or a connection."""

    return await conn.fetchval(
        """SELECT EXISTS (SELECT 1 FROM main_channels m
                          JOIN notification_channels n ON n.project_id = m.project_id
                          WHERE m.project_id = $1 AND n.daily_post AND $2 = ANY(m.posts))""",
        project_id,
        NEW_LEAD,
    )


async def post(
    runtime: Any,
    settings: Any,
    *,
    project_id: UUID,
    kind: str,
    key: str,
    body: dict,
    alert: dict | None = None,
) -> str:
    """Post one message in the project's main channel, once per key. Returns rb2b_slack.send's
    outcome, or `off` when the message isn't on for this project."""

    where = await enabled(runtime.database, settings, project_id, kind)
    if where is None:
        return "off"
    return await rb2b_slack.send(
        runtime.database,
        runtime.integrations.slack,
        project_id=project_id,
        key=key,
        place=where.place,
        body=body,
        alert=alert,
    )
