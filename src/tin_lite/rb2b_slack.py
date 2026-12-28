"""RB2B visitors in Slack: a post for each strong or good fit, and a digest of the rest.

A visitor whose fit is good (people_icp.GOOD) or strong (STRONG) gets a post of their own as
soon as their run has rated them (`rb2b_notify`, through rb2b_alerts, which says when a good
fit's visit counts and asks for a connection request). Everyone else of the day (good fits whose
visit read no page that counts, weak fits, people who aren't a fit, people Tin couldn't rate,
and company visits that got no post) goes in one digest at 18:00 in the project's time zone,
covering the day since the previous digest. A day with nobody to list posts nothing.

These posts are for Tin's managed clients. Where they go is one lookup (`destination`): the
channel Tin shares with the client in Tin's own Slack workspace, which an operator sets as the
project's notifications channel (`tin-lite notifications-channel`) or on its RB2B hook
(`tin-lite rb2b-channel`), posted through Tin's own Slack connection, the one of the project
TIN_LITE_RB2B_SLACK_PROJECT_ID names. Neither set, or no connection, nothing posts.

Slack documents no idempotency key for chat.postMessage, so each message is recorded as
`sending`, and committed, before Slack is called (`rb2b_slack_posts`). A row left `sending` may
have been posted: it becomes `unknown` and is never sent again. A refused post is recorded as
failed; it never fails the run.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any
from urllib.parse import quote
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from tin_lite import people_records as records
from tin_lite.integrations import (
    IntegrationDeliveryUnknownError,
    IntegrationError,
    IntegrationRateLimitedError,
)
from tin_lite.people_icp import GOOD, STRONG, band

logger = logging.getLogger(__name__)
DIGEST_AT = time(18, 0)
LOOP_SECONDS = 300
TEXT = 2900
# Links in a message are only ever these: a LinkedIn profile People rebuilt from the person's
# identifiers, and LinkedIn's compose link to a profile ID Tin read. Anything else is left out.
LINKEDIN = re.compile(r"https://www\.linkedin\.com/in/[A-Za-z0-9._~%-]{1,200}")
MEMBER = re.compile(r"ACo[A-Za-z0-9_-]{20,80}")
CHAT = re.compile(
    r"https://www\.linkedin\.com/messaging/compose/\?profileUrn=urn%3Ali%3Afsd_profile%3A"
    r"(ACo[A-Za-z0-9_-]{20,80})&recipient=\1"
)
SLACK_USER = re.compile(r"[UW][A-Z0-9]{1,31}")


@dataclass(frozen=True)
class Destination:
    # The project whose Slack connection posts, and where.
    slack_project_id: UUID
    channel_id: str
    channel_name: str


async def destination(db, settings, project_id: UUID) -> Destination | None:
    """Where this project's posts go: its notifications channel (`notification_channels`),
    else the channel set on its RB2B hook; None when this deployment posts nothing or no
    operator set either."""

    poster = getattr(settings, "rb2b_slack_project_id", None)
    if poster is None:
        return None
    row = await db.pool.fetchrow(
        """SELECT channel_id AS slack_channel_id, channel_name AS slack_channel_name
           FROM notification_channels WHERE project_id = $1
           UNION ALL
           SELECT slack_channel_id, slack_channel_name FROM rb2b_hooks
           WHERE project_id = $1 AND slack_channel_id IS NOT NULL
           LIMIT 1""",
        project_id,
    )
    if row is None or not row["slack_channel_id"]:
        return None
    return Destination(poster, row["slack_channel_id"], row["slack_channel_name"])


# The messages.


def _escape(text: Any) -> str:
    return str(text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _field(person: dict, key: str, part: str = "text"):
    return (person["fields"].get(key) or {}).get(part)


def _fit(person: dict) -> int | None:
    number = _field(person, "fit_score", "number")
    return int(number) if number is not None else None


def posted(fit: int | None) -> bool:
    """A strong or good fit gets a post of their own (rb2b_alerts); the rest wait for the
    digest."""

    return fit is not None and fit >= GOOD


def _profile(person: dict) -> str:
    url = person.get("profile_url") or ""
    return url if LINKEDIN.fullmatch(url) else ""


def _title(person: dict) -> str:
    """Their job title: RB2B's position, else the headline without its ' at Company' tail."""

    if position := _field(person, "position"):
        return position
    headline = _field(person, "headline") or ""
    company = _field(person, "company") or ""
    if company and headline.endswith(f" at {company}"):
        return headline[: -len(f" at {company}")]
    return headline


