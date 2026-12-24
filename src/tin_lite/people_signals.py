"""Everything Tin knows about one person, gathered for the model that rates them.

`everything` is what people_icp.person_input sends: who they are (every People field with where
it came from, their email's domain, how close the team is to them), what they did, what the
team sent and what they answered, others at their company with what those did, visits that
named only the company and what Tin found out about it, and the team's notes. A new source of
facts about people belongs here, so no rater misses it.

Three things stay out. An email address is given as its domain alone and a phone number not at
all: the model searches the web (people_icp.model_text cuts both from notes and messages). And a
member's LinkedIn messages with the person are read only in threads of members who
reached out to them for this project; any other thread is a private conversation and only its
date is told.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from tin_lite import people_intent, record_degrees
from tin_lite import people_records as records
from tin_lite.people_icp import FIT, OLD_FIT, TRIGGER

# Runaway guards, far above what a person usually has.
EVENTS = 40
PAGES = 12
NOTES = 12
NOTE_CHARS = 1500
MESSAGES = 20
MESSAGE_CHARS = 700
COLLEAGUES = 15
COMPANY_VISITS = 10
MUTUALS = 5
TEXT_CHARS = 400
# Fields that are what Tin made of the person before, not facts about them: a rating never
# reads an earlier one.
_OWN_WORK = {FIT, OLD_FIT, "icp", "intent", people_intent.FIELD, "engagement"}
# How to reach them says nothing about their fit.
_PRIVATE = {"phone"}
_NAMES = {
    "web_tier": "on_the_site",
    "web_summary": "last_visit",
    "web_source": "came_from",
    "linkedin_relationship": "on_linkedin",
    TRIGGER: "company_news_found_before",
}
_DID = {
    "reacted": "reacted to a team member's LinkedIn post",
    "commented": "commented on a team member's LinkedIn post",
    "viewed": "viewed a team member's LinkedIn profile",
    "invited": "a team member asked to connect",
    "accepted": "accepted a team member's connection request",
    "withdrawn": "a team member withdrew their connection request",
    "visited": "visited the client's website",
    "connected": "is a connection of a team member",
    "new_connection": "connected with a team member",
    "starred": "starred the client's GitHub repository",
    "status_changed": "the team changed their status",
    "messaged": "the team sent them a campaign message",
    "replied": "wrote back to the team",
}


def _cut(value: Any, limit: int = TEXT_CHARS) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _day(at: datetime | None) -> str | None:
    return at.date().isoformat() if at else None


def _filled(found: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in found.items() if value not in (None, "", [], {})}


def _visit(detail: dict[str, Any]) -> dict[str, Any]:
    """A visit as the model reads it: whose it was, where it came from, its pages with the
    seconds on each, and where the visitor was."""

    numbers = records.visit_numbers(detail)
    channel = detail.get("channel") if isinstance(detail.get("channel"), dict) else {}
    pages = [
        page["path"] + (f" ({page['seconds']} s)" if page["seconds"] is not None else "")
        for page in records.visit_pages(detail)[:PAGES]
    ]
    return _filled(
        {
            "matched_to": (
                "their company only, not to them"
                if detail.get("source") == records.COMPANY_VISIT
                else None
            ),
            "came_from": _cut(
                detail.get("came_from")
                or " ".join(str(channel.get(k) or "") for k in ("label", "detail"))
            ),
            "pages": pages,
            "active_seconds": numbers["active_seconds"],
            "open_seconds": numbers["open_seconds"],
            "visitor_location": numbers["location"],
            "summary": _cut(detail.get("summary")),
            "action": _cut(detail.get("action")),
            "on_the_site_as": _cut(detail.get("tier")),
        }
    )


def _event(row) -> dict[str, Any]:
    detail = people_intent._document(row["detail"])
    shown = {"what": _DID.get(row["kind"], row["kind"]), "on": _day(row["at"])}
    if row["kind"] == "visited":
        return {**shown, **_visit(detail)}
    known = ("reaction", "comment", "text", "repository", "campaign", "status", "close_reason",
             "note", "reply")  # fmt: skip
    return {**shown, **_filled({key: _cut(detail.get(key)) for key in known})}


async def _did(conn, project_id: UUID, record_id: UUID) -> dict[str, Any]:
    rows = await conn.fetch(
        """SELECT e.kind, COALESCE(e.occurred_at, e.recorded_at) AS at, e.detail
           FROM record_events e JOIN records r ON r.id = e.record_id
           WHERE e.project_id = $1 AND (r.id = $2 OR r.merged_into = $2)
           ORDER BY 2 DESC""",
        project_id,
        record_id,
    )
    counts: dict[str, int] = {}
    for row in rows:
        words = _DID.get(row["kind"], row["kind"])
        counts[words] = counts.get(words, 0) + 1
    return _filled(
        {
            "newest_first": [_event(row) for row in rows[:EVENTS]],
            # A long timeline is told in numbers past the newest ones.
            "all_time": counts if len(rows) > EVENTS else None,
        }
    )


async def _outreach(conn, project_id: UUID, record_id: UUID) -> dict[str, Any]:
    """The campaigns they were in, the requests to them and their messages with the members
    who reached out for the project; other members' threads with them as a count and a date."""

    campaigns = await conn.fetch(
        """SELECT k.name, k.sender, e.enrolled_at, e.ended_at, e.end_reason, e.reason
           FROM campaign_enrollments e JOIN campaigns k ON k.id = e.campaign_id
           WHERE e.project_id = $1 AND e.record_id = $2 ORDER BY e.enrolled_at DESC LIMIT 10""",
        project_id,
        record_id,
    )
    requests = await conn.fetch(
        """SELECT q.member, q.status, q.sent_at, q.settled_at FROM linkedin_requests q
           JOIN records w ON w.id = q.record_id
           WHERE q.project_id = $1 AND (w.id = $2 OR w.merged_into = $2)
             AND q.sent_at IS NOT NULL
           ORDER BY q.sent_at DESC LIMIT 10""",
        project_id,
        record_id,
    )
    emails = await conn.fetch(
        """SELECT o.initial_sent_at, o.follow_up_sent_at, o.replied_at
           FROM outreach_recipients o
           JOIN record_identifiers i ON i.project_id = o.project_id AND i.kind = 'email'
            AND i.value = lower(o.address)
           WHERE o.project_id = $1 AND i.record_id = $2 AND o.initial_sent_at IS NOT NULL
           ORDER BY o.initial_sent_at DESC LIMIT 10""",
        project_id,
        record_id,
    )
    asked = {row["sender"] for row in campaigns} | {row["member"] for row in requests}
    messages = (await people_intent.inbox(conn, project_id, [record_id])).get(record_id, [])
    ours = [message for message in messages if message["member"] in asked]
    private = [message for message in messages if message["member"] not in asked]
    return _filled(
        {
            "campaigns": [
                _filled(
                    {
                        "campaign": row["name"],
                        "joined": _day(row["enrolled_at"]),
                        "why": _cut(row["reason"]),
                        "ended": _day(row["ended_at"]),
                        "ended_because": row["end_reason"],
                    }
                )
                for row in campaigns
            ],
            "connection_requests": [
                _filled(
                    {
                        "sent": _day(row["sent_at"]),
                        "status": row["status"],
                        "settled": _day(row["settled_at"]),
                    }
                )
                for row in requests
            ],
            "email_campaigns": [
                _filled(
                    {
                        "sent": _day(row["initial_sent_at"]),
                        "followed_up": _day(row["follow_up_sent_at"]),
                        "wrote_back": _day(row["replied_at"]),
                    }
                )
                for row in emails
            ],
            "messages": [
                {
                    "from": "the team" if message["direction"] == "outbound" else "them",
                    "on": _day(message["at"]),
                    "text": _cut(message["body"], MESSAGE_CHARS),
                }
                for message in ours[-MESSAGES:]
            ],
            "other_conversations_with_the_team": (
                {"messages": len(private), "last": _day(private[-1]["at"])} if private else None
            ),
        }
    )


