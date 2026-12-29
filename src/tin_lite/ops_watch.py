"""Tell Tin's team in Slack when a client didn't get something, or something only an operator
can fix has broken on this deployment (docs/ops-alerts.md).

Founders see their own failures in the product. Some failures are Tin's alone and, until now,
showed only in the journal: the X reader's session ended on 2026-12-09 and every client's daily
brief read no X for two days before anyone noticed. A background loop in the main process looks
every few minutes. Each check says what is wrong now; `ops_issues` keeps one issue and one Slack
message per problem, in TIN_LITE_OPS_SLACK_CHANNEL, through the host project's Slack (Tin's own
app), until the check passes; `ops_digest` sums up each morning.

`ops_checks` looks for the results clients should have, and for failed runs, schedules, workers
and sources behind a missing one. The checks here look at the parts underneath:

- the X reader: a fresh probe of the configured session every ten minutes;
- Tin's own Slack posts (client briefs, the world summary, notifications) that Slack refused;
- X List seedings that stopped or ended unknown;
- old connection requests LinkedIn won't let Tin withdraw (linkedin_withdrawals.py);
- a member's LinkedIn sending that LinkedIn limited or warned about, and campaigns whose week
  Tin slowed down (linkedin_sending_events), each once, when it happens;
- a member's LinkedIn that dropped: Tin lost their saved session, so reading and sending stop
  until they reconnect. Once per saved session, to TIN_LITE_LINKEDIN_DROPS_SLACK_CHANNEL when
  that is set. A member who connected but whose session never arrived is told of the same way;
- LinkedIn accepts (linkedin_accepts.py): a member with connection requests waiting whose
  quick read of who accepted hasn't worked for a day, a daily read that failed, and accepts on a
  managed client's project with no notifications channel to post them to;
- outreach numbers that don't add up (outreach_numbers.py);
- the watcher itself: a check that crashed twice running, a background loop that ended or
  hangs. What it can't tell in Slack, /healthz/ops tells an outside uptime check.

Nothing here touches a run, and an alert that can't be posted is logged and tried again.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from tin_lite import linkedin_requests, ops_checks, ops_digest, ops_issues, outreach_numbers, x_web
from tin_lite.linkedin_messages_store import LIMIT_HOLD as MESSAGES_HOLD
from tin_lite.ops_issues import Problem, target

logger = logging.getLogger(__name__)

LOOP_SECONDS = 300
X_PROBE_SECONDS = 600
NUMBERS_SECONDS = 6 * 3600
# A runaway guard: a check that hangs counts as crashed, and the others still run.
CHECK_SECONDS = 300
# Reader failures an operator fixes (new cookies, new query IDs); the rest pass on their own.
X_OPERATOR_KINDS = frozenset({"session", "changed"})


# The checks. Each returns the problems it sees now; an empty list means all is well.


def _news(at: datetime | None, hours: int = 24) -> bool:
    """Whether something happened lately enough to open an issue about."""

    return at is not None and at > datetime.now(UTC) - timedelta(hours=hours)


class XProbe:
    """At most one probe of the reader every X_PROBE_SECONDS; the last answer counts in
    between."""

    def __init__(self, interval: float = X_PROBE_SECONDS) -> None:
        self.interval = interval
        self.checked_at: float | None = None
        self.last: list[Problem] = []

    async def __call__(self, db, settings) -> list[Problem]:
        now = time.monotonic()
        if self.checked_at is not None and now - self.checked_at < self.interval:
            return self.last
        self.checked_at = now
        self.last = await x_reader(db, settings)
        return self.last


async def x_reader(db, settings) -> list[Problem]:
    web = x_web.reader(settings)
    if web is None:
        pinned = await db.pool.fetchval(
            "SELECT count(*) FROM intel_projects WHERE x_list_id IS NOT NULL"
        )
        if not pinned:
            return []
        return [
            Problem(
                "x_reader",
                "account",
                "X reader is not set up",
                f"{pinned} client X Lists are pinned, but this deployment has no X reader "
                "cookies, so no brief reads X and blog runs can't search X.",
                "set TIN_LITE_X_WEB_AUTH_TOKEN and TIN_LITE_X_WEB_CT0, run deploy by hand, then "
                "`tin-lite x-web-check`.",
            )
        ]
    try:
        # Fresh each time: the process's reader keeps the account it read at start, so a
        # cached answer would say the session is fine long after X stopped serving it.
        await web.account(fresh=True)
    except x_web.XWebError as exc:
        if exc.kind not in X_OPERATOR_KINDS:
            # A timeout or a rate limit says nothing about the session, either way.
            return [Problem("x_reader", "account", "", "", opens=False)]
        effect = (
            "Until it is fixed, no client brief reads its X List, blog runs can't search X and "
            "X List seeding can't run."
        )
        if exc.verify:
            return [
                Problem(
                    "x_reader",
                    "account",
                    "X wants Tin's X account verified",
                    f"{str(exc)[:200]}. {effect}",
                    "open X (the app or x.com) signed in as Tin's X account, @tincomputer in "
                    "production, and pass X's check. The cookies stay good, so no deploy; "
                    "`tin-lite x-web-check` confirms.",
                )
            ]
        fix = (
            "sign in to x.com as Tin's X account, copy its auth_token and ct0 cookies into "
            "TIN_LITE_X_WEB_AUTH_TOKEN and TIN_LITE_X_WEB_CT0, run deploy by hand, then "
            "`tin-lite x-web-check`."
        )
        if exc.kind == "changed":
            fix = (
                "run `tin-lite x-web-check`. If new cookies don't help, X moved an operation: "
                "set TIN_LITE_X_WEB_QUERY_IDS or update x_web.py."
            )
        return [
            Problem(
                "x_reader",
                "account",
                "X reader is down",
                f"{str(exc)[:200]}. {effect}",
                fix,
            )
        ]
    return []


async def slack_refused(db, settings) -> list[Problem]:
    """Channels whose latest post from Tin (a brief, the world summary, a weekly update) Slack
    refused. The next one it takes ends it."""

    rows = await db.pool.fetch(
        """WITH posts AS (
               SELECT s.*, c.name AS client FROM intel_slack_posts s
               LEFT JOIN work_clients c ON c.project_id = s.project_id
               WHERE s.post_key NOT LIKE 'ops:%' AND s.settled_at > now() - interval '14 days')
           SELECT l.channel_id, l.client, l.settled_at, count(p.id) AS failed,
                  coalesce(l.error_message, l.error_code) AS reason
           FROM (SELECT DISTINCT ON (channel_id) * FROM posts
                 ORDER BY channel_id, settled_at DESC) l
           JOIN posts p ON p.channel_id = l.channel_id AND p.status = 'failed'
           WHERE l.status = 'failed'
           GROUP BY 1, 2, 3, 5 ORDER BY 1"""
    )
    return [
        Problem(
            "slack_refused",
            row["channel_id"],
            f"Slack refuses Tin's posts to {row['client'] or 'the world channel'}",
            f"Channel {row['channel_id']}: {str(row['reason'] or 'no reason kept')[:200]}",
            "add Tin's app to the channel or set the right one (`tin-lite intel-channel`); a "
            "post Slack refused is tried again for a few hours.",
            clients=(row["client"],) if row["client"] else (),
            urgent=True,
            opens=_news(row["settled_at"]),
        )
        for row in rows
    ]


async def x_seeds_stopped(db, settings, *, hours: int = 48) -> list[Problem]:
    rows = await db.pool.fetch(
        """SELECT s.id, s.project_id, p.name, s.status, s.reason, s.added,
                  cardinality(s.user_ids) AS wanted
           FROM intel_x_seeds s JOIN projects p ON p.id = s.project_id
           WHERE s.status IN ('stopped', 'unknown')
             AND s.updated_at > now() - make_interval(hours => $1)
           ORDER BY s.updated_at""",
        hours,
    )
    problems = []
    for row in rows:
        fix = f"`tin-lite intel-x-seed {row['project_id']}` continues it on a later day."
        if row["status"] == "unknown":
            fix = (
                "check Tin's X account's Lists, then pin the List with `tin-lite intel-x-list` "
                "or delete the seeding row."
            )
        problems.append(
            Problem(
                "x_seed",
                str(row["id"]),
                f"X List seeding for {row['name']} {row['status']}",
                f"{row['added']} of {row['wanted']} accounts added. "
                f"{(row['reason'] or 'no reason kept')[:150]}",
                fix,
                event=True,
            )
        )
    return problems


# A quick read of who accepted runs at 9:00 and 13:00 in the founder's time zone every day, so
# the longest healthy gap between two that worked is 20 hours.
QUICK_LATE_HOURS = 26
READ_FIX = {
    "session": "the member reconnects LinkedIn in Tin (their LinkedIn card); until then neither "
    "accepts nor sending happen on their account.",
    "session_expired": "the member reconnects LinkedIn in Tin (their LinkedIn card).",
    "no_run": "the member has no sending run to bill the read to: start their "
    "social.linkedin_requests or campaign run once.",
}
READ_FIX_DEFAULT = (
    "read the journal and the read's effect receipt (operation linkedin_engagement_v1); a "
    "changed LinkedIn page needs a runner fix."
)


def _member(member: str) -> str:
    return member if len(member) <= 12 else f"{member[:12]}…"


async def _names(settings, members: set[str]) -> dict[str, str]:
    """The members' first names from Clerk, as the accept posts say them; none when Clerk
    can't be read, and the alert names the member's ID instead."""

    if not members:
        return {}
    try:
        from tin_lite import linkedin_accepts

        return await linkedin_accepts._names(linkedin_accepts._profiles(settings), members)
    except Exception:  # noqa: BLE001 - a name is a nicety; the alert goes without it
        return {}


async def accept_reads(db, settings, *, hours: int = QUICK_LATE_HOURS) -> list[Problem]:
    """Members with requests waiting whose quick read of who accepted hasn't worked for a day
    (or never has), and daily reads whose latest failed, by reason."""

    rows = await db.pool.fetch(
        """WITH waiting AS (
               SELECT project_id, member, min(attempted_at) AS since
               FROM linkedin_requests
               WHERE status IN ('sent', 'uncertain') AND settled_at IS NULL
                 AND attempted_at >= now() - make_interval(days => $2)
               GROUP BY project_id, member)
           SELECT w.project_id, w.member, p.name, w.since, r.quick_ok_at, r.quick_failed_at,
                  r.quick_reason, r.daily_ok_at, r.daily_failed_at, r.daily_reason,
                  coalesce(r.quick_ok_at, greatest(w.since, m.applied_at))
                      < now() - make_interval(hours => $1) AS quick_late
           FROM waiting w JOIN projects p ON p.id = w.project_id
           LEFT JOIN linkedin_accept_reads r
               ON r.project_id = w.project_id AND r.member = w.member
           -- Reads have been recorded since this migration: a member never read counts from
           -- then, not from their oldest request, so a deploy doesn't alert for everyone.
           LEFT JOIN tin_schema_migrations m
               ON m.version = '124_linkedin_request_checked_at.sql'
           ORDER BY p.name, w.member""",
        hours,
        linkedin_requests.CHECK_DAYS,
    )
    names = await _names(settings, {row["member"] for row in rows})
    problems = []
    daily: dict[str, list[tuple[str, Any]]] = defaultdict(list)
    for row in rows:
        whose = names.get(row["member"]) or _member(row["member"])
        who = f"{whose}'s connection requests on {row['name']}"
        subject = f"{str(row['project_id'])[:8]}:{row['member']}"
        if row["quick_late"]:
            reason = row["quick_reason"] or "no read has run"
            last = row["quick_ok_at"]
            since = f"since {last:%Y-%m-%d %H:%M} UTC" if last else "yet"
            problems.append(
                Problem(
                    "accept_read",
                    subject,
                    f"Tin hasn't read who accepted {who} {since}",
                    f"Last reason: {reason}. Accepts aren't posted to the client's channel "
                    "until a read works.",
                    READ_FIX.get(reason, READ_FIX_DEFAULT),
                    clients=(row["name"],),
                )
            )
        failed = row["daily_failed_at"]
        if (
            failed is not None
            and (row["daily_ok_at"] is None or row["daily_ok_at"] < failed)
            and row["daily_reason"] not in ("session", "session_expired", "unread")
        ):
            daily[row["daily_reason"] or "no reason kept"].append((whose, row))
    for reason, items in daily.items():
        # One cause fails everyone's daily read at once: one issue, not one a member.
        whom = ", ".join(f"{whose} ({row['name']})" for whose, row in items)
        problems.append(
            Problem(
                "accept_daily",
                reason,
                "The daily read of who accepted LinkedIn requests fails",
                f"For {whom}. Reason: {reason}. Declines and withdrawals aren't seen until it "
                "works; accepts still come from the quick read.",
                READ_FIX.get(reason, READ_FIX_DEFAULT),
                clients=tuple(dict.fromkeys(row["name"] for _, row in items)),
                opens=any(_news(row["daily_failed_at"]) for _, row in items),
            )
        )
    return problems


async def withdrawals_stuck(db, settings, *, hours: int = 24) -> list[Problem]:
    """Members whose old unanswered requests Tin tried to withdraw in the last day and LinkedIn
    took none of: LinkedIn may have changed the call. A few left among others that went are
    tried again on their own."""

    rows = await db.pool.fetch(
        """SELECT q.project_id, p.name, q.member,
                  count(*) FILTER (WHERE q.status = 'sent') AS stuck
           FROM linkedin_requests q JOIN projects p ON p.id = q.project_id
           WHERE q.withdraw_tried_at > now() - make_interval(hours => $1)
           GROUP BY q.project_id, p.name, q.member
           HAVING count(*) FILTER (WHERE q.status = 'sent') >= 3
              AND count(q.withdrawn_at) = 0
           ORDER BY p.name, q.member""",
        hours,
    )
    names = await _names(settings, {row["member"] for row in rows})
    return [
        Problem(
            "withdrawals_stuck",
            f"{str(row['project_id'])[:8]}:{row['member']}",
            f"LinkedIn withdrew none of {names.get(row['member']) or _member(row['member'])}'s "
            f"old connection requests on {row['name']}",
            f"Tin tried {row['stuck']} in the last day. Until they go, unanswered requests pile "
            "up and slow the member's campaigns.",
            "read the receipts of operation linkedin_request_v1 whose key holds `:withdraw:`; a "
            "changed LinkedIn call needs a runner fix (linkedin_invitations).",
            clients=(row["name"],),
            event=True,
        )
        for row in rows
    ]


WARNED = {
    "challenge": "LinkedIn asked {who} to verify their account",
    "rate_limited": "LinkedIn asked {who} to slow down",
    "refused": "LinkedIn keeps refusing requests from {who}",
}
WARNED_DEFAULT = "LinkedIn refused a request from {who}"


async def sending_slowed(db, settings, *, hours: int = 24) -> list[Problem]:
    """What LinkedIn limited or warned a member about in the last day, and campaigns whose
    weekly target Tin set to a smaller share of the member's cap than before. One post each."""

    events = await db.pool.fetch(
        """WITH events AS (
               SELECT e.*, (e.detail->>'share')::float8 AS share,
                      lag((e.detail->>'share')::float8) OVER (
                          PARTITION BY e.member, e.kind ORDER BY e.at, e.id) AS share_before
               FROM linkedin_sending_events e
               WHERE e.kind IN ('limit_hit', 'warning', 'target_changed'))
           SELECT e.id, e.member, e.kind, e.at, e.detail->>'reason' AS reason,
                  e.detail->>'answer' AS answer, e.detail->>'why' AS why,
                  e.detail->>'target' AS target,
                  e.detail->>'cap' AS cap, s.projects, s.held_until
           FROM events e
           LEFT JOIN LATERAL (
               SELECT string_agg(p.name, ', ' ORDER BY p.name) AS projects,
                      max(x.paused_until) FILTER (WHERE x.paused_reason = 'limit') AS held_until
               FROM linkedin_sending x JOIN projects p ON p.id = x.project_id
               WHERE x.member = e.member AND x.enabled) s ON true
           WHERE e.at > now() - make_interval(hours => $1)
             AND (e.kind <> 'target_changed'
                  OR coalesce(e.share, 1) < coalesce(e.share_before, 1))
           ORDER BY e.at""",
        hours,
    )
    messages = await db.pool.fetch(
        """SELECT m.member, max(m.settled_at) AS at,
                  string_agg(DISTINCT p.name, ', ') AS projects
           FROM linkedin_messages m JOIN projects p ON p.id = m.project_id
           WHERE m.status = 'limit' AND m.settled_at > now() - make_interval(hours => $1)
           GROUP BY m.member, (m.settled_at AT TIME ZONE 'UTC')::date ORDER BY at""",
        hours,
    )
    names = await _names(settings, {row["member"] for row in (*events, *messages)})

    def account(row) -> str:
        name = names.get(row["member"]) or _member(row["member"])
        return f"{name} ({row['projects']})" if row["projects"] else name

    problems = []
    for row in events:
        who, fix = account(row), ""
        if row["kind"] == "limit_hit":
            title = f"LinkedIn's weekly limit stopped connection requests from {who}"
            until = row["held_until"]
            detail = (
                f"They wait until {until:%b} {until.day}, {until:%H:%M} UTC, then"
                if until is not None and until > datetime.now(UTC)
                else "Sending has been resumed;"
            ) + " campaigns ask at half pace for a week. Messages to connections still go."
            fix = (
                "nothing, unless this is a free LinkedIn account whose campaign adds a note. "
                "LinkedIn allows a few of those a month and refuses the rest the same way: take "
                "the note out."
            )
        elif row["kind"] == "warning":
            title = WARNED.get(row["reason"], WARNED_DEFAULT).format(who=who)
            detail = (
                "All their LinkedIn sending is paused until they resume it. Campaigns ask at "
                "half pace for a week after the warning."
            )
            fix = (
                "the member opens LinkedIn, clears anything it asks for, then presses Resume on "
                "their LinkedIn card in Tin."
            )
        else:
            title = f"Tin slowed connection requests from {who}"
            detail = (
                f"Campaigns ask {row['target']} people this week; the weekly cap is "
                f"{row['cap']}. Reason: {row['why'] or 'none kept'}"
            )
        if row["answer"]:
            detail += f" LinkedIn answered {row['answer']}."
        problems.append(
            Problem(
                "sending_slowed",
                str(row["id"]),
                title,
                detail,
                fix,
                event=True,
            )
        )
    for row in messages:
        problems.append(
            Problem(
                "sending_slowed",
                f"messages:{row['member']}",
                f"LinkedIn's limit stopped messages from {account(row)}",
                f"They wait {int(MESSAGES_HOLD.total_seconds() // 3600)} hours, then go on.",
                event=True,
            )
        )
    return problems


