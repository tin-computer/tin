"""A campaign with a rule: the sender's daily run puts in it the open leads who viewed the
sender's profile, reacted to their post or visited the site and fit, a few a day, and asks
them to connect.

Real migrations and SQL in a disposable database; LinkedIn and the model are synthetic.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from test_campaign_run import Cloud, a_run, join, work
from test_campaign_run import campaign as a_campaign
from test_campaign_run import clock as clock
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_leads import lead
from test_linkedin_campaign import no_temporal as no_temporal
from test_linkedin_campaign import sending_on
from test_linkedin_engagers import engagers_run, fixture, member, person, post

from tin_lite import campaign_run as cr
from tin_lite import campaigns, linkedin_engagers
from tin_lite import people_records as records
from tin_lite.linkedin_profile_viewers import viewed_key

pytestmark = pytest.mark.asyncio

REQUEST = {"kind": "connection_request", "body": ""}
BOTH = {"sources": ["profile_view", "site_visit"]}


async def did(f, record_id: UUID, kind: str, *, days=1, by=USER, detail=None) -> None:
    when = datetime.now(UTC) - timedelta(days=days)
    key = (
        viewed_key(by, record_id, f"{when:%Y-%m-%d}")
        if kind == "viewed"
        else f"rb2b:{record_id}:{days}"
    )
    async with f.db.pool.acquire() as conn:
        await records.add_event(
            conn,
            f.project.id,
            record_id,
            kind=kind,
            event_key=key,
            occurred_at=when,
            detail=detail or {},
        )


async def ruled(f, rule=None, *, name="Visitors") -> dict:
    cid = await a_campaign(f, name, [REQUEST])
    async with f.db.pool.acquire() as conn:
        await campaigns.set_rule(conn, f.project.id, cid, rule or BOTH)
        return await campaigns.get(conn, f.project.id, cid)


async def taken(f, campaign: dict, limit=10) -> list[UUID]:
    async with f.db.pool.acquire() as conn:
        return await cr.rule_people(conn, f.project.id, USER, campaign, limit)


async def test_a_rule_gets_its_defaults_and_its_sources_in_one_order():
    assert campaigns.checked_rule({"sources": ["site_visit", "profile_view"]}) == {
        "sources": ["profile_view", "site_visit"],
        "fit_min": None,
        "daily": 5,
    }
    assert campaigns.checked_rule(None) is None and campaigns.checked_rule({}) is None


async def test_a_rule_with_no_fit_takes_the_fit_tin_calls_good(collection_db, monkeypatch):
    from tin_lite import people_icp

    f = await fixture(collection_db)
    await sending_on(f)
    campaign = await ruled(f)
    assert campaign["rule_fit_min"] is None
    assert campaigns.rule_of(campaign)["fit_min"] == people_icp.FIT_SHOWN == 70
    good = await lead(f, 1, fit=74)
    await did(f, good, "viewed")
    assert await taken(f, campaign) == [good]
    # The line moves with the scale.
    monkeypatch.setattr(people_icp, "FIT_SHOWN", 80)
    assert campaigns.rule_of(campaign)["fit_min"] == 80
    assert await taken(f, campaign) == []


async def test_a_rule_from_the_scale_before_moves_to_the_new_one(collection_db):
    f = await fixture(collection_db)
    sql = Path("migrations/131_campaign_rule_fit.sql").read_text()  # noqa: ASYNC240
    for old, new in ((3, 70), (4, 80), (70, 70), (None, 70)):
        campaign = await ruled(f, name=f"From {old}")
        async with f.db.pool.acquire() as conn:
            await conn.execute(
                "UPDATE campaigns SET rule_fit_min = $2 WHERE id = $1", campaign["id"], old
            )
            await conn.execute(sql)
            moved = await campaigns.get(conn, f.project.id, campaign["id"])
        assert campaigns.rule_of(moved)["fit_min"] == new


@pytest.mark.parametrize(
    "rule",
    [
        {"sources": []},
        {"sources": ["engaged"]},
        {"sources": "profile_view"},
        {"sources": ["profile_view"], "daily": 0},
        {"sources": ["profile_view"], "daily": 26},
        {"sources": ["profile_view"], "daily": True},
        {"sources": ["profile_view"], "fit_min": 0},
        {"sources": ["profile_view"], "fit_min": 101},
        # A 3 from the scale before.
        {"sources": ["profile_view"], "fit_min": 3},
        {"sources": ["profile_view"], "fit_min": "3"},
        {"sources": ["profile_view"], "tag": "x"},
        "profile_view",
    ],
)
async def test_a_rule_tin_cannot_use_is_refused(rule):
    with pytest.raises(campaigns.CampaignError) as refused:
        campaigns.checked_rule(rule)
    assert refused.value.code == "invalid"


async def test_a_rule_reads_as_a_sentence():
    assert (
        campaigns.rule_words(
            {"sources": ["profile_view", "site_visit"], "fit_min": 70.0, "daily": 5}
        )
        == "Takes profile viewers and site visitors with a fit of 70 or more, 5 a day"
    )
    assert (
        campaigns.rule_words({"sources": ["site_visit"], "fit_min": 70.0, "daily": 1})
        == "Takes site visitors with a fit of 70 or more, 1 a day"
    )
    every = list(campaigns.RULE_SOURCES)
    assert (
        campaigns.rule_words({"sources": every, "fit_min": 70.0, "daily": 5})
        == "Takes profile viewers, people who engaged with a post and site visitors with a fit of "
        "70 or more, 5 a day"
    )
    assert (
        cr.rule_reason({"rule_sources": every})
        == "Viewed your profile, engaged with a post or visited the site, and fits"
    )
    assert cr.rule_reason({"rule_sources": ["post_reaction"]}) == "Engaged with a post, and fits"


async def test_a_rule_is_kept_and_cleared_and_never_beside_a_tag(collection_db):
    f = await fixture(collection_db)
    campaign = await ruled(f, {"sources": ["site_visit"], "fit_min": 80, "daily": 2})
    assert campaigns.rule_of(campaign) == {"sources": ["site_visit"], "fit_min": 80.0, "daily": 2}
    async with f.db.pool.acquire() as conn:
        await campaigns.set_rule(conn, f.project.id, campaign["id"], {})
        assert campaigns.rule_of(await campaigns.get(conn, f.project.id, campaign["id"])) is None
        await conn.execute("UPDATE campaigns SET tag = 'universe' WHERE id = $1", campaign["id"])
        with pytest.raises(campaigns.CampaignError) as refused:
            await campaigns.set_rule(conn, f.project.id, campaign["id"], BOTH)
    assert refused.value.code == "conflict"


async def test_a_rule_takes_who_viewed_or_visited_and_fits_best_fit_first(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    campaign = await ruled(f)
    viewer = await lead(f, 1, fit=74)
    await did(f, viewer, "viewed", days=1)
    visitor = await lead(f, 2, fit=87)
    await did(f, visitor, "visited", days=3)
    later = await lead(f, 3, fit=74)
    await did(f, later, "viewed", days=5)
    low = await lead(f, 4, fit=45)
    await did(f, low, "viewed")
    unrated = await lead(f, 5)
    await did(f, unrated, "visited")
    # Fits, and did neither.
    await lead(f, 6, fit=87)
    # A teammate's profile, not the sender's.
    theirs = await lead(f, 7, fit=87)
    await did(f, theirs, "viewed", by="user_teammate")
    # A colleague visited: the company's visit isn't theirs.
    colleague = await lead(f, 8, fit=87)
    await did(f, colleague, "visited", detail={"source": records.COMPANY_VISIT})

    assert await taken(f, campaign) == [visitor, viewer, later]
    assert await taken(f, campaign, limit=2) == [visitor, viewer]
    assert await taken(f, campaign, limit=0) == []

    only_views = {**campaign, "rule_sources": ["profile_view"]}
    assert await taken(f, only_views) == [viewer, later]
    strong = {**campaign, "rule_fit_min": 80}
    assert await taken(f, strong) == [visitor]


async def reacted(f, *people: UUID, by=USER, n=1, kind="reacted", page=False, **inputs) -> None:
    """The people reacted to a post, or commented on it, as an engagers read of a
    member's LinkedIn records it."""

    run_id = UUID(await engagers_run(f, by=by, **inputs))
    async with f.db.pool.acquire() as conn:
        for record_id in people:
            await records.add_event(
                conn,
                f.project.id,
                record_id,
                kind=kind,
                event_key=f"linkedin:{kind}:urn:li:ugcPost:{n}:{record_id}",
                detail={"company_page": True} if page else {},
                run_id=run_id,
            )


