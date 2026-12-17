"""LinkedIn campaigns (outreach.linkedin_campaign): requests to one People tag, a few a day.

Real migrations and SQL in a disposable database; no LinkedIn.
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
from test_linkedin_engagers import fixture, member
from test_linkedin_per_member import TEAMMATE
from test_linkedin_requests_flow import STARTED, InviteCloud, recorded_start

from tin_lite import linkedin_campaign as campaign
from tin_lite import linkedin_requests as requests
from tin_lite import people_records as records
from tin_lite import run_summaries
from tin_lite.linkedin_campaign_activities import LinkedInCampaignActivities
from tin_lite.linkedin_requests_service import ConnectionRequests

pytestmark = pytest.mark.asyncio

TAG = "universe: In-house TA/Frac-TA"
NOTE = "Hi, I run talent at Cruvo. Glad to connect."
# A Monday morning in UTC, before any request of the member's.
MONDAY = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)


async def tagged(f, index: int, *, fit: float | None = None, tag=TAG, slug_only=False) -> UUID:
    """A person in People with this tag, named on LinkedIn by profile ID (or slug alone)."""

    async with f.db.pool.acquire() as conn:
        await records.ensure_fields(conn, f.project.id)
        ids = {"linkedin_slug": f"person-{index}"}
        if not slug_only:
            ids["linkedin_member"] = member(index)
        record_id = await records.upsert_person(conn, f.project.id, ids, source="test")
        if fit is not None:
            await records.set_values(
                conn,
                f.project.id,
                record_id,
                [records.Value("icp_fit", fit)],
                set_by_kind="run",
                set_by="test",
            )
        if tag:
            await records.add_tags(conn, f.project.id, [record_id], [tag], member=USER)
    return record_id


async def sending_on(f, daily_cap: int = 4) -> None:
    async with f.db.pool.acquire() as conn:
        await requests.set_sending(
            conn,
            f.project.id,
            USER,
            enabled=True,
            consent_version=requests.CONSENT_VERSION,
            limits={"daily_cap": daily_cap},
        )


async def top_up(f, campaign: UUID, *, now=MONDAY, note=NOTE, request_id=None, per_day=None):
    async with f.db.pool.acquire() as conn:
        return await requests.campaign_batch(
            conn,
            f.project.id,
            USER,
            campaign_id=campaign,
            tag=TAG,
            note=note,
            request_id=request_id or uuid4(),
            now=now,
            per_day=per_day,
        )


async def queued(f, batch_id: UUID) -> list[dict]:
    rows = await f.db.pool.fetch(
        "SELECT record_id, target, slug, note, status FROM linkedin_requests "
        "WHERE batch_id = $1 ORDER BY queued_at, id",
        batch_id,
    )
    return [dict(row) for row in rows]


async def test_a_campaign_queues_its_tag_best_fit_first_up_to_a_day_of_sending(collection_db):
    f = await fixture(collection_db)
    await sending_on(f, daily_cap=4)
    low = await tagged(f, 1, fit=2)
    best = await tagged(f, 2, fit=4)
    good = await tagged(f, 3, fit=3)
    await tagged(f, 4, fit=4, tag="universe: Agency")
    campaign = uuid4()

    batch = await top_up(f, campaign)

    # The member's first week sends half the daily cap: two a day.
    assert batch["queued"] == 2
    rows = await queued(f, batch["batch_id"])
    assert [r["record_id"] for r in rows] == [best, good]
    assert {r["note"] for r in rows} == {NOTE} and {r["status"] for r in rows} == {"queued"}
    saved = await f.db.pool.fetchrow(
        "SELECT campaign_id, tag, member, status FROM linkedin_request_batches WHERE id = $1",
        batch["batch_id"],
    )
    assert dict(saved) == {
        "campaign_id": campaign,
        "tag": TAG,
        "member": USER,
        "status": "approved",
    }

    # A day's worth already waits in the line: the next top-up adds nobody.
    assert await top_up(f, campaign) is None
    # Once they went out, the next top-up takes the next person.
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET status = 'sent', attempted_at = $2, sent_at = $2 "
        "WHERE batch_id = $1",
        batch["batch_id"],
        MONDAY,
    )
    later = await top_up(f, campaign, now=MONDAY + timedelta(days=1))
    assert [r["record_id"] for r in await queued(f, later["batch_id"])] == [low]


async def test_a_campaign_leaves_out_who_it_cannot_ask_and_keeps_profile_links(collection_db):
    f = await fixture(collection_db)
    await sending_on(f, daily_cap=25)
    customer = await tagged(f, 1, fit=4)
    asked = await tagged(f, 2, fit=4)
    cancelled = await tagged(f, 3, fit=4)
    link_only = await tagged(f, 4, fit=3, slug_only=True)
    fine = await tagged(f, 5, fit=3)
    async with f.db.pool.acquire() as conn:
        await records.set_values(
            conn,
            f.project.id,
            customer,
            [records.Value("customer", "yes")],
            set_by_kind="member",
            set_by=USER,
        )
    # Someone asked before, and someone the member took out of the line.
    for record_id, status in ((asked, "sent"), (cancelled, "declined")):
        batch_id = uuid4()
        await f.db.pool.execute(
            "INSERT INTO linkedin_request_batches (id, project_id, member, status) "
            "VALUES ($1, $2, $3, 'approved')",
            batch_id,
            f.project.id,
            USER,
        )
        await f.db.pool.execute(
            "INSERT INTO linkedin_requests (id, project_id, batch_id, record_id, member, target, "
            "status) VALUES ($1, $2, $3, $4, $5, $6, $7)",
            uuid4(),
            f.project.id,
            batch_id,
            record_id,
            USER,
            member(9),
            status,
        )

    batch = await top_up(f, uuid4(), note=None)

    rows = await queued(f, batch["batch_id"])
    assert {r["record_id"] for r in rows} == {link_only, fine}
    by_id = {r["record_id"]: r for r in rows}
    # Known by their profile link alone: the sending run looks up their ID right before it sends.
    assert by_id[link_only]["target"] is None and by_id[link_only]["slug"] == "person-4"
    assert {r["note"] for r in rows} == {None}


async def test_the_same_top_up_repeats_the_same_batch(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    await tagged(f, 1, fit=4)
    campaign, request_id = uuid4(), uuid4()
    first = await top_up(f, campaign, request_id=request_id)
    again = await top_up(f, campaign, request_id=request_id)
    assert again["batch_id"] == first["batch_id"] and again["repeated"] is True
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_request_batches") == 1


async def test_nobody_tagged_queues_nothing(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    await tagged(f, 1, fit=4, tag="universe: Agency")
    assert await top_up(f, uuid4()) is None
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_request_batches") == 0


# The service: a top-up joins the member's line, under the same rules as a visitor alert's.


@pytest.fixture
def no_temporal(monkeypatch):
    STARTED.clear()
    monkeypatch.setattr(ConnectionRequests, "_start", recorded_start)


def service(f) -> ConnectionRequests:
    return ConnectionRequests(SimpleNamespace(database=f.db, storage=f.storage), f.store.settings)


async def run_campaign(f, campaign_id: UUID, request_id: UUID | None = None) -> dict:
    return await service(f).campaign(
        f.project.id,
        USER,
        campaign_id=campaign_id,
        tag=TAG,
        note=NOTE,
        request_id=request_id or uuid4(),
    )


async def test_a_top_up_hands_its_batch_to_the_member_s_sending_run(collection_db, no_temporal):
    f = await fixture(collection_db)
    await sending_on(f)
    await tagged(f, 1, fit=4)
    answer = await run_campaign(f, uuid4())
    assert answer == {"queued": 1}
    batch = await f.db.pool.fetchrow("SELECT id, send_run_id FROM linkedin_request_batches")
    # The member's own sending run sends it, as for every other request.
    assert batch["send_run_id"] is not None
    assert [(s[1], s[2]) for s in STARTED] == [(batch["id"], USER)]


async def test_nothing_is_queued_while_the_member_turned_sending_off(collection_db, no_temporal):
    f = await fixture(collection_db)
    async with f.db.pool.acquire() as conn:
        await requests.set_sending(conn, f.project.id, USER, enabled=False)
    await tagged(f, 1, fit=4)
    assert await run_campaign(f, uuid4()) == {"queued": 0}
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_request_batches") == 0
    assert STARTED == []


async def test_a_sending_run_that_cannot_start_leaves_nobody_queued(collection_db, monkeypatch):
    f = await fixture(collection_db)
    await sending_on(f)
    await tagged(f, 1, fit=4)

    async def broken(*_args):
        raise RuntimeError("temporal down")

    monkeypatch.setattr(ConnectionRequests, "_start", broken)
    answer = await run_campaign(f, uuid4())
    assert answer["queued"] == 0 and answer["refused"]
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_request_batches") == 0
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_requests") == 0


# The report: sent, accepted and the rate, in total and by day.


async def test_the_report_counts_the_campaign_by_day_and_lists_its_people(collection_db):
    f = await fixture(collection_db)
    await sending_on(f, daily_cap=25)
    people = [await tagged(f, i, fit=4 - i / 10) for i in range(1, 5)]
    await tagged(f, 5, fit=1)
    async with f.db.pool.acquire() as conn:
        await records.set_values(
            conn,
            f.project.id,
            people[0],
            [records.Value("name", "Ada | Lovelace")],
            set_by_kind="run",
            set_by="test",
        )
    campaign_id = uuid4()
    batch = await top_up(f, campaign_id)
    assert batch["queued"] == 5
    monday, tuesday = MONDAY, MONDAY + timedelta(days=1)
    for record_id, status, sent_at in (
        (people[0], "accepted", monday),
        (people[1], "not_pending", monday),
        (people[2], "sent", tuesday),
        (people[3], "queued", None),
    ):
        await f.db.pool.execute(
            "UPDATE linkedin_requests SET status = $2, sent_at = $3::timestamptz, "
            "attempted_at = $3, settled_at = CASE WHEN $2 IN ('accepted', 'not_pending') "
            "THEN $3::timestamptz + interval '1 day' END WHERE record_id = $1",
            record_id,
            status,
            sent_at,
        )
    # Someone the member took out of the line isn't part of the campaign's numbers.
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET status = 'declined' WHERE record_id NOT IN "
        "(SELECT unnest($1::uuid[]))",
        people,
    )

    async with f.db.pool.acquire() as conn:
        found = await campaign.results(conn, f.project.id, campaign_id, TAG, USER)
    assert found["tagged"] == 5
    numbers = campaign.counts(found["requests"])
    assert numbers == {
        "asked": 4,
        "sent": 3,
        "accepted": 1,
        "replied": 0,
        "answer": 1,
        "waiting": 1,
    }
    zone = ZoneInfo("Europe/Istanbul")
    assert campaign.by_day(found["requests"], zone) == [
        ("2026-12-15", 1, 0, 0),
        ("2026-12-14", 2, 1, 0),
    ]
    text = campaign.render(TAG, found, notes={}, now=tuesday, zone=zone)
    assert "# LinkedIn campaign: universe: In-house TA/Frac-TA" in text
    assert (
        "So far 3 requests sent, 1 accepted (33%), 0 replied (0% of accepted, 0% of sent). "
        "1 wait to go out, 1 wait for an answer, "
        "0 of the 5 people with this tag are left to ask (1 can't be: asked before, already "
        "connected or taken out)."
    ) in text
    assert "| 2026-12-14 | 2 | 1 | 50% | 0 | 0% |" in text
    # A name can't break the table.
    assert "| Ada / Lovelace | accepted | 2026-12-14 | 2026-12-15 | – |" in text
    assert campaign.sentence(TAG, {"queued": 2, "headline": "So far."}) == (
        "Queued 2 requests to universe: In-house TA/Frac-TA. So far."
    )
    # The run's summary, for the saved workflow's Slack channels: the line, then the days.
    wednesday = MONDAY + timedelta(days=2, hours=-4)  # 09:00 in Istanbul
    summary = campaign.summary(TAG, found, notes={"queued": 2}, zone=zone, now=wednesday)
    assert run_summaries.parse(summary) == summary
    # Shaped like the other daily summaries: a short line on the last weekday (what went out,
    # and the new accepts and replies since that time that day), then that day beside the
    # campaign so far, then who's new and what waits.
    assert summary["headline"] == "Wed 16 Dec: 1 sent, 1 new accept, 0 new replies."
    assert summary["table"] == {
        "columns": ["", "Sent", "Accepted", "Rate", "Replied", "Reply rate"],
        # That day, then last week (Monday to Sunday); a campaign that started this week has
        # no last week, so no row of zeros.
        "rows": [["Wed 16 Dec", "1", "1", "100%", "0", "0%"]],
    }
    assert summary["sections"] == [
        {
            "heading": "New accepts",
            "items": [
                {
                    "text": "Ada | Lovelace",
                    "url": "https://www.linkedin.com/in/person-1",
                    "label": "Profile",
                }
            ],
        },
        {
            "heading": "Campaign",
            "items": [
                {"text": line, "url": None, "label": None}
                for line in (
                    "Total since 14 Dec: 3 sent, 1 accepted (33%), 0 replied (0% of accepted).",
                    "1 waits to go out, 1 waits for an answer, none left to ask.",
                    "Queued 2 today.",
                )
            ],
        },
    ]
    nobody = {"requests": [], "tagged": 2, "left": 2}
    empty = campaign.summary(TAG, nobody, notes={"queued": 0}, zone=zone, now=wednesday)
    assert empty["headline"] == "Wed 16 Dec: 0 sent, 0 new accepts, 0 new replies."
    assert empty["table"]["rows"] == [["Wed 16 Dec", "0", "0", "–", "0", "–"]]
    assert empty["sections"] == [
        {
            "heading": "Campaign",
            "items": [
                {"text": line, "url": None, "label": None}
                for line in (
                    "Nothing has gone out yet.",
                    "Nothing waits to go out, 2 left to ask.",
                    "Queued none today.",
                )
            ],
        }
    ]
    # A weekend's summary is posted too: nothing goes out, but people accept and reply.
    friday = MONDAY - timedelta(days=3)
    weekend = {
        "requests": [
            {
                "status": "accepted",
                "sent_at": friday,
                "settled_at": friday + timedelta(days=1),
                "replied_at": None,
                "queued_at": friday,
                "name": "Ada",
                "slug": None,
            },
            {
                "status": "sent",
                "sent_at": MONDAY - timedelta(days=4),
                "settled_at": None,
                "replied_at": None,
                "queued_at": friday,
                "name": "Bo",
                "slug": None,
            },
            {
                "status": "sent",
                "sent_at": MONDAY - timedelta(days=10),
                "settled_at": None,
                "replied_at": None,
                "queued_at": friday,
                "name": "Cy",
                "slug": None,
            },
        ],
        "tagged": 3,
        "left": 0,
    }
    saturday = campaign.summary(
        TAG, weekend, notes={}, zone=zone, now=friday + timedelta(days=1, hours=8)
    )
    assert saturday["headline"] == "Sat 12 Dec: 0 sent, 1 new accept, 0 new replies."
    # On Monday, last week is the week the Friday was in.
    monday = campaign.summary(
        TAG, weekend, notes={}, zone=zone, now=friday + timedelta(days=3, hours=-1)
    )
    assert monday["table"]["rows"] == [
        ["Mon 14 Dec", "0", "0", "–", "0", "–"],
        ["Week of 7 Dec", "2", "1", "50%", "0", "0%"],
    ]
    # Last week runs Monday to Sunday; the total counts from the first request.
    assert saturday["table"]["rows"][1] == ["Week of 30 Nov", "1", "0", "0%", "0", "–"]
    assert saturday["sections"][-1]["items"][0]["text"] == (
        "Total since 4 Dec: 3 sent, 1 accepted (33%), 0 replied (0% of accepted)."
    )


async def test_people_the_campaign_can_t_ask_aren_t_left_to_ask(collection_db):
    """Someone asked by another campaign or connected already is never queued, so the report
    doesn't count them as left: the run that queues nobody doesn't say people wait."""

    f = await fixture(collection_db)
    await sending_on(f)
    await tagged(f, 1, fit=4)
    assert (await top_up(f, uuid4()))["queued"] == 1
    connected = await tagged(f, 2, fit=3)
    await tagged(f, 3, fit=2)
    async with f.db.pool.acquire() as conn:
        await records.set_relationship(
            conn, f.project.id, connected, USER, "connected", set_by="test"
        )
        found = await campaign.results(conn, f.project.id, uuid4(), TAG, USER)
    assert (found["tagged"], found["left"]) == (3, 1)
    line = campaign.headline(campaign.counts(found["requests"]), found["tagged"], found["left"])
    assert line.endswith(
        "1 of the 3 people with this tag are left to ask (2 can't be: asked before, already "
        "connected or taken out)."
    )
    one = {"asked": 1, "sent": 1, "accepted": 0, "replied": 0, "answer": 1, "waiting": 0}
    assert campaign.headline(one, 1, 0).startswith(
        "So far 1 request sent, 0 accepted (0%), 0 replied (– of accepted, 0% of sent)."
    )
    # The one left is the one a top-up queues; then nobody is.
    assert (await top_up(f, uuid4()))["queued"] == 1
    async with f.db.pool.acquire() as conn:
        assert (await campaign.results(conn, f.project.id, uuid4(), TAG, USER))["left"] == 0


async def test_a_campaign_s_report_has_its_own_path_per_tag_and_campaign():
    first = UUID("a13c94f6-7399-489b-ae43-69e5ad126df8")
    assert campaign.report_path(TAG, first) == (
        "people/linkedin-campaigns/universe-in-house-ta-frac-ta-a13c94.md"
    )
    assert campaign.report_path("!!!", first) == "people/linkedin-campaigns/tag-a13c94.md"


# The daily run, activity by activity, as the Temporal workflow calls them.


async def campaign_run(f, *, by: str, **inputs) -> str:
    workflow_id = (
        await f.db.pool.fetchval("SELECT id FROM workflows WHERE key=$1", campaign.KEY) or uuid4()
    )
    await f.db.pool.execute(
        """INSERT INTO workflows (id,key,title,executor,definition_repo_id,
                definition_path,current_commit_sha,version_label,definition)
           VALUES ($1,$2,$2,$2,'registry/workflows','c.json',$3,'1','{}')
           ON CONFLICT (id) DO NOTHING""",
        workflow_id,
        campaign.KEY,
        "d" * 40,
    )
    run_id = uuid4()
    await f.db.pool.execute(
        """INSERT INTO workflow_runs
           (id,project_id,workflow_id,executor,definition_commit_sha,temporal_workflow_id,
            thread_id,generation,fencing_token,status,lease_active,started_by_clerk_user_id,input)
           VALUES ($1,$2,$3,$4,$5,$6,$7,1,1,'pending',false,$8,$9::jsonb)""",
        run_id,
        f.project.id,
        workflow_id,
        campaign.KEY,
        "d" * 40,
        f"{campaign.KEY}:{run_id}",
        str(run_id),
        by,
        json.dumps({"project_id": str(f.project.id), **inputs}),
    )
    return str(run_id)


async def run_through(acts, run_id: str) -> dict:
    """What LinkedInCampaignWorkflow does, called directly."""

    await acts.campaign_prepare(run_id)
    queued = await acts.campaign_top_up(run_id)
    accepted = await acts.campaign_accepted(run_id)
    notes = {**queued, "accepted": accepted.get("accepted", 0)}
    await acts.campaign_publish({"run_id": run_id, "notes": notes})
    return notes


async def test_a_teammate_runs_the_campaign_on_the_account_owner_s_linkedin(
    collection_db, no_temporal
):
    f = await fixture(collection_db)
    await f.db.grant_project_membership(project_id=f.project.id, clerk_user_id=TEAMMATE)
    await sending_on(f)
    best = await tagged(f, 1, fit=4)
    run_id = await campaign_run(f, by=TEAMMATE, tag=TAG, note=NOTE, account=USER)
    acts = LinkedInCampaignActivities(
        database=f.db,
        storage=f.storage,
        settings=f.store.settings,
        cipher=f.cipher,
        cloud=InviteCloud(f.db),
        router=None,
    )

    notes = await run_through(acts, run_id)

    assert notes["queued"] == 1 and not notes["refused"]
    # The request waits in the account owner's line, sent by their own sending run.
    row = await f.db.pool.fetchrow(
        "SELECT q.member, q.note, b.campaign_id, b.tag FROM linkedin_requests q "
        "JOIN linkedin_request_batches b ON b.id = q.batch_id WHERE q.record_id = $1",
        best,
    )
    unsaved = campaign.campaign_of(SimpleNamespace(project_id=f.project.id), USER, TAG)
    assert dict(row) == {"member": USER, "note": NOTE, "campaign_id": unsaved, "tag": TAG}
    assert [s[2] for s in STARTED] == [USER]
    # The report is in Files, and the run says what it did.
    path = campaign.report_path(TAG, unsaved)
    tree = f.storage.repo.trees[f.storage.repo.head]
    report = tree[path][1].decode()
    assert "So far 0 requests sent, 0 accepted (–). 1 wait to go out" in report
    state = await f.db.pool.fetchrow(
        "SELECT status, artifact_path, result_summary FROM workflow_runs WHERE id=$1",
        UUID(run_id),
    )
    assert state["status"] == "succeeded" and state["artifact_path"] == path
    assert state["result_summary"].startswith(f"Queued 1 request to {TAG}. So far 0 requests")

    # A retried top-up repeats the same batch: nobody is asked twice.
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_request_batches") == 1


async def test_runs_started_by_hand_on_one_tag_are_one_campaign(collection_db, no_temporal):
    """An unsaved run is the campaign of its project, account and tag, so a second run started
    by hand counts the requests the first one queued instead of reporting none."""

    f = await fixture(collection_db)
    await sending_on(f)
    await tagged(f, 1, fit=4)
    acts = LinkedInCampaignActivities(
        database=f.db,
        storage=f.storage,
        settings=f.store.settings,
        cipher=f.cipher,
        cloud=InviteCloud(f.db),
        router=None,
    )
    first = await campaign_run(f, by=USER, tag=TAG, note=NOTE)
    assert (await run_through(acts, first))["queued"] == 1

    second = await campaign_run(f, by=USER, tag=TAG, note=NOTE)
    assert (await run_through(acts, second))["queued"] == 0

    unsaved = campaign.campaign_of(SimpleNamespace(project_id=f.project.id), USER, TAG)
    tree = f.storage.repo.trees[f.storage.repo.head]
    report = tree[campaign.report_path(TAG, unsaved)][1].decode()
    assert "1 wait to go out, 0 wait for an answer, 0 of the 1 people" in report
    # Another tag, or another member's LinkedIn, is another campaign.
    project = SimpleNamespace(project_id=f.project.id)
    assert campaign.campaign_of(project, USER, TAG) != campaign.campaign_of(project, USER, "x")
    assert campaign.campaign_of(project, USER, TAG) != campaign.campaign_of(project, TEAMMATE, TAG)
    # A saved workflow is its own campaign, whatever its tag.
    saved = uuid4()
    assert (
        campaign.campaign_of(
            SimpleNamespace(project_id=f.project.id, project_workflow_id=saved), USER, TAG
        )
        == saved
    )


async def test_a_saved_campaign_posts_its_summary_to_its_slack_channels(collection_db, no_temporal):
    f = await fixture(collection_db)
    await sending_on(f)
    await tagged(f, 1, fit=4)
    run_id = await campaign_run(f, by=USER, tag=TAG, note=NOTE)
    # Where the summary goes is pinned on the run from its saved workflow.
    await f.db.pool.execute(
        "UPDATE workflow_runs SET summary_destinations = $2::jsonb WHERE id = $1",
        UUID(run_id),
        json.dumps(
            [{"provider_key": "messaging.slack", "channel_id": "C0CRUVO", "channel_name": "cruvo"}]
        ),
    )
    acts = LinkedInCampaignActivities(
        database=f.db,
        storage=f.storage,
        settings=f.store.settings,
        cipher=f.cipher,
        cloud=InviteCloud(f.db),
        router=None,
    )
    await run_through(acts, run_id)

    saved = await f.db.pool.fetchval(
        "SELECT run_summary FROM workflow_runs WHERE id = $1", UUID(run_id)
    )
    summary = json.loads(saved) if isinstance(saved, str) else saved
    assert summary["headline"].endswith("0 new replies.")
    assert summary["sections"][-1] == {
        "heading": "Campaign",
        "items": [
            {"text": line, "url": None, "label": None}
            for line in (
                "Nothing has gone out yet.",
                "1 waits to go out, none left to ask.",
                "Queued 1 today.",
            )
        ],
    }
    posts = await f.db.pool.fetch(
        "SELECT channel_id, status FROM run_summary_posts WHERE run_id = $1", UUID(run_id)
    )
    assert [dict(p) for p in posts] == [{"channel_id": "C0CRUVO", "status": "pending"}]
    # The campaign says it writes a summary, so its channels can be picked.
    assert run_summaries.supported({"executor": campaign.KEY})
    from tin_lite.db import SUMMARY_SUPPORTED_SQL

    assert await f.db.pool.fetchval(
        f"SELECT {SUMMARY_SUPPORTED_SQL} FROM (SELECT $1::jsonb AS definition) AS workflows",  # noqa: S608 - a constant
        json.dumps({"executor": campaign.KEY}),
    )


async def test_the_account_owner_s_switch_still_decides(collection_db, no_temporal):
    f = await fixture(collection_db)
    await f.db.grant_project_membership(project_id=f.project.id, clerk_user_id=TEAMMATE)
    async with f.db.pool.acquire() as conn:
        await requests.set_sending(conn, f.project.id, USER, enabled=False)
    await tagged(f, 1, fit=4)
    run_id = await campaign_run(f, by=TEAMMATE, tag=TAG, account=USER)
    acts = LinkedInCampaignActivities(
        database=f.db,
        storage=f.storage,
        settings=f.store.settings,
        cipher=f.cipher,
        cloud=InviteCloud(f.db),
        router=None,
    )
    notes = await run_through(acts, run_id)
    assert notes["queued"] == 0
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_requests") == 0
    summary = await f.db.pool.fetchval(
        "SELECT result_summary FROM workflow_runs WHERE id=$1", UUID(run_id)
    )
    assert summary.startswith(f"Queued nobody new to {TAG} today.")


async def test_the_workflow_runs_each_step_once_and_keeps_only_counts_in_history():
    from temporalio import activity
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Replayer, Worker

    from tin_lite.workflows import LinkedInCampaignWorkflow

    calls = []

    @activity.defn(name="linkedin_campaign_prepare")
    async def prepare(run_id):
        calls.append("prepare")

    @activity.defn(name="linkedin_campaign_top_up")
    async def top_up_(run_id):
        calls.append("top_up")
        return {"queued": 3, "refused": None}

    @activity.defn(name="linkedin_campaign_accepted")
    async def accepted(run_id):
        calls.append("accepted")
        return {"outcome": "read", "accepted": 2}

    @activity.defn(name="linkedin_campaign_conversations")
    async def conversations(control):
        calls.append(("conversations", control["read"]))
        return {"outcome": "read", "reason": None, "more": control["read"] == 0}

    @activity.defn(name="linkedin_campaign_messages")
    async def messages(control):
        calls.append(("messages", control["read"]))
        return {"outcome": "stopped", "reason": "rate_limited", "more": True}

    @activity.defn(name="linkedin_campaign_publish")
    async def publish(control):
        calls.append(("publish", control["notes"]))

    @activity.defn(name="linkedin_campaign_failure")
    async def failure(argument):
        raise AssertionError("The run must not fail")

    run_id = str(uuid4())
    async with await WorkflowEnvironment.start_time_skipping() as env:
        queue = f"campaign-{uuid4()}"
        async with Worker(
            env.client,
            task_queue=queue,
            workflows=[LinkedInCampaignWorkflow],
            activities=[prepare, top_up_, accepted, conversations, messages, publish, failure],
        ):
            handle = await env.client.start_workflow(
                LinkedInCampaignWorkflow.run,
                run_id,
                id=f"{campaign.KEY}:{run_id}",
                task_queue=queue,
            )
            await handle.result()
            history = await handle.fetch_history()
    await Replayer(workflows=[LinkedInCampaignWorkflow]).replay_workflow(history)
    assert calls == [
        "prepare",
        "top_up",
        "accepted",
        ("conversations", 0),
        ("conversations", 1),
        ("messages", 0),
        (
            "publish",
            {"queued": 3, "refused": None, "accepted": 2, "inbox_unread": "rate_limited"},
        ),
    ]
    # Neither the tag nor the note reaches Temporal.
    text = history.to_json()
    assert TAG not in text and NOTE not in text


async def test_untiered_people_of_one_fit_go_after_tier_01_then_tier_02(collection_db):
    f = await fixture(collection_db)
    await sending_on(f, daily_cap=25)
    none = await tagged(f, 1)
    second = await tagged(f, 2)
    first = await tagged(f, 3)
    best = await tagged(f, 4, fit=4)
    async with f.db.pool.acquire() as conn:
        await records.add_tags(conn, f.project.id, [second], ["tier 02"], member=USER)
        await records.add_tags(conn, f.project.id, [first, best], ["Tier 01"], member=USER)
        # A tag that only starts like a tier doesn't count as one.
        await records.add_tags(conn, f.project.id, [none], ["tier 1 accounts"], member=USER)

    batch = await top_up(f, uuid4())

    # ICP fit still leads; the tier orders the rest.
    rows = await queued(f, batch["batch_id"])
    assert [r["record_id"] for r in rows] == [best, first, second, none]


class InboxCloud(InviteCloud):
    """The LinkedIn sandbox for the inbox: the conversations it lists and each one's messages."""

    def __init__(self, db, *, conversations=(), messages=None, refuse=None):
        super().__init__(db)
        self.conversations, self.messages, self.refuse = list(conversations), messages or {}, refuse

    async def engagement(self, conn, *, execution_key, run_id, session, packet, seconds=270):
        if packet["kind"] == "linkedin_inbox_conversations":
            self.calls.append(packet)
            if self.refuse:
                from tin_lite.connection_collection import CollectionError

                raise CollectionError(self.refuse)
            now = datetime.now(UTC).isoformat()
            return {"conversations": self.conversations, "pages": 1, "skipped": 0, "read_at": now}
        if packet["kind"] == "linkedin_inbox_messages":
            self.calls.append(packet)
            return {
                "conversations": [
                    {"id": cid, "messages": self.messages.get(cid, [])}
                    for cid in packet["conversation_ids"]
                ],
                "read_at": datetime.now(UTC).isoformat(),
            }
        return await super().engagement(
            conn,
            execution_key=execution_key,
            run_id=run_id,
            session=session,
            packet=packet,
            seconds=seconds,
        )


