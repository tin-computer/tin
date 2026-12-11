"""client.weekly_update: the week, the chart, the writer's update, Slack, and its registration."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from tin_lite import weekly_update as wu
from tin_lite.weekly_update_chart import render

ROOT = Path(__file__).resolve().parents[1]
CHECK = (
    ROOT
    / "codex_procedures"
    / "client.weekly_update_writer"
    / "skills"
    / "update-check"
    / "check_update.py"
)
MONDAY = date(2026, 12, 7)


def doc(update: dict, notes: str = "## Notes\n\nFrom the pack.\n") -> str:
    return f"{notes}\n```json\n{json.dumps(update)}\n```\n"


def good_update() -> dict:
    return {
        "header": "Claw Messenger, week of Dec 7",
        "highlights": [
            {
                "text": f"Google sent {n} more clicks to the pricing page than the week before.",
                "bold": f"{n} more clicks",
                "source": "search.json page",
            }
            for n in (12, 14, 16, 18, 20)
        ],
        "lowlights": [
            {
                "text": "Visits from LinkedIn fell to 40 as the founder posted once this week.",
                "bold": "fell to 40",
            }
        ],
        "work_done": [
            {"text": f"Rebuilt page {n} by hand with the comparison buyers asked about."}
            for n in range(1, 6)
        ],
        "notes_for_reviewer": "Counted signed_up as the conversion.",
    }


# The week.


def test_a_monday_run_reports_the_week_that_ended_the_day_before():
    assert wu.week_of(date(2026, 12, 14)) == MONDAY
    assert wu.week_of(date(2026, 12, 13)) == date(2026, 11, 30)
    assert wu.week_of(date(2026, 12, 14), "2026-12-10") == MONDAY


def test_thirteen_weeks_end_with_the_reported_one():
    weeks = wu.weeks(MONDAY)
    assert len(weeks) == 13
    assert weeks[-1] == (MONDAY, date(2026, 12, 13))
    assert weeks[0][0] == date(2026, 9, 14)


def test_header_and_paths():
    assert wu.header("Cruvo", MONDAY) == "Cruvo, week of Dec 7"
    assert (
        wu.pack_path(MONDAY, "metrics.json") == "reports/weekly-update/2026-12-07/pack/metrics.json"
    )
    assert wu.update_paths(MONDAY)["update.md"] == "reports/weekly-update/2026-12-07/update.md"


def test_config_keeps_valid_choices_and_names_what_it_ignored():
    found, note = wu.config(None)
    assert found == wu.DEFAULT_CONFIG and note is None
    found, note = wu.config(
        json.dumps(
            {"chart": ["google_clicks", "warm_leads"], "small_base": 0, "conversion_events": ["x"]}
        ).encode()
    )
    assert found["chart"] == ["google_clicks", "warm_leads"]
    assert found["small_base"] == wu.DEFAULT_CONFIG["small_base"]
    assert found["conversion_events"] == ["x"]
    assert "small_base" in note
    found, note = wu.config(b"not json")
    assert found == wu.DEFAULT_CONFIG and "not JSON" in note


# The chart's numbers.


def test_the_change_is_a_percentage_only_above_the_small_base():
    assert wu.compare_line(557, [569] * 12, 20) == "↓ 2% vs 12-wk avg 569"
    assert wu.compare_line(12, [4] * 12, 20) == "12-wk avg 4"
    assert wu.compare_line(600, [500] * 3 + [None] * 9, 20) == "↑ 20% vs 3-wk avg 500"
    assert wu.compare_line(500, [500] * 12, 20) == "level with 12-wk avg 500"
    assert wu.compare_line(None, [500] * 12, 20) == "no data this week"
    assert wu.compare_line(5, [None] * 12, 20) == "first week of data"


def test_panels_skip_a_metric_with_no_data():
    metrics = {
        "series": {
            "visits": [None] * 13,
            "warm_leads": [1] * 13,
            "google_clicks": list(range(13)),
        }
    }
    panels = wu.chart_panels(metrics, ["visits", "warm_leads"], 20)
    assert [p.metric for p in panels] == ["warm_leads", "google_clicks"]
    assert panels[1].value == 12 and len(panels[1].bars) == 13


def test_the_chart_renders_a_png():
    panels = wu.chart_panels(
        {"series": {"visits": [400 + n for n in range(13)], "warm_leads": [None] * 6 + [2] * 7}},
        ["visits", "warm_leads"],
        20,
    )
    png = render(panels, MONDAY)
    assert png.startswith(b"\x89PNG") and len(png) < wu.CHART_MAX_BYTES
    with pytest.raises(ValueError):
        render([], MONDAY)


# The writer's update.


def test_a_good_update_reads_unchanged():
    update, notes = wu.read_update(doc(good_update()), client="Claw Messenger", start=MONDAY)
    assert notes == []
    assert len(update["highlights"]) == 5 and update["highlights"][0]["bold"] == "12 more clicks"


def test_read_update_repairs_what_it_can():
    raw = good_update()
    raw["header"] = "Claw, week of Dec 8"
    raw["highlights"][0] = {"text": "Clicks rose — to 90.", "bold": "rose to 90"}
    raw["highlights"].append({"text": ""})
    raw["work_done"] = []
    example = doc({"header": "an example the writer quoted", "highlights": []}, notes="")
    update, notes = wu.read_update(example + doc(raw), client="Claw Messenger", start=MONDAY)
    assert update["header"] == "Claw Messenger, week of Dec 7"
    assert update["highlights"][0] == {"text": "Clicks rose, to 90."}  # bold not in the text
    assert len(update["highlights"]) == 5
    assert any("header" in n for n in notes)
    assert any("empty highlights" in n for n in notes)
    assert any("thread reply is left out" in n for n in notes)


@pytest.mark.parametrize(
    "document, reason",
    [
        ("No JSON here.", "no JSON update"),
        ("```json\n{not json\n```", "does not parse"),
        ("```json\n[1, 2]\n```", "not an object"),
        # A plausible but unusable writer result: the shape is right, nothing is postable.
        (doc({**good_update(), "highlights": [{"text": "  "}, {"bold": "x"}]}), "no highlights"),
    ],
)
def test_an_update_with_nothing_postable_is_refused_with_its_reason(document, reason):
    with pytest.raises(wu.UpdateUnusable, match=reason):
        wu.read_update(document, client="Claw Messenger", start=MONDAY)


# What it becomes.


def test_slack_messages_bold_the_fact_and_thread_the_work():
    update, _ = wu.read_update(doc(good_update()), client="Claw Messenger", start=MONDAY)
    update["highlights"][1]["text"] = "Tin <script> got 14 more clicks from example.com."
    update["highlights"][1]["bold"] = "14 more clicks"
    top, thread = wu.slack_messages(update, chart_url="https://tin.test/c.png", chart_alt="alt")
    kinds = [b["type"] for b in top["blocks"]]
    assert kinds == ["section", "image", "section", "section"]
    assert top["blocks"][1]["image_url"] == "https://tin.test/c.png"
    highlights = top["blocks"][2]["text"]["text"]
    assert highlights.startswith("*Highlights*\n• Google sent *12 more clicks*")
    assert "&lt;script&gt;" in highlights and "*14 more clicks*" in highlights
    assert "example.com" not in highlights  # Slack would link it
    assert thread["blocks"][0]["text"]["text"].startswith("*Work done*\n• Rebuilt page 1")
    update["work_done"] = []
    update["lowlights"] = []
    top, thread = wu.slack_messages(update, chart_url=None, chart_alt="alt")
    assert thread is None and [b["type"] for b in top["blocks"]] == ["section", "section"]


def test_markdown_keeps_the_notes_and_sources_for_the_team():
    update, _ = wu.read_update(doc(good_update()), client="Claw Messenger", start=MONDAY)
    text = wu.markdown(
        update, chart="https://tin.test/c.png", notes=["header set"], sources={"site": "ok"}
    )
    assert text.startswith("# Claw Messenger, week of Dec 7\n")
    assert "- Google sent **12 more clicks** to the pricing page" in text
    assert "## Notes for the team" in text and "- Tin: header set" in text
    assert "- site: ok" in text


# The writer's check script.


def run_check(tmp_path, update: dict) -> str:
    path = tmp_path / "update.md"
    path.write_text(doc(update), encoding="utf-8")
    return subprocess.run(  # noqa: S603 — the skill's own script
        [
            sys.executable,
            str(CHECK),
            "--document",
            str(path),
            "--client",
            "Claw Messenger",
            "--week",
            "2026-12-07",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_the_check_passes_a_good_update(tmp_path):
    assert run_check(tmp_path, good_update()).strip() == "Clean."


def test_the_check_reports_what_a_founder_must_not_read(tmp_path):
    bad = good_update()
    bad["header"] = "Claw, week of Dec 8"
    bad["highlights"][0] = {
        "text": "As we discussed on the call, the workflow helped us leverage search — wow!",
        "bold": "leverage search",
        "source": "x",
    }
    bad["highlights"][1]["bold"] = "not in the sentence"
    bad["lowlights"] = []
    out = run_check(tmp_path, bad)
    for expected in (
        "header",
        "lowlights: 0 items",
        "mentions a call or meeting",
        "Tin's workings 'workflow'",
        "a dash",
        "an exclamation mark",
        "slop 'leverage'",
        "bold is not in the text",
    ):
        assert expected in out, expected


# Registration.


def test_the_workflow_and_its_writer_are_registered():
    from tin_lite import activity_lanes, catalog, workflows
    from tin_lite.procedures import validate_codex_procedure_definition
    from tin_lite.run_summaries import supported

    found = {b.key: b for b in catalog.BUILTIN_WORKFLOWS}
    parent = found[wu.KEY].definition
    writer = found[wu.WRITER_KEY].definition
    assert parent["executor"] == wu.KEY and supported(parent)
    assert writer["public_discovery"] is False
    spec = validate_codex_procedure_definition(writer)
    assert (spec.agent.harness, spec.agent.model) == ("antigravity", "gemini-4-neon")
    assert {s.name for s in spec.services} == {"gsc", "posthog", "site"}
    assert all(not r["required"] for r in writer["integration_requirements"])
    assert catalog.PARENT_CHILD_KEYS[wu.KEY] == (wu.WRITER_KEY,)
    names = {
        getattr(w, "__temporal_workflow_definition").name for w in workflows.registered_workflows()
    }
    assert wu.KEY in names
    from tin_lite.weekly_update_activities import WeeklyUpdateActivities, activities_of

    acts = WeeklyUpdateActivities(database=None, storage=None, settings=None, integrations=None)
    for activity in activities_of(acts):
        name = activity.__temporal_activity_definition.name
        assert name.startswith("weekly_update_") and name in activity_lanes.TRUSTED_ACTIVITIES


def test_billing_knows_the_writers_start_keys():
    from tin_lite.weekly_update_activities import start_key, start_keys

    run = uuid4()
    assert start_key(run) == f"weekly:{run}:writer"
    assert start_keys(run) == {
        f"weekly:{run}:writer",
        f"weekly:{run}:writer:2",
        f"weekly:{run}:writer:3",
    }


# The pieces it added elsewhere.


def test_search_console_scope_is_checked():
    from tin_lite.integrations import IntegrationError, _search_console_request

    assert (
        _search_console_request("2026-12-01", "2026-12-07", ("date",), scope="generativeAi") == []
    )
    with pytest.raises(IntegrationError, match="scope"):
        _search_console_request("2026-12-01", "2026-12-07", ("date",), scope="discover")


def test_a_procedure_may_bind_an_optional_connection():
    from tin_lite.workflow_services import service_bindings

    requirements = [
        {
            "provider_key": "analytics.gsc",
            "capabilities": ["search_analytics.read"],
            "required": False,
        }
    ]
    binding = {
        "gsc": {"provider_key": "analytics.gsc", "max_calls": 4, "max_response_bytes": 20_000}
    }
    with pytest.raises(ValueError):
        service_bindings(binding, requirements)
    assert service_bindings(binding, requirements, allow_optional=True)[0].name == "gsc"


async def test_a_slack_thread_reply_needs_a_real_ts():
    from tin_lite.integrations import IntegrationInputError
    from tin_lite.slack_connection import SlackConnection

    slack = SlackConnection(SimpleNamespace(_database=None))
    with pytest.raises(IntegrationInputError, match="thread"):
        await slack.post(uuid4(), channel_id="C1", text="t", blocks=[], thread_ts="nope")
