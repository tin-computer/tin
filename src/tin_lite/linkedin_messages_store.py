"""LinkedIn messages from a member's LinkedIn to people they name, sent one at a time on Tin's
schedule.

A member names people (their profile links or profile IDs) and writes one message, with
`{first_name}` where each person's first name goes. A `social.linkedin_messages` run sends it to
each of them from the member's saved session, or from a teammate's they pick as the `account`:

- only to the account's own connections: a fresh read of each person's top card comes first,
  and anyone not connected is skipped;
- on weekdays, inside the account's sending hours (the same window as its connection
  requests), in the time zone the run names, else the project's;
- a few minutes apart, plus a wait each message draws once, under a daily and a weekly cap
  across every project;
- never twice: a message that may have gone out is never sent again, and nobody gets the same
  words from the same account on a project twice, whichever run named them.

The account owner keeps the last word: with sending turned off on their LinkedIn card, nothing
goes. LinkedIn's warning or a signed-out session pauses the account's sending (requests too)
until the owner resumes it. The run finishes once nothing is left to send and writes what
happened to each person in Files.
"""

from __future__ import annotations

import hashlib
import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote, urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from tin_lite import linkedin_requests as requests
from tin_lite.connection_collection import ACCOUNT_FIELD
from tin_lite.domain import LINKEDIN_MESSAGES_WORKFLOW_NAME
from tin_lite.linkedin_engagement import MEMBER_ID
from tin_lite.linkedin_messages import FIRST_NAME, MESSAGE_LIMIT
from tin_lite.linkedin_viewers import SLUG
from tin_lite.schedules import supported_timezone

KEY = LINKEDIN_MESSAGES_WORKFLOW_NAME
WORKFLOW_ID = UUID("5c0e8d1b-6f2a-4b7e-9a3d-2e81f4c6b5a7")
FOLDER = "people/linkedin-messages"
# People one run names: a runaway guard well above a list a member writes to by hand.
MAX_PEOPLE = 200
# Messages go a few minutes apart, plus a wait of up to eight more that each draws once: a
# person writing to a list, not a burst.
GAP = timedelta(minutes=4)
SPREAD_SECONDS = 8 * 60
DAILY_CAP = 20
WEEKLY_CAP = 100
# How long LinkedIn's "enough for now" holds the account's messages.
LIMIT_HOLD = timedelta(hours=12)
INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "project_id": {"type": "string", "format": "uuid"},
        "people": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_PEOPLE,
            "items": {"type": "string", "minLength": 1, "maxLength": 300},
            "title": "People",
            "description": (
                "Their LinkedIn profile links (linkedin.com/in/…) or profile IDs, one each. "
                "Only your connections get the message; anyone else is skipped."
            ),
        },
        "message": {
            "type": "string",
            "minLength": 1,
            "maxLength": MESSAGE_LIMIT,
            "title": "Message",
            "description": (
                f"Up to {MESSAGE_LIMIT} characters. Write {FIRST_NAME} where each person's "
                "first name goes, as LinkedIn shows it."
            ),
            "x-tin-ui": {"control": "textarea"},
        },
        "timezone": {
            "type": "string",
            "minLength": 1,
            "maxLength": 64,
            "title": "Time zone of the sending hours (optional)",
            "description": (
                "Where the account's owner is, such as America/Los_Angeles: messages go on "
                "weekdays inside their sending hours there. Leave empty for the project's."
            ),
        },
        "account": ACCOUNT_FIELD,
    },
    "required": ["project_id", "people", "message"],
}
# Statuses that hold a person's turn: the message went, may have gone, or is on its way.
HOLDING = ("queued", "sending", "sent", "uncertain")
# Statuses for "nothing was sent to them".
SAYS = {
    "queued": "waiting to go out",
    "sending": "going out",
    "sent": "sent",
    "uncertain": "may have gone out",
    "not_connected": "not a connection, skipped",
    "unknown_person": "not found on LinkedIn",
    "no_name": "no first name on LinkedIn, not sent",
    "refused": "LinkedIn refused it",
    "limit": "LinkedIn said enough for now, not sent",
    "not_sent": "not sent",
    "repeat": "already sent these words, skipped",
    "lapsed": "not sent, the run stopped",
}
_IN_PATH = re.compile(r"^/in/([^/]+)/?", re.IGNORECASE)


