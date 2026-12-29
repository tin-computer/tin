"""Intent: how much interest a person and their company show now, from 0 to 99.

Code only, from what Tin already saw; no model picks a level. The same facts always give the
same number, and each part says what it counted:

    intent = 10 x (response 0-3 + website 0-3 + LinkedIn 0-1 + company and news 0-2) + recency 0-9

- response: 1 accepted a request or connected with a member, 2 wrote back, 3 a positive reply
  (the campaign's reply step says which are). A reply answers something a member wrote
  (`replies_in`), and one that ended the lead counts for nothing;
- website: 1 a real visit (REAL_SECONDS or more; one nothing measured counts), 2 came back or
  read a buying page, or signed up, 3 both. A visitor whose recordings show no mouse or key
  activity counts for nothing;
- LinkedIn: 1 viewed a member's profile, reacted to or commented on a post, or starred one of
  the project's repositories;
- company, from others there: 1 a colleague visited or wrote back, or someone at the company did
  whom nothing named; 2 when those visits came back or read a buying page, or there is both a
  visit and a reply;
- news: 1 when something happened at the company that could start a purchase
  (`company_trigger`, found by the rater), however much of it there is. Company and news give 2
  together at most. News about another company the person runs or works for is theirs alone;
- recency: 9 when the newest of these is today, down to 0 at RECENT_DAYS.

Everything counts for WINDOW_DAYS. Engagement with a competitor isn't here: it says nothing
about interest in this client. A fit of people_icp.GOOD with an intent of LEAD makes a lead; the
two are never averaged. Every place that says "lead" means that one (`is_lead`); `became` says
since when, which is what the weekly update counts.

`records.intent_at` says when a person's intent was last worked out and is NULL when something
moved it since (people_records.intent_due). `refresh_loop` works out whoever is due, with the
colleagues it counts for, and once a day whoever has any, so the number falls as time passes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from typing import Any
from uuid import UUID

from tin_lite import campaigns, visit_engagement, warm_paths
from tin_lite import people_records as records
from tin_lite.people_icp import TRIGGER

logger = logging.getLogger(__name__)

FIELD = "intent_score"
WRITER = "people.intent"
# Part of every value's definition, so a change to the rules can be told apart.
DEFINITION = "intent:v2"
INTENT_MOST = 99
# An open lead with a good fit and at least this much intent is a lead; anyone else is a
# prospect. It takes two levels in all: a reply, a return to the site, a buying page, or two
# different signs. One first step never makes a lead, however recent: it gives 19 at most.
LEAD = 20
WINDOW_DAYS = 90
RECENT_DAYS = 30
RECENCY = 9
REAL_SECONDS = 15
PART_LABELS = {
    "response": "Response",
    "website": "Website",
    "linkedin": "LinkedIn",
    "company": "Company",
    "news": "Company news",
    "recency": "Recency",
}
PART_MOST = {
    "response": 3,
    "website": 3,
    "linkedin": 1,
    "company": 2,
    "news": 1,
    "recency": RECENCY,
}
# How a campaign's reply step read a reply (campaign_run), kept on the `replied` event.
POSITIVE, NEGATIVE, OTHER = "positive", "negative", "other"
# Why a lead was closed that says their answer was no: what they wrote isn't interest.
ENDED = ("dont_contact", "lost", "not_a_fit")
_SOCIAL = {
    "commented": "commented on a post",
    "reacted": "reacted to a post",
    "viewed": "viewed a profile",
    "starred": "starred a repository",
}


def is_lead(fit: float | None, intent: float | None) -> bool:
    from tin_lite.people_icp import GOOD

    return (fit or 0) >= GOOD and (intent or 0) >= LEAD


# Companies, matched by name.

_DOMAIN = re.compile(r"(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}")
_SECOND_LEVEL = frozenset(("co", "com", "org", "net", "ac", "gov"))
_PLACEHOLDERS = frozenset(
    """selfemployed freelance freelancer freelancing independent independentconsultant consultant
    consulting retired unemployed student stealth stealthstartup stealthmode stealthmodestartup
    startup confidential none na various personal private privatepractice sabbatical
    careerbreak""".split()
)
_NOT_ONE = ("seeking", "looking for", "open to", "between ", "actively ")


@lru_cache(maxsize=200_000)
def company_key(name: str | None) -> str:
    """A company as people at it are matched: its name without case, spaces, punctuation and
    legal suffixes, or a domain's own label ("acme.com" is "Acme, Inc."). "" for no company
    ("Self-employed", "Stealth startup")."""

    text = " ".join((name or "").split()).casefold()
    if not text or text.startswith(_NOT_ONE):
        return ""
    if _DOMAIN.fullmatch(text):
        labels = text.removeprefix("www.").split(".")
        second = len(labels) > 2 and labels[-2] in _SECOND_LEVEL and len(labels[-1]) == 2
        text = labels[-3] if second else labels[-2]
    key = warm_paths.company_key(text).replace(" ", "")
    return "" if len(key) < 2 or key in _PLACEHOLDERS else key


# The score.


def _day(at: datetime) -> str:
    return f"{at:%b} {at.day}"


def _names(signals: list[dict], limit: int = 2) -> str:
    names = list(dict.fromkeys(signal["name"] for signal in signals if signal["name"]))
    if not names:
        return "a colleague"
    more = len(names) - limit
    return ", ".join(names[:limit]) + (f" and {more} more" if more > 0 else "")


def real_visits(
    events: list[dict], *, now: datetime, buying: tuple[str, ...] | list[str]
) -> list[dict[str, Any]]:
    """The person's own real visits in the window, oldest first, each {at, page: the buying
    page it read, or None}. None at all for a visitor whose recordings show no one there."""

    if visit_engagement.measures(events, now=now, buying=buying)["bot"]:
        return []
    visits = visit_engagement.visits(events, now=now)
    # A daily report of a visitor and the session PostHog timed are the same visit.
    timed = {visit["at"].date() for visit in visits if visit["measured"]}
    joined = {visit["at"].date() for visit in visits if visit["new_user"]}
    found, days = [], set()
    for visit in visits:
        day = visit["at"].date()
        if visit["measured"]:
            if max(visit["active_seconds"] or 0, visit["open_seconds"]) < REAL_SECONDS:
                continue
        elif day in timed or day in days:
            continue
        page = next(
            (
                page["path"]
                for page in visit["pages"]
                if visit_engagement.buying_page(page["path"], buying)
            ),
            None,
        )
        days.add(day)
        found.append({"at": visit["at"], "page": page or ("sign-up" if day in joined else None)})
    return found


def own_parts(
    person: dict[str, Any], *, now: datetime, buying: tuple[str, ...] | list[str]
) -> dict[str, Any]:
    """What one person did themselves: response, website and LinkedIn, each {points, why, at}.

    `person` is {events: [{kind, at, detail}], replies: [when they wrote back in a thread a
    member started, or to an email], ended: whether their answer was no}."""

    since = now - timedelta(days=WINDOW_DAYS)
    events = [e for e in person["events"] if since <= e["at"] <= now + timedelta(days=1)]
    ended = person.get("ended")
    answers: list[tuple[int, datetime, str]] = []
    for event in events:
        if event["kind"] == "accepted":
            answers.append((1, event["at"], "accepted your request"))
        elif event["kind"] == "new_connection":
            answers.append((1, event["at"], "connected with you"))
        elif event["kind"] == "replied" and not ended:
            said = (event.get("detail") or {}).get("reply")
            if said == POSITIVE:
                answers.append((3, event["at"], "replied with interest"))
            elif said != NEGATIVE:
                answers.append((2, event["at"], "replied"))
    if not ended:
        answers += [(2, at, "replied") for at in person.get("replies") or () if at >= since]
    parts: dict[str, Any] = {
        key: {"points": 0, "why": "", "at": None} for key in ("response", "website", "linkedin")
    }
    if answers:
        points, _, why = max(answers)
        # The last thing they answered dates the part, whatever it was.
        at = max(answer[1] for answer in answers)
        said = max(answer[1] for answer in answers if answer[0] == points)
        parts["response"] = {"points": points, "why": f"{why} on {_day(said)}", "at": at}
    visits = real_visits(events, now=now, buying=buying)
    if visits:
        read = list(dict.fromkeys(visit["page"] for visit in visits if visit["page"]))
        back = len(visits) > 1
        times = f"visited {len(visits)} times, last on" if back else "visited on"
        parts["website"] = {
            "points": 1 + back + bool(read),
            "why": f"{times} {_day(visits[-1]['at'])}"
            + (f", read {', '.join(read[:2])}" if read else ""),
            "at": visits[-1]["at"],
        }
    social = [event for event in events if event["kind"] in _SOCIAL]
    if social:
        last = max(social, key=lambda event: event["at"])
        parts["linkedin"] = {
            "points": 1,
            "why": f"{_SOCIAL[last['kind']]} on {_day(last['at'])}",
            "at": last["at"],
        }
    parts["visits"] = visits
    return parts


def signals_of(name: str, parts: dict[str, Any]) -> list[dict[str, Any]]:
    """What one person's own activity says to their colleagues' intent."""

    found = [
        {"kind": "visit", "name": name, "at": visit["at"], "page": visit["page"]}
        for visit in parts["visits"]
    ]
    if parts["response"]["points"] >= 2:
        found.append({"kind": "reply", "name": name, "at": parts["response"]["at"], "page": None})
    return found


def company_part(signals: list[dict[str, Any]], *, now: datetime) -> dict[str, Any]:
    """What others at the person's company did: {points, why, at}. `signals` are {kind: visit or
    reply, name ("" for a visit nobody is named for), at, page}."""

    since = now - timedelta(days=WINDOW_DAYS)
    visits = [s for s in signals if s["kind"] == "visit" and s["at"] >= since]
    replies = [s for s in signals if s["kind"] == "reply" and s["at"] >= since]
    if not visits and not replies:
        return {"points": 0, "why": "", "at": None}
    read = next((visit["page"] for visit in visits if visit["page"]), None)
    said = []
    if visits:
        last = max(visit["at"] for visit in visits)
        who = _names(visits) if any(visit["name"] for visit in visits) else "someone there"
        times = f"visited {len(visits)} times, last on" if len(visits) > 1 else "visited on"
        said.append(f"{who} {times} {_day(last)}" + (f", read {read}" if read else ""))
    if replies:
        last = max(reply["at"] for reply in replies)
        said.append(f"{_names(replies)} replied on {_day(last)}")
    return {
        "points": 2 if (visits and replies) or len(visits) > 1 or read else 1,
        "why": "; ".join(said),
        "at": max(item["at"] for item in [*visits, *replies]),
    }


def news_part(
    triggers: list[dict[str, Any]], company: dict[str, Any], *, now: datetime
) -> dict[str, Any]:
    """What happened at the person's company: {points, why, at, items}, beside what others there
    did (`company`, its part). `triggers` are {what, at, dated, elsewhere}. News is one signal
    however much there is: a company that is simply hiring would otherwise count as much as
    colleagues who keep coming back. News with no day of its own counts, but never as recent.
    `items` says each apart, {said, elsewhere}, for whoever names the company themselves."""

    since = now - timedelta(days=WINDOW_DAYS)
    news = [item for item in triggers if item["at"] >= since]
    if not news:
        return {"points": 0, "why": "", "at": None, "items": []}
    dated = [item for item in news if item.get("dated", True)]
    items, said = [], []
    for item in news:
        where, day = item.get("elsewhere") or "", f" ({_day(item['at'])})" if item in dated else ""
        items.append({"said": f"{item['what']}{day}", "elsewhere": where})
        named = not where or where.casefold() in item["what"].casefold()
        said.append(f"{item['what']}{'' if named else f' at {where}'}{day}")
    return {
        "points": min(1, PART_MOST["company"] - company["points"]),
        "why": "; ".join(said),
        "at": max((item["at"] for item in dated), default=None),
        "items": items,
    }


def total(parts: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    """The score of the parts, as People keeps it: {score, reason, detail}."""

    kept = {key: parts[key] for key in ("response", "website", "linkedin", "company", "news")}
    last = max((part["at"] for part in kept.values() if part["at"]), default=None)
    recency = 0
    if last is not None:
        days = max((now - last).total_seconds() / 86400, 0)
        recency = round(RECENCY * max(RECENT_DAYS - int(days), 0) / RECENT_DAYS)
    points = sum(part["points"] for part in kept.values())
    said = "; ".join(part["why"] for part in kept.values() if part["why"])
    return {
        "score": 10 * points + recency if points else 0,
        "reason": (said[:1].upper() + said[1:])[: records.REASON_LIMIT],
        "detail": {
            "parts": {**{key: part["points"] for key, part in kept.items()}, "recency": recency},
            "why": {key: part["why"][:300] for key, part in kept.items()},
            "news": kept["news"].get("items") or [],
            "last_at": last.isoformat() if last else None,
        },
    }


# What Tin knows, read for many people at once.


def _document(value: Any) -> dict:
    found = json.loads(value) if isinstance(value, str) else value
    return found if isinstance(found, dict) else {}


async def companies(conn, project_id: UUID) -> dict[UUID, str]:
    """Everyone's company in the project as company_key reads it, for those with one."""

    rows = await conn.fetch(
        """SELECT v.record_id, v.value_text FROM record_values v
           JOIN records r ON r.id = v.record_id
           WHERE v.project_id = $1 AND v.field = 'company' AND v.value_text IS NOT NULL
             AND r.merged_into IS NULL""",
        project_id,
    )
    # In a thread: a project can hold tens of thousands, and the web server shares this loop.
    return await asyncio.to_thread(
        lambda: {row["record_id"]: key for row in rows if (key := company_key(row["value_text"]))}
    )


