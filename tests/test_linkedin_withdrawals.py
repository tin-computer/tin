"""Connection requests nobody answered in three weeks are withdrawn, and their people held back
until LinkedIn takes a new request.

Real migrations and SQL in a disposable database; the LinkedIn sandbox is synthetic.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest
from test_campaign_run import REQUEST, a_run, campaign, join
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_leads import lead
from test_linkedin_accepts import settings as ops_settings
from test_linkedin_campaign import TAG, sending_on
from test_linkedin_engagers import fixture, member
from test_linkedin_per_member import TEAMMATE, add_teammate
from test_linkedin_profile_viewers import viewers_run
from test_linkedin_requests_flow import client, sender

from tin_lite import campaign_run as cr
from tin_lite import campaigns, ops_watch
from tin_lite import linkedin_requests as requests
from tin_lite import outreach_numbers as numbers
from tin_lite import people_records as records
from tin_lite.connection_collection import CollectionError

pytestmark = pytest.mark.asyncio


class Cloud:
    """The LinkedIn sandbox for withdrawing: answers each invitation as told."""

    def __init__(self, db, *, outcomes=None, stopped=None, reach=None, error=None):
        self.db, self.outcomes, self.stopped = db, outcomes or {}, stopped
        self.reach, self.error = reach, error
        self.calls, self.cleaned = [], []

    async def engagement(self, conn, *, execution_key, run_id, session, packet, seconds=270):
        assert packet["kind"] == "linkedin_withdraw" and session["cookies"]
        self.calls.append(packet["requests"])
        await self.db.save_effect_progress(
            conn, execution_key=execution_key, result={"sandbox_id": f"sandbox-{len(self.calls)}"}
        )
        if self.error:
            raise self.error
        return {
            "requests": [
                {
                    "invitation": item["invitation"],
                    "outcome": self.outcomes.get(item["member"], "withdrawn"),
                }
                for item in packet["requests"][: self.reach]
            ],
            "stopped": self.stopped,
        }

    async def cleanup(self, sandbox_id):
        self.cleaned.append(sandbox_id)


async def out(f, index: int, *, days: float, invitation: bool = True) -> UUID:
    """A lead the member asked `days` ago who hasn't answered."""

    record_id = await lead(f, index)
    batch_id, sent = uuid4(), datetime.now(UTC) - timedelta(days=days)
    await f.db.pool.execute(
        "INSERT INTO linkedin_request_batches (id, project_id, member, status) "
        "VALUES ($1, $2, $3, 'approved')",
        batch_id,
        f.project.id,
        USER,
    )
    await f.db.pool.execute(
        """INSERT INTO linkedin_requests (id, project_id, batch_id, record_id, member, target,
               status, queued_at, attempted_at, sent_at, invitation)
           VALUES ($1, $2, $3, $4, $5, $6, 'sent', $7, $7, $7, $8)""",
        uuid4(),
        f.project.id,
        batch_id,
        record_id,
        USER,
        member(index),
        sent,
        f"urn:li:fsd_invitation:{index}" if invitation else None,
    )
    return record_id


async def request(f, record_id):
    return await f.db.pool.fetchrow(
        "SELECT * FROM linkedin_requests WHERE record_id = $1", record_id
    )


async def pickable(f, record_id) -> bool:
    async with f.db.pool.acquire() as conn:
        return record_id in await requests.pickable(conn, f.project.id, USER)


async def withdraw(f, cloud, *, run=None, read=0) -> dict:
    return await sender(f, cloud).withdraw({"run_id": run or await a_run(f), "read": read})