async def test_a_rule_takes_who_reacted_to_the_senders_own_posts(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    campaign = await ruled(f, {"sources": ["post_reaction"]})
    fan, by_teammate, theirs, low, viewer = [
        await lead(f, index, fit=fit) for index, fit in enumerate((74, 87, 95, 45, 95), start=1)
    ]
    await reacted(f, fan, low)
    # A teammate's run read the sender's LinkedIn: still the sender's post.
    await reacted(f, by_teammate, by="user_teammate", account=USER, n=2)
    # A teammate's own post, read by them or for them by the sender.
    await reacted(f, theirs, by="user_teammate", n=3)
    await reacted(f, theirs, account="user_teammate", n=4)
    await did(f, viewer, "viewed")

    assert await taken(f, campaign) == [by_teammate, fan]
    # A rule that doesn't name reactions doesn't take them.
    assert await taken(f, {**campaign, "rule_sources": BOTH["sources"]}) == [viewer]
    every = {**campaign, "rule_sources": list(campaigns.RULE_SOURCES)}
    assert await taken(f, every) == [viewer, by_teammate, fan]


async def test_a_rule_takes_who_commented_and_who_engaged_with_the_company_page(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    campaign = await ruled(f, {"sources": ["post_reaction"]})
    commenter, theirs, on_page, on_page_too = [
        await lead(f, index, fit=fit) for index, fit in enumerate((74, 95, 88, 80), start=1)
    ]
    await reacted(f, commenter, kind="commented")
    await reacted(f, theirs, by="user_teammate", n=2, kind="commented")
    # The page is the company's: whoever's LinkedIn read it, the sender may ask them.
    await reacted(f, on_page, by="user_teammate", n=3, page=True)
    await reacted(f, on_page_too, by="user_teammate", n=3, page=True, kind="commented")
    assert await taken(f, campaign) == [on_page, on_page_too, commenter]


async def test_people_an_engagers_read_records_reach_the_rule(collection_db):
    """What the read itself writes, not a hand-made event, is what the rule finds."""

    f = await fixture(collection_db)
    await sending_on(f)
    campaign = await ruled(f, {"sources": ["post_reaction"]})
    run_id = UUID(await engagers_run(f))
    async with f.db.pool.acquire() as conn:
        await records.ensure_fields(conn, f.project.id)
        await linkedin_engagers.record_reactions(
            conn,
            project_id=f.project.id,
            run_id=run_id,
            member=USER,
            post=post(1, 3),
            people=[person(1), person(2, degree="1st"), person(3)],
        )
        found = {
            p["identifiers"]["linkedin_member"]: p["id"]
            for p in await records.people(conn, f.project.id)
        }
        for index, fit in ((1, 80), (2, 90), (3, 40)):
            await records.set_values(
                conn,
                f.project.id,
                found[member(index)],
                [records.Value("fit_score", fit)],
                set_by_kind="run",
                set_by=str(run_id),
            )
    # Person 2 fits and is already a connection; person 3 doesn't fit.
    assert await taken(f, campaign) == [found[member(1)]]


async def test_a_rule_leaves_out_who_a_campaign_may_not_ask(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    campaign = await ruled(f)
    other = await a_campaign(f, "Other", [REQUEST])
    people = []
    for index in range(1, 7):
        people.append(await lead(f, index, fit=87))
        await did(f, people[-1], "viewed")
    fine, customer, closed, elsewhere, removed, before = people
    async with f.db.pool.acquire() as conn:
        await records.set_values(
            conn,
            f.project.id,
            customer,
            [records.Value("customer", "yes")],
            set_by_kind="member",
            set_by=USER,
        )
        await records.set_lead_status(
            conn,
            f.project.id,
            closed,
            "closed",
            close_reason="not_a_fit",
            set_by_kind="member",
            set_by=USER,
        )
    await join(f, other, elsewhere, removed)
    await join(f, campaign["id"], before)
    async with f.db.pool.acquire() as conn:
        await campaigns.leave(conn, f.project.id, [removed], "removed_by_member")
        # In this campaign once, and out of it since for another reason.
        await conn.execute(
            "UPDATE campaign_enrollments SET ended_at = now(), end_reason = 'handed_over' "
            "WHERE record_id = $1",
            before,
        )

    assert await taken(f, campaign) == [fine]


async def test_the_daily_run_enrolls_a_rule_s_day_and_asks_them(collection_db, no_temporal, clock):
    f = await fixture(collection_db)
    await sending_on(f, daily_cap=10)
    campaign = await ruled(f, {**BOTH, "daily": 2})
    people = []
    for index, fit in enumerate([74, 87, 87, 74], start=1):
        people.append(await lead(f, index, fit=fit))
        await did(f, people[-1], "viewed", days=index)
    run_id = await a_run(f)
    acts = work(f, Cloud(f.db))

    # No model: code alone places a rule's people.
    assert await acts.campaigns_enroll(run_id) == {
        "campaigns": 1,
        "enrolled": 2,
        "passed": 0,
        "moved": 0,
    }
    rows = await f.db.pool.fetch(
        "SELECT record_id, reason, enrolled_by_kind FROM campaign_enrollments "
        "WHERE campaign_id = $1",
        campaign["id"],
    )
    assert {r["record_id"] for r in rows} == {people[1], people[2]}
    assert {(r["reason"], r["enrolled_by_kind"]) for r in rows} == {
        ("Viewed your profile or visited the site, and fits", "run")
    }

    assert (await acts.campaigns_top_up(run_id))["queued"] == 2
    asked = await f.db.pool.fetch(
        "SELECT q.record_id, q.note FROM linkedin_requests q "
        "JOIN linkedin_request_batches b ON b.id = q.batch_id WHERE b.campaign_id = $1",
        campaign["id"],
    )
    assert {r["record_id"] for r in asked} == {people[1], people[2]}
    assert {r["note"] for r in asked} == {None}

    # While their requests wait, the campaign takes nobody more.
    assert (await acts.campaigns_enroll(await a_run(f)))["enrolled"] == 0
    # Once they went out, the next day's run takes the next two, and then nobody is left.
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET status = 'sent', attempted_at = now(), sent_at = now()"
    )
    assert (await acts.campaigns_enroll(await a_run(f)))["enrolled"] == 2
    await f.db.pool.execute(
        "UPDATE campaign_enrollments SET ended_at = now(), end_reason = 'handed_over'"
    )
    assert (await acts.campaigns_enroll(await a_run(f)))["enrolled"] == 0


async def test_a_rule_campaign_never_finishes_on_its_own(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    campaign = await ruled(f)
    person = await lead(f, 1, fit=87)
    await join(f, campaign["id"], person)
    async with f.db.pool.acquire() as conn:
        await conn.execute(
            "UPDATE campaigns SET updated_at = now() - interval '60 days' WHERE id = $1",
            campaign["id"],
        )
        await conn.execute(
            "UPDATE campaign_enrollments SET enrolled_at = now() - interval '60 days', "
            "ended_at = now() - interval '50 days', end_reason = 'handed_over'"
        )
        found = await cr.active(conn, f.project.id, USER)
        people = await cr.enrolled(conn, f.project.id, USER)
        assert await cr.finish_done(conn, f.project.id, USER, found, people, datetime.now(UTC)) == 0


async def test_a_rule_s_people_do_not_wait_behind_a_sender_s_full_campaign(
    collection_db, no_temporal, clock
):
    f = await fixture(collection_db)
    await sending_on(f, daily_cap=2)
    # A long list in another campaign: more people due a request than a week of sending.
    long_list = await a_campaign(f, "Long list", [{"kind": "connection_request", "body": "Hi"}])
    crowd = [await lead(f, index, fit=87) for index in range(1, 21)]
    await join(f, long_list, *crowd)
    campaign = await ruled(f, {**BOTH, "daily": 1})
    viewers = []
    for index in (30, 31, 32):
        viewers.append(await lead(f, index, fit=74))
        await did(f, viewers[-1], "viewed", days=index - 29)
    acts = work(f, Cloud(f.db))
    run_id = await a_run(f)
    async with f.db.pool.acquire() as conn:
        found = await cr.active(conn, f.project.id, USER)
        people = await cr.enrolled(conn, f.project.id, USER)
        assert await cr.enroll_room(conn, f.project.id, USER, found, people, clock.now) == 0

    # No room for the other campaigns, and the rule still takes its one.
    assert (await acts.campaigns_enroll(run_id))["enrolled"] == 1
    # While that one's request is still to go, the rule takes nobody more.
    assert (await acts.campaigns_enroll(run_id))["enrolled"] == 0

    # Their request is queued ahead of the long list's better fits.
    assert (await acts.campaigns_top_up(run_id))["queued"] >= 1
    first = await f.db.pool.fetchrow(
        "SELECT q.record_id, b.campaign_id FROM linkedin_requests q "
        "JOIN linkedin_request_batches b ON b.id = q.batch_id ORDER BY q.queued_at, q.id LIMIT 1"
    )
    assert (first["record_id"], first["campaign_id"]) == (viewers[0], campaign["id"])
