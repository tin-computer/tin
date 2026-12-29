"""Campaigns: one sender, a saved sequence of steps and the leads enrolled in it.

A lead is in one campaign at a time (`campaign_enrollments`, one open row per person). Where a
lead stands (queued, sent, replied) is never stored: it is read from the campaign's connection
requests and the sender's inbox each time, so it can't drift from what went out.

A campaign keeps its people and its sequence. Its sender's daily run
(`outreach.linkedin_campaign`, campaign_run.py) sends the steps: `next_step` says what a lead
is due.

A campaign with a `tag` began as a run on one People tag, before campaigns were rows. It is a
campaign like the others, except that code enrolls its tag's people, best fit first, instead
of the model placing leads in it. Its id is the saved workflow it began as, so the requests
that run queued already point here (`adopt`).
"""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4

from tin_lite import daily_clock
from tin_lite.linkedin_invitations import NOTE_LIMIT
from tin_lite.linkedin_messages import MESSAGE_LIMIT

NAME_LENGTH = 80
DESCRIPTION_LENGTH = 2000
STATUSES = ("active", "paused", "finished", "archived")
STEP_KINDS = ("connection_request", "message_after_accept", "follow_up")
STEP_NAMES = {
    "connection_request": "Connection request",
    "message_after_accept": "Message after accept",
    "follow_up": "Follow-up",
}
MAX_STEPS = 10
MAX_DELAY_DAYS = 90
# What a message may name. `{mutual_name}` is a mutual connection of the sender and the lead.
VARIABLES = ("first_name", "company", "title", "mutual_name")
_VARIABLE = re.compile(r"\{([^{}\n]{0,40})\}")
# A request that went out, whatever came of it.
SENT = ("sent", "accepted", "not_pending")
# Who a campaign lists: everyone in it now, everyone something went out to, wherever they are
# since (removed, moved, closed, never accepted: what was sent stays), and whoever a person
# closed or handed over from it. `_LISTS` is that rule over an enrollment `e`, its request `q`
# and its messages `msgs`; the numbers over them are outreach_numbers'.
COUNTED = ("replied", "handed_over", "closed")
STATES = ("queued", "sent", "followed_up", "replied")
PEOPLE_PAGE = 200
# A request that reached nobody: the lead can't get the campaign's first step. One LinkedIn
# refused is asked once more on its `ask_again_at`, when it has one.
DEAD_REQUEST = ("unknown_person", "refused")
# Messages LinkedIn wouldn't deliver to a lead before the campaign lets them go.
FAILED_MESSAGES = 2


class CampaignError(ValueError):
    """A change Tin refuses, with the sentence a member reads."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def clean_name(value: Any) -> str:
    name = " ".join(str(value or "").split())
    if not 0 < len(name) <= NAME_LENGTH:
        raise CampaignError("invalid", f"Name the campaign in 1 to {NAME_LENGTH} characters.")
    return name


def checked_steps(steps: Any) -> list[dict[str, Any]]:
    """A sequence as it is saved: each step's kind, wait and words, checked. The first step has
    no wait (it goes out when the lead joins); a connection request can only come first."""

    if not isinstance(steps, list) or len(steps) > MAX_STEPS:
        raise CampaignError("invalid", f"A sequence has up to {MAX_STEPS} steps.")
    checked = []
    for index, step in enumerate(steps):
        number = index + 1
        if not isinstance(step, dict) or step.get("kind") not in STEP_KINDS:
            raise CampaignError("invalid", f"Step {number} isn't a kind of step Tin sends.")
        kind = step["kind"]
        body = str(step.get("body") or "").strip()
        if kind == "connection_request":
            if index:
                raise CampaignError("invalid", "A connection request can only be the first step.")
            if len(body) > NOTE_LIMIT:
                raise CampaignError(
                    "invalid", f"A connection request's note is up to {NOTE_LIMIT} characters."
                )
        else:
            if not body:
                raise CampaignError("invalid", f"Step {number} needs a message.")
            if len(body) > MESSAGE_LIMIT:
                raise CampaignError(
                    "invalid", f"Step {number}'s message is up to {MESSAGE_LIMIT:,} characters."
                )
        unknown = sorted({name for name in _VARIABLE.findall(body) if name not in VARIABLES})
        if unknown:
            known = ", ".join("{" + name + "}" for name in VARIABLES)
            raise CampaignError(
                "invalid",
                f"Step {number} names {{{unknown[0]}}}, which Tin can't fill. Use {known}.",
            )
        delay = None
        if index:
            delay = step.get("delay_days")
            lowest = 1 if kind == "follow_up" else 0
            if type(delay) is not int or not lowest <= delay <= MAX_DELAY_DAYS:
                raise CampaignError(
                    "invalid", f"Step {number} waits {lowest} to {MAX_DELAY_DAYS} days."
                )
        checked.append(
            {
                "kind": kind,
                "delay_days": delay,
                # A follow-up is only for someone who hasn't written back.
                "only_if_no_reply": kind == "follow_up",
                "body": body,
            }
        )
    return checked


def fill(body: str, lead: dict[str, Any]) -> tuple[str, list[str]]:
    """A step's words for one lead, and the variables Tin has nothing for (left as written)."""

    missing: list[str] = []

    def value(match: re.Match) -> str:
        name = match.group(1)
        found = str(lead.get(name) or "").strip()
        if name in VARIABLES and found:
            return found
        if name in VARIABLES and name not in missing:
            missing.append(name)
        return match.group(0)

    return _VARIABLE.sub(value, body), missing


def first_name(name: str | None) -> str:
    parts = (name or "").split()
    return parts[0] if parts else ""


# A campaign's rule: which open leads its sender's daily run puts in it by itself.
RULE_SOURCES = ("profile_view", "post_reaction", "site_visit")
RULE_SOURCE_WORDS = {
    "profile_view": "profile viewers",
    "post_reaction": "people who engaged with a post",
    "site_visit": "site visitors",
}
# 1 to 4 was the scale before: a 3 there would let in nearly everyone on this one.
RULE_FIT_RANGE = (5, 100)
RULE_DAILY = 5
RULE_DAILY_RANGE = (1, 25)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def checked_rule(rule: Any) -> dict[str, Any] | None:
    """A rule as it is kept: `sources` (any of RULE_SOURCES, in that order), `fit_min` and
    `daily`. A rule given no `fit_min` keeps none and takes the fit Tin calls good
    (`people_icp.FIT_SHOWN`), so it follows the scale fit is on. None or {} is no rule."""

    if rule is None or rule == {}:
        return None
    if not isinstance(rule, dict) or set(rule) - {"sources", "fit_min", "daily"}:
        raise CampaignError("invalid", "A rule has sources, fit_min and daily.")
    sources = rule.get("sources")
    if (
        not isinstance(sources, list)
        or not sources
        or any(source not in RULE_SOURCES for source in sources)
    ):
        raise CampaignError(
            "invalid", "A rule's sources are any of profile_view, post_reaction and site_visit."
        )
    fit = None
    if rule.get("fit_min") is not None:
        fit = _number(rule["fit_min"])
        if fit is None or not RULE_FIT_RANGE[0] <= fit <= RULE_FIT_RANGE[1]:
            raise CampaignError(
                "invalid", "A rule's fit_min is a fit from 5 to 100; 70 is a good one."
            )
    daily = rule.get("daily", RULE_DAILY)
    if (
        isinstance(daily, bool)
        or not isinstance(daily, int)
        or not RULE_DAILY_RANGE[0] <= daily <= RULE_DAILY_RANGE[1]
    ):
        raise CampaignError("invalid", "A rule takes 1 to 25 people a day.")
    return {
        "sources": [source for source in RULE_SOURCES if source in sources],
        "fit_min": fit,
        "daily": daily,
    }


