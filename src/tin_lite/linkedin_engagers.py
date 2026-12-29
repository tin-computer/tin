"""Who engaged with a founder's own LinkedIn posts, kept as People records (#435).

`social.linkedin_engagers` reads the founder's own posts from the last 90 days with their saved
LinkedIn session, and the company page's own posts when the run or the project names a page,
then who reacted to and commented on each. Everyone who did becomes a People record (matched on
their LinkedIn profile ID) with their name, headline and whether they're already a connection,
and a `reacted` or `commented` event per post. `people_icp` rates each person against the
project's ICP file. The list is rendered to project Files as a CSV and a short summary; the
Leads view reads the same records.

Only identifiers and counts pass through Temporal. Names, headlines and scores stay in Postgres
and in the rendered files.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from tin_lite import people_rating, record_degrees
from tin_lite import people_records as records
from tin_lite.connection_collection import ACCOUNT_FIELD, account_of
from tin_lite.domain import LINKEDIN_ENGAGERS_WORKFLOW_NAME
from tin_lite.linkedin_engagement import COMPANY_SLUG
from tin_lite.model_providers import ModelCapability, ModelRoute, ProviderName
from tin_lite.people_icp import FIT_SHOWN, fit_text
from tin_lite.people_records import Value

KEY = LINKEDIN_ENGAGERS_WORKFLOW_NAME
WORKFLOW_ID = UUID("5d0c2f6e-8b41-4a37-9c1e-2e7f4b9a6d83")
WINDOW_DAYS = 90
MIN_WINDOW_DAYS = 7
MAX_POSTS = 60
CSV_PATH = "people/linkedin-engagers.csv"
SUMMARY_PATH = "people/linkedin-engagers.md"
PATHS = {"linkedin-engagers.csv": CSV_PATH, "linkedin-engagers.md": SUMMARY_PATH}
LIMITS = {"linkedin-engagers.csv": 2_000_000, "linkedin-engagers.md": 64_000}
RELATIONSHIP = {"1st": "connected", "2nd": "none", "3rd": "none"}
# The route runs of definitions from before people_icp pinned. Ratings follow people_icp now;
# the pin only says which worker serves the run.
LEGACY_ROUTE = ModelRoute(
    key="linkedin.engagers.icp",
    provider=ProviderName.OPENAI,
    model="gpt-6-luna",
    capabilities=frozenset({ModelCapability.TEXT, ModelCapability.JSON_SCHEMA}),
)

COMPANY_PAGE = r"^https://([a-z]{2,3}\.)?linkedin\.com/company/[^/?#\s]{1,120}([/?#]\S*)?$"

INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "project_id": {"type": "string", "format": "uuid"},
        "account": ACCOUNT_FIELD,
        "company_page": {
            "type": "string",
            "maxLength": 200,
            "pattern": COMPANY_PAGE,
            "title": "Company page",
            "description": (
                "The company's LinkedIn page, such as https://www.linkedin.com/company/acme, to "
                "read who engaged with its posts too. Left out, the page in the project's "
                "official profiles, if any."
            ),
            "x-tin-ui": {"advanced": True},
        },
        "days": {
            "type": "integer",
            "minimum": MIN_WINDOW_DAYS,
            "maximum": WINDOW_DAYS,
            "default": WINDOW_DAYS,
            "title": "Days of posts to read",
            "description": (
                "Posts from this many days back, 7 to 90. A daily run needs only the last 14: "
                "few people react to a post after that."
            ),
            "x-tin-ui": {"advanced": True},
        },
        "rating": people_rating.RATING,
    },
    "required": ["project_id"],
}


def window_of(run) -> int:
    """How many days of posts the run reads. Runs from before `days` have none."""

    days = (getattr(run, "input", None) or {}).get("days")
    if isinstance(days, bool) or not isinstance(days, int):
        return WINDOW_DAYS
    return min(max(days, MIN_WINDOW_DAYS), WINDOW_DAYS)


def page_slug(url: Any) -> str | None:
    """The name of a company page in its LinkedIn address, or None for any other address."""

    if not isinstance(url, str) or not re.match(COMPANY_PAGE, url):
        return None
    slug = urlsplit(url).path.split("/")[2]
    return slug if COMPANY_SLUG.fullmatch(slug) else None


def company_page(run, official: list[str]) -> str | None:
    """The company page the run reads besides the member's posts: its `company_page` input,
    else the one among the project's official profiles."""

    named = (getattr(run, "input", None) or {}).get("company_page")
    return next(filter(None, map(page_slug, [named] if named else official)), None)


