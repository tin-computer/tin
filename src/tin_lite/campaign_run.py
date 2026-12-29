"""The daily run of a member's LinkedIn campaigns (`outreach.linkedin_campaign`).

One run per sender walks every active campaign row whose sender is the run's account. Code
owns the order and the checks; a model call is made only where a step needs
judgment:

1. enroll: a campaign that takes a People tag gets its tag's next people, best fit first. The
   other open leads no campaign has yet are read best fit first, and the model puts each
   in one of the sender's campaigns or leaves them out, with a one-line reason. Code refuses a
   customer, a lead that isn't open, anyone a member took out of a campaign, anyone the sender
   can't ask or write to, and never moves a lead a member placed;
2. requests: leads due their connection request get one in the sender's line, with the first
   step's note filled for each; the sender's own `social.linkedin_requests` run sends them
   under its caps and hours. How many a week is the model's to set inside the sender's caps
   (`target_of`), lower after LinkedIn's limit or a warning, many unanswered requests or few
   accepted; code holds the ceiling and keeps each change in `linkedin_sending_events`;
3. who accepted, then the sender's inbox, into the threads of the campaigns' people only;
4. replies: a lead who wrote back leaves the campaign at once; the model reads the thread and
   hands the lead over, or closes them with a reason when the reply says so;
5. messages: leads due a message get the step's saved words, filled for them and, where the
   campaign says so, adapted to the person by the model inside what was saved. Code checks the
   result and keeps the words before anything is sent. A follow-up goes only when the inbox
   was read in this run;
6. the messages are sent one at a time under the account's message pacing
   (`linkedin_messages_store`); what doesn't fit today's hours waits for the next run;
7. the run's report goes to Files, and its summary to the saved workflow's channels: the last
   whole days and each campaign so far, counted by outreach_numbers like every other surface.

Where a lead stands is derived from what went out (`campaigns.next_step`), so a run that stops
half way leaves nothing to repair. Only counts and Tin's own sentences pass through Temporal;
names and words stay in Postgres and Files.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from tin_lite import campaigns, people_intent
from tin_lite import linkedin_messages_store as messages
from tin_lite import linkedin_requests as requests
from tin_lite import outreach_numbers as numbers
from tin_lite import people_records as records
from tin_lite.connection_collection import ACCOUNT_FIELD
from tin_lite.domain import LINKEDIN_CAMPAIGN_WORKFLOW_NAME
from tin_lite.linkedin_invitations import NOTE_LIMIT
from tin_lite.linkedin_messages import MESSAGE_LIMIT
from tin_lite.model_providers import ModelCapability, ModelRoute, ProviderName, ReasoningEffort

KEY = LINKEDIN_CAMPAIGN_WORKFLOW_NAME
WORKFLOW_ID = UUID("3d9a1c64-52be-4f0a-8c1e-7b6f2d4a9e15")
FOLDER = "people/linkedin-campaigns"
REPORT_LIMIT = 2_000_000
INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "project_id": {"type": "string", "format": "uuid"},
        "account": ACCOUNT_FIELD,
    },
    "required": ["project_id"],
}
ROUTE = ModelRoute(
    key=LINKEDIN_CAMPAIGN_WORKFLOW_NAME,
    provider=ProviderName.GEMINI,
    model="gemini-4-neon",
    capabilities=frozenset(
        {ModelCapability.TEXT, ModelCapability.JSON_SCHEMA, ModelCapability.REASONING_EFFORT}
    ),
)
REASONING = ReasoningEffort.MEDIUM
MODEL_SECONDS = 180
MAX_OUTPUT_TOKENS = 16_000
# Leads one run reads for enrollment, and how far ahead of the sender's sending it enrolls: a
# week of their requests, so a campaign's line never runs months ahead of what leads do next.
ENROLL_READ = 40
ENROLL_AHEAD_DAYS = 7
# Replies one run reads and judges: a runaway guard well above a day's replies.
REPLIES_READ = 50
THREAD_READ = 12
REASON_CHARS = 200
# How far back a run reads the sender's inbox for replies, as a tag campaign's does.
REPLY_DAYS = 14
# A message that wouldn't be due inside this is left for the next run instead of holding the
# run open overnight.
SEND_WAIT = timedelta(hours=3)
# Days ahead `message_starts` looks: past a weekend and a week at the weekly cap.
DAYS_AHEAD = 10
# Pacing: after one of these the sender's campaigns queue half a day of requests for a week.
# LinkedIn's weekly limit holds sending for a week first, so its slow week starts after that.
SLOW_DAYS = 7
# How far back LinkedIn's limits and warnings are counted for the week's target.
TROUBLE_DAYS = 28
# A week's target is spread over all of its days: requests go out on weekends too.
SEND_DAYS = 7
# A campaign with nobody left to write to and nothing new for this long is finished.
FINISH_DAYS = 14
SLOW_SHARE = 0.5
# Requests out with no answer (every project) past which the campaigns slow down: LinkedIn
# limits open invitations. See `pending_high`.
PENDING_HIGH = 300
# The share of requests accepted, of those sent 7 to 35 days ago, under which they slow down.
ACCEPTED_LOW = 0.15
ACCEPTED_SAMPLE = 30


# ---- the sender's campaigns -------------------------------------------------------------------


async def active(conn, project_id: UUID, sender: str) -> list[dict[str, Any]]:
    """The sender's campaigns a run sends for: active, with a sequence. Oldest first, each
    with its saved `steps`."""

    rows = await conn.fetch(
        """SELECT * FROM campaigns WHERE project_id = $1 AND sender = $2
             AND status = 'active' AND sequence_version > 0
           ORDER BY created_at, id""",
        project_id,
        sender,
    )
    found = []
    for row in rows:
        campaign = dict(row)
        campaign["steps"] = await campaigns.steps(conn, campaign)
        if campaign["steps"]:
            found.append(campaign)
    return found


def digest_of(found: list[dict[str, Any]]) -> str:
    """The sender's campaigns as a lead was judged against them: which, and which version of
    each one's sequence."""

    text = "|".join(f"{c['id']}:{c['sequence_version']}" for c in found)
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def opens_with_request(campaign: dict[str, Any]) -> bool:
    return campaign["steps"][0]["kind"] == "connection_request"


# ---- pacing ------------------------------------------------------------------------------------


def slowed_by_limit(events: list[dict[str, Any]], now: datetime) -> bool:
    """Whether LinkedIn's weekly limit still slows the sender: for a week after sending could
    go again, which is when the hold ended or the member resumed before that."""

    resumed = [event["at"] for event in events if event["kind"] == "resumed"]
    return any(
        now
        < min([event["at"] + requests.LIMIT_HOLD, *(at for at in resumed if at > event["at"])])
        + timedelta(days=SLOW_DAYS)
        for event in events
        if event["kind"] == "limit_hit"
    )


async def signals(conn, project_id: UUID, sender: str, now: datetime) -> dict[str, Any]:
    """What a week's target is decided from: the sender's ceilings, what went out and came
    back, LinkedIn's limits and warnings, and the target in force."""

    settings = await requests.sending(conn, project_id, sender)
    events = await requests.sending_events(conn, sender, now - timedelta(days=TROUBLE_DAYS))
    trouble = [event for event in events if event["kind"] in ("limit_hit", "warning")]
    week = now - timedelta(days=SLOW_DAYS)
    zone = ZoneInfo(settings["timezone"])
    first_day = now.astimezone(zone).date() - timedelta(days=SEND_DAYS - 1)
    row = await conn.fetchrow(
        """SELECT count(*) FILTER (WHERE status = 'sent') AS pending,
               count(*) FILTER (WHERE status IN ('queued', 'sending')) AS waiting,
               count(*) FILTER (WHERE sent_at >= $3) AS week,
               count(*) FILTER (WHERE sent_at >= $4) AS this_week,
               count(*) FILTER (WHERE sent_at BETWEEN $2 AND $3
                                AND status IN ('sent', 'accepted', 'not_pending')) AS asked,
               count(*) FILTER (WHERE sent_at BETWEEN $2 AND $3
                                AND status = 'accepted') AS accepted
           FROM linkedin_requests WHERE member = $1""",
        sender,
        now - timedelta(days=35),
        week,
        requests._at(first_day, 0, zone),
    )
    last = await conn.fetchrow(
        """SELECT at, detail FROM linkedin_sending_events
           WHERE member = $1 AND kind = 'target_changed' ORDER BY at DESC LIMIT 1""",
        sender,
    )
    detail = last["detail"] if last else {}
    if isinstance(detail, str):
        detail = json.loads(detail)
    detail = detail if isinstance(detail, dict) else {}
    target = detail.get("target")
    return {
        "weekly_cap": int(settings["weekly_cap"]),
        "daily_cap": int(settings["daily_cap"]),
        "sent_last_7_days": row["week"],
        # Today and the six days before it, by the sender's calendar: what the target covers.
        "sent_this_week": row["this_week"],
        "pending": row["pending"],
        "waiting": row["waiting"],
        "asked": row["asked"],
        "accepted": row["accepted"],
        "limits_hit_last_7_days": sum(
            1 for e in trouble if e["kind"] == "limit_hit" and e["at"] >= week
        ),
        "warnings_last_7_days": sum(
            1 for e in trouble if e["kind"] == "warning" and e["at"] >= week
        ),
        "limits_hit_last_28_days": sum(1 for e in trouble if e["kind"] == "limit_hit"),
        "warnings_last_28_days": sum(1 for e in trouble if e["kind"] == "warning"),
        "slowed_by_limit": slowed_by_limit(events, now),
        "trouble_at": max((e["at"] for e in trouble), default=None),
        "target": target if isinstance(target, int) and not isinstance(target, bool) else None,
        "target_why": detail.get("why") if isinstance(detail.get("why"), str) else None,
        "target_at": last["at"] if last else None,
        "target_cap": detail.get("cap") if isinstance(detail.get("cap"), int) else None,
    }


