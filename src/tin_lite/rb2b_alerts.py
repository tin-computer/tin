"""Visitor alerts that say one action: a connection request from a chosen member's LinkedIn.

A strong or good fit Tin posts about (an RB2B visitor, someone at a company RB2B matched, or
someone who viewed the sender's profile or reacted to their post) gets a 👋 post in the
project's channel, and a connection request from the project's alert sender through the
sender's own queue (linkedin_requests): its consent, caps and sending window all apply. The
post says the request was sent only once it has gone out: it is posted at once and edited
(chat.update) when the request goes out. When the person accepts, a 🟡 post mentions the
sender's Slack user, with a button to open a chat. Someone already connected to the sender gets
the 🟡 post instead of the 👋 one. When an alert's request is accepted, linkedin_accepts posts it,
as it does every accepted request.

Who counts: a strong fit RB2B named always does. A good fit, and anyone at a company RB2B
matched without naming the visitor, counts only when the visit read a page that starts with one
of the project's `alert_pages`; with none set every page counts. A company of the right type
(rb2b_company.POSTED_LEVEL) where Tin found nobody who fits gets a post without a contact.
Everyone else waits for the evening digest (rb2b_slack). Nobody is posted twice in a project
(`rb2b_alerts`).

A project with both the daily post and `new_lead` on (main_channel.folds_visits) gets no post
for a visit: the daily post lists it. The claim and the request happen all the same.

The sender is per project, on the RB2B hook (`tin-lite rb2b-alerts`). With no sender nothing is
queued and the 👋 post says nothing about a request.

Who accepted is also read faster than the daily read, for every member of a project with a
request waiting for an answer, whatever asked (a campaign, an alert, People): Tin reads the
newest connections on their list (one page of LinkedIn's own "recently added" list) every four
hours from 9:00 to 17:00 in the founder's time zone, and anyone there Tin asked is accepted
(`read_recent`). The daily read still settles everything else (declines and withdrawals): 20
waiting requests a day, the least recently read first, so at a campaign's pace this read is the
one that catches accepts within hours. If it stops working, ops_watch says so.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from tin_lite import linkedin_requests as requests
from tin_lite import main_channel, rb2b_slack
from tin_lite import people_records as records
from tin_lite.integrations import IntegrationError

logger = logging.getLogger(__name__)

# Requests that have gone out, so a post may say they were sent.
WENT_OUT = ("sent", "accepted", "not_pending")
# A post is followed for as long as Tin reads who accepted its requests, and a little more.
FOLLOW_DAYS = requests.CHECK_DAYS + 9
# People one LinkedIn read may post: a runaway guard well above a read's usual few.
LINKEDIN_POSTS_PER_READ = 10
# A LinkedIn signal older than this is history, not news: no post.
LINKEDIN_FRESH = timedelta(days=7)
SIGNALS = ("viewed", "reacted", "commented")
# The keys of the posts about a visit; a LinkedIn signal's start with `linkedin:`.
VISIT_KEYS = ("visitor:", "company:")
# The quick read of who accepted: every four hours from 9:00 to 17:00, the founder's time.
RECENT_FROM, RECENT_TO, RECENT_EVERY = 9, 17, 4
# What sets a site's name off a page title: a bar, an en or em dash, or a hyphen.
SITE_SUFFIX = (" | ", " \u2013 ", " \u2014 ", " - ")
# A title is what the visitor's browser sent PostHog, so a visitor can write their own. One that
# reads like a link or a domain (Slack links those even escaped) or carries mrkdwn or a mention
# is never shown; the post names the page by its path instead.
UNSAFE_TITLE = re.compile(
    r"https?:|www\.|[A-Za-z0-9-]\.[A-Za-z]{2,}\b|[*_~`<>@]|&(?:lt|gt|amp);", re.IGNORECASE
)


@dataclass(frozen=True)
class Alerts:
    """A project's alert settings: the member whose LinkedIn sends, their first name and Slack
    user, and the path prefixes that make a visit count (None: every page counts)."""

    member: str | None = None
    name: str = ""
    slack_user: str | None = None
    pages: tuple[str, ...] | None = None

    @property
    def sender(self) -> str | None:
        # The posts name the sender; the operator sets the name with the member.
        return self.name if self.member and self.name else None


async def settings_of(db, project_id: UUID) -> Alerts:
    row = await db.pool.fetchrow(
        """SELECT alert_member, alert_member_name, alert_slack_user_id, alert_pages
           FROM rb2b_hooks WHERE project_id = $1""",
        project_id,
    )
    if row is None:
        return Alerts()
    return Alerts(
        member=row["alert_member"],
        name=row["alert_member_name"] or "",
        slack_user=row["alert_slack_user_id"],
        pages=tuple(row["alert_pages"]) if row["alert_pages"] is not None else None,
    )


# What counts, and the words of the post.


def _folder(path: str) -> str:
    """A path as a folder: '/Pricing' and '/pricing/' are both '/pricing/'."""

    bare = (path or "").split("?", 1)[0].split("#", 1)[0].strip().strip("/").lower()
    return f"/{bare}/" if bare else "/"


def counts(pages: list[str], prefixes: tuple[str, ...] | None) -> bool:
    """Whether a visit read a page that counts: any page under any prefix, or any page at all
    when the project set none."""

    if prefixes is None:
        return True
    folders = [_folder(prefix) for prefix in prefixes]
    return any(_folder(page).startswith(folder) for page in pages for folder in folders)


def shown_page(pages: list[str], prefixes: tuple[str, ...] | None) -> str | None:
    """The page the post names: the first that counts, else the first past the homepage."""

    if prefixes is not None:
        for page in pages:
            if counts([page], prefixes):
                return page
    for page in pages:
        if _folder(page) != "/":
            return page
    return pages[0] if pages else None


def page_words(page: str | None, titles: dict[str, str] | None = None) -> str:
    """A page in plain words: its title without the site's name when Tin holds it, else its
    path, and the homepage by name."""

    if page is None:
        return ""
    title = (titles or {}).get(page) or ""
    for mark in SITE_SUFFIX:
        head = title.rsplit(mark, 1)[0].strip() if mark in title else ""
        if head:
            title = head
            break
    if title.strip() and not UNSAFE_TITLE.search(title):
        return title.strip()
    path = page.split("?", 1)[0].rstrip("/")
    return path or "the homepage"


def source_words(channel: dict | None) -> str | None:
    """Where a visit came from, in a few words: 'from Google', 'from Google Ads', 'direct'."""

    if not isinstance(channel, dict):
        return None
    kind, label = channel.get("kind"), str(channel.get("label") or "").strip()
    if kind == "direct":
        return "direct"
    if kind == "organic":
        label = label.removesuffix(" search")
    if kind in ("organic", "ad", "ai", "social", "referral") and label:
        return f"from {label}"
    return None


def label_words(label: str | None) -> str | None:
    """The same from a company visit's channel label ('Organic search: Google', 'Direct')."""

    label = (label or "").strip()
    if not label:
        return None
    if label.lower() == "direct":
        return "direct"
    _, _, name = label.partition(": ")
    return f"from {name.strip()}" if name.strip() else None


