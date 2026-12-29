"""Whether what clients should have got arrived (ops_checks.py)."""

from __future__ import annotations

import json
import time
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from disposable_db import migrated_database
from intel_fixtures import project, run
from ops_fixtures import client, scheduled

from tin_lite import model_logs, ops_checks
from tin_lite.growth_report_evidence import sitemap_locs
from tin_lite.intel_fetch.http import Response
from tin_lite.model_providers import ModelProviderError

NOW = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)  # a Thursday
HOUR = timedelta(hours=1)
SETTINGS = SimpleNamespace()


@pytest.fixture
async def db():
    async with migrated_database(max_size=5) as database:
        yield database


async def config(db, project_id, key, *, status="active", next_run=None, last_error=None):
    """A saved workflow that runs daily at 09:00 UTC."""

    seed = await run(db, project_id, key)
    workflow = await db.pool.fetchval("SELECT workflow_id FROM workflow_runs WHERE id = $1", seed)
    await db.pool.execute("DELETE FROM workflow_runs WHERE id = $1", seed)
    schedule = {"cadence": "daily", "local_time": "09:00", "timezone": "UTC"}
    return await db.pool.fetchval(
        """INSERT INTO project_workflows (id, project_id, workflow_id, definition_commit_sha, name,
               inputs, input_schema, schedule, status, next_run_at, last_error, request_id,
               created_by_clerk_user_id, temporal_schedule_id)
           VALUES ($1::uuid, $2, $3, $4, $5, '{}', '{}', $6::jsonb, $7, $8, $9, $10,
                   'user_inteltest', 'project-workflow:' || $1::uuid::text) RETURNING id""",
        uuid4(),
        project_id,
        workflow,
        "d" * 40,
        key,
        json.dumps(schedule),
        status,
        next_run,
        last_error,
        uuid4(),
    )


async def ran(db, project_id, key, at, *, saved=None, why=None, kind=None, **extra):
    run_id = await scheduled(db, project_id, key, at, **extra)
    await db.pool.execute(
        """UPDATE workflow_runs SET project_workflow_id = $2, error_message = $3, error_kind = $4
           WHERE id = $1""",
        run_id,
        saved,
        why,
        kind,
    )
    return run_id


# Failed runs.


async def test_a_failure_is_one_issue_per_workflow_and_ends_with_a_run_that_works(db):
    cruvo, harla = await client(db, "Cruvo"), await client(db, "Harla")
    mine, theirs = [await config(db, p, "content.blog_post") for p in (cruvo, harla)]
    for day in (1, 0):
        at = NOW - timedelta(days=day, hours=2)
        await ran(db, cruvo, "content.blog_post", at, saved=mine, status="failed", why="No reader")
    await ran(
        db, harla, "content.blog_post", NOW - 3 * HOUR, saved=theirs, status="failed", why="503"
    )
    [found] = await ops_checks.runs_failed(db, SETTINGS, now=NOW)
    assert found.key == "run_failed:content.blog_post" and found.level == "post"
    assert found.urgent and found.opens and set(found.clients) == {"Cruvo", "Harla"}
    assert "2 in a row): No reader" in found.detail and "503" in found.detail
    # Another client's run says nothing about these; each one's next does.
    await ran(db, harla, "content.blog_post", NOW - HOUR, saved=theirs)
    [found] = await ops_checks.runs_failed(db, SETTINGS, now=NOW)
    assert found.clients == ("Cruvo",) and found.title == "content.blog_post failed for Cruvo"
    # Started again by hand, outside the schedule.
    await ran(db, cruvo, "content.blog_post", NOW - HOUR)
    assert await ops_checks.runs_failed(db, SETTINGS, now=NOW) == []


async def test_a_failure_whose_retry_still_runs_opens_nothing(db):
    cruvo = await client(db, "Cruvo")
    failed = await ran(db, cruvo, "competitor.watch", NOW - HOUR, status="failed", why="502")
    retry = await ran(
        db, cruvo, "competitor.watch", NOW - HOUR / 2, status="running", retry_of=failed
    )
    [found] = await ops_checks.runs_failed(db, SETTINGS, now=NOW)
    assert not found.opens
    await db.pool.execute(
        "UPDATE workflow_runs SET status='succeeded', finished_at=$2 WHERE id=$1", retry, NOW
    )
    assert await ops_checks.runs_failed(db, SETTINGS, now=NOW) == []


