"""Visitor alerts with one action: a connection request from the project's alert sender, the
post edited once it goes out, a louder post when it is accepted, and the quick read of who
accepted. Synthetic Slack, LinkedIn and runs throughout; nothing is sent anywhere."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_linkedin_engagers import Router
from test_linkedin_requests_flow import run_row
from test_rb2b import rb2b_fixture
from test_rb2b_slack import Slack, settings, text_of, visitor_run

from tin_lite import linkedin_accepts, rb2b_alerts, rb2b_slack
from tin_lite import linkedin_requests as requests
from tin_lite import people_records as records
from tin_lite.linkedin_requests_service import ConnectionRequests
from tin_lite.rb2b_activities import RB2BActivities

SLACK_USER = "U0C9QKW28PP"
TARGET = "ACoAAJane0000000000000000000"
STARTED: list = []


async def recorded_start(self, project_id, batch_id, member, trigger_source, oauth_client_id):
    """Queueing starts the sender's sending run; here a pending run is recorded instead."""

    STARTED.append(batch_id)
    return await run_row(self.db, project_id, batch_id, member)


@pytest.fixture(autouse=True)
def no_temporal(monkeypatch):
    STARTED.clear()
    monkeypatch.setattr(ConnectionRequests, "_start", recorded_start)


async def alerts_on(f, *, pages=None, sending=True, slack_user=SLACK_USER):
    """Jake (the fixture's member) sends this project's alert requests."""

    await f.db.pool.execute(
        """UPDATE rb2b_hooks SET alert_member = $1, alert_member_name = 'Jake',
               alert_slack_user_id = $2, alert_pages = $3""",
        USER,
        slack_user,
        pages,
    )
    async with f.db.pool.acquire() as conn:
        await requests.set_sending(
            conn, f.project.id, USER, enabled=sending, consent_version=1 if sending else None
        )


def steps(f, slack):
    return RB2BActivities(
        database=f.db,
        storage=f.storage,
        router=Router(),
        integrations=SimpleNamespace(slack=slack),
        settings=settings(),
        temporal=object(),
    )


async def visit(f, monkeypatch, slack, *, title="Founder", url=None, **alerts):
    """One visitor through the person steps, with the project's alerts set as `alerts` says
    (None: left as they are); Router rates a Founder 4 and a Student 1."""

    changes = {"Captured URL": url} if url else {}
    run_id = await visitor_run(f, monkeypatch, headline_title=title, **changes)
    if alerts.get("set", True):
        await alerts_on(
            f,
            pages=alerts.get("pages"),
            sending=alerts.get("sending", True),
        )
    work = steps(f, slack)
    await work.record(run_id)
    await work.enrich(run_id)
    await work.rate(run_id)
    return work, run_id


async def rate(f, fit: int) -> UUID:
    person = (await records.people(f.db.pool, f.project.id))[0]
    async with f.db.pool.acquire() as conn:
        await records.set_values(
            conn,
            f.project.id,
            person["id"],
            [records.Value("fit_score", fit, "Rated for the test.")],
            set_by_kind="run",
            set_by="test",
        )
    return person["id"]


def runtime(f, slack):
    return SimpleNamespace(database=f.db, integrations=SimpleNamespace(slack=slack))


