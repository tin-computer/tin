"""Tell Tin's team in Slack when something only an operator can fix has broken on this
deployment (docs/ops-alerts.md).

Founders see their own failures in the product. Some failures are Tin's alone and, until now,
showed only in the journal: the X reader's session ended on 2026-12-09 and every client's daily
brief read no X for two days before anyone noticed. A background loop in the main process looks
every few minutes and posts each problem once a day to TIN_LITE_OPS_SLACK_CHANNEL, through the
host project's Slack (Tin's own app), with what to do about it:

- the X reader: a fresh probe of the configured session every ten minutes, posted when it
  breaks (again each day it stays broken) and once more when it is back;
- runs that failed for a reason of Tin's own (`error_kind` internal), by workflow;
- Tin's own Slack posts (client briefs, the world summary) that Slack refused;
- X List seedings that stopped or ended unknown;
- old connection requests LinkedIn won't let Tin withdraw (linkedin_withdrawals.py);
- a member's LinkedIn sending that LinkedIn limited or warned about, and campaigns whose week
  Tin slowed down (linkedin_sending_events), each once, when it happens;
- a member's LinkedIn that dropped: Tin lost their saved session, so reading and sending stop
  until they reconnect. Once per saved session, to TIN_LITE_LINKEDIN_DROPS_SLACK_CHANNEL when
  that is set. A member who connected but whose session never arrived is told of the same way;
- LinkedIn accepts (linkedin_accepts.py): a member with connection requests waiting whose
  quick read of who accepted hasn't worked for a day, a daily read that failed, accepts on a
  managed client's project with no notifications channel to post them to, and the
  notifications posts Slack refused;
- outreach numbers that don't add up on a project (outreach_numbers.disagreements), looked at
  every six hours: a count the client reads would be wrong.

Posts go through intel_slack.send, which records each key before Slack is called, so a post is
never sent twice and a restart never repeats a day's alert. Nothing here raises into a run.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from tin_lite import intel_slack, linkedin_requests, outreach_numbers, x_web
from tin_lite.linkedin_messages_store import LIMIT_HOLD as MESSAGES_HOLD

logger = logging.getLogger(__name__)

LOOP_SECONDS = 300
X_PROBE_SECONDS = 600
NUMBERS_SECONDS = 6 * 3600
DETAIL_LIMIT = 300
# Reader failures an operator fixes (new cookies, new query IDs); the rest pass on their own.
X_OPERATOR_KINDS = frozenset({"session", "changed"})


@dataclass(frozen=True)
class Problem:
    check: str  # a short stable name: x_reader, run_internal, slack_refused, x_seed
    subject: str  # what it is about, stable within a day: a workflow key, a channel, a row id
    title: str
    detail: str
    fix: str = ""
    # The day it happened, for something that happens once: posted once, not again the next day.
    day: str | None = None

    def key(self, day: str) -> str:
        return f"ops:{self.check}:{self.subject}:{self.day or day}"[:100]


def message(problem: Problem) -> dict:
    text = intel_slack.cut(f"{problem.title}: {problem.detail}", intel_slack.TEXT_LIMIT)
    blocks = [
        intel_slack.section(
            f"*{intel_slack.escape(problem.title)}*\n"
            + intel_slack.escape(intel_slack.cut(problem.detail, DETAIL_LIMIT))
        ),
    ]
    if problem.fix:
        blocks.append(intel_slack.context("To fix: " + intel_slack.escape(problem.fix)))
    return {"text": intel_slack.plain(text), "blocks": blocks}


# The checks. Each returns the problems it sees now; an empty list means all is well.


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
                "unset",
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
            return []
        effect = (
            "Until it is fixed, no client brief reads its X List, blog runs can't search X and "
            "X List seeding can't run."
        )
        if exc.verify:
            return [
                Problem(
                    "x_reader",
                    "verify",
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
                exc.kind,
                "X reader is down",
                f"{str(exc)[:200]}. {effect}",
                fix,
            )
        ]
    return []


async def runs_failed_internally(db, settings, *, hours: int = 24) -> list[Problem]:
    rows = await db.pool.fetch(
        """SELECT w.key, count(*) AS failed, max(r.finished_at) AS last,
                  (array_agg(r.id ORDER BY r.finished_at DESC))[1:3] AS runs,
                  (array_agg(coalesce(r.error_detail, r.error_message)
                             ORDER BY r.finished_at DESC))[1] AS detail
           FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id
           WHERE r.status = 'failed' AND r.error_kind = 'internal'
             AND r.finished_at > now() - make_interval(hours => $1)
           GROUP BY w.key ORDER BY w.key""",
        hours,
    )
    problems = []
    for row in rows:
        runs = ", ".join(str(run)[:8] for run in row["runs"])
        count = row["failed"]
        noun = "run" if count == 1 else "runs"
        problems.append(
            Problem(
                "run_internal",
                row["key"],
                f"{row['key']}: {count} {noun} failed on Tin's side",
                f"Latest ({runs}): {(row['detail'] or 'no detail kept')[:200]}",
                "read the run's error_detail and the journal, fix the cause, then rerun.",
            )
        )
    return problems


async def slack_refused(db, settings, *, hours: int = 24) -> list[Problem]:
    rows = await db.pool.fetch(
        """SELECT channel_id, count(*) AS failed,
                  (array_agg(coalesce(error_message, error_code) ORDER BY settled_at DESC))[1]
                      AS reason
           FROM intel_slack_posts
           WHERE status = 'failed' AND post_key NOT LIKE 'ops:%'
             AND settled_at > now() - make_interval(hours => $1)
           GROUP BY channel_id ORDER BY channel_id""",
        hours,
    )
    return [
        Problem(
            "slack_refused",
            row["channel_id"],
            f"Slack refused {row['failed']} of Tin's posts to channel {row['channel_id']}",
            str(row["reason"] or "no reason kept")[:200],
            "add Tin's app to the channel or set the right one (`tin-lite intel-channel`); a "
            "post Slack refused is tried again for a few hours.",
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
    (or never has), and daily reads that failed in the last day."""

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
                )
            )
        failed = row["daily_failed_at"]
        if (
            failed is not None
            and failed > datetime.now(UTC) - timedelta(hours=24)
            and (row["daily_ok_at"] is None or row["daily_ok_at"] < failed)
            and row["daily_reason"] not in ("session", "session_expired", "unread")
        ):
            problems.append(
                Problem(
                    "accept_daily",
                    subject,
                    f"The daily read of who accepted failed for {who}",
                    f"Reason: {row['daily_reason']}. Declines and withdrawals aren't seen "
                    "until it works; accepts still come from the quick read.",
                    READ_FIX.get(row["daily_reason"], READ_FIX_DEFAULT),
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
        )
        for row in rows
    ]


