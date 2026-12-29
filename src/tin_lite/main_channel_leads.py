"""New leads, their replies, booked calls and website questions in a client's main channel.

Two messages, each off until an operator turns it on (main_channel.py):

- `new_lead`: someone became a lead, as people_intent defines one everywhere in Tin: a fit of 70
  or more and an intent of 20 or more. One post per person, ever, and its first line says what
  they did. Someone who was a lead already and then writes back gets one more post, for that
  reply; a reply reads the same either way. A reply from someone who isn't a lead posts nothing
  here: the daily post lists it. People who are leads only for what others at their company did
  share one post, which names the company and whom to contact there.
- `asked`: someone booked a call or asked a question on the site (`asked_kind` says which
  PostHog events count), whatever their fit. One post per event. Tests and spam are dropped
  (`dropped`).

Both ride on the pass rb2b_slack.digest_loop makes every five minutes. Neither posts what
happened before the messages were last chosen, or longer than FRESH ago, so turning a message
on never posts a backlog.
"""

# HogQL is built from ids quoted by rb2b._q and Tin's own constants; PostHog runs it read-only.
# ruff: noqa: S608

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

from tin_lite import (
    linkedin_accepts,
    main_channel,
    people_icp,
    people_intent,
    posthog_visits,
    rb2b,
    rb2b_alerts,
    rb2b_slack,
)
from tin_lite import linkedin_requests as requests
from tin_lite import people_records as records
from tin_lite import weekly_update as wu

logger = logging.getLogger(__name__)

# What happened longer ago than this isn't news, however late Tin learned of it; and a booked
# call or question is posted only this soon after it.
FRESH = timedelta(days=7)
RECENT = timedelta(hours=48)
# A reply in a running campaign waits this long for the campaigns run to read what it says: one
# that turns Tin down closes the lead, and nobody is tagged for it.
VERDICT = timedelta(hours=1)
# Posts one pass may make for a project: a runaway guard well above a day of leads.
POSTS_PER_PASS = 20
QUOTE = 600
LINE = 240
# People a company's post names; the rest are counted.
NAMED = 10


# The words.


def _line(text: Any, limit: int = LINE) -> str:
    """One line of text, cut and escaped, with nothing in it that would end a bold run."""

    return rb2b_slack._escape(
        rb2b_slack._cut(" ".join(str(text or "").replace("*", "").split()), limit)
    )


def _quote(text: str) -> str:
    lines = [line.strip() for line in rb2b_slack._cut(text.strip(), QUOTE).splitlines()]
    return "\n".join(f"> {rb2b_slack._escape(line)}" for line in lines if line)


def why_they_fit(person: dict | None) -> str:
    """One line from what Tin holds: the reason for their fit, else their company's facts."""

    if person is None:
        return ""
    if reason := rb2b_slack._field(person, "fit_score", "reason"):
        return _line(reason)
    facts = [rb2b_slack._field(person, "industry")]
    if staff := rb2b_slack._field(person, "company_staff", "number"):
        facts.append(f"{int(staff):,} people")
    return _line(" · ".join(str(fact) for fact in facts if fact))


def _role(title: str) -> str:
    """The first part of a headline that lists several ("CFO | Finance for retail | Speaker"),
    so what the person did isn't buried behind it."""

    return next((part for part in re.split(r"\s*[|•·]\s*|\s[-–—]\s", title.strip()) if part), "")


def _who(person: dict | None, company: str = "") -> str:
    """'Dana Reyes, Head of Analytics at Northwind Health', or 'Someone at Northwind Health'."""

    name = rb2b_slack._field(person, "name") if person else None
    company = (rb2b_slack._field(person, "company") if person else None) or company
    title = _role(rb2b_slack._title(person)) if person and name else ""
    said = name or "Someone"
    if title:
        said += f", {rb2b_slack._cut(title, 70)}"
    if company and company.lower() not in title.lower():
        said += f" at {company}"
    return _line(said)


# Their own signs, most telling first, once a reply has been looked for.
SIGNS = ("website", "response", "linkedin")
_WHEN = re.compile(r",? (?:last )?on ([A-Z][a-z]{2} \d{1,2})\b")


def _why(person: dict) -> dict[str, str]:
    """What counted towards their intent, by part, as the Leads page says it."""

    detail = (person["fields"].get(people_intent.FIELD) or {}).get("detail") or {}
    return {part: said for part, said in (detail.get("why") or {}).items() if said}