async def colleagues(
    conn, project_id: UUID, key: str, keys: dict[UUID, str], *, without: UUID | None = None
) -> list[dict[str, Any]]:
    """Others the team knows at the company (`people_intent.company_key`), those who did
    something first: who they are, whether they are a customer or a lead, and what they did."""

    ids = [record_id for record_id, found in keys.items() if found == key and record_id != without]
    if not key or not ids:
        return []
    rows = await conn.fetch(
        """SELECT r.id, r.lead_status, r.close_reason, r.last_engaged_at,
               (SELECT jsonb_object_agg(v.field, COALESCE(to_jsonb(v.value_text),
                                                          to_jsonb(v.value_number)))
                FROM record_values v WHERE v.record_id = r.id AND v.field = ANY($2::text[]))
                   AS fields,
               (SELECT jsonb_object_agg(kind, n) FROM (
                    SELECT e.kind, count(*) AS n FROM record_events e
                    JOIN records w ON w.id = e.record_id
                    WHERE (w.id = r.id OR w.merged_into = r.id) AND e.kind = ANY($3::text[])
                    GROUP BY e.kind) counted) AS did
           FROM records r WHERE r.id = ANY($1::uuid[]) AND r.merged_into IS NULL
           ORDER BY r.last_engaged_at DESC NULLS LAST, r.created_at LIMIT $4""",
        ids,
        ["name", "headline", "position", FIT, "customer"],
        list(records.ENGAGED),
        COLLEAGUES,
    )
    found = []
    for row in rows:
        fields = people_intent._document(row["fields"])
        fit = fields.get(FIT)
        found.append(
            _filled(
                {
                    "name": _cut(fields.get("name"), 120),
                    "job": _cut(fields.get("position") or fields.get("headline"), 200),
                    "fit": int(fit) if fit is not None else None,
                    "customer": fields.get("customer") == "yes" or None,
                    "status": row["close_reason"]
                    or (row["lead_status"] if row["lead_status"] != "open" else None),
                    "did": {
                        _DID[kind]: count
                        for kind, count in people_intent._document(row["did"]).items()
                    },
                    "last_active": _day(row["last_engaged_at"]),
                }
            )
        )
    return found


