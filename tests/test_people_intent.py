"""Intent from 0 to 99, worked out in code from what a person and their company did."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from disposable_db import MIGRATIONS
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_leads import event, lead
from test_linkedin_engagers import fixture, member
from test_posthog_visits import visited

from tin_lite import linkedin_inbox_store, people_intent
from tin_lite import people_records as records
from tin_lite.people_records import Value
from tin_lite.visit_engagement import BUYING_PAGES

# The same day test_posthog_visits counts its visits back from.
NOW = datetime(2026, 12, 17, 12, tzinfo=UTC)
NONE = {"points": 0, "why": "", "at": None}


def did(kind, days, **detail):
    return {"kind": kind, "at": NOW - timedelta(days=days), "detail": detail}


def own(*events, replies=(), ended=False):
    return people_intent.own_parts(
        {"events": list(events), "replies": list(replies), "ended": ended},
        now=NOW,
        buying=BUYING_PAGES,
    )


def score(*events, company=NONE, **more):
    parts = {**own(*events, **more), "company": company, "news": NONE}
    return people_intent.total(parts, now=NOW)["score"]


def visit(days, path="/", seconds=40, **more):
    return visited(days, opened=seconds, pages=[(path, seconds, 0)], **more)


# One person.


def test_the_strongest_answer_counts_once():
    assert own(did("accepted", 3))["response"]["points"] == 1
    assert own(did("new_connection", 3))["response"]["points"] == 1
    assert own(did("accepted", 9), did("replied", 3))["response"]["points"] == 2
    said = own(did("accepted", 9), did("replied", 3, reply="positive"))["response"]
    assert said["points"] == 3 and said["why"] == "replied with interest on Dec 14"
    # Wrote back in their inbox or to an email.
    assert own(replies=[NOW - timedelta(days=2)])["response"]["points"] == 2


def test_a_no_is_not_interest():
    assert own(did("replied", 3, reply="negative"))["response"] == NONE
    # Their lead was closed for what they said: only that they accepted is left.
    ended = own(
        did("accepted", 9), did("replied", 3), replies=[NOW - timedelta(days=3)], ended=True
    )
    assert ended["response"]["points"] == 1


def test_a_visit_a_return_and_a_buying_page_each_add_a_level():
    def points(*events):
        return own(*events)["website"]["points"]

    assert points(visit(3)) == 1
    assert points(visit(3), visit(9)) == 2
    assert points(visit(3, "/pricing")) == 2
    assert points(visit(3, "/pricing"), visit(9), visit(12)) == 3
    # A bounce, and a visit that was only their company's, aren't theirs to count.
    assert points(visit(3, "/pricing", seconds=6)) == 0
    assert points(visit(3, source="rb2b_company")) == 0
    # A visit nothing timed counts; the day's report of a session PostHog timed doesn't again.
    report = did("visited", 3, pages=["/"], tier="lead")
    assert points(report) == 1 and points(report, visit(3)) == 1
    assert points(did("visited", 3, pages=["/"], tier="new_user")) == 2
    # Nobody was there.
    robot = [visit(d, "/pricing", active=1, clicks=0, keys=0, mouse=0) for d in (1, 2)]
    assert points(*robot) == 0


def test_linkedin_counts_once_however_much_they_did():
    assert own(did("viewed", 3))["linkedin"]["points"] == 1
    many = own(did("reacted", 3), did("reacted", 4), did("commented", 1), did("starred", 9))
    assert many["linkedin"]["points"] == 1
    assert many["linkedin"]["why"] == "commented on a post on Dec 16"


def test_the_score_is_tens_of_interest_and_nine_for_how_recent():
    assert score() == 0
    assert score(visit(0)) == 19
    assert score(visit(10)) == 16
    # A month on, the tens stay and the recency is gone; after 90 days so are the tens.
    assert score(visit(30)) == 10
    assert score(visit(89)) == 10 and score(visit(92)) == 0
    # A lead takes two levels: one first step isn't enough however recent, a reply is however
    # old, and so are a return, a buying page and two different signs.
    colleague = {"points": 1, "why": "Ann visited on Dec 16", "at": NOW}
    for once in (did("accepted", 0), did("viewed", 0), visit(0)):
        assert score(once) < people_intent.LEAD
        assert score(once, company=colleague) >= people_intent.LEAD
    assert score(did("replied", 60)) >= people_intent.LEAD
    assert score(visit(60), visit(61)) >= people_intent.LEAD <= score(visit(60, "/pricing"))
    assert score(did("accepted", 60), did("viewed", 60)) >= people_intent.LEAD
    everything = [
        did("replied", 0, reply="positive"),
        visit(0, "/pricing"),
        visit(1),
        did("viewed", 0),
    ]
    assert score(*everything, company={**colleague, "points": 2}) == people_intent.INTENT_MOST


def test_the_reason_says_what_counted():
    parts = {**own(did("accepted", 9), visit(2, "/pricing")), "company": NONE, "news": NONE}
    found = people_intent.total(parts, now=NOW)
    assert found["reason"] == "Accepted your request on Dec 8; visited on Dec 15, read /pricing"
    assert found["detail"]["parts"] == {
        "response": 1,
        "website": 2,
        "linkedin": 0,
        "company": 0,
        "news": 0,
        "recency": 8,
    }


# Their company.


def test_the_company_level_from_colleagues_and_news():
    def split(signals=(), news=()):
        company = people_intent.company_part(list(signals), now=NOW)
        found = people_intent.news_part(list(news), company, now=NOW)
        return company["points"], found["points"]

    def points(*given, **more):
        return sum(split(*given, **more))

    def came(days, name="Ann Lee", page=None):
        return {"kind": "visit", "name": name, "at": NOW - timedelta(days=days), "page": page}

    wrote = {"kind": "reply", "name": "Bo Yu", "at": NOW - timedelta(days=5), "page": None}
    opening = {"what": "Hiring a controller", "at": NOW - timedelta(days=5), "url": ""}
    assert points() == 0
    assert points([came(3)]) == points([came(3, "")]) == points([wrote]) == 1
    assert points(news=[opening]) == 1
    # Came back, read a buying page, or two different signals.
    assert points([came(3), came(4)]) == points([came(3, page="/pricing")]) == 2
    assert points([came(3)], [opening]) == points([came(3), wrote]) == 2
    # Each says its own points, 2 together at most.
    assert split([came(3)], [opening]) == (1, 1) and split(news=[opening]) == (0, 1)
    assert split([came(3), came(4)], [opening]) == (2, 0)
    # News is one signal however much there is: most growing companies are hiring.
    assert points(news=[opening, {**opening, "what": "Bought a rival"}]) == 1
    # All of it past the window.
    assert points([came(95)], [{**opening, "at": NOW - timedelta(days=95)}]) == 0
    company = people_intent.company_part([came(3), wrote], now=NOW)
    assert company["why"] == "Ann Lee visited on Dec 14; Bo Yu replied on Dec 12"
    news = [opening, {**opening, "elsewhere": "Beta"}, {"what": "Beta 2.0 is out", "at": NOW}]
    news[2] |= {"elsewhere": "Beta", "dated": False}
    assert people_intent.news_part(news, company, now=NOW)["why"] == (
        "Hiring a controller (Dec 12); Hiring a controller at Beta (Dec 12); Beta 2.0 is out"
    )


def test_undated_news_counts_but_is_never_recent():
    listed = {"triggers": [{"what": "Hiring a controller", "on": "", "url": "https://acme.com"}]}
    news = people_intent.triggers_of(listed, NOW)
    part = people_intent.news_part(news, NONE, now=NOW)
    assert (part["points"], part["why"], part["at"]) == (1, "Hiring a controller", None)


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("Acme, Inc.", "acme"),
        ("ACME", "acme"),
        ("acme.com", "acme"),
        ("www.acme.co.uk", "acme"),
        ("Self-employed", ""),
        ("Stealth Startup", ""),
        ("Seeking new opportunities", ""),
        ("", ""),
        (None, ""),
    ],
)
def test_people_are_colleagues_by_their_companys_name(name, key):
    assert people_intent.company_key(name) == key


# Kept in People.


async def intent(f, record_id):
    row = await f.db.pool.fetchrow(
        "SELECT value_number, reason, detail FROM record_values"
        " WHERE record_id = $1 AND field = 'intent_score'",
        record_id,
    )
    return row and (row["value_number"], row["reason"], json.loads(row["detail"])["parts"])


async def due(f):
    rows = await f.db.pool.fetch(
        "SELECT id FROM records WHERE merged_into IS NULL AND intent_at IS NULL"
    )
    return {row["id"] for row in rows}


async def sweep(f):
    return await people_intent.sweep(SimpleNamespace(database=f.db, storage=f.storage), {})


async def test_what_one_person_does_counts_for_their_colleagues(collection_db):
    f = await fixture(collection_db)
    ann = await lead(f, 1, company="Acme, Inc.", name="Ann Lee")
    bo = await lead(f, 2, company="acme.com", name="Bo Yu")
    other = await lead(f, 3, company="Beta")
    alone = await lead(f, 4, company="Self-employed")
    alone_too = await lead(f, 5, company="Self-employed")
    await event(f, ann, "visited", days=1, detail={"open_seconds": 60, "stopped_at": "/pricing"})
    await event(f, alone, "viewed", days=1)
    assert {ann, alone} <= await due(f)
    assert await sweep(f) >= 2 and await due(f) == set()

    score_of, why, parts = await intent(f, ann)
    assert parts["website"] == 2 and parts["company"] == 0 and score_of == 29
    score_of, why, parts = await intent(f, bo)
    assert parts["company"] == 2 and parts["website"] == 0 and score_of == 29
    assert why.startswith("Ann Lee visited on ") and why.endswith("read /pricing")
    # Nobody else, and "Self-employed" is no company two people share.
    assert await intent(f, other) is None and await intent(f, alone_too) is None

    # News a rating found at Acme is one more signal, for both.
    async with f.db.pool.acquire() as conn:
        news = [{"what": "Hiring a controller", "on": "", "url": "https://acme.test/jobs"}]
        await records.set_values(
            conn,
            f.project.id,
            bo,
            [Value("company_trigger", "Hiring a controller", "", {"triggers": news})],
            set_by_kind="run",
            set_by="test",
        )
        await people_intent.refresh(conn, f.project.id, [bo])
    assert (await intent(f, ann))[2]["news"] == 1
    assert "Hiring a controller" in (await intent(f, bo))[1]


async def test_news_about_another_company_they_run_is_theirs_alone(collection_db):
    f = await fixture(collection_db)
    ann = await lead(f, 1, company="Acme, Inc.", name="Ann Lee")
    bo = await lead(f, 2, company="Acme", name="Bo Yu")

    async def rated(elsewhere):
        news = {"what": "Launched its app", "on": "", "url": "https://sidecar.test"}
        async with f.db.pool.acquire() as conn:
            await records.set_values(
                conn,
                f.project.id,
                ann,
                [
                    Value(
                        "company_trigger",
                        "Launched its app",
                        "",
                        {"triggers": [{**news, "elsewhere": elsewhere}]},
                    )
                ],
                set_by_kind="run",
                set_by="test",
            )
            await people_intent.refresh(conn, f.project.id, [ann, bo])

    await rated("Sidecar")
    _, why, parts = await intent(f, ann)
    assert parts["news"] == 1 and why == "Launched its app at Sidecar"
    assert await intent(f, bo) is None
    # Named, but the same company: everyone's there.
    await rated("ACME")
    assert (await intent(f, ann))[1] == (await intent(f, bo))[1] == "Launched its app"


async def test_names_read_from_a_whole_search_card_are_cleaned_once(collection_db):
    f = await fixture(collection_db)
    card = "Ada Park, PhD • 2nd CEO & Founder at Acme London, England Bo Yu is a mutual connection"
    ada = await lead(f, 1, name=card)
    far = await lead(f, 2, name="Lee Moss • 3rd+")
    dotted = await lead(f, 3, name="• Studio •")
    by_hand = await lead(f, 4, name="Kim • 2nd Avenue")
    await f.db.pool.execute(
        "UPDATE record_values SET set_by_kind = 'member' WHERE record_id = $1", by_hand
    )
    sql = (MIGRATIONS / "141_names_from_search_cards.sql").read_text()
    for _ in range(2):
        await f.db.pool.execute(sql)
    rows = await f.db.pool.fetch(
        "SELECT record_id, value_text, detail FROM record_values WHERE field = 'name'"
    )
    names = {row["record_id"]: row["value_text"] for row in rows}
    assert names == {
        ada: "Ada Park, PhD",
        far: "Lee Moss",
        dotted: "• Studio •",
        by_hand: "Kim • 2nd Avenue",
    }
    kept = next(row["detail"] for row in rows if row["record_id"] == ada)
    assert json.loads(kept)["card"] == card


async def test_a_visit_that_names_only_the_company_counts_for_the_people_there(collection_db):
    f = await fixture(collection_db)
    ann = await lead(f, 1, company="Acme Software")
    await sweep(f)

    async def company_visit(company, verdict):
        await f.db.pool.execute(
            """INSERT INTO rb2b_visits (id, project_id, dedupe_key, kind, payload, company)
               VALUES ($1, $2, $3, 'company', $4::jsonb, $5::jsonb)""",
            uuid4(),
            f.project.id,
            uuid4().hex * 2,
            json.dumps({"Company Name": company}),
            json.dumps(verdict),
        )

    # An internet provider's network, and one now part of the company they work at.
    await company_visit("Acme Software", {"judged": True, "level": 0, "page": "/pricing"})
    async with f.db.pool.acquire() as conn:
        assert await people_intent.company_due(conn, f.project.id, "ACME Software", None) == 1
        assert await people_intent.company_due(conn, f.project.id, None, "") == 0
    assert await due(f) == {ann}
    await sweep(f)
    assert await intent(f, ann) is None
    await company_visit(
        "Oldname", {"judged": True, "level": 3, "page": "/", "now_part_of": "Acme Software"}
    )
    async with f.db.pool.acquire() as conn:
        await people_intent.refresh(conn, f.project.id, [ann])
    score_of, why, parts = await intent(f, ann)
    assert (score_of, parts["company"]) == (19, 1) and why.startswith("Someone there visited on ")


async def test_time_alone_makes_a_score_due_again(collection_db):
    f = await fixture(collection_db)
    ann = await lead(f, 1)
    await lead(f, 2)
    await event(f, ann, "viewed", days=1)
    await sweep(f)
    assert (await intent(f, ann))[0] == 19
    later = datetime.now(UTC) + timedelta(hours=21)
    await people_intent.age(f.db, datetime.now(UTC) + timedelta(hours=1))
    assert await due(f) == set()
    await people_intent.age(f.db, later)
    # Only someone who has a score to lose.
    assert await due(f) == {ann}
    async with f.db.pool.acquire() as conn:
        await people_intent.refresh(
            conn, f.project.id, [ann], now=datetime.now(UTC) + timedelta(days=95)
        )
    assert (await intent(f, ann))[0] == 0


async def test_an_answer_in_a_members_inbox_counts_whoever_wrote_first(collection_db):
    f = await fixture(collection_db)
    asked = await lead(f, 1, tag="outreach")
    selling = await lead(f, 2, tag="outreach")
    # LinkedIn files a note the member wrote by hand as hers, and she answers it.
    by_hand = await lead(f, 3, tag="outreach", name="Pia Moon")
    # He wrote first, and wrote again once a member answered.
    came = await lead(f, 4, tag="outreach", name="Jake Webb")
    # The note alone is no answer.
    silent = await lead(f, 5, tag="outreach", name="Sia Mann")
    threads = {
        1: (("outbound", "Hello"), ("inbound", "Hello")),
        2: (("inbound", "Hello, we sell leads"), ("outbound", "No thanks")),
        3: (("inbound", "Hey Pia, I run Acme."), ("inbound", "just booked!")),
        4: (("inbound", "Hi, found Acme"), ("outbound", "Hi Jake"), ("inbound", "Can we talk?")),
        5: (("inbound", "Hi Sia, I run Acme."),),
    }
    await sweep(f)
    since = datetime.now(UTC) - timedelta(days=5)
    async with f.db.pool.acquire() as conn:
        for index, said in threads.items():
            thread = f"2-thread-{index}"
            await conn.execute(
                """INSERT INTO linkedin_inbox_conversations (project_id, member, conversation_id,
                       url, participants, last_activity_at)
                   VALUES ($1, $2, $3, '', $4::jsonb, now())""",
                f.project.id,
                USER,
                thread,
                json.dumps([{"member": member(index)}]),
            )
            messages = [
                {
                    "id": f"m{n}",
                    "created_at": (since + timedelta(days=n)).isoformat(),
                    "direction": direction,
                    "body": body,
                }
                for n, (direction, body) in enumerate(said)
            ]
            await linkedin_inbox_store.record_messages(
                conn,
                project_id=f.project.id,
                member=USER,
                since=since,
                conversations=[{"id": thread, "messages": messages}],
            )
    # New messages make them all due; an answer to something a member wrote counts.
    assert await due(f) == {asked, selling, by_hand, came, silent}
    await sweep(f)
    for answered in (asked, by_hand, came):
        assert (await intent(f, answered))[2]["response"] == 2
    assert await intent(f, selling) is None and await intent(f, silent) is None


async def test_someone_became_a_lead_on_the_day_their_interest_reached_the_line(collection_db):
    f = await fixture(collection_db)
    twice = await lead(f, 1, fit=87, company="Acme")
    colleague = await lead(f, 2, fit=74, company="Acme, Inc.")
    once = await lead(f, 3, fit=87)
    poor = await lead(f, 4, fit=60)
    gone = await lead(f, 5, fit=87)
    lost = await lead(f, 6, fit=87)
    for person in (twice, poor, gone, lost):
        await event(f, person, "viewed", days=40)
        await event(f, person, "accepted", days=30)
    await event(f, once, "accepted", days=2)
    await event(f, colleague, "visited", days=20, detail={"open_seconds": 60})
    async with f.db.pool.acquire() as conn:
        for person, reason in ((gone, "not_a_fit"), (lost, "lost")):
            await records.set_lead_status(
                conn,
                f.project.id,
                person,
                "closed",
                close_reason=reason,
                set_by_kind="member",
                set_by=USER,
            )
        found = await people_intent.became(conn, f.project.id)
        later = await people_intent.became(
            conn, f.project.id, now=datetime.now(UTC) + timedelta(days=200)
        )
    today = datetime.now(UTC).date()
    # A profile view and then an accept; one sign, a weak fit and no fit at all make none, and
    # neither does a colleague who only viewed and accepted. A lead lost since was one.
    assert {row["person"]: (row["kind"], (today - row["at"].date()).days) for row in found} == {
        twice: ("accepted", 30),
        lost: ("accepted", 30),
    }
    # The day stays the same however late it is asked, though their score is long back to 0.
    assert found == later


async def test_what_happens_at_someones_company_can_make_them_a_lead(collection_db):
    f = await fixture(collection_db)
    ann = await lead(f, 1, fit=87, company="Acme", name="Ann Lee")
    bo = await lead(f, 2, company="acme.com", name="Bo Yu")
    await event(f, ann, "viewed", days=9)
    await event(f, bo, "visited", days=4, detail={"open_seconds": 60})
    async with f.db.pool.acquire() as conn:
        found = await people_intent.became(conn, f.project.id)
        assert [(row["person"], row["kind"]) for row in found] == [(ann, "company")]
        # The same people the Leads page calls leads now.
        await people_intent.refresh(conn, f.project.id, [ann])
    assert (await intent(f, ann))[0] >= people_intent.LEAD


async def test_a_merge_keeps_what_both_did(collection_db):
    f = await fixture(collection_db)
    kept, gone = await lead(f, 1), await lead(f, 2)
    await event(f, kept, "viewed", days=1)
    await event(f, gone, "accepted", days=2)
    await f.db.pool.execute("UPDATE records SET merged_into = $1 WHERE id = $2", kept, gone)
    async with f.db.pool.acquire() as conn:
        await people_intent.refresh(conn, f.project.id, [gone])
    parts = (await intent(f, kept))[2]
    assert (parts["response"], parts["linkedin"]) == (1, 1)


async def test_the_migration_closes_people_already_marked_customers(collection_db):
    f = await fixture(collection_db)
    buys, closed, no, open_lead = [await lead(f, n) for n in (1, 2, 3, 4)]
    async with f.db.pool.acquire() as conn:
        for record_id, value in ((buys, "yes"), (closed, "yes"), (no, "no")):
            await records.set_values(
                conn,
                f.project.id,
                record_id,
                [Value("customer", value)],
                set_by_kind="member",
                set_by=USER,
            )
        # As they were before customers were closed.
        await conn.execute(
            "UPDATE records SET lead_status = 'open', close_reason = NULL, status_set_at = NULL,"
            " status_set_by_kind = NULL, status_set_by = NULL WHERE project_id = $1",
            f.project.id,
        )
        await records.set_lead_status(
            conn,
            f.project.id,
            closed,
            "closed",
            close_reason="dont_contact",
            set_by_kind="member",
            set_by=USER,
        )
        sql = Path("migrations/128_people_scoring_100.sql").read_text()  # noqa: ASYNC240
        # Twice is the same as once.
        await conn.execute(sql)
        await conn.execute(sql)
        rows = await conn.fetch("SELECT id, lead_status, close_reason FROM records")
    found = {row["id"]: (row["lead_status"], row["close_reason"]) for row in rows}
    assert found[buys] == ("closed", "customer")
    assert found[closed] == ("closed", "dont_contact")
    assert found[no] == found[open_lead] == ("open", None)


async def test_someone_being_written_about_stays_due_for_the_next_sweep(collection_db):
    f = await fixture(collection_db)
    ann = await lead(f, 1)
    async with f.db.pool.acquire() as writer, f.db.pool.acquire() as conn:
        async with writer.transaction():
            await records.add_event(
                writer, f.project.id, ann, kind="viewed", event_key="v1", occurred_at=NOW
            )
            # A sweep reads before that commits: what it can't see yet must not be marked done.
            await people_intent.refresh(conn, f.project.id, [ann])
    assert ann in await due(f)
    await sweep(f)
    assert (await intent(f, ann))[2]["linkedin"] == 1


async def test_one_projects_failure_leaves_the_others_worked_out(collection_db, monkeypatch):
    f = await fixture(collection_db)
    ann = await lead(f, 1)
    await event(f, ann, "viewed", days=1)
    done = people_intent._sweep_project

    async def broken(runtime, project_id, pages):
        if project_id != f.project.id:
            raise ValueError("broken project")
        return await done(runtime, project_id, pages)

    async def projects(db):
        return [uuid4(), f.project.id]

    monkeypatch.setattr(people_intent, "_sweep_project", broken)
    monkeypatch.setattr(people_intent, "due_projects", projects)
    await sweep(f)
    assert (await intent(f, ann))[2]["linkedin"] == 1


async def test_merging_in_a_customer_closes_the_lead_as_one(collection_db):
    f = await fixture(collection_db)
    kept, buys = await lead(f, 1), await lead(f, 2)
    async with f.db.pool.acquire() as conn, conn.transaction():
        await records.set_values(
            conn, f.project.id, buys, [Value("customer", "yes")], set_by_kind="member", set_by=USER
        )
        await records._merge(conn, kept, [buys])
    row = await f.db.pool.fetchrow(
        "SELECT lead_status, close_reason FROM records WHERE id=$1", kept
    )
    assert tuple(row) == ("closed", "customer")
