"""LinkedIn analytics: each connected account's own numbers, week over week.

`social.linkedin_results` reads, for every account in the project's LinkedIn posting
connection, the last two weeks day by day and the two latest whole weeks (Monday to Sunday) as
totals. A page's numbers are its organization statistics: impressions, unique impressions,
clicks, reactions, comments, shares, engagement, page views and followers gained and lost. A
profile's are the member's analytics across all their posts, Tin's or not: impressions, members
reached, reactions, comments, shares, saves and sends. Follower counts come from the same
connection, and a founder's profile views from their own runs of
`social.linkedin_profile_viewers`, which reads LinkedIn's 90-day count with their saved session.

Postgres keeps the numbers (`linkedin_account_stats`, `linkedin_follower_counts`,
`linkedin_profile_views`). Each daily run rewrites one dated file per account for the latest
whole week, `social/linkedin/analytics/<account>/<Monday>.md` and `.json`: LinkedIn fills in
the latest days up to two days late, so the week's file settles by Wednesday and is left alone
after the next Monday. See docs/linkedin-posting.md.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

SCHEMA = "tin.social.linkedin_week.v1"
FOLDER = "social/linkedin/analytics"
# Each run reads at least this many days back, day by day, and always both weeks' days:
# LinkedIn's last two days arrive late.
DAYS_READ = 14
# Posts shown in a week's file: those published in the four weeks to the week's end.
POSTS_DAYS = 28
LIMIT = 256_000
PAGE_ROWS = (
    ("impressions", "Impressions"),
    ("unique_impressions", "Unique impressions"),
    ("clicks", "Clicks"),
    ("reactions", "Reactions"),
    ("comments", "Comments"),
    ("shares", "Reposts"),
    ("engagement_rate", "Engagement rate"),
    ("page_views", "Page views"),
    ("followers_gained", "Followers gained"),
    ("followers_lost", "Followers lost"),
)
PROFILE_ROWS = (
    ("impressions", "Impressions"),
    ("reach", "Members reached"),
    ("reactions", "Reactions"),
    ("comments", "Comments"),
    ("shares", "Reposts"),
    ("saves", "Saves"),
    ("sends", "Sends"),
    ("engagement_rate", "Engagement rate"),
)
PAGE_DAY_COLUMNS = (
    ("impressions", "Impressions"),
    ("clicks", "Clicks"),
    ("reactions", "Reactions"),
    ("comments", "Comments"),
    ("shares", "Reposts"),
    ("followers_gained", "Gained"),
    ("followers_lost", "Lost"),
)
PROFILE_DAY_COLUMNS = (
    ("impressions", "Impressions"),
    ("reactions", "Reactions"),
    ("comments", "Comments"),
    ("shares", "Reposts"),
    ("saves", "Saves"),
)


def last_weeks(today: date) -> tuple[tuple[date, date], tuple[date, date]]:
    """The latest whole week (Monday to Sunday) before today, and the week before it."""

    monday = today - timedelta(days=today.weekday() + 7)
    return (monday, monday + timedelta(days=6)), (
        monday - timedelta(days=7),
        monday - timedelta(days=1),
    )


def _plain(name: str) -> str:
    folded = unicodedata.normalize("NFKD", name)
    return "".join(char for char in folded if not unicodedata.combining(char)).casefold()


def slugs(accounts: list[dict[str, Any]]) -> dict[str, str]:
    """Each account's folder name, from its name; two accounts never share one."""

    taken: dict[str, str] = {}
    for account in accounts:
        base = re.sub(r"[^a-z0-9]+", "-", _plain(account["name"])).strip("-")[:60].strip("-")
        base = base or ("page" if account["kind"] == "organization" else "profile")
        slug = base
        if slug in taken.values():
            slug = f"{base}-{account['id'][-6:]}"
        taken[account["urn"]] = slug
    return taken


def paths(slug: str, monday: date) -> tuple[str, str]:
    stem = f"{FOLDER}/{slug}/{monday.isoformat()}"
    return f"{stem}.md", f"{stem}.json"


def same_person(first: str, second: str) -> bool:
    """Whether two LinkedIn names are one person's: equal, or one surname with a first name
    one shortens (Chris and Christopher)."""

    a, b = _plain(first).split(), _plain(second).split()
    if not a or not b:
        return False
    if a == b:
        return True
    return (
        len(a) > 1
        and len(b) > 1
        and a[-1] == b[-1]
        and (a[0].startswith(b[0]) or b[0].startswith(a[0]))
    )


