"""Connection requests from a member's LinkedIn, sent one at a time on Tin's schedule (#450).

Requests are queued by a member's choice in People, a visitor alert or a campaign; a LinkedIn
read (profile viewers, engagers) asks nobody on its own. Whatever queued them, a member's
requests on a project wait in one line, sent by one run: a batch
queued while a run still sends theirs joins it, behind what it already holds. A
`social.linkedin_requests` run sends them one at a time from the member's saved session:

- every day of the week, inside the member's window in the project's time zone;
- at least 15 minutes after the member's last request, from any project, plus a wait of up to
  25 minutes that each request draws once;
- under a daily and a weekly cap;
- only after a fresh read shows the person neither connected nor already invited. That check
  isn't a request: it counts toward neither cap nor the 15-minute gap, only a 2-minute wait.

A request that may have gone out is never sent again. LinkedIn's warning or a signed-out session
pauses the member's sending until they resume; LinkedIn's weekly limit holds it until the next
week. LinkedIn refusing one request is about that person: the rest go on, and they are asked once
more REASK_DAYS later. Only REFUSALS_IN_A_ROW pause sending. A queued request waits in the line,
however long, until it is sent, the member cancels it, or the person can't be asked any more
(connected, invited, a customer or forgotten); only a failed run lets go of what it held. The run
finishes once nothing is left to send. Who accepted is read by the member's own LinkedIn reads
(profile viewers, daily, and engagers) and their campaign runs: about once a day, for three weeks
after each request went out. One nobody answered by then is withdrawn (linkedin_withdrawals).
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from tin_lite import people_records as records
from tin_lite.linkedin_invitations import REFUSALS_IN_A_ROW
from tin_lite.schedules import supported_timezone

KEY = "social.linkedin_requests"
WORKFLOW_ID = UUID("9b3f6d2a-41c7-4e8b-a5d2-6c1e8f4b7a90")
INPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "project_id": {"type": "string", "format": "uuid"},
        "batch_id": {"type": "string", "format": "uuid"},
    },
    "required": ["project_id", "batch_id"],
}
CONSENT_VERSION = 1
# People a member can choose at once in People or over MCP: a runaway guard well above a
# prospect list. The caps set the pace; chosen requests wait in the line until they go.
MAX_PICKED = 1000
CHECK_DAYS = 21
# LinkedIn won't take a new request to someone for up to three weeks after the member withdrew
# one: nobody on the project asks them until then, with a day to spare. Someone LinkedIn refused
# a request to waits as long, since a request the member withdrew by hand is the likeliest reason.
REASK_DAYS = 22
# How long LinkedIn's weekly limit holds sending. LinkedIn says only that it "typically lasts
# one week"; nothing says it ends on a Monday.
LIMIT_HOLD = timedelta(days=7)
# Who accepted is read about once a day, whichever of the member's LinkedIn reads comes first.
READ_EVERY = timedelta(hours=20)
GAP = timedelta(minutes=15)
JITTER_SECONDS = 25 * 60
# The most a member can set: 20 a day, every day of the week, is 140.
DAILY_MOST, WEEKLY_MOST = 25, 140
# After a check that found the person already connected or invited: no request went out, but
# their profile was opened, so the next one waits a little.
CHECK_GAP = timedelta(minutes=2)
DEFAULTS = {
    "enabled": False,
    "consent_version": None,
    "daily_cap": 15,
    "weekly_cap": 60,
    "start_minute": 9 * 60,
    "end_minute": 17 * 60,
    "paused_reason": None,
    "paused_until": None,
}
# Requests that count against the member's caps: every one Tin tried to send.
ATTEMPTED = ("sending", "sent", "accepted", "not_pending", "uncertain", "not_sent", "refused")
# Reasons sending pauses until the member resumes it.
PAUSES = {
    "challenge": "LinkedIn asked to verify your account",
    "session_expired": "your saved LinkedIn session expired",
    "account_changed": "a different LinkedIn account is signed in to Chrome",
    "access_denied": "LinkedIn refused a request",
    "rate_limited": "LinkedIn asked Tin to slow down",
    "refused": f"LinkedIn refused {REFUSALS_IN_A_ROW} requests in a row",
}


class RequestError(ValueError):
    """A change Tin refuses, with the sentence the member reads."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


# Settings.


async def founder_timezone(conn, project_id: UUID) -> str:
    """The founder's time zone, read as the organic system reads it
    (`organic_system_activities.founder_timezone`): Start here's answer, then the newest saved
    schedule's, then the project's, else UTC."""

    candidates = (
        """SELECT input->>'timezone' FROM workflow_runs WHERE project_id = $1
           AND executor = 'growth.onboarding' AND input ? 'timezone'
           ORDER BY created_at DESC LIMIT 1""",
        """SELECT schedule->>'timezone' FROM project_workflows WHERE project_id = $1
           AND schedule IS NOT NULL AND status IN ('active', 'paused')
           ORDER BY created_at DESC LIMIT 1""",
        "SELECT timezone FROM projects WHERE id = $1",
    )
    for query in candidates:
        value = await conn.fetchval(query, project_id)
        if value and supported_timezone(value):
            return value
    return "UTC"


async def sending(conn, project_id: UUID, member: str) -> dict[str, Any]:
    """The member's sending on this project, in the founder's time zone."""

    row = await conn.fetchrow(
        """SELECT s.* FROM projects p
           LEFT JOIN linkedin_sending s ON s.project_id = p.id AND s.member = $2
           WHERE p.id = $1""",
        project_id,
        member,
    )
    if row is None:
        raise RequestError("not_found", "project not found")
    result = dict(DEFAULTS)
    # Whether the member ever set sending here; one who never did is on by default.
    result["set"] = row["member"] is not None
    if result["set"]:
        result.update({key: row[key] for key in DEFAULTS})
    result["timezone"] = await founder_timezone(conn, project_id)
    result["on"] = bool(result["enabled"] and result["consent_version"] == CONSENT_VERSION)
    until = result["paused_until"]
    # LinkedIn's weekly limit holds sending until a time; anything else until the member resumes.
    result["paused"] = bool(
        result["paused_reason"] and (until is None or until > datetime.now(UTC))
    )
    result["held"] = bool(result["paused"] and until is None)
    return result


