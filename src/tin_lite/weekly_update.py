"""A client's weekly update in Slack (`client.weekly_update`), docs/weekly-client-update.md.

Every Monday, for the Monday to Sunday that just ended, Tin writes one message for the client's
main Slack channel: a header, one image with two 13-week charts (website visits and warm leads
unless the client's config says otherwise), the week's highlights and at most two lowlights; and
in its thread, the work the team did that week and a table of every warm lead of the week, one
per company, each name linked to the person in People. A config with `"layout": "went_well"`
picks the other layout (WENT_WELL): three charts, "Went well" and "Didn't work", and the
week's leads first in the thread. It replaces the weekly visitor journeys and
traffic reports the team used to send.

Code reads the week first (weekly_update_pack): Search Console, overall and in Google's AI
features; Tin Analytics; PostHog's key events; People's warm leads; the Work board, the log and
Tin's runs; the client's calls in the week, whole, and its Slack channels with the team. It
writes that pack beside the week's update in the project's files. A writer agent
(`client.weekly_update_writer`, Antigravity on Gemini 4 Neon) reads the pack and the project's
files, reads more through the run's Search Console, PostHog and Tin Analytics connections when
it needs to, and writes the update. Code checks what it wrote, draws the chart from the pack's
own numbers and saves the message (update.md), the chart's numbers (chart.json) and the chart
(chart.png) in Files. The run then waits in Decisions. A teammate may change any of the three
in Files, by hand or with their coding agent, and approves; Tin posts the files as they are at
approval to the channels the saved workflow names. Unanswered for REVIEW_DAYS, the Decision
closes and nothing is posted.

This module is the definition and the pure parts: the week, the chart's numbers, reading and
checking the writer's update, the message it becomes in Files and the Slack it becomes from
there.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from tin_lite.domain import WEEKLY_UPDATE_REVIEW_DAYS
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
# update.md is the message Tin posts once approved; chart.json the chart's numbers, which Tin
# draws again at approval when someone changed them; notes.md the writer's and Tin's notes and
# the week's sources; update.json the writer's update as Tin checked it.
UPDATE_NAMES = ("update.md", "chart.json", "notes.md", "update.json")
LIMITS = {"update.md": 20_000, "chart.json": 20_000, "notes.md": 80_000, "update.json": 60_000}
CHART_NAME = "chart.png"
CHART_MAX_BYTES = 5_000_000
# An unanswered Decision closes after this long, before the next Monday's run.
REVIEW_DAYS = WEEKLY_UPDATE_REVIEW_DAYS

INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "project_id": {"type": "string", "format": "uuid"},
        "week_of": {
            "type": "string",
            "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
            "title": "Optional week",
            "description": "Any day of the Monday to Sunday week to report. Empty: the last "
            "full week.",
        },
        "team_channel": {
            "type": "string",
            "pattern": "^[A-Z0-9]{1,32}$",
            "title": "Tin team channel",
            "description": "A channel ID in the Tin team's own Slack. The approved update also "
            "posts there, through the team's Slack, for a client whose own Slack isn't the "
            "place yet.",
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
        # Only the Went well layout is ever named; without it the writer works as before.
        "layout": {"type": "string", "enum": ["went_well"]},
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
# People by the week they reached each stage (lead_stage), read for the Went well layout only.
STAGE_METRICS: dict[str, str] = {"prospects": "Prospects", "leads": "Leads"}

# The message's layout, a config choice each run pins when it prepares. HIGHLIGHTS is the
# default. WENT_WELL has up to three charts, "Went well" and "Didn't work" with at most three
# bullets each, every bullet a bold lead-in and its detail, and in the thread the week's leads,
# then the work done.
HIGHLIGHTS = "highlights"
WENT_WELL = "went_well"
LAYOUTS = (HIGHLIGHTS, WENT_WELL)
LAYOUT_CHARTS = {
    HIGHLIGHTS: ["visits", "warm_leads"],
    WENT_WELL: ["visits", "prospects", "leads"],
}
MAX_PANELS = {HIGHLIGHTS: 2, WENT_WELL: 3}
# Below its floor an earlier value is too small for a percentage: the change is said in plain
# counts, in the chart and in the text. 100 for visits, page views and impressions; 20 for
# clicks, people, leads and posts.
FLOORS: dict[str, int] = {
    "visits": 100,
    "page_views": 100,
    "assistant_visits": 100,
    "google_impressions": 100,
    "ai_feature_impressions": 100,
    "linkedin_impressions": 100,
}
PEOPLE_FLOOR = 20


def floor(metric: str) -> int:
    return FLOORS.get(metric, PEOPLE_FLOOR)


DEFAULT_CONFIG: dict[str, Any] = {
    "layout": HIGHLIGHTS,
    "chart": LAYOUT_CHARTS[HIGHLIGHTS],
    # PostHog events that are a booked call, a form, a signup; empty: Tin looks for them.
    "conversion_events": [],
    # The day Tin started working with the client, for "since we started"; empty: the
    # client's start on the Work board.
    "started_on": None,
    # Email domains, whole addresses or company names that are never warm leads: the client's
    # partners, investors, its own staff's other addresses. Customers, people who already use
    # the product, the team and the client's own team are left out without being listed.
    "not_leads": [],
}

TITLE = "Post the weekly client update"
DESCRIPTION = (
    "Every Monday, write the client's week for their main Slack channel: one image with two "
    "13-week charts (website visits and warm leads unless reports/weekly-update/config.json "
    "picks others), the week's highlights, at most two lowlights, and in a thread the work "
    "the team did and every warm lead of the week, one per company, each linked to Leads. "
    "Tin reads the week first: Search Console, overall and in Google's AI Overviews and AI "
    "Mode, Tin Analytics, PostHog's key events, the warm leads in Leads, Google indexing "
    "requests, the site repository's commits, the Work board, the log, Tin's runs, the "
    "client's calls in the week and its Slack channels with the team. A writer agent finds "
    "the wins and writes the update, reading more from the same connections when it needs to."
    " Tin checks it and draws the chart, then waits in Decisions: change update.md, "
    "chart.json or chart.png in reports/weekly-update/<Monday>/ if you like, and approve to "
    "post them as they are to the channels this saved workflow names. Unanswered for six "
    'days, nothing is posted. With "layout": "went_well" in config.json the message instead has '
    "three charts (website visits, prospects, leads), Went well and Didn't work with at most "
    "three bullets each, and the week's leads first in the thread."
)
REVIEW_REASON = "Posts in the client's Slack channel."
REVIEW_SUMMARY = (
    "This week's client update is ready: the message in update.md and the chart in chart.png. "
    "Change either in Files if you like; Tin posts them as they are when you approve."
)
REVIEW_QUEUE_CLAUSE = "Weekly client update ready to post"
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
        DiagramNode("read", "step", "Read the week", "analytics, Leads, Work board, calls, Slack"),
        DiagramNode("pack", "store", "The week's data", "13 weeks of numbers, in Files"),
        DiagramNode("writer", "step", "The writer finds the wins", "and reads more when needed"),
        DiagramNode("files", "step", "Tin checks and saves it", "message, chart and notes"),
        DiagramNode("review", "gate", "Approve in Decisions", "after any edits in Files"),
        DiagramNode("slack", "surface", "Posted in Slack", "work done and top leads in its thread"),
        DiagramNode("closed", "receipt", "Not posted", "unanswered for six days"),
    ),
    edges=(
        DiagramEdge("week", "read"),
        DiagramEdge("read", "pack", label="a missing source is noted"),
        DiagramEdge("pack", "writer"),
        DiagramEdge("writer", "files"),
        DiagramEdge("files", "review"),
        DiagramEdge("review", "slack", kind="signal", label="the files as they are then"),
        DiagramEdge("review", "closed", kind="signal"),
    ),
)

WRITER_PRESENTATION = WorkflowDiagram(
    direction="TD",
    nodes=(
        DiagramNode("pack", "store", "The week's data", "and the project's files"),
        DiagramNode("more", "surface", "Search Console and analytics", "read when needed"),
        DiagramNode("wins", "step", "Find the wins", "traced to the work behind them"),
        DiagramNode("write", "step", "Write the update", "highlights, work done, top leads"),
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


def layout_of(pinned: dict[str, Any]) -> str:
    """The layout a run pinned; a run prepared before layouts existed keeps the default."""
    return (pinned.get("config") or {}).get("layout") or HIGHLIGHTS


def config(
    raw: bytes | None, *, layouts: tuple[str, ...] = LAYOUTS
) -> tuple[dict[str, Any], str | None]:
    """The client's config over the defaults, and a sentence when part of it was ignored.
    `layouts` are the ones the run's pinned writer knows."""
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
    layout = value.get("layout")
    if layout is not None:
        if isinstance(layout, str) and layout in layouts:
            found["layout"] = layout
            found["chart"] = LAYOUT_CHARTS[layout]
        elif layout in LAYOUTS:
            problems.append(f"layout {layout} starts with the next run")
        else:
            problems.append("layout must be one of " + ", ".join(LAYOUTS))
    chart = value.get("chart")
    if chart is not None:
        wide = found["layout"] == WENT_WELL
        known = {**METRICS, **STAGE_METRICS} if wide else METRICS
        if (
            isinstance(chart, list)
            and 1 <= len(chart) <= MAX_PANELS[found["layout"]]
            and all(isinstance(m, str) and m in known for m in chart)
        ):
            found["chart"] = list(dict.fromkeys(chart))
        else:
            count = "one to three" if wide else "one or two"
            problems.append(f"chart must name {count} of " + ", ".join(known))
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
    not_leads = value.get("not_leads")
    if not_leads is not None:
        if isinstance(not_leads, list) and all(
            isinstance(e, str) and 0 < len(e.strip()) <= 200 for e in not_leads[:100]
        ):
            found["not_leads"] = list(
                dict.fromkeys(e.strip().lower().lstrip("@") for e in not_leads[:100])
            )
        else:
            problems.append("not_leads must be a list of domains, addresses or company names")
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