def chat_link(person: dict) -> str:
    """LinkedIn's compose link to this person, the one its own Message button opens, when Tin
    holds their profile ID; else their profile; else nothing."""

    member = (person.get("identifiers") or {}).get("linkedin_member") or ""
    if MEMBER.fullmatch(member):
        urn = quote(f"urn:li:fsd_profile:{member}", safe="")
        return f"https://www.linkedin.com/messaging/compose/?profileUrn={urn}&recipient={member}"
    return _profile(person)


def alert_person(person: dict) -> dict:
    """What a visitor alert says about one person, as People holds them: kept with the post, so
    the post can be drawn again and the later posts about them read the same."""

    return {
        "id": str(person["id"]),
        "name": _cut(_field(person, "name") or "Someone", 100),
        "url": _profile(person),
        "chat": chat_link(person),
        "title": _cut(_title(person), 120),
        "company": _cut(_field(person, "company") or "", 100),
    }


def _name(person: dict) -> str:
    name = _escape(person.get("name") or "Someone")
    url = person.get("url") or ""
    return f"<{url}|{name}>" if LINKEDIN.fullmatch(url) else name


def _lowered(did: str) -> str:
    """'Read the pricing page' as it reads mid-sentence: 'read the pricing page'."""

    return did[:1].lower() + did[1:] if did[:2] != did[:2].upper() else did


def hello_message(alert: dict, sent: frozenset[str] | set[str] = frozenset()) -> dict:
    """The 👋 post: who, what they did and where they came from, the company's facts, and, for
    the people in `sent` (their record IDs), that the sender's connection request went out.

    `alert` holds `kind` (person: RB2B or LinkedIn named them; company: RB2B named only their
    company), `people` (alert_person), `did` ("Read /pricing", "Viewed Jake's LinkedIn
    profile"), `source` ("from Google", "direct" or None), `facts` (or None), `company` for a
    company visit, and `sender` (the sender's first name, or None when nobody sends). A company
    visit with nobody to contact says so."""

    people, sender = alert["people"], alert.get("sender")
    did, source, facts = alert.get("did") or "", alert.get("source"), alert.get("facts")
    went = [person for person in people if sender and person["id"] in sent]
    if alert["kind"] == "company":
        company = _escape(alert.get("company") or "a company")
        first = f"👋 Someone at {company} {_escape(_lowered(did))}".rstrip()
        if source:
            first += f", {_escape(source)}"
        lines = [first]
        if facts:
            lines.append(_escape(facts))
        listed = ", ".join(
            _name(person) + (f" ({_escape(person['title'])})" if person.get("title") else "")
            for person in went
        )
        if went:
            many = "s" if len(went) != 1 else ""
            lines.append(f"✅ Connection request{many} sent from {_escape(sender)}: {listed}")
        rest = [person for person in people if person not in went]
        if rest:
            # Tin found them there and no request of the sender's has gone out to them yet.
            lines.append(
                "Contacts: "
                + ", ".join(
                    _name(person)
                    + (f" ({_escape(person['title'])})" if person.get("title") else "")
                    for person in rest
                )
            )
        if not people:
            lines.append(
                "The company fits your ICP."
                + (" Tin found nobody there who does yet." if alert.get("looked", True) else "")
            )
        text = f"👋 Someone at {alert.get('company') or 'a company'} {_lowered(did)}"
    else:
        person = people[0]
        who = [_name(person), _escape(person.get("title")), _escape(person.get("company"))]
        lines = ["👋 " + " · ".join(bit for bit in who if bit)]
        second = _escape(did)
        if source:
            second += f", {_escape(source)}" if second else _escape(source)
        if facts:
            second += f" · {_escape(facts)}" if second else _escape(facts)
        if second:
            lines.append(second)
        if went:
            lines.append(f"✅ Connection request sent from {_escape(sender)}")
        plain = [person.get("name"), person.get("title"), person.get("company")]
        text = "👋 " + " · ".join(bit for bit in plain if bit)
    return {"text": _cut(_escape(text), 300), "blocks": [_section("\n".join(lines))]}


