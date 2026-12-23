"""AI answers measured: the message in a client's main channel after each AI Visibility run.
Its words, its image, and which measurements post."""

from __future__ import annotations

import io
import json
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from PIL import Image
from test_connection_collection import collection_db as collection_db
from test_linkedin_accepts import runtime, settings
from test_linkedin_engagers import fixture
from test_main_channel import MAIN, main
from test_rb2b_slack import POSTER, Slack

from tin_lite import blog_announce, main_channel, main_channel_ai, rb2b_slack
from tin_lite import main_channel_ai_chart as chart
from tin_lite.ai_visibility import AIVisibilityStore, Report
from tin_lite.integrations import IntegrationDeliveryRefusedError
from tin_lite.main_channel_ai_chart import Measured

NOV_2, NOV_23, DEC_14 = date(2026, 11, 2), date(2026, 11, 23), date(2026, 12, 14)
PAYROLL = {"1a": "C1", "1b": "C1"}


def report(week: date, questions: dict[str, str], outcomes: dict[str, list[str]]) -> Report:
    """A week's report: question ID to group, and each question's web answers. Group B1 is
    branded, so it stays out of the score."""

    titles = {"C1": "Payroll", "C2": "Contractor payments", "C3": "Expenses", "B1": "Branded"}
    return Report.model_validate(
        {
            "version": 1,
            "week_start": week.isoformat(),
            "collected_at": f"{week}T06:00:00+00:00",
            "takes": 10,
            "engines": [
                {"key": "chat", "name": "Chat", "kind": "web"},
                {"key": "recall", "name": "Recall", "kind": "memory"},
            ],
            "sections": [{"key": "S", "title": "Agencies"}],
            "groups": [{"key": k, "section": "S", "title": t} for k, t in titles.items()],
            "questions": [
                {"id": q, "group": g, "text": f"Question {q}?", "in_score": g != "B1"}
                for q, g in questions.items()
            ],
            "answers": [
                {"question": q, "engine": "chat", "take": take, "outcome": outcome}
                for q, given in outcomes.items()
                for take, outcome in enumerate(given, 1)
            ]
            # Answers without web search are on no page and in no message.
            + [
                {"question": q, "engine": "recall", "take": 1, "outcome": "recommended"}
                for q in questions
            ],
        }
    )


def first(week: date = NOV_23) -> Report:
    """Two questions, eight answers: mentioned in 50%, recommended in 25%."""

    return report(
        week,
        PAYROLL,
        {
            "1a": ["recommended", "mentioned", "none", "none"],
            "1b": ["recommended", "mentioned", "none", "none"],
        },
    )


def grown(week: date = DEC_14, **groups: str) -> Report:
    """The same two questions and more: every added one is recommended in one answer of four,
    and an engine that gave no answer never counts."""

    groups = groups or {"2a": "C2", "2b": "C2"}
    answers = {q: ["mentioned"] * 4 for q in PAYROLL}
    answers |= {q: ["recommended", "none", "none", "none", "no_answer"] for q in groups}
    return report(week, {**PAYROLL, **groups}, answers)


async def stored(f, week: Report) -> None:
    await AIVisibilityStore(f.db).save(f.project.id, week)


async def ran(f, week: date | None, *, ago: timedelta = timedelta(0), status="succeeded") -> UUID:
    """An AI Visibility run and its receipts, finished `ago`. Without a week, it skipped."""

    db, workflow_id, run_id = f.db, uuid4(), uuid4()
    key = "organic.ai_visibility"
    await db.pool.execute(
        """INSERT INTO workflows (id,key,title,executor,definition_repo_id,
                definition_path,current_commit_sha,version_label,definition)
           VALUES ($1,$2,$2,$2,'registry/workflows','a.json',$3,'1','{}')
           ON CONFLICT DO NOTHING""",
        workflow_id,
        key,
        "d" * 40,
    )
    workflow_id = await db.pool.fetchval("SELECT id FROM workflows WHERE key = $1", key)
    await db.pool.execute(
        """INSERT INTO workflow_runs
           (id,project_id,workflow_id,executor,definition_commit_sha,temporal_workflow_id,
            thread_id,generation,fencing_token,status,lease_active,started_by_clerk_user_id,
            input,trigger_source,finished_at)
           VALUES ($1,$2,$3,$4,$5,$6,$7,1,1,$8,false,'user_acme','{}','schedule',$9)""",
        run_id,
        f.project.id,
        workflow_id,
        key,
        "d" * 40,
        f"{key}:{run_id}",
        str(run_id),
        status,
        datetime.now(UTC) - ago,
    )
    panel = {"verdict": "skip" if week is None else "measure"}
    receipts = {"panel": panel}
    if week is not None:
        panel["panel"] = json.dumps({"brand": {"name": "Acme", "domain": "acme.example"}})
        receipts["week"] = {"week_start": week.isoformat()}
    for name, result in receipts.items():
        execution_key = f"{run_id}:ai_visibility:{name}"
        async with db.effect_lock(execution_key, key) as (conn, _):
            await db.start_effect(conn, execution_key=execution_key, operation=key)
            await db.complete_effect(conn, execution_key=execution_key, result=result)
    return run_id


