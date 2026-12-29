"""Someone accepts a connection request: one post in the client's notifications channel that
says why they were asked (the campaign) and what Tin does next, edited as that changes.

Real migrations and SQL in a disposable database; Slack is synthetic.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_leads import lead
from test_linkedin_campaign import member
from test_linkedin_engagers import engagers_run, fixture
from test_rb2b_slack import POSTER, Slack, buttons, text_of

from tin_lite import campaigns, linkedin_accepts, ops_watch
from tin_lite import linkedin_requests as requests
from tin_lite import people_records as records
from tin_lite.integrations import IntegrationDeliveryRefusedError

pytestmark = pytest.mark.asyncio

CHANNEL = "C0CNOTIFY"
REQUEST = {"kind": "connection_request", "body": ""}
AFTER = {"kind": "message_after_accept", "delay_days": 2, "body": "Thanks {first_name}."}


class Profiles:
    async def member_profile(self, member):
        return {"display_name": "Jake Smith"}


def settings():
    return SimpleNamespace(
        app_url="https://app.tin.test", switchboard_public_url="x", rb2b_slack_project_id=POSTER
    )


def runtime(f, slack):
    return SimpleNamespace(database=f.db, integrations=SimpleNamespace(slack=slack))


async def channel(f):
    await f.db.pool.execute(
        "INSERT INTO notification_channels (project_id, channel_id, channel_name) "
        "VALUES ($1, $2, 'tin-acme-notifications')",
        f.project.id,
        CHANNEL,
    )


async def campaign(f, name, steps) -> UUID:
    async with f.db.pool.acquire() as conn:
        cid = await campaigns.create(conn, f.project.id, name=name, sender=USER, member=USER)
        await campaigns.save_steps(conn, f.project.id, cid, steps, member=USER)
        await campaigns.set_status(conn, f.project.id, cid, "active")
    return cid


async def accepted(f, record_id, index, *, campaign_id=None, settled=None) -> UUID:
    """A request of Jake's to the person went out three days ago and was accepted."""

    if campaign_id is not None:
        async with f.db.pool.acquire() as conn:
            await campaigns.enroll(
                conn, f.project.id, campaign_id, [record_id], by_kind="member", by=USER
            )
    batch_id, request_id = uuid4(), uuid4()
    sent = datetime.now(UTC) - timedelta(days=3)
    await f.db.pool.execute(
        """INSERT INTO linkedin_request_batches (id, project_id, member, status, campaign_id)
           VALUES ($1, $2, $3, 'approved', $4)""",
        batch_id,
        f.project.id,
        USER,
        campaign_id,
    )
    await f.db.pool.execute(
        """INSERT INTO linkedin_requests (id, project_id, batch_id, record_id, member, target,
               status, queued_at, attempted_at, sent_at, settled_at)
           VALUES ($1, $2, $3, $4, $5, $6, 'accepted', $7, $7, $7, $8)""",
        request_id,
        f.project.id,
        batch_id,
        record_id,
        USER,
        member(index),
        sent,
        settled or datetime.now(UTC) - timedelta(minutes=5),
    )
    return request_id


async def campaigns_run(f, next_run_at: datetime, *, status="active") -> None:
    """Jake's saved campaigns run, next due at `next_run_at`."""

    workflow_id = await f.db.pool.fetchval(
        "SELECT id FROM workflows WHERE executor = 'outreach.linkedin_campaign' LIMIT 1"
    )
    if workflow_id is None:
        workflow_id = uuid4()
        await f.db.pool.execute(
            """INSERT INTO workflows (id,key,title,executor,definition_repo_id,
                    definition_path,current_commit_sha,version_label,definition)
               VALUES ($1,$2,$2,$2,'registry/workflows','c.json',$3,'1','{}')""",
            workflow_id,
            "outreach.linkedin_campaign",
            "c" * 40,
        )
    await f.db.pool.execute(
        """INSERT INTO project_workflows (id, project_id, workflow_id, definition_commit_sha, name,
               inputs, input_schema, status, request_id, created_by_clerk_user_id, next_run_at)
           VALUES ($1, $2, $3, $4, 'Campaigns', $5::jsonb, '{}'::jsonb, $6, $7, $8, $9)""",
        uuid4(),
        f.project.id,
        workflow_id,
        "c" * 40,
        json.dumps({"account": USER}),
        status,
        uuid4(),
        USER,
        next_run_at,
    )


async def founder_zone(f) -> ZoneInfo:
    """The zone the posts give their dates in, which is not always on UTC's date."""

    return ZoneInfo(await requests.founder_timezone(f.db.pool, f.project.id))


def day(at: datetime) -> str:
    return f"{at:%b} {at.day}"


