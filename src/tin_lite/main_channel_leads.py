"""New leads, booked calls and website questions in a managed client's main channel.

Two messages, each off until an operator turns it on (main_channel.py):

- `new_lead`: someone became a lead (`lead_moment` holds the rule). One post per person, ever.
- `asked`: someone booked a call or asked a question on the site (`asked_kind` says which
  PostHog events count). One post per event. Tests and spam are dropped (`dropped`).

Both ride on the pass rb2b_slack.digest_loop makes every five minutes. Neither posts what
happened before the main channel's row was last saved, or what Tin recorded more than RECENT
ago, so turning a message on never posts a backlog.
"""

# HogQL is built from ids quoted by rb2b._q and Tin's own constants; PostHog runs it read-only.
# ruff: noqa: S608

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

from tin_lite import campaigns, linkedin_accepts, main_channel, rb2b, rb2b_alerts, rb2b_slack
from tin_lite import linkedin_requests as requests
from tin_lite import people_records as records
from tin_lite import weekly_update as wu
from tin_lite.people_icp import RATINGS
from tin_lite.weekly_update_pack import WARM_FIT

logger = logging.getLogger(__name__)

# Tin recorded it this recently, and it happened no longer than FRESH ago: older isn't news.
RECENT = timedelta(hours=48)
FRESH = timedelta(days=7)
# A first signal older than this no longer pairs with a new one.
SIGNAL_DAYS = 90
# Posts one pass may make for a project: a runaway guard well above a day of leads.
POSTS_PER_PASS = 20
QUOTE = 600
LINE = 240

# What counts as one signal. Two events of the same signal are still one: an accepted request
# also shows up as a new connection, and a second visit is another visit.
SIGNAL_OF = {
    "visited": "visit",
    "viewed": "profile view",
    "accepted": "connection",
    "new_connection": "connection",
    "reacted": "post",
    "commented": "post",
    "starred": "star",
}


@dataclass(frozen=True)
class Event:
    """One thing a person did, from their timeline. `member` is the teammate it was about."""

    kind: str
    at: datetime
    recorded: datetime
    detail: dict
    member: str | None = None

    @property
    def asked(self) -> bool:
        """They wrote back, or a visitor report says they asked for something on the site.
        Visits RB2B or PostHog showed also carry the tier `lead`, and mean only a visit."""

        return self.kind == "replied" or (
            self.kind == "visited"
            and self.detail.get("tier") == "lead"
            and not self.detail.get("source")
        )


def lead_moment(
    fit: int | None, events: list[Event], *, since: datetime, now: datetime
) -> Event | None:
    """The event that just made this person a lead, or None.

    A lead is a person who replied, asked for something or booked a call; or a person who fits
    (a good or strong fit: WARM_FIT and up) and has given a second signal, two different ones
    of SIGNAL_OF: visited the site, viewed a teammate's profile, connected, reacted to or
    commented on a post, starred the repository.

    Only news counts: it happened after `since` (when the message was turned on) and in the
    last FRESH, and Tin recorded it in the last RECENT. A booked call has no event in People,
    so the `asked` message posts it."""

    events = sorted(events, key=lambda event: event.at)
    moments = [event for event in events if event.asked]
    if fit is not None and fit >= WARM_FIT:
        firsts: dict[str, Event] = {}
        for event in events:
            if (signal := SIGNAL_OF.get(event.kind)) and event.at > now - timedelta(
                days=SIGNAL_DAYS
            ):
                firsts.setdefault(signal, event)
        moments += list(firsts.values())[1:2]
    news = [
        event
        for event in moments
        if event.at > since and event.at > now - FRESH and event.recorded > now - RECENT
    ]
    # A reply says more than a second signal.
    return max(news, key=lambda event: (event.kind == "replied", event.at), default=None)


# The words.


def fit_words(fit: int | None) -> str:
    """The fit as Tin's Leads page names it. Tin rates people 1 to 4, so there is no 10-point
    number to show."""

    return RATINGS.get(fit, "Fit not scored") if fit is not None else "Fit not scored"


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
    if reason := rb2b_slack._field(person, "icp_fit", "reason"):
        return _line(reason)
    facts = [rb2b_slack._field(person, "industry")]
    if staff := rb2b_slack._field(person, "company_staff", "number"):
        facts.append(f"{int(staff):,} people")
    return _line(" · ".join(str(fact) for fact in facts if fact))