# Tin for Chrome saves a lost session again within a minute when Chrome is open and the member is
# still signed in there: such a drop needs nobody. A new connection gets its first session as fast,
# and the LinkedIn card says Finishing for as long (app.js LINKEDIN_FINISH_MS).
DROP_SETTLE_MINUTES = 10


async def linkedin_dropped(db, settings) -> list[Problem]:
    """Members whose saved LinkedIn session, read in the cloud, was lost and hasn't come back,
    or who connected without Tin ever getting one: news for a day, open until fixed. The runs
    fail the same way, and pairing alone looks like success. One who left the project,
    disconnected or reads only in their own Chrome isn't one. Sessions lost before Tin kept the
    time (session_lost_at) are left out."""

    rows = await db.pool.fetch(
        """SELECT c.connected_by_clerk_user_id AS member, p.name AS project,
                  c.configuration->'actor'->>'name' AS name,
                  c.id, c.configuration->>'session_generation' AS session, l.lost, l.since,
                  (SELECT count(*) FROM linkedin_requests q
                   WHERE q.project_id = c.project_id AND q.status = 'queued'
                     AND q.member = c.connected_by_clerk_user_id) AS waiting,
                  EXISTS (SELECT 1 FROM linkedin_sending s
                          WHERE s.project_id = c.project_id
                            AND s.member = c.connected_by_clerk_user_id AND s.enabled
                            AND s.paused_reason IS NOT NULL AND s.paused_until IS NULL) AS held
           FROM integration_connections c
           JOIN projects p ON p.id = c.project_id
           JOIN project_memberships m ON m.project_id = c.project_id
               AND m.clerk_user_id = c.connected_by_clerk_user_id
           CROSS JOIN LATERAL (
               SELECT s.lost, CASE WHEN s.lost
                          THEN (c.configuration->>'session_lost_at')::timestamptz
                          ELSE (c.configuration->'collection_permission'->>'confirmed_at')
                              ::timestamptz END AS since
               FROM (SELECT c.configuration->>'session_state' = 'reconnect' AS lost) s) l
           WHERE c.provider_key = 'network.linkedin' AND c.status = 'connected'
             AND coalesce(c.configuration->>'session_state', 'missing')
                 IN ('reconnect', 'missing')
             AND c.configuration->'collection_permission'->>'mode'
                 IN ('cloud_preferred', 'cloud_only')
             AND l.since <= now() - make_interval(mins => $1)
             AND EXISTS (SELECT 1 FROM connection_extension_devices d
                         WHERE d.connection_id = c.id AND d.revoked_at IS NULL)
           ORDER BY l.since, p.name""",
        DROP_SETTLE_MINUTES,
    )
    names = await _names(settings, {row["member"] for row in rows if not row["name"]})
    problems = []
    for row in rows:
        # LinkedIn's card gives the whole headline: "Ada Lovelace • 1st • Mathematician".
        name = (row["name"] or "").split("•")[0].strip()
        who = name or names.get(row["member"]) or _member(row["member"])
        since = row["since"].astimezone(UTC)
        when = f"{since:%b} {since.day}, {since:%H:%M} UTC"
        if row["lost"]:
            subject, title = row["session"], "LinkedIn dropped"
            detail = f"Signed out of LinkedIn since {when}. Reading and sending are paused."
            fix = "ask them to press Reconnect on the LinkedIn card in Integrations"
        else:
            # Trying again keeps the connection, so this is one issue, not one per try.
            subject, title = f"setup:{row['id']}", "LinkedIn setup didn't finish"
            detail = (
                f"Connected {when}, but Tin has no working LinkedIn session yet, so it can't "
                "read or send."
            )
            fix = (
                "ask them to press Finish setup on the LinkedIn card in Integrations, in the "
                "Chrome where they are signed in to LinkedIn"
            )
        if row["waiting"]:
            noun = "request is" if row["waiting"] == 1 else "requests are"
            detail += f" {row['waiting']} connection {noun} waiting."
        if row["held"]:
            # A send that met the lost session paused sending until the member resumes it.
            fix += ", then Resume on the same card to start sending again"
        problems.append(
            Problem(
                "linkedin_dropped",
                subject,
                f"{title}: {who}, {row['project']}",
                detail,
                f"{fix}.",
                clients=(row["project"],),
                urgent=bool(row["waiting"]),
                opens=_news(row["since"]),
            )
        )
    return problems