async def set_sending(
    conn,
    project_id: UUID,
    member: str,
    *,
    enabled: bool,
    consent_version: int | None = None,
    limits: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Turn sending on (only with the current consent) or off, or change its limits."""

    if enabled and consent_version != CONSENT_VERSION:
        raise RequestError("consent_required", "Tick the box to agree to sending first.")
    limits = dict(limits or {})
    if set(limits) - {"daily_cap", "weekly_cap", "start_minute", "end_minute"}:
        raise RequestError("invalid", "Unknown sending limit.")
    current = await sending(conn, project_id, member)
    merged = {key: limits.get(key, current[key]) for key in limits or {}}
    values = {**{k: current[k] for k in ("daily_cap", "weekly_cap", "start_minute", "end_minute")}}
    values.update(merged)
    if not (
        1 <= values["daily_cap"] <= DAILY_MOST
        and 1 <= values["weekly_cap"] <= WEEKLY_MOST
        and 0 <= values["start_minute"] < values["end_minute"] <= 1440
    ):
        raise RequestError(
            "invalid", f"Choose limits within 1–{DAILY_MOST} a day, 1–{WEEKLY_MOST} a week."
        )
    await conn.execute(
        """INSERT INTO linkedin_sending (project_id, member, enabled, consent_version,
               consented_at, daily_cap, weekly_cap, start_minute, end_minute)
           VALUES ($1, $2, $3, $4, CASE WHEN $3 THEN now() END, $5, $6, $7, $8)
           ON CONFLICT (project_id, member) DO UPDATE SET
               enabled = EXCLUDED.enabled,
               consent_version = CASE WHEN EXCLUDED.enabled THEN EXCLUDED.consent_version
                                      ELSE linkedin_sending.consent_version END,
               consented_at = CASE WHEN EXCLUDED.enabled AND NOT linkedin_sending.enabled
                                   THEN now() ELSE linkedin_sending.consented_at END,
               daily_cap = EXCLUDED.daily_cap, weekly_cap = EXCLUDED.weekly_cap,
               start_minute = EXCLUDED.start_minute, end_minute = EXCLUDED.end_minute,
               updated_at = now()""",
        project_id,
        member,
        enabled,
        consent_version if enabled else current["consent_version"],
        values["daily_cap"],
        values["weekly_cap"],
        values["start_minute"],
        values["end_minute"],
    )
    if limits and any(values[key] != current[key] for key in ("daily_cap", "weekly_cap")):
        await sending_event(
            conn,
            member,
            "cap_changed",
            project_id=project_id,
            detail={"daily_cap": values["daily_cap"], "weekly_cap": values["weekly_cap"]},
        )
    return await sending(conn, project_id, member)


SENDING_EVENTS = ("limit_hit", "warning", "paused", "resumed", "cap_changed", "target_changed")


async def sending_event(
    conn, member: str, kind: str, *, project_id: UUID | None = None, detail: dict | None = None
) -> None:
    """Keep what happened to the member's sending (`linkedin_sending` holds only the current
    pause), so a run can count limits hit and warnings by week."""

    await conn.execute(
        """INSERT INTO linkedin_sending_events (project_id, member, kind, detail)
           VALUES ($1, $2, $3, $4::jsonb)""",
        project_id,
        member,
        kind,
        json.dumps(detail or {}),
    )


async def sending_events(conn, member: str, since: datetime) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        "SELECT kind, at, detail FROM linkedin_sending_events WHERE member = $1 AND at >= $2 "
        "ORDER BY at",
        member,
        since,
    )
    return [dict(row) for row in rows]


async def pause(
    conn, member: str, reason: str, *, until: datetime | None = None, answer: str | None = None
) -> None:
    """Hold the member's sending on every project: until they resume, or until `until`.
    `answer` is what LinkedIn said, for Tin's team."""

    # LinkedIn's weekly limit holds sending until a time; its warnings (a checkpoint, a refusal,
    # "slow down") until the member resumes; a signed-out session is neither.
    kind = (
        "limit_hit"
        if reason == "limit"
        else "warning"
        if reason in ("challenge", "access_denied", "rate_limited", "refused")
        else "paused"
    )
    said = {"answer": answer[:120]} if answer else {}
    await sending_event(conn, member, kind, detail={"reason": reason[:60], **said})
    await conn.execute(
        """UPDATE linkedin_sending SET paused_reason = $2, paused_at = now(), paused_until = $3,
               updated_at = now()
           WHERE member = $1""",
        member,
        reason[:60],
        until,
    )


async def keeps_refusing(conn, member: str) -> bool:
    """Whether LinkedIn refused the member's last REFUSALS_IN_A_ROW requests, on any project,
    since they last resumed: then it is the account or the call, not one person."""

    last = await conn.fetch(
        """SELECT status FROM linkedin_requests
           WHERE member = $1 AND status IN ('sent', 'accepted', 'not_pending', 'refused')
             AND attempted_at > COALESCE(
                 (SELECT max(at) FROM linkedin_sending_events
                  WHERE member = $1 AND kind = 'resumed'), '-infinity')
           ORDER BY attempted_at DESC LIMIT $2""",
        member,
        REFUSALS_IN_A_ROW,
    )
    return len(last) == REFUSALS_IN_A_ROW and all(row["status"] == "refused" for row in last)


async def resume(conn, project_id: UUID, member: str) -> dict[str, Any]:
    await sending_event(conn, member, "resumed", project_id=project_id)
    await conn.execute(
        """UPDATE linkedin_sending SET paused_reason = NULL, paused_at = NULL,
               paused_until = NULL, updated_at = now()
           WHERE member = $1""",
        member,
    )
    return await sending(conn, project_id, member)


# Pacing.


def jitter(request_id: UUID | str, spread: int = JITTER_SECONDS) -> timedelta:
    """The extra wait one request draws, the same every time it is asked."""

    digest = hashlib.sha256(str(request_id).encode()).digest()
    return timedelta(seconds=int.from_bytes(digest[:4], "big") % (spread + 1))


def _at(day: date, minute: int, zone: ZoneInfo) -> datetime:
    moment = datetime.combine(day, time(), tzinfo=zone) + timedelta(minutes=minute)
    return moment.astimezone(UTC)


def _caps(settings: dict) -> tuple[int, int]:
    """The member's caps as set. A first week of sending used to run at half of them; requests
    go with no note, and the weekly target (campaign_run) already slows a sender LinkedIn
    warned or limited, so a new sender starts at the full cap."""

    return settings["daily_cap"], settings["weekly_cap"]


def next_slot(
    now: datetime,
    settings: dict,
    attempts: list[datetime],
    request_id: UUID | str,
    *,
    first: datetime | None = None,
    gap: timedelta = GAP,
    spread: int = JITTER_SECONDS,
    checked: datetime | None = None,
    weekends: bool = True,
) -> datetime | None:
    """The earliest moment this request may be sent: after the gap since the member's last
    request, inside the day's window, under the caps. None past a few weeks of searching.
    Messages pace themselves the same way with their own gap, spread and caps, on weekdays
    only (`weekends`). `first` is no longer read: it halved the caps in a first week.
    `checked` is the member's last check of any kind, sent or not."""

    zone = ZoneInfo(settings["timezone"])
    moment = now
    if attempts:
        moment = max(moment, max(attempts) + gap + jitter(request_id, spread))
    if checked is not None:
        moment = max(moment, checked + CHECK_GAP)
    paused_until = settings.get("paused_until")
    if paused_until and moment < paused_until:
        moment = paused_until
    for _ in range(80):
        local = moment.astimezone(zone)
        day = local.date()
        start = _at(day, settings["start_minute"], zone)
        end = _at(day, settings["end_minute"], zone)
        if (local.weekday() >= 5 and not weekends) or moment >= end:
            following = day + timedelta(days=1)
            while following.weekday() >= 5 and not weekends:
                following += timedelta(days=1)
            moment = _at(following, settings["start_minute"], zone)
            continue
        if moment < start:
            moment = start
            continue
        daily, weekly = _caps(settings)
        local_days = [a.astimezone(zone).date() for a in attempts]
        week = day.isocalendar()[:2]
        if sum(1 for d in local_days if d.isocalendar()[:2] == week) >= weekly:
            monday = day + timedelta(days=7 - local.weekday())
            moment = _at(monday, settings["start_minute"], zone)
            continue
        if sum(1 for d in local_days if d == day) >= daily:
            moment = end
            continue
        return moment
    return None


def projection(
    now: datetime,
    settings: dict,
    attempts: list[datetime],
    request_ids: list,
    *,
    first: datetime | None = None,
) -> list[datetime]:
    """When each queued request would go, in order, if each were sent at its slot."""

    planned, sent, moment = [], list(attempts), now
    for request_id in request_ids:
        earliest = first or (min(sent) if sent else None)
        slot = next_slot(moment, settings, sent, request_id, first=earliest)
        if slot is None:
            break
        planned.append(slot)
        sent.append(slot)
        moment = slot
    return planned


