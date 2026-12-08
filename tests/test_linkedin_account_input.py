"""Running a LinkedIn collection, connections export or feed with another member's LinkedIn.

Any member may pick any other member's connected LinkedIn on the same project as the run's
`account`; it runs in the cloud with that member's saved session. Left out, the run reads its
starter's own LinkedIn, as before. Accounts and people here are synthetic.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from test_connection_collection import FRIEND, USER
from test_connection_collection import collection_db as collection_db
from test_connection_collection_lifecycle import choice, prepared
from test_linkedin_connections import export_run, run_through, sample, work
from test_linkedin_engagers import fixture
from test_linkedin_feed import Cloud as FeedCloud
from test_linkedin_feed import feed_run, pages_of
from test_linkedin_feed import run_through as feed_through
from test_linkedin_feed import work as feed_work

from tin_lite import linkedin_connections_export as export
from tin_lite import people_records as records
from tin_lite import warm_paths
from tin_lite.connection_collection import (
    ACCOUNT_EXECUTORS,
    KEY,
    POLICY_V2,
    SESSION_EXECUTORS,
    CollectionError,
    account_of,
    validate_inputs,
)
from tin_lite.connection_collection_connection import (
    CLOUD_ONLY,
    NO_CLOUD,
    NOT_A_MEMBER,
    NOT_CONNECTED,
    check_account,
    default_inputs,
    linkedin_accounts,
)
from tin_lite.integrations import IntegrationAuthorizationError
from tin_lite.workflow_inputs import WorkflowInputError

TEAMMATE = "user_teammate"


async def join(f, member=TEAMMATE):
    await f.db.grant_project_membership(project_id=f.project.id, clerk_user_id=member)


async def collection_run(f, *, by, mode="cloud_only", **extra):
    """A collection run started by `by`, with the fixture's workflow and definition."""

    identifier = uuid4()
    inputs = {"friends": [FRIEND], "keywords": "", "execution": mode, **extra}
    await f.db.pool.execute(
        """INSERT INTO workflow_runs
        (id,project_id,workflow_id,executor,definition_commit_sha,temporal_workflow_id,thread_id,
         generation,fencing_token,status,started_by_clerk_user_id,input)
        SELECT $2,project_id,workflow_id,executor,definition_commit_sha,$3,$3,
          1,1,'running',$4,$5::jsonb FROM workflow_runs WHERE id=$1""",
        f.run.id,
        identifier,
        "collection-" + str(identifier),
        by,
        json.dumps(inputs),
    )
    return await f.db.get_run(identifier)


# The default: the starter's own LinkedIn, unchanged.


def test_without_an_account_a_run_reads_its_starters_linkedin():
    run = SimpleNamespace(executor=KEY, started_by_clerk_user_id=USER, input={"friends": []})
    assert account_of(run) == USER
    chosen = SimpleNamespace(executor=KEY, started_by_clerk_user_id=USER, input={"account": "x"})
    assert account_of(chosen) == "x"
    # Workflows that write the starter's own People and requests never read another account.
    engagers = SimpleNamespace(
        executor="social.linkedin_engagers", started_by_clerk_user_id=USER, input={"account": "x"}
    )
    assert account_of(engagers) == USER


def test_saved_inputs_without_an_account_keep_their_shape():
    project = uuid4()
    saved = validate_inputs(project, {"friends": [], "execution": "cloud_only"})
    assert "account" not in saved
    chosen = validate_inputs(project, {"friends": [], "execution": "cloud_only", "account": USER})
    assert chosen["account"] == USER
    with pytest.raises(WorkflowInputError, match="project member's LinkedIn"):
        validate_inputs(project, {"execution": "cloud_only", "account": ""})


async def test_no_account_or_your_own_changes_nothing(collection_db):
    f = await prepared(collection_db)
    await check_account(f.db, f.project.id, USER, {"execution": "local_only"})
    await check_account(f.db, f.project.id, USER, {"execution": "local_only", "account": USER})
    job = await f.store.prepare(await collection_run(f, by=USER), POLICY_V2)
    assert job["clerk_user_id"] == USER and job["state"] == "cloud_ready"
    assert "account" not in job["inputs"]


# Another member's LinkedIn.


