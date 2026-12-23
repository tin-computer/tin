"""Every outreach number Tin shares, counted in one place (docs/outreach-numbers.md).

The Campaigns page, MCP, the daily campaigns post and the weekly client update all count from
here, so the same question has the same answer everywhere. Nothing is stored twice: what is
counted is read live from the tables that already record it, as rows that never leave once they
happened:

- `contacts`: each time Tin first reached someone, with a connection request or, for people the
  sender already knew, a campaign's first message; when they accepted and when they wrote back.
  Taking someone out of a campaign, moving them or closing them changes who is in it now, never
  what was sent.
- `messages`: what Tin or the sender by hand wrote to those people.
- `leads`: each person once, on the day they first showed interest.

A number is a count of these rows, so it can always be opened to the names behind it. Two kinds
of number are never mixed: what happened in a period (`period`), and how the people asked have
answered so far (`standing`), the only one with rates. A rate always shows the counts behind it.
What Tin couldn't read is "not measured", never 0 (`reads`).

tests/test_outreach_numbers.py fails when another module counts these for itself.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from tin_lite import campaigns, people_icp
from tin_lite.linkedin_requests import CHECK_DAYS
from tin_lite.people_records import COMPANY_VISIT

# A request counts toward the acceptance rate once it had this long to be answered: most who
# accept do within a week, so a rate over yesterday's requests would only say they are new.
ANSWER_DAYS = 7
# How long the sender's own messages to someone asked outside a campaign count as part of the
# outreach: as long as the campaigns run reads their threads (campaign_run._THREADS). Later,
# it's two connections talking.
HAND_DAYS = 30
NOT_MEASURED = "not measured"
TOO_EARLY = "too early"
# A message that went, or that LinkedIn took without saying so: Tin never sends it again.
WENT = ("sent", "uncertain")
# What makes someone a lead: they accepted our request, whoever they are (Tin only asks people
# who fit), or they looked at a teammate's profile or the site and are a good fit or better.
LEAD_KINDS = ("accepted", "viewed", "visited")


def _words(column: str) -> str:
    return campaigns._WORDS.format(column)


# Each time Tin first reached someone, numbered oldest first. $1 project, $2 request statuses,
# $3 message statuses, $4 a sender or null.
_ASKS = f"""{campaigns._THREADS},
    asks AS MATERIALIZED (
        SELECT 'request' AS how, COALESCE(m.merged_into, m.id) AS person, q.member AS sender,
            b.campaign_id, q.sent_at, q.note,
            CASE WHEN q.status = 'accepted' THEN COALESCE(q.accepted_at, q.settled_at) END
                AS accepted_at
        FROM linkedin_requests q
        JOIN linkedin_request_batches b ON b.id = q.batch_id
        JOIN records m ON m.id = q.record_id
        WHERE q.project_id = $1 AND q.status = ANY($2::text[]) AND q.sent_at IS NOT NULL
          AND ($4::text IS NULL OR q.member = $4)),
    first_messages AS (
        SELECT COALESCE(r.merged_into, r.id) AS person, w.member AS sender, w.campaign_id,
            min(COALESCE(w.sent_at, w.attempted_at)) AS sent_at
        FROM linkedin_messages w
        JOIN campaign_enrollments e ON e.id = w.enrollment_id
        JOIN records r ON r.id = e.record_id
        WHERE w.project_id = $1 AND w.status = ANY($3::text[]) AND w.campaign_id IS NOT NULL
          AND ($4::text IS NULL OR w.member = $4)
        GROUP BY 1, 2, 3),
    contacts AS MATERIALIZED (
        SELECT row_number() OVER (ORDER BY c.sent_at, c.person, c.how, c.campaign_id) AS n, c.*
        FROM (
            SELECT * FROM asks
            UNION ALL
            SELECT 'message', f.person, f.sender, f.campaign_id, f.sent_at, NULL, NULL
            FROM first_messages f
            WHERE f.sent_at IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM asks a
                              WHERE a.person = f.person AND a.campaign_id = f.campaign_id)) c)"""  # noqa: S608 - constant SQL

# The contacts with what came back: the first message they wrote the sender after it. A message
# answers the contact that reached them last before it, so a reply is one reply even for someone
# two campaigns reached. LinkedIn shows an accepted request's note in the thread as theirs, so
# that one isn't a reply. $5 campaigns or null.
_CONTACTS = f"""{_ASKS},
    answers AS MATERIALIZED (
        SELECT DISTINCT ON (c.n) c.n, msg.created_at, msg.body, t.url
        FROM threads t
        JOIN linkedin_inbox_messages msg ON msg.project_id = $1
         AND msg.member = t.member AND msg.conversation_id = t.conversation_id
         AND msg.direction = 'inbound'
        JOIN contacts c ON c.person = t.record_id AND c.sender = t.member
         AND c.sent_at < msg.created_at
        WHERE (c.note IS NULL OR {_words("c.note")} <> {_words("msg.body")})
          AND NOT EXISTS (SELECT 1 FROM contacts later
                          WHERE later.person = c.person AND later.sender = c.sender
                            AND later.n > c.n AND later.sent_at < msg.created_at)
        ORDER BY c.n, msg.created_at)
    SELECT c.how, c.person, c.sender, c.campaign_id, c.sent_at, c.accepted_at,
        reply.created_at AS replied_at, reply.body AS reply, reply.url AS reply_url,
        (SELECT value_text FROM record_values v WHERE v.record_id = c.person
            AND v.field = 'name') AS name
    FROM contacts c
    LEFT JOIN answers reply ON reply.n = c.n
    WHERE $5::uuid[] IS NULL OR c.campaign_id = ANY($5)
    ORDER BY c.n"""  # noqa: S608 - constant SQL

# What was written to people in `contacts` between $5 and $6: Tin's own messages, and the
# sender's by hand from LinkedIn (outbound in their inbox, less the request's note and what Tin
# sent, by LinkedIn's message ID or else the words). Each belongs to the campaign that reached
# them last before it. What Tin sent is compared one way at a time, words first, so a long inbox
# is matched by hash and not every message against every other.
_MESSAGES = f"""{_ASKS},
    tins AS (
        SELECT COALESCE(r.merged_into, r.id) AS person, w.member AS sender, w.campaign_id,
            COALESCE(w.sent_at, w.attempted_at) AS at
        FROM linkedin_messages w
        LEFT JOIN campaign_enrollments e ON e.id = w.enrollment_id
        LEFT JOIN record_identifiers i ON e.id IS NULL AND i.project_id = $1
         AND i.kind = 'linkedin_member' AND i.value = w.target
        JOIN records r ON r.id = COALESCE(e.record_id, i.record_id)
        WHERE w.project_id = $1 AND w.status = ANY($3::text[])
          AND ($4::text IS NULL OR w.member = $4)),
    outbound AS MATERIALIZED (
        SELECT DISTINCT t.record_id AS person, t.member AS sender, msg.message_id,
            msg.created_at AS at, {_words("msg.body")} AS words
        FROM threads t
        JOIN linkedin_inbox_messages msg ON msg.project_id = $1
         AND msg.member = t.member AND msg.conversation_id = t.conversation_id
        WHERE msg.direction = 'outbound' AND msg.created_at >= $5 AND msg.created_at < $6
          AND ($4::text IS NULL OR t.member = $4)),
    went AS MATERIALIZED (
        SELECT w.member, w.message_urn, {_words("w.body")} AS words
        FROM linkedin_messages w
        WHERE w.project_id = $1 AND w.status IN ('sending', 'sent', 'uncertain')),
    notes AS MATERIALIZED (
        SELECT a.person, a.sender, {_words("a.note")} AS words FROM asks a
        WHERE a.note IS NOT NULL),
    other_words AS MATERIALIZED (
        SELECT o.* FROM outbound o
        WHERE NOT EXISTS (SELECT 1 FROM went w WHERE w.member = o.sender AND w.words = o.words)
          AND NOT EXISTS (SELECT 1 FROM notes n WHERE n.person = o.person
                            AND n.sender = o.sender AND n.words = o.words)),
    hands AS (
        SELECT o.person, o.sender, o.at FROM other_words o
        WHERE NOT EXISTS (SELECT 1 FROM went w WHERE w.member = o.sender
                            AND strpos(w.message_urn, o.message_id) > 0))
    SELECT w.by, w.person, w.sender, w.at, COALESCE(w.campaign_id, c.campaign_id) AS campaign_id
    FROM (SELECT 'tin' AS by, person, sender, campaign_id, at FROM tins
          WHERE at >= $5 AND at < $6
          UNION ALL
          SELECT 'hand', person, sender, NULL, at FROM hands) w
    JOIN LATERAL (
        SELECT c.campaign_id FROM contacts c
        WHERE c.person = w.person AND c.sender = w.sender AND c.sent_at <= w.at
          AND (w.by = 'tin' OR c.campaign_id IS NOT NULL
               OR c.sent_at > w.at - interval '{HAND_DAYS} days')
        ORDER BY c.n DESC LIMIT 1) c ON true
    ORDER BY w.at, w.person"""  # noqa: S608 - constant SQL

# Each person's first sign of interest. A visit Tin only matched to a company isn't a person's.
_LEADS = """
    SELECT DISTINCT ON (s.person) s.person, s.kind, s.at, s.fit
    FROM (
        SELECT COALESCE(m.merged_into, m.id) AS person, 'accepted' AS kind,
            COALESCE(q.accepted_at, q.settled_at) AS at, NULL::numeric AS fit
        FROM linkedin_requests q JOIN records m ON m.id = q.record_id
        WHERE q.project_id = $1 AND q.status = 'accepted'
        UNION ALL
        SELECT COALESCE(r.merged_into, r.id), e.kind, COALESCE(e.occurred_at, e.recorded_at),
            v.value_number
        FROM record_events e
        JOIN records r ON r.id = e.record_id
        JOIN record_values v ON v.record_id = COALESCE(r.merged_into, r.id) AND v.field = $2
         AND v.value_number >= $3
        WHERE e.project_id = $1 AND e.kind IN ('viewed', 'visited')
          AND e.detail->>'source' IS DISTINCT FROM $4) s
    WHERE s.at IS NOT NULL
    ORDER BY s.person, s.at, s.kind"""


async def contacts(
    conn,
    project_id: UUID,
    *,
    sender: str | None = None,
    campaign_ids: Iterable[UUID] | None = None,
) -> list[dict[str, Any]]:
    """Everyone Tin reached, oldest first: by one sender, or for some campaigns, or all. `how`
    is 'request' or 'message'; `campaign_id` is none for a request no campaign made."""

    rows = await conn.fetch(
        _CONTACTS,
        project_id,
        list(campaigns.SENT),
        list(WENT),
        sender,
        None if campaign_ids is None else list(campaign_ids),
    )
    return [dict(row) for row in rows]


async def messages(
    conn,
    project_id: UUID,
    since: datetime,
    until: datetime,
    *,
    sender: str | None = None,
) -> list[dict[str, Any]]:
    """What was written in [since, until) to people Tin had reached, `by` 'tin' or 'hand'. By
    hand counts for people in a campaign's contacts, and for HAND_DAYS after a request outside
    one. Messages to anyone else are the sender's own business and never counted."""

    rows = await conn.fetch(
        _MESSAGES,
        project_id,
        list(campaigns.SENT),
        list(WENT),
        sender,
        since,
        until,
    )
    return [dict(row) for row in rows]