async def test_a_campaign_accept_says_when_the_campaign_s_message_goes_and_follows_it(
    collection_db,
):
    f = await fixture(collection_db)
    await channel(f)
    slack = Slack(f.db)
    cid = await campaign(f, "Hiring leads", [REQUEST, AFTER])
    person = await lead(f, 1, fit=87, name="Jane Doe", company="Acme", position="Head of TA")
    await accepted(f, person, 1, campaign_id=cid)
    # Jake's campaigns run goes each day at this time; the message is due in two days.
    run_at = (datetime.now(UTC) + timedelta(hours=3)).replace(microsecond=0)
    await campaigns_run(f, run_at)

    run = runtime(f, slack)
    assert await linkedin_accepts.post_accepted(run, settings(), profiles=Profiles()) == 1
    (post,) = slack.posts
    assert post["channel"] == CHANNEL and post["project"] == POSTER
    (body,) = slack.bodies
    zone = await founder_zone(f)
    asked = datetime.now(zone) - timedelta(days=3)
    # Two calendar days after the accept (five minutes ago), even when the next run is tomorrow's.
    goes = (datetime.now(zone) - timedelta(minutes=5)).date() + timedelta(days=2)
    assert text_of(body) == (
        "🟡 <https://www.linkedin.com/in/person-1|Jane Doe> accepted Jake's connection request\n"
        "Head of TA · Acme · Strong fit (87)\n"
        f"Campaign: Hiring leads · asked {day(asked)}\n"
        f"✉️ Tin sends this message {goes:%a} {goes:%b} {goes.day}, adapted to them:\n"
        "> Thanks Jane."
    )
    # Nobody is mentioned.
    assert "<@" not in json.dumps(body)
    assert [label for label, _ in buttons(body)] == ["Open chat", "Open in Tin"]
    assert buttons(body)[1][1] == (
        f"https://app.tin.test/leads?project={f.project.id}&person={person}"
    )
    # Posted once, however often the loop passes.
    assert await linkedin_accepts.post_accepted(run, settings(), profiles=Profiles()) == 0
    # Nothing changed: no edit.
    assert await linkedin_accepts.follow_posts(run, settings(), every=True) == 0

    # Jake hands them over to write himself: the post says so, once.
    async with f.db.pool.acquire() as conn:
        await records.set_lead_status(
            conn, f.project.id, person, "handed_over", set_by_kind="member", set_by=USER
        )
    assert await linkedin_accepts.follow_posts(run, settings(), every=True) == 1
    (edit,) = slack.edits
    assert edit["channel"] == CHANNEL and edit["ts"] == "1795000000.000001"
    assert text_of(edit["body"]).endswith("\n🤝 Handed over: Tin sends nothing more")
    assert await linkedin_accepts.follow_posts(run, settings(), every=True) == 0


async def test_the_post_follows_the_words_and_says_when_tin_can_t_fill_them_in(collection_db):
    f = await fixture(collection_db)
    await channel(f)
    slack = Slack(f.db)
    words = "Hi {first_name}, how is <hiring>?\n\nJake"
    cid = await campaign(f, "Hiring leads", [REQUEST, AFTER | {"body": words}])
    async with f.db.pool.acquire() as conn:
        await campaigns.set_personalize(conn, f.project.id, cid, False)
    person = await lead(f, 8, name="Jane Doe")
    await accepted(f, person, 8, campaign_id=cid)
    await campaigns_run(f, datetime.now(UTC) + timedelta(hours=3))
    run = runtime(f, slack)
    await linkedin_accepts.post_accepted(run, settings(), profiles=Profiles())
    first = text_of(slack.bodies[0])
    assert first.endswith(":\n> Hi Jane, how is &lt;hiring&gt;?\n>\n> Jake")
    assert "adapted" not in first

    # The campaign now adapts its messages, so the words may still change a little.
    async with f.db.pool.acquire() as conn:
        await campaigns.set_personalize(conn, f.project.id, cid, True)
    assert await linkedin_accepts.follow_posts(run, settings(), every=True) == 1
    assert ", adapted to them:\n> Hi Jane, " in text_of(slack.edits[-1]["body"])

    # Tin has no company for her, so its run would leave her out.
    async with f.db.pool.acquire() as conn:
        steps = [REQUEST, AFTER | {"body": "How is hiring at {company}?"}]
        await campaigns.save_steps(conn, f.project.id, cid, steps, member=USER)
    assert await linkedin_accepts.follow_posts(run, settings(), every=True) == 1
    assert text_of(slack.edits[-1]["body"]).endswith(
        "\n✍️ Tin can't send the campaign's message (no company): Jake writes to them"
    )