def _average_label(known: list[float]) -> tuple[float, str]:
    average = sum(known) / len(known)
    shown = number(round(average) if average >= 1 else round(average, 1))
    return average, f"{len(known)}-wk avg {shown}"


def compare_line(current: float | None, earlier: list[float | None], base: int) -> str:
    """The line under the big number: the change against the average of the earlier weeks
    that have data, as a percentage only when that average is at least `base` (the metric's
    floor)."""
    known = [v for v in earlier if v is not None]
    if current is None:
        return "no data this week"
    if not known:
        return "first week of data"
    average, label = _average_label(known)
    if average < base or average == 0:
        return label
    change = round((current - average) / average * 100)
    if change == 0:
        return f"level with {label}"
    arrow = "↑" if change > 0 else "↓"
    return f"{arrow} {abs(change)}% vs {label}"


def panel(metric: str, series: list[float | None]) -> Panel:
    values = list(series)[-WEEKS:]
    values = [None] * (WEEKS - len(values)) + values
    return Panel(
        metric=metric,
        title=METRICS.get(metric) or STAGE_METRICS.get(metric, metric),
        value=values[-1],
        line=compare_line(values[-1], values[:-1], floor(metric)),
        bars=tuple(values),
    )


def _this_week(series: dict[str, Any], metric: str) -> float | None:
    values = series.get(metric)
    return values[-1] if isinstance(values, list) and values else None


