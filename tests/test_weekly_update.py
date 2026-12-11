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
                "text": "Searches for message templates brought 900 impressions and no clicks.",
                "source": "search.json query",
            }
        ],
        "work_done": [
            {"text": f"Rebuilt page {n} with the comparison buyers asked about."}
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
        json.dumps({"chart": ["google_clicks"], "conversion_events": ["x"]}).encode()
    )
    assert found["chart"] == ["google_clicks"] and note is None
    assert found["conversion_events"] == ["x"]
    found, note = wu.config(json.dumps({"chart": ["visits", "nope"]}).encode())
    assert found["chart"] == wu.DEFAULT_CONFIG["chart"] and "one or two" in note
    found, note = wu.config(b"not json")
    assert found == wu.DEFAULT_CONFIG and "not JSON" in note
    found, note = wu.config(json.dumps({"not_leads": [" Acme Inc ", "@Rival.com"]}).encode())
    assert found["not_leads"] == ["acme inc", "rival.com"] and note is None
    found, note = wu.config(json.dumps({"not_leads": "acme"}).encode())
    assert found["not_leads"] == [] and "not_leads" in note


# The chart's numbers.


def test_the_change_is_a_percentage_only_above_the_floor():
    assert wu.compare_line(557, [569] * 12, 100) == "↓ 2% vs 12-wk avg 569"
    assert wu.compare_line(12, [4] * 12, 20) == "12-wk avg 4"
    assert wu.compare_line(600, [500] * 3 + [None] * 9, 100) == "↑ 20% vs 3-wk avg 500"
    assert wu.compare_line(500, [500] * 12, 100) == "level with 12-wk avg 500"
    assert wu.compare_line(None, [500] * 12, 100) == "no data this week"
    assert wu.compare_line(5, [None] * 12, 20) == "first week of data"
    # Visits need an average of 100, warm leads 20.
    assert wu.panel("visits", [60] * 12 + [90]).line == "12-wk avg 60"
    assert wu.panel("warm_leads", [26] * 12 + [34]).line == "↑ 31% vs 12-wk avg 26"


def test_the_chart_shows_only_the_chosen_numbers():
    metrics = {
        "series": {
            "visits": [None] * 13,
            "warm_leads": [1] * 13,
            "google_clicks": list(range(13)),
        }
    }
    panels = wu.chart_panels(metrics, ["visits", "warm_leads"])
    assert [p.metric for p in panels] == ["warm_leads"]  # one tile, nothing stands in
    assert wu.chart_panels({"series": {}}, ["visits", "warm_leads"]) == []


def test_comparisons_give_a_percentage_only_at_the_floor():
    found = wu.comparisons(
        {
            "google_impressions": [10] * 12 + [40],
            "google_clicks": [18] * 11 + [25, 40],
            "visits": [None] * 13,
        }
    )
    impressions = found["google_impressions"]
    assert impressions["vs_last_week"]["change_percent"] is None
    assert impressions["vs_last_week"]["below_floor"] is True
    assert found["google_clicks"]["vs_last_week"]["change_percent"] == 60
    assert found["google_clicks"]["vs_average"]["change_percent"] is None  # average 18.6
    assert "visits" not in found


def test_the_chart_renders_one_or_two_tiles():
    panels = wu.chart_panels(
        {"series": {"visits": [400 + n for n in range(13)], "warm_leads": [None] * 6 + [2] * 7}},
        ["visits", "warm_leads"],
    )
    png = render(panels, MONDAY)
    assert png.startswith(b"\x89PNG") and len(png) < wu.CHART_MAX_BYTES
    one = render(panels[:1], MONDAY)
    assert one.startswith(b"\x89PNG") and len(one) < len(png)
    with pytest.raises(ValueError):
        render([], MONDAY)


def test_chart_json_round_trips_and_names_what_to_fix():
    panels = wu.chart_panels({"series": {"visits": [400] * 13}}, ["visits"])
    text = wu.chart_document(panels, MONDAY)
    assert wu.chart_from_document(text.encode()) == panels
    edited = json.loads(text)
    edited["panels"][0]["title"] = "People on the site"
    del edited["panels"][0]["line"]
    again = wu.chart_from_document(json.dumps(edited).encode())
    assert again[0].title == "People on the site" and again[0].line == "level with 12-wk avg 400"
    assert wu.chart_from_document(b'{"panels": []}') == []
    for bad, reason in (
        (b"nope", "not JSON"),
        (b'{"panels": [{}, {}, {}]}', "at most two"),
        (b'{"panels": [{"title": "x", "bars": ["a"]}]}', "number"),
    ):
        with pytest.raises(wu.ChartUnusable, match=reason):
            wu.chart_from_document(bad)


