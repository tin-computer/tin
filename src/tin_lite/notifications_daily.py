"""One daily post in a managed client's notifications channel.

Every day at 9:00 in the project's time zone (daily_clock), one message says what happened since
9:00 the day before: how many connection requests went out, who wrote back, who accepted and
what follows for them, who else visited the site and what they read, which blog posts went
live, how each LinkedIn campaign stands so far and what to know about the sending. A day on
which nothing happened posts nothing.

It is off until an operator turns it on (`tin-lite notifications-channel <project> <channel>
--daily-post on`). While it is on, four posts stop for that project, because this one carries
them: the post per accepted request (linkedin_accepts.post_accepted), the evening visitor
digest (rb2b_slack.post_digests), the campaigns run's own summary
(db.enqueue_summary_posts) and the note about a blog post that is already merged
(`hold_blog_post`). A strong or good fit's visit still gets its own post at once
(rb2b_alerts): that post also asks for the connection request and is edited later. With the main
channel's `new_lead` on too, it doesn't: the visit is listed here (main_channel.folds_visits).

Replies and accepts are listed by when Tin read them, so one that Tin read late is in the next
post rather than in none. Nobody is tagged here.

Tin's first message after an accept waits until the weekday after the post that names the
person (campaigns.next_step reads the same clock), so the sender can write first. The post
quotes that message; one the sender writes to them by hand stops it.

Sent through rb2b_slack.send, so it is recorded before Slack is called and never sent twice.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import quote
from uuid import UUID

from tin_lite import (
    campaign_run,
    campaigns,
    daily_clock,
    linkedin_accepts,
    outreach_numbers,
    rb2b_alerts,
    rb2b_slack,
    run_summaries,
    visit_engagement,
)
from tin_lite import people_records as records

logger = logging.getLogger(__name__)

# Lines of a section before "and N more in Tin".
LISTED = 12
# Visitors with at least this fit are named; the rest are counted.
NAMED_FIT = 50
REPLY = 160
# A company's page on LinkedIn, or its site: the only links a company gets, since RB2B names them.
COMPANY_PAGE = re.compile(r"https://www\.linkedin\.com/company/([^\s<>|/?#]{1,200})/?")
SITE = re.compile(r"(?:[a-z0-9-]{1,63}\.){1,5}[a-z]{2,24}")
# A campaign's name in the table, which wraps.
CAMPAIGN = 200
# A reply Tin first read now but written longer ago than this is history: a first read of an
# inbox lists nothing.
FRESH = timedelta(days=7)
# The last day found with nothing in it, by project. A day is over when it is read, so it isn't
# read again every five minutes until midnight.
_QUIET: dict[UUID, str] = {}


# The words.


def _fit(score: float | int | None) -> str:
    return f"fit {int(score)}" if score is not None else "not scored"


def _person(person: dict) -> str:
    """'Dana Reyes, Head of Analytics (Northwind Health) · fit 78', from a People record."""

    said = rb2b_slack._name(rb2b_slack.alert_person(person))
    if title := rb2b_slack._title(person):
        said += f", {rb2b_slack._escape(rb2b_slack._cut(title, 80))}"
    if company := rb2b_slack._field(person, "company"):
        said += f" ({rb2b_slack._escape(rb2b_slack._cut(company, 80))})"
    return f"{said} · {_fit(rb2b_slack._fit(person))}"


def _who(group: list[dict], accepted: list[dict]) -> str:
    """Who a what-follows line is about: 'All 8', or their first names, in full for a first name
    another of them or a sender has too."""

    if len(group) == len(accepted) > 1:
        return f"All {len(accepted)}"

    def name(post: dict) -> str:
        # Without the letters after it, which would read as someone else in a list.
        plain = (post["person"].get("name") or "").split(",")[0]
        return " ".join(plain.split()) or "Someone"

    firsts = Counter(name(post).split()[0].lower() for post in accepted)
    firsts.update({(post.get("sender") or "").lower() for post in accepted})
    said = []
    for post in group:
        full = name(post)
        first = full.split()[0]
        said.append(first if firsts[first.lower()] == 1 else rb2b_slack._cut(full, 60))
    return ", ".join(rb2b_slack._escape(one) for one in said)


def _accepted_lines(accepted: list[dict], leads_url: str) -> list[str]:
    """A bullet per sender with the people who accepted them, then a bullet per thing that
    follows, in the accepted post's own words (linkedin_accepts.facts)."""

    senders: dict[str, list[tuple[str, str]]] = {}
    for post in accepted:
        person = post["person"]
        about = [rb2b_slack._escape(person.get("company") or ""), _fit(post.get("score"))]
        name = f"{rb2b_slack._name(person)} ({', '.join(bit for bit in about if bit)})"
        senders.setdefault(post.get("sender") or "A teammate", []).append((name, name))
    lines = [
        rb2b_slack._group_line(
            f"• {rb2b_slack._escape(sender)}", names, rb2b_slack.TEXT - 400, more_url=leads_url
        )
        for sender, names in senders.items()
    ]
    follows: dict[tuple[str, str], list[dict]] = {}
    for post in accepted:
        if post.get("next"):
            follows.setdefault((post["next"], post.get("saved") or ""), []).append(post)
    for (line, saved), group in follows.items():
        said = f"• {_who(group, accepted)}: {rb2b_slack._escape(line)}"
        if words := _words(group, saved):
            said += f"\n{linkedin_accepts.quoted(words)}"
        lines.append(said)
    return lines


