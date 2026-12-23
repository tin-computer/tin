"""client.weekly_update's Went well layout: prospects and leads, three charts, and its message.

Made-up client, people and numbers; every provider is a fake.
"""

from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PIL import Image, ImageChops
from test_weekly_update import doc, good_update, run_check
from test_weekly_update_activities import (
    db,  # noqa: F401 - the fixture
    files_at,
    person,
    setup,
    update_document,
    writer_succeeded,
)

from tin_lite import lead_stage, people_records
from tin_lite import weekly_update as wu
from tin_lite.lead_stage import Event, reached
from tin_lite.weekly_update_chart import SCALE, TILE, render
from tin_lite.weekly_update_layout import FOLDER, changed, for_layout

MONDAY = date(2026, 12, 14)
CONFIG = b'{"layout": "went_well"}'
WRITER = Path(__file__).resolve().parents[1] / "codex_procedures" / wu.WRITER_KEY
PEOPLE_URL = "https://app.example/leads?project=" + "0" * 8 + "-0000-0000-0000-" + "0" * 12
PEOPLE_URL += "&person={person}"


def at(day: int, hour: int = 12) -> datetime:
    return datetime(2026, 12, day, hour, tzinfo=UTC)


# The stages.

COMPANY = lead_stage.COMPANY_VISIT


@pytest.mark.parametrize(
    "events, fit, stage",
    [
        ([], 4, None),
        ([Event("visited", at(1))], 3, "prospect"),
        ([Event("visited", at(1))], 2, None),
        ([Event("visited", at(1))], None, None),
        ([Event("visited", at(1)), Event("viewed", at(1))], 3, "lead"),
        # The same thing again is no second signal, nor is an accepted request's connection.
        ([Event("visited", at(1)), Event("visited", at(2))], 4, "prospect"),
        ([Event("reacted", at(1)), Event("commented", at(2))], 4, "prospect"),
        ([Event("accepted", at(1)), Event("new_connection", at(3))], 4, "prospect"),
        ([Event("accepted", at(1)), Event("reacted", at(3))], 4, "lead"),
        # A reply makes a lead whatever the fit; two signals from a poor fit don't.
        ([Event("replied", at(1))], None, "lead"),
        ([Event("replied", at(1))], 1, "lead"),
        ([Event("visited", at(1)), Event("viewed", at(2))], 2, None),
        # Asked for something, by a visitor report; a visit RB2B named carries the tier too.
        ([Event("visited", at(1), None, "lead")], None, "lead"),
        ([Event("visited", at(1), "rb2b", "lead")], None, None),
        # What the team did and an old connection aren't theirs.
        ([Event("invited", at(1)), Event("messaged", at(2)), Event("connected", at(3))], 4, None),
        # A visit by someone at their company counts once they did something themselves.
        ([Event("visited", at(1), lead_stage.COMPANY_VISIT)], 4, None),
        ([Event("visited", at(1), COMPANY), Event("accepted", at(2))], 4, "lead"),
        ([Event("accepted", at(1)), Event("visited", at(2), COMPANY)], 4, "lead"),
        ([Event("visited", at(1), COMPANY), Event("visited", at(2))], 4, "prospect"),
    ],
)
def test_the_stage_of_a_person(events, fit, stage):
    assert reached(events, fit).stage == stage


def test_each_stage_has_the_day_it_was_reached():
    found = reached([Event("viewed", at(9)), Event("visited", at(1)), Event("replied", at(20))], 3)
    assert (found.prospect, found.lead) == (at(1), at(9))
    # A reply first: never a prospect afterwards.
    assert reached([Event("replied", at(1)), Event("visited", at(2))], 4) == (None, at(1))


def test_the_stages_use_the_people_records_own_words():
    from tin_lite.weekly_update_pack import WARM_FIT

    assert lead_stage.COMPANY_VISIT == people_records.COMPANY_VISIT
    assert lead_stage.FIT == WARM_FIT
    # Every act that counts as a person engaging is a signal or an answer.
    assert set(lead_stage.KINDS) == set(people_records.ENGAGED)
    assert set(wu.KIND_WORDS) == {*lead_stage.SIGNALS, "company_visited"}


# The config.