async def test_a_run_nobody_scheduled_is_forgotten_after_three_days(db):
    cruvo = await client(db, "Cruvo")
    await ran(db, cruvo, "connections.collect", NOW - HOUR, status="failed", inputs={"job": 1})
    # A later run about something else doesn't make up for it.
    await ran(db, cruvo, "connections.collect", NOW - HOUR / 2, inputs={"job": 2})
    [found] = await ops_checks.runs_failed(db, SETTINGS, now=NOW)
    assert found.opens
    [found] = await ops_checks.runs_failed(db, SETTINGS, now=NOW + timedelta(days=2))
    assert not found.opens and not found.stale
    [found] = await ops_checks.runs_failed(db, SETTINGS, now=NOW + timedelta(days=4))
    assert found.stale


async def test_elsewhere_only_tins_own_failures_count_and_only_in_the_digest(db):
    other = await project(db, "Self Serve")
    await ran(db, other, "intel.daily", NOW - HOUR, status="failed", kind="needs_you", why="x")
    assert await ops_checks.runs_failed(db, SETTINGS, now=NOW) == []
    await ran(db, other, "competitor.watch", NOW - HOUR, status="failed", kind="internal", why="x")
    [found] = await ops_checks.runs_failed(db, SETTINGS, now=NOW)
    assert found.level == "digest" and not found.urgent


async def test_a_lost_linkedin_session_is_told_once_by_its_own_check(db):
    cruvo = await client(db, "Cruvo")
    why = "IntegrationAuthorizationError: Your saved LinkedIn session has expired. Open Chrome."
    key = "social.linkedin_profile_viewers"
    await ran(db, cruvo, key, NOW - HOUR, status="failed", kind="needs_you", why=why)
    assert len(await ops_checks.runs_failed(db, SETTINGS, now=NOW)) == 1
    await db.pool.execute(
        """INSERT INTO integration_connections
               (id, project_id, provider_key, status, connected_by_clerk_user_id, configuration)
           VALUES ($1, $2, 'network.linkedin', 'connected', 'user_x', $3::jsonb)""",
        uuid4(),
        cruvo,
        json.dumps(
            {
                "session_state": "reconnect",
                "session_lost_at": NOW.isoformat(),
                "collection_permission": {"mode": "cloud_preferred"},
            }
        ),
    )
    assert await ops_checks.runs_failed(db, SETTINGS, now=NOW) == []


# Schedules.


async def test_schedules_that_are_late_held_or_paused(db):
    cruvo, other = await client(db, "Cruvo"), await project(db, "Self Serve")
    await config(db, cruvo, "competitor.watch", next_run=NOW - 2 * HOUR)
    await config(db, cruvo, "visibility.audit", next_run=NOW - HOUR / 4)  # not late yet
    held = await config(db, cruvo, "content.plan", next_run=NOW - 9 * HOUR)
    waiting = await ran(
        db, cruvo, "content.plan", NOW - timedelta(days=1), saved=held, status="needs_input"
    )
    fresh = await config(db, cruvo, "content.refresh", next_run=NOW + HOUR)
    await ran(db, cruvo, "content.refresh", NOW - HOUR, saved=fresh, status="needs_input")
    await config(db, cruvo, "research.deep_dive", status="paused", last_error="Out of credits.")
    await config(db, cruvo, "intel.daily", status="paused")  # paused by a person
    twice = await config(db, other, "visibility.audit", next_run=NOW + HOUR)
    for day in (1, 2):
        await ran(
            db, other, "visibility.audit", NOW - timedelta(days=day), saved=twice, status="failed"
        )
    found = {p.check: p for p in await ops_checks.schedules(db, SETTINGS, now=NOW)}
    assert set(found) == {"slot_missed", "schedule_held", "schedule_paused", "failed_twice"}
    assert found["slot_missed"].detail == "Cruvo: competitor.watch, due Dec 10, 19:00"
    assert found["slot_missed"].urgent
    assert str(waiting)[:8] in found["schedule_held"].detail
    assert found["schedule_paused"].detail == "Out of credits."
    assert found["failed_twice"].level == "digest"


# Blog posts.


class Site:
    """Pages by path; anything else is a 404."""

    def __init__(self, **pages):
        self.pages, self.asked = {k.replace("__", "/"): v for k, v in pages.items()}, []

    def set(self, path, status=200, body=""):
        self.pages[path] = (status, body)

    async def get(self, url, **_):
        path = "/" + url.split("/", 3)[3]
        self.asked.append(path)
        status, body = self.pages.get(path, (404, ""))
        return Response(status, body.encode(), url, None, {})