def thread(cid: str, index: int | None, when: datetime, *, group=False, slug_only=False) -> dict:
    """A conversation with a person (person-<index> on LinkedIn), or with a stranger."""

    person = (
        {"member": None if slug_only else member(index), "slug": f"person-{index}"}
        if index is not None
        else {"member": member(999), "slug": "stranger"}
    )
    people = [{**person, "name": f"Person {index}"}]
    if group:
        people.append({"member": member(998), "slug": "other", "name": "Other"})
    return {
        "id": cid,
        "url": f"https://www.linkedin.com/messaging/thread/{cid}/",
        "group_chat": group,
        "participants": people,
        "last_activity_at": when.isoformat(),
    }


def said(mid: str, when: datetime, direction="inbound") -> dict:
    return {"id": mid, "created_at": when.isoformat(), "direction": direction, "body": "Hi"}


async def test_who_replied_is_read_from_the_campaign_people_s_threads(collection_db, no_temporal):
    f = await fixture(collection_db)
    await sending_on(f, daily_cap=25)
    people = [await tagged(f, i, fit=4 - i / 10) for i in range(1, 7)]
    first = await campaign_run(f, by=USER, tag=TAG, note=NOTE)
    acts = LinkedInCampaignActivities(
        database=f.db,
        storage=f.storage,
        settings=f.store.settings,
        cipher=f.cipher,
        cloud=InviteCloud(f.db),
        router=None,
    )
    assert (await acts.campaign_top_up(first))["queued"] == 6
    now = datetime.now(UTC)
    sent_at = now - timedelta(days=3)
    for record_id, status in zip(
        people, ("accepted", "accepted", "sent", "accepted", "queued", "accepted"), strict=True
    ):
        await f.db.pool.execute(
            "UPDATE linkedin_requests SET status = $2, "
            "sent_at = CASE WHEN $2 <> 'queued' THEN $3::timestamptz END, "
            "settled_at = CASE WHEN $2 = 'accepted' THEN $3::timestamptz + interval '1 day' END "
            "WHERE record_id = $1",
            record_id,
            status,
            sent_at,
        )
    day = timedelta(days=1)
    cloud = InboxCloud(
        f.db,
        conversations=[
            # Person 1 wrote back after the request: replied.
            thread("2-one", 1, now - day),
            # Person 2 wrote before the request went out, and only the member wrote since.
            thread("2-two", 2, now - day),
            # Person 3 wrote, but in a group chat.
            thread("2-three", 3, now - day, group=True),
            # Person 6 accepted: LinkedIn shows the request's note as their message.
            thread("2-six", 6, now - day),
            # Person 4 is known in the thread by slug only, and replied.
            thread("2-four", 4, now - 2 * day, slug_only=True),
            # Nobody of the campaign's: its messages aren't read.
            thread("2-stranger", None, now - day),
        ],
        messages={
            "2-one": [said("m1", now - 2 * day, "outbound"), said("m2", now - day)],
            "2-two": [said("m3", now - 5 * day), said("m4", now - day, "outbound")],
            "2-four": [said("m5", now - 2 * day)],
            "2-six": [{**said("m6", now - day), "body": f"  {NOTE} "}],
        },
    )
    acts.cloud = cloud
    run_id = await campaign_run(f, by=USER, tag=TAG)

    read = await acts.campaign_conversations({"run_id": run_id, "read": 0})
    assert read["outcome"] == "read" and read["more"] is False
    # The window starts at the campaign's first request, inside the last two weeks.
    assert cloud.calls[0]["since_ms"] == int(sent_at.timestamp() * 1000)
    read = await acts.campaign_messages({"run_id": run_id, "read": 0})
    assert read["outcome"] == "read" and read["more"] is False
    assert sorted(cloud.calls[1]["conversation_ids"]) == ["2-four", "2-one", "2-six", "2-two"]
    # A retry reads nothing again.
    assert (await acts.campaign_messages({"run_id": run_id, "read": 0}))["messages"] == 6
    assert len(cloud.calls) == 2

    async with f.db.pool.acquire() as conn:
        found = await campaign.results(
            conn,
            f.project.id,
            campaign.campaign_of(SimpleNamespace(project_id=f.project.id), USER, TAG),
            TAG,
            USER,
        )
    replied = {r["record_id"] for r in found["requests"] if r["replied_at"]}
    assert replied == {people[0], people[3]}
    numbers = campaign.counts(found["requests"])
    assert (numbers["sent"], numbers["accepted"], numbers["replied"]) == (5, 4, 2)
    zone = ZoneInfo("UTC")
    text = campaign.render(TAG, found, notes={}, now=now, zone=zone)
    assert (
        "So far 5 requests sent, 4 accepted (80%), 2 replied (50% of accepted, 40% of sent)."
        in text
    )
    assert f"| {sent_at:%Y-%m-%d} | 5 | 4 | 80% | 2 | 50% |" in text
    # An hour after the last reply.
    at = max(r["replied_at"] for r in found["requests"] if r["replied_at"]) + timedelta(hours=1)
    summary = campaign.summary(TAG, found, notes={"queued": 0}, zone=zone, now=at)
    assert run_summaries.parse(summary) == summary
    assert summary["sections"][-1]["items"][0]["text"].endswith(
        ": 5 sent, 4 accepted (80%), 2 replied (50% of accepted)."
    )
    # Who replied since, newest reply first, linked to their LinkedIn profile.
    assert summary["sections"][0]["heading"] == "New replies"
    assert summary["headline"].endswith(
        f"{len(summary['sections'][0]['items'])} new repl"
        f"{'y' if len(summary['sections'][0]['items']) == 1 else 'ies'}."
    )
    assert summary["sections"][0]["items"][0]["url"] == "https://www.linkedin.com/in/person-1"


