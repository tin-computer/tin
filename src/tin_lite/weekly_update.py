"""A client's weekly update in Slack (`client.weekly_update`), docs/weekly-client-update.md.

Every Monday, for the Monday to Sunday that just ended, Tin posts one message to the client's
channel: a header, one image with two 13-week charts (website visits and warm leads unless the
client's config says otherwise), the week's highlights and one or two lowlights; and in its
thread, the work the team did that week. It replaces the weekly visitor journeys and traffic
reports the team used to send.

Code reads the week first (weekly_update_pack): Search Console, overall and in Google's AI
features; Tin Analytics; PostHog's key events; People's warm leads; the Work board, the log
and Tin's runs; the client's last calls. It writes that pack beside the week's update in the
project's files. A writer agent (`client.weekly_update_writer`, Antigravity on Gemini 4 Neon)
reads the pack and the project's files, reads more through the run's Search Console, PostHog
and Tin Analytics connections when it needs to, and writes the update. Code checks what it
wrote, draws the chart from the pack's own numbers and posts to the channels the saved
workflow names. Nobody reviews it first: it posts as soon as it is written.

This module is the definition and the pure parts: the week, the chart's numbers, reading and
checking the writer's update, and the Slack and Markdown it becomes.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from tin_lite.workflow_diagrams import DiagramEdge, DiagramNode, WorkflowDiagram

KEY = "client.weekly_update"
WRITER_KEY = "client.weekly_update_writer"
WORKFLOW_ID = UUID("5b33d4c9-c33d-4be8-88ba-cfec2c229855")
WRITER_WORKFLOW_ID = UUID("c4432565-e8ef-4ec4-b95c-8bc790601d4a")
VERSION_LABEL = "1.0.0"
WRITER_VERSION_LABEL = "1.0.0"
DEFAULT_SCHEDULE = {"cadence": "weekly", "weekdays": ["monday"], "local_time": "08:00"}
POLICY = {"version": "weekly-update-v1"}

WEEKS = 13
FOLDER = "reports/weekly-update/{week}"
PACK = "pack"
CONFIG_PATH = "reports/weekly-update/config.json"
# The writer's own document: the update as Markdown with its JSON in one fenced block.
WRITER_OUTPUT_TEMPLATE = "reports/weekly-update/{run_id}.md"
WRITER_MAX_BYTES = 120_000
UPDATE_NAMES = ("update.md", "update.json")
LIMITS = {"update.md": 60_000, "update.json": 60_000}
# The chart image is served from Tin for Slack (blog_announce.keep); Files keep its numbers.
CHART_MAX_BYTES = 2_000_000

INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "project_id": {"type": "string", "format": "uuid"},
        "post": {
            "type": "boolean",
            "default": True,
            "title": "Post to Slack",
            "description": "Post the update to the Slack channels this saved workflow names. "
            "Off, it is written to Files only.",
        },
        "week_of": {
            "type": "string",
            "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
            "title": "Optional week",
            "description": "Any day of the Monday to Sunday week to report. Empty: the last "
            "full week.",
        },
    },
    "required": ["project_id"],
}

WRITER_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "project_id": {"type": "string", "format": "uuid"},
        "parent_run_id": {"type": "string", "format": "uuid"},
        "week_start": {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"},
        "client_name": {"type": "string", "minLength": 1, "maxLength": 100},
    },
    "required": ["project_id", "parent_run_id", "week_start"],
}

# What the chart can show. Each is one weekly number the pack holds for 13 weeks.
METRICS: dict[str, str] = {
    "visits": "Website visits",
    "warm_leads": "Warm leads",
    "posthog_visitors": "Website visitors",
    "google_clicks": "Google clicks",
    "google_impressions": "Google impressions",
    "ai_feature_impressions": "Google AI impressions",
    "assistant_visits": "Visits from AI assistants",
    "linkedin_impressions": "LinkedIn impressions",
}
DEFAULT_CONFIG: dict[str, Any] = {
    "chart": ["visits", "warm_leads"],
    # Below this 12-week average a change is said in numbers, never as a percentage.
    "small_base": 20,
    # PostHog events that are a booked call, a form, a signup; empty: Tin looks for them.
    "conversion_events": [],
    # The day Tin started working with the client, for "since we started"; empty: the
    # client's start on the Work board.
    "started_on": None,
}

TITLE = "Post the weekly client update"
DESCRIPTION = (
    "Every Monday, post the client's week in their Slack: one image with two 13-week charts "
    "(website visits and warm leads unless reports/weekly-update/config.json picks others), "
    "the week's highlights, one or two lowlights, and the work the team did in a thread. "
    "Tin reads the week first: Search Console, overall and in Google's AI Overviews and AI "
    "Mode, Tin Analytics, PostHog's key events, People's warm leads, the Work board, the log, "
    "Tin's runs and the client's last calls. A writer agent finds the wins and writes the "
    "update, reading more from the same connections when it needs to. Tin checks it, draws "
    "the chart from its own numbers and posts it to the channels this saved workflow names, "
    "with no review. The update, the chart's numbers and the week's data stay in "
    "reports/weekly-update/<Monday>/."
)
WRITER_TITLE = "Write the weekly client update"
WRITER_DESCRIPTION = (
    "The writer inside Post the weekly client update: reads the week's data and the project's "
    "files, traces wins back to the work that brought them, and writes the update. Started by "
    "Post the weekly client update, never on its own."
)

PRESENTATION = WorkflowDiagram(
    direction="TD",
    nodes=(
        DiagramNode("week", "store", "Every Monday", "the Monday to Sunday that just ended"),
        DiagramNode("read", "step", "Read the week", "Search Console, site, PostHog, People"),
        DiagramNode("work", "store", "The team's week", "Work board, log, runs and calls"),
        DiagramNode("pack", "store", "The week's data", "13 weeks of numbers, in Files"),
        DiagramNode("writer", "step", "The writer finds the wins", "and reads more when needed"),
        DiagramNode("check", "step", "Tin checks the update", "and draws the chart"),
        DiagramNode("files", "receipt", "The update in Files", "reports/weekly-update"),
        DiagramNode("slack", "surface", "Posted in Slack", "work done in its thread"),
    ),
    edges=(
        DiagramEdge("week", "read"),
        DiagramEdge("week", "work"),
        DiagramEdge("read", "pack", label="a missing source is noted"),
        DiagramEdge("work", "pack"),
        DiagramEdge("pack", "writer"),
        DiagramEdge("writer", "check"),
        DiagramEdge("check", "files"),
        DiagramEdge("files", "slack", label="the saved workflow's channels"),
    ),
)

WRITER_PRESENTATION = WorkflowDiagram(
    direction="TD",
    nodes=(
        DiagramNode("pack", "store", "The week's data", "and the project's files"),
        DiagramNode("more", "surface", "Search Console and analytics", "read when needed"),
        DiagramNode("wins", "step", "Find the wins", "traced to the work behind them"),
        DiagramNode("write", "step", "Write the update", "highlights, lowlights, work done"),
        DiagramNode("doc", "receipt", "The update", "checked by Tin before it posts"),
    ),
    edges=(
        DiagramEdge("pack", "wins"),
        DiagramEdge("more", "wins"),
        DiagramEdge("wins", "write"),
        DiagramEdge("write", "doc"),
    ),
)


# The week.


def week_of(today: date, asked: str | None = None) -> date:
    """The Monday of the week to report: the week holding `asked`, else the last full week
    before `today` (a Monday run reports the week that ended the day before)."""
    if asked:
        day = date.fromisoformat(asked)
        return day - timedelta(days=day.weekday())
    this_monday = today - timedelta(days=today.weekday())
    return this_monday - timedelta(days=7)


def weeks(start: date, count: int = WEEKS) -> list[tuple[date, date]]:
    """`count` Monday to Sunday weeks ending with the one starting `start`, oldest first."""
    return [
        (start - timedelta(days=7 * back), start - timedelta(days=7 * back) + timedelta(days=6))
        for back in range(count - 1, -1, -1)
    ]


def folder(start: date) -> str:
    return FOLDER.format(week=start.isoformat())


def pack_path(start: date, name: str) -> str:
    return f"{folder(start)}/{PACK}/{name}"


def update_paths(start: date) -> dict[str, str]:
    return {name: f"{folder(start)}/{name}" for name in UPDATE_NAMES}


def short_day(day: date) -> str:
    return f"{day:%b} {day.day}"


def header(client: str, start: date) -> str:
    return f"{client}, week of {short_day(start)}"


def config(raw: bytes | None) -> tuple[dict[str, Any], str | None]:
    """The client's config over the defaults, and a sentence when part of it was ignored."""
    found = dict(DEFAULT_CONFIG)
    if not raw:
        return found, None
    try:
        value = json.loads(raw)
    except ValueError:
        return found, f"{CONFIG_PATH} is not JSON; Tin used its defaults"
    if not isinstance(value, dict):
        return found, f"{CONFIG_PATH} is not an object; Tin used its defaults"
    problems = []
    chart = value.get("chart")
    if chart is not None:
        if (
            isinstance(chart, list)
            and len(chart) == 2
            and all(isinstance(m, str) and m in METRICS for m in chart)
        ):
            found["chart"] = list(chart)
        else:
            problems.append("chart must name two of " + ", ".join(METRICS))
    base = value.get("small_base")
    if base is not None:
        if type(base) is int and 1 <= base <= 100_000:
            found["small_base"] = base
        else:
            problems.append("small_base must be a whole number")
    events = value.get("conversion_events")
    if events is not None:
        if isinstance(events, list) and all(
            isinstance(e, str) and 0 < len(e) <= 200 for e in events[:20]
        ):
            found["conversion_events"] = list(dict.fromkeys(events[:20]))
        else:
            problems.append("conversion_events must be a list of PostHog event names")
    started = value.get("started_on")
    if started is not None:
        try:
            found["started_on"] = date.fromisoformat(str(started)).isoformat()
        except ValueError:
            problems.append("started_on must be a date")
    note = None
    if problems:
        note = f"{CONFIG_PATH}: " + "; ".join(problems) + "; Tin used its defaults there"
    return found, note