def _shout(sender: str | None, slack_user: str | None) -> tuple[str, str]:
    """Who the post is for: a mention of their Slack user, so their phone buzzes, else their
    first name. Returns (mrkdwn, plain)."""

    if slack_user and SLACK_USER.fullmatch(slack_user):
        return f"<@{slack_user}>", f"<@{slack_user}>"
    return (f"*{_escape(sender)}*", _escape(sender)) if sender else ("", "")


def follow_message(
    person: dict, *, sender: str | None, slack_user: str | None, accepted: bool
) -> dict:
    """The 🟡 post: someone accepted the sender's request, or is already connected to the
    sender, with what Tin knows of them and the one button, to open a chat with them.

    `person` is what the alert kept (alert_person, with `did` and `on`, the day it happened)."""

    shout, plain = _shout(sender, slack_user)
    said = "accepted" if accepted else "is already connected"
    first = f"🟡 {shout}  {_name(person)} {said}" if shout else f"🟡 {_name(person)} {said}"
    did = " ".join(bit for bit in (_lowered(person.get("did") or ""), person.get("on")) if bit)
    context = [person.get("title"), person.get("company"), did]
    lines = [first]
    if context := " · ".join(_escape(bit) for bit in context if bit):
        lines.append(context)
    blocks = [_section("\n".join(lines))]
    link = person.get("chat") or person.get("url") or ""
    if CHAT.fullmatch(link) or LINKEDIN.fullmatch(link):
        blocks.append({"type": "actions", "elements": [_button("Open chat", link, "chat")]})
    name = _escape(person.get("name") or "Someone")
    text = f"🟡 {plain}  {name} {said}" if plain else f"🟡 {name} {said}"
    return {"text": _cut(text, 300), "blocks": blocks}


def _section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": _cut(text, TEXT)}}


def _button(text: str, url: str, action: str) -> dict:
    return {
        "type": "button",
        "text": {"type": "plain_text", "text": text},
        "url": url,
        "action_id": f"rb2b_{action}",
    }


# The evening digest: everyone else of the day, a line per group, each a list of names.
DIGEST_GROUPS = (
    ("good", "Good fit, no key page"),
    ("weak", "Weak fit"),
    ("out", "Not a fit"),
    (None, "Not rated"),
)


def _digest_band(person: dict) -> str | None:
    found = band(_fit(person))
    # A strong fit always gets a post; one rated so only since is good news all the same.
    return "good" if found == "strong" else found


def digest_message(
    people: list[dict], *, people_url: str, project_name: str = "", companies: list[dict] = ()
) -> dict | None:
    """The day's other visitors in one message: a line per group that has anyone, in the order
    of DIGEST_GROUPS, each a list of names linked to their LinkedIn profile, and last the
    companies a visit was matched to that didn't get a post of their own. None for none.

    A group too long for Slack ends with how many more are in Tin."""

    if not people and not companies:
        return None
    count = len(people) + len(companies)
    said = f"{count} more visitor{'s' if count != 1 else ''} today"
    groups = []
    for wanted, label in DIGEST_GROUPS:
        group = [person for person in people if _digest_band(person) == wanted]
        if group:
            groups.append((label, [_digest_name(person) for person in group]))
    names = list(dict.fromkeys(_cut(c.get("name") or "A company", 80) for c in companies))
    if names:
        groups.append(("Company only", [(_escape(name), name) for name in names]))
    budget = (TEXT - len(said) - 20) // max(1, len(groups))
    lines = [_group_line(label, names, budget) for label, names in groups]
    plain = [f"{label}: " + ", ".join(name for _, name in names) for label, names in groups]
    blocks = [
        _section("\n".join([f"🌙 *{said}*", *(line for line in lines)])),
        {"type": "actions", "elements": [_button("See them in Tin", people_url, "people")]},
    ]
    return {"text": _cut(_escape("\n".join([said, *plain])), TEXT), "blocks": blocks}