def own_signs(person: dict, whose: str) -> list[str]:
    """What the person did themselves, most telling first: a reply, a visit to the site, an
    accepted request, then a reaction or a profile view. `whose` is "your", or whose request
    it was."""

    why = _why(person)
    if "website" in why:
        why["website"] = re.sub(r"^visited", "visited your site", why["website"])
    order = SIGNS
    if why.get("response", "").startswith("replied"):
        order = ("response", "website", "linkedin")
    elif "response" in why and whose != "your":
        why["response"] = (
            why["response"]
            .replace("accepted your request", f"accepted {whose} request")
            .replace("connected with you", f"connected with {whose.removesuffix(chr(39) + 's')}")
        )
    return [why[part] for part in order if part in why]


def _just(said: str, now: datetime) -> str:
    """A sign as the first line says it: without its day when that is today."""

    found = _WHEN.search(said)
    if found is None or found[1] != f"{now:%b} {now.day}":
        return said
    return said[: found.start()] + said[found.end() :]


def _body(
    first: str, lines: list[str], *, tag: str | None, quote: str, person: dict | None, url: str
) -> dict:
    said = [f"{main_channel.mention(tag)}*{first}*", *lines]
    if quote and (quoted := _quote(quote)):
        said.append(quoted)
    buttons = []
    if person and (link := rb2b_slack._profile(person)):
        buttons.append(rb2b_slack._button("Open LinkedIn", link, "profile"))
    buttons.append(rb2b_slack._button("Open in Tin", url, "lead"))
    return {
        "text": rb2b_slack._cut(first, 300),
        "blocks": [
            rb2b_slack._section("\n".join(said)),
            {"type": "actions", "elements": buttons},
        ],
    }


def _fit_line(person: dict | None) -> list[str]:
    why = why_they_fit(person)
    return [f"*Why they fit:* {why}"] if why else []


def _also_at(person: dict, company: str, others: str) -> list[str]:
    """What others at their company did, with its news, then news about another company the
    person runs or works for under that one's name."""

    detail = (person["fields"].get(people_intent.FIELD) or {}).get("detail") or {}
    happened = {company: [others] if others else []}
    for item in detail.get("news") or []:
        happened.setdefault(item["elsewhere"] or company, []).append(item["said"])
    return [
        f"*Also happening at {_line(where, 80)}:* {_line('; '.join(said))}"
        for where, said in happened.items()
        if said
    ]


def lead_message(
    person: dict,
    *,
    tag: str | None,
    whose: str = "your",
    to: str = "you",
    reply: str = "",
    url: str,
    now: datetime | None = None,
) -> dict:
    """The post about one lead. Its first line says who did what: their reply, for a new lead and
    for one who writes back later alike, else the most telling thing that made them a lead. Then
    why they fit, what else they did, what happened at their company, and the reply."""

    signs = own_signs(person, whose)
    fit = linkedin_accepts.fit_words(rb2b_slack._fit(person))
    if reply:
        did = f"replied to {to} on LinkedIn"
        signs = [said for said in signs if not said.startswith("replied")]
    else:
        did = _just(signs.pop(0), now or datetime.now(UTC)) if signs else ""
        fit = f"New lead, {fit[:1].lower()}{fit[1:]}"
    lines = _fit_line(person)
    if signs:
        lines.append(f"*Also:* {_line('; '.join(signs))}")
    company = rb2b_slack._field(person, "company") or "their company"
    lines += _also_at(person, company, _why(person).get("company", ""))
    first = " ".join(bit for bit in (_who(person), _line(did)) if bit)
    return _body(f"{first} · {fit}", lines, tag=tag, quote=reply, person=person, url=url)


def _fits(people: list[dict]) -> str:
    """'2 strong fits', '1 good fit', '1 strong and 2 good fits'."""

    strong = sum(people_icp.band(rb2b_slack._fit(person)) == "strong" for person in people)
    counts = [(strong, "strong"), (len(people) - strong, "good")]
    said = " and ".join(f"{count} {band}" for count, band in counts if count)
    return f"{said} fit{'s' if len(people) > 1 else ''}"


def company_message(
    people: list[dict], *, tag: str | None, url: str, now: datetime | None = None
) -> dict:
    """The post for leads at one company who did nothing themselves: what others there did, and
    who to contact."""

    people = sorted(people, key=lambda person: -(rb2b_slack._fit(person) or 0))
    best = people[0]
    company = rb2b_slack._field(best, "company") or "their company"
    said, _, rest = _why(best).get("company", "").partition("; ")
    first = company
    if found := re.match(r"(.+?) (visited|replied)\b(.*)", said):
        who = "Someone" if found[1] in ("someone there", "a colleague") else found[1]
        verb = "visited your site" if found[2] == "visited" else "replied"
        first = f"{who} at {company} {verb}{_just(found[3], now or datetime.now(UTC))}"
    else:
        rest = _why(best).get("company", "")
    named = []
    for person in people[:NAMED]:
        name = _line(rb2b_slack._field(person, "name") or "Someone", 80)
        # Theirs in Tin: the button can only open one person's LinkedIn.
        name = f"<{url.split('&person=')[0]}&person={person['id']}|{name}>"
        role = _role(rb2b_slack._title(person)) if len(people) == 1 else ""
        named.append(name + (f", {_line(role, 100)}" if role else ""))
        named[-1] += f" ({rb2b_slack._fit(person)})"
    if len(people) > NAMED:
        named.append(f"{len(people) - NAMED} more in Tin")
    lines = [", ".join(named), *(_fit_line(best) if len(people) == 1 else [])]
    return _body(
        f"{_line(first)} · {_fits(people)} to contact there",
        [*lines, *_also_at(best, company, rest)],
        tag=tag,
        quote="",
        person=best if len(people) == 1 else None,
        url=url,
    )