def test_one_key_turns_the_layout_on():
    found, note = wu.config(CONFIG)
    assert note is None
    assert (found["layout"], found["chart"]) == ("went_well", ["visits", "prospects", "leads"])
    found, note = wu.config(b'{"layout": "went_well", "chart": ["google_clicks", "leads"]}')
    assert found["chart"] == ["google_clicks", "leads"] and note is None
    found, note = wu.config(b'{"layout": "went_well", "chart": ["nope"]}')
    assert found["chart"] == ["visits", "prospects", "leads"] and "one to three" in note
    found, note = wu.config(b'{"layout": "sideways"}')
    assert found == wu.DEFAULT_CONFIG and "layout must be one of" in note


def test_without_the_layout_nothing_new_is_accepted():
    for chart in (["visits", "prospects"], ["visits", "google_clicks", "warm_leads"]):
        found, note = wu.config(json.dumps({"chart": chart}).encode())
        assert found == wu.DEFAULT_CONFIG and "one or two" in note
    # A run whose writer was pinned before the layout existed keeps the default.
    found, note = wu.config(CONFIG, layouts=(wu.HIGHLIGHTS,))
    assert found == wu.DEFAULT_CONFIG and "starts with the next run" in note
    assert wu.layout_of({"config": {"chart": ["visits"]}}) == wu.HIGHLIGHTS


# The chart.

SERIES = {
    "visits": [480, 510, 530, 495, 505, 520, 540, 500, 515, 530, 525, 554, 610],
    "prospects": [4, 6, 5, 8, 7, 9, 6, 10, 8, 7, 11, 9, 12],
    "leads": [None, None, 1, 2, 1, 3, 2, 2, 4, 3, 2, 3, 0],
}


def test_three_tiles_render_and_one_or_two_look_the_same():
    panels = wu.chart_panels({"series": SERIES}, ["visits", "prospects", "leads"])
    assert [p.title for p in panels] == ["Website visits", "Prospects", "Leads"]
    assert panels[2].value == 0  # a week with no leads keeps its tile
    assert panels[0].line == "↑ 18% vs 12-wk avg 517"
    three = Image.open(io.BytesIO(render(panels)))
    assert three.size == (3 * TILE * SCALE, 420 * SCALE)
    for count in (1, 2):
        fewer = Image.open(io.BytesIO(render(panels[:count])))
        # The rule before the next tile straddles the edge, so stop a few pixels short of it.
        box = (0, 0, count * TILE * SCALE - 4, fewer.height)
        assert ImageChops.difference(fewer.crop(box), three.crop(box)).getbbox() is None
    with pytest.raises(ValueError):
        render([*panels, panels[0]])


def test_chart_json_takes_three_tiles_only_in_this_layout():
    panels = wu.chart_panels({"series": SERIES}, ["visits", "prospects", "leads"])
    text = wu.chart_document(panels, MONDAY, layout=wu.WENT_WELL)
    assert "one to three" in text
    assert wu.chart_from_document(text.encode(), layout=wu.WENT_WELL) == panels
    with pytest.raises(wu.ChartUnusable, match="at most two"):
        wu.chart_from_document(text.encode())
    four = json.dumps({"panels": [{}] * 4}).encode()
    with pytest.raises(wu.ChartUnusable, match="at most three"):
        wu.chart_from_document(four, layout=wu.WENT_WELL)


# The update and its message.


def bullets(count: int, lead_in: str) -> list[dict]:
    return [
        {"bold": f"{lead_in} {n}.", "text": f"Detail {n} in one sentence.", "source": "people.json"}
        for n in range(1, count + 1)
    ]


def went_well_update(good: int = 2, bad: int = 1) -> dict:
    return {
        "header": "Acme, week of Dec 14",
        "highlights": bullets(good, "Good result"),
        "lowlights": bullets(bad, "Weak result"),
        "work_done": [{"text": f"Rebuilt page {n} for buyers."} for n in range(1, 6)],
        "leads": [],
    }


def read(update: dict, leads=None) -> tuple[dict, list[str]]:
    return wu.read_update(
        doc(update),
        client="Acme",
        start=MONDAY,
        leads=leads,
        people_url=PEOPLE_URL,
        layout=wu.WENT_WELL,
    )


def lead(name: str, **fields) -> dict:
    return {"person_id": str(uuid4()), "name": name, "company": "Acme Freight", **fields}