async def on(f, *, since: timedelta = timedelta(hours=1)) -> None:
    """The message is on, and has been for `since`."""

    await main(f, main_channel.AI_ANSWERS)
    await f.db.pool.execute(
        "UPDATE main_channels SET updated_at = now() - $1::interval WHERE project_id = $2",
        since,
        f.project.id,
    )


def texts(body: dict) -> list[str]:
    return [b["text"]["text"] for b in body["blocks"] if b["type"] == "section"]


# The words.


@pytest.mark.parametrize(
    ("before", "says"),
    [
        (None, ""),
        (34, ", up from 34% on Nov 23"),
        (52, ", down from 52% on Nov 23"),
        (47, ", the same as on Nov 23"),
    ],
)
def test_the_headline_compares_with_the_measurement_before(before, says):
    history = [Measured(NOV_2, 10, 5)] if before is not None else []
    history += [Measured(NOV_23, before, 9)] if before is not None else []
    history.append(Measured(DEC_14, 47, 22))
    assert main_channel_ai.headline("Acme", history) == (
        f"AI assistants mention Acme in 47% of answers{says}"
    )


def test_the_whole_message_as_agreed():
    body = main_channel_ai.message(
        name="Acme & Co",
        history=[Measured(NOV_23, 34, 12), Measured(DEC_14, 47, 22)],
        new="we added questions on Payroll. Acme & Co is recommended in 22% of those.",
        image_url="https://tin.test/api/procedure-screenshots/t.png",
        open_url="https://app.tin.test/ai-visibility?project=p",
    )
    assert [b["type"] for b in body["blocks"]] == ["section", "image", "section", "actions"]
    assert texts(body) == [
        "*AI assistants mention Acme &amp; Co in 47% of answers, up from 34% on Nov 23*",
        "*What's new:* we added questions on Payroll. "
        "Acme &amp; Co is recommended in 22% of those.",
    ]
    (button,) = body["blocks"][-1]["elements"]
    assert button["text"]["text"] == "Open in Tin"
    assert button["url"] == "https://app.tin.test/ai-visibility?project=p"


def test_whats_new_says_what_was_added_and_how_it_does():
    new = main_channel_ai.whats_new
    # One group: its title is the topic. Several: how many.
    assert new("Acme", grown(), first()) == (
        "we added questions on Contractor payments. Acme is recommended in 25% of those."
    )
    assert new("Acme", grown(**{"2a": "C2", "3a": "C3"}), first()) == (
        "we added 2 questions. Acme is recommended in 25% of those."
    )
    assert new("Acme", grown(**{"3a": "C3"}), first()) == (
        "we added a question on Expenses. Acme is recommended in 25% of its answers."
    )


def test_whats_new_is_left_out_when_the_panel_did_not_grow():
    new = main_channel_ai.whats_new
    assert new("Acme", first(DEC_14), None) is None
    assert new("Acme", first(DEC_14), first()) is None
    assert new("Acme", first(DEC_14), grown(NOV_23)) is None
    # One question swapped for another.
    swapped = report(DEC_14, {"1a": "C1", "2a": "C2"}, {"1a": ["none"], "2a": ["none"]})
    assert new("Acme", swapped, first()) is None
    # A question that is shown but stays out of the score.
    assert new("Acme", grown(**{"9a": "B1"}), first()) is None


# The image.


@pytest.mark.parametrize("count", [1, 2, 6, 9])
def test_the_chart_is_a_png_of_two_tiles(count):
    history = [Measured(NOV_2 + timedelta(weeks=i), 30 + 5 * i, 3 * i) for i in range(count)]
    image = Image.open(io.BytesIO(chart.render(history)))
    assert image.format == "PNG"
    assert image.size == (2 * chart.TILE * 2, chart.HEIGHT * 2)
    # The latest bar is green; the earlier ones, when there are any, are sand.
    colors = {color for _n, color in image.convert("RGB").getcolors(1 << 24)}
    assert (0x5D, 0x7A, 0x45) in colors
    assert ((0xD8, 0xCC, 0xB4) in colors) is (count > 1)


def test_the_chart_draws_zeros_and_keeps_the_latest_measurements():
    assert chart.render([Measured(NOV_2, 0, 0)]).startswith(b"\x89PNG")
    history = [Measured(NOV_2 + timedelta(weeks=i), 30 + i, i) for i in range(9)]
    assert chart.render(history) == chart.render(history[-chart.MOST :])
    with pytest.raises(ValueError):
        chart.render([])


# What posts.