# What the messages read.


def _url(settings: Any, project_id: UUID, person: dict | None) -> str:
    from tin_lite.product_urls import dashboard_url

    link = f"{dashboard_url(settings)}/leads?project={project_id}"
    return f"{link}&person={person['id']}" if person else link


async def _tag(conn, project_id: UUID, sender: str | None, fallback: str | None):
    """(Slack user, whether that is the sender): the sender's own (`tin-lite slack-user`, or
    the one the visitor alerts have), else the main channel's tag."""

    if sender:
        user = await conn.fetchval(
            """SELECT COALESCE(
                   (SELECT slack_user FROM member_slack_users WHERE member = $2),
                   (SELECT alert_slack_user_id FROM rb2b_hooks
                    WHERE project_id = $1 AND alert_member = $2))""",
            project_id,
            sender,
        )
        if user:
            return user, True
    return fallback, False


def day_words(at: datetime, zone: ZoneInfo, now: datetime) -> str:
    local, today = at.astimezone(zone).date(), now.astimezone(zone).date()
    if local == today:
        return "today"
    if local == today - timedelta(days=1):
        return "yesterday"
    return f"on {local:%b} {local.day}"


async def _sender(conn, project_id: UUID, record_id: UUID) -> str | None:
    """Whose LinkedIn the person came through: the newest request or campaign that reached
    them, else whose profile they viewed last, else whose connection they are (the newest
    read, where they are several teammates')."""

    return await conn.fetchval(
        """SELECT member FROM (
               SELECT 1 AS n, q.member, q.sent_at AS at FROM linkedin_requests q
               JOIN records r ON r.id = q.record_id
               WHERE q.project_id = $1 AND q.sent_at IS NOT NULL
                 AND COALESCE(r.merged_into, r.id) = $2
               UNION ALL
               SELECT 1, k.sender, e.enrolled_at FROM campaign_enrollments e
               JOIN campaigns k ON k.id = e.campaign_id
               WHERE e.project_id = $1 AND e.record_id = $2
               UNION ALL
               -- linkedin_profile_viewers.viewed_key names whose profile it was.
               SELECT 2, split_part(e.event_key, ':', 3), COALESCE(e.occurred_at, e.recorded_at)
               FROM record_events e
               JOIN records r ON r.id = e.record_id
               WHERE e.project_id = $1 AND e.kind = 'viewed'
                 AND starts_with(e.event_key, 'linkedin:viewed:')
                 AND COALESCE(r.merged_into, r.id) = $2
               UNION ALL
               SELECT 3, d.member, d.read_at FROM record_degrees d
               WHERE d.project_id = $1 AND d.record_id = $2 AND d.degree = 1) came
           ORDER BY n, at DESC, member LIMIT 1""",
        project_id,
        record_id,
    )


async def _config(runtime: Any, project_id: UUID) -> dict[str, Any]:
    """The project's weekly update config: its conversion events, and who is never a lead."""

    storage = getattr(runtime, "storage", None)
    project = await runtime.database.get_project(project_id)
    if storage is None or project is None:
        return wu.config(None)[0]
    repo = await storage.get_repo(project.state_repo_id)
    head = await storage.head_sha(repo, project.canonical_branch)
    raw = head and await storage.read_canonical_artifact_if_exists(
        repo_id=project.state_repo_id, commit_sha=head, path=wu.CONFIG_PATH
    )
    return wu.config(raw or None)[0]


def _own(email: str | None, company: str | None, site: str, not_leads: list[str]) -> bool:
    """The client's own team by their site's domain, or anyone the config's not_leads names."""

    email = (email or "").strip().lower()
    domain = email.rsplit("@", 1)[-1] if "@" in email else ""
    host = (urlsplit(site).hostname or "").removeprefix("www.")
    if domain and host and (domain == host or domain.endswith(f".{host}")):
        return True
    named = {email, domain, (company or "").strip().lower()} - {""}
    return bool(named & set(not_leads))


# New leads, and leads who write back.