async def test_a_campaign_without_a_message_says_the_sender_writes(collection_db):
    f = await fixture(collection_db)
    await channel(f)
    slack = Slack(f.db)
    cid = await campaign(f, "2nd degree · Jake", [REQUEST])
    person = await lead(f, 2, name="Ali Kaya")
    await accepted(f, person, 2, campaign_id=cid)
    await linkedin_accepts.post_accepted(runtime(f, slack), settings(), profiles=Profiles())
    (body,) = slack.bodies
    lines = text_of(body).split("\n")
    assert lines[0].endswith("accepted Jake's connection request")
    assert lines[-1] == "✍️ No message in this campaign: Jake writes to them"


async def test_a_paused_campaigns_run_says_the_message_waits(collection_db):
    f = await fixture(collection_db)
    await channel(f)
    slack = Slack(f.db)
    cid = await campaign(f, "Hiring leads", [REQUEST, AFTER])
    person = await lead(f, 3, name="Sam Lee")
    await accepted(f, person, 3, campaign_id=cid)
    await campaigns_run(f, datetime.now(UTC) + timedelta(hours=3), status="paused")
    await linkedin_accepts.post_accepted(runtime(f, slack), settings(), profiles=Profiles())
    assert text_of(slack.bodies[0]).endswith(
        "\n⏸️ The campaign's message waits: Jake's campaigns run is paused"
    )


async def test_a_request_from_people_is_posted_too_and_old_or_unplaced_ones_are_not(
    collection_db,
):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    picked = await lead(f, 4, name="Kim Park")
    await accepted(f, picked, 4)
    run = runtime(f, slack)
    # No channel for the project: nothing posts, and nothing is recorded to post later.
    assert await linkedin_accepts.post_accepted(run, settings(), profiles=Profiles()) == 0
    assert await f.db.pool.fetchval("SELECT count(*) FROM rb2b_slack_posts") == 0

    await channel(f)
    # Accepted two days ago: not news any more.
    old = await lead(f, 5, name="Old News")
    await accepted(f, old, 5, settled=datetime.now(UTC) - timedelta(days=2))
    assert await linkedin_accepts.post_accepted(run, settings(), profiles=Profiles()) == 1
    (body,) = slack.bodies
    asked = datetime.now(await founder_zone(f)) - timedelta(days=3)
    assert text_of(body) == (
        "🟡 <https://www.linkedin.com/in/person-4|Kim Park> accepted Jake's connection request\n"
        "Not scored yet\n"
        f"Asked by hand · {day(asked)}\n"
        "✍️ No campaign message follows: Jake writes to them"
    )


async def test_a_post_keeps_its_fit_until_the_person_is_rated_again(collection_db):
    f = await fixture(collection_db)
    await channel(f)
    slack = Slack(f.db)
    person = await lead(f, 7, name="Ana Diaz", fit=87)
    await accepted(f, person, 7)
    run = runtime(f, slack)
    await linkedin_accepts.post_accepted(run, settings(), profiles=Profiles())
    # Written on the old scale, by the release before.
    await f.db.pool.execute(
        "UPDATE rb2b_slack_posts SET alert = jsonb_set(alert, '{fit}', '\"Strong fit\"')"
    )
    await f.db.pool.execute(
        "DELETE FROM record_values WHERE record_id = $1 AND field = 'fit_score'", person
    )
    assert await linkedin_accepts.follow_posts(run, settings(), every=True) == 0
    kept = "SELECT alert->>'fit' FROM rb2b_slack_posts"
    assert await f.db.pool.fetchval(kept) == "Strong fit"


async def test_the_post_names_no_sender_when_tin_can_t_read_their_name(collection_db):
    f = await fixture(collection_db)
    await channel(f)
    slack = Slack(f.db)
    person = await lead(f, 6, name="Lee Chan")
    await accepted(f, person, 6)
    await linkedin_accepts.post_accepted(runtime(f, slack), settings(), profiles=None)
    (body,) = slack.bodies
    assert text_of(body).split("\n")[0].endswith("accepted the connection request")
    assert text_of(body).endswith("✍️ No campaign message follows: the sender writes to them")
    assert body["text"] == "🟡 Lee Chan accepted the connection request"


# Nothing fails quietly: every waiting request is read in turn, and a read that stops working,
# an accept with nowhere to go or a post Slack refused reaches Tin's ops channel.


async def waiting(f, index, attempted) -> UUID:
    record_id = await lead(f, 100 + index)
    batch_id = uuid4()
    await f.db.pool.execute(
        "INSERT INTO linkedin_request_batches (id, project_id, member, status) "
        "VALUES ($1, $2, $3, 'approved')",
        batch_id,
        f.project.id,
        USER,
    )
    request_id = uuid4()
    await f.db.pool.execute(
        """INSERT INTO linkedin_requests (id, project_id, batch_id, record_id, member, target,
               status, queued_at, attempted_at, sent_at)
           VALUES ($1, $2, $3, $4, $5, $6, 'sent', $7, $7, $7)""",
        request_id,
        f.project.id,
        batch_id,
        record_id,
        USER,
        member(100 + index),
        attempted,
    )
    return request_id


