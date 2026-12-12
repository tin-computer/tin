"""LinkedIn campaigns: connection requests to one People tag, a few each weekday, and the
campaign's numbers by day.

`outreach.linkedin_campaign` runs daily on a member's LinkedIn: its `account` input names a
teammate whose LinkedIn is connected, else it is its starter's. Each run:

1. tops up the member's line with requests to the tag's people, best ICP fit first, a day of
   their sending at a time (`linkedin_requests.campaign_batch`), with the campaign's note. The
   member's own `social.linkedin_requests` run sends them, paced and capped like every request;
2. reads who accepted, about once a day, the same read the member's other LinkedIn reads share
   (`read_accepted`);
3. writes the campaign's report to project Files: sent, accepted and the acceptance rate in
   total and by day, what waits, how much of the tag is left, and a line per person.

Unlike profile viewers, a teammate's run on another member's account queues requests (decided
for Cruvo, so the account owner doesn't have to start it). The owner keeps the last word: with
their sending turned off on their LinkedIn card, nothing is queued.

A campaign is its saved workflow; runs started by hand share one per project, account and
tag. Its batches keep the tag as it was when they were queued, so a CRM sync's retagging
doesn't move its numbers. Only counts pass through Temporal; names stay in Postgres and the
report.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from tin_lite import linkedin_requests
from tin_lite.connection_collection import ACCOUNT_FIELD
from tin_lite.domain import LINKEDIN_CAMPAIGN_WORKFLOW_NAME
from tin_lite.linkedin_invitations import NOTE_LIMIT
from tin_lite.people_records import TAG_LENGTH

KEY = LINKEDIN_CAMPAIGN_WORKFLOW_NAME
WORKFLOW_ID = UUID("a13c94f6-7399-489b-ae43-69e5ad126df8")
FOLDER = "people/linkedin-campaigns"
REPORT_LIMIT = 2_000_000
# People listed in the report, newest request first: a runaway guard well above a campaign's
# months of sending.
PEOPLE_LISTED = 5_000
INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "project_id": {"type": "string", "format": "uuid"},
        "tag": {
            "type": "string",
            "minLength": 1,
            "maxLength": TAG_LENGTH,
            "title": "People tag",
            "description": (
                "Everyone in People with this tag gets a connection request, best fit first, "
                "a few each weekday. For example: universe: In-house TA/Frac-TA."
            ),
        },
        "note": {
            "type": "string",
            "minLength": 1,
            "maxLength": NOTE_LIMIT,
            "title": "Note with the request (optional)",
            "description": f"Up to {NOTE_LIMIT} characters, sent with every request.",
        },
        "account": ACCOUNT_FIELD,
    },
    "required": ["project_id", "tag"],
}
# What became of a request, as the report says it.
SENT = ("sent", "accepted", "not_pending")
WAITING = ("queued", "sending")
SAYS = {
    "queued": "waiting to go out",
    "sending": "going out",
    "sent": "sent, no answer yet",
    "accepted": "accepted",
    "not_pending": "not accepted",
    "uncertain": "may have gone out",
    "connected": "already connected",
    "invited": "already invited",
    "unknown_person": "not found on LinkedIn",
    "refused": "LinkedIn refused it",
    "not_sent": "not sent",
    "lapsed": "not sent",
}


def campaign_of(run, member: str, tag: str) -> UUID:
    """The campaign a run belongs to: its saved workflow, else its project, the member whose
    LinkedIn it uses and its tag, so runs started by hand on one tag count as one campaign."""

    saved = getattr(run, "project_workflow_id", None)
    if saved:
        return saved
    return uuid5(NAMESPACE_URL, f"tin:linkedin-campaign:{run.project_id}:{member}:{tag}")


def report_path(tag: str, campaign_id: UUID) -> str:
    """Where the campaign's report lives: its tag in words, and a few characters of the
    campaign so two campaigns on one tag keep their own reports."""

    words = re.sub(r"[^a-z0-9]+", "-", tag.lower()).strip("-")[:60].strip("-") or "tag"
    return f"{FOLDER}/{words}-{str(campaign_id)[:6]}.md"


async def results(
    conn, project_id: UUID, campaign_id: UUID, tag: str, member: str
) -> dict[str, Any]:
    """The campaign's requests, newest first, how many people carry its tag now, and how many
    of them the member's campaign can still ask (`left`)."""

    rows = await conn.fetch(
        """SELECT q.record_id, q.status, q.queued_at, q.sent_at, q.settled_at,
               (SELECT value_text FROM record_values v
                WHERE v.record_id = COALESCE(m.merged_into, m.id) AND v.field = 'name') AS name,
               (SELECT min(i.value) FROM record_identifiers i
                WHERE i.record_id = COALESCE(m.merged_into, m.id)
                  AND i.kind = 'linkedin_slug') AS slug
           FROM linkedin_requests q
           JOIN linkedin_request_batches b ON b.id = q.batch_id
           JOIN records m ON m.id = q.record_id
           WHERE b.project_id = $1 AND b.campaign_id = $2 AND q.status <> 'declined'
           ORDER BY q.queued_at DESC NULLS LAST, q.id""",
        project_id,
        campaign_id,
    )
    tagged = await conn.fetchval(
        """SELECT count(DISTINCT COALESCE(m.merged_into, m.id)) FROM record_tags t
           JOIN records m ON m.id = t.record_id
           WHERE t.project_id = $1 AND t.tag = $2""",
        project_id,
        tag,
    )
    left = await linkedin_requests.campaign_left(conn, project_id, member, tag)
    return {"requests": [dict(row) for row in rows], "tagged": tagged or 0, "left": left}