def target_due(found: dict[str, Any], now: datetime) -> bool:
    """Whether the week's target is decided again: there is none, it is a week old, LinkedIn
    limited or warned the sender since, or the sender changed their weekly cap."""

    if found["target"] is None or found["target_at"] is None:
        return True
    if now - found["target_at"] >= timedelta(days=SLOW_DAYS):
        return True
    if found["trouble_at"] is not None and found["trouble_at"] > found["target_at"]:
        return True
    # The member moved their own cap: the target follows it at once.
    return found["target_cap"] != found["weekly_cap"]


def ceiling(found: dict[str, Any]) -> int:
    """The most a week's target may be: the sender's weekly cap, and half of it for a week
    after a warning or once LinkedIn's limit stops holding sending. Code holds this whatever
    the model answers."""

    cap = found["weekly_cap"]
    if found["slowed_by_limit"] or found["warnings_last_7_days"]:
        return max(math.ceil(cap * SLOW_SHARE), 1) if cap > 0 else 0
    return cap


def pending_high(found: dict[str, Any]) -> int:
    """How many unanswered requests are too many: more than PENDING_HIGH, and more than the
    sender's weekly cap leaves open before Tin withdraws them (linkedin_withdrawals), so a full
    pace doesn't slow itself down but withdrawals that fall behind do."""

    return max(PENDING_HIGH, found["weekly_cap"] * requests.CHECK_DAYS // 7)


def code_target(found: dict[str, Any]) -> tuple[int, str]:
    """The week's target when no model can be asked: the ceiling, or half the cap while many
    requests sit unanswered or few are accepted."""

    top = ceiling(found)
    half = min(top, max(math.ceil(found["weekly_cap"] * SLOW_SHARE), 1))
    if found["slowed_by_limit"]:
        return top, "LinkedIn's weekly limit was reached in the last two weeks"
    if found["warnings_last_7_days"]:
        return top, "LinkedIn gave a warning in the last week"
    if found["pending"] > pending_high(found):
        return half, f"{found['pending']:,} requests are out with no answer"
    if found["asked"] >= ACCEPTED_SAMPLE and found["accepted"] / found["asked"] < ACCEPTED_LOW:
        return half, (
            f"{round(100 * found['accepted'] / found['asked'])}% of last month's requests "
            "were accepted"
        )
    return top, "a full week"


TARGET_INSTRUCTIONS = """\
You set how many LinkedIn connection requests one person's account sends this week for their \
outreach campaigns. LinkedIn restricts accounts that ask too many people, that keep many \
requests unanswered, or whose requests are rarely accepted, and a restricted account stops \
all outreach for a week or more. The goal is the most requests the account can safely send.

You are given the account's `ceiling` (never go above it), last week's target, how many \
requests went out in the last 7 days, how many are still unanswered (`pending`), how many of \
the requests sent 1 to 5 weeks ago were accepted, and how often LinkedIn limited or warned \
the account lately.

- With no limit, no warning, no more pending requests than `pending_high` and a normal \
acceptance rate, send the ceiling.
- Lower the target after a limit or a warning, and more after several. Come back up over a \
few quiet weeks, not at once.
- Lower it when `pending` is above `pending_high`: sending more adds to the pile. Up to there \
the pile is normal, since a request nobody answers is withdrawn after three weeks.
- Lower it when under about one in six requests is accepted over 30 or more requests: the \
account is asking the wrong people.
- Never answer 0 unless the ceiling is 0. A small steady week is safer than stopping.

Give `reason` as one plain line a teammate would read: the fact that decided it."""

TARGET_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "weekly_target": {"type": "integer", "minimum": 0, "maximum": 1000},
        "reason": {"type": "string", "maxLength": REASON_CHARS},
    },
    "required": ["weekly_target", "reason"],
}


def target_input(found: dict[str, Any]) -> dict[str, Any]:
    asked = found["asked"]
    return {
        "ceiling": ceiling(found),
        "last_target": found["target"],
        "sent_last_7_days": found["sent_last_7_days"],
        "pending": found["pending"],
        "pending_high": pending_high(found),
        "requests_sent_1_to_5_weeks_ago": asked,
        "of_those_accepted": found["accepted"],
        "limits_hit_last_7_days": found["limits_hit_last_7_days"],
        "warnings_last_7_days": found["warnings_last_7_days"],
        "limits_hit_last_28_days": found["limits_hit_last_28_days"],
        "warnings_last_28_days": found["warnings_last_28_days"],
    }


def target_of(output: Any, found: dict[str, Any]) -> tuple[int, str] | None:
    """The model's target as code accepts it: a whole number, held to the ceiling and to at
    least one request while the ceiling allows any. None when the answer can't be used."""

    if not isinstance(output, dict):
        return None
    value = output.get("weekly_target")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    top = ceiling(found)
    target = min(max(value, 1 if top else 0), top)
    return target, _cut(output.get("reason"), REASON_CHARS) or "set for this week"


async def keep_target(
    conn, project_id: UUID, sender: str, target: int, why: str, by: str, found: dict[str, Any]
) -> None:
    """Keep the week's target in the sender's sending history."""

    cap = found["weekly_cap"]
    await requests.sending_event(
        conn,
        sender,
        "target_changed",
        project_id=project_id,
        detail={
            "target": target,
            "cap": cap,
            "before": found["target"],
            "share": round(target / cap, 3) if cap else 0.0,
            "why": why,
            "by": by,
        },
    )


def pace_of(target: int, why: str | None, found: dict[str, Any], room: int) -> dict[str, Any]:
    """How many requests the campaigns queue today under the week's target: no more than the
    day's room in the sender's line, a day's seventh of the target, and what is left of the
    target after the requests of today and the six days before it and the ones already waiting
    (a full seven days back would still hold this day last week's, and skip a day). `why` says
    the reason when the target is under the sender's cap."""

    left = target - found["sent_this_week"] - found["waiting"]
    today = max(min(room, math.ceil(target / SEND_DAYS), left), 0)
    return {"room": today, "why": why if target < found["weekly_cap"] else None, "target": target}


# ---- enrollment --------------------------------------------------------------------------------


async def enroll_room(
    conn,
    project_id: UUID,
    sender: str,
    found: list[dict],
    people: list[dict[str, Any]],
    now: datetime,
) -> int:
    """How many leads a run may still enroll: the sender's requests for the days ahead, less
    the leads whose request is still to go (due one Tin can write, or one waiting in the
    sender's line). A lead who is done, connected already, waiting on LinkedIn or due a note
    Tin can't fill takes no room, or the room would only ever shrink."""

    settings = await requests.sending(conn, project_id, sender)
    by_id = {campaign["id"]: campaign for campaign in found}
    waiting = 0
    for row in people:
        campaign = by_id.get(row["campaign_id"])
        if campaign is None or row.get("lead_status") != "open":
            continue
        if row.get("request_status") in ("queued", "sending"):
            waiting += 1
            continue
        due = campaigns.next_step(campaign["steps"], row, now)
        if due["action"] == "request":
            # Any mutual stands in: placement already holds a campaign that names one to leads
            # who have one.
            _note, why = note_for({**row, "due": due}, "a mutual")
            waiting += not why
    return max(min(settings["daily_cap"] * ENROLL_AHEAD_DAYS - waiting, ENROLL_READ), 0)