def own(run) -> bool:
    """Whether a run reads its starter's own LinkedIn. Only such a run posts the project's
    LinkedIn alerts and reads who accepted the member's requests, as for profile viewers."""

    return account_of(run) == run.started_by_clerk_user_id


def reacted_key(thread_urn: str, member: str) -> str:
    return f"linkedin:reacted:{thread_urn}:{member}"


def commented_key(thread_urn: str, member: str) -> str:
    return f"linkedin:commented:{thread_urn}:{member}"


async def record_reactions(conn, **page) -> dict[str, int]:
    """Write one page of a post's reactions as records, values and `reacted` events."""

    return await _record(conn, kind="reacted", key=reacted_key, **page)


async def record_comments(conn, **page) -> dict[str, int]:
    """Write one page of a post's commenters: a `commented` event each, at their comment."""

    return await _record(conn, kind="commented", key=commented_key, **page)


async def _record(
    conn, *, kind, key, project_id: UUID, run_id: UUID, member: str, post: dict, people: list[dict]
) -> dict[str, int]:
    """The people of one page as records, values and events. Whether each person is a
    connection is `member`'s own relationship: it's their LinkedIn Tin reads."""

    counts = {"people": 0, "events": 0, "forgotten": 0}
    for person in people:
        record_id = await records.upsert_person(
            conn,
            project_id,
            {"linkedin_member": person["member"]},
            source=KEY,
            run_id=run_id,
        )
        if record_id is None:
            counts["forgotten"] += 1
            continue
        values = [
            Value("name", person["name"] or None, "" if person["name"] else "LinkedIn showed none"),
            Value(
                "headline",
                person["headline"] or None,
                "" if person["headline"] else "LinkedIn showed none",
            ),
        ]
        await records.set_values(
            conn, project_id, record_id, values, set_by_kind="run", set_by=str(run_id)
        )
        relationship = RELATIONSHIP.get(person.get("degree") or "")
        if relationship:
            await records.set_relationship(
                conn,
                project_id,
                record_id,
                member,
                relationship,
                set_by=str(run_id),
                reason=f"{person['degree']} on LinkedIn",
                keep_pending=True,
                degree=record_degrees.BADGES.get(person["degree"]),
            )
        counts["people"] += 1
        counts["events"] += await records.add_event(
            conn,
            project_id,
            record_id,
            kind=kind,
            event_key=key(post["thread_urn"], person["member"]),
            occurred_at=(
                datetime.fromisoformat(person["commented_at"])
                if person.get("commented_at")
                else None
            ),
            detail={
                "post": post["activity_urn"],
                "thread": post["thread_urn"],
                "posted_at": post["published_at"],
                **({"reaction": person.get("reaction")} if kind == "reacted" else {}),
                # A post of the company page, not of a member: anyone on the team may ask them.
                **({"company_page": True} if post.get("company_page") else {}),
            },
            run_id=run_id,
        )
    return counts


# The rendered list.

COLUMNS = (
    "Name",
    "Headline",
    "LinkedIn",
    "Connected",
    "ICP",
    "Fit",
    "Why",
    "Engaged with posts from",
)


async def engagers(conn, project_id: UUID, member: str) -> list[dict]:
    """Everyone who engaged with the team's posts, best fit first, with whether each is the
    member's own connection."""

    people = await records.people(conn, project_id)
    mine = await records.relationships(conn, project_id, member)
    for person in people:
        relationship = mine.get(person["id"])
        person["fields"].pop("linkedin_relationship", None)
        if relationship:
            person["fields"]["linkedin_relationship"] = {"text": relationship["state"]}
    dates: dict[UUID, set[str]] = {}
    for row in await conn.fetch(
        """SELECT COALESCE(r.merged_into, r.id) AS person, e.detail->>'posted_at' AS posted_at
           FROM record_events e JOIN records r ON r.id = e.record_id
           WHERE e.project_id = $1 AND e.kind IN ('reacted', 'commented')""",
        project_id,
    ):
        if row["posted_at"]:
            dates.setdefault(row["person"], set()).add(row["posted_at"][:10])
    listed = [
        {**person, "posts": sorted(dates[person["id"]])}
        for person in people
        if person["id"] in dates
    ]

    def order(person):
        fit = (person["fields"].get("fit_score") or {}).get("number")
        name = (person["fields"].get("name") or {}).get("text") or ""
        return (fit is None, -(fit or 0), name.casefold())

    return sorted(listed, key=order)