def _visits_tile(series: dict[str, Any]) -> str:
    """Tin Analytics' visits, unless it counted fewer visits this week than Google sent clicks:
    every click is a visit, so it is missing some (a consent banner that loads it only for
    those who accept). PostHog's visitors stand in then, when PostHog counted more."""
    visits = _this_week(series, "visits")
    clicks = _this_week(series, "google_clicks")
    visitors = _this_week(series, "posthog_visitors")
    if visits is None or clicks is None or visitors is None:
        return "visits"
    return "posthog_visitors" if visits < clicks and visitors > visits else "visits"


def chart_panels(metrics: dict[str, Any], chosen: list[str]) -> list[Panel]:
    """The chart's tiles: the chosen numbers only, each when it has any data. One number gives
    one tile and none gives no image. Only two things change the choice: visits Tin Analytics
    undercounts show as PostHog's visitors, and a week with no warm leads shows no tile for
    them. Prospects and leads keep their tile at zero, so the layout's three charts stay in
    place."""
    series = metrics.get("series") or {}
    panels = []
    for metric in chosen[: max(MAX_PANELS.values())]:
        if metric == "visits":
            metric = _visits_tile(series)
        if metric == "warm_leads" and not _this_week(series, metric):
            continue
        values = series.get(metric)
        if isinstance(values, list) and any(v is not None for v in values):
            panels.append(panel(metric, values))
    return panels


def _change(now: float, was: float | None, base: int) -> dict[str, Any]:
    if was is None:
        return {"earlier": None}
    value: dict[str, Any] = {"earlier": round(was, 1) if not float(was).is_integer() else was}
    if was >= base and was > 0:
        value["change_percent"] = round((now - was) / was * 100)
    else:
        value["change_percent"] = None
        value["below_floor"] = True
    return value


def comparisons(series: dict[str, list[float | None]]) -> dict[str, Any]:
    """This week against the week before and the 12-week average, per number, with a
    percentage only where the earlier value reaches the number's floor. The writer quotes
    these and never computes a percentage of its own."""
    out: dict[str, Any] = {}
    for metric, values in series.items():
        if not isinstance(values, list) or not values or values[-1] is None:
            continue
        now = values[-1]
        known = [v for v in values[:-1] if v is not None]
        base = floor(metric)
        entry: dict[str, Any] = {"this_week": now, "floor": base}
        entry["vs_last_week"] = _change(now, values[-2] if len(values) > 1 else None, base)
        if known:
            average = sum(known) / len(known)
            entry["vs_average"] = {
                **_change(now, round(average, 1), base),
                "weeks_averaged": len(known),
            }
        out[metric] = entry
    return out


# What the chart shows, in Files: chart.json, which Tin draws again at approval when it changed.


class ChartUnusable(ValueError):
    """chart.json holds nothing Tin can draw; the message says what to fix."""


def chart_document(panels: list[Panel], start: date, *, layout: str = HIGHLIGHTS) -> str:
    tiles = "one to three" if layout == WENT_WELL else "one or two"
    return (
        json.dumps(
            {
                "week_start": start.isoformat(),
                "about": f"The chart's tiles, {tiles}. Change a title, value, line or the 13 "
                "bars (oldest first, null for a week with no data) and Tin draws chart.png "
                "again when the update is approved; an empty list posts no image.",
                "panels": [
                    {
                        "metric": p.metric,
                        "title": p.title,
                        "value": p.value,
                        "line": p.line,
                        "bars": list(p.bars),
                    }
                    for p in panels
                ],
            },
            ensure_ascii=False,
            indent=1,
        )
        + "\n"
    )