async def test_nothing_posts_until_an_operator_turns_it_on(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await stored(f, first())
    await ran(f, NOV_23)
    # No main channel, then one with every other message on.
    assert await main_channel_ai.post_measured(runtime(f, slack), settings()) == 0
    await main(f, *(kind for kind in main_channel.KINDS if kind != main_channel.AI_ANSWERS))
    await f.db.pool.execute("UPDATE main_channels SET updated_at = now() - interval '1 hour'")
    assert await main_channel_ai.post_measured(runtime(f, slack), settings()) == 0
    assert slack.posts == []
    assert await f.db.pool.fetchval("SELECT count(*) FROM procedure_screenshots") == 0


async def test_each_measurement_posts_once_with_its_image(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f)
    await stored(f, first())
    await stored(f, grown())
    run_id = await ran(f, DEC_14)
    assert await main_channel_ai.post_measured(runtime(f, slack), settings()) == 1
    assert await main_channel_ai.post_measured(runtime(f, slack), settings()) == 0
    # 8 of the first two questions' 8 answers and 2 of the added ones' 8.
    said = "AI assistants mention Acme in 62% of answers, up from 50% on Nov 23"
    assert slack.posts == [{"project": POSTER, "channel": MAIN, "text": said}]
    assert texts(slack.bodies[0]) == [
        f"*{said}*",
        "*What's new:* we added questions on Contractor payments. "
        "Acme is recommended in 25% of those.",
    ]
    image = slack.bodies[0]["blocks"][1]
    token = image["image_url"].removeprefix("x/api/procedure-screenshots/").removesuffix(".png")
    assert (await blog_announce.read(f.db.pool, token)).startswith(b"\x89PNG")
    (button,) = slack.bodies[0]["blocks"][-1]["elements"]
    assert button["text"]["text"] == "Open in Tin"
    assert button["url"] == f"https://app.tin.test/ai-visibility?project={f.project.id}"
    key = await f.db.pool.fetchval("SELECT post_key FROM rb2b_slack_posts")
    assert key == f"ai-answers:{run_id}"


async def test_a_first_measurement_compares_with_nothing(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f)
    await stored(f, first())
    await ran(f, NOV_23)
    assert await main_channel_ai.post_measured(runtime(f, slack), settings()) == 1
    assert texts(slack.bodies[0]) == ["*AI assistants mention Acme in 50% of answers*"]


async def test_only_a_fresh_measurement_after_the_switch_on_posts(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await stored(f, first())
    # Finished before the message was turned on.
    await on(f, since=timedelta(hours=1))
    await ran(f, NOV_23, ago=timedelta(hours=2))
    assert await main_channel_ai.post_measured(runtime(f, slack), settings()) == 0
    # Finished after it, but days ago.
    await on(f, since=timedelta(days=30))
    await f.db.pool.execute("UPDATE workflow_runs SET finished_at = now() - interval '3 days'")
    assert await main_channel_ai.post_measured(runtime(f, slack), settings()) == 0
    # A run that skipped its week, and one that failed after it stored the week.
    await ran(f, None)
    await ran(f, NOV_23, status="failed")
    assert await main_channel_ai.post_measured(runtime(f, slack), settings()) == 0
    assert slack.posts == []


async def test_the_message_posts_without_an_image_tin_cannot_draw(collection_db, monkeypatch):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f)
    await stored(f, first())
    await ran(f, NOV_23)

    def broken(_history):
        raise OSError("no font")

    monkeypatch.setattr(main_channel_ai, "render", broken)
    assert await main_channel_ai.post_measured(runtime(f, slack), settings()) == 1
    assert [b["type"] for b in slack.bodies[0]["blocks"]] == ["section", "actions"]


async def test_the_message_posts_without_an_image_slack_refuses(collection_db):
    f = await fixture(collection_db)

    class NoImages(Slack):
        async def post(self, project_id, *, channel_id, text, blocks):
            ts = await super().post(project_id, channel_id=channel_id, text=text, blocks=blocks)
            if any(block["type"] == "image" for block in blocks):
                raise IntegrationDeliveryRefusedError(
                    "Slack refused the post: Slack could not read the message", status=200
                )
            return ts

    slack = NoImages(f.db)
    await on(f)
    await stored(f, first())
    await ran(f, NOV_23)
    assert await main_channel_ai.post_measured(runtime(f, slack), settings()) == 1
    assert [[b["type"] for b in body["blocks"]] for body in slack.bodies] == [
        ["section", "image", "actions"],
        ["section", "actions"],
    ]
    assert await main_channel_ai.post_measured(runtime(f, slack), settings()) == 0


async def test_the_digest_loop_posts_it(monkeypatch):
    """The poller is one of the loop's steps."""

    called = []

    async def step(_runtime, _settings):
        called.append(True)

    async def stop(_seconds):
        raise StopAsyncIteration

    monkeypatch.setattr(main_channel_ai, "post_measured", step)
    monkeypatch.setattr(rb2b_slack.asyncio, "sleep", stop)
    monkeypatch.setattr(rb2b_slack.logger, "exception", lambda *_a: None)
    with pytest.raises(StopAsyncIteration):
        await rb2b_slack.digest_loop(None, None)
    assert called == [True]