# A lead as the placement reads them. $2 is the sender.
_LEAD = """SELECT r.id, r.source, r.last_engaged_at, r.last_engaged_kind,
               (SELECT value_text FROM record_values v WHERE v.record_id = r.id
                   AND v.field = 'name') AS name,
               (SELECT value_text FROM record_values v WHERE v.record_id = r.id
                   AND v.field = 'position') AS position,
               (SELECT value_text FROM record_values v WHERE v.record_id = r.id
                   AND v.field = 'headline') AS headline,
               (SELECT value_text FROM record_values v WHERE v.record_id = r.id
                   AND v.field = 'company') AS company,
               (SELECT value_text FROM record_values v WHERE v.record_id = r.id
                   AND v.field = 'location') AS location,
               fit.value_number AS fit, fit.reason AS fit_reason,
               intent.value_number AS intent, intent.reason AS intent_reason,
               ARRAY(SELECT t.tag FROM record_tags t WHERE t.record_id = r.id
                     ORDER BY t.tag LIMIT 12) AS tags,
               EXISTS (SELECT 1 FROM record_relationships x WHERE x.record_id = r.id
                       AND x.member = $2 AND x.state = 'connected') AS connected,
               d.degree, d.mutual_count, d.mutuals
           FROM records r
           LEFT JOIN record_values fit ON fit.record_id = r.id AND fit.field = 'fit_score'
           LEFT JOIN record_values intent ON intent.record_id = r.id
            AND intent.field = 'intent_score'
           LEFT JOIN record_degrees d ON d.record_id = r.id AND d.member = $2"""


async def waiting(
    conn, project_id: UUID, sender: str, found: list[dict[str, Any]], limit: int
) -> list[dict[str, Any]]:
    """Leads a run placed in one of these campaigns who have had nothing yet, placed before
    the sender's campaigns last changed: the placement reads them again and may move them.
    A lead a member placed is never here. Each carries `current`, the campaign they are in."""

    if limit <= 0 or len(found) < 2:
        return []
    changed = max(campaign["updated_at"] for campaign in found)
    rows = await conn.fetch(
        _LEAD.replace(  # noqa: S608 - constant SQL
            "FROM records r",
            ", e.campaign_id AS current FROM records r "
            "JOIN campaign_enrollments e ON e.record_id = r.id AND e.ended_at IS NULL",
        )
        + """
           WHERE r.project_id = $1 AND r.merged_into IS NULL AND r.lead_status = 'open'
             AND e.campaign_id = ANY($3::uuid[]) AND e.enrolled_by_kind = 'run'
             AND e.enrolled_at < $4
             AND NOT EXISTS (
                 SELECT 1 FROM linkedin_requests q
                 JOIN linkedin_request_batches b ON b.id = q.batch_id
                 JOIN records m ON m.id = q.record_id
                 WHERE b.campaign_id = e.campaign_id
                   AND COALESCE(m.merged_into, m.id) = e.record_id
                   AND q.status NOT IN ('proposed', 'declined', 'lapsed', 'not_sent'))
             AND NOT EXISTS (SELECT 1 FROM linkedin_messages m WHERE m.enrollment_id = e.id)
           ORDER BY e.enrolled_at, r.id LIMIT $5""",
        project_id,
        sender,
        [campaign["id"] for campaign in found],
        changed,
        limit,
    )
    leads = [dict(row) for row in rows]
    askable = await requests.pickable(conn, project_id, sender, only=[lead["id"] for lead in leads])
    for lead in leads:
        lead["askable"] = lead["id"] in askable
    return leads


async def tag_people(
    conn, project_id: UUID, sender: str, campaign: dict[str, Any], limit: int
) -> list[UUID]:
    """The next people a tag campaign takes: open leads with its tag the sender can ask now,
    best fit first then by their tier tag (the order its run always asked them in), who are in
    no campaign, were never in this one, and whom no member took out of a campaign."""

    if limit <= 0:
        return []
    people, askable = await requests._campaign_people(conn, project_id, sender, campaign["tag"])
    people = [person for person in people if person in askable]
    if not people:
        return []
    taken = await conn.fetch(
        """SELECT DISTINCT e.record_id FROM campaign_enrollments e
           WHERE e.record_id = ANY($1::uuid[])
             AND (e.ended_at IS NULL OR e.campaign_id = $2
                  OR e.end_reason IN ('removed_by_member', 'undeliverable'))""",
        people,
        campaign["id"],
    )
    gone = {row["record_id"] for row in taken}
    customers = await conn.fetch(
        """SELECT record_id FROM record_values WHERE record_id = ANY($1::uuid[])
             AND field = 'customer' AND value_text = 'yes'""",
        people,
    )
    gone |= {row["record_id"] for row in customers}
    return [person for person in people if person not in gone][:limit]


def rule_room(campaign: dict[str, Any], people: list[dict[str, Any]], now: datetime) -> int:
    """How many people a campaign with a rule takes this run: its day's few, less the ones
    already in it whose request is still to go. Its people don't wait for room behind the
    sender's other campaigns (`enroll_room`), since their requests are queued first; this keeps
    them from piling up when the sender's line has no room for days."""

    due = 0
    for row in people:
        if row["campaign_id"] != campaign["id"] or row.get("lead_status") != "open":
            continue
        if row.get("request_status") in ("queued", "sending"):
            due += 1
        elif campaigns.next_step(campaign["steps"], row, now)["action"] == "request":
            due += 1
    return max(campaign["rule_daily"] - due, 0)