async def test_a_member_collects_with_a_teammates_connected_linkedin(collection_db):
    f = await prepared(collection_db)
    await join(f)
    inputs = {"friends": [FRIEND], "execution": "cloud_only", "account": USER}
    await check_account(f.db, f.project.id, TEAMMATE, inputs)
    run = await collection_run(f, by=TEAMMATE, account=USER)
    assert account_of(run) == USER
    job = await f.store.prepare(run, POLICY_V2)
    # The job, its browser and its lease are the account owner's; the run stays the starter's.
    assert job["clerk_user_id"] == USER and job["state"] == "cloud_ready"
    assert job["inputs"]["account"] == USER
    assert run.started_by_clerk_user_id == TEAMMATE
    # The owner's own collection waits for this one: one lease per LinkedIn account.
    with pytest.raises(CollectionError, match="account_busy"):
        await f.store.prepare(await collection_run(f, by=USER), POLICY_V2)


async def test_a_new_collection_takes_the_chosen_accounts_saved_mode(collection_db):
    f = await prepared(collection_db)
    await join(f)
    filled = await default_inputs(f.db, f.project.id, {"account": USER}, member=TEAMMATE)
    assert filled["execution"] == "cloud_preferred"
    # The teammate has no LinkedIn of their own here, so their own choice fills nothing.
    assert await default_inputs(f.db, f.project.id, {}, member=TEAMMATE) == {}


async def test_an_account_that_isnt_a_project_member_is_refused(collection_db):
    f = await prepared(collection_db)
    await join(f)
    with pytest.raises(WorkflowInputError) as refused:
        await check_account(
            f.db, f.project.id, TEAMMATE, {"execution": "cloud_only", "account": "user_stranger"}
        )
    assert str(refused.value) == NOT_A_MEMBER
    # The job refuses it too, should a run get that far.
    run = await collection_run(f, by=TEAMMATE, account="user_stranger")
    with pytest.raises(CollectionError, match="project_unavailable"):
        await f.store.prepare(run, POLICY_V2)


async def test_a_member_without_a_connected_linkedin_is_refused(collection_db):
    f = await prepared(collection_db)
    await join(f)
    with pytest.raises(WorkflowInputError) as refused:
        await check_account(
            f.db, f.project.id, USER, {"execution": "cloud_only", "account": TEAMMATE}
        )
    assert str(refused.value) == NOT_CONNECTED
    run = await collection_run(f, by=USER, account=TEAMMATE)
    with pytest.raises(CollectionError, match="account_owner_required"):
        await f.store.prepare(run, POLICY_V2)


async def test_a_linkedin_that_reads_only_in_its_owners_chrome_is_refused(collection_db):
    f = await prepared(collection_db)
    await join(f)
    await f.connection.preferences(f.project.id, USER, choice("local_only"))
    with pytest.raises(WorkflowInputError) as refused:
        await check_account(
            f.db, f.project.id, TEAMMATE, {"execution": "cloud_only", "account": USER}
        )
    assert str(refused.value) == NO_CLOUD
    # Nor does their saved choice fill a teammate's mode.
    assert await default_inputs(f.db, f.project.id, {"account": USER}, member=TEAMMATE) == {
        "account": USER
    }


async def test_local_collection_with_a_teammates_linkedin_is_refused(collection_db):
    f = await prepared(collection_db)
    await join(f)
    with pytest.raises(WorkflowInputError) as refused:
        await check_account(
            f.db, f.project.id, TEAMMATE, {"execution": "local_only", "account": USER}
        )
    assert str(refused.value) == CLOUD_ONLY
    run = await collection_run(f, by=TEAMMATE, mode="local_only", account=USER)
    with pytest.raises(CollectionError, match="account_owner_required"):
        await f.store.prepare(run, POLICY_V2)


async def test_members_with_a_connected_linkedin_are_the_choosable_accounts(collection_db):
    f = await prepared(collection_db)
    await join(f)
    assert await linkedin_accounts(f.db, f.project.id, TEAMMATE) == [
        {
            "account": USER,
            "name": None,
            "linkedin": (await f.db.pool.fetchval(
                "SELECT external_account_label FROM integration_connections WHERE project_id=$1",
                f.project.id,
            )),
            "you": False,
            "cloud": True,
        }
    ]  # fmt: skip
    mine = await linkedin_accounts(f.db, f.project.id, USER)
    assert [item["you"] for item in mine] == [True]
    # A member who left the project is no longer offered.
    await f.db.pool.execute(
        "DELETE FROM project_memberships WHERE project_id=$1 AND clerk_user_id=$2",
        f.project.id,
        USER,
    )
    assert await linkedin_accounts(f.db, f.project.id, TEAMMATE) == []