def rule_of(campaign: dict[str, Any]) -> dict[str, Any] | None:
    """The campaign row's rule with the fit it takes from, or None when it has none."""

    from tin_lite import people_icp

    if not campaign.get("rule_sources"):
        return None
    fit = campaign["rule_fit_min"]
    return {
        "sources": list(campaign["rule_sources"]),
        "fit_min": float(people_icp.FIT_SHOWN if fit is None else fit),
        "daily": campaign["rule_daily"],
    }


def rule_words(rule: dict[str, Any]) -> str:
    *others, last = [RULE_SOURCE_WORDS[source] for source in rule["sources"]]
    who = f"{', '.join(others)} and {last}" if others else last
    return f"Takes {who} with a fit of {rule['fit_min']:g} or more, {rule['daily']} a day"


async def set_rule(conn, project_id: UUID, campaign_id: UUID, rule: Any) -> None:
    """Give the campaign a rule, or take it away (None or {}). A campaign that takes a People
    tag keeps to its tag."""

    checked = checked_rule(rule)
    campaign = await get(conn, project_id, campaign_id)
    if campaign is None:
        raise CampaignError("not_found", "This campaign is no longer here.")
    if checked and campaign["tag"]:
        raise CampaignError(
            "conflict", "This campaign takes a People tag, so it can't take a rule too."
        )
    await conn.execute(
        """UPDATE campaigns SET rule_sources = $3, rule_fit_min = $4, rule_daily = $5,
               updated_at = now()
           WHERE project_id = $1 AND id = $2""",
        project_id,
        campaign_id,
        checked["sources"] if checked else None,
        checked["fit_min"] if checked else None,
        checked["daily"] if checked else None,
    )


async def create(conn, project_id: UUID, *, name: str, sender: str, member: str) -> UUID:
    name = clean_name(name)
    if await conn.fetchval(
        "SELECT 1 FROM campaigns WHERE project_id = $1 AND lower(name) = lower($2) "
        "AND status <> 'archived'",
        project_id,
        name,
    ):
        raise CampaignError("conflict", f"There's already a campaign named {name}.")
    campaign_id = uuid4()
    # Paused until it has steps and a member resumes it.
    await conn.execute(
        """INSERT INTO campaigns (id, project_id, name, sender, status, created_by)
           VALUES ($1, $2, $3, $4, 'paused', $5)""",
        campaign_id,
        project_id,
        name,
        sender,
        member,
    )
    return campaign_id


async def get(conn, project_id: UUID, campaign_id: UUID) -> dict[str, Any] | None:
    row = await conn.fetchrow(
        "SELECT * FROM campaigns WHERE project_id = $1 AND id = $2 AND status <> 'archived'",
        project_id,
        campaign_id,
    )
    return dict(row) if row else None


async def listed(conn, project_id: UUID) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        "SELECT * FROM campaigns WHERE project_id = $1 AND status <> 'archived' "
        "ORDER BY created_at DESC, id",
        project_id,
    )
    return [dict(row) for row in rows]


async def rename(conn, project_id: UUID, campaign_id: UUID, name: str) -> None:
    name = clean_name(name)
    if await conn.fetchval(
        "SELECT 1 FROM campaigns WHERE project_id = $1 AND lower(name) = lower($2) "
        "AND status <> 'archived' AND id <> $3",
        project_id,
        name,
        campaign_id,
    ):
        raise CampaignError("conflict", f"There's already a campaign named {name}.")
    await conn.execute(
        "UPDATE campaigns SET name = $3, updated_at = now() WHERE project_id = $1 AND id = $2",
        project_id,
        campaign_id,
        name,
    )


def clean_description(value: Any) -> str | None:
    """A description as it is kept: trimmed, None when empty. Line breaks stay."""

    text = str(value or "").strip()
    if len(text) > DESCRIPTION_LENGTH:
        raise CampaignError("invalid", f"A description is up to {DESCRIPTION_LENGTH:,} characters.")
    return text or None


async def describe(conn, project_id: UUID, campaign_id: UUID, description: Any) -> None:
    await conn.execute(
        "UPDATE campaigns SET description = $3, updated_at = now() "
        "WHERE project_id = $1 AND id = $2",
        project_id,
        campaign_id,
        clean_description(description),
    )


async def set_status(conn, project_id: UUID, campaign_id: UUID, status: str) -> None:
    """Pause, resume or archive a campaign made here. Archiving keeps its history and lets its
    leads go: they read "No campaign" again."""

    if status not in ("active", "paused", "archived"):
        raise CampaignError("invalid", "A campaign is active, paused or deleted.")
    async with conn.transaction():
        campaign = await conn.fetchrow(
            "SELECT * FROM campaigns WHERE project_id = $1 AND id = $2 FOR UPDATE",
            project_id,
            campaign_id,
        )
        if campaign is None or campaign["status"] == "archived":
            raise CampaignError("not_found", "This campaign is no longer here.")
        if status == "active" and not campaign["sequence_version"]:
            raise CampaignError("conflict", "Add a step to the sequence before starting it.")
        await conn.execute(
            "UPDATE campaigns SET status = $2, updated_at = now() WHERE id = $1",
            campaign_id,
            status,
        )
        if status == "archived":
            await conn.execute(
                """UPDATE campaign_enrollments SET ended_at = now(),
                       end_reason = 'campaign_deleted'
                   WHERE campaign_id = $1 AND ended_at IS NULL""",
                campaign_id,
            )
        if status != "active":
            # Paused or deleted: what waits in the sender's line doesn't go. A paused
            # campaign's leads are due again once it resumes.
            await conn.execute(
                """UPDATE linkedin_messages SET status = 'not_sent', settled_at = now()
                   WHERE campaign_id = $1 AND status = 'queued'""",
                campaign_id,
            )
            # `not_sent`, not `declined`: a member's own "no" keeps a person out of their
            # line for good, and nobody said no here.
            await conn.execute(
                """UPDATE linkedin_requests q SET status = 'not_sent', settled_at = now()
                   FROM linkedin_request_batches b
                   WHERE b.id = q.batch_id AND b.campaign_id = $1 AND q.status = 'queued'""",
                campaign_id,
            )