# Postgres.


async def record_stats(
    db, *, project_id: UUID, account_urn: str, period: str, starts_on: date, metrics: dict
) -> None:
    await db.pool.execute(
        """
        INSERT INTO linkedin_account_stats (project_id, account_urn, period, starts_on, metrics)
        VALUES ($1, $2, $3, $4, $5::jsonb)
        ON CONFLICT (project_id, account_urn, period, starts_on)
        DO UPDATE SET metrics = EXCLUDED.metrics, read_at = now()
        """,
        project_id,
        account_urn,
        period,
        starts_on,
        json.dumps(metrics),
    )


async def record_profile_views(conn, *, project_id: UUID, member: str, day: date, views: int):
    await conn.execute(
        """
        INSERT INTO linkedin_profile_views (project_id, member, day, views)
        VALUES ($1, $2, $3, $4)
        ON CONFLICT (project_id, member, day) DO UPDATE SET views = EXCLUDED.views
        """,
        project_id,
        member,
        day,
        views,
    )


def _object(value) -> dict:
    return json.loads(value) if isinstance(value, str) else dict(value)


async def week_record(db, project_id: UUID, accounts: list[dict], *, now: datetime, conn=None):
    """What the weekly files show, read in one place."""

    source = conn or db.pool
    today = now.date()
    (monday, _), (before, _) = last_weeks(today)
    since = before - timedelta(days=1)
    urns = [account["urn"] for account in accounts]
    stats: dict[str, dict[str, dict]] = {}
    for row in await source.fetch(
        """SELECT account_urn, period, starts_on, metrics FROM linkedin_account_stats
           WHERE project_id = $1 AND account_urn = ANY($2::text[]) AND starts_on >= $3""",
        project_id,
        urns,
        since,
    ):
        key = f"{row['period']}:{row['starts_on'].isoformat()}"
        stats.setdefault(row["account_urn"], {})[key] = _object(row["metrics"])
    followers: dict[str, dict[str, int]] = {}
    for row in await source.fetch(
        """SELECT account_urn, day, followers FROM linkedin_follower_counts
           WHERE project_id = $1 AND account_urn = ANY($2::text[]) AND day >= $3""",
        project_id,
        urns,
        since,
    ):
        followers.setdefault(row["account_urn"], {})[row["day"].isoformat()] = row["followers"]
    # A founder's profile views are read with their own session, so they're found by name.
    members = await source.fetch(
        """SELECT connected_by_clerk_user_id AS member,
                  configuration->'actor'->>'name' AS name
           FROM integration_connections
           WHERE project_id = $1 AND provider_key = 'network.linkedin'
             AND connected_by_clerk_user_id IS NOT NULL""",
        project_id,
    )
    views: dict[str, dict[str, int]] = {}
    for account in accounts:
        if account["kind"] != "personal":
            continue
        matched = [
            row["member"]
            for row in members
            if row["name"] and same_person(account["name"], row["name"])
        ]
        if len(matched) != 1:
            continue
        rows = await source.fetch(
            """SELECT day, views FROM linkedin_profile_views
               WHERE project_id = $1 AND member = $2 AND day >= $3""",
            project_id,
            matched[0],
            since,
        )
        views[account["urn"]] = {row["day"].isoformat(): row["views"] for row in rows}
    return {
        "today": today,
        "week": monday,
        "stats": stats,
        "followers": followers,
        "views": views,
    }


# The files.


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _on_or_before(series: dict[str, int], day: date) -> int | None:
    """The latest value counted on or before a day."""

    found = [key for key in series if key <= day.isoformat()]
    return series[max(found)] if found else None


def _reading(post: dict) -> dict | None:
    readings = post.get("readings") or {}
    if not readings:
        return None
    label, values = max(readings.items(), key=lambda item: item[1]["taken_at"])
    return {
        "checkpoint": label,
        "taken_at": _iso(values["taken_at"]),
        **{
            name: values.get(name)
            for name in (
                "impressions",
                "reach",
                "reactions",
                "comments",
                "shares",
                "clicks",
                "saves",
                "sends",
                "engagement_rate",
            )
        },
    }