async def member_attempts(
    conn, member: str, now: datetime
) -> tuple[list[datetime], datetime | None]:
    """The member's requests from every project over the last eight days, and their first.
    Only requests Tin tried to send count: a check that found the person already connected,
    invited or gone takes no place under the caps."""

    rows = await conn.fetch(
        """SELECT attempted_at FROM linkedin_requests
           WHERE member = $1 AND attempted_at > $2 AND status = ANY($3::text[])
           ORDER BY attempted_at""",
        member,
        now - timedelta(days=8),
        list(ATTEMPTED),
    )
    first = await conn.fetchval(
        """SELECT min(attempted_at) FROM linkedin_requests
           WHERE member = $1 AND status = ANY($2::text[])""",
        member,
        list(ATTEMPTED),
    )
    return [row["attempted_at"] for row in rows], first


async def last_check(conn, member: str) -> datetime | None:
    """When Tin last opened a profile to send the member's request, sent or not."""

    return await conn.fetchval(
        "SELECT max(attempted_at) FROM linkedin_requests WHERE member = $1", member
    )


# Who gets asked. Nobody on a project hears from two of its members.

# A request (q) that keeps everyone on the project from asking its person: one that waits or
# went out, except one Tin withdrew long enough ago that LinkedIn takes a new one, or one
# LinkedIn refused once and long enough ago.
_ASKED = f"""q.status NOT IN ('proposed', 'declined', 'lapsed', 'not_sent')
    AND (q.withdrawn_at IS NULL OR q.withdrawn_at > now() - interval '{REASK_DAYS} days')
    AND (q.ask_again_at IS NULL OR q.ask_again_at > now())"""


async def _asks_lock(conn, project_id: UUID) -> None:
    """Who gets asked on a project is settled one choice at a time, so two members can't both
    take the same person."""

    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", f"linkedin-asks:{project_id}"
    )


async def pickable(
    conn, project_id: UUID, member: str, *, only: list[UUID] | None = None
) -> dict[UUID, dict[str, str | None]]:
    """The people the member can ask now, with how a request names each: their LinkedIn
    profile ID (`target`), else their profile link's slug, whose ID the sending run looks up
    right before it sends. Someone Tin can name on LinkedIn, not a customer, not the member's
    connection or invitee as far as Tin knows, and not asked by anyone on the project before.
    A request lapsed, declined or never sent doesn't count, nor one Tin withdrew, or LinkedIn
    refused for the first time, more than REASK_DAYS ago."""

    rows = await conn.fetch(
        f"""SELECT r.id,
               min(i.value) FILTER (WHERE i.kind = 'linkedin_member'
                                    AND i.value ~ '^ACo[A-Za-z0-9_-]{{20,80}}$') AS target,
               min(i.value) FILTER (WHERE i.kind = 'linkedin_slug') AS slug
           FROM records r
           JOIN record_identifiers i ON i.record_id = r.id
               AND i.kind IN ('linkedin_member', 'linkedin_slug')
           WHERE r.project_id = $1 AND r.merged_into IS NULL AND r.type = 'person'
             AND ($3::uuid[] IS NULL OR r.id = ANY($3::uuid[]))
             AND NOT EXISTS (SELECT 1 FROM record_values v WHERE v.record_id = r.id
                             AND v.field = 'customer' AND v.value_text = 'yes')
             AND NOT EXISTS (SELECT 1 FROM record_relationships x WHERE x.record_id = r.id
                             AND x.member = $2 AND x.state IN ('connected', 'pending'))
             AND NOT EXISTS (
                 SELECT 1 FROM linkedin_requests q JOIN records m ON m.id = q.record_id
                 WHERE q.project_id = $1 AND COALESCE(m.merged_into, m.id) = r.id
                   AND {_ASKED})
           GROUP BY r.id""",  # noqa: S608 - constant SQL
        project_id,
        member,
        only,
    )
    return {
        row["id"]: {"target": row["target"], "slug": None if row["target"] else row["slug"]}
        for row in rows
        if row["target"] or row["slug"]
    }


async def waiting(conn, project_id: UUID, member: str) -> set[UUID]:
    """The people whose request from the member waits to go out."""

    rows = await conn.fetch(
        """SELECT DISTINCT COALESCE(m.merged_into, m.id) AS person
           FROM linkedin_requests q JOIN records m ON m.id = q.record_id
           WHERE q.project_id = $1 AND q.member = $2 AND q.status IN ('queued', 'sending')""",
        project_id,
        member,
    )
    return {row["person"] for row in rows}


async def pick(
    conn, project_id: UUID, member: str, people: list[UUID], *, request_id: UUID
) -> dict:
    """Queue requests to the people the member chose in People, in a batch of their own,
    behind what the member already queued. The same request ID repeats the same choice."""

    chosen = list(dict.fromkeys(people))
    async with conn.transaction():
        await _asks_lock(conn, project_id)
        repeated = await _repeated(conn, project_id, member, request_id)
        if repeated is not None:
            return repeated
        if not chosen:
            raise RequestError("invalid", "Choose at least one person.")
        if len(chosen) > MAX_PICKED:
            raise RequestError("invalid", f"Choose up to {MAX_PICKED} people at a time.")
        if not (await sending(conn, project_id, member))["on"]:
            raise RequestError("sending_off", "Turn on sending on the LinkedIn card first.")
        targets = await pickable(conn, project_id, member, only=chosen)
        if set(chosen) - set(targets):
            raise RequestError(
                "invalid",
                "Someone you chose can't get a request from you now. Choose again.",
            )
        return await _new_batch(conn, project_id, member, chosen, targets, request_id=request_id)


async def ask(
    conn, project_id: UUID, member: str, people: list[UUID], *, request_id: UUID
) -> dict | None:
    """Queue requests from the member to the people a visitor alert names (rb2b_alerts), in a
    batch of their own, behind what the member already queued. Unlike a member's own choice,
    anyone the member can't ask now is left out rather than refused; None when nobody is left.
    The same request ID repeats the same batch. The caller checks the member's sending is on."""

    chosen = list(dict.fromkeys(people))[:MAX_PICKED]
    async with conn.transaction():
        await _asks_lock(conn, project_id)
        repeated = await _repeated(conn, project_id, member, request_id)
        if repeated is not None:
            return repeated
        if not chosen:
            return None
        targets = await pickable(conn, project_id, member, only=chosen)
        chosen = [person for person in chosen if person in targets]
        if not chosen:
            return None
        return await _new_batch(conn, project_id, member, chosen, targets, request_id=request_id)


async def refused_due(conn, project_id: UUID, member: str) -> list[UUID]:
    """The people LinkedIn refused the member's request to whose time to be asked again has come,
    oldest first. Only requests a member chose or a visitor alert queued: a campaign asks its own
    leads again (`campaigns.next_step`). Nobody closed or handed over since."""

    rows = await conn.fetch(
        """SELECT COALESCE(m.merged_into, m.id) AS person, min(q.ask_again_at) AS due
           FROM linkedin_requests q
           JOIN linkedin_request_batches b ON b.id = q.batch_id
           JOIN records m ON m.id = q.record_id
           JOIN records r ON r.id = COALESCE(m.merged_into, m.id)
           WHERE q.project_id = $1 AND q.member = $2 AND q.status = 'refused'
             AND q.ask_again_at <= now() AND b.campaign_id IS NULL
             AND COALESCE(r.lead_status, 'open') = 'open'
             AND NOT EXISTS (SELECT 1 FROM campaign_enrollments e
                             WHERE e.record_id = r.id AND e.ended_at IS NULL)
             AND NOT EXISTS (
                 SELECT 1 FROM linkedin_requests later JOIN records x ON x.id = later.record_id
                 WHERE later.project_id = $1 AND later.member = $2
                   AND COALESCE(x.merged_into, x.id) = r.id AND later.created_at > q.created_at)
           GROUP BY 1 ORDER BY 2, 1""",
        project_id,
        member,
    )
    return [row["person"] for row in rows]