def _who(person: dict | None, company: str = "") -> str:
    """'Dana Reyes, Head of Analytics at Northwind Health', or 'Someone at Northwind Health'."""

    name = rb2b_slack._field(person, "name") if person else None
    company = (rb2b_slack._field(person, "company") if person else None) or company
    title = rb2b_slack._title(person) if person and name else ""
    said = name or "Someone"
    if title:
        said += f", {rb2b_slack._cut(title, 100)}"
    if company and company.lower() not in title.lower():
        said += f" at {company}"
    return _line(said)


def day_words(at: datetime, zone: ZoneInfo, now: datetime) -> str:
    local, today = at.astimezone(zone).date(), now.astimezone(zone).date()
    if local == today:
        return "today"
    if local == today - timedelta(days=1):
        return "yesterday"
    return f"on {local:%b} {local.day}"


def _spent(detail: dict) -> str:
    """' for 53s', from the visit's own number or its pages' seconds."""

    seconds = records.visit_numbers(detail)["open_seconds"] or sum(
        page["seconds"] or 0 for page in records.visit_pages(detail)
    )
    if not seconds:
        return ""
    return f" for {seconds}s" if seconds < 60 else f" for {seconds // 60}m"


def did_words(
    person: dict,
    events: list[Event],
    moment: Event,
    *,
    whose: Callable[[str | None], str],
    zone: ZoneInfo,
    now: datetime,
) -> str:
    """What made them a lead: the reply or request on its own, else the newest event of each
    signal, oldest first."""

    first = _line((rb2b_slack._field(person, "name") or "They").split()[0])
    company = _line(rb2b_slack._field(person, "company") or "their company")

    def clause(event: Event) -> tuple[str, str]:
        day, theirs = day_words(event.at, zone, now), whose(event.member)
        if event.kind == "replied":
            to = "you" if theirs == "your" else theirs.removesuffix("'s")
            return first, f"replied to {to} on LinkedIn {day}"
        if event.asked:
            return first, f"asked for something on the site {day}"
        if event.kind == "visited":
            matched = event.detail.get("source") == records.COMPANY_VISIT
            return (
                f"someone at {company}" if matched else first,
                f"visited the site{_spent(event.detail)} {day}",
            )
        return first, {
            "viewed": f"viewed {theirs} LinkedIn profile {day}",
            "accepted": f"accepted {theirs} request {day}",
            "new_connection": f"connected with {theirs.removesuffix(chr(39) + 's')} {day}"
            if theirs != "your"
            else f"connected with you {day}",
            "commented": f"commented on {theirs} LinkedIn post {day}",
            "reacted": f"reacted to {theirs} LinkedIn post {day}",
            "starred": f"starred the GitHub repository {day}",
        }[event.kind]

    if moment.asked:
        return " ".join(clause(moment))
    newest: dict[str, Event] = {}
    for event in sorted(events, key=lambda event: event.at):
        if (signal := SIGNAL_OF.get(event.kind)) and event.at > now - timedelta(days=SIGNAL_DAYS):
            # An accept says more than the new connection it also is.
            if newest.get(signal) is None or not (
                newest[signal].kind == "accepted" and event.kind == "new_connection"
            ):
                newest[signal] = event
    said, before = [], None
    for event in sorted(newest.values(), key=lambda event: event.at):
        subject, did = clause(event)
        said.append(did if subject == before else f"{subject} {did}")
        before = subject
    return ", and ".join([", ".join(said[:-1]), said[-1]]) if len(said) > 1 else "".join(said)


def _body(
    first: str, *, tag: str | None, why: str, did: str, quote: str, person: dict | None, url: str
) -> dict:
    lines = [f"{main_channel.mention(tag)}*{first}*"]
    if why:
        lines.append(f"*Why they fit:* {why}")
    lines.append(f"*What they did:* {did}")
    if quote and (quoted := _quote(quote)):
        lines.append(quoted)
    buttons = []
    if person and (link := rb2b_slack._profile(person)):
        buttons.append(rb2b_slack._button("Open LinkedIn", link, "profile"))
    buttons.append(rb2b_slack._button("Open in Tin", url, "lead"))
    return {
        "text": rb2b_slack._cut(first, 300),
        "blocks": [
            rb2b_slack._section("\n".join(lines)),
            {"type": "actions", "elements": buttons},
        ],
    }