async def set_personalize(conn, project_id: UUID, campaign_id: UUID, personalize: bool) -> None:
    """Whether Tin adapts each message's saved words to the person, or sends them as saved
    with the variables filled."""

    await conn.execute(
        "UPDATE campaigns SET personalize = $3, updated_at = now() "
        "WHERE project_id = $1 AND id = $2",
        project_id,
        campaign_id,
        personalize,
    )


async def steps(conn, campaign: dict[str, Any]) -> list[dict[str, Any]]:
    """The campaign's saved sequence. A tag campaign that was never given one sends what its
    run sent before campaigns had steps: one connection request, with its newest note."""

    if campaign["tag"] and not campaign["sequence_version"]:
        note = await conn.fetchval(
            """SELECT q.note FROM linkedin_requests q
               JOIN linkedin_request_batches b ON b.id = q.batch_id
               WHERE b.campaign_id = $1 ORDER BY q.created_at DESC LIMIT 1""",
            campaign["id"],
        )
        return [
            {
                "position": 1,
                "kind": "connection_request",
                "delay_days": None,
                "only_if_no_reply": False,
                "body": note or "",
            }
        ]
    rows = await conn.fetch(
        """SELECT position, kind, delay_days, only_if_no_reply, body FROM campaign_steps
           WHERE campaign_id = $1 AND version = $2 ORDER BY position""",
        campaign["id"],
        campaign["sequence_version"],
    )
    return [dict(row) for row in rows]


def shape(saved: list[dict[str, Any]]) -> dict[str, Any]:
    """What a sequence does, for its icons on the Campaigns list: whether it opens with a
    connection request, whether that request has a note, and how many messages follow."""

    request = bool(saved) and saved[0]["kind"] == "connection_request"
    return {
        "request": request,
        "note": request and bool((saved[0]["body"] or "").strip()),
        "messages": sum(1 for step in saved if step["kind"] != "connection_request"),
    }


async def shapes(conn, listed: list[dict[str, Any]]) -> dict[UUID, dict[str, Any]]:
    """`shape` for each listed campaign: the saved sequences in one query, and a tag campaign
    never given one as `steps` reads it."""

    saved = await conn.fetch(
        """SELECT s.campaign_id, s.kind, s.body FROM campaign_steps s
           JOIN campaigns k ON k.id = s.campaign_id AND k.sequence_version = s.version
           WHERE s.campaign_id = ANY($1::uuid[]) ORDER BY s.campaign_id, s.position""",
        [c["id"] for c in listed if c["sequence_version"]],
    )
    found: dict[UUID, list[dict[str, Any]]] = {c["id"]: [] for c in listed}
    for row in saved:
        found[row["campaign_id"]].append(dict(row))
    for campaign in listed:
        if campaign["tag"] and not campaign["sequence_version"]:
            found[campaign["id"]] = await steps(conn, campaign)
    return {key: shape(rows) for key, rows in found.items()}


async def save_steps(
    conn, project_id: UUID, campaign_id: UUID, steps: Any, *, member: str
) -> list[dict[str, Any]]:
    """Save the whole sequence as a new version. Earlier versions stay, so what people already
    got is still on record."""

    checked = checked_steps(steps)
    async with conn.transaction():
        campaign = await conn.fetchrow(
            "SELECT * FROM campaigns WHERE project_id = $1 AND id = $2 FOR UPDATE",
            project_id,
            campaign_id,
        )
        if campaign is None or campaign["status"] == "archived":
            raise CampaignError("not_found", "This campaign is no longer here.")
        version = campaign["sequence_version"] + 1
        for position, step in enumerate(checked, start=1):
            await conn.execute(
                """INSERT INTO campaign_steps (campaign_id, version, position, kind, delay_days,
                       only_if_no_reply, body, saved_by)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8)""",
                campaign_id,
                version,
                position,
                step["kind"],
                step["delay_days"],
                step["only_if_no_reply"],
                step["body"],
                member,
            )
        # A campaign with no steps left can't keep running.
        await conn.execute(
            """UPDATE campaigns SET sequence_version = $2, updated_at = now(),
                   status = CASE WHEN $3 AND status = 'active' THEN 'paused' ELSE status END
               WHERE id = $1""",
            campaign_id,
            version,
            not checked,
        )
    return [{"position": index, **step} for index, step in enumerate(checked, start=1)]


# One-to-one threads of the sender with the enrolled person: a participant is the person by
# LinkedIn profile ID or slug.
_THREAD_OF = """
    c.project_id = e.project_id AND c.member = k.sender AND NOT c.group_chat
    AND EXISTS (
        SELECT 1 FROM jsonb_array_elements(c.participants) p
        JOIN record_identifiers i ON i.project_id = c.project_id
         AND ((i.kind = 'linkedin_member' AND i.value = p->>'member')
           OR (i.kind = 'linkedin_slug' AND lower(i.value) = lower(p->>'slug')))
        JOIN records x ON x.id = i.record_id
        WHERE COALESCE(x.merged_into, x.id) = e.record_id)"""

_LISTS = """(e.end_reason IS NULL OR e.end_reason = ANY(${}::text[])
           OR q.status = ANY(${}::text[]) OR msgs.message_times IS NOT NULL)"""

# Words compared as LinkedIn shows them: trimmed, with any run of spaces or line breaks as one.
_WORDS = "btrim(regexp_replace({}, '[[:space:]]+', ' ', 'g'))"