def rule_first(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The requests due, with those of campaigns that take a rule ahead of the rest: someone
    who just looked is asked the same day, whatever waits in the sender's other campaigns."""

    return sorted(items, key=lambda item: not item["campaign"]["rule_sources"])


# Why the run put someone in a campaign with a rule, as their pane reads it.
RULE_REASONS = {
    "profile_view": "viewed your profile",
    "post_reaction": "engaged with a post",
    "site_visit": "visited the site",
}


def rule_reason(campaign: dict[str, Any]) -> str:
    """What the campaign's rule takes people for: any one of its sources, and their fit."""

    *others, last = [RULE_REASONS[source] for source in campaign["rule_sources"]]
    did = f"{', '.join(others)} or {last}" if others else last
    return f"{did[0].upper()}{did[1:]}, and fits"


async def rule_people(
    conn, project_id: UUID, sender: str, campaign: dict[str, Any], limit: int
) -> list[UUID]:
    """The next people a campaign with a rule takes: open leads on LinkedIn at or over its
    fit who viewed the sender's profile, reacted to or commented on a post of the sender's or
    of the company page, or visited the site themselves (as its sources say), best fit first
    then whoever did so last. As for a tag's people, they are in no campaign, were never in
    this one, weren't taken out of one by a member, aren't customers, and the sender can ask
    them now."""
    from tin_lite import people_icp

    rule = campaigns.rule_of(campaign)
    if rule is None or limit <= 0:
        return []
    rows = await conn.fetch(
        """SELECT r.id FROM records r
           JOIN record_values fit ON fit.record_id = r.id AND fit.field = $8
           JOIN LATERAL (
               -- LinkedIn doesn't date a reaction, so it counts from when Tin read it. Whose
               -- post it was is whose LinkedIn the run read (connection_collection.account_of).
               SELECT max(COALESCE(e.occurred_at, e.recorded_at)) AS at FROM record_events e
               WHERE e.project_id = $1 AND e.record_id = r.id
                 AND (('profile_view' = ANY($3::text[]) AND e.kind = 'viewed'
                       AND starts_with(e.event_key, $4))
                   OR ('post_reaction' = ANY($3::text[]) AND e.kind IN ('reacted', 'commented')
                       AND (e.detail->>'company_page' = 'true' OR EXISTS (
                           SELECT 1 FROM workflow_runs w WHERE w.id = e.run_id
                           AND COALESCE(NULLIF(w.input->>'account', ''),
                                        w.started_by_clerk_user_id) = $9)))
                   OR ('site_visit' = ANY($3::text[]) AND e.kind = 'visited'
                       AND e.detail->>'source' IS DISTINCT FROM $5))) seen ON seen.at IS NOT NULL
           WHERE r.project_id = $1 AND r.merged_into IS NULL AND r.type = 'person'
             AND r.lead_status = 'open' AND fit.value_number >= $2
             AND EXISTS (SELECT 1 FROM record_identifiers i WHERE i.record_id = r.id
                         AND i.kind IN ('linkedin_member', 'linkedin_slug'))
             AND NOT EXISTS (SELECT 1 FROM record_values v WHERE v.record_id = r.id
                             AND v.field = 'customer' AND v.value_text = 'yes')
             AND NOT EXISTS (SELECT 1 FROM campaign_enrollments e WHERE e.record_id = r.id
                             AND (e.ended_at IS NULL OR e.campaign_id = $6
                                  OR e.end_reason IN ('removed_by_member', 'undeliverable')))
           ORDER BY fit.value_number DESC, seen.at DESC, r.created_at, r.id
           LIMIT $7""",
        project_id,
        rule["fit_min"],
        rule["sources"],
        f"linkedin:viewed:{sender}:",
        records.COMPANY_VISIT,
        campaign["id"],
        max(limit * 4, 40),
        people_icp.FIT,
        sender,
    )
    people = [row["id"] for row in rows]
    if not people:
        return []
    askable = await requests.pickable(conn, project_id, sender, only=people)
    return [person for person in people if person in askable][:limit]


async def candidates(
    conn, project_id: UUID, sender: str, digest: str, limit: int
) -> list[dict[str, Any]]:
    """The open leads a run may enroll, best fit first, then whoever engaged last: in no
    campaign, never taken out of one by a member, on LinkedIn, not a customer, and not already
    left out against these same campaigns since they last did something. Each says whether the
    sender is connected to them and whether the sender can ask them (`askable`); a lead who is
    neither is left out here."""

    if limit <= 0:
        return []
    rows = await conn.fetch(
        _LEAD  # noqa: S608 - constant SQL
        + """
           WHERE r.project_id = $1 AND r.merged_into IS NULL AND r.type = 'person'
             AND r.lead_status = 'open'
             AND EXISTS (SELECT 1 FROM record_identifiers i WHERE i.record_id = r.id
                         AND i.kind IN ('linkedin_member', 'linkedin_slug'))
             AND NOT EXISTS (SELECT 1 FROM record_values v WHERE v.record_id = r.id
                             AND v.field = 'customer' AND v.value_text = 'yes')
             AND NOT EXISTS (SELECT 1 FROM campaign_enrollments e WHERE e.record_id = r.id
                             AND (e.ended_at IS NULL OR e.end_reason = 'removed_by_member'
                                  OR e.end_reason = 'undeliverable'))
             AND NOT EXISTS (SELECT 1 FROM campaign_passes p WHERE p.record_id = r.id
                             AND p.sender = $2 AND p.campaigns_digest = $3
                             AND (r.last_engaged_at IS NULL OR r.last_engaged_at <= p.decided_at))
           ORDER BY fit.value_number DESC NULLS LAST, r.last_engaged_at DESC NULLS LAST,
                    r.created_at, r.id
           LIMIT $4""",
        project_id,
        sender,
        digest,
        limit * 4,
    )
    leads = [dict(row) for row in rows]
    askable = await requests.pickable(conn, project_id, sender, only=[lead["id"] for lead in leads])
    found = []
    for lead in leads:
        lead["askable"] = lead["id"] in askable
        if lead["connected"] or lead["askable"]:
            found.append(lead)
    return found[:limit]


ENROLL_INSTRUCTIONS = """\
You decide which outreach campaign, if any, each lead joins. A campaign is a short sequence \
of LinkedIn messages one person (the sender) sends: you read each campaign's name and the \
words of its steps, and what is known about each lead.

For each lead pick the one campaign whose words are written for someone like them, or none.
- Pick none when no campaign's words fit the lead's role, company or what they did, or when \
you can't tell. Leaving a lead out is normal and costs nothing; a message to the wrong person \
costs the sender's name.
- `fit` is 0 to 100, how well the lead fits what the client sells; 70 or more is a good fit. \
A lead under 70 joins only when a campaign is clearly written for people like them, and one \
at 0 is someone the client's ICP rules out. null is not rated yet.
- A campaign marked connections_only takes only leads with connected true. A campaign that \
opens with a connection request takes leads with connected false; a connected lead may join \
it too and skips the request.
- A campaign marked names_a_mutual is written around a shared connection: it takes only \
leads with a_mutual set, and suits a 2nd-degree lead (degree 2) who has one.
- `intent` is 0 to 99, how much interest the lead and their company showed lately, and \
`what_they_did` says from what; 20 or more is someone paying attention now. \
Prefer a campaign written for people who showed interest when the lead did, and one written \
for cold outreach when they didn't.
- A lead with now_in set was already placed in that campaign and has had nothing yet. Answer \
that same campaign to leave them there; answer another only when its words fit them clearly \
better.
- Decide each lead on their own; there is no quota to fill.

Give one line of reason for every lead, in plain words a teammate would read on the lead's \
page: what about the lead fits the campaign, or why none fits. Name facts you were given, \
never guesses. Answer for every lead you were given, by its ref."""


def enroll_schema(found: list[dict], leads: list[dict]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "decisions": {
                "type": "array",
                "maxItems": len(leads),
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "lead": {"type": "string", "enum": [f"L{n}" for n in range(len(leads))]},
                        "campaign": {
                            "anyOf": [
                                {"type": "string", "enum": [f"C{n}" for n in range(len(found))]},
                                {"type": "null"},
                            ]
                        },
                        "reason": {"type": "string", "maxLength": REASON_CHARS},
                    },
                    "required": ["lead", "campaign", "reason"],
                },
            }
        },
        "required": ["decisions"],
    }


