"""Someone accepts a connection request: one post in the client's notifications channel that
says why they were asked (the campaign) and what Tin does next, edited as that changes.

Real migrations and SQL in a disposable database; Slack is synthetic.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_leads import lead
from test_linkedin_campaign import member
from test_linkedin_engagers import fixture
from test_rb2b_slack import POSTER, Slack, buttons, text_of

from tin_lite import campaigns, linkedin_accepts
from tin_lite import people_records as records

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


def day(at: datetime) -> str:
    return f"{at:%b} {at.day}"


async def test_a_campaign_accept_says_when_the_campaign_s_message_goes_and_follows_it(
    collection_db,
):
    f = await fixture(collection_db)
    await channel(f)
    slack = Slack(f.db)
    cid = await campaign(f, "Hiring leads", [REQUEST, AFTER])
    person = await lead(f, 1, fit=4, name="Jane Doe", company="Acme", position="Head of TA")
    await accepted(f, person, 1, campaign_id=cid)
    # Jake's campaigns run goes each day at this time; the message is due in two days.
    run_at = (datetime.now(UTC) + timedelta(hours=3)).replace(microsecond=0)
    await campaigns_run(f, run_at)

    run = runtime(f, slack)
    assert await linkedin_accepts.post_accepted(run, settings(), profiles=Profiles()) == 1
    (post,) = slack.posts
    assert post["channel"] == CHANNEL and post["project"] == POSTER
    (body,) = slack.bodies
    asked = datetime.now(UTC) - timedelta(days=3)
    goes = (run_at + timedelta(days=2)).date()
    assert text_of(body) == (
        "🟡 <https://www.linkedin.com/in/person-1|Jane Doe> accepted Jake's connection request\n"
        "Head of TA · Acme · Strong fit\n"
        f"Campaign: Hiring leads · asked {day(asked)}\n"
        f"✉️ Tin sends the campaign's message {goes:%a} {goes:%b} {goes.day}. "
        "To write it yourself, hand them over in Tin first"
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
    asked = datetime.now(UTC) - timedelta(days=3)
    assert text_of(body) == (
        "🟡 <https://www.linkedin.com/in/person-4|Kim Park> accepted Jake's connection request\n"
        f"Asked from People · {day(asked)}\n"
        "✍️ No campaign message follows: Jake writes to them"
    )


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