async def merged(db, project_id, at, *, status="merged", url="https://c.example/blog/a", **extra):
    run_id = await scheduled(
        db, project_id, "content.blog_post", at, inputs={"delivery": "main"}, **extra
    )
    result = {"status": status, "pull_request": "https://github.com/c/s/pull/7", "post_url": url}
    if status != "merged":
        result["reason"] = "A check failed."
    await db.pool.execute(
        """INSERT INTO effect_receipts (execution_key, operation, status, result)
           VALUES ($1, 'blog_post_merge_v1', 'completed', $2::jsonb)""",
        f"blog-post:{run_id}:merge",
        json.dumps(result),
    )
    return run_id


def sitemap(*urls):
    return "<urlset>" + "".join(f"<url><loc>{url}</loc></url>" for url in urls) + "</urlset>"


async def test_a_post_that_is_not_on_the_site_is_told_until_it_is(db, monkeypatch):
    cruvo = await client(db, "Cruvo")
    site, clock = Site(), [0.0]
    monkeypatch.setattr(ops_checks.time, "monotonic", lambda: clock[0])
    check = ops_checks.BlogPosts(site)
    run_id = await merged(db, cruvo, NOW - 2 * HOUR, status="left_open")
    assert await check(db, SETTINGS, now=NOW) == []  # an hour left
    late = NOW + 2 * HOUR
    [found] = await check(db, SETTINGS, now=late)
    assert found.title == "Cruvo: a blog post isn't on the site" and found.urgent
    assert found.detail == "https://c.example/blog/a: A check failed."
    # Asked again only after ten minutes. Someone merged it by hand meanwhile.
    site.set("/blog/a")
    site.set("/sitemap.xml", body=sitemap("https://www.c.example/blog/a/"))
    asked = len(site.asked)
    assert len(await check(db, SETTINGS, now=late)) == 1 and len(site.asked) == asked
    clock[0] += 700
    assert await check(db, SETTINGS, now=late) == [] and check.live == {run_id: True}
    asked = len(site.asked)
    clock[0] += 700
    assert await check(db, SETTINGS, now=late) == [] and len(site.asked) == asked


async def test_a_merged_post_can_be_missing_or_unlisted(db):
    cruvo, harla = await client(db, "Cruvo"), await client(db, "Harla")
    await merged(db, cruvo, NOW - 5 * HOUR, url="https://c.example/blog/gone")
    await merged(db, harla, NOW - 5 * HOUR, url="https://h.example/blog/b")
    site = Site()
    site.set("/blog/b")
    site.set("/robots.txt", body="Sitemap: https://h.example/map.xml")
    site.set("/map.xml", body="<sitemapindex><loc>https://h.example/posts.xml</loc></sitemapindex>")
    site.set("/posts.xml", body=sitemap("https://h.example/blog/older"))
    gone, unlisted = await ops_checks.BlogPosts(site)(db, SETTINGS, now=NOW)
    assert gone.key == f"blog_not_live:{cruvo}" and "answers 404" in gone.detail
    assert unlisted.key == f"blog_not_in_sitemap:{harla}" and not unlisted.urgent
    # A site that refuses robots, or has no sitemap, proves nothing.
    site.set("/blog/gone", status=403)
    site.pages.pop("/posts.xml")
    assert await ops_checks.BlogPosts(site)(db, SETTINGS, now=NOW) == []


async def test_one_odd_site_never_hides_another_clients_post(db):
    cruvo, harla = await client(db, "Cruvo"), await client(db, "Harla")
    await merged(db, cruvo, NOW - 5 * HOUR, url="https://c.example/blog/a")
    await merged(db, harla, NOW - 5 * HOUR, url="https://h.example/blog/gone")
    site = Site()
    site.set("/blog/a")
    # An address that isn't one, and a megabyte of tags that never close.
    site.set("/sitemap.xml", body=sitemap("http://[bad") + "<loc>" * 200_000)
    began = time.perf_counter()
    gone, *_ = await ops_checks.BlogPosts(site)(db, SETTINGS, now=NOW)
    assert time.perf_counter() - began < 5
    assert gone.key == f"blog_not_live:{harla}"