def _figure(value: Any, where: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        raise ChartUnusable(f"{where} must be a number of 0 or more, or null")
    return value


def chart_from_document(raw: bytes, *, layout: str = HIGHLIGHTS) -> list[Panel]:
    """The tiles in an edited chart.json; raises ChartUnusable with what to fix."""
    try:
        value = json.loads(raw)
    except ValueError:
        raise ChartUnusable("chart.json is not JSON") from None
    tiles = value.get("panels") if isinstance(value, dict) else None
    most = MAX_PANELS[layout]
    if not isinstance(tiles, list) or len(tiles) > most:
        words = {2: "two", 3: "three"}[most]
        raise ChartUnusable(f"chart.json needs a panels list of at most {words} tiles")
    panels = []
    for n, tile in enumerate(tiles, 1):
        where = f"chart.json tile {n}"
        if not isinstance(tile, dict):
            raise ChartUnusable(f"{where} is not an object")
        title = tile.get("title")
        if not isinstance(title, str) or not 0 < len(title.strip()) <= 60:
            raise ChartUnusable(f"{where} needs a title of at most 60 characters")
        bars = tile.get("bars")
        if not isinstance(bars, list) or not 1 <= len(bars) <= 26:
            raise ChartUnusable(f"{where} needs 1 to 26 bars")
        bars = [_figure(b, f"{where}'s bars") for b in bars]
        current = _figure(tile.get("value", bars[-1]), f"{where}'s value")
        metric = tile.get("metric") if isinstance(tile.get("metric"), str) else ""
        line = tile.get("line")
        if line is None:
            line = compare_line(current, bars[:-1], floor(metric))
        if not isinstance(line, str) or len(line) > 80:
            raise ChartUnusable(f"{where}'s line must be text of at most 80 characters")
        panels.append(Panel(metric, title.strip(), current, line.strip(), tuple(bars)))
    return panels


# The writer's update.

JSON_BLOCK = re.compile(r"```json\s*\n(.*?)\n```", re.S)
DASHES = re.compile(r"\s*[—–]\s*")
MAX_HIGHLIGHTS = 8
MAX_LOWLIGHTS = 3
# "Went well" and "Didn't work", each.
MAX_WENT_WELL = 3
MAX_WORK = 12
TEXT_LIMIT = 500


class UpdateUnusable(ValueError):
    """The writer's document holds no update Tin can post; the message says why."""


def _clean(text: Any) -> str:
    value = " ".join(str(text or "").split())
    # No em or en dashes in anything Tin writes for a client.
    value = DASHES.sub(lambda m: ", " if "—" in m.group(0) else " to ", value)
    return value[:TEXT_LIMIT].strip()


def _item(raw: Any, *, bold_allowed: bool = True) -> dict[str, str] | None:
    if isinstance(raw, str):
        raw = {"text": raw}
    if not isinstance(raw, dict):
        return None
    text = _clean(raw.get("text").replace("**", "") if isinstance(raw.get("text"), str) else "")
    if not text:
        return None
    bold = _clean(raw.get("bold"))
    item = {"text": text}
    # Only highlights carry a bold fact; lowlights and work done never do.
    if bold_allowed and bold and bold in text:
        item["bold"] = bold
    source = _clean(raw.get("source"))
    if source:
        item["source"] = source
    return item


def _lead_in_item(raw: Any) -> dict[str, str] | None:
    """A Went well layout bullet: `bold`, the lead-in, then `text`, its detail. Kept as the
    whole line with its lead-in in bold. With no lead-in given, the text's first sentence
    leads when a second follows; a line of one sentence stays plain."""
    if isinstance(raw, str):
        raw = {"text": raw}
    if not isinstance(raw, dict):
        return None
    detail = _clean(str(raw.get("text") or "").replace("**", ""))
    bold = _clean(str(raw.get("bold") or "").replace("**", ""))
    if not bold:
        first, _, rest = detail.partition(". ")
        if rest:
            bold, detail = f"{first}.", rest
    elif detail.startswith(bold):
        rest = detail[len(bold) :]
        if bold[-1] in ".?" or rest[:1] in {"", ".", ":", ";"}:
            detail = rest.lstrip(" .:;")
        else:
            # The lead-in opens the sentence itself: bold where it stands.
            item = {"text": detail, "bold": bold}
            if source := _clean(raw.get("source")):
                item["source"] = source
            return item
    if bold and bold[-1] not in ".?":
        bold = bold.rstrip(":;,!") + "."
    text = f"{bold} {detail}".strip()
    if not text:
        return None
    item = {"text": text}
    if bold:
        item["bold"] = bold
    if source := _clean(raw.get("source")):
        item["source"] = source
    return item


# The thread's table: the leads code ranked (people.json's top_leads), in code's order, with
# the writer's words for who each is and what they did. A lead the writer skipped gets Tin's
# own words; one the writer added that code didn't rank is left out.
FIT_WORDS = {3: "Good", 4: "Strong"}
SIGNAL_WORDS = {
    "asked": "Asked for something on the site",
    "connected": "Connected on LinkedIn",
    "viewed again": "Viewed a profile more than once",
    "visited": "Visited the site",
    "viewed": "Viewed a profile",
    # The Went well layout's leads (lead_stage).
    "replied": "Replied to a message",
}
# What a lead did, by event kind, when the writer left it out: the kinds of lead_stage.SIGNALS,
# and a visit only their company was identified for.
KIND_WORDS = {
    "visited": "visited the site",
    "company_visited": "someone at their company visited the site",
    "viewed": "viewed a profile",
    "accepted": "accepted a connection request",
    "new_connection": "connected on LinkedIn",
    "reacted": "reacted to a post",
    "commented": "commented on a post",
    "starred": "starred the repository",
}
STAGE_FIT_WORDS = {1: "Not a fit", 2: "Weak", **FIT_WORDS}
NOT_SCORED = "Not scored"
LEAD_LIMITS = {"name": 60, "company": 60, "who": 80, "did": 120}


def _cell(text: Any, limit: int) -> str:
    # A table cell: one line, no pipe to break the Markdown table and no brackets to make a
    # link of the writer's words; only Tin's own link on the name is ever a link.
    value = _clean(text).replace("|", "/").replace("[", "(").replace("]", ")")
    return value[:limit].strip()


def _fit_word(lead: dict[str, Any], layout: str = HIGHLIGHTS) -> str:
    fit = lead.get("icp_fit")
    value = fit.get("value") if isinstance(fit, dict) else fit
    words, missing = (STAGE_FIT_WORDS, NOT_SCORED) if layout == WENT_WELL else (FIT_WORDS, "")
    if isinstance(value, int | float):
        return words.get(round(value), missing)
    return missing


def _did_words(lead: dict[str, Any]) -> str:
    """Tin's own words for what a lead did, when the writer gave none."""
    if known := SIGNAL_WORDS.get(str(lead.get("signal"))):
        return known
    did = lead.get("did_so_far") or {}
    acts = list(dict.fromkeys(KIND_WORDS[kind] for kind in did if kind in KIND_WORDS))
    # One act recorded twice: the accepted request is the connection.
    if "accepted" in did and KIND_WORDS["new_connection"] in acts:
        acts.remove(KIND_WORDS["new_connection"])
    said = " and ".join(", ".join(acts).rsplit(", ", 1))
    return said[:1].upper() + said[1:]


def lead_rows(
    top: list[dict[str, Any]], given: Any, *, people_url: str = "", layout: str = HIGHLIGHTS
) -> tuple[list[dict[str, str]], list[str]]:
    """The thread's table rows, and what Tin changed. `people_url` has `{person}` for the
    person's id in People."""
    words: dict[str, dict] = {}
    for entry in given if isinstance(given, list) else []:
        if isinstance(entry, dict) and isinstance(entry.get("person"), str):
            words.setdefault(entry["person"].strip(), entry)
    kind = "leads" if layout == WENT_WELL else "warm leads"
    rows, filled = [], 0
    for lead in top[:MAX_TABLE_ROWS]:
        person = str(lead.get("person_id") or "")
        said = words.pop(person, {})
        who = _cell(said.get("who"), LEAD_LIMITS["who"])
        did = _cell(said.get("did"), LEAD_LIMITS["did"])
        if not who or not did:
            filled += 1
        rows.append(
            {
                "person": person,
                "name": _cell(lead.get("name"), LEAD_LIMITS["name"]) or "Someone",
                "url": people_url.format(person=person) if people_url and person else "",
                "company": _cell(
                    said.get("company") or lead.get("company"), LEAD_LIMITS["company"]
                ),
                "who": who
                or _cell(lead.get("position") or lead.get("headline"), LEAD_LIMITS["who"]),
                "did": did or _did_words(lead),
                "fit": _fit_word(lead, layout),
            }
        )
    notes = []
    if filled:
        notes.append(f"Tin wrote who and what they did for {filled} of the {kind}")
    if words:
        notes.append(f"{len(words)} {kind} the writer named outside the ranked ones left out")
    return rows, notes


def read_update(
    document: str,
    *,
    client: str,
    start: date,
    leads: list[dict[str, Any]] | None = None,
    people_url: str = "",
    layout: str = HIGHLIGHTS,
) -> tuple[dict[str, Any], list[str]]:
    """The update in the writer's document, checked: what Tin will post, and what it changed
    or dropped. Raises UpdateUnusable when nothing postable is left. `leads` is people.json's
    top_leads, for the thread's table. In the Went well layout `highlights` are its "Went well"
    bullets and `lowlights` its "Didn't work" ones."""
    went_well = layout == WENT_WELL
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
        ("highlights", MAX_WENT_WELL if went_well else MAX_HIGHLIGHTS),
        ("lowlights", MAX_WENT_WELL if went_well else MAX_LOWLIGHTS),
        ("work_done", MAX_WORK),
    ):
        given = raw.get(field) if isinstance(raw.get(field), list) else []
        lead_ins = went_well and field != "work_done"
        kept = [
            item
            for item in (
                _lead_in_item(entry)
                if lead_ins
                else _item(entry, bold_allowed=field == "highlights")
                for entry in given
            )
            if item
        ]
        if lead_ins and any("bold" not in item for item in kept):
            notes.append(f"a {field} entry has no lead-in: give it one before approving")
        dropped = sum(
            1
            for entry in given
            if field != "highlights"
            and not lead_ins
            and isinstance(entry, dict)
            and entry.get("bold")
        )
        if dropped:
            notes.append(f"bold dropped from {dropped} {field} entries")
        if len(kept) < len(given):
            notes.append(f"{len(given) - len(kept)} empty {field} entries dropped")
        if len(kept) > limit:
            notes.append(f"{field} cut to {limit}")
            kept = kept[:limit]
        lists[field] = kept
    if went_well:
        if not lists["highlights"] and not lists["lowlights"]:
            raise UpdateUnusable("the writer's update has nothing that went well or didn't")
    elif not lists["highlights"]:
        raise UpdateUnusable("the writer's update has no highlights")
    if not went_well and len(lists["lowlights"]) > 1 and len(lists["highlights"]) < 6:
        notes.append("two lowlights with fewer than six highlights: keep one before approving")
    if not lists["work_done"]:
        notes.append("no work done listed: the thread reply is left out")
    rows, lead_notes = lead_rows(
        leads or [], raw.get("leads"), people_url=people_url, layout=layout
    )
    notes += lead_notes
    reviewer = _clean(raw.get("notes_for_reviewer"))
    return {
        "header": title,
        **lists,
        "leads": rows,
        # The table stops at Slack's limit; its title says how many there were.
        **({"lead_count": len(leads or [])} if went_well else {}),
        "notes_for_reviewer": reviewer,
    }, notes