def _cut(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def names_mutual(campaign: dict[str, Any]) -> bool:
    return any("{mutual_name}" in (step.get("body") or "") for step in campaign["steps"])


def a_mutual(lead: dict[str, Any]) -> str:
    """The first mutual connection of the sender and the lead Tin knows by name."""

    from tin_lite import record_degrees

    for mutual in record_degrees.mutuals_of(lead.get("mutuals")):
        if mutual.get("name"):
            return str(mutual["name"])
    return ""


def enroll_input(found: list[dict], leads: list[dict]) -> dict[str, Any]:
    """What the model reads to place leads: the campaigns by ref with their steps' words, and
    each lead by ref with what Tin knows. No IDs, links or emails."""

    refs = {campaign["id"]: n for n, campaign in enumerate(found)}
    return {
        "campaigns": [
            {
                "ref": f"C{n}",
                "name": campaign["name"],
                "connections_only": not opens_with_request(campaign),
                "names_a_mutual": names_mutual(campaign),
                "steps": [
                    {"kind": step["kind"], "words": _cut(step["body"], 1200)}
                    for step in campaign["steps"]
                ],
            }
            for n, campaign in enumerate(found)
        ],
        "leads": [
            {
                "ref": f"L{n}",
                "name": _cut(lead.get("name"), 80),
                "title": _cut(lead.get("position") or lead.get("headline"), 200),
                "company": _cut(lead.get("company"), 120),
                "location": _cut(lead.get("location"), 80),
                "fit": int(lead["fit"]) if lead.get("fit") is not None else None,
                "fit_reason": _cut(lead.get("fit_reason"), 300),
                "intent": int(lead.get("intent") or 0),
                "what_they_did": _cut(lead.get("intent_reason"), 300),
                "how_they_arrived": lead.get("source_label") or "",
                "last_did": lead.get("last_engaged_kind"),
                "tags": [_cut(tag, 60) for tag in lead.get("tags") or []],
                "connected": bool(lead["connected"]),
                "degree": lead.get("degree") or (1 if lead["connected"] else None),
                "mutual_connections": lead.get("mutual_count"),
                "a_mutual": _cut(a_mutual(lead), 80) or None,
                **({"now_in": f"C{refs[lead['current']]}"} if lead.get("current") in refs else {}),
            }
            for n, lead in enumerate(leads)
        ],
    }


def decisions(output: Any, found: list[dict], leads: list[dict]) -> list[dict[str, Any]]:
    """The model's answer as code accepts it: one decision per lead it was given, each a
    campaign the lead may join or a pass. A lead the answer skips, names twice or puts where
    they can't go is passed, with the reason said."""

    answers: dict[int, dict] = {}
    items = output.get("decisions") if isinstance(output, dict) else None
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        lead = re.fullmatch(r"L(\d{1,3})", str(item.get("lead") or ""))
        if not lead or int(lead.group(1)) >= len(leads) or int(lead.group(1)) in answers:
            continue
        answers[int(lead.group(1))] = item
    result = []
    for n, lead in enumerate(leads):
        item = answers.get(n)
        if item is None:
            # Not judged: no pass is kept, so the next run asks again.
            continue
        reason = _cut(item.get("reason"), REASON_CHARS)
        chosen = re.fullmatch(r"C(\d{1,3})", str(item.get("campaign") or ""))
        campaign = None
        if chosen and int(chosen.group(1)) < len(found):
            campaign = found[int(chosen.group(1))]
            if opens_with_request(campaign):
                if not (lead["askable"] or lead["connected"]):
                    campaign, reason = None, "The sender can't send them a request."
            elif not lead["connected"]:
                campaign, reason = None, "Not a connection of the sender."
            if campaign and names_mutual(campaign) and not a_mutual(lead):
                campaign, reason = None, "No mutual connection to name."
        if lead.get("current"):
            # Already placed: only a different campaign they may join changes anything.
            if campaign is None or campaign["id"] == lead["current"]:
                continue
        result.append(
            {
                "record_id": lead["id"],
                "campaign_id": campaign["id"] if campaign else None,
                "reason": reason,
                "moved": bool(lead.get("current")),
            }
        )
    return result


async def keep_passes(
    conn, project_id: UUID, sender: str, digest: str, passed: list[dict], *, run_id: UUID
) -> None:
    for item in passed:
        await conn.execute(
            """INSERT INTO campaign_passes (project_id, record_id, sender, campaigns_digest,
                   reason, run_id)
               VALUES ($1, $2, $3, $4, $5, $6)
               ON CONFLICT (record_id, sender) DO UPDATE SET
                   campaigns_digest = EXCLUDED.campaigns_digest, reason = EXCLUDED.reason,
                   decided_at = now(), run_id = EXCLUDED.run_id""",
            project_id,
            item["record_id"],
            sender,
            digest,
            item["reason"][:500],
            run_id,
        )


# ---- what each lead is due ---------------------------------------------------------------------


async def enrolled(conn, project_id: UUID, sender: str) -> list[dict[str, Any]]:
    """Everyone now in one of the sender's campaigns, as `campaigns._PEOPLE`
    reads them (their request, messages and first reply), best fit first."""

    rows = await conn.fetch(
        campaigns._PEOPLE  # noqa: S608 - constant SQL
        + """ AND k.sender = $2 AND e.ended_at IS NULL
            ORDER BY fit DESC NULLS LAST, e.enrolled_at, e.id""",
        project_id,
        sender,
    )
    return [campaigns._person_row(row) for row in rows]


def lead_values(row: dict[str, Any], mutual: str | None = None) -> dict[str, str]:
    """What a step's variables become for one lead."""

    return {
        "first_name": campaigns.first_name(row.get("name")),
        "company": row.get("company") or "",
        "title": row.get("position") or "",
        "mutual_name": mutual or "",
    }


def plan(
    found: list[dict[str, Any]], people: list[dict[str, Any]], now: datetime
) -> dict[str, list[dict[str, Any]]]:
    """Sort the sender's enrolled leads by what they're due: `requests` and `messages` (each
    row with its `due` step and `campaign`), `ended` (leads LinkedIn won't take the next step
    for), `replied` and `by_hand` (leads the sender wrote to themselves). A lead waiting, or
    done with the sequence, is in none."""

    by_id = {campaign["id"]: campaign for campaign in found}
    result: dict[str, list[dict[str, Any]]] = {
        "requests": [],
        "messages": [],
        "ended": [],
        "replied": [],
        "by_hand": [],
    }
    for row in people:
        campaign = by_id.get(row["campaign_id"])
        if row.get("replied_at") is not None:
            # Whatever the campaign's state: someone who wrote back is never written again.
            result["replied"].append(row)
            continue
        if row.get("by_hand_at") is not None:
            # The sender is talking to them in person: the sequence says nothing more.
            result["by_hand"].append(row)
            continue
        if campaign is None or row.get("lead_status") != "open":
            # Paused since, or a lead someone took on or closed without taking them out.
            continue
        due = campaigns.next_step(campaign["steps"], row, now)
        item = {**row, "due": due, "campaign": campaign}
        if due["action"] == "request":
            result["requests"].append(item)
        elif due["action"] == "message":
            result["messages"].append(item)
        elif due["action"] == "none" and due["why"] in ("undeliverable", "not_accepted"):
            result["ended"].append(item)
    return result


def note_for(item: dict[str, Any], mutual: str | None = None) -> tuple[str | None, str | None]:
    """The connection request's note for one lead: (note, None), or (None, why not) when the
    saved note names something Tin has nothing for, or fills past LinkedIn's limit."""

    body = item["due"].get("note") or ""
    if not body:
        return None, None
    text, missing = campaigns.fill(body, lead_values(item, mutual))
    if missing:
        return None, "no " + " or ".join(name.replace("_", " ") for name in missing)
    if len(text) > NOTE_LIMIT:
        return None, "the note is too long once filled"
    return text, None


# ---- messages ----------------------------------------------------------------------------------

PERSONALIZE_INSTRUCTIONS = """\
You adapt one LinkedIn message for one person. The sender saved the message's words as a \
template for a whole campaign; `draft` is that template with the person's details filled in.

Return the message as the sender should send it to this person:
- Keep what the draft says: its offer, its ask, its facts, its links, its order and its tone. \
Keep roughly its length.
- Change only what makes it read as written to this person: a phrase that fits their role or \
company better, or a short mention of what they did (from `person`) where the draft has room \
for one. If nothing needs changing, return the draft unchanged; that is a good answer.
- Use only the facts in `person` and `draft`. Never invent a fact, a compliment, a shared \
contact, a meeting or an interest. Never claim to have read or seen something `person` \
doesn't say.
- Plain text as a person types it: no markdown, no placeholders or braces, no links the \
draft doesn't have, no sign-off the draft doesn't have.
- `earlier` holds what was already written in this thread; don't repeat it."""

PERSONALIZE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"message": {"type": "string", "maxLength": MESSAGE_LIMIT}},
    "required": ["message"],
}
_LINK = re.compile(r"https?://[^\s)>\]]+", re.IGNORECASE)
# An address written without its scheme (acme.com/demo) is a link too.
_DOMAIN = re.compile(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,24}\b", re.IGNORECASE)


async def lead_facts(conn, project_id: UUID, record_id: UUID, sender: str) -> dict[str, Any]:
    """What Tin knows about a lead beyond their name, title and company, for the message
    written to them: where they are, why they fit, how they arrived, what they did lately and
    who the sender shares with them. No IDs, links or addresses."""

    from tin_lite import record_degrees
    from tin_lite.leads import source_label

    row = await conn.fetchrow(
        """SELECT r.source, r.last_engaged_kind, r.last_engaged_at,
               (SELECT value_text FROM record_values v WHERE v.record_id = r.id
                   AND v.field = 'location') AS location,
               (SELECT reason FROM record_values v WHERE v.record_id = r.id
                   AND v.field = 'fit_score') AS fit_reason
           FROM records r WHERE r.id = $1 AND r.project_id = $2""",
        record_id,
        project_id,
    )
    if row is None:
        return {}
    events = await conn.fetch(
        """SELECT kind, COALESCE(occurred_at, recorded_at) AS at, detail->>'summary' AS summary
           FROM record_events
           WHERE record_id = $1 AND kind IN ('visited', 'commented', 'reacted', 'viewed')
             AND COALESCE(occurred_at, recorded_at) > now() - interval '90 days'
           ORDER BY 2 DESC LIMIT 4""",
        record_id,
    )
    degrees = await record_degrees.for_record(conn, project_id, record_id)
    own = next((d for d in degrees if d.get("member") == sender), None)
    facts = {
        "location": _cut(row["location"], 80),
        "why_they_fit": _cut(row["fit_reason"], 300),
        "how_they_arrived": source_label(row["source"]),
        "did_lately": [
            {
                "what": event["kind"],
                "on": f"{event['at']:%Y-%m-%d}",
                **({"summary": _cut(event["summary"], 240)} if event["summary"] else {}),
            }
            for event in events
        ],
        "degree": (own or {}).get("degree"),
        "a_mutual": _cut(await record_degrees.mutual_name(conn, project_id, record_id, sender), 80),
    }
    return {key: value for key, value in facts.items() if value}


def personalize_input(
    item: dict[str, Any], draft: str, thread: list[dict], facts: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "draft": draft,
        "step": item["due"]["kind"],
        "person": {
            "name": _cut(item.get("name"), 80),
            "title": _cut(item.get("position") or item.get("headline"), 200),
            "company": _cut(item.get("company"), 120),
            **(facts or {}),
        },
        "earlier": [
            {
                "from": "sender" if message["direction"] == "outbound" else "person",
                "text": _cut(message["body"], 600),
            }
            for message in thread[-THREAD_READ:]
        ],
    }