# The chart's numbers.


def number(value: float | int | None) -> str:
    if value is None:
        return "n/a"
    if abs(value) >= 10_000:
        return f"{value / 1000:,.1f}k".replace(".0k", "k")
    if float(value).is_integer():
        return f"{int(value):,}"
    return f"{value:,.1f}"


@dataclass(frozen=True)
class Panel:
    metric: str
    title: str
    value: float | None
    line: str
    bars: tuple[float | None, ...]


def compare_line(current: float | None, earlier: list[float | None], small_base: int) -> str:
    """The line under the big number: the change against the average of the earlier weeks
    that have data, as a percentage only when that average is at least `small_base`."""
    known = [v for v in earlier if v is not None]
    if current is None:
        return "no data this week"
    if not known:
        return "first week of data"
    average = sum(known) / len(known)
    label = f"{len(known)}-wk avg {number(round(average) if average >= 1 else round(average, 1))}"
    if average < small_base or average == 0:
        return label
    change = round((current - average) / average * 100)
    if change == 0:
        return f"level with {label}"
    arrow = "↑" if change > 0 else "↓"
    return f"{arrow} {abs(change)}% vs {label}"


def panel(metric: str, series: list[float | None], small_base: int) -> Panel:
    values = list(series)[-WEEKS:]
    values = [None] * (WEEKS - len(values)) + values
    return Panel(
        metric=metric,
        title=METRICS.get(metric, metric),
        value=values[-1],
        line=compare_line(values[-1], values[:-1], small_base),
        bars=tuple(values),
    )


