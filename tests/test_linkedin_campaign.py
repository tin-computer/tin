"""LinkedIn campaigns (outreach.linkedin_campaign): requests to one People tag, a few a day.

Real migrations and SQL in a disposable database; no LinkedIn.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_linkedin_engagers import fixture, member
from test_linkedin_requests_flow import STARTED, recorded_start

from tin_lite import linkedin_campaign as campaign
from tin_lite import linkedin_requests as requests
from tin_lite import people_records as records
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


async def top_up(f, campaign: UUID, *, now=MONDAY, note=NOTE, request_id=None):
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
        found = await campaign.results(conn, f.project.id, campaign_id, TAG)
    assert found["tagged"] == 5
    numbers = campaign.counts(found["requests"])
    assert numbers == {"asked": 4, "sent": 3, "accepted": 1, "answer": 1, "waiting": 1}
    zone = ZoneInfo("Europe/Istanbul")
    assert campaign.by_day(found["requests"], zone) == [
        ("2026-12-15", 1, 0),
        ("2026-12-14", 2, 1),
    ]
    text = campaign.render(TAG, found, notes={}, now=tuesday, zone=zone)
    assert "# LinkedIn campaign: universe: In-house TA/Frac-TA" in text
    assert (
        "So far 3 requests sent, 1 accepted (33%). 1 wait to go out, 1 wait for an answer, "
        "1 of the 5 people with this tag aren't asked yet."
    ) in text
    assert "| 2026-12-14 | 2 | 1 | 50% |" in text
    # A name can't break the table.
    assert "| Ada / Lovelace | accepted | 2026-12-14 | 2026-12-15 |" in text
    assert campaign.sentence(TAG, {"queued": 2, "headline": "So far."}) == (
        "Queued 2 requests to universe: In-house TA/Frac-TA. So far."
    )


async def test_a_campaign_s_report_has_its_own_path_per_tag_and_campaign():
    first = UUID("a13c94f6-7399-489b-ae43-69e5ad126df8")
    assert campaign.report_path(TAG, first) == (
        "people/linkedin-campaigns/universe-in-house-ta-frac-ta-a13c94.md"
    )
    assert campaign.report_path("!!!", first) == "people/linkedin-campaigns/tag-a13c94.md"