class MessageInputError(ValueError):
    """An input Tin refuses, with the sentence the member reads."""


def profile_of(value: str) -> str:
    """The person a member named: a profile ID as given, or the public slug of a profile link.
    Raises MessageInputError for anything else."""

    text = (value or "").strip()
    if MEMBER_ID.fullmatch(text):
        return text
    candidate = text if "://" in text else f"https://{text}"
    parts = urlsplit(candidate)
    host = (parts.hostname or "").lower()
    match = _IN_PATH.match(parts.path or "")
    if (host == "linkedin.com" or host.endswith(".linkedin.com")) and match:
        slug = unquote(match.group(1)).strip()
        if MEMBER_ID.fullmatch(slug) or SLUG.fullmatch(slug):
            return slug
    shown = text[:80]
    raise MessageInputError(
        f"“{shown}” isn't a LinkedIn profile link (linkedin.com/in/…) or profile ID."
    )


def profiles_of(values) -> list[str]:
    """Everyone named, in order, each once."""

    seen, result = set(), []
    for value in values or []:
        profile = profile_of(value)
        if profile.casefold() not in seen:
            seen.add(profile.casefold())
            result.append(profile)
    if not result:
        raise MessageInputError("Name at least one person to message.")
    if len(result) > MAX_PEOPLE:
        raise MessageInputError(f"Name up to {MAX_PEOPLE} people at a time.")
    return result


def checked_message(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MessageInputError("Write the message to send.")
    if len(value) > MESSAGE_LIMIT:
        raise MessageInputError(f"Keep the message to {MESSAGE_LIMIT} characters.")
    return value


def checked_timezone(value) -> str | None:
    """The time zone a run names for its sending hours, or None for the project's."""

    if value in (None, ""):
        return None
    if not isinstance(value, str) or not supported_timezone(value):
        raise MessageInputError(
            f"“{str(value)[:64]}” isn't a time zone Tin knows. Use one like America/Los_Angeles."
        )
    return value


def digest(message: str) -> str:
    return hashlib.sha256(message.encode()).hexdigest()


def message_id(run_id: UUID, position: int) -> UUID:
    return uuid5(NAMESPACE_URL, f"tin:linkedin-message:{run_id}:{position}")


def origin_token(row_id: UUID) -> str:
    """The message's own ID for LinkedIn, the same on every attempt to send it."""

    return str(uuid5(NAMESPACE_URL, f"tin:linkedin-message-origin:{row_id}"))


def allowed(settings: dict) -> bool:
    """Whether the account's sending lets a message go: not turned off by its owner, and not
    held by LinkedIn's warning or a signed-out session."""

    return (settings["on"] or not settings["set"]) and not settings["held"]


async def _line_lock(conn, member: str) -> None:
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
        f"linkedin-messages:{member}",
    )


async def queue(
    conn, run_id: UUID, project_id: UUID, member: str, profiles: list[str], message: str
) -> dict[str, int]:
    """The run's people, in order, once: a repeat of the same call adds nothing. Anyone this
    account already sent (or may have sent) the same words on this project is marked a repeat."""

    words = digest(message)
    async with conn.transaction():
        await _line_lock(conn, member)
        for position, profile in enumerate(profiles):
            await conn.execute(
                """INSERT INTO linkedin_messages (id, project_id, run_id, member, position,
                       profile, digest)
                   VALUES ($1, $2, $3, $4, $5, $6, $7)
                   ON CONFLICT (run_id, position) DO NOTHING""",
                message_id(run_id, position),
                project_id,
                run_id,
                member,
                position,
                profile,
                words,
            )
        await conn.execute(
            """UPDATE linkedin_messages m SET status = 'repeat', settled_at = now()
               WHERE m.run_id = $1 AND m.status = 'queued'
                 AND EXISTS (
                     SELECT 1 FROM linkedin_messages e
                     WHERE e.project_id = m.project_id AND e.member = m.member
                       AND e.digest = m.digest AND e.run_id <> m.run_id
                       AND e.status = ANY($2::text[])
                       AND (lower(e.profile) = lower(m.profile) OR e.target = m.profile))""",
            run_id,
            list(HOLDING),
        )
        rows = await conn.fetch(
            "SELECT status, count(*) AS n FROM linkedin_messages WHERE run_id = $1 GROUP BY 1",
            run_id,
        )
    return {row["status"]: row["n"] for row in rows}