async def test_the_daily_read_asks_about_every_waiting_request_in_turn(collection_db):
    f = await fixture(collection_db)
    now = datetime.now(UTC)
    # 25 wait, the oldest sent ten days ago: more than one read takes.
    for n in range(25):
        await waiting(f, n, now - timedelta(days=10) + timedelta(hours=n))
    run_id = UUID(await engagers_run(f))
    async with f.db.pool.acquire() as conn:
        first = await requests.checking(conn, f.project.id, USER, now)
        assert [r["target"] for r in first] == [member(100 + n) for n in range(20)]
        states = {r["target"]: "invited" for r in first}
        states[member(100)] = "connected"
        counts = await requests.checked(conn, f.project.id, USER, states, now, run_id=run_id)
        assert counts == {"accepted": 1, "pending": 19, "ended": 0}
        # The five never read come first now, then the longest unread of the rest.
        later = now + timedelta(days=1)
        second = await requests.checking(conn, f.project.id, USER, later)
        assert [r["target"] for r in second][:5] == [member(100 + n) for n in range(20, 25)]
        assert member(100) not in {r["target"] for r in second}
        await requests.checked(
            conn,
            f.project.id,
            USER,
            {r["target"]: "invited" for r in second},
            later,
            run_id=uuid4(),
        )
        # By the third day every waiting request has been asked about at least once.
        asked = await conn.fetchval(
            "SELECT count(*) FROM linkedin_requests WHERE project_id = $1 AND checked_at IS NULL",
            f.project.id,
        )
        assert asked == 0


async def test_a_quick_read_that_stops_working_reaches_the_ops_channel(collection_db):
    f = await fixture(collection_db)
    now = datetime.now(UTC)
    await waiting(f, 1, now - timedelta(days=2))
    # Reads only began being recorded when Tin was updated: until a day after that, a member
    # never read isn't late, however old their requests.
    assert await ops_watch.accept_reads(f.db, settings()) == []
    await f.db.pool.execute(
        "UPDATE tin_schema_migrations SET applied_at = now() - interval '3 days' "
        "WHERE version = '124_linkedin_request_checked_at.sql'"
    )
    # Never read in two days.
    [late] = await ops_watch.accept_reads(f.db, settings())
    assert late.check == "accept_read" and "hasn't read who accepted" in late.title
    assert "no read has run" in late.detail
    async with f.db.pool.acquire() as conn:
        await requests.read_went(conn, f.project.id, USER, "quick")
    assert await ops_watch.accept_reads(f.db, settings()) == []
    # A day later its session has lapsed.
    await f.db.pool.execute(
        "UPDATE linkedin_accept_reads SET quick_ok_at = now() - interval '30 hours'"
    )
    async with f.db.pool.acquire() as conn:
        await requests.read_went(conn, f.project.id, USER, "quick", "session")
        await requests.read_went(conn, f.project.id, USER, "daily", "unsupported_contract")
    late, daily = await ops_watch.accept_reads(f.db, settings())
    assert "session" in late.detail and "reconnects LinkedIn" in late.fix
    assert daily.check == "accept_daily" and "unsupported_contract" in daily.detail
    # A daily read that couldn't run for want of a session is the quick read's alert alone.
    async with f.db.pool.acquire() as conn:
        await requests.read_went(conn, f.project.id, USER, "quick")
        await requests.read_went(conn, f.project.id, USER, "daily", "session")
    assert await ops_watch.accept_reads(f.db, settings()) == []


async def test_accepts_with_no_channel_and_refused_posts_reach_the_ops_channel(collection_db):
    f = await fixture(collection_db)
    person = await lead(f, 7, name="Jane Doe")
    await accepted(f, person, 7)
    # Not a managed client: its accepts are its own business.
    assert await ops_watch.accepts_unposted(f.db, settings()) == []
    await f.db.pool.execute(
        """INSERT INTO billing_accounts (workspace_id, mode, admin_clerk_user_id, funding)
           VALUES ($1, 'test', 'user_test', 'invoiced')""",
        f.project.workspace_id,
    )
    [unposted] = await ops_watch.accepts_unposted(f.db, settings())
    assert unposted.title.startswith("1 LinkedIn accepts on") and str(f.project.id) in unposted.fix
    await channel(f)
    assert await ops_watch.accepts_unposted(f.db, settings()) == []
    # Slack refuses the post: the channel was archived.
    slack = Slack(f.db, fail=IntegrationDeliveryRefusedError("is_archived", status=200))
    await linkedin_accepts.post_accepted(runtime(f, slack), settings(), profiles=None)
    [refused] = await ops_watch.notifications_refused(f.db, settings())
    assert CHANNEL in refused.detail and refused.opens