async def accepts_unposted(db, settings, *, hours: int = 24) -> list[Problem]:
    """Accepts on a managed client's project (invoiced) that had no channel to go to."""

    if getattr(settings, "rb2b_slack_project_id", None) is None:
        return []
    rows = await db.pool.fetch(
        """SELECT q.project_id, p.name, count(*) AS accepted
           FROM linkedin_requests q
           JOIN projects p ON p.id = q.project_id
           JOIN billing_accounts b ON b.workspace_id = p.workspace_id
           WHERE q.status = 'accepted' AND q.settled_at > now() - make_interval(hours => $1)
             AND b.funding = 'invoiced'
             AND NOT EXISTS (SELECT 1 FROM notification_channels n
                             WHERE n.project_id = q.project_id)
             AND NOT EXISTS (SELECT 1 FROM rb2b_hooks h WHERE h.project_id = q.project_id
                               AND h.slack_channel_id IS NOT NULL)
           GROUP BY q.project_id, p.name ORDER BY p.name""",
        hours,
    )
    return [
        Problem(
            "accepts_unposted",
            str(row["project_id"]),
            f"{row['accepted']} LinkedIn accepts on {row['name']} weren't posted",
            "The project has no notifications channel.",
            f"`tin-lite notifications-channel {row['project_id']} <channel id> --name "
            "tin-<client>-notifications`; accepts from the last day are posted then.",
            clients=(row["name"],),
            event=True,
        )
        for row in rows
    ]