def personalized(output: Any, draft: str) -> str | None:
    """The model's message when code can send it in the draft's place, else None (the draft
    goes as saved): words, inside LinkedIn's limit and near the draft's length, with no
    placeholder left and no link or web address the draft doesn't have. The model reads only
    the person's name, title and company and the thread, never Tin's notes on them."""

    text = output.get("message") if isinstance(output, dict) else None
    if not isinstance(text, str):
        return None
    text = text.strip()
    if not text or len(text) > MESSAGE_LIMIT or "{" in text or "}" in text:
        return None
    if len(text) > max(len(draft) * 1.5, len(draft) + 200) or len(text) < len(draft) * 0.4:
        return None
    allowed = {link.rstrip(".,") for link in _LINK.findall(draft)}
    if any(link.rstrip(".,") not in allowed for link in _LINK.findall(text)):
        return None
    domains = {domain.lower() for domain in _DOMAIN.findall(draft)}
    if any(domain.lower() not in domains for domain in _DOMAIN.findall(text)):
        return None
    return text


def draft_for(item: dict[str, Any], mutual: str | None = None) -> tuple[str | None, str | None]:
    """The step's saved words filled for one lead: (words, None), or (None, why not)."""

    text, missing = campaigns.fill(item["due"]["body"], lead_values(item, mutual))
    if missing:
        return None, "no " + " or ".join(name.replace("_", " ") for name in missing)
    if len(text) > MESSAGE_LIMIT:
        return None, "the message is too long once filled"
    return text, None


async def queue_message(
    conn, run_id: UUID, position: int, item: dict[str, Any], text: str
) -> UUID | None:
    """Line up one lead's next message in the run, with the words that will go. None when the
    enrollment already has this step (a message that went, may have gone or waits) or the
    lead has no profile to write to."""

    profile = item.get("linkedin_member") or item.get("slug")
    if not profile or not messages_valid(profile):
        return None
    row_id = messages.message_id(run_id, position)
    return await conn.fetchval(
        """INSERT INTO linkedin_messages (id, project_id, run_id, member, position, profile,
               digest, campaign_id, enrollment_id, step, step_kind, body)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
           ON CONFLICT DO NOTHING RETURNING id""",
        row_id,
        item["campaign"]["project_id"],
        run_id,
        item["sender"],
        position,
        profile,
        messages.digest(text),
        item["campaign_id"],
        item["enrollment_id"],
        item["due"]["step"],
        item["due"]["kind"],
        text,
    )


def messages_valid(profile: str) -> bool:
    from tin_lite.linkedin_messages import valid_profile

    return valid_profile(profile)


async def message_room(conn, sender: str, now: datetime) -> int:
    """How many messages still fit the account's day."""

    attempts = await messages.attempts(conn, sender, now)
    today = sum(1 for at in attempts if now - at < timedelta(hours=20))
    return max(messages.DAILY_CAP - today, 0)


async def message_starts(
    conn, project_id: UUID, sender: str, now: datetime
) -> dict[UUID, datetime]:
    """When the sender's messages to come start to go, by person: the start of the batch each is
    in, not their own minute. The coming runs are walked as they will go: who is due by then,
    best fit first, a gap apart, inside the sending hours and under the account's caps, so
    whoever a day has no room for is in a later day's batch. Someone no run reaches in
    DAYS_AHEAD isn't in it."""

    hours = await messages.hours(conn, project_id, sender, None)
    runs = await campaigns.next_runs(conn, project_id, sender)
    if not runs or not messages.allowed(hours):
        return {}
    found = await active(conn, project_id, sender)
    waiting = await enrolled(conn, project_id, sender)
    sent = await messages.attempts(conn, sender, now)
    starts: dict[UUID, datetime] = {}
    ahead = (run + timedelta(days=day) for run in runs for day in range(DAYS_AHEAD))
    for run in sorted(at for at in ahead if at >= now):
        waiting = [row for row in waiting if row["record_id"] not in starts]
        room = messages.DAILY_CAP - sum(1 for at in sent if run - at < timedelta(hours=20))
        moment, first = run, None
        for item in plan(found, waiting, run)["messages"][: max(room, 0)]:
            slot = messages.next_slot(moment, hours, sent, item["enrollment_id"])
            if slot is None or slot - moment > SEND_WAIT:
                break
            first = first or slot
            starts[item["record_id"]] = first
            sent.append(slot)
            moment = slot
    return starts


# ---- replies -----------------------------------------------------------------------------------

REPLY_INSTRUCTIONS = """\
A person replied to an outreach message on LinkedIn. You read the thread and decide what \
happens to the lead. Automated messages to them have already stopped.

- handed_over: any real reply a person should answer: interest, a question, a referral to \
someone else, "send me more", a meeting time, an unclear or short reply, an out-of-office or \
other automatic reply. When in doubt, hand over.
- closed: only when the reply itself settles it. Give the reason:
  - dont_contact: they ask not to be contacted again, or are hostile;
  - lost: they say no, not now, not interested, or that they already use something else;
  - not_a_fit: they say they are the wrong person or their company doesn't do this, and name \
nobody else to talk to.

`positive` is true only when they show interest in what the sender offers: they want a call or \
a demo, ask about it to see if it's for them, ask for more, or pass it to whoever decides. \
Politeness ("thanks for connecting"), a sales pitch of their own, an automatic reply and \
anything unclear are false.

Write `note` as one plain line a teammate reads on the lead's page: what the person said and \
what to do next. Quote nothing private beyond what the reply says. Decide from the thread \
alone."""

REPLY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "status": {"type": "string", "enum": ["handed_over", "closed"]},
        "close_reason": {
            "anyOf": [
                {"type": "string", "enum": ["dont_contact", "lost", "not_a_fit"]},
                {"type": "null"},
            ]
        },
        "positive": {"type": "boolean"},
        "note": {"type": "string", "maxLength": REASON_CHARS},
    },
    "required": ["status", "close_reason", "positive", "note"],
}


def reply_input(row: dict[str, Any], thread: list[dict]) -> dict[str, Any]:
    return {
        "campaign": row.get("campaign_name"),
        "person": {
            "name": _cut(row.get("name"), 80),
            "title": _cut(row.get("position") or row.get("headline"), 200),
            "company": _cut(row.get("company"), 120),
        },
        "thread": [
            {
                "from": "sender" if message["direction"] == "outbound" else "person",
                "text": _cut(message["body"], 1500),
            }
            for message in thread[-THREAD_READ:]
        ]
        or [{"from": "person", "text": _cut(row.get("reply_body"), 1500)}],
    }


def verdict(output: Any) -> dict[str, Any]:
    """What becomes of a lead who replied, and how their reply reads for intent
    (people_intent): positive, negative or other. An answer code can't use hands the lead
    over: a person looks."""

    handed = {
        "status": "handed_over",
        "close_reason": None,
        "note": "Replied on LinkedIn.",
        "reply": people_intent.OTHER,
    }
    if not isinstance(output, dict):
        return handed
    note = _cut(output.get("note"), REASON_CHARS) or handed["note"]
    if output.get("status") == "closed" and output.get("close_reason") in (
        "dont_contact",
        "lost",
        "not_a_fit",
    ):
        return {
            "status": "closed",
            "close_reason": output["close_reason"],
            "note": note,
            "reply": people_intent.NEGATIVE,
        }
    # An answer saved before `positive` was asked for doesn't say: the reply is just a reply.
    positive = output.get("positive") is True
    return {
        **handed,
        "note": note,
        "reply": people_intent.POSITIVE if positive else people_intent.OTHER,
    }


async def settle_reply(
    conn, project_id: UUID, row: dict[str, Any], found: dict[str, Any], *, run_id: UUID
) -> bool:
    """A lead wrote back: they leave the campaign as handed over or closed (the verdict),
    their timeline says so, and their status becomes the verdict's. False when another run or
    a member got there first."""

    async with conn.transaction():
        ended = await conn.fetchval(
            """UPDATE campaign_enrollments SET ended_at = now(), end_reason = $2
               WHERE id = $1 AND ended_at IS NULL RETURNING true""",
            row["enrollment_id"],
            found["status"],
        )
        if not ended:
            return False
        # Anything of the campaign's still waiting for them doesn't go.
        await conn.execute(
            """UPDATE linkedin_messages SET status = 'not_sent', settled_at = now()
               WHERE enrollment_id = $1 AND status = 'queued'""",
            row["enrollment_id"],
        )
        try:
            await records.add_event(
                conn,
                project_id,
                row["record_id"],
                kind="replied",
                event_key=f"campaign:replied:{row['enrollment_id']}",
                occurred_at=row["replied_at"],
                detail={
                    "member": row["sender"],
                    "campaign": row.get("campaign_name"),
                    "reply": found.get("reply") or people_intent.OTHER,
                },
                run_id=run_id,
            )
            await records.set_lead_status(
                conn,
                project_id,
                row["record_id"],
                found["status"],
                set_by_kind="run",
                set_by=str(run_id),
                close_reason=found["close_reason"],
                note=found["note"],
            )
        except records.RecordError as error:
            if error.code != "record_gone":
                raise
    return True