def rate(accepted: int, sent: int) -> str:
    return f"{round(100 * accepted / sent)}%" if sent else "–"


def counts(requests: list[dict]) -> dict[str, int]:
    sent = [r for r in requests if r["status"] in SENT]
    return {
        "asked": len(requests),
        "sent": len(sent),
        "accepted": sum(1 for r in sent if r["status"] == "accepted"),
        "answer": sum(1 for r in sent if r["status"] == "sent"),
        "waiting": sum(1 for r in requests if r["status"] in WAITING),
    }


def by_day(requests: list[dict], zone: ZoneInfo) -> list[tuple[str, int, int]]:
    """Each day requests went out, newest first: (day, sent, accepted of those)."""

    days: dict[str, list[int]] = {}
    for request in requests:
        if request["status"] not in SENT or request["sent_at"] is None:
            continue
        day = request["sent_at"].astimezone(zone).strftime("%Y-%m-%d")
        tally = days.setdefault(day, [0, 0])
        tally[0] += 1
        tally[1] += request["status"] == "accepted"
    return [(day, sent, accepted) for day, (sent, accepted) in sorted(days.items(), reverse=True)]


def _cell(value: str) -> str:
    return " ".join(value.replace("|", "/").split()) or "–"


def _day(value: datetime | None, zone: ZoneInfo) -> str:
    return value.astimezone(zone).strftime("%Y-%m-%d") if value else "–"


def headline(numbers: dict[str, int], tagged: int, left: int) -> str:
    """The campaign so far in one line: what went out, who accepted, what waits, and how many
    of the tag are left to ask. The rest of the tag, asked before (by another campaign or
    request), connected already or taken out of the line, is never asked, so it isn't left."""

    other = max(tagged - numbers["asked"] - left, 0)
    rest = f" ({other:,} can't be: asked before, already connected or taken out)" if other else ""
    return (
        f"So far {numbers['sent']:,} request{'' if numbers['sent'] == 1 else 's'} sent, "
        f"{numbers['accepted']:,} accepted "
        f"({rate(numbers['accepted'], numbers['sent'])}). {numbers['waiting']:,} wait to go out, "
        f"{numbers['answer']:,} wait for an answer, {left:,} of the {tagged:,} people with this "
        f"tag are left to ask{rest}."
    )