async def notifications_refused(db, settings) -> list[Problem]:
    """Client notifications channels (accepts, RB2B visitors) whose latest post Slack refused."""

    rows = await db.pool.fetch(
        """SELECT * FROM (
               SELECT DISTINCT ON (s.channel_id) s.project_id, p.name, s.channel_id, s.status,
                      s.settled_at, coalesce(s.error_message, s.error_code) AS reason
               FROM rb2b_slack_posts s JOIN projects p ON p.id = s.project_id
               WHERE s.settled_at > now() - interval '14 days'
               ORDER BY s.channel_id, s.settled_at DESC) latest
           WHERE status = 'failed' ORDER BY name"""
    )
    return [
        Problem(
            "notify_refused",
            f"{str(row['project_id'])[:8]}:{row['channel_id']}",
            f"Slack refuses {row['name']}'s notifications",
            f"Channel {row['channel_id']}: {str(row['reason'] or 'no reason kept')[:200]}",
            "check the channel exists in Tin's Slack and Tin's app can post there, or set "
            "another (`tin-lite notifications-channel`).",
            clients=(row["name"],),
            opens=_news(row["settled_at"]),
        )
        for row in rows
    ]


class NumbersCheck:
    """Whether every project's outreach numbers add up, every NUMBERS_SECONDS: it reads each
    project's whole outreach, so the last answer counts in between."""

    __name__ = "numbers_agree"

    def __init__(self, interval: float = NUMBERS_SECONDS) -> None:
        self.interval = interval
        self.checked_at: float | None = None
        self.last: list[Problem] = []

    async def __call__(self, db, settings) -> list[Problem]:
        now = time.monotonic()
        if self.checked_at is None or now - self.checked_at >= self.interval:
            self.checked_at = now
            self.last = await numbers_agree(db, settings)
        return self.last