async def leads(conn, project_id: UUID) -> list[dict[str, Any]]:
    """Every lead once, by the first thing that made them one (`kind`) and when (`at`)."""

    rows = await conn.fetch(_LEADS, project_id, people_icp.FIT, people_icp.FIT_SHOWN, COMPANY_VISIT)
    return sorted((dict(row) for row in rows), key=lambda row: (row["at"], str(row["person"])))


def _within(at: datetime | None, since: datetime, until: datetime) -> bool:
    return at is not None and since <= at < until


def period(
    reached: list[dict[str, Any]],
    written: list[dict[str, Any]],
    since: datetime,
    until: datetime,
) -> dict[str, int]:
    """What happened in [since, until): requests sent, how many people accepted, how many Tin
    or the sender by hand wrote to, and how many wrote back for the first time. Whoever
    accepted this week may have been asked last month, so these never make a rate."""

    def people(rows: Iterable[dict[str, Any]]) -> int:
        return len({row["person"] for row in rows})

    sent = [c for c in reached if c["how"] == "request" and _within(c["sent_at"], since, until)]
    wrote = [m for m in written if _within(m["at"], since, until)]
    return {
        "sent": len(sent),
        "sent_outside_campaigns": sum(1 for c in sent if c["campaign_id"] is None),
        "accepted": people(c for c in reached if _within(c["accepted_at"], since, until)),
        "messaged_by_tin": people(m for m in wrote if m["by"] == "tin"),
        "messaged_by_hand": people(m for m in wrote if m["by"] == "hand"),
        "replied": people(c for c in reached if _within(c["replied_at"], since, until)),
    }


