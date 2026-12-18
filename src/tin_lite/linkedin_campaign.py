"""LinkedIn campaigns: connection requests to one People tag, a few each weekday, and the
campaign's numbers by day.

`outreach.linkedin_campaign` runs daily on a member's LinkedIn: its `account` input names a
teammate whose LinkedIn is connected, else it is its starter's. Each run:

1. tops up the member's line with requests to the tag's people, best ICP fit first, a day of
   their sending at a time (`linkedin_requests.campaign_batch`), with the campaign's note. The
   member's own `social.linkedin_requests` run sends them, paced and capped like every request;
2. reads who accepted, about once a day, the same read the member's other LinkedIn reads share
   (`read_accepted`);
3. reads who replied from the member's LinkedIn inbox: the conversations active lately, then
   the messages of the campaign people's own threads (`reply_threads`). Someone replied when
   they wrote to the member after their request went out;
4. writes the campaign's report to project Files: sent, accepted, replied and the rates in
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
from datetime import datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from tin_lite import linkedin_requests
from tin_lite.connection_collection import ACCOUNT_FIELD
from tin_lite.domain import LINKEDIN_CAMPAIGN_WORKFLOW_NAME
from tin_lite.linkedin_inbox import CONVERSATIONS_PER_BATCH
from tin_lite.linkedin_invitations import NOTE_LIMIT
from tin_lite.people_records import TAG_LENGTH

KEY = LINKEDIN_CAMPAIGN_WORKFLOW_NAME
WORKFLOW_ID = UUID("a13c94f6-7399-489b-ae43-69e5ad126df8")
FOLDER = "people/linkedin-campaigns"
REPORT_LIMIT = 2_000_000
# People listed in the report, newest request first: a runaway guard well above a campaign's
# months of sending.
PEOPLE_LISTED = 5_000
# How far back a run reads the inbox for replies: a daily run's last two weeks, never before
# the campaign's first request went out.
REPLY_DAYS = 14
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


async def saved_tags(conn, project_id: UUID, member: str) -> list[dict[str, Any]]:
    """The project's active saved campaigns from before 2.0.0 that ask a People tag from this
    member's LinkedIn: id, tag and note. A run of any one of them makes every one's campaign
    row, so a member with two saved campaigns can keep one and archive the other."""

    rows = await conn.fetch(
        """SELECT id, inputs->>'tag' AS tag, NULLIF(inputs->>'note', '') AS note
           FROM project_workflows
           WHERE project_id = $1 AND status = 'active'
             AND workflow_id IN (SELECT id FROM workflows WHERE key = $2)
             AND COALESCE(inputs->>'tag', '') <> ''
             AND COALESCE(NULLIF(inputs->>'account', ''), created_by_clerk_user_id) = $3
           ORDER BY created_at, id""",
        project_id,
        KEY,
        member,
    )
    return [dict(row) for row in rows]


# One-to-one inbox threads with someone the campaign sent a request to: the conversation's
# participant is the person by LinkedIn profile ID or slug, merges followed. $1 project, $2
# member, $3 campaign.
_PERSON_THREADS = """
    FROM linkedin_inbox_conversations c
    WHERE c.project_id = $1 AND c.member = $2 AND NOT c.group_chat
      AND EXISTS (
          SELECT 1 FROM jsonb_array_elements(c.participants) p
          JOIN record_identifiers i ON i.project_id = c.project_id
           AND ((i.kind = 'linkedin_member' AND i.value = p->>'member')
             OR (i.kind = 'linkedin_slug' AND lower(i.value) = lower(p->>'slug')))
          JOIN records x ON x.id = i.record_id
          JOIN records r ON COALESCE(r.merged_into, r.id) = COALESCE(x.merged_into, x.id)
          JOIN linkedin_requests q ON q.record_id = r.id
          JOIN linkedin_request_batches b ON b.id = q.batch_id
          WHERE q.project_id = $1 AND q.member = $2 AND b.campaign_id = $3
            AND q.sent_at IS NOT NULL)"""
# Of those, the ones with activity since $4 whose messages Tin hasn't read since.
_THREADS_TO_READ = (
    _PERSON_THREADS
    + """
      AND c.last_activity_at >= $4
      AND (c.messages_read_at IS NULL OR c.last_activity_at > c.messages_read_at
           OR c.messages_since IS NULL OR c.messages_since > $4)"""
)


async def reply_since(
    conn, project_id: UUID, campaign_id: UUID, anchor: datetime
) -> datetime | None:
    """Where a run's inbox read starts: REPLY_DAYS before the run, or the campaign's first
    request if that is later. None while no request has gone out: nobody can have replied."""

    first = await conn.fetchval(
        """SELECT min(q.sent_at) FROM linkedin_requests q
           JOIN linkedin_request_batches b ON b.id = q.batch_id
           WHERE b.project_id = $1 AND b.campaign_id = $2""",
        project_id,
        campaign_id,
    )
    if first is None:
        return None
    return max(first, anchor - timedelta(days=REPLY_DAYS))


async def reply_threads(
    conn,
    project_id: UUID,
    member: str,
    campaign_id: UUID,
    since: datetime,
    *,
    limit: int = CONVERSATIONS_PER_BATCH,
) -> list[str]:
    """The next campaign people's threads whose messages need reading for a window from
    `since`, newest activity first. Nobody else's messages are read."""

    rows = await conn.fetch(
        f"SELECT c.conversation_id {_THREADS_TO_READ} "  # noqa: S608 - constant SQL
        "ORDER BY c.last_activity_at DESC, c.conversation_id LIMIT $5",
        project_id,
        member,
        campaign_id,
        since,
        limit,
    )
    return [row["conversation_id"] for row in rows]