async def at_company(
    conn, project_id: UUID, name: str | None, *, without: UUID | None = None
) -> dict[str, Any]:
    """What Tin knows about a company beyond one person: others there, and visits that named
    only the company with what Tin found out about it then."""

    key = people_intent.company_key(name)
    if not key:
        return {}
    keys = await people_intent.companies(conn, project_id)
    known = await colleagues(conn, project_id, key, keys, without=without)
    visits = (await people_intent.company_visits(conn, project_id)).get(key, [])
    judged = next((visit for visit in reversed(visits) if visit["reason"]), None)
    return _filled(
        {
            "others_there": known,
            "others_there_in_all": (
                count
                if (count := sum(1 for k in keys.values() if k == key) - bool(without)) > len(known)
                else None
            ),
            "visits_nobody_is_named_for": [
                _filled({"on": _day(visit["at"]), "page": visit["page"]})
                for visit in visits[-COMPANY_VISITS:]
            ],
            "what_tin_found_about_it": _cut(judged["reason"], 600) if judged else None,
        }
    )


async def _payload(conn, project_id: UUID, record_id: UUID) -> dict[str, Any]:
    """The company's website and where the visitor was, from the visit that named them."""

    from tin_lite import rb2b, rb2b_company

    row = await conn.fetchval(
        """SELECT v.payload FROM record_events e JOIN records r ON r.id = e.record_id
           JOIN rb2b_visits v ON v.run_id = e.run_id AND v.project_id = e.project_id
           WHERE e.project_id = $1 AND (r.id = $2 OR r.merged_into = $2) AND e.kind = 'visited'
           ORDER BY v.received_at DESC LIMIT 1""",
        project_id,
        record_id,
    )
    if row is None:
        return {}
    found = rb2b.lead(people_intent._document(row))
    return _filled(
        {
            "company": found["company"],
            "website": rb2b_company.domain(found["website"]),
            "industry": found["industry"],
            "people": found["employees"],
            "revenue": found["revenue"],
            "visitor_location": found["location"],
        }
    )