def week_document(
    account: dict, record: dict, posts: list[dict], *, now: datetime
) -> dict[str, Any]:
    """One account's latest whole week against the week before, as the .json file holds it."""

    (monday, sunday), (before, before_end) = last_weeks(record["today"])
    stats = record["stats"].get(account["urn"], {})
    followers = record["followers"].get(account["urn"], {})
    views = record["views"].get(account["urn"])
    days = []
    for offset in range(14):
        day = before + timedelta(days=offset)
        values = stats.get(f"day:{day.isoformat()}")
        days.append(
            {
                "date": day.isoformat(),
                **(values or {}),
                "followers": followers.get(day.isoformat()),
                **({"profile_views_90_days": views.get(day.isoformat())} if views else {}),
            }
        )
    end, end_before = _on_or_before(followers, sunday), _on_or_before(followers, before_end)
    shown = []
    since = datetime.combine(sunday - timedelta(days=POSTS_DAYS - 1), datetime.min.time(), UTC)
    until = datetime.combine(sunday + timedelta(days=1), datetime.min.time(), UTC)
    for post in posts:
        if post["account_urn"] != account["urn"] or not since <= post["published_at"] < until:
            continue
        shown.append(
            {
                "urn": post["urn"],
                "url": post["url"],
                "published_at": _iso(post["published_at"]),
                "source": "tin" if post["publish_run_id"] else "linkedin",
                "excerpt": post["excerpt"],
                "removed": post["removed_at"] is not None,
                "latest": _reading(post),
            }
        )
    document: dict[str, Any] = {
        "schema_version": SCHEMA,
        "updated_at": _iso(now),
        "account": {"urn": account["urn"], "kind": account["kind"], "name": account["name"]},
        "week": {"start": monday.isoformat(), "end": sunday.isoformat()},
        "previous_week": {"start": before.isoformat(), "end": before_end.isoformat()},
        "totals": {
            "week": stats.get(f"week:{monday.isoformat()}") or None,
            "previous_week": stats.get(f"week:{before.isoformat()}") or None,
        },
        "followers": {
            "end_of_week": end,
            "end_of_previous_week": end_before,
            "change": end - end_before if end is not None and end_before is not None else None,
        },
        "days": days,
        "posts": shown,
    }
    if account["kind"] == "personal":
        document["profile_views_90_days"] = (
            {
                "end_of_week": _on_or_before(views, sunday),
                "end_of_previous_week": _on_or_before(views, before_end),
            }
            if views
            else None
        )
    return document


def _short(day: date | str) -> str:
    when = date.fromisoformat(day) if isinstance(day, str) else day
    return f"{when.day} {when:%b}"


def _long(day: date | str) -> str:
    when = date.fromisoformat(day) if isinstance(day, str) else day
    return f"{when.day} {when:%b %Y}"


def _value(value, rate: bool = False) -> str:
    if value is None:
        return "–"
    return f"{value:.2f}%" if rate else f"{value:,}"


def _change(now, then, rate: bool = False) -> str:
    if now is None or then is None:
        return "–"
    if rate:
        points = now - then
        return f"{points:+.2f} pts" if points else "0"
    if now == then:
        return "0"
    if then == 0:
        return f"+{now:,}"
    percent = (now - then) / then * 100
    # Under 10%, one decimal: a follower count moves by fractions of a percent.
    return f"{percent:+.1f}%" if abs(percent) < 10 else f"{percent:+.0f}%"