def lead_message(person: dict, *, tag: str | None, did: str, reply: str = "", url: str) -> dict:
    """The new lead post: who and how well they fit, why, what they did, and their reply."""

    return _body(
        f"{_who(person)} · {fit_words(rb2b_slack._fit(person))}",
        tag=tag,
        why=why_they_fit(person),
        did=did,
        quote=reply,
        person=person,
        url=url,
    )


# What both messages read.


def _url(settings: Any, project_id: UUID, person: dict | None) -> str:
    from tin_lite.product_urls import dashboard_url

    link = f"{dashboard_url(settings)}/leads?project={project_id}"
    return f"{link}&person={person['id']}" if person else link


async def _since(db, project_id: UUID) -> datetime:
    return await db.pool.fetchval(
        "SELECT updated_at FROM main_channels WHERE project_id = $1", project_id
    )


async def _tag(conn, project_id: UUID, sender: str | None, fallback: str | None):
    """(Slack user, whether that is the sender): the sender's when the visitor alerts know it,
    else the main channel's own tag."""

    if sender:
        user = await conn.fetchval(
            """SELECT alert_slack_user_id FROM rb2b_hooks
               WHERE project_id = $1 AND alert_member = $2""",
            project_id,
            sender,
        )
        if user:
            return user, True
    return fallback, False