async def _leads(conn, project_id: UUID) -> dict[UUID, dict[str, Any]]:
    """Everyone who is a lead now, whom the founder already answered too, with what was posted
    about them: {posted: their lead post, or the company's that named them, quoted: with their
    reply in it, replied: their reply post}. Someone closed or a customer isn't one."""

    rows = await conn.fetch(
        """WITH lead AS (
               SELECT r.id FROM records r
               JOIN record_values f ON f.record_id = r.id AND f.field = $2
                AND f.value_number >= $3
               JOIN record_values i ON i.record_id = r.id AND i.field = $4
                AND i.value_number >= $5
               WHERE r.project_id = $1 AND r.merged_into IS NULL AND r.lead_status <> 'closed'),
           about AS (
               SELECT split_part(s.post_key, ':', 2) AS person, s.post_key, s.alert
               FROM rb2b_slack_posts s
               WHERE s.project_id = $1 AND s.status <> 'failed'
                 AND (s.post_key LIKE 'lead:%' OR s.post_key LIKE 'reply:%')
               UNION ALL
               SELECT named.person, s.post_key, s.alert
               FROM rb2b_slack_posts s
               CROSS JOIN LATERAL jsonb_array_elements_text(s.alert->'people') named(person)
               WHERE s.project_id = $1 AND s.status <> 'failed' AND s.post_key LIKE 'lead:%'),
           said AS (
               SELECT COALESCE(m.merged_into, m.id) AS person, a.post_key, a.alert
               FROM about a JOIN records m ON m.project_id = $1 AND m.id::text = a.person)
           SELECT l.id,
               COALESCE(bool_or(s.post_key LIKE 'lead:%'), false) AS posted,
               COALESCE(bool_or(s.alert->>'quoted' = 'true'), false) AS quoted,
               COALESCE(bool_or(s.post_key LIKE 'reply:%'), false) AS replied
           FROM lead l LEFT JOIN said s ON s.person = l.id
           GROUP BY l.id""",
        project_id,
        people_icp.FIT,
        people_icp.GOOD,
        people_intent.FIELD,
        people_intent.LEAD,
    )
    return {row["id"]: dict(row) for row in rows}


async def _being_read(conn, ids: list[UUID]) -> set[UUID]:
    """Who is in a running campaign, whose next run says what their reply means."""

    rows = await conn.fetch(
        """SELECT e.record_id FROM campaign_enrollments e JOIN campaigns k ON k.id = e.campaign_id
           WHERE e.record_id = ANY($1::uuid[]) AND e.ended_at IS NULL AND k.status = 'active'""",
        ids,
    )
    return {row["record_id"] for row in rows}


# The leads of each project a pass of this process already settled: posted, or not news. When
# someone became a lead is worked out from everything they and their colleagues did, so it is
# asked only once someone new is one.
_SETTLED: dict[tuple[UUID, datetime], set[UUID]] = {}


async def post_leads(
    runtime: Any,
    settings: Any,
    *,
    now: datetime | None = None,
    profiles: Any = linkedin_accepts._CLERK,
) -> int:
    """Post everyone who just became a lead, and each lead who wrote back since, in each project
    with the message on. Returns how many were posted."""

    now = now or datetime.now(UTC)
    posted = 0
    for project_id in await main_channel.projects(
        runtime.database, settings, main_channel.NEW_LEAD
    ):
        try:
            posted += await _post_leads(runtime, settings, project_id, now, profiles)
        except Exception:  # noqa: BLE001 - one project never stops the next
            logger.exception("A project's new leads could not be posted this time.")
    return posted


