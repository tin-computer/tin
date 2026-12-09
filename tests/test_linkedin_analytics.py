"""LinkedIn analytics: each account's own numbers read daily, and one dated file a week per
account comparing the latest whole week with the week before. A synthetic Zernio and real SQL."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from test_linkedin_listening import (
    PUBLISHED,
    URN,
    ListeningPosting,
    daily,
    files,
    published,
    run_state,
)
from test_linkedin_publish import MEMBER, PAGE, reply, zernio_client
from test_procedure_publication import HistoryStorage
from test_procedure_publication import publication_db as publication_db

from tin_lite import linkedin_analytics as analytics
from tin_lite.integrations import IntegrationAuthorizationError, IntegrationUpstreamError
from tin_lite.zernio import ACCOUNT_GONE, ANALYTICS_REFUSED

FOUNDER = "user_founderanalytics"


def test_a_week_runs_monday_to_sunday_before_today():
    week = ((date(2026, 11, 30), date(2026, 12, 6)), (date(2026, 11, 23), date(2026, 11, 29)))
    # Monday through Sunday of the next week all point at the same whole week.
    for offset in range(7):
        assert analytics.last_weeks(date(2026, 12, 7) + timedelta(days=offset)) == week


def test_names_match_one_person_and_folders_stay_apart():
    assert analytics.same_person("Emre Şarbak", "emre sarbak")
    assert analytics.same_person("Christopher Lundeberg", "Chris Lundeberg")
    assert not analytics.same_person("Chris Lundeberg", "Jacob Gower")
    assert not analytics.same_person("Ege Ozgirin", "Ege Demir")
    assert not analytics.same_person("Ravi", "Ravi Mandal")
    accounts = [
        {"id": "a" * 24, "urn": "urn:li:organization:1", "kind": "organization", "name": "Tin"},
        {"id": "b" * 23 + "1", "urn": "urn:li:person:x", "kind": "personal", "name": "TIN"},
        {"id": "c" * 24, "urn": "urn:li:person:y", "kind": "personal", "name": "Ömer Çelik"},
        {"id": "d" * 24, "urn": "urn:li:person:z", "kind": "personal", "name": "…"},
    ]
    assert analytics.slugs(accounts) == {
        "urn:li:organization:1": "tin",
        "urn:li:person:x": "tin-bbbbb1",
        "urn:li:person:y": "omer-celik",
        "urn:li:person:z": "profile",
    }


# Zernio's analytics reads, against a synthetic Zernio.


@pytest.mark.asyncio
async def test_zernio_analytics_keep_only_usable_numbers_and_name_each_refusal():
    start, end = date(2026, 12, 1), date(2026, 12, 3)
    answers = []
    seen = []

    def handler(request):
        seen.append((request.url.path, dict(request.url.params)))
        return reply(*answers.pop(0))

    client, zernio = zernio_client(handler)
    async with client:
        answers.append(
            (
                200,
                {
                    "metrics": {
                        "impressions": {
                            "values": [
                                {"date": "2026-12-01", "value": 40},
                                {"date": "2026-12-02", "value": -1},
                                {"date": "2026-11-20", "value": 5},
                                {"date": "soon", "value": 5},
                            ]
                        },
                        "likes": {"values": [{"date": "2026-12-01", "value": 3}]},
                        "engagement_rate": {"values": [{"date": "2026-12-01", "value": 0.0737}]},
                        "followers_gained": "many",
                    }
                },
            )
        )
        assert await zernio.page_days(PAGE["id"], start, end) == {
            "2026-12-01": {"impressions": 40, "reactions": 3, "engagement_rate": 7.37}
        }
        path, params = seen[-1]
        assert path == "/api/v1/analytics/linkedin/org-aggregate-analytics"
        assert params["accountId"] == PAGE["id"] and params["metricType"] == "time_series"
        assert params["fromDate"] == "2026-12-01" and params["toDate"] == "2026-12-03"
        assert "page_views_total" not in params["metrics"]

        answers.append(
            (
                200,
                {
                    "metrics": {
                        "page_views_total": {"total": 188},
                        "unique_impressions": {"total": 11},
                        "engagement_rate": {"total": 0.019},
                        "clicks": {"total": True},
                    }
                },
            )
        )
        assert await zernio.page_totals(PAGE["id"], start, end) == {
            "page_views": 188,
            "unique_impressions": 11,
            "engagement_rate": 1.9,
        }
        assert seen[-1][1]["metricType"] == "total_value"

        answers.append(
            (
                200,
                {
                    "analytics": {
                        "impressions": [
                            {"date": "2026-12-01", "count": 1295},
                            {"date": "2026-12-02", "count": "x"},
                        ],
                        "comments": [{"date": "2026-12-02", "count": 4}],
                    }
                },
            )
        )
        assert await zernio.profile_days(MEMBER["id"], start, end) == {
            "2026-12-01": {"impressions": 1295},
            "2026-12-02": {"comments": 4},
        }
        path, params = seen[-1]
        assert path == f"/api/v1/accounts/{MEMBER['id']}/linkedin-aggregate-analytics"
        assert params == {
            "aggregation": "DAILY",
            "startDate": "2026-12-01",
            "endDate": "2026-12-03",
        }

        answers.append(
            (
                200,
                {"analytics": {"impressions": 8838, "reach": 4684, "engagementRate": 5.84}},
            )
        )
        assert await zernio.profile_totals(MEMBER["id"], start, end) == {
            "impressions": 8838,
            "reach": 4684,
            "engagement_rate": 5.84,
        }

        answers.append(
            (
                200,
                {
                    "accounts": [],
                    "stats": {
                        PAGE["id"]: [
                            {"date": "2026-12-01", "followers": 1907},
                            {"date": "2026-12-02", "followers": -3},
                            {"date": "2026-12-09", "followers": 1910},
                        ],
                        MEMBER["id"]: {"date": "2026-12-01", "followers": 5},
                        "6ace4b8d89842e36a6692bff": [{"date": "2026-12-01", "followers": 9}],
                    },
                },
            )
        )
        assert await zernio.follower_history([PAGE["id"], MEMBER["id"]], start, end) == {
            PAGE["id"]: {"2026-12-01": 1907}
        }

        for status, body, error, text in (
            (403, {"error": "Missing scope"}, IntegrationAuthorizationError, ANALYTICS_REFUSED),
            (404, {"error": "Account not found"}, IntegrationAuthorizationError, ACCOUNT_GONE),
            (400, {"code": "personal_account_not_supported"}, IntegrationUpstreamError, "temp"),
            (200, ["not", "an", "object"], IntegrationUpstreamError, "temp"),
        ):
            answers.append((status, body))
            with pytest.raises(error, match=text[:20]):
                await zernio.page_totals(PAGE["id"], start, end)
    assert answers == []


# The daily run, with the weekly files.


async def founder_session(db, project_id, *, name):
    """The founder's LinkedIn reading connection, paired through Tin for Chrome."""

    await db.pool.execute(
        """INSERT INTO integration_connections
           (id, project_id, provider_key, configuration, connected_by_clerk_user_id)
           VALUES ($1, $2, 'network.linkedin', $3::jsonb, $4)""",
        uuid4(),
        project_id,
        json.dumps({"actor": {"key": "https://www.linkedin.com/in/founder", "name": name}}),
        FOUNDER,
    )