# The writer's update.


def test_a_good_update_reads_unchanged():
    update, notes = wu.read_update(doc(good_update()), client="Claw Messenger", start=MONDAY)
    assert notes == []
    assert len(update["highlights"]) == 5 and update["highlights"][0]["bold"] == "12 more clicks"


def test_read_update_repairs_what_it_can():
    raw = good_update()
    raw["header"] = "Claw, week of Dec 8"
    raw["lowlights"] = [
        {"text": "Buyers ignored the pricing page.", "bold": "ignored"},
        {"text": "LinkedIn brought no visits."},
    ]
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
    assert "bold" not in update["lowlights"][0]
    assert any("bold dropped from 1 lowlights" in n for n in notes)
    assert any("keep one before approving" in n for n in notes)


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


def test_update_md_is_the_message_and_slack_is_made_from_it():
    update, _ = wu.read_update(doc(good_update()), client="Claw Messenger", start=MONDAY)
    text = wu.message(update)
    assert text.startswith("# Claw Messenger, week of Dec 7\n\n## Highlights\n\n- Google sent")
    assert "- Google sent **12 more clicks** to the pricing page" in text
    assert "## Lowlights" in text and "## Work done" in text
    top, thread = wu.slack_messages(text, chart_url="https://tin.test/c.png", chart_alt="alt")
    assert [b["type"] for b in top["blocks"]] == ["section", "image", "section"]
    assert top["blocks"][0]["text"]["text"] == "*Claw Messenger, week of Dec 7*"
    body = top["blocks"][2]["text"]["text"]
    assert body.startswith("*Highlights*\n• Google sent *12 more clicks*")
    assert "*Lowlights*\n• Searches for message templates" in body
    assert thread["blocks"][0]["text"]["text"].startswith("*Work done*\n• Rebuilt page 1")


def test_an_edited_update_md_posts_as_edited():
    edited = (
        "# Claw Messenger, week of Dec 7\n\n"
        "## Highlights\n\n"
        "* Tin <script> got **14 more clicks** from example.com.\n"
        "- \n"
        "1. A numbered line\n\n"
        "A plain closing line.\n"
    )
    top, thread = wu.slack_messages(edited, chart_url=None, chart_alt="alt")
    assert thread is None and [b["type"] for b in top["blocks"]] == ["section", "section"]
    body = top["blocks"][1]["text"]["text"]
    assert "&lt;script&gt;" in body and "*14 more clicks*" in body
    assert "example.com" not in body  # Slack would link it
    assert "• A numbered line" in body and body.endswith("A plain closing line.")


@pytest.mark.parametrize(
    "text, reason",
    [
        ("## Highlights\n\n- one\n", "no header"),
        ("# Claw, week of Dec 7\n\n## Highlights\n\n- \n", "nothing to post"),
        ("# Claw, week of Dec 7\n\n## Work done\n\n- only the thread\n", "nothing to post"),
    ],
)
def test_an_update_md_with_nothing_to_post_is_refused(text, reason):
    with pytest.raises(wu.MessageUnusable, match=reason):
        wu.slack_messages(text, chart_url=None, chart_alt="alt")


def test_notes_keep_sources_and_the_unreadable_writer_document():
    update, _ = wu.read_update(doc(good_update()), client="Claw Messenger", start=MONDAY)
    text = wu.notes_document(update, notes=["header set"], sources={"site": "ok"})
    assert "## For the team" in text and "- Tin: header set" in text
    assert "_(search.json page)_" in text and "- site: ok" in text
    empty = wu.empty_update("Claw Messenger", MONDAY)
    text = wu.notes_document(
        empty, notes=[], sources={}, unusable="no highlights", document="draft"
    )
    assert "could not be read" in text and text.rstrip().endswith("draft")
    assert wu.message(empty) == "# Claw Messenger, week of Dec 7\n\n## Highlights\n\n-\n"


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
    bad["highlights"][2] = {
        "text": "Google clicks rose to 40, up from 18 last week.",
        "bold": "40, up from 18",
        "source": "x",
    }
    bad["lowlights"] = [
        {"text": "Buyers ignored the pricing page.", "bold": "ignored"},
        {"text": "Five posts were queued."},
    ]
    out = run_check(tmp_path, bad)
    for expected in (
        "header",
        "lowlights: two lowlights",
        "bold outside the highlights",
        "a number in bold in a line with a change from 18",
        "'queued'",
        "mentions a call or meeting",
        "Tin's workings 'workflow'",
        "a dash",
        "an exclamation mark",
        "slop 'leverage'",
        "bold is not in the text",
    ):
        assert expected in out, expected