WARNED = {
    "challenge": "LinkedIn asked {who} to verify their account",
    "rate_limited": "LinkedIn asked {who} to slow down",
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
                  e.detail->>'why' AS why, e.detail->>'target' AS target,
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
        problems.append(
            Problem(
                "sending_slowed",
                str(row["id"]),
                title,
                detail,
                fix,
                day=row["at"].astimezone(UTC).date().isoformat(),
            )
        )
    for row in messages:
        problems.append(
            Problem(
                "sending_slowed",
                f"messages:{row['member']}",
                f"LinkedIn's limit stopped messages from {account(row)}",
                f"They wait {int(MESSAGES_HOLD.total_seconds() // 3600)} hours, then go on.",
                day=row["at"].astimezone(UTC).date().isoformat(),
            )
        )
    return problems


# Tin for Chrome saves a lost session again within a minute when Chrome is open and the member is
# still signed in there: such a drop needs nobody. A new connection gets its first session as fast,
# and the LinkedIn card says Finishing for as long (app.js LINKEDIN_FINISH_MS).
DROP_SETTLE_MINUTES = 10


async def linkedin_dropped(db, settings, *, hours: int = 24) -> list[Problem]:
    """Members whose saved LinkedIn session, read in the cloud, was lost in the last day and
    hasn't come back, or who connected in the last day without Tin ever getting one: the runs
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
             AND l.since > now() - make_interval(hours => $1)
             AND l.since <= now() - make_interval(mins => $2)
             AND EXISTS (SELECT 1 FROM connection_extension_devices d
                         WHERE d.connection_id = c.id AND d.revoked_at IS NULL)
           ORDER BY l.since, p.name""",
        hours,
        DROP_SETTLE_MINUTES,
    )
    names = await _names(settings, {row["member"] for row in rows if not row["name"]})
    problems = []
    for row in rows:
        who = row["name"] or names.get(row["member"]) or _member(row["member"])
        since = row["since"].astimezone(UTC)
        when = f"{since:%b} {since.day}, {since:%H:%M} UTC"
        if row["lost"]:
            subject, title = row["session"], "LinkedIn dropped"
            detail = f"Signed out of LinkedIn since {when}. Reading and sending are paused."
            fix = "ask them to press Reconnect on the LinkedIn card in Integrations"
        else:
            # Trying again keeps the connection, so this is once a day, not once per try.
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
                day=since.date().isoformat(),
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
        )
        for row in rows
    ]