async def _campaign_people(
    conn, project_id: UUID, member: str, tag: str
) -> tuple[list[UUID], dict[UUID, dict[str, str | None]]]:
    """The open leads with this tag the member hasn't taken out of their line, best ICP fit
    first, then by their `tier NN` tag (tier 01 first, untiered last), and those of them the
    member can ask now (`pickable`). Someone a campaign asked whose request Tin withdrew is left
    out for good: only a member asks them again."""

    rows = await conn.fetch(
        """SELECT r.id FROM records r
           LEFT JOIN record_values fit ON fit.record_id = r.id AND fit.field = 'fit_score'
           LEFT JOIN LATERAL (
               SELECT min(substring(t.tag FROM '([0-9]{1,4})$')::int) AS tier
               FROM record_tags t JOIN records m ON m.id = t.record_id
               WHERE t.project_id = $1 AND COALESCE(m.merged_into, m.id) = r.id
                 AND t.tag ~* '^tier *:? *[0-9]{1,4}$') tier ON true
           WHERE r.project_id = $1 AND r.merged_into IS NULL AND r.type = 'person'
             AND r.lead_status = 'open'
             AND EXISTS (SELECT 1 FROM record_tags t JOIN records m ON m.id = t.record_id
                         WHERE t.project_id = $1 AND t.tag = $3
                           AND COALESCE(m.merged_into, m.id) = r.id)
             AND NOT EXISTS (
                 SELECT 1 FROM linkedin_requests q JOIN records m ON m.id = q.record_id
                 WHERE q.project_id = $1 AND q.member = $2
                   AND COALESCE(m.merged_into, m.id) = r.id AND q.status = 'declined')
             AND NOT EXISTS (
                 SELECT 1 FROM linkedin_requests q JOIN records m ON m.id = q.record_id
                 JOIN linkedin_request_batches b ON b.id = q.batch_id
                 WHERE q.project_id = $1 AND q.withdrawn_at IS NOT NULL
                   AND b.campaign_id IS NOT NULL AND COALESCE(m.merged_into, m.id) = r.id)
           ORDER BY fit.value_number DESC NULLS LAST, tier.tier NULLS LAST,
                    r.created_at, r.id""",
        project_id,
        member,
        tag,
    )
    candidates = [row["id"] for row in rows]
    if not candidates:
        return [], {}
    return candidates, await pickable(conn, project_id, member, only=candidates)


async def campaign_left(conn, project_id: UUID, member: str, tag: str) -> int:
    """How many people with this tag a campaign on the member's LinkedIn can still ask: the
    ones a top-up would pick from, whatever the day's room."""

    candidates, targets = await _campaign_people(conn, project_id, member, tag)
    return sum(1 for person in candidates if person in targets)


async def campaign_batch(
    conn,
    project_id: UUID,
    member: str,
    *,
    campaign_id: UUID,
    tag: str,
    note: str | None,
    request_id: UUID,
    now: datetime,
) -> dict | None:
    """Top up a LinkedIn campaign (outreach.linkedin_campaign): queue requests from the member
    to the people with this tag, best ICP fit first, in a batch of their own behind what the
    member already queued, with the campaign's note. Only a day of sending at a time: the
    member's daily cap less the requests already waiting in their line, so one campaign never
    holds the line for weeks ahead of their reads and People picks. As for a visitor alert's
    (`ask`), anyone the member can't ask now, or took out of their line before, is left out
    rather than refused; None when nobody is left or the line is full. The same request ID
    repeats the same batch. The caller checks the member's sending is on."""

    async with conn.transaction():
        await _asks_lock(conn, project_id)
        repeated = await _repeated(conn, project_id, member, request_id)
        if repeated is not None:
            return repeated
        settings = await sending(conn, project_id, member)
        _attempts, first = await member_attempts(conn, member, now)
        daily, _weekly = _caps(settings)
        waiting_now = await conn.fetchval(
            "SELECT count(*) FROM linkedin_requests WHERE project_id = $1 AND member = $2 "
            "AND status IN ('queued', 'sending')",
            project_id,
            member,
        )
        room = min(daily - waiting_now, MAX_PICKED)
        if room <= 0:
            return None
        candidates, targets = await _campaign_people(conn, project_id, member, tag)
        chosen = [person for person in candidates if person in targets][:room]
        if not chosen:
            return None
        return await _new_batch(
            conn,
            project_id,
            member,
            chosen,
            targets,
            request_id=request_id,
            campaign_id=campaign_id,
            tag=tag,
            note=note,
        )


async def room(conn, project_id: UUID, member: str, now: datetime) -> int:
    """How many more requests fit in the member's line today: their daily cap less
    what already waits."""

    settings = await sending(conn, project_id, member)
    _attempts, first = await member_attempts(conn, member, now)
    daily, _weekly = _caps(settings)
    waiting_now = await conn.fetchval(
        "SELECT count(*) FROM linkedin_requests WHERE project_id = $1 AND member = $2 "
        "AND status IN ('queued', 'sending')",
        project_id,
        member,
    )
    return max(min(daily - waiting_now, MAX_PICKED), 0)


async def sequence_batch(
    conn,
    project_id: UUID,
    member: str,
    *,
    campaign_id: UUID,
    people: list[UUID],
    notes: dict[UUID, str | None],
    request_id: UUID,
    now: datetime,
    limit: int | None = None,
) -> dict | None:
    """Queue the first step of a campaign (outreach.linkedin_campaign): a connection
    request from its sender to these enrolled leads, in the order given, each with their own
    note, in a batch of the campaign's behind what the member already queued. As for a tag
    campaign's top-up, only what fits a day of the member's sending (less with `limit`), and
    anyone the member can't ask now is left out. None when nobody is queued. The same request
    ID repeats the same batch. The caller checks the member's sending is on."""

    async with conn.transaction():
        await _asks_lock(conn, project_id)
        repeated = await _repeated(conn, project_id, member, request_id)
        if repeated is not None:
            return repeated
        space = await room(conn, project_id, member, now)
        if limit is not None:
            space = min(space, limit)
        if space <= 0 or not people:
            return None
        targets = await pickable(conn, project_id, member, only=people)
        chosen = [person for person in people if person in targets][:space]
        if not chosen:
            return None
        return await _new_batch(
            conn,
            project_id,
            member,
            chosen,
            targets,
            request_id=request_id,
            campaign_id=campaign_id,
            notes=notes,
        )


async def latest(conn, project_id: UUID, member: str, person_id: UUID) -> dict | None:
    """The member's newest request to this person that is waiting, went out or may have gone
    out: its ID and status, or None."""

    row = await conn.fetchrow(
        """SELECT q.id, q.status FROM linkedin_requests q JOIN records m ON m.id = q.record_id
           WHERE q.project_id = $1 AND q.member = $2 AND COALESCE(m.merged_into, m.id) = $3
             AND q.status IN ('queued', 'sending', 'sent', 'accepted', 'uncertain')
           ORDER BY q.queued_at DESC NULLS LAST, q.created_at DESC LIMIT 1""",
        project_id,
        member,
        person_id,
    )
    return dict(row) if row else None


