"""The ops channel hears when LinkedIn limits or warns a member's account, or Tin slows their
campaigns down: once each. Real migrations and SQL in a disposable database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_linkedin_accepts import settings as ops_settings
from test_linkedin_campaign import sending_on
from test_linkedin_engagers import fixture
from test_linkedin_messages_flow import MessageCloud, messages_run
from test_linkedin_messages_flow import sender as messages_sender

from tin_lite import campaign_run as cr
from tin_lite import linkedin_requests as requests
from tin_lite import ops_watch

pytestmark = pytest.mark.asyncio


async def slowed(f):
    return await ops_watch.sending_slowed(f.db, ops_settings())


async def target(conn, f, value, cap, why="a full week"):
    await cr.keep_target(
        conn, f.project.id, USER, value, why, "code", {"weekly_cap": cap, "target": None}
    )


async def test_linkedin_s_weekly_limit_and_warnings_are_posted(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    until = datetime.now(UTC) + requests.LIMIT_HOLD
    async with f.db.pool.acquire() as conn:
        await requests.pause(conn, USER, "limit", until=until)
    [limit] = await slowed(f)
    assert limit.title.startswith("LinkedIn's weekly limit stopped connection requests from ")
    assert f"wait until {until:%b} {until.day}" in limit.detail and "half pace" in limit.detail
    async with f.db.pool.acquire() as conn:
        await requests.resume(conn, f.project.id, USER)
        await requests.pause(conn, USER, "challenge")
        # A signed-out session is the member's to reconnect, not LinkedIn slowing anything.
        await requests.pause(conn, USER, "session_expired")
    limit, warning = await slowed(f)
    assert limit.detail.startswith("Sending has been resumed")
    assert "verify their account" in warning.title and "Resume" in warning.fix


async def test_refusals_say_what_linkedin_answered(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    async with f.db.pool.acquire() as conn:
        await requests.pause(conn, USER, "refused", answer="HTTP 400 CANT_RESEND_YET")
    [warning] = await slowed(f)
    assert "keeps refusing requests" in warning.title
    assert warning.detail.endswith("LinkedIn answered HTTP 400 CANT_RESEND_YET.")


async def test_an_event_is_told_of_once_and_is_no_news_a_day_later(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    async with f.db.pool.acquire() as conn:
        await requests.pause(conn, USER, "limit", until=datetime.now(UTC) + timedelta(days=7))
    [one] = await slowed(f)
    assert one.event
    # A day later it is no longer news.
    await f.db.pool.execute("UPDATE linkedin_sending_events SET at = now() - interval '25 hours'")
    assert await slowed(f) == []


async def test_a_slower_week_is_posted_and_a_steady_one_is_not(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    async with f.db.pool.acquire() as conn:
        await target(conn, f, 60, 60)
        assert await slowed(f) == []
        # More people than before, but half of the new cap: slower than the member asked for.
        await target(conn, f, 70, 140, "10% of last month's requests were accepted")
        [slower] = await slowed(f)
        assert "ask 70 people this week; the weekly cap is 140" in slower.detail
        assert "10% of last month" in slower.detail
        # The same pace again, then a full one: nothing new.
        await target(conn, f, 70, 140)
        await target(conn, f, 140, 140)
    assert await slowed(f) == [slower]


async def test_linkedin_s_limit_on_messages_is_posted(collection_db):
    f = await fixture(collection_db)
    run_id = await messages_run(f, ["linkedin.com/in/someone"])
    await messages_sender(f, MessageCloud(f.db)).prepare(run_id)
    assert await slowed(f) == []
    await f.db.pool.execute("UPDATE linkedin_messages SET status = 'limit', settled_at = now()")
    [limit] = await slowed(f)
    assert limit.title.startswith("LinkedIn's limit stopped messages from ")
    assert limit.detail == "They wait 12 hours, then go on."


async def test_the_check_runs_with_the_others():
    assert ops_watch.sending_slowed in ops_watch.CHECKS