def week_markdown(document: dict[str, Any]) -> str:
    account = document["account"]
    page = account["kind"] == "organization"
    week, previous = document["week"], document["previous_week"]
    updated = datetime.fromisoformat(document["updated_at"].replace("Z", "+00:00"))
    lines = [
        f"# {account['name']} ({'page' if page else 'profile'}), week of {_long(week['start'])}",
        "",
        f"{_short(week['start'])} to {_long(week['end'])}, against {_short(previous['start'])} "
        f"to {_short(previous['end'])}. Updated {_long(updated.date())}, {updated:%H:%M} UTC. "
        + (
            "The page's own numbers, across all its posts."
            if page
            else "Numbers across all of this member's posts, whether Tin published them or not."
        )
        + " LinkedIn fills in the latest days up to two days late, so Tin rewrites this file "
        "each day until the next week's arrives.",
        "",
    ]
    this, last = document["totals"]["week"], document["totals"]["previous_week"]
    if this is None and last is None:
        lines += ["LinkedIn returned no totals for these weeks yet.", ""]
    lines += ["| | This week | Week before | Change |", "| --- | ---: | ---: | ---: |"]
    if this is not None or last is not None:
        for name, label in PAGE_ROWS if page else PROFILE_ROWS:
            rate = name == "engagement_rate"
            now_value = (this or {}).get(name)
            then_value = (last or {}).get(name)
            lines.append(
                f"| {label} | {_value(now_value, rate)} | {_value(then_value, rate)} | "
                f"{_change(now_value, then_value, rate)} |"
            )
    extra = [("Followers at the end of the week", document["followers"])]
    views = document.get("profile_views_90_days")
    if views:
        extra.append(("Profile views in the last 90 days", views))
    for label, values in extra:
        lines.append(
            f"| {label} | {_value(values['end_of_week'])} | "
            f"{_value(values['end_of_previous_week'])} | "
            f"{_change(values['end_of_week'], values['end_of_previous_week'])} |"
        )
    lines.append("")
    if not page and views is None:
        lines += [
            "Profile views come from this member's own runs of the profile viewers workflow, "
            "which aren't set up yet.",
            "",
        ]
    columns = PAGE_DAY_COLUMNS if page else PROFILE_DAY_COLUMNS
    header = ["Day", *(label for _, label in columns), "Followers"]
    if views:
        header.append("Profile views (90 days)")
    lines += [
        "## By day",
        "",
        "| " + " | ".join(header) + " |",
        "| --- |" + " ---: |" * (len(header) - 1),
    ]
    for day in document["days"]:
        cells = [f"{date.fromisoformat(day['date']):%a} {_short(day['date'])}"]
        cells += [_value(day.get(name)) for name, _ in columns]
        cells.append(_value(day.get("followers")))
        if views:
            cells.append(_value(day.get("profile_views_90_days")))
        lines.append("| " + " | ".join(cells) + " |")
    lines += ["", "## Posts", ""]
    if not document["posts"]:
        lines.append(
            "No posts from the four weeks to this week's end."
            if page
            else "No posts Tin published as this member in the four weeks to this week's end. "
            "Posts made directly on LinkedIn count in the totals above; LinkedIn doesn't list "
            "a profile's posts to apps."
        )
    else:
        if not page:
            lines += [
                "Posts Tin published as this member. Posts made directly on LinkedIn count in "
                "the totals above; LinkedIn doesn't list a profile's posts to apps.",
                "",
            ]
        extra_name = "clicks" if page else "saves"
        lines += [
            "| Posted | Post | Impressions | Reach | Reactions | Comments | Reposts | "
            f"{extra_name.capitalize()} | Engagement |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for post in document["posts"]:
            text = " ".join(post["excerpt"].split())[:80].replace("|", "/") or "Post"
            if len(post["excerpt"]) > 80:
                text = text.rstrip() + "…"
            link = f"[{text}]({post['url']})" if post["url"] else text
            if post["removed"]:
                link += " (removed)"
            latest = post["latest"] or {}
            lines.append(
                f"| {_short(post['published_at'][:10])} | {link} | "
                f"{_value(latest.get('impressions'))} | {_value(latest.get('reach'))} | "
                f"{_value(latest.get('reactions'))} | {_value(latest.get('comments'))} | "
                f"{_value(latest.get('shares'))} | {_value(latest.get(extra_name))} | "
                f"{_value(latest.get('engagement_rate'), True)} |"
            )
    return "\n".join(lines).rstrip() + "\n"


def render(
    record: dict, accounts: list[dict], posts: list[dict], *, now: datetime
) -> dict[str, str]:
    """Each account's file for the latest whole week, once Tin holds any of its numbers."""

    names = slugs(accounts)
    documents: dict[str, str] = {}
    for account in accounts:
        if not record["stats"].get(account["urn"]):
            continue
        document = week_document(account, record, posts, now=now)
        markdown_path, json_path = paths(names[account["urn"]], record["week"])
        documents[json_path] = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
        documents[markdown_path] = week_markdown(document)
    return documents


def links(record: dict, accounts: list[dict]) -> list[dict[str, str]]:
    """The latest weekly file of each account Tin holds numbers for, for RESULTS.md."""

    names = slugs(accounts)
    return [
        {
            "name": account["name"],
            "kind": account["kind"],
            "path": paths(names[account["urn"]], record["week"])[0],
        }
        for account in accounts
        if record["stats"].get(account["urn"])
    ]
