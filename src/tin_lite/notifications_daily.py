"""One daily post in a managed client's notifications channel.

Each weekday at 9:00 in the project's time zone (daily_clock), one message says what happened
since the post before it: how many connection requests went out, who accepted and what follows
for them, who else visited the site, and which blog posts went live. Monday's covers Friday
morning to Monday morning. A window with nothing in it posts nothing.

It is off until an operator turns it on (`tin-lite notifications-channel <project> <channel>
--daily-post on`). While it is on, three posts stop for that project, because this one carries
them: the post per accepted request (linkedin_accepts.post_accepted), the evening visitor
digest (rb2b_slack.post_digests) and the note about a blog post that is already merged
(`hold_blog_post`). A strong or good fit's visit still gets its own post at once
(rb2b_alerts): that post also asks for the connection request and is edited later. With the main
channel's `new_lead` on too, it doesn't: the visit is listed here (main_channel.folds_visits).

Tin's first message after an accept waits one working day past the post that names the person
(campaigns.next_step reads the same clock), so the sender can write first.

Sent through rb2b_slack.send, so it is recorded before Slack is called and never sent twice.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from tin_lite import daily_clock, linkedin_accepts, rb2b_slack

# A group of accepted people this small is named; a larger one is counted.
NAMED = 3
# Visitors and blog posts listed before "and N more in Tin".
LISTED = 12


def _who(group: list[dict], everyone: int) -> str:
    """Who a what-follows line is about: their first names, 'All 8' or '5 of them'."""

    if len(group) <= NAMED:
        firsts = [(post["person"].get("name") or "Someone").split()[0] for post in group]
        return ", ".join(rb2b_slack._escape(first) for first in firsts)
    if len(group) == everyone:
        return f"All {everyone}"
    return f"{len(group)} of them"


def _accepted_lines(accepted: list[dict]) -> list[str]:
    """A bullet per sender with the people who accepted them, then a bullet per thing that
    follows, in the accepted post's own words (linkedin_accepts.facts)."""

    senders: dict[str, list[str]] = {}
    for post in accepted:
        person = post["person"]
        company = rb2b_slack._escape(person.get("company") or "")
        name = rb2b_slack._name(person) + (f" ({company})" if company else "")
        senders.setdefault(post.get("sender") or "", []).append(name)
    lines = [
        "• " + (f"{rb2b_slack._escape(sender)}: " if sender else "") + ", ".join(names)
        for sender, names in senders.items()
    ]
    follows: dict[str, list[dict]] = {}
    for post in accepted:
        if post.get("next"):
            follows.setdefault(post["next"], []).append(post)
    lines += [
        f"• {_who(group, len(accepted))}: {rb2b_slack._escape(line)}"
        for line, group in follows.items()
    ]
    return lines


def _listed(items: list[str]) -> list[str]:
    more = len(items) - LISTED
    return items[:LISTED] + ([f"• and {more} more in Tin"] if more > 0 else [])


def message(
    *,
    label: str,
    requests: int,
    accepted: list[dict],
    people: list[dict],
    companies: list[dict],
    blog: list[dict],
    open_url: str,
) -> dict | None:
    """The daily post, or None when its window holds nothing. `accepted` are
    linkedin_accepts.facts; `people` are People records and `companies` RB2B company visits,
    as the evening digest reads them; `blog` are {title, url} of posts gone live."""

    if not (requests or accepted or people or companies or blog):
        return None
    said = label
    if requests or accepted:
        said += f": {requests} request{'s' if requests != 1 else ''} sent, {len(accepted)} accepted"
    sections = [[f"*{said}*"]]
    if accepted:
        sections.append(["*Accepted*", *_accepted_lines(accepted)])
    visitors = []
    for person in people:
        name, _plain = rb2b_slack._digest_name(person)
        company = rb2b_slack._escape(rb2b_slack._field(person, "company") or "")
        visitors.append(f"• {name}" + (f" ({company})" if company else ""))
    names = dict.fromkeys(rb2b_slack._cut(c.get("name") or "A company", 80) for c in companies)
    visitors += [f"• Someone at {rb2b_slack._escape(name)}" for name in names]
    if visitors:
        sections.append(["*On the site*", *_listed(visitors)])
    posts = []
    for item in blog:
        title = rb2b_slack._escape(rb2b_slack._cut(item.get("title") or "A blog post", 120))
        url = item.get("url") or ""
        posts.append(f"• <{url}|{title}>" if url.startswith("https://") else f"• {title}")
    if posts:
        sections.append(["*Live on the blog*", *_listed(posts)])
    # Slack cuts a section at TEXT characters, so the heading shares one with the first part
    # only while they fit; every other part gets its own.
    blocks, held = [], ""
    for lines in sections:
        text = "\n".join(lines)
        if held and len(held) + len(text) + 1 > rb2b_slack.TEXT:
            blocks.append(rb2b_slack._section(held))
            held = ""
        held = f"{held}\n{text}" if held else text
    blocks.append(rb2b_slack._section(held))
    blocks.append(
        {"type": "actions", "elements": [rb2b_slack._button("Open in Tin", open_url, "people")]}
    )
    return {"text": rb2b_slack._cut(said, 300), "blocks": blocks}


