"""Ops alerts: the checks on Tin's own parts, and the watcher itself (ops_watch.py)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from disposable_db import migrated_database
from intel_fixtures import project
from test_connection_collection import ACTOR, TOKEN, USER
from test_connection_collection_lifecycle import choice, config, new_run, prepared

from tin_lite import connection_collection_cloud, ops_watch, x_web
from tin_lite.connection_collection import CollectionError
from tin_lite.connection_collection_connection import keepalive_sessions, purge_sessions
from tin_lite.connection_collection_store import document, token_hash
from tin_lite.settings import Settings

CHANNEL = "C0OPS0001"
NOW = datetime(2026, 12, 11, 14, 0, tzinfo=UTC)


@pytest.fixture
async def db():
    async with migrated_database(max_size=5) as database:
        yield database


class Slack:
    def __init__(self):
        self.posts = []
        self.edits = []

    async def post(self, project_id, *, channel_id, text, blocks):
        self.posts.append((project_id, channel_id, text, blocks))
        return f"1765000000.{len(self.posts):06d}"

    async def update(self, project_id, *, channel_id, ts, text, blocks):
        self.edits.append((ts, text, blocks))


async def nothing(db, settings):
    return []


def watcher(*checks, probe=nothing, **extra):
    return ops_watch.Watcher(probe=probe, checks=checks, **extra)


async def state(db):
    return {
        row["key"]: row["state"]
        for row in await db.pool.fetch("SELECT key, state FROM ops_issues ORDER BY number")
    }


def settings(host, **extra):
    return SimpleNamespace(intel_host_project_id=host, ops_slack_channel=CHANNEL, **extra)


# Before the digest's hour, so a pass posts issues alone.
EARLY = datetime(2026, 12, 11, 1, 0, tzinfo=UTC)


class Reader:
    def __init__(self, error=None):
        self.error = error
        self.calls = 0

    async def account(self, *, fresh=False):
        assert fresh, "the probe reads the session afresh every time"
        self.calls += 1
        if self.error:
            raise self.error
        return {"id": "1", "username": "tin"}


async def test_a_dead_x_session_is_one_message_until_it_works_again(db, monkeypatch):
    host = await project(db)
    broken = Reader(x_web.XWebError("changed", "X didn't say which account the reader session is"))
    held = Reader(x_web.XWebError("session", "X wants the account verified", verify=True))
    limited = Reader(x_web.XWebError("rate_limited", "slow down"))
    slack, conf, watch = Slack(), settings(host), watcher(probe=ops_watch.x_reader)

    async def sweep(reader, now):
        monkeypatch.setattr(x_web, "reader", lambda s: reader)
        return await watch.sweep(db, slack, conf, now=now)

    assert list((await sweep(broken, EARLY)).values()) == ["sent"]
    poster, channel, text, blocks = slack.posts[0]
    assert (poster, channel) == (host, CHANNEL) and text.startswith("X reader is down")
    assert "TIN_LITE_X_WEB_QUERY_IDS" in blocks[1]["elements"][0]["text"]
    assert "@" not in text and "<!" not in json.dumps(blocks)  # nobody is mentioned
    # The next day, broken another way: the same issue, its message edited.
    await sweep(held, EARLY + timedelta(days=1))
    assert len(slack.posts) == 1 and slack.edits[-1][1].startswith("X wants Tin's X account")
    # A rate limit says nothing either way, however long it lasts.
    for hours in (25, 26, 27):
        await sweep(limited, EARLY + timedelta(hours=hours))
    assert await state(db) == {"x_reader:account": "open"} and len(slack.edits) == 1
    # One good answer closes nothing; two do, and the message says so.
    await sweep(Reader(), EARLY + timedelta(hours=28))
    assert await state(db) == {"x_reader:account": "open"}
    await sweep(Reader(), EARLY + timedelta(hours=28, minutes=5))
    assert await state(db) == {"x_reader:account": "resolved"}
    assert slack.edits[-1][1].startswith("Fixed after 28 h: X wants Tin's X account")
    assert "To fix" not in json.dumps(slack.edits[-1][2])
    assert len(slack.posts) == 1


async def test_passing_reader_problems_are_not_alerts(db, monkeypatch):
    host = await project(db)
    for kind in ("rate_limited", "unavailable", "refused"):
        monkeypatch.setattr(x_web, "reader", lambda s, k=kind: Reader(x_web.XWebError(k, "x")))
        slack = Slack()
        watch = watcher(probe=ops_watch.x_reader)
        assert await watch.sweep(db, slack, settings(host), now=EARLY) == {}
        assert slack.posts == [] and await state(db) == {}


async def test_an_unset_reader_matters_only_when_lists_are_pinned(db, monkeypatch):
    host = await project(db)
    monkeypatch.setattr(x_web, "reader", lambda s: None)
    assert await ops_watch.x_reader(db, settings(host)) == []
    await db.pool.execute(
        "INSERT INTO intel_projects (project_id, x_list_id) VALUES ($1, '2125585220283900095')",
        host,
    )
    [problem] = await ops_watch.x_reader(db, settings(host))
    assert problem.key == "x_reader:account" and "1 client X Lists" in problem.detail


async def test_the_probe_asks_x_at_most_once_in_ten_minutes(db, monkeypatch):
    host = await project(db)
    reader = Reader(x_web.XWebError("session", "X ended the reader account's session"))
    monkeypatch.setattr(x_web, "reader", lambda s: reader)
    probe = ops_watch.XProbe()
    first = await probe(db, settings(host))
    second = await probe(db, settings(host))
    assert reader.calls == 1 and first == second and first[0].title == "X reader is down"


async def test_refused_slack_posts_are_open_until_one_goes_through(db):
    host = await project(db, "Claw Messenger")

    async def posted(key, status, *, hours):
        await db.pool.execute(
            """INSERT INTO intel_slack_posts
                   (id, project_id, post_key, channel_id, status, error_message, settled_at)
               VALUES ($1, $2, $3, 'C0AAA', $4, 'not_in_channel',
                       now() - make_interval(hours => $5))""",
            uuid4(),
            host,
            key,
            status,
            hours,
        )

    await posted("ops:issue:1", "failed", hours=1)
    assert await ops_watch.slack_refused(db, settings(host)) == []
    await posted("brief:a", "failed", hours=50)
    [refused] = await ops_watch.slack_refused(db, settings(host))
    assert refused.subject == "C0AAA" and "not_in_channel" in refused.detail
    assert not refused.opens  # two days old: no news, but nothing shows it was fixed
    await posted("brief:b", "failed", hours=2)
    [refused] = await ops_watch.slack_refused(db, settings(host))
    assert refused.opens
    await posted("brief:c", "sent", hours=1)
    assert await ops_watch.slack_refused(db, settings(host)) == []


async def test_a_stopped_seeding_is_reported(db):
    host = await project(db, "Claw Messenger")
    await db.pool.execute(
        """INSERT INTO intel_x_seeds
               (id, project_id, day, list_name, user_ids, added, status, reason)
           VALUES ($1, $2, '2026-12-11', 'Claw market', ARRAY['1','2','3'], 1, 'stopped',
                   'X rate limit')""",
        uuid4(),
        host,
    )
    [seed] = await ops_watch.x_seeds_stopped(db, settings(host))
    assert seed.title == "X List seeding for Claw Messenger stopped" and seed.event
    assert "1 of 3 accounts added" in seed.detail and "intel-x-seed" in seed.fix


async def test_a_broken_check_hides_nothing_and_becomes_an_issue(db):
    host = await project(db)
    crash = False

    async def flaky(db, settings):
        if crash:
            raise RuntimeError("boom")
        return [ops_watch.Problem("numbers", "a", "Numbers disagree", "d")]

    async def found(db, settings):
        return [ops_watch.Problem("slack_refused", "C1", "t", "d", "f")]

    slack, conf, watch = Slack(), settings(host), watcher(flaky, found)
    await watch.sweep(db, slack, conf, now=EARLY)
    crash = True
    await watch.sweep(db, slack, conf, now=EARLY + timedelta(minutes=5))
    assert "check_broken:flaky" not in await state(db)  # once can be a lost connection
    for minutes in (10, 15, 20):
        await watch.sweep(db, slack, conf, now=EARLY + timedelta(minutes=minutes))
    # What the crashed check had found stays open: nobody looked, so nobody knows.
    assert await state(db) == {
        "numbers:a": "open",
        "slack_refused:C1": "open",
        "check_broken:flaky": "open",
    }
    assert [post[2].split(":")[0] for post in slack.posts][-1].startswith("The alert check flaky")
    crash = False
    for minutes in (25, 30):
        await watch.sweep(db, slack, conf, now=EARLY + timedelta(minutes=minutes))
    assert (await state(db))["check_broken:flaky"] == "resolved"


async def test_a_background_loop_that_ends_or_hangs_is_an_issue():
    async def rests():
        while True:  # noqa: ASYNC110 - every loop has this shape
            await asyncio.sleep(60)

    async def hangs():
        while True:
            await asyncio.Event().wait()

    async def ends():
        raise ValueError("gone")

    tasks = [asyncio.create_task(loop(), name=loop.__name__) for loop in (rests, hangs, ends)]
    try:
        await asyncio.sleep(0.01)
        watch = watcher(loops=lambda: tasks)
        [ended] = watch.itself(NOW)
        assert ended.key == "loop_stopped:ends" and "ValueError" in ended.detail
        assert ended.urgent
        later = {p.subject for p in watch.itself(NOW + timedelta(hours=2))}
        assert later == {"hangs", "ends"}
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_nothing_is_posted_without_a_channel(db):
    host = await project(db)

    async def found(db, settings):
        return [ops_watch.Problem("slack_refused", "C1", "t", "d", "f")]

    slack = Slack()
    off = SimpleNamespace(intel_host_project_id=host, ops_slack_channel=None)
    assert await watcher(found).sweep(db, slack, off, now=NOW) == {}
    assert slack.posts == [] and await state(db) == {}
    await ops_watch.ops_watch_loop(SimpleNamespace(), off)  # returns at once when off


DROPS = "C0DROPS01"


async def configure(f, **values):
    await f.db.pool.execute(
        "UPDATE integration_connections SET configuration=configuration||$2::jsonb "
        "WHERE project_id=$1",
        f.project.id,
        json.dumps(values),
    )


async def member_with_linkedin(db):
    """A member on Example Co whose saved LinkedIn session works in the cloud."""
    f = await prepared(db)
    await db.pool.execute("UPDATE projects SET name='Example Co' WHERE id=$1", f.project.id)
    await configure(f, actor={**ACTOR, "name": "Avery Example"})
    return f


async def lost(f, *, minutes=30):
    """The saved session expires and the cleanup erases it, `minutes` ago."""
    await configure(f, session_expires_at=(datetime.now(UTC) - timedelta(minutes=1)).isoformat())
    await purge_sessions(f.db)
    assert document((await config(f))["configuration"])["session_state"] == "reconnect"
    at = datetime.now(UTC) - timedelta(minutes=minutes)
    await configure(f, session_lost_at=at.isoformat())
    return at


async def reconnected(f):
    """The member pairs Chrome again and it saves a new session."""
    grant = await f.store.grant(f.project.id, USER, choice())
    await f.store.pair(grant["grant"], token_hash(TOKEN + "2"), ACTOR)
    await f.connection.save_session(f.project.id, TOKEN + "2", f.upload)


async def queue(f, count, *, status="queued"):
    batch = uuid4()
    await f.db.pool.execute(
        "INSERT INTO linkedin_request_batches (id, project_id, member, status) "
        "VALUES ($1, $2, $3, 'approved')",
        batch,
        f.project.id,
        USER,
    )
    for _ in range(count):
        record = uuid4()
        await f.db.pool.execute(
            "INSERT INTO records (id, project_id, type, source) VALUES ($1, $2, 'person', 'test')",
            record,
            f.project.id,
        )
        await f.db.pool.execute(
            """INSERT INTO linkedin_requests (id, project_id, batch_id, record_id, member, target,
                   status, queued_at) VALUES ($1, $2, $3, $4, $5, $6, $7, now())""",
            uuid4(),
            f.project.id,
            batch,
            record,
            USER,
            f"ACoAAExample{uuid4().hex}",
            status,
        )


async def test_a_dropped_linkedin_says_who_since_when_and_what_waits(db):
    f = await member_with_linkedin(db)
    assert await ops_watch.linkedin_dropped(db, settings(f.project.id)) == []
    await queue(f, 2)
    await queue(f, 1, status="sent")
    at = await lost(f)
    [problem] = await ops_watch.linkedin_dropped(db, settings(f.project.id))
    assert problem.title == "LinkedIn dropped: Avery Example, Example Co"
    assert problem.detail == (
        f"Signed out of LinkedIn since {at:%b} {at.day}, {at:%H:%M} UTC. Reading and sending are "
        "paused. 2 connection requests are waiting."
    )
    assert problem.fix == "ask them to press Reconnect on the LinkedIn card in Integrations."
    posted = json.dumps([problem.title, problem.detail, problem.fix])
    assert "linkedin.com" not in posted and "@" not in posted and "li_at" not in posted

    # A send that met the lost session holds sending until the member resumes it.
    await db.pool.execute(
        "INSERT INTO linkedin_sending (project_id, member, enabled, paused_reason, paused_at) "
        "VALUES ($1, $2, true, 'session_expired', now())",
        f.project.id,
        USER,
    )
    [problem] = await ops_watch.linkedin_dropped(db, settings(f.project.id))
    assert "then Resume" in problem.fix


async def test_a_drop_is_one_issue_and_a_new_one_after_a_reconnect(db):
    f = await member_with_linkedin(db)
    slack, conf, watch = Slack(), settings(f.project.id), watcher(ops_watch.linkedin_dropped)

    async def sweep(now=EARLY):
        await watch.sweep(db, slack, conf, now=now)
        return len(slack.posts)

    await lost(f)
    assert await sweep() == 1
    # The row changes for other reasons, and the next day comes: still the same drop.
    await db.pool.execute("UPDATE integration_connections SET updated_at=now()")
    assert await sweep(EARLY + timedelta(days=1)) == 1
    await reconnected(f)
    for minutes in (5, 10):
        assert await sweep(EARLY + timedelta(days=1, minutes=minutes)) == 1
    assert slack.edits[-1][1].startswith("Fixed after 24 h: LinkedIn dropped")
    await lost(f, minutes=20)
    assert await sweep(EARLY + timedelta(days=1, hours=1)) == 2


@pytest.mark.parametrize("where", ["purge", "keepalive", "cloud"])
async def test_every_way_to_lose_a_session_keeps_the_first_time(db, where):
    f = await member_with_linkedin(db)
    job = await new_run(f)

    async def refused(*_, **__):
        raise CollectionError("session_expired")

    async def cloud():
        await connection_collection_cloud.step(
            f.store, SimpleNamespace(page=refused), f.cipher, job["run_id"]
        )

    if where == "purge":
        await configure(f, session_expires_at="2026-01-01T00:00:00+00:00")
        await purge_sessions(db)
    elif where == "cloud":
        await cloud()
    else:
        await db.pool.execute(
            "UPDATE connection_collection_jobs SET state='completed' WHERE run_id=$1",
            job["run_id"],
        )
        await configure(f, session_verified_at="2026-01-01T00:00:00+00:00")
        await keepalive_sessions(db, f.store.settings, f.cipher, verify=refused, delay=0)
    row = await config(f)
    saved = document(row["configuration"])
    assert row["credential_ciphertext"] is None and saved["session_state"] == "reconnect"
    assert "session_keepalive_attempted_at" not in saved
    at = datetime.fromisoformat(saved["session_lost_at"])
    assert timedelta(0) <= datetime.now(UTC) - at < timedelta(minutes=1)

    if where == "purge":
        # A run still holding the lost session marks it again: the drop keeps its time.
        await cloud()
        again = document((await config(f))["configuration"])
        assert again["session_lost_at"] == saved["session_lost_at"]
        # One lost before Tin kept the time gets none, so it isn't posted as new.
        await db.pool.execute(
            "UPDATE integration_connections SET configuration=configuration-'session_lost_at'"
        )
        await db.pool.execute(
            "UPDATE connection_collection_jobs SET state='cloud_ready' WHERE run_id=$1",
            job["run_id"],
        )
        await cloud()
        assert "session_lost_at" not in document((await config(f))["configuration"])


@pytest.mark.parametrize(
    "case", ["before", "just_now", "local_only", "left", "disconnected", "revoked"]
)
async def test_what_is_not_a_drop_to_tell_the_team_about(db, case):
    f = await member_with_linkedin(db)
    await lost(f, minutes=2 if case == "just_now" else 30)
    if case == "before":  # lost before Tin kept the time: a deploy posts none of them
        await db.pool.execute(
            "UPDATE integration_connections SET configuration=configuration-'session_lost_at'"
        )
    elif case == "local_only":
        await f.connection.preferences(f.project.id, USER, choice("local_only"))
    elif case == "left":
        await db.pool.execute("DELETE FROM project_memberships WHERE project_id=$1", f.project.id)
    elif case == "disconnected":
        await db.pool.execute("UPDATE connection_collection_jobs SET lease_device_id=NULL")
        await db.pool.execute("DELETE FROM integration_connections")
    elif case == "revoked":
        await db.pool.execute("UPDATE connection_extension_devices SET revoked_at=now()")
    assert await ops_watch.linkedin_dropped(db, settings(f.project.id)) == []


async def test_a_session_erased_because_the_member_left_is_not_a_drop(db):
    f = await member_with_linkedin(db)
    await db.pool.execute("DELETE FROM project_memberships WHERE project_id=$1", f.project.id)
    await purge_sessions(db)
    # An hour later, past the wait for Chrome to save it again.
    await configure(f, session_lost_at=(datetime.now(UTC) - timedelta(hours=1)).isoformat())
    assert document((await config(f))["configuration"])["session_state"] == "reconnect"
    assert await ops_watch.linkedin_dropped(db, settings(f.project.id)) == []


async def paired_without_a_session(db, *, minutes=30):
    """The member pairs again and Chrome never saves the new session, `minutes` ago."""
    f = await member_with_linkedin(db)
    grant = await f.store.grant(f.project.id, USER, choice())
    await f.store.pair(grant["grant"], token_hash(TOKEN + "2"), {**ACTOR, "name": "Avery Example"})
    return f, await confirmed(f, minutes=minutes)


async def confirmed(f, *, minutes):
    at = datetime.now(UTC) - timedelta(minutes=minutes)
    permission = document((await config(f))["configuration"])["collection_permission"]
    await configure(f, collection_permission={**permission, "confirmed_at": at.isoformat()})
    return at


async def test_a_setup_that_never_got_a_session_is_told_once(db):
    f, at = await paired_without_a_session(db)
    assert "session_state" not in document((await config(f))["configuration"])
    [problem] = await ops_watch.linkedin_dropped(db, settings(f.project.id))
    assert problem.title == "LinkedIn setup didn't finish: Avery Example, Example Co"
    assert problem.detail.startswith(f"Connected {at:%b} {at.day}, {at:%H:%M} UTC, but Tin has no")
    assert "Finish setup" in problem.fix

    slack, conf, watch = Slack(), settings(f.project.id), watcher(ops_watch.linkedin_dropped)

    async def sweep(minutes=0):
        await watch.sweep(db, slack, conf, now=EARLY + timedelta(minutes=minutes))
        return list((await state(db)).values())

    assert await sweep() == ["open"]
    # They try again and it still doesn't work: the team already knows.
    grant = await f.store.grant(f.project.id, USER, choice())
    await f.store.pair(grant["grant"], token_hash(TOKEN + "3"), {**ACTOR, "name": "Avery Example"})
    await confirmed(f, minutes=20)
    assert await sweep(5) == ["open"] and len(slack.posts) == 1
    await f.connection.save_session(f.project.id, TOKEN + "3", f.upload)
    assert await sweep(10) == ["open"] and await sweep(15) == ["resolved"]


async def test_an_old_drop_opens_nothing_but_keeps_its_issue_open(db):
    f = await member_with_linkedin(db)
    await lost(f, minutes=25 * 60)
    [problem] = await ops_watch.linkedin_dropped(db, settings(f.project.id))
    assert not problem.opens


@pytest.mark.parametrize("case", ["just_now", "local_only", "left", "revoked"])
async def test_what_is_not_an_unfinished_setup_to_tell_the_team_about(db, case):
    f, _ = await paired_without_a_session(db, minutes=2 if case == "just_now" else 30)
    if case == "local_only":
        await f.connection.preferences(
            f.project.id,
            USER,
            {**choice("local_only"), "actor": {**ACTOR, "name": "Avery Example"}},
        )
        await confirmed(f, minutes=30)
    elif case == "left":
        await db.pool.execute("DELETE FROM project_memberships WHERE project_id=$1", f.project.id)
    elif case == "revoked":
        await db.pool.execute("UPDATE connection_extension_devices SET revoked_at=now()")
    assert await ops_watch.linkedin_dropped(db, settings(f.project.id)) == []


async def test_drops_can_have_their_own_channel(db):
    alias = Settings.model_fields["linkedin_drops_slack_channel"].alias
    assert alias == "TIN_LITE_LINKEDIN_DROPS_SLACK_CHANNEL"
    host = await project(db)

    async def found(db, settings):
        return [
            ops_watch.Problem("linkedin_dropped", "a", "t", "d"),
            ops_watch.Problem("numbers", "b", "t", "d"),
        ]

    async def channels(**extra):
        await db.pool.execute("DELETE FROM ops_issues")
        slack = Slack()
        conf = SimpleNamespace(**{**vars(settings(host)), **extra})
        await watcher(found).sweep(db, slack, conf, now=EARLY)
        return [post[1] for post in slack.posts]

    assert await channels(linkedin_drops_slack_channel=DROPS) == [DROPS, CHANNEL]
    assert await channels(linkedin_drops_slack_channel=None) == [CHANNEL, CHANNEL]
    # The ops channel turns alerts on; this one only moves a post.
    assert await channels(linkedin_drops_slack_channel=DROPS, ops_slack_channel=None) == []