def facts(payload: dict | None) -> str | None:
    """The company in a few words from what RB2B said: its estimated revenue, when given."""

    revenue = str((payload or {}).get("Estimate Revenue") or "").strip()
    return revenue[:60] or None


def _day(zone: str | None, now: datetime | None = None) -> str:
    try:
        tz = ZoneInfo(zone or "UTC")
    except Exception:  # noqa: BLE001 - an unknown zone reads as UTC
        tz = ZoneInfo("UTC")
    local = (now or datetime.now(UTC)).astimezone(tz)
    return f"{local:%b} {local.day}"


# Posting.


Ask = Callable[[list[UUID]], Awaitable[Any]]


async def _claim(db, project_id: UUID, key: str, people: list[dict], did: str, on: str) -> set:
    """Note each person as posted by this post, unless an earlier post named them (under any
    record they were merged into since). Returns whom this post may name: those it claimed now
    or on an earlier try."""

    async with db.pool.acquire() as conn:
        for person in people:
            await conn.execute(
                """INSERT INTO rb2b_alerts (project_id, record_id, post_key, person)
                   SELECT $1, $2, $3, $4::jsonb
                   WHERE NOT EXISTS (
                       SELECT 1 FROM rb2b_alerts a JOIN records m ON m.id = a.record_id
                       WHERE a.project_id = $1 AND COALESCE(m.merged_into, m.id) = $2
                         AND a.post_key <> $3)
                   ON CONFLICT (project_id, record_id) DO NOTHING""",
                project_id,
                UUID(person["id"]),
                key,
                json.dumps({**person, "did": did, "on": on}),
            )
        rows = await conn.fetch(
            """SELECT record_id FROM rb2b_alerts
               WHERE project_id = $1 AND post_key = $2 AND record_id = ANY($3::uuid[])""",
            project_id,
            key,
            [UUID(person["id"]) for person in people],
        )
    return {str(row["record_id"]) for row in rows}