def chart_panels(metrics: dict[str, Any], chosen: list[str], small_base: int) -> list[Panel]:
    """The chart's two panels from the pack's series; a metric with no data at all is left
    out, and the next one with data takes its place."""
    series = metrics.get("series") or {}
    order = list(dict.fromkeys([*chosen, *DEFAULT_CONFIG["chart"], *METRICS]))
    panels = []
    for metric in order:
        values = series.get(metric)
        if not isinstance(values, list) or all(v is None for v in values):
            continue
        panels.append(panel(metric, values, small_base))
        if len(panels) == 2:
            break
    return panels


# The writer's update.

JSON_BLOCK = re.compile(r"```json\s*\n(.*?)\n```", re.S)
DASHES = re.compile(r"\s*[—–]\s*")
MAX_HIGHLIGHTS = 8
MAX_LOWLIGHTS = 3
MAX_WORK = 12
TEXT_LIMIT = 500


class UpdateUnusable(ValueError):
    """The writer's document holds no update Tin can post; the message says why."""


def _clean(text: Any) -> str:
    value = " ".join(str(text or "").split())
    # No em or en dashes in anything Tin writes for a client.
    value = DASHES.sub(lambda m: ", " if "—" in m.group(0) else " to ", value)
    return value[:TEXT_LIMIT].strip()


def _item(raw: Any) -> dict[str, str] | None:
    if isinstance(raw, str):
        raw = {"text": raw}
    if not isinstance(raw, dict):
        return None
    text = _clean(raw.get("text"))
    if not text:
        return None
    bold = _clean(raw.get("bold"))
    item = {"text": text}
    if bold and bold in text:
        item["bold"] = bold
    source = _clean(raw.get("source"))
    if source:
        item["source"] = source
    return item


