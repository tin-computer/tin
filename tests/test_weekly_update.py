"""client.weekly_update: the week, the chart, the writer's update, Slack, and its registration."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import date, timedelta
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
    # The client's project gets the message and the chart; the rest is the team's.
    assert wu.update_paths(MONDAY) == {
        "update.md": "reports/weekly-update/2026-12-07/update.md",
        "chart.json": "reports/weekly-update/2026-12-07/chart.json",
    }
    assert wu.team_folder("claw", MONDAY) == "client-work/claw/weekly-update/2026-12-07"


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


def test_the_change_is_against_last_week_and_a_percentage_only_above_the_floor():
    # Only the week before counts: an average over earlier weeks can tell another story.
    assert wu.compare_line(355, [90] * 11 + [240], 100) == "↑ 48% vs last week (240)"
    assert wu.compare_line(12, [4] * 12, 20) == "4 last week"
    assert wu.compare_line(500, [500] * 12, 100) == "level with last week (500)"
    assert wu.compare_line(None, [500] * 12, 100) == "not measured this week"
    assert wu.compare_line(600, [500] * 3 + [None] * 9, 100) == "last week not measured"
    assert wu.compare_line(5, [None] * 12, 20) == "first week of data"
    assert wu.compare_line(5, [40] * 12, 20, "so far, to Thu Dec 10") == "so far, to Thu Dec 10"
    # Impressions need 100 last week, leads 20.
    assert wu.panel("google_impressions", [60] * 12 + [90]).line == "60 last week"
    assert wu.panel("leads", [26] * 12 + [34]).line == "↑ 31% vs last week (26)"


def test_the_chart_shows_only_the_chosen_numbers():
    metrics = {
        "series": {
            "google_impressions": [None] * 13,
            "leads": [1] * 13,
            "google_position": list(range(13)),
        }
    }
    panels = wu.chart_panels(metrics, ["google_impressions", "leads"])
    assert [p.metric for p in panels] == ["leads"]  # one tile, nothing stands in
    assert wu.chart_panels({"series": {}}, ["google_clicks", "leads"]) == []


def test_google_clicks_stand_for_the_site_s_traffic():
    series = {
        "visits": [10] * 12 + [14],
        "google_clicks": [30] * 12 + [40],
        "posthog_visitors": [18] * 12 + [32],
        "leads": [2] * 12 + [0],
    }
    # One number, whatever else counted visits; a week without leads shows no tile for them.
    panels = wu.chart_panels({"series": series}, wu.DEFAULT_CONFIG["chart"])
    assert [(p.metric, p.title, p.value) for p in panels] == [
        ("google_clicks", "Google clicks", 40)
    ]
    # Without Search Console, the site's own count.
    for gone, stands_in in ((None, "visits"), ("visits", "posthog_visitors")):
        left = {**series, "google_clicks": [None] * 13}
        left.pop(gone, None)
        assert [p.metric for p in wu.chart_panels({"series": left}, ["google_clicks"])] == [
            stands_in
        ]
    # What a config called these before still works.
    found, note = wu.config(b'{"chart": ["visits", "warm_leads"]}')
    assert found["chart"] == ["google_clicks", "leads"] and note is None
    # A run that started before the names changed: its old config over its old numbers.
    old = {"series": {"visits": [10] * 13, "warm_leads": [2] * 12 + [3]}}
    assert [
        (p.metric, p.title, p.value) for p in wu.chart_panels(old, ["visits", "warm_leads"])
    ] == [
        ("visits", "Website visits", 10),
        ("leads", "Leads", 3),
    ]
    # Two weeks that can't be set side by side say why.
    half = {"series": series, "not_compared": {"google_clicks": "so far, to Thu Dec 10"}}
    assert wu.chart_panels(half, ["google_clicks"])[0].line == "so far, to Thu Dec 10"


def test_comparisons_give_a_percentage_only_at_the_floor():
    found = wu.comparisons(
        {
            "google_impressions": [10] * 12 + [40],
            "google_clicks": [18] * 11 + [25, 40],
            "visits": [None] * 13,
            "leads": [30] * 13,
        },
        {"leads": "profile viewers not measured last week"},
    )
    assert found["leads"] == {
        "this_week": 30,
        "floor": 20,
        "not_compared": "profile viewers not measured last week",
    }
    impressions = found["google_impressions"]
    assert impressions["vs_last_week"]["change_percent"] is None
    assert impressions["vs_last_week"]["below_floor"] is True
    assert found["google_clicks"]["vs_last_week"]["change_percent"] == 60
    assert "vs_average" not in found["google_clicks"]
    assert "visits" not in found


def test_the_chart_renders_one_or_two_tiles():
    panels = wu.chart_panels(
        {"series": {"visits": [400 + n for n in range(13)], "leads": [None] * 6 + [2] * 7}},
        ["visits", "leads"],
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
    assert again[0].title == "People on the site" and again[0].line == "level with last week (400)"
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
    assert any("one would do" in n for n in notes)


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
    top, replies = wu.slack_messages(text, chart_url="https://tin.test/c.png", chart_alt="alt")
    assert [name for name, _ in replies] == ["thread"]
    thread = replies[0][1]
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
    top, replies = wu.slack_messages(edited, chart_url=None, chart_alt="alt")
    assert replies == [] and [b["type"] for b in top["blocks"]] == ["section", "section"]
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


def run_check(tmp_path, update: dict, people: dict | None = None, links=None) -> str:
    path = tmp_path / "update.md"
    path.write_text(doc(update), encoding="utf-8")
    extra = []
    if people is not None:
        (tmp_path / "people.json").write_text(json.dumps(people), encoding="utf-8")
        extra = ["--people", str(tmp_path / "people.json")]
    if links is not None:
        extra += ["--links", str(links)]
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
            *extra,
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


# The leads table.

PERSON_A = "8e2309d1-5389-4ecb-962b-8035ad1257e4"
PERSON_B = "0b9f6d2e-5c1a-4e8b-9d7f-3a2c1b0e9f84"
PEOPLE_URL = "https://app.test/leads?project=3efa7055-03bb-5043-b803-97ecc1d66ddd&person={person}"


def top_lead(person: str, **fields) -> dict:
    return {
        "person_id": person,
        "name": "Jane Doe",
        "company": "eposnow.com",
        "position": "Talent Partner",
        "fit": {"value": 74, "why": "x"},
        "signal": "viewed",
        **fields,
    }


def test_the_table_is_every_lead_strongest_signal_first():
    from tin_lite.weekly_update_pack import company_key, top_leads

    assert company_key("eposnow.com") == company_key("Epos Now") == company_key("Epos Now Ltd")
    assert company_key("Tom James") == company_key("Tom James Company")

    def lead(n, company, did, fit=74, **fields):
        return {
            "lead": n,
            "company": company,
            "did": did,
            "fit": {"value": fit},
            "last_this_week": f"2026-12-0{n}",
            **fields,
        }

    leads = [
        lead(1, "Tom James", {"viewed": 1}),
        lead(2, "Tom James Company", {"viewed": 2}),
        lead(3, "eposnow.com", {"visited": 1}, web_tier="lead"),
        lead(4, "Acme", {"accepted": 1}, fit=87),
        lead(5, "Unrated Co", {"accepted": 1}, fit=None),
        lead(7, "Beta", {"visited": 1}),
        lead(8, "Gamma", {"viewed": 1}, intent=60),
        lead(9, "Delta", {"accepted": 1, "visited": 1}),
    ]
    top = top_leads(leads)
    # Asked, came back, visited, accepted, then single views, most interested
    # first. Two people of one company are two leads, and someone unrated who accepted is one
    # too: the count is the list.
    assert [(t["lead"], t["signal"]) for t in top] == [
        (3, "asked"),
        (2, "viewed again"),
        (9, "visited"),
        (7, "visited"),
        (4, "accepted"),
        (5, "accepted"),
        (8, "viewed"),
        (1, "viewed"),
    ]
    assert [t["lead"] for t in top_leads(leads, count=2)] == [3, 2]


def test_the_writer_words_the_top_leads_and_tin_keeps_its_order_and_names():
    raw = good_update()
    raw["leads"] = [
        {"person": PERSON_B, "who": "Head of UK", "did": "Connected | twice"},
        {
            "person": PERSON_A,
            "who": "Recruitment team",
            "did": "Asked for the report",
            "company": "Epos Now",
        },
        {"person": "someone-else", "who": "x", "did": "y"},
    ]
    top = [top_lead(PERSON_A, fit={"value": 87}), top_lead(PERSON_B, name="Ali [Veli]")]
    update, notes = wu.read_update(
        doc(raw), client="Claw Messenger", start=MONDAY, leads=top, people_url=PEOPLE_URL
    )
    assert [row["person"] for row in update["leads"]] == [PERSON_A, PERSON_B]
    first, second = update["leads"]
    assert first["company"] == "Epos Now" and first["fit"] == "87 · Strong"
    assert first["url"] == PEOPLE_URL.format(person=PERSON_A)
    assert second["did"] == "Connected / twice" and second["company"] == "eposnow.com"
    assert second["name"] == "Ali (Veli)"
    assert any("aren't the week's leads" in n for n in notes)

    # A lead the writer skipped gets Tin's own words.
    rows, notes = wu.lead_rows(top, [], people_url=PEOPLE_URL)
    assert rows[0]["who"] == "Talent Partner" and rows[0]["did"] == "Viewed a profile"
    assert any("2 of the leads" in n for n in notes)

    text = wu.message(update)
    assert "## Leads" in text
    assert f"| [Jane Doe]({PEOPLE_URL.format(person=PERSON_A)}) | Epos Now |" in text
    assert "| [Ali (Veli)](" in text

    _top, replies = wu.slack_messages(text, chart_url=None, chart_alt="alt")
    assert [name for name, _ in replies] == ["thread", "leads"]
    leads = replies[1][1]
    table = leads["blocks"][1]
    assert leads["blocks"][0]["text"]["text"] == "*Leads*"
    assert table["type"] == "table" and len(table["rows"]) == 3
    head = table["rows"][0][0]["elements"][0]["elements"][0]
    assert head == {"type": "text", "text": "Name", "style": {"bold": True}}
    name = table["rows"][1][0]["elements"][0]["elements"][0]
    assert name == {"type": "link", "text": "Jane Doe", "url": PEOPLE_URL.format(person=PERSON_A)}
    assert table["rows"][1][1] == {"type": "raw_text", "text": "Epos Now"}
    # Slack refuses an empty cell.
    assert all(cell.get("text", "x") for row in table["rows"] for cell in row)
    assert "Jane Doe, Epos Now, Recruitment team" in leads["text"]


def test_an_edited_leads_section_that_is_no_longer_a_table_posts_as_lines():
    text = (
        "# Claw Messenger, week of Dec 7\n\n## Highlights\n\n- One\n\n"
        "## Warm leads\n\n- Jane Doe at Epos Now\n"
    )
    _top, replies = wu.slack_messages(text, chart_url=None, chart_alt="alt")
    assert [name for name, _ in replies] == ["leads"]
    assert replies[0][1]["blocks"][0]["type"] == "section"


def test_the_check_wants_short_sentences_and_only_the_ranked_leads(tmp_path):
    update = good_update()
    update["work_done"][0] = {
        "text": "Rebuilt the layout for the hiring guides to match the report, adding an email "
        "gate, charts, a contents bar and a booking prompt for buyers who read it."
    }
    update["leads"] = [
        {"person": PERSON_A, "who": "Recruitment team", "did": "Asked for the report"},
        {"person": "made-up", "who": "Someone", "did": "Viewed"},
        {"person": PERSON_B, "who": "Head of UK"},
    ]
    people = {"top_leads": [top_lead(PERSON_A), top_lead(PERSON_B), top_lead("third")]}
    out = run_check(tmp_path, update, people)
    for expected in (
        "work_done 1: a sentence of 28 words",
        "leads 2: not in top_leads",
        "leads 3: no did",
        "a top lead with no words",
    ):
        assert expected in out, expected
    clean = good_update()
    clean["leads"] = [
        {"person": PERSON_A, "who": "Recruitment team", "did": "Asked for the report"}
    ]
    assert run_check(tmp_path, clean, {"top_leads": [top_lead(PERSON_A)]}).strip() == "Clean."


def test_the_check_takes_written_outbound_work_and_every_lead_but_not_a_review_claim(tmp_path):
    update = good_update()
    # Outbound work written or planned in the week is work done; a draft is no highlight.
    update["work_done"][0] = {"text": "Drafted three cold emails to heads of operations."}
    update["work_done"][1] = {"text": "Planned the warm intros from the founders' networks."}
    update["work_done"][2] = {"text": "Wrote the sequences, now waiting for the client's review."}
    update["work_done"][3] = {"text": "Five posts were scheduled for next week."}
    update["highlights"][0] = {
        "text": "The customer story drafted for buyers is ready for your approval.",
        "bold": "customer story",
        "source": "x",
    }
    ids = [f"person-{n}" for n in range(8)]
    update["leads"] = [{"person": i, "who": "Head of finance", "did": "Visited"} for i in ids]
    out = run_check(tmp_path, update, {"top_leads": [top_lead(i) for i in ids]})
    assert "work_done 1" not in out and "work_done 2" not in out
    assert "work_done 3: waits on the client 'waiting for the client's review'" in out
    assert "work_done 4: unfinished 'scheduled'" in out
    assert "highlights 1: unfinished 'drafted'" in out
    assert "highlights 1: waits on the client" in out
    # Eight leads are fine: the table lists every lead of the week.
    assert "leads:" not in out


def test_only_the_name_links_and_only_to_people():
    text = (
        "# Claw Messenger, week of Dec 7\n\n## Highlights\n\n- One\n\n## Warm leads\n\n"
        "| Name | Company | Who |\n|---|---|---|\n"
        "| [Jane](https://evil.test/x) | [Acme](https://evil.test/y) | Head |\n"
        f"| [Ali]({PEOPLE_URL.format(person=PERSON_A)}) | Beta | CTO |\n"
    )
    _top, replies = wu.slack_messages(text, chart_url=None, chart_alt="alt")
    rows = replies[0][1]["blocks"][1]["rows"]
    assert rows[1][0] == {"type": "raw_text", "text": "Jane"}
    assert rows[1][1] == {"type": "raw_text", "text": "Acme"}
    assert rows[2][0]["elements"][0]["elements"][0]["type"] == "link"
    words, _ = wu.lead_rows(
        [top_lead(PERSON_A)],
        [{"person": PERSON_A, "who": "[Click](https://evil.test)", "did": "x"}],
        people_url=PEOPLE_URL,
    )
    assert words[0]["who"] == "(Click)(https://evil.test)"


def test_the_decision_card_says_what_the_update_holds_and_where_it_posts():
    update = {
        "highlights": [{}, {}],
        "lowlights": [{}],
        "work_done": ["a", "b", "c"],
        "leads": [],
    }
    channel = [{"channel_id": "C1", "channel_name": "tin-notifications"}]
    assert wu.card_line(update, channel, chart=True) == (
        "2 highlights, 1 lowlight, 3 lines of work done and no leads; approving posts it "
        "to #tin-notifications with the chart, then work done as thread replies."
    )
    update["leads"] = [{}] * 5
    team = [{"channel_id": "C2", "channel_name": "the Tin team's Slack", "via_team": True}]
    line = wu.card_line(update, team, chart=False)
    assert line.endswith(
        "approving posts it to the Tin team's Slack, then work done and the leads table as "
        "thread replies."
    )
    assert wu.card_line({}, [], chart=True) == (
        "no highlights, no lowlights, no lines of work done and no leads; no Slack channel "
        "is set, so approving posts nothing."
    )


def test_a_source_that_goes_quiet_is_told_from_one_that_stopped():
    from tin_lite.weekly_update_pack import _measured_weeks

    weeks = [date(2026, 11, 2) + timedelta(days=7 * n) for n in range(6)]

    def ran(*counts):
        found = _measured_weeks(weeks, dict(zip(weeks, counts, strict=True)))
        return [week in found for week in weeks]

    # A few people a week: a week with nobody is a 0. Before the first one, it wasn't on.
    assert ran(0, 2, 0, 1, 0, 0) == [False, True, True, True, True, True]
    # Many a week, then nobody: it stopped, for as long as nobody comes.
    assert ran(9, 12, 8, 0, 0, 0) == [True, True, True, False, False, False]
    assert ran(9, 12, 8, 0, 10, 7) == [True, True, True, False, True, True]