async def _repeated(conn, project_id: UUID, member: str, request_id: UUID) -> dict | None:
    """The batch this request ID already queued, if any."""

    repeated = await conn.fetchrow(
        "SELECT * FROM linkedin_request_batches WHERE decision_request_id = $1", request_id
    )
    if repeated is None:
        return None
    if repeated["project_id"] != project_id or repeated["member"] != member:
        raise RequestError("conflict", "This choice was already recorded.")
    queued = await conn.fetchval(
        "SELECT count(*) FROM linkedin_requests WHERE batch_id = $1", repeated["id"]
    )
    return {
        "status": repeated["status"],
        "batch_id": repeated["id"],
        "queued": queued,
        "repeated": True,
    }


async def _new_batch(
    conn,
    project_id: UUID,
    member: str,
    chosen: list[UUID],
    targets: dict[UUID, dict[str, str | None]],
    *,
    request_id: UUID,
    run_id: UUID | None = None,
    campaign_id: UUID | None = None,
    tag: str | None = None,
    note: str | None = None,
    notes: dict[UUID, str | None] | None = None,
) -> dict:
    """A batch of the member's, approved at once, with a queued request to each person. A
    campaign's batch records the campaign and the tag it asked, and its requests carry the
    campaign's note: one for all (`note`), or each person's own (`notes`)."""

    batch_id = uuid4()
    decided_at = await conn.fetchval(
        """INSERT INTO linkedin_request_batches (id, project_id, member, status, decided_at,
               decision_request_id, source_run_id, campaign_id, tag)
           VALUES ($1, $2, $3, 'approved', now(), $4, $5, $6, $7) RETURNING decided_at""",
        batch_id,
        project_id,
        member,
        request_id,
        run_id,
        campaign_id,
        tag,
    )
    # Requests go in the order they were queued: here, the order chosen.
    for offset, record_id in enumerate(chosen):
        queued_at = decided_at + timedelta(milliseconds=offset)
        if notes is not None:
            note = notes.get(record_id)
        # Someone proposed in an older batch, from when members approved in Decisions, moves over.
        moved = await conn.fetchval(
            """UPDATE linkedin_requests q SET batch_id = $3, record_id = $4,
                   status = 'queued', queued_at = $5, note = $6
               FROM records m
               WHERE m.id = q.record_id AND q.project_id = $1 AND q.member = $2
                 AND q.status = 'proposed' AND COALESCE(m.merged_into, m.id) = $4
               RETURNING true""",
            project_id,
            member,
            batch_id,
            record_id,
            queued_at,
            note,
        )
        if not moved:
            await conn.execute(
                """INSERT INTO linkedin_requests (id, project_id, batch_id, record_id,
                       member, target, slug, status, queued_at, note)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, 'queued', $8, $9)""",
                uuid4(),
                project_id,
                batch_id,
                record_id,
                member,
                targets[record_id]["target"],
                targets[record_id]["slug"],
                queued_at,
                note,
            )
    return {"status": "approved", "batch_id": batch_id, "queued": len(chosen), "repeated": False}


async def unpick(conn, batch_id: UUID) -> bool:
    """Undo a batch whose sending run never started: it goes, and its people can be asked
    again. Anyone it took from an older proposed batch goes back there. Returns whether
    anything changed."""

    batch = await conn.fetchrow(
        "SELECT * FROM linkedin_request_batches WHERE id = $1 FOR UPDATE", batch_id
    )
    if batch is None or batch["status"] != "approved" or batch["send_run_id"] is not None:
        return False
    if await conn.fetchval(
        """SELECT EXISTS (SELECT 1 FROM linkedin_requests WHERE batch_id = $1
           AND (attempted_at IS NOT NULL OR status <> 'queued'))""",
        batch_id,
    ):
        return False
    # The batch wrote its own requests as it was made; older ones were proposed before.
    await conn.execute(
        """UPDATE linkedin_requests SET status = 'proposed', queued_at = NULL, batch_id = b.id
           FROM linkedin_request_batches b
           WHERE linkedin_requests.batch_id = $1 AND linkedin_requests.created_at < $2
             AND b.project_id = $3 AND b.member = $4 AND b.status = 'open'""",
        batch_id,
        batch["decided_at"],
        batch["project_id"],
        batch["member"],
    )
    await conn.execute("DELETE FROM linkedin_request_batches WHERE id = $1", batch_id)
    return True


async def plan(conn, project_id: UUID, member: str, request_ids: list, now: datetime) -> list:
    """When each of these requests would go, after everything the member already queued."""

    settings = await sending(conn, project_id, member)
    attempts, first = await member_attempts(conn, member, now)
    queued = [
        row["id"]
        for row in await conn.fetch(
            "SELECT id FROM linkedin_requests WHERE member = $1 AND status = 'queued' "
            "ORDER BY queued_at, id",
            member,
        )
    ]
    mine = set(request_ids)
    ahead = [request_id for request_id in queued if request_id not in mine]
    return projection(now, settings, attempts, [*ahead, *request_ids], first=first)[len(ahead) :]


# What the member sees: this week, and what waits.


async def week(conn, project_id: UUID, member: str, now: datetime) -> dict:
    settings = await sending(conn, project_id, member)
    zone = ZoneInfo(settings["timezone"])
    local = now.astimezone(zone)
    monday = _at(local.date() - timedelta(days=local.weekday()), 0, zone)
    row = await conn.fetchrow(
        """SELECT
               count(*) FILTER (WHERE status IN ('sent', 'accepted', 'not_pending')
                                AND sent_at >= $3) AS sent,
               count(*) FILTER (WHERE status = 'accepted'
                                AND COALESCE(accepted_at, settled_at) >= $3) AS accepted,
               count(*) FILTER (WHERE status = 'queued') AS queued,
               count(*) FILTER (WHERE status = 'sent' AND settled_at IS NULL) AS pending
           FROM linkedin_requests WHERE project_id = $1 AND member = $2""",
        project_id,
        member,
        monday,
    )
    queued = [
        r["id"]
        for r in await conn.fetch(
            "SELECT id FROM linkedin_requests WHERE member = $1 AND status = 'queued' "
            "ORDER BY queued_at, id LIMIT 1",
            member,
        )
    ]
    next_send = None
    if queued and settings["on"] and not settings["held"]:
        attempts, first = await member_attempts(conn, member, now)
        next_send = next_slot(now, settings, attempts, queued[0], first=first)
    return {
        **{key: row[key] for key in ("sent", "accepted", "queued", "pending")},
        "next_send": next_send,
    }


# One line per member: the run already sending a member's requests sends the next batch too.


async def _line_lock(conn, project_id: UUID, member: str) -> None:
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
        f"linkedin-line:{project_id}:{member}",
    )


async def sending_run(conn, batch_id: UUID) -> UUID | None:
    """The run that sends this approved batch, or None when a new one should start.

    A batch joins the member's run on the project while that run still has requests waiting,
    so they go after the ones it holds. A run with none left is finishing, so a new run
    starts instead. Call in a transaction and record a new run on the batch before it
    commits: the member's line stays locked until then, so two batches at once still share
    one run."""

    batch = await conn.fetchrow(
        "SELECT * FROM linkedin_request_batches WHERE id = $1 FOR UPDATE", batch_id
    )
    if batch is None or batch["send_run_id"] is not None:
        return batch["send_run_id"] if batch else None
    await _line_lock(conn, batch["project_id"], batch["member"])
    run_id = await conn.fetchval(
        """SELECT b.send_run_id FROM linkedin_request_batches b
           JOIN workflow_runs w ON w.id = b.send_run_id
           JOIN linkedin_requests q ON q.batch_id = b.id
           WHERE b.project_id = $1 AND b.member = $2 AND w.status IN ('pending', 'running')
             AND q.status = 'queued'
           ORDER BY w.created_at DESC LIMIT 1""",
        batch["project_id"],
        batch["member"],
    )
    if run_id is not None:
        await conn.execute(
            "UPDATE linkedin_request_batches SET send_run_id = $2 WHERE id = $1", batch_id, run_id
        )
    return run_id