async def _sender(conn, project_id: UUID, record_id: UUID) -> str | None:
    """Whose request or campaign the person came through, the newest first."""

    return await conn.fetchval(
        """SELECT member FROM (
               SELECT q.member, q.sent_at AS at FROM linkedin_requests q
               JOIN records r ON r.id = q.record_id
               WHERE q.project_id = $1 AND q.sent_at IS NOT NULL
                 AND COALESCE(r.merged_into, r.id) = $2
               UNION ALL
               SELECT k.sender, e.enrolled_at FROM campaign_enrollments e
               JOIN campaigns k ON k.id = e.campaign_id
               WHERE e.project_id = $1 AND e.record_id = $2) came
           ORDER BY at DESC LIMIT 1""",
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


# New leads.


async def _candidates(conn, project_id: UUID, now: datetime) -> dict[UUID, list[Event]]:
    """People with something new on their timeline and no lead post yet, with everything they
    did in the last SIGNAL_DAYS. Someone a member or Tin closed, a customer, and someone who
    already uses the product are left out."""

    kinds = [*SIGNAL_OF, "replied"]
    rows = await conn.fetch(
        """WITH new AS (
               SELECT DISTINCT COALESCE(r.merged_into, r.id) AS person
               FROM record_events e JOIN records r ON r.id = e.record_id
               WHERE e.project_id = $1 AND e.kind = ANY($2::text[]) AND e.recorded_at > $3),
           wanted AS (
               SELECT n.person FROM new n JOIN records p ON p.id = n.person
               WHERE p.lead_status <> 'closed'
                 AND NOT EXISTS (
                     SELECT 1 FROM record_values v WHERE v.record_id = n.person
                       AND ((v.field = 'customer' AND v.value_text = 'yes')
                            OR (v.field = 'web_tier' AND v.value_text = 'user')))
                 AND NOT EXISTS (
                     SELECT 1 FROM records m JOIN rb2b_slack_posts s
                       ON s.project_id = $1 AND s.post_key = 'lead:' || m.id::text
                     WHERE m.project_id = $1 AND COALESCE(m.merged_into, m.id) = n.person
                       AND s.status <> 'failed'))
           SELECT w.person, e.kind, e.detail, e.recorded_at, e.occurred_at,
               COALESCE(e.detail->>'member',
                        CASE WHEN e.kind IN ('viewed', 'new_connection')
                             THEN split_part(e.event_key, ':', 3) END,
                        u.started_by_clerk_user_id) AS member
           FROM wanted w
           JOIN records m ON m.project_id = $1 AND COALESCE(m.merged_into, m.id) = w.person
           JOIN record_events e ON e.record_id = m.id AND e.kind = ANY($2::text[])
           LEFT JOIN workflow_runs u ON u.id = e.run_id
           WHERE COALESCE(e.occurred_at, e.recorded_at) > $4""",
        project_id,
        kinds,
        now - RECENT,
        now - timedelta(days=SIGNAL_DAYS),
    )
    found: dict[UUID, list[Event]] = {}
    for row in rows:
        detail = row["detail"]
        detail = json.loads(detail) if isinstance(detail, str) else dict(detail or {})
        found.setdefault(row["person"], []).append(
            Event(
                kind=row["kind"],
                at=row["occurred_at"] or _posted_at(detail) or row["recorded_at"],
                recorded=row["recorded_at"],
                detail=detail,
                member=row["member"],
            )
        )
    return found


def _posted_at(detail: dict) -> datetime | None:
    """LinkedIn doesn't date a reaction, so it counts from the day of its post: a first read of
    old posts is history."""

    try:
        at = datetime.fromisoformat(str(detail.get("posted_at") or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=UTC)


async def post_leads(
    runtime: Any,
    settings: Any,
    *,
    now: datetime | None = None,
    profiles: Any = linkedin_accepts._CLERK,
) -> int:
    """Post everyone who just became a lead, in each project with the message on. Returns how
    many were posted."""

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
    since = await _since(db, project_id)
    async with db.pool.acquire() as conn:
        candidates = await _candidates(conn, project_id, now)
        chosen = []
        for person_id, events in candidates.items():
            # Whether anything is news doesn't depend on the fit: read the person only then.
            if lead_moment(WARM_FIT, events, since=since, now=now) is None:
                continue
            found = await records.people(conn, project_id, only=person_id)
            if not found:
                continue
            fit = rb2b_slack._fit(found[0])
            if moment := lead_moment(fit, events, since=since, now=now):
                chosen.append((moment, found[0], events))
        if not chosen:
            return 0
        site = await records.project_site(conn, project_id)
        zone = linkedin_accepts._zone(await requests.founder_timezone(conn, project_id))
    not_leads = (await _config(runtime, project_id))["not_leads"]
    chosen.sort(key=lambda item: item[0].at)
    if profiles is linkedin_accepts._CLERK:
        profiles = linkedin_accepts._profiles(settings)
    posted = 0
    for moment, person, events in chosen:
        if posted >= POSTS_PER_PASS:
            break
        if _own(
            person["identifiers"].get("email"),
            rb2b_slack._field(person, "company"),
            site,
            not_leads,
        ):
            continue
        async with db.pool.acquire() as conn:
            sender = moment.member if moment.kind in ("replied", "accepted") else None
            sender = sender or await _sender(conn, project_id, person["id"])
            tag, is_sender = await _tag(conn, project_id, sender, where.tag)
            reply = ""
            if moment.kind == "replied":
                lead = await campaigns.of_lead(conn, project_id, person["id"])
                reply = (lead or {}).get("reply_body") or ""
        names = await linkedin_accepts._names(
            profiles, {event.member for event in events if event.member}
        )

        def whose(member, me=sender if is_sender else None, names=names) -> str:
            if member and member == me:
                return "your"
            return f"{_line(names.get(member) or 'a teammate', 60)}'s"

        outcome = await main_channel.post(
            runtime,
            settings,
            project_id=project_id,
            kind=main_channel.NEW_LEAD,
            key=f"lead:{person['id']}",
            body=lead_message(
                person,
                tag=tag,
                did=did_words(person, events, moment, whose=whose, zone=zone, now=now),
                reply=reply,
                url=_url(settings, project_id, person),
            ),
        )
        posted += outcome == "sent"
    return posted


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
        f"{_who(person, asked.company)} {SAID[asked.kind]} · {fit_words(fit)}",
        tag=tag,
        why=why_they_fit(person),
        did=did,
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
    if asked.at <= max(await _since(db, project_id), now - RECENT):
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
    query = await _posthog(runtime, project_id, now)
    if query is None:
        return 0
    config = await _config(runtime, project_id)
    events = [event for event in config["conversion_events"] if asked_kind(event)]
    if not events:
        return 0
    since = max(await _since(db, project_id), now - RECENT)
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