async def test_a_strong_fit_gets_a_request_and_the_post_follows_it(collection_db, monkeypatch):
    f = await rb2b_fixture(collection_db)
    slack = Slack(f.db)
    work, run_id = await visit(f, monkeypatch, slack)
    await work.notify(run_id)

    # Queued in Jake's own line, and his sending run started once.
    (request,) = await f.db.pool.fetch("SELECT * FROM linkedin_requests")
    assert request["member"] == USER and request["status"] == "queued"
    assert len(STARTED) == 1
    alert = await f.db.pool.fetchrow("SELECT * FROM rb2b_alerts")
    assert alert["request_id"] == request["id"] and alert["member"] == USER
    # Posted at once, without the ✅: the request hasn't gone out yet.
    (body,) = slack.bodies
    assert text_of(body) == (
        "👋 <https://www.linkedin.com/in/jane-doe-1234|Jane Doe> · Founder · Acme Software\n"
        "Read /pricing · $5M"
    )
    # A retried step neither posts nor queues again.
    await work.notify(run_id)
    assert len(slack.bodies) == 1 and len(STARTED) == 1
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_requests") == 1

    # Nothing to follow up while it waits.
    configured = settings()
    assert await rb2b_alerts.follow_up(runtime(f, slack), configured) == {
        "edited": 0,
        "connected": 0,
    }
    # It goes out: the same post is edited to say so, once.
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET status = 'sent', target = $1, attempted_at = now(), "
        "sent_at = now()",
        TARGET,
    )
    done = await rb2b_alerts.follow_up(runtime(f, slack), configured)
    assert done["edited"] == 1
    (edit,) = slack.edits
    assert edit["ts"] == "1795000000.000001" and edit["channel"] == "C0CLIENT"
    assert text_of(edit["body"]).endswith("\n✅ Connection request sent from Jake")
    await rb2b_alerts.follow_up(runtime(f, slack), configured)
    assert len(slack.edits) == 1

    # Accepted: linkedin_accepts posts it, naming Jake without mentioning him, once.
    await f.db.pool.execute("UPDATE linkedin_requests SET status = 'accepted', settled_at = now()")
    assert (await rb2b_alerts.follow_up(runtime(f, slack), configured))["connected"] == 0
    assert await linkedin_accepts.post_accepted(runtime(f, slack), configured, profiles=None) == 1
    accepted = slack.bodies[-1]
    day = datetime.now(UTC)
    assert text_of(accepted) == (
        "🟡 <https://www.linkedin.com/in/jane-doe-1234|Jane Doe> accepted Jake's connection "
        "request\n"
        "Founder · Acme Software · Strong fit (92)\n"
        f"Asked after they read /pricing · {day:%b} {day.day}\n"
        "✍️ No campaign message follows: Jake writes to them"
    )
    assert "<@" not in json.dumps(accepted)
    (action,) = [block for block in accepted["blocks"] if block["type"] == "actions"]
    assert [e["text"]["text"] for e in action["elements"]] == ["Open chat", "Open in Tin"]
    await linkedin_accepts.post_accepted(runtime(f, slack), configured, profiles=None)
    assert len(slack.bodies) == 2


async def test_without_a_sender_or_with_sending_off_nothing_is_queued(collection_db, monkeypatch):
    f = await rb2b_fixture(collection_db)
    slack = Slack(f.db)
    work, run_id = await visit(f, monkeypatch, slack, sending=False)
    await work.notify(run_id)
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_requests") == 0
    assert STARTED == [] and len(slack.bodies) == 1
    assert "✅" not in text_of(slack.bodies[0])


async def test_someone_already_connected_gets_the_yellow_post_instead(collection_db, monkeypatch):
    f = await rb2b_fixture(collection_db)
    slack = Slack(f.db)
    work, run_id = await visit(f, monkeypatch, slack)
    person = (await records.people(f.db.pool, f.project.id))[0]
    async with f.db.pool.acquire() as conn:
        await records.set_relationship(
            conn, f.project.id, person["id"], USER, "connected", set_by="test"
        )
    await work.notify(run_id)
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_requests") == 0
    (body,) = slack.bodies
    assert text_of(body).startswith(
        f"🟡 <@{SLACK_USER}>  <https://www.linkedin.com/in/jane-doe-1234|Jane Doe> is already "
        "connected\n"
    )
    assert body["text"].startswith(f"🟡 <@{SLACK_USER}>")