def test_the_check_flags_how_work_was_done_and_ranks_from_an_average(tmp_path):
    update = good_update()
    update["highlights"][0] = {
        "text": "Demo bookings rose to 3 from 1, with 14 new visitors from Google.",
        "bold": "14 new visitors",
        "source": "x",
    }
    update["highlights"][1] = {
        "text": "The pricing page reached the top 10 on Google with organic visits.",
        "bold": "top 10",
        "source": "x",
    }
    update["highlights"][2] = {
        "text": "The first signup came from ChatGPT.",
        "bold": "first signup",
        "source": "x",
    }
    update["work_done"][0] = {"text": "Picked 40 sources by hand for the news page."}
    out = run_check(tmp_path, update)
    for expected in (
        "a number in bold in a line with a change from 1",
        "says how it was done 'by hand'",
        "a rank 'top 10'",
        "'organic'",
        "highlights 3: 'first'",
    ):
        assert expected in out, expected
    update["highlights"][2]["text"] = "The first signup since October came from ChatGPT."
    assert "highlights 3: 'first'" not in run_check(tmp_path, update)


# Registration.


def test_the_workflow_and_its_writer_are_registered():
    from tin_lite import activity_lanes, catalog, workflows
    from tin_lite.procedures import validate_codex_procedure_definition
    from tin_lite.run_summaries import supported

    found = {b.key: b for b in catalog.BUILTIN_WORKFLOWS}
    parent = found[wu.KEY].definition
    writer = found[wu.WRITER_KEY].definition
    assert parent["executor"] == wu.KEY and supported(parent)
    assert parent["human_review"]["eligible"] is True
    assert parent["human_review"]["review_label"] == "Approve & post"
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


async def test_only_a_channel_shared_with_another_workspace_counts_as_shared(monkeypatch):
    from tin_lite import slack_connection
    from tin_lite.integrations import IntegrationInputError
    from tin_lite.slack_connection import SlackConnection

    slack = SlackConnection(SimpleNamespace(_database=None))
    answers = {
        "C0SHARED": {"ok": True, "channel": {"is_ext_shared": True}},
        "C0OURS": {"ok": True, "channel": {"is_ext_shared": False}},
        "C0GONE": {"ok": False, "error": "channel_not_found"},
    }
    asked = []

    async def connection(project_id):
        return SimpleNamespace()

    async def call(method, api_method, *, token=None, params=None, **kwargs):
        asked.append((api_method, params))
        return answers[params["channel"]]

    monkeypatch.setattr(slack, "connection", connection)
    monkeypatch.setattr(slack, "_call", call)
    monkeypatch.setattr(slack_connection, "_token", lambda integrations, connection: "xoxb-t")
    assert await slack.shared_externally(uuid4(), channel_id="C0SHARED") is True
    assert await slack.shared_externally(uuid4(), channel_id="C0OURS") is False
    with pytest.raises(IntegrationInputError, match="not in that Slack channel"):
        await slack.shared_externally(uuid4(), channel_id="C0GONE")
    with pytest.raises(IntegrationInputError, match="invalid"):
        await slack.shared_externally(uuid4(), channel_id="#general")
    assert {a for a, _p in asked} == {"conversations.info"}


def test_call_and_slack_text_leave_out_fees_and_mask_credentials():
    from tin_lite.weekly_update_pack import _clean

    text = _clean(
        "Sent the reporter token 9f8e7d6c5b4a39281706f5e4d3c2b1a0 and xoxb-1234567890-abcdef\n"
        "Our fee is $5,000 a month.\nThe pricing page went live."
    )
    assert "9f8e7d6c" not in text and "xoxb-1234" not in text and "[redacted]" in text
    assert "5,000" not in text and "The pricing page went live." in text


def test_the_events_query_stays_within_posthogs_row_limit():
    from tin_lite.posthog_connection import HOGQL_MAX_LIMIT
    from tin_lite.weekly_update_pack import EVENTS_QUERY

    limit = int(EVENTS_QUERY.rsplit("LIMIT", 1)[1])
    assert 1 <= limit <= HOGQL_MAX_LIMIT