def weekly_numbers(posting, today):
    (monday, sunday), (before, before_end) = analytics.last_weeks(today)
    zernio = posting.zernio
    zernio.days = {
        PAGE["id"]: {
            monday.isoformat(): {
                "impressions": 120,
                "clicks": 4,
                "reactions": 3,
                "followers_gained": 2,
                "followers_lost": 1,
            },
            before.isoformat(): {"impressions": 60},
        },
        MEMBER["id"]: {sunday.isoformat(): {"impressions": 900, "reactions": 20}},
    }
    zernio.totals = {
        PAGE["id"]: {
            monday.isoformat(): {
                "impressions": 400,
                "unique_impressions": 150,
                "page_views": 60,
                "engagement_rate": 5.5,
            },
            before.isoformat(): {"impressions": 200, "page_views": 30, "engagement_rate": 4.0},
        },
        MEMBER["id"]: {
            monday.isoformat(): {"impressions": 3000, "reach": 1500, "engagement_rate": 2.0},
            before.isoformat(): {"impressions": 2000, "reach": 1000, "engagement_rate": 2.5},
        },
    }
    zernio.history = {PAGE["id"]: {sunday.isoformat(): 1890, before_end.isoformat(): 1880}}
    return (monday, sunday), (before, before_end)


@pytest.mark.asyncio
async def test_the_daily_run_writes_each_accounts_week_against_the_week_before(publication_db):
    db, storage, posting = publication_db, HistoryStorage(), ListeningPosting()
    publish = await published(db, storage, posting)
    project_id = publish.project_id
    today = datetime.now(UTC).date()
    (monday, sunday), (before, before_end) = weekly_numbers(posting, today)
    await founder_session(db, project_id, name="The Founder")
    for day, views in ((sunday, 210), (before_end, 190), (before_end - timedelta(days=3), 150)):
        await analytics.record_profile_views(
            db.pool, project_id=project_id, member=FOUNDER, day=day, views=views
        )

    run_id = await daily(db, storage, posting, project_id)
    row = await run_state(db, UUID(run_id))
    assert row["status"] == "succeeded"
    assert "Wrote the week's numbers for 2 accounts." in row["result_summary"]
    # Two weeks day by day, and each of the two whole weeks as a total.
    calls = {(kind, account) for kind, account, *_ in posting.zernio.stats_calls}
    assert calls == {
        ("page_days", PAGE["id"]),
        ("page_totals", PAGE["id"]),
        ("profile_days", MEMBER["id"]),
        ("profile_totals", MEMBER["id"]),
    }
    totals = [c for c in posting.zernio.stats_calls if c[0] == "page_totals"]
    assert sorted((c[2], c[3]) for c in totals) == [(before, before_end), (monday, sunday)]

    tree = storage.repo.trees[storage.repo.head]
    page_md, page_json = analytics.paths("tin-computer", monday)
    founder_md, founder_json = analytics.paths("the-founder", monday)
    assert {page_md, page_json, founder_md, founder_json} <= set(tree)

    page = tree[page_md][1].decode()
    assert page.startswith(f"# Tin Computer (page), week of {monday.day} {monday:%b %Y}\n")
    assert "| Impressions | 400 | 200 | +100% |" in page
    assert "| Unique impressions | 150 | – | – |" in page
    assert "| Page views | 60 | 30 | +100% |" in page
    assert "| Engagement rate | 5.50% | 4.00% | +1.50 pts |" in page
    assert "| Followers at the end of the week | 1,890 | 1,880 | +0.5% |" in page
    assert f"| Mon {monday.day} {monday:%b} | 120 | 4 | 3 | – | – | 2 | 1 | – |" in page
    assert f"| Sun {sunday.day} {sunday:%b} | – | – | – | – | – | – | – | 1,890 |" in page
    document = json.loads(tree[page_json][1])
    assert document["schema_version"] == analytics.SCHEMA
    assert document["week"] == {"start": monday.isoformat(), "end": sunday.isoformat()}
    assert document["totals"]["previous_week"]["page_views"] == 30
    assert document["followers"] == {
        "end_of_week": 1890,
        "end_of_previous_week": 1880,
        "change": 10,
    }
    assert len(document["days"]) == 14 and "profile_views_90_days" not in document
    # The page's post shows when it was published in the four weeks to the week's end.
    until = datetime.combine(sunday + timedelta(days=1), datetime.min.time(), UTC)
    shown = [post["urn"] for post in document["posts"]]
    assert shown == ([URN] if PUBLISHED < until else [])

    founder = tree[founder_md][1].decode()
    assert "# The founder (profile)" in founder
    assert "| Members reached | 1,500 | 1,000 | +50% |" in founder
    assert "| Engagement rate | 2.00% | 2.50% | -0.50 pts |" in founder
    assert "| Profile views in the last 90 days | 210 | 190 | +11% |" in founder
    assert "Posts made directly on LinkedIn count in the totals above" in founder
    founder_document = json.loads(tree[founder_json][1])
    assert founder_document["profile_views_90_days"] == {
        "end_of_week": 210,
        "end_of_previous_week": 190,
    }

    results, text = files(storage)
    assert [item["path"] for item in results["weeks"]] == [page_md, founder_md]
    assert "## Week over week" in text and f"- The founder (profile): `{founder_md}`" in text

    rows = await db.pool.fetch(
        "SELECT account_urn, period, starts_on FROM linkedin_account_stats WHERE project_id=$1",
        project_id,
    )
    assert {(r["account_urn"], r["period"], r["starts_on"]) for r in rows} == {
        (PAGE["urn"], "day", monday),
        (PAGE["urn"], "day", before),
        (MEMBER["urn"], "day", sunday),
        (PAGE["urn"], "week", monday),
        (PAGE["urn"], "week", before),
        (MEMBER["urn"], "week", monday),
        (MEMBER["urn"], "week", before),
    }

    # The next day's run rewrites the same week's files with LinkedIn's later numbers.
    posting.zernio.totals[PAGE["id"]][monday.isoformat()]["impressions"] = 450
    second = await daily(db, storage, posting, project_id)
    assert (await run_state(db, UUID(second)))["status"] == "succeeded"
    tree = storage.repo.trees[storage.repo.head]
    assert "| Impressions | 450 | 200 | +125% |" in tree[page_md][1].decode()

    # Deleting the project takes the numbers with it.
    async with db.pool.acquire() as conn:
        await db.purge_project_data(conn, project_id=project_id)
    for table in ("linkedin_account_stats", "linkedin_profile_views"):
        query = f"SELECT count(*) FROM {table} WHERE project_id=$1"  # noqa: S608
        count = await db.pool.fetchval(query, project_id)
        assert count == 0