def test_the_message_and_its_thread():
    leads = [
        lead("Jake Smith", icp_fit={"value": 4, "why": "x"}, position="VP Sales"),
        lead("Ann Lee", signal="replied"),
        lead("Bo Reed", icp_fit=3, signal="signals", did_so_far={"visited": 1, "viewed": 2}),
    ]
    raw = went_well_update()
    raw["leads"] = [
        {"person": leads[0]["person_id"], "who": "Head of sales", "did": "Read the pricing page"}
    ]
    update, notes = read(raw, leads)
    text = wu.message(update, layout=wu.WENT_WELL)
    link = PEOPLE_URL.format(person=leads[0]["person_id"])
    assert text == (
        "# Acme, week of Dec 14\n\n"
        "## Went well\n\n"
        "- **Good result 1.** Detail 1 in one sentence.\n"
        "- **Good result 2.** Detail 2 in one sentence.\n\n"
        "## Didn't work\n\n"
        "- **Weak result 1.** Detail 1 in one sentence.\n\n"
        "## Leads, week of Dec 14: 3\n\n"
        "| Fit | Who | Company | What they did |\n|---|---|---|---|\n"
        f"| Strong | [Jake Smith]({link}), Head of sales | Acme Freight | Read the pricing page |\n"
        f"| Not scored | [Ann Lee]({PEOPLE_URL.format(person=leads[1]['person_id'])}) "
        "| Acme Freight | Replied to a message |\n"
        f"| Good | [Bo Reed]({PEOPLE_URL.format(person=leads[2]['person_id'])}) "
        "| Acme Freight | Visited the site and viewed a profile |\n\n"
        "## Work done\n\n" + "".join(f"- Rebuilt page {n} for buyers.\n" for n in range(1, 6))
    )
    assert "next" not in text.casefold()

    top, replies = wu.slack_messages(
        text, chart_url="https://tin.test/c.png", chart_alt="alt", layout=wu.WENT_WELL
    )
    assert [b["type"] for b in top["blocks"]] == ["section", "image", "section"]
    assert top["blocks"][0]["text"]["text"] == "*Acme, week of Dec 14*"
    assert top["blocks"][2]["text"]["text"] == (
        "*Went well*\n"
        "• *Good result 1.* Detail 1 in one sentence.\n"
        "• *Good result 2.* Detail 2 in one sentence.\n"
        "*Didn't work*\n"
        "• *Weak result 1.* Detail 1 in one sentence."
    )
    assert [name for name, _ in replies] == ["leads", "thread"]
    table = replies[0][1]
    assert table["blocks"][0]["text"]["text"] == "*Leads, week of Dec 14: 3*"
    header, first, second, _third = table["blocks"][1]["rows"]
    assert [c["elements"][0]["elements"][0]["text"] for c in header] == list(wu.STAGE_LEAD_COLUMNS)
    assert first[1]["elements"][0]["elements"] == [
        {"type": "link", "text": "Jake Smith", "url": link},
        {"type": "text", "text": ", Head of sales"},
    ]
    assert second[0] == {"type": "raw_text", "text": "Not scored"}
    assert "Strong, Jake Smith, Head of sales, Acme Freight" in table["text"]
    assert replies[1][1]["blocks"][0]["text"]["text"].startswith("*Work done*\n• Rebuilt page 1")

    card = wu.card_line(update, [{"channel_name": "g"}], chart=True, layout=wu.WENT_WELL)
    assert card == (
        "2 under Went well, 1 under Didn't work, 5 lines of work done and 3 leads; approving "
        "posts it to #g with the chart, then the leads table and work done as thread replies."
    )
    assert any("Tin wrote who and what they did for 2 of the leads" in n for n in notes)


def test_a_link_that_is_not_to_people_posts_as_words():
    text = (
        "# Acme, week of Dec 14\n\n## Went well\n\n- One.\n\n## Leads, week of Dec 14: 1\n\n"
        "| Fit | Who | Company | What they did |\n|---|---|---|---|\n"
        "| Good | [Jake](https://evil.example/x), CTO | [Acme](https://acme.example) | Visited |\n"
    )
    _top, replies = wu.slack_messages(text, chart_url=None, chart_alt="", layout=wu.WENT_WELL)
    row = replies[0][1]["blocks"][1]["rows"][1]
    assert [cell["text"] for cell in row] == ["Good", "Jake, CTO", "Acme", "Visited"]