# What a sending run does next. It sends every batch it holds (`send_run_id`).


async def next_step(conn, run_id: UUID, now: datetime) -> dict:
    """Send the run's next request, wait, or finish once nothing is left to send.

    Returns {"action": "send", "request_id"}, {"action": "wait", "seconds"} or
    {"action": "done"}. Requests go in the order they were queued. Sending waits while the
    member's sending is off or paused; a wait is never longer than six hours, so a change is
    noticed. Decided under the member's line lock, so a batch never joins a run that has just
    finished. Who accepted is read by the member's LinkedIn reads, not here (`reading_due`);
    runs from before that asked for {"action": "check"}.
    """

    async with conn.transaction():
        held = await conn.fetchrow(
            """SELECT DISTINCT project_id, member FROM linkedin_request_batches
               WHERE send_run_id = $1""",
            run_id,
        )
        if held is None:
            return {"action": "done"}
        await _line_lock(conn, held["project_id"], held["member"])
        queued = await conn.fetchrow(
            """SELECT q.id FROM linkedin_requests q
               JOIN linkedin_request_batches b ON b.id = q.batch_id
               WHERE b.send_run_id = $1 AND q.status = 'queued'
               ORDER BY q.queued_at, q.id LIMIT 1""",
            run_id,
        )
        if queued is None:
            return {"action": "done"}
        settings = await sending(conn, held["project_id"], held["member"])
        if not settings["on"] or settings["held"]:
            return {"action": "wait", "seconds": 6 * 3600}
        attempts, first = await member_attempts(conn, held["member"], now)
        checked = await last_check(conn, held["member"])
        slot = next_slot(now, settings, attempts, queued["id"], first=first, checked=checked)
        if slot is None:
            return {"action": "wait", "seconds": 6 * 3600}
        if slot <= now + timedelta(seconds=30):
            return {"action": "send", "request_id": str(queued["id"])}
        return {"action": "wait", "seconds": _seconds(slot - now)}


def _seconds(delta: timedelta) -> int:
    return max(30, min(6 * 3600, math.ceil(delta.total_seconds())))


async def reserve(conn, request_id: UUID, now: datetime) -> dict:
    """Under the member's lock: the request's turn has come, so mark it attempted before the
    send, or say how long to wait. Returns {"go": True, ...} or {"wait": seconds}."""

    request = await conn.fetchrow("SELECT * FROM linkedin_requests WHERE id = $1", request_id)
    if request is None or request["status"] not in {"queued", "sending"}:
        return {"skip": True}
    details = {
        "go": True,
        "project_id": request["project_id"],
        "record_id": request["record_id"],
        "member": request["member"],
        "target": request["target"],
        "batch_id": request["batch_id"],
    }
    if request["status"] == "sending":
        # Reserved before an interruption: its turn was already taken and counted.
        return details
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
        f"linkedin-requests:{request['member']}",
    )
    # Someone marked a customer since it was queued isn't asked.
    if await conn.fetchval(
        """SELECT EXISTS (SELECT 1 FROM records m JOIN record_values v
                          ON v.record_id = COALESCE(m.merged_into, m.id)
                          WHERE m.id = $1 AND v.field = 'customer' AND v.value_text = 'yes')""",
        request["record_id"],
    ):
        await conn.execute(
            """UPDATE linkedin_requests SET status = 'declined', settled_at = now()
               WHERE id = $1 AND status = 'queued'""",
            request_id,
        )
        return {"skip": True}
    settings = await sending(conn, request["project_id"], request["member"])
    if not settings["on"] or settings["held"]:
        return {"wait": 6 * 3600}
    attempts, first = await member_attempts(conn, request["member"], now)
    checked = await last_check(conn, request["member"])
    slot = next_slot(now, settings, attempts, request_id, first=first, checked=checked)
    if slot is None or slot > now + timedelta(seconds=60):
        return {"wait": _seconds((slot or now + timedelta(hours=6)) - now)}
    # Only a request still waiting goes: one cancelled meanwhile stays cancelled.
    if not await conn.fetchval(
        """UPDATE linkedin_requests SET status = 'sending', attempted_at = $2
           WHERE id = $1 AND status = 'queued' RETURNING true""",
        request_id,
        now,
    ):
        return {"skip": True}
    return details


async def still_askable(conn, request_id: UUID) -> str | None:
    """Checked again once a profile ID lookup may have merged the person with someone Tin
    already knew: None to send, "skip" (they're gone, a customer, asked not to be
    contacted, or someone on the project already asked them; the request reads as declined), or
    "connected" / "invited" (the member's own relationship with them says so)."""

    request = await conn.fetchrow("SELECT * FROM linkedin_requests WHERE id = $1", request_id)
    person = await records.current(conn, request["project_id"], request["record_id"])
    reason = None
    if person is None:
        reason = "skip"
    else:
        state = await conn.fetchval(
            "SELECT state FROM record_relationships WHERE record_id = $1 AND member = $2",
            person,
            request["member"],
        )
        if state in ("connected", "pending"):
            return "connected" if state == "connected" else "invited"
        if await conn.fetchval(
            f"""SELECT EXISTS (SELECT 1 FROM record_values WHERE record_id = $1
                              AND field = 'customer' AND value_text = 'yes')
                   OR EXISTS (SELECT 1 FROM records WHERE id = $1
                              AND close_reason = 'dont_contact')
                   OR EXISTS (SELECT 1 FROM linkedin_requests q JOIN records m
                              ON m.id = q.record_id
                              WHERE q.project_id = $2 AND q.id <> $3
                                AND COALESCE(m.merged_into, m.id) = $1
                                AND {_ASKED})""",  # noqa: S608 - constant SQL
            person,
            request["project_id"],
            request_id,
        ):
            reason = "skip"
    if reason:
        await conn.execute(
            """UPDATE linkedin_requests SET status = 'declined', settled_at = now()
               WHERE id = $1 AND status IN ('queued', 'sending')""",
            request_id,
        )
    return reason


async def cancel(conn, project_id: UUID, member: str, person_id: UUID) -> int:
    """Take the member's request to this person out of the queue before it goes. It reads as
    declined, so they can be chosen again; one LinkedIn is being asked right now can't be."""

    cancelled = await conn.fetch(
        """UPDATE linkedin_requests q SET status = 'declined', settled_at = now()
           FROM records m
           WHERE m.id = q.record_id AND q.project_id = $1 AND q.member = $2
             AND COALESCE(m.merged_into, m.id) = $3 AND q.status = 'queued'
           RETURNING q.id""",
        project_id,
        member,
        person_id,
    )
    if cancelled:
        return len(cancelled)
    if person_id in await waiting(conn, project_id, member):
        raise RequestError("conflict", "Tin is sending this request right now.")
    raise RequestError("not_found", "No request to them is waiting to go out.")


async def queued(conn, project_id: UUID, member: str, person_id: UUID, now: datetime):
    """The member's request to this person waiting to go out: when they queued it and when it
    would go (None while sending is off or paused), or None without one."""

    row = await conn.fetchrow(
        """SELECT q.id, q.status, q.queued_at FROM linkedin_requests q
           JOIN records m ON m.id = q.record_id
           WHERE q.project_id = $1 AND q.member = $2 AND COALESCE(m.merged_into, m.id) = $3
             AND q.status IN ('queued', 'sending')
           ORDER BY q.queued_at, q.id LIMIT 1""",
        project_id,
        member,
        person_id,
    )
    if row is None:
        return None
    found = {"queued_at": row["queued_at"], "sending": row["status"] == "sending", "at": None}
    settings = await sending(conn, project_id, member)
    if found["sending"] or not settings["on"] or settings["held"]:
        return found
    attempts, first = await member_attempts(conn, member, now)
    ahead = [
        item["id"]
        for item in await conn.fetch(
            "SELECT id FROM linkedin_requests WHERE member = $1 AND status = 'queued' "
            "AND (queued_at, id) <= ($2, $3) ORDER BY queued_at, id",
            member,
            row["queued_at"],
            row["id"],
        )
    ]
    slots = projection(now, settings, attempts, ahead, first=first)
    found["at"] = slots[-1] if len(slots) == len(ahead) else None
    return found