def _words(group: list[dict], saved: str) -> str:
    """The message a group gets: as it goes to them when it reads the same for all, else as the
    campaign has it, with '[first name]' where each gets their own."""

    words = {post.get("words") or "" for post in group}
    if len(words) == 1:
        return words.pop()
    shown = {name: f"[{name.replace('_', ' ')}]" for name in campaigns.VARIABLES}
    return campaigns.fill(saved, shown)[0]


def _reply_line(reply: dict) -> str:
    line = _person(reply["person"])
    if reply.get("sender"):
        line += f" · to {rb2b_slack._escape(reply['sender'])}"
    if reply.get("campaign"):
        line += f" · {rb2b_slack._escape(reply['campaign'])}"
    if words := " ".join(str(reply.get("body") or "").replace("*", "").split()):
        line += f": “{rb2b_slack._escape(rb2b_slack._cut(words, REPLY))}”"
    if reply.get("became"):
        line += f" · {rb2b_slack._escape(rb2b_slack._cut(reply['became'], REPLY))}"
    url = reply.get("url") or ""
    return f"{line} · <{url}|Thread>" if run_summaries.URL.match(url) else line


def _blog_line(item: dict) -> str:
    title = rb2b_slack._escape(rb2b_slack._cut(item.get("title") or "A blog post", 120))
    return _link(item.get("url") or "", title)


def _contact(person: dict) -> str:
    """'Jane Doe, CFO (fit 84)', for someone Tin found at a company its line names."""

    said = rb2b_slack._name(rb2b_slack.alert_person(person))
    if title := rb2b_slack._title(person):
        said += f", {rb2b_slack._escape(rb2b_slack._cut(title, 80))}"
    return f"{said} ({_fit(rb2b_slack._fit(person))})"


