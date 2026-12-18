"""Write a project's AI Visibility panel (`organic.ai_visibility_panel`).

See docs/ai-visibility-panel.md.

One agent (Antigravity on Gemini 4 Neon) reads who the client is (company.md, its ICPs, its
Search Console queries, call notes, its website) and, when the project has one, the live panel
and how each of its questions did in the stored weeks. It writes the 25 questions
`organic.ai_visibility` asks every few weeks: 20 a buyer asks to find a vendor of the client's
kind, and 5 whose good answer is an explanation the client should be the cited source for. The
panel and a readable account of it go to `reports/ai-visibility-panel/<run>.md` and its assets
for review; the live `ai-visibility/panel.json` changes only when Tin's team applies it.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import date
from typing import Any
from uuid import UUID

from tin_lite.ai_visibility import AIVisibilityStore, Report
from tin_lite.workflow_diagrams import DiagramEdge, DiagramNode, WorkflowDiagram

KEY = "organic.ai_visibility_panel"
WORKFLOW_ID = UUID("268f34c5-6ed1-4090-9a14-eae5d1ea519a")
VERSION_LABEL = "1.0.0"
ENTRY_SKILL = "ai-visibility-panel"

OUTPUT_TEMPLATE = "reports/ai-visibility-panel/{run_id}.md"
PANEL_FILE = "panel.json"
ASSET_FILES = (PANEL_FILE,)
OUTPUT_MAX_BYTES = 200_000
ASSETS_MAX_BYTES = 200_000

# How the last weeks went, per question, in the brief: the weeks a revision reads.
HISTORY_WEEKS = 3
HISTORY_RIVALS = 5
# A runaway guard on the brief, far above 40 questions over three weeks.
HISTORY_MAX_CHARS = 30_000

INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "project_id": {"type": "string", "format": "uuid"},
        "direction": {
            "type": "string",
            "default": "",
            "maxLength": 4000,
            "title": "Direction",
            "description": "Optional. What this panel should cover or track: a new segment, a "
            "content push, a question the team wants asked.",
            "x-tin-ui": {"control": "textarea", "order": 10},
        },
    },
    "required": ["project_id"],
}

TITLE = "Write the AI Visibility panel"
DESCRIPTION = (
    "Write the 25 questions AI Visibility asks answer engines about a client: 20 a buyer the "
    "client wants asks to find a vendor of its kind, and 5 it should be the cited source for. "
    "An agent reads company.md, the client's ICPs, Search Console queries, call notes and "
    "website, and on a revision the live panel and how each question did in the last weeks. It "
    "proposes the panel with why each question is there, what it dropped and what changed. The "
    "live panel changes only when Tin's team applies it."
)

PRESENTATION = WorkflowDiagram(
    direction="TD",
    nodes=(
        DiagramNode(
            "inputs",
            "store",
            "Who the client is",
            "company.md, ICPs, Search Console, calls, site",
        ),
        DiagramNode("history", "store", "The live panel", "and how each question did"),
        DiagramNode("draft", "step", "Draft about 40 questions", "in the buyer's words"),
        DiagramNode(
            "sort",
            "step",
            "Recommend, cite or drop",
            "checked against what answers look like",
        ),
        DiagramNode("pick", "step", "Pick 20 and 5", "keeping questions that still work"),
        DiagramNode(
            "proposal",
            "receipt",
            "The proposal in Files",
            "panel.json and why each question is there",
        ),
        DiagramNode(
            "apply",
            "surface",
            "Tin's team applies it",
            "to ai-visibility/panel.json",
        ),
    ),
    edges=(
        DiagramEdge("inputs", "draft"),
        DiagramEdge("history", "draft", label="on a revision"),
        DiagramEdge("draft", "sort"),
        DiagramEdge("sort", "pick"),
        DiagramEdge("pick", "proposal"),
        DiagramEdge("proposal", "apply"),
    ),
)


def history(reports: list[Report]) -> dict[str, Any]:
    """How each question did in `reports` (oldest first), on web engines: answers, how many
    recommended or named the project, and who was recommended instead. Questions are matched by
    their text, so a question that kept its words keeps its row across panel versions."""
    weeks = [report.week_start.isoformat() for report in reports]
    rows: dict[str, dict[str, Any]] = {}
    for report in reports:
        web = {engine.key for engine in report.engines if engine.kind == "web"}
        texts = {question.id: question.text for question in report.questions}
        tally: dict[str, Counter] = {}
        rivals: dict[str, Counter] = {}
        for answer in report.answers:
            if answer.engine not in web or answer.outcome == "no_answer":
                continue
            counts = tally.setdefault(answer.question, Counter())
            counts["answers"] += 1
            counts["recommended"] += answer.outcome == "recommended"
            counts["named"] += answer.outcome in ("recommended", "mentioned")
            rivals.setdefault(answer.question, Counter()).update(answer.recommended_instead)
        for question in report.questions:
            text = texts[question.id]
            row = rows.setdefault(
                text.casefold(),
                {"id": question.id, "text": text, "weeks": [], "_rivals": Counter()},
            )
            row["id"] = question.id
            counts = tally.get(question.id, Counter())
            row["weeks"].append(
                {
                    "week": report.week_start.isoformat(),
                    "answers": counts["answers"],
                    "recommended": counts["recommended"],
                    "named": counts["named"],
                }
            )
            row["_rivals"].update(rivals.get(question.id, Counter()))
    questions = []
    for row in rows.values():
        top = row.pop("_rivals").most_common(HISTORY_RIVALS)
        row["recommended_instead"] = [{"name": name, "answers": n} for name, n in top]
        questions.append(row)
    return {"weeks": weeks, "questions": questions}


def fitted_history(reports: list[Report]) -> dict[str, Any]:
    """`history` of the latest weeks that fits the brief's guard, dropping the oldest first."""
    latest = reports[-HISTORY_WEEKS:]
    while latest:
        result = history(latest)
        if len(json.dumps(result)) <= HISTORY_MAX_CHARS:
            return result
        latest = latest[1:]
    return {"weeks": [], "questions": []}


async def results(database: Any, project_id: UUID) -> dict[str, Any]:
    """The project's stored weeks for the brief: how each question did, or an empty history."""
    store = AIVisibilityStore(database)
    starts = [week["week_start"] for week in await store.weeks(project_id)]
    reports = []
    for start in starts[-HISTORY_WEEKS:]:
        report = await store.report(project_id, date.fromisoformat(start))
        if report is not None:
            reports.append(report)
    return fitted_history(reports)