@pytest.mark.asyncio
async def test_an_account_linkedin_refuses_numbers_for_still_gets_its_posts_read(publication_db):
    db, storage, posting = publication_db, HistoryStorage(), ListeningPosting()
    publish = await published(db, storage, posting)
    weekly_numbers(posting, datetime.now(UTC).date())
    posting.zernio.totals[MEMBER["id"]] = IntegrationAuthorizationError(ANALYTICS_REFUSED)
    run_id = await daily(db, storage, posting, publish.project_id)
    row = await run_state(db, UUID(run_id))
    assert row["status"] == "succeeded"
    assert row["result_summary"].startswith(
        "Read 1 LinkedIn post from the last 30 days. Wrote the week's numbers for 1 account. "
        "Reconnect LinkedIn posting to read The founder. Followers: "
    )
    results, _ = files(storage)
    assert [item["name"] for item in results["weeks"]] == ["Tin Computer"]
    # A founder whose session isn't connected gets a file without profile views.
    posting.zernio.totals[MEMBER["id"]] = {}
    posting.zernio.days[MEMBER["id"]] = {datetime.now(UTC).date().isoformat(): {"impressions": 1}}
    await daily(db, storage, posting, publish.project_id)
    tree = storage.repo.trees[storage.repo.head]
    monday = analytics.last_weeks(datetime.now(UTC).date())[0][0]
    founder = tree[analytics.paths("the-founder", monday)[0]][1].decode()
    assert "LinkedIn returned no totals for these weeks yet." in founder
    assert "which aren't set up yet" in founder
    # Zernio not answering for the numbers leaves posts and followers read.
    posting.zernio.days[PAGE["id"]] = IntegrationUpstreamError("down")
    third = await daily(db, storage, posting, publish.project_id)
    assert (await run_state(db, UUID(third)))["status"] == "succeeded"


def test_a_week_without_numbers_says_so():
    now = datetime(2026, 12, 9, 16, 0, tzinfo=UTC)
    record = {
        "today": now.date(),
        "week": date(2026, 11, 30),
        "stats": {PAGE["urn"]: {"day:2026-12-01": {"impressions": 5}}},
        "followers": {},
        "views": {},
    }
    documents = analytics.render(record, [PAGE, MEMBER], [], now=now)
    assert set(documents) == {
        "social/linkedin/analytics/tin-computer/2026-11-30.md",
        "social/linkedin/analytics/tin-computer/2026-11-30.json",
    }
    text = documents["social/linkedin/analytics/tin-computer/2026-11-30.md"]
    assert text.startswith(
        "# Tin Computer (page), week of 30 Nov 2026\n\n30 Nov to 6 Dec 2026, against 23 Nov to "
        "29 Nov. Updated 9 Dec 2026, 16:00 UTC."
    )
    assert "LinkedIn returned no totals for these weeks yet." in text
    assert "| Followers at the end of the week | – | – | – |" in text
    assert "No posts from the four weeks to this week's end." in text
