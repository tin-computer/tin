"""AI answers measured: one message in a client's main channel each time Tin asks the project's
AI Visibility questions again.

It says in what share of the answers AI assistants mention the client, against the measurement
before it, and shows both shares over time in an image. When the panel holds more questions than
the time before, a line says what was added and how often those answers recommend the client.

The numbers are the ones the AI Visibility page shows: the stored weeks (ai_visibility_weeks),
answers with web search, scored questions only. A date is the Monday of the measurement's week,
as on the page.

Off until an operator turns it on (main_channel.AI_ANSWERS). The poller posts a project's
newest measurement once (`ai-answers:<run id>`), and only one that finished after the main
channel was last changed and within RECENT_HOURS, so turning it on never posts old ones.

The image is kept and served the way a blog post's screenshots are (blog_announce), because
Tin's Slack app can't upload files. Without an image the message posts all the same.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Any
from uuid import UUID

from tin_lite import blog_announce, main_channel, rb2b_slack
from tin_lite.ai_visibility import AIVisibilityStore, Report
from tin_lite.domain import AI_VISIBILITY_WORKFLOW_NAME
from tin_lite.main_channel_ai_chart import Measured, day_label, render
from tin_lite.product_urls import dashboard_url
from tin_lite.slack_connection import REFUSED

logger = logging.getLogger(__name__)
RECENT_HOURS = 48
# The engine kind the AI Visibility page shows: answers with web search.
KIND = "web"
IMAGE = "ai-answers.png"


def measured(weeks: list[dict[str, Any]]) -> list[Measured]:
    """The stored weeks as measurements, oldest first; one without answers is left out."""

    found = []
    for week in weeks:
        totals = week[KIND]
        if not totals["answers"]:
            continue
        found.append(
            Measured(
                day=date.fromisoformat(week["week_start"]),
                mentioned=round(100 * totals["mentioned"] / totals["answers"]),
                recommended=round(100 * totals["recommended"] / totals["answers"]),
            )
        )
    return found


def headline(name: str, history: list[Measured]) -> str:
    now = history[-1]
    said = f"AI assistants mention {name} in {now.mentioned}% of answers"
    if len(history) < 2:
        return said
    before = history[-2]
    day = day_label(before.day)
    if now.mentioned == before.mentioned:
        return f"{said}, the same as on {day}"
    way = "up" if now.mentioned > before.mentioned else "down"
    return f"{said}, {way} from {before.mentioned}% on {day}"


def whats_new(name: str, report: Report, before: Report | None) -> str | None:
    """What was added when the panel grew, else None. Questions are matched by their words, as
    the panel's own revisions match them (ai_visibility_panel); unscored ones don't count."""

    if before is None:
        return None
    asked = [q for q in report.questions if q.in_score]
    earlier = {q.text.casefold() for q in before.questions if q.in_score}
    added = [q for q in asked if q.text.casefold() not in earlier]
    if not added or len(asked) <= len(earlier):
        return None
    groups = {q.group for q in added}
    topic = ""
    if len(groups) == 1:
        topic = next(g.title for g in report.groups if g.key in groups).strip(" .:?!")
    one = len(added) == 1
    if topic:
        what = f"{'a question' if one else 'questions'} on {topic}"
    else:
        what = f"{len(added)} question{'' if one else 's'}"
    said = f"we added {what}."
    ids = {q.id for q in added}
    engines = {e.key for e in report.engines if e.kind == KIND}
    outcomes = [
        a.outcome
        for a in report.answers
        if a.question in ids and a.engine in engines and a.outcome != "no_answer"
    ]
    if outcomes:
        share = round(100 * outcomes.count("recommended") / len(outcomes))
        said += f" {name} is recommended in {share}% of {'its answers' if one else 'those'}."
    return said


def message(
    *,
    name: str,
    history: list[Measured],
    new: str | None,
    image_url: str | None,
    open_url: str,
) -> dict:
    said = headline(name, history)
    blocks = [rb2b_slack._section(f"*{rb2b_slack._escape(said)}*")]
    if image_url:
        now = history[-1]
        blocks.append(
            {
                "type": "image",
                "image_url": image_url,
                "alt_text": f"Mentioned in {now.mentioned}% of answers, recommended in "
                f"{now.recommended}%, with a bar per measurement",
            }
        )
    if new:
        blocks.append(rb2b_slack._section(f"*What's new:* {rb2b_slack._escape(new)}"))
    blocks.append(
        {
            "type": "actions",
            "elements": [rb2b_slack._button("Open in Tin", open_url, "ai_visibility")],
        }
    )
    return {"text": rb2b_slack._escape(said), "blocks": blocks}


async def _image_url(db, settings, *, run_id: UUID, project_id: UUID, history) -> str | None:
    """Where Slack reads the chart, or None when it can't be drawn or kept."""

    try:
        png = await asyncio.to_thread(render, history)
        kept = await blog_announce.keep(
            db.pool, run_id=run_id, project_id=project_id, shots=[(IMAGE, png)]
        )
        base = settings.switchboard_public_url.rstrip("/")
        return f"{base}/api/procedure-screenshots/{kept[0][1]}.png"
    except Exception:  # noqa: BLE001 - the message goes out without its image
        logger.exception("The AI answers chart could not be made.")
        return None