# What it becomes: update.md, the message in Files, and the Slack it is posted as.

WORK_SECTION = "work done"
LEADS_SECTION = "warm leads"
THREAD_SECTIONS = frozenset({WORK_SECTION, LEADS_SECTION})
LEAD_COLUMNS = ("Name", "Company", "Who", "What they did", "Fit")
# The Went well layout's thread: the leads table first, then the work done.
STAGE_LEADS_TITLE = "Leads, week of {week}: {count}"
STAGE_LEADS_SECTION = re.compile(r"leads(?:, week of .*|: ?\d+)?", re.I)
STAGE_LEAD_COLUMNS = ("Fit", "Who", "Company", "What they did")
TABLE_ROW = re.compile(r"^\|(.*)\|$")
TABLE_RULE = re.compile(r"^\|?[\s:|-]*-{3,}[\s:|-]*\|?$")
MD_LINK = re.compile(r"^\[([^\]]+)\]\((https://[^)\s<>|]+)\)$")
# The Went well layout's Who cell: the linked name, then the title.
WHO_LINK = re.compile(r"^\[([^\]]+)\]\((https://[^)\s<>|]+)\)(, .+)?$")
# The only link the table posts: the name, to the person in Tin's Leads.
PEOPLE_LINK = re.compile(
    r"^https://[A-Za-z0-9.-]+(?::\d+)?/leads\?project=[0-9a-f-]{36}&person=[0-9a-f-]{36}$"
)
# Slack refuses an empty table cell, so a missing value reads as a dash.
EMPTY_CELL = "—"
# Slack's table block takes at most 100 rows, the header row among them.
MAX_TABLE_ROWS = 99
BULLET = re.compile(r"^(?:[-*•]|\d+[.)])\s+")
DOUBLE_BOLD = re.compile(r"\*\*(.+?)\*\*")