BY_HAND_NOTE = "Messaged by hand on LinkedIn."


async def settle_by_hand(conn, project_id: UUID, row: dict[str, Any], *, run_id: UUID) -> bool:
    """The sender wrote the lead themselves: the lead leaves the campaign as handed over, so
    no step of it goes, and anything of it still waiting doesn't either. A lead someone already
    took on or closed keeps their status. False when another run or a member got there
    first."""

    async with conn.transaction():
        ended = await conn.fetchval(
            """UPDATE campaign_enrollments SET ended_at = now(), end_reason = 'handed_over'
               WHERE id = $1 AND ended_at IS NULL RETURNING true""",
            row["enrollment_id"],
        )
        if not ended:
            return False
        await conn.execute(
            """UPDATE linkedin_messages SET status = 'not_sent', settled_at = now()
               WHERE enrollment_id = $1 AND status = 'queued'""",
            row["enrollment_id"],
        )
        if row.get("lead_status") != "open":
            return True
        try:
            await records.set_lead_status(
                conn,
                project_id,
                row["record_id"],
                "handed_over",
                set_by_kind="run",
                set_by=str(run_id),
                close_reason=None,
                note=BY_HAND_NOTE,
            )
        except records.RecordError as error:
            if error.code != "record_gone":
                raise
    return True


async def finish_done(
    conn,
    project_id: UUID,
    sender: str,
    found: list[dict[str, Any]],
    people: list[dict[str, Any]],
    now: datetime,
) -> int:
    """Mark the sender's campaigns that have run their course `finished`: someone was in it,
    nobody in it is due or waiting for anything, and nothing went out or came in for
    FINISH_DAYS. A campaign that takes a People tag or a rule never finishes on its own. A member's
    Resume starts it again. Returns how many."""

    quiet = now - timedelta(days=FINISH_DAYS)
    done = 0
    for campaign in found:
        if campaign["tag"] or campaign["rule_sources"] or campaign["updated_at"] > quiet:
            # People can be given a tag, or come to match a rule, any day: a campaign that
            # takes either keeps waiting.
            continue
        rows = [row for row in people if row["campaign_id"] == campaign["id"]]
        if any(
            campaigns.next_step(campaign["steps"], row, now)["action"] != "none" for row in rows
        ):
            continue
        last = await conn.fetchrow(
            """SELECT count(*) AS people, max(GREATEST(e.enrolled_at, e.ended_at)) AS moved,
                   (SELECT max(COALESCE(m.sent_at, m.attempted_at, m.created_at))
                    FROM linkedin_messages m WHERE m.campaign_id = $1) AS wrote,
                   (SELECT max(COALESCE(q.sent_at, q.queued_at, q.created_at))
                    FROM linkedin_requests q JOIN linkedin_request_batches b ON b.id = q.batch_id
                    WHERE b.campaign_id = $1) AS asked
               FROM campaign_enrollments e WHERE e.campaign_id = $1""",
            campaign["id"],
        )
        latest = max(
            (at for at in (last["moved"], last["wrote"], last["asked"]) if at), default=None
        )
        if not last["people"] or latest is None or latest > quiet:
            continue
        done += bool(
            await conn.fetchval(
                """UPDATE campaigns SET status = 'finished', updated_at = now()
                   WHERE id = $1 AND status = 'active' RETURNING true""",
                campaign["id"],
            )
        )
    return done


async def end_undeliverable(conn, items: list[dict[str, Any]]) -> int:
    """Leads LinkedIn won't take the campaign's next step for leave it."""

    ended = 0
    for item in items:
        ended += bool(
            await conn.fetchval(
                """UPDATE campaign_enrollments SET ended_at = now(),
                       end_reason = 'undeliverable'
                   WHERE id = $1 AND ended_at IS NULL RETURNING true""",
                item["enrollment_id"],
            )
        )
    return ended


# ---- the sender's inbox ------------------------------------------------------------------------

# One-to-one threads of the sender with someone in (or lately in) one of their campaigns, or
# whom they asked to connect lately. $1 project, $2 sender.
_THREADS = """
    FROM linkedin_inbox_conversations c
    WHERE c.project_id = $1 AND c.member = $2 AND NOT c.group_chat
      AND EXISTS (
          SELECT 1 FROM jsonb_array_elements(c.participants) p
          JOIN record_identifiers i ON i.project_id = c.project_id
           AND ((i.kind = 'linkedin_member' AND i.value = p->>'member')
             OR (i.kind = 'linkedin_slug' AND lower(i.value) = lower(p->>'slug')))
          JOIN records x ON x.id = i.record_id
          WHERE EXISTS (
                  SELECT 1 FROM campaign_enrollments e JOIN campaigns k ON k.id = e.campaign_id
                  WHERE e.record_id = COALESCE(x.merged_into, x.id)
                    AND k.project_id = $1 AND k.sender = $2
                    AND (e.ended_at IS NULL OR e.ended_at > now() - interval '30 days'))
             -- Whoever the sender asked outside a campaign answers here too.
             OR EXISTS (
                  SELECT 1 FROM linkedin_requests q JOIN records m ON m.id = q.record_id
                  WHERE q.project_id = $1 AND q.member = $2
                    AND q.sent_at > now() - interval '30 days'
                    AND COALESCE(m.merged_into, m.id) = COALESCE(x.merged_into, x.id)))
      AND c.last_activity_at >= $3
      AND (c.messages_read_at IS NULL OR c.last_activity_at > c.messages_read_at
           OR c.messages_since IS NULL OR c.messages_since > $3)"""


async def threads_to_read(
    conn, project_id: UUID, sender: str, since: datetime, *, limit: int
) -> list[str]:
    rows = await conn.fetch(
        f"SELECT c.conversation_id {_THREADS} "  # noqa: S608 - constant SQL
        "ORDER BY c.last_activity_at DESC, c.conversation_id LIMIT $4",
        project_id,
        sender,
        since,
        limit,
    )
    return [row["conversation_id"] for row in rows]


async def threads_left(conn, project_id: UUID, sender: str, since: datetime) -> bool:
    return bool(
        await conn.fetchval(
            f"SELECT EXISTS (SELECT 1 {_THREADS})",  # noqa: S608 - constant SQL
            project_id,
            sender,
            since,
        )
    )


async def has_people(conn, project_id: UUID, sender: str) -> bool:
    """Whether anything of the sender's campaigns went out to anyone: nobody can have replied
    before."""

    return bool(
        await conn.fetchval(
            """SELECT EXISTS (
                   SELECT 1 FROM campaigns k
                   WHERE k.project_id = $1 AND k.sender = $2
                     AND (EXISTS (SELECT 1 FROM linkedin_request_batches b
                                  JOIN linkedin_requests q ON q.batch_id = b.id
                                  WHERE b.campaign_id = k.id AND q.sent_at IS NOT NULL)
                          OR EXISTS (SELECT 1 FROM linkedin_messages m
                                     WHERE m.campaign_id = k.id AND m.sent_at IS NOT NULL)))""",
            project_id,
            sender,
        )
    )


# ---- the report --------------------------------------------------------------------------------


def report_path(sender: str) -> str:
    """Where a sender's campaigns report lives: one file each run replaces, named by a few
    characters of the sender (a member ID stays out of file names)."""

    return f"{FOLDER}/campaigns-{uuid5(NAMESPACE_URL, f'tin:campaigns:{sender}').hex[:8]}.md"


def _cell(value: Any) -> str:
    return " ".join(str(value or "").replace("|", "/").split()) or "–"


def _n(count: int, one: str, many: str | None = None) -> str:
    return f"{count:,} {one if count == 1 else many or one + 's'}"