async def test_an_index_naming_one_sitemap_a_hundred_thousand_times(db):
    site = Site()
    child = "<loc>https://h.example/posts.xml</loc>"
    site.set("/sitemap.xml", body=f"<sitemapindex>{child * 100_000}</sitemapindex>")
    site.set("/posts.xml", body=sitemap("https://h.example/blog/older"))
    assert await ops_checks.in_sitemap(site, "https://h.example/blog/b") is False
    assert len(site.asked) == 3
    many = "".join(f"<loc>https://h.example/{n}.xml</loc>" for n in range(50))
    site.set("/sitemap.xml", body=f"<sitemapindex>{many}</sitemapindex>")
    assert await ops_checks.in_sitemap(site, "https://h.example/blog/b") is None


def test_sitemap_addresses_are_read_from_cdata_too():
    locs, is_index = sitemap_locs(
        b"<urlset><loc> https://a.example/?a=1&amp;b=2 </loc>"
        b"<LOC><![CDATA[ https://a.example/b ]]></LOC></urlset>"
    )
    assert locs == ["https://a.example/?a=1&b=2", "https://a.example/b"] and not is_index


async def test_posts_the_client_merges_are_not_tins_to_publish(db):
    cruvo = await client(db, "Cruvo")
    await scheduled(
        db, cruvo, "content.blog_post", NOW - 9 * HOUR, inputs={"delivery": "pull_request"}
    )
    assert await ops_checks.BlogPosts(Site())(db, SETTINGS, now=NOW) == []


# Briefs and weekly updates.


async def test_a_brief_that_never_reached_slack(db):
    cruvo = await client(db, "Cruvo")
    run_id = await scheduled(db, cruvo, "intel.daily", NOW - 3 * HOUR)
    assert await ops_checks.briefs_unposted(db, SETTINGS, now=NOW) == []  # they have no channel
    await db.pool.execute(
        "INSERT INTO intel_projects (project_id, slack_channel_id) VALUES ($1, 'C1')", cruvo
    )
    assert await ops_checks.briefs_unposted(db, SETTINGS, now=NOW - 1.5 * HOUR) == []
    [found] = await ops_checks.briefs_unposted(db, SETTINGS, now=NOW)
    assert found.urgent and "finished without posting" in found.detail
    await db.pool.execute(
        """INSERT INTO intel_slack_posts (id, project_id, post_key, channel_id, status, created_at)
           VALUES ($1, $2, $3, 'C1', 'sent', $4)""",
        uuid4(),
        cruvo,
        f"brief:{run_id}",
        NOW - 2 * HOUR,
    )
    assert await ops_checks.briefs_unposted(db, SETTINGS, now=NOW) == []


async def test_a_brief_told_not_to_post_is_not_missing(db):
    acme = await client(db, "Acme")
    await db.pool.execute(
        "INSERT INTO intel_projects (project_id, slack_channel_id) VALUES ($1, 'C1')", acme
    )
    await scheduled(db, acme, "intel.daily", NOW - 27 * HOUR, inputs={"post_brief": True})
    assert len(await ops_checks.briefs_unposted(db, SETTINGS, now=NOW)) == 1
    await scheduled(db, acme, "intel.daily", NOW - 3 * HOUR, inputs={"post_brief": False})
    assert await ops_checks.briefs_unposted(db, SETTINGS, now=NOW) == []


async def test_a_weekly_update_that_waits(db):
    cruvo = await client(db, "Cruvo")
    key = "client.weekly_update"
    await scheduled(db, cruvo, key, NOW - 3.5 * HOUR, status="needs_input")
    [found] = await ops_checks.weekly_updates(db, SETTINGS, now=NOW)
    assert found.level == "digest"  # no weekly schedule: they are paused, or get it by hand
    await config(db, cruvo, key, next_run=NOW + HOUR)
    [found] = await ops_checks.weekly_updates(db, SETTINGS, now=NOW)
    assert found.title == "Cruvo: the weekly update waits in Decisions" and found.urgent
    # One that posts on its own is told at once, and only the latest counts.
    automatic = {"posting": "automatic"}
    newest = await scheduled(db, cruvo, key, NOW - HOUR / 2, status="needs_input", inputs=automatic)
    assert len(await ops_checks.weekly_updates(db, SETTINGS, now=NOW)) == 1
    await db.pool.execute(
        """INSERT INTO intel_slack_posts (id, project_id, post_key, channel_id, status, created_at)
           VALUES ($1, $2, $3, 'C1', 'sent', $4)""",
        uuid4(),
        cruvo,
        f"weekly:{newest}:top",
        NOW,
    )
    assert await ops_checks.weekly_updates(db, SETTINGS, now=NOW) == []