async def test_only_old_requests_go_and_their_people_wait_before_being_asked_again(
    collection_db,
):
    f = await fixture(collection_db)
    await sending_on(f)
    old, older = await out(f, 1, days=22), await out(f, 2, days=40)
    recent, no_id = await out(f, 3, days=20), await out(f, 4, days=40, invitation=False)
    cloud = Cloud(f.db)
    assert await withdraw(f, cloud) == {"withdrawn": 2, "more": False}
    # The oldest first, each by the ID LinkedIn gave it, and only those Tin has one for.
    assert cloud.calls == [
        [
            {"member": member(2), "invitation": "urn:li:fsd_invitation:2"},
            {"member": member(1), "invitation": "urn:li:fsd_invitation:1"},
        ]
    ]
    for record_id in (old, older):
        row = await request(f, record_id)
        assert row["status"] == "not_pending" and row["withdrawn_at"]
        assert not await pickable(f, record_id)
    assert [(await request(f, r))["status"] for r in (recent, no_id)] == ["sent", "sent"]
    # Nothing is left to withdraw, so LinkedIn isn't opened again.
    await withdraw(f, cloud)
    assert len(cloud.calls) == 1

    # Three weeks later LinkedIn takes a new request, so they can be chosen again.
    for days, again in ((requests.REASK_DAYS - 1, False), (requests.REASK_DAYS + 1, True)):
        await f.db.pool.execute(
            "UPDATE linkedin_requests SET withdrawn_at = now() - make_interval(days => $2) "
            "WHERE record_id = $1",
            old,
            days,
        )
        assert await pickable(f, old) is again
    assert not await pickable(f, older)


async def test_what_linkedin_shows_settles_each_request(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    accepted, gone, stuck = [await out(f, i, days=30) for i in (1, 2, 3)]
    cloud = Cloud(
        f.db, outcomes={member(1): "connected", member(2): "gone", member(3): "uncertain"}
    )
    assert (await withdraw(f, cloud))["withdrawn"] == 0
    assert (await request(f, accepted))["status"] == "accepted"
    # Declined or taken back by hand: not Tin's withdrawal, so they are never asked again.
    row = await request(f, gone)
    assert row["status"] == "not_pending" and row["withdrawn_at"] is None
    assert (await request(f, stuck))["status"] == "sent"

    # The one LinkedIn kept waits a few days. If it is gone by then, Tin's try withdrew it.
    await withdraw(f, cloud)
    assert len(cloud.calls) == 1
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET withdraw_tried_at = now() - interval '4 days' "
        "WHERE record_id = $1",
        stuck,
    )
    cloud.outcomes = {member(3): "gone"}
    assert (await withdraw(f, cloud))["withdrawn"] == 1
    assert (await request(f, stuck))["withdrawn_at"]


async def test_a_withdrawn_request_stays_counted_and_asking_again_is_another(collection_db):
    """What the page, the posts and the weekly update say (outreach_numbers.py) doesn't move
    when a request is withdrawn, and a later request to the same person is its own."""

    f = await fixture(collection_db)
    await sending_on(f)
    first = await campaign(f, "Founders", [REQUEST])
    second = await campaign(f, "Second try", [REQUEST])
    one, late = await out(f, 1, days=30), await out(f, 2, days=30)
    await f.db.pool.execute("UPDATE linkedin_request_batches SET campaign_id = $1", first)
    await join(f, first, one, late)

    async def counted():
        now = datetime.now(UTC)
        async with f.db.pool.acquire() as conn:
            lines = await numbers.of_campaigns(conn, f.project.id, [first, second], now)
            assert await numbers.disagreements(conn, f.project.id, now) == []
            return lines, await numbers.leads(conn, f.project.id)

    before, _ = await counted()
    assert before[first]["acceptance"] == {"rate": 0.0, "count": 0, "of": 2}
    # One is withdrawn; the other turns out to have accepted, which LinkedIn gives no date for.
    await withdraw(f, Cloud(f.db, outcomes={member(2): "connected"}))
    after, leads = await counted()
    assert (after[first]["sent"], after[first]["people"]) == (2, 2)
    assert after[first]["acceptance"] == {"rate": 0.5, "count": 1, "of": 2}
    assert [lead["person"] for lead in leads] == [late]
    row = await request(f, late)
    assert row["accepted_at"] is None and row["settled_at"]
    # The connections list dates it on its next read.
    accepted = row["sent_at"] + timedelta(days=3)
    async with f.db.pool.acquire() as conn:
        assert await requests.date_accepts(conn, f.project.id, USER, {late: accepted}) == 1
    assert (await request(f, late))["accepted_at"] == accepted

    # Three weeks on, another campaign asks the withdrawn person again.
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET withdrawn_at = now() - interval '30 days' "
        "WHERE withdrawn_at IS NOT NULL"
    )
    async with f.db.pool.acquire() as conn:
        await campaigns.leave(conn, f.project.id, [one], "undeliverable")
    assert await join(f, second, one) == {str(one): "enrolled"}
    batch_id = uuid4()
    await f.db.pool.execute(
        "INSERT INTO linkedin_request_batches (id, project_id, member, status, campaign_id) "
        "VALUES ($1, $2, $3, 'approved', $4)",
        batch_id,
        f.project.id,
        USER,
        second,
    )
    await f.db.pool.execute(
        """INSERT INTO linkedin_requests (id, project_id, batch_id, record_id, member, target,
               status, queued_at, attempted_at, sent_at)
           VALUES ($1, $2, $3, $4, $5, $6, 'sent', now(), now(), now())""",
        uuid4(),
        f.project.id,
        batch_id,
        one,
        USER,
        member(1),
    )
    again, _ = await counted()
    assert (again[first]["sent"], again[second]["sent"]) == (2, 1)
    assert again[second]["acceptance"] is None