def _company_lines(companies: list[dict]) -> tuple[list[str], int]:
    """(a line per company worth chasing, best first, and per one Tin didn't rate; how many other
    companies visited). A company that came twice is one, with the last thing Tin knew."""

    named: dict[str, dict] = {}
    for company in companies:
        name = rb2b_slack._cut(company.get("name") or "A company", 80)
        known = {key: value for key, value in company.items() if value not in (None, "", [])}
        named[name] = named.get(name, {}) | known | {"name": name}
    # Neither rated nor worth chasing is a verdict still missing, not a bad one.
    shown = [c for c in named.values() if c.get("worth") or not c.get("judged")]
    shown.sort(key=lambda c: (not c.get("worth"), -(c.get("level") or 0)))
    lines = []
    for company in shown:
        page, site = company.get("linkedin_page") or "", company.get("site") or ""
        if on_linkedin := COMPANY_PAGE.fullmatch(page):
            page = f"https://www.linkedin.com/company/{quote(on_linkedin[1], safe='%')}"
        else:
            page = f"https://{site}" if SITE.fullmatch(site) else ""
        level = company.get("level")
        rated = f"company fit {level} of 4" if type(level) is int else "company not rated"
        read = _read([company["page"]] if company.get("page") else [])
        line = f"Someone at {_link(page, rb2b_slack._escape(company['name']))} · {rated}"
        line += f" · {rb2b_slack._escape(read)}" if read else ""
        if contacts := company.get("contacts"):
            line += "\n    To contact: " + ", ".join(_contact(person) for person in contacts)
        lines.append(line)
    return lines, len(named) - len(shown)


def _link(url: str, text: str) -> str:
    return f"<{url}|{text}>" if url.startswith("https://") else text


def _listed(items: list[str], more_url: str = "") -> list[str]:
    more = len(items) - LISTED
    lines = [f"• {item}" for item in items[:LISTED]]
    return lines + ([f"• and {_link(more_url, f'{more} more in Tin')}"] if more > 0 else [])


def _counts(counts: dict[str, int], accepted: int, replied: int) -> str:
    """'27 requests sent (2 outside a campaign), 5 accepted, 1 replied, 4 messaged by Tin':
    only what happened."""

    sent, outside = counts.get("sent") or 0, counts.get("sent_outside_campaigns") or 0
    requests = f"{sent:,} request{'s' if sent != 1 else ''} sent"
    if outside:
        requests += f" ({outside:,} outside a campaign)"
    said = [requests] if sent else []
    for count, what in (
        (accepted, "accepted"),
        (replied, "replied"),
        (counts.get("messaged_by_tin") or 0, "messaged by Tin"),
        (counts.get("messaged_by_hand") or 0, "messaged by hand"),
    ):
        if count:
            said.append(f"{count:,} {what}")
    return ", ".join(said)


def _blocks(lines: list[str]) -> list[dict]:
    """The lines in as few sections as Slack's length allows, never cut inside a line."""

    held: list[str] = []
    blocks = []
    for line in lines:
        if held and len("\n".join([*held, line])) > rb2b_slack.TEXT:
            blocks.append(rb2b_slack._section("\n".join(held)))
            held = []
        held.append(line)
    return [*blocks, rb2b_slack._section("\n".join(held))]


def _table(rows: list[list[str]]) -> dict:
    """The campaigns as a Slack table, which keeps its columns on a phone, where monospace text
    this wide wraps."""

    def bold(text: str) -> dict:
        element = {"type": "text", "text": text, "style": {"bold": True}}
        section = {"type": "rich_text_section", "elements": [element]}
        return {"type": "rich_text", "elements": [section]}

    numbers = {"align": "right"}
    return {
        "type": "table",
        "column_settings": [{"is_wrapped": True}, *[numbers] * (len(campaign_run.TABLE) - 1)],
        "rows": [
            [bold(cell) for cell in campaign_run.TABLE],
            *([{"type": "raw_text", "text": cell} for cell in row] for row in rows),
        ],
    }