# Each enrollment with its person, the campaign's request to them and their first reply: the
# first message they wrote the sender after the request went out. LinkedIn shows an accepted
# request's note in the thread as the person's own message, so that one doesn't count.
# `by_hand_at` is when the sender first wrote them since they joined in a message Tin didn't
# send: their own words from LinkedIn, the request's note and Tin's messages left out (Tin's
# by LinkedIn's message ID where it gave one, else by the words).
_PEOPLE = f"""
    SELECT e.id AS enrollment_id, e.record_id, e.campaign_id, e.enrolled_at, e.ended_at,
        e.end_reason, e.reason, e.enrolled_by_kind,
        q.status AS request_status, q.queued_at, q.sent_at, q.settled_at, q.note,
        q.ask_again_at,
        k.sender, k.name AS campaign_name, k.status AS campaign_status,
        (SELECT p.timezone FROM projects p WHERE p.id = e.project_id) AS zone,
        msgs.message_times, msgs.messages_waiting, msgs.messages_failed,
        reply.created_at AS replied_at, reply.body AS reply_body,
        reply.conversation_id AS reply_thread, reply.url AS reply_url,
        by_hand.created_at AS by_hand_at,
        r.lead_status, r.close_reason,
        (SELECT value_text FROM record_values v WHERE v.record_id = r.id AND v.field = 'name')
            AS name,
        (SELECT value_text FROM record_values v WHERE v.record_id = r.id AND v.field = 'company')
            AS company,
        (SELECT value_text FROM record_values v WHERE v.record_id = r.id AND v.field = 'position')
            AS position,
        (SELECT value_text FROM record_values v WHERE v.record_id = r.id AND v.field = 'headline')
            AS headline,
        (SELECT value_number FROM record_values v WHERE v.record_id = r.id
            AND v.field = 'fit_score') AS fit,
        (SELECT min(i.value) FROM record_identifiers i WHERE i.record_id = r.id
            AND i.kind = 'linkedin_slug') AS slug,
        (SELECT min(i.value) FROM record_identifiers i WHERE i.record_id = r.id
            AND i.kind = 'linkedin_member') AS linkedin_member,
        (SELECT x.state FROM record_relationships x WHERE x.record_id = r.id
            AND x.member = k.sender) AS relationship,
        (SELECT p.timezone FROM notification_channels n JOIN projects p ON p.id = n.project_id
            WHERE n.project_id = e.project_id AND n.daily_post) AS daily_zone
    FROM campaign_enrollments e
    JOIN campaigns k ON k.id = e.campaign_id
    JOIN records r ON r.id = e.record_id
    LEFT JOIN LATERAL (
        SELECT q.status, q.queued_at, q.sent_at, q.settled_at, q.note, q.ask_again_at
        FROM linkedin_requests q
        JOIN linkedin_request_batches b ON b.id = q.batch_id
        JOIN records m ON m.id = q.record_id
        WHERE b.campaign_id = e.campaign_id AND q.project_id = e.project_id
          AND COALESCE(m.merged_into, m.id) = e.record_id
          AND q.status NOT IN ('proposed', 'declined')
        ORDER BY q.queued_at DESC NULLS LAST, q.id LIMIT 1) q ON true
    LEFT JOIN LATERAL (
        SELECT array_agg(COALESCE(m.sent_at, m.attempted_at, m.created_at) ORDER BY m.step)
                   FILTER (WHERE m.status IN ('sent', 'uncertain')) AS message_times,
               count(*) FILTER (WHERE m.status IN ('queued', 'sending')) AS messages_waiting,
               count(*) FILTER (WHERE m.status IN ('refused', 'not_connected', 'unknown_person',
                                                   'no_name')) AS messages_failed
        FROM linkedin_messages m WHERE m.enrollment_id = e.id) msgs ON true
    LEFT JOIN LATERAL (
        SELECT msg.created_at, msg.body, c.conversation_id, c.url
        FROM linkedin_inbox_conversations c
        JOIN linkedin_inbox_messages msg ON msg.project_id = c.project_id
         AND msg.member = c.member AND msg.conversation_id = c.conversation_id
        WHERE COALESCE(q.sent_at, msgs.message_times[1]) IS NOT NULL
          AND msg.direction = 'inbound'
          AND msg.created_at > COALESCE(q.sent_at, msgs.message_times[1])
          AND (q.note IS NULL
               OR regexp_replace(btrim(msg.body), '[[:space:]]+', ' ', 'g')
                  <> regexp_replace(btrim(q.note), '[[:space:]]+', ' ', 'g'))
          -- After a move, what they write answers the campaign they moved to.
          AND (e.end_reason IS DISTINCT FROM 'moved' OR msg.created_at < e.ended_at)
          AND {_THREAD_OF}
        ORDER BY msg.created_at LIMIT 1) reply ON true
    LEFT JOIN LATERAL (
        SELECT msg.created_at
        FROM linkedin_inbox_conversations c
        JOIN linkedin_inbox_messages msg ON msg.project_id = c.project_id
         AND msg.member = c.member AND msg.conversation_id = c.conversation_id
        WHERE msg.direction = 'outbound'
          AND msg.created_at > e.enrolled_at
          AND (q.note IS NULL OR {_WORDS.format("msg.body")} <> {_WORDS.format("q.note")})
          AND NOT EXISTS (
              SELECT 1 FROM linkedin_messages t
              WHERE t.project_id = msg.project_id AND t.member = msg.member
                AND t.status IN ('sending', 'sent', 'uncertain')
                AND ((t.message_urn IS NOT NULL AND strpos(t.message_urn, msg.message_id) > 0)
                  OR (t.body IS NOT NULL
                      AND {_WORDS.format("t.body")} = {_WORDS.format("msg.body")})))
          AND {_THREAD_OF}
        ORDER BY msg.created_at LIMIT 1) by_hand ON true
    WHERE k.project_id = $1"""  # noqa: S608 - constant SQL


async def people_of(conn, project_id: UUID, campaign_ids: list[UUID]) -> list[dict[str, Any]]:
    """`people` for many campaigns in one query, for the Campaigns list and replies across
    campaigns. Same people, same states and same first reply as `people`, but the sender's
    one-to-one threads are matched to the people in them once for the whole answer, not once
    per message for each enrollment: on a project with a synced inbox the list read every
    inbound message of the sender for every person whose request went out."""

    if not campaign_ids:
        return []
    rows = await conn.fetch(_LISTED, project_id, list(campaign_ids), list(COUNTED), list(SENT))
    return _once([_person_row(row) for row in rows])


# The project's one-to-one threads with the person each one is with: a participant is the
# person by LinkedIn profile ID or slug, as in `_THREAD_OF`. Read once per query.
_THREADS = """
    WITH participants AS MATERIALIZED (
        SELECT c.member, c.conversation_id, c.url, p.value AS p
        FROM linkedin_inbox_conversations c
        CROSS JOIN LATERAL jsonb_array_elements(
            CASE WHEN jsonb_typeof(c.participants) = 'array' THEN c.participants
                 ELSE '[]'::jsonb END) p
        WHERE c.project_id = $1 AND NOT c.group_chat),
    threads AS MATERIALIZED (
        SELECT t.member, t.conversation_id, t.url, COALESCE(x.merged_into, x.id) AS record_id
        FROM participants t
        JOIN record_identifiers i ON i.project_id = $1 AND i.kind = 'linkedin_member'
         AND i.value = t.p->>'member'
        JOIN records x ON x.id = i.record_id
        UNION
        SELECT t.member, t.conversation_id, t.url, COALESCE(x.merged_into, x.id)
        FROM participants t
        JOIN record_identifiers i ON i.project_id = $1 AND i.kind = 'linkedin_slug'
         AND lower(i.value) = lower(t.p->>'slug')
        JOIN records x ON x.id = i.record_id)"""