class MessageUnusable(ValueError):
    """update.md holds nothing Tin can post; the message says what to fix."""


def _counted(n: int, one: str, many: str) -> str:
    return f"{n} {one}" if n == 1 else f"{n or 'no'} {many}"


def card_line(
    update: dict[str, Any],
    destinations: list[dict[str, Any]],
    *,
    chart: bool,
    layout: str = HIGHLIGHTS,
) -> str:
    """The Decisions card's one sentence: what this week's update holds and what approving
    does with it. No file names: the card shows one sentence, and Open shows the update."""

    work = len(update.get("work_done") or [])
    leads = len(update.get("leads") or [])
    held = [
        _counted(len(update.get("highlights") or []), "highlight", "highlights"),
        _counted(len(update.get("lowlights") or []), "lowlight", "lowlights"),
        _counted(work, "line of work done", "lines of work done"),
        _counted(leads, "warm lead", "warm leads"),
    ]
    if layout == WENT_WELL:
        leads = update.get("lead_count", leads)
        held = [
            f"{len(update.get('highlights') or []) or 'none'} under Went well",
            f"{len(update.get('lowlights') or []) or 'none'} under Didn't work",
            held[2],
            _counted(leads, "lead", "leads"),
        ]
    held_text = f"{', '.join(held[:-1])} and {held[-1]}"
    names = [
        d.get("channel_name") if d.get("via_team") else f"#{d.get('channel_name') or 'Slack'}"
        for d in destinations
    ]
    if not names:
        return f"{held_text}; no Slack channel is set, so approving posts nothing."
    where = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    parts = [("work done", work), ("the warm leads table", leads)]
    if layout == WENT_WELL:
        parts = [("the leads table", leads), ("work done", work)]
    thread = [part for part, n in parts if n]
    posted = f"approving posts it to {where}{' with the chart' if chart else ''}"
    replies = f", then {' and '.join(thread)} as thread replies" if thread else ""
    return f"{held_text}; {posted}{replies}."


def empty_update(
    client: str, start: date, leads: list[dict[str, str]] | None = None
) -> dict[str, Any]:
    return {
        "header": header(client, start),
        "highlights": [],
        "lowlights": [],
        "work_done": [],
        "leads": leads or [],
        "notes_for_reviewer": "",
    }


def leads_table(rows: list[dict[str, str]]) -> list[str]:
    """The Warm leads section's Markdown table: each name linked to the person in People."""

    def name(row: dict[str, str]) -> str:
        shown = row["name"]
        return f"[{shown}]({row['url']})" if row.get("url") else shown

    out = ["| " + " | ".join(LEAD_COLUMNS) + " |", "|" + "---|" * len(LEAD_COLUMNS)]
    for row in rows:
        cells = [name(row), row.get("company"), row.get("who"), row.get("did"), row.get("fit")]
        out.append("| " + " | ".join(c or EMPTY_CELL for c in cells) + " |")
    return out


def stage_leads_table(rows: list[dict[str, str]]) -> list[str]:
    """The Went well layout's leads table: how well each fits, then who with the name linked."""

    def who(row: dict[str, str]) -> str:
        name = f"[{row['name']}]({row['url']})" if row.get("url") else row["name"]
        return f"{name}, {row['who']}" if row.get("who") else name

    out = [
        "| " + " | ".join(STAGE_LEAD_COLUMNS) + " |",
        "|" + "---|" * len(STAGE_LEAD_COLUMNS),
    ]
    for row in rows:
        cells = [row.get("fit") or NOT_SCORED, who(row), row.get("company"), row.get("did")]
        out.append("| " + " | ".join(c or EMPTY_CELL for c in cells) + " |")
    return out