def message(
    *,
    label: str,
    counts: dict[str, int],
    replied: list[dict],
    accepted: list[dict],
    visitors: list[dict],
    companies: list[dict],
    blog: list[dict],
    campaigns: list[list[str]],
    sending: list[str],
    open_url: str,
    campaigns_url: str,
) -> dict | None:
    """The daily post, or None when nothing happened on its day. `counts` is
    outreach_numbers.period; `replied` are {person (a People record), sender, campaign, body,
    became, url}; `accepted` are linkedin_accepts.facts; `visitors` are {person, did} and
    `companies` RB2B company visits (rb2b_visits.company) with `contacts`, the People records
    of who Tin found there; `blog` are {title, url};
    `campaigns` are campaign_run.table_rows and `sending` its remarks. Those last two say how
    things stand, so on their own they are no reason to post. `open_url` is the Leads page and
    `campaigns_url` the Campaigns page."""

    did = _counts(counts, len(accepted), len(replied))
    if not (did or visitors or companies or blog):
        return None
    said = f"{label}: {did}" if did else label
    lines = [f"*{said}*"]
    if replied:
        lines += ["*Replied*", *_listed([_reply_line(reply) for reply in replied], open_url)]
    if accepted:
        lines += ["*Accepted*", *_accepted_lines(accepted, open_url)]
    # Best fit first, so whoever the list has no room for fits least.
    fitting = [v for v in visitors if (rb2b_slack._fit(v["person"]) or 0) >= NAMED_FIT]
    ranked = sorted(fitting, key=lambda visitor: -rb2b_slack._fit(visitor["person"]))
    seen = [
        _person(visitor["person"])
        + (f" · {rb2b_slack._escape(visitor['did'])}" if visitor.get("did") else "")
        for visitor in ranked
    ]
    chased, passed = _company_lines(companies)
    seen += chased
    if seen or visitors or passed:
        lines += ["*On the site*", *_listed(seen, open_url)]
    if rest := len(visitors) - len(fitting):
        who = f"{rest} other{'s' if rest != 1 else ''}"
        if not seen:
            who = f"{rest} {'people' if rest != 1 else 'person'}"
        lines.append(f"• {_link(open_url, who)} visited (fit under {NAMED_FIT} or not scored)")
    if passed:
        other = "other " if chased else ""
        who = f"{passed} {other}{'companies' if passed != 1 else 'company'}"
        lines.append(f"• {who} visited (not worth chasing)")
    if blog:
        lines += ["*Live on the blog*", *_listed([_blog_line(item) for item in blog])]
    blocks = _blocks(lines)
    if campaigns:
        heading = rb2b_slack._section(f"*{_link(campaigns_url, 'Campaigns')}*")
        blocks += [heading, _table(campaigns)]
    if sending:
        remarks = [f"• {rb2b_slack._escape(rb2b_slack._cut(line, 400))}" for line in sending]
        blocks += _blocks(["*Sending*", *remarks])
    button = rb2b_slack._button("Open in Tin", open_url, "people")
    return {
        "text": rb2b_slack._cut(said, 300),
        "blocks": [*blocks, {"type": "actions", "elements": [button]}],
    }


def _read(pages: list[str], prefixes: tuple[str, ...] | None = None) -> str:
    """'read /pricing': a buying page when they read one, else the page the visitor alerts
    would name."""

    buying = next((page for page in pages if visit_engagement.buying_page(page)), None)
    words = rb2b_alerts.page_words(buying or rb2b_alerts.shown_page(pages, prefixes))
    return f"read {words}" if words else ""


# What the day held.


async def _names(settings, profiles, members: set[str]) -> dict[str, str]:
    if not members:
        return {}
    if profiles is linkedin_accepts._CLERK:
        profiles = linkedin_accepts._profiles(settings)
    return await linkedin_accepts._names(profiles, members)


async def _accepted(conn, settings, project_id: UUID, start, end, now, profiles) -> list[dict]:
    """The requests Tin read as accepted in [start, end), as the accepted post's own facts. The
    first daily post names those that had a post of their own too: it says the whole day."""

    from tin_lite.product_urls import dashboard_url

    rows = await conn.fetch(
        linkedin_accepts._ACCEPTED  # noqa: S608 - a constant of ours, no input in it
        + """ WHERE q.project_id = $1 AND q.status = 'accepted'
                AND q.settled_at >= $2 AND q.settled_at < $3
              ORDER BY q.settled_at, q.id""",
        project_id,
        start,
        end,
    )
    names = await _names(settings, profiles, {row["member"] for row in rows})
    return [
        await linkedin_accepts.facts(
            conn, dict(row), names=names, app=dashboard_url(settings), now=now
        )
        for row in rows
    ]