def triggers_of(detail: Any, set_at: datetime) -> list[dict[str, Any]]:
    """A `company_trigger` value's (or a company verdict's) triggers as {what, at, dated,
    url, elsewhere}: each on its own day, else (`dated` False) the day Tin read it."""

    kept = []
    listed = _document(detail).get("triggers")
    for item in listed if isinstance(listed, list) else []:
        if not isinstance(item, dict) or not item.get("what"):
            continue
        at, dated = set_at, False
        try:
            at = datetime.combine(date.fromisoformat(str(item.get("on"))), datetime.min.time(), UTC)
            dated = True
        except ValueError:
            pass
        kept.append(
            {
                "what": str(item["what"]),
                "at": at,
                "dated": dated,
                "url": str(item.get("url") or ""),
                # The company it happened at, when that isn't the one the person is filed under.
                "elsewhere": str(item.get("elsewhere") or ""),
            }
        )
    return kept


async def company_visits(
    conn,
    project_id: UUID,
    *,
    buying: tuple[str, ...] | list[str] = (),
    days: int = WINDOW_DAYS,
) -> dict[str, list[dict[str, Any]]]:
    """Visits in the window that named only a company, by company_key of its name and of the
    company it is now part of: {id, at, page, buying, level, reason, triggers}. One whose
    company was ruled out (an internet provider's network, a competitor) is left out."""

    rows = await conn.fetch(
        """SELECT id, payload, company, received_at FROM rb2b_visits
           WHERE project_id = $1 AND kind = 'company'
             AND received_at > now() - make_interval(days => $2)
           ORDER BY received_at""",
        project_id,
        days,
    )
    return await asyncio.to_thread(_company_visits, rows, buying)