def _digest_name(person: dict) -> tuple[str, str]:
    """A person's name for the digest: (mrkdwn linked to their profile, plain)."""

    name = _cut(_field(person, "name") or "Someone", 60)
    link = _profile(person)
    return (f"<{link}|{_escape(name)}>" if link else _escape(name)), name


def _group_line(label: str, names: list[tuple[str, str]], budget: int, more_url: str = "") -> str:
    line, shown = f"{label}: ", 0
    for index, (text, _) in enumerate(names):
        more = len(names) - index
        piece = (", " if shown else "") + text
        if shown and len(line) + len(piece) + len(f", and {more} more in Tin") > budget:
            rest = f"{more} more in Tin"
            return f"{line}, and <{more_url}|{rest}>" if more_url else f"{line}, and {rest}"
        line += piece
        shown += 1
    return line


# Sending, recorded before Slack is called.


async def send(
    db,
    slack,
    *,
    project_id: UUID,
    key: str,
    place: Destination,
    body: dict,
    alert: dict | None = None,
    shown: list[UUID] = (),
) -> str:
    """Post one message once. Returns its outcome: sent, failed, unknown, or `already` when this
    key was recorded before. A post Slack definitely didn't take (`failed`: rate-limited,
    refused) is tried again for RETRY_HOURS; one that may be in the channel never is. A 👋
    post keeps its parts (`alert`) and whom it already says a request went to (`shown`), so
    rb2b_alerts can draw it again as more requests go out."""

    post_id = uuid4()
    recorded = await db.pool.fetchval(
        """INSERT INTO rb2b_slack_posts (id, project_id, post_key, channel_id, status, alert,
               alert_shown)
           VALUES ($1, $2, $3, $4, 'sending', $6::jsonb, $7::uuid[])
           ON CONFLICT (project_id, post_key) DO UPDATE SET status = 'sending',
               channel_id = EXCLUDED.channel_id, error_code = NULL, error_message = NULL,
               settled_at = NULL, alert = EXCLUDED.alert, alert_shown = EXCLUDED.alert_shown
           WHERE rb2b_slack_posts.status = 'failed'
             AND rb2b_slack_posts.created_at > now() - make_interval(hours => $5)
           RETURNING id""",
        post_id,
        project_id,
        key,
        place.channel_id,
        RETRY_HOURS,
        json.dumps(alert) if alert is not None else None,
        list(shown),
    )
    if recorded is None:
        return "already"
    post_id = recorded
    status, ts, code, message = "sent", None, None, None
    try:
        ts = await slack.post(
            place.slack_project_id,
            channel_id=place.channel_id,
            text=body["text"],
            blocks=body["blocks"],
        )
    except IntegrationRateLimitedError:
        status, code, message = "failed", "rate_limited", "Slack asked Tin to wait"
    except IntegrationDeliveryUnknownError:
        status, code = "unknown", "outcome_unknown"
        message = "Slack did not confirm the post, so it may or may not be in the channel"
    except IntegrationError as exc:
        # Refused, or never sent (no connection, a channel Slack won't take): nothing posted.
        status, code, message = "failed", "not_sent", str(exc)
    except Exception:  # noqa: BLE001 - an unexpected error after recording may follow a send
        logger.warning("An RB2B Slack post ended without a known outcome.")
        status, code = "unknown", "outcome_unknown"
        message = "Tin could not tell whether Slack showed the post"
    await db.pool.execute(
        """UPDATE rb2b_slack_posts SET status = $2, message_ts = $3, error_code = $4,
               error_message = $5, settled_at = now()
           WHERE id = $1 AND status = 'sending'""",
        post_id,
        status,
        ts,
        code,
        (message or None) and message[:300],
    )
    return status


# How long a post Slack refused is tried again (each digest pass, each visitor run retry).
RETRY_HOURS = 6
# Tries of a run's own message, the first included: within its step's three attempts, and the
# last never raises, so a Slack refusal never fails the run.
POST_TRIES = 3