async def _replied(
    conn, settings, project_id: UUID, reached, titles, start, end, profiles
) -> list[dict]:
    """Who wrote back for the first time, whatever their fit, by when Tin read it, with what
    became of it since."""

    answers: dict[UUID, dict] = {}
    for contact in reached:
        read = contact["reply_read_at"]
        if read is None or contact["replied_at"] <= start - FRESH:
            continue
        kept = answers.get(contact["person"])
        if kept is None or contact["replied_at"] < kept["replied_at"]:
            answers[contact["person"]] = contact
    today = [answer for answer in answers.values() if start <= answer["reply_read_at"] < end]
    names = await _names(settings, profiles, {answer["sender"] for answer in today})
    became = await campaign_run.outcomes(conn, [answer["person"] for answer in today])
    replied = []
    for answer in sorted(today, key=lambda answer: answer["replied_at"]):
        if found := await records.people(conn, project_id, only=answer["person"]):
            replied.append(
                {
                    "person": found[0],
                    "sender": names.get(answer["sender"]) or "",
                    "campaign": titles.get(answer["campaign_id"]) or "",
                    "body": answer["reply"],
                    "became": became.get(answer["person"]) or "",
                    "url": answer["reply_url"],
                }
            )
    return replied


async def _campaigns(conn, settings, listed, reached, now, profiles) -> list[list[str]]:
    """Each campaign that reached anyone so far, in the campaigns run's own table over every
    sender's requests. With more than one sender, a campaign says whose it is, unless its name
    already does."""

    used = {contact["campaign_id"] for contact in reached}
    listed = [campaign for campaign in listed if campaign["id"] in used]
    senders = {contact["sender"] for contact in reached}
    if len(senders) > 1:
        names = await _names(settings, profiles, senders)
        listed = [c | {"name": _whose(c["name"], names.get(c["sender"]))} for c in listed]
    if not reached:
        return []
    rows = campaign_run.table_rows(listed, reached, now)
    return [[rb2b_slack._cut(cell, CAMPAIGN) for cell in row] for row in rows]


def _whose(campaign: str, sender: str | None) -> str:
    """'Heads of talent (Maya)', and 'Maya: talent leaders' as it is."""

    if not sender or re.search(rf"\b{re.escape(sender)}\b", campaign, re.IGNORECASE):
        return campaign
    return f"{campaign} ({sender})"


async def _sending(conn, settings, project_id: UUID, day: str, zone, profiles) -> list[str]:
    """What the day's campaigns runs had to say about the sending: a slow week, a refusal, an
    inbox Tin couldn't read. A slow week the last daily post already covered, in the same words,
    isn't said again; the others are, since each is about that day."""

    senders, said = await _remarks(
        conn, project_id, *daily_clock.covers(date.fromisoformat(day), zone)
    )
    if any(text.startswith(campaign_run.SLOW) for _, text in said):
        last = await conn.fetchval(
            """SELECT max(post_key) FROM rb2b_slack_posts
               WHERE project_id = $1 AND post_key LIKE 'daily:%' AND post_key < $2
                 AND status IN ('sent', 'unknown')""",
            project_id,
            f"daily:{day}",
        )
        if last:
            covered = daily_clock.covers(date.fromisoformat(last.removeprefix("daily:")), zone)
            _, before = await _remarks(conn, project_id, *covered)
            said = [
                item
                for item in said
                if item not in before or not item[1].startswith(campaign_run.SLOW)
            ]
    if senders < 2:
        return [text for _, text in said]
    names = await _names(settings, profiles, {sender for sender, _ in said})
    return [f"{names[who]}: {text}" if names.get(who) else text for who, text in said]