async def test_a_person_is_posted_once_however_often_they_come_back(collection_db, monkeypatch):
    f = await rb2b_fixture(collection_db)
    slack = Slack(f.db)
    work, first = await visit(f, monkeypatch, slack)
    await work.notify(first)
    later = SimpleNamespace(seen=datetime(2026, 11, 21, 15, tzinfo=UTC))
    second = await visitor_run(f, monkeypatch, seen=later.seen)
    await work.record(second)
    await work.enrich(second)
    await work.rate(second)
    await work.notify(second)
    assert len(slack.bodies) == 1
    assert await f.db.pool.fetchval("SELECT count(*) FROM rb2b_alerts") == 1
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_requests") == 1


PAGES = ["/pricing/", "/trust/", "/epic/", "/tech/", "/learn/", "/book-a-demo/"]


async def test_a_good_fit_needs_a_page_that_counts_and_otherwise_waits_for_the_digest(
    collection_db, monkeypatch
):
    f = await rb2b_fixture(collection_db)
    slack = Slack(f.db)
    work, run_id = await visit(
        f, monkeypatch, slack, pages=PAGES, url="https://www.acme.test/careers/data"
    )
    await rate(f, 74)
    await work.notify(run_id)
    # No post and no request.
    assert slack.bodies == []
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_requests") == 0
    # The evening digest lists them as a good fit that read no key page.
    await f.db.pool.execute(
        "UPDATE record_events SET recorded_at = occurred_at + interval '10 minutes'"
    )
    posted = await rb2b_slack.post_digests(
        runtime(f, slack), settings(), now=datetime(2026, 11, 20, 19, 0, tzinfo=UTC)
    )
    assert posted == 1
    assert text_of(slack.bodies[0]).splitlines()[1] == (
        "Good fit, no key page: <https://www.linkedin.com/in/jane-doe-1234|Jane Doe>"
    )


async def test_a_good_fit_on_a_page_that_counts_is_posted(collection_db, monkeypatch):
    f = await rb2b_fixture(collection_db)
    slack = Slack(f.db)
    work, run_id = await visit(
        f, monkeypatch, slack, pages=PAGES, url="https://www.acme.test/pricing/"
    )
    await rate(f, 74)
    await work.notify(run_id)
    assert len(slack.bodies) == 1
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_requests") == 1
    # Posted, so not in the digest.
    await f.db.pool.execute(
        "UPDATE record_events SET recorded_at = occurred_at + interval '10 minutes'"
    )
    posted = await rb2b_slack.post_digests(
        runtime(f, slack), settings(), now=datetime(2026, 11, 20, 19, 0, tzinfo=UTC)
    )
    assert posted == 0


async def test_a_good_fit_counts_by_any_page_of_the_visit_not_only_the_last(
    collection_db, monkeypatch
):
    """PostHog saw the pricing page, then the visitor left from the homepage: the visit's
    every page is kept on its event, so the good fit is posted, named by the page's title."""

    from tin_lite import rb2b

    async def posthog_visit(self, run, found):
        seen = rb2b.unmatched(found, 1)
        return {
            **seen,
            "stopped_at": "/",
            "pages": ["/pricing/", "/"],
            "titles": {"/pricing/": "Pricing | Acme", "/": "Acme"},
        }

    monkeypatch.setattr(RB2BActivities, "_posthog_visit", posthog_visit)
    f = await rb2b_fixture(collection_db)
    slack = Slack(f.db)
    work, run_id = await visit(f, monkeypatch, slack, pages=PAGES)
    await rate(f, 74)
    detail = await f.db.pool.fetchval("SELECT detail FROM record_events WHERE kind = 'visited'")
    detail = json.loads(detail) if isinstance(detail, str) else detail
    assert detail["pages"] == ["/pricing/", "/"]
    assert detail["titles"]["/pricing/"] == "Pricing | Acme"
    await work.notify(run_id)
    (body,) = slack.bodies
    assert text_of(body).splitlines()[1].startswith("Read Pricing")
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_requests") == 1


async def test_a_strong_fit_rb2b_named_counts_whatever_page_they_read(collection_db, monkeypatch):
    f = await rb2b_fixture(collection_db)
    slack = Slack(f.db)
    work, run_id = await visit(
        f, monkeypatch, slack, pages=PAGES, url="https://www.acme.test/docs/setup"
    )
    await work.notify(run_id)
    assert len(slack.bodies) == 1
    assert "Read /docs/setup" in text_of(slack.bodies[0])