def message(update: dict[str, Any], *, layout: str = HIGHLIGHTS) -> str:
    """update.md: the message as Tin will post it, in plain Markdown a person or a coding agent
    can edit. `# ` is the header line, each `## ` a section, `- ` a bullet and `**…**` bold;
    the Work done section and the Warm leads table go in the thread, each its own reply."""

    def line(item: dict[str, str]) -> str:
        text = item["text"]
        if item.get("bold"):
            text = text.replace(item["bold"], f"**{item['bold']}**", 1)
        return f"- {text}"

    if layout == WENT_WELL:
        good, bad = update["highlights"], update["lowlights"]
        out = [f"# {update['header']}", ""]
        if good or not bad:
            out += ["## Went well", "", *([line(i) for i in good] or ["- "]), ""]
        if bad:
            out += ["## Didn't work", "", *(line(i) for i in bad), ""]
        if rows := update.get("leads"):
            title = STAGE_LEADS_TITLE.format(
                week=update["header"].rpartition(", week of ")[2],
                count=update.get("lead_count", len(rows)),
            )
            out += [f"## {title}", "", *stage_leads_table(rows), ""]
        if update["work_done"]:
            out += ["## Work done", "", *(line(i) for i in update["work_done"]), ""]
        return "\n".join(out).rstrip() + "\n"

    out = [f"# {update['header']}", "", "## Highlights", ""]
    out += [line(i) for i in update["highlights"]] or ["- "]
    out.append("")
    if update["lowlights"]:
        out += ["## Lowlights", "", *(line(i) for i in update["lowlights"]), ""]
    if update["work_done"]:
        out += ["## Work done", "", *(line(i) for i in update["work_done"]), ""]
    if update.get("leads"):
        out += ["## Warm leads", "", *leads_table(update["leads"]), ""]
    return "\n".join(out).rstrip() + "\n"


def notes_document(
    update: dict[str, Any],
    *,
    notes: list[str],
    sources: dict[str, Any],
    unusable: str | None = None,
    document: str | None = None,
) -> str:
    """notes.md: what the reviewer should know, never posted."""
    out = [
        f"# Notes on {update['header']}",
        "",
        "Never posted. update.md is the message and chart.png the image; change either in this "
        "folder before approving and Tin posts them as they are then. Changing chart.json "
        "makes Tin draw chart.png again from it at approval.",
        "",
    ]
    if unusable:
        out += [
            "## The writer's update could not be read",
            "",
            f"{unusable}. update.md has the header only: write the update there before "
            "approving, or discard it. The writer's document is below.",
            "",
        ]
    if update.get("notes_for_reviewer") or notes:
        out += ["## For the team", ""]
        if update.get("notes_for_reviewer"):
            out += [update["notes_for_reviewer"], ""]
        out += [f"- Tin: {note}" for note in notes]
        out.append("")
    sourced = [i for i in update["highlights"] + update["lowlights"] if i.get("source")]
    if sourced:
        out += ["## Where each claim came from", ""]
        out += [f"- {i['text']} _({i['source']})_" for i in sourced]
        out.append("")
    if sources:
        out += ["## Sources this week", ""]
        out += [f"- {name}: {status}" for name, status in sources.items()]
        out.append("")
    if unusable and document:
        out += ["## What the writer wrote", "", document.strip(), ""]
    return "\n".join(out).rstrip() + "\n"


def _slack_line(line: str) -> str:
    from tin_lite.intel_slack import plain

    bullet = BULLET.match(line)
    body = line[bullet.end() :] if bullet else line
    text = DOUBLE_BOLD.sub(lambda m: f"*{m.group(1).strip()}*", plain(body.strip()))
    return f"• {text}" if bullet else text


def _sections(blocks: list[tuple[str, list[str]]]) -> list[dict[str, Any]]:
    from tin_lite.intel_slack import plain, section

    lines: list[str] = []
    for title, body in blocks:
        if title:
            lines.append(f"*{plain(title)}*")
        lines += [_slack_line(line) for line in body]
    # A section holds 3,000 characters; a long message continues in the next one.
    out, current = [], ""
    for line in lines:
        if current and len(current) + len(line) + 1 > 2900:
            out.append(section(current))
            current = ""
        current = f"{current}\n{line}" if current else line
    if current:
        out.append(section(current))
    return out


def _is_leads(title: str, layout: str) -> bool:
    if layout == WENT_WELL and STAGE_LEADS_SECTION.fullmatch(title.strip()):
        return True
    return title.casefold() == LEADS_SECTION


def read_message(
    text: str, *, layout: str = HIGHLIGHTS
) -> tuple[str, list[tuple[str, list[str]]], list[tuple[str, list[str]]]]:
    """update.md as (header, the top message's sections, the thread's sections). Raises
    MessageUnusable with what to fix."""
    head = None
    top: list[tuple[str, list[str]]] = []
    thread: list[tuple[str, list[str]]] = []
    current: list[str] | None = None
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith(("<!--", "![")) or line in {"-", "*", "•"}:
            continue
        if head is None and line.startswith("# "):
            head = line[2:].strip()
            continue
        if line.startswith("#"):
            title = line.lstrip("#").strip()
            current = []
            threaded = title.casefold() in THREAD_SECTIONS or _is_leads(title, layout)
            (thread if threaded else top).append((title, current))
            continue
        if current is None:
            current = []
            top.append(("", current))
        current.append(line)
    if not head:
        raise MessageUnusable("update.md has no header line starting with '# '")
    top = [(title, body) for title, body in top if body]
    thread = [(title, body) for title, body in thread if body]
    if not top:
        raise MessageUnusable("update.md has nothing to post under its header")
    return head, top, thread