async def _newest(db, project_id: UUID):
    """The project's newest finished measurement that may post, unless it already did. A run
    that skipped its week stored none, so it has no `week` receipt and is never one."""

    return await db.pool.fetchrow(
        """SELECT * FROM (
               SELECT r.id, week.result->>'week_start' AS week, p.name,
                      (panel.result->>'panel')::jsonb->'brand'->>'name' AS brand
               FROM main_channels m
               JOIN projects p ON p.id = m.project_id
               JOIN workflow_runs r ON r.project_id = m.project_id
               JOIN effect_receipts week ON week.status = 'completed'
                AND week.execution_key = r.id::text || ':ai_visibility:week'
               LEFT JOIN effect_receipts panel ON panel.status = 'completed'
                AND panel.execution_key = r.id::text || ':ai_visibility:panel'
               WHERE m.project_id = $1 AND r.executor = $2 AND r.status = 'succeeded'
                 AND r.finished_at > m.updated_at
                 AND r.finished_at > now() - make_interval(hours => $3)
               ORDER BY r.finished_at DESC, r.id LIMIT 1) newest
           WHERE NOT EXISTS (
               SELECT 1 FROM rb2b_slack_posts s
               WHERE s.project_id = $1 AND s.post_key = 'ai-answers:' || newest.id::text
                 AND NOT (s.status = 'failed'
                          AND s.created_at > now() - make_interval(hours => $4)))""",
        project_id,
        AI_VISIBILITY_WORKFLOW_NAME,
        RECENT_HOURS,
        rb2b_slack.RETRY_HOURS,
    )


async def _post_newest(runtime: Any, settings: Any, project_id: UUID) -> bool:
    db = runtime.database
    run = await _newest(db, project_id)
    if run is None:
        return False
    store = AIVisibilityStore(db)
    week = date.fromisoformat(run["week"])
    history = [m for m in measured(await store.weeks(project_id)) if m.day <= week]
    if not history or history[-1].day != week:
        return False  # No engine with web search answered, so there is no share to tell.
    report = await store.report(project_id, week)
    before = await store.report(project_id, history[-2].day) if len(history) > 1 else None
    name = run["brand"] or run["name"]
    parts = {
        "name": name,
        "history": history,
        "new": whats_new(name, report, before) if report else None,
        "open_url": f"{dashboard_url(settings)}/ai-visibility?project={project_id}",
    }
    image_url = await _image_url(
        db, settings, run_id=run["id"], project_id=project_id, history=history
    )
    post = {
        "project_id": project_id,
        "kind": main_channel.AI_ANSWERS,
        "key": f"ai-answers:{run['id']}",
    }
    outcome = await main_channel.post(
        runtime, settings, body=message(**parts, image_url=image_url), **post
    )
    if outcome == "failed" and image_url:
        refused = await db.pool.fetchval(
            "SELECT error_message FROM rb2b_slack_posts WHERE project_id = $1 AND post_key = $2",
            project_id,
            post["key"],
        )
        if REFUSED["invalid_blocks"] in (refused or ""):
            # Slack refuses the whole message when it can't read the image.
            outcome = await main_channel.post(
                runtime, settings, body=message(**parts, image_url=None), **post
            )
    return outcome == "sent"


async def post_measured(runtime: Any, settings: Any) -> int:
    """Post every project's newest measurement that hasn't posted. Returns how many did."""

    posted = 0
    for project_id in await main_channel.projects(
        runtime.database, settings, main_channel.AI_ANSWERS
    ):
        try:
            posted += await _post_newest(runtime, settings, project_id)
        except Exception:  # noqa: BLE001 - one project's trouble never stops the others
            logger.exception("AI answers for project %s could not be posted.", project_id)
    return posted