def share(part: int, whole: int) -> dict[str, Any] | None:
    """A rate with the two counts that make it, or none when there is nothing to divide by."""

    return {"rate": round(part / whole, 3), "count": part, "of": whole} if whole else None


def acceptance(reached: Iterable[dict[str, Any]], now: datetime) -> dict[str, Any] | None:
    """The acceptance rate: of the requests sent ANSWER_DAYS ago or earlier, how many were
    accepted. None while there are none that old."""

    old = [
        c
        for c in reached
        if c["how"] == "request" and c["sent_at"] <= now - timedelta(days=ANSWER_DAYS)
    ]
    return share(sum(1 for c in old if c["accepted_at"] is not None), len(old))


def standing(reached: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """How the people reached have answered so far: how many Tin reached, how many accepted
    (none when no request was sent), the acceptance rate, how many wrote back, and that of
    those who could: who accepted, or was written to as a connection."""

    asked = [c for c in reached if c["how"] == "request"]
    accepted = [c for c in asked if c["accepted_at"] is not None]
    replied = [c for c in reached if c["replied_at"] is not None]
    could = [
        c
        for c in reached
        if c["how"] == "message" or c["accepted_at"] is not None or c["replied_at"] is not None
    ]
    return {
        "sent": len(reached),
        "accepted": len(accepted) if asked else None,
        "acceptance": acceptance(asked, now),
        "replied": len(replied),
        "reply": share(len(replied), len(could)),
    }


def by_campaign(rows: Iterable[dict[str, Any]]) -> dict[UUID | None, list[dict[str, Any]]]:
    """The rows of each campaign, and under None those no campaign sent."""

    found: dict[UUID | None, list[dict[str, Any]]] = {}
    for row in rows:
        found.setdefault(row["campaign_id"], []).append(row)
    return found


async def of_campaigns(
    conn, project_id: UUID, campaign_ids: list[UUID], now: datetime
) -> dict[UUID, dict[str, Any]]:
    """Each campaign's line: `standing` for everyone it reached, and `people`, those and
    whoever is still in it. Someone removed or moved after their request went out stays in
    both; someone who left before anything went out is in neither."""

    reached = by_campaign(await contacts(conn, project_id, campaign_ids=campaign_ids))
    inside = await campaigns.members(conn, project_id, campaign_ids)
    return {
        campaign_id: {
            "people": len(
                inside.get(campaign_id, set()) | {c["person"] for c in reached.get(campaign_id, [])}
            ),
            **standing(reached.get(campaign_id, []), now),
        }
        for campaign_id in campaign_ids
    }


async def reads(conn, project_id: UUID, sender: str) -> dict[str, datetime | None]:
    """How far Tin has read the sender's LinkedIn: when it last read who accepted, and their
    inbox. Something later than this isn't 0, it is not measured. With no request Tin still
    reads the answer of (CHECK_DAYS), there is nothing to read, so who accepted is known up to
    now."""

    row = await conn.fetchrow(
        """SELECT
               CASE WHEN EXISTS (SELECT 1 FROM linkedin_requests
                                 WHERE project_id = $1 AND member = $2
                                   AND status IN ('sent', 'uncertain') AND settled_at IS NULL
                                   AND attempted_at >= now() - make_interval(days => $3))
                    THEN (SELECT GREATEST(quick_ok_at, daily_ok_at) FROM linkedin_accept_reads
                          WHERE project_id = $1 AND member = $2)
                    ELSE now() END AS accepts,
               (SELECT max(last_seen_at) FROM linkedin_inbox_conversations
                WHERE project_id = $1 AND member = $2) AS inbox""",
        project_id,
        sender,
        CHECK_DAYS,
    )
    return {"accepts": row["accepts"], "inbox": row["inbox"]}


async def disagreements(conn, project_id: UUID, now: datetime) -> list[str]:
    """What doesn't add up on a project, in sentences; empty when it all does. Every request
    that went out is in exactly one campaign or outside them all, and each campaign's list holds
    as many people as its line says (ops_watch.py asks daily, for every project)."""

    found = []
    reached = await contacts(conn, project_id)
    asked = sum(1 for c in reached if c["how"] == "request")
    went = await conn.fetchval(
        "SELECT count(*) FROM linkedin_requests WHERE project_id = $1 "
        "AND status = ANY($2::text[]) AND sent_at IS NOT NULL",
        project_id,
        list(campaigns.SENT),
    )
    if asked != went:
        found.append(f"{went} requests went out and {asked} are counted")
    named = {c["id"]: c["name"] for c in await campaigns.listed(conn, project_id)}
    lines = await of_campaigns(conn, project_id, list(named), now)
    lists: dict[UUID, set[UUID]] = {}
    for row in await campaigns.people_of(conn, project_id, list(named)):
        lists.setdefault(row["campaign_id"], set()).add(row["record_id"])
    for campaign_id, line in lines.items():
        listed = len(lists.get(campaign_id, ()))
        if listed != line["people"]:
            found.append(
                f"{named[campaign_id]} lists {listed} people and its line says {line['people']}"
            )
    return found


def measured(count: int, read: datetime | None, until: datetime) -> int | None:
    """The count, or None when nothing was found and Tin hasn't read past the period's end:
    a 0 has to be read, not assumed."""

    return count if count or (read is not None and read >= until) else None


# The words, the same on every surface.


def rate_words(rate: dict[str, Any] | None, *, none: str = TOO_EARLY) -> str:
    """ "17% (3 of 18)": the percentage and the counts it was worked out from."""

    if rate is None:
        return none
    return f"{round(100 * rate['rate'])}% ({rate['count']:,} of {rate['of']:,})"


def acceptance_words(found: dict[str, Any]) -> str:
    """The acceptance rate of `standing`, "too early", or a dash when nobody was asked."""

    return rate_words(found["acceptance"]) if found["accepted"] is not None else "–"