def retry_refused(outcome: str) -> None:
    """Ask Temporal to run the posting step again when Slack refused the post, unless this is
    the step's last try."""

    from temporalio import activity
    from temporalio.exceptions import ApplicationError

    if outcome == "failed" and activity.in_activity() and activity.info().attempt < POST_TRIES:
        raise ApplicationError("Slack didn't take the post; trying again shortly.")


async def recover(db, *, older_than_seconds: int = 600) -> None:
    """Posts left `sending` by a crash may be in the channel: never sent again, now unknown."""

    await db.pool.execute(
        """UPDATE rb2b_slack_posts SET status = 'unknown', error_code = 'outcome_unknown',
               error_message = 'Tin stopped while posting, so it may or may not be in the channel',
               settled_at = now()
           WHERE status = 'sending' AND created_at < now() - make_interval(secs => $1)""",
        older_than_seconds,
    )


# The digest.


def digest_window(now: datetime, zone: ZoneInfo) -> tuple[str, datetime, datetime] | None:
    """The local date and [start, end) of the digest due now, or None before 18:00 local."""

    local = now.astimezone(zone)
    if local.time() < DIGEST_AT:
        return None
    end = datetime.combine(local.date(), DIGEST_AT, tzinfo=zone)
    return local.date().isoformat(), end - timedelta(days=1), end


async def digest_people(conn, project_id: UUID, start: datetime, end: datetime) -> list[dict]:
    """RB2B visitors Tin recorded in [start, end) whose current fit isn't good or strong, and
    good fits Tin never posted (their visit read no page that counts). By when Tin recorded the
    visit, not when it happened: a visit is read about ten minutes after it, so one just before
    18:00 lands in the next digest rather than none. Where visits get no post of their own
    (main_channel.folds_visits), everyone is listed but those a post already named in it."""

    from tin_lite import main_channel

    folded = await main_channel.folds_visits(conn, project_id)
    rows = await conn.fetch(
        """SELECT COALESCE(r.merged_into, r.id) AS id,
               max(COALESCE(e.occurred_at, e.recorded_at)) AS seen
           FROM record_events e JOIN records r ON r.id = e.record_id
           WHERE e.project_id = $1 AND e.kind = 'visited' AND e.detail->>'source' = 'rb2b'
             AND e.recorded_at >= $2 AND e.recorded_at < $3
           GROUP BY 1 ORDER BY 2""",
        project_id,
        start,
        end,
    )
    people = []
    for row in rows:
        found = await records.people(conn, project_id, only=row["id"])
        if not found:
            continue
        if folded:
            if not await _alerted(conn, project_id, row["id"], since=start):
                people.append(found[0])
            continue
        fit = _fit(found[0])
        if not posted(fit) or (fit < STRONG and not await _alerted(conn, project_id, row["id"])):
            people.append(found[0])
    return people


async def _alerted(conn, project_id: UUID, person_id: UUID, *, since=None) -> bool:
    """Whether an alert named this person, or, with `since`, whether its post went out then."""

    if since is not None:
        return await conn.fetchval(
            """SELECT EXISTS (SELECT 1 FROM rb2b_alerts a JOIN records m ON m.id = a.record_id
                              JOIN rb2b_slack_posts p ON p.project_id = a.project_id
                                AND p.post_key = a.post_key
                              WHERE a.project_id = $1 AND COALESCE(m.merged_into, m.id) = $2
                                AND p.status <> 'failed' AND p.created_at >= $3)""",
            project_id,
            person_id,
            since,
        )
    return await conn.fetchval(
        """SELECT EXISTS (SELECT 1 FROM rb2b_alerts a JOIN records m ON m.id = a.record_id
                          WHERE a.project_id = $1 AND COALESCE(m.merged_into, m.id) = $2)""",
        project_id,
        person_id,
    )