async def _post_leads(runtime, settings, project_id: UUID, now: datetime, profiles) -> int:
    db = runtime.database
    where = await main_channel.enabled(db, settings, project_id, main_channel.NEW_LEAD)
    if where is None:
        return 0
    since = max(where.since, now - FRESH)
    async with db.pool.acquire() as conn:
        leads = await _leads(conn, project_id)
        settled = _SETTLED.setdefault((project_id, where.since), set())
        settled.intersection_update(leads)
        settled.update(person for person, said in leads.items() if said["posted"])
        unsettled = leads.keys() - settled
        answers = {
            person: people_intent.answers_in(messages)
            for person, messages in (
                await people_intent.inbox(conn, project_id, list(leads))
            ).items()
        }
        reading = await _being_read(conn, list(leads))
    became: dict[UUID, dict[str, Any]] = {}
    if unsettled:
        project = await db.get_project(project_id)
        buying = await posthog_visits.buying_pages(runtime.storage, project)
        async with db.pool.acquire() as conn:
            became = {
                lead["person"]: lead
                for lead in await people_intent.became(conn, project_id, buying=buying, now=now)
                if lead["person"] in unsettled and lead["at"] > since
            }
    first = {person: found[0] for person, found in answers.items() if found}
    news = {person: ("lead", lead["at"]) for person, lead in became.items()}
    for person, said in leads.items():
        reply = first.get(person)
        if person in became or reply is None or reply["at"] <= since:
            continue
        if not (said["replied"] or said["quoted"]):
            news[person] = ("reply", reply["at"])
    waiting = {
        person
        for person in news
        if person in reading
        and (reply := first.get(person)) is not None
        and reply["at"] > since
        and reply["read_at"] > now - VERDICT
    }
    # Whoever isn't news now won't be: when they became a lead doesn't change.
    settled.update(unsettled - became.keys())
    news = {person: item for person, item in news.items() if person not in waiting}
    if not news:
        return 0
    left_out = await _left_out(runtime, settings, project_id, set(news))
    settled.update(left_out & unsettled)
    names = await linkedin_accepts._names(
        linkedin_accepts._profiles(settings) if profiles is linkedin_accepts._CLERK else profiles,
        {first[person]["member"] for person in news if person in first},
    )
    # What to post, oldest news first. Leads who did nothing themselves share their company's.
    posts: list[dict[str, Any]] = []
    companies: dict[tuple[str, str | None], dict[str, Any]] = {}
    for person_id, (kind, _at) in sorted(news.items(), key=lambda item: (item[1][1], item[0])):
        if person_id in left_out:
            continue
        reply = first.get(person_id)
        if reply is not None and reply["at"] <= since:
            reply = None
        async with db.pool.acquire() as conn:
            found = await records.people(conn, project_id, only=person_id)
            if not found:
                continue
            sender = reply["member"] if reply else await _sender(conn, project_id, person_id)
            tag, is_sender = await _tag(conn, project_id, sender, where.tag)
        person = found[0]
        item = {"kind": kind, "people": [person], "tag": tag, "reply": reply, "company": False}
        if reply is None and (why := _why(person)) and why.keys() <= {"company", "news"}:
            item["company"] = True
            at = people_intent.company_key(rb2b_slack._field(person, "company"))
            if at and (known := companies.setdefault((at, tag), item)) is not item:
                known["people"].append(person)
                continue
        if sender and sender not in names:
            names |= await linkedin_accepts._names(
                linkedin_accepts._profiles(settings)
                if profiles is linkedin_accepts._CLERK
                else profiles,
                {sender},
            )
        name = _line(names.get(sender) or "a teammate", 60)
        item["whose"] = "your" if is_sender else f"{name}'s"
        item["to"] = "you" if is_sender else name
        posts.append(item)
    posted = 0
    for item in posts:
        if posted >= POSTS_PER_PASS:
            break
        people, kind, reply = item["people"], item["kind"], item["reply"]
        url = _url(settings, project_id, people[0] if len(people) == 1 else None)
        if item["company"]:
            body = company_message(people, tag=item["tag"], url=url, now=now)
        else:
            body = lead_message(
                people[0],
                tag=item["tag"],
                whose=item["whose"],
                to=item["to"],
                reply=reply["body"] if reply else "",
                url=url,
                now=now,
            )
        alert: dict[str, Any] = {"kind": kind, "quoted": reply is not None}
        if len(people) > 1:
            alert["people"] = [str(person["id"]) for person in people]
        outcome = await main_channel.post(
            runtime,
            settings,
            project_id=project_id,
            kind=main_channel.NEW_LEAD,
            key=f"{kind}:{people[0]['id']}",
            body=body,
            alert=alert,
        )
        if kind == "lead" and outcome != "failed":
            settled.update(UUID(str(person["id"])) for person in people)
        posted += outcome == "sent"
    return posted


async def _left_out(runtime, settings, project_id: UUID, persons: set[UUID]) -> set[UUID]:
    """Who is never a lead, as the weekly update counts them (weekly_update_pack.not_leads), and
    anyone with an address on the client's own site."""

    from tin_lite.weekly_update_pack import PackReader

    listed = (await _config(runtime, project_id))["not_leads"]
    project = await runtime.database.get_project(project_id)
    pack = PackReader(
        database=runtime.database,
        storage=runtime.storage,
        integrations=runtime.integrations,
        settings=settings,
        run=None,
        project=project,
        start=datetime.now(UTC).date(),
    )
    found = set(await pack.not_leads(persons, listed))
    async with runtime.database.pool.acquire() as conn:
        site = await records.project_site(conn, project_id)
        emails = await conn.fetch(
            """SELECT record_id, value FROM record_identifiers
               WHERE record_id = ANY($1::uuid[]) AND kind = 'email'""",
            list(persons),
        )
    return found | {row["record_id"] for row in emails if _own(row["value"], None, site, listed)}


# Booked calls and website questions.