async def attempts(conn, member: str, now: datetime) -> list[datetime]:
    """The account's messages from every project over the last eight days."""

    rows = await conn.fetch(
        """SELECT attempted_at FROM linkedin_messages
           WHERE member = $1 AND attempted_at > $2 ORDER BY attempted_at""",
        member,
        now - timedelta(days=8),
    )
    return [row["attempted_at"] for row in rows]


def _settings(settings: dict) -> dict:
    return {**settings, "daily_cap": DAILY_CAP, "weekly_cap": WEEKLY_CAP}


def next_slot(now: datetime, settings: dict, sent: list[datetime], row_id) -> datetime | None:
    return requests.next_slot(
        now,
        _settings(settings),
        sent,
        row_id,
        gap=GAP,
        spread=SPREAD_SECONDS,
        ramp=False,
        weekends=False,
    )


def _seconds(delta: timedelta) -> int:
    return max(30, min(6 * 3600, math.ceil(delta.total_seconds())))


async def _held_by_limit(conn, member: str, now: datetime) -> datetime | None:
    """Until when LinkedIn's last "enough for now" holds the account's messages."""

    last = await conn.fetchval(
        "SELECT max(settled_at) FROM linkedin_messages WHERE member = $1 AND status = 'limit'",
        member,
    )
    if last and last + LIMIT_HOLD > now:
        return last + LIMIT_HOLD
    return None


async def hours(conn, project_id: UUID, member: str, timezone: str | None) -> dict:
    """The account's sending, with its hours in the run's time zone when it names one."""

    settings = await requests.sending(conn, project_id, member)
    if settings.get("paused_reason") == "limit":
        # LinkedIn's weekly limit on connection requests holds requests, not messages to
        # connections: messages keep their own hold (`_held_by_limit`).
        settings = {**settings, "paused_until": None}
    if timezone:
        settings = {**settings, "timezone": timezone}
    return settings


async def _wait(
    conn, project_id: UUID, member: str, row_id, now: datetime, timezone: str | None
) -> int | None:
    """Seconds until this message may go, or None when its turn has come."""

    settings = await hours(conn, project_id, member, timezone)
    if not allowed(settings):
        return 6 * 3600
    held = await _held_by_limit(conn, member, now)
    if held:
        return _seconds(held - now)
    slot = next_slot(now, settings, await attempts(conn, member, now), row_id)
    if slot is None:
        return 6 * 3600
    if slot <= now + timedelta(seconds=60):
        return None
    return _seconds(slot - now)


async def next_step(conn, run_id: UUID, now: datetime, timezone: str | None = None) -> dict:
    """Send the run's next message, wait, or finish once nothing is left to send:
    {"action": "send", "message_id"}, {"action": "wait", "seconds"} or {"action": "done"}.
    A wait is never longer than six hours, so a change is noticed."""

    row = await conn.fetchrow(
        """SELECT id, project_id, member FROM linkedin_messages
           WHERE run_id = $1 AND status IN ('queued', 'sending')
           ORDER BY (status = 'sending') DESC, position LIMIT 1""",
        run_id,
    )
    if row is None:
        return {"action": "done"}
    seconds = await _wait(conn, row["project_id"], row["member"], row["id"], now, timezone)
    if seconds is None:
        return {"action": "send", "message_id": str(row["id"])}
    return {"action": "wait", "seconds": seconds}


async def reserve(conn, row_id: UUID, now: datetime, timezone: str | None = None) -> dict:
    """Under the account's lock: the message's turn has come, so mark it attempted before the
    send, or say how long to wait. Returns {"go": True} or {"wait": seconds} or {"skip": True}."""

    row = await conn.fetchrow("SELECT * FROM linkedin_messages WHERE id = $1", row_id)
    if row is None or row["status"] not in {"queued", "sending"}:
        return {"skip": True}
    if row["status"] == "sending":
        # Reserved before an interruption: its turn was already taken and counted.
        return {"go": True}
    await _line_lock(conn, row["member"])
    if row["enrollment_id"] is not None and not await conn.fetchval(
        """SELECT true FROM campaign_enrollments e
           JOIN campaigns k ON k.id = e.campaign_id JOIN records r ON r.id = e.record_id
           WHERE e.id = $1 AND e.ended_at IS NULL AND k.status = 'active'
             AND r.lead_status = 'open'""",
        row["enrollment_id"],
    ):
        # A campaign's message goes only while its lead is still in the running campaign:
        # one who replied, was closed or taken out since it was written gets nothing.
        await conn.execute(
            "UPDATE linkedin_messages SET status = 'not_sent', settled_at = $2 "
            "WHERE id = $1 AND status = 'queued'",
            row_id,
            now,
        )
        return {"skip": True}
    seconds = await _wait(conn, row["project_id"], row["member"], row_id, now, timezone)
    if seconds is not None:
        return {"wait": seconds}
    if not await conn.fetchval(
        """UPDATE linkedin_messages SET status = 'sending', attempted_at = $2,
               tries = tries + 1
           WHERE id = $1 AND status = 'queued' RETURNING true""",
        row_id,
        now,
    ):
        return {"skip": True}
    return {"go": True}