def render(people: list[dict], *, notes: dict, now: datetime) -> dict[str, str]:
    def field(person, key, part="text"):
        value = (person["fields"].get(key) or {}).get(part)
        return "" if value is None else value

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(COLUMNS)
    for person in people:
        fit = (person["fields"].get("fit_score") or {}).get("number")
        writer.writerow(
            [
                _cell(field(person, "name")),
                _cell(field(person, "headline")),
                person["profile_url"],
                {"connected": "yes", "none": "no"}.get(field(person, "linkedin_relationship"), ""),
                _cell(field(person, "icp")),
                fit_text(fit),
                _cell(field(person, "fit_score", "reason")),
                ", ".join(person["posts"]),
            ]
        )
    return {CSV_PATH: buffer.getvalue(), SUMMARY_PATH: summary_markdown(people, notes, now=now)}


def _cell(value: str) -> str:
    # A spreadsheet runs a cell that starts with =, +, - or @ as a formula.
    return "'" + value if value[:1] in ("=", "+", "-", "@") else value


def summary_markdown(people: list[dict], notes: dict, *, now: datetime) -> str:
    def field(person, key, part="text"):
        return (person["fields"].get(key) or {}).get(part)

    new = [p for p in people if field(p, "linkedin_relationship") == "none"]
    fitting = [p for p in people if (field(p, "fit_score", "number") or 0) >= FIT_SHOWN]
    fitting_new = [p for p in fitting if p in new]
    lines = [
        "# People who engaged with your LinkedIn posts",
        "",
        f"Updated {now.astimezone(UTC):%-d %b %Y, %H:%M} UTC. "
        f"Tin read your posts from the last {notes.get('days', WINDOW_DAYS)} days "
        "and who reacted to or commented on them. "
        f"The full list is in `{CSV_PATH}`, best fit first.",
        "",
        *([f"**{notes['notice']}**", ""] if notes.get("notice") else []),
        f"- {sentence(notes)}",
        f"- {len(people)} {'person' if len(people) == 1 else 'people'} in the list, "
        f"{len(new)} not connected to you yet.",
    ]
    if notes.get("icp"):
        lines.append(
            f"- {len(fitting)} rated {FIT_SHOWN} or more against `{notes['icp']}`, "
            f"{len(fitting_new)} of them not connected yet."
        )
    else:
        lines.append(
            "- No ICP file, so nobody is rated. Add `strategy/ICP.md`, one `##` section per "
            "profile, and the next run rates everyone."
        )
    if fitting_new:
        lines += ["", "## Best fits you're not connected to", ""]
        for person in fitting_new[:15]:
            lines.append(
                f"- [{field(person, 'name') or 'Someone'}]({person['profile_url']}), "
                f"{field(person, 'headline') or 'no headline'}: "
                f"{field(person, 'icp')}, {fit_text(field(person, 'fit_score', 'number'))}. "
                f"{field(person, 'fit_score', 'reason')}"
            )
    return "\n".join([*lines, ""])


def accepted_text(count: int) -> str:
    """Who accepted the member's connection requests since the last read, for a run's line."""

    if not count:
        return ""
    if count == 1:
        return " 1 person accepted your connection request."
    return f" {count} people accepted your connection requests."


def sentence(notes: dict) -> str:
    posts, people = notes.get("posts", 0), notes.get("reactions", 0)
    days = notes.get("days", WINDOW_DAYS)
    text = (
        f"{posts} post{'s' if posts != 1 else ''} from the last {days} days, "
        f"{people} reaction{'s' if people != 1 else ''} read"
    )
    # A run from before comments were read has no count of them.
    if comments := notes.get("comments"):
        text += f", {comments} commenter{'s' if comments != 1 else ''}"
    if notes.get("page_posts"):
        text += f", {notes['page_posts']} of the posts the company page's"
    if notes.get("new_people"):
        text += f", {notes['new_people']} new to Tin"
    if notes.get("unread"):
        text += f"; {notes['unread']} post{'s' if notes['unread'] != 1 else ''} couldn't be read"
    if notes.get("page_unread"):
        text += (
            "; LinkedIn has no company page at that address"
            if notes["page_unread"] == "page_not_found"
            else "; the company page couldn't be read"
        )
    if notes.get("capped"):
        text += "; very large posts were read in part"
    return text + "." + accepted_text(notes.get("accepted", 0))