def sentence(notes: dict[str, Any]) -> str:
    """What this run itself did, in one line: for Activity and the report, never the post,
    which counts days (`day_line`)."""

    if not notes.get("campaigns"):
        return "No campaign of this LinkedIn account is running, so nothing was sent."
    parts = [
        f"{_n(notes.get('enrolled', 0), 'person', 'people')} joined a campaign",
        f"{_n(notes.get('queued', 0), 'connection request')} lined up",
        f"{_n(notes.get('sent', 0), 'message')} sent",
        f"{_n(notes.get('replies', 0), 'new reply', 'new replies')} read",
    ]
    return " ".join((", ".join(parts) + ".", *remarks(notes)))


def remarks(notes: dict[str, Any]) -> list[str]:
    """What a reader should know about the sending, when there is something."""

    found = []
    if notes.get("slow"):
        why = str(notes["slow"])
        found.append(f"{SLOW}: {why}" + ("" if why.endswith((".", "!", "?", "…")) else "."))
    if notes.get("refused"):
        found.append(str(notes["refused"]))
    if notes.get("inbox_unread"):
        found.append(INBOX_UNREAD)
    return found


INBOX_UNREAD = (
    "Tin couldn't read the LinkedIn inbox, so replies are as of its last read and no "
    "follow-up went."
)
# How the remark about a slow week starts. The same one holds for days.
SLOW = "Fewer requests this week"
# The summary's section with those remarks, which the daily post repeats by this name.
SENDING = "Sending"
# The most days one report covers, when no run finished for longer.
REPORT_DAYS = 7


def report_days(last: datetime | None, now: datetime, zone: ZoneInfo) -> tuple[date, date]:
    """The whole days a run reports, first and last: yesterday, and the days before it that the
    last finished run (`last`, before today) was too early for. So a run after a weekend
    reports the weekend, and two runs on one day report the same days."""

    today = now.astimezone(zone).date()
    yesterday = today - timedelta(days=1)
    first = last.astimezone(zone).date() if last else yesterday
    return max(min(first, yesterday), today - timedelta(days=REPORT_DAYS)), yesterday


def days_words(first: date, last: date) -> str:
    if first == last:
        return f"{first:%a %b} {first.day}"
    return f"{first:%a %b} {first.day} to {last:%a %b} {last.day}"


def day_line(days: str, counts: dict[str, int | None]) -> str:
    """What happened on the days, counted by outreach_numbers.period. None is a number Tin
    couldn't read: said so, never as 0."""

    sent = counts["sent"] or 0
    parts = [f"{_n(sent, 'connection request')} sent"]
    if outside := counts.get("sent_outside_campaigns"):
        parts[0] += f" ({outside:,} outside a campaign)"
    if counts["accepted"] is None:
        parts.append(f"acceptances {numbers.NOT_MEASURED}")
    else:
        parts.append(f"{counts['accepted']:,} accepted")
    if counts["messaged_by_tin"]:
        parts.append(f"{_n(counts['messaged_by_tin'], 'person', 'people')} messaged by Tin")
    if counts["messaged_by_hand"]:
        parts.append(f"{_n(counts['messaged_by_hand'], 'person', 'people')} messaged by hand")
    if counts["replied"] is None:
        parts.append(f"replies {numbers.NOT_MEASURED}")
    else:
        parts.append(f"{counts['replied']:,} wrote back")
    return f"{days}: {', '.join(parts)}."


TABLE = ("So far", "Sent", "Accepted", "Acceptance rate", "Replied")
# Campaigns named in the table; the rest are one row, so a total and people asked outside a
# campaign always fit a summary's rows.
TABLE_CAMPAIGNS = 7


def table_rows(
    listed: list[dict[str, Any]], reached: list[dict[str, Any]], now: datetime
) -> list[list[str]]:
    """The sender's requests so far, by campaign: running campaigns first, then everything else
    they sent, so the rows always add up to the total."""

    groups = numbers.by_campaign(reached)
    named = [c for c in listed if c["status"] == "active" or groups.get(c["id"])]
    named.sort(key=lambda c: c["status"] != "active")
    named = named[:TABLE_CAMPAIGNS]
    rows = [(c["name"], groups.pop(c["id"], [])) for c in named]
    outside = groups.pop(None, [])
    if rest := [contact for found in groups.values() for contact in found]:
        rows.append(("Other campaigns", rest))
    if outside:
        rows.append(("Outside a campaign", outside))
    if len(rows) > 1:
        rows.append(("Total", reached))
    return [[name, *standing_cells(numbers.standing(found, now))] for name, found in rows]


STANDS = {"open": "Not handed over yet.", "handed_over": "Handed over.", "closed": "Closed."}


async def outcomes(conn, people: list[UUID]) -> dict[UUID, str]:
    """What became of people who wrote back, in a sentence or two, for a client's channel. A
    teammate's own note stays in Tin: only a run's is said."""

    rows = await conn.fetch(
        "SELECT id, lead_status, "
        "CASE WHEN status_set_by_kind = 'run' THEN status_note END AS note "
        "FROM records WHERE id = ANY($1::uuid[])",
        people,
    )
    return {
        row["id"]: " ".join(
            bit for bit in (STANDS.get(row["lead_status"] or ""), row["note"]) if bit
        )
        for row in rows
    }


def standing_cells(found: dict[str, Any]) -> list[str]:
    reply = found["reply"]
    return [
        f"{found['sent']:,}",
        f"{found['accepted']:,}" if found["accepted"] is not None else "–",
        numbers.acceptance_words(found),
        f"{reply['count']:,} of {reply['of']:,}" if reply else "–",
    ]


RATE_NOTE = (
    f"The acceptance rate counts requests sent at least {numbers.ANSWER_DAYS} days ago, so new "
    "ones don't pull it down. Replied is out of those who could: they accepted, or were "
    "connected already."
)


def render(
    line: str | None,
    rows: list[list[str]],
    notes: dict[str, Any],
    details: dict[str, list[dict[str, Any]]],
    *,
    now: datetime,
    zone: ZoneInfo,
) -> str:
    """The report: the days' line, each campaign so far, then the people behind the numbers and
    what this run did."""

    lines = [
        "# LinkedIn campaigns",
        "",
        f"Updated {now.astimezone(zone):%-d %b %Y, %H:%M} ({zone.key}).",
        "",
    ]
    if line:
        lines += [line, ""]
    lines += ["## Campaigns", ""]
    if rows:
        lines += [
            "| " + " | ".join(TABLE) + " |",
            "|---|---:|---:|---:|---:|",
            *("| " + " | ".join(_cell(cell) for cell in row) + " |" for row in rows),
            "",
            RATE_NOTE,
        ]
    else:
        lines.append("No campaign is running.")
    sections = (
        ("Accepted", "accepted"),
        ("Wrote back", "replies"),
        ("Messaged", "messaged"),
        ("This run", None),
        ("Joined today", "enrolled"),
        ("Left out today", "passed"),
        ("Couldn't go", "skipped"),
    )
    for heading, key in sections:
        if key is None:
            lines += ["", f"## {heading}", "", sentence(notes)]
            continue
        items = details.get(key) or []
        if not items:
            continue
        lines += ["", f"## {heading}", ""]
        lines += [
            f"- {_cell(item['name'])}"
            + (f" ({_cell(item['campaign'])})" if item.get("campaign") else "")
            + (f": {_cell(item['reason'])}" if item.get("reason") else "")
            for item in items[:200]
        ]
        if len(items) > 200:
            lines.append(f"- And {len(items) - 200:,} more.")
    return "\n".join(lines) + "\n"


def summary(
    line: str | None,
    rows: list[list[str]],
    notes: dict[str, Any],
    details: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """The post for the saved workflow's channels: the days' line, the campaigns so far, who
    wrote back with what became of each, and what to know about the sending."""

    sections = []
    if replies := details.get("replies") or []:
        sections.append(
            {
                "heading": "Wrote back",
                "items": [
                    {
                        "text": f"{item['name']} ({item['campaign']}): {item['reason']}",
                        "url": item.get("url"),
                        "label": "Thread" if item.get("url") else None,
                    }
                    for item in replies[:20]
                ],
            }
        )
    if line and (known := remarks(notes)):
        sections.append(
            {"heading": SENDING, "items": [{"text": text, "url": None} for text in known]}
        )
    return {
        "version": 1,
        "headline": line or sentence(notes),
        "table": {"columns": list(TABLE), "rows": rows},
        "sections": sections,
    }


def reply_since(anchor: datetime) -> datetime:
    return (anchor if anchor.tzinfo else anchor.replace(tzinfo=UTC)) - timedelta(days=REPLY_DAYS)