def _company_visits(rows: list, buying: tuple[str, ...] | list[str]) -> dict[str, list[dict]]:
    from tin_lite import rb2b

    found: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        seen, verdict = rb2b.lead(_document(row["payload"])), _document(row["company"])
        if verdict.get("judged") and verdict.get("level") == 0:
            continue
        at = seen["at"] or row["received_at"]
        path = verdict.get("page") or ""
        visit = {
            "id": str(row["id"]),
            "at": min(at, row["received_at"]),
            "page": path,
            "buying": visit_engagement.buying_page(path, buying) and path if buying else None,
            "level": verdict.get("level"),
            "reason": verdict.get("reason") or "",
            "triggers": triggers_of(verdict, row["received_at"]),
        }
        for key in {company_key(seen["company"]), company_key(verdict.get("now_part_of"))} - {""}:
            found.setdefault(key, []).append(visit)
    return found


async def inbox(conn, project_id: UUID, ids: list[UUID]) -> dict[UUID, list[dict[str, Any]]]:
    """Each person's one-to-one LinkedIn messages with members, oldest first: {thread, member,
    at, read_at, direction, body}, `read_at` being when Tin first read it. LinkedIn files the
    note on a member's request as the person's own message once they accept. The note of a
    request Tin sent is left out, and what follows it in the thread answers it (`answers`); one
    a member sent by hand is given back as theirs (`_by_hand`)."""

    rows = await conn.fetch(
        f"""{campaigns._THREADS}
            SELECT t.record_id, t.member, t.conversation_id, msg.created_at, msg.direction,
                msg.body, msg.first_seen_at
            FROM threads t
            JOIN linkedin_inbox_messages msg ON msg.project_id = $1 AND msg.member = t.member
             AND msg.conversation_id = t.conversation_id
            WHERE t.record_id = ANY($2::uuid[]) AND btrim(msg.body) <> ''
            ORDER BY msg.created_at""",  # noqa: S608 - constant SQL
        project_id,
        ids,
    )
    if not rows:
        return {}
    notes = {
        (row["record_id"], " ".join(row["note"].split()))
        for row in await conn.fetch(
            """SELECT COALESCE(w.merged_into, w.id) AS record_id, q.note
               FROM linkedin_requests q JOIN records w ON w.id = q.record_id
               WHERE q.project_id = $1 AND q.note IS NOT NULL
                 AND (w.id = ANY($2::uuid[]) OR w.merged_into = ANY($2::uuid[]))""",
            project_id,
            ids,
        )
    }
    names = {
        row["record_id"]: row["value_text"]
        for row in await conn.fetch(
            """SELECT record_id, value_text FROM record_values
               WHERE record_id = ANY($1::uuid[]) AND field = 'name'""",
            ids,
        )
    }
    found: dict[UUID, list[dict[str, Any]]] = {}
    opened: set[tuple] = set()
    noted: set[tuple] = set()
    for row in rows:
        thread = (row["record_id"], row["member"], row["conversation_id"])
        if (row["record_id"], " ".join(row["body"].split())) in notes:
            noted.add(thread)
            continue
        first = thread not in opened and thread not in noted
        opened.add(thread)
        by_hand = (
            first
            and row["direction"] == "inbound"
            and _by_hand(row["body"], names.get(row["record_id"]))
        )
        found.setdefault(row["record_id"], []).append(
            {
                "thread": (row["member"], row["conversation_id"]),
                "member": row["member"],
                "at": row["created_at"],
                "read_at": row["first_seen_at"],
                "direction": "outbound" if by_hand else row["direction"],
                "body": row["body"],
                "answers": thread in noted,
            }
        )
    return found


