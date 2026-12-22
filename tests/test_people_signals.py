"""What a rating reads: everything Tin knows about a person, and nothing it shouldn't."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from test_campaign_run import AFTER, REQUEST, campaign, join
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_leads import event, lead
from test_linkedin_engagers import ICP, fixture, member
from test_linkedin_per_member import TEAMMATE, add_teammate
from test_people_rate import rate_run
from test_rb2b import rb2b_fixture
from test_rb2b_company import (
    LOWES,
    CompanyRouter,
    FakeDelegate,
    Slack,
    company_run,
    profile,
    work_for,
)
from test_rb2b_company import through as company_through

from tin_lite import people_icp, people_intent, people_signals
from tin_lite import people_records as records
from tin_lite.people_records import Value


async def values(f, record_id, *found, by="run"):
    async with f.db.pool.acquire() as conn:
        await records.ensure_fields(conn, f.project.id)
        await records.set_values(
            conn, f.project.id, record_id, list(found), set_by_kind=by, set_by=USER
        )


async def thread(f, whose, index, name, *messages):
    await f.db.pool.execute(
        """INSERT INTO linkedin_inbox_conversations (project_id, member, conversation_id,
               url, participants, last_activity_at) VALUES ($1, $2, $3, '', $4::jsonb, now())""",
        f.project.id,
        whose,
        name,
        json.dumps([{"member": member(index)}]),
    )
    for n, (direction, body) in enumerate(messages):
        await f.db.pool.execute(
            """INSERT INTO linkedin_inbox_messages (project_id, member, conversation_id,
                   message_id, created_at, direction, body) VALUES ($1, $2, $3, $4, $5, $6, $7)""",
            f.project.id,
            whose,
            name,
            f"m{n}",
            datetime.now(UTC) - timedelta(days=9 - n),
            direction,
            body,
        )


async def request(f, record_id, *, note):
    batch = uuid4()
    await f.db.pool.execute(
        """INSERT INTO linkedin_request_batches (id, project_id, member, status)
           VALUES ($1, $2, $3, 'approved')""",
        batch, f.project.id, USER,
    )  # fmt: skip
    await f.db.pool.execute(
        """INSERT INTO linkedin_requests (id, project_id, member, record_id, batch_id, target,
               status, note, sent_at, settled_at)
           VALUES ($1, $2, $3, $4, $5, $6, 'accepted', $7, now() - interval '10 days', now())""",
        uuid4(), f.project.id, USER, record_id, batch, member(2), note,
    )  # fmt: skip


async def emailed(f, address):
    run_id = await rate_run(f)
    await f.db.pool.execute(
        """INSERT INTO outreach_campaigns (run_id, project_id, channel, external_account_id,
               source_path, source_commit_sha, review_path, review_commit_sha,
               recipient_count, send_interval_seconds, daily_send_cap, send_window_start,
               send_window_end, send_timezone)
           VALUES ($1, $2, 'email', 'a', 's', repeat('a', 40), 'r', repeat('a', 40), 1, 60, 10,
               '09:00', '17:00', 'UTC')""",
        UUID(str(run_id)), f.project.id,
    )  # fmt: skip
    await f.db.pool.execute(
        """INSERT INTO outreach_recipients (id, campaign_run_id, project_id, contact_key, address,
               status, initial_sent_at, replied_at)
           VALUES ($1, $2, $3, 'ann', $4, 'replied', now() - interval '4 days', now())""",
        uuid4(), UUID(str(run_id)), f.project.id, address,
    )  # fmt: skip


async def read(f, record_id):
    async with f.db.pool.acquire() as conn:
        return await people_signals.everything(conn, f.project.id, record_id)


async def test_the_rater_reads_every_kind_of_signal(collection_db):
    f = await fixture(collection_db)
    await add_teammate(f)
    ann = await lead(
        f, 1, name="Ann Lee", company="Acme, Inc.", tag="webinar", headline="CFO at Acme"
    )
    bo = await lead(f, 2, fit=87, name="Bo Yu", company="Acme", position="Controller")
    # What the team wrote, set and knows.
    await values(f, ann, Value("position", "Interim CFO", "Told us on a call"), by="member")
    async with f.db.pool.acquire() as conn:
        await records.add_note(conn, f.project.id, ann, "Decides with the board.", author=USER)
        await conn.execute(
            """INSERT INTO record_degrees (project_id, record_id, member, degree, mutual_count,
                   source) VALUES ($1, $2, $3, 2, 14, 'profile_read')""",
            f.project.id,
            ann,
            TEAMMATE,
        )
        await records.upsert_person(
            conn,
            f.project.id,
            {"linkedin_member": member(1), "email": "ann.lee@acme.test"},
            source="test",
        )
    # What Ann did, and what a rating found at the company before.
    await event(f, ann, "commented", days=3, detail={"comment": "How do you handle close?"})
    await event(
        f,
        ann,
        "visited",
        days=2,
        detail={
            "source": "posthog",
            "stops": [{"path": "/pricing", "seconds": 41, "scroll": 90}],
            "open_seconds": 41,
            "city": "Austin",
        },
    )
    await event(f, bo, "visited", days=1, detail={"open_seconds": 30, "stopped_at": "/demo"})
    news = [{"what": "Hiring a controller", "on": "2026-12-01", "url": "https://acme.test/jobs"}]
    await values(f, ann, Value("company_trigger", "Hiring a controller", "", {"triggers": news}))
    # A visit that named only the company, with what Tin made of it.
    verdict = {"judged": True, "level": 3, "page": "/features", "reason": "A fitting company."}
    await f.db.pool.execute(
        """INSERT INTO rb2b_visits (id, project_id, dedupe_key, kind, payload, company)
           VALUES ($1, $2, $3, 'company', '{"Company Name": "Acme"}'::jsonb, $4::jsonb)""",
        uuid4(),
        f.project.id,
        "a" * 64,
        json.dumps(verdict),
    )
    # A campaign, the thread of the member it writes as, and another member's own thread.
    cid = await campaign(f, "Finance leads", [REQUEST, AFTER])
    async with f.db.pool.acquire() as conn:
        await records.set_relationship(conn, f.project.id, ann, USER, "connected", set_by="test")
    assert set((await join(f, cid, ann)).values()) == {"enrolled"}
    await thread(f, USER, 1, "2-ours", ("outbound", "Hi Ann"), ("inbound", "We use spreadsheets."))
    await thread(f, TEAMMATE, 1, "2-private", ("inbound", "Dinner on Friday?"))

    found = await read(f, ann)
    assert found["fields"]["headline"] == "CFO at Acme"
    assert found["fields"]["position"] == {
        "value": "Interim CFO",
        "set_by": "the team",
        "note": "Told us on a call",
    }
    assert found["fields"]["company_news_found_before"] == news
    assert found["email_domain"] == "acme.test"
    assert found["tags_the_team_gave"] == ["webinar"]
    assert found["how_close_the_team_is"]["people_in_common"] == 14
    assert [note["note"] for note in found["team_notes"]] == ["Decides with the board."]
    did = {item["what"]: item for item in found["did"]["newest_first"]}
    assert did["visited the client's website"]["pages"] == ["/pricing (41 s)"]
    assert did["visited the client's website"]["visitor_location"] == "Austin"
    comment = did["commented on a team member's LinkedIn post"]
    assert comment["comment"] == "How do you handle close?"
    outreach = found["outreach"]
    assert outreach["campaigns"][0]["campaign"] == "Finance leads"
    assert [(m["from"], m["text"]) for m in outreach["messages"]] == [
        ("the team", "Hi Ann"),
        ("them", "We use spreadsheets."),
    ]
    company = found["their_company"]
    (other,) = company["others_there"]
    assert (other["name"], other["job"], other["fit"]) == ("Bo Yu", "Controller", 87)
    assert other["did"] == {"visited the client's website": 1}
    assert company["visits_nobody_is_named_for"][0]["page"] == "/features"
    assert company["what_tin_found_about_it"] == "A fitting company."

    # Another member's own conversation is told as a date, and an address as its domain.
    assert outreach["other_conversations_with_the_team"]["messages"] == 1
    sent = people_icp.person_input(ICP, found)
    assert "Dinner" not in sent and "ann.lee" not in sent and "RB2B" not in sent.upper()


async def test_an_earlier_score_never_reaches_the_rater(collection_db):
    f = await fixture(collection_db)
    ann = await lead(f, 1, fit=87, name="Ann Lee")
    await f.db.pool.execute(
        "INSERT INTO record_fields (project_id, key, label, type) "
        "VALUES ($1, 'icp_fit', 'ICP fit', 'number')",
        f.project.id,
    )
    await values(f, ann, Value("intent_score", 39, "Visited twice"), Value("icp", "Old", "Why"))
    # A rating a member set on the old scale: their words are kept, never their number.
    await values(f, ann, Value("icp_fit", 2, "Only consults there"), by="member")
    found = (await read(f, ann))["fields"]
    assert set(found) == {"name", "what_the_team_said_of_their_fit"}
    assert found["what_the_team_said_of_their_fit"] == "Only consults there"


async def test_someone_tin_knows_is_left_to_the_rater_that_reads_everything(
    collection_db, monkeypatch
):
    """The review of the people found at a company reads their profiles, not what the team
    knows of one: it rates only who is new, and is told who is a customer there."""

    f = await rb2b_fixture(collection_db)
    async with f.db.pool.acquire() as conn:
        await records.ensure_fields(conn, f.project.id)
        robert, buyer = [
            await records.upsert_person(conn, f.project.id, {"linkedin_slug": slug}, source="test")
            for slug in ("robert-lowe", "cy-ray")
        ]
        await records.add_note(conn, f.project.id, robert, "Met at a dinner.", author=USER)
    await values(
        f,
        buyer,
        Value("name", "Cy Ray"),
        Value("company", "Acme Software"),
        Value("customer", "yes"),
    )
    run_id = await company_run(f, monkeypatch)
    reads = [
        profile("https://www.linkedin.com/in/robert-lowe", position="Corporate Controller"),
        profile("https://www.linkedin.com/in/bob-lowe", position="Controller"),
    ]
    router = CompanyRouter(pick=(1, 2))
    work = work_for(f, router, FakeDelegate(finder=LOWES, reads=reads), Slack(f.db))
    await company_through(work, run_id)
    review = next(r for r in router.requests if r.output_schema_name == "people_reviewed")
    known = json.loads(review.messages[0].content)["the_team_knows"]
    assert any(p["name"] == "Cy Ray" and p["customer"] for p in known["others_there"])
    # One full rating, Robert's, with the note; Bob keeps the review's.
    full = [r for r in router.requests if "person" in json.loads(r.messages[0].content)]
    (asked,) = [json.loads(r.messages[0].content)["person"] for r in full]
    assert asked["team_notes"][0]["note"] == "Met at a dinner."
    fits = await f.db.pool.fetch(
        "SELECT record_id FROM record_values WHERE field = 'fit_score' AND value_number = 92"
    )
    assert len(fits) == 2 and robert in {row["record_id"] for row in fits}


async def test_what_the_rater_reads_after_a_merge_and_from_email_campaigns(collection_db):
    f = await fixture(collection_db)
    ann, gone = await lead(f, 1, name="Ann Lee"), await lead(f, 2)
    await values(f, ann, Value("phone", "+15125550142"))
    async with f.db.pool.acquire() as conn:
        await records.upsert_person(
            conn,
            f.project.id,
            {"linkedin_member": member(1), "email": "ann.lee@acme.test"},
            source="test",
        )
    # The member asked them while they were still two records.
    await request(f, gone, note="Hi Ann, your team came up")
    await f.db.pool.execute("UPDATE records SET merged_into = $1 WHERE id = $2", ann, gone)
    await thread(
        f, USER, 1, "2-ours", ("outbound", "Hi Ann, your team came up"), ("outbound", "Hello?"),
        ("inbound", "Yes, tell me more"),
    )  # fmt: skip
    await emailed(f, "Ann.Lee@acme.test")

    found = await read(f, ann)
    outreach = found["outreach"]
    assert outreach["connection_requests"][0]["status"] == "accepted"
    # The request's note is not a message, and the thread is the team's, not a private one.
    assert [message["text"] for message in outreach["messages"]] == ["Hello?", "Yes, tell me more"]
    assert "other_conversations_with_the_team" not in outreach
    assert set(outreach["email_campaigns"][0]) == {"sent", "wrote_back"}
    assert "phone" not in found["fields"]
    async with f.db.pool.acquire() as conn:
        scored = (await people_intent.compute(conn, f.project.id, [ann]))[ann]
    assert scored["detail"]["parts"]["response"] == 2