_LISTED = f"""{_THREADS}
    SELECT e.id AS enrollment_id, e.record_id, e.campaign_id, e.enrolled_at, e.ended_at,
        e.end_reason, q.status AS request_status, q.queued_at, q.sent_at, q.settled_at,
        q.ask_again_at, msgs.message_times, msgs.messages_waiting, msgs.messages_failed,
        reply.created_at AS replied_at, reply.body AS reply_body,
        reply.conversation_id AS reply_thread, reply.url AS reply_url,
        r.lead_status, r.close_reason,
        (SELECT value_text FROM record_values v WHERE v.record_id = r.id AND v.field = 'name')
            AS name,
        (SELECT value_text FROM record_values v WHERE v.record_id = r.id AND v.field = 'company')
            AS company,
        (SELECT value_text FROM record_values v WHERE v.record_id = r.id AND v.field = 'position')
            AS position,
        (SELECT value_text FROM record_values v WHERE v.record_id = r.id AND v.field = 'headline')
            AS headline
    FROM campaign_enrollments e
    JOIN campaigns k ON k.id = e.campaign_id
    JOIN records r ON r.id = e.record_id
    LEFT JOIN LATERAL (
        SELECT q.status, q.queued_at, q.sent_at, q.settled_at, q.note, q.ask_again_at
        FROM linkedin_requests q
        JOIN linkedin_request_batches b ON b.id = q.batch_id
        JOIN records m ON m.id = q.record_id
        WHERE b.campaign_id = e.campaign_id AND q.project_id = e.project_id
          AND COALESCE(m.merged_into, m.id) = e.record_id
          AND q.status NOT IN ('proposed', 'declined')
        ORDER BY q.queued_at DESC NULLS LAST, q.id LIMIT 1) q ON true
    LEFT JOIN LATERAL (
        SELECT array_agg(COALESCE(m.sent_at, m.attempted_at, m.created_at) ORDER BY m.step)
                   FILTER (WHERE m.status IN ('sent', 'uncertain')) AS message_times,
               count(*) FILTER (WHERE m.status IN ('queued', 'sending')) AS messages_waiting,
               count(*) FILTER (WHERE m.status IN ('refused', 'not_connected', 'unknown_person',
                                                   'no_name')) AS messages_failed
        FROM linkedin_messages m WHERE m.enrollment_id = e.id) msgs ON true
    LEFT JOIN LATERAL (
        SELECT msg.created_at, msg.body, t.conversation_id, t.url
        FROM threads t
        JOIN linkedin_inbox_messages msg ON msg.project_id = e.project_id
         AND msg.member = t.member AND msg.conversation_id = t.conversation_id
        WHERE t.record_id = e.record_id AND t.member = k.sender
          AND COALESCE(q.sent_at, msgs.message_times[1]) IS NOT NULL
          AND msg.direction = 'inbound'
          AND msg.created_at > COALESCE(q.sent_at, msgs.message_times[1])
          AND (q.note IS NULL
               OR regexp_replace(btrim(msg.body), '[[:space:]]+', ' ', 'g')
                  <> regexp_replace(btrim(q.note), '[[:space:]]+', ' ', 'g'))
          AND (e.end_reason IS DISTINCT FROM 'moved' OR msg.created_at < e.ended_at)
        -- Not a bare created_at: Postgres would walk its index once per person, not the thread.
        ORDER BY msg.created_at + interval '0' LIMIT 1) reply ON true
    WHERE k.project_id = $1 AND e.campaign_id = ANY($2::uuid[])
      AND {_LISTS.format(3, 4)}
    ORDER BY e.enrolled_at DESC, e.id"""  # noqa: S608 - constant SQL


def state_of(row: dict[str, Any]) -> tuple[str, Any]:
    """Where a lead stands in its campaign, and since when: queued, sent (the request went
    out, or the first message to someone already connected), followed up (a later message
    went) or replied."""

    steps = step_dates(row)
    for state in reversed(STATES):
        if steps.get(state) is not None:
            return state, steps[state]
    return "queued", row["enrolled_at"]


def step_dates(row: dict[str, Any]) -> dict[str, Any]:
    """When the lead reached each state, for the ones they reached."""

    times = list(row.get("message_times") or [])
    requested = row.get("request_status") in SENT and row.get("sent_at") is not None
    sent = row["sent_at"] if requested else (times[0] if times else None)
    later = times if requested else times[1:]
    return {
        "queued": row.get("queued_at") or row["enrolled_at"],
        "sent": sent,
        "followed_up": later[0] if later else None,
        "replied": row.get("replied_at"),
    }


def connected(row: dict[str, Any]) -> bool:
    """Whether the campaign's sender is connected to the lead, as far as Tin knows."""

    return row.get("relationship") == "connected" or row.get("request_status") in (
        "accepted",
        "connected",
    )


def _after_days(since: datetime, days: int, zone: str | None) -> datetime:
    """When a step that waits `days` after `since` may go: from the start of that calendar day in
    the project's time zone. Tin's run often is what sees an accept, or sends the message before,
    a little after it starts; counted in whole 24 hours, the run a day later would come seconds
    too early and the step would wait one more day."""

    if not days:
        return since
    local = daily_clock.zone(zone)
    day = since.astimezone(local).date() + timedelta(days=days)
    return datetime.combine(day, time(0), tzinfo=local)