async def settle(
    conn,
    row_id: UUID,
    outcome: str,
    *,
    target: str | None = None,
    first_name: str | None = None,
    thread: str | None = None,
    message_urn: str | None = None,
    now: datetime | None = None,
) -> str:
    """What became of one message. A message that may have gone out stays uncertain."""

    status = outcome if outcome in SAYS else "uncertain"
    if status in {"queued", "sending"}:
        status = "uncertain"
    moment = now or datetime.now(UTC)
    return await conn.fetchval(
        """UPDATE linkedin_messages SET status = $2, settled_at = $3,
               sent_at = CASE WHEN $2 = 'sent' THEN $3 ELSE sent_at END,
               target = COALESCE($4, target), first_name = COALESCE($5, first_name),
               thread = COALESCE($6, thread), message_urn = COALESCE($7, message_urn)
           WHERE id = $1 AND status IN ('queued', 'sending')
           RETURNING status""",
        row_id,
        status,
        moment,
        target,
        first_name,
        thread,
        message_urn,
    ) or await conn.fetchval("SELECT status FROM linkedin_messages WHERE id = $1", row_id)


async def requeue(conn, row_id: UUID) -> None:
    """Nothing reached LinkedIn: the message waits its turn again, and its turn isn't counted."""

    await conn.execute(
        """UPDATE linkedin_messages SET status = 'queued', attempted_at = NULL
           WHERE id = $1 AND status = 'sending'""",
        row_id,
    )


async def lapse(conn, run_id: UUID) -> None:
    await conn.execute(
        """UPDATE linkedin_messages SET status = 'lapsed', settled_at = now()
           WHERE run_id = $1 AND status = 'queued'""",
        run_id,
    )


def summary_sentence(counts: dict[str, int]) -> str:
    sent = counts.get("sent", 0)
    parts = [f"{sent} LinkedIn message{'s' if sent != 1 else ''} sent"]
    for key in (
        "not_connected",
        "repeat",
        "unknown_person",
        "no_name",
        "refused",
        "limit",
        "uncertain",
        "not_sent",
        "lapsed",
    ):
        if counts.get(key):
            parts.append(f"{counts[key]} {SAYS[key]}")
    return ", ".join(parts) + "."


def _cell(value) -> str:
    return " ".join(str(value or "").split()).replace("|", "/")


def report(rows, message: str, summary: str, timezone: str) -> str:
    zone = ZoneInfo(timezone)
    lines = [
        "# LinkedIn messages",
        "",
        summary,
        "",
        "The message, with each person's first name where it says " + FIRST_NAME + ":",
        "",
        *[f"> {line}" if line else ">" for line in message.splitlines()],
        "",
        "| Person | First name | What happened | Sent | Thread |",
        "|---|---|---|---|---|",
    ]
    for row in rows:
        profile = row["profile"]
        link = f"[{_cell(profile)}](https://www.linkedin.com/in/{profile}/)"
        sent = row["sent_at"].astimezone(zone).strftime("%d %b %H:%M") if row["sent_at"] else "–"
        thread = "–"
        if row["thread"]:
            conversation = row["thread"].rsplit(":", 1)[-1]
            thread = f"[open](https://www.linkedin.com/messaging/thread/{conversation}/)"
        lines.append(
            f"| {link} | {_cell(row['first_name']) or '–'} | "
            f"{SAYS.get(row['status'], row['status'])} | {sent} | {thread} |"
        )
    return "\n".join(lines) + "\n"