async def numbers_agree(db, settings) -> list[Problem]:
    """Projects whose outreach numbers don't add up (docs/outreach-numbers.md)."""

    rows = await db.pool.fetch(
        """SELECT p.id, p.name FROM projects p
           WHERE EXISTS (SELECT 1 FROM linkedin_requests q WHERE q.project_id = p.id)
              OR EXISTS (SELECT 1 FROM campaigns c WHERE c.project_id = p.id)
           ORDER BY p.name"""
    )
    problems = []
    for row in rows:
        # One snapshot, so someone enrolled between two of its reads isn't a disagreement.
        async with (
            db.pool.acquire() as conn,
            conn.transaction(isolation="repeatable_read", readonly=True),
        ):
            await conn.execute("SET LOCAL statement_timeout = '60s'")
            found = await outreach_numbers.disagreements(conn, row["id"], datetime.now(UTC))
        if found:
            problems.append(
                Problem(
                    "numbers",
                    str(row["id"]),
                    f"{row['name']}'s outreach numbers don't add up",
                    "; ".join(found),
                    "find the row outreach_numbers.py leaves out or counts twice before the "
                    "next daily post or weekly update goes out.",
                    clients=(row["name"],),
                    urgent=True,
                )
            )
    return problems


CHECKS = (
    *ops_checks.CHECKS,
    slack_refused,
    x_seeds_stopped,
    accept_reads,
    withdrawals_stuck,
    sending_slowed,
    linkedin_dropped,
    accepts_unposted,
    notifications_refused,
    NumbersCheck(),
)