# LinkedIn requests.

MEMBER = "user_sender"


async def sender(db, project_id):
    await db.pool.execute(
        """INSERT INTO linkedin_sending (project_id, member, enabled, consent_version, daily_cap,
               weekly_cap, start_minute, end_minute, updated_at)
           VALUES ($1, $2, true, 1, 20, 140, 540, 1020, $3)""",
        project_id,
        MEMBER,
        NOW - timedelta(days=30),
    )
    batch = uuid4()
    await db.pool.execute(
        "INSERT INTO linkedin_request_batches (id, project_id, member, status) "
        "VALUES ($1, $2, $3, 'approved')",
        batch,
        project_id,
        MEMBER,
    )
    return batch


async def requests(db, project_id, batch, count, *, queued, attempted=None):
    for _ in range(count):
        record = uuid4()
        await db.pool.execute(
            "INSERT INTO records (id, project_id, type, source) VALUES ($1, $2, 'person', 'test')",
            record,
            project_id,
        )
        await db.pool.execute(
            """INSERT INTO linkedin_requests (id, project_id, batch_id, record_id, member, target,
                   status, queued_at, attempted_at)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)""",
            uuid4(),
            project_id,
            batch,
            record,
            MEMBER,
            f"ACoAAExample{uuid4().hex}",
            "sent" if attempted else "queued",
            queued,
            attempted,
        )


async def test_a_line_of_requests_that_stood_still_all_day(db):
    cruvo = await client(db, "Cruvo")
    batch = await sender(db, cruvo)
    await requests(db, cruvo, batch, 4, queued=NOW - timedelta(days=1))
    assert await ops_checks.requests_unsent(db, SETTINGS, now=NOW) == []  # the end of a list
    await requests(db, cruvo, batch, 6, queued=NOW - timedelta(days=1))
    [found] = await ops_checks.requests_unsent(db, SETTINGS, now=NOW)
    assert found.urgent and "0 went out of the 16 the day allows, with 10 still" in found.detail
    # Before the day is over, it is yesterday that counts, and they came in during it.
    assert await ops_checks.requests_unsent(db, SETTINGS, now=NOW - 2 * HOUR) == []
    # Someone paused it that day: nothing is known, so nothing opens or closes.
    await db.pool.execute(
        """INSERT INTO linkedin_sending_events (id, member, kind, at, detail)
           VALUES ($1, $2, 'paused', $3, '{}')""",
        uuid4(),
        MEMBER,
        NOW - 5 * HOUR,
    )
    [unsure] = await ops_checks.requests_unsent(db, SETTINGS, now=NOW)
    assert not unsure.title and not unsure.opens and not unsure.stale
    # Something went out all the same.
    await requests(db, cruvo, batch, 1, queued=NOW - timedelta(days=1), attempted=NOW - 4 * HOUR)
    assert await ops_checks.requests_unsent(db, SETTINGS, now=NOW) == []


async def test_two_slow_days_running(db):
    cruvo = await client(db, "Cruvo")
    batch = await sender(db, cruvo)
    long_ago = NOW - timedelta(days=5)
    await requests(db, cruvo, batch, 10, queued=long_ago)
    await requests(db, cruvo, batch, 3, queued=long_ago, attempted=NOW - 5 * HOUR)
    yesterday = NOW - timedelta(days=1, hours=5)
    await requests(db, cruvo, batch, 2, queued=long_ago, attempted=yesterday)
    [found] = await ops_checks.requests_unsent(db, SETTINGS, now=NOW)
    assert "too slowly" in found.title and not found.urgent
    await requests(db, cruvo, batch, 9, queued=long_ago, attempted=yesterday)
    assert await ops_checks.requests_unsent(db, SETTINGS, now=NOW) == []


# Growth reports, workers, providers and sources.