async def test_a_company_visit_needs_a_page_that_counts_even_for_strong_contacts(
    collection_db, monkeypatch
):
    from test_rb2b_company import CompanyRouter, FakeDelegate, company_run, through, work_for

    from tin_lite import rb2b_company

    f = await rb2b_fixture(collection_db)

    async def own(conn, project_id):
        return {"acme.test"}

    monkeypatch.setattr(rb2b_company, "own_hosts", own)
    slack = Slack(f.db)
    run_id = await company_run(f, monkeypatch, **{"Captured URL": "https://www.acme.test/careers"})
    await alerts_on(f, pages=PAGES)
    await through(work_for(f, CompanyRouter(), FakeDelegate(), slack), run_id)
    # Rob is a strong fit there, but the visit read only /careers: the digest has the company.
    assert slack.bodies == []
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_requests") == 0
    async with f.db.pool.acquire() as conn:
        companies = await rb2b_slack.digest_companies(
            conn, f.project.id, datetime(2020, 1, 1, tzinfo=UTC), datetime.now(UTC)
        )
    assert [company["name"] for company in companies] == ["Acme Software"]


class ListCloud:
    """The LinkedIn sandbox: the newest page of the member's connections list."""

    def __init__(self, members):
        self.members, self.calls = members, []

    async def engagement(self, conn, *, execution_key, run_id, session, packet, seconds=270):
        self.calls.append(packet)
        return {
            "connections": [
                {
                    "member": member,
                    "slug": None,
                    "first_name": "A",
                    "last_name": "B",
                    "headline": "",
                    "connected_at": "2026-12-01T10:00:00+00:00",
                }
                for member in self.members
            ],
            "pages": 1,
            "next": 40,
            "total": 500,
            "unnamed": 0,
            "read_at": "2026-12-01T10:00:00+00:00",
        }


async def test_the_quick_read_accepts_from_the_newest_connections_every_four_hours(
    collection_db, monkeypatch
):
    from tin_lite import linkedin_engagers_activities

    f = await rb2b_fixture(collection_db)
    slack = Slack(f.db)
    work, run_id = await visit(f, monkeypatch, slack)
    await work.notify(run_id)

    async def session(db, settings, cipher, project_id, member):
        return {"cookies": [{"name": "li_at"}]}, {"key": "a"}

    monkeypatch.setattr(linkedin_engagers_activities, "saved_session", session)
    cloud = ListCloud(["ACoAAOther000000000000000000", TARGET])
    run = runtime(f, slack)
    # Tuesday 1 December 2026; the project's zone is UTC.
    at = datetime(2026, 12, 1, 10, 30, tzinfo=UTC)
    # Nothing waits for an answer yet (the request is only queued): no read.
    assert await rb2b_alerts.read_recent(run, settings(), now=at, cloud=cloud) == 0
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET status = 'sent', target = $1, attempted_at = $2, "
        "sent_at = $2",
        TARGET,
        at - timedelta(hours=3),
    )
    # Outside 9:00 to 17:00, no read.
    night = datetime(2026, 12, 1, 20, tzinfo=UTC)
    assert await rb2b_alerts.read_recent(run, settings(), now=night, cloud=cloud) == 0
    assert await rb2b_alerts.read_recent(run, settings(), now=at, cloud=cloud) == 1
    # One page of LinkedIn's newest-first list, as the member's sending run's read.
    assert cloud.calls == [
        {"kind": "linkedin_connections", "start": 0, "pages": 1, "actor": {"key": "a"}}
    ]
    request = await f.db.pool.fetchrow("SELECT * FROM linkedin_requests")
    assert request["status"] == "accepted"
    person = (await records.people(f.db.pool, f.project.id))[0]
    assert person["events"].get("accepted") == 1
    # Once per four-hour slot, whatever the loop's pace.
    later = at + timedelta(hours=2)
    assert await rb2b_alerts.read_recent(run, settings(), now=later, cloud=cloud) == 0
    assert rb2b_alerts.recent_slot(at, "UTC") == "2026-12-01T09"
    assert rb2b_alerts.recent_slot(at + timedelta(hours=3), "UTC") == "2026-12-01T13"
    assert rb2b_alerts.recent_slot(datetime(2026, 12, 1, 17, tzinfo=UTC), "UTC") is None
    # The acceptance becomes the 🟡 post.
    assert await linkedin_accepts.post_accepted(run, settings(), now=at, profiles=None) == 1
    assert "accepted" in slack.bodies[-1]["text"]


