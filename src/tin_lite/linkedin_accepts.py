"""A Slack post when someone accepts a connection request, whatever asked them.

Every request a teammate's LinkedIn sent counts: a campaign's (`outreach.linkedin_campaign`),
a visitor alert's (rb2b_alerts), one a profile viewers or engagers read queued before reads
stopped asking, and one a member picked in People or an agent sent over MCP. When Tin reads
that it was accepted (the quick read in rb2b_alerts.read_recent, or the daily read), the
project's notifications channel gets one 🟡 post:

    🟡 Jane Doe accepted Jake's connection request
    Founder · Acme Software · Strong fit (87)
    Campaign: 2nd degree · Jake · asked Dec 16
    ✉️ Tin sends this message Sat Dec 20:
    > Thanks for connecting, Jane. How do you hire at Acme?
    [Open chat] [Open in Tin]

The last line says what comes next from Tin, read the way the campaigns run reads it
(`campaigns.next_step`): the day the campaign's message goes and the message itself, that the
campaign has no message so the sender writes, that the campaign or its run is paused. The post
is edited in place as that changes: they were scored, the message went, they replied, the lead
was handed over or closed (`follow_posts`), for as long as FOLLOW lasts.

Nobody is mentioned: the posts name the sender by first name only. Where they go is
rb2b_slack.destination: the project's notifications channel in Tin's own Slack (`tin-lite
notifications-channel`), else its RB2B channel; with neither, nothing posts. Each post is
recorded before Slack is called (rb2b_slack.send) under `accepted:<request>`, the key the
visitor alerts used for their own accepted posts, so nobody is posted twice.

Only accepts Tin read in the last WINDOW are posted: an older one isn't news, and switching
this on doesn't post a backlog.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from tin_lite import campaign_run, campaigns, people_icp, rb2b_slack, record_degrees
from tin_lite import linkedin_requests as requests
from tin_lite import people_records as records
from tin_lite.domain import (
    LINKEDIN_ENGAGERS_WORKFLOW_NAME,
    LINKEDIN_PROFILE_VIEWERS_WORKFLOW_NAME,
)
from tin_lite.integrations import IntegrationError

logger = logging.getLogger(__name__)

# Accepts Tin read this recently are posted; older ones aren't news.
WINDOW = timedelta(days=1)
# A post is redrawn while what follows the accept can still change: the campaign's message
# and follow-ups, a reply, the lead handed over. Posts are read again every FOLLOW_EVERY, not on
# every pass of the loop, and a post whose lead was handed over or closed never again.
FOLLOW = timedelta(days=14)
FOLLOW_EVERY = timedelta(minutes=15)
# Posts one pass may make: a runaway guard well above a day of accepts.
POSTS_PER_PASS = 100
KIND = "accepted"
CLOSED = {
    "not_a_fit": "not a fit",
    "dont_contact": "don't contact",
    "lost": "lost",
    "excluded_company": "excluded company",
    "customer": "a customer now",
}


# The words.


def _day(at: datetime | None, zone: ZoneInfo, now: datetime) -> str:
    """'today', 'tomorrow', else 'Sat Dec 20', in the founder's time zone."""

    if at is None:
        return ""
    local, today = at.astimezone(zone).date(), now.astimezone(zone).date()
    if local == today:
        return "today"
    if local == today + timedelta(days=1):
        return "tomorrow"
    return f"{local:%a} {local:%b} {local.day}"


def _date(at: datetime | None, zone: ZoneInfo) -> str:
    if at is None:
        return ""
    local = at.astimezone(zone)
    return f"{local:%b} {local.day}"


def quoted(words: str) -> str:
    """A message's words as a Slack quote, its own line breaks kept."""

    return "\n".join(f"> {rb2b_slack._escape(line)}".rstrip() for line in words.splitlines())