BOOKED, QUESTION = "booked", "question"
SAID = {BOOKED: "booked a call", QUESTION: "asked a question on the website"}
# An event named for a step before the booking or the question isn't one.
BEFORE_IT = frozenset(
    "click clicked open opened view viewed start started shown abandoned canceled cancelled "
    "failed error".split()
)
TEST_WORDS = frozenset("test tests testing tester asdf asdfasdf qwerty".split())
TEST_DOMAINS = re.compile(r"(?:^|\.)(?:example\.(?:com|org|net)|test|invalid|localhost)$")
LINK = re.compile(r"https?://|www\.|\[url", re.IGNORECASE)
CLICKED = re.compile(r"\b(?:book|schedule|demo|call|talk|contact|ask)\b", re.IGNORECASE)
# The same person's second event of a kind this soon after the first is the same booking, sent
# from the page and again from the server.
SAME = timedelta(minutes=10)
EVENTS = 100
ASK_COLUMNS = """toString(uuid), event, timestamp, toString(person_id), distinct_id,
                 properties.$session_id, coalesce(properties.email, person.properties.email),
                 coalesce(properties.question, properties.message)"""

Query = Callable[[str, str], Awaitable[list]]


@dataclass(frozen=True)
class Asked:
    """One booked call or website question. `id` is the event's own stable ID at its source."""

    id: str
    kind: str
    at: datetime
    email: str = ""
    question: str = ""
    company: str = ""
    session_id: str = ""
    person_ids: tuple[str, ...] = ()
    distinct_ids: tuple[str, ...] = ()
    # The visit it happened on: how they arrived, where, and what they clicked.
    arrived_at: datetime | None = None
    source: str | None = None
    page: str | None = None
    clicked: str = ""
    clicked_at: datetime | None = None


def asked_kind(event: str) -> str | None:
    """Which of the project's conversion events is a booked call or a website question, by the
    words in its name: 'call_booked', 'Meeting Scheduled', 'contact_form_submitted'. A signup,
    or a click on the button, is neither."""

    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", event)
    words = set(re.findall(r"[a-z]+", spaced.lower()))
    if words & BEFORE_IT:
        return None
    if words & {"booked", "booking", "scheduled"}:
        return BOOKED
    if words & {"question", "inquiry", "enquiry"}:
        return QUESTION
    if "contact" in words and words & {"form", "submitted", "sent", "us"}:
        return QUESTION
    return None


def dropped(asked: Asked, *, site: str = "", not_leads: list[str] = ()) -> bool:
    """Whether this is a test or spam. A test: the address has a test word in it or a domain
    kept for examples, is on the client's own site or in the config's not_leads, or the question
    is only test words. Spam: a question with two links or more, or with no letters in it."""

    if _own(asked.email, asked.company, site, list(not_leads)):
        return True
    name, _, domain = asked.email.strip().lower().rpartition("@")
    if TEST_DOMAINS.search(domain) or TEST_WORDS & set(re.findall(r"[a-z]+", name)):
        return True
    if asked.kind != QUESTION or not asked.question:
        return False
    words = re.findall(r"[^\W\d_]+", asked.question.lower())
    return set(words) <= TEST_WORDS or len(LINK.findall(asked.question)) >= 2


def _page(page: str) -> str:
    path = "/" + page.split("?", 1)[0].strip("/")
    if path == "/":
        return "your homepage"
    word = path[1:]
    if re.fullmatch(r"[A-Za-z]+(?:-[A-Za-z]+)?", word):
        return f"your {word.lower().replace('-', ' ')} page"
    return _line(path, 80)


