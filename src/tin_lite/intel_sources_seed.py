"""Choose a client's daily-intelligence sources (`intel.sources_seed`), docs/intel-sources-seed.md.

One agent (Antigravity on Gemini 4 Neon) reads who the client is (company.md, its website, and
when given its Slack channel with Tin, meeting notes and competitor research), maps what its
content could be about, finds candidate sources and checks every one live from Tin's own
servers with the fetchers intel.daily runs. It proposes the two source configs intel.daily
reads, with a summary for review, in `reports/intel-sources/<run>.md` and the files beside it;
Tin's team applies the configs to `intel/sources/`. It also finds the client's X accounts and
seeds its private X List itself (`seed_x_list`, intel_x_seed): fewer than 120 accounts, at most
one seeding a day across Tin, added slowly through Tin's own X session.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from tin_lite.workflow_diagrams import DiagramEdge, DiagramNode, WorkflowDiagram

KEY = "intel.sources_seed"
WORKFLOW_ID = UUID("aed99d9b-1af2-40d7-bf2c-5674ecbf47a0")
VERSION_LABEL = "1.0.0"
ENTRY_SKILL = "intel-sources"

OUTPUT_TEMPLATE = "reports/intel-sources/{run_id}.md"
# The files beside the summary, in its assets folder.
RSS_FILE = "rss.json"
HN_REDDIT_FILE = "hn-reddit.json"
X_FILE = "x-candidates.json"
ASSET_FILES = (RSS_FILE, HN_REDDIT_FILE, X_FILE)
OUTPUT_MAX_BYTES = 300_000
ASSETS_MAX_BYTES = 2_000_000

# Runaway guards: one client's first sourcing tried about 220 sources; each live check reads one.
MAX_PROBES = 400
# X search pages come out of the one X session daily intelligence reads every client's List
# through (about 187 search pages per 15 minutes for the whole account).
MAX_X_SEARCHES = 120
# A client's X List holds fewer than this, and is seeded once.
X_LIST_MAX = 119

INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "project_id": {"type": "string", "format": "uuid"},
        "direction": {
            "type": "string",
            "minLength": 1,
            "maxLength": 4000,
            "title": "Direction",
            "description": "What the client's content should be known for, what to stress and "
            "what to avoid: the operator's direction for the sources.",
            "x-tin-ui": {"control": "textarea", "order": 10},
        },
        "website": {
            "type": "string",
            "default": "",
            "maxLength": 300,
            "title": "Website",
            "description": "Optional. The client's site, when company.md doesn't name it.",
            "x-tin-ui": {"order": 20},
        },
        "slack_channel": {
            "type": "string",
            "default": "",
            "pattern": "^([A-Z0-9]{1,32})?$",
            "title": "Slack channel",
            "description": "Optional. The ID of the client's channel with Tin, read through "
            "this project's own Slack connection over the last 90 days. Read only when it is "
            "the channel an operator set for the client.",
            "x-tin-ui": {"order": 30},
        },
        "meeting_notes": {
            "type": "array",
            "default": [],
            "maxItems": 20,
            "items": {"type": "string", "minLength": 1, "maxLength": 300},
            "title": "Meeting notes",
            "description": "Optional. Project file paths or folders holding meeting notes.",
            "x-tin-ui": {"order": 40},
        },
        "competitor_research": {
            "type": "array",
            "default": [],
            "maxItems": 20,
            "items": {"type": "string", "minLength": 1, "maxLength": 300},
            "title": "Competitor research",
            "description": "Optional. Project file paths or folders with competitor research. "
            "Without it, the agent researches competitors itself.",
            "x-tin-ui": {"order": 50},
        },
    },
    "required": ["project_id", "direction"],
}

TITLE = "Choose the sources for daily intelligence"
DESCRIPTION = (
    "Choose a client's sources for Read your market every morning. An agent reads company.md, "
    "the client's website, your direction and, when given, its Slack channel with Tin, meeting "
    "notes and competitor research (or researches competitors itself), then finds trade press, "
    "competitors, primary sources, newsletters, Google News searches, Hacker News queries, "
    "subreddits and X accounts, and checks every source live from Tin's own servers. It "
    "proposes intel/sources/rss.json and intel/sources/hn-reddit.json, with a summary of why "
    "each source is there and posts this week's items would have fed, and seeds the client's "
    "private X List of fewer than 120 accounts on Tin's own X. The source configs change only "
    "when an operator applies them."
)

PRESENTATION = WorkflowDiagram(
    direction="TD",
    nodes=(
        DiagramNode(
            "inputs",
            "store",
            "Who the client is",
            "company.md, website, direction, Slack, notes",
        ),
        DiagramNode(
            "competitors",
            "step",
            "Competitor research",
            "from the project, or a subagent's own",
        ),
        DiagramNode("map", "step", "Map what the content could cover", "territories and buyers"),
        DiagramNode(
            "check",
            "step",
            "Check every source live",
            "Tin's own fetchers, from Tin's servers",
        ),
        DiagramNode("x", "step", "Find X accounts", "X search: active, on topic, under 120"),
        DiagramNode(
            "seed",
            "surface",
            "Seed the client's X List",
            "Tin's own X, slowly, one List a day",
        ),
        DiagramNode(
            "proposal",
            "receipt",
            "The proposal in Files",
            "summary, two configs, X accounts",
        ),
        DiagramNode(
            "apply",
            "surface",
            "Tin's team applies the configs",
            "to intel/sources, after reading it",
        ),
    ),
    edges=(
        DiagramEdge("inputs", "competitors"),
        DiagramEdge("competitors", "map"),
        DiagramEdge("map", "check"),
        DiagramEdge("map", "x"),
        DiagramEdge("check", "proposal", label="blocked sources kept, labelled"),
        DiagramEdge("x", "seed", label="one call"),
        DiagramEdge("x", "proposal"),
        DiagramEdge("proposal", "apply"),
    ),
)
