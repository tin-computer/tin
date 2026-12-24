"""Ops alerts: operator-only failures reach Tin's Slack once a day (ops_watch.py)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from disposable_db import migrated_database
from intel_fixtures import project, run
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

    async def post(self, project_id, *, channel_id, text, blocks):
        self.posts.append((project_id, channel_id, text, blocks))
        return f"1765000000.{len(self.posts):06d}"


def settings(host, **extra):
    return SimpleNamespace(intel_host_project_id=host, ops_slack_channel=CHANNEL, **extra)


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


async def test_the_probe_asks_x_at_most_once_in_ten_minutes(db, monkeypatch):
    host = await project(db)
    reader = Reader(x_web.XWebError("session", "X ended the reader account's session"))
    monkeypatch.setattr(x_web, "reader", lambda s: reader)
    probe = ops_watch.XProbe()
    first = await probe(db, settings(host))
    second = await probe(db, settings(host))
    assert reader.calls == 1 and first == second and first[0].subject == "session"


async def test_an_account_x_holds_for_a_check_says_to_verify_it(db, monkeypatch):
    host = await project(db)
    held = x_web.XWebError(
        "session", "X wants the reader account verified before it serves it", verify=True
    )
    monkeypatch.setattr(x_web, "reader", lambda s: Reader(held))
    slack = Slack()
    outcomes = await ops_watch.sweep(db, slack, settings(host), checks=no_checks(), now=NOW)
    assert outcomes == {"ops:x_reader:verify:2026-12-11": "sent"}
    _, _, text, blocks = slack.posts[0]
    assert text.startswith("X wants Tin's X account verified")
    fix = blocks[1]["elements"][0]["text"]
    assert "pass X's check" in fix and "no deploy" in fix


async def test_the_reader_coming_back_is_posted_and_a_later_break_is_new(db, monkeypatch):
    host = await project(db)
    conf = settings(host)
    slack = Slack()
    broken = Reader(x_web.XWebError("session", "X ended the reader account's session"))
    fine = Reader()

    async def sweep(reader, now=NOW):
        monkeypatch.setattr(x_web, "reader", lambda s: reader)
        return await ops_watch.sweep(db, slack, conf, checks=no_checks(), now=now)

    assert await sweep(fine) == {}  # nothing broke, nothing to say
    assert await sweep(broken) == {"ops:x_reader:session:2026-12-11": "sent"}
    assert await sweep(broken) == {"ops:x_reader:session:2026-12-11": "already"}
    assert await sweep(fine) == {"ops:x_reader_ok:session:2026-12-11": "sent"}
    assert await sweep(fine) == {}
    assert slack.posts[-1][2].startswith("X reader is back")
    assert len(slack.posts[-1][3]) == 1  # no "To fix" line on good news

    # X holds the account again the same afternoon: a new alert, then a new all-clear.
    assert await sweep(broken) == {"ops:x_reader:session:2026-12-11.2": "sent"}
    assert await sweep(broken) == {"ops:x_reader:session:2026-12-11.2": "already"}
    assert await sweep(fine) == {"ops:x_reader_ok:session:2026-12-11.2": "sent"}

    # A break that lasts past midnight is posted again on the new day, and cleared once.
    assert await sweep(broken) == {"ops:x_reader:session:2026-12-11.3": "sent"}
    next_day = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
    assert await sweep(broken, next_day) == {"ops:x_reader:session:2026-12-12": "sent"}
    assert await sweep(fine, next_day) == {"ops:x_reader_ok:session:2026-12-12": "sent"}
    assert await sweep(fine, next_day) == {}
    assert len(slack.posts) == 7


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
    posted = json.dumps(ops_watch.message(problem))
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


async def test_a_drop_is_posted_once_and_again_only_after_a_reconnect(db, monkeypatch):
    f = await member_with_linkedin(db)
    monkeypatch.setattr(x_web, "reader", lambda s: Reader())
    slack = Slack()
    conf = settings(f.project.id)

    async def sweep(now=NOW):
        outcomes = await ops_watch.sweep(
            db, slack, conf, checks=(ops_watch.linkedin_dropped,), now=now
        )
        return list(outcomes.values())

    await lost(f)
    assert await sweep() == ["sent"]
    # The row changes for other reasons, and the next day comes: still the same drop.
    await db.pool.execute("UPDATE integration_connections SET updated_at=now()")
    assert await sweep(NOW + timedelta(days=1)) == ["already"]
    await reconnected(f)
    assert await sweep() == []
    await lost(f, minutes=20)
    assert await sweep() == ["sent"]
    assert await sweep() == ["already"]
    assert len(slack.posts) == 2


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
    "case", ["before", "old", "just_now", "local_only", "left", "disconnected", "revoked"]
)
async def test_what_is_not_a_drop_to_tell_the_team_about(db, case):
    f = await member_with_linkedin(db)
    await lost(f, minutes={"old": 25 * 60, "just_now": 2}.get(case, 30))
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


async def test_a_setup_that_never_got_a_session_is_told_once_a_day(db, monkeypatch):
    f, at = await paired_without_a_session(db)
    assert "session_state" not in document((await config(f))["configuration"])
    [problem] = await ops_watch.linkedin_dropped(db, settings(f.project.id))
    assert problem.title == "LinkedIn setup didn't finish: Avery Example, Example Co"
    assert problem.detail.startswith(f"Connected {at:%b} {at.day}, {at:%H:%M} UTC, but Tin has no")
    assert "Finish setup" in problem.fix

    monkeypatch.setattr(x_web, "reader", lambda s: Reader())
    slack, conf = Slack(), settings(f.project.id)

    async def sweep():
        outcomes = await ops_watch.sweep(
            db, slack, conf, checks=(ops_watch.linkedin_dropped,), now=NOW
        )
        return list(outcomes.values())

    assert await sweep() == ["sent"]
    # They try again and it still doesn't work: the team already knows.
    grant = await f.store.grant(f.project.id, USER, choice())
    await f.store.pair(grant["grant"], token_hash(TOKEN + "3"), {**ACTOR, "name": "Avery Example"})
    # Kept on the first try's day, so the test holds just after midnight too.
    permission = document((await config(f))["configuration"])["collection_permission"]
    await configure(f, collection_permission={**permission, "confirmed_at": at.isoformat()})
    assert await sweep() == ["already"]
    await f.connection.save_session(f.project.id, TOKEN + "3", f.upload)
    assert await sweep() == []


@pytest.mark.parametrize("case", ["just_now", "old", "local_only", "left", "revoked"])
async def test_what_is_not_an_unfinished_setup_to_tell_the_team_about(db, case):
    f, _ = await paired_without_a_session(db, minutes={"just_now": 2, "old": 25 * 60}.get(case, 30))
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
    drop = ops_watch.Problem("linkedin_dropped", "a", "t", "d", day="2026-12-11")
    other = ops_watch.Problem("run_internal", "b", "t", "d")

    async def channels(**extra):
        slack = Slack()
        conf = SimpleNamespace(**{**vars(settings(host)), **extra})
        await ops_watch.report(db, slack, conf, [drop, other], day="2026-12-11")
        return [post[1] for post in slack.posts]

    assert await channels(linkedin_drops_slack_channel=DROPS) == [DROPS, CHANNEL]
    assert await channels(linkedin_drops_slack_channel=None) == [CHANNEL]  # b went out above
    # The ops channel turns alerts on; this one only moves a post.
    assert await channels(linkedin_drops_slack_channel=DROPS, ops_slack_channel=None) == []