def next_step(steps: list[dict[str, Any]], row: dict[str, Any], now: datetime) -> dict[str, Any]:
    """What a lead in a campaign is due, from its saved steps and what already went:

    - {"action": "request"}: the connection request, with the first step's note;
    - {"action": "message", "step": n, "kind", "body"}: their nth message, n from 1;
    - {"action": "wait", "why", "until"}: nothing yet (a request waits for its answer, a step
      for its day, a message is on its way, a request LinkedIn refused for the day it is asked
      again: `refused`);
    - {"action": "none", "why"}: nothing more (they replied, the sender wrote them by hand:
      `by_hand`, the sequence is done, or LinkedIn won't take the step: `undeliverable`).

    A lead the sender is already connected to skips the connection request. Messages count by
    how many the lead has had, so a sequence saved again doesn't send anyone a step twice.

    Where the project has a daily post (`daily_zone`, notifications_daily.py), the first message
    after an accepted request also waits until the weekday after the post that names the
    person, so the sender can write first."""

    if row.get("replied_at") is not None:
        return {"action": "none", "why": "replied"}
    if row.get("by_hand_at") is not None:
        return {"action": "none", "why": "by_hand"}
    if (row.get("messages_failed") or 0) >= FAILED_MESSAGES:
        return {"action": "none", "why": "undeliverable"}
    messages = [step for step in steps if step["kind"] != "connection_request"]
    asks = bool(steps) and steps[0]["kind"] == "connection_request"
    status = row.get("request_status")
    if not connected(row):
        if not asks:
            return {"action": "none", "why": "not_connected"}
        if status in (None, "lapsed", "not_sent"):
            return {"action": "request", "note": steps[0]["body"]}
        again = row.get("ask_again_at") if status == "refused" else None
        if again is not None:
            if now < again:
                return {"action": "wait", "why": "refused", "until": again}
            return {"action": "request", "note": steps[0]["body"]}
        if status in DEAD_REQUEST:
            return {"action": "none", "why": "undeliverable"}
        if status == "not_pending":
            return {"action": "none", "why": "not_accepted"}
        return {"action": "wait", "why": "request", "until": None}
    if row.get("messages_waiting"):
        return {"action": "wait", "why": "sending", "until": None}
    times = list(row.get("message_times") or [])
    if len(times) >= len(messages):
        return {"action": "none", "why": "done"}
    step = messages[len(times)]
    accepted = row.get("settled_at") if status in ("accepted", "connected") else None
    since = times[-1] if times else (accepted or row["enrolled_at"])
    # The sequence's first step goes when the lead joins; every other waits its days.
    due = _after_days(since, step["delay_days"] or 0, row.get("zone"))
    zone = row.get("daily_zone")
    if not times and zone and status == "accepted" and accepted:
        due = max(due, daily_clock.hold_until(accepted, daily_clock.zone(zone)))
    if now < due:
        return {"action": "wait", "why": "delay", "until": due}
    return {"action": "message", "step": len(times) + 1, "kind": step["kind"], "body": step["body"]}


def _person_row(row) -> dict[str, Any]:
    found = dict(row)
    found["state"], found["state_at"] = state_of(found)
    return found


async def people(conn, project_id: UUID, campaign_id: UUID) -> list[dict[str, Any]]:
    """Everyone the campaign lists (`_LISTS`), once each: who is in it now, and everyone it
    sent something to. Newest first."""

    rows = await conn.fetch(
        _PEOPLE  # noqa: S608 - constant SQL
        + f""" AND e.campaign_id = $2 AND {_LISTS.format(3, 4)}
            ORDER BY e.enrolled_at DESC, e.id""",
        project_id,
        campaign_id,
        list(COUNTED),
        list(SENT),
    )
    return _once([_person_row(row) for row in rows])