async def notifications_refused(db, settings, *, hours: int = 24) -> list[Problem]:
    """Posts to client notifications channels (accepts, RB2B visitors) Slack refused."""

    rows = await db.pool.fetch(
        """SELECT s.project_id, p.name, s.channel_id, count(*) AS failed,
                  (array_agg(coalesce(s.error_message, s.error_code)
                             ORDER BY s.settled_at DESC))[1] AS reason
           FROM rb2b_slack_posts s JOIN projects p ON p.id = s.project_id
           WHERE s.status = 'failed' AND s.settled_at > now() - make_interval(hours => $1)
           GROUP BY s.project_id, p.name, s.channel_id ORDER BY p.name""",
        hours,
    )
    return [
        Problem(
            "notify_refused",
            f"{str(row['project_id'])[:8]}:{row['channel_id']}",
            f"Slack refused {row['failed']} of {row['name']}'s notifications posts to "
            f"{row['channel_id']}",
            str(row["reason"] or "no reason kept")[:200],
            "check the channel exists in Tin's Slack and Tin's app can post there, or set "
            "another (`tin-lite notifications-channel`).",
        )
        for row in rows
    ]


async def weekly_updates_held(db, settings, *, hours: int = 24) -> list[Problem]:
    """Weekly updates set to post on their own that didn't: nobody is watching Decisions for
    them. A failure on Tin's side is runs_failed_internally's."""
    rows = await db.pool.fetch(
        """SELECT r.id, p.name, r.status, r.error_message, d.explanation
           FROM workflow_runs r JOIN projects p ON p.id = r.project_id
           LEFT JOIN run_decisions d ON d.run_id = r.id AND d.status = 'pending'
           WHERE r.executor = 'client.weekly_update' AND r.input->>'posting' = 'automatic'
             AND ((r.status = 'needs_input'
                   AND r.review_requested_at > now() - make_interval(hours => $1))
               OR (r.status = 'failed' AND r.error_kind IS DISTINCT FROM 'internal'
                   AND r.finished_at > now() - make_interval(hours => $1)))
           ORDER BY p.name, r.created_at""",
        hours,
    )
    problems = []
    for row in rows:
        waits = row["status"] == "needs_input"
        reason = (row["explanation"] if waits else row["error_message"]) or "no reason kept"
        problems.append(
            Problem(
                "weekly_held",
                str(row["id"]),
                f"{row['name']}'s weekly update "
                f"{'waits in Decisions' if waits else 'failed'} instead of posting",
                reason[:200],
                "open the client's Decisions, fix update.md if it needs it, and approve."
                if waits
                else "fix the cause, then start the client's weekly update again.",
            )
        )
    return problems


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
                )
            )
    return problems


CHECKS = (
    runs_failed_internally,
    slack_refused,
    x_seeds_stopped,
    accept_reads,
    withdrawals_stuck,
    sending_slowed,
    linkedin_dropped,
    accepts_unposted,
    notifications_refused,
    weekly_updates_held,
    NumbersCheck(),
)


# Posting.


def target(settings, check: str | None = None) -> tuple[UUID, str] | None:
    """Tin's Slack and the channel a check posts to; None when alerts are off, which the ops
    channel alone decides."""
    poster = getattr(settings, "intel_host_project_id", None)
    channel = getattr(settings, "ops_slack_channel", None)
    if poster is None or not channel:
        return None
    if check == "linkedin_dropped":
        channel = getattr(settings, "linkedin_drops_slack_channel", None) or channel
    return poster, channel