async def digest_companies(conn, project_id: UUID, start: datetime, end: datetime) -> list[dict]:
    """Company-only visits received in [start, end) that didn't get a post of their own."""

    rows = await conn.fetch(
        """SELECT v.company, v.payload FROM rb2b_visits v
           WHERE v.project_id = $1 AND v.kind = 'company' AND v.received_at >= $2
             AND v.received_at < $3
             AND NOT EXISTS (SELECT 1 FROM rb2b_slack_posts p
                             WHERE p.project_id = v.project_id
                               AND p.post_key = 'company:' || v.run_id::text
                               AND p.status <> 'failed')
           ORDER BY v.received_at""",
        project_id,
        start,
        end,
    )
    found = []
    for row in rows:
        company = row["company"]
        company = json.loads(company) if isinstance(company, str) else dict(company or {})
        if not company.get("name"):
            payload = row["payload"]
            payload = json.loads(payload) if isinstance(payload, str) else dict(payload or {})
            company["name"] = payload.get("Company Name")
        found.append(company)
    return found


async def post_digests(runtime: Any, settings: Any, *, now: datetime | None = None) -> int:
    """Post every digest that is due. Returns how many were posted. A project with a daily
    post lists the day's visitors there instead (notifications_daily.py)."""

    from tin_lite.product_urls import dashboard_url

    db = runtime.database
    now = now or datetime.now(UTC)
    await recover(db)
    hooks = await db.pool.fetch(
        """SELECT h.project_id, p.name, p.timezone FROM rb2b_hooks h
           JOIN projects p ON p.id = h.project_id
           WHERE h.slack_channel_id IS NOT NULL
             AND NOT EXISTS (SELECT 1 FROM notification_channels n
                             WHERE n.project_id = h.project_id AND n.daily_post)"""
    )
    posted = 0
    for hook in hooks:
        try:
            zone = ZoneInfo(hook["timezone"] or "UTC")
        except Exception:  # noqa: BLE001 - an unknown zone reads as UTC
            zone = ZoneInfo("UTC")
        window = digest_window(now, zone)
        if window is None:
            continue
        day, start, end = window
        key = f"digest:{day}"
        if await db.pool.fetchval(
            """SELECT 1 FROM rb2b_slack_posts WHERE project_id = $1 AND post_key = $2
                 AND NOT (status = 'failed'
                          AND created_at > now() - make_interval(hours => $3))""",
            hook["project_id"],
            key,
            RETRY_HOURS,
        ):
            continue
        place = await destination(db, settings, hook["project_id"])
        async with db.pool.acquire() as conn:
            people = await digest_people(conn, hook["project_id"], start, end)
            companies = await digest_companies(conn, hook["project_id"], start, end)
        body = digest_message(
            people,
            companies=companies,
            people_url=f"{dashboard_url(settings)}/leads?project={hook['project_id']}",
        )
        if body is None or place is None:
            continue
        if (
            await send(
                db,
                runtime.integrations.slack,
                project_id=hook["project_id"],
                key=key,
                place=place,
                body=body,
            )
            == "sent"
        ):
            posted += 1
    return posted


async def digest_loop(runtime: Any, settings: Any) -> None:
    from tin_lite import rb2b_alerts

    while True:
        try:
            await post_digests(runtime, settings)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one bad pass never stops the next
            logger.exception("RB2B digests could not be posted this time.")
        # The alerts' follow-ups (a request went out, someone is already connected), the quick
        # reads of who accepted and the posts about each accept ride on the same pass, each on
        # its own so one that breaks never stops the others. A read that keeps failing reaches
        # Tin's ops channel (ops_watch.accept_reads).
        from tin_lite import linkedin_accepts, main_channel_leads, notifications_daily

        for step, failed in (
            (rb2b_alerts.follow_up, "RB2B alert follow-ups could not run this time."),
            (rb2b_alerts.read_recent, "Who accepted could not be read this time."),
            (
                linkedin_accepts.post_accepted,
                "Accepted connection requests could not be posted this time.",
            ),
            (linkedin_accepts.follow_posts, "Accepted posts could not be followed this time."),
            (notifications_daily.post_daily, "The daily posts could not be posted this time."),
            (main_channel_leads.post_leads, "New leads could not be posted this time."),
            (main_channel_leads.post_asked, "Booked calls could not be posted this time."),
        ):
            try:
                await step(runtime, settings)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad pass never stops the next
                logger.exception(failed)
        await asyncio.sleep(LOOP_SECONDS)