async def post(
    db,
    slack,
    *,
    place: rb2b_slack.Destination,
    project_id: UUID,
    key: str,
    alert: dict,
    settings: Alerts,
    ask: Ask | None = None,
    on: str = "",
) -> str:
    """Post one alert: claim its people, ask the sender's requests (`ask`, which queues them),
    post 🟡 for anyone already connected to the sender and 👋 for the rest. Returns the 👋
    post's outcome (`rb2b_slack.send`), `already` when nobody is left to post, or `folded` for a
    visit the daily post lists instead. A company alert with nobody in it is posted as it is."""

    folded = key.startswith(VISIT_KEYS) and await main_channel.folds_visits(db.pool, project_id)
    if alert["kind"] == "company" and not alert["people"]:
        if folded:
            return "folded"
        body = rb2b_slack.hello_message(alert)
        return await rb2b_slack.send(
            db, slack, project_id=project_id, key=key, place=place, body=body
        )
    claimed = await _claim(db, project_id, key, alert["people"], alert.get("did") or "", on)
    people = [person for person in alert["people"] if person["id"] in claimed]
    if not people:
        return "already"
    connected: set[str] = set()
    sent: set[str] = set()
    member = settings.member
    if member:
        async with db.pool.acquire() as conn:
            for person in people:
                state = await conn.fetchval(
                    """SELECT x.state FROM record_relationships x JOIN records m
                       ON m.id = x.record_id
                       WHERE COALESCE(m.merged_into, m.id) = $1 AND x.member = $2
                       ORDER BY (x.state = 'connected') DESC LIMIT 1""",
                    UUID(person["id"]),
                    member,
                )
                if state == "connected":
                    connected.add(person["id"])
        asking = [UUID(p["id"]) for p in people if p["id"] not in connected]
        if asking and ask is not None:
            try:
                await ask(asking)
            except Exception:  # noqa: BLE001 - an alert without a request still posts
                logger.exception("An alert's connection requests could not be queued.")
        async with db.pool.acquire() as conn:
            for person in people:
                if person["id"] in connected:
                    continue
                request = await requests.latest(conn, project_id, member, UUID(person["id"]))
                if request is None or request["status"] == "accepted":
                    continue
                await conn.execute(
                    """UPDATE rb2b_alerts SET member = $3, request_id = $4
                       WHERE project_id = $1 AND record_id = $2""",
                    project_id,
                    UUID(person["id"]),
                    member,
                    request["id"],
                )
                if request["status"] in WENT_OUT:
                    sent.add(person["id"])
    if folded:
        return "folded"
    for person in people:
        if person["id"] in connected:
            body = rb2b_slack.follow_message(
                {**person, "did": alert.get("did") or "", "on": on},
                sender=settings.sender,
                slack_user=settings.slack_user,
                accepted=False,
            )
            await rb2b_slack.send(
                db,
                slack,
                project_id=project_id,
                key=f"connected:{person['id']}",
                place=place,
                body=body,
            )
    hello = [person for person in people if person["id"] not in connected]
    if not hello:
        return "already"
    parts = {**alert, "people": hello, "sender": settings.sender}
    return await rb2b_slack.send(
        db,
        slack,
        project_id=project_id,
        key=key,
        place=place,
        body=rb2b_slack.hello_message(parts, sent),
        alert=parts,
        shown=[UUID(person_id) for person_id in sorted(sent)],
    )