async def test_a_report_someone_asked_for(db):
    tin = await project(db)

    async def asked(status, at, domain="lead.example"):
        await db.pool.execute(
            """INSERT INTO growth_reports
                   (id, project_id, email, domain, status, reason, created_at)
               VALUES ($1, $2, 'a@lead.example', $3, $4, 'The site didn''t load.', $5)""",
            uuid4(),
            tin,
            domain,
            status,
            at,
        )

    await asked("failed", NOW - 2 * HOUR)
    assert await ops_checks.reports_unsent(db, SETTINGS, now=NOW - 1.5 * HOUR) == []
    [found] = await ops_checks.reports_unsent(db, SETTINGS, now=NOW)
    assert found.urgent and found.opens and "didn't load" in found.detail
    assert "a@lead.example" not in found.title + found.detail
    [found] = await ops_checks.reports_unsent(db, SETTINGS, now=NOW + timedelta(days=4))
    assert found.stale
    await asked("sent", NOW - HOUR)
    assert await ops_checks.reports_unsent(db, SETTINGS, now=NOW) == []
    # A site Tin couldn't read is for the morning.
    await asked("skipped", NOW - 2 * HOUR, "other.example")
    await db.pool.execute(
        "UPDATE growth_reports SET email = 'b@other.example' WHERE status = $1", "skipped"
    )
    [found] = await ops_checks.reports_unsent(db, SETTINGS, now=NOW)
    assert found.level == "digest" and not found.urgent


async def test_the_indexing_worker_and_what_waits_for_it(db):
    zerotb = await client(db, "ZeroTB")

    async def worker(signed_in, seen):
        await db.pool.execute(
            """INSERT INTO search_indexing_worker (id, seen_at, signed_in) VALUES (true, $1, $2)
               ON CONFLICT (id) DO UPDATE SET seen_at = $1, signed_in = $2""",
            seen,
            signed_in,
        )

    await worker(True, NOW)
    assert await ops_checks.workers(db, SETTINGS, now=NOW) == []
    await db.pool.execute(
        """INSERT INTO search_indexing_requests
               (id, project_id, url, property, requested_by, source, status, created_at)
           VALUES ($1, $2, 'https://z.example/a', 'sc-domain:z.example', 'user_x', 'blog',
                   'waiting', $3)""",
        uuid4(),
        zerotb,
        NOW - timedelta(days=2),
    )
    [waits] = await ops_checks.workers(db, SETTINGS, now=NOW)
    assert waits.check == "indexing_waits" and "1 pages wait" in waits.detail
    await worker(False, NOW)
    [out] = await ops_checks.workers(db, SETTINGS, now=NOW)  # one cause, one issue
    assert out.key == "worker_down:google:signed_out" and out.hold == HOUR
    assert not out.urgent and "ZeroTB 1). The first is given up Dec 15" in out.detail
    late = NOW + timedelta(days=4)
    await worker(False, late)
    assert (await ops_checks.workers(db, SETTINGS, now=late))[0].urgent
    await worker(True, NOW)
    [silent] = await ops_checks.workers(db, SETTINGS, now=NOW + HOUR)
    assert silent.key == "worker_down:google:silent" and not silent.hold


async def test_a_provider_that_refuses_everything(db):
    cruvo = await client(db, "Cruvo")
    run_id = await run(db, cruvo, "people.rate")

    async def calls(count, at, error=None):
        for _ in range(count):
            await db.pool.execute(
                """INSERT INTO model_call_logs
                       (id, project_id, run_id, step, route, request, error, created_at)
                   VALUES ($1, $2, $3, 's', 'people.icp', '{}', $4, $5)""",
                uuid4(),
                cruvo,
                run_id,
                error,
                at,
            )

    refused = "ModelProviderError 429 RESOURCE_EXHAUSTED"
    await calls(9, NOW - HOUR / 2, refused)
    assert await ops_checks.providers_refusing(db, SETTINGS, now=NOW) == []
    await calls(3, NOW - HOUR / 3, refused)
    [found] = await ops_checks.providers_refusing(db, SETTINGS, now=NOW)
    assert found.urgent and found.opens and refused in found.detail
    # Three quiet hours prove nothing, and neither does the one call a spent cap lets through.
    [found] = await ops_checks.providers_refusing(db, SETTINGS, now=NOW + 3 * HOUR)
    assert not found.opens
    await calls(1, NOW + HOUR)
    [found] = await ops_checks.providers_refusing(db, SETTINGS, now=NOW + 3 * HOUR)
    assert not found.opens
    await calls(2, NOW + 2 * HOUR)
    assert await ops_checks.providers_refusing(db, SETTINGS, now=NOW + 3 * HOUR) == []