def test_at_most_three_bullets_each():
    update, notes = read(went_well_update(good=5, bad=4))
    assert len(update["highlights"]) == len(update["lowlights"]) == 3
    assert {"highlights cut to 3", "lowlights cut to 3"} <= set(notes)


def test_every_bullet_opens_with_its_lead_in():
    raw = went_well_update()
    raw["highlights"] = [
        {"bold": "Two leads from the pricing page", "text": "Both run support teams."},
        {"text": "A demo was booked. Acme Freight picked Thursday."},  # no lead-in given
        {"bold": "Visits doubled", "text": "Visits doubled after the launch."},  # opens the text
    ]
    raw["lowlights"] = ["The comparison post got 12 visits"]
    update, notes = read(raw)
    text = wu.message(update, layout=wu.WENT_WELL)
    assert "- **Two leads from the pricing page.** Both run support teams.\n" in text
    assert "- **A demo was booked.** Acme Freight picked Thursday.\n" in text
    assert "- **Visits doubled** after the launch.\n" in text
    assert "- The comparison post got 12 visits\n" in text
    assert any("lowlights entry has no lead-in" in n for n in notes)


def test_a_week_with_only_one_heading_and_a_week_with_neither():
    update, _ = read(went_well_update(good=0))
    text = wu.message(update, layout=wu.WENT_WELL)
    assert "## Went well" not in text and "## Didn't work" in text and "## Leads" not in text
    # A plausible but unusable result: the shape is right, nothing is postable.
    with pytest.raises(wu.UpdateUnusable, match="nothing that went well"):
        read({**went_well_update(), "highlights": [{"text": " "}], "lowlights": []})


def test_the_default_layout_reads_and_posts_as_before():
    leads = [lead("Jake Smith", icp_fit=4, position="VP Sales", signal="visited")]
    update, notes = wu.read_update(
        doc(good_update()),
        client="Claw Messenger",
        start=date(2026, 12, 7),
        leads=leads,
        people_url=PEOPLE_URL,
    )
    assert set(update) == {
        "header",
        "highlights",
        "lowlights",
        "work_done",
        "leads",
        "notes_for_reviewer",
    }
    assert notes == ["Tin wrote who and what they did for 1 of the warm leads"]
    text = wu.message(update)
    link = PEOPLE_URL.format(person=leads[0]["person_id"])
    assert text == (
        "# Claw Messenger, week of Dec 7\n\n## Highlights\n\n"
        + "".join(
            f"- Google sent **{n} more clicks** to the pricing page than the week before.\n"
            for n in (12, 14, 16, 18, 20)
        )
        + "\n## Lowlights\n\n"
        "- Searches for message templates brought 900 impressions and no clicks.\n\n"
        "## Work done\n\n"
        + "".join(
            f"- Rebuilt page {n} with the comparison buyers asked about.\n" for n in range(1, 6)
        )
        + "\n## Warm leads\n\n| Name | Company | Who | What they did | Fit |\n"
        "|---|---|---|---|---|\n"
        f"| [Jake Smith]({link}) | Acme Freight | VP Sales | Visited the site | Strong |\n"
    )
    _top, replies = wu.slack_messages(text, chart_url=None, chart_alt="")
    assert [name for name, _ in replies] == ["thread", "leads"]


# The writer's instructions.


@dataclass(frozen=True)
class Writer:
    """The two fields of the pinned procedure that for_layout reads."""

    prompt: str
    skill_files: dict[str, bytes]


@pytest.fixture
def writer() -> Writer:
    skills = WRITER / "skills"
    files = {
        path.relative_to(skills).as_posix(): path.read_bytes()
        for path in skills.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }
    return Writer((WRITER / "PROMPT.md").read_text(), files)


def test_the_default_writer_reads_its_files_as_they_are(writer):
    found = for_layout(writer, None)
    assert found.prompt == writer.prompt
    assert set(writer.skill_files) - set(found.skill_files) == {f"{FOLDER}went_well.md"}
    assert all(found.skill_files[name] == writer.skill_files[name] for name in found.skill_files)