# LinkedIn signals: the sender's profile viewers and the people who reacted to their posts.


async def linkedin(db, settings, slack, run, *, place=None) -> int:
    """Post the strong and good fits a LinkedIn read of the alert sender's found doing
    something new: viewed their profile, or reacted to or commented on their post, in the last
    week. The post asks nobody to connect: requests to them go through a campaign. A member's
    first read is history and posts nothing. Returns how many
    were posted."""

    place = place or await rb2b_slack.destination(db, settings, run.project_id)
    alerts = await settings_of(db, run.project_id)
    member = run.started_by_clerk_user_id
    if place is None or not alerts.member or alerts.member != member:
        return 0
    async with db.pool.acquire() as conn:
        earlier = await conn.fetchval(
            """SELECT EXISTS (SELECT 1 FROM workflow_runs WHERE project_id = $1
                   AND executor = $2 AND started_by_clerk_user_id = $3 AND status = 'succeeded'
                   AND created_at < $4 AND id <> $5)""",
            run.project_id,
            run.executor,
            member,
            run.created_at,
            run.id,
        )
        if not earlier:
            return 0
        rows = await conn.fetch(
            """SELECT COALESCE(r.merged_into, r.id) AS person, e.kind, e.detail
               FROM record_events e JOIN records r ON r.id = e.record_id
               WHERE e.project_id = $1 AND e.run_id = $2 AND e.kind = ANY($3::text[])
                 AND COALESCE(e.occurred_at, e.recorded_at) > $4
               ORDER BY COALESCE(e.occurred_at, e.recorded_at) DESC""",
            run.project_id,
            run.id,
            list(SIGNALS),
            datetime.now(UTC) - LINKEDIN_FRESH,
        )
        seen: dict[UUID, tuple[dict, str, dict]] = {}
        for row in rows:
            if row["person"] in seen:
                continue
            found = await records.people(conn, run.project_id, only=row["person"])
            if not found or not rb2b_slack.posted(rb2b_slack._fit(found[0])):
                continue
            detail = row["detail"]
            detail = json.loads(detail) if isinstance(detail, str) else dict(detail or {})
            seen[row["person"]] = (found[0], row["kind"], detail)
        zone = await conn.fetchval("SELECT timezone FROM projects WHERE id = $1", run.project_id)
    chosen = sorted(seen.values(), key=lambda item: -(rb2b_slack._fit(item[0]) or 0))
    posted = 0
    for person, kind, detail in chosen[:LINKEDIN_POSTS_PER_READ]:
        outcome = await post(
            db,
            slack,
            place=place,
            project_id=run.project_id,
            key=f"linkedin:{run.id}:{person['id']}",
            alert={
                "kind": "person",
                "people": [rb2b_slack.alert_person(person)],
                "did": signal_words(kind, detail, alerts.sender),
                "source": None,
                "facts": None,
            },
            settings=alerts,
            on=_day(zone),
        )
        posted += outcome == "sent"
    return posted


def signal_words(kind: str, detail: dict, sender: str | None) -> str:
    whose = f"{sender}'s" if sender else "your"
    if kind == "viewed":
        return f"Viewed {whose} LinkedIn profile"
    post = "a company page post" if detail.get("company_page") is True else f"{whose} post"
    if kind == "commented":
        return f"Commented on {post}"
    if str(detail.get("reaction") or "").upper() == "LIKE":
        return f"Liked {post}"
    return f"Reacted to {post}"


# Following up: the request went out, someone was connected already. Accepts are
# linkedin_accepts's.