def test_a_logged_error_says_what_the_provider_answered():
    def refused(**answer):
        error = ModelProviderError("Gemini model request failed")
        error.__cause__ = type("APIError", (Exception,), answer)("a sentence of theirs")
        return model_logs.error_kind(error)

    assert refused(code=429, status="RESOURCE_EXHAUSTED") == (
        "ModelProviderError 429 RESOURCE_EXHAUSTED"
    )
    assert refused(status_code=429, code="insufficient_quota") == (
        "ModelProviderError 429 insufficient_quota"
    )
    assert refused() == "ModelProviderError APIError"
    assert model_logs.error_kind(TimeoutError()) == "TimeoutError"


async def test_a_source_that_goes_quiet_for_everyone_is_one_issue(db):
    clients = [await client(db, name) for name in ("Cruvo", "Harla")]
    first = date(2026, 11, 30)

    async def fetched(project_id, day, reddit, error=None):
        run_id = await run(db, project_id, "intel.daily")
        status = [
            {"method": "reddit", "status": "ok", "items_in_window": reddit, "error": error},
            {"method": "hn", "status": "ok", "items_in_window": 2},
            {"method": "hn", "status": "ok", "items_in_window": 0},
        ]
        at = datetime(day.year, day.month, day.day, 9, tzinfo=UTC)
        await db.pool.execute(
            """INSERT INTO intel_fetches (run_id, scope, project_id, day, window_start, window_end,
                   config_sha256, source_status, status, created_at)
               VALUES ($1, 'client', $2, $3, $4, $4, $5, $6::jsonb, 'judged', $4)""",
            run_id,
            project_id,
            day,
            at,
            "a" * 64,
            json.dumps(status),
        )

    for project_id in clients:
        for n in range(6):
            await fetched(project_id, first + timedelta(days=n), 40)
    assert await ops_checks.sources_quiet(db, SETTINGS, now=NOW - timedelta(days=4)) == []
    # Quiet for longer than a week's median would remember: still not the new normal.
    for project_id in clients:
        for n in range(6, 11):
            await fetched(project_id, first + timedelta(days=n), 0, "FetchError: HTTP 500")
    [found] = await ops_checks.sources_quiet(db, SETTINGS, now=NOW)
    assert found.key == "source_quiet:reddit" and set(found.clients) == {"Cruvo", "Harla"}
    assert found.level == "post"
    assert "last items Dec 5. FetchError: HTTP 500" in found.detail


async def test_feeds_that_load_with_nothing_new_get_a_week(db):
    """Trade press stops over a holiday, and one refused feed among many doesn't explain it."""
    project_id = await client(db, "Cruvo")
    first = date(2026, 11, 20)

    async def fetched(day, items, *, refused=1):
        run_id = await run(db, project_id, "intel.daily")
        status = [
            {"method": "rss", "status": "failed", "items_seen": 0, "error": "FetchError: HTTP 403"}
            if n < refused
            else {"method": "rss", "status": "ok", "items_seen": 20, "items_in_window": items}
            for n in range(4)
        ]
        at = datetime(day.year, day.month, day.day, 9, tzinfo=UTC)
        await db.pool.execute(
            """INSERT INTO intel_fetches (run_id, scope, project_id, day, window_start, window_end,
                   config_sha256, source_status, status, created_at)
               VALUES ($1, 'client', $2, $3, $4, $4, $5, $6::jsonb, 'judged', $4)""",
            run_id,
            project_id,
            day,
            at,
            "a" * 64,
            json.dumps(status),
        )

    async def quiet(day):
        at = datetime(day.year, day.month, day.day, 10, tzinfo=UTC)
        return await ops_checks.sources_quiet(db, SETTINGS, now=at)

    for n in range(5):
        await fetched(first + timedelta(days=n), 10)
    last = first + timedelta(days=4)
    # Half the feeds refused is a fault on the first day.
    await fetched(last + timedelta(days=1), 0, refused=2)
    [found] = await quiet(last + timedelta(days=1))
    assert "HTTP 403" in found.detail
    for n in range(2, 8):
        await fetched(last + timedelta(days=n), 0)
        assert await quiet(last + timedelta(days=n)) == []
    await fetched(last + timedelta(days=8), 0)
    [found] = await quiet(last + timedelta(days=8))
    assert found.key == "source_quiet:rss" and found.level == "digest"
    assert "last items Nov 24. Most feeds load but have nothing new" in found.detail
