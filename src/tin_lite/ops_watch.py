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
- X List seedings that stopped or ended unknown.

Posts go through intel_slack.send, which records each key before Slack is called, so a post is
never sent twice and a restart never repeats a day's alert. Nothing here raises into a run.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from tin_lite import intel_slack, x_web

logger = logging.getLogger(__name__)

LOOP_SECONDS = 300
X_PROBE_SECONDS = 600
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

    def key(self, day: str) -> str:
        return f"ops:{self.check}:{self.subject}:{day}"[:100]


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


CHECKS = (runs_failed_internally, slack_refused, x_seeds_stopped)


# Posting.


def target(settings) -> tuple[UUID, str] | None:
    poster = getattr(settings, "intel_host_project_id", None)
    channel = getattr(settings, "ops_slack_channel", None)
    if poster is None or not channel:
        return None
    return poster, channel


async def report(db, slack, settings, problems: list[Problem], *, day: str) -> dict[str, str]:
    """Post each problem once for the day. Returns each key's outcome."""
    where = target(settings)
    outcomes: dict[str, str] = {}
    if where is None:
        return outcomes
    poster, channel = where
    for problem in problems:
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