async def reply_threads_left(
    conn, project_id: UUID, member: str, campaign_id: UUID, since: datetime
) -> bool:
    return bool(
        await conn.fetchval(
            f"SELECT EXISTS (SELECT 1 {_THREADS_TO_READ})",  # noqa: S608 - constant SQL
            project_id,
            member,
            campaign_id,
            since,
        )
    )


def report_path(tag: str, campaign_id: UUID) -> str:
    """Where the campaign's report lives: its tag in words, and a few characters of the
    campaign so two campaigns on one tag keep their own reports."""

    words = re.sub(r"[^a-z0-9]+", "-", tag.lower()).strip("-")[:60].strip("-") or "tag"
    return f"{FOLDER}/{words}-{str(campaign_id)[:6]}.md"


async def results(
    conn, project_id: UUID, campaign_id: UUID, tag: str, member: str
) -> dict[str, Any]:
    """The campaign's requests, newest first, with when the person first wrote back
    (`replied_at`: their first message in a one-to-one thread with the member after the request
    went out, from what Tin has read of the inbox; the request's own note, which LinkedIn
    shows in the thread as theirs once they accept, doesn't count), how many people carry its
    tag now, and how many of them the member's campaign can still ask (`left`)."""

    rows = await conn.fetch(
        """SELECT q.record_id, q.status, q.queued_at, q.sent_at, q.settled_at,
               (SELECT min(msg.created_at) FROM linkedin_inbox_conversations c
                JOIN linkedin_inbox_messages msg ON msg.project_id = c.project_id
                 AND msg.member = c.member AND msg.conversation_id = c.conversation_id
                WHERE c.project_id = q.project_id AND c.member = q.member AND NOT c.group_chat
                  AND msg.direction = 'inbound' AND msg.created_at > q.sent_at
                  -- LinkedIn puts an accepted request's note in the thread as the person's
                  -- own message: it isn't a reply.
                  AND (q.note IS NULL
                       OR regexp_replace(btrim(msg.body), '[[:space:]]+', ' ', 'g')
                          <> regexp_replace(btrim(q.note), '[[:space:]]+', ' ', 'g'))
                  AND EXISTS (
                      SELECT 1 FROM jsonb_array_elements(c.participants) p
                      JOIN record_identifiers i ON i.project_id = c.project_id
                       AND ((i.kind = 'linkedin_member' AND i.value = p->>'member')
                         OR (i.kind = 'linkedin_slug' AND lower(i.value) = lower(p->>'slug')))
                      JOIN records x ON x.id = i.record_id
                      WHERE COALESCE(x.merged_into, x.id) = COALESCE(m.merged_into, m.id)))
                 AS replied_at,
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


def rate(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%" if whole else "–"


def _replied(request: dict) -> bool:
    return request["status"] in SENT and request.get("replied_at") is not None


def counts(requests: list[dict]) -> dict[str, int]:
    sent = [r for r in requests if r["status"] in SENT]
    return {
        "asked": len(requests),
        "sent": len(sent),
        "accepted": sum(1 for r in sent if r["status"] == "accepted"),
        "replied": sum(1 for r in sent if _replied(r)),
        "answer": sum(1 for r in sent if r["status"] == "sent"),
        "waiting": sum(1 for r in requests if r["status"] in WAITING),
    }


def by_day(requests: list[dict], zone: ZoneInfo) -> list[tuple[str, int, int, int]]:
    """Each day requests went out, newest first: (day, sent, accepted and replied of those)."""

    days: dict[str, list[int]] = {}
    for request in requests:
        if request["status"] not in SENT or request["sent_at"] is None:
            continue
        day = request["sent_at"].astimezone(zone).strftime("%Y-%m-%d")
        tally = days.setdefault(day, [0, 0, 0])
        tally[0] += 1
        tally[1] += request["status"] == "accepted"
        tally[2] += _replied(request)
    return [(day, *tally) for day, tally in sorted(days.items(), reverse=True)]


def _plural(count: int, one: str, many: str | None = None) -> str:
    return f"{count:,} {one if count == 1 else many or one + 's'}"


def replies(numbers: dict[str, int]) -> str:
    """Who replied and the rates: of the people who accepted, and of every request sent."""

    replied = numbers["replied"]
    return (
        f"{replied:,} replied ({rate(replied, numbers['accepted'])} of accepted, "
        f"{rate(replied, numbers['sent'])} of sent)"
    )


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
        f"({rate(numbers['accepted'], numbers['sent'])})"
        f"{f', {replies(numbers)}' if numbers['sent'] else ''}. "
        f"{numbers['waiting']:,} wait to go out, "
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
    if notes.get("inbox_unread"):
        lines += ["", INBOX_UNREAD]
    lines += ["", "## By day", ""]
    days = by_day(requests, zone)
    if days:
        lines += [
            "| Day | Sent | Accepted | Rate | Replied | Reply rate |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        lines += [
            f"| {day} | {sent} | {accepted} | {rate(accepted, sent)} "
            f"| {replied} | {rate(replied, accepted)} |"
            for day, sent, accepted, replied in days
        ]
    else:
        lines.append("No request has gone out yet.")
    lines += ["", "## People", ""]
    if requests:
        lines += [
            "| Person | Request | Sent | Answered | Replied |",
            "|---|---|---|---|---|",
        ]
        for request in requests[:PEOPLE_LISTED]:
            answered = (
                request["settled_at"] if request["status"] in ("accepted", "not_pending") else None
            )
            status = SAYS.get(request["status"], request["status"])
            lines.append(
                f"| {_cell(request['name'] or '')} | {status} "
                f"| {_day(request['sent_at'], zone)} | {_day(answered, zone)} "
                f"| {_day(request.get('replied_at') if _replied(request) else None, zone)} |"
            )
        if len(requests) > PEOPLE_LISTED:
            lines += ["", f"And {len(requests) - PEOPLE_LISTED:,} earlier requests."]
    else:
        lines.append("Nobody is asked yet.")
    return "\n".join(lines) + "\n"


INBOX_UNREAD = "Tin couldn't read the LinkedIn inbox today, so replies are as of its last read."


def _people(requests: list[dict]) -> list[dict]:
    """Summary items, each linked to the person's LinkedIn profile when Tin knows it."""

    return [
        {
            "text": r["name"] or "Someone without a name in People",
            **(
                {"url": f"https://www.linkedin.com/in/{r['slug']}", "label": "Profile"}
                if r.get("slug") and re.fullmatch(r"[A-Za-z0-9%_-]{1,200}", r["slug"])
                else {}
            ),
        }
        for r in requests
    ]


def _waits(count: int, what: str) -> str:
    return f"{count:,} wait{'s' if count == 1 else ''} {what}"


def _since(requests: list[dict], start: datetime, now: datetime) -> dict[str, list[dict]]:
    """What happened in (start, now]: requests that went out, people who accepted (as Tin read
    it) and people who first replied, newest first."""

    def inside(value: datetime | None) -> bool:
        return value is not None and start < value <= now

    sent = [r for r in requests if r["status"] in SENT]
    return {
        "sent": [r for r in sent if inside(r["sent_at"])],
        "accepted": sorted(
            (r for r in sent if r["status"] == "accepted" and inside(r["settled_at"])),
            key=lambda r: r["settled_at"],
            reverse=True,
        ),
        "replied": sorted(
            (r for r in sent if _replied(r) and inside(r["replied_at"])),
            key=lambda r: r["replied_at"],
            reverse=True,
        ),
    }


def summary(
    tag: str, found: dict[str, Any], *, notes: dict[str, Any], zone: ZoneInfo, now: datetime
) -> dict[str, Any]:
    """The run's summary for the saved workflow's Slack channels (`run_summaries`), shaped like
    the other daily summaries: a short line on the day it's sent (what went out, and the new
    accepts and replies in the last 24 hours); that day beside last week, with their rates;
    the new replies and accepts, linked to their LinkedIn profile; then the campaign's total
    since its first request, what waits and what the run queued. The report in Files keeps the
    days and everyone."""

    requests = found["requests"]
    numbers = counts(requests)
    # The day the summary reports: the last 24 hours, named by the day it's sent (an evening
    # run tells that day; a weekend's tells its new accepts and replies).
    today = now.astimezone(zone)
    start = today - timedelta(days=1)
    label = f"{today:%a} {today.day} {today:%b}"
    new = _since(requests, start, now)
    sent, accepted, replied = (len(new[key]) for key in ("sent", "accepted", "replied"))
    # An accept or a first reply may be to an earlier request: it's new, not that day's own.
    headline = (
        f"{label}: {sent:,} sent, {_plural(accepted, 'new accept')}, "
        f"{_plural(replied, 'new reply', 'new replies')}."
    )

    def row(label: str, period: dict[str, list[dict]]) -> list[str]:
        """What happened in a period: requests that went out, accepts and first replies, with
        the accept rate of what went out and the reply rate of who accepted."""

        sent, accepted, replied = (len(period[k]) for k in ("sent", "accepted", "replied"))
        return [
            label,
            f"{sent:,}",
            f"{accepted:,}",
            rate(accepted, sent),
            f"{replied:,}",
            rate(replied, accepted),
        ]

    # That day beside last week, Monday to Sunday: a whole week to compare it with, in two
    # rows that never grow.
    monday = (today - timedelta(days=today.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    last_monday = monday - timedelta(days=7)
    first = min(
        (r["sent_at"] for r in requests if r["status"] in SENT and r["sent_at"]), default=None
    )
    rows = [row(label, new)]
    # A campaign that started this week has no last week to compare with: no row of zeros.
    if first is not None and first < monday:
        rows.append(
            row(
                f"Week of {last_monday.day} {last_monday:%b}", _since(requests, last_monday, monday)
            )
        )
    total = (
        f"Total since {first.astimezone(zone).day} {first.astimezone(zone):%b}: "
        f"{numbers['sent']:,} sent, {numbers['accepted']:,} accepted "
        f"({rate(numbers['accepted'], numbers['sent'])}), {numbers['replied']:,} replied "
        f"({rate(numbers['replied'], numbers['accepted'])} of accepted)."
        if first
        else "Nothing has gone out yet."
    )
    waits = [
        _waits(numbers["waiting"], "to go out") if numbers["waiting"] else "Nothing waits to go out"
    ]
    if numbers["answer"]:
        waits.append(_waits(numbers["answer"], "for an answer"))
    waits.append(f"{found['left']:,} left to ask" if found["left"] else "none left to ask")
    queued = notes.get("queued", 0)
    campaign = [
        total,
        f"{', '.join(waits)}.",
        f"Queued {queued:,} today." if queued else "Queued none today.",
    ]
    if notes.get("refused"):
        campaign.append(str(notes["refused"]))
    if notes.get("inbox_unread"):
        campaign.append(INBOX_UNREAD)
    sections = [
        {"heading": heading, "items": _people(people)}
        for heading, people in (("New replies", new["replied"]), ("New accepts", new["accepted"]))
        if people
    ]
    sections.append(
        {
            "heading": "Campaign",
            "items": [{"text": line, "url": None, "label": None} for line in campaign],
        }
    )
    return {
        "version": 1,
        "headline": headline,
        "table": {
            "columns": ["", "Sent", "Accepted", "Rate", "Replied", "Reply rate"],
            "rows": rows,
        },
        "sections": sections,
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