def test_the_went_well_writer_reads_one_set_of_rules(writer):
    found = for_layout(writer, "went_well")
    skill = found.skill_files["weekly-update/SKILL.md"].decode()
    check = found.skill_files["update-check/SKILL.md"].decode()
    assert not any(name.startswith(FOLDER) for name in found.skill_files)
    for text in (found.prompt, skill, check):
        assert not re.search(r"warm.lead|at least five|six or\s+more|~~~|\[\.\.\.\]", text, re.I)
    assert '"Went well"' in found.prompt and '"Didn\'t work"' in found.prompt
    assert "--layout went_well" in check
    # Its own example is in its own shape, and passes Tin's reading unchanged.
    example = json.loads(re.search(r"```json\n(.*?)\n```", skill, re.S).group(1))
    update, notes = read({**example, "header": "Acme, week of Dec 14", "leads": []})
    assert notes == [] and update["lowlights"][0]["bold"] == "Template searches brought no clicks."


def test_a_layout_that_no_longer_fits_the_prompt_is_refused(writer):
    layout = "~~~old PROMPT.md\nWords nobody wrote.\n~~~\n~~~new\nx\n~~~\n"
    with pytest.raises(ValueError, match="matches 0 places"):
        changed({"PROMPT.md": writer.prompt}, layout)
    with pytest.raises(ValueError, match="broken pair"):
        changed({"PROMPT.md": writer.prompt}, "~~~old PROMPT.md\nx\n")
    with pytest.raises(ValueError, match="no sideways layout"):
        for_layout(writer, "sideways")


def test_the_writers_check_knows_the_layout(tmp_path, monkeypatch):
    import subprocess

    real = subprocess.run

    def with_layout(command, **options):
        return real([*command, "--layout", "went_well"], **options)

    good = {**went_well_update(good=3, bad=3), "header": "Claw Messenger, week of Dec 7"}
    assert "lowlights: 3 items" in run_check(tmp_path, good)  # the default layout's own rule
    monkeypatch.setattr(subprocess, "run", with_layout)
    assert "items" not in run_check(tmp_path, good) and "bold" not in run_check(tmp_path, good)
    bad = {**good, "highlights": [*bullets(4, "Good"), {"text": "No lead-in here."}]}
    bad["lowlights"] = [{"bold": "Nobody clicked.", "text": "Nobody clicked all week."}]
    found = run_check(tmp_path, bad)
    assert "highlights: 5 items -> 0 to 3" in found and "no lead-in" in found
    assert "the detail repeats the lead-in" in found


# A whole run.


async def act(conn, project_id, record, kind, when, source=None):
    await conn.execute(
        "INSERT INTO record_events (id, project_id, record_id, kind, event_key, occurred_at, "
        "detail) VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb)",
        uuid4(),
        project_id,
        record,
        kind,
        f"{kind}:{record}:{when.isoformat()}",
        when,
        json.dumps({"source": source} if source else {}),
    )


async def stage_people(pool, project_id) -> dict[str, object]:
    """`person` gives each one signal on Wednesday Dec 9, in the week of Dec 7."""
    made = {}
    async with pool.acquire() as conn:
        await people_records.ensure_fields(conn, project_id)

        async def add(name, fit, kind="visited", **more):
            made[name] = await person(
                conn, project_id, fit=fit, headline=name, company=f"{name} Co", kind=kind, **more
            )

        await add("prospect", 3)
        await add("second signal", 4)
        await act(conn, project_id, made["second signal"], "viewed", at(2))
        await add("replied unrated", None, kind="replied")
        await add("poor fit", 2)
        await act(conn, project_id, made["poor fit"], "viewed", at(10))
        await add("customer", 4, customer="yes")
        await add("company only", 4, source=people_records.COMPANY_VISIT)
        # A lead since last week: this week's visit makes nobody a lead twice.
        await add("lead before", 4)
        await act(conn, project_id, made["lead before"], "viewed", at(1))
        await act(conn, project_id, made["lead before"], "reacted", at(3))
        # Reached both stages this week: a lead only.
        await add("both", 3)
        await act(conn, project_id, made["both"], "reacted", at(11))
        # First signal after the week ended.
        await act(conn, project_id, made["prospect"], "viewed", at(15))
    return made


def with_registry(env, *, layout=True) -> None:
    """The parent's registry revision, holding the writer with or without the layout input."""
    schema = json.loads(json.dumps(wu.WRITER_INPUT_SCHEMA))
    if not layout:
        del schema["properties"]["layout"]
    read_file = env.storage.read_canonical_artifact

    async def read_canonical_artifact(*, repo_id, commit_sha, path):
        if repo_id == "registry/workflows":
            assert path == f"workflows/{wu.WRITER_KEY}.json"
            return json.dumps({"executor": "codex.procedure", "input_schema": schema}).encode()
        return await read_file(repo_id=repo_id, commit_sha=commit_sha, path=path)

    env.storage.read_canonical_artifact = read_canonical_artifact