async def test_a_tag_campaign_never_asks_a_withdrawn_person_again_by_itself(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    asked, fresh = await out(f, 1, days=30), await lead(f, 2, tag=TAG)
    async with f.db.pool.acquire() as conn:
        await records.add_tags(conn, f.project.id, [asked], [TAG], member=USER)
    cid = await campaign(f, "Founders", [REQUEST])
    await f.db.pool.execute("UPDATE linkedin_request_batches SET campaign_id = $1", cid)
    await withdraw(f, Cloud(f.db))
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET withdrawn_at = now() - interval '60 days'"
    )
    async with f.db.pool.acquire() as conn:
        people, _ = await requests._campaign_people(conn, f.project.id, USER, TAG)
    assert people == [fresh]
    # A member still can.
    assert await pickable(f, asked)


async def test_a_day_withdraws_a_bounded_number(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    for i in range(1, 35):
        await out(f, i, days=30)
    cloud, run = Cloud(f.db), await a_run(f)
    answers = [await withdraw(f, cloud, run=run, read=n) for n in range(4)]
    assert [a["withdrawn"] for a in answers] == [12, 12, 6, 0]
    assert [a["more"] for a in answers] == [True, True, False, False]
    # A repeat of a read already done doesn't open LinkedIn again, nor does another run today.
    assert (await withdraw(f, cloud, run=run, read=0))["withdrawn"] == 0
    assert (await withdraw(f, cloud))["withdrawn"] == 0
    assert len(cloud.calls) == 3


async def test_nothing_is_withdrawn_while_sending_is_off_or_paused(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    old = await out(f, 1, days=30)
    cloud = Cloud(f.db)
    async with f.db.pool.acquire() as conn:
        await requests.pause(conn, USER, "challenge")
    await withdraw(f, cloud)
    await f.db.pool.execute("UPDATE linkedin_sending SET paused_reason = NULL, enabled = false")
    await withdraw(f, cloud)
    assert cloud.calls == []
    row = await request(f, old)
    assert row["status"] == "sent" and row["withdraw_tried_at"] is None


async def test_a_warning_pauses_sending_and_keeps_what_was_done(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    first, second = await out(f, 1, days=31), await out(f, 2, days=30)
    cloud = Cloud(f.db, stopped="challenge", reach=1)
    assert await withdraw(f, cloud) == {"withdrawn": 1, "more": False}
    assert (await request(f, first))["withdrawn_at"]
    # The one it never reached is due again as soon as the member resumes.
    row = await request(f, second)
    assert row["status"] == "sent" and row["withdraw_tried_at"] is None
    async with f.db.pool.acquire() as conn:
        assert (await requests.sending(conn, f.project.id, USER))["paused"]


async def test_a_sandbox_that_failed_leaves_the_requests_for_another_day(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    old = await out(f, 1, days=30)
    cloud = Cloud(f.db, error=CollectionError("cloud_failed"))
    assert await withdraw(f, cloud) == {"withdrawn": 0, "more": False}
    row = await request(f, old)
    assert row["status"] == "sent" and row["withdraw_tried_at"]
    async with f.db.pool.acquire() as conn:
        assert not (await requests.sending(conn, f.project.id, USER))["paused"]


async def test_a_run_on_a_teammate_s_linkedin_withdraws_nothing(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    await add_teammate(f)
    await out(f, 1, days=30)
    cloud = Cloud(f.db)
    await withdraw(f, cloud, run=await viewers_run(f, by=TEAMMATE, account=USER))
    assert cloud.calls == []
    assert (await withdraw(f, cloud, run=await viewers_run(f)))["withdrawn"] == 1


async def test_a_week_holds_up_to_140(collection_db):
    f = await fixture(collection_db)
    path = f"/api/projects/{f.project.id}/linkedin-requests/sending"
    body = {"enabled": True, "consent_version": requests.CONSENT_VERSION}
    limits = {"daily_cap": 20, "start_minute": 480, "end_minute": 1140}
    async with client(f) as http:
        saved = await http.put(path, json={**body, "limits": {**limits, "weekly_cap": 140}})
        assert saved.status_code == 200, saved.text
        assert saved.json()["sending"]["weekly_cap"] == 140
        over = await http.put(path, json={**body, "limits": {**limits, "weekly_cap": 141}})
        assert over.status_code == 422
    with pytest.raises(asyncpg.CheckViolationError):
        await f.db.pool.execute("UPDATE linkedin_sending SET weekly_cap = 141")


async def test_a_full_week_sends_every_day_without_a_gap(collection_db):
    """At 140 a week, the same twenty go every day: last week's requests of this weekday don't
    use up today's, and the pile three weeks leave open isn't too high."""

    f = await fixture(collection_db)
    await sending_on(f, 20)
    await f.db.pool.execute("UPDATE linkedin_sending SET weekly_cap = 140")
    now = datetime.now(UTC).replace(hour=8, minute=0, second=0, microsecond=0)
    for day in range(1, 8):
        for n in range(20):
            index = day * 100 + n
            record_id = await out(f, index, days=1)
            await f.db.pool.execute(
                "UPDATE linkedin_requests SET sent_at = $2 WHERE record_id = $1",
                record_id,
                now - timedelta(days=day) + timedelta(hours=2, minutes=n),
            )
    async with f.db.pool.acquire() as conn:
        found = await cr.signals(conn, f.project.id, USER, now)
    assert (found["sent_last_7_days"], found["sent_this_week"]) == (140, 120)
    assert cr.pace_of(140, None, found, 20)["room"] == 20
    assert cr.pending_high(found) == 420
    assert cr.code_target({**found, "pending": 400})[0] == 140
    assert cr.code_target({**found, "pending": 421})[0] == 70
    # A smaller cap keeps the threshold it had.
    assert cr.pending_high({**found, "weekly_cap": 100}) == 300


async def test_withdrawals_linkedin_never_takes_reach_the_ops_channel(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    people = [await out(f, i, days=30) for i in range(1, 4)]
    await withdraw(f, Cloud(f.db, outcomes={member(i): "refused" for i in range(1, 4)}))
    [stuck] = await ops_watch.withdrawals_stuck(f.db, ops_settings())
    assert stuck.check == "withdrawals_stuck" and "Tin tried 3" in stuck.detail
    # One that went means LinkedIn still takes the call.
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET status = 'not_pending', withdrawn_at = now() "
        "WHERE record_id = $1",
        people[0],
    )
    assert await ops_watch.withdrawals_stuck(f.db, ops_settings()) == []