def render(
    tag: str, found: dict[str, Any], *, notes: dict[str, Any], now: datetime, zone: ZoneInfo
) -> str:
    requests, tagged = found["requests"], found["tagged"]
    numbers = counts(requests)
    lines = [
        f"# LinkedIn campaign: {_cell(tag)}",
        "",
        f"Updated {now.astimezone(zone):%-d %b %Y, %H:%M} ({zone.key}). Connection requests to "
        "everyone in People with this tag, best fit first, a few each weekday.",
        "",
        headline(numbers, tagged, found["left"]),
    ]
    if notes.get("refused"):
        lines += ["", f"Today nobody new was queued: {notes['refused']}"]
    lines += ["", "## By day", ""]
    days = by_day(requests, zone)
    if days:
        lines += ["| Day | Sent | Accepted | Rate |", "|---|---:|---:|---:|"]
        lines += [
            f"| {day} | {sent} | {accepted} | {rate(accepted, sent)} |"
            for day, sent, accepted in days
        ]
    else:
        lines.append("No request has gone out yet.")
    lines += ["", "## People", ""]
    if requests:
        lines += ["| Person | Request | Sent | Answered |", "|---|---|---|---|"]
        for request in requests[:PEOPLE_LISTED]:
            answered = (
                request["settled_at"] if request["status"] in ("accepted", "not_pending") else None
            )
            status = SAYS.get(request["status"], request["status"])
            lines.append(
                f"| {_cell(request['name'] or '')} | {status} "
                f"| {_day(request['sent_at'], zone)} | {_day(answered, zone)} |"
            )
        if len(requests) > PEOPLE_LISTED:
            lines += ["", f"And {len(requests) - PEOPLE_LISTED:,} earlier requests."]
    else:
        lines.append("Nobody is asked yet.")
    return "\n".join(lines) + "\n"


def _waits(count: int, what: str) -> str:
    return f"{count:,} wait{'s' if count == 1 else ''} {what}"


def summary(
    tag: str, found: dict[str, Any], *, notes: dict[str, Any], zone: ZoneInfo
) -> dict[str, Any]:
    """The run's summary for the saved workflow's Slack channels (`run_summaries`): the
    results first (sent, accepted, rate), then what waits, then what today's run queued; the
    campaign's days; and who accepted, newest first, linked to their LinkedIn profile."""

    requests = found["requests"]
    numbers = counts(requests)
    sent, accepted = numbers["sent"], numbers["accepted"]
    results = f"{sent:,} sent, {accepted:,} accepted"
    if sent:
        results += f" ({rate(accepted, sent)})"
    waits = [
        _waits(numbers["waiting"], "to go out") if numbers["waiting"] else "Nothing waits to go out"
    ]
    if numbers["answer"]:
        waits.append(_waits(numbers["answer"], "for an answer"))
    waits.append(f"{found['left']:,} left to ask" if found["left"] else "none left to ask")
    queued = notes.get("queued", 0)
    today = f"Queued {queued:,} today." if queued else "Queued none today."
    if notes.get("refused"):
        today += f" {notes['refused']}"
    days = [
        [day, str(day_sent), str(day_accepted), rate(day_accepted, day_sent)]
        for day, day_sent, day_accepted in by_day(requests, zone)
    ]
    accepted_people = sorted(
        (r for r in requests if r["status"] == "accepted"),
        key=lambda r: r["settled_at"] or r["sent_at"] or r["queued_at"],
        reverse=True,
    )
    items = [
        {
            "text": r["name"] or "Someone without a name in People",
            **(
                {"url": f"https://www.linkedin.com/in/{r['slug']}", "label": "Profile"}
                if r.get("slug") and re.fullmatch(r"[A-Za-z0-9%_-]{1,200}", r["slug"])
                else {}
            ),
        }
        for r in accepted_people
    ]
    return {
        "version": 1,
        "headline": f"{results} so far. {', '.join(waits)}. {today}",
        "table": {"columns": ["Day", "Sent", "Accepted", "Rate"], "rows": days} if days else None,
        "sections": [{"heading": "Accepted", "items": items}] if items else [],
    }


def sentence(tag: str, notes: dict[str, Any]) -> str:
    """The run's line: what it queued today, then the campaign so far."""

    queued = notes.get("queued", 0)
    today = (
        f"Queued {queued} request{'s' if queued != 1 else ''} to {tag}."
        if queued
        else f"Queued nobody new to {tag} today."
    )
    if notes.get("refused"):
        today += f" {notes['refused']}"
    return " ".join(filter(None, (today, notes.get("headline"))))