async def drop_waiting(conn, project_id: UUID, person_id: UUID) -> int:
    """Someone just marked a customer, or merged with a lead who is closed, isn't asked: every
    member's request to them that is still waiting reads as declined."""

    result = await conn.execute(
        """UPDATE linkedin_requests q SET status = 'declined', settled_at = now()
           FROM records m
           WHERE m.id = q.record_id AND q.project_id = $1
             AND COALESCE(m.merged_into, m.id) = $2 AND q.status = 'queued'""",
        project_id,
        person_id,
    )
    return int(result.split()[-1])


def refusal_line(error: Any) -> str | None:
    """LinkedIn's answer to a request it refused (linkedin_invitations.Refusal), in a few words:
    "HTTP 400 CANT_RESEND_YET"."""

    return " ".join(filter(None, (f"HTTP {error.status}", error.code)))[:120] if error else None


async def settle(
    conn,
    request_id: UUID,
    outcome: str,
    *,
    run_id: UUID,
    invitation: str | None = None,
    refusal: str | None = None,
) -> str:
    """Record what one send came to on the request and on the person. Returns its status.

    Someone LinkedIn refuses the first time can be asked again REASK_DAYS later; a second
    refusal is final."""

    request = await conn.fetchrow("SELECT * FROM linkedin_requests WHERE id = $1", request_id)
    status = {
        "sent": "sent",
        "connected": "connected",
        "invited": "invited",
        "unknown_person": "unknown_person",
        "refused": "refused",
        "uncertain": "uncertain",
    }.get(outcome)
    if outcome == "limit" or (outcome in PAUSES and outcome != "refused"):
        # Nothing went out: the request waits its turn again.
        await conn.execute(
            "UPDATE linkedin_requests SET status = 'queued', attempted_at = NULL WHERE id = $1",
            request_id,
        )
        return "queued"
    if status is None:
        status = "uncertain"
    now = datetime.now(UTC)
    await conn.execute(
        """UPDATE linkedin_requests SET status = $2::text, invitation = $3::text,
               sent_at = CASE WHEN $2::text = 'sent' THEN $4::timestamptz END,
               settled_at = CASE WHEN $2::text IN ('connected', 'invited', 'unknown_person',
                                                    'refused')
                                 THEN $4::timestamptz END
           WHERE id = $1""",
        request_id,
        status,
        invitation,
        now,
    )
    if status == "refused":
        await conn.execute(
            """UPDATE linkedin_requests q SET refusal = $2,
                   ask_again_at = CASE WHEN NOT EXISTS (
                       SELECT 1 FROM linkedin_requests o
                       JOIN records mine ON mine.id = q.record_id
                       JOIN records theirs ON theirs.id = o.record_id
                       WHERE o.id <> q.id AND o.project_id = q.project_id
                         AND o.member = q.member AND o.status = 'refused'
                         AND COALESCE(theirs.merged_into, theirs.id)
                             = COALESCE(mine.merged_into, mine.id))
                   THEN $3::timestamptz END
               WHERE q.id = $1""",
            request_id,
            refusal,
            now + timedelta(days=REASK_DAYS),
        )
    relationship = {"sent": "pending", "invited": "pending", "connected": "connected"}.get(status)
    if relationship:
        # LinkedIn said they were connected already: nothing was accepted.
        await _relationship(conn, request, relationship, run_id, source="profile_read")
    if status == "sent":
        await records.add_event(
            conn,
            request["project_id"],
            request["record_id"],
            kind="invited",
            event_key=f"linkedin:invited:{request['id']}",
            occurred_at=now,
            detail={"member": request["member"]},
            run_id=run_id,
        )
    return status


async def awaiting_answer(conn, project_id: UUID, member: str) -> set[UUID]:
    """The people a request of the member's went out to and who haven't answered as far as
    Tin knows."""

    rows = await conn.fetch(
        """SELECT DISTINCT COALESCE(m.merged_into, m.id) AS person
           FROM linkedin_requests q JOIN records m ON m.id = q.record_id
           WHERE q.project_id = $1 AND q.member = $2 AND q.status IN ('sent', 'uncertain')""",
        project_id,
        member,
    )
    return {row["person"] for row in rows}


async def _accepted_event(conn, request, record_id: UUID, member: str, run_id: UUID) -> None:
    """The person's history says they accepted, on LinkedIn's date when Tin has it."""

    try:
        await records.add_event(
            conn,
            request["project_id"],
            record_id,
            kind="accepted",
            event_key=f"linkedin:accepted:{request['id']}",
            occurred_at=request["accepted_at"] or datetime.now(UTC),
            detail={"member": member},
            run_id=run_id,
        )
    except records.RecordError as error:
        if error.code != "record_gone":
            raise


async def connected_now(
    conn,
    project_id: UUID,
    member: str,
    record_id: UUID,
    *,
    run_id: UUID,
    connected_at: datetime | None = None,
) -> int:
    """The member's connections list shows this person: a request of theirs that went out to
    them was accepted, however long ago it went, on the day LinkedIn gives (`connected_at`).
    Returns how many requests that settles."""

    rows = await conn.fetch(
        """UPDATE linkedin_requests q SET status = 'accepted', settled_at = now(),
               sent_at = COALESCE(q.sent_at, q.attempted_at),
               -- LinkedIn's day, unless it gave none or one before the request (they were
               -- connected already).
               accepted_at = CASE WHEN $4::timestamptz >= COALESCE(q.sent_at, q.attempted_at)
                        - interval '1 day'
                   THEN GREATEST($4::timestamptz, COALESCE(q.sent_at, q.attempted_at)) END
           FROM records m
           WHERE m.id = q.record_id AND q.project_id = $1 AND q.member = $2
             AND COALESCE(m.merged_into, m.id) = $3 AND q.status IN ('sent', 'uncertain')
           RETURNING q.*""",
        project_id,
        member,
        record_id,
        connected_at,
    )
    for row in rows:
        await _accepted_event(conn, row, record_id, member, run_id)
    return len(rows)


async def date_accepts(conn, project_id: UUID, member: str, connected: dict[UUID, datetime]) -> int:
    """Give accepted requests LinkedIn's date where Tin only knew when it noticed: the daily
    read says that someone accepted, not when. `connected` is each person on the member's
    connections list with the day LinkedIn gives. Returns how many it dated."""

    if not connected:
        return 0
    rows = await conn.fetch(
        """UPDATE linkedin_requests q SET accepted_at = GREATEST(c.at, q.sent_at)
           FROM records m, unnest($3::uuid[], $4::timestamptz[]) AS c(person, at)
           WHERE m.id = q.record_id AND q.project_id = $1 AND q.member = $2
             AND COALESCE(m.merged_into, m.id) = c.person AND q.status = 'accepted'
             AND q.accepted_at IS NULL AND c.at >= q.sent_at - interval '1 day'
           RETURNING q.id, q.accepted_at""",
        project_id,
        member,
        list(connected),
        list(connected.values()),
    )
    for row in rows:
        await conn.execute(
            "UPDATE record_events SET occurred_at = $3 WHERE project_id = $1 AND event_key = $2",
            project_id,
            f"linkedin:accepted:{row['id']}",
            row["accepted_at"],
        )
    return len(rows)