def message(post: dict) -> dict:
    """The 🟡 post from what `facts` kept: who accepted whose request, who they are, why they
    were asked, what comes next, and the two buttons."""

    person, sender = post["person"], post.get("sender") or ""
    whose = f"{rb2b_slack._escape(sender)}'s" if sender else "the"
    first = f"🟡 {rb2b_slack._name(person)} accepted {whose} connection request"
    about = [person.get("title"), person.get("company"), post.get("fit")]
    lines = [first]
    if about := " · ".join(rb2b_slack._escape(bit) for bit in about if bit):
        lines.append(about)
    if post.get("why"):
        lines.append(rb2b_slack._escape(post["why"]))
    if post.get("next"):
        lines.append(rb2b_slack._escape(post["next"]))
    if post.get("words"):
        lines.append(quoted(post["words"]))
    blocks = [rb2b_slack._section("\n".join(lines))]
    buttons = []
    link = person.get("chat") or person.get("url") or ""
    if rb2b_slack.CHAT.fullmatch(link) or rb2b_slack.LINKEDIN.fullmatch(link):
        buttons.append(rb2b_slack._button("Open chat", link, "chat"))
    if post.get("lead_url"):
        buttons.append(rb2b_slack._button("Open in Tin", post["lead_url"], "lead"))
    if buttons:
        blocks.append({"type": "actions", "elements": buttons})
    name = person.get("name") or "Someone"
    text = f"🟡 {name} accepted {sender + chr(39) + 's' if sender else 'the'} connection request"
    return {"text": rb2b_slack._cut(rb2b_slack._escape(text), 300), "blocks": blocks}


# What Tin knows about one accept.


async def _why(conn, request: dict, sender: str, zone: ZoneInfo) -> str:
    """Why they were asked: the campaign, the visitor alert, the LinkedIn read, or a member."""

    asked = _date(request.get("sent_at") or request.get("attempted_at"), zone)
    if request.get("campaign_name"):
        return f"Campaign: {request['campaign_name']}" + (f" · asked {asked}" if asked else "")
    when = f" · {asked}" if asked else ""
    whose = f"{sender}'s" if sender else "your"
    alert = request.get("alert_person")
    if alert:
        alert = json.loads(alert) if isinstance(alert, str) else dict(alert)
        did = rb2b_slack._lowered(str(alert.get("did") or "")).strip()
        if did:
            return f"Asked after they {did}{when}"
        return f"Asked after a visit to the site{when}"
    if request.get("source_executor") == LINKEDIN_PROFILE_VIEWERS_WORKFLOW_NAME:
        return f"Asked after they viewed {whose} LinkedIn profile{when}"
    if request.get("source_executor") == LINKEDIN_ENGAGERS_WORKFLOW_NAME:
        return f"Asked after they engaged with {whose} LinkedIn posts{when}"
    if request.get("source_executor"):
        return f"Asked by Tin{when}"
    return f"Asked by hand{when}"