def read_update(document: str, *, client: str, start: date) -> tuple[dict[str, Any], list[str]]:
    """The update in the writer's document, checked: what Tin will post, and what it changed
    or dropped. Raises UpdateUnusable when nothing postable is left."""
    # The last block is the update; an earlier one may be an example.
    blocks = list(JSON_BLOCK.finditer(document or ""))
    match = blocks[-1] if blocks else None
    if match is None:
        raise UpdateUnusable("the writer's document has no JSON update")
    try:
        raw = json.loads(match.group(1))
    except ValueError:
        raise UpdateUnusable("the writer's JSON update does not parse") from None
    if not isinstance(raw, dict):
        raise UpdateUnusable("the writer's JSON update is not an object")
    notes: list[str] = []
    expected = header(client, start)
    title = _clean(raw.get("header")) or expected
    if title != expected:
        notes.append(f"header set to {expected!r}")
        title = expected
    lists = {}
    for field, limit in (
        ("highlights", MAX_HIGHLIGHTS),
        ("lowlights", MAX_LOWLIGHTS),
        ("work_done", MAX_WORK),
    ):
        given = raw.get(field) if isinstance(raw.get(field), list) else []
        kept = [item for item in (_item(entry) for entry in given) if item]
        if len(kept) < len(given):
            notes.append(f"{len(given) - len(kept)} empty {field} entries dropped")
        if len(kept) > limit:
            notes.append(f"{field} cut to {limit}")
            kept = kept[:limit]
        lists[field] = kept
    if not lists["highlights"]:
        raise UpdateUnusable("the writer's update has no highlights")
    if not lists["work_done"]:
        notes.append("no work done listed: the thread reply is left out")
    reviewer = _clean(raw.get("notes_for_reviewer"))
    return {
        "header": title,
        **lists,
        "notes_for_reviewer": reviewer,
    }, notes


# What it becomes.


def _bolded(item: dict[str, str], escape) -> str:
    text = item["text"]
    bold = item.get("bold")
    if not bold:
        return escape(text)
    before, _, after = text.partition(bold)
    return f"{escape(before)}*{escape(bold)}*{escape(after)}"


def slack_messages(
    update: dict[str, Any], *, chart_url: str | None, chart_alt: str
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The top message and the thread reply (None when no work is listed), as Block Kit."""
    from tin_lite.intel_slack import cut, plain, section

    blocks: list[dict[str, Any]] = [section(f"*{plain(update['header'])}*")]
    if chart_url:
        blocks.append({"type": "image", "image_url": chart_url, "alt_text": cut(chart_alt, 1900)})
    lines = ["*Highlights*", *(f"• {_bolded(i, plain)}" for i in update["highlights"])]
    blocks.append(section("\n".join(lines)))
    if update["lowlights"]:
        lines = ["*Lowlights*", *(f"• {_bolded(i, plain)}" for i in update["lowlights"])]
        blocks.append(section("\n".join(lines)))
    top = {"text": cut(update["header"], 300), "blocks": blocks}
    if not update["work_done"]:
        return top, None
    lines = ["*Work done*", *(f"• {_bolded(i, plain)}" for i in update["work_done"])]
    # A section holds 3,000 characters; a long list continues in the next one.
    sections, current = [], ""
    for line in lines:
        if current and len(current) + len(line) + 1 > 2900:
            sections.append(section(current))
            current = ""
        current = f"{current}\n{line}" if current else line
    sections.append(section(current))
    return top, {"text": "Work done", "blocks": sections}


def markdown(
    update: dict[str, Any], *, chart: str | None, notes: list[str], sources: dict[str, Any]
) -> str:
    """The update as it was posted, with the reviewer's notes and the week's sources, for
    Files."""

    def line(item: dict[str, str]) -> str:
        text = item["text"]
        if item.get("bold"):
            text = text.replace(item["bold"], f"**{item['bold']}**", 1)
        return f"- {text}" + (f" _(from {item['source']})_" if item.get("source") else "")

    out = [f"# {update['header']}", ""]
    if chart:
        out += [f"![The week in two charts]({chart})", ""]
    out += ["## Highlights", "", *(line(i) for i in update["highlights"]), ""]
    if update["lowlights"]:
        out += ["## Lowlights", "", *(line(i) for i in update["lowlights"]), ""]
    if update["work_done"]:
        out += ["## Work done", "", *(line(i) for i in update["work_done"]), ""]
    if update.get("notes_for_reviewer") or notes:
        out += ["## Notes for the team", ""]
        if update.get("notes_for_reviewer"):
            out += [update["notes_for_reviewer"], ""]
        out += [f"- Tin: {note}" for note in notes]
        out.append("")
    if sources:
        out += ["## Sources this week", ""]
        out += [f"- {name}: {status}" for name, status in sources.items()]
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def chart_alt(panels: list[Panel]) -> str:
    parts = [f"{p.title}: {number(p.value)} this week, {p.line}" for p in panels]
    return "; ".join(parts) + f". {WEEKS} weeks shown."