async def test_a_week_in_the_went_well_layout(db):  # noqa: F811
    env = await setup(db)
    env.storage.repo.edit({wu.CONFIG_PATH: CONFIG}, message="layout")
    with_registry(env)
    made = await stage_people(db.pool, env.project.id)
    acts, run_id = env.acts, str(env.run_id)
    # Temporal history sees what it always saw.
    assert await acts.prepare(run_id) == {"week_start": "2026-12-07"}
    pinned = (await db.get_effect(f"weekly:{run_id}:prepare")).result
    assert pinned["config"]["layout"] == "went_well" and pinned["config_note"] is None
    # A later change to the config is the next run's.
    env.storage.repo.edit({wu.CONFIG_PATH: b"{}"}, message="back")

    await acts.gather(run_id)
    pack = (await db.get_effect(f"weekly:{run_id}:pack")).result
    tree = files_at(env.storage, pack["canonical_commit_sha"])
    metrics = json.loads(tree[wu.pack_path(date(2026, 12, 7), "metrics.json")][1])
    series = metrics["series"]
    assert len(series["prospects"]) == len(series["leads"]) == len(series["visits"]) == 13
    assert (series["prospects"][-2:], series["leads"][-2:]) == ([1, 1], [1, 3])
    assert "warm_leads" not in series and "warm_leads" not in metrics["notes"]
    assert metrics["labels"]["prospects"] == "Prospects"
    people = json.loads(tree[wu.pack_path(date(2026, 12, 7), "people.json")][1])
    assert (people["leads_this_week"], people["prospects_this_week"]) == (3, 1)
    assert people["not_counted_this_week"] == {"a customer": 1}
    assert [row["person_id"] for row in people["top_leads"]] == [
        str(made[name]) for name in ("second signal", "both", "replied unrated")
    ]
    assert "Never Shown" not in json.dumps([people["leads"], people["prospects"]])

    raw = {**went_well_update(good=4), "header": "Claw Messenger, week of Dec 7"}
    await writer_succeeded(db, env, doc(raw))
    assert await acts.collect(run_id) == {"highlights": 3, "unusable": False}
    await acts.publish(run_id)
    await acts.request_review(run_id)
    files = (await db.get_effect(f"weekly:{run_id}:review_files")).result
    tree = files_at(env.storage, files["revision"])
    folder = "reports/weekly-update/2026-12-07"
    chart = json.loads(tree[f"{folder}/chart.json"][1])
    assert [p["title"] for p in chart["panels"]] == ["Website visits", "Prospects", "Leads"]
    text = tree[f"{folder}/update.md"][1].decode()
    assert "## Leads, week of Dec 7: 3" in text and "| Not scored | [Never Shown](" in text

    # The reviewer changes one of the three tiles, then approves.
    chart["panels"][2]["title"] = "New leads"
    env.storage.repo.edit({f"{folder}/chart.json": json.dumps(chart).encode()})
    assert await acts.record_approval(run_id) == {"chart": True, "edited": True}
    assert await acts.post(run_id) == {"outcome": "sent"}
    top, leads, work = env.slack.posts
    assert top["blocks"][2]["text"]["text"].startswith("*Went well*\n• *Good result 1.* Detail")
    assert leads["blocks"][0]["text"]["text"] == "*Leads, week of Dec 7: 3*"
    assert work["blocks"][0]["text"]["text"].startswith("*Work done*")
    assert leads["thread_ts"] == work["thread_ts"] == "1765700000.000101"


async def test_a_writer_pinned_before_the_layout_keeps_the_default(db):  # noqa: F811
    env = await setup(db)
    env.storage.repo.edit({wu.CONFIG_PATH: CONFIG}, message="layout")
    with_registry(env, layout=False)
    await env.acts.prepare(str(env.run_id))
    pinned = (await db.get_effect(f"weekly:{env.run_id}:prepare")).result
    assert pinned["config"] == wu.DEFAULT_CONFIG
    assert "starts with the next run" in pinned["config_note"]