async def _accepted(conn, settings, project_id: UUID, start, end, now, profiles) -> list[dict]:
    """The requests accepted in [start, end), as the accepted post's own facts. One that got a
    post of its own before the daily post was turned on is left out."""

    from tin_lite.product_urls import dashboard_url

    rows = await conn.fetch(
        linkedin_accepts._ACCEPTED  # noqa: S608 - a constant of ours, no input in it
        + """ WHERE q.project_id = $1 AND q.status = 'accepted'
                AND q.settled_at >= $2 AND q.settled_at < $3
                AND NOT EXISTS (SELECT 1 FROM rb2b_slack_posts s
                                WHERE s.project_id = q.project_id
                                  AND s.post_key = 'accepted:' || q.id::text)
              ORDER BY q.settled_at, q.id""",
        project_id,
        start,
        end,
    )
    if not rows:
        return []
    if profiles is linkedin_accepts._CLERK:
        profiles = linkedin_accepts._profiles(settings)
    names = await linkedin_accepts._names(profiles, {row["member"] for row in rows})
    return [
        await linkedin_accepts.facts(
            conn, dict(row), names=names, app=dashboard_url(settings), now=now
        )
        for row in rows
    ]


async def post_daily(
    runtime: Any,
    settings: Any,
    *,
    now: datetime | None = None,
    profiles: Any = linkedin_accepts._CLERK,
) -> int:
    """Post every daily post that is due. Returns how many were posted."""

    from tin_lite.product_urls import dashboard_url

    db = runtime.database
    if getattr(settings, "rb2b_slack_project_id", None) is None:
        return 0
    now = now or datetime.now(UTC)
    projects = await db.pool.fetch(
        """SELECT n.project_id, p.timezone FROM notification_channels n
           JOIN projects p ON p.id = n.project_id WHERE n.daily_post"""
    )
    posted = 0
    for project in projects:
        project_id = project["project_id"]
        window = daily_clock.window(now, daily_clock.zone(project["timezone"]))
        if window is None:
            continue
        day, start, end = window
        key = f"daily:{day}"
        if await db.pool.fetchval(
            """SELECT 1 FROM rb2b_slack_posts WHERE project_id = $1 AND post_key = $2
                 AND NOT (status = 'failed'
                          AND created_at > now() - make_interval(hours => $3))""",
            project_id,
            key,
            rb2b_slack.RETRY_HOURS,
        ):
            continue
        place = await rb2b_slack.destination(db, settings, project_id)
        if place is None:
            continue
        async with db.pool.acquire() as conn:
            body = message(
                label=daily_clock.label(start, end),
                requests=await conn.fetchval(
                    """SELECT count(*) FROM linkedin_requests
                       WHERE project_id = $1 AND sent_at >= $2 AND sent_at < $3""",
                    project_id,
                    start,
                    end,
                ),
                accepted=await _accepted(conn, settings, project_id, start, end, now, profiles),
                people=await rb2b_slack.digest_people(conn, project_id, start, end),
                companies=await rb2b_slack.digest_companies(conn, project_id, start, end),
                blog=[
                    dict(row)
                    for row in await conn.fetch(
                        """SELECT title, url FROM daily_post_items
                           WHERE project_id = $1 AND kind = 'blog'
                             AND created_at >= $2 AND created_at < $3
                           ORDER BY created_at, item_key""",
                        project_id,
                        start,
                        end,
                    )
                ],
                open_url=f"{dashboard_url(settings)}/leads?project={project_id}",
            )
        if body is None:
            continue
        outcome = await rb2b_slack.send(
            db, runtime.integrations.slack, project_id=project_id, key=key, place=place, body=body
        )
        if outcome == "sent":
            posted += 1
    return posted


async def hold_blog_post(
    db, *, run_id: UUID, project_id: UUID, result: dict, manifest: dict
) -> bool:
    """Keep a merged blog post for the project's next daily post, in place of its own note.
    True when it was kept: the project has a daily post and the post is already live. A post
    that still waits for a merge is not kept, so its note asks for the merge as before."""

    from tin_lite import blog_publish, blog_share

    if not await db.pool.fetchval(
        "SELECT 1 FROM notification_channels WHERE project_id = $1 AND daily_post", project_id
    ):
        return False
    if (await blog_publish.merge_result(db, run_id) or {}).get("status") != "merged":
        return False
    title = str(manifest.get("title") or result.get("summary") or "Today's blog post")[:300]
    url = blog_share.post_url(result.get("message")) or result.get("external_url")
    if not isinstance(url, str) or not url.startswith("https://") or len(url) > 2000:
        url = None
    await db.pool.execute(
        """INSERT INTO daily_post_items (project_id, item_key, kind, title, url)
           VALUES ($1, $2, 'blog', $3, $4) ON CONFLICT DO NOTHING""",
        project_id,
        f"blog:{run_id}",
        title.strip() or "Today's blog post",
        url,
    )
    return True