# The watcher itself.

# Loops rest between passes. One found busy at every look for this long hangs, or is so slow
# that what it should do isn't done.
LOOP_BUSY = timedelta(hours=1)


def _resting(task: asyncio.Task) -> bool:
    """Whether a background loop sits in the sleep between its passes, the only wait its own
    frame makes; a read or a retry waits further down."""

    waits = getattr(task.get_coro(), "cr_await", None)
    return getattr(getattr(waits, "cr_code", None), "co_name", None) == "sleep"


class Watcher:
    """One process's watch: the checks with what they remember between passes, how often each
    crashed in a row, and since when each background loop has been busy."""

    def __init__(self, *, probe=None, checks=CHECKS, loops=None) -> None:
        self.checks = {
            "x_reader": probe or XProbe(),
            **{getattr(check, "__name__", str(check)): check for check in checks},
        }
        self.loops = loops or (lambda: [])
        self.crashes: dict[str, tuple[int, str]] = {}
        self.busy: dict[str, datetime] = {}

    def live_posts(self) -> set:
        blog = self.checks.get(ops_checks.BlogPosts.__name__)
        return set(getattr(blog, "live", ()))

    def itself(self, now: datetime) -> list[Problem]:
        problems = [
            Problem(
                "check_broken",
                name,
                f"The alert check {name} doesn't run",
                f"It crashed {count} times in a row: {error}. What it looks for goes unseen.",
                "read the journal for its traceback and fix the check (ops_watch, ops_checks).",
            )
            for name, (count, error) in sorted(self.crashes.items())
            if count >= 2
        ]
        for task in self.loops():
            name = task.get_name()
            if task is asyncio.current_task():
                continue
            if task.done():
                error = None if task.cancelled() else task.exception()
                detail = f"It ended: {type(error).__name__ if error else 'no error'}."
            elif _resting(task):
                self.busy.pop(name, None)
                continue
            else:
                since = self.busy.setdefault(name, now)
                if now - since < LOOP_BUSY:
                    continue
                detail = f"It hasn't finished a pass since {since:%H:%M} UTC."
            problems.append(
                Problem(
                    "loop_stopped",
                    name,
                    f"The background loop {name} stopped",
                    f"{detail} Nothing it does happens until Tin restarts.",
                    "read the journal, then run deploy by hand to restart; fix what ended it.",
                    urgent=True,
                )
            )
        return problems

    async def look(self, db, settings, now: datetime) -> dict[str, list[Problem]]:
        """What each check that ran sees, by its name."""

        seen: dict[str, list[Problem]] = {}
        for name, check in self.checks.items():
            try:
                async with asyncio.timeout(CHECK_SECONDS):
                    seen[name] = await check(db, settings)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one broken check never hides the others
                logger.exception("Ops check %s could not run.", name)
                self.crashes[name] = (self.crashes.get(name, (0, ""))[0] + 1, type(exc).__name__)
            else:
                self.crashes.pop(name, None)
        seen["watcher"] = self.itself(now)
        return seen

    async def sweep(self, db, slack, settings, *, now: datetime | None = None) -> dict:
        """One pass: look, keep the issues, tell Slack, send the digest when it is due."""

        if target(settings) is None:
            return {}
        now = now or datetime.now(UTC)
        await ops_issues.reconcile(
            db, await self.look(db, settings, now), now=now, known=self.checks
        )
        outcomes: dict = await ops_issues.publish(
            db,
            slack,
            target=lambda check: target(settings, check),
            tz=ops_issues.zone(settings),
            now=now,
        )
        try:
            digest = await ops_digest.post_due(db, slack, settings, now=now, live=self.live_posts())
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - /healthz/ops tells of a missing digest
            logger.exception("The ops digest could not be posted.")
            digest = "failed"
        if digest is not None:
            outcomes["digest"] = digest
        await ops_issues.beat(db, now=now, posted=outcomes.values())
        return outcomes


async def ops_watch_loop(runtime: Any, settings: Any, loops=None) -> None:
    if target(settings) is None:
        logger.info("Ops alerts are off: TIN_LITE_OPS_SLACK_CHANNEL or the host project is unset.")
        return
    watcher = Watcher(loops=loops)
    while True:
        try:
            await watcher.sweep(runtime.database, runtime.integrations.slack, settings)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one bad pass never stops the next
            logger.exception("Ops checks could not run this time.")
        await asyncio.sleep(LOOP_SECONDS)