def _mutuals(degrees: list) -> list[str]:
    names = []
    for row in degrees:
        listed = row["mutuals"]
        listed = json.loads(listed) if isinstance(listed, str) else listed or []
        names += [_cut(item.get("name"), 120) for item in listed if isinstance(item, dict)]
    return list(dict.fromkeys(name for name in names if name))[:MUTUALS]


async def everything(conn, project_id: UUID, record_id: UUID) -> dict[str, Any] | None:
    """What a rating reads about one person; None once they're gone."""

    target = await records.current(conn, project_id, record_id)
    listed = target and await records.people(conn, project_id, only=target)
    if not listed:
        return None
    person = listed[0]
    about: dict[str, Any] = {}
    for key, value in person["fields"].items():
        if key in _OWN_WORK or key in _PRIVATE:
            continue
        shown = value["text"] if value["text"] is not None else records._whole(value["number"])
        if shown is None:
            continue
        by = "the team" if value["set_by_kind"] == "member" else None
        said = _filled({"set_by": by, "note": _cut(value["reason"])})
        # A plain value reads plainly; one the team set, or that says where it's from, says so.
        about[_NAMES.get(key, key)] = {"value": shown, **said} if said else shown
    # A member who rated them by hand before the 0 to 100 scale and said why knows something.
    before = person["fields"].get(OLD_FIT) or {}
    if before.get("set_by_kind") == "member" and before.get("reason"):
        about["what_the_team_said_of_their_fit"] = _cut(before["reason"], 500)
    # The parts of the last news, with the pages, so a rating checks it is still so.
    news = (person["fields"].get(TRIGGER) or {}).get("detail")
    if news:
        about[_NAMES[TRIGGER]] = people_intent._document(news).get("triggers")
    degrees = await conn.fetch(
        "SELECT degree, mutual_count, mutuals FROM record_degrees WHERE record_id = $1", target
    )
    notes = await conn.fetch(
        """SELECT n.body, n.updated_at FROM record_notes n JOIN records r ON r.id = n.record_id
           WHERE n.project_id = $1 AND (r.id = $2 OR r.merged_into = $2)
           ORDER BY n.updated_at DESC LIMIT $3""",
        project_id,
        target,
        NOTES,
    )
    lead = person["lead"]
    closest = min((row["degree"] for row in degrees), default=None)
    company = (person["fields"].get("company") or {}).get("text")
    return _filled(
        {
            "fields": about,
            "linkedin_profile": person["profile_url"],
            "email_domain": person["identifiers"].get("email", "").rsplit("@", 1)[-1],
            "added": {
                "on": _day(person["created_at"]),
                "from": records.writer(person["source"]),
            },
            "tags_the_team_gave": person["tags"],
            "how_close_the_team_is": _filled(
                {
                    "degree": record_degrees.LABELS.get(closest),
                    "people_in_common": max(
                        (row["mutual_count"] or 0 for row in degrees), default=0
                    )
                    or None,
                    "some_of_them": _mutuals(degrees),
                }
            ),
            "status": _filled(
                {
                    "is": lead["status"] if lead["status"] != "open" else None,
                    "why": lead["close_reason"],
                    "note": _cut(lead["note"]),
                    "set_by": ("the team" if lead["set_by_kind"] == "member" else "Tin")
                    if lead["set_by_kind"]
                    else None,
                }
            ),
            "named_by_a_website_visit_as": await _payload(conn, project_id, target),
            "did": await _did(conn, project_id, target),
            "outreach": await _outreach(conn, project_id, target),
            "their_company": await at_company(conn, project_id, company, without=target),
            "team_notes": [
                {"on": _day(row["updated_at"]), "note": row["body"][:NOTE_CHARS]} for row in notes
            ],
        }
    )