async def test_the_quick_read_without_a_session_waits_for_the_next_slot(collection_db, monkeypatch):
    f = await rb2b_fixture(collection_db)
    slack = Slack(f.db)
    work, run_id = await visit(f, monkeypatch, slack)
    await work.notify(run_id)
    at = datetime(2026, 12, 1, 13, tzinfo=UTC)
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET status = 'sent', target = $1, attempted_at = $2",
        TARGET,
        at - timedelta(hours=1),
    )
    cloud = ListCloud([TARGET])
    run = runtime(f, slack)
    # The fixture's settings can't read in the cloud: noted for the slot, nothing read.
    assert await rb2b_alerts.read_recent(run, settings(), now=at, cloud=cloud) == 1
    assert cloud.calls == []
    assert await rb2b_alerts.read_recent(run, settings(), now=at, cloud=cloud) == 0
    assert await f.db.pool.fetchval("SELECT status FROM linkedin_requests") == "sent"


async def test_a_linkedin_read_of_the_sender_posts_new_strong_fits(collection_db, monkeypatch):
    from test_linkedin_engagers import Cloud, engagers_run, fixture, person, post, run_through
    from test_linkedin_engagers import work as engagers_work

    f = await fixture(collection_db)
    slack = Slack(f.db)
    await f.db.pool.execute(
        """INSERT INTO rb2b_hooks (project_id, token_hash, token_ciphertext, created_by,
               slack_channel_id, slack_channel_name, alert_member, alert_member_name,
               alert_slack_user_id)
           VALUES ($1, $2, '\\x00', $3, 'C0CLIENT', 'tin-acme', $3, 'Jake', $4)""",
        f.project.id,
        "a" * 64,
        USER,
        SLACK_USER,
    )
    first = post(1, 3)
    await run_through(
        engagers_work(f, Cloud([first], {first["thread_urn"]: [person(1)]})),
        await engagers_run(f),
    )
    second = post(2, 1)
    reading = engagers_work(f, Cloud([second], {second["thread_urn"]: [person(2)]}))
    run_id = await engagers_run(f)
    await run_through(reading, run_id)
    run = await f.db.get_run(UUID(run_id))
    # The first read was history; this one found Person 2 reacting.
    assert await rb2b_alerts.linkedin(f.db, settings(), slack, run) == 1
    (body,) = slack.bodies
    lines = text_of(body).splitlines()
    assert lines[0].startswith("👋 <https://www.linkedin.com/in/ACoAAPerson0002")
    assert lines[1] == "Liked Jake's post"
    # The read asks nobody, so the alert has no request to follow; posted once.
    alert = await f.db.pool.fetchrow("SELECT * FROM rb2b_alerts")
    assert alert["request_id"] is None
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_requests") == 0
    assert "Connection request" not in text_of(body)
    assert await rb2b_alerts.linkedin(f.db, settings(), slack, run) == 0
    # Someone else's read posts nothing.
    await f.db.pool.execute("UPDATE rb2b_hooks SET alert_member = 'user_someone_else'")
    assert await rb2b_alerts.linkedin(f.db, settings(), slack, run) == 0
    stored = json.loads(alert["person"]) if isinstance(alert["person"], str) else alert["person"]
    assert stored["did"] == "Liked Jake's post"