def _table_rows(lines: list[str]) -> list[list[str]] | None:
    """A Markdown table's rows (the header first, the rule left out); None when the lines are
    not one table."""
    rows = []
    for line in lines:
        if TABLE_RULE.match(line):
            continue
        match = TABLE_ROW.match(line)
        if not match:
            return None
        rows.append([cell.strip() for cell in match.group(1).split("|")])
    return rows or None


def _raw_cell(text: str) -> dict[str, Any]:
    return {"type": "raw_text", "text": text[:200] or EMPTY_CELL}


def _rich_cell(*elements: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "rich_text",
        "elements": [{"type": "rich_text_section", "elements": list(elements)}],
    }


def _table_cell(text: str, *, head: bool, name: bool, titled: bool = False) -> dict[str, Any]:
    text = text.replace("**", "").strip()
    if head:
        return _rich_cell({"type": "text", "text": text or EMPTY_CELL, "style": {"bold": True}})
    if titled and name and (who := WHO_LINK.match(text)):
        title = who.group(3) or ""
        if not PEOPLE_LINK.match(who.group(2)):
            return _raw_cell(who.group(1) + title)
        linked = {"type": "link", "text": who.group(1)[:200], "url": who.group(2)}
        return _rich_cell(linked, *([{"type": "text", "text": title[:200]}] if title else []))
    link = MD_LINK.match(text)
    if link and name and PEOPLE_LINK.match(link.group(2)):
        return _rich_cell({"type": "link", "text": link.group(1)[:200], "url": link.group(2)})
    # Anywhere else a link posts as its words only.
    return _raw_cell(link.group(1) if link else text)


def _table_reply(title: str, rows: list[list[str]], *, titled: bool = False) -> dict[str, Any]:
    """A Markdown table as one Slack table block, with its title above and the rows as lines
    in the notification text, which clients without tables show. `titled`: the Went well
    layout's table, whose linked name sits in its Who column with the person's title."""
    from tin_lite.intel_slack import cut, plain, section

    width = len(rows[0])
    names = 0
    if titled:
        names = next((i for i, cell in enumerate(rows[0]) if cell.casefold() == "who"), 1)
    shaped = [(row + [""] * width)[:width] for row in rows[: MAX_TABLE_ROWS + 1]]
    table = [
        [
            _table_cell(cell, head=n == 0, name=i == names, titled=titled)
            for i, cell in enumerate(row)
        ]
        for n, row in enumerate(shaped)
    ]

    def words(cell: str) -> str:
        if titled and (who := WHO_LINK.match(cell)):
            return who.group(1) + (who.group(3) or "")
        return link.group(1) if (link := MD_LINK.match(cell)) else cell

    lines = [", ".join(words(c) for c in row if c and c != EMPTY_CELL) for row in shaped[1:]]
    return {
        "text": cut(plain(f"{title}: " + "; ".join(lines)), 3000),
        "blocks": [
            section(f"*{plain(title)}*"),
            {"type": "table", "column_settings": [{"is_wrapped": True}] * width, "rows": table},
        ],
    }


def slack_messages(
    text: str, *, chart_url: str | None, chart_alt: str, layout: str = HIGHLIGHTS
) -> tuple[dict[str, Any], list[tuple[str, dict[str, Any]]]]:
    """The top message and its thread replies, as Block Kit, from update.md as it is at
    approval: the Work done section as one reply (named "thread") and the Warm leads table as
    another ("leads"), each only when update.md has it. The Went well layout posts the leads
    first."""
    from tin_lite.intel_slack import cut, plain, section

    head, top, thread = read_message(text, layout=layout)
    blocks: list[dict[str, Any]] = [section(f"*{plain(head)}*")]
    if chart_url:
        blocks.append({"type": "image", "image_url": chart_url, "alt_text": cut(chart_alt, 1900)})
    blocks += _sections(top)
    first = {"text": cut(head, 300), "blocks": blocks[:50]}
    work = [(title, body) for title, body in thread if title.casefold() == WORK_SECTION]
    replies: list[tuple[str, dict[str, Any]]] = []
    if work:
        replies.append(("thread", {"text": "Work done", "blocks": _sections(work)[:50]}))
    for title, body in thread:
        if not _is_leads(title, layout):
            continue
        rows = _table_rows(body)
        if rows and len(rows) > 1:
            replies.append(("leads", _table_reply(title, rows, titled=layout == WENT_WELL)))
        else:
            # Not a table any more after an edit: posted as the lines it holds.
            replies.append(("leads", {"text": title, "blocks": _sections([(title, body)])[:50]}))
        break
    if layout == WENT_WELL:
        replies.sort(key=lambda reply: reply[0] != "leads")
    return first, replies


def chart_alt(panels: list[Panel]) -> str:
    parts = [f"{p.title}: {number(p.value)} this week, {p.line}" for p in panels]
    return "; ".join(parts) + f". {WEEKS} weeks shown."