def _once(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per person and campaign: someone taken out and put back has two enrollments. The
    one they are in now, else the one that got furthest, else the last; what came of an earlier
    one stays on it."""

    came = ("state", "state_at", "replied_at", "reply_body", "reply_thread", "reply_url")
    found: dict[tuple[UUID, UUID], list[dict[str, Any]]] = {}
    for row in rows:
        found.setdefault((row["campaign_id"], row["record_id"]), []).append(row)
    kept = []
    for times in found.values():
        furthest = max(times, key=lambda row: STATES.index(row["state"]))
        now = next((row for row in times if row["ended_at"] is None), furthest)
        if STATES.index(furthest["state"]) > STATES.index(now["state"]):
            now = {**now, **{key: furthest[key] for key in came}}
        kept.append(now)
    return kept


async def members(conn, project_id: UUID, campaign_ids: list[UUID]) -> dict[UUID, set[UUID]]:
    """Who each campaign lists besides those it sent something to (`_LISTS`): who is in it now,
    and whoever a person closed or handed over from it."""

    found: dict[UUID, set[UUID]] = {}
    for row in await conn.fetch(
        """SELECT campaign_id, record_id FROM campaign_enrollments
           WHERE project_id = $1 AND campaign_id = ANY($2::uuid[])
             AND (end_reason IS NULL OR end_reason = ANY($3::text[]))""",
        project_id,
        list(campaign_ids),
        list(COUNTED),
    ):
        found.setdefault(row["campaign_id"], set()).add(row["record_id"])
    return found


async def of_lead(conn, project_id: UUID, record_id: UUID) -> dict[str, Any] | None:
    """The lead's campaign for their pane: the one they're in, else the last one they were
    in, so whoever answers a reply sees who sent."""

    row = await conn.fetchrow(
        _PEOPLE  # noqa: S608 - constant SQL
        + """ AND e.record_id = $2 AND k.status <> 'archived'
            ORDER BY (e.ended_at IS NULL) DESC, e.enrolled_at DESC LIMIT 1""",
        project_id,
        record_id,
    )
    return _person_row(row) if row else None


async def thread(
    conn, project_id: UUID, sender: str, record_id: UUID, *, limit: int = 30
) -> list[dict[str, Any]]:
    """What the sender and the lead wrote each other, as Tin last read the sender's inbox:
    oldest first."""

    rows = await conn.fetch(
        """SELECT msg.created_at, msg.direction, msg.body, c.url
           FROM linkedin_inbox_conversations c
           JOIN linkedin_inbox_messages msg ON msg.project_id = c.project_id
            AND msg.member = c.member AND msg.conversation_id = c.conversation_id
           WHERE c.project_id = $1 AND c.member = $2 AND NOT c.group_chat
             AND EXISTS (
                 SELECT 1 FROM jsonb_array_elements(c.participants) p
                 JOIN record_identifiers i ON i.project_id = c.project_id
                  AND ((i.kind = 'linkedin_member' AND i.value = p->>'member')
                    OR (i.kind = 'linkedin_slug' AND lower(i.value) = lower(p->>'slug')))
                 JOIN records x ON x.id = i.record_id
                 WHERE COALESCE(x.merged_into, x.id) = $3)
           ORDER BY msg.created_at DESC LIMIT $4""",
        project_id,
        sender,
        record_id,
        limit,
    )
    return [dict(row) for row in reversed(rows)]


async def sent_messages(conn, enrollment_id: UUID) -> list[dict[str, Any]]:
    """The campaign's messages to one lead that went or may have gone, oldest first, with
    the words: the pane shows them even before the sender's inbox is read again."""

    rows = await conn.fetch(
        """SELECT step, step_kind, body, status, COALESCE(sent_at, attempted_at) AS at
           FROM linkedin_messages
           WHERE enrollment_id = $1 AND status IN ('sent', 'uncertain') ORDER BY step""",
        enrollment_id,
    )
    return [dict(row) for row in rows]


async def run_of(conn, project_id: UUID, sender: str) -> dict[str, Any] | None:
    """The saved workflow that runs the sender's campaigns each day (`outreach.linkedin_campaign` on
    their account), if the project has one: its status and when it runs next."""

    row = await conn.fetchrow(
        """SELECT pw.id, pw.status, pw.next_run_at, pw.schedule IS NOT NULL AS scheduled
           FROM project_workflows pw JOIN workflows w ON w.id = pw.workflow_id
           WHERE pw.project_id = $1 AND w.executor = 'outreach.linkedin_campaign'
             AND pw.status <> 'archived'
             AND COALESCE(NULLIF(pw.inputs->>'account', ''), pw.created_by_clerk_user_id) = $2
           ORDER BY (pw.status = 'active') DESC, pw.created_at DESC LIMIT 1""",
        project_id,
        sender,
    )
    return dict(row) if row else None


async def next_runs(conn, project_id: UUID, sender: str) -> list[datetime]:
    """When each active workflow that runs the sender's campaigns runs next: some have two a
    day, and either sends what is due."""

    rows = await conn.fetch(
        """SELECT pw.next_run_at FROM project_workflows pw
           JOIN workflows w ON w.id = pw.workflow_id
           WHERE pw.project_id = $1 AND w.executor = 'outreach.linkedin_campaign'
             AND pw.status = 'active' AND pw.next_run_at IS NOT NULL
             AND COALESCE(NULLIF(pw.inputs->>'account', ''), pw.created_by_clerk_user_id) = $2
           ORDER BY pw.next_run_at""",
        project_id,
        sender,
    )
    return [row["next_run_at"] for row in rows]


async def enroll(
    conn,
    project_id: UUID,
    campaign_id: UUID,
    record_ids: list[UUID],
    *,
    by_kind: str,
    by: str,
    reason: str = "",
) -> dict[str, str]:
    """Put leads in a campaign, each out of the one they were in. Returns what happened to
    each: "enrolled", "already" or why not. A closed lead, a customer and a forgotten person
    are refused. So is a lead the campaign's sender can't reach: not their connection, and
    either the campaign sends no connection request or the sender can't ask them
    (`linkedin_requests.pickable`: someone on the project already asked them, or the sender's
    own invitation waits). Whoever enrolls (a member, an agent or the daily run) gets the same
    answer."""

    from tin_lite import linkedin_requests as requests
    from tin_lite import people_records as records

    campaign = await get(conn, project_id, campaign_id)
    if campaign is None:
        raise CampaignError("not_found", "This campaign is no longer here.")
    saved = await steps(conn, campaign)
    # A campaign that opens with a message can only write to the sender's connections.
    connections_only = bool(saved) and saved[0]["kind"] != "connection_request"
    sender = campaign["sender"]
    outcome: dict[str, str] = {}
    async with conn.transaction():
        targets: dict[UUID, UUID] = {}
        for record_id in dict.fromkeys(record_ids):
            target = await records.current(conn, project_id, record_id)
            if target is None:
                outcome[str(record_id)] = "not in Leads"
            else:
                targets[record_id] = target
        found = set(targets.values())
        askable = (
            set(await requests.pickable(conn, project_id, sender, only=list(found)))
            if found and not connections_only
            else set()
        )
        for record_id, target in targets.items():
            row = await conn.fetchrow(
                """SELECT r.lead_status,
                       EXISTS (SELECT 1 FROM record_values v WHERE v.record_id = r.id
                               AND v.field = 'customer' AND v.value_text = 'yes') AS customer,
                       EXISTS (SELECT 1 FROM record_identifiers i WHERE i.record_id = r.id
                               AND i.kind IN ('linkedin_member', 'linkedin_slug')) AS linkedin,
                       (SELECT e.campaign_id FROM campaign_enrollments e
                        WHERE e.record_id = r.id AND e.ended_at IS NULL) AS campaign_id,
                       (SELECT x.state FROM record_relationships x WHERE x.record_id = r.id
                        AND x.member = $2) AS relationship,
                       -- This campaign's own request to them, still in its sender's line or
                       -- already out: coming back to the campaign needs no new one.
                       EXISTS (SELECT 1 FROM linkedin_requests q
                               JOIN linkedin_request_batches b ON b.id = q.batch_id
                               JOIN records m ON m.id = q.record_id
                               WHERE q.project_id = r.project_id AND b.campaign_id = $3
                                 AND COALESCE(m.merged_into, m.id) = r.id
                                 AND q.status NOT IN ('proposed', 'declined', 'lapsed',
                                                      'not_sent')) AS own_request,
                       -- A request waiting in the line of the campaign they'd leave: moving
                       -- them takes it back, so it doesn't stand in the way.
                       EXISTS (SELECT 1 FROM linkedin_requests q
                               JOIN linkedin_request_batches b ON b.id = q.batch_id
                               JOIN records m ON m.id = q.record_id
                               JOIN campaign_enrollments e ON e.record_id = r.id
                                AND e.ended_at IS NULL AND e.campaign_id = b.campaign_id
                               WHERE q.project_id = r.project_id AND q.status = 'queued'
                                 AND COALESCE(m.merged_into, m.id) = r.id) AS leaving_request
                   FROM records r WHERE r.id = $1 FOR UPDATE""",
                target,
                sender,
                campaign_id,
            )
            connected_ = row["relationship"] == "connected"
            refused = None
            if row["campaign_id"] == campaign_id:
                outcome[str(record_id)] = "already"
                continue
            if row["customer"]:
                refused = "a customer"
            elif row["lead_status"] != "open":
                refused = "closed" if row["lead_status"] == "closed" else "handed over"
            elif not row["linkedin"]:
                refused = "no LinkedIn profile"
            elif connections_only and not connected_:
                refused = "not a connection of the sender"
            if refused:
                outcome[str(record_id)] = refused
                continue
            moved = False
            if not (connected_ or target in askable or row["own_request"]):
                # Only what the move itself takes back may stand in the way: move them, ask
                # again, and put them back if the sender still can't ask.
                try:
                    if not row["leaving_request"]:
                        raise _NotAskable
                    async with conn.transaction():
                        await _end(conn, project_id, [target], "moved")
                        if target not in await requests.pickable(
                            conn, project_id, sender, only=[target]
                        ):
                            raise _NotAskable
                    moved = True
                except _NotAskable:
                    outcome[str(record_id)] = (
                        "already invited by the sender"
                        if row["relationship"] == "pending"
                        else "already asked to connect by someone on the project"
                    )
                    continue
            if not moved:
                await _end(conn, project_id, [target], "moved")
            await conn.execute(
                """INSERT INTO campaign_enrollments (id, project_id, record_id, campaign_id,
                       enrolled_by_kind, enrolled_by, reason)
                   VALUES ($1, $2, $3, $4, $5, $6, $7)""",
                uuid4(),
                project_id,
                target,
                campaign_id,
                by_kind,
                by[:200],
                " ".join(reason.split())[:500],
            )
            outcome[str(record_id)] = "enrolled"
    return outcome


class _NotAskable(Exception):
    """Rolls back a move `enroll` tried for a lead its sender can't ask after all."""


async def _end(conn, project_id: UUID, record_ids: list[UUID], reason: str) -> list[dict]:
    """End these leads' open enrollments, and take a campaign's request or message that hasn't
    gone out yet off its sender's line, so nothing more goes to them."""

    ended = await conn.fetch(
        """UPDATE campaign_enrollments e SET ended_at = now(), end_reason = $3
           WHERE e.project_id = $1 AND e.record_id = ANY($2::uuid[]) AND e.ended_at IS NULL
           RETURNING e.id, e.record_id, e.campaign_id""",
        project_id,
        record_ids,
        reason,
    )
    for row in ended:
        await conn.execute(
            """UPDATE linkedin_messages SET status = 'not_sent', settled_at = now()
               WHERE enrollment_id = $1 AND status = 'queued'""",
            row["id"],
        )
        await conn.execute(
            """UPDATE linkedin_requests q SET status = $4, settled_at = now()
               FROM linkedin_request_batches b, records m
               WHERE b.id = q.batch_id AND m.id = q.record_id AND b.campaign_id = $2
                 AND q.project_id = $1 AND COALESCE(m.merged_into, m.id) = $3
                 AND q.status = 'queued'""",
            project_id,
            row["campaign_id"],
            row["record_id"],
            # Only a member taking the lead out is their "no" to asking this person.
            "declined" if reason == "removed_by_member" else "not_sent",
        )
    return [dict(row) for row in ended]


async def leave(conn, project_id: UUID, record_ids: list[UUID], reason: str) -> int:
    """Take leads out of whatever campaign they're in: `removed_by_member` when a member chose
    "No campaign" (Tin never enrolls them again on its own), `closed` or `handed_over` when
    their status changed."""

    from tin_lite import people_records as records

    async with conn.transaction():
        targets = [
            target
            for record_id in dict.fromkeys(record_ids)
            if (target := await records.current(conn, project_id, record_id)) is not None
        ]
        return len(await _end(conn, project_id, targets, reason)) if targets else 0


async def adopt(
    conn,
    project_id: UUID,
    campaign_id: UUID,
    *,
    tag: str,
    member: str,
    note: str | None = None,
) -> None:
    """Keep the row of a campaign that takes a People tag's people: the row is made on its
    first run, with one connection request carrying `note` as its sequence when it has none,
    and everyone it asked before campaigns were rows is enrolled unless they're in another
    campaign or a member took them out of this one."""

    await conn.execute(
        """INSERT INTO campaigns (id, project_id, name, sender, status, tag, created_by)
           SELECT $1::uuid, $2::uuid,
               left($3::text, 76) || CASE WHEN EXISTS (
                   SELECT 1 FROM campaigns c WHERE c.project_id = $2::uuid
                     AND lower(c.name) = lower($3::text) AND c.status <> 'archived')
                   THEN ' ' || left($1::uuid::text, 3) ELSE '' END,
               $4::text, 'active', $3::text, $4::text
           ON CONFLICT DO NOTHING""",
        campaign_id,
        project_id,
        tag,
        member,
    )
    await conn.execute(
        """WITH made AS (
               UPDATE campaigns SET sequence_version = 1, updated_at = now()
               WHERE id = $1 AND project_id = $2 AND tag IS NOT NULL AND sequence_version = 0
               RETURNING id)
           INSERT INTO campaign_steps (campaign_id, version, position, kind, delay_days,
               only_if_no_reply, body, saved_by)
           SELECT id, 1, 1, 'connection_request', NULL, false,
               left(COALESCE($3::text, (
                   SELECT q.note FROM linkedin_requests q
                   JOIN linkedin_request_batches b ON b.id = q.batch_id
                   WHERE b.campaign_id = $1 ORDER BY q.created_at DESC LIMIT 1), ''), 300), $4
           FROM made""",
        campaign_id,
        project_id,
        note,
        member,
    )
    await conn.execute(
        """INSERT INTO campaign_enrollments (id, project_id, record_id, campaign_id,
               enrolled_by_kind, enrolled_by, reason, enrolled_at)
           SELECT DISTINCT ON (COALESCE(m.merged_into, m.id))
               gen_random_uuid(), q.project_id, COALESCE(m.merged_into, m.id), $2::uuid, 'run',
               $2::uuid::text, 'Has the campaign''s tag', COALESCE(q.queued_at, q.created_at)
           FROM linkedin_requests q
           JOIN linkedin_request_batches b ON b.id = q.batch_id
           JOIN records m ON m.id = q.record_id
           WHERE q.project_id = $1 AND b.campaign_id = $2::uuid
             AND q.status NOT IN ('proposed', 'declined')
             AND EXISTS (SELECT 1 FROM campaigns c WHERE c.id = $2::uuid)
             AND NOT EXISTS (SELECT 1 FROM campaign_enrollments e
                             WHERE e.record_id = COALESCE(m.merged_into, m.id)
                               AND (e.ended_at IS NULL OR e.campaign_id = $2::uuid))
           ORDER BY COALESCE(m.merged_into, m.id), COALESCE(q.queued_at, q.created_at) DESC
           ON CONFLICT DO NOTHING""",
        project_id,
        campaign_id,
    )
    # Whoever is in another campaign now was asked by this one too: listed here as moved, so
    # its people are everyone its requests went to.
    await conn.execute(
        """INSERT INTO campaign_enrollments (id, project_id, record_id, campaign_id,
               enrolled_by_kind, enrolled_by, reason, enrolled_at, ended_at, end_reason)
           SELECT DISTINCT ON (COALESCE(m.merged_into, m.id))
               gen_random_uuid(), q.project_id, COALESCE(m.merged_into, m.id), $2::uuid, 'run',
               $2::uuid::text, 'Has the campaign''s tag', COALESCE(q.queued_at, q.created_at),
               now(), 'moved'
           FROM linkedin_requests q
           JOIN linkedin_request_batches b ON b.id = q.batch_id
           JOIN records m ON m.id = q.record_id
           WHERE q.project_id = $1 AND b.campaign_id = $2::uuid AND q.sent_at IS NOT NULL
             AND q.status = ANY($3::text[])
             AND EXISTS (SELECT 1 FROM campaigns c WHERE c.id = $2::uuid)
             AND NOT EXISTS (SELECT 1 FROM campaign_enrollments e
                             WHERE e.record_id = COALESCE(m.merged_into, m.id)
                               AND e.campaign_id = $2::uuid)
           ORDER BY COALESCE(m.merged_into, m.id), COALESCE(q.queued_at, q.created_at) DESC""",
        project_id,
        campaign_id,
        list(SENT),
    )