async def accepted_from_list(
    conn, project_id: UUID, member: str, listed: dict[str, datetime | None], *, run_id: UUID
) -> int:
    """The newest connections on the member's list, by profile ID with the day LinkedIn gives:
    each request of the member's that went out (or may have) to one of them was accepted. Only
    those requests change; the daily read still settles the rest. Returns how many were
    accepted."""

    if not listed:
        return 0
    rows = await conn.fetch(
        """UPDATE linkedin_requests q SET status = 'accepted', settled_at = now(),
               sent_at = COALESCE(q.sent_at, q.attempted_at),
               -- LinkedIn's day, unless it gave none or one before the request (they were
               -- connected already).
               accepted_at = CASE WHEN c.at >= COALESCE(q.sent_at, q.attempted_at)
                        - interval '1 day'
                   THEN GREATEST(c.at, COALESCE(q.sent_at, q.attempted_at)) END
           FROM unnest($3::text[], $4::timestamptz[]) AS c(target, at)
           WHERE q.project_id = $1 AND q.member = $2 AND q.status IN ('sent', 'uncertain')
             AND q.target = c.target
           RETURNING q.*""",
        project_id,
        member,
        list(listed),
        list(listed.values()),
    )
    for request in rows:
        await _relationship(conn, request, "connected", run_id)
        await _accepted_event(conn, request, request["record_id"], member, run_id)
    return len(rows)


async def _relationship(
    conn, request, value: str, run_id: UUID, *, source: str = "request_accepted"
) -> None:
    try:
        await records.set_relationship(
            conn,
            request["project_id"],
            request["record_id"],
            request["member"],
            value,
            set_by=str(run_id),
            degree_source=source,
        )
    except records.RecordError as error:
        if error.code != "record_gone":
            raise


# Who accepted. The member's own LinkedIn reads (profile viewers, daily, and engagers) read it
# once a day while any of their requests on the project waits for an answer.


async def checking(conn, project_id: UUID, member: str, now: datetime) -> list[dict]:
    """The member's requests on the project still waiting for an answer, at most 20: never read
    first, then the least recently read, so every waiting request comes round however many
    wait. Those past three weeks stop being read."""

    await conn.execute(
        """UPDATE linkedin_requests SET settled_at = now()
           WHERE project_id = $1 AND member = $2 AND status IN ('sent', 'uncertain')
             AND settled_at IS NULL AND attempted_at < $3""",
        project_id,
        member,
        now - timedelta(days=CHECK_DAYS),
    )
    rows = await conn.fetch(
        """SELECT id, target, status FROM linkedin_requests
           WHERE project_id = $1 AND member = $2 AND status IN ('sent', 'uncertain')
             AND settled_at IS NULL
           ORDER BY checked_at NULLS FIRST, attempted_at, id LIMIT 20""",
        project_id,
        member,
    )
    return [dict(row) for row in rows]


async def reading_due(conn, project_id: UUID, member: str, now: datetime) -> bool:
    """Whether a LinkedIn read of the member's should read who accepted: a request of theirs
    waits for an answer, and the last read was about a day ago, or never."""

    last = await conn.fetchval(
        "SELECT max(checked_at) FROM linkedin_request_batches WHERE project_id = $1 "
        "AND member = $2",
        project_id,
        member,
    )
    if last is not None and last > now - READ_EVERY:
        return False
    return await conn.fetchval(
        """SELECT EXISTS (SELECT 1 FROM linkedin_requests
                          WHERE project_id = $1 AND member = $2
                            AND status IN ('sent', 'uncertain') AND settled_at IS NULL
                            AND attempted_at >= $3)""",
        project_id,
        member,
        now - timedelta(days=CHECK_DAYS),
    )


READS = ("quick", "daily")


async def read_went(
    conn, project_id: UUID, member: str, read: str, reason: str | None = None
) -> None:
    """Note how a read of who accepted went for the member on the project: the quick read or
    the daily one, and why it couldn't read when it couldn't (a lapsed session, an error code,
    no run to bill). ops_watch reads these."""

    if read not in READS:
        raise ValueError(read)
    if reason is None:
        sql = f"""INSERT INTO linkedin_accept_reads (project_id, member, {read}_ok_at)
                  VALUES ($1, $2, now())
                  ON CONFLICT (project_id, member) DO UPDATE SET {read}_ok_at = now()"""  # noqa: S608
        await conn.execute(sql, project_id, member)
        return
    sql = f"""INSERT INTO linkedin_accept_reads
                  (project_id, member, {read}_failed_at, {read}_reason)
              VALUES ($1, $2, now(), $3)
              ON CONFLICT (project_id, member) DO UPDATE
                  SET {read}_failed_at = now(), {read}_reason = $3"""  # noqa: S608
    await conn.execute(sql, project_id, member, reason[:60])


async def read_at(conn, project_id: UUID, member: str, now: datetime) -> None:
    """Note that Tin read who accepted, or tried to, at the time the read was decided."""

    await conn.execute(
        "UPDATE linkedin_request_batches SET checked_at = $3 WHERE project_id = $1 "
        "AND member = $2 AND status = 'approved'",
        project_id,
        member,
        now,
    )


async def checked(
    conn, project_id: UUID, member: str, states: dict[str, str], now: datetime, *, run_id: UUID
) -> dict:
    """Record a relationship read by the run `run_id`: accepted, still pending, or no longer
    pending. Each waiting request the read asked about is stamped read (`checked_at`), so the
    next read asks about others first."""

    counts = {"accepted": 0, "pending": 0, "ended": 0}
    rows = await conn.fetch(
        """UPDATE linkedin_requests SET checked_at = $4
           WHERE project_id = $1 AND member = $2 AND status IN ('sent', 'uncertain')
             AND settled_at IS NULL AND target = ANY($3::text[])
           RETURNING id, target, status""",
        project_id,
        member,
        sorted(states),
        now,
    )
    for row in rows:
        state = states.get(row["target"])
        request = await conn.fetchrow("SELECT * FROM linkedin_requests WHERE id = $1", row["id"])
        if state == "connected":
            await conn.execute(
                "UPDATE linkedin_requests SET status = 'accepted', settled_at = now(), "
                "sent_at = COALESCE(sent_at, attempted_at) WHERE id = $1",
                row["id"],
            )
            await _relationship(conn, request, "connected", run_id)
            try:
                await records.add_event(
                    conn,
                    request["project_id"],
                    request["record_id"],
                    kind="accepted",
                    event_key=f"linkedin:accepted:{request['id']}",
                    occurred_at=datetime.now(UTC),
                    detail={"member": request["member"]},
                    run_id=run_id,
                )
            except records.RecordError as error:
                if error.code != "record_gone":
                    raise
            counts["accepted"] += 1
        elif state == "invited":
            if row["status"] == "uncertain":
                # It went out after all.
                await conn.execute(
                    "UPDATE linkedin_requests SET status = 'sent', sent_at = attempted_at "
                    "WHERE id = $1",
                    row["id"],
                )
                await _relationship(conn, request, "pending", run_id)
            counts["pending"] += 1
        elif state == "none":
            # Sent and no longer pending (declined or withdrawn), or uncertain and never sent.
            await conn.execute(
                "UPDATE linkedin_requests SET status = $2, settled_at = now() WHERE id = $1",
                row["id"],
                "not_pending" if row["status"] == "sent" else "not_sent",
            )
            await _relationship(conn, request, "none", run_id)
            counts["ended"] += 1
    await read_at(conn, project_id, member, now)
    return counts