# The connections export.


async def test_a_member_exports_a_teammates_connections_into_people(collection_db):
    f = await fixture(collection_db)
    await join(f)
    await check_account(f.db, f.project.id, TEAMMATE, {"account": USER})
    run_id = await export_run(f, by=TEAMMATE)
    await f.db.pool.execute(
        "UPDATE workflow_runs SET input=input||$2::jsonb WHERE id=$1",
        run_id,
        json.dumps({"account": USER}),
    )
    notes = await run_through(work(f, sample()), run_id)
    assert notes["people"] == 3
    async with f.db.pool.acquire() as conn:
        # They're the account owner's connections, not the starter's.
        assert len(await export.connections(conn, f.project.id, USER)) == 3
        assert await export.connections(conn, f.project.id, TEAMMATE) == []
        people = await records.people(conn, f.project.id)
        ada = next(p for p in people if p["fields"]["name"]["text"] == "Ada Yilmaz")
        known = await warm_paths.known(conn, f.project.id, ada["id"], None)
    assert known.connected == [USER]
    # People's way in names the member whose LinkedIn it is.
    line = warm_paths.line(
        known=known.as_dict(), second=None, names={USER: "Jake"}, company=None, you=TEAMMATE
    )
    assert line == "🤝 Jake is already connected"


async def test_an_export_stops_when_the_chosen_member_has_left(collection_db):
    f = await fixture(collection_db)
    await join(f)
    run_id = await export_run(f, by=TEAMMATE)
    await f.db.pool.execute(
        "UPDATE workflow_runs SET input=input||$2::jsonb WHERE id=$1",
        run_id,
        json.dumps({"account": USER}),
    )
    await f.db.pool.execute(
        "DELETE FROM project_memberships WHERE project_id=$1 AND clerk_user_id=$2",
        f.project.id,
        USER,
    )
    with pytest.raises(IntegrationAuthorizationError, match="no longer on the project"):
        await work(f, sample()).connections_prepare(run_id)


# The feed.


async def test_a_member_saves_a_teammates_linkedin_feed(collection_db):
    f = await fixture(collection_db)
    await join(f)
    await check_account(f.db, f.project.id, TEAMMATE, {"account": USER})
    run_id = await feed_run(f, by=TEAMMATE, pages=1, account=USER)
    notes = await feed_through(feed_work(f, FeedCloud(pages_of(1))), run_id)
    assert notes["posts"] == 4
    # The sightings are the account owner's feed; the run stays the starter's.
    owners = await f.db.pool.fetch(
        "SELECT DISTINCT member FROM linkedin_feed_sightings WHERE run_id=$1", UUID(run_id)
    )
    assert [row["member"] for row in owners] == [USER]
    run = await f.db.get_run(run_id)
    assert run.started_by_clerk_user_id == TEAMMATE and account_of(run) == USER


async def test_a_feed_stops_when_the_chosen_member_has_left(collection_db):
    f = await fixture(collection_db)
    await join(f)
    run_id = await feed_run(f, by=TEAMMATE, account=USER)
    await f.db.pool.execute(
        "DELETE FROM project_memberships WHERE project_id=$1 AND clerk_user_id=$2",
        f.project.id,
        USER,
    )
    with pytest.raises(IntegrationAuthorizationError, match="no longer on the project"):
        await feed_work(f, FeedCloud(pages_of(1))).feed_prepare(run_id)


# Every LinkedIn workflow that reads with a member's saved session takes `account`, unless it
# writes People, requests or viewer attribution under its starter. A new one lands in
# ACCOUNT_EXECUTORS, or here with the reason.
STARTERS_ONLY = frozenset(
    {
        "social.linkedin_engagers",
        "social.linkedin_profile_viewers",
        "social.linkedin_requests",
    }
)


def test_every_session_workflow_takes_an_account_or_says_why_not():
    assert SESSION_EXECUTORS - ACCOUNT_EXECUTORS == STARTERS_ONLY