async def _sent_when(conn, project_id: UUID, sender: str, due: datetime, now: datetime):
    """When the sender's campaigns run sends something due at `due`: its first run at or after
    it, or None when the sender has no run that will."""

    run = await campaigns.run_of(conn, project_id, sender)
    if run is None or run["status"] != "active" or run["next_run_at"] is None:
        return None
    at = run["next_run_at"]
    if at < now:
        at = now
    if at < due:
        # A daily run: the same time of day, on the first day at or after it is due.
        at += timedelta(days=-((at - due) // timedelta(days=1)))
    return at


async def what_next(
    conn,
    project_id: UUID,
    record_id: UUID,
    campaign_id: UUID | None,
    sender: str,
    zone: ZoneInfo,
    now: datetime,
) -> dict[str, str]:
    """What comes next from Tin for someone who accepted: `next`, one line, and when that is the
    campaign's first message, its `words` to them and the campaign's `saved` ones."""

    found = await _follows(conn, project_id, record_id, campaign_id, sender, zone, now)
    return {key: found.get(key, "") for key in ("next", "words", "saved")}


def _next(line: str, step: str, **more: Any) -> dict[str, Any]:
    """What follows as the accepted post's own line, and as the daily post's few words (`step`),
    which read inside "Jane Doe (Acme, fit 81, …)"."""

    return {"next": line, "step": step, **more}


async def _follows(
    conn,
    project_id: UUID,
    record_id: UUID,
    campaign_id: UUID | None,
    sender: str,
    zone: ZoneInfo,
    now: datetime,
) -> dict[str, Any]:
    status = await conn.fetchrow(
        "SELECT lead_status, close_reason FROM records WHERE id = $1", record_id
    )
    lead = await campaigns.of_lead(conn, project_id, record_id)
    if lead is not None and campaign_id is not None and lead["campaign_id"] != campaign_id:
        # They were asked by one campaign and are in another since: follow the one they're in
        # only while they still are.
        lead = lead if lead["ended_at"] is None else None
    whom = sender or "the sender"
    nothing = f"no automated message, {whom} writes"
    stopped = "no more automated messages"
    if lead is not None and lead.get("replied_at") is not None:
        replied = f"💬 Replied {_date(lead['replied_at'], zone)}"
        if status and status["lead_status"] == "handed_over":
            return _next(f"{replied}, handed over", "replied, handed over")
        if status and status["lead_status"] == "closed":
            why = CLOSED.get(status["close_reason"], "closed")
            return _next(f"{replied}, closed ({why})", f"replied, closed: {why}")
        return _next(replied, "replied")
    if status and status["lead_status"] == "handed_over":
        return _next("🤝 Handed over: Tin sends nothing more", f"handed over, {stopped}")
    if status and status["lead_status"] == "closed":
        why = CLOSED.get(status["close_reason"], "closed")
        return _next(f"Closed ({why}): Tin sends nothing more", f"closed: {why}, {stopped}")
    if lead is None or lead["ended_at"] is not None:
        return _next(f"✍️ No campaign message follows: {whom} writes to them", nothing)
    campaign = await _campaign(conn, lead)
    steps = await campaigns.steps(conn, {"id": lead["campaign_id"], **campaign})
    messages = [step for step in steps if step["kind"] != "connection_request"]
    times = list(lead.get("message_times") or [])
    went = ""
    if times:
        went = f"✉️ Tin sent the campaign's message {_date(times[-1], zone)}"
    sent = "automated message sent"
    if not messages:
        return _next(f"✍️ No message in this campaign: {whom} writes to them", nothing)
    if lead["campaign_status"] != "active":
        paused = "The campaign is paused, so nothing more goes until it resumes"
        if went:
            return _next(f"{went}. {paused}", f"{sent}, campaign paused")
        return _next(f"⏸️ {paused}", "automated message on hold: the campaign is paused")
    due = campaigns.next_step(steps, lead, now)
    later = "follow-up" if times else "message"
    if due["action"] == "message":
        when = await _sent_when(conn, project_id, lead["sender"], now, now)
    elif due["action"] == "wait" and due.get("why") == "delay" and due.get("until"):
        when = await _sent_when(conn, project_id, lead["sender"], due["until"], now)
    elif due["action"] == "wait" and due.get("why") == "sending":
        return _next(
            f"{went + '. ' if went else ''}✉️ Tin is sending the campaign's {later} now",
            f"{sent}, follow-up going out now" if went else "automated message going out now",
        )
    elif went:
        return _next(went, sent)
    else:
        return _next(f"✍️ No message in this campaign: {whom} writes to them", nothing)
    if when is None:
        waits = f"The campaign's {later} waits: {whom}'s campaigns run is paused"
        if went:
            return _next(f"{went}. {waits}", f"{sent}, follow-up on hold: sending is paused")
        return _next(f"⏸️ {waits}", "automated message on hold: sending is paused")
    day = _day(when, zone, now)
    if times:
        return _next(
            f"{went}. A follow-up goes {day} if they don't reply",
            f"{sent}, follow-up {day} if they don't reply",
        )
    saved = messages[0]["body"]
    mutual = await record_degrees.mutual_name(conn, project_id, record_id, lead["sender"])
    words, missing = campaign_run.draft_for({**lead, "due": {"body": saved}}, mutual)
    if missing:
        # The run leaves them out for the same reason.
        return _next(
            f"✍️ Tin can't send the campaign's message ({missing}): {whom} writes to them",
            f"no automated message: {missing}, {whom} writes",
        )
    adapted = bool(campaign["personalize"])
    return _next(
        f"✉️ Tin sends this message {day}{', adapted to them' if adapted else ''}:",
        f"automated message scheduled for {day}",
        words=words,
        saved=saved,
        adapted=adapted,
    )


async def _campaign(conn, lead: dict) -> dict:
    row = await conn.fetchrow(
        "SELECT tag, sequence_version, personalize FROM campaigns WHERE id = $1",
        lead["campaign_id"],
    )
    return dict(row) if row else {"tag": None, "sequence_version": 0, "personalize": False}


async def facts(conn, request: dict, *, names: dict[str, str], app: str, now: datetime) -> dict:
    """What the post about one accepted request says, kept with the post to draw it again, and
    `step` and `adapted` for the daily post."""

    project_id, record_id = request["project_id"], request["record_id"]
    zone = _zone(await requests.founder_timezone(conn, project_id))
    sender = names.get(request["member"]) or request.get("alert_name") or ""
    found = await records.people(conn, project_id, only=record_id)
    person = rb2b_slack.alert_person(found[0]) if found else {"name": "Someone"}
    fit = rb2b_slack._fit(found[0]) if found else None
    post = {
        "kind": KIND,
        "request_id": str(request["id"]),
        "record_id": str(record_id),
        "campaign_id": str(request["campaign_id"]) if request.get("campaign_id") else None,
        "member": request["member"],
        "person": person,
        "sender": sender,
        "fit": fit_words(fit),
        "score": fit,
        "why": await _why(conn, request, sender, zone),
        "lead_url": f"{app}/leads?project={project_id}&person={record_id}",
    }
    post |= {"words": "", "saved": "", "adapted": False} | await _follows(
        conn, project_id, record_id, request.get("campaign_id"), sender, zone, now
    )
    post["final"] = _final(post)
    return post


NOT_SCORED = "Not scored yet"


def fit_words(fit: int | None) -> str:
    """The person's fit whatever it is: a blank would read as a good one left out."""

    band = people_icp.band(fit)
    return f"{people_icp.BANDS[band]} ({int(fit)})" if band else NOT_SCORED


def _final(post: dict) -> bool:
    """Scored, and handed over or closed: nothing Tin does changes the post any more."""

    line = post["next"]
    if post.get("fit") == NOT_SCORED:
        return False
    return line.startswith(("🤝", "Closed")) or line.endswith((", handed over", ")"))


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 - an unknown zone reads as UTC
        return ZoneInfo("UTC")


# The passes, on the RB2B Slack loop.


async def _names(profiles, members: set[str]) -> dict[str, str]:
    from tin_lite.people_service import first_names

    return await first_names(profiles, members)


_PROFILES: dict[str, Any] = {}


def _profiles(settings):
    """Clerk, for the senders' first names; made once per process."""

    if "clerk" not in _PROFILES:
        from tin_lite.runtime import _member_profiles

        _PROFILES["clerk"] = _member_profiles(settings)
    return _PROFILES["clerk"]


_ACCEPTED = """
    SELECT q.id, q.project_id, q.member, q.sent_at, q.attempted_at, q.settled_at,
        COALESCE(r.merged_into, r.id) AS record_id, b.campaign_id, k.name AS campaign_name,
        w.executor AS source_executor, a.person AS alert_person,
        h.alert_member_name AS alert_name
    FROM linkedin_requests q
    JOIN records r ON r.id = q.record_id
    JOIN linkedin_request_batches b ON b.id = q.batch_id
    LEFT JOIN campaigns k ON k.id = b.campaign_id
    LEFT JOIN workflow_runs w ON w.id = b.source_run_id
    LEFT JOIN rb2b_alerts a ON a.request_id = q.id
    LEFT JOIN rb2b_hooks h ON h.project_id = q.project_id AND h.alert_member = q.member"""


_CLERK = object()


async def post_accepted(
    runtime: Any, settings: Any, *, now: datetime | None = None, profiles: Any = _CLERK
) -> int:
    """Post each request accepted in the last WINDOW that has no post yet. Returns how many
    were posted. A project with a daily post lists its accepts there instead
    (notifications_daily.py), and an accept a daily post already listed gets no post of its
    own when the daily post is turned off."""

    from tin_lite.product_urls import dashboard_url

    db, slack = runtime.database, runtime.integrations.slack
    if getattr(settings, "rb2b_slack_project_id", None) is None:
        return 0
    now = now or datetime.now(UTC)
    rows = await db.pool.fetch(
        _ACCEPTED  # noqa: S608 - constant SQL
        + """ WHERE q.status = 'accepted' AND q.settled_at > $1
              AND NOT EXISTS (SELECT 1 FROM rb2b_slack_posts p WHERE p.project_id = q.project_id
                              AND p.post_key = 'accepted:' || q.id::text)
              AND NOT EXISTS (SELECT 1 FROM notification_channels n
                              WHERE n.project_id = q.project_id AND n.daily_post)
              AND NOT EXISTS (SELECT 1 FROM rb2b_slack_posts d
                              WHERE d.project_id = q.project_id AND d.post_key LIKE 'daily:%'
                                AND d.status = 'sent' AND d.created_at > q.settled_at)
            ORDER BY q.settled_at, q.id LIMIT $2""",
        now - WINDOW,
        POSTS_PER_PASS,
    )
    if not rows:
        return 0
    names = await _names(
        _profiles(settings) if profiles is _CLERK else profiles, {row["member"] for row in rows}
    )
    places: dict[UUID, rb2b_slack.Destination | None] = {}
    posted = 0
    for row in rows:
        project_id = row["project_id"]
        if project_id not in places:
            places[project_id] = await rb2b_slack.destination(db, settings, project_id)
        place = places[project_id]
        if place is None:
            continue
        async with db.pool.acquire() as conn:
            post = await facts(conn, dict(row), names=names, app=dashboard_url(settings), now=now)
        outcome = await rb2b_slack.send(
            db,
            slack,
            project_id=project_id,
            key=f"accepted:{row['id']}",
            place=place,
            body=message(post),
            alert=post,
        )
        posted += outcome == "sent"
    return posted


_FOLLOWED: dict[str, datetime] = {}


async def follow_posts(
    runtime: Any, settings: Any, *, now: datetime | None = None, every: bool = False
) -> int:
    """Redraw each accepted post of the last FOLLOW whose fit or line about what comes next
    changed: they were scored, the message went, they replied, the lead was handed over. At
    most once every FOLLOW_EVERY (`every` reads regardless). Returns how many were edited."""

    db, slack = runtime.database, runtime.integrations.slack
    if getattr(settings, "rb2b_slack_project_id", None) is None:
        return 0
    now = now or datetime.now(UTC)
    last = _FOLLOWED.get("at")
    if last is not None and not every and now - last < FOLLOW_EVERY:
        return 0
    _FOLLOWED["at"] = now
    rows = await db.pool.fetch(
        """SELECT id, project_id, channel_id, message_ts, alert FROM rb2b_slack_posts
           WHERE status = 'sent' AND message_ts IS NOT NULL AND post_key LIKE 'accepted:%'
             AND alert->>'kind' = $1 AND created_at > $2
             AND COALESCE(alert->>'final', 'false') <> 'true'""",
        KIND,
        now - FOLLOW,
    )
    edited = 0
    for row in rows:
        post = row["alert"]
        post = json.loads(post) if isinstance(post, str) else dict(post)
        place = await rb2b_slack.destination(db, settings, row["project_id"])
        if place is None or place.channel_id != row["channel_id"]:
            continue
        async with db.pool.acquire() as conn:
            zone = _zone(await requests.founder_timezone(conn, row["project_id"]))
            campaign = UUID(post["campaign_id"]) if post.get("campaign_id") else None
            follows = await what_next(
                conn,
                row["project_id"],
                UUID(post["record_id"]),
                campaign,
                post.get("sender") or "",
                zone,
                now,
            )
            person = await records.current(conn, row["project_id"], UUID(post["record_id"]))
            fit = await conn.fetchval(
                "SELECT value_number FROM record_values WHERE record_id = $1 AND field = $2",
                person,
                people_icp.FIT,
            )
        # Nobody rated again yet: the post keeps the fit it was written with.
        fit = fit_words(fit) if fit is not None else post.get("fit") or NOT_SCORED
        if all(post.get(key) == value for key, value in (follows | {"fit": fit}).items()):
            continue
        post.update(follows, fit=fit)
        post["final"] = _final(post)
        body = message(post)
        try:
            await slack.update(
                place.slack_project_id,
                channel_id=row["channel_id"],
                ts=row["message_ts"],
                text=body["text"],
                blocks=body["blocks"],
            )
        except IntegrationError:
            # Slack didn't take the edit: the next pass tries again.
            continue
        await db.pool.execute(
            "UPDATE rb2b_slack_posts SET alert = $2::jsonb WHERE id = $1",
            row["id"],
            json.dumps(post),
        )
        edited += 1
    return edited