async def report(db, slack, settings, problems: list[Problem], *, day: str) -> dict[str, str]:
    """Post each problem once for the day. Returns each key's outcome."""
    outcomes: dict[str, str] = {}
    if target(settings) is None:
        return outcomes
    for problem in problems:
        poster, channel = target(settings, problem.check)
        key = problem.key(day)
        try:
            outcomes[key] = await intel_slack.send(
                db,
                slack,
                poster_project_id=poster,
                project_id=None,
                key=key,
                channel_id=channel,
                body=message(problem),
            )
        except Exception:  # noqa: BLE001 - an alert never stops the next one
            logger.exception("Ops alert %s could not be posted.", problem.check)
            outcomes[key] = "failed"
        if outcomes[key] != "already":
            logger.warning("ops alert %s (%s): %s", key, outcomes[key], problem.title)
    return outcomes


X_DOWN = "ops:x_reader:"
X_BACK = "ops:x_reader_ok:"


async def report_x(db, slack, settings, problems: list[Problem], *, day: str) -> dict[str, str]:
    """The X reader's alerts. A break is posted when it starts and again each UTC day it lasts;
    once the probe passes, a post says the reader is back. A break after that, the same day, is
    a new alert (`<day>.2`, `<day>.3`): X can hold the account again an hour after it was
    verified. Every key is the same in every app slot, so nothing posts twice."""
    where = target(settings)
    if where is None:
        return {}
    rows = await db.pool.fetch(
        """SELECT d.post_key,
                  EXISTS (SELECT 1 FROM intel_slack_posts b
                          WHERE b.channel_id = d.channel_id
                            AND b.post_key = $3 || substr(d.post_key, $4)) AS back
           FROM intel_slack_posts d
           WHERE d.channel_id = $1 AND left(d.post_key, $4 - 1) = $2 AND d.status <> 'failed'
             AND d.created_at > now() - interval '3 days'
           ORDER BY d.created_at DESC""",
        where[1],
        X_DOWN,
        X_BACK,
        len(X_DOWN) + 1,
    )
    latest = rows[0] if rows else None
    if not problems:
        if latest is None or latest["back"]:
            return {}
        subject, mark = latest["post_key"][len(X_DOWN) :].split(":", 1)
        back = Problem(
            "x_reader_ok",
            subject,
            "X reader is back",
            "Briefs and blog runs read X again. Runs while it was down went without X.",
        )
        return await report(db, slack, settings, [back], day=mark)
    marks = [row["post_key"].rsplit(":", 1)[-1] for row in rows]
    today = {mark for mark in marks if mark.split(".", 1)[0] == day}
    if latest is not None and not latest["back"] and marks[0] in today:
        mark = marks[0]  # the break already posted today, still going
    else:
        mark = day if not today else f"{day}.{len(today) + 1}"
    return await report(db, slack, settings, problems, day=mark)


async def sweep(db, slack, settings, *, probe=x_reader, checks=CHECKS, now=None) -> dict:
    day = (now or datetime.now(UTC)).date().isoformat()
    outcomes: dict[str, str] = {}
    try:
        outcomes |= await report_x(db, slack, settings, await probe(db, settings), day=day)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - a broken probe never hides the other checks
        logger.exception("Ops check x_reader could not run.")
    problems: list[Problem] = []
    for check in checks:
        try:
            problems.extend(await check(db, settings))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one broken check never hides the others
            logger.exception("Ops check %s could not run.", getattr(check, "__name__", check))
    outcomes |= await report(db, slack, settings, problems, day=day)
    return outcomes


async def ops_watch_loop(runtime: Any, settings: Any) -> None:
    if target(settings) is None:
        logger.info("Ops alerts are off: TIN_LITE_OPS_SLACK_CHANNEL or the host project is unset.")
        return
    probe = XProbe()
    while True:
        try:
            await sweep(runtime.database, runtime.integrations.slack, settings, probe=probe)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one bad pass never stops the next
            logger.exception("Ops checks could not run this time.")
        await asyncio.sleep(LOOP_SECONDS)