def _by_hand(body: str, name: str | None) -> bool:
    """Whether a thread's first message, filed as the person's, greets them by name: the note a
    member wrote on a request by hand ("Hi Ann, I run Acme")."""

    called = re.findall(r"\w+", (name or "").casefold())[:1]
    opening = re.findall(r"\w+", body[:80].casefold())[:3]
    return bool(called) and len(called[0]) > 1 and called[0] in opening[1:]


def answers_in(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The messages in which the person answered something a member wrote, whoever wrote first.
    What someone sends before anyone here wrote to them is often a pitch and says nothing about
    buying."""

    written: set[Any] = set()
    found = []
    for message in messages:
        if message["direction"] == "outbound":
            written.add(message["thread"])
        elif message["thread"] in written or message.get("answers"):
            found.append(message)
    return found


def replies_in(messages: list[dict[str, Any]]) -> list[datetime]:
    return [message["at"] for message in answers_in(messages)]


async def _evidence(
    conn, project_id: UUID, ids: list[UUID], *, days: int = WINDOW_DAYS
) -> dict[UUID, dict[str, Any]]:
    people = {
        row["id"]: {
            "name": row["name"] or "",
            "ended": row["lead_status"] == "closed" and row["close_reason"] in ENDED,
            "events": [],
            "replies": [],
            "triggers": [],
        }
        for row in await conn.fetch(
            """SELECT r.id, r.lead_status, r.close_reason,
                   (SELECT value_text FROM record_values v WHERE v.record_id = r.id
                    AND v.field = 'name') AS name
               FROM records r WHERE r.id = ANY($1::uuid[]) AND r.merged_into IS NULL""",
            ids,
        )
    }
    events = await conn.fetch(
        """WITH written AS (
               SELECT id, id AS person FROM records WHERE id = ANY($2::uuid[])
               UNION ALL
               SELECT id, merged_into FROM records
               WHERE project_id = $1 AND merged_into = ANY($2::uuid[]))
           SELECT w.person, e.kind, e.event_key,
               COALESCE(e.occurred_at, e.recorded_at) AS at, e.detail
           FROM record_events e JOIN written w ON w.id = e.record_id
           WHERE e.kind = ANY($3::text[])
             AND COALESCE(e.occurred_at, e.recorded_at) > now() - make_interval(days => $4)
           ORDER BY 4""",
        project_id,
        ids,
        list(records.ENGAGED),
        days + 1,
    )

    def read_events() -> None:
        for row in events:
            if row["person"] in people:
                people[row["person"]]["events"].append(
                    {
                        "kind": row["kind"],
                        "key": row["event_key"],
                        "at": row["at"],
                        "detail": _document(row["detail"]),
                    }
                )

    await asyncio.to_thread(read_events)
    for record_id, messages in (await inbox(conn, project_id, ids)).items():
        if record_id in people:
            people[record_id]["replies"] += replies_in(messages)
    for row in await conn.fetch(
        """SELECT DISTINCT i.record_id, o.replied_at FROM outreach_recipients o
           JOIN record_identifiers i ON i.project_id = o.project_id AND i.kind = 'email'
            AND i.value = lower(o.address)
           WHERE o.project_id = $1 AND o.replied_at IS NOT NULL
             AND i.record_id = ANY($2::uuid[])""",
        project_id,
        ids,
    ):
        if row["record_id"] in people:
            people[row["record_id"]]["replies"].append(row["replied_at"])
    for row in await conn.fetch(
        """SELECT record_id, detail, set_at FROM record_values
           WHERE record_id = ANY($1::uuid[]) AND field = $2 AND detail IS NOT NULL""",
        ids,
        TRIGGER,
    ):
        if row["record_id"] in people:
            people[row["record_id"]]["triggers"] = triggers_of(row["detail"], row["set_at"])
    return people


def _visit_ids(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The company visits a person was found for, by the visit's id (their event's key)."""

    return {
        event["key"].split(":")[1]: event
        for event in events
        if event["kind"] == "visited"
        and (event.get("detail") or {}).get("source") == records.COMPANY_VISIT
        and event["key"].count(":") >= 2
    }


async def compute(
    conn,
    project_id: UUID,
    ids: list[UUID],
    *,
    buying: tuple[str, ...] | list[str] = visit_engagement.BUYING_PAGES,
    now: datetime | None = None,
) -> dict[UUID, dict[str, Any]]:
    """The intent of these people and of everyone at their companies, whom what they did counts
    for too, as {score, reason, detail} by record."""

    now = now or datetime.now(UTC)
    keys = await companies(conn, project_id)
    touched = {keys[record_id] for record_id in ids if record_id in keys}
    everyone = list(dict.fromkeys([*ids, *(r for r, key in keys.items() if key in touched)]))
    people = await _evidence(conn, project_id, everyone)
    unnamed = await company_visits(conn, project_id, buying=buying) if people else {}
    return await asyncio.to_thread(_work_out, people, keys, unnamed, buying, now)


def _work_out(
    people: dict[UUID, dict[str, Any]],
    keys: dict[UUID, str],
    unnamed: dict[str, list[dict[str, Any]]],
    buying: tuple[str, ...] | list[str],
    now: datetime,
) -> dict[UUID, dict[str, Any]]:
    parts = {
        record_id: own_parts(person, now=now, buying=buying) for record_id, person in people.items()
    }
    theirs: dict[str, list[tuple[UUID, dict]]] = {}
    news: dict[str, list[list[dict]]] = {}
    for record_id, person in people.items():
        key = keys.get(record_id)
        if not key:
            continue
        theirs.setdefault(key, []).extend(
            (record_id, signal) for signal in signals_of(person["name"], parts[record_id])
        )
        if here := _here(key, person["triggers"]):
            news.setdefault(key, []).append(here)
    since = now - timedelta(days=WINDOW_DAYS)
    found = {}
    for record_id, person in people.items():
        key = keys.get(record_id, "")
        signals = [signal for other, signal in theirs.get(key, ()) if other != record_id]
        # Visits nobody is named for: the ones to their company, and the ones they were found
        # for, which can carry another name (a company it was part of).
        visits = {visit["id"]: visit for visit in unnamed.get(key, ())}
        signals += [
            {"kind": "visit", "name": "", "at": visit["at"], "page": visit["buying"]}
            for visit in visits.values()
        ]
        for visit_id, event in _visit_ids(person["events"]).items():
            if visit_id not in visits:
                paths = [page["path"] for page in records.visit_pages(event["detail"])] or [
                    event["detail"].get("page")
                ]
                read = next((p for p in paths if visit_engagement.buying_page(p, buying)), None)
                signals.append({"kind": "visit", "name": "", "at": event["at"], "page": read})
        # Two ratings at one company can find the same news in different words: the fullest
        # current list counts, not all of them together. What happened at another company the
        # person runs or works for counts for them, never for the colleagues they are filed with.
        own = [item for one in person["triggers"] for item in _here(key, [one]) or [one]]
        lists = [*news.get(key, ())]
        lists += [_here(key, visit["triggers"]) for visit in visits.values()]
        lists.append(own)
        current = [[item for item in listed if item["at"] >= since] for listed in lists]
        triggers = max(current, key=len, default=[])
        company = company_part(signals, now=now)
        about = {"company": company, "news": news_part(triggers, company, now=now)}
        found[record_id] = total({**parts[record_id], **about}, now=now)
    return found


def _here(key: str, triggers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The news about the company with this company_key, also when it was named."""

    return [
        {**item, "elsewhere": ""}
        for item in triggers
        if not item["elsewhere"] or company_key(item["elsewhere"]) == key
    ]


# Since when someone is a lead.

# How far back a lead's first day is looked for: Tin keeps nobody's activity from before.
EVER_DAYS = 3650


async def became(
    conn,
    project_id: UUID,
    *,
    buying: tuple[str, ...] | list[str] = visit_engagement.BUYING_PAGES,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Everyone who has ever been a lead, once, as {person, at, kind}: the first moment what
    they and their company had done gave a good fit an intent of LEAD, and the sign that did it.
    Read from the dated facts themselves, so it is the same whenever it is asked. A lead handed
    over, won or lost since was one; someone the team said isn't a fit or must not be contacted
    wasn't. A fit counts as known all along, and so does news with no day of its own."""

    from tin_lite.people_icp import FIT, GOOD

    now = now or datetime.now(UTC)
    fits = [
        row["id"]
        for row in await conn.fetch(
            """SELECT r.id FROM records r
               JOIN record_values v ON v.record_id = r.id AND v.field = $2
               WHERE r.project_id = $1 AND r.merged_into IS NULL AND v.value_number >= $3
                 AND NOT (r.lead_status = 'closed' AND COALESCE(r.close_reason, '') IN
                          ('not_a_fit', 'dont_contact', 'excluded_company'))""",
            project_id,
            FIT,
            GOOD,
        )
    ]
    if not fits:
        return []
    keys = await companies(conn, project_id)
    touched = {keys[record_id] for record_id in fits if record_id in keys}
    everyone = list(dict.fromkeys([*fits, *(r for r, key in keys.items() if key in touched)]))
    people = await _evidence(conn, project_id, everyone, days=EVER_DAYS)
    unnamed = await company_visits(conn, project_id, buying=buying, days=EVER_DAYS)
    return await asyncio.to_thread(_became, set(fits), people, keys, unnamed, buying, now)


def _became(
    fits: set[UUID],
    people: dict[UUID, dict[str, Any]],
    keys: dict[UUID, str],
    unnamed: dict[str, list[dict[str, Any]]],
    buying: tuple[str, ...] | list[str],
    now: datetime,
) -> list[dict[str, Any]]:
    groups: dict[Any, dict[UUID, dict[str, Any]]] = {}
    for record_id, person in people.items():
        # Someone with no company Tin can match is on their own.
        groups.setdefault(keys.get(record_id) or record_id, {})[record_id] = person
    found = []
    for key, group in groups.items():
        waiting = fits & group.keys()
        visits = unnamed.get(key, []) if isinstance(key, str) else []
        # The score only rises when something happens, so only those moments are looked at.
        moments = {event["at"] for person in group.values() for event in person["events"]}
        moments |= {at for person in group.values() for at in person["replies"]}
        moments |= {visit["at"] for visit in visits}
        for person in (*group.values(), *visits):
            moments |= {news["at"] for news in person["triggers"] if news["dated"]}
        for at in sorted(moment for moment in moments if moment <= now):
            if not waiting:
                break
            then = {
                record_id: {
                    **person,
                    "ended": False,
                    "events": [event for event in person["events"] if event["at"] <= at],
                    "replies": [reply for reply in person["replies"] if reply <= at],
                    "triggers": _news_at(person["triggers"], at),
                }
                for record_id, person in group.items()
            }
            seen = [
                {**visit, "triggers": _news_at(visit["triggers"], at)}
                for visit in visits
                if visit["at"] <= at
            ]
            unnamed_then = {key: seen} if isinstance(key, str) else {}
            scores = _work_out(then, keys, unnamed_then, buying, at)
            for record_id in [r for r in waiting if scores[r]["score"] >= LEAD]:
                waiting.discard(record_id)
                parts = own_parts(then[record_id], now=at, buying=buying)
                last = scores[record_id]["detail"]["last_at"]
                found.append({"person": record_id, "at": at, "kind": _made_by(parts, last)})
    return sorted(found, key=lambda row: (row["at"], str(row["person"])))


def _news_at(triggers: list[dict[str, Any]], at: datetime) -> list[dict[str, Any]]:
    return [
        news if news["dated"] else {**news, "at": at}
        for news in triggers
        if not news["dated"] or news["at"] <= at
    ]


def _made_by(parts: dict[str, Any], last: str | None) -> str:
    """The newest of someone's signs, or "company" when it was somebody else's there."""

    kinds = {
        "response": "replied" if parts["response"]["points"] > 1 else "accepted",
        "website": "visited",
        "linkedin": "viewed",
    }
    return next(
        (kind for key, kind in kinds.items() if parts[key]["at"] and _iso(parts[key]) == last),
        "company",
    )


def _iso(part: dict[str, Any]) -> str:
    return part["at"].isoformat()


async def _keep(conn, project_id: UUID, found: dict[UUID, dict[str, Any]]) -> int:
    """Write the scores that changed; someone with none and nothing kept before gets no row."""

    have = {
        row["record_id"]
        for row in await conn.fetch(
            "SELECT record_id FROM record_values WHERE record_id = ANY($1::uuid[]) AND field = $2",
            list(found),
            FIELD,
        )
    }
    rows = [
        (record_id, item) for record_id, item in found.items() if item["score"] or record_id in have
    ]
    if not rows:
        return 0
    status = await conn.execute(
        """INSERT INTO record_values (project_id, record_id, field, value_number, reason,
               set_by_kind, set_by, definition, detail)
           SELECT $1, r.id, $2, u.score, u.reason, 'run', $3, $4, u.detail::jsonb
           FROM unnest($5::uuid[], $6::float8[], $7::text[], $8::text[])
                AS u(record_id, score, reason, detail)
           JOIN records r ON r.id = u.record_id AND r.merged_into IS NULL
           ON CONFLICT (record_id, field) DO UPDATE SET
               value_number = EXCLUDED.value_number, reason = EXCLUDED.reason,
               definition = EXCLUDED.definition, detail = EXCLUDED.detail,
               set_by_kind = 'run', set_by = EXCLUDED.set_by, set_at = now(), previous = NULL
           WHERE (record_values.value_number, record_values.reason, record_values.detail)
               IS DISTINCT FROM (EXCLUDED.value_number, EXCLUDED.reason, EXCLUDED.detail)""",
        project_id,
        FIELD,
        WRITER,
        DEFINITION,
        [record_id for record_id, _ in rows],
        [float(item["score"]) for _, item in rows],
        [item["reason"] for _, item in rows],
        [json.dumps(item["detail"]) for _, item in rows],
    )
    return int(status.rsplit(" ", 1)[-1])


async def refresh(
    conn,
    project_id: UUID,
    ids: list[UUID],
    *,
    buying: tuple[str, ...] | list[str] = visit_engagement.BUYING_PAGES,
    now: datetime | None = None,
) -> dict[UUID, dict[str, Any]]:
    """Work out these people's intent, and their colleagues', and keep what changed."""

    ids = [
        row["id"]
        for row in await conn.fetch(
            """SELECT DISTINCT COALESCE(merged_into, id) AS id FROM records
               WHERE project_id = $1 AND id = ANY($2::uuid[])""",
            project_id,
            ids,
        )
    ]
    if not ids:
        return {}
    # Marked done before anything is read: what happens meanwhile makes them due again. Someone
    # another transaction is writing about stays due, for the sweep after it commits.
    await conn.execute(
        """UPDATE records SET intent_at = now() WHERE id IN (
               SELECT id FROM records WHERE id = ANY($1::uuid[])
               ORDER BY id FOR UPDATE SKIP LOCKED)""",
        ids,
    )
    try:
        found = await compute(conn, project_id, ids, buying=buying, now=now)
        await records.ensure_fields(conn, project_id)
        await _keep(conn, project_id, found)
    except BaseException:
        if not conn.is_closed() and not conn.is_in_transaction():
            await conn.execute(
                "UPDATE records SET intent_at = NULL WHERE id = ANY($1::uuid[])", ids
            )
        raise
    return found


async def company_due(conn, project_id: UUID, *names: str | None) -> int:
    """Something happened at a company (a visit that named only it): everyone there is due."""

    wanted = {company_key(name) for name in names} - {""}
    if not wanted:
        return 0
    ids = [r for r, key in (await companies(conn, project_id)).items() if key in wanted]
    await conn.execute("UPDATE records SET intent_at = NULL WHERE id = ANY($1::uuid[])", ids)
    return len(ids)


# Keeping it current.

SWEEP_SECONDS = 30
# How long since a score was worked out before time alone makes it due, and how often to look.
AGED = timedelta(hours=20)
AGED_EVERY = timedelta(minutes=30)
# People worked out at once, a project's buying pages kept for, and rounds of one sweep.
BATCH = 1000
PAGES_SECONDS = 600
ROUNDS = 40


async def age(db, now: datetime | None = None) -> None:
    """Make due whoever has any intent and wasn't worked out in AGED, since it falls with
    time, and whoever did something since without being marked (a reply to an email)."""

    # Rows another transaction holds are left for the next look.
    await db.pool.execute(
        """UPDATE records SET intent_at = NULL WHERE id IN (
               SELECT id FROM records
               WHERE merged_into IS NULL AND intent_at < last_engaged_at
               ORDER BY id FOR UPDATE SKIP LOCKED)"""
    )
    await db.pool.execute(
        """UPDATE records SET intent_at = NULL WHERE id IN (
               SELECT r.id FROM records r WHERE r.id IN (
                   SELECT i.record_id FROM outreach_recipients o
                   JOIN record_identifiers i ON i.project_id = o.project_id
                    AND i.kind = 'email' AND i.value = lower(o.address)
                   JOIN records w ON w.id = i.record_id
                   WHERE o.replied_at IS NOT NULL AND o.replied_at > w.intent_at)
               ORDER BY r.id FOR UPDATE SKIP LOCKED)"""
    )
    await db.pool.execute(
        """UPDATE records SET intent_at = NULL WHERE id IN (
               SELECT r.id FROM records r JOIN record_values v ON v.record_id = r.id
               WHERE v.field = $1 AND v.value_number > 0
                 AND r.merged_into IS NULL AND r.intent_at < $2
               ORDER BY r.id FOR UPDATE OF r SKIP LOCKED)""",
        FIELD,
        (now or datetime.now(UTC)) - AGED,
    )


async def due_projects(db) -> list[UUID]:
    rows = await db.pool.fetch(
        """SELECT DISTINCT r.project_id FROM records r JOIN projects p ON p.id = r.project_id
           WHERE r.merged_into IS NULL AND r.intent_at IS NULL AND p.deleted_at IS NULL"""
    )
    return [row["project_id"] for row in rows]


async def sweep(runtime, pages: dict[UUID, tuple[float, tuple[str, ...]]]) -> int:
    """Work out everyone who is due, project by project; returns how many. `pages` keeps each
    project's buying pages for PAGES_SECONDS. One project's failure doesn't hold up the rest."""

    done = 0
    for project_id in await due_projects(runtime.database):
        try:
            done += await _sweep_project(runtime, project_id, pages)
        except Exception:  # noqa: BLE001 - its people stay due for the next sweep
            logger.exception("Intent sweep failed for project %s", project_id)
    return done


async def _sweep_project(runtime, project_id: UUID, pages: dict) -> int:
    from tin_lite import posthog_visits

    db, done = runtime.database, 0
    read, buying = pages.get(project_id, (0.0, ()))
    if not buying or time.monotonic() - read > PAGES_SECONDS:
        project = await db.get_project(project_id)
        buying = await posthog_visits.buying_pages(runtime.storage, project)
        pages[project_id] = (time.monotonic(), buying)
    for _ in range(ROUNDS):
        async with db.pool.acquire() as conn:
            ids = [
                row["id"]
                for row in await conn.fetch(
                    """SELECT id FROM records WHERE project_id = $1 AND merged_into IS NULL
                       AND intent_at IS NULL ORDER BY last_engaged_at DESC NULLS LAST
                       LIMIT $2""",
                    project_id,
                    BATCH,
                )
            ]
            if ids:
                await refresh(conn, project_id, ids, buying=buying)
        done += len(ids)
        if len(ids) < BATCH:
            break
    return done


async def refresh_loop(runtime) -> None:
    """Keep every project's intent current, in one process (main.py)."""

    pages: dict[UUID, tuple[float, tuple[str, ...]]] = {}
    aged = datetime.min.replace(tzinfo=UTC)
    while True:
        await asyncio.sleep(SWEEP_SECONDS)
        try:
            now = datetime.now(UTC)
            if now - aged > AGED_EVERY:
                await age(runtime.database, now)
                aged = now
            await sweep(runtime, pages)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a sweep that fails runs again next time
            logger.exception("Intent sweep failed")