async def test_todays_config_gets_todays_pack_and_message(db):  # noqa: F811
    env = await setup(db)  # no registry stub: the default layout never reads the writer's schema
    env.storage.repo.edit(
        {wu.CONFIG_PATH: b'{"chart": ["visits", "warm_leads"]}'}, message="config"
    )
    await stage_people(db.pool, env.project.id)
    run_id = str(env.run_id)
    await env.acts.prepare(run_id)
    # A run prepared before this release pinned no layout at all.
    await db.pool.execute(
        "UPDATE effect_receipts SET result = result #- '{config,layout}' WHERE execution_key = $1",
        f"weekly:{run_id}:prepare",
    )
    await env.acts.gather(run_id)
    pack = (await db.get_effect(f"weekly:{run_id}:pack")).result
    tree = files_at(env.storage, pack["canonical_commit_sha"])
    metrics = json.loads(tree[wu.pack_path(date(2026, 12, 7), "metrics.json")][1])
    assert not {"prospects", "leads"} & {*metrics["series"], *metrics["notes"]}
    assert metrics["series"]["warm_leads"][-1] and metrics["warm_lead_parts"]
    people = json.loads(tree[wu.pack_path(date(2026, 12, 7), "people.json")][1])
    assert list(people) == [
        "warm_leads_this_week",
        "parts_this_week",
        "engaged_on_linkedin_this_week",
        "people_added_this_week",
        "marked_customer_this_week",
        "not_counted_this_week",
        "leads",
        "top_leads",
        "note",
    ]
    await writer_succeeded(db, env, update_document())
    await env.acts.collect(run_id)
    await env.acts.publish(run_id)
    files = (await db.get_effect(f"weekly:{run_id}:review_files")).result
    tree = files_at(env.storage, files["revision"])
    text = tree["reports/weekly-update/2026-12-07/update.md"][1].decode()
    assert re.findall(r"^## (.*)$", text, re.M) == [
        "Highlights",
        "Lowlights",
        "Work done",
        "Warm leads",
    ]
    chart = json.loads(tree["reports/weekly-update/2026-12-07/chart.json"][1])
    assert [p["metric"] for p in chart["panels"]] == ["visits", "warm_leads"]
    assert chart["about"].startswith("The chart's tiles, one or two.")


@dataclass(frozen=True)
class Template:
    executor: str
    definition: dict


@pytest.mark.parametrize("layout", [None, "went_well"])
async def test_the_writer_is_told_the_layout_only_when_chosen(monkeypatch, layout):
    from tin_lite import run_service
    from tin_lite.catalog import BUILTIN_WORKFLOWS
    from tin_lite.weekly_update_activities import WeeklyUpdateActivities
    from tin_lite.workflow_inputs import normalize_workflow_inputs

    started = {}

    async def start_workflow_run(**options):
        started.update(options)
        return SimpleNamespace(
            id=uuid4(), executor="codex.procedure", temporal_workflow_id="w", project_id=None
        )

    monkeypatch.setattr(run_service, "start_workflow_run", start_workflow_run)
    acts = WeeklyUpdateActivities(database=None, storage=None, settings=None, integrations=None)
    pinned = {"week_start": "2026-12-14", "client_name": "Acme", "config": {"chart": ["visits"]}}
    if layout:
        pinned["config"]["layout"] = layout
    run = SimpleNamespace(
        id=uuid4(),
        project_id=uuid4(),
        definition_commit_sha="a" * 40,
        started_by_clerk_user_id="u",
        trigger_source="schedule",
        trigger_client=None,
        started_by_oauth_client_id=None,
    )

    async def value(result):
        return result

    definition = next(b for b in BUILTIN_WORKFLOWS if b.key == wu.WRITER_KEY).definition
    acts._saved_child = lambda *a: value(None)
    acts._receipt = lambda *a: value(pinned)
    acts._writer_definition = lambda *a: value(definition)
    acts._once = lambda key, compute: compute(None)
    acts.db = SimpleNamespace(
        get_registry_workflow=lambda key: value(Template("codex.procedure", definition)),
        billing=None,
    )
    await acts._start_writer(run, attempt=1)
    expected = {"parent_run_id", "week_start", "client_name"} | ({"layout"} if layout else set())
    assert set(started["input_payload"]) == expected
    assert started["input_payload"].get("layout") == layout
    normalize_workflow_inputs(
        schema=started["input_schema"],
        project_id=run.project_id,
        inputs=started["input_payload"],
    )