async def _remarks(conn, project_id: UUID, start, end) -> tuple[int, list[tuple[str, str]]]:
    """(how many senders' campaigns ran in [start, end), each remark as (sender, text)), from
    the summary the last run of each sender kept."""

    rows = await conn.fetch(
        """SELECT DISTINCT ON (1) COALESCE(NULLIF(input->>'account', ''),
                                           started_by_clerk_user_id) AS sender, run_summary
           FROM workflow_runs
           WHERE project_id = $1 AND executor = $2 AND status = 'succeeded'
             AND finished_at >= $3 AND finished_at < $4
           ORDER BY 1, finished_at DESC""",
        project_id,
        campaign_run.KEY,
        start,
        end,
    )
    said = []
    for row in rows:
        kept = row["run_summary"]
        kept = json.loads(kept) if isinstance(kept, str) else kept or {}
        said += [
            (row["sender"], item["text"])
            for section in kept.get("sections") or []
            if section["heading"] == campaign_run.SENDING
            for item in section["items"]
        ]
    return len(rows), said


async def _visitors(conn, project_id: UUID, prefixes, start, end) -> list[dict]:
    """Who visited, as the evening digest lists them, with the page that says most."""

    people = await rb2b_slack.digest_people(conn, project_id, start, end)
    pages: dict[UUID, list[str]] = {}
    for row in await conn.fetch(
        """SELECT COALESCE(r.merged_into, r.id) AS person, e.detail
           FROM record_events e JOIN records r ON r.id = e.record_id
           WHERE e.project_id = $1 AND e.kind = 'visited' AND e.detail->>'source' = 'rb2b'
             AND e.recorded_at >= $2 AND e.recorded_at < $3
             AND COALESCE(r.merged_into, r.id) = ANY($4::uuid[])
           ORDER BY e.recorded_at DESC""",
        project_id,
        start,
        end,
        [person["id"] for person in people],
    ):
        detail = row["detail"]
        detail = json.loads(detail) if isinstance(detail, str) else dict(detail or {})
        pages.setdefault(row["person"], []).extend(
            page["path"] for page in records.visit_pages(detail)
        )
    return [
        {"person": person, "did": _read(pages.get(person["id"], []), prefixes)} for person in people
    ]


async def _companies(conn, project_id: UUID, start, end) -> list[dict]:
    """The companies RB2B matched to a visit without naming anyone, each with whom Tin found
    there (rb2b_company): the open leads whose fit is good enough to name, best first."""

    companies = await rb2b_slack.digest_companies(conn, project_id, start, end)
    for company in companies:
        found = {}
        for person in company.get("people") or []:
            record = await records.current(conn, project_id, UUID(person))
            if record and (kept := await records.people(conn, project_id, only=record)):
                found[record] = kept[0]
        company["contacts"] = sorted(
            (
                person
                for person in found.values()
                if person["lead"]["status"] == "open"
                and (rb2b_slack._fit(person) or 0) >= NAMED_FIT
            ),
            key=lambda person: -rb2b_slack._fit(person),
        )
    return companies


async def post_daily(
    runtime: Any,
    settings: Any,
    *,
    now: datetime | None = None,
    profiles: Any = linkedin_accepts._CLERK,
) -> int:
    """Post every daily post that is due. Returns how many were posted."""

    db = runtime.database
    if getattr(settings, "rb2b_slack_project_id", None) is None:
        return 0
    now = now or datetime.now(UTC)
    posted = 0
    for project in await db.pool.fetch(
        """SELECT n.project_id, p.timezone FROM notification_channels n
           JOIN projects p ON p.id = n.project_id WHERE n.daily_post"""
    ):
        try:
            outcome = await _post(runtime, settings, project, now, profiles)
        except Exception:  # noqa: BLE001 - one project never stops the next
            logger.exception("A project's daily post could not be posted this time.")
            continue
        posted += outcome == "sent"
    return posted