async def follow_up(runtime: Any, settings: Any) -> dict[str, int]:
    """Edit each 👋 post whose requests went out since, and post 🟡 for each alert whose
    person was found already connected when Tin went to send it. Each 🟡 post is recorded
    before Slack is called and never sent twice. An accepted request is linkedin_accepts's."""

    db, slack = runtime.database, runtime.integrations.slack
    poster = getattr(settings, "rb2b_slack_project_id", None)
    done = {"edited": 0, "connected": 0}
    if poster is None:
        return done
    since = datetime.now(UTC) - timedelta(days=FOLLOW_DAYS)
    posts = await db.pool.fetch(
        """SELECT p.id, p.project_id, p.channel_id, p.message_ts, p.alert, p.alert_shown,
               array_agg(a.record_id) AS went
           FROM rb2b_slack_posts p
           JOIN rb2b_alerts a ON a.project_id = p.project_id AND a.post_key = p.post_key
           JOIN linkedin_requests q ON q.id = a.request_id
           WHERE p.alert IS NOT NULL AND p.status = 'sent' AND p.message_ts IS NOT NULL
             AND p.created_at > $1 AND q.status = ANY($2::text[])
           GROUP BY p.id""",
        since,
        list(WENT_OUT),
    )
    for row in posts:
        went = set(row["went"])
        if went <= set(row["alert_shown"]):
            continue
        alert = row["alert"]
        alert = json.loads(alert) if isinstance(alert, str) else dict(alert)
        body = rb2b_slack.hello_message(alert, {str(record_id) for record_id in went})
        try:
            await slack.update(
                poster,
                channel_id=row["channel_id"],
                ts=row["message_ts"],
                text=body["text"],
                blocks=body["blocks"],
            )
        except IntegrationError:
            # Slack didn't take the edit: the next pass tries again.
            continue
        await db.pool.execute(
            "UPDATE rb2b_slack_posts SET alert_shown = $2::uuid[] WHERE id = $1",
            row["id"],
            sorted(went),
        )
        done["edited"] += 1
    answered = await db.pool.fetch(
        """SELECT a.project_id, a.record_id, a.member, a.person
           FROM rb2b_alerts a JOIN linkedin_requests q ON q.id = a.request_id
           WHERE q.status = 'connected' AND a.created_at > $1
             -- A visit the daily post listed instead has no post to follow.
             AND EXISTS (SELECT 1 FROM rb2b_slack_posts v WHERE v.project_id = a.project_id
                         AND v.post_key = a.post_key)
             AND NOT EXISTS (SELECT 1 FROM rb2b_slack_posts p WHERE p.project_id = a.project_id
                             AND p.post_key = 'connected:' || a.record_id::text)""",
        since,
    )
    for row in answered:
        place = await rb2b_slack.destination(db, settings, row["project_id"])
        if place is None:
            continue
        alerts = await settings_of(db, row["project_id"])
        person = row["person"]
        person = json.loads(person) if isinstance(person, str) else dict(person)
        mine = alerts.member and alerts.member == row["member"]
        body = rb2b_slack.follow_message(
            person,
            sender=alerts.sender if mine else None,
            slack_user=alerts.slack_user if mine else None,
            accepted=False,
        )
        outcome = await rb2b_slack.send(
            db,
            slack,
            project_id=row["project_id"],
            key=f"connected:{row['record_id']}",
            place=place,
            body=body,
        )
        if outcome == "sent":
            done["connected"] += 1
    return done


# The quick read of who accepted.