async def test_a_campaign_reads_no_inbox_before_a_request_went_out(collection_db, no_temporal):
    f = await fixture(collection_db)
    await sending_on(f)
    await tagged(f, 1, fit=4)
    run_id = await campaign_run(f, by=USER, tag=TAG)
    cloud = InboxCloud(f.db)
    acts = LinkedInCampaignActivities(
        database=f.db,
        storage=f.storage,
        settings=f.store.settings,
        cipher=f.cipher,
        cloud=cloud,
        router=None,
    )
    await acts.campaign_top_up(run_id)
    assert (await acts.campaign_conversations({"run_id": run_id, "read": 0}))["outcome"] == (
        "nothing"
    )
    assert (await acts.campaign_messages({"run_id": run_id, "read": 0}))["more"] is False
    assert cloud.calls == []


async def test_an_inbox_linkedin_refuses_leaves_replies_as_they_were(collection_db, no_temporal):
    f = await fixture(collection_db)
    await sending_on(f)
    person = await tagged(f, 1, fit=4)
    run_id = await campaign_run(f, by=USER, tag=TAG)
    acts = LinkedInCampaignActivities(
        database=f.db,
        storage=f.storage,
        settings=f.store.settings,
        cipher=f.cipher,
        cloud=InboxCloud(f.db, refuse="rate_limited"),
        router=None,
    )
    await acts.campaign_prepare(run_id)
    await acts.campaign_top_up(run_id)
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET status = 'accepted', sent_at = now() - interval '1 day' "
        "WHERE record_id = $1",
        person,
    )
    read = await acts.campaign_conversations({"run_id": run_id, "read": 0})
    assert read["outcome"] == "stopped" and read["reason"] == "rate_limited"
    await acts.campaign_publish(
        {"run_id": run_id, "notes": {"queued": 1, "inbox_unread": read["reason"]}}
    )
    status = await f.db.pool.fetchval("SELECT status FROM workflow_runs WHERE id=$1", UUID(run_id))
    assert status == "succeeded"
    saved = await f.db.pool.fetchval(
        "SELECT run_summary FROM workflow_runs WHERE id = $1", UUID(run_id)
    )
    summary = json.loads(saved) if isinstance(saved, str) else saved
    assert summary["sections"][-1]["items"][-1] == {
        "text": campaign.INBOX_UNREAD,
        "url": None,
        "label": None,
    }


async def test_a_campaign_with_a_daily_share_leaves_the_rest_of_the_day_to_another(
    collection_db,
):
    f = await fixture(collection_db)
    await sending_on(f, daily_cap=20)
    for index in range(1, 9):
        await tagged(f, index, fit=4)
    first, second = uuid4(), uuid4()
    # Past the member's first week, so the full daily cap applies.
    later = MONDAY + timedelta(days=14)

    batch = await top_up(f, first, now=later, per_day=3)
    assert batch["queued"] == 3
    # Its own three still wait: nothing more until they go.
    assert await top_up(f, first, now=later, per_day=3) is None
    # The other campaign still finds room in the member's day.
    other = await top_up(f, second, now=later, per_day=3)
    assert other is not None and other["queued"] == 3
