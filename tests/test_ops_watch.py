"""Ops alerts: operator-only failures reach Tin's Slack once a day (ops_watch.py)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from disposable_db import migrated_database
from intel_fixtures import project, run

from tin_lite import ops_watch, x_web

CHANNEL = "C0OPS0001"
NOW = datetime(2026, 12, 11, 14, 0, tzinfo=UTC)


@pytest.fixture
async def db():
    async with migrated_database(max_size=5) as database:
        yield database


class Slack:
    def __init__(self):
        self.posts = []

    async def post(self, project_id, *, channel_id, text, blocks):
        self.posts.append((project_id, channel_id, text, blocks))
        return f"1765000000.{len(self.posts):06d}"


def settings(host, **extra):
    return SimpleNamespace(intel_host_project_id=host, ops_slack_channel=CHANNEL, **extra)


class Reader:
    def __init__(self, error=None):
        self.error = error
        self.calls = 0

    async def account(self):
        self.calls += 1
        if self.error:
            raise self.error
        return {"id": "1", "username": "tin"}


def no_checks():
    return ()


async def test_a_dead_x_session_is_posted_once_a_day(db, monkeypatch):
    host = await project(db)
    reader = Reader(x_web.XWebError("changed", "X didn't say which account the reader session is"))
    monkeypatch.setattr(x_web, "reader", lambda s: reader)
    slack = Slack()
    conf = settings(host)

    first = await ops_watch.sweep(db, slack, conf, checks=no_checks(), now=NOW)
    again = await ops_watch.sweep(db, slack, conf, checks=no_checks(), now=NOW)

    assert list(first.values()) == ["sent"] and list(again.values()) == ["already"]
    assert len(slack.posts) == 1
    poster, channel, text, blocks = slack.posts[0]
    assert (poster, channel) == (host, CHANNEL)
    assert text.startswith("X reader is down")
    assert "TIN_LITE_X_WEB_QUERY_IDS" in blocks[1]["elements"][0]["text"]
    next_day = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
    assert list(
        (await ops_watch.sweep(db, slack, conf, checks=no_checks(), now=next_day)).values()
    ) == ["sent"]


async def test_passing_reader_problems_are_not_alerts(db, monkeypatch):
    host = await project(db)
    for kind in ("rate_limited", "unavailable", "refused"):
        monkeypatch.setattr(x_web, "reader", lambda s, k=kind: Reader(x_web.XWebError(k, "x")))
        assert await ops_watch.sweep(db, Slack(), settings(host), checks=no_checks(), now=NOW) == {}
    monkeypatch.setattr(x_web, "reader", lambda s: Reader())
    assert await ops_watch.sweep(db, Slack(), settings(host), checks=no_checks(), now=NOW) == {}


async def test_an_unset_reader_matters_only_when_lists_are_pinned(db, monkeypatch):
    host = await project(db)
    monkeypatch.setattr(x_web, "reader", lambda s: None)
    assert await ops_watch.x_reader(db, settings(host)) == []
    await db.pool.execute(
        "INSERT INTO intel_projects (project_id, x_list_id) VALUES ($1, '2125585220283900095')",
        host,
    )
    [problem] = await ops_watch.x_reader(db, settings(host))
    assert problem.subject == "unset" and "1 client X Lists" in problem.detail


async def test_the_probe_asks_x_at_most_once_an_hour(db, monkeypatch):
    host = await project(db)
    reader = Reader(x_web.XWebError("session", "X ended the reader account's session"))
    monkeypatch.setattr(x_web, "reader", lambda s: reader)
    probe = ops_watch.XProbe()
    first = await probe(db, settings(host))
    second = await probe(db, settings(host))
    assert reader.calls == 1 and first == second and first[0].subject == "session"


async def test_runs_that_failed_on_tins_side_are_grouped_by_workflow(db, monkeypatch):
    host = await project(db)
    for kind, detail in (
        ("internal", "KeyError: 'brief'"),
        ("internal", "older"),
        ("needs_you", "x"),
    ):
        run_id = await run(db, host, "intel.daily", status="running")
        await db.project_failure(
            run_id=run_id, error_message="Tin hit a problem", error_kind=kind, error_detail=detail
        )
    [problem] = await ops_watch.runs_failed_internally(db, settings(host))
    assert problem.subject == "intel.daily"
    assert problem.title == "intel.daily: 2 runs failed on Tin's side"


async def test_refused_slack_posts_and_stopped_seedings_are_reported(db):
    host = await project(db, "Claw Messenger")
    await db.pool.execute(
        """INSERT INTO intel_slack_posts
               (id, post_key, channel_id, status, error_message, settled_at)
           VALUES ($1, 'brief:a', 'C0AAA', 'failed', 'not_in_channel', now()),
                  ($2, 'ops:x_reader:session:2026-12-11', 'C0AAA', 'failed', 'x', now())""",
        uuid4(),
        uuid4(),
    )
    [refused] = await ops_watch.slack_refused(db, settings(host))
    assert refused.subject == "C0AAA" and "1 of Tin's posts" in refused.title
    await db.pool.execute(
        """INSERT INTO intel_x_seeds
               (id, project_id, day, list_name, user_ids, added, status, reason)
           VALUES ($1, $2, '2026-12-11', 'Claw market', ARRAY['1','2','3'], 1, 'stopped',
                   'X rate limit')""",
        uuid4(),
        host,
    )
    [seed] = await ops_watch.x_seeds_stopped(db, settings(host))
    assert seed.title == "X List seeding for Claw Messenger stopped"
    assert "1 of 3 accounts added" in seed.detail and "intel-x-seed" in seed.fix


async def test_one_broken_check_never_hides_the_others(db, monkeypatch):
    host = await project(db)
    monkeypatch.setattr(x_web, "reader", lambda s: Reader())

    async def broken(db, settings):
        raise RuntimeError("boom")

    async def found(db, settings):
        return [ops_watch.Problem("run_internal", "intel.daily", "t", "d", "f")]

    outcomes = await ops_watch.sweep(db, Slack(), settings(host), checks=(broken, found), now=NOW)
    assert outcomes == {"ops:run_internal:intel.daily:2026-12-11": "sent"}


async def test_nothing_is_posted_without_a_channel(db, monkeypatch):
    host = await project(db)
    monkeypatch.setattr(x_web, "reader", lambda s: Reader(x_web.XWebError("session", "x")))
    slack = Slack()
    off = SimpleNamespace(intel_host_project_id=host, ops_slack_channel=None)
    assert await ops_watch.sweep(db, slack, off, checks=no_checks(), now=NOW) == {}
    assert slack.posts == []
    await ops_watch.ops_watch_loop(SimpleNamespace(), off)  # returns at once when off