def recent_slot(now: datetime, zone: str) -> str | None:
    """The four-hour slot of the quick read due now in the founder's time zone ('2026-12-01T11'),
    or None outside 9:00 to 17:00."""

    try:
        tz = ZoneInfo(zone)
    except Exception:  # noqa: BLE001 - an unknown zone reads as UTC
        tz = ZoneInfo("UTC")
    local = now.astimezone(tz)
    if not RECENT_FROM <= local.hour < RECENT_TO:
        return None
    start = RECENT_FROM + RECENT_EVERY * ((local.hour - RECENT_FROM) // RECENT_EVERY)
    return f"{local:%Y-%m-%d}T{start:02d}"


async def read_recent(
    runtime: Any, settings: Any, *, now: datetime | None = None, cloud=None, cipher=None
) -> int:
    """For each member of a project with a request waiting for an answer, whatever asked,
    read the newest connections on their LinkedIn list once per four-hour slot, and accept
    every request of theirs to someone there. Returns how many reads ran."""

    from tin_lite.connection_collection import CollectionError
    from tin_lite.linkedin_cloud import ENGAGEMENT_OPERATION, LinkedInCloud
    from tin_lite.linkedin_connections import ConnectionsResult
    from tin_lite.linkedin_engagers_activities import STOPS, saved_session

    db = runtime.database
    now = now or datetime.now(UTC)
    waiting = await db.pool.fetch(
        """SELECT DISTINCT project_id, member FROM linkedin_requests
           WHERE status IN ('sent', 'uncertain') AND settled_at IS NULL AND attempted_at >= $1
           ORDER BY project_id, member""",
        now - timedelta(days=requests.CHECK_DAYS),
    )
    reads = 0
    for row in waiting:
        project_id, member = row["project_id"], row["member"]
        async with db.pool.acquire() as conn:
            zone = await requests.founder_timezone(conn, project_id)
            slot = recent_slot(now, zone)
            if slot is None:
                continue
            # The read is the member's sending run's: Tin pays it as it pays reading who
            # accepted (billing), and the sandbox is observed under that run. The run that
            # sent their newest batch, whoever started it (a teammate may run a campaign on
            # their account), else the newest run they started.
            run_id = await conn.fetchval(
                """SELECT send_run_id FROM linkedin_request_batches
                   WHERE project_id = $1 AND member = $2 AND send_run_id IS NOT NULL
                   ORDER BY created_at DESC LIMIT 1""",
                project_id,
                member,
            ) or await conn.fetchval(
                """SELECT id FROM workflow_runs WHERE project_id = $1 AND executor = $2
                     AND started_by_clerk_user_id = $3 ORDER BY created_at DESC LIMIT 1""",
                project_id,
                requests.KEY,
                member,
            )
            if run_id is None:
                # Nothing to bill the read to: say so, or accepts would stop being seen
                # without anyone knowing.
                await requests.read_went(conn, project_id, member, "quick", "no_run")
                continue
        key = f"linkedin:recent:{project_id}:{member}:{slot}"
        if await db.get_effect(key) is not None:
            continue
        cloud = cloud or LinkedInCloud(db, settings)
        cipher = cipher or getattr(runtime.integrations, "_cipher", None)
        reads += 1
        async with db.effect_lock(key, ENGAGEMENT_OPERATION) as (conn, receipt):
            if receipt is not None:
                continue
            await db.start_effect(conn, execution_key=key, operation=ENGAGEMENT_OPERATION)
            try:
                session, actor = await saved_session(db, settings, cipher, project_id, member)
            except Exception:  # noqa: BLE001 - no session: try again next slot
                await db.complete_effect(
                    conn, execution_key=key, result={"outcome": "unread", "reason": "session"}
                )
                await requests.read_went(conn, project_id, member, "quick", "session")
                continue
            try:
                raw = await cloud.engagement(
                    conn,
                    execution_key=key,
                    run_id=run_id,
                    session=session,
                    packet={"kind": "linkedin_connections", "start": 0, "pages": 1, "actor": actor},
                )
                listed = {
                    item.member: datetime.fromisoformat(item.connected_at)
                    for item in ConnectionsResult.model_validate(raw).connections
                }
            except (CollectionError, ValueError) as error:
                code = getattr(error, "code", "unsupported_contract")
                await db.complete_effect(
                    conn, execution_key=key, result={"outcome": "error", "reason": code}
                )
                await requests.read_went(conn, project_id, member, "quick", code)
                if code in STOPS:
                    async with db.pool.acquire() as other:
                        await requests.pause(other, member, code)
                continue
            async with conn.transaction():
                accepted = await requests.accepted_from_list(
                    conn, project_id, member, listed, run_id=run_id
                )
                await db.complete_effect(
                    conn,
                    execution_key=key,
                    result={"outcome": "read", "listed": len(listed), "accepted": accepted},
                )
                await requests.read_went(conn, project_id, member, "quick")
    return reads
