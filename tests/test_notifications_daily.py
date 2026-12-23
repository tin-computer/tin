"""The daily post in a managed client's notifications channel: its clock, its words, what it
replaces while it is on, and the working day Tin's first message waits after it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from test_connection_collection import collection_db as collection_db
from test_leads import lead
from test_linkedin_accepts import (
    AFTER,
    CHANNEL,
    REQUEST,
    Profiles,
    accepted,
    campaign,
    campaigns_run,
    channel,
    runtime,
    settings,
)
from test_linkedin_engagers import fixture
from test_rb2b_slack import POSTER, Slack, buttons, text_of

from tin_lite import (
    blog_publish,
    campaigns,
    daily_clock,
    linkedin_accepts,
    notifications_daily,
    rb2b_slack,
)

NEW_YORK = ZoneInfo("America/New_York")
# Monday morning, half an hour after the post is due in UTC.
MONDAY = datetime(2026, 12, 21, 9, 30, tzinfo=UTC)
FRIDAY_AFTERNOON = datetime(2026, 12, 18, 14, 0, tzinfo=UTC)


def at(month: int, day: int, hour: int, minute: int = 0, zone=UTC) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=zone)


# The clock.


def test_nothing_is_due_before_nine_or_on_a_weekend():
    assert daily_clock.window(at(12, 21, 8, 59), UTC) is None
    assert daily_clock.window(at(12, 19, 12), UTC) is None
    assert daily_clock.window(at(12, 20, 12), UTC) is None


def test_a_weekday_s_post_covers_the_day_before_and_monday_s_the_weekend_too():
    assert daily_clock.window(at(12, 22, 9), UTC) == (
        "2026-12-22",
        at(12, 21, 9),
        at(12, 22, 9),
    )
    day, start, end = daily_clock.window(MONDAY, UTC)
    assert (day, start, end) == ("2026-12-21", at(12, 18, 9), at(12, 21, 9))
    assert daily_clock.label(start, end) == "Fri Dec 18 to Sun Dec 20"
    assert daily_clock.label(at(12, 21, 9), at(12, 22, 9)) == "Mon Dec 21"


def test_the_window_is_cut_at_nine_in_the_project_s_own_zone():
    # 9:30 in New York is 14:30 UTC; at 13:30 UTC nothing is due there yet.
    assert daily_clock.window(at(12, 21, 13, 30), NEW_YORK) is None
    day, start, end = daily_clock.window(at(12, 21, 14, 30), NEW_YORK)
    assert day == "2026-12-21"
    assert (start, end) == (at(12, 18, 9, zone=NEW_YORK), at(12, 21, 9, zone=NEW_YORK))
    assert daily_clock.zone("Not/AZone") == ZoneInfo("UTC")


@pytest.mark.parametrize(
    ("accept", "reported", "held"),
    [
        # Friday afternoon: Monday's post names them, Tin waits until Tuesday.
        (at(12, 18, 14), at(12, 21, 9), at(12, 22, 9)),
        # Thursday after the post: Friday's post, Tin waits until Monday.
        (at(12, 17, 10), at(12, 18, 9), at(12, 21, 9)),
        # Monday before the post: that morning's post.
        (at(12, 21, 8), at(12, 21, 9), at(12, 22, 9)),
        # Exactly at nine belongs to the next day's post.
        (at(12, 21, 9), at(12, 22, 9), at(12, 23, 9)),
        # A weekend accept: Monday's post.
        (at(12, 19, 23), at(12, 21, 9), at(12, 22, 9)),
    ],
)
def test_tin_waits_one_working_day_past_the_post_that_names_the_accept(accept, reported, held):
    assert daily_clock.reported_at(accept, UTC) == reported
    assert daily_clock.hold_until(accept, UTC) == held


# The first message after an accept.


def person_row(**changes) -> dict:
    row = {
        "request_status": "accepted",
        "settled_at": FRIDAY_AFTERNOON,
        "enrolled_at": FRIDAY_AFTERNOON - timedelta(days=3),
        "message_times": [],
        "campaign_status": "active",
        "lead_status": "open",
        "end_reason": None,
        "ended_at": None,
        "relationship": None,
        "daily_zone": None,
    }
    return row | changes


def test_the_first_message_waits_for_the_daily_post_only_where_there_is_one():
    steps = [REQUEST, AFTER]
    # No daily post: the step's own two days, so it is due on Sunday and goes on Monday.
    plain = campaigns.next_step(steps, person_row(), MONDAY)
    held = campaigns.next_step(steps, person_row(daily_zone="UTC"), MONDAY)
    assert plain["action"] == "message"
    assert held == {"action": "wait", "why": "delay", "until": at(12, 22, 9)}
    # Once the working day has passed, the message goes.
    assert campaigns.next_step(steps, person_row(daily_zone="UTC"), at(12, 22, 9))["action"] == (
        "message"
    )
    # A longer delay of the step's own still wins.
    long = [REQUEST, AFTER | {"delay_days": 7}]
    assert campaigns.next_step(long, person_row(daily_zone="UTC"), MONDAY)["until"] == (
        FRIDAY_AFTERNOON + timedelta(days=7)
    )


# The words.


def fact(name: str, company: str, sender: str, following: str) -> dict:
    slug = name.lower().replace(" ", "-")
    return {
        "person": {"name": name, "company": company, "url": f"https://www.linkedin.com/in/{slug}"},
        "sender": sender,
        "next": following,
    }


def test_the_post_groups_accepts_by_sender_and_says_once_what_follows():
    sends = "✉️ Tin sends the campaign's message Tue Dec 22"
    writes = "✍️ No message in this campaign: Jake writes to them"
    body = notifications_daily.message(
        label="Fri Dec 18 to Sun Dec 20",
        requests=27,
        accepted=[
            fact("Jane Doe", "Acme", "Jake", sends),
            fact("Ali Kaya", "Bolt", "Jake", sends),
            fact("Sam Lee", "Initech", "Jake", writes),
            fact("Dana Fox", "Globex", "Maya", sends),
            fact("Omar Reed", "Hooli", "Maya", sends),
        ],
        people=[],
        companies=[{"name": "Umbrella"}, {"name": "Umbrella"}],
        blog=[
            {"title": "Hiring in 2027", "url": "https://acme.test/blog/hiring"},
            {"title": "Notes from the field", "url": None},
        ],
        open_url="https://app.tin.test/leads?project=p",
    )
    assert body["text"] == "Fri Dec 18 to Sun Dec 20: 27 requests sent, 5 accepted"
    assert text_of(body) == (
        "*Fri Dec 18 to Sun Dec 20: 27 requests sent, 5 accepted*\n"
        "*Accepted*\n"
        "• Jake: <https://www.linkedin.com/in/jane-doe|Jane Doe> (Acme), "
        "<https://www.linkedin.com/in/ali-kaya|Ali Kaya> (Bolt), "
        "<https://www.linkedin.com/in/sam-lee|Sam Lee> (Initech)\n"
        "• Maya: <https://www.linkedin.com/in/dana-fox|Dana Fox> (Globex), "
        "<https://www.linkedin.com/in/omar-reed|Omar Reed> (Hooli)\n"
        f"• 4 of them: {sends}\n"
        f"• Sam: {writes}\n"
        "*On the site*\n"
        "• Someone at Umbrella\n"
        "*Live on the blog*\n"
        "• <https://acme.test/blog/hiring|Hiring in 2027>\n"
        "• Notes from the field"
    )
    assert buttons(body) == [("Open in Tin", "https://app.tin.test/leads?project=p")]


def test_an_empty_window_has_no_post_and_a_quiet_one_no_counts():
    empty = {"requests": 0, "accepted": [], "people": [], "companies": [], "blog": []}
    assert notifications_daily.message(label="Mon Dec 21", open_url="x", **empty) is None
    only_blog = empty | {"blog": [{"title": "A post", "url": None}]}
    body = notifications_daily.message(label="Mon Dec 21", open_url="https://x.test", **only_blog)
    assert text_of(body) == "*Mon Dec 21*\n*Live on the blog*\n• A post"


def test_a_long_list_ends_with_how_many_more_are_in_tin():
    companies = [{"name": f"Company {index}"} for index in range(15)]
    body = notifications_daily.message(
        label="Mon Dec 21",
        requests=0,
        accepted=[],
        people=[],
        companies=companies,
        blog=[],
        open_url="https://x.test",
    )
    lines = text_of(body).split("\n")
    assert len(lines) == 2 + notifications_daily.LISTED + 1
    assert lines[-1] == "• and 3 more in Tin"


# The passes, against real migrations.


async def daily(f, on: bool = True) -> None:
    await f.db.pool.execute(
        "UPDATE notification_channels SET daily_post = $2 WHERE project_id = $1",
        f.project.id,
        on,
    )


async def accept_on_friday(f, slack, *, index=1, name="Jane Doe"):
    cid = await campaign(f, "Hiring leads", [REQUEST, AFTER])
    person = await lead(f, index, fit=4, name=name, company="Acme", position="Head of TA")
    request = await accepted(f, person, index, campaign_id=cid, settled=FRIDAY_AFTERNOON)
    # Sent the same morning, inside Monday's window.
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET sent_at = $2 WHERE id = $1",
        request,
        FRIDAY_AFTERNOON - timedelta(hours=3),
    )
    await campaigns_run(f, MONDAY + timedelta(hours=3))
    return person, request


@pytest.mark.asyncio
async def test_off_by_default_nothing_changes(collection_db):
    f = await fixture(collection_db)
    await channel(f)
    slack = Slack(f.db)
    await accept_on_friday(f, slack)
    run = runtime(f, slack)

    assert await notifications_daily.post_daily(run, settings(), now=MONDAY) == 0
    assert slack.posts == []
    # Each accept still gets its own post.
    posted = await linkedin_accepts.post_accepted(
        run, settings(), now=FRIDAY_AFTERNOON + timedelta(minutes=5), profiles=Profiles()
    )
    assert posted == 1


@pytest.mark.asyncio
async def test_one_post_lists_the_window_once_and_the_accept_gets_none_of_its_own(collection_db):
    f = await fixture(collection_db)
    await channel(f)
    await daily(f)
    slack = Slack(f.db)
    person, _ = await accept_on_friday(f, slack)
    await f.db.pool.execute(
        """INSERT INTO daily_post_items (project_id, item_key, kind, title, url, created_at)
           VALUES ($1, 'blog:one', 'blog', 'Hiring in 2027', 'https://acme.test/blog/hiring', $2),
                  ($1, 'blog:old', 'blog', 'Last week', NULL, $3)""",
        f.project.id,
        FRIDAY_AFTERNOON,
        FRIDAY_AFTERNOON - timedelta(days=3),
    )
    run = runtime(f, slack)

    # The accept is not posted on its own, on Friday or later.
    assert (
        await linkedin_accepts.post_accepted(
            run, settings(), now=FRIDAY_AFTERNOON + timedelta(minutes=5), profiles=Profiles()
        )
        == 0
    )
    # Nothing before nine on Monday.
    early = MONDAY - timedelta(hours=1)
    assert await notifications_daily.post_daily(run, settings(), now=early) == 0
    assert (
        await notifications_daily.post_daily(run, settings(), now=MONDAY, profiles=Profiles()) == 1
    )
    (post,) = slack.posts
    assert post["channel"] == CHANNEL and post["project"] == POSTER
    assert post["text"] == "Fri Dec 18 to Sun Dec 20: 1 request sent, 1 accepted"
    (body,) = slack.bodies
    lines = text_of(body).split("\n")
    assert lines[:3] == [
        "*Fri Dec 18 to Sun Dec 20: 1 request sent, 1 accepted*",
        "*Accepted*",
        "• Jake: <https://www.linkedin.com/in/person-1|Jane Doe> (Acme)",
    ]
    # Tin's message waits for Tuesday, one working day past this post, and the line says so
    # in the accepted post's own words.
    assert lines[3] == (
        "• Jane: ✉️ Tin sends the campaign's message tomorrow. "
        "To write it yourself, hand them over in Tin first"
    )
    assert lines[4:] == [
        "*Live on the blog*",
        "• <https://acme.test/blog/hiring|Hiring in 2027>",
    ]
    assert buttons(body) == [("Open in Tin", f"https://app.tin.test/leads?project={f.project.id}")]
    async with f.db.pool.acquire() as conn:
        in_campaign = await campaigns.of_lead(conn, f.project.id, person)
    assert in_campaign["daily_zone"] == "UTC"

    # Once, however often the loop passes that day.
    assert (
        await notifications_daily.post_daily(
            run, settings(), now=MONDAY + timedelta(hours=2), profiles=Profiles()
        )
        == 0
    )
    assert len(slack.posts) == 1


@pytest.mark.asyncio
async def test_a_window_with_nothing_in_it_posts_nothing(collection_db):
    f = await fixture(collection_db)
    await channel(f)
    await daily(f)
    slack = Slack(f.db)
    assert await notifications_daily.post_daily(runtime(f, slack), settings(), now=MONDAY) == 0
    assert slack.posts == []
    assert not await f.db.pool.fetchval(
        "SELECT 1 FROM rb2b_slack_posts WHERE project_id = $1", f.project.id
    )


@pytest.mark.asyncio
async def test_turning_it_on_or_off_never_says_an_accept_twice(collection_db):
    f = await fixture(collection_db)
    await channel(f)
    slack = Slack(f.db)
    await accept_on_friday(f, slack)
    run = runtime(f, slack)
    soon = FRIDAY_AFTERNOON + timedelta(minutes=5)

    # Posted on its own while the daily post was off; turned on later that day.
    assert await linkedin_accepts.post_accepted(run, settings(), now=soon, profiles=Profiles())
    await daily(f)
    assert (
        await notifications_daily.post_daily(run, settings(), now=MONDAY, profiles=Profiles()) == 1
    )
    assert "*Accepted*" not in text_of(slack.bodies[-1])
    assert slack.posts[-1]["text"] == "Fri Dec 18 to Sun Dec 20: 1 request sent, 0 accepted"

    # A second accept the daily post lists; then the daily post is turned off within the day.
    person = await lead(f, 2, name="Ali Kaya", company="Bolt")
    await accepted(f, person, 2, settled=at(12, 21, 20))
    tuesday = at(12, 22, 9, 30)
    assert (
        await notifications_daily.post_daily(run, settings(), now=tuesday, profiles=Profiles()) == 1
    )
    assert "Ali Kaya" in text_of(slack.bodies[-1])
    await daily(f, False)
    posts = len(slack.posts)
    assert (
        await linkedin_accepts.post_accepted(
            run, settings(), now=tuesday + timedelta(minutes=30), profiles=Profiles()
        )
        == 0
    )
    assert len(slack.posts) == posts


@pytest.mark.asyncio
async def test_the_evening_digest_stops_while_the_daily_post_is_on(collection_db, monkeypatch):
    f = await fixture(collection_db)
    await channel(f)
    await f.db.pool.execute(
        """INSERT INTO rb2b_hooks
               (project_id, token_hash, token_ciphertext, created_by, slack_channel_id)
           VALUES ($1, $2, $3, 'user_1', $4)
           ON CONFLICT (project_id) DO UPDATE SET slack_channel_id = EXCLUDED.slack_channel_id""",
        f.project.id,
        uuid4().hex * 2,
        b"sealed",
        "C0CLIENT",
    )
    seen: list = []

    async def people(conn, project_id, start, end):
        seen.append(project_id)
        return []

    monkeypatch.setattr(rb2b_slack, "digest_people", people)
    run = runtime(f, Slack(f.db))
    evening = at(12, 21, 18, 30)
    await rb2b_slack.post_digests(run, settings(), now=evening)
    assert seen == [f.project.id]
    await daily(f)
    await rb2b_slack.post_digests(run, settings(), now=evening)
    assert seen == [f.project.id]


@pytest.mark.asyncio
async def test_a_merged_blog_post_is_kept_for_the_daily_post_and_an_open_one_is_not(
    collection_db, monkeypatch
):
    f = await fixture(collection_db)
    await channel(f)
    merged, waiting = uuid4(), uuid4()

    async def merge_result(database, run_id):
        return {"status": "merged"} if run_id == merged else {"status": "left_open"}

    monkeypatch.setattr(blog_publish, "merge_result", merge_result)
    result = {
        "summary": "Hiring in 2027",
        "message": "Post: https://acme.test/blog/hiring",
        "external_url": "https://github.com/acme/site/pull/7",
    }
    hold = notifications_daily.hold_blog_post

    # Without a daily post the note goes out as before.
    assert not await hold(f.db, run_id=merged, project_id=f.project.id, result=result, manifest={})
    await daily(f)
    assert not await hold(f.db, run_id=waiting, project_id=f.project.id, result=result, manifest={})
    for _ in range(2):
        assert await hold(
            f.db,
            run_id=merged,
            project_id=f.project.id,
            result=result,
            manifest={"title": "Hiring in 2027, by the numbers"},
        )
    rows = await f.db.pool.fetch(
        "SELECT item_key, kind, title, url FROM daily_post_items WHERE project_id = $1",
        f.project.id,
    )
    assert [dict(row) for row in rows] == [
        {
            "item_key": f"blog:{merged}",
            "kind": "blog",
            "title": "Hiring in 2027, by the numbers",
            "url": "https://acme.test/blog/hiring",
        }
    ]