def _after(gap: timedelta) -> str:
    seconds = max(int(gap.total_seconds()), 0)
    if seconds < 60:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    minutes = -(-seconds // 60)
    return f"{minutes} minute{'s' if minutes != 1 else ''}"


def arrived_words(asked: Asked, zone: ZoneInfo, now: datetime) -> str:
    """How the visit went from arriving to asking, or only the day when Tin can't see it."""

    verb = "booked" if asked.kind == BOOKED else "asked"
    if asked.arrived_at is None:
        what = "a call" if asked.kind == BOOKED else "on the website"
        return f"{verb} {what} {day_words(asked.at, zone, now)}"
    said = "arrived"
    if asked.source:
        said += " directly" if asked.source == "direct" else f" {_line(asked.source, 60)}"
    if asked.page:
        said += f" on {_page(asked.page)}"
    if asked.clicked and asked.clicked_at:
        gap = _after(asked.clicked_at - asked.arrived_at)
        said += f", clicked {_line(asked.clicked, 40)} {gap} later"
    return f"{said} and {verb} within {_after(max(asked.at - asked.arrived_at, SECOND))}"


SECOND = timedelta(seconds=1)


def asked_message(
    asked: Asked, person: dict | None, *, tag: str | None, did: str, url: str
) -> dict:
    """The post for a booked call or a website question. Tin has no page for a single visit, so
    its buttons are the person's LinkedIn, when known, and Tin."""

    fit = rb2b_slack._fit(person) if person else None
    return _body(
        f"{_who(person, asked.company)} {SAID[asked.kind]} · {linkedin_accepts.fit_words(fit)}",
        [*_fit_line(person), f"*What they did:* {did}"],
        tag=tag,
        quote=asked.question if asked.kind == QUESTION else "",
        person=person,
        url=url,
    )


async def _person_of(conn, project_id: UUID, asked: Asked) -> dict | None:
    """Who asked, when Tin knows them: by email, PostHog's ids, or the visit itself."""

    record_id = await conn.fetchval(
        """SELECT person FROM (
               SELECT 1 AS n, record_id AS person FROM record_identifiers
               WHERE project_id = $1 AND kind = 'email' AND lower(value) = $2
               UNION ALL
               SELECT 2, record_id FROM record_posthog
               WHERE project_id = $1 AND (person_ids && $3::text[] OR distinct_ids && $4::text[])
               UNION ALL
               SELECT 3, record_id FROM record_events
               WHERE project_id = $1 AND kind = 'visited' AND $5 <> ''
                 AND detail->>'session_id' = $5) known
           ORDER BY n LIMIT 1""",
        project_id,
        asked.email.strip().lower(),
        list(asked.person_ids),
        list(asked.distinct_ids),
        asked.session_id,
    )
    if record_id is None:
        return None
    record_id = await records.current(conn, project_id, record_id)
    found = record_id and await records.people(conn, project_id, only=record_id)
    return found[0] if found else None


async def post_asked_event(
    runtime: Any,
    settings: Any,
    project_id: UUID,
    asked: Asked,
    *,
    not_leads: list[str] = (),
    now: datetime | None = None,
) -> str:
    """Post one booked call or question, from any source that has its facts (a booking or form
    webhook can call this too). Returns main_channel.post's outcome, `dropped` for a test or
    spam, or `old` for one from before the message was turned on."""

    db = runtime.database
    now = now or datetime.now(UTC)
    where = await main_channel.enabled(db, settings, project_id, main_channel.ASKED)
    if where is None:
        return "off"
    if asked.at <= max(where.since, now - RECENT):
        return "old"
    async with db.pool.acquire() as conn:
        site = await records.project_site(conn, project_id)
        if dropped(asked, site=site, not_leads=not_leads):
            return "dropped"
        person = await _person_of(conn, project_id, asked)
        sender = await _sender(conn, project_id, person["id"]) if person else None
        tag, _ = await _tag(conn, project_id, sender, where.tag)
        zone = linkedin_accepts._zone(await requests.founder_timezone(conn, project_id))
    if not asked.company:
        asked = replace(asked, company=records.company_from_email(asked.email) or "")
    return await main_channel.post(
        runtime,
        settings,
        project_id=project_id,
        kind=main_channel.ASKED,
        key=f"asked:{asked.id}",
        body=asked_message(
            asked,
            person,
            tag=tag,
            did=arrived_words(asked, zone, now),
            url=_url(settings, project_id, person),
        ),
    )


# PostHog, the source Tin has today.


def asked_query(events: list[str], since: datetime) -> str:
    return f"""SELECT {ASK_COLUMNS} FROM events
            WHERE event IN ({", ".join(rb2b._q(event) for event in events)})
              AND timestamp > {rb2b._ts(since)}
            ORDER BY timestamp LIMIT {EVENTS}"""


def visit_query(asked: Asked) -> str:
    """The visit's page views and clicks up to the event, in order."""

    return f"""SELECT {rb2b.EVENT_COLUMNS}, properties.$el_text FROM events
            WHERE properties.$session_id = {rb2b._q(asked.session_id)}
              AND event IN ('$pageview', '$autocapture')
              AND timestamp > {rb2b._ts(asked.at - timedelta(days=1))}
              AND timestamp <= {rb2b._ts(asked.at + SECOND)}
            ORDER BY timestamp LIMIT 500"""


def asked_from(rows: list[Any]) -> list[Asked]:
    """asked_query's rows, one per booking or question (SAME)."""

    found: list[Asked] = []
    last: dict[tuple[str, str], datetime] = {}
    for row in rows:
        if not isinstance(row, list) or len(row) < 8 or not row[0]:
            continue
        kind = asked_kind(str(row[1]))
        try:
            at = rb2b._time(row[2])
        except (TypeError, ValueError):
            continue
        if kind is None:
            continue
        who = (kind, str(row[3] or row[4] or row[0]))
        if who in last and at - last[who] < SAME:
            continue
        last[who] = at
        found.append(
            Asked(
                id=str(row[0])[:100],
                kind=kind,
                at=at,
                email=str(row[6] or "")[:320],
                question=str(row[7] or "") if kind == QUESTION else "",
                session_id=str(row[5] or ""),
                person_ids=(str(row[3]),) if row[3] else (),
                distinct_ids=(str(row[4]),) if row[4] else (),
            )
        )
    return found


def with_visit(asked: Asked, rows: list[Any]) -> Asked:
    """The event with how its visit went, from visit_query's rows."""

    width = rb2b.DISTINCT + 1
    rows = [row for row in rows if isinstance(row, list) and len(row) > width]
    first = next((row for row in rows if row[1] == "$pageview"), None)
    if first is None:
        return asked
    click = next(
        (
            row
            for row in rows
            if row[1] == "$autocapture"
            and isinstance(row[width], str)
            and CLICKED.search(row[width])
            and len(row[width]) <= 60
        ),
        None,
    )
    return replace(
        asked,
        arrived_at=rb2b._time(first[0]),
        source=rb2b_alerts.source_words(rb2b.channel(*first[5:11])),
        page=str(first[2] or "/"),
        clicked=click[width].strip() if click else "",
        clicked_at=rb2b._time(click[0]) if click else None,
    )


async def _posthog(runtime, project_id: UUID, now: datetime) -> Query | None:
    """The project's own PostHog, or None when it isn't connected."""

    from tin_lite.integrations import POSTHOG_PROVIDER

    connection = await runtime.database.get_integration_connection(
        project_id=project_id, provider_key=POSTHOG_PROVIDER
    )
    if connection is None or connection.status != "connected":
        return None
    if not (connection.configuration or {}).get("selected_project_id"):
        return None

    async def query(name: str, hogql: str) -> list:
        digest = hashlib.sha256(hogql.encode()).hexdigest()[:16]
        result = await runtime.integrations.posthog.call(
            "query.hogql",
            {"query": hogql, "name": f"main channel {name}"[:64]},
            connection=connection,
            run_id=None,
            execution_key=f"{project_id}:main-channel:{now:%Y%m%d}:{digest}",
            max_response_bytes=None,
        )
        return result.get("rows") or []

    return query


async def post_asked(runtime: Any, settings: Any, *, now: datetime | None = None) -> int:
    """Post each new booked call and website question, in each project with the message on.
    They are read from the project's PostHog: the `conversion_events` its weekly update config
    names, those asked_kind knows. Returns how many were posted."""

    now = now or datetime.now(UTC)
    posted = 0
    for project_id in await main_channel.projects(runtime.database, settings, main_channel.ASKED):
        try:
            posted += await _post_asked(runtime, settings, project_id, now)
        except Exception:  # noqa: BLE001 - one project never stops the next
            logger.exception("A project's booked calls could not be posted this time.")
    return posted


async def _post_asked(runtime, settings, project_id: UUID, now: datetime) -> int:
    db = runtime.database
    where = await main_channel.enabled(db, settings, project_id, main_channel.ASKED)
    if where is None:
        return 0
    query = await _posthog(runtime, project_id, now)
    if query is None:
        return 0
    config = await _config(runtime, project_id)
    events = [event for event in config["conversion_events"] if asked_kind(event)]
    if not events:
        return 0
    since = max(where.since, now - RECENT)
    # A little earlier than what may post, so a repeat of an event just before it is known; from
    # the hour, so the passes of an hour ask the same question and share one receipt.
    start = (since - SAME).replace(minute=0, second=0, microsecond=0)
    rows = await query("asked", asked_query(events, start))
    found = [asked for asked in asked_from(rows) if asked.at > since]
    known = {
        row["post_key"]
        for row in await db.pool.fetch(
            """SELECT post_key FROM rb2b_slack_posts
               WHERE project_id = $1 AND post_key = ANY($2::text[]) AND status <> 'failed'""",
            project_id,
            [f"asked:{asked.id}" for asked in found],
        )
    }
    async with db.pool.acquire() as conn:
        site = await records.project_site(conn, project_id)
    posted = 0
    for asked in found:
        if f"asked:{asked.id}" in known or posted >= POSTS_PER_PASS:
            continue
        if dropped(asked, site=site, not_leads=config["not_leads"]):
            continue
        if asked.session_id:
            try:
                asked = with_visit(asked, await query("visit", visit_query(asked)))
            except Exception as error:  # noqa: BLE001 - the post goes without how they arrived
                logger.warning("PostHog didn't answer a visit: %s", type(error).__name__)
        outcome = await post_asked_event(
            runtime, settings, project_id, asked, not_leads=config["not_leads"], now=now
        )
        posted += outcome == "sent"
    return posted