async def _post(runtime, settings, project, now: datetime, profiles) -> str | None:
    from tin_lite.product_urls import dashboard_url

    db, project_id = runtime.database, project["project_id"]
    zone = daily_clock.zone(project["timezone"])
    window = daily_clock.window(now, zone)
    if window is None:
        return None
    day, start, end = window
    if _QUIET.get(project_id) == day:
        return None
    key = f"daily:{day}"
    if await db.pool.fetchval(
        """SELECT 1 FROM rb2b_slack_posts WHERE project_id = $1 AND post_key = $2
             AND NOT (status = 'failed'
                      AND created_at > now() - make_interval(hours => $3))""",
        project_id,
        key,
        rb2b_slack.RETRY_HOURS,
    ):
        return "already"
    place = await rb2b_slack.destination(db, settings, project_id)
    if place is None:
        return None
    alerts = await rb2b_alerts.settings_of(db, project_id)
    async with db.pool.acquire() as conn:
        reached = await outreach_numbers.contacts(conn, project_id)
        written = await outreach_numbers.messages(conn, project_id, start, end)
        # Oldest first, as the campaigns run lists them.
        listed = (await campaigns.listed(conn, project_id))[::-1]
        titles = {c["id"]: c["name"] for c in listed}
        body = message(
            label=daily_clock.label(start),
            counts=outreach_numbers.period(reached, written, start, end),
            replied=await _replied(
                conn, settings, project_id, reached, titles, start, end, profiles
            ),
            accepted=await _accepted(conn, settings, project_id, start, end, now, profiles),
            visitors=await _visitors(conn, project_id, alerts.pages, start, end),
            companies=await _companies(conn, project_id, start, end),
            blog=[
                dict(row)
                for row in await conn.fetch(
                    """SELECT title, url FROM daily_post_items
                       WHERE project_id = $1 AND kind = 'blog'
                         AND created_at >= $2 AND created_at < $3
                       ORDER BY created_at, item_key""",
                    project_id,
                    start,
                    end,
                )
            ],
            campaigns=await _campaigns(conn, settings, listed, reached, now, profiles),
            sending=await _sending(conn, settings, project_id, day, zone, profiles),
            open_url=f"{dashboard_url(settings)}/leads?project={project_id}",
            campaigns_url=f"{dashboard_url(settings)}/campaigns?project={project_id}",
        )
    if body is None:
        _QUIET[project_id] = day
        return None
    return await rb2b_slack.send(
        db, runtime.integrations.slack, project_id=project_id, key=key, place=place, body=body
    )


# Blog posts, kept for the next daily post.


async def hold_blog_post(db, *, run_id: UUID, project_id: UUID, title: str) -> bool:
    """Keep a merged blog post for the project's next daily post, in place of its own note.
    True when it was kept: the project has a daily post and the post is already live. A post
    that still waits for a merge is not kept, so its note asks for the merge as before.

    The title links to the live page, whose address the merge recorded; without one it is plain
    text, never a link to the pull request."""

    from tin_lite import blog_publish

    if not await db.pool.fetchval(
        "SELECT 1 FROM notification_channels WHERE project_id = $1 AND daily_post", project_id
    ):
        return False
    merge = await blog_publish.merge_result(db, run_id) or {}
    if merge.get("status") != "merged":
        return False
    await db.pool.execute(
        """INSERT INTO daily_post_items (project_id, item_key, kind, title, url)
           VALUES ($1, $2, 'blog', $3, $4) ON CONFLICT DO NOTHING""",
        project_id,
        f"blog:{run_id}",
        " ".join(title.split())[:300] or "Today's blog post",
        _https(merge.get("post_url")),
    )
    return True


def _https(url: Any) -> str | None:
    fits = isinstance(url, str) and url.startswith("https://") and len(url) <= 2000
    return url if fits else None
